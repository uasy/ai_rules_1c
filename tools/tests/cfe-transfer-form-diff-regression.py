#!/usr/bin/env python3
"""Independent regression for _cfe_transfer_form_diff.py (cfe-transfer form diff).

Every fixture here is built by this file; expected values are derived from the
canonical cfe-transfer.ps1 v1.61 branches (line references in the module
header) and from the Get-FormDiff behaviour already exercised by the cfe-diff
port regression. Nothing is imported from the other cfe-transfer regression and
nothing needs a 1C platform, PowerShell, an infobase or the network: only
in-memory XML and temporary files (read-only from the module's point of view).

Run: python3 -B tools/tests/cfe-transfer-form-diff-regression.py

Covered: added / removed / moved and changed elements, companion skipping,
property changes, localized text, complex types, form references and
conditional appearance, command actions, owner-scoped events, duplicate
name/id CONFLICT evidence, rename collisions that must not look TRANSFERRED,
Get-FormPropertyKey / Get-PropTransfer / Get-FormAdditionDifferences /
Get-FormNameMap / Get-FormReferenceScope / Get-FormValidateErrors.
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

from lxml import etree

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
SCRIPTS = os.path.join(REPO, "content", "skills", "1c-metadata-manage",
                       "tools", "1c-cfe-manage", "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import _cfe_transfer_form_diff as fd  # noqa: E402

# Namespace declarations of a form part; the version attribute belongs to the
# <Form> root only, never to the property fragments parsed in the tests.
FORM_NS = ('xmlns="http://v8.1c.ru/8.3/xcf/logform" '
           'xmlns:d="http://v8.1c.ru/8.3/xcf/logform" '
           'xmlns:dcsset="http://v8.1c.ru/8.1/data-composition-system/settings" '
           'xmlns:dcscor="http://v8.1c.ru/8.1/data-composition-system/core" '
           'xmlns:v8="http://v8.1c.ru/8.1/data/core" '
           'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"')


def form(body):
    return '<Form %s version="2.20">%s</Form>' % (FORM_NS, body)


def parse(fragment):
    return etree.fromstring(fragment)


class TempCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="cfe-form-diff-")
        self.root = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, name, text):
        path = os.path.join(self.root, name)
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        return path

    def diff(self, body, name="form.xml"):
        return fd.get_form_diff(self.write(name, body))


# --------------------------------------------------------------------------
# Get-FormDiff
# --------------------------------------------------------------------------

RICH_BODY = """<Title>Новый заголовок</Title>
<Events><Event name="OnOpen" callType="After">К_Обработчик</Event></Events>
<ChildItems>
<UsualGroup name="Группа" id="10"><Group>Vertical</Group>
<ChildItems>
<InputField name="Поле1" id="1"><DataPath>Объект.А</DataPath></InputField>
<Button name="Кнопка" id="3"><CommandName>Form.Command.К</CommandName></Button>
</ChildItems></UsualGroup>
<InputField name="Поле2" id="2"><ReadOnly>true</ReadOnly>
<Events><Event name="OnOpen">К_Поле2</Event></Events></InputField>
<InputField name="Поле3" id="4"/>
</ChildItems>
<Attributes>
<Attribute name="Объект" id="1"><MainAttribute>true</MainAttribute></Attribute>
<Attribute name="Таблица" id="2"><Type><v8:Type>v8:ValueTable</v8:Type></Type>
<Columns><Column name="Своя"><Type><v8:Type>xs:string</v8:Type></Type></Column></Columns></Attribute>
</Attributes>
<Parameters><Parameter name="Парам"/></Parameters>
<Commands><Command name="К" id="1"><Action>КПосле</Action></Command></Commands>
<Attributes><ConditionalAppearance>
<dcsset:item><dcsset:selection><dcsset:item><dcsset:field>Поле1</dcsset:field></dcsset:item></dcsset:selection>
<dcsset:appearance><dcscor:item><dcscor:parameter>ЦветТекста</dcscor:parameter></dcscor:item></dcsset:appearance></dcsset:item>
</ConditionalAppearance></Attributes>
<CommandInterface><Commands><Command name="К"/></Commands></CommandInterface>
<BaseForm version="2.20">
<Events><Event name="OnOpen">Открытие</Event></Events>
<ChildItems>
<InputField name="Поле1" id="1"><DataPath>Объект.А</DataPath></InputField>
<Button name="Кнопка" id="3"><CommandName>Form.Command.К</CommandName></Button>
<InputField name="Поле2" id="2"/>
<InputField name="Поле4" id="5"/>
</ChildItems>
<Attributes>
<Attribute name="Объект" id="1"><MainAttribute>true</MainAttribute></Attribute>
<Attribute name="Таблица" id="2"><Type><v8:Type>v8:ValueTable</v8:Type></Type></Attribute>
</Attributes>
<CommandInterface/>
</BaseForm>"""


class FormDiffTest(TempCase):
    def test_rich_diff_matches_canonical_fields(self):
        diff = self.diff(form(RICH_BODY))
        self.assertTrue(diff["IsBorrowed"])
        self.assertEqual(14, diff["Total"])
        self.assertEqual([], diff["Conflicts"])
        self.assertEqual([], diff["Attributes"])

        elements = [(entry["Kind"], entry["Rec"]["Name"], entry["Rec"]["Parent"],
                     entry["Moved"], entry["OldParent"],
                     [(prop["Key"], prop["Old"] is None, prop["New"] is None)
                      for prop in entry["Props"]])
                    for entry in diff["Elements"]]
        self.assertEqual([
            ("added", "Группа", "", False, "", []),
            ("moved", "Поле1", "Группа", True, "", []),
            ("moved", "Кнопка", "Группа", True, "", []),
            ("changed", "Поле2", "", False, "",
             [("ReadOnly", True, False)]),
            ("added", "Поле3", "", False, "", []),
        ], elements)
        self.assertEqual(["Поле4"], diff["Removed"])

        self.assertEqual([("Таблица", "Своя", ": string")],
                         [(c["Attr"], c["Name"], c["Info"])
                          for c in diff["Columns"]])
        self.assertEqual([("К", " -> КПосле", False, [("КПосле", "")])],
                         [(c["Name"], c["Info"], c["Changed"],
                           [(a["Handler"], a["CallType"]) for a in c["Actions"]])
                          for c in diff["Commands"]])
        self.assertEqual([("Парам", "")],
                         [(p["Name"], p["Info"]) for p in diff["Parameters"]])
        # The event on Поле2 and the form event share the name OnOpen; the
        # owner scope keeps them apart instead of collapsing them.
        self.assertEqual(
            [("Поле2", "OnOpen", "", "К_Поле2"),
             ("", "OnOpen", "After", "К_Обработчик")],
            [(e["Scope"], e["Name"], e["CallType"], e["Handler"])
             for e in diff["Events"]])
        self.assertEqual([("Title", True, False)],
                         [(p["Key"], p["Old"] is None, p["New"] is None)
                          for p in diff["FormProps"]])
        self.assertEqual("Новый заголовок",
                         fd.get_prop_display(diff["FormProps"][0]["New"]))
        self.assertEqual([("CommandInterface", True)],
                         [(b["Name"], b["Node"] is not None)
                          for b in diff["Blocks"]])
        self.assertEqual([("added", "Поле1: ЦветТекста")],
                         [(rule["Kind"], fd.get_appearance_text(rule["Node"]))
                          for rule in diff["Appearance"]])
        self.assertEqual("Поле2.OnOpen -> К_Поле2",
                         fd.get_event_text(diff["Events"][0]))

        index = diff["MainIndex"]
        self.assertEqual(["Группа", "Поле1", "Кнопка", "Поле2", "Поле3"],
                         list(index.keys()))
        self.assertEqual((0, "", True, [], ["Группа", "Поле2", "Поле3"]),
                         (index["Группа"]["Pos"], index["Группа"]["Parent"],
                          index["Группа"]["HasKids"],
                          index["Группа"]["Ancestors"],
                          index["Группа"]["Siblings"]))
        self.assertEqual((1, "Группа", False, ["Группа"]),
                         (index["Кнопка"]["Pos"], index["Кнопка"]["Parent"],
                          index["Кнопка"]["HasKids"],
                          index["Кнопка"]["Ancestors"]))
        self.assertEqual("ReadOnly", diff["Elements"][3]["Props"][0]["Key"])
        self.assertIs(diff["Elements"][3]["Props"][0]["New"],
                      index["Поле2"]["Node"].find(
                          "{http://v8.1c.ru/8.3/xcf/logform}ReadOnly"))

    def test_own_form_and_unreadable_form(self):
        own = self.diff(form('<ChildItems><InputField name="Поле" id="1"/>'
                             '</ChildItems>'), "own.xml")
        self.assertFalse(own["IsBorrowed"])
        self.assertEqual(0, own["Total"])
        self.assertIsNone(own["MainIndex"])
        self.assertEqual(([], [], []), (own["Elements"], own["Removed"],
                                        own["Conflicts"]))
        self.assertIsNone(fd.get_form_diff(os.path.join(self.root, "absent.xml")))
        bad = self.write("bad.xml", "<Form><ChildItems></Form>")
        self.assertIsNone(fd.get_form_diff(bad))
        self.assertIsNone(fd.read_form_doc(""))
        self.assertIsNone(fd.read_form_doc(self.root))

    def test_companion_elements_and_lcs_move(self):
        base = """<BaseForm version="2.20"><ChildItems>
