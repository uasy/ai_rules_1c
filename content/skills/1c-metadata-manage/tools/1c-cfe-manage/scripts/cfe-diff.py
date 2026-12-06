#!/usr/bin/env python3
# cfe-diff v2.2 — Analyze 1C configuration extension (CFE): borrowed objects,
# interceptors, own members, form changes. Python port of cfe-diff.ps1 v2.2.
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
#
# The CLI and the report follow cfe-diff.ps1 v2.2: -Mode overview (the former
# Mode A), -Name / -Expand, -Limit / -Offset and -OutFile, borrowed objects
# without changes folded into the summary, details of the own methods, own
# sub-objects and form changes. The old Mode B transfer check is not ported: a
# transfer-mode call points at cfe-transfer, exactly as the PowerShell original.
#
# Local: the inventory is wider than the upstream report in these places —
#   - object types outside the child-type map are resolved by their descriptor
#     and Language is reported instead of skipped;
#   - properties the platform marks as extended (<xr:PropertyState>) are listed
#     with detail for Type, Content, Rights, Predefined and CommandInterface;
#     an adopted subsystem's added Content is listed too;
#   - modules are reported under Ext/ recursively (a common form keeps its
#     module at Ext/Form/Module.bsl), under Commands/ and in the root Ext/;
#     the root modules are reported as [CONFIGURATION] in every run, including
#     a -Name run;
#   - a module that declares nothing is named, so an existing empty or
#     commented-out module is visible to the analysis;
#   - borrowed forms and nested subsystems are reported with their own
#     children and content;
#   - the run ends with === Unclassified files: N ===, one line per file no
#     line above interpreted; a non-zero -Offset starts the output with
#     [INFO] Offset ... so a page can never pass for the start of the report.
# These are the differences recorded in adaptation.md; cfe-diff.ps1 stays as
# upstream.

import argparse
import os
import re
import sys
from lxml import etree

# --- Namespaces ---

MD_NS = "http://v8.1c.ru/8.3/MDClasses"
XR_NS = "http://v8.1c.ru/8.3/xcf/readable"
FORM_NS = "http://v8.1c.ru/8.3/xcf/logform"
DATA_CORE_NS = "http://v8.1c.ru/8.1/data/core"
DATA_UI_NS = "http://v8.1c.ru/8.1/data/ui"
CFG_NS = "http://v8.1c.ru/8.1/data/enterprise/current-config"
DCS_SET_NS = "http://v8.1c.ru/8.1/data-composition-system/settings"
DCS_CORE_NS = "http://v8.1c.ru/8.1/data-composition-system/core"
XSD_NS = "http://www.w3.org/2001/XMLSchema"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"

NS = {
    "md": MD_NS,
    "xr": XR_NS,
    "d": FORM_NS,
    "v8": DATA_CORE_NS,
    "v8ui": DATA_UI_NS,
    "cfg": CFG_NS,
    "dcsset": DCS_SET_NS,
    "dcscor": DCS_CORE_NS,
    "xs": XSD_NS,
    "xsi": XSI_NS,
}

# --- Type -> directory mapping ---

CHILD_TYPE_DIR_MAP = {
    "Catalog": "Catalogs",
    "Document": "Documents",
    "Enum": "Enums",
    "CommonModule": "CommonModules",
    "CommonPicture": "CommonPictures",
    "CommonCommand": "CommonCommands",
    "CommonTemplate": "CommonTemplates",
    "ExchangePlan": "ExchangePlans",
    "Report": "Reports",
    "DataProcessor": "DataProcessors",
    "InformationRegister": "InformationRegisters",
    "AccumulationRegister": "AccumulationRegisters",
    "ChartOfCharacteristicTypes": "ChartsOfCharacteristicTypes",
    "ChartOfAccounts": "ChartsOfAccounts",
    "AccountingRegister": "AccountingRegisters",
    "ChartOfCalculationTypes": "ChartsOfCalculationTypes",
    "CalculationRegister": "CalculationRegisters",
    "BusinessProcess": "BusinessProcesses",
    "Task": "Tasks",
    "Subsystem": "Subsystems",
    "Role": "Roles",
    "Constant": "Constants",
    "FunctionalOption": "FunctionalOptions",
    "DefinedType": "DefinedTypes",
    "FunctionalOptionsParameter": "FunctionalOptionsParameters",
    "CommonForm": "CommonForms",
    "DocumentJournal": "DocumentJournals",
    "SessionParameter": "SessionParameters",
    "StyleItem": "StyleItems",
    "EventSubscription": "EventSubscriptions",
    "ScheduledJob": "ScheduledJobs",
    "SettingsStorage": "SettingsStorages",
    "FilterCriterion": "FilterCriteria",
    "CommandGroup": "CommandGroups",
    "DocumentNumerator": "DocumentNumerators",
    "Sequence": "Sequences",
    "ExternalDataSource": "ExternalDataSources",
    "IntegrationService": "IntegrationServices",
    "CommonAttribute": "CommonAttributes",
    "Style": "Styles",
    "XDTOPackage": "XDTOPackages",
    "WebService": "WebServices",
    "HTTPService": "HTTPServices",
    "WSReference": "WSReferences",
    "Bot": "Bots",
    "PaletteColor": "PaletteColors",
    # Local: Language is reported as an object (upstream skips it); the entry
    # also keeps the report readable for an extension that only carries one.
    "Language": "Languages",
}

# Local: ChildObjects entries serialized as a bare name — their Properties
# (and ObjectBelonging) live in <object dir>/<folder>/<name>.xml.
BARE_CHILD_DIRS = {
    "Form": "Forms",
    "Template": "Templates",
    "Subsystem": "Subsystems",
}

# Detail budget of the PowerShell original: up to this many lines the whole
# report is printed, above it only summaries and -Name opens chosen details.
DETAIL_BUDGET = 80

# --- BSL keywords in both spellings (verbatim from cfe-diff.ps1) ---

BSL_KEYWORDS = {
    "ru": {
        "Async": "Асинх", "Proc": "Процедура", "EndProc": "КонецПроцедуры",
        "Func": "Функция", "EndFunc": "КонецФункции", "Val": "Знач",
        "Region": "Область", "EndRegion": "КонецОбласти",
        "If": "Если", "Then": "Тогда", "ElsIf": "ИначеЕсли", "Else": "Иначе",
        "EndIf": "КонецЕсли",
        "And": "И", "Or": "Или", "Not": "НЕ",
        "Insert": "Вставка", "EndInsert": "КонецВставки",
        "Delete": "Удаление", "EndDelete": "КонецУдаления",
        "Before": "Перед", "After": "После", "Around": "Вместо",
        "Control": "ИзменениеИКонтроль", "Proceed": "ПродолжитьВызов",
        "Return": "Возврат", "ResultVar": "Результат",
        "Directives": ["НаКлиенте", "НаСервере", "НаСервереБезКонтекста",
                       "НаКлиентеНаСервереБезКонтекста", "НаКлиентеНаСервере"],
    },
    "en": {
        "Async": "Async", "Proc": "Procedure", "EndProc": "EndProcedure",
        "Func": "Function", "EndFunc": "EndFunction", "Val": "Val",
        "Region": "Region", "EndRegion": "EndRegion",
        "If": "If", "Then": "Then", "ElsIf": "ElsIf", "Else": "Else",
        "EndIf": "EndIf",
        "And": "And", "Or": "Or", "Not": "Not",
        "Insert": "Insert", "EndInsert": "EndInsert",
        "Delete": "Delete", "EndDelete": "EndDelete",
        "Before": "Before", "After": "After", "Around": "Around",
        "Control": "ChangeAndValidate", "Proceed": "ProceedWithCall",
        "Return": "Return", "ResultVar": "Result",
        "Directives": ["AtClient", "AtServer", "AtServerNoContext",
                       "AtClientAtServerNoContext", "AtClientAtServer"],
    },
}

INTERCEPTOR_KEYS = ("Before", "After", "Control", "Around")


def kw_alt(key):
    """Regex alternation for a keyword in both spellings."""
    return "(?:" + BSL_KEYWORDS["ru"][key] + "|" + BSL_KEYWORDS["en"][key] + ")"


# --- Small helpers ---

def local_name(node):
    if not isinstance(getattr(node, "tag", None), str):
        return ""
    return etree.QName(node.tag).localname


def inner_text(node):
    return "" if node is None else "".join(node.itertext())


def first_element(root):
    return next((c for c in root if isinstance(c.tag, str)), None)


def get_short(text, n=40):
    t = re.sub(r"\s+", " ", text or "").strip()
    if len(t) > n:
        return t[:n] + "…"
    return t


def get_plural(n, word):
    return f"1 {word}" if n == 1 else f"{n} {word}s"


def get_rel_path(root, full):
    r = os.path.abspath(root).rstrip("\\/")
    f = os.path.abspath(full)
    return os.path.relpath(f, r).replace("\\", "/")


def get_kind_word(name):
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", name)
    return spaced.lower()


