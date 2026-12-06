#!/usr/bin/env python3
"""Focused parity checks for the Python port of xdto-validate.ps1 (v1.7).

Run: python -B tools/tests/xdto-validate-python-regression.py

Synthetic packages only: no 1C platform, no PowerShell host, no network.

Two groups of cases:

* operator-parity cases — an upper/lower-case lexeme, an upper-case local name
  or a differently-cased namespace/registration that PowerShell's `-eq`, `-in`,
  `switch` and hashtable lookups accept; the port must accept them too, while
  the deliberately case-sensitive sites (`-ceq` on `fixed`, HashSet/ArrayList
  `.Contains`, `[array]::IndexOf`, XPath `local-name()`/`@variety`, XML
  attribute and prefix names) must stay exact;
* hardening and diagnostics cases — a DTD/entity declaration is refused by the
  port's own secure parser (a documented extension, not a proven PowerShell
  behaviour), and unparsable primary files exit 1 with a clean message.
"""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
XDOTO = ROOT / "content/skills/1c-metadata-manage/tools/1c-xdto-manage/scripts"
XDTO_NS = "http://v8.1c.ru/8.1/xdto"
MD_NS = "http://v8.1c.ru/8.3/MDClasses"
XSD_NS = "http://www.w3.org/2001/XMLSchema"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"

DECL = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    "<package xmlns=\"%s\" xmlns:xs=\"%s\" xmlns:xsi=\"%s\" "
    'targetNamespace="urn:t">' % (XDTO_NS, XSD_NS, XSI_NS)
)
END = "</package>"


def metadata(name="Пакет", namespace=None, extra=""):
    ns = "<Namespace>%s</Namespace>" % namespace if namespace else ""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<MetaDataObject xmlns="%s"><XDTOPackage><Properties><Name>%s</Name>%s'
        "</Properties>%s</XDTOPackage></MetaDataObject>"
        % (MD_NS, name, ns, extra)
    )


def configuration(*names):
    items = "".join("<XDTOPackage>%s</XDTOPackage>" % item for item in names)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<MetaDataObject xmlns="%s"><Configuration><ChildObjects>%s'
        "</ChildObjects></Configuration></MetaDataObject>" % (MD_NS, items)
    )


class XdtoValidatePortTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="xdto-validate-"))
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, path, data, bom=False):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, str):
            data = data.encode("utf-8")
        if bom:
            data = b"\xef\xbb\xbf" + data
        path.write_bytes(data)
        return path

    def fixture(self, bin_xml, name="Пакет", bom=True, md=None, config=None,
                others=None, root_name="cfg"):
        root = self.tmp / root_name
        bin_path = self.write(root / "XDTOPackages" / name / "Ext" /
                              "Package.bin", bin_xml, bom=bom)
        if md is not None:
            self.write(root / "XDTOPackages" / (name + ".xml"), md)
        if config is not None:
            self.write(root / "Configuration.xml", config)
        for other_name, other_bin in (others or {}).items():
            self.write(root / "XDTOPackages" / other_name / "Ext" /
                       "Package.bin", other_bin, bom=True)
        return root, bin_path

    def run_tool(self, bin_path, *args):
        return subprocess.run(
            [sys.executable, "-B", str(XDOTO / "xdto-validate.py"),
             "-PackagePath", str(bin_path), *[str(arg) for arg in args]],
            cwd=str(self.tmp), capture_output=True, text=True,
            encoding="utf-8", errors="replace")

    def assert_ok(self, run):
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)

    def assert_failed(self, run):
        self.assertEqual(1, run.returncode, run.stdout + run.stderr)
        self.assertNotIn("Traceback", run.stderr)

    # --- operator parity: case-insensitive sites -------------------------

    def test_root_local_name_is_case_insensitive(self):
        root, bin_path = self.fixture(
            '<PACKAGE xmlns="%s" targetNamespace="urn:t"/>' % XDTO_NS)
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertNotIn("Ожидался корневой", run.stdout)

    def test_switch_collects_uppercase_import(self):
        text = DECL.replace('xmlns:xsi="%s"' % XSI_NS,
                            'xmlns:xsi="%s" xmlns:p="urn:x"' % XSI_NS)
        root, bin_path = self.fixture(
            text + '<IMPORT namespace="urn:x"/>'
            '<objectType name="T"><property name="P" type="p:X"/></objectType>'
            + END)
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertNotIn("не объявлен", run.stdout)

    def test_switch_collects_uppercase_global_property(self):
        text = DECL.replace('xmlns:xsi="%s"' % XSI_NS,
                            'xmlns:xsi="%s" xmlns:p="urn:t"' % XSI_NS)
        root, bin_path = self.fixture(
            text + '<PROPERTY name="G"/>'
            '<objectType name="T"><property ref="p:G"/></objectType>' + END)
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertNotIn("глобального свойства", run.stdout)

    def test_duplicate_type_names_ignore_case(self):
        root, bin_path = self.fixture(
            DECL + '<objectType name="T"/><objectType name="t"/>' + END)
        run = self.run_tool(bin_path)
        self.assert_failed(run)
        self.assertIn("Дублирующееся имя типа", run.stdout)

    def test_uppercase_objecttype_counts_as_declaration(self):
        text = DECL.replace('xmlns:xsi="%s"' % XSI_NS,
                            'xmlns:xsi="%s" xmlns:p="urn:t"' % XSI_NS)
        root, bin_path = self.fixture(
            text + '<OBJECTTYPE name="T"/>'
            '<objectType name="X"><property name="P" type="p:T"/></objectType>'
            + END)
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertNotIn("нет типа", run.stdout)

    def test_whitespace_lexeme_ignores_case(self):
        root, bin_path = self.fixture(
            DECL + '<valueType name="V" whiteSpace="PRESERVE"/>' + END)
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertNotIn("whiteSpace", run.stdout)

    def test_variety_lexeme_ignores_case(self):
        root, bin_path = self.fixture(
            DECL + '<valueType name="V" variety="list" itemType="xs:string"/>'
            + END)
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertNotIn("variety", run.stdout)

    def test_property_form_lexeme_ignores_case(self):
        root, bin_path = self.fixture(
            DECL + '<objectType name="T">'
            '<property name="P" type="xs:string" form="attribute"/>'
            "</objectType>" + END)
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertNotIn("недопустимое form", run.stdout)

    def test_nillable_attribute_form_ignores_case(self):
        root, bin_path = self.fixture(
            DECL + '<objectType name="T">'
            '<property name="P" type="xs:string" form="ATTRIBUTE" '
            'nillable="TRUE"/></objectType>' + END)
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertIn("nillable", run.stdout)

    def test_anytype_reference_ignores_case(self):
        root, bin_path = self.fixture(
            DECL + '<import namespace="urn:x"/><objectType name="T">'
            '<property name="P" type="xs:AnyType"/></objectType>' + END)
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertIn("anyType", run.stdout)

    def test_objecttype_xsitype_ignores_case(self):
        root, bin_path = self.fixture(
            DECL + '<typeDef xsi:type="objecttype" minLength="5" '
            'maxLength="2"/>' + END)
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertNotIn("minLength", run.stdout)

    def test_local_reference_namespace_ignores_case(self):
        text = DECL.replace('targetNamespace="urn:t"',
                            'targetNamespace="urn:t" xmlns:p="URN:T"')
        root, bin_path = self.fixture(
            text + '<objectType name="T"><property name="P" type="p:T"/>'
            "</objectType>" + END)
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertNotIn("не объявлен", run.stdout)

    def test_base_kind_check_ignores_namespace_case(self):
        text = DECL.replace('targetNamespace="urn:t"',
                            'targetNamespace="urn:t" xmlns:p="URN:T"')
        root, bin_path = self.fixture(
            text + '<valueType name="V" base="xs:string"/>'
            '<objectType name="T" base="p:V"/>' + END)
        run = self.run_tool(bin_path)
        self.assert_failed(run)
        self.assertIn("ссылается на valueType", run.stdout)

    def test_metadata_name_ignores_case(self):
        root, bin_path = self.fixture(
            DECL + END, md=metadata(name="пакет"))
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertNotIn("не совпадает с именем каталога", run.stdout)

    def test_metadata_namespace_ignores_case(self):
        root, bin_path = self.fixture(
            DECL + END, md=metadata(namespace="URN:T"))
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertNotIn("не совпадает с targetNamespace", run.stdout)

    def test_registration_ignores_case(self):
        root, bin_path = self.fixture(
            DECL + END, md=metadata(), config=configuration("пакет"))
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertNotIn("отсутствует в ChildObjects", run.stdout)

    def test_target_namespace_clash_ignores_case(self):
        text = DECL.replace('targetNamespace="urn:t"',
                            'targetNamespace="urn:T"')
        root, bin_path = self.fixture(
            text + END, md=metadata(namespace="urn:T"),
            config=configuration("Пакет", "Другой"),
            others={"Другой": '<package xmlns="%s" targetNamespace="urn:t"/>'
                              % XDTO_NS})
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertIn("объявлен также", run.stdout)

    def test_import_lookup_ignores_case(self):
        root, bin_path = self.fixture(
            DECL + '<import namespace="URN:DEP"/>' + END,
            md=metadata(), config=configuration("Пакет", "Другой"),
            others={"Другой": '<package xmlns="%s" targetNamespace="urn:dep"/>'
                              % XDTO_NS})
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertNotIn("не определены в конфигурации", run.stdout)

    def test_platform_namespace_ignores_case(self):
        root, bin_path = self.fixture(
            DECL + '<import namespace="HTTP://WWW.W3.ORG/2001/XMLSCHEMA"/>'
            + END, md=metadata(), config=configuration("Пакет"))
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertNotIn("не определены в конфигурации", run.stdout)

    def test_bin_file_name_ignores_case(self):
        root = self.tmp / "cfg"
        bin_path = self.write(root / "XDTOPackages" / "Пакет" / "Ext" /
                              "package.bin", DECL + END, bom=True)
        self.write(root / "XDTOPackages" / "Пакет.xml", metadata())
        self.write(root / "Configuration.xml", configuration("Пакет"))
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertNotIn("Не найден Ext/Package.bin", run.stdout)

    # --- hardening: secure parser and clean diagnostics -----------------

    def test_bin_with_dtd_is_refused(self):
        root, bin_path = self.fixture(
            '<?xml version="1.0"?><!DOCTYPE package [<!ENTITY x "y">]>'
            '<package xmlns="%s" targetNamespace="urn:t">&x;</package>'
            % XDTO_NS)
        run = self.run_tool(bin_path)
        self.assert_failed(run)
        self.assertIn("DTD", run.stdout)

    def test_metadata_with_dtd_is_refused(self):
        root, bin_path = self.fixture(
            DECL + END,
            md='<?xml version="1.0"?><!DOCTYPE MetaDataObject>'
               '<MetaDataObject xmlns="%s"><XDTOPackage><Properties>'
               "<Name>Пакет</Name></Properties></XDTOPackage>"
               "</MetaDataObject>" % MD_NS)
        run = self.run_tool(bin_path)
        self.assert_failed(run)
        self.assertIn("DTD", run.stdout)

    def test_config_with_dtd_is_refused(self):
        root, bin_path = self.fixture(
            DECL + END, md=metadata(),
            config='<?xml version="1.0"?><!DOCTYPE MetaDataObject>'
                   '<MetaDataObject xmlns="%s"><Configuration><ChildObjects>'
                   "<XDTOPackage>Пакет</XDTOPackage></ChildObjects>"
                   "</Configuration></MetaDataObject>" % MD_NS)
        run = self.run_tool(bin_path)
        self.assert_failed(run)
        self.assertIn("DTD", run.stdout)

    def test_context_bin_with_dtd_is_skipped(self):
        root, bin_path = self.fixture(
            DECL + END, md=metadata(), config=configuration("Пакет", "Другой"),
            others={"Другой": '<?xml version="1.0"?><!DOCTYPE package>'
                              '<package xmlns="%s" targetNamespace="urn:t"/>'
                              % XDTO_NS})
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertNotIn("объявлен также", run.stdout)

    def test_metadata_parse_error_exits_cleanly(self):
        root, bin_path = self.fixture(DECL + END, md="<MetaDataObject")
        run = self.run_tool(bin_path)
        self.assert_failed(run)
        self.assertIn("объект метаданных", run.stdout)

    def test_config_parse_error_exits_cleanly(self):
        root, bin_path = self.fixture(DECL + END, md=metadata(),
                                      config="<MetaDataObject")
        run = self.run_tool(bin_path)
        self.assert_failed(run)
        self.assertIn("Configuration.xml", run.stdout)

    # --- report file ----------------------------------------------------

    def test_outfile_is_empty_for_a_clean_report(self):
        root, bin_path = self.fixture(
            DECL + END, md=metadata(), config=configuration("Пакет"))
        out = self.tmp / "report.txt"
        run = self.run_tool(bin_path, "-OutFile", out)
        self.assert_ok(run)
        self.assertEqual(b"", out.read_bytes())

    def test_outfile_has_bom_and_result_on_errors(self):
        root, bin_path = self.fixture(
            DECL + '<objectType name="T"/><objectType name="T"/>' + END,
            md=metadata(), config=configuration("Пакет"))
        out = self.tmp / "report.txt"
        run = self.run_tool(bin_path, "-OutFile", out)
        self.assert_failed(run)
        content = out.read_bytes()
        self.assertTrue(content.startswith(b"\xef\xbb\xbf"))
        self.assertIn("=== Result:".encode("utf-8"), content)

    # --- deliberately case-sensitive sites must stay exact --------------

    def test_fixed_lexeme_stays_case_sensitive(self):
        root, bin_path = self.fixture(
            DECL + '<objectType name="T"><property name="P" type="xs:string" '
            'fixed="TRUE" default="v"/></objectType>' + END)
        run = self.run_tool(bin_path)
        self.assert_failed(run)
        self.assertIn('fixed="TRUE"', run.stdout)

    def test_xpath_selection_stays_case_sensitive(self):
        root, bin_path = self.fixture(
            DECL + '<VALUETYPE name="V" minLength="5" maxLength="2"/>' + END)
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertNotIn("minLength", run.stdout)

    def test_union_xpath_selection_stays_case_sensitive(self):
        root, bin_path = self.fixture(
            DECL + '<valueType name="V" variety="UNION"/>' + END)
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertNotIn("состав объединения пуст", run.stdout)

    def test_type_sets_stay_case_sensitive(self):
        text = DECL.replace('xmlns:xsi="%s"' % XSI_NS,
                            'xmlns:xsi="%s" xmlns:p="urn:t"' % XSI_NS)
        root, bin_path = self.fixture(
            text + '<objectType name="t"/>'
            '<objectType name="X"><property name="P" type="p:T"/></objectType>'
            + END)
        run = self.run_tool(bin_path)
        self.assert_failed(run)
        self.assertIn("нет типа", run.stdout)

    def test_global_property_sets_stay_case_sensitive(self):
        text = DECL.replace('xmlns:xsi="%s"' % XSI_NS,
                            'xmlns:xsi="%s" xmlns:p="urn:t"' % XSI_NS)
        root, bin_path = self.fixture(
            text + '<property name="g"/>'
            '<objectType name="T"><property ref="p:G"/></objectType>' + END)
        run = self.run_tool(bin_path)
        self.assert_failed(run)
        self.assertIn("глобального свойства", run.stdout)

    def test_import_list_stays_case_sensitive(self):
        text = DECL.replace('xmlns:xsi="%s"' % XSI_NS,
                            'xmlns:xsi="%s" xmlns:p="URN:X"' % XSI_NS)
        root, bin_path = self.fixture(
            text + '<import namespace="urn:x"/><objectType name="T">'
            '<property name="P" type="p:Some"/></objectType>' + END)
        run = self.run_tool(bin_path)
        self.assert_failed(run)
        self.assertIn("не объявлен", run.stdout)

    def test_prefix_lookup_stays_case_sensitive(self):
        text = DECL.replace('xmlns:xsi="%s"' % XSI_NS,
                            'xmlns:xsi="%s" xmlns:p="urn:t"' % XSI_NS)
        root, bin_path = self.fixture(
            text + '<objectType name="T"><property name="P" type="P:T"/>'
            "</objectType>" + END)
        run = self.run_tool(bin_path)
        self.assert_failed(run)
        self.assertIn("не объявлен", run.stdout)

    def test_top_order_index_stays_case_sensitive(self):
        root, bin_path = self.fixture(
            DECL + '<OBJECTTYPE name="T"/><import namespace="urn:x"/>' + END)
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertNotIn("Нарушен порядок", run.stdout)

    # --- remaining 12-check branches ------------------------------------

    def test_primary_bin_malformed_exits_cleanly(self):
        root, bin_path = self.fixture(
            '<?xml version="1.0"?><package xmlns="%s"' % XDTO_NS)
        run = self.run_tool(bin_path)
        self.assert_failed(run)
        self.assertIn("Package.bin", run.stdout)

    def test_root_and_target_namespace_are_checked(self):
        cases = {
            "root": ('<root xmlns="%s"/>' % XDTO_NS, "Ожидался корневой"),
            "target": ('<package xmlns="%s"/>' % XDTO_NS, "targetNamespace"),
        }
        for label, (xml, expected) in cases.items():
            with self.subTest(case=label):
                root, bin_path = self.fixture(xml, root_name="case-" + label)
                run = self.run_tool(bin_path)
                self.assert_failed(run)
                self.assertIn(expected, run.stdout)

    def test_top_level_order_violation_is_an_error(self):
        root, bin_path = self.fixture(
            DECL + '<objectType name="T"/><import namespace="urn:x"/>' + END)
        run = self.run_tool(bin_path)
        self.assert_failed(run)
        self.assertIn("Нарушен порядок", run.stdout)

    def test_type_without_name_is_an_error(self):
        root, bin_path = self.fixture(DECL + "<objectType/>" + END)
        run = self.run_tool(bin_path)
        self.assert_failed(run)
        self.assertIn("без атрибута name", run.stdout)

    def test_clark_notation_is_resolved_and_validated(self):
        cases = {
            "valid": ('<objectType name="T">'
                      '<property name="P" type="{urn:t}T"/></objectType>',
                      None),
            "invalid": ('<objectType name="T">'
                        '<property name="P" type="{urn:t"/></objectType>',
                        "Некорректная нотация Кларка"),
        }
        for label, (xml, expected) in cases.items():
            with self.subTest(case=label):
                root, bin_path = self.fixture(DECL + xml + END,
                                              root_name="case-" + label)
                run = self.run_tool(bin_path)
                if expected:
                    self.assert_failed(run)
                    self.assertIn(expected, run.stdout)
                else:
                    self.assert_ok(run)

    def test_member_types_resolution_is_checked(self):
        text = DECL.replace('xmlns:xsi="%s"' % XSI_NS,
                            'xmlns:xsi="%s" xmlns:p="urn:t"' % XSI_NS)
        root, bin_path = self.fixture(
            text + '<valueType name="U" memberTypes="p:Missing"/>' + END)
        run = self.run_tool(bin_path)
        self.assert_failed(run)
        self.assertIn("нет типа", run.stdout)

    def test_unused_import_with_anytype_warns(self):
        root, bin_path = self.fixture(
            DECL + '<import namespace="urn:x"/><objectType name="T">'
            '<property name="P" type="xs:anyType"/></objectType>' + END)
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertIn("Импорт(ы) без единого", run.stdout)

    def test_numeric_facets_and_list_variety(self):
        cases = {
            "minmax": ('<valueType name="V" minLength="5" maxLength="2"/>',
                       "minLength (5) больше maxLength"),
            "fraction": ('<valueType name="V" totalDigits="2" '
                         'fractionDigits="5"/>',
                         "fractionDigits (5) больше totalDigits"),
            "length_warn": ('<valueType name="V" length="5" minLength="1"/>',
                            "length задан вместе"),
            "list_warn": ('<valueType name="V" variety="List"/>',
                          'variety="List" без itemType'),
        }
        for label, (xml, expected) in cases.items():
            with self.subTest(case=label):
                root, bin_path = self.fixture(DECL + xml + END,
                                              root_name="case-" + label)
                run = self.run_tool(bin_path)
                self.assertIn(expected, run.stdout)
                if label.endswith("warn"):
                    self.assert_ok(run)
                else:
                    self.assert_failed(run)

    def test_invalid_lexemes_are_errors(self):
        cases = {
            "whitespace": ('<valueType name="V" whiteSpace="strip"/>',
                           "недопустимое whiteSpace"),
            "variety": ('<valueType name="V" variety="Mixed"/>',
                        "недопустимое variety"),
            "form": ('<objectType name="T"><property name="P" '
                     'type="xs:string" form="Cell"/></objectType>',
                     "недопустимое form"),
        }
        for label, (xml, expected) in cases.items():
            with self.subTest(case=label):
                root, bin_path = self.fixture(DECL + xml + END,
                                              root_name="case-" + label)
                run = self.run_tool(bin_path)
                self.assert_failed(run)
                self.assertIn(expected, run.stdout)

    def test_property_bounds_and_missing_identity(self):
        cases = {
            "upper": ('<objectType name="T"><property name="P" '
                      'type="xs:string" upperBound="0"/></objectType>',
                      "upperBound="),
            "lower": ('<objectType name="T"><property name="P" '
                      'type="xs:string" lowerBound="3" upperBound="2"/>'
                      "</objectType>", "lowerBound (3) больше upperBound"),
            "identity": ('<objectType name="T"><property type="xs:string"/>'
                         "</objectType>", "без name и без ref"),
        }
        for label, (xml, expected) in cases.items():
            with self.subTest(case=label):
                root, bin_path = self.fixture(DECL + xml + END,
                                              root_name="case-" + label)
                run = self.run_tool(bin_path)
                self.assert_failed(run)
                self.assertIn(expected, run.stdout)

    def test_fixed_invalid_lexeme_is_an_error(self):
        root, bin_path = self.fixture(
            DECL + '<objectType name="T"><property name="P" type="xs:string" '
            'fixed="maybe"/></objectType>' + END)
        run = self.run_tool(bin_path)
        self.assert_failed(run)
        self.assertIn('fixed="maybe"', run.stdout)

    def test_duplicate_property_name_is_an_error(self):
        root, bin_path = self.fixture(
            DECL + '<objectType name="T"><property name="P" type="xs:string"/>'
            '<property name="P" type="xs:string"/></objectType>' + END)
        run = self.run_tool(bin_path)
        self.assert_failed(run)
        self.assertIn("дублирующееся имя свойства", run.stdout)

    def test_duplicate_property_name_ignores_case(self):
        root, bin_path = self.fixture(
            DECL + '<objectType name="T"><property name="P" type="xs:string"/>'
            '<property name="p" type="xs:string"/></objectType>' + END)
        run = self.run_tool(bin_path)
        self.assert_failed(run)
        self.assertIn("дублирующееся имя свойства", run.stdout)

    def test_structural_property_conflicts(self):
        cases = {
            "name_ref": ('<objectType name="T"><property name="P" ref="G"/>'
                         "</objectType>", "одновременно name и ref"),
            "type_inline": ('<objectType name="T"><property name="P" '
                            'type="xs:string"><typeDef '
                            'xsi:type="ValueType"/></property></objectType>',
                            "одновременно type и вложенный <typeDef>"),
            "no_xsi": ('<objectType name="T"><property name="P">'
                       "<typeDef/></property></objectType>",
                       "не задан xsi:type"),
        }
        for label, (xml, expected) in cases.items():
            with self.subTest(case=label):
                root, bin_path = self.fixture(DECL + xml + END,
                                              root_name="case-" + label)
                run = self.run_tool(bin_path)
                self.assert_failed(run)
                self.assertIn(expected, run.stdout)

    def test_typedef_inside_valuetype_warns(self):
        root, bin_path = self.fixture(
            DECL + '<valueType name="V"><typeDef xsi:type="ValueType" '
            'base="xs:string"/></valueType>' + END)
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertIn("платформа его здесь не пишет", run.stdout)

    def test_empty_union_warns(self):
        root, bin_path = self.fixture(
            DECL + '<valueType name="V" variety="Union"/>' + END)
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertIn("состав объединения пуст", run.stdout)

    def test_metadata_identity_errors(self):
        cases = {
            "no_name": (metadata().replace("<Name>Пакет</Name>", ""),
                        "не задано <Name>"),
            "name": (metadata(name="Другое"),
                     "не совпадает с именем каталога"),
            "namespace": (metadata(namespace="urn:other"),
                          "не совпадает с targetNamespace"),
        }
        for label, (md, expected) in cases.items():
            with self.subTest(case=label):
                root, bin_path = self.fixture(DECL + END, md=md,
                                              root_name="case-" + label)
                run = self.run_tool(bin_path)
                self.assert_failed(run)
                self.assertIn(expected, run.stdout)

    def test_metadata_file_missing_warns(self):
        root, bin_path = self.fixture(DECL + END)
        run = self.run_tool(bin_path)
        self.assert_ok(run)
        self.assertIn("не найден рядом с каталогом пакета", run.stdout)

    def test_bom_warning_and_detailed_ok_lines(self):
        root, bin_path = self.fixture(DECL + END, bom=False)
        run = self.run_tool(bin_path, "-Detailed")
        self.assert_ok(run)
        self.assertIn("без BOM UTF-8", run.stdout)
        self.assertIn("[OK]", run.stdout)

    def test_bom_present_is_reported(self):
        root, bin_path = self.fixture(DECL + END, bom=True)
        run = self.run_tool(bin_path, "-Detailed")
        self.assert_ok(run)
        self.assertIn("Кодировка: UTF-8 с BOM", run.stdout)

    def test_namespace_unique_ok_and_missing_configuration_warns(self):
        root, bin_path = self.fixture(
            DECL + END, config=configuration("Пакет"),
            others={"Другой": '<package xmlns="%s" targetNamespace="urn:o"/>'
                              % XDTO_NS},
            root_name="unique")
        run = self.run_tool(bin_path, "-Detailed")
        self.assert_ok(run)
        self.assertIn("targetNamespace уникален", run.stdout)
        root, bin_path = self.fixture(DECL + END, root_name="noconfig")
        run = self.run_tool(bin_path, "-Detailed")
        self.assert_ok(run)
        self.assertIn("Configuration.xml не найден", run.stdout)

    def test_external_entity_is_refused_and_not_disclosed(self):
        marker = "MARKER-7f3c-XDTO"
        marker_file = self.write(self.tmp / "marker.txt", marker)
        external = (
            '<!DOCTYPE package [<!ENTITY leak SYSTEM "%s">]>'
            '<package xmlns="%s" targetNamespace="urn:t">'
            "<objectType name='T'><property name='P' type='xs:string'>"
            "&leak;</property></objectType></package>"
            % (marker_file.as_uri(), XDTO_NS))
        config = configuration("Пакет", "Другой")
        cases = {
            "primary": (external, "DTD", True),
            "context": (external, "объявлен также", False),
        }
        for label, (xml, text, primary) in cases.items():
            with self.subTest(case=label):
                name = "case-" + label
                if primary:
                    root, bin_path = self.fixture(
                        xml, md=metadata(), config=config, root_name=name)
                else:
                    root, bin_path = self.fixture(
                        DECL + END, md=metadata(), config=config,
                        others={"Другой": xml}, root_name=name)
                out = self.tmp / (name + "-report.txt")
                run = self.run_tool(bin_path, "-OutFile", out)
                if primary:
                    self.assert_failed(run)
                    self.assertIn(text, run.stdout)
                else:
                    self.assert_ok(run)
                    self.assertNotIn(text, run.stdout)
                self.assertNotIn(marker, run.stdout)
                self.assertNotIn(marker.encode("utf-8"), out.read_bytes())

    # --- unchanged CLI behaviour ----------------------------------------

    def test_max_errors_stop_line(self):
        root, bin_path = self.fixture(
            DECL + '<objectType name="T"/><objectType name="T"/>' + END)
        run = self.run_tool(bin_path, "-MaxErrors", "1")
        self.assert_failed(run)
        self.assertIn("Остановлено после 1 ошибок", run.stdout)

    def test_detailed_lists_ok_lines(self):
        root, bin_path = self.fixture(DECL + END)
        run = self.run_tool(bin_path, "-Detailed")
        self.assert_ok(run)
        self.assertIn("[OK]", run.stdout)

    def test_missing_package_bin_exits_one(self):
        path = self.tmp / "missing" / "Ext" / "Package.bin"
        run = self.run_tool(path)
        self.assert_failed(run)
        self.assertIn("Не найден Ext/Package.bin", run.stdout)

    def test_config_dir_defaults_to_the_configuration_root(self):
        root, bin_path = self.fixture(
            DECL + END, md=metadata(),
            config=configuration("Другой"))
        run = self.run_tool(bin_path)
        self.assert_failed(run)
        self.assertIn("отсутствует в ChildObjects", run.stdout)

    def test_missing_import_is_an_error(self):
        root, bin_path = self.fixture(
            DECL + '<import namespace="urn:absent"/>' + END,
            md=metadata(), config=configuration("Пакет"))
        run = self.run_tool(bin_path)
        self.assert_failed(run)
        self.assertIn("не определены в конфигурации", run.stdout)


if __name__ == "__main__":
    unittest.main()
