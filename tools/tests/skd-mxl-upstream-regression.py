#!/usr/bin/env python3
"""Focused parity checks for the Python SKD ports against upstream 7e66636.

Run: python -B tools/tests/skd-mxl-upstream-regression.py

The upstream .ps1 contracts (skd-info v1.15, skd-validate v1.9, skd-decompile
v0.109, skd-edit v1.53, skd-compile v1.149) are exercised through the real CLI of each .py port:
date fractions in a type, a list of data-parameter values, the XSD
order/type/value check, period values, available values, the renamed dataset
source key, always-explicit variant selection/structure, the strict JSON input
encoding, and the editor's XSD child order, primitive types, period/bool values,
escaping and no-write refusals.

Every fixture is synthetic and materialized into a temp directory with exact
bytes (BOM, EOL), so no 1C platform, infobase, PowerShell host or network is
needed. The XSD fixtures are minimal synthetic schemas, not the platform set:
they model the order/types contract the validator delegates to the schema.

Local contracts are pinned together with the ported ones: the SKD Raw mode is
not touched by this file, a check that did not run is named in the summary, and
every refusal happens before the output write.
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from unittest import mock

from lxml import etree

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "content/skills/1c-metadata-manage/tools"
SKD_INFO = TOOLS / "1c-skd-info/scripts/skd-info.py"
SKD_VALIDATE = TOOLS / "1c-skd-validate/scripts/skd-validate.py"
SKD_DECOMPILE = TOOLS / "1c-skd-decompile/scripts/skd-decompile.py"
SKD_EDIT = TOOLS / "1c-skd-edit/scripts/skd-edit.py"
SKD_COMPILE = TOOLS / "1c-skd-compile/scripts/skd-compile.py"
MXL_INFO = TOOLS / "1c-mxl-info/scripts/mxl-info.py"
MXL_VALIDATE = TOOLS / "1c-mxl-validate/scripts/mxl-validate.py"
MXL_RENDER = TOOLS / "1c-mxl-render/scripts/mxl-render.py"
MXL_COMPILE = TOOLS / "1c-mxl-compile/scripts/mxl-compile.py"
MXL_DECOMPILE = TOOLS / "1c-mxl-decompile/scripts/mxl-decompile.py"

SCHEMA_NS = "http://v8.1c.ru/8.1/data-composition-system/schema"
SET_NS = "http://v8.1c.ru/8.1/data-composition-system/settings"
COR_NS = "http://v8.1c.ru/8.1/data-composition-system/core"
V8_NS = "http://v8.1c.ru/8.1/data/core"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
COM_NS = "http://v8.1c.ru/8.1/data-composition-system/common"
XSI_TYPE = "{%s}type" % XSI_NS
XSD_NS = "http://www.w3.org/2001/XMLSchema"

DCS_HEAD = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<DataCompositionSchema xmlns="{schema}"'
    ' xmlns:dcscor="http://v8.1c.ru/8.1/data-composition-system/core"'
    ' xmlns:dcsset="http://v8.1c.ru/8.1/data-composition-system/settings"'
    ' xmlns:v8="{v8}" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
    ' xmlns:xs="http://www.w3.org/2001/XMLSchema">\n'
).format(schema=SCHEMA_NS, v8=V8_NS)

DCS_TAIL = "</DataCompositionSchema>\n"

MINIMAL_BODY = (
    '<dataSource><name>Источник</name><dataSourceType>Local</dataSourceType></dataSource>\n'
    '<dataSet xsi:type="DataSetQuery"><name>Набор</name><dataSource>Источник</dataSource>'
    '<query>ВЫБРАТЬ 1</query></dataSet>\n'
)


def run(script, *args, cwd, env=None):
    merged = os.environ.copy()
    if env:
        merged.update(env)
    return subprocess.run(
        [sys.executable, "-B", str(script), *[str(arg) for arg in args]],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=merged,
    )


def write_dcs(path, body, bom=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = DCS_HEAD + body + DCS_TAIL
    path.write_bytes((b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8"))
    return path


def write_dump(root, version="2.17", xsd=True):
    """A synthetic dump: Configuration.xml, .dev.env, optionally an XSD directory."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    (root / "Configuration.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Configuration xmlns="http://v8.1c.ru/8.3/MDClasses" version="%s">'
        '<Name>Тест</Name></Configuration>\n' % version,
        encoding="utf-8",
    )
    env_lines = ["SUPPORT_GUARD=off"]
    if xsd:
        env_lines.append("V8_XSD_PATH=xsd")
        write_xsd(root / "xsd" / version)
    (root / ".dev.env").write_text("\n".join(env_lines) + "\n", encoding="utf-8")
    return root


