#!/usr/bin/env python3
# cfe-transfer — own structured payload/plan for Report and DataProcessor.
#
# Canonical PS: Get-StructuredTransferPlan (5048-5210), Get-RootMetadataProjection
# (4747-4910), Compare-CatalogChildren (4976-5015). The bounded slice covers the
# descriptor, the optional Object/Manager modules, the declared Form, Template and
# Command children, and inline Attribute/TabularSection children. Help, Predefined,
# Content, RecordSet and Flowchart files are not part of this canonical file set.

import hashlib
import os
import re

from lxml import etree

import _cfe_transfer_children as children
import _cfe_transfer_flat as flat
import _cfe_transfer_form_bsl as form_bsl
import _cfe_transfer_md as md

KINDS = {
    "Report": {"Dir": "Reports",
               "Pattern": r"Report(?:Object|Manager|TabularSectionRow|"
                          r"TabularSection)?"},
    "DataProcessor": {"Dir": "DataProcessors",
                      "Pattern": r"DataProcessor(?:Object|Manager|"
                                 r"TabularSectionRow|TabularSection)?"},
    # Convert-CatalogXml 3813.
    "Document": {"Dir": "Documents",
                 "Pattern": r"Document(?:Ref|Object|Manager|Selection|List|"
                            r"TabularSectionRow|TabularSection)?"},
    # Convert-CatalogXml 3811: ExchangePlan shares the RoutePointRef suffix.
    "ExchangePlan": {"Dir": "ExchangePlans",
                     "Pattern": r"ExchangePlan(?:Ref|Object|Manager|"
                                r"Selection|List|TabularSectionRow|"
                                r"TabularSection|RoutePointRef)?"},
    # Convert-CatalogXml: the characteristic kind also answers to Characteristic;
    # the calculation-type kind also answers to the Base/Displacing/Leading
    # prefixes of its tabular sections.
    "ChartOfCharacteristicTypes": {
        "Dir": "ChartsOfCharacteristicTypes",
        "Pattern": r"(?:Characteristic|ChartOfCharacteristicTypes(?:Ref|"
                   r"Object|Manager|Selection|List|TabularSectionRow|"
                   r"TabularSection)?)"},
    "ChartOfAccounts": {
        "Dir": "ChartsOfAccounts",
        "Pattern": r"ChartOfAccounts(?:Ref|Object|Manager|Selection|List|"
                   r"TabularSectionRow|TabularSection|ExtDimensionTypesRow|"
                   r"ExtDimensionTypes)?"},
    "ChartOfCalculationTypes": {
        "Dir": "ChartsOfCalculationTypes",
        "Pattern": r"(?:ChartOfCalculationTypes(?:Ref|Object|Manager|"
                   r"Selection|List|TabularSectionRow|TabularSection)?|"
                   r"(?:Base|Displacing|Leading)CalculationTypes(?:Row)?)"},
    # Convert-CatalogXml 3809/3814: the register kinds share the record family;
    # a calculation register also answers to RecalculationsManager.
    "InformationRegister": {
        "Dir": "InformationRegisters",
        "Pattern": r"InformationRegister(?:Manager|RecordSet|RecordManager|"
                   r"RecordKey|Record|Selection|List)?"},
    "AccumulationRegister": {
        "Dir": "AccumulationRegisters",
        "Pattern": r"AccumulationRegister(?:Manager|RecordSet|RecordManager|"
                   r"RecordKey|Record|Selection|List)?"},
    "AccountingRegister": {
        "Dir": "AccountingRegisters",
        "Pattern": r"AccountingRegister(?:Manager|RecordSet|RecordManager|"
                   r"RecordKey|Record|Selection|List|ExtDimensions)?"},
    "CalculationRegister": {
        "Dir": "CalculationRegisters",
        "Pattern": r"(?:CalculationRegister(?:Manager|RecordSet|"
                   r"RecordManager|RecordKey|Record|Selection|List)?|"
                   r"RecalculationsManager)"},
    # Convert-CatalogXml 3811: the process pair shares the RoutePointRef suffix.
    "BusinessProcess": {"Dir": "BusinessProcesses",
                        "Pattern": r"BusinessProcess(?:Ref|Object|Manager|"
                                   r"Selection|List|TabularSectionRow|"
                                   r"TabularSection|RoutePointRef)?"},
    "Task": {"Dir": "Tasks",
             "Pattern": r"Task(?:Ref|Object|Manager|Selection|List|"
                        r"TabularSectionRow|TabularSection|RoutePointRef)?"},
}
PROCESS_KINDS = ("BusinessProcess", "Task")
FLOWCHART_REL = "Ext/Flowchart.xml"
SCHEME_NS = "http://v8.1c.ru/8.3/xcf/scheme"
REGISTER_KINDS = ("InformationRegister", "AccumulationRegister",
                  "AccountingRegister", "CalculationRegister")
REGISTER_EXTRA_MODULE = "Ext/RecordSetModule.bsl"
CONTENT_NS = "http://v8.1c.ru/8.3/xcf/extrnprops"
PREDEFINED_NS = "http://v8.1c.ru/8.3/xcf/predef"
HELP_NS = "http://v8.1c.ru/8.3/xcf/extrnprops"
CONTENT_KINDS = ("ExchangePlan",)
def modules_for(kind):
    """Get-CatalogFileSet: the register kinds also take a RecordSet module."""
    if kind in REGISTER_KINDS:
        return MODULES + (REGISTER_EXTRA_MODULE,)
    return MODULES


# Get-CatalogFileSet: Ext/Help.xml belongs to $script:extendedTransferKinds, so
# ChartOfCharacteristicTypes has none; the accounting and calculation registers
# are extended kinds and do have Help.
HELP_KINDS = ("ExchangePlan", "ChartOfAccounts", "ChartOfCalculationTypes",
              "AccountingRegister", "CalculationRegister",
              "BusinessProcess", "Task")
# $script:predefinedKinds: Ext/Predefined.xml for the charts (Catalog is flat).
PREDEFINED_KINDS = ("ChartOfCharacteristicTypes", "ChartOfAccounts",
                    "ChartOfCalculationTypes")
PREDEFINED_REL = "Ext/Predefined.xml"
# Get-StructuredTransferPlan $stored: the chart kinds carry predefined data.
STORED_TEXT = {
    "Document": "documents, tabular sections and register movements",
    "ExchangePlan": "exchange nodes and exchange state",
    "ChartOfCharacteristicTypes": "characteristic kinds and data",
    "ChartOfAccounts": "accounts, subaccounts and balances",
    "ChartOfCalculationTypes": "calculation types and their data",
    "InformationRegister": "register records",
    "AccumulationRegister": "register records",
    "AccountingRegister": "register records",
    "CalculationRegister": "register records",
    "BusinessProcess": "business process instances",
    "Task": "tasks and task execution state",
}
MODULES = ("Ext/ObjectModule.bsl", "Ext/ManagerModule.bsl")
# $script:rootSlotPath (PS 3425), evaluated over md:Properties.
_SLOT = re.compile(r"^((Default|Auxiliary).*Form|MainDataCompositionSchema)$")


class StructuredRefusal(Exception):
    pass


def refuse(reason):
    raise StructuredRefusal(reason)


def _local(node):
    return etree.QName(node.tag).localname


def _parse(data, label):
    try:
        return flat._parse(data, label)
    except flat.FlatRefusal as exc:
        refuse(str(exc))


def _read(path, journal, root):
    if journal is not None:
        import _cfe_transfer_bsl_context as bsl_context
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
        try:
            return journal.read_bytes(
                bsl_context._safe_path(root, *rel.split(os.sep)))
        except (bsl_context.ContextError, OSError) as exc:
            refuse("source cannot be read: %s" % exc)
    with open(path, "rb") as handle:
        return handle.read()


