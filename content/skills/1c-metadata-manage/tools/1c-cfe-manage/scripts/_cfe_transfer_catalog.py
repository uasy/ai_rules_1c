#!/usr/bin/env python3
# cfe-transfer (S5b slice 1) — own Catalog: descriptor, module files, binary/XML
# templates and the Configuration.xml registration. Form, Command and SKD children
# are refused before the first write: their conversion is not ported yet, and an
# unconverted copy would be a false success. Licence: NOTICE.md of the skill.

import os
import uuid

from lxml import etree

import _cfe_transfer_flat as flat
import _cfe_transfer_md as md
import _cfe_transfer_bsl_context as bsl_context
from _cfe_transfer_bsl import remove_prefix
from _cfe_transfer_root import root_projection

DIRECTORY = "Catalogs"
REFUSED_CHILDREN = ()
# Get-CatalogFileSet: a Catalog child template must be a SpreadsheetDocument; other
# template types are supported for other object kinds only.
TEMPLATE_PAYLOAD = {"SpreadsheetDocument": "Template.xml"}


class CatalogRefusal(Exception):
    pass


def refuse(reason):
    raise CatalogRefusal(reason)


def paths(name):
    return {"Dir": DIRECTORY, "Descriptor": "%s/%s.xml" % (DIRECTORY, name),
            "ObjectDir": "%s/%s" % (DIRECTORY, name)}


def declared_children(descriptor_path):
    try:
        root = etree.parse(descriptor_path).getroot()
    except Exception:  # noqa: BLE001
        return None
    element = next((c for c in root if isinstance(c.tag, str)), None)
    if element is None:
        return None
    return md.child_objects(element)


def template_kind(descriptor_path, journal=None, root=None):
    if journal is not None:
        data = _read(descriptor_path, journal, root)
        if data is None:
            refuse("template descriptor cannot be parsed: %s" % descriptor_path)
        try:
            root_node = etree.fromstring(data)
        except Exception:  # noqa: BLE001
            refuse("template descriptor cannot be parsed: %s" % descriptor_path)
    else:
        try:
            root_node = etree.parse(descriptor_path).getroot()
        except Exception:  # noqa: BLE001
            refuse("template descriptor cannot be parsed: %s" % descriptor_path)
    root = root_node
    element = next((c for c in root if isinstance(c.tag, str)), None)
    props = md.md_props(element) if element is not None else None
    node = md.md_prop(props, "TemplateType") if props is not None else None
    return "".join(node.itertext()).strip() if node is not None else ""


def source_issues(ext_dir, name):
    """A symlink, hardlink or foreign path in the source tree is refused, never skipped."""
    base = os.path.join(ext_dir, DIRECTORY, name)
    issues = []
    if os.path.islink(base):
        return ["the catalog source directory is a symbolic link: %s" % base]
    if not os.path.isdir(base):
        return issues
    for root, dirs, files in os.walk(base, followlinks=False):
        for directory in list(dirs):
            full = os.path.join(root, directory)
            if os.path.islink(full):
                issues.append("source directory is a symbolic link: %s" % full)
                dirs.remove(directory)
        for filename in files:
            full = os.path.join(root, filename)
            if os.path.islink(full):
                issues.append("source file is a symbolic link: %s" % full)
            elif os.stat(full).st_nlink > 1:
                issues.append("source file is a hardlink: %s" % full)
    return issues


