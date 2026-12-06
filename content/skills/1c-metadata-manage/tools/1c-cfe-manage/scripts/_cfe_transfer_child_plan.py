"""Borrowed-owner own child plan (stage 2), Catalog + Form first.

Ports ``Get-CatalogChildPlan`` (PS 4175-4246) and the borrowed-owner branch of
``Get-CatalogChildProjection`` (PS 4116-4172).  The canonical own-parent path is
untouched: a child under a *borrowed* owner additionally edits the owner
descriptor, so the owner file travels in the same staged transaction.
"""

import os

from lxml import etree

import _cfe_transfer_children as children
import _cfe_transfer_flat as flat
import _cfe_transfer_md as md

CHILD_KINDS = ("Form", "Template", "Command")
CHILD_FOLDERS = {"Form": "Forms", "Template": "Templates",
                 "Command": "Commands"}
# PS 2050-2075 + childTypeDirMap: top-level borrowed owners that actually carry
# Form/Template/Command children. Nested EDS levels are reachable only through the
# root object's flat payload (PS never enumerates them as children), so they are
# not borrowed owners here.
BORROWED_OWNERS = (
    "Catalog", "Document", "ExchangePlan", "ChartOfCharacteristicTypes",
    "ChartOfAccounts", "ChartOfCalculationTypes", "BusinessProcess", "Task",
    "DataProcessor", "Report", "Enum", "InformationRegister",
    "AccumulationRegister", "AccountingRegister", "CalculationRegister",
    "DocumentJournal", "FilterCriterion", "SettingsStorage")


def child_kinds_for(owner_kind):
    order = children.CHILD_ORDER.get(owner_kind) or ()
    return tuple(kind for kind in CHILD_KINDS if kind in order)


OWNER_KINDS = tuple(owner for owner in BORROWED_OWNERS
                    if child_kinds_for(owner))
SUPPORTED_PAIRS = {(owner, kind) for owner in OWNER_KINDS
                   for kind in child_kinds_for(owner)}


class ChildPlanError(Exception):
    """Refusal that must abort the transfer before any write."""


def _fail(message):
    raise ChildPlanError(message)


def parse_selections(name_filter):
    """``Catalog.Owner.Form.Child`` ids from the CLI filter (PS 4-level ids)."""
    found = []
    for value in name_filter or ():
        parts = str(value).split(".")
        if len(parts) != 4:
            continue
        owner_kind, owner, child_kind, child = parts
        if owner_kind not in OWNER_KINDS:
            _fail("unsupported borrowed owner kind %s in selection %s"
                  % (owner_kind, value))
        if child_kind not in CHILD_KINDS:
            _fail("unsupported child kind %s in selection %s"
                  % (child_kind, value))
        if (owner_kind, child_kind) not in SUPPORTED_PAIRS:
            _fail("%s has no %s children; selection %s is not canonical"
                  % (owner_kind, child_kind, value))
        found.append({"Id": "%s.%s.%s.%s" % (owner_kind, owner, child_kind,
                                            child),
                      "OwnerKind": owner_kind, "Owner": owner,
                      "ChildKind": child_kind, "Child": child})
    return found


def _md_child(element, name):
    """Exact ``md:<name>`` child, namespace-qualified (no foreign spoofing)."""
    if element is None:
        return None
    tag = "{%s}%s" % (md.MD_NS, name)
    return next((child for child in element if child.tag == tag), None)


def _prop_text(element, name):
    return_text = None
    props = _md_child(element, "Properties")
    node = _md_child(props, name)
    if node is not None:
        return_text = node.xpath("string(.)") or ""
    return return_text


def _container(element):
    return flat._md_exact_child(element, "ChildObjects")


def _nodes(container, kind):
    """Exact ``md:<kind>`` children only (foreign namespaces are not children)."""
    if container is None:
        return []
    tag = "{%s}%s" % (md.MD_NS, kind)
    return [child for child in container if child.tag == tag]


def _owner_dir(owner_kind):
    return md.CHILD_TYPE_DIR.get(owner_kind, owner_kind + "s")


def _read(path, journal, root):
    return children._read(path, journal, root, required=True)


def _read_optional(path, journal, root):
    return children._read(path, journal, root, required=False)


def _base_form_present(body):
    root = flat._parse(body, "child form body")
    return any(etree.QName(node.tag).localname == "BaseForm"
               for node in root.iter() if isinstance(node.tag, str))


