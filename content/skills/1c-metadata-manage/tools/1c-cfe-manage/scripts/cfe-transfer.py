#!/usr/bin/env python3
# cfe-transfer — Python port of cfe-transfer.ps1 v1.62
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# v1.62 upstream delta: `-ExecutionPolicy Bypass` on the nested PowerShell validator launches only;
# this peer runs the Python validators directly, so no behaviour changes. No PowerShell runtime and
# no 1C platform run are claimed for this port.
#
# -Mode check over object metadata, BSL modules and form changes:
#   * own object presence in the configuration (any kind);
#   * adopted object property overrides: Extended scalars and type extensions
#     (Notify / no-mode differences are MANUAL), CommonModule and other kinds;
#   * direct own children of adopted objects (attributes, tabular sections with
#     nested columns, file-backed forms/templates/commands) and their property
#     overrides; predefined items by name;
#   * own methods of a borrowed CommonModule (declaration and body comparison);
#   * &Перед / &После / &Вместо heuristics, &ИзменениеИКонтроль
#     (absorbed / pending / disputed), module code outside methods;
#   * temporary marks («Временно», «Не переносить»).
# -Mode transfer writes own objects of every supported kind and the own children of
#   borrowed owners. The registration shape follows the source: an inline child
#   registers inline, a scalar reference stays scalar. One staged transaction
#   commits the batch — every written target is restored from a backup on a caught
#   failure, and backups are retained when a restore itself fails. Best-effort, not
#   a crash-atomic journal.
# -OutFile is guarded before any report byte: it must stay outside the extension
# and configuration trees, must not be a symlink, and must not share an inode with
# an input source file. Report writes are atomic.
# Limits: no PowerShell host is needed, and neither a PowerShell parity run nor a
# live 1C platform run is claimed; scope and the remaining diagnostics are listed in
# NOTICE.md and docs/cfe-manage.md. Existing Python sibling tools are not modified.

import argparse
import os
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import _cfe_transfer_check as check  # noqa: E402
import _cfe_transfer_safety as safety  # noqa: E402
import _cfe_transfer_settings as transfer_settings  # noqa: E402
import _cfe_transfer_write as write  # noqa: E402

DETAIL_BUDGET = 80
STATUS_ORDER = ("TRANSFERRED", "NOT_TRANSFERRED", "PARTIAL", "DIVERGED",
                "MISSING_IN_CONFIG", "TEMPORARY", "MANUAL")
STATUS_WIDTH = 21


def fail(message):
    sys.stderr.write(message.rstrip() + "\n")
    sys.exit(1)


def resolve_input_path(value):
    path = (value or "").strip()
    if not os.path.isabs(path):
        path = os.path.join(os.getcwd(), path)
    if os.path.isfile(path):
        path = os.path.dirname(path)
    return os.path.abspath(path)


def parse_list(value):
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def resolve_extension_dirs(raw, mode):
    ext_dirs = []
    for part in parse_list(raw):
        path = resolve_input_path(part)
        props = check.read_config_props(path)
        if props and props["IsExtension"]:
            ext_dirs.append(path)
            continue
        if props and not props["IsExtension"]:
            fail("Not an extension (no ConfigurationExtensionPurpose): %s" % path)
        if not os.path.isdir(path):
            fail("Extension not found: %s" % path)
        found = []
        for name in sorted(os.listdir(path), key=lambda value: value):
            full = os.path.join(path, name)
            if not os.path.isdir(full):
                continue
            sub = check.read_config_props(full)
            if sub and sub["IsExtension"]:
                found.append(full)
        if not found:
            fail("Extension Configuration.xml not found: %s (and no extension subfolders)"
                 % os.path.join(path, "Configuration.xml"))
        ext_dirs.extend(found)
    if not ext_dirs:
        fail("No extension given in -ExtensionPath")
    if mode == "transfer" and len(ext_dirs) > 1:
        fail("-Mode transfer takes one extension, got %d: %s"
             % (len(ext_dirs), ", ".join(ext_dirs)))
    return ext_dirs


def resolve_config_dir(raw):
    path = resolve_input_path(raw)
    props = check.read_config_props(path)
    if props is None:
        fail("Config Configuration.xml not found: %s"
             % os.path.join(path, "Configuration.xml"))
    if props["IsExtension"]:
        fail("-ConfigPath is an extension, expected the main configuration: %s" % path)
    return path, props


def name_matches(object_id, name_filter):
    if not name_filter:
        return True
    short = object_id.split(".", 1)[1] if "." in object_id else object_id
    for value in name_filter:
        if value.lower() == object_id.lower():
            return True
        if "." not in value and value.lower() == short.lower():
            return True
    return False