def files_under(path):
    out = set()
    if os.path.isfile(path):
        out.add(os.path.normpath(path))
    elif os.path.isdir(path):
        for dirpath, _dirs, filenames in os.walk(path):
            for fn in filenames:
                out.add(os.path.normpath(os.path.join(dirpath, fn)))
    return out


def read_bsl_lines(path):
    if not path or not os.path.isfile(path):
        return None
    with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
        return fh.read().splitlines()


# --- Path resolution ---

def resolve_input_path(raw):
    p = raw.strip()
    if not os.path.isabs(p):
        p = os.path.join(os.getcwd(), p)
    if os.path.isfile(p):
        p = os.path.dirname(p)
    return os.path.abspath(p)


# --- Configuration and metadata objects ---

def read_configuration_props(directory):
    path = os.path.join(directory, "Configuration.xml")
    if not os.path.isfile(path):
        return None
    try:
        doc = etree.parse(path, etree.XMLParser(remove_blank_text=False))
    except Exception:
        return None
    root = doc.getroot()
    props = root.find(".//md:Configuration/md:Properties", NS)
    children = root.find(".//md:Configuration/md:ChildObjects", NS)

    def text_of(tag):
        node = props.find(f"md:{tag}", NS) if props is not None else None
        return (node.text or "") if node is not None else ""

    return {
        "dir": directory,
        "name": text_of("Name"),
        "prefix": text_of("NamePrefix"),
        "purpose": text_of("ConfigurationExtensionPurpose"),
        "is_extension": (props is not None
                         and props.find("md:ConfigurationExtensionPurpose", NS) is not None),
        "children": children,
    }


def read_md_object(path):
    if not path or not os.path.isfile(path):
        return None
    try:
        doc = etree.parse(path, etree.XMLParser(remove_blank_text=False))
    except Exception:
        return None
    el = first_element(doc.getroot())
    if el is None:
        return None
    return {
        "el": el,
        "props": el.find("md:Properties", NS),
        "children": el.find("md:ChildObjects", NS),
        "file": path,
    }


def test_adopted_node(node):
    if node is None:
        return False
    if local_name(node) == "Properties":
        props = node
    else:
        props = node.find("md:Properties", NS)
    if props is None:
        return False
    ob = props.find("md:ObjectBelonging", NS)
    return ob is not None and (ob.text or "") == "Adopted"


def get_md_child_name(node):
    name = node.find("md:Properties/md:Name", NS)
    if name is not None and name.text:
        return name.text
    return (node.text or "").strip()


def test_has_element_child(node):
    return any(isinstance(c.tag, str) for c in node)


def resolve_type_dir(obj_type, obj_name, extension_path):
    """Local: folder of a top-level object. The map first; otherwise the first
    top-level folder holding <name>.xml whose root element is <obj_type>."""
    if obj_type in CHILD_TYPE_DIR_MAP:
        return CHILD_TYPE_DIR_MAP[obj_type]
    try:
        entries = sorted(os.listdir(extension_path))
    except OSError:
        return None
    for entry in entries:
        candidate = os.path.join(extension_path, entry, f"{obj_name}.xml")
        if not os.path.isfile(candidate):
            continue
        try:
            root = etree.parse(candidate).getroot()
        except Exception:
            continue
        first = first_element(root)
        if first is not None and local_name(first) == obj_type:
            CHILD_TYPE_DIR_MAP[obj_type] = entry
            return entry
    return None


def get_obj_context(ext_dir, obj_type, obj_name):
    dir_name = resolve_type_dir(obj_type, obj_name, ext_dir)
    if dir_name is None:
        return {"known": False}
    file = os.path.join(ext_dir, dir_name, f"{obj_name}.xml")
    md = read_md_object(file)
    return {
        "known": True,
        "type": obj_type,
        "name": obj_name,
        "id": f"{obj_type}.{obj_name}",
        "dir": dir_name,
        "obj_dir": os.path.join(ext_dir, dir_name, obj_name),
        "file": file,
        "md": md,
        "exists": os.path.isfile(file),
        "readable": md is not None,
        "borrowed": bool(md and test_adopted_node(md["props"])),
    }


def get_obj_forms(ctx):
    """Forms of an object: borrowed ones carry <BaseForm>; a common form is a
    form itself."""
    forms = []
    if ctx["type"] == "CommonForm":
        forms.append({
            "label": "Form", "name": ctx["name"],
            "xml": os.path.join(ctx["obj_dir"], "Ext", "Form.xml"),
            "module": os.path.join(ctx["obj_dir"], "Ext", "Form", "Module.bsl"),
            "own": not ctx["borrowed"], "dir": ctx["obj_dir"],
        })
        return forms
    md = ctx["md"]
    if not md or md["children"] is None:
        return forms
    for c in md["children"]:
        if local_name(c) != "Form":
            continue
        fn = (c.text or "").strip()
        fdir = os.path.join(ctx["obj_dir"], "Forms", fn)
        desc = read_md_object(os.path.join(ctx["obj_dir"], "Forms", f"{fn}.xml"))
        own = not (desc is not None and test_adopted_node(desc["props"]))
        forms.append({
            "label": f"Form.{fn}", "name": fn,
            "xml": os.path.join(fdir, "Ext", "Form.xml"),
            "module": os.path.join(fdir, "Ext", "Form", "Module.bsl"),
            "own": own, "dir": fdir,
        })
    return forms


def iter_children(ctx):
    """ChildObjects entries: kind, name, ownership, descriptor of a bare name."""
    result = []
    md = ctx["md"]
    if not md or md["children"] is None:
        return result
    for c in md["children"]:
        if not isinstance(c.tag, str):
            continue
        kind = local_name(c)
        props = c.find("md:Properties", NS)
        if props is not None:
            name_el = props.find("md:Name", NS)
            result.append({
                "kind": kind,
                "name": name_el.text if name_el is not None and name_el.text else "?",
                "own": not test_adopted_node(c),
                "descriptor": None, "md": None, "node": c,
            })
            continue
        name = (c.text or "").strip()
        sub = BARE_CHILD_DIRS.get(kind)
        descriptor = os.path.join(ctx["obj_dir"], sub, f"{name}.xml") if sub else None
        desc_md = read_md_object(descriptor) if descriptor else None
        own = None if desc_md is None else (not test_adopted_node(desc_md["props"]))
        result.append({"kind": kind, "name": name, "own": own,
                       "descriptor": descriptor, "md": desc_md, "node": c})
    return result


def get_obj_modules(ctx, forms):
    """BSL modules of an object without those of its own forms and commands
    (they move as a whole)."""
    obj_dir = ctx["obj_dir"]
    if not os.path.isdir(obj_dir):
        return []
    skip_dirs = []
    for f in forms:
        if f["own"] and ctx["type"] != "CommonForm":
            skip_dirs.append(os.path.abspath(f["dir"]))
    md = ctx["md"]
    if md and md["children"] is not None:
        for c in md["children"]:
            if local_name(c) != "Command":
                continue
            if not test_adopted_node(c):
                skip_dirs.append(os.path.abspath(
                    os.path.join(obj_dir, "Commands", get_md_child_name(c))))
    found = []
    for dirpath, dirs, filenames in os.walk(obj_dir):
        dirs.sort()
        for fn in filenames:
            if fn.lower().endswith(".bsl"):
                full = os.path.join(dirpath, fn)
                found.append((get_rel_path(obj_dir, full), full))
    found.sort(key=lambda pair: pair[0])
    result = []
    for _rel, full in found:
        full_abs = os.path.abspath(full)
        skip = False
        for sd in skip_dirs:
            head = sd + os.sep
            if full_abs.lower().startswith(head.lower()):
                skip = True
                break
        if not skip:
            result.append(full)
    return result


# --- Type formatting (verbatim behaviour from cfe-diff.ps1) ---

