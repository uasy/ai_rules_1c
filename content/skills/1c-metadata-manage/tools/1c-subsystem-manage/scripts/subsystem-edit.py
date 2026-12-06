#!/usr/bin/env python3
# subsystem-edit v1.32 — Edit existing 1C subsystem XML
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Synced with subsystem-edit.ps1 v1.32 (upstream 7e66636): a missing <Content> no longer stops
#        add-content (it is created, as the XSD order requires) or remove-content (nothing to
#        remove — per-item warnings); plus BOM/UTF-16/strict-UTF-8 JSON input
#        with one-line diagnostics, element-text escaping (quotes stay raw), the Bot content
#        type, the xmlns:pal namespace of format 2.21 in a child stub, files written without a
#        final newline, and the validator exit code as the run's result.
# Local: keeps the target file's line endings and adds no "&#13;" when it rewrites an
#        existing XML file (tools/_shared/xml_eol.py); the validator is the sibling
#        subsystem-validate.py, not the upstream ../../subsystem-validate path.

import argparse
import json
import os
import re
import subprocess
import sys
import uuid
from lxml import etree


# ============================================================
# Support guard (Ext/ParentConfigurations.bin) — see docs/support-manage.md
# Shared implementation: tools/_shared/support_guard.py (Python counterpart of the
# guard built into the PowerShell scripts — same .dev.env SUPPORT_GUARD key,
# .v8-project.json is documentation-only for this guard, see docs/db-manage.md).
# ============================================================
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "_shared"))
import support_guard  # noqa: E402
import xml_eol  # noqa: E402


def new_uuid():
    return str(uuid.uuid4())


def esc_xml_text(s):
    """Element text escape: & < > only; the platform keeps the quote and apostrophe raw."""
    return s.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


# Local hardening: a new child subsystem name becomes a file name and a directory name.
# The .ps1 interpolates it as is, so a traversal/absolute value would write outside the
# object; the port refuses anything but a 1C identifier before the mutation (Cyrillic is
# valid).
WINDOWS_DEVICE_NAMES = re.compile(r'(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$')


def ensure_metadata_identifier(value, what):
    """Local hardening: the value becomes a file and directory name, so only a single path
    component is accepted. Whether it is a well-formed 1C name stays the validator's call."""
    text = str(value)
    unsafe = (not text or text in (".", "..") or "/" in text or "\\" in text
              or "\x00" in text or os.path.isabs(text) or WINDOWS_DEVICE_NAMES.match(text))
    if unsafe:
        print(f"[ERROR] {what} '{text}' is not a safe file name: expected a single path "
              f"component (no path separators, '..' or drive prefix)", file=sys.stderr)
        sys.exit(1)
    return text


def assert_confined(path, root, what):
    """Local hardening: the derived path must stay inside *root* after symlink resolution."""
    path_real = os.path.realpath(os.path.abspath(path))
    root_real = os.path.realpath(os.path.abspath(root))
    try:
        inside = os.path.commonpath([path_real, root_real]) == root_real
    except ValueError:
        inside = False
    if not inside:
        print(f"[ERROR] {what} '{path}' resolves outside '{root}' — refusing to write there.",
              file=sys.stderr)
        sys.exit(1)


def format_rank(ver):
    """"2.20" -> 220; 0 means malformed (string comparison would put 2.9 above 2.17)."""
    m = re.match(r'^(\d+)\.(\d+)$', ver or '')
    if not m:
        return 0
    return int(m.group(1)) * 100 + int(m.group(2))


XMLNS_BASE = (
    'xmlns="http://v8.1c.ru/8.3/MDClasses" '
    'xmlns:app="http://v8.1c.ru/8.2/managed-application/core" '
    'xmlns:cfg="http://v8.1c.ru/8.1/data/enterprise/current-config" '
    'xmlns:cmi="http://v8.1c.ru/8.2/managed-application/cmi" '
    'xmlns:ent="http://v8.1c.ru/8.1/data/enterprise" '
    'xmlns:lf="http://v8.1c.ru/8.2/managed-application/logform" '
    'xmlns:style="http://v8.1c.ru/8.1/data/ui/style" '
    'xmlns:sys="http://v8.1c.ru/8.1/data/ui/fonts/system" '
    'xmlns:v8="http://v8.1c.ru/8.1/data/core" '
    'xmlns:v8ui="http://v8.1c.ru/8.1/data/ui" '
    'xmlns:web="http://v8.1c.ru/8.1/data/ui/colors/web" '
    'xmlns:win="http://v8.1c.ru/8.1/data/ui/colors/windows" '
    'xmlns:xen="http://v8.1c.ru/8.3/xcf/enums" '
    'xmlns:xpr="http://v8.1c.ru/8.3/xcf/predef" '
    'xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" '
    'xmlns:xs="http://www.w3.org/2001/XMLSchema" '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
)

