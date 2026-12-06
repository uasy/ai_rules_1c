#!/usr/bin/env python3
# subsystem-compile v1.40 — Create 1C subsystem from JSON definition
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Synced with subsystem-compile.ps1 v1.40 (upstream 7e66636): lenient DSL booleans,
#        BOM/UTF-16/strict-UTF-8 JSON input with one-line diagnostics, element-text escaping
#        (quotes stay raw), the Bot content type, the external object root in the format
#        lookup, the xmlns:pal namespace of format 2.21, canonical registration of the new
#        subsystem in the parent <ChildObjects> (canonical type order in Configuration.xml,
#        the document's own indentation, the parent file's bytes otherwise untouched), the
#        files written without a final newline, and the validator exit code as the result.
# Local: keeps the target file's line endings and adds no "&#13;" when it rewrites an
#        existing XML file (tools/_shared/xml_eol.py); the validator is the sibling
#        subsystem-validate.py, not the upstream ../../subsystem-validate path.
# Upstream v1.40 changes only the nested PowerShell launch (`-ExecutionPolicy Bypass`);
#        this peer calls the sibling .py validator directly, so its behaviour is unchanged.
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


def format_rank(ver):
    """"2.20" -> 220; 0 means malformed (string comparison would put 2.9 above 2.17)."""
    m = re.match(r'^(\d+)\.(\d+)$', ver or '')
    if not m:
        return 0
    return int(m.group(1)) * 100 + int(m.group(2))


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
    """BOM-declared encoding, else strict UTF-8; a cp1251 file must not silently replace
    Cyrillic with U+FFFD and still parse."""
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


# Local hardening: a metadata name becomes a file name and a directory name. The .ps1
# interpolates it as is, so a traversal/absolute value would write outside OutputDir; the
# port refuses anything but a 1C identifier before the first write (Cyrillic is valid).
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


