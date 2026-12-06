#!/usr/bin/env python3
# remove-template v1.9 — Remove template from 1C object
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Synced with remove-template.ps1 v1.9 (upstream 4a8f523): the emptied <ChildObjects>
#        becomes the compact tag the platform writes, the root XML is serialized in memory
#        before the safety gate, and the dump canon is applied on write (the file's EOL
#        style, no added final newline).
# Local hardening: deletion of a template passes the shared vendor-support guard
#        (`support_guard.assert_edit_allowed(owner, "editable")`, .dev.env SUPPORT_GUARD
#        deny|warn|off) before any write or delete; the .ps1 has no guard for this tool.
# Local: the same hardening remove-template.ps1 carries — preflight parse (the root XML is
#        parsed, planned and rendered before anything is deleted, so a parse failure cannot
#        leave a half-removed tree), a refusal when the template is not registered in
#        ChildObjects, an atomic root-XML write through a temporary file, and the
#        -DryRun / -Force safety gate (refusal without -Force exits 2).

import argparse
import os
import re
import shutil
import sys

from lxml import etree


# ============================================================
# Keep the target file's line endings and never write a literal "&#13;" for the
# indentation this tool inserts (shared helper, see tools/_shared/xml_eol.py).
# ============================================================
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "_shared"))
import support_guard  # noqa: E402
import xml_eol  # noqa: E402

NSMAP = {"md": "http://v8.1c.ru/8.3/MDClasses"}


WINDOWS_DEVICE_NAMES = re.compile(r'(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$')


def ensure_metadata_identifier(value, what):
    """Local hardening: the value becomes a file and directory name, so only a single path
    component is accepted (the .ps1 interpolates it as is)."""
    text = str(value)
    unsafe = (not text or text in (".", "..") or "/" in text or "\\" in text
              or "\x00" in text or os.path.isabs(text) or WINDOWS_DEVICE_NAMES.match(text))
    if unsafe:
        print(f"[ERROR] {what} '{text}' is not a safe file name: expected a single path "
              f"component (no path separators, '..' or drive prefix)", file=sys.stderr)
        sys.exit(1)
    return text


def assert_confined(path, root, what):
    """Local hardening: never read or delete through a path that resolves outside the object."""
    path_real = os.path.realpath(os.path.abspath(path))
    root_real = os.path.realpath(os.path.abspath(root))
    try:
        inside = os.path.commonpath([path_real, root_real]) == root_real
    except ValueError:
        inside = False
    if not inside:
        print(f"[ERROR] {what} '{path}' resolves outside '{root}' — refusing to touch it.",
              file=sys.stderr)
        sys.exit(1)


