#!/usr/bin/env python3
"""Focused parity checks for the Python XDTO ports against upstream 4a8f523.

Run: python -B tools/tests/xdto-upstream-regression.py

Exercised through the real CLI of xdto-compile / xdto-edit / xdto-validate:

* the format-version lookup (nearest Configuration.xml, external object root,
  2.17 by default) and the xmlns:pal header of format 2.21;
* registration in Configuration.xml as a one-line raw-text insertion: canonical
  ChildObjects type order, end / byName from .dev_env NEW_OBJECT_POSITION, the
  document's own EOL, and the rest of the file byte-identical;
* the no-childobj warning and the support guard refusing an unreadable
  ParentConfigurations.bin before any write;
* the validator exit code / missing validator as the xdto-edit run result;
* the "stopped after N errors" line and the fixed="true" diagnosis.

Synthetic sources only; no 1C platform, no PowerShell host, no network.
"""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from lxml import etree

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "content/skills/1c-metadata-manage/tools"
XDOTO = TOOLS / "1c-xdto-manage/scripts"
MD_NS = "http://v8.1c.ru/8.3/MDClasses"
XDTO_NS = "http://v8.1c.ru/8.1/xdto"

XSD = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema" '
    'targetNamespace="urn:test:pack" xmlns:tns="urn:test:pack">\n'
    '  <xs:complexType name="Тип">\n'
    '    <xs:sequence>\n'
    '      <xs:element name="Поле" type="xs:string" minOccurs="0"/>\n'
    '    </xs:sequence>\n'
    '  </xs:complexType>\n'
    "</xs:schema>\n"
)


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


