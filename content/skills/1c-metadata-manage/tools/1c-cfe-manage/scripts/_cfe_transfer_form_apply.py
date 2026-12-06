#!/usr/bin/env python3
# cfe-transfer (S5b) — managed-form plan application.
# Canonical Apply-FormOp port for the basic family: attributes/commands/
# parameters, columns, elements, moves, properties (element and form), events,
# conditional appearance and command/event bindings. The applier is pure: it
# returns new form bytes, writes nothing, and never touches the module. Module
# intercepts stay with the BSL writer. IDs come from the canonical separate pools
# (elements, attributes, commands, columns per attribute); copied nodes get new
# ids even when a command/event binding reuses an old node. Existing comments,
# processing instructions, whitespace, BOM and EOL are preserved.
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.

import os
from collections.abc import Mapping
import re

from lxml import etree

import _cfe_transfer_form_diff as form_diff


class FormApplyError(Exception):
    pass


def _parser():
    return etree.XMLParser(remove_blank_text=False, resolve_entities=False,
                           no_network=True, load_dtd=False)


class FormDocument:
    """A form file kept with its BOM, EOL and existing whitespace tree."""

    def __init__(self, path, data, root, bom, eol):
        self.path = path
        self.data = data
        self.root = root
        self.bom = bom
        self.eol = eol

    @classmethod
    def from_bytes(cls, path, data):
        """Parse already-captured form bytes; BOM/EOL and the tree are kept."""
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError("form data must be bytes-like, not %s"
                            % type(data).__name__)
        data = bytes(data)
        bom = data.startswith(b"\xef\xbb\xbf")
        text = data[3:].decode("utf-8") if bom else data.decode("utf-8")
        eol = "\r\n" if "\r\n" in text else "\n"
        try:
            root = etree.fromstring(data[3:] if bom else data, _parser())
        except Exception as exc:  # noqa: BLE001
            raise FormApplyError("form cannot be parsed: %s (%s)"
                                 % (path, exc))
        return cls(path, data, root, bom, eol)

    @classmethod
    def read(cls, path):
        try:
            with open(path, "rb") as handle:
                data = handle.read()
        except OSError as exc:
            raise FormApplyError("form cannot be read: %s (%s)"
                                 % (path, type(exc).__name__))
        return cls.from_bytes(path, data)

    def to_bytes(self):
        body = etree.tostring(self.root, encoding="unicode")
        text = '<?xml version="1.0" encoding="UTF-8"?>' + self.eol + body
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        text = text.replace("\n", self.eol)
        data = text.encode("utf-8")
        return (b"\xef\xbb\xbf" if self.bom else b"") + data


class IdPools:
    """Get-FormIdPools: elements, attributes, commands and columns are separate."""

    def __init__(self):
        self.elem = 0
        self.attr = 0
        self.cmd = 0
        self.col = {}

    @classmethod
    def from_root(cls, root):
        pools = cls()
        for node in root.iter():
            if not isinstance(node.tag, str):
                continue
            value = node.get("id")
            if value is None:
                continue
            try:
                number = int(value)
            except (TypeError, ValueError):
                continue
            local = form_diff.local_name(node.tag)
            if local == "Attribute":
                pools.attr = max(pools.attr, number)
            elif local == "Command":
                pools.cmd = max(pools.cmd, number)
            elif local == "Column":
                owner = node.getparent()
                while owner is not None and form_diff.local_name(owner.tag) != "Attribute":
                    owner = owner.getparent()
                key = (owner.get("name") or "").lower() if owner is not None else ""
                pools.col[key] = max(pools.col.get(key, 0), number)
            else:
                pools.elem = max(pools.elem, number)
        return pools

    def next_id(self, node, column_owner=""):
        local = form_diff.local_name(node.tag)
        if local == "Attribute":
            self.attr += 1
            return str(self.attr)
        if local == "Command":
            self.cmd += 1
            return str(self.cmd)
        if local == "Column":
            key = (column_owner or "").lower()
            self.col[key] = self.col.get(key, 0) + 1
            return str(self.col[key])
        self.elem += 1
        return str(self.elem)


def _imported(node):
    copy = etree.fromstring(etree.tostring(node), _parser())
    copy.tail = None
    return copy


def _child(parent, name):
    return next((c for c in parent if isinstance(c.tag, str)
                 and form_diff.local_name(c.tag) == name), None)


def _section(root, name):
    node = _child(root, name)
    if node is None:
        node = etree.SubElement(root, "{%s}%s" % (form_diff.D_NS, name))
    return node