def catalog_files(ext_dir, name, journal=None):
    """Every file of the catalog that the slice can convert, with its target name.

    Returns {relative-to-object-dir: bytes}. Anything not classified is refused,
    so a file never disappears silently from the transfer.
    """
    base = os.path.join(ext_dir, DIRECTORY, name)
    result = {}
    if not os.path.isdir(base):
        return result
    handled = set()
    templates_dir = os.path.join(base, "Templates")
    if os.path.islink(templates_dir):
        refuse("the Templates directory is a symbolic link: %s" % templates_dir)
    if os.path.isdir(templates_dir):
        for filename in sorted(os.listdir(templates_dir)):
            if not filename.endswith(".xml"):
                continue
            kind = template_kind(os.path.join(templates_dir, filename), journal,
                                 ext_dir)
            payload = TEMPLATE_PAYLOAD.get(kind)
            if payload is None:
                refuse("template %s has type '%s'; S5b slice 1 supports %s only"
                       % (filename, kind, ", ".join(sorted(TEMPLATE_PAYLOAD))))
            handled.add("Templates/%s/Ext/%s" % (filename[:-4], payload))
    for root, dirs, files in os.walk(base):
        dirs.sort()
        for filename in sorted(files):
            full = os.path.join(root, filename)
            rel = os.path.relpath(full, base).replace(os.sep, "/")
            parts = rel.split("/")
            if parts[:1] == ["Ext"] and len(parts) == 2 and parts[1] in (
                    "ObjectModule.bsl", "ManagerModule.bsl"):
                result[rel] = _read(full, journal, ext_dir)
                continue
            if parts[:1] == ["Ext"] and len(parts) == 2 and parts[1] == "Predefined.xml":
                refuse("predefined data conversion is not ported; %s is not copied "
                       "as is" % rel)
            if rel in handled:
                continue
            if parts[:1] == ["Templates"] and len(parts) == 2 and parts[1].endswith(".xml"):
                kind = template_kind(full, journal, ext_dir)
                payload = TEMPLATE_PAYLOAD.get(kind)
                if payload is None:
                    refuse("template %s has type '%s'; S5b slice 1 supports %s only"
                           % (parts[1], kind, ", ".join(sorted(TEMPLATE_PAYLOAD))))
                result[rel] = _read(full, journal, ext_dir)
                payload_rel = "Templates/%s/Ext/%s" % (parts[1][:-4], payload)
                payload_path = os.path.join(base, *payload_rel.split("/"))
                if journal is not None:
                    payload_data = _read(payload_path, journal, ext_dir)
                    if payload_data is None:
                        refuse("template payload is missing: %s" % payload_rel)
                else:
                    if not os.path.isfile(payload_path):
                        refuse("template payload is missing: %s" % payload_rel)
                    payload_data = _read(payload_path)
                result[payload_rel] = payload_data
                continue
            if parts[:1] == ["Forms"]:
                # Declared form children are projected by _cfe_transfer_children
                # (own-parent path); the walk here only classifies other files.
                continue
            if parts[:1] == ["Commands"] and len(parts) == 2 and parts[1].endswith(".xml"):
                # The descriptor is embedded into the catalog's ChildObjects instead.
                continue
            if (parts[:1] == ["Commands"] and len(parts) == 4
                    and parts[2:] == ["Ext", "CommandModule.bsl"]):
                result[rel] = _read(full, journal, ext_dir)
                continue
            if parts[:1] == ["Commands"]:
                refuse("unsupported command file %s" % rel)
            refuse("unclassified file in the catalog: %s" % rel)
    return result


def rename_children(descriptor_bytes, prefix):
    """Template child names lose the extension prefix; Form children keep their name.

    The own-parent child path (_cfe_transfer_children) preserves child names, so a
    Form node is neither refused nor renamed here; Template/Command keep the
    pre-existing prefix-stripping behaviour.
    """
    root = etree.fromstring(descriptor_bytes)
    element = next((c for c in root if isinstance(c.tag, str)), None)
    if element is None:
        refuse("catalog descriptor has no element")
    children = next((c for c in element if isinstance(c.tag, str)
                     and etree.QName(c.tag).localname == "ChildObjects"), None)
    if children is not None:
        _rename_nodes(children, prefix)
    # Attributes, tabular sections, their columns, forms, templates and commands
    # keep their names in their own Properties, not in ChildObjects.
    for props in element.iter():
        if not isinstance(props.tag, str) \
                or etree.QName(props.tag).localname != "Properties":
            continue
        parent = props.getparent()
        if parent is element:
            continue
        name = next((c for c in props if isinstance(c.tag, str)
                     and etree.QName(c.tag).localname == "Name"), None)
        if name is not None and (name.text or "").strip():
            name.text = remove_prefix(name.text.strip(), prefix)
    return etree.tostring(root, xml_declaration=False, encoding="UTF-8")


