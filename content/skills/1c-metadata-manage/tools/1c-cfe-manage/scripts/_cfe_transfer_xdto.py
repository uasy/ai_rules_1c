#!/usr/bin/env python3
"""XDTOPackage planning helpers (canonical flat path).

The package descriptor keeps its entry UUID re-keyed with the transfer UUID;
`Ext/Package.bin` is copied byte-for-byte (BOM, EOL, comments included) and is
read only to learn `targetNamespace` and the declared imports. The root must be
`package` in the XDTO namespace with a non-empty raw `targetNamespace`; the
canonical validator's message is reused for anything else.

Canonical context (`Get-XdtoPackageContext`): the current target is skipped
*before* its bin is read, every other registered package whose bin parses is
part of the validation context (and of a watch map used by the writer), and a
case-sensitive `targetNamespace` collision with the planned target is a
CONFLICT. Import waiting is resolved for a whole batch: a selected own provider
satisfies the import, an unselected provider that the configuration does not
know is a permanent WAITING, and a cycle among selected providers is the
canonical no-progress WAITING (both packages would stay unwritten).
"""

import os
import re
import stat

from lxml import etree

import _cfe_transfer_flat as flat

XDTO_NS = "http://v8.1c.ru/8.1/xdto"
MD_NS = flat._MD_NS
XR_NS = "http://v8.1c.ru/8.3/xcf/readable"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
# The single URI New-MdNt maps to the v8 prefix (Convert-CatalogXml isType).
V8_NS = "http://v8.1c.ru/8.1/data/core"
PACKAGE_RE = re.compile(r"^Ext/Package\.bin$")
PACKAGE_BIN = "Ext/Package.bin"
DIRECTORY = "XDTOPackages"

_STYLE_VALUE = re.compile(r"^(style|palette):(\w+)$", re.IGNORECASE)
_STYLE_LEAF = re.compile(r"(Color|Font|Border)$", re.IGNORECASE)
_REF_NAMES = re.compile(
    r"^(?:Default|Auxiliary).*Form$|^(?:ChoiceForm|Owners|Group|Ref|DataPath|"
    r"MainDataCompositionSchema|VariantsStorage|SettingsStorage)$",
    re.IGNORECASE)
_DESIGN_TYPES = ("designtimeref", "mdobjectref")


class XdtoRefusal(Exception):
    pass


def refuse(message):
    raise XdtoRefusal(message)


def _local(node):
    return etree.QName(node.tag).localname


def _namespace(node):
    return etree.QName(node.tag).namespace or ""


def _same_uri(left, right):
    """PowerShell -eq on namespace URIs is case-insensitive."""
    return (left is not None and right is not None
            and left.lower() == right.lower())


def _inner_text(node):
    """XmlElement.InnerText: descendant text nodes and tails, comments excluded."""
    return node.xpath("string(.)")


def parse_package(data, label="XDTO Package.bin"):
    """Canonical package guard: exact root/namespace and a raw targetNamespace."""
    package = flat._parse(data, label)
    if etree.QName(package.tag).localname != "package" \
            or (etree.QName(package.tag).namespace or "") != XDTO_NS:
        refuse("unsupported XDTO package format")
    uri = package.get("targetNamespace")
    if not uri:
        refuse("unsupported XDTO package format")
    imports = [child.get("namespace") or "" for child in package
               if isinstance(child.tag, str)
               and etree.QName(child.tag).localname == "import"
               and (etree.QName(child.tag).namespace or "") == XDTO_NS]
    return {"Namespace": uri, "Imports": imports}


def read_namespace(data):
    """Configuration-scan view: any parseable root, only targetNamespace is read.

    Canonical `Get-XdtoPackageContext` reads other packages' bins with
    `Read-FormDoc`, skips a null document and never validates their root.
    """
    try:
        root = flat._parse(data, "configuration XDTO package")
    except flat.FlatRefusal:
        return None
    return root.get("targetNamespace") or ""