def format_type(type_node):
    if type_node is None or len(type_node) == 0:
        return ""
    type_set = type_node.find("v8:TypeSet", NS)
    if type_set is not None:
        return re.sub(r"^(?:cfg|d\d+p\d+):", "", inner_text(type_set))
    types = type_node.findall("v8:Type", NS)
    if not types:
        return ""
    parts = []
    for t in types:
        raw = inner_text(t)
        if raw == "xs:string":
            sq = type_node.find("v8:StringQualifiers/v8:Length", NS)
            al = type_node.find("v8:StringQualifiers/v8:AllowedLength", NS)
            try:
                length = int((sq.text or "0").strip()) if sq is not None else 0
            except (TypeError, ValueError):
                length = 0
            if al is not None and (al.text or "") == "Fixed":
                parts.append(f"string({length},fixed)")
            elif length > 0:
                parts.append(f"string({length})")
            else:
                parts.append("string")
        elif raw == "xs:decimal":
            nq = type_node.find("v8:NumberQualifiers", NS)
            if nq is not None:
                d = nq.find("v8:Digits", NS)
                f = nq.find("v8:FractionDigits", NS)
                s = nq.find("v8:AllowedSign", NS)
                digits = (d.text or "0") if d is not None else "0"
                frac = (f.text or "0") if f is not None else "0"
                if s is not None and (s.text or "") == "Nonnegative":
                    parts.append(f"decimal({digits},{frac},nonneg)")
                else:
                    parts.append(f"decimal({digits},{frac})")
            else:
                # No qualifiers: the platform reads the number as 0,0.
                parts.append("decimal(0,0)")
        elif raw == "xs:boolean":
            parts.append("boolean")
        elif raw == "xs:dateTime":
            dq = type_node.find("v8:DateQualifiers/v8:DateFractions", NS)
            if dq is not None:
                value = dq.text or ""
                if value == "Date":
                    parts.append("date")
                elif value == "Time":
                    parts.append("time")
                else:
                    parts.append("dateTime")
            else:
                parts.append("dateTime")
        elif raw == "xs:binary":
            parts.append("binary")
        elif raw.startswith("cfg:") or re.match(r"^d\d+p\d+:", raw):
            parts.append(re.sub(r"^(?:cfg|d\d+p\d+):", "", raw))
        elif raw == "v8:ValueTable":
            parts.append("ValueTable")
        elif raw == "v8:ValueTree":
            parts.append("ValueTree")
        elif raw == "v8:ValueListType":
            parts.append("ValueList")
        elif raw == "v8:TypeDescription":
            parts.append("TypeDescription")
        elif raw == "v8:Universal":
            parts.append("Universal")
        elif raw == "v8:FixedArray":
            parts.append("FixedArray")
        elif raw == "v8:FixedStructure":
            parts.append("FixedStructure")
        elif raw == "v8ui:FormattedString":
            parts.append("FormattedString")
        elif raw == "v8ui:Picture":
            parts.append("Picture")
        elif raw == "v8ui:Color":
            parts.append("Color")
        elif raw == "v8ui:Font":
            parts.append("Font")
        elif raw.startswith("dcsset:"):
            parts.append(raw.replace("dcsset:", "DCS."))
        elif raw.startswith("dcssch:"):
            parts.append(raw.replace("dcssch:", "DCS."))
        elif raw.startswith("dcscor:"):
            parts.append(raw.replace("dcscor:", "DCS."))
        else:
            parts.append(raw)
    return " | ".join(parts)


# --- Form diff helpers ---

SKIP_ELEMENTS = {
    "ExtendedTooltip", "ContextMenu", "AutoCommandBar", "SearchStringAddition",
    "ViewStatusAddition", "SearchControlAddition",
}

FORM_STRUCTURAL = {"ChildItems", "Attributes", "Commands", "Parameters", "Events",
                   "CommandInterface", "BaseForm"}


def get_element_tag(node):
    name = local_name(node)
    if name == "UsualGroup":
        group_node = node.find("d:Group", NS)
        orient = ""
        if group_node is not None:
            orient = {"Vertical": ":V", "Horizontal": ":H",
                      "AlwaysHorizontal": ":AH", "AlwaysVertical": ":AV"}.get(
                          group_node.text or "", "")
        beh = node.find("d:Behavior", NS)
        collapse = ",collapse" if beh is not None and (beh.text or "") == "Collapsible" else ""
        return f"[Group{orient}{collapse}]"
    return {
        "InputField": "[Input]", "CheckBoxField": "[Check]",
        "LabelDecoration": "[Label]", "LabelField": "[LabelField]",
        "PictureDecoration": "[Picture]", "PictureField": "[PicField]",
        "CalendarField": "[Calendar]", "Table": "[Table]",
        "Button": "[Button]", "CommandBar": "[CmdBar]", "Pages": "[Pages]",
        "Page": "[Page]", "Popup": "[Popup]", "ButtonGroup": "[BtnGroup]",
        "ColumnGroup": "[ColGroup]", "AutoCommandBar": "[CmdBar]",
        "ContextMenu": "[ContextMenu]",
    }.get(name, f"[{name}]")


def read_form_doc(path):
    if not path or not os.path.isfile(path):
        return None
    try:
        return etree.parse(path, etree.XMLParser(remove_blank_text=False))
    except Exception:
        return None


def test_form_element(node):
    return (isinstance(node.tag, str) and node.get("name") is not None
            and node.get("id") is not None)


def add_form_elements(node, parent_name, ancestors, idx):
    kids = []
    for c in node:
        if not isinstance(c.tag, str):
            continue
        if local_name(c) == "ChildItems":
            for cc in c:
                if test_form_element(cc):
                    kids.append(cc)
        elif test_form_element(c):
            kids.append(c)
    names = [k.get("name") for k in kids]
    for i, kid in enumerate(kids):
        nm = names[i]
        key = nm.lower()
        if key in idx:
            continue
        rec = {"name": nm, "node": kid, "parent": parent_name,
               "ancestors": list(ancestors), "siblings": names,
               "pos": i, "has_kids": False}
        idx[key] = rec
        add_form_elements(kid, nm, ancestors + [nm], idx)
    if parent_name and parent_name.lower() in idx and kids:
        idx[parent_name.lower()]["has_kids"] = True


def get_form_element_index(part):
    idx = {}
    add_form_elements(part, "", [], idx)
    return idx


def get_lcs_set(a, b):
    n, m = len(a), len(b)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            if a[i].lower() == b[j].lower():
                dp[i][j] = dp[i + 1][j + 1] + 1
            else:
                dp[i][j] = max(dp[i + 1][j], dp[i][j + 1])
    keep = set()
    i = j = 0
    while i < n and j < m:
        if a[i].lower() == b[j].lower():
            keep.add(a[i].lower())
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            i += 1
        else:
            j += 1
    return keep


def get_moved_set(mi, bi):
    moved = set()
    groups = {}
    for rec in mi.values():
        name = rec["name"]
        key = name.lower()
        if key not in bi:
            continue
        b = bi[key]
        if (rec["parent"] or "").lower() != (b["parent"] or "").lower():
            moved.add(key)
            continue
        groups.setdefault("|" + (rec["parent"] or "").lower(), []).append(name)
    base_names = [rec["name"] for rec in bi.values()]
    for group in groups.values():
        if len(group) < 2:
            continue
        in_group = {x.lower() for x in group}
        base_order = [n for n in base_names if n.lower() in in_group]
        keep = get_lcs_set(group, base_order)
        for x in group:
            if x.lower() not in keep:
                moved.add(x.lower())
    return moved


def get_prop_map(node, root=False):
    m = {}
    for c in node:
        if not isinstance(c.tag, str):
            continue
        name = local_name(c)
        if name in ("ChildItems", "Events"):
            continue
        if root and name in FORM_STRUCTURAL:
            continue
        if test_form_element(c):
            continue
        key = name
        i = 2
        while key in m:
            key = f"{name}#{i}"
            i += 1
        m[key] = c
    return m


def add_node_canon(sb, node):
    attrs = []
    for a_name, a_value in node.attrib.items():
        local = etree.QName(a_name).localname
        if local in ("id", "xmlns"):
            continue
        attrs.append(f"{local}={a_value}")
    attrs.sort()
    sb.append("<")
    sb.append(local_name(node))
    if attrs:
        sb.append(" ")
        sb.append(" ".join(attrs))
    sb.append(">")
    if node.text:
        sb.append(re.sub(r"\s+", " ", node.text).strip())
    for c in node:
        if isinstance(c.tag, str):
            add_node_canon(sb, c)
        if c.tail:
            sb.append(re.sub(r"\s+", " ", c.tail).strip())
    sb.append("</>")


def get_node_canon(node):
    if node is None:
        return ""
    if not isinstance(node.tag, str):
        return re.sub(r"\s+", " ", node.text or "").strip()
    sb = []
    add_node_canon(sb, node)
    return "".join(sb)


def remove_ext_prefix(text, prefix):
    if not prefix or not text:
        return text
    return re.sub(r"(?<!\w)" + re.escape(prefix) + r"(?=\w)", "", text,
                  flags=re.IGNORECASE)


def get_cmp_key(node, prefix):
    if node is None:
        return None
    canon = re.sub(r"(?<![\w])(?:cfg|d\d+p\d+):", "", get_node_canon(node),
                   flags=re.IGNORECASE)
    return remove_ext_prefix(canon, prefix)


def test_same_prop(a, b):
    if a is None or b is None:
        return a is None and b is None
    if outer_collapsed(a) == outer_collapsed(b):
        return True
    return get_cmp_key(a, "") == get_cmp_key(b, "")


def outer_collapsed(node):
    return re.sub(r"\s+", " ", etree.tostring(node, encoding="unicode"))


def get_prop_display(node):
    if node is None:
        return ""
    content = node.find("v8:item/v8:content", NS)
    if content is not None:
        return '"' + get_short(inner_text(content), 40) + '"'
    if test_has_element_child(node):
        return "{…}"
    return get_short(inner_text(node), 40)


def get_event_list(node):
    res = []
    if node is None:
        return res
    for e in node.findall("d:Events/d:Event", NS):
        res.append({"name": e.get("name") or "", "call_type": e.get("callType") or "",
                    "handler": (e.text or "").strip()})
    return res


def get_event_key_set(events):
    return {f"{e['name']}|{e['call_type']}".lower() for e in events}


def get_section_map(root, section, item):
    m = {}
    for x in root.findall(f"d:{section}/d:{item}", NS):
        name = x.get("name")
        if name and name not in m:
            m[name] = x
    return m


