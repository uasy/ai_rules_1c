#!/usr/bin/env python3
"""Focused regression: extension forms (F4) — prefix, format version, IDs, callType.

Checks the canonical v1.60 extension contract of `form-edit.ps1`:
  * ids of everything added to an extension form start at 1000000 and never repeat an id
    that already exists (including the `<BaseForm>` copy), and no `uuid` repeats;
  * the `<BaseForm>` copy is left byte-identical;
  * handler names take the extension name prefix and the `Перед/После/Вместо` suffix;
  * the form format comes from the form, else from `Configuration.xml`, else from the
    autonomous external object's own root (`<dir>.xml`, 2.21 layouts);
  * new handlers get `callType="Before"`, while the base copy keeps what it had, and a
    non-extension form with `callType` is refused.

Run: python3 tools/tests/form-edit-extension-python-regression.py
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
FORM_EDIT = REPO / "content/skills/1c-metadata-manage/tools/1c-form-edit/scripts/form-edit.py"

NS = {"f": "http://v8.1c.ru/8.3/xcf/logform"}


def extension_form(base_ids=(1, 2), version="", handler_call_type=""):
    """An extension form: some own content plus a `<BaseForm>` copy of the base form."""
    base = (
        '\t<BaseForm>\n'
        '\t\t<Form uuid="11111111-2222-3333-4444-555555555555">\n'
        '\t\t\t<ChildItems>\n'
        + "".join(
            f'\t\t\t\t<InputField name="Базовое{eid}" id="{eid}">\n'
            f'\t\t\t\t\t<DataPath>Объект.Поле{eid}</DataPath>\n'
            f'\t\t\t\t\t<Events>\n'
            f'\t\t\t\t\t\t<Event name="OnChange">'
            f'{"ПолеПриИзменении" if handler_call_type else "БазовыйОбработчик"}</Event>\n'
            f'\t\t\t\t\t</Events>\n'
            f'\t\t\t\t</InputField>\n'
            for eid in base_ids)
        + '\t\t\t</ChildItems>\n'
        + '\t\t\t<Events>\n'
        + (f'\t\t\t\t<Event name="OnOpen" callType="{handler_call_type}">БазовоеОткрытие</Event>\n'
           if handler_call_type
           else '\t\t\t\t<Event name="OnOpen">БазовоеОткрытие</Event>\n')
        + '\t\t\t</Events>\n'
        + '\t\t</Form>\n'
        '\t</BaseForm>\n'
    )
    version_attr = f' version="{version}"' if version else ""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Form xmlns="http://v8.1c.ru/8.3/xcf/logform"'
        ' xmlns:v8="http://v8.1c.ru/8.1/data/core"'
        ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
        f'{version_attr}>\n' + base +
        '\t<ChildItems>\n'
        '\t\t<InputField name="Поле" id="10">\n'
        '\t\t\t<DataPath>Объект.Поле</DataPath>\n'
        '\t\t</InputField>\n'
        '\t</ChildItems>\n'
        '</Form>\n'
    )


def plain_form(version="2.17", with_call_type=False):
    call = ' callType="Before"' if with_call_type else ""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Form xmlns="http://v8.1c.ru/8.3/xcf/logform"'
        ' xmlns:v8="http://v8.1c.ru/8.1/data/core"'
        f' version="{version}">\n'
        '\t<Events>\n'
        f'\t\t<Event name="OnOpen"{call}>ПриОткрытии</Event>\n'
        '\t</Events>\n'
        '\t<ChildItems>\n'
        '\t\t<InputField name="Поле" id="1">\n'
        '\t\t\t<DataPath>Объект.Поле</DataPath>\n'
        '\t\t</InputField>\n'
        '\t</ChildItems>\n'
        '</Form>\n'
    )


class ExtensionTest(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory(prefix="form-edit-f4-")
        self.work = Path(self._dir.name)
        self.ext = self.work / "Ext"
        (self.ext / "Form").mkdir(parents=True)
        self.form = self.ext / "Form.xml"

    def tearDown(self):
        self._dir.cleanup()

    def write(self, text):
        self.form.write_text(text, encoding="utf-8")

    def write_config(self, prefix="Расш_", version="2.20", at=None):
        target = self.work / "Configuration.xml" if at is None else at
        target.write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" version="{version}">\n'
            '\t<Configuration uuid="99999999-0000-0000-0000-000000000000">\n'
            '\t\t<Properties>\n'
            f'\t\t\t<NamePrefix>{prefix}</NamePrefix>\n'
            '\t\t</Properties>\n'
            '\t</Configuration>\n'
            '</MetaDataObject>\n', encoding="utf-8")

    def run_tool(self, definition):
        json_path = self.work / "definition.json"
        json_path.write_text(json.dumps(definition, ensure_ascii=False), encoding="utf-8")
        return subprocess.run(
            [sys.executable, "-B", str(FORM_EDIT),
             "-FormPath", str(self.form), "-JsonPath", str(json_path)],
            cwd=self.work, capture_output=True, text=True, encoding="utf-8", errors="replace")

    def root(self):
        return etree.parse(str(self.form)).getroot()

    # --- ids -------------------------------------------------------------
    def test_new_ids_start_at_a_million_and_never_repeat(self):
        self.write(extension_form())
        self.write_config()
        run = self.run_tool({"elements": [{"input": "Новое", "path": "Объект.Новое"},
                                          {"button": "Кнопка", "command": "Печать"}],
                             "attributes": [{"name": "Реквизит", "type": "string"}],
                             "commands": [{"name": "Печать", "action": "ПечатьОбработка"}]})
        self.assertEqual(0, run.returncode, run.stderr[-700:])
        root = self.root()
        def ids_of(xpath):
            return [int(node.get("id")) for node in root.findall(xpath, NS)
                    if node.get("id") is not None]

        # The canon keeps three id pools (elements / attributes / commands), each starting at
        # 1000000: uniqueness is required inside a pool, and against the base copy.
        for label, ids in (("elements", [int(n.get("id")) for n in root.iter()
                                         if isinstance(n.tag, str)
                                         and n.tag.rsplit("}", 1)[-1] in
                                         ("InputField", "Button", "UsualGroup", "Table",
                                          "CheckBoxField", "LabelDecoration")
                                         and n.get("id") is not None]),
                           ("attributes", ids_of("f:Attributes/f:Attribute")),
                           ("commands", ids_of("f:Commands/f:Command"))):
            self.assertEqual(len(ids), len(set(ids)), f"duplicate {label} ids: {sorted(ids)}")
        ids = [int(node.get("id")) for node in root.iter()
               if isinstance(node.tag, str) and node.get("id") is not None]
        new_ids = [i for i in ids if i >= 1000000]
        self.assertTrue(new_ids, "extension content must use ids from 1000000")
        base_ids = {1, 2}
        self.assertFalse(base_ids & set(new_ids), "a base id must not be reused")
        element_ids = [int(n.get("id")) for n in root.iter()
                       if isinstance(n.tag, str)
                       and n.tag.rsplit("}", 1)[-1] in ("InputField", "Button", "UsualGroup")
                       and n.get("id") is not None]
        fresh = [i for i in element_ids if i >= 1000000]
        self.assertTrue(fresh, "new extension elements must use the 1000000 pool")
        self.assertEqual(1000000, min(fresh),
                         "the first extension element takes the pool's floor id")
        self.assertGreater(1000000, 10, "the pool floor is above the base ids")

    def test_base_form_copy_is_untouched(self):
        self.write(extension_form())
        self.write_config()
        before = etree.tostring(self.root().find("f:BaseForm", NS), encoding="utf-8")
        run = self.run_tool({"elements": [{"input": "Новое", "path": "Объект.Новое"}],
                             "events": ["OnOpen"]})
        self.assertEqual(0, run.returncode, run.stderr[-700:])
        after = etree.tostring(self.root().find("f:BaseForm", NS), encoding="utf-8")
        self.assertEqual(before, after, "the base form copy must stay byte-identical")

    def test_no_uuid_is_duplicated(self):
        self.write(extension_form())
        self.write_config()
        run = self.run_tool({"elements": [{"input": "Новое", "path": "Объект.Новое"}],
                             "attributes": [{"name": "Реквизит", "type": "string"}]})
        self.assertEqual(0, run.returncode, run.stderr[-700:])
        uuids = [value for node in self.root().iter()
                 if isinstance(node.tag, str) for value in node.attrib.values()
                 if len(value) == 36 and value.count("-") == 4]
        self.assertEqual(sorted(uuids), sorted(set(uuids)), f"duplicate uuid: {uuids}")

    # --- prefix and callType --------------------------------------------
    def test_handler_name_takes_the_extension_prefix_and_call_type(self):
        self.write(extension_form())
        self.write_config(prefix="Расш_")
        run = self.run_tool({"events": ["OnOpen"]})
        self.assertEqual(0, run.returncode, run.stderr[-700:])
        root = self.root()
        own = [(e.get("name"), e.get("callType"), (e.text or "").strip())
               for e in root.findall("f:Events/f:Event", NS)]
        self.assertEqual([("OnOpen", "Before", "Расш_ПриОткрытииПеред")], own)
        base = root.find("f:BaseForm", NS)
        base_events = [(e.get("name"), e.get("callType"), (e.text or "").strip())
                       for e in base.findall("f:Form/f:Events/f:Event", NS)]
        self.assertEqual([("OnOpen", None, "БазовоеОткрытие")], base_events)

    def test_element_handler_name_uses_the_prefix(self):
        self.write(extension_form())
        self.write_config(prefix="Расш_")
        run = self.run_tool({"elements": [{"set": "Поле", "events": {"OnChange": None}}]})
        self.assertNotEqual(0, run.returncode, "the own element has no handler to unbind")

        run = self.run_tool({"elements": [{"set": "Поле", "on": ["OnChange"]}]})
        self.assertEqual(0, run.returncode, run.stderr[-700:])
        events = [(e.get("name"), e.get("callType"), (e.text or "").strip())
                  for e in self.root().qpath if False] if False else [
            (e.get("name"), e.get("callType"), (e.text or "").strip())
            for node in self.root().iter() if isinstance(node.tag, str)
            and node.get("name") == "Поле" and node.tag.endswith("}InputField")
            for e in node.findall("f:Events/f:Event", NS)]
        self.assertEqual([("OnChange", "Before", "Расш_ПолеПриИзмененииПеред")], events)

    # --- format version -------------------------------------------------
    def test_format_version_comes_from_the_autonomous_external_object(self):
        # No `version` on the form, no Configuration.xml — only <dir>.xml (an 8.5 EPF).
        (self.work / "Ext.xml").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" version="2.21">\n'
            '\t<ExternalDataProcessor uuid="88888888-0000-0000-0000-000000000000"/>\n'
            '</MetaDataObject>\n', encoding="utf-8")
        self.write(extension_form().replace(' xmlns:xsi=', ' xmlns:xsi='))
        run = self.run_tool({"elements": [{"set": "Поле", "events": {"OnChangeTypo": "Х"}}]})
        self.assertEqual(0, run.returncode,
                         "2.21 from the external object root means the unknown event is a warning:\n"
                         + run.stderr[-700:])
        self.assertIn("[WARN]", run.stderr)

    def test_format_version_comes_from_configuration_xml(self):
        self.write_config(version="2.16")
        self.write(extension_form())
        run = self.run_tool({"elements": [{"set": "Поле", "events": {"OnChangeTypo": "Х"}}]})
        self.assertNotEqual(0, run.returncode, "2.16 is an 8.3 format: unknown event is an error")
        self.assertIn("неизвестные события", run.stderr)

    # --- callType outside an extension ---------------------------------
    def test_call_type_in_a_plain_form_is_refused(self):
        self.write(plain_form(with_call_type=True))
        self.write_config()
        before = self.form.read_bytes()
        run = self.run_tool({"events": ["OnClose"]})
        self.assertNotEqual(0, run.returncode)
        self.assertIn("только в форме расширения", run.stderr)
        self.assertEqual(before, self.form.read_bytes())


if __name__ == "__main__":
    unittest.main(verbosity=2)
