#!/usr/bin/env python3
# meta-remove v1.17 — Remove metadata object from 1C configuration dump
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Canonical: the reference check uses the shared engine (_common/metadata_refs.py, the
# Python twin of upstream _common/MetadataReferences.ps1): full type map, derived
# XML/BSL types, form slots, root Configuration.xml <Properties>, case-insensitive
# with identifier boundaries.

import argparse
import json
import os
import re
import sys
import shutil
from lxml import etree


# ============================================================
# Support guard (Ext/ParentConfigurations.bin) — see docs/support-manage.md
# Shared implementation: tools/_shared/support_guard.py (Python counterpart of the
# guard built into the PowerShell scripts — same .dev.env SUPPORT_GUARD key,
# .v8-project.json is documentation-only for this guard, see docs/db-manage.md).
# ============================================================
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "_shared"))
import support_guard  # noqa: E402
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "_common"))
import metadata_refs  # noqa: E402

# --- Type -> plural directory mapping ---

# Canonical: the type map comes from the shared engine (upstream Get-1CMetaTypeMaps),
# so the 7 kinds added upstream (DocumentNumerator, CommonCommand, CommandGroup,
# Style, Bot, PaletteColor, IntegrationService) are supported here as well.
TYPE_PLURAL_MAP = metadata_refs.TYPE_PLURAL_MAP


# Type -> reference type names (used in XML <v8:Type> elements)
TYPE_REF_NAMES = {
    "Catalog": ["CatalogRef", "CatalogObject"],
    "Document": ["DocumentRef", "DocumentObject"],
    "Enum": ["EnumRef"],
    "ExchangePlan": ["ExchangePlanRef", "ExchangePlanObject"],
    "ChartOfAccounts": ["ChartOfAccountsRef", "ChartOfAccountsObject"],
    "ChartOfCharacteristicTypes": ["ChartOfCharacteristicTypesRef", "ChartOfCharacteristicTypesObject"],
    "ChartOfCalculationTypes": ["ChartOfCalculationTypesRef", "ChartOfCalculationTypesObject"],
    "BusinessProcess": ["BusinessProcessRef", "BusinessProcessObject"],
    "Task": ["TaskRef", "TaskObject"],
}

# Type -> Russian manager name (used in BSL code)
TYPE_RU_MANAGER = {
    "Catalog": "\u0421\u043f\u0440\u0430\u0432\u043e\u0447\u043d\u0438\u043a\u0438",
    "Document": "\u0414\u043e\u043a\u0443\u043c\u0435\u043d\u0442\u044b",
    "Enum": "\u041f\u0435\u0440\u0435\u0447\u0438\u0441\u043b\u0435\u043d\u0438\u044f",
    "Constant": "\u041a\u043e\u043d\u0441\u0442\u0430\u043d\u0442\u044b",
    "InformationRegister": "\u0420\u0435\u0433\u0438\u0441\u0442\u0440\u044b\u0421\u0432\u0435\u0434\u0435\u043d\u0438\u0439",
    "AccumulationRegister": "\u0420\u0435\u0433\u0438\u0441\u0442\u0440\u044b\u041d\u0430\u043a\u043e\u043f\u043b\u0435\u043d\u0438\u044f",
    "AccountingRegister": "\u0420\u0435\u0433\u0438\u0441\u0442\u0440\u044b\u0411\u0443\u0445\u0433\u0430\u043b\u0442\u0435\u0440\u0438\u0438",
    "CalculationRegister": "\u0420\u0435\u0433\u0438\u0441\u0442\u0440\u044b\u0420\u0430\u0441\u0447\u0435\u0442\u0430",
    "ChartOfAccounts": "\u041f\u043b\u0430\u043d\u044b\u0421\u0447\u0435\u0442\u043e\u0432",
    "ChartOfCharacteristicTypes": "\u041f\u043b\u0430\u043d\u044b\u0412\u0438\u0434\u043e\u0432\u0425\u0430\u0440\u0430\u043a\u0442\u0435\u0440\u0438\u0441\u0442\u0438\u043a",
    "ChartOfCalculationTypes": "\u041f\u043b\u0430\u043d\u044b\u0412\u0438\u0434\u043e\u0432\u0420\u0430\u0441\u0447\u0435\u0442\u0430",
    "BusinessProcess": "\u0411\u0438\u0437\u043d\u0435\u0441\u041f\u0440\u043e\u0446\u0435\u0441\u0441\u044b",
    "Task": "\u0417\u0430\u0434\u0430\u0447\u0438",
    "ExchangePlan": "\u041f\u043b\u0430\u043d\u044b\u041e\u0431\u043c\u0435\u043d\u0430",
    "Report": "\u041e\u0442\u0447\u0435\u0442\u044b",
    "DataProcessor": "\u041e\u0431\u0440\u0430\u0431\u043e\u0442\u043a\u0438",
    "DocumentJournal": "\u0416\u0443\u0440\u043d\u0430\u043b\u044b\u0414\u043e\u043a\u0443\u043c\u0435\u043d\u0442\u043e\u0432",
    "CommonModule": None,
}