def get_form_diff(form_xml):
    doc = read_form_doc(form_xml)
    if doc is None:
        return None
    root = doc.getroot()
    base = root.find("d:BaseForm", NS)
    result = {
        "is_borrowed": base is not None, "root": root,
        "elements": [], "removed": [], "attributes": [], "columns": [],
        "commands": [], "parameters": [], "events": [], "form_props": [],
        "blocks": [], "appearance": [], "total": 0, "main_index": None,
    }
    if base is None:
        return result
    mi = get_form_element_index(root)
    bi = get_form_element_index(base)
    result["main_index"] = mi
    moved_set = get_moved_set(mi, bi)
    for rec in mi.values():
        name = rec["name"]
        key = name.lower()
        if key not in bi:
            # Context menu / tooltip that come with an added element carry
            # nothing of their own.
            if (local_name(rec["node"]) in SKIP_ELEMENTS and rec["parent"]
                    and rec["parent"].lower() not in bi and not rec["has_kids"]):
                continue
            result["elements"].append({"kind": "added", "rec": rec, "props": [],
                                       "moved": False, "old_parent": ""})
            continue
        b = bi[key]
        pm = get_prop_map(rec["node"])
        pb = get_prop_map(b["node"])
        props = []
        for k, v in pm.items():
            if k not in pb:
                props.append({"key": k, "old": None, "new": v})
            elif not test_same_prop(v, pb[k]):
                props.append({"key": k, "old": pb[k], "new": v})
        for k, v in pb.items():
            if k not in pm:
                props.append({"key": k, "old": v, "new": None})
        moved = key in moved_set
        if props or moved:
            kind = "changed" if props else "moved"
            result["elements"].append({"kind": kind, "rec": rec, "props": props,
                                       "moved": moved, "old_parent": b["parent"]})
        base_events = get_event_key_set(get_event_list(b["node"]))
        for e in get_event_list(rec["node"]):
            if f"{e['name']}|{e['call_type']}".lower() not in base_events:
                result["events"].append({"scope": name, "name": e["name"],
                                         "call_type": e["call_type"],
                                         "handler": e["handler"]})
    for rec in bi.values():
        key = rec["name"].lower()
        if key in mi:
            continue
        if (local_name(rec["node"]) in SKIP_ELEMENTS and rec["parent"]
                and rec["parent"].lower() not in mi):
            continue
        result["removed"].append(rec["name"])

    base_events = get_event_key_set(get_event_list(base))
    for e in get_event_list(root):
        if f"{e['name']}|{e['call_type']}".lower() not in base_events:
            result["events"].append({"scope": "", "name": e["name"],
                                     "call_type": e["call_type"],
                                     "handler": e["handler"]})

    for section, item, target in (("Attributes", "Attribute", "attributes"),
                                  ("Commands", "Command", "commands"),
                                  ("Parameters", "Parameter", "parameters")):
        mm = get_section_map(root, section, item)
        bm = get_section_map(base, section, item)
        for nm, x in mm.items():
            changed = nm in bm
            if changed and item == "Attribute":
                had = {c.get("name") for c in bm[nm].findall("d:Columns/d:Column", NS)}
                for c in x.findall("d:Columns/d:Column", NS):
                    cn = c.get("name")
                    if not cn or cn in had:
                        continue
                    ft = format_type(c.find("d:Type", NS))
                    result["columns"].append({"attr": nm, "name": cn,
                                              "info": f": {ft}" if ft else "",
                                              "node": c})
            if changed and item != "Command":
                continue
            base_acts = set()
            if changed:
                for a in bm[nm].findall("d:Action", NS):
                    base_acts.add(f"{a.get('callType') or ''}|{(a.text or '').strip()}".lower())
            info = ""
            actions = []
            if item == "Command":
                acts = []
                for a in x.findall("d:Action", NS):
                    ct = a.get("callType") or ""
                    h = (a.text or "").strip()
                    if changed and (not ct or f"{ct}|{h}".lower() in base_acts):
                        continue
                    actions.append({"handler": h, "call_type": ct})
                    acts.append(f"{h}[{ct}]" if ct else h)
                if changed and not actions:
                    continue
                if acts:
                    info = " -> " + ", ".join(acts)
            else:
                ft = format_type(x.find("d:Type", NS))
                if ft:
                    info = f": {ft}"
            result[target].append({"name": nm, "info": info, "actions": actions,
                                   "changed": changed, "node": x})

    def ca_rules(part):
        rules = []
        for it in part.findall("d:Attributes/d:ConditionalAppearance/dcsset:item", NS):
            rules.append({"key": get_cmp_key(it, ""), "node": it})
        return rules

    main_rules = ca_rules(root)
    base_rules = ca_rules(base)
    left = [x["key"] for x in base_rules]
    for x in main_rules:
        if x["key"] in left:
            left.remove(x["key"])
        else:
            result["appearance"].append({"kind": "added", "key": x["key"],
                                         "node": x["node"]})
    left = [x["key"] for x in main_rules]
    for x in base_rules:
        if x["key"] in left:
            left.remove(x["key"])
        else:
            result["appearance"].append({"kind": "removed", "key": x["key"],
                                         "node": x["node"]})

    mn = root.find("d:CommandInterface", NS)
    bn = base.find("d:CommandInterface", NS)
    if not test_same_prop(mn, bn):
        result["blocks"].append({"name": "CommandInterface",
                                 "xpath": "d:CommandInterface", "node": mn})

    pm = get_prop_map(root, root=True)
    pb = get_prop_map(base, root=True)
    for k, v in pm.items():
        if k not in pb:
            result["form_props"].append({"key": k, "old": None, "new": v})
        elif not test_same_prop(v, pb[k]):
            result["form_props"].append({"key": k, "old": pb[k], "new": v})
    for k, v in pb.items():
        if k not in pm:
            result["form_props"].append({"key": k, "old": v, "new": None})

    result["total"] = sum(len(result[k]) for k in (
        "elements", "removed", "attributes", "columns", "commands", "parameters",
        "events", "form_props", "blocks", "appearance"))
    return result


def get_prop_change_text(p):
    key = p["key"]
    if p["old"] is None:
        return f"+{key}={get_prop_display(p['new'])}"
    if p["new"] is None:
        return f"-{key}"
    return f"{key}: {get_prop_display(p['old'])}→{get_prop_display(p['new'])}"


def get_element_binding(node):
    dp = node.find("d:DataPath", NS)
    if dp is not None and inner_text(dp).strip():
        return f" -> {inner_text(dp).strip()}"
    cn = node.find("d:CommandName", NS)
    if cn is not None and inner_text(cn).strip() and inner_text(cn).strip() != "0":
        return f" -> {inner_text(cn).strip()}"
    return ""


def get_events_inline(node):
    events = get_event_list(node)
    if not events:
        return ""
    parts = []
    for e in events:
        parts.append(f"{e['name']}[{e['call_type']}]" if e["call_type"] else e["name"])
    return " {" + ", ".join(parts) + "}"


def get_move_text(ch):
    rec = ch["rec"]
    after = rec["siblings"][rec["pos"] - 1] if rec["pos"] > 0 else ""
    pos = f"after: {after}" if after else "first"
    if (rec["parent"] or "").lower() != (ch["old_parent"] or "").lower():
        to = rec["parent"] if rec["parent"] else "(form)"
        return f"moved to {to} ({pos})"
    return f"moved ({pos})"


def get_element_change_text(ch):
    rec = ch["rec"]
    tag = get_element_tag(rec["node"])
    if ch["kind"] == "added":
        after = (f" (after: {rec['siblings'][rec['pos'] - 1]})"
                 if rec["pos"] > 0 else " (first)")
        return (f"+ {tag} {rec['name']}{get_element_binding(rec['node'])}"
                f"{after}{get_events_inline(rec['node'])}")
    parts = [get_prop_change_text(p) for p in ch["props"]]
    if ch["moved"]:
        parts.append(get_move_text(ch))
    mark = "~" if ch["kind"] == "changed" else ">"
    return f"{mark} {tag} {rec['name']}: {'; '.join(parts)}"


def get_appearance_text(rule):
    fields = [inner_text(f).strip()
              for f in rule.findall("dcsset:selection/dcsset:item/dcsset:field", NS)]
    params = [inner_text(p).strip()
              for p in rule.findall("dcsset:appearance/dcscor:item/dcscor:parameter", NS)]
    f = ", ".join(fields) if fields else "(form)"
    return f"{f}: {', '.join(params)}"


def get_event_text(e):
    ct = f"[{e['call_type']}]" if e["call_type"] else ""
    scope = f"{e['scope']}." if e["scope"] else ""
    return f"{scope}{e['name']}{ct} -> {e['handler']}"


def get_form_diff_headline(diff, label):
    if diff["total"] == 0:
        return f"{label} (borrowed, unchanged)"
    return f"{label} (borrowed): {get_form_diff_parts(diff)}"


