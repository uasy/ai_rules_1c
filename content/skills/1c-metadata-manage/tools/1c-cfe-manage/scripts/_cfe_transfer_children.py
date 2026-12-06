#!/usr/bin/env python3
# cfe-transfer — own-parent child files (stage 1: Form children).
#
# Canonical PS Get-RootMetadataProjection (4747–4888) projects child files through
# the generic Convert-CatalogXml call with the OWNER as source and target, so child
# names are preserved, the owner descriptor is not mutated and child modules are
# projected without a child context. The borrowed-owner child plan
# (Get-CatalogChildPlan 4175–4252) is a separate, later stage.
#
# Licence: NOTICE.md of the skill.

import hashlib
import os
import re

from lxml import etree

import _cfe_transfer_flat as flat
import _cfe_transfer_form_bsl as form_bsl
import _cfe_transfer_md as md
import _cfe_transfer_root as root_module

# Get-ObjectChildOrder: the child tags that carry external files per owner kind.
CHILD_ORDER = {
    "Catalog": ("Attribute", "TabularSection", "Form", "Template", "Command"),
    "Enum": ("EnumValue", "Form", "Template", "Command"),
    "SettingsStorage": ("Form", "Template"),
    "FilterCriterion": ("Form", "Command"),
    "DocumentJournal": ("Column", "Form", "Template", "Command"),
    "Report": ("Attribute", "TabularSection", "Form", "Template", "Command"),
    "DataProcessor": ("Attribute", "TabularSection", "Form", "Template", "Command"),
    # Get-ObjectChildOrder: Document puts Form before TabularSection.
    "Document": ("Attribute", "Form", "TabularSection", "Template", "Command"),
    "ExchangePlan": ("Attribute", "TabularSection", "Form", "Template",
                     "Command"),
    "ChartOfCharacteristicTypes": ("Attribute", "TabularSection", "Form",
                                   "Template", "Command"),
    # Get-ObjectChildOrder: the accounting flags sit before the forms.
    "ChartOfAccounts": ("Attribute", "TabularSection", "AccountingFlag",
                        "ExtDimensionAccountingFlag", "Form", "Template",
                        "Command"),
    "ChartOfCalculationTypes": ("Attribute", "TabularSection", "Form",
                                "Template", "Command"),
    # Get-ObjectChildOrder: registers declare their fields before the forms.
    "InformationRegister": ("Resource", "Attribute", "Dimension", "Form",
                            "Template", "Command"),
    "AccumulationRegister": ("Resource", "Attribute", "Dimension", "Form",
                             "Template", "Command"),
    "AccountingRegister": ("Dimension", "Resource", "Attribute", "Form",
                           "Template", "Command"),
    "CalculationRegister": ("Resource", "Attribute", "Dimension",
                            "Recalculation", "Form", "Template", "Command"),
    "BusinessProcess": ("Attribute", "TabularSection", "Form", "Template",
                        "Command"),
    "Task": ("Attribute", "TabularSection", "Form", "Template",
             "AddressingAttribute", "Command"),
    # Get-ObjectChildOrder 2064-2069: the external data source levels.
    "ExternalDataSource": ("Table", "Cube", "Function"),
    "Table": ("Field", "Form", "Command", "Template"),
    "Cube": ("DimensionTable", "Dimension", "Resource", "Form", "Command",
             "Template"),
    "DimensionTable": ("Field", "Form", "Command", "Template"),
}