<InputField name="А" id="1"/><InputField name="Б" id="2"/>
<InputField name="В" id="3"/><InputField name="Г" id="4"/>
<InputField name="Старое" id="5"><ContextMenu name="МенюСтарого" id="50">
<ChildItems/></ContextMenu></InputField>
<ContextMenu name="МенюФормы" id="51"><ChildItems/></ContextMenu>
</ChildItems></BaseForm>"""
        main = """<ChildItems>
<InputField name="А" id="1"/><InputField name="В" id="3"/>
<InputField name="Б" id="2"/><InputField name="Г" id="4"/>
<InputField name="Новое" id="9"><ContextMenu name="МенюНового" id="90">
<ChildItems/></ContextMenu><ExtendedTooltip name="ПодсказкаНового" id="91"/>
</InputField>
<ContextMenu name="МенюФормы" id="52"><ChildItems/></ContextMenu>
</ChildItems>"""
        diff = self.diff(form(main + base))
        # One reorder marks only В moved; the companions of the added element
        # are not reported, the companion of the removed one is skipped too.
        self.assertEqual([("moved", "В", ""), ("added", "Новое", "")],
                         [(e["Kind"], e["Rec"]["Name"], e["Rec"]["Parent"])
                          for e in diff["Elements"]])
        self.assertEqual(["Старое"], diff["Removed"])
        self.assertEqual(3, diff["Total"])
        self.assertIn("МенюФормы", diff["MainIndex"])

    def test_duplicate_names_and_ids_are_conflicts(self):
        body = """<ChildItems>
<InputField name="Поле" id="7"/><InputField name="Поле" id="8"/>
<InputField name="Другое" id="7"/>
</ChildItems>
<Attributes><Attribute name="А"/><Attribute name="А"/>
<Attribute name="Б" id="5"/><Attribute name="В" id="5"/>
<Attribute name="Колонки" id="6"><Columns>
<Column name="К1" id="1"/><Column name="К2" id="1"/></Columns></Attribute>
</Attributes>
<BaseForm version="2.20"><ChildItems>
<InputField name="Поле" id="7"/><InputField name="Поле" id="8"/>
</ChildItems></BaseForm>"""
        diff = self.diff(form(body))
        self.assertIn("duplicate form item name Поле", diff["Conflicts"])
        self.assertIn("duplicate form id 7", diff["Conflicts"])
        self.assertIn("duplicate form attribute name А", diff["Conflicts"])
        self.assertIn("duplicate form attribute id 5", diff["Conflicts"])
        self.assertIn("duplicate form column id 1 in Колонки",
                      diff["Conflicts"])
        self.assertIn("BaseForm: duplicate form item name Поле",
                      diff["Conflicts"])
        # The canonical index keeps the first hit; no second element entry.
        self.assertEqual(["Другое"], [e["Rec"]["Name"] for e in diff["Elements"]])
        self.assertEqual([], diff["Removed"])

    def test_changed_command_actions_branch(self):
        base = """<BaseForm><Commands>
<Command name="С1" id="1"><Action>Базовый</Action>
<Action callType="After">БазовыйПосле</Action></Command>
<Command name="С2" id="2"><Action>Старый</Action></Command>
<Command name="С3" id="3"><Action>БезДействий</Action></Command>
</Commands></BaseForm>"""
        main = """<Commands>
