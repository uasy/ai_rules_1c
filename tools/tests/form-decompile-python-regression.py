#!/usr/bin/env python3
"""Focused contract tests for the Python form-decompile port (upstream .ps1 v0.160).

Synthetic minimal Form.xml only: no 1C infobase, no PowerShell host, no compiler run.
Covers the v0.147 → v0.160 deltas of the canon: callType event bindings, bare
`decimal` / `string` shortcuts, UsualGroup showTitle semantics, the explicit-key
dynamic-list RowPictureDataPath rule, and the fail-fast inputs (exit 1 / 2 / 3).

Run: python -B tools/tests/form-decompile-python-regression.py
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "content/skills/1c-metadata-manage/tools/1c-form-decompile/scripts/form-decompile.py"

HEADER = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<Form xmlns="http://v8.1c.ru/8.3/xcf/logform" '
    'xmlns:v8="http://v8.1c.ru/8.1/data/core" '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
    'xmlns:xs="http://www.w3.org/2001/XMLSchema" version="2.17">\n'
)
FOOTER = "</Form>\n"


def form(inner: str) -> str:
    return HEADER + inner + FOOTER


def decimal_type(digits: str, fraction: str, sign: str = "Any") -> str:
    return (
        "\t\t\t<Type>\n\t\t\t\t<v8:Type>xs:decimal</v8:Type>\n"
        "\t\t\t\t<v8:NumberQualifiers>\n"
        "\t\t\t\t\t<v8:Digits>%s</v8:Digits>\n"
        "\t\t\t\t\t<v8:FractionDigits>%s</v8:FractionDigits>\n"
        "\t\t\t\t\t<v8:AllowedSign>%s</v8:AllowedSign>\n"
        "\t\t\t\t</v8:NumberQualifiers>\n\t\t\t</Type>\n" % (digits, fraction, sign)
    )


def string_type(length: str, allowed: str = "Variable") -> str:
    return (
        "\t\t\t<Type>\n\t\t\t\t<v8:Type>xs:string</v8:Type>\n"
        "\t\t\t\t<v8:StringQualifiers>\n"
        "\t\t\t\t\t<v8:Length>%s</v8:Length>\n"
        "\t\t\t\t\t<v8:AllowedLength>%s</v8:AllowedLength>\n"
        "\t\t\t\t</v8:StringQualifiers>\n\t\t\t</Type>\n" % (length, allowed)
    )


class FormDecompilePythonTest(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory(prefix="form-decompile-py-")
        self.work = Path(self._dir.name)

    def tearDown(self) -> None:
        self._dir.cleanup()

    # --- helpers -----------------------------------------------------------
    def write(self, name: str, content: str) -> Path:
        path = self.work / name
        path.write_text(content, encoding="utf-8", newline="\n")
        return path

    def run_tool(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )

    def decompile(self, xml: str) -> dict:
        path = self.write("Form.xml", xml)
        run = self.run_tool("-FormPath", str(path))
        self.assertEqual(0, run.returncode, "decompile failed: %s" % run.stderr[-600:])
        return json.loads(run.stdout)

    def elements(self, dsl: dict) -> dict:
        return {item.get("name") or item.get("autoCmdBar") or item.get("table") or item.get("input") or item.get("group") or item.get("label"): item
                for item in dsl.get("elements", [])}

    def attributes(self, dsl: dict) -> dict:
        return {item["name"]: item for item in dsl.get("attributes", [])}

    # --- the port keeps the honest draft warning ---------------------------
    def test_script_keeps_the_draft_warning(self) -> None:
        head = "\n".join(SCRIPT.read_text(encoding="utf-8").splitlines()[:6])
        self.assertIn("draft", head.lower())
        self.assertIn("раундтрип не гарантируется", head)

    # --- v0.160 deltas -----------------------------------------------------
    def test_events_bind_call_type_and_multiple_bindings(self) -> None:
        dsl = self.decompile(form(
            "\t<Events>\n"
            '\t\t<Event name="OnOpen" callType="After">ФормаПриОткрытииПосле</Event>\n'
            "\t</Events>\n"
            "\t<ChildItems>\n"
            '\t\t<InputField name="Поле" id="1">\n'
            "\t\t\t<DataPath>Список.Поле</DataPath>\n"
            "\t\t\t<Events>\n"
            '\t\t\t\t<Event name="OnChange" callType="Before">ПолеПеред</Event>\n'
            '\t\t\t\t<Event name="OnChange" callType="After">ПолеПосле</Event>\n'
            "\t\t\t</Events>\n"
            "\t\t</InputField>\n"
            "\t</ChildItems>\n"
        ))
        self.assertEqual(
            {"handler": "ФормаПриОткрытииПосле", "callType": "After"}, dsl["events"]["OnOpen"])
        element_events = self.elements(dsl)["Поле"]["events"]
        self.assertEqual(
            [{"handler": "ПолеПеред", "callType": "Before"},
             {"handler": "ПолеПосле", "callType": "After"}],
            element_events["OnChange"])

    def test_plain_handler_stays_a_string(self) -> None:
        dsl = self.decompile(form(
            "\t<Events>\n"
            '\t\t<Event name="OnOpen">ФормаПриОткрытии</Event>\n'
            "\t</Events>\n"
        ))
        self.assertEqual({"OnOpen": "ФормаПриОткрытии"}, dsl["events"])

    def test_numeric_and_string_shortcuts(self) -> None:
        dsl = self.decompile(form(
            "\t<Attributes>\n"
            '\t\t<Attribute name="Сумма" id="1">\n' + decimal_type("10", "0") + "\t\t</Attribute>\n"
            '\t\t<Attribute name="Ставка" id="2">\n' + decimal_type("10", "2") + "\t\t</Attribute>\n"
            '\t\t<Attribute name="Доля" id="3">\n' + decimal_type("5", "0", "Nonnegative") + "\t\t</Attribute>\n"
            '\t\t<Attribute name="Фикс" id="4">\n' + string_type("20", "Fixed") + "\t\t</Attribute>\n"
            '\t\t<Attribute name="Строка" id="5">\n' + string_type("40") + "\t\t</Attribute>\n"
            '\t\t<Attribute name="Пустая" id="6">\n' + string_type("0", "Fixed") + "\t\t</Attribute>\n"
            "\t</Attributes>\n"
        ))
        attrs = self.attributes(dsl)
        self.assertEqual("decimal", attrs["Сумма"]["type"])
        self.assertEqual("decimal(10,2)", attrs["Ставка"]["type"])
        self.assertEqual("decimal(5,0,nonneg)", attrs["Доля"]["type"])
        self.assertEqual("string(20,fixed)", attrs["Фикс"]["type"])
        self.assertEqual("string(40)", attrs["Строка"]["type"])
        self.assertEqual("string", attrs["Пустая"]["type"])

    def test_group_show_title_follows_the_compiler_default(self) -> None:
        dsl = self.decompile(form(
            "\t<ChildItems>\n"
            '\t\t<UsualGroup name="БезЗаголовка" id="1">\n'
            "\t\t\t<Group>Vertical</Group>\n\t\t\t<Behavior>Usual</Behavior>\n"
            "\t\t</UsualGroup>\n"
            '\t\t<UsualGroup name="СЗаголовком" id="2">\n'
            "\t\t\t<Group>Vertical</Group>\n\t\t\t<Behavior>Usual</Behavior>\n"
            "\t\t\t<Title><v8:item><v8:lang>ru</v8:lang><v8:content>Заголовок</v8:content></v8:item></Title>\n"
            "\t\t</UsualGroup>\n"
            '\t\t<UsualGroup name="Скрыт" id="3">\n'
            "\t\t\t<Group>Vertical</Group>\n\t\t\t<Behavior>Usual</Behavior>\n"
            "\t\t\t<Title><v8:item><v8:lang>ru</v8:lang><v8:content>Скрытый</v8:content></v8:item></Title>\n"
            "\t\t\t<ShowTitle>false</ShowTitle>\n"
            "\t\t</UsualGroup>\n"
            '\t\t<UsualGroup name="Сворачиваемая" id="4">\n'
            "\t\t\t<Group>Vertical</Group>\n\t\t\t<Behavior>Collapsible</Behavior>\n"
            "\t\t\t<ShowTitle>true</ShowTitle>\n"
            "\t\t</UsualGroup>\n"
            '\t\t<UsualGroup name="СворачиваемаяБез" id="5">\n'
            "\t\t\t<Group>Vertical</Group>\n\t\t\t<Behavior>Collapsible</Behavior>\n"
            "\t\t</UsualGroup>\n"
            "\t</ChildItems>\n"
        ))
        groups = self.elements(dsl)
        self.assertIs(groups["БезЗаголовка"]["showTitle"], True)
        self.assertNotIn("showTitle", groups["СЗаголовком"])
        self.assertIs(groups["Скрыт"]["showTitle"], False)
        self.assertIs(groups["Сворачиваемая"]["showTitle"], True)
        self.assertNotIn("showTitle", groups["СворачиваемаяБез"])

    def test_dynamic_list_row_picture_data_path(self) -> None:
        dsl = self.decompile(form(
            "\t<Attributes>\n"
            '\t\t<Attribute name="ЯвныйКлюч" id="1">\n'
            "\t\t\t<Type/>\n\t\t\t<MainAttribute>true</MainAttribute>\n\t\t\t<SavedData>true</SavedData>\n"
            '\t\t\t<Settings xsi:type="DynamicList">\n\t\t\t\t<KeyType>FieldValue</KeyType>\n\t\t\t</Settings>\n'
            "\t\t</Attribute>\n"
            '\t\t<Attribute name="ОсновнаяТаблица" id="2">\n'
            "\t\t\t<Type/>\n\t\t\t<SavedData>true</SavedData>\n"
            '\t\t\t<Settings xsi:type="DynamicList">\n\t\t\t\t<MainTable>Catalog.Товары</MainTable>\n\t\t\t</Settings>\n'
            "\t\t</Attribute>\n"
            "\t</Attributes>\n"
            "\t<ChildItems>\n"
            '\t\t<Table name="ЯвныйКлюч" id="3">\n'
            "\t\t\t<DataPath>ЯвныйКлюч</DataPath>\n\t\t\t<UpdateOnDataChange>Auto</UpdateOnDataChange>\n"
            "\t\t</Table>\n"
            '\t\t<Table name="ЯвныйКлючСКартинкой" id="4">\n'
            "\t\t\t<DataPath>ЯвныйКлюч</DataPath>\n\t\t\t<UpdateOnDataChange>Auto</UpdateOnDataChange>\n"
            "\t\t\t<RowPictureDataPath>ЯвныйКлюч.Картинка</RowPictureDataPath>\n"
            "\t\t</Table>\n"
            '\t\t<Table name="ОсновнаяТаблица" id="5">\n'
            "\t\t\t<DataPath>ОсновнаяТаблица</DataPath>\n\t\t\t<UpdateOnDataChange>Auto</UpdateOnDataChange>\n"
            "\t\t</Table>\n"
            '\t\t<Table name="ОсновнаяТаблицаПоУмолчанию" id="6">\n'
            "\t\t\t<DataPath>ОсновнаяТаблица</DataPath>\n\t\t\t<UpdateOnDataChange>Auto</UpdateOnDataChange>\n"
            "\t\t\t<RowPictureDataPath>ОсновнаяТаблица.DefaultPicture</RowPictureDataPath>\n"
            "\t\t</Table>\n"
            "\t</ChildItems>\n"
        ))
        tables = {item["table"]: item for item in dsl["elements"] if "table" in item}
        # Explicit key without MainTable: the compiler sets no default -> no "" marker.
        self.assertNotIn("rowPictureDataPath", tables["ЯвныйКлюч"])
        # ...but an explicit value is reproduced.
        self.assertEqual("ЯвныйКлюч.Картинка", tables["ЯвныйКлючСКартинкой"]["rowPictureDataPath"])
        # MainTable: the "" marker keeps the smart default suppressed.
        self.assertEqual("", tables["ОсновнаяТаблица"]["rowPictureDataPath"])
        # MainTable with the smart default value: omitted, as the compiler regenerates it.
        self.assertNotIn("rowPictureDataPath", tables["ОсновнаяТаблицаПоУмолчанию"])

    def test_output_path_writes_the_draft_file(self) -> None:
        path = self.write("Form.xml", form("\t<AutoCommandBar name=\"ФормаКоманднаяПанель\" id=\"-1\"/>\n"))
        out = self.work / "draft.form.json"
        run = self.run_tool("-FormPath", str(path), "-OutputPath", str(out))
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        self.assertTrue(out.is_file(), "the draft file was not written")
        self.assertIn(str(out), run.stdout)
        self.assertEqual({}, json.loads(out.read_text(encoding="utf-8")))

    # --- fail-fast inputs, as the .ps1 canon -------------------------------
    def test_missing_file_exits_1(self) -> None:
        run = self.run_tool("-FormPath", str(self.work / "absent.xml"))
        self.assertEqual(1, run.returncode)
        self.assertIn("Form not found", run.stderr)

    def test_non_form_root_exits_2(self) -> None:
        path = self.write("Object.xml", '<?xml version="1.0" encoding="UTF-8"?>\n<MetaDataObject/>\n')
        run = self.run_tool("-FormPath", str(path))
        self.assertEqual(2, run.returncode)
        self.assertIn("не <Form>", run.stderr)

    def test_conditional_appearance_with_scope_exits_3(self) -> None:
        dsl = form(
            "\t<ConditionalAppearance>\n\t\t<item>\n\t\t\t<scope>\n"
            "\t\t\t\t<Field>Список.Поле</Field>\n\t\t\t</scope>\n\t\t</item>\n\t</ConditionalAppearance>\n"
        )
        run = self.run_tool("-FormPath", str(self.write("Form.xml", dsl)))
        self.assertEqual(3, run.returncode)
        self.assertIn("ConditionalAppearance со scope", run.stderr)
        self.assertIn("/form-edit", run.stderr)

    def test_unknown_element_exits_3_instead_of_a_stub(self) -> None:
        dsl = form(
            "\t<ChildItems>\n\t\t<Frobnicator name=\"X\" id=\"1\"/>\n\t</ChildItems>\n"
        )
        run = self.run_tool("-FormPath", str(self.write("Form.xml", dsl)))
        self.assertEqual(3, run.returncode)
        self.assertIn("Frobnicator", run.stderr)
        self.assertNotIn("_todo", run.stdout + run.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
