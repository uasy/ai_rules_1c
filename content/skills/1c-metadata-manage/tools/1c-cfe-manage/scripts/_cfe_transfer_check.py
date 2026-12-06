#!/usr/bin/env python3
# cfe-transfer (S1b partial Python port) — CommonModule check.
# NOT a complete port of cfe-transfer.ps1 v1.61. Supported here: own CommonModule
# presence, own methods of a borrowed CommonModule, &Перед / &После / &Вместо
# heuristics, &ИзменениеИКонтроль (absorbed/pending/disputed), module code outside
# methods (statement match), declaration comparison and temporary marks.
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.

import os

from lxml import etree

from _cfe_transfer_control import control_transfer
import _cfe_transfer_md as md
import _cfe_transfer_bsl_context as bsl_context
import _cfe_transfer_form as form
import _cfe_transfer_root as root
from _cfe_transfer_bsl import get_method_safe, is_export, proc_names, read_bsl_lines, remove_prefix
import sys
_SHARED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "_shared")
if _SHARED not in sys.path:
    sys.path.insert(0, _SHARED)
try:
    import support_guard as _support
except Exception:  # noqa: BLE001
    _support = None
from _cfe_transfer_bsl import (
    contains_ambiguous_call,
    crosses_branch,
    find_decl_after,
    find_name_in,
    find_names_in,
    get_interceptors,
    get_method_safe,
    has_inline_body,
    heuristic_status,
    heuristic_transfer,
    method_temp_mark,
    module_layout,
    module_statement_match,
    own_declaration_difference,
    proc_decls,
    proc_names,
    read_bsl_lines,
    read_bsl_module,
    remove_prefix,
    set_temp_mark,
    sig_lines,
    top_code_line,
    top_code_keys,
)

MD_NS = "http://v8.1c.ru/8.3/MDClasses"


def local_name(tag):
    return etree.QName(tag).localname if isinstance(tag, str) else None


def _read_check(path, journal, root):
    if root is None:
        raise bsl_context.ContextError(
            "check read root is required: %s" % path)
    rel = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
    safe = bsl_context._safe_path(root, *rel.split(os.sep))
    return journal.read_bytes(safe)


def _parse_check(data, path):
    try:
        return etree.fromstring(data)
    except Exception as exc:  # noqa: BLE001 - a journaled source is fail-closed
        raise bsl_context.ContextError(
            "source cannot be parsed: %s (%s)" % (path, exc))


def read_config_props(directory, journal=None, root=None):
    path = os.path.join(directory, "Configuration.xml")
    if journal is not None:
        data = _read_check(path, journal, root)
        if data is None:
            return None
        root = _parse_check(data, path)
    else:
        if not os.path.isfile(path):
            return None
        try:
            root = etree.parse(path).getroot()
        except Exception:  # noqa: BLE001 - the caller reports a broken configuration
            return None
    configuration = None
    for child in root:
        if local_name(child.tag) == "Configuration":
            configuration = child
            break
    if configuration is None:
        return None
    props = next((c for c in configuration
                  if local_name(c.tag) == "Properties"), None)
    children = next((c for c in configuration
                     if local_name(c.tag) == "ChildObjects"), None)

    def prop_node(name):
        if props is None:
            return None
        return next((c for c in props if local_name(c.tag) == name), None)

    def prop(name):
        node = prop_node(name)
        return "".join(node.itertext()).strip() if node is not None else ""

    objects = []
    if children is not None:
        for child in children:
            if isinstance(child.tag, str):
                objects.append({"Type": local_name(child.tag),
                                "Name": (child.text or "").strip()})
    return {
        "Dir": directory,
        "Name": prop("Name"),
        "Prefix": prop("NamePrefix"),
        "Purpose": prop("ConfigurationExtensionPurpose"),
        "IsExtension": prop_node("ConfigurationExtensionPurpose") is not None,
        "Objects": objects,
        "Version": root.get("version") or "2.17",
    }


def read_md_object(path, journal=None, root=None):
    if journal is not None:
        if not path:
            return None
        data = _read_check(path, journal, root)
        if data is None:
            return None
        root = _parse_check(data, path)
    else:
        if not path or not os.path.isfile(path):
            return None
        try:
            root = etree.parse(path).getroot()
        except Exception:  # noqa: BLE001
            return None
    element = next((c for c in root if isinstance(c.tag, str)), None)
    if element is None:
        return None
    props = next((c for c in element if local_name(c.tag) == "Properties"), None)
    adopted = False
    if props is not None:
        belonging = next((c for c in props
                          if local_name(c.tag) == "ObjectBelonging"), None)
        adopted = belonging is not None and (belonging.text or "").strip() == "Adopted"
    return {"Element": element, "Props": props, "Adopted": adopted,
            "Version": root.get("version") or "2.17"}


def new_item(status, text, loc="", section=""):
    return {"Status": status, "Text": text, "Loc": loc, "Section": section,
            "Sub": [], "Plan": None, "Marked": False}


def is_empty_body(method):
    return not any(sig_lines(method["BodyLines"], ""))