<Command name="С1" id="1"><Action>Базовый</Action>
<Action callType="After">БазовыйПосле</Action>
<Action callType="After">НовыйПосле</Action>
<Action>БезCallType</Action></Command>
<Command name="С2" id="2"><Action>Новый</Action></Command>
<Command name="С3" id="3"><Action>БезДействий</Action></Command>
<Command name="С4" id="4"><Action callType="Before">Перед</Action>
<Action>Обычный</Action></Command>
</Commands>"""
        diff = self.diff(form(main + base))
        commands = [(c["Name"], c["Changed"], c["Info"],
                     [(a["Handler"], a["CallType"]) for a in c["Actions"]])
                    for c in diff["Commands"]]
        # A changed command keeps only new actions with a callType; its plain
        # action is not an interceptor. A changed command without new actions
        # is not reported at all. A new command keeps all its actions.
        self.assertEqual([
            ("С1", True, " -> НовыйПосле[After]", [("НовыйПосле", "After")]),
            ("С4", False, " -> Перед[Before], Обычный",
             [("Перед", "Before"), ("Обычный", "")]),
        ], commands)

    def test_changed_attribute_and_parameter_are_omitted(self):
        base = """<BaseForm>
<Attributes><Attribute name="А1" id="1"><Type><v8:Type>xs:string</v8:Type>
</Type></Attribute></Attributes>
<Parameters><Parameter name="П1"><Type><v8:Type>xs:string</v8:Type></Type>
</Parameter></Parameters></BaseForm>"""
        main = """<Attributes>
<Attribute name="А1" id="1"><Type><v8:Type>xs:decimal</v8:Type></Type>
<Columns><Column name="К_Колонка" id="1"><Type><v8:Type>xs:string</v8:Type>
</Type></Column></Columns></Attribute>
<Attribute name="А2" id="2"><Type><v8:Type>xs:decimal</v8:Type>
<v8:NumberQualifiers><v8:Digits>10</v8:Digits>
<v8:FractionDigits>2</v8:FractionDigits>
<v8:AllowedSign>Nonnegative</v8:AllowedSign></v8:NumberQualifiers>
</Type></Attribute>
</Attributes>
<Parameters><Parameter name="П1"><Type><v8:Type>xs:decimal</v8:Type></Type>
</Parameter></Parameters>"""
        diff = self.diff(form(main + base))
        self.assertEqual([], diff["Parameters"])
        self.assertEqual([("А2", ": decimal(10,2,nonneg)")],
                         [(a["Name"], a["Info"]) for a in diff["Attributes"]])
        self.assertEqual([("А1", "К_Колонка", ": string")],
                         [(c["Attr"], c["Name"], c["Info"])
                          for c in diff["Columns"]])

    def test_appearance_multiset(self):
        def rule(field):
            return ("<dcsset:item><dcsset:selection><dcsset:item>"
                    "<dcsset:field>%s</dcsset:field></dcsset:item>"
                    "</dcsset:selection><dcsset:appearance><dcscor:item>"
                    "<dcscor:parameter>Цвет</dcscor:parameter></dcscor:item>"
                    "</dcsset:appearance></dcsset:item>" % field)

        body = """<Attributes><ConditionalAppearance>%s%s%s</ConditionalAppearance>
