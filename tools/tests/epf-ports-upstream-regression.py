#!/usr/bin/env python3
"""Focused checks for the Python EPF/ERF ports against upstream 4a8f523.

Run: python -B tools/tests/epf-ports-upstream-regression.py

No real 1C platform: every launch goes to a temporary shell stub that records its argv and
simulates /Out, /DumpResult and the generated artifact. Pure-Python modules (scaffold,
validate, stub helpers) are imported directly.
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "content/skills/1c-metadata-manage/tools"
EPF = TOOLS / "1c-epf-build/scripts"
ERF = TOOLS / "1c-erf-scaffold/scripts"
STUB = r"""#!/bin/sh
log="$EPF_STUB_LOG"
for a in "$@"; do printf '%s\n' "$a" >> "$log"; done
printf '\036\n' >> "$log"
prev=
for a in "$@"; do
  if [ "$prev" = "/Out" ]; then printf '%s' "${EPF_STUB_OUT:-}" > "$a"; fi
  if [ "$prev" = "/DumpResult" ]; then printf '%s' "${EPF_STUB_RESULT:-0}" > "$a"; fi


  prev="$a"
done
if [ "${EPF_STUB_WRITE:-0}" = 1 ]; then
  for a in "$@"; do case "$a" in *.epf|*.erf) printf x > "$a";; esac; done