def _rename_nodes(container, prefix):
    for child in container:
        if not isinstance(child.tag, str):
            continue
        kind = etree.QName(child.tag).localname
        if kind in REFUSED_CHILDREN:
            refuse("catalog child of kind %s is not supported by S5b slice 1" % kind)
        if kind == "Form":
            continue
        props = next((c for c in child if isinstance(c.tag, str)
                      and etree.QName(c.tag).localname == "Properties"), None)
        if props is not None:
            name = next((c for c in props if isinstance(c.tag, str)
                         and etree.QName(c.tag).localname == "Name"), None)
            if name is not None and (name.text or "").strip():
                name.text = remove_prefix(name.text.strip(), prefix)
        elif (child.text or "").strip():
            child.text = remove_prefix(child.text.strip(), prefix)
        nested = next((c for c in child if isinstance(c.tag, str)
                       and etree.QName(c.tag).localname == "ChildObjects"), None)
        if nested is not None:
            _rename_nodes(nested, prefix)


def _inline_commands(children, ext_dir, catalog_name, prefix, registry_uuid,
                    root):
    """Get-CatalogChildPlan: a command becomes a full ChildObjects node, not a name.

    The sidecar Commands/<Name>.xml is projected (target name, transferred uuids,
    ObjectBelonging removed) and embedded into the catalog descriptor, which is what
    both validators expect (find_all(childObj, 'md:Command') reads the node itself).
    """
    for child in list(children):
        if not isinstance(child.tag, str) or etree.QName(child.tag).localname != "Command":
            continue
        if len(child) or (child.text or "").strip() == "":
            continue
        original = (child.text or "").strip()
        sidecar = os.path.join(ext_dir, DIRECTORY, catalog_name, "Commands",
                               original + ".xml")
        if not os.path.isfile(sidecar):
            continue
        try:
            source = etree.fromstring(_read(sidecar))
        except Exception:  # noqa: BLE001
            refuse("command descriptor cannot be parsed: %s" % sidecar)
        command = next((c for c in source if isinstance(c.tag, str)), None)
        if command is None:
            refuse("command descriptor has no element: %s" % sidecar)
        props = md.md_props(command)
        name = md.md_prop(props, "Name") if props is not None else None
        if name is None:
            refuse("command descriptor has no Name: %s" % sidecar)
        name.text = remove_prefix(original, prefix)
        for node in list(command.iter()):
            if not isinstance(node.tag, str):
                continue
            local = etree.QName(node.tag).localname
            if local in ("ObjectBelonging", "ExtendedConfigurationObject"):
                parent = node.getparent()
                if parent is not None:
                    parent.remove(node)
            elif node.get("uuid") and registry_uuid:
                node.set("uuid", md.metadata_transfer_uuid(local, node.get("uuid"),
                                                           registry_uuid))
        children.replace(child, etree.fromstring(etree.tostring(command)))
    return children


def _safe_child_segment(value):
    """Metadata identifiers: Unicode letters/digits/underscore, no path syntax."""
    text = (value or "").strip()
    if not text or text != (value or ""):
        refuse("unsafe child name: %r" % value)
    if text in (".", ".."):
        refuse("unsafe child name: %r" % value)
    for ch in text:
        if ch == "_" or ch.isalpha() or ch.isdigit():
            continue
        refuse("unsafe child name: %r" % value)
    return text


def _confined_path(root, *parts):
    root_real = os.path.realpath(root)
    candidate = os.path.realpath(os.path.join(root, *parts))
    try:
        inside = os.path.commonpath([root_real, candidate]) == root_real
    except ValueError:
        inside = False
    if not inside:
        refuse("source path leaves the extension tree: %s" % candidate)
    current = root_real
    for part in parts:
        current = os.path.join(current, part)
        if os.path.islink(current):
            refuse("source path goes through a symbolic link: %s" % current)
    return candidate