def _node_key(node, shallow=False):
    """Get-CatalogNodeKey: uuid/xr ids ignored, canonical CatalogNodeKey order.

    The full form is the write-side canonical helper (RegisterRecords sorting and
    the FillValue nil normalisation); the shallow form (a TabularSection without
    its ChildObjects) has no such branches.
    """
    if shallow:
        import _cfe_transfer_enum as enum_module
        return enum_module.node_key(node, shallow=True)
    from _cfe_transfer_write import _catalog_key_data
    return _catalog_key_data(
        etree.tostring(node, xml_declaration=False, encoding="UTF-8"))


def _element(root):
    return next((child for child in root if isinstance(child.tag, str)), None)


def _properties(element):
    return md.md_props(element)


def _slot_nodes(element):
    props = _properties(element)
    if props is None:
        return []
    return [node for node in props if isinstance(node.tag, str)
            and _SLOT.match(_local(node))]


def _properties_key(element, ignore_characteristic_type=False):
    """Get-CatalogNodeKey over md:Properties with the form slots ignored.

    ``IgnoreCharacteristicType`` drops ``md:Properties/md:Type`` so a chart's
    characteristic type is compared by the canonical type model instead of text.
    """
    props = _properties(element)
    if props is None:
        return ""
    copy = etree.fromstring(etree.tostring(props))
    for node in list(copy):
        if not isinstance(node.tag, str):
            continue
        if _SLOT.match(_local(node)) or (ignore_characteristic_type
                                         and _local(node) == "Type"):
            copy.remove(node)
    return _node_key(copy)


def _element_key(element, ignore_characteristic_type=False):
    """Get-CatalogNodeKey with ``-IgnoreCharacteristicType`` applied."""
    if not ignore_characteristic_type:
        return _node_key(element)
    copy = etree.fromstring(etree.tostring(element))
    props = _properties(copy)
    if props is not None:
        for node in list(props):
            if isinstance(node.tag, str) and _local(node) == "Type":
                props.remove(node)
    return _node_key(copy)


def _type_model_equal(planned_element, current_element):
    """Test-MdTypeModelEqual over md:Properties/md:Type (chart kinds)."""
    import _cfe_transfer_bsl_context as bsl_context
    planned = md.md_prop(_properties(planned_element), "Type")
    current = md.md_prop(_properties(current_element), "Type")
    return bsl_context.test_type_model_equal(
        bsl_context.md_type_model(planned, ""),
        bsl_context.md_type_model(current, ""))


def _child_container(element):
    return flat._md_exact_child(element, "ChildObjects")


def _assign_text(node, value):
    """XmlElement.InnerText = value: children and their tails are replaced."""
    for child in list(node):
        node.remove(child)
    node.text = value


def _inventory(kind, ext_dir, name, root, journal):
    """Allowed source files, bounded by the declared children.

    The set is intentionally broader than one TemplateType payload and allows a
    Command sidecar next to an inline node; the canonical strict scanners run
    downstream (project_templates picks the payload from the declared
    TemplateType, project_commands rejects a sidecar for an inline node and
    requires it for a name-only node) and refuse such files before any write.
    """
    directory = KINDS[kind]["Dir"]
    base = os.path.join(ext_dir, directory, name)
    allowed = set(modules_for(kind))
    element = _element(root)
    container = _child_container(element)
    if container is not None:
        for node in container:
            if not isinstance(node.tag, str):
                continue
            tag, child = _local(node), children._child_name(node)
            if tag == "Form":
                allowed.update({"Forms/%s.xml" % child,
                                "Forms/%s/Ext/Form.xml" % child,
                                "Forms/%s/Ext/Form/Module.bsl" % child})
            elif tag == "Template":
                allowed.add("Templates/%s.xml" % child)
                for payload_name in children.TEMPLATE_PAYLOAD.values():
                    allowed.add("Templates/%s/Ext/%s" % (child, payload_name))
            elif tag == "Command":
                allowed.update({"Commands/%s.xml" % child,
                                "Commands/%s/Ext/CommandModule.bsl" % child})
            elif tag in ("Attribute", "TabularSection"):
                continue
            elif tag in ("Dimension", "Resource") and kind in REGISTER_KINDS:
                continue
            elif tag == "Recalculation" and kind == "CalculationRegister":
                continue
            elif tag == "AddressingAttribute" and kind == "Task":
                continue
            elif tag in ("AccountingFlag", "ExtDimensionAccountingFlag") \
                    and kind == "ChartOfAccounts":
                # Inline children with a FillValue; no payload files.
                continue
            else:
                refuse("unsupported %s child %s" % (kind, tag))
    if kind in CONTENT_KINDS:
        allowed.add("Ext/Content.xml")
    if kind in HELP_KINDS:
        allowed.add("Ext/Help.xml")
    if kind in PREDEFINED_KINDS:
        allowed.add(PREDEFINED_REL)
    if kind == "BusinessProcess":
        allowed.add(FLOWCHART_REL)
    result = {}
    if os.path.isdir(base):
        for walk_root, dirs, files in os.walk(base):
            dirs.sort()
            for filename in sorted(files):
                full = os.path.join(walk_root, filename)
                rel = os.path.relpath(full, base).replace(os.sep, "/")
                if kind in HELP_KINDS and rel.startswith("Ext/Help/") \
                        and rel.endswith(".html"):
                    result[rel] = _read(full, journal, ext_dir)
                    continue
                if rel not in allowed:
                    refuse("unsupported object file %s" % rel)
                result[rel] = _read(full, journal, ext_dir)
    return result


def _unordered_metadata_key(data):
    """Get-UnorderedMetadataXmlKey (PS 4943-4955).

    The root identity is NamespaceURI, LocalName and the version attribute; the
    element children are compared as ordinal-sorted canonical keys, each key
    extended with the InnerText of every descendant ``condition`` leaf.
    """
    root = _parse(data, "external metadata")
    parts = []
    for item in _element_children(root):
        key = _node_canon_ps(item)
        for condition in item.xpath(".//*[local-name()='condition']"):
            key += "\x00" + "".join(condition.itertext())
        parts.append(key)
    parts.sort()
    return "\x01".join([(etree.QName(root).namespace or ""),
                        etree.QName(root).localname,
                        root.get("version") or ""] + parts)


def _file_equal(rel, current, planned, path):
    """Test-CatalogFileEqual: XML key, BSL code key, byte hash otherwise.

    Template payloads are copied byte-exact (canonical Ext/Template.* branch), so
    they are compared by hash and never through the XML key. ExchangePlan
    Ext/Content.xml is compared with the canonical unordered metadata key.
    """
    if rel.startswith("Templates/") and "/Ext/" in rel:
        return hashlib.sha256(current).digest() == hashlib.sha256(
            planned).digest()
    if rel == "Ext/Content.xml":
        return _unordered_metadata_key(current) == \
            _unordered_metadata_key(planned)
    if rel == FLOWCHART_REL:
        return _flowchart_key(_parse(current, rel)) == \
            _flowchart_key(_parse(planned, rel))
    return children.equal_form_file(rel, current, planned, path)


def _schema_slot(root):
    """PS 3759-3763: raw InnerText of md:Properties/MainDataCompositionSchema."""
    schema = ""
    props = _properties(_element(root))
    node = md.md_prop(props, "MainDataCompositionSchema") \
        if props is not None else None
    if node is not None:
        # Raw InnerText, no trim: PS matches the exact ^Report\.<owner>\.Template\.(\w+)$.
        schema = "".join(node.itertext())
    return schema


def _element_children(node):
    return [child for child in node if isinstance(child.tag, str)]


def _validate_content_members(root):
    """PS 4828-4840: member validation on the projected root.

    PowerShell ``@{}`` is case-insensitive, so duplicates compare by casefold;
    InnerText is raw (no trim) and AutoRecord is case-sensitive.
    """
    members = set()
    for item in _element_children(root):
        parts = _element_children(item)
        if (etree.QName(item.tag).localname != "Item"
                or (etree.QName(item.tag).namespace or "") != CONTENT_NS
                or len(parts) != 2
                or etree.QName(parts[0].tag).localname != "Metadata"
                or etree.QName(parts[1].tag).localname != "AutoRecord"
                or any((etree.QName(part.tag).namespace or "") != CONTENT_NS
                       for part in parts)):
            refuse("invalid or duplicate exchange plan member in Ext/Content.xml")
        metadata = parts[0].xpath("string(.)")
        auto = parts[1].xpath("string(.)")
        key = metadata.casefold()
        if (not re.match(r"^\w+\.\w+$", metadata)
                or auto not in ("Allow", "Deny") or key in members):
            refuse("invalid or duplicate exchange plan member in Ext/Content.xml")
        members.add(key)


