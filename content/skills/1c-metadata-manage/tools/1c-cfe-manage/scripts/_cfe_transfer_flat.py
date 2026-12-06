#!/usr/bin/env python3
# cfe-transfer (S5a vertical Python port) — own flat metadata kinds.
# Flat kinds combine a projected descriptor with a closed payload set:
# CommonPicture carries Ext/Picture.xml plus one binary, StyleItem is
# descriptor-only. Every source file is read before any mutation.
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.

import os
import re
import stat

from lxml import etree

import _cfe_transfer_md as md

EXTPROPS_NS = "http://v8.1c.ru/8.3/xcf/extrnprops"
READABLE_NS = "http://v8.1c.ru/8.3/xcf/readable"

KINDS = {"CommonPicture": "CommonPictures", "StyleItem": "StyleItems",
         "Bot": "Bots", "WSReference": "WSReferences",
         "Sequence": "Sequences", "WebService": "WebServices",
         "HTTPService": "HTTPServices", "CommonForm": "CommonForms",
         "Style": "Styles", "SettingsStorage": "SettingsStorages",
         "FilterCriterion": "FilterCriteria",
         "DocumentJournal": "DocumentJournals",
         "ScheduledJob": "ScheduledJobs",
         "EventSubscription": "EventSubscriptions",
         "DefinedType": "DefinedTypes",
         "SessionParameter": "SessionParameters",
         "FunctionalOptionsParameter": "FunctionalOptionsParameters",
         "FunctionalOption": "FunctionalOptions",
         "Constant": "Constants",
         "DocumentNumerator": "DocumentNumerators",
         "CommandGroup": "CommandGroups", "PaletteColor": "PaletteColors",
         "Role": "Roles", "Subsystem": "Subsystems",
         "ExternalDataSource": "ExternalDataSources",
         "IntegrationService": "IntegrationServices"}
PICTURE_XML = "Ext/Picture.xml"
PICTURE_RE = re.compile(r"^Ext/Picture(?:\.xml|/Picture\.[A-Za-z0-9]+)$")
SCHEDULE_XML = "Ext/Schedule.xml"
SCHEDULE_RE = re.compile(r"^Ext/Schedule\.xml$")
STYLE_REF_RE = re.compile(r"^(style|palette):(\w+)$", re.IGNORECASE)
BOT_MODULE = "Ext/Module.bsl"
WSDL_NS = "http://schemas.xmlsoap.org/wsdl/"
XSD_NS = "http://www.w3.org/2001/XMLSchema"
WS_DEFINITION = "Ext/WSDefinition.xml"
WS_FILES_RE = re.compile(r"^Ext/(?:WSDefinition\.xml|[1-9][0-9]*\.xsd)$")
WS_LOCATION_RE = re.compile(r"^file://([1-9][0-9]*\.xsd)$")
SEQUENCE_MODULE = "Ext/RecordSetModule.bsl"
SEQUENCE_MODULE_RE = re.compile(r"^Ext/RecordSetModule\.bsl$")
SEQUENCE_CHILD_NAME = re.compile(r"^\w+$")
WEB_MODULE = "Ext/Module.bsl"
WEB_MODULE_RE = re.compile(r"^Ext/Module\.bsl$")
WEB_CHILD_NAME = re.compile(r"^\w+$")
WEB_STRICT_REF = re.compile(r"^(\w+)\.\w+(?:\.\w+\.\w+)*$")
# PS childTypeDirMap is a case-insensitive hashtable.
KIND_DIRS_LOWER = {kind.lower(): kind for kind in md.CHILD_TYPE_DIR}
HTTP_CHILD_NAME = re.compile(r"^\w+$")
CF_BODY = "Ext/Form.xml"
CF_MODULE = "Ext/Form/Module.bsl"
CF_HELP = "Ext/Help.xml"
CF_FILES_RE = re.compile(r"^Ext/(?:Form\.xml|Form/Module\.bsl|Help\.xml|"
                         r"Help/[^/]+\.html)$")
CF_HELP_PAGE = re.compile(r"^[\w-]+$")
STYLE_FILES_RE = re.compile(r"^Ext/Style\.xml$")
STYLE_BODY = "Ext/Style.xml"
STYLE_NS = "http://v8.1c.ru/8.3/xcf/extrnprops"
JOURNAL_FILES_RE = re.compile(
    r"^(Forms/[^/]+\.xml|Forms/[^/]+/Ext/Form\.xml|"
    r"Forms/[^/]+/Ext/Form/Module\.bsl|Templates/[^/]+\.xml|"
    r"Templates/[^/]+/Ext/Template\.(xml|txt|bin)|Commands/[^/]+\.xml|"
    r"Commands/[^/]+/Ext/CommandModule\.bsl|Ext/ManagerModule\.bsl|"
    r"Ext/Help\.xml|Ext/Help/[^/]+\.html)$")
FILTER_FILES_RE = re.compile(
    r"^(Forms/[^/]+\.xml|Forms/[^/]+/Ext/Form\.xml|"
    r"Forms/[^/]+/Ext/Form/Module\.bsl|Commands/[^/]+\.xml|"
    r"Commands/[^/]+/Ext/CommandModule\.bsl|Ext/ManagerModule\.bsl)$")
SETTINGS_FILES_RE = re.compile(
    r"^(Forms/[^/]+\.xml|Forms/[^/]+/Ext/Form\.xml|"
    r"Forms/[^/]+/Ext/Form/Module\.bsl|Templates/[^/]+\.xml|"
    r"Templates/[^/]+/Ext/Template\.(xml|txt|bin)|Ext/ManagerModule\.bsl)$")
LOGFORM_NS = "http://v8.1c.ru/8.3/xcf/logform"
HELP_NS = "http://v8.1c.ru/8.3/xcf/extrnprops"
BOT_MODULE_RE = re.compile(r"^Ext/Module\.bsl$")
STYLE_ALIAS_KINDS = {"style": "StyleItem", "palette": "PaletteColor"}


class FlatRefusal(Exception):
    """A flat object cannot be transferred as planned."""


def refuse(message):
    raise FlatRefusal(message)


def _safe_path(root, *parts):
    import _cfe_transfer_bsl_context as bsl_context
    try:
        return bsl_context._safe_path(root, *parts)
    except (bsl_context.ContextError, OSError) as exc:
        refuse("flat source path is unsafe: %s" % exc)


def _read(path, journal=None, root=None, required=True):
    if journal is not None:
        import _cfe_transfer_bsl_context as bsl_context
        if root is None:
            refuse("flat source root is required: %s" % path)
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
        safe = _safe_path(root, *rel.split(os.sep))
        try:
            data = journal.read_bytes(safe)
        except (bsl_context.ContextError, OSError) as exc:
            refuse("flat source cannot be read: %s" % exc)
        if data is None and required:
            refuse("flat source is missing: %s" % path)
        return data
    if os.path.islink(path):
        refuse("flat source is a symbolic link: %s" % path)
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError as exc:
        if required:
            refuse("flat source cannot be read: %s (%s)" % (path, exc))
        return None


def _flat_parser():
    """The project's secure parser: no entity expansion, no DTD, no network."""
    import _cfe_transfer_bsl_context as bsl_context
    return bsl_context._xml_parser()


def _parse(data, label):
    try:
        root = etree.fromstring(data, _flat_parser())
    except Exception as exc:  # noqa: BLE001
        refuse("%s cannot be parsed: %s" % (label, exc))
    info = root.getroottree().docinfo
    if info.doctype or info.internalDTD is not None:
        refuse("%s declares a DTD; refusing a non-canonical dump" % label)
    return root


def _inventory(kind, base, ext_dir, journal, allow=None):
    """Files of the object directory; ``allow`` None refuses every file before reading."""
    if not os.path.isdir(base):
        if os.path.lexists(base):
            refuse("%s source path is not a directory: %s" % (kind, base))
        return {}

    def onerror(exc):
        refuse("%s source tree cannot be read: %s" % (kind, exc))

    files = {}
    for root_dir, dirs, names in os.walk(base, followlinks=False,
                                         onerror=onerror):
        for directory in dirs:
            full = os.path.join(root_dir, directory)
            if os.path.islink(full):
                refuse("%s source entry is a symbolic link: %s" % (kind, full))
        for filename in names:
            full = os.path.join(root_dir, filename)
            try:
                info = os.lstat(full)
            except OSError as exc:
                refuse("%s source cannot be inspected: %s (%s)"
                       % (kind, full, exc))
            if stat.S_ISLNK(info.st_mode):
                refuse("%s source entry is a symbolic link: %s" % (kind, full))
            if not stat.S_ISREG(info.st_mode):
                refuse("%s source entry is not a regular file: %s" % (kind, full))
            rel = os.path.relpath(full, base).replace(os.sep, "/")
            if allow is None or not allow.match(rel):
                refuse("unsupported %s file %s" % (kind, rel))
            files[rel] = _read(full, journal, ext_dir, required=True)
    return files


def _decode_picture(picture, descriptor):
    """ExtPicture validation: exact structure, version and the payload file name."""
    root = _parse(picture, "common picture Ext/Picture.xml")
    if root.tag != "{%s}ExtPicture" % EXTPROPS_NS:
        refuse("unsupported common picture Ext/Picture.xml")
    pictures = [child for child in root
                if isinstance(child.tag, str)
                and child.tag == "{%s}Picture" % EXTPROPS_NS]
    if len(pictures) != 1:
        refuse("unsupported common picture Ext/Picture.xml")
    abs_nodes = [child for child in pictures[0]
                 if isinstance(child.tag, str)
                 and child.tag == "{%s}Abs" % READABLE_NS]
    if len(abs_nodes) != 1:
        refuse("unsupported common picture Ext/Picture.xml")
    abs_node = abs_nodes[0]
    # Canonical PS reads InnerText verbatim: any child node (nested element,
    # comment or PI) can make .text a prefix of the real value, so every child
    # is refused. That is stricter than PS for a benign comment-only Abs.
    if len(abs_node) > 0:
        refuse("unsupported common picture Ext/Picture.xml")
    payload = abs_node.text or ""
    if not payload or payload != payload.strip():
        refuse("unsupported common picture Ext/Picture.xml")
    if "/" in payload or "\\" in payload or payload in (".", ".."):
        refuse("unsupported common picture Ext/Picture.xml")
    if (root.get("version") or "") != (descriptor.get("version") or ""):
        refuse("unsupported common picture Ext/Picture.xml")
    return payload


def _project_style_refs(root, kind, name, style_reference,
                        strict_compound=True):
    """Convert-CatalogXml rewrites style:/palette: leaves of the own descriptor.

    ``style_reference`` answers ``(kind, name) -> None | {Target} | {Reason}``:
    ``None`` means the referenced object is not part of the extension, so the
    value is left untouched. Without a callback every reference is refused.
    ``strict_compound`` keeps the conservative refusal of every compound leaf;
    a descriptor-only kind (Catalog) passes ``False`` so unrelated structured
    values survive, while a compound value that spells a style reference is
    still refused instead of being flattened.
    """
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        lowered = etree.QName(node.tag).localname.casefold()
        if lowered != "value" and not lowered.endswith(
                ("color", "font", "border")):
            continue
        if len(node):
            if strict_compound:
                refuse("unsupported style reference in %s %s" % (kind, name))
            inner = "".join(node.itertext()).strip()
            if STYLE_REF_RE.match(inner):
                refuse("unsupported compound style value in %s %s: %s"
                       % (kind, name, inner))
            continue
        text = (node.text or "").strip()
        match = STYLE_REF_RE.match(text)
        if match is None:
            continue
        if style_reference is None:
            refuse("unsupported style reference in %s %s: %s"
                   % (kind, name, text))
        alias, referenced = match.group(1), match.group(2)
        resolved = style_reference(STYLE_ALIAS_KINDS[alias.casefold()], referenced)
        if resolved is None:
            continue
        if resolved.get("Reason"):
            refuse(resolved["Reason"])
        node.text = "%s:%s" % (alias, resolved["Target"])


def _validate_schedule(descriptor_root, data):
    """Get-ScheduleFile guard: JobSchedule in the extrnprops namespace, same dump."""
    parsed = _parse(data, "scheduled job schedule")
    tag = etree.QName(parsed)
    if tag.localname != "JobSchedule" or tag.namespace != EXTPROPS_NS \
            or (parsed.get("version") or "") != (descriptor_root.get("version") or ""):
        refuse("unsupported scheduled job schedule %s" % SCHEDULE_XML)
    schedules = [child for child in parsed if isinstance(child.tag, str)
                 and etree.QName(child.tag).localname == "Schedule"
                 and etree.QName(child.tag).namespace == EXTPROPS_NS]
    if len(schedules) != 1:
        refuse("unsupported scheduled job schedule %s" % SCHEDULE_XML)


HANDLER_PROPS = {"ScheduledJob": "MethodName", "EventSubscription": "Handler"}
TYPE_NAMESPACES = ("http://v8.1c.ru/8.1/data/core",
                   "http://v8.1c.ru/8.1/data/enterprise/current-config")


def _handler_node(descriptor_root, kind="ScheduledJob"):
    element = next((child for child in descriptor_root
                    if isinstance(child.tag, str)), None)
    properties = md.md_props(element) if element is not None else None
    prop = HANDLER_PROPS[kind]
    node = md.md_prop(properties, prop) if properties is not None else None
    if node is None:
        refuse("%s descriptor has no %s" % (kind, prop))
    return node


def _type_nodes(descriptor_root):
    """Type/TypeSet values of Properties/Type (DefinedType, Convert-CatalogXml)."""
    element = next((child for child in descriptor_root
                    if isinstance(child.tag, str)), None)
    properties = md.md_props(element) if element is not None else None
    container = (md.md_prop(properties, "Type")
                 if properties is not None else None)
    if container is None:
        return []
    return [leaf for leaf in container.iter()
            if isinstance(leaf.tag, str)
            and etree.QName(leaf.tag).localname in ("Type", "TypeSet")
            and (etree.QName(leaf.tag).namespace or "") in TYPE_NAMESPACES]


USE_REF_RE = re.compile(r"^(\w+)\.\w+(?:\.\w+\.\w+)*$")
CONSTANT_MODULES = ("Ext/ManagerModule.bsl", "Ext/ValueManagerModule.bsl")
CONSTANT_MODULE_RE = re.compile(
    r"^Ext/(?:ManagerModule|ValueManagerModule)\.bsl$")
