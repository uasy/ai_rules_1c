#!/usr/bin/env python3
# cfe-transfer (S2 partial Python port) — metadata property overrides of adopted objects.
# Ported from cfe-transfer.ps1 v1.61 (Get-MdPropItems, type model and canonical
# comparison) for the property overrides of one adopted element: Extended scalar
# properties and type extensions are checked; Notify / no-mode differences are
# MANUAL; child objects and predefined items are not part of S2a.
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.

import os
import re

from lxml import etree

from _cfe_transfer_bsl import find_name_in, find_names_in, remove_prefix

MD_NS = "http://v8.1c.ru/8.3/MDClasses"
XR_NS = "http://v8.1c.ru/8.3/xcf/readable"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"

ADDITIVE_PROPS = ("RegisterRecords", "Content")
NO_OVERRIDE_PROPS = (
    "Hierarchical", "InformationRegisterPeriodicity", "WriteMode", "Global",
    "ClientManagedApplication", "Server", "ExternalConnection",
    "ClientOrdinaryApplication", "ServerCall", "CodeAllowedLength", "LanguageCode",
)
MODULE_PROPS = ("Module", "ObjectModule", "ManagerModule", "RecordSetModule",
                "ValueManagerModule", "CommandModule", "Form")
SERVICE_PROPS = ("ObjectBelonging", "Name", "Comment", "ExtendedConfigurationObject")
QUAL_KIND_BY_TYPE = {"string": "StringQualifiers", "decimal": "NumberQualifiers",
                     "dateTime": "DateQualifiers", "base64Binary": "BinaryDataQualifiers"}
QUAL_ORDER = ("NumberQualifiers", "StringQualifiers", "DateQualifiers",
              "BinaryDataQualifiers")
CHILD_TYPE_DIR = {
    "Catalog": "Catalogs", "Document": "Documents", "Enum": "Enums",
    "CommonModule": "CommonModules", "CommonPicture": "CommonPictures",
    "CommonCommand": "CommonCommands", "CommonTemplate": "CommonTemplates",
    "ExchangePlan": "ExchangePlans", "Report": "Reports",
    "DataProcessor": "DataProcessors", "InformationRegister": "InformationRegisters",
    "AccumulationRegister": "AccumulationRegisters",
    "ChartOfCharacteristicTypes": "ChartsOfCharacteristicTypes",
    "ChartOfAccounts": "ChartsOfAccounts", "AccountingRegister": "AccountingRegisters",
    "ChartOfCalculationTypes": "ChartsOfCalculationTypes",
    "CalculationRegister": "CalculationRegisters", "BusinessProcess": "BusinessProcesses",
    "Task": "Tasks", "Subsystem": "Subsystems", "Role": "Roles",
    "Constant": "Constants", "FunctionalOption": "FunctionalOptions",
    "DefinedType": "DefinedTypes", "FunctionalOptionsParameter": "FunctionalOptionsParameters",
    "CommonForm": "CommonForms", "DocumentJournal": "DocumentJournals",
    "SessionParameter": "SessionParameters", "StyleItem": "StyleItems",
    "EventSubscription": "EventSubscriptions", "ScheduledJob": "ScheduledJobs",
    "SettingsStorage": "SettingsStorages", "FilterCriterion": "FilterCriteria",
    "CommandGroup": "CommandGroups", "DocumentNumerator": "DocumentNumerators",
    "Sequence": "Sequences", "ExternalDataSource": "ExternalDataSources",
    "IntegrationService": "IntegrationServices", "CommonAttribute": "CommonAttributes",
    "Style": "Styles", "XDTOPackage": "XDTOPackages", "WebService": "WebServices",
    "HTTPService": "HTTPServices", "WSReference": "WSReferences", "Bot": "Bots",
    "PaletteColor": "PaletteColors",
}


def local_name(tag):
    return etree.QName(tag).localname if isinstance(tag, str) else None


def format_rank(version):
    match = re.match(r'^(\d+)\.(\d+)$', version or "")
    return int(match.group(1)) * 100 + int(match.group(2)) if match else 0


def md_props(element):
    if element is None:
        return None
    return next((child for child in element
                 if local_name(child.tag) == "Properties"), None)


def md_prop(props, name):
    if props is None:
        return None
    return next((child for child in props
                 if local_name(child.tag) == name), None)


def has_element_child(node):
    return node is not None and any(isinstance(child.tag, str) for child in node)


def property_states(element):
    states = {}
    if element is None:
        return states
    internal = next((child for child in element
                     if local_name(child.tag) == "InternalInfo"), None)
    if internal is None:
        return states
    for state in internal:
        if local_name(state.tag) != "PropertyState":
            continue
        prop = value = ""
        for child in state:
            if local_name(child.tag) == "Property":
                prop = "".join(child.itertext()).strip()
            elif local_name(child.tag) == "State":
                value = "".join(child.itertext()).strip()
        if prop and value and prop not in states:
            states[prop] = value
    return states


def short(text, limit=30):
    value = re.sub(r'\s+', " ", text or "").strip()
    return value if len(value) <= limit else value[:limit] + "…"


def node_canon(node):
    if node is None:
        return ""
    if not isinstance(node.tag, str):
        return re.sub(r'\s+', " ", node.text or "").strip()
    attrs = []
    for name, value in node.attrib.items():
        local = etree.QName(name).localname if isinstance(name, str) else ""
        if local in ("xmlns", "id") or name.startswith("{"):
            if local in ("xmlns", "id"):
                continue
        if local in ("type", "nil") and isinstance(name, str) and name.startswith("{%s}" % XSI_NS):
            attrs.append("%s=%s" % (local, value))
            continue
        attrs.append("%s=%s" % (local, value))
    attrs.sort()
    text = "<%s%s>" % (local_name(node.tag), (" " + " ".join(attrs)) if attrs else "")
    if node.text:
        text += re.sub(r'\s+', " ", node.text).strip()
    for child in node:
        if isinstance(child.tag, str):
            text += node_canon(child)
        elif child.text:
            text += re.sub(r'\s+', " ", child.text).strip()
    return text + "</>"


def cmp_key(node, prefix):
    if node is None:
        return None
    value = re.sub(r'(?<![\w])(?:cfg|d\d+p\d+):', "", node_canon(node))
    return remove_prefix(value, prefix)


def format_prop_value(node):
    if node is None:
        return "—"
    if has_element_child(node):
        return "{…}"
    text = "".join(node.itertext()).strip()
    if not text:
        if node.get("{%s}nil" % XSI_NS) == "true":
            return "nil"
        return "—"
    return short(text)


def type_entry_key(local, value, prefix):
    raw = re.sub(r'^[\w]+:', "", (value or "").strip())
    dot = raw.find(".")
    if dot >= 0 and prefix:
        raw = raw[:dot + 1] + remove_prefix(raw[dot + 1:], prefix)
    return ("%s|%s" % (local, raw)).lower()