def module_maps(ext_dir, cfg_dir, prefix, ext_lines, cfg_names):
    """Conversion maps for a CommonModule: own methods, module variables and
    top-level object names, each to its configuration target."""
    ext_props = read_config_props(ext_dir)
    cfg_props = read_config_props(cfg_dir)
    interceptor_names = set()
    for interceptor in get_interceptors(ext_lines):
        decl = find_decl_after(ext_lines, interceptor["Line"])
        if decl:
            interceptor_names.add(decl["Name"].lower())
    methods = {}
    for proc in proc_names(ext_lines):
        if proc.lower() in interceptor_names:
            continue
        methods[proc.lower()] = (find_name_in(cfg_names, proc, prefix)
                                 or remove_prefix(proc, prefix))
    attrs = {}
    for variable in module_layout(ext_lines)["Vars"]:
        for variable_name in variable["Names"]:
            attrs[variable_name.lower()] = remove_prefix(variable_name, prefix)
    targets, ambiguous = {}, set()
    for proc, target in methods.items():
        key = target.lower()
        if key in targets and targets[key] != proc:
            ambiguous.add(proc)
            ambiguous.add(targets[key])
        else:
            targets[key] = proc
    globals_map = {}
    if ext_props and cfg_props:
        pools = {}
        for obj in cfg_props["Objects"]:
            pools.setdefault(obj["Type"], []).append(obj["Name"])
        for obj in ext_props["Objects"]:
            if obj["Type"] == "Language":
                continue
            globals_map[obj["Name"].lower()] = (
                find_name_in(pools.get(obj["Type"], []), obj["Name"], prefix)
                or remove_prefix(obj["Name"], prefix))
    return {"Methods": methods, "Attrs": attrs, "Globals": globals_map,
            "Ambiguous": ambiguous}


def _target_for(cfg_pool, prefix, name):
    hits = find_names_in(cfg_pool, name, prefix)
    if not hits:
        return "MISSING"
    if len(hits) > 1:
        return "AMBIG"
    return hits[0]


def root_reference_maps(ext_dir, cfg_dir, prefix, journal=None, root_own=None,
                        root_provisional=None, root_bindings=None):
    """Metadata collections, functional options, enum values and own global methods.

    ``root_own``/``root_provisional``/``root_bindings`` overlay the planned own
    objects of the same batch (PS 3514-3530): a selected own object without a plan
    is ``WAITING`` and is not resolved against the configuration.
    """
    ext_props = read_config_props(ext_dir, journal, ext_dir)
    cfg_props = read_config_props(cfg_dir, journal, cfg_dir)
    if ext_props is None or cfg_props is None:
        return {}
    pools = {}
    for obj in cfg_props["Objects"]:
        pools.setdefault(obj["Type"], []).append(obj["Name"])
    object_targets, functional_options, enum_values, global_methods = {}, {}, {}, {}
    # Configuration-only objects/options are valid references and stay unchanged.
    for obj in cfg_props["Objects"]:
        kind, name = obj["Type"], obj["Name"]
        object_targets[(kind, name.lower())] = name
        if kind == "FunctionalOption":
            functional_options[name.lower()] = name
        if kind == "Enum":
            cfg_path = os.path.join(cfg_dir, "Enums", name + ".xml")
            for value in _enum_value_names(cfg_path, journal, cfg_dir):
                enum_values[(name.lower(), value.lower())] = value
    unresolved = ("MISSING", "AMBIG", "WAITING")
    for obj in ext_props["Objects"]:
        kind, name = obj["Type"], obj["Name"]
        if kind == "Language":
            continue
        root_id = "%s.%s" % (kind, name)
        provisional = (root_provisional or {}).get(root_id)
        binding = (root_bindings or {}).get(root_id)
        if root_own is not None and root_id in root_own \
                and not binding and not provisional:
            target = "WAITING"
        elif provisional is not None:
            target = (provisional or {}).get("Target") or "MISSING"
        elif binding:
            target = binding
        else:
            target = _target_for(pools.get(kind, []), prefix, name)
        object_targets[(kind, name.lower())] = target
        if kind == "FunctionalOption":
            functional_options[name.lower()] = target if target not in (
                "MISSING", "AMBIG") else target
        if kind == "Enum":
            ext_path = os.path.join(ext_dir, "Enums", name + ".xml")
            cfg_target = target if target not in unresolved else None
            cfg_values = set()
            if journal is not None:
                if cfg_target:
                    cfg_path = os.path.join(cfg_dir, "Enums",
                                            cfg_target + ".xml")
                    cfg_values = _enum_value_names(cfg_path, journal, cfg_dir)
                for value in _enum_value_names(ext_path, journal, ext_dir):
                    desired = remove_prefix(value, prefix)
                    mapped = desired if desired in cfg_values else None
                    if mapped is None:
                        enum_values[(name.lower(), value.lower())] = "MISSING"
                    else:
                        enum_values[(name.lower(), value.lower())] = mapped
                continue
            if cfg_target:
                cfg_path = os.path.join(cfg_dir, "Enums", cfg_target + ".xml")
                cfg_values = _enum_value_names(cfg_path)
            for value in _enum_value_names(ext_path):
                desired = remove_prefix(value, prefix)
                mapped = desired if desired in cfg_values else None
                if mapped is None:
                    enum_values[(name.lower(), value.lower())] = "MISSING"
                else:
                    enum_values[(name.lower(), value.lower())] = mapped
    for obj in ext_props["Objects"]:
        if obj["Type"] != "CommonModule":
            continue
        descriptor = os.path.join(ext_dir, "CommonModules", obj["Name"] + ".xml")
        if journal is not None:
            descriptor_data = _read_check(descriptor, journal, ext_dir)
            if descriptor_data is None:
                continue
            element = next((c for c in _parse_check(descriptor_data, descriptor)
                            if isinstance(c.tag, str)), None)
        else:
            try:
                element = next((c for c in etree.parse(descriptor).getroot()
                                if isinstance(c.tag, str)), None)
            except Exception:  # noqa: BLE001
                continue
        props = md.md_props(element) if element is not None else None
        global_node = md.md_prop(props, "Global") if props is not None else None
        # PS builds rootGlobalMethods only for a CommonModule with <Global>true</Global>
        # and only from exported methods.
        if global_node is None or "".join(global_node.itertext()).strip() != "true":
            continue
        path = os.path.join(ext_dir, "CommonModules", obj["Name"], "Ext", "Module.bsl")
        lines = (read_bsl_lines(path, journal, ext_dir) if journal is not None
                 else read_bsl_lines(path))
        if lines is None:
            continue
        for method in proc_names(lines):
            meta = get_method_safe(lines, method)
            if meta is None or not is_export(lines, meta):
                continue
            key = method.lower()
            target = remove_prefix(method, prefix)
            if key in global_methods and global_methods[key] != target:
                global_methods[key] = "AMBIG"
            else:
                global_methods[key] = target
    references = _reference_maps(ext_props, cfg_props, ext_dir, cfg_dir, prefix,
                                 pools, journal=journal)
    references["data_aliases"] = {}
    for obj in ext_props["Objects"]:
        kind, name = obj["Type"], obj["Name"]
        if kind in ("Language", "CommonForm", "CommonTemplate"):
            continue
        target = _target_for(pools.get(kind, []), prefix, name)
        references["data_aliases"].update(
            _data_aliases(ext_dir, cfg_dir, kind, name, target, prefix,
                          journal=journal))
    references["objects"] = {
        key: value for key, value in object_targets.items()
        if isinstance(key, tuple)}
    return {"object_targets": object_targets, "references": references,
            "functional_options": functional_options,
            "enum_values": enum_values, "global_methods": global_methods}