def _strict_source(ext_dir, name, journal=None):
    """Strict source inventory: descriptor plus the mandatory Package.bin."""
    try:
        flat._safe_path(ext_dir, DIRECTORY, name)
    except flat.FlatRefusal as exc:
        refuse(str(exc))
    descriptor_path = os.path.join(ext_dir, DIRECTORY, name + ".xml")
    descriptor = flat._read(descriptor_path, journal, ext_dir)
    if descriptor is None:
        refuse("missing XDTOPackage descriptor: %s/%s.xml" % (DIRECTORY, name))
    base = os.path.join(ext_dir, DIRECTORY, name)
    files = flat._inventory("XDTOPackage", base, ext_dir, journal,
                            allow=PACKAGE_RE)
    data = files.get(PACKAGE_BIN)
    if data is None:
        refuse("missing XDTO package %s" % PACKAGE_BIN)
    return descriptor, data


def source_packages(ext_dir, name, journal=None):
    try:
        return _strict_source(ext_dir, name, journal)
    except flat.FlatRefusal as exc:
        refuse(str(exc))


def _safe_file_bytes(root, parts, journal, label):
    """Read one file under root: missing is None, unsafe refuses.

    With a SourceJournal the read goes through the journal first: a missing
    path is then recorded as ``None`` and an appearing file aborts the forced
    snapshot. The journal's own open refuses symlinks and non-regular files, so
    the manual lstat guard is only needed on the journal-less own route.
    """
    try:
        path = flat._safe_path(root, *parts)
    except flat.FlatRefusal as exc:
        refuse(str(exc))
    if journal is not None:
        try:
            return flat._read(path, journal, root, required=False)
        except flat.FlatRefusal as exc:
            refuse(str(exc))
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        refuse("%s cannot be inspected: %s" % (label, exc))
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        refuse("%s is not a regular file: %s" % (label, path))
    with open(path, "rb") as handle:
        return handle.read()


def provider_namespace(ext_dir, name, journal=None):
    """Namespace of an own package: canonical reads only the bin, nothing else.

    Unselected providers are never inventory-checked: an extra source file must
    not turn a WAITING dependency into a gate refusal.
    """
    data = _safe_file_bytes(ext_dir, (DIRECTORY, name, "Ext", "Package.bin"),
                            journal, "XDTO package of %s" % name)
    if data is None:
        return None
    return read_namespace(data)


def _read_config_bin(cfg_dir, name, journal):
    return _safe_file_bytes(
        cfg_dir, (DIRECTORY, name, "Ext", "Package.bin"), journal,
        "configuration XDTO package of %s" % name)


def config_namespaces(cfg_props, cfg_dir, journal=None, exclude_target=None,
                      watch=None):
    """Registered packages whose bin parses: (namespace, name).

    The excluded target is skipped **before** its bin is read, exactly like the
    canonical ``$name -ieq $target`` guard.
    """
    found = []
    for obj in cfg_props.get("Objects") or ():
        if obj.get("Type") != "XDTOPackage":
            continue
        name = obj["Name"]
        if exclude_target is not None \
                and name.lower() == exclude_target.lower():
            continue
        data = _read_config_bin(cfg_dir, name, journal)
        if watch is not None:
            watch["%s/%s/%s" % (DIRECTORY, name, PACKAGE_BIN)] = data
        if data is None:
            continue
        namespace = read_namespace(data)
        if namespace is None:
            continue
        found.append((namespace, name))
    return found


def context(cfg_props, target, uri, cfg_dir, journal=None):
    """ValidationFiles, the tamper watch map and the namespace collision."""
    watch = {}
    validation = []
    for namespace, name in config_namespaces(cfg_props, cfg_dir, journal,
                                             exclude_target=target,
                                             watch=watch):
        if namespace == uri:
            refuse("XDTO namespace is already registered by %s" % name)
        validation.append({
            "Rel": "%s/%s/%s" % (DIRECTORY, name, PACKAGE_BIN),
            "Bytes": watch["%s/%s/%s" % (DIRECTORY, name, PACKAGE_BIN)]})
    return validation, watch


def _design_ref(node):
    declared = node.get("{%s}type" % XSI_NS)
    if not declared:
        return False
    parts = declared.split(":", 1)
    if len(parts) != 2 or parts[1].lower() not in _DESIGN_TYPES:
        return False
    namespace = node.nsmap.get(parts[0])
    return namespace is not None and namespace == XR_NS


def _self_reference(name, kind="XDTOPackage", *, kind_pattern=None):
    """Canonical kind self suffix; the matched kind group is preserved.

    ``kind_pattern`` extends the suffix to the canonical alternatives
    (Bot -> Bot(?:Manager)?); its default keeps the literal kind, so the
    accepted XDTOPackage and PaletteColor behaviour is unchanged.
    """
    return re.compile(r"^(?P<prefix>\w+:)?(?P<kind>%s)\.%s(?=\.|$)"
                      % (kind_pattern or re.escape(kind), re.escape(name)),
                      re.IGNORECASE)