def _name_map(ext_root, cfg_root, prefix, dev_prefixes):
    return form_diff.get_form_name_map(ext_root, cfg_root, prefix, dev_prefixes)


def _reference_scope(ext_root, cfg_root, prefix, dev_prefixes):
    return form_diff.get_form_reference_scope(ext_root, cfg_root, prefix, [],
                                              dev_prefixes)


def _rename_names(node, name_map, attr_targets):
    for item in node.iter():
        if not isinstance(item.tag, str):
            continue
        name = item.get("name")
        if not name:
            continue
        key = name.lower()
        if form_diff.local_name(item.tag) == "Attribute" and key in attr_targets:
            item.set("name", str(attr_targets[key]))
        elif key in name_map:
            item.set("name", str(name_map[key]))


def _convert_leaves(node, name_map, ref_map, scope, bad):
    for leaf in node.iter():
        if not isinstance(leaf.tag, str):
            continue
        if any(isinstance(child.tag, str) for child in leaf):
            continue
        tag = form_diff.local_name(leaf.tag)
        if tag == "content" and form_diff.namespace(leaf.tag) == form_diff.V8_NS:
            continue
        if tag in ("Action", "Event"):
            continue
        text = (leaf.text or "").strip()
        match = re.match(r"^0:([0-9a-fA-F-]{36})$", text)
        if match:
            uuid = match.group(1).lower()
            if uuid in (ref_map or {}):
                leaf.text = ref_map[uuid]
            else:
                bad.append("reference %s 0:%s is not in the configuration" % (tag, uuid))
            continue
        if tag == "CommandName" and text.startswith("Form.Command."):
            command = text[len("Form.Command."):]
            if command.lower() in name_map:
                leaf.text = "Form.Command." + str(name_map[command.lower()])
            continue
        kind = form_diff.get_form_reference_kind(leaf)
        if kind:
            form_diff.convert_scoped_form_leaf(leaf, kind, name_map, scope, bad)


def _copy(node, pools, name_map, attr_targets, ref_map, scope, bad,
          column_owner=""):
    copy = _imported(node)
    owner = ""
    for item in [copy] + list(copy.iterdescendants()):
        if not isinstance(item.tag, str) or item.get("id") is None:
            continue
        local = form_diff.local_name(item.tag)
        if local == "Column":
            current = item.getparent()
            while current is not None and form_diff.local_name(current.tag) != "Attribute":
                current = current.getparent()
            owner = (current.get("name") or current.get("name") or "") if current is not None else ""
        item.set("id", pools.next_id(item, column_owner or owner))
    _rename_names(copy, name_map, attr_targets)
    _convert_leaves(copy, name_map, ref_map, scope, bad)
    return copy


def _find_element(root, name, prefix, dev_prefixes):
    index = form_diff.get_form_element_index(root)
    hit = form_diff.find_name_in(list(index.keys()), name, prefix, dev_prefixes)
    return index[hit]["Node"] if hit else None


def _prop_nodes(target):
    return form_diff.get_prop_map(target)


def _insert_prop(target, key, node, ext_node):
    old = _prop_nodes(target).get(key)
    if old is not None:
        old.getparent().replace(old, node)
        return
    target.append(node)


def _apply_prop(root, plan, prefix, dev_prefixes, name_map, attr_targets,
                ref_map, scope, pools, bad):
    target = _find_element(root, plan["Rec"]["Name"], prefix, dev_prefixes)
    if target is None:
        raise FormApplyError("element %s is not in the configuration"
                             % plan["Rec"]["Name"])
    for prop in plan.get("Props") or ():
        old = _prop_nodes(target).get(prop["Key"])
        if prop.get("New") is None:
            if old is not None:
                old.getparent().remove(old)
            continue
        node = _copy(prop["New"], pools, name_map, attr_targets, ref_map, scope,
                     bad)
        if old is not None:
            old.getparent().replace(old, node)
        else:
            target.append(node)


def _apply_formprop(root, plan, prefix, dev_prefixes, name_map, attr_targets,
                    ref_map, scope, pools, bad):
    for prop in plan.get("Props") or ():
        old = _prop_nodes(root).get(prop["Key"])
        if prop.get("New") is None:
            if old is not None:
                old.getparent().remove(old)
            continue
        node = _copy(prop["New"], pools, name_map, attr_targets, ref_map, scope,
                     bad)
        if old is not None:
            root.replace(old, node)
        else:
            root.append(node)