def _child_names(path, journal=None, root=None):
    """Names of the direct children of a descriptor (forms, templates, items)."""
    if journal is not None:
        data = _read_check(path, journal, root)
        if data is None:
            return set()
        root_node = _parse_check(data, path)
    else:
        try:
            root_node = etree.parse(path).getroot()
        except Exception:  # noqa: BLE001
            return set()
    element = next((c for c in root_node if isinstance(c.tag, str)), None)
    if element is None:
        return set()
    children = next((c for c in element if isinstance(c.tag, str)
                     and etree.QName(c.tag).localname == "ChildObjects"), None)
    names = set()
    if children is not None:
        for child in children:
            if isinstance(child.tag, str):
                name = md.md_child_name(child)
                if name:
                    names.add(name)
    for node in element.iter():
        if isinstance(node.tag, str) and etree.QName(node.tag).localname == "Item":
            name = md.md_child_name(node)
            if name:
                names.add(name)
    return names


def _data_aliases(ext_dir, cfg_dir, kind, name, target, prefix, journal=None):
    """Aliases of the children the extension adds to a configuration object."""
    if target in ("MISSING", "AMBIG"):
        return {}
    ext_dir_path = os.path.join(ext_dir, md.CHILD_TYPE_DIR.get(kind, kind), name,
                                "Ext", "Form.xml")
    cfg_path = os.path.join(cfg_dir, md.CHILD_TYPE_DIR.get(kind, kind), target,
                            "Ext", "Form.xml")
    if journal is not None:
        ext_aliases = md.form_data_aliases(ext_dir_path, journal, ext_dir)
        if not ext_aliases:
            return {}
        cfg_aliases = md.form_data_aliases(cfg_path, journal, cfg_dir)
    else:
        if not os.path.isfile(ext_dir_path):
            return {}
        ext_aliases = md.form_data_aliases(ext_dir_path)
        cfg_aliases = (md.form_data_aliases(cfg_path)
                       if os.path.isfile(cfg_path) else set())
    result = {}
    for alias in ext_aliases:
        if alias in cfg_aliases:
            continue
        result[alias.lower()] = remove_prefix(alias, prefix)
    return result