def write_text(path, text, bom=False, eol="\n", final_newline=False):
    text = text.replace("\n", eol)
    if final_newline:
        text += eol
    return write_bytes(path, (b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8"))


def read_text(path):
    data = Path(path).read_bytes()
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    return data.decode("utf-8")


def config_text(version="2.17", children=(), eol="\n"):
    entries = "".join("\t\t\t<%s>%s</%s>%s" % (kind, name, kind, eol)
                      for kind, name in children)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>' + eol
        + '<MetaDataObject xmlns="%s" xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" '
          'version="%s">%s' % (MD_NS, version, eol)
        + '\t<Configuration uuid="11111111-1111-1111-1111-111111111111">' + eol
        + "\t\t<Properties>" + eol
        + "\t\t\t<Name>Тест</Name>" + eol
        + "\t\t</Properties>" + eol
        + "\t\t<ChildObjects>" + eol
        + entries
        + "\t\t</ChildObjects>" + eol
        + "\t</Configuration>" + eol
        + "</MetaDataObject>"
    )


def write_config(root, *, version="2.17", children=(), eol="\n", bom=True):
    return write_text(Path(root) / "Configuration.xml",
                      config_text(version, children, eol), bom=bom, eol=eol)


def write_epf_root(path, version="2.21"):
    return write_text(
        path,
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<MetaDataObject xmlns="%s" xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" '
        'version="%s">\n'
        '\t<ExternalDataProcessor uuid="22222222-2222-2222-2222-222222222222">\n'
        "\t\t<Properties>\n\t\t\t<Name>Обработка</Name>\n\t\t</Properties>\n"
        "\t</ExternalDataProcessor>\n"
        "</MetaDataObject>" % (MD_NS, version),
        bom=True)


def metadata_root(path):
    return etree.parse(str(path)).getroot()


def child_names(config_path):
    result = []
    root = etree.parse(str(config_path)).getroot()
    for node in root.iter():
        if etree.QName(node).localname == "ChildObjects":
            result = [(etree.QName(c).localname, c.text or "") for c in node
                      if isinstance(c.tag, str)]
    return result


class XdtoCompileTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory(prefix="xdto compile ")
        self.addCleanup(self._temp.cleanup)
        self.project = Path(self._temp.name)
        self.src = self.project / "src"
        self.src.mkdir()
        self.xsd = write_text(self.project / "schema.xsd", XSD)

    def compile(self, *args, cwd=None):
        return run_tool(XDOTO, "xdto-compile.py", "-XsdPath", self.xsd,
                        "-OutputDir", self.src, *args, cwd=cwd or self.project)

    def md(self, name):
        return self.src / "XDTOPackages" / (name + ".xml")

    def test_format_version_comes_from_configuration_and_2_21_adds_palette(self):
        write_config(self.src, version="2.21", children=[("Role", "Роль1")])
        run = self.compile("-Name", "Пакет21")
        self.assertEqual(0, run.returncode, run.stderr)
        root = metadata_root(self.md("Пакет21"))
        self.assertEqual("2.21", root.get("version"))
        xml = read_text(self.md("Пакет21"))
        self.assertIn('xmlns:pal="http://v8.1c.ru/8.1/data/ui/colors/palette"', xml)
        self.assertLess(xml.index("xmlns:pal="), xml.index("xmlns:style="))
        self.assertLess(xml.index("xmlns:lf="), xml.index("xmlns:pal="))

        write_config(self.src, version="2.17")
        run = self.compile("-Name", "Пакет17")
        self.assertEqual(0, run.returncode, run.stderr)
        root = metadata_root(self.md("Пакет17"))
        self.assertEqual("2.17", root.get("version"))
        self.assertNotIn("xmlns:pal=", read_text(self.md("Пакет17")))

    def test_default_format_version_is_2_17_without_configuration(self):
        empty = self.project / "solo"
        empty.mkdir()
        run = run_tool(XDOTO, "xdto-compile.py", "-XsdPath", self.xsd,
                       "-OutputDir", empty, "-Name", "Соло", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        root = metadata_root(empty / "XDTOPackages/Соло.xml")
        self.assertEqual("2.17", root.get("version"))

    def test_external_object_root_supplies_the_format_version(self):
        holder = self.project / "epf"
        holder.mkdir()
        write_epf_root(self.project / "epf.xml", version="2.21")
        run = run_tool(XDOTO, "xdto-compile.py", "-XsdPath", self.xsd,
                       "-OutputDir", holder, "-Name", "Внешний", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        root = metadata_root(holder / "XDTOPackages/Внешний.xml")
        self.assertEqual("2.21", root.get("version"))
        self.assertIn("xmlns:pal=", read_text(holder / "XDTOPackages/Внешний.xml"))
        self.assertFalse((holder / "Configuration.xml").exists())

    def test_existing_object_keeps_its_uuid_and_version_on_force(self):
        write_config(self.src, version="2.17")
        self.assertEqual(0, self.compile("-Name", "Стабильный").returncode)
        first = metadata_root(self.md("Стабильный"))
        uuid = next(c.get("uuid") for c in first if isinstance(c.tag, str))
        write_config(self.src, version="2.21")
        run = self.compile("-Name", "Стабильный", "-Force")
        self.assertEqual(0, run.returncode, run.stderr)
        second = metadata_root(self.md("Стабильный"))
        self.assertEqual(uuid, next(c.get("uuid") for c in second if isinstance(c.tag, str)))
        self.assertEqual("2.17", second.get("version"))

    def test_registration_keeps_the_file_bytes_and_uses_canonical_type_order(self):
        eol = "\r\n"
        before = config_text("2.20", [("Role", "Роль1"), ("WebService", "Сервис1")], eol)
        config = write_text(self.src / "Configuration.xml", before, bom=True)
        run = self.compile("-Name", "Пакет")
        self.assertEqual(0, run.returncode, run.stderr)
        entry = "\t\t\t<XDTOPackage>Пакет</XDTOPackage>" + eol
        expected = before.replace(
            "\t\t\t<WebService>Сервис1</WebService>",
            entry + "\t\t\t<WebService>Сервис1</WebService>")
        data = config.read_bytes()
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(expected.encode("utf-8"), data[3:])
        self.assertEqual([("Role", "Роль1"), ("XDTOPackage", "Пакет"),
                          ("WebService", "Сервис1")], child_names(config))
        self.assertNotIn("\n", data[3:].decode("utf-8").replace("\r\n", ""))

    def test_registration_groups_a_new_package_with_its_own_kind(self):
        write_config(self.src, children=[("XDTOPackage", "Альфа"), ("Role", "Роль1")])
        self.assertEqual(0, self.compile("-Name", "Альфа").returncode)
        run = self.compile("-Name", "Бета")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual([("XDTOPackage", "Альфа"), ("XDTOPackage", "Бета"),
                          ("Role", "Роль1")], child_names(self.src / "Configuration.xml"))

    def test_registration_by_name_from_dev_env(self):
        write_text(self.project / ".dev.env", "NEW_OBJECT_POSITION=byName\n")
        write_config(self.src, children=[("XDTOPackage", "АА"), ("XDTOPackage", "ЯЯ")])
        self.assertEqual(0, self.compile("-Name", "АА").returncode)
        self.assertEqual(0, self.compile("-Name", "ЯЯ").returncode)
        run = self.compile("-Name", "ББ")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual([("XDTOPackage", "АА"), ("XDTOPackage", "ББ"),
                          ("XDTOPackage", "ЯЯ")],
                         child_names(self.src / "Configuration.xml"))

    def test_registration_no_childobjects_is_a_warning_and_no_write(self):
        no_children = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<MetaDataObject xmlns="%s" version="2.17">\n'
            '\t<Configuration uuid="11111111-1111-1111-1111-111111111111">\n'
            "\t\t<Properties><Name>Тест</Name></Properties>\n"
            "\t</Configuration>\n"
            "</MetaDataObject>\n" % MD_NS)
        config = write_text(self.src / "Configuration.xml", no_children, bom=True)
        before = config.read_bytes()
        run = self.compile("-Name", "Пакет")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("ПРЕДУПРЕЖДЕНИЕ", run.stderr)
        self.assertIn("ChildObjects", run.stderr)
        self.assertEqual(before, config.read_bytes())

    def test_support_guard_refuses_an_unreadable_bin_before_any_write(self):
        write_config(self.src)
        write_bytes(self.src / "Ext" / "ParentConfigurations.bin", b"garbage" * 10)
        run = self.compile("-Name", "Пакет")
        self.assertEqual(1, run.returncode)
        self.assertIn("fail-closed", run.stderr)
        self.assertFalse((self.src / "XDTOPackages").exists())
        self.assertFalse(self.md("Пакет").exists())

    def test_invalid_input_is_refused_before_a_write(self):
        run = run_tool(XDOTO, "xdto-compile.py", "-XsdPath", self.project / "missing.xsd",
                       "-OutputDir", self.src, "-Name", "Пакет", cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("не найден", run.stderr)
        self.assertFalse((self.src / "XDTOPackages").exists())


class XdtoEditValidateTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory(prefix="xdto edit ")
        self.addCleanup(self._temp.cleanup)
        self.project = Path(self._temp.name)
        self.src = self.project / "src"
        self.src.mkdir()
        self.xsd = write_text(self.project / "schema.xsd", XSD)
        write_config(self.src)
        run = run_tool(XDOTO, "xdto-compile.py", "-XsdPath", self.xsd,
                       "-OutputDir", self.src, "-Name", "Пакет", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        self.pkg = self.src / "XDTOPackages" / "Пакет"
        self.md = self.src / "XDTOPackages" / "Пакет.xml"

    def test_edit_exits_with_the_validator_exit_code(self):
        # A Package.bin the validator rejects (no targetNamespace) while the edit itself succeeds.
        write_text(self.pkg / "Ext" / "Package.bin",
                   '<package xmlns="%s"/>' % XDTO_NS)
        run = run_tool(XDOTO, "xdto-edit.py", "-PackagePath", self.pkg,
                       "-Operation", "set-comment", "-Value", "Новый комментарий",
                       cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("xdto-validate завершился с кодом 1", run.stderr)
        self.assertIn("изменение записано, но проверка не пройдена", run.stderr)
        self.assertIn("Новый комментарий", read_text(self.md))

    def test_edit_no_validate_returns_success(self):
        write_text(self.pkg / "Ext" / "Package.bin",
                   '<package xmlns="%s"/>' % XDTO_NS)
        run = run_tool(XDOTO, "xdto-edit.py", "-PackagePath", self.pkg,
                       "-Operation", "set-comment", "-Value", "Без проверки",
                       "-NoValidate", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("Без проверки", read_text(self.md))

    def test_edit_refuses_a_missing_validator_before_the_write(self):
        tools = self.project / "bundle" / "tools"
        shutil.copytree(XDOTO, tools / "1c-xdto-manage" / "scripts")
        for shared in ("_shared", "_common"):
            shutil.copytree(TOOLS / shared, tools / shared)
        (tools / "1c-xdto-manage" / "scripts" / "xdto-validate.py").unlink()
        before = {path.relative_to(self.pkg).as_posix(): path.read_bytes()
                  for path in self.pkg.rglob("*") if path.is_file()}
        before_md = self.md.read_bytes()
        run = run_tool(tools / "1c-xdto-manage" / "scripts", "xdto-edit.py",
                       "-PackagePath", self.pkg, "-Operation", "set-comment",
                       "-Value", "Без валидатора", cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("xdto-validate не найден по пути", run.stderr)
        self.assertIn("Запуск остановлен до записи", run.stderr)
        self.assertEqual(before_md, self.md.read_bytes())
        self.assertEqual(before, {path.relative_to(self.pkg).as_posix(): path.read_bytes()
                                  for path in self.pkg.rglob("*") if path.is_file()})

        run = run_tool(tools / "1c-xdto-manage" / "scripts", "xdto-edit.py",
                       "-PackagePath", self.pkg, "-Operation", "set-comment",
                       "-Value", "Без валидатора", "-NoValidate", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("Без валидатора", read_text(self.md))

    def test_validate_reports_the_stopped_line(self):
        write_text(self.pkg / "Ext" / "Package.bin",
                   '<package xmlns="%s"/>' % XDTO_NS)
        run = run_tool(XDOTO, "xdto-validate.py", "-PackagePath", self.pkg,
                       "-MaxErrors", "1", cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("Остановлено после 1 ошибок", run.stdout)
        self.assertIn("=== Result: 1 errors", run.stdout)

    def test_validate_fixed_true_without_default_names_the_platform_message(self):
        write_text(
            self.pkg / "Ext" / "Package.bin",
            '<package xmlns="%s" xmlns:xs="http://www.w3.org/2001/XMLSchema" '
            'targetNamespace="urn:t">'
            '<objectType name="Т"><property name="П" type="xs:string" fixed="true"/>'
            "</objectType></package>" % XDTO_NS)
        run = run_tool(XDOTO, "xdto-validate.py", "-PackagePath", self.pkg,
                       cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("fixed=\"true\" без default", run.stdout)
        self.assertIn("Отсутствует фиксированное значение свойства 'П'", run.stdout)


if __name__ == "__main__":
    unittest.main()
