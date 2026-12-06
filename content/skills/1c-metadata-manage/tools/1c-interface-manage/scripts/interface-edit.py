#!/usr/bin/env python3
# interface-edit v1.27 — Edit 1C CommandInterface.xml
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Synced with interface-edit.ps1 v1.27 (upstream 7e66636): one-line JSON diagnostics instead
#        of a stack trace, BOM/UTF-16/strict-UTF-8 input files, the external object root in
#        the format-version lookup, Russian singular/plural type aliases (with and without
#        ё), the canonical CRLF style of a newly created CommandInterface.xml, and the
#        validator exit code as the run's result.
# Local: keeps the target file's line endings and adds no "&#13;" when it rewrites
#        an existing XML file (tools/_shared/xml_eol.py). The validator is the sibling
#        interface-validate.py, not the upstream ../../interface-validate path.
# Upstream v1.27 changes only the nested PowerShell launch (`-ExecutionPolicy Bypass`);
#        this peer calls the sibling .py validator directly, so its behaviour is unchanged.

import argparse
import json
import os
import re
import subprocess
import sys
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


def detect_format_version(d):
    while d:
        # An autonomous external processor/report has no Configuration.xml of its own: the
        # version is on the root of the object itself, otherwise a form/layout inside it
        # would be written as 2.17.
        ext_path = d + ".xml"
        if os.path.isfile(ext_path):
            with open(ext_path, "r", encoding="utf-8-sig", errors="replace") as f:
                ext_head = f.read(2000)
            ext_version = re.search(r'<MetaDataObject[^>]+version="(\d+\.\d+)"', ext_head)
            if re.search(r'<(ExternalDataProcessor|ExternalReport)[ >]', ext_head) and ext_version:
                return ext_version.group(1)
        cfg_path = os.path.join(d, "Configuration.xml")
        if os.path.isfile(cfg_path):
            with open(cfg_path, "r", encoding="utf-8-sig") as f:
                head = f.read(2000)
            m = re.search(r'<MetaDataObject[^>]+version="(\d+\.\d+)"', head)
            if m:
                return m.group(1)
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return "2.17"


CI_NS = "http://v8.1c.ru/8.3/xcf/extrnprops"
XR_NS = "http://v8.1c.ru/8.3/xcf/readable"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
XS_NS = "http://www.w3.org/2001/XMLSchema"

SECTION_ORDER = ["CommandsVisibility", "CommandsPlacement", "CommandsOrder", "SubsystemsOrder", "GroupsOrder"]


def localname(el):
    return etree.QName(el.tag).localname


def info(msg):
    print(f"[INFO] {msg}")


def warn(msg):
    print(f"[WARN] {msg}")


def get_child_indent(container):
    if container.text and "\n" in container.text:
        after_nl = container.text.rsplit("\n", 1)[-1]
        if after_nl and not after_nl.strip():
            return after_nl
    for child in container:
        if child.tail and "\n" in child.tail:
            after_nl = child.tail.rsplit("\n", 1)[-1]
            if after_nl and not after_nl.strip():
                return after_nl
    depth = 0
    current = container
    while current is not None:
        depth += 1
        current = current.getparent()
    return "\t" * depth


def insert_before_closing(container, new_el, child_indent):
    children = list(container)
    if len(children) == 0:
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
    parent = el.getparent()
    prev = el.getprevious()
    if prev is not None:
        if el.tail:
            prev.tail = el.tail
    else:
        if el.tail:
            parent.text = el.tail
    parent.remove(el)


def import_ci_fragment(xml_string):
    wrapper = (
        f'<_W xmlns="{CI_NS}" xmlns:xr="{XR_NS}" '
        f'xmlns:xsi="{XSI_NS}" xmlns:xs="{XS_NS}">{xml_string}</_W>'
    )
    frag = etree.fromstring(wrapper.encode("utf-8"))
    nodes = []
    for child in frag:
        nodes.append(child)
    return nodes