def _reference_maps(ext_props, cfg_props, ext_dir, cfg_dir, prefix, pools,
                    journal=None):
    maps = {"common_forms": {}, "common_templates": {}, "forms": {},
            "predefined": {}, "templates": {}}
    directory = {"CommonForm": "CommonForms", "CommonTemplate": "CommonTemplates"}
    for kind, target_map in (("CommonForm", maps["common_forms"]),
                             ("CommonTemplate", maps["common_templates"])):
        for obj in cfg_props["Objects"]:
            if obj["Type"] == kind:
                target_map[obj["Name"].lower()] = obj["Name"]
        for obj in ext_props["Objects"]:
            if obj["Type"] != kind:
                continue
            target = _target_for(pools.get(kind, []), prefix, obj["Name"])
            target_map[obj["Name"].lower()] = target
    for obj in ext_props["Objects"]:
        kind, name = obj["Type"], obj["Name"]
        if kind in ("Language", "CommonForm", "CommonTemplate"):
            continue
        ext_descriptor = os.path.join(ext_dir, md.CHILD_TYPE_DIR.get(kind, kind),
                                      name + ".xml")
        if journal is None and not os.path.isfile(ext_descriptor):
            continue
        if kind in ("Catalog", "ChartOfCharacteristicTypes", "ChartOfAccounts",
                    "ChartOfCalculationTypes"):
            ext_predefined = os.path.join(ext_dir,
                                          md.CHILD_TYPE_DIR.get(kind, kind),
                                          name, "Ext", "Predefined.xml")
            target_name = _target_for(pools.get(kind, []), prefix, name)
            present = (True if journal is not None
                       else os.path.isfile(ext_predefined))
            if present and target_name not in ("MISSING", "AMBIG"):
                cfg_predefined = os.path.join(
                    cfg_dir, md.CHILD_TYPE_DIR.get(kind, kind), target_name,
                    "Ext", "Predefined.xml")
                if journal is not None:
                    cfg_children = {value.lower(): value for value in
                                    _predefined_names(cfg_predefined, journal,
                                                      cfg_dir)}
                else:
                    cfg_children = ({value.lower(): value for value in
                                     _predefined_names(cfg_predefined)}
                                    if os.path.isfile(cfg_predefined) else {})
                for item in (_predefined_names(ext_predefined, journal, ext_dir)
                             if journal is not None
                             else _predefined_names(ext_predefined)):
                    desired = remove_prefix(item, prefix)
                    maps["predefined"][(kind, name.lower(), item.lower())] = (
                        cfg_children.get(desired.lower(), "MISSING"))
        for child in (_child_names(ext_descriptor, journal, ext_dir)
                      if journal is not None else _child_names(ext_descriptor)):
            lower = child.lower()
            if lower in ("form", "template", "command"):
                continue
            target = _target_for(pools.get(kind, []), prefix, name)
            cfg_descriptor = os.path.join(
                cfg_dir, md.CHILD_TYPE_DIR.get(kind, kind), target + ".xml") \
                if target not in ("MISSING", "AMBIG") else None
    for obj in ext_props["Objects"]:
        kind, name = obj["Type"], obj["Name"]
        path = os.path.join(ext_dir, md.CHILD_TYPE_DIR.get(kind, kind),
                            name + ".xml")
        if kind in ("Language", "CommonForm", "CommonTemplate"):
            continue
        if journal is None and not os.path.isfile(path):
            continue
        for template in (_template_names(path, journal, ext_dir)
                         if journal is not None else _template_names(path)):
            target = _target_for(pools.get(kind, []), prefix, name)
            key = (kind, name.lower(), template.lower())
            if target in ("MISSING", "AMBIG"):
                maps["templates"][key] = "MISSING"
                continue
            cfg_path = os.path.join(cfg_dir, md.CHILD_TYPE_DIR.get(kind, kind),
                                    target + ".xml")
            if journal is not None:
                cfg_templates = {value.lower(): value
                                 for value in _template_names(cfg_path, journal,
                                                              cfg_dir)}
            else:
                cfg_templates = ({value.lower(): value
                                  for value in _template_names(cfg_path)}
                                 if os.path.isfile(cfg_path) else {})
            desired = remove_prefix(template, prefix)
            maps["templates"][key] = cfg_templates.get(desired.lower(), "MISSING")
        for form in (_form_names(path, journal, ext_dir)
                     if journal is not None else _form_names(path)):
            target = _target_for(pools.get(kind, []), prefix, name)
            key = (kind, name.lower(), form.lower())
            if target in ("MISSING", "AMBIG"):
                maps["forms"][key] = "MISSING"
                continue
            cfg_path = os.path.join(cfg_dir, md.CHILD_TYPE_DIR.get(kind, kind),
                                    target + ".xml")
            if journal is not None:
                cfg_forms = {value.lower(): value
                             for value in _form_names(cfg_path, journal, cfg_dir)}
            else:
                cfg_forms = {value.lower(): value
                             for value in _form_names(cfg_path)} \
                    if os.path.isfile(cfg_path) else {}
            desired = remove_prefix(form, prefix)
            maps["forms"][key] = (cfg_forms.get(desired.lower(), "MISSING"))
    return maps


def _predefined_names(path, journal=None, root=None):
    if journal is not None:
        parsed = md.parse_predefined(path, journal=journal, root=root)
        if parsed is None:
            return set()
        return {entry["Name"] for entry in parsed["Entries"] if entry["Name"]}
    try:
        return {entry["Name"] for entry in md.parse_predefined(path)["Entries"]
                if entry["Name"]}
    except Exception:  # noqa: BLE001
        return set()


def _template_names(path, journal=None, root=None):
    if journal is not None:
        data = _read_check(path, journal, root)
        if data is None:
            return set()
        root_node = _parse_check(data, path)
        element = next((c for c in root_node if isinstance(c.tag, str)), None)
    else:
        try:
            element = next((c for c in etree.parse(path).getroot()
                            if isinstance(c.tag, str)), None)
        except Exception:  # noqa: BLE001
            return set()
    if element is None:
        return set()
    children = next((c for c in element if isinstance(c.tag, str)
                     and etree.QName(c.tag).localname == "ChildObjects"), None)
    names = set()
    if children is not None:
        for child in children:
            if isinstance(child.tag, str) and etree.QName(child.tag).localname == "Template":
                name = md.md_child_name(child)
                if name:
                    names.add(name)
    return names


