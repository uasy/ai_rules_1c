#!/usr/bin/env python3
"""Focused regression: form-edit events, handler stubs and Module.bsl rewriting (F3).

The suite checks the canonical v1.60 contract of `form-edit.ps1`:
  * the BSL scanner keeps string literals and comments out of the rewrite;
  * `on` / `handlers` / `events` bind, replace and unbind handlers, form-level `events` too;
  * unknown events are refused on 8.3 and warned on 8.5 before anything is written;
  * stubs go to the right module region, existing procedures are not duplicated;
  * `renameInModule` rewrites code only, warning about collisions and no-context methods;
  * EOL, BOM and the trailing-newline count of the module are preserved;
  * Form.xml and Module.bsl change together: a failed run leaves both untouched.

Run: python3 -m unittest tools/tests/form-edit-events-module-python-regression.py
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lxml import etree

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "content/skills/1c-metadata-manage/tools/1c-form-edit/scripts"
FORM_EDIT = SCRIPTS / "form-edit.py"
sys.path.insert(0, str(SCRIPTS))

import _form_bsl  # noqa: E402


def form_xml(version="2.16", extra=""):
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Form xmlns="http://v8.1c.ru/8.3/xcf/logform"'
        ' xmlns:v8="http://v8.1c.ru/8.1/data/core"'
        ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
        ' xmlns:xs="http://www.w3.org/2001/XMLSchema"'
        f' version="{version}">\n'
        '\t<ChildItems>\n'
        + extra +
        '\t</ChildItems>\n'
        '</Form>\n'
    )


def input_field(name="Поле", data_path="Объект.Поле", ident="1", attrs=""):
    return (f'\t\t<InputField name="{name}" id="{ident}"{attrs}>\n'
            f'\t\t\t<DataPath>{data_path}</DataPath>\n'
            f'\t\t</InputField>\n')


class Snapshot(object):
    def __init__(self, root):
        self.root = Path(root)

    def files(self):
        out = {}
        for path in sorted(self.root.rglob("*")):
            if path.is_file() and path.name != "definition.json":
                out[str(path.relative_to(self.root))] = path.read_bytes()
        return out


class EventsModuleTest(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory(prefix="form-edit-f3-")
        self.work = Path(self._dir.name)
        self.ext = self.work / "Ext"
        (self.ext / "Form").mkdir(parents=True)
        self.form = self.ext / "Form.xml"
        self.module = self.ext / "Form" / "Module.bsl"

    def tearDown(self):
        self._dir.cleanup()

    # --- helpers ---------------------------------------------------------
    def write_form(self, version="2.16", fields=None, attributes=""):
        text = form_xml(version, fields if fields is not None else input_field())
        if attributes:
            text = text.replace("\t<ChildItems>\n",
                                "\t<Attributes>\n" + attributes + "\t</Attributes>\n\t<ChildItems>\n", 1)
        self.form.write_text(text, encoding="utf-8")

    def write_module(self, text, bom=True, eol="\n"):
        payload = text.replace("\n", eol).encode("utf-8")
        self.module.write_bytes((b"\xef\xbb\xbf" if bom else b"") + payload)

    def run_tool(self, definition, form=None):
        json_path = self.work / "definition.json"
        json_path.write_text(json.dumps(definition, ensure_ascii=False), encoding="utf-8")
        return subprocess.run(
            [sys.executable, "-B", str(FORM_EDIT),
             "-FormPath", str(form or self.form), "-JsonPath", str(json_path)],
            cwd=self.work, capture_output=True, text=True, encoding="utf-8", errors="replace")

    def events_of(self, path=None):
        root = etree.parse(str(path or self.form)).getroot()
        ns = {"f": "http://v8.1c.ru/8.3/xcf/logform"}
        out = []
        for node in root.iter():
            if isinstance(node.tag, str) and node.tag.endswith("}Events"):
                owner = node.getparent()
                out.append((owner.get("name"), owner.tag.rsplit("}", 1)[-1],
                            [(e.get("name"), e.get("callType"), (e.text or "").strip())
                             for e in node.findall("f:Event", ns)]))
        return out

    # --- scanner ---------------------------------------------------------
    def test_scanner_masks_literals_and_comments(self):
        text = 'Процедура А()\n\tХ = "Сумма // не комментарий"; // Сумма в комментарии\n\tСумма = 1;\nКонецПроцедуры\n'
        scan = _form_bsl.scan(text)
        self.assertNotIn("Сумма", scan.mask[1])
        self.assertIn("Сумма", scan.mask[2])
        self.assertEqual(["Сумма // не комментарий"],
                         [s["text"] for s in scan.literals if "Сумма" in s["text"]])
        spans = _form_bsl.find_spans(scan, "Сумма", "attribute")
        self.assertEqual([(s["line"], s["col"]) for s in spans], [(3, 1)])

    def test_scanner_multiline_literal(self):
        text = 'А = "первая\n|вторая Сумма";\nСумма = 2;\n'
        scan = _form_bsl.scan(text)
        self.assertIn("вторая Сумма", scan.literals[0]["text"])
        self.assertEqual(1, len(_form_bsl.find_spans(scan, "Сумма", "attribute")))

    def test_outline_finds_procedures_and_regions(self):
        text = "#Область ОбработчикиСобытийФормы\n\nПроцедура А()\nКонецПроцедуры\n\n#КонецОбласти\n"
        scan = _form_bsl.scan(text)
        outline = _form_bsl.outline(scan.mask)
        self.assertEqual(["А"], [p["name"] for p in outline["procs"]])
        self.assertEqual("ОбработчикиСобытийФормы", outline["regions"][0]["name"])

    # --- element and form events ----------------------------------------
    def test_element_events_bind_replace_and_unbind(self):
        self.write_form()
        self.write_module("Процедура Старая()\nКонецПроцедуры\n")
        run = self.run_tool({"elements": [{"set": "Поле", "events": {"OnChange": "ПолеПриИзменении"}}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        event = self.events_of()[0]
        self.assertEqual("Поле", event[0])
        self.assertEqual([("OnChange", None, "ПолеПриИзменении")], event[2])
        self.assertIn("Процедура ПолеПриИзменении(Элемент)", self.module.read_text(encoding="utf-8-sig"))

        run = self.run_tool({"elements": [{"set": "Поле", "events": {"OnChange": "Другой"}}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        self.assertEqual([("OnChange", None, "Другой")], self.events_of()[0][2])
        self.assertIn("Процедура Другой(Элемент)", self.module.read_text(encoding="utf-8-sig"))

        run = self.run_tool({"elements": [{"set": "Поле", "events": {"OnChange": None}}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        self.assertEqual([], self.events_of())

    def test_form_events_and_convention_name(self):
        self.write_form()
        self.write_module("#Область ОбработчикиСобытийФормы\n\n#КонецОбласти\n")
        run = self.run_tool({"events": ["OnOpen"]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        self.assertEqual(("Форма", "Form", [("OnOpen", None, "ПриОткрытии")])[2],
                         self.events_of()[0][2])
        text = self.module.read_text(encoding="utf-8-sig")
        self.assertIn("#Область ОбработчикиСобытийФормы", text)
        self.assertIn("Процедура ПриОткрытии(Отказ)", text)

    def test_unknown_event_is_an_error_on_83_and_a_warning_on_85(self):
        self.write_form(version="2.16")
        before = Snapshot(self.work).files()
        run = self.run_tool({"elements": [{"set": "Поле", "events": {"onchange": "Х"}}]})
        self.assertNotEqual(0, run.returncode)
        self.assertIn("не имя события", run.stderr)
        self.assertEqual(before, Snapshot(self.work).files())

        run = self.run_tool({"elements": [{"set": "Поле", "events": {"OnChangeTypo": "Х"}}]})
        self.assertNotEqual(0, run.returncode)
        self.assertIn("неизвестные события", run.stderr)
        self.assertEqual(before, Snapshot(self.work).files())

        self.write_form(version="2.21")
        run = self.run_tool({"elements": [{"set": "Поле", "events": {"OnChangeTypo": "Х"}}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        self.assertIn("[WARN]", run.stderr)
        self.assertEqual([("OnChangeTypo", None, "Х")], self.events_of()[0][2])

    def test_call_type_is_validated(self):
        self.write_form()
        before = Snapshot(self.work).files()
        run = self.run_tool({"elements": [{"set": "Поле",
                                          "events": {"OnChange": {"handler": "Х", "callType": "Nope"}}}]})
        self.assertNotEqual(0, run.returncode)
        self.assertIn("callType", run.stderr)
        self.assertEqual(before, Snapshot(self.work).files())

    # --- module stubs ----------------------------------------------------
    def test_stub_goes_into_the_matching_region(self):
        self.write_form()
        self.write_module("#Область ОбработчикиСобытийФормы\n\n#КонецОбласти\n\n"
                          "#Область СлужебныеПроцедурыИФункции\n\n#КонецОбласти\n")
        run = self.run_tool({"events": ["OnOpen"]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        text = self.module.read_text(encoding="utf-8-sig")
        form_region = text.split("#Область ОбработчикиСобытийФормы")[1].split("#КонецОбласти")[0]
        self.assertIn("Процедура ПриОткрытии(Отказ)", form_region)
        self.assertEqual(1, text.count("Процедура ПриОткрытии"))

    def test_existing_handler_is_not_duplicated(self):
        self.write_form()
        self.write_module("Процедура ПриОткрытии(Отказ)\nКонецПроцедуры\n")
        run = self.run_tool({"events": ["OnOpen"]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        self.assertEqual(1, self.module.read_text(encoding="utf-8-sig").count("Процедура ПриОткрытии"))
        self.assertIn("уже есть", run.stdout)

    def test_module_is_created_from_the_template_in_the_ext_layout(self):
        self.write_form()
        run = self.run_tool({"events": ["OnOpen"]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        self.assertIn("модуль создан", run.stdout)
        raw = self.module.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        text = raw[3:].decode("utf-8")
        self.assertIn("#Область ОбработчикиСобытийФормы", text)
        self.assertIn("Процедура ПриОткрытии(Отказ)", text)
        self.assertEqual([("OnOpen", None, "ПриОткрытии")], self.events_of()[0][2])

    def test_missing_module_outside_the_ext_layout_is_warned(self):
        plain = self.work / "Plain" / "Form.xml"
        plain.parent.mkdir()
        plain.write_text(form_xml("2.16", input_field()), encoding="utf-8")
        run = self.run_tool({"events": ["OnOpen"]}, form=plain)
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        self.assertIn("модуль формы не найден", run.stdout)
        self.assertFalse((plain.parent / "Form" / "Module.bsl").exists())

    def test_module_eol_bom_and_trailing_newline_are_preserved(self):
        self.write_form()
        for bom, eol, tail, label in ((True, "\r\n", 0, "bom-crlf-no-tail"),
                                      (False, "\n", 2, "no-bom-lf-two-tails")):
            with self.subTest(label=label):
                self.write_module("Процедура А()\nКонецПроцедуры" + tail * "\n", bom=bom, eol=eol)
                run = self.run_tool({"events": ["OnOpen"]})
                self.assertEqual(0, run.returncode, run.stderr[-600:])
                raw = self.module.read_bytes()
                self.assertEqual(bom, raw.startswith(b"\xef\xbb\xbf"))
                if eol == "\r\n":
                    self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
                else:
                    self.assertNotIn(b"\r\n", raw)
                self.assertEqual(tail, len(raw) - len(raw.rstrip(b"\n" if eol == "\n" else b"\r\n")))

    # --- renameInModule --------------------------------------------------
    def test_rename_in_module_rewrites_code_only(self):
        self.write_form(attributes='\t\t<Attribute name="Сумма" id="7">\n'
                                    '\t\t\t<Type><v8:Type>xs:string</v8:Type></Type>\n'
                                    '\t\t</Attribute>\n', fields=input_field(data_path="Сумма"))
        self.write_module("Процедура А()\n\tСумма = 1;\n\tХ = \"Сумма\"; // Сумма\n"
                          "\tЭтаФорма.Сумма = 2;\nКонецПроцедуры\n")
        run = self.run_tool({"attributes": [{"rename": "Сумма", "to": "Итог",
                                            "renameInModule": True}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        text = self.module.read_text(encoding="utf-8-sig")
        self.assertIn("\tИтог = 1;", text)
        self.assertIn("\tХ = \"Сумма\"; // Сумма", text)
        self.assertIn("ЭтаФорма.Итог = 2;", text)

    def test_rename_without_the_flag_only_warns(self):
        self.write_form(attributes='\t\t<Attribute name="Сумма" id="7">\n'
                                    '\t\t\t<Type><v8:Type>xs:string</v8:Type></Type>\n'
                                    '\t\t</Attribute>\n', fields=input_field(data_path="Сумма"))
        self.write_module("Процедура А()\n\tСумма = 1;\nКонецПроцедуры\n")
        before = self.module.read_bytes()
        run = self.run_tool({"attributes": [{"rename": "Сумма", "to": "Итог"}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        self.assertEqual(before, self.module.read_bytes())
        self.assertIn("renameInModule", run.stdout)

    def test_rename_reports_a_module_variable_collision(self):
        self.write_form(attributes='\t\t<Attribute name="Сумма" id="7">\n'
                                    '\t\t\t<Type><v8:Type>xs:string</v8:Type></Type>\n'
                                    '\t\t</Attribute>\n', fields=input_field(data_path="Сумма"))
        self.write_module("Перем Итог;\n\nПроцедура А()\n\tСумма = 1;\nКонецПроцедуры\n")
        run = self.run_tool({"attributes": [{"rename": "Сумма", "to": "Итог",
                                            "renameInModule": True}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        self.assertIn("не скомпилируется", run.stdout)

    def test_rename_skips_a_no_context_method(self):
        self.write_form(attributes='\t\t<Attribute name="Сумма" id="7">\n'
                                    '\t\t\t<Type><v8:Type>xs:string</v8:Type></Type>\n'
                                    '\t\t</Attribute>\n', fields=input_field(data_path="Сумма"))
        self.write_module("&НаСервереБезКонтекста\nПроцедура А()\n\tСумма = 1;\nКонецПроцедуры\n")
        run = self.run_tool({"attributes": [{"rename": "Сумма", "to": "Итог",
                                            "renameInModule": True}]})
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        self.assertIn("Сумма = 1;", self.module.read_text(encoding="utf-8-sig"))

    # --- multi-file atomicity -------------------------------------------
    def test_invalid_xml_leaves_the_module_untouched(self):
        self.write_form()
        self.write_module("Процедура А()\nКонецПроцедуры\n")
        before = Snapshot(self.work).files()
        self.form.write_text("<Form><broken>", encoding="utf-8")
        broken = Snapshot(self.work).files()
        run = self.run_tool({"events": ["OnOpen"]})
        self.assertNotEqual(0, run.returncode)
        self.assertEqual(broken, Snapshot(self.work).files())
        self.assertNotEqual(before, broken)

    def test_unknown_event_leaves_both_files_untouched(self):
        self.write_form()
        self.write_module("Процедура А()\nКонецПроцедуры\n")
        before = Snapshot(self.work).files()
        run = self.run_tool({"events": ["OnOpen"], "elements": [
            {"set": "Поле", "events": {"Bogus": "Х"}}]})
        self.assertNotEqual(0, run.returncode)
        self.assertEqual(before, Snapshot(self.work).files())

    def test_failed_module_write_restores_the_form(self):
        self.write_form()
        self.write_module("Процедура А()\nКонецПроцедуры\n")
        before = Snapshot(self.work).files()
        # Make the module write fail after the form has been written: replace the module
        # with a directory, so the second write cannot succeed.
        self.module.unlink()
        self.module.mkdir()
        run = self.run_tool({"events": ["OnOpen"]})
        self.assertNotEqual(0, run.returncode)
        form_now = self.form.read_bytes()
        self.assertEqual(before["Ext/Form.xml"], form_now,
                         "the form must be restored when the module write fails")


class WriteTransactionTest(unittest.TestCase):
    """The bounded write phase on its own: staging, confinement and rollback."""

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory(prefix="form-tx-")
        self.base = Path(self._dir.name)
        (self.base / "Form").mkdir()
        self.form = self.base / "Form.xml"
        self.module = self.base / "Form" / "Module.bsl"
        self.form.write_bytes(b"\xef\xbb\xbfform")
        self.module.write_bytes(b"\xef\xbb\xbfmodule")

    def tearDown(self):
        self._dir.cleanup()

    def test_commit_writes_both_files(self):
        import _form_write_tx
        _form_write_tx.commit(str(self.base), [(str(self.form), b"F"), (str(self.module), b"M")])
        self.assertEqual(b"F", self.form.read_bytes())
        self.assertEqual(b"M", self.module.read_bytes())
        self.assertEqual([], [p.name for p in self.base.rglob(".form-edit-*")])

    def test_symlinked_target_is_refused(self):
        import _form_write_tx
        outside = Path(tempfile.mkdtemp(prefix="form-outside-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(outside, ignore_errors=True))
        target = outside / "Module.bsl"
        target.write_bytes(b"outside")
        self.module.unlink()
        os.symlink(target, self.module)
        with self.assertRaises(_form_write_tx.WriteError) as caught:
            _form_write_tx.commit(str(self.base), [(str(self.form), b"F"), (str(self.module), b"M")])
        details = " ".join(caught.exception.details)
        self.assertTrue("символическая ссылка" in details or "вне каталога формы" in details,
                        details)
        self.assertEqual(b"\xef\xbb\xbfform", self.form.read_bytes())
        self.assertEqual(b"outside", target.read_bytes())

    def test_symlinked_target_inside_the_form_is_refused(self):
        import _form_write_tx
        alias_source = self.base / "Form" / "Real.bsl"
        alias_source.write_bytes(b"real")
        self.module.unlink()
        os.symlink(alias_source, self.module)
        with self.assertRaises(_form_write_tx.WriteError) as caught:
            _form_write_tx.commit(str(self.base), [(str(self.module), b"M")])
        self.assertIn("символическая ссылка", " ".join(caught.exception.details))
        self.assertEqual(b"real", alias_source.read_bytes())

    def test_hard_linked_target_is_refused(self):
        import _form_write_tx
        alias = self.base / "Form" / "alias.bsl"
        os.link(self.module, alias)
        with self.assertRaises(_form_write_tx.WriteError) as caught:
            _form_write_tx.commit(str(self.base), [(str(self.module), b"M")])
        self.assertIn("жёсткая ссылка", " ".join(caught.exception.details))

    def test_read_error_aborts_before_any_write(self):
        import _form_write_tx
        import builtins
        real_open = builtins.open

        def failing_open(path, *args, **kwargs):
            if str(path) == str(self.module):
                raise PermissionError(13, "Permission denied")
            return real_open(path, *args, **kwargs)

        builtins.open = failing_open
        try:
            with self.assertRaises(_form_write_tx.WriteError) as caught:
                _form_write_tx.commit(str(self.base), [(str(self.form), b"F"),
                                                       (str(self.module), b"M")])
        finally:
            builtins.open = real_open
        self.assertIn("не удалось прочитать", str(caught.exception))
        self.assertEqual([], caught.exception.recoveries)
        self.assertEqual(b"\xef\xbb\xbfform", self.form.read_bytes())
        self.assertEqual(b"\xef\xbb\xbfmodule", self.module.read_bytes())

    def test_failed_second_replace_restores_the_first(self):
        import _form_write_tx
        real_replace = os.replace

        def failing_replace(src, dst):
            if str(dst) == str(self.module):
                raise OSError(5, "Input/output error")
            return real_replace(src, dst)

        os.replace = failing_replace
        try:
            with self.assertRaises(_form_write_tx.WriteError) as caught:
                _form_write_tx.commit(str(self.base), [(str(self.form), b"F"),
                                                       (str(self.module), b"M")])
        finally:
            os.replace = real_replace
        self.assertIn("изменения отменены", str(caught.exception))
        self.assertEqual(b"\xef\xbb\xbfform", self.form.read_bytes())
        self.assertEqual(b"\xef\xbb\xbfmodule", self.module.read_bytes())

    def test_failed_restore_keeps_the_staged_original(self):
        """A failed restore must never delete the staged original: it becomes the recovery file."""
        import _form_write_tx
        real_replace = os.replace
        calls = {"n": 0}

        def failing_replace(src, dst):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError(5, "Input/output error")   # the module payload
            if calls["n"] == 3:
                raise OSError(5, "Input/output error")   # the restore of the form
            return real_replace(src, dst)

        os.replace = failing_replace
        try:
            with self.assertRaises(_form_write_tx.WriteError) as caught:
                _form_write_tx.commit(str(self.base), [(str(self.form), b"F"),
                                                       (str(self.module), b"M")])
        finally:
            os.replace = real_replace
        self.assertTrue(caught.exception.recoveries)
        path, artifact = caught.exception.recoveries[0]
        self.assertEqual(str(self.form), path)
        self.assertTrue(Path(artifact).is_file(), artifact)
        self.assertEqual(b"\xef\xbb\xbfform", Path(artifact).read_bytes(),
                         "the recovery file must hold the original bytes")
        # the staged backup was renamed, not copied-and-deleted: no leftovers
        self.assertEqual([], [p.name for p in self.base.rglob(".form-edit-*")])

    def test_failed_restore_without_rename_keeps_the_backup_path(self):
        """Even when the backup cannot be renamed, its path is reported and it is not deleted."""
        import _form_write_tx
        real_replace = os.replace
        calls = {"n": 0}

        def failing_replace(src, dst):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError(5, "Input/output error")   # module payload
            if calls["n"] >= 3:
                raise OSError(5, "Input/output error")   # restore and every rename
            return real_replace(src, dst)

        os.replace = failing_replace
        try:
            with self.assertRaises(_form_write_tx.WriteError) as caught:
                _form_write_tx.commit(str(self.base), [(str(self.form), b"F"),
                                                       (str(self.module), b"M")])
        finally:
            os.replace = real_replace
        self.assertTrue(caught.exception.recoveries)
        path, kept = caught.exception.recoveries[0]
        self.assertEqual(str(self.form), path)
        self.assertTrue(Path(kept).is_file(), "the staged backup must stay readable")
        self.assertEqual(b"\xef\xbb\xbfform", Path(kept).read_bytes())

    def test_internal_symlinked_ancestor_is_allowed(self):
        """A form behind an internal symlinked directory is legitimate: confinement is by realpath."""
        import _form_write_tx
        real = self.base / "real"
        real.mkdir()
        (real / "Form").mkdir()
        target = real / "Form" / "Module.bsl"
        target.write_bytes(b"old")
        link = self.base / "link"
        os.symlink(real, link)
        via_link = link / "Form" / "Module.bsl"
        _form_write_tx.commit(str(link), [(str(via_link), b"new")])
        self.assertEqual(b"new", target.read_bytes())

    def test_failed_rollback_keeps_the_original_bytes(self):
        import _form_write_tx
        real_replace = os.replace
        calls = {"n": 0}

        def failing_replace(src, dst):
            calls["n"] += 1
            if calls["n"] == 2:      # the module write
                raise OSError(5, "Input/output error")
            if calls["n"] >= 3:      # the restore of the form
                raise OSError(5, "Input/output error")
            return real_replace(src, dst)

        os.replace = failing_replace
        try:
            with self.assertRaises(_form_write_tx.WriteError) as caught:
                _form_write_tx.commit(str(self.base), [(str(self.form), b"F"),
                                                       (str(self.module), b"M")])
        finally:
            os.replace = real_replace
        self.assertIn("откат не удался", str(caught.exception))
        self.assertTrue(caught.exception.recoveries,
                        "the failed rollback must keep the original bytes as an artifact")
        path, artifact = caught.exception.recoveries[0]
        self.assertEqual(str(self.form), path)
        self.assertEqual(b"\xef\xbb\xbfform", Path(artifact).read_bytes())


class EventsAndRenameTogetherTest(unittest.TestCase):
    """One command that binds events and renames an attribute keeps both changes."""

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory(prefix="form-edit-f3-both-")
        self.work = Path(self._dir.name)
        self.ext = self.work / "Ext"
        (self.ext / "Form").mkdir(parents=True)
        self.form = self.ext / "Form.xml"
        self.module = self.ext / "Form" / "Module.bsl"

    def tearDown(self):
        self._dir.cleanup()

    def test_stubs_and_rename_survive_one_write(self):
        self.form.write_text(form_xml("2.16", input_field(data_path="Сумма")).replace(
            "\t<ChildItems>\n",
            '\t<Attributes>\n\t\t<Attribute name="Сумма" id="7">\n'
            "\t\t\t<Type><v8:Type>xs:string</v8:Type></Type>\n"
            "\t\t</Attribute>\n\t</Attributes>\n\t<ChildItems>\n", 1), encoding="utf-8")
        self.module.write_bytes(b"\xef\xbb\xbf" + "Процедура А()\n\tСумма = 1;\nКонецПроцедуры\n".encode("utf-8"))
        definition = {"attributes": [{"rename": "Сумма", "to": "Итог", "renameInModule": True}],
                      "events": ["OnOpen"]}
        json_path = self.work / "definition.json"
        json_path.write_text(json.dumps(definition, ensure_ascii=False), encoding="utf-8")
        run = subprocess.run(
            [sys.executable, "-B", str(FORM_EDIT), "-FormPath", str(self.form),
             "-JsonPath", str(json_path)],
            cwd=self.work, capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(0, run.returncode, run.stderr[-800:])
        text = self.module.read_text(encoding="utf-8-sig")
        self.assertIn("Итог = 1;", text)
        self.assertIn("Процедура ПриОткрытии(Отказ)", text)
        root = etree.parse(str(self.form)).getroot()
        names = [n.get("name") for n in root.iter()
                 if isinstance(n.tag, str) and n.tag.endswith("}Event")]
        self.assertIn("OnOpen", names)


class CanonFixesTest(unittest.TestCase):
    """The eight canon gaps closed after the coverage audit."""

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory(prefix="form-edit-canon-")
        self.work = Path(self._dir.name)
        self.ext = self.work / "Ext"
        (self.ext / "Form").mkdir(parents=True)
        self.form = self.ext / "Form.xml"
        self.module = self.ext / "Form" / "Module.bsl"

    def tearDown(self):
        self._dir.cleanup()

    def write_module(self, text, bom=True, eol="\n"):
        self.module.write_bytes((b"\xef\xbb\xbf" if bom else b"")
                                + text.replace("\n", eol).encode("utf-8"))

    def write_form(self, body, version="2.17"):
        self.form.write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<Form xmlns="http://v8.1c.ru/8.3/xcf/logform"'
            ' xmlns:v8="http://v8.1c.ru/8.1/data/core"'
            f' version="{version}">\n{body}</Form>\n', encoding="utf-8")

    def run_tool(self, definition):
        json_path = self.work / "definition.json"
        json_path.write_text(json.dumps(definition, ensure_ascii=False), encoding="utf-8")
        return subprocess.run(
            [sys.executable, "-B", str(FORM_EDIT), "-FormPath", str(self.form),
             "-JsonPath", str(json_path)],
            cwd=self.work, capture_output=True, text=True, encoding="utf-8", errors="replace")

    def event_order(self):
        root = etree.parse(str(self.form)).getroot()
        ns = {"f": "http://v8.1c.ru/8.3/xcf/logform"}
        return [e.get("name") for e in root.findall("f:Events/f:Event", ns)]

    # 1) owner event order -------------------------------------------------
    def test_document_form_uses_the_owner_event_order(self):
        self.write_form(
            '\t<Attributes>\n\t\t<Attribute name="Объект" id="1">\n'
            '\t\t\t<Type><v8:Type>cfg:DocumentObject.Заказ</v8:Type></Type>\n'
            '\t\t\t<MainAttribute>true</MainAttribute>\n\t\t</Attribute>\n\t</Attributes>\n'
            '\t<ChildItems/>\n')
        run = self.run_tool({"events": ["OnOpen", "BeforeWrite"]})
        self.assertEqual(0, run.returncode, run.stderr[-700:])
        # Owner list: OnOpen (11) goes before BeforeWrite (19), not by catalog order.
        self.assertEqual(["OnOpen", "BeforeWrite"], self.event_order())

    # 2) table source warning ---------------------------------------------
    def test_table_event_of_another_source_warns(self):
        self.write_form(
            '\t<Attributes>\n\t\t<Attribute name="Таблица" id="1">\n'
            '\t\t\t<Type><v8:Type>cfg:CatalogRef.Товары</v8:Type></Type>\n\t\t</Attribute>\n'
            '\t</Attributes>\n'
            '\t<ChildItems>\n\t\t<Table name="Список" id="2">\n'
            '\t\t\t<DataPath>Таблица</DataPath>\n\t\t</Table>\n\t</ChildItems>\n')
        run = self.run_tool({"elements": [{"set": "Список",
                                          "events": {"OnGetDataAtServer": "ПолучитьДанные"}}]})
        self.assertEqual(0, run.returncode, run.stderr[-700:])
        self.assertIn("только у таблицы с источником DynamicList", run.stderr)

    # 3) module candidates for a column -----------------------------------
    def test_column_rename_prints_module_candidates(self):
        self.write_form(
            '\t<Attributes>\n\t\t<Attribute name="Таблица" id="1">\n'
            '\t\t\t<Type><v8:Type>v8:ValueTable</v8:Type></Type>\n'
            '\t\t\t<Columns>\n\t\t\t\t<Column name="Старая" id="1">\n'
            '\t\t\t\t\t<Type><v8:Type>xs:string</v8:Type></Type>\n'
            '\t\t\t\t</Column>\n\t\t\t</Columns>\n\t\t</Attribute>\n\t</Attributes>\n'
            '\t<ChildItems/>\n')
        self.module.write_bytes(b"\xef\xbb\xbf" + "Процедура А()\n\tХ = Стр.Старая;\nКонецПроцедуры\n".encode("utf-8"))
        run = self.run_tool({"attributes": [{"rename": "Таблица.Старая", "to": "Новая"}]})
        self.assertEqual(0, run.returncode, run.stderr[-700:])
        self.assertIn("колонки адресуются через строку таблицы", run.stdout)
        self.assertIn("Module.bsl:2", run.stdout)

    # 4) object description tabular sections ------------------------------
    def test_additional_column_is_checked_against_the_object_description(self):
        # The canon ascends from the form directory three levels: Ext → Форма → Forms → the
        # object directory, then reads `<Object>.xml`.
        owner_dir = self.work / "Documents" / "Заказ"
        form_dir = owner_dir / "Forms" / "Форма" / "Ext"
        form_dir.mkdir(parents=True)
        (form_dir / "Form.xml").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<Form xmlns="http://v8.1c.ru/8.3/xcf/logform"'
            ' xmlns:v8="http://v8.1c.ru/8.1/data/core" version="2.17">\n'
            '\t<Attributes>\n\t\t<Attribute name="Объект" id="1">\n'
            '\t\t\t<Type><v8:Type>cfg:DocumentObject.Заказ</v8:Type></Type>\n'
            '\t\t\t<MainAttribute>true</MainAttribute>\n\t\t</Attribute>\n\t</Attributes>\n'
            '\t<ChildItems/>\n</Form>\n', encoding="utf-8")
        (owner_dir.parent / "Заказ.xml").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n<MetaDataObject>\n'
            '\t<TabularSection uuid="11111111-1111-1111-1111-111111111111">\n'
            '\t\t<Properties><Name>Товары</Name></Properties>\n\t</TabularSection>\n'
            '</MetaDataObject>\n', encoding="utf-8")
        self.form = form_dir / "Form.xml"
        run = self.run_tool({"attributes": [{"name": "Объект.НетТЧ.Колонка", "type": "string"}]})
        self.assertNotEqual(0, run.returncode)
        self.assertIn("у объекта нет табличной части 'НетТЧ'", run.stderr)
        self.assertIn("есть: Товары", run.stderr)

    # 5) locked probe tags ------------------------------------------------
    def test_element_set_refuses_the_path_key(self):
        """`path` is a forbidden key: the refusal comes from the key list, not the tag lock."""
        self.write_form('\t<ChildItems>\n\t\t<InputField name="Поле" id="1">\n'
                        '\t\t\t<DataPath>Объект.Поле</DataPath>\n\t\t</InputField>\n'
                        '\t</ChildItems>\n')
        self.write_module("Процедура А()\nКонецПроцедуры\n")
        before_form = self.form.read_bytes()
        before_module = self.module.read_bytes()
        run = self.run_tool({"elements": [{"set": "Поле", "path": "Объект.Другое"}]})
        self.assertNotEqual(0, run.returncode)
        self.assertIn("'path' через set не меняется", run.stderr)
        self.assertEqual(before_form, self.form.read_bytes())
        self.assertEqual(before_module, self.module.read_bytes(),
                         "a refused write must leave the module byte-identical too")

    def test_element_set_cannot_change_the_command_binding(self):
        """The `command` key writes `<CommandName>` — the locked tag, not a property."""
        self.write_form('\t<Commands>\n\t\t<Command name="Печать" id="1">\n'
                        '\t\t\t<Action>ПечатьОбработка</Action>\n\t\t</Command>\n'
                        '\t</Commands>\n'
                        '\t<ChildItems>\n\t\t<Button name="Кнопка" id="2">\n'
                        '\t\t\t<Type>UsualButton</Type>\n'
                        '\t\t\t<CommandName>Form.Command.Печать</CommandName>\n'
                        '\t\t</Button>\n\t</ChildItems>\n')
        self.write_module("Процедура А()\nКонецПроцедуры\n")
        before_form = self.form.read_bytes()
        before_module = self.module.read_bytes()
        run = self.run_tool({"elements": [{"set": "Кнопка", "command": "Печать"}]})
        self.assertNotEqual(0, run.returncode)
        self.assertIn("меняет CommandName", run.stderr)
        self.assertEqual(before_form, self.form.read_bytes())
        self.assertEqual(before_module, self.module.read_bytes())

    def test_element_set_cannot_change_the_element_type(self):
        """The button `type` key writes `<Type>` — also a locked tag."""
        self.write_form('\t<ChildItems>\n\t\t<Button name="Кнопка" id="1">\n'
                        '\t\t\t<Type>UsualButton</Type>\n\t\t</Button>\n'
                        '\t</ChildItems>\n')
        self.write_module("Процедура А()\nКонецПроцедуры\n")
        before_form = self.form.read_bytes()
        before_module = self.module.read_bytes()
        run = self.run_tool({"elements": [{"set": "Кнопка", "type": "UsualButton"}]})
        self.assertNotEqual(0, run.returncode)
        self.assertIn("меняет Type", run.stderr)
        self.assertEqual(before_form, self.form.read_bytes())
        self.assertEqual(before_module, self.module.read_bytes())

    # 6) applicable key list ----------------------------------------------
    def test_not_applicable_key_lists_the_applicable_ones(self):
        self.write_form('\t<ChildItems>\n\t\t<LabelDecoration name="Надпись" id="1">\n'
                        '\t\t\t<Title><v8:item><v8:lang>ru</v8:lang><v8:content>Т</v8:content>'
                        '</v8:item></Title>\n\t\t</LabelDecoration>\n\t</ChildItems>\n')
        run = self.run_tool({"elements": [{"set": "Надпись", "passwordMode": True}]})
        self.assertNotEqual(0, run.returncode)
        self.assertIn("доступно:", run.stderr)
        self.assertIn("title", run.stderr)

    # 7) diagnostics formatting -------------------------------------------
    def test_type_change_is_logged_with_the_canonical_type_text(self):
        self.write_form('\t<Attributes>\n\t\t<Attribute name="Сумма" id="1">\n'
                        '\t\t\t<Type><v8:Type>xs:string</v8:Type><v8:StringQualifiers>'
                        '<v8:Length>10</v8:Length></v8:StringQualifiers></Type>\n'
                        '\t\t</Attribute>\n\t</Attributes>\n\t<ChildItems/>\n')
        run = self.run_tool({"attributes": [{"set": "Сумма", "type": "string(20)"}]})
        self.assertEqual(0, run.returncode, run.stderr[-700:])
        self.assertIn("type string(10) → string(20)", run.stdout)

    # 8) main flag as a string --------------------------------------------
    def test_main_flag_accepts_a_string_and_a_number(self):
        for value, label in (("true", "string"), (1, "int")):
            with self.subTest(label=label):
                self.write_form('\t<ChildItems/>\n')
                run = self.run_tool({"attributes": [{"name": "Объект",
                                                     "type": "Document.Заказ", "main": value}]})
                self.assertEqual(0, run.returncode, run.stderr[-700:])
                self.assertEqual(1, self.form.read_text(encoding="utf-8-sig").count("<MainAttribute>true</MainAttribute>"))

if __name__ == "__main__":
    unittest.main(verbosity=2)