def _node_canon_ps(node):
    """Get-NodeCanon (PS 2279-2304): attributes ordinal, xmlns/id dropped, tails kept."""
    if not isinstance(node.tag, str):
        text = node.text if node is not None else ""
        return re.sub(r"\s+", " ", text or "").strip()
    attrs = []
    for name, value in node.attrib.items():
        local = etree.QName(name).localname if isinstance(name, str) else ""
        if local in ("xmlns", "id"):
            continue
        attrs.append("%s=%s" % (local, value))
    attrs.sort()
    text = "<%s%s>" % (etree.QName(node.tag).localname,
                       (" " + " ".join(attrs)) if attrs else "")
    if node.text:
        text += re.sub(r"\s+", " ", node.text).strip()
    for child in node:
        if isinstance(child.tag, str):
            text += _node_canon_ps(child)
        else:
            text += re.sub(r"\s+", " ", child.text or "").strip()
        if child.tail:
            text += re.sub(r"\s+", " ", child.tail).strip()
    return text + "</>"


def _project_content(kind, name, target, raw, descriptor_root, journal,
                     source_reference, type_reference, config_uuid):
    """Required Ext/Content.xml: Convert-CatalogXml (4826), then members (4828)."""
    rel = "Ext/Content.xml"
    if rel not in raw:
        refuse("missing object file %s" % rel)
    data = raw[rel]
    root = _parse(data, rel)
    if (etree.QName(root).localname != "ExchangePlanContent"
            or (etree.QName(root).namespace or "") != CONTENT_NS):
        refuse("unsupported external metadata %s" % rel)
    version = descriptor_root.get("version") or ""
    if (root.get("version") or "") != version:
        refuse("unsupported external metadata %s" % rel)
    projected = _parse(data, rel)
    import _cfe_transfer_xdto as xdto
    try:
        xdto._apply_reference(
            projected, name, target, source_reference, type_reference,
            kind=kind, leaf_only=True,
            kind_pattern=KINDS[kind]["Pattern"],
            extra_ref_predicate=lambda node: (
                etree.QName(node.tag).localname == "Metadata"
                and (etree.QName(node.tag).namespace or "") == CONTENT_NS))
    except xdto.XdtoRefusal as exc:
        refuse(str(exc))
    for node in projected.iter():
        if isinstance(node.tag, str) and node.get("uuid"):
            node.set("uuid", md.metadata_transfer_uuid(
                etree.QName(node.tag).localname, node.get("uuid"),
                config_uuid))
    _validate_content_members(projected)
    return etree.tostring(projected, xml_declaration=False, encoding="UTF-8")


# PS 3860-3861: the process pair's strict leaves (LocalName, any namespace).
_PROCESS_STRICT = {
    "BusinessProcess": ("Task", "AddressingAttribute"),
    "Task": ("Addressing", "AddressingDimension", "MainAddressingAttribute",
             "CurrentPerformer"),
}


# PS 3858-3859: register leaves Convert-CatalogXml handles as strict references.
_REGISTER_STRICT = {
    "AccountingRegister": ("ChartOfAccounts", "AccountingFlag",
                           "ExtDimensionAccountingFlag"),
    "CalculationRegister": ("ChartOfCalculationTypes", "Schedule",
                            "ScheduleDate", "ScheduleValue", "ScheduleLink",
                            "LeadingDimension", "Dimension"),
}


# PS 3852-3858: the chart leaves Convert-CatalogXml handles as strict references.
_CHART_STRICT = {
    "ChartOfCharacteristicTypes": {("CharacteristicExtValues", "Properties")},
    "ChartOfAccounts": {("ExtDimensionTypes", "Properties")},
    "ChartOfCalculationTypes": {("Item", "BaseCalculationTypes"),
                                ("Item", "DisplacingCalculationTypes"),
                                ("Item", "LeadingCalculationTypes")},
}


def _chart_strict_nodes(projected_root, kind):
    """The strict chart/register leaves: Convert-CatalogXml resolves each once."""
    names = _REGISTER_STRICT.get(kind) or _PROCESS_STRICT.get(kind)
    strict = _CHART_STRICT.get(kind)
    if names is None and not strict:
        return ()
    element = _element(projected_root)
    if element is None:
        return ()
    nodes = []
    for node in element.iter():
        if not isinstance(node.tag, str):
            continue
        if any(isinstance(child.tag, str) for child in node):
            # //*[not(*)]: a compound leaf is never visited.
            continue
        parent = node.getparent()
        if parent is None:
            continue
        local = _local(node)
        if names is not None:
            if local in names:
                nodes.append(node)
            continue
        if (local, _local(parent)) in strict:
            nodes.append(node)
    return nodes


def _project_chart_references(projected_root, kind, name, target,
                              source_reference, nodes=None):
    """PS 3850-3884 for the chart/register kinds: leaf-only, strict, one resolve."""
    strict = _CHART_STRICT.get(kind)
    if not strict and kind not in _REGISTER_STRICT \
            and kind not in _PROCESS_STRICT:
        return
    self_reference = re.compile(
        r"^(?P<ns>\w+:)?(?P<kind>%s)\.%s(?=\.|$)"
        % (KINDS[kind]["Pattern"], re.escape(name)), re.IGNORECASE)
    if nodes is None:
        nodes = _chart_strict_nodes(projected_root, kind)
    for node in nodes:
        value = node.xpath("string(.)").strip()
        if not value:
            continue
        match = re.match(r"^(\w+)\.\w+(?:\.\w+\.\w+)*$", value)
        if match is None or match.group(1) not in md.CHILD_TYPE_DIR:
            refuse("unsupported metadata reference in %s: %s"
                   % (_local(node), value))
        if self_reference.match(value):
            # The matched kind prefix is preserved: Characteristic.Source ->
            # Characteristic.Target, BaseCalculationTypes.Source ->
            # BaseCalculationTypes.Target (Convert-CatalogXml `$Matches[2]`).
            _assign_text(node, self_reference.sub(
                lambda found: (found.group("ns") or "")
                + found.group("kind") + "." + target, value, count=1))
            continue
        resolved = source_reference(value) if source_reference else None
        if resolved is None:
            refuse("unsupported metadata reference in %s: %s"
                   % (_local(node), value))
        if resolved.get("Status"):
            refuse(resolved.get("Reason") or "unresolved %s" % value)
        _assign_text(node, resolved.get("Value") or value)


FLOW_EMPTY_CHILDREN = ("BackColor", "GridEnabled", "DrawGridMode",
                       "GridHorizontalStep", "GridVerticalStep",
                       "PrintParameters")


def _flowchart_key(root):
    """Get-FlowchartKey (PS 4888-4906): an empty route or the canonical body."""
    local = etree.QName(root).localname
    namespace = etree.QName(root).namespace or ""
    empty_shape = ((local == "Flowchart" and namespace == md.MD_NS)
                   or (local == "GraphicalSchema" and namespace == SCHEME_NS))
    if empty_shape:
        children = [child for child in root if isinstance(child.tag, str)]
        allowed = {name.casefold() for name in FLOW_EMPTY_CHILDREN}
        style_only = not children or all(
            etree.QName(child.tag).localname.casefold() in allowed
            or (etree.QName(child.tag).localname.casefold() == "items"
                and not any(isinstance(item.tag, str) for item in child))
            for child in children)
        if style_only:
            return "empty route %s" % (root.get("version") or "")
    copy = etree.fromstring(etree.tostring(root))
    for node in copy.iter():
        if isinstance(node.tag, str) and node.get("id") is not None:
            node.set("route-point-id", node.get("id"))
    # The Designer writes empty placeholder events for the available handlers:
    # exactly one attribute (@name), no element child and an empty InnerText.
    for event in copy.xpath(
            "//*[local-name()='Events']/*[local-name()='Event' and @name "
            "and count(@*)=1 and not(*)]"):
        if not event.xpath("string(.)").strip():
            event.getparent().remove(event)
    return _node_canon_ps(copy)