def _data_aliases(body, owner_kind, owner_name):
    """PS 4124-4129: direct Form/Attributes/Attribute typed as the owner object.

    The comparison is ``InnerText -ieq`` on the first direct ``Type/v8:Type``
    child: no trimming, exact v8 namespace, case-insensitive.
    """
    import _cfe_transfer_xdto as xdto
    root = flat._parse(body, "child form body")
    if etree.QName(root.tag).localname != "Form":
        return set()
    wanted = "cfg:%sObject.%s" % (owner_kind, owner_name)
    aliases = set()
    for attributes in root:
        if not isinstance(attributes.tag, str) \
                or etree.QName(attributes.tag).localname != "Attributes":
            continue
        for attribute in attributes:
            if not isinstance(attribute.tag, str) \
                    or etree.QName(attribute.tag).localname != "Attribute":
                continue
            name = attribute.get("name")
            if not name:
                continue
            type_node = next(
                (child for child in attribute
                 if isinstance(child.tag, str)
                 and etree.QName(child.tag).localname == "Type"), None)
            if type_node is None:
                continue
            v8_type = next(
                (child for child in type_node
                 if isinstance(child.tag, str)
                 and etree.QName(child.tag).localname == "Type"
                 and (etree.QName(child.tag).namespace or "") == xdto.V8_NS),
                None)
            if v8_type is None:
                continue
            if "".join(v8_type.itertext()).lower() == wanted.lower():
                aliases.add(name.lower())
    return aliases


def _owner_member(element, kinds, name):
    """Direct ChildObjects member by local name (case-insensitive, PS 3957)."""
    container = _container(element)
    if container is None:
        return None
    for child in container:
        if not isinstance(child.tag, str):
            continue
        if etree.QName(child.tag).localname not in kinds:
            continue
        if (children._child_name(child) or "").lower() == name.lower():
            return child
    return None


def _owner_column(tabular, name):
    """PS 3965: md:ChildObjects/md:Attribute of the tabular section."""
    container = flat._md_exact_child(tabular, "ChildObjects")
    if container is None:
        return None
    for child in container:
        if not isinstance(child.tag, str):
            continue
        if child.tag != "{%s}Attribute" % md.MD_NS:
            continue
        if (children._child_name(child) or "").lower() == name.lower():
            return child
    return None


def _cfg_member(cfg_element, column, parts):
    """Get-MdTargetElement for the resolved owner data path."""
    if column is not None:
        tabular = _owner_member(cfg_element, ("TabularSection",), parts[3])
        if tabular is None:
            return None
        return _owner_member(tabular, ("Attribute",), parts[5])
    return _owner_member(cfg_element, ("Attribute",), parts[3])


def _project_type(type_node, type_reference):
    """Get-MdNodeReferences($type.CloneNode($true), ..., $true) + Get-MdTypeModel."""
    import _cfe_transfer_xdto as xdto
    projected = etree.fromstring(etree.tostring(type_node))
    for leaf in projected.iter():
        if not isinstance(leaf.tag, str):
            continue
        if etree.QName(leaf.tag).localname not in ("Type", "TypeSet"):
            continue
        if (etree.QName(leaf.tag).namespace or "") != xdto.V8_NS:
            continue
        value = "".join(leaf.itertext()).strip()
        if not value:
            continue
        if type_reference is None:
            return {"Status": "MANUAL",
                    "Reason": "type reference requires a resolver"}
        resolved = type_reference(value)
        if resolved.get("Status"):
            return resolved
        xdto._assign_text(leaf, resolved.get("Value") or value, True)
    return {"Node": projected}


def _resolve_owner_data_path(identity, source_reference, type_reference,
                             alias, field, column):
    """Resolve-FormOwnerDataPath (PS 3956-3990) for a borrowed-owner form alias."""
    owner_kind = identity["OwnerKind"]
    owner_name = identity["Owner"]
    member = _owner_member(identity["SourceElement"],
                           ("Attribute", "TabularSection"), field)
    if member is None:
        return {}
    member_kind = etree.QName(member.tag).localname
    path = "%s.%s.%s.%s" % (owner_kind, owner_name, member_kind, field)
    own = not md.is_adopted(member)
    column_node = None
    if column:
        if member_kind != "TabularSection":
            return {}
        column_node = _owner_column(member, column)
        if column_node is None:
            return {}
        own = own or not md.is_adopted(column_node)
        path += ".Attribute.%s" % column
    if not own:
        return {}
    if source_reference is None:
        return {"Status": "MANUAL",
                "Reason": "owner data path %s requires a resolver" % path}
    resolved = source_reference(path)
    if resolved.get("Status"):
        return resolved
    parts = (resolved.get("Value") or "").split(".")
    if len(parts) < 4:
        return {}
    source_node = column_node if column is not None else member
    source_type = md.md_prop(md.md_props(source_node), "Type")
    if source_type is not None:
        projected = _project_type(source_type, type_reference)
        if projected.get("Status"):
            return projected
        target = _cfg_member(identity["CfgElement"], column_node, parts)
        if target is None:
            return {"Status": "WAITING",
                    "Reason": "waiting for compatible type of %s" % path}
        actual_type = md.md_prop(md.md_props(target), "Type")
        if not md.model_equal(md.type_model(projected["Node"], ""),
                              md.type_model(actual_type, "")):
            return {"Status": "WAITING",
                    "Reason": "waiting for compatible type of %s" % path}
    value = "%s.%s" % (alias, parts[3])
    if column:
        value += ".%s" % parts[5]
    return {"Value": value}