# PS Convert-CatalogXml $kind patterns for the owner kinds that carry form children.
_OWNER_PATTERN = {
    "Role": "Role",
    "Subsystem": "Subsystem",
    # PS 3803: the Enum case is explicit (Ref/Manager/List, no Object).
    "Enum": "Enum(?:Ref|Manager|List)?",
    "ExternalDataSource": "ExternalDataSource(?:Table(?:Ref|Object|Manager|List|"
                          "RecordSet|RecordManager|RecordKey|Record)?|"
                          "CubesManager|Cube(?:Manager|RecordSet|Record|"
                          "Selection)?|TablesManager|Manager)?",
    "Table": "Table",
    "Cube": "Cube",
    "DimensionTable": "DimensionTable",
    "Catalog": "Catalog(?:Ref|Object|Manager|Selection|List|TabularSectionRow|"
               "TabularSection)?",
    "SettingsStorage": "SettingsStorage(?:Manager)?",
    "FilterCriterion": "FilterCriterion(?:Manager|List)?",
    "DocumentJournal": "DocumentJournal(?:Manager|RecordSet|RecordManager|"
                       "RecordKey|Record|Selection|List)?",
    "Report": "Report(?:Object|Manager|TabularSectionRow|TabularSection)?",
    "DataProcessor": "DataProcessor(?:Object|Manager|TabularSectionRow|"
                     "TabularSection)?",
    "Document": "Document(?:Ref|Object|Manager|Selection|List|"
                "TabularSectionRow|TabularSection)?",
    "ExchangePlan": "ExchangePlan(?:Ref|Object|Manager|Selection|List|"
                    "TabularSectionRow|TabularSection|RoutePointRef)?",
    "ChartOfCharacteristicTypes": "(?:Characteristic|"
                                  "ChartOfCharacteristicTypes(?:Ref|Object|"
                                  "Manager|Selection|List|TabularSectionRow|"
                                  "TabularSection)?)",
    "ChartOfAccounts": "ChartOfAccounts(?:Ref|Object|Manager|Selection|"
                       "List|TabularSectionRow|TabularSection|"
                       "ExtDimensionTypesRow|ExtDimensionTypes)?",
    "ChartOfCalculationTypes": "(?:ChartOfCalculationTypes(?:Ref|Object|"
                               "Manager|Selection|List|TabularSectionRow|"
                               "TabularSection)?|(?:Base|Displacing|"
                               "Leading)CalculationTypes(?:Row)?)",
    "InformationRegister": "InformationRegister(?:Manager|RecordSet|"
                           "RecordManager|RecordKey|Record|Selection|List)?",
    "AccumulationRegister": "AccumulationRegister(?:Manager|RecordSet|"
                            "RecordManager|RecordKey|Record|Selection|List)?",
    "AccountingRegister": "AccountingRegister(?:Manager|RecordSet|"
                          "RecordManager|RecordKey|Record|Selection|List|"
                          "ExtDimensions)?",
    "CalculationRegister": "(?:CalculationRegister(?:Manager|RecordSet|"
                           "RecordManager|RecordKey|Record|Selection|List)?|"
                           "RecalculationsManager)",
    "BusinessProcess": "BusinessProcess(?:Ref|Object|Manager|Selection|List|"
                       "TabularSectionRow|TabularSection|RoutePointRef)?",
    "Task": "Task(?:Ref|Object|Manager|Selection|List|TabularSectionRow|"
            "TabularSection|RoutePointRef)?",
}

TEMPLATE_PAYLOAD = {"SpreadsheetDocument": "Template.xml",
                    "DataCompositionSchema": "Template.xml",
                    "TextDocument": "Template.txt",
                    "BinaryData": "Template.bin"}
TEMPLATE_VALIDATOR = {"DataCompositionSchema": "skd",
                      "SpreadsheetDocument": "mxl"}
FORM_BODY = "Ext/Form.xml"
FORM_MODULE = "Ext/Form/Module.bsl"
_LOGFORM_NS = "http://v8.1c.ru/8.3/xcf/logform"
_XR_NS = "http://v8.1c.ru/8.3/xcf/readable"
_CHILD_NAME = re.compile(r"^\w+$")


class ChildRefusal(Exception):
    pass


def refuse(reason):
    raise ChildRefusal(reason)


def _path(root, *parts):
    return os.path.join(root, *parts)


def _read(path, journal, root, required=True):
    if journal is not None:
        data = flat._read(path, journal, root, required=required)
    elif required:
        if not os.path.isfile(path):
            refuse("child file is missing: %s" % path)
        with open(path, "rb") as handle:
            data = handle.read()
    else:
        data = None
        if os.path.isfile(path):
            with open(path, "rb") as handle:
                data = handle.read()
    return data