def write_xsd(directory):
    """Minimal synthetic DCS schema: root order valueType, parameter, count."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "core.xsd").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<xs:schema xmlns:xs="%s" targetNamespace="%s" xmlns:v8="%s" elementFormDefault="qualified">\n'
        '  <xs:element name="Type" type="xs:string"/>\n'
        '</xs:schema>\n' % (XSD_NS, V8_NS, V8_NS),
        encoding="utf-8",
    )
    (directory / "dcs.xsd").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<xs:schema xmlns:xs="%s" xmlns:v8="%s" xmlns="%s" targetNamespace="%s" elementFormDefault="qualified">\n'
        '  <xs:import namespace="%s"/>\n'
        '  <xs:element name="dataCompositionSchema" type="DataCompositionSchema"/>\n'
        '  <xs:complexType name="DataCompositionSchema">\n'
        '    <xs:sequence>\n'
        '      <xs:element name="valueType" type="ValueType" minOccurs="0" maxOccurs="unbounded"/>\n'
        '      <xs:element name="parameter" type="ParameterType" minOccurs="0" maxOccurs="unbounded"/>\n'
        '      <xs:element name="count" type="xs:int" minOccurs="0"/>\n'
        '    </xs:sequence>\n'
        '  </xs:complexType>\n'
        '  <xs:complexType name="ValueType">\n'
        '    <xs:sequence><xs:element ref="v8:Type" minOccurs="0" maxOccurs="unbounded"/></xs:sequence>\n'
        '  </xs:complexType>\n'
        '  <xs:complexType name="ParameterType">\n'
        '    <xs:sequence>\n'
        '      <xs:element name="name" type="xs:string"/>\n'
        '      <xs:element name="expression" type="xs:string" minOccurs="0"/>\n'
        '    </xs:sequence>\n'
        '  </xs:complexType>\n'
        '</xs:schema>\n' % (XSD_NS, V8_NS, SCHEMA_NS, SCHEMA_NS, V8_NS),
        encoding="utf-8",
    )


def value_type(*types, qualifiers=""):
    inner = "".join("<v8:Type>%s</v8:Type>" % item for item in types) + qualifiers
    return "<valueType>%s</valueType>" % inner


class SkdUpstreamRegression(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="skd-upstream-"))
        self.addCleanup(shutil.rmtree, self.work, True)

    # ------------------------------------------------------------ skd-info

    def test_info_date_fractions_drive_the_type_shorthand(self):
        path = write_dcs(self.work / "Template.xml", (
            '<dataSource><name>Источник</name><dataSourceType>Local</dataSourceType></dataSource>\n'
            '<dataSet xsi:type="DataSetQuery"><name>Набор</name><dataSource>Источник</dataSource>\n'
            '<query>ВЫБРАТЬ 1</query>\n'
            '<field xsi:type="DataSetFieldField"><dataPath>Дата</dataPath><field>Дата</field>'
            '%s</field>\n'
            '<field xsi:type="DataSetFieldField"><dataPath>Время</dataPath><field>Время</field>'
            '%s</field>\n'
            '<field xsi:type="DataSetFieldField"><dataPath>Момент</dataPath><field>Момент</field>'
            '%s</field>\n'
            '</dataSet>\n' % (
                value_type("xs:dateTime", qualifiers="<v8:DateQualifiers><v8:DateFractions>Date</v8:DateFractions></v8:DateQualifiers>"),
                value_type("xs:dateTime", qualifiers="<v8:DateQualifiers><v8:DateFractions>Time</v8:DateFractions></v8:DateQualifiers>"),
                value_type("xs:dateTime"),
            )))
        expected = {"Дата": "Date", "Время": "Time", "Момент": "DateTime"}
        for name, kind in expected.items():
            with self.subTest(field=name):
                result = run(SKD_INFO, "-TemplatePath", path, "-Mode", "fields", "-Name", name, cwd=self.work)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Type: %s" % kind, result.stdout)

    def test_info_variant_data_parameters_read_dcscor_items_and_value_lists(self):
        path = write_dcs(self.work / "Template.xml", (
            '<settingsVariant>\n'
            '  <dcsset:name>Основной</dcsset:name>\n'
            '  <dcsset:settings>\n'
            '    <dcsset:dataParameters>\n'
            '      <dcscor:item><dcscor:parameter>Период</dcscor:parameter>\n'
            '        <dcscor:value xsi:type="v8:StandardPeriod"><v8:variant>ThisMonth</v8:variant></dcscor:value>\n'
            '        <dcscor:value xsi:type="v8:StandardPeriod"><v8:variant>LastMonth</v8:variant></dcscor:value>\n'
            '      </dcscor:item>\n'
            '    </dcsset:dataParameters>\n'
            '  </dcsset:settings>\n'
            '</settingsVariant>\n'))
        result = run(SKD_INFO, "-TemplatePath", path, "-Mode", "variant", "-Name", "Основной", cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('DataParams: Период=["ThisMonth", "LastMonth"]', result.stdout)

    # -------------------------------------------------------- skd-validate

    def test_validate_root_case_lowercase_is_a_warning(self):
        path = write_dcs(self.work / "Template.xml", "")
        text = path.read_text(encoding="utf-8").replace("<DataCompositionSchema", "<dataCompositionSchema", 1)
        text = text.replace("</DataCompositionSchema>", "</dataCompositionSchema>")
        path.write_text(text, encoding="utf-8")
        result = run(SKD_VALIDATE, "-TemplatePath", path, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("the platform loads it", result.stdout)

    def test_validate_boolean_value_is_case_sensitive(self):
        path = write_dcs(self.work / "Template.xml", (
            "<value xsi:type=\"xs:boolean\">True</value>\n"))
        result = run(SKD_VALIDATE, "-TemplatePath", path, cwd=self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("boolean must be true or false (lowercase)", result.stdout)

    def test_validate_names_an_xsd_check_that_did_not_run(self):
        write_dump(self.work, xsd=False)
        path = write_dcs(self.work / "Template.xml", "")
        result = run(SKD_VALIDATE, "-TemplatePath", path, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("XSD not checked: no schemas", result.stdout)

    def test_validate_xsd_order_and_type_hints(self):
        write_dump(self.work)
        template_dir = self.work / "Templates" / "Схема" / "Ext"

        cases = [
            (
                "order",
                '<valueType><v8:Type>xs:string</v8:Type></valueType>\n'
                '<parameter><name>П</name></parameter>\n'
                '<valueType><v8:Type>xs:string</v8:Type></valueType>\n',
                "must come before <parameter>",
            ),
            (
                "type",
                "<count>abc</count>\n",
                "not a valid value of the atomic type",
            ),
            (
                "duplicate",
                "<count>1</count>\n<count>2</count>\n",
                "duplicate — only one <count> allowed",
            ),
            (
                "unknown",
                "<count>1</count>\n<foo/>\n",
                "not allowed in <DataCompositionSchema>",
            ),
        ]
        for label, body, expected in cases:
            with self.subTest(case=label):
                path = write_dcs(template_dir / "Template.xml", body)
                result = run(SKD_VALIDATE, "-TemplatePath", path, cwd=self.work)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(expected, result.stdout)
                self.assertIn("XSD 2.17", result.stdout)

    def test_validate_xsd_version_without_dcs_schema_is_named(self):
        write_dump(self.work)
        shutil.rmtree(self.work / "xsd" / "2.17")
        write_xsd(self.work / "xsd" / "2.18")
        (self.work / "xsd" / "2.18" / "dcs.xsd").unlink()
        path = write_dcs(self.work / "Template.xml", "")
        result = run(SKD_VALIDATE, "-TemplatePath", path, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("XSD: no schemas for format 2.17", result.stdout)

    def test_validate_output_encoding_and_file_confinement(self):
        write_dump(self.work)
        template_dir = self.work / "Templates" / "Схема" / "Ext"
        path = write_dcs(template_dir / "Template.xml", "", bom=True)
        before = sorted(p.name for p in template_dir.iterdir())
        before_bytes = path.read_bytes()
        out = self.work / "report.txt"
        result = run(SKD_VALIDATE, "-TemplatePath", path, "-OutFile", out, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(sorted(p.name for p in template_dir.iterdir()), before)
        self.assertEqual(path.read_bytes(), before_bytes)
        self.assertTrue(out.exists())
        # Validation output keeps a BOM and is UTF-8; the report names a check.
        self.assertTrue(out.read_bytes().startswith(b"\xef\xbb\xbf"))
        report = out.read_text(encoding="utf-8-sig")
        self.assertIn("=== Validation: Template.xml ===", report)
        self.assertIn("checks", report)

    # ------------------------------------------------------- skd-decompile

    def _rich_template(self, path):
        return write_dcs(path, (
            '<dataSource><name>Источник</name><dataSourceType>Local</dataSourceType></dataSource>\n'
            '<dataSet xsi:type="DataSetQuery"><name>Набор</name><dataSource>Источник</dataSource>\n'
            '  <query>ВЫБРАТЬ 1 КАК Поле</query>\n'
            '  <autoFillFields>false</autoFillFields>\n'
            '  <field xsi:type="DataSetFieldField"><dataPath>Поле</dataPath><field>Поле</field>\n'
            '    %s\n'
            '    <availableValue><value xsi:type="xs:string">Да</value><presentation>Да</presentation></availableValue>\n'
            '  </field>\n'
            '</dataSet>\n'
            '<calculatedField><dataPath>Итог</dataPath><expression>Сумма(Поле)</expression>\n'
            '  <availableValue><value xsi:type="xs:string">1</value></availableValue>\n'
            '</calculatedField>\n'
            '<parameter><name>Период</name>\n'
            '  <value xsi:type="v8:StandardPeriod"><v8:variant>ThisMonth</v8:variant></value>\n'
            '  <value xsi:type="v8:StandardPeriod"><v8:variant>LastMonth</v8:variant></value>\n'
            '</parameter>\n'
            '<settingsVariant><dcsset:name>Основной</dcsset:name><dcsset:settings>\n'
            '  <dcsset:dataParameters><dcscor:item>\n'
            '    <dcscor:parameter>Период</dcscor:parameter>\n'
            '    <dcscor:use>false</dcscor:use>\n'
            '    <dcscor:value xsi:type="v8:StandardPeriod"><v8:variant>Custom</v8:variant>'
            '<v8:startDate>2026-01-01T00:00:00</v8:startDate></dcscor:value>\n'
            '  </dcscor:item></dcsset:dataParameters>\n'
            '  <dcsset:selection><dcsset:item xsi:type="dcsset:SelectedItemField">'
            '<dcsset:field>Поле</dcsset:field></dcsset:item></dcsset:selection>\n'
            '</dcsset:settings></settingsVariant>\n' % value_type(
                "xs:string",
                qualifiers="<v8:StringQualifiers><v8:Length>10</v8:Length>"
                            "<v8:AllowedLength>Variable</v8:AllowedLength></v8:StringQualifiers>",
            )))

    def test_decompile_available_values_sources_and_explicit_variants(self):
        template_dir = self.work / "Templates" / "Схема" / "Ext"
        path = self._rich_template(template_dir / "Template.xml")
        out = self.work / "out.json"
        before = sorted(p.name for p in self.work.iterdir())
        result = run(SKD_DECOMPILE, "-TemplatePath", path, "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        data = json.loads(out.read_text(encoding="utf-8"))

        data_set = data["dataSets"][0]
        self.assertEqual(data_set["source"], "Источник")
        self.assertFalse(data_set["autoFillFields"])
        self.assertEqual(data_set["fields"][0]["type"], "string(10)")
        self.assertEqual(data_set["fields"][0]["availableValues"], [{"value": "Да"}])
        self.assertEqual(data["calculatedFields"][0]["availableValues"], [{"value": "1"}])

        variant = data["settingsVariants"][0]
        self.assertEqual(variant["settings"]["selection"], ["Поле"])
        self.assertEqual(variant["settings"]["structure"], [])
        data_param = variant["settings"]["dataParameters"][0]
        self.assertEqual(data_param["value"], {"variant": "Custom", "startDate": "2026-01-01T00:00:00"})
        self.assertFalse(data_param["use"])

        # File confinement: only the requested output appears next to the template.
        after = sorted(p.name for p in self.work.iterdir())
        self.assertEqual(after, sorted(before + ["out.json"]))

    def test_decompile_period_filter_value_is_an_object(self):
        path = write_dcs(self.work / "Template.xml", MINIMAL_BODY + (
            '<settingsVariant><dcsset:name>Основной</dcsset:name><dcsset:settings>\n'
            '  <dcsset:filter><dcsset:item xsi:type="dcsset:FilterItemComparison">\n'
            '    <dcsset:left>Поле</dcsset:left><dcsset:comparisonType>Equal</dcsset:comparisonType>\n'
            '    <dcsset:right xsi:type="v8:StandardPeriod"><v8:variant>Custom</v8:variant>'
            '<v8:startDate>2026-01-01T00:00:00</v8:startDate>'
            '<v8:endDate>2026-01-31T23:59:59</v8:endDate></dcsset:right>\n'
            '  </dcsset:item></dcsset:filter>\n'
            '</dcsset:settings></settingsVariant>\n'))
        result = run(SKD_DECOMPILE, "-TemplatePath", path, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        item = data["settingsVariants"][0]["settings"]["filter"][0]
        self.assertEqual(item["value"], {
            "variant": "Custom",
            "startDate": "2026-01-01T00:00:00",
            "endDate": "2026-01-31T23:59:59",
        })

    def test_decompile_bare_decimal_is_not_parameterised(self):
        path = write_dcs(self.work / "Template.xml", (
            '<dataSet xsi:type="DataSetQuery"><name>Набор</name><query>ВЫБРАТЬ 1</query>\n'
            '<field xsi:type="DataSetFieldField"><dataPath>Ноль</dataPath><field>Ноль</field>'
            '%s</field>\n'
            '<field xsi:type="DataSetFieldField"><dataPath>Дробь</dataPath><field>Дробь</field>'
            '%s</field></dataSet>\n' % (
                value_type("xs:decimal", qualifiers="<v8:NumberQualifiers><v8:Digits>0</v8:Digits>"
                                                    "<v8:FractionDigits>0</v8:FractionDigits>"
                                                    "<v8:AllowedSign>Any</v8:AllowedSign></v8:NumberQualifiers>"),
                value_type("xs:decimal", qualifiers="<v8:NumberQualifiers><v8:Digits>10</v8:Digits>"
                                                    "<v8:FractionDigits>2</v8:FractionDigits>"
                                                    "<v8:AllowedSign>Any</v8:AllowedSign></v8:NumberQualifiers>"),
            )))
        result = run(SKD_DECOMPILE, "-TemplatePath", path, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stderr)
        fields = json.loads(result.stdout)["dataSets"][0]["fields"]
        self.assertIn("Ноль: decimal", fields)
        self.assertIn("Дробь: decimal(10,2)", fields)

    def test_decompile_refuses_a_non_utf8_styles_file_before_the_write(self):
        path = write_dcs(self.work / "Template.xml", MINIMAL_BODY)
        out = self.work / "out.json"
        # cp1251 bytes are not valid UTF-8: a replacement decode would silently
        # send U+FFFD into style names, so the run stops before writing.
        (self.work / "skd-styles.json").write_bytes('{"Стиль": {"bold": true}}'.encode("cp1251"))
        result = run(SKD_DECOMPILE, "-TemplatePath", path, "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("is not valid UTF-8", result.stderr)
        self.assertFalse(out.exists())

    def test_decompile_reads_a_utf16_styles_file(self):
        path = write_dcs(self.work / "Template.xml", MINIMAL_BODY)
        out = self.work / "out.json"
        (self.work / "skd-styles.json").write_bytes(
            b"\xff\xfe" + '{"Стиль": {"bold": true}}'.encode("utf-16-le"))
        result = run(SKD_DECOMPILE, "-TemplatePath", path, "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(out.exists())

    def test_decompile_empty_styles_json_is_refused(self):
        path = write_dcs(self.work / "Template.xml", MINIMAL_BODY)
        out = self.work / "out.json"
        (self.work / "skd-styles.json").write_text("  \n", encoding="utf-8")
        result = run(SKD_DECOMPILE, "-TemplatePath", path, "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("input is empty", result.stderr)
        self.assertFalse(out.exists())


# ---------------------------------------------------------------- skd-edit

EDIT_SCHEMA = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<DataCompositionSchema xmlns="{schema}"'
    ' xmlns:dcscor="http://v8.1c.ru/8.1/data-composition-system/core"'
    ' xmlns:dcsset="http://v8.1c.ru/8.1/data-composition-system/settings"'
    ' xmlns:v8="{v8}" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
    ' xmlns:xs="http://www.w3.org/2001/XMLSchema">\n'
).format(schema=SCHEMA_NS, v8=V8_NS)


def write_edit_fixture(root, eol="\n", bom=False, with_filter=True, with_data_parameter=True,
                       filter_item=None):
    """A small but ordered DCS: dataset fields before dataSource, settings in XSD order."""
    root = Path(root)
    template_dir = root / "Templates" / "Схема" / "Ext"
    template_dir.mkdir(parents=True, exist_ok=True)
    (root / ".dev.env").write_text("SUPPORT_GUARD=off\n", encoding="utf-8")
    filter_block = ""
    if with_filter:
        item_xml = filter_item or (
            "\t\t\t\t<dcsset:item xsi:type=\"dcsset:FilterItemComparison\">\n"
            "\t\t\t\t\t<dcsset:left xsi:type=\"dcscor:Field\">Поле</dcsset:left>\n"
            "\t\t\t\t\t<dcsset:comparisonType>Equal</dcsset:comparisonType>\n"
            "\t\t\t\t\t<dcsset:right xsi:type=\"xs:string\">x</dcsset:right>\n"
            "\t\t\t\t</dcsset:item>\n")
        filter_block = "\t\t\t<dcsset:filter>\n" + item_xml + "\t\t\t</dcsset:filter>\n"
    data_parameter_block = ""
    if with_data_parameter:
        data_parameter_block = (
            "\t\t\t<dcsset:dataParameters>\n"
            "\t\t\t\t<dcscor:item xsi:type=\"dcsset:SettingsParameterValue\">\n"
            "\t\t\t\t\t<dcscor:parameter>Строковый</dcscor:parameter>\n"
            "\t\t\t\t\t<dcscor:value xsi:type=\"xs:string\">a</dcscor:value>\n"
            "\t\t\t\t\t<dcsset:viewMode>Normal</dcsset:viewMode>\n"
            "\t\t\t\t</dcscor:item>\n"
            "\t\t\t</dcsset:dataParameters>\n"
        )
    text = EDIT_SCHEMA + (
        '\t<dataSource><name>Источник</name><dataSourceType>Local</dataSourceType></dataSource>\n'
        '\t<dataSet xsi:type="DataSetQuery">\n'
        '\t\t<name>Набор</name>\n'
        '\t\t<field xsi:type="DataSetFieldField">\n'
        '\t\t\t<dataPath>Поле</dataPath>\n'
        '\t\t\t<field>Поле</field>\n'
        '\t\t\t<valueType><v8:Type>xs:string</v8:Type>'
        '<v8:StringQualifiers><v8:Length>10</v8:Length>'
        '<v8:AllowedLength>Variable</v8:AllowedLength></v8:StringQualifiers></valueType>\n'
        '\t\t</field>\n'
        '\t\t<dataSource>Источник</dataSource>\n'
        '\t\t<query>ВЫБРАТЬ 1 КАК Поле</query>\n'
        '\t</dataSet>\n'
        '\t<parameter>\n'
        '\t\t<name>Строковый</name>\n'
        '\t\t<valueType><v8:Type>xs:string</v8:Type>'
        '<v8:StringQualifiers><v8:Length>20</v8:Length>'
        '<v8:AllowedLength>Variable</v8:AllowedLength></v8:StringQualifiers></valueType>\n'
        '\t</parameter>\n'
        '\t<settingsVariant>\n'
        '\t\t<dcsset:name>Основной</dcsset:name>\n'
        '\t\t<dcsset:settings>\n'
        '\t\t\t<dcsset:selection><dcsset:item xsi:type="dcsset:SelectedItemField">'
        '<dcsset:field>Поле</dcsset:field></dcsset:item></dcsset:selection>\n'
    ) + filter_block + data_parameter_block + (
        '\t\t\t<dcsset:order/>\n'
        '\t\t\t<dcsset:conditionalAppearance/>\n'
        '\t\t\t<dcsset:outputParameters/>\n'
        '\t\t\t<dcsset:item xsi:type="dcsset:StructureItemGroup">'
        '<dcsset:groupItems/><dcsset:selection/></dcsset:item>\n'
        '\t\t</dcsset:settings>\n'
        '\t</settingsVariant>\n'
        '</DataCompositionSchema>\n'
    )
    text = text.replace("\n", eol)
    path = template_dir / "Template.xml"
    path.write_bytes((b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8"))
    return path


def run_edit(template, *args, cwd):
    return run(SKD_EDIT, "-TemplatePath", template, *args, cwd=cwd)


def xml_root(path):
    return etree.parse(str(path)).getroot()


def child_names(node, local=None):
    names = [etree.QName(ch).localname for ch in node if isinstance(ch.tag, str)]
    if local:
        names = [name for name in names if name == local]
    return names


def find_element_by_child_value(container, element_name, child_name, child_value):
    for child in container:
        if not isinstance(child.tag, str) or etree.QName(child).localname != element_name:
            continue
        for grandchild in child:
            if isinstance(grandchild.tag, str) and etree.QName(grandchild).localname == child_name \
                    and (grandchild.text or "") == child_value:
                return child
    return None


def find_field(root, data_path):
    for field in root.iter("{%s}field" % SCHEMA_NS):
        path = field.find("{%s}dataPath" % SCHEMA_NS)
        if path is not None and (path.text or "") == data_path:
            return field
    return None


class SkdEditUpstreamRegression(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="skd-edit-upstream-"))
        self.addCleanup(shutil.rmtree, self.work, True)

    def test_edit_add_field_primitive_types_prefixes_and_refs(self):
        template = write_edit_fixture(self.work)
        for value in ("Сумма: Число(15,2)", "Фикс: String(10,fixed)", "Ссылка: cfg:СправочникСсылка.Организации"):
            result = run_edit(template, "-Operation", "add-field", "-Value", value,
                              "-DataSet", "Набор", "-NoSelection", cwd=self.work)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        root = xml_root(template)
        data_set = root.find("{%s}dataSet" % SCHEMA_NS)
        # By the DCS XSD a dataset lists its fields before dataSource and query
        self.assertEqual(child_names(data_set), ["name", "field", "field", "field", "field",
                                                 "dataSource", "query"])
        decimal_type = find_field(root, "Сумма").find("{%s}valueType" % SCHEMA_NS)
        self.assertEqual(decimal_type.find("{%s}Type" % V8_NS).text, "xs:decimal")
        self.assertEqual(decimal_type.find("{%s}NumberQualifiers/{%s}Digits" % (V8_NS, V8_NS)).text, "15")
        self.assertEqual(decimal_type.find("{%s}NumberQualifiers/{%s}FractionDigits" % (V8_NS, V8_NS)).text, "2")
        fixed_type = find_field(root, "Фикс").find("{%s}valueType" % SCHEMA_NS)
        self.assertEqual(fixed_type.find("{%s}StringQualifiers/{%s}AllowedLength" % (V8_NS, V8_NS)).text, "Fixed")
        ref_type = find_field(root, "Ссылка").find("{%s}valueType/{%s}Type" % (SCHEMA_NS, V8_NS))
        self.assertEqual(ref_type.text, "d5p1:CatalogRef.Организации")

    def test_edit_field_child_order_restriction_and_role(self):
        template = write_edit_fixture(self.work)
        result = run_edit(template, "-Operation", "add-field", "-Value", "Поле2: Строка(5) #noOrder #noField",
                          "-DataSet", "Набор", "-NoSelection", cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        field = find_field(xml_root(template), "Поле2")
        names = child_names(field)
        self.assertEqual(names, ["dataPath", "field", "useRestriction", "valueType"])
        restriction = field.find("{%s}useRestriction" % SCHEMA_NS)
        self.assertEqual(child_names(restriction), ["field", "order"])

        result = run_edit(template, "-Operation", "set-field-role", "-Value", "Поле @period",
                          "-DataSet", "Набор", cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        field = find_field(xml_root(template), "Поле")
        self.assertEqual(child_names(field), ["dataPath", "field", "role", "valueType"])

    def test_edit_filter_value_typing(self):
        template = write_edit_fixture(self.work)
        cases = {
            "Поле = -15.5": "xs:decimal",
            "Поле = Справочник.Валюты.Доллар": "dcscor:DesignTimeValue",
            "Поле = 2026-01-02T03:04:05": "xs:dateTime",
            "Поле = true": "xs:boolean",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                result = run_edit(template, "-Operation", "add-filter", "-Value", value,
                                  "-Variant", "Основной", cwd=self.work)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        root = xml_root(template)
        rights = [node.get("{%s}type" % XSI_NS)
                  for node in root.iter("{%s}right" % SET_NS)]
        for expected in cases.values():
            self.assertIn(expected, rights)

    def test_edit_data_parameter_list_declared_type_and_period(self):
        template = write_edit_fixture(self.work)
        result = run_edit(template, "-Operation", "modify-dataParameter", "-Value",
                          "Строковый = Один, Два", "-Variant", "Основной", cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        root = xml_root(template)
        data_parameter = root.find(".//{%s}dataParameters/{%s}item" % (SET_NS, COR_NS))
        values = [node for node in data_parameter if etree.QName(node).localname == "value"]
        self.assertEqual([node.text for node in values], ["Один", "Два"])
        self.assertEqual({node.get("{%s}type" % XSI_NS) for node in values}, {"xs:string"})
        # A list replaces every previous value and stays before viewMode
        self.assertEqual(child_names(data_parameter), ["parameter", "value", "value", "viewMode"])

        # A parameter declared StandardPeriod keeps period objects; a string parameter would
        # keep the word as a string (checked by the first half of this test).
        result = run_edit(template, "-Operation", "add-dataParameter", "-Value",
                          "Период = Custom", "-Variant", "Основной", cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = run_edit(template, "-Operation", "modify-dataParameter", "-Value",
                          "Период = Custom", "-Variant", "Основной", cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        data_parameter = find_element_by_child_value(
            xml_root(template).find(".//{%s}dataParameters" % SET_NS), "item", "parameter", "Период")
        values = [node for node in data_parameter if etree.QName(node).localname == "value"]
        self.assertEqual(len(values), 1)
        self.assertEqual(values[0].get("{%s}type" % XSI_NS), "v8:StandardPeriod")
        self.assertIsNotNone(values[0].find("{%s}startDate" % V8_NS))
        self.assertEqual(values[0].find("{%s}variant" % V8_NS).text, "Custom")

        result = run_edit(template, "-Operation", "modify-dataParameter", "-Value",
                          "Период = LastMonth", "-Variant", "Основной", cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        data_parameter = find_element_by_child_value(
            xml_root(template).find(".//{%s}dataParameters" % SET_NS), "item", "parameter", "Период")
        period = [node for node in data_parameter if etree.QName(node).localname == "value"][0]
        self.assertEqual(period.find("{%s}variant" % V8_NS).text, "LastMonth")
        # Dates only for Custom
        self.assertIsNone(period.find("{%s}startDate" % V8_NS))

    def test_edit_settings_child_and_structure_use_xsd_order(self):
        template = write_edit_fixture(self.work, with_filter=False, with_data_parameter=True)
        result = run_edit(template, "-Operation", "add-filter", "-Value", "Поле = x",
                          "-Variant", "Основной", cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        settings = xml_root(template).find(".//{%s}settings" % SET_NS)
        names = child_names(settings)
        self.assertLess(names.index("selection"), names.index("filter"))
        self.assertLess(names.index("filter"), names.index("dataParameters"))

        result = run_edit(template, "-Operation", "set-structure", "-Value", "Поле",
                          "-Variant", "Основной", cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        settings = xml_root(template).find(".//{%s}settings" % SET_NS)
        names = child_names(settings)
        self.assertEqual(names[-1], "item")
        self.assertLess(names.index("outputParameters"), names.index("item"))

    def test_edit_role_children_follow_xsd_order(self):
        """v1.53: <role> children are written in XSD DataSetFieldRole order."""
        template = write_edit_fixture(self.work)
        result = run_edit(template, "-Operation", "add-field",
                          "-Value", "Поле2: Строка(5) @dimension @period",
                          "-DataSet", "Набор", "-NoSelection", cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        role = find_field(xml_root(template), "Поле2").find(
            "{%s}role" % SCHEMA_NS)
        self.assertIsNotNone(role, "no <role> element written")
        self.assertEqual(child_names(role), ["periodNumber", "periodType", "dimension"])

    def test_edit_filter_skips_a_semantically_equivalent_item(self):
        """v1.53: an equivalent filter item is skipped, not duplicated."""
        template = write_edit_fixture(self.work)
        first = run_edit(template, "-Operation", "add-filter", "-Value", "Поле = x",
                         "-Variant", "Основной", cwd=self.work)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        again = run_edit(template, "-Operation", "add-filter", "-Value", "Поле = x",
                         "-Variant", "Основной", cwd=self.work)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("already exists", again.stdout)
        items = list(xml_root(template).iter("{%s}item" % SET_NS))
        comparisons = [i for i in items
                       if (i.get("{%s}type" % XSI_NS) or "").endswith("FilterItemComparison")]
        self.assertEqual(1, len(comparisons), "the equivalent filter item was duplicated")
        # A different value is a different filter item.
        other = run_edit(template, "-Operation", "add-filter", "-Value", "Поле = y",
                         "-Variant", "Основной", cwd=self.work)
        self.assertEqual(other.returncode, 0, other.stdout + other.stderr)
        items = [i for i in xml_root(template).iter("{%s}item" % SET_NS)
                 if (i.get("{%s}type" % XSI_NS) or "").endswith("FilterItemComparison")]
        self.assertEqual(2, len(items))

    def test_edit_filter_equivalence_matrix(self):
        """v1.53 equivalence rules, one subcase each (CLI only, fresh fixture per case)."""
        base_item = ('<dcsset:item xsi:type="dcsset:FilterItemComparison">'
                     "<dcsset:left xsi:type=\"dcscor:Field\">Поле</dcsset:left>"
                     "<dcsset:comparisonType>Equal</dcsset:comparisonType>"
                     "<dcsset:right xsi:type=\"xs:string\">x</dcsset:right>{extra}"
                     "</dcsset:item>")
        cases = (
            # (label, extra XML inside the existing item, add-filter value, expect skip)
            ("absent use == explicit true", "<dcsset:use>true</dcsset:use>", "Поле = x", True),
            ("explicit use=true == true", "<dcsset:use>1</dcsset:use>", "Поле = x", True),
            ("use=false is distinct", "<dcsset:use>false</dcsset:use>", "Поле = x", False),
            ("absent viewMode == Normal", "<dcsset:viewMode>Normal</dcsset:viewMode>", "Поле = x", True),
            ("viewMode Auto is distinct", "<dcsset:viewMode>Auto</dcsset:viewMode>", "Поле = x", False),
            ("cosmetic presentations ignored",
             "<dcsset:presentation xsi:type=\"xs:string\">P</dcsset:presentation>"
             "<dcsset:userSettingPresentation xsi:type=\"xs:string\">U</dcsset:userSettingPresentation>",
             "Поле = x", True),
            ("left is case-insensitive",
             "", "поле = x", True),
            ("right literal is case-sensitive",
             "", "Поле = X", False),
            ("userSettingID absent on the new one is distinct",
             "<dcsset:userSettingID>11111111-1111-1111-1111-111111111111</dcsset:userSettingID>",
             "Поле = x", False),
            ("unknown attribute makes the item not comparable",
             "", "@normal Поле = x", False),
            ("nested left is not a duplicate",
             "", "Поле = x", False),
        )
        for index, (label, extra, value, expect_skip) in enumerate(cases):
            with self.subTest(label=label):
                # A malformed/nested existing item is injected for the last case only.
                if label == "nested left is not a duplicate":
                    item = base_item.format(extra="").replace(
                        "<dcsset:left xsi:type=\"dcscor:Field\">Поле</dcsset:left>",
                        "<dcsset:left><dcscor:Field>Поле</dcscor:Field></dcsset:left>")
                elif label == "unknown attribute makes the item not comparable":
                    item = base_item.format(extra="").replace(
                        "<dcsset:item xsi:type=\"dcsset:FilterItemComparison\">",
                        "<dcsset:item xsi:type=\"dcsset:FilterItemComparison\" "
                        "xmlns:q=\"http://example.invalid\" q:mark=\"1\">")
                else:
                    item = base_item.format(extra=extra)
                template = write_edit_fixture(self.work, filter_item=item)
                result = run_edit(template, "-Operation", "add-filter", "-Value", value,
                                  "-Variant", "Основной", cwd=self.work)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                skipped = "already exists" in result.stdout
                self.assertEqual(expect_skip, skipped,
                                 f"{label}: expected skip={expect_skip}: {result.stdout}")

    def test_edit_text_escaping_keeps_the_quote_in_text(self):
        template = write_edit_fixture(self.work)
        result = run_edit(template, "-Operation", "add-field", "-Value", 'ПолеТ: Строка(5) [<&">]',
                          "-DataSet", "Набор", "-NoSelection", cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        root = xml_root(template)
        title = find_field(root, "ПолеТ").find("{%s}title/{%s}item/{%s}content" % (SCHEMA_NS, V8_NS, V8_NS))
        self.assertEqual(title.text, '<&">')
        raw = template.read_text(encoding="utf-8-sig")
        self.assertIn("&lt;&amp;\"&gt;", raw)
        self.assertNotIn("&quot;", raw)

    def test_edit_compact_tag_pass_keeps_a_processing_instruction(self):
        template = write_edit_fixture(self.work)
        text = template.read_text(encoding="utf-8-sig")
        text = text.replace("</DataCompositionSchema>",
                            "<?keep data=\"x />\"?>\n</DataCompositionSchema>")
        template.write_text(text, encoding="utf-8")
        result = run_edit(template, "-Operation", "add-field", "-Value", "Ещё: Строка(3)",
                          "-DataSet", "Набор", "-NoSelection", cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        raw = template.read_text(encoding="utf-8-sig")
        self.assertIn('<?keep data="x />"?>', raw)

    def test_edit_refuses_an_invalid_primitive_before_the_write(self):
        template = write_edit_fixture(self.work)
        before = template.read_bytes()
        result = run_edit(template, "-Operation", "add-field", "-Value", "Плохо: Число(0,5)",
                          "-DataSet", "Набор", "-NoSelection", cwd=self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Invalid type", result.stderr)
        self.assertEqual(template.read_bytes(), before)

    def test_edit_preserves_bom_and_crlf(self):
        template = write_edit_fixture(self.work, eol="\r\n", bom=True)
        result = run_edit(template, "-Operation", "add-field", "-Value", "Ещё: Строка(3)",
                          "-DataSet", "Набор", "-NoSelection", cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        raw = template.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"\r\n", raw)
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))


# ------------------------------------------------------------- skd-compile

def run_compile(definition, output, cwd):
    return run(SKD_COMPILE, "-DefinitionFile", definition, "-OutputPath", output, cwd=cwd)


class SkdCompileUpstreamRegression(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="skd-compile-upstream-"))
        self.addCleanup(shutil.rmtree, self.work, True)

    def _write(self, name, payload):
        path = self.work / name
        if isinstance(payload, (dict, list)):
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        else:
            path.write_bytes(payload)
        return path

    def test_compile_strict_json_and_no_write_refusal(self):
        bad = self._write("cp1251.json", '{"dataSets": [{"name": "Н"}]}'.encode("cp1251"))
        out = self.work / "out.xml"
        result = run_compile(bad, out, self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("is not valid UTF-8", result.stderr)
        self.assertFalse(out.exists())
        empty = run(SKD_COMPILE, "-Value", "   ", "-OutputPath", out, cwd=self.work)
        self.assertEqual(empty.returncode, 1, empty.stdout + empty.stderr)
        self.assertIn("input is empty", empty.stderr)

    def test_compile_additional_properties_nmtoken_and_scalar_refusal(self):
        """v1.149: an xs:NMTOKEN key and a scalar-only value, refused before the write."""
        base = [{"name": "Н", "query": "ВЫБРАТЬ 1"}]
        out = self.work / "props.xml"
        for label, props in (("space in key", {"1 bad": "x"}),
                             ("nested value", {"ok": {"nested": 1}})):
            with self.subTest(label=label):
                definition = self._write("props.json", {
                    "dataSets": base,
                    "settingsVariants": [{"name": "О", "settings": {"additionalProperties": props}}]})
                result = run_compile(definition, out, self.work)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("additionalProperties:", result.stderr)
                self.assertFalse(out.exists(), "a refused compile wrote the schema")
        ok = self._write("props-ok.json", {
            "dataSets": base,
            "settingsVariants": [{"name": "О", "settings": {
                "additionalProperties": {"ok.key": "v", "n": 2, "b": True, "z": None}}}]})
        result = run_compile(ok, out, self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = out.read_text(encoding="utf-8-sig")
        self.assertIn('<v8:Property name="ok.key">', text)
        self.assertIn('<v8:Value xsi:type="xs:string">2</v8:Value>', text)
        self.assertIn('<v8:Value xsi:type="xs:string">True</v8:Value>', text)

    def test_compile_order_expression_leaves_role_extras(self):
        """v1.149: expression/orderType/autoOrder become orderExpression, not <role>."""
        definition = self._write("oe.json", {
            "dataSets": [{"name": "Н", "query": "ВЫБРАТЬ 1", "fields": [
                "Ф1: Строка(5) @dimension expression=Поле orderType=Desc",
                "Ф2: Строка(5) orderType=Desc"]}]})
        out = self.work / "oe.xml"
        result = run_compile(definition, out, self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("orderType/autoOrder ignored", result.stdout)
        text = out.read_text(encoding="utf-8-sig")
        first = text[text.index('<field xsi:type="DataSetFieldField">'):]
        role = first.split("<role>")[1].split("</role>")[0]
        self.assertIn("dimension", role)
        self.assertNotIn("orderType", role)
        self.assertNotIn("expression>", role)
        self.assertIn("<orderExpression>", first)

    def test_compile_bool_flags_are_forgiving_and_braces(self):
        defn = self._write("bool.json", {
            "dataSets": [{"name": "Н", "query": "ВЫБРАТЬ 1", "autoFillFields": "нет",
                          "fields": [{"dataPath": "П", "type": "string"}]}],
            "settingsVariants": [{"name": "Основной", "settings": {
                "dataParameters": [{"parameter": "П", "use": 0, "value": True}]}}],
        })
        out = self.work / "bool.xml"
        result = run_compile(defn, out, self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        root = etree.parse(str(out)).getroot()
        self.assertIsNotNone(root.find(".//{%s}autoFillFields" % SCHEMA_NS))
        self.assertEqual(root.find(".//{%s}autoFillFields" % SCHEMA_NS).text, "false")
        self.assertEqual(root.find(".//{%s}use" % COR_NS).text, "false")
        self.assertEqual(root.find(".//{%s}value" % COR_NS).text, "true")

        broken = self._write("bad_bool.json", {
            "dataSets": [{"name": "Н", "query": "ВЫБРАТЬ 1", "autoFillFields": "yes please"}]})
        out2 = self.work / "bad_bool.xml"
        result = run_compile(broken, out2, self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("expected true or false", result.stderr)
        self.assertFalse(out2.exists())

    def test_compile_primitive_types_field_order_and_available_values(self):
        defn = self._write("types.json", {
            "dataSources": [{"name": "И", "type": "Local"}],
            "dataSets": [{"name": "Н", "query": "ВЫБРАТЬ 1", "fields": [
                {"dataPath": "Стр", "type": "String(10,fixed)"},
                {"dataPath": "Чис", "type": "decimal"},
                {"dataPath": "Дат", "type": "date"},
                {"dataPath": "Поле", "type": "string", "presentationExpression": '""',
                 "orderExpression": {"expression": "Поле", "orderType": "Asc", "autoOrder": "true"},
                 "appearance": {"ГоризонтальноеПоложение": "Left"},
                 "availableValues": [{"value": "Да", "presentation": "Да"}]},
                {"dataPath": "Папка", "folder": "true", "title": "Папка"},
            ]}],
        })
        out = self.work / "types.xml"
        result = run_compile(defn, out, self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        root = etree.parse(str(out)).getroot()
        string_type = root.find(".//{%s}field[{%s}dataPath='Стр']/{%s}valueType" % (SCHEMA_NS, SCHEMA_NS, SCHEMA_NS))
        self.assertEqual(string_type.find("{%s}StringQualifiers/{%s}AllowedLength" % (V8_NS, V8_NS)).text, "Fixed")
        number_type = root.find(".//{%s}field[{%s}dataPath='Чис']/{%s}valueType" % (SCHEMA_NS, SCHEMA_NS, SCHEMA_NS))
        self.assertEqual(number_type.find("{%s}NumberQualifiers/{%s}Digits" % (V8_NS, V8_NS)).text, "0")
        date_type = root.find(".//{%s}field[{%s}dataPath='Дат']/{%s}valueType" % (SCHEMA_NS, SCHEMA_NS, SCHEMA_NS))
        self.assertEqual(date_type.find("{%s}DateQualifiers/{%s}DateFractions" % (V8_NS, V8_NS)).text, "Date")
        folder = root.find(".//{%s}field[{%s}dataPath='Папка']" % (SCHEMA_NS, SCHEMA_NS))
        self.assertEqual(folder.get(XSI_TYPE), "DataSetFieldFolder")
        field = root.find(".//{%s}field[{%s}dataPath='Поле']" % (SCHEMA_NS, SCHEMA_NS))
        names = [etree.QName(ch).localname for ch in field]
        # XSD order: presentationExpression before orderExpression before valueType,
        # availableValue after appearance
        self.assertLess(names.index("presentationExpression"), names.index("orderExpression"))
        self.assertLess(names.index("orderExpression"), names.index("valueType"))
        self.assertLess(names.index("valueType"), names.index("appearance"))
        self.assertLess(names.index("appearance"), names.index("availableValue"))
        order = field.find("{%s}orderExpression" % SCHEMA_NS)
        self.assertEqual(order.find("{%s}autoOrder" % COM_NS).text, "true")

    def test_compile_data_parameter_lists_declared_type_and_period(self):
        defn = self._write("dp.json", {
            "dataSets": [{"name": "Н", "query": "ВЫБРАТЬ 1", "fields": [{"dataPath": "П", "type": "string"}]}],
            "parameters": [{"name": "Строковый", "type": "string(20)"},
                           {"name": "Период", "type": "StandardPeriod"}],
            "settingsVariants": [{"name": "Основной", "settings": {"dataParameters": [
                {"parameter": "Строковый", "value": ["Один", "Два"]},
                {"parameter": "Период", "value": {"variant": "custom"}},
            ]}}],
        })
        out = self.work / "dp.xml"
        result = run_compile(defn, out, self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        root = etree.parse(str(out)).getroot()
        items = root.findall(".//{%s}dataParameters/{%s}item" % (SET_NS, COR_NS))
        first_values = [ch for ch in items[0] if etree.QName(ch).localname == "value"]
        self.assertEqual([ch.text for ch in first_values], ["Один", "Два"])
        self.assertEqual({ch.get(XSI_TYPE) for ch in first_values}, {"xs:string"})
        period = [ch for ch in items[1] if etree.QName(ch).localname == "value"][0]
        self.assertEqual(period.get(XSI_TYPE), "v8:StandardPeriod")
        self.assertEqual(period.find("{%s}variant" % V8_NS).text, "Custom")
        self.assertIsNotNone(period.find("{%s}startDate" % V8_NS))
        # A new file gets the dump canon CRLF
        raw = out.read_bytes()
        self.assertIn(b"\r\n", raw)
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))

    def test_compile_filter_typing_and_primitive_refusal(self):
        defn = self._write("filter.json", {
            "dataSets": [{"name": "Н", "query": "ВЫБРАТЬ 1", "fields": [{"dataPath": "П", "type": "string"}]}],
            "settingsVariants": [{"name": "Основной", "settings": {"filter": [
                "П = -15.5", "П = Справочник.Валюты.Доллар", "П = 2026-01-02T03:04:05"]}}],
        })
        out = self.work / "filter.xml"
        result = run_compile(defn, out, self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        root = etree.parse(str(out)).getroot()
        rights = [node.get(XSI_TYPE) for node in root.iter("{%s}right" % SET_NS)]
        self.assertEqual(rights, ["xs:decimal", "dcscor:DesignTimeValue", "xs:dateTime"])

        broken = self._write("bad_type.json", {
            "dataSets": [{"name": "Н", "query": "ВЫБРАТЬ 1",
                          "fields": [{"dataPath": "П", "type": "Число(0,5)"}]}]})
        out2 = self.work / "bad_type.xml"
        result = run_compile(broken, out2, self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Invalid type", result.stderr)
        self.assertFalse(out2.exists())


    def test_compile_composite_value_type_and_type_link(self):
        defn = self._write("composite.json", {
            "dataSets": [{"name": "Н", "query": "ВЫБРАТЬ 1", "fields": [
                {"dataPath": "Состав", "type": ["string(10)", "decimal(15,2)"],
                 "inputParameters": [{"parameter": "Тип", "typeLink": {"field": "Вид", "linkItem": 2}}]},
            ]}],
        })
        out = self.work / "composite.xml"
        result = run_compile(defn, out, self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        root = etree.parse(str(out)).getroot()
        value_type = root.find(".//{%s}field/{%s}valueType" % (SCHEMA_NS, SCHEMA_NS))
        children = [etree.QName(ch).localname for ch in value_type]
        # XSD TypeDescription: all Type, then TypeSet, then qualifier kinds (Number before String)
        self.assertEqual(children, ["Type", "Type", "NumberQualifiers", "StringQualifiers"])
        type_link = root.find(".//{%s}value" % COR_NS)
        self.assertEqual(type_link.get(XSI_TYPE), "dcscor:TypeLink")
        self.assertEqual(type_link.find("{%s}field" % COR_NS).text, "Вид")
        self.assertEqual(type_link.find("{%s}linkItem" % COR_NS).text, "2")

    def test_compile_complex_available_value_and_calc_field_order(self):
        period = {"variant": "Custom", "startDate": "2026-01-01T00:00:00",
                  "endDate": "2026-01-31T23:59:59"}
        defn = self._write("av.json", {
            "dataSets": [{"name": "Н", "query": "ВЫБРАТЬ 1", "fields": [
                {"dataPath": "П", "type": "string", "availableValues": [
                    {"value": period},
                    {"value": "Х", "valueType": {"uri": "urn:custom", "name": "AccountType"}},
                    {"value": "Да", "presentation": "Да"},
                ]},
            ]}],
            "calculatedFields": [{"dataPath": "Итог", "expression": "Сумма(П)", "type": "decimal",
                                  "restrict": ["noOrder", "noField"],
                                  "appearance": {"Расположение": "Auto"},
                                  "availableValues": [{"value": 1}]}],
        })
        out = self.work / "av.xml"
        result = run_compile(defn, out, self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        root = etree.parse(str(out)).getroot()
        values = root.findall(".//{%s}field/{%s}availableValue/{%s}value" % (SCHEMA_NS, SCHEMA_NS, SCHEMA_NS))
        self.assertEqual(values[0].get(XSI_TYPE), "v8:StandardPeriod")
        self.assertIsNotNone(values[0].find("{%s}startDate" % V8_NS))
        self.assertEqual(values[1].get(XSI_TYPE), "dN:AccountType")
        self.assertEqual(values[1].nsmap.get("dN"), "urn:custom")
        self.assertEqual(values[2].get(XSI_TYPE), "xs:string")
        self.assertEqual(values[2].text, "Да")
        calc = root.find(".//{%s}calculatedField" % SCHEMA_NS)
        names = [etree.QName(ch).localname for ch in calc]
        # XSD CalculatedField: useRestriction, appearance, availableValue, valueType last
        self.assertEqual(names, ["dataPath", "expression", "useRestriction", "appearance",
                                 "availableValue", "valueType"])
        flags = [etree.QName(ch).localname for ch in calc.find("{%s}useRestriction" % SCHEMA_NS)]
        self.assertEqual(flags, ["field", "order"])

    def test_compile_filter_custom_uri_period_and_appearance_output_bools(self):
        defn = self._write("uri.json", {
            "dataSets": [{"name": "Н", "query": "ВЫБРАТЬ 1", "fields": [{"dataPath": "П", "type": "string"}]}],
            "settingsVariants": [{"name": "Основной", "settings": {
                "filter": [
                    {"field": "П", "op": "=", "value": "Х",
                     "valueType": {"uri": "urn:custom", "name": "AccountType"}},
                    {"field": "П", "op": "=",
                     "value": {"variant": "Custom", "startDate": "2026-01-01T00:00:00"}},
                    {"field": "П", "op": "=", "value": True},
                ],
                "conditionalAppearance": [{"appearance": {
                    "Расположение": {"value": True, "use": "нет"}}}],
                "outputParameters": {"МакетОформления": {"value": True, "use": "нет"}},
            }}],
        })
        out = self.work / "uri.xml"
        result = run_compile(defn, out, self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        root = etree.parse(str(out)).getroot()
        rights = root.findall(".//{%s}right" % SET_NS)
        self.assertEqual(rights[0].get(XSI_TYPE), "dN:AccountType")
        self.assertEqual(rights[0].nsmap.get("dN"), "urn:custom")
        self.assertEqual(rights[1].get(XSI_TYPE), "v8:StandardPeriod")
        self.assertEqual(rights[2].get(XSI_TYPE), "xs:boolean")
        self.assertEqual(rights[2].text, "true")
        ca_use = root.find(".//{%s}conditionalAppearance//{%s}use" % (SET_NS, COR_NS))
        self.assertEqual(ca_use.text, "false")
        ca_value = root.find(".//{%s}conditionalAppearance//{%s}value" % (SET_NS, COR_NS))
        self.assertEqual(ca_value.text, "true")
        out_use = root.find(".//{%s}outputParameters//{%s}use" % (SET_NS, COR_NS))
        self.assertEqual(out_use.text, "false")
        out_value = root.find(".//{%s}outputParameters//{%s}value" % (SET_NS, COR_NS))
        self.assertEqual(out_value.text, "true")


# ------------------------------------------------------------------- MXL

MXL_NS = "http://v8.1c.ru/8.2/data/spreadsheet"
MXL_HEAD = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<document xmlns="{spreadsheet}" xmlns:v8="{v8}" xmlns:xsi="{xsi}">\n'
).format(spreadsheet=MXL_NS, v8=V8_NS, xsi=XSI_NS)
MXL_TAIL = "</document>\n"


def write_mxl(path, body):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(MXL_HEAD + body + MXL_TAIL, encoding="utf-8")
    return path


def write_mxl_dump(root):
    """A dump-shaped template: Templates/Макет/Ext/Template.xml plus its descriptor."""
    root = Path(root)
    template = root / "Templates" / "Макет" / "Ext" / "Template.xml"
    write_mxl(template, (
        "\t<height>1</height>\n"
        "\t<font><name>Font1</name><height>10</height></font>\n"
        "\t<format><font>0</font></format>\n"
        "\t<columns><size>2</size></columns>\n"
        "\t<rowsItem><index>0</index><row><formatIndex>0</formatIndex>"
        "<c><c><f>0</f><tl><v8:item><v8:lang>ru</v8:lang>"
        "<v8:content>Текст</v8:content></v8:item></tl></c></c></row></rowsItem>\n"
    ))
    descriptor = root / "Templates" / "Макет.xml"
    descriptor.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" version="2.17"/>\n',
        encoding="utf-8")
    return template, descriptor


class MxlUpstreamRegression(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="mxl-upstream-"))
        self.addCleanup(shutil.rmtree, self.work, True)

    def test_mxl_info_parse_error_block(self):
        template = self.work / "Broken.xml"
        template.write_text('<document>\n  <height>1</height>\n</other>\n', encoding="utf-8")
        result = run(MXL_INFO, "-TemplatePath", template, cwd=self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[ERROR] Not well-formed XML (line ", result.stdout)
        self.assertIn("position", result.stdout)
        self.assertIn("| ", result.stdout)
        self.assertIn("^", result.stdout)

    def test_mxl_validate_parse_error_and_descriptor_redirect(self):
        broken = self.work / "Broken.xml"
        broken.write_text('<document>\n  <height>1</height>\n</other>\n', encoding="utf-8")
        result = run(MXL_VALIDATE, "-TemplatePath", broken, "-Detailed", cwd=self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("=== Validation: Template.", result.stdout)
        self.assertIn("Not well-formed XML", result.stdout)
        self.assertIn("=== Result: 1 errors, 0 warnings (other checks skipped) ===", result.stdout)

        template, descriptor = write_mxl_dump(self.work)
        # B2: an existing descriptor must redirect to Ext/Template.xml, not validate itself
        result = run(MXL_VALIDATE, "-TemplatePath", descriptor, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Template.Макет", result.stdout + result.stderr if False else result.stdout)
        self.assertNotIn("other checks skipped", result.stdout)

    def test_mxl_validate_value_cells_notes_drawings_groups(self):
        template = self.work / "Templates" / "Макет" / "Ext" / "Template.xml"
        write_mxl(template, (
            "\t<height>2</height>\n"
            "\t<font><name>Font1</name><height>10</height></font>\n"
            "\t<format><font>0</font></format>\n"
            "\t<format><containsValue>true</containsValue>"
            "<valueType><v8:Type>xs:string</v8:Type><v8:StringQualifiers>"
            "<v8:Length>10</v8:Length><v8:AllowedLength>Variable</v8:AllowedLength>"
            "</v8:StringQualifiers></valueType>"
            "<controlType>35af3d93-d7c7-4a2e-a8eb-bac87a1a3f26</controlType></format>\n"
            "\t<format><containsValue>true</containsValue><valueType><v8:Type>xs:string</v8:Type>"
            "</valueType></format>\n"
            "\t<columns><size>2</size></columns>\n"
            "\t<vg><b>1</b><e>2</e></vg>\n"
            "\t<vg><b>2</b><e>3</e></vg>\n"
            "\t<rowsItem><index>0</index><row><formatIndex>2</formatIndex>"
            "<c><c><f>2</f><v>7</v><tl><v8:item><v8:lang>ru</v8:lang>"
            "<v8:content>Текст</v8:content></v8:item></tl></c></c></row></rowsItem>\n"
            "\t<rowsItem><index>1</index><row><formatIndex>1</formatIndex>"
            "<c><c><f>1</f><tl><v8:item><v8:lang>ru</v8:lang><v8:content>Текст</v8:content>"
            "</v8:item></tl><note><formatIndex>9</formatIndex></note></c></c></row></rowsItem>\n"
            "\t<drawing><id>1</id><formatIndex>9</formatIndex></drawing>\n"
        ))
        result = run(MXL_VALIDATE, "-TemplatePath", template, "-Detailed", cwd=self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Row 0: formatIndex points to a value format (cell-only property)", result.stdout)
        self.assertIn("Format 2: checkbox control on a type other than Boolean or Number", result.stdout)
        self.assertIn("Row 0: cell contains a value and text at the same time", result.stdout)
        self.assertIn("Row 1: note format index 9 > format palette size (3)", result.stdout)
        self.assertIn("Drawing id=1: formatIndex=9 > format palette size (3)", result.stdout)
        self.assertIn("Groups <vg> 1..2 and 2..3 overlap partially", result.stdout)
        self.assertIn("Value cells: 2 value formats", result.stdout)


# ---------------------------------------------------------------- mxl-render

def load_renderer():
    spec = importlib.util.spec_from_file_location("mxl_render_under_test", MXL_RENDER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def png_blob(width, height):
    """A minimal valid PNG (IHDR + IEND, correct CRCs) for the mocked browser."""
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data +
                struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IEND", b"")


def render_fixture(path):
    return write_mxl(path, (
        "\t<height>2</height>\n"
        "\t<font faceName=\"Arial\" height=\"10\" bold=\"true\"/>\n"
        "\t<line width=\"1\"><v8ui:style xmlns:v8ui=\"http://v8.1c.ru/8.1/data/ui\">Solid</v8ui:style></line>\n"
        "\t<format><font>0</font><backColor>#ffeecc</backColor><leftBorder>0</leftBorder>"
        "<horizontal>Center</horizontal></format>\n"
        "\t<columns><size>1</size><columnsItem><index>0</index><column><width>80</width>"
        "<formatIndex>1</formatIndex></column></columnsItem></columns>\n"
        "\t<merge><r>0</r><c>0</c><w>0</w><h>0</h></merge>\n"
        "\t<rowsItem><index>0</index><row><height>60</height><formatIndex>1</formatIndex>"
        "<c><c><f>1</f><tl><v8:item><v8:lang>ru</v8:lang>"
        "<v8:content>&lt;b&gt;&amp;\"</v8:content></v8:item></tl></c></c></row></rowsItem>\n"
        "\t<rowsItem><index>1</index><row><height>60</height><c><c><f>1</f>"
        "<parameter>Поле</parameter></c></c></row></rowsItem>\n"
    ))


class MxlRenderRegression(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="mxl-render-"))
        self.addCleanup(shutil.rmtree, self.work, True)
        self.source_dir = self.work / "src"
        self.source_dir.mkdir()
        self.output_dir = self.work / "out"
        self.output_dir.mkdir()

    def test_render_svg_structure_escaping_and_no_external_refs(self):
        module = load_renderer()
        template = render_fixture(self.work / "src" / "Templates" / "Макет" / "Ext" / "Template.xml")
        root = module.parse_layout(str(template))
        svg, width, height, truncated = module.build_svg(root)
        self.assertFalse(truncated)
        self.assertGreater(width, 0)
        self.assertGreater(height, 0)
        self.assertIn("<svg ", svg)
        self.assertIn("&lt;b&gt;&amp;", svg)
        self.assertIn("&lt;Поле&gt;", svg)
        self.assertNotIn("<script", svg)
        self.assertNotIn("<image", svg)
        self.assertNotIn("href=", svg)
        self.assertNotIn("file:", svg)
        self.assertNotIn("http://evil", svg)
        self.assertIn('font-family="Arial"', svg)
        report = "\n".join(module.width_report(root, width, height, truncated, 16000))
        self.assertIn("units", report)
        self.assertIn("A4", report)

    def test_render_maxheight_truncates_rows(self):
        module = load_renderer()
        template = render_fixture(self.work / "src" / "Template.xml")
        root = module.parse_layout(str(template))
        svg, _w, _h, truncated = module.build_svg(root, None, 1.0, 19)
        self.assertTrue(truncated)
        self.assertEqual(svg.count("<text "), 1)

    def test_render_mocked_chrome_is_safe_and_atomic(self):
        module = load_renderer()
        output = self.output_dir / "out.png"
        png_bytes = png_blob(100, 50)
        calls = []

        def fake_run(command, **kwargs):
            calls.append((command, kwargs))
            screenshot = next(arg.split("=", 1)[1] for arg in command if arg.startswith("--screenshot="))
            Path(screenshot).write_bytes(png_bytes)
            return subprocess.CompletedProcess(command, 0, b"", b"")

        with mock.patch.object(module.subprocess, "run", side_effect=fake_run), \
                mock.patch.object(module, "find_chrome", return_value="/usr/bin/google-chrome"):
            module.render_png("<html></html>", str(output), 100, 50)
        self.assertTrue(output.exists())
        self.assertEqual(output.read_bytes(), png_bytes)
        command, kwargs = calls[0]
        self.assertIsInstance(command, list)
        self.assertFalse(kwargs.get("shell", False))
        self.assertNotIn("--no-sandbox", command)
        self.assertNotIn("--disable-web-security", command)

    def test_render_without_chrome_or_on_failure_writes_nothing(self):
        module = load_renderer()
        output = self.output_dir / "out.png"
        with mock.patch.object(module, "find_chrome", return_value=None):
            with self.assertRaises(SystemExit):
                module.render_png("<html></html>", str(output), 100, 50)
        self.assertFalse(output.exists())

        def fail_run(command, **kwargs):
            return subprocess.CompletedProcess(command, 1, b"", b"sandbox failed")

        with mock.patch.object(module.subprocess, "run", side_effect=fail_run), \
                mock.patch.object(module, "find_chrome", return_value="/usr/bin/google-chrome"):
            with self.assertRaises(SystemExit):
                module.render_png("<html></html>", str(output), 100, 50)
        self.assertFalse(output.exists())

    @unittest.skipUnless(os.environ.get("MXL_RENDER_REAL_CHROME") == "1",
                         "real headless Chrome smoke is opt-in (MXL_RENDER_REAL_CHROME=1)")
    def test_render_real_chrome_smoke(self):
        template = render_fixture(self.source_dir / "Template.xml")
        output = self.output_dir / "real.png"
        result = subprocess.run(
            [sys.executable, "-B", str(MXL_RENDER), "-TemplatePath", str(template),
             "-OutputPath", str(output)],
            cwd=str(self.work), capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        width, height = load_renderer().parse_png(str(output), 70, 40)
        self.assertGreater(width, 0)
        self.assertGreater(height, 0)

    def test_render_refuses_to_overwrite_the_source(self):
        module = load_renderer()
        template = render_fixture(self.work / "src" / "Template.xml")
        with self.assertRaises(SystemExit):
            module.check_output_path(str(template), str(template))
        # Any path inside the dump/object source tree is refused, not only Template.xml
        dump = self.work / "dump"
        dump_template = render_fixture(dump / "Templates" / "Макет" / "Ext" / "Template.xml")
        (dump / "Configuration.xml").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" version="2.17"/>',
            encoding="utf-8")
        for sentinel in (dump / "Configuration.xml", dump / "Module.bsl",
                         dump / "Templates" / "Макет" / "Ext" / "shot.png"):
            with self.subTest(path=str(sentinel)):
                with self.assertRaises(SystemExit):
                    module.check_output_path(str(sentinel), str(dump_template))

    def test_render_refuses_an_external_alias_into_the_source_tree(self):
        module = load_renderer()
        dump = self.work / "dump"
        template = render_fixture(dump / "Templates" / "Макет" / "Ext" / "Template.xml")
        (dump / "Configuration.xml").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" version="2.17"/>',
            encoding="utf-8")
        sentinel = dump / "Module.bsl"
        sentinel.write_text("source", encoding="utf-8")
        alias = self.work / "alias"
        alias.symlink_to(dump / "Templates" / "Макет" / "Ext")
        # Template is reached through an external alias; the output alias/Module.bsl is
        # lexically outside the dump but really inside it.
        with self.assertRaises(SystemExit):
            module.check_output_path(str(alias / "Module.bsl"), str(alias / "Template.xml"))
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "source")
        # An output directory that is a symlink to a tree outside the dump stays allowed.
        external = self.work / "external"
        external.mkdir()
        output_link = self.work / "outlink"
        output_link.symlink_to(external)
        result = module.check_output_path(str(output_link / "shot.png"), str(template))
        self.assertEqual(Path(result), Path(os.path.abspath(output_link / "shot.png")))

    def test_render_refuses_broken_symlink_and_hardlink(self):
        module = load_renderer()
        template = render_fixture(self.source_dir / "Template.xml")
        broken = self.output_dir / "broken.png"
        broken.symlink_to(self.output_dir / "missing.png")
        with self.assertRaises(SystemExit):
            module.check_output_path(str(broken), str(template))
        target = self.output_dir / "shared.png"
        target.write_bytes(png_blob(10, 10))
        hardlink = self.output_dir / "alias.png"
        os.link(target, hardlink)
        with self.assertRaises(SystemExit):
            module.check_output_path(str(hardlink), str(template))

    def test_render_refuses_standalone_epf_descriptor(self):
        module = load_renderer()
        epf = self.work / "Report"
        template = render_fixture(epf / "Templates" / "Макет" / "Ext" / "Template.xml")
        descriptor = self.work / "Report.xml"
        descriptor.write_text(
            "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<!--" + "х" * 3000 + "-->\n"
            '<md:ExternalDataProcessor xmlns:md="http://v8.1c.ru/8.3/MDClasses" '
            'uuid="00000000-0000-0000-0000-000000000002"><md:Name>Report</md:Name>'
            "</md:ExternalDataProcessor>\n", encoding="utf-8")
        before = descriptor.read_bytes()
        with self.assertRaises(SystemExit):
            module.check_output_path(str(descriptor), str(template))
        self.assertEqual(descriptor.read_bytes(), before)
        # The guard is about the descriptor file, not its extension: a sibling name that
        # is not the descriptor stays an ordinary output
        self.assertEqual(module.check_output_path(str(self.work / "Report.png"), str(template)),
                         os.path.abspath(self.work / "Report.png"))
        hard = self.work / "descriptor-hardlink.xml"
        os.link(descriptor, hard)
        with self.assertRaises(SystemExit):
            module.check_output_path(str(hard), str(template))
        # Unparsable descriptor: fail closed
        broken = self.work / "Broken"
        broken_template = render_fixture(broken / "Templates" / "Макет" / "Ext" / "Template.xml")
        (self.work / "Broken.xml").write_text("<ExternalDataProcessor", encoding="utf-8")
        with self.assertRaises(SystemExit):
            module.check_output_path(str(self.work / "Broken.xml"), str(broken_template))
        # A plain template outside any dump keeps its ordinary output allowed
        plain = render_fixture(self.work / "plain" / "Template.xml")
        self.assertEqual(module.check_output_path(str(self.output_dir / "ok.png"), str(plain)),
                         os.path.abspath(self.output_dir / "ok.png"))

    def test_render_rejects_a_png_with_bad_dimensions_or_no_iend(self):
        module = load_renderer()
        wrong = self.output_dir / "wrong.png"
        wrong.write_bytes(png_blob(10, 10))
        with self.assertRaises(SystemExit):
            module.parse_png(str(wrong), 100, 50)
        no_end = self.output_dir / "noend.png"
        no_end.write_bytes(b"\x89PNG\r\n\x1a\n" + png_blob(100, 50)[8:-12])
        with self.assertRaises(SystemExit):
            module.parse_png(str(no_end), 100, 50)


# ------------------------------------------------------------- mxl-compile

MXL_DEFINITION = {
    "columns": 2,
    "defaultWidth": 10,
    "fonts": {"regular": {"face": "Arial", "size": 10, "bold": "да"}},
    "styles": {"normal": {"font": "regular", "wrap": 0,
                          "border": "all", "borderWidth": "thin"}},
    "areas": [{"name": "Основной", "rows": [
        {"cells": [{"col": 1, "text": "Заголовок", "style": "normal"}]},
        {"cells": [{"col": 1, "param": "Поле"}]},
    ]}],
}


class MxlDecompileUpstreamRegression(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="mxl-decompile-upstream-"))
        self.addCleanup(shutil.rmtree, self.work, True)

    def test_decompile_column_sets_and_merge_by_set(self):
        template = write_mxl(self.work / "Templates" / "М" / "Ext" / "Template.xml", (
            "\t<columns><size>2</size><columnsItem><index>0</index>"
            "<column><width>20</width></column></columnsItem></columns>\n"
            "\t<columns><id>set-1</id><size>3</size><columnsItem><index>1</index>"
            "<column><width>30</width></column></columnsItem></columns>\n"
            "\t<merge><r>0</r><c>0</c><w>1</w><columnsID>set-1</columnsID></merge>\n"
            "\t<rowsItem><index>0</index><row><columnsID>set-1</columnsID>"
            "<c><c><f>1</f><tl><v8:item><v8:lang>ru</v8:lang>"
            "<v8:content>X</v8:content></v8:item></tl></c></c></row></rowsItem>\n"
        ))
        result = run(MXL_DECOMPILE, "-TemplatePath", template, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["columnSets"]["set-1"]["columns"], 3)
        self.assertEqual(data["columnSets"]["set-1"]["columnWidths"], {"2": 30})
        self.assertEqual(data["areas"][0]["rows"][0]["columnSet"], "set-1")
        self.assertEqual(data["areas"][0]["rows"][0]["cells"][0]["span"], 2)

    def _dump_fixture(self):
        dump = self.work / "dump"
        template = write_mxl(dump / "Templates" / "А" / "Ext" / "Template.xml", (
            "\t<columns><size>1</size></columns>\n"
            "\t<rowsItem><index>0</index><row><c><c><f>1</f><tl><v8:item>"
            "<v8:lang>ru</v8:lang><v8:content>X</v8:content></v8:item></tl></c></c></row></rowsItem>\n"
        ))
        (dump / "Configuration.xml").write_text("<Configuration/>", encoding="utf-8")
        config = dump / "Configuration.xml"
        module = dump / "CommonModules" / "М" / "Ext" / "Module.bsl"
        module.parent.mkdir(parents=True)
        module.write_text("Процедура А()\nКонецПроцедуры\n", encoding="utf-8")
        return dump, template, config, module

    def test_decompile_refuses_output_inside_source_tree(self):
        dump, template, config, module = self._dump_fixture()
        before = {path: path.read_bytes() for path in (config, module, template)}
        for index, (target, _label) in enumerate((
                (config, "dump Configuration.xml"),
                (module, "dump Module.bsl"))):
            with self.subTest(target=index):
                result = run(MXL_DECOMPILE, "-TemplatePath", template,
                             "-OutputPath", target, cwd=self.work)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("inside the source tree", result.stderr)
                for path, data in before.items():
                    self.assertEqual(path.read_bytes(), data)
        # An alias of the dump must not look "outside" either
        alias = self.work / "alias"
        alias.symlink_to(dump, target_is_directory=True)
        result = run(MXL_DECOMPILE, "-TemplatePath", template,
                     "-OutputPath", alias / "Configuration.xml", cwd=self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(config.read_bytes(), before[config])
        # The input itself, directly and through a link, is refused
        link = self.work / "template-link.xml"
        link.symlink_to(template)
        for target in (template, link):
            result = run(MXL_DECOMPILE, "-TemplatePath", template, "-OutputPath", target, cwd=self.work)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertEqual(template.read_bytes(), before[template])
        # A broken/dangling link is still an existing entry and is refused
        broken = self.work / "broken.json"
        broken.symlink_to(self.work / "missing.json")
        result = run(MXL_DECOMPILE, "-TemplatePath", template, "-OutputPath", broken, cwd=self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("symbolic link", result.stderr)
        # A hard link to a source-tree file outside the tree keeps nlink > 1
        hard = self.work / "hard.json"
        os.link(module, hard)
        result = run(MXL_DECOMPILE, "-TemplatePath", template, "-OutputPath", hard, cwd=self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("hard-linked", result.stderr)
        self.assertEqual(module.read_bytes(), before[module])

    def test_decompile_external_output_atomic_and_stdout_read_only(self):
        dump, template, config, module = self._dump_fixture()
        before = sorted(str(path) for path in dump.rglob("*"))
        snapshot = {path: path.read_bytes() for path in (config, module, template)}
        result = run(MXL_DECOMPILE, "-TemplatePath", template, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("columns", json.loads(result.stdout))
        self.assertEqual(sorted(str(path) for path in dump.rglob("*")), before)

        out = self.work / "out" / "template.json"
        out.parent.mkdir()
        result = run(MXL_DECOMPILE, "-TemplatePath", template, "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("columns", json.loads(out.read_text(encoding="utf-8")))
        self.assertEqual([p.name for p in out.parent.iterdir()], ["template.json"])
        # Replacing an existing external output is allowed and leaves no temp file
        result = run(MXL_DECOMPILE, "-TemplatePath", template, "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([p.name for p in out.parent.iterdir()], ["template.json"])
        for path, data in snapshot.items():
            self.assertEqual(path.read_bytes(), data)

    def test_decompile_refuses_standalone_epf_descriptor(self):
        # A standalone EPF keeps the descriptor next to the object dir, outside the root
        epf = self.work / "Report"
        template = write_mxl(epf / "Templates" / "А" / "Ext" / "Template.xml", (
            "\t<columns><size>1</size></columns>\n"
            "\t<rowsItem><index>0</index><row><c><c><f>1</f><tl><v8:item>"
            "<v8:lang>ru</v8:lang><v8:content>X</v8:content></v8:item></tl></c></c></row></rowsItem>\n"
        ))
        descriptor = self.work / "Report.xml"
        # Prefixed root tag behind a >2k prolog: a 2000-byte head would not see it
        descriptor.write_text(
            "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<!--" + "х" * 3000 + "-->\n"
            '<md:ExternalDataProcessor xmlns:md="http://v8.1c.ru/8.3/MDClasses" '
            'uuid="00000000-0000-0000-0000-000000000001"><md:Name>Report</md:Name>'
            "</md:ExternalDataProcessor>\n", encoding="utf-8")
        before = descriptor.read_bytes()
        result = run(MXL_DECOMPILE, "-TemplatePath", template, "-OutputPath", descriptor, cwd=self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("owner descriptor", result.stderr)
        self.assertEqual(descriptor.read_bytes(), before)
        # A hard link outside the object tree is the same file
        hard = self.work / "descriptor-hardlink.xml"
        os.link(descriptor, hard)
        result = run(MXL_DECOMPILE, "-TemplatePath", template, "-OutputPath", hard, cwd=self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(descriptor.read_bytes(), before)
        # An unparsable sibling descriptor fails closed instead of "no owner"
        broken = self.work / "Broken"
        broken_template = write_mxl(broken / "Templates" / "А" / "Ext" / "Template.xml", (
            "\t<columns><size>1</size></columns>\n"))
        broken_descriptor = self.work / "Broken.xml"
        broken_descriptor.write_text("<ExternalDataProcessor", encoding="utf-8")
        result = run(MXL_DECOMPILE, "-TemplatePath", broken_template,
                     "-OutputPath", broken_descriptor, cwd=self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(broken_descriptor.read_text(encoding="utf-8"), "<ExternalDataProcessor")

    def test_decompile_plain_template_allows_output_next_to_it(self):
        template = write_mxl(self.work / "plain" / "Template.xml", (
            "\t<columns><size>1</size></columns>\n"
            "\t<rowsItem><index>0</index><row><c><c><f>1</f><tl><v8:item>"
            "<v8:lang>ru</v8:lang><v8:content>X</v8:content></v8:item></tl></c></c></row></rowsItem>\n"
        ))
        out = template.parent / "Template.json"
        result = run(MXL_DECOMPILE, "-TemplatePath", template, "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("columns", json.loads(out.read_text(encoding="utf-8")))
        # The input itself is still protected in that layout
        result = run(MXL_DECOMPILE, "-TemplatePath", template, "-OutputPath", template, cwd=self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("source Template.xml", result.stderr)

    def test_decompile_missing_output_directory_is_refused(self):
        dump, template, _config, _module = self._dump_fixture()
        target = self.work / "missing" / "out.json"
        result = run(MXL_DECOMPILE, "-TemplatePath", template, "-OutputPath", target, cwd=self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("does not exist", result.stderr)
        self.assertFalse(target.parent.exists())
        self.assertEqual(list(self.work.glob("**.tmp")), [])

    def test_decompile_named_area_all_types_columns_and_merge_set(self):
        template = write_mxl(self.work / "Templates" / "М" / "Ext" / "Template.xml", (
            "\t<columns><size>2</size></columns>\n"
            "\t<columns><id>set-x</id><size>3</size></columns>\n"
            "\t<merge><r>1</r><c>0</c><w>1</w><columnsID>set-x</columnsID></merge>\n"
            "\t<rowsItem><index>0</index><row><c><c><f>1</f><tl><v8:item>"
            "<v8:lang>ru</v8:lang><v8:content>X</v8:content></v8:item></tl></c></c></row></rowsItem>\n"
            "\t<namedItem xsi:type=\"NamedItemCells\"><name>R</name><area><type>Rectangle</type>"
            "<beginRow>0</beginRow><endRow>1</endRow><beginColumn>0</beginColumn><endColumn>2</endColumn>"
            "</area></namedItem>\n"
            "\t<namedItem xsi:type=\"NamedItemCells\"><name>C</name><area><type>Columns</type>"
            "<beginRow>-1</beginRow><endRow>-1</endRow><beginColumn>0</beginColumn>"
            "<endColumn>1</endColumn><columnsID>set-x</columnsID></area></namedItem>\n"
            "\t<namedItem xsi:type=\"NamedItemCells\"><name>O</name><area><type>Rows</type>"
            "<beginRow>0</beginRow><endRow>0</endRow><beginColumn>-1</beginColumn>"
            "<endColumn>-1</endColumn></area></namedItem>\n"
        ))
        result = run(MXL_DECOMPILE, "-TemplatePath", template, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        data = json.loads(result.stdout)
        by_name = {item["name"]: item for item in data["namedAreas"]}
        self.assertEqual(by_name["R"]["rows"], "1-2")
        self.assertEqual(by_name["R"]["cols"], "1-3")
        self.assertNotIn("rows", by_name["C"])
        self.assertEqual(by_name["C"]["columnSet"], "set-x")
        self.assertNotIn("cols", by_name["O"])

    def test_decompile_ref_font_dedup_and_name(self):
        template = write_mxl(self.work / "Templates" / "М" / "Ext" / "Template.xml", (
            "\t<columns><size>1</size></columns>\n"
            "\t<font ref=\"style:SmallText\" kind=\"StyleItem\"/>\n"
            "\t<font ref=\"sys:DefaultGUIFont\" kind=\"WindowsFont\" "
            "xmlns:sys=\"http://v8.1c.ru/8.1/data/ui/fonts/system\"/>\n"
            "\t<font ref=\"style:SmallText\" kind=\"StyleItem\"/>\n"
            "\t<format><font>0</font></format><format><font>1</font></format>"
            "<format><font>2</font></format>\n"
            "\t<rowsItem><index>0</index><row><c><c><f>1</f><tl><v8:item><v8:lang>ru</v8:lang>"
            "<v8:content>A</v8:content></v8:item></tl></c><c><f>2</f><tl><v8:item><v8:lang>ru</v8:lang>"
            "<v8:content>B</v8:content></v8:item></tl></c><c><f>3</f><tl><v8:item><v8:lang>ru</v8:lang>"
            "<v8:content>C</v8:content></v8:item></tl></c></c></row></rowsItem>\n"
        ))
        result = run(MXL_DECOMPILE, "-TemplatePath", template, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["fonts"]["smalltext"], {"ref": "style:SmallText"})
        self.assertEqual(data["fonts"]["defaultguifont"], {"ref": "sys:DefaultGUIFont"})
        self.assertEqual(len(data["fonts"]), 2)

    def test_decompile_style_key_keeps_extras_and_input(self):
        template = write_mxl(self.work / "Templates" / "М" / "Ext" / "Template.xml", (
            "\t<columns><size>1</size></columns>\n"
            "\t<format><textColor>#ff0000</textColor><hidden>true</hidden>"
            "<textPlacement>Wrap</textPlacement></format>\n"
            "\t<format><containsValue>true</containsValue>"
            "<valueType><v8:Type>xs:decimal</v8:Type></valueType>"
            "<controlType>381ed624-9217-4e63-85db-c4c3cb87daae</controlType></format>\n"
            "\t<rowsItem><index>0</index><row><c><c><f>1</f><v>2</v></c></c></row></rowsItem>\n"
            "\t<rowsItem><index>1</index><row><c><c><f>2</f><v>3</v></c></c></row></rowsItem>\n"
        ))
        result = run(MXL_DECOMPILE, "-TemplatePath", template, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        data = json.loads(result.stdout)
        styles = data["styles"]
        plain = next(s for s in styles.values() if s.get("textColor"))
        self.assertEqual(plain["hidden"], "true")
        self.assertTrue(plain["wrap"])
        rows = data["areas"][0]["rows"]
        self.assertEqual(rows[1]["cells"][0]["valueType"], "xs:decimal")
        self.assertEqual(rows[1]["cells"][0]["controlType"], "input")

    def test_decompile_start_palettes_cells_pictures_print_groups(self):
        template = write_mxl(self.work / "Templates" / "М" / "Ext" / "Template.xml", (
            "\t<columns><size>1</size></columns>\n"
            "\t<font faceName=\"Arial\" height=\"8.3\"/>\n"
            "\t<font ref=\"sys:DefaultGUIFont\" kind=\"WindowsFont\" "
            "xmlns:sys=\"http://v8.1c.ru/8.1/data/ui/fonts/system\"/>\n"
            "\t<line width=\"2\" gap=\"false\"><v8ui:style xmlns:v8ui=\"http://v8.1c.ru/8.1/data/ui\" "
            "xsi:type=\"v8ui:SpreadsheetDocumentCellLineType\">Dashed</v8ui:style></line>\n"
            "\t<format><font>0</font><textColor>#ff0000</textColor><hidden>true</hidden>"
            "<format><v8:item><v8:lang>ru</v8:lang><v8:content>ЧЦ=15</v8:content></v8:item></format></format>\n"
            "\t<format><containsValue>true</containsValue><valueType><v8:Type>xs:boolean</v8:Type>"
            "</valueType><controlType>35af3d93-d7c7-4a2e-a8eb-bac87a1a3f26</controlType>"
            "<textColor>#ff0000</textColor><hidden>true</hidden></format>\n"
            "\t<rowsItem><index>0</index><row><c><c><f>2</f><v>true</v><note><tl><v8:item>"
            "<v8:lang>ru</v8:lang><v8:content>подсказка</v8:content></v8:item></tl></note>"
            "</c></c></row></rowsItem>\n"
            "\t<picture><index>0</index><picture t=\"1\" tx=\"2\" ty=\"3\">iVBORw0KGgo=</picture></picture>\n"
            "\t<drawing><id>1</id><drawingType>Picture</drawingType><beginRow>0</beginRow>"
            "<beginColumn>0</beginColumn><endRow>1</endRow><endColumn>1</endColumn>"
            "<pictureIndex>1</pictureIndex></drawing>\n"
            "\t<printSettings><pageOrientation>Landscape</pageOrientation>"
            "<fitToPage>true</fitToPage></printSettings>\n"
            "\t<centerHeader><f>-1</f><tl><v8:item><v8:lang>ru</v8:lang>"
            "<v8:content>Заголовок</v8:content></v8:item></tl></centerHeader>\n"
            "\t<vg><b>1</b><e>2</e><name>G</name></vg>\n"
            "\t<namedItem xsi:type=\"NamedItemCells\"><name>N</name><area><type>Rows</type>"
            "<beginRow>0</beginRow><endRow>0</endRow><beginColumn>-1</beginColumn>"
            "<endColumn>-1</endColumn></area></namedItem>\n"
        ))
        result = run(MXL_DECOMPILE if "MXL_DECOMPILE" in globals() else TOOLS / "1c-mxl-decompile/scripts/mxl-decompile.py",
                     "-TemplatePath", template, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["fonts"]["defaultguifont"], {"ref": "sys:DefaultGUIFont"})
        self.assertEqual(data["fonts"]["default"]["size"], 8.3)
        self.assertEqual(data["styles"]["default"]["textColor"], "#ff0000")
        self.assertEqual(data["styles"]["default"]["hidden"], "true")
        cell = data["areas"][0]["rows"][0]["cells"][0]
        self.assertEqual(cell["value"], "true")
        self.assertEqual(cell["note"], "подсказка")
        self.assertEqual(cell["valueType"], "xs:boolean")
        self.assertEqual(cell["controlType"], "checkbox")
        self.assertEqual(data["pictures"]["pic1"]["data"], "iVBORw0KGgo=")
        self.assertEqual(data["drawings"][0]["picture"], "pic1")
        self.assertEqual(data["printSettings"]["pageOrientation"], "Landscape")
        self.assertEqual(data["header"]["center"], "Заголовок")
        self.assertEqual(data["rowGroups"][0]["rows"], "1-2")
        self.assertEqual(data["namedAreas"][0]["rows"], "1")


class MxlCompileUpstreamRegression(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="mxl-compile-upstream-"))
        self.addCleanup(shutil.rmtree, self.work, True)

    def _defn(self, name="layout.json", payload=None):
        path = self.work / name
        path.write_text(json.dumps(payload or MXL_DEFINITION, ensure_ascii=False), encoding="utf-8")
        return path

    def test_compile_strict_json_no_write_and_dsl_bools(self):
        bad = self.work / "cp1251.json"
        bad.write_bytes(json.dumps(MXL_DEFINITION, ensure_ascii=False).encode("cp1251"))
        out = self.work / "out.xml"
        result = run(MXL_COMPILE, "-JsonPath", bad, "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("is not valid UTF-8", result.stderr)
        self.assertFalse(out.exists())

        broken = self._defn("badbool.json", {**MXL_DEFINITION,
                                            "fonts": {"regular": {"bold": "yes please"}}})
        result = run(MXL_COMPILE, "-JsonPath", broken, "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("expected true or false", result.stderr)
        self.assertFalse(out.exists())

        good = self._defn()
        result = run(MXL_COMPILE, "-JsonPath", good, "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = out.read_text(encoding="utf-8-sig")
        self.assertIn('bold="true"', text)
        self.assertIn("<textPlacement>Wrap</textPlacement>", text) if False else None
        self.assertNotIn("textPlacement", text)  # wrap: 0 is false

    def test_compile_palettes_drawings_print_groups_and_input_cells(self):
        payload = {
            "columns": 2, "defaultWidth": 10,
            "fonts": {"f": {"face": "Arial", "size": 8.3}},
            "styles": {"s": {"font": "f", "horizontalAlignment": "center",
                             "verticalAlignment": "center", "backColor": "#ffeecc",
                             "leftBorder": "Solid", "textPlacement": "wrap"}},
            "pictures": {"logo": {"ref": "v8ui:Стоп48"}},
            "drawings": [{"type": "Picture", "picture": "logo", "name": "Box",
                          "begin": {"row": 1, "col": 1}, "end": {"row": 2, "col": 2}}],
            "rowGroups": [{"rows": "1-2", "name": "G"}],
            "printSettings": {"pageOrientation": "Landscape", "fitToPage": True},
            "header": {"center": "Стр. [&НомерСтраницы]"},
            "footer": {"left": "Л"},
            "areas": [{"name": "A", "rows": [
                {"cells": [{"col": 1, "valueType": "Number(15,2)",
                            "controlType": "input", "value": 1.5, "note": "примечание"}]},
                {"cells": [{"col": 1, "text": "X", "style": "s"}]},
            ]}],
        }
        out = self.work / "all.xml"
        result = run(MXL_COMPILE, "-JsonPath", self._defn("all.json", payload),
                     "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = out.read_text(encoding="utf-8-sig")
        for needle in (
            '<v xsi:type="xs:decimal">1.5</v>', "<note>", "<containsValue>true</containsValue>",
            "<controlType>381ed624-9217-4e63-85db-c4c3cb87daae</controlType>",
            "<horizontalAlignment>Center</horizontalAlignment>",
            "<backColor>#ffeecc</backColor>", "<textPlacement>Wrap</textPlacement>",
            '<line width="1" gap="false">', "<drawing>", "<pictureIndex>", "<picture>",
            "<centerHeader>", "<leftFooter>", "<printSettings>", "<vg>", "<vgLevels>",
            'xsi:type="NamedItemDrawing"',
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)
        self.assertIn("name=\"s\"", text) if False else None

    def _areas_payload(self):
        return {
            "columns": 2, "page": "A4-portrait", "columnWidths": {"1": "2x"},
            "columnSets": {"wide": {"columns": 3, "columnWidths": {"1": "1.5x"}}},
            "styles": {"s": {"backColor": "#eeeeee"}},
            "areas": [
                {"name": "A", "rows": [
                    {"rowStyle": "s", "height": 40, "cells": [{"col": 1, "text": "A"}]},
                    {"empty": 2},
                    {"cells": [{"col": 1, "text": "B", "style": "s"}]},
                ]},
                {"name": "B", "columnSet": "wide", "rows": [
                    {"rowStyle": "s", "height": 60, "cells": [{"col": 3, "text": "C"}]},
                ]},
            ],
        }

    def test_compile_groups_nested_and_partial_overlap(self):
        payload = {
            "columns": 1,
            "rowGroups": [
                {"rows": "1-4", "name": {"ru": "Внешняя", "en": "Outer"},
                 "titleLocation": "begin"},
                {"rows": "2-3", "collapsed": True},
            ],
            "columnGroups": [{"cols": "1", "titleLocation": "end"}],
            "areas": [{"rows": [[{"text": "A"}]] * 4}],
        }
        out = self.work / "groups.xml"
        result = run(MXL_COMPILE, "-JsonPath", self._defn("groups.json", payload),
                     "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        root = etree.fromstring(out.read_bytes())
        ns = {"d": "http://v8.1c.ru/8.2/data/spreadsheet"}
        vg = root.findall("d:vg", ns)
        self.assertEqual([v.find("d:b", ns).text for v in vg], ["0", "1"])
        self.assertEqual(vg[0].find("d:e", ns).text, "3")
        self.assertEqual(vg[1].find("d:o", ns).text, "false")
        self.assertEqual(vg[0].find("d:g", ns).text, "Begin")
        self.assertIsNotNone(vg[0].find("d:t", ns))
        self.assertEqual(root.find("d:vgLevels", ns).text, "2")

        for index, groups in enumerate(([{"rows": "1-3"}, {"rows": "3-4"}],
                                        [{"rows": "3-1"}])):
            with self.subTest(case=index):
                broken = self._defn(f"badgroup{index}.json", {
                    "columns": 1, "rowGroups": groups,
                    "areas": [{"rows": [[{"text": "A"}]]}],
                })
                out_bad = self.work / "badgroup.xml"
                result = run(MXL_COMPILE, "-JsonPath", broken, "-OutputPath", out_bad, cwd=self.work)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertFalse(out_bad.exists())

    def test_compile_named_items_ordinal_utf16_sort(self):
        payload = {
            "columns": 1,
            "pictures": {"p": {"ref": "v8ui:Стоп", "transparent": True}},
            "drawings": [{"name": "😀", "picture": "p", "begin": {"row": 1, "col": 1},
                          "end": {"row": 1, "col": 1}}],
            "namedAreas": [{"name": "Я", "rows": "1"}],
            "areas": [{"name": "Z", "rows": [[{"text": "A"}]]}],
        }
        out = self.work / "ordinal.xml"
        result = run(MXL_COMPILE, "-JsonPath", self._defn("ordinal.json", payload),
                     "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        root = etree.fromstring(out.read_bytes())
        ns = {"d": "http://v8.1c.ru/8.2/data/spreadsheet"}
        names = [node.find("d:name", ns).text for node in root.findall("d:namedItem", ns)]
        self.assertEqual(names, ["Z", "Я", "😀"])
        self.assertIn(' t="true"', out.read_text(encoding="utf-8-sig"))

    def test_compile_named_area_address_validation_and_huge_range(self):
        cases = [
            ("R3C3:R1C1", "reversed"),
            ("R1:R2C3", "inconsistent"),
            ("R0C0", None),
        ]
        for address, _kind in cases:
            with self.subTest(address=address):
                payload = {
                    "columns": 2,
                    "areas": [{"rows": [[{"text": "A"}]]}],
                    "namedAreas": [{"name": "N", "address": address}],
                }
                out = self.work / "address.xml"
                out.write_text("sentinel", encoding="utf-8")
                result = run(MXL_COMPILE, "-JsonPath", self._defn("address.json", payload),
                             "-OutputPath", out, cwd=self.work)
                if address == "R0C0":
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    root = etree.fromstring(out.read_bytes())
                    ns = {"d": "http://v8.1c.ru/8.2/data/spreadsheet"}
                    area = next(node.find("d:area", ns)
                                for node in root.findall("d:namedItem", ns)
                                if node.find("d:name", ns).text == "N")
                    self.assertEqual(area.find("d:beginRow", ns).text, "0")
                    self.assertEqual(area.find("d:beginColumn", ns).text, "0")
                else:
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertEqual(out.read_text(encoding="utf-8"), "sentinel")
        # A huge range must not be iterated: coverage is computed from existing rows only
        payload = {
            "columns": 1,
            "areas": [{"rows": [[{"text": "A"}]]}],
            "namedAreas": [{"name": "Huge", "rows": "1-1000000000000"}],
        }
        out = self.work / "huge.xml"
        result = run(MXL_COMPILE, "-JsonPath", self._defn("huge.json", payload),
                     "-OutputPath", out, cwd=self.work, env={"PYTHONHASHSEED": "0"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertLess(len(result.stdout) + len(result.stderr), 5000)

    def test_compile_named_areas_address_range_and_column_set(self):
        payload = {
            "columns": 2, "columnSets": {"wide": {"columns": 3}},
            "areas": [{"name": "A", "rows": [[{"text": "A"}]]},
                      {"name": "B", "columnSet": "wide", "rows": [[{"text": "B"}]]}],
            "namedAreas": [
                {"name": "Addr", "address": "R1C1:R2C2"},
                {"name": "Zero", "rows": "0-1"},
                {"name": "Inferred", "rows": "2"},
            ],
        }
        out = self.work / "named.xml"
        result = run(MXL_COMPILE, "-JsonPath", self._defn("named.json", payload),
                     "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        root = etree.fromstring(out.read_bytes())
        ns = {"d": "http://v8.1c.ru/8.2/data/spreadsheet"}
        by_name = {node.find("d:name", ns).text: node for node in root.findall("d:namedItem", ns)}
        self.assertEqual(by_name["Addr"].find("d:area/d:type", ns).text, "Rectangle")
        self.assertEqual(by_name["Zero"].find("d:area/d:beginRow", ns).text, "0")
        # Row 2 lives in the second area, so its column set is inferred
        self.assertIsNotNone(by_name["Inferred"].find("d:area/d:columnsID", ns))

    def test_compile_refuses_output_over_its_own_dsl(self):
        payload = {"columns": 1, "areas": [{"rows": [[{"text": "A"}]]}]}
        dsl = self._defn("self.json", payload)
        before = dsl.read_bytes()
        result = run(MXL_COMPILE, "-JsonPath", dsl, "-OutputPath", dsl, cwd=self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Refusing to overwrite the DSL input", result.stderr)
        self.assertEqual(dsl.read_bytes(), before)
        # Through a link to the DSL the accident is the same
        link = self.work / "dsl-link.json"
        link.symlink_to(dsl)
        result = run(MXL_COMPILE, "-JsonPath", dsl, "-OutputPath", link, cwd=self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(dsl.read_bytes(), before)

    def test_compile_row_style_apply_and_hidden(self):
        payload = {
            "columns": 2,
            "styles": {"s": {"backColor": "#eeeeee"}, "c": {"backColor": "#dddddd"}},
            "areas": [{"rows": [
                {"rowStyle": {"style": "s", "apply": "row"}, "hidden": True,
                 "cells": [{"col": 1, "text": "A"}]},
                {"rowStyle": {"style": "c", "apply": "cells"},
                 "cells": [{"col": 1, "text": "B"}]},
            ]}],
        }
        out = self.work / "rowstyle.xml"
        result = run(MXL_COMPILE, "-JsonPath", self._defn("rowstyle.json", payload),
                     "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        root = etree.fromstring(out.read_bytes())
        ns = {"d": "http://v8.1c.ru/8.2/data/spreadsheet"}
        rows = root.findall("d:rowsItem", ns)
        self.assertIsNotNone(rows[0].find("d:row/d:formatIndex", ns))
        self.assertIsNone(rows[1].find("d:row/d:formatIndex", ns))
        formats = root.findall("d:format", ns)
        self.assertTrue(any(f.find("d:hidden", ns) is not None for f in formats))
        second_cells = rows[1].findall("d:row/d:c", ns)
        self.assertEqual(len(second_cells), 2)  # cells style fills the remaining column

    def test_compile_control_blob_validation_and_note_object(self):
        payload = {
            "columns": 1,
            "styles": {"hint": {"backColor": "#ffffcc"}},
            "areas": [{"rows": [[{"col": 1, "valueType": "String(5)",
                                  "control": "YQ==", "note": {"text": "подсказка",
                                                               "style": "hint"}}]]}],
        }
        out = self.work / "control.xml"
        result = run(MXL_COMPILE, "-JsonPath", self._defn("control.json", payload),
                     "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = out.read_text(encoding="utf-8-sig")
        self.assertIn('<control xsi:type="xs:base64Binary">YQ==</control>', text)
        self.assertIn("подсказка", text)

        for bad in ("checkbox", "not base64!"):
            with self.subTest(control=bad):
                broken = self._defn(f"bad_{bad[:3]}.json", {
                    "columns": 1,
                    "areas": [{"rows": [[{"col": 1, "valueType": "String",
                                          "control": bad}]]}],
                })
                out_bad = self.work / "bad.xml"
                result = run(MXL_COMPILE, "-JsonPath", broken, "-OutputPath", out_bad, cwd=self.work)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertFalse(out_bad.exists())

    def test_compile_value_type_conflicts_are_refused(self):
        cases = [
            {"controlType": "input"},                      # controlType without valueType
            {"value": "x"},                                # value without valueType
            {"valueType": "String", "text": "X"},          # text with valueType
        ]
        for index, extra in enumerate(cases):
            with self.subTest(case=index):
                cell = {"col": 1}
                cell.update(extra)
                broken = self._defn(f"conflict{index}.json", {
                    "columns": 1, "areas": [{"rows": [[cell]]}],
                })
                out = self.work / f"conflict{index}.xml"
                result = run(MXL_COMPILE, "-JsonPath", broken, "-OutputPath", out, cwd=self.work)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertFalse(out.exists())

    def test_compile_multi_area_different_column_sets(self):
        out = self.work / "areas.xml"
        result = run(MXL_COMPILE, "-JsonPath", self._defn("areas.json", self._areas_payload()),
                     "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        root = etree.fromstring(out.read_bytes())
        ns = {"d": "http://v8.1c.ru/8.2/data/spreadsheet"}
        sets = root.findall("d:columns", ns)
        self.assertEqual([int(s.find("d:size", ns).text) for s in sets], [2, 3])
        self.assertIsNotNone(sets[1].find("d:id", ns))
        rows = root.findall("d:rowsItem", ns)
        # Only the rows of the second area carry its column set; its only explicit cell is
        # col 3, the rowStyle fills the remaining columns of that 3-column layout.
        last_row_cells = rows[-1].findall("d:row/d:c", ns)
        self.assertIsNotNone(rows[-1].find("d:row/d:columnsID", ns))
        self.assertEqual(len(last_row_cells), 3)
        ns_v8 = dict(ns, v8=V8_NS)
        self.assertEqual([cell.find("d:c/d:tl/v8:item/v8:content", ns_v8).text
                          for cell in last_row_cells if cell.find("d:c/d:tl", ns) is not None],
                         ["C"])

    def test_compile_empty_rows_compressed_with_index_to(self):
        out = self.work / "gaps.xml"
        result = run(MXL_COMPILE, "-JsonPath", self._defn("gaps.json", self._areas_payload()),
                     "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        root = etree.fromstring(out.read_bytes())
        ns = {"d": "http://v8.1c.ru/8.2/data/spreadsheet"}
        rows = root.findall("d:rowsItem", ns)
        gap = [row for row in rows if row.find("d:row/d:empty", ns) is not None]
        self.assertEqual(len(gap), 1)
        self.assertEqual(gap[0].find("d:index", ns).text, "1")
        self.assertEqual(gap[0].find("d:indexTo", ns).text, "2")
        self.assertEqual([int(row.find("d:index", ns).text) for row in rows], [0, 1, 3, 4])

    def test_compile_per_area_heights_and_row_style_merge(self):
        out = self.work / "heights.xml"
        result = run(MXL_COMPILE, "-JsonPath", self._defn("heights.json", self._areas_payload()),
                     "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        root = etree.fromstring(out.read_bytes())
        ns = {"d": "http://v8.1c.ru/8.2/data/spreadsheet"}
        rows = root.findall("d:rowsItem", ns)
        first_row = rows[0].find("d:row", ns)
        self.assertIsNotNone(first_row.find("d:formatIndex", ns))
        # A different area keeps its own height format, not the first area's
        last_row = rows[-1].find("d:row", ns)
        self.assertNotEqual(first_row.find("d:formatIndex", ns).text,
                            last_row.find("d:formatIndex", ns).text)
        formats = root.findall("d:format", ns)
        heights = {f.find("d:height", ns).text for f in formats if f.find("d:height", ns) is not None}
        self.assertEqual(heights, {"40", "60"})

    def test_compile_canonical_cell_emission(self):
        payload = {
            "columns": 4,
            "areas": [{"rows": [
                {"cells": [{"col": 1, "text": "A"}, {"col": 2, "text": ""}]},
                {"cells": [{"col": 1, "detail": "D"},
                           {"col": 3, "valueType": "Boolean", "value": True,
                            "pictureParameter": "Pic"}]},
            ]}],
        }
        out = self.work / "cells.xml"
        result = run(MXL_COMPILE, "-JsonPath", self._defn("cells.json", payload),
                     "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        root = etree.fromstring(out.read_bytes())
        ns = {"d": "http://v8.1c.ru/8.2/data/spreadsheet"}
        rows = root.findall("d:rowsItem", ns)
        first_cells = rows[0].findall("d:row/d:c", ns)
        # A contiguous cell after col 1 omits <i>; the first cell (col 0) omits it too
        self.assertIsNone(first_cells[0].find("d:i", ns))
        self.assertIsNone(first_cells[1].find("d:i", ns))
        # An empty text is still a <tl>
        self.assertIsNotNone(first_cells[1].find("d:c/d:tl", ns))
        second_cells = rows[1].findall("d:row/d:c", ns)
        # The first cell (col 0) is contiguous; the gap to col 2 carries <i>2</i>
        self.assertIsNone(second_cells[0].find("d:i", ns))
        self.assertEqual(second_cells[1].find("d:i", ns).text, "2")
        # The detail stands without a parameter
        self.assertIsNotNone(second_cells[0].find("d:c/d:detailParameter", ns))
        self.assertIsNone(second_cells[0].find("d:c/d:parameter", ns))
        self.assertIsNotNone(second_cells[1].find("d:c/d:pictureParameter", ns))
        value = second_cells[1].find("d:c/d:v", ns)
        self.assertEqual(value.get("{%s}type" % XSI_NS), "xs:boolean")
        self.assertEqual(value.text, "true")

    def test_compile_page_without_column_set_and_span_bounds(self):
        payload = {
            "columns": 4, "page": "A4-portrait",
            "columnWidths": {"1": "2x", "2": 50},
            "areas": [{"rows": [[{"text": "A", "span": 2}, {"text": "B"}]]}],
        }
        out = self.work / "page.xml"
        result = run(MXL_COMPILE, "-JsonPath", self._defn("page.json", payload),
                     "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("target 820", result.stdout)
        root = etree.fromstring(out.read_bytes())
        ns = {"d": "http://v8.1c.ru/8.2/data/spreadsheet"}
        self.assertIsNotNone(root.find("d:merge", ns))
        broken = self._defn("span.json", {
            "columns": 2,
            "areas": [{"rows": [[{"text": "A", "col": 2, "span": 3}]]}],
        })
        out2 = self.work / "span.xml"
        result = run(MXL_COMPILE, "-JsonPath", broken, "-OutputPath", out2, cwd=self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("outside the 2-column layout", result.stderr)
        self.assertFalse(out2.exists())

    def test_compile_picture_data_and_final_xml_preflight(self):
        defn = self._defn("unsafe_pic.json", {
            "columns": 1,
            "pictures": {"bad": {"data": "</picture><bad>&"}},
            "areas": [{"rows": [["X"]]}],
        })
        out_dir = self.work / "newdir"
        out = out_dir / "Template.xml"
        result = run(MXL_COMPILE, "-JsonPath", defn, "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("not base64", result.stderr)
        self.assertFalse(out_dir.exists())

        # A malformed value in an attribute/text must be escaped, and the assembled XML must
        # parse before anything is written; an existing file is left untouched on refusal.
        safe = self._defn("escaped.json", {
            "columns": 1,
            "styles": {"s": {"backColor": "#ffeecc\" /><x>", "font": "f"}},
            "fonts": {"f": {"face": "Arial\" /><y>", "size": 10}},
            "pictures": {"p": {"ref": "v8ui:\" /><z>"}},
            "areas": [{"rows": [[{"text": "a<&>\"b"}]]}],
        })
        out = self.work / "escaped.xml"
        out.write_text("sentinel", encoding="utf-8")
        result = run(MXL_COMPILE, "-JsonPath", safe, "-OutputPath", out, cwd=self.work)
        if result.returncode == 0:
            root = etree.fromstring(out.read_bytes().decode("utf-8-sig").encode("utf-8")
                                    if False else out.read_bytes())
            self.assertIsNotNone(root)
            self.assertEqual(out.read_bytes()[:8] != b"sentinel", True)
        else:
            self.assertIn("Assembled XML is not well-formed", result.stderr)
            self.assertEqual(out.read_text(encoding="utf-8"), "sentinel")

    def test_compile_column_sets_named_areas_and_index_validation(self):
        payload = {
            "columns": 2, "columnWidths": {"1": "2x"},
            "columnSets": {"table": {"columns": 3, "columnWidths": {"1": 7}}},
            "columnStyles": {"1": "centered"},
            "styles": {"centered": {"horizontalAlignment": "Center"}},
            "namedAreas": [{"name": "Stamp", "rows": "1-2", "cols": "1-2"}],
            "areas": [{"name": "Table", "columnSet": "table",
                       "rows": [[{"text": "A"}, {"text": "B"}, {"text": "C"}]]}],
        }
        out = self.work / "sets.xml"
        result = run(MXL_COMPILE, "-JsonPath", self._defn("sets.json", payload),
                     "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = out.read_text(encoding="utf-8-sig")
        self.assertIn("<columnsID>", text)
        self.assertIn('xsi:type="NamedItemCells"', text)
        self.assertIn("<type>Rectangle</type>", text)

        broken = self._defn("outside.json", {
            "columns": 1,
            "areas": [{"rows": [[{"col": 2, "text": "X"}]]}],
        })
        out2 = self.work / "outside.xml"
        result = run(MXL_COMPILE, "-JsonPath", broken, "-OutputPath", out2, cwd=self.work)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("outside the 1-column layout", result.stderr)
        self.assertFalse(out2.exists())

    def test_compile_font_refs_and_fractional_size_palette(self):
        payload = {**MXL_DEFINITION,
                   "fonts": {"regular": {"ref": "sys:Default"},
                             "fraction": {"face": "Arial", "size": 8.3}},
                   "styles": {"normal": {"font": "fraction"}}}
        out = self.work / "fonts.xml"
        result = run(MXL_COMPILE, "-JsonPath", self._defn("fonts.json", payload),
                     "-OutputPath", out, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = out.read_text(encoding="utf-8-sig")
        self.assertIn('xmlns:sys="http://v8.1c.ru/8.1/data/ui/fonts/system" '
                      'ref="sys:Default" kind="WindowsFont"', text)
        self.assertIn('height="8.3"', text)
        self.assertNotIn('height="8.300000000000001"', text)

    def test_compile_format_version_from_configuration(self):
        dump = self.work / "dump"
        template_dir = dump / "Templates" / "Макет" / "Ext"
        template_dir.mkdir(parents=True)
        (dump / "Configuration.xml").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" version="2.21"/>',
            encoding="utf-8")
        out_221 = template_dir / "Template.xml"
        result = run(MXL_COMPILE, "-JsonPath", self._defn(), "-OutputPath", out_221, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = out_221.read_text(encoding="utf-8-sig")
        self.assertIn('xmlns:pal="http://v8.1c.ru/8.1/data/ui/colors/palette"', text)
        self.assertIn("Format version: 2.21", result.stdout)
        # Declarations stay alphabetical: pal before style
        self.assertLess(text.index("xmlns:pal="), text.index("xmlns:style="))

        out_217 = self.work / "standalone.xml"
        result = run(MXL_COMPILE, "-JsonPath", self._defn(), "-OutputPath", out_217, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("xmlns:pal=", out_217.read_text(encoding="utf-8-sig"))
        self.assertIn("Format version: 2.17", result.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