_MD_NS = "http://v8.1c.ru/8.3/MDClasses"
_XR_NS = "http://v8.1c.ru/8.3/xcf/readable"
_XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
_V8_NS = ("http://v8.1c.ru/8.1/data/core",
          "http://v8.1c.ru/8.1/data/enterprise/current-config")
_STYLE_VALUE_RE = re.compile(r"^(style|palette):(\w+)$")
# Convert-CatalogXml isRef names (generic reference properties)
_REF_NAMES_RE = re.compile(
    r"^(?:Default|Auxiliary)[A-Za-z]*Form$|^(?:ChoiceForm|Owners|Group|Ref|"
    r"DataPath|MainDataCompositionSchema|VariantsStorage|SettingsStorage)$")


def _local(node):
    return etree.QName(node.tag).localname if isinstance(node.tag, str) else ""


def _ns(node):
    return etree.QName(node.tag).namespace or "" if isinstance(node.tag, str) else ""


def _parent_is_properties(node):
    parent = node.getparent()
    return parent is not None and isinstance(parent.tag, str) \
        and _local(parent) == "Properties" and _ns(parent) == _MD_NS


def _ancestor_choice_link(node):
    parent = node.getparent()
    while parent is not None:
        if isinstance(parent.tag, str) and _local(parent) in (
                "ChoiceParameterLinks", "LinkByType") \
                and _ns(parent) == _MD_NS:
            return True
        parent = parent.getparent()
    return False


def _design_ref(node):
    declared = node.get("{%s}type" % _XSI_NS)
    if not declared or ":" not in declared:
        return False
    prefix, local = declared.split(":", 1)
    if local not in ("DesignTimeRef", "MDObjectRef"):
        return False
    return (node.nsmap or {}).get(prefix) == _XR_NS


def _flat_reference_leaves(descriptor_root, kind=None):
    """Reference categories Convert-CatalogXml applies, in canonical order.

    ``kind=None`` keeps the legacy Constant rules for the existing callers.
    ``kind="CommonAttribute"`` turns the Constant-only strict rules off (its
    DataPath is a generic reference) and enables the CommonAttribute strict
    rule: a Metadata leaf whose grandparent is Content, whatever its parent
    element is called (canonical tests only the grandparent).
    """
    for node in descriptor_root.iter():
        if not isinstance(node.tag, str):
            continue
        local, namespace = _local(node), _ns(node)
        text = (node.text or "").strip()
        is_type = namespace in _V8_NS and local in ("Type", "TypeSet")
        constant_strict = kind in (None, "Constant")
        strict_form = constant_strict and local in ("DefaultForm",
                                                    "ChoiceForm") \
            and _parent_is_properties(node)
        datapath_strict = constant_strict and local == "DataPath" \
            and _ancestor_choice_link(node)
        metadata_strict = kind == "CommonAttribute" and local == "Metadata" \
            and node.getparent() is not None \
            and node.getparent().getparent() is not None \
            and _local(node.getparent().getparent()) == "Content"
        style = bool(_STYLE_VALUE_RE.match(text)) and (
            local.endswith("Color") or local.endswith("Font")
            or local.endswith("Border") or local == "Value")
        design = _design_ref(node)
        # Convert-CatalogXml: a Field element in the xr namespace is a reference.
        field = local == "Field" and namespace == _XR_NS
        generic = bool(_REF_NAMES_RE.match(local)) or design or field
        if not (is_type or strict_form or datapath_strict or metadata_strict
                or style or generic):
            continue
        if style:
            yield "style", node
        elif is_type:
            yield "type", node
        elif strict_form or datapath_strict or metadata_strict:
            yield "strict", node
        elif design:
            yield "design", node
        else:
            yield "ref", node


def _strict_ref_ok(value):
    """Canonical strict reference: shape plus a literal known child-type kind."""
    match = USE_REF_RE.match(value)
    return bool(match) and match.group(1) in md.CHILD_TYPE_DIR \
        and match.group(1) == md.type_ref_base(match.group(1))


def _functional_option_refs(descriptor_root):
    """Properties/Location and direct Properties/Content/Object reference nodes."""
    element = next((child for child in descriptor_root
                    if isinstance(child.tag, str)), None)
    properties = md.md_props(element) if element is not None else None
    if properties is None:
        return []
    nodes = []
    location = md.md_prop(properties, "Location")
    if location is not None:
        nodes.append(("Location", location))
    content = md.md_prop(properties, "Content")
    if content is not None:
        for child in content:
            if isinstance(child.tag, str) \
                    and etree.QName(child.tag).localname == "Object":
                nodes.append(("Content", child))
    return nodes


def _use_items(descriptor_root):
    """Direct Properties/Use/xr:Item leaves of a FunctionalOptionsParameter."""
    element = next((child for child in descriptor_root
                    if isinstance(child.tag, str)), None)
    properties = md.md_props(element) if element is not None else None
    container = (md.md_prop(properties, "Use")
                 if properties is not None else None)
    if container is None:
        return []
    return [child for child in container
            if isinstance(child.tag, str)
            and etree.QName(child.tag).localname == "Item"]


def _source_nodes(descriptor_root):
    """Type/TypeSet values of an EventSubscription Source (Convert-CatalogXml)."""
    element = next((child for child in descriptor_root
                    if isinstance(child.tag, str)), None)
    properties = md.md_props(element) if element is not None else None
    source = md.md_prop(properties, "Source") if properties is not None else None
    if source is None:
        return []
    return [leaf for leaf in source.iter()
            if isinstance(leaf.tag, str)
            and etree.QName(leaf.tag).localname in ("Type", "TypeSet")
            and (etree.QName(leaf.tag).namespace or "") in TYPE_NAMESPACES]


def _generated_kind_pattern(kind):
    """Convert-CatalogXml kind regex (only the kinds this module projects)."""
    return {"Constant": r"Constant(?:Manager|ValueManager|ValueKey)?",
            "Bot": r"Bot(?:Manager)?",
            "WSReference": r"WSReference(?:Manager)?",
            "Sequence": r"Sequence(?:Manager|RecordSet|RecordManager|"
                        r"RecordKey|Record|Selection|List)?",
            "Enum": r"Enum(?:Ref|Manager|List)?",
            "Catalog": r"Catalog(?:Ref|Object|Manager|Selection|List|"
                       r"TabularSectionRow|TabularSection)?",
            "Report": r"Report(?:Object|Manager|TabularSectionRow|"
                      r"TabularSection)?",
            "DataProcessor": r"DataProcessor(?:Object|Manager|"
                             r"TabularSectionRow|TabularSection)?",
            "Document": r"Document(?:Ref|Object|Manager|Selection|List|"
                        r"TabularSectionRow|TabularSection)?",
            "ExchangePlan": r"ExchangePlan(?:Ref|Object|Manager|Selection|"
                            r"List|TabularSectionRow|TabularSection|"
                            r"RoutePointRef)?",
            "ChartOfCharacteristicTypes": r"(?:Characteristic|"
                                          r"ChartOfCharacteristicTypes(?:"
                                          r"Ref|Object|Manager|Selection|"
                                          r"List|TabularSectionRow|"
                                          r"TabularSection)?)",
            "ChartOfAccounts": r"ChartOfAccounts(?:Ref|Object|Manager|"
                               r"Selection|List|TabularSectionRow|"
                               r"TabularSection|ExtDimensionTypesRow|"
                               r"ExtDimensionTypes)?",
            "ChartOfCalculationTypes": r"(?:ChartOfCalculationTypes(?:Ref|"
                                       r"Object|Manager|Selection|List|"
                                       r"TabularSectionRow|TabularSection)?|"
                                       r"(?:Base|Displacing|Leading)"
                                       r"CalculationTypes(?:Row)?)",
            "InformationRegister": r"InformationRegister(?:Manager|RecordSet|"
                                   r"RecordManager|RecordKey|Record|Selection|"
                                   r"List)?",
            "AccumulationRegister": r"AccumulationRegister(?:Manager|"
                                    r"RecordSet|RecordManager|RecordKey|"
                                    r"Record|Selection|List)?",
            "AccountingRegister": r"AccountingRegister(?:Manager|RecordSet|"
                                  r"RecordManager|RecordKey|Record|Selection|"
                                  r"List|ExtDimensions)?",
            "CalculationRegister": r"(?:CalculationRegister(?:Manager|"
                                   r"RecordSet|RecordManager|RecordKey|"
                                   r"Record|Selection|List)?|"
                                   r"RecalculationsManager)",
            "BusinessProcess": r"BusinessProcess(?:Ref|Object|Manager|"
                               r"Selection|List|TabularSectionRow|"
                               r"TabularSection|RoutePointRef)?",
            "Task": r"Task(?:Ref|Object|Manager|Selection|List|"
                    r"TabularSectionRow|TabularSection|RoutePointRef)?",
            }.get(kind, re.escape(kind))


def _project_root(root, kind, name, target, config_uuid,
                  identity_md_only=False, namespace_exact=False):
    element = next((child for child in root if isinstance(child.tag, str)), None)
    if namespace_exact:
        # Canonical Convert-CatalogXml selects md:Properties/md:Name by the MD
        # namespace (Read-MdObject/SelectSingleNode('md:...')): a foreign
        # Properties block is never renamed, so the projection refuses instead
        # of writing a descriptor the platform would reject.
        props = next((child for child in element
                      if isinstance(child.tag, str)
                      and etree.QName(child.tag).namespace == _MD_NS
                      and etree.QName(child.tag).localname == "Properties"),
                     None) if element is not None else None
        name_node = next((child for child in props
                          if isinstance(child.tag, str)
                          and etree.QName(child.tag).namespace == _MD_NS
                          and etree.QName(child.tag).localname == "Name"),
                         None) if props is not None else None
    else:
        props = md.md_props(element) if element is not None else None
        name_node = md.md_prop(props, "Name") if props is not None else None
    if name_node is None:
        refuse("%s descriptor has no Name" % kind)
    name_node.text = target
    for node in list(root.iter()):
        if not isinstance(node.tag, str):
            continue
        if etree.QName(node.tag).localname not in ("ObjectBelonging",
                                                   "ExtendedConfigurationObject"):
            continue
        if identity_md_only and (etree.QName(node.tag).namespace or "") \
                != _MD_NS:
            continue
        parent = node.getparent()
        if parent is not None:
            parent.remove(node)
    for node in root.iter():
        if not isinstance(node.tag, str) or not node.get("uuid"):
            continue
        node.set("uuid", md.metadata_transfer_uuid(
            etree.QName(node.tag).localname, node.get("uuid"), config_uuid))
    kind_pattern = _generated_kind_pattern(kind)
    self_re = re.compile(
        r"^(?P<ns>\w+:)?(?P<kind>%s\.)%s(?=\.|$)"
        % (kind_pattern, re.escape(name)), re.IGNORECASE)
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        if etree.QName(node.tag).localname != "GeneratedType":
            continue
        generated = node.get("name") or ""
        rewritten = self_re.sub(
            lambda match: (match.group("ns") or "") + match.group("kind") + target,
            generated, count=1)
        if rewritten != generated:
            node.set("name", rewritten)
        for child in node:
            if not isinstance(child.tag, str):
                continue
            local = etree.QName(child.tag).localname
            if local in ("TypeId", "ValueId") and (child.text or "").strip():
                child.text = md.metadata_transfer_uuid(
                    local, child.text.strip(), config_uuid)
    return etree.tostring(root, xml_declaration=False, encoding="UTF-8")


def _project_descriptor(descriptor, name, target, config_uuid,
                        kind="CommonPicture"):
    return _project_root(_parse(descriptor, "%s descriptor" % kind), kind, name,
                         target, config_uuid)


def common_attribute_payload(ext_dir, name, target, config_uuid, cfg_version,
                             journal=None, source_reference=None,
                             type_reference=None):
    """CommonAttribute: descriptor only, no payload files, canonical leaves."""
    directory = "CommonAttributes"
    descriptor_path = os.path.join(ext_dir, directory, name + ".xml")
    _safe_path(ext_dir, directory, name)
    descriptor = _read(descriptor_path, journal, ext_dir, required=True)
    root = _parse(descriptor, "CommonAttribute descriptor")
    element = next((child for child in root if isinstance(child.tag, str)),
                   None)
    if (element is None or etree.QName(element.tag).localname !=\
            "CommonAttribute" or not element.get("uuid")):
        refuse("unsupported CommonAttribute descriptor")
    if (root.get("version") or "") != (cfg_version or ""):
        refuse("metadata dump formats differ")
    for child in element:
        if not isinstance(child.tag, str):
            continue
        if etree.QName(child.tag).localname == "ChildObjects":
            for item in child:
                if isinstance(item.tag, str):
                    refuse("unsupported CommonAttribute child %s"
                           % etree.QName(item.tag).localname)
    base = os.path.join(ext_dir, directory, name)
    files = _inventory("CommonAttribute", base, ext_dir, journal, allow=None)
    descriptor_bytes = _project_root(root, "CommonAttribute", name, target,
                                     config_uuid, identity_md_only=True)
    projected_root = _parse(descriptor_bytes, "CommonAttribute projection")
    for category, node in _flat_reference_leaves(projected_root,
                                                 kind="CommonAttribute"):
        if len(node):
            refuse("unsupported compound reference in CommonAttribute")
        value = (node.text or "").strip()
        if not value:
            continue
        if category == "style":
            refuse("unsupported style reference in CommonAttribute: %s"
                   % value)
        if category == "type":
            if type_reference is None:
                refuse("common attribute type reference requires a resolver")
            resolved = type_reference(value)
        else:
            if category == "strict" and not canonical_strict_ref_ok(value):
                refuse("unsupported metadata reference in %s: %s"
                       % (_local(node), value))
            if source_reference is None:
                refuse("common attribute reference requires a resolver")
            resolved = source_reference(value)
        if resolved.get("Status"):
            refuse(resolved.get("Reason")
                   or "unsupported CommonAttribute reference: %s" % value)
        node.text = resolved["Value"]
    return {"Descriptor": etree.tostring(projected_root, xml_declaration=False,
                                         encoding="UTF-8"),
            "Files": files,
            "Handler": None}


