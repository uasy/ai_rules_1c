#!/usr/bin/env python3
# cfe-transfer — predefined items: strict reader and borrowed plan.
# Canonical port of Get-PredefinedTree / Get-BorrowedPredefinedPlan: the format
# is validated (root, namespace, version, xsi:type, allowed fields, ids, names,
# hierarchy), and only Native items are planned. A binding is ready only when the
# item already exists in the configuration; new or renamed items stay WAITING
# until the plan is written, so a convertible name is never reported as done.
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.

import re

from lxml import etree

import _cfe_transfer_form_diff as form_diff
from _cfe_transfer_bsl_context import (ContextError, _ci_get, _ci_key,
                                       canon_node, read_xml_state)

PREDEFINED_NS = "http://v8.1c.ru/8.3/xcf/predef"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
KIND_TYPES = {
    "Catalog": "CatalogPredefinedItems",
    "ChartOfCharacteristicTypes": "PlanOfCharacteristicKindPredefinedItems",
    "ChartOfAccounts": "ChartOfAccountsPredefinedItems",
    "ChartOfCalculationTypes": "CalculationTypePredefinedItems",
}
SIMPLE_FIELDS = {
    "Catalog": ["Name", "Code", "Description", "IsFolder"],
    "ChartOfCharacteristicTypes": ["Name", "Code", "Description", "IsFolder"],
    "ChartOfAccounts": ["Name", "Code", "Description"],
    "ChartOfCalculationTypes": ["Name", "Code", "Description"],
}
EXTRA_FIELDS = {
    "Catalog": [],
    "ChartOfCharacteristicTypes": ["Type"],
    "ChartOfAccounts": ["AccountType", "OffBalance", "Order",
                        "AccountingFlags", "ExtDimensionTypes"],
    "ChartOfCalculationTypes": ["ActionPeriodIsBase"],
}
ID_RE = re.compile(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
NAME_RE = re.compile(r"^\w+$")


def _local(tag):
    return form_diff.local_name(tag)


def _field_text(node):
    return "".join(node.itertext())


def node_canon(node):
    """Get-NodeCanon / Add-NodeCanon: PS text, children and tails."""
    return canon_node(node)


def _collapse(text):
    if not text:
        return ""
    return re.sub(r"\s+", " ", text).strip()


def _owner_prop(owner_props, name):
    if owner_props is None:
        return ""
    for child in owner_props:
        if isinstance(child.tag, str) and _local(child.tag) == name:
            return _field_text(child).strip()
    return ""


DECIMAL_RE = re.compile(
    r"^\s*([+-]?)(?:([0-9]+)(?:\.([0-9]*))?|\.([0-9]+))"
    r"(?:[eE]([+-]?[0-9]+))?\s*$")
DECIMAL_MAX = (1 << 96) - 1
DECIMAL_MAX_SCALE = 28
DECIMAL_EXPONENT_LIMIT = 1000
DECIMAL_DIGIT_LIMIT = 1000


def _round_half_even(value, divisor):
    quotient, remainder = divmod(value, divisor)
    twice = remainder * 2
    if twice > divisor or (twice == divisor and quotient % 2 == 1):
        quotient += 1
    return quotient


def parse_dotnet_decimal(text):
    """decimal.TryParse(NumberStyles.Float, InvariantCulture) as (sign, coeff, scale).

    One rounding to the final scale, a bounded exponent/digit length, and an
    explicit ContextError for anything the canonical parse would reject.
    """
    match = DECIMAL_RE.match(str(text))
    if not match:
        raise ContextError("invalid predefined numeric code %s" % text)
    sign, whole, fraction, leading_fraction, exponent = match.groups()
    if fraction is None:
        fraction = leading_fraction or ""
    digits = (whole or "") + fraction
    if not digits:
        raise ContextError("invalid predefined numeric code %s" % text)
    if len(digits) > DECIMAL_DIGIT_LIMIT:
        raise ContextError("invalid predefined numeric code %s" % text)
    exponent_text = exponent or "0"
    if len(exponent_text.lstrip("+-")) > 6:
        # Bounded refusal: exact .NET behaviour for super-large exponents is
        # not independently verified here, so this stays an explicit temporary
        # strict refusal instead of a fabricated zero/overflow.
        raise ContextError("invalid predefined numeric code %s" % text)
    exponent_value = int(exponent_text)
    if abs(exponent_value) > DECIMAL_EXPONENT_LIMIT:
        raise ContextError("invalid predefined numeric code %s" % text)
    coefficient = int(digits)
    scale = len(fraction) - exponent_value
    if coefficient == 0:
        return (1 if sign == "-" else 0, 0, DECIMAL_MAX_SCALE)
    if scale < 0:
        shift = -scale
        if len(str(coefficient)) + shift > 29:
            raise ContextError("invalid predefined numeric code %s" % text)
        coefficient *= 10 ** shift
        scale = 0
    if scale > DECIMAL_MAX_SCALE:
        divisor = 10 ** (scale - DECIMAL_MAX_SCALE)
        coefficient = _round_half_even(coefficient, divisor)
        scale = DECIMAL_MAX_SCALE
    if coefficient > DECIMAL_MAX:
        raise ContextError("invalid predefined numeric code %s" % text)
    return (1 if sign == "-" else 0, coefficient, scale)


def format_g29(parsed):
    """decimal.ToString('G29', InvariantCulture)."""
    sign, coefficient, scale = parsed
    if coefficient == 0:
        return "0"
    digits = str(coefficient)
    exponent = len(digits) - 1 - scale
    prefix = "-" if sign else ""
    if -5 < exponent < 29:
        if scale == 0:
            body = digits
        else:
            if len(digits) <= scale:
                digits = "0" * (scale - len(digits) + 1) + digits
            body = digits[:-scale] + "." + digits[-scale:]
            body = body.rstrip("0").rstrip(".")
            if not body:
                body = "0"
        return prefix + body
    mantissa = digits[0]
    tail = digits[1:].rstrip("0")
    if tail:
        mantissa += "." + tail
    return "%s%sE%s%02d" % (prefix, mantissa,
                            "+" if exponent >= 0 else "-", abs(exponent))


def predefined_code_value(item, owner_props):
    """Get-PredefinedCodeValue: numeric codes become G29 invariant text."""
    code = item.get("Code") or ""
    if code and _owner_prop(owner_props, "CodeType") == "Number":
        return format_g29(parse_dotnet_decimal(code))
    return code


def predefined_code_key(item, owner_props):
    """Get-PredefinedCodeKey: parent|code when uniqueness is checked."""
    code = predefined_code_value(item, owner_props).rstrip()
    if not code or _owner_prop(owner_props, "CheckUnique") != "true":
        return ""
    series = _owner_prop(owner_props, "CodeSeries")
    parent = item.get("Parent", "") if series in ("WithinSubordination",
                                                  "WithinOwnerSubordination") else ""
    return "%s|%s" % (parent, code)


def _ns(tag):
    return tag.split("}", 1)[0].lstrip("{") if tag.startswith("{") else ""


def _is_item(node):
    return isinstance(node.tag, str) and node.tag == "{%s}Item" % PREDEFINED_NS


def _is_container(node):
    return isinstance(node.tag, str) \
        and node.tag == "{%s}ChildItems" % PREDEFINED_NS


def read_predefined(path, kind, version, borrowed=False, journal=None):
    """Get-PredefinedTree for the four predefined kinds; None when absent."""
    if kind not in KIND_TYPES:
        raise ContextError("unsupported predefined kind %s" % kind)
    state, root, error = read_xml_state(path, journal)
    if state == "absent":
        return None
    if state == "unreadable":
        raise ContextError("predefined %s cannot be read: %s" % (kind, error))
    return read_predefined_tree(root, kind, version, borrowed)


def read_predefined_tree(root, kind, version, borrowed=False):
    """Get-PredefinedTree over an already parsed tree (projected or on disk)."""
    if kind not in KIND_TYPES:
        raise ContextError("unsupported predefined kind %s" % kind)
    if root.tag != "{%s}PredefinedData" % PREDEFINED_NS:
        raise ContextError("unsupported Predefined.xml format")
    root_version = root.get("version")
    if version and root_version != version:
        raise ContextError("unsupported Predefined.xml format: version %r"
                           % root_version)
    if root.get("{%s}type" % XSI_NS) != KIND_TYPES[kind]:
        raise ContextError("unsupported Predefined.xml format: type")
    allowed = set(SIMPLE_FIELDS[kind]) | set(EXTRA_FIELDS[kind])
    if borrowed:
        allowed.add("ExtensionState")
    if kind != "ChartOfCalculationTypes":
        allowed.add("ChildItems")
    v8_ns = root.nsmap.get("v8")
    type_re = re.compile(r"^(Type|TypeSet|TypeId|\w+Qualifiers)$")

    containers = [root]
    for node in root.iter():
        if _is_container(node):
            containers.append(node)
    for container in containers:
        for child in container:
            if isinstance(child.tag, str) and not _is_item(child):
                raise ContextError("unsupported predefined list element")

    entries, by_id, by_name = [], {}, {}
    for item in root.iter():
        if not _is_item(item):
            continue
        parent = item.getparent()
        parent_id = ""
        if parent is not None and parent is not root:
            if not _is_container(parent):
                raise ContextError("invalid predefined hierarchy")
            folder_node = parent.getparent()
            parent_id = (folder_node.get("id") or "").lower() if folder_node is not None else ""
            if parent_id not in by_id or not by_id[parent_id]["Folder"]:
                raise ContextError("invalid predefined parent %s" % parent_id)
        fields = {}
        for leaf in item:
            if not isinstance(leaf.tag, str):
                continue
            if _ns(leaf.tag) != PREDEFINED_NS:
                raise ContextError("unsupported predefined field %s"
                                   % _local(leaf.tag))
            name = _local(leaf.tag)
            if name not in allowed or name in fields:
                raise ContextError("unsupported predefined field %s" % name)
            fields[name] = leaf
        for name in SIMPLE_FIELDS[kind]:
            if name not in fields:
                raise ContextError("invalid predefined field %s" % name)
            if any(isinstance(child.tag, str) for child in fields[name]):
                raise ContextError("invalid predefined field %s" % name)
        type_node = fields.get("Type")
        if type_node is not None:
            for child in type_node:
                if not isinstance(child.tag, str):
                    continue
                if v8_ns is None or _ns(child.tag) != v8_ns \
                        or not type_re.match(_local(child.tag)):
                    raise ContextError("unsupported predefined type field %s"
                                       % _local(child.tag))
        folder_field = fields.get("IsFolder")
        folder = kind == "ChartOfAccounts"
        if folder_field is not None:
            value = _field_text(folder_field)
            if value not in ("true", "false"):
                raise ContextError("invalid predefined item %s"
                                   % _field_text(fields["Name"]))
            folder = folder or value == "true"
        item_id = (item.get("id") or "").lower()
        name = _field_text(fields["Name"])
        if not ID_RE.match(item_id) or not NAME_RE.match(name) \
                or item_id in by_id or _ci_get(by_name, name):
            raise ContextError("invalid or duplicate predefined item %s (%s)"
                               % (name, item_id))
        state_value = "AdoptedCheck"
        state_field = fields.get("ExtensionState")
        if state_field is not None:
            if any(isinstance(child.tag, str) for child in state_field):
                raise ContextError(
                    "unsupported predefined extension state for %s" % name)
            state_value = _field_text(state_field)
            if borrowed and state_value not in ("Native", "AdoptedCheck",
                                                "AdoptedNotify"):
                raise ContextError(
                    "unsupported predefined extension state %r for %s"
                    % (state_value, name))
        extras = []
        for extra_name in EXTRA_FIELDS[kind]:
            extras.append(node_canon(fields.get(extra_name)))
        entry = {"Id": item_id, "Name": name, "State": state_value,
                 "Folder": folder, "Parent": parent_id,
                 "Code": _field_text(fields["Code"]),
                 "Description": _field_text(fields["Description"]),
                 "Extra": "\0".join(extras), "Type": fields.get("Type"),
                 "Node": item}
        entries.append(entry)
        by_id[item_id] = entry
        by_name[_ci_key(name)] = entry
    return {"Entries": entries, "ById": by_id, "ByName": by_name}


def _target_name(name, prefix, taken, add_dev, dev_prefixes):
    return form_diff.get_target_name(name, prefix, taken, add_dev,
                                     dev_prefixes)


def _entry_difference(same, entry, owner_props):
    if same["Parent"] != entry["Parent"]:
        return "parent"
    if same["Folder"] != entry["Folder"]:
        return "folder"
    if same["Description"] != entry["Description"]:
        return "description"
    if same.get("Extra", "") != entry.get("Extra", ""):
        return "extra"
    left = format_g29_safe(same, owner_props)
    right = format_g29_safe(entry, owner_props)
    if left != right:
        return "code"
    from _cfe_transfer_bsl_context import md_type_model, test_type_model_equal
    if not test_type_model_equal(md_type_model(same.get("Type"), ""),
                                 md_type_model(entry.get("Type"), "")):
        return "type"
    return None


def format_g29_safe(entry, owner_props):
    code = entry.get("Code") or ""
    if code and _owner_prop(owner_props, "CodeType") == "Number":
        try:
            return format_g29(parse_dotnet_decimal(code))
        except ContextError:
            return "<invalid>"
    return code


def borrow_plan(source, destination, owner_id, prefix, add_dev=False,
                dev_prefixes=(), owner_props=None):
    """Get-BorrowedPredefinedPlan: ready bindings and waiting items.

    A binding is Ready only when the item already exists in the destination;
    planned new names are reported as Waiting, never as transferred.
    """
    existing = destination or {"Entries": [], "ById": {}, "ByName": {}}
    taken = {_ci_key(entry["Name"]) for entry in existing["Entries"]}
    parents = {"": ""}
    bindings, waiting, renamed, kept = {}, {}, [], []
    for entry in source["Entries"]:
        parent = parents.get(entry["Parent"])
        if entry["State"] != "Native":
            match = existing["ById"].get(entry["Id"]) \
                or _ci_get(existing["ByName"], entry["Name"])
            if entry["State"] == "AdoptedCheck" and match is not None \
                    and parent is not None and match["Folder"] \
                    and match["Name"].lower() == entry["Name"].lower() \
                    and match["Parent"] == parent:
                parents[entry["Id"]] = match["Id"]
            continue
        if parent is None:
            return {"Status": "CONFLICT",
                    "Reason": "cannot match the adopted parent of %s"
                              % entry["Name"]}
        same = _ci_get(existing["ById"], entry["Id"])
        if same is not None:
            difference = _entry_difference(same, entry, owner_props)
            if difference is not None:
                return {"Status": "CONFLICT",
                        "Reason": "predefined item %s (%s) differs in %s"
                                  % (entry["Name"], entry["Id"], difference)}
            choice = {"Name": same["Name"], "Taken": False}
            bindings[_ci_key("%s.%s" % (owner_id, entry["Name"]))] = same["Name"]
            if same["Name"].lower() == entry["Name"].lower():
                kept.append(same["Name"])
        else:
            choice = _target_name(entry["Name"], prefix, taken, add_dev,
                                  dev_prefixes)
            if choice.get("Taken"):
                return {"Status": "CONFLICT",
                        "Reason": "predefined name %s is occupied (%s)"
                                  % (entry["Name"], choice.get("Note", ""))}
            waiting[_ci_key("%s.%s" % (owner_id, entry["Name"]))] = (
                "waiting for predefined item %s.%s"
                % (owner_id, entry["Name"]))
            renamed.append({"Name": entry["Name"], "Target": choice["Name"]})
        taken.add(_ci_key(choice["Name"]))
        parents[entry["Id"]] = entry["Id"]
    return {"Bindings": bindings, "Waiting": waiting,
            "Names": [entry["Name"] for entry in source["Entries"]],
            "Kept": kept, "Renamed": renamed}


def descriptor_version(path, journal=None):
    state, root, error = read_xml_state(path, journal)
    if state != "ok":
        raise ContextError("descriptor cannot be read: %s" % error)
    return root.get("version") or ""


def merge_predefined(destination_root, source, existing, plan, kind,
                     owner_props=None, config_uuid_text="", prefix=""):
    """Merge-PredefinedTree: append planned Native items, refuse any conflict."""
    if destination_root is None:
        return None, []
    added = []
    codes = set()
    for entry in existing["Entries"]:
        key = predefined_code_key(entry, owner_props)
        if key:
            codes.add(key)
    source_by_name = {_ci_key(entry["Name"]): entry for entry in source["Entries"]}
    renamed = {entry["Name"]: entry["Target"] for entry in plan.get("Renamed", [])}
    for name, target in renamed.items():
        entry = source_by_name.get(_ci_key(name))
        if entry is None or entry.get("State") != "Native":
            continue
        node = entry.get("Node")
        if node is None:
            raise ContextError("predefined item %s has no XML node" % name)
        container = destination_root
        if entry.get("Parent"):
            parent = existing["ById"].get(entry["Parent"])
            if parent is None:
                raise ContextError("cannot merge predefined parent %s"
                                   % entry["Parent"])
            parent_node = next(
                (node for node in destination_root.iter()
                 if isinstance(node.tag, str) and _local(node.tag) == "Item"
                 and (node.get("id") or "").lower()
                 == entry["Parent"].lower()), None)
            if parent_node is None:
                raise ContextError("cannot merge predefined parent %s"
                                   % entry["Parent"])
            container = next((child for child in parent_node
                              if isinstance(child.tag, str)
                              and _local(child.tag) == "ChildItems"), None)
            if container is None:
                container = etree.SubElement(
                    parent_node, "{%s}ChildItems" % PREDEFINED_NS)
        same = _ci_get(existing["ByName"], name)
        if same is not None:
            raise ContextError("predefined name %s is already used by %s"
                               % (name, same["Id"]))
        key = predefined_code_key(entry, owner_props)
        if key and key in codes:
            raise ContextError("predefined code %s is already used" % key)
        if key:
            codes.add(key)
        _append_entry(container, entry, target, config_uuid_text)
        added.append(target)
    return destination_root, added


def _append_entry(container, entry, target, config_uuid_text):
    """The Merge-PredefinedTree insert step: a copy without hierarchy/state.

    ``ImportNode`` brings the source subtree with its prefixes; the copy is
    re-serialised and parsed so every namespace it uses is declared on the
    fragment itself. No ``xmlns`` pseudo-attribute is ever set: the destination
    keeps a legal, self-contained fragment even for a custom source prefix.
    """
    import copy
    node = entry.get("Node")
    if node is None:
        raise ContextError("predefined item %s has no XML node"
                           % entry["Name"])
    fragment = etree.tostring(copy.deepcopy(node))
    new_node = etree.fromstring(fragment)
    for child in list(new_node):
        if isinstance(child.tag, str) and \
                _local(child.tag) in ("ChildItems", "ExtensionState"):
            new_node.remove(child)
    for child in new_node:
        if not isinstance(child.tag, str) or _local(child.tag) != "Name":
            continue
        if target != entry.get("Name"):
            # InnerText = target: children and their tails are replaced.
            for grand in list(child):
                child.remove(grand)
            child.text = target
        break
    if config_uuid_text:
        from _cfe_transfer_md import metadata_transfer_uuid
        for node_uuid in new_node.iter():
            if isinstance(node_uuid.tag, str) and node_uuid.get("uuid"):
                node_uuid.set("uuid", metadata_transfer_uuid(
                    _local(node_uuid.tag), node_uuid.get("uuid"),
                    config_uuid_text))
    container.append(new_node)
    return new_node


def merge_transfer(destination_root, source, existing, owner_props=None,
                   config_uuid_text="", journal=None):
    """Merge-PredefinedTree for an own transfer: matched ids must be equal.

    The canonical merge compares every wanted item by id first (parent, name,
    code, description, folder, extra and type model), then refuses a name or a
    code collision, and only then appends the item. ``$wanted`` is the source
    tree, so item names are copied verbatim, never renamed.
    """
    added = []
    matched = 0
    codes = {}
    for entry in existing["Entries"]:
        key = predefined_code_key(entry, owner_props)
        if key:
            codes[key] = entry
    for entry in source["Entries"]:
        same = _ci_get(existing["ById"], entry["Id"])
        if same is not None:
            difference = _entry_difference(same, entry, owner_props)
            if difference == "parent":
                raise ContextError(
                    "predefined item %s (%s) differs in properties or parent"
                    % (entry["Name"], entry["Id"]))
            if difference is not None:
                raise ContextError("predefined item %s (%s) differs in %s"
                                   % (entry["Name"], entry["Id"], difference))
            matched += 1
            continue
        collision = _ci_get(existing["ByName"], entry["Name"])
        if collision is not None:
            raise ContextError(
                "predefined name %s is used by %s, expected %s"
                % (entry["Name"], collision["Id"], entry["Id"]))
        key = predefined_code_key(entry, owner_props)
        if key and key in codes:
            raise ContextError("predefined code %s is already used by %s"
                               % (entry["Code"], codes[key]["Name"]))
        if key:
            codes[key] = entry
        container = destination_root
        if entry.get("Parent"):
            if _ci_get(existing["ById"], entry["Parent"]) is None:
                raise ContextError("cannot merge predefined parent %s"
                                   % entry["Parent"])
            parent_node = next(
                (node for node in destination_root.iter()
                 if isinstance(node.tag, str) and _local(node.tag) == "Item"
                 and (node.get("id") or "").lower()
                 == entry["Parent"].lower()), None)
            if parent_node is None:
                raise ContextError("cannot merge predefined parent %s"
                                   % entry["Parent"])
            container = next((child for child in parent_node
                              if isinstance(child.tag, str)
                              and _local(child.tag) == "ChildItems"), None)
            if container is None:
                container = etree.SubElement(
                    parent_node, "{%s}ChildItems" % PREDEFINED_NS)
        node = _append_entry(container, entry, entry["Name"], config_uuid_text)
        merged = {"Node": node, "Id": entry["Id"], "Name": entry["Name"],
                  "Parent": entry.get("Parent") or "",
                  "Folder": entry["Folder"], "Description": entry["Description"],
                  "Code": entry["Code"], "Extra": entry.get("Extra", ""),
                  "Type": entry.get("Type")}
        existing["ById"][entry["Id"]] = merged
        existing["ByName"][_ci_key(entry["Name"])] = merged
        existing["Entries"].append(merged)
        added.append(entry["Name"])
    return destination_root, added, matched
