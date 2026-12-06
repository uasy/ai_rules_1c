#!/usr/bin/env python3
# cfe-transfer (S5b slice) — own CommonTemplate and its template payload.
# The descriptor is projected to the target name and identities; the payload is
# copied as bytes. A DataCompositionSchema (SKD) payload is copied only after the
# canonical safety check: unsupported schema, an unresolved development-prefix
# reference, or a reference to an own object under another target is MANUAL and
# refuses the transfer before the first mutation. A Catalog never takes an SKD
# template (PS 3737: SpreadsheetDocument only).
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.

import os
import re
import uuid

from lxml import etree

import _cfe_transfer_md as md
import _cfe_transfer_bsl_context as bsl_context

DIRECTORY = "CommonTemplates"
SCHEMA_NS = "http://v8.1c.ru/8.1/data-composition-system/schema"
PAYLOAD_BY_TYPE = {
    "SpreadsheetDocument": "Template.xml",
    "DataCompositionSchema": "Template.xml",
    "TextDocument": "Template.txt",
    "BinaryData": "Template.bin",
}


class TemplateRefusal(Exception):
    pass


def refuse(reason):
    raise TemplateRefusal(reason)


def _walk_error(exc):
    raise exc


def source_issues(ext_dir, name):
    base = os.path.join(ext_dir, DIRECTORY, name)
    if os.path.islink(base):
        return ["the template source directory is a symbolic link: %s" % base]
    if not os.path.isdir(base):
        return ["the template source directory is missing: %s" % base]
    issues = []
    try:
        for root, dirs, files in os.walk(base, followlinks=False,
                                         onerror=_walk_error):
            for directory in list(dirs):
                full = os.path.join(root, directory)
                if os.path.islink(full):
                    issues.append("source directory is a symbolic link: %s" % full)
                    dirs.remove(directory)
            for filename in files:
                full = os.path.join(root, filename)
                if os.path.islink(full):
                    issues.append("source file is a symbolic link: %s" % full)
                    continue
                try:
                    if os.stat(full).st_nlink > 1:
                        issues.append("source file is a hardlink: %s" % full)
                except OSError as exc:
                    issues.append("source file cannot be inspected: %s (%s)"
                                  % (full, type(exc).__name__))
    except OSError as exc:
        issues.append("template source tree cannot be read: %s (%s)"
                      % (base, type(exc).__name__))
    return issues


def template_type(descriptor_bytes):
    root = etree.fromstring(descriptor_bytes)
    element = next((c for c in root if isinstance(c.tag, str)), None)
    if element is None or etree.QName(element.tag).localname != "CommonTemplate":
        refuse("template descriptor is not a CommonTemplate")
    props = md.md_props(element)
    node = md.md_prop(props, "TemplateType") if props is not None else None
    value = "".join(node.itertext()).strip() if node is not None else ""
    if not value:
        refuse("template descriptor has no TemplateType")
    return value


def _project_descriptor(descriptor_bytes, name, target, prefix, pools, cfg_dir,
                        root_uuid=None, registry_uuid="", journal=None):
    root = etree.fromstring(descriptor_bytes)
    element = next((c for c in root if isinstance(c.tag, str)), None)
    if element is None or etree.QName(element.tag).localname != "CommonTemplate":
        refuse("template descriptor is not a CommonTemplate")
    props = md.md_props(element)
    name_node = md.md_prop(props, "Name") if props is not None else None
    if name_node is None:
        refuse("template descriptor has no Name")
    name_node.text = target
    try:
        projected = md.md_node_references(
            element, prefix, pools, cfg_dir, True, as_type=True,
            journal=journal, root=cfg_dir)
    except (bsl_context.ContextError, OSError) as exc:
        refuse("metadata reference cannot be read: %s" % exc)
    if projected["Status"]:
        refuse(projected["Reason"])
    for node in list(root.iter()):
        if not isinstance(node.tag, str):
            continue
        if etree.QName(node.tag).localname in ("ObjectBelonging",
                                               "ExtendedConfigurationObject"):
            parent = node.getparent()
            if parent is not None:
                parent.remove(node)
    if element.get("uuid") is not None:
        element.set("uuid", root_uuid or str(uuid.uuid4()))
    try:
        owner_uuid = registry_uuid or md.config_uuid(
            cfg_dir, journal=journal, root=cfg_dir)
    except (bsl_context.ContextError, OSError) as exc:
        refuse("configuration cannot be read: %s" % exc)
    for node in root.iter():
        if not isinstance(node.tag, str) or node is element:
            continue
        if node.get("uuid"):
            node.set("uuid", md.metadata_transfer_uuid(
                etree.QName(node.tag).localname, node.get("uuid"), owner_uuid))
    old_name = name
    for node in root.iter():
        if not isinstance(node.tag, str) or etree.QName(node.tag).localname != "GeneratedType":
            continue
        gt_name = node.get("name") or ""
        if gt_name.endswith("." + old_name):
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
    if children is not None and any(isinstance(c.tag, str) for c in children):
        refuse("CommonTemplate child objects are not supported")
    return etree.tostring(root, xml_declaration=False, encoding="UTF-8")