def type_model(type_element, prefix):
    types, quals = [], {}
    if type_element is None:
        return {"Types": types, "Quals": quals}
    for child in type_element:
        if not isinstance(child.tag, str):
            continue
        local = local_name(child.tag)
        if local in ("Type", "TypeSet", "TypeId"):
            value = "".join(child.itertext()).strip()
            types.append({"Local": local, "Value": value,
                          "Key": type_entry_key(local, value, prefix)})
        elif local.endswith("Qualifiers"):
            quals[local] = child
    return {"Types": types, "Quals": quals}


def qual_kind(entry):
    value = re.sub(r'^[\w]+:', "", entry["Value"])
    if "." in value:
        return ""
    return QUAL_KIND_BY_TYPE.get(value, "")


def model_equal(left, right):
    if len(left["Types"]) != len(right["Types"]):
        return False
    right_keys = {entry["Key"] for entry in right["Types"]}
    if any(entry["Key"] not in right_keys for entry in left["Types"]):
        return False
    keys = set(left["Quals"]) | set(right["Quals"])
    for key in keys:
        if key not in left["Quals"] or key not in right["Quals"]:
            return False
        if node_canon(left["Quals"][key]) != node_canon(right["Quals"][key]):
            return False
    return True


def model_includes(cfg, ext):
    cfg_by_key = {entry["Key"]: entry for entry in cfg["Types"]}
    for entry in ext["Types"]:
        if entry["Key"] not in cfg_by_key:
            return False
        kind = qual_kind(entry)
        if not kind or kind not in ext["Quals"]:
            continue
        if kind not in cfg["Quals"]:
            return False
        if node_canon(ext["Quals"][kind]) != node_canon(cfg["Quals"][kind]):
            return False
    return True


def missing_type_text(cfg, ext):
    cfg_keys = {entry["Key"] for entry in cfg["Types"]}
    parts = []
    for entry in ext["Types"]:
        if entry["Key"] in cfg_keys:
            continue
        value = re.sub(r'^[\w]+:', "", entry["Value"])
        kind = qual_kind(entry)
        qualifier = ext["Quals"].get(kind) if kind else None
        if qualifier is not None and value == "string":
            value = "String(%s)" % (next((("".join(c.itertext()).strip())
                                          for c in qualifier
                                          if local_name(c.tag) == "Length"), ""))
        elif qualifier is not None and value == "decimal":
            digits = next((("".join(c.itertext()).strip()) for c in qualifier
                           if local_name(c.tag) == "Digits"), "")
            fraction = next((("".join(c.itertext()).strip()) for c in qualifier
                             if local_name(c.tag) == "FractionDigits"), "")
            value = "Number(%s,%s)" % (digits, fraction)
        parts.append(value)
    return ", ".join(parts)


def type_merge_conflict(cfg, ext):
    cfg_by_key = {entry["Key"]: entry for entry in cfg["Types"]}
    for entry in ext["Types"]:
        if entry["Local"] == "TypeId":
            return "a generated type identifier cannot be transferred"
        kind = qual_kind(entry)
        if not kind:
            continue
        ext_has = kind in ext["Quals"]
        cfg_has = kind in cfg["Quals"]
        if entry["Key"] in cfg_by_key:
            if ext_has != cfg_has:
                return "the qualifiers differ"
            if ext_has and node_canon(ext["Quals"][kind]) != node_canon(cfg["Quals"][kind]):
                return "the configuration already has a different type with these qualifiers"
        elif cfg_has:
            if not ext_has or node_canon(ext["Quals"][kind]) != node_canon(cfg["Quals"][kind]):
                return "the configuration already has this qualifier for another type"
    return ""


def is_scalar(node):
    if any(isinstance(child.tag, str) for child in node):
        return False
    for name in node.attrib:
        local = etree.QName(name).localname if isinstance(name, str) else ""
        namespaced = isinstance(name, str) and name.startswith("{%s}" % XSI_NS)
        if not namespaced or local not in ("type", "nil"):
            return False
    return True


TYPE_SUFFIXES = ("Object", "Ref", "Selection", "List", "RecordSet", "Manager",
                 "Record", "Value", "ValueManager", "ValueList", "ObjectModule",
                 "Choice", "Filter", "Table")


# PS 1579 uses -match (case-insensitive), so a lowercase typed name is canonical.
EDS_TYPE_PATTERN = re.compile(
    r"^ExternalDataSource(?:Table(?:Ref|Object|Manager|List|RecordSet|"
    r"RecordManager|RecordKey|Record)?|CubesManager|Cube(?:Manager|RecordSet|"
    r"Record|Selection)?|TablesManager|Manager)?$", re.IGNORECASE)


def type_ref_base(kind):
    """Configuration object kind behind a type name (CatalogObject -> Catalog)."""
    # PS 1579: every ExternalDataSource table/cube/manager type names the source.
    if EDS_TYPE_PATTERN.match(kind):
        return "ExternalDataSource"
    for suffix in TYPE_SUFFIXES:
        if kind.endswith(suffix) and kind[:-len(suffix)]:
            base = kind[:-len(suffix)]
            if base in CHILD_TYPE_DIR:
                return base
    return kind


def metadata_transfer_uuid(identity_kind, source, config_uuid):
    """Get-MetadataTransferUuid: deterministic UUIDv8 of a transferred identity."""
    import hashlib
    import uuid as _uuid
    namespace = _uuid.UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8").bytes
    name = ("cc-1c-skills:cfe-transfer:v1|%s|%s|%s"
            % (config_uuid.lower(), identity_kind, source.lower())).encode("utf-8")
    digest = bytearray(hashlib.sha1(namespace + name).digest()[:16])
    digest[6] = (digest[6] & 0x0F) | 0x80
    return str(_uuid.UUID(bytes=bytes(digest)))


def config_uuid_from_bytes(data):
    try:
        root = etree.fromstring(data)
    except Exception:  # noqa: BLE001
        return ""
    element = next((c for c in root if isinstance(c.tag, str)), None)
    return (element.get("uuid") or "") if element is not None else ""


def _context_error(message):
    import _cfe_transfer_bsl_context as bsl_context
    return bsl_context.ContextError(message)


def _read_md(path, journal=None, root=None):
    if journal is None:
        with open(path, "rb") as handle:
            return handle.read()
    import _cfe_transfer_bsl_context as bsl_context
    if root is None:
        raise bsl_context.ContextError(
            "metadata read root is required: %s" % path)
    rel = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
    safe = bsl_context._safe_path(root, *rel.split(os.sep))
    return journal.read_bytes(safe)