def _child_name(node):
    """Get-MdChildName: MD Properties/Name raw InnerText, else trimmed text.

    ``xpath('string(.)')`` is XML InnerText: comment content is excluded while a
    comment tail between text nodes is included, exactly like .NET InnerText.
    """
    props = next((c for c in node if isinstance(c.tag, str)
                  and (etree.QName(c.tag).namespace or "") == md.MD_NS
                  and etree.QName(c.tag).localname == "Properties"), None)
    if props is not None:
        name_node = next((c for c in props if isinstance(c.tag, str)
                          and (etree.QName(c.tag).namespace or "") == md.MD_NS
                          and etree.QName(c.tag).localname == "Name"), None)
        if name_node is not None:
            return name_node.xpath("string(.)")
    return (node.xpath("string(.)") or "").strip()


def child_names(descriptor_root, owner_kind, ext_dir, journal):
    """Declared ``Form`` child names in document order (Get-MdChildName: trimmed text)."""
    element = next((c for c in descriptor_root if isinstance(c.tag, str)), None)
    if element is None:
        refuse("%s descriptor has no element" % owner_kind)
    children = flat._md_exact_child(element, "ChildObjects")
    if children is None:
        return []
    names = []
    for node in children:
        if not isinstance(node.tag, str):
            continue
        if etree.QName(node.tag).localname != "Form":
            continue
        name = _child_name(node)
        if not _CHILD_NAME.match(name):
            refuse("invalid %s child name: %s" % (owner_kind, name))
        names.append(name)
    return names


def form_files(ext_dir, owner_dir, owner_name, journal, declared,
               child_scan=False):
    """Every declared form child file: descriptor, body and optional module.

    ``child_scan`` mirrors ``Get-CatalogFileSet ... -child``: only the selected
    child's descriptor and payload folder are inventoried, so an unselected
    sibling never constrains the borrowed-owner child plan.
    """
    base = _path(ext_dir, owner_dir, owner_name)
    result = {}
    for name in declared:
        descriptor_rel = "Forms/%s.xml" % name
        body_rel = "Forms/%s/%s" % (name, FORM_BODY)
        module_rel = "Forms/%s/%s" % (name, FORM_MODULE)
        descriptor = _read(_path(base, *descriptor_rel.split("/")), journal,
                           ext_dir, required=True)
        if descriptor is None:
            refuse("missing form child descriptor: %s" % descriptor_rel)
        body = _read(_path(base, *body_rel.split("/")), journal, ext_dir,
                     required=True)
        if body is None:
            refuse("missing form child body: %s" % body_rel)
        module = _read(_path(base, *module_rel.split("/")), journal, ext_dir,
                       required=False)
        result[descriptor_rel] = descriptor
        result[body_rel] = body
        if module is not None:
            result[module_rel] = module
    forms_dir = _path(base, "Forms")
    if child_scan:
        # PS Get-CatalogFileSet 3766-3775 scans only the selected child's SOURCE
        # folder: an extra SOURCE payload file is a canonical rejection. Extra
        # files already present in the CONFIGURATION target are a different,
        # non-source surface and are not rejected here.
        for name in declared:
            child_dir = _path(forms_dir, name)
            if not os.path.isdir(child_dir):
                continue
            for root_dir, dirs, names in os.walk(child_dir):
                dirs.sort()
                for filename in sorted(names):
                    full = os.path.join(root_dir, filename)
                    rel = "Forms/%s/%s" % (
                        name,
                        os.path.relpath(full, child_dir).replace(os.sep, "/"))
                    if rel not in result:
                        refuse("unsupported form child file %s" % rel)
        return result
    if os.path.isdir(forms_dir):
        allowed = set(result)
        for root_dir, dirs, names in os.walk(forms_dir):
            dirs.sort()
            for filename in sorted(names):
                full = os.path.join(root_dir, filename)
                rel = "Forms/" + os.path.relpath(full, forms_dir).replace(
                    os.sep, "/")
                if rel not in allowed:
                    refuse("unsupported form child file %s" % rel)
    return result