def _alias_context(identity, body, maps):
    aliases = _data_aliases(body, identity["OwnerKind"], identity["Owner"])
    if not aliases:
        return None

    def resolve(alias, field, column=None):
        return _resolve_owner_data_path(
            identity, maps.get("source_reference"),
            maps.get("type_reference"), alias, field, column)

    return {"Aliases": aliases, "Resolve": resolve}


def _rename_child_files(projected, child_name, target, kind="Form"):
    """Keep only this child's projected files, renamed to the target."""
    folder = CHILD_FOLDERS[kind]
    descriptor_rel = "%s/%s.xml" % (folder, child_name)
    if descriptor_rel not in projected:
        # Inline source: PS writes no sidecar for this child, only its payload.
        out = {}
        for rel, data in sorted(projected.items()):
            if rel.startswith("%s/%s/" % (folder, child_name)):
                out["%s/%s/%s" % (folder, target,
                                  rel[len("%s/%s/" % (folder, child_name)):])] = data
        return out
    out = {}
    for rel, data in sorted(projected.items()):
        if rel == descriptor_rel:
            out["%s/%s.xml" % (folder, target)] = data
        elif rel.startswith("%s/%s/" % (folder, child_name)):
            out["%s/%s/%s" % (folder, target,
                              rel[len("%s/%s/" % (folder, child_name)):])] = \
                data
    if "%s/%s.xml" % (folder, target) not in out:
        return out
    parsed = flat._parse(out["%s/%s.xml" % (folder, target)],
                         "child descriptor")
    element = next((child for child in parsed if isinstance(child.tag, str)),
                   None)
    name_node = None
    if element is not None:
        props = next((child for child in element
                      if isinstance(child.tag, str)
                      and md.local_name(child.tag) == "Properties"), None)
        if props is not None:
            name_node = next((child for child in props
                              if isinstance(child.tag, str)
                              and md.local_name(child.tag) == "Name"), None)
    if name_node is None:
        _fail("child descriptor has no Properties/Name")
    name_node.text = target
    out["%s/%s.xml" % (folder, target)] = etree.tostring(
        parsed, xml_declaration=False, encoding="UTF-8")
    return out


def _narrow_owner(owner_root, child_kind, child_name):
    """A copy of the owner descriptor declaring only the selected child."""
    clone = etree.fromstring(etree.tostring(owner_root))
    element = next((child for child in clone if isinstance(child.tag, str)),
                   None)
    container = _container(element)
    if container is None:
        container = etree.SubElement(element, "{%s}ChildObjects" % md.MD_NS)
    for node in list(container):
        if not isinstance(node.tag, str):
            continue
        if etree.QName(node.tag).localname == child_kind \
                and children._child_name(node) == child_name:
            continue
        container.remove(node)
    return clone


def _project(ext_dir, cfg_dir, journal, owner_kind, owner_name, child_name,
             target, prefix, maps, cfg_uuid, body_bytes, source_node,
             child_context=None, child_kind="Form"):
    directory = _owner_dir(owner_kind)
    owner_rel = "%s/%s.xml" % (directory, owner_name)
    owner_root = flat._parse(_read(os.path.join(ext_dir, owner_rel), journal,
                                   ext_dir), owner_rel)
    child_maps = dict(maps)
    # The borrowed-child alias branch is child-context only (PS 3838-3845):
    # own-parent alias maps must not rename a borrowed owner's form data paths.
    child_maps["data_aliases"] = {}
    scope = maps.get("global_call_owner")
    if scope is not None:
        scope("%s.%s" % (owner_kind, owner_name))
    try:
        if child_kind == "Form":
            projected = children.project_children(
                ext_dir, directory, owner_name, owner_kind, owner_name, prefix,
                owner_root, cfg_uuid, {}, cfg_dir, journal, child_maps,
                only={child_name},
                common_module_ref=maps.get("common_module_ref"),
                style_reference=maps.get("style_reference"),
                global_call_ref=maps.get("global_call_ref"),
                source_reference=maps.get("source_reference"),
                type_reference=maps.get("type_reference"),
                child_context=child_context)
        else:
            # The canonical FileSet covers the selected child only: narrow the
            # owner copy so an unselected (possibly broken) sibling is not read.
            narrowed = _narrow_owner(owner_root, child_kind, child_name)
            helper = (children.project_templates
                      if child_kind == "Template"
                      else children.project_commands)
            extra = {"common_module_ref": maps.get("common_module_ref"),
                     "style_reference": maps.get("style_reference"),
                     "source_reference": maps.get("source_reference"),
                     "type_reference": maps.get("type_reference")}
            if child_kind != "Template":
                # project_templates has no global_call_ref parameter.
                extra["global_call_ref"] = maps.get("global_call_ref")
            extra["only"] = {child_name}
            projected = helper(
                ext_dir, directory, owner_name, owner_kind, owner_name, prefix,
                narrowed, cfg_uuid, {}, cfg_dir, journal, child_maps,
                **extra)
            if child_kind == "Template":
                projected, _manifest = projected
                projected = {"Templates/" + rel[len("Templates/"):] if
                             rel.startswith("Templates/") else rel: data
                             for rel, data in projected.items()}
    except children.ChildRefusal as exc:
        _fail(str(exc))
    files = _rename_child_files(projected, child_name, target, child_kind)
    if files is None:
        return None
    return {"Files": files,
            "Node": _registration_node(source_node, owner_kind, owner_name,
                                       target, cfg_uuid, maps, child_kind,
                                       files)}