fi
exit "${EPF_STUB_CODE:-0}"
"""


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def posix_only(fn):
    def wrapper(self):
        if os.name == "nt":
            self.skipTest("the platform stub is a POSIX shell script")
        return fn(self)
    return wrapper


class EpfPortsRegression(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="epf ports ")
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name).resolve()
        self.bin = self.work / "bin"
        self.bin.mkdir()
        self.stub = self.bin / "1cv8"
        self.stub.write_text(STUB, encoding="utf-8", newline="\n")
        self.stub.chmod(0o755)
        self.log = self.work / "argv.log"
        self.env = dict(os.environ)
        self.env["EPF_STUB_LOG"] = str(self.log)

    def calls(self):
        if not self.log.exists():
            return []
        calls, current = [], []
        for line in self.log.read_text(encoding="utf-8").split("\n"):
            if line == "\x1e":
                if current:
                    calls.append(current)
                current = []
            elif line:
                current.append(line)
        return calls

    def run_tool(self, script, *args):
        return subprocess.run([sys.executable, "-B", str(script), *args],
                              cwd=str(self.work), env=self.env, capture_output=True,
                              text=True, encoding="utf-8", errors="replace")

    # --- scaffold --------------------------------------------------------
    def test_scaffold_has_one_xmlns_and_canonical_eol(self):
        for script, name in ((TOOLS / "1c-epf-scaffold/scripts/init.py", "Обработка"),
                             (ERF / "init.py", "Отчёт")):
            src = self.work / (script.parent.parent.name + "-src")
            run = self.run_tool(script, "-Name", name, "-SrcDir", str(src),
                           *( ["-BspForms"] if script.parent.parent.name == "1c-erf-scaffold" else []))
            self.assertEqual(0, run.returncode, run.stderr)
            root = src / f"{name}.xml"
            text = root.read_bytes()
            self.assertEqual(1, text.count(b'xmlns="http://v8.1c.ru/8.3/MDClasses"'),
                             f"{script}: duplicate default xmlns")
            ET.parse(root)  # a redefined attribute would abort here
            self.assertNotIn(b"\n", text.replace(b"\r\n", b""), "XML must use CRLF only")
            self.assertFalse(text.endswith(b"\r\n"), "XML must not end with a line break")
            module = src / name / "Ext/ObjectModule.bsl"
            module_bytes = module.read_bytes()
            self.assertNotIn(b"\n", module_bytes.replace(b"\r\n", b""),
                             "the module must use CRLF only")
            self.assertFalse(module_bytes.endswith(b"\r\n"))

    def test_scaffold_format_version_range_and_palette(self):
        script = TOOLS / "1c-epf-scaffold/scripts/init.py"
        src = self.work / "v221"
        run = self.run_tool(script, "-Name", "Обработка", "-SrcDir", str(src), "-FormatVersion", "2.21")
        self.assertEqual(0, run.returncode, run.stderr)
        text = (src / "Обработка.xml").read_text(encoding="utf-8-sig")
        self.assertIn('version="2.21"', text)
        self.assertIn('xmlns:pal="http://v8.1c.ru/8.1/data/ui/colors/palette"', text)
        self.assertLess(text.index("xmlns:pal="), text.index("xmlns:style="))
        old = self.work / "v210"
        run = self.run_tool(script, "-Name", "Обработка", "-SrcDir", str(old), "-FormatVersion", "2.10")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("outside the tested range", run.stderr)
        self.assertNotIn("xmlns:pal=", (old / "Обработка.xml").read_text(encoding="utf-8-sig"))
        bad = self.work / "bad"
        run = self.run_tool(script, "-Name", "Обработка", "-SrcDir", str(bad), "-FormatVersion", "2.x")
        self.assertEqual(1, run.returncode)
        self.assertIn("Malformed -FormatVersion", run.stderr)
        self.assertFalse((bad / "Обработка.xml").exists())

    # --- validate --------------------------------------------------------
    def make_validator_fixture(self, name="Отчёт", version="2.21", body_version="2.21",
                               manager=False, command=False):
        self.fixture_count = getattr(self, "fixture_count", 0) + 1
        src = self.work / f"src{self.fixture_count}"
        (src / name / "Forms/Форма/Ext").mkdir(parents=True, exist_ok=True)
        root = src / f"{name}.xml"
        child = "\n".join(filter(None, [
            "\t\t\t<Form>Форма</Form>",
            "\t\t\t<Command>Команда</Command>" if command else "",
        ]))
        root.write_text(f'''<?xml version="1.0" encoding="UTF-8"?>
<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" xmlns:v8="http://v8.1c.ru/8.1/data/core" xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="{version}">
\t<ExternalReport uuid="e41aff26-25cf-4bb6-b6c1-3f478a75f374">
\t\t<InternalInfo>
\t\t\t<xr:ContainedObject>
\t\t\t\t<xr:ClassId>e41aff26-25cf-4bb6-b6c1-3f478a75f374</xr:ClassId>
\t\t\t\t<xr:ObjectId>00000000-0000-0000-0000-000000000004</xr:ObjectId>
\t\t\t</xr:ContainedObject>
\t\t\t<xr:GeneratedType name="ExternalReportObject.{name}" category="Object">
\t\t\t\t<xr:TypeId>00000000-0000-0000-0000-000000000001</xr:TypeId>
\t\t\t\t<xr:ValueId>00000000-0000-0000-0000-000000000002</xr:ValueId>
\t\t\t</xr:GeneratedType>
\t\t</InternalInfo>
\t\t<Properties>
\t\t\t<Name>{name}</Name>
\t\t\t<Synonym><v8:item><v8:lang>ru</v8:lang><v8:content>{name}</v8:content></v8:item></Synonym>
\t\t\t<DefaultForm>CommonForm.ФормаОтчета</DefaultForm>
\t\t</Properties>
\t\t<ChildObjects>
{child}
\t\t</ChildObjects>
\t</ExternalReport>
</MetaDataObject>
''', encoding="utf-8")
        (src / name / "Forms/Форма.xml").write_text(
            f'<?xml version="1.0" encoding="UTF-8"?>\n<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" version="{version}">\n'
            f'\t<Form uuid="00000000-0000-0000-0000-000000000003"><Properties><Name>Форма</Name><FormType>Managed</FormType></Properties></Form>\n</MetaDataObject>\n',
            encoding="utf-8")
        (src / name / "Forms/Форма/Ext/Form.xml").write_text(
            f'<?xml version="1.0" encoding="UTF-8"?>\n<Form xmlns="http://v8.1c.ru/8.3/xcf/logform" version="{body_version}">\n</Form>\n',
            encoding="utf-8")
        if manager:
            (src / name / "Ext").mkdir(parents=True, exist_ok=True)
            (src / name / "Ext/ManagerModule.bsl").write_text("", encoding="utf-8")
        return root

    def validate(self, path, *args):
        return self.run_tool(TOOLS / "1c-epf-validate/scripts/epf-validate.py", "-Path", str(path), *args)

    def test_validate_version_range_and_part_mismatch(self):
        root = self.make_validator_fixture()
        run = self.validate(root, "-Detailed")
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertIn("11. Format version: 1 stamped part(s)", run.stdout)

        root = self.make_validator_fixture(version="2.21", body_version="2.17")
        run = self.validate(root)
        self.assertEqual(1, run.returncode)
        self.assertIn("11.", run.stdout)
        self.assertIn("refuses to load parts of one object in different formats", run.stdout)

        root = self.make_validator_fixture(version="2.22", body_version="2.22")
        run = self.validate(root, "-Detailed")
        self.assertEqual(0, run.returncode, run.stdout)
        self.assertIn("above the tested range", run.stdout)

        root = self.make_validator_fixture(version="2.x", body_version="2.17")
        run = self.validate(root)
        self.assertEqual(1, run.returncode)
        self.assertIn("Malformed version", run.stdout)

    def test_validate_rejects_command_and_manager_module_but_accepts_common_form(self):
        root = self.make_validator_fixture(command=True)
        run = self.validate(root)
        self.assertEqual(1, run.returncode)
        self.assertIn("no object commands", run.stdout)
        root = self.make_validator_fixture(manager=True)
        run = self.validate(root)
        self.assertEqual(1, run.returncode)
        self.assertIn("no manager module", run.stdout)
        root = self.make_validator_fixture()
        run = self.validate(root, "-Detailed")
        self.assertEqual(0, run.returncode, run.stdout)
        self.assertNotIn("unexpected prefix", run.stdout)

    def test_validate_stopped_message(self):
        root = self.make_validator_fixture(command=True)
        run = self.validate(root, "-MaxErrors", "1")
        self.assertEqual(1, run.returncode)
        self.assertIn("Stopped after 1 errors", run.stdout)

    # --- epf-dump --------------------------------------------------------
    @posix_only
    def test_dump_absolute_paths_batch_guard_and_mask(self):
        (self.work / ".dev.env").write_text("", encoding="utf-8")
        base = self.work / "bases/dev"
        base.mkdir(parents=True)
        dump = self.TOOLS_DUMP = TOOLS / "1c-epf-dump/scripts/epf-dump.py"
        src = self.work / "input.epf"
        src.write_bytes(b"x")
        (self.work / "out").mkdir(exist_ok=True)
        (self.work / "out/keep.xml").write_text("<x/>", encoding="utf-8")
        run = self.run_tool(dump, "-V8Path", str(self.stub), "-InfoBasePath", "bases/dev",
                            "-InputFile", "input.epf", "-OutputDir", "out", "-Password", "Secr3t")
        self.assertEqual(0, run.returncode, run.stderr)
        argv = self.calls()[0]
        self.assertEqual(str(base), argv[argv.index("/F") + 1])
        self.assertIn(str(self.work / "input.epf"), argv)
        self.assertIn(str(self.work / "out"), argv)
        self.assertNotIn("Secr3t", run.stdout + run.stderr)
        self.assertIn("/P***", run.stdout)
        self.log.unlink(missing_ok=True)
        run = self.run_tool(dump, "-V8Path", str(self.stub), "-InfoBasePath", "bases/dev",
                       "-InputFile", "input.epf", "-OutputDir", "out",
                       "-AdditionalV8Arguments", "/CheckConfig")
        self.assertEqual(1, run.returncode)
        self.assertIn("batch command", run.stderr)
        self.assertEqual([], self.calls())

    # --- epf-build -------------------------------------------------------
    @posix_only
    def test_build_skips_check_for_non_object_and_runs_check_for_real_source(self):
        stub = TOOLS / "1c-epf-build/scripts/stub-db-create.py"
        real = self.work / "src/Отчёт.xml"
        real.parent.mkdir(parents=True)
        real.write_text('<?xml version="1.0"?><MetaDataObject version="2.17">'
                        '<ExternalReport uuid="e41aff26-25cf-4bb6-b6c1-3f478a75f374">'
                        '<Properties><Name>Отчёт</Name></Properties></ExternalDataProcessor>'
                        '</MetadataObject>'.replace("ExternalDataProcessor", "ExternalReport")
                        .replace("</MetadataObject>", "</MetaDataObject>"), encoding="utf-8")
        build = TOOLS / "1c-epf-build/scripts/epf-build.py"
        self.env["EPF_STUB_WRITE"] = "1"
        run = self.run_tool(build, "-V8Path", str(self.stub),
                            "-InfoBasePath", str(self.work / "base"),
                            "-SourceFile", str(real), "-OutputFile", str(self.work / "out.epf"),
                            "-Checks", "off")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertNotIn("/CheckConfig", " ".join(" ".join(c) for c in self.calls()))
        self.log.unlink(missing_ok=True)
        self.env["EPF_STUB_WRITE"] = "1"
        run = self.run_tool(build, "-V8Path", str(self.stub),
                            "-InfoBasePath", str(self.work / "base"),
                            "-SourceFile", str(real), "-OutputFile", str(self.work / "out2.epf"),
                            "-Checks", "modules")
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertIn("/CheckConfig", " ".join(" ".join(c) for c in self.calls()))

    def test_build_helper_check_list_flags_config_src(self):
        build = load("epf_build_helpers", TOOLS / "1c-epf-build/scripts/epf-build.py")
        self.assertEqual(["modules", "handlers"], build.get_source_check_list(""))
        self.assertEqual([], build.get_source_check_list("off"))
        self.assertEqual(["config"], build.get_source_check_list("config"))
        self.assertEqual(["-ThinClient", "-Server", "-HandlersExistence"],
                         build.get_check_flags(["modules", "handlers"], ["ThinClient", "Server"]))
        self.assertEqual(["-ConfigLogIntegrity", "-IncorrectReferences"],
                         build.get_check_flags(["config"], []))
        self.assertTrue(build.is_external_source(str(self.make_validator_fixture())))
        plain = self.work / "plain.xml"
        plain.write_text("<x/>", encoding="utf-8")
        self.assertFalse(build.is_external_source(str(plain)))

    @posix_only
    def test_build_refuses_non_epf_source_without_platform_call(self):
        bad = self.work / "bad.xml"
        bad.write_text("<x/>", encoding="utf-8")
        build = TOOLS / "1c-epf-build/scripts/epf-build.py"
        run = self.run_tool(build, "-V8Path", str(self.stub),
                            "-InfoBasePath", str(self.work / "base"),
                            "-SourceFile", str(bad), "-OutputFile", str(self.work / "bad.epf"))
        self.assertEqual(1, run.returncode)
        self.assertIn("not an ExternalDataProcessor/ExternalReport", run.stderr)
        self.assertEqual([], self.calls(), "the platform must not run for an invalid source")

    # --- stub-db-create --------------------------------------------------
    def test_stub_embeds_object_reissues_guids_and_common_modules(self):
        stub = load("stub_db", TOOLS / "1c-epf-build/scripts/stub-db-create.py")
        source = self.work / "src"
        (source / "Отчёт/Forms/Форма/Ext").mkdir(parents=True)
        (source / "Отчёт/Ext").mkdir(parents=True, exist_ok=True)
        (source / "Отчёт.xml").write_text(
            '<?xml version="1.0"?><MetaDataObject version="2.17">'
            '<ExternalReport uuid="11111111-1111-1111-1111-111111111111">'
            '<InternalInfo><xr:GeneratedType name="ExternalReportObject.Отчёт" category="Object">'
            '<xr:TypeId>22222222-2222-2222-2222-222222222222</xr:TypeId>'
            '</xr:GeneratedType></InternalInfo><Properties><Name>Отчёт</Name>'
            '<DefaultForm>ExternalReport.Отчёт.Form.Форма</DefaultForm></Properties>'
            '</ExternalReport></MetaDataObject>', encoding="utf-8")
        (source / "Отчёт/Forms/Форма.xml").write_text(
            '<?xml version="1.0"?><MetaDataObject version="2.17"><Form><Properties>'
            '<Name>Форма</Name></Properties></Form></MetaDataObject>', encoding="utf-8")
        (source / "Отчёт/Forms/Форма/Ext/Form.xml").write_text(
            '<?xml version="1.0"?><Form version="2.17"><Attribute name="Список">'
            '<ManualQuery>true</ManualQuery><QueryText>ВЫБРАТЬ 1</QueryText></Attribute></Form>',
            encoding="utf-8")
        config_src = self.work / "cfg-src/CommonModules"
        config_src.mkdir(parents=True)
        (config_src / "ОбщийМодуль.xml").write_text(
            '<MetaDataObject><CommonModule><Properties><Name>ОбщийМодуль</Name>'
            '<Server>true</Server><ClientManagedApplication>false</ClientManagedApplication>'
            '</Properties></CommonModule></MetaDataObject>', encoding="utf-8")
        (source / "Отчёт/Ext/ObjectModule.bsl").write_text(
            "Процедура А()\n\tОбщийМодуль.Метод();\nКонецПроцедуры", encoding="utf-8")
        cfg_dir = self.work / "cfg"
        embedded = stub.add_source_object_to_config(str(source / "Отчёт.xml"), str(cfg_dir))
        self.assertEqual({"tag": "Report", "name": "Отчёт"}, embedded)
        copied = (cfg_dir / "Reports/Отчёт.xml").read_text(encoding="utf-8-sig")
        self.assertIn("<Report ", copied)
        self.assertNotIn("11111111-1111-1111-1111-111111111111", copied)
        self.assertIn('name="ReportManager.Отчёт"', copied)
        self.assertIn("Report.Отчёт.Form.Форма", copied)
        self.assertTrue((cfg_dir / "Reports/Отчёт/Ext/ObjectModule.bsl").is_file())
        modules = stub.scan_common_modules(str(source), str(self.work / "cfg-src"))
        self.assertIn("общиймодуль", modules)
        self.assertEqual("true", modules["общиймодуль"]["Server"])

    def test_stub_synthesizes_form_datapath_attributes_and_columns(self):
        stub = load("stub_db3", TOOLS / "1c-epf-build/scripts/stub-db-create.py")
        source = self.work / "formsrc"
        (source / "Отчёт/Forms/Форма/Ext").mkdir(parents=True)
        (source / "Отчёт/Ext").mkdir(parents=True, exist_ok=True)
        (source / "Отчёт.xml").write_text(
            '<?xml version="1.0"?><MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" xmlns:v8="http://v8.1c.ru/8.1/data/core" version="2.17">'
            '<ExternalDataProcessor><Properties><Name>Отчёт</Name></Properties>'
            '<ChildObjects><Attribute><Properties><Name>Данные</Name><Type>'
            '<v8:Type>cfg:CatalogRef.Контрагенты</v8:Type></Type></Properties></Attribute>'
            '</ChildObjects></ExternalDataProcessor></MetaDataObject>', encoding="utf-8")
        (source / "Отчёт/Forms/Форма/Ext/Form.xml").write_text(
            '<?xml version="1.0"?><Form xmlns="http://v8.1c.ru/8.3/xcf/logform" xmlns:v8="http://v8.1c.ru/8.1/data/core" version="2.17">'
            '<Attributes><Attribute name="Список"><Type><v8:Type>cfg:CatalogRef.Товары</v8:Type></Type>'
            '<Settings><MainTable>Catalog.Товары</MainTable></Settings></Attribute>'
            '<Attribute name="Объект"><Type><v8:Type>ExternalDataProcessorObject.Отчёт</v8:Type></Type></Attribute>'
            '</Attributes>'
            '<DataPath>Объект.Данные.ИНН</DataPath>'
            '<Table><DataPath>Список.Строки</DataPath></Table>'
            '</Form>', encoding="utf-8")
        type_map, register_columns = {"Catalog": {"Контрагенты": True}}, {}
        paths = stub.scan_form_object_paths(str(source), type_map, register_columns)
        self.assertIn("Catalog.Товары", paths)
        object_children = {}
        for key, tree in paths.items():
            kind, name = key.split(".", 1)
            type_map.setdefault(kind, {})[name] = True
            stub.add_object_children(key, tree, object_children, type_map)
        info = object_children["Catalog.Товары"]
        self.assertIn("Строки", info["tabular"])
        # The processor attribute is a reference attribute with a nested stub tree.
        self.assertIn("ИНН", object_children["Catalog.Контрагенты"]["attrs"])
        attr_xml = stub.build_stub_attribute("Цена", "xs:string", False)
        self.assertIn("<Name>Цена</Name>", attr_xml)
        self.assertIn("<v8:Length>10</v8:Length>", attr_xml)
        ts_xml = stub.build_stub_tabular("Catalog", "Товары", "Строки", {"Цена": "xs:string"})
        self.assertIn("CatalogTabularSection.Товары.Строки", ts_xml)
        self.assertIn("<Name>Цена</Name>", ts_xml)
        coa = stub.PROPS["ChartOfAccounts"]("Счета", "")
        self.assertIn("<CodeSeries>WholeChartOfAccounts</CodeSeries>", coa)
        self.assertNotIn("<Autonumbering>", coa)
        self.assertIn("<ExtDimensionTypes/>", coa)
        calc = stub.PROPS["ChartOfCalculationTypes"]("Виды", "")
        self.assertIn("<DependenceOnCalculationTypes>DontUse</DependenceOnCalculationTypes>", calc)
        self.assertNotIn("<CodeSeries>", calc)

    def test_stub_source_version_and_ref_tags(self):
        stub = load("stub_db2", TOOLS / "1c-epf-build/scripts/stub-db-create.py")
        source = self.work / "src2"
        source.mkdir()
        (source / "Отчёт.xml").write_text(
            '<MetaDataObject version="2.16"><ExternalReport uuid="e41aff26-25cf-4bb6-b6c1-3f478a75f374"/></MetaDataObject>', encoding="utf-8")
        self.assertEqual(("2.16", "2.16"), stub.scan_source_versions(str(source)))
        self.assertEqual("ReportManager.", stub.convert_ref_tags("ReportManager.", "ExternalReport", "Report"))
        self.assertEqual("ПриёмкаExternalReport.",
                         stub.convert_ref_tags("ПриёмкаExternalReport.", "ExternalReport", "Report"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