def get_form_diff_parts(diff):
    added = sum(1 for e in diff["elements"] if e["kind"] == "added")
    changed = len(diff["elements"]) - added
    parts = []
    if added:
        parts.append(f"+{get_plural(added, 'element')}")
    if changed:
        parts.append(f"~{get_plural(changed, 'element')}")
    if diff["attributes"]:
        parts.append(f"+{get_plural(len(diff['attributes']), 'attribute')}")
    if diff["columns"]:
        parts.append(f"+{get_plural(len(diff['columns']), 'column')}")
    cmd_changed = sum(1 for c in diff["commands"] if c["changed"])
    cmd_added = len(diff["commands"]) - cmd_changed
    if cmd_added:
        parts.append(f"+{get_plural(cmd_added, 'command')}")
    if cmd_changed:
        parts.append(f"~{get_plural(cmd_changed, 'command')}")
    if diff["parameters"]:
        parts.append(f"+{get_plural(len(diff['parameters']), 'parameter')}")
    if diff["events"]:
        parts.append(get_plural(len(diff["events"]), "event"))
    if diff["form_props"]:
        n = len(diff["form_props"])
        parts.append("1 form property" if n == 1 else f"{n} form properties")
    for b in diff["blocks"]:
        parts.append(f"~{b['name']}")
    ca_added = sum(1 for a in diff["appearance"] if a["kind"] == "added")
    ca_removed = len(diff["appearance"]) - ca_added
    if ca_added:
        parts.append(f"+{get_plural(ca_added, 'appearance rule')}")
    if ca_removed:
        parts.append(f"-{get_plural(ca_removed, 'appearance rule')}")
    if diff["removed"]:
        parts.append(f"!{len(diff['removed'])} removed")
    return ", ".join(parts)


def format_form_diff(diff, label, ind):
    lines = [f"{ind}{get_form_diff_headline(diff, label)}"]
    if diff["total"] == 0:
        return lines
    if diff["elements"]:
        lines.append(f"{ind}  Elements:")
        printed = []
        for ch in diff["elements"]:
            anc = ch["rec"]["ancestors"]
            common = 0
            while (common < len(anc) and common < len(printed)
                   and anc[common].lower() == printed[common].lower()):
                common += 1
            for d in range(common, len(anc)):
                an = diff["main_index"][anc[d].lower()]["node"]
                lines.append(f"{ind}    {'  ' * d}{get_element_tag(an)} {anc[d]}")
            lines.append(f"{ind}    {'  ' * len(anc)}{get_element_change_text(ch)}")
            printed = list(anc) + [ch["rec"]["name"]]
    for section, label_text in (("attributes", "Attributes"),
                                ("commands", "Commands"),
                                ("parameters", "Parameters")):
        if not diff[section]:
            continue
        lines.append(f"{ind}  {label_text}:")
        for x in diff[section]:
            mark = "~" if x["changed"] else "+"
            lines.append(f"{ind}    {mark} {x['name']}{x['info']}")
        if section == "attributes":
            for c in diff["columns"]:
                lines.append(f"{ind}    + {c['attr']}.{c['name']}{c['info']}")
    if not diff["attributes"] and diff["columns"]:
        lines.append(f"{ind}  Attributes:")
        for c in diff["columns"]:
            lines.append(f"{ind}    + {c['attr']}.{c['name']}{c['info']}")
    if diff["appearance"]:
        lines.append(f"{ind}  Conditional appearance:")
        for a in diff["appearance"]:
            mark = "+" if a["kind"] == "added" else "-"
            lines.append(f"{ind}    {mark} rule {get_appearance_text(a['node'])}")
    if diff["events"]:
        lines.append(f"{ind}  Events:")
        for e in diff["events"]:
            lines.append(f"{ind}    {get_event_text(e)}")
    if diff["form_props"] or diff["blocks"]:
        lines.append(f"{ind}  Form:")
        for p in diff["form_props"]:
            lines.append(f"{ind}    ~ {get_prop_change_text(p)}")
        for b in diff["blocks"]:
            lines.append(f"{ind}    ~ {b['name']} changed")
    if diff["removed"]:
        lines.append(f"{ind}  ! removed (unexpected): {', '.join(diff['removed'])}")
    return lines


def get_call_type_handlers(diff):
    handlers = set()
    if diff:
        for e in diff["events"]:
            if e["handler"]:
                handlers.add(e["handler"].lower())
        for c in diff["commands"]:
            for a in c["actions"]:
                if a["call_type"] and a["handler"]:
                    handlers.add(a["handler"].lower())
    return handlers


# --- BSL modules ---

def get_interceptors(lines):
    keys = INTERCEPTOR_KEYS
    alternatives = []
    norm = {}
    for k in keys:
        ru = BSL_KEYWORDS["ru"][k]
        en = BSL_KEYWORDS["en"][k]
        alternatives.extend([ru, en])
        norm[ru.lower()] = ru
        norm[en.lower()] = ru
    pattern = re.compile(r'^&(' + "|".join(alternatives) + r')\("([^"]+)"\)',
                         re.IGNORECASE)
    result = []
    for i, line in enumerate(lines):
        m = pattern.match(line.strip())
        if m:
            raw = m.group(1)
            result.append({"type": norm[raw.lower()], "raw": raw,
                           "method": m.group(2), "line": i})
    return result


def find_decl_after(lines, ann_idx):
    decl_re = re.compile(
        r"^\s*(?:" + kw_alt("Async") + r"\s+)?(?:"
        + kw_alt("Proc") + "|" + kw_alt("Func") + r")\s+([\w]+)\s*\(",
        re.IGNORECASE)
    last = min(len(lines) - 1, ann_idx + 5)
    for j in range(ann_idx + 1, last + 1):
        t = lines[j].strip()
        m = decl_re.match(t)
        if m:
            return {"name": m.group(1), "idx": j}
        if t and not t.startswith("&") and not t.startswith("//"):
            break
    return None


def get_proc_decls(lines):
    decl_re = re.compile(
        r"^\s*(?:" + kw_alt("Async") + r"\s+)?(?:"
        + kw_alt("Proc") + "|" + kw_alt("Func") + r")\s+([\w]+)\s*\(",
        re.IGNORECASE)
    result = []
    for i, line in enumerate(lines):
        m = decl_re.match(line)
        if m:
            result.append({"name": m.group(1), "idx": i})
    return result


def get_top_code_line(lines):
    decl_re = re.compile(
        r"^\s*(?:" + kw_alt("Async") + r"\s+)?(?:"
        + kw_alt("Proc") + "|" + kw_alt("Func") + r")\s+[\w]+\s*\(",
        re.IGNORECASE)
    end_re = re.compile(r"^\s*(?:" + kw_alt("EndProc") + "|"
                        + kw_alt("EndFunc") + r")\b", re.IGNORECASE)
    in_proc = False
    for i, line in enumerate(lines):
        t = line.strip()
        if in_proc:
            if end_re.match(t):
                in_proc = False
            continue
        if decl_re.match(t):
            in_proc = True
            continue
        if not t or t.startswith("//") or t.startswith("&") or t.startswith("#"):
            continue
        return i
    return -1


def get_module_changes(lines, skip_handlers):
    ics = []
    ic_procs = set()
    top = get_top_code_line(lines)
    for ic in get_interceptors(lines):
        decl = find_decl_after(lines, ic["line"])
        if decl:
            ic_procs.add(decl["name"].lower())
        ics.append({"ic": ic, "decl": decl})
    own = [d for d in get_proc_decls(lines)
           if d["name"].lower() not in ic_procs
           and d["name"].lower() not in skip_handlers]
    return {"interceptors": ics, "own": own, "top_code": top}


# --- Own children and extended properties ---

def get_own_child_list(ctx):
    """Own sub-objects of a borrowed object, named: kind, name, type of an
    attribute. Own attributes of a borrowed tabular section come as
    Section.Attribute with in=the section; those of an own section with in='*'
    (a part of it, not counted apart)."""
    result = []
    md = ctx["md"]
    if not md or md["children"] is None:
        return result

    def fmt(node, name, inn):
        w = get_kind_word(local_name(node))
        t = node.find("md:Properties/md:Type", NS)
        ft = format_type(t) if t is not None else ""
        tail = f": {ft}" if ft else ""
        return {"kind": w, "text": f"{w} {name}{tail}", "in": inn}

    for c in md["children"]:
        if not isinstance(c.tag, str):
            continue
        if not test_has_element_child(c):
            # <Form>Имя</Form>, <Template>Имя</Template>: ownership is in the
            # sub-object descriptor.
            nm = (c.text or "").strip()
            desc = read_md_object(os.path.join(
                ctx["obj_dir"], f"{local_name(c)}s", f"{nm}.xml"))
            if desc is not None and test_adopted_node(desc["props"]):
                continue
            w = get_kind_word(local_name(c))
            result.append({"kind": w, "text": f"{w} {nm}", "in": ""})
            continue
        nm = get_md_child_name(c)
        own = not test_adopted_node(c)
        if own:
            result.append(fmt(c, nm, ""))
        sub = c.find("md:ChildObjects", NS)
        if sub is None:
            continue
        for sc in sub:
            if not isinstance(sc.tag, str):
                continue
            if not own and test_adopted_node(sc):
                continue
            inn = "*" if own else nm
            result.append(fmt(sc, f"{nm}.{get_md_child_name(sc)}", inn))
    return result