def config_uuid(cfg_dir, journal=None, root=None):
    path = os.path.join(cfg_dir, "Configuration.xml")
    if journal is not None:
        data = _read_md(path, journal, root if root is not None else cfg_dir)
        if data is None:
            raise _context_error("configuration is missing: %s" % path)
        try:
            root_node = etree.fromstring(data)
        except Exception as exc:  # noqa: BLE001
            raise _context_error("configuration cannot be parsed: %s" % exc)
    else:
        try:
            root_node = etree.parse(path).getroot()
        except Exception:  # noqa: BLE001
            return ""
    element = next((c for c in root_node if isinstance(c.tag, str)), None)
    return (element.get("uuid") or "") if element is not None else ""


def md_reference_pools(cfg_dir):
    path = os.path.join(cfg_dir, "Configuration.xml")
    try:
        root = etree.parse(path).getroot()
    except Exception:  # noqa: BLE001
        return None
    configuration = next((c for c in root if isinstance(c.tag, str)
                          and local_name(c.tag) == "Configuration"), None)
    if configuration is None:
        return None
    children = next((c for c in configuration if isinstance(c.tag, str)
                     and local_name(c.tag) == "ChildObjects"), None)
    if children is None:
        return {}
    pools = {}
    for child in children:
        if isinstance(child.tag, str):
            pools.setdefault(local_name(child.tag), []).append((child.text or "").strip())
    return pools


def resolve_md_reference(value, prefix, pools, cfg_dir, as_type=False,
                         journal=None, root=None, root_own=None,
                         root_provisional=None, root_bindings=None):
    """Resolve a metadata reference to its configuration target (Resolve-MdReference).

    ``root_own``/``root_provisional``/``root_bindings`` are the plan's own-object
    maps: a reference to an object of the same batch resolves to its planned
    target (PS 1600-1617), an own object without a plan stays WAITING instead of
    being resolved against a configuration that does not have it yet.
    """
    match = re.match(r"^((?:\w+:)?)(\w+)\.(\w+)((?:\.\w+)*)$", value or "")
    if not match:
        return {"Value": value, "Status": "", "Reason": ""}
    namespace, kind, name, tail = match.groups()
    base = type_ref_base(kind) if as_type else kind
    if base not in CHILD_TYPE_DIR:
        return {"Value": value, "Status": "", "Reason": ""}
    root_id = "%s.%s" % (base, name)
    provisional = (root_provisional or {}).get(root_id)
    binding = (root_bindings or {}).get(root_id)
    if root_own is not None and root_id in root_own \
            and not binding and not provisional:
        return {"Value": value, "Status": "WAITING",
                "Reason": "waiting for %s" % root_id}
    if pools is None:
        return {"Value": value, "Status": "MANUAL",
                "Reason": "configuration has no ChildObjects to resolve %s" % value}
    hits = find_names_in(pools.get(base, []), name, prefix)
    if binding:
        hits = [binding]
    if provisional is not None:
        target = (provisional or {}).get("Target") or ""
        hits = [target] if target else []
    if not hits:
        return {"Value": value, "Status": "WAITING",
                "Reason": "%s.%s: the object is not in the configuration" % (base, name)}
    if len(hits) > 1 and hits[0].lower() != name.lower():
        return {"Value": value, "Status": "MANUAL",
                "Reason": "%s.%s: ambiguous target (%s)"
                          % (base, name, ", ".join(hits))}
    target = hits[0]
    directory = CHILD_TYPE_DIR[base]
    descriptor = os.path.join(cfg_dir, directory, target + ".xml")
    # The target descriptor is read (and its absence journaled) in both modes:
    # an already registered target keeps the full configuration tail validation,
    # a planned-but-unwritten one is resolved from the plan.
    if journal is not None:
        descriptor_bytes = _read_md(
            descriptor, journal, root if root is not None else cfg_dir)
        descriptor_exists = descriptor_bytes is not None
    else:
        descriptor_exists = os.path.isfile(descriptor)
    if not descriptor_exists:
        if provisional is None and binding is None:
            return {"Value": value, "Status": "MANUAL",
                    "Reason": "%s.%s: missing descriptor %s/%s.xml"
                              % (base, target, directory, target)}
        if tail and tail != ".EmptyRef":
            return {"Value": value, "Status": "MANUAL",
                    "Reason": "%s: same-batch nested metadata reference is not "
                              "supported: %s" % (root_id, value)}
        return {"Value": "%s%s.%s%s" % (namespace, kind, target, tail),
                "Status": "", "Reason": ""}
    if tail and tail != ".EmptyRef":
        if base in ("Catalog", "ChartOfCharacteristicTypes", "ChartOfAccounts",
                    "ChartOfCalculationTypes") and re.match(r"^\.\w+$", tail):
            item = tail[1:]
            predefined = os.path.join(cfg_dir, directory, target, "Ext",
                                      "Predefined.xml")
            names = set()
            if journal is not None:
                data = _read_md(
                    predefined, journal, root if root is not None else cfg_dir)
                if data is not None:
                    parsed = parse_predefined(
                        predefined, journal=journal,
                        root=root if root is not None else cfg_dir)
                    names = {entry["Name"].lower()
                             for entry in (parsed or {}).get("Entries", [])}
            elif os.path.isfile(predefined):
                try:
                    names = {entry["Name"].lower()
                             for entry in parse_predefined(predefined)["Entries"]}
                except Exception:  # noqa: BLE001
                    names = set()
            if item.lower() in names:
                return {"Value": "%s%s.%s%s" % (namespace, kind, target, tail),
                        "Status": "", "Reason": ""}
            return {"Value": value, "Status": "WAITING",
                    "Reason": "predefined item %s.%s.%s is not in the configuration"
                              % (base, target, item)}
        child = re.match(r"^\.(Form|Template|Command)\.(\w+)$", tail)
        if child:
            tag, member = child.groups()
            names = set(_child_names_by_tag(
                descriptor, tag, journal=journal,
                root=root if root is not None else cfg_dir))
            found = find_name_in(names, member, prefix)
            if found:
                return {"Value": "%s%s.%s.%s.%s"
                                 % (namespace, kind, target, tag, found),
                        "Status": "", "Reason": ""}
            return {"Value": value, "Status": "WAITING",
                    "Reason": "%s: %s.%s is not in the configuration"
                              % (value, tag, member)}
        # PS 1651: a typed ExternalDataSourceTable*Ref with ONE tail part names a
        # table of the source, so the canonical path starts with .Table.
        typed_table = (as_type
                       and re.match(r"^ExternalDataSourceTable(?:Ref|Object|"
                                    r"Manager|List|RecordSet|RecordManager|"
                                    r"RecordKey|Record)?$", kind) is not None
                       and re.match(r"^\.\w+$", tail) is not None)
        if typed_table:
            tail = ".Table" + tail
        parts = tail.lstrip(".").split(".")
        if len(parts) % 2:
            return {"Value": value, "Status": "MANUAL",
                    "Reason": "unsupported metadata path: %s" % value}
        current = descriptor
        result = ""
        for index in range(0, len(parts), 2):
            tag, member = parts[index], parts[index + 1]
            names = set(_child_names_by_tag(
                current, tag, journal=journal,
                root=root if root is not None else cfg_dir))
            found = find_name_in(names, member, prefix)
            if not found:
                return {"Value": value, "Status": "WAITING",
                        "Reason": "%s: %s.%s is not in the configuration"
                                  % (value, tag, member)}
            result += ".%s.%s" % (tag, found)
            element = _child_element(
                current, tag, found, journal=journal,
                root=root if root is not None else cfg_dir)
            if element is None:
                return {"Value": value, "Status": "WAITING",
                        "Reason": "%s: child %s is not readable" % (value, found)}
            current = element
        tail = result
        if typed_table:
            # PS 1672: the table segment is not part of the typed reference.
            tail = re.sub(r"^\.Table\.", ".", tail)
    return {"Value": "%s%s.%s%s" % (namespace, kind, target, tail), "Status": "",
            "Reason": ""}