def _registration_node(source_node, owner_kind, owner_name, target, cfg_uuid,
                       maps, child_kind="Form", files=None):
    """PS 4131: the registration shape follows the SOURCE node.

    An inline source (element children) is imported and converted from the original
    uuid; a scalar source registers the scalar ``<Kind>Target</Kind>``. No synthetic
    sidecar descriptor is ever created for an inline child.
    """
    if not any(isinstance(child.tag, str) for child in source_node):
        node = etree.Element("{%s}%s" % (md.MD_NS, child_kind))
        node.text = target
        return node
    wrapper = etree.Element("{%s}MetaDataObject" % md.MD_NS)
    wrapper.append(etree.fromstring(etree.tostring(source_node)))
    projected = children._project_document(
        etree.tostring(wrapper, xml_declaration=False, encoding="UTF-8"),
        owner_kind, owner_name, owner_name, cfg_uuid, "child registration",
        source_reference=maps.get("source_reference"),
        type_reference=maps.get("type_reference"),
        style_reference=maps.get("style_reference"))
    root = flat._parse(projected, "child registration")
    node = next(child for child in root if isinstance(child.tag, str))
    props = _md_child(node, "Properties")
    name_node = _md_child(props, "Name")
    if name_node is None:
        _fail("projected child registration has no Properties/Name")
    import _cfe_transfer_xdto as xdto
    xdto._assign_text(name_node, target, True)
    return node


def _child_key(node):
    """Get-CatalogNodeKey: uuid-insensitive descriptor key."""
    from _cfe_transfer_write import _catalog_key_data
    if node is None:
        return None
    if isinstance(node, etree._Element):
        node = etree.tostring(node, xml_declaration=False, encoding="UTF-8")
    return _catalog_key_data(node)


def _insert_child(container, kind, name, owner_kind, registration=None):
    """Insert the registration node at the Find-ChildAnchor position."""
    if registration is None:
        node = etree.Element("{%s}%s" % (md.MD_NS, kind))
        node.text = name
    else:
        node = etree.fromstring(etree.tostring(registration))
    container.append(node)
    order = list(children.CHILD_ORDER.get(owner_kind) or ())
    later = order[order.index(kind) + 1:] if kind in order else []
    for existing in [child for child in container
                     if isinstance(child.tag, str) and child is not node]:
        if etree.QName(existing.tag).localname in later:
            existing.addprevious(node)
            break
    return node


def _status_entry(selection, status, reason):
    return {
        "Name": selection["Id"], "Kind": "CatalogChild", "Status": status,
        "Reason": reason, "OwnerKind": selection["OwnerKind"],
        "Owner": selection["Owner"], "ChildKind": selection["ChildKind"],
        "ChildName": selection["Child"], "Already": False, "Partial": False,
        "Files": {}, "Expected": {}, "Descriptor": b"", "RelDescriptor": "",
        "Module": None, "RelModule": None, "Register": None,
        "RegisterKind": "CatalogChild", "ExpectedUuid": None, "Warnings": [],
        "ForceWrite": False, "Handler": None, "TemplateType": None,
        "ValidationFiles": [], "ObjectDir": "", "OwnerExpected": b"",
    }


def _settings(cfg_dir, journal):
    import _cfe_transfer_settings as settings_module
    try:
        data = settings_module.read_transfer_settings(cfg_dir, journal=journal)
    except settings_module.SettingsError as exc:
        _fail("%s; nothing was written" % exc)
    return (tuple(data.get("DevPrefix") or ()),
            bool((data.get("own") or {}).get("AddDevObjects", True)))