MD_NS = "http://v8.1c.ru/8.3/MDClasses"
V8_NS = "http://v8.1c.ru/8.1/data/core"

NSMAP = {"md": MD_NS, "v8": V8_NS}


def safe_segment(name, what):
    text = str(name)
    if (text == '' or text in ('.', '..') or '/' in text or '\\' in text
            or re.match(r'^[A-Za-z]:', text) is not None
            or re.search(r'[\x00-\x1f]', text) is not None):
        print(f"[ERROR] {what} {text!r} is not a single file-name segment")
        sys.exit(1)


def assert_writable_target(path, what):
    """A file we are about to mutate: canonical inside the config root, not a symlink
    and not a hardlink.

    Local hardening: save_xml_bom() rewrites in place (open 'wb' truncates the inode),
    so a file with more than one link would change bytes OUTSIDE the configuration
    tree as well. Removal therefore refuses such a target before the first write.
    """
    src_real = os.path.realpath(path)
    root_real = os.path.realpath(CONFIG_ROOT)
    if os.path.islink(path):
        print(f"[ERROR] refusing to modify {what} through a symlink: {path}")
        sys.exit(1)
    try:
        inside = os.path.commonpath([root_real, src_real]) == root_real
    except ValueError:
        inside = False
    if not inside:
        print(f"[ERROR] refusing to modify {what} outside the configuration directory: {path}")
        sys.exit(1)
    if os.path.exists(path) and os.stat(path).st_nlink > 1:
        print(f"[ERROR] refusing to modify {what}: {path} is hardlinked "
              "(an in-place rewrite would change bytes outside the configuration)")
        sys.exit(1)


def preflight_tree(config_root):
    """Before ANY mutation: refuse a symlink anywhere in the tree and a hardlinked
    XML file. Both can carry an external alias that an in-place rewrite would change.
    Strict on purpose — a hardlinked dump XML is not a normal configuration layout."""
    root_real = os.path.realpath(config_root)
    for dirpath, dirnames, filenames in os.walk(config_root, followlinks=False):
        for name in list(dirnames) + list(filenames):
            full = os.path.join(dirpath, name)
            if os.path.islink(full):
                print(f"[ERROR] refusing to touch a symlink during removal: {full}")
                sys.exit(1)
            if not name.lower().endswith(".xml"):
                continue
            try:
                st = os.stat(full)
            except OSError:
                continue
            if st.st_nlink > 1:
                print(f"[ERROR] refusing to touch hardlinked XML during removal: {full} "
                      f"({st.st_nlink} links)")
                sys.exit(1)
    # The registry is written too, and it may sit outside os.walk's XML pass only if
    # the layout is unusual — check it explicitly.
    for registry in (os.path.join(config_root, "Configuration.xml"),):
        if os.path.isfile(registry):
            st = os.stat(registry)
            if st.st_nlink > 1:
                print(f"[ERROR] refusing to touch hardlinked XML during removal: {registry} "
                      f"({st.st_nlink} links)")
                sys.exit(1)