def _child_element(descriptor_or_element, tag, name, journal=None, root=None):
    element = descriptor_or_element
    if isinstance(descriptor_or_element, str):
        if journal is not None:
            data = _read_md(descriptor_or_element, journal, root)
            if data is None:
                return None
            try:
                root_node = etree.fromstring(data)
            except Exception as exc:  # noqa: BLE001
                raise _context_error("descriptor cannot be parsed: %s" % exc)
        else:
            try:
                root_node = etree.parse(descriptor_or_element).getroot()
            except Exception:  # noqa: BLE001
                return None
        element = next((c for c in root_node if isinstance(c.tag, str)), None)
    if element is None:
        return None
    children = next((c for c in element if isinstance(c.tag, str)
                     and local_name(c.tag) == "ChildObjects"), None)
    if children is None:
        return None
    for child in children:
        if isinstance(child.tag, str) and local_name(child.tag) == tag \
                and (md_child_name(child) or "").lower() == name.lower():
            return child
    return None


def _child_names_by_tag(descriptor_or_element, tag, journal=None, root=None):
    element = descriptor_or_element
    if isinstance(descriptor_or_element, str):
        if journal is not None:
            data = _read_md(descriptor_or_element, journal, root)
            if data is None:
                return []
            try:
                root_node = etree.fromstring(data)
            except Exception as exc:  # noqa: BLE001
                raise _context_error("descriptor cannot be parsed: %s" % exc)
        else:
            try:
                root_node = etree.parse(descriptor_or_element).getroot()
            except Exception:  # noqa: BLE001
                return []
        element = next((c for c in root_node if isinstance(c.tag, str)), None)
    if element is None:
        return []
    children = next((c for c in element if isinstance(c.tag, str)
                     and local_name(c.tag) == "ChildObjects"), None)
    if children is None:
        return []
    return [md_child_name(child) for child in children
            if isinstance(child.tag, str) and local_name(child.tag) == tag
            and md_child_name(child)]


def find_stale_md_reference(existing, target, prefix):
    """An existing value that refers to the same name but does not resolve to target."""
    key = remove_prefix(target, prefix).lower()
    for value in existing:
        if value.lower() == target.lower():
            continue
        if remove_prefix(value.split(".")[-1], prefix).lower() != key:
            continue
        resolved = value
        if resolved.lower() != value.lower():
            return value
    return None


def md_reference_item(label, reference):
    return {"Status": reference["Status"], "Text": "%s — %s" % (label, reference["Reason"]),
            "Loc": "", "Section": "", "Sub": [],
            "Plan": {"Kind": "md-reference"}, "Marked": False}


def md_node_references(node, prefix, pools, cfg_dir, project, as_type=False,
                       journal=None, root=None, root_own=None,
                       root_provisional=None, root_bindings=None):
    """Port of Get-MdNodeReferences: type/TypeSet/FillValue values, optionally projected."""
    values = []
    for leaf in node.iter():
        if not isinstance(leaf.tag, str):
            continue
        local = local_name(leaf.tag)
        namespace = etree.QName(leaf.tag).namespace or ""
        if local in ("Type", "TypeSet"):
            # The v8 data namespace only: the md:Type container is not a value.
            if namespace not in ("http://v8.1c.ru/8.1/data/core",
                                 "http://v8.1c.ru/8.1/data/enterprise/current-config"):
                continue
        elif local == "FillValue":
            if namespace != "http://v8.1c.ru/8.3/MDClasses":
                continue
        else:
            continue
        value = "".join(leaf.itertext()).strip()
        if project:
            resolved = resolve_md_reference(
                value, prefix, pools, cfg_dir, as_type,
                journal=journal, root=root, root_own=root_own,
                root_provisional=root_provisional,
                root_bindings=root_bindings)
            if resolved["Status"]:
                return {"Values": values, "Status": resolved["Status"],
                        "Reason": resolved["Reason"]}
            value = resolved["Value"]
            leaf.text = value
        values.append(value)
    return {"Values": values, "Status": "", "Reason": ""}


