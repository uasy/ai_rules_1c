#!/usr/bin/env python3
# cfe-transfer (S3a Python port) — borrowed form changes.
# Full Python port of Get-FormTransferItems (cfe-transfer.ps1 v1.61, PS 2611-2908):
# elements (added / properties / moved), Attributes/Commands/Parameters sections
# (including command actions with callType and own-command bindings), added
# columns, form properties, conditional appearance rules, whole blocks, form
# events and elements removed from the extension's main part. The report texts,
# statuses and plans follow the canonical function; the only additive Python
# contracts are the frozen form-diff helper fields (`Conflicts`, `ref_map`,
# `DevPrefixes`) used by the caller for duplicate-identity reporting.
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.

import os
from collections.abc import Mapping
import re

import _cfe_transfer_form_diff as form_diff
from _cfe_transfer_bsl import (call_type_kind, crosses_branch, get_method_safe,
                               heuristic_status, heuristic_transfer,
                               method_condition_key, method_conditions,
                               method_temp_mark, proc_names, read_bsl_module,
                               remove_prefix, set_temp_mark)

from lxml import etree

SECTIONS = (("Attributes", "Attribute"), ("Commands", "Command"),
            ("Parameters", "Parameter"))
STRUCTURAL = ("BaseForm", "ChildItems", "Events", "Attributes", "Commands",
              "Parameters", "CommandInterface", "Appearance")


def local_name(tag):
    return etree.QName(tag).localname if isinstance(tag, str) else None


def namespace(tag):
    return etree.QName(tag).namespace if isinstance(tag, str) else ""


def find_child(element, name):
    if element is None:
        return None
    return next((child for child in element
                 if isinstance(child.tag, str) and local_name(child.tag) == name), None)


def parse_form(path=None, *, data=None):
    # The frozen helper's safe parser: no DTD, no external entities, no network.
    return form_diff.read_form_doc(path, data=data)


def read_module(path):
    """('absent'|'ok'|'unreadable', lines, error); see _cfe_transfer_bsl."""
    return read_bsl_module(path)


def _as_text(found, original):
    """$asText: the configuration name only when it differs from the extension's."""
    if found and found.lower() != (original or "").lower():
        return " (found as %s)" % found
    return ""


def _prev_known(record, other_names, prefix, dev_prefixes=()):
    """Get-PrevKnown: nearest preceding sibling name known to the other side."""
    siblings = record.get("Siblings") or []
    position = min(int(record.get("Pos") or 0), len(siblings))
    for index in range(position - 1, -1, -1):
        hit = form_diff.find_name_in(other_names, siblings[index], prefix,
                                     dev_prefixes)
        if hit:
            return hit
    return ""


def _first_action_handler(node):
    """The configuration's first d:Action of a command, whatever its callType."""
    if node is None:
        return ""
    for child in node:
        if (isinstance(child.tag, str) and local_name(child.tag) == "Action"
                and namespace(child.tag) == form_diff.D_NS):
            return form_diff.inner_text(child).strip()
    return ""


def form_items(ext_path, cfg_path, rel, prefix="", form_interceptors=None,
               ext_dir=None, dev_prefixes=()):
    """Production entry point: one transfer_items call per changed borrowed form.

    `form_interceptors` is the per-object registry shared by every form and then
    passed to the module check (the PS `$formInterceptors` ArrayList).
    `dev_prefixes` is the project's development-prefix list (PS `$script:devRe`).
    """
    ext_root = parse_form(ext_path)
    if ext_root is None:
        return [{"Status": "MANUAL", "Text": "form %s cannot be parsed" % rel,
                 "Loc": "", "Section": rel, "Sub": [], "Plan": None,
                 "Marked": False}]
    diff = form_diff.get_form_diff(ext_path)
    conflicts = list((diff or {}).get("Conflicts") or ())
    cfg_root = parse_form(cfg_path) if cfg_path else None
    if cfg_root is not None:
        conflicts.extend(form_diff.get_form_conflicts(cfg_root))
    if conflicts:
        return [{"Status": "CONFLICT", "Text": "form %s — %s" % (rel, reason),
                 "Loc": "", "Section": rel, "Sub": [], "Plan": None,
                 "Marked": False} for reason in conflicts]
    if find_child(ext_root, "BaseForm") is None:
        return []  # own form, not a borrowed one
    if not diff or diff.get("Total", 0) == 0:
        return []
    ext_module = (os.path.join(os.path.dirname(str(ext_path)), "Form", "Module.bsl")
                  if ext_path else "")
    cfg_module = (os.path.join(os.path.dirname(str(cfg_path)), "Form", "Module.bsl")
                  if cfg_path else "")
    items = transfer_items(diff, "Form", cfg_path, cfg_module, ext_module, prefix,
                           form_interceptors, ext_dir=ext_dir,
                           dev_prefixes=dev_prefixes)
    for item in items:
        match = re.match(r"^(.+):(\d+)$", item.get("Loc") or "")
        if match:
            item["Section"] = match.group(1)
            item["Loc"] = ":" + match.group(2)
        elif not item.get("Section"):
            item["Section"] = rel
    return items