def get_subsystem_content(md):
    """Content of a borrowed subsystem: the objects the extension adds to it."""
    result = []
    if not md or md["props"] is None:
        return result
    for content in md["props"].findall("md:Content", NS):
        for i in content:
            if not isinstance(i.tag, str) or local_name(i) != "Item":
                continue
            text = inner_text(i).strip()
            if text:
                result.append(text)
    return result


def get_extended_properties(obj_el):
    """Properties the platform marks in <xr:PropertyState> on an adopted
    object: each is a property the extension changes or adds to."""
    names = []
    if obj_el is None:
        return names
    info = obj_el.find("md:InternalInfo", NS)
    if info is None:
        return names
    for ps in info.findall("xr:PropertyState", NS):
        prop = ps.find("xr:Property", NS)
        state = ps.find("xr:State", NS)
        if prop is not None and prop.text:
            names.append((prop.text, (state.text or "") if state is not None else ""))
    return names


def rights_objects(rights_path):
    if not os.path.isfile(rights_path):
        return []
    try:
        root = etree.parse(rights_path).getroot()
    except Exception:
        return []
    ns = {"r": "http://v8.1c.ru/8.2/roles"}
    return [n.text for n in root.findall("r:object/r:name", ns) if n.text]


def own_predefined_items(predefined_path):
    """Predefined items without <ExtensionState> — the adopted ones carry it."""
    if not os.path.isfile(predefined_path):
        return []
    try:
        root = etree.parse(predefined_path).getroot()
    except Exception:
        return []
    own = []
    for item in root.iter():
        if not isinstance(item.tag, str) or local_name(item) != "Item":
            continue
        tags = {local_name(c): c for c in item if isinstance(c.tag, str)}
        if "ExtensionState" not in tags:
            own.append(tags["Name"].text if "Name" in tags else "?")
    return own


def count_command_interface(ci_path):
    if not os.path.isfile(ci_path):
        return 0
    try:
        root = etree.parse(ci_path).getroot()
    except Exception:
        return 0
    return sum(1 for el in root.iter()
               if isinstance(el.tag, str) and local_name(el) == "Command")


def describe_extensions(obj_el, obj_dir):
    """Human-readable lines for what an adopted object adds outside
    ChildObjects, plus the Ext/ files those lines account for."""
    lines = []
    accounted = set()
    ext_dir = os.path.join(obj_dir, "Ext")
    props = obj_el.find("md:Properties", NS) if obj_el is not None else None
    ext_props = get_extended_properties(obj_el)

    for prop, state in ext_props:
        detail = ""
        stem = os.path.join(ext_dir, prop)
        for path in (stem + ".xml", stem + ".bin", stem + ".bsl"):
            if os.path.isfile(path):
                accounted.add(os.path.normpath(path))
        if os.path.isdir(stem):
            for dirpath, _dirs, filenames in os.walk(stem):
                for fn in filenames:
                    accounted.add(os.path.normpath(os.path.join(dirpath, fn)))

        if prop == "Type" and props is not None:
            types = [t.text for t in props.findall(
                "md:Type/xr:ExtendValue/v8:Type", NS) if t.text]
            if types:
                detail = f" +{len(types)} type(s): {', '.join(types)}"
        elif prop == "Rights":
            names = rights_objects(os.path.join(ext_dir, "Rights.xml"))
            detail = f" {len(names)} object(s) granted"
        elif prop == "Predefined":
            own = own_predefined_items(os.path.join(ext_dir, "Predefined.xml"))
            if own:
                detail = f" own item(s): {', '.join(own)}"
            else:
                detail = " no own items (adopted items only)"
        elif prop == "CommandInterface":
            n = count_command_interface(os.path.join(ext_dir, "CommandInterface.xml"))
            if n:
                detail = f" {n} command setting(s)"
        elif prop == "Content":
            detail = (" see 1c-exchangeplan-content"
                      if os.path.isfile(os.path.join(ext_dir, "Content.xml")) else "")
        elif prop.endswith("Module"):
            continue  # its interceptors are already listed per file
        lines.append(f"Extended: {prop} [{state}]{detail}")

    # Content of an adopted subsystem lists only what the extension adds, and
    # the platform does not mark it in PropertyState.
    if obj_el is not None and local_name(obj_el) == "Subsystem":
        items = get_subsystem_content({"props": props})
        if items:
            lines.append(f"Content: +{len(items)} item(s): {', '.join(items)}")

    return lines, accounted


# --- Details layout ---

def get_section_layout(order):
    """Order of detail sections: plain files first, then each form with its
    Form.xml before its Module.bsl."""
    plain = []
    forms = []
    secs_of = {}
    for s in order:
        m = re.match(r"^(.*)/Ext/Form(?:\.xml|/Module\.bsl)$", s)
        if not m:
            plain.append(s)
            continue
        fd = m.group(1)
        if fd not in secs_of:
            secs_of[fd] = []
            forms.append(fd)
        secs_of[fd].append(s)
    layout = []
    for fd in forms:
        secs = sorted(secs_of[fd], key=lambda x: 0 if x.endswith(".xml") else 1)
        layout.append((fd, secs))
    return plain, layout


def format_overview_details(items):
    lines = []
    order = []
    by_sec = {}
    for it in items:
        s = it.get("section") or ""
        if s not in by_sec:
            by_sec[s] = []
            order.append(s)
        by_sec[s].append(it)
    plain, forms = get_section_layout(order)

    def emit(s):
        its = by_sec[s]
        pad = "      " if s else "    "
        if s:
            tree = [it for it in its if it.get("head")]
            head = f": {tree[0]['head']}" if tree else ":"
            lines.append(f"    {s}{head}")
        for it in its:
            if it.get("head"):
                lines.extend(it.get("lines") or [])
                continue
            loc = f"  {it['loc']}" if it.get("loc") else ""
            lines.append(f"{pad}{it.get('text', '')}{loc}")

    for s in plain:
        emit(s)
    for _fd, secs in forms:
        for s in secs:
            emit(s)
    return lines


# --- Overview of one object ---

def get_root_modules_record(ext_dir, accounted):
    """Local: interceptors, own methods and top-level code of the extension's
    rooted Ext/*.bsl modules — configuration root modules that belong to no
    object of ChildObjects."""
    root_ext = os.path.join(ext_dir, "Ext")
    if not os.path.isdir(root_ext):
        return None
    files = []
    for dirpath, dirs, filenames in os.walk(root_ext):
        dirs.sort()
        for fn in sorted(filenames):
            if fn.lower().endswith(".bsl"):
                files.append(os.path.join(dirpath, fn))
    if not files:
        return None
    items = []
    ic_count = own_count = top_count = nodcl_count = 0
    for bsl in files:
        accounted.add(os.path.normpath(bsl))
        lines = read_bsl_lines(bsl)
        if lines is None:
            continue
        rel = get_rel_path(ext_dir, bsl)
        mc = get_module_changes(lines, set())
        if mc["top_code"] >= 0:
            top_count += 1
            items.append({"section": rel, "text": "module code outside methods",
                          "loc": f":{mc['top_code'] + 1}"})
        for x in mc["interceptors"]:
            ic_count += 1
            items.append({"section": rel,
                          "text": f'&{x["ic"]["raw"]}("{x["ic"]["method"]}")',
                          "loc": f":{x['ic']['line'] + 1}"})
        for o in mc["own"]:
            own_count += 1
            items.append({"section": rel, "text": f"method {o['name']}",
                          "loc": f":{o['idx'] + 1}"})
        if not (mc["top_code"] >= 0 or mc["interceptors"] or mc["own"]):
            # Local: an existing module that declares nothing is content the
            # analysis has to see (empty or commented out in full).
            nodcl_count += 1
            items.append({"section": rel, "text": "(no interceptors)", "loc": ""})
    parts = []
    if ic_count:
        parts.append(get_plural(ic_count, "interceptor"))
    if own_count:
        parts.append(get_plural(own_count, "own method"))
    if top_count:
        parts.append("module code")
    if nodcl_count:
        parts.append("1 module without declarations" if nodcl_count == 1
                     else f"{nodcl_count} modules without declarations")
    tail = (f" — {', '.join(parts)}" if parts else " — no declarations")
    return {
        "id": "Configuration", "type": "Configuration", "kind": "configuration",
        "summary": f"[CONFIGURATION] root modules{tail}",
        "details": format_overview_details(items), "unchanged": False,
        "asked": True,
    }