def render_xml_with_bom(tree, path):
    """Serialize with UTF-8 BOM, the target file's EOL style and its final-newline state."""
    with open(path, "rb") as handle:
        raw = handle.read()
    eol = "\r\n" if b"\r\n" in raw else "\n"
    final_newline = raw.endswith(b"\n")
    xml_eol.normalise_layout(tree)
    xml_bytes = etree.tostring(tree, xml_declaration=True, encoding="UTF-8")
    xml_bytes = xml_bytes.replace(b"<?xml version='1.0' encoding='UTF-8'?>", b'<?xml version="1.0" encoding="utf-8"?>')
    xml_bytes = xml_eol.apply(xml_bytes, eol)
    if final_newline:
        xml_bytes += eol.encode("ascii")
    return b"\xef\xbb\xbf" + xml_bytes


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Remove template from 1C object", allow_abbrev=False)
    parser.add_argument("-ObjectName", "-ProcessorName", required=True)
    parser.add_argument("-TemplateName", required=True)
    parser.add_argument("-SrcDir", default="src")
    parser.add_argument("-DryRun", action="store_true",
                        help="print the plan and change nothing")
    parser.add_argument("-Force", action="store_true",
                        help="confirm the reviewed plan and perform the removal")
    args = parser.parse_args()

    object_name = args.ObjectName
    template_name = ensure_metadata_identifier(args.TemplateName, "Template name")
    src_dir = args.SrcDir

    # --- Checks ---

    root_xml_path = os.path.join(src_dir, f"{object_name}.xml")
    if not os.path.exists(root_xml_path):
        print(f"Корневой файл обработки не найден: {root_xml_path}", file=sys.stderr)
        sys.exit(1)

    processor_dir = os.path.join(src_dir, object_name)
    # Local hardening: -ObjectName and the Templates/ directory must resolve inside SrcDir
    # and the object; a symlinked Templates must not redirect the deletion outside it.
    assert_confined(processor_dir, src_dir, "Object directory")
    templates_dir = os.path.join(processor_dir, "Templates")
    assert_confined(templates_dir, processor_dir, "Templates directory")
    template_meta_path = os.path.join(templates_dir, f"{template_name}.xml")
    template_dir = os.path.join(templates_dir, template_name)

    if not os.path.exists(template_meta_path):
        print(f"Метаданные макета не найдены: {template_meta_path}", file=sys.stderr)
        sys.exit(1)

    # Local hardening: removing a template rewrites the owner's ChildObjects, so it passes
    # the same vendor-support gate as any edit of that object (SKILL.md "Vendor support
    # gate"). The .ps1 has no guard here at all. The guard receives the RESOLVED owner
    # descriptor, never the parent directory, and the descriptor must resolve inside SrcDir,
    # so a symlinked owner cannot move the check onto an arbitrary file.
    assert_confined(root_xml_path, src_dir, "Owner descriptor")
    support_guard.assert_edit_allowed(os.path.realpath(os.path.abspath(root_xml_path)),
                                      "editable")

    # --- Preflight: parse and modify the XML in memory before deleting anything ---

    root_xml_full = os.path.abspath(root_xml_path)
    parser_xml = etree.XMLParser(remove_blank_text=False)
    tree = etree.parse(root_xml_full, parser_xml)
    root = tree.getroot()

    # Remove <Template>TemplateName</Template> from ChildObjects
    template_node_found = False
    for node in root.findall(".//md:ChildObjects/md:Template", NSMAP):
        if node.text and node.text.strip() == template_name:
            template_node_found = True
            parent = node.getparent()
            prev = node.getprevious()
            # Exactly one whitespace separator must go with the entry, the way
            # remove-template.ps1 drops the single preceding whitespace node.
            # In lxml the separator *before* the node lives in prev.tail (or in
            # parent.text for the first child) and the one *after* it lives in
            # node.tail, which `remove` takes along. Clearing prev.tail as well
            # would drop both, so the neighbours close up: the entry that
            # followed joins the previous line, and a removed last entry pulls
            # </ChildObjects> onto the line of the entry before it. Hand
            # node.tail over instead — one separator leaves, one stays.
            if prev is not None:
                if prev.tail and prev.tail.strip() == "":
                    prev.tail = node.tail
            else:
                # First child — the separator before it is parent.text.
                if parent.text and parent.text.strip() == "":
                    parent.text = node.tail
            parent.remove(node)
            # An emptied container would keep the whitespace indent and serialize as
            # <ChildObjects>\n\t\t</ChildObjects>; the platform writes only <ChildObjects/>
            # (1394 self-closing ones in acc+erp, empty pairs in none).
            if not any(isinstance(ch.tag, str) for ch in parent):
                parent.text = None
            break

    if not template_node_found:
        print(f"Template is not registered in ChildObjects: {template_name}", file=sys.stderr)
        sys.exit(1)

    # Clear MainDataCompositionSchema if it pointed to this template
    main_dcs = root.find(".//md:MainDataCompositionSchema", NSMAP)
    if main_dcs is not None and main_dcs.text:
        if re.search(rf"Template\.{re.escape(template_name)}$", main_dcs.text):
            main_dcs.text = ""
            print("[PLAN] Clear MainDataCompositionSchema")

    # Render now: a serialization failure must surface before anything is deleted.
    payload = render_xml_with_bom(tree, root_xml_full)

    # --- Safety gate ---

    print("Planned changes:")
    print(f"  modify: {root_xml_path} (remove ChildObjects/Template '{template_name}')")
    print(f"  delete: {template_meta_path}")
    if os.path.isdir(template_dir):
        print(f"  delete: {template_dir} (recursive)")

    if args.DryRun:
        print("[DRY-RUN] No files changed.")
        sys.exit(0)
    if not args.Force:
        print("Removal requires explicit -Force. Run with -DryRun first to review the plan.",
              file=sys.stderr)
        sys.exit(2)

    # --- Mutation: commit the root registration change before deleting files ---

    # Serialize to a temporary file first. If writing fails, the source tree
    # remains untouched.
    temp_root_xml = root_xml_full + ".remove-template.tmp"
    try:
        with open(temp_root_xml, "wb") as handle:
            handle.write(payload)
        os.replace(temp_root_xml, root_xml_full)
    except BaseException:
        if os.path.exists(temp_root_xml):
            os.remove(temp_root_xml)
        raise

    if os.path.isdir(template_dir):
        shutil.rmtree(template_dir)
        print(f"[OK] Removed directory: {template_dir}")

    os.remove(template_meta_path)
    print(f"[OK] Removed file: {template_meta_path}")
    print(f"[OK] Template {template_name} removed from {root_xml_path}")


if __name__ == "__main__":
    main()