def template_names(descriptor_root, owner_kind, ext_dir, journal):
    """Declared ``Template`` child names in document order."""
    element = next((c for c in descriptor_root if isinstance(c.tag, str)), None)
    if element is None:
        refuse("%s descriptor has no element" % owner_kind)
    children = flat._md_exact_child(element, "ChildObjects")
    if children is None:
        return []
    names = []
    for node in children:
        if not isinstance(node.tag, str):
            continue
        if etree.QName(node.tag).localname != "Template":
            continue
        name = _child_name(node)
        if not _CHILD_NAME.match(name):
            refuse("invalid %s child name: %s" % (owner_kind, name))
        names.append(name)
    return names


def project_templates(ext_dir, owner_dir, owner_name, owner_kind,
                      owner_target, prefix, descriptor_root, config_uuid,
                      pools, cfg_dir, journal, maps, root_own=None,
                      root_provisional=None, root_bindings=None,
                      root_source_ids=None, common_module_ref=None,
                      style_reference=None, source_reference=None,
                      only=None,
                     projection=None,
                      type_reference=None):
    """Own-parent Template children: descriptor projected, payload byte-copied.

    Template payloads are canonical ``Copy`` objects (PS 4800/4859): never
    uuid/reference-projected and compared byte-exact. A DataCompositionSchema
    payload is additionally validated by Get-SkdTransferIssue with the owner as
    self context. Returns ({rel: bytes}, {payload_rel: "skd"|"mxl"}).
    """
    proj_kind, proj_name, proj_target = projection or (
        owner_kind, owner_name, owner_target)
    import _cfe_transfer_template as template
    declared = template_names(descriptor_root, owner_kind, ext_dir, journal)
    if only is not None:
        # Get-CatalogFileSet ... $child: an unselected sibling is outside the set.
        declared = [name for name in declared if name in only]
    base = _path(ext_dir, owner_dir, owner_name)
    files = {}
    manifest = {}
    for name in declared:
        descriptor_rel = "Templates/%s.xml" % name
        descriptor_path = _path(base, *descriptor_rel.split("/"))
        descriptor = _read(descriptor_path, journal, ext_dir, required=True)
        if descriptor is None:
            refuse("missing template child descriptor: %s" % descriptor_rel)
        descriptor_root = flat._parse(descriptor, descriptor_rel)
        descriptor_element = next(
            (c for c in descriptor_root if isinstance(c.tag, str)), None)
        props = (md.md_props(descriptor_element)
                 if descriptor_element is not None else None)
        type_node = (md.md_prop(props, "TemplateType")
                     if props is not None else None)
        if type_node is None or not (type_node.text or "").strip():
            refuse("template descriptor has no TemplateType: %s"
                   % descriptor_rel)
        template_type = (type_node.text or "").strip()
        payload_name = TEMPLATE_PAYLOAD.get(template_type)
        if payload_name is None:
            refuse("unsupported template type %s for %s"
                   % (template_type, name))
        payload_rel = "Templates/%s/Ext/%s" % (name, payload_name)
        payload_path = _path(base, *payload_rel.split("/"))
        payload = _read(payload_path, journal, ext_dir, required=True)
        if payload is None:
            refuse("template payload is missing: %s" % payload_rel)
        if template_type == "DataCompositionSchema":
            root = flat._parse(payload, payload_rel)
            issue = template.skd_transfer_issue(
                root, "%s.%s" % (proj_kind, proj_name), proj_target,
                prefix, payload_rel, root_own=root_own,
                root_provisional=root_provisional,
                root_bindings=root_bindings, root_source_ids=root_source_ids,
                pools=pools, cfg_dir=cfg_dir, journal=journal)
            if issue.get("Status"):
                refuse("%s: %s" % (payload_rel, issue.get("Reason")))
            manifest[payload_rel] = "skd"
        elif template_type == "SpreadsheetDocument":
            manifest[payload_rel] = "mxl"
        projected = _project_document(
            descriptor, proj_kind, proj_name, proj_target, config_uuid,
            descriptor_rel, source_reference=source_reference,
            type_reference=type_reference, style_reference=style_reference)
        files[descriptor_rel] = projected
        files[payload_rel] = payload
    templates_dir = _path(base, "Templates")
    if os.path.isdir(templates_dir):
        allowed = set(files)
        scoped = None
        if only is not None:
            scoped = {"Templates/%s.xml" % name for name in only}
            scoped |= {"Templates/%s/" % name for name in only}
        for root_dir, dirs, names in os.walk(templates_dir):
            dirs.sort()
            for filename in sorted(names):
                full = os.path.join(root_dir, filename)
                rel = "Templates/" + os.path.relpath(
                    full, templates_dir).replace(os.sep, "/")
                if rel in allowed:
                    continue
                if scoped is not None and not (
                        rel in scoped
                        or any(rel.startswith(prefix)
                               for prefix in scoped if prefix.endswith("/"))):
                    # A sibling outside the selected child is not an error.
                    continue
                refuse("unsupported template child file %s" % rel)
    return files, manifest