def get_overview_object(ext_dir, obj_type, obj_name, accounted):
    obj_id = f"{obj_type}.{obj_name}"
    ctx = get_obj_context(ext_dir, obj_type, obj_name)
    if not ctx["known"]:
        return {"id": obj_id, "type": obj_type, "kind": "?",
                "summary": f"[?]          {obj_id} — unknown type",
                "details": [], "unchanged": False, "asked": False}
    if not ctx["exists"]:
        return {"id": obj_id, "type": obj_type, "kind": "?",
                "summary": f"[?]          {obj_id} — file not found",
                "details": [], "unchanged": False, "asked": False}
    if not ctx["readable"]:
        return {"id": obj_id, "type": obj_type, "kind": "?",
                "summary": f"[?]          {obj_id} — file cannot be read",
                "details": [], "unchanged": False, "asked": False}
    md = ctx["md"]
    obj_el = md["el"]
    obj_dir = ctx["obj_dir"]
    accounted.add(os.path.normpath(ctx["file"]))

    if not ctx["borrowed"]:
        parts = []
        if md["children"] is not None:
            counts = {}
            for c in md["children"]:
                if not isinstance(c.tag, str):
                    continue
                w = get_kind_word(local_name(c))
                counts[w] = counts.get(w, 0) + 1
            for w, n in counts.items():
                parts.append(get_plural(n, w))
        tail = f" — {', '.join(parts)}" if parts else ""
        # A wholly own object accounts for everything under its folder.
        if os.path.isdir(obj_dir):
            accounted |= files_under(obj_dir)
        return {"id": obj_id, "type": obj_type, "kind": "own",
                "summary": f"[OWN]        {obj_id}{tail}",
                "details": [], "unchanged": False, "asked": False}

    items = []
    forms = get_obj_forms(ctx)
    diffs = {}
    changed_forms = 0
    bad_forms = 0
    for f in forms:
        if f["own"]:
            continue
        d = get_form_diff(f["xml"])
        if not d or not d["is_borrowed"]:
            if not os.path.isfile(f["xml"]):
                why = "Form.xml not found"
            elif not d:
                why = "Form.xml cannot be read"
            else:
                why = "no BaseForm — cannot compare"
            bad_forms += 1
            items.append({"section": get_rel_path(ext_dir, f["xml"]),
                          "text": why, "loc": ""})
            continue
        diffs[os.path.abspath(f["module"])] = d
        if d["total"] == 0:
            continue
        changed_forms += 1
        tree = format_form_diff(d, f["label"], "    ")
        items.append({"section": get_rel_path(ext_dir, f["xml"]),
                      "head": get_form_diff_parts(d),
                      "lines": tree[1:]})

    ic_count = 0
    own_methods = 0
    top_code = 0
    nodcl = 0
    for bsl in get_obj_modules(ctx, forms):
        lines = read_bsl_lines(bsl)
        if lines is None:
            continue
        accounted.add(os.path.normpath(bsl))
        rel = get_rel_path(ext_dir, bsl)
        key = os.path.abspath(bsl)
        skip = get_call_type_handlers(diffs.get(key))
        mc = get_module_changes(lines, skip)
        if mc["top_code"] >= 0:
            top_code += 1
            items.append({"section": rel, "text": "module code outside methods",
                          "loc": f":{mc['top_code'] + 1}"})
        for x in mc["interceptors"]:
            ic_count += 1
            items.append({"section": rel,
                          "text": f'&{x["ic"]["raw"]}("{x["ic"]["method"]}")',
                          "loc": f":{x['ic']['line'] + 1}"})
        for o in mc["own"]:
            own_methods += 1
            items.append({"section": rel, "text": f"method {o['name']}",
                          "loc": f":{o['idx'] + 1}"})
        if not (mc["top_code"] >= 0 or mc["interceptors"] or mc["own"]):
            # Local: a module file that declares nothing (empty, or commented
            # out in full) is content the closure has to explain.
            nodcl += 1
            items.append({"section": rel, "text": "(no interceptors)", "loc": ""})

    obj_rel = get_rel_path(ext_dir, ctx["file"])
    kinds = {}
    for k in get_own_child_list(ctx):
        items.append({"section": obj_rel, "text": k["text"], "loc": ""})
        if k["in"] == "*":
            continue
        kk = f"{k['kind']}|{k['in']}"
        kinds[kk] = kinds.get(kk, 0) + 1

    # Local: own children whose file is not the object descriptor, and the
    # nested adopted subsystems the upstream report folds into the parent.
    replaced_templates = 0
    nested_subsystems = 0
    for ch in iter_children(ctx):
        kind = ch["kind"]
        rel_desc = (get_rel_path(ext_dir, ch["descriptor"])
                    if ch["descriptor"] else "")
        if kind == "Form" and ch["descriptor"]:
            accounted.add(os.path.normpath(ch["descriptor"]))
            accounted |= files_under(ch["descriptor"][:-4])
        elif kind == "Template" and ch["descriptor"]:
            accounted.add(os.path.normpath(ch["descriptor"]))
            adopted = ch["own"] is False
            replaced = (ch["md"] is not None and any(
                p == "Template" for p, _s in get_extended_properties(ch["md"]["el"])))
            if ch["own"] or replaced:
                accounted |= files_under(ch["descriptor"][:-4])
                if adopted and replaced:
                    replaced_templates += 1
                    items.append({"section": rel_desc,
                                  "text": f"Template.{ch['name']} (borrowed, content replaced)",
                                  "loc": ""})
        elif kind == "Command":
            accounted |= files_under(
                os.path.join(obj_dir, "Commands", ch["name"]))
        elif kind == "Subsystem" and ch["descriptor"]:
            nested_subsystems += collect_nested_subsystem(
                ch, ext_dir, accounted, items)

    ext_lines, ext_files = describe_extensions(obj_el, obj_dir)
    accounted |= ext_files
    for line in ext_lines:
        items.append({"section": obj_rel, "text": line, "loc": ""})

    parts = []
    if ic_count:
        parts.append(get_plural(ic_count, "interceptor"))
    if own_methods:
        parts.append(get_plural(own_methods, "own method"))
    if top_code:
        parts.append("module code")
    for kk, n in kinds.items():
        w, inn = kk.split("|", 1)
        where = f" in {inn}" if inn else ""
        parts.append(f"own {get_plural(n, w)}{where}")
    if ext_lines:
        n = len(ext_lines)
        parts.append(f"{n} extended propert{'y' if n == 1 else 'ies'}")
    if nodcl:
        parts.append("1 module without declarations" if nodcl == 1
                     else f"{nodcl} modules without declarations")
    if replaced_templates:
        parts.append("1 borrowed template replaced" if replaced_templates == 1
                     else f"{replaced_templates} borrowed templates replaced")
    if nested_subsystems:
        parts.append("1 nested subsystem" if nested_subsystems == 1
                     else f"{nested_subsystems} nested subsystems")
    if changed_forms:
        parts.append(f"{get_plural(changed_forms, 'form')} changed")
    if bad_forms:
        parts.append(f"{get_plural(bad_forms, 'form')} not compared")

    unchanged = not items
    tail = " — no changes" if unchanged else f" — {', '.join(parts)}"
    return {"id": obj_id, "type": obj_type, "kind": "borrowed",
            "summary": f"[BORROWED]   {obj_id}{tail}",
            "details": format_overview_details(items),
            "unchanged": unchanged, "asked": False}


def collect_nested_subsystem(ch, ext_dir, accounted, items):
    """Local: an adopted nested subsystem's descriptor, extended properties and
    Content, plus its own nested subsystems. Returns 1 when one was read."""
    desc = ch["descriptor"]
    accounted.add(os.path.normpath(desc))
    md = ch["md"]
    if md is None:
        return 0
    if not test_adopted_node(md["props"]):
        # Own nested subsystem: the own-child row covers it; its whole folder
        # is own content.
        accounted |= files_under(desc[:-4])
        return 0
    rel = get_rel_path(ext_dir, desc)
    items.append({"section": rel,
                  "text": f"Subsystem.{ch['name']} (borrowed)", "loc": ""})
    sub_ctx = {"obj_dir": desc[:-4], "md": md, "type": "Subsystem",
               "name": ch["name"]}
    lines, files = describe_extensions(md["el"], sub_ctx["obj_dir"])
    accounted |= files
    for line in lines:
        items.append({"section": rel, "text": line, "loc": ""})
    count = 1
    for sub in iter_children(sub_ctx):
        if sub["kind"] == "Subsystem" and sub["descriptor"]:
            count += collect_nested_subsystem(sub, ext_dir, accounted, items)
    return count


# --- Main ---

def name_matches(obj_id, filters):
    if not filters:
        return True
    for f in filters:
        if obj_id.lower() == f.lower():
            return True
        if "." not in f and "." in obj_id and obj_id.split(".", 1)[1].lower() == f.lower():
            return True
    return False


def split_list(raw):
    if not raw:
        return []
    return [x.strip() for x in raw.split(",") if x.strip()]