def canonical_strict_ref_ok(value):
    """Convert-CatalogXml strict check: canonical shape + a known literal kind.

    Canonical only asks whether the literal kind is a metadata kind, so this
    does not require the type-ref base to be identical.
    """
    match = USE_REF_RE.match(value)
    return bool(match) and match.group(1) in md.CHILD_TYPE_DIR


def format_rank(version):
    """Get-FormatRank: dump format rank, ``major*100+minor`` (0 when unparsable)."""
    match = re.match(r"^(\d+)\.(\d+)$", version or "")
    if match is None:
        return 0
    return int(match.group(1)) * 100 + int(match.group(2))


def palette_color_payload(ext_dir, name, target, config_uuid, cfg_version,
                          journal=None):
    """PaletteColor: descriptor-only source set, canonical flat projection.

    The canonical ``Get-FlatTransferPlan`` reads the descriptor, rejects any
    child (``Get-ObjectChildOrder`` has no PaletteColor entry) and any file of
    the object folder, then projects the descriptor. Reference leaves are
    applied by the writer through the shared XDTO dispatcher with
    ``kind="PaletteColor"`` and ``leaf_only=True``; this function keeps no
    walker of its own.
    """
    directory = KINDS["PaletteColor"]
    descriptor_path = os.path.join(ext_dir, directory, name + ".xml")
    _safe_path(ext_dir, directory, name)
    descriptor = _read(descriptor_path, journal, ext_dir, required=True)
    root = _parse(descriptor, "PaletteColor descriptor")
    if (root.get("version") or "") != (cfg_version or ""):
        refuse("metadata dump formats differ")
    if format_rank(root.get("version") or "") < 221:
        refuse("palette colors require dump format 2.21 or newer")
    element = next((child for child in root
                    if isinstance(child.tag, str)), None)
    if (element is None
            or etree.QName(element.tag).localname != "PaletteColor"
            or not element.get("uuid")):
        refuse("unsupported PaletteColor descriptor or children")
    children = next((child for child in element
                     if isinstance(child.tag, str)
                     and etree.QName(child.tag).namespace == _MD_NS
                     and etree.QName(child.tag).localname == "ChildObjects"),
                    None)
    if children is not None:
        for child in children:
            if not isinstance(child.tag, str):
                continue
            child_name = md.md_child_name(child)
            if not re.match(r"^\w+$", child_name or ""):
                refuse("invalid PaletteColor child name: %s" % child_name)
            refuse("unsupported PaletteColor child %s"
                   % etree.QName(child.tag).localname)
    base = os.path.join(ext_dir, directory, name)
    files = _inventory("PaletteColor", base, ext_dir, journal, allow=None)
    return {"Descriptor": _project_root(root, "PaletteColor", name, target,
                                        config_uuid, identity_md_only=True,
                                        namespace_exact=True),
            "Files": files}


def bot_payload(descriptor_root, ext_dir, name, target, config_uuid,
                journal=None, source_reference=None, type_reference=None,
                style_reference=None):
    """Descriptor plus the optional Ext/Module.bsl of one Bot.

    Only the md:ChildObjects is meaningful: a foreign one is copied as is,
    an MD child is refused (Get-ObjectChildOrder has no Bot entry). The
    descriptor projection re-keys every @uuid and keeps foreign identity
    markers, then the shared Convert-CatalogXml leafl walk applies references
    (Bot/BotManager self suffix preserved by ``kind_pattern``).
    """
    directory = KINDS["Bot"]
    element = next((child for child in descriptor_root
                    if isinstance(child.tag, str)), None)
    if (element is None or etree.QName(element.tag).localname != "Bot"
            or not element.get("uuid")):
        refuse("unsupported Bot descriptor")
    children = next(
        (child for child in element if isinstance(child.tag, str)
         and etree.QName(child.tag).localname == "ChildObjects"
         and (etree.QName(child.tag).namespace or "") == _MD_NS), None)
    if children is not None and any(isinstance(item.tag, str)
                                    for item in children):
        refuse("unsupported Bot descriptor or children")
    base = os.path.join(ext_dir, directory, name)
    files = _inventory("Bot", base, ext_dir, journal, allow=BOT_MODULE_RE)
    if BOT_MODULE not in files and journal is not None:
        # The optional payload must be recorded as absent, or a module
        # appearing after planning would go unnoticed.
        _read(os.path.join(base, *BOT_MODULE.split("/")), journal, ext_dir,
              required=False)
    projected = _project_root(descriptor_root, "Bot", name, target,
                              config_uuid, identity_md_only=True,
                              namespace_exact=True)
    projected_root = _parse(projected, "Bot projection")
    import _cfe_transfer_xdto as xdto_module
    xdto_module._apply_reference(
        projected_root, name, target, source_reference, type_reference,
        kind="Bot", style_reference=style_reference, leaf_only=True,
        kind_pattern=r"Bot(?:Manager)?")
    return {"Descriptor": etree.tostring(projected_root,
                                         xml_declaration=False,
                                         encoding="UTF-8"),
            "Files": files}


def _ws_locations(root):
    """Canonical WS reference XPath: XS @schemaLocation on any descendant and
    WSDL import/@location on any descendant. ``.//*`` excludes the root element,
    so a root-level schemaLocation attribute is not a reference."""
    for node in root.iter():
        if node is root or not isinstance(node.tag, str):
            continue
        name = etree.QName(node.tag)
        namespace = name.namespace or ""
        if namespace == XSD_NS and node.get("schemaLocation") is not None:
            yield node.get("schemaLocation")
        elif (namespace == WSDL_NS and name.localname == "import"
              and node.get("location") is not None):
            yield node.get("location")


def wsreference_payload(descriptor_root, ext_dir, name, target, config_uuid,
                        journal=None, source_reference=None,
                        type_reference=None, style_reference=None):
    """WSReference descriptor plus its WSDL/XSD payload (closed inventory).

    Required Ext/WSDefinition.xml, only Ext/[1-9][0-9]*.xsd besides it. Every
    file is parsed with the hardened parser (no DTD, no network); the roots are
    checked by namespace; each referenced number must exist and the file count
    must be the referenced set size + 1. Payload files are copied byte-exact.
    """
    directory = KINDS["WSReference"]
    element = next((child for child in descriptor_root
                    if isinstance(child.tag, str)), None)
    if (element is None
            or etree.QName(element.tag).localname != "WSReference"
            or not element.get("uuid")):
        refuse("unsupported WSReference descriptor")
    children = next(
        (child for child in element if isinstance(child.tag, str)
         and etree.QName(child.tag).localname == "ChildObjects"
         and (etree.QName(child.tag).namespace or "") == _MD_NS), None)
    if children is not None and any(isinstance(item.tag, str)
                                    for item in children):
        refuse("unsupported WSReference descriptor or children")
    base = os.path.join(ext_dir, directory, name)
    files = _inventory("WSReference", base, ext_dir, journal,
                       allow=WS_FILES_RE)
    if WS_DEFINITION not in files:
        refuse("missing Ext/WSDefinition.xml")
    schemas = set()
    for rel in sorted(files):
        root = _parse(files[rel], "WSReference %s" % rel)
        namespace = etree.QName(root).namespace or ""
        local = etree.QName(root).localname
        if rel == WS_DEFINITION:
            if local != "definitions" or namespace != WSDL_NS:
                refuse("invalid %s" % rel)
        elif local != "schema" or namespace != XSD_NS:
            refuse("invalid %s" % rel)
        for location in _ws_locations(root):
            match = WS_LOCATION_RE.match(location or "")
            if match is None or ("Ext/%s" % match.group(1)) not in files:
                refuse("unresolved WS schema in %s" % rel)
            schemas.add(match.group(1))
    if len(files) != len(schemas) + 1:
        refuse("unexpected WS schema file")
    projected = _project_root(descriptor_root, "WSReference", name, target,
                              config_uuid, identity_md_only=True,
                              namespace_exact=True)
    projected_root = _parse(projected, "WSReference projection")
    import _cfe_transfer_xdto as xdto_module
    xdto_module._apply_reference(
        projected_root, name, target, source_reference, type_reference,
        kind="WSReference", style_reference=style_reference, leaf_only=True,
        kind_pattern=r"WSReference(?:Manager)?")
    return {"Descriptor": etree.tostring(projected_root,
                                         xml_declaration=False,
                                         encoding="UTF-8"),
            "Files": files}


def _md_exact_child(element, local):
    """First MD-namespace child with this local name (md:<local>)."""
    if element is None:
        return None
    return next((child for child in element if isinstance(child.tag, str)
                 and etree.QName(child.tag).localname == local
                 and (etree.QName(child.tag).namespace or "") == _MD_NS),
                None)


def sequence_payload(descriptor_root, ext_dir, name, target, config_uuid,
                     journal=None, source_reference=None,
                     type_reference=None, style_reference=None):
    r"""Sequence descriptor plus the optional Ext/RecordSetModule.bsl.

    Embedded ``Dimension`` children stay in the descriptor (canonical
    Get-CatalogFileSet order for Sequence is only Dimension and their loop
    falls through to ``continue``); every element child must be a Dimension and
    its name passes the canonical MD-exact name + ``^\w+$`` check. Other element
    child tags are refused; a foreign ``ChildObjects`` block is ignored and only
    the first MD one is read.
    """
    directory = KINDS["Sequence"]
    element = next((child for child in descriptor_root
                    if isinstance(child.tag, str)), None)
    if (element is None or etree.QName(element.tag).localname != "Sequence"
            or not element.get("uuid")):
        refuse("unsupported Sequence descriptor")
    children = _md_exact_child(element, "ChildObjects")
    if children is not None:
        for item in children:
            if not isinstance(item.tag, str):
                continue
            if etree.QName(item.tag).localname != "Dimension":
                refuse("unsupported Sequence child %s"
                       % etree.QName(item.tag).localname)
            properties = _md_exact_child(item, "Properties")
            name_node = _md_exact_child(properties, "Name")
            child_name = ((name_node.text or "").strip()
                          if name_node is not None
                          else "".join(item.itertext()).strip())
            if not SEQUENCE_CHILD_NAME.match(child_name):
                refuse("invalid Sequence child name: %s" % child_name)
    base = os.path.join(ext_dir, directory, name)
    files = _inventory("Sequence", base, ext_dir, journal,
                       allow=SEQUENCE_MODULE_RE)
    if SEQUENCE_MODULE not in files and journal is not None:
        _read(os.path.join(base, *SEQUENCE_MODULE.split("/")), journal,
              ext_dir, required=False)
    projected = _project_root(descriptor_root, "Sequence", name, target,
                              config_uuid, identity_md_only=True,
                              namespace_exact=True)
    projected_root = _parse(projected, "Sequence projection")
    import _cfe_transfer_xdto as xdto_module
    xdto_module._apply_reference(
        projected_root, name, target, source_reference, type_reference,
        kind="Sequence", style_reference=style_reference, leaf_only=True,
        kind_pattern=r"Sequence(?:Manager|RecordSet|RecordManager|RecordKey|"
                     r"Record|Selection|List)?")
    return {"Descriptor": etree.tostring(projected_root,
                                         xml_declaration=False,
                                         encoding="UTF-8"),
            "Files": files}


def web_service_payload(descriptor_root, ext_dir, name, target, config_uuid,
                       journal=None, source_reference=None,
                       type_reference=None, style_reference=None):
    r"""WebService descriptor plus the optional Ext/Module.bsl.

    Embedded ``Operation`` children stay in the descriptor (canonical order for
    WebService is only Operation; the file loop falls through); every element
    child must be an Operation with an MD-exact name matching ``^\w+$``. Other
    element tags are refused, a foreign ChildObjects block is ignored. The
    canonical strict reference is only ``Properties/XDTOPackages/Value`` with an
    ``XDTOPackage.`` prefix (local names, no namespace constraint); it is
    resolved BEFORE the shared leaf walk, exactly as PS declares strictRef
    before the isRef/self branches. Other values stay unchanged.
    """
    directory = KINDS["WebService"]
    element = next((child for child in descriptor_root
                    if isinstance(child.tag, str)), None)
    if (element is None
            or etree.QName(element.tag).localname != "WebService"
            or not element.get("uuid")):
        refuse("unsupported WebService descriptor")
    children = _md_exact_child(element, "ChildObjects")
    if children is not None:
        for item in children:
            if not isinstance(item.tag, str):
                continue
            if etree.QName(item.tag).localname != "Operation":
                refuse("unsupported WebService child %s"
                       % etree.QName(item.tag).localname)
            properties = _md_exact_child(item, "Properties")
            name_node = _md_exact_child(properties, "Name")
            child_name = ((name_node.text or "").strip()
                          if name_node is not None
                          else "".join(item.itertext()).strip())
            if not WEB_CHILD_NAME.match(child_name):
                refuse("invalid WebService child name: %s" % child_name)
    base = os.path.join(ext_dir, directory, name)
    files = _inventory("WebService", base, ext_dir, journal,
                       allow=WEB_MODULE_RE)
    if WEB_MODULE not in files and journal is not None:
        _read(os.path.join(base, *WEB_MODULE.split("/")), journal, ext_dir,
              required=False)
    projected = _project_root(descriptor_root, "WebService", name, target,
                              config_uuid, identity_md_only=True,
                              namespace_exact=True)
    projected_root = _parse(projected, "WebService projection")
    import _cfe_transfer_xdto as xdto_module
    # PS 3836 leaf-only walk: a compound Value (element children) is never
    # visited; comments are not element children and are cleared by InnerText.
    # PS 3846-3862 strictRef: Value whose grandparent is XDTOPackages and whose
    # value starts with XDTOPackage (case-insensitive -match); resolved before
    # the shared walk. string(.) is the canonical InnerText source: all text
    # nodes including comment tails, excluding comment text.
    resolved_nodes = set()
    for node in projected_root.iter():
        if not isinstance(node.tag, str):
            continue
        if etree.QName(node.tag).localname != "Value":
            continue
        if any(isinstance(child.tag, str) for child in node):
            continue
        parent = node.getparent()
        grand = parent.getparent() if parent is not None else None
        if grand is None or etree.QName(grand.tag).localname != "XDTOPackages":
            continue
        value = (node.xpath("string(.)") or "").strip()
        if not value.lower().startswith("xdtopackage."):
            continue
        match = WEB_STRICT_REF.match(value)
        if match is None or match.group(1).lower() not in KIND_DIRS_LOWER:
            refuse("unsupported metadata reference in Value: %s" % value)
        if source_reference is None:
            refuse("WebService XDTO package reference requires a resolver")
        source_kind = match.group(1)
        canonical_kind = KIND_DIRS_LOWER[source_kind.lower()]
        normalized = canonical_kind + value[len(source_kind):]
        resolved = source_reference(normalized)
        if resolved.get("Status"):
            refuse(resolved.get("Reason")
                   or "unsupported WebService reference: %s" % value)
        result = resolved["Value"] or ""
        out = source_kind + result[len(canonical_kind):]
        xdto_module._assign_text(node, out, True)
        resolved_nodes.add(node)
    xdto_module._apply_reference(
        projected_root, name, target, source_reference, type_reference,
        kind="WebService", style_reference=style_reference, leaf_only=True,
        kind_pattern=re.escape("WebService"), skip_nodes=resolved_nodes)
    return {"Descriptor": etree.tostring(projected_root,
                                         xml_declaration=False,
                                         encoding="UTF-8"),
            "Files": files}