def _ci_get(mapping, key):
    """Case-insensitive dictionary lookup, as the PS hashtables resolve ids."""
    if not mapping:
        return None
    if key in mapping:
        return mapping[key]
    folded = str(key).casefold()
    for candidate, value in mapping.items():
        if str(candidate).casefold() == folded:
            return value
    return None


def _ci_contains(mapping, key):
    if not mapping:
        return False
    if key in mapping:
        return True
    folded = str(key).casefold()
    return any(str(candidate).casefold() == folded for candidate in mapping)


def _own_name(record, object_id):
    if isinstance(record, dict) and record.get("Name"):
        return str(record["Name"])
    return object_id.split(".", 1)[1] if "." in object_id else object_id


def skd_transfer_issue(root, self_id, target, prefix, rel, root_own=None,
                       root_provisional=None, root_bindings=None,
                       root_source_ids=None, pools=None, cfg_dir=None,
                       journal=None):
    """Port of Get-SkdTransferIssue (PS 4717-4745).

    ``root_own`` is only the extension's own objects (never adopted ones);
    ``root_provisional``/``root_bindings`` carry their planned targets even
    before a copy is written, so a CommonTemplate may reference a CommonModule
    from the same batch. A reference with no alias is WAITING, not a generic
    resolution against the configuration. Ids and words are case-insensitive and
    iterated in sorted order for deterministic evidence.
    """
    if (root is None or etree.QName(root.tag).localname != "DataCompositionSchema"
            or etree.QName(root.tag).namespace != SCHEMA_NS):
        return {"Status": "MANUAL",
                "Reason": "unsupported data composition schema %s" % rel}
    words = {}
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        local = etree.QName(node.tag).localname
        if local not in ("query", "expression", "Type", "TypeSet"):
            continue
        if any(isinstance(child.tag, str) for child in node):
            continue
        for token in re.findall(r"\w+", "".join(node.itertext())):
            words[token.casefold()] = True
    for object_id in sorted(root_own or {}):
        record = _ci_get(root_own, object_id)
        name = _own_name(record, object_id)
        if name.casefold() not in words:
            continue
        if object_id.casefold() == (self_id or "").casefold():
            alias = target
        else:
            provisional = _ci_get(root_provisional, object_id)
            if provisional is not None:
                alias = (provisional.get("Target")
                         if isinstance(provisional, dict) else provisional)
            else:
                alias = _ci_get(root_bindings, object_id)
            if alias is None:
                return {"Status": "WAITING",
                        "Reason": "waiting for %s referenced in %s"
                                  % (object_id, rel),
                        "Dependency": object_id}
        if str(alias).casefold() != name.casefold():
            return {"Status": "MANUAL",
                    "Reason": "inspect reference to %s in %s (as %s)"
                              % (object_id, rel, alias)}
    if prefix:
        for object_id in sorted(root_source_ids or {}):
            if _ci_contains(root_own, object_id):
                continue
            name = object_id.split(".", 1)[1] if "." in object_id else object_id
            if (not name.casefold().startswith(prefix.casefold())
                    or name.casefold() not in words):
                continue
            try:
                resolved = md.resolve_md_reference(
                    object_id, prefix, pools, cfg_dir,
                    journal=journal, root=cfg_dir)
            except (bsl_context.ContextError, OSError) as exc:
                return {"Status": "MANUAL",
                        "Reason": "metadata reference cannot be read: %s" % exc}
            if (resolved["Status"]
                    or str(resolved["Value"]).casefold() != object_id.casefold()):
                return {"Status": "MANUAL",
                        "Reason": "inspect unresolved reference to %s in %s"
                                  % (object_id, rel)}
    return {}


