#!/usr/bin/env python3
# cfe-borrow — Borrow objects from configuration into extension (CFE)
# Python port of cfe-borrow.ps1 v1.69: the canonical seven business switches
# (-ExtensionPath, -ConfigPath, -Object, -BorrowMainAttribute, -Module, -Check,
# -Actualize; the render-only and rebuild modes are internal API switches of
# borrow_internal), object positioning in ChildObjects (NEW_OBJECT_POSITION from
# .dev.env), the canonical type order and child-type map, the module map of the
# canonical kinds, the -BorrowMainAttribute link context with form data-path reuse,
# controlled-method resynchronisation on -Actualize, and object/subobject renames
# with reference propagation.
# v1.64-v1.69 delta: code properties inherited by a plain borrow (Catalog:
# CodeLength/CodeType/CodeAllowedLength; ChartOfCharacteristicTypes: no CodeType), the
# borrowed subsystem shell keeping an empty <Content/>, source-order positions for the
# extra main-attribute properties, and the PropertyState block following the file's EOL.
# Nested subsystems (v1.66/v1.69): `Subsystem.A.Subsystem.B` borrows the chain, each level
# registered in its parent and the top one in Configuration.xml (`A.B` shorthand accepted,
# an existing level never rewritten). -Check/-Actualize resolve a renamed nested subsystem
# by its link among the source siblings, refuse a duplicate link and a move between
# parents, rename files/parent registration/references (a name swap goes through a
# temporary name, whose tail is finished even when it is outside the requested scope),
# repair an old shell (`<Content/>`, and `CommandInterface` from 2.19 — for a top-level
# subsystem as well as a nested one), and enumerate nested subsystems parent-first in the
# report. Several -Object items form a union: an element no item names is never touched,
# and a tabular-section column scope refreshes exactly that column. An -Object list is processed in depth
# order and every item is converted after renames made earlier in the same run, so a
# chain whose ancestor was just renamed still resolves (Convert-NestedItemName). Local:
# the whole chain (source XML + uuid + existing link) is validated before the first write,
# which keeps the batch promise for a malformed deep level; nothing else deviates here.
# Coverage: tools/tests/cfe-borrow-upstream-regression.py pins these branches on
# synthetic fixtures; a PowerShell-host run, a live platform run and a
# branch-by-branch audit against the canonical script are not claimed.
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Local: keeps the target file's line endings and adds no "&#13;" when it rewrites
#        an existing XML file (tools/_shared/xml_eol.py).
# BaseForm indents only between tags; a multi-line text keeps its bytes (as
# cfe-borrow.ps1 does).

import argparse
import html
import json
import os
import re
import shutil
import sys
import stat
import tempfile
import uuid
from lxml import etree

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "_shared"))
import xml_eol  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _cfe_borrow_resync as resync  # noqa: E402

MD_NS = "http://v8.1c.ru/8.3/MDClasses"
XR_NS = "http://v8.1c.ru/8.3/xcf/readable"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
V8_NS = "http://v8.1c.ru/8.1/data/core"

# Form data-binding tags (value = attribute path). A binding survives only if its root
# attribute is borrowed into the form's <Attributes>; otherwise it must be stripped or the
# platform rejects the form with "Неверный путь к данным" on load.
FORM_BINDING_DATA_TAGS = ["DataPath", "TitleDataPath", "FooterDataPath", "HeaderDataPath",
                          "MultipleValueDataPath", "MultipleValuePresentDataPath",
                          "RowPictureDataPath"]
# Picture-path binding tags (value = picture index path, never a data attribute) — always
# stripped in the skeleton. The lists match cfe-borrow.ps1 v1.63 one to one.
FORM_BINDING_PICTURE_TAGS = ["MultipleValuePictureDataPath"]



def add_base_form_indent(xml):
    """Shift a serialized block one tab deeper for BaseForm. Only a line break
    between two tags is indentation; one inside a multi-line value (v8:content)
    is part of the text, and a tab added there made the BaseForm copy differ from
    the configuration's form. Line breaks are written as CRLF, as before."""
    xml = re.sub(r"\r?\n", "\r\n", xml)
    return re.sub(r"(?<=>)[ \t]*(?:\r\n[ \t]*)+(?=<)",
                  lambda m: m.group(0).replace("\r\n", "\r\n\t"), xml)

def strip_form_bindings(xml, keep_objekt, main_attr_name="Объект"):
    """Strip data-binding tags whose root attribute isn't borrowed.
    keep_objekt=True (BorrowMainAttribute): keep the main attribute's own paths
    (its root comes from the source form: «Объект», «Список», «Запись»).
    keep_objekt=False (default skeleton): strip all bindings. Picture-path tags are
    always stripped."""
    for tag in FORM_BINDING_DATA_TAGS:
        if keep_objekt:
            root = re.escape(main_attr_name or "Объект")
            xml = re.sub(rf'\s*<{tag}>(?!{root}(\.|<))[^<]*</{tag}>', '', xml)
        else:
            xml = re.sub(rf'\s*<{tag}>[^<]*</{tag}>', '', xml)
    for tag in FORM_BINDING_PICTURE_TAGS:
        xml = re.sub(rf'\s*<{tag}>[^<]*</{tag}>', '', xml)
    return xml


def decode_numeric_entities(s):
    """lxml emits numeric character refs (&#xNNNN;) for non-ASCII in some self-closed
    elements where the PowerShell port writes literal characters. Normalize numeric refs
    back to literal so PS↔PY output matches. Named entities (&amp; &lt; ...) are left intact."""
    s = re.sub(r'&#x([0-9A-Fa-f]+);', lambda m: chr(int(m.group(1), 16)), s)
    s = re.sub(r'&#(\d+);', lambda m: chr(int(m.group(1))), s)
    return s


def localname(el):
    return etree.QName(el.tag).localname


LOG_STREAM = None


def set_log_stream(stream):
    global LOG_STREAM
    LOG_STREAM = stream


def info(msg):
    print(f"[INFO] {msg}", file=LOG_STREAM or sys.stdout)


def warn(msg):
    print(f"[WARN] {msg}")


# --- Type mappings ---
CHILD_TYPE_DIR_MAP = {
    "Catalog": "Catalogs", "Document": "Documents", "Enum": "Enums",
    "CommonModule": "CommonModules", "CommonPicture": "CommonPictures",
    "CommonCommand": "CommonCommands", "CommonTemplate": "CommonTemplates",
    "ExchangePlan": "ExchangePlans", "Report": "Reports", "DataProcessor": "DataProcessors",
    "InformationRegister": "InformationRegisters", "AccumulationRegister": "AccumulationRegisters",
    "ChartOfCharacteristicTypes": "ChartsOfCharacteristicTypes",
    "ChartOfAccounts": "ChartsOfAccounts", "AccountingRegister": "AccountingRegisters",
    "ChartOfCalculationTypes": "ChartsOfCalculationTypes", "CalculationRegister": "CalculationRegisters",
    "BusinessProcess": "BusinessProcesses", "Task": "Tasks",
    "Subsystem": "Subsystems", "Role": "Roles", "Constant": "Constants",
    "FunctionalOption": "FunctionalOptions", "DefinedType": "DefinedTypes",
    "FunctionalOptionsParameter": "FunctionalOptionsParameters",
    "CommonForm": "CommonForms", "DocumentJournal": "DocumentJournals",
    "SessionParameter": "SessionParameters", "StyleItem": "StyleItems",
    "EventSubscription": "EventSubscriptions", "ScheduledJob": "ScheduledJobs",
    "SettingsStorage": "SettingsStorages", "FilterCriterion": "FilterCriteria",
    "CommandGroup": "CommandGroups", "DocumentNumerator": "DocumentNumerators",
    "Sequence": "Sequences", "ExternalDataSource": "ExternalDataSources",
    "Bot": "Bots", "PaletteColor": "PaletteColors",
    "IntegrationService": "IntegrationServices",
    "XDTOPackage": "XDTOPackages", "WebService": "WebServices",
    "HTTPService": "HTTPServices", "WSReference": "WSReferences",
    "CommonAttribute": "CommonAttributes", "Style": "Styles",
    "Language": "Languages",
}

SYNONYM_MAP = {
    "\u0421\u043f\u0440\u0430\u0432\u043e\u0447\u043d\u0438\u043a": "Catalog",
    "\u0414\u043e\u043a\u0443\u043c\u0435\u043d\u0442": "Document",
    "\u041f\u0435\u0440\u0435\u0447\u0438\u0441\u043b\u0435\u043d\u0438\u0435": "Enum",
    "\u041e\u0431\u0449\u0438\u0439\u041c\u043e\u0434\u0443\u043b\u044c": "CommonModule",
    "\u041e\u0431\u0449\u0430\u044f\u041a\u0430\u0440\u0442\u0438\u043d\u043a\u0430": "CommonPicture",
    "\u041e\u0431\u0449\u0430\u044f\u041a\u043e\u043c\u0430\u043d\u0434\u0430": "CommonCommand",
    "\u041e\u0431\u0449\u0438\u0439\u041c\u0430\u043a\u0435\u0442": "CommonTemplate",
    "\u041f\u043b\u0430\u043d\u041e\u0431\u043c\u0435\u043d\u0430": "ExchangePlan",
    "\u041e\u0442\u0447\u0435\u0442": "Report",
    "\u041e\u0442\u0447\u0451\u0442": "Report",
    "\u041e\u0431\u0440\u0430\u0431\u043e\u0442\u043a\u0430": "DataProcessor",
    "\u0420\u0435\u0433\u0438\u0441\u0442\u0440\u0421\u0432\u0435\u0434\u0435\u043d\u0438\u0439": "InformationRegister",
    "\u0420\u0435\u0433\u0438\u0441\u0442\u0440\u041d\u0430\u043a\u043e\u043f\u043b\u0435\u043d\u0438\u044f": "AccumulationRegister",
    "\u041f\u043b\u0430\u043d\u0412\u0438\u0434\u043e\u0432\u0425\u0430\u0440\u0430\u043a\u0442\u0435\u0440\u0438\u0441\u0442\u0438\u043a": "ChartOfCharacteristicTypes",
    "\u041f\u043b\u0430\u043d\u0421\u0447\u0435\u0442\u043e\u0432": "ChartOfAccounts",
    "\u0420\u0435\u0433\u0438\u0441\u0442\u0440\u0411\u0443\u0445\u0433\u0430\u043b\u0442\u0435\u0440\u0438\u0438": "AccountingRegister",
    "\u041f\u043b\u0430\u043d\u0412\u0438\u0434\u043e\u0432\u0420\u0430\u0441\u0447\u0435\u0442\u0430": "ChartOfCalculationTypes",
    "\u0420\u0435\u0433\u0438\u0441\u0442\u0440\u0420\u0430\u0441\u0447\u0435\u0442\u0430": "CalculationRegister",
    "\u0411\u0438\u0437\u043d\u0435\u0441\u041f\u0440\u043e\u0446\u0435\u0441\u0441": "BusinessProcess",
    "\u0417\u0430\u0434\u0430\u0447\u0430": "Task",
    "\u041f\u043e\u0434\u0441\u0438\u0441\u0442\u0435\u043c\u0430": "Subsystem",
    "\u0420\u043e\u043b\u044c": "Role",
    "\u041a\u043e\u043d\u0441\u0442\u0430\u043d\u0442\u0430": "Constant",
    "\u0424\u0443\u043d\u043a\u0446\u0438\u043e\u043d\u0430\u043b\u044c\u043d\u0430\u044f\u041e\u043f\u0446\u0438\u044f": "FunctionalOption",
    "\u041e\u043f\u0440\u0435\u0434\u0435\u043b\u044f\u0435\u043c\u044b\u0439\u0422\u0438\u043f": "DefinedType",
    "\u041e\u0431\u0449\u0430\u044f\u0424\u043e\u0440\u043c\u0430": "CommonForm",
    "\u0416\u0443\u0440\u043d\u0430\u043b\u0414\u043e\u043a\u0443\u043c\u0435\u043d\u0442\u043e\u0432": "DocumentJournal",
    "\u041f\u0430\u0440\u0430\u043c\u0435\u0442\u0440\u0421\u0435\u0430\u043d\u0441\u0430": "SessionParameter",
    "\u0413\u0440\u0443\u043f\u043f\u0430\u041a\u043e\u043c\u0430\u043d\u0434": "CommandGroup",
    "\u041f\u043e\u0434\u043f\u0438\u0441\u043a\u0430\u041d\u0430\u0421\u043e\u0431\u044b\u0442\u0438\u0435": "EventSubscription",
    "\u0420\u0435\u0433\u043b\u0430\u043c\u0435\u043d\u0442\u043d\u043e\u0435\u0417\u0430\u0434\u0430\u043d\u0438\u0435": "ScheduledJob",
    "\u041e\u0431\u0449\u0438\u0439\u0420\u0435\u043a\u0432\u0438\u0437\u0438\u0442": "CommonAttribute",
    "\u041f\u0430\u043a\u0435\u0442XDTO": "XDTOPackage",
    "HTTP\u0421\u0435\u0440\u0432\u0438\u0441": "HTTPService",
    "\u0421\u0435\u0440\u0432\u0438\u0441\u0418\u043d\u0442\u0435\u0433\u0440\u0430\u0446\u0438\u0438": "IntegrationService",
}

TYPE_ORDER = [
    "Language", "Subsystem", "StyleItem", "Style",
    "CommonPicture", "SessionParameter", "Role", "CommonTemplate",
    "FilterCriterion", "CommonModule", "CommonAttribute", "ExchangePlan",
    "XDTOPackage", "WebService", "HTTPService", "WSReference",
    "EventSubscription", "ScheduledJob", "SettingsStorage", "FunctionalOption",
    "FunctionalOptionsParameter", "DefinedType", "Bot", "PaletteColor",
    "CommonCommand", "CommandGroup",
    "Constant", "CommonForm", "Catalog", "Document",
    "DocumentNumerator", "Sequence", "DocumentJournal", "Enum",
    "Report", "DataProcessor", "InformationRegister", "AccumulationRegister",
    "ChartOfCharacteristicTypes", "ChartOfAccounts", "AccountingRegister",
    "ChartOfCalculationTypes", "CalculationRegister",
    "BusinessProcess", "Task", "ExternalDataSource", "IntegrationService",
]


# Canonical group order of a ChildObjects sequence per object kind (MDClasses XSD,
# checked against a platform dump). A document puts Form before TabularSection.
OBJECT_CHILD_ORDER = {
    "Catalog": ["Attribute", "TabularSection", "Form", "Template", "Command"],
    "Document": ["Attribute", "Form", "TabularSection", "Template", "Command"],
    "ExchangePlan": ["Attribute", "TabularSection", "Form", "Template", "Command"],
    "ChartOfCharacteristicTypes": ["Attribute", "TabularSection", "Form", "Template", "Command"],
    "ChartOfAccounts": ["Attribute", "TabularSection", "AccountingFlag",
                        "ExtDimensionAccountingFlag", "Form", "Template", "Command"],
    "ChartOfCalculationTypes": ["Attribute", "TabularSection", "Form", "Template", "Command"],
    "BusinessProcess": ["Attribute", "TabularSection", "Form", "Template", "Command"],
    "Task": ["Attribute", "TabularSection", "Form", "AddressingAttribute", "Command"],
    "DataProcessor": ["Attribute", "TabularSection", "Form", "Template", "Command"],
    "Report": ["Attribute", "TabularSection", "Form", "Template", "Command"],
    "ExternalDataProcessor": ["Attribute", "TabularSection", "Form", "Template"],
    "ExternalReport": ["Attribute", "TabularSection", "Form", "Template"],
    "Enum": ["EnumValue", "Form", "Template", "Command"],
    "InformationRegister": ["Resource", "Attribute", "Dimension", "Form", "Template", "Command"],
    "AccumulationRegister": ["Resource", "Attribute", "Dimension", "Form", "Template", "Command"],
    "AccountingRegister": ["Dimension", "Resource", "Attribute", "Form", "Template", "Command"],
    "CalculationRegister": ["Resource", "Attribute", "Dimension", "Recalculation",
                            "Form", "Template", "Command"],
    "DocumentJournal": ["Column", "Form", "Template", "Command"],
    "Table": ["Field", "Form", "Command", "Template"],
    "ExternalDataSource": ["Table", "Cube", "Function"],
    "Cube": ["DimensionTable", "Dimension", "Resource", "Form", "Command", "Template"],
    "DimensionTable": ["Field", "Form", "Command", "Template"],
    "FilterCriterion": ["Form", "Command"],
    "SettingsStorage": ["Form", "Template"],
    "TabularSection": ["Attribute"],
}

# Tree order of these kinds is semantic (separator common attributes, subsystems,
# command groups, languages): never sorted automatically.
ORDER_SENSITIVE_TYPES = ("CommonAttribute", "Subsystem", "CommandGroup", "Language")


def find_dev_env(start_dir):
    d = os.path.abspath(start_dir)
    for _ in range(20):
        candidate = os.path.join(d, ".dev.env")
        if os.path.isfile(candidate):
            return candidate
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return None


def read_dev_env_value(key, start_dir):
    """Local: .dev.env is the single source of project settings; NEW_OBJECT_POSITION
    decides the ChildObjects position (same key as cf-edit/meta-compile)."""
    path = find_dev_env(start_dir)
    if not path:
        return ""
    try:
        with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() == key:
                    return v.strip().strip('"').strip("'")
    except OSError:
        return ""
    return ""


def find_v8_project(start_dir):
    d = os.path.abspath(start_dir)
    for _ in range(20):
        candidate = os.path.join(d, ".v8-project.json")
        if os.path.isfile(candidate):
            return candidate
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return None


def get_new_object_position(ext_dir):
    """Where a new record goes inside <ChildObjects>: `end` (after the last object of
    the same kind, as Configurator appends) or `byName`. .dev.env wins; the upstream
    .v8-project.json newObjectPosition is the fallback."""
    try:
        value = read_dev_env_value("NEW_OBJECT_POSITION", os.getcwd())
        if value:
            return "byName" if value.lower() == "byname" else "end"
        project = find_v8_project(os.getcwd()) or find_v8_project(os.path.abspath(ext_dir))
        if not project:
            return "end"
        with open(project, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
        project_dir = os.path.dirname(project)
        cfg_full = os.path.abspath(ext_dir).rstrip("\\/")
        for db in data.get("databases") or []:
            if not (db.get("configSrc") and db.get("newObjectPosition")):
                continue
            src = os.path.abspath(os.path.join(project_dir, db["configSrc"])).rstrip("\\/")
            if cfg_full == src or cfg_full.lower().startswith((src + os.sep).lower()):
                return "byName" if str(db["newObjectPosition"]) == "byName" else "end"
        return "byName" if str(data.get("newObjectPosition")) == "byName" else "end"
    except Exception:
        return "end"


def compare_metadata_names(a, b):
    """Configuration-tree name order: case-insensitive; underscore before digits, digits
    before letters, letters by code (Latin before Cyrillic), ё as е; ties by ordinal."""
    keys = []
    for name in (a, b):
        sb = []
        for ch in name.lower():
            if ch == "\u0451":
                ch = "\u0435"
            if ch.isdigit():
                sb.append("1")
            elif ch.isalpha():
                sb.append("2")
            else:
                sb.append("0")
            sb.append(ch)
        keys.append("".join(sb))
    if keys[0] != keys[1]:
        return -1 if keys[0] < keys[1] else 1
    if a != b:
        return -1 if a < b else 1
    return 0


def test_order_sensitive_type(type_name):
    return type_name in ORDER_SENSITIVE_TYPES


def find_child_anchor(container, tag, obj_type):
    """Element a new <tag> goes before; None means append at the end."""
    children = [c for c in container if isinstance(c.tag, str)]
    last_idx = -1
    for i, child in enumerate(children):
        if localname(child) == tag:
            last_idx = i
    if last_idx >= 0:
        return children[last_idx + 1] if last_idx + 1 < len(children) else None
    order = OBJECT_CHILD_ORDER.get(obj_type)
    if not order or tag not in order:
        return None
    later = order[order.index(tag) + 1:]
    for child in children:
        if localname(child) in later:
            return child
    return None

GENERATED_TYPES = {
    "Catalog": [
        {"prefix": "CatalogObject", "category": "Object"},
        {"prefix": "CatalogRef", "category": "Ref"},
        {"prefix": "CatalogSelection", "category": "Selection"},
        {"prefix": "CatalogList", "category": "List"},
        {"prefix": "CatalogManager", "category": "Manager"},
    ],
    "Document": [
        {"prefix": "DocumentObject", "category": "Object"},
        {"prefix": "DocumentRef", "category": "Ref"},
        {"prefix": "DocumentSelection", "category": "Selection"},
        {"prefix": "DocumentList", "category": "List"},
        {"prefix": "DocumentManager", "category": "Manager"},
    ],
    "Enum": [
        {"prefix": "EnumRef", "category": "Ref"},
        {"prefix": "EnumManager", "category": "Manager"},
        {"prefix": "EnumList", "category": "List"},
    ],
    "Constant": [
        {"prefix": "ConstantManager", "category": "Manager"},
        {"prefix": "ConstantValueManager", "category": "ValueManager"},
        {"prefix": "ConstantValueKey", "category": "ValueKey"},
    ],
    "InformationRegister": [
        {"prefix": "InformationRegisterRecord", "category": "Record"},
        {"prefix": "InformationRegisterManager", "category": "Manager"},
        {"prefix": "InformationRegisterSelection", "category": "Selection"},
        {"prefix": "InformationRegisterList", "category": "List"},
        {"prefix": "InformationRegisterRecordSet", "category": "RecordSet"},
        {"prefix": "InformationRegisterRecordKey", "category": "RecordKey"},
        {"prefix": "InformationRegisterRecordManager", "category": "RecordManager"},
    ],
    "AccumulationRegister": [
        {"prefix": "AccumulationRegisterRecord", "category": "Record"},
        {"prefix": "AccumulationRegisterManager", "category": "Manager"},
        {"prefix": "AccumulationRegisterSelection", "category": "Selection"},
        {"prefix": "AccumulationRegisterList", "category": "List"},
        {"prefix": "AccumulationRegisterRecordSet", "category": "RecordSet"},
        {"prefix": "AccumulationRegisterRecordKey", "category": "RecordKey"},
    ],
    "AccountingRegister": [
        {"prefix": "AccountingRegisterRecord", "category": "Record"},
        {"prefix": "AccountingRegisterExtDimensions", "category": "ExtDimensions"},
        {"prefix": "AccountingRegisterManager", "category": "Manager"},
        {"prefix": "AccountingRegisterSelection", "category": "Selection"},
        {"prefix": "AccountingRegisterList", "category": "List"},
        {"prefix": "AccountingRegisterRecordSet", "category": "RecordSet"},
        {"prefix": "AccountingRegisterRecordKey", "category": "RecordKey"},
    ],
    "CalculationRegister": [
        {"prefix": "CalculationRegisterRecord", "category": "Record"},
        {"prefix": "CalculationRegisterManager", "category": "Manager"},
        {"prefix": "CalculationRegisterSelection", "category": "Selection"},
        {"prefix": "CalculationRegisterList", "category": "List"},
        {"prefix": "CalculationRegisterRecordSet", "category": "RecordSet"},
        {"prefix": "CalculationRegisterRecordKey", "category": "RecordKey"},
        {"prefix": "RecalculationsManager", "category": "Recalcs"},
    ],
    "ChartOfAccounts": [
        {"prefix": "ChartOfAccountsObject", "category": "Object"},
        {"prefix": "ChartOfAccountsRef", "category": "Ref"},
        {"prefix": "ChartOfAccountsSelection", "category": "Selection"},
        {"prefix": "ChartOfAccountsList", "category": "List"},
        {"prefix": "ChartOfAccountsManager", "category": "Manager"},
        {"prefix": "ChartOfAccountsExtDimensionTypes", "category": "ExtDimensionTypes"},
        {"prefix": "ChartOfAccountsExtDimensionTypesRow", "category": "ExtDimensionTypesRow"},
    ],
    "ChartOfCharacteristicTypes": [
        {"prefix": "ChartOfCharacteristicTypesObject", "category": "Object"},
        {"prefix": "ChartOfCharacteristicTypesRef", "category": "Ref"},
        {"prefix": "ChartOfCharacteristicTypesSelection", "category": "Selection"},
        {"prefix": "ChartOfCharacteristicTypesList", "category": "List"},
        {"prefix": "Characteristic", "category": "Characteristic"},
        {"prefix": "ChartOfCharacteristicTypesManager", "category": "Manager"},
    ],
    "ChartOfCalculationTypes": [
        {"prefix": "ChartOfCalculationTypesObject", "category": "Object"},
        {"prefix": "ChartOfCalculationTypesRef", "category": "Ref"},
        {"prefix": "ChartOfCalculationTypesSelection", "category": "Selection"},
        {"prefix": "ChartOfCalculationTypesList", "category": "List"},
        {"prefix": "ChartOfCalculationTypesManager", "category": "Manager"},
        {"prefix": "DisplacingCalculationTypes", "category": "DisplacingCalculationTypes"},
        {"prefix": "DisplacingCalculationTypesRow", "category": "DisplacingCalculationTypesRow"},
        {"prefix": "BaseCalculationTypes", "category": "BaseCalculationTypes"},
        {"prefix": "BaseCalculationTypesRow", "category": "BaseCalculationTypesRow"},
        {"prefix": "LeadingCalculationTypes", "category": "LeadingCalculationTypes"},
        {"prefix": "LeadingCalculationTypesRow", "category": "LeadingCalculationTypesRow"},
    ],
    "BusinessProcess": [
        {"prefix": "BusinessProcessObject", "category": "Object"},
        {"prefix": "BusinessProcessRef", "category": "Ref"},
        {"prefix": "BusinessProcessSelection", "category": "Selection"},
        {"prefix": "BusinessProcessList", "category": "List"},
        {"prefix": "BusinessProcessManager", "category": "Manager"},
        {"prefix": "BusinessProcessRoutePointRef", "category": "RoutePointRef"},
    ],
    "Task": [
        {"prefix": "TaskObject", "category": "Object"},
        {"prefix": "TaskRef", "category": "Ref"},
        {"prefix": "TaskSelection", "category": "Selection"},
        {"prefix": "TaskList", "category": "List"},
        {"prefix": "TaskManager", "category": "Manager"},
    ],
    "ExchangePlan": [
        {"prefix": "ExchangePlanObject", "category": "Object"},
        {"prefix": "ExchangePlanRef", "category": "Ref"},
        {"prefix": "ExchangePlanSelection", "category": "Selection"},
        {"prefix": "ExchangePlanList", "category": "List"},
        {"prefix": "ExchangePlanManager", "category": "Manager"},
    ],
    "DocumentJournal": [
        {"prefix": "DocumentJournalSelection", "category": "Selection"},
        {"prefix": "DocumentJournalList", "category": "List"},
        {"prefix": "DocumentJournalManager", "category": "Manager"},
    ],
    "Report": [
        {"prefix": "ReportObject", "category": "Object"},
        {"prefix": "ReportManager", "category": "Manager"},
    ],
    "DataProcessor": [
        {"prefix": "DataProcessorObject", "category": "Object"},
        {"prefix": "DataProcessorManager", "category": "Manager"},
    ],
    "DefinedType": [
        {"prefix": "DefinedType", "category": "DefinedType"},
    ],
    "ExternalDataSource": [
        {"prefix": "ExternalDataSourceManager", "category": "Manager"},
        {"prefix": "ExternalDataSourceTablesManager", "category": "TablesManager"},
        {"prefix": "ExternalDataSourceCubesManager", "category": "CubesManager"},
    ],
    "Sequence": [
        {"prefix": "SequenceRecord", "category": "Record"},
        {"prefix": "SequenceManager", "category": "Manager"},
        {"prefix": "SequenceRecordSet", "category": "RecordSet"},
    ],
    "FilterCriterion": [
        {"prefix": "FilterCriterionManager", "category": "Manager"},
        {"prefix": "FilterCriterionList", "category": "List"},
    ],
    "SettingsStorage": [
        {"prefix": "SettingsStorageManager", "category": "Manager"},
    ],
    "IntegrationService": [
        {"prefix": "IntegrationServiceManager", "category": "Manager"},
    ],
    "WSReference": [
        {"prefix": "WSReferenceManager", "category": "Manager"},
    ],
}

TYPES_WITH_CHILD_OBJECTS = [
    "Catalog", "Document", "ExchangePlan", "ChartOfAccounts",
    "ChartOfCharacteristicTypes", "ChartOfCalculationTypes",
    "BusinessProcess", "Task", "Enum",
    "InformationRegister", "AccumulationRegister", "AccountingRegister", "CalculationRegister",
    # The rest of the v1.63 $typesWithChildObjects list: a shell of these kinds has
    # <ChildObjects/> even when the source object has none.
    "DataProcessor", "Report", "DocumentJournal", "FilterCriterion", "SettingsStorage",
    "Sequence", "HTTPService", "WebService", "IntegrationService", "Subsystem",
]

COMMON_MODULE_PROPS = ["Global", "ClientManagedApplication", "Server", "ExternalConnection", "ClientOrdinaryApplication", "ServerCall"]

# Standard system fields to skip when collecting DataPath references
STANDARD_FIELDS = [
    "Code", "Description", "Ref", "Parent", "DeletionMark",
    "Predefined", "IsFolder", "LineNumber", "RowsCount", "PredefinedDataName",
]

XMLNS_DECL = (
    'xmlns="http://v8.1c.ru/8.3/MDClasses" xmlns:app="http://v8.1c.ru/8.2/managed-application/core" '
    'xmlns:cfg="http://v8.1c.ru/8.1/data/enterprise/current-config" xmlns:cmi="http://v8.1c.ru/8.2/managed-application/cmi" '
    'xmlns:ent="http://v8.1c.ru/8.1/data/enterprise" xmlns:lf="http://v8.1c.ru/8.2/managed-application/logform" '
    'xmlns:style="http://v8.1c.ru/8.1/data/ui/style" xmlns:sys="http://v8.1c.ru/8.1/data/ui/fonts/system" '
    'xmlns:v8="http://v8.1c.ru/8.1/data/core" xmlns:v8ui="http://v8.1c.ru/8.1/data/ui" '
    'xmlns:web="http://v8.1c.ru/8.1/data/ui/colors/web" xmlns:win="http://v8.1c.ru/8.1/data/ui/colors/windows" '
    'xmlns:xen="http://v8.1c.ru/8.3/xcf/enums" xmlns:xpr="http://v8.1c.ru/8.3/xcf/predef" '
    'xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" xmlns:xs="http://www.w3.org/2001/XMLSchema" '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
)


def format_rank(ver):
    m = re.match(r'^(\d+)\.(\d+)$', ver or '')
    return int(m.group(1)) * 100 + int(m.group(2)) if m else 0


def detect_format_version(d):
    while d:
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


# --- Local: canonical ChildObjects insertion and reference shells (PS v1.63) ---
def norm_host_path(path):
    return os.path.normcase(os.path.realpath(path))


def path_within(root, target):
    root_norm = norm_host_path(root)
    target_norm = norm_host_path(target)
    try:
        return os.path.commonpath([root_norm, target_norm]) == root_norm
    except ValueError:
        return False


def ensure_within(root, target, label='target'):
    if not path_within(root, target):
        print(f'{label} leaves the extension: {target}', file=sys.stderr)
        sys.exit(1)
    return target


def direct_child_spans(text, start, end):
    """(tag, start, end) of direct children inside [start, end).

    Depth counts the child itself: a child closes when its own closing tag brings
    the depth back to zero, not when the inner properties do."""
    spans = []
    depth = 0
    child_start = None
    child_tag = None
    for m in re.finditer(r'<(/?)([\w:]+)([^>]*?)(/?)>', text[start:end]):
        closing, tag, self_close = m.group(1), m.group(2), m.group(4)
        if closing:
            if child_start is None:
                continue
            depth -= 1
            if depth == 0:
                spans.append((child_tag, start + child_start, start + m.end()))
                child_start = None
                child_tag = None
            continue
        if self_close:
            if depth == 0:
                spans.append((tag, start + m.start(), start + m.end()))
            continue
        if depth == 0:
            child_start = m.start()
            child_tag = tag
        depth += 1
    return spans


def insert_own_child(text, child_xml, tag, obj_type):
    """Insert before the canonical group position, after the last record of its kind
    when the kind is already present; never append blindly (the .ps1 Insert-OwnChildOrDie)."""
    m = re.search(r'<ChildObjects\s*/>', text)
    if m:
        indent = re.search(r'([ \t]*)$', text[:m.start()]).group(1) + '\t'
        block = f"<ChildObjects>\r\n{child_xml}\r\n{indent}</ChildObjects>"
        return text[:m.start()] + block + text[m.end():]
    m = re.search(r'<ChildObjects>(.*?)</ChildObjects>', text, re.S)
    if not m:
        return text
    inner_start, inner_end = m.start(1), m.end(1)
    order = OBJECT_CHILD_ORDER.get(obj_type, [])
    spans = direct_child_spans(text, inner_start, inner_end)
    same = [s for s in spans if s[0] == tag]
    if same:
        anchor = same[-1][2]
        line_start = text.rfind('\n', 0, anchor) + 1
        indent = re.match(r'([ \t]*)', text[line_start:]).group(1)
        return text[:anchor] + '\r\n' + indent + child_xml + text[anchor:]
    later = []
    if tag in order:
        later_tags = set(order[order.index(tag) + 1:])
        later = [s for s in spans if s[0] in later_tags]
    if later:
        anchor = later[0][1]
        line_start = text.rfind('\n', 0, anchor) + 1
        indent = re.match(r'([ \t]*)', text[line_start:]).group(1)
        return text[:line_start] + indent + child_xml + '\r\n' + text[line_start:]
    close_line = text.rfind('\n', 0, inner_end) + 1
    indent = re.match(r'([ \t]*)', text[close_line:]).group(1) + '\t'
    return text[:inner_end] + '\r\n' + indent + child_xml + text[inner_end:]


def has_bom(path):
    try:
        with open(path, "rb") as fh:
            return fh.read(3) == b"\xef\xbb\xbf"
    except OSError:
        return False


_WRITES = [0]


class WriteFailure(OSError):
    """A planned write could not be performed. Callers own the message: before any write
    it is "nothing changed", inside the commit stage it is PARTIAL with the real count."""


SUBSYSTEM_MARKER = "Subsystem"

# Nested-subsystem path renames of this run: display path -> its current display path.
nested_renamed = {}


def get_subsystem_chain(type_name, segs):
    """Nested-subsystem chain from the -Object segments (canonical Get-SubsystemChain).

    `A.Subsystem.B.Subsystem.C` is the full form (any depth); `A.B` is the one-level
    shorthand. `Subsystem` is a level marker here, never a sub-object kind.
    """
    if type_name != SUBSYSTEM_MARKER:
        return None
    if len(segs) == 2:
        return [segs[0], segs[1]]
    if len(segs) >= 3 and len(segs) % 2 == 1:
        chain = [segs[0]]
        for index in range(1, len(segs), 2):
            marker = SYNONYM_MAP.get(segs[index], segs[index])
            if marker != SUBSYSTEM_MARKER:
                return None
            chain.append(segs[index + 1])
        return chain
    return None


def get_subsystem_rel_path(root, chain):
    """`Subsystems/A/Subsystems/B/.../<Leaf>.xml` below *root*."""
    path = os.path.join(root, "Subsystems")
    for name in chain[:-1]:
        path = os.path.join(path, name, "Subsystems")
    return os.path.join(path, f"{chain[-1]}.xml")


def get_subsystem_location(chain, ext_root, cfg_root):
    """Address of a nested subsystem: files, parent, registration target, display path."""
    chain = list(chain)
    ext_file = get_subsystem_rel_path(ext_root, chain)
    parent_hierarchy = chain[:-1] if len(chain) > 1 else None
    parent_file = get_subsystem_rel_path(ext_root, parent_hierarchy) if parent_hierarchy else None
    src_file = get_subsystem_rel_path(cfg_root, chain)
    return {
        "Chain": chain, "Leaf": chain[-1], "ObjName": chain[-1],
        "ExtFile": ext_file, "SrcFile": src_file,
        "Dir": os.path.dirname(ext_file), "SrcDir": os.path.dirname(src_file),
        "ParentHierarchy": parent_hierarchy, "ParentFile": parent_file,
        "Display": "Subsystem." + ".Subsystem.".join(chain),
    }


def set_nested_renamed(old_display, new_display):
    """Record a nested-path rename; stale values are rewritten transitively."""
    for key in list(nested_renamed):
        if nested_renamed[key].lower() == old_display.lower():
            nested_renamed[key] = new_display
    nested_renamed[old_display] = new_display


def convert_nested_item_name(item):
    """Apply the longest matching nested rename while the path still changes."""
    cur = item
    seen = {cur.lower()}
    while True:
        best = None
        for key in nested_renamed:
            lowered = cur.lower()
            hit = lowered == key.lower() or lowered.startswith(key.lower() + ".subsystem.")
            if hit and (best is None or len(key) > len(best)):
                best = key
        if best is None:
            break
        nxt = nested_renamed[best] + cur[len(best):]
        if nxt.lower() in seen:
            break
        seen.add(nxt.lower())
        cur = nxt
    return cur


def test_child_in_subsystem(parent_file, child_name):
    """Whether the parent subsystem's own <ChildObjects> lists the child."""
    if not os.path.isfile(parent_file):
        return False
    try:
        with open(parent_file, encoding="utf-8-sig", errors="replace") as fh:
            root = etree.fromstring(fh.read().encode("utf-8"))
    except Exception:
        return False
    element = next((c for c in root if isinstance(c.tag, str)), None)
    if element is None:
        return False
    children = next((c for c in element if isinstance(c.tag, str)
                     and localname(c) == "ChildObjects"), None)
    if children is None:
        return False
    for child in children:
        if not isinstance(child.tag, str) or localname(child) != "Subsystem":
            continue
        if (child.text or "").strip().lower() == child_name.lower():
            return True
    return False


def register_child_in_subsystem(parent_file, child_name):
    """Register a child subsystem in its parent's own <ChildObjects> by text edit.

    An XmlDocument round-trip would rewrite empty elements and spacing, so the file
    is edited as text with the owner's own indent (canonical Register-ChildInSubsystem).
    """
    if not os.path.isfile(parent_file):
        return False
    with open(parent_file, encoding="utf-8-sig", errors="replace") as fh:
        text = fh.read()
    if test_child_in_subsystem(parent_file, child_name):
        return False
    new_text = insert_own_child(text, f"\t\t\t<Subsystem>{child_name}</Subsystem>",
                                "Subsystem", "Subsystem")
    if new_text == text:
        return False
    write_text_like(parent_file, new_text)
    info(f"  Registered in parent ChildObjects: {child_name}")
    return True


def rename_child_in_subsystem(parent_file, old, new):
    """Rename the parent's registration; a missing record is added instead."""
    if not os.path.isfile(parent_file):
        return False
    with open(parent_file, encoding="utf-8-sig", errors="replace") as fh:
        text = fh.read()
    pattern = re.compile(r"(<Subsystem>\s*)" + re.escape(old) + r"(\s*</Subsystem>)",
                         re.IGNORECASE)
    new_text, count = pattern.subn(lambda m: m.group(1) + new + m.group(2), text, count=1)
    if count:
        write_text_like(parent_file, new_text)
        return True
    return register_child_in_subsystem(parent_file, new)


def find_ext_subsystem_by_uuid(uuid, directory, chain):
    """Display path of a borrowed subsystem bound to *uuid* anywhere in the tree."""
    if not os.path.isdir(directory):
        return None
    for name in sorted(os.listdir(directory)):
        if not name.lower().endswith(".xml"):
            continue
        full = os.path.join(directory, name)
        try:
            with open(full, encoding="utf-8-sig", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        if "<ObjectBelonging>Adopted</ObjectBelonging>" not in text:
            continue
        try:
            root = etree.fromstring(text.encode("utf-8"))
        except Exception:
            continue
        element = next((c for c in root if isinstance(c.tag, str)), None)
        if element is None:
            continue
        link_node = element.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}ExtendedConfigurationObject")
        link = (link_node.text or "").strip() if link_node is not None else ""
        full_chain = list(chain) + [os.path.splitext(name)[0]]
        if link and link.lower() == uuid.lower():
            return "Subsystem." + ".Subsystem.".join(full_chain)
        nested = find_ext_subsystem_by_uuid(
            uuid, os.path.join(directory, os.path.splitext(name)[0], "Subsystems"), full_chain)
        if nested:
            return nested
    return None


def get_subsystem_display_from_file(path, ext_root):
    """Display path of a subsystem file inside the extension tree."""
    root = os.path.abspath(os.path.join(ext_root, "Subsystems"))
    full = os.path.abspath(path)
    if not full.lower().startswith(root.lower()):
        return ""
    parts = [part for part in os.path.relpath(full, root).split(os.sep) if part]
    names = []
    for index, part in enumerate(parts):
        if index == len(parts) - 1:
            names.append(os.path.splitext(part)[0])
        elif part.lower() != "subsystems":
            names.append(part)
    return "Subsystem." + ".Subsystem.".join(names)


def move_nested_subsystem_name(location, old, new, ext_root):
    """Rename a nested subsystem: file, child directory, Name, parent record, references."""
    old_file = os.path.join(location["Dir"], f"{old}.xml")
    new_file = os.path.join(location["Dir"], f"{new}.xml")
    if os.path.isfile(old_file) and not os.path.isfile(new_file):
        os.replace(old_file, new_file)
    old_dir = os.path.join(location["Dir"], old)
    new_dir = os.path.join(location["Dir"], new)
    if os.path.isdir(old_dir) and not os.path.isdir(new_dir):
        os.replace(old_dir, new_dir)
    parent_chain = location["ParentHierarchy"] or []
    old_display = "Subsystem." + ".Subsystem.".join(list(parent_chain) + [old])
    new_display = "Subsystem." + ".Subsystem.".join(list(parent_chain) + [new])
    pattern = re.compile(r"(?<![\w.])" + re.escape(old_display)
                         + r"(?![\w\u0410-\u042f\u0430-\u044f\u0401\u0451])",
                         re.IGNORECASE)
    cfg_abs = os.path.abspath(os.path.join(ext_root, "Configuration.xml"))
    for dirpath, _dirnames, filenames in os.walk(ext_root):
        for name in sorted(filenames):
            if not name.lower().endswith(".xml"):
                continue
            full = os.path.join(dirpath, name)
            if os.path.abspath(full) == cfg_abs:
                continue
            try:
                with open(full, encoding="utf-8-sig", errors="replace") as fh:
                    text = fh.read()
            except OSError:
                continue
            replaced = pattern.sub(new_display, text)
            if replaced != text:
                write_text_like(full, replaced)
    with open(new_file, encoding="utf-8-sig", errors="replace") as fh:
        text = fh.read()
    # The object's own <Name> is the first one in the descriptor (the same rule the flat
    # object rename uses); its position among the properties is not fixed.
    pattern = re.compile(r"(<Name>)" + re.escape(old) + r"(</Name>)")
    renamed, count = pattern.subn(lambda m: m.group(1) + new + m.group(2), text, count=1)
    if count:
        write_text_like(new_file, renamed)
    if location["ParentFile"]:
        rename_child_in_subsystem(location["ParentFile"], old, new)
    return True


# uuid -> [display paths] of every adopted subsystem in the extension tree; built once
# per run and reset after a create/rename (canonical $script:extSubsystemLinkIndex).
_ext_subsystem_link_index = None


def reset_ext_subsystem_link_index():
    global _ext_subsystem_link_index
    _ext_subsystem_link_index = None


def read_descriptor_uuid(path):
    """uuid attribute of the metadata element of a descriptor, or ""."""
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as fh:
            root = etree.fromstring(fh.read().encode("utf-8"))
    except Exception:
        return ""
    element = next((c for c in root if isinstance(c.tag, str)), None)
    return (element.get("uuid") or "").strip() if element is not None else ""


def get_ext_subsystem_link_index(ext_root):
    """Link of every adopted subsystem anywhere in the extension tree."""
    global _ext_subsystem_link_index
    if _ext_subsystem_link_index is not None:
        return _ext_subsystem_link_index
    index = {}
    root = os.path.join(ext_root, "Subsystems")
    if os.path.isdir(root):
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in sorted(filenames):
                if not name.lower().endswith(".xml"):
                    continue
                full = os.path.join(dirpath, name)
                try:
                    with open(full, encoding="utf-8-sig", errors="replace") as fh:
                        text = fh.read()
                except OSError:
                    continue
                if "<ObjectBelonging>Adopted</ObjectBelonging>" not in text:
                    continue
                try:
                    el = next((c for c in etree.fromstring(text.encode("utf-8"))
                               if isinstance(c.tag, str)), None)
                except Exception:
                    continue
                link_node = (el.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}"
                                     f"ExtendedConfigurationObject")
                             if el is not None else None)
                link = (link_node.text or "").strip().lower() if link_node is not None else ""
                if not link:
                    continue
                index.setdefault(link, []).append(
                    get_subsystem_display_from_file(full, ext_root))
    _ext_subsystem_link_index = index
    return index


def find_duplicate_subsystem_links(ext_root, uuid, self_file):
    """Display paths of the other adopted subsystems bound to the same source object."""
    if not uuid:
        return []
    index = get_ext_subsystem_link_index(ext_root)
    self_display = get_subsystem_display_from_file(self_file, ext_root).lower()
    return [name for name in index.get(uuid.strip().lower(), [])
            if name and name.lower() != self_display]


def resolve_nested_item_by_link(item, parsed, ext_root, cfg_root, info_fn):
    """Canonical Resolve-NestedItemByLink: a nested subsystem may be borrowed under the
    name the source had before a rename. A duplicate link is an error; a subsystem
    borrowed under another parent is refused (moving between parents is not supported)."""
    location = get_subsystem_location(parsed["Hierarchy"], ext_root, cfg_root)
    if os.path.isfile(location["ExtFile"]):
        return item
    if not os.path.isfile(location["SrcFile"]):
        return item
    uuid = read_descriptor_uuid(location["SrcFile"])
    if not uuid:
        return item
    parent_chain = location["ParentHierarchy"] or []
    index = get_ext_subsystem_link_index(ext_root)
    names = [name for name in index.get(uuid.lower(), []) if name]
    sibling_names = []
    for name in names:
        parts = name.split(".Subsystem.")
        if len(parts) >= 2 and parts[:-1] == list(parent_chain):
            sibling_names.append(parts[-1])
    if len(sibling_names) > 1:
        shown = ", ".join("Subsystem." + ".Subsystem.".join(list(parent_chain) + [n])
                          for n in sibling_names)
        print(f"{location['Display']}: the extension already has several borrowed "
              f"subsystems bound to this source object ({shown}) — the platform does not "
              f"load such an extension; ask the user which one is extra and remove it by "
              f"hand. Extension not changed", file=sys.stderr)
        return None
    if len(sibling_names) == 1 and sibling_names[0].lower() != parsed["ObjName"].lower():
        new_item = "Subsystem." + ".Subsystem.".join(list(parent_chain) + sibling_names)
        info_fn(f"{location['Display']} is borrowed as {new_item} (renamed in the source)")
        return new_item
    found = find_ext_subsystem_by_uuid(uuid, os.path.join(ext_root, "Subsystems"), [])
    if found:
        print(f"{location['Display']}: the source object is already borrowed as {found} "
              f"under another parent; moving a subsystem between parents is not supported "
              f"— run -Actualize without -Object or request the old path. Extension "
              f"not changed", file=sys.stderr)
        return None
    return item


def update_subsystem_shell_canon(path, apply, format_version, notes):
    """Bring an old borrowed-subsystem shell to the canon (v1.66/v1.69).

    Adds the empty <Content/> after the link and, from format 2.19, the
    `CommandInterface` PropertyState. In the check mode it only reports the note; an
    apply mode writes the file. A 2.17 dump gets no PropertyState.
    """
    if not os.path.isfile(path):
        return False
    with open(path, encoding="utf-8-sig", errors="replace") as fh:
        text = fh.read()
    missing = []
    if not re.search(r"<Content\b", text):
        missing.append("<Content/>")
    if format_rank_dump(text) >= 219 and             "<xr:Property>CommandInterface</xr:Property>" not in text:
        missing.append("PropertyState")
    if not missing:
        return False
    if not apply:
        notes.append({"text": "old shell: missing " + ", ".join(missing)
                              + " (repair with -Actualize)", "applied": False})
        return False
    nl = "\r\n" if "\r\n" in text else "\n"
    done = []
    if "<Content/>" in missing:
        new_text = re.sub(r"(<ExtendedConfigurationObject>[^<]*</ExtendedConfigurationObject>)",
                          lambda m: m.group(1) + nl + "\t\t\t<Content/>", text, count=1)
        if new_text == text:
            m = re.search(r"(?m)^([ \t]*)</Properties>", text)
            if m:
                new_text = (text[:m.start()] + m.group(1) + "\t<Content/>" + nl
                            + text[m.start():])
        if new_text != text:
            write_text_like(path, new_text)
            text = new_text
            done.append("<Content/>")
    if "PropertyState" in missing:
        block_xml = (f'\t<xr:PropertyState>{nl}\t\t<xr:Property>CommandInterface</xr:Property>'
                     f'{nl}\t\t<xr:State>Extended</xr:State>{nl}\t</xr:PropertyState>')
        empty = re.search(r"([ \t]*)<InternalInfo\s*/>", text)
        opened = re.search(r"(?s)([ \t]*)<InternalInfo>(.*?)</InternalInfo>", text)
        new_text = None
        if empty and (not opened or empty.start() < opened.start()):
            indent = empty.group(1)
            new_text = (text[:empty.start()] + f"{indent}<InternalInfo>{nl}{block_xml}{nl}"
                        f"{indent}</InternalInfo>" + text[empty.end():])
        elif opened:
            indent = opened.group(1)
            close_at = opened.end() - len("</InternalInfo>") - len(indent)
            new_text = text[:close_at] + block_xml + nl + text[close_at:]
        else:
            props = re.search(r"(?m)^([ \t]*)<Properties>", text)
            if props:
                indent = props.group(1)
                new_text = (text[:props.start()] + f"{indent}<InternalInfo>{nl}{block_xml}{nl}"
                            f"{indent}</InternalInfo>{nl}" + text[props.start():])
        if new_text is not None and new_text != text:
            write_text_like(path, new_text)
            done.append("PropertyState")
    if done:
        notes.append({"text": "old shell: added " + ", ".join(done), "applied": True})
        return True
    return False


def format_rank_dump(text):
    """Format rank of a dump by its MetaDataObject version attribute."""
    m = re.search(r'<MetaDataObject[^>]*version="(\d+)\.(\d+)"', text)
    return int(m.group(1)) * 100 + int(m.group(2)) if m else 0


def get_nested_adopted_items(chain, ext_root):
    """Display paths of the adopted subsystems below a chain (preorder: parent first)."""
    result = []
    file = get_subsystem_rel_path(ext_root, chain)
    directory = os.path.join(os.path.dirname(file), chain[-1], "Subsystems")
    if not os.path.isdir(directory):
        return result
    for name in sorted(os.listdir(directory)):
        if not name.lower().endswith(".xml"):
            continue
        try:
            with open(os.path.join(directory, name), encoding="utf-8-sig",
                      errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        if "<ObjectBelonging>Adopted</ObjectBelonging>" not in text:
            continue
        child_chain = list(chain) + [os.path.splitext(name)[0]]
        result.append("Subsystem." + ".Subsystem.".join(child_chain))
        result.extend(get_nested_adopted_items(child_chain, ext_root))
    return result


def write_text_like(path, text):
    """Write *text* keeping the file's existing BOM, line endings and permission bits.
    Canonical export style for a new file: UTF-8 BOM + CRLF. Raises :class:`WriteFailure`
    so the caller decides the report (a helper never claims "nothing changed").
    The temp file is created with ``mkstemp`` and written through its own descriptor
    (no close/reopen window), and its mode is copied from the target before the rename.
    A new file keeps the mkstemp mode (0600) — stricter than the canonical writer's
    umask-derived mode; this is documented, not silently emulated."""
    eol = xml_eol.target_eol(path)
    if eol is None:
        eol = "\r\n"
    data = xml_eol.apply(text, eol).encode("utf-8")
    prefix = b"\xef\xbb\xbf" if (not os.path.exists(path) or has_bom(path)) else b""
    tmp_dir = os.path.dirname(path) or "."
    fd = None
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=".cfe-borrow-", suffix=".tmp", dir=tmp_dir)
        try:
            st = os.stat(path, follow_symlinks=False)
            if os.path.isfile(path) and not os.path.islink(path):
                os.fchmod(fd, stat.S_IMODE(st.st_mode))
        except FileNotFoundError:
            pass
        with os.fdopen(fd, "wb") as fh:
            fd = None
            fh.write(prefix + data)
        os.replace(tmp, path)
        tmp = None
        _WRITES[0] += 1
    except OSError as exc:
        raise WriteFailure(exc.errno, exc.strerror, path) from exc
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def write_or_die(path, text):
    """Non-commit stages: a failure is reported truthfully for the phase — "nothing
    changed" only when no file has been written yet, PARTIAL otherwise."""
    try:
        write_text_like(path, text)
    except WriteFailure as exc:
        if _WRITES[0]:
            print(f"Cannot write {path}: {exc}", file=sys.stderr)
            print(f"PARTIAL: {_WRITES[0]} file(s) were written before the failure; the rest "
                  f"was not applied", file=sys.stderr)
        else:
            print(f"Cannot write {path}: {exc} — nothing changed", file=sys.stderr)
        sys.exit(1)


def get_own_child_names_by_kind(obj_file):
    """kind -> {lower-case names} of the object's direct children (own and borrowed)."""
    result = {}
    try:
        root = etree.parse(obj_file, etree.XMLParser(remove_blank_text=True)).getroot()
    except OSError as exc:
        print(f"Cannot read {obj_file}: {exc} — refusing to guess the element names",
              file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f"Cannot parse {obj_file}: {exc} — refusing to guess the element names",
              file=sys.stderr)
        sys.exit(1)
    el = next((c for c in root if isinstance(c.tag, str)), None)
    if el is None:
        return result
    children = el.find(f"{{{MD_NS}}}ChildObjects")
    if children is None:
        return result
    for sub in children:
        if not isinstance(sub.tag, str):
            continue
        nm = sub.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Name")
        if nm is not None and (nm.text or "").strip():
            result.setdefault(localname(sub), set()).add((nm.text or "").strip().lower())
    return result


def get_own_child_names(obj_file):
    """Names of the object's direct ChildObjects children (own and borrowed).

    Parsed with lxml: a text scan cannot tell the object's <ChildObjects> from the
    nested ones of its tabular sections, and silently returned nothing."""
    try:
        root = etree.parse(obj_file, etree.XMLParser(remove_blank_text=True)).getroot()
    except Exception:
        return set()
    el = next((c for c in root if isinstance(c.tag, str)), None)
    if el is None:
        return set()
    children = el.find(f"{{{MD_NS}}}ChildObjects")
    if children is None:
        return set()
    names = set()
    for sub in children:
        if not isinstance(sub.tag, str):
            continue
        nm = sub.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Name")
        if nm is not None and (nm.text or "").strip():
            names.add((nm.text or "").strip())
    return names


def _tabular_section_block(text, ts_name):
    """(start, end) of the <TabularSection> whose Properties/Name is ts_name."""
    pattern = (r'(?s)<TabularSection\b[^>]*>(?:(?!</TabularSection>).)*?'
               r'<Name>' + re.escape(ts_name) + r'</Name>.*?</TabularSection>')
    m = re.search(pattern, text)
    return (m.start(), m.end()) if m else (None, None)


def get_ts_column_names(obj_file, ts_name):
    try:
        with open(obj_file, encoding="utf-8-sig", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return set()
    start, end = _tabular_section_block(text, ts_name)
    if start is None:
        return set()
    block = text[start:end]
    m = re.search(r'(?s)<ChildObjects>(.*?)</ChildObjects>', block)
    if not m:
        return set()
    names = set()
    base = start + m.start(1)
    for _tag, cstart, cend in direct_child_spans(text, base, start + m.end(1)):
        nm = re.search(r'<Name>([^<]+)</Name>', text[cstart:cend])
        if nm:
            names.add(nm.group(1).strip().lower())
    return names


def merge_columns_into_tabular_section(obj_file, ts_name, attrs):
    """Add the form's columns to an already-borrowed tabular section. -1: the name
    is taken by something that is not a tabular section. The merge is built in memory
    and written once with the file's own BOM/EOL."""
    try:
        with open(obj_file, encoding="utf-8-sig", newline="") as fh:
            text = fh.read()
    except OSError as exc:
        print(f"Cannot read {obj_file}: {exc} — nothing changed", file=sys.stderr)
        sys.exit(1)
    start, end = _tabular_section_block(text, ts_name)
    if start is None:
        return -1
    existing = get_ts_column_names(obj_file, ts_name)
    block = text[start:end]
    changed = False
    for attr in attrs:
        if attr["Name"].lower() in existing:
            continue
        attr_xml = _adopted_attribute_xml(attr["Name"], attr["Uuid"], attr["TypeXml"], '\t\t\t')
        if re.search(r'<ChildObjects\s*/>', block):
            block = re.sub(r'<ChildObjects\s*/>',
                           "<ChildObjects>\r\n" + attr_xml + "\r\n\t\t</ChildObjects>",
                           block, count=1)
        else:
            m = re.search(r'(?s)<ChildObjects>(.*?)</ChildObjects>', block)
            if not m:
                return -1
            block = block[:m.end(1)] + "\r\n" + attr_xml + block[m.end(1):]
        changed = True
        existing.add(attr["Name"].lower())
    if changed:
        text = text[:start] + block + text[end:]
        try:
            etree.fromstring(text.encode("utf-8"))
        except Exception as exc:
            print(f"Merged {obj_file} would not be valid XML: {exc} — nothing changed",
                  file=sys.stderr)
            sys.exit(1)
        write_or_die(obj_file, text)
    return 0


def resolve_single_ref_target(type_xml):
    m = re.search(r'cfg:(\w+)Ref\.([\w]+)', type_xml or '')
    if not m or m.group(1) not in CHILD_TYPE_DIR_MAP:
        return None
    return {'type_name': m.group(1), 'obj_name': m.group(2)}


# --- Local: adopted-element property sync (PS v1.63 Sync-AdoptedProperties) ---
# Property modes from <xr:PropertyState>: an Extended property belongs to the extension and
# is not touched (except the no-override list, where the mode is dropped and the value is
# compared as controlled — the platform loses the mode on dump and refuses to load it).
AUTO_MODULE_TYPES = ("CommonModule", "HTTPService", "WebService")
MODULE_KIND_NAMES = ("Module", "ObjectModule", "ManagerModule", "RecordSetModule",
                     "ValueManagerModule")

    # Canonical $moduleKindsByType (cfe-borrow.ps1:587-604), order preserved: the order
    # decides which module a single-module type receives and how kinds are reported.
MODULE_KINDS = {
    "CommonModule": ("Module",), "HTTPService": ("Module",), "WebService": ("Module",),
    "Catalog": ("ObjectModule", "ManagerModule"),
    "Document": ("ObjectModule", "ManagerModule"),
    "Report": ("ObjectModule", "ManagerModule"),
    "DataProcessor": ("ObjectModule", "ManagerModule"),
    "ExchangePlan": ("ObjectModule", "ManagerModule"),
    "ChartOfCharacteristicTypes": ("ObjectModule", "ManagerModule"),
    "ChartOfAccounts": ("ObjectModule", "ManagerModule"),
    "ChartOfCalculationTypes": ("ObjectModule", "ManagerModule"),
    "BusinessProcess": ("ObjectModule", "ManagerModule"),
    "Task": ("ObjectModule", "ManagerModule"),
    "InformationRegister": ("RecordSetModule", "ManagerModule"),
    "AccumulationRegister": ("RecordSetModule", "ManagerModule"),
    "AccountingRegister": ("RecordSetModule", "ManagerModule"),
    "CalculationRegister": ("RecordSetModule", "ManagerModule"),
    "Sequence": ("RecordSetModule", "ManagerModule"),
    "Constant": ("ValueManagerModule", "ManagerModule"),
    "Enum": ("ManagerModule",), "DocumentJournal": ("ManagerModule",),
    "FilterCriterion": ("ManagerModule",),
}



CONTROLLED_PROPS = (
    "Type", "Owners", "Global", "ClientManagedApplication", "Server", "ExternalConnection",
    "ClientOrdinaryApplication", "ServerCall", "Hierarchical", "CodeLength",
    "DescriptionLength", "CodeType", "CodeAllowedLength", "NumberType", "NumberLength",
    "NumberAllowedLength", "InformationRegisterPeriodicity", "WriteMode", "LanguageCode",
    "RegisteredDocuments", "ExtDimensionTypes", "MaxExtDimensionCount",
)
ADDITIVE_PROPS = ("RegisterRecords", "Content")
NO_OVERRIDE_PROPS = (
    "Hierarchical", "InformationRegisterPeriodicity", "WriteMode", "Global",
    "ClientManagedApplication", "Server", "ExternalConnection",
    "ClientOrdinaryApplication", "ServerCall", "CodeAllowedLength", "LanguageCode",
)
PROP_SKIP = ("ObjectBelonging", "Name", "Comment", "ExtendedConfigurationObject")


def norm_property_xml(el):
    """Serialized property without namespace declarations / layout noise, so a value
    comparison does not depend on the document that carried it."""
    xml = etree.tostring(el, encoding="unicode")
    xml = re.sub(r'\s+xmlns(?::\w+)?="[^"]*"', '', xml)
    return re.sub(r'>\s+<', '><', xml).strip()


def element_property_states(el):
    """property name -> Extended/Notify from <xr:PropertyState> of this element."""
    states = {}
    # In a dump the property state lives in the element's own <InternalInfo>, not in
    # <Properties>: only the first InternalInfo belongs to the element.
    scope = []
    ii = el.find(f"{{{MD_NS}}}InternalInfo")
    if ii is not None:
        scope = [x for x in ii if isinstance(x.tag, str)]
    for ps in scope:
        if localname(ps) != "PropertyState":
            continue
        prop = state = None
        for c in ps:
            if localname(c) == "Property":
                prop = (c.text or "").strip()
            elif localname(c) == "State":
                state = (c.text or "").strip()
        if prop and state:
            states[prop] = state
    return states


def sync_adopted_properties(ext_el, src_el, rename_map=None):
    """Compare an adopted element's properties with the source, canonical mode rules.

    Returns (changes, notes): changes are (prop_name, new_text_or_None) where None means
    "drop the <xr:PropertyState> block and keep the current value". Nothing here writes:
    the caller splices the object text once, after every object of the batch is planned."""
    changes, notes = [], []
    props = ext_el.find(f"{{{MD_NS}}}Properties")
    src_props = src_el.find(f"{{{MD_NS}}}Properties")
    if props is None or src_props is None:
        return changes, notes
    states = element_property_states(ext_el)
    src_kids = {}
    for sc in src_props:
        if isinstance(sc.tag, str) and localname(sc) not in src_kids:
            src_kids[localname(sc)] = sc
    for c in props:
        if not isinstance(c.tag, str) or localname(c) in PROP_SKIP:
            continue
        name = localname(c)
        state = states.get(name)
        if state == "Extended" and name in NO_OVERRIDE_PROPS:
            changes.append((name, None))
            notes.append({"text": f"{name}: override mode removed — not supported for this "
                                  f"property (the platform drops it on dump); compared as "
                                  f"controlled", "applied": True})
            state = None
        if state == "Extended" and name != "Type":
            continue
        if name in ADDITIVE_PROPS:
            continue
        sc = src_kids.get(name)
        if sc is None:
            continue
        if name not in CONTROLLED_PROPS:
            if norm_property_xml(c) != norm_property_xml(sc):
                notes.append({"text": f"{name}: differs from the source, not refreshed "
                                      f"(not a known controlled property)", "applied": False,
                              "info": True})
            continue
        if name == "Type":
            # Type is handled by plan_type_parts (whole value or its composite parts);
            # touching it here would replace the element twice and corrupt the XML.
            continue
        mode = " (mode: Notify)" if states.get(name) == "Notify" else ""
        if name == "Owners":
            # Canonical (4136-4149): keep only the owners the source still has; a new
            # source owner is never added, and an empty result becomes <Owners/>.
            rename = rename_map or {}
            def conv(value):
                for old, new in rename.items():
                    value = re.sub(r'(?<![\w.])(' + re.escape(old)
                                   + r')(?![\w\u0400-\u04FF])', new, value)
                return value
            src_items = [(x.text or "").strip() for x in sc if isinstance(x.tag, str)]
            items = [x for x in c if isinstance(x.tag, str)]
            gone = [x for x in items
                    if conv((x.text or "").strip()) not in src_items]
            if not gone:
                continue
            kept = [x for x in items
                    if conv((x.text or "").strip()) in src_items]
            if not kept:
                new_xml = "<Owners/>"
            else:
                body = "".join("\r\n\t\t\t" + _norm_el_xml(x) for x in kept)
                new_xml = "<Owners>" + body + "\r\n\t\t</Owners>"
            gone_names = ", ".join((x.text or "").strip() for x in gone)
            notes.append({"text": f"Owners: removed {gone_names} (not in the source)",
                          "applied": True})
            changes.append(("Owners", new_xml))
            continue
        if norm_property_xml(c) != norm_property_xml(sc):
            notes.append({"text": f"{name}: differs from the source{mode} — value refreshed "
                                  f"from the source", "applied": True})
            changes.append((name, norm_property_xml(sc)))
    return changes, notes


def apply_property_changes(text, changes):
    """Splice planned property changes into the object text (single element scope assumed:
    changes are located by property name inside the first <Properties> block)."""
    for name, new_text in changes:
        if new_text is None:
            text = re.sub(r'(?s)[ \t]*<xr:PropertyState>\s*<xr:Property>' + re.escape(name)
                          + r'</xr:Property>.*?</xr:PropertyState>\s*\r?\n?', '', text,
                          count=1)
            continue
        text = re.sub(r'(?s)<' + re.escape(name) + r'>.*?</' + re.escape(name) + r'>',
                      new_text, text, count=1)
    return text


# --- Local: element text edits for actualization (batch-planned, committed once) ---
def child_block(text, kind, name):
    """(start, end) of <kind> whose Properties/Name is *name*, or (None, None)."""
    pattern = (r'(?s)<' + re.escape(kind) + r'\b[^>]*>(?:(?!</' + re.escape(kind) + r'>).)*?'
               r'<Name>' + re.escape(name) + r'</Name>.*?</' + re.escape(kind) + r'>')
    m = re.search(pattern, text)
    return (m.start(), m.end()) if m else (None, None)


def source_child_map(src_el):
    """(kind, link|None) -> source child, and (kind, name-lower) -> source child."""
    by_link, by_name = {}, {}
    co = src_el.find(f"{{{MD_NS}}}ChildObjects")
    for c in (co if co is not None else []):
        if not isinstance(c.tag, str):
            continue
        kind = localname(c)
        nm = c.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Name")
        name = (nm.text or "").strip() if nm is not None else ""
        # A source child carries its own uuid; the borrowed one points at it via ECO.
        link = (c.get("uuid") or "").strip().lower()
        if link:
            by_link[(kind, link)] = c
        if name:
            by_name[(kind, name.lower())] = c
    return by_link, by_name


def _in_scope(scope, kind, name, column=None):
    """Whether an element is inside the requested scope(s). A scope without a kind is the
    whole object; several scopes form a union (canonical processes items one by one, so
    an element named by no item is never touched). A tabular-section scope covers its own
    element even when it names one column — plan_column_edits then narrows the columns."""
    scopes = scope if isinstance(scope, list) else ([scope] if scope else [])
    if not scopes:
        return True
    for sc in scopes:
        if not sc.get("kind"):
            return True
        if sc["kind"] != kind or sc["name"] != name:
            continue
        if column is None:
            return True
        if sc.get("column") in (None, column):
            return True
    return False


def plan_child_edits(text, ext_el, src_el, rename_map=None, shells=None,
                     renames=None, scope=None):
    """Plan renames, missing links and property refreshes for adopted children.

    Canonical Sync-AdoptedProperties rules apply per element; an Extended override of the
    extension is never overwritten. Returns (new_text, notes)."""
    notes = []
    by_link, by_name = source_child_map(src_el)
    co = ext_el.find(f"{{{MD_NS}}}ChildObjects")
    for c in (co if co is not None else []):
        if not isinstance(c.tag, str):
            continue
        kind = localname(c)
        props = c.find(f"{{{MD_NS}}}Properties")
        if props is None:
            continue
        nm = props.find(f"{{{MD_NS}}}Name")
        ln = props.find(f"{{{MD_NS}}}ExtendedConfigurationObject")
        ob = props.find(f"{{{MD_NS}}}ObjectBelonging")
        if ob is None or (ob.text or "") != "Adopted":
            continue
        name = (nm.text or "").strip() if nm is not None else ""
        link = (ln.text or "").strip().lower() if ln is not None else ""
        if not name:
            continue
        if not _in_scope(scope, kind, name):
            continue
        start, end = child_block(text, kind, name)
        if start is None:
            continue
        block = text[start:end]
        src_child = by_link.get((kind, link)) if link else by_name.get((kind, name.lower()))
        if src_child is None:
            if name.lower() in by_name and (kind, name.lower()) in by_name:
                notes.append({"text": f"{kind}.{name}: the source element with this name has "
                                      f"another UUID — not changed", "applied": False})
            else:
                notes.append({"text": f"{kind}.{name}: not found in the source by link or by "
                                      f"name — not changed", "applied": False})
            continue
        src_name = src_child.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Name")
        new_name = (src_name.text or "").strip() if src_name is not None else name
        if link and new_name and new_name != name:
            block = re.sub(r'<Name>' + re.escape(name) + r'</Name>',
                           f"<Name>{new_name}</Name>", block, count=1)
            taken = ""
            src_co = src_el.find(f"{{{MD_NS}}}ChildObjects")
            src_names = {}
            for x in (src_co if src_co is not None else []):
                if not isinstance(x.tag, str) or localname(x) != kind:
                    continue
                nm_x = x.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Name")
                if nm_x is not None and (nm_x.text or "").strip():
                    src_names[(nm_x.text or "").strip().lower()] = x
            if name.lower() in src_names:
                taken = f"another {kind} {name} of this object"
            note_text = f"{kind}.{name}: renamed in the source -> {new_name}"
            if taken:
                note_text += (f"; the old name belongs to {taken} in the source — code "
                              f"would silently use it")
            notes.append({"text": note_text, "applied": True})
            if renames is not None:
                renames.append({"kind": kind, "old": name, "new": new_name,
                                "taken": taken})
            name = new_name
        if not link:
            src_link = src_child.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}ExtendedConfigurationObject")
            if src_link is not None and (src_link.text or "").strip():
                block = block.replace(
                    "</Comment>",
                    f"</Comment>\r\n\t\t\t<ExtendedConfigurationObject>"
                    f"{(src_link.text or '').strip()}</ExtendedConfigurationObject>", 1)
                notes.append({"text": f"{kind}.{name}: link to the source element restored",
                              "applied": True})
        # Controlled Type: composite parts follow Sync-TypePart; anything else goes
        # through the property rules below (a MultiState Type must not be replaced whole).
        type_block, type_notes = plan_type_parts(block, c, src_child, rename_map, shells)
        if type_notes:
            block = type_block
            notes.extend(type_notes)
        changes, prop_notes = sync_adopted_properties(c, src_child, rename_map)
        for prop, new_value in changes:
            if new_value is None:
                block = re.sub(
                    r'(?s)[ \t]*<xr:PropertyState>\s*<xr:Property>' + re.escape(prop)
                    + r'</xr:Property>.*?</xr:PropertyState>\s*\r?\n?', '', block, count=1)
            else:
                block = re.sub(r'(?s)<' + re.escape(prop) + r'>.*?</' + re.escape(prop) + r'>',
                               new_value, block, count=1)
        notes.extend(prop_notes)
        text = text[:start] + block + text[end:]
        if kind == "TabularSection":
            ts_start, ts_end = child_block(text, kind, name)
            if ts_start is not None:
                ts_block = text[ts_start:ts_end]
                ts_block, ts_notes = plan_column_edits(ts_block, c, src_child,
                                                       f"{kind}.{name}", scope)
                notes.extend(ts_notes)
                text = text[:ts_start] + ts_block + text[ts_end:]
    # The object's own properties (CodeLength, DescriptionLength, Hierarchical…): the same
    # mode rules apply, and an Extended override of the extension is never overwritten.
    obj_changes, obj_notes = sync_adopted_properties(ext_el, src_el, rename_map)
    if obj_changes:
        m = re.search(r'(?s)<Properties>(.*?)</Properties>', text)
        if m:
            block = text[m.start(1):m.end(1)]
            for prop, new_value in obj_changes:
                if new_value is None:
                    block = re.sub(
                        r'(?s)[ \t]*<xr:PropertyState>\s*<xr:Property>' + re.escape(prop)
                        + r'</xr:Property>.*?</xr:PropertyState>\s*\r?\n?', '', block, count=1)
                elif new_value == "<Owners/>" or new_value.startswith("<Owners>"):
                    block = re.sub(r'(?s)<Owners\s*/>|<Owners>.*?</Owners>',
                                   new_value, block, count=1)
                else:
                    block = re.sub(r'(?s)<' + re.escape(prop) + r'>.*?</' + re.escape(prop) + r'>',
                                   new_value, block, count=1)
            text = text[:m.start(1)] + block + text[m.end(1):]
    notes.extend(obj_notes)
    for prop, new_value in obj_changes:
        if prop == "ExtDimensionTypes" and new_value:
            val = new_value.strip()
            m = re.match(r'^<ExtDimensionTypes>(\w+)\.([^<]+)</ExtDimensionTypes>$', val)
            if m and shells is not None:
                shells.append((m.group(1), m.group(2)))
    return text, notes


def plan_column_edits(ts_block, ext_ts, src_ts, prefix, scope=None):
    """Unified column plan: generic property changes AND the Type plan are applied in
    one splice, so a Type-only change is never lost."""
    notes = []
    allowed_columns = None
    for sc in (scope if isinstance(scope, list) else ([scope] if scope else [])):
        if sc.get("kind") == "TabularSection" and sc.get("column"):
            allowed_columns = (allowed_columns or set()) | {sc["column"]}
    src_cols = {}
    src_co = src_ts.find(f"{{{MD_NS}}}ChildObjects")
    for sc in (src_co if src_co is not None else []):
        if isinstance(sc.tag, str):
            nm = sc.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Name")
            if nm is not None:
                src_cols[(nm.text or "").strip().lower()] = sc
    ext_co = ext_ts.find(f"{{{MD_NS}}}ChildObjects")
    for c in (ext_co if ext_co is not None else []):
        if not isinstance(c.tag, str) or localname(c) != "Attribute":
            continue
        nm = c.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Name")
        ob = c.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}ObjectBelonging")
        if nm is None or ob is None or (ob.text or "") != "Adopted":
            continue
        name = (nm.text or "").strip()
        if allowed_columns is not None and name not in allowed_columns:
            continue
        src_col = src_cols.get(name.lower())
        if src_col is None:
            notes.append({"text": f"{prefix}.Column.{name}: not found in the source — "
                                  f"not changed", "applied": False})
            continue
        pattern = (r'(?s)<Attribute\b[^>]*>(?:(?!</Attribute>).)*?<Name>' + re.escape(name)
                   + r'</Name>.*?</Attribute>')
        m = re.search(pattern, ts_block)
        if not m:
            continue
        block = m.group(0)
        block, type_notes = plan_type_parts(block, c, src_col, None)
        changes, prop_notes = sync_adopted_properties(c, src_col, None)
        for prop, new_value in changes:
            if new_value is None:
                block = re.sub(
                    r'(?s)[ \t]*<xr:PropertyState>\s*<xr:Property>' + re.escape(prop)
                    + r'</xr:Property>.*?</xr:PropertyState>\s*\r?\n?', '', block, count=1)
            elif new_value == "<Owners/>" or new_value.startswith("<Owners>"):
                block = re.sub(r'(?s)<Owners\s*/>|<Owners>.*?</Owners>', new_value, block,
                               count=1)
            else:
                block = re.sub(r'(?s)<' + re.escape(prop) + r'>.*?</' + re.escape(prop) + r'>',
                               new_value, block, count=1)
        notes.extend(type_notes)
        notes.extend(prop_notes)
        if block != m.group(0):
            ts_block = ts_block[:m.start()] + block + ts_block[m.end():]
    return ts_block, notes


# --- Local: borrowed-form comparison (PS v1.63 Compare-BorrowedForm) ---
SUB_OBJECT_KINDS = ("Attribute", "TabularSection", "Dimension", "Resource",
                    "AddressingAttribute", "AccountingFlag")
SUB_KIND_SYNONYMS = {
    "Реквизит": "Attribute", "ТабличнаяЧасть": "TabularSection",
    "Измерение": "Dimension", "Ресурс": "Resource",
    "РеквизитАдресации": "AddressingAttribute", "ПризнакУчета": "AccountingFlag",
    "Форма": "Form",
}

FORM_IGNORED_TAGS = ("ChildItems", "Events", "ChoiceParameterLinks", "TypeLink")
FORM_SKIP_CONTAINERS = ("Events", "Attributes", "Commands", "Parameters", "CommandInterface",
                        "BaseForm")
FORM_ATTRIBUTE_REF_PROPS = ("ReportResult", "DetailsData", "VariantAppearance", "GroupList")


def _attrs_text(el):
    return " ".join(f'{k}="{v}"' for k, v in el.attrib.items())


def _norm_el_xml(el):
    xml = etree.tostring(el, encoding="unicode")
    xml = re.sub(r'\s+xmlns(?::\w+)?="[^"]*"', '', xml)
    return re.sub(r'>\s+<', '><', xml).strip()


def _flat_element(el):
    """Canonical Get-FormElementFlat: local name + attributes, then the XML of unnamed
    direct children (named ones are mapped separately), with dynamic-list tildes removed."""
    parts = [localname(el) + (" " + _attrs_text(el) if el.attrib else "")]
    for c in el:
        if not isinstance(c.tag, str) or localname(c) in FORM_IGNORED_TAGS:
            continue
        if c.get("name"):
            continue
        parts.append(_norm_el_xml(c))
    text = "|".join(parts)
    return re.sub(r'(<(?:\w*DataPath|Field)>)~', r'\1', text)


def _walk_flat(el, result):
    for c in el:
        if not isinstance(c.tag, str) or localname(c) in FORM_SKIP_CONTAINERS:
            continue
        nm = c.get("name")
        if nm:
            result[nm] = _flat_element(c)
        _walk_flat(c, result)


def _form_flat_map(text):
    """name -> canonical flat descriptor, plus the "(form properties)" bucket."""
    try:
        root = etree.fromstring(text.encode("utf-8"))
    except Exception:
        return {}
    form = next((c for c in root.iter() if localname(c) == "Form"), None)
    if form is None:
        return {}
    result, own = {}, []
    for c in form:
        if not isinstance(c.tag, str):
            continue
        ln = localname(c)
        if ln in ("AutoCommandBar", "ChildItems"):
            _walk_flat(c, result)
            continue
        if ln in FORM_SKIP_CONTAINERS:
            continue
        if ln in FORM_ATTRIBUTE_REF_PROPS:
            continue
        own.append(_norm_el_xml(c))
    result["(form properties)"] = "|".join(own)
    return result


def _form_part(text, tag):
    m = re.search(r'(?s)<' + tag + r'(?P<attrs>[^>]*)>(?P<body>.*?)</' + tag + r'>', text)
    return (m.group('attrs'), m.group('body')) if m else (None, None)


def compare_borrowed_form(ext_text, fresh_text):
    """Compare the extension form's BaseForm with a fresh render of the source form.

    Returns (status, notes, baseline_inner): status is None when nothing changed; the
    notes carry added/removed/changed and own-edit conflicts; baseline_inner is the
    fresh <BaseForm> body used by -Actualize to move the baseline only."""
    _, old_body = _form_part(ext_text, "BaseForm")
    fresh_attrs, fresh_body = _form_part(fresh_text, "BaseForm")
    if old_body is None or fresh_body is None:
        return None, [], None
    old = _form_flat_map("<Form>" + old_body + "</Form>")
    new = _form_flat_map("<Form>" + fresh_body + "</Form>")
    mine = _form_flat_map(ext_text)
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    changed = sorted(k for k in old if k in new and old[k] != new[k])
    if not (added or removed or changed):
        return None, [], None
    notes = []
    def fmt(items):
        head = ", ".join(items[:5])
        return head + (f", … ({len(items)})" if len(items) > 5 else "")
    if added:
        notes.append({"text": f"added in the source: {fmt(added)}", "applied": False})
    if removed:
        notes.append({"text": f"removed in the source: {fmt(removed)}", "applied": False})
    if changed:
        notes.append({"text": f"changed in the source: {fmt(changed)}", "applied": False})
    for key in changed + removed:
        if key not in mine or mine[key] == old.get(key):
            continue
        if key in new:
            notes.append({"text": f"conflict: {key} is edited by the extension and changed in "
                                  f"the source — at runtime the extension value wins, the "
                                  f"source change is lost", "applied": False})
        else:
            notes.append({"text": f"conflict: {key} is edited by the extension and removed in "
                                  f"the source — at runtime the extension edit is lost",
                          "applied": False})
    return "FORM CHANGED IN SOURCE", notes, fresh_body


QUALIFIER_ORDER = ("NumberQualifiers", "StringQualifiers", "DateQualifiers",
                   "BinaryDataQualifiers")
QUAL_KIND_BY_TYPE = {
    "Type|xs:string": "StringQualifiers",
    "Type|xs:decimal": "NumberQualifiers",
    "Type|xs:dateTime": "DateQualifiers",
    "Type|xs:base64Binary": "BinaryDataQualifiers",
}


def type_model(type_el):
    """(types, quals) exactly as Get-TypeModel: types are ``Local|inner`` for
    Type/TypeSet/TypeId, quals are every child whose local name ends with Qualifiers."""
    types, quals = [], {}
    if type_el is None:
        return types, quals
    for c in type_el:
        if not isinstance(c.tag, str):
            continue
        ln = localname(c)
        if ln in ("Type", "TypeSet", "TypeId"):
            types.append(ln + "|" + (c.text or "").strip())
        elif ln.endswith("Qualifiers"):
            quals[ln] = c
    return types, quals


def format_type_summary(model):
    """String(10), Number(10,2), Boolean, Date, CatalogRef.X — the canonical summary."""
    parts = []
    types, quals = model
    for t in types:
        local, _, value = t.partition("|")
        if t == "Type|xs:string":
            q = quals.get("StringQualifiers")
            parts.append(f"String({(q.findtext('{%s}Length' % V8_NS) or '').strip()})" if q is not None
                         else "String")
        elif t == "Type|xs:decimal":
            q = quals.get("NumberQualifiers")
            if q is not None:
                digits = (q.findtext(f"{{{V8_NS}}}Digits") or "").strip()
                frac = (q.findtext(f"{{{V8_NS}}}FractionDigits") or "").strip()
                parts.append(f"Number({digits},{frac})")
            else:
                parts.append("Number")
        elif t == "Type|xs:boolean":
            parts.append("Boolean")
        elif t == "Type|xs:dateTime":
            parts.append("Date")
        else:
            parts.append(re.sub(r'^\w+:', '', value))
    return ", ".join(parts)


def _type_model_matches(ext_types, src_types):
    """Qualified equality: the extension type list must be a subset after value match."""
    return all(t in src_types for t in ext_types)


def _qualifier_text(el):
    return _norm_el_xml(el)


def _rewrite_type_part(block, part_name, ext_types, src_types, ext_quals, src_quals,
                       eol, child_indent):
    """Reduce one composite part to the source types and append the source qualifiers."""
    m = re.search(r'(?s)<(?:[\w.-]+:)?' + part_name + r'\b[^>]*>(.*?)'
                  r'</(?:[\w.-]+:)?' + part_name + r'>', block)
    if not m:
        return block, False, ""
    inner = m.group(1)
    kept_keys = [t for t in ext_types if t in src_types]
    removed = [t.split("|", 1)[1] for t in ext_types if t not in src_types]
    need_kinds = {QUAL_KIND_BY_TYPE.get(t) for t in kept_keys}
    need_kinds.discard(None)
    # Canonical compares the qualifiers too: a qualifier that should exist must exist
    # and be byte-equal to the source one (a changed Length/Digits is an edit).
    quals_differ = False
    for kind in QUALIFIER_ORDER:
        has = kind in ext_quals
        need = kind in need_kinds and kind in src_quals
        if has != need:
            quals_differ = True
            break
        if has and _qualifier_text(ext_quals[kind]) != _qualifier_text(src_quals[kind]):
            quals_differ = True
            break
    if not removed and not quals_differ:
        return block, False, ""
    kept_xml = []
    if kept_keys:
        # Preserve the extension's own child elements whose "Local|inner" is kept.
        for cm in re.finditer(r'(?s)<(?:[\w.-]+:)?(Type|TypeSet|TypeId)\b[^>]*>.*?'
                              r'</(?:[\w.-]+:)?\1>', inner):
            local = cm.group(1)
            value = re.sub(r'(?s)^.*?>|</.*$', '', cm.group(0)).strip()
            if f"{local}|{value}" in kept_keys:
                kept_xml.append(re.sub(r'\s+xmlns(?::\w+)?="[^"]*"', '', cm.group(0)))
    if not kept_xml and not need_kinds:
        block = block[:m.start()] + block[m.end():]
        return block, True, f"{part_name}: removed (no types left in the source)"
    lines = list(kept_xml)
    for kind in QUALIFIER_ORDER:
        if kind in need_kinds and kind in src_quals:
            lines.append(re.sub(r'\s+xmlns(?::\w+)?="[^"]*"', '',
                                etree.tostring(src_quals[kind], encoding="unicode")))
    new_inner = eol + child_indent + (eol + child_indent).join(
        re.sub(r'>\s+<', '><', x) for x in lines) + eol + "\t"
    block = block[:m.start(1)] + new_inner + block[m.end(1):]
    note = ""
    if removed:
        note = f"{part_name}: removed {', '.join(removed)} (not in the source)"
    elif quals_differ:
        note = f"{part_name}: qualifiers refreshed from the source"
    return block, bool(removed or quals_differ), note


def plan_type_parts(type_block, ext_el, src_el, rename_map=None, shells=None):
    """Canonical Sync-TypePart.

    MultiState/ExtendedProperty parts (CheckValue/NotifyValue) reduce to the types the
    source still has **and take the source qualifiers** — NumberQualifiers,
    StringQualifiers, DateQualifiers, BinaryDataQualifiers — so a changed Length/Digits
    is applied, never stripped. ExtendValue is untouched; a new source type is not
    added. A single controlled Type is replaced as a whole."""
    notes = []
    props = ext_el.find(f"{{{MD_NS}}}Properties")
    src_props = src_el.find(f"{{{MD_NS}}}Properties")
    if props is None or src_props is None:
        return type_block, notes
    ext_type = props.find(f"{{{MD_NS}}}Type")
    src_type = src_props.find(f"{{{MD_NS}}}Type")
    if ext_type is None or src_type is None:
        return type_block, notes
    rename_map = rename_map or {}

    def conv(value):
        for old, new in rename_map.items():
            value = re.sub(r'(?<![\w.])(' + re.escape(old) + r')(?![\w\u0400-\u04FF])',
                           new, value)
        return value

    src_types, src_quals = type_model(src_type)
    src_types = [t.split("|", 1)[0] + "|" + conv(t.split("|", 1)[1]) for t in src_types]
    ext_types, ext_quals = type_model(ext_type)
    ext_types = [t.split("|", 1)[0] + "|" + conv(t.split("|", 1)[1]) for t in ext_types]
    states = element_property_states(ext_el)
    is_multi = states.get("Type") == "MultiState" or \
        "ExtendedProperty" in " ".join(ext_type.attrib.values())
    part_names = [localname(c) for c in ext_type if isinstance(c.tag, str)]
    if is_multi and ({"CheckValue", "NotifyValue"} & set(part_names)):
        m = re.search(r'(?s)<Type\b[^>]*>.*?</Type>', type_block)
        if not m:
            return type_block, notes
        block = type_block
        changed_any = False
        for part_name in ("CheckValue", "NotifyValue"):
            if part_name not in part_names:
                continue
            pm = re.search(r'(?s)<(?:[\w.-]+:)?' + part_name + r'\b[^>]*>(.*?)'
                           r'</(?:[\w.-]+:)?' + part_name + r'>', block)
            if not pm:
                continue
            part_el = next((c for c in ext_type if isinstance(c.tag, str)
                            and localname(c) == part_name), None)
            part_types, _ = type_model(part_el)
            part_types = [t.split("|", 1)[0] + "|" + conv(t.split("|", 1)[1])
                          for t in part_types]
            # Canonical: every part is compared with ONE model built from the whole
            # source <Type> (Get-TypeModel reads its direct children only).
            part_src_types, part_src_quals = src_types, src_quals
            eol = "\r\n" if "\r\n" in block else "\n"
            indent = "\t\t\t\t"
            _part_types_ext, part_ext_quals = type_model(part_el)
            new_block, changed, note = _rewrite_type_part(
                block, part_name, part_types, part_src_types, part_ext_quals,
                part_src_quals, eol, indent)
            block = new_block
            if changed:
                changed_any = True
            if note:
                notes.append({"text": note, "applied": True})
        if changed_any or notes:
            return block, notes
        return type_block, notes
    # Single controlled Type: the source value replaces it (renames aside).
    if _norm_el_xml(ext_type) != _norm_el_xml(src_type):
        m = re.search(r'(?s)<Type\b[^>]*>.*?</Type>', type_block)
        if m:
            type_block = (type_block[:m.start()] + _norm_el_xml(src_type)
                          + type_block[m.end():])
            notes.append({"text": f"Type: {format_type_summary((ext_types, ext_quals))} -> "
                                  f"{format_type_summary((src_types, src_quals))}",
                          "applied": True})
            # New reference types have to exist in the extension as shells (canonical
            # ctx.Shells.Add): the platform rejects an unknown type name below 8.3.25.
            if shells is not None:
                for m2 in re.finditer(r'(?<![\w.])(?:cfg:)?(\w+Ref)\.(\w+)',
                                      _norm_el_xml(src_type)):
                    kind, name = m2.group(1)[:-3], m2.group(2)
                    if kind in CHILD_TYPE_DIR_MAP:
                        shells.append((kind, name))
    return type_block, notes


def form_rename_refs(ext_dir, ref_prefix, old_name, new_name):
    """Plan the extension-wide reference rename (canonical Rename-SubObjectRefs):
    every *.xml except Configuration.xml, boundary-safe regex, each file must parse as
    XML before it is queued, and every path is confined to the extension."""
    pattern = re.compile(r'(?<![\w.])(' + re.escape(ref_prefix + "." + old_name)
                         + r')(?![\w\u0400-\u04FF])')
    planned = []
    def _walk_error(exc):
        print(f"Cannot read a directory: {exc} — nothing changed", file=sys.stderr)
        sys.exit(1)

    for dirpath, _dirs, files in os.walk(ext_dir, onerror=_walk_error):
        for name in files:
            if not name.lower().endswith(".xml"):
                continue
            path = os.path.join(dirpath, name)
            if os.path.realpath(path) == os.path.realpath(
                    os.path.join(ext_dir, "Configuration.xml")):
                continue
            ensure_within(ext_dir, path, "Renamed reference file")
            try:
                with open(path, encoding="utf-8-sig", newline="") as fh:
                    text = fh.read()
            except OSError as exc:
                print(f"Cannot read {path}: {exc} — nothing changed", file=sys.stderr)
                sys.exit(1)
            if not pattern.search(text):
                continue
            try:
                etree.fromstring(text.encode("utf-8"))
            except Exception as exc:
                print(f"{path} is not valid XML: {exc} — nothing changed", file=sys.stderr)
                sys.exit(1)
            planned.append((path, pattern.sub(ref_prefix + "." + new_name, text)))
    return planned


def find_name_mentions(ext_dir, names):
    """Read-only leftover mentions: *.bsl files and <QueryText>/<query> bodies only."""
    found = {}
    if not names:
        return found
    alt = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    regex = re.compile(r'(?<![\w\u0400-\u04FF])(?:' + alt + r')(?![\w\u0400-\u04FF])',
                       re.IGNORECASE)
    for dirpath, _dirs, files in os.walk(ext_dir):
        for name in files:
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, ext_dir).replace(os.sep, "/")
            if name.lower().endswith(".bsl"):
                try:
                    with open(path, encoding="utf-8-sig", errors="replace") as fh:
                        text = fh.read()
                except OSError:
                    continue
                for m in regex.finditer(text):
                    line = text[:m.start()].count("\n") + 1
                    found.setdefault(m.group(0), []).append(f"{rel}:{line}")
            elif name.lower().endswith(".xml"):
                try:
                    with open(path, encoding="utf-8-sig", errors="replace") as fh:
                        text = fh.read()
                except OSError:
                    continue
                for q in re.finditer(r'(?s)<(QueryText|query)>(.*?)</\1>', text):
                    for m in regex.finditer(q.group(2)):
                        line = text[:q.start(2) + m.start()].count("\n") + 1
                        found.setdefault(m.group(0), []).append(f"{rel}:{line}")
                        break
    return found


def type_ref_prefixes(type_name):
    """All reference prefixes of a kind: the kind itself, its tabular-section types and
    the generated type prefixes (canonical Get-TypeRefPrefixes)."""
    prefixes = [type_name, f"{type_name}TabularSection", f"{type_name}TabularSectionRow"]
    for gt in GENERATED_TYPES.get(type_name, ()):
        if gt["prefix"] not in prefixes:
            prefixes.append(gt["prefix"])
    return sorted(prefixes, key=len, reverse=True)


def _planned_ref_files(ext_dir, pattern):
    """Every *.xml except Configuration.xml where *pattern* matches, validated and
    confined before any write."""
    planned = []
    def _walk_error(exc):
        print(f"Cannot read a directory: {exc} — nothing changed", file=sys.stderr)
        sys.exit(1)

    for dirpath, _dirs, files in os.walk(ext_dir, onerror=_walk_error):
        for name in files:
            if not name.lower().endswith(".xml"):
                continue
            path = os.path.join(dirpath, name)
            if os.path.realpath(path) == os.path.realpath(
                    os.path.join(ext_dir, "Configuration.xml")):
                continue
            ensure_within(ext_dir, path, "Renamed reference file")
            try:
                with open(path, encoding="utf-8-sig", newline="") as fh:
                    text = fh.read()
            except OSError as exc:
                print(f"Cannot read {path}: {exc} — nothing changed", file=sys.stderr)
                sys.exit(1)
            # The whole extension is validated before a rename touches anything: a
            # malformed unrelated XML must not be discovered after the first write.
            try:
                etree.fromstring(text.encode("utf-8"))
            except Exception as exc:
                print(f"{path} is not valid XML: {exc} — nothing changed", file=sys.stderr)
                sys.exit(1)
            if not pattern.search(text):
                continue
            planned.append([path, text])
    return planned


def plan_object_refs(ext_dir, type_name, old, new):
    prefixes = type_ref_prefixes(type_name)
    alt = "|".join(re.escape(p) for p in prefixes)
    pattern = re.compile(r'(?<![\w.])((?:' + alt + r')\.)' + re.escape(old)
                         + r'(?![\w\u0400-\u04FF])')
    return [(path, pattern.sub(lambda m: m.group(1) + new, text))
            for path, text in _planned_ref_files(ext_dir, pattern)]


def rename_object_refs(ext_dir, type_name, old, new):
    """References <prefix>.Old -> <prefix>.New for every generated prefix (canonical
    Move-BorrowedObjectName)."""
    prefixes = type_ref_prefixes(type_name)
    alt = "|".join(re.escape(p) for p in prefixes)
    pattern = re.compile(r'(?<![\w.])((?:' + alt + r')\.)' + re.escape(old)
                         + r'(?![\w\u0400-\u04FF])')
    planned = _planned_ref_files(ext_dir, pattern)
    for path, text in planned:
        write_or_die(path, pattern.sub(lambda m: m.group(1) + new, text))
    return len(planned)


def plan_subobject_refs(ext_dir, ref_path, mapping):
    """Pure plan of MDObjectRef replacements: [(path, new_text)]."""
    pattern = re.compile(r'(?<![\w.])(' + re.escape(ref_path + ".") + r')('
                         + "|".join(re.escape(o) for o in sorted(mapping, key=len,
                                                                 reverse=True))
                         + r')(?![\w\u0400-\u04FF])')
    return [(path, pattern.sub(lambda m: m.group(1) + mapping[m.group(2)], text))
            for path, text in _planned_ref_files(ext_dir, pattern)]


def rename_subobject_refs(ext_dir, ref_path, mapping):
    planned = plan_subobject_refs(ext_dir, ref_path, mapping)
    for path, new_text in planned:
        write_or_die(path, new_text)
    return len(planned)


def read_text_file(path):
    try:
        with open(path, encoding="utf-8-sig", newline="") as fh:
            return fh.read()
    except OSError as exc:
        print(f"Cannot read {path}: {exc} — nothing changed", file=sys.stderr)
        sys.exit(1)


def apply_data_path_rename(text, type_name, obj_name, form_prefix, mapping):
    """Pure: rename main-attribute data paths in *text*."""
    m = re.search(r'<Attribute name="([^"]+)"[^>]*>(?:(?!</Attribute>).)*?'
                  r'<MainAttribute>true</MainAttribute>', text, re.S)
    if not m:
        return text
    pre = re.escape(m.group(1) + form_prefix + ".")
    alt = "|".join(re.escape(o) for o in sorted(mapping, key=len, reverse=True))
    pattern = re.compile(r'(<(?:\w*DataPath|Field)>~?' + pre + r')(' + alt + r')(?=[.<])')
    return pattern.sub(lambda mm: mm.group(1) + mapping[mm.group(2)], text)


def plan_form_data_paths(ext_dir, type_name, obj_name, form_prefix, mapping):
    """Pure plan of the form data-path renames: [(path, new_text)] — nothing written."""
    forms_dir = os.path.join(ext_dir, CHILD_TYPE_DIR_MAP[type_name], obj_name, "Forms")
    planned = []
    if not os.path.isdir(forms_dir):
        return planned
    alt = "|".join(re.escape(o) for o in sorted(mapping, key=len, reverse=True))
    for dirpath, _dirs, files in os.walk(forms_dir):
        if "Form.xml" not in files:
            continue
        form_file = os.path.join(dirpath, "Form.xml")
        ensure_within(ext_dir, form_file, "Renamed form data path file")
        try:
            with open(form_file, encoding="utf-8-sig", newline="") as fh:
                text = fh.read()
        except OSError as exc:
            print(f"Cannot read {form_file}: {exc} — nothing changed", file=sys.stderr)
            sys.exit(1)
        m = re.search(r'<Attribute name="([^"]+)"[^>]*>(?:(?!</Attribute>).)*?'
                      r'<MainAttribute>true</MainAttribute>', text, re.S)
        if not m:
            continue
        pre = re.escape(m.group(1) + form_prefix + ".")
        pattern = re.compile(r'(<(?:\w*DataPath|Field)>~?' + pre + r')(' + alt + r')(?=[.<])')
        if not pattern.search(text):
            continue
        new_text = pattern.sub(lambda mm: mm.group(1) + mapping[mm.group(2)], text)
        try:
            etree.fromstring(new_text.encode("utf-8"))
        except Exception as exc:
            print(f"{form_file} would not be valid XML: {exc} — nothing changed",
                  file=sys.stderr)
            sys.exit(1)
        planned.append((form_file, new_text))
    return planned


def rename_form_data_paths(ext_dir, type_name, obj_name, form_prefix, mapping):
    planned = plan_form_data_paths(ext_dir, type_name, obj_name, form_prefix, mapping)
    for path, new_text in planned:
        write_or_die(path, new_text)
    return len(planned)


def split_borrow_item(item):
    """Canonical Split-BorrowItem (3638-3703). Returns a dict with TypeName/ObjName/
    FormName/SubKind/SubName/ColName or {"Error": ...}. Kind names accept the Russian
    synonyms and are matched case-sensitively (PS -ceq)."""
    fmt_hint = ("expected 'Type.Name', 'Type.Name.Form.FormName', "
                "'Type.Name.<Kind>.<SubName>' or "
                "'Type.Name.TabularSection.<TS>.Attribute.<Attribute>'")
    dot = item.find(".")
    if dot < 1:
        return {"Error": f"Invalid format '{item}', {fmt_hint}"}
    type_name = item[:dot]
    type_name = SYNONYM_MAP.get(type_name, type_name)
    if type_name not in CHILD_TYPE_DIR_MAP:
        return {"Error": f"Unknown type '{type_name}'"}
    remainder = item[dot + 1:]
    segs = remainder.split(".")
    if "" in segs:
        return {"Error": f"Invalid format '{item}', {fmt_hint}"}
    # Nested subsystem: Subsystem.A.Subsystem.B (canonical) or Subsystem.A.B (shorthand).
    if type_name == SUBSYSTEM_MARKER:
        chain = get_subsystem_chain(type_name, segs)
        if chain:
            return {"TypeName": type_name, "ObjName": chain[-1], "FormName": None,
                    "SubKind": None, "SubName": None, "ColName": None, "Error": None,
                    "Hierarchy": chain, "IsNestedSubsystem": True}
    for si in (1, 3):
        if len(segs) > si and segs[si] in SUB_KIND_SYNONYMS:
            segs[si] = SUB_KIND_SYNONYMS[segs[si]]
    obj_name = segs[0]
    form_name = sub_kind = sub_name = col_name = None
    if len(segs) == 1:
        pass
    elif len(segs) == 3 and segs[1] == "Form":
        form_name = segs[2]
    elif len(segs) == 3 and segs[1] in SUB_OBJECT_KINDS:
        sub_kind, sub_name = segs[1], segs[2]
    elif len(segs) == 5 and segs[1] == "TabularSection" and segs[3] == "Attribute":
        sub_kind, sub_name, col_name = "TabularSection", segs[2], segs[4]
    elif len(segs) == 3:
        return {"Error": f"Unsupported child object kind '{segs[1]}' in '{item}': expected "
                         f"Form, {', '.join(SUB_OBJECT_KINDS)}"}
    else:
        return {"Error": f"Invalid format '{item}', {fmt_hint}"}
    if sub_kind:
        order = OBJECT_CHILD_ORDER.get(type_name)
        if not order or sub_kind not in order:
            return {"Error": f"{type_name} has no child objects of kind {sub_kind} "
                             f"('{item}')"}
    if type_name == "CommonForm":
        if len(segs) != 1:
            return {"Error": f"Invalid format '{item}': общая форма задаётся как "
                             f"'CommonForm.Имя'"}
        form_name = obj_name
    return {"TypeName": type_name, "ObjName": obj_name, "FormName": form_name,
            "SubKind": sub_kind, "SubName": sub_name, "ColName": col_name, "Error": None,
            "Hierarchy": None, "IsNestedSubsystem": False}


def test_form_unedited(text):
    """Canonical Test-FormUnedited: the form's own part equals its BaseForm (no extension
    edits) — ignored binding tags and attribute-reference properties are not compared."""
    try:
        root = etree.fromstring(text.encode("utf-8"))
    except Exception:
        return False
    form = next((c for c in root.iter() if localname(c) == "Form"), None)
    if form is None:
        return False
    base = next((c for c in form if isinstance(c.tag, str) and localname(c) == "BaseForm"), None)
    if base is None:
        return False

    def flat(el):
        # Canonical 5058-5062: every child counts (Events, Attributes, CommandInterface
        # included); only <BaseForm> is excluded from the form side.
        return "|".join(_norm_el_xml(c) for c in el if isinstance(c.tag, str))

    main_children = "|".join(_norm_el_xml(c) for c in form
                             if isinstance(c.tag, str) and localname(c) != "BaseForm")
    base_children = "|".join(_norm_el_xml(c) for c in base if isinstance(c.tag, str))
    return main_children == base_children


def plan_object_renames(ext_dir, cfg_dir, child_objs, type_dir_map):
    """Batch plan of adopted-object renames: {type: {old: new}}. Every target is checked
    before any move; a target occupied by an object that is NOT itself renamed refuses
    the batch (canonical swap A<->B is allowed and routed through temp names)."""
    wanted = {}
    for child in list(child_objs):
        if not isinstance(child.tag, str) or localname(child) not in type_dir_map:
            continue
        kind = localname(child)
        name = (child.text or "").strip()
        if not name:
            continue
        ext_file = os.path.join(ext_dir, type_dir_map[kind], f"{name}.xml")
        if not os.path.isfile(ext_file):
            continue
        try:
            el = next((c for c in etree.parse(ext_file).getroot()
                       if isinstance(c.tag, str)), None)
        except Exception:
            continue
        link = el.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}ExtendedConfigurationObject") \
            if el is not None else None
        uuid = (link.text or "").strip().lower() if link is not None else ""
        if not uuid:
            continue
        src_dir = os.path.join(cfg_dir, type_dir_map[kind])
        if not os.path.isdir(src_dir):
            continue
        try:
            src_names = sorted(os.listdir(src_dir))
        except OSError as exc:
            print(f"Cannot read the source directory {src_dir}: {exc} — nothing changed",
                  file=sys.stderr)
            sys.exit(1)
        for src_name in src_names:
            if not src_name.lower().endswith(".xml"):
                continue
            try:
                sel = etree.parse(os.path.join(src_dir, src_name)).getroot()[0]
            except Exception:
                continue
            if (sel.get("uuid") or "").lower() == uuid:
                src_name_str = (sel.findtext(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Name")
                                or src_name[:-4]).strip()
                if src_name_str != name:
                    wanted.setdefault(kind, {})[name] = src_name_str
                break
    # Collision check: a target owned by an object that is not part of the batch.
    for kind, mapping in wanted.items():
        dir_path = os.path.join(ext_dir, type_dir_map[kind])
        for old, new in mapping.items():
            target = os.path.join(dir_path, f"{new}.xml")
            if old == new:
                continue
            if os.path.exists(target) and new not in mapping:
                return None, (f"cannot rename: {kind}.{new} already exists in the extension "
                              f"and is not part of this rename batch — nothing changed")
    return wanted, None


def apply_object_renames(ext_dir, child_objs, wanted, type_dir_map):
    """Execute the planned renames through private staging directories (mkdtemp: unique
    and exclusive inside the source directory), so a simultaneous mapping A<->B does not
    collapse. Every target, source and reference file is validated BEFORE anything is
    created or moved: a refusal leaves no artifacts. The fixed names inside the private
    directory cannot clash with the tree; only our own empty container is removed."""
    for kind, mapping in wanted.items():
        dir_path = os.path.join(ext_dir, type_dir_map[kind])
        prefixes = type_ref_prefixes(kind)
        alt = "|".join(re.escape(o) for o in sorted(mapping, key=len, reverse=True))
        pat = re.compile(r'(?<![\w.])((?:' + "|".join(re.escape(p) for p in prefixes)
                         + r')\.)(' + alt + r')(?![\w\u0400-\u04FF])')
        old_files = {os.path.join(dir_path, f"{old}.xml") for old in mapping
                     if old != mapping[old]}
        ref_plans = [(path, pat.sub(lambda m: m.group(1) + mapping[m.group(2)], text))
                     for path, text in _planned_ref_files(ext_dir, pat)
                     if path not in old_files]
        # ---- phase 1: validate every move of this kind, create nothing ----
        plan = []
        for old, new in mapping.items():
            if old == new:
                continue
            target = os.path.join(dir_path, f"{new}.xml")
            target_dir = os.path.join(dir_path, new)
            old_file = os.path.join(dir_path, f"{old}.xml")
            old_dir = os.path.join(dir_path, old)
            ensure_within(ext_dir, target, "Renamed object file")
            ensure_within(ext_dir, target_dir, "Renamed object directory")
            if os.path.isdir(target) or (os.path.exists(target_dir)
                                         and not os.path.isdir(target_dir)):
                print(f"Rename target {target_dir} has an unexpected type — nothing changed",
                      file=sys.stderr)
                sys.exit(1)
            if os.path.exists(old_dir) and not os.path.isdir(old_dir):
                print(f"Source {old_dir} is not a directory — nothing changed",
                      file=sys.stderr)
                sys.exit(1)
            if not os.path.isfile(old_file):
                print(f"Source {old_file} is not a file — nothing changed", file=sys.stderr)
                sys.exit(1)
            plan.append((old, new, old_file, old_dir, target, target_dir))
        # ---- phase 2: stage every move into its own private directory ----
        moves = []
        for old, new, old_file, old_dir, target, target_dir in plan:
            try:
                stage_dir = tempfile.mkdtemp(prefix=".cfe-borrow-ren-", dir=dir_path)
            except OSError as exc:
                _cleanup_stages(moves)
                print(f"Cannot create a staging directory in {dir_path}: {exc} — nothing "
                      f"changed", file=sys.stderr)
                sys.exit(1)
            tmp_file = os.path.join(stage_dir, "descriptor.xml")
            tmp_dir = os.path.join(stage_dir, "body")
            try:
                os.replace(old_file, tmp_file)
                if os.path.isdir(old_dir):
                    os.replace(old_dir, tmp_dir)
            except OSError as exc:
                _cleanup_stages(moves + [(tmp_file, tmp_dir, target, target_dir, stage_dir)])
                print(f"Cannot stage {kind}.{old}: {exc} — PARTIAL: renames already staged",
                      file=sys.stderr)
                sys.exit(1)
            moves.append((tmp_file, tmp_dir, target, target_dir, stage_dir))
        # ---- phase 3: move out and drop only our own empty container ----
        for tmp_file, tmp_dir, target, target_dir, stage_dir in moves:
            try:
                os.replace(tmp_file, target)
                if os.path.isdir(tmp_dir):
                    os.replace(tmp_dir, target_dir)
                try:
                    os.rmdir(stage_dir)
                except OSError:
                    pass
            except OSError as exc:
                print(f"Cannot finish a rename: {exc} — PARTIAL: staged files remain in "
                      f"{stage_dir}", file=sys.stderr)
                sys.exit(1)
        # Name and GeneratedType inside each renamed descriptor + ChildObjects text.
        for old, new, *rest in plan:
            path = os.path.join(dir_path, f"{new}.xml")
            text = read_text_file(path)
            text = re.sub(r'(<Name>)' + re.escape(old) + r'(</Name>)',
                          r'\g<1>' + new + r'\g<2>', text, count=1)
            for pref in prefixes:
                text = text.replace(f'name="{pref}.{old}"', f'name="{pref}.{new}"')
            try:
                etree.fromstring(text.encode("utf-8"))
            except Exception as exc:
                print(f"Renamed {kind}.{new} would not be valid XML: {exc}", file=sys.stderr)
                sys.exit(1)
            write_or_die(path, text)
            for child in child_objs:
                if isinstance(child.tag, str) and localname(child) == kind \
                        and (child.text or "").strip() == old:
                    child.text = new
        for path, new_text in ref_plans:
            write_or_die(path, new_text)
    return True


def _cleanup_stages(moves):
    """Remove only the private containers we created, never anything else."""
    for tmp_file, tmp_dir, *_rest in moves:
        stage = os.path.dirname(tmp_file)
        try:
            if os.path.isfile(tmp_file):
                os.unlink(tmp_file)
            if os.path.isdir(tmp_dir):
                shutil.rmtree(tmp_dir)
            os.rmdir(stage)
        except OSError:
            pass


def get_main_attribute_info(form_el):
    attrs = None
    for c in form_el:
        if isinstance(c.tag, str) and localname(c) == 'Attributes':
            attrs = c
            break
    if attrs is None:
        return None
    for a in attrs:
        if not isinstance(a.tag, str) or localname(a) != 'Attribute':
            continue
        main = a.find('d:MainAttribute', {'d': 'http://v8.1c.ru/8.3/xcf/logform'})
        if main is None:
            for x in a:
                if localname(x) == 'MainAttribute' and (x.text or '').strip() == 'true':
                    main = x
                    break
        if main is None:
            continue
        xml = etree.tostring(a, encoding='unicode')
        xml = re.sub(r'\s+xmlns(?::\w+)?="[^"]*"', '', xml)
        xml = re.sub(r'^(<Attribute\s[^>]*?)id="[^"]*"', r'\1id="1000001"', xml)
        return {'name': a.get('name'), 'xml': xml}
    return None


# --- Local: form link engine (PS v1.63) ---
LINK_CURRENT_DATA = '02023637-7868-4a5f-8576-835a76e0c9ba'
LINK_ADD_COLUMN = '5bdad865-f2c5-434b-8041-ba4aad3b6687'
STD_FIELD_CODES = {
    'Catalog': {'Code': -2, 'Description': -3, 'Parent': -4, 'Owner': -5, 'IsFolder': -6,
                'DeletionMark': -7, 'Ref': -8, 'DataVersion': -9, 'Predefined': -10,
                'PredefinedDataName': -13},
    'Document': {'Number': -2, 'Date': -3, 'DeletionMark': -4, 'Ref': -5, 'DataVersion': -6,
                 'Posted': -7, 'RegisterRecords': -8},
    'ChartOfCharacteristicTypes': {'Ref': -2, 'DataVersion': -3, 'DeletionMark': -4,
                                   'Predefined': -5, 'Parent': -6, 'IsFolder': -7, 'Code': -8,
                                   'Description': -9, 'ValueType': -11, 'PredefinedDataName': -14},
    'ChartOfAccounts': {'Ref': -2, 'DataVersion': -3, 'DeletionMark': -4, 'Predefined': -5,
                        'Parent': -6, 'Code': -7, 'Description': -8, 'Type': -10,
                        'OffBalance': -11, 'ExtDimensionTypes': -12, 'Order': -17,
                        'PredefinedDataName': -28},
    'ChartOfCalculationTypes': {'Code': -2, 'Description': -3, 'ActionPeriodIsBasic': -4,
                                'DeletionMark': -5, 'Ref': -6, 'DataVersion': -7,
                                'Predefined': -8, 'PredefinedDataName': -11,
                                'DisplacingCalculationTypes': -20,
                                'LeadingCalculationTypes': -30},
    'ExchangePlan': {'Code': -2, 'Description': -3, 'DeletionMark': -4, 'Ref': -6,
                     'DataVersion': -7, 'SentNo': -9, 'ReceivedNo': -10, 'ThisNode': -13,
                     'ExchangeDate': -14},
    'BusinessProcess': {'Number': -2, 'Date': -3, 'DeletionMark': -4, 'Ref': -5,
                        'DataVersion': -6, 'Completed': -7, 'HeadTask': -8, 'Started': -9},
    'Task': {'Number': -2, 'Date': -3, 'DeletionMark': -4, 'Ref': -5, 'DataVersion': -6,
             'BusinessProcess': -7, 'RoutePoint': -8, 'Description': -9, 'Executed': -10},
    'InformationRegisterRecord': {'Period': -2, 'Recorder': -3, 'LineNumber': -4, 'Active': -5},
    'AccumulationRegisterRow': {'Period': -2, 'Recorder': -3, 'LineNumber': -4, 'Active': -5,
                                'RecordType': -9, 'SecondPeriod': -10, 'MinutePeriod': -11,
                                'HourPeriod': -12, 'DayPeriod': -13, 'WeekPeriod': -14,
                                'TenDaysPeriod': -15},
    'TabularSectionRow': {'LineNumber': -2},
}
MAIN_ATTR_KINDS = {
    'CatalogObject': 'Catalog', 'DocumentObject': 'Document',
    'ChartOfCharacteristicTypesObject': 'ChartOfCharacteristicTypes',
    'ChartOfAccountsObject': 'ChartOfAccounts',
    'ChartOfCalculationTypesObject': 'ChartOfCalculationTypes',
    'ExchangePlanObject': 'ExchangePlan', 'BusinessProcessObject': 'BusinessProcess',
    'TaskObject': 'Task', 'InformationRegisterRecordManager': 'InformationRegisterRecord',
    'AccumulationRegisterRecordSet': 'AccumulationRegisterRow', 'ConstantsSet': 'ConstantsSet',
}


# A common form has no owner object: the owner is derived from the type of its main
# attribute (<Kind>Object.Name / <Kind>RecordManager.Name), a DynamicList's MainTable,
# or ConstantsSet (constants by the form's paths). A primitive type, a name-less type
# (ReportObject — any report) or a list without MainTable has no owner.
COMMON_FORM_OWNER_KINDS = {
    "CatalogObject": "Catalog", "DocumentObject": "Document",
    "DataProcessorObject": "DataProcessor", "ReportObject": "Report",
    "ChartOfCharacteristicTypesObject": "ChartOfCharacteristicTypes",
    "ChartOfAccountsObject": "ChartOfAccounts",
    "ChartOfCalculationTypesObject": "ChartOfCalculationTypes",
    "ExchangePlanObject": "ExchangePlan", "BusinessProcessObject": "BusinessProcess",
    "TaskObject": "Task",
    "InformationRegisterRecordManager": "InformationRegister",
    "InformationRegisterRecordSet": "InformationRegister",
    "AccumulationRegisterRecordSet": "AccumulationRegister",
}


def resolve_common_form_owner(form_el):
    attrs = next((c for c in form_el if isinstance(c.tag, str) and localname(c) == "Attributes"), None)
    if attrs is None:
        return None
    for a in attrs:
        if not isinstance(a.tag, str) or localname(a) != "Attribute":
            continue
        is_main = any(localname(x) == "MainAttribute" and (x.text or "").strip() == "true"
                      for x in a.iter())
        if not is_main:
            continue
        type_text = ""
        for t in a.iter():
            if localname(t) == "Type" and (t.text or "").strip():
                type_text = (t.text or "").strip()
                break
        if type_text == "cfg:ConstantsSet":
            return {"kind": "Constants", "main_name": a.get("name")}
        m = re.match(r'^cfg:(\w+)\.(\w+)$', type_text)
        if m and m.group(1) in COMMON_FORM_OWNER_KINDS:
            return {"kind": "Object", "type_name": COMMON_FORM_OWNER_KINDS[m.group(1)],
                    "obj_name": m.group(2), "by_type": True}
        if type_text == "cfg:DynamicList":
            for mt in a.iter():
                if localname(mt) != "MainTable":
                    continue
                mtm = re.match(r'^(\w+)\.(\w+)$', (mt.text or "").strip())
                if mtm and mtm.group(1) in CHILD_TYPE_DIR_MAP:
                    return {"kind": "Object", "type_name": mtm.group(1),
                            "obj_name": mtm.group(2)}
            return None
    return None


def build_link_context(form_el, main_name, main_borrowed, borrowed_names, attr_uuids):
    form_attr_ids, cols, add_cols, tables = {}, {}, {}, {}
    attrs = next((c for c in form_el if isinstance(c.tag, str) and localname(c) == 'Attributes'), None)
    kind = None
    if attrs is not None:
        for a in attrs:
            if not isinstance(a.tag, str) or localname(a) != 'Attribute':
                continue
            nm, aid = a.get('name'), a.get('id')
            if nm and aid:
                form_attr_ids[nm] = aid
            for c in a:
                if localname(c) != 'Columns':
                    continue
                for col in c:
                    if localname(col) == 'Column':
                        cols[f"{nm}.{col.get('name')}"] = col.get('id')
                    elif localname(col) == 'AdditionalColumns':
                        tbl = col.get('table') or ''
                        for ac in col:
                            if localname(ac) == 'Column':
                                add_cols[f"{tbl}.{ac.get('name')}"] = ac.get('id')
            if main_name and nm == main_name:
                for t in a.iter():
                    if localname(t) == 'Type' and (t.text or '').strip():
                        m = re.match(r'^(?:\w+:)?(\w+)(?:\.|$)', (t.text or '').strip())
                        if m and m.group(1) in MAIN_ATTR_KINDS:
                            kind = MAIN_ATTR_KINDS[m.group(1)]
                        break
    items = next((c for c in form_el if isinstance(c.tag, str) and localname(c) == 'ChildItems'), None)
    if items is not None:
        for t in items.iter():
            if localname(t) != 'Table':
                continue
            dp = next((x for x in t if localname(x) == 'DataPath'), None)
            if dp is not None and (dp.text or '').strip():
                tables[t.get('name')] = {'id': t.get('id'),
                                         'path': (dp.text or '').strip()}
    return {'main_name': main_name, 'main_id': form_attr_ids.get(main_name, '1'),
            'main_borrowed': main_borrowed, 'main_kind': kind,
            'borrowed_names': borrowed_names, 'attr_uuids': attr_uuids,
            'form_attr_ids': form_attr_ids, 'form_attr_cols': cols,
            'add_cols': add_cols, 'tables': tables}


def resolve_link_data_path(path, ctx):
    if re.match(r'^-?\d', path or ''):
        return path
    main = ctx['main_name']
    m = re.match(r'^Items\.([^.]+)\.CurrentData\.([^.]+)$', path)
    if m:
        tbl = ctx['tables'].get(m.group(1))
        field = m.group(2)
        if not tbl:
            return None
        tp = tbl['path']
        prefix = f"{tbl['id']}:{LINK_CURRENT_DATA}"
        if main and (tp == main or tp.startswith(main + '.')):
            if ctx['main_borrowed']:
                return path
            if tp == main:
                if ctx['main_kind'] != 'AccumulationRegisterRow':
                    return None
                if field in ctx['attr_uuids']:
                    return f"{prefix}/0:{ctx['attr_uuids'][field]}"
                code = STD_FIELD_CODES['AccumulationRegisterRow'].get(field)
                return f'{prefix}/{code}' if code else None
            ts = tp[len(main) + 1:]
            if '.' in ts:
                return None
            key = f'{ts}.{field}'
            if key in ctx['attr_uuids']:
                return f"{prefix}/0:{ctx['attr_uuids'][key]}"
            if f'{tp}.{field}' in ctx['add_cols']:
                return f"{prefix}/{ctx['add_cols'][f'{tp}.{field}']}:{LINK_ADD_COLUMN}"
            code = STD_FIELD_CODES['TabularSectionRow'].get(field)
            return f'{prefix}/{code}' if code else None
        if tp in ctx['form_attr_ids'] and f'{tp}.{field}' in ctx['form_attr_cols']:
            return f"{prefix}/{ctx['form_attr_cols'][f'{tp}.{field}']}"
        return None
    if main and path.startswith(main + '.'):
        rest = path[len(main) + 1:]
        if ctx['main_borrowed']:
            borrowed = ctx['borrowed_names'] is None or rest.split('.')[0] in ctx['borrowed_names']
            if borrowed and rest in ctx['attr_uuids']:
                return path
            return ctx['main_id']
        if ctx['main_kind'] == 'ConstantsSet':
            return None
        segs = rest.split('.')
        if len(segs) == 1:
            if rest in ctx['attr_uuids']:
                return f"{ctx['main_id']}/0:{ctx['attr_uuids'][rest]}"
            codes = STD_FIELD_CODES.get(ctx['main_kind'] or '')
            if codes and rest in codes:
                return f"{ctx['main_id']}/{codes[rest]}"
            return None
        if len(segs) == 2 and segs[0] in ctx['attr_uuids'] and rest in ctx['attr_uuids']:
            return (f"{ctx['main_id']}/0:{ctx['attr_uuids'][segs[0]]}"
                    f"/0:{ctx['attr_uuids'][rest]}")
        return None
    segs = path.split('.')
    if segs and segs[0] in ctx['form_attr_ids']:
        aid = ctx['form_attr_ids'][segs[0]]
        if len(segs) == 1:
            return aid
        if len(segs) == 2 and path in ctx['form_attr_cols']:
            return f"{aid}/{ctx['form_attr_cols'][path]}"
        return None
    # An Items.* path that is not the platform's current-row grammar is the
    # human-readable form the loader rejects: the .ps1 drops such a TypeLink.
    if segs and segs[0] == 'Items':
        return None
    return None


def rewrite_link_blocks(xml, pattern, ctx, dropped=None):
    def repl(m):
        link = m.group(0)
        dm = re.search(r'<xr:DataPath[^>]*>([^<]+)</xr:DataPath>', link)
        if not dm:
            return link
        path = dm.group(1)
        resolved = resolve_link_data_path(path, ctx)
        if resolved is None:
            if dropped is not None:
                dropped.append(path)
            return ''
        if resolved == path:
            return link
        return link[:dm.start(1)] + resolved + link[dm.end(1):]
    return re.sub(pattern, repl, xml, flags=re.S)


def rewrite_choice_parameter_links(xml, ctx, dropped):
    if '<ChoiceParameterLinks>' not in xml:
        return xml
    xml = rewrite_link_blocks(xml, r'\s*<xr:Link>.*?</xr:Link>', ctx, dropped)
    return re.sub(r'\s*<ChoiceParameterLinks>\s*</ChoiceParameterLinks>', '', xml, flags=re.S)


def rewrite_type_links(xml, ctx, dropped):
    if '<TypeLink>' not in xml:
        return xml
    return rewrite_link_blocks(xml, r'\s*<TypeLink>.*?</TypeLink>', ctx, dropped)


def convert_ref_only_composite_type(type_xml):
    """A composite of references only becomes cfg:AnyIBRef; a single ref, a primitive mix
    or an existing TypeSet stay as in the source."""
    if not type_xml or '<v8:TypeSet' in type_xml:
        return type_xml
    types = re.findall(r'<v8:Type>([^<]+)</v8:Type>', type_xml)
    if len(types) < 2:
        return type_xml
    if any(not re.match(r'^(?:\w+:)?\w+Ref\.\w+$', t.strip()) for t in types):
        return type_xml
    wrap = re.search(r'(?s)^(\s*<Type[^>]*>)(.*?)(\s*</Type>\s*)$', type_xml)
    if not wrap:
        return type_xml
    nl = '\r\n' if '\r\n' in type_xml else '\n'
    indent = '\t'
    m = re.search(r'\n([ \t]+)<v8:Type>', wrap.group(2))
    if m:
        indent = m.group(1)
    return wrap.group(1) + nl + indent + '<v8:TypeSet>cfg:AnyIBRef</v8:TypeSet>' + wrap.group(3)


def remove_additional_column_functional_options(xml):
    if not xml or '<AdditionalColumns' not in xml:
        return xml
    def repl(m):
        body = re.sub(r'(?s)\s*<FunctionalOptions>.*?</FunctionalOptions>', '', m.group(2))
        body = re.sub(r'\s*<FunctionalOptions\s*/>', '', body)
        return m.group(1) + body + m.group(3)
    return re.sub(r'(?s)(<AdditionalColumns\b[^>]*>)(.*?)(</AdditionalColumns>)', repl, xml)


def query_key(text):
    """Query-language comparison key: case-insensitive, Ё and Е are one letter."""
    return (text or '').upper().replace('\u0401', '\u0415')


def preflight_dir(ext_dir, target):
    """Check every existing ancestor of a not-yet-created target: a symlinked
    intermediate directory must not redirect a write outside the extension.
    Called before the first write of the object/form being borrowed."""
    ext_real = os.path.realpath(ext_dir)
    current = ext_real
    rel = os.path.relpath(os.path.abspath(target), ext_real)
    if rel.startswith(".."):
        print(f"Target leaves the extension: {target}", file=sys.stderr)
        sys.exit(1)
    for part in rel.split(os.sep):
        current = os.path.join(current, part)
        if not os.path.lexists(current):
            break
        real = os.path.realpath(current)
        if real != ext_real and not real.startswith(ext_real + os.sep):
            print(f"Directory leaves the extension: {current}", file=sys.stderr)
            sys.exit(1)
    return target


def conflict_workspace(ext_dir):
    """Preflight: the conflict workspace is inside the extension and writable. Called
    before any other write, so a bad workspace aborts before the tree is touched."""
    ws = os.path.join(ext_dir, ".cfe-borrow-conflicts")
    return ensure_within(ext_dir, ws, "Conflict workspace")


def _conflict_target(ext_dir, rel_dir, file_name):
    # Per-kind layout: <workspace>/<Kind>/<Object>/<artifact> (the .ps1 groups by kind).
    parts = rel_dir.split(".", 1)
    kind_dir = parts[0]
    rest = parts[1] if len(parts) > 1 else "_"
    target_dir = ensure_within(
        ext_dir, os.path.join(ext_dir, ".cfe-borrow-conflicts", kind_dir, rest),
        "Conflict report directory")
    return target_dir, ensure_within(ext_dir, os.path.join(target_dir, file_name),
                                     "Conflict report file")


def write_conflict_report(ext_dir, rel_dir, title, body):
    """A conflict report is written only inside the extension: the path is checked
    before the directory is created, so a report can never land outside the tree.
    A write failure aborts the run: the caller has not mutated anything yet."""
    target_dir, target = _conflict_target(ext_dir, rel_dir, "conflict.md")
    try:
        os.makedirs(target_dir, exist_ok=True)
        with open(target, "w", encoding="utf-8-sig", newline="") as fh:
            fh.write(f"# {title}\n\n{body}\n")
    except OSError as exc:
        print(f"Conflict report cannot be written: {target}: {exc} — nothing changed",
              file=sys.stderr)
        sys.exit(1)
    return target


def write_conflict_artifact(ext_dir, rel_dir, title, raw_bytes, original_name, link_name):
    """Keep the replaced file as exact bytes (BOM, CRLF, invalid UTF-8 included) and a
    readable report that points at it. Both writes happen before the original is
    replaced; any failure aborts the run with the original still untouched."""
    artifact_dir, artifact = _conflict_target(ext_dir, rel_dir, original_name)
    _artifact_dir2, report = _conflict_target(ext_dir, rel_dir, "conflict.md")
    try:
        os.makedirs(artifact_dir, exist_ok=True)
        with open(artifact, "wb") as fh:
            fh.write(raw_bytes)
        with open(report, "w", encoding="utf-8-sig", newline="") as fh:
            fh.write(f"# {title}\n\n"
                     f"Прежнее содержимое сохранено байт-в-байт: `{original_name}` "
                     f"({len(raw_bytes)} байт).\n"
                     f"Файл заменён сознательно ({link_name}); при откате верните артефакт.\n")
    except OSError as exc:
        print(f"Backup of {original_name} cannot be written: {exc} — nothing changed "
              f"(the original was not replaced)", file=sys.stderr)
        sys.exit(1)
    return artifact


def read_bsl(path):
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return None
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


# --- Local: dynamic-list query resolution (PS v1.63 Get-DynListQueryUnresolved) ---
QUERY_TABLE_KINDS = {}
for _ru, _en in (("Справочник", "Catalog"), ("Документ", "Document"), ("Перечисление", "Enum"),
                 ("ПланВидовХарактеристик", "ChartOfCharacteristicTypes"),
                 ("ПланСчетов", "ChartOfAccounts"), ("ПланВидовРасчета", "ChartOfCalculationTypes"),
                 ("ПланОбмена", "ExchangePlan"), ("БизнесПроцесс", "BusinessProcess"),
                 ("Задача", "Task"), ("РегистрСведений", "InformationRegister"),
                 ("РегистрНакопления", "AccumulationRegister"),
                 ("РегистрБухгалтерии", "AccountingRegister"),
                 ("РегистрРасчета", "CalculationRegister"), ("ЖурналДокументов", "DocumentJournal"),
                 ("Константа", "Constant"), ("Последовательность", "Sequence"),
                 ("КритерийОтбора", "FilterCriterion"), ("ВнешнийИсточникДанных", "ExternalDataSource")):
    QUERY_TABLE_KINDS[_ru.upper()] = _en
    QUERY_TABLE_KINDS[("_"+_en).upper()] = _en
QUERY_TABLE_KINDS = {k.lstrip("_"): v for k, v in QUERY_TABLE_KINDS.items()}

QUERY_ALIAS_STOP_WORDS = {w.upper() for w in (
    "ГДЕ WHERE ЛЕВОЕ LEFT ПРАВОЕ RIGHT ПОЛНОЕ FULL ВНУТРЕННЕЕ INNER ВНЕШНЕЕ OUTER "
    "СОЕДИНЕНИЕ JOIN ПО ON СГРУППИРОВАТЬ GROUP УПОРЯДОЧИТЬ ORDER ИМЕЮЩИЕ HAVING "
    "ОБЪЕДИНИТЬ UNION ДЛЯ FOR ИТОГИ TOTALS ИНДЕКСИРОВАТЬ INDEX ИЗ FROM ВЫБРАТЬ SELECT "
    "И AND ИЛИ OR НЕ NOT КОГДА WHEN ТОГДА THEN ИНАЧЕ ELSE КОНЕЦ END ПОМЕСТИТЬ INTO "
    "ССЫЛКА REFS В IN МЕЖДУ BETWEEN ПОДОБНО LIKE ЕСТЬ IS ИЕРАРХИИ HIERARCHY ВОЗР ASC "
    "УБЫВ DESC АВТОУПОРЯДОЧИВАНИЕ AUTOORDER ИЗМЕНЕНИЯ UPDATE ВСЕ ALL").split()}

_QUERY_STD_COMMON = ("ССЫЛКА Ref ПометкаУдаления DeletionMark Предопределенный Predefined "
                     "ИмяПредопределенныхДанных PredefinedDataName ВерсияДанных DataVersion "
                     "Представление Presentation DefaultPicture").split()
_QUERY_STD_BY_KIND = {
    "Catalog": "Код Code Наименование Description",
    "Document": "Номер Number Дата Date Проведен Posted МоментВремени PointInTime",
    "ChartOfCharacteristicTypes": "Код Code Наименование Description ТипЗначения ValueType",
    "ChartOfAccounts": ("Код Code Наименование Description Родитель Parent Порядок Order "
                        "Вид Type Забалансовый OffBalance"),
    "ChartOfCalculationTypes": "Код Code Наименование Description",
    "ExchangePlan": ("Код Code Наименование Description НомерОтправленного SentNo "
                     "НомерПринятого ReceivedNo ЭтотУзел ThisNode"),
    "BusinessProcess": "Номер Number Дата Date Завершен Completed Стартован Started ВедущаяЗадача HeadTask",
    "Task": ("Номер Number Дата Date Наименование Description Выполнена Executed "
             "БизнесПроцесс BusinessProcess ТочкаМаршрута RoutePoint"),
    "Enum": "Порядок Order",
    "DocumentJournal": "Номер Number Дата Date Проведен Posted Тип Type",
    "InformationRegister": "",
    "AccumulationRegister": "Период Period Регистратор Recorder НомерСтроки LineNumber Активность Active ВидДвижения RecordType",
    "AccountingRegister": "Период Period Регистратор Recorder НомерСтроки LineNumber Активность Active",
    "CalculationRegister": "Регистратор Recorder НомерСтроки LineNumber Активность Active",
}
QUERY_STD_COMMON = {w.upper() for w in _QUERY_STD_COMMON}
QUERY_STD_BY_KIND = {
    kind: QUERY_STD_COMMON | {w.upper() for w in words.split()}
    for kind, words in _QUERY_STD_BY_KIND.items()
}
QUERY_GATED_STD = {}
for _kind, _gate, _fields in (
        ("Catalog", "Hierarchical", "Родитель Parent ЭтоГруппа IsFolder"),
        ("ChartOfCharacteristicTypes", "Hierarchical", "Родитель Parent ЭтоГруппа IsFolder"),
        ("Catalog", "Owners", "Владелец Owner"),
        ("InformationRegister", "Periodic", "Период Period"),
        ("InformationRegister", "Recorder", "Регистратор Recorder НомерСтроки LineNumber Активность Active")):
    for _f in _fields.split():
        QUERY_GATED_STD[f"{_kind}|{_f.upper()}"] = _gate

QUERY_RESERVED_WORDS = set(QUERY_ALIAS_STOP_WORDS) | {w.upper() for w in (
    "КАК AS РАЗРЕШЕННЫЕ ALLOWED РАЗЛИЧНЫЕ DISTINCT ПЕРВЫЕ TOP NULL ИСТИНА TRUE ЛОЖЬ FALSE "
    "НЕОПРЕДЕЛЕНО UNDEFINED ВЫБОР CASE СПЕЦСИМВОЛ ESCAPE BY ИЕРАРХИЯ ОБЩИЕ OVERALL "
    "ПЕРИОДАМИ PERIODS УНИЧТОЖИТЬ DROP ГРУППИРУЮЩИМ НАБОРАМ GROUPING SETS").split()}
QUERY_PERIOD_NAMES = {w.upper() for w in (
    "СЕКУНДА SECOND МИНУТА MINUTE ЧАС HOUR ДЕНЬ DAY НЕДЕЛЯ WEEK МЕСЯЦ MONTH КВАРТАЛ QUARTER "
    "ГОД YEAR ДЕКАДА TENDAYS ПОЛУГОДИЕ HALFYEAR АВТО AUTO").split()}
QUERY_SOURCE_KEYWORDS = {w.upper() for w in ("ИЗ", "FROM", "СОЕДИНЕНИЕ", "JOIN")}
QUERY_FIELD_KINDS = ("Attribute", "Dimension", "Resource", "TabularSection",
                     "AddressingAttribute", "AccountingFlag", "ExtDimensionAccountingFlag",
                     "Column", "EnumValue")
# Built-in platform styles: not configuration objects, never borrowed and never stripped
# (the same list as cfe-validate check 12).
PLATFORM_STYLE_ITEMS = {w.upper() for w in (
    "TableHeaderBackColor AccentColor NormalTextFont FormBackColor ToolTipBackColor BorderColor "
    "FieldBackColor FieldTextColor ButtonBackColor ButtonTextColor AlternateRowColor "
    "SpecialTextColor TextFont ImportantColor FormTextColor SmallTextFont ExtraLargeTextFont "
    "LargeTextFont NormalTextColor GroupHeaderBackColor GroupHeaderFont ErrorColor SuccessColor "
    "WarningColor FieldSelectionBackColor ReportGroup1BackColor ReportGroup2BackColor").split()}


def referenced_style_names(xml):
    """Style references in elements, command bars and form properties (first mention order)."""
    names = {}
    for pat in (r'ref="style:(\w+)"[^>]*kind="StyleItem"', r'kind="StyleItem"[^>]*ref="style:(\w+)"',
                r'>style:(\w+)</[\w:]+>'):
        for m in re.finditer(pat, xml or ""):
            names[m.group(1)] = True
    return names


def strip_style_refs(xml, allowed, missing):
    """Drop style references that are neither borrowed nor built into the platform:
    the platform refuses to load Configuration.xml with an unresolved style."""
    if not xml:
        return xml
    def keep(name):
        return name.upper() in {a.upper() for a in allowed} or name in missing
    out = xml
    for pat in (r'\s*<\w+\b[^>]*ref="style:(\w+)"[^>]*kind="StyleItem"[^>]*/>',
                r'\s*<\w+\b[^>]*kind="StyleItem"[^>]*ref="style:(\w+)"[^>]*/>',
                r'\s*<(\w+)>style:(\w+)</\1>'):
        hits = list(re.finditer(pat, out))
        for hm in reversed(hits):
            name = hm.group(hm.lastindex)
            if not keep(name):
                out = out[:hm.start()] + out[hm.end():]
    return out


def _ref_kind_from_type(type_text):
    t = (type_text or "").strip()
    if ":" in t:
        t = t.split(":", 1)[1]
    m = re.match(r'^(\w+)Ref\.(\w+)$', t)
    return (m.group(1), m.group(2)) if m else None


def get_ext_table_info(ext_dir, child_names, kind, name_key, cache):
    ck = f"{kind}|{name_key}"
    if ck in cache:
        return cache[ck]
    info = None
    dir_name = CHILD_TYPE_DIR_MAP.get(kind)
    actual = next((n for n in child_names.get(kind, ()) if query_key(n) == name_key), None)
    if dir_name and actual:
        f = os.path.join(ext_dir, dir_name, f"{actual}.xml")
        if os.path.isfile(f):
            try:
                root = etree.parse(f, etree.XMLParser(remove_blank_text=True)).getroot()
            except Exception:
                root = None
            el = next((c for c in root if isinstance(c.tag, str)), None) if root is not None else None
            info = {"kind": kind, "fields": {}, "ts_cols": {}, "enum_values": {},
                    "types": {}, "gates": {}}
            if el is not None:
                pr = el.find(f"{{{MD_NS}}}Properties")
                if pr is not None:
                    hv = pr.find(f"{{{MD_NS}}}Hierarchical")
                    info["gates"]["Hierarchical"] = bool(hv is not None and (hv.text or "").strip() == "true")
                    ow = pr.find(f"{{{MD_NS}}}Owners")
                    info["gates"]["Owners"] = bool(ow is not None and len(ow))
                    pv = pr.find(f"{{{MD_NS}}}InformationRegisterPeriodicity")
                    info["gates"]["Periodic"] = bool(pv is not None and (pv.text or "").strip()
                                                     and (pv.text or "").strip() != "Nonperiodical")
                    wv = pr.find(f"{{{MD_NS}}}WriteMode")
                    info["gates"]["Recorder"] = bool(wv is not None
                                                     and (wv.text or "").strip() == "RecorderSubordinate")
                co = el.find(f"{{{MD_NS}}}ChildObjects")
                if co is not None:
                    for sub in co:
                        if not isinstance(sub.tag, str) or localname(sub) not in QUERY_FIELD_KINDS:
                            continue
                        nm = sub.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Name")
                        if nm is None:
                            continue
                        k = query_key((nm.text or "").strip())
                        if localname(sub) == "EnumValue":
                            info["enum_values"][k] = True
                            continue
                        info["fields"][k] = True
                        types = list(sub.findall(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Type/{{{MD_NS}}}Type"))
                        if len(types) == 1:
                            rk = _ref_kind_from_type(types[0].text)
                            if rk:
                                info["types"][k] = rk
                        if localname(sub) == "TabularSection":
                            cols = {}
                            for cn in sub.iter(f"{{{MD_NS}}}Name"):
                                cols[query_key((cn.text or "").strip())] = True
                            info["ts_cols"][k] = cols
    cache[ck] = info
    return info


def test_query_std_field(info, field_key):
    gate = QUERY_GATED_STD.get(f"{info['kind']}|{field_key}")
    if gate:
        return bool(info["gates"].get(gate))
    if info["kind"] in QUERY_STD_BY_KIND:
        return field_key in QUERY_STD_BY_KIND[info["kind"]]
    return field_key in QUERY_STD_COMMON


_ALIAS_RE = re.compile(r'(?:(?:КАК|AS)\s+)?([^\W\d]\w*)', re.IGNORECASE)
_FUNC_PAREN_RE = re.compile(r'\s*\(')


def get_query_table_alias(q, pos):
    i = pos
    n = len(q)
    while i < n and q[i].isspace():
        i += 1
    if i < n and q[i] == "(":
        depth = 0
        while i < n:
            if q[i] == "(":
                depth += 1
            elif q[i] == ")":
                depth -= 1
                if depth == 0:
                    i += 1
                    break
            i += 1
        while i < n and q[i].isspace():
            i += 1
    m = _ALIAS_RE.match(q, i)
    if not m:
        return None
    word = m.group(1)
    if query_key(word) in QUERY_ALIAS_STOP_WORDS:
        return None
    return {"Name": word, "Index": m.start(1)}


def get_dyn_list_query_unresolved(query_text, ext_dir, child_names):
    reasons = []
    q = re.sub(r'"(?:[^"]|"")*"|//[^\r\n]*', ' ', query_text or "")
    q = re.sub(r'(?<=[\w)])\s*\.\s*(?=[^\W\d]|\*)', '.', q)
    empty_ref = {query_key("ПустаяСсылка"), query_key("EmptyRef")}
    ts_std = {query_key(x) for x in ("Ссылка", "Ref", "НомерСтроки", "LineNumber")}
    same_obj = {query_key(x) for x in ("Ссылка", "Ref", "Родитель", "Parent")}
    ref_keys = {query_key(x) for x in ("Ссылка", "Ref")}

    if re.search(r'(?i)\.\*|(?:(?<![\w.])(?:ВЫБРАТЬ|SELECT|РАЗЛИЧНЫЕ|DISTINCT|РАЗРЕШЕННЫЕ|ALLOWED)'
                 r'|,|\{|(?<![\w.])(?:ПЕРВЫЕ|TOP)\s+\d+)\s*\*', q):
        reasons.append("*")
    if re.search(r'(?i)(?<![\w.])(?:ОБЪЕДИНИТЬ|UNION)(?![\w.])', q):
        reasons.append("ОБЪЕДИНИТЬ")
    if len(re.findall(r'(?i)(?<![\w.])(?:ВЫБРАТЬ|SELECT)(?![\w.])', q)) > 1:
        reasons.append("вложенный запрос")
    if re.search(r'\)\.[^\W\d]', q):
        reasons.append(").Поле")

    path_matches = [m for m in re.finditer(r'(?<![\w.&])[^\W\d]\w*(?:\.[^\W\d]\w*)+', q)]
    alias_pos = set()
    alias_map = {}
    cache = {}
    for pm in path_matches:
        segs = pm.group(0).split(".")
        k0 = query_key(segs[0])
        if k0 not in QUERY_TABLE_KINDS:
            continue
        kind = QUERY_TABLE_KINDS[k0]
        info = get_ext_table_info(ext_dir, child_names, kind, query_key(segs[1]), cache)
        if info is None:
            reasons.append(f"{segs[0]}.{segs[1]}")
            continue
        ts_key = ""
        if len(segs) >= 3:
            k2 = query_key(segs[2])
            if len(segs) == 3 and (k2 in empty_ref or k2 in info["enum_values"]):
                continue
            if len(segs) == 3 and k2 in info["ts_cols"]:
                ts_key = k2
            else:
                reasons.append(pm.group(0))
                continue
        bi = pm.start() - 1
        while bi >= 0 and q[bi].isspace():
            bi -= 1
        is_source = False
        if bi >= 0 and q[bi] == ",":
            is_source = True
        elif bi >= 0:
            we = bi + 1
            while bi >= 0 and q[bi].isalnum():
                bi -= 1
            is_source = query_key(q[bi + 1:we]) in QUERY_SOURCE_KEYWORDS
        if not is_source:
            continue
        al = get_query_table_alias(q, pm.start() + len(pm.group(0)))
        alias = segs[-1]
        if al:
            alias = al["Name"]
            alias_pos.add(al["Index"])
        alias_map[query_key(alias)] = {"info": info, "ts": ts_key}

    for pm in path_matches:
        segs = pm.group(0).split(".")
        k0 = query_key(segs[0])
        if k0 in QUERY_TABLE_KINDS:
            continue
        if k0 not in alias_map:
            reasons.append(pm.group(0))
            continue
        cur = alias_map[k0]["info"]
        cur_ts = alias_map[k0]["ts"]
        ok = True
        for i in range(1, len(segs)):
            fk = query_key(segs[i])
            last = i == len(segs) - 1
            if cur_ts:
                if last and (fk in cur["ts_cols"].get(cur_ts, {}) or fk in ts_std):
                    break
                if not last and fk in ref_keys:
                    cur_ts = ""
                    continue
                ok = False
                break
            if last:
                if not (fk in cur["fields"] or test_query_std_field(cur, fk)):
                    ok = False
                break
            if fk in same_obj and test_query_std_field(cur, fk):
                continue
            if fk in cur["types"]:
                t = cur["types"][fk]
                cur = get_ext_table_info(ext_dir, child_names, t[0], query_key(t[1]), cache)
                if cur is None:
                    ok = False
                    break
                continue
            ok = False
            break
        if not ok:
            reasons.append(pm.group(0))

    alias_defs = {m.start(1) for m in re.finditer(r'(?i)(?<![\w.])(?:КАК|AS)\s+([^\W\d]\w*)', q)}
    comma_args = {m.start(1) for m in re.finditer(r',\s*([^\W\d]\w*)', q)}
    depth_at = [0] * (len(q) + 1)
    depth = 0
    for ci, ch in enumerate(q):
        depth_at[ci] = depth
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
    for wm in re.finditer(r'(?<![\w.&])[^\W\d]\w*(?![\w.])', q):
        if wm.start(0) in alias_defs or wm.start(0) in alias_pos:
            continue
        wk = query_key(wm.group(0))
        if wk in QUERY_RESERVED_WORDS:
            continue
        if wk in QUERY_PERIOD_NAMES and wm.start(0) in comma_args and depth_at[wm.start(0)] > 0:
            continue
        if _FUNC_PAREN_RE.match(q, wm.end(0)):
            continue
        found = False
        for src in alias_map.values():
            if src["ts"]:
                if wk in src["info"]["ts_cols"].get(src["ts"], {}) or wk in ts_std:
                    found = True
                    break
            elif wk in src["info"]["fields"] or test_query_std_field(src["info"], wk):
                found = True
                break
        if not found:
            reasons.append(wm.group(0))

    seen = set()
    out = []
    for r in reasons:
        if r not in seen:
            seen.add(r)
            out.append(r)
    return out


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
    idx = list(container).index(ref_el)
    prev = ref_el.getprevious()
    if prev is not None:
        new_el.tail = prev.tail
        prev.tail = "\r\n" + child_indent
    else:
        new_el.tail = container.text
        container.text = "\r\n" + child_indent
    container.insert(idx, new_el)


def expand_self_closing(container, parent_indent):
    if len(container) == 0 and not (container.text and container.text.strip()):
        container.text = "\r\n" + parent_indent


def save_xml_bom(tree, path):
    eol = xml_eol.target_eol(path)
    xml_eol.normalise_layout(tree)
    xml_bytes = etree.tostring(tree, xml_declaration=True, encoding="UTF-8")
    xml_bytes = xml_bytes.replace(b"<?xml version='1.0' encoding='UTF-8'?>", b'<?xml version="1.0" encoding="utf-8"?>')
    if not xml_bytes.endswith(b"\n"):
        xml_bytes += b"\n"
    xml_bytes = xml_eol.apply(xml_bytes, eol)
    with open(path, "wb") as f:
        f.write(b"\xef\xbb\xbf")
        f.write(xml_bytes)


def save_text_bom(path, text):
    eol = xml_eol.target_eol(path)
    if eol is None:
        with open(path, "w", encoding="utf-8-sig") as fh:
            fh.write(text)
        return
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        fh.write(xml_eol.apply(text, eol))


def new_guid():
    return str(uuid.uuid4())


_INTERNAL = {"render_only": False, "rebuild": False}


def borrow_internal(argv, render_only=False, rebuild=False):
    """Internal API mirroring the canonical ``Borrow-Form`` switches, which are NOT CLI
    flags (the canonical param block has none). Used by the comparison path and by the
    focused tests; returns ``(exit_code, stdout, stderr)``."""
    import contextlib
    import io as _io
    out_buf, err_buf = _io.StringIO(), _io.StringIO()
    old_argv = sys.argv
    prev_render = _INTERNAL["render_only"]
    prev_rebuild = _INTERNAL["rebuild"]
    sys.argv = ["cfe-borrow.py"] + list(argv)
    _INTERNAL["render_only"] = bool(render_only)
    _INTERNAL["rebuild"] = bool(rebuild)
    try:
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            try:
                code = main()
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else (0 if not exc.code else 1)
        return code or 0, out_buf.getvalue(), err_buf.getvalue()
    finally:
        _INTERNAL["render_only"] = prev_render
        _INTERNAL["rebuild"] = prev_rebuild
        sys.argv = old_argv


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Borrow objects from configuration into extension", allow_abbrev=False)
    parser.add_argument("-ExtensionPath", required=True)
    parser.add_argument("-ConfigPath", required=True)
    parser.add_argument("-Object", default=None)
    parser.add_argument("-BorrowMainAttribute", nargs="?", const="Form", default=None)
    parser.add_argument("-Module", default=None,
                        help="module kinds to create for a borrowed object "
                             "(Module, ObjectModule, ManagerModule, RecordSetModule, "
                             "ValueManagerModule) or None")
    parser.add_argument("-Check", action="store_true", help="report drift of borrowed links only")
    parser.add_argument("-Actualize", action="store_true", help="refresh borrowed links, preserving own content")
    args = parser.parse_args()
    if _INTERNAL["render_only"]:
        # Internal render switch: progress must not pollute the returned text.
        set_log_stream(sys.stderr)

    # --- 1. Resolve paths ---
    ext_path = args.ExtensionPath
    if not os.path.isabs(ext_path):
        ext_path = os.path.join(os.getcwd(), ext_path)
    if os.path.isdir(ext_path):
        candidate = os.path.join(ext_path, "Configuration.xml")
        if os.path.isfile(candidate):
            ext_path = candidate
        else:
            print(f"No Configuration.xml in extension directory: {ext_path}", file=sys.stderr)
            sys.exit(1)
    if not os.path.isfile(ext_path):
        print(f"Extension file not found: {ext_path}", file=sys.stderr)
        sys.exit(1)
    ext_resolved = os.path.abspath(ext_path)
    ext_dir = os.path.dirname(ext_resolved)

    cfg_path = args.ConfigPath
    if not os.path.isabs(cfg_path):
        cfg_path = os.path.join(os.getcwd(), cfg_path)
    if os.path.isdir(cfg_path):
        candidate = os.path.join(cfg_path, "Configuration.xml")
        if os.path.isfile(candidate):
            cfg_path = candidate
        else:
            print(f"No Configuration.xml in config directory: {cfg_path}", file=sys.stderr)
            sys.exit(1)
    if not os.path.isfile(cfg_path):
        print(f"Config file not found: {cfg_path}", file=sys.stderr)
        sys.exit(1)
    cfg_resolved = os.path.abspath(cfg_path)
    cfg_dir = os.path.dirname(cfg_resolved)

    format_version = detect_format_version(ext_dir)

    # --- 2. Load extension Configuration.xml ---
    xml_parser = etree.XMLParser(remove_blank_text=False)
    tree = etree.parse(ext_resolved, xml_parser)
    xml_root = tree.getroot()

    cfg_el = None
    for child in xml_root:
        if isinstance(child.tag, str) and localname(child) == "Configuration":
            cfg_el = child
            break
    if cfg_el is None:
        print("No <Configuration> element found in extension", file=sys.stderr)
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

    if props_el is None:
        print("No <Properties> element found in extension", file=sys.stderr)
        sys.exit(1)
    if child_objs_el is None:
        print("No <ChildObjects> element found in extension", file=sys.stderr)
        sys.exit(1)

    # --- 3. Extract NamePrefix ---
    name_prefix = ""
    for child in props_el:
        if isinstance(child.tag, str) and localname(child) == "NamePrefix":
            name_prefix = (child.text or "").strip()
            break
    info(f"Extension NamePrefix: {name_prefix}")

    # Module-level list for borrowed files (used by both main loop and borrow_main_attribute)
    borrowed_files = []
    missing_exports = []
    dyn_list_forms = []
    conflict_entries = []

    def render_only():
        # Canonical Borrow-Form -RenderOnly is an INTERNAL switch (the CLI has no such
        # flag); the port mirrors it through _INTERNAL for the comparison path and tests.
        return bool(_INTERNAL["render_only"])

    # --- Helper functions ---
    def read_source_sub_uuid(src_file):
        """UUID of a nested subsystem descriptor (the same read as Read-SourceHead)."""
        try:
            with open(src_file, encoding="utf-8-sig", errors="replace") as fh:
                text = fh.read()
            root = etree.fromstring(text.encode("utf-8"))
        except Exception:
            return ""
        element = next((c for c in root if isinstance(c.tag, str)), None)
        return (element.get("uuid") or "").strip() if element is not None else ""

    def read_source_object_file(src_file, type_name):
        """Read any source descriptor by path (a nested subsystem lives deeper)."""
        if not os.path.isfile(src_file):
            print(f"Source object not found: {src_file}", file=sys.stderr)
            sys.exit(1)
        try:
            src_tree = etree.parse(src_file, etree.XMLParser(remove_blank_text=True))
        except Exception as exc:
            print(f"Source {src_file} is not valid XML: {exc}", file=sys.stderr)
            sys.exit(1)
        src_el = next((c for c in src_tree.getroot() if isinstance(c.tag, str)), None)
        if src_el is None:
            print(f"No metadata element found in {src_file}", file=sys.stderr)
            sys.exit(1)
        src_uuid = src_el.get("uuid", "")
        if not src_uuid:
            print(f"No uuid attribute on source element in {src_file}", file=sys.stderr)
            sys.exit(1)
        src_props = {}
        props_node = src_el.find(f"{{{MD_NS}}}Properties")
        if props_node is not None:
            for cp in INHERITED_CODE_PROPS.get(type_name, ()):
                cp_node = props_node.find(f"{{{MD_NS}}}{cp}")
                if cp_node is not None:
                    src_props[cp] = (cp_node.text or "").strip()
        src_props["__HasChildObjects"] = src_el.find(f"{{{MD_NS}}}ChildObjects") is not None
        return {"Uuid": src_uuid, "Properties": src_props, "Element": src_el}

    def read_source_object(type_name, obj_name):
        dir_name = CHILD_TYPE_DIR_MAP.get(type_name)
        if not dir_name:
            print(f"Unknown type '{type_name}'", file=sys.stderr)
            sys.exit(1)

        src_file = os.path.join(cfg_dir, dir_name, f"{obj_name}.xml")
        if not os.path.isfile(src_file):
            print(f"Source object not found: {src_file}", file=sys.stderr)
            sys.exit(1)

        src_parser = etree.XMLParser(remove_blank_text=True)
        src_tree = etree.parse(src_file, src_parser)
        src_root = src_tree.getroot()

        src_el = None
        for c in src_root:
            if isinstance(c.tag, str):
                src_el = c
                break
        if src_el is None:
            print(f"No metadata element found in {dir_name}/{obj_name}.xml", file=sys.stderr)
            sys.exit(1)

        src_uuid = src_el.get("uuid", "")
        if not src_uuid:
            print(f"No uuid attribute on source element in {dir_name}/{obj_name}.xml", file=sys.stderr)
            sys.exit(1)

        src_props = {}
        props_node = src_el.find(f"{{{MD_NS}}}Properties")
        if props_node is not None:
            for prop_name in COMMON_MODULE_PROPS:
                prop_node = props_node.find(f"{{{MD_NS}}}{prop_name}")
                if prop_node is not None:
                    src_props[prop_name] = (prop_node.text or "").strip()
            # DefinedType: carry the <Type> definition. A type alias is meaningless as a bare shell —
            # the platform needs its underlying type (e.g. to know a column is a summable Number for totals).
            if type_name == "DefinedType":
                type_node = props_node.find(f"{{{MD_NS}}}Type")
                if type_node is not None:
                    type_xml = etree.tostring(type_node, encoding="unicode")
                    src_props["__TypeXml"] = re.sub(r'\s+xmlns(?::\w+)?="[^"]*"', '', type_xml)
            # Owners: the standard Owner field exists only when the list is carried.
            if type_name in ("Catalog", "ChartOfCharacteristicTypes"):
                owners_node = props_node.find(f"{{{MD_NS}}}Owners")
                if owners_node is not None and len(owners_node):
                    src_props["__OwnersXml"] = re.sub(
                        r'\s+xmlns(?::\w+)?="[^"]*"',
                        "", etree.tostring(owners_node, encoding="unicode"))
            # Inherited code properties (see INHERITED_CODE_PROPS).
            for cp in INHERITED_CODE_PROPS.get(type_name, ()):
                cp_node = props_node.find(f"{{{MD_NS}}}{cp}")
                if cp_node is not None:
                    src_props[cp] = (cp_node.text or "").strip()
            # Scalar properties that enable standard fields of the type.
            for gp in TYPE_GATE_PROPS.get(type_name, ()):
                gp_node = props_node.find(f"{{{MD_NS}}}{gp}")
                if gp_node is not None:
                    src_props[gp] = (gp_node.text or "").strip()

        src_props["__HasChildObjects"] = src_el.find(f"{{{MD_NS}}}ChildObjects") is not None
        return {"Uuid": src_uuid, "Properties": src_props, "Element": src_el}

    def read_source_form_uuid(type_name, obj_name, form_name, src_obj_name=None,
                              src_form_name=None):
        dir_name = CHILD_TYPE_DIR_MAP[type_name]
        src_obj_name = src_obj_name or obj_name
        src_form_name = src_form_name or form_name
        src_file = (os.path.join(cfg_dir, dir_name, f"{src_obj_name}.xml")
                    if type_name == "CommonForm"
                    else os.path.join(cfg_dir, dir_name, src_obj_name, "Forms",
                                      f"{src_form_name}.xml"))
        if not os.path.isfile(src_file):
            print(f"Source form not found: {src_file}", file=sys.stderr)
            sys.exit(1)

        src_parser = etree.XMLParser(remove_blank_text=True)
        src_tree = etree.parse(src_file, src_parser)

        src_el = None
        for c in src_tree.getroot():
            if isinstance(c.tag, str):
                src_el = c
                break
        if src_el is None:
            print(f"No metadata element found in source form: {src_file}", file=sys.stderr)
            sys.exit(1)

        src_uuid = src_el.get("uuid", "")
        if not src_uuid:
            print(f"No uuid attribute on source form element: {src_file}", file=sys.stderr)
            sys.exit(1)
        return src_uuid

    def build_internal_info_xml(type_name, obj_name, indent):
        types = GENERATED_TYPES.get(type_name)
        if not types:
            return f"{indent}<InternalInfo/>"

        lines = [f"{indent}<InternalInfo>"]

        if type_name == "ExchangePlan":
            this_node_uuid = new_guid()
            lines.append(f"{indent}\t<xr:ThisNode>{this_node_uuid}</xr:ThisNode>")

        for gt in types:
            full_name = f"{gt['prefix']}.{obj_name}"
            type_id = new_guid()
            value_id = new_guid()
            lines.append(f'{indent}\t<xr:GeneratedType name="{full_name}" category="{gt["category"]}">')
            lines.append(f"{indent}\t\t<xr:TypeId>{type_id}</xr:TypeId>")
            lines.append(f"{indent}\t\t<xr:ValueId>{value_id}</xr:ValueId>")
            lines.append(f"{indent}\t</xr:GeneratedType>")

        lines.append(f"{indent}</InternalInfo>")
        return "\n".join(lines)

    # v1.64/v1.65: code properties are inherited by a plain borrow — without them the
    # platform refuses an extension that carries its own predefined items. A Chart of
    # Characteristic Types has no CodeType.
    INHERITED_CODE_PROPS = {
        "Catalog": ("CodeLength", "CodeType", "CodeAllowedLength"),
        "ChartOfCharacteristicTypes": ("CodeLength", "CodeAllowedLength"),
    }
    TYPE_GATE_PROPS = {"InformationRegister": ("InformationRegisterPeriodicity", "WriteMode"),
                       "Language": ("LanguageCode",)}

    def build_borrowed_object_xml(type_name, obj_name, source_uuid, source_props):
        new_uuid_val = new_guid()
        internal_info_xml = build_internal_info_xml(type_name, obj_name, "\t\t")

        lines = []
        lines.append('<?xml version="1.0" encoding="UTF-8"?>')
        lines.append(f'<MetaDataObject {XMLNS_DECL} version="{format_version}">')
        lines.append(f'\t<{type_name} uuid="{new_uuid_val}">')
        lines.append(internal_info_xml)
        lines.append("\t\t<Properties>")
        lines.append("\t\t\t<ObjectBelonging>Adopted</ObjectBelonging>")
        lines.append(f"\t\t\t<Name>{obj_name}</Name>")
        lines.append("\t\t\t<Comment/>")
        lines.append(f"\t\t\t<ExtendedConfigurationObject>{source_uuid}</ExtendedConfigurationObject>")

        if type_name == "CommonModule":
            for prop_name in COMMON_MODULE_PROPS:
                prop_val = source_props.get(prop_name, "false")
                lines.append(f"\t\t\t<{prop_name}>{prop_val}</{prop_name}>")

        # DefinedType: emit the carried <Type> definition (needed for the alias to resolve, e.g. totals)
        if type_name == "DefinedType" and "__TypeXml" in source_props:
            lines.append(f"\t\t\t{source_props['__TypeXml']}")

        # Properties the standard fields depend on (typeGateProps): without
        # InformationRegisterPeriodicity «Запись.Period» does not resolve.
        for gp in TYPE_GATE_PROPS.get(type_name, ()):
            if gp in source_props:
                lines.append(f"\t\t\t<{gp}>{source_props[gp]}</{gp}>")
        # Owners is a list, carried as a fragment like __TypeXml.
        if source_props.get("__OwnersXml"):
            lines.append(f"\t\t\t{source_props['__OwnersXml']}")
        # Configurator 2.20 writes an empty <RegisterRecords/> on a borrowed document.
        if type_name == "Document":
            lines.append("\t\t\t<RegisterRecords/>")

        # Inherited code properties, after Owners — the platform dump order (v1.64/v1.65).
        for cp in INHERITED_CODE_PROPS.get(type_name, ()):
            if cp in source_props:
                lines.append(f"\t\t\t<{cp}>{source_props[cp]}</{cp}>")

        # A borrowed subsystem's composition is additive: the shell carries an empty
        # <Content/>, the source composition is not copied (v1.66). Platform 8.5.1
        # writes <Content/> last in Properties.
        if type_name == "Subsystem":
            lines.append("\t\t\t<Content/>")

        lines.append("\t\t</Properties>")

        if source_props.get("__HasChildObjects") or type_name in TYPES_WITH_CHILD_OBJECTS:
            lines.append("\t\t<ChildObjects/>")

        lines.append(f"\t</{type_name}>")
        lines.append("</MetaDataObject>")
        return "\n".join(lines)

    def add_to_child_objects(type_name, obj_name):
        cfg_indent = get_child_indent(cfg_el)
        if len(child_objs_el) == 0 and not (child_objs_el.text and child_objs_el.text.strip()):
            expand_self_closing(child_objs_el, cfg_indent)
        ci = get_child_indent(child_objs_el)

        if type_name not in TYPE_ORDER:
            print(f"Unknown type '{type_name}' for ChildObjects ordering", file=sys.stderr)
            sys.exit(1)
        type_idx = TYPE_ORDER.index(type_name)

        # Dedup
        for child in child_objs_el:
            if isinstance(child.tag, str) and localname(child) == type_name and (child.text or "") == obj_name:
                warn(f"Already in ChildObjects: {type_name}.{obj_name}")
                return

        # Kinds follow TYPE_ORDER; inside a kind the new record goes after the last
        # object of that kind (end, the way Configurator appends) or by name.
        by_name = (not test_order_sensitive_type(type_name)
                   and get_new_object_position(ext_dir) == "byName")
        insert_before = None
        last_same_type = None
        for child in child_objs_el:
            if not isinstance(child.tag, str):
                continue
            child_type_name = localname(child)
            if child_type_name not in TYPE_ORDER:
                continue
            child_type_idx = TYPE_ORDER.index(child_type_name)

            if child_type_name == type_name:
                if (by_name and insert_before is None
                        and compare_metadata_names(child.text or "", obj_name) > 0):
                    insert_before = child
                last_same_type = child
            elif child_type_idx > type_idx and insert_before is None:
                insert_before = child

        new_el = etree.Element(f"{{{MD_NS}}}{type_name}")
        new_el.text = obj_name

        if insert_before is not None:
            insert_before_ref(child_objs_el, new_el, insert_before, ci)
        else:
            insert_before_closing(child_objs_el, new_el, ci)

        info(f"Added to ChildObjects: {type_name}.{obj_name}")

    def test_object_borrowed(type_name, obj_name):
        dir_name = CHILD_TYPE_DIR_MAP[type_name]
        obj_file = os.path.join(ext_dir, dir_name, f"{obj_name}.xml")
        return os.path.isfile(obj_file)

    def set_property_state_flag(obj_file, property_name):
        if not os.path.isfile(obj_file) or format_rank(detect_format_version(ext_dir)) < 219:
            return
        try:
            with open(obj_file, encoding="utf-8-sig", errors="replace") as fh:
                text = fh.read()
        except OSError:
            return
        if f'<xr:Property>{property_name}</xr:Property>' in text:
            return
        # The block takes the FILE's own EOL (v1.68): a fixed CRLF inserted into an LF
        # dump produced mixed line endings.
        nl = "\r\n" if "\r\n" in text else "\n"
        block = (f'\t<xr:PropertyState>{nl}\t\t<xr:Property>{property_name}</xr:Property>{nl}'
                 f'\t\t<xr:State>Extended</xr:State>{nl}\t</xr:PropertyState>')
        m = re.search(r'([ \t]*)<InternalInfo\s*/>', text)
        if m:
            ind = m.group(1)
            text = text[:m.start()] + f'{ind}<InternalInfo>{nl}{block}{nl}{ind}</InternalInfo>' + text[m.end():]
        else:
            m = re.search(r'<InternalInfo>(.*?)</InternalInfo>', text, re.S)
            if not m:
                return
            text = text[:m.end(1)] + nl + block + text[m.end(1):]
        with open(obj_file, "w", encoding="utf-8-sig", newline="") as fh:
            fh.write(text)

    def element_verdicts(type_name, obj_name):
        """Per-element verdicts inside an adopted object: a child/column whose source
        element is gone (NOT FOUND), a replaced one (REPLACED) or a duplicated link
        (DUPLICATE LINK). Read-only; rows are reported by the act report."""
        dir_name = CHILD_TYPE_DIR_MAP[type_name]
        ext_file = os.path.join(ext_dir, dir_name, f"{obj_name}.xml")
        src_file = os.path.join(cfg_dir, dir_name, f"{obj_name}.xml")
        rows = []
        if not (os.path.isfile(ext_file) and os.path.isfile(src_file)):
            return rows
        try:
            ext_el = next((c for c in etree.parse(ext_file).getroot()
                           if isinstance(c.tag, str)), None)
            src_el = next((c for c in etree.parse(src_file).getroot()
                           if isinstance(c.tag, str)), None)
        except Exception:
            return rows
        if ext_el is None or src_el is None:
            return rows

        def children(el):
            co = el.find(f"{{{MD_NS}}}ChildObjects")
            return [c for c in (co if co is not None else []) if isinstance(c.tag, str)]

        def name_of(el):
            nm = el.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Name")
            return (nm.text or "").strip() if nm is not None else ""

        def link_of(el):
            ln = el.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}ExtendedConfigurationObject")
            return (ln.text or "").strip() if ln is not None else ""

        def adopted(el):
            ob = el.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}ObjectBelonging")
            return ob is not None and (ob.text or "") == "Adopted"

        def check(parent_path, ext_parent, src_parent):
            src_children = children(src_parent)
            src_by_name = {name_of(c).lower(): c for c in src_children if name_of(c)}
            # In the source a child is identified by its own uuid: the borrowed element's
            # ExtendedConfigurationObject must point at that uuid.
            src_links = {(c.get("uuid") or "").lower() for c in src_children if c.get("uuid")}
            src_link_names = {(c.get("uuid") or "").lower(): name_of(c) for c in src_children
                              if c.get("uuid")}
            link_count = {}
            for c in children(ext_parent):
                if adopted(c) and link_of(c):
                    link_count[link_of(c).lower()] = link_count.get(link_of(c).lower(), 0) + 1
            for c in children(ext_parent):
                if not adopted(c):
                    continue
                nm = name_of(c)
                if not nm:
                    continue
                kind = localname(c)
                path = f"{parent_path}.{kind}.{nm}"
                if link_count.get(link_of(c).lower(), 0) > 1:
                    rows.append((path, "DUPLICATE LINK",
                                 "another borrowed element is bound to the same source element"))
                    continue
                linked = link_of(c)
                if linked and linked.lower() not in src_links:
                    if nm.lower() in src_by_name:
                        rows.append((path, "REPLACED",
                                     "the source element with this name has another UUID"))
                    else:
                        rows.append((path, "NOT FOUND", "the source element is gone"))
                    continue
                if linked and linked.lower() in src_link_names:
                    src_nm = src_link_names[linked.lower()]
                    if src_nm and src_nm != nm:
                        rows.append((path, "RENAMED",
                                     f"renamed in the source: {nm} -> {src_nm}"))
                        continue
                if nm.lower() not in src_by_name and not linked:
                    rows.append((path, "NOT FOUND", "the source element is gone"))
                    continue
                if kind == "TabularSection" and nm.lower() in src_by_name:
                    check(path, c, src_by_name[nm.lower()])

        check(f"{type_name}.{obj_name}", ext_el, src_el)
        return rows

    def plan_sub_elements(type_name, obj_name, scope=None):
        """What the source has and the borrowed object does not — computed WITHOUT any
        write. Kind-keyed and case-insensitive; a same-named element of another kind is
        not treated as the same element (that is a NAME CONFLICT, reported separately)."""
        dir_name = CHILD_TYPE_DIR_MAP[type_name]
        obj_file = os.path.join(ext_dir, dir_name, f"{obj_name}.xml")
        plan = {"new_attrs": [], "new_ts": [], "new_cols": [], "obj_file": obj_file}
        if not os.path.isfile(obj_file):
            return plan
        src_file = os.path.join(cfg_dir, dir_name, f"{obj_name}.xml")
        if not os.path.isfile(src_file):
            return plan
        # Source validity is part of the preflight: a broken source must not half-apply.
        try:
            etree.parse(src_file, etree.XMLParser(remove_blank_text=True))
        except Exception as exc:
            print(f"Source {type_name}.{obj_name} is not readable XML: {exc} — nothing changed",
                  file=sys.stderr)
            sys.exit(1)
        try:
            etree.parse(obj_file, etree.XMLParser(remove_blank_text=True))
        except Exception as exc:
            print(f"Borrowed {type_name}.{obj_name} is not readable XML: {exc} — nothing changed",
                  file=sys.stderr)
            sys.exit(1)
        src = resolve_source_attributes(type_name, obj_name, None)
        scopes = scope if isinstance(scope, list) else ([scope] if scope else [])
        if scopes and not any(not sc.get("kind") for sc in scopes):
            # Union of the requested elements; an object-level scope keeps everything.
            attrs, sections = [], []
            seen_attrs, seen_sections = set(), set()
            for sc in scopes:
                if sc["kind"] in SUB_OBJECT_KINDS and sc["kind"] != "TabularSection":
                    for a in src["Attributes"]:
                        if (a["Name"] == sc["name"] and a.get("Kind") == sc["kind"]
                                and a["Name"].lower() not in seen_attrs):
                            seen_attrs.add(a["Name"].lower())
                            attrs.append(a)
                elif sc["kind"] == "TabularSection":
                    for ts in src["TabularSections"]:
                        if ts["Name"] != sc["name"]:
                            continue
                        key = ts["Name"].lower()
                        if key in seen_sections:
                            continue
                        seen_sections.add(key)
                        if sc.get("column"):
                            narrowed = dict(ts)
                            narrowed["Attributes"] = [a for a in ts["Attributes"]
                                                      if a["Name"] == sc["column"]]
                            sections.append(narrowed)
                        else:
                            sections.append(ts)
            src["Attributes"] = attrs
            src["TabularSections"] = sections
        existing = get_own_child_names_by_kind(obj_file)
        attr_names = existing.get("Attribute", set()) | existing.get("Dimension", set()) \
            | existing.get("Resource", set()) | existing.get("AddressingAttribute", set()) \
            | existing.get("AccountingFlag", set()) | existing.get("ExtDimensionAccountingFlag", set())
        for attr in src["Attributes"]:
            if attr["Name"].lower() not in attr_names:
                plan["new_attrs"].append(attr)
        for ts in src["TabularSections"]:
            if ts["Name"].lower() not in existing.get("TabularSection", set()):
                plan["new_ts"].append(ts)
                continue
            ts_cols = get_ts_column_names(obj_file, ts["Name"])
            missing = [c for c in ts["Attributes"] if c["Name"].lower() not in ts_cols]
            if missing:
                plan["new_cols"].append((ts["Name"], missing))
        return plan

    def merge_subelements_text(text, type_name, plan):
        """Pure text merge of the planned new attributes/tabular sections/columns."""
        for attr in plan["new_attrs"]:
            kind = attr.get("Kind") or "Attribute"
            text = insert_own_child(
                text, build_adopted_attribute_xml(attr["Name"], attr["Uuid"],
                                                  attr["TypeXml"], "\t\t\t", kind),
                kind, type_name)
        for ts in plan["new_ts"]:
            text = insert_own_child(
                text, build_adopted_tabular_section_xml(
                    ts["Name"], ts["Uuid"], ts["GeneratedTypes"], ts["Attributes"],
                    "\t\t\t"), "TabularSection", type_name)
        for ts_name, cols in plan["new_cols"]:
            start, end = _tabular_section_block(text, ts_name)
            if start is None:
                print(f"Tabular section {ts_name} disappeared — nothing changed",
                      file=sys.stderr)
                sys.exit(1)
            block = text[start:end]
            for col in cols:
                col_xml = build_adopted_attribute_xml(col["Name"], col["Uuid"], col["TypeXml"],
                                                 "\t\t\t")
                if re.search(r'<ChildObjects\s*/>', block):
                    block = re.sub(r'<ChildObjects\s*/>',
                                   "<ChildObjects>\r\n" + col_xml + "\r\n\t\t</ChildObjects>",
                                   block, count=1)
                else:
                    m = re.search(r'(?s)<ChildObjects>(.*?)</ChildObjects>', block)
                    if not m:
                        print(f"Tabular section {ts_name} has no ChildObjects — nothing changed",
                              file=sys.stderr)
                        sys.exit(1)
                    block = block[:m.end(1)] + "\r\n" + col_xml + block[m.end(1):]
            text = text[:start] + block + text[end:]
        return text

    def apply_sub_element_plan(type_name, plan):
        """Pure text merge: the object text is assembled in memory and written once with
        the file's own BOM/EOL. Nothing touches disk before the whole merge is ready."""
        obj_file = plan["obj_file"]
        try:
            with open(obj_file, encoding="utf-8-sig", newline="") as fh:
                text = fh.read()
        except OSError as exc:
            print(f"Cannot read {obj_file}: {exc} — nothing changed", file=sys.stderr)
            sys.exit(1)
        text = merge_subelements_text(text, type_name, plan)
        try:
            etree.fromstring(text.encode("utf-8"))
        except Exception as exc:
            print(f"Merged {obj_file} would not be valid XML: {exc} — nothing changed",
                  file=sys.stderr)
            sys.exit(1)
        write_or_die(obj_file, text)

    def actualize_sub_elements(type_name, obj_name, actualize, scope=None):
        """Report (and on -Actualize apply) source elements the borrowed object lacks."""
        plan = plan_sub_elements(type_name, obj_name, scope)
        notes = []
        added = (len(plan["new_attrs"]) + len(plan["new_ts"])
                 + sum(len(cols) for _ts, cols in plan["new_cols"]))
        for attr in plan["new_attrs"]:
            notes.append({"text": f"{attr.get('Kind') or 'Attribute'}.{attr['Name']} "
                                  f"is new in the source", "applied": bool(actualize)})
        for ts in plan["new_ts"]:
            notes.append({"text": f"TabularSection.{ts['Name']} is new in the source",
                          "applied": bool(actualize)})
        for ts_name, cols in plan["new_cols"]:
            for col in cols:
                notes.append({"text": f"TabularSection.{ts_name}.Column.{col['Name']} "
                                      f"is new in the source", "applied": bool(actualize)})
        if actualize and added:
            apply_sub_element_plan(type_name, plan)
        return added, notes


    def plan_controlled_methods(type_name, obj_name):
        """Compute (never write) the marker-aware resync of every module of the object.

        Returns a list of {path, raw, text, stats} — the batch commit writes them only
        after every object of the run has been planned and validated."""
        dir_name = CHILD_TYPE_DIR_MAP[type_name]
        plans = []
        for kind in MODULE_KINDS.get(type_name, ()):
            ext_module = os.path.join(ext_dir, dir_name, obj_name, "Ext", f"{kind}.bsl")
            src_module = os.path.join(cfg_dir, dir_name, obj_name, "Ext", f"{kind}.bsl")
            if not (os.path.isfile(ext_module) and os.path.isfile(src_module)):
                continue
            try:
                with open(ext_module, "rb") as fh:
                    raw = fh.read()
            except OSError as exc:
                print(f"Cannot read {ext_module}: {exc} — nothing changed", file=sys.stderr)
                sys.exit(1)
            ext_lines = read_bsl(ext_module)
            src_lines = read_bsl(src_module)
            if ext_lines is None or src_lines is None:
                continue
            new_lines, stats = resync.resync_module(ext_lines, src_lines)
            plans.append({"path": ext_module, "raw": raw,
                          "lines": new_lines, "stats": stats, "kind": kind})
        return plans

    def resolve_module_kinds(type_name):
        """Canonical Resolve-ModuleKinds: a single-module type always gets its module;
        a multi-module type only the kinds named by -Module (none otherwise)."""
        if no_module:
            return []
        allowed = MODULE_KINDS.get(type_name, ())
        if not allowed:
            return []
        if type_name in AUTO_MODULE_TYPES:
            return [allowed[0]]
        if not requested_modules:
            return []
        selected = [k for k in allowed if k in requested_modules]
        if not selected:
            warn(f"  Type {type_name} has none of the requested modules — skipped. "
                 f"Allowed: {', '.join(allowed)}")
        return selected

    def borrow_object_modules(type_name, obj_name):
        """Create empty module files of the type and mark them in the descriptor.

        Canonical rule: an empty module is created when the object is borrowed (or
        requested explicitly), never for a mass actualization; an existing module is
        never overwritten, and its property state is still marked."""
        dir_name = CHILD_TYPE_DIR_MAP[type_name]
        obj_file = os.path.join(ext_dir, dir_name, f"{obj_name}.xml")
        kinds = resolve_module_kinds(type_name)
        if not kinds:
            return []
        module_dir = ensure_within(ext_dir, os.path.join(ext_dir, dir_name, obj_name, "Ext"),
                                   "Module directory")
        # Negative preflight for EVERY module of the object BEFORE the first write: a
        # directory in place of Module.bsl cannot be replaced by a file, so the whole
        # call must refuse before the object file is touched.
        for kind in kinds:
            module_file = ensure_within(ext_dir, os.path.join(module_dir, f"{kind}.bsl"),
                                        "Module file")
            if os.path.isdir(module_file):
                print(f"Cannot create {module_file}: a directory occupies the module path "
                      f"— nothing changed", file=sys.stderr)
                sys.exit(1)
        created = []
        for kind in kinds:
            module_dir = ensure_within(ext_dir, os.path.join(ext_dir, dir_name, obj_name,
                                                             "Ext"), "Module directory")
            os.makedirs(module_dir, exist_ok=True)
            module_file = ensure_within(ext_dir, os.path.join(module_dir, f"{kind}.bsl"),
                                        "Module file")
            if os.path.isfile(module_file):
                info(f"  Preserved existing {kind}.bsl")
            else:
                write_or_die(module_file, "")
                info(f"  Created: {module_file}")
            # Canonical: the descriptor marks the module as extended even when the module
            # file already existed (the flag lives in the metadata, not in the file).
            set_property_state_flag(obj_file, kind)
            created.append(module_file)
        return created

    def borrow_object_shell(type_name, obj_name):
        """Borrow one object shell unless it is already in the extension; returns its file."""
        if type_name not in CHILD_TYPE_DIR_MAP:
            warn(f"  Unknown reference type: {type_name}.{obj_name}")
            return None
        if test_object_borrowed(type_name, obj_name):
            return os.path.join(ext_dir, CHILD_TYPE_DIR_MAP[type_name], f"{obj_name}.xml")
        src_file = os.path.join(cfg_dir, CHILD_TYPE_DIR_MAP[type_name], f"{obj_name}.xml")
        if not os.path.isfile(src_file):
            warn(f"  Source not found: {type_name}.{obj_name} (not in the configuration dump)")
            missing_exports.append(f"{type_name}.{obj_name}")
            return None
        src = read_source_object(type_name, obj_name)
        borrowed_xml = build_borrowed_object_xml(type_name, obj_name, src["Uuid"], src["Properties"])
        target_dir = ensure_within(ext_dir, os.path.join(ext_dir, CHILD_TYPE_DIR_MAP[type_name]),
                                   "Reference target directory")
        os.makedirs(target_dir, exist_ok=True)
        target_file = ensure_within(ext_dir, os.path.join(target_dir, f"{obj_name}.xml"),
                                    "Reference target file")
        write_or_die(target_file, borrowed_xml)
        add_to_child_objects(type_name, obj_name)
        borrowed_files.append(target_file)
        info(f"  Auto-borrowed: {type_name}.{obj_name}")
        return target_file

    def borrow_reference_shells(type_xmls):
        for rt in collect_reference_types(type_xmls):
            borrow_object_shell(rt["TypeName"], rt["ObjName"])

    def register_form_in_object(type_name, obj_name, form_name):
        dir_name = CHILD_TYPE_DIR_MAP[type_name]
        obj_file = os.path.join(ext_dir, dir_name, f"{obj_name}.xml")
        if not os.path.isfile(obj_file):
            warn(f"Parent object file not found: {obj_file} \u2014 form not registered in ChildObjects")
            return

        obj_parser = etree.XMLParser(remove_blank_text=False)
        obj_tree = etree.parse(obj_file, obj_parser)
        obj_root = obj_tree.getroot()

        obj_el = None
        for c in obj_root:
            if isinstance(c.tag, str):
                obj_el = c
                break
        if obj_el is None:
            warn(f"No type element in {obj_file} \u2014 form not registered")
            return

        child_objs = obj_el.find(f"{{{MD_NS}}}ChildObjects")
        if child_objs is None:
            child_objs = etree.SubElement(obj_el, f"{{{MD_NS}}}ChildObjects")
            # Set proper whitespace
            prev = child_objs.getprevious()
            if prev is not None:
                child_objs.tail = "\r\n\t"
                prev_tail = prev.tail or ""
                if not prev_tail.endswith("\t\t"):
                    prev.tail = "\r\n\t\t"

        # Dedup
        for c in child_objs:
            if isinstance(c.tag, str) and localname(c) == "Form" and (c.text or "") == form_name:
                warn(f"Form '{form_name}' already in ChildObjects of {type_name}.{obj_name}")
                return

        if len(child_objs) == 0 and not (child_objs.text and child_objs.text.strip()):
            child_objs.text = "\r\n\t\t"

        form_el = etree.Element(f"{{{MD_NS}}}Form")
        form_el.text = form_name
        insert_before_closing(child_objs, form_el, "\t\t\t")

        save_xml_bom(obj_tree, obj_file)
        info(f"  Registered form in: {obj_file}")

    # --- 11b. Collect DataPath references from source Form.xml ---
    def collect_form_data_paths(form_xml_path, root_name="Объект"):
        with open(form_xml_path, "r", encoding="utf-8-sig") as fh:
            content = fh.read()
        root = re.escape(root_name)

        first_level = {}
        deep_paths = []

        # Scan every data-binding tag (DataPath/TitleDataPath/FooterDataPath/HeaderDataPath/MultipleValue*)
        # for Объект.* references — picture-path tags carry picture indices, not data attributes.
        for tag in FORM_BINDING_DATA_TAGS:
            for m in re.finditer(r'<' + tag + r'>[^<]*\bОбъект\.(\w+(?:\.\w+)*)</' + tag + r'>', content):
                path = m.group(1)
                segments = path.split(".")
                seg0 = segments[0]
                if seg0 in STANDARD_FIELDS:
                    continue
                first_level[seg0] = True
                if len(segments) >= 2:
                    seg1 = segments[1]
                    if seg1 in STANDARD_FIELDS:
                        continue
                    seg2 = segments[2] if len(segments) >= 3 else None
                    deep_paths.append({"ObjectAttr": seg0, "SubAttr": seg1,
                                       "SubSubAttr": seg2, "Segments": segments})

        # Also scan <Field>Объект.X</Field> — object attributes referenced by filter/conditional-appearance
        # fields (and dynamic lists), not via a *DataPath binding (e.g. УдалитьЮрФизЛицо). Designer borrows these too.
        for m in re.finditer(r'<Field>[^<]*\b' + root + r'\.(\w+(?:\.\w+)*)</Field>', content):
            path = m.group(1)
            segments = path.split(".")
            seg0 = segments[0]
            if seg0 in STANDARD_FIELDS:
                continue
            first_level[seg0] = True
            if len(segments) >= 2:
                seg1 = segments[1]
                if seg1 in STANDARD_FIELDS:
                    continue
                seg2 = segments[2] if len(segments) >= 3 else None
                deep_paths.append({"ObjectAttr": seg0, "SubAttr": seg1, "SubSubAttr": seg2})

        # Deduplicate deep paths
        seen = set()
        unique_deep = []
        for dp in deep_paths:
            key = '.'.join(dp.get('Segments') or [dp['ObjectAttr'], dp['SubAttr']])
            if key not in seen:
                seen.add(key)
                unique_deep.append(dp)

        return {"FirstLevel": first_level, "DeepPaths": unique_deep}

    # --- 11c. Resolve source attributes and tabular sections ---
    def resolve_source_attributes(type_name, obj_name, first_level_names):
        # first_level_names: dict of names, or None for "all"
        CHILD_KINDS = ("Attribute", "Dimension", "Resource", "AddressingAttribute",
                       "AccountingFlag", "ExtDimensionAccountingFlag")
        fl_keys = None if first_level_names is None else {query_key(k) for k in first_level_names}
        want_ext_dim = (type_name == "ChartOfAccounts"
                        and (fl_keys is None or query_key("ExtDimensionTypes") in fl_keys
                             or query_key("ВидыСубконто") in fl_keys))
        dir_name = CHILD_TYPE_DIR_MAP[type_name]
        src_file = os.path.join(cfg_dir, dir_name, f"{obj_name}.xml")
        if not os.path.isfile(src_file):
            print(f"Source object not found: {src_file}", file=sys.stderr)
            sys.exit(1)

        src_parser = etree.XMLParser(remove_blank_text=True)
        src_tree = etree.parse(src_file, src_parser)
        src_root = src_tree.getroot()

        ns_strip = re.compile(r'\s+xmlns(?::\w+)?="[^"]*"')

        src_el = None
        for c in src_root:
            if isinstance(c.tag, str):
                src_el = c
                break
        if src_el is None:
            print(f"No metadata element in source: {src_file}", file=sys.stderr)
            sys.exit(1)

        child_objs = src_el.find(f"{{{MD_NS}}}ChildObjects")
        if child_objs is None:
            return {"Attributes": [], "TabularSections": [], "ExtraProps": {}}

        attrs = []
        tab_sections = []

        for child in child_objs:
            if not isinstance(child.tag, str):
                continue
            ln = localname(child)

            if ln in CHILD_KINDS:
                name_node = child.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Name")
                if name_node is None:
                    continue
                attr_name = (name_node.text or "").strip()
                if ln == "ExtDimensionAccountingFlag":
                    if not want_ext_dim:
                        continue
                elif fl_keys is not None and query_key(attr_name) not in fl_keys:
                    continue

                attr_uuid = child.get("uuid", "")
                type_node = child.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Type")
                type_xml = ""
                if type_node is not None:
                    type_xml = etree.tostring(type_node, encoding="unicode")
                    type_xml = ns_strip.sub("", type_xml)
                    type_xml = convert_ref_only_composite_type(type_xml)

                attrs.append({"Name": attr_name, "Uuid": attr_uuid, "TypeXml": type_xml,
                              "Kind": ln})

            elif ln == "TabularSection":
                name_node = child.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Name")
                if name_node is None:
                    continue
                ts_name = (name_node.text or "").strip()
                if fl_keys is not None and query_key(ts_name) not in fl_keys:
                    continue

                ts_uuid = child.get("uuid", "")

                # Extract GeneratedTypes from InternalInfo
                ts_gen_types = []
                ii_node = child.find(f"{{{MD_NS}}}InternalInfo")
                if ii_node is not None:
                    for gt in ii_node:
                        if isinstance(gt.tag, str) and localname(gt) == "GeneratedType":
                            gt_name = gt.get("name", "")
                            gt_category = gt.get("category", "")
                            tid_el = gt.find(f"{{{XR_NS}}}TypeId")
                            vid_el = gt.find(f"{{{XR_NS}}}ValueId")
                            ts_gen_types.append({
                                "Name": gt_name,
                                "Category": gt_category,
                                "TypeId": (tid_el.text or "") if tid_el is not None else "",
                                "ValueId": (vid_el.text or "") if vid_el is not None else "",
                            })

                # Extract ALL child attributes of TabularSection
                ts_attrs = []
                ts_child_objs = child.find(f"{{{MD_NS}}}ChildObjects")
                if ts_child_objs is not None:
                    for ts_child in ts_child_objs:
                        if not isinstance(ts_child.tag, str) or localname(ts_child) != "Attribute":
                            continue
                        ts_attr_name_el = ts_child.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Name")
                        if ts_attr_name_el is None:
                            continue
                        ts_attr_uuid = ts_child.get("uuid", "")
                        ts_type_node = ts_child.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Type")
                        ts_type_xml = ""
                        if ts_type_node is not None:
                            ts_type_xml = etree.tostring(ts_type_node, encoding="unicode")
                            ts_type_xml = ns_strip.sub("", ts_type_xml)
                        ts_attrs.append({
                            "Name": (ts_attr_name_el.text or "").strip(),
                            "Uuid": ts_attr_uuid,
                            "TypeXml": convert_ref_only_composite_type(ts_type_xml),
                        })

                tab_sections.append({
                    "Name": ts_name, "Uuid": ts_uuid,
                    "GeneratedTypes": ts_gen_types, "Attributes": ts_attrs,
                })

        # Extract extra Properties for main object enrichment
        extra_props = {}
        props_node = src_el.find(f"{{{MD_NS}}}Properties")
        if props_node is not None:
            props_to_extract = [
                "Hierarchical", "FoldersOnTop", "CodeLength", "DescriptionLength",
                "CodeType", "CodeAllowedLength", "NumberType", "NumberLength",
                "NumberAllowedLength", "NumberPeriodicity", "InformationRegisterPeriodicity",
                "WriteMode", "LanguageCode",
            ]
            for p_name in props_to_extract:
                p_node = props_node.find(f"{{{MD_NS}}}{p_name}")
                if p_node is not None:
                    extra_props[p_name] = (p_node.text or "").strip()
            # Owners: standard field "Owner" appears only when Owners is set (types with owners).
            owners_node = props_node.find(f"{{{MD_NS}}}Owners")
            if owners_node is not None and len(owners_node):
                owners_xml = etree.tostring(owners_node, encoding="unicode")
                extra_props["__OwnersXml"] = ns_strip.sub("", owners_xml)
            if type_name == "ChartOfAccounts":
                for p_name in ("ExtDimensionTypes", "MaxExtDimensionCount"):
                    p_node = props_node.find(f"{{{MD_NS}}}{p_name}")
                    if p_node is not None and (p_node.text or "").strip():
                        extra_props[p_name] = (p_node.text or "").strip()

        return {"Attributes": attrs, "TabularSections": tab_sections, "ExtraProps": extra_props}

    # --- 11d. Build adopted attribute XML ---
    def build_adopted_attribute_xml(name, source_uuid, type_xml, indent, kind="Attribute"):
        new_uuid_val = new_guid()
        lines = [
            f'{indent}<{kind} uuid="{new_uuid_val}">',
            f'{indent}\t<InternalInfo/>',
            f'{indent}\t<Properties>',
            f'{indent}\t\t<ObjectBelonging>Adopted</ObjectBelonging>',
            f'{indent}\t\t<Name>{name}</Name>',
            f'{indent}\t\t<Comment/>',
            f'{indent}\t\t<ExtendedConfigurationObject>{source_uuid}</ExtendedConfigurationObject>',
            f'{indent}\t\t{type_xml}',
            f'{indent}\t</Properties>',
            f'{indent}</{kind}>',
        ]
        return "\n".join(lines)

    # --- 11e. Build adopted tabular section XML ---
    def build_adopted_tabular_section_xml(ts_name, source_uuid, generated_types, child_attrs, indent):
        new_uuid_val = new_guid()
        lines = [f'{indent}<TabularSection uuid="{new_uuid_val}">']

        # InternalInfo with GeneratedTypes (new UUIDs, referencing source names)
        if generated_types:
            lines.append(f'{indent}\t<InternalInfo>')
            for gt in generated_types:
                new_tid = new_guid()
                new_vid = new_guid()
                lines.append(f'{indent}\t\t<xr:GeneratedType name="{gt["Name"]}" category="{gt["Category"]}">')
                lines.append(f'{indent}\t\t\t<xr:TypeId>{new_tid}</xr:TypeId>')
                lines.append(f'{indent}\t\t\t<xr:ValueId>{new_vid}</xr:ValueId>')
                lines.append(f'{indent}\t\t</xr:GeneratedType>')
            lines.append(f'{indent}\t</InternalInfo>')
        else:
            lines.append(f'{indent}\t<InternalInfo/>')

        lines.append(f'{indent}\t<Properties>')
        lines.append(f'{indent}\t\t<ObjectBelonging>Adopted</ObjectBelonging>')
        lines.append(f'{indent}\t\t<Name>{ts_name}</Name>')
        lines.append(f'{indent}\t\t<Comment/>')
        lines.append(f'{indent}\t\t<ExtendedConfigurationObject>{source_uuid}</ExtendedConfigurationObject>')
        lines.append(f'{indent}\t</Properties>')

        # ChildObjects with all attributes
        if child_attrs:
            lines.append(f'{indent}\t<ChildObjects>')
            for ca in child_attrs:
                ca_xml = build_adopted_attribute_xml(ca["Name"], ca["Uuid"], ca["TypeXml"], f"{indent}\t\t")
                lines.append(ca_xml)
            lines.append(f'{indent}\t</ChildObjects>')
        else:
            lines.append(f'{indent}\t<ChildObjects/>')

        lines.append(f'{indent}</TabularSection>')
        return "\n".join(lines)

    # --- 11f. Collect reference types from attribute Type XML strings ---
    def collect_reference_types(type_xmls):
        result = {}
        for type_xml in type_xmls:
            # cfg:CatalogRef.XXX, cfg:EnumRef.XXX, cfg:DocumentRef.XXX, etc.
            for m in re.finditer(r'cfg:(\w+)Ref\.(\w+)', type_xml):
                ref_prefix = m.group(1)
                obj_n = m.group(2)
                key = f"{ref_prefix}.{obj_n}"
                if key not in result:
                    result[key] = {"TypeName": ref_prefix, "ObjName": obj_n}
            # cfg:DefinedType.XXX
            for m in re.finditer(r'cfg:DefinedType\.(\w+)', type_xml):
                dt_name = m.group(1)
                key = f"DefinedType.{dt_name}"
                if key not in result:
                    result[key] = {"TypeName": "DefinedType", "ObjName": dt_name}
        return list(result.values())

    # --- 11g. Merge adopted attributes into existing extension object XML ---
    def merge_attributes_into_object(type_name, obj_name, attrs_to_add):
        dir_name = CHILD_TYPE_DIR_MAP[type_name]
        obj_file = os.path.join(ext_dir, dir_name, f"{obj_name}.xml")
        if not os.path.isfile(obj_file):
            warn(f"Cannot merge attributes: {obj_file} not found")
            return

        with open(obj_file, "r", encoding="utf-8-sig") as fh:
            obj_content = fh.read()

        # Collect existing attribute names for dedup (text-based)
        existing_names = set()
        for m in re.finditer(r'<Name>(\w+)</Name>', obj_content):
            existing_names.add(m.group(1))

        all_attr_xml = ""
        added = 0
        for attr in attrs_to_add:
            if attr["Name"] in existing_names:
                continue
            all_attr_xml += "\r\n" + build_adopted_attribute_xml(attr["Name"], attr["Uuid"], attr["TypeXml"], "\t\t\t")
            added += 1

        if added > 0:
            # Insert attributes — handle both <ChildObjects/> and <ChildObjects>...</ChildObjects>
            if re.search(r'<ChildObjects\s*/>', obj_content):
                obj_content = re.sub(r'<ChildObjects\s*/>', f"<ChildObjects>{all_attr_xml}\r\n\t\t</ChildObjects>", obj_content)
            else:
                obj_content = obj_content.replace("</ChildObjects>", f"{all_attr_xml}\r\n\t\t</ChildObjects>")
            save_text_bom(obj_file, obj_content)
            info(f"  Merged {added} attribute(s) into: {obj_file}")

    # --- 11g. Borrow a single sub-object (canonical Borrow-SubObject 3731-3771) ---
    def preflight_sub_object(type_name, obj_name, sub_kind, sub_name, col_name,
                             src_obj_name=None):
        """Validate one sub-object borrow without writing anything: the source element
        must exist, the extension must not already own a same-named element, and every
        reference-type shell must be present and parse. Returns the resolved source."""
        dir_name = CHILD_TYPE_DIR_MAP[type_name]
        src_obj_file_name = src_obj_name or obj_name
        src_file = os.path.join(cfg_dir, dir_name, f"{src_obj_file_name}.xml")
        if not os.path.isfile(src_file):
            print(f"Source object not found: {src_file}", file=sys.stderr)
            sys.exit(1)
        scope_names = {sub_name: True}
        if col_name:
            scope_names[col_name] = True
        resolved = resolve_source_attributes(type_name, src_obj_file_name, scope_names)
        key = query_key(sub_name)
        obj_file = os.path.join(ext_dir, dir_name, f"{obj_name}.xml")
        has_ext = os.path.isfile(obj_file)
        if sub_kind == "TabularSection":
            ts = next((t for t in resolved["TabularSections"]
                       if query_key(t["Name"]) == key), None)
            if ts is None:
                print(f"TabularSection '{sub_name}' not found in {type_name}.{obj_name}. "
                      f"Extension not changed", file=sys.stderr)
                sys.exit(1)
            col = None
            if col_name:
                col_key = query_key(col_name)
                col = next((a for a in ts["Attributes"]
                            if query_key(a["Name"]) == col_key), None)
                if col is None:
                    print(f"Attribute '{col_name}' not found in tabular section "
                          f"{type_name}.{obj_name}.{ts['Name']}. Extension not changed",
                          file=sys.stderr)
                    sys.exit(1)
            if has_ext and extension_child_is_own(obj_file, "TabularSection", ts["Name"]):
                print(f"Cannot borrow TabularSection '{ts['Name']}': the extension already "
                      f"has its own element with this name — nothing changed", file=sys.stderr)
                sys.exit(1)
            if col is not None:
                preflight_shells([col["TypeXml"]])
            return {"kind": sub_kind, "ts": ts, "col": col}
        attr = next((a for a in resolved["Attributes"]
                     if query_key(a["Name"]) == key and a.get("Kind") == sub_kind), None)
        if attr is None:
            print(f"{sub_kind} '{sub_name}' not found in {type_name}.{obj_name}. "
                  f"Extension not changed", file=sys.stderr)
            sys.exit(1)
        if has_ext and extension_child_is_own(obj_file, sub_kind, attr["Name"]):
            print(f"Cannot borrow {sub_kind} '{attr['Name']}': the extension already has "
                  f"its own element with this name — nothing changed", file=sys.stderr)
            sys.exit(1)
        preflight_shells([attr["TypeXml"]])
        return {"kind": sub_kind, "attr": attr, "col": None}

    def test_root_child_registered(type_name, obj_name):
        """Whether the object is listed in the root <ChildObjects> (names, case-insensitive)."""
        for child in child_objs_el:
            if (isinstance(child.tag, str) and localname(child) == type_name
                    and (child.text or "").strip().lower() == obj_name.lower()):
                return True
        return False

    def preflight_subsystem_chain(chain):
        """Validate the whole chain BEFORE the batch writes anything.

        Every level's source descriptor is read and parsed (XML + uuid), every level
        that already exists in the extension must be Adopted and bound to the same
        source uuid. The port's batch preflight promise — a bad item leaves the
        extension untouched — therefore holds for a malformed deep level too; the
        canonical pass only checks `Test-Path` of the source, so this is the local,
        stricter preflight, not an invented rollback.
        """
        plan = []
        for index in range(len(chain)):
            prefix = chain[:index + 1]
            shown = "Subsystem." + ".Subsystem.".join(prefix)
            ext_file = get_subsystem_rel_path(ext_dir, prefix)
            src_file = get_subsystem_rel_path(cfg_dir, prefix)
            if not os.path.isfile(src_file):
                print(f"Source object not found: {src_file}. Extension not changed",
                      file=sys.stderr)
                sys.exit(1)
            src = read_source_object_file(src_file, "Subsystem")
            if os.path.isfile(ext_file):
                try:
                    with open(ext_file, encoding="utf-8-sig", errors="replace") as fh:
                        text = fh.read()
                    root = etree.fromstring(text.encode("utf-8"))
                except Exception:
                    print(f"{shown} is not valid XML. Extension not changed", file=sys.stderr)
                    sys.exit(1)
                element = next((c for c in root if isinstance(c.tag, str)), None)
                props = element.find(f"{{{MD_NS}}}Properties") if element is not None else None
                belonging = (props.find(f"{{{MD_NS}}}ObjectBelonging")
                             if props is not None else None)
                if belonging is None or (belonging.text or "").strip() != "Adopted":
                    print(f"{shown} exists in the extension but is not borrowed (not "
                          f"Adopted). Extension not changed", file=sys.stderr)
                    sys.exit(1)
                link_node = props.find(f"{{{MD_NS}}}ExtendedConfigurationObject")
                link = (link_node.text or "").strip() if link_node is not None else ""
                if link and link.lower() != src["Uuid"].lower():
                    print(f"{shown} is bound to another source object ({link}), the source "
                          f"has {src['Uuid']} — not rebinding. Extension not changed",
                          file=sys.stderr)
                    sys.exit(1)
            plan.append({"Prefix": prefix, "ExtFile": ext_file, "IsNew": not os.path.isfile(ext_file),
                         "Source": src, "Name": chain[index]})
        return plan

    def borrow_subsystem_chain(plan):
        """Borrow a nested subsystem chain from a validated plan: ancestors as shells, each
        level registered in its parent (the top one in Configuration.xml). Existing levels
        are never rewritten, so a repeat is safe."""
        for index, item in enumerate(plan):
            ext_file = item["ExtFile"]
            prefix = item["Prefix"]
            if item["IsNew"]:
                borrowed_xml = build_borrowed_object_xml(
                    "Subsystem", item["Name"], item["Source"]["Uuid"],
                    item["Source"]["Properties"])
                os.makedirs(os.path.dirname(ext_file), exist_ok=True)
                save_text_bom(ext_file, borrowed_xml)
                set_property_state_flag(ext_file, "CommandInterface")
                reset_ext_subsystem_link_index()
                _ext_link_index.clear()
                borrowed_files.append(ext_file)
                info(f"  Created: {ext_file}")
            if index == 0:
                if not test_root_child_registered("Subsystem", prefix[0]):
                    add_to_child_objects("Subsystem", prefix[0])
            else:
                parent_file = get_subsystem_rel_path(ext_dir, prefix[:-1])
                register_child_in_subsystem(parent_file, prefix[-1])
            if not item["IsNew"]:
                info(f"  Already borrowed: Subsystem.{'.Subsystem.'.join(prefix)}")

    def borrow_sub_object(type_name, obj_name, sub_kind, sub_name, col_name,
                          pre_resolved=None, src_obj_name=None, src_sub_name=None):
        """Borrow one attribute/dimension/resource/flag, a tabular section, or a column of
        a borrowed tabular section — without touching any other child of the object.
        Everything is validated before the first write: a missing source element, a name
        collision with the extension's own element, and every reference-type shell the
        new element needs."""
        dir_name = CHILD_TYPE_DIR_MAP[type_name]
        obj_file = os.path.join(ext_dir, dir_name, f"{obj_name}.xml")
        src_obj_file_name = src_obj_name or obj_name
        src_file = os.path.join(cfg_dir, dir_name, f"{src_obj_file_name}.xml")
        if not os.path.isfile(src_file):
            print(f"Source object not found: {src_file}", file=sys.stderr)
            sys.exit(1)
        if not os.path.isfile(obj_file):
            # Canonical Ensure-ParentBorrowed: the object itself, without its children.
            info(f"  Parent object {type_name}.{obj_name} not yet borrowed — borrowing "
                 f"first...")
            src_obj = read_source_object(type_name, src_obj_file_name)
            info(f"  Source UUID: {src_obj['Uuid']}")
            preflight_dir(ext_dir, os.path.join(ext_dir, dir_name))
            os.makedirs(os.path.join(ext_dir, dir_name), exist_ok=True)
            write_or_die(obj_file, build_borrowed_object_xml(
                type_name, obj_name, src_obj["Uuid"], src_obj["Properties"]))
            add_to_child_objects(type_name, obj_name)
            borrowed_files.append(obj_file)
            info(f"  Created: {obj_file}")
        if pre_resolved is None:
            pre_resolved = preflight_sub_object(type_name, obj_name, sub_kind,
                                                src_sub_name or sub_name, col_name,
                                                src_obj_name=src_obj_name)
        if sub_kind == "TabularSection":
            ts = pre_resolved["ts"]
            col = pre_resolved["col"]
            with open(obj_file, encoding="utf-8-sig", newline="") as fh:
                text = fh.read()
            ts_start, ts_end = _tabular_section_block(text, ts["Name"])
            inserted_now = ts_start is None
            if ts_start is None:
                # Canonical: the tabular section is inserted empty first, then the column
                # is merged into it — here in ONE write, so a failure cannot leave a
                # half-borrowed section.
                text = insert_own_child(
                    text,
                    build_adopted_tabular_section_xml(
                        ts["Name"], ts["Uuid"], ts["GeneratedTypes"], [], "\t\t\t"),
                    "TabularSection", type_name)
                ts_start, ts_end = _tabular_section_block(text, ts["Name"])
                if ts_start is None:
                    print(f"Cannot insert TabularSection {ts['Name']} — nothing changed",
                          file=sys.stderr)
                    sys.exit(1)
            if col is None:
                # "Already borrowed" only when the section existed before this call.
                if not inserted_now:
                    info(f"  Already borrowed: TabularSection {ts['Name']}")
                    return
                if type_name in ("ChartOfCharacteristicTypes", "ChartOfAccounts",
                                 "ChartOfCalculationTypes"):
                    warn(f"  {type_name}: own attributes cannot be added to a borrowed "
                         f"tabular section of this kind — the platform rejects them on "
                         f"database update")
                elif type_name in ("BusinessProcess", "Task"):
                    warn(f"  {type_name}: own attributes in a borrowed tabular section "
                         f"are accepted only from platform 8.3.25")
                check_xml_or_die(text, obj_file)
                write_or_die(obj_file, text)
                info(f"  Borrowed TabularSection {ts['Name']} (no attributes): {obj_file}")
                return
            # Column of a borrowed (or just inserted) TS: dedupe by name, canonical.
            block = text[ts_start:ts_end]
            if re.search(r'<Name>' + re.escape(col["Name"]) + r'</Name>', block):
                info(f"  Already borrowed: Attribute {col['Name']} in "
                     f"TabularSection {ts['Name']}")
                return
            plan = {"new_attrs": [], "new_ts": [], "new_cols": [(ts["Name"], [col])]}
            merged = merge_subelements_text(text, type_name, plan)
            check_xml_or_die(merged, obj_file)
            preflight_shells([col["TypeXml"]])
            write_or_die(obj_file, merged)
            info(f"  Borrowed Attribute {col['Name']} in TabularSection {ts['Name']}")
            borrow_reference_shells([col["TypeXml"]])
            return
        # A direct child of the object: Attribute/Dimension/Resource/…/AccountingFlag.
        attr = pre_resolved["attr"]
        with open(obj_file, encoding="utf-8-sig", newline="") as fh:
            text = fh.read()
        if re.search(r'<' + re.escape(sub_kind) + r'\b[^>]*>(?:(?!</'
                     + re.escape(sub_kind) + r'>).)*?<Name>' + re.escape(attr["Name"])
                     + r'</Name>', text, re.S):
            info(f"  Already borrowed: {sub_kind} {attr['Name']}")
        else:
            text = insert_own_child(
                text, build_adopted_attribute_xml(attr["Name"], attr["Uuid"],
                                                  attr["TypeXml"], "\t\t\t", sub_kind),
                sub_kind, type_name)
            check_xml_or_die(text, obj_file)
            preflight_shells([attr["TypeXml"]])
            write_or_die(obj_file, text)
            info(f"  Borrowed {sub_kind} {attr['Name']}: {obj_file}")
        borrow_reference_shells([attr["TypeXml"]])

    def extension_child_is_own(obj_file, kind, name):
        """True when the extension's child of this kind/name is not adopted."""
        try:
            root = etree.parse(obj_file).getroot()
        except Exception:
            return True
        el = next((c for c in root if isinstance(c.tag, str)), None)
        co = el.find(f"{{{MD_NS}}}ChildObjects") if el is not None else None
        for c in (co if co is not None else []):
            if not isinstance(c.tag, str) or localname(c) != kind:
                continue
            nm = c.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Name")
            if nm is None or (nm.text or "").strip().lower() != name.lower():
                continue
            ob = c.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}ObjectBelonging")
            return ob is None or (ob.text or "").strip() != "Adopted"
        return False

    def preflight_shells(type_xmls):
        """Every reference type the new element needs must be present in the dump and
        parse — checked BEFORE the object file is written."""
        for rt in collect_reference_types(type_xmls):
            kind, name = rt["TypeName"], rt["ObjName"]
            if kind not in CHILD_TYPE_DIR_MAP:
                print(f"Unknown reference type {kind}.{name} — nothing changed",
                      file=sys.stderr)
                sys.exit(1)
            if test_object_borrowed(kind, name):
                continue
            src = os.path.join(cfg_dir, CHILD_TYPE_DIR_MAP[kind], f"{name}.xml")
            if not os.path.isfile(src):
                print(f"Source {kind}.{name} is missing from the dump — nothing changed",
                      file=sys.stderr)
                sys.exit(1)
            try:
                with open(src, encoding="utf-8-sig") as fh:
                    etree.fromstring(fh.read().encode("utf-8"))
            except Exception as exc:
                print(f"Source {kind}.{name} is not valid XML: {exc} — nothing changed",
                      file=sys.stderr)
                sys.exit(1)

    def check_xml_or_die(text, path):
        try:
            etree.fromstring(text.encode("utf-8"))
        except Exception as exc:
            print(f"Merged {path} would not be valid XML: {exc} — nothing changed",
                  file=sys.stderr)
            sys.exit(1)

    # --- 11h. Borrow main attribute orchestrator ---
    def borrow_main_attribute(type_name, obj_name, form_name, mode, form_path=None,
                              src_obj_name=None, src_form_name=None):
        src_obj_name = src_obj_name or obj_name
        src_form_name = src_form_name or form_name
        dir_name = CHILD_TYPE_DIR_MAP[type_name]
        info(f"Borrowing main attribute for {type_name}.{obj_name} (mode: {mode})...")

        is_common_form = type_name == "CommonForm"
        if form_path:
            src_form_xml_path = form_path
        elif type_name == "CommonForm":
            src_form_xml_path = os.path.join(cfg_dir, dir_name, obj_name, "Ext", "Form.xml")
        elif form_name:
            src_form_xml_path = os.path.join(cfg_dir, dir_name, src_obj_name, "Forms",
                                             src_form_name, "Ext", "Form.xml")
        else:
            # Borrowing a whole object's attributes: the form is only the source of the
            # DataPath list, so the paths come from the object view when there is no form.
            src_form_xml_path = os.path.join(cfg_dir, dir_name, f"{src_obj_name}.xml")
        main_attr_info = None
        main_root = "Объект"
        if os.path.isfile(src_form_xml_path):
            form_doc = etree.parse(src_form_xml_path, etree.XMLParser(remove_blank_text=True))
            main_attr_info = get_main_attribute_info(form_doc.getroot())
            if main_attr_info:
                main_root = main_attr_info["name"]

        # Step 1: first-level names (Form mode) and the full deep chain in both modes.
        first_level_names = None
        deep_paths = []
        if mode == "Form":
            if not os.path.isfile(src_form_xml_path):
                print(f"Source Form.xml not found: {src_form_xml_path}", file=sys.stderr)
                sys.exit(1)
            dp = collect_form_data_paths(src_form_xml_path, main_root)
            first_level_names = dp["FirstLevel"]
            deep_paths = dp["DeepPaths"]
            info(f"  Collected {len(first_level_names)} first-level DataPath references, "
                 f"{len(deep_paths)} deep paths")
        elif os.path.isfile(src_form_xml_path):
            deep_paths = collect_form_data_paths(src_form_xml_path, main_root)["DeepPaths"]
        else:
            info("  Mode All: borrowing all attributes and tabular sections")

        # Step 2: resolve source attributes
        resolved = resolve_source_attributes(type_name, obj_name, first_level_names)
        src_attrs = resolved["Attributes"]
        src_ts = resolved["TabularSections"]
        extra_props = resolved["ExtraProps"]
        info(f"  Resolved: {len(src_attrs)} attributes, {len(src_ts)} tabular section(s)")

        ts_names = {ts["Name"]: True for ts in src_ts}

        obj_file = ensure_within(ext_dir, os.path.join(ext_dir, dir_name, f"{obj_name}.xml"),
                                 "Object descriptor")
        if not os.path.isfile(obj_file):
            print(f"Object descriptor not found: {obj_file} (borrow the object first)",
                  file=sys.stderr)
            sys.exit(1)
        with open(obj_file, "r", encoding="utf-8-sig") as fh:
            obj_content = fh.read()

        # Dedup by the names actually present in ChildObjects (not a global <Name> scan:
        # adopted attributes are named below too).
        existing_child_names = get_own_child_names(obj_file)
        insert_attrs = [a for a in src_attrs if a["Name"] not in existing_child_names]
        insert_ts = [t for t in src_ts if t["Name"] not in existing_child_names]

        # Extra properties go into the object's OWN (first) Properties block only.
        # Missing ones take their source-order positions (v1.67): a second pass must not
        # push CodeLength above the existing Hierarchical/DescriptionLength.
        if extra_props:
            m_props = re.search(r'(?s)<Properties>(.*?)</Properties>', obj_content)
            if m_props:
                block = m_props.group(1)
                nl = "\r\n" if "\r\n" in block else "\n"
                lines = block.split(nl)
                # Source order of the object's properties (the same descriptor's sibling).
                src_order = []
                src_order_file = os.path.join(cfg_dir, dir_name, f"{obj_name}.xml")
                if os.path.isfile(src_order_file):
                    try:
                        ord_doc = etree.parse(src_order_file,
                                              etree.XMLParser(remove_blank_text=False))
                        ord_root = next((c for c in ord_doc.getroot()
                                         if isinstance(c.tag, str)), None)
                        if ord_root is not None:
                            ord_props = next((c for c in ord_root
                                              if localname(c) == "Properties"), None)
                            if ord_props is not None:
                                src_order = [localname(c) for c in ord_props
                                             if isinstance(c.tag, str)]
                    except etree.XMLSyntaxError:
                        src_order = []
                missing = [name for name in src_order
                           if name in extra_props and f"<{name}>" not in block]
                for name in extra_props:
                    if name not in missing and f"<{name}>" not in block:
                        missing.append(name)
                for name in missing:
                    insert_at = len(lines) - 1
                    if name in src_order:
                        rank = src_order.index(name)
                        for index, line in enumerate(lines):
                            lm = re.match(r'^\t\t\t<(?:\w+:)?([A-Za-z][A-Za-z0-9]*)>', line)
                            if not lm:
                                continue
                            child = lm.group(1)
                            if child in src_order and src_order.index(child) > rank:
                                insert_at = index
                                break
                    insert_at = max(0, min(insert_at, len(lines)))
                    lines.insert(insert_at, f"\t\t\t<{name}>{extra_props[name]}</{name}>")
                new_block = nl.join(lines)
                obj_content = (obj_content[:m_props.start(1)] + new_block
                               + obj_content[m_props.end(1):])

        # Step 3: insert each adopted node at its canonical position.
        for attr in insert_attrs:
            kind = attr.get("Kind") or "Attribute"
            attr_xml = build_adopted_attribute_xml(attr["Name"], attr["Uuid"],
                                                    attr["TypeXml"], "\t\t\t", kind)
            obj_content = insert_own_child(obj_content, attr_xml, kind, type_name)
        for ts in insert_ts:
            ts_xml = build_adopted_tabular_section_xml(
                ts["Name"], ts["Uuid"], ts["GeneratedTypes"], ts["Attributes"], "\t\t\t")
            obj_content = insert_own_child(obj_content, ts_xml, "TabularSection", type_name)

        with open(obj_file, "w", encoding="utf-8-sig", newline="") as fh:
            fh.write(obj_content)
        info(f"  Enriched object: {obj_file}")

        # A tabular section already in the extension gets the form's missing columns merged.
        for ts in src_ts:
            if ts["Name"] not in existing_child_names:
                continue
            if merge_columns_into_tabular_section(obj_file, ts["Name"], ts["Attributes"]) < 0:
                warn(f"  {ts['Name']}: name is taken in {type_name}.{obj_name}, but not by a "
                     f"tabular section — its attributes not borrowed")

        # Step 4: reference types, main-attribute columns and ExtDimensionTypes chart as shells.
        all_type_xmls = [a["TypeXml"] for a in src_attrs]
        for ts in src_ts:
            all_type_xmls.extend(a["TypeXml"] for a in ts["Attributes"])
        if main_attr_info:
            for m in re.finditer(r'(?s)<Columns>.*?</Columns>', main_attr_info["xml"]):
                all_type_xmls.append(m.group(0))
        borrow_reference_shells(all_type_xmls)
        if "ExtDimensionTypes" in extra_props:
            edm = re.match(r'^(\w+)\.(.+)$', str(extra_props["ExtDimensionTypes"]))
            if edm:
                borrow_object_shell(edm.group(1), edm.group(2))

        # Step 5: deep chains — each reference step borrows its target with the next attribute.
        if deep_paths:
            info(f"  Processing {len(deep_paths)} deep path(s)...")
            for dp in deep_paths:
                segments = dp.get("Segments") or [dp["ObjectAttr"], dp["SubAttr"]]
                if segments[0] in ts_names:
                    ts_info = next((t for t in src_ts if t["Name"] == segments[0]), None)
                    start_attr = next((a for a in (ts_info["Attributes"] if ts_info else [])
                                       if a["Name"] == segments[1]), None) if len(segments) > 1 else None
                    nxt = 2
                else:
                    start_attr = next((a for a in src_attrs if a["Name"] == segments[0]), None)
                    nxt = 1
                if not start_attr:
                    continue
                type_xml = start_attr["TypeXml"]
                for i in range(nxt, len(segments)):
                    if segments[i] in STANDARD_FIELDS:
                        break
                    target = resolve_single_ref_target(type_xml)
                    if not target:
                        break
                    merged = borrow_deep_target_attrs(target["type_name"], target["obj_name"],
                                                      [segments[i]])
                    if not merged:
                        break
                    type_xml = merged[0]["TypeXml"]

        info("  Main attribute borrowing complete")

    def borrow_deep_target_attrs(target_type_name, target_obj_name, sub_attr_names):
        """Borrow a deep-path target and its referenced sub-attributes; returns the
        merged source attributes so the chain walk can continue along their types."""
        borrow_object_shell(target_type_name, target_obj_name)
        if not test_object_borrowed(target_type_name, target_obj_name):
            return []
        sub_names = {sn: True for sn in sub_attr_names}
        sub_resolved = resolve_source_attributes(target_type_name, target_obj_name, sub_names)
        if not sub_resolved["Attributes"]:
            return []
        merge_attributes_into_object(target_type_name, target_obj_name, sub_resolved["Attributes"])
        borrow_reference_shells([sa["TypeXml"] for sa in sub_resolved["Attributes"]])
        return sub_resolved["Attributes"]

    def borrow_form(type_name, obj_name, form_name, borrow_main_attr=False,
                    src_obj_name=None, src_form_name=None):
        src_obj_name = src_obj_name or obj_name
        src_form_name = src_form_name or form_name
        dir_name = CHILD_TYPE_DIR_MAP[type_name]
        # A common form is the object itself: its descriptor and body sit directly under
        # CommonForms/<name>/, and the meta tag is <CommonForm>, not <Form>.
        is_common_form = type_name == "CommonForm"
        form_meta_tag = "CommonForm" if is_common_form else "Form"
        if is_common_form:
            form_meta_dir = os.path.join(ext_dir, dir_name)
            form_meta_file = os.path.join(form_meta_dir, f"{obj_name}.xml")
            form_xml_dir = os.path.join(ext_dir, dir_name, obj_name, "Ext")
        else:
            form_meta_dir = os.path.join(ext_dir, dir_name, obj_name, "Forms")
            form_meta_file = os.path.join(form_meta_dir, f"{form_name}.xml")
            form_xml_dir = os.path.join(form_meta_dir, form_name, "Ext")

        # 1. Read source form UUID
        form_uuid = read_source_form_uuid(type_name, obj_name, form_name,
                                          src_obj_name, src_form_name)
        info(f"  Source form UUID: {form_uuid}")

        # 2. Read source Form.xml
        src_form_xml_path = (
            os.path.join(cfg_dir, dir_name, src_obj_name, "Ext", "Form.xml")
            if is_common_form else
            os.path.join(cfg_dir, dir_name, src_obj_name, "Forms", src_form_name,
                         "Ext", "Form.xml"))
        if not os.path.isfile(src_form_xml_path):
            print(f"Source Form.xml not found: {src_form_xml_path}", file=sys.stderr)
            sys.exit(1)
        with open(src_form_xml_path, "r", encoding="utf-8-sig") as fh:
            src_form_content = fh.read()

        # 3. Generate form metadata XML.
        # If the wrapper was already borrowed, reuse its uuid so re-borrow is idempotent
        # (regenerating it would churn the form's identity on every rerun).
        existing_wrapper = form_meta_file
        new_form_uuid = ""
        if os.path.isfile(existing_wrapper):
            try:
                existing_root = etree.parse(existing_wrapper).getroot()
                for c in existing_root:
                    if isinstance(c.tag, str) and localname(c) == form_meta_tag:
                        new_form_uuid = c.get("uuid", "") or ""
                        break
            except Exception:
                new_form_uuid = ""
        if not new_form_uuid:
            new_form_uuid = new_guid()
        form_meta_lines = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            f'<MetaDataObject {XMLNS_DECL} version="{format_version}">',
            f'\t<{form_meta_tag} uuid="{new_form_uuid}">',
            '\t\t<InternalInfo/>',
            '\t\t<Properties>',
            '\t\t\t<ObjectBelonging>Adopted</ObjectBelonging>',
            f'\t\t\t<Name>{form_name}</Name>',
            '\t\t\t<Comment/>',
            f'\t\t\t<ExtendedConfigurationObject>{form_uuid}</ExtendedConfigurationObject>',
            '\t\t\t<FormType>Managed</FormType>',
            '\t\t</Properties>',
            f'\t</{form_meta_tag}>',
            '</MetaDataObject>',
        ]

        # 4. Create directories. -RenderOnly writes nothing at all: the descriptor would
        # be a borrow, and the whole point is a text snapshot of the current source.
        if not render_only():
            os.makedirs(form_meta_dir, exist_ok=True)
            # An existing descriptor is kept as is: rewriting it would be a mutation
            # before the risky path (a backup/conflict report) has had its chance,
            # and its uuid is reused anyway.
            if os.path.isfile(form_meta_file):
                info(f"  Preserved: {form_meta_file}")
            else:
                save_text_bom(form_meta_file, "\n".join(form_meta_lines))
                info(f"  Created: {form_meta_file}")

        # 5. Generate Form.xml with BaseForm
        src_form_parser = etree.XMLParser(remove_blank_text=False)
        src_form_tree = etree.parse(src_form_xml_path, src_form_parser)
        src_form_el = src_form_tree.getroot()

        # Link context: everything is read from the SOURCE form and the source object.
        _main_attr = get_main_attribute_info(src_form_el)
        _main_name = _main_attr['name'] if _main_attr else None
        cf_owner = resolve_common_form_owner(src_form_el) if is_common_form else None
        _attr_src = (cf_owner["type_name"], cf_owner["obj_name"]) \
            if cf_owner and cf_owner["kind"] == "Object" else (type_name, obj_name)
        if is_common_form and cf_owner is None:
            info("  Основной реквизит общей формы не ссылается на объект — "
                 "заимствуется только сам реквизит")
        try:
            _all = resolve_source_attributes(_attr_src[0], _attr_src[1], None)
        except SystemExit:
            _all = {"Attributes": [], "TabularSections": [], "ExtraProps": {}}
        _attr_uuids = {a['Name']: a['Uuid'] for a in _all['Attributes']}
        for _ts in _all['TabularSections']:
            for _c in _ts['Attributes']:
                _attr_uuids[f"{_ts['Name']}.{_c['Name']}"] = _c['Uuid']
        _obj_file = os.path.join(ext_dir, dir_name, f"{obj_name}.xml")
        _borrowed_names = get_own_child_names(_obj_file) if os.path.isfile(_obj_file) else set()
        link_ctx = build_link_context(src_form_el, _main_name, True, _borrowed_names,
                                      _attr_uuids)
        dropped_links = []

        # Borrowed form uses the extension's format version (not the source form's) — keeps the
        # extension uniform; otherwise the platform rejects the import on a version mismatch
        # (e.g. a 2.13 form inside a 2.17 extension). The platform upgrades the form to the root version.
        form_version = format_version

        src_auto_cmd = None
        form_props = []
        reached_visual = False
        for fc in src_form_el:
            if not isinstance(fc.tag, str):
                continue
            ln = localname(fc)
            if ln == "AutoCommandBar" and src_auto_cmd is None:
                reached_visual = True
                src_auto_cmd = fc
                continue
            if ln in ("ChildItems", "Events", "Attributes", "Commands", "Parameters", "CommandSet"):
                reached_visual = True
                continue
            if not reached_visual:
                # Form-level properties before AutoCommandBar (WindowOpeningMode, AutoFillCheck, etc.)
                form_props.append(decode_numeric_entities(etree.tostring(fc, encoding="unicode")))

        ns_strip_pattern = re.compile(r'\s+xmlns(?::\w+)?="[^"]*"')

        # AutoCommandBar: keep ChildItems (buttons with CommandName->0), Autofill->false
        auto_cmd_xml = ""
        if src_auto_cmd is not None:
            auto_cmd_xml = decode_numeric_entities(etree.tostring(src_auto_cmd, encoding="unicode"))
            auto_cmd_xml = ns_strip_pattern.sub("", auto_cmd_xml)
            auto_cmd_xml = re.sub(r'<CommandName>[^<]*</CommandName>', '<CommandName>0</CommandName>', auto_cmd_xml)
            auto_cmd_xml = auto_cmd_xml.replace('<Autofill>true</Autofill>', '<Autofill>false</Autofill>')
            # Strip ExcludedCommand (references to standard commands invalid in extension)
            auto_cmd_xml = re.sub(r'\s*<ExcludedCommand>[^<]*</ExcludedCommand>', '', auto_cmd_xml)
            # Strip data-binding tags whose root attribute isn't borrowed
            auto_cmd_xml = strip_form_bindings(auto_cmd_xml, borrow_main_attr, _main_name or 'Объект')
            auto_cmd_xml = remove_additional_column_functional_options(auto_cmd_xml)
            auto_cmd_xml = rewrite_choice_parameter_links(auto_cmd_xml, link_ctx, dropped_links)
            auto_cmd_xml = rewrite_type_links(auto_cmd_xml, link_ctx, dropped_links)

        # ChildItems: copy full tree, clean up base-config references
        child_items_xml = ""
        src_child_items = None
        for fc in src_form_el:
            if isinstance(fc.tag, str) and localname(fc) == "ChildItems":
                src_child_items = fc
                break

        if src_child_items is not None:
            child_items_xml = decode_numeric_entities(etree.tostring(src_child_items, encoding="unicode"))
            child_items_xml = ns_strip_pattern.sub("", child_items_xml)
            # Replace all CommandName values with 0
            child_items_xml = re.sub(r'<CommandName>[^<]*</CommandName>', '<CommandName>0</CommandName>', child_items_xml)
            # Strip data-binding tags whose root attribute isn't borrowed
            child_items_xml = strip_form_bindings(child_items_xml, borrow_main_attr, _main_name or 'Объект')
            # Strip ExcludedCommand in nested AutoCommandBars (references to standard commands invalid in extension)
            child_items_xml = re.sub(r'\s*<ExcludedCommand>[^<]*</ExcludedCommand>', '', child_items_xml)
            # Link/tooltip blocks: the path is an internal reference, not ordinary text.
            child_items_xml = remove_additional_column_functional_options(child_items_xml)
            child_items_xml = rewrite_choice_parameter_links(child_items_xml, link_ctx, dropped_links)
            child_items_xml = rewrite_type_links(child_items_xml, link_ctx, dropped_links)
            # Strip element-level Events
            child_items_xml = re.sub(r'\s*<Events>.*?</Events>', '', child_items_xml, flags=re.DOTALL)

            # Collect CommonPicture references from ChildItems and AutoCommandBar
            referenced_pictures = {}
            for name in re.findall(r'<xr:Ref>CommonPicture\.(\w+)</xr:Ref>', child_items_xml):
                referenced_pictures[name] = True
            if auto_cmd_xml:
                for name in re.findall(r'<xr:Ref>CommonPicture\.(\w+)</xr:Ref>', auto_cmd_xml):
                    referenced_pictures[name] = True

            # Auto-borrow referenced CommonPictures
            auto_borrowed_pics = []
            for pic_name in referenced_pictures:
                if render_only():
                    continue
                if not test_object_borrowed("CommonPicture", pic_name):
                    pic_src_file = os.path.join(cfg_dir, "CommonPictures", f"{pic_name}.xml")
                    if os.path.isfile(pic_src_file):
                        src = read_source_object("CommonPicture", pic_name)
                        borrowed_xml = build_borrowed_object_xml("CommonPicture", pic_name, src["Uuid"], src["Properties"])
                        target_dir = os.path.join(ext_dir, "CommonPictures")
                        os.makedirs(target_dir, exist_ok=True)
                        target_file = os.path.join(target_dir, f"{pic_name}.xml")
                        save_text_bom(target_file, borrowed_xml)
                        add_to_child_objects("CommonPicture", pic_name)
                        auto_borrowed_pics.append(pic_name)
                        borrowed_files.append(target_file)
                        info(f"  Auto-borrowed: CommonPicture.{pic_name}")
                    else:
                        warn(f"  CommonPicture.{pic_name} not found in source config — will strip from form")

            # Collect all borrowed CommonPictures for Picture stripping
            borrowed_pic_set = set()
            for co_child in child_objs_el:
                if isinstance(co_child.tag, str) and localname(co_child) == "CommonPicture":
                    borrowed_pic_set.add((co_child.text or "").strip())

            # Strip <Picture> blocks referencing non-borrowed CommonPictures (reverse order)
            pic_block_pattern = re.compile(r'\s*<Picture>\s*<xr:Ref>CommonPicture\.(\w+)</xr:Ref>.*?</Picture>', re.DOTALL)
            pic_matches = list(pic_block_pattern.finditer(child_items_xml))
            for pm in reversed(pic_matches):
                cp_name = pm.group(1)
                if cp_name not in borrowed_pic_set:
                    child_items_xml = child_items_xml[:pm.start()] + child_items_xml[pm.end():]
            # Strip StdPicture blocks (except Print)
            child_items_xml = re.sub(r'\s*<Picture>\s*<xr:Ref>StdPicture\.(?!Print\b)\w+</xr:Ref>.*?</Picture>', '', child_items_xml, flags=re.DOTALL)

            # Same Picture strip for AutoCommandBar
            if auto_cmd_xml:
                ac_pic_matches = list(pic_block_pattern.finditer(auto_cmd_xml))
                for pm in reversed(ac_pic_matches):
                    cp_name = pm.group(1)
                    if cp_name not in borrowed_pic_set:
                        auto_cmd_xml = auto_cmd_xml[:pm.start()] + auto_cmd_xml[pm.end():]
                auto_cmd_xml = re.sub(r'\s*<Picture>\s*<xr:Ref>StdPicture\.(?!Print\b)\w+</xr:Ref>.*?</Picture>', '', auto_cmd_xml, flags=re.DOTALL)

            # Auto-borrow StyleItems referenced in ChildItems
            referenced_styles = set()
            for m in re.finditer(r'ref="style:(\w+)"[^>]*kind="StyleItem"', child_items_xml):
                referenced_styles.add(m.group(1))
            for m in re.finditer(r'>style:(\w+)</\w+>', child_items_xml):
                referenced_styles.add(m.group(1))

            for style_name in referenced_styles - {n for n in referenced_styles
                                                   if n.upper() in PLATFORM_STYLE_ITEMS}:
                if render_only():
                    continue
                if not test_object_borrowed("StyleItem", style_name):
                    style_src_file = os.path.join(cfg_dir, "StyleItems", f"{style_name}.xml")
                    if os.path.isfile(style_src_file):
                        src = read_source_object("StyleItem", style_name)
                        borrowed_xml = build_borrowed_object_xml("StyleItem", style_name, src["Uuid"], src["Properties"])
                        target_dir = os.path.join(ext_dir, "StyleItems")
                        os.makedirs(target_dir, exist_ok=True)
                        target_file = os.path.join(target_dir, f"{style_name}.xml")
                        save_text_bom(target_file, borrowed_xml)
                        add_to_child_objects("StyleItem", style_name)
                        borrowed_files.append(target_file)
                        info(f"  Auto-borrowed: StyleItem.{style_name}")
                    else:
                        warn(f"  StyleItem.{style_name} not found in source config")
                        missing_exports.append(f"StyleItem.{style_name}")

            # Unresolved style references are stripped from both form parts: the platform
            # refuses to load Configuration.xml, and a style is not a data binding.
            borrowed_styles = set()
            for co_child in child_objs_el:
                if isinstance(co_child.tag, str) and localname(co_child) == "StyleItem":
                    borrowed_styles.add((co_child.text or "").strip())
            allowed_styles = borrowed_styles | {n for n in referenced_styles
                                                if n.upper() in PLATFORM_STYLE_ITEMS}
            missing_styles = {m.split(".", 1)[1] for m in missing_exports
                              if m.startswith("StyleItem.")}
            if not render_only():
                child_items_xml = strip_style_refs(child_items_xml, allowed_styles, missing_styles)
                if auto_cmd_xml:
                    auto_cmd_xml = strip_style_refs(auto_cmd_xml, allowed_styles, missing_styles)

            # Auto-borrow Enums + EnumValues referenced via DesignTimeRef
            referenced_enum_values = {}  # enum_name -> set of value_names
            for m in re.finditer(r'xr:DesignTimeRef">Enum\.(\w+)\.EnumValue\.(\w+)', child_items_xml):
                e_name, ev_name = m.group(1), m.group(2)
                if e_name not in referenced_enum_values:
                    referenced_enum_values[e_name] = set()
                referenced_enum_values[e_name].add(ev_name)

            for enum_name, needed_values in referenced_enum_values.items():
                if render_only():
                    continue
                if not test_object_borrowed("Enum", enum_name):
                    enum_src_file = os.path.join(cfg_dir, "Enums", f"{enum_name}.xml")
                    if os.path.isfile(enum_src_file):
                        # Read source Enum to find EnumValue UUIDs
                        src_enum_tree = etree.parse(enum_src_file, etree.XMLParser(remove_blank_text=False))
                        src_enum_root = src_enum_tree.getroot()
                        src_enum_el = None
                        for cn in src_enum_root:
                            if isinstance(cn.tag, str):
                                src_enum_el = cn
                                break

                        # Find needed EnumValues
                        ev_xmls = []
                        for ev_node in src_enum_el.iter():
                            if isinstance(ev_node.tag, str) and localname(ev_node) == "EnumValue":
                                ev_uuid = ev_node.get("uuid", "")
                                name_el = None
                                for props in ev_node:
                                    if isinstance(props.tag, str) and localname(props) == "Properties":
                                        for prop in props:
                                            if isinstance(prop.tag, str) and localname(prop) == "Name":
                                                name_el = prop
                                                break
                                if name_el is not None and (name_el.text or "").strip() in needed_values:
                                    new_ev_uuid = str(uuid.uuid4())
                                    ev_xmls.append(
                                        f'\t\t\t<EnumValue uuid="{new_ev_uuid}">\n'
                                        f'\t\t\t\t<InternalInfo/>\n'
                                        f'\t\t\t\t<Properties>\n'
                                        f'\t\t\t\t\t<ObjectBelonging>Adopted</ObjectBelonging>\n'
                                        f'\t\t\t\t\t<Name>{name_el.text.strip()}</Name>\n'
                                        f'\t\t\t\t\t<Comment/>\n'
                                        f'\t\t\t\t\t<ExtendedConfigurationObject>{ev_uuid}</ExtendedConfigurationObject>\n'
                                        f'\t\t\t\t</Properties>\n'
                                        f'\t\t\t</EnumValue>'
                                    )

                        # Build borrowed Enum with EnumValues
                        src_obj = read_source_object("Enum", enum_name)
                        borrowed_xml = build_borrowed_object_xml("Enum", enum_name, src_obj["Uuid"], src_obj["Properties"])
                        if ev_xmls:
                            ev_block = "\n".join(ev_xmls)
                            borrowed_xml = borrowed_xml.replace("<ChildObjects/>", f"<ChildObjects>\n{ev_block}\n\t\t</ChildObjects>")

                        target_dir = os.path.join(ext_dir, "Enums")
                        os.makedirs(target_dir, exist_ok=True)
                        target_file = os.path.join(target_dir, f"{enum_name}.xml")
                        save_text_bom(target_file, borrowed_xml)
                        add_to_child_objects("Enum", enum_name)
                        borrowed_files.append(target_file)
                        info(f"  Auto-borrowed: Enum.{enum_name} (with {len(ev_xmls)} EnumValue(s))")
                    else:
                        warn(f"  Enum.{enum_name} not found in source config")

        # Extract the <Form ...> opening tag from source text
        xml_decl = '<?xml version="1.0" encoding="UTF-8"?>'
        form_tag = f'<Form version="{form_version}">'
        m_decl = re.search(r'^(<\?xml[^?]*\?>)', src_form_content)
        if m_decl:
            xml_decl = m_decl.group(1)
        m_tag = re.search(r'(<Form[^>]*>)', src_form_content)
        if m_tag:
            form_tag = m_tag.group(1)

        # Build output
        parts = []
        parts.append(xml_decl)
        parts.append("\r\n")
        parts.append(form_tag)
        parts.append("\r\n")

        # Part 1: form properties + AutoCommandBar + ChildItems
        for prop_xml in form_props:
            prop_xml_clean = ns_strip_pattern.sub("", prop_xml)
            parts.append(f"\t{prop_xml_clean}\r\n")
        if auto_cmd_xml:
            parts.append(f"\t{auto_cmd_xml}\r\n")
        if child_items_xml:
            parts.append(f"\t{child_items_xml}\r\n")

        # Attributes: empty or with MainAttribute when borrow_main_attr
        if borrow_main_attr:
            obj_type_prefix = ""
            gt_list = GENERATED_TYPES.get(type_name, [])
            for g in gt_list:
                if g["category"] == "Object":
                    obj_type_prefix = g["prefix"]
                    break
            main_attr_type = f"cfg:{obj_type_prefix}.{obj_name}"
            parts.append("\t<Attributes>\r\n")
            parts.append('\t\t<Attribute name="\u041e\u0431\u044a\u0435\u043a\u0442" id="1000001">\r\n')
            parts.append(f"\t\t\t<Type><v8:Type>{main_attr_type}</v8:Type></Type>\r\n")
            parts.append("\t\t\t<MainAttribute>true</MainAttribute>\r\n")
            parts.append("\t\t\t<SavedData>true</SavedData>\r\n")
            parts.append("\t\t</Attribute>\r\n")
            parts.append("\t</Attributes>")
        else:
            parts.append("\t<Attributes/>")
        parts.append("\r\n")

        # BaseForm: same content, indented one more level
        parts.append(f'\t<BaseForm version="{form_version}">\r\n')

        for prop_xml in form_props:
            prop_xml_clean = ns_strip_pattern.sub("", prop_xml)
            parts.append(f"\t\t{prop_xml_clean}\r\n")
        if auto_cmd_xml:
            parts.append(f"\t\t{add_base_form_indent(auto_cmd_xml)}")
            parts.append("\r\n")
        if child_items_xml:
            parts.append(f"\t\t{add_base_form_indent(child_items_xml)}")
            parts.append("\r\n")

        # BaseForm Attributes: same as main section
        if borrow_main_attr:
            parts.append("\t\t<Attributes>\r\n")
            parts.append('\t\t\t<Attribute name="\u041e\u0431\u044a\u0435\u043a\u0442" id="1000001">\r\n')
            parts.append(f"\t\t\t\t<Type><v8:Type>{main_attr_type}</v8:Type></Type>\r\n")
            parts.append("\t\t\t\t<MainAttribute>true</MainAttribute>\r\n")
            parts.append("\t\t\t\t<SavedData>true</SavedData>\r\n")
            parts.append("\t\t\t</Attribute>\r\n")
            parts.append("\t\t</Attributes>")
        else:
            parts.append("\t\t<Attributes/>")
        parts.append("\r\n")
        parts.append("\t</BaseForm>\r\n")
        parts.append("</Form>")

        if dropped_links:
            warn(f"  Dropped {len(dropped_links)} unresolved form link path(s): "
                 f"{', '.join(sorted(set(dropped_links))[:3])}")

        form_text = "".join(parts)
        # -RenderOnly: the current source's Form.xml text for comparison with the borrowed
        # one. No descriptor, no module, no registration, no file at all.
        if _INTERNAL["render_only"]:
            return form_text

        # Dynamic-list data: the main attribute carries MainTable/QueryText when the list
        # is query-driven; without a manual query the tilde rule builds one from the form.
        if _main_attr and not borrow_main_attr:
            mt = re.search(r'<MainTable>([^<]*)</MainTable>', _main_attr['xml'])
            qt = re.search(r'(?s)<QueryText>(.*?)</QueryText>', _main_attr['xml'])
            dyn_list_forms.append({
                'file': None, 'main_name': _main_name or 'Объект',
                'manual': '<ManualQuery>true</ManualQuery>' in _main_attr['xml'],
                'main_table': mt.group(1).strip() if mt else '',
                'query': html.unescape(qt.group(1)) if qt else '',
            })

        if not is_common_form:
            form_xml_dir = os.path.join(form_meta_dir, form_name, "Ext")
        # The directory is a derived path: it is checked before it is created, so a
        # symlinked Ext cannot redirect the body outside the extension.
        form_xml_dir = ensure_within(ext_dir, form_xml_dir, "Borrowed form directory")
        os.makedirs(form_xml_dir, exist_ok=True)
        form_xml_file = ensure_within(ext_dir, os.path.join(form_xml_dir, "Form.xml"),
                                      "Borrowed form body")
        if os.path.isfile(form_xml_file) and _INTERNAL["rebuild"]:
            # -Rebuild replaces the extension's rendered body on purpose. The previous
            # file is kept as exact bytes BEFORE the rewrite; if the backup cannot be
            # written the run stops and the original stays as it was.
            try:
                with open(form_xml_file, "rb") as fh:
                    previous_raw = fh.read()
            except OSError as exc:
                print(f"Previous form body cannot be read: {form_xml_file}: {exc} — "
                      f"the original was not replaced", file=sys.stderr)
                sys.exit(1)
            art = write_conflict_artifact(
                ext_dir, f"{type_name}.{obj_name}.{form_name}",
                f"{type_name}.{obj_name}.{form_name}: Form.xml re-rendered (-Rebuild)",
                previous_raw, "Form.before.xml", "-Rebuild")
            conflict_entries.append((os.path.relpath(art, ext_dir),
                                     f"{type_name}.{obj_name}.{form_name}"))
            warn("  Form.xml existed: the previous body is kept byte-exact under "
                 ".cfe-borrow-conflicts")
        if os.path.isfile(form_xml_file) and not _INTERNAL["rebuild"]:
            info("  Preserved existing Form.xml (extension edits kept; use -Rebuild to re-render)")
            module_dir = os.path.join(form_xml_dir, "Form")
            os.makedirs(module_dir, exist_ok=True)
            module_bsl_file = os.path.join(module_dir, "Module.bsl")
            if not os.path.isfile(module_bsl_file):
                save_text_bom(module_bsl_file, "")
            register_form_in_object(type_name, obj_name, form_name)
            return [form_meta_file, form_xml_file, module_bsl_file]
        save_text_bom(form_xml_file, form_text)
        info(f"  Created: {form_xml_file}")
        if dyn_list_forms and dyn_list_forms[-1]['file'] is None:
            dyn_list_forms[-1]['file'] = form_xml_file

        # 6. Create empty Module.bsl — but NEVER overwrite an existing one (re-borrow must
        # not clobber user code added to the form module).
        module_dir = os.path.join(form_xml_dir, "Form")
        os.makedirs(module_dir, exist_ok=True)
        module_bsl_file = os.path.join(module_dir, "Module.bsl")
        if os.path.isfile(module_bsl_file):
            info("  Preserved existing Module.bsl")
        else:
            save_text_bom(module_bsl_file, "")
            info(f"  Created: {module_bsl_file}")
        # The flag reflects the fact of the module, existing or new (canonical comment).
        set_property_state_flag(form_meta_file, "Form")

        # 7. Register the form: a common form goes to Configuration.xml ChildObjects,
        # an object form goes to its owner's ChildObjects.
        if not render_only():
            if is_common_form:
                # The descriptor was just written, so the file check is not a borrow test:
                # add_to_child_objects dedups by (kind, name) itself.
                add_to_child_objects("CommonForm", form_name)
            else:
                register_form_in_object(type_name, obj_name, form_name)

        return [form_meta_file, form_xml_file, module_bsl_file]

    # --- 8b. Re-borrow: -Check reports link drift, -Actualize refreshes links only.
    # Own attributes, modules and form bodies are never rewritten here; a stale object is
    # reported instead of silently copied from the base configuration.
    def write_conflict_index(entries):
        """Index of every conflict report written in this run, inside the workspace."""
        if not entries:
            return None
        target_dir = ensure_within(ext_dir, os.path.join(ext_dir, ".cfe-borrow-conflicts"),
                                   "Conflict index directory")
        target = ensure_within(ext_dir, os.path.join(target_dir, "index.md"),
                               "Conflict index file")
        try:
            os.makedirs(target_dir, exist_ok=True)
            with open(target, "w", encoding="utf-8-sig", newline="") as fh:
                fh.write("# cfe-borrow: конфликты и сохранённые копии\n\n")
                by_kind = {}
                for rel, text in entries:
                    kind = text.split(".", 1)[0]
                    by_kind.setdefault(kind, []).append((rel, text))
                for kind in sorted(by_kind):
                    fh.write(f"## {kind}\n\n")
                    for rel, text in by_kind[kind]:
                        fh.write(f"- [{text}]({rel})\n")
                    fh.write("\n")
        except OSError as exc:
            print(f"Conflict index cannot be written: {target}: {exc}", file=sys.stderr)
            sys.exit(1)
        return target

    def render_form_fresh(type_name, obj_name, form_name):
        """Fresh Form.xml text of the source form through the single render path;
        progress goes to stderr so no temp files or stdout noise are produced."""
        prev_flag = _INTERNAL["render_only"]
        prev_stream = LOG_STREAM
        _INTERNAL["render_only"] = True
        set_log_stream(sys.stderr)
        try:
            text = borrow_form(type_name, obj_name, form_name, borrow_main_attr=False)
        finally:
            _INTERNAL["render_only"] = prev_flag
            set_log_stream(prev_stream)
        return text if isinstance(text, str) else None

    def source_form_name(dir_name, obj_name, link_uuid):
        """(source form name, kind) for a borrowed form descriptor: Match/Renamed/
        NoLink/Replaced/Missing, mirroring Resolve-FileIdentity over Forms/*.xml."""
        forms_dir = os.path.join(cfg_dir, dir_name, obj_name, "Forms")
        if not os.path.isdir(forms_dir):
            return None, "Missing"
        by_name = {}
        by_link = {}
        for name in sorted(os.listdir(forms_dir)):
            if not name.lower().endswith(".xml"):
                continue
            try:
                root = etree.parse(os.path.join(forms_dir, name)).getroot()
            except Exception:
                continue
            el = next((c for c in root if isinstance(c.tag, str)), None)
            if el is None:
                continue
            by_name[name[:-4]] = el.get("uuid", "")
            if el.get("uuid"):
                by_link[el.get("uuid", "").lower()] = name[:-4]
        if not link_uuid:
            return None, "NoLink"
        name = by_link.get(link_uuid.lower())
        if name:
            return name, "Match"
        return None, "Replaced"

    _object_renames = None

    def object_renames():
        """Extension object name -> source object name for adopted objects whose source
        was renamed (same uuid, different name). Canonical Convert-RenamedRefs map."""
        nonlocal _object_renames
        if _object_renames is not None:
            return _object_renames
        mapping = {}
        for child in list(child_objs_el):
            if not isinstance(child.tag, str) or localname(child) not in CHILD_TYPE_DIR_MAP:
                continue
            name = (child.text or "").strip()
            if not name:
                continue
            ext_file = os.path.join(ext_dir, CHILD_TYPE_DIR_MAP[localname(child)],
                                    f"{name}.xml")
            if not os.path.isfile(ext_file):
                continue
            try:
                el = next((c for c in etree.parse(ext_file).getroot()
                           if isinstance(c.tag, str)), None)
            except Exception:
                continue
            link = el.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}ExtendedConfigurationObject") \
                if el is not None else None
            uuid = (link.text or "").strip().lower() if link is not None else ""
            if not uuid:
                continue
            src_dir = os.path.join(cfg_dir, CHILD_TYPE_DIR_MAP[localname(child)])
            if not os.path.isdir(src_dir):
                continue
            for src_name in os.listdir(src_dir):
                if not src_name.lower().endswith(".xml"):
                    continue
                try:
                    sel = etree.parse(os.path.join(src_dir, src_name)).getroot()[0]
                except Exception:
                    continue
                if (sel.get("uuid") or "").lower() == uuid and sel_name_of(sel) != name:
                    mapping[name] = sel_name_of(sel)
                    break
        _object_renames = mapping
        return mapping

    def sel_name_of(el):
        nm = el.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Name")
        return (nm.text or "").strip() if nm is not None else ""

    _src_child_index = {}

    _ext_link_index = {}

    def ext_link_index(type_name, dir_path=""):
        """source uuid -> [extension object names] for one kind (canonical
        Get-ExtLinkIndex, 4255-4274: an in-memory memoized map, no disk cache).
        A nested subsystem is read from its own directory, so the cache key carries it."""
        kind_dir = dir_path or os.path.join(ext_dir, CHILD_TYPE_DIR_MAP.get(type_name, ""))
        cache_key = f"{type_name}|{os.path.abspath(kind_dir)}"
        if cache_key in _ext_link_index:
            return _ext_link_index[cache_key]
        index = {}
        if os.path.isdir(kind_dir):
            for name in sorted(os.listdir(kind_dir)):
                if not name.lower().endswith(".xml"):
                    continue
                try:
                    with open(os.path.join(kind_dir, name), encoding="utf-8-sig",
                              errors="replace") as fh:
                        root = etree.fromstring(fh.read().encode("utf-8"))
                except Exception:
                    continue
                el = next((c for c in root if isinstance(c.tag, str)), None)
                if el is None:
                    continue
                ob = el.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}ObjectBelonging")
                if ob is None or (ob.text or "").strip() != "Adopted":
                    continue
                ln = el.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}ExtendedConfigurationObject")
                nm = el.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Name")
                uuid = (ln.text or "").strip().lower() if ln is not None else ""
                if uuid and nm is not None:
                    index.setdefault(uuid, []).append((nm.text or "").strip())
        _ext_link_index[cache_key] = index
        return index

    def source_child_uuid_index(dir_path):
        """uuid -> source file name for one metadata kind directory (built once)."""
        if dir_path in _src_child_index:
            return _src_child_index[dir_path]
        index = {}
        if os.path.isdir(dir_path):
            for name in sorted(os.listdir(dir_path)):
                if not name.lower().endswith(".xml"):
                    continue
                try:
                    with open(os.path.join(dir_path, name), encoding="utf-8-sig",
                              errors="replace") as fh:
                        text = fh.read()
                except OSError:
                    continue
                for m in re.finditer(r'\buuid="([^"]+)"', text):
                    index.setdefault(m.group(1).lower(), name)
        _src_child_index[dir_path] = index
        return index

    def resolve_by_children(type_name, obj_name, obj_text):
        """No link in the extension: identify the source object by the links of its
        adopted children. Exactly one candidate resolves; none or several are NOT FOUND
        (no guessing, an ambiguous match is never applied)."""
        links = set()
        try:
            root = etree.fromstring(obj_text.encode("utf-8"))
        except Exception:
            return None, "unreadable object text"
        el = next((c for c in root if isinstance(c.tag, str)), None)
        if el is None:
            return None, "no metadata element"
        for sub in el.iter():
            if not isinstance(sub.tag, str):
                continue
            ln = sub.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}ExtendedConfigurationObject")
            if ln is not None and (ln.text or "").strip():
                links.add((ln.text or "").strip().lower())
        if not links:
            # Canonical Resolve-FileIdentity gives NoLink here: the object is matched by
            # name, and the link is restored from that file (with a caution note).
            by_name = os.path.join(cfg_dir, CHILD_TYPE_DIR_MAP[type_name], f"{obj_name}.xml")
            if os.path.isfile(by_name):
                return obj_name + ".xml", "by-name"
            return None, "no adopted child links and no source object with this name"
        dir_path = os.path.join(cfg_dir, CHILD_TYPE_DIR_MAP[type_name])
        index = source_child_uuid_index(dir_path)
        candidates = sorted({index[u] for u in links if u in index})
        if len(candidates) == 1:
            return candidates[0], None
        if not candidates:
            return None, "no source object contains the borrowed sub-objects"
        return None, f"ambiguous: {len(candidates)} source objects contain the borrowed sub-objects"

    def resolve_scope_name(scope):
        """Resolve a sub-object named by its SOURCE name to the extension name by link."""
        if not scope:
            return scope
        kind_dir = CHILD_TYPE_DIR_MAP.get(scope["type_name"])
        if not kind_dir:
            return scope
        obj_file = os.path.join(ext_dir, kind_dir, f"{scope['obj_name']}.xml")
        if not os.path.isfile(obj_file):
            return scope
        try:
            el = next((c for c in etree.parse(obj_file).getroot()
                       if isinstance(c.tag, str)), None)
        except Exception:
            return scope
        co = el.find(f"{{{MD_NS}}}ChildObjects") if el is not None else None
        candidates = [c for c in (co if co is not None else [])
                      if isinstance(c.tag, str) and localname(c) == scope["kind"]]
        names = []
        for c in candidates:
            nm = c.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Name")
            if nm is not None and (nm.text or "").strip():
                names.append((nm.text or "").strip())
        if scope["name"] in names:
            return scope
        src_obj = os.path.join(cfg_dir, kind_dir, f"{scope['obj_name']}.xml")
        if not os.path.isfile(src_obj):
            return scope
        src_uuid = ""
        try:
            sel = next((c for c in etree.parse(src_obj).getroot()
                        if isinstance(c.tag, str)), None)
            sco = sel.find(f"{{{MD_NS}}}ChildObjects") if sel is not None else None
            for sc in (sco if sco is not None else []):
                if not isinstance(sc.tag, str) or localname(sc) != scope["kind"]:
                    continue
                nm = sc.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Name")
                if nm is not None and (nm.text or "").strip() == scope["name"]:
                    src_uuid = (sc.get("uuid") or "").lower()
                    break
        except Exception:
            return scope
        if not src_uuid:
            return scope
        for c in candidates:
            ln = c.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}ExtendedConfigurationObject")
            nm = c.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Name")
            if ln is not None and (ln.text or "").strip().lower() == src_uuid:
                scope = dict(scope)
                scope["name"] = (nm.text or "").strip()
                return scope
        return scope

    def reborrow_scan(actualize, scope=None):
        child_objs_dirty = [False]
        # Canonical: -Object is a list of items, and an item may name an ancestor that a
        # previous item of the same run has already renamed (Convert-NestedItemName).
        scopes = [sc for sc in (scope if isinstance(scope, list) else [scope]) if sc]

        def conv_obj(type_name, obj_name):
            if type_name != "Subsystem":
                return obj_name
            return convert_nested_item_name(f"Subsystem.{obj_name}").split(".", 1)[1]

        def matching_object_scopes(type_name, obj_name):
            return [sc for sc in scopes if sc["type_name"] == type_name
                    and conv_obj(type_name, sc["obj_name"]).lower() == obj_name.lower()]

        def nested_in_scope(chain):
            current = convert_nested_item_name(
                "Subsystem." + ".Subsystem.".join(chain)).lower()
            for sc in scopes:
                if sc["type_name"] != "Subsystem" or not sc.get("hierarchy"):
                    continue
                wanted = convert_nested_item_name(
                    "Subsystem." + ".Subsystem.".join(sc["hierarchy"]))
                if wanted.lower() == current:
                    return True
            return False

        if actualize:
            wanted, err = plan_object_renames(ext_dir, cfg_dir, child_objs_el,
                                              CHILD_TYPE_DIR_MAP)
            if err:
                print(err, file=sys.stderr)
                sys.exit(1)
            if wanted:
                apply_object_renames(ext_dir, child_objs_el, wanted, CHILD_TYPE_DIR_MAP)
                child_objs_dirty[0] = True
                for kind, mapping in wanted.items():
                    for old, new in mapping.items():
                        if old != new:
                            print(f"  [RENAMED] {kind}.{old} -> {new}", file=sys.stderr)
                            if kind == "Subsystem":
                                # Nested display paths below the renamed level follow it.
                                set_nested_renamed(f"Subsystem.{old}", f"Subsystem.{new}")
                _object_renames = None
                _src_child_index.clear()
        drifted = 0
        checked = 0
        act_rows = []
        act_unresolved = []
        link_index = {}
        pending = []
        pending_modules = []

        def add_row(path, status=None, notes=None, optional=False):
            act_rows.append({"path": path, "status": status,
                             "notes": notes or [], "optional": optional})
        for child in list(child_objs_el):
            if not isinstance(child.tag, str):
                continue
            type_name = localname(child)
            if type_name not in CHILD_TYPE_DIR_MAP:
                continue
            obj_name = (child.text or "").strip()
            if not obj_name:
                continue
            obj_scopes = matching_object_scopes(type_name, obj_name)
            if scopes and not obj_scopes:
                continue
            dir_name = CHILD_TYPE_DIR_MAP[type_name]
            ext_file = os.path.join(ext_dir, dir_name, f"{obj_name}.xml")
            src_file = os.path.join(cfg_dir, dir_name, f"{obj_name}.xml")
            if not os.path.isfile(ext_file):
                add_row(f"{type_name}.{obj_name}", "NOT FOUND")
                continue
            try:
                ext_root = etree.parse(ext_file, etree.XMLParser(remove_blank_text=True)).getroot()
            except Exception as exc:
                if actualize:
                    # Actualization writes into this file: an unreadable object is a hard
                    # stop, not "nothing to do" (the -Check mode only reports it).
                    print(f"Cannot read {ext_file}: {exc} — nothing changed", file=sys.stderr)
                    sys.exit(1)
                warn(f"  [BROKEN] {type_name}.{obj_name}: {exc}")
                add_row(f"{type_name}.{obj_name}", "NOT FOUND",
                        [{"text": f"unreadable: {exc}", "applied": False}])
                drifted += 1
                continue
            ext_el = next((c for c in ext_root if isinstance(c.tag, str)), None)
            if ext_el is None:
                continue
            props = ext_el.find(f"{{{MD_NS}}}Properties")
            ob = props.find(f"{{{MD_NS}}}ObjectBelonging") if props is not None else None
            if ob is None or (ob.text or "") != "Adopted":
                continue
            checked += 1
            ext_link = props.find(f"{{{MD_NS}}}ExtendedConfigurationObject")
            ext_uuid = (ext_link.text or "").strip() if ext_link is not None else ""
            if ext_uuid:
                link_index.setdefault(ext_uuid.lower(), []).append((type_name, obj_name))
            # Renamed in the source: the batch pass at the start of -Actualize moved the
            # files and reported the rename; here only the verdict is recorded.
            src_by_uuid = (source_child_uuid_index(os.path.join(cfg_dir, dir_name))
                           .get(ext_uuid.lower()) if ext_uuid else None)
            if src_by_uuid and src_by_uuid[:-4] != obj_name:
                add_row(f"{type_name}.{obj_name}", "RENAMED",
                        [{"text": f"renamed in the source: {obj_name} -> "
                                  f"{src_by_uuid[:-4]}", "applied": bool(actualize)}])
                continue
            if not os.path.isfile(src_file):
                warn(f"  [MISSING SOURCE] {type_name}.{obj_name}: {src_file} — not refreshed")
                add_row(f"{type_name}.{obj_name}", "NOT FOUND",
                        [{"text": "the object is absent from the configuration dump", "applied": False}])
                drifted += 1
                continue
            try:
                src_root = etree.parse(src_file, etree.XMLParser(remove_blank_text=True)).getroot()
            except Exception as exc:
                # A broken source cannot be planned: in the writing mode the whole batch
                # stops before the first write (the check mode only reports it).
                if actualize:
                    print(f"Source {src_file} is not valid XML: {exc} — nothing changed",
                          file=sys.stderr)
                    sys.exit(1)
                warn(f"  [BROKEN SOURCE] {type_name}.{obj_name}: {exc}")
                drifted += 1
                continue
            src_el = next((c for c in src_root if isinstance(c.tag, str)), None)
            src_uuid = src_el.get("uuid", "") if src_el is not None else ""
            if src_uuid and ext_uuid and ext_uuid.lower() != src_uuid.lower():
                add_row(f"{type_name}.{obj_name}", "REPLACED",
                        [{"text": f"the source has an object with this name but another UUID "
                                  f"({src_uuid}): it is a different object, the extension is "
                                  f"not applied to it — not changed", "applied": False}])
                continue
            if ext_uuid.lower() == src_uuid.lower():
                # Everything below is planned, not written: the batch is committed only
                # after every object has been parsed and its merged XML validated.
                sub_plan = plan_sub_elements(type_name, obj_name, obj_scopes or None)
                sub_added = (len(sub_plan["new_attrs"]) + len(sub_plan["new_ts"])
                             + sum(len(cols) for _ts, cols in sub_plan["new_cols"]))
                module_plans = plan_controlled_methods(type_name, obj_name)
                ap = sum(pl["stats"]["applied"] for pl in module_plans)
                cf = sum(pl["stats"]["conflicts"] for pl in module_plans)
                if not actualize:
                    # Read-only drift report (the .ps1 prints it in the check mode).
                    for pl in module_plans:
                        if pl["stats"]["changed"]:
                            print(f"  [DRIFT] {type_name}.{obj_name}.{pl['kind']}: "
                                  f"{pl['stats']['applied']} controlled method(s) need "
                                  f"actualization, {pl['stats']['conflicts']} conflict(s)",
                                  file=sys.stderr)
                        if pl["stats"]["conflicts"]:
                            print(f"  [CONFLICT] {type_name}.{obj_name}.{pl['kind']}: "
                                  f"{pl['stats']['conflicts']} block(s) would be parked on "
                                  f"actualization", file=sys.stderr)
                checked += sum(pl["stats"]["checked"] for pl in module_plans)
                notes = []
                for attr in sub_plan["new_attrs"]:
                    notes.append({"text": f"{attr.get('Kind') or 'Attribute'}.{attr['Name']} "
                                          f"is new in the source", "applied": bool(actualize)})
                for ts in sub_plan["new_ts"]:
                    notes.append({"text": f"TabularSection.{ts['Name']} is new in the source",
                                  "applied": bool(actualize)})
                for ts_name, cols in sub_plan["new_cols"]:
                    for col in cols:
                        notes.append({"text": f"TabularSection.{ts_name}.Column.{col['Name']} "
                                              f"is new in the source",
                                      "applied": bool(actualize)})
                for path, status, why in element_verdicts(type_name, obj_name):
                    add_row(path, status, [{"text": why, "applied": False}])
                if ap:
                    notes.append({"text": f"{ap} controlled method(s) refreshed",
                                  "applied": bool(actualize)})
                if cf:
                    notes.append({"text": f"conflict: {cf} block(s) lost their anchor — "
                                          f"parked, decide manually", "applied": False})
                # Property/rename edits of existing adopted elements.
                try:
                    with open(ext_file, encoding="utf-8-sig", newline="") as fh:
                        obj_text = fh.read()
                except OSError as exc:
                    print(f"Cannot read {ext_file}: {exc} — nothing changed", file=sys.stderr)
                    sys.exit(1)
                form_only = bool(obj_scopes) and all(sc.get("kind") == "Form"
                                                     for sc in obj_scopes)
                if form_only:
                    # A form scope touches only that form: object properties, children,
                    # shells and renames stay as they are.
                    edit_text, edit_notes = obj_text, []
                else:
                    obj_shells, obj_renames = [], []
                    edit_text, edit_notes = plan_child_edits(obj_text, ext_el, src_el,
                                                         rename_map=object_renames(),
                                                         shells=obj_shells,
                                                         renames=obj_renames,
                                                         scope=obj_scopes or None)
                notes.extend(edit_notes)
                # Canonical: Actualize-BorrowedObject repairs the shell of ANY subsystem,
                # not only of a nested one (<Content/>, and CommandInterface from 2.19).
                if type_name == "Subsystem":
                    update_subsystem_shell_canon(ext_file, actualize,
                                                 format_rank_dump(obj_text), notes)
                # Canonical: informative notes never make a row outdated; the status is
                # computed by the report from the counted (non-Info) notes.
                counted_notes = [n for n in edit_notes if not n.get("info")]
                changed = bool(sub_added or ap or cf or counted_notes)
                if changed:
                    drifted += 1 if not actualize else 0
                # Notes are always attached (canonical prints them for any status); the
                # status itself comes from the report rules.
                add_row(f"{type_name}.{obj_name}", None, notes)
                if actualize and (sub_added or edit_notes):
                    pending.append({"type": type_name, "obj": obj_name,
                                    "obj_file": ext_file, "text": edit_text,
                                    "sub_plan": sub_plan, "changed_text": True,
                                    "shells": obj_shells, "renames": obj_renames})
                if actualize:
                    for pl in module_plans:
                        if pl["stats"]["changed"]:
                            pending_modules.append({
                                "path": pl["path"], "raw": pl["raw"], "lines": pl["lines"],
                                "stats": pl["stats"], "type": type_name, "obj": obj_name,
                                "kind": pl["kind"]})
                # A common form is the object itself: compare its own Ext/Form.xml.
                if type_name == "CommonForm":
                    cf_body = os.path.join(ext_dir, dir_name, obj_name, "Ext", "Form.xml")
                    fresh_cf = render_form_fresh(type_name, obj_name, obj_name)
                    if os.path.isfile(cf_body) and fresh_cf:
                        status_cf, notes_cf, _b = compare_borrowed_form(
                            read_text_file(cf_body), fresh_cf)
                        if status_cf:
                            notes_cf.append({"text": "Form.xml is kept as is: the platform "
                                                     "merges the source changes at runtime",
                                             "applied": False})
                            add_row(f"{type_name}.{obj_name}", status_cf, notes_cf)
                    info(f"  [ACTUAL] {type_name}.{obj_name}")
                    continue
                # Borrowed forms of this object: compare the extension body with a fresh
                # render of the source; -Actualize moves only the BaseForm baseline.
                forms_dir = os.path.join(ext_dir, dir_name, obj_name, "Forms")
                if os.path.isdir(forms_dir):
                    for form_file in sorted(os.listdir(forms_dir)):
                        if not form_file.lower().endswith(".xml"):
                            continue
                        form_name = form_file[:-4]
                        allowed_forms = {sc["name"] for sc in obj_scopes
                                         if sc.get("kind") == "Form" and sc.get("name")}
                        if allowed_forms and form_name not in allowed_forms:
                            continue
                        meta_path = os.path.join(forms_dir, form_file)
                        try:
                            meta_el = etree.parse(meta_path).getroot()[0]
                            mprops = meta_el.find(f"{{{MD_NS}}}Properties")
                            mob = mprops.find(f"{{{MD_NS}}}ObjectBelonging") \
                                if mprops is not None else None
                        except Exception:
                            continue
                        if mob is None or (mob.text or "") != "Adopted":
                            continue
                        ext_form_file = os.path.join(forms_dir, form_name, "Ext", "Form.xml")
                        if not os.path.isfile(ext_form_file):
                            add_row(f"{type_name}.{obj_name}.Form.{form_name}", "NOT FOUND",
                                    [{"text": f"the form is listed in the object, but "
                                              f"{ext_form_file} is missing in the extension — "
                                              f"not changed", "applied": False}])
                            continue
                        link_el = mprops.find(f"{{{MD_NS}}}ExtendedConfigurationObject")
                        form_link = (link_el.text or "").strip() if link_el is not None else ""
                        # A zero link is not a link: canonical Get-ElementLink treats it as
                        # absent and Add-MissingLink replaces the value in place.
                        if re.fullmatch(r"0{8}-0{4}-0{4}-0{4}-0{12}", form_link):
                            form_link = ""
                        src_form_name, ident = (
                            source_form_name(dir_name, obj_name, form_link))
                        if ident in ("Replaced", "Missing"):
                            add_row(f"{type_name}.{obj_name}.Form.{form_name}", "NOT FOUND",
                                    [{"text": "not found in the source by link or by name — "
                                              "not changed", "applied": False}])
                            continue
                        if ident == "NoLink":
                            # Canonical Add-MissingLink: the link is restored from the
                            # source form found by name (a zero link is replaced in place).
                            src_by_name = os.path.join(cfg_dir, dir_name, obj_name, "Forms",
                                                       f"{form_name}.xml")
                            src_uuid = ""
                            if os.path.isfile(src_by_name):
                                try:
                                    sel = etree.parse(src_by_name).getroot()[0]
                                    src_uuid = sel.get("uuid", "")
                                except Exception:
                                    src_uuid = ""
                            if not src_uuid:
                                add_row(f"{type_name}.{obj_name}.Form.{form_name}",
                                        "NOT FOUND",
                                        [{"text": "no ExtendedConfigurationObject in the "
                                                  "form and no source form with this name — "
                                                  "not changed", "applied": False}])
                                continue
                            note = {"text": f"ExtendedConfigurationObject: link restored "
                                            f"({src_uuid})", "applied": bool(actualize)}
                            add_row(f"{type_name}.{obj_name}.Form.{form_name}",
                                    "ACTUALIZED" if actualize else "OUTDATED", [note])
                            if actualize:
                                try:
                                    with open(meta_path, encoding="utf-8-sig",
                                              newline="") as fh:
                                        meta_now = fh.read()
                                except OSError as exc:
                                    print(f"Cannot read {meta_path}: {exc} — nothing changed",
                                          file=sys.stderr)
                                    sys.exit(1)
                                new_link = (f"<ExtendedConfigurationObject>{src_uuid}"
                                            f"</ExtendedConfigurationObject>")
                                if "<ExtendedConfigurationObject>" in meta_now:
                                    new_meta = re.sub(
                                        r"<ExtendedConfigurationObject>.*?"
                                        r"</ExtendedConfigurationObject>", new_link,
                                        meta_now, count=1)
                                elif "</Comment>" in meta_now:
                                    new_meta = meta_now.replace(
                                        "</Comment>", "</Comment>\r\n\t\t\t" + new_link, 1)
                                else:
                                    new_meta = meta_now.replace(
                                        "</Name>", "</Name>\r\n\t\t\t" + new_link, 1)
                                if src_uuid not in new_meta:
                                    print(f"Cannot restore the link in {meta_path} — "
                                          f"nothing changed", file=sys.stderr)
                                    sys.exit(1)
                                write_or_die(meta_path, new_meta)
                            continue
                        if src_form_name and src_form_name != form_name:
                            notes = [{"text": f"renamed in the source: {form_name} -> "
                                              f"{src_form_name}", "applied": bool(actualize)}]
                            add_row(f"{type_name}.{obj_name}.Form.{form_name}", "RENAMED",
                                    notes)
                            if not actualize:
                                continue
                            if actualize:
                                # Preflight before ANY mutation: the name must be a safe
                                # path segment/XML name, and neither the target descriptor
                                # nor the target body folder may already exist (canonical
                                # reports the collision; the port refuses the whole batch
                                # with no writes — documented stricter behaviour).
                                if (not src_form_name or src_form_name in (".", "..")
                                        or re.search(r'[\\/:*?"<>|\x00-\x1f]', src_form_name)):
                                    print(f"Refusing to rename the form to "
                                          f"{src_form_name!r}: not a safe name segment — "
                                          f"nothing changed", file=sys.stderr)
                                    sys.exit(1)
                                target_meta = os.path.join(forms_dir,
                                                           f"{src_form_name}.xml")
                                target_dir = os.path.join(forms_dir, src_form_name)
                                ensure_within(ext_dir, target_meta,
                                              "Renamed form descriptor")
                                ensure_within(ext_dir, target_dir,
                                              "Renamed form directory")
                                if os.path.exists(target_meta) or os.path.isdir(target_dir):
                                    print(f"cannot rename: form {src_form_name} already "
                                          f"exists in the extension — nothing changed",
                                          file=sys.stderr)
                                    sys.exit(1)
                                # Every reference file is planned and validated before the
                                # first write: no half-renamed extension is possible from a
                                # broken XML or an escaping path later in the scan.
                                planned_refs = form_rename_refs(
                                    ext_dir, f"{type_name}.{obj_name}.Form",
                                    form_name, src_form_name)
                                try:
                                    with open(meta_path, encoding="utf-8-sig",
                                              newline="") as fh:
                                        meta_now = fh.read()
                                except OSError as exc:
                                    print(f"Cannot read {meta_path}: {exc} — nothing changed",
                                          file=sys.stderr)
                                    sys.exit(1)
                                new_meta = re.sub(
                                    r'(<Name>)' + re.escape(form_name) + r'(</Name>)',
                                    r'\g<1>' + src_form_name + r'\g<2>', meta_now,
                                    count=1)
                                old_dir = os.path.join(forms_dir, form_name)
                                # Descriptor and body move first, then the owner's
                                # registration, then the extension-wide references.
                                write_or_die(target_meta, new_meta)
                                try:
                                    os.unlink(meta_path)
                                    if os.path.isdir(old_dir):
                                        shutil.move(old_dir, target_dir)
                                except OSError as exc:
                                    print(f"Cannot move the borrowed form: {exc} — PARTIAL: "
                                          f"the descriptor may already be renamed",
                                          file=sys.stderr)
                                    sys.exit(1)
                                reg_old = f"<Form>{form_name}</Form>"
                                reg_new = f"<Form>{src_form_name}</Form>"
                                try:
                                    with open(ext_file, encoding="utf-8-sig",
                                              newline="") as fh:
                                        obj_now = fh.read()
                                except OSError as exc:
                                    print(f"Cannot read {ext_file}: {exc} — PARTIAL: the "
                                          f"form was renamed already", file=sys.stderr)
                                    sys.exit(1)
                                if reg_old in obj_now:
                                    target_item = next((it for it in pending
                                                        if it["obj_file"] == ext_file), None)
                                    if target_item is not None:
                                        target_item["text"] = target_item["text"].replace(
                                            reg_old, reg_new, 1)
                                    else:
                                        write_or_die(ext_file,
                                                        obj_now.replace(reg_old, reg_new, 1))
                                for ref_path, ref_text in planned_refs:
                                    write_or_die(ref_path, ref_text)
                                    info(f"  Renamed references in "
                                         f"{os.path.relpath(ref_path, ext_dir)}")
                                mentions = find_name_mentions(ext_dir, [form_name])
                                for name, locs in mentions.items():
                                    shown = ", ".join(locs[:5])
                                    notes.append({"text": f"'{name}' is still mentioned in "
                                                          f"the code — fix by hand: {shown}",
                                                  "applied": False})
                                info(f"  [RENAMED] {type_name}.{obj_name}.Form.{form_name}"
                                     f" -> {src_form_name}")
                            continue
                        fresh = render_form_fresh(type_name, obj_name, form_name)
                        if then := None:
                            pass
                        if not fresh:
                            continue
                        try:
                            with open(ext_form_file, encoding="utf-8-sig", newline="") as fh:
                                ext_form_text = fh.read()
                        except OSError as exc:
                            print(f"Cannot read {ext_form_file}: {exc} — nothing changed",
                                  file=sys.stderr)
                            sys.exit(1)
                        status, form_notes, _baseline = compare_borrowed_form(ext_form_text, fresh)
                        if not status:
                            add_row(f"{type_name}.{obj_name}.Form.{form_name}", "UP-TO-DATE")
                            continue
                        # Canonical: Form.xml is kept as is — the platform merges the
                        # source form with the extension form at runtime, so rewriting the
                        # baseline here would freeze stale source content into the file.
                        form_notes.append({
                            "text": "Form.xml is kept as is: the platform merges the source "
                                    "changes at runtime", "applied": False})
                        add_row(f"{type_name}.{obj_name}.Form.{form_name}", status, form_notes)
                info(f"  [ACTUAL] {type_name}.{obj_name}")
                continue
            if not ext_uuid:
                # No link: the source object is identified by the links of its adopted
                # children. One candidate resolves; none or several stay NOT FOUND
                # (an ambiguous match is never guessed and never written).
                try:
                    with open(ext_file, encoding="utf-8-sig", newline="") as fh:
                        lost_text = fh.read()
                except OSError as exc:
                    print(f"Cannot read {ext_file}: {exc} — nothing changed", file=sys.stderr)
                    sys.exit(1)
                candidate, why = resolve_by_children(type_name, obj_name, lost_text)
                if candidate and why == "by-name":
                    src_path = os.path.join(cfg_dir, dir_name, candidate)
                    try:
                        cand_uuid = etree.parse(src_path).getroot()[0].get("uuid", "")
                    except Exception:
                        cand_uuid = ""
                    note = {"text": "the link is restored by name: if the source object was "
                                    "renamed and a new one was created under this name, the "
                                    "extension now refers to the new one — check",
                            "applied": bool(actualize)}
                    add_row(f"{type_name}.{obj_name}",
                            "ACTUALIZED" if actualize else "OUTDATED", [note])
                    if actualize and cand_uuid:
                        drifted += 1
                        pending.append({"type": type_name, "obj": obj_name,
                                        "obj_file": ext_file,
                                        "text": re.sub(
                                            r'(<Name>' + re.escape(obj_name) + r'</Name>)',
                                            '\\1\r\n\t\t\t<ExtendedConfigurationObject>'
                                            + cand_uuid + '</ExtendedConfigurationObject>',
                                            lost_text, count=1),
                                        "sub_plan": {"new_attrs": [], "new_ts": [],
                                                     "new_cols": [], "obj_file": ext_file},
                                        "changed_text": True})
                    continue
                if candidate:
                    src_name = candidate[:-4] if candidate.lower().endswith(".xml") else candidate
                    src_path = os.path.join(cfg_dir, dir_name, candidate)
                    try:
                        cand_uuid = etree.parse(src_path).getroot()[0].get("uuid", "")
                    except Exception:
                        cand_uuid = ""
                    notes = [{"text": f"no link in the extension; the borrowed sub-objects "
                                      f"are found in {src_name} of the source — the object was "
                                      f"renamed there", "applied": bool(actualize)}]
                    add_row(f"{type_name}.{obj_name}",
                            "ACTUALIZED" if actualize else "RENAMED", notes)
                    if actualize and cand_uuid:
                        drifted += 1
                        pending.append({"type": type_name, "obj": obj_name,
                                        "obj_file": ext_file,
                                        "text": re.sub(
                                            r'(<Name>' + re.escape(obj_name) + r'</Name>)',
                                            '\\1\r\n\t\t\t<ExtendedConfigurationObject>'
                                            + cand_uuid + '</ExtendedConfigurationObject>',
                                            lost_text, count=1),
                                        "sub_plan": {"new_attrs": [], "new_ts": [],
                                                     "new_cols": [], "obj_file": ext_file},
                                        "changed_text": True})
                    drifted += 1 if not actualize else 0
                    continue
                add_row(f"{type_name}.{obj_name}", "NOT FOUND",
                        [{"text": f"no ExtendedConfigurationObject — {why}; not changed",
                          "applied": False}])
                drifted += 1
                continue
            drifted += 1
            if not actualize:
                print(f"  [DRIFT] {type_name}.{obj_name}: link {ext_uuid or '(none)'} != source "
                      f"{src_uuid}", file=sys.stderr)
                add_row(f"{type_name}.{obj_name}", "OUTDATED",
                        [{"text": f"link {ext_uuid or '(none)'} != source {src_uuid}",
                          "applied": False}])
                continue
            with open(ext_file, encoding="utf-8-sig", errors="replace") as fh:
                text = fh.read()
            text = re.sub(r'<ExtendedConfigurationObject>[^<]*</ExtendedConfigurationObject>',
                          f"<ExtendedConfigurationObject>{src_uuid}</ExtendedConfigurationObject>",
                          text, count=1)
            with open(ext_file, "w", encoding="utf-8-sig", newline="") as fh:
                fh.write(text)
            info(f"  [ACTUALIZED] {type_name}.{obj_name}: link -> {src_uuid} (own content kept)")
            ck, ap, cf = resync_controlled_methods(type_name, obj_name, True)
            notes = [{"text": f"link {ext_uuid or '(none)'} -> {src_uuid}", "applied": True}]
            if ap:
                notes.append({"text": f"{ap} controlled method(s) refreshed", "applied": True})
            if cf:
                notes.append({"text": f"conflict: {cf} block(s) lost their anchor — parked",
                              "applied": False})
            add_row(f"{type_name}.{obj_name}", "ACTUALIZED" if not cf else "OUTDATED", notes)
        # --- Nested subsystems: identity by the link among the source siblings of the same
        # parent, registration of the whole chain, shell canon (v1.66/v1.69). A flat
        # ChildObjects walk cannot reach them, so they are enumerated by path.
        nested_swap_pending = []

        nested_swap_shown = {}

        def actualize_nested_display(display, ignore_scope=False):
            nonlocal drifted, checked
            parsed_n = split_borrow_item(display)
            if parsed_n["Error"] or not parsed_n.get("IsNestedSubsystem"):
                return
            if scopes and not ignore_scope and not nested_in_scope(parsed_n["Hierarchy"]):
                return
            loc = get_subsystem_location(parsed_n["Hierarchy"], ext_dir, cfg_dir)
            shown = loc["Display"]
            if shown in nested_swap_shown:
                # An object parked on a temporary name is reported under its logical path.
                shown = nested_swap_shown[shown]
            if not os.path.isfile(loc["ExtFile"]):
                add_row(shown, "NOT BORROWED")
                return
            try:
                with open(loc["ExtFile"], encoding="utf-8-sig", newline="") as fh:
                    nested_text = fh.read()
                nested_root = etree.fromstring(nested_text.encode("utf-8"))
            except Exception as exc:
                print(f"Cannot read {loc['ExtFile']}: {exc} — nothing changed",
                      file=sys.stderr)
                sys.exit(1)
            nested_el = next((c for c in nested_root if isinstance(c.tag, str)), None)
            nested_props = (nested_el.find(f"{{{MD_NS}}}Properties")
                            if nested_el is not None else None)
            nested_ob = (nested_props.find(f"{{{MD_NS}}}ObjectBelonging")
                         if nested_props is not None else None)
            if nested_ob is None or (nested_ob.text or "").strip() != "Adopted":
                add_row(shown, None, [{"text": f"{shown} is present but not borrowed "
                                               f"(not Adopted)", "applied": False}])
                return
            link_node = (nested_props.find(f"{{{MD_NS}}}ExtendedConfigurationObject")
                         if nested_props is not None else None)
            nested_link = (link_node.text or "").strip() if link_node is not None else ""
            dups = find_duplicate_subsystem_links(ext_dir, nested_link, loc["ExtFile"])
            if dups:
                add_row(shown, "DUPLICATE LINK",
                        [{"text": f"bound to the same source object as {', '.join(dups)} — "
                                  f"the platform does not load the extension; remove the "
                                  f"extra one by hand (both may hold data)", "applied": False}])
                return
            checked += 1
            leaf = loc["ObjName"]
            src_by_name = os.path.join(loc["SrcDir"], f"{leaf}.xml")
            src_uuid = read_descriptor_uuid(src_by_name) if os.path.isfile(src_by_name) else ""
            identity = "UpToDate" if (src_uuid and nested_link
                                      and src_uuid.lower() == nested_link.lower()) else ""
            renamed_source = ""
            if not identity:
                # Same link, another name among the source siblings: the source renamed it.
                if nested_link and os.path.isdir(loc["SrcDir"]):
                    for name in sorted(os.listdir(loc["SrcDir"])):
                        if not name.lower().endswith(".xml"):
                            continue
                        if read_descriptor_uuid(os.path.join(loc["SrcDir"], name)).lower() \
                                == nested_link.lower():
                            renamed_source = name[:-4]
                            identity = "Renamed"
                            break
                if not identity:
                    identity = "Replaced" if (src_uuid and nested_link) else "NoLink"
            cur_loc = loc
            notes = []
            if identity == "Renamed" and renamed_source and renamed_source != leaf:
                new_display = ("Subsystem." + ".Subsystem.".join(
                    list(loc["ParentHierarchy"] or []) + [renamed_source]))
                if actualize:
                    target_file = os.path.join(loc["Dir"], f"{renamed_source}.xml")
                    if os.path.isfile(target_file):
                        # The target name is occupied: the two objects swap names. The
                        # occupant is moved to a temporary name first (canonical).
                        tmp_name = "__swap_" + uuid.uuid4().hex[:8]
                        target_loc = {
                            "Chain": list(loc["ParentHierarchy"] or []) + [renamed_source],
                            "ObjName": renamed_source, "ExtFile": target_file,
                            "Dir": loc["Dir"], "ParentHierarchy": loc["ParentHierarchy"],
                            "ParentFile": loc["ParentFile"], "Display": new_display,
                        }
                        move_nested_subsystem_name(target_loc, renamed_source, tmp_name, ext_dir)
                        tmp_loc = {
                            "Chain": list(loc["ParentHierarchy"] or []) + [tmp_name],
                            "ObjName": tmp_name,
                            "ExtFile": os.path.join(loc["Dir"], f"{tmp_name}.xml"),
                            "Dir": loc["Dir"], "ParentHierarchy": loc["ParentHierarchy"],
                            "ParentFile": loc["ParentFile"],
                            "Display": "Subsystem." + ".Subsystem.".join(
                                list(loc["ParentHierarchy"] or []) + [tmp_name]),
                        }
                        set_nested_renamed(new_display, tmp_loc["Display"])
                        nested_swap_pending.append(tmp_loc["Chain"])
                        nested_swap_shown[tmp_loc["Display"]] = new_display
                    move_nested_subsystem_name(loc, leaf, renamed_source, ext_dir)
                    set_nested_renamed(shown, new_display)
                    reset_ext_subsystem_link_index()
                    _ext_link_index.clear()
                    _src_child_index.clear()
                    cur_loc = get_subsystem_location(
                        list(loc["ParentHierarchy"] or []) + [renamed_source], ext_dir, cfg_dir)
                    notes.append({"text": f"renamed: {shown} -> {new_display} (files, parent "
                                          f"ChildObjects, references in the extension XML)",
                                  "applied": True})
                    drifted += 1
                else:
                    notes.append({"text": f"renamed in the source: {shown} -> {new_display}",
                                  "applied": False})
            elif identity in ("Replaced", "NoLink"):
                add_row(shown, "REPLACED" if identity == "Replaced" else "NOT FOUND",
                        [{"text": ("the source has an object with this name but another UUID "
                                   f"({src_uuid}): it is a different object — not changed")
                                  if identity == "Replaced" else
                                  "the object is absent from the configuration dump — "
                                  "not changed", "applied": False}])
                return
            # Registration of the whole chain: the top level in Configuration.xml, every
            # level in its own parent.
            reg_chain = cur_loc["Chain"] if actualize else loc["Chain"]
            for index in range(len(reg_chain)):
                if index == 0:
                    if not test_root_child_registered("Subsystem", reg_chain[0]):
                        if actualize:
                            add_to_child_objects("Subsystem", reg_chain[0])
                            child_objs_dirty[0] = True
                            notes.append({"text": "registered in Configuration.xml "
                                                  "ChildObjects", "applied": True})
                        else:
                            notes.append({"text": "not registered in Configuration.xml "
                                                  "ChildObjects", "applied": False})
                else:
                    parent_file = get_subsystem_rel_path(ext_dir, reg_chain[:index])
                    if not os.path.isfile(parent_file):
                        notes.append({"text": f"parent subsystem file not found: "
                                              f"{parent_file}", "applied": False})
                        continue
                    if not test_child_in_subsystem(parent_file, reg_chain[index]):
                        if actualize:
                            register_child_in_subsystem(parent_file, reg_chain[index])
                            notes.append({"text": "registered in the parent ChildObjects",
                                          "applied": True})
                        else:
                            notes.append({"text": "not registered in the parent "
                                                  "ChildObjects", "applied": False})
            # Shell canon: an empty <Content/> and, from 2.19, the CommandInterface state.
            update_subsystem_shell_canon(cur_loc["ExtFile"], actualize,
                                         format_rank_dump(nested_text), notes)
            add_row(shown, "RENAMED" if identity == "Renamed" else None, notes)

        nested_displays = []
        for child in list(child_objs_el):
            if isinstance(child.tag, str) and localname(child) == "Subsystem":
                top = (child.text or "").strip()
                if top:
                    nested_displays.extend(get_nested_adopted_items([top], ext_dir))
        processed_nested = set()
        for display in nested_displays:
            # An ancestor renamed earlier in this run moved the whole subtree: the
            # candidate path is converted before it is used (canonical).
            current_display = convert_nested_item_name(display)
            processed_nested.add(current_display.lower())
            actualize_nested_display(current_display)
        # An explicit -Object may name a nested subsystem that is not borrowed yet: -Check
        # reports it, -Actualize borrows the chain (canonical dispatch).
        for sc in scopes:
            if sc["type_name"] != "Subsystem" or not sc.get("hierarchy"):
                continue
            scope_display = convert_nested_item_name(
                "Subsystem." + ".Subsystem.".join(sc["hierarchy"]))
            if scope_display.lower() in processed_nested:
                continue
            parsed_scope = split_borrow_item(scope_display)
            if parsed_scope["Error"] or not parsed_scope.get("IsNestedSubsystem"):
                continue
            chain_now = parsed_scope["Hierarchy"]
            leaf = get_subsystem_rel_path(ext_dir, chain_now)
            if actualize and not os.path.isfile(leaf):
                info(f"Borrowing {scope_display}...")
                borrow_subsystem_chain(preflight_subsystem_chain(list(chain_now)))
            else:
                actualize_nested_display(scope_display)
        # A name swap parks one object on a temporary name; it must get its own new name
        # even when it was not part of the requested scope (a temp name never stays).
        for tmp_chain in nested_swap_pending:
            tmp_display = "Subsystem." + ".Subsystem.".join(tmp_chain)
            if not os.path.isfile(get_subsystem_rel_path(ext_dir, tmp_chain)):
                continue
            if tmp_display in nested_renamed:
                continue
            # The parked object gets its own name even when it was not requested
            # (canonical tail: a temporary name never stays).
            actualize_nested_display(convert_nested_item_name(tmp_display), ignore_scope=True)


        for dirpath, _dirs, files in os.walk(ext_dir):
            if os.path.basename(dirpath) != "Forms":
                continue
            for name in sorted(files):
                if not name.lower().endswith(".xml"):
                    continue
                form_file = os.path.join(dirpath, name)
                try:
                    root = etree.parse(form_file, etree.XMLParser(remove_blank_text=True)).getroot()
                except Exception:
                    continue
                el = next((c for c in root if isinstance(c.tag, str)), None)
                props = el.find(f"{{{MD_NS}}}Properties") if el is not None else None
                if props is None:
                    continue
                ob = props.find(f"{{{MD_NS}}}ObjectBelonging")
                if ob is None or (ob.text or "") != "Adopted":
                    continue
                checked += 1
                link = props.find(f"{{{MD_NS}}}ExtendedConfigurationObject")
                if link is None or (link.text or "").strip():
                    continue
                warn(f"  [NO FORM LINK] {form_file}: form is not refreshed")
        # DUPLICATE LINK: two borrowed objects bound to the same source object — the
        # platform refuses to load the extension; which copy stays is a human decision.
        for link, owners in link_index.items():
            if len(owners) < 2:
                continue
            for type_name_, obj_name_ in owners:
                others = ", ".join(f"{t}.{o}" for t, o in owners
                                   if (t, o) != (type_name_, obj_name_))
                add_row(f"{type_name_}.{obj_name_}", "DUPLICATE LINK",
                        [{"text": f"bound to the same source as {others} — the platform "
                                  f"does not load the extension; remove the extra one by hand "
                                  f"(both may hold data)", "applied": False}])

        # NAME CONFLICT: an own sub-object shares its name with a source sub-object of the
        # same kind; the platform will not update the database («Уже существует объект…»).
        for child in child_objs_el:
            if not isinstance(child.tag, str) or localname(child) == "Language":
                continue
            t_name = localname(child)
            o_name = (child.text or "").strip()
            if not o_name or t_name not in CHILD_TYPE_DIR_MAP:
                continue
            ext_file = os.path.join(ext_dir, CHILD_TYPE_DIR_MAP[t_name], f"{o_name}.xml")
            src_file = os.path.join(cfg_dir, CHILD_TYPE_DIR_MAP[t_name], f"{o_name}.xml")
            if not (os.path.isfile(ext_file) and os.path.isfile(src_file)):
                continue
            try:
                ext_root = etree.parse(ext_file, etree.XMLParser(remove_blank_text=True)).getroot()
            except Exception:
                continue
            ext_el = next((c for c in ext_root if isinstance(c.tag, str)), None)
            if ext_el is None:
                continue
            ext_props = ext_el.find(f"{{{MD_NS}}}Properties")
            ext_ob = ext_props.find(f"{{{MD_NS}}}ObjectBelonging") if ext_props is not None else None
            if ext_ob is not None and (ext_ob.text or "") == "Adopted":
                continue          # borrowed: identity/status handled above
            try:
                src_root = etree.parse(src_file, etree.XMLParser(remove_blank_text=True)).getroot()
            except Exception:
                continue
            src_el = next((c for c in src_root if isinstance(c.tag, str)), None)
            if src_el is None:
                continue
            own_names = {}
            for sub in ext_el.iter():
                if not isinstance(sub.tag, str):
                    continue
                nm = next((x for x in sub.iter() if localname(x) == "Name"), None)
                if nm is not None and (nm.text or "").strip():
                    own_names.setdefault(localname(sub), set()).add((nm.text or "").strip().lower())
            for sub in src_el.iter():
                if not isinstance(sub.tag, str):
                    continue
                nm = next((x for x in sub.iter() if localname(x) == "Name"), None)
                if nm is None:
                    continue
                sn = (nm.text or "").strip()
                if sn and sn.lower() in own_names.get(localname(sub), set()):
                    add_row(f"{t_name}.{o_name}.{localname(sub)}.{sn}", "NAME CONFLICT",
                            [{"text": f"own {localname(sub)}: the source now has a "
                                      f"{localname(sub)} with this name ({sn}) — the platform "
                                      f"does not update the database («Уже существует объект с "
                                      f"именем …»); rename the own one by hand",
                              "applied": False}])
                    break

        if actualize and (pending or pending_modules):
            # 1. Plan: every merged object must be valid XML, and every write target
            #    (XML, module, conflict artifact) is confined and its directory exists
            #    or can be created — all before the first byte is written.
            for item in pending:
                merged = merge_subelements_text(item["text"], item["type"], item["sub_plan"])
                try:
                    etree.fromstring(merged.encode("utf-8"))
                except Exception as exc:
                    print(f"Merged {item['obj_file']} would not be valid XML: {exc} — "
                          f"nothing changed", file=sys.stderr)
                    sys.exit(1)
                item["merged"] = merged
                ensure_within(ext_dir, item["obj_file"], "Actualized object file")
            # Shells are staged here, with the rest of the batch: kind/source/target are
            # validated before any write, and an unknown shell type refuses the run.
            shell_plans = []
            for item in pending:
                for kind, name in item.get("shells", ()):
                    if kind not in CHILD_TYPE_DIR_MAP:
                        print(f"Unknown reference type {kind}.{name} — refusing to write "
                              f"anything", file=sys.stderr)
                        sys.exit(1)
                    if test_object_borrowed(kind, name):
                        continue
                    src_file = os.path.join(cfg_dir, CHILD_TYPE_DIR_MAP[kind],
                                            f"{name}.xml")
                    if not os.path.isfile(src_file):
                        print(f"Source {kind}.{name} is missing from the dump — refusing "
                              f"to write anything", file=sys.stderr)
                        sys.exit(1)
                    target_dir = ensure_within(
                        ext_dir, os.path.join(ext_dir, CHILD_TYPE_DIR_MAP[kind]),
                        "Shell directory")
                    target_file = ensure_within(
                        ext_dir, os.path.join(target_dir, f"{name}.xml"), "Shell file")
                    preflight_dir(ext_dir, os.path.dirname(target_file))
                    if os.path.exists(target_file):
                        continue
                    try:
                        src_obj = read_source_object(kind, name)
                    except SystemExit:
                        print(f"Source {kind}.{name} cannot be read — refusing to write "
                              f"anything", file=sys.stderr)
                        sys.exit(1)
                    except Exception as exc:
                        print(f"Source {kind}.{name} is not valid XML: {exc} — refusing to "
                              f"write anything", file=sys.stderr)
                        sys.exit(1)
                    payload = build_borrowed_object_xml(kind, name, src_obj["Uuid"],
                                                        src_obj["Properties"])
                    try:
                        parsed = etree.fromstring(payload.encode("utf-8"))
                    except Exception as exc:
                        print(f"Shell {kind}.{name} would not be valid XML: {exc} — "
                              f"refusing to write anything", file=sys.stderr)
                        sys.exit(1)
                    parsed_el = next((c for c in parsed if isinstance(c.tag, str)), None)
                    if parsed_el is None or not (parsed_el.get("uuid") or "").strip():
                        print(f"Shell {kind}.{name} has no uuid — refusing to write anything",
                              file=sys.stderr)
                        sys.exit(1)
                    shell_plans.append({"kind": kind, "name": name,
                                        "file": target_file, "xml": payload})
            # Rename propagation is planned here too: every affected file is read,
            # validated and its new bytes computed before any mutation.
            rename_plan = {}
            for item in pending:
                for rn in item.get("renames", ()):
                    form_prefix = rn.get("item_prefix", "")
                    for path, new_text in plan_form_data_paths(
                            ext_dir, item["type"], item["obj"], form_prefix,
                            {rn["old"]: rn["new"]}):
                        prev = rename_plan.get(path, {}).get("text")
                        base = prev if prev is not None else read_text_file(path)
                        if prev is None:
                            rename_plan[path] = {"text": base}
                        rename_plan[path]["text"] = apply_data_path_rename(
                            base, item["type"], item["obj"], form_prefix,
                            {rn["old"]: rn["new"]})
                    for path, new_text in plan_subobject_refs(
                            ext_dir, f"{item['type']}.{item['obj']}.{rn['kind']}",
                            {rn["old"]: rn["new"]}):
                        if path in rename_plan:
                            rename_plan[path]["text"] = new_text
                        else:
                            rename_plan[path] = {"text": new_text}
            artifact_specs = []
            for pl in pending_modules:
                ensure_within(ext_dir, pl["path"], "Actualized module file")
                if pl["stats"]["conflicts"]:
                    artifact_specs.append(pl)
            # 2. Backups first: a failed backup aborts before any XML or module change,
            #    so nothing has to be rolled back and "nothing changed" stays true.
            for pl in artifact_specs:
                write_conflict_artifact(
                    ext_dir, f"{pl['type']}.{pl['obj']}",
                    f"{pl['type']}.{pl['obj']}.{pl['kind']}: "
                    f"{pl['stats']['conflicts']} parked block(s)",
                    pl["raw"], f"{pl['kind']}.before.bsl", "actualization")
            # 3. Commit. An I/O failure here is reported as PARTIAL (never "nothing
            #    changed"): earlier files of this step are already written.
            written = []
            try:
                for sh in shell_plans:
                    write_text_like(sh["file"], sh["xml"])
                    add_to_child_objects(sh["kind"], sh["name"])
                    child_objs_dirty[0] = True
                    written.append(sh["file"])
                    print(f"  borrowed as a shell: {sh['kind']}.{sh['name']}",
                          file=sys.stderr)
                for item in pending:
                    write_text_like(item["obj_file"], item["merged"])
                    written.append(item["obj_file"])
                for pl in pending_modules:
                    if not pl["stats"]["changed"]:
                        continue
                    write_text_like(pl["path"], "\n".join(pl["lines"]) + "\n")
                    written.append(pl["path"])
                    info(f"  [ACTUALIZED] {pl['type']}.{pl['obj']}.{pl['kind']}")
                # Rename propagation: bytes were planned before any write.
                for path, entry in rename_plan.items():
                    write_text_like(path, entry["text"])
                    written.append(path)
            except WriteFailure as exc:
                # Truthful report: never "nothing changed" once bytes are on disk.
                print(f"Cannot write {exc.filename}: {exc.strerror}", file=sys.stderr)
                total = _WRITES[0]
                if total:
                    print(f"PARTIAL: {total} file(s) were written before the failure "
                          f"({len(written)} in this stage); the rest was not applied",
                          file=sys.stderr)
                else:
                    print("nothing was changed", file=sys.stderr)
                sys.exit(1)
        if actualize and child_objs_dirty[0]:
            # ChildObjects may have been renamed; the tree is saved once, at the end.
            save_xml_bom(tree, ext_resolved)
        if actualize and conflict_entries:
            write_conflict_index(conflict_entries)
        print()
        print("=== Actualization check ===" if not actualize else "=== Actualization ===")
        not_up_to_date = 0
        for row in act_rows:
            # Canonical Write-ActReport (4994-5021): an optional row with no notes and no
            # status is not shown at all; informative notes do not make a row outdated.
            if row.get("optional") and not row["notes"] and not row["status"]:
                continue
            status = row["status"]
            if not status:
                applied = [n for n in row["notes"] if n["applied"]]
                counted = [n for n in row["notes"] if not n.get("info")]
                if not counted:
                    status = "UP-TO-DATE"
                elif not actualize:
                    status = "OUTDATED"
                elif applied:
                    status = "ACTUALIZED"
                else:
                    status = "OUTDATED"
            if status != "UP-TO-DATE":
                not_up_to_date += 1
            if status in ("REPLACED", "NOT FOUND", "NAME CONFLICT", "DUPLICATE LINK"):
                act_unresolved.append(f"{row['path']} ({status.lower()})")
            print(f"[{status}] {row['path']}")
            for note in row["notes"]:
                print(f"    - {note['text']}")
        if act_unresolved:
            shown = ", ".join(act_unresolved[:5])
            if len(act_unresolved) > 5:
                shown += ", …"
            if actualize:
                warn(f"{len(act_unresolved)} element(s) left unresolved ({shown}): all other "
                     f"changes are applied; these need a decision")
            else:
                warn(f"{len(act_unresolved)} element(s) need a decision before actualization "
                     f"({shown}); nothing was changed")
        return 0

    if args.Check or args.Actualize:
        # -Actualize writes conflict artifacts: the workspace is checked here, before
        # any link/module/file is touched. -Check writes nothing, so it needs no workspace.
        if args.Actualize:
            conflict_workspace(ext_dir)
        if args.Check and args.Actualize:
            print("-Check and -Actualize cannot be combined", file=sys.stderr)
            sys.exit(1)
        scope = []
        if args.Object:
            for part in args.Object.split(";;"):
                item_text = part.strip()
                if not item_text:
                    continue
                parsed = split_borrow_item(item_text)
                if parsed["Error"]:
                    print(parsed["Error"], file=sys.stderr)
                    sys.exit(1)
                scope.append(
                    {"type_name": parsed["TypeName"], "obj_name": parsed["ObjName"],
                     "kind": parsed["SubKind"] or ("Form" if parsed["FormName"] else None),
                     "name": parsed["SubName"] or (parsed["FormName"] or ""),
                     "column": parsed["ColName"],
                     "hierarchy": parsed.get("Hierarchy")})
            # Canonical: the item list is converted after earlier renames, and ancestors
            # are processed before their descendants.
            scope = [resolve_scope_name(sc) for sc in scope]
            scope.sort(key=lambda sc: -len(sc.get("hierarchy") or []))
        sys.exit(reborrow_scan(args.Actualize, scope or None))

    # --- 8d. Preflight the conflict workspace BEFORE any write ---
    # A broken/symlinked workspace would otherwise be discovered only when a report is
    # written, i.e. after the parent object, the descriptor or a registration had already
    # been changed. Checked here: a bad workspace aborts with the tree untouched.
    conflict_workspace(ext_dir)

    # --- 9. Parse -Object into items ---
    if not args.Object:
        print("-Object is required to borrow (use -Check/-Actualize to scan links)", file=sys.stderr)
        sys.exit(1)
    items = []
    for part in args.Object.split(";;"):
        trimmed = part.strip()
        if trimmed:
            items.append(trimmed)

    if not items:
        print("No objects specified in -Object", file=sys.stderr)
        sys.exit(1)

    # --- 9b. Validate -BorrowMainAttribute ---
    borrow_main_attribute_mode = args.BorrowMainAttribute
    if borrow_main_attribute_mode is not None:
        if borrow_main_attribute_mode not in ("Form", "All"):
            print("-BorrowMainAttribute accepts 'Form' or 'All' (default: Form)", file=sys.stderr)
            sys.exit(1)
        # Validate: only with .Form. pattern
        has_form = any(".Form." in item or item.split(".", 1)[0] in ("CommonForm", "ОбщаяФорма")
                       for item in items)
        if not has_form:
            print("-BorrowMainAttribute requires a form in -Object (e.g. 'Catalog.X.Form.Y')", file=sys.stderr)
            sys.exit(1)

    # --- 9d. Validate -Module (canonical 957-985) ---
    requested_modules = []
    no_module = False
    if args.Module:
        for raw in re.split(r"[,;]", args.Module):
            kind = raw.strip()
            if not kind:
                continue
            if kind.lower() == "none":
                no_module = True
                continue
            canon = [k for k in MODULE_KIND_NAMES if k.lower() == kind.lower()]
            if not canon:
                print(f"Unknown module kind '{kind}'. Allowed: "
                      f"{', '.join(MODULE_KIND_NAMES)}, None", file=sys.stderr)
                sys.exit(1)
            if canon[0] not in requested_modules:
                requested_modules.append(canon[0])
        if no_module and requested_modules:
            print("-Module None cannot be combined with module kinds", file=sys.stderr)
            sys.exit(1)
    if (args.Check or args.Actualize) and (args.Module or args.BorrowMainAttribute):
        print("-Check and -Actualize cannot be combined with -Module or "
              "-BorrowMainAttribute", file=sys.stderr)
        sys.exit(1)

    def resolve_item_by_link(item):
        """Canonical Resolve-ItemByLink (4279-4330): the item may name an object, form or
        sub-object by its SOURCE name while the extension holds it under an older name.
        Returns the aliases: ``src_*`` are used for reading the configuration dump,
        ``ext_*`` for the extension tree. A source uuid bound to several extension objects
        is an error (a duplicate link would stop the extension from loading)."""
        parsed = split_borrow_item(item)
        result = {"item": item, "parsed": parsed,
                  "src_obj": parsed["ObjName"] if not parsed["Error"] else "",
                  "ext_obj": parsed["ObjName"] if not parsed["Error"] else "",
                  "src_sub": parsed["SubName"], "ext_sub": parsed["SubName"],
                  "src_form": parsed["FormName"], "ext_form": parsed["FormName"]}
        if parsed["Error"] or parsed["TypeName"] == "CommonForm":
            return result
        if parsed.get("IsNestedSubsystem"):
            resolved_item = resolve_nested_item_by_link(item, parsed, ext_dir, cfg_dir, info)
            if resolved_item is None:
                sys.exit(1)
            if resolved_item != item:
                parsed = split_borrow_item(resolved_item)
                result["parsed"] = parsed
                result["src_obj"] = result["ext_obj"] = parsed["ObjName"]
            return result
        type_name = parsed["TypeName"]
        dir_name = CHILD_TYPE_DIR_MAP[type_name]
        ext_kind_dir = os.path.join(ext_dir, dir_name)
        src_kind_dir = os.path.join(cfg_dir, dir_name)
        obj_name = parsed["ObjName"]
        src_obj = obj_name
        ext_obj = obj_name
        if test_object_borrowed(type_name, obj_name):
            # Borrowed under this name: find the SOURCE object behind its link.
            try:
                el = next((c for c in etree.parse(os.path.join(
                    ext_kind_dir, f"{obj_name}.xml")).getroot() if isinstance(c.tag, str)), None)
            except Exception:
                el = None
            link = el.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}ExtendedConfigurationObject") \
                if el is not None else None
            uuid = (link.text or "").strip().lower() if link is not None else ""
            if uuid:
                idx = source_child_uuid_index(src_kind_dir)
                if idx.get(uuid):
                    src_obj = os.path.basename(idx[uuid])[:-4]
        else:
            src_file = os.path.join(src_kind_dir, f"{obj_name}.xml")
            if os.path.isfile(src_file):
                try:
                    head = etree.parse(src_file).getroot()[0]
                    uuid = (head.get("uuid") or "").lower()
                except Exception:
                    uuid = ""
                if uuid:
                    ext_names = ext_link_index(type_name).get(uuid, [])
                    if len(ext_names) > 1:
                        print(f"{type_name}.{obj_name}: the extension already has several "
                              f"borrowed objects bound to this source object "
                              f"({', '.join(f'{type_name}.{n}' for n in ext_names)}) — the "
                              f"platform does not load such an extension; remove the extra "
                              f"one by hand. Extension not changed", file=sys.stderr)
                        sys.exit(1)
                    if len(ext_names) == 1:
                        ext_obj = ext_names[0]
                        info(f"{type_name}.{obj_name} is borrowed as "
                             f"{type_name}.{ext_obj} (renamed in the source)")
        result["src_obj"], result["ext_obj"] = src_obj, ext_obj
        # Sub-object: the source child's uuid may already be carried by another name,
        # including the case where the OBJECT itself was renamed in the source.
        if parsed["SubKind"]:
            try:
                sel = next((c for c in etree.parse(os.path.join(
                    src_kind_dir, f"{src_obj}.xml")).getroot()
                    if isinstance(c.tag, str)), None)
            except Exception:
                sel = None
            src_uuid = ""
            if sel is not None:
                sco = sel.find(f"{{{MD_NS}}}ChildObjects")
                for sc in (sco if sco is not None else []):
                    if not isinstance(sc.tag, str) or localname(sc) != parsed["SubKind"]:
                        continue
                    nm = sc.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Name")
                    if nm is not None and (nm.text or "").strip() == parsed["SubName"]:
                        src_uuid = (sc.get("uuid") or "").lower()
                        break
            if src_uuid:
                ext_file = os.path.join(ext_kind_dir, f"{ext_obj}.xml")
                try:
                    eel = next((c for c in etree.parse(ext_file).getroot()
                                if isinstance(c.tag, str)), None)
                except Exception:
                    eel = None
                eco = eel.find(f"{{{MD_NS}}}ChildObjects") if eel is not None else None
                for ec in (eco if eco is not None else []):
                    if not isinstance(ec.tag, str) or localname(ec) != parsed["SubKind"]:
                        continue
                    ob = ec.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}ObjectBelonging")
                    ln = ec.find(f"{{{MD_NS}}}Properties/"
                                 f"{{{MD_NS}}}ExtendedConfigurationObject")
                    nm = ec.find(f"{{{MD_NS}}}Properties/{{{MD_NS}}}Name")
                    if ob is None or (ob.text or "").strip() != "Adopted":
                        continue
                    if ln is not None and (ln.text or "").strip().lower() == src_uuid:
                        ext_sub = (nm.text or "").strip()
                        result["ext_sub"] = ext_sub
                        info(f"{type_name}.{ext_obj}.{parsed['SubKind']}."
                             f"{parsed['SubName']} is borrowed as {parsed['SubKind']} "
                             f"{ext_sub} (renamed in the source)")
                        break
        # Form: the source form uuid may already be carried by an older form name.
        if parsed["FormName"]:
            src_form_file = os.path.join(src_kind_dir, src_obj, "Forms",
                                         f"{parsed['FormName']}.xml")
            src_form_uuid = ""
            try:
                froot = etree.parse(src_form_file).getroot()[0]
                src_form_uuid = (froot.get("uuid") or "").lower()
            except Exception:
                src_form_uuid = ""
            if src_form_uuid:
                ext_forms = os.path.join(ext_kind_dir, ext_obj, "Forms")
                if os.path.isdir(ext_forms):
                    for name in sorted(os.listdir(ext_forms)):
                        if not name.lower().endswith(".xml"):
                            continue
                        try:
                            fmeta = etree.parse(os.path.join(ext_forms, name)).getroot()[0]
                            ln = fmeta.find(f"{{{MD_NS}}}Properties/"
                                            f"{{{MD_NS}}}ExtendedConfigurationObject")
                        except Exception:
                            continue
                        if ln is not None and \
                                (ln.text or "").strip().lower() == src_form_uuid:
                            old_name = name[:-4]
                            if old_name != parsed["FormName"]:
                                result["ext_form"] = old_name
                                info(f"{type_name}.{ext_obj}.Form.{parsed['FormName']} is "
                                     f"borrowed as Form {old_name} (renamed in the source)")
                            break
        return result

    # --- 9b2. Batch preflight of the list: every source object / form is validated
    # (present and parseable) BEFORE the first write, so a broken later item cannot
    # leave a partially borrowed extension. This covers avoidable source problems, not
    # I/O failures during the writes themselves.
    resolved_items = {}
    for item in items:
        resolved = resolve_item_by_link(item)
        if resolved["parsed"]["Error"]:
            print(resolved["parsed"]["Error"], file=sys.stderr)
            sys.exit(1)
        resolved_items[item] = resolved
    for item in items:
        parsed_item = resolved_items[item]["parsed"]
        if parsed_item.get("IsNestedSubsystem"):
            # The chain borrower validates every level itself (source file + link).
            continue
        t_name = parsed_item["TypeName"]
        o_name = resolved_items[item]["src_obj"]
        ext_name = resolved_items[item]["ext_obj"]
        d_name = CHILD_TYPE_DIR_MAP[t_name]
        src_obj_file = os.path.join(cfg_dir, d_name, f"{o_name}.xml")
        if not os.path.isfile(src_obj_file):
            print(f"Source object not found: {src_obj_file} — nothing changed",
                  file=sys.stderr)
            sys.exit(1)
        try:
            with open(src_obj_file, encoding="utf-8-sig") as fh:
                source_root = etree.fromstring(fh.read().encode("utf-8"))
        except Exception as exc:
            print(f"Source object {t_name}.{o_name} is not valid XML: {exc} — nothing "
                  f"changed", file=sys.stderr)
            sys.exit(1)
        if parsed_item["FormName"] or t_name == "CommonForm":
            f_name = (resolved_items[item]["src_form"] or o_name) \
                if parsed_item["FormName"] else o_name
            src_form_file = (os.path.join(cfg_dir, d_name, o_name, "Ext", "Form.xml")
                             if t_name == "CommonForm" else
                             os.path.join(cfg_dir, d_name, o_name, "Forms", f_name, "Ext",
                                          "Form.xml"))
            if not os.path.isfile(src_form_file):
                print(f"Source Form.xml not found: {src_form_file} — nothing changed",
                      file=sys.stderr)
                sys.exit(1)
            try:
                with open(src_form_file, encoding="utf-8-sig") as fh:
                    etree.fromstring(fh.read().encode("utf-8"))
            except Exception as exc:
                print(f"Source form {t_name}.{o_name}.Form.{f_name} is not valid XML: "
                      f"{exc} — nothing changed", file=sys.stderr)
                sys.exit(1)
        # Module paths: a directory where Module.bsl is expected cannot be replaced by a
        # file — refuse before the first object is written, not after its descriptor.
        ext_kind_dir = os.path.join(ext_dir, d_name, ext_name, "Ext")
        for kind in resolve_module_kinds(t_name):
            module_path = os.path.join(ext_kind_dir, f"{kind}.bsl")
            ensure_within(ext_dir, module_path, "Module file")
            if os.path.isdir(module_path):
                print(f"Cannot create {module_path}: a directory occupies the module path "
                      f"— nothing changed", file=sys.stderr)
                sys.exit(1)

    # --- 9c. Batch preflight: every sub-object of the list is resolved and validated
    # BEFORE the first write, so a missing element late in the list leaves the extension
    # untouched (canonical 5095-5118).
    sub_object_resolutions = {}
    chain_plans = {}
    for item in items:
        parsed = split_borrow_item(item)
        if parsed["Error"] is None and parsed.get("IsNestedSubsystem"):
            # The chain is fully validated here so a bad deep level cannot leave the
            # extension half-written when another item of the batch was already applied.
            chain_plans[item] = preflight_subsystem_chain(
                resolved_items[item]["parsed"]["Hierarchy"])
            continue
        if parsed["Error"] or not parsed["SubKind"] or parsed["FormName"]:
            continue
        resolved = resolved_items.get(item) or resolve_item_by_link(item)
        sub_object_resolutions[item] = preflight_sub_object(
            parsed["TypeName"], resolved["src_obj"], parsed["SubKind"], parsed["SubName"],
            parsed["ColName"], src_obj_name=resolved["src_obj"])

    # --- 10. Process each item ---
    borrowed_count = 0

    for item in items:
        resolved = resolved_items.get(item) or resolve_item_by_link(item)
        parsed = resolved["parsed"]
        type_name = parsed["TypeName"]
        obj_name = resolved["ext_obj"]
        form_name = resolved["ext_form"]
        src_obj_name = resolved["src_obj"]
        src_form_name = resolved["src_form"]
        if parsed.get("IsNestedSubsystem"):
            # Canonical Borrow-SubsystemChain: ancestors as shells, each level registered
            # in its parent; an existing level is never rewritten.
            borrow_subsystem_chain(chain_plans.get(item)
                                   or preflight_subsystem_chain(parsed["Hierarchy"]))
            borrowed_count += 1
            continue

        if parsed["SubKind"] and not form_name:
            # Canonical Borrow-SubObject: one child of the object, nothing else. When the
            # source child is already borrowed under an older name, the ECO is the same:
            # report it and touch nothing (no duplicate child).
            if resolved["ext_sub"] and resolved["ext_sub"] != parsed["SubName"]:
                info(f"  Already borrowed: {parsed['SubKind']} {resolved['ext_sub']}")
                borrowed_count += 1
                continue
            borrow_sub_object(type_name, obj_name, parsed["SubKind"], resolved["ext_sub"],
                              parsed["ColName"], sub_object_resolutions.get(item),
                              src_obj_name=src_obj_name,
                              src_sub_name=parsed["SubName"])
            borrowed_count += 1
            continue

        dir_name = CHILD_TYPE_DIR_MAP[type_name]

        if form_name:
            # --- Form borrowing ---
            info(f"Borrowing form {type_name}.{obj_name}.Form.{form_name}...")

            if not render_only():
                preflight_dir(ext_dir, os.path.join(ext_dir, dir_name, obj_name))
                preflight_dir(ext_dir, os.path.join(ext_dir, dir_name, obj_name, "Forms"))
            if render_only() or type_name == "CommonForm":
                pass
            elif not test_object_borrowed(type_name, obj_name):
                info(f"  Parent object {type_name}.{obj_name} not yet borrowed \u2014 borrowing first...")

                src = read_source_object(type_name, src_obj_name)
                info(f"  Source UUID: {src['Uuid']}")
                borrowed_xml = build_borrowed_object_xml(type_name, obj_name, src["Uuid"], src["Properties"])

                target_dir = os.path.join(ext_dir, dir_name)
                os.makedirs(target_dir, exist_ok=True)
                target_file = os.path.join(target_dir, f"{obj_name}.xml")
                save_text_bom(target_file, borrowed_xml)
                info(f"  Created: {target_file}")

                add_to_child_objects(type_name, obj_name)
                borrowed_files.append(target_file)

            has_bma = borrow_main_attribute_mode is not None
            rebuild_for_bma = False
            if has_bma:
                ex_form = os.path.join(ext_dir, dir_name, obj_name, "Forms", form_name,
                                       "Ext", "Form.xml")
                if os.path.isfile(ex_form):
                    ex_text = read_text_file(ex_form)
                    if "<MainAttribute>true</MainAttribute>" not in ex_text:
                        if test_form_unedited(ex_text):
                            info("  The form has no edits of the extension — rebuilt with "
                                 "its main attribute")
                            rebuild_for_bma = True
                        else:
                            warn("  The form is already borrowed without its main attribute "
                                 "and has edits of the extension; Form.xml is kept, so the "
                                 "attributes below are borrowed into the object but the form "
                                 "does not show them")
            prev_rebuild = _INTERNAL["rebuild"]
            if rebuild_for_bma:
                _INTERNAL["rebuild"] = True
            try:
                form_files = borrow_form(type_name, obj_name, form_name,
                                         borrow_main_attr=has_bma,
                                         src_obj_name=src_obj_name,
                                         src_form_name=src_form_name)
            finally:
                _INTERNAL["rebuild"] = prev_rebuild
            if isinstance(form_files, str):
                sys.stdout.write(form_files)
                sys.stdout.flush()
                form_files = []
            borrowed_files.extend(form_files)
            borrowed_count += 1

            # Borrow main attribute if requested
            if has_bma:
                if type_name == "CommonForm":
                    # The owner comes from the main attribute's type: borrow the shell,
                    # then the owner's attributes as the form's main attribute.
                    owner = None
                    try:
                        src_form_doc = etree.parse(
                            os.path.join(cfg_dir, "CommonForms", obj_name, "Ext", "Form.xml"),
                            etree.XMLParser(remove_blank_text=True))
                        owner = resolve_common_form_owner(src_form_doc.getroot())
                    except Exception:
                        owner = None
                    if owner and owner["kind"] == "Object":
                        borrow_object_shell(owner["type_name"], owner["obj_name"])
                        if test_object_borrowed(owner["type_name"], owner["obj_name"]):
                            borrow_main_attribute(owner["type_name"], owner["obj_name"],
                                                  None, borrow_main_attribute_mode,
                                                  form_path=os.path.join(
                                                      cfg_dir, "CommonForms", obj_name,
                                                      "Ext", "Form.xml"))
                    elif not owner:
                        info("  Основной реквизит общей формы не ссылается на объект — "
                             "заимствуется только сам реквизит")
                else:
                    borrow_main_attribute(type_name, obj_name, form_name,
                                          borrow_main_attribute_mode,
                                          src_obj_name=src_obj_name,
                                          src_form_name=src_form_name)
        else:
            # --- Object borrowing ---
            info(f"Borrowing {type_name}.{obj_name}...")

            src = read_source_object(type_name, src_obj_name)
            info(f"  Source UUID: {src['Uuid']}")

            borrowed_xml = build_borrowed_object_xml(type_name, obj_name, src["Uuid"], src["Properties"])

            target_dir = os.path.join(ext_dir, dir_name)
            os.makedirs(target_dir, exist_ok=True)

            target_file = ensure_within(ext_dir, os.path.join(target_dir, f"{obj_name}.xml"),
                                        "Borrowed object file")
            if os.path.isfile(target_file):
                warn(f"  [SKIP] {type_name}.{obj_name} is already borrowed — existing file kept "
                     f"(own attributes/modules are preserved; use -Actualize to refresh the link)")
                add_to_child_objects(type_name, obj_name)
                borrowed_files.append(target_file)
                # Canonical 5349: an explicit -Object/-Module still creates the requested
                # modules of an object that is already in the extension; existing module
                # files are preserved and only their PropertyState flag is marked.
                borrowed_files.extend(borrow_object_modules(type_name, obj_name))
                continue
            save_text_bom(target_file, borrowed_xml)
            info(f"  Created: {target_file}")

            add_to_child_objects(type_name, obj_name)
            borrowed_files.extend(borrow_object_modules(type_name, obj_name))

            borrowed_files.append(target_file)
            borrowed_count += 1

    if conflict_entries:
        write_conflict_index(conflict_entries)

    # --- 14c. Dynamic lists: mark paths whose fields do not resolve in the extension ---
    # The rule is conservative: the tilde is noise for the loader, a missing one is a load
    # refusal. Decided here, over the final extension make-up (after every borrow).
    if dyn_list_forms:
        child_names = {}
        for co_child in child_objs_el:
            if isinstance(co_child.tag, str):
                child_names.setdefault(localname(co_child), []).append(
                    (co_child.text or "").strip())
        for dl in dyn_list_forms:
            if not dl['file'] or not os.path.isfile(dl['file']):
                continue
            if dl['manual']:
                query_text = dl['query']
            else:
                if not dl['main_table']:
                    continue
                try:
                    with open(dl['file'], encoding='utf-8-sig', errors='replace') as fh:
                        dl_text = fh.read()
                except OSError:
                    continue
                pat = (r'<(?:\w*DataPath|Field)>~?' + re.escape(dl['main_name'])
                       + r'\.([^<]+)<')
                fields = []
                for fm in re.finditer(pat, dl_text):
                    fval = "Т." + fm.group(1)
                    if fval not in fields:
                        fields.append(fval)
                if not fields:
                    continue
                query_text = "ВЫБРАТЬ " + ", ".join(fields) + f" ИЗ {dl['main_table']} КАК Т"
            unresolved = get_dyn_list_query_unresolved(query_text, ext_dir, child_names)
            if not unresolved:
                continue
            try:
                with open(dl['file'], encoding='utf-8-sig', errors='replace') as fh:
                    dl_text = fh.read()
            except OSError:
                continue
            field_pat = re.compile(r'(<(?:\w*DataPath|Field)>)(?=' + re.escape(dl['main_name']) + r'\.)')
            count = 0
            def mark(m):
                nonlocal count
                count += 1
                return m.group(1) + '~'
            dl_text = field_pat.sub(mark, dl_text)
            if count:
                with open(dl['file'], "w", encoding="utf-8-sig", newline="") as fh:
                    fh.write(dl_text)
                shown = ", ".join(unresolved[:5]) + (", …" if len(unresolved) > 5 else "")
                info(f"Поля динамического списка ({os.path.relpath(dl['file'], ext_dir)}): "
                     f"пути с тильдой ({count}) — список использует то, чего нет в расширении "
                     f"({shown}); разрешатся после наложения")

    # --- Save modified Configuration.xml ---
    # -RenderOnly renders a text snapshot: the extension stays byte-identical, so even
    # an unchanged Configuration.xml is not rewritten (its layout would normalise).
    if not render_only():
        save_xml_bom(tree, ext_resolved)
    info(f"Saved: {ext_resolved}")

    # --- Summary ---
    if render_only():
        # Local -RenderOnly: stdout carries the rendered Form.xml and nothing else
        # (canonical has no CLI flag: Borrow-Form -RenderOnly returns the text to the
        # comparison code, which prints nothing).
        if missing_exports:
            listed = ", ".join(sorted(set(missing_exports)))
            print(f"[ERROR] missing from the dump: {listed}", file=sys.stderr)
            return 1
        return 0
    print()
    print("=== cfe-borrow summary ===")
    print(f"  Extension:  {ext_dir}")
    print(f"  Config:     {cfg_dir}")
    print(f"  Borrowed:   {borrowed_count} object(s)")
    for f in borrowed_files:
        print(f"    - {f}")
    if missing_exports:
        unique = list(dict.fromkeys(missing_exports))
        print(f"[ERROR] В выгрузке конфигурации нет: {', '.join(unique)}. Довыгрузите эти "
              f"объекты и повторите заимствование; ссылки не сняты.", file=sys.stderr)
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