</Attributes><BaseForm><Attributes><ConditionalAppearance>%s%s
</ConditionalAppearance></Attributes></BaseForm>""" % (
            rule("П1"), rule("П2"), rule("П3"), rule("П1"), rule("П1"))
        diff = self.diff(form(body))
        self.assertEqual([("added", "П2: Цвет"), ("added", "П3: Цвет"),
                          ("removed", "П1: Цвет")],
                         [(r["Kind"], fd.get_appearance_text(r["Node"]))
                          for r in diff["Appearance"]])


class LocalizedTextTest(unittest.TestCase):
    def test_crlf_and_content_semantics(self):
        def title(text):
            return parse('<Title %s><v8:item><v8:content>%s</v8:content>'
                         '</v8:item></Title>' % (FORM_NS, text))
        self.assertTrue(fd.test_form_localized_text(title("А\r\nБ"),
                                                    title("А\nБ")))
        self.assertTrue(fd.test_form_localized_text(None, None))
        self.assertFalse(fd.test_form_localized_text(title("А"), None))
        self.assertFalse(fd.test_form_localized_text(title("А"), title("а")))
        self.assertFalse(fd.test_form_localized_text(title("А"), title("Б")))
        two = parse('<Title %s><v8:item><v8:content>А</v8:content>'
                    '<v8:content>Б</v8:content></v8:item></Title>' % FORM_NS)
        one = parse('<Title %s><v8:item><v8:content>А</v8:content>'
                    '</v8:item></Title>' % FORM_NS)
        self.assertFalse(fd.test_form_localized_text(two, one))
        swapped = parse('<Title %s><v8:item><v8:content>Б</v8:content>'
                        '<v8:content>А</v8:content></v8:item></Title>' % FORM_NS)
        self.assertFalse(fd.test_form_localized_text(two, swapped))
        self.assertTrue(fd.test_form_localized_text(two, two))
        empty = parse('<Title %s><v8:item><v8:content/></v8:item></Title>'
                      % FORM_NS)
        self.assertTrue(fd.test_form_localized_text(empty, empty))
        self.assertFalse(fd.test_form_localized_text(empty, one))


# --------------------------------------------------------------------------
# Get-PropTransfer / Get-FormPropertyKey / references
# --------------------------------------------------------------------------

EXT_FORM = """<ChildItems>
<InputField name="К_Поле" id="1"/>
<Button name="К_Кнопка" id="2"/>
</ChildItems>
<Attributes>
<Attribute name="К_Таблица" id="1"><Type><v8:Type>v8:ValueTable</v8:Type>
</Type><Columns><Column name="К_Колонка" id="1"/></Columns></Attribute>
<Attribute name="Объект" id="2"/>
</Attributes>
<Commands><Command name="К_Печать" id="1"/></Commands>"""

CFG_FORM = """<ChildItems>
<InputField name="Поле" id="1"/>
<Button name="Кнопка" id="2"/>
</ChildItems>
<Attributes>
<Attribute name="Таблица" id="1"><Type><v8:Type>v8:ValueTable</v8:Type></Type>
<Columns><Column name="Колонка" id="1"/></Columns></Attribute>
<Attribute name="Объект" id="2"/>
</Attributes>
<Commands><Command name="Печать" id="1"/></Commands>"""


class PropertyTransferTest(TempCase):
    def setUp(self):
        super().setUp()
        self.ext_root = parse(form(EXT_FORM))
        self.cfg_root = parse(form(CFG_FORM))
        self.scope = fd.get_form_reference_scope(
            self.ext_root, self.cfg_root, "К_", [])
        self.name_map = fd.get_form_name_map(
            self.ext_root, self.cfg_root, "К_")

    def prop_transfer(self, current_xml, old_xml, new_xml, ref_map=None):
        inner = "" if current_xml == "" else (
            "<ReadOnly>%s</ReadOnly>" % current_xml)
        target = parse('<InputField %s name="Поле2" id="2">%s</InputField>'
                       % (FORM_NS, inner))
        current_map = fd.get_prop_map(target)
        prop = {"Key": "ReadOnly", "Old": None, "New": None}
        if old_xml is not None:
            prop["Old"] = parse('<ReadOnly %s>%s</ReadOnly>'
                                % (FORM_NS, old_xml))
        if new_xml is not None:
            prop["New"] = parse('<ReadOnly %s>%s</ReadOnly>'
                                % (FORM_NS, new_xml))
        return fd.get_prop_transfer(current_map, prop, "К_", self.scope,
                                    self.name_map, ref_map)

    def test_ok_pending_differs_statuses(self):
        self.assertEqual("ok", self.prop_transfer("true", "false", "true"))
        self.assertEqual("pending", self.prop_transfer("false", "false",
                                                       "true"))
        self.assertEqual("differs", self.prop_transfer("0", "false", "true"))
        # A property the configuration never had.
        self.assertEqual("pending", self.prop_transfer("", None, "true"))
        self.assertEqual("differs", self.prop_transfer("false", None, "true"))
        # Removing a property is pending while the configuration still holds
        # the old value and differs once it was changed otherwise.
        removed = {"Key": "ReadOnly", "Old": None, "New": None}
        current = parse('<InputField %s><ReadOnly>true</ReadOnly></InputField>'
                        % FORM_NS)
        removed["Old"] = parse('<ReadOnly %s>true</ReadOnly>' % FORM_NS)
        self.assertEqual("pending", fd.get_prop_transfer(
            fd.get_prop_map(current), removed, "К_", self.scope,
            self.name_map))
        removed["Old"] = parse('<ReadOnly %s>false</ReadOnly>' % FORM_NS)
        self.assertEqual("differs", fd.get_prop_transfer(
            fd.get_prop_map(current), removed, "К_", self.scope,
            self.name_map))

    def test_localized_text_case_semantics(self):
        def title(text):
            return ('<Title %s><v8:item><v8:content>%s</v8:content>'
                    '</v8:item></Title>' % (FORM_NS, text))

        target = parse('<InputField %s>%s</InputField>'
                       % (FORM_NS, title("Заголовок")))
        prop = {"Key": "Title", "Old": parse(title("Заголовок")),
                "New": parse(title("заголовок"))}
        # Canonical keys compare case-insensitively, but the localized content
        # check is ordinal: the case change is still a pending transfer.
        self.assertEqual("pending", fd.get_prop_transfer(
            fd.get_prop_map(target), prop, "К_", self.scope, self.name_map))
        prop["New"] = parse(title("Заголовок"))
        self.assertEqual("ok", fd.get_prop_transfer(
            fd.get_prop_map(target), prop, "К_", self.scope, self.name_map))

    def test_style_reference_resolution(self):
        uuid = "11111111-2222-3333-4444-555555555555"
        reference_map = {uuid: "style:Мой"}
        target = parse('<InputField %s><Picture>style:Мой</Picture>'
                       '</InputField>' % FORM_NS)
        prop = {"Key": "Picture",
                "Old": parse('<Picture %s>style:Мой</Picture>' % FORM_NS),
                "New": parse('<Picture %s>0:%s</Picture>' % (FORM_NS, uuid))}
        current = fd.get_prop_map(target)
        self.assertEqual("ok", fd.get_prop_transfer(
            current, prop, "К_", self.scope, self.name_map, reference_map))
        # Without the configuration reference map the identity stays at the
        # BaseForm value, so the canon reports a pending transfer, not a clean
        # match (`differs` is reserved for a configuration changed otherwise).
        self.assertEqual("pending", fd.get_prop_transfer(
            current, prop, "К_", self.scope, self.name_map, {}))

    def test_ambiguous_reference_forces_differs(self):
        ext = parse(form('<ChildItems><InputField name="К_Поле" id="1"/>'
                         '</ChildItems>'))
        cfg = parse(form('<ChildItems><InputField name="Поле" id="1"/>'
                         '<InputField name="рс_Поле" id="2"/></ChildItems>'))
        scope = fd.get_form_reference_scope(ext, cfg, "К_", [],
                                            dev_prefixes=["рс_"])
        current = parse('<InputField %s><DataPath>Items.Поле</DataPath>'
                        '</InputField>' % FORM_NS)
        prop = {"Key": "DataPath",
                "Old": parse('<DataPath %s>Items.Поле</DataPath>' % FORM_NS),
                "New": parse('<DataPath %s>Items.К_Поле</DataPath>' % FORM_NS)}
        status = fd.get_prop_transfer(fd.get_prop_map(current), prop, "К_",
                                      scope, {}, {})
        self.assertEqual("differs", status)
        bad = []
        fd.get_form_property_key(prop["New"], "К_", scope, {}, bad)
        self.assertEqual(
            ["ambiguous form reference К_Поле (matches Поле, рс_Поле); "
             "choose the intended target"], bad)

    def test_property_key_reference_conversions(self):
        def path_key(text):
            node = parse('<DataPath %s>%s</DataPath>' % (FORM_NS, text))
            return fd.get_form_property_key(node, "К_", self.scope,
                                            self.name_map, [])

        self.assertEqual("<DataPath>Таблица.Колонка</>|Таблица.Колонка",
                         path_key("К_Таблица.К_Колонка"))
        self.assertEqual("<DataPath>Items.Кнопка</>|Items.Кнопка",
                         path_key("Items.К_Кнопка"))
        self.assertEqual("<DataPath>~Items.Кнопка</>|~Items.Кнопка",
                         path_key("~Items.К_Кнопка"))
        # An unresolved name stays as it is and is not a bad reference.
        bad = []
        self.assertEqual("<DataPath>Нет.Поля</>|Нет.Поля",
                         fd.get_form_property_key(
                             parse('<DataPath %s>Нет.Поля</DataPath>' % FORM_NS),
                             "К_", self.scope, self.name_map, bad))
        self.assertEqual([], bad)
        # Reference names are appended even without a scope; the prefix is
        # removed from the canonical text but the raw reference is kept.
        self.assertEqual("<DataPath>Таблица.Колонка</>|"
                         "К_Таблица.К_Колонка",
                         fd.get_form_property_key(
                             parse('<DataPath %s>К_Таблица.К_Колонка</DataPath>'
                                   % FORM_NS), "К_"))

    def test_addition_source_item_and_appearance_rule(self):
        source = parse('<d:AdditionSource %s><d:Item>К_Поле</d:Item>'
                       '</d:AdditionSource>' % FORM_NS)
        item = source.find("{http://v8.1c.ru/8.3/xcf/logform}Item")
        self.assertEqual("<Item>Поле</>|Поле",
                         fd.get_form_property_key(item, "К_", self.scope,
                                                  self.name_map, []))
        rule = parse(
            '<dcsset:item %s><dcsset:selection><dcsset:item>'
            '<dcsset:field>К_Поле</dcsset:field></dcsset:item>'
            '</dcsset:selection><dcsset:appearance><dcscor:item>'
            '<dcscor:parameter>Цвет</dcscor:parameter></dcscor:item>'
            '</dcsset:appearance></dcsset:item>' % FORM_NS)
        key = fd.get_form_property_key(rule, "К_", self.scope,
                                       self.name_map, [])
        self.assertIn("<field>Поле</>", key)
        self.assertTrue(key.endswith("|Поле"))

    def test_direct_field_keeps_ps_clone_limit(self):
        # The PS canon clones a field node without its ancestors before
        # Get-FormReferenceKind, so a directly passed dcsset:field is not
        # recognised as an element reference. Reference resolution happens on
        # the whole dcsset:item. This is canonical behaviour, not a shortcut.
        wrapper = parse('<dcsset:selection %s><dcsset:item>'
                        '<dcsset:field>К_Поле</dcsset:field></dcsset:item>'
                        '</dcsset:selection>' % FORM_NS)
        field = wrapper.find(
            "{http://v8.1c.ru/8.1/data-composition-system/settings}item").find(
                "{http://v8.1c.ru/8.1/data-composition-system/settings}field")
        self.assertEqual("element", fd.get_form_reference_kind(field))
        self.assertEqual("<field>Поле</>",
                         fd.get_form_property_key(field, "К_", self.scope,
                                                  self.name_map, []))


# --------------------------------------------------------------------------
# Get-FormNameMap / Get-FormReferenceScope
# --------------------------------------------------------------------------


class NameMapTest(TempCase):
    def test_name_map_and_attribute_targets(self):
        ext = parse(form("""<ChildItems>
