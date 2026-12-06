#!/usr/bin/env python3
"""Canonical Enum transfer planning (Get-EnumTransferPlan port).

Split in two phases so every projection of the batch sees the same targets:
`preplan` resolves the target and the uuid-proven value aliases of one
enumeration, `plan` does the canonical comparison/merge and the manager module.
Nothing here writes: the caller stages the returned plan.
"""

import os
import re
import stat

from lxml import etree

import _cfe_transfer_bsl as _bsl
import _cfe_transfer_flat as flat
import _cfe_transfer_form_diff as form_diff
import _cfe_transfer_md as md

BOM = b"\xef\xbb\xbf"
DECLARATION_RE = re.compile(r"^<\?xml[^>]*\?>")
ENUM_CHILD_ORDER = ("EnumValue", "Form", "Template", "Command")


class EnumRefusal(Exception):
    pass


def _refuse(message):
    raise EnumRefusal(message)


def parse_enum(bytes_data, label="enum"):
    root = flat._parse(bytes_data, label)
    if (etree.QName(root.tag).localname if isinstance(root.tag, str) else "") \
            != "MetaDataObject":
        _refuse("unsupported enumeration descriptor: root is not MetaDataObject")
    element = next((child for child in root if isinstance(child.tag, str)), None)
    if element is None:
        _refuse("unsupported enumeration descriptor")
    return root, element


def node_key(node, shallow=False):
    """Get-CatalogNodeKey: unqualified uuid and xr TypeId/ValueId ignored."""
    if node is None:
        return ""
    copy = etree.fromstring(etree.tostring(node))
    for entry in list(copy.iter()):
        if not isinstance(entry.tag, str):
            continue
        entry.attrib.pop("uuid", None)
        if etree.QName(entry.tag).localname in ("TypeId", "ValueId") \
                and (etree.QName(entry.tag).namespace or "") == flat._XR_NS:
            parent = entry.getparent()
            if parent is not None:
                parent.remove(entry)
    if shallow:
        for child in list(copy):
            if isinstance(child.tag, str) \
                    and etree.QName(child.tag).localname == "ChildObjects":
                copy.remove(child)
    return md.node_canon(copy)


def _enum_values(element):
    """md:ChildObjects/md:EnumValue children of the object element, in order."""
    container = None
    for child in element:
        if isinstance(child.tag, str) \
                and etree.QName(child.tag).localname == "ChildObjects":
            container = child
            break
    if container is None:
        return []
    return [child for child in container
            if isinstance(child.tag, str)
            and etree.QName(child.tag).localname == "EnumValue"]


def _value_name(value):
    props = md.md_props(value)
    node = md.md_prop(props, "Name") if props is not None else None
    return "".join(node.itertext()).strip() if node is not None else ""


def _set_value_name(value, name):
    props = md.md_props(value)
    node = md.md_prop(props, "Name") if props is not None else None
    if node is not None:
        node.text = name


def _child_value_uuid(value):
    return value.get("uuid") or ""


def _candidates(pool, name, prefix):
    return _bsl.find_names_in(pool, name, prefix)


def _read(path, journal, root):
    if journal is not None:
        return flat._read(path, journal, root)
    return flat._read(path)


def _read_optional(path, journal, root):
    """Read, recording absence as None so an appearing file aborts the commit."""
    return flat._read(path, journal, root, required=False)


def _uuid_match_target(cfg_dir, cfg_props, enum_uuid, journal):
    matches = []
    for obj in cfg_props.get("Objects") or ():
        kind, name = obj.get("Type"), obj.get("Name")
        directory = md.CHILD_TYPE_DIR.get(kind)
        if directory is None:
            continue
        path = os.path.join(cfg_dir, directory, name + ".xml")
        data = _read(path, journal, cfg_dir)
        if data is None:
            continue
        try:
            _root, element = parse_enum(data, "cfg object")
        except flat.FlatRefusal:
            continue
        if (element.get("uuid") or "").lower() != enum_uuid.lower():
            continue
        matches.append((kind, name))
    if len(matches) > 1:
        _refuse("enumeration UUID %s collides in configuration" % enum_uuid)
    if matches:
        if matches[0][0] != "Enum":
            _refuse("enumeration UUID %s collides in configuration" % enum_uuid)
        return matches[0][1]
    return None