def _project_flowchart(kind, name, target, data, descriptor_root, config_uuid,
                       source_reference, type_reference=None,
                       style_reference=None):
    """Ext/Flowchart.xml (PS 4817-4841): MD Flowchart must be empty; else scheme."""
    import _cfe_transfer_xdto as xdto
    root = _parse(data, FLOWCHART_REL)
    local = etree.QName(root).localname
    namespace = etree.QName(root).namespace or ""
    if local == "Flowchart" and namespace == md.MD_NS:
        # PS 4819-4824: only an element-child-free MD Flowchart is accepted;
        # comments and text are fine, an element child (even an empty Items) is not.
        if any(isinstance(child.tag, str) for child in root):
            refuse("unsupported external metadata %s" % FLOWCHART_REL)
    elif not (local == "GraphicalSchema" and namespace == SCHEME_NS):
        refuse("unsupported external metadata %s" % FLOWCHART_REL)
    version = descriptor_root.get("version") or ""
    if (root.get("version") or "") != version:
        refuse("unsupported external metadata %s" % FLOWCHART_REL)
    projected = _parse(etree.tostring(root), FLOWCHART_REL)
    for node in projected.iter():
        if isinstance(node.tag, str) and node.get("uuid"):
            node.set("uuid", md.metadata_transfer_uuid(
                etree.QName(node.tag).localname, node.get("uuid"), config_uuid))
    # PS 3832: the generated-type names and their xr ids are re-keyed too.
    kind_reference = re.compile(
        r"^(?P<ns>\w+:)?(?P<kind>%s)\.%s(?=\.|$)"
        % (KINDS[kind]["Pattern"], re.escape(name)), re.IGNORECASE)
    xr_ns = "http://v8.1c.ru/8.3/xcf/readable"
    for node in projected.iter():
        if not isinstance(node.tag, str):
            continue
        # PS 3832: //xr:GeneratedType and only the direct xr TypeId/ValueId
        # children of that element; a same-named node in another namespace (or a
        # user data TypeId elsewhere) is never rewritten.
        if etree.QName(node.tag).localname != "GeneratedType" \
                or (etree.QName(node.tag).namespace or "") != xr_ns:
            continue
        if node.get("name") is not None:
            node.set("name", kind_reference.sub(
                lambda found: (found.group("ns") or "")
                + found.group("kind") + "." + target,
                node.get("name") or "", count=1))
        for child in node:
            if not isinstance(child.tag, str):
                continue
            local = etree.QName(child.tag).localname
            if local not in ("TypeId", "ValueId") \
                    or (etree.QName(child.tag).namespace or "") != xr_ns:
                continue
            # InnerText.Trim(): children and their tails are replaced.
            _assign_text(child, md.metadata_transfer_uuid(
                local, child.xpath("string(.)").strip(), config_uuid))
    strict_nodes = _chart_strict_nodes(projected, kind)
    try:
        xdto._apply_reference(
            projected, name, target, source_reference, type_reference,
            kind=kind, style_reference=style_reference, leaf_only=True,
            kind_pattern=KINDS[kind]["Pattern"],
            skip_nodes=set(strict_nodes))
    except xdto.XdtoRefusal as exc:
        refuse(str(exc))
    if strict_nodes:
        _project_chart_references(projected, kind, name, target,
                                  source_reference, nodes=strict_nodes)
    _project_addressing_attribute_refs(projected, kind, name, target,
                                       source_reference)
    return etree.tostring(projected, xml_declaration=False, encoding="UTF-8")


ADDRESSING_PATTERN = r"^Task\.\w+\.AddressingAttribute\.\w+$"


def _project_addressing_attribute_refs(root, kind, name, target,
                                       source_reference):
    """PS 3930-3941: AddressingAttribute/@ref in the scheme namespace."""
    if kind != "BusinessProcess":
        return
    self_reference = re.compile(
        r"^(?P<ns>\w+:)?(?P<kind>%s)\.%s(?=\.|$)"
        % (KINDS[kind]["Pattern"], re.escape(name)), re.IGNORECASE)
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        if etree.QName(node.tag).localname != "AddressingAttribute":
            continue
        if (etree.QName(node.tag).namespace or "") != SCHEME_NS:
            continue
        value = node.get("ref")
        if value is None:
            continue
        if not re.match(ADDRESSING_PATTERN, value):
            refuse("unsupported AddressingAttribute reference: %s" % value)
        if self_reference.match(value):
            node.set("ref", self_reference.sub(
                lambda found: (found.group("ns") or "")
                + found.group("kind") + "." + target, value, count=1))
            continue
        resolved = source_reference(value) if source_reference else None
        if resolved is None:
            refuse("unsupported AddressingAttribute reference: %s" % value)
        if resolved.get("Status"):
            refuse(resolved.get("Reason")
                   or "unsupported AddressingAttribute reference: %s" % value)
        node.set("ref", resolved.get("Value") or value)


def _project_predefined_refs(root, kind, name, target, source_reference):
    """PS 3930-3950: the attribute references of Ext/Predefined.xml.

    Only ChartOfAccounts carries them, and only inside the predefined namespace:
    ``Flag/@ref`` names an accounting flag, ``ExtDimensionType/@name`` names a
    characteristic kind. A malformed value is refused, never rewritten.
    """
    if kind != "ChartOfAccounts":
        return
    self_reference = re.compile(
        r"^(?P<ns>\w+:)?(?P<kind>ChartOfAccounts\.)%s(?=\.|$)"
        % re.escape(name), re.IGNORECASE)
    patterns = {"Flag": r"^ChartOfAccounts\.\w+\.(?:AccountingFlag|"
                        r"ExtDimensionAccountingFlag)\.\w+$",
                "ExtDimensionType": r"^ChartOfCharacteristicTypes\.\w+"
                                    r"\.\w+$"}
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        local = _local(node)
        if (etree.QName(node.tag).namespace or "") != PREDEFINED_NS:
            continue
        if local == "Flag":
            attribute = "ref"
        elif local == "ExtDimensionType" and node.get("name") is not None:
            attribute = "name"
        else:
            continue
        value = node.get(attribute)
        if not value:
            continue
        if not re.match(patterns[local], value):
            refuse("unsupported %s reference: %s" % (local, value))
        if self_reference.match(value):
            node.set(attribute, self_reference.sub(
                lambda match: (match.group("ns") or "")
                + "ChartOfAccounts." + target, value, count=1))
            continue
        resolved = source_reference(value) if source_reference else None
        if resolved is None:
            refuse("unsupported %s reference: %s" % (local, value))
        if resolved.get("Status"):
            refuse(resolved.get("Reason")
                   or "unsupported %s reference: %s" % (local, value))
        node.set(attribute, resolved.get("Value") or value)


def _project_predefined(kind, name, target, data, descriptor_root,
                        config_uuid, source_reference, type_reference=None,
                        style_reference=None):
    """Convert-CatalogXml over Ext/Predefined.xml, then Get-PredefinedTree.

    The canonical order is the projection first and validation of the projected
    tree second. The projection is the same generic leaf dispatch as every other
    external XML: uuid re-key, then types (``v8:Type`` of a characteristic item),
    styles, design-time refs and named refs, then the predefined attribute hooks.
    """
    import _cfe_transfer_predefined as predefined
    import _cfe_transfer_xdto as xdto
    projected = _parse(data, PREDEFINED_REL)
    for node in projected.iter():
        if isinstance(node.tag, str) and node.get("uuid"):
            node.set("uuid", md.metadata_transfer_uuid(
                etree.QName(node.tag).localname, node.get("uuid"), config_uuid))
    chart_nodes = _chart_strict_nodes(projected, kind)
    try:
        xdto._apply_reference(
            projected, name, target, source_reference, type_reference,
            kind=kind, style_reference=style_reference, leaf_only=True,
            kind_pattern=KINDS[kind]["Pattern"],
            skip_nodes=set(chart_nodes))
    except xdto.XdtoRefusal as exc:
        refuse(str(exc))
    _project_chart_references(projected, kind, name, target, source_reference,
                              nodes=chart_nodes)
    _project_predefined_refs(projected, kind, name, target, source_reference)
    version = descriptor_root.get("version") or ""
    try:
        predefined.read_predefined_tree(projected, kind, version)
    except predefined.ContextError as exc:
        refuse(str(exc))
    return etree.tostring(projected, xml_declaration=False, encoding="UTF-8")