def http_service_payload(descriptor_root, ext_dir, name, target, config_uuid,
                       journal=None, source_reference=None,
                       type_reference=None, style_reference=None):
    r"""HTTPService descriptor plus the optional Ext/Module.bsl.

    Embedded ``URLTemplate`` children stay in the descriptor (canonical order for
    HTTPService is only URLTemplate; the file loop falls through); every element
    child must be a URLTemplate with an MD-exact name matching ``^\w+$``. Other
    element tags are refused, a foreign ChildObjects block is ignored. There is
    no HTTPService strict reference and no BSL collection; MethodName is a BSL
    procedure name and is not a metadata reference (the generic leaf walk leaves
    it unchanged).
    """
    directory = KINDS["HTTPService"]
    element = next((child for child in descriptor_root
                    if isinstance(child.tag, str)), None)
    if (element is None
            or etree.QName(element.tag).localname != "HTTPService"
            or not element.get("uuid")):
        refuse("unsupported HTTPService descriptor")
    children = _md_exact_child(element, "ChildObjects")
    if children is not None:
        for item in children:
            if not isinstance(item.tag, str):
                continue
            if etree.QName(item.tag).localname != "URLTemplate":
                refuse("unsupported HTTPService child %s"
                       % etree.QName(item.tag).localname)
            properties = _md_exact_child(item, "Properties")
            name_node = _md_exact_child(properties, "Name")
            child_name = ((name_node.text or "").strip()
                          if name_node is not None
                          else "".join(item.itertext()).strip())
            if not HTTP_CHILD_NAME.match(child_name):
                refuse("invalid HTTPService child name: %s" % child_name)
    base = os.path.join(ext_dir, directory, name)
    files = _inventory("HTTPService", base, ext_dir, journal,
                       allow=WEB_MODULE_RE)
    if WEB_MODULE not in files and journal is not None:
        _read(os.path.join(base, *WEB_MODULE.split("/")), journal, ext_dir,
              required=False)
    projected = _project_root(descriptor_root, "HTTPService", name, target,
                              config_uuid, identity_md_only=True,
                              namespace_exact=True)
    projected_root = _parse(projected, "HTTPService projection")
    import _cfe_transfer_xdto as xdto_module
    xdto_module._apply_reference(
        projected_root, name, target, source_reference, type_reference,
        kind="HTTPService", style_reference=style_reference, leaf_only=True,
        kind_pattern=re.escape("HTTPService"))
    return {"Descriptor": etree.tostring(projected_root,
                                         xml_declaration=False,
                                         encoding="UTF-8"),
            "Files": files}


def _project_body(root, kind, name, target, config_uuid):
    """Convert-CatalogXml body projection: no Name rename, uuid re-key,
    GeneratedType self suffix and TypeId/ValueId, MD markers removed."""
    for node in list(root.iter()):
        if not isinstance(node.tag, str):
            continue
        if etree.QName(node.tag).localname not in ("ObjectBelonging",
                                                   "ExtendedConfigurationObject"):
            continue
        if (etree.QName(node.tag).namespace or "") != _MD_NS:
            continue
        parent = node.getparent()
        if parent is not None:
            parent.remove(node)
    for node in root.iter():
        if not isinstance(node.tag, str) or not node.get("uuid"):
            continue
        node.set("uuid", md.metadata_transfer_uuid(
            etree.QName(node.tag).localname, node.get("uuid"), config_uuid))
    kind_pattern = _generated_kind_pattern(kind)
    self_re = re.compile(
        r"^(?P<ns>\w+:)?(?P<kind>%s\.)%s(?=\.|$)"
        % (kind_pattern, re.escape(name)), re.IGNORECASE)
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        if etree.QName(node.tag).localname != "GeneratedType" \
                or (etree.QName(node.tag).namespace or "") != _XR_NS:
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
            if (etree.QName(child.tag).namespace or "") != _XR_NS:
                continue
            local = etree.QName(child.tag).localname
            if local not in ("TypeId", "ValueId"):
                continue
            raw = (child.xpath("string(.)") or "").strip()
            if raw:
                import _cfe_transfer_xdto as _xdto
                _xdto._assign_text(
                    child, md.metadata_transfer_uuid(local, raw, config_uuid),
                    True)
    return etree.tostring(root, xml_declaration=False, encoding="UTF-8")


def commonform_payload(descriptor_root, ext_dir, name, target, config_uuid,
                       journal=None, source_reference=None,
                       type_reference=None, style_reference=None):
    r"""CommonForm descriptor, Form.xml body, optional module and Help.

    Body: root Form/logform namespace, version equality with the descriptor, a
    direct BaseForm child (any namespace) refused; body projected by the
    Convert-CatalogXml body rules (uuid re-key, no Name rename) + shared leaf
    walk. Help: optional Ext/Help.xml in the extrnprops namespace with page
    names ``^[\w-]+$`` and a required Ext/Help/<page>.html copied byte-exact.
    """
    directory = KINDS["CommonForm"]
    element = next((child for child in descriptor_root
                    if isinstance(child.tag, str)), None)
    if (element is None
            or etree.QName(element.tag).localname != "CommonForm"
            or not element.get("uuid")):
        refuse("unsupported CommonForm descriptor")
    children = _md_exact_child(element, "ChildObjects")
    if children is not None and any(isinstance(item.tag, str)
                                    for item in children):
        refuse("unsupported CommonForm descriptor or children")
    base = os.path.join(ext_dir, directory, name)
    files = _inventory("CommonForm", base, ext_dir, journal,
                       allow=CF_FILES_RE)
    if CF_BODY not in files:
        refuse("missing object file Ext/Form.xml")
    for optional in (CF_MODULE, CF_HELP):
        if optional not in files and journal is not None:
            _read(os.path.join(base, *optional.split("/")), journal, ext_dir,
                  required=False)
    version = descriptor_root.get("version") or ""
    body = _parse(files[CF_BODY], "CommonForm body")
    body_ns = etree.QName(body).namespace or ""
    if etree.QName(body).localname != "Form" or body_ns != LOGFORM_NS:
        refuse("unsupported Ext/Form.xml")
    if (body.get("version") or "") != version:
        refuse("unsupported Ext/Form.xml")
    for child in body:
        if isinstance(child.tag, str) \
                and etree.QName(child.tag).localname == "BaseForm":
            refuse("form body contains a borrowed BaseForm: Ext/Form.xml")
    projected_body = _project_body(
        _parse(files[CF_BODY], "CommonForm body"), "CommonForm", name,
        target, config_uuid)
    projected_body_root = _parse(projected_body, "CommonForm body projection")
    import _cfe_transfer_xdto as xdto_module
    xdto_module._apply_reference(
        projected_body_root, name, target, source_reference, type_reference,
        kind="CommonForm", style_reference=style_reference, leaf_only=True,
        kind_pattern=re.escape("CommonForm"))
    files[CF_BODY] = etree.tostring(projected_body_root,
                                    xml_declaration=False, encoding="UTF-8")
    if CF_HELP in files:
        help_root = _parse(files[CF_HELP], "CommonForm Help")
        if (etree.QName(help_root).localname != "Help"
                or (etree.QName(help_root).namespace or "") != HELP_NS):
            refuse("unsupported help descriptor")
        pages = []
        for page in help_root:
            if not isinstance(page.tag, str):
                continue
            if etree.QName(page.tag).localname != "Page":
                refuse("unsupported help page %s"
                       % etree.QName(page.tag).localname)
            name_text = page.xpath("string(.)") or ""
            if not CF_HELP_PAGE.match(name_text):
                refuse("unsupported help page %s" % name_text)
            pages.append(name_text)
        for page in pages:
            html = "Ext/Help/%s.html" % page
            if html not in files:
                refuse("missing help page %s" % html)
        help_body = _project_body(
            _parse(files[CF_HELP], "CommonForm Help"), "CommonForm", name,
            target, config_uuid)
        help_root = _parse(help_body, "CommonForm Help projection")
        xdto_module._apply_reference(
            help_root, name, target, source_reference, type_reference,
            kind="CommonForm", style_reference=style_reference, leaf_only=True,
            kind_pattern=re.escape("CommonForm"))
        files[CF_HELP] = etree.tostring(help_root, xml_declaration=False,
                                        encoding="UTF-8")
    projected = _project_root(descriptor_root, "CommonForm", name, target,
                              config_uuid, identity_md_only=True,
                              namespace_exact=True)
    projected_root = _parse(projected, "CommonForm descriptor projection")
    xdto_module._apply_reference(
        projected_root, name, target, source_reference, type_reference,
        kind="CommonForm", style_reference=style_reference, leaf_only=True,
        kind_pattern=re.escape("CommonForm"))
    return {"Descriptor": etree.tostring(projected_root,
                                         xml_declaration=False,
                                         encoding="UTF-8"),
            "Files": files}


def style_payload(descriptor_root, ext_dir, name, target, config_uuid,
                  journal=None, source_reference=None,
                  type_reference=None, style_reference=None):
    r"""Style descriptor plus the required Ext/Style.xml body.

    Style is a flat extraPackage kind: no module, no Help and no child elements
    (Get-ObjectChildOrder has no Style entry, so any element child is refused).
    Body: root Style in the extrnprops namespace with version equality; projected
    by the Convert-CatalogXml body rules (uuid re-key, GeneratedType self/ids,
    no Name rename) and the shared leaf walk, which also resolves the
    ``style:``/``palette:`` leaves. The descriptor gets the same leaf walk.
    """
    directory = KINDS["Style"]
    element = next((child for child in descriptor_root
                    if isinstance(child.tag, str)), None)
    if (element is None
            or etree.QName(element.tag).localname != "Style"
            or not element.get("uuid")):
        refuse("unsupported Style descriptor")
    children = _md_exact_child(element, "ChildObjects")
    if children is not None and any(isinstance(item.tag, str)
                                    for item in children):
        refuse("unsupported Style child")
    base = os.path.join(ext_dir, directory, name)
    files = _inventory("Style", base, ext_dir, journal, allow=STYLE_FILES_RE)
    if STYLE_BODY not in files:
        refuse("missing object file Ext/Style.xml")
    version = descriptor_root.get("version") or ""
    body = _parse(files[STYLE_BODY], "Style body")
    if (etree.QName(body).localname != "Style"
            or (etree.QName(body).namespace or "") != STYLE_NS
            or (body.get("version") or "") != version):
        refuse("unsupported Ext/Style.xml")
    projected_body = _project_body(
        _parse(files[STYLE_BODY], "Style body"), "Style", name, target,
        config_uuid)
    body_root = _parse(projected_body, "Style body projection")
    import _cfe_transfer_xdto as xdto_module
    xdto_module._apply_reference(
        body_root, name, target, source_reference, type_reference,
        kind="Style", style_reference=style_reference, leaf_only=True,
        kind_pattern=re.escape("Style"))
    files[STYLE_BODY] = etree.tostring(body_root, xml_declaration=False,
                                       encoding="UTF-8")
    projected = _project_root(descriptor_root, "Style", name, target,
                              config_uuid, identity_md_only=True,
                              namespace_exact=True)
    descriptor = _parse(projected, "Style descriptor projection")
    xdto_module._apply_reference(
        descriptor, name, target, source_reference, type_reference,
        kind="Style", style_reference=style_reference, leaf_only=True,
        kind_pattern=re.escape("Style"))
    return {"Descriptor": etree.tostring(descriptor, xml_declaration=False,
                                         encoding="UTF-8"),
            "Files": files}