def _alias_map(source_element, current_element, config_uuid):
    """Source value name -> target value name, matched by re-keyed UUID."""
    aliases = {}
    by_uuid = {}
    for value in _enum_values(current_element):
        by_uuid.setdefault(_child_value_uuid(value).lower(), []).append(value)
    for value in _enum_values(source_element):
        rekeyed = md.metadata_transfer_uuid(
            "EnumValue", _child_value_uuid(value), config_uuid)
        hits = by_uuid.get(rekeyed.lower()) or []
        if len(hits) > 1:
            _refuse("duplicate UUID of enumeration value %s"
                    % _value_name(value))
        if len(hits) == 1:
            aliases[_value_name(value)] = _value_name(hits[0])
    return aliases


def _unregistered_targets(cfg_dir, cfg_props, journal):
    """Names taken by Enums/*.xml and by Enums/<folder>; their UUIDs by file."""
    taken = set()
    uuids = {}
    for obj in cfg_props.get("Objects") or ():
        if obj.get("Type") == "Enum":
            taken.add(obj["Name"].lower())
    folder = os.path.join(cfg_dir, "Enums")
    flat._safe_path(cfg_dir, "Enums")
    try:
        info = os.lstat(folder)
    except FileNotFoundError:
        return taken, uuids
    except OSError as exc:
        _refuse("cannot inspect Enums folder: %s" % exc)
    if stat.S_ISLNK(info.st_mode):
        _refuse("Enums folder is a symbolic link: %s" % folder)
    if not stat.S_ISDIR(info.st_mode):
        _refuse("Enums path is not a directory: %s" % folder)
    try:
        entries = list(os.scandir(folder))
    except OSError as exc:
        _refuse("cannot inspect Enums folder: %s" % exc)
    for entry in entries:
        try:
            entry_info = entry.stat(follow_symlinks=False)
        except OSError as exc:
            _refuse("cannot inspect %s: %s" % (entry.path, exc))
        if stat.S_ISLNK(entry_info.st_mode):
            _refuse("Enums folder contains a symbolic link: %s" % entry.path)
        if stat.S_ISDIR(entry_info.st_mode):
            taken.add(entry.name.lower())
            continue
        if not stat.S_ISREG(entry_info.st_mode):
            continue
        if not entry.name.lower().endswith(".xml"):
            continue
        base = entry.name[:-4]
        taken.add(base.lower())
        data = _read(entry.path, journal, cfg_dir)
        if data is None:
            continue
        try:
            _root, element = parse_enum(data, "enum")
        except flat.FlatRefusal:
            continue
        uuids.setdefault((element.get("uuid") or "").lower(), base)
    return taken, uuids


def new_target(ext_dir, cfg_dir, name, prefix, cfg_props, journal,
               config_uuid, dev_prefixes, add_dev_objects):
    """Get-EnumTransferPlan new-target stage: taken set, UUID clash, Get-TargetName."""
    enum_uuid = md.metadata_transfer_uuid(
        "Enum", _object_uuid(ext_dir, name, journal), config_uuid)
    found_taken, unregistered_uuids = _unregistered_targets(
        cfg_dir, cfg_props, journal)
    if enum_uuid.lower() in unregistered_uuids:
        _refuse("enumeration UUID %s exists in an unregistered descriptor"
                % enum_uuid)
    choice = form_diff.get_target_name(name, prefix, found_taken,
                                       add_dev_objects, dev_prefixes)
    if choice.get("Taken"):
        _refuse("name taken in configuration (%s)" % choice.get("Note"))
    return choice["Name"]


def _object_uuid(ext_dir, name, journal):
    path = os.path.join(ext_dir, "Enums", name + ".xml")
    data = _read(path, journal, ext_dir)
    if data is None:
        _refuse("missing enumeration descriptor: Enums/%s.xml" % name)
    _root, element = parse_enum(data)
    return element.get("uuid") or ""