def embed_commands(descriptor_bytes, ext_dir, catalog_name, journal=None):
    """A text Command child is replaced by its full sidecar descriptor (canonical shape)."""
    root = etree.fromstring(descriptor_bytes)
    element = next((c for c in root if isinstance(c.tag, str)), None)
    children = next((c for c in element if isinstance(c.tag, str)
                     and etree.QName(c.tag).localname == "ChildObjects"), None) \
        if element is not None else None
    if children is None:
        return descriptor_bytes
    for child in list(children):
        if not isinstance(child.tag, str) or etree.QName(child.tag).localname != "Command":
            continue
        if len(child) or not (child.text or "").strip():
            continue
        original = _safe_child_segment(child.text)
        sidecar = _confined_path(ext_dir, DIRECTORY, catalog_name, "Commands",
                                 original + ".xml")
        if journal is not None:
            sidecar_bytes = _read(sidecar, journal, ext_dir)
            if sidecar_bytes is None:
                continue
        else:
            if not os.path.isfile(sidecar):
                continue
            sidecar_bytes = _read(sidecar)
        source = etree.fromstring(sidecar_bytes)
        command = next((c for c in source if isinstance(c.tag, str)), None)
        if command is None:
            refuse("command descriptor has no element: %s" % sidecar)
        if etree.QName(command.tag).localname != "Command":
            refuse("declared command %s is a %s descriptor"
                   % (original, etree.QName(command.tag).localname))
        props = md.md_props(command)
        name = md.md_prop(props, "Name") if props is not None else None
        declared = "".join(name.itertext()).strip() if name is not None else ""
        if etree.QName(command.tag).localname == "Command" and not declared:
            refuse("command descriptor has no Name: %s" % sidecar)
        if declared.lower() != original.lower():
            refuse("command descriptor %s declares another name: %s"
                   % (original, declared))
        uuid_node = command.get("uuid") or ""
        try:
            import uuid as _uuid
            parsed = _uuid.UUID(uuid_node)
        except (ValueError, AttributeError, TypeError):
            refuse("command descriptor %s has no valid uuid" % sidecar)
        if parsed.variant != _uuid.RFC_4122:
            refuse("command descriptor %s has no valid uuid" % sidecar)
        children.replace(child, etree.fromstring(etree.tostring(command)))
    return etree.tostring(root, xml_declaration=False, encoding="UTF-8")


def project(descriptor_bytes, name, target, prefix, pools, cfg_dir,
            root_uuid=None, registry_uuid="", ext_dir=None, journal=None,
            root_own=None, root_provisional=None, root_bindings=None,
            style_reference=None):
    """Descriptor renamed to the target with canonically transferred identities."""
    root = etree.fromstring(descriptor_bytes)
    element = next((c for c in root if isinstance(c.tag, str)), None)
    if element is None:
        refuse("catalog descriptor has no element")
    props = md.md_props(element)
    name_node = md.md_prop(props, "Name") if props is not None else None
    if name_node is None:
        refuse("catalog descriptor has no Name")
    name_node.text = target
    try:
        projected = md.md_node_references(
            element, prefix, pools, cfg_dir, True, as_type=True,
            journal=journal, root=cfg_dir, root_own=root_own,
            root_provisional=root_provisional,
            root_bindings=root_bindings)
    except (bsl_context.ContextError, OSError) as exc:
        refuse("metadata reference cannot be read: %s" % exc)
    if projected["Status"]:
        refuse(projected["Reason"])
    if style_reference is not None:
        try:
            flat._project_style_refs(root, "Catalog", name, style_reference,
                                     strict_compound=False)
        except flat.FlatRefusal as exc:
            refuse(str(exc))
    try:
        owner_uuid = registry_uuid or md.config_uuid(
            cfg_dir, journal=journal, root=cfg_dir)
    except (bsl_context.ContextError, OSError) as exc:
        refuse("configuration cannot be read: %s" % exc)
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        local = etree.QName(node.tag).localname
        if local in ("ObjectBelonging", "ExtendedConfigurationObject"):
            parent = node.getparent()
            if parent is not None:
                parent.remove(node)
    # A new object gets a fresh root UUID; the caller passes the existing one for a
    # configuration object that is already there (idempotent re-run).
    if element.get("uuid") is not None:
        element.set("uuid", root_uuid or str(uuid.uuid4()))
    for node in root.iter():
        if not isinstance(node.tag, str) or node is element:
            continue
        if node.get("uuid"):
            node.set("uuid", md.metadata_transfer_uuid(
                etree.QName(node.tag).localname, node.get("uuid"), owner_uuid))
    old_name = name_of(descriptor_bytes)
    for node in root.iter():
        if not isinstance(node.tag, str) or etree.QName(node.tag).localname != "GeneratedType":
            continue
        gt_name = node.get("name") or ""
        if old_name and gt_name.endswith("." + old_name):
            node.set("name", gt_name[:-len(old_name)] + target)
        for child in node:
            if not isinstance(child.tag, str):
                continue
            local = etree.QName(child.tag).localname
            if local in ("TypeId", "ValueId") and (child.text or "").strip():
                child.text = md.metadata_transfer_uuid(local, child.text.strip(),
                                                       owner_uuid)
    children = next((c for c in element if isinstance(c.tag, str)
                     and etree.QName(c.tag).localname == "ChildObjects"), None)
    if children is not None:
        _rename_nodes(children, prefix)
    for props_node in element.iter():
        if not isinstance(props_node.tag, str) \
                or etree.QName(props_node.tag).localname != "Properties":
            continue
        parent = props_node.getparent()
        if parent is element:
            continue
        name_node = next((c for c in props_node if isinstance(c.tag, str)
                          and etree.QName(c.tag).localname == "Name"), None)
        if name_node is not None and (name_node.text or "").strip():
            name_node.text = remove_prefix(name_node.text.strip(), prefix)
    return etree.tostring(root, xml_declaration=False, encoding="UTF-8")