def _identity(ext_dir, cfg_dir, journal, selection, cfg_props):
    """WAITING/CONFLICT/MANUAL gates common to every child of one owner."""
    owner_kind = selection["OwnerKind"]
    owner_name = selection["Owner"]
    directory = _owner_dir(owner_kind)
    source_rel = "%s/%s.xml" % (directory, owner_name)
    source_bytes = _read(os.path.join(ext_dir, source_rel), journal, ext_dir)
    source_root = flat._parse(source_bytes, source_rel)
    source_element = next((child for child in source_root
                           if isinstance(child.tag, str)), None)
    if source_element is None \
            or etree.QName(source_element.tag).localname != owner_kind:
        _fail("%s is not a %s descriptor" % (source_rel, owner_kind))
    if not md.is_adopted(source_element):
        _fail("%s owner is not borrowed: an own parent object is not handled "
              "by the borrowed child pipeline" % source_rel)
    hits = [obj for obj in (cfg_props or {}).get("Objects") or ()
            if obj["Type"] == owner_kind
            and obj["Name"].lower() == owner_name.lower()]
    if not hits:
        return {"Status": "WAITING",
                "Reason": "missing owner %s.%s" % (owner_kind, owner_name)}
    cfg_name = hits[0]["Name"]
    cfg_rel = "%s/%s.xml" % (directory, cfg_name)
    cfg_path = os.path.join(cfg_dir, cfg_rel)
    # PS 4181-4184: a missing owner file is WAITING even when registration is
    # duplicated; the duplicate check only runs for a readable owner.
    if not os.path.isfile(cfg_path):
        return {"Status": "WAITING",
                "Reason": "missing owner %s.%s" % (owner_kind, owner_name)}
    if len(hits) > 1:
        return {"Status": "CONFLICT",
                "Reason": "duplicate registration of %s.%s"
                % (owner_kind, owner_name)}
    cfg_bytes = _read(cfg_path, journal, cfg_dir)
    cfg_root = flat._parse(cfg_bytes, cfg_rel)
    cfg_element = next((child for child in cfg_root
                        if isinstance(child.tag, str)), None)
    if (cfg_root.get("version") or "") != (source_root.get("version") or ""):
        return {"Status": "MANUAL", "Reason": "metadata dump formats differ"}
    extended = _prop_text(source_element, "ExtendedConfigurationObject")
    if extended is None:
        return {"Status": "MANUAL",
                "Reason": "borrowed owner has no "
                          "ExtendedConfigurationObject"}
    if (cfg_element is None
            or md.local_name(cfg_element.tag) != owner_kind
            or (cfg_element.get("uuid") or "").lower() != extended.lower()):
        return {"Status": "CONFLICT",
                "Reason": "borrowed owner identity does not match %s.%s"
                % (owner_kind, owner_name)}
    return {"SourceRoot": source_root, "SourceBytes": source_bytes,
            "SourceElement": source_element, "CfgRoot": cfg_root,
            "CfgBytes": cfg_bytes, "CfgElement": cfg_element,
            "CfgRel": cfg_rel, "CfgName": cfg_name, "OwnerKind": owner_kind,
            "Owner": owner_name}


def _child_source(ext_dir, journal, owner_kind, owner_name, child_kind,
                  child_name, source_node):
    """Get-CatalogChildDescriptor (PS 4108-4113): inline node IS the descriptor.

    A node with element children supplies uuid/FormType/ObjectBelonging; only a
    scalar registration reads ``Forms/<name>.xml`` for those fields. The payload
    FileSet still requires that separate descriptor file, the body and the
    optional module (PS 3726-3729).
    """
    directory = _owner_dir(owner_kind)
    base = os.path.join(ext_dir, directory, owner_name)
    if any(isinstance(child.tag, str) for child in source_node):
        descriptor = source_node
        descriptor_bytes = etree.tostring(descriptor, xml_declaration=False,
                                          encoding="UTF-8")
    else:
        folder = CHILD_FOLDERS[child_kind]
        descriptor_rel = "%s/%s.xml" % (folder, child_name)
        descriptor_bytes = _read_optional(
            os.path.join(base, folder, child_name + ".xml"), journal, ext_dir)
        if descriptor_bytes is None:
            return {"Status": "MANUAL", "Reason": "missing source descriptor"}
        descriptor_root = flat._parse(descriptor_bytes, descriptor_rel)
        descriptor = next((child for child in descriptor_root
                           if isinstance(child.tag, str)), None)
    if descriptor is None \
            or etree.QName(descriptor.tag).localname != child_kind:
        return {"Status": "MANUAL", "Reason": "missing source descriptor"}
    if md.is_adopted(descriptor):
        # PS Initialize-CatalogChildren skips an adopted child; an EXPLICIT
        # selection is refused by the accepted port contract instead of silently
        # planning nothing.
        return {"Status": "MANUAL",
                "Reason": "adopted child is not an own child of the owner"}
    if not descriptor.get("uuid"):
        return {"Status": "MANUAL", "Reason": "source descriptor has no UUID"}
    if child_kind == "Form":
        if (_prop_text(descriptor, "FormType") or "") == "Ordinary":
            return {"Status": "MANUAL", "Reason": "ordinary forms are not "
                                                  "supported"}
        body_bytes = _read(os.path.join(base, "Forms", child_name, "Ext",
                                        "Form.xml"), journal, ext_dir)
        if _base_form_present(body_bytes):
            return {"Status": "MANUAL",
                    "Reason": "form body contains a borrowed BaseForm"}
        module_bytes = _read_optional(
            os.path.join(base, "Forms", child_name, "Ext", "Form",
                         "Module.bsl"), journal, ext_dir)
        return {"Descriptor": descriptor_bytes, "Uuid": descriptor.get("uuid"),
                "Body": body_bytes, "Module": module_bytes}
    if child_kind == "Template":
        template_type = (_prop_text(descriptor, "TemplateType") or "").strip()
        if not template_type:
            return {"Status": "MANUAL",
                    "Reason": "template descriptor has no TemplateType"}
        if owner_kind == "Catalog" and template_type != "SpreadsheetDocument":
            # PS 3737: a Catalog file set accepts only SpreadsheetDocument templates.
            return {"Status": "MANUAL",
                    "Reason": "unsupported or missing template %s"
                              % child_name}
        payload_name = children.TEMPLATE_PAYLOAD.get(template_type)
        if payload_name is None:
            return {"Status": "MANUAL",
                    "Reason": "unsupported template type %s" % template_type}
        payload = _read_optional(
            os.path.join(base, "Templates", child_name, "Ext", payload_name),
            journal, ext_dir)
        if payload is None:
            return {"Status": "MANUAL",
                    "Reason": "missing template payload: %s" % payload_name}
        return {"Descriptor": descriptor_bytes, "Uuid": descriptor.get("uuid"),
                "Body": payload, "Module": None, "TemplateType": template_type}
    if child_kind == "Command":
        module_bytes = _read_optional(
            os.path.join(base, "Commands", child_name, "Ext",
                         "CommandModule.bsl"), journal, ext_dir)
        if module_bytes is None:
            return {"Status": "MANUAL",
                    "Reason": "missing command module"}
        return {"Descriptor": descriptor_bytes, "Uuid": descriptor.get("uuid"),
                "Body": module_bytes, "Module": None}
    return {"Status": "MANUAL", "Reason": "unsupported child kind %s"
                                          % child_kind}