def object_property_items(ext_element, cfg_element, prefix, rank, rel,
                          subject="object", pools=None, cfg_dir=None,
                          known_children=None):
    items = []
    ext_props = md_props(ext_element)
    if ext_props is None:
        return items
    states = property_states(ext_element) if rank >= 219 else {}
    cfg_props = md_props(cfg_element)
    for node in ext_props:
        if not isinstance(node.tag, str):
            continue
        prop = local_name(node.tag)
        if prop in SERVICE_PROPS or prop in MODULE_PROPS or prop in ADDITIVE_PROPS:
            continue
        # A default/auxiliary form added by the extension is transferred as a child,
        # not as an object property (Get-MdPropItems: catalogChildren skip).
        if (prop.startswith(("Default", "Auxiliary")) and prop.endswith("Form")
                and known_children
                and "".join(node.itertext()).strip() in known_children):
            continue
        state = states.get(prop, "")
        at = "%s property %s" % (subject, prop)
        if rank >= 219 and prop == "Type":
            is_extended_property = any(
                etree.QName(name).localname == "type"
                and "ExtendedProperty" in (value or "")
                for name, value in node.attrib.items())
            if state == "MultiState" or is_extended_property:
                parts = [child for child in node
                         if local_name(child.tag) == "ExtendValue"]
                if not parts:
                    continue
                ext_model = {"Types": [], "Quals": {}}
                for part in parts:
                    if pools is not None and cfg_dir is not None:
                        projected = md_node_references(part, prefix, pools, cfg_dir,
                                                       True, as_type=True)
                        if projected["Status"]:
                            items.append({"Status": projected["Status"],
                                          "Text": "%s — %s"
                                                  % (at, projected["Reason"]),
                                          "Loc": "", "Section": rel, "Sub": [],
                                          "Plan": {"Kind": "md-reference"},
                                          "Marked": False})
                            ext_model = None
                            break
                    model = type_model(part, "")
                    ext_model["Types"].extend(model["Types"])
                    for key, value in model["Quals"].items():
                        ext_model["Quals"].setdefault(key, value)
                if ext_model is None:
                    continue
                cfg_type = md_prop(cfg_props, "Type")
                if cfg_element is None:
                    why = "the element is not in the configuration"
                elif cfg_type is None:
                    why = "the element has no type in the configuration"
                else:
                    why = type_merge_conflict(type_model(cfg_type, ""), ext_model)
                if why:
                    item = {"Status": "DIVERGED", "Text": "%s — %s" % (at, why),
                            "Loc": "", "Section": rel, "Sub": [], "Plan": None,
                            "Marked": False}
                    items.append(item)
                    continue
                cfg_model = type_model(cfg_type, "")
                stale = None
                for entry in ext_model["Types"]:
                    existing = [other["Value"] for other in cfg_model["Types"]
                                if other["Local"] == entry["Local"]
                                and other["Value"].split(".")[0]
                                == entry["Value"].split(".")[0]]
                    stale = find_stale_md_reference(
                        existing, "%s.%s" % (entry["Value"].split(".")[0],
                                             entry["Value"].split(".")[1]
                                             if "." in entry["Value"] else ""),
                        prefix)
                    if stale:
                        break
                if stale:
                    items.append({"Status": "CONFLICT",
                                  "Text": "%s — existing reference %s does not resolve to "
                                          "its registered target" % (at, stale),
                                  "Loc": "", "Section": rel, "Sub": [], "Plan": None,
                                  "Marked": False})
                    continue
                if model_includes(cfg_model, ext_model):
                    items.append({"Status": "TRANSFERRED", "Text": at, "Loc": "",
                                  "Section": rel, "Sub": [], "Plan": None,
                                  "Marked": False})
                else:
                    items.append({"Status": "NOT_TRANSFERRED",
                                  "Text": "%s: + %s"
                                          % (at, missing_type_text(cfg_model, ext_model)),
                                  "Loc": "", "Section": rel, "Sub": [],
                                  "Plan": {"Kind": "md-prop", "Name": prop},
                                  "Marked": False})
                continue
            if state == "Extended":
                items.append({"Status": "MANUAL",
                              "Text": "%s (mode: Extended) — the platform does not apply a "
                                      "single override of the type; compare by hand" % at,
                              "Loc": "", "Section": rel, "Sub": [], "Plan": None,
                              "Marked": False})
                continue

        cfg_prop_node = md_prop(cfg_props, prop)
        declared = (bool("".join(node.itertext()).strip())
                    or has_element_child(node) or bool(node.attrib))
        if not declared and state != "Extended":
            continue
        differs = True
        if cfg_prop_node is not None:
            if prop == "Type":
                differs = not model_equal(type_model(node, prefix),
                                          type_model(cfg_prop_node, ""))
            else:
                differs = cmp_key(node, prefix) != cmp_key(cfg_prop_node, "")
        if state == "Extended":
            if prop in NO_OVERRIDE_PROPS:
                items.append({"Status": "MANUAL",
                              "Text": "%s (mode: Extended) — override mode is not supported "
                                      "for this property" % at,
                              "Loc": "", "Section": rel, "Sub": [], "Plan": None,
                              "Marked": False})
                continue
            if not is_scalar(node):
                items.append({"Status": "MANUAL",
                              "Text": "%s (mode: Extended) — not a scalar; not transferred "
                                      "by this stage" % at,
                              "Loc": "", "Section": rel, "Sub": [], "Plan": None,
                              "Marked": False})
                continue
            if cfg_prop_node is None:
                why = ("the element is not in the configuration" if cfg_element is None
                       else "the property is not in the configuration")
                items.append({"Status": "DIVERGED", "Text": "%s — %s" % (at, why),
                              "Loc": "", "Section": rel, "Sub": [], "Plan": None,
                              "Marked": False})
                continue
            if not differs:
                items.append({"Status": "TRANSFERRED", "Text": at, "Loc": "",
                              "Section": rel, "Sub": [], "Plan": None, "Marked": False})
                continue
            items.append({"Status": "NOT_TRANSFERRED",
                          "Text": "%s: %s vs %s in config"
                                  % (at, format_prop_value(node),
                                     format_prop_value(cfg_prop_node)),
                          "Loc": "", "Section": rel, "Sub": [],
                          "Plan": {"Kind": "md-prop", "Name": prop}, "Marked": False})
            continue
        if state == "Notify":
            if cfg_prop_node is None:
                items.append({"Status": "MANUAL",
                              "Text": "%s (mode: Notify) — %s"
                                      % (at, "the element is not in the configuration"
                                         if cfg_element is None
                                         else "the property is not in the configuration"),
                              "Loc": "", "Section": rel, "Sub": [], "Plan": None,
                              "Marked": False})
                continue
            if not differs:
                continue
            items.append({"Status": "MANUAL",
                          "Text": "%s (mode: Notify): %s vs %s in config — the platform "
                                  "only warns; the configuration keeps its value"
                                  % (at, format_prop_value(node),
                                     format_prop_value(cfg_prop_node)),
                          "Loc": "", "Section": rel, "Sub": [], "Plan": None,
                          "Marked": False})
            continue
        if cfg_prop_node is None:
            items.append({"Status": "MANUAL",
                          "Text": "%s — %s"
                                  % (at, "the element is not in the configuration"
                                     if cfg_element is None
                                     else "the property is not in the configuration"),
                          "Loc": "", "Section": rel, "Sub": [], "Plan": None,
                          "Marked": False})
            continue
        if not differs:
            continue
        text = ("%s — no override mode: the platform will not apply it — align the "
                "extension or change the configuration by hand" % at
                if rank >= 219 else
                "%s — the value differs (this format has no override modes); compare by hand"
                % at)
        items.append({"Status": "MANUAL", "Text": text, "Loc": "", "Section": rel,
                      "Sub": [], "Plan": None, "Marked": False})
    return items


def md_child_name(node):
    props = md_props(node)
    name = md_prop(props, "Name")
    if name is not None:
        return "".join(name.itertext()).strip()
    return "".join(node.itertext()).strip()


def child_objects(element):
    if element is None:
        return []
    block = next((child for child in element
                  if local_name(child.tag) == "ChildObjects"), None)
    return [child for child in block] if block is not None else []


def is_adopted(node):
    props = md_props(node)
    if props is None:
        return False
    belonging = md_prop(props, "ObjectBelonging")
    return belonging is not None and (belonging.text or "").strip() == "Adopted"