def format_status(status):
    return ("[%s]" % status).ljust(STATUS_WIDTH)


def section_expanded(ext_dir, object_id, section, expand_list):
    for token in expand_list:
        text = token.strip()
        if not text:
            continue
        if text == "*" or text.lower() == object_id.lower():
            return True
        if section and (section.lower() == text.lower().replace("\\", "/").strip("/")
                        or section.lower().startswith(
                            text.lower().replace("\\", "/").strip("/") + "/")):
            return True
        if section:
            full = os.path.join(ext_dir, section).replace("\\", "/")
            if full.lower().startswith(text.lower().replace("\\", "/")):
                return True
    return False


def build_details(record, ext_dir, expand_list):
    lines = []
    folded = 0
    order = []
    by_section = {}
    for item in record["Items"]:
        section = item.get("Section") or ""
        if section not in by_section:
            by_section[section] = []
            order.append(section)
        by_section[section].append(item)
    for section in order:
        opened = section_expanded(ext_dir, record["Id"], section, expand_list)
        shown = [item for item in by_section[section]
                 if opened or item["Status"] != "TRANSFERRED" or item["Marked"]]
        hidden = len(by_section[section]) - len(shown)
        if not section:
            pass
        elif not shown:
            lines.append("    %s: %d transferred" % (section, hidden))
            folded += hidden
            continue
        else:
            lines.append("    %s:" % section)
        indent = "      " if section else "    "
        for item in shown:
            loc = "  %s" % item["Loc"] if item["Loc"] else ""
            lines.append("%s%s%s%s" % (indent, format_status(item["Status"]),
                                       item["Text"], loc))
            for sub in item.get("Sub") or []:
                if sub:
                    lines.append("%s    %s" % (indent, sub))
        if hidden:
            lines.append("%s… %d transferred" % (indent, hidden))
            folded += hidden
    return lines, folded


def build_extension(ext_dir, ext_props, cfg_dir, cfg_props, name_filter, expand_list,
                    dev_prefixes=()):
    unsupported = sorted({obj["Type"] for obj in ext_props["Objects"]
                          if obj["Type"] != "Language"
                          and obj["Type"] not in check.md.CHILD_TYPE_DIR})
    if unsupported:
        fail("[ERROR] unsupported object kind(s): %s. Nothing was written."
             % ", ".join(unsupported))
    cfg_pools = {}
    for obj in cfg_props["Objects"]:
        cfg_pools.setdefault(obj["Type"], []).append(obj["Name"])
    records = []
    matched = 0
    matched_ids = []
    for obj in ext_props["Objects"]:
        if obj["Type"] == "Language":
            continue
        object_id = "%s.%s" % (obj["Type"], obj["Name"])
        if not name_matches(object_id, name_filter):
            continue
        matched += 1
        matched_ids.append(object_id)
        items = check.check_object(ext_dir, cfg_dir, ext_props["Prefix"], obj,
                                   cfg_pools, dev_prefixes)
        if not items:
            continue
        status = check.object_status(items)
        done = sum(1 for item in items if item["Status"] == "TRANSFERRED")
        temp = sum(1 for item in items if item["Status"] == "TEMPORARY")
        complete = (done + temp) == len(items)
        if complete:
            tail = check.plural(len(items), "change")
            if temp:
                tail += " (%d temporary)" % temp
        else:
            tail = "%s: %d transferred, %d remaining" % (
                check.plural(len(items), "change"), done, len(items) - done - temp)
            if temp:
                tail += ", %d temporary" % temp
        record = {
            "Id": object_id, "Items": items, "Status": status,
            "Complete": complete, "Summary": "%s%s — %s"
                                           % (format_status(status), object_id, tail),
            "Details": [], "Folded": 0,
            "Asked": bool(name_filter) or section_expanded(
                ext_dir, object_id, "", expand_list),
        }
        record["Details"], record["Folded"] = build_details(record, ext_dir, expand_list)
        records.append(record)
    return {
        "Dir": ext_dir, "Name": ext_props["Name"],
        "Purpose": ext_props["Purpose"] or "extension",
        "Prefix": ext_props["Prefix"], "Records": records, "Matched": matched,
        "MatchedIds": matched_ids,
    }


