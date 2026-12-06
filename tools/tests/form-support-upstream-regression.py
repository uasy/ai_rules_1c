#!/usr/bin/env python3
"""Focused upstream-sync checks for the form tools (dev <- 4a8f523).

Run: python3 -B tools/tests/form-support-upstream-regression.py

Covers the substantive contracts taken from the upstream canon of
form-info.ps1 v1.16, form-validate.ps1 v1.42, form-add.ps1 v1.35 (incl. the local
-RegisterExisting) and remove-form.ps1 v1.11 into their Python ports:

* form-info — -Handlers with BSL line ranges, type qualifiers, element tags and
  own command panels, items-standard-command binding, table command-bar name,
  collapsed-page handler count, BaseForm / -Handlers hints, hint repetition after
  truncation;
* form-validate — checks 5 (Items chain, borrowed-form hint), 13 (namespace
  prefixes), 14 (descriptor / dump versions), 15 (enum values), 16 (property
  order), 18–21 (element tag, companions, properties, placement), 22 (module
  handlers), 23 (addition source), 24 (module variables), 25 (conditional
  appearance), 26 (design-time value), 27 (colour palette), 28 (form owner),
  29 (form-data conversion context);
* form-add — the -RegisterExisting contract (ready form, containment, links,
  uuid, idempotent registration) next to the normal scaffold;
* remove-form — the full form reference of upstream 93d9511a instead of the old
  "Form.<Name>" tail, with -CleanReferences.

Every fixture is synthetic and written into a temp directory with exact bytes.
No 1C platform, network, PowerShell host or real infobase is involved; passing
here is not a platform certification.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "content/skills/1c-metadata-manage/tools"
FORM_INFO = TOOLS / "1c-form-info/scripts/form-info.py"
FORM_VALIDATE = TOOLS / "1c-form-validate/scripts/form-validate.py"
FORM_ADD = TOOLS / "1c-form-scaffold/scripts/form-add.py"
REMOVE_FORM = TOOLS / "1c-form-scaffold/scripts/remove-form.py"

LOG_NS = "http://v8.1c.ru/8.3/xcf/logform"
MD_NS = "http://v8.1c.ru/8.3/MDClasses"
CONFIG_UUID = "11111111-1111-1111-1111-111111111111"
CATALOG_UUID = "22222222-2222-2222-2222-222222222222"

FORM_NS = (
    'xmlns="http://v8.1c.ru/8.3/xcf/logform"'
    ' xmlns:v8="http://v8.1c.ru/8.1/data/core"'
    ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
    ' xmlns:cfg="http://v8.1c.ru/8.1/data/enterprise/current-config"'
    ' xmlns:v8ui="http://v8.1c.ru/8.1/data/ui"'
    ' xmlns:dcsset="http://v8.1c.ru/8.1/data-composition-system/settings"'
    ' xmlns:dcscor="http://v8.1c.ru/8.1/data-composition-system/core"'
    ' xmlns:xr="http://v8.1c.ru/8.3/xcf/readable"'
)

BAR = (
    '\t<AutoCommandBar name="ФормаКоманднаяПанель" id="-1">\n'
    '\t\t<Autofill>true</Autofill>\n'
    '\t</AutoCommandBar>\n'
)


def form_text(body="", version="2.17", extra_root=""):
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<Form {FORM_NS}{extra_root} version="{version}">\n'
        f'{body}'
        '</Form>\n'
    )


def write(path, text, encoding="utf-8-sig"):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode(encoding))
    return path


def write_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def run(script, *args, cwd):
    return subprocess.run(
        [sys.executable, "-B", str(script), *[str(a) for a in args]],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def combined(run_result):
    return (run_result.stdout or "") + (run_result.stderr or "")


def config_xml(version="2.17"):
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<MetaDataObject xmlns="{MD_NS}" version="{version}">\n'
        f'\t<Configuration uuid="{CONFIG_UUID}">\n'
        '\t\t<Properties>\n'
        '\t\t\t<Name>Тест</Name>\n'
        '\t\t</Properties>\n'
        '\t\t<ChildObjects/>\n'
        '\t</Configuration>\n'
        '</MetaDataObject>\n'
    )


def catalog_xml(name="TestCatalog", uuid=CATALOG_UUID, version="2.17",
                description_length=0, code_length=0):
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<MetaDataObject xmlns="{MD_NS}" version="{version}">\n'
        f'\t<Catalog uuid="{uuid}">\n'
        '\t\t<Properties>\n'
        f'\t\t\t<Name>{name}</Name>\n'
        '\t\t\t<DefaultObjectForm/>\n'
        f'\t\t\t<DescriptionLength>{description_length}</DescriptionLength>\n'
        f'\t\t\t<CodeLength>{code_length}</CodeLength>\n'
        '\t\t</Properties>\n'
        '\t\t<ChildObjects/>\n'
        '\t</Catalog>\n'
        '</MetaDataObject>\n'
    )


def scaffold(root):
    """Minimal configuration + catalog: a valid owner for form-add / form-validate."""
    write(Path(root) / "Configuration.xml", config_xml())
    target = write(Path(root) / "Catalogs" / "TestCatalog.xml", catalog_xml())
    return target


def add_form(root, form="Main", purpose="Object"):
    return run(FORM_ADD, "-ObjectPath", Path(root) / "Catalogs" / "TestCatalog.xml",
               "-FormName", form, "-Purpose", purpose, cwd=root)


class FormInfoTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.form = self.root / "Catalogs" / "TestCatalog" / "Forms" / "Info" / "Ext" / "Form.xml"
        self.module = self.root / "Catalogs" / "TestCatalog" / "Forms" / "Info" / "Ext" / "Form" / "Module.bsl"

    def tearDown(self):
        self._tmp.cleanup()

    def write_form(self, body, version="2.17"):
        write(self.form, form_text(body, version=version))

    def write_module(self, text):
        write(self.module, text)

    def info(self, *args):
        return run(FORM_INFO, "-FormPath", self.form, *args, cwd=self.root)

    def test_handlers_show_line_ranges_and_missing_ones(self):
        self.write_form(
            BAR
            + '\t<Events>\n\t\t<Event name="OnOpen">ПриОткрытии</Event>\n\t</Events>\n'
            + '\t<ChildItems>\n'
            '\t\t<InputField name="Поле" id="1">\n'
            '\t\t\t<DataPath>Объект.Поле</DataPath>\n'
            '\t\t\t<Events>\n'
            '\t\t\t\t<Event name="OnChange">ПолеПриИзменении</Event>\n'
            '\t\t\t\t<Event name="Ошибка">НетПроцедуры</Event>\n'
            '\t\t\t</Events>\n'
            '\t\t\t<ContextMenu name="ПолеКонтекстноеМеню" id="2"/>\n'
            '\t\t\t<ExtendedTooltip name="ПолеРасширеннаяПодсказка" id="3"/>\n'
            '\t\t</InputField>\n'
            '\t</ChildItems>\n'
            '\t<Attributes>\n\t\t<Attribute name="Объект" id="5">\n\t\t\t<Type>\n'
            '\t\t\t\t<v8:Type>cfg:CatalogObject.TestCatalog</v8:Type>\n\t\t\t</Type>\n'
            '\t\t\t<MainAttribute>true</MainAttribute>\n\t\t</Attribute>\n\t</Attributes>\n'
        )
        self.write_module(
            '&НаКлиенте\n'
            'Процедура ПриОткрытии(Отказ)\n'
            'КонецПроцедуры\n'
            '\n'
            '&НаКлиенте\n'
            'Процедура ПолеПриИзменении(Элемент)\n'
            'КонецПроцедуры\n'
        )
        run_ = self.info("-Handlers")
        self.assertEqual(0, run_.returncode, combined(run_))
        self.assertIn("Module: ", run_.stdout)
        self.assertIn("OnOpen -> ПриОткрытии (lines 1-3)", run_.stdout)
        self.assertIn("OnChange: ПолеПриИзменении (lines 5-7)", run_.stdout)
        self.assertIn("Ошибка: НетПроцедуры (not in module)", run_.stdout)

        plain = self.info()
        self.assertNotIn("lines 2-3", plain.stdout)
        self.assertIn("use -Handlers to show handler names", plain.stdout)

    def test_handlers_skip_guid_events_and_extension_baseline_bindings(self):
        self.write_form(
            '\t<BaseForm version="2.17"/>\n'
            + BAR
            + '\t<ChildItems>\n'
            '\t\t<Button name="Кнопка" id="1">\n'
            '\t\t\t<Events>\n'
            '\t\t\t\t<Event name="00000000-0000-0000-0000-000000000001">ЧужоеСобытие</Event>\n'
            '\t\t\t\t<Event name="Нажатие" callType="After">СвояПроцедура</Event>\n'
            '\t\t\t</Events>\n'
            '\t\t\t<CommandName>Form.Command.К</CommandName>\n'
            '\t\t\t<ExtendedTooltip name="КнопкаРасширеннаяПодсказка" id="2"/>\n'
            '\t\t</Button>\n'
            '\t</ChildItems>\n'
            '\t<Commands>\n\t\t<Command name="К" id="1">\n\t\t\t<Action callType="After">СвояПроцедура</Action>\n\t\t</Command>\n\t</Commands>\n'
        )
        self.write_module('&НаКлиенте\nПроцедура СвояПроцедура(Элемент)\nКонецПроцедуры\n')
        run_ = self.info("-Handlers")
        self.assertEqual(0, run_.returncode, combined(run_))
        # A GUID event is stored but never called — no "not in module" noise.
        self.assertIn("00000000-0000-0000-0000-000000000001", run_.stdout)
        self.assertNotIn("ЧужоеСобытие (not in module)", run_.stdout)
        # An extension binding without callType belongs to the base form's module.
        self.assertIn("Нажатие[After]: СвояПроцедура (lines 1-3)", run_.stdout)
        self.assertNotIn("(not in module)", run_.stdout)

    def test_type_qualifiers_and_bare_decimal(self):
        self.write_form(
            BAR
            + '\t<Attributes>\n'
            '\t\t<Attribute name="Строка" id="1">\n\t\t\t<Type>\n'
            '\t\t\t\t<v8:Type>xs:string</v8:Type>\n'
            '\t\t\t\t<v8:StringQualifiers>\n\t\t\t\t\t<v8:Length>10</v8:Length>\n'
            '\t\t\t\t\t<v8:AllowedLength>Fixed</v8:AllowedLength>\n\t\t\t\t</v8:StringQualifiers>\n'
            '\t\t\t</Type>\n\t\t</Attribute>\n'
            '\t\t<Attribute name="Число" id="2">\n\t\t\t<Type>\n'
            '\t\t\t\t<v8:Type>xs:decimal</v8:Type>\n'
            '\t\t\t\t<v8:NumberQualifiers>\n\t\t\t\t\t<v8:Digits>15</v8:Digits>\n'
            '\t\t\t\t\t<v8:FractionDigits>2</v8:FractionDigits>\n'
            '\t\t\t\t\t<v8:AllowedSign>Nonnegative</v8:AllowedSign>\n\t\t\t\t</v8:NumberQualifiers>\n'
            '\t\t\t</Type>\n\t\t</Attribute>\n'
            '\t\t<Attribute name="Голое" id="3">\n\t\t\t<Type>\n'
            '\t\t\t\t<v8:Type>xs:decimal</v8:Type>\n\t\t\t</Type>\n\t\t</Attribute>\n'
            '\t</Attributes>\n'
        )
        run_ = self.info()
        self.assertEqual(0, run_.returncode, combined(run_))
        self.assertIn("string(10,fixed)", run_.stdout)
        self.assertIn("decimal(15,2,nonneg)", run_.stdout)
        self.assertIn("decimal(0,0)", run_.stdout)

    def test_element_tags_own_panels_table_command_bar_and_item_standard_command(self):
        self.write_form(
            BAR
            + '\t<ChildItems>\n'
            '\t\t<Table name="Таблица" id="1">\n'
            '\t\t\t<DataPath>Объект.Таблица</DataPath>\n'
            '\t\t\t<AutoCommandBar name="СвояПанель" id="2">\n'
            '\t\t\t\t<Autofill>false</Autofill>\n'
            '\t\t\t\t<ChildItems>\n'
            '\t\t\t\t\t<Button name="Кнопка" id="3">\n'
            '\t\t\t\t\t\t<CommandName>Form.Item.Таблица.StandardCommand.Add</CommandName>\n'
            '\t\t\t\t\t\t<ExtendedTooltip name="КнопкаРасширеннаяПодсказка" id="4"/>\n'
            '\t\t\t\t\t</Button>\n'
            '\t\t\t\t</ChildItems>\n'
            '\t\t\t</AutoCommandBar>\n'
            '\t\t\t<ContextMenu name="ТаблицаКонтекстноеМеню" id="5">\n'
            '\t\t\t\t<Autofill>false</Autofill>\n'
            '\t\t\t</ContextMenu>\n'
            '\t\t\t<ChildItems>\n'
            '\t\t\t\t<ColumnGroup name="Колонки" id="6">\n'
            '\t\t\t\t\t<ChildItems/>\n'
            '\t\t\t\t</ColumnGroup>\n'
            '\t\t\t</ChildItems>\n'
            '\t\t\t<ExtendedTooltip name="ТаблицаРасширеннаяПодсказка" id="7"/>\n'
            '\t\t</Table>\n'
            '\t</ChildItems>\n'
            '\t<Attributes>\n\t\t<Attribute name="Объект" id="10">\n\t\t\t<Type>\n'
            '\t\t\t\t<v8:Type>cfg:CatalogObject.TestCatalog</v8:Type>\n\t\t\t</Type>\n'
            '\t\t\t<MainAttribute>true</MainAttribute>\n\t\t</Attribute>\n\t</Attributes>\n'
        )
        run_ = self.info()
        self.assertEqual(0, run_.returncode, combined(run_))
        self.assertIn("[ColGroup] Колонки", run_.stdout)
        self.assertIn("[CmdBar] СвояПанель [autofill:false]", run_.stdout)
        self.assertIn("[ContextMenu] ТаблицаКонтекстноеМеню [autofill:false]", run_.stdout)
        self.assertIn("-> Таблица.Add [std]", run_.stdout)
        # The table line does not name its own panel: the panel is shown as a child instead.
        table_line = next(line for line in run_.stdout.splitlines() if "[Table] Таблица" in line)
        self.assertNotIn("cmdBar:", table_line)

    def test_table_command_bar_name_and_page_handler_count(self):
        self.write_form(
            BAR
            + '\t<ChildItems>\n'
            '\t\t<Pages name="Страницы" id="1">\n'
            '\t\t\t<ExtendedTooltip name="СтраницыРасширеннаяПодсказка" id="2"/>\n'
            '\t\t\t<ChildItems>\n'
            '\t\t\t\t<Page name="Первая" id="3">\n'
            '\t\t\t\t\t<ChildItems>\n'
            '\t\t\t\t\t\t<InputField name="Поле" id="4">\n'
            '\t\t\t\t\t\t\t<DataPath>Объект.Поле</DataPath>\n'
            '\t\t\t\t\t\t\t<Events><Event name="OnChange">ПолеПриИзменении</Event></Events>\n'
            '\t\t\t\t\t\t\t<ContextMenu name="ПолеКонтекстноеМеню" id="5"/>\n'
            '\t\t\t\t\t\t\t<ExtendedTooltip name="ПолеРасширеннаяПодсказка" id="6"/>\n'
            '\t\t\t\t\t\t</InputField>\n'
            '\t\t\t\t\t</ChildItems>\n'
            '\t\t\t\t</Page>\n'
            '\t\t\t</ChildItems>\n'
            '\t\t</Pages>\n'
            '\t\t<Table name="Таблица" id="10">\n'
            '\t\t\t<DataPath>Объект.Таблица</DataPath>\n'
            '\t\t\t<AutoCommandBar name="ОсобаяПанель" id="11"/>\n'
            '\t\t\t<ContextMenu name="ТаблицаКонтекстноеМеню" id="12"/>\n'
            '\t\t\t<ExtendedTooltip name="ТаблицаРасширеннаяПодсказка" id="13"/>\n'
            '\t\t</Table>\n'
            '\t</ChildItems>\n'
            '\t<Attributes>\n\t\t<Attribute name="Объект" id="20">\n\t\t\t<Type>\n'
            '\t\t\t\t<v8:Type>cfg:CatalogObject.TestCatalog</v8:Type>\n\t\t\t</Type>\n'
            '\t\t\t<MainAttribute>true</MainAttribute>\n\t\t</Attribute>\n\t</Attributes>\n'
        )
        self.write_module('&НаКлиенте\nПроцедура ПолеПриИзменении(Элемент)\nКонецПроцедуры\n')
        run_ = self.info("-Handlers")
        self.assertEqual(0, run_.returncode, combined(run_))
        self.assertIn("[Page] Первая (1 items, 1 handlers)", run_.stdout)
        self.assertIn("[cmdBar:ОсобаяПанель]", run_.stdout)

    def test_extension_hint_and_truncation_repeats_hints(self):
        self.write_form(
            '\t<BaseForm version="2.17"/>\n'
            + BAR
            + '\t<Events><Event name="OnOpen">ПриОткрытии</Event></Events>\n'
        )
        run_ = self.info()
        self.assertEqual(0, run_.returncode, combined(run_))
        self.assertIn("Hint: the extension's own changes to this form (vs BaseForm)", run_.stdout)
        self.assertIn("use -Handlers to show handler names", run_.stdout)

        truncated = self.info("-Limit", "3")
        self.assertIn("[TRUNCATED]", truncated.stdout)
        self.assertIn("Hint: use -Handlers to show handler names", truncated.stdout)


class FormValidateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        scaffold(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def validate(self, form, *args):
        return run(FORM_VALIDATE, "-FormPath", form, *args, cwd=self.root)

    def plain_form(self, body="", version="2.17"):
        path = self.root / "Plain.xml"
        write(path, form_text(BAR + body, version=version))
        return path

    def test_check_13_undeclared_namespace_prefix(self):
        path = self.root / "Broken.xml"
        write(path, (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<Form xmlns="{LOG_NS}" xmlns:v8="http://v8.1c.ru/8.1/data/core" version="2.17">\n'
            + BAR +
            '\t<Attributes>\n\t\t<Attribute name="Объект" id="1">\n\t\t\t<Type>\n'
            '\t\t\t\t<v8:Type>cfg:CatalogObject.TestCatalog</v8:Type>\n\t\t\t</Type>\n'
            '\t\t</Attribute>\n\t</Attributes>\n</Form>\n'
        ))
        run_ = self.validate(path)
        self.assertEqual(1, run_.returncode, combined(run_))
        self.assertIn("13. Type 'cfg:CatalogObject.TestCatalog': namespace prefix 'cfg:' is not declared", run_.stdout)

    def test_check_14_descriptor_and_dump_versions(self):
        self.assertEqual(0, add_form(self.root).returncode)
        form = self.root / "Catalogs" / "TestCatalog" / "Forms" / "Main" / "Ext" / "Form.xml"
        desc = self.root / "Catalogs" / "TestCatalog" / "Forms" / "Main.xml"
        text = form.read_text(encoding="utf-8-sig")
        write(form, text.replace('version="2.17"', 'version="2.20"'))
        run_ = self.validate(form)
        self.assertEqual(1, run_.returncode, combined(run_))
        self.assertIn("14. Format version 2.20 differs from the form descriptor Main.xml (2.17)", run_.stdout)

        write(desc, desc.read_text(encoding="utf-8-sig").replace('version="2.17"', 'version="2.20"'))
        run_ = self.validate(form)
        self.assertEqual(0, run_.returncode, combined(run_))
        self.assertIn("14. Format version 2.20 differs from the dump (2.17)", run_.stdout)

    def test_check_15_enum_values_alias_and_case(self):
        path = self.plain_form(
            '\t<ChildItems>\n'
            '\t\t<Button name="Кнопка" id="1">\n'
            '\t\t\t<Representation>TextPicture</Representation>\n'
            '\t\t\t<CommandName>Form.Command.К</CommandName>\n'
            '\t\t\t<ExtendedTooltip name="КнопкаРасширеннаяПодсказка" id="2"/>\n'
            '\t\t</Button>\n'
            '\t\t<UsualGroup name="Группа" id="3">\n'
            '\t\t\t<Representation>GroupBox</Representation>\n'
            '\t\t\t<ExtendedTooltip name="ГруппаРасширеннаяПодсказка" id="4"/>\n'
            '\t\t</UsualGroup>\n'
            '\t</ChildItems>\n'
            '\t<Commands>\n\t\t<Command name="К" id="1">\n\t\t\t<Action>К</Action>\n'
            '\t\t\t<Representation>pictureandtext</Representation>\n\t\t</Command>\n\t</Commands>\n'
        )
        run_ = self.validate(path)
        self.assertEqual(1, run_.returncode, combined(run_))
        self.assertIn("15. Button 'Кнопка': Representation 'TextPicture' is not valid for Button", run_.stdout)
        self.assertIn("use 'PictureAndText'", run_.stdout)
        self.assertIn("15. UsualGroup 'Группа': Representation 'GroupBox' is an old name", run_.stdout)
        self.assertIn("15. Command 'К': Representation 'pictureandtext' is not valid for Command", run_.stdout)
        self.assertIn("use 'TextPicture'", run_.stdout)

    def test_check_16_property_order(self):
        path = self.plain_form(
            '\t<ChildItems>\n'
            '\t\t<Table name="Таблица" id="1">\n'
            '\t\t\t<DataPath>Объект.Таблица</DataPath>\n'
            '\t\t\t<Representation>List</Representation>\n'
            '\t\t\t<ContextMenu name="ТаблицаКонтекстноеМеню" id="2"/>\n'
            '\t\t\t<AutoCommandBar name="ТаблицаКоманднаяПанель" id="3"/>\n'
            '\t\t\t<SearchStringAddition name="ТаблицаСтрокаПоиска" id="4"/>\n'
            '\t\t\t<ViewStatusAddition name="ТаблицаСостояниеПросмотра" id="5"/>\n'
            '\t\t\t<SearchControlAddition name="ТаблицаУправлениеПоиском" id="6"/>\n'
            '\t\t\t<ExtendedTooltip name="ТаблицаРасширеннаяПодсказка" id="7"/>\n'
            '\t\t</Table>\n'
            '\t</ChildItems>\n'
        )
        run_ = self.validate(path)
        self.assertEqual(1, run_.returncode, combined(run_))
        self.assertIn("16. Table 'Таблица': <Representation> stands after <DataPath>", run_.stdout)

    def test_check_18_20_21_element_tag_property_and_placement(self):
        path = self.plain_form(
            '\t<ChildItems>\n'
            '\t\t<Table name="Таблица" id="1">\n'
            '\t\t\t<ChildItems>\n'
            '\t\t\t\t<Page name="Страница" id="2">\n'
            '\t\t\t\t\t<ExtendedTooltip name="СтраницаРасширеннаяПодсказка" id="3"/>\n'
            '\t\t\t\t</Page>\n'
            '\t\t\t</ChildItems>\n'
            '\t\t\t<ContextMenu name="ТаблицаКонтекстноеМеню" id="4"/>\n'
            '\t\t\t<AutoCommandBar name="ТаблицаКоманднаяПанель" id="5"/>\n'
            '\t\t\t<SearchStringAddition name="ТаблицаСтрокаПоиска" id="6"/>\n'
            '\t\t\t<ViewStatusAddition name="ТаблицаСостояниеПросмотра" id="7"/>\n'
            '\t\t\t<SearchControlAddition name="ТаблицаУправлениеПоиском" id="8"/>\n'
            '\t\t\t<ExtendedTooltip name="ТаблицаРасширеннаяПодсказка" id="9"/>\n'
            '\t\t</Table>\n'
            '\t\t<FakeField name="Псевдо" id="10"/>\n'
            '\t</ChildItems>\n'
        )
        run_ = self.validate(path)
        self.assertEqual(1, run_.returncode, combined(run_))
        self.assertIn("18. <FakeField> 'Псевдо' is not a form element type", run_.stdout)
        self.assertIn("21. Page 'Страница' cannot be placed in Table 'Таблица'", run_.stdout)

        path = self.plain_form(
            '\t<ChildItems>\n'
            '\t\t<InputField name="Поле" id="1">\n'
            '\t\t\t<DataPath>Объект.Поле</DataPath>\n'
            '\t\t\t<CommandName/>\n'
            '\t\t\t<ContextMenu name="ПолеКонтекстноеМеню" id="2"/>\n'
            '\t\t\t<ExtendedTooltip name="ПолеРасширеннаяПодсказка" id="3"/>\n'
            '\t\t</InputField>\n'
            '\t</ChildItems>\n'
        )
        run_ = self.validate(path)
        self.assertIn("20. InputField 'Поле': <CommandName> is not a property of InputField", run_.stdout)

    def test_check_22_handler_contracts(self):
        self.assertEqual(0, add_form(self.root).returncode)
        form = self.root / "Catalogs" / "TestCatalog" / "Forms" / "Main" / "Ext" / "Form.xml"
        module = self.root / "Catalogs" / "TestCatalog" / "Forms" / "Main" / "Ext" / "Form" / "Module.bsl"
        body = '\t<Events>\n\t\t<Event name="OnOpen">ПриОткрытии</Event>\n\t</Events>\n'
        write(form, form_text(BAR + body))

        write(module, '&НаКлиенте\nПроцедура ПриОткрытии(Отказ)\nКонецПроцедуры\n')
        ok = self.validate(form)
        self.assertEqual(0, ok.returncode, combined(ok))

        write(module, '&НаКлиенте\nПроцедура Другая(Отказ)\nКонецПроцедуры\n')
        missing = self.validate(form)
        self.assertEqual(1, missing.returncode, combined(missing))
        self.assertIn("22. Form event 'OnOpen': handler 'ПриОткрытии' not found in the form module", missing.stdout)

        write(module, 'Процедура ПриОткрытии(Отказ)\nКонецПроцедуры\n')
        no_directive = self.validate(form)
        self.assertEqual(0, no_directive.returncode, combined(no_directive))
        self.assertIn("[WARN]  22. Form event 'OnOpen': handler 'ПриОткрытии'", no_directive.stdout)
        self.assertIn("no compilation directive", no_directive.stdout)

        write(module, '&НаКлиенте\nПроцедура ПриОткрытии(Отказ)\nКонецПроцедуры\n'
                      '&НаКлиенте\nПроцедура ПриОткрытии(Отказ)\nКонецПроцедуры\n')
        duplicate = self.validate(form)
        self.assertEqual(1, duplicate.returncode, combined(duplicate))
        self.assertIn("is declared 2 times in the form module", duplicate.stdout)

        write(module, '&НаКлиенте\nПроцедура ПриОткрытии(Отказ, Второй, Третий)\nКонецПроцедуры\n')
        arity = self.validate(form)
        self.assertIn("requires 3 parameters, the platform passes at most 1", arity.stdout)

    def test_check_23_addition_source(self):
        path = self.plain_form(
            '\t<ChildItems>\n'
            '\t\t<Table name="Таблица" id="1">\n'
            '\t\t\t<DataPath>Объект.Таблица</DataPath>\n'
            '\t\t\t<ContextMenu name="ТаблицаКонтекстноеМеню" id="2"/>\n'
            '\t\t\t<AutoCommandBar name="ТаблицаКоманднаяПанель" id="3"/>\n'
            '\t\t\t<SearchStringAddition name="ТаблицаСтрокаПоиска" id="4">\n'
            '\t\t\t\t<AdditionSource>\n\t\t\t\t\t<Item>НетТакой</Item>\n'
            '\t\t\t\t\t<Type>SearchStringRepresentation</Type>\n\t\t\t\t</AdditionSource>\n'
            '\t\t\t</SearchStringAddition>\n'
            '\t\t\t<ViewStatusAddition name="ТаблицаСостояниеПросмотра" id="5"/>\n'
            '\t\t\t<SearchControlAddition name="ТаблицаУправлениеПоиском" id="6"/>\n'
            '\t\t\t<ExtendedTooltip name="ТаблицаРасширеннаяПодсказка" id="7"/>\n'
            '\t\t</Table>\n'
            '\t</ChildItems>\n'
        )
        run_ = self.validate(path)
        self.assertEqual(1, run_.returncode, combined(run_))
        self.assertIn("23. SearchStringAddition 'ТаблицаСтрокаПоиска': source item 'НетТакой' not found", run_.stdout)

    def test_check_24_25_26_27_module_vars_and_form_details(self):
        form = self.plain_form(
            '\t<Attributes>\n'
            '\t\t<Attribute name="Список" id="1">\n'
            '\t\t\t<Type>\n\t\t\t\t<v8:Type>v8:ValueTable</v8:Type>\n\t\t\t</Type>\n'
            '\t\t\t<Columns><Column name="Колонка" id="2"/></Columns>\n'
            '\t\t</Attribute>\n'
            '\t\t<ConditionalAppearance>\n'
            '\t\t\t<dcsset:item>\n\t\t\t\t<dcsset:selection/>\n\t\t\t\t<dcsset:filter>\n'
            '\t\t\t\t\t<dcsset:item xsi:type="dcsset:FilterItemComparison">\n'
            '\t\t\t\t\t\t<dcsset:left xsi:type="dcsset:Field">Пропавший.Поле</dcsset:left>\n'
            '\t\t\t\t\t</dcsset:item>\n'
            '\t\t\t\t</dcsset:filter>\n\t\t\t</dcsset:item>\n'
            '\t\t</ConditionalAppearance>\n'
            '\t</Attributes>\n'
            '\t<ChildItems>\n'
            '\t\t<InputField name="Цвет" id="10">\n'
            '\t\t\t<DataPath>Список.Колонка</DataPath>\n'
            '\t\t\t<TextColor>web:Nope</TextColor>\n'
            '\t\t\t<ContextMenu name="ЦветКонтекстноеМеню" id="11"/>\n'
            '\t\t\t<ExtendedTooltip name="ЦветРасширеннаяПодсказка" id="12"/>\n'
            '\t\t</InputField>\n'
            '\t\t<InputField name="Значение" id="20">\n'
            '\t\t\t<DataPath>Список.Колонка</DataPath>\n'
            '\t\t\t<TextColor>win:GrayText</TextColor>\n'
            '\t\t\t<ContextMenu name="ЗначениеКонтекстноеМеню" id="21"/>\n'
            '\t\t\t<ExtendedTooltip name="ЗначениеРасширеннаяПодсказка" id="22"/>\n'
            '\t\t</InputField>\n'
            '\t</ChildItems>\n'
            '\t<Settings>\n'
            '\t\t<dcscor:Field xsi:type="dcscor:DesignTimeValue">Enum.Виды.EnumValue.Первый</dcscor:Field>\n'
            '\t</Settings>\n'
        )
        write(self.root / "Form" / "Module.bsl", 'Перем Список;\n')
        run_ = self.validate(form)
        self.assertEqual(1, run_.returncode, combined(run_))
        self.assertIn("24. Module variable 'Список'", run_.stdout)
        self.assertIn("25. Conditional appearance: filter field 'Пропавший.Поле'", run_.stdout)
        self.assertIn("26. Design-time value 'Enum.Виды.EnumValue.Первый'", run_.stdout)
        self.assertIn("write 'Перечисление.Виды.Первый'", run_.stdout)
        self.assertIn("27. Color 'web:Nope' is not in the platform web: palette", run_.stdout)
        self.assertIn("27. Color 'win:GrayText' is not in the platform win: palette (the platform name is win:DisabledText)", run_.stdout)

    def test_check_28_owner_and_length_bound_attributes(self):
        self.assertEqual(0, add_form(self.root).returncode)
        form = self.root / "Catalogs" / "TestCatalog" / "Forms" / "Main" / "Ext" / "Form.xml"
        text = form.read_text(encoding="utf-8-sig")
        write(form, text.replace('cfg:CatalogObject.TestCatalog', 'cfg:CatalogObject.OtherCatalog'))
        run_ = self.validate(form)
        self.assertEqual(1, run_.returncode, combined(run_))
        self.assertIn("28. Main attribute 'Объект' has type 'cfg:CatalogObject.OtherCatalog'", run_.stdout)

        write(form, form_text(
            BAR
            + '\t<ChildItems>\n'
            '\t\t<InputField name="Наименование" id="1">\n'
            '\t\t\t<DataPath>Объект.Description</DataPath>\n'
            '\t\t\t<ContextMenu name="НаименованиеКонтекстноеМеню" id="2"/>\n'
            '\t\t\t<ExtendedTooltip name="НаименованиеРасширеннаяПодсказка" id="3"/>\n'
            '\t\t</InputField>\n'
            '\t</ChildItems>\n'
            '\t<Attributes>\n\t\t<Attribute name="Объект" id="10">\n\t\t\t<Type>\n'
            '\t\t\t\t<v8:Type>cfg:CatalogObject.TestCatalog</v8:Type>\n\t\t\t</Type>\n'
            '\t\t\t<MainAttribute>true</MainAttribute>\n\t\t</Attribute>\n\t</Attributes>\n'
        ))
        run_ = self.validate(form)
        self.assertEqual(1, run_.returncode, combined(run_))
        self.assertIn("28. 'Объект.Description' is bound, but Catalog.TestCatalog has DescriptionLength=0", run_.stdout)

    def test_context_form_path_names_the_target_and_selects_its_module(self):
        self.assertEqual(0, add_form(self.root, "Main").returncode)
        self.assertEqual(0, add_form(self.root, "Other").returncode)
        form = self.root / "Catalogs" / "TestCatalog" / "Forms" / "Main" / "Ext" / "Form.xml"
        other = self.root / "Catalogs" / "TestCatalog" / "Forms" / "Other" / "Ext" / "Form.xml"
        module = self.root / "Catalogs" / "TestCatalog" / "Forms" / "Other" / "Ext" / "Form" / "Module.bsl"
        write(module, '&НаКлиенте\nПроцедура Конверт()\n\tЗначение = РеквизитФормыВЗначение("Объект");\nКонецПроцедуры\n')
        run_ = self.validate(form, "-ContextFormPath", other)
        self.assertEqual(1, run_.returncode, combined(run_))
        self.assertIn("=== Validation: Form.Other ===", run_.stdout)
        self.assertIn("29. Module.bsl line 3", run_.stdout)
        self.assertIn("&НаКлиенте", run_.stdout)

    def test_check_29_form_data_conversion_context(self):
        self.assertEqual(0, add_form(self.root).returncode)
        form = self.root / "Catalogs" / "TestCatalog" / "Forms" / "Main" / "Ext" / "Form.xml"
        module = self.root / "Catalogs" / "TestCatalog" / "Forms" / "Main" / "Ext" / "Form" / "Module.bsl"
        write(module, '&НаКлиенте\nПроцедура Конверт()\n\tЗначение = РеквизитФормыВЗначение("Объект");\nКонецПроцедуры\n')
        run_ = self.validate(form)
        self.assertEqual(1, run_.returncode, combined(run_))
        self.assertIn("29. Module.bsl line 3: РеквизитФормыВЗначение in 'Конверт' compiled &НаКлиенте", run_.stdout)

        write(module, '&НаСервере\nПроцедура Конверт()\n\tЗначение = РеквизитФормыВЗначение("Объект");\nКонецПроцедуры\n')
        run_ = self.validate(form)
        self.assertEqual(0, run_.returncode, combined(run_))

    def test_check_5_items_chain_and_borrowed_form_hint(self):
        path = self.plain_form(
            '\t<ChildItems>\n'
            '\t\t<Table name="Внешняя" id="1">\n'
            '\t\t\t<DataPath>Объект.Внешняя</DataPath>\n'
            '\t\t\t<ContextMenu name="ВнешняяКонтекстноеМеню" id="2"/>\n'
            '\t\t\t<AutoCommandBar name="ВнешняяКоманднаяПанель" id="3"/>\n'
            '\t\t\t<ExtendedTooltip name="ВнешняяРасширеннаяПодсказка" id="4"/>\n'
            '\t\t\t<SearchStringAddition name="ВнешняяСтрокаПоиска" id="5"/>\n'
            '\t\t\t<ViewStatusAddition name="ВнешняяСостояниеПросмотра" id="6"/>\n'
            '\t\t\t<SearchControlAddition name="ВнешняяУправлениеПоиском" id="7"/>\n'
            '\t\t\t<ChildItems>\n'
            '\t\t\t\t<Table name="Вложенная" id="8">\n'
            '\t\t\t\t\t<DataPath>Items.Внешняя.CurrentData.Вложенная</DataPath>\n'
            '\t\t\t\t\t<ContextMenu name="ВложеннаяКонтекстноеМеню" id="9"/>\n'
            '\t\t\t\t\t<AutoCommandBar name="ВложеннаяКоманднаяПанель" id="10"/>\n'
            '\t\t\t\t\t<ExtendedTooltip name="ВложеннаяРасширеннаяПодсказка" id="11"/>\n'
            '\t\t\t\t\t<SearchStringAddition name="ВложеннаяСтрокаПоиска" id="12"/>\n'
            '\t\t\t\t\t<ViewStatusAddition name="ВложеннаяСостояниеПросмотра" id="13"/>\n'
            '\t\t\t\t\t<SearchControlAddition name="ВложеннаяУправлениеПоиском" id="14"/>\n'
            '\t\t\t\t</Table>\n'
            '\t\t\t</ChildItems>\n'
            '\t\t</Table>\n'
            '\t\t<InputField name="Поле" id="20">\n'
            '\t\t\t<DataPath>Items.Вложенная.CurrentData.Колонка</DataPath>\n'
            '\t\t\t<ContextMenu name="ПолеКонтекстноеМеню" id="21"/>\n'
            '\t\t\t<ExtendedTooltip name="ПолеРасширеннаяПодсказка" id="22"/>\n'
            '\t\t</InputField>\n'
            '\t</ChildItems>\n'
            '\t<Attributes>\n\t\t<Attribute name="Объект" id="30">\n\t\t\t<Type>\n'
            '\t\t\t\t<v8:Type>cfg:CatalogObject.TestCatalog</v8:Type>\n\t\t\t</Type>\n'
            '\t\t\t<MainAttribute>true</MainAttribute>\n\t\t</Attribute>\n\t</Attributes>\n'
        )
        run_ = self.validate(path)
        self.assertEqual(0, run_.returncode, combined(run_))

        borrowed = self.root / "Borrowed.xml"
        write(borrowed, form_text(
            '\t<BaseForm version="2.17">\n'
            '\t\t<Attributes>\n\t\t\t<Attribute name="Объект" id="1">\n\t\t\t\t<Type>\n'
            '\t\t\t\t\t<v8:Type>cfg:CatalogObject.TestCatalog</v8:Type>\n\t\t\t\t</Type>\n'
            '\t\t\t</Attribute>\n\t\t</Attributes>\n\t</BaseForm>\n'
            + BAR
            + '\t<ChildItems>\n'
            '\t\t<InputField name="Поле" id="10">\n'
            '\t\t\t<DataPath>Объект.Поле</DataPath>\n'
            '\t\t\t<ContextMenu name="ПолеКонтекстноеМеню" id="11"/>\n'
            '\t\t\t<ExtendedTooltip name="ПолеРасширеннаяПодсказка" id="12"/>\n'
            '\t\t</InputField>\n'
            '\t</ChildItems>\n'
        ))
        run_ = self.validate(borrowed)
        self.assertEqual(1, run_.returncode, combined(run_))
        self.assertIn("(the borrowed form declares no MainAttribute)", run_.stdout)

class FormAddRegisterExistingTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        scaffold(self.root)
        self.assertEqual(0, add_form(self.root, "Main").returncode)
        self.owner = self.root / "Catalogs" / "TestCatalog.xml"

    def tearDown(self):
        self._tmp.cleanup()

    def copy_ready_form(self, name, new_uuid):
        forms = self.root / "Catalogs" / "TestCatalog" / "Forms"
        target = forms / name
        target.mkdir(parents=True)
        for src in (forms / "Main").rglob("*"):
            if src.is_file():
                dst = target / src.relative_to(forms / "Main")
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(src.read_bytes())
        desc = (forms / "Main.xml").read_text(encoding="utf-8-sig")
        desc = desc.replace("<Name>Main</Name>", f"<Name>{name}</Name>")
        desc = re.sub(r'uuid="[0-9a-fA-F-]{36}"', f'uuid="{new_uuid}"', desc, count=1)
        write(forms / f"{name}.xml", desc)

    def test_register_existing_registers_without_writing_form_files(self):
        self.copy_ready_form("Ready", "33333333-3333-3333-3333-333333333333")
        before = self.owner.read_bytes()
        run_ = run(FORM_ADD, "-ObjectPath", self.owner, "-FormName", "Ready", "-RegisterExisting", cwd=self.root)
        self.assertEqual(0, run_.returncode, combined(run_))
        self.assertIn("Existing form files (not modified):", run_.stdout)
        self.assertIn("Основная форма не менялась (-RegisterExisting)", run_.stdout)
        after = self.owner.read_text(encoding="utf-8-sig")
        self.assertIn("<Form>Ready</Form>", after)
        # DefaultObjectForm still names Main.
        self.assertIn("<DefaultObjectForm>Catalog.TestCatalog.Form.Main</DefaultObjectForm>", after)
        self.assertNotEqual(before, self.owner.read_bytes())

        again = run(FORM_ADD, "-ObjectPath", self.owner, "-FormName", "Ready", "-RegisterExisting", cwd=self.root)
        self.assertEqual(0, again.returncode, combined(again))
        self.assertIn("Already registered: <Form>Ready</Form> in ChildObjects — nothing to do, no file written", again.stdout)

    def test_register_existing_conflicts_and_bad_ready_forms_are_refused(self):
        self.copy_ready_form("Ready", "44444444-4444-4444-4444-444444444444")
        conflict = run(FORM_ADD, "-ObjectPath", self.owner, "-FormName", "Ready",
                       "-RegisterExisting", "-SetDefault", cwd=self.root)
        self.assertEqual(2, conflict.returncode, combined(conflict))
        self.assertIn("-RegisterExisting только регистрирует готовую форму: -SetDefault", conflict.stderr)

        wrong_name = run(FORM_ADD, "-ObjectPath", self.owner, "-FormName", "Main", "-RegisterExisting", cwd=self.root)
        self.assertEqual(0, wrong_name.returncode, combined(wrong_name))  # Main is already registered

        # Descriptor whose Properties/Name does not match the file name.
        forms = self.root / "Catalogs" / "TestCatalog" / "Forms"
        desc = (forms / "Ready.xml").read_text(encoding="utf-8-sig")
        write(forms / "Mismatch.xml", desc.replace("<Name>Ready</Name>", "<Name>Other</Name>"))
        (forms / "Mismatch").mkdir()
        for src in (forms / "Ready").rglob("*"):
            if src.is_file():
                dst = forms / "Mismatch" / src.relative_to(forms / "Ready")
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(src.read_bytes())
        mismatch = run(FORM_ADD, "-ObjectPath", self.owner, "-FormName", "Mismatch", "-RegisterExisting", cwd=self.root)
        self.assertEqual(1, mismatch.returncode, combined(mismatch))
        self.assertIn("называет форму 'Other'", mismatch.stderr)
        self.assertNotIn("<Form>Mismatch</Form>", self.owner.read_text(encoding="utf-8-sig"))

        # Same uuid as another form of the owner.
        self.copy_ready_form("Twin", "44444444-4444-4444-4444-444444444444")
        twin = run(FORM_ADD, "-ObjectPath", self.owner, "-FormName", "Twin", "-RegisterExisting", cwd=self.root)
        self.assertEqual(1, twin.returncode, combined(twin))
        self.assertIn("совпадает с uuid формы", twin.stderr)

    def test_register_existing_requires_canonical_namespaces(self):
        forms = self.root / "Catalogs" / "TestCatalog" / "Forms"
        before = self.owner.read_bytes()

        # The descriptor is read as metadata: MetaDataObject/Form of any other schema is refused.
        self.copy_ready_form("FakeNs", "77777777-7777-7777-7777-777777777777")
        desc = forms / "FakeNs.xml"
        write(desc, desc.read_text(encoding="utf-8-sig").replace(
            'xmlns="http://v8.1c.ru/8.3/MDClasses"', 'xmlns="http://example.com/fake"', 1))
        run_ = run(FORM_ADD, "-ObjectPath", self.owner, "-FormName", "FakeNs",
                   "-RegisterExisting", cwd=self.root)
        self.assertEqual(1, run_.returncode, combined(run_))
        self.assertIn("не дескриптор формы (ожидается MetaDataObject/Form)", run_.stderr)
        self.assertEqual(before, self.owner.read_bytes(), "the owner changed after a refused registration")

        # The form body must be logform:Form, not an element that merely has the local name.
        self.copy_ready_form("FakeFormNs", "88888888-8888-8888-8888-888888888888")
        form = forms / "FakeFormNs" / "Ext" / "Form.xml"
        write(form, form.read_text(encoding="utf-8-sig").replace(
            'xmlns="http://v8.1c.ru/8.3/xcf/logform"', 'xmlns="http://example.com/fake"', 1))
        run_ = run(FORM_ADD, "-ObjectPath", self.owner, "-FormName", "FakeFormNs",
                   "-RegisterExisting", cwd=self.root)
        self.assertEqual(1, run_.returncode, combined(run_))
        self.assertIn("не управляемая форма (ожидается корень logform:Form)", run_.stderr)
        self.assertEqual(before, self.owner.read_bytes(), "the owner changed after a refused registration")

    @unittest.skipIf(os.name == "nt", "POSIX symlink fixture")
    def test_register_existing_refuses_a_linked_form_component(self):
        # A link in the middle of the form path (Ext) resolves outside Forms; the lexical
        # containment alone cannot see it, the link check does — and nothing is written.
        forms = self.root / "Catalogs" / "TestCatalog" / "Forms"
        outside = self.root.parent / f"{self.root.name}-ext-outside"
        (outside / "Form").mkdir(parents=True)
        (outside / "Form.xml").write_text(form_text(BAR), encoding="utf-8-sig")
        (outside / "Form" / "Module.bsl").write_text("", encoding="utf-8-sig")
        self.copy_ready_form("LinkedExt", "99999999-9999-9999-9999-999999999999")
        form_dir = forms / "LinkedExt"
        shutil.rmtree(form_dir / "Ext")
        (form_dir / "Ext").symlink_to(outside, target_is_directory=True)
        before = self.owner.read_bytes()
        run_ = run(FORM_ADD, "-ObjectPath", self.owner, "-FormName", "LinkedExt",
                   "-RegisterExisting", cwd=self.root)
        self.assertEqual(1, run_.returncode, combined(run_))
        self.assertIn("ведёт через ссылку", run_.stderr)
        self.assertEqual(before, self.owner.read_bytes(), "the owner changed after a refused registration")

    @unittest.skipIf(os.name == "nt", "POSIX symlink fixture")
    def test_register_existing_refuses_a_linked_form_directory(self):
        outside = self.root.parent / f"{self.root.name}-outside"
        outside.mkdir()
        forms = self.root / "Catalogs" / "TestCatalog" / "Forms"
        (outside / "Ext" / "Form").mkdir(parents=True)
        (outside / "Ext" / "Form.xml").write_text(form_text(BAR), encoding="utf-8-sig")
        (outside / "Ext" / "Form" / "Module.bsl").write_text("", encoding="utf-8-sig")
        desc = (forms / "Main.xml").read_text(encoding="utf-8-sig")
        desc = desc.replace("<Name>Main</Name>", "<Name>Linked</Name>")
        write(forms / "Linked.xml", desc)
        (forms / "Linked").symlink_to(outside, target_is_directory=True)
        run_ = run(FORM_ADD, "-ObjectPath", self.owner, "-FormName", "Linked", "-RegisterExisting", cwd=self.root)
        self.assertEqual(1, run_.returncode, combined(run_))
        self.assertIn("ведёт через ссылку", run_.stderr)
        self.assertNotIn("<Form>Linked</Form>", self.owner.read_text(encoding="utf-8-sig"))


class RemoveFormReferenceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        scaffold(self.root)
        self.assertEqual(0, add_form(self.root, "Main").returncode)
        self.owner = self.root / "Catalogs" / "TestCatalog.xml"

    def tearDown(self):
        self._tmp.cleanup()

    def other_catalog_with_reference(self):
        value = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<MetaDataObject xmlns="{MD_NS}" version="2.17">\n'
            '\t<Catalog uuid="55555555-5555-5555-5555-555555555555">\n'
            '\t\t<Properties>\n\t\t\t<Name>Other</Name>\n'
            '\t\t\t<DefaultListForm>CommonForm.Main</DefaultListForm>\n'
            '\t\t</Properties>\n'
            '\t\t<ChildObjects>\n'
            '\t\t\t<Attribute uuid="66666666-6666-6666-6666-666666666666">\n'
            '\t\t\t\t<Properties>\n\t\t\t\t\t<Name>Владелец</Name>\n'
            '\t\t\t\t\t<Type>\n\t\t\t\t\t\t<Type>CatalogRef.TestCatalog</Type>\n\t\t\t\t\t</Type>\n'
            '\t\t\t\t\t<ChoiceForm>Catalog.TestCatalog.Form.Main</ChoiceForm>\n'
            '\t\t\t\t</Properties>\n'
            '\t\t\t</Attribute>\n'
            '\t\t</ChildObjects>\n'
            '\t</Catalog>\n'
            '</MetaDataObject>\n'
        )
        write(self.root / "Catalogs" / "Other.xml", value)
        return self.root / "Catalogs" / "Other.xml"

    def test_tail_match_is_not_a_reference(self):
        # "CommonForm.Main" and "Catalog.TestCatalog.Form.Main": only the full reference blocks.
        other = self.other_catalog_with_reference()
        blocked = run(REMOVE_FORM, "-ObjectName", "TestCatalog", "-FormName", "Main", "-SrcDir", self.root / "Catalogs", "-Force", cwd=self.root)
        self.assertEqual(2, blocked.returncode, combined(blocked))
        self.assertIn("Catalog.TestCatalog.Form.Main", combined(blocked))
        self.assertNotIn("CommonForm.Main", combined(blocked))
        self.assertTrue((self.root / "Catalogs" / "TestCatalog" / "Forms" / "Main" / "Ext" / "Form.xml").is_file())
        self.assertIn("CommonForm.Main", other.read_text(encoding="utf-8-sig"))

        cleaned = run(REMOVE_FORM, "-ObjectName", "TestCatalog", "-FormName", "Main", "-SrcDir", self.root / "Catalogs", "-Force",
                      "-CleanReferences", cwd=self.root)
        self.assertEqual(0, cleaned.returncode, combined(cleaned))
        text = other.read_text(encoding="utf-8-sig")
        self.assertNotIn("Catalog.TestCatalog.Form.Main", text)
        self.assertIn("CommonForm.Main", text, "a tail-matching foreign reference must stay untouched")


class RemoveFormGuardTest(unittest.TestCase):
    """The local vendor-support gate of remove-form.py: the shared
    support_guard.assert_edit_allowed(owner, 'editable') runs before the first mutation.

    A form of a locked owner is refused even with -Force; -DryRun stays read-only and
    reports the plan without the gate; SUPPORT_GUARD=warn allows with a warning, 'off'
    allows, and a ParentConfigurations.bin of 32 bytes or less means "off support".
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        scaffold(self.root)
        self.assertEqual(0, add_form(self.root, "Main").returncode)
        self.owner = self.root / "Catalogs" / "TestCatalog.xml"
        self.form = self.root / "Catalogs" / "TestCatalog" / "Forms" / "Main" / "Ext" / "Form.xml"
        self.quarantine = self.root / "Catalogs" / ".remove-form-quarantine"

    def tearDown(self):
        self._tmp.cleanup()

    def locked_bin(self):
        # {6,G,K, ... 0,0,<uuid> — the object is on the lock (best flag 0) and K > 0.
        payload = "{6,0,1," + f"0,0,{CATALOG_UUID.lower()}," + "0,0,00000000,"
        self.assertGreater(len(payload.encode("utf-8")), 32)
        return payload.encode("utf-8")

    def set_support(self, mode):
        write(self.root / ".dev.env", f"SUPPORT_GUARD={mode}\n")

    def remove(self, *extra):
        return run(REMOVE_FORM, "-ObjectName", "TestCatalog", "-FormName", "Main",
                   "-SrcDir", self.root / "Catalogs", *extra, cwd=self.root)

    def test_locked_object_is_refused_even_with_force(self):
        write_bytes(self.root / "Ext" / "ParentConfigurations.bin", self.locked_bin())
        self.set_support("deny")
        before = self.owner.read_bytes()
        run_ = self.remove("-Force")
        self.assertNotEqual(0, run_.returncode, combined(run_))
        self.assertIn("[support-guard]", run_.stderr)
        self.assertEqual(before, self.owner.read_bytes(), "the owner changed after a refused removal")
        self.assertTrue(self.form.is_file(), "the form was deleted although the object is locked")
        self.assertFalse(self.quarantine.exists(), "the quarantine was created before the guard")

    def test_warn_allows_a_locked_object_with_a_warning(self):
        write_bytes(self.root / "Ext" / "ParentConfigurations.bin", self.locked_bin())
        self.set_support("warn")
        run_ = self.remove("-Force")
        self.assertEqual(0, run_.returncode, combined(run_))
        self.assertIn("[support-guard] ПРЕДУПРЕЖДЕНИЕ", run_.stderr)
        self.assertFalse(self.form.exists(), "the form survived an allowed removal")
        self.assertFalse(self.quarantine.exists(), "the quarantine was not cleared after commit")

    def test_off_allows_a_locked_object(self):
        write_bytes(self.root / "Ext" / "ParentConfigurations.bin", self.locked_bin())
        self.set_support("off")
        run_ = self.remove("-Force")
        self.assertEqual(0, run_.returncode, combined(run_))
        self.assertNotIn("[support-guard]", run_.stderr)
        self.assertFalse(self.form.exists(), "the form survived an allowed removal")

    def test_short_support_bin_means_off_support_and_allows(self):
        # 32 bytes or less: vendor support was removed completely — edits are free.
        write_bytes(self.root / "Ext" / "ParentConfigurations.bin", b"{6,0,1,0,0,short")
        self.set_support("deny")
        run_ = self.remove("-Force")
        self.assertEqual(0, run_.returncode, combined(run_))
        self.assertFalse(self.form.exists(), "the form survived a removal of an off-support object")

    def test_dry_run_prints_the_plan_without_the_guard(self):
        write_bytes(self.root / "Ext" / "ParentConfigurations.bin", self.locked_bin())
        self.set_support("deny")
        before = self.owner.read_bytes()
        run_ = self.remove("-DryRun")
        self.assertEqual(0, run_.returncode, combined(run_))
        self.assertIn("Planned changes:", run_.stdout)
        self.assertNotIn("[support-guard]", run_.stderr)
        self.assertEqual(before, self.owner.read_bytes(), "a dry run changed the owner")
        self.assertTrue(self.form.is_file(), "a dry run deleted the form")
        self.assertFalse(self.quarantine.exists(), "a dry run created the quarantine")


if __name__ == "__main__":
    unittest.main(verbosity=2)
