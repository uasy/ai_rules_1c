#!/usr/bin/env python3
"""F1.0/F1.1 parity + adapter-contract tests for the form-edit emitter bridge.

The editor must emit element subtrees byte-identically to the canonical compiler
(``form-compile.py``), because the bridge drives the compiler's own Python emitters.
Both runtimes are Python, so the parity is checked without a PowerShell host: the
same DSL is compiled by ``form-compile.py`` into a whole form and added by
``form-edit.py`` into a minimal form; the resulting element subtrees must match byte
for byte.

Adapter contract under test: compiler globals are snapshotted and restored, the
caller's definition is deep-copied, ids/names are seeded from the current Form.xml,
owner/prefix/version come from the form and its Configuration.xml, and an emitter
refusal happens before the form is written.

Run: python -B tools/tests/form-emit-bridge-parity.py
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from lxml import etree

ROOT = Path(__file__).resolve().parents[2]
COMPILE = ROOT / "content/skills/1c-metadata-manage/tools/1c-form-compile/scripts/form-compile.py"
EDIT = ROOT / "content/skills/1c-metadata-manage/tools/1c-form-edit/scripts/form-edit.py"
BRIDGE_DIR = EDIT.parent
sys.path.insert(0, str(BRIDGE_DIR))
import _form_emit_bridge  # noqa: E402

NS_BASE = (
    'xmlns="http://v8.1c.ru/8.3/xcf/logform"'
    ' xmlns:app="http://v8.1c.ru/8.2/managed-application/core"'
    ' xmlns:cfg="http://v8.1c.ru/8.1/data/enterprise/current-config"'
    ' xmlns:dcscor="http://v8.1c.ru/8.1/data-composition-system/core"'
    ' xmlns:dcssch="http://v8.1c.ru/8.1/data-composition-system/schema"'
    ' xmlns:dcsset="http://v8.1c.ru/8.1/data-composition-system/settings"'
    ' xmlns:ent="http://v8.1c.ru/8.1/data/enterprise"'
    ' xmlns:lf="http://v8.1c.ru/8.2/managed-application/logform"'
    ' xmlns:style="http://v8.1c.ru/8.1/data/ui/style"'
    ' xmlns:sys="http://v8.1c.ru/8.1/data/ui/fonts/system"'
    ' xmlns:v8="http://v8.1c.ru/8.1/data/core"'
    ' xmlns:v8ui="http://v8.1c.ru/8.1/data/ui"'
    ' xmlns:web="http://v8.1c.ru/8.1/data/ui/colors/web"'
    ' xmlns:win="http://v8.1c.ru/8.1/data/ui/colors/windows"'
    ' xmlns:xr="http://v8.1c.ru/8.3/xcf/readable"'
    ' xmlns:xs="http://www.w3.org/2001/XMLSchema"'
    ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
)


def ns_decl(version: str) -> str:
    """The compiler's own header declaration order (2.21 inserts `pal` before style)."""
    if version == "2.21":
        return NS_BASE.replace(
            ' xmlns:style=',
            ' xmlns:pal="http://v8.1c.ru/8.1/data/ui/colors/palette" xmlns:style=')
    return NS_BASE


FORM_BODY = '\t<ChildItems/>\n\t<Attributes/>\n'


def form_xml(version: str, body: str = FORM_BODY) -> str:
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<Form {ns_decl(version)} version="{version}">\n{body}</Form>\n')


def config_xml(version: str, prefix: str = "") -> str:
    pref = f"<NamePrefix>{prefix}</NamePrefix>" if prefix else ""
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" '
            f'version="{version}">\n'
            f'\t<Configuration uuid="11111111-1111-1111-1111-111111111111">'
            f'<Name>Test</Name>{pref}</Configuration>\n'
            '</MetaDataObject>\n')


def subtree(path: Path, name: str, strip_ids: bool = False) -> bytes:
    root = etree.parse(str(path)).getroot()
    etree.cleanup_namespaces(root)
    matches = [el for el in root.iter()
               if isinstance(el.tag, str) and el.get("name") == name]
    if len(matches) != 1:
        raise AssertionError(f"expected one element named {name!r} in {path}, found {len(matches)}")
    node = matches[0]
    data = etree.tostring(node, with_tail=False)
    if strip_ids:
        import re as _re
        data = _re.sub(rb'\s*id="-?\d+"', b"", data)
    return data


class ParityTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="emit-parity-")
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # --- helpers -----------------------------------------------------------
    def case(self, name: str, version: str = "2.20", prefix: str = "") -> Path:
        case = self.tmp / name
        (case / "out").mkdir(parents=True)
        (case / "Configuration.xml").write_text(config_xml(version, prefix), encoding="utf-8")
        return case

    def compile_oracle(self, case: Path, definition: dict) -> tuple[Path, subprocess.CompletedProcess[str]]:
        definition_path = case / "oracle.json"
        definition_path.write_text(json.dumps(definition, ensure_ascii=False), encoding="utf-8")
        out = case / "out" / "Form.xml"
        run = subprocess.run(
            [sys.executable, "-B", str(COMPILE), "-JsonPath", str(definition_path),
             "-OutputPath", str(out)],
            cwd=case, capture_output=True, text=True, encoding="utf-8", errors="replace")
        return out, run

    def edit(self, case: Path, definition: dict, version: str = "2.20",
             body: str = FORM_BODY) -> tuple[Path, subprocess.CompletedProcess[str]]:
        form = case / "In.xml"
        form.write_text(form_xml(version, body), encoding="utf-8")
        definition_path = case / "edit.json"
        definition_path.write_text(json.dumps(definition, ensure_ascii=False), encoding="utf-8")
        run = subprocess.run(
            [sys.executable, "-B", str(EDIT), "-FormPath", str(form),
             "-JsonPath", str(definition_path)],
            cwd=case, capture_output=True, text=True, encoding="utf-8", errors="replace")
        return form, run

    def assert_parity(self, case: Path, definition: dict, names: list[str],
                      version: str = "2.20", body: str = FORM_BODY,
                      strip_ids: bool = False) -> None:
        oracle, compiled = self.compile_oracle(case, definition)
        self.assertEqual(0, compiled.returncode,
                         f"oracle compile failed: {compiled.stdout[-400:]}{compiled.stderr[-400:]}")
        form, edited = self.edit(case, definition, version, body)
        self.assertEqual(0, edited.returncode,
                         f"form-edit failed: {edited.stdout[-400:]}{edited.stderr[-400:]}")
        for name in names:
            self.assertEqual(subtree(oracle, name, strip_ids), subtree(form, name, strip_ids),
                             f"subtree '{name}' differs from the compiler output")

    # --- element parity ----------------------------------------------------
    def test_input_field_with_events(self) -> None:
        case = self.case("input")
        self.assert_parity(case, {"elements": [{
            "input": "Поле", "path": "Объект.Поле",
            "title": "Поле", "tooltip": "Подсказка",
            "events": {"OnChange": "ПолеПриИзменении"}}]}, ["Поле"])

    def test_group_with_children(self) -> None:
        case = self.case("group")
        self.assert_parity(case, {"elements": [{
            "group": "alwaysHorizontal", "name": "Группа",
            "children": [{"input": "Поле", "path": "Объект.Поле"}]}]},
            ["Группа", "Поле"])

    def test_table(self) -> None:
        case = self.case("table")
        self.assert_parity(case, {"elements": [{
            "table": "Товары", "path": "Объект.Товары", "representation": "List"}]},
            ["Товары"])

    def test_button(self) -> None:
        case = self.case("button")
        self.assert_parity(case, {"elements": [{
            "button": "Кнопка", "command": "Печать", "title": "Печать"}]},
            ["Кнопка"])

    def test_check_and_radio(self) -> None:
        case = self.case("check-radio")
        self.assert_parity(case, {"elements": [
            {"check": "Флаг", "path": "Объект.Флаг"},
            {"radio": "Выбор", "path": "Объект.Выбор"}]}, ["Флаг", "Выбор"])

    def test_label_and_picture(self) -> None:
        case = self.case("label-picture")
        self.assert_parity(case, {"elements": [
            {"label": "Надпись", "title": "Текст"},
            {"picture": "Картинка", "src": "CommonPicture.P"}]}, ["Надпись", "Картинка"])

    def test_calendar_and_popup(self) -> None:
        case = self.case("calendar-popup")
        self.assert_parity(case, {"elements": [
            {"calendar": "Дата", "path": "Объект.Дата"},
            {"popup": "Меню", "title": "Меню"}]}, ["Дата", "Меню"])

    def test_label_field_and_picture_field(self) -> None:
        case = self.case("label-field-pic-field")
        self.assert_parity(case, {"elements": [
            {"labelField": "ПолеНадпись", "path": "Объект.Поле"},
            {"picField": "ПолеКартинка", "path": "Объект.Картинка"}]},
            ["ПолеНадпись", "ПолеКартинка"])

    def test_command_bar_element(self) -> None:
        case = self.case("cmdbar")
        self.assert_parity(case, {"elements": [{"cmdBar": "Панель"}]}, ["Панель"])

    def test_pages_and_page(self) -> None:
        case = self.case("pages")
        self.assert_parity(case, {"elements": [{
            "pages": "Страницы",
            "children": [{"page": "Страница1",
                          "children": [{"input": "Поле", "path": "Объект.Поле"}]}]}]},
            ["Страницы", "Страница1", "Поле"])

    def test_85_format(self) -> None:
        case = self.case("format85", version="2.21")
        self.assert_parity(case, {"elements": [{
            "input": "Поле", "path": "Объект.Поле",
            "events": {"OnChange": "ПолеПриИзменении"}}]}, ["Поле"], version="2.21")

    def test_extension_prefix_and_call_type(self) -> None:
        # `callType` exists only in an extension form, and an extension floors element ids to
        # 1000000 — the compiler forks the same pool, so the ids legitimately differ from an
        # oracle built from scratch; the rest of the subtree must match.
        case = self.case("extension", prefix="Расш1_")
        extension_body = (FORM_BODY +
                          '\t<BaseForm>\n\t\t<Form uuid="11111111-2222-3333-4444-555555555555"/>\n'
                          '\t</BaseForm>\n')
        self.assert_parity(case, {"elements": [{
            "input": "Поле", "path": "Объект.Поле",
            "events": {"OnChange": {"handler": "Расш1_ПолеПриИзменении", "callType": "After"}}}]},
            ["Поле"], body=extension_body, strip_ids=True)

    def test_existing_ids_are_seeded_from_the_form(self) -> None:
        case = self.case("existing-ids")
        body = (
            '\t<ChildItems>\n'
            '\t\t<InputField name="Старое" id="7">\n'
            '\t\t\t<DataPath>Объект.Старое</DataPath>\n'
            '\t\t</InputField>\n'
            '\t</ChildItems>\n'
        )
        form, run = self.edit(case, {"elements": [
            {"input": "Новое", "path": "Объект.Новое"}]}, body=body)
        self.assertEqual(0, run.returncode, run.stderr[-400:])
        root = etree.parse(str(form)).getroot()
        old = [el for el in root.iter() if el.get("name") == "Старое"][0]
        new = [el for el in root.iter() if el.get("name") == "Новое"][0]
        self.assertEqual("7", old.get("id"))
        self.assertEqual("8", new.get("id"), "the new element must continue the form's id pool")

    # --- unknown events: compiler reaction before the write ----------------
    def test_unknown_event_is_refused_on_83_and_warned_on_85(self) -> None:
        definition = {"elements": [{
            "input": "Поле", "path": "Объект.Поле",
            "events": {"NoSuchEvent": "Обработчик"}}]}
        case83 = self.case("unknown-83")
        form83, run83 = self.edit(case83, definition)
        self.assertNotEqual(0, run83.returncode, "8.3 must refuse an unknown event")
        self.assertEqual(form_xml("2.20"), form83.read_text(encoding="utf-8"),
                         "a refused run must not write the form")

        case85 = self.case("unknown-85", version="2.21")
        oracle, compiled = self.compile_oracle(case85, definition)
        self.assertEqual(0, compiled.returncode, compiled.stderr[-400:])
        self.assertIn("Unknown events", compiled.stdout + compiled.stderr)
        form85, run85 = self.edit(case85, definition, version="2.21")
        self.assertEqual(0, run85.returncode, run85.stderr[-400:])
        self.assertIn("Unknown events", run85.stdout + run85.stderr)
        self.assertEqual(subtree(oracle, "Поле"), subtree(form85, "Поле"))

    # --- adapter contract: deepcopy, state restore, refusal before write ---
    def test_definition_is_not_mutated_by_the_emitters(self) -> None:
        element = {"input": "Поле", "path": "Объект.Поле", "Заголовок": "Поле"}
        before = copy.deepcopy(element)
        _form_emit_bridge.emit_elements(
            [element], "\t\t", next_id=1, existing_names=set(), version="2.20",
            definition={"elements": [element]})
        self.assertEqual(before, element,
                         "the emitter's synonym normalization leaked into the caller's definition")
        self.assertIn("Заголовок", element)

    def test_compiler_globals_are_restored(self) -> None:
        module = _form_emit_bridge.emitters()
        attrs = ("_next_id", "_seen_element_names", "_format_version", "_form_owner",
                 "_ext_name_prefix", "_defn", "_unknown_events", "_handler_bindings",
                 "_handler_table", "_current_table_name")
        before = {name: copy.deepcopy(getattr(module, name)) for name in attrs}
        lines, next_id = _form_emit_bridge.emit_elements(
            [{"input": "Поле", "path": "Объект.Поле"}], "\t\t", next_id=5,
            existing_names={"Старое"}, version="2.20",
            form_owner="Document", ext_prefix="Расш1_",
            definition={"elements": []})
        self.assertTrue(lines)
        self.assertEqual(8, next_id, "the element and its two companions consume three ids")
        self.assertEqual(before, {name: getattr(module, name) for name in attrs})

    def test_emitter_refusal_writes_nothing(self) -> None:
        case = self.case("refusal")
        form = case / "In.xml"
        form.write_text(form_xml("2.20"), encoding="utf-8")
        definition_path = case / "edit.json"
        definition_path.write_text(json.dumps(
            {"elements": [{"input": "Поле", "path": "Объект.Поле",
                           "events": {"NoSuchEvent": "Обработчик"}}]}, ensure_ascii=False),
            encoding="utf-8")
        run = subprocess.run(
            [sys.executable, "-B", str(EDIT), "-FormPath", str(form),
             "-JsonPath", str(definition_path)],
            cwd=case, capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertNotEqual(0, run.returncode)
        self.assertIn("form-compile emitters", run.stderr)
        self.assertEqual(form_xml("2.20"), form.read_text(encoding="utf-8"),
                         "a refused emitter run must not write the form")



def canonical(node):
    """Structure of an element, ignoring namespace declarations and indentation."""
    return (etree.QName(node).localname,
            sorted(node.attrib.items()),
            (node.text or "").strip() if len(node) == 0 else "",
            [canonical(child) for child in node if isinstance(child.tag, str)])


class SectionProbeParityTest(unittest.TestCase):
    """The section probes pass the same normalization scope as the whole-form compile."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="section-parity-")
        self.tmp = Path(self._tmp.name)
        (self.tmp / "out").mkdir()
        (self.tmp / "Configuration.xml").write_text(config_xml("2.20"), encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def oracle(self, kind: str, spec: dict, tag: str):
        definition = {kind: [spec]}
        (self.tmp / "def.json").write_text(json.dumps(definition, ensure_ascii=False), encoding="utf-8")
        out = self.tmp / "out" / "Form.xml"
        run = subprocess.run(
            [sys.executable, "-B", str(COMPILE), "-JsonPath", str(self.tmp / "def.json"),
             "-OutputPath", str(out)],
            cwd=self.tmp, capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(0, run.returncode, run.stdout[-400:] + run.stderr[-400:])
        root = etree.parse(str(out)).getroot()
        nodes = [n for n in root.iter()
                 if isinstance(n.tag, str) and etree.QName(n).localname == tag]
        self.assertEqual(1, len(nodes))
        return nodes[0]

    def check(self, kind: str, tag: str, spec: dict) -> None:
        compiled = self.oracle(kind, spec, tag)
        probe = _form_emit_bridge.section_probe(kind, spec)
        self.assertEqual(canonical(compiled), canonical(probe),
                         f"{kind}: the probe differs from the compiler output")

    def test_attribute_probe_matches_compile(self) -> None:
        self.check("attributes", "Attribute",
                   {"name": "Сумма", "title": "", "type": "decimal(10,2)",
                    "fillCheck": "DontCheck"})

    def test_command_probe_matches_compile_and_enum_scope(self) -> None:
        # PictureAndText is a *button* spelling; for a command the compiler
        # normalizes it to TextPicture. The probe must see the same scope.
        self.check("commands", "Command",
                   {"name": "Печать", "title": "Печать", "action": "ПечатьОбработка",
                    "representation": "PictureAndText"})

    def test_parameter_probe_matches_compile(self) -> None:
        self.check("parameters", "Parameter", {"name": "Пар", "type": "string(10)"})

    def test_invalid_spec_is_a_clean_emitter_error(self) -> None:
        for kind, spec in (("attributes", {"name": "Сумма", "title": "", "type": "decimal("}),
                           ("commands", {"name": "Печать", "representation": "Bogus"})):
            with self.subTest(kind=kind):
                with self.assertRaises(_form_emit_bridge.FormEmitterError):
                    _form_emit_bridge.section_probe(kind, spec)



if __name__ == "__main__":
    unittest.main(verbosity=2)