def settingsstorage_payload(descriptor_root, ext_dir, name, target, config_uuid,
                           journal=None, prefix="", pools=None, cfg_dir=None,
                           maps=None, source_reference=None,
                           type_reference=None, style_reference=None,
                           global_call_ref=None, common_module_ref=None,
                           root_own=None, root_provisional=None,
                           root_bindings=None, root_source_ids=None):
    r"""SettingsStorage: descriptor plus owned Form/Template children and the
    optional Ext/ManagerModule.bsl (no Help, no Commands).

    The descriptor gets Convert-CatalogXml semantics with the owner as source
    (``children._project_document``) after an MD-exact Name rename; child forms
    use the accepted own-parent path; template payloads are byte copies (SKD is
    only validated); the manager module is projected without a child context.
    """
    import _cfe_transfer_children as children
    import _cfe_transfer_root as root_module
    directory = KINDS["SettingsStorage"]
    element = next((child for child in descriptor_root
                    if isinstance(child.tag, str)), None)
    if (element is None
            or etree.QName(element.tag).localname != "SettingsStorage"
            or not element.get("uuid")):
        refuse("unsupported SettingsStorage descriptor")
    children_node = _md_exact_child(element, "ChildObjects")
    if children_node is not None:
        for child in children_node:
            if not isinstance(child.tag, str):
                continue
            if etree.QName(child.tag).localname not in ("Form", "Template"):
                refuse("unsupported SettingsStorage child %s"
                       % etree.QName(child.tag).localname)
    base = os.path.join(ext_dir, directory, name)
    files = _inventory("SettingsStorage", base, ext_dir, journal,
                       allow=SETTINGS_FILES_RE)
    if "Ext/ManagerModule.bsl" not in files and journal is not None:
        # Optional module absence must be journaled (source appearance later is
        # a staging mutation, not an unnoticed new file).
        _read(os.path.join(base, "Ext", "ManagerModule.bsl"), journal,
              ext_dir, required=False)
    descriptor_copy = _parse(etree.tostring(descriptor_root,
                                            xml_declaration=False,
                                            encoding="UTF-8"),
                             "SettingsStorage descriptor")
    node = next((child for child in descriptor_copy
                 if isinstance(child.tag, str)), None)
    props = md.md_props(node) if node is not None else None
    name_node = md.md_prop(props, "Name") if props is not None else None
    if name_node is None:
        refuse("SettingsStorage descriptor has no Name")
    import _cfe_transfer_xdto as _xdto_flat
    _xdto_flat._assign_text(name_node, target, True)
    descriptor = children._project_document(
        etree.tostring(descriptor_copy, xml_declaration=False,
                       encoding="UTF-8"), "SettingsStorage", name, target,
        config_uuid, "SettingsStorage descriptor",
        source_reference=source_reference, type_reference=type_reference,
        style_reference=style_reference)
    form_files = children.project_children(
        ext_dir, directory, name, "SettingsStorage", target, prefix,
        descriptor_root, config_uuid, pools or {}, cfg_dir, journal,
        maps or {}, common_module_ref=common_module_ref,
        style_reference=style_reference, global_call_ref=global_call_ref,
        source_reference=source_reference, type_reference=type_reference)
    template_files, manifest = children.project_templates(
        ext_dir, directory, name, "SettingsStorage", target, prefix,
        descriptor_root, config_uuid, pools or {}, cfg_dir, journal,
        maps or {}, root_own=root_own, root_provisional=root_provisional,
        root_bindings=root_bindings, root_source_ids=root_source_ids,
        common_module_ref=common_module_ref, style_reference=style_reference,
        source_reference=source_reference, type_reference=type_reference)
    result = {"Descriptor": descriptor, "Files": {}, "TemplateManifest":
              manifest}
    result["Files"].update(form_files)
    result["Files"].update(template_files)
    if "Ext/ManagerModule.bsl" in files:
        import _cfe_transfer_form_bsl as form_bsl
        bsl_file = form_bsl.BslFile.from_bytes(
            os.path.join(base, "Ext", "ManagerModule.bsl"),
            files["Ext/ManagerModule.bsl"])
        projected = root_module.root_projection(
            bsl_file.lines, prefix, "SettingsStorage.%s" % name, target, {},
            (maps or {}).get("object_targets"),
            (maps or {}).get("functional_options"),
            (maps or {}).get("enum_values"),
            (maps or {}).get("global_methods"),
            (maps or {}).get("references"),
            (maps or {}).get("data_aliases"),
            common_module_ref=common_module_ref,
            rename_declarations=False, rename_global_calls=False,
            global_call_ref=global_call_ref, shadow_locals=True)
        if projected["Issue"]:
            refuse("Ext/ManagerModule.bsl: %s" % projected["Issue"])
        result["Files"]["Ext/ManagerModule.bsl"] = (
            bsl_file.render(projected["Lines"])
            if projected["Lines"] != bsl_file.lines
            else files["Ext/ManagerModule.bsl"])
    return result


def filtercriterion_payload(descriptor_root, ext_dir, name, target,
                             config_uuid, journal=None, prefix="", pools=None,
                             cfg_dir=None, maps=None, source_reference=None,
                             type_reference=None, style_reference=None,
                             global_call_ref=None, common_module_ref=None,
                             root_own=None, root_provisional=None,
                             root_bindings=None, root_source_ids=None):
    r"""FilterCriterion: descriptor plus Form and file-based Command children
    and the optional Ext/ManagerModule.bsl (no Help, no Template)."""
    import _cfe_transfer_children as children
    import _cfe_transfer_root as root_module
    directory = KINDS["FilterCriterion"]
    element = next((child for child in descriptor_root
                    if isinstance(child.tag, str)), None)
    if (element is None
            or etree.QName(element.tag).localname != "FilterCriterion"
            or not element.get("uuid")):
        refuse("unsupported FilterCriterion descriptor")
    children_node = _md_exact_child(element, "ChildObjects")
    if children_node is not None:
        for child in children_node:
            if not isinstance(child.tag, str):
                continue
            if etree.QName(child.tag).localname not in ("Form", "Command"):
                refuse("unsupported FilterCriterion child %s"
                       % etree.QName(child.tag).localname)
    base = os.path.join(ext_dir, directory, name)
    files = _inventory("FilterCriterion", base, ext_dir, journal,
                       allow=FILTER_FILES_RE)
    if "Ext/ManagerModule.bsl" not in files and journal is not None:
        _read(os.path.join(base, "Ext", "ManagerModule.bsl"), journal,
              ext_dir, required=False)
    descriptor_copy = _parse(etree.tostring(descriptor_root,
                                            xml_declaration=False,
                                            encoding="UTF-8"),
                             "FilterCriterion descriptor")
    node = next((child for child in descriptor_copy
                 if isinstance(child.tag, str)), None)
    props = md.md_props(node) if node is not None else None
    name_node = md.md_prop(props, "Name") if props is not None else None
    if name_node is None:
        refuse("FilterCriterion descriptor has no Name")
    import _cfe_transfer_xdto as _xdto_flat
    _xdto_flat._assign_text(name_node, target, True)
    descriptor = children._project_document(
        etree.tostring(descriptor_copy, xml_declaration=False,
                       encoding="UTF-8"), "FilterCriterion", name, target,
        config_uuid, "FilterCriterion descriptor",
        source_reference=source_reference, type_reference=type_reference,
        style_reference=style_reference)
    form_files = children.project_children(
        ext_dir, directory, name, "FilterCriterion", target, prefix,
        descriptor_root, config_uuid, pools or {}, cfg_dir, journal,
        maps or {}, common_module_ref=common_module_ref,
        style_reference=style_reference, global_call_ref=global_call_ref,
        source_reference=source_reference, type_reference=type_reference)
    command_files = children.project_commands(
        ext_dir, directory, name, "FilterCriterion", target, prefix,
        descriptor_root, config_uuid, pools or {}, cfg_dir, journal,
        maps or {}, common_module_ref=common_module_ref,
        style_reference=style_reference, global_call_ref=global_call_ref,
        source_reference=source_reference, type_reference=type_reference)
    result = {"Descriptor": descriptor, "Files": {}}
    result["Files"].update(form_files)
    result["Files"].update(command_files)
    if "Ext/ManagerModule.bsl" in files:
        import _cfe_transfer_form_bsl as form_bsl
        bsl_file = form_bsl.BslFile.from_bytes(
            os.path.join(base, "Ext", "ManagerModule.bsl"),
            files["Ext/ManagerModule.bsl"])
        projected = root_module.root_projection(
            bsl_file.lines, prefix, "FilterCriterion.%s" % name, target, {},
            (maps or {}).get("object_targets"),
            (maps or {}).get("functional_options"),
            (maps or {}).get("enum_values"),
            (maps or {}).get("global_methods"),
            (maps or {}).get("references"),
            (maps or {}).get("data_aliases"),
            common_module_ref=common_module_ref,
            rename_declarations=False, rename_global_calls=False,
            global_call_ref=global_call_ref, shadow_locals=True)
        if projected["Issue"]:
            refuse("Ext/ManagerModule.bsl: %s" % projected["Issue"])
        result["Files"]["Ext/ManagerModule.bsl"] = (
            bsl_file.render(projected["Lines"])
            if projected["Lines"] != bsl_file.lines
            else files["Ext/ManagerModule.bsl"])
    return result


def documentjournal_payload(descriptor_root, ext_dir, name, target,
                             config_uuid, journal=None, prefix="", pools=None,
                             cfg_dir=None, maps=None, source_reference=None,
                             type_reference=None, style_reference=None,
                             global_call_ref=None, common_module_ref=None,
                             root_own=None, root_provisional=None,
                             root_bindings=None, root_source_ids=None):
    r"""DocumentJournal: descriptor, inline Column children, Form/Template/
    Command children, optional ManagerModule and optional Help."""
    import _cfe_transfer_children as children
    import _cfe_transfer_root as root_module
    directory = KINDS["DocumentJournal"]
    element = next((child for child in descriptor_root
                    if isinstance(child.tag, str)), None)
    if (element is None
            or etree.QName(element.tag).localname != "DocumentJournal"
            or not element.get("uuid")):
        refuse("unsupported DocumentJournal descriptor")
    children_node = _md_exact_child(element, "ChildObjects")
    if children_node is not None:
        for child in children_node:
            if not isinstance(child.tag, str):
                continue
            if etree.QName(child.tag).localname not in (
                    "Column", "Form", "Template", "Command"):
                refuse("unsupported DocumentJournal child %s"
                       % etree.QName(child.tag).localname)
    base = os.path.join(ext_dir, directory, name)
    files = _inventory("DocumentJournal", base, ext_dir, journal,
                       allow=JOURNAL_FILES_RE)
    if "Ext/ManagerModule.bsl" not in files and journal is not None:
        _read(os.path.join(base, "Ext", "ManagerModule.bsl"), journal,
              ext_dir, required=False)
    if "Ext/Help.xml" not in files and journal is not None:
        _read(os.path.join(base, "Ext", "Help.xml"), journal, ext_dir,
              required=False)
    descriptor_copy = _parse(etree.tostring(descriptor_root,
                                            xml_declaration=False,
                                            encoding="UTF-8"),
                             "DocumentJournal descriptor")
    node = next((child for child in descriptor_copy
                 if isinstance(child.tag, str)), None)
    props = md.md_props(node) if node is not None else None
    name_node = md.md_prop(props, "Name") if props is not None else None
    if name_node is None:
        refuse("DocumentJournal descriptor has no Name")
    import _cfe_transfer_xdto as _xdto_flat
    _xdto_flat._assign_text(name_node, target, True)
    descriptor = children._project_document(
        etree.tostring(descriptor_copy, xml_declaration=False,
                       encoding="UTF-8"), "DocumentJournal", name, target,
        config_uuid, "DocumentJournal descriptor",
        source_reference=source_reference, type_reference=type_reference,
        style_reference=style_reference)
    form_files = children.project_children(
        ext_dir, directory, name, "DocumentJournal", target, prefix,
        descriptor_root, config_uuid, pools or {}, cfg_dir, journal,
        maps or {}, common_module_ref=common_module_ref,
        style_reference=style_reference, global_call_ref=global_call_ref,
        source_reference=source_reference, type_reference=type_reference)
    template_files, manifest = children.project_templates(
        ext_dir, directory, name, "DocumentJournal", target, prefix,
        descriptor_root, config_uuid, pools or {}, cfg_dir, journal,
        maps or {}, root_own=root_own, root_provisional=root_provisional,
        root_bindings=root_bindings, root_source_ids=root_source_ids,
        common_module_ref=common_module_ref, style_reference=style_reference,
        source_reference=source_reference, type_reference=type_reference)
    command_files = children.project_commands(
        ext_dir, directory, name, "DocumentJournal", target, prefix,
        descriptor_root, config_uuid, pools or {}, cfg_dir, journal,
        maps or {}, common_module_ref=common_module_ref,
        style_reference=style_reference, global_call_ref=global_call_ref,
        source_reference=source_reference, type_reference=type_reference)
    result = {"Descriptor": descriptor, "Files": {}, "TemplateManifest":
              manifest}
    result["Files"].update(form_files)
    result["Files"].update(template_files)
    result["Files"].update(command_files)
    result["Files"].update(children.project_help(
        ext_dir, directory, name, "DocumentJournal", target, config_uuid,
        journal, files, source_reference=source_reference,
        type_reference=type_reference, style_reference=style_reference))
    if "Ext/ManagerModule.bsl" in files:
        import _cfe_transfer_form_bsl as form_bsl
        bsl_file = form_bsl.BslFile.from_bytes(
            os.path.join(base, "Ext", "ManagerModule.bsl"),
            files["Ext/ManagerModule.bsl"])
        projected = root_module.root_projection(
            bsl_file.lines, prefix, "DocumentJournal.%s" % name, target, {},
            (maps or {}).get("object_targets"),
            (maps or {}).get("functional_options"),
            (maps or {}).get("enum_values"),
            (maps or {}).get("global_methods"),
            (maps or {}).get("references"),
            (maps or {}).get("data_aliases"),
            common_module_ref=common_module_ref,
            rename_declarations=False, rename_global_calls=False,
            global_call_ref=global_call_ref, shadow_locals=True)
        if projected["Issue"]:
            refuse("Ext/ManagerModule.bsl: %s" % projected["Issue"])
        result["Files"]["Ext/ManagerModule.bsl"] = (
            bsl_file.render(projected["Lines"])
            if projected["Lines"] != bsl_file.lines
            else files["Ext/ManagerModule.bsl"])
    return result