def confine(root, path, what):
    """Destructive targets must resolve under the configuration root (canonical
    realpath, so an existing symlink in the path cannot point outside)."""
    root_real = os.path.realpath(root)
    real = os.path.realpath(path)
    try:
        common = os.path.commonpath([root_real, real])
    except ValueError:
        common = ''
    if common != root_real:
        print(f"[ERROR] refusing to touch {what} outside the configuration directory: {path}")
        sys.exit(1)
    return real


def localname(el):
    return etree.QName(el.tag).localname


def save_xml_bom(tree, path):
    xml_bytes = etree.tostring(tree, xml_declaration=True, encoding="UTF-8")
    xml_bytes = xml_bytes.replace(b"<?xml version='1.0' encoding='UTF-8'?>", b'<?xml version="1.0" encoding="utf-8"?>')
    if not xml_bytes.endswith(b"\n"):
        xml_bytes += b"\n"
    with open(path, "wb") as f:
        f.write(b"\xef\xbb\xbf")
        f.write(xml_bytes)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Remove metadata object from 1C configuration dump", allow_abbrev=False)
    parser.add_argument("-ConfigDir", required=True)
    parser.add_argument("-Object", required=True)
    parser.add_argument("-DryRun", action="store_true")
    parser.add_argument("-KeepFiles", action="store_true")
    parser.add_argument("-Force", action="store_true")
    args = parser.parse_args()

    config_dir = args.ConfigDir
    if not os.path.isabs(config_dir):
        config_dir = os.path.join(os.getcwd(), config_dir)

    if not os.path.isdir(config_dir):
        print(f"[ERROR] Config directory not found: {config_dir}")
        sys.exit(1)
    config_dir = os.path.realpath(config_dir)
    global CONFIG_ROOT
    CONFIG_ROOT = config_dir

    config_xml = os.path.join(config_dir, "Configuration.xml")
    if not os.path.isfile(config_xml):
        print(f"[ERROR] Configuration.xml not found in: {config_dir}")
        sys.exit(1)

    # --- Parse object spec ---
    # A table of an external data source is the only four-part name: it lives inside
    # the source, is listed in the source's ChildObjects, not in Configuration.xml.
    eds_source = None
    eds_match = re.match(r'^ExternalDataSource\.([^.]+)\.Table\.(.+)$', args.Object)
    if eds_match:
        eds_source = eds_match.group(1)
        obj_type = "Table"
        obj_name = eds_match.group(2)
        safe_segment(eds_source, "ExternalDataSource name")
        safe_segment(obj_name, "ExternalDataSource table name")
        type_plural = os.path.join("ExternalDataSources", eds_source, "Tables")
    else:
        parts = args.Object.split(".", 1)
        if len(parts) != 2 or not parts[0] or not parts[1]:
            print(f"[ERROR] Invalid object format '{args.Object}'. Expected: Type.Name (e.g. Catalog.\u0422\u043e\u0432\u0430\u0440\u044b) "
                  "or ExternalDataSource.\u0418\u0441\u0442\u043e\u0447\u043d\u0438\u043a.Table.\u0422\u0430\u0431\u043b\u0438\u0446\u0430")
            sys.exit(1)
        obj_type = parts[0]
        obj_name = parts[1]
        safe_segment(obj_name, f"{obj_type} name")
        if obj_type not in TYPE_PLURAL_MAP:
            print(f"[ERROR] Unknown type '{obj_type}'. Supported: {', '.join(TYPE_PLURAL_MAP.keys())}")
            sys.exit(1)
        type_plural = TYPE_PLURAL_MAP[obj_type]

    # Registry where the object is listed: Configuration.xml, or the source file for a table.
    if eds_source:
        registry_xml = os.path.join(config_dir, "ExternalDataSources", f"{eds_source}.xml")
        registry_root = "ExternalDataSource"
        registry_label = f"ExternalDataSources/{eds_source}.xml"
        if not os.path.isfile(registry_xml):
            print(f"[ERROR] \u0412\u043d\u0435\u0448\u043d\u0438\u0439 \u0438\u0441\u0442\u043e\u0447\u043d\u0438\u043a '{eds_source}' \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d: {registry_label}")
            sys.exit(1)
    else:
        registry_xml = config_xml
        registry_root = "Configuration"
        registry_label = "Configuration.xml"

    print(f"=== meta-remove: {obj_type}.{obj_name} ===")
    print()

    if args.DryRun:
        print("[DRY-RUN] No changes will be made")
        print()

    actions = 0
    errors = 0

    # --- 1. Find object files ---
    type_dir = os.path.join(config_dir, type_plural)
    obj_xml = confine(config_dir, os.path.join(type_dir, f"{obj_name}.xml"), "object XML")
    obj_dir = confine(config_dir, os.path.join(type_dir, obj_name), "object directory")

    # Support guard — removal requires the object be снят-с-поддержки (f1=2).
    support_guard.assert_edit_allowed(obj_xml, "removed")

    has_xml = os.path.isfile(obj_xml)
    has_dir = os.path.isdir(obj_dir)

    if not has_xml and not has_dir:
        # Check if registered in Configuration.xml before proceeding
        cfg_check_tree = etree.parse(registry_xml, etree.XMLParser(remove_blank_text=False))
        cfg_check_root = cfg_check_tree.getroot()
        child_objects = cfg_check_root.find(f"{{{MD_NS}}}{registry_root}/{{{MD_NS}}}ChildObjects")
        registered_in_cfg = False
        if child_objects is not None:
            for child in child_objects:
                if isinstance(child.tag, str) and etree.QName(child.tag).localname == obj_type and (child.text or "").strip() == obj_name:
                    registered_in_cfg = True
                    break
        if not registered_in_cfg:
            print(f"[ERROR] Object not found: {type_plural}/{obj_name}.xml and not registered in {registry_label}")
            sys.exit(1)
        print(f"[WARN]  Object files not found: {type_plural}/{obj_name}.xml")
        print("        Proceeding with deregistration only...")
    else:
        if has_xml:
            print(f"[FOUND] {type_plural}/{obj_name}.xml")
        if has_dir:
            file_count = sum(len(files) for _, _, files in os.walk(obj_dir))
            print(f"[FOUND] {type_plural}/{obj_name}/ ({file_count} files)")

    # --- 2. Reference check ---
    print()
    print("--- Reference check ---")

    # Canonical shared engine (tools/_common/MetadataReferences.ps1): derived XML/BSL
    # types, manager and singular names, CommonModule handler tags and calls, global
    # BSL functions, form slots and the root Configuration.xml <Properties>, matched
    # case-insensitively with identifier boundaries (Catalog.Товары does not match
    # Catalog.ТоварыНаСкладах).
    # Canonical: only the object's own DIRECTORY is a prefix to skip; the descriptor is
    # excluded by exact path, so a sibling like Catalogs/Товары.xmlOther.xml is scanned.
    exclude_prefixes = []
    if has_dir:
        exclude_prefixes.append(os.path.normcase(obj_dir) + os.sep)
    try:
        scan = metadata_refs.find_metadata_references(
            config_dir, obj_type, obj_name,
            eds_source=eds_source or "",
            exclude_file=obj_xml if has_xml else "",
            exclude_dir_prefixes=exclude_prefixes,
            include_subsystems=False)
    except OSError as exc:
        # Fail closed: an unreadable XML/BSL may hold a reference, so nothing is deleted.
        print(f"[ERROR] Cannot read {getattr(exc, 'filename', '') or exc}: {exc} — "
              f"nothing changed")
        sys.exit(1)
    references = [{"File": ref["file"], "Pattern": ref["pattern"]}
                  for ref in scan["references"] if not ref["form_slot"]]
    form_slot_files = scan["form_slot_files"]

    # Local hardening: before ANY mutation (form slots, registry, deletion) refuse a
    # symlink that leaves the configuration tree and a subsystem cycle.
    preflight_tree(config_dir)

    # Form slots of the removed object: <DefaultListForm>Catalog.X.Form.Y</...>,
    # <ChoiceForm>, <SettingsStorage>, a home-page item. Without -Force they block;
    # with -Force exactly these slots are cleared to <Tag/> (the platform keeps empty
    # slots), the rest of the owner file is untouched.
    form_slots = []
    for full_path in sorted(form_slot_files):
        try:
            slot_parser = etree.XMLParser(remove_blank_text=False, resolve_entities=False,
                                          load_dtd=False, no_network=True)
            slot_tree = etree.parse(full_path, slot_parser)
        except Exception:
            continue
        rel = form_slot_files[full_path]
        changed = False
        for node in slot_tree.getroot().iter():
            if not isinstance(node.tag, str):
                continue
            value = (node.text or "").strip()
            if value and metadata_refs.form_slot_value_matches(
                    value, obj_type, obj_name, scan["target_ref"]):
                form_slots.append((full_path, rel, localname(node), value))
                if args.Force and not args.DryRun:
                    node.text = None
                    changed = True
        if changed:
            assert_writable_target(full_path, "form-slot owner")
            save_xml_bom(slot_tree, full_path)

    if form_slots:
        print("--- Form slots ---")
        for _path, rel, tag, value in form_slots[:20]:
            print(f"        {rel}")
            print(f"          slot: <{tag}>{value}</{tag}>")
        if args.Force:
            print(f"[OK]    Cleared {len(form_slots)} form slot(s)")
        else:
            for _path, rel, tag, value in form_slots:
                references.append({"File": rel, "Pattern": f"<{tag}>{value}</{tag}>"})
            print()

    if references:
        print(f"[WARN]  Found {len(references)} reference(s) to {obj_type}.{obj_name}:")
        print()
        shown = 0
        for ref in references:
            print(f"        {ref['File']}")
            print(f"          pattern: {ref['Pattern']}")
            shown += 1
            if shown >= 20:
                remaining = len(references) - shown
                if remaining > 0:
                    print(f"        ... and {remaining} more")
                break
        print()

        if not args.Force:
            print(f"[ERROR] Cannot remove: object has {len(references)} reference(s).")
            print("        The user decides: fix the references, keep the object, or")
            print("        re-run with -Force — form references are cleared.")
            sys.exit(1)
        else:
            print("[WARN]  -Force specified, proceeding despite references")
    else:
        print("[OK]    No references found")

    # --- 3. Remove from the registry ChildObjects (Configuration.xml or source file) ---
    print()
    print(f"--- {registry_label} ---")

    xml_parser = etree.XMLParser(remove_blank_text=False)
    tree = etree.parse(registry_xml, xml_parser)
    xml_root = tree.getroot()

    cfg_node = xml_root.find(f"{{{MD_NS}}}{registry_root}")
    if cfg_node is None:
        print(f"[ERROR] {registry_root} element not found in {registry_label}")
        errors += 1
    else:
        child_objects = cfg_node.find(f"{{{MD_NS}}}ChildObjects")
        if child_objects is not None:
            found = False
            for child in list(child_objects):
                if not isinstance(child.tag, str):
                    continue
                if localname(child) == obj_type and (child.text or "").strip() == obj_name:
                    found = True
                    if not args.DryRun:
                        # The removed node's tail carries the indentation before the NEXT
                        # sibling; transfer it to the previous sibling / parent text so the
                        # rest of the file keeps its formatting (Remove-NodeWithIndent).
                        prev = child.getprevious()
                        tail = child.tail
                        if prev is not None:
                            if prev.tail and not prev.tail.strip():
                                prev.tail = tail
                        elif not (child_objects.text or '').strip():
                            child_objects.text = tail
                        child_objects.remove(child)
                    print(f"[OK]    Removed <{obj_type}>{obj_name}</{obj_type}> from ChildObjects")
                    actions += 1
                    break
            if not found:
                print(f"[WARN]  <{obj_type}>{obj_name}</{obj_type}> not found in ChildObjects")

        # Save Configuration.xml
        if actions > 0 and not args.DryRun:
            assert_writable_target(registry_xml, "registry")
            save_xml_bom(tree, registry_xml)
            print(f"[OK]    {registry_label} saved")

    # --- 4. Remove from subsystem Content ---
    print()
    print("--- Subsystems ---")

    subsystems_dir = os.path.join(config_dir, "Subsystems")
    subsystems_found = 0
    subsystems_cleaned = 0

    visited_subdirs = set()

    def remove_from_subsystems(dir_path):
        nonlocal subsystems_found, subsystems_cleaned

        if not os.path.isdir(dir_path):
            return
        real_dir = os.path.realpath(dir_path)
        if real_dir in visited_subdirs:
            print(f"[ERROR] subsystem directory cycle: {dir_path}")
            sys.exit(1)
        visited_subdirs.add(real_dir)

        for fname in os.listdir(dir_path):
            if not fname.lower().endswith(".xml"):
                continue
            xml_file = os.path.join(dir_path, fname)
            if not os.path.isfile(xml_file):
                continue

            ss_parser = etree.XMLParser(remove_blank_text=False)
            try:
                ss_tree = etree.parse(xml_file, ss_parser)
            except Exception:
                continue

            ss_root = ss_tree.getroot()
            ss_node = None
            for child in ss_root:
                if isinstance(child.tag, str) and localname(child) == "Subsystem":
                    ss_node = child
                    break
            if ss_node is None:
                continue

            props_node = ss_node.find(f"{{{MD_NS}}}Properties")
            if props_node is None:
                continue

            content_node = props_node.find(f"{{{MD_NS}}}Content")
            if content_node is None:
                continue

            ss_name_node = props_node.find(f"{{{MD_NS}}}Name")
            ss_name = ss_name_node.text if ss_name_node is not None and ss_name_node.text else os.path.splitext(fname)[0]

            target_ref = f"{obj_type}.{obj_name}"
            modified = False

            for item in list(content_node):
                if not isinstance(item.tag, str):
                    continue
                val = (item.text or "").strip()
                if val == target_ref:
                    subsystems_found += 1
                    if not args.DryRun:
                        content_node.remove(item)
                        modified = True
                    print(f"[OK]    Removed from subsystem '{ss_name}'")
                    subsystems_cleaned += 1

            if modified and not args.DryRun:
                assert_writable_target(xml_file, "subsystem")
                save_xml_bom(ss_tree, xml_file)

            # Recurse into child subsystems
            base_name = os.path.splitext(fname)[0]
            child_dir = os.path.join(dir_path, base_name, "Subsystems")
            if os.path.isdir(child_dir):
                assert_writable_target(os.path.join(child_dir, "x"), "subsystem directory")
                remove_from_subsystems(child_dir)

    if os.path.isdir(subsystems_dir):
        remove_from_subsystems(subsystems_dir)
        if subsystems_cleaned == 0:
            print("[OK]    Not referenced in any subsystem")
    else:
        print("[OK]    No Subsystems directory")

    # --- 5. Delete object files ---
    print()
    print("--- Files ---")

    if not args.KeepFiles:
        if has_dir and not args.DryRun:
            shutil.rmtree(obj_dir)
            print(f"[OK]    Deleted directory: {type_plural}/{obj_name}/")
            actions += 1
        elif has_dir:
            print(f"[DRY]   Would delete directory: {type_plural}/{obj_name}/")
            actions += 1

        if has_xml and not args.DryRun:
            os.remove(obj_xml)
            print(f"[OK]    Deleted file: {type_plural}/{obj_name}.xml")
            actions += 1
        elif has_xml:
            print(f"[DRY]   Would delete file: {type_plural}/{obj_name}.xml")
            actions += 1

        if not has_xml and not has_dir:
            print("[OK]    No files to delete")
    else:
        print("[SKIP]  File deletion skipped (-KeepFiles)")

    # --- Summary ---
    print()
    total_actions = actions + subsystems_cleaned
    if args.DryRun:
        print(f"=== Dry run complete: {total_actions} actions would be performed ===")
    else:
        print(f"=== Done: {total_actions} actions performed ({subsystems_cleaned} subsystem references removed) ===")

    if errors > 0:
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
