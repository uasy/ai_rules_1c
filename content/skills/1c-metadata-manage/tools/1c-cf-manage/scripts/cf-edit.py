#!/usr/bin/env python3
# cf-edit v1.38 — Edit 1C configuration root (Configuration.xml)
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Synced with cf-edit.ps1 v1.38 (upstream 7e66636): the sort-childObjects operation,
#        the 46-type canonical order (PaletteColor / ExternalDataSource), lenient type
#        names (plural folder and Russian forms), the lenient DSL boolean reader, the
#        newObjectPosition choice (end / byName), JSON input diagnostics, the OneColumn
#        home page (a single <Column>), and the detected XML style on save (BOM / EOL /
#        encoding case / final newline) instead of the previous fixed BOM + final newline.
# Local: the validator is the sibling cf-validate.py, not the upstream
#        ../../cf-validate/scripts path (which does not exist in this layout), and a
#        non-zero validator exit is the run's exit code.
# Local: keeps the target file's line endings and adds no "&#13;" when it rewrites
#        an existing XML file (tools/_shared/xml_eol.py).
# Upstream v1.38 changes only the nested PowerShell launch (`-ExecutionPolicy Bypass`);
#        this peer calls the sibling .py validator directly, so its behaviour is unchanged.

import argparse
import functools
import json
import os
import re
import subprocess
import sys
import uuid as _uuid
from html import escape as html_escape
from lxml import etree


# ============================================================
# Support guard (Ext/ParentConfigurations.bin) — see docs/support-manage.md
# Shared implementation: tools/_shared/support_guard.py (Python counterpart of the
# guard built into the PowerShell scripts — same .dev.env SUPPORT_GUARD key,
# .v8-project.json is documentation-only for this guard, see docs/db-manage.md).
# ============================================================
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "_shared"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "_common"))
import support_guard  # noqa: E402
import xml_eol  # noqa: E402
import dev_env  # noqa: E402


MD_NS = "http://v8.1c.ru/8.3/MDClasses"
XR_NS = "http://v8.1c.ru/8.3/xcf/readable"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
V8_NS = "http://v8.1c.ru/8.1/data/core"
XS_NS = "http://www.w3.org/2001/XMLSchema"