def _project_document_references(projected_root, source_reference):
    """PS 3850-3884: strict Document leaf dispatch, validation before resolution."""
    element = _element(projected_root)
    if element is None:
        return
    for node in element.iter():
        if not isinstance(node.tag, str):
            continue
        if any(isinstance(child.tag, str) for child in node):
            # Convert-CatalogXml walks //*[not(*)]: a compound leaf is untouched.
            continue
        local = _local(node)
        parent = node.getparent()
        parent_local = _local(parent) if parent is not None else ""
        strict = ((local == "Item"
                   and parent_local in ("RegisterRecords", "BasedOn"))
                  or (local == "Numerator" and parent_local == "Properties"))
        if not strict:
            continue
        value = node.xpath("string(.)").strip()
        if not value:
            continue
        # PS 3850-3852: the generic strict format is checked before resolution.
        match = re.match(r"^(\w+)\.\w+(?:\.\w+\.\w+)*$", value)
        if match is None or match.group(1) not in md.CHILD_TYPE_DIR:
            refuse("unsupported metadata reference in %s: %s" % (local, value))
        # PS 3884: Document-specific patterns, LocalName-only, before resolution.
        if local == "Numerator":
            if not re.match(r"^DocumentNumerator\.\w+$", value):
                refuse("invalid document reference: %s" % value)
        elif parent_local == "RegisterRecords":
            if not re.match(
                    r"^(Information|Accumulation|Accounting|"
                    r"Calculation)Register\.\w+$", value):
                refuse("invalid document reference: %s" % value)
        resolved = source_reference(value) if source_reference else None
        if resolved is None:
            refuse("unsupported metadata reference in %s: %s" % (local, value))
        if resolved.get("Status"):
            refuse(resolved.get("Reason") or "unresolved %s" % value)
        target = resolved.get("Value") or ""
        if target:
            for child in list(node):
                node.remove(child)
            node.text = target


def payload(ext_dir, kind, name, target, prefix, pools, cfg_dir, registry_uuid,
            journal=None, maps=None, common_module_ref=None, style_reference=None,
            source_reference=None, type_reference=None, global_call_ref=None,
            cfg_version=None, movements_ref=None):
    directory = KINDS[kind]["Dir"]
    base = os.path.join(ext_dir, directory, name)
    descriptor = _read(base + ".xml", journal, ext_dir)
    if descriptor is None:
        refuse("missing descriptor %s/%s.xml" % (directory, name))
    root = _parse(descriptor, "%s descriptor" % kind)
    element = _element(root)
    if element is None or _local(element) != kind or not element.get("uuid"):
        refuse("unsupported %s descriptor" % kind)
    if cfg_version and (root.get("version") or "") != cfg_version:
        refuse("metadata dump formats differ")
    raw = _inventory(kind, ext_dir, name, root, journal)
    files = {rel: data for rel, data in raw.items()
             if not rel.startswith(("Forms/", "Templates/", "Commands/"))
             and rel not in MODULES and rel != PREDEFINED_REL}
    forms = children.project_children(
        ext_dir, directory, name, kind, target, prefix, root, registry_uuid,
        pools, cfg_dir, journal, maps or {}, common_module_ref=common_module_ref,
        style_reference=style_reference, global_call_ref=global_call_ref,
        source_reference=source_reference, type_reference=type_reference)
    templates, manifest = children.project_templates(
        ext_dir, directory, name, kind, target, prefix, root, registry_uuid,
        pools, cfg_dir, journal, maps or {}, common_module_ref=common_module_ref,
        style_reference=style_reference, source_reference=source_reference,
        type_reference=type_reference)
    commands = children.project_commands(
        ext_dir, directory, name, kind, target, prefix, root, registry_uuid,
        pools, cfg_dir, journal, maps or {}, common_module_ref=common_module_ref,
        style_reference=style_reference, source_reference=source_reference,
        type_reference=type_reference, global_call_ref=global_call_ref)
    files.update(forms)
    files.update(templates)
    files.update(commands)
    # PS 3759-3763: only an exact own-template assignment is checked; an empty
    # slot and a foreign owner/reference stay for the reference walk, they are
    # not a "every Report needs an SKD" rule.
    schema = _schema_slot(root)
    match = re.match(r"^Report\.%s\.Template\.(\w+)$" % re.escape(name),
                     schema, re.IGNORECASE) if schema else None
    if match is not None and manifest.get(
            "Templates/%s/Ext/Template.xml" % match.group(1)) != "skd":
        refuse("missing data composition schema %s" % schema)
    # Convert-CatalogXml with descriptor=true selects md:Properties/md:Name and
    # removes md:ObjectBelonging/md:ExtendedConfigurationObject only: both are
    # namespace-exact.
    projected_bytes = flat._project_root(root, kind, name, target,
                                         registry_uuid, identity_md_only=True,
                                         namespace_exact=True)
    projected = _parse(projected_bytes, "%s projection" % kind)
    import _cfe_transfer_xdto as xdto
    chart_nodes = _chart_strict_nodes(projected, kind)
    try:
        xdto._apply_reference(
            projected, name, target, source_reference, type_reference,
            kind=kind, style_reference=style_reference, leaf_only=True,
            kind_pattern=KINDS[kind]["Pattern"],
            skip_nodes=set(chart_nodes))
    except xdto.XdtoRefusal as exc:
        refuse(str(exc))
    if kind in CONTENT_KINDS:
        content = _project_content(kind, name, target, raw, root, journal,
                                   source_reference, type_reference,
                                   registry_uuid)
        files["Ext/Content.xml"] = content
    if kind in HELP_KINDS:
        if "Ext/Help.xml" not in raw and journal is not None:
            # Record the absence: an optional Help descriptor that appears after
            # planning must fail the final verification, not slip in.
            _read(os.path.join(base, "Ext", "Help.xml"), journal, ext_dir)
        help_files = children.project_help(
            ext_dir, directory, name, kind, target, registry_uuid, journal,
            raw, source_reference=source_reference,
            type_reference=type_reference)
        files.update(help_files)
    if kind in PREDEFINED_KINDS and PREDEFINED_REL not in raw \
            and journal is not None:
        _read(os.path.join(base, "Ext", "Predefined.xml"), journal, ext_dir)
    if kind == "BusinessProcess":
        if FLOWCHART_REL not in raw:
            refuse("missing object file %s" % FLOWCHART_REL)
        files[FLOWCHART_REL] = _project_flowchart(
            kind, name, target, raw[FLOWCHART_REL], root, registry_uuid,
            source_reference, type_reference=type_reference,
            style_reference=style_reference)
    if kind in PREDEFINED_KINDS and PREDEFINED_REL in raw:
        files[PREDEFINED_REL] = _project_predefined(
            kind, name, target, raw[PREDEFINED_REL], root, registry_uuid,
            source_reference, type_reference=type_reference,
            style_reference=style_reference)
    if kind == "Document":
        _project_document_references(projected, source_reference)
    if kind in _CHART_STRICT or kind in _REGISTER_STRICT \
            or kind in _PROCESS_STRICT:
        _project_chart_references(projected, kind, name, target,
                                  source_reference, nodes=chart_nodes)
    descriptor_bytes = etree.tostring(projected, xml_declaration=False,
                                      encoding="UTF-8")
    for module in modules_for(kind):
        if module not in raw:
            if journal is not None:
                # Record the absence: an optional module that appears after
                # planning must fail the final verification, not slip in.
                _read(os.path.join(base, *module.split("/")), journal, ext_dir)
            continue
        lines = raw[module].decode("utf-8-sig").splitlines()
        import _cfe_transfer_root as root_module
        projected_module = root_module.root_projection(
            lines, prefix, "%s.%s" % (kind, name), target,
            {name.lower(): target}, (maps or {}).get("object_targets"),
            (maps or {}).get("functional_options"),
            (maps or {}).get("enum_values"),
            (maps or {}).get("global_methods"),
            (maps or {}).get("references"), (maps or {}).get("data_aliases"),
            common_module_ref=common_module_ref,
            rename_declarations=False, rename_global_calls=False,
            global_call_ref=global_call_ref, shadow_locals=True,
            movements_ref=(movements_ref
                           if (kind == "Document"
                               and module == "Ext/ObjectModule.bsl")
                           else None))
        if projected_module.get("Issue"):
            refuse("%s: %s" % (module, projected_module["Issue"]))
        if projected_module["Lines"] != lines:
            # Read-BslFile/Write-BslFile: the source BOM, EOL and final newline
            # survive the projection.
            files[module] = form_bsl.BslFile.from_bytes(
                module, raw[module]).render(projected_module["Lines"])
        else:
            files[module] = raw[module]
    return {"Descriptor": descriptor_bytes, "Files": files,
            "TemplateManifest": manifest, "Root": root}