def flat_payload(kind, ext_dir, name, target, config_uuid, cfg_version,
                 journal=None, style_reference=None, handler_reference=None,
                 source_reference=None, type_reference=None,
                 module_reference=None, prefix="", cfg_dir="", pools=None,
                 maps=None, common_module_ref=None, global_call_ref=None):
    """Projected descriptor plus the target-relative payload files of one flat object."""
    directory = KINDS.get(kind)
    if directory is None:
        refuse("unsupported flat kind %s" % kind)
    descriptor_path = os.path.join(ext_dir, directory, name + ".xml")
    _safe_path(ext_dir, directory, name)
    descriptor = _read(descriptor_path, journal, ext_dir, required=True)
    descriptor_root = _parse(descriptor, "%s descriptor" % kind)
    element = next((child for child in descriptor_root
                    if isinstance(child.tag, str)), None)
    if (element is None or etree.QName(element.tag).localname != kind
            or not element.get("uuid")):
        refuse("unsupported %s descriptor" % kind)
    if (descriptor_root.get("version") or "") != (cfg_version or ""):
        refuse("metadata dump formats differ")
    if kind == "Bot":
        return bot_payload(descriptor_root, ext_dir, name, target,
                           config_uuid, journal,
                           source_reference=source_reference,
                           type_reference=type_reference,
                           style_reference=style_reference)
    if kind == "WSReference":
        return wsreference_payload(descriptor_root, ext_dir, name, target,
                                   config_uuid, journal,
                                   source_reference=source_reference,
                                   type_reference=type_reference,
                                   style_reference=style_reference)
    if kind == "Sequence":
        return sequence_payload(descriptor_root, ext_dir, name, target,
                                config_uuid, journal,
                                source_reference=source_reference,
                                type_reference=type_reference,
                                style_reference=style_reference)
    if kind == "WebService":
        return web_service_payload(descriptor_root, ext_dir, name, target,
                                   config_uuid, journal,
                                   source_reference=source_reference,
                                   type_reference=type_reference,
                                   style_reference=style_reference)
    if kind == "HTTPService":
        return http_service_payload(descriptor_root, ext_dir, name, target,
                                    config_uuid, journal,
                                    source_reference=source_reference,
                                    type_reference=type_reference,
                                    style_reference=style_reference)
    if kind == "CommonForm":
        return commonform_payload(descriptor_root, ext_dir, name, target,
                                  config_uuid, journal,
                                  source_reference=source_reference,
                                  type_reference=type_reference,
                                  style_reference=style_reference)
    if kind == "Style":
        return style_payload(descriptor_root, ext_dir, name, target,
                             config_uuid, journal,
                             source_reference=source_reference,
                             type_reference=type_reference,
                             style_reference=style_reference)
    if kind == "Role":
        return role_payload(descriptor_root, ext_dir, name, target,
                            config_uuid, journal, cfg_dir, prefix,
                            source_reference, type_reference,
                            style_reference)
    if kind == "Subsystem":
        return subsystem_payload(descriptor_root, ext_dir, name, target,
                                 config_uuid, journal, prefix,
                                 source_reference, type_reference,
                                 style_reference)
    if kind == "IntegrationService":
        return integration_service_payload(
            descriptor_root, ext_dir, name, target, config_uuid, journal,
            source_reference=source_reference, type_reference=type_reference,
            style_reference=style_reference, module_reference=module_reference)
    if kind == "ExternalDataSource":
        return external_data_source_payload(
            descriptor_root, ext_dir, name, target, config_uuid, journal,
            source_reference=source_reference, type_reference=type_reference,
            style_reference=style_reference, module_reference=module_reference,
            prefix=prefix, cfg_dir=cfg_dir, pools=pools, maps=maps,
            common_module_ref=common_module_ref,
            global_call_ref=global_call_ref)

    children = next((child for child in element
                     if isinstance(child.tag, str)
                     and etree.QName(child.tag).localname == "ChildObjects"),
                    None)
    if children is not None and any(isinstance(child.tag, str)
                                    for child in children):
        refuse("unsupported %s descriptor or children" % kind)
    base = os.path.join(ext_dir, directory, name)
    handler = None
    if kind in ("DocumentNumerator", "CommandGroup"):
        files = _inventory(kind, base, ext_dir, journal, allow=None)
        if kind == "CommandGroup":
            for category, node in _flat_reference_leaves(descriptor_root):
                if len(node):
                    refuse("unsupported compound reference in CommandGroup")
                value = (node.text or "").strip()
                if not value:
                    continue
                if category == "style":
                    refuse("unsupported style reference in CommandGroup: %s"
                           % value)
                if category == "type":
                    if type_reference is None:
                        refuse("command group type reference requires a resolver")
                    resolved = type_reference(value)
                else:
                    if category == "strict" and not _strict_ref_ok(value):
                        refuse("unsupported metadata reference in %s: %s"
                               % (_local(node), value))
                    if source_reference is None:
                        refuse("command group reference requires a resolver")
                    resolved = source_reference(value)
                if resolved.get("Status"):
                    refuse(resolved.get("Reason")
                           or "unsupported CommandGroup reference: %s" % value)
                node.text = resolved["Value"]
    elif kind == "Constant":
        files = _inventory(kind, base, ext_dir, journal, allow=CONSTANT_MODULE_RE)
        for rel in CONSTANT_MODULES:
            if rel not in files and journal is not None:
                _read(os.path.join(base, *rel.split("/")), journal, ext_dir,
                      required=False)
        if module_reference is None:
            refuse("constant module projection requires a resolver")
        for rel in sorted(files):
            import _cfe_transfer_form_bsl as form_bsl
            bsl_file = form_bsl.BslFile.from_bytes(
                os.path.join(base, *rel.split("/")), files[rel])
            files[rel] = bsl_file.render(module_reference(rel, bsl_file.lines))
        for category, node in _flat_reference_leaves(descriptor_root):
            # Convert-CatalogXml projects leaf values only; any compound
            # reference candidate is refused before its text is read.
            if len(node):
                refuse("unsupported compound reference in Constant")
            value = (node.text or "").strip()
            if not value:
                continue
            if category == "style":
                refuse("unsupported style reference in Constant: %s" % value)
            if category == "type":
                if type_reference is None:
                    refuse("constant type reference requires a resolver")
                resolved = type_reference(value)
            else:
                if category == "strict" and not _strict_ref_ok(value):
                    refuse("unsupported metadata reference in %s: %s"
                           % (_local(node), value))
                if source_reference is None:
                    refuse("constant reference requires a resolver")
                resolved = source_reference(value)
            if resolved.get("Status"):
                refuse(resolved.get("Reason")
                       or "unsupported Constant reference: %s" % value)
            node.text = resolved["Value"]
    elif kind in ("DefinedType", "SessionParameter"):
        files = _inventory(kind, base, ext_dir, journal, allow=None)
        leaves = _type_nodes(descriptor_root)
        if source_reference is None:
            refuse("%s reference requires a resolver" % kind)
        for leaf in leaves:
            resolved = source_reference(leaf.text or "")
            if resolved.get("Status"):
                refuse(resolved.get("Reason") or "unsupported type reference")
            leaf.text = resolved["Value"]
    elif kind == "FunctionalOptionsParameter":
        files = _inventory(kind, base, ext_dir, journal, allow=None)
        if source_reference is None:
            refuse("functional options parameter reference requires a resolver")
        for item in _use_items(descriptor_root):
            # Convert-CatalogXml visits leaf nodes only (//*[not(*)]): an item with
            # children is never projected there. Flattening it would lose markup,
            # so any child node (element, comment, PI) is refused before the value
            # is read — fail closed, never rewrite the children.
            if len(item):
                refuse("unsupported compound Use item")
            value = "".join(item.itertext()).strip()
            if not value:
                # Convert-CatalogXml skips an empty value before the strict check.
                continue
            if not _strict_ref_ok(value):
                refuse("unsupported metadata reference in Use: %s" % value)
            resolved = source_reference(value)
            if resolved.get("Status"):
                refuse(resolved.get("Reason") or "unsupported Use reference")
            item.text = resolved["Value"]
    elif kind == "FunctionalOption":
        files = _inventory(kind, base, ext_dir, journal, allow=None)
        if source_reference is None:
            refuse("functional option reference requires a resolver")
        for label, node in _functional_option_refs(descriptor_root):
            # Convert-CatalogXml projects leaf values only: a compound reference
            # is never rewritten there, and flattening it would lose markup.
            if len(node):
                refuse("unsupported compound reference in %s" % label)
            raw = node.text or ""
            if not raw.strip():
                continue                # empty leaf is copied as it is
            value = raw.strip()
            if not _strict_ref_ok(value):
                refuse("unsupported metadata reference in %s: %s"
                       % (label, value))
            resolved = source_reference(value)
            if resolved.get("Status"):
                refuse(resolved.get("Reason") or "unsupported %s reference"
                       % label)
            node.text = resolved["Value"]
    elif kind == "EventSubscription":
        files = _inventory(kind, base, ext_dir, journal, allow=None)
        node = _handler_node(descriptor_root, kind)
        if handler_reference is None:
            refuse("event subscription handler reference requires a resolver")
        resolved = handler_reference(node.text or "")
        if resolved.get("Defer"):
            handler = {"Value": node.text, "Node": node, "Root": descriptor_root}
        else:
            node.text = resolved["Value"]
        leaves = _source_nodes(descriptor_root)
        if not leaves:
            refuse("event subscription descriptor has no Source types")
        if source_reference is None:
            refuse("event subscription source reference requires a resolver")
        for leaf in leaves:
            resolved = source_reference(leaf.text or "")
            if resolved.get("Status"):
                refuse(resolved.get("Reason") or "unsupported source reference")
            leaf.text = resolved["Value"]
    elif kind == "ScheduledJob":
        files = _inventory(kind, base, ext_dir, journal, allow=SCHEDULE_RE)
        schedule = files.get(SCHEDULE_XML)
        if schedule is not None:
            _validate_schedule(descriptor_root, schedule)
        elif journal is not None:
            # The optional payload must be recorded as absent, or a file appearing
            # after planning would go unnoticed by the shared journal.
            _read(os.path.join(base, "Ext", "Schedule.xml"), journal,
                  ext_dir, required=False)
        node = _handler_node(descriptor_root, kind)
        if handler_reference is None:
            refuse("scheduled job handler reference requires a resolver")
        resolved = handler_reference(node.text or "")
        if resolved.get("Defer"):
            handler = {"Value": node.text, "Node": node, "Root": descriptor_root}
        else:
            node.text = resolved["Value"]
    elif kind == "StyleItem":
        _project_style_refs(descriptor_root, kind, name, style_reference)
        files = _inventory(kind, base, ext_dir, journal, allow=None)
    else:
        files = _inventory(kind, base, ext_dir, journal, allow=PICTURE_RE)
        if files:
            picture = files.get(PICTURE_XML)
            if picture is None:
                refuse("missing common picture Ext/Picture.xml")
            payload_name = _decode_picture(picture, descriptor_root)
            payload_rel = "Ext/Picture/" + payload_name
            if payload_rel not in files or len(files) != 2:
                refuse("incomplete or ambiguous common picture payload: %s"
                       % payload_rel)
            files = {PICTURE_XML: picture, payload_rel: files[payload_rel]}
    payload = {"Descriptor": _project_root(descriptor_root, kind, name, target,
                                           config_uuid),
               "Files": files}
    payload["Handler"] = handler
    return payload


def picture_payload(ext_dir, name, target, config_uuid, cfg_version,
                    journal=None, style_reference=None):
    """CommonPicture entry point kept for the write dispatch."""
    return flat_payload("CommonPicture", ext_dir, name, target, config_uuid,
                        cfg_version, journal=journal,
                        style_reference=style_reference)


def scheduled_job_payload(ext_dir, name, target, config_uuid, cfg_version,
                          journal=None, handler_reference=None):
    """ScheduledJob entry point: descriptor, optional schedule, handler resolver."""
    return flat_payload("ScheduledJob", ext_dir, name, target, config_uuid,
                        cfg_version, journal=journal,
                        handler_reference=handler_reference)


def defined_type_payload(ext_dir, name, target, config_uuid, cfg_version,
                         journal=None, source_reference=None):
    """DefinedType entry point: descriptor with projected Properties/Type."""
    return flat_payload("DefinedType", ext_dir, name, target, config_uuid,
                        cfg_version, journal=journal,
                        source_reference=source_reference)


def session_parameter_payload(ext_dir, name, target, config_uuid, cfg_version,
                              journal=None, source_reference=None):
    """SessionParameter entry point: descriptor with projected Properties/Type."""
    return flat_payload("SessionParameter", ext_dir, name, target, config_uuid,
                        cfg_version, journal=journal,
                        source_reference=source_reference)


ROLES_NS = "http://v8.1c.ru/8.2/roles"
RIGHTS_REL = "Ext/Rights.xml"
ROLE_REFERENCE = re.compile(r"^(\w+)\.\w+(?:\.\w+\.\w+)*$")
XR_NS = "http://v8.1c.ru/8.3/xcf/readable"


def _configuration_name(cfg_dir):
    import _cfe_transfer_check as check
    props = check.read_config_props(cfg_dir) if cfg_dir else None
    return (props and props.get("Name")) or ""


def _project_role_rights(data, descriptor_root, source_reference, cfg_dir,
                         prefix):
    """Convert-RoleRights (PS 4908-4941) for Ext/Rights.xml.

    PS selects only DIRECT root r:object nodes (nested ones are not canonical),
    and each object's name must be the direct r:name child — a foreign-namespace
    name is not interpretable, so it is refused instead of guessed. The
    Configuration branch precedes the duplicate table (several Configuration
    objects are canonical) and assigns InnerText, clearing children and comments.
    Duplicates are detected casefolded after the projection; a prefixed token in
    ANY RLS condition is the canonical security MANUAL and is never edited.
    """
    import _cfe_transfer_md as md_module
    root = _parse(data, RIGHTS_REL)
    version = descriptor_root.get("version") or ""
    if (etree.QName(root).localname != "Rights"
            or (etree.QName(root).namespace or "") != ROLES_NS
            or (root.get("version") or "") != version):
        refuse("unsupported role rights format")
    seen = set()
    for obj in root.findall("{%s}object" % ROLES_NS):
        name_node = next((child for child in obj
                          if isinstance(child.tag, str)
                          and etree.QName(child.tag).localname == "name"
                          and (etree.QName(child.tag).namespace or "")
                          == ROLES_NS), None)
        if name_node is None:
            # A foreign-namespace or absent name is not an interpretable right.
            refuse("unsupported role rights object without a canonical r:name")
        # XmlElement.InnerText.Trim(): comment content excluded, tails included.
        value = (name_node.xpath("string(.)") or "").strip()
        if re.match(r"^Configuration\.\w+$", value, re.IGNORECASE):
            # PS: continue before the duplicate table.
            _assign_inner_text(name_node,
                               "Configuration.%s" % _configuration_name(cfg_dir))
            continue
        match = ROLE_REFERENCE.match(value)
        kind_key = match.group(1).casefold() if match is not None else ""
        known_kinds = {kind.casefold() for kind in md_module.CHILD_TYPE_DIR}
        if match is None or kind_key not in known_kinds:
            refuse("unsupported role object: %s" % value)
        resolved = source_reference(value) if source_reference else None
        if resolved is None:
            refuse("unsupported role object: %s" % value)
        if resolved.get("Status"):
            refuse(resolved.get("Reason") or "unsupported role object: %s"
                   % value)
        target_id = resolved.get("Value") or value
        key = target_id.casefold()
        if key in seen:
            refuse("duplicate role object: %s" % target_id)
        seen.add(key)
        _assign_inner_text(name_node, target_id)
    if prefix:
        for condition in root.iter():
            if not isinstance(condition.tag, str):
                continue
            if etree.QName(condition.tag).localname != "condition" \
                    or (etree.QName(condition.tag).namespace or "") != ROLES_NS:
                continue
            for token in re.findall(r"\w+", condition.xpath("string(.)")):
                if token.lower().startswith(prefix.lower()):
                    refuse("review extension identifier %s in RLS condition"
                           % token)
    return etree.tostring(root, xml_declaration=False, encoding="UTF-8")