def _apply_column(root, plan, prefix, dev_prefixes, name_map, attr_targets,
                  ref_map, scope, pools, bad):
    attribute_name = str(attr_targets.get(plan["Attr"].lower(), plan["Attr"]))
    attribute = None
    for candidate in _section(root, "Attributes"):
        if isinstance(candidate.tag, str) \
                and form_diff.local_name(candidate.tag) == "Attribute" \
                and (candidate.get("name") or "").lower() == attribute_name.lower():
            attribute = candidate
            break
    if attribute is None:
        raise FormApplyError("attribute %s is not in the configuration"
                             % plan["Attr"])
    columns = _child(attribute, "Columns")
    if columns is None:
        columns = etree.SubElement(attribute, "{%s}Columns" % form_diff.D_NS)
    columns.append(_copy(plan["Node"], pools, name_map, attr_targets, ref_map,
                         scope, bad, attribute.get("name") or ""))


def _apply_appearance(root, plan, prefix, dev_prefixes, name_map, attr_targets,
                      ref_map, scope, pools, bad):
    attributes = _section(root, "Attributes")
    appearance = _child(attributes, "ConditionalAppearance")
    if plan.get("Add"):
        if appearance is None:
            appearance = etree.SubElement(
                attributes, "{%s}ConditionalAppearance" % form_diff.D_NS)
        appearance.append(_copy(plan["Rule"], pools, name_map, attr_targets,
                                ref_map, scope, bad))
        return
    if appearance is None:
        return
    key = form_diff.get_form_property_key(plan["Rule"], prefix, scope, name_map,
                                          bad, ref_map)
    for item in list(appearance):
        if not isinstance(item.tag, str):
            continue
        if form_diff.get_form_property_key(item, prefix, ref_map=ref_map) == key:
            appearance.remove(item)
            return


def _apply_event(root, plan, prefix, dev_prefixes, name_map, attr_targets,
                 ref_map, scope, pools, bad):
    target = root
    if plan.get("Scope"):
        target = _find_element(root, plan["Scope"], prefix, dev_prefixes)
        if target is None:
            raise FormApplyError("element %s is not in the configuration"
                                 % plan["Scope"])
    events = _child(target, "Events")
    if events is None:
        events = etree.SubElement(target, "{%s}Events" % form_diff.D_NS)
    event = etree.SubElement(events, "{%s}Event" % form_diff.D_NS)
    event.set("name", str(plan.get("Name") or ""))
    event.text = str(plan.get("Handler") or "")


def _apply_command(root, plan, prefix, dev_prefixes, name_map, attr_targets,
                   ref_map, scope, pools, bad):
    commands = _section(root, "Commands")
    node = _copy(plan["Node"], pools, name_map, attr_targets, ref_map, scope,
                 bad)
    for action in node.iter():
        if isinstance(action.tag, str) and form_diff.local_name(action.tag) == "Action":
            action.attrib.pop("callType", None)
    commands.append(node)


def _apply_attribute(root, plan, prefix, dev_prefixes, name_map, attr_targets,
                     ref_map, scope, pools, bad):
    attributes = _section(root, "Attributes")
    node = _copy(plan["Node"], pools, name_map, attr_targets, ref_map, scope,
                 bad)
    own = plan.get("Name")
    if own and own.lower() in attr_targets:
        node.set("name", str(attr_targets[own.lower()]))
    appearance = _child(attributes, "ConditionalAppearance")
    if appearance is not None:
        appearance.addprevious(node)
    else:
        attributes.append(node)


def _apply_parameter(root, plan, prefix, dev_prefixes, name_map, attr_targets,
                     ref_map, scope, pools, bad):
    _section(root, "Parameters").append(
        _copy(plan["Node"], pools, name_map, attr_targets, ref_map, scope, bad))


def _insert_at(container, node, position):
    elements = [child for child in container if isinstance(child.tag, str)]
    if position is not None and 0 <= position < len(elements):
        elements[position].addprevious(node)
    else:
        container.append(node)


def _apply_element(root, plan, prefix, dev_prefixes, name_map, attr_targets,
                   ref_map, scope, pools, bad):
    record = plan["Rec"]
    parent = root
    if record.get("Parent"):
        parent = _find_element(root, record["Parent"], prefix, dev_prefixes)
        if parent is None:
            raise FormApplyError("parent %s is not in the configuration"
                                 % record["Parent"])
    children = _child(parent, "ChildItems")
    if children is None:
        children = etree.SubElement(parent, "{%s}ChildItems" % form_diff.D_NS)
    _insert_at(children, _copy(record["Node"], pools, name_map, attr_targets,
                               ref_map, scope, bad), record.get("Pos"))