def template_payload(ext_dir, name, target, prefix, pools, cfg_dir,
                     root_uuid=None, registry_uuid="", root_own=None,
                     root_provisional=None, root_bindings=None,
                     root_source_ids=None, journal=None):
    """Descriptor bytes plus the target-relative payload files."""
    descriptor_path = os.path.join(ext_dir, DIRECTORY, name + ".xml")
    if journal is None:
        issues = source_issues(ext_dir, name)
        if issues:
            refuse("; ".join(issues))
        if not os.path.isfile(descriptor_path):
            refuse("template descriptor is missing: %s" % descriptor_path)
        source = _read(descriptor_path)
    else:
        source = _read(descriptor_path, journal, ext_dir, required=False)
        issues = source_issues(ext_dir, name)
        if issues:
            refuse("; ".join(issues))
        if source is None:
            refuse("template descriptor is missing: %s" % descriptor_path)
    try:
        _type = template_type(source)
    except TemplateRefusal:
        raise
    except Exception as exc:  # noqa: BLE001
        refuse("template descriptor cannot be parsed: %s" % exc)
    payload_name = PAYLOAD_BY_TYPE.get(_type)
    if payload_name is None:
        refuse("unsupported template type %s for %s" % (_type, name))
    payload_rel = "Ext/%s" % payload_name
    payload_path = os.path.join(ext_dir, DIRECTORY, name, "Ext", payload_name)
    if journal is None:
        if not os.path.isfile(payload_path):
            refuse("template payload is missing: %s/%s/%s"
                   % (DIRECTORY, name, payload_rel))
        payload = _read(payload_path)
    else:
        payload = _read(payload_path, journal, ext_dir, required=False)
        if payload is None:
            refuse("template payload is missing: %s/%s/%s"
                   % (DIRECTORY, name, payload_rel))
    base = os.path.join(ext_dir, DIRECTORY, name)
    allowed = {payload_rel}
    try:
        for root_dir, _dirs, files in os.walk(base, followlinks=False,
                                              onerror=_walk_error):
            for filename in files:
                full = os.path.join(root_dir, filename)
                rel = os.path.relpath(full, base).replace(os.sep, "/")
                if rel not in allowed:
                    refuse("unsupported CommonTemplate file %s" % rel)
    except OSError as exc:
        refuse("template source tree cannot be read: %s (%s)"
               % (base, type(exc).__name__))
    if _type == "DataCompositionSchema":
        try:
            schema_root = etree.fromstring(payload)
        except Exception as exc:  # noqa: BLE001
            refuse("data composition schema cannot be parsed: %s" % exc)
        issue = skd_transfer_issue(
            schema_root, "CommonTemplate.%s" % name, target, prefix,
            "%s/%s/%s" % (DIRECTORY, name, payload_rel), root_own,
            root_provisional, root_bindings, root_source_ids, pools, cfg_dir,
            journal=journal)
        if issue.get("Status"):
            refuse("%s: %s" % (payload_rel, issue["Reason"]))
    descriptor = _project_descriptor(source, name, target, prefix, pools, cfg_dir,
                                     root_uuid, registry_uuid, journal=journal)
    return {"Descriptor": descriptor,
            "Files": {payload_rel: payload},
            "TemplateType": _type,
            "Target": target}


def _read(path, journal=None, root=None, required=True):
    if journal is not None:
        import _cfe_transfer_bsl_context as bsl_context
        if root is None:
            refuse("template source root is required for journaled reads: %s" % path)
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
        try:
            safe = bsl_context._safe_path(root, *rel.split(os.sep))
            data = journal.read_bytes(safe)
        except (bsl_context.ContextError, OSError) as exc:
            refuse("template source cannot be read: %s" % exc)
        if data is None and required:
            refuse("template source is missing: %s" % path)
        return data
    with open(path, "rb") as handle:
        return handle.read()