def _form_names(path, journal=None, root=None):
    if journal is not None:
        data = _read_check(path, journal, root)
        if data is None:
            return set()
        root_node = _parse_check(data, path)
        element = next((c for c in root_node if isinstance(c.tag, str)), None)
    else:
        try:
            element = next((c for c in etree.parse(path).getroot()
                            if isinstance(c.tag, str)), None)
        except Exception:  # noqa: BLE001
            return set()
    if element is None:
        return set()
    children = next((c for c in element if isinstance(c.tag, str)
                     and etree.QName(c.tag).localname == "ChildObjects"), None)
    names = set()
    if children is not None:
        for child in children:
            if isinstance(child.tag, str) and etree.QName(child.tag).localname == "Form":
                name = md.md_child_name(child)
                if name:
                    names.add(name)
    return names


def _enum_value_names(path, journal=None, root=None):
    if journal is not None:
        data = _read_check(path, journal, root)
        if data is None:
            return set()
        root_node = _parse_check(data, path)
    else:
        try:
            root_node = etree.parse(path).getroot()
        except Exception:  # noqa: BLE001
            return set()
    return {node.get("name") for node in root_node.iter()
            if isinstance(node.tag, str) and etree.QName(node.tag).localname == "EnumValue"
            and node.get("name")}


def object_support(cfg_dir, type_name, name):
    """own / vendor / locked by the shared support guard (PS reads .v8-project.json)."""
    directory = md.CHILD_TYPE_DIR.get(type_name, type_name)
    path = os.path.join(cfg_dir, directory, name + ".xml")
    if not os.path.isfile(path) or _support is None:
        return "own"
    try:
        status = _support.get_support_status_for_path(path)
    except Exception:  # noqa: BLE001
        return "locked"
    if "замке" in status or "read-only" in status or "не определено" in status:
        return "locked"
    if "не на поддержке" in status or "снято с поддержки" in status:
        return "own"
    return "vendor"


def object_kind(name, support, prefix, dev_prefixes=()):
    bare = remove_prefix(name, prefix)
    for dev_prefix in dev_prefixes or ():
        if dev_prefix and bare.lower().startswith(dev_prefix.lower()):
            return "own"
    return "own" if support == "own" else "vendor"