def project_commands(ext_dir, owner_dir, owner_name, owner_kind, owner_target,
                     prefix, descriptor_root, config_uuid, pools, cfg_dir,
                     journal, maps, common_module_ref=None,
                     style_reference=None, source_reference=None,
                     projection=None, only=None,
                     type_reference=None, global_call_ref=None):
    """Own-parent Command children (file-based; inline nodes emit module only)."""
    proj_kind, proj_name, proj_target = projection or (
        owner_kind, owner_name, owner_target)
    import _cfe_transfer_root as root_module_alias
    import _cfe_transfer_form_bsl as form_bsl_module
    element = next((c for c in descriptor_root if isinstance(c.tag, str)), None)
    if element is None:
        refuse("%s descriptor has no element" % owner_kind)
    children = flat._md_exact_child(element, "ChildObjects")
    nodes = []
    if children is not None:
        for node in children:
            if isinstance(node.tag, str) \
                    and etree.QName(node.tag).localname == "Command":
                nodes.append(node)
    base = _path(ext_dir, owner_dir, owner_name)
    files = {}
    for node in nodes:
        name = _child_name(node)
        if only is not None and name not in only:
            # Get-CatalogFileSet ... $child: a sibling is outside the set.
            continue
        if not _CHILD_NAME.match(name):
            refuse("invalid %s child name: %s" % (owner_kind, name))
        inline = any(isinstance(c.tag, str) for c in node)
        module_rel = "Commands/%s/Ext/CommandModule.bsl" % name
        descriptor_rel = "Commands/%s.xml" % name
        module = _read(_path(base, *module_rel.split("/")), journal, ext_dir,
                       required=True)
        if module is None:
            refuse("missing command module: %s" % module_rel)
        sidecar = _read(_path(base, *descriptor_rel.split("/")), journal,
                        ext_dir, required=not inline)
        if inline and sidecar is not None:
            refuse("unsupported command child file %s" % descriptor_rel)
        if not inline and sidecar is None:
            refuse("missing command descriptor: %s" % descriptor_rel)
        if not inline:
            files[descriptor_rel] = _project_document(
                sidecar, proj_kind, proj_name, proj_target, config_uuid,
                descriptor_rel, source_reference=source_reference,
                type_reference=type_reference,
                style_reference=style_reference)
        service = _path(base, *module_rel.split("/"))
        bsl_file = form_bsl_module.BslFile.from_bytes(service, module)
        projected = root_module_alias.root_projection(
            bsl_file.lines, prefix, "%s.%s" % (proj_kind, proj_name),
            proj_target, {}, maps.get("object_targets"),
            maps.get("functional_options"), maps.get("enum_values"),
            maps.get("global_methods"), maps.get("references"),
            maps.get("data_aliases"), common_module_ref=common_module_ref,
            rename_declarations=False, rename_global_calls=False,
            global_call_ref=global_call_ref, shadow_locals=True)
        if projected["Issue"]:
            refuse("%s: %s" % (module_rel, projected["Issue"]))
        files[module_rel] = (bsl_file.render(projected["Lines"])
                             if projected["Lines"] != bsl_file.lines
                             else module)
    commands_dir = _path(base, "Commands")
    if os.path.isdir(commands_dir):
        allowed = set(files)
        scoped = ({"Commands/%s.xml" % name for name in only}
                  | {"Commands/%s/" % name for name in only}
                  ) if only is not None else None
        for root_dir, dirs, names in os.walk(commands_dir):
            dirs.sort()
            for filename in sorted(names):
                full = os.path.join(root_dir, filename)
                rel = "Commands/" + os.path.relpath(full, commands_dir).replace(
                    os.sep, "/")
                if rel in allowed:
                    continue
                if scoped is not None and not (
                        rel in scoped
                        or any(rel.startswith(prefix)
                               for prefix in scoped if prefix.endswith("/"))):
                    continue
                refuse("unsupported command child file %s" % rel)
    return files