def _assign_text(node, value, leaf_only):
    """Canonical ``InnerText =`` assignment: a leaf loses its comment nodes."""
    if leaf_only and len(node):
        for child in list(node):
            node.remove(child)
    node.text = value


def _apply_reference(projected_root, name, target, source_reference,
                     type_reference, *, kind="XDTOPackage",
                     style_reference=None, leaf_only=False,
                     kind_pattern=None, skip_nodes=None,
                     extra_ref_leaves=(), extra_ref_predicate=None):
    """Convert-CatalogXml leaf dispatch for XDTOPackage and PaletteColor.

    The defaults reproduce the accepted XDTOPackage behaviour exactly: every
    element is visited, a style leaf without a callback is refused, a compound
    value is refused, and ``kind`` only names the object in the messages.
    ``leaf_only=True`` selects the canonical ``//*[not(*)]`` walk: elements with
    element children are never visited (their leaves are), a style leaf is
    resolved through ``style_reference`` (``None`` = foreign, left untouched),
    and every assignment clears comment children like .NET ``InnerText``.
    """
    self_reference = _self_reference(name, kind, kind_pattern=kind_pattern)
    for node in projected_root.iter():
        if not isinstance(node.tag, str):
            continue
        if skip_nodes is not None and node in skip_nodes:
            # A node already resolved by the caller's single-pass strict hook
            # (canonical Convert-CatalogXml resolves each leaf once).
            continue
        if leaf_only and any(isinstance(child.tag, str) for child in node):
            continue
        local = _local(node)
        namespace = _namespace(node)
        value = _inner_text(node).strip()
        is_type = _same_uri(namespace, V8_NS) \
            and local.lower() in ("type", "typeset")
        style = bool(_STYLE_VALUE.match(value)) and (
            _STYLE_LEAF.search(local) or local.lower() == "value")
        design = _design_ref(node)
        field = local.lower() == "field" and _same_uri(namespace, XR_NS)
        generic = bool(_REF_NAMES.match(local)) \
            or local in extra_ref_leaves \
            or (extra_ref_predicate is not None
                and extra_ref_predicate(node))
        if not (is_type or style or design or field or generic):
            continue
        if style:
            if style_reference is None:
                refuse("unsupported style reference in %s: %s" % (kind, value))
            match = _STYLE_VALUE.match(value)
            alias = match.group(1)
            resolved = style_reference(
                flat.STYLE_ALIAS_KINDS[alias.casefold()], match.group(2))
            if resolved is None:
                continue                # foreign object: canonical keeps it
            if resolved.get("Status"):
                refuse(resolved.get("Reason")
                       or "unsupported style reference in %s: %s"
                       % (kind, value))
            _assign_text(node, "%s:%s" % (alias, resolved["Target"]),
                         leaf_only)
            continue
        if not leaf_only and len(node):
            refuse("unsupported compound reference in %s" % kind)
        if not value:
            continue
        if self_reference.match(value):
            _assign_text(
                node,
                self_reference.sub(
                    lambda match: (match.group("prefix") or "")
                    + (kind if kind_pattern is None
                       else match.group("kind")) + "." + target,
                    value, count=1),
                leaf_only)
            continue
        if local.lower() == "datapath" and not is_type:
            continue
        resolver_label = ("XDTO package" if kind == "XDTOPackage" else kind)
        if is_type:
            if type_reference is None:
                refuse("%s type reference requires a resolver"
                       % resolver_label)
            resolved = type_reference(value)
        else:
            if source_reference is None:
                refuse("%s reference requires a resolver" % resolver_label)
            resolved = source_reference(value)
        if resolved.get("Status"):
            refuse(resolved.get("Reason")
                   or "unsupported %s reference: %s" % (kind, value))
        _assign_text(node, resolved["Value"], leaf_only)


