#!/usr/bin/env python3
"""Focused guard-baseline tests for the Python form-edit port (v1.6 contract).

The Python port is not yet synced to ``form-edit.ps1`` v1.60; these cases pin the
local data-safety guards that the eventual port must keep: removal ahead of any
write, reference refusals, DynamicList source requirement, CRLF/BOM preservation,
and the support guard's "32 bytes or less = nothing on support" branch (the
upstream v1.60 fix, already carried by ``_shared/support_guard.py``).

Synthetic minimal Form.xml only: no infobase, no PowerShell host.
Run: python -B tools/tests/form-edit-python-regression.py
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
SCRIPT = ROOT / "content/skills/1c-metadata-manage/tools/1c-form-edit/scripts/form-edit.py"

FORM_HEADER = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<Form xmlns="http://v8.1c.ru/8.3/xcf/logform" '
    'xmlns:v8="http://v8.1c.ru/8.1/data/core" '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
    'xmlns:xs="http://www.w3.org/2001/XMLSchema" version="2.17">\n'
)

BASE_FORM = FORM_HEADER + (
    "\t<Attributes>\n"
    '\t\t<Attribute name="Объект" id="1">\n'
    "\t\t\t<Type/>\n\t\t\t<MainAttribute>true</MainAttribute>\n\t\t\t<SavedData>true</SavedData>\n"
    "\t\t</Attribute>\n"
    "\t</Attributes>\n"
    "\t<Commands>\n"
    '\t\t<Command name="Печать" id="2">\n\t\t\t<Action>Печать</Action>\n\t\t</Command>\n'
    "\t</Commands>\n"
    "\t<ChildItems>\n"
    '\t\t<Button name="Кнопка" id="3">\n'
    "\t\t\t<Type>CommandBarButton</Type>\n\t\t\t<CommandName>Form.Command.Печать</CommandName>\n"
    "\t\t</Button>\n"
    '\t\t<InputField name="Поле" id="4">\n\t\t\t<DataPath>Объект.Number</DataPath>\n\t\t</InputField>\n'
    "\t</ChildItems>\n"
    "</Form>\n"
)

REFERENCE_FORM = BASE_FORM.replace(
    "</Form>\n",
    "\t<ConditionalAppearance>\n\t\t<item>\n\t\t\t<field>Items.Поле.</field>\n"
    "\t\t</item>\n\t</ConditionalAppearance>\n</Form>\n",
)


def snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*")
            if p.is_file() and p.name != "definition.json"}


class FormEditTestCase(unittest.TestCase):
    """Fixtures and helpers only: no test methods, so subclasses are not re-run."""
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory(prefix="form-edit-py-")
        self.work = Path(self._dir.name)
        self.work.mkdir(exist_ok=True)
        self.form = self.work / "Form.xml"
        self.form.parent.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._dir.cleanup()

    # --- helpers -----------------------------------------------------------
    def write_form(self, text: str, eol: str = "\n") -> None:
        body = text.replace("\r\n", "\n")
        if eol == "\r\n":
            body = body.replace("\n", "\r\n")
        self.form.write_bytes(("\ufeff" + body).encode("utf-8"))

    def run_tool(self, definition: dict, form: Path | None = None) -> subprocess.CompletedProcess[str]:
        json_path = self.work / "definition.json"
        json_path.write_text(json.dumps(definition, ensure_ascii=False), encoding="utf-8")
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "-FormPath", str(form or self.form),
             "-JsonPath", str(json_path)],
            cwd=self.work, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )

    def assert_refused_without_write(self, run: subprocess.CompletedProcess[str], before: dict[str, bytes]) -> None:
        self.assertNotEqual(0, run.returncode, "the run was not refused")
        self.assertEqual(before, snapshot(self.work), "a refused run changed the files")

    # --- removal guards ----------------------------------------------------


class BaselineEditTest(FormEditTestCase):
    """The v1.6 behaviour that must survive the port (8 cases)."""

    def test_remove_unknown_element_is_refused(self) -> None:
        self.write_form(BASE_FORM)
        before = snapshot(self.work)
        run = self.run_tool({"removeElements": ["НетТакого"]})
        self.assert_refused_without_write(run, before)
        self.assertIn("not found", run.stderr)

    def test_remove_command_still_used_by_element_is_refused(self) -> None:
        self.write_form(BASE_FORM)
        before = snapshot(self.work)
        run = self.run_tool({"removeCommands": ["Печать"]})
        self.assert_refused_without_write(run, before)
        self.assertIn("still used by element", run.stderr)

    def test_remove_element_referred_to_by_data_path_is_refused(self) -> None:
        self.write_form(REFERENCE_FORM)
        before = snapshot(self.work)
        run = self.run_tool({"removeElements": ["Поле"]})
        self.assert_refused_without_write(run, before)
        self.assertIn("still referred to", run.stderr)

    def test_remove_button_and_its_command_together(self) -> None:
        self.write_form(BASE_FORM)
        run = self.run_tool({"removeElements": ["Кнопка"], "removeCommands": ["Печать"]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        text = self.form.read_text(encoding="utf-8-sig")
        self.assertNotIn("Кнопка", text)
        self.assertNotIn("Печать", text)
        self.assertIn("Поле", text)
        self.assertIn("stays in Module.bsl", run.stdout)

    # --- data-safety guards on the write path ------------------------------
    def test_dynamic_list_attribute_without_source_is_refused(self) -> None:
        self.write_form(BASE_FORM)
        before = snapshot(self.work)
        run = self.run_tool({"attributes": [{"name": "Список", "type": "DynamicList"}]})
        self.assert_refused_without_write(run, before)
        self.assertIn("DynamicList requires settings.mainTable or settings.query", run.stdout)

    def test_crlf_and_bom_are_preserved_on_add(self) -> None:
        self.write_form(BASE_FORM, eol="\r\n")
        raw_before = self.form.read_bytes()
        self.assertTrue(raw_before.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(raw_before.count(b"\n"), raw_before.count(b"\r\n"), "fixture is not CRLF-only")
        run = self.run_tool({"elements": [{"input": "Новое", "path": "Объект.Новое"}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        raw_after = self.form.read_bytes()
        self.assertTrue(raw_after.startswith(b"\xef\xbb\xbf"), "BOM was dropped")
        self.assertEqual(raw_after.count(b"\n"), raw_after.count(b"\r\n"), "CRLF dump gained lone LF")
        self.assertIn("Новое".encode("utf-8"), raw_after)

    def test_missing_form_file_exits_1(self) -> None:
        run = self.run_tool({"elements": []}, form=self.work / "absent.xml")
        self.assertEqual(1, run.returncode)
        self.assertIn("File not found", run.stderr)

    # --- support guard (v1.60: 32 bytes or less = nothing on support) ------
    def test_support_guard_accepts_the_empty_support_state(self) -> None:
        config = self.work / "src"
        form = config / "Documents" / "D" / "Forms" / "F" / "Ext" / "Form.xml"
        form.parent.mkdir(parents=True)
        (config / "Ext").mkdir(parents=True)
        (config / "Ext" / "ParentConfigurations.bin").write_bytes(b"\0" * 32)
        (config / "Configuration.xml").write_text(
            '<Configuration uuid="11111111-1111-1111-1111-111111111111"/>\n', encoding="utf-8")
        (self.work / ".dev.env").write_text("SUPPORT_GUARD=deny\n", encoding="utf-8")
        self.form = form
        self.write_form(BASE_FORM)
        run = self.run_tool({"elements": [{"input": "Новое", "path": "Объект.Новое"}]})
        self.assertEqual(0, run.returncode,
                         "a 32-byte ParentConfigurations.bin must count as nothing on support: %s"
                         % run.stderr[-600:])
        self.assertIn("Новое", self.form.read_text(encoding="utf-8-sig"))

SECTION_FORM = FORM_HEADER + (
    "\t<Attributes>\n"
    '\t\t<Attribute name="Объект" id="1">\n\t\t\t<Type/>\n\t\t\t<MainAttribute>true</MainAttribute>\n\t\t</Attribute>\n'
    '\t\t<Attribute name="Сумма" id="2">\n'
    "\t\t\t<Title><v8:item><v8:lang>ru</v8:lang><v8:content>Сумма</v8:content></v8:item></Title>\n"
    "\t\t\t<Type><v8:Type>xs:decimal</v8:Type><v8:NumberQualifiers><v8:Digits>10</v8:Digits>"
    "<v8:FractionDigits>2</v8:FractionDigits><v8:AllowedSign>Any</v8:AllowedSign></v8:NumberQualifiers></Type>\n"
    "\t\t</Attribute>\n"
    "\t</Attributes>\n"
    "\t<Commands>\n"
    '\t\t<Command name="Печать" id="3">\n\t\t\t<Action>ПечатьОбработка</Action>\n\t\t</Command>\n'
    "\t</Commands>\n"
    "\t<ChildItems>\n"
    '\t\t<InputField name="Поле" id="4">\n\t\t\t<DataPath>Сумма</DataPath>\n\t\t</InputField>\n'
    '\t\t<Button name="Кнопка" id="5">\n\t\t\t<Type>UsualButton</Type>\n'
    "\t\t\t<CommandName>Form.Command.Печать</CommandName>\n\t\t</Button>\n"
    "\t</ChildItems>\n"
    "</Form>\n"
)


def section_node(text: str, tag: str, name: str):
    root = etree.fromstring(text.encode("utf-8"))
    for node in root.iter():
        if isinstance(node.tag, str) and node.tag.rsplit("}", 1)[-1] == tag and node.get("name") == name:
            return node
    return None


class SectionOpsTest(FormEditTestCase):
    """F2a: canonical set / rename / remove over attributes, commands and parameters."""

    def write_section_form(self) -> None:
        self.write_form(SECTION_FORM)

    def run_definition(self, definition: dict) -> subprocess.CompletedProcess[str]:
        return self.run_tool(definition)

    def test_attribute_set_title_keeps_other_tags_and_order(self) -> None:
        self.write_section_form()
        run = self.run_definition({"attributes": [{"set": "Сумма", "title": "Итого"}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        node = section_node(self.form.read_text(encoding="utf-8-sig"), "Attribute", "Сумма")
        tags = [c.tag.rsplit("}", 1)[-1] for c in node]
        self.assertEqual(["Title", "Type"], tags)
        self.assertIn("Итого", "".join(node.itertext()))
        self.assertIn("xs:decimal", "".join(node.itertext()))

    def test_attribute_set_type_and_view(self) -> None:
        self.write_section_form()
        run = self.run_definition({"attributes": [{"set": "Сумма", "type": "string(20)", "view": False}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        text = self.form.read_text(encoding="utf-8-sig")
        node = section_node(text, "Attribute", "Сумма")
        self.assertIn("xs:string", "".join(node.itertext()))
        self.assertIn("View", text)

    def test_command_set_representation_uses_command_spelling(self) -> None:
        self.write_section_form()
        run = self.run_definition({"commands": [{"set": "Печать", "representation": "PictureAndText"}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        text = self.form.read_text(encoding="utf-8-sig")
        node = section_node(text, "Command", "Печать")
        self.assertEqual("TextPicture", (node.find("{http://v8.1c.ru/8.3/xcf/logform}Representation").text or "").strip())

    def test_parameter_add_set_rename_remove(self) -> None:
        self.write_section_form()
        run = self.run_definition({"parameters": [{"name": "Пар", "type": "string(10)"}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        text = self.form.read_text(encoding="utf-8-sig")
        self.assertIsNotNone(section_node(text, "Parameter", "Пар"))
        run = self.run_definition({"parameters": [{"set": "Пар", "type": "decimal(5,2)"}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        self.assertIn("xs:decimal", "".join(section_node(
            self.form.read_text(encoding="utf-8-sig"), "Parameter", "Пар").itertext()))
        run = self.run_definition({"parameters": [{"rename": "Пар", "to": "Параметр"}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        self.assertIsNotNone(section_node(self.form.read_text(encoding="utf-8-sig"), "Parameter", "Параметр"))
        run = self.run_definition({"parameters": [{"remove": "Параметр"}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        self.assertIsNone(section_node(self.form.read_text(encoding="utf-8-sig"), "Parameter", "Параметр"))

    def test_attribute_rename_follows_data_path_and_auto_title(self) -> None:
        self.write_section_form()
        run = self.run_definition({"attributes": [{"rename": "Сумма", "to": "Итог"}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        text = self.form.read_text(encoding="utf-8-sig")
        self.assertIsNotNone(section_node(text, "Attribute", "Итог"))
        node = section_node(text, "InputField", "Поле")
        self.assertIn("Итог", "".join(node.itertext()))
        self.assertIn("Итог", "".join(section_node(text, "Attribute", "Итог").itertext()))

    def test_command_rename_follows_command_name(self) -> None:
        self.write_section_form()
        run = self.run_definition({"commands": [{"rename": "Печать", "to": "Вывести"}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        text = self.form.read_text(encoding="utf-8-sig")
        self.assertIsNotNone(section_node(text, "Command", "Вывести"))
        self.assertIn("Form.Command.Вывести", "".join(section_node(text, "Button", "Кнопка").itertext()))

    def test_rename_in_module_without_a_module_renames_the_form(self) -> None:
        """F3 replaced the old refusal: with no Module.bsl the rename is a form-only change."""
        self.write_section_form()
        run = self.run_tool({"attributes": [{"rename": "Сумма", "to": "Итог",
                                            "renameInModule": True}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        text = self.form.read_text(encoding="utf-8-sig")
        self.assertIsNotNone(section_node(text, "Attribute", "Итог"))

    def test_remove_attribute_refused_while_data_path_uses_it(self) -> None:
        self.write_section_form()
        before = snapshot(self.work)
        run = self.run_definition({"attributes": [{"remove": "Сумма"}]})
        self.assertNotEqual(0, run.returncode)
        self.assertIn("привязаны", run.stderr)
        self.assertEqual(before, snapshot(self.work))

    def test_remove_main_attribute_is_refused(self) -> None:
        self.write_section_form()
        before = snapshot(self.work)
        run = self.run_definition({"attributes": [{"remove": "Объект"}]})
        self.assertNotEqual(0, run.returncode)
        self.assertIn("основной реквизит", run.stderr)
        self.assertEqual(before, snapshot(self.work))

    def test_remove_command_removes_its_buttons(self) -> None:
        self.write_section_form()
        run = self.run_definition({"commands": [{"remove": "Печать"}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        text = self.form.read_text(encoding="utf-8-sig")
        self.assertIsNone(section_node(text, "Command", "Печать"))
        self.assertIsNone(section_node(text, "Button", "Кнопка"))

    def test_unknown_set_key_and_invalid_type_fail_cleanly_without_write(self) -> None:
        self.write_section_form()
        before = snapshot(self.work)
        for definition in ({"attributes": [{"set": "Сумма", "bogus": 1}]},
                           {"attributes": [{"set": "Сумма", "type": "decimal("}]}):
            run = self.run_definition(definition)
            self.assertNotEqual(0, run.returncode, f"definition was not refused: {definition}")
            self.assertNotIn("Traceback", run.stderr, run.stderr[-600:])
            self.assertEqual(before, snapshot(self.work), f"a refused run wrote the form: {definition}")


TABLE_FORM = FORM_HEADER + (
    "\t<Attributes>\n"
    '\t\t<Attribute name="Таблица" id="1">\n'
    "\t\t\t<Type><v8:Type>v8:ValueTable</v8:Type></Type>\n"
    "\t\t\t<Columns/>\n"
    "\t\t</Attribute>\n"
    "\t</Attributes>\n"
    "\t<ChildItems>\n"
    '\t\t<InputField name="A" id="2">\n\t\t\t<DataPath>Таблица.A</DataPath>\n\t\t</InputField>\n'
    '\t\t<InputField name="B" id="3">\n\t\t\t<DataPath>Таблица.B</DataPath>\n\t\t</InputField>\n'
    "\t</ChildItems>\n"
    "</Form>\n"
)


class F2bTest(FormEditTestCase):
    def write_table_form(self) -> None:
        self.write_form(TABLE_FORM)

    def write_section_form(self) -> None:
        self.write_form(SECTION_FORM)

    def test_type_kind_change_is_refused_before_write(self) -> None:
        self.write_section_form()
        before = snapshot(self.work)
        run = self.run_tool({"attributes": [{"set": "Сумма", "type": "ValueTable"}]})
        self.assertNotEqual(0, run.returncode)
        self.assertIn("вид реквизита", run.stderr)
        self.assertNotIn("Traceback", run.stderr)
        self.assertEqual(before, snapshot(self.work))

    def test_column_add_set_rename_remove(self) -> None:
        self.write_table_form()
        run = self.run_tool({"attributes": [{"name": "Таблица.A", "type": "string(10)"}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        text = self.form.read_text(encoding="utf-8-sig")
        self.assertIsNotNone(self._column(text, "A"))
        run = self.run_tool({"attributes": [{"set": "Таблица.A", "title": "Колонка"}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        self.assertIn("Колонка", "".join(self._column(self.form.read_text(encoding="utf-8-sig"), "A").itertext()))
        run = self.run_tool({"attributes": [{"rename": "Таблица.A", "to": "C"}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        text = self.form.read_text(encoding="utf-8-sig")
        self.assertIsNotNone(self._column(text, "C"))
        self.assertIn("Таблица.C", "".join(section_node(text, "InputField", "A").itertext()))
        run = self.run_tool({"elements": [{"remove": "A"}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        run = self.run_tool({"attributes": [{"remove": "Таблица.C"}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        self.assertIsNone(self._column(self.form.read_text(encoding="utf-8-sig"), "C"))

    @staticmethod
    def _column(text: str, name: str):
        root = etree.fromstring(text.encode("utf-8"))
        for node in root.iter():
            if isinstance(node.tag, str) and node.tag.rsplit("}", 1)[-1] == "Column" and node.get("name") == name:
                return node
        return None

    def test_column_remove_refused_while_data_path_uses_it(self) -> None:
        self.write_table_form()
        self.run_tool({"attributes": [{"name": "Таблица.A", "type": "string(10)"}]})
        before = snapshot(self.work)
        run = self.run_tool({"attributes": [{"remove": "Таблица.A"}]})
        self.assertNotEqual(0, run.returncode)
        self.assertIn("привязаны", run.stderr)
        self.assertEqual(before, snapshot(self.work))

    def test_element_remove_canonical_operation(self) -> None:
        self.write_table_form()
        run = self.run_tool({"elements": [{"remove": "B"}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        text = self.form.read_text(encoding="utf-8-sig")
        self.assertIsNone(section_node(text, "InputField", "B"))
        self.assertIsNotNone(section_node(text, "InputField", "A"))

    def test_element_move_first_and_after(self) -> None:
        self.write_table_form()
        run = self.run_tool({"elements": [{"move": "B", "first": True}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        text = self.form.read_text(encoding="utf-8-sig")
        root = etree.fromstring(text.encode("utf-8"))
        ci = next(n for n in root.iter() if isinstance(n.tag, str) and n.tag.rsplit("}", 1)[-1] == "ChildItems")
        self.assertEqual("B", next(c.get("name") for c in ci if isinstance(c.tag, str)))
        run = self.run_tool({"elements": [{"move": "A", "after": "B"}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        root = etree.fromstring(self.form.read_text(encoding="utf-8-sig").encode("utf-8"))
        ci = next(n for n in root.iter() if isinstance(n.tag, str) and n.tag.rsplit("}", 1)[-1] == "ChildItems")
        self.assertEqual(["B", "A"], [c.get("name") for c in ci if isinstance(c.tag, str)])


FULL_FORM = FORM_HEADER + (
    "\t<AutoCommandBar name=\"ФормаКоманднаяПанель\" id=\"-1\">\n\t\t<Autofill>true</Autofill>\n\t</AutoCommandBar>\n"
    "\t<Attributes>\n"
    '\t\t<Attribute name="Объект" id="1">\n\t\t\t<Type/>\n\t\t\t<MainAttribute>true</MainAttribute>\n\t\t</Attribute>\n'
    "\t</Attributes>\n"
    "\t<Commands>\n"
    '\t\t<Command name="Печать" id="2">\n\t\t\t<Action>ПечатьОбработка</Action>\n\t\t</Command>\n'
    "\t</Commands>\n"
    "\t<ChildItems>\n"
    '\t\t<InputField name="Поле" id="3">\n\t\t\t<DataPath>Объект.Поле</DataPath>\n\t\t</InputField>\n'
    "\t</ChildItems>\n"
    "</Form>\n"
)


class F2b2Test(FormEditTestCase):
    """Element set, autoCmdBar, form properties and form-level sections."""

    def write_full_form(self) -> None:
        self.write_form(FULL_FORM)

    def test_element_set_writes_the_tag_the_compiler_writes(self) -> None:
        self.write_full_form()
        run = self.run_tool({"elements": [{"set": "Поле", "title": "Заголовок"}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        node = section_node(self.form.read_text(encoding="utf-8-sig"), "InputField", "Поле")
        self.assertIn("Заголовок", "".join(node.itertext()))
        self.assertIn("Объект.Поле", "".join(node.itertext()))

    def test_element_set_multiple_keys_and_data_path_kept(self) -> None:
        self.write_full_form()
        run = self.run_tool({"elements": [{"set": "Поле", "width": 25, "readOnly": True}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        node = section_node(self.form.read_text(encoding="utf-8-sig"), "InputField", "Поле")
        text = etree.tostring(node, encoding="unicode")
        self.assertIn("<Width>25</Width>", text)
        self.assertIn("<ReadOnly>true</ReadOnly>", text)
        self.assertIn("Объект.Поле", "".join(node.itertext()))

    def test_element_set_default_value_removes_the_tag(self) -> None:
        self.write_full_form()
        self.assertEqual(0, self.run_tool({"elements": [{"set": "Поле", "visible": False}]}).returncode)
        run = self.run_tool({"elements": [{"set": "Поле", "visible": True}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        node = section_node(self.form.read_text(encoding="utf-8-sig"), "InputField", "Поле")
        self.assertIsNone(node.find("{http://v8.1c.ru/8.3/xcf/logform}Visible"))

    def test_element_set_null_resets_a_property(self) -> None:
        self.write_full_form()
        self.assertEqual(0, self.run_tool({"elements": [{"set": "Поле", "readOnly": True}]}).returncode)
        run = self.run_tool({"elements": [{"set": "Поле", "readOnly": None}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        node = section_node(self.form.read_text(encoding="utf-8-sig"), "InputField", "Поле")
        self.assertIsNone(node.find("{http://v8.1c.ru/8.3/xcf/logform}ReadOnly"))

    def test_element_set_refuses_unknown_key_and_type_key_without_write(self) -> None:
        self.write_full_form()
        before = snapshot(self.work)
        for definition in ({"elements": [{"set": "Поле", "bogus": 1}]},
                           {"elements": [{"set": "Поле", "input": "Поле"}]},
                           {"elements": [{"set": "Поле", "name": "Другое"}]}):
            run = self.run_tool(definition)
            self.assertNotEqual(0, run.returncode, f"definition was not refused: {definition}")
            self.assertNotIn("Traceback", run.stderr, run.stderr[-600:])
            self.assertEqual(before, snapshot(self.work), f"a refused run wrote the form: {definition}")

    def test_auto_cmd_bar_sets_autofill_and_adds_a_button(self) -> None:
        self.write_full_form()
        run = self.run_tool({"elements": [{"autoCmdBar": True, "autofill": False,
                                          "children": [{"button": "Кнопка", "command": "Печать"}]}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        text = self.form.read_text(encoding="utf-8-sig")
        bar = next(n for n in etree.fromstring(text.encode("utf-8")).iter()
                   if isinstance(n.tag, str) and n.tag.rsplit("}", 1)[-1] == "AutoCommandBar")
        self.assertEqual("false", (bar.find("{http://v8.1c.ru/8.3/xcf/logform}Autofill").text or "").strip())
        self.assertIsNotNone(section_node(text, "Button", "Кнопка"))

    def test_form_properties_set_and_remove(self) -> None:
        self.write_full_form()
        run = self.run_tool({"properties": {"title": "Форма", "autoTime": False}})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        text = self.form.read_text(encoding="utf-8-sig")
        root = etree.fromstring(text.encode("utf-8"))
        tags = [c.tag.rsplit("}", 1)[-1] for c in root if isinstance(c.tag, str)]
        self.assertIn("Title", tags)
        self.assertIn("AutoTime", tags)
        run = self.run_tool({"properties": {"title": None}})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        root = etree.fromstring(self.form.read_text(encoding="utf-8-sig").encode("utf-8"))
        self.assertNotIn("Title", [c.tag.rsplit("}", 1)[-1] for c in root if isinstance(c.tag, str)])

    def test_excluded_commands_add_and_remove(self) -> None:
        self.write_full_form()
        run = self.run_tool({"excludedCommands": ["Печать"]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        text = self.form.read_text(encoding="utf-8-sig")
        command_set = section_node(text, "CommandSet", None)
        self.assertIsNotNone(command_set)
        self.assertIn("Печать", "".join(command_set.itertext()))
        run = self.run_tool({"excludedCommands": {"remove": ["Печать"]}})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        self.assertIsNone(section_node(self.form.read_text(encoding="utf-8-sig"), "CommandSet", None))

    def test_conditional_appearance_adds_a_rule(self) -> None:
        self.write_full_form()
        run = self.run_tool({"conditionalAppearance": [
            {"selection": ["Поле"], "filter": [{"field": "Объект.Поле", "op": "=", "value": "x"}],
             "appearance": {"ЦветФона": "red"}}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        text = self.form.read_text(encoding="utf-8-sig")
        self.assertIn("ConditionalAppearance", text)
        self.assertIn("dcsset:item", text)
        self.assertIn("ЦветФона", text)

    def test_command_interface_adds_a_panel(self) -> None:
        self.write_full_form()
        run = self.run_tool({"commandInterface": {"navigationPanel": ["Печать"]}})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        text = self.form.read_text(encoding="utf-8-sig")
        self.assertIn("CommandInterface", text)
        self.assertIn("NavigationPanel", text)
        self.assertEqual(1, text.count("<CommandInterface>"))

    def test_nested_column_path_add_and_set(self) -> None:
        self.write_form(FORM_HEADER + (
            "\t<Attributes>\n"
            '\t\t<Attribute name="Таблица" id="1">\n'
            "\t\t\t<Type><v8:Type>v8:ValueTable</v8:Type></Type>\n"
            "\t\t\t<Columns>\n"
            '\t\t\t\t<Column name="Под" id="1">\n'
            "\t\t\t\t\t<Type><v8:Type>v8:ValueTable</v8:Type></Type>\n"
            "\t\t\t\t</Column>\n"
            "\t\t\t</Columns>\n"
            "\t\t</Attribute>\n"
            "\t</Attributes>\n"
            "\t<ChildItems/>\n"
            "</Form>\n"))
        run = self.run_tool({"attributes": [{"name": "Таблица.Под.Поле", "type": "string(5)"}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        text = self.form.read_text(encoding="utf-8-sig")
        self.assertIn('AdditionalColumns table="Таблица.Под"', text)
        self.assertIsNotNone(self._column(text, "Поле"))
        run = self.run_tool({"attributes": [{"set": "Таблица.Под.Поле", "title": "Заголовок"}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        self.assertIn("Заголовок", "".join(self._column(
            self.form.read_text(encoding="utf-8-sig"), "Поле").itertext()))

    def test_nested_column_path_needs_a_table_column(self) -> None:
        self.write_form(FORM_HEADER + (
            "\t<Attributes>\n"
            '\t\t<Attribute name="Таблица" id="1">\n'
            "\t\t\t<Type><v8:Type>v8:ValueTable</v8:Type></Type>\n"
            "\t\t\t<Columns>\n"
            '\t\t\t\t<Column name="Строка" id="1">\n'
            "\t\t\t\t\t<Type><v8:Type>xs:string</v8:Type></Type>\n"
            "\t\t\t\t</Column>\n"
            "\t\t\t</Columns>\n"
            "\t\t</Attribute>\n"
            "\t</Attributes>\n"
            "\t<ChildItems/>\n"
            "</Form>\n"))
        before = snapshot(self.work)
        run = self.run_tool({"attributes": [{"name": "Таблица.Строка.Поле", "type": "string(5)"}]})
        self.assertNotEqual(0, run.returncode)
        self.assertIn("не таблица значений", run.stderr)
        self.assertEqual(before, snapshot(self.work))

    @staticmethod
    def _column(text: str, name: str):
        root = etree.fromstring(text.encode("utf-8"))
        for node in root.iter():
            if isinstance(node.tag, str) and node.tag.rsplit("}", 1)[-1] == "Column" and node.get("name") == name:
                return node
        return None


DL_FORM = FORM_HEADER + (
    "\t<Attributes>\n"
    '\t\t<Attribute name="Список" id="1">\n'
    "\t\t\t<Type><v8:Type>cfg:DynamicList</v8:Type></Type>\n"
    '\t\t\t<Settings xsi:type="DynamicList">\n'
    "\t\t\t\t<ManualQuery>false</ManualQuery>\n\t\t\t\t<DynamicDataRead>true</DynamicDataRead>\n"
    "\t\t\t\t<MainTable>Catalog.Товары</MainTable>\n\t\t\t</Settings>\n"
    "\t\t</Attribute>\n"
    "\t</Attributes>\n"
    "\t<ChildItems/>\n"
    "</Form>\n"
)


class F2cTest(FormEditTestCase):
    """Dynamic-list settings, placement contract and tool invariants."""

    def write_section_form(self) -> None:
        self.write_form(SECTION_FORM)

    def test_dynamic_list_settings_change_only_given_parts(self) -> None:
        self.write_form(DL_FORM)
        run = self.run_tool({"attributes": [{"set": "Список",
                                            "settings": {"query": "ВЫБРАТЬ 1",
                                                         "dynamicDataRead": False}}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        text = self.form.read_text(encoding="utf-8-sig")
        settings = section_node(text, "Settings", None)
        self.assertIsNotNone(settings)
        values = {c.tag.rsplit("}", 1)[-1]: (c.text or "").strip() for c in settings}
        self.assertEqual("ВЫБРАТЬ 1", values.get("QueryText"))
        self.assertEqual("false", values.get("DynamicDataRead"))
        self.assertEqual("true", values.get("ManualQuery"))
        self.assertEqual("Catalog.Товары", values.get("MainTable"))

    def test_dynamic_list_settings_refuse_unknown_key_without_write(self) -> None:
        self.write_form(DL_FORM)
        before = snapshot(self.work)
        run = self.run_tool({"attributes": [{"set": "Список", "settings": {"bogus": 1}}]})
        self.assertNotEqual(0, run.returncode)
        self.assertIn("неизвестный ключ", run.stderr)
        self.assertEqual(before, snapshot(self.work))

    def test_settings_on_a_scalar_attribute_is_refused(self) -> None:
        self.write_section_form()
        before = snapshot(self.work)
        run = self.run_tool({"attributes": [{"set": "Сумма", "settings": {"mainTable": "X"}}]})
        self.assertNotEqual(0, run.returncode)
        self.assertIn("не динамический список", run.stderr)
        self.assertEqual(before, snapshot(self.work))

    def test_move_across_the_table_boundary_is_refused(self) -> None:
        self.write_form(FORM_HEADER + (
            "\t<ChildItems>\n"
            '\t\t<Table name="Таблица" id="1">\n\t\t\t<DataPath>Объект.Таблица</DataPath>\n'
            '\t\t\t<ChildItems>\n\t\t\t\t<InputField name="Внутри" id="2">\n'
            "\t\t\t\t\t<DataPath>Объект.Таблица.Внутри</DataPath>\n\t\t\t\t</InputField>\n"
            "\t\t\t</ChildItems>\n\t\t</Table>\n"
            '\t\t<InputField name="Снаружи" id="3">\n\t\t\t<DataPath>Объект.Поле</DataPath>\n'
            "\t\t</InputField>\n\t</ChildItems>\n</Form>\n"))
        before = snapshot(self.work)
        for definition in ({"elements": [{"move": "Внутри", "first": True}]},
                           {"elements": [{"move": "Снаружи", "into": "Таблица"}]}):
            run = self.run_tool(definition)
            self.assertNotEqual(0, run.returncode, f"move was not refused: {definition}")
            self.assertIn("таблиц", run.stderr)
            self.assertEqual(before, snapshot(self.work))

    def test_page_only_inside_pages(self) -> None:
        self.write_form(FORM_HEADER + (
            "\t<ChildItems>\n"
            '\t\t<UsualGroup name="Группа" id="1">\n\t\t\t<ChildItems/>\n\t\t</UsualGroup>\n'
            '\t\t<Pages name="Страницы" id="2">\n\t\t\t<ChildItems>\n'
            '\t\t\t\t<Page name="Страница" id="3">\n\t\t\t\t\t<ChildItems/>\n\t\t\t\t</Page>\n'
            "\t\t\t</ChildItems>\n\t\t</Pages>\n\t</ChildItems>\n</Form>\n"))
        before = snapshot(self.work)
        run = self.run_tool({"elements": [{"move": "Страница", "into": "Группа"}]})
        self.assertNotEqual(0, run.returncode)
        self.assertIn("только в группе страниц", run.stderr)
        self.assertEqual(before, snapshot(self.work))

    def test_tool_compiles_and_its_bridge_imports(self) -> None:
        import py_compile
        scripts = Path(__file__).resolve().parents[2] / "content" / "skills" / "1c-metadata-manage" / "tools"
        for name in ("1c-form-edit/scripts/form-edit.py", "1c-form-edit/scripts/_form_emit_bridge.py"):
            with self.subTest(name=name):
                py_compile.compile(str(scripts / name), cfile=str(self.work / "t.pyc"), doraise=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