<InputField name="К_Новый" id="1"/><InputField name="К_Товар" id="2"/>
<InputField name="К_рс_Уже" id="3"/><InputField name="БезПрефикса" id="4"/>
</ChildItems>
<Attributes><Attribute name="К_Свой"/><Attribute name="К_Есть"/>
<Attribute name="Без"/><Attribute name="К_Занято"/></Attributes>
<Columns><Column name="К_Своя"/></Columns>"""))
        cfg = parse(form("""<ChildItems>
<InputField name="Товар" id="1"/><InputField name="рс_Товар" id="2"/>
<InputField name="рс_Уже" id="3"/><InputField name="Занято" id="4"/>
</ChildItems>
<Attributes><Attribute name="Свой"/><Attribute name="Есть"/>
<Attribute name="Занято"/></Attributes>"""))
        name_map = fd.get_form_name_map(ext, cfg, "К_",
                                        dev_prefixes=["рс_"])
        self.assertEqual({
            "к_новый": "Новый",
            "к_товар": "К_Товар",      # bare and dev-prefixed target are taken
            "к_рс_уже": "К_рс_Уже",    # already carries the dev prefix
            "к_свой": "рс_Свой",
            "к_есть": "рс_Есть",
            "к_занято": "рс_Занято",
            "к_своя": "Своя",
        }, dict(name_map))
        self.assertNotIn("безпрефикса", name_map)
        self.assertEqual({
            "к_свой": "Свой",
            "к_есть": "Есть",
            "к_занято": "Занято",
        }, dict(fd.get_form_attribute_targets(ext, cfg, "К_", [],
                                              dev_prefixes=["рс_"])))
        # A configuration module variable occupies the bare name; there is no
        # configuration attribute "Свой" in this variant.
        cfg_without_own = parse(form(
            '<Attributes><Attribute name="Есть"/></Attributes>'))
        self.assertEqual({
            "к_свой": "рс_Свой",
            "к_есть": "Есть",
            "к_занято": "Занято",
        }, dict(fd.get_form_attribute_targets(
            ext, cfg_without_own, "К_", ["Перем Свой;"],
            dev_prefixes=["рс_"])))
        # Without the extension prefix nothing is mapped.
        self.assertEqual({}, dict(fd.get_form_name_map(ext, cfg, "")))

    def test_name_map_first_spelling_wins(self):
        ext = parse(form('<ChildItems><InputField name="К_А" id="1"/>'
                         '<InputField name="к_а" id="2"/></ChildItems>'))
        cfg = parse(form("<ChildItems/>"))
        name_map = fd.get_form_name_map(ext, cfg, "К_")
        self.assertEqual({"к_а": "А"}, dict(name_map))

    def test_rename_collision_is_not_a_single_target(self):
        # "К_Поле" without its prefix collides with both "Поле" and the
        # development-prefixed "рс_Поле": the resolver must report ambiguity
        # (the transfer item becomes DIVERGED/MANUAL), never a clean match.
        hits = fd.find_scoped_form_names(["Поле", "рс_Поле"], "К_Поле", "К_",
                                         ["К_Поле"], ["рс_"])
        self.assertEqual(["Поле", "рс_Поле"], hits)
        bad = []
        scope = {"Prefix": "К_", "DevPrefixes": ("рс_",)}
        resolved = fd.resolve_form_reference_name(
            "К_Поле", ["Поле", "рс_Поле"], {}, scope, bad, ["К_Поле"])
        self.assertEqual("К_Поле", resolved)
        self.assertEqual(1, len(bad))
        # An exact name still wins over a renamed variant.
        self.assertEqual("Поле", fd.resolve_form_reference_name(
            "Поле", ["Поле", "рс_Поле"], {}, scope, [], ["Поле"]))
        # The map never sends two extension names to one target: the first
        # mapping takes the target and the next one moves to the dev prefix.
        ext = parse(form('<ChildItems><InputField name="К_А" id="1"/>'
                         '<InputField name="К_Б" id="2"/></ChildItems>'))
        cfg = parse(form('<ChildItems><InputField name="А" id="1"/>'
                         '</ChildItems>'))
        name_map = fd.get_form_name_map(ext, cfg, "К_",
                                        dev_prefixes=["рс_"])
        self.assertEqual({"к_а": "рс_А", "к_б": "Б"}, dict(name_map))
        self.assertEqual(2, len(set(name_map.values())))


# --------------------------------------------------------------------------
# Get-FormAdditionDifferences
# --------------------------------------------------------------------------


class AdditionDifferencesTest(TempCase):
    def setUp(self):
        super().setUp()
        ext = parse(form(EXT_FORM))
        cfg = parse(form(CFG_FORM))
        self.scope = fd.get_form_reference_scope(ext, cfg, "К_", [])
        self.name_map = fd.get_form_name_map(ext, cfg, "К_")

    def differences(self, source_inner, target_inner):
        source = parse('<InputField %s name="К_Поле" id="7">%s</InputField>'
                       % (FORM_NS, source_inner))
        target = parse('<InputField %s name="Поле" id="1">%s</InputField>'
                       % (FORM_NS, target_inner))
        return fd.get_form_addition_differences(
            source, target, "К_", self.scope, self.name_map)

    def test_defaults_and_plain_properties(self):
        self.assertEqual([], self.differences(
            "<Title><v8:item><v8:content>А</v8:content></v8:item></Title>"
            "<DataPath>Объект.А</DataPath>",
            "<Title><v8:item><v8:content>А</v8:content></v8:item></Title>"
            "<DataPath>Объект.А</DataPath>"))
        self.assertEqual(["Title"], self.differences(
            "<Title><v8:item><v8:content>А</v8:content></v8:item></Title>",
            "<Title><v8:item><v8:content>Б</v8:content></v8:item></Title>"))
        self.assertEqual(["Title"], self.differences(
            "<Title><v8:item><v8:content>А</v8:content></v8:item></Title>",
            "<Title><v8:item><v8:content>а</v8:content></v8:item></Title>"))
        # Visible=false in both is an explicit equal value; Visible=false only
        # in the configuration differs from the compiler default true.
        self.assertEqual([], self.differences("<Visible>false</Visible>",
                                              "<Visible>false</Visible>"))
        self.assertEqual(["Visible"], self.differences(
            "<Visible>false</Visible>", ""))
        self.assertEqual([], self.differences("", "<Visible>true</Visible>"))
        self.assertEqual(["Visible"], self.differences(
            "", "<Visible>false</Visible>"))
        # Defaults only normalise a missing side; 0 and false are different
        # explicit texts.
        self.assertEqual(["ReadOnly"], self.differences(
            "<ReadOnly>0</ReadOnly>", "<ReadOnly>false</ReadOnly>"))
        self.assertEqual([], self.differences("<Enabled>1</Enabled>", ""))
        # A property the configuration has but the extension does not is not
        # part of the addition comparison.
        self.assertEqual([], self.differences(
            "", "<HorzAlign>Left</HorzAlign>"))
        # The id service attribute does not matter.
        self.assertEqual([], self.differences(
            "<DataPath>Объект.А</DataPath>",
            '<DataPath id="9">Объект.А</DataPath>'))

    def test_command_name_is_scoped(self):
        self.assertEqual([], self.differences(
            "<CommandName>Form.Command.К_Печать</CommandName>",
            "<CommandName>Form.Command.Печать</CommandName>"))
        self.assertEqual(["CommandName"], self.differences(
            "<CommandName>Form.Command.К_Печать</CommandName>",
            "<CommandName>Form.Command.Другой</CommandName>"))

    def test_column_recursion(self):
        def attribute(columns):
            return parse('<Attribute %s name="К_Таблица">%s</Attribute>'
                         % (FORM_NS, columns))

        source = ("<Type><v8:Type>v8:ValueTable</v8:Type></Type><Columns>"
                  "<Column name=\"К_1\"><Type><v8:Type>xs:string</v8:Type>"
                  "</Type></Column><Column name=\"К_2\"/></Columns>")
        same = ("<Type><v8:Type>v8:ValueTable</v8:Type></Type><Columns>"
                "<Column name=\"1\"><Type><v8:Type>xs:string</v8:Type></Type>"
                "</Column><Column name=\"2\"/></Columns>")
        reversed_order = ("<Type><v8:Type>v8:ValueTable</v8:Type></Type>"
                          "<Columns><Column name=\"2\"/><Column name=\"1\">"
                          "<Type><v8:Type>xs:string</v8:Type></Type></Column>"
                          "</Columns>")
        type_diff = ("<Type><v8:Type>v8:ValueTable</v8:Type></Type><Columns>"
                     "<Column name=\"1\"><Type><v8:Type>xs:decimal</v8:Type>"
                     "</Type></Column><Column name=\"2\"/></Columns>")
        short = ("<Type><v8:Type>v8:ValueTable</v8:Type></Type><Columns>"
                 "<Column name=\"1\"/></Columns>")
        source_node = attribute(source)
        self.assertEqual([], fd.get_form_addition_differences(
            source_node, attribute(same), "К_", self.scope, self.name_map))
        self.assertEqual(["Columns"], fd.get_form_addition_differences(
            source_node, attribute(reversed_order), "К_", self.scope,
            self.name_map))
        # A different column type is a recursive property difference.
        self.assertEqual(["Columns"], fd.get_form_addition_differences(
            source_node, attribute(type_diff), "К_", self.scope,
            self.name_map))
        self.assertEqual(["Columns"], fd.get_form_addition_differences(
            source_node, attribute(short), "К_", self.scope, self.name_map))


# --------------------------------------------------------------------------
# Canonical text / display / type formatting
# --------------------------------------------------------------------------


class CanonTest(unittest.TestCase):
    def test_node_canon_ignores_only_service_ids(self):
        one = parse('<A xmlns="urn:x" id="1" b="2" a="1"><B id="2"> Т </B>'
                    '</A>')
        two = parse('<A xmlns="urn:x" a="1" b="2"><B> Т </B></A>')
        self.assertEqual(fd.get_node_canon(one), fd.get_node_canon(two))
        self.assertNotEqual(fd.get_node_canon(parse(
            '<A xmlns="urn:x" name="x"/>')),
            fd.get_node_canon(parse('<A xmlns="urn:x" name="y"/>')))
        self.assertNotEqual(fd.get_node_canon(parse(
            '<A xmlns="urn:x">А</A>')),
            fd.get_node_canon(parse('<A xmlns="urn:x">а</A>')))
        self.assertEqual(fd.get_node_canon(None), "")
        self.assertEqual("<A></>", fd.get_node_canon(parse('<A/>')))
        self.assertEqual("<A b=2></>", fd.get_node_canon(parse('<A b="2"/>')))
        self.assertTrue(fd.test_same_prop(one, two))
        # Different namespace prefixes but the same expanded names are equal.
        self.assertTrue(fd.test_same_prop(
            parse('<a xmlns="urn:x"><b/></a>'),
            parse('<x:a xmlns:x="urn:x"><x:b/></x:a>')))

    def test_cmp_key_prefix_and_literals(self):
        node = parse('<Type xmlns="urn:x" xmlns:cfg="urn:cfg">'
                     '<cfg:CatalogRef.К_Товар/></Type>')
        self.assertEqual("<Type><CatalogRef.Товар></></>",
                         fd.get_cmp_key(node, "К_"))
        self.assertEqual("<Type><CatalogRef.К_Товар></></>",
                         fd.get_cmp_key(node, ""))
        self.assertEqual("<A>К_Значение</>",
                         fd.get_cmp_key(parse('<A xmlns="urn:x">'
                                              'К_Значение</A>'), ""))
        self.assertIsNone(fd.get_cmp_key(None, ""))

    def test_prop_display(self):
        content = parse('<Title %s><v8:item><v8:lang>ru</v8:lang>'
                        '<v8:content>Длинный заголовок формы</v8:content>'
                        '</v8:item></Title>' % FORM_NS)
        self.assertEqual('"Длинный заголовок формы"',
                         fd.get_prop_display(content))
        long_text = "а" * 41
        self.assertEqual('"' + "а" * 40 + "\u2026" + '"',
                         fd.get_prop_display(parse(
                             '<Title %s><v8:item><v8:content>%s</v8:content>'
                             '</v8:item></Title>' % (FORM_NS, long_text))))
        self.assertEqual("{…}", fd.get_prop_display(parse(
            '<Title %s><SomeChild/></Title>' % FORM_NS)))
        self.assertEqual("Обычный текст", fd.get_prop_display(parse(
            '<Title %s>Обычный   текст</Title>' % FORM_NS)))
        self.assertEqual("", fd.get_prop_display(None))
        self.assertEqual("+Title=\"А\"", fd.get_prop_change_text({
            "Key": "Title", "Old": None,
            "New": parse('<Title %s><v8:item><v8:content>А</v8:content>'
                         '</v8:item></Title>' % FORM_NS)}))
        self.assertEqual("-Title", fd.get_prop_change_text({
            "Key": "Title", "Old": parse('<Title/>'), "New": None}))

    def test_format_type_branches(self):
        def type_of(inner):
            return parse('<Type %s>%s</Type>' % (FORM_NS, inner))

        def value(inner):
            return fd.format_type(type_of(inner))

        self.assertEqual("", fd.format_type(None))
        self.assertEqual("", fd.format_type(parse("<Type %s/>" % FORM_NS)))
        self.assertEqual("MyType", value(
            '<v8:TypeSet>cfg:MyType</v8:TypeSet>'))
        self.assertEqual("MyType", value(
            '<v8:TypeSet>d5p1:MyType</v8:TypeSet>'))
        self.assertEqual("string", value('<v8:Type>xs:string</v8:Type>'))
        self.assertEqual("string(10)", value(
            '<v8:Type>xs:string</v8:Type><v8:StringQualifiers>'
            '<v8:Length>10</v8:Length></v8:StringQualifiers>'))
        self.assertEqual("string(10,fixed)", value(
            '<v8:Type>xs:string</v8:Type><v8:StringQualifiers>'
            '<v8:Length>10</v8:Length><v8:AllowedLength>Fixed</v8:AllowedLength>'
            '</v8:StringQualifiers>'))
        self.assertEqual("decimal(10,2,nonneg)", value(
            '<v8:Type>xs:decimal</v8:Type><v8:NumberQualifiers>'
            '<v8:Digits>10</v8:Digits><v8:FractionDigits>2</v8:FractionDigits>'
            '<v8:AllowedSign>Nonnegative</v8:AllowedSign>'
            '</v8:NumberQualifiers>'))
        self.assertEqual("decimal(10,2)", value(
            '<v8:Type>xs:decimal</v8:Type><v8:NumberQualifiers>'
            '<v8:Digits>10</v8:Digits><v8:FractionDigits>2</v8:FractionDigits>'
            '</v8:NumberQualifiers>'))
        self.assertEqual("decimal(0,0)", value('<v8:Type>xs:decimal</v8:Type>'))
        self.assertEqual("boolean", value('<v8:Type>xs:boolean</v8:Type>'))
        for fractions, expected in (("Date", "date"), ("Time", "time"),
                                    ("DateTime", "dateTime")):
            self.assertEqual(expected, value(
                '<v8:Type>xs:dateTime</v8:Type><v8:DateQualifiers>'
                '<v8:DateFractions>%s</v8:DateFractions></v8:DateQualifiers>'
                % fractions))
        self.assertEqual("dateTime", value('<v8:Type>xs:dateTime</v8:Type>'))
        self.assertEqual("binary", value('<v8:Type>xs:binary</v8:Type>'))
        self.assertEqual("CatalogRef.Товар", value(
            '<v8:Type>cfg:CatalogRef.Товар</v8:Type>'))
        self.assertEqual("CatalogRef.Товар", value(
            '<v8:Type>d5p1:CatalogRef.Товар</v8:Type>'))
        self.assertEqual("ValueTable", value(
            '<v8:Type>v8:ValueTable</v8:Type>'))
        self.assertEqual("ValueTree", value('<v8:Type>v8:ValueTree</v8:Type>'))
        self.assertEqual("ValueList", value(
            '<v8:Type>v8:ValueListType</v8:Type>'))
        self.assertEqual("TypeDescription", value(
            '<v8:Type>v8:TypeDescription</v8:Type>'))
        self.assertEqual("Universal", value('<v8:Type>v8:Universal</v8:Type>'))
        self.assertEqual("FixedArray", value(
            '<v8:Type>v8:FixedArray</v8:Type>'))
        self.assertEqual("FixedStructure", value(
            '<v8:Type>v8:FixedStructure</v8:Type>'))
        self.assertEqual("FormattedString", value(
            '<v8:Type>v8ui:FormattedString</v8:Type>'))
        self.assertEqual("Picture", value('<v8:Type>v8ui:Picture</v8:Type>'))
        self.assertEqual("Color", value('<v8:Type>v8ui:Color</v8:Type>'))
        self.assertEqual("Font", value('<v8:Type>v8ui:Font</v8:Type>'))
        self.assertEqual("DCS.Color", value(
            '<v8:Type>dcsset:Color</v8:Type>'))
        self.assertEqual("DCS.Structure", value(
            '<v8:Type>dcssch:Structure</v8:Type>'))
        self.assertEqual("DCS.Item", value(
            '<v8:Type>dcscor:Item</v8:Type>'))
        self.assertEqual("SomeUnknown", value('<v8:Type>SomeUnknown</v8:Type>'))
        self.assertEqual("string | boolean", value(
            '<v8:Type>xs:string</v8:Type><v8:Type>xs:boolean</v8:Type>'))


# --------------------------------------------------------------------------
# Get-FormValidateErrors
# --------------------------------------------------------------------------


class FormValidateErrorsTest(TempCase):
    def setUp(self):
        super().setUp()
        self._missing = fd.FORM_VALIDATE_MISSING
        fd.FORM_VALIDATE_MISSING = False

    def tearDown(self):
        fd.FORM_VALIDATE_MISSING = self._missing
        super().tearDown()

    def test_parses_error_lines_and_completion(self):
        calls = []

        def runner(command):
            calls.append(command)
            return (1, "[ERROR]   первая   ошибка \n"
                       "[ERROR] вторая\n"
                       "=== Result: 2 errors, 0 warnings (10 checks) ===")

        errors = fd.get_form_validate_errors(
            "form.xml", "context.xml", "Module.bsl", runner=runner)
        self.assertEqual(["первая ошибка", "вторая"], errors)
        self.assertEqual(1, len(calls))
        self.assertEqual("-FormPath", calls[0][3])
        self.assertEqual("2147483647", calls[0][6])
        self.assertIn("-ContextFormPath", calls[0])
        self.assertIn("-ModulePath", calls[0])
        self.assertEqual(False, fd.FORM_VALIDATE_MISSING)

    def test_success_and_completion_variants(self):
        for output in (
            "=== Validation OK: Form.Форма (12 checks) ===",
            "Errors: 0, Warnings: 2",
            "=== Result: 0 errors, 1 warnings (3 checks) ===",
        ):
            self.assertEqual([], fd.get_form_validate_errors(
                "form.xml", runner=lambda command, out=output: (0, out)))

    def test_incomplete_runs_raise(self):
        cases = (
            (0, "Stopped after 30 errors. Fix and re-run."),
            (0, ""),
            (2, "=== Result: 0 errors, 0 warnings (3 checks) ==="),
            (1, "[ERROR] x\n"),
            (1, "Errors: 0, Warnings: 0"),
        )
        for exit_code, output in cases:
            with self.assertRaises(RuntimeError):
                fd.get_form_validate_errors(
                    "form.xml",
                    runner=lambda command, code=exit_code, out=output: (code, out))
        with self.assertRaisesRegex(
                RuntimeError, "stopped before checking the entire form"):
            fd.get_form_validate_errors(
                "form.xml",
                runner=lambda command: (0, "Stopped after 3 errors."))

    def test_missing_validator_is_not_an_error(self):
        missing = os.path.join(self.root, "absent-validator.py")
        self.assertEqual([], fd.get_form_validate_errors(
            "form.xml", validator_path=missing))
        self.assertTrue(fd.FORM_VALIDATE_MISSING)


class ConfigRefMapTest(TempCase):
    def test_style_items_and_pictures(self):
        style_dir = os.path.join(self.root, "StyleItems")
        picture_dir = os.path.join(self.root, "CommonPictures")
        os.makedirs(style_dir)
        os.makedirs(picture_dir)
        style_uuid = "aaaaaaaa-1111-2222-3333-444444444444"
        picture_uuid = "bbbbbbbb-1111-2222-3333-444444444444"
        self.write("StyleItems/Мой.xml",
                   '<MetaDataObject><StyleItem uuid="%s"><Properties>'
                   '<Name>Мой</Name></Properties></StyleItem>'
                   '</MetaDataObject>' % style_uuid)
        self.write("CommonPictures/Логотип.xml",
                   '<MetaDataObject><CommonPicture uuid="%s"><Properties>'
                   '<Name>Логотип</Name></Properties></CommonPicture>'
                   '</MetaDataObject>' % picture_uuid)
        self.write("StyleItems/сломан.xml", "<not-xml")
        result = fd.get_config_ref_map(self.root)
        self.assertEqual({style_uuid: "style:Мой",
                          picture_uuid: "CommonPicture.Логотип"}, result)
        self.assertEqual({}, fd.get_config_ref_map(os.path.join(self.root, "none")))

    def test_symlinked_style_file_is_not_read(self):
        outside = os.path.join(self.root, "outside.xml")
        with open(outside, "w", encoding="utf-8") as handle:
            handle.write('<MetaDataObject><StyleItem uuid="cccccccc-1111-2222-'
                         '3333-444444444444"><Properties><Name>Внешний</Name>'
                         '</Properties></StyleItem></MetaDataObject>')
        style_dir = os.path.join(self.root, "cfg", "StyleItems")
        os.makedirs(style_dir)
        link = os.path.join(style_dir, "Ссылка.xml")
        try:
            os.symlink(outside, link)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available")
        self.assertEqual({}, fd.get_config_ref_map(
            os.path.join(self.root, "cfg")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