def _assign_inner_text(node, value):
    """XmlElement.InnerText assignment: drop every child (comments too) and set text."""
    for child in list(node):
        node.remove(child)
    node.text = value


def role_payload(descriptor_root, ext_dir, name, target, config_uuid, journal,
                 cfg_dir, prefix, source_reference, type_reference=None,
                 style_reference=None):
    """Role: the projected descriptor plus the mandatory canonical rights file."""
    import _cfe_transfer_md as md_module
    base = os.path.join(ext_dir, "Roles", name)
    files = _inventory("Role", base, ext_dir, journal,
                       allow=re.compile(r"^Ext/Rights\.xml$"))
    if RIGHTS_REL not in files:
        refuse("missing Ext/Rights.xml")
    element = next((child for child in descriptor_root
                    if isinstance(child.tag, str)), None)
    for node in md_module.child_objects(element):
        if isinstance(node.tag, str):
            # A Role has no metadata children (PS 5357); a declared one is an
            # unsupported shape, never silently ignored.
            refuse("unsupported Role child %s" % etree.QName(node.tag).localname)
    descriptor = _project_descriptor(
        etree.tostring(descriptor_root), name, target, config_uuid, kind="Role")
    return {"Descriptor": descriptor,
            "Files": {RIGHTS_REL: _project_role_rights(
                files[RIGHTS_REL], descriptor_root, source_reference, cfg_dir,
                prefix)}}


def _rekey_identity(root, config_uuid):
    """Convert-CatalogXml identities without the name rename."""
    import _cfe_transfer_md as md_module
    for node in root.iter():
        if isinstance(node.tag, str) and node.get("uuid"):
            node.set("uuid", md_module.metadata_transfer_uuid(
                etree.QName(node.tag).localname, node.get("uuid"), config_uuid))
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        if etree.QName(node.tag).localname != "GeneratedType" \
                or (etree.QName(node.tag).namespace or "") != XR_NS:
            continue
        for child in node:
            if not isinstance(child.tag, str):
                continue
            local = etree.QName(child.tag).localname
            if local not in ("TypeId", "ValueId") \
                    or (etree.QName(child.tag).namespace or "") != XR_NS:
                continue
            for grand in list(child):
                child.remove(grand)
            child.text = md_module.metadata_transfer_uuid(
                local, child.xpath("string(.)").strip(), config_uuid)
    return root


def _project_command_interface(data, rel, name, target, source_reference):
    """PS 3917-3930: CommandInterface ``@name`` values."""
    node_root = _parse(data, rel)
    if etree.QName(node_root).localname.casefold() != "commandinterface":
        refuse("unsupported object file %s" % rel)
    self_reference = re.compile(
        r"^(?P<ns>\w+:)?(?P<kind>Subsystem)\.%s(?=\.|$)" % re.escape(name),
        re.IGNORECASE)
    for node in node_root.iter():
        if not isinstance(node.tag, str):
            continue
        if etree.QName(node.tag).localname.casefold() not in ("command",
                                                              "subsystem"):
            continue
        value = node.get("name")
        if not value or not re.match(r"^\w+\.\w+", value):
            continue
        parts = re.split(r"\.StandardCommand\.", value, maxsplit=1)
        head = parts[0]
        if self_reference.match(head):
            head = self_reference.sub(
                lambda found: (found.group("ns") or "") + found.group("kind")
                + "." + target, head, count=1)
        else:
            resolved = source_reference(head) if source_reference else None
            if resolved is None:
                refuse("unsupported CommandInterface reference: %s" % head)
            if resolved.get("Status"):
                refuse(resolved.get("Reason")
                       or "unsupported CommandInterface reference: %s" % head)
            head = resolved.get("Value") or head
        parts[0] = head
        node.set("name", ".StandardCommand.".join(parts))
    return etree.tostring(node_root, xml_declaration=False, encoding="UTF-8")


# PS 3696: every child name of an extraPackage kind is validated as ^\w+$.
IDENTIFIER = re.compile(r"^\w+$", re.UNICODE)
SUBSYSTEM_LEVEL_EXTRAS = ("Ext/CommandInterface.xml", "Ext/Help.xml")


def _object_tree(base, kind):
    """Every regular file under the object folder, (rel, abs); symlinks refused."""
    files = []
    for root_dir, dirs, names in os.walk(base, followlinks=False):
        for directory in dirs:
            full = os.path.join(root_dir, directory)
            if os.path.islink(full):
                refuse("%s source entry is a symbolic link: %s"
                       % (kind, full))
        for filename in names:
            full = os.path.join(root_dir, filename)
            info = os.lstat(full)
            if stat.S_ISLNK(info.st_mode):
                refuse("%s source entry is a symbolic link: %s"
                       % (kind, full))
            if not stat.S_ISREG(info.st_mode):
                refuse("%s source entry is not a regular file: %s"
                       % (kind, full))
            files.append((os.path.relpath(full, base).replace(os.sep, "/"),
                          full))
    return files


def _level_read(rel, folder, ext_dir, journal):
    return _read(os.path.join(folder, *rel.split("/")), journal, ext_dir,
                 required=False)


def _subsystem_strict(node):
    """PS 3857: strict leaves of a Subsystem descriptor."""
    local = etree.QName(node.tag).localname
    parent = node.getparent()
    if local == "Item" and parent is not None \
            and etree.QName(parent.tag).localname == "Content":
        return True
    if local == "CommandGroup":
        value = (node.xpath("string(.)") or "").strip()
        return value.lower().startswith("commandgroup.")
    return False


def _project_subsystem_xml(data, label, name, target, config_uuid,
                           source_reference, type_reference, style_reference):
    """Convert-CatalogXml for one Subsystem XML: strict leaves, then the generic walk."""
    import _cfe_transfer_children as children
    import _cfe_transfer_md as md_module
    root = _parse(data, label)
    known_kinds = {kind.casefold() for kind in md_module.CHILD_TYPE_DIR}
    strict = False
    for node in root.iter():
        if not isinstance(node.tag, str) or any(
                isinstance(child.tag, str) for child in node):
            continue
        if not _subsystem_strict(node):
            continue
        value = (node.xpath("string(.)") or "").strip()
        if not value:
            continue
        strict = True
        match = ROLE_REFERENCE.match(value)
        if match is None or match.group(1).casefold() not in known_kinds:
            refuse("unsupported metadata reference in %s: %s"
                   % (etree.QName(node.tag).localname, value))
        resolved = source_reference(value) if source_reference else None
        if resolved is None:
            refuse("unsupported metadata reference in %s: %s"
                   % (etree.QName(node.tag).localname, value))
        if resolved.get("Status"):
            refuse(resolved.get("Reason")
                   or "unsupported metadata reference in %s: %s"
                   % (etree.QName(node.tag).localname, value))
        _assign_inner_text(node, resolved.get("Value") or value)
    intermediate = (etree.tostring(root, xml_declaration=False,
                                   encoding="UTF-8") if strict else data)
    return children._project_document(
        intermediate, "Subsystem", name, target, config_uuid, label,
        source_reference=source_reference, type_reference=type_reference,
        style_reference=style_reference,
        skip_predicate=_subsystem_strict if strict else None)


def _project_command_interface(data, rel, name, target, source_reference,
                               type_reference, style_reference, config_uuid):
    """Convert-CatalogXml 3917-3930 for a CommandInterface root.

    PS converts it only when the root local name is CommandInterface (case
    insensitive); any other root is left to the generic projection, which still
    applies to every XML file of the set.
    """
    node_root = _parse(data, rel)
    projected = _project_subsystem_xml(
        etree.tostring(node_root, xml_declaration=False, encoding="UTF-8"),
        rel, name, target, config_uuid, source_reference, type_reference,
        style_reference)
    node_root = _parse(projected, rel)
    if etree.QName(node_root).localname.casefold() != "commandinterface":
        return projected
    self_reference = re.compile(
        r"^(?P<ns>\w+:)?(?P<kind>Subsystem)\.%s(?=\.|$)" % re.escape(name),
        re.IGNORECASE)
    for node in node_root.iter():
        if not isinstance(node.tag, str):
            continue
        if etree.QName(node.tag).localname not in ("Command", "Subsystem"):
            continue
        value = node.get("name")
        if not value or not re.match(r"^\w+\.\w+", value):
            continue
        parts = re.split(r"\.StandardCommand\.", value, maxsplit=1,
                         flags=re.IGNORECASE)
        head = parts[0]
        if self_reference.match(head):
            head = self_reference.sub(
                lambda found: (found.group("ns") or "") + found.group("kind")
                + "." + target, head, count=1)
        else:
            resolved = source_reference(head) if source_reference else None
            if resolved is None:
                refuse("unsupported CommandInterface reference: %s" % head)
            if resolved.get("Status"):
                refuse(resolved.get("Reason")
                       or "unsupported CommandInterface reference: %s" % head)
            head = resolved.get("Value") or head
        parts[0] = head
        node.set("name", ".StandardCommand.".join(parts))
    return etree.tostring(node_root, xml_declaration=False, encoding="UTF-8")


def _collect_subsystem_files(ext_dir, folder, root, journal, config_uuid,
                             name, target, source_reference, type_reference,
                             style_reference, files, expected, prefix="",
                             project_interface=False):
    """Get-CatalogFileSet recursion: exact expected files at every level."""
    import _cfe_transfer_children as children
    import _cfe_transfer_md as md_module
    version = root.get("version") or ""
    root_ns = etree.QName(root).namespace or ""
    level_files = {}
    for rel in SUBSYSTEM_LEVEL_EXTRAS:
        data = _level_read(rel, folder, ext_dir, journal)
        if data is not None:
            level_files[rel] = data
    # Help pages of this level are declared by Ext/Help.xml and copied verbatim;
    # project_help validates the names, the namespace and the DTD guard.
    for rel, full in _object_tree(folder, "Subsystem"):
        if not rel.startswith("Ext/Help/"):
            continue
        level_files[rel] = _read(full, journal, ext_dir, required=True)
    help_files = children.project_help(
        ext_dir, folder, name, "Subsystem", target, config_uuid, journal,
        level_files, source_reference=source_reference,
        type_reference=type_reference, style_reference=style_reference)
    for rel, data in help_files.items():
        files[prefix + rel] = data
        expected.add(prefix + rel)
    if "Ext/CommandInterface.xml" in level_files:
        rel = "Ext/CommandInterface.xml"
        files[prefix + rel] = (
            _project_command_interface(
                level_files[rel], prefix + rel, name, target,
                source_reference, type_reference, style_reference, config_uuid)
            if project_interface else
            _project_subsystem_xml(
                level_files[rel], prefix + rel, name, target, config_uuid,
                source_reference, type_reference, style_reference))
        expected.add(prefix + rel)
    element = next((child for child in root if isinstance(child.tag, str)),
                   None)
    for node in md_module.child_objects(element):
        if not isinstance(node.tag, str):
            continue
        if etree.QName(node.tag).namespace != root_ns \
                or etree.QName(node.tag).localname != "Subsystem":
            refuse("unsupported Subsystem child %s"
                   % etree.QName(node.tag).localname)
        child_name = children._child_name(node)
        if not IDENTIFIER.match(child_name or ""):
            refuse("unsupported Subsystem child name: %r" % (child_name,))
        rel = "%sSubsystems/%s.xml" % (prefix, child_name)
        data = _level_read("Subsystems/%s.xml" % child_name, folder, ext_dir,
                           journal)
        if data is None:
            refuse("missing or invalid child descriptor %s" % rel)
        child_root = _parse(data, rel)
        child_element = next((item for item in child_root
                              if isinstance(item.tag, str)), None)
        if (child_element is None
                or etree.QName(child_element.tag).localname != "Subsystem"
                or (etree.QName(child_element.tag).namespace or "") != root_ns
                or children._child_name(child_element) != child_name
                or (child_root.get("version") or "") != version):
            refuse("missing or invalid child descriptor %s" % rel)
        files[rel] = _project_subsystem_xml(
            data, rel, name, target, config_uuid, source_reference,
            type_reference, style_reference)
        expected.add(rel)
        _collect_subsystem_files(
            ext_dir, os.path.join(folder, "Subsystems", child_name), child_root,
            journal, config_uuid, name, target, source_reference,
            type_reference, style_reference, files, expected,
            prefix="%sSubsystems/%s/" % (prefix, child_name),
            project_interface=True)


def subsystem_payload(descriptor_root, ext_dir, name, target, config_uuid,
                      journal, prefix, source_reference, type_reference=None,
                      style_reference=None):
    """Subsystem: exact recursive file set, generic projection at every level."""
    import _cfe_transfer_children as children_module
    global children
    children = children_module
    base = os.path.join(ext_dir, "Subsystems", name)
    files = {}
    expected = set()
    _collect_subsystem_files(ext_dir, base, descriptor_root, journal,
                             config_uuid, name, target, source_reference,
                             type_reference, style_reference, files, expected,
                             project_interface=True)
    declared = {rel for rel in expected}
    for rel, full in _object_tree(base, "Subsystem"):
        if rel not in declared:
            refuse("unsupported Subsystem file %s" % rel)
    descriptor = _project_subsystem_xml(
        etree.tostring(descriptor_root, xml_declaration=False,
                       encoding="UTF-8"),
        "Subsystem descriptor", name, target, config_uuid, source_reference,
        type_reference, style_reference)
    return {"Descriptor": descriptor, "Files": files,
            "Nested": sorted(files)}


IS_MODULE = "Ext/Module.bsl"
IS_MODULE_RE = re.compile(r"^Ext/Module\.bsl$")
CHANNEL_NAME = re.compile(r"^\w+$", re.UNICODE)

EDS_MODULES = ("ManagerModule", "ObjectModule", "RecordSetModule",
               "RecordManagerModule")
