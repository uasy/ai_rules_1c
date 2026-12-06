#!/usr/bin/env python3
# add-help v1.26 — Add built-in help to 1C object
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Synced with add-help.ps1 v1.26 (upstream 4a8f523): the format version comes from the
#        object's own descriptor first (an external processor/report has no Configuration.xml
#        above it), the language code is validated before any write, Help.xml is written in
#        the dump canon (CRLF, no final newline), the HTML page is kept if it already exists,
#        and the page skeleton carries the platform's paired <meta>/<link> tags.
# Local: keeps the target file's line endings and adds no "&#13;" when it rewrites
#        an existing XML file (tools/_shared/xml_eol.py).

import argparse
import json
import os
import re
import sys

from lxml import etree

NSMAP = {"md": "http://v8.1c.ru/8.3/MDClasses"}


# ============================================================
# Support guard (Ext/ParentConfigurations.bin) — see docs/support-manage.md
# Shared implementation: tools/_shared/support_guard.py (Python counterpart of the
# guard built into the PowerShell scripts — same .dev.env SUPPORT_GUARD key,
# .v8-project.json is documentation-only for this guard, see docs/db-manage.md).
# ============================================================
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "_shared"))
import support_guard  # noqa: E402
import xml_eol  # noqa: E402


def detect_format_version(d):
    while d:
        ext_path = d + ".xml"
        if os.path.isfile(ext_path):
            with open(ext_path, "r", encoding="utf-8-sig", errors="replace") as f:
                ext_head = f.read(2000)
            ext_version = re.search(r'<MetaDataObject[^>]+version="(\d+\.\d+)"', ext_head)
            if re.search(r'<(ExternalDataProcessor|ExternalReport)[ >]', ext_head) and ext_version:
                return ext_version.group(1)
        cfg_path = os.path.join(d, "Configuration.xml")
        if os.path.isfile(cfg_path):
            with open(cfg_path, "r", encoding="utf-8-sig") as f:
                head = f.read(2000)
            m = re.search(r'<MetaDataObject[^>]+version="(\d+\.\d+)"', head)
            if m:
                return m.group(1)
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return "2.17"


def save_xml_with_bom(tree, path):
    """Save XML tree with UTF-8 BOM, the file's EOL style and its final-newline state."""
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
    with open(path, "wb") as f:
        f.write(b"\xef\xbb\xbf")
        f.write(xml_bytes)


def write_text_with_bom(path, text):
    """Write LF text (the HTML page) with UTF-8 BOM, without EOL translation."""
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        f.write(text)


def write_xml_file(path, text):
    """XML in the Configurator dump canon: CRLF separators, no final newline."""
    text = text.replace("\r\n", "\n").replace("\n", "\r\n").rstrip("\r\n")
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        f.write(text)


def assert_confined(path, root, what):
    """Local hardening: the derived path must stay inside *root* after symlink resolution."""
    path_real = os.path.realpath(os.path.abspath(path))
    root_real = os.path.realpath(os.path.abspath(root))
    try:
        inside = os.path.commonpath([path_real, root_real]) == root_real
    except ValueError:
        inside = False
    if not inside:
        print(f"[ERROR] {what} '{path}' resolves outside '{root}' — refusing to write there.",
              file=sys.stderr)
        sys.exit(1)


def parse_generated_xml(text, what):
    """Local hardening: generated XML is parsed before any write."""
    try:
        etree.fromstring(text.encode("utf-8"))
    except etree.XMLSyntaxError as exc:
        print(f"[ERROR] {what} generated invalid XML: {exc}", file=sys.stderr)
        sys.exit(1)


def test_lang_code(code):
    """ru, en, ... — letters, digits, dash, underscore; Windows device names are refused."""
    if not re.fullmatch(r'[A-Za-z0-9_-]+', code or ''):
        return False
    if re.fullmatch(r'(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])', code or ''):
        return False
    return True