def _project(data, name, target, config_uuid, aliases=None,
             source_reference=None, type_reference=None):
    """Get-RootMetadataProjection + Convert-CatalogXml for an Enum."""
    root, element = parse_enum(data)
    # Convert-CatalogXml removes the extension identity tags anywhere in the
    # document (`//md:...`); another namespace with the same local name is not
    # our metadata and is left untouched.
    for node in list(root.iter()):
        if not isinstance(node.tag, str):
            continue
        if etree.QName(node.tag).localname not in ("ObjectBelonging",
                                                   "ExtendedConfigurationObject"):
            continue
        if (etree.QName(node.tag).namespace or "") != flat._MD_NS:
            continue
        parent = node.getparent()
        if parent is not None:
            parent.remove(node)
    props = md.md_props(element)
    name_node = md.md_prop(props, "Name") if props is not None else None
    if name_node is not None:
        name_node.text = target
    for node in element.iter():
        if not isinstance(node.tag, str) or not node.get("uuid"):
            continue
        node.set("uuid", md.metadata_transfer_uuid(
            etree.QName(node.tag).localname, node.get("uuid"), config_uuid))
    self_re = re.compile(r"^(?P<ns>\w+:)?(?P<kind>Enum(?:Ref|Manager|List)?\.)"
                         r"%s(?=\.|$)" % re.escape(name), re.IGNORECASE)
    for node in element.iter():
        if not isinstance(node.tag, str):
            continue
        if etree.QName(node.tag).localname != "GeneratedType":
            continue
        generated = node.get("name") or ""
        rewritten = self_re.sub(
            lambda match: (match.group("ns") or "") + match.group("kind")
            + target, generated, count=1)
        if rewritten != generated:
            node.set("name", rewritten)
        for child in node:
            if not isinstance(child.tag, str):
                continue
            local = etree.QName(child.tag).localname
            if local in ("TypeId", "ValueId") and (child.text or "").strip():
                child.text = md.metadata_transfer_uuid(
                    local, child.text.strip(), config_uuid)
    # Convert-CatalogXml resolves leaf reference values last; a compound
    # candidate is refused before its text is read.
    for category, node in flat._flat_reference_leaves(root):
        if len(node):
            _refuse("unsupported compound reference in Enum")
        value = (node.text or "").strip()
        if not value:
            continue
        if category == "style":
            _refuse("unsupported style reference in Enum: %s" % value)
        if category == "type":
            if type_reference is None:
                _refuse("enum type reference requires a resolver")
            resolved = type_reference(value)
        else:
            if category == "strict" and not flat._strict_ref_ok(value):
                _refuse("unsupported metadata reference in %s: %s"
                        % (etree.QName(node.tag).localname, value))
            if source_reference is None:
                _refuse("enum reference requires a resolver")
            resolved = source_reference(value)
        if resolved.get("Status"):
            _refuse(resolved.get("Reason")
                    or "unsupported Enum reference: %s" % value)
        node.text = resolved["Value"]
    for value in _enum_values(element):
        if aliases and _value_name(value) in aliases:
            _set_value_name(value, aliases[_value_name(value)])
    return root


def _serialize_like(current_bytes, root):
    """Save-FormWrite: keep the configuration BOM, EOL and XML declaration."""
    text = etree.tostring(root, xml_declaration=False,
                          encoding="UTF-8").decode("utf-8")
    body = current_bytes.decode("utf-8-sig")
    eol = "\r\n" if "\r\n" in body else "\n"
    declaration = DECLARATION_RE.match(body)
    if declaration:
        text = declaration.group(0) + eol + text
    text = text.replace("\r\n", "\n").replace("\n", eol)
    data = text.encode("utf-8")
    return (BOM + data) if current_bytes.startswith(BOM) else data


def _indent_of(container):
    """Get-FormChildIndent: tab indent of the container's element children."""
    texts = [container.text] + [child.tail for child in container
                               if isinstance(child.tag, str)]
    for text in texts:
        if not text:
            continue
        match = re.match(r"^\r?\n(\t+)", text)
        if match:
            return match.group(1)
    depth = 0
    current = container.getparent()
    while current is not None and isinstance(current.tag, str):
        depth += 1
        current = current.getparent()
    return "\t" * (depth + 1)


def _insert_value(container, node, anchor, eol, indent):
    node.tail = eol + indent
    if anchor is not None:
        index = list(container).index(anchor)
        container.insert(index, node)
        return
    last = container[-1] if len(container) else None
    if last is not None and not isinstance(last.tag, str):
        container.insert(len(container) - 1, node)
        return
    container.append(node)


def _module_project_guard(module_project, rel, lines, target):
    return module_project(rel, lines, target)


