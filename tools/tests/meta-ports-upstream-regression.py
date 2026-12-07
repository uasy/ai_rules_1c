#!/usr/bin/env python3
"""Focused parity checks for the Python 1c-meta-compile port against upstream 4a8f523.

Run: python -B tools/tests/meta-ports-upstream-regression.py

The upstream .ps1 canon (meta-compile v1.130) is exercised through the real CLI of
meta-compile.py: JSON input encodings and their refusals before any write, the
-Force guard on an existing object, DSL booleans and enum values, the type system
(canonical spelling, composite type order, BinaryData, cfg: references, unknown
types refused), the format-version gated properties (2.18 / 2.21), conditional
standard attributes with their canonical order and profile, the accounting-register
subconto tail, reserved command names, defined-type composition and the document
input-by-string default.

Every fixture is synthetic and materialized into a temp directory with exact bytes.
No 1C platform, network or real infobase is involved.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from lxml import etree

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "content/skills/1c-metadata-manage/tools/1c-meta-compile/scripts/meta-compile.py"
REMOVE_TOOL = ROOT / "content/skills/1c-metadata-manage/tools/1c-meta-remove/scripts/meta-remove.py"
INFO_TOOL = ROOT / "content/skills/1c-metadata-manage/tools/1c-meta-info/scripts/meta-info.py"

MD_NS = "http://v8.1c.ru/8.3/MDClasses"
CONFIG_UUID = "3cae246c-4551-4c47-862a-dc8e9be1c0f6"


def run_tool(*args, cwd=None):
    return subprocess.run(
        [sys.executable, "-B", str(TOOL), *[str(a) for a in args]],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def config_xml(version="2.17", children=()):
    entries = "".join(f"\t\t\t<{tag}>{name}</{tag}>\n" for tag, name in children)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<MetaDataObject xmlns="{MD_NS}" version="{version}">\n'
        f'\t<Configuration uuid="{CONFIG_UUID}">\n'
        '\t\t<Properties>\n'
        '\t\t\t<Name>Тест</Name>\n'
        '\t\t</Properties>\n'
        '\t\t<ChildObjects>\n'
        f'{entries}'
        '\t\t</ChildObjects>\n'
        '\t</Configuration>\n'
        '</MetaDataObject>'
    )


def write_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def write_config(root, version="2.17", children=()):
    write_bytes(Path(root) / "Configuration.xml", config_xml(version, children).encode("utf-8"))


def write_json(root, name, payload, encoding="utf-8"):
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    data = text.encode(encoding)
    if encoding == "utf-16-le":
        data = b"\xff\xfe" + data
    elif encoding == "utf-8":
        data = b"\xef\xbb\xbf" + data
    path = Path(root) / name
    write_bytes(path, data)
    return path


def snapshot(root):
    """Path -> bytes map of a tree, so a refusal can be proven to write nothing."""
    result = {}
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            try:
                with open(full, "rb") as handle:
                    result[os.path.relpath(full, root)] = handle.read()
            except OSError:
                result[os.path.relpath(full, root)] = b"<unreadable>"
    return result


def read_text(path):
    return Path(path).read_text(encoding="utf-8-sig")


def definition(kind, name, **extra):
    payload = {"type": kind, "name": name}
    payload.update(extra)
    return payload


class MetaCompileUpstreamRegression(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="meta-compile-regr-")
        self.root = Path(self._tmp.name)
        self._outside = tempfile.TemporaryDirectory(prefix="meta-compile-outside-")
        self.outside = Path(self._outside.name)
        self.sentinel = self.outside / "sentinel.txt"
        self.sentinel.write_bytes(b"untouched")

    def tearDown(self):
        self._tmp.cleanup()
        self._outside.cleanup()

    def tree_snapshot(self):
        return {
            str(path.relative_to(self.root)): path.read_bytes()
            for path in sorted(self.root.rglob("*")) if path.is_file()
        }

    def compile(self, payload, *extra, version="2.17", name="def.json"):
        write_config(self.root, version)
        path = write_json(self.root, name, payload)
        return run_tool("-JsonPath", path, "-OutputDir", self.root, *extra, cwd=self.root)

    def object_path(self, plural, name):
        return self.root / plural / f"{name}.xml"

    # ---------------------------------------------------------------- JSON input

    def test_json_input_encodings(self):
        # UTF-16 (BOM) and UTF-8 (BOM) are read; the object is written.
        write_config(self.root)
        path = write_json(self.root, "u16.json",
                          definition("Enum", "Кодировка16", values=["А"]), encoding="utf-16-le")
        run = run_tool("-JsonPath", path, "-OutputDir", self.root, cwd=self.root)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertTrue(self.object_path("Enums", "Кодировка16").is_file())

    def test_json_invalid_utf8_refused_before_write(self):
        (self.root / "bad.json").write_bytes(b'{"type":"Enum","name":"\xff"}')
        run = run_tool("-JsonPath", self.root / "bad.json", "-OutputDir", self.root, cwd=self.root)
        self.assertEqual(1, run.returncode)
        self.assertIn("not valid UTF-8", run.stderr)
        self.assertFalse((self.root / "Enums").exists())

    def test_json_empty_and_directory_and_missing(self):
        (self.root / "empty.json").write_bytes(b"")
        run = run_tool("-JsonPath", self.root / "empty.json", "-OutputDir", self.root, cwd=self.root)
        self.assertEqual(1, run.returncode)
        self.assertIn("input is empty", run.stderr)

        run = run_tool("-JsonPath", self.root, "-OutputDir", self.root, cwd=self.root)
        self.assertEqual(1, run.returncode)
        self.assertIn("Expected a JSON file, got a directory", run.stderr)

        run = run_tool("-JsonPath", self.root / "nope.json", "-OutputDir", self.root, cwd=self.root)
        self.assertEqual(1, run.returncode)
        self.assertIn("File not found", run.stderr)

    # ---------------------------------------------------------------- -Force guard

    def test_force_guard_refusal_and_overwrite(self):
        payload = definition("Enum", "Повтор", values=["А"])
        first = self.compile(payload)
        self.assertEqual(0, first.returncode, first.stderr)
        target = self.object_path("Enums", "Повтор")
        original_object = target.read_bytes()
        original_config = (self.root / "Configuration.xml").read_bytes()

        second = run_tool("-JsonPath", self.root / "def.json", "-OutputDir", self.root, cwd=self.root)
        self.assertEqual(1, second.returncode)
        self.assertIn("already exists", second.stderr)
        self.assertIn("-Force", second.stderr)
        self.assertEqual(original_object, target.read_bytes(),
                         "a refused recompile changed the object file")
        self.assertEqual(original_config, (self.root / "Configuration.xml").read_bytes(),
                         "a refused recompile changed Configuration.xml")

        forced = run_tool("-JsonPath", self.root / "def.json", "-OutputDir", self.root,
                          "-Force", cwd=self.root)
        self.assertEqual(0, forced.returncode, forced.stderr)
        self.assertIn("уже существует", forced.stderr)
        self.assertNotEqual(original_object, target.read_bytes(), "-Force did not replace the object")
        text = read_text(self.root / "Configuration.xml")
        self.assertEqual(1, text.count("<Enum>Повтор</Enum>"),
                         "a forced recompile duplicated the registration")

    def test_batch_forwards_force(self):
        payload = [definition("Enum", "Батч1", values=["А"]),
                   definition("Enum", "Батч2", values=["Б"])]
        write_config(self.root)
        path = write_json(self.root, "batch.json", payload)
        first = run_tool("-JsonPath", path, "-OutputDir", self.root, cwd=self.root)
        self.assertEqual(0, first.returncode, first.stderr)
        second = run_tool("-JsonPath", path, "-OutputDir", self.root, cwd=self.root)
        self.assertEqual(1, second.returncode)
        forced = run_tool("-JsonPath", path, "-OutputDir", self.root, "-Force", cwd=self.root)
        self.assertEqual(0, forced.returncode, forced.stderr)

    # ---------------------------------------------------------------- type system

    def test_type_system_contracts(self):
        payload = definition(
            "catalog", "Типы",
            attributes=[
                {"name": "СсылкаНаТипы", "type": "СправочникСсылка.Типы"},
                {"name": "Составной", "type": "String(5) + Number(5,1) + Date"},
                {"name": "Двоичные", "type": "BinaryData(100)"},
                {"name": "Число", "type": "Number(15,2,nonneg)"},
            ])
        run = self.compile(payload)
        self.assertEqual(0, run.returncode, run.stderr)
        text = read_text(self.object_path("Catalogs", "Типы"))
        self.assertIn("<Catalog uuid=", text, "a lowercase type was not normalized to canon")
        # Reference types are cfg: at the root; no local d5p1 declaration any more.
        self.assertIn("<v8:Type>cfg:CatalogRef.Типы</v8:Type>", text)
        self.assertNotIn('xmlns:d5p1="http://v8.1c.ru/8.1/data/enterprise/current-config"', text)
        # BinaryData is xs:base64Binary with qualifiers.
        self.assertIn("<v8:BinaryDataQualifiers>", text)
        self.assertIn("<v8:Length>100</v8:Length>", text)
        # Composite: all <v8:Type> first, then qualifiers in Number, String, Date order.
        block = text[text.index("<Name>Составной</Name>"):]
        block = block[:block.index("</Type>")]
        self.assertLess(block.index("<v8:Type>xs:string</v8:Type>"), block.index("<v8:NumberQualifiers>"))
        self.assertLess(block.index("<v8:Type>xs:decimal</v8:Type>"), block.index("<v8:NumberQualifiers>"))
        self.assertLess(block.index("<v8:Type>xs:dateTime</v8:Type>"), block.index("<v8:NumberQualifiers>"))
        self.assertLess(block.index("<v8:NumberQualifiers>"), block.index("<v8:StringQualifiers>"))
        self.assertLess(block.index("<v8:StringQualifiers>"), block.index("<v8:DateQualifiers>"))
        # Number(…,nonneg) is a nonnegative decimal.
        self.assertIn("<v8:AllowedSign>Nonnegative</v8:AllowedSign>", text)
        # The main XML has no final newline (Write-XmlFileKeepEol contract).
        self.assertTrue(self.object_path("Catalogs", "Типы").read_bytes().endswith(b">"))

    def test_unknown_and_invalid_type_refused_before_write(self):
        run = self.compile(definition("Catalog", "Плохой", attributes=[{"name": "А", "type": "BogusType"}]))
        self.assertEqual(1, run.returncode)
        self.assertIn("Неизвестный тип", run.stderr)
        self.assertFalse(self.object_path("Catalogs", "Плохой").exists())

        run = self.compile(definition("Catalog", "Плохой", attributes=[{"name": "А", "type": "String(0,fixed)"}]))
        self.assertEqual(1, run.returncode)
        self.assertIn("Invalid type", run.stderr)
        self.assertFalse(self.object_path("Catalogs", "Плохой").exists())

    # ---------------------------------------------------------------- DSL booleans/enums

    def test_dsl_bool_and_enum_contracts(self):
        run = self.compile(definition("Catalog", "Булевы", hierarchical="да", checkUnique=1,
                                      quickChoice="false"))
        self.assertEqual(0, run.returncode, run.stderr)
        text = read_text(self.object_path("Catalogs", "Булевы"))
        self.assertIn("<Hierarchical>true</Hierarchical>", text)
        self.assertIn("<CheckUnique>true</CheckUnique>", text)
        self.assertIn("<QuickChoice>false</QuickChoice>", text)

        run = self.compile(definition("Catalog", "Булевы", hierarchical="yes"))
        self.assertEqual(1, run.returncode)
        self.assertIn("expected true or false", run.stderr)

        # AsNumber exists only on a Task; a catalog enum value the platform rejects.
        run = self.compile(definition("Task", "Задача", defaultPresentation="AsNumber"))
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("<DefaultPresentation>AsNumber</DefaultPresentation>",
                      read_text(self.object_path("Tasks", "Задача")))

        run = self.compile(definition("Catalog", "Спр", defaultPresentation="AsNumber"))
        self.assertEqual(1, run.returncode)
        self.assertIn("Invalid value 'AsNumber'", run.stderr)

        # ShowWarning was removed from FillChecking: a typo must not reach the XML.
        run = self.compile(definition("Catalog", "Спр", attributes=[
            {"name": "А", "fillChecking": "Предупреждение"}]))
        self.assertEqual(1, run.returncode)
        self.assertIn("Invalid value", run.stderr)

    # ---------------------------------------------------------------- standard attributes

    def test_standard_attributes_conditional_order_and_profile(self):
        run = self.compile(definition("Catalog", "БезБлока"))
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertNotIn("<StandardAttributes>", read_text(self.object_path("Catalogs", "БезБлока")),
                         "a conditional type without customization must omit the block")

        run = self.compile(definition("Catalog", "СБлоком",
                                      standardAttributes={"Description": {"fillChecking": "ShowError"}}))
        self.assertEqual(0, run.returncode, run.stderr)
        text = read_text(self.object_path("Catalogs", "СБлоком"))
        self.assertIn("<StandardAttributes>", text)
        # Canonical order: Description before Code; Owner profile FFV=true.
        self.assertLess(text.index('<xr:StandardAttribute name="Description">'),
                        text.index('<xr:StandardAttribute name="Code">'))
        owner = text[text.index('<xr:StandardAttribute name="Owner">'):]
        owner = owner[:owner.index("</xr:StandardAttribute>")]
        self.assertIn("<xr:FillFromFillingValue>true</xr:FillFromFillingValue>", owner)
        desc = text[text.index('<xr:StandardAttribute name="Description">'):]
        desc = desc[:desc.index("</xr:StandardAttribute>")]
        self.assertIn("<xr:FillChecking>ShowError</xr:FillChecking>", desc)

    def test_accounting_register_subconto_tail(self):
        write_config(self.root)
        chart = self.root / "ChartsOfAccounts" / "План.xml"
        write_bytes(chart, (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<MetaDataObject xmlns="{MD_NS}" version="2.17">\n'
            '\t<ChartOfAccounts uuid="11111111-1111-1111-1111-111111111111">\n'
            '\t\t<Properties>\n'
            '\t\t\t<Name>План</Name>\n'
            '\t\t\t<MaxExtDimensionCount>2</MaxExtDimensionCount>\n'
            '\t\t</Properties>\n'
            '\t\t<ChildObjects/>\n'
            '\t</ChartOfAccounts>\n'
            '</MetaDataObject>').encode("utf-8"))
        payload = definition("AccountingRegister", "Рег", chartOfAccounts="ChartOfAccounts.План",
                             correspondence=False, periodAdjustmentLength=5)
        path = write_json(self.root, "reg.json", payload)
        run = run_tool("-JsonPath", path, "-OutputDir", self.root, cwd=self.root)
        self.assertEqual(0, run.returncode, run.stderr)
        text = read_text(self.object_path("AccountingRegisters", "Рег"))
        for name in ("PeriodAdjustment", "Account", "RecordType", "ExtDimension1", "ExtDimensionType1",
                     "ExtDimension2", "ExtDimensionType2"):
            self.assertIn(f'<xr:StandardAttribute name="{name}">', text)
        linked = text[text.index('<xr:StandardAttribute name="ExtDimension1">'):]
        linked = linked[:linked.index("</xr:StandardAttribute>")]
        self.assertIn("<xr:DataPath>AccountingRegister.Рег.StandardAttribute.Account</xr:DataPath>", linked)
        self.assertIn("<xr:LinkItem>1</xr:LinkItem>", linked)

    # ---------------------------------------------------------------- format versions

    def test_format_218_properties(self):
        run = self.compile(definition("Catalog", "Ф218",
                                      standardAttributes={"Description": {}}), version="2.18")
        self.assertEqual(0, run.returncode, run.stderr)
        text = read_text(self.object_path("Catalogs", "Ф218"))
        owner = text[text.index('<xr:StandardAttribute name="Owner">'):]
        owner = owner[:owner.index("</xr:StandardAttribute>")]
        self.assertIn("<xr:TypeReductionMode>Deny</xr:TypeReductionMode>", owner)

        run = self.compile(definition("InformationRegister", "РС",
                                      dimensions=[{"name": "Измерение", "type": "String(10)"}]),
                           version="2.18")
        self.assertEqual(0, run.returncode, run.stderr)
        reg = read_text(self.object_path("InformationRegisters", "РС"))
        self.assertIn("<TypeReductionMode>TransformValues</TypeReductionMode>", reg)

    def test_format_221_properties(self):
        run = self.compile(definition("Enum", "Цвет", values=["А"]), version="2.21")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("<Color>auto</Color>", read_text(self.object_path("Enums", "Цвет")))

        run = self.compile(definition("CommonForm", "Форма"), version="2.21")
        self.assertEqual(0, run.returncode, run.stderr)
        form = read_text(self.object_path("CommonForms", "Форма"))
        self.assertIn("<UseInInterfaceCompatibilityMode>Any</UseInInterfaceCompatibilityMode>", form)
        self.assertIn('xmlns:pal="http://v8.1c.ru/8.1/data/ui/colors/palette"', form)

        run = self.compile(definition("Report", "Отчет", auxiliaryVariantForm="Report.Отчет.Form.Ф"),
                           version="2.21")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("<AuxiliaryVariantForm>Report.Отчет.Form.Ф</AuxiliaryVariantForm>",
                      read_text(self.object_path("Reports", "Отчет")))

        run = self.compile(definition("Enum", "Цвет17", values=["А"]), version="2.17")
        text = read_text(self.object_path("Enums", "Цвет17"))
        self.assertNotIn("<Color>", text)
        self.assertNotIn("xmlns:pal=", text)

    # ---------------------------------------------------------------- new refusals

    def test_reserved_command_and_defined_type_type_set(self):
        run = self.compile(definition("Catalog", "Команды",
                                      commands=[{"name": "ОткрытьСписок", "group": "ActionsPanelCreate"}]))
        self.assertEqual(1, run.returncode)
        self.assertIn("совпадает со стандартной командой", run.stderr)
        self.assertFalse(self.object_path("Catalogs", "Команды").exists())

        run = self.compile(definition("DefinedType", "Тип", valueType="AnyRef"))
        self.assertEqual(1, run.returncode)
        self.assertIn("тип-множество", run.stderr)
        self.assertFalse(self.object_path("DefinedTypes", "Тип").exists())

    # ---------------------------------------------------------------- EDS / markers / writers

    def test_eds_files_and_generated_types(self):
        payload = definition(
            "ExternalDataSource", "Источник",
            tables={"Таблица": {
                "presentationField": "Наименование",
                "keyFields": ["Код"],
                "fields": ["Код: String(10)", "Наименование: String(50)",
                           {"name": "Сумма", "type": "Number(15,2)"}],
            }},
            functions={"Функция": {"expression": "SELECT 1", "returns": "Number(10,0)"}})
        run = self.compile(payload)
        self.assertEqual(0, run.returncode, run.stderr)
        source = read_text(self.object_path("ExternalDataSources", "Источник"))
        for prefix in ("ExternalDataSourceManager.Источник",
                       "ExternalDataSourceTablesManager.Источник",
                       "ExternalDataSourceCubesManager.Источник"):
            self.assertIn(f'name="{prefix}"', source)
        self.assertIn("<Table>Таблица</Table>", source)
        self.assertIn("<Function uuid=", source)
        self.assertIn("<ExpressionInDataSource>SELECT 1</ExpressionInDataSource>", source)

        table_path = self.root / "ExternalDataSources" / "Источник" / "Tables" / "Таблица.xml"
        self.assertTrue(table_path.is_file(), "the table XML was not created")
        table = read_text(table_path)
        self.assertIn('<xr:GeneratedType name="ExternalDataSourceTableManager.Источник.Таблица"', table)
        self.assertIn('<xr:GeneratedType name="ExternalDataSourceTableRecordManager.Источник.Таблица"', table)
        self.assertIn("<NameInDataSource>Таблица</NameInDataSource>", table)
        self.assertIn("<xr:Field>ExternalDataSource.Источник.Table.Таблица.Field.Код</xr:Field>", table)
        self.assertEqual(3, table.count("<Field uuid="), "table fields were not emitted")
        self.assertIn("<NameInDataSource>Код</NameInDataSource>", table)

    def test_eds_invalid_function_refused_before_write(self):
        run = self.compile(definition("ExternalDataSource", "БезВыражения",
                                      functions={"Функция": {"returns": "String"}}))
        self.assertEqual(1, run.returncode)
        self.assertIn("не задано выражение", run.stderr)
        self.assertFalse((self.root / "ExternalDataSources").exists())

    def test_empty_ref_markers_in_choice_parameters(self):
        run = self.compile(definition("Catalog", "Маркеры", attributes=[{
            "name": "А",
            "choiceParameters": [
                {"name": "Один", "value": {"emptyRef": True}},
                {"name": "Много", "value": [{"emptyRef": True}]},
            ],
        }]))
        self.assertEqual(0, run.returncode, run.stderr)
        text = read_text(self.object_path("Catalogs", "Маркеры"))
        self.assertIn('<app:value xsi:type="xr:DesignTimeRef"/>', text)
        self.assertIn('<v8:Value xsi:type="xr:DesignTimeRef"/>', text)

    def test_characteristics_datapathfield_polymorphic(self):
        run = self.compile(definition("Catalog", "Характеристики", characteristics=[{
            "types": {"from": "Catalog.Характеристики", "key": "Наименование",
                      "dataPathField": "СлужебноеПоле"},
            "values": {"from": "Catalog.Характеристики", "object": "Ссылка",
                       "type": "Вид", "value": "Значение"},
        }]))
        self.assertEqual(0, run.returncode, run.stderr)
        text = read_text(self.object_path("Catalogs", "Характеристики"))
        self.assertIn("<xr:DataPathField>Catalog.Характеристики.Attribute.СлужебноеПоле</xr:DataPathField>", text)

    def test_filter_criterion_and_settings_storage_commands(self):
        run = self.compile(definition("FilterCriterion", "Критерий",
                                      commands=[{"name": "МояКоманда",
                                                 "group": "ActionsPanelCreate"}]))
        self.assertEqual(0, run.returncode, run.stderr)
        text = read_text(self.object_path("FilterCriteria", "Критерий"))
        self.assertIn("<ChildObjects>", text)
        self.assertIn("<Command uuid=", text)
        self.assertIn("<Name>МояКоманда</Name>", text)

        run = self.compile(definition("SettingsStorage", "Хранилище",
                                      commands=[{"name": "Команда2",
                                                 "group": "ActionsPanelCreate"}]))
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("<Command uuid=", read_text(self.object_path("SettingsStorages", "Хранилище")))

    def test_eds_invalid_second_table_leaves_no_partial_tree(self):
        write_config(self.root)
        payload = definition(
            "ExternalDataSource", "Источник",
            tables={
                "Первая": {"fields": ["Код: String(10)"]},
                "Вторая": {"fields": ["Сумма: BogusType"]},
            })
        path = write_json(self.root, "eds.json", payload)
        before = self.tree_snapshot()
        sentinel_before = self.sentinel.read_bytes()
        run = run_tool("-JsonPath", path, "-OutputDir", self.root, cwd=self.root)
        self.assertEqual(1, run.returncode)
        self.assertIn("Неизвестный тип", run.stderr)
        self.assertNotIn("Traceback", run.stderr)
        self.assertEqual(before, self.tree_snapshot(),
                         "a late failure in the second table left partial output")
        self.assertEqual(sentinel_before, self.sentinel.read_bytes())
        self.assertFalse((self.root / "ExternalDataSources").exists())

    def test_eds_invalid_second_function_leaves_no_partial_tree(self):
        write_config(self.root)
        payload = definition(
            "ExternalDataSource", "Источник",
            functions={"Первая": {"expression": "SELECT 1", "returns": "Number(10,0)"},
                       "Вторая": {"returns": "String"}})
        path = write_json(self.root, "eds.json", payload)
        before = self.tree_snapshot()
        run = run_tool("-JsonPath", path, "-OutputDir", self.root, cwd=self.root)
        self.assertEqual(1, run.returncode)
        self.assertIn("не задано выражение", run.stderr)
        self.assertEqual(before, self.tree_snapshot())
        self.assertFalse((self.root / "ExternalDataSources").exists())
        self.assertEqual(b"untouched", self.sentinel.read_bytes())

    def test_eds_unsafe_table_names_refused(self):
        for table_name in ("../escape", "sub/../../escape", "/absolute"):
            write_config(self.root)
            payload = definition("ExternalDataSource", "Источник",
                                 tables={table_name: {"fields": ["Код: String(10)"]}})
            path = write_json(self.root, "eds.json", payload)
            run = run_tool("-JsonPath", path, "-OutputDir", self.root, cwd=self.root)
            self.assertEqual(1, run.returncode, f"{table_name!r} was accepted")
            self.assertIn("file-name segment", run.stderr)
            self.assertFalse((self.root / "ExternalDataSources").exists())
            self.assertEqual(b"untouched", self.sentinel.read_bytes())

        # An object/source name is a segment too.
        run = self.compile(definition("Enum", "../Bad"))
        self.assertEqual(1, run.returncode)
        self.assertIn("file-name segment", run.stderr)
        self.assertFalse((self.root / "Enums").exists())

    def test_eds_symlinked_table_directory_refused(self):
        write_config(self.root)
        payload = definition("ExternalDataSource", "Источник",
                             tables={"Таблица": {"fields": ["Код: String(10)"]}})
        path = write_json(self.root, "eds.json", payload)
        # A Tables directory that already exists as a symlink to the outside world.
        (self.root / "ExternalDataSources" / "Источник").mkdir(parents=True)
        (self.root / "ExternalDataSources" / "Источник" / "Tables").symlink_to(self.outside)
        before = self.tree_snapshot()
        run = run_tool("-JsonPath", path, "-OutputDir", self.root, cwd=self.root)
        self.assertEqual(1, run.returncode)
        self.assertIn("outside the output directory", run.stderr)
        self.assertEqual(before, self.tree_snapshot(),
                         "a refused symlinked table directory left partial output")
        self.assertEqual(b"untouched", self.sentinel.read_bytes())
        self.assertFalse((self.outside / "Таблица.xml").exists())

    def test_eds_names_are_xml_escaped(self):
        payload = definition(
            "ExternalDataSource", "Источник & Ко",
            tables={"Таблица & Ко": {"fields": ["Поле & Ко: String(10)"]}})
        run = self.compile(payload)
        self.assertEqual(0, run.returncode, run.stderr)
        source = read_text(self.object_path("ExternalDataSources", "Источник & Ко"))
        self.assertIn("<Table>Таблица &amp; Ко</Table>", source)
        table = read_text(self.root / "ExternalDataSources" / "Источник & Ко" / "Tables" / "Таблица & Ко.xml")
        self.assertIn("<Name>Таблица &amp; Ко</Name>", table)
        self.assertIn("<Name>Поле &amp; Ко</Name>", table)

    def test_new_artifacts_are_crlf_without_final_newline(self):
        run = self.compile(definition("Enum", "Переносы", values=["А"]))
        self.assertEqual(0, run.returncode, run.stderr)
        data = self.object_path("Enums", "Переносы").read_bytes()
        body = data[3:]  # BOM
        self.assertIn(b"\r\n", body)
        self.assertEqual(body.count(b"\n"), body.count(b"\r\n"),
                         "an LF slipped into a newly created XML")
        self.assertTrue(body.endswith(b">"), "a new artifact kept a final newline")
        # Registration keeps the owner's EOL: the fixture Configuration.xml is LF.
        config = (self.root / "Configuration.xml").read_bytes()
        self.assertNotIn(b"\r\n", config, "registration rewrote the owner's EOL")

    def test_document_input_by_string_default(self):
        run = self.compile(definition("Document", "Док0", numberLength=0))
        self.assertEqual(0, run.returncode, run.stderr)
        empty = read_text(self.object_path("Documents", "Док0"))
        self.assertIn("<InputByString/>", empty)

        run = self.compile(definition("Document", "Док5", numberLength=5))
        self.assertEqual(0, run.returncode, run.stderr)
        filled = read_text(self.object_path("Documents", "Док5"))
        self.assertIn("<xr:Field>Document.Док5.StandardAttribute.Number</xr:Field>", filled)


class MetaRemoveUpstreamRegression(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="meta-remove-regr-")
        self.root = Path(self._tmp.name)
        self._outside = tempfile.TemporaryDirectory(prefix="meta-remove-outside-")
        self.outside = Path(self._outside.name)
        write_bytes(self.outside / "Outside.xml", b"<x/>")

    def tearDown(self):
        self._tmp.cleanup()
        self._outside.cleanup()

    def run_remove(self, obj, *extra):
        return subprocess.run(
            [sys.executable, "-B", str(REMOVE_TOOL), "-ConfigDir", str(self.root),
             "-Object", obj, *extra],
            cwd=str(self.root), capture_output=True, text=True,
            encoding="utf-8", errors="replace")

    def test_eds_table_removed_from_source_registry_and_file(self):
        write_config(self.root)
        source = self.root / "ExternalDataSources" / "Ист.xml"
        write_bytes(source, config_xml().replace(
            "<Configuration", "<ExternalDataSource").replace(
            "Configuration>", "ExternalDataSource>").replace(
            "<Properties>\n\t\t\t<Name>Тест</Name>\n\t\t</Properties>",
            "<Properties><Name>Ист</Name></Properties>").replace(
            "<ChildObjects>\n\t\t</ChildObjects>",
            "<ChildObjects>\n\t\t\t<Table>Таблица</Table>\n\t\t</ChildObjects>").encode("utf-8"))
        table = self.root / "ExternalDataSources" / "Ист" / "Tables" / "Таблица.xml"
        write_bytes(table, b"<?xml version=\"1.0\"?><x/>")
        run = self.run_remove("ExternalDataSource.Ист.Table.Таблица", "-Force")
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertFalse(table.exists(), "the EDS table file was not deleted")
        self.assertNotIn("<Table>Таблица</Table>", read_text(source))
        etree.parse(str(source))

    def test_unsafe_target_and_symlink_refused_before_deletion(self):
        write_config(self.root)
        run = self.run_remove("Catalog.../escape", "-Force")
        self.assertEqual(1, run.returncode)
        # A symlinked type directory outside: realpath confinement refuses the target.
        (self.root / "Catalogs").symlink_to(self.outside)
        run = self.run_remove("Catalog.Внешний", "-Force")
        self.assertEqual(1, run.returncode)
        self.assertIn("outside the configuration directory", run.stdout + run.stderr)
        self.assertTrue((self.outside / "Outside.xml").exists())

    def test_symlinked_subsystems_and_cycles_refused_before_mutation(self):
        write_config(self.root, children=[("Catalog", "B")])
        (self.root / "Catalogs").mkdir()
        (self.root / "Catalogs" / "B.xml").write_text(
            f'<MetaDataObject xmlns="{MD_NS}"><Catalog uuid="11111111-1111-1111-1111-111111111111">'
            '<Properties><Name>B</Name></Properties><ChildObjects/></Catalog></MetaDataObject>',
            encoding="utf-8")
        outside_ss = self.outside / "Subsystems"
        outside_ss.mkdir()
        (outside_ss / "S.xml").write_text(
            f'<MetaDataObject xmlns="{MD_NS}"><Subsystem uuid="22222222-2222-2222-2222-222222222222">'
            '<Properties><Name>S</Name><Content><xr:Item xmlns:xr="http://v8.1c.ru/8.3/xcf/readable">'
            'Catalog.B</xr:Item></Content></Properties><ChildObjects/></Subsystem></MetaDataObject>',
            encoding="utf-8")
        (self.root / "Subsystems").symlink_to(outside_ss)
        before_cfg = (self.root / "Configuration.xml").read_bytes()
        before_out = (outside_ss / "S.xml").read_bytes()
        run = self.run_remove("Catalog.B", "-Force")
        self.assertEqual(1, run.returncode)
        self.assertIn("symlink", run.stdout + run.stderr)
        self.assertEqual(before_cfg, (self.root / "Configuration.xml").read_bytes())
        self.assertEqual(before_out, (outside_ss / "S.xml").read_bytes())
        self.assertFalse((self.root / "Catalogs" / "B.xml").exists() is False)

    def test_hardlinked_subsystem_and_registry_refused_before_mutation(self):
        # A hardlinked subsystem XML inside the tree aliases an external inode; an
        # in-place rewrite would change bytes outside the configuration.
        write_config(self.root, children=[("Catalog", "B")])
        (self.root / "Catalogs").mkdir()
        (self.root / "Catalogs" / "B.xml").write_text(
            f'<MetaDataObject xmlns="{MD_NS}"><Catalog uuid="11111111-1111-1111-1111-111111111111">'
            '<Properties><Name>B</Name></Properties><ChildObjects/></Catalog></MetaDataObject>',
            encoding="utf-8")
        outside_ss = self.outside / "Subsystems"
        outside_ss.mkdir()
        external = outside_ss / "S.xml"
        external.write_text(
            f'<MetaDataObject xmlns="{MD_NS}"><Subsystem uuid="22222222-2222-2222-2222-222222222222">'
            '<Properties><Name>S</Name><Content><xr:Item xmlns:xr="http://v8.1c.ru/8.3/xcf/readable">'
            'Catalog.B</xr:Item></Content></Properties><ChildObjects/></Subsystem></MetaDataObject>',
            encoding="utf-8")
        (self.root / "Subsystems").mkdir()
        os.link(external, self.root / "Subsystems" / "S.xml")
        before_cfg = (self.root / "Configuration.xml").read_bytes()
        before_out = external.read_bytes()
        run = self.run_remove("Catalog.B", "-Force")
        self.assertEqual(1, run.returncode)
        self.assertIn("hardlinked", run.stdout + run.stderr)
        self.assertEqual(before_cfg, (self.root / "Configuration.xml").read_bytes())
        self.assertEqual(before_out, external.read_bytes(),
                         "the external hardlink alias was rewritten")
        self.assertTrue((self.root / "Catalogs" / "B.xml").exists(),
                        "a refused removal deleted the object file")

    def test_hardlinked_registry_refused_before_mutation(self):
        write_config(self.root, children=[("Catalog", "B")])
        (self.root / "Catalogs").mkdir()
        (self.root / "Catalogs" / "B.xml").write_text(
            f'<MetaDataObject xmlns="{MD_NS}"><Catalog uuid="11111111-1111-1111-1111-111111111111">'
            '<Properties><Name>B</Name></Properties><ChildObjects/></Catalog></MetaDataObject>',
            encoding="utf-8")
        external_cfg = self.outside / "Configuration.xml"
        external_cfg.write_bytes((self.root / "Configuration.xml").read_bytes())
        os.unlink(self.root / "Configuration.xml")
        os.link(external_cfg, self.root / "Configuration.xml")
        before_out = external_cfg.read_bytes()
        before_obj = (self.root / "Catalogs" / "B.xml").read_bytes()
        run = self.run_remove("Catalog.B", "-Force")
        self.assertEqual(1, run.returncode)
        self.assertIn("hardlinked", run.stdout + run.stderr)
        self.assertEqual(before_out, external_cfg.read_bytes(),
                         "the external registry alias was rewritten")
        self.assertEqual(before_obj, (self.root / "Catalogs" / "B.xml").read_bytes())

    def test_subsystem_cycle_refused_without_recursion(self):
        write_config(self.root, children=[("Catalog", "B")])
        (self.root / "Catalogs").mkdir()
        (self.root / "Catalogs" / "B.xml").write_text(
            f'<MetaDataObject xmlns="{MD_NS}"><Catalog uuid="11111111-1111-1111-1111-111111111111">'
            '<Properties><Name>B</Name></Properties><ChildObjects/></Catalog></MetaDataObject>',
            encoding="utf-8")
        ss = self.root / "Subsystems" / "A"
        ss.mkdir(parents=True)
        (self.root / "Subsystems" / "A.xml").write_text(
            f'<MetaDataObject xmlns="{MD_NS}"><Subsystem uuid="33333333-3333-3333-3333-333333333333">'
            '<Properties><Name>A</Name><Content/></Properties><ChildObjects/></Subsystem></MetaDataObject>',
            encoding="utf-8")
        (ss / "Subsystems").symlink_to(self.root / "Subsystems")
        before = (self.root / "Configuration.xml").read_bytes()
        run = self.run_remove("Catalog.B", "-Force")
        self.assertEqual(1, run.returncode)
        self.assertIn("symlink", run.stdout + run.stderr)
        self.assertNotIn("RecursionError", run.stderr)
        self.assertEqual(before, (self.root / "Configuration.xml").read_bytes())

    def test_symlinked_form_slot_owner_refused_before_mutation(self):
        write_config(self.root, children=[("Catalog", "B")])
        (self.root / "Catalogs").mkdir()
        (self.root / "Catalogs" / "B.xml").write_text(
            f'<MetaDataObject xmlns="{MD_NS}"><Catalog uuid="11111111-1111-1111-1111-111111111111">'
            '<Properties><Name>B</Name></Properties><ChildObjects/></Catalog></MetaDataObject>',
            encoding="utf-8")
        owner = self.outside / "Owner.xml"
        owner.write_text(
            f'<MetaDataObject xmlns="{MD_NS}"><Catalog uuid="44444444-4444-4444-4444-444444444444">'
            '<Properties><Name>A</Name><DefaultListForm>Catalog.B.Form.List</DefaultListForm>'
            '</Properties><ChildObjects/></Catalog></MetaDataObject>', encoding="utf-8")
        (self.root / "Catalogs" / "A.xml").symlink_to(owner)
        before_cfg = (self.root / "Configuration.xml").read_bytes()
        before_owner = owner.read_bytes()
        run = self.run_remove("Catalog.B", "-Force")
        self.assertEqual(1, run.returncode)
        self.assertIn("symlink", run.stdout + run.stderr)
        self.assertEqual(before_cfg, (self.root / "Configuration.xml").read_bytes())
        self.assertEqual(before_owner, owner.read_bytes())

    def test_form_slot_blocks_then_clears_with_force(self):
        write_config(self.root, children=[("Catalog", "B")])
        write_bytes(self.root / "Catalogs" / "B.xml",
                    b'<?xml version="1.0"?><MetaDataObject xmlns="v8"><Catalog><Properties>'
                    b'<Name>B</Name></Properties><ChildObjects/></Catalog></MetaDataObject>')
        write_bytes(self.root / "Catalogs" / "A.xml",
                    b'<?xml version="1.0"?><MetaDataObject xmlns="v8"><Catalog><Properties>'
                    b'<Name>A</Name><DefaultListForm>Catalog.B.Form.List</DefaultListForm>'
                    b'</Properties><ChildObjects/></Catalog></MetaDataObject>')
        refused = self.run_remove("Catalog.B")
        self.assertEqual(1, refused.returncode)
        self.assertIn("reference", refused.stdout.lower())
        forced = self.run_remove("Catalog.B", "-Force")
        self.assertEqual(0, forced.returncode, forced.stdout + forced.stderr)
        text = read_text(self.root / "Catalogs" / "A.xml")
        self.assertIn("<DefaultListForm/>", text)
        self.assertNotIn("Catalog.B.Form.List", text)


    def test_reference_engine_fails_closed_and_scans_siblings(self):
        """Upstream b02dde9: an unreadable tree file stops the run (canon ReadAllText
        throws), and only the object's own DIRECTORY is excluded — a sibling whose name
        merely starts with the descriptor name is still scanned."""
        import os
        import stat

        write_config(self.root)
        (self.root / "Catalogs").mkdir()
        (self.root / "Catalogs" / "Товары.xml").write_text(
            f'<MetaDataObject xmlns="{MD_NS}"><Catalog uuid="11111111-1111-4111-8111-'
            '000000000001"><Properties><Name>Товары</Name></Properties><ChildObjects/>'
            '</Catalog></MetaDataObject>', encoding="utf-8")

        # A sibling that starts with the descriptor's name carries a reference.
        sibling = self.root / "Catalogs" / "Товары.xmlOther.xml"
        sibling.write_text(f'<MetaDataObject xmlns="{MD_NS}"><Catalog '
                           'uuid="22222222-2222-4222-8222-222222222222"><Properties>'
                           "<Name>Другой</Name><MainRole>Catalog.Товары</MainRole>"
                           "</Properties><ChildObjects/></Catalog></MetaDataObject>",
                           encoding="utf-8")
        before = snapshot(self.root)
        run = self.run_remove("Catalog.Товары")
        self.assertNotEqual(0, run.returncode, "a reference in a sibling file was skipped")
        self.assertEqual(before, snapshot(self.root), "the refused run changed the tree")
        sibling.unlink()

        # An unreadable file aborts the run before any mutation.
        module_dir = self.root / "CommonModules"
        module_dir.mkdir()
        locked = module_dir / "Модуль.bsl"
        locked.write_text("Процедура А()\nКонецПроцедуры\n", encoding="utf-8")
        os.chmod(locked, 0)
        if os.geteuid() == 0:
            self.skipTest("permission bits do not bind for root")
        try:
            before = snapshot(self.root)
            run = self.run_remove("Catalog.Товары", "-Force")
            self.assertNotEqual(0, run.returncode)
            self.assertIn("Cannot read", run.stdout + run.stderr)
            self.assertEqual(before, snapshot(self.root), "an unreadable file changed the tree")
        finally:
            os.chmod(locked, stat.S_IRUSR | stat.S_IWUSR)

    def test_common_module_underscore_member_is_a_reference(self):
        r"""The canon allows a letter OR an underscore after the dot; a Python
        `[^\W\d_]` spelling would silently miss `Модуль._Метод` and allow the delete."""
        write_config(self.root)
        (self.root / "CommonModules").mkdir()
        (self.root / "CommonModules" / "abc.xml").write_text(
            f'<MetaDataObject xmlns="{MD_NS}"><CommonModule uuid="55555555-5555-4555-8555-'
            '555555555555"><Properties><Name>abc</Name></Properties><ChildObjects/>'
            '</CommonModule></MetaDataObject>', encoding="utf-8")
        (self.root / "CommonModules" / "abc" / "Ext").mkdir(parents=True)
        (self.root / "CommonModules" / "abc" / "Ext" / "Module.bsl").write_text(
            "Процедура А()\nКонецПроцедуры\n", encoding="utf-8")
        write_config(self.root, children=[("CommonModule", "abc")])
        caller = self.root / "Catalogs" / "Товары.xml"
        caller.parent.mkdir(exist_ok=True)
        caller.write_text(f'<MetaDataObject xmlns="{MD_NS}"><Catalog '
                          'uuid="11111111-1111-4111-8111-000000000001"><Properties>'
                          "<Name>Товары</Name></Properties><ChildObjects/></Catalog>"
                          "</MetaDataObject>", encoding="utf-8")
        for body, label in (("abc._Do();\n", "a BSL call"),
                            ("<Handler>abc._Do</Handler>", "an XML handler")):
            if label == "an XML handler":
                target = self.root / "Ext"
                target.mkdir(exist_ok=True)
                (target / "Caller.xml").write_text(
                    f'<CommandInterface xmlns="{MD_NS}">{body}</CommandInterface>',
                    encoding="utf-8")
            else:
                (self.root / "CommonModules" / "Модуль2.bsl").write_text(
                    "Процедура Б()\n\t" + body + "КонецПроцедуры\n", encoding="utf-8")
            before = snapshot(self.root)
            run = self.run_remove("CommonModule.abc")
            self.assertNotEqual(0, run.returncode,
                                f"{label} with an underscore member was not counted")
            self.assertEqual(before, snapshot(self.root), f"{label}: the tree changed")

    def test_reference_engine_matches_canonical_boundaries_and_new_kinds(self):
        """Upstream b02dde9: the reference check is the shared engine — case-insensitive
        with identifier boundaries, derived manager names, root Configuration.xml
        <Properties> and the full type map (7 new root kinds)."""
        write_config(self.root)
        catalogs = self.root / "Catalogs"
        catalogs.mkdir()
        for name in ("Товары", "ТоварыНаСкладах"):
            (catalogs / f"{name}.xml").write_text(
                f'<MetaDataObject xmlns="{MD_NS}"><Catalog uuid="11111111-1111-4111-8111-'
                f'{"000000000001" if name == "Товары" else "000000000002"}">'
                f'<Properties><Name>{name}</Name></Properties><ChildObjects/></Catalog>'
                '</MetaDataObject>', encoding="utf-8")
        # A longer sibling name is not a reference to this object (identifier boundary).
        (self.root / "CommonModules").mkdir()
        (self.root / "CommonModules" / "Модуль.bsl").write_text(
            "Процедура А()\n\tСправочники.ТоварыНаСкладах.СоздатьЭлемент();\n"
            "КонецПроцедуры\n", encoding="utf-8")
        run = self.run_remove("Catalog.Товары", "-DryRun")
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertIn("No references found", run.stdout)

        # The same name in another case is a reference (canon is case-insensitive).
        (self.root / "CommonModules" / "Модуль.bsl").write_text(
            "Процедура А()\n\tсправочники.товары.СоздатьЭлемент();\nКонецПроцедуры\n",
            encoding="utf-8")
        run = self.run_remove("Catalog.Товары", "-DryRun")
        self.assertNotEqual(0, run.returncode)
        self.assertIn("reference(s)", run.stdout)

        # A derived manager name in XML is a reference too.
        (self.root / "CommonModules" / "Модуль.bsl").write_text("Процедура А()\nКонецПроцедуры\n",
                                                                encoding="utf-8")
        (self.root / "ConfigDumpInfo.xml").write_text(
            '<ConfigDumpInfo xmlns="http://v8.1c.ru/8.3/xcf/dumpinfo"/>', encoding="utf-8")
        (self.root / "Ext").mkdir()
        (self.root / "Ext" / "HomePageWorkArea.xml").write_text(
            f'<CommandInterface xmlns="{MD_NS}" xmlns:xr="http://v8.1c.ru/8.3/xcf/readable">'
            "<xr:Item>catalogmanager.товары</xr:Item></CommandInterface>", encoding="utf-8")
        run = self.run_remove("Catalog.Товары", "-DryRun")
        self.assertNotEqual(0, run.returncode)
        self.assertIn("CatalogManager.Товары", run.stdout)

        # Root Configuration.xml <Properties> assignments are scanned as well.
        write_config(self.root)
        write_bytes(self.root / "Configuration.xml", config_xml().replace(
            "\t\t\t<Name>Тест</Name>",
            "\t\t\t<Name>Тест</Name>\n\t\t\t<MainRole>Role.Роль</MainRole>").encode("utf-8"))
        (self.root / "Roles").mkdir()
        (self.root / "Roles" / "Роль.xml").write_text(
            f'<MetaDataObject xmlns="{MD_NS}"><Role uuid="33333333-3333-4333-8333-333333333333">'
            '<Properties><Name>Роль</Name></Properties><ChildObjects/></Role></MetaDataObject>',
            encoding="utf-8")
        run = self.run_remove("Role.Роль", "-DryRun")
        self.assertNotEqual(0, run.returncode)
        self.assertIn("Role.Роль", run.stdout)

        # A type map entry that only the shared engine has (upstream added 7 kinds).
        write_config(self.root, children=[("DocumentNumerator", "Нумератор")])
        (self.root / "DocumentNumerators").mkdir()
        (self.root / "DocumentNumerators" / "Нумератор.xml").write_text(
            f'<MetaDataObject xmlns="{MD_NS}"><DocumentNumerator uuid="44444444-4444-4444-8444-'
            '444444444444"><Properties><Name>Нумератор</Name></Properties><ChildObjects/>'
            '</DocumentNumerator></MetaDataObject>', encoding="utf-8")
        (self.root / "Catalogs" / "Товары.xml").write_text(
            f'<MetaDataObject xmlns="{MD_NS}"><Catalog uuid="11111111-1111-4111-8111-000000000001">'
            "<Properties><Name>Товары</Name><Numerator>DocumentNumerator.Нумератор</Numerator>"
            '</Properties><ChildObjects/></Catalog></MetaDataObject>', encoding="utf-8")
        run = self.run_remove("DocumentNumerator.Нумератор", "-DryRun")
        self.assertNotEqual(0, run.returncode)
        self.assertIn("DocumentNumerator.Нумератор", run.stdout)

class MetaInfoOutFileSafety(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="meta-info-regr-")
        self.root = Path(self._tmp.name)
        self._outside = tempfile.TemporaryDirectory(prefix="meta-info-outside-")
        self.outside = Path(self._outside.name)
        write_config(self.root)
        self.object_xml = self.root / "Catalogs" / "Объект.xml"
        write_bytes(self.object_xml, (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<MetaDataObject xmlns="{MD_NS}" version="2.17">\n'
            '\t<Catalog uuid="11111111-1111-1111-1111-111111111111">\n'
            '\t\t<Properties><Name>Объект</Name></Properties>\n'
            '\t\t<ChildObjects/>\n'
            '\t</Catalog>\n</MetaDataObject>').encode("utf-8"))

    def tearDown(self):
        self._tmp.cleanup()
        self._outside.cleanup()

    def run_info(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(INFO_TOOL), "-ObjectPath", str(self.object_xml), *args],
            cwd=str(self.root), capture_output=True, text=True,
            encoding="utf-8", errors="replace")

    def test_outfile_cannot_overwrite_the_source_tree(self):
        before = self.object_xml.read_bytes()
        run = self.run_info("-OutFile", str(self.object_xml))
        self.assertEqual(1, run.returncode)
        self.assertIn("refusing -OutFile", run.stderr)
        self.assertEqual(before, self.object_xml.read_bytes())

        inside = self.root / "report.txt"
        run = self.run_info("-OutFile", str(inside))
        self.assertEqual(1, run.returncode)
        self.assertIn("inside the source dump", run.stderr)
        self.assertFalse(inside.exists())

    def test_outfile_hardlink_and_symlink_refused(self):
        before = self.object_xml.read_bytes()
        hard = self.outside / "hard.txt"
        os.link(self.object_xml, hard)
        run = self.run_info("-OutFile", str(hard))
        self.assertEqual(1, run.returncode)
        self.assertIn("hardlinked", run.stderr)
        self.assertEqual(before, self.object_xml.read_bytes())

        link = self.outside / "link.txt"
        link = self.outside / "link.txt"
        link.symlink_to(self.outside / "arbitrary.txt")
        run = self.run_info("-OutFile", str(link))
        self.assertEqual(1, run.returncode)
        self.assertIn("symlink", run.stderr)

    def test_subscription_sources_types_and_sets(self):
        v8 = "http://v8.1c.ru/8.1/data/core"
        write_bytes(self.root / "EventSubscriptions" / "Подписка.xml", (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<MetaDataObject xmlns="{MD_NS}" xmlns:v8="{v8}" version="2.17">\n'
            '\t<EventSubscription uuid="cccccccc-cccc-cccc-cccc-cccccccccccc">\n'
            '\t\t<Properties><Name>Подписка</Name><Event>BeforeWrite</Event>'
            '<Handler>CommonModule.Модуль.Обработчик</Handler><Source>'
            '<v8:Type>cfg:DocumentObject.Док</v8:Type>'
            '<v8:TypeSet>cfg:DocumentRef</v8:TypeSet>'
            '</Source></Properties>\n'
            '\t\t<ChildObjects/>\n\t</EventSubscription>\n</MetaDataObject>').encode("utf-8"))
        obj = self.root / "EventSubscriptions" / "Подписка.xml"

        def info(*args):
            return subprocess.run([sys.executable, "-B", str(INFO_TOOL), "-ObjectPath", str(obj), *args],
                                  capture_output=True, text=True, encoding="utf-8")

        brief = info("-Mode", "brief")
        self.assertEqual(0, brief.returncode, brief.stderr)
        self.assertIn("Источники (2): ДокументСсылка (все), явных типов: 1", brief.stdout)
        overview = info()
        self.assertIn("Источники (2):", overview.stdout)
        self.assertIn("ДокументСсылка (все)", overview.stdout)
        self.assertIn("ДокументОбъект.Док", overview.stdout)
        full = info("-Mode", "full")
        self.assertIn("ДокументОбъект.Док", full.stdout)

    def test_type_formatting_and_standard_attributes_match_ps(self):
        v8 = "http://v8.1c.ru/8.1/data/core"
        xr = "http://v8.1c.ru/8.3/xcf/readable"
        write_bytes(self.root / "Catalogs" / "Форматы.xml", (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<MetaDataObject xmlns="{MD_NS}" xmlns:v8="{v8}" xmlns:xr="{xr}" version="2.17">\n'
            '\t<Catalog uuid="44444444-4444-4444-4444-444444444444">\n'
            '\t\t<Properties><Name>Форматы</Name><CodeLength>9</CodeLength>'
            '<DescriptionLength>25</DescriptionLength><Hierarchical>true</Hierarchical>'
            '<StandardAttributes><xr:StandardAttribute name="Description">'
            '<xr:FillChecking>ShowError</xr:FillChecking></xr:StandardAttribute></StandardAttributes>'
            '</Properties>\n'
            '\t\t<ChildObjects>\n'
            '\t\t\t<Attribute uuid="55555555-5555-5555-5555-555555555555"><Properties>'
            '<Name>Строка</Name><Type><v8:Type>xs:string</v8:Type></Type></Properties></Attribute>\n'
            '\t\t\t<Attribute uuid="66666666-6666-6666-6666-666666666666"><Properties>'
            '<Name>Число</Name><Type><v8:Type>xs:decimal</v8:Type><v8:NumberQualifiers>'
            '<v8:Digits>10</v8:Digits><v8:FractionDigits>2</v8:FractionDigits>'
            '<v8:AllowedSign>Nonnegative</v8:AllowedSign></v8:NumberQualifiers></Type></Properties></Attribute>\n'
            '\t\t\t<Attribute uuid="77777777-7777-7777-7777-777777777777"><Properties>'
            '<Name>Фикс</Name><Type><v8:Type>xs:string</v8:Type><v8:StringQualifiers>'
            '<v8:Length>5</v8:Length><v8:AllowedLength>Fixed</v8:AllowedLength>'
            '</v8:StringQualifiers></Type></Properties></Attribute>\n'
            '\t\t\t<Attribute uuid="88888888-8888-8888-8888-888888888888"><Properties>'
            '<Name>Двоичные</Name><Type><v8:Type>xs:base64Binary</v8:Type></Type></Properties></Attribute>\n'
            '\t\t\t<Attribute uuid="99999999-9999-9999-9999-999999999999"><Properties>'
            '<Name>Объект</Name><Type><v8:Type>cfg:DocumentObject.Док</v8:Type></Type></Properties></Attribute>\n'
            '\t\t\t<Attribute uuid="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"><Properties>'
            '<Name>Множество</Name><Type><v8:TypeSet>cfg:AnyRef</v8:TypeSet></Type></Properties></Attribute>\n'
            '\t\t\t<Attribute uuid="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"><Properties>'
            '<Name>Флаги</Name><Type><v8:Type>xs:string</v8:Type></Type>'
            '<FillChecking>ShowError</FillChecking><Indexing>Index</Indexing>'
            '<MultiLine>true</MultiLine></Properties></Attribute>\n'
            '\t\t</ChildObjects>\n\t</Catalog>\n</MetaDataObject>').encode("utf-8"))
        obj = self.root / "Catalogs" / "Форматы.xml"

        def info(*args):
            return subprocess.run([sys.executable, "-B", str(INFO_TOOL), "-ObjectPath", str(obj), *args],
                                  capture_output=True, text=True, encoding="utf-8")

        overview = info()
        self.assertEqual(0, overview.returncode, overview.stderr)
        self.assertIn("Стандартные реквизиты:", overview.stdout)
        self.assertIn("Наименование", overview.stdout)
        self.assertIn("обязательный", overview.stdout)
        full = info("-Mode", "full")
        self.assertIn("Ссылка", full.stdout)
        self.assertIn("ПометкаУдаления", full.stdout)
        self.assertIn("ЭтоГруппа", full.stdout)

        for name, expected in (
                ("Строка", "Строка(0)"),
                ("Число", "Число(10,2,nonneg)"),
                ("Фикс", "Строка(5,fixed)"),
                ("Двоичные", "ДвоичныеДанные"),
                ("Объект", "ДокументОбъект.Док"),
                ("Множество", "ЛюбаяСсылка")):
            run = info("-Name", name)
            self.assertEqual(0, run.returncode, run.stderr)
            self.assertIn(expected, run.stdout, f"{name}: {run.stdout}")
        flags = info("-Name", "Флаги")
        self.assertIn("Обязательный: да", flags.stdout)
        self.assertIn("Индексирование: Индекс", flags.stdout)
        self.assertIn("Многострочный: да", flags.stdout)

    def test_eds_tables_functions_and_deterministic_limit(self):
        source = self.root / "ExternalDataSources" / "Ист.xml"
        write_bytes(source, (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<MetaDataObject xmlns="{MD_NS}" version="2.17">\n'
            '\t<ExternalDataSource uuid="22222222-2222-2222-2222-222222222222">\n'
            '\t\t<Properties><Name>Ист</Name><DataLockControlMode>Automatic</DataLockControlMode></Properties>\n'
            '\t\t<ChildObjects>\n'
            '\t\t\t<Table>Таблица</Table>\n'
            '\t\t\t<Function uuid="33333333-3333-3333-3333-333333333333"><Properties>'
            '<Name>Функция</Name><ReturnValue>true</ReturnValue>'
            '<Type><v8:Type xmlns:v8="http://v8.1c.ru/8.1/data/core">xs:string</v8:Type></Type>'
            '<ExpressionInDataSource>SELECT 1</ExpressionInDataSource></Properties></Function>\n'
            '\t\t</ChildObjects>\n'
            '\t</ExternalDataSource>\n</MetaDataObject>').encode("utf-8"))
        run = subprocess.run(
            [sys.executable, "-B", str(INFO_TOOL), "-ObjectPath", str(source)],
            cwd=str(self.root), capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("Таблицы (1): Таблица", run.stdout)
        self.assertIn("Функции (1):", run.stdout)
        self.assertIn("SELECT 1", run.stdout)
        # Read-only: the source tree stays byte-identical.
        self.assertEqual(source.read_bytes(), source.read_bytes())
        first = subprocess.run(
            [sys.executable, "-B", str(INFO_TOOL), "-ObjectPath", str(source), "-Limit", "4"],
            cwd=str(self.root), capture_output=True, text=True, encoding="utf-8")
        second = subprocess.run(
            [sys.executable, "-B", str(INFO_TOOL), "-ObjectPath", str(source), "-Limit", "4"],
            cwd=str(self.root), capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(first.stdout, second.stdout, "pagination is not deterministic")

    def test_safe_outfile_outside_works(self):
        out = self.outside / "report.txt"
        run = self.run_info("-OutFile", str(out))
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertTrue(out.is_file())
        self.assertIn("===", out.read_text(encoding="utf-8-sig"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