def declared_templates(descriptor_bytes):
    root = etree.fromstring(descriptor_bytes)
    element = next((c for c in root if isinstance(c.tag, str)), None)
    if element is None:
        return []
    children = next((c for c in element if isinstance(c.tag, str)
                     and etree.QName(c.tag).localname == "ChildObjects"), None)
    if children is None:
        return []
    return [etree.QName(child.tag).localname + ":" + (child.text or "").strip()
            for child in children if isinstance(child.tag, str)
            and etree.QName(child.tag).localname == "Template"]


def catalog_payload(ext_dir, name, target, prefix, pools, cfg_dir, maps=None,
                    root_uuid=None, registry_uuid="", journal=None,
                    root_own=None, root_provisional=None, root_bindings=None,
                    common_module_ref=None, style_reference=None,
                    global_call_ref=None, source_reference=None,
                    type_reference=None):
    """Descriptor bytes plus every child file, renamed to the target object."""
    issues = source_issues(ext_dir, name)
    if issues:
        refuse("; ".join(issues))
    descriptor_path = os.path.join(ext_dir, DIRECTORY, name + ".xml")
    if journal is not None:
        source_descriptor = _read(descriptor_path, journal, ext_dir)
        if source_descriptor is None:
            refuse("catalog descriptor is missing: %s" % descriptor_path)
    else:
        if not os.path.isfile(descriptor_path):
            refuse("catalog descriptor is missing: %s" % descriptor_path)
        source_descriptor = _read(descriptor_path)
    source_descriptor = embed_commands(source_descriptor, ext_dir, name,
                                       journal=journal)
    descriptor = project(source_descriptor, name, target, prefix, pools, cfg_dir,
                         root_uuid, registry_uuid, ext_dir, journal=journal,
                         root_own=root_own, root_provisional=root_provisional,
                         root_bindings=root_bindings,
                         style_reference=style_reference)
    import _cfe_transfer_children as children
    raw = catalog_files(ext_dir, name, journal=journal)
    child_forms = children.project_children(
        ext_dir, DIRECTORY, name, "Catalog", target, prefix,
        flat._parse(source_descriptor, "catalog descriptor"), registry_uuid,
        pools, cfg_dir, journal, maps or {},
        style_reference=style_reference, global_call_ref=global_call_ref,
        source_reference=source_reference, type_reference=type_reference)
    declared = declared_templates(source_descriptor)
    raw.update(child_forms)
    by_target = {}
    for rel, data in raw.items():
        parts = rel.split("/")
        if len(parts) == 2 and parts[0] in ("Templates", "Commands") \
                and parts[1].endswith(".xml"):
            data = _template_descriptor(data, prefix, registry_uuid)
            parts[1] = remove_prefix(parts[1][:-4], prefix) + ".xml"
        elif len(parts) >= 2 and parts[0] in ("Templates", "Commands"):
            parts[1] = remove_prefix(parts[1], prefix)
        if len(parts) >= 2 and parts[0] == "Templates" and parts[1].endswith(".xml"):
            pass
        key = "/".join(parts)
        if key in by_target:
            refuse("two source files converge on one target: %s" % key)
        by_target[key] = data
    if maps is not None:
        by_target = _project_modules(by_target, name, target, prefix, maps,
                                     common_module_ref=common_module_ref)
    present = {rel.rsplit("/", 1)[-1][:-4] for rel in raw
               if rel.count("/") == 1 and rel.startswith("Templates/")
               and rel.endswith(".xml")}
    declared_names = {value.split(":", 1)[1] for value in declared}
    for template_name in declared_names:
        if template_name not in present:
            refuse("declared template %s has no descriptor in the source"
                   % template_name)
    for template in present:
        if template not in declared_names:
            refuse("template %s is not declared by the catalog descriptor"
                   % template)
    return descriptor, by_target