def _unit_signature(node):
    """Unit payload without uuid/service ids: Clark tags, attributes, text, children."""
    if node is None:
        return ""
    attrs = []
    for name, value in node.attrib.items():
        key = etree.QName(name).localname if isinstance(name, str) else str(name)
        if key in ("uuid", "id"):
            continue
        attrs.append("%s=%s" % (key, value))
    attrs.sort()
    text = "".join((child.text or "") for child in node
                   if not isinstance(child.tag, str))
    children = "".join(_unit_signature(child) for child in node
                       if isinstance(child.tag, str))
    return "<%s %s>%s%s</>" % (local_name(node.tag), " ".join(attrs),
                               text.strip(), children)


def form_data_aliases(path, journal=None, root=None):
    """Attribute names of a form whose type points at its owner object (Get-CatalogChildProjection)."""
    if journal is not None:
        data = _read_md(path, journal, root)
        if data is None:
            return set()
        try:
            root_node = etree.fromstring(data)
        except Exception as exc:  # noqa: BLE001 - a journaled source fails closed
            raise _context_error("form cannot be parsed: %s (%s)" % (path, exc))
    else:
        try:
            root_node = etree.parse(path).getroot()
        except Exception:  # noqa: BLE001
            return set()
    result = set()
    for attributes in root_node.iter():
        if not isinstance(attributes.tag, str) or local_name(attributes.tag) != "Attributes":
            continue
        for attribute in attributes:
            if not isinstance(attribute.tag, str) or local_name(attribute.tag) != "Attribute":
                continue
            name = attribute.get("name")
            for node in attribute.iter():
                if isinstance(node.tag, str) and local_name(node.tag) in ("Type", "TypeSet"):
                    text = "".join(node.itertext())
                    if re.search(r"cfg:\w+Object\.", text):
                        result.add(name)
    return result


def subsystem_content(element):
    if element is None:
        return []
    props = md_props(element)
    if props is None:
        return []
    content = next((c for c in props if local_name(c.tag) == "Content"), None)
    if content is None:
        return []
    result = []
    for item in content:
        if local_name(item.tag) != "Item":
            continue
        text = "".join(item.itertext()).strip()
        if text:
            result.append(text)
    return result


def subsystem_content_items(ext_element, cfg_element, prefix, rel,
                            cfg_name=None):
    """Content of a borrowed subsystem: every added reference must be in the configuration.

    A reference already present under its extension name while its target differs is a
    stale reference and is reported as CONFLICT (Get-SubsystemContentItems).
    """
    items = []
    cfg = subsystem_content(cfg_element)
    cfg_lower = {value.lower(): value for value in cfg}
    for ref in subsystem_content(ext_element):
        if "." not in ref:
            status = "TRANSFERRED" if ref in cfg else "NOT_TRANSFERRED"
            items.append({"Status": status, "Text": "content %s" % ref, "Loc": "",
                          "Section": rel, "Sub": [],
                          "Plan": None if status == "TRANSFERRED"
                          else {"Kind": "md-content", "Rel": rel, "Ref": ref},
                          "Marked": False})
            continue
        kind, name = ref.split(".", 1)
        bare = remove_prefix(name, prefix)
        target = "%s.%s" % (kind, bare)
        if target.lower() in cfg_lower:
            resolved = cfg_lower[target.lower()]
            suffix = "" if resolved == ref else " (found as %s)" % resolved
            items.append({"Status": "TRANSFERRED",
                          "Text": "content %s%s" % (ref, suffix), "Loc": "",
                          "Section": rel, "Sub": [], "Plan": None,
                          "Marked": False})
            continue
        if ref.lower() in cfg_lower and target.lower() != ref.lower():
            items.append({"Status": "CONFLICT",
                          "Text": "content %s — existing reference %s differs from %s"
                                  % (ref, cfg_lower[ref.lower()], target),
                          "Loc": "", "Section": rel, "Sub": [], "Plan": None,
                          "Marked": False})
            continue
        items.append({"Status": "NOT_TRANSFERRED", "Text": "content %s" % ref,
                      "Loc": "", "Section": rel, "Sub": [],
                      "Plan": {"Kind": "md-content", "Rel": rel, "Ref": target},
                      "Marked": False})
    return items


def own_unit_items(ext_dir, cfg_dir, type_name, name, child_tag, child_name,
                   prefix, rel):
    """S4b: an own Form/Command/Template child unit as a whole."""
    directory = CHILD_TYPE_DIR.get(type_name, type_name)
    base = os.path.join(directory, name, child_tag + "s", child_name)
    ext_desc = os.path.join(ext_dir, base + ".xml")
    cfg_desc = os.path.join(cfg_dir, base + ".xml")
    label = "%s %s" % (child_tag.lower(), child_name)
    if not os.path.isfile(ext_desc):
        return [{"Status": "MANUAL", "Text": label + " (descriptor not found)",
                 "Loc": "", "Section": rel, "Sub": [], "Plan": None, "Marked": False}]
    try:
        ext_root = etree.parse(ext_desc).getroot()
    except Exception:  # noqa: BLE001
        return [{"Status": "MANUAL", "Text": label + " (descriptor cannot be parsed)",
                 "Loc": "", "Section": rel, "Sub": [], "Plan": None, "Marked": False}]
    if not os.path.isfile(cfg_desc):
        return [{"Status": "NOT_TRANSFERRED", "Text": label, "Loc": "",
                 "Section": rel, "Sub": [], "Plan": None, "Marked": False}]
    try:
        cfg_root = etree.parse(cfg_desc).getroot()
    except Exception:  # noqa: BLE001
        return [{"Status": "DIVERGED", "Text": label + " (config descriptor broken)",
                 "Loc": "", "Section": rel, "Sub": [], "Plan": None, "Marked": False}]
    ext_first = next((c for c in ext_root if isinstance(c.tag, str)), None)
    cfg_first = next((c for c in cfg_root if isinstance(c.tag, str)), None)
    if child_tag == "Form":
        ext_form = os.path.join(os.path.dirname(ext_desc), child_name, "Ext", "Form.xml")
        cfg_form = os.path.join(os.path.dirname(cfg_desc), child_name, "Ext", "Form.xml")
        if not os.path.isfile(cfg_form):
            return [{"Status": "NOT_TRANSFERRED", "Text": label, "Loc": "",
                     "Section": rel, "Sub": [], "Plan": None, "Marked": False}]
        try:
            same = (_unit_signature(etree.parse(ext_form).getroot())
                    == _unit_signature(etree.parse(cfg_form).getroot()))
        except Exception:  # noqa: BLE001
            same = False
        status = "TRANSFERRED" if same else "DIVERGED"
        text = label if same else label + " (form payload differs)"
    elif child_tag == "Command":
        def actions(root):
            result = set()
            for node in root.iter():
                if local_name(node.tag) != "Command":
                    continue
                for action in node:
                    if local_name(action.tag) == "Action":
                        result.add("%s|%s" % (action.get("callType") or "",
                                              (action.text or "").strip()))
            return result
        ext_actions, cfg_actions = actions(ext_root), actions(cfg_root)
        if ext_actions == cfg_actions:
            status, text = "TRANSFERRED", label
        else:
            status = "DIVERGED"
            text = label + " (actions differ)"
    else:
        ext_payload = os.path.join(os.path.dirname(ext_desc), child_name, "Ext",
                                   "Template.xml")
        cfg_payload = os.path.join(os.path.dirname(cfg_desc), child_name, "Ext",
                                   "Template.xml")
        same = False
        if os.path.isfile(ext_payload) and os.path.isfile(cfg_payload):
            try:
                with open(ext_payload, "rb") as left, open(cfg_payload, "rb") as right:
                    same = left.read() == right.read()
            except OSError:
                same = False
        status = "TRANSFERRED" if same else "NOT_TRANSFERRED"
        text = label
    return [{"Status": status, "Text": text, "Loc": "", "Section": rel,
             "Sub": [], "Plan": None, "Marked": False}]


