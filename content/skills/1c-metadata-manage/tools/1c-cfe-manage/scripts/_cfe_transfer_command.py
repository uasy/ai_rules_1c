#!/usr/bin/env python3
"""CommonCommand planning helpers (generic own-object path).

The canonical plan reads `CommonCommands/<name>.xml` plus the mandatory
`Ext/CommandModule.bsl`, refuses any other object file, projects the
Properties (Name, identity markers, Group, Picture reference, command
parameter type), and compares only the Properties node key plus the module
code key. A new object receives a fresh random UUID at plan time.
"""

import os

from lxml import etree

import _cfe_transfer_flat as flat
import _cfe_transfer_md as md

COMMAND_MODULE = "Ext/CommandModule.bsl"
MARKERS = ("ObjectBelonging", "ExtendedConfigurationObject")
MD_NS = "http://v8.1c.ru/8.3/MDClasses"
XR_NS = "http://v8.1c.ru/8.3/xcf/readable"
# New-MdNt maps the single v8 prefix to this URI (not the legacy current-config one).
V8_NS = "http://v8.1c.ru/8.1/data/core"
COMMAND_MODULE_RE = __import__("re").compile(r"^Ext/CommandModule\.bsl$")


class CommandRefusal(Exception):
    pass


def _refuse(message):
    raise CommandRefusal(message)


def parse_command(data, label="CommonCommand descriptor"):
    root = flat._parse(data, label)
    element = next((child for child in root if isinstance(child.tag, str)),
                   None)
    if element is None or etree.QName(element.tag).localname != "CommonCommand":
        _refuse("unsupported CommonCommand descriptor")
    return root, element


def _local(node):
    return etree.QName(node.tag).localname


def _ns(node):
    return etree.QName(node.tag).namespace or ""


def props_element(element):
    """The single md:Properties child of the object element (MD namespace only)."""
    for child in element:
        if isinstance(child.tag, str) \
                and _local(child) == "Properties" and _ns(child) == MD_NS:
            return child
    return None


def props_key(descriptor_bytes):
    """Get-NodeCanon of the Properties element only (equality scope)."""
    _root, element = parse_command(descriptor_bytes)
    props = props_element(element)
    if props is None:
        return ""
    return md.node_canon(props)


def _properties_leaf_nodes(element):
    """The exact leaves Get-RootObjectXml resolves for CommonCommand."""
    props = props_element(element)
    if props is None:
        return
    for leaf in props:
        if not isinstance(leaf.tag, str) or _ns(leaf) != MD_NS:
            continue
        local = _local(leaf)
        if local == "Group":
            yield "ref", leaf
        elif local == "Picture":
            for child in leaf:
                if isinstance(child.tag, str) and _local(child) == "Ref" \
                        and _ns(child) == XR_NS:
                    yield "ref", child
        elif local == "CommandParameterType":
            for child in leaf:
                if not isinstance(child.tag, str):
                    continue
                if _ns(child) == V8_NS and _local(child) in ("Type", "TypeSet"):
                    yield "type", child


def project(descriptor_bytes, target, new_uuid, source_reference,
            type_reference):
    """Get-RootObjectXml for CommonCommand; returns descriptor bytes."""
    root, element = parse_command(descriptor_bytes)
    props = props_element(element)
    if props is None:
        _refuse("CommonCommand descriptor has no Properties")
    name_node = None
    for child in props:
        if isinstance(child.tag, str) and _local(child) == "Name" \
                and _ns(child) == MD_NS:
            name_node = child
            break
    if name_node is None:
        _refuse("CommonCommand descriptor has no Name")
    name_node.text = target
    # Identity markers are removed only among the direct Properties children
    # in the metadata namespace (canonical selects md:... relative to Properties).
    for child in list(props):
        if not isinstance(child.tag, str):
            continue
        if etree.QName(child.tag).localname not in MARKERS:
            continue
        if (etree.QName(child.tag).namespace or "") != flat._MD_NS:
            continue
        props.remove(child)
    if new_uuid is not None:
        element.set("uuid", new_uuid)
    for category, node in _properties_leaf_nodes(element):
        if len(node):
            _refuse("unsupported compound reference in %s"
                    % etree.QName(node.tag).localname)
        value = (node.text or "").strip()
        if not value:
            continue
        if category == "type":
            if type_reference is None:
                _refuse("command parameter type reference requires a resolver")
            resolved = type_reference(value)
        else:
            if source_reference is None:
                _refuse("common command reference requires a resolver")
            resolved = source_reference(value)
        if resolved.get("Status"):
            _refuse(resolved.get("Reason")
                    or "unsupported CommonCommand reference: %s" % value)
        node.text = resolved["Value"]
    return etree.tostring(root, xml_declaration=False, encoding="UTF-8")


def command_payload(ext_dir, name, journal=None):
    """Descriptor bytes and the mandatory module bytes of a CommonCommand."""
    directory = "CommonCommands"
    base = os.path.join(ext_dir, directory, name)
    descriptor_path = os.path.join(ext_dir, directory, name + ".xml")
    try:
        flat._safe_path(ext_dir, directory, name)
    except flat.FlatRefusal as exc:
        _refuse(str(exc))
    data = flat._read(descriptor_path, journal, ext_dir)
    if data is None:
        _refuse("missing CommonCommand descriptor: CommonCommands/%s.xml"
                % name)
    module_path = os.path.join(base, *COMMAND_MODULE.split("/"))
    module_bytes = flat._read(module_path, journal, ext_dir, required=False)
    if module_bytes is None:
        _refuse("missing module %s/%s/%s" % (directory, name, COMMAND_MODULE))
    try:
        files = flat._inventory("CommonCommand", base, ext_dir, journal,
                                allow=COMMAND_MODULE_RE)
    except flat.FlatRefusal as exc:
        message = str(exc)
        prefix = "unsupported CommonCommand file "
        if message.startswith(prefix):
            _refuse("unsupported object file %s" % message[len(prefix):])
        _refuse(message)
    if COMMAND_MODULE not in files:
        _refuse("missing module %s/%s/%s" % (directory, name, COMMAND_MODULE))
    return {"Descriptor": data, "Module": module_bytes}


def has_nonempty_body(lines):
    """Canonical uncertain heuristic: some procedure has a non-empty body."""
    import _cfe_transfer_bsl as bsl
    for proc in bsl.proc_names(lines):
        method = bsl.get_method_safe(lines, proc)
        if method is None:
            continue
        if bsl.root_object_code_key(method["BodyLines"]):
            return True
    return False