def run_transfer(ext_dir, cfg_dir, name_filter, out_path):
    """Own CommonModule / Catalog / CommonTemplate transfer through the guarded transaction."""
    try:
        adopted, own = write.selection_adoption(ext_dir, name_filter)
        if adopted and own:
            plan, written = write.transfer_mixed(ext_dir, cfg_dir,
                                                 name_filter)
        elif adopted:
            try:
                plan, written = write.transfer_forms(ext_dir, cfg_dir, name_filter)
            except write.NoFormChanges:
                if write.predefined_sources_present(ext_dir):
                    plan, written = [], []
                else:
                    plan, written = write.transfer(ext_dir, cfg_dir,
                                                   name_filter)
        else:
            plan, written = write.transfer(ext_dir, cfg_dir, name_filter)
    except write.TransferError as exc:
        fail("[ERROR] %s" % exc)
    lines = ["=== cfe-transfer transfer: %s ===" % ext_dir, ""]
    for entry in plan:
        label = entry.get("Display") or "%s.%s" % (entry["Kind"], entry["Name"])
        if entry.get("Already"):
            lines.append("[TRANSFERRED]        %s — already in configuration" % label)
        elif entry.get("Display"):
            lines.append("[TRANSFERRED]        %s" % label)
        else:
            lines.append("[TRANSFERRED]        %s -> %s"
                         % (label, entry["Target"]))
    for entry in plan:
        for warning in (entry.get("Warnings") or []):
            label = entry.get("Display") or "%s.%s" % (entry["Kind"],
                                                       entry["Name"])
            lines.append("[WARN]        %s — %s" % (label, warning))
    if written:
        lines.append("")
        lines.append("Changed files:")
        for target, _backup in written:
            lines.append("    %s" % os.path.relpath(target, cfg_dir))
        lines.append("Backups retained only on a failed rollback.")
    lines.append("")
    lines.append("=== Summary: %d object(s), %d file(s) written ==="
                 % (len(plan), len(written)))
    if out_path:
        try:
            safety.write_text(out_path, "\n".join(lines) + "\n")
        except OSError as exc:
            # The configuration is already committed: a failed report must never be
            # reported as "nothing changed", and must not trigger a fake rollback.
            sys.stderr.write("[ERROR] changes were committed to the configuration, but the "
                             "report could not be written to %s: %s\n" % (out_path, exc))
            sys.exit(1)
        print("Output written to %s" % out_path)
    else:
        print("\n".join(lines))
    sys.exit(0)


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        description="cfe-transfer partial Python port: check engine and own-CommonModule transfer",
        allow_abbrev=False)
    parser.add_argument("-ExtensionPath", required=True)
    parser.add_argument("-ConfigPath", required=True)
    parser.add_argument("-Mode", default="check")
    parser.add_argument("-Name", default="")
    parser.add_argument("-Limit", type=int, default=150)
    parser.add_argument("-Offset", type=int, default=0)
    parser.add_argument("-Expand", default="")
    parser.add_argument("-Tag", default="")
    parser.add_argument("-OutFile", default="")
    parser.add_argument("-IncludeDefaultRoles", action="store_true")
    args = parser.parse_args(argv)

    mode = (args.Mode or "check").strip().lower()
    if mode not in ("check", "transfer"):
        fail("Invalid -Mode '%s'. Expected: check, transfer" % args.Mode)

    ext_dirs = resolve_extension_dirs(args.ExtensionPath, mode)
    cfg_dir, cfg_props = resolve_config_dir(args.ConfigPath)
    try:
        dev_prefixes = transfer_settings.read_transfer_settings(cfg_dir)["DevPrefix"]
    except transfer_settings.SettingsError as exc:
        fail("[ERROR] %s. Nothing was written." % exc)
    name_filter = parse_list(args.Name)
    expand_list = parse_list(args.Expand)
    # Before any report byte or mutation: never write into the input trees,
    # through a symlink, or to a hardlink of a source file.
    out_path = None
    if args.OutFile:
        try:
            out_path = safety.guard_out_file(args.OutFile, ext_dirs, cfg_dir)
        except safety.UnsafeOutFile as exc:
            fail("[ERROR] %s. Nothing was written." % exc)
    if mode == "transfer":
        run_transfer(ext_dirs[0], cfg_dir, name_filter, out_path)
        return

    extensions = [
        build_extension(ext_dir, check.read_config_props(ext_dir), cfg_dir,
                        cfg_props, name_filter, expand_list, dev_prefixes)
        for ext_dir in ext_dirs
    ]
    if name_filter:
        extensions = [ext for ext in extensions if ext["Matched"]]

    # Detail budget: below it the whole report is printed, above it only summaries and
    # the details of incomplete/asked objects.
    full_count = 0
    for ext in extensions:
        full_count += 3
        for record in ext["Records"]:
            full_count += 1
            if not record["Complete"] or record["Asked"]:
                full_count += len(record["Details"])
    show_details = bool(name_filter or expand_list) or full_count <= DETAIL_BUDGET

    body = []
    any_folded = False
    for ext in extensions:
        body.append("=== cfe-transfer check: %s (%s) -> %s ==="
                    % (ext["Name"], ext["Purpose"], cfg_props["Name"]))
        if ext["Prefix"]:
            body.append("NamePrefix: %s" % ext["Prefix"])
        body.append("")
        shown = 0
        for record in ext["Records"]:
            if record["Complete"] and not show_details:
                continue
            body.append(record["Summary"])
            shown += 1
            if show_details and (not record["Complete"] or record["Asked"]):
                body.extend(record["Details"])
                if record["Folded"]:
                    any_folded = True
        if shown == 0:
            body.append("All changes transferred." if ext["Records"]
                        else "No changes to transfer.")
        body.append("")

    footer = []
    failed = False
    if name_filter:
        matched_ids = [object_id for ext in extensions for object_id in ext["MatchedIds"]]
        selection = []
        for value in name_filter:
            hit = any(value.lower() == object_id.lower()
                      or ("." not in value and value.lower()
                          == object_id.split(".", 1)[1].lower())
                      for object_id in matched_ids)
            if not hit:
                selection.append("[ERROR] -Name: no object matches '%s'" % value)
        if selection:
            failed = True
            if matched_ids:
                selection.insert(0, "[INFO] -Name: matched objects: %s"
                                 % ", ".join(matched_ids))
            else:
                selection.insert(0, "[INFO] -Name: selected 0 objects")
            footer.extend(selection)

    ext_done = 0
    ext_left = 0
    left_total = 0
    for ext in extensions:
        all_items = [item for record in ext["Records"] for item in record["Items"]]
        if not all_items:
            footer.append("=== Summary %s: no changes to transfer ===" % ext["Name"])
            ext_done += 1
            continue
        counts = {status: sum(1 for item in all_items if item["Status"] == status)
                  for status in STATUS_ORDER}
        marked = sum(1 for item in all_items if item["Marked"])
        marked_note = " (%d marked temporary)" % marked if marked else ""
        parts = ["%d transferred%s" % (counts["TRANSFERRED"], marked_note)]
        for status in STATUS_ORDER[1:]:
            if counts[status]:
                parts.append("%d %s" % (counts[status], status.lower().replace("_", " ")))
        footer.append("=== Summary %s: %s — %s ==="
                      % (ext["Name"], check.plural(len(all_items), "change"),
                         ", ".join(parts)))
        left = len(all_items) - counts["TRANSFERRED"] - counts["TEMPORARY"]
        if left > 0:
            ext_left += 1
            left_total += left
            ids = [record["Id"] for record in ext["Records"]
                   if not record["Complete"]]
            shown = ids[:10]
            more = ", …+%d" % (len(ids) - 10) if len(ids) > 10 else ""
            footer.append("Remaining: %s%s" % (", ".join(shown), more))
        else:
            ext_done += 1
    if len(extensions) > 1:
        tail = ", %d with %d remaining" % (ext_left, left_total) if ext_left else ""
        footer.append("=== Total: %d extensions — %d complete%s ==="
                      % (len(extensions), ext_done, tail))
    if not show_details:
        footer.append("Details omitted (%d lines in full). Use -Name <Type.Name>"
                      "[,<Type.Name>] for item details." % full_count)
    if any_folded:
        footer.append("Hint: use -Expand <Type.Name> or a section path to list "
                      "transferred changes, -Expand * for all")

    total = len(body)
    out = []
    offset = max(0, args.Offset)
    limit = max(0, args.Limit)
    if offset > 0 and offset >= total:
        out.append("[INFO] Offset %d exceeds total lines (%d)." % (offset, total))
    else:
        end = min(total, offset + limit)
        if end > offset:
            out.extend(body[offset:end])
        if end < total:
            out.append("[TRUNCATED] Shown %d of %d lines. Use -Offset %d to continue."
                       % (end - offset, total, end))
            out.append("")
    out.extend(footer)

    if out_path:
        safety.write_text(out_path, "\n".join(out) + "\n")
        for line in footer:
            if line.startswith("[ERROR]") or line.startswith("[INFO]"):
                print(line)
        print("Output written to %s" % out_path)
    else:
        print("\n".join(out))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