def column_items(ext_ts, cfg_ts, prefix, rel, ts_name):
    items = []
    ext_cols = [c for c in child_objects(ext_ts) if local_name(c.tag) == "Attribute"]
    cfg_cols = [c for c in child_objects(cfg_ts) if local_name(c.tag) == "Attribute"]
    cfg_names = [md_child_name(c) for c in cfg_cols]
    for column in ext_cols:
        name = md_child_name(column)
        if not name:
            continue
        hit = find_name_in(cfg_names, name, prefix)
        label = "attribute %s.%s" % (ts_name, name)
        suffix = " (found as %s)" % hit if hit and hit.lower() != name.lower() else ""
        if not hit:
            items.append({"Status": "NOT_TRANSFERRED", "Text": label, "Loc": "",
                          "Section": rel, "Sub": [], "Plan": None, "Marked": False})
            continue
        cfg_col = next((c for c in cfg_cols if md_child_name(c).lower() == hit.lower()),
                       None)
        ext_type = md_prop(md_props(column), "Type")
        cfg_type = md_prop(md_props(cfg_col), "Type") if cfg_col is not None else None
        if ext_type is not None and cfg_type is not None and not model_equal(
                type_model(ext_type, prefix), type_model(cfg_type, "")):
            items.append({"Status": "DIVERGED",
                          "Text": "%s%s (type differs)" % (label, suffix), "Loc": "",
                          "Section": rel, "Sub": [], "Plan": None, "Marked": False})
        else:
            items.append({"Status": "TRANSFERRED", "Text": label + suffix, "Loc": "",
                          "Section": rel, "Sub": [], "Plan": None, "Marked": False})
    return items


def parse_predefined(path, journal=None, root=None):
    if journal is not None:
        data = _read_md(path, journal, root)
        if data is None:
            return None
        try:
            root = etree.fromstring(data)
        except Exception as exc:  # noqa: BLE001
            raise _context_error("predefined data cannot be parsed: %s" % exc)
    else:
        root = etree.parse(path).getroot()
    entries = []
    by_id, by_name = {}, {}

    def walk(container, parent_id):
        for node in container:
            if local_name(node.tag) != "Item":
                continue
            item_id = (node.get("id") or "").lower()
            fields = {}
            for child in node:
                if local_name(child.tag) in ("Name", "Code", "Description",
                                             "IsFolder", "ExtensionState", "ChildItems",
                                             "Type", "AccountType", "OffBalance", "Order",
                                             "AccountingFlags", "ExtDimensionTypes",
                                             "ActionPeriodIsBase"):
                    fields[local_name(child.tag)] = child
            name = "".join(fields["Name"].itertext()).strip() if "Name" in fields else ""
            state = ("".join(fields["ExtensionState"].itertext()).strip()
                     if "ExtensionState" in fields else "AdoptedCheck")
            extra = ""
            for key in ("AccountType", "OffBalance", "Order", "AccountingFlags",
                        "ExtDimensionTypes", "ActionPeriodIsBase"):
                if key in fields:
                    extra += node_canon(fields[key]) + "\0"
            entry = {
                "Id": item_id, "Name": name, "State": state,
                "Code": "".join(fields["Code"].itertext()).strip() if "Code" in fields else "",
                "Description": ("".join(fields["Description"].itertext()).strip()
                                if "Description" in fields else ""),
                "Folder": ("IsFolder" in fields
                           and "".join(fields["IsFolder"].itertext()).strip() == "true"),
                "Parent": parent_id, "Extra": extra,
                "Type": fields.get("Type"), "Node": node,
            }
            entries.append(entry)
            if item_id:
                by_id[item_id] = entry
            if name:
                by_name[name] = entry
            if "ChildItems" in fields:
                walk(fields["ChildItems"], item_id)

    walk(root, "")
    return {"Entries": entries, "ById": by_id, "ByName": by_name}


def predefined_code(item, owner_props):
    code = item["Code"]
    if code and owner_props is not None:
        code_type = md_prop(owner_props, "CodeType")
        if code_type is not None and "".join(code_type.itertext()).strip() == "Number":
            try:
                value = float(code.replace(",", "."))
                code = ("%d" % value) if value == int(value) else repr(value)
            except ValueError:
                pass
    return code.rstrip()


def predefined_code_key(item, owner_props):
    code = predefined_code(item, owner_props)
    if not code or owner_props is None:
        return ""
    unique = md_prop(owner_props, "CheckUnique")
    if unique is None or "".join(unique.itertext()).strip() != "true":
        return ""
    series = md_prop(owner_props, "CodeSeries")
    series_text = "".join(series.itertext()).strip() if series is not None else ""
    parent = item["Parent"] if series_text in ("WithinSubordination",
                                              "WithinOwnerSubordination") else ""
    return "%s|%s" % (parent, code)