def _module_compare(cfg_dir, directory, target, module_bytes, module_project,
                    journal, name, module_path):
    """Projected manager module vs the configuration module (semantic keys)."""
    if module_bytes is None:
        current = _read_optional(os.path.join(cfg_dir, directory, target,
                                             "Ext", "ManagerModule.bsl"),
                                journal, cfg_dir)
        # Canonical sameModule = -not exists: a configuration-only module means
        # the objects are not fully equal (a merge still preserves it).
        return current is None, None
    lines = module_bytes.decode("utf-8-sig").splitlines()
    projected = _module_project_guard(module_project, "Ext/ManagerModule.bsl",
                                      lines, target)
    rendered = _render_module(module_path, module_bytes, projected)
    current = _read_optional(os.path.join(cfg_dir, directory, target, "Ext",
                                          "ManagerModule.bsl"), journal,
                             cfg_dir)
    if current is None:
        return False, rendered
    planned_key = _bsl.root_object_code_key(rendered.decode("utf-8-sig")
                                            .splitlines())
    current_key = _bsl.root_object_code_key(current.decode("utf-8-sig")
                                            .splitlines())
    if planned_key != current_key:
        return False, None
    return True, None


def _render_module(module_path, module_bytes, projected):
    import _cfe_transfer_form_bsl as form_bsl
    return form_bsl.BslFile.from_bytes(module_path, module_bytes).render(
        projected)


def preplan(ext_dir, cfg_dir, name, prefix, cfg_props, journal, config_uuid,
            dev_prefixes, add_dev_objects, target_override=None):
    """Target and uuid-proven value aliases of one selected enumeration."""
    directory = "Enums"
    descriptor = os.path.join(ext_dir, directory, name + ".xml")
    data = _read(descriptor, journal, ext_dir)
    if data is None:
        _refuse("missing enumeration descriptor: Enums/%s.xml" % name)
    _root, element = parse_enum(data)
    values = [_value_name(value) for value in _enum_values(element)]
    aliases = {}
    aliases_lower = {}
    enum_uuid = md.metadata_transfer_uuid(
        "Enum", element.get("uuid") or "", config_uuid)
    target = _uuid_match_target(cfg_dir, cfg_props, enum_uuid, journal)
    uuid_match = target is not None
    if uuid_match:
        path = os.path.join(cfg_dir, directory, target + ".xml")
        current = _read(path, journal, cfg_dir)
        if current is not None:
            _current_root, current_element = parse_enum(current, "cfg enum")
            aliases = _alias_map(element, current_element, config_uuid)
            for source, target_value in aliases.items():
                aliases_lower[source.lower()] = target_value
    elif target_override:
        target = target_override
    else:
        pool = [obj["Name"] for obj in cfg_props.get("Objects") or ()
                if obj.get("Type") == "Enum"]
        candidates = _candidates(pool, name, prefix)
        if candidates:
            target = candidates[0]
        else:
            target = new_target(ext_dir, cfg_dir, name, prefix, cfg_props,
                                journal, config_uuid, dev_prefixes,
                                add_dev_objects)
    return {"Name": name, "Target": target, "UuidMatch": uuid_match,
            "Values": values, "Aliases": aliases,
            "AliasesLower": aliases_lower}