EDS_MODULE_RE = re.compile(
    r"^Ext/(?:ManagerModule|ObjectModule|RecordSetModule|RecordManagerModule)"
    r"\.bsl$")
EDS_NESTED = ("Table", "Cube", "DimensionTable")
EDS_DIRS = {"Table": "Tables", "Cube": "Cubes",
            "DimensionTable": "DimensionTables"}
EDS_CHILD_ORDER = {
    "ExternalDataSource": ("Table", "Cube", "Function"),
    "Table": ("Field", "Form", "Command", "Template"),
    "Cube": ("DimensionTable", "Dimension", "Resource", "Form", "Command",
             "Template"),
    "DimensionTable": ("Field", "Form", "Command", "Template"),
}
EDS_OWNER_PATTERNS = {
    "ExternalDataSource": "ExternalDataSource(?:Table(?:Ref|Object|Manager|"
                          "List|RecordSet|RecordManager|RecordKey|Record)?|"
                          "CubesManager|Cube(?:Manager|RecordSet|Record|"
                          "Selection)?|TablesManager|Manager)?",
    "Table": "Table",
    "Cube": "Cube",
    "DimensionTable": "DimensionTable",
}
EDS_STRICT = re.compile(r"^(\w+)\.\w+(?:\.\w+\.\w+)*$")


def _object_child_names(element, root_ns, kind, order):
    """Declared ChildObjects entries: exact namespace, kind in the canonical order."""
    import _cfe_transfer_children as children
    names = []
    for node in md.child_objects(element):
        if not isinstance(node.tag, str):
            continue
        if etree.QName(node.tag).namespace != root_ns:
            refuse("unsupported %s child %s" % (kind, etree.QName(node.tag).localname))
        local = etree.QName(node.tag).localname
        if local not in order:
            refuse("unsupported %s child %s" % (kind, local))
        child_name = children._child_name(node)
        if not CHANNEL_NAME.match(child_name or ""):
            refuse("invalid %s child name: %r" % (local, child_name))
        names.append((local, child_name))
    return names


def _project_bsl_files(ext_dir, folder, journal, files, module_reference,
                       owner_id, target):
    import _cfe_transfer_form_bsl as form_bsl
    for rel in sorted(files):
        if not rel.endswith(".bsl"):
            continue
        bsl_file = form_bsl.BslFile.from_bytes(
            os.path.join(folder, *rel.split("/")), files[rel])
        if module_reference is None:
            continue
        files[rel] = bsl_file.render(module_reference(rel, bsl_file.lines))


def integration_service_payload(descriptor_root, ext_dir, name, target,
                                config_uuid, journal=None,
                                source_reference=None, type_reference=None,
                                style_reference=None, module_reference=None):
    r"""IntegrationService: descriptor with inline channels plus Ext/Module.bsl.

    PS 3649-3691: the only payload file is the optional module (``Help`` is NOT
    allowed for this kind); the canonical child list is exactly
    ``IntegrationServiceChannel`` with a ``^\w+$`` name (PS 3696/3704). Channel
    credentials stay inside the descriptor bytes: they are never logged, never
    resolved and never sent anywhere.
    """
    directory = KINDS["IntegrationService"]
    element = next((child for child in descriptor_root
                    if isinstance(child.tag, str)), None)
    if (element is None
            or etree.QName(element.tag).localname != "IntegrationService"
            or not element.get("uuid")):
        refuse("unsupported IntegrationService descriptor")
    root_ns = etree.QName(descriptor_root).namespace or ""
    _object_child_names(element, root_ns, "IntegrationService",
                        ("IntegrationServiceChannel",))
    base = os.path.join(ext_dir, directory, name)
    files = _inventory("IntegrationService", base, ext_dir, journal,
                       allow=IS_MODULE_RE)
    if IS_MODULE not in files and journal is not None:
        _read(os.path.join(base, *IS_MODULE.split("/")), journal, ext_dir,
              required=False)
    projected = _project_root(descriptor_root, "IntegrationService", name,
                              target, config_uuid, identity_md_only=True)
    projected_root = _parse(projected, "IntegrationService projection")
    import _cfe_transfer_xdto as xdto_module
    xdto_module._apply_reference(
        projected_root, name, target, source_reference, type_reference,
        kind="IntegrationService", style_reference=style_reference,
        leaf_only=True,
        kind_pattern=re.escape("IntegrationService(?:Channel)?(?:Manager)?"))
    _project_bsl_files(ext_dir, base, journal, files, module_reference,
                       "IntegrationService.%s" % name, target)
    return {"Descriptor": etree.tostring(projected_root,
                                         xml_declaration=False,
                                         encoding="UTF-8"),
            "Files": files}


def _eds_level(ext_dir, folder, root, kind, journal, config_uuid, name, target,
               source_reference, type_reference, style_reference,
               module_reference, files, expected, prefix, allow_help,
               nested, child_context=None):
    """One ExternalDataSource level: modules, optional Help, nested or inline."""
    level = {}
    for module in EDS_MODULES:
        rel = "Ext/%s.bsl" % module
        data = _read(os.path.join(folder, *rel.split("/")), journal, ext_dir,
                     required=False)
        if data is not None:
            level[rel] = data
    if allow_help:
        help_rel = "Ext/Help.xml"
        data = _read(os.path.join(folder, *help_rel.split("/")), journal,
                     ext_dir, required=False)
        if data is not None:
            level[help_rel] = data
        for rel, full in _object_tree(folder, kind):
            if rel.startswith("Ext/Help/"):
                level[rel] = _read(full, journal, ext_dir, required=True)
        import _cfe_transfer_children as children_module
        help_files = children_module.project_help(
            ext_dir, folder, name, kind, target, config_uuid, journal, level,
            source_reference=source_reference, type_reference=type_reference,
            style_reference=style_reference,
            projection=("ExternalDataSource", name, target))
        for rel, data in help_files.items():
            files[prefix + rel] = data
            expected.add(prefix + rel)
    helper_files = set()
    if child_context is not None:
        import _cfe_transfer_children as children
        # PS 4794-4800: every .bsl is projected with the root identity, including
        # the modules of Form/Template/Command children of this level.
        for helper, label in (
                (children.project_children, "form"),
                (children.project_templates, "template"),
                (children.project_commands, "command")):
            extra = {"common_module_ref":
                     child_context.get("common_module_ref"),
                     "style_reference": style_reference,
                     "source_reference": source_reference,
                     "type_reference": type_reference}
            if helper is not children.project_templates:
                # project_templates has no global_call_ref parameter.
                extra["global_call_ref"] = child_context.get("global_call_ref")
            # The helper expects the object's parent directory and its own
            # folder name; a nested level keeps its name (no rename).
            owner_dir = os.path.dirname(folder.rstrip(os.sep))
            owner_name = os.path.basename(folder.rstrip(os.sep))
            owner_target = target if not prefix else owner_name
            projected = helper(
                ext_dir, owner_dir, owner_name, kind, owner_target, "",
                root, config_uuid, child_context["pools"],
                child_context["cfg_dir"], journal, child_context["maps"],
                projection=("ExternalDataSource", name, target), **extra)
            if helper is children.project_templates:
                projected, _manifest = projected
            for rel, data in projected.items():
                level[rel] = data
                helper_files.add(rel)
    # The helper-produced .bsl files are already projected once (root identity);
    # only this level's own module files are projected here.
    own_modules = {rel: data for rel, data in level.items()
                   if rel not in helper_files}
    _project_bsl_files(ext_dir, folder, journal, own_modules, module_reference,
                       "%s.%s" % (kind, name), target)
    level.update(own_modules)
    for rel, data in level.items():
        if rel.startswith("Ext/Help"):
            continue
        files[prefix + rel] = data
        expected.add(prefix + rel)
    import _cfe_transfer_children as children
    version = root.get("version") or ""
    root_ns = etree.QName(root).namespace or ""
    element = next((child for child in root if isinstance(child.tag, str)),
                   None)
    for child_kind, child_name in _object_child_names(
            element, root_ns, kind, EDS_CHILD_ORDER[kind]):
        if child_kind in EDS_NESTED and not nested:
            rel = "%s%s/%s.xml" % (prefix, EDS_DIRS[child_kind], child_name)
            data = _read(os.path.join(folder, EDS_DIRS[child_kind],
                                      child_name + ".xml"),
                         journal, ext_dir, required=False)
            if data is None:
                refuse("missing or invalid child descriptor %s" % rel)
            child_root = _parse(data, rel)
            child_element = next((item for item in child_root
                                  if isinstance(item.tag, str)), None)
            if (child_element is None
                    or etree.QName(child_element.tag).localname != child_kind
                    or (etree.QName(child_element.tag).namespace or "") != root_ns
                    or children._child_name(child_element) != child_name
                    or (child_root.get("version") or "") != version):
                refuse("missing or invalid child descriptor %s" % rel)
            # Convert-CatalogXml descriptor=false: the nested name is never renamed.
            # PS Get-RootMetadataProjection: every nested XML is converted with the
            # ROOT kind/name/target (descriptor=false keeps the nested name).
            files[rel] = _project_document_identity(
                data, rel, "ExternalDataSource", name, target, config_uuid,
                source_reference, type_reference, style_reference)
            expected.add(rel)
            _eds_level(ext_dir, os.path.join(folder, EDS_DIRS[child_kind],
                                             child_name),
                       child_root, child_kind, journal, config_uuid, name,
                       target, source_reference, type_reference,
                       style_reference, module_reference, files, expected,
                       prefix="%s%s/%s/" % (prefix, EDS_DIRS[child_kind],
                                            child_name),
                       allow_help=True, nested=False,
                       child_context=child_context)


def _project_document_identity(data, label, kind, name, target, config_uuid,
                               source_reference, type_reference,
                               style_reference):
    """Whole-document projection (uuid/XR identities) without any Name rename."""
    import _cfe_transfer_children as children_module
    return children_module._project_document(
        data, kind, name, target, config_uuid, label,
        source_reference=source_reference, type_reference=type_reference,
        style_reference=style_reference, skip_predicate=None)


def external_data_source_payload(descriptor_root, ext_dir, name, target,
                                 config_uuid, journal=None,
                                 source_reference=None, type_reference=None,
                                 style_reference=None, module_reference=None,
                                 prefix="", cfg_dir="", pools=None, maps=None,
                                 common_module_ref=None, global_call_ref=None):
    r"""ExternalDataSource: four modules at the root, recursive table/cube levels.

    PS 3669-3673: the root and every ``Table``/``Cube``/``DimensionTable`` level
    carries the four optional modules; PS 3676-3691 allows ``Help`` only on the
    DESCENDANT levels (``-not $child`` is false at the root call, true inside the
    recursion), so the source root has no Help.
    """
    directory = KINDS["ExternalDataSource"]
    element = next((child for child in descriptor_root
                    if isinstance(child.tag, str)), None)
    if (element is None
            or etree.QName(element.tag).localname != "ExternalDataSource"
            or not element.get("uuid")):
        refuse("unsupported ExternalDataSource descriptor")
    base = os.path.join(ext_dir, directory, name)
    files = {}
    expected = set()
    context = None
    if pools is not None and maps is not None:
        context = {"pools": pools, "cfg_dir": cfg_dir, "maps": maps,
                   "common_module_ref": common_module_ref,
                   "global_call_ref": global_call_ref}
    _eds_level(ext_dir, base, descriptor_root, "ExternalDataSource", journal,
               config_uuid, name, target, source_reference, type_reference,
               style_reference, module_reference, files, expected, "",
               allow_help=False, nested=False, child_context=context)
    for rel, data in children_module_tree(base, "ExternalDataSource"):
        if rel not in expected:
            refuse("unsupported ExternalDataSource file %s" % rel)
    descriptor = _project_document_identity(
        etree.tostring(descriptor_root, xml_declaration=False,
                       encoding="UTF-8"),
        "ExternalDataSource descriptor", "ExternalDataSource", name, target,
        config_uuid, source_reference, type_reference, style_reference)
    return {"Descriptor": descriptor, "Files": files,
            "Nested": sorted(files)}


def children_module_tree(base, kind):
    return _object_tree(base, kind)


def command_group_payload(ext_dir, name, target, config_uuid, cfg_version,
                          journal=None, source_reference=None,
                          type_reference=None):
    """CommandGroup entry point: descriptor with generic reference leaves."""
    return flat_payload("CommandGroup", ext_dir, name, target, config_uuid,
                        cfg_version, journal=journal,
                        source_reference=source_reference,
                        type_reference=type_reference)


def document_numerator_payload(ext_dir, name, target, config_uuid, cfg_version,
                               journal=None):
    """DocumentNumerator entry point: descriptor only, no payload files."""
    return flat_payload("DocumentNumerator", ext_dir, name, target,
                        config_uuid, cfg_version, journal=journal)


def constant_payload(ext_dir, name, target, config_uuid, cfg_version,
                     journal=None, source_reference=None, type_reference=None,
                     module_reference=None):
    """Constant entry point: descriptor references and the optional modules."""
    return flat_payload("Constant", ext_dir, name, target, config_uuid,
                        cfg_version, journal=journal,
                        source_reference=source_reference,
                        type_reference=type_reference,
                        module_reference=module_reference)


def functional_option_payload(ext_dir, name, target, config_uuid, cfg_version,
                              journal=None, source_reference=None):
    """FunctionalOption entry point: descriptor with projected Location/Content."""
    return flat_payload("FunctionalOption", ext_dir, name, target, config_uuid,
                        cfg_version, journal=journal,
                        source_reference=source_reference)


def functional_options_parameter_payload(ext_dir, name, target, config_uuid,
                                         cfg_version, journal=None,
                                         source_reference=None):
    """FunctionalOptionsParameter entry point: descriptor with projected Use."""
    return flat_payload("FunctionalOptionsParameter", ext_dir, name, target,
                        config_uuid, cfg_version, journal=journal,
                        source_reference=source_reference)


def event_subscription_payload(ext_dir, name, target, config_uuid, cfg_version,
                               journal=None, handler_reference=None,
                               source_reference=None):
    """EventSubscription entry point: descriptor, handler and Source projection."""
    return flat_payload("EventSubscription", ext_dir, name, target, config_uuid,
                        cfg_version, journal=journal,
                        handler_reference=handler_reference,
                        source_reference=source_reference)