def _child_descriptor(node, dest_dir, journal, cfg_dir):
    """Get-CatalogChildDescriptor: inline registry node IS the descriptor."""
    if node is not None and any(isinstance(child.tag, str) for child in node):
        return node
    name = children._child_name(node) if node is not None else ""
    if not name:
        return None
    path = os.path.join(dest_dir, "Forms", name + ".xml")
    if not os.path.isfile(path):
        return None
    data = _read(path, journal, cfg_dir)
    root = flat._parse(data, "child descriptor")
    return next((child for child in root if isinstance(child.tag, str)), None)


def _unregistered_uuid(cfg_dir, journal, dest_dir, uuid, folder="Forms"):
    forms_dir = os.path.join(dest_dir, folder)
    if not os.path.isdir(forms_dir):
        return None
    for item in sorted(os.listdir(forms_dir)):
        full = os.path.join(forms_dir, item)
        if os.path.isdir(full):
            continue
        root = flat._parse(_read(full, journal, cfg_dir), "child file")
        element = next((child for child in root
                        if isinstance(child.tag, str)), None)
        if element is not None and (element.get("uuid") or "").lower() \
                == uuid.lower():
            return item
    return None


def build_entries(ext_dir, cfg_dir, name_filter, journal=None, cfg_props=None,
                  ext_props=None, prefix=None, maps=None, callbacks=None):
    """Plan every selected ``Owner.Child`` id; returns plan entries."""
    selections = parse_selections(name_filter)
    if not selections:
        return []
    import _cfe_transfer_form_diff as form_diff
    if ext_props is None:
        ext_props = md.md_props_root(ext_dir, journal, ext_dir)
    if cfg_props is None:
        cfg_props = md.md_props_root(cfg_dir, journal, cfg_dir)
    prefix = (ext_props or {}).get("Prefix", "") if prefix is None else prefix
    maps = dict(maps or {})
    for key, value in (callbacks or {}).items():
        maps.setdefault(key, value)
    cfg_uuid = md.config_uuid_from_bytes(
        _read(os.path.join(cfg_dir, "Configuration.xml"), journal, cfg_dir))
    dev_prefixes, add_dev = _settings(cfg_dir, journal)
    grouped = {}
    order = []
    for selection in selections:
        key = (selection["OwnerKind"], selection["Owner"])
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(selection)
    entries = []
    for owner_kind, owner_name in order:
        group = grouped[(owner_kind, owner_name)]
        identity = _identity(ext_dir, cfg_dir, journal, group[0], cfg_props)
        if identity.get("Status"):
            for selection in group:
                entries.append(_status_entry(selection, identity["Status"],
                                             identity["Reason"]))
            continue
        directory = _owner_dir(owner_kind)
        cfg_name = identity["CfgName"]
        dest_dir = os.path.join(cfg_dir, directory, cfg_name)
        object_dir = "%s/%s" % (directory, cfg_name)
        cfg_container = _container(identity["CfgElement"])
        owner_tree = None
        new_files = {}
        new_targets = []
        planned_uuids = set()
        planned_targets = set()
        for selection in group:
            child_name = selection["Child"]
            child_kind = selection["ChildKind"]
            folder = CHILD_FOLDERS[child_kind]
            cfg_nodes = _nodes(cfg_container, child_kind)
            cfg_names = [children._child_name(node) for node in cfg_nodes]
            if child_name not in [children._child_name(node)
                                  for node in _nodes(
                                      _container(identity["SourceElement"]),
                                      child_kind)]:
                entries.append(_status_entry(
                    selection, "MANUAL", "%s has no %s child %s"
                    % (identity["CfgRel"], child_kind, child_name)))
                continue
            source_node = next(node for node in _nodes(
                _container(identity["SourceElement"]), child_kind)
                if children._child_name(node) == child_name)
            source = _child_source(ext_dir, journal, owner_kind, owner_name,
                                   child_kind, child_name, source_node)
            if source.get("Status") == "SKIP":
                continue
            if source.get("Status"):
                entries.append(_status_entry(selection, source["Status"],
                                             source.get("Reason")))
                continue
            uuid = md.metadata_transfer_uuid(child_kind, source["Uuid"],
                                             cfg_uuid)
            identified = []
            for node in cfg_nodes:
                element = _child_descriptor(node, dest_dir, journal, cfg_dir)
                if element is not None and (element.get("uuid") or "").lower() \
                        == uuid.lower():
                    identified.append(children._child_name(node))
            if len(identified) > 1:
                entries.append(_status_entry(
                    selection, "CONFLICT", "duplicate %s UUID %s"
                    % (child_kind, uuid)))
                continue
            candidates = identified[:1] or form_diff.find_names_in(
                cfg_names, child_name, prefix, dev_prefixes)
            matches = []
            incomplete = []
            failed = False
            child_context = (_alias_context(identity, source["Body"], maps)
                             if child_kind == "Form" else None)
            for candidate in candidates:
                planned = _project(ext_dir, cfg_dir, journal, owner_kind,
                                   owner_name, child_name, candidate, prefix,
                                   maps, cfg_uuid, source["Body"], source_node,
                                   child_context=child_context,
                                   child_kind=child_kind)
                if planned is None:
                    entries.append(_status_entry(
                        selection, "MANUAL", "missing source descriptor"))
                    failed = True
                    break
                files = planned["Files"]
                missing, changed = [], []
                for rel, data in sorted(files.items()):
                    path = os.path.join(dest_dir, *rel.split("/"))
                    if os.path.isdir(path):
                        # PS 4230: an existing directory is a changed payload, not
                        # a missing one.
                        changed.append(rel)
                        continue
                    if not os.path.isfile(path):
                        missing.append(rel)
                        continue
                    if not children.equal_form_file(
                            rel, _read(path, journal, cfg_dir), data, rel):
                        changed.append(rel)
                current = next((node for node in cfg_nodes
                                if children._child_name(node) == candidate),
                               None)
                planned_node = planned["Node"]
                has_element = (any(isinstance(child.tag, str)
                                   for child in planned_node)
                               or (current is not None
                                   and any(isinstance(child.tag, str)
                                           for child in current)))
                registry_differs = has_element and _child_key(current) != \
                    _child_key(planned_node)
                if changed or registry_differs:
                    if identified:
                        entries.append(_status_entry(
                            selection, "CONFLICT",
                            "existing %s differs: %s"
                            % (child_kind, ", ".join(changed) or "descriptor")))
                        failed = True
                        break
                    continue
                if not identified and missing:
                    incomplete.append(candidate)
                    continue
                matches.append({"Name": candidate, "Files": files,
                                "Missing": missing})
            if failed:
                continue
            if len(matches) > 1:
                entries.append(_status_entry(
                    selection, "MANUAL",
                    "multiple matching children in configuration"))
                continue
            if not matches and incomplete:
                entries.append(_status_entry(
                    selection, "MANUAL",
                    "incomplete matching child without a confirmed UUID: %s"
                    % ", ".join(incomplete)))
                continue
            if matches:
                match = matches[0]
                planned = match["Files"]
                expected = {}
                for rel, data in sorted(planned.items()):
                    full = "%s/%s" % (object_dir, rel)
                    if rel in match["Missing"]:
                        # Absent payload is recorded as None: the commit may only
                        # add it, never rewrite an existing file.
                        expected[full] = None
                    else:
                        expected[full] = _read(
                            os.path.join(dest_dir, *rel.split("/")),
                            journal, cfg_dir)
                descriptor_path = os.path.join(
                    dest_dir, folder, match["Name"] + ".xml")
                descriptor_bytes = (_read(descriptor_path, journal, cfg_dir)
                                    if os.path.isfile(descriptor_path)
                                    else b"")
                entry = _status_entry(
                    selection,
                    "TRANSFERRED" if not match["Missing"]
                    else "NOT_TRANSFERRED",
                    "existing %s %s" % (child_kind, match["Name"]))
                entry.update({
                    "Target": match["Name"],
                    "ObjectDir": object_dir,
                    "Descriptor": descriptor_bytes,
                    "RelDescriptor": ("%s/%s/%s.xml"
                                      % (object_dir, folder, match["Name"]))
                    if descriptor_bytes else "",
                    "Files": {rel: planned[rel] for rel in match["Missing"]},
                    "Expected": expected,
                    "Already": not match["Missing"],
                    "OwnerExpected": identity["CfgBytes"],
                    "OwnerFile": None,
                })
                entries.append(entry)
                continue
            # New child: name policy, taken set, unregistered UUID conflict.
            taken = {name.lower() for name in cfg_names} | planned_targets
            child_dir = os.path.join(dest_dir, folder)
            if os.path.isdir(child_dir):
                for item in sorted(os.listdir(child_dir)):
                    full = os.path.join(child_dir, item)
                    taken.add((item if os.path.isdir(full)
                               else os.path.splitext(item)[0]).lower())
            clash = _unregistered_uuid(cfg_dir, journal, dest_dir, uuid,
                                       folder)
            if clash:
                entries.append(_status_entry(
                    selection, "CONFLICT",
                    "unregistered %s UUID %s" % (child_kind, uuid)))
                continue
            if uuid.lower() in planned_uuids:
                entries.append(_status_entry(
                    selection, "CONFLICT",
                    "duplicate Form UUID %s" % uuid))
                continue
            choice = form_diff.get_target_name(child_name, prefix, taken,
                                               add_dev, dev_prefixes)
            if choice.get("Taken"):
                entries.append(_status_entry(
                    selection, "CONFLICT", "name taken in configuration (%s)"
                    % choice.get("Note")))
                continue
            target = choice["Name"]
            planned = _project(ext_dir, cfg_dir, journal, owner_kind,
                               owner_name, child_name, target, prefix, maps,
                               cfg_uuid, source["Body"], source_node,
                               child_context=child_context,
                               child_kind=child_kind)
            if planned is None:
                entries.append(_status_entry(
                    selection, "MANUAL", "missing source descriptor"))
                continue
            if owner_tree is None:
                owner_tree = etree.fromstring(identity["CfgBytes"])
            tree_container = _container(next(
                child for child in owner_tree if isinstance(child.tag, str)))
            if tree_container is None:
                owner_element = next(child for child in owner_tree
                                     if isinstance(child.tag, str))
                tree_container = etree.SubElement(
                    owner_element, "{%s}ChildObjects" % md.MD_NS)
            _insert_child(tree_container, child_kind, target, owner_kind,
                          planned["Node"])
            planned_uuids.add(uuid.lower())
            planned_targets.add(target.lower())
            new_files.update(planned["Files"])
            new_targets.append(target)
        if new_targets:
            entries.append({
                **_status_entry(group[0], "NOT_TRANSFERRED",
                                "new child %s" % ", ".join(new_targets)),
                "Name": "%s.%s" % (owner_kind, owner_name),
                "Target": new_targets[0],
                "ObjectDir": object_dir,
                "Descriptor": new_files.get(
                    "%s/%s.xml" % (CHILD_FOLDERS[group[0]["ChildKind"]],
                                   new_targets[0]), b""),
                "RelDescriptor": (
                    "%s/%s/%s.xml" % (object_dir,
                                      CHILD_FOLDERS[group[0]["ChildKind"]],
                                      new_targets[0])
                    if "%s/%s.xml" % (CHILD_FOLDERS[group[0]["ChildKind"]],
                                      new_targets[0]) in new_files else ""),
                "Files": {rel: data for rel, data in new_files.items()
                          if rel != "%s/%s.xml"
                          % (CHILD_FOLDERS[group[0]["ChildKind"]],
                             new_targets[0])},
                "Expected": {identity["CfgRel"]: identity["CfgBytes"]},
                "OwnerExpected": identity["CfgBytes"],
                "OwnerFile": {
                    "Rel": identity["CfgRel"],
                    "Data": etree.tostring(owner_tree, xml_declaration=False,
                                           encoding="UTF-8"),
                    "Before": identity["CfgBytes"],
                },
            })
    return entries


def apply_status_failures(entries):
    """Surface MANUAL/WAITING/CONFLICT instead of dropping them (PS statuses)."""
    problems = [entry for entry in entries
                if entry.get("Status") in ("MANUAL", "WAITING", "CONFLICT")]
    if not problems:
        return
    parts = ["%s: %s: %s" % (entry["Name"], entry["Status"], entry["Reason"])
             for entry in problems]
    _fail("; ".join(parts))