def form_bindings(path):
    """Handler -> (role, table) for form events and command actions."""
    root = parse_form(path)
    result = {}
    if root is None:
        return result

    def in_base(node):
        parent = node.getparent()
        while parent is not None:
            if isinstance(parent.tag, str) and local_name(parent.tag) == "BaseForm":
                return True
            parent = parent.getparent()
        return False

    for event in root.iter():
        if not isinstance(event.tag, str) or local_name(event.tag) != "Event":
            continue
        if in_base(event):
            continue
        owner = event.getparent()
        owner = owner.getparent() if owner is not None else None
        if owner is None:
            continue
        handler = (event.text or "").strip()
        if not handler:
            continue
        table = ""
        current = owner
        while current is not None and current is not root:
            if isinstance(current.tag, str) and local_name(current.tag) == "Table":
                table = current.get("name") or ""
                break
            current = current.getparent()
        role = "formEvents" if owner is root else (
            "tableItemEvents" if table else "headerItemEvents")
        result.setdefault(handler, (role, table))
    for action in root.iter():
        if not isinstance(action.tag, str) or local_name(action.tag) != "Action":
            continue
        if in_base(action):
            continue
        handler = (action.text or "").strip()
        if handler:
            result.setdefault(handler, ("commands", ""))
    return result


def call_type_handlers(path):
    """Handlers bound with a callType (Before/After/Override) in events/actions."""
    root = parse_form(path)
    result = set()
    if root is None:
        return result
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        if local_name(node.tag) not in ("Event", "Action"):
            continue
        call_type = node.get("callType") or ""
        handler = (node.text or "").strip()
        if call_type and handler:
            result.add(handler.lower())
    return result


def form_paths(ext_dir, cfg_dir, type_name, name, form_name=None, prefix="",
               cfg_name=None):
    import _cfe_transfer_md as md
    directory = md.CHILD_TYPE_DIR.get(type_name)
    if form_name is None:
        if type_name != "CommonForm":
            return None, None, None
        rel = "CommonForms/%s/Ext/Form.xml" % name
        resolved = cfg_name or remove_prefix(name, prefix)
        cfg_rel = "CommonForms/%s/Ext/Form.xml" % resolved
        return os.path.join(ext_dir, rel), os.path.join(cfg_dir, cfg_rel), rel
    if directory is None:
        return None, None, None
    rel = "%s/%s/Forms/%s/Ext/Form.xml" % (directory, name, form_name)
    return os.path.join(ext_dir, rel), os.path.join(cfg_dir, rel), rel


# Frozen form-diff helper (deepseek-form-diff): thin wrappers keep the existing
# callers and statuses intact; the helper owns the canonical implementation.

def diff(path=None, *, data=None):
    return form_diff.get_form_diff(path, data=data)


def prop_transfer(current_map, prop, prefix, scope, name_map, ref_map=None):
    return form_diff.get_prop_transfer(current_map, prop, prefix, scope, name_map,
                                       ref_map)


def addition_differences(source, target, prefix, scope, name_map, ref_map=None):
    return form_diff.get_form_addition_differences(source, target, prefix, scope,
                                                   name_map, ref_map)


def localized_text(left, right):
    return form_diff.test_form_localized_text(left, right)


def property_key(node, prefix, scope=None, name_map=None, bad=None, ref_map=None):
    return form_diff.get_form_property_key(node, prefix, scope, name_map, bad,
                                           ref_map)


def name_map(ext_root, cfg_root, prefix, dev_prefixes=()):
    return form_diff.get_form_name_map(ext_root, cfg_root, prefix, dev_prefixes)


def reference_scope(ext_root, cfg_root, prefix, cfg_lines, dev_prefixes=()):
    return form_diff.get_form_reference_scope(ext_root, cfg_root, prefix, cfg_lines,
                                              dev_prefixes)


def attribute_targets(ext_root, cfg_root, prefix, dev_prefixes=()):
    return form_diff.get_form_attribute_targets(ext_root, cfg_root, prefix,
                                                dev_prefixes)


def validate_errors(path, context_path=None, module_path=None):
    return form_diff.get_form_validate_errors(path, context_path, module_path)


TEMP_MARK_RE = r"^//+\s*(?i:не\s*переносить\s+элементы\s+формы)\s*:\s*(.+)$"