HELP_NS = "http://v8.1c.ru/8.3/xcf/extrnprops"
HELP_PAGE = re.compile(r"^[\w-]+$")


def project_help(ext_dir, owner_dir, owner_name, owner_kind, owner_target,
                 config_uuid, journal, files, source_reference=None,
                 type_reference=None, style_reference=None, projection=None):
    """Optional Help.xml: local-name Page (no namespace guard), raw InnerText.

    ``files`` is the kind inventory; only Help entries are returned so the caller
    can update its projected files without overwriting them with raw inventory.
    """
    help_rel = "Ext/Help.xml"
    if help_rel not in files:
        for rel in sorted(files):
            if rel.startswith("Ext/Help"):
                refuse("unsupported help file %s" % rel)
        return {}
    root = flat._parse(files[help_rel], help_rel)
    if (etree.QName(root).localname != "Help"
            or (etree.QName(root).namespace or "") != HELP_NS):
        refuse("unsupported help descriptor")
    pages = []
    for child in root:
        if not isinstance(child.tag, str):
            continue
        if etree.QName(child.tag).localname != "Page":
            refuse("unsupported help page element %s"
                   % etree.QName(child.tag).localname)
        name = child.xpath("string(.)") or ""
        if not HELP_PAGE.match(name):
            refuse("unsupported help page %s" % name)
        pages.append(name)
    for page in pages:
        rel = "Ext/Help/%s.html" % page
        if rel not in files:
            refuse("missing help page %s" % rel)
    allowed = {"Ext/Help.xml"} | {"Ext/Help/%s.html" % page for page in pages}
    for rel in sorted(files):
        if rel.startswith("Ext/Help"):
            if rel not in allowed:
                refuse("unsupported help file %s" % rel)
    proj_kind, proj_name, proj_target = projection or (
        owner_kind, owner_name, owner_target)
    out = {help_rel: _project_document(
        files[help_rel], proj_kind, proj_name, proj_target, config_uuid,
        help_rel, source_reference=source_reference,
        type_reference=type_reference, style_reference=style_reference)}
    for page in pages:
        rel = "Ext/Help/%s.html" % page
        out[rel] = files[rel]
    return out


def _apply_form_aliases(root, child_context, label):
    """Convert-CatalogXml child walk: form path leaves typed as the owner object.

    PS 3838-3845 resolves ``alias.field[.column]`` through
    ``Resolve-FormOwnerDataPath`` before the generic leaf dispatch.
    """
    import _cfe_transfer_form_diff as form_diff
    aliases = child_context.get("Aliases") or ()
    resolve = child_context.get("Resolve")
    if not aliases or resolve is None:
        return
    pattern = re.compile(r"^(\w+)\.(\w+)(?:\.(\w+))?$", re.UNICODE)
    for node in root.iter():
        if not isinstance(node.tag, str) or any(
                isinstance(child.tag, str) for child in node):
            continue
        if not form_diff.FORM_PATH_TAGS.search(
                etree.QName(node.tag).localname):
            continue
        value = "".join(node.itertext()).strip()
        match = pattern.match(value)
        if match is None:
            continue
        alias, field, column = match.group(1), match.group(2), match.group(3)
        if alias.lower() not in aliases:
            continue
        resolved = resolve(alias, field, column)
        if resolved.get("Status"):
            refuse("%s: %s" % (resolved["Status"],
                               resolved.get("Reason") or label))
        if resolved.get("Value"):
            import _cfe_transfer_xdto as _xdto
            _xdto._assign_text(node, resolved["Value"], True)