# Canonical type order for ChildObjects (46 types)
TYPE_ORDER = [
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

# Type → on-disk directory name (plural)
TYPE_TO_DIR = {
    "Language": "Languages", "Subsystem": "Subsystems", "StyleItem": "StyleItems", "Style": "Styles",
    "CommonPicture": "CommonPictures", "SessionParameter": "SessionParameters", "Role": "Roles", "CommonTemplate": "CommonTemplates",
    "FilterCriterion": "FilterCriteria", "CommonModule": "CommonModules", "Bot": "Bots", "PaletteColor": "PaletteColors",
    "CommonAttribute": "CommonAttributes", "ExchangePlan": "ExchangePlans",
    "XDTOPackage": "XDTOPackages", "WebService": "WebServices", "HTTPService": "HTTPServices", "WSReference": "WSReferences",
    "EventSubscription": "EventSubscriptions", "ScheduledJob": "ScheduledJobs", "SettingsStorage": "SettingsStorages", "FunctionalOption": "FunctionalOptions",
    "FunctionalOptionsParameter": "FunctionalOptionsParameters", "DefinedType": "DefinedTypes", "CommonCommand": "CommonCommands", "CommandGroup": "CommandGroups",
    "Constant": "Constants", "CommonForm": "CommonForms", "Catalog": "Catalogs", "Document": "Documents",
    "DocumentNumerator": "DocumentNumerators", "Sequence": "Sequences", "DocumentJournal": "DocumentJournals", "Enum": "Enums",
    "Report": "Reports", "DataProcessor": "DataProcessors", "InformationRegister": "InformationRegisters", "AccumulationRegister": "AccumulationRegisters",
    "ChartOfCharacteristicTypes": "ChartsOfCharacteristicTypes", "ChartOfAccounts": "ChartsOfAccounts", "AccountingRegister": "AccountingRegisters",
    "ChartOfCalculationTypes": "ChartsOfCalculationTypes", "CalculationRegister": "CalculationRegisters",
    "BusinessProcess": "BusinessProcesses", "Task": "Tasks", "ExternalDataSource": "ExternalDataSources", "IntegrationService": "IntegrationServices",
}

# Types whose position in the tree carries meaning must not be reordered silently:
# CommonAttribute (the standard: splitter attributes set the session-parameter order),
# Subsystem and CommandGroup (until they are listed in <SubsystemsOrder> / <GroupsOrder>,
# the tree order is the interface order, and the platform does not write those lists),
# Language (usually one or two, and in typical configurations not alphabetical).
# A type named explicitly is sorted in any case.
ORDER_SENSITIVE_TYPES = ("CommonAttribute", "Subsystem", "CommandGroup", "Language")

# Russian type names as they appear in the configuration tree — singular and plural.
RU_TYPE_MAP = {
    "справочник": "Catalog", "документ": "Document", "перечисление": "Enum",
    "отчёт": "Report", "отчет": "Report", "обработка": "DataProcessor",
    "бот": "Bot",
    "общаяформа": "CommonForm", "журналдокументов": "DocumentJournal",
    "планвидовхарактеристик": "ChartOfCharacteristicTypes",
    "плансчетов": "ChartOfAccounts",
    "планвидоврасчета": "ChartOfCalculationTypes",
    "планвидоврасчёта": "ChartOfCalculationTypes",
    "регистрсведений": "InformationRegister",
    "регистрнакопления": "AccumulationRegister",
    "регистрбухгалтерии": "AccountingRegister",
    "регистррасчета": "CalculationRegister",
    "регистррасчёта": "CalculationRegister",
    "бизнеспроцесс": "BusinessProcess",
    "задача": "Task", "планобмена": "ExchangePlan",
    "хранилищенастроек": "SettingsStorage",
    # Plural: that is how the types are labelled in the configuration tree.
    "справочники": "Catalog", "документы": "Document", "перечисления": "Enum",
    "отчёты": "Report", "отчеты": "Report", "обработки": "DataProcessor",
    "общиеформы": "CommonForm", "журналыдокументов": "DocumentJournal",
    "планывидовхарактеристик": "ChartOfCharacteristicTypes",
    "планысчетов": "ChartOfAccounts",
    "планывидоврасчета": "ChartOfCalculationTypes",
    "планывидоврасчёта": "ChartOfCalculationTypes",
    "регистрысведений": "InformationRegister",
    "регистрынакопления": "AccumulationRegister",
    "регистрыбухгалтерии": "AccountingRegister",
    "регистрырасчета": "CalculationRegister",
    "регистрырасчёта": "CalculationRegister",
    "бизнеспроцессы": "BusinessProcess",
    "задачи": "Task", "боты": "Bot", "планыобмена": "ExchangePlan",
    "хранилищанастроек": "SettingsStorage",
}
DIR_TO_TYPE = {v.lower(): k for k, v in TYPE_TO_DIR.items()}

ML_PROPS = ["Synonym", "BriefInformation", "DetailedInformation", "Copyright", "VendorInformationAddress", "ConfigurationInformationAddress"]
SCALAR_PROPS = ["Name", "Version", "Vendor", "Comment", "NamePrefix", "UpdateCatalogAddress"]
REF_PROPS = ["DefaultLanguage"]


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


def insert_before_ref(container, new_el, ref_el, child_indent):
    """Insert new_el before ref_el inside container."""
    idx = list(container).index(ref_el)
    prev = ref_el.getprevious()
    if prev is not None:
        new_el.tail = prev.tail
        prev.tail = "\r\n" + child_indent
    else:
        new_el.tail = container.text
        container.text = "\r\n" + child_indent
    container.insert(idx, new_el)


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


def expand_self_closing(container, parent_indent):
    if len(container) == 0 and not (container.text and container.text.strip()):
        container.text = "\r\n" + parent_indent


def import_fragment(xml_string):
    wrapper = (
        f'<_W xmlns="{MD_NS}" xmlns:xsi="{XSI_NS}" xmlns:v8="{V8_NS}" '
        f'xmlns:xr="{XR_NS}" xmlns:xs="{XS_NS}">{xml_string}</_W>'
    )
    frag = etree.fromstring(wrapper.encode("utf-8"))
    return list(frag)


def parse_batch_value(val):
    items = []
    for part in val.split(";;"):
        trimmed = part.strip()
        if trimmed:
            items.append(trimmed)
    return items


# --- DSL boolean flags: lenient input ---
# A flag given as a string or a number is an unambiguous author mistake: true|да|истина|1 /
# false|нет|ложь|0 (case-insensitive; 1/0 also as numbers) are converted silently. Anything
# else is an error before the write: a silent "false" out of "yes" is worse than a refusal.
def dsl_bool(value, key, default):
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
    """First present key of *keys* (case-sensitive aliases) → dsl_bool; not an object → default."""
    if not isinstance(obj, dict):
        return default
    for key in keys:
        if key in obj:
            return dsl_bool(obj[key], key, default)
    return default


# --- User JSON input ---
def json_input(text, source, expected=None, inline=False):
    """Parse user JSON; one stderr line instead of a stack trace (an agent reads the trace
    and goes fixing the script instead of its own call). *source* is a file or a parameter;
    *expected* is filled only for the polymorphic -Value input."""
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


def definition_operations(ops, source):
    """The -DefinitionFile root: one operation object or an array of them.

    A scalar root (a string, a number, null) and an array with a non-object element are
    an author mistake, not an operation: the run stops with one line and exit 1 before any
    operation executes, so nothing is written and no stack trace is printed.
    """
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


def read_json_input_file(path):
    """Read a JSON file by its BOM declaration, else as strict UTF-8.

    Get-Content -Encoding UTF8 on a cp1251 file silently replaces Cyrillic with U+FFFD and
    the JSON still parses — a name out of 'replacement' would go into the configuration.
    No code page is guessed for the same reason.
    """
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
        print(f"[ERROR] {path} is not valid UTF-8: {exc} - save the file as UTF-8, or add a BOM "
              f"if it is UTF-16", file=sys.stderr)
        sys.exit(1)


# --- Type names ---
# A type name from user input → canonical name or None. Forgiving input: case does not
# matter, the dump directory name (Catalogs → Catalog) and the Russian singular / plural
# name of the kind are accepted.
def resolve_type_name(token):
    key = f"{token}".strip()
    if not key:
        return None
    for canon in TYPE_ORDER:
        if canon == key:
            return canon
    by_dir = DIR_TO_TYPE.get(key.lower())
    if by_dir:
        return by_dir
    return RU_TYPE_MAP.get(key.lower())


# --- Metadata name order, as in the Configurator tree ---
# Key = "rank + character" pairs: case is ignored, underscore before digits, digits before
# letters, letters by code (Latin before Cyrillic), ё in place of е. No culture tables —
# they differ across OSes and runtimes, and this keeps both ports comparing identically.
# Equal keys are split by the ordinal comparison of the original strings.
def metadata_name_key(name):
    out = []
    for ch in name.lower():
        if ch == "\u0451":
            ch = "\u0435"
        if ch.isdigit():
            out.append("1")
        elif ch.isalpha():
            out.append("2")
        else:
            out.append("0")
        out.append(ch)
    return "".join(out)


def compare_metadata_names(a, b):
    ka, kb = metadata_name_key(a), metadata_name_key(b)
    if ka < kb:
        return -1
    if ka > kb:
        return 1
    if a < b:
        return -1
    if a > b:
        return 1
    return 0


def sort_metadata_names(names):
    return sorted(names, key=functools.cmp_to_key(compare_metadata_names))


def _find_v8_project(start):
    directory = os.path.abspath(start)
    while True:
        candidate = os.path.join(directory, ".v8-project.json")
        if os.path.isfile(candidate):
            return candidate
        parent = os.path.dirname(directory)
        if parent == directory:
            return None
        directory = parent


def get_new_object_position(cfg_dir):
    """Where a new <ChildObjects> entry goes: 'end' (default) or 'byName'.

    .dev.env NEW_OBJECT_POSITION decides when the key is set (an unknown value = end);
    the .v8-project.json registry is the fallback, as in cf-edit.ps1 v1.37. The file is
    searched from the working directory upwards, the configuration directory is the
    fallback: the skill script is called by an absolute path and the cwd stays the
    project directory. configSrc counts from the .v8-project.json directory.
    """
    try:
        if not cfg_dir:
            cfg_dir = "."
        dev_env_pos = dev_env.get_value("NEW_OBJECT_POSITION", cfg_dir).strip()
        if not dev_env_pos:
            dev_env_pos = dev_env.get_value("NEW_OBJECT_POSITION").strip()
        if dev_env_pos:
            return "byName" if dev_env_pos.lower() == "byname" else "end"
        project_file = _find_v8_project(os.getcwd()) or _find_v8_project(os.path.abspath(cfg_dir))
        if not project_file:
            return "end"
        with open(project_file, encoding="utf-8-sig") as handle:
            project = json.load(handle)
        project_dir = os.path.dirname(project_file)
        cfg_full = os.path.abspath(cfg_dir).rstrip("/\\")
        for entry in (project.get("databases") or []):
            if entry.get("configSrc") and entry.get("newObjectPosition"):
                src = os.path.abspath(os.path.join(project_dir, entry["configSrc"])).rstrip("/\\")
                if cfg_full == src or cfg_full.startswith(src + os.sep):
                    return "byName" if str(entry["newObjectPosition"]).lower() == "byname" else "end"
        return "byName" if str(project.get("newObjectPosition") or "").lower() == "byname" else "end"
    except Exception:
        return "end"


# --- XML style of the target file ---
def detect_xml_style(path):
    """BOM / EOL / encoding-declaration case / final newline; None for a new file."""
    if not os.path.isfile(path):
        return None
    with open(path, "rb") as handle:
        raw = handle.read()
    bom = raw[:3] == b"\xef\xbb\xbf"
    body = (raw[3:] if bom else raw).decode("utf-8", "replace")
    match = re.search(r'encoding="([^"]+)"', body[:200])
    return {
        "bom": bom,
        "crlf": "\r\n" in body,
        "enc": match.group(1) if match else "utf-8",
        "final_nl": body.endswith("\n"),
    }


def finalize_xml_text(text, style):
    """Bring the XmlWriter text to the original style; for a NEW file (style None) to the
    Configurator dump canon: encoding="UTF-8", CRLF, no final newline."""
    if text.startswith("\ufeff"):
        text = text[1:]
    enc_decl = style["enc"] if style else "UTF-8"
    text = text.replace('encoding="utf-8"', 'encoding="' + enc_decl + '"')
    # Empty element: XmlWriter gives `<a />`, Configurator writes `<a/>`. Inside CDATA or a
    # comment ` />` can be content (`>` is not escaped there), so those alternatives come
    # first and are returned as is.
    text = re.sub(
        r"(?s)<!\[CDATA\[.*?\]\]>|<!--.*?-->|<\?.*?\?>|(?<=\S) />",
        lambda m: "/>" if m.group(0) == " />" else m.group(0),
        text,
    )
    text = text.replace("\r\n", "\n").rstrip("\n")
    if style and style["final_nl"]:
        text += "\n"
    if (not style) or style["crlf"]:
        text = text.replace("\n", "\r\n")
    return text


def save_xml_bom(tree, path):
    # The source style is taken BEFORE the write: an edit of someone else's file inherits
    # its BOM / EOL / encoding declaration, a new file gets the dump canon.
    style = detect_xml_style(path)
    xml_eol.normalise_layout(tree)
    xml_bytes = etree.tostring(tree, xml_declaration=True, encoding="UTF-8")
    xml_bytes = xml_bytes.replace(b"<?xml version='1.0' encoding='UTF-8'?>", b'<?xml version="1.0" encoding="utf-8"?>')
    text = finalize_xml_text(xml_bytes.decode("utf-8"), style)
    write_bom = style is None or style["bom"]
    with open(path, "wb") as handle:
        if write_bom:
            handle.write(b"\xef\xbb\xbf")
        handle.write(text.encode("utf-8"))


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Edit 1C configuration root (Configuration.xml)", allow_abbrev=False)
    parser.add_argument("-ConfigPath", "-Path", required=True)
    parser.add_argument("-DefinitionFile", default=None)
    parser.add_argument("-Operation", default=None, choices=["modify-property", "add-childObject", "remove-childObject", "add-defaultRole", "remove-defaultRole", "set-defaultRoles", "set-panels", "set-home-page", "sort-childObjects"])
    parser.add_argument("-Value", default=None)
    parser.add_argument("-NoValidate", action="store_true")
    args = parser.parse_args()

    if args.DefinitionFile and args.Operation:
        print("Cannot use both -DefinitionFile and -Operation", file=sys.stderr)
        sys.exit(1)
    if not args.DefinitionFile and not args.Operation:
        print("Either -DefinitionFile or -Operation is required", file=sys.stderr)
        sys.exit(1)

    config_path = args.ConfigPath
    if not os.path.isabs(config_path):
        config_path = os.path.join(os.getcwd(), config_path)
    if os.path.isdir(config_path):
        candidate = os.path.join(config_path, "Configuration.xml")
        if os.path.isfile(candidate):
            config_path = candidate
        else:
            print("No Configuration.xml in directory", file=sys.stderr)
            sys.exit(1)
    if not os.path.isfile(config_path):
        print(f"File not found: {config_path}", file=sys.stderr)
        sys.exit(1)
    resolved_path = os.path.abspath(config_path)
    config_dir = os.path.dirname(resolved_path)

    support_guard.assert_edit_allowed(resolved_path, "editable")

    xml_parser = etree.XMLParser(remove_blank_text=False)
    tree = etree.parse(resolved_path, xml_parser)
    xml_root = tree.getroot()

    # The format version of the edited configuration — files created next to it
    # (Ext/HomePageWorkArea.xml) must carry the same version, or the project ends up with
    # files of two different formats.
    format_version = xml_root.get("version") or "2.17"

    add_count = 0
    remove_count = 0
    modify_count = 0

    cfg_el = None
    for child in xml_root:
        if isinstance(child.tag, str) and localname(child) == "Configuration":
            cfg_el = child
            break
    if cfg_el is None:
        print("No <Configuration> element found", file=sys.stderr)
        sys.exit(1)

    props_el = None
    child_objs_el = None
    for child in cfg_el:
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
    info(f"Configuration: {obj_name}")

    # --- Operations ---
    def do_modify_property(batch_val):
        nonlocal modify_count
        items = parse_batch_value(batch_val)
        for item in items:
            eq_idx = item.find("=")
            if eq_idx < 1:
                print(f"Invalid property format '{item}', expected 'Key=Value'", file=sys.stderr)
                sys.exit(1)
            prop_name = item[:eq_idx].strip()
            prop_value = item[eq_idx + 1:].strip()

            prop_el = None
            for child in props_el:
                if isinstance(child.tag, str) and localname(child) == prop_name:
                    prop_el = child
                    break
            if prop_el is None:
                print(f"Property '{prop_name}' not found in Properties", file=sys.stderr)
                sys.exit(1)

            if prop_name in ML_PROPS:
                for ch in list(prop_el):
                    prop_el.remove(ch)
                if not prop_value:
                    prop_el.text = None
                else:
                    indent = get_child_indent(props_el)
                    item_el = etree.SubElement(prop_el, f"{{{V8_NS}}}item")
                    lang_el = etree.SubElement(item_el, f"{{{V8_NS}}}lang")
                    lang_el.text = "ru"
                    content_el = etree.SubElement(item_el, f"{{{V8_NS}}}content")
                    content_el.text = prop_value
                    prop_el.text = "\r\n" + indent + "\t"
                    item_el.text = "\r\n" + indent + "\t\t"
                    lang_el.tail = "\r\n" + indent + "\t\t"
                    content_el.tail = "\r\n" + indent + "\t"
                    item_el.tail = "\r\n" + indent
            elif prop_name in SCALAR_PROPS or prop_name in REF_PROPS:
                for ch in list(prop_el):
                    prop_el.remove(ch)
                if not prop_value:
                    prop_el.text = None
                else:
                    prop_el.text = prop_value
            else:
                for ch in list(prop_el):
                    prop_el.remove(ch)
                prop_el.text = prop_value

            modify_count += 1
            info(f'Set {prop_name} = "{prop_value}"')

    def do_add_child_object(batch_val):
        nonlocal add_count
        if child_objs_el is None:
            print("No <ChildObjects> element found", file=sys.stderr)
            sys.exit(1)

        items = parse_batch_value(batch_val)
        cfg_indent = get_child_indent(cfg_el)
        if len(child_objs_el) == 0 and not (child_objs_el.text and child_objs_el.text.strip()):
            expand_self_closing(child_objs_el, cfg_indent)
        child_indent = get_child_indent(child_objs_el)

        for item in items:
            dot_idx = item.find(".")
            if dot_idx < 1:
                print(f"Invalid format '{item}', expected 'Type.Name'", file=sys.stderr)
                sys.exit(1)
            type_name = item[:dot_idx]
            obj_name_val = item[dot_idx + 1:]
            canon_type = resolve_type_name(type_name)
            if canon_type:
                type_name = canon_type

            if type_name not in TYPE_ORDER:
                print(f"Unknown type '{type_name}'", file=sys.stderr)
                sys.exit(1)
            type_idx = TYPE_ORDER.index(type_name)

            # Check that the referenced object actually exists on disk.
            # cf-edit add-childObject is a low-level operation for rare scenarios
            # (e.g. restoring a rolled-back Configuration.xml when object files are intact).
            # For creating NEW objects, meta-compile/role-compile/subsystem-compile already
            # auto-register in Configuration.xml — calling cf-edit add-childObject there is
            # unnecessary and error-prone.
            type_dir = TYPE_TO_DIR.get(type_name)
            obj_file = os.path.join(config_dir, type_dir, f"{obj_name_val}.xml")
            if not os.path.exists(obj_file):
                hint_skill = {"Subsystem": "subsystem-compile", "Role": "role-compile"}.get(type_name, "meta-compile")
                print(
                    f"Object file not found: {type_dir}/{obj_name_val}.xml\n"
                    f"cf-edit add-childObject only references objects that already exist on disk.\n"
                    f"To create a new {type_name}, use {hint_skill} (auto-registers in Configuration.xml):\n"
                    f'  /{hint_skill} with {{"type":"{type_name}","name":"{obj_name_val}"}}',
                    file=sys.stderr
                )
                sys.exit(1)

            # Dedup
            exists = False
            for child in child_objs_el:
                if isinstance(child.tag, str) and localname(child) == type_name and (child.text or "") == obj_name_val:
                    exists = True
                    break
            if exists:
                warn(f"Already exists: {type_name}.{obj_name_val}")
                continue

            # Insertion place. The type follows TYPE_ORDER; inside a type newObjectPosition decides.
            by_name = (type_name not in ORDER_SENSITIVE_TYPES
                       and get_new_object_position(config_dir) == "byName")
            insert_before = None
            last_same_type = None
            first_later_type = None

            for child in child_objs_el:
                if not isinstance(child.tag, str):
                    continue
                child_type_name = localname(child)
                if child_type_name not in TYPE_ORDER:
                    continue
                child_type_idx = TYPE_ORDER.index(child_type_name)

                if child_type_name == type_name:
                    # Inside a type — by newObjectPosition: end (default) puts the entry after
                    # the last object of the same type, byName — by name. Subsystem is never
                    # ordered by name: its tree order is the section order in the panel.
                    last_same_type = child
                    if by_name and insert_before is None and compare_metadata_names(child.text or "", obj_name_val) > 0:
                        insert_before = child
                elif child_type_idx > type_idx and first_later_type is None:
                    first_later_type = child

            if insert_before is None:
                # No place chosen by name — right after the last object of the same type,
                # i.e. before its next neighbour. first_later_type alone cannot do that:
                # with no later types in the file the entry would travel to the very end
                # of the block, out of its own group.
                if last_same_type is not None:
                    nxt = last_same_type.getnext()
                    while nxt is not None and not isinstance(nxt.tag, str):
                        nxt = nxt.getnext()
                    insert_before = nxt
                else:
                    insert_before = first_later_type

            new_el = etree.Element(f"{{{MD_NS}}}{type_name}")
            new_el.text = obj_name_val

            if insert_before is not None:
                insert_before_ref(child_objs_el, new_el, insert_before, child_indent)
            else:
                insert_before_closing(child_objs_el, new_el, child_indent)

            add_count += 1
            info(f"Added: {type_name}.{obj_name_val}")

    def do_sort_child_objects(batch_val):
        """Order the names inside a type; without a value, also the type groups.

        A type from ORDER_SENSITIVE_TYPES is not sorted by name unless it is named
        explicitly. A call without a value also puts the type groups into the canonical
        order: the platform would fix it only through a load-dump, so a non-canonical file
        produces a diff for no reason. The VALUES of the nodes are moved, not the nodes
        themselves — the indentation and file structure stay as they were.
        """
        nonlocal modify_count
        if child_objs_el is None:
            print("No <ChildObjects> element found", file=sys.stderr)
            sys.exit(1)

        # Forgiving input: case does not matter, the folder name (Catalogs → Catalog) is
        # accepted — in the dump tree the types are labelled in the plural. An empty value
        # (also a JSON null) means every kind, as "$batchVal".Trim() in cf-edit.ps1.
        text = "" if batch_val is None else str(batch_val)
        tokens = parse_batch_value(text) if text.strip() else []
        requested = []
        for token in tokens:
            canon = resolve_type_name(token)
            if not canon:
                print(f"Unknown type '{token}'. Valid: {', '.join(TYPE_ORDER)}", file=sys.stderr)
                sys.exit(1)
            requested.append(canon)

        groups = {}
        for child in child_objs_el:
            if not isinstance(child.tag, str):
                continue
            groups.setdefault(localname(child), []).append(child)

        targets = requested if requested else [t for t in groups if t not in ORDER_SENSITIVE_TYPES]
        for type_name in targets:
            elements = groups.get(type_name) or []
            if len(elements) < 2:
                continue
            names = [el.text or "" for el in elements]
            ordered = sort_metadata_names(names)
            if names == ordered:
                continue
            for el, name in zip(elements, ordered):
                el.text = name
            modify_count += 1
            info(f"Sorted: {type_name} ({len(elements)})")

        if requested:
            return

        # Without a value also put the type groups in order: a configuration assembled by
        # the skills may hold them out of canon, and the first platform export would show
        # a diff. The content of existing nodes is moved, so indentation and structure do
        # not change — the diff is only a reordering of lines. The tag name of an
        # XmlElement is immutable, so a changed type is a new node via replace(), which
        # keeps the surrounding whitespace nodes.
        elements = [c for c in child_objs_el if isinstance(c.tag, str)]
        tags = [localname(e) for e in elements]
        texts = [e.text or "" for e in elements]
        rank = [TYPE_ORDER.index(t) if t in TYPE_ORDER else len(TYPE_ORDER) for t in tags]
        # Stable order: the original position is the second key.
        order = sorted(range(len(tags)), key=lambda i: (rank[i], i))
        if order == list(range(len(tags))):
            return

        for i, src_idx in enumerate(order):
            if tags[i] == tags[src_idx]:
                elements[i].text = texts[src_idx]
                continue
            new_el = etree.Element(f"{{{MD_NS}}}{tags[src_idx]}")
            new_el.text = texts[src_idx]
            new_el.tail = elements[i].tail
            child_objs_el.replace(elements[i], new_el)
        modify_count += 1
        info(f"Reordered type groups: {len(elements)} entries")

    def do_remove_child_object(batch_val):
        nonlocal remove_count
        if child_objs_el is None:
            print("No <ChildObjects> element found", file=sys.stderr)
            sys.exit(1)

        items = parse_batch_value(batch_val)
        for item in items:
            dot_idx = item.find(".")
            if dot_idx < 1:
                print(f"Invalid format '{item}', expected 'Type.Name'", file=sys.stderr)
                sys.exit(1)
            type_name = item[:dot_idx]
            obj_name_val = item[dot_idx + 1:]
            canon_type = resolve_type_name(type_name)
            if canon_type:
                type_name = canon_type

            found = False
            for child in list(child_objs_el):
                if isinstance(child.tag, str) and localname(child) == type_name and (child.text or "") == obj_name_val:
                    remove_with_indent(child)
                    remove_count += 1
                    info(f"Removed: {type_name}.{obj_name_val}")
                    found = True
                    break
            if not found:
                warn(f"Not found: {type_name}.{obj_name_val}")

    def do_add_default_role(batch_val):
        nonlocal add_count
        items = parse_batch_value(batch_val)

        roles_el = None
        for child in props_el:
            if isinstance(child.tag, str) and localname(child) == "DefaultRoles":
                roles_el = child
                break
        if roles_el is None:
            print("No <DefaultRoles> element found in Properties", file=sys.stderr)
            sys.exit(1)

        props_indent = get_child_indent(props_el)
        if len(roles_el) == 0 and not (roles_el.text and roles_el.text.strip()):
            expand_self_closing(roles_el, props_indent)
        role_indent = get_child_indent(roles_el)

        for item in items:
            role_name = item
            if not role_name.startswith("Role."):
                role_name = f"Role.{role_name}"

            exists = False
            for child in roles_el:
                if isinstance(child.tag, str) and (child.text or "").strip() == role_name:
                    exists = True
                    break
            if exists:
                warn(f"DefaultRole already exists: {role_name}")
                continue

            frag_xml = f'<xr:Item xsi:type="xr:MDObjectRef">{role_name}</xr:Item>'
            nodes = import_fragment(frag_xml)
            if nodes:
                insert_before_closing(roles_el, nodes[0], role_indent)
                add_count += 1
                info(f"Added DefaultRole: {role_name}")

    def do_remove_default_role(batch_val):
        nonlocal remove_count
        items = parse_batch_value(batch_val)

        roles_el = None
        for child in props_el:
            if isinstance(child.tag, str) and localname(child) == "DefaultRoles":
                roles_el = child
                break
        if roles_el is None:
            print("No <DefaultRoles> element found", file=sys.stderr)
            sys.exit(1)

        for item in items:
            role_name = item
            if not role_name.startswith("Role."):
                role_name = f"Role.{role_name}"

            found = False
            for child in list(roles_el):
                if isinstance(child.tag, str) and (child.text or "").strip() == role_name:
                    remove_with_indent(child)
                    remove_count += 1
                    info(f"Removed DefaultRole: {role_name}")
                    found = True
                    break
            if not found:
                warn(f"DefaultRole not found: {role_name}")

    def do_set_default_roles(batch_val):
        nonlocal modify_count
        items = parse_batch_value(batch_val)

        roles_el = None
        for child in props_el:
            if isinstance(child.tag, str) and localname(child) == "DefaultRoles":
                roles_el = child
                break
        if roles_el is None:
            print("No <DefaultRoles> element found", file=sys.stderr)
            sys.exit(1)

        # Clear all existing children
        for ch in list(roles_el):
            roles_el.remove(ch)
        roles_el.text = None

        if not items:
            modify_count += 1
            info("Cleared DefaultRoles")
            return

        props_indent = get_child_indent(props_el)
        role_indent = props_indent + "\t"

        roles_el.text = "\r\n" + props_indent

        for item in items:
            role_name = item
            if not role_name.startswith("Role."):
                role_name = f"Role.{role_name}"

            frag_xml = f'<xr:Item xsi:type="xr:MDObjectRef">{role_name}</xr:Item>'
            nodes = import_fragment(frag_xml)
            if nodes:
                insert_before_closing(roles_el, nodes[0], role_indent)

        modify_count += 1
        info(f"Set DefaultRoles: {len(items)} roles")

    # --- set-panels (writes Ext/ClientApplicationInterface.xml from scratch) ---
    # Canonical English aliases — preferred form, used in docs and error messages.
    PANEL_UUIDS = {
        "sections":  "b553047f-c9aa-4157-978d-448ecad24248",
        "open":      "cbab57f2-a0f3-4f0a-89ea-4cb19570ab75",
        "favorites": "13322b22-3960-4d68-93a6-fe2dd7f28ca3",
        "history":   "c933ac92-92cd-459d-81cc-e0c8a83ced99",
        "functions": "b2735bd3-d822-4430-ba59-c9e869693b24",
    }
    # Russian synonyms — silently accepted (cf-info displays Russian names;
    # users may copy them straight into cf-edit value).
    PANEL_SYNONYMS = {
        "разделов": "sections",   "разделы":   "sections",
        "открытых": "open",       "открытые":  "open",
        "избранного": "favorites","избранное": "favorites",
        "истории":  "history",    "история":   "history",
        "функций":  "functions",  "функции":   "functions",
    }

    def build_panel_entry_xml(entry, indent):
        if isinstance(entry, str):
            key = entry.lower()
            key = PANEL_SYNONYMS.get(key, key)
            if key not in PANEL_UUIDS:
                allowed = ", ".join(sorted(PANEL_UUIDS.keys()))
                print(f"Unknown panel alias '{entry}'. Allowed: {allowed}", file=sys.stderr)
                sys.exit(1)
            inst = str(_uuid.uuid4())
            return f'{indent}<panel id="{inst}">\r\n{indent}\t<uuid>{PANEL_UUIDS[key]}</uuid>\r\n{indent}</panel>'
        if isinstance(entry, dict) and "group" in entry:
            children = entry["group"]
            if not children:
                print("group must contain at least one entry", file=sys.stderr)
                sys.exit(1)
            gid = str(_uuid.uuid4())
            inner = ""
            for child in children:
                child_xml = build_panel_entry_xml(child, indent + "\t\t")
                inner += f"{indent}\t<group>\r\n{child_xml}\r\n{indent}\t</group>\r\n"
            return f'{indent}<group id="{gid}">\r\n{inner}{indent}</group>'
        print(f"Panel entry must be string alias or {{group:[...]}}, got: {entry!r}", file=sys.stderr)
        sys.exit(1)

    def do_set_panels(value):
        nonlocal modify_count
        layout = value
        if isinstance(layout, str):
            layout = json_input(layout, "-Value for operation 'set-panels'",
                                "a JSON object with panel layout", inline=True)
        if not isinstance(layout, dict) or not layout:
            print("set-panels value must be non-empty object", file=sys.stderr)
            sys.exit(1)

        sides = ("top", "left", "right", "bottom")
        # Reject unknown side keys
        for k in layout.keys():
            if k not in sides:
                print(f"Unknown side '{k}'. Allowed: {', '.join(sides)}", file=sys.stderr)
                sys.exit(1)

        body_parts = []
        for side in sides:
            entries = layout.get(side)
            if entries is None:
                continue
            if not isinstance(entries, list):
                entries = [entries]
            for entry in entries:
                entry_xml = build_panel_entry_xml(entry, "\t\t")
                body_parts.append(f"\t<{side}>\r\n{entry_xml}\r\n\t</{side}>")
        body = "\r\n".join(body_parts)
        body_block = body + "\r\n" if body else ""
        declarations = (
            '\t<panelDef id="b553047f-c9aa-4157-978d-448ecad24248"/>\r\n'
            '\t<panelDef id="13322b22-3960-4d68-93a6-fe2dd7f28ca3"/>\r\n'
            '\t<panelDef id="c933ac92-92cd-459d-81cc-e0c8a83ced99"/>\r\n'
            '\t<panelDef id="cbab57f2-a0f3-4f0a-89ea-4cb19570ab75"/>\r\n'
            '\t<panelDef id="b2735bd3-d822-4430-ba59-c9e869693b24"/>'
        )
        cai_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\r\n'
            '<ClientApplicationInterface xmlns="http://v8.1c.ru/8.2/managed-application/core" '
            'xmlns:xs="http://www.w3.org/2001/XMLSchema" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
            'xsi:type="InterfaceLayouter">\r\n'
            f'{body_block}{declarations}\r\n'
            '</ClientApplicationInterface>'
        )
        ext_dir = os.path.join(config_dir, "Ext")
        os.makedirs(ext_dir, exist_ok=True)
        cai_path = os.path.join(ext_dir, "ClientApplicationInterface.xml")
        # The file is ours — canon: CRLF separators, no final newline.
        cai_xml = cai_xml.replace("\r\n", "\n").replace("\n", "\r\n").rstrip("\r\n")
        with open(cai_path, "w", encoding="utf-8-sig", newline="") as fh:
            fh.write(cai_xml)
        modify_count += 1
        info(f"Wrote panel layout: {cai_path}")

    # --- set-home-page (writes Ext/HomePageWorkArea.xml from scratch) ---
    UUID_RE = __import__("re").compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

    def normalize_form_ref(s):
        s = (s or "").strip()
        if not s:
            return s
        if UUID_RE.match(s):
            return s
        if "/" in s or "\\" in s:
            parts = [p for p in s.replace("\\", "/").split("/") if p and p.lower() != "ext"]
            if parts and parts[-1].lower() == "form.xml":
                parts = parts[:-1]
            if len(parts) >= 2:
                type_dir = parts[0]
                type_singular = DIR_TO_TYPE.get(type_dir.lower())
                if type_singular:
                    if type_singular == "CommonForm" and len(parts) >= 2:
                        return f"CommonForm.{parts[1]}"
                    if len(parts) >= 4 and parts[2].lower() == "forms":
                        return f"{type_singular}.{parts[1]}.Form.{parts[3]}"
            return s
        segs = s.split(".")
        if segs:
            head = segs[0].lower()
            if head in RU_TYPE_MAP:
                segs[0] = RU_TYPE_MAP[head]
            for i in range(1, len(segs)):
                if segs[i] == "Форма":
                    segs[i] = "Form"
            if len(segs) == 3 and segs[0] in TYPE_ORDER and segs[0] != "CommonForm":
                segs = [segs[0], segs[1], "Form", segs[2]]
        return ".".join(segs)

    def get_field(obj, keys):
        for k in keys:
            if isinstance(obj, dict) and k in obj:
                return obj[k]
        return None

    def build_home_page_item_xml(entry, indent):
        if isinstance(entry, str):
            form_ref = normalize_form_ref(entry)
            height = 10
            common = True
            roles = None
        elif isinstance(entry, dict):
            form_raw = get_field(entry, ["form", "Form"])
            if not form_raw:
                print(f"Home page item: 'form' is required, got: {entry!r}", file=sys.stderr)
                sys.exit(1)
            form_ref = normalize_form_ref(str(form_raw))
            h = get_field(entry, ["height", "Height"])
            height = int(h) if h is not None else 10
            vis = get_field(entry, ["visibility", "Visibility"])
            common = get_dsl_bool(entry, ["visibility", "Visibility"], True)
            roles = get_field(entry, ["roles"])
        else:
            print(f"Home page item must be string or object, got: {entry!r}", file=sys.stderr)
            sys.exit(1)

        vis_parts = [f"{indent}\t\t<xr:Common>{str(common).lower()}</xr:Common>"]
        if roles and isinstance(roles, dict):
            for rname, rval in roles.items():
                if not rname.startswith("Role.") and not UUID_RE.match(rname):
                    rname = f"Role.{rname}"
                rval_s = "true" if dsl_bool(rval, rname, False) else "false"
                vis_parts.append(f'{indent}\t\t<xr:Value name="{html_escape(rname, quote=True)}">{rval_s}</xr:Value>')
        vis_block = "\r\n".join(vis_parts)
        esc_form = html_escape(form_ref, quote=True)
        return (
            f"{indent}<Item>\r\n"
            f"{indent}\t<Form>{esc_form}</Form>\r\n"
            f"{indent}\t<Height>{height}</Height>\r\n"
            f"{indent}\t<Visibility>\r\n"
            f"{vis_block}\r\n"
            f"{indent}\t</Visibility>\r\n"
            f"{indent}</Item>"
        )

    def do_set_home_page(value):
        nonlocal modify_count
        layout = value
        if isinstance(layout, str):
            layout = json_input(layout, "-Value for operation 'set-home-page'",
                                "a JSON object with home page layout", inline=True)
        if not isinstance(layout, dict) or not layout:
            print("set-home-page value is empty", file=sys.stderr)
            sys.exit(1)

        allowed_templates = ("OneColumn", "TwoColumnsEqualWidth", "TwoColumnsVariableWidth")
        tmpl = get_field(layout, ["template", "WorkingAreaTemplate"]) or "TwoColumnsEqualWidth"
        if tmpl not in allowed_templates:
            print(f"Unknown template '{tmpl}'. Allowed: {', '.join(allowed_templates)}", file=sys.stderr)
            sys.exit(1)

        left_items = get_field(layout, ["left", "LeftColumn", "Column"])
        right_items = get_field(layout, ["right", "RightColumn"])

        known = {"template", "WorkingAreaTemplate", "left", "LeftColumn", "Column", "right", "RightColumn"}
        for k in layout.keys():
            if k not in known:
                print(f"Unknown key '{k}'. Allowed: template, left, right", file=sys.stderr)
                sys.exit(1)

        left_keys = [k for k in layout.keys() if k in ("left", "LeftColumn", "Column")]
        if len(left_keys) > 1:
            print(f"Keys {', '.join(left_keys)} all mean the first column - give one of them", file=sys.stderr)
            sys.exit(1)
        if "Column" in left_keys and tmpl != "OneColumn":
            print(f"Key 'Column' is the single column of template 'OneColumn'; template '{tmpl}' "
                  f"takes 'left' and 'right'", file=sys.stderr)
            sys.exit(1)

        if tmpl == "OneColumn" and right_items:
            print("Template 'OneColumn' cannot have items in 'right' column", file=sys.stderr)
            sys.exit(1)

        def build_column(tag, items):
            if not items:
                return f"\t<{tag}/>"
            if not isinstance(items, list):
                items = [items]
            if not items:
                return f"\t<{tag}/>"
            blocks = [build_home_page_item_xml(it, "\t\t") for it in items]
            body = "\r\n".join(blocks)
            return f"\t<{tag}>\r\n{body}\r\n\t</{tag}>"

        # The platform has one column in <Column>, not LeftColumn/RightColumn, for
        # OneColumn: it rejects LeftColumn there ("Текущее LeftColumn, ожидаемое Column",
        # measured on 8.3.24).
        if tmpl == "OneColumn":
            columns_xml = build_column("Column", left_items)
        else:
            columns_xml = (build_column("LeftColumn", left_items) + "\r\n"
                           + build_column("RightColumn", right_items))

        hp_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\r\n'
            '<HomePageWorkArea xmlns="http://v8.1c.ru/8.3/xcf/extrnprops" '
            'xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" '
            'xmlns:xs="http://www.w3.org/2001/XMLSchema" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
            f'version="{format_version}">\r\n'
            f'\t<WorkingAreaTemplate>{tmpl}</WorkingAreaTemplate>\r\n'
            f'{columns_xml}\r\n'
            '</HomePageWorkArea>'
        )

        ext_dir = os.path.join(config_dir, "Ext")
        os.makedirs(ext_dir, exist_ok=True)
        hp_path = os.path.join(ext_dir, "HomePageWorkArea.xml")
        # The file is ours — canon: CRLF separators, no final newline.
        hp_xml = hp_xml.replace("\r\n", "\n").replace("\n", "\r\n").rstrip("\r\n")
        with open(hp_path, "w", encoding="utf-8-sig", newline="") as fh:
            fh.write(hp_xml)
        modify_count += 1
        info(f"Wrote home page layout: {hp_path}")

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
        op_value = op.get("value", args.Value or "")

        if op_name == "modify-property":
            do_modify_property(op_value if isinstance(op_value, str) else str(op_value))
        elif op_name == "add-childObject":
            do_add_child_object(op_value if isinstance(op_value, str) else str(op_value))
        elif op_name == "remove-childObject":
            do_remove_child_object(op_value if isinstance(op_value, str) else str(op_value))
        elif op_name == "add-defaultRole":
            do_add_default_role(op_value if isinstance(op_value, str) else str(op_value))
        elif op_name == "remove-defaultRole":
            do_remove_default_role(op_value if isinstance(op_value, str) else str(op_value))
        elif op_name == "set-defaultRoles":
            do_set_default_roles(op_value if isinstance(op_value, str) else str(op_value))
        elif op_name == "set-panels":
            do_set_panels(op_value)
        elif op_name == "set-home-page":
            do_set_home_page(op_value)
        elif op_name == "sort-childObjects":
            do_sort_child_objects(op_value)
        else:
            print(f"Unknown operation: {op_name}", file=sys.stderr)
            sys.exit(1)

    # --- Save ---
    save_xml_bom(tree, resolved_path)
    info(f"Saved: {resolved_path}")

    # --- Auto-validate ---
    # Local: the validator is the sibling cf-validate.py; the upstream
    # ../../cf-validate/scripts path does not exist in this layout. A missing sibling or a
    # non-zero validator exit is the run's result: the edit is already written, and exit 0
    # would hide that it was not checked.
    validate_exit_code = 0
    if not args.NoValidate:
        validate_script = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "cf-validate.py"))
        if os.path.isfile(validate_script):
            print()
            print("--- Running cf-validate ---")
            completed = subprocess.run([sys.executable, validate_script, "-ConfigPath", resolved_path])
            validate_exit_code = completed.returncode
            if validate_exit_code != 0:
                print(f"[ERROR] cf-validate завершился с кодом {validate_exit_code}: изменение записано, "
                      f"но проверка не пройдена. Разберите вывод выше перед загрузкой в базу.",
                      file=sys.stderr)
        else:
            print(f"[ERROR] cf-validate не найден по пути {validate_script}. Изменение записано, но НЕ проверено.",
                  file=sys.stderr)
            validate_exit_code = 1

    # --- Summary ---
    print()
    print("=== cf-edit summary ===")
    print(f"  Configuration: {obj_name}")
    print(f"  Added:         {add_count}")
    print(f"  Removed:       {remove_count}")
    print(f"  Modified:      {modify_count}")
    if validate_exit_code != 0:
        sys.exit(validate_exit_code)
    sys.exit(0)


if __name__ == "__main__":
    main()