def temp_marks(lines):
    """Get-FormTempMarks: the leading comment block naming form elements to skip."""
    marks = {}
    for line in lines:
        text = str(line).strip()
        if not text or text.startswith("#"):
            continue
        if not text.startswith("//"):
            break
        match = re.match(TEMP_MARK_RE, text)
        if not match:
            continue
        body = match.group(1)
        why = ""
        separator = re.search(r"\s+[—–-]\s+", body)
        if separator:
            why = body[separator.end():].strip()
            body = body[:separator.start()]
        for name in body.split(","):
            name = name.strip()
            if name:
                marks[name.lower()] = why
    return marks


def transfer_marks(index, lines):
    """Get-FormTransferMarks: marks inherit to the members and additions of a marked node."""
    marks = temp_marks(lines)
    if not marks:
        return marks
    for record in index.values():
        for ancestor in record.get("Ancestors") or ():
            if record["Name"].lower() in marks:
                break
            if ancestor.lower() in marks:
                marks[record["Name"].lower()] = marks[ancestor.lower()]
                break
    for record in index.values():
        node = record.get("Node")
        if node is None or record["Name"].lower() in marks:
            continue
        if form_diff.local_name(node) not in ("SearchStringAddition",
                                              "SearchControlAddition",
                                              "ViewStatusAddition"):
            continue
        for child in node.iter():
            if isinstance(child.tag, str) and form_diff.local_name(child) == "Item":
                source = (child.text or "").strip().lower()
                if source in marks:
                    marks[record["Name"].lower()] = (
                        "depends on excluded source %s" % child.text.strip())
                break
    return marks


def handler_status(ext_lines, cfg_lines, ext_handler, cfg_handler, label, prefix,
                   rel="", missing=None):
    """checkHandler of Get-FormTransferItems: interceptor and heuristic handler status."""
    ext_count = sum(1 for name in proc_names(ext_lines)
                    if name.lower() == (ext_handler or "").lower())
    cfg_count = sum(1 for name in proc_names(cfg_lines)
                    if name.lower() == (cfg_handler or "").lower())
    ext_method = get_method_safe(ext_lines, ext_handler) if ext_handler else None
    cfg_method = get_method_safe(cfg_lines, cfg_handler) if cfg_handler else None
    loc = ("%s:%d" % (rel, ext_method["DeclIdx"] + 1)
           if ext_method and rel else "")
    mark = method_temp_mark(ext_lines, ext_method) if ext_method else None
    reason = None
    if ext_count > 1 or cfg_count > 1:
        reason = "multiple declarations of the same handler"
    elif crosses_branch(ext_lines, ext_method) or crosses_branch(cfg_lines, cfg_method):
        reason = "handler crosses a preprocessor branch boundary"
    elif (ext_method and cfg_method
          and method_condition_key(method_conditions(ext_method["Chain"]))
          != method_condition_key(method_conditions(cfg_method["Chain"]))):
        reason = "preprocessor condition differs"
    if reason:
        item = {"Status": "MANUAL", "Text": "%s (%s)" % (label, reason),
                "Loc": loc, "Section": "", "Sub": [], "Plan": None,
                "Marked": False}
        item["Plan"] = {"Kind": "form-handler", "Rel": rel, "ExtM": ext_method,
                        "CfgM": cfg_method, "ManualReason": reason,
                        "BlockedHandlers": [ext_handler]}
        return set_temp_mark(item, mark, label)
    if not cfg_handler:
        item = {"Status": "NOT_TRANSFERRED",
                "Text": "%s (%s)" % (label, missing or "no handler in config"),
                "Loc": loc, "Section": "", "Sub": [], "Plan": None,
                "Marked": False}
        return set_temp_mark(item, mark, label)
    if not ext_method:
        return {"Status": "NOT_TRANSFERRED",
                "Text": "%s (handler not found in extension module)" % label,
                "Loc": loc, "Section": "", "Sub": [], "Plan": None,
                "Marked": False}
    if not cfg_method:
        item = {"Status": "NOT_TRANSFERRED",
                "Text": "%s (config handler %s not found in module)"
                        % (label, cfg_handler), "Loc": loc, "Section": "",
                "Sub": [], "Plan": None, "Marked": False}
        return set_temp_mark(item, mark, label)
    scored = heuristic_transfer(ext_method, cfg_method, prefix)
    if not scored:
        return None
    item = {"Status": heuristic_status(scored),
            "Text": "%s (heuristic: %d/%d lines)"
                    % (label, scored["Found"], scored["Total"]),
            "Loc": loc, "Section": "", "Sub": [], "Plan": None, "Marked": False}
    return set_temp_mark(item, mark, label)


_UNSET = object()


def _module_state(path, journal, root):
    """('ok'|'absent'|'unreadable', lines, error) for a journaled module read."""
    import _cfe_transfer_bsl_context as bsl_context
    if not path:
        return "absent", [], ""
    return bsl_context._module_lines(path, journal, root)