def md_validate_errors(path, obj_type, cfg_dir, require_result=False):
    """Port of Get-MdValidateErrors: run the sibling validator and collect [ERROR] lines."""
    scripts = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
    if obj_type == "Subsystem":
        relative = os.path.join(scripts, "1c-subsystem-manage", "scripts",
                                "subsystem-validate.py")
    elif obj_type == "Role":
        relative = os.path.join(scripts, "1c-role-validate", "scripts",
                                "role-validate.py")
    else:
        relative = os.path.join(scripts, "1c-meta-validate", "scripts",
                                "meta-validate.py")
    validator = os.path.normpath(relative)
    if not os.path.isfile(validator):
        if require_result:
            return ["metadata validator is not installed"]
        return []
    if obj_type == "Subsystem":
        args = ["-SubsystemPath", path]
    elif obj_type == "Role":
        args = ["-RightsPath", os.path.splitext(path)[0], "-MaxErrors", "1000000"]
    else:
        args = ["-ObjectPath", path]
    import subprocess
    import sys as _sys
    completed = subprocess.run([_sys.executable, "-B", validator] + args,
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace")
    errors, complete = [], False
    for line in (completed.stdout + completed.stderr).splitlines():
        if "[ERROR]" in line:
            errors.append(" ".join(line.split("[ERROR]", 1)[1].split()))
        if line.startswith("=== Validation OK") or line.startswith("=== Result:"):
            complete = True
    if require_result and (not complete or completed.returncode not in (0, 1)
                           or (completed.returncode == 1 and not errors)):
        return ["metadata validator did not complete (exit %d)"
                % completed.returncode]
    return errors


def check_borrowed_module(ext_dir, cfg_dir, prefix, name, rel=None,
                          form_interceptors=None):
    """One borrowed module: interceptors, own methods, top-level code."""
    items = []
    rel = rel or ("CommonModules/%s/Ext/Module.bsl" % name)
    form_interceptors = [entry for entry in (form_interceptors or ())
                         if str((entry or {}).get("Rel") or "").lower() == rel.lower()]
    ext_state, ext_lines, ext_error = read_bsl_module(
        os.path.join(ext_dir, rel))
    if ext_state == "unreadable":
        return [new_item("MANUAL", "module cannot be read: %s" % ext_error, rel)]
    if ext_state == "absent":
        return [new_item("MANUAL", "module not found in extension: %s" % rel)]
    cfg_state, cfg_lines, cfg_error = read_bsl_module(
        os.path.join(cfg_dir, rel))
    if cfg_state == "unreadable":
        return [new_item("MANUAL", "config module cannot be read: %s"
                         % cfg_error, rel)]
    if cfg_state == "absent":
        cfg_lines = None
    cfg_names = proc_names(cfg_lines) if cfg_lines is not None else []
    cfg_counts = {}
    for proc in cfg_names:
        cfg_counts[proc] = cfg_counts.get(proc, 0) + 1
    ext_counts = {}
    for proc in proc_names(ext_lines):
        ext_counts[proc] = ext_counts.get(proc, 0) + 1
    maps = module_maps(ext_dir, cfg_dir, prefix, ext_lines, cfg_names)

    interceptors = get_interceptors(ext_lines)
    interceptor_method_counts = {}
    for interceptor in interceptors:
        method_key = (interceptor.get("Method") or "").lower()
        interceptor_method_counts[method_key] = (
            interceptor_method_counts.get(method_key, 0) + 1)
    mixed_empty_around = {}
    interceptor_own_names = set()
    for interceptor in interceptors:
        decl = find_decl_after(ext_lines, interceptor["Line"])
        if decl:
            interceptor_own_names.add(decl["Name"].lower())
        kind = interceptor["Type"]
        label = '&%s("%s")' % (interceptor["Raw"], interceptor["Method"])
        loc = "%s:%d" % (rel, interceptor["Line"] + 1)
        ext_m = get_method_safe(ext_lines, decl["Name"]) if decl else None
        mark = (method_temp_mark(ext_lines, ext_m,
                                 above_only=(kind == "ИзменениеИКонтроль"))
                if ext_m else None)
        cfg_m = get_method_safe(cfg_lines, interceptor["Method"])
        plan = {"Kind": "missing", "Rel": rel, "ExtM": ext_m,
                "CfgM": cfg_m, "Label": label}
        item = None
        if cfg_m is None:
            why = ("module not found in config" if cfg_lines is None
                   else "method not found in config")
            plan["Why"] = why
            item = new_item("MISSING_IN_CONFIG", "%s (%s)" % (label, why), loc)
        elif ext_m is None:
            plan["Why"] = "cannot parse the interceptor"
            item = new_item("DIVERGED", "%s (cannot parse the interceptor)" % label, loc)
        elif kind == "ИзменениеИКонтроль" and contains_ambiguous_call(
                ext_m["BodyLines"], maps["Ambiguous"]):
            item = new_item("MANUAL",
                            "%s — ambiguous target name (prefix collision)" % label,
                            loc)
            item["Sub"] = ["next: rename or merge the colliding methods by hand, then "
                           "re-run -Mode check"]
        elif kind == "ИзменениеИКонтроль":
            result = control_transfer(ext_m, cfg_m, prefix, maps["Methods"],
                                      maps["Attrs"], maps["Globals"],
                                      maps["Ambiguous"])
            if result:
                note = " (%s)" % result["Note"] if result.get("Note") else ""
                item = new_item(result["Status"],
                                "%s — %s%s" % (label, result["Count"], note), loc)
                item["Marked"] = bool(result.get("Marked"))
                plan["Kind"] = "control"
                plan["Ops"] = result.get("Plan")
        elif kind == "Вместо" and is_empty_body(ext_m):
            plan["Kind"] = "intercept"
            plan["Type"] = kind
            plan["EmptyAround"] = True
            status = "NOT_TRANSFERRED"
            manual = None
            same_method = interceptor_method_counts.get(
                (interceptor.get("Method") or "").lower(), 0) > 1
            form_same = any(entry.get("DeclIdx") == cfg_m["DeclIdx"]
                            for entry in form_interceptors)
            if same_method or form_same:
                if mark is None:
                    mixed_empty_around[cfg_m["DeclIdx"]] = True
            elif ext_m["IsFunction"] or cfg_m["IsFunction"]:
                manual = "empty replacement of a function requires manual review"
            elif any(f["Kind"] == "if" for f in ext_m["Chain"]):
                manual = "empty replacement under a preprocessor condition requires manual review"
            elif has_inline_body(ext_lines, ext_m) or has_inline_body(cfg_lines, cfg_m):
                manual = "statement on the signature line requires manual review"
            elif is_empty_body(cfg_m):
                status = "TRANSFERRED"
            if manual:
                status = "MANUAL"
            note = manual or "empty replacement body"
            item = new_item(status, "%s (%s)" % (label, note), loc)
        elif contains_ambiguous_call(ext_m["BodyLines"], maps["Ambiguous"]):
            item = new_item("MANUAL",
                            "%s — ambiguous target name (prefix collision)" % label,
                            loc)
        else:
            plan["Kind"] = "intercept"
            plan["Type"] = kind
            result = heuristic_transfer(ext_m, cfg_m, prefix)
            if result:
                item = new_item(
                    heuristic_status(result),
                    "%s (heuristic: %d/%d lines)"
                    % (label, result["Found"], result["Total"]), loc)
        if item is not None:
            item["Plan"] = plan
            item["Section"] = rel
            items.append(set_temp_mark(item, mark, label))

    # Form interceptors of the same module take part in the empty replacement
    # conflict: a nil item is registered too (canonical append), but only real
    # items are re-statused here. The form items themselves are already in the
    # object's list, so they are mutated, not duplicated.
    interceptor_items = list(items)
    interceptor_items.extend(entry.get("Item") for entry in form_interceptors)
    for interceptor_item in interceptor_items:
        if interceptor_item is None:
            continue
        plan = interceptor_item.get("Plan") or {}
        cfg_m = plan.get("CfgM")
        if (cfg_m and cfg_m.get("DeclIdx") in mixed_empty_around
                and interceptor_item.get("Status") not in ("TRANSFERRED",
                                                            "TEMPORARY")):
            reason = "the method has an empty replacement and other interceptors"
            plan["ManualReason"] = reason
            interceptor_item["Status"] = "MANUAL"
            interceptor_item["Text"] = "%s (%s)" % (plan.get("Label") or "", reason)

    seen = set()
    for decl in proc_decls(ext_lines):
        proc_name = decl["Name"]
        if proc_name.lower() in interceptor_own_names or proc_name in seen:
            continue
        seen.add(proc_name)
        ext_m = get_method_safe(ext_lines, proc_name)
        if ext_m is None:
            continue
        loc = "%s:%d" % (rel, ext_m["DeclIdx"] + 1)
        mark = method_temp_mark(ext_lines, ext_m)
        if proc_name.lower() in maps["Ambiguous"]:
            item = new_item("MANUAL",
                            "method %s — ambiguous target name (prefix collision)"
                            % proc_name, loc)
            item["Section"] = rel
            item["Plan"] = {"Kind": "own", "Rel": rel, "Name": proc_name,
                            "ManualReason": "ambiguous target name"}
            items.append(set_temp_mark(item, mark, "method %s" % proc_name))
            continue
        hits = find_names_in(cfg_names, proc_name, prefix)
        manual_reason = None
        cfg_m = None
        hit = None
        declaration_mismatch = None
        same = False
        if ext_counts.get(proc_name, 0) > 1 or any(
                cfg_counts.get(candidate, 0) > 1 for candidate in hits):
            manual_reason = "multiple declarations of the same method"
        elif crosses_branch(ext_lines, ext_m):
            manual_reason = "method crosses a preprocessor branch boundary"
        elif not hits:
            pass
        else:
            ext_sig = sig_lines(ext_m["BodyLines"], prefix)
            for candidate in hits:
                cfg_method = get_method_safe(cfg_lines, candidate)
                if cfg_method is None:
                    continue
                if crosses_branch(cfg_lines, cfg_method):
                    manual_reason = "method crosses a preprocessor branch boundary"
                    continue
                if sig_lines(cfg_method["BodyLines"], prefix) == ext_sig:
                    why = own_declaration_difference(ext_lines, ext_m,
                                                     cfg_lines, cfg_method)
                    if not why:
                        hit = candidate
                        cfg_m = cfg_method
                        same = True
                        break
                    if declaration_mismatch is None:
                        hit = candidate
                        cfg_m = cfg_method
                        declaration_mismatch = why
            if hit is None:
                hit = hits[0]
                cfg_m = get_method_safe(cfg_lines, hit)
        suffix = " (found as %s)" % hit if hit and hit.lower() != proc_name.lower() else ""
        if same:
            text = "method %s%s" % (proc_name, suffix)
            status = "TRANSFERRED"
        elif manual_reason:
            text = "method %s%s (%s)" % (proc_name, suffix, manual_reason)
            status = "MANUAL"
        elif not hits:
            text = "method %s" % proc_name
            status = "NOT_TRANSFERRED"
        else:
            reason = ("declaration differs: %s" % declaration_mismatch
                      if declaration_mismatch else "body differs")
            text = "method %s%s (%s)" % (proc_name, suffix, reason)
            status = "DIVERGED"
        item = new_item(status, text, loc)
        item["Section"] = rel
        item["Plan"] = {"Kind": "own", "Rel": rel, "Name": proc_name,
                        "Hit": hit, "CfgMissing": cfg_lines is None,
                        "ManualReason": manual_reason}
        items.append(set_temp_mark(item, mark, "method %s" % proc_name))

    top = top_code_line(ext_lines)
    if top >= 0:
        if cfg_lines is None:
            item = new_item("MISSING_IN_CONFIG",
                            "module code outside methods (module not found in config)",
                            "%s:%d" % (rel, top + 1))
        else:
            layout = module_layout(ext_lines)
            cfg_layout = module_layout(cfg_lines)
            ext_keys = top_code_keys(ext_lines, prefix, maps["Methods"],
                                     maps["Attrs"], maps["Globals"])
            cfg_keys = top_code_keys(cfg_lines, prefix)
            ext_vars = [ext_keys[str(v["Idx"])] for v in layout["Vars"]]
            cfg_vars = [cfg_keys[str(v["Idx"])] for v in cfg_layout["Vars"]]
            stmts = module_statement_match(ext_lines, layout, ext_keys,
                                           cfg_lines, cfg_layout, cfg_keys)
            found = sum(1 for value in ext_vars if value in cfg_vars) + stmts["Found"]
            total = len(ext_vars) + stmts["Total"]
            status = heuristic_status({"Found": found, "Total": total})
            if status == "NOT_TRANSFERRED" and stmts["Any"]:
                status = "PARTIAL"
            item = new_item(status,
                            "module code outside methods (heuristic: %d/%d items)"
                            % (found, total), "%s:%d" % (rel, top + 1))
            item["Plan"] = {"Kind": "topcode", "Rel": rel, "Line": top}
        item["Section"] = rel
        items.append(item)
    return items


def check_object_modules(ext_dir, cfg_dir, prefix, type_name, name,
                         form_interceptors=None):
    """S4 vertical: .bsl modules of a non-CommonModule object, by relative path."""
    directory = md.CHILD_TYPE_DIR.get(type_name, type_name)
    object_dir = os.path.join(ext_dir, directory, name)
    items = []
    if not os.path.isdir(object_dir):
        return items
    paths = []
    for root, _dirs, files in os.walk(object_dir):
        for filename in files:
            if filename.endswith(".bsl"):
                full = os.path.join(root, filename)
                paths.append(os.path.relpath(full, ext_dir).replace(os.sep, "/"))
    for rel in sorted(paths):
        items += check_borrowed_module(ext_dir, cfg_dir, prefix, name, rel,
                                       form_interceptors)
    return items


def check_object(ext_dir, cfg_dir, prefix, obj, cfg_pools, dev_prefixes=()):
    """One extension object: own presence, adopted metadata, modules, forms."""
    type_name, name = obj["Type"], obj["Name"]
    directory = md.CHILD_TYPE_DIR.get(type_name)
    if directory is None:
        return [new_item("MANUAL", "unsupported object kind: %s" % type_name)]
    ext_md = read_md_object(os.path.join(ext_dir, directory, name + ".xml"))
    if ext_md is None:
        return [new_item("MANUAL",
                         "metadata object not found: %s/%s.xml" % (directory, name))]
    if not ext_md["Adopted"]:
        hit = find_name_in(cfg_pools.get(type_name, []), name, prefix)
        if not hit:
            return [new_item("NOT_TRANSFERRED", "own object")]
        descriptor = os.path.join(cfg_dir, directory, hit + ".xml")
        if not os.path.isfile(descriptor):
            return [new_item("MANUAL",
                             "own object (missing descriptor %s/%s.xml)"
                             % (directory, hit))]
        maps = root_reference_maps(ext_dir, cfg_dir, prefix)
        items = root.root_object_items(ext_dir, cfg_dir, type_name, name, hit, prefix,
                                       maps.get("object_targets"),
                                       maps.get("functional_options"),
                                       maps.get("enum_values"),
                                       maps.get("global_methods"),
                                       maps.get("references"),
                                       (maps.get("references") or {}).get(
                                           "data_aliases"))
        if hit.lower() != name.lower() and items:
            items[0]["Text"] = ("own object %s (found as %s)" % (name, hit)
                                if items[0]["Text"].startswith("own object ")
                                else items[0]["Text"] + " (found as %s)" % hit)
        return items or [new_item("TRANSFERRED", "own object")]

    cfg_hit = find_name_in(cfg_pools.get(type_name, []), name, prefix)
    cfg_md = (read_md_object(os.path.join(cfg_dir, directory, cfg_hit + ".xml"))
              if cfg_hit else None)
    rel = "%s/%s.xml" % (directory, name)
    rank = md.format_rank(ext_md["Version"])
    ext_children = {md.md_child_name(child) for child in
                    md.child_objects(ext_md["Element"]) if md.md_child_name(child)}
    cfg_children = ({md.md_child_name(child) for child in
                     md.child_objects(cfg_md["Element"]) if md.md_child_name(child)}
                    if cfg_md else set())
    added_children = ext_children - cfg_children
    items = md.object_property_items(ext_md["Element"],
                                     cfg_md["Element"] if cfg_md else None,
                                     prefix, rank, rel,
                                     pools=cfg_pools,
                                     cfg_dir=cfg_dir,
                                     known_children=added_children)
    if type_name == "CommonModule":
        items += check_borrowed_module(ext_dir, cfg_dir, prefix, name)
    else:
        # One registry per object: every form appends its callType interceptors,
        # then the same list reaches every module (PS $formInterceptors).
        form_interceptors = []
        form_names = []
        for child in md.child_objects(ext_md["Element"]):
            if md.local_name(child.tag) == "Form":
                form_name = md.md_child_name(child)
                if form_name:
                    form_names.append(form_name)
        if type_name == "CommonForm":
            form_names.append(None)
        for form_name in form_names:
            ext_form, cfg_form, form_rel = form.form_paths(
                ext_dir, cfg_dir, type_name, name, form_name, prefix,
                find_name_in(cfg_pools.get(type_name, []), name, prefix))
            if ext_form:
                items += form.form_items(ext_form, cfg_form, form_rel, prefix,
                                         form_interceptors, ext_dir,
                                         dev_prefixes)
        items += check_object_modules(ext_dir, cfg_dir, prefix, type_name, name,
                                      form_interceptors)
    if type_name == "Subsystem":
        items += md.subsystem_content_items(ext_md["Element"],
                                            cfg_md["Element"] if cfg_md else None,
                                            prefix, rel,
                                            cfg_hit or name)
    items += md.own_child_items(ext_md["Element"],
                                cfg_md["Element"] if cfg_md else None,
                                prefix, rank, rel, ext_dir, type_name, name, cfg_dir)
    items += md.predefined_items(ext_dir, cfg_dir, type_name, name, rel, prefix)
    if cfg_md is None:
        temporary = [item for item in items if item["Status"] == "TEMPORARY"]
        rest = len(items) - len(temporary)
        items = []
        if rest:
            items.append(new_item(
                "MISSING_IN_CONFIG",
                "object not found in config (%s)" % plural(rest, "change")))
        items.extend(temporary)
    return items


def object_status(items):
    statuses = []
    for item in items:
        if item["Status"] != "TEMPORARY" and item["Status"] not in statuses:
            statuses.append(item["Status"])
    if not statuses:
        return "TEMPORARY"
    if len(statuses) == 1:
        return statuses[0]
    if "DIVERGED" in statuses:
        return "DIVERGED"
    if "MISSING_IN_CONFIG" in statuses:
        return "MISSING_IN_CONFIG"
    return "PARTIAL"


def plural(count, word):
    return "1 %s" % word if count == 1 else "%d %ss" % (count, word)