def _project_document(data, owner_kind, owner_name, owner_target, config_uuid,
                      label, source_reference=None, type_reference=None,
                      style_reference=None, child_context=None,
                      skip_predicate=None):
    """Convert-CatalogXml with the owner as source: uuid re-key, no Name rename.

    The document root is the object element itself (an empty ``<Form/>`` is
    valid); ownership markers are removed only in the MD namespace; the shared
    leaf walk resolves metadata/type/style references exactly once.
    """
    root = flat._parse(data, label)
    for node in list(root.iter()):
        if not isinstance(node.tag, str):
            continue
        if etree.QName(node.tag).localname not in ("ObjectBelonging",
                                                   "ExtendedConfigurationObject"):
            continue
        if (etree.QName(node.tag).namespace or "") != md.MD_NS:
            continue
        parent = node.getparent()
        if parent is not None:
            parent.remove(node)
    for node in root.iter():
        if not isinstance(node.tag, str) or not node.get("uuid"):
            continue
        node.set("uuid", md.metadata_transfer_uuid(
            etree.QName(node.tag).localname, node.get("uuid"), config_uuid))
    pattern = _OWNER_PATTERN[owner_kind]
    self_re = re.compile(
        r"^(?P<ns>\w+:)?(?P<kind>%s\.)%s(?=\.|$)" % (pattern,
                                                     re.escape(owner_name)),
        re.IGNORECASE)
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        if etree.QName(node.tag).localname != "GeneratedType" \
                or (etree.QName(node.tag).namespace or "") != _XR_NS:
            continue
        generated = node.get("name") or ""
        rewritten = self_re.sub(
            lambda match: (match.group("ns") or "") + match.group("kind")
            + owner_target, generated, count=1)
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
    import _cfe_transfer_xdto as _xdto
    if child_context is not None:
        _apply_form_aliases(root, child_context, label)
    skip_nodes = None
    if skip_predicate is not None:
        # A caller that resolved canonical strict leaves once marks them so the
        # generic walk cannot resolve the same leaf a second time.
        skip_nodes = {node for node in root.iter()
                      if isinstance(node.tag, str) and skip_predicate(node)}
    _xdto._apply_reference(
        root, owner_name, owner_target, source_reference, type_reference,
        kind=owner_kind, style_reference=style_reference, leaf_only=True,
        kind_pattern=_OWNER_PATTERN[owner_kind], skip_nodes=skip_nodes)
    return etree.tostring(root, xml_declaration=False, encoding="UTF-8")


def _check_body_guard(body, owner_kind, version):
    """PS 4867–4880: the logform ns/version/BaseForm guard is extraPackage-only."""
    if owner_kind not in ("SettingsStorage", "FilterCriterion",
                          "DocumentJournal"):
        return
    root = flat._parse(body, "child form body")
    if (etree.QName(root).localname != "Form"
            or (etree.QName(root).namespace or "") != _LOGFORM_NS
            or (root.get("version") or "") != version):
        refuse("unsupported form body of %s child" % owner_kind)
    for child in root:
        if isinstance(child.tag, str) \
                and etree.QName(child.tag).localname == "BaseForm":
            refuse("form body contains a borrowed BaseForm")