def _project_modules(files, name, target, prefix, maps, common_module_ref=None):
    for rel in list(files):
        if not rel.endswith(".bsl"):
            continue
        if rel.startswith("Forms/"):
            # Owned child form modules are already projected with the owner
            # context by _cfe_transfer_children; a second pass would resolve
            # already-renamed references.
            continue
        lines = files[rel].decode("utf-8-sig").splitlines()
        projected = root_projection(
            lines, prefix, "Catalog.%s" % name, target,
            {name.lower(): target},
            maps.get("object_targets"), maps.get("functional_options"),
            maps.get("enum_values"), maps.get("global_methods"),
            maps.get("references"), maps.get("data_aliases"),
            common_module_ref=common_module_ref)
        if projected.get("Issue"):
            refuse("%s: %s" % (rel, projected["Issue"]))
        files[rel] = "\n".join(projected["Lines"]).encode("utf-8")
    return files


def _template_descriptor(data, prefix, registry_uuid=""):
    """A template child descriptor keeps its properties; only the name is renamed."""
    root = etree.fromstring(data)
    element = next((c for c in root if isinstance(c.tag, str)), None)
    props = md.md_props(element) if element is not None else None
    name = md.md_prop(props, "Name") if props is not None else None
    if name is None:
        refuse("template descriptor has no Name")
    name.text = remove_prefix("".join(name.itertext()).strip(), prefix)
    if registry_uuid:
        for node in root.iter():
            if isinstance(node.tag, str) and node.get("uuid") and node is not element:
                node.set("uuid", md.metadata_transfer_uuid(
                    etree.QName(node.tag).localname, node.get("uuid"),
                    registry_uuid))
            elif isinstance(node.tag, str) and node is element and node.get("uuid"):
                node.set("uuid", md.metadata_transfer_uuid(
                    etree.QName(node.tag).localname, node.get("uuid"),
                    registry_uuid))
    return etree.tostring(root, xml_declaration=False, encoding="UTF-8")


def name_of(descriptor_bytes):
    root = etree.fromstring(descriptor_bytes)
    element = next((c for c in root if isinstance(c.tag, str)), None)
    props = md.md_props(element) if element is not None else None
    node = md.md_prop(props, "Name") if props is not None else None
    return "".join(node.itertext()).strip() if node is not None else ""


def _read(path, journal=None, root=None):
    if journal is not None:
        if root is None:
            refuse("catalog source root is required for journaled reads: %s" % path)
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
        try:
            safe = bsl_context._safe_path(root, *rel.split(os.sep))
            return journal.read_bytes(safe)
        except (bsl_context.ContextError, OSError) as exc:
            refuse("catalog source cannot be read: %s" % exc)
    with open(path, "rb") as handle:
        return handle.read()