def transfer_items(diff, group, cfg_form_xml, cfg_module_path, ext_module_path,
                   prefix, form_interceptors=None, ext_dir=None, module_rel=None,
                   dev_prefixes=(), *, journal=None, cfg_data=_UNSET,
                   ext_module_root=None, cfg_module_root=None,
                   ref_map_files=_UNSET, cfg_dir=None):
    """Get-FormTransferItems: canonical statuses, plans and interceptor registry.

    Every branch of PS 2611-2908 is implemented here: added / changed / moved
    elements, Attributes/Commands/Parameters, added columns, form properties,
    conditional appearance, whole blocks, events (scope+name lookup) and items
    removed from the extension's main part. A module that exists but cannot be
    read is MANUAL (fail-closed); only FileNotFound is treated as absent.
    """
    items = []
    if journal is not None:
        import _cfe_transfer_bsl_context as bsl_context
        if cfg_data is _UNSET:
            raise bsl_context.ContextError(
                "captured configuration form data is required for journaled "
                "transfer items")
        if ref_map_files is _UNSET:
            raise bsl_context.ContextError(
                "captured reference map files are required for journaled "
                "transfer items")
        if ref_map_files is None:
            raise bsl_context.ContextError(
                "captured reference map files must not be None; pass {} when "
                "empty")
        if not isinstance(ref_map_files, Mapping):
            raise TypeError("reference map files must be a mapping, not %s"
                            % type(ref_map_files).__name__)
        if cfg_data is not None and not isinstance(
                cfg_data, (bytes, bytearray, memoryview)):
            raise TypeError("form data must be bytes-like, not %s"
                            % type(cfg_data).__name__)
    if diff is None:
        return items
    if journal is not None:
        if cfg_data is None:
            return [{"Status": "MISSING_IN_CONFIG",
                     "Text": "form not found in config (%s changes)"
                             % diff.get("Total", 0),
                     "Loc": "", "Section": "", "Sub": [], "Plan": None,
                     "Marked": False}]
        cfg_root = form_diff.read_form_doc(cfg_form_xml, data=cfg_data)
    else:
        if cfg_form_xml is None or not os.path.isfile(cfg_form_xml):
            return [{"Status": "MISSING_IN_CONFIG",
                     "Text": "form not found in config (%s changes)"
                             % diff.get("Total", 0),
                     "Loc": "", "Section": "", "Sub": [], "Plan": None,
                     "Marked": False}]
        cfg_root = form_diff.read_form_doc(cfg_form_xml)
    if cfg_root is None:
        return [{"Status": "MISSING_IN_CONFIG",
                 "Text": "form not found in config (%s changes)" % diff.get("Total", 0),
                 "Loc": "", "Section": "", "Sub": [], "Plan": None,
                 "Marked": False}]
    index = form_diff.get_form_element_index(cfg_root)
    names = list(index.keys())
    dev_prefixes = tuple(dev_prefixes or ())
    if journal is not None:
        ext_state, ext_lines, ext_error = _module_state(
            ext_module_path, journal, ext_module_root)
        cfg_state, cfg_lines, cfg_error = _module_state(
            cfg_module_path, journal, cfg_module_root)
    else:
        ext_state, ext_lines, ext_error = read_module(ext_module_path)
        cfg_state, cfg_lines, cfg_error = read_module(cfg_module_path)
    scope = form_diff.get_form_reference_scope(diff["Root"], cfg_root, prefix,
                                               cfg_lines, dev_prefixes)
    reference_names = form_diff.get_form_name_map(diff["Root"], cfg_root, prefix,
                                                  dev_prefixes)
    marks = transfer_marks(diff.get("MainIndex") or {}, ext_lines)
    if journal is not None:
        ref_map = form_diff.get_config_ref_map(cfg_dir, files=ref_map_files)
    else:
        ref_map = form_diff.get_config_ref_map(
            os.path.dirname(cfg_form_xml) if cfg_form_xml else "")
    if module_rel is None:
        if ext_dir and ext_module_path:
            module_rel = os.path.relpath(str(ext_module_path), str(ext_dir)).replace(
                os.sep, "/")
        else:
            module_rel = os.path.basename(str(ext_module_path)) if ext_module_path else ""

    def marked(item, own):
        if item is None:
            return None
        for name in own:
            if name and str(name).lower() in marks:
                return set_temp_mark(item, marks[str(name).lower()], item["Text"])
        return item

    def find(candidates, name):
        return form_diff.find_name_in(candidates, name, prefix, dev_prefixes)

    def find_all(candidates, name):
        return form_diff.find_names_in(candidates, name, prefix, dev_prefixes)

    def check_handler(label, ext_handler, cfg_handler, missing):
        ext_method = get_method_safe(ext_lines, ext_handler) if ext_handler else None
        cfg_method = get_method_safe(cfg_lines, cfg_handler) if cfg_handler else None
        loc = ("%s:%d" % (module_rel, ext_method["DeclIdx"] + 1)
               if ext_method and module_rel else "")
        if ext_state == "unreadable" or cfg_state == "unreadable":
            reasons = []
            if ext_state == "unreadable":
                reasons.append("extension module cannot be read: %s" % ext_error)
            if cfg_state == "unreadable":
                reasons.append("config module cannot be read: %s" % cfg_error)
            reason = "; ".join(reasons)
            item = {"Status": "MANUAL", "Text": "%s (%s)" % (label, reason),
                    "Loc": loc, "Section": "", "Sub": [], "Plan": None,
                    "Marked": False}
            item["Plan"] = {"Kind": "form-handler", "Rel": module_rel,
                            "ExtM": ext_method, "CfgM": cfg_method,
                            "ManualReason": reason,
                            "BlockedHandlers": [ext_handler]}
            mark = method_temp_mark(ext_lines, ext_method) if ext_method else None
            return set_temp_mark(item, mark, label)
        return handler_status(ext_lines, cfg_lines, ext_handler, cfg_handler,
                              label, prefix, module_rel, missing)

    # Elements: added, changed properties, moved.
    for change in diff.get("Elements") or ():
        record = change["Rec"]
        tag = form_diff.local_name(record["Node"])
        hit = find(names, record["Name"])
        own = [record["Name"]] + list(record.get("Ancestors") or ())
        if change["Kind"] == "added":
            where = " (in: %s)" % record["Parent"] if record.get("Parent") else ""
            if hit and form_diff.local_name(index[hit]["Node"]) != tag:
                compatible = next(
                    (candidate for candidate in find_all(
                        names, record["Name"])
                     if form_diff.local_name(index[candidate]["Node"]) == tag),
                    None)
                if compatible is None:
                    actual = form_diff.local_name(index[hit]["Node"])
                    items.append(marked({
                        "Status": "DIVERGED",
                        "Text": "+ %s %s%s (name %s is occupied by %s)"
                                % (tag, record["Name"], where, hit, actual),
                        "Loc": "", "Section": "", "Sub": [], "Plan": None,
                        "Marked": False}, own))
                    continue
                hit = compatible
            differs = (form_diff.get_form_addition_differences(
                record["Node"], index[hit]["Node"], prefix, scope, reference_names,
                ref_map) if hit else [])
            status = ("DIVERGED" if differs else
                      "TRANSFERRED" if hit else "NOT_TRANSFERRED")
            note = (" (config value differs: %s)" % ", ".join(differs)
                    if differs else "")
            item = {"Status": status,
                    "Text": "+ %s %s%s%s%s" % (tag, record["Name"], where,
                                               _as_text(hit, record["Name"]), note),
                    "Loc": "", "Section": "", "Sub": [], "Plan": None,
                    "Marked": False}
            if differs:
                item["FormAdditionConflict"] = True
            if not hit:
                item["Plan"] = {"Kind": "element", "Rec": record}
                item["PlanKey"] = "+ %s %s" % (tag, record["Name"])
            items.append(marked(item, own))
            continue
        if change.get("Props"):
            keys = [prop["Key"] for prop in change["Props"]]
            if not hit:
                items.append(marked({
                    "Status": "NOT_TRANSFERRED",
                    "Text": "~ %s %s: %s (element not in config)"
                            % (tag, record["Name"], ", ".join(keys)),
                    "Loc": "", "Section": "", "Sub": [], "Plan": None,
                    "Marked": False}, own))
            else:
                current = form_diff.get_prop_map(index[hit]["Node"])
                ok, differs, pending = 0, [], []
                for prop in change["Props"]:
                    result = form_diff.get_prop_transfer(
                        current, prop, prefix, scope, reference_names, ref_map)
                    if result == "ok":
                        ok += 1
                    elif result == "differs":
                        differs.append(prop["Key"])
                    else:
                        pending.append(prop)
                total = len(change["Props"])
                status = ("DIVERGED" if differs else
                          "TRANSFERRED" if ok == total else
                          "NOT_TRANSFERRED" if ok == 0 else "PARTIAL")
                if differs and len(differs) == total:
                    note = " (config value differs)"
                elif differs:
                    note = " (config value differs: %s)" % ", ".join(differs)
                elif status == "PARTIAL":
                    note = " (%d/%d props)" % (ok, total)
                else:
                    note = ""
                item = {"Status": status,
                        "Text": "~ %s %s: %s%s" % (tag, record["Name"],
                                                   ", ".join(keys), note),
                        "Loc": "", "Section": "", "Sub": [], "Plan": None,
                        "Marked": False}
                if pending:
                    item["Plan"] = {"Kind": "prop", "Rec": record,
                                    "Props": pending}
                    item["PlanKey"] = "~ %s %s: %s" % (tag, record["Name"],
                                                       ", ".join(keys))
                items.append(marked(item, own))
        if change.get("Moved"):
            status = "NOT_TRANSFERRED"
            if hit:
                current = index[hit]
                same_parent = (remove_prefix(current.get("Parent") or "",
                                             prefix).lower()
                               == remove_prefix(record.get("Parent") or "",
                                                prefix).lower())
                want = _prev_known(record, names, prefix, dev_prefixes)
                have = _prev_known(current,
                                   list((diff.get("MainIndex") or {}).keys()),
                                   prefix, dev_prefixes)
                have_mapped = (find(names, have) if have else "")
                if same_parent and (want or "").lower() == (have_mapped or "").lower():
                    status = "TRANSFERRED"
            item = {"Status": status,
                    "Text": "> %s %s: %s" % (tag, record["Name"],
                                             form_diff.get_move_text(change)),
                    "Loc": "", "Section": "", "Sub": [], "Plan": None,
                    "Marked": False}
            if status != "TRANSFERRED":
                item["Plan"] = {"Kind": "move", "Rec": record}
                item["PlanKey"] = "> %s %s" % (tag, record["Name"])
            items.append(marked(item, own))

    # Attributes / Commands / Parameters.
    for section, item_tag, item_kind in (
            ("Attributes", "Attribute", "attribute"),
            ("Commands", "Command", "command"),
            ("Parameters", "Parameter", "parameter")):
        entries = diff.get(section) or ()
        if not entries:
            continue
        section_map = form_diff.get_section_map(cfg_root, section, item_tag)
        targets = list(section_map.keys())
        for entry in entries:
            name = entry["Name"]
            call_actions = [action for action in entry.get("Actions") or ()
                            if action.get("CallType")]
            if item_tag == "Command" and call_actions and (
                    name in section_map or entry.get("Changed")):
                cfg_handler = _first_action_handler(section_map.get(name))
                for action in call_actions:
                    label = "command %s[%s] -> %s" % (name, action["CallType"],
                                                      action.get("Handler") or "")
                    checked = check_handler(label, action.get("Handler") or "",
                                            cfg_handler,
                                            "no action of %s in config" % name)
                    kind = call_type_kind(action.get("CallType"))
                    ext_method = (get_method_safe(ext_lines, action.get("Handler"))
                                  if action.get("Handler") else None)
                    cfg_method = (get_method_safe(cfg_lines, cfg_handler)
                                  if cfg_handler else None)
                    if (checked is not None
                            and not (checked.get("Plan") or {}).get("ManualReason")
                            and kind and ext_method and cfg_method
                            and checked["Status"] != "TRANSFERRED"):
                        checked["Plan"] = {"Kind": "intercept", "Type": kind,
                                           "ExtM": ext_method, "CfgM": cfg_method,
                                           "Rel": module_rel, "Label": label}
                        checked["PlanKey"] = label
                    if checked is not None:
                        checked = marked(checked, [name])
                        items.append(checked)
                    if form_interceptors is not None and kind and cfg_method:
                        form_interceptors.append({
                            "Rel": module_rel,
                            "DeclIdx": cfg_method["DeclIdx"],
                            "Item": checked})
                continue
            if item_kind == "attribute":
                matches = form_diff.find_scoped_form_names(
                    targets, name, prefix, list(scope["Attributes"].keys()),
                    dev_prefixes)
                if len(matches) > 1 and matches[0].lower() != name.lower():
                    items.append(marked({
                        "Status": "MANUAL",
                        "Text": "+ attribute %s%s (matches %s; choose the intended target)"
                                % (name, entry.get("Info") or "", ", ".join(matches)),
                        "Loc": "", "Section": "", "Sub": [], "Plan": None,
                        "Marked": False}, [name]))
                    continue
                hit = matches[0] if matches else None
            else:
                hit = find(targets, name)
            differs = (form_diff.get_form_addition_differences(
                entry["Node"], section_map[hit], prefix, scope, reference_names,
                ref_map) if hit and item_kind == "attribute" else [])
            status = ("DIVERGED" if differs else
                      "TRANSFERRED" if hit else "NOT_TRANSFERRED")
            note = (" (config value differs: %s)" % ", ".join(differs)
                    if differs else "")
            result_item = {"Status": status,
                           "Text": "+ %s %s%s%s%s" % (item_kind, name,
                                                      entry.get("Info") or "",
                                                      _as_text(hit, name), note),
                           "Loc": "", "Section": "", "Sub": [], "Plan": None,
                           "Marked": False}
            if differs:
                result_item["FormAdditionConflict"] = True
            result_item = marked(result_item, [name])
            if not hit:
                command_handlers = []
                if item_tag == "Command" and result_item["Status"] != "TEMPORARY":
                    for action in entry.get("Actions") or ():
                        handler_item = check_handler(
                            result_item["Text"], action.get("Handler") or "", "", "")
                        if not (handler_item is not None
                                and (handler_item.get("Plan") or {}).get(
                                    "ManualReason")):
                            continue
                        result_item = handler_item
                        result_item["Plan"]["BlockedHandlers"] = [
                            action_entry.get("Handler")
                            for action_entry in entry.get("Actions") or ()]
                        break
                if (result_item.get("Plan") or {}).get("ManualReason"):
                    items.append(result_item)
                    continue
                if item_tag == "Command" and call_actions:
                    for action in call_actions:
                        ext_method = (get_method_safe(ext_lines, action.get("Handler"))
                                      if action.get("Handler") else None)
                        if ext_method is not None:
                            command_handlers.append({
                                "Handler": action.get("Handler"),
                                "ExtM": ext_method})
                if command_handlers:
                    result_item["Plan"] = {
                        "Kind": "command-bind", "Node": entry["Node"],
                        "Name": name, "Handlers": command_handlers,
                        "ExtLines": ext_lines, "Rel": module_rel}
                    result_item["PlanKey"] = "+ %s %s" % (item_kind, name)
                elif not call_actions:
                    plan_kind = {"attribute": "attribute", "command": "command"}.get(
                        item_kind, "parameter")
                    result_item["Plan"] = {"Kind": plan_kind, "Node": entry["Node"],
                                           "Name": name}
                    if item_tag == "Command":
                        result_item["Plan"]["Rel"] = module_rel
                        result_item["Plan"]["Handlers"] = [
                            {"Handler": action.get("Handler"), "ExtM": ext_method}
                            for action in entry.get("Actions") or ()
                            for ext_method in [get_method_safe(
                                ext_lines, action.get("Handler"))
                                if action.get("Handler") else None]
                            if ext_method is not None]
                    result_item["PlanKey"] = "+ %s %s" % (item_kind, name)
            items.append(result_item)

    # Columns the extension adds to an attribute of the configuration.
    if diff.get("Columns"):
        attribute_map = form_diff.get_section_map(cfg_root, "Attributes", "Attribute")
        attribute_names = list(attribute_map.keys())
        for column in diff["Columns"]:
            label = "+ column %s.%s%s" % (column["Attr"], column["Name"],
                                          column.get("Info") or "")
            attribute_hit = find(attribute_names, column["Attr"])
            own = [column["Attr"], "%s.%s" % (column["Attr"], column["Name"])]
            if not attribute_hit:
                items.append(marked({
                    "Status": "NOT_TRANSFERRED",
                    "Text": label + " (attribute not in config)",
                    "Loc": "", "Section": "", "Sub": [], "Plan": None,
                    "Marked": False}, own))
                continue
            columns = [node.get("name") for node in form_diff.find_children(
                attribute_map[attribute_hit], "Columns", "Column",
                form_diff.D_NS, form_diff.D_NS) if node.get("name") is not None]
            hit = find(columns, column["Name"])
            status = "TRANSFERRED" if hit else "NOT_TRANSFERRED"
            result_item = {"Status": status,
                           "Text": label + _as_text(hit, column["Name"]),
                           "Loc": "", "Section": "", "Sub": [], "Plan": None,
                           "Marked": False}
            if not hit:
                result_item["Plan"] = {"Kind": "column", "Node": column["Node"],
                                       "Attr": column["Attr"]}
                result_item["PlanKey"] = label
            items.append(marked(result_item, own))

    # Form properties.
    if diff.get("FormProps"):
        current_props = form_diff.get_prop_map(cfg_root, root=True)
        for prop in diff["FormProps"]:
            result = form_diff.get_prop_transfer(
                current_props, prop, prefix, scope, reference_names, ref_map)
            status = ("TRANSFERRED" if result == "ok" else
                      "NOT_TRANSFERRED" if result == "pending" else "DIVERGED")
            why = " (config value differs)" if result == "differs" else ""
            result_item = {"Status": status,
                           "Text": "~ form %s%s"
                                   % (form_diff.get_prop_change_text(prop), why),
                           "Loc": "", "Section": "", "Sub": [], "Plan": None,
                           "Marked": False}
            if result == "pending":
                result_item["Plan"] = {"Kind": "formprop", "Props": [prop],
                                       "ExtRoot": diff["Root"]}
                result_item["PlanKey"] = "~ form %s" % prop["Key"]
            items.append(result_item)

    # Conditional appearance rules: present in the configuration, references
    # resolved through the scope; a raw old key that only changed references is
    # never a clean NOT_TRANSFERRED.
    if diff.get("Appearance"):
        have, old_keys = [], []
        for node in cfg_root.findall("d:Attributes/d:ConditionalAppearance/dcsset:item",
                                     form_diff.NS):
            have.append(form_diff.get_form_property_key(node, prefix,
                                                        ref_map=ref_map))
            old_keys.append(form_diff.get_cmp_key(node, prefix))
        for rule in diff["Appearance"]:
            bad = []
            key = form_diff.get_form_property_key(
                rule["Node"], prefix, scope, reference_names, bad, ref_map)
            in_config = key in have
            mark = "+" if rule["Kind"] == "added" else "-"
            label = "%s conditional appearance rule %s" % (
                mark, form_diff.get_appearance_text(rule["Node"]))
            old_key = form_diff.get_cmp_key(rule["Node"], prefix)
            if bad or (not in_config and old_key in old_keys):
                reason = bad[0] if bad else "form references differ"
                items.append({"Status": "DIVERGED",
                              "Text": "%s (%s)" % (label, reason), "Loc": "",
                              "Section": "", "Sub": [], "Plan": None,
                              "Marked": False})
                continue
            done = in_config if rule["Kind"] == "added" else not in_config
            status = "TRANSFERRED" if done else "NOT_TRANSFERRED"
            result_item = {"Status": status, "Text": label, "Loc": "",
                           "Section": "", "Sub": [], "Plan": None,
                           "Marked": False}
            if not done:
                result_item["Plan"] = {"Kind": "appearance", "Rule": rule["Node"],
                                       "Add": rule["Kind"] == "added"}
                result_item["PlanKey"] = label
            items.append(result_item)

    # Whole blocks (command interface).
    for block in diff.get("Blocks") or ():
        cfg_block = None
        xpath = block.get("XPath") or ""
        if cfg_root is not None and xpath:
            try:
                cfg_block = cfg_root.find(xpath, form_diff.NS)
            except Exception:  # noqa: BLE001 - a malformed path is simply not found
                cfg_block = None
        same = (form_diff.get_cmp_key(cfg_block, prefix) or "").lower() == (
            form_diff.get_cmp_key(block.get("Node"), prefix) or "").lower()
        items.append({"Status": "TRANSFERRED" if same else "NOT_TRANSFERRED",
                      "Text": "~ %s" % block.get("Name"), "Loc": "", "Section": "",
                      "Sub": [], "Plan": None, "Marked": False})

    # Events: the configuration handler is looked up by scope+name only; the
    # callType never narrows the lookup, and an own event is bound regardless of
    # its callType when the configuration has no handler for it.
    for event in diff.get("Events") or ():
        event_scope = event.get("Scope") or ""
        target = cfg_root
        if event_scope:
            hit = find(names, event_scope)
            target = index[hit]["Node"] if hit else None
        cfg_handler = ""
        if target is not None:
            for candidate in form_diff.get_event_list(target):
                if candidate["Name"].lower() == (event.get("Name") or "").lower():
                    cfg_handler = candidate["Handler"]
                    break
        label = "event %s" % form_diff.get_event_text(event)
        checked = check_handler(label, event.get("Handler") or "", cfg_handler,
                                "no %s handler in config" % (event.get("Name") or ""))
        kind = call_type_kind(event.get("CallType"))
        ext_method = (get_method_safe(ext_lines, event.get("Handler"))
                      if event.get("Handler") else None)
        cfg_method = (get_method_safe(cfg_lines, cfg_handler)
                      if cfg_handler else None)
        if (checked is not None
                and not (checked.get("Plan") or {}).get("ManualReason")
                and kind and ext_method and cfg_method
                and checked["Status"] != "TRANSFERRED"):
            checked["Plan"] = {"Kind": "intercept", "Type": kind,
                               "ExtM": ext_method, "CfgM": cfg_method,
                               "Rel": module_rel, "Label": label}
            checked["PlanKey"] = label
        if (checked is not None
                and not (checked.get("Plan") or {}).get("ManualReason")
                and ext_method and not cfg_handler
                and checked["Status"] != "TRANSFERRED"):
            plan_key = "event %s%s" % (
                "%s." % event_scope if event_scope else "", event.get("Name") or "")
            checked["Plan"] = {"Kind": "event-bind", "ExtM": ext_method,
                               "ExtLines": ext_lines, "Rel": module_rel,
                               "Scope": event_scope, "Name": event.get("Name"),
                               "Handler": event.get("Handler")}
            checked["PlanKey"] = plan_key
        if checked is not None:
            checked = marked(checked, [event_scope])
            items.append(checked)
        if form_interceptors is not None and kind and cfg_method:
            form_interceptors.append({"Rel": module_rel,
                                      "DeclIdx": cfg_method["DeclIdx"],
                                      "Item": checked})

    # An element of BaseForm the main part lacks: the configuration's form has
    # changed since the borrowing, so this is never reported as transferred.
    for name in diff.get("Removed") or ():
        items.append({"Status": "DIVERGED",
                      "Text": "! %s (in BaseForm, not in the extension's form: "
                              "the configuration's form changed since the borrowing)"
                              % name, "Loc": "", "Section": "", "Sub": [],
                      "Plan": None, "Marked": False})
    return items