def project_children(ext_dir, owner_dir, owner_name, owner_kind, owner_target,
                     prefix, descriptor_root, config_uuid, pools, cfg_dir,
                     journal, maps, common_module_ref=None,
                     style_reference=None, global_call_ref=None,
                     source_reference=None, type_reference=None, only=None,
                     child_context=None, projection=None):
    """Declared form children projected the own-parent way; returns {rel: bytes}.

    ``projection`` (kind, name, target) overrides the OWNER identity used for the
    XML/BSL self references only: a nested ExternalDataSource level enumerates its
    children with its own kind (child order/files) but every projected reference
    belongs to the root object, exactly like PS Get-RootMetadataProjection with
    ``$entry.Type``/``$entry.Name``/``$target`` and descriptor=false.
    """
    proj_kind, proj_name, proj_target = projection or (
        owner_kind, owner_name, owner_target)
    # ``only`` limits the inventory to named children; ``child_context`` adds the
    # borrowed-child form alias walk (PS 3838-3845, 4124-4129).
    declared = child_names(descriptor_root, owner_kind, ext_dir, journal)
    if only is not None:
        declared = [name for name in declared if name in only]
    files = form_files(ext_dir, owner_dir, owner_name, journal, declared,
                       child_scan=only is not None)
    version = descriptor_root.get("version") or ""
    for name in declared:
        descriptor_rel = "Forms/%s.xml" % name
        body_rel = "Forms/%s/%s" % (name, FORM_BODY)
        module_rel = "Forms/%s/%s" % (name, FORM_MODULE)
        descriptor = _project_document(
            files[descriptor_rel], proj_kind, proj_name, proj_target,
            config_uuid, descriptor_rel, source_reference=source_reference,
            type_reference=type_reference, style_reference=style_reference,
            child_context=child_context)
        parsed = flat._parse(descriptor, descriptor_rel)
        element = next((c for c in parsed if isinstance(c.tag, str)), None)
        if (element is not None
                and etree.QName(element.tag).localname != "Form"):
            refuse("unexpected child descriptor type in %s" % descriptor_rel)
        body = files[body_rel]
        _check_body_guard(body, owner_kind, version)
        files[descriptor_rel] = descriptor
        files[body_rel] = _project_document(
            body, proj_kind, proj_name, proj_target, config_uuid, body_rel,
            source_reference=source_reference, type_reference=type_reference,
            style_reference=style_reference, child_context=child_context)
        if module_rel in files:
            service = _path(ext_dir, owner_dir, owner_name,
                            *module_rel.split("/"))
            bsl_file = form_bsl.BslFile.from_bytes(service,
                                                   files[module_rel])
            self_id = "%s.%s" % (proj_kind, proj_name)
            projected = root_module.root_projection(
                bsl_file.lines, prefix, self_id, proj_target, {},
                maps.get("object_targets"), maps.get("functional_options"),
                maps.get("enum_values"), maps.get("global_methods"),
                maps.get("references"), maps.get("data_aliases"),
                common_module_ref=common_module_ref,
                rename_declarations=False,
                rename_global_calls=False,
                global_call_ref=global_call_ref,
                shadow_locals=True,
                child_aliases=(child_context or {}).get("Aliases"),
                child_alias_resolve=(child_context or {}).get("Resolve"))
            if projected["Issue"]:
                refuse("%s: %s" % (module_rel, projected["Issue"]))
            if projected["Lines"] != bsl_file.lines:
                files[module_rel] = bsl_file.render(projected["Lines"])
    return files


def equal_form_file(rel, current, planned, path):
    """Test-CatalogFileEqual for a child file: XML key, BSL code key or byte hash."""
    if rel.endswith(".bsl"):
        import _cfe_transfer_bsl as bsl_module
        planned_lines = form_bsl.BslFile.from_bytes(path, planned).lines
        current_lines = form_bsl.BslFile.from_bytes(path, current).lines
        return (bsl_module.root_object_code_key(planned_lines)
                == bsl_module.root_object_code_key(current_lines))
    if rel.endswith(".xml"):
        from _cfe_transfer_write import _catalog_key_data
        return _catalog_key_data(current) == _catalog_key_data(planned)
    return hashlib.sha256(current).digest() == hashlib.sha256(planned).digest()