PALETTE_NS = ' xmlns:pal="http://v8.1c.ru/8.1/data/ui/colors/palette"'


def xmlns_declarations(format_version):
    """Namespace declarations; 2.21 inserts xmlns:pal after lf, before style (the platform
    keeps the declarations alphabetical)."""
    if format_rank(format_version) >= 221:
        return XMLNS_BASE.replace(' xmlns:style=', PALETTE_NS + ' xmlns:style=')
    return XMLNS_BASE


def json_type_name(value):
    """JSON type for an input diagnostic."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "object"


def json_input(text, source, expected=None, inline=False):
    """Parse user JSON; one stderr line instead of a stack trace (issue #80 contract)."""
    try:
        if text is None or not text.strip():
            raise ValueError("input is empty")
        return json.loads(text)
    except (ValueError, TypeError) as exc:
        what = f"{source} expects {expected}" if expected else f"Invalid JSON in {source}"
        if inline:
            got = re.sub(r"\s+", " ", text or "").strip()
            label = "got"
            if not got:
                got = "(empty)"
            elif len(got) > 60:
                label = "got (first 60 chars)"
                got = got[:60]
            what = f"{what}, {label}: {got}"
        print(f"[ERROR] {what} ({exc})", file=sys.stderr)
        sys.exit(1)


def read_json_input_file(path):
    """BOM-declared encoding, else strict UTF-8 (a cp1251 file must not silently replace
    Cyrillic with U+FFFD and still parse)."""
    if not os.path.exists(path):
        print(f"[ERROR] File not found: {path}", file=sys.stderr)
        sys.exit(1)
    if os.path.isdir(path):
        print(f"[ERROR] Expected a JSON file, got a directory: {path}", file=sys.stderr)
        sys.exit(1)
    with open(path, "rb") as handle:
        data = handle.read()
    if data[:3] == b"\xef\xbb\xbf":
        return data[3:].decode("utf-8")
    if data[:2] == b"\xff\xfe":
        return data[2:].decode("utf-16-le")
    if data[:2] == b"\xfe\xff":
        return data[2:].decode("utf-16-be")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        print(f"[ERROR] {path} is not valid UTF-8: {exc} - save the file as UTF-8, or add a "
              f"BOM if it is UTF-16", file=sys.stderr)
        sys.exit(1)


def definition_operations(ops, source):
    """The -DefinitionFile root: one operation object or an array of them."""
    if isinstance(ops, dict):
        return [ops]
    if isinstance(ops, list):
        for index, op in enumerate(ops):
            if not isinstance(op, dict):
                print(f"[ERROR] {source}: operation at index {index} must be a JSON object, "
                      f"got {json_type_name(op)}", file=sys.stderr)
                sys.exit(1)
        return ops
    print(f"[ERROR] {source}: the JSON root must be an operation object or an array of "
          f"operations, got {json_type_name(ops)}", file=sys.stderr)
    sys.exit(1)


def write_utf8_bom(path, content):
    # The emitted stub carries no final newline; an existing target keeps its EOL style.
    content = xml_eol.apply(content, xml_eol.target_eol(path)).rstrip("\r\n")
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        f.write(content)


def child_subsystem_stub_text(child_name, format_version):
    """The child descriptor text; generated in memory so the preflight can validate it."""
    child_uuid = new_uuid()
    lines = []
    lines.append('<?xml version="1.0" encoding="UTF-8"?>')
    lines.append(f'<MetaDataObject {xmlns_declarations(format_version)} '
                 f'version="{format_version}">')
    lines.append(f'\t<Subsystem uuid="{child_uuid}">')
    lines.append('\t\t<Properties>')
    lines.append(f'\t\t\t<Name>{esc_xml_text(child_name)}</Name>')
    lines.append('\t\t\t<Synonym/>')
    lines.append('\t\t\t<Comment/>')
    lines.append('\t\t\t<IncludeHelpInContents>true</IncludeHelpInContents>')
    lines.append('\t\t\t<IncludeInCommandInterface>true</IncludeInCommandInterface>')
    lines.append('\t\t\t<UseOneCommand>false</UseOneCommand>')
    lines.append('\t\t\t<Explanation/>')
    lines.append('\t\t\t<Picture/>')
    lines.append('\t\t\t<Content/>')
    lines.append('\t\t</Properties>')
    lines.append('\t\t<ChildObjects/>')
    lines.append('\t</Subsystem>')
    lines.append('</MetaDataObject>')
    return '\n'.join(lines) + '\n'


def write_child_subsystem_stub(child_path, child_name, format_version):
    write_utf8_bom(child_path, child_subsystem_stub_text(child_name, format_version))

MD_NS = "http://v8.1c.ru/8.3/MDClasses"
XR_NS = "http://v8.1c.ru/8.3/xcf/readable"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
V8_NS = "http://v8.1c.ru/8.1/data/core"
XS_NS = "http://www.w3.org/2001/XMLSchema"

NSMAP_WRAPPER = {
    None: MD_NS,
    "xsi": XSI_NS,
    "v8": V8_NS,
    "xr": XR_NS,
    "xs": XS_NS,
}


CONTENT_TYPE_MAP = {
    'Catalogs': 'Catalog', 'Documents': 'Document', 'Enums': 'Enum',
    'Constants': 'Constant', 'Reports': 'Report', 'DataProcessors': 'DataProcessor',
    'InformationRegisters': 'InformationRegister', 'AccumulationRegisters': 'AccumulationRegister',
    'AccountingRegisters': 'AccountingRegister', 'CalculationRegisters': 'CalculationRegister',
    'ChartsOfAccounts': 'ChartOfAccounts', 'ChartsOfCharacteristicTypes': 'ChartOfCharacteristicTypes',
    'ChartsOfCalculationTypes': 'ChartOfCalculationTypes',
    'BusinessProcesses': 'BusinessProcess', 'Tasks': 'Task',
    'ExchangePlans': 'ExchangePlan', 'DocumentJournals': 'DocumentJournal',
    'CommonModules': 'CommonModule', 'CommonCommands': 'CommonCommand',
    'CommonForms': 'CommonForm', 'CommonPictures': 'CommonPicture',
    'CommonTemplates': 'CommonTemplate', 'CommonAttributes': 'CommonAttribute',
    'CommandGroups': 'CommandGroup', 'Roles': 'Role',
    'SessionParameters': 'SessionParameter', 'FilterCriteria': 'FilterCriterion',
    'XDTOPackages': 'XDTOPackage', 'WebServices': 'WebService',
    'HTTPServices': 'HTTPService', 'WSReferences': 'WSReference',
    'EventSubscriptions': 'EventSubscription', 'ScheduledJobs': 'ScheduledJob',
    'SettingsStorages': 'SettingsStorage', 'FunctionalOptions': 'FunctionalOption',
    'FunctionalOptionsParameters': 'FunctionalOptionsParameter',
    'DefinedTypes': 'DefinedType', 'DocumentNumerators': 'DocumentNumerator',
    'Sequences': 'Sequence', 'Subsystems': 'Subsystem',
    'StyleItems': 'StyleItem', 'IntegrationServices': 'IntegrationService',
    'Bots': 'Bot', 'Bot': 'Bot',
    # Russian singular
    'Справочник': 'Catalog', 'Каталог': 'Catalog', 'Документ': 'Document',
    'Перечисление': 'Enum', 'Константа': 'Constant',
    'Отчёт': 'Report', 'Отчет': 'Report', 'Обработка': 'DataProcessor',
    'РегистрСведений': 'InformationRegister', 'РегистрНакопления': 'AccumulationRegister',
    'РегистрБухгалтерии': 'AccountingRegister',
    'РегистрРасчёта': 'CalculationRegister', 'РегистрРасчета': 'CalculationRegister',
    'ПланСчетов': 'ChartOfAccounts', 'ПланВидовХарактеристик': 'ChartOfCharacteristicTypes',
    'ПланВидовРасчёта': 'ChartOfCalculationTypes', 'ПланВидовРасчета': 'ChartOfCalculationTypes',
    'БизнесПроцесс': 'BusinessProcess', 'Задача': 'Task',
    'ПланОбмена': 'ExchangePlan', 'ЖурналДокументов': 'DocumentJournal',
    'ОбщийМодуль': 'CommonModule', 'ОбщаяКоманда': 'CommonCommand',
    'ОбщаяФорма': 'CommonForm', 'ОбщаяКартинка': 'CommonPicture',
    'ОбщийМакет': 'CommonTemplate', 'ОбщийРеквизит': 'CommonAttribute',
    'ГруппаКоманд': 'CommandGroup', 'Роль': 'Role',
    'ПараметрСеанса': 'SessionParameter', 'КритерийОтбора': 'FilterCriterion',
    'ПакетXDTO': 'XDTOPackage', 'ВебСервис': 'WebService',
    'HTTPСервис': 'HTTPService', 'WSСсылка': 'WSReference',
    'ПодпискаНаСобытие': 'EventSubscription', 'РегламентноеЗадание': 'ScheduledJob',
    'ХранилищеНастроек': 'SettingsStorage', 'ФункциональнаяОпция': 'FunctionalOption',
    'ПараметрФункциональныхОпций': 'FunctionalOptionsParameter',
    'ОпределяемыйТип': 'DefinedType', 'Подсистема': 'Subsystem',
    'ЭлементСтиля': 'StyleItem', 'СервисИнтеграции': 'IntegrationService',
    # Russian plural
    'Справочники': 'Catalog', 'Документы': 'Document', 'Перечисления': 'Enum',
    'Константы': 'Constant', 'Отчёты': 'Report', 'Отчеты': 'Report',
    'Обработки': 'DataProcessor', 'РегистрыСведений': 'InformationRegister',
    'РегистрыНакопления': 'AccumulationRegister', 'РегистрыБухгалтерии': 'AccountingRegister',
    'РегистрыРасчёта': 'CalculationRegister', 'РегистрыРасчета': 'CalculationRegister',
    'ПланыСчетов': 'ChartOfAccounts', 'ПланыВидовХарактеристик': 'ChartOfCharacteristicTypes',
    'ПланыВидовРасчёта': 'ChartOfCalculationTypes', 'ПланыВидовРасчета': 'ChartOfCalculationTypes',
    'БизнесПроцессы': 'BusinessProcess', 'Задачи': 'Task',
    'ПланыОбмена': 'ExchangePlan', 'ЖурналыДокументов': 'DocumentJournal',
    'ОбщиеМодули': 'CommonModule', 'ОбщиеКоманды': 'CommonCommand',
    'ОбщиеФормы': 'CommonForm', 'ОбщиеКартинки': 'CommonPicture',
    'ОбщиеМакеты': 'CommonTemplate', 'ОбщиеРеквизиты': 'CommonAttribute',
    'ГруппыКоманд': 'CommandGroup', 'Роли': 'Role',
    'ПараметрыСеанса': 'SessionParameter', 'КритерииОтбора': 'FilterCriterion',
    'ПакетыXDTO': 'XDTOPackage', 'ВебСервисы': 'WebService',
    'HTTPСервисы': 'HTTPService', 'WSСсылки': 'WSReference',
    'ПодпискиНаСобытия': 'EventSubscription', 'РегламентныеЗадания': 'ScheduledJob',
    'ХранилищаНастроек': 'SettingsStorage', 'ФункциональныеОпции': 'FunctionalOption',
    'ОпределяемыеТипы': 'DefinedType', 'Подсистемы': 'Subsystem',
    'ЭлементыСтиля': 'StyleItem', 'СервисыИнтеграции': 'IntegrationService',
}


def normalize_content_ref(ref):
    if not ref or '.' not in ref:
        return ref
    dot_idx = ref.index('.')
    type_part = ref[:dot_idx]
    name_part = ref[dot_idx + 1:]
    if type_part in CONTENT_TYPE_MAP:
        type_part = CONTENT_TYPE_MAP[type_part]
    return f'{type_part}.{name_part}'


def localname(el):
    return etree.QName(el.tag).localname


def info(msg):
    print(f"[INFO] {msg}")


def warn(msg):
    print(f"[WARN] {msg}")


def get_child_indent(container):
    """Detect indentation of children inside a container element."""
    if container.text and "\n" in container.text:
        after_nl = container.text.rsplit("\n", 1)[-1]
        if after_nl and not after_nl.strip():
            return after_nl
    for child in container:
        if child.tail and "\n" in child.tail:
            after_nl = child.tail.rsplit("\n", 1)[-1]
            if after_nl and not after_nl.strip():
                return after_nl
    # Fallback: count depth
    depth = 0
    current = container
    while current is not None:
        depth += 1
        current = current.getparent()
    return "\t" * depth


def insert_before_closing(container, new_el, child_indent):
    """Insert new_el before the closing tag of container, with proper indentation."""
    children = list(container)
    if len(children) == 0:
        # Empty element: set text to newline+indent, tail of new_el to newline+parent_indent
        parent_indent = child_indent[:-1] if len(child_indent) > 0 else ""
        container.text = "\r\n" + child_indent
        new_el.tail = "\r\n" + parent_indent
        container.append(new_el)
    else:
        last = children[-1]
        new_el.tail = last.tail
        last.tail = "\r\n" + child_indent
        container.append(new_el)


def remove_with_indent(el):
    """Remove element and clean up surrounding whitespace."""
    parent = el.getparent()
    prev = el.getprevious()
    if prev is not None:
        # Transfer el.tail to prev.tail
        if el.tail and el.tail.strip() == "":
            pass  # just drop extra whitespace
        prev.tail = el.tail if el.tail and el.tail.strip() else (prev.tail or "")
        # Actually try to keep the prev's tail as the closing indent
        # Better approach: set prev.tail to what el.tail was (newline+indent of next or closing)
        if el.tail:
            prev.tail = el.tail
    else:
        # First child: adjust parent.text
        if el.tail:
            parent.text = el.tail
    parent.remove(el)


def expand_self_closing(container, parent_indent):
    """If container is self-closing (no children, no text), add closing whitespace."""
    if len(container) == 0 and not (container.text and container.text.strip()):
        container.text = "\r\n" + parent_indent


def import_fragment(xml_string, doc_root):
    """Parse an XML fragment in the MD namespace context and return elements."""
    wrapper = (
        f'<_W xmlns="{MD_NS}" xmlns:xsi="{XSI_NS}" xmlns:v8="{V8_NS}" '
        f'xmlns:xr="{XR_NS}" xmlns:xs="{XS_NS}">{xml_string}</_W>'
    )
    frag = etree.fromstring(wrapper.encode("utf-8"))
    nodes = []
    for child in frag:
        nodes.append(child)
    return nodes


def parse_value_list(val, op_name):
    """Parse a string or JSON array into a list of strings."""
    if isinstance(val, list):
        # A definition-file value may arrive as a list; the .ps1 stringifies it first.
        return [str(item) for item in val]
    val = (val or "").strip()
    if val.startswith("["):
        arr = json_input(val, f"-Value for operation '{op_name}'",
                         "a JSON array of object names", inline=True)
        return [str(item) for item in arr]
    return [val]


def save_xml_bom(tree, path):
    eol = xml_eol.target_eol(path)
    xml_eol.normalise_layout(tree)
    xml_bytes = etree.tostring(tree, xml_declaration=True, encoding="UTF-8")
    xml_bytes = xml_bytes.replace(b"<?xml version='1.0' encoding='UTF-8'?>", b'<?xml version="1.0" encoding="utf-8"?>')
    # No final newline is added: the .ps1 writer does not add one either, and the canon of a
    # new file has none.
    xml_bytes = xml_eol.apply(xml_bytes, eol)
    with open(path, "wb") as f:
        f.write(b"\xef\xbb\xbf")
        f.write(xml_bytes)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Edit existing 1C subsystem XML", allow_abbrev=False)
    parser.add_argument("-SubsystemPath", "-Path", required=True)
    parser.add_argument("-DefinitionFile", default=None)
    parser.add_argument("-Operation", default=None, choices=["add-content", "remove-content", "add-child", "remove-child", "set-property"])
    parser.add_argument("-Value", default=None)
    parser.add_argument("-NoValidate", action="store_true")
    args = parser.parse_args()

    # --- Mode validation ---
    if args.DefinitionFile and args.Operation:
        print("Cannot use both -DefinitionFile and -Operation", file=sys.stderr)
        sys.exit(1)
    if not args.DefinitionFile and not args.Operation:
        print("Either -DefinitionFile or -Operation is required", file=sys.stderr)
        sys.exit(1)

    # --- Validator preflight (Local hardening): fail before the first write ---
    # The .ps1 saves the subsystem and only then reports a missing sibling validator; this
    # port refuses first, so a missing validator leaves no file and no directory.
    # -NoValidate is the explicit escape; a non-zero ACTUAL validation stays post-write.
    validate_script = None
    if not args.NoValidate:
        validate_script = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                        "subsystem-validate.py"))
        if not os.path.isfile(validate_script):
            print(f"[ERROR] subsystem-validate не найден по пути {validate_script}. Запуск "
                  f"остановлен до записи: используйте -NoValidate, чтобы выполнить правку без "
                  f"проверки.", file=sys.stderr)
            sys.exit(1)

    # --- Resolve path ---
    subsystem_path = args.SubsystemPath
    if not os.path.isabs(subsystem_path):
        subsystem_path = os.path.join(os.getcwd(), subsystem_path)

    if os.path.isdir(subsystem_path):
        dir_name = os.path.basename(subsystem_path)
        candidate = os.path.join(subsystem_path, f"{dir_name}.xml")
        sibling = os.path.join(os.path.dirname(subsystem_path), f"{dir_name}.xml")
        if os.path.isfile(candidate):
            subsystem_path = candidate
        elif os.path.isfile(sibling):
            subsystem_path = sibling
        else:
            print(f"No {dir_name}.xml found in directory or as sibling", file=sys.stderr)
            sys.exit(1)

    if not os.path.isfile(subsystem_path):
        fn = os.path.splitext(os.path.basename(subsystem_path))[0]
        pd = os.path.dirname(subsystem_path)
        if fn == os.path.basename(pd):
            c = os.path.join(os.path.dirname(pd), f"{fn}.xml")
            if os.path.isfile(c):
                subsystem_path = c

    if not os.path.isfile(subsystem_path):
        print(f"File not found: {subsystem_path}", file=sys.stderr)
        sys.exit(1)

    resolved_path = os.path.abspath(subsystem_path)

    support_guard.assert_edit_allowed(resolved_path, "editable")

    # --- Load XML ---
    xml_parser = etree.XMLParser(remove_blank_text=False)
    tree = etree.parse(resolved_path, xml_parser)
    xml_root = tree.getroot()
    format_version = xml_root.get("version") or "2.17"

    add_count = 0
    remove_count = 0
    modify_count = 0
    # Local hardening: add-child sidecars are only collected here; they are flushed after the
    # whole operation list has succeeded, so a later invalid operation leaves no stub/dir.
    pending_children = []

    # --- Detect structure ---
    sub = None
    for child in xml_root:
        if isinstance(child.tag, str) and localname(child) == "Subsystem":
            sub = child
            break
    if sub is None:
        print("No <Subsystem> element found", file=sys.stderr)
        sys.exit(1)

    props_el = None
    child_objs_el = None
    for child in sub:
        if not isinstance(child.tag, str):
            continue
        if localname(child) == "Properties":
            props_el = child
        if localname(child) == "ChildObjects":
            child_objs_el = child

    obj_name = ""
    if props_el is not None:
        for child in props_el:
            if isinstance(child.tag, str) and localname(child) == "Name":
                obj_name = (child.text or "").strip()
                break
    info(f"Subsystem: {obj_name}")

    # --- Operations ---
    def do_add_content(items):
        nonlocal add_count
        props_indent = get_child_indent(props_el)
        content_el = None
        for child in props_el:
            if isinstance(child.tag, str) and localname(child) == "Content":
                content_el = child
                break
        # Content is the last element in Properties per the XSD; a scaffold without it
        # (a borrowed or an older dump) must not block the edit — create it in place.
        if content_el is None:
            content_el = etree.Element(f"{{{MD_NS}}}Content")
            insert_before_closing(props_el, content_el, props_indent)
            info("Created <Content> element")

        existing = set()
        for child in content_el:
            if isinstance(child.tag, str) and localname(child) == "Item":
                existing.add((child.text or "").strip())

        if len(content_el) == 0 and not (content_el.text and content_el.text.strip()):
            expand_self_closing(content_el, props_indent)
        content_indent = get_child_indent(content_el)

        for raw_item in items:
            item = normalize_content_ref(raw_item)
            if item != raw_item:
                print(f'[NORM] Content: {raw_item} -> {item}')
            if item in existing:
                warn(f"Content already contains: {item}")
                continue
            frag_xml = f'<xr:Item xsi:type="xr:MDObjectRef">{item}</xr:Item>'
            nodes = import_fragment(frag_xml, xml_root)
            if nodes:
                insert_before_closing(content_el, nodes[0], content_indent)
                add_count += 1
                info(f"Added content: {item}")

    def do_remove_content(items):
        nonlocal remove_count
        content_el = None
        for child in props_el:
            if isinstance(child.tag, str) and localname(child) == "Content":
                content_el = child
                break
        if content_el is None:
            # No <Content> means the content is empty: nothing to delete, nothing to fail.
            for item in items:
                warn(f"Content item not found: {item}")
            return

        for item in items:
            found = False
            for child in list(content_el):
                if isinstance(child.tag, str) and localname(child) == "Item" and (child.text or "").strip() == item:
                    remove_with_indent(child)
                    remove_count += 1
                    info(f"Removed content: {item}")
                    found = True
                    break
            if not found:
                warn(f"Content item not found: {item}")

    def do_add_child(child_name):
        nonlocal add_count
        child_name = ensure_metadata_identifier(child_name, "Child subsystem name")
        if child_objs_el is None:
            print("No <ChildObjects> element found", file=sys.stderr)
            sys.exit(1)

        for child in child_objs_el:
            if isinstance(child.tag, str) and localname(child) == "Subsystem" and (child.text or "").strip() == child_name:
                warn(f"ChildObjects already contains: {child_name}")
                return

        sub_indent = get_child_indent(sub)
        if len(child_objs_el) == 0 and not (child_objs_el.text and child_objs_el.text.strip()):
            expand_self_closing(child_objs_el, sub_indent)
        ci = get_child_indent(child_objs_el)

        new_el = etree.SubElement(child_objs_el, f"{{{MD_NS}}}Subsystem")
        # Actually we need to use insert_before_closing pattern
        child_objs_el.remove(new_el)
        new_el = etree.Element(f"{{{MD_NS}}}Subsystem")
        new_el.text = child_name
        insert_before_closing(child_objs_el, new_el, ci)
        add_count += 1
        info(f"Added child subsystem: {child_name}")

        # Local hardening: the stub is a sidecar of a successful run, not of an operation.
        if child_name not in pending_children:
            pending_children.append(child_name)

    def do_remove_child(child_name):
        nonlocal remove_count
        child_name = str(child_name)
        # Local hardening: a child added and removed again in one batch must not leave an
        # orphan stub — the queue is the net intent, so a removal drops a pending add.
        if child_name in pending_children:
            pending_children.remove(child_name)
        if child_objs_el is None:
            print("No <ChildObjects> element found", file=sys.stderr)
            sys.exit(1)

        found = False
        for child in list(child_objs_el):
            if isinstance(child.tag, str) and localname(child) == "Subsystem" and (child.text or "").strip() == child_name:
                remove_with_indent(child)
                remove_count += 1
                info(f"Removed child subsystem: {child_name}")
                found = True
                break
        if not found:
            warn(f"Child subsystem not found: {child_name}")

    def do_set_property(json_val):
        nonlocal modify_count
        prop_def = json_val if isinstance(json_val, dict) else json_input(
            json_val, "-Value for operation 'set-property'", "a JSON object {name, value}",
            inline=True)
        prop_name = str(prop_def.get("name", ""))
        prop_value = str(prop_def.get("value", ""))

        prop_el = None
        for child in props_el:
            if isinstance(child.tag, str) and localname(child) == prop_name:
                prop_el = child
                break
        if prop_el is None:
            print(f"Property '{prop_name}' not found in Properties", file=sys.stderr)
            sys.exit(1)

        bool_props = ["IncludeInCommandInterface", "UseOneCommand", "IncludeHelpInContents"]
        if prop_name in bool_props:
            prop_el.text = prop_value.lower()
            # Clear children
            for ch in list(prop_el):
                prop_el.remove(ch)
            modify_count += 1
            info(f"Set {prop_name} = {prop_value}")
            return

        ml_props = ["Synonym", "Explanation"]
        if prop_name in ml_props:
            if not prop_value:
                # Clear - make self-closing
                for ch in list(prop_el):
                    prop_el.remove(ch)
                prop_el.text = None
                modify_count += 1
                info(f"Cleared {prop_name}")
            else:
                for ch in list(prop_el):
                    prop_el.remove(ch)
                indent = get_child_indent(props_el)

                item_el = etree.SubElement(prop_el, f"{{{V8_NS}}}item")
                lang_el = etree.SubElement(item_el, f"{{{V8_NS}}}lang")
                lang_el.text = "ru"
                content_el = etree.SubElement(item_el, f"{{{V8_NS}}}content")
                content_el.text = prop_value

                # Set whitespace
                prop_el.text = "\r\n" + indent + "\t"
                item_el.text = "\r\n" + indent + "\t\t"
                lang_el.tail = "\r\n" + indent + "\t\t"
                content_el.tail = "\r\n" + indent + "\t"
                item_el.tail = "\r\n" + indent

                modify_count += 1
                info(f'Set {prop_name} = "{prop_value}"')
            return

        if prop_name == "Comment":
            for ch in list(prop_el):
                prop_el.remove(ch)
            if not prop_value:
                prop_el.text = None
            else:
                prop_el.text = prop_value
            modify_count += 1
            info(f'Set Comment = "{prop_value}"')
            return

        if prop_name == "Picture":
            for ch in list(prop_el):
                prop_el.remove(ch)
            if not prop_value:
                prop_el.text = None
            else:
                indent = get_child_indent(props_el)
                ref_el = etree.SubElement(prop_el, f"{{{XR_NS}}}Ref")
                ref_el.text = prop_value
                load_el = etree.SubElement(prop_el, f"{{{XR_NS}}}LoadTransparent")
                load_el.text = "false"
                prop_el.text = "\r\n" + indent + "\t"
                ref_el.tail = "\r\n" + indent + "\t"
                load_el.tail = "\r\n" + indent
            modify_count += 1
            info(f'Set Picture = "{prop_value}"')
            return

        # Generic text property
        for ch in list(prop_el):
            prop_el.remove(ch)
        prop_el.text = prop_value
        modify_count += 1
        info(f'Set {prop_name} = "{prop_value}"')

    # --- Execute operations ---
    operations = []
    if args.DefinitionFile:
        def_file = args.DefinitionFile
        if not os.path.isabs(def_file):
            def_file = os.path.join(os.getcwd(), def_file)
        ops = json_input(read_json_input_file(def_file), def_file)
        operations = definition_operations(ops, def_file)
    else:
        operations = [{"operation": args.Operation, "value": args.Value or ""}]

    for op in operations:
        op_name = op.get("operation", args.Operation or "")
        op_value = op.get("value")
        if op_value is None:
            op_value = args.Value or ""

        if op_name == "add-content":
            do_add_content(parse_value_list(op_value, op_name))
        elif op_name == "remove-content":
            do_remove_content(parse_value_list(op_value, op_name))
        elif op_name == "add-child":
            do_add_child(op_value)
        elif op_name == "remove-child":
            do_remove_child(op_value)
        elif op_name == "set-property":
            do_set_property(op_value)
        else:
            print(f"Unknown operation: {op_name}", file=sys.stderr)
            sys.exit(1)

    # --- Preflight of every deferred sidecar BEFORE the parent save (Local hardening) ---
    # All derived paths are resolved and every stub text is generated here, so a symlinked
    # Subsystems directory or a name problem refuses while the parent file is still untouched.
    # Guarantee: expected preflight refusals (bad input, unknown operation, missing validator,
    # confinement) leave no stub and no directory. A filesystem error during the flush after
    # the parent save is NOT rolled back — that is a plain IO failure, not a refusal.
    parent_dir = os.path.dirname(resolved_path)
    parent_base_name = os.path.splitext(os.path.basename(resolved_path))[0]
    object_dir = os.path.join(parent_dir, parent_base_name)
    child_subs_dir = os.path.join(object_dir, 'Subsystems')
    pending_stubs = []
    if pending_children:
        assert_confined(child_subs_dir, object_dir, "Subsystems directory")
        for child_name in pending_children:
            child_xml = os.path.join(child_subs_dir, f'{child_name}.xml')
            if not os.path.exists(child_xml):
                pending_stubs.append((child_xml, child_subsystem_stub_text(child_name, format_version)))

    # --- Save: the first write of the run ---
    save_xml_bom(tree, resolved_path)
    info(f"Saved: {resolved_path}")

    # Flush the deferred sidecars (paths and texts were validated above).
    if pending_stubs:
        if not os.path.exists(child_subs_dir):
            os.makedirs(child_subs_dir, exist_ok=True)
            info(f"Created directory: {child_subs_dir}")
        for child_xml, stub_text in pending_stubs:
            if not os.path.exists(child_xml):
                write_utf8_bom(child_xml, stub_text)
                info(f"Created stub: {child_xml}")

    # --- Auto-validate ---
    # Local: the validator is the sibling subsystem-validate.py. A missing sibling or a
    # non-zero validator exit is the run's result: the edit is already written.
    validate_exit_code = 0
    if not args.NoValidate:
        validate_script = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                        "subsystem-validate.py"))
        print()
        print("--- Running subsystem-validate ---")
        completed = subprocess.run([sys.executable, validate_script,
                                    "-SubsystemPath", resolved_path])
        validate_exit_code = completed.returncode
        if validate_exit_code != 0:
            print(f"[ERROR] subsystem-validate завершился с кодом {validate_exit_code}: "
                  f"изменение записано, но проверка не пройдена. Разберите вывод выше перед "
                  f"загрузкой в базу.", file=sys.stderr)

    # --- Summary ---
    print()
    print("=== subsystem-edit summary ===")
    print(f"  Subsystem: {obj_name}")
    print(f"  Added:     {add_count}")
    print(f"  Removed:   {remove_count}")
    print(f"  Modified:  {modify_count}")
    if validate_exit_code != 0:
        sys.exit(validate_exit_code)
    sys.exit(0)


if __name__ == "__main__":
    main()