def json_type_name(value):
    """JSON type for an input diagnostic (a JSON null is not a missing value here)."""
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
    """BOM-declared encoding, else strict UTF-8 — a cp1251 file must not silently replace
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


def operation_value_string(value, fallback):
    """A definition-file value as the string the .ps1 sees: a string as is, anything else as
    compact JSON (ConvertTo-Json -Compress in interface-edit.ps1)."""
    if isinstance(value, str):
        return value
    if value is None:
        return fallback or ""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def parse_value_list(val, op_name):
    val = (val or "").strip()
    if val.startswith("["):
        arr = json_input(val, f"-Value for operation '{op_name}'",
                         "a JSON array of command names", inline=True)
        return [str(item) for item in arr]
    return [val]


def save_xml_bom(tree, path):
    # The file is edited in place: its own EOL style is kept. A path that does not exist yet
    # is a new file and gets the dump canon, CRLF.
    eol = xml_eol.target_eol(path) or "\r\n"
    xml_eol.normalise_layout(tree)
    xml_bytes = etree.tostring(tree, xml_declaration=True, encoding="UTF-8")
    xml_bytes = xml_bytes.replace(b"<?xml version='1.0' encoding='UTF-8'?>", b'<?xml version="1.0" encoding="utf-8"?>')
    # No final newline is added: the .ps1 writer does not add one either, and the canon of a
    # new file has none.
    xml_bytes = xml_eol.apply(xml_bytes, eol)
    with open(path, "wb") as f:
        f.write(b"\xef\xbb\xbf")
        f.write(xml_bytes)


TYPE_NORM_MAP = {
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
    'Subsystems': 'Subsystem', 'StyleItems': 'StyleItem',
    # Russian singular
    'Справочник': 'Catalog', 'Документ': 'Document', 'Перечисление': 'Enum',
    'Константа': 'Constant', 'Отчёт': 'Report', 'Отчет': 'Report', 'Обработка': 'DataProcessor',
    'РегистрСведений': 'InformationRegister', 'РегистрНакопления': 'AccumulationRegister',
    'РегистрБухгалтерии': 'AccountingRegister',
    'ПланСчетов': 'ChartOfAccounts', 'ПланВидовХарактеристик': 'ChartOfCharacteristicTypes',
    'БизнесПроцесс': 'BusinessProcess', 'Задача': 'Task',
    'ПланОбмена': 'ExchangePlan', 'ЖурналДокументов': 'DocumentJournal',
    'ОбщийМодуль': 'CommonModule', 'ОбщаяКоманда': 'CommonCommand',
    'ОбщаяФорма': 'CommonForm', 'Подсистема': 'Subsystem',
    'РегистрРасчёта': 'CalculationRegister', 'РегистрРасчета': 'CalculationRegister',
    'ПланВидовРасчёта': 'ChartOfCalculationTypes', 'ПланВидовРасчета': 'ChartOfCalculationTypes',
    'Роль': 'Role', 'ОбщийМакет': 'CommonTemplate', 'ЭлементСтиля': 'StyleItem',
    'ОбщийРеквизит': 'CommonAttribute', 'ГруппаКоманд': 'CommandGroup',
    # Russian plural
    'Справочники': 'Catalog', 'Документы': 'Document', 'Перечисления': 'Enum',
    'Константы': 'Constant', 'Отчёты': 'Report', 'Отчеты': 'Report', 'Обработки': 'DataProcessor',
    'РегистрыСведений': 'InformationRegister', 'РегистрыНакопления': 'AccumulationRegister',
    'РегистрыБухгалтерии': 'AccountingRegister',
    'ПланыСчетов': 'ChartOfAccounts', 'ПланыВидовХарактеристик': 'ChartOfCharacteristicTypes',
    'БизнесПроцессы': 'BusinessProcess', 'Задачи': 'Task',
    'ПланыОбмена': 'ExchangePlan', 'ЖурналыДокументов': 'DocumentJournal',
    'Подсистемы': 'Subsystem',
    'РегистрыРасчёта': 'CalculationRegister', 'РегистрыРасчета': 'CalculationRegister',
    'ПланыВидовРасчёта': 'ChartOfCalculationTypes', 'ПланыВидовРасчета': 'ChartOfCalculationTypes',
    'Роли': 'Role', 'ОбщиеМакеты': 'CommonTemplate', 'ЭлементыСтиля': 'StyleItem',
    'ОбщиеРеквизиты': 'CommonAttribute', 'ГруппыКоманд': 'CommandGroup',
}


def normalize_cmd_name(name):
    if not name or '.' not in name:
        return name
    dot_idx = name.index('.')
    first = name[:dot_idx]
    rest = name[dot_idx:]
    if first in TYPE_NORM_MAP:
        normalized = TYPE_NORM_MAP[first] + rest
        if normalized != name:
            print(f'[NORM] Command: {name} -> {normalized}')
        return normalized
    return name


def find_command_by_name(section, cmd_name):
    for child in section:
        if isinstance(child.tag, str) and localname(child) == "Command":
            if child.get("name") == cmd_name:
                return child
    return None


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Edit 1C CommandInterface.xml", allow_abbrev=False)
    parser.add_argument("-CIPath", "-Path", required=True)
    parser.add_argument("-DefinitionFile", default=None)
    parser.add_argument("-Operation", default=None, choices=["hide", "show", "place", "order", "subsystem-order", "group-order"])
    parser.add_argument("-Value", default=None)
    parser.add_argument("-CreateIfMissing", action="store_true")
    parser.add_argument("-NoValidate", action="store_true")
    args = parser.parse_args()

    # --- Mode validation ---
    if args.DefinitionFile and args.Operation:
        print("Cannot use both -DefinitionFile and -Operation", file=sys.stderr)
        sys.exit(1)
    if not args.DefinitionFile and not args.Operation:
        print("Either -DefinitionFile or -Operation is required", file=sys.stderr)
        sys.exit(1)

    # --- Detect format version ---
    ci_dir = os.path.dirname(os.path.abspath(args.CIPath))
    format_version = detect_format_version(ci_dir)

    # --- Resolve path ---
    ci_path = args.CIPath
    if not os.path.isabs(ci_path):
        ci_path = os.path.join(os.getcwd(), ci_path)
    resolved_path = ci_path

    support_guard.assert_edit_allowed(ci_path, "editable")

    # --- Preflight: operations and the sibling validator, before any filesystem write ---
    # A new CommandInterface.xml is only built in memory here; the file and its directories are
    # created at the save step, so a malformed definition, an unknown operation or a missing
    # validator cannot leave a half-created file behind.
    KNOWN_OPERATIONS = {"hide", "show", "place", "order", "subsystem-order", "group-order"}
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
        if op_name not in KNOWN_OPERATIONS:
            print(f"Unknown operation: {op_name}", file=sys.stderr)
            sys.exit(1)

    validate_script = None
    if not args.NoValidate:
        validate_script = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                        "interface-validate.py"))
        if not os.path.isfile(validate_script):
            # Fail before the write, not after it: -NoValidate is the explicit escape.
            print(f"[ERROR] interface-validate не найден по пути {validate_script}. Запуск "
                  f"остановлен до записи: используйте -NoValidate, чтобы выполнить правку без "
                  f"проверки.", file=sys.stderr)
            sys.exit(1)

    # --- Load the XML, or build a new one in memory ---
    xml_parser = etree.XMLParser(remove_blank_text=False)
    if os.path.isfile(ci_path):
        resolved_path = os.path.abspath(ci_path)
        tree = etree.parse(resolved_path, xml_parser)
        created = False
    elif args.CreateIfMissing:
        empty_ci = (
            f'<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<CommandInterface xmlns="{CI_NS}"\n'
            f'\txmlns:xr="{XR_NS}"\n'
            f'\txmlns:xs="{XS_NS}"\n'
            f'\txmlns:xsi="{XSI_NS}"\n'
            f'\tversion="{format_version}">\n'
            f'</CommandInterface>'
        )
        # The file is ours — canon: CRLF separators, no final newline.
        empty_ci = empty_ci.replace("\r\n", "\n").replace("\n", "\r\n").rstrip("\r\n")
        tree = etree.ElementTree(etree.fromstring(empty_ci.encode("utf-8")))
        resolved_path = os.path.abspath(ci_path)
        created = True
    else:
        print(f"File not found: {ci_path} (use -CreateIfMissing to create)", file=sys.stderr)
        sys.exit(1)
    root = tree.getroot()

    add_count = 0
    remove_count = 0
    modify_count = 0

    if localname(root) != "CommandInterface":
        print(f"Expected <CommandInterface> root element, got <{localname(root)}>", file=sys.stderr)
        sys.exit(1)

    def ensure_section(section_name):
        # Find existing
        for child in root:
            if isinstance(child.tag, str) and localname(child) == section_name:
                return child

        # Create new section
        new_section = etree.Element(f"{{{CI_NS}}}{section_name}")

        my_idx = SECTION_ORDER.index(section_name) if section_name in SECTION_ORDER else -1
        ref_node = None
        for child in root:
            if not isinstance(child.tag, str):
                continue
            child_idx = SECTION_ORDER.index(localname(child)) if localname(child) in SECTION_ORDER else -1
            if child_idx > my_idx:
                ref_node = child
                break

        root_indent = get_child_indent(root)
        new_section.text = "\r\n" + root_indent

        if ref_node is not None:
            # Insert before ref_node
            idx = list(root).index(ref_node)
            new_section.tail = "\r\n" + root_indent
            root.insert(idx, new_section)
        else:
            insert_before_closing(root, new_section, root_indent)

        return new_section

    def do_hide(commands):
        nonlocal add_count, modify_count
        commands = [normalize_cmd_name(c) for c in commands]
        section = ensure_section("CommandsVisibility")
        section_indent = get_child_indent(section)

        for cmd in commands:
            existing = find_command_by_name(section, cmd)
            if existing is not None:
                common_el = None
                for vis in existing:
                    if isinstance(vis.tag, str) and localname(vis) == "Visibility":
                        for c in vis:
                            if isinstance(c.tag, str) and localname(c) == "Common":
                                common_el = c
                                break
                if common_el is not None and (common_el.text or "").strip() == "false":
                    warn(f"Already hidden: {cmd}")
                    continue
                if common_el is not None:
                    common_el.text = "false"
                    modify_count += 1
                    info(f"Changed to hidden: {cmd}")
                    continue

            frag_xml = f'<Command name="{cmd}"><Visibility><xr:Common>false</xr:Common></Visibility></Command>'
            nodes = import_ci_fragment(frag_xml)
            if nodes:
                insert_before_closing(section, nodes[0], section_indent)
                add_count += 1
                info(f"Hidden: {cmd}")

    def do_show(commands):
        nonlocal add_count, modify_count
        commands = [normalize_cmd_name(c) for c in commands]
        section = None
        for child in root:
            if isinstance(child.tag, str) and localname(child) == "CommandsVisibility":
                section = child
                break

        for cmd in commands:
            if section is None:
                section = ensure_section("CommandsVisibility")

            existing = find_command_by_name(section, cmd)
            if existing is not None:
                common_el = None
                for vis in existing:
                    if isinstance(vis.tag, str) and localname(vis) == "Visibility":
                        for c in vis:
                            if isinstance(c.tag, str) and localname(c) == "Common":
                                common_el = c
                                break
                if common_el is not None and (common_el.text or "").strip() == "true":
                    warn(f"Already shown: {cmd}")
                    continue
                if common_el is not None and (common_el.text or "").strip() == "false":
                    common_el.text = "true"
                    modify_count += 1
                    info(f"Changed to shown: {cmd}")
                    continue

            section_indent = get_child_indent(section)
            frag_xml = f'<Command name="{cmd}"><Visibility><xr:Common>true</xr:Common></Visibility></Command>'
            nodes = import_ci_fragment(frag_xml)
            if nodes:
                insert_before_closing(section, nodes[0], section_indent)
                add_count += 1
                info(f"Shown: {cmd}")

    def do_place(json_val):
        nonlocal add_count, modify_count
        defn = json_val if isinstance(json_val, dict) else json_input(
            json_val, "-Value for operation 'place'", "a JSON object {command, group}", inline=True)
        cmd_name = normalize_cmd_name(str(defn.get("command", "")))
        group_name = str(defn.get("group", ""))
        if not cmd_name or not group_name:
            print("place requires {command, group}", file=sys.stderr)
            sys.exit(1)

        section = ensure_section("CommandsPlacement")
        section_indent = get_child_indent(section)

        existing = find_command_by_name(section, cmd_name)
        if existing is not None:
            for child in existing:
                if isinstance(child.tag, str) and localname(child) == "CommandGroup":
                    child.text = group_name
                    modify_count += 1
                    info(f"Updated placement: {cmd_name} -> {group_name}")
                    return

        frag_xml = f'<Command name="{cmd_name}"><CommandGroup>{group_name}</CommandGroup><Placement>Auto</Placement></Command>'
        nodes = import_ci_fragment(frag_xml)
        if nodes:
            insert_before_closing(section, nodes[0], section_indent)
            add_count += 1
            info(f"Placed: {cmd_name} -> {group_name}")

    def do_order(json_val):
        nonlocal add_count, remove_count
        defn = json_val if isinstance(json_val, dict) else json_input(
            json_val, "-Value for operation 'order'", "a JSON object {group, commands:[...]}",
            inline=True)
        group_name = str(defn.get("group", ""))
        commands = [normalize_cmd_name(str(c)) for c in (defn.get("commands") or [])]
        if not group_name or not commands:
            print("order requires {group, commands:[...]}", file=sys.stderr)
            sys.exit(1)

        section = ensure_section("CommandsOrder")
        section_indent = get_child_indent(section)

        # Remove existing entries for this group
        to_remove = []
        for child in section:
            if not isinstance(child.tag, str) or localname(child) != "Command":
                continue
            for gc in child:
                if isinstance(gc.tag, str) and localname(gc) == "CommandGroup" and (gc.text or "").strip() == group_name:
                    to_remove.append(child)
                    break
        for node in to_remove:
            remove_with_indent(node)
            remove_count += 1

        # Add new entries
        for cmd_name in commands:
            frag_xml = f'<Command name="{cmd_name}"><CommandGroup>{group_name}</CommandGroup></Command>'
            nodes = import_ci_fragment(frag_xml)
            if nodes:
                insert_before_closing(section, nodes[0], section_indent)
                add_count += 1
        info(f"Set order for {group_name} : {len(commands)} commands")

    def do_subsystem_order(json_val):
        nonlocal add_count, remove_count
        parsed = json_val if isinstance(json_val, list) else json_input(
            json_val, "-Value for operation 'subsystem-order'",
            "a JSON array of subsystem paths", inline=True)
        subsystems = [str(s) for s in parsed]
        if not subsystems:
            print("subsystem-order requires array of subsystem paths", file=sys.stderr)
            sys.exit(1)

        section = ensure_section("SubsystemsOrder")
        section_indent = get_child_indent(section)

        # Clear existing
        for child in list(section):
            if isinstance(child.tag, str):
                remove_with_indent(child)
                remove_count += 1

        # Add new entries
        for sub in subsystems:
            new_el = etree.Element(f"{{{CI_NS}}}Subsystem")
            new_el.text = sub
            insert_before_closing(section, new_el, section_indent)
            add_count += 1
        info(f"Set subsystem order: {len(subsystems)} entries")

    def do_group_order(json_val):
        nonlocal add_count, remove_count
        parsed = json_val if isinstance(json_val, list) else json_input(
            json_val, "-Value for operation 'group-order'", "a JSON array of group names",
            inline=True)
        groups = [str(g) for g in parsed]
        if not groups:
            print("group-order requires array of group names", file=sys.stderr)
            sys.exit(1)

        section = ensure_section("GroupsOrder")
        section_indent = get_child_indent(section)

        # Clear existing
        for child in list(section):
            if isinstance(child.tag, str):
                remove_with_indent(child)
                remove_count += 1

        # Add new entries
        for grp in groups:
            new_el = etree.Element(f"{{{CI_NS}}}Group")
            new_el.text = grp
            insert_before_closing(section, new_el, section_indent)
            add_count += 1
        info(f"Set group order: {len(groups)} entries")

    # --- Execute operations ---
    for op in operations:
        op_name = op.get("operation", args.Operation or "")
        op_value = operation_value_string(op.get("value", args.Value or ""), args.Value)

        if op_name == "hide":
            do_hide(parse_value_list(op_value, op_name))
        elif op_name == "show":
            do_show(parse_value_list(op_value, op_name))
        elif op_name == "place":
            do_place(op_value)
        elif op_name == "order":
            do_order(op_value)
        elif op_name == "subsystem-order":
            do_subsystem_order(op_value)
        elif op_name == "group-order":
            do_group_order(op_value)
        else:
            print(f"Unknown operation: {op_name}", file=sys.stderr)
            sys.exit(1)

    # --- Save: the first filesystem write of the run ---
    if created:
        parent_dir = os.path.dirname(resolved_path)
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)
    save_xml_bom(tree, resolved_path)
    if created:
        print(f"[INFO] Created new CommandInterface.xml: {resolved_path}")
    info(f"Saved: {resolved_path}")

    # --- Auto-validate (post-write, canonical) ---
    # The sibling validator's presence was checked before the write; a non-zero result of the
    # actual validation stays post-write, as in interface-edit.ps1: the edit is already saved
    # and exit 0 would hide that the check failed.
    validate_exit_code = 0
    if not args.NoValidate:
        print()
        print("--- Running interface-validate ---")
        completed = subprocess.run([sys.executable, validate_script, "-CIPath", resolved_path])
        validate_exit_code = completed.returncode
        if validate_exit_code != 0:
            print(f"[ERROR] interface-validate завершился с кодом {validate_exit_code}: "
                  f"изменение записано, но проверка не пройдена. Разберите вывод выше перед "
                  f"загрузкой в базу.", file=sys.stderr)

    # --- Summary ---
    print()
    print("=== interface-edit summary ===")
    print(f"  Added:    {add_count}")
    print(f"  Removed:  {remove_count}")
    print(f"  Modified: {modify_count}")
    if validate_exit_code != 0:
        sys.exit(validate_exit_code)
    sys.exit(0)


if __name__ == "__main__":
    main()