def plan(ext_dir, cfg_dir, name, prefix, cfg_props, cfg_version, journal,
         config_uuid, preplanned, module_project, source_reference=None,
         type_reference=None, dev_prefixes=(), add_dev_objects=True):
    """Plan one enumeration; returns a plan-shaped dict (never writes)."""
    directory = "Enums"
    descriptor_path = os.path.join(ext_dir, directory, name + ".xml")
    data = _read(descriptor_path, journal, ext_dir)
    if data is None:
        _refuse("missing enumeration descriptor: Enums/%s.xml" % name)
    root, element = parse_enum(data)
    if (etree.QName(element.tag).localname or "") != "Enum":
        _refuse("unsupported enumeration descriptor: root object is not Enum")
    if (etree.QName(element.tag).namespace or "") != flat._MD_NS:
        _refuse("unsupported enumeration descriptor")
    if not element.get("uuid"):
        _refuse("unsupported enumeration descriptor")
    if (root.get("version") or "") != (cfg_version or ""):
        _refuse("metadata dump formats differ")
    for child in element:
        if not isinstance(child.tag, str):
            continue
        if etree.QName(child.tag).localname != "ChildObjects":
            continue
        for item in child:
            if isinstance(item.tag, str) \
                    and etree.QName(item.tag).localname != "EnumValue":
                _refuse("unsupported enumeration descriptor or children")
    base = os.path.join(ext_dir, directory, name)
    try:
        inventory = flat._inventory(
            "Enum", base, ext_dir, journal,
            allow=re.compile(r"^Ext/ManagerModule\.bsl$"))
    except flat.FlatRefusal as exc:
        _refuse(str(exc))
    module_bytes = inventory.get("Ext/ManagerModule.bsl")
    module_path = os.path.join(base, "Ext", "ManagerModule.bsl")
    if module_bytes is None:
        # Record the absence: a module appearing later must abort the commit.
        _read_optional(module_path, journal, ext_dir)
    source_values = _enum_values(element)
    source_names = [_value_name(value) for value in source_values]
    if len({item.lower() for item in source_names}) != len(source_names):
        _refuse("duplicate enumeration value names")

    target = preplanned["Target"]
    uuid_match = preplanned["UuidMatch"]
    aliases = preplanned["Aliases"]

    if uuid_match:
        path = os.path.join(cfg_dir, directory, target + ".xml")
        current_bytes = _read(path, journal, cfg_dir)
        if current_bytes is None:
            _refuse("missing descriptor %s/%s.xml" % (directory, target))
        _current_root, current_element = parse_enum(current_bytes, "cfg enum")
        current_names = [_value_name(value) for value in
                         _enum_values(current_element)]
        if len({item.lower() for item in current_names}) != len(current_names):
            _refuse("duplicate enumeration value names")
        projected_root = _project(data, name, target, config_uuid, aliases,
                source_reference, type_reference)
        projected_element = next((child for child in projected_root
                                  if isinstance(child.tag, str)), None)
        projected_names = [_value_name(value) for value in
                           _enum_values(projected_element)]
        # Get-EnumTransferPlan checks the names of the *projected* descriptor:
        # a value alias can collapse two source values onto one name.
        if len({item.lower() for item in projected_names}) != len(
                projected_names):
            _refuse("duplicate enumeration value names")
        if node_key(projected_element, shallow=True) \
                != node_key(current_element, shallow=True):
            _refuse("enumeration properties differ")
        if not _ordered(projected_names, current_names):
            _refuse("enumeration value order differs")
        current_by_name = {_value_name(value).lower(): value
                           for value in _enum_values(current_element)}
        insert_plan = []
        for index, value in enumerate(_enum_values(projected_element)):
            column = projected_names[index].lower()
            hit = current_by_name.get(column)
            if hit is None:
                insert_plan.append((index, projected_names[index]))
                continue
            if node_key(value) != node_key(hit):
                _refuse("enumeration value %s" % projected_names[index])
        warnings = []
        descriptor = current_bytes
        if insert_plan:
            merged_root = flat._parse(current_bytes, "cfg enum")
            merged = next((child for child in merged_root
                           if isinstance(child.tag, str)), None)
            container = _children_container(merged)
            eol = "\r\n" if b"\r\n" in current_bytes else "\n"
            indent = _indent_of(container)
            values_by_name = {_value_name(value): value
                              for value in _enum_values(projected_element)}
            for index, insert_name in insert_plan:
                anchor = None
                for later_index in range(index + 1, len(projected_names)):
                    following = projected_names[later_index]
                    if following.lower() not in {
                            name_.lower() for name_ in current_names}:
                        continue
                    anchor = next(
                        (value for value in _enum_values(merged)
                         if _value_name(value).lower() == following.lower()),
                        None)
                    if anchor is not None:
                        break
                node = etree.fromstring(
                    etree.tostring(values_by_name[insert_name]))
                if anchor is None:
                    anchor = _child_anchor(container)
                _insert_value(container, node, anchor, eol, indent)
                warnings.append(
                    "Enum.%s.EnumValue.%s -> Enum.%s.EnumValue.%s — stored "
                    "references" % (name, insert_name, target, insert_name))
            descriptor = _serialize_like(current_bytes, merged_root)
        module_equal, module_plan = _module_compare(
            cfg_dir, directory, target, module_bytes, module_project, journal,
            name, module_path)
        if not module_equal:
            if module_bytes is not None and module_plan is None:
                _refuse("existing manager module differs")
        writes_module = module_plan is not None
        return _entry(name, target, True,
                      descriptor if insert_plan else current_bytes, aliases,
                      ({"Ext/ManagerModule.bsl": module_plan}
                       if writes_module else {}),
                      warnings,
                      inserted=bool(insert_plan),
                      partial=not insert_plan,
                      force=bool(insert_plan) or writes_module)

    # candidates without UUID match: canonical loop, no merge
    pool = [obj["Name"] for obj in cfg_props.get("Objects") or ()
            if obj.get("Type") == "Enum"]
    candidates = _candidates(pool, name, prefix)
    matches = []
    uncertain = []
    for candidate in candidates:
        path = os.path.join(cfg_dir, directory, candidate + ".xml")
        current_bytes = _read(path, journal, cfg_dir)
        if current_bytes is None:
            _refuse("missing descriptor %s/%s.xml" % (directory, candidate))
        _current_root, current_element = parse_enum(current_bytes, "cfg enum")
        current_names = [_value_name(value) for value in
                         _enum_values(current_element)]
        if len({item.lower() for item in current_names}) != len(current_names):
            _refuse("duplicate enumeration value names")
        projected_root = _project(data, name, candidate, config_uuid, {},
                source_reference, type_reference)
        projected_element = next((child for child in projected_root
                                  if isinstance(child.tag, str)), None)
        projected_candidate_names = [_value_name(value) for value in
                                     _enum_values(projected_element)]
        if len({item.lower() for item in projected_candidate_names}) != len(
                projected_candidate_names):
            _refuse("duplicate enumeration value names")
        props_same = node_key(projected_element, shallow=True) \
            == node_key(current_element, shallow=True)
        common = [item for item in source_names
                  if item.lower() in {name_.lower()
                                      for name_ in current_names}]
        module_equal, _module_plan = _module_compare(
            cfg_dir, directory, candidate, module_bytes, module_project,
            journal, name, module_path)
        if node_key(projected_element) == node_key(current_element) \
                and module_equal:
            matches.append((candidate, current_bytes))
            continue
        if props_same or common:
            uncertain.append(candidate)
    if len(matches) == 1 and not uncertain:
        candidate, current_bytes = matches[0]
        return _entry(name, candidate, True, current_bytes, {}, {}, [], False,
                      partial=False, force=False)
    if matches or uncertain:
        listed = ", ".join([item[0] for item in matches] + uncertain)
        _refuse("check matching enumerations: %s" % listed)

    target = new_target(ext_dir, cfg_dir, name, prefix, cfg_props, journal,
                        config_uuid, dev_prefixes, add_dev_objects)
    projected_root = _project(data, name, target, config_uuid, {},
                source_reference, type_reference)
    descriptor = _serialize_like(data, projected_root)
    module_equal_ignored, module_plan = _module_compare(
        cfg_dir, directory, target, module_bytes, module_project, journal,
        name, module_path)
    warnings = ["Enum.%s -> Enum.%s — stored references to enumeration values"
                % (name, target)]
    return _entry(name, target, False, descriptor, {},
                  ({"Ext/ManagerModule.bsl": module_plan}
                   if module_plan is not None else {}),
                  warnings, inserted=True, partial=False, force=True)


def _children_container(element):
    for child in element:
        if isinstance(child.tag, str) \
                and etree.QName(child.tag).localname == "ChildObjects":
            return child
    return etree.SubElement(element, "{%s}ChildObjects" % flat._MD_NS)


def _child_anchor(container):
    """Find-ChildAnchor with no following value: the first later child type."""
    index = ENUM_CHILD_ORDER.index("EnumValue")
    later = set(ENUM_CHILD_ORDER[index + 1:])
    for child in container:
        if isinstance(child.tag, str) \
                and etree.QName(child.tag).localname in later:
            return child
    return None


def _ordered(source_names, current_names):
    common = [item.lower() for item in source_names
              if item.lower() in {name.lower() for name in current_names}]
    kept = [item.lower() for item in current_names
            if item.lower() in {name.lower() for name in source_names}]
    return common == kept


def _entry(name, target, already, descriptor, aliases, files, warnings,
           inserted, partial=False, force=False):
    return {
        "Kind": "Enum", "Name": name, "Target": target,
        "Already": already, "Descriptor": descriptor,
        "Files": files, "Warnings": warnings, "ValueAliases": aliases,
        "Inserted": bool(inserted), "Partial": bool(partial),
        "ForceWrite": bool(force),
    }