def _compare_children(source, target, merge, relative, blocked=(), owner_kind=None,
                      stored=False, stored_items=None):
    """Compare-CatalogChildren: score, items, blocking file groups and merge.

    ``stored`` mirrors the canonical ``$stored`` switch: a missing inline
    Attribute/TabularSection/Dimension/Resource carries the data warning
    ``"<relative>: <label>"`` that the caller surfaces, never a data write.
    """
    result = {"Score": 0, "Items": [], "Conflicting": set()}
    if source is None:
        return result
    for node in source:
        if not isinstance(node.tag, str):
            continue
        tag, name = _local(node), children._child_name(node)
        label = "%s %s" % (tag, name)
        key = "%s.%s" % (tag, name)
        if key in blocked:
            result["Items"].append({"Status": "CONFLICT",
                                    "Text": "%s — related child files differ"
                                            % label})
            continue
        existing = []
        if target is not None:
            existing = [item for item in target
                        if isinstance(item.tag, str) and _local(item) == tag
                        and children._child_name(item).lower() == name.lower()]
        if not existing:
            store = ("%s: %s" % (relative, label)
                     if stored and tag in ("Attribute", "TabularSection",
                                           "Dimension", "Resource")
                     else None)
            result["Items"].append({"Status": "NOT_TRANSFERRED",
                                    "Text": label, "Stored": store})
            if store and stored_items is not None:
                stored_items.append(store)
            if merge and target is not None:
                import _cfe_transfer_child_plan as child_plan
                owner = owner_kind
                if owner is None and target.getparent() is not None:
                    owner = _local(target.getparent())
                child_plan._insert_child(target, tag, name, owner,
                                         registration=node)
            continue
        if len(existing) == 1 and _node_key(node) == _node_key(existing[0]):
            if tag in ("Attribute", "TabularSection"):
                result["Score"] += 1
            result["Items"].append({"Status": "TRANSFERRED", "Text": label})
            continue
        if tag == "TabularSection" and len(existing) == 1 \
                and _node_key(node, shallow=True) \
                == _node_key(existing[0], shallow=True):
            src_columns = _child_container(node)
            dst_columns = _child_container(existing[0])
            if dst_columns is None and src_columns is not None and merge:
                dst_columns = etree.SubElement(existing[0],
                                               "{%s}ChildObjects" % md.MD_NS)
            nested = _compare_children(src_columns, dst_columns, merge,
                                       "%s/%s" % (relative, name),
                                       owner_kind="TabularSection")
            result["Items"].extend(nested["Items"])
            result["Score"] += nested["Score"]
            continue
        result["Items"].append({"Status": "CONFLICT",
                                "Text": "%s — existing child differs" % label})
        if tag in ("Form", "Command", "Template"):
            result["Conflicting"].add(key)
    return result


def _slot_plan(source_element, target_element, blocked):
    """Root form/SKD assignment repair (PS 5162-5173)."""
    items = []
    write_owner = False
    target_props = _properties(target_element)
    for slot in _slot_nodes(source_element):
        name = _local(slot)
        value = "".join(slot.itertext())
        if not value:
            continue
        dest = md.md_prop(target_props, name) if target_props is not None \
            else None
        if dest is None:
            items.append({"Status": "CONFLICT",
                          "Text": "%s — missing assignment property" % name})
            continue
        if "".join(dest.itertext()) == value:
            continue
        local_value = value.split(".")[-1]
        slot_kind = "Template" if name == "MainDataCompositionSchema" \
            else "Form"
        if not "".join(dest.itertext()) \
                and "%s.%s" % (slot_kind, local_value) not in blocked:
            _assign_text(dest, value)
            write_owner = True
            items.append({"Status": "NOT_TRANSFERRED", "Text": name})
        else:
            items.append({"Status": "CONFLICT",
                          "Text": "%s — existing assignment or form differs"
                                  % name})
    return items, write_owner


def _group_of(rel):
    """Compare grouping key: all files of one Form/Template/Command child."""
    parts = rel.split("/")
    if parts[0] == "Ext":
        return ""
    stem = os.path.splitext(parts[1])[0]
    return "%s.%s" % (parts[0].rstrip("s"), stem)


def _merge_predefined(kind, name, cfg_base, cfg_dir, planned_bytes, existing_props,
                      cfg_version, journal):
    """Merge-PredefinedTree into the existing configuration file.

    Returns ``(merged_bytes, added_names, conflict_text)``; ``merged_bytes`` is
    set only when the merge appends items, so an equal file stays untouched.
    """
    import _cfe_transfer_predefined as predefined_module
    path = os.path.join(cfg_base, *PREDEFINED_REL.split("/"))
    if not os.path.isfile(path):
        return None, [], None, None
    before = _read(path, journal, cfg_dir)
    try:
        root = _parse(before, PREDEFINED_REL)
        existing = predefined_module.read_predefined_tree(root, kind, cfg_version)
        source = predefined_module.read_predefined_tree(
            _parse(planned_bytes, PREDEFINED_REL), kind,
            _parse(planned_bytes, PREDEFINED_REL).get("version"))
        merged, added, _matched = predefined_module.merge_transfer(
            root, source, existing, owner_props=existing_props)
    except predefined_module.ContextError as exc:
        return None, [], "%s — %s" % (PREDEFINED_REL, exc), before
    if not added:
        return None, [], None, before
    return (etree.tostring(merged, xml_declaration=False, encoding="UTF-8"),
            added, None, before)


STORED_KINDS = (PREDEFINED_KINDS + REGISTER_KINDS + ("Document", "ExchangePlan"))