def _apply_move(root, plan, prefix, dev_prefixes, name_map, attr_targets,
                ref_map, scope, pools, bad):
    record = plan["Rec"]
    target = _find_element(root, record["Name"], prefix, dev_prefixes)
    if target is None:
        raise FormApplyError("element %s is not in the configuration"
                             % record["Name"])
    parent = root
    if record.get("Parent"):
        parent = _find_element(root, record["Parent"], prefix, dev_prefixes)
        if parent is None:
            raise FormApplyError("parent %s is not in the configuration"
                                 % record["Parent"])
    target.getparent().remove(target)
    children = _child(parent, "ChildItems")
    if children is None:
        children = etree.SubElement(parent, "{%s}ChildItems" % form_diff.D_NS)
    _insert_at(children, target, record.get("Pos"))


def _config_root(path):
    current = os.path.dirname(os.path.abspath(path))
    for _ in range(30):
        if os.path.isfile(os.path.join(current, "Configuration.xml")):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return os.path.dirname(os.path.abspath(path))


_UNSET = object()


def _captured_form(path, data, what):
    if data is _UNSET:
        return FormDocument.read(path)
    if data is None:
        raise FormApplyError(
            "%s form bytes are required; refusing to read the path" % what)
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("form data must be bytes-like, not %s"
                        % type(data).__name__)
    return FormDocument.from_bytes(path, data)


def _captured_ref_map(cfg_form_path, ref_map_files, cfg_dir):
    if ref_map_files is _UNSET:
        return form_diff.get_config_ref_map(_config_root(cfg_form_path))
    if ref_map_files is None:
        raise FormApplyError(
            "captured reference map files must not be None; pass {} when empty")
    if not isinstance(ref_map_files, Mapping):
        raise TypeError("reference map files must be a mapping, not %s"
                        % type(ref_map_files).__name__)
    return form_diff.get_config_ref_map(cfg_dir, files=ref_map_files)


def apply_items(cfg_form_path, ext_form_path, items, prefix="",
                dev_prefixes=(), *, cfg_data=_UNSET, ext_data=_UNSET,
                ref_map_files=_UNSET, cfg_dir=None):
    """Apply form XML plans; returns (bytes, applied, skipped). Writes nothing."""
    cfg = _captured_form(cfg_form_path, cfg_data, "configuration")
    ext = _captured_form(ext_form_path, ext_data, "extension")
    root = cfg.root
    name_map = _name_map(ext.root, root, prefix, dev_prefixes)
    scope = _reference_scope(ext.root, root, prefix, dev_prefixes)
    attr_targets = scope.get("AttributeTargets") or {}
    ref_map = _captured_ref_map(cfg_form_path, ref_map_files, cfg_dir)
    pools = IdPools.from_root(root)
    applied, skipped, bad = [], [], []
    for item in items:
        plan = item.get("Plan") or {}
        kind = plan.get("Kind")
        if not kind:
            continue
        if kind == "prop":
            _apply_prop(root, plan, prefix, dev_prefixes, name_map,
                        attr_targets, ref_map, scope, pools, bad)
        elif kind == "formprop":
            _apply_formprop(root, plan, prefix, dev_prefixes, name_map,
                            attr_targets, ref_map, scope, pools, bad)
        elif kind == "column":
            _apply_column(root, plan, prefix, dev_prefixes, name_map,
                          attr_targets, ref_map, scope, pools, bad)
        elif kind == "appearance":
            _apply_appearance(root, plan, prefix, dev_prefixes, name_map,
                              attr_targets, ref_map, scope, pools, bad)
        elif kind == "event-bind":
            _apply_event(root, plan, prefix, dev_prefixes, name_map,
                         attr_targets, ref_map, scope, pools, bad)
        elif kind in ("command", "command-bind"):
            _apply_command(root, plan, prefix, dev_prefixes, name_map,
                           attr_targets, ref_map, scope, pools, bad)
        elif kind == "attribute":
            _apply_attribute(root, plan, prefix, dev_prefixes, name_map,
                             attr_targets, ref_map, scope, pools, bad)
        elif kind == "parameter":
            _apply_parameter(root, plan, prefix, dev_prefixes, name_map,
                             attr_targets, ref_map, scope, pools, bad)
        elif kind == "element":
            _apply_element(root, plan, prefix, dev_prefixes, name_map,
                           attr_targets, ref_map, scope, pools, bad)
        elif kind == "move":
            _apply_move(root, plan, prefix, dev_prefixes, name_map,
                        attr_targets, ref_map, scope, pools, bad)
        else:
            raise FormApplyError("unsupported form operation %s" % kind)
        applied.append(item)
    if bad:
        raise FormApplyError("; ".join(bad))
    return cfg.to_bytes(), applied, skipped