def predefined_items(ext_dir, cfg_dir, type_name, name, rel, prefix=""):
    directory = CHILD_TYPE_DIR.get(type_name, type_name)
    ext_path = os.path.join(ext_dir, directory, name, "Ext", "Predefined.xml")
    cfg_path = os.path.join(cfg_dir, directory, name, "Ext", "Predefined.xml")
    if not os.path.isfile(ext_path):
        return []
    try:
        ext_tree = parse_predefined(ext_path)
    except Exception:  # noqa: BLE001
        return [{"Status": "MANUAL", "Text": "predefined data cannot be parsed",
                 "Loc": "", "Section": rel, "Sub": [], "Plan": None, "Marked": False}]
    native = [entry for entry in ext_tree["Entries"] if entry["State"] == "Native"]
    if not native:
        return []
    cfg_tree = None
    if os.path.isfile(cfg_path):
        try:
            cfg_tree = parse_predefined(cfg_path)
        except Exception:  # noqa: BLE001
            cfg_tree = None
    if cfg_tree is None:
        cfg_tree = {"Entries": [], "ById": {}, "ByName": {}}
    owner_props = None
    try:
        owner = etree.parse(os.path.join(cfg_dir, directory, name + ".xml")).getroot()
        first = next((c for c in owner if isinstance(c.tag, str)), None)
        owner_props = md_props(first)
    except Exception:  # noqa: BLE001
        owner_props = None
    taken = set(cfg_tree["ByName"].keys())
    parent_map = {}
    for entry in ext_tree["Entries"]:
        if entry["State"] != "Native":
            match = cfg_tree["ById"].get(entry["Id"]) or cfg_tree["ByName"].get(entry["Name"])
            if match:
                parent_map[entry["Id"]] = match["Id"]
            continue
    items = []
    conflicts = []
    matched = 0
    added = []
    for entry in native:
        parent_ext = entry["Parent"]
        parent_target = ""
        if parent_ext:
            if parent_ext not in parent_map:
                conflicts.append("cannot match the adopted parent of %s" % entry["Name"])
                continue
            parent_target = parent_map[parent_ext]
        same = cfg_tree["ById"].get(entry["Id"])
        if same is not None:
            # same UUID: the platform identity wins over the spelling
            target = same["Name"]
        else:
            target = find_name_in(cfg_tree["ByName"].keys(), entry["Name"],
                                  prefix)
            if target is None:
                target = remove_prefix(entry["Name"], prefix)
                if target in cfg_tree["ByName"]:
                    conflict = cfg_tree["ByName"][target]
                    conflicts.append("predefined name %s is used by %s, expected %s"
                                     % (entry["Name"], conflict["Id"], entry["Id"]))
                    continue
        cfg_entry = cfg_tree["ById"].get(entry["Id"]) or cfg_tree["ByName"].get(target)
        if cfg_entry is None:
            added.append(entry["Name"])
            parent_map[entry["Id"]] = entry["Id"]
            continue
        if same is None and cfg_entry["Id"] != entry["Id"]:
            conflicts.append("predefined name %s is used by %s, expected %s"
                             % (entry["Name"], cfg_entry["Id"], entry["Id"]))
            continue
        differences = []
        if cfg_entry["Parent"] != parent_target:
            differences.append("parent")
        if predefined_code(cfg_entry, owner_props) != predefined_code(entry, owner_props):
            differences.append("code")
        if cfg_entry["Description"] != entry["Description"]:
            differences.append("description")
        if cfg_entry["Folder"] != entry["Folder"]:
            differences.append("folder")
        if cfg_entry["Extra"] != entry["Extra"]:
            differences.append("properties")
        if type_model(entry["Type"], "").get("Types") and not model_equal(
                type_model(cfg_entry["Type"], ""), type_model(entry["Type"], "")):
            differences.append("type")
        if differences:
            conflicts.append("predefined item %s (%s) differs: %s"
                             % (entry["Name"], entry["Id"], ", ".join(differences)))
            continue
        matched += 1
        parent_map[entry["Id"]] = cfg_entry["Id"]
    if conflicts:
        for reason in conflicts:
            items.append({"Status": "CONFLICT", "Text": "predefined items — %s" % reason,
                          "Loc": "", "Section": rel, "Sub": [], "Plan": None,
                          "Marked": False})
        return items
    status = "NOT_TRANSFERRED" if added else "TRANSFERRED"
    label = "predefined items (%s)" % ", ".join(entry["Name"] for entry in native)
    if added:
        label += ": + %s" % ", ".join(added)
    items.append({"Status": status, "Text": label, "Loc": "", "Section": rel,
                  "Sub": [], "Plan": None, "Marked": False})
    return items


def own_child_items(ext_element, cfg_element, prefix, rank, rel, ext_dir,
                    type_name, name, cfg_dir=""):
    """Direct own children of an adopted object: presence, type and adopted
    child property overrides. Nested tabular columns are not covered here."""
    items = []
    ext_kids = child_objects(ext_element)
    cfg_kids = child_objects(cfg_element)
    file_kinds = ("Form", "Template", "Command")
    directory = CHILD_TYPE_DIR.get(type_name, type_name)
    for child in ext_kids:
        tag = local_name(child.tag)
        child_name = md_child_name(child)
        if not child_name:
            continue
        label = "%s %s" % (re.sub(r'(?<=[a-z])(?=[A-Z])', ' ', tag).lower(),
                           child_name)
        if tag in file_kinds and not any(isinstance(c.tag, str) for c in child):
            descriptor = os.path.join(ext_dir, directory, name, tag + "s",
                                      child_name + ".xml")
            from_meta = None
            try:
                from_meta = etree.parse(descriptor).getroot()
            except Exception:  # noqa: BLE001 - a missing descriptor is an own child
                from_meta = None
            if from_meta is not None:
                first = next((c for c in from_meta if isinstance(c.tag, str)), None)
                if first is not None and is_adopted(first):
                    continue
        cfg_peers = [c for c in cfg_kids if local_name(c.tag) == tag]
        cfg_names = [md_child_name(c) for c in cfg_peers]
        hit = find_name_in(cfg_names, child_name, prefix)
        suffix = " (found as %s)" % hit if hit and hit.lower() != child_name.lower() else ""
        if not is_adopted(child):
            if tag in file_kinds:
                items.extend(own_unit_items(ext_dir, cfg_dir, type_name, name,
                                            tag, child_name, prefix, rel))
                continue
            cfg_node = next((c for c in cfg_peers
                             if md_child_name(c).lower() == (hit or "").lower()), None)
            if not hit:
                items.append({"Status": "NOT_TRANSFERRED", "Text": label,
                              "Loc": "", "Section": rel, "Sub": [], "Plan": None,
                              "Marked": False})
                continue
            ext_type = md_prop(md_props(child), "Type")
            cfg_type = md_prop(md_props(cfg_node), "Type") if cfg_node is not None else None
            if ext_type is not None and cfg_type is not None and not model_equal(
                    type_model(ext_type, prefix), type_model(cfg_type, "")):
                items.append({"Status": "DIVERGED",
                              "Text": "%s%s (type differs)" % (label, suffix),
                              "Loc": "", "Section": rel, "Sub": [], "Plan": None,
                              "Marked": False})
            else:
                items.append({"Status": "TRANSFERRED", "Text": label + suffix,
                              "Loc": "", "Section": rel, "Sub": [], "Plan": None,
                              "Marked": False})
            if tag == "TabularSection" and cfg_node is not None:
                items.extend(column_items(child, cfg_node, prefix, rel, child_name))
            continue
        cfg_node = next((c for c in cfg_peers
                         if md_child_name(c).lower() == (hit or "").lower()), None)
        items.extend(object_property_items(child, cfg_node, prefix, rank, rel,
                                           subject=label))
        if tag == "TabularSection" and cfg_node is not None:
            items.extend(column_items(child, cfg_node, prefix, rel, child_name))
    return items