def _candidate_match(ext_dir, cfg_dir, kind, name, candidate, payload_data,
                     cfg_base, journal, blocked_extra=(), cfg_version=None,
                     known_uuid=False):
    """One candidate: payload equality, child merge plan and missing files."""
    descriptor_rel = os.path.join(cfg_base + ".xml")
    current_descriptor = _read(descriptor_rel, journal, cfg_dir)
    if current_descriptor is None:
        # A registered name whose descriptor file is absent is a missing
        # descriptor, not a parser input.
        refuse("missing descriptor %s"
               % os.path.relpath(descriptor_rel, cfg_dir).replace(os.sep, "/"))
    current_root = _parse(current_descriptor, "%s cfg descriptor" % kind)
    planned_root = _parse(payload_data["Descriptor"],
                          "%s planned descriptor" % kind)
    current_element = _element(current_root)
    planned_element = _element(planned_root)
    # PS 5077-5082: a chart compares its characteristic type through the
    # canonical type model, never as text.
    chart = kind == "ChartOfCharacteristicTypes"
    props_equal = _properties_key(planned_element, chart) == \
        _properties_key(current_element, chart)
    if props_equal and chart:
        props_equal = _type_model_equal(planned_element, current_element)
    planned_files = payload_data["Files"]
    predefined_write = None
    predefined_merged = False
    predefined_added = []
    predefined_conflict = None
    predefined_before = None
    if PREDEFINED_REL in planned_files and os.path.isfile(
            os.path.join(cfg_base, *PREDEFINED_REL.split("/"))):
        # Merge only into an existing regular file: an absent file is staged as
        # a normal missing write, a directory stays a changed-file conflict.
        predefined_merged = True
        (predefined_write, predefined_added, predefined_conflict,
         predefined_before) = _merge_predefined(kind, name, cfg_base, cfg_dir,
                                                 planned_files[PREDEFINED_REL]
                                                 , _properties(current_element),
                                                 cfg_version, journal)
        if predefined_conflict and (known_uuid or props_equal):
            refuse(predefined_conflict)
    missing = {}
    changed = []
    available = {}
    blocked = set(blocked_extra)
    replaced_by_directory = []
    for rel, data in sorted(planned_files.items()):
        path = os.path.join(cfg_base, *rel.split("/"))
        if os.path.isdir(path):
            # A payload path that is a directory is a changed configuration
            # file, never an absent one: writing "the missing file" would fail
            # or silently diverge, so it is a conflict for a known object.
            replaced_by_directory.append(rel)
            changed.append(rel)
            blocked.add(_group_of(rel))
            continue
        if rel == PREDEFINED_REL and predefined_merged:
            # PS 5104-5108: a clean merge is equal; appended items or a merge
            # reason are a difference, so the sibling files never mask it.
            if predefined_write or predefined_conflict:
                changed.append(rel)
                blocked.add(_group_of(rel))
            continue
        if not os.path.isfile(path):
            missing[rel] = data
            available[rel] = _group_of(rel)
            continue
        if not _file_equal(rel, _read(path, journal, cfg_dir), data, path):
            changed.append(rel)
            blocked.add(_group_of(rel))
    compare = _compare_children(_child_container(planned_element),
                                _child_container(current_element), False,
                                "%s/%s.xml" % (kind, candidate), blocked,
                                stored=kind in STORED_KINDS)
    same_children = not any(item["Status"] in ("NOT_TRANSFERRED", "CONFLICT")
                            for item in compare["Items"])
    # Compare slots on a throw-away copy: _slot_plan assigns InnerText, and the
    # real destination must stay untouched until the merge decides to write.
    compare_element = _parse(etree.tostring(current_root,
                                            xml_declaration=False,
                                            encoding="UTF-8"),
                             "cfg descriptor copy")
    compare_element = _element(compare_element)
    slot_items, _slot_write = _slot_plan(planned_element, compare_element,
                                        set())
    same_slots = not [item for item in slot_items
                      if item["Status"] in ("NOT_TRANSFERRED", "CONFLICT")]
    full = (props_equal and same_children and same_slots and not missing
            and not changed
            and _element_key(planned_element, chart)
            == _element_key(current_element, chart))
    return {"PropsEqual": props_equal, "Full": full, "Missing": missing,
            "Changed": changed, "Blocked": blocked, "Score": compare["Score"],
            "Descriptor": current_descriptor, "Files": planned_files,
            "NotFiles": replaced_by_directory,
            "Chart": chart, "HasPredefined": PREDEFINED_REL in planned_files,
            "PredefinedMerged": predefined_merged,
            "PredefinedWrite": predefined_write,
            "PredefinedAdded": predefined_added,
            "PredefinedConflict": predefined_conflict,
            "PredefinedBefore": predefined_before}


def _write_mode(descriptor_bytes):
    """md:Properties/md:WriteMode InnerText, raw ('' when absent).

    PS 5451-5452 compares the raw InnerText case-insensitively: a padded value is
    not RecorderSubordinate.
    """
    root = _parse(descriptor_bytes, "register descriptor")
    props = _properties(_element(root))
    node = md.md_prop(props, "WriteMode") if props is not None else None
    return node.xpath("string(.)") if node is not None else ""


def _finalize(entry, kind, name, registrar_check):
    """Add-RegisterRegistrarCheck: canonical WAITING/MANUAL or the files to stage."""
    if registrar_check is None or kind not in REGISTER_KINDS or entry.get("Already"):
        return entry
    if kind == "InformationRegister" and _write_mode(
            entry["Descriptor"]).casefold() != "recordersubordinate":
        # An independent information register has no registrar dependency.
        return entry
    result = registrar_check(kind, name, entry["Target"])
    if result is None:
        return entry
    if result.get("Status"):
        refuse(result.get("Reason") or "%s.%s has no registrar"
               % (kind, entry["Target"]))
    if result.get("ValidationFiles"):
        entry["ValidationFiles"] = result["ValidationFiles"]
    return entry