def object_format_version(object_dir):
    """The descriptor beside the object dir wins: help is a body of the object and the
    platform loads both in one format version. Falls back to the walk-up lookup."""
    object_full = os.path.abspath(object_dir).rstrip("/\\")
    owner_xml = object_full + ".xml"
    if os.path.isfile(owner_xml):
        with open(owner_xml, "r", encoding="utf-8-sig", errors="replace") as f:
            head = f.read(2000)
        match = re.search(r'<MetaDataObject[^>]+version="(\d+\.\d+)"', head)
        if match:
            return match.group(1)
    return detect_format_version(object_full)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Add built-in help to 1C object", allow_abbrev=False)
    parser.add_argument("-ObjectName", required=True)
    parser.add_argument("-Lang", default="ru")
    parser.add_argument("-SrcDir", default="src")
    args = parser.parse_args()

    object_name = args.ObjectName
    lang = args.Lang
    src_dir = args.SrcDir

    # --- Checks ---

    object_dir = os.path.join(src_dir, object_name)
    ext_dir = os.path.join(object_dir, "Ext")

    if not os.path.isdir(ext_dir):
        print(f"Каталог объекта не найден: {ext_dir}. Проверьте путь ObjectName (например Catalogs/МойСправочник).", file=sys.stderr)
        sys.exit(1)

    # Local hardening: -ObjectName is a path under SrcDir; a traversing value or a symlinked
    # Ext/ must not reach outside it.
    assert_confined(object_dir, src_dir, "Object directory")
    assert_confined(ext_dir, object_dir, "Ext directory")

    format_version = object_format_version(object_dir)

    # The language code goes into the XML text and into the page file name, so it is checked
    # before the write: an empty value would give a '.html' file and an empty <Page>, a path
    # separator would write outside the page directory, and a reserved Windows device name
    # would target the device itself.
    if not test_lang_code(lang):
        print(f"Недопустимый код языка: '{lang}'\nОжидается код вида ru, en (буквы, цифры, "
              f"дефис, подчёркивание; имена устройств Windows недопустимы)", file=sys.stderr)
        sys.exit(1)

    help_xml_path = os.path.join(ext_dir, "Help.xml")
    if os.path.exists(help_xml_path):
        print(f"Справка уже существует: {help_xml_path}", file=sys.stderr)
        sys.exit(1)

    support_guard.assert_edit_allowed(object_dir, "editable")

    # --- 1. Help.xml ---

    help_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Help xmlns="http://v8.1c.ru/8.3/xcf/extrnprops"'
        ' xmlns:xs="http://www.w3.org/2001/XMLSchema"'
        ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
        f' version="{format_version}">\n'
        f'\t<Page>{lang}</Page>\n'
        '</Help>'
    )

    parse_generated_xml(help_xml, "Help.xml")
    write_xml_file(help_xml_path, help_xml)

    # --- 2. Help/<lang>.html ---

    help_dir = os.path.join(ext_dir, "Help")
    os.makedirs(help_dir, exist_ok=True)

    help_html_path = os.path.join(help_dir, f"{lang}.html")

    help_html = (
        '<!DOCTYPE html PUBLIC "-//W3C//DTD HTML 4.0 Transitional//EN">\n'
        '<html>\n'
        '<head>\n'
        '    <meta http-equiv="Content-Type" content="text/html; charset=utf-8"></meta>\n'
        '    <link rel="stylesheet" type="text/css" href="v8help://service_book/service_style"></link>\n'
        '</head>\n'
        '<body>\n'
        f'    <h1>{object_name}</h1>\n'
        '    <p>Описание.</p>\n'
        '</body>\n'
        '</html>'
    )

    # The descriptor refusal above looks at Help.xml only; the page can outlive it (a removed
    # descriptor, a partial dump, a hand-written help). An unconditional write would silently
    # erase the help text with exit 0.
    if os.path.exists(help_html_path):
        print(f"[WARN] Страница {lang}.html уже лежала на диске — содержимое сохранено, "
              f"создан только дескриптор.")
    else:
        write_text_with_bom(help_html_path, help_html)

    # --- 3. Check IncludeHelpInContents in form metadata ---

    forms_dir = os.path.join(object_dir, "Forms")
    if os.path.isdir(forms_dir):
        for entry in os.listdir(forms_dir):
            if not entry.endswith(".xml"):
                continue
            form_meta_full = os.path.join(forms_dir, entry)
            if not os.path.isfile(form_meta_full):
                continue

            parser_xml = etree.XMLParser(remove_blank_text=False)
            form_tree = etree.parse(form_meta_full, parser_xml)
            form_root = form_tree.getroot()

            include_help = form_root.find(".//md:IncludeHelpInContents", NSMAP)
            if include_help is not None:
                continue

            # Add after <FormType>
            form_type = form_root.find(".//md:FormType", NSMAP)
            if form_type is None:
                continue

            parent = form_type.getparent()
            ns = "http://v8.1c.ru/8.3/MDClasses"
            new_elem = etree.SubElement(parent, f"{{{ns}}}IncludeHelpInContents")
            new_elem.text = "false"
            # Remove SubElement's auto-placement (it appends to end) and insert after FormType
            parent.remove(new_elem)

            # Find index of FormType in parent
            form_type_idx = list(parent).index(form_type)

            # Insert after FormType
            parent.insert(form_type_idx + 1, new_elem)

            # Whitespace handling: copy FormType's tail as new_elem's tail,
            # and set FormType's tail to include newline + indent
            new_elem.tail = form_type.tail
            form_type.tail = "\n\t\t\t"

            save_xml_with_bom(form_tree, form_meta_full)

            print(f"     IncludeHelpInContents добавлен: {entry}")

    print(f"[OK] Создана справка: {object_name}")
    print(f"     Метаданные: {help_xml_path}")
    print(f"     Страница:   {help_html_path}")


if __name__ == "__main__":
    main()