def package_payload(ext_dir, name, target, registry_uuid, cfg_dir, cfg_props,
                    journal=None, source_reference=None,
                    type_reference=None):
    """Get-RootMetadataProjection for one target: descriptor bytes + bin bytes."""
    descriptor, data = source_packages(ext_dir, name, journal)
    info = parse_package(data)
    root = flat._parse(descriptor, "XDTOPackage descriptor")
    element = next((child for child in root if isinstance(child.tag, str)),
                   None)
    if element is None or _local(element) != "XDTOPackage" \
            or not element.get("uuid"):
        refuse("unsupported XDTOPackage descriptor")
    for child in element:
        if not isinstance(child.tag, str):
            continue
        if _local(child) != "ChildObjects" or _namespace(child) != MD_NS:
            continue
        for item in child:
            if isinstance(item.tag, str):
                refuse("unsupported XDTOPackage child %s"
                       % _local(item))
    projected = flat._project_root(root, "XDTOPackage", name, target,
                                   registry_uuid, identity_md_only=True)
    projected_root = flat._parse(projected, "XDTOPackage projection")
    _apply_reference(projected_root, name, target, source_reference,
                     type_reference)
    validation, watch = context(cfg_props, target, info["Namespace"],
                                cfg_dir, journal)
    return {
        "Descriptor": etree.tostring(projected_root, xml_declaration=False,
                                     encoding="UTF-8"),
        "Files": {PACKAGE_BIN: data},
        "Namespace": info["Namespace"],
        "Imports": info["Imports"],
        "ValidationFiles": validation,
        "ValidationWatch": watch,
    }


def _cycle(edges):
    """First edge that closes a cycle, iterative so a long chain cannot recurse."""
    state = {}
    for start in sorted(edges):
        if state.get(start):
            continue
        state[start] = 1
        stack = [(start, iter(sorted(edges.get(start, ()))))]
        while stack:
            node, iterator = stack[-1]
            try:
                dependency = next(iterator)
            except StopIteration:
                state[node] = 2
                stack.pop()
                continue
            if state.get(dependency) == 1:
                return (node, dependency)
            if state.get(dependency) is None:
                state[dependency] = 1
                stack.append((dependency,
                              iter(sorted(edges.get(dependency, ())))))
    return None


def batch_check(ext_dir, cfg_props, cfg_dir, own_names, selected, journal=None):
    """Same-batch namespace conflict and the canonical import wait graph.

    ``selected`` is a list of ``(source name, planned target)``; ``own_names``
    are all own packages, selected or not, because canonical waits for an
    unselected provider as well. Namespace URIs compare case-sensitively, while
    the configuration "known" lookup is the PowerShell hashtable (insensitive).
    """
    selected_names = {name for name, _target in selected}
    namespaces = {}
    for name in own_names:
        namespace = provider_namespace(ext_dir, name, journal)
        if namespace is None:
            if name in selected_names:
                source_packages(ext_dir, name, journal)
            continue
        namespaces[name] = namespace
    by_namespace = {}
    for name, target in selected:
        namespace = namespaces.get(name)
        if namespace is None:
            continue
        by_namespace.setdefault(namespace, []).append((name, target))
    for members in by_namespace.values():
        for index, (left_name, left_target) in enumerate(members):
            for right_name, right_target in members[index + 1:]:
                if left_target.lower() != right_target.lower():
                    refuse("XDTO namespace is already registered by %s; "
                           "nothing was written" % right_target)
    known_lower = {namespace.lower()
                   for namespace, _name in config_namespaces(cfg_props,
                                                             cfg_dir, journal)}
    providers = {}
    for name, namespace in namespaces.items():
        providers.setdefault(namespace, []).append(name)
    edges = {}
    for name, _target in selected:
        namespace = namespaces.get(name)
        if namespace is None:
            continue
        _descriptor, data = source_packages(ext_dir, name, journal)
        imports = parse_package(data)["Imports"]
        for imported in imports:
            if imported.lower() in known_lower:
                continue
            candidates = [item for item in providers.get(imported, [])
                          if item != name]
            if not candidates:
                # External: the final validator decides (platform namespaces
                # are allowed, anything else is rejected before any write).
                continue
            planned = [item for item in candidates
                       if item in selected_names]
            if not planned:
                refuse("waiting for XDTOPackage.%s imported by "
                       "XDTOPackage.%s; nothing was written"
                       % (sorted(candidates)[0], name))
            for provider in planned:
                edges.setdefault(name, set()).add(provider)
    cycle = _cycle(edges)
    if cycle:
        refuse("waiting for XDTOPackage.%s imported by XDTOPackage.%s "
               "(cycle); nothing was written" % (cycle[1], cycle[0]))