def plan_entry(ext_dir, cfg_dir, kind, name, target, candidates, known_uuid,
               prefix, pools, registry_uuid, journal, maps=None,
               common_module_ref=None, style_reference=None,
               source_reference=None, type_reference=None,
               global_call_ref=None, cfg_version=None, movements_ref=None,
               registrar_check=None):
    directory = KINDS[kind]["Dir"]

    def build(target_name):
        return payload(ext_dir, kind, name, target_name, prefix, pools,
                       cfg_dir, registry_uuid, journal=journal, maps=maps,
                       common_module_ref=common_module_ref,
                       style_reference=style_reference,
                       source_reference=source_reference,
                       type_reference=type_reference,
                       global_call_ref=global_call_ref,
                       cfg_version=cfg_version, movements_ref=movements_ref)

    if not candidates:
        payload_data = build(target)
        object_dir = "%s/%s" % (directory, target)
        stored = STORED_TEXT.get(kind)
        entry_warnings = []
        if stored:
            text = "%s.%s -> %s.%s — %s" % (kind, name, kind, target, stored)
            if PREDEFINED_REL in payload_data["Files"]:
                text += " (includes predefined data)"
            entry_warnings.append(text)
        files = dict(payload_data["Files"])
        expected = {"%s/%s" % (object_dir, rel): None for rel in files}
        expected["%s/%s.xml" % (directory, target)] = None
        entry = {
            "Name": name, "Kind": kind, "Target": target,
            "ObjectDir": object_dir, "Expected": expected,
            "Descriptor": payload_data["Descriptor"], "Module": None,
            "Files": files,
            "TemplateManifest": payload_data["TemplateManifest"],
            "RelDescriptor": "%s/%s.xml" % (directory, target),
            "RelModule": None, "Register": target, "RegisterKind": kind,
            "ExpectedUuid": None, "Already": False, "Partial": False,
            "Handler": None, "TemplateType": None, "ValidationFiles": [],
            "Warnings": entry_warnings, "ForceWrite": False,
        }
        return _finalize(entry, kind, name, registrar_check)
    matches = []
    uncertain = []
    for candidate in candidates:
        cfg_base = os.path.join(cfg_dir, directory, candidate)
        payload_data = build(candidate)
        match = _candidate_match(ext_dir, cfg_dir, kind, name, candidate,
                                 payload_data, cfg_base, journal,
                                 cfg_version=cfg_version,
                                 known_uuid=known_uuid)
        if not known_uuid and not match["Full"]:
            # A name-only match never writes a merged payload: an incomplete
            # match is an uncertain object the operator has to check.
            if match["PropsEqual"] or match["Score"]:
                uncertain.append(candidate)
            continue
        matches.append((candidate, payload_data, match))
    # PS 5184-5185: exactly one complete match AND no uncertain candidate; any
    # other non-empty combination is the canonical "check matching objects" MANUAL
    # that lists the matched targets together with the uncertain names.
    if len(matches) == 1 and not uncertain:
        pass
    elif matches or uncertain:
        refuse("check matching %s objects: %s"
               % (kind, ", ".join([item[0] for item in matches] + uncertain)))
    else:
        refuse("check matching %s objects: %s" % (kind, name))
    candidate, payload_data, match = matches[0]
    if match["Full"]:
        # PS with no writes left: the object is already in configuration.
        return _plan_result(
            name, kind, candidate, "%s/%s" % (directory, candidate), match,
            payload_data, {}, [], already=True, StageSiblings=True)
    object_dir = "%s/%s" % (directory, candidate)
    current_root = _parse(match["Descriptor"], "%s cfg descriptor" % kind)
    current_element = _element(current_root)
    planned_root = _parse(payload_data["Descriptor"],
                          "%s planned descriptor" % kind)
    planned_element = _element(planned_root)
    blocked = set(match["Blocked"])
    conflict_items = ["%s — existing file differs" % rel
                      for rel in match["Changed"]
                      if rel != PREDEFINED_REL
                      or not match.get("PredefinedMerged")]
    if match.get("PredefinedConflict"):
        conflict_items.append(match["PredefinedConflict"])
    stored_items = []
    predefined_warnings = []
    if match.get("PredefinedWrite"):
        predefined_warnings.append("predefined items: %s — predefined data"
                                   % ", ".join(match["PredefinedAdded"]))
    if not match["PropsEqual"]:
        if match["HasPredefined"] and (match.get("PredefinedWrite")
                                       or not os.path.isfile(
                                           os.path.join(
                                               cfg_base, *PREDEFINED_REL
                                               .split("/")))):
            # PS 5115-5117: without owner properties the predefined merge has no
            # anchor, so this is a plan-level refusal, not a partial write.
            refuse("%s %s properties differ; cannot merge predefined items"
                   % (kind, candidate))
        # Root properties differ: the owner is not modified at all (no child
        # merge, no slot assignment); the divergence is reported as a plan item.
        return _finalize(_plan_result(
            name, kind, candidate, object_dir, match, payload_data, {},
            ["%s properties differ" % kind], StageSiblings=True,
            warnings_extra=predefined_warnings), kind, name, registrar_check)
    source_container = _child_container(planned_element)
    current_container = _child_container(current_element)
    if source_container is not None and current_container is None \
            and _element_children(source_container):
        # Insert-FormNodeAt $owner $newChildObjects $null: a registered owner
        # without ChildObjects gets the container before any child merge.
        current_container = etree.SubElement(current_element,
                                             "{%s}ChildObjects" % md.MD_NS)
    compare = _compare_children(source_container, current_container, True,
                                "%s/%s.xml" % (directory, candidate), blocked,
                                stored=kind in STORED_KINDS,
                                stored_items=stored_items)
    blocked |= compare["Conflicting"]
    files = {}
    expected = {}
    write_owner = False
    for rel, data in sorted(match["Missing"].items()):
        group = _group_of(rel)
        if group and group in blocked:
            compare["Items"].append(
                {"Status": "CONFLICT",
                 "Text": "%s — related child files differ" % rel})
            continue
        files[rel] = data
        expected["%s/%s" % (object_dir, rel)] = None
        compare["Items"].append({"Status": "NOT_TRANSFERRED", "Text": rel})
    # An inserted file-backed child whose own payload group is blocked must not
    # stay registered: registration without its files is a broken target.
    for item in list(compare["Items"]):
        if item["Status"] != "NOT_TRANSFERRED" or " " not in item["Text"]:
            continue
        tag, child = item["Text"].split(" ", 1)
        if tag not in ("Form", "Template", "Command") \
                or "%s.%s" % (tag, child) not in blocked:
            continue
        for node in list(current_container):
            if isinstance(node.tag, str) and _local(node) == tag \
                    and children._child_name(node).lower() == child.lower():
                current_container.remove(node)
        compare["Items"].remove(item)
        compare["Items"].append(
            {"Status": "CONFLICT",
             "Text": "%s — related child files differ" % item["Text"]})
    if match.get("PredefinedWrite"):
        # The merged file carries its own owner write (PS WriteOwner = $true).
        files[PREDEFINED_REL] = match["PredefinedWrite"]
        # The merge read the file at plan time: the write is the only expected
        # change, so the verification compares against the pre-merge bytes.
        expected["%s/%s" % (object_dir, PREDEFINED_REL)] = \
            match.get("PredefinedBefore")
        write_owner = True
    slot_items, slot_write = _slot_plan(planned_element, current_element,
                                        blocked)
    compare["Items"].extend(slot_items)
    write_owner = write_owner or slot_write or bool(
        [item for item in compare["Items"]
         if item["Status"] == "NOT_TRANSFERRED" and item["Text"] not in files])
    conflict_items.extend(item["Text"] for item in compare["Items"]
                          if item["Status"] == "CONFLICT")
    if not write_owner and not files:
        # Nothing non-conflicting is left: keep a conflict plan item and do not
        # touch the owner (a Partial entry writes no descriptor and no file).
        return _finalize(_plan_result(
            name, kind, candidate, object_dir, match, payload_data, {},
            conflict_items or ["existing %s is already in configuration" % kind],
            StageSiblings=True, warnings_extra=predefined_warnings),
            kind, name, registrar_check)
    return _finalize(_plan_result(
        name, kind, candidate, object_dir, match, payload_data, files,
        conflict_items, payload=expected, descriptor_root=current_root,
        descriptor_changed=write_owner, StageSiblings=True,
        warnings_extra=predefined_warnings), kind, name, registrar_check)


def _plan_result(name, kind, candidate, object_dir, match, payload_data,
                 files, conflicts, payload=None, descriptor_root=None,
                 descriptor_changed=False, StageSiblings=False,
                 already=False, warnings_extra=()):
    """Plan entry: non-conflicting writes; every conflict is a reported item."""
    directory = KINDS[kind]["Dir"]
    expected = dict(payload or {})
    warnings = ["CONFLICT: %s — left unchanged" % text for text in conflicts]
    warnings.extend(warnings_extra)
    if already:
        return {
            "Name": name, "Kind": kind, "Target": candidate,
            "ObjectDir": object_dir,
            "Expected": {"%s/%s.xml" % (directory, candidate):
                         match["Descriptor"]},
            "Descriptor": match["Descriptor"], "Module": None, "Files": {},
            "TemplateManifest": payload_data["TemplateManifest"],
            "RelDescriptor": "%s/%s.xml" % (directory, candidate),
            "RelModule": None, "Register": candidate, "RegisterKind": kind,
            "ExpectedUuid": None, "Already": True, "Partial": False,
            "Handler": None, "TemplateType": None, "ValidationFiles": [],
            "Warnings": [], "ForceWrite": False,
            "StageSiblings": StageSiblings,
        }
    if descriptor_changed and descriptor_root is not None:
        descriptor_bytes = etree.tostring(descriptor_root,
                                          xml_declaration=False,
                                          encoding="UTF-8")
        expected["%s/%s.xml" % (directory, candidate)] = match["Descriptor"]
        return {
            "Name": name, "Kind": kind, "Target": candidate,
            "ObjectDir": object_dir, "Expected": expected,
            "Descriptor": descriptor_bytes, "Module": None, "Files": files,
            "TemplateManifest": payload_data["TemplateManifest"],
            "RelDescriptor": "%s/%s.xml" % (directory, candidate),
            "RelModule": None, "Register": candidate, "RegisterKind": kind,
            "ExpectedUuid": None, "Already": False, "Partial": False,
            "Handler": None, "TemplateType": None, "ValidationFiles": [],
            "Warnings": warnings, "ForceWrite": False,
            "StageSiblings": StageSiblings,
        }
    # The owner descriptor is untouched: only the missing payload files are
    # written, so Partial keeps the descriptor out of the commit.
    expected["%s/%s.xml" % (directory, candidate)] = match["Descriptor"]
    return {
        "Name": name, "Kind": kind, "Target": candidate,
        "ObjectDir": object_dir, "Expected": expected,
        "Descriptor": match["Descriptor"], "Module": None, "Files": files,
        "TemplateManifest": payload_data["TemplateManifest"],
        "RelDescriptor": "%s/%s.xml" % (directory, candidate),
        "RelModule": None, "Register": candidate, "RegisterKind": kind,
        "ExpectedUuid": None, "Already": False, "Partial": True,
        "Handler": None, "TemplateType": None, "ValidationFiles": [],
        "Warnings": warnings, "ForceWrite": False,
        "StageSiblings": StageSiblings,
    }