def collect_extension_dirs(raw_extension_path):
    ext_dirs = []
    for raw in split_list(raw_extension_path):
        p = resolve_input_path(raw)
        if os.path.isfile(os.path.join(p, "Configuration.xml")):
            cp = read_configuration_props(p)
            if cp is None:
                print(f"Cannot read Configuration.xml: {p}", file=sys.stderr)
                return None
            if not cp["is_extension"]:
                print(f"Not an extension (no ConfigurationExtensionPurpose): {p}",
                      file=sys.stderr)
                return None
            ext_dirs.append(p)
            continue
        if not os.path.isdir(p):
            print(f"Extension not found: {p}", file=sys.stderr)
            return None
        found = []
        subs = [name for name in os.listdir(p) if os.path.isdir(os.path.join(p, name))]
        subs.sort()
        for sub in subs:
            full = os.path.join(p, sub)
            cp = read_configuration_props(full)
            if cp is not None and cp["is_extension"]:
                found.append(full)
        if not found:
            print(f"Extension Configuration.xml not found: "
                  f"{os.path.join(p, 'Configuration.xml')} "
                  f"(and no extension subfolders)", file=sys.stderr)
            return None
        ext_dirs.extend(found)
    if not ext_dirs:
        print("No extension given in -ExtensionPath", file=sys.stderr)
        return None
    return ext_dirs


def build_report(ext_dirs, name_filter, expand_list):
    accounted = set()
    exts = []
    matched_ids = set()
    stats = {"total": 0, "matched": 0}
    for ext_dir in ext_dirs:
        cp = read_configuration_props(ext_dir)
        accounted.add(os.path.normpath(os.path.join(ext_dir, "Configuration.xml")))
        ext = {"dir": ext_dir, "name": cp["name"], "prefix": cp["prefix"],
               "purpose": cp["purpose"], "objects": [],
               "borrowed": 0, "own": 0, "matched": 0}
        records = []
        root_record = get_root_modules_record(ext_dir, accounted)
        if root_record is not None:
            records.append(root_record)
        if cp["children"] is not None:
            for child in cp["children"]:
                if not isinstance(child.tag, str):
                    continue
                obj_type = local_name(child)
                obj_name = (child.text or "").strip()
                records.append(get_overview_object(
                    ext_dir, obj_type, obj_name, accounted))
        for rec in records:
            if rec["kind"] == "configuration":
                ext["objects"].append(rec)
                continue
            stats["total"] += 1
            if not name_matches(rec["id"], name_filter):
                continue
            stats["matched"] += 1
            matched_ids.add(rec["id"].lower())
            ext["matched"] += 1
            if rec["kind"] == "?":
                # A missing or unknown object still belongs to the report.
                ext["objects"].append(rec)
                continue
            if rec["kind"] == "borrowed":
                ext["borrowed"] += 1
            elif rec["kind"] == "own":
                ext["own"] += 1
            rec["asked"] = bool(name_filter) or any(
                e.lower() == rec["id"].lower() for e in expand_list)
            ext["objects"].append(rec)
        if name_filter and ext["matched"] == 0:
            continue
        exts.append(ext)
    return exts, matched_ids, accounted, stats


def render(exts, ext_dirs, matched_ids, accounted, name_filter, expand_list,
           limit, offset, stats):
    full_count = 0
    for ext in exts:
        full_count += 3
        for o in ext["objects"]:
            if o["unchanged"] and not o["asked"]:
                continue
            full_count += 1 + len(o["details"])
    show_details = bool(name_filter) or full_count <= DETAIL_BUDGET

    body = []
    for ext in exts:
        body.append(f"=== cfe-diff overview: {ext['name']} ({ext['purpose']}) ===")
        if ext["prefix"]:
            body.append(f"NamePrefix: {ext['prefix']}")
        body.append("")
        shown = 0
        for o in ext["objects"]:
            if o["unchanged"] and not o["asked"]:
                continue
            body.append(o["summary"])
            shown += 1
            if show_details:
                body.extend(o["details"])
        if shown == 0:
            if ext["objects"]:
                body.append("No changes in borrowed objects.")
            else:
                body.append("No objects (besides Language) in extension.")
        body.append("")

    footer = []
    unch_folded = False
    for ext in exts:
        unch = [o for o in ext["objects"] if o["unchanged"]]
        bp = ""
        if unch:
            bp = (f" ({ext['borrowed'] - len(unch)} changed, "
                  f"{len(unch)} without changes)")
        footer.append(f"=== Summary {ext['name']}: {ext['borrowed']} borrowed"
                      f"{bp}, {ext['own']} own objects ===")
        if unch:
            by_type = {}
            for o in unch:
                if o["asked"]:
                    continue
                by_type.setdefault(o["type"], []).append(
                    o["id"][len(o["type"]) + 1:])
            if not by_type:
                pass
            elif any(e == "*" for e in expand_list):
                footer.append("Borrowed without changes:")
                for t, names in by_type.items():
                    footer.append(f"    {t}: {', '.join(names)}")
            else:
                footer.append("Borrowed without changes: " + ", ".join(
                    f"{t} {len(names)}" for t, names in by_type.items()))
                unch_folded = True

    if name_filter:
        # Local: a saved -Name run is narrower than the extension and must not
        # pass for a complete inventory; the count makes that visible.
        footer.append(f"[INFO] -Name: report narrowed to {stats['matched']}/"
                      f"{stats['total']} object(s).")
    for f in name_filter:
        hit = False
        fl = f.lower()
        for k in matched_ids:
            if k == fl:
                hit = True
                break
            if "." not in f and "." in k and k.split(".", 1)[1] == fl:
                hit = True
                break
        if not hit:
            footer.append(f"[INFO] -Name: no object matches '{f}'")
    if not show_details:
        footer.append(f"Details omitted ({full_count} lines in full). "
                      f"Use -Name <Type.Name>[,<Type.Name>] for item details.")
    if unch_folded:
        footer.append("Hint: use -Expand * to list borrowed objects without changes")

    # Local: the unsupported-coverage sweep always closes the report.
    for ext_dir in ext_dirs:
        unclassified = sorted(
            p for p in files_under(ext_dir)
            if os.path.normpath(p) not in accounted)
        if len(ext_dirs) == 1:
            header = f"=== Unclassified files: {len(unclassified)} ==="
        else:
            name = (read_configuration_props(ext_dir) or {}).get("name", ext_dir)
            header = f"=== Unclassified files: {len(unclassified)} in {name} ==="
        footer.append(header)
        for p in unclassified:
            footer.append(f"  [UNCLASSIFIED] {get_rel_path(ext_dir, p)}")

    total = len(body)
    out = []
    if offset > 0 and offset >= total:
        out.append(f"[INFO] Offset {offset} exceeds total lines ({total}).")
    else:
        if offset > 0:
            # A page that does not start the report is marked, so it can never
            # pass for the beginning of a complete report.
            out.append(f"[INFO] Offset {offset}: body starts at line "
                       f"{offset + 1} of {total}.")
        end = min(total, offset + limit)
        if end > offset:
            out.extend(body[offset:end])
        if end < total:
            out.append(f"[TRUNCATED] Shown {end - offset} of {total} lines. "
                       f"Use -Offset {end} to continue.")
            out.append("")
    out.extend(footer)
    return out


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        description="Analyze a 1C configuration extension (CFE): borrowed objects, "
                    "interceptors, own members, form changes",
        allow_abbrev=False)
    parser.add_argument("-ExtensionPath", required=True,
                        help="Extension dump root, a comma-separated list, or a folder "
                             "whose subfolders are extensions")
    parser.add_argument("-ConfigPath", default=None,
                        help="Kept for an old transfer-check call: it is answered with a "
                             "pointer to cfe-transfer")
    parser.add_argument("-Mode", default="overview",
                        help="overview (the former Mode A). Transfer modes point at "
                             "cfe-transfer")
    parser.add_argument("-Name", default=None,
                        help="Details only for these objects: Type.Name, comma-separated")
    parser.add_argument("-Expand", default=None,
                        help="Borrowed objects without changes: Type.Name to expand one, "
                             "* to list all in the summary")
    parser.add_argument("-Limit", type=int, default=150,
                        help="Pagination of the report body (default 150)")
    parser.add_argument("-Offset", type=int, default=0,
                        help="Pagination of the report body (default 0)")
    parser.add_argument("-OutFile", default=None, help="Write the report to a file")
    args = parser.parse_args()

    mode_key = args.Mode.strip().lower()
    if mode_key in ("check-transfer", "transfer", "b"):
        print("Transfer check moved: use /cfe-transfer -ExtensionPath <path> "
              "-ConfigPath <path>", file=sys.stderr)
        return 1
    if mode_key not in ("overview", "a"):
        print(f"Invalid -Mode '{args.Mode}'. Expected: overview", file=sys.stderr)
        return 1

    name_filter = split_list(args.Name)
    expand_list = split_list(args.Expand)
    ext_dirs = collect_extension_dirs(args.ExtensionPath)
    if ext_dirs is None:
        return 1

    exts, matched_ids, accounted, stats = build_report(
        ext_dirs, name_filter, expand_list)
    out = render(exts, ext_dirs, matched_ids, accounted, name_filter, expand_list,
                 args.Limit, args.Offset, stats)

    if args.OutFile:
        out_file = args.OutFile
        if not os.path.isabs(out_file):
            out_file = os.path.join(os.getcwd(), out_file)
        with open(out_file, "w", encoding="utf-8-sig", newline="\n") as fh:
            fh.write("\n".join(out) + "\n")
        print(f"Output written to {out_file}")
    else:
        for line in out:
            print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
