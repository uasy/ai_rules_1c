#!/usr/bin/env python3
"""Focused parity checks for the Python 1c-help-manage / 1c-template-manage /
1c-support-manage ports.

Run: python -B tools/tests/help-template-support-upstream-regression.py

The upstream .ps1 contracts of the 4a8f523 delta are exercised through the real CLI of
each .py port: the object-descriptor format version (an external processor/report has no
Configuration.xml above it), language-code validation before any write, the dump canon on
emitted XML (CRLF, no final newline) while the HTML page stays LF, the paired
<meta>/<link> page skeleton, the two-file HTML template layout (descriptor + page per
language), adding a language to an existing HTML template without touching metadata or
ChildObjects, the canonical <Template> position inside the owner's <ChildObjects>, the
compacted <ChildObjects/> after the last entry is removed, and the canonical support-edit
flags for the destructive vendor-support mutations.

Locally hardened behaviour is pinned together with the ported contracts: a removed
template is refused before anything is deleted, `-DryRun`/`-Force` gate the removal, the
page and template text are never overwritten silently, and every refusal leaves the source
tree byte-identical.

Fixtures are synthetic and materialized into a temp directory with exact bytes (BOM, EOL,
final newline); no 1C platform is needed. Nothing here reaches the network or a real
infobase: the support-state file is a synthetic ParentConfigurations.bin text.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from lxml import etree

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "content/skills/1c-metadata-manage/tools"
HELP = TOOLS / "1c-help-manage/scripts"
TEMPLATE = TOOLS / "1c-template-manage/scripts"
SUPPORT = TOOLS / "1c-support-manage/scripts"

MD_NS = "http://v8.1c.ru/8.3/MDClasses"
V8_NS = "http://v8.1c.ru/8.1/data/core"

OBJECT_UUID = "11111111-1111-1111-1111-111111111111"


def run_tool(directory, script, *args, cwd):
    return subprocess.run(
        [sys.executable, "-B", str(directory / script), *[str(arg) for arg in args]],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def write_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def read_bytes(path):
    return Path(path).read_bytes()


def write_text(path, text, bom=True, eol="\n", final_newline=True):
    text = text.replace("\n", eol)
    if final_newline:
        text += eol
    return write_bytes(path, (b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8"))


def snapshot(root):
    result = {}
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            full = os.path.join(dirpath, name)
            result[os.path.relpath(full, root).replace("\\", "/")] = read_bytes(full)
    return result


def object_text(type_tag="Catalog", version="2.17", children=(("Form", "Форма1"),
                                                             ("Command", "Команда1")),
                name="Товары"):
    entries = "".join(f"\t\t\t<{tag}>{child}</{tag}>\n" for tag, child in children)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<MetaDataObject xmlns="{MD_NS}" xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" '
        f'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="{version}">\n'
        f'\t<{type_tag} uuid="{OBJECT_UUID}">\n'
        "\t\t<Properties>\n"
        f"\t\t\t<Name>{name}</Name>\n"
        "\t\t</Properties>\n"
        "\t\t<ChildObjects>\n"
        f"{entries}"
        "\t\t</ChildObjects>\n"
        f"\t</{type_tag}>\n"
        "</MetaDataObject>"
    )


def write_object(root, type_tag="Catalog", folder="Catalogs", name="Товары",
                 version="2.17", children=(("Form", "Форма1"), ("Command", "Команда1")),
                 with_ext=True, **kwargs):
    """A metadata object descriptor plus its on-disk object directory."""
    src = Path(root) / "src"
    descriptor = write_text(src / folder / f"{name}.xml",
                            object_text(type_tag, version, children, name), **kwargs)
    object_dir = src / folder / name
    object_dir.mkdir(parents=True, exist_ok=True)
    if with_ext:
        (object_dir / "Ext").mkdir(exist_ok=True)
    return descriptor, object_dir


def write_form(object_dir, name="Форма1", version="2.17", eol="\n"):
    return write_text(Path(object_dir) / "Forms" / f"{name}.xml", (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<MetaDataObject xmlns="{MD_NS}" xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" '
        f'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="{version}">\n'
        f'\t<Form uuid="22222222-2222-2222-2222-222222222222">\n'
        "\t\t<Properties>\n"
        f"\t\t\t<Name>{name}</Name>\n"
        "\t\t\t<FormType>Managed</FormType>\n"
        "\t\t</Properties>\n"
        "\t</Form>\n"
        "</MetaDataObject>"), eol=eol)


def meta_text(path):
    return read_bytes(path).decode("utf-8-sig")


class HelpTemplateSupportUpstreamRegression(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory(prefix="help tpl support ")
        self.addCleanup(self._temp.cleanup)
        self.project = Path(self._temp.name)

    # --- add-help --------------------------------------------------------
    def test_add_help_writes_canon_and_keeps_an_existing_page(self):
        descriptor, object_dir = write_object(self.project, version="2.20")
        page = write_bytes(object_dir / "Ext" / "Help" / "ru.html", b"<html>MARKER</html>")
        run = run_tool(HELP, "add-help.py", "-ObjectName", "Catalogs/Товары", "-SrcDir",
                       self.project / "src", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        help_xml = read_bytes(object_dir / "Ext" / "Help.xml")
        text = help_xml.decode("utf-8-sig")
        self.assertIn('version="2.20"', text, "the object descriptor version did not win")
        self.assertNotIn(b"\n", help_xml.replace(b"\r\n", b""), "Help.xml is not CRLF-only")
        self.assertFalse(help_xml.endswith(b"\n"), "Help.xml ends with a newline")
        self.assertEqual(b"<html>MARKER</html>", read_bytes(page), "the existing page was overwritten")
        self.assertIn("[WARN]", run.stdout)

    def test_add_help_language_code_is_checked_before_write(self):
        descriptor, object_dir = write_object(self.project)
        before = snapshot(self.project)
        for lang in ("", "a/b", "nul", "CON", "ru\n"):
            run = run_tool(HELP, "add-help.py", "-ObjectName", "Catalogs/Товары",
                           "-SrcDir", self.project / "src", "-Lang", lang, cwd=self.project)
            self.assertEqual(1, run.returncode, f"{lang!r}: {run.stderr}")
            self.assertIn("Недопустимый код языка", run.stderr)
            self.assertFalse((object_dir / "Ext" / "Help.xml").exists())
        self.assertEqual(before, snapshot(self.project), "a refused language code wrote a file")

    def test_add_help_uses_the_external_object_root_version(self):
        epf = self.project / "epf"
        write_text(epf / "Obrabotka.xml", (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            f'<MetaDataObject xmlns="{MD_NS}" version="2.21">\n'
            f'\t<ExternalDataProcessor uuid="{OBJECT_UUID}"><Properties><Name>Obrabotka</Name>'
            "</Properties><ChildObjects/></ExternalDataProcessor>\n"
            "</MetaDataObject>"))
        (epf / "Obrabotka" / "Ext").mkdir(parents=True)
        run = run_tool(HELP, "add-help.py", "-ObjectName", "Obrabotka", "-SrcDir", epf,
                       cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        text = read_bytes(epf / "Obrabotka" / "Ext" / "Help.xml").decode("utf-8-sig")
        self.assertIn('version="2.21"', text)

    def test_add_help_sets_include_help_in_contents_for_forms(self):
        descriptor, object_dir = write_object(self.project)
        form = write_form(object_dir)
        run = run_tool(HELP, "add-help.py", "-ObjectName", "Catalogs/Товары", "-SrcDir",
                       self.project / "src", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        text = meta_text(form)
        self.assertIn("<FormType>Managed</FormType>\n\t\t\t<IncludeHelpInContents>false"
                      "</IncludeHelpInContents>", text)
        data = read_bytes(form)
        self.assertNotIn(b"&#13;", data)

    # --- Local hardening: XML escaping and path confinement --------------
    def test_add_template_escapes_synonym_and_roundtrips(self):
        descriptor, object_dir = write_object(self.project)
        run = run_tool(TEMPLATE, "add-template.py", "-ObjectName", "Catalogs/Товары",
                       "-TemplateName", "Экранирование", "-TemplateType", "Text",
                       "-Synonym", '<&"', "-SrcDir", self.project / "src", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        meta_path = object_dir / "Templates" / "Экранирование.xml"
        tree = etree.parse(str(meta_path))
        content = tree.getroot().find(".//{http://v8.1c.ru/8.1/data/core}content")
        self.assertIsNotNone(content)
        self.assertEqual('<&"', content.text, "the synonym did not round-trip through the XML")
        self.assertIn(b"&lt;&amp;", read_bytes(meta_path))

    def test_add_template_refuses_unsafe_names_and_traversal(self):
        descriptor, object_dir = write_object(self.project)
        outside = self.project / "outside"
        outside.mkdir()
        for name in ("../../escape", "a/b", "..", "C:\\abs", "con"):
            run = run_tool(TEMPLATE, "add-template.py", "-ObjectName", "Catalogs/Товары",
                           "-TemplateName", name, "-TemplateType", "Text",
                           "-SrcDir", self.project / "src", cwd=self.project)
            self.assertEqual(1, run.returncode, f"{name}: {run.stderr}")
            self.assertIn("is not a safe file name", run.stderr)
        # An existing object outside SrcDir must be refused by the confinement check.
        write_text(self.project / "escape-target.xml", object_text(name="escape-target"))
        (self.project / "escape-target" / "Ext").mkdir(parents=True, exist_ok=True)
        before = snapshot(self.project)
        run = run_tool(TEMPLATE, "add-template.py", "-ObjectName", "../escape-target",
                       "-TemplateName", "Макет", "-TemplateType", "Text",
                       "-SrcDir", self.project / "src", cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("resolves outside", run.stderr)
        self.assertEqual(before, snapshot(self.project), "a refused name wrote outside the tree")
        self.assertEqual([], list(outside.iterdir()), "a refused name escaped into outside/")

    def test_add_template_refuses_symlinked_templates_directory(self):
        descriptor, object_dir = write_object(self.project)
        outside = self.project / "outside"
        outside.mkdir()
        templates = object_dir / "Templates"
        try:
            os.symlink(outside, templates)
        except (OSError, NotImplementedError, AttributeError):
            self.skipTest("symlinks unavailable on this host")
        before = snapshot(self.project)
        run = run_tool(TEMPLATE, "add-template.py", "-ObjectName", "Catalogs/Товары",
                       "-TemplateName", "Макет", "-TemplateType", "Text",
                       "-SrcDir", self.project / "src", cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("resolves outside", run.stderr)
        self.assertEqual([], list(outside.iterdir()), "the symlink redirected the write")
        self.assertEqual(before, snapshot(self.project), "a refused symlink wrote a file")

    def test_remove_template_refuses_unsafe_name_and_symlink(self):
        descriptor, object_dir = write_object(
            self.project, children=(("Template", "Макет1"),))
        write_bytes(object_dir / "Templates" / "Макет1.xml", b"<x/>")
        outside = self.project / "outside"
        outside.mkdir()
        before = snapshot(self.project)
        run = run_tool(TEMPLATE, "remove-template.py", "-ObjectName", "Catalogs/Товары",
                       "-TemplateName", "../../outside/Макет1", "-SrcDir", self.project / "src",
                       "-Force", cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("is not a safe file name", run.stderr)
        self.assertEqual(before, snapshot(self.project), "a refused removal changed the tree")

        # A symlinked Templates directory must not let the deletion escape the object.
        shutil.rmtree(object_dir / "Templates")
        try:
            os.symlink(outside, object_dir / "Templates")
        except (OSError, NotImplementedError, AttributeError):
            self.skipTest("symlinks unavailable on this host")
        run = run_tool(TEMPLATE, "remove-template.py", "-ObjectName", "Catalogs/Товары",
                       "-TemplateName", "Макет1", "-SrcDir", self.project / "src",
                       "-Force", cwd=self.project)
        self.assertNotEqual(0, run.returncode)
        self.assertIn("resolves outside", run.stderr)

    def test_add_help_refuses_traversal_and_symlinked_ext(self):
        descriptor, object_dir = write_object(self.project)
        outside = self.project / "outside"
        outside.mkdir()
        write_text(self.project / "escape-target.xml", object_text(name="escape-target"))
        (self.project / "escape-target" / "Ext").mkdir(parents=True, exist_ok=True)
        before = snapshot(self.project)
        run = run_tool(HELP, "add-help.py", "-ObjectName", "../escape-target", "-SrcDir",
                       self.project / "src", cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("resolves outside", run.stderr)

        shutil.rmtree(object_dir / "Ext")
        try:
            os.symlink(outside, object_dir / "Ext")
        except (OSError, NotImplementedError, AttributeError):
            self.skipTest("symlinks unavailable on this host")
        run = run_tool(HELP, "add-help.py", "-ObjectName", "Catalogs/Товары", "-SrcDir",
                       self.project / "src", cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("resolves outside", run.stderr)
        self.assertEqual([], list(outside.iterdir()), "the symlink redirected the write")
        self.assertEqual(before, snapshot(self.project), "a refused run wrote a file")

    # --- add-template ----------------------------------------------------
    def test_add_template_text_lands_before_command_and_keeps_eol(self):
        descriptor, object_dir = write_object(self.project, eol="\r\n")
        run = run_tool(TEMPLATE, "add-template.py", "-ObjectName", "Catalogs/Товары",
                       "-TemplateName", "Макет1", "-TemplateType", "Text",
                       "-SrcDir", self.project / "src", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        root = read_bytes(descriptor)
        self.assertNotIn(b"\n", root.replace(b"\r\n", b""), "the owner lost its CRLF")
        text = root.decode("utf-8-sig").replace("\r\n", "\n")
        self.assertIn("<Form>Форма1</Form>\n\t\t\t<Template>Макет1</Template>\n"
                      "\t\t\t<Command>Команда1</Command>", text,
                      "the template group is not before Command")
        meta = read_bytes(object_dir / "Templates" / "Макет1.xml")
        self.assertTrue(meta.startswith(b"\xef\xbb\xbf"))
        self.assertFalse(meta.endswith(b"\n"), "the template metadata ends with a newline")
        self.assertEqual(b"\xef\xbb\xbf",
                         read_bytes(object_dir / "Templates" / "Макет1" / "Ext" / "Template.txt"),
                         "the empty text body is the BOM only, as WriteAllText writes it")

    def test_add_template_empty_sheet_uses_the_canonical_document_root(self):
        """Upstream b02dde9 (template-add v1.31): an empty spreadsheet template is the
        self-closing <document> in the spreadsheet namespace, not the legacy
        <SpreadsheetDocument> pair the platform no longer writes on export."""
        descriptor, object_dir = write_object(self.project)
        run = run_tool(TEMPLATE, "add-template.py", "-ObjectName", "Catalogs/Товары",
                       "-TemplateName", "Таблица", "-TemplateType", "SpreadsheetDocument",
                       "-SrcDir", self.project / "src", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        body = read_bytes(object_dir / "Templates" / "Таблица" / "Ext" / "Template.xml")
        text = body.decode("utf-8-sig")
        self.assertIn('<document xmlns="http://v8.1c.ru/8.2/data/spreadsheet"/>', text)
        self.assertNotIn("<SpreadsheetDocument", text)
        self.assertTrue(body.startswith(b"\xef\xbb\xbf"), "the body lost its UTF-8 BOM")

    def test_add_template_html_uses_descriptor_plus_page(self):
        descriptor, object_dir = write_object(self.project, version="2.21")
        run = run_tool(TEMPLATE, "add-template.py", "-ObjectName", "Catalogs/Товары",
                       "-TemplateName", "Страница", "-TemplateType", "HTML",
                       "-SrcDir", self.project / "src", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        template_dir = object_dir / "Templates" / "Страница" / "Ext"
        desc = read_bytes(template_dir / "Template.xml").decode("utf-8-sig")
        self.assertIn("<Page>ru</Page>", desc)
        self.assertIn('version="2.21"', desc)
        page = read_bytes(template_dir / "Template" / "ru.html")
        page_text = page.decode("utf-8-sig")
        self.assertIn('charset=utf-8"></meta>', page_text)
        self.assertNotIn(b"\r\n", page, "the HTML page must stay LF")
        self.assertIn('xmlns:pal="http://v8.1c.ru/8.1/data/ui/colors/palette"',
                      read_bytes(object_dir / "Templates" / "Страница.xml").decode("utf-8-sig"))

    def test_add_template_language_to_existing_html_template(self):
        descriptor, object_dir = write_object(self.project)
        first = run_tool(TEMPLATE, "add-template.py", "-ObjectName", "Catalogs/Товары",
                         "-TemplateName", "Страница", "-TemplateType", "HTML",
                         "-SrcDir", self.project / "src", cwd=self.project)
        self.assertEqual(0, first.returncode, first.stderr)
        template_dir = object_dir / "Templates" / "Страница" / "Ext"
        page_ru = template_dir / "Template" / "ru.html"
        write_bytes(page_ru, b"\xef\xbb\xbf<html>RU-TEXT</html>")
        root_before = read_bytes(descriptor)
        meta_before = read_bytes(object_dir / "Templates" / "Страница.xml")

        run = run_tool(TEMPLATE, "add-template.py", "-ObjectName", "Catalogs/Товары",
                       "-TemplateName", "Страница", "-TemplateType", "HTML",
                       "-SrcDir", self.project / "src", "-Lang", "en", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        desc = read_bytes(template_dir / "Template.xml").decode("utf-8-sig")
        self.assertEqual(["en", "ru"], re.findall(r'<Page>([^<]+)</Page>', desc),
                         "the page list is not ordinal-sorted")
        self.assertTrue((template_dir / "Template" / "en.html").is_file())
        self.assertEqual(b"\xef\xbb\xbf<html>RU-TEXT</html>", read_bytes(page_ru),
                         "the existing ru page was overwritten")
        self.assertEqual(root_before, read_bytes(descriptor), "the owner metadata changed")
        self.assertEqual(meta_before, read_bytes(object_dir / "Templates" / "Страница.xml"),
                         "the template metadata changed")

    def test_add_template_migrates_legacy_html_layout(self):
        descriptor, object_dir = write_object(self.project)
        template_dir = object_dir / "Templates" / "Страница"
        write_bytes(object_dir / "Templates" / "Страница.xml", (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            f'<MetaDataObject xmlns="{MD_NS}" version="2.17"><Template>'
            "<Properties><Name>Страница</Name><TemplateType>HTMLDocument</TemplateType>"
            "</Properties></Template></MetaDataObject>").encode("utf-8-sig"))
        write_bytes(template_dir / "Ext" / "Template.html", b"\xef\xbb\xbf<html>LEGACY</html>")
        run = run_tool(TEMPLATE, "add-template.py", "-ObjectName", "Catalogs/Товары",
                       "-TemplateName", "Страница", "-TemplateType", "HTML",
                       "-SrcDir", self.project / "src", "-Lang", "en", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertFalse((template_dir / "Ext" / "Template.html").exists(), "legacy page left behind")
        self.assertEqual(b"\xef\xbb\xbf<html>LEGACY</html>",
                         read_bytes(template_dir / "Ext" / "Template" / "ru.html"))
        desc = read_bytes(template_dir / "Ext" / "Template.xml").decode("utf-8-sig")
        self.assertIn("<Page>en</Page>", desc)
        self.assertIn("<Page>ru</Page>", desc)

    def test_add_template_language_and_existing_type_refusals(self):
        descriptor, object_dir = write_object(self.project)
        before = snapshot(self.project)
        for lang in ("", "a/b", "nul"):
            run = run_tool(TEMPLATE, "add-template.py", "-ObjectName", "Catalogs/Товары",
                           "-TemplateName", "Страница", "-TemplateType", "HTML",
                           "-SrcDir", self.project / "src", "-Lang", lang, cwd=self.project)
            self.assertEqual(1, run.returncode)
            self.assertIn("Недопустимый код языка", run.stderr)
        self.assertEqual(before, snapshot(self.project), "a refused language code wrote a file")

        # A non-HTML template with the same name is a refusal, not an add-language run.
        write_bytes(object_dir / "Templates" / "Текст.xml", (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            f'<MetaDataObject xmlns="{MD_NS}" version="2.17"><Template>'
            "<Properties><Name>Текст</Name><TemplateType>TextDocument</TemplateType>"
            "</Properties></Template></MetaDataObject>").encode("utf-8-sig"))
        run = run_tool(TEMPLATE, "add-template.py", "-ObjectName", "Catalogs/Товары",
                       "-TemplateName", "Текст", "-TemplateType", "HTML",
                       "-SrcDir", self.project / "src", cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("только к HTML-макету", run.stderr)

    # --- remove-template -------------------------------------------------
    def test_remove_template_empty_block_and_eol(self):
        descriptor, object_dir = write_object(
            self.project, children=(("Form", "Форма1"), ("Template", "Макет1")), eol="\r\n")
        write_bytes(object_dir / "Templates" / "Макет1.xml",
                    b'<?xml version="1.0" encoding="utf-8"?>\n<x/>')
        run = run_tool(TEMPLATE, "remove-template.py", "-ObjectName", "Catalogs/Товары",
                       "-TemplateName", "Макет1", "-SrcDir", self.project / "src",
                       "-DryRun", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        before_force = read_bytes(descriptor)
        run = run_tool(TEMPLATE, "remove-template.py", "-ObjectName", "Catalogs/Товары",
                       "-TemplateName", "Макет1", "-SrcDir", self.project / "src",
                       cwd=self.project)
        self.assertEqual(2, run.returncode, "the -Force gate must exit 2")
        self.assertEqual(before_force, read_bytes(descriptor), "the refusal changed the root XML")

        # The last Template is removed: the emptied ChildObjects is the compact platform tag.
        write_text(descriptor, object_text(children=(("Template", "Макет1"),)), eol="\r\n")
        run = run_tool(TEMPLATE, "remove-template.py", "-ObjectName", "Catalogs/Товары",
                       "-TemplateName", "Макет1", "-SrcDir", self.project / "src",
                       "-Force", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        data = read_bytes(descriptor)
        self.assertIn(b"<ChildObjects/>", data)
        self.assertNotIn(b"<ChildObjects>\r\n", data)
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""), "the owner lost its CRLF")
        self.assertFalse((object_dir / "Templates" / "Макет1.xml").exists())

    # --- remove-template: shared vendor-support guard (Local hardening) --
    def _locked_template_fixture(self, bin_body=None, support_guard=None):
        """A Catalog on vendor support with one template and a locked object record."""
        descriptor, object_dir = write_object(
            self.project, children=(("Template", "Макет1"),))
        write_bytes(object_dir / "Templates" / "Макет1.xml",
                    b'<?xml version="1.0" encoding="utf-8"?>\n<x/>')
        (object_dir / "Templates" / "Макет1").mkdir(parents=True, exist_ok=True)
        body = bin_body if bin_body is not None else (
            f'{{6,0,1,"1.0.0","Vendor","Имя",'
            f'0,0,{OBJECT_UUID},')
        write_bytes(self.project / "src" / "Ext" / "ParentConfigurations.bin",
                    b"\xef\xbb\xbf" + body.encode("utf-8"))
        if support_guard is not None:
            write_bytes(self.project / ".dev.env",
                        f"SUPPORT_GUARD={support_guard}\n".encode("utf-8"))
        return descriptor, object_dir

    def _remove(self):
        return run_tool(TEMPLATE, "remove-template.py", "-ObjectName", "Catalogs/Товары",
                        "-TemplateName", "Макет1", "-SrcDir", self.project / "src",
                        "-Force", cwd=self.project)

    def test_remove_template_locked_is_refused_and_writes_nothing(self):
        descriptor, object_dir = self._locked_template_fixture()
        before = snapshot(self.project)
        run = self._remove()
        self.assertEqual(1, run.returncode, run.stdout + run.stderr)
        self.assertIn("[support-guard]", run.stderr)
        self.assertEqual(before, snapshot(self.project), "a refused removal changed the tree")
        self.assertTrue((object_dir / "Templates" / "Макет1.xml").is_file())

    def test_remove_template_warn_policy_allows_with_warning(self):
        descriptor, object_dir = self._locked_template_fixture(support_guard="warn")
        run = self._remove()
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("ПРЕДУПРЕЖДЕНИЕ", run.stderr)
        self.assertFalse((object_dir / "Templates" / "Макет1.xml").exists())
        self.assertNotIn("<Template>Макет1</Template>", read_bytes(descriptor).decode("utf-8-sig"))

    def test_remove_template_off_policy_allows_silently(self):
        descriptor, object_dir = self._locked_template_fixture(support_guard="off")
        run = self._remove()
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertNotIn("[support-guard]", run.stderr)
        self.assertFalse((object_dir / "Templates" / "Макет1.xml").exists())

    def test_remove_template_removed_support_state_allows(self):
        # 32 bytes or less is the empty container left after vendor support was removed.
        descriptor, object_dir = self._locked_template_fixture(bin_body="")
        run = self._remove()
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertFalse((object_dir / "Templates" / "Макет1.xml").exists())

    def test_remove_template_symlinked_owner_is_refused_before_guard_write(self):
        descriptor, object_dir = write_object(self.project, children=(("Template", "Макет1"),))
        write_bytes(object_dir / "Templates" / "Макет1.xml", b"<x/>")
        outside = self.project / "outside.xml"
        write_bytes(outside, object_text(children=(("Template", "Макет1"),)).encode("utf-8"))
        descriptor.unlink()
        try:
            os.symlink(outside, descriptor)
        except (OSError, NotImplementedError, AttributeError):
            self.skipTest("symlinks unavailable on this host")
        before = snapshot(self.project)
        run = self._remove()
        self.assertEqual(1, run.returncode)
        self.assertIn("resolves outside", run.stderr)
        self.assertEqual(before, snapshot(self.project), "a symlinked owner was accepted")

    # --- support-edit ----------------------------------------------------
    def _support_fixture(self):
        """A synthetic support state: two block uuids, two object records."""
        block_a = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        block_b = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
        other = "33333333-3333-3333-3333-333333333333"
        body = (f'{{6,0,1,"1.0.0","Vendor","Имя",{block_a},{block_b},'
                f'0,0,{OBJECT_UUID},0,0,{other},')
        bin_path = write_bytes(self.project / "src" / "Ext" / "ParentConfigurations.bin",
                               b"\xef\xbb\xbf" + body.encode("utf-8"))
        descriptor = write_text(self.project / "src" / "Objects" / "Объект.xml", (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            f'<MetaDataObject xmlns="{MD_NS}" version="2.17">\n'
            f'\t<Catalog uuid="{OBJECT_UUID}"><Properties><Name>Объект</Name></Properties>'
            "</Catalog></MetaDataObject>"))
        return bin_path, descriptor

    def test_support_edit_requires_exactly_one_canonical_flag(self):
        bin_path, descriptor = self._support_fixture()
        before = read_bytes(bin_path)
        for args in ((), ("-Set", "editable", "-Capability", "on"),
                     ("-Set", "bad")):
            run = run_tool(SUPPORT, "support-edit.py", "-TargetPath", descriptor, *args,
                           cwd=self.project)
            self.assertNotEqual(0, run.returncode, f"{args}: {run.stdout}{run.stderr}")
        self.assertEqual(before, read_bytes(bin_path), "a refused flag set changed the bin")

    def test_support_edit_per_object_mutation(self):
        bin_path, descriptor = self._support_fixture()
        run = run_tool(SUPPORT, "support-edit.py", "-TargetPath", descriptor,
                       "-Set", "editable", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        text = meta_text(bin_path)
        self.assertIn(f"1,0,{OBJECT_UUID}", text)
        self.assertNotIn(f"0,0,{OBJECT_UUID}", text)
        self.assertIn("Записей в bin изменено: 1", run.stdout)

    def test_support_edit_capability_off_is_read_only_then_per_object_refused(self):
        bin_path, descriptor = self._support_fixture()
        run = run_tool(SUPPORT, "support-edit.py", "-TargetPath", descriptor,
                       "-Capability", "off", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        text = meta_text(bin_path)
        self.assertTrue(text.startswith("{6,1,1,"), "the global capability flag is not off")
        self.assertIn(f"1,0,{OBJECT_UUID}", text, "the bulk f1 was not set to read-only")

        run = run_tool(SUPPORT, "support-edit.py", "-TargetPath", descriptor,
                       "-Set", "editable", cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("Возможность изменения конфигурации выключена", run.stderr)

        run = run_tool(SUPPORT, "support-edit.py", "-TargetPath", descriptor,
                       "-Capability", "on", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        text = meta_text(bin_path)
        self.assertTrue(text.startswith("{6,0,1,"))
        self.assertIn(f"0,0,{OBJECT_UUID}", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