def dsl_bool(value, key, default):
    """true|да|истина|1 / false|нет|ложь|0 (case-insensitive; 1/0 also numbers), else exit 1."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        t = value.strip().lower()
        if t in ("true", "да", "истина", "1"):
            return True
        if t in ("false", "нет", "ложь", "0"):
            return False
    elif isinstance(value, (int, float)):
        if value == 1:
            return True
        if value == 0:
            return False
    shown = f'"{value}"' if isinstance(value, str) else f"{value}"
    print(f"[ERROR] {key} = {shown}: expected true or false", file=sys.stderr)
    sys.exit(1)


def get_dsl_bool(obj, keys, default):
    if not isinstance(obj, dict):
        return default
    for key in keys:
        if key in obj:
            return dsl_bool(obj[key], key, default)
    return default


def esc_xml_text(s):
    """Element text escape: & < > only; the platform keeps the quote and apostrophe raw."""
    return s.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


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
    """Namespace declarations; 2.21 (8.5) inserts xmlns:pal after lf, before style — the
    platform keeps the declarations alphabetical, so appending it would not do."""
    if format_rank(format_version) >= 221:
        return XMLNS_BASE.replace(' xmlns:style=', PALETTE_NS + ' xmlns:style=')
    return XMLNS_BASE


def detect_format_version(d):
    while d:
        # An autonomous external processor/report root carries its own version stamp; without
        # this a form/layout created inside it would be written as 2.17.
        ext_path = d + ".xml"
        if os.path.isfile(ext_path):
            with open(ext_path, "r", encoding="utf-8-sig", errors="replace") as f:
                ext_head = f.read(2000)
            ext_version = re.search(r'<MetaDataObject[^>]+version="(\d+\.\d+)"', ext_head)
            if re.search(r'<(ExternalDataProcessor|ExternalReport)[ >]', ext_head) and ext_version:
                return ext_version.group(1)
        cfg_path = os.path.join(d, "Configuration.xml")
        if os.path.isfile(cfg_path):
            # The slice length is counted in CHARACTERS: the file size is in BYTES, and on
            # Cyrillic a short Configuration.xml otherwise raised an exception.
            with open(cfg_path, "r", encoding="utf-8-sig", errors="replace") as f:
                head = f.read(2000)
            m = re.search(r'<MetaDataObject[^>]+version="(\d+\.\d+)"', head)
            if m:
                return m.group(1)
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return "2.17"


def emit_mltext(lines, indent, tag, text):
    if not text:
        lines.append(f"{indent}<{tag}/>")
        return
    lines.append(f"{indent}<{tag}>")
    lines.append(f"{indent}\t<v8:item>")
    lines.append(f"{indent}\t\t<v8:lang>ru</v8:lang>")
    lines.append(f"{indent}\t\t<v8:content>{esc_xml_text(text)}</v8:content>")
    lines.append(f"{indent}\t</v8:item>")
    lines.append(f"{indent}</{tag}>")


def new_uuid():
    return str(uuid.uuid4())


def write_utf8_bom(path, content):
    # The emitted XML carries no final newline (Configurator canon); an existing target keeps
    # its own EOL style through xml_eol.
    content = xml_eol.apply(content, xml_eol.target_eol(path)).rstrip("\r\n")
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        f.write(content)


def split_camel_case(name):
    if not name:
        return name
    result = re.sub(r'([a-z\u0430-\u044f\u0451])([A-Z\u0410-\u042f\u0401])', r'\1 \2', name)
    if len(result) > 1:
        result = result[0] + result[1:].lower()
    return result


def write_child_subsystem_stub(child_path, child_name, format_version):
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
    write_utf8_bom(child_path, '\n'.join(lines) + '\n')


MD_NS_CONST = "http://v8.1c.ru/8.3/MDClasses"

# Canonical type order of <ChildObjects> (docs/1c-configuration-spec.md). Needed so a new type
# group lands in its place: otherwise the platform reorders it on the first export and gives a
# diff for no reason.
CHILD_OBJECT_TYPES = [
    "Language", "Subsystem", "StyleItem", "Style",
    "CommonPicture", "SessionParameter", "Role", "CommonTemplate",
    "FilterCriterion", "CommonModule", "CommonAttribute", "ExchangePlan",
    "XDTOPackage", "WebService", "HTTPService", "WSReference",
    "EventSubscription", "ScheduledJob", "SettingsStorage", "FunctionalOption",
    "FunctionalOptionsParameter", "DefinedType", "Bot", "PaletteColor", "CommonCommand", "CommandGroup",
    "Constant", "CommonForm", "Catalog", "Document",
    "DocumentNumerator", "Sequence", "DocumentJournal", "Enum",
    "Report", "DataProcessor", "InformationRegister", "AccumulationRegister",
    "ChartOfCharacteristicTypes", "ChartOfAccounts", "AccountingRegister",
    "ChartOfCalculationTypes", "CalculationRegister",
    "BusinessProcess", "Task", "ExternalDataSource", "IntegrationService",
]


def register_in_child_objects(parent_xml_path, parent_tag, child_tag, child_name):
    """Register *child_name* in the parent's <ChildObjects> by RAW-TEXT insertion.

    Serialising the DOM would rewrite the whole file (encoding case, `<a />` instead of
    `<a/>`); the text insertion keeps its bytes otherwise intact. The DOM parse above is
    read-only. Returns added | already | no-childobj | no-config.
    """
    if not os.path.isfile(parent_xml_path):
        return "no-config"

    with open(parent_xml_path, "rb") as handle:
        raw_bytes = handle.read()
    document = etree.parse(parent_xml_path, etree.XMLParser(remove_blank_text=False))

    parent_el = next((el for el in document.iter()
                      if isinstance(el.tag, str) and etree.QName(el).localname == parent_tag), None)
    child_objects = parent_el.find(f"{{{MD_NS_CONST}}}ChildObjects") if parent_el is not None else None
    if child_objects is None:
        return "no-childobj"
    for child in child_objects:
        if not isinstance(child.tag, str):
            continue
        if etree.QName(child).localname == child_tag and \
                "".join(child.itertext()).casefold() == child_name.casefold():
            return "already"

    text = raw_bytes.decode("utf-8-sig")
    eol = "\r\n" if "\r\n" in text else "\n"
    entry = f"<{child_tag}>{esc_xml_text(child_name)}</{child_tag}>"

    empty = re.search(r'<ChildObjects\s*/>', text)
    if empty:
        replacement = f"<ChildObjects>{eol}\t\t\t{entry}{eol}\t\t</ChildObjects>"
        text = text[:empty.start()] + replacement + text[empty.end():]
    else:
        # In Configuration.xml the subsystem goes before the first group of a type that is
        # later in the canonical order: that puts it both into the canonical order and at the
        # end of its own group when the group already exists. Appending to the end of the
        # block is wrong twice: the platform reorders a new group on the first export, and an
        # existing group would be left, since the subsystem would travel past later types.
        # In a nested Subsystem.xml the type order does not apply — the child is always one.
        anchor = None
        if parent_tag == "Configuration" and child_tag in CHILD_OBJECT_TYPES:
            own_idx = CHILD_OBJECT_TYPES.index(child_tag)
            for match in re.finditer(r'(?m)^([ \t]*)<(\w+)>[^<]*</\2>', text):
                other = match.group(2)
                if other in CHILD_OBJECT_TYPES and CHILD_OBJECT_TYPES.index(other) > own_idx:
                    anchor = match
                    break
        if anchor:
            text = (text[:anchor.start()] + anchor.group(1) + entry + eol
                    + text[anchor.start():])
        else:
            # The insertion indent is the closing tag's indent + one level: a bare
            # '</ChildObjects>' substitution would double the line's existing indent.
            closing = re.search(r'([ \t]*)</ChildObjects>', text)
            if not closing:
                return "no-childobj"
            text = (text[:closing.start()] + closing.group(1) + "\t" + entry + eol
                    + closing.group(1) + "</ChildObjects>" + text[closing.end():])

    with open(parent_xml_path, "wb") as handle:
        handle.write(b"\xef\xbb\xbf" + text.encode("utf-8"))
    return "added"


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description='Compile 1C subsystem from JSON definition', allow_abbrev=False)
    parser.add_argument('-DefinitionFile', type=str, default=None)
    parser.add_argument('-Value', type=str, default=None)
    parser.add_argument('-OutputDir', type=str, required=True)
    parser.add_argument('-Parent', type=str, default=None)
    parser.add_argument('-NoValidate', action='store_true', default=False)
    args = parser.parse_args()

    # --- 1. Load JSON ---
    if args.DefinitionFile and args.Value:
        print("Cannot use both -DefinitionFile and -Value", file=sys.stderr)
        sys.exit(1)
    if not args.DefinitionFile and not args.Value:
        print("Either -DefinitionFile or -Value is required", file=sys.stderr)
        sys.exit(1)

    if args.DefinitionFile:
        def_file = args.DefinitionFile
        if not os.path.isabs(def_file):
            def_file = os.path.join(os.getcwd(), def_file)
        if not os.path.exists(def_file):
            print(f"Definition file not found: {def_file}", file=sys.stderr)
            sys.exit(1)
        json_text = read_json_input_file(def_file)
        json_source = def_file
        json_inline = False
    else:
        json_text = args.Value
        json_source = "-Value"
        json_inline = True

    defn = json_input(json_text, json_source, inline=json_inline)
    if not isinstance(defn, dict):
        # The .ps1 reads $def.name and then reports the missing field; a scalar root must not
        # become an AttributeError stack trace here.
        print("JSON must have 'name' field", file=sys.stderr)
        sys.exit(1)

    if not defn.get('name'):
        print("JSON must have 'name' field", file=sys.stderr)
        sys.exit(1)

    obj_name = str(defn['name'])
    ensure_metadata_identifier(obj_name, "Subsystem name")

    # Resolve OutputDir
    output_dir = args.OutputDir
    if not os.path.isabs(output_dir):
        output_dir = os.path.join(os.getcwd(), output_dir)

    support_guard.assert_edit_allowed(output_dir, "editable")

    # --- 2. Content type normalization (plural→singular, Russian→English) ---
    CONTENT_TYPE_MAP = {
        # Plural English → Singular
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
        # Russian singular → English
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
        'ОпределяемыйТип': 'DefinedType', 'НумераторДокументов': 'DocumentNumerator',
        'Последовательность': 'Sequence', 'Подсистема': 'Subsystem',
        'ЭлементСтиля': 'StyleItem', 'СервисИнтеграции': 'IntegrationService',
        # Russian plural → English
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

    format_version = detect_format_version(output_dir)

    # --- 3. Resolve defaults ---
    synonym = str(defn['synonym']) if defn.get('synonym') else split_camel_case(obj_name)
    comment = str(defn['comment']) if defn.get('comment') else ''
    include_help_in_contents = 'true'
    include_in_ci = 'true' if get_dsl_bool(defn, ['includeInCommandInterface'], True) else 'false'
    use_one_command = 'true' if get_dsl_bool(defn, ['useOneCommand'], False) else 'false'
    explanation = str(defn['explanation']) if defn.get('explanation') else ''
    picture = str(defn['picture']) if defn.get('picture') else ''

    # Synonym: accept "objects" as alias for "content"
    if not defn.get('content') and defn.get('objects'):
        defn['content'] = defn['objects']

    content_items = []
    normalized_count = 0
    if defn.get('content'):
        for c in defn['content']:
            raw = str(c)
            normalized = normalize_content_ref(raw)
            if normalized != raw:
                print(f'[NORM] Content: {raw} -> {normalized}')
                normalized_count += 1
            content_items.append(normalized)
    if normalized_count > 0:
        print(f'[INFO] Normalized {normalized_count} content reference(s) to singular English form')

    children = []
    if defn.get('children'):
        for ch in defn['children']:
            children.append(ensure_metadata_identifier(ch, "Child subsystem name"))

    # --- 3. Build XML ---
    uid = new_uuid()
    lines = []

    lines.append('<?xml version="1.0" encoding="UTF-8"?>')
    lines.append(f'<MetaDataObject {xmlns_declarations(format_version)} '
                 f'version="{format_version}">')
    lines.append(f'\t<Subsystem uuid="{uid}">')
    lines.append('\t\t<Properties>')

    # Name
    lines.append(f'\t\t\t<Name>{esc_xml_text(obj_name)}</Name>')

    # Synonym
    emit_mltext(lines, '\t\t\t', 'Synonym', synonym)

    # Comment
    if comment:
        lines.append(f'\t\t\t<Comment>{esc_xml_text(comment)}</Comment>')
    else:
        lines.append('\t\t\t<Comment/>')

    # Boolean properties
    lines.append(f'\t\t\t<IncludeHelpInContents>{include_help_in_contents}</IncludeHelpInContents>')
    lines.append(f'\t\t\t<IncludeInCommandInterface>{include_in_ci}</IncludeInCommandInterface>')
    lines.append(f'\t\t\t<UseOneCommand>{use_one_command}</UseOneCommand>')

    # Explanation
    emit_mltext(lines, '\t\t\t', 'Explanation', explanation)

    # Picture
    if picture:
        lines.append('\t\t\t<Picture>')
        lines.append(f'\t\t\t\t<xr:Ref>{picture}</xr:Ref>')
        lines.append('\t\t\t\t<xr:LoadTransparent>false</xr:LoadTransparent>')
        lines.append('\t\t\t</Picture>')
    else:
        lines.append('\t\t\t<Picture/>')

    # Content
    if len(content_items) > 0:
        lines.append('\t\t\t<Content>')
        for item in content_items:
            lines.append(f'\t\t\t\t<xr:Item xsi:type="xr:MDObjectRef">{esc_xml_text(item)}</xr:Item>')
        lines.append('\t\t\t</Content>')
    else:
        lines.append('\t\t\t<Content/>')

    lines.append('\t\t</Properties>')

    # ChildObjects
    if len(children) > 0:
        lines.append('\t\t<ChildObjects>')
        for ch in children:
            lines.append(f'\t\t\t<Subsystem>{esc_xml_text(ch)}</Subsystem>')
        lines.append('\t\t</ChildObjects>')
    else:
        lines.append('\t\t<ChildObjects/>')

    lines.append('\t</Subsystem>')
    lines.append('</MetaDataObject>')

    # --- Validator preflight (Local hardening): fail before the first write ---
    # The .ps1 writes the files and only then reports a missing sibling validator; this port
    # refuses first, so a missing validator leaves no file and no directory. -NoValidate is
    # the explicit escape. A non-zero result of the ACTUAL validation stays post-write.
    validate_script = None
    if not args.NoValidate:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        validate_script = os.path.normpath(os.path.join(script_dir, 'subsystem-validate.py'))
        if not os.path.isfile(validate_script):
            print(f"[ERROR] subsystem-validate не найден по пути {validate_script}. Запуск "
                  f"остановлен до записи: используйте -NoValidate, чтобы выполнить сборку без "
                  f"проверки.", file=sys.stderr)
            sys.exit(1)

    # --- 4. Write files ---
    parent = args.Parent

    if parent:
        # Nested subsystem
        if not os.path.isabs(parent):
            parent = os.path.join(os.getcwd(), parent)
        if not os.path.exists(parent):
            print(f"Parent subsystem not found: {parent}", file=sys.stderr)
            sys.exit(1)
        parent_dir = os.path.dirname(parent)
        parent_base_name = os.path.splitext(os.path.basename(parent))[0]
        subs_dir = os.path.join(parent_dir, parent_base_name, 'Subsystems')
    else:
        # Top-level subsystem
        subs_dir = os.path.join(output_dir, 'Subsystems')

    # Local hardening: a symlinked Subsystems directory must not redirect the write outside
    # the object (top-level: outside OutputDir).
    if parent:
        assert_confined(subs_dir, os.path.join(parent_dir, parent_base_name), "Subsystems directory")
    else:
        assert_confined(subs_dir, output_dir, "Subsystems directory")

    os.makedirs(subs_dir, exist_ok=True)

    target_xml = os.path.join(subs_dir, f'{obj_name}.xml')

    # Write XML
    xml_content = '\n'.join(lines) + '\n'
    write_utf8_bom(target_xml, xml_content)
    print(f"[OK] Created: {target_xml}")

    # Create subdirectory and stub files for children if they exist
    if len(children) > 0:
        child_subs_dir = os.path.join(subs_dir, obj_name, 'Subsystems')
        if not os.path.exists(child_subs_dir):
            os.makedirs(child_subs_dir, exist_ok=True)
            print(f"[OK] Created directory: {child_subs_dir}")
        seen = set()
        for ch in children:
            if ch in seen:
                continue
            seen.add(ch)
            child_xml = os.path.join(child_subs_dir, f'{ch}.xml')
            if not os.path.exists(child_xml):
                write_child_subsystem_stub(child_xml, ch, format_version)
                print(f"[OK] Created stub: {child_xml}")

    # --- 5. Register in parent ---
    parent_xml_path = None
    parent_tag = "Configuration"
    if parent:
        parent_xml_path = parent
        parent_tag = "Subsystem"
    else:
        config_xml = os.path.join(output_dir, 'Configuration.xml')
        if os.path.exists(config_xml):
            parent_xml_path = config_xml

    if parent_xml_path:
        outcome = register_in_child_objects(parent_xml_path, parent_tag, "Subsystem", obj_name)
        if outcome == "added":
            print(f"[OK] Registered in: {parent_xml_path}")
        elif outcome == "already":
            print(f"[SKIP] Already registered in: {parent_xml_path}")
        elif outcome == "no-childobj":
            print(f"[WARN] ChildObjects not found in: {parent_xml_path}")
        else:
            print("[INFO] No parent XML to register in")
    else:
        print("[INFO] No parent XML to register in")

    # --- 6. Auto-validate (post-write, canonical) ---
    # The sibling's presence was checked before the write; a non-zero result of the actual
    # validation stays post-write, as in subsystem-compile.ps1: the files are written and the
    # exit code reports the failed check.
    validate_exit_code = 0
    if not args.NoValidate:
        print()
        print("--- Running subsystem-validate ---")
        completed = subprocess.run([sys.executable, validate_script,
                                    "-SubsystemPath", target_xml])
        validate_exit_code = completed.returncode
        if validate_exit_code != 0:
            print(f"[ERROR] subsystem-validate завершился с кодом {validate_exit_code}: файл "
                  f"записан, но проверка не пройдена. Разберите вывод выше перед загрузкой "
                  f"в базу.", file=sys.stderr)

    # --- 7. Summary ---
    print()
    print("=== subsystem-compile summary ===")
    print(f"  Name:     {obj_name}")
    print(f"  UUID:     {uid}")
    print(f"  Content:  {len(content_items)} objects")
    print(f"  Children: {len(children)}")
    print(f"  File:     {target_xml}")
    if validate_exit_code != 0:
        sys.exit(validate_exit_code)
    sys.exit(0)


if __name__ == '__main__':
    main()
