#!/usr/bin/env python3
"""Focused checks for the partial Python meta-decompile port (Catalog/Document slice).

Run: python -B tools/tests/meta-decompile-python-regression.py
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SUPPORTED_TYPES = {
    "Catalog", "Document", "Enum", "Constant", "InformationRegister", "AccumulationRegister",
    "AccountingRegister", "CalculationRegister", "ChartOfAccounts",
    "ChartOfCharacteristicTypes", "ChartOfCalculationTypes", "ExchangePlan", "BusinessProcess",
    "Task", "Report", "DataProcessor", "DefinedType", "FunctionalOption", "DocumentJournal",
    "Sequence", "FilterCriterion", "DocumentNumerator", "SettingsStorage", "CommonModule",
    "EventSubscription", "CommonForm", "CommonAttribute", "SessionParameter",
    "FunctionalOptionsParameter", "WSReference", "CommonPicture", "CommonTemplate",
    "CommandGroup", "CommonCommand", "ScheduledJob", "WebService", "HTTPService",
    "ExternalDataSource",
}
TOOL = ROOT / "content/skills/1c-metadata-manage/tools/1c-meta-decompile/scripts/meta-decompile.py"
MD = "http://v8.1c.ru/8.3/MDClasses"
V8 = "http://v8.1c.ru/8.1/data/core"
XR = "http://v8.1c.ru/8.3/xcf/readable"
APP = "http://v8.1c.ru/8.2/managed-application/core"


def catalog_xml():
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" xmlns:xr="{XR}" version="2.17">
\t<Catalog uuid="11111111-1111-1111-1111-111111111111">
\t\t<Properties>
\t\t\t<Name>Товары</Name>
\t\t\t<Synonym><v8:item><v8:lang>ru</v8:lang><v8:content>Товары</v8:content></v8:item></Synonym>
\t\t\t<Comment/>
\t\t\t<Hierarchical>true</Hierarchical>
\t\t\t<CodeLength>12</CodeLength>
\t\t\t<DescriptionLength>25</DescriptionLength>
\t\t</Properties>
\t\t<ChildObjects>
\t\t\t<Attribute uuid="22222222-2222-2222-2222-222222222222"><Properties>
\t\t\t\t<Name>Артикул</Name>
\t\t\t\t<Synonym><v8:item><v8:lang>ru</v8:lang><v8:content>Артикул</v8:content></v8:item></Synonym>
\t\t\t\t<Type><v8:Type>xs:string</v8:Type><v8:StringQualifiers><v8:Length>10</v8:Length><v8:AllowedLength>Variable</v8:AllowedLength></v8:StringQualifiers></Type>
\t\t\t\t<FillChecking>ShowError</FillChecking>
\t\t\t</Properties></Attribute>
\t\t\t<TabularSection uuid="33333333-3333-3333-3333-333333333333"><Properties><Name>Строки</Name>
\t\t\t\t<StandardAttributes><xr:StandardAttribute name="LineNumber"><xr:FillChecking>DontCheck</xr:FillChecking></xr:StandardAttribute></StandardAttributes></Properties>
\t\t\t\t<ChildObjects><Attribute uuid="44444444-4444-4444-4444-444444444444"><Properties>
\t\t\t\t\t<Name>Количество</Name><Type><v8:Type>xs:decimal</v8:Type><v8:NumberQualifiers><v8:Digits>15</v8:Digits><v8:FractionDigits>3</v8:FractionDigits><v8:AllowedSign>Any</v8:AllowedSign></v8:NumberQualifiers></Type>
\t\t\t\t</Properties></Attribute></ChildObjects>
\t\t\t</TabularSection>
\t\t</ChildObjects>
\t</Catalog>
</MetaDataObject>'''


def document_xml():
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" version="2.17">
\t<Document uuid="55555555-5555-5555-5555-555555555555">
\t\t<Properties><Name>Заказ</Name><NumberLength>7</NumberLength><Posting>Deny</Posting></Properties>
\t\t<ChildObjects/>
\t</Document>
</MetaDataObject>'''


def enum_xml():
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" version="2.17">
\t<Enum uuid="88888888-8888-8888-8888-888888888888">
\t\t<Properties><Name>Статусы</Name><QuickChoice>false</QuickChoice><CodeLength>5</CodeLength></Properties>
\t\t<ChildObjects>
\t\t\t<EnumValue uuid="99999999-9999-9999-9999-999999999999"><Properties><Name>Новый</Name>
\t\t\t\t<Synonym><v8:item><v8:lang>ru</v8:lang><v8:content>Новый заказ</v8:content></v8:item></Synonym>
\t\t\t</Properties></EnumValue>
\t\t\t<EnumValue uuid="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"><Properties><Name>Закрыт</Name></Properties></EnumValue>
\t\t</ChildObjects>
\t</Enum>
</MetaDataObject>'''


def ir_xml():
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" version="2.17">
\t<InformationRegister uuid="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb">
\t\t<Properties><Name>Курсы</Name><InformationRegisterPeriodicity>Day</InformationRegisterPeriodicity>
\t\t\t<WriteMode>RecorderSubordinate</WriteMode></Properties>
\t\t<ChildObjects>
\t\t\t<Dimension uuid="cccccccc-cccc-cccc-cccc-cccccccccccc"><Properties><Name>Валюта</Name>
\t\t\t\t<Type><v8:Type>cfg:CatalogRef.Валюты</v8:Type></Type>
\t\t\t\t<Master>true</Master></Properties></Dimension>
\t\t\t<Resource uuid="dddddddd-dddd-dddd-dddd-dddddddddddd"><Properties><Name>Курс</Name>
\t\t\t\t<Type><v8:Type>xs:decimal</v8:Type><v8:NumberQualifiers><v8:Digits>10</v8:Digits>
\t\t\t\t<v8:FractionDigits>4</v8:FractionDigits><v8:AllowedSign>Nonnegative</v8:AllowedSign></v8:NumberQualifiers></Type>
\t\t\t</Properties></Resource>
\t\t</ChildObjects>
\t</InformationRegister>
</MetaDataObject>'''


def acc_reg_xml():
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" version="2.17">
\t<AccumulationRegister uuid="eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee">
\t\t<Properties><Name>Остатки</Name><RegisterType>Turnovers</RegisterType>
\t\t\t<EnableTotalsSplitting>false</EnableTotalsSplitting></Properties>
\t\t<ChildObjects/>
\t</AccumulationRegister>
</MetaDataObject>'''


def constant_xml():
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" version="2.17">
\t<Constant uuid="ffffffff-ffff-ffff-ffff-ffffffffffff">
\t\t<Properties><Name>ВалютаУчета</Name>
\t\t\t<Type><v8:Type>cfg:CatalogRef.Валюты</v8:Type></Type></Properties>
\t\t<ChildObjects/>
\t</Constant>
</MetaDataObject>'''


PROPERTY_MATRIX = {
    "Catalog": [
        ("Hierarchical", "false", "true", "hierarchical", True),
        ("HierarchyType", "HierarchyFoldersAndItems", "HierarchyOfItems", "hierarchyType", "HierarchyOfItems"),
        ("LimitLevelCount", "false", "true", "limitLevelCount", True),
        ("LevelCount", "2", "4", "levelCount", 4),
        ("FoldersOnTop", "true", "false", "foldersOnTop", False),
        ("SubordinationUse", "ToItems", "ToFolders", "subordinationUse", "ToFolders"),
        ("CodeLength", "9", "12", "codeLength", 12),
        ("DescriptionLength", "25", "40", "descriptionLength", 40),
        ("CodeType", "String", "Number", "codeType", "Number"),
        ("CodeAllowedLength", "Variable", "Fixed", "codeAllowedLength", "Fixed"),
        ("Autonumbering", "true", "false", "autonumbering", False),
        ("CheckUnique", "false", "true", "checkUnique", True),
        ("QuickChoice", "false", "true", "quickChoice", True),
        ("ChoiceMode", "BothWays", "QuickChoice", "choiceMode", "QuickChoice"),
        ("DefaultPresentation", "AsDescription", "AsCode", "defaultPresentation", "AsCode"),
        ("DataLockControlMode", "Managed", "Automatic", "dataLockControlMode", "Automatic"),
        ("FullTextSearch", "Use", "DontUse", "fullTextSearch", "DontUse"),
        ("UseStandardCommands", "true", "false", "useStandardCommands", False),
        ("CreateOnInput", "Use", "DontUse", "createOnInput", "DontUse"),
        ("EditType", "InDialog", "InList", "editType", "InList"),
        ("IncludeHelpInContents", "false", "true", "includeHelpInContents", True),
        ("ChoiceHistoryOnInput", "Auto", "DontUse", "choiceHistoryOnInput", "DontUse"),
        ("PredefinedDataUpdate", "Auto", "DontAutoUpdate", "predefinedDataUpdate", "DontAutoUpdate"),
        ("SearchStringModeOnInputByString", "Begin", "AnyPart", "searchStringModeOnInputByString", "AnyPart"),
        ("FullTextSearchOnInputByString", "DontUse", "Use", "fullTextSearchOnInputByString", "Use"),
    ],
    "Document": [
        ("NumberType", "String", "Number", "numberType", "Number"),
        ("NumberLength", "11", "7", "numberLength", 7),
        ("NumberAllowedLength", "Variable", "Fixed", "numberAllowedLength", "Fixed"),
        ("NumberPeriodicity", "Year", "Month", "numberPeriodicity", "Month"),
        ("CheckUnique", "true", "false", "checkUnique", False),
        ("Autonumbering", "true", "false", "autonumbering", False),
        ("Posting", "Allow", "Deny", "posting", "Deny"),
        ("RealTimePosting", "Deny", "Allow", "realTimePosting", "Allow"),
        ("RegisterRecordsDeletion", "AutoDelete", "AutoDeleteOnUnpost", "registerRecordsDeletion", "AutoDeleteOnUnpost"),
        ("RegisterRecordsWritingOnPost", "WriteSelected", "WriteModified", "registerRecordsWritingOnPost", "WriteModified"),
        ("SequenceFilling", "AutoFill", "AutoFillOff", "sequenceFilling", "AutoFillOff"),
        ("PostInPrivilegedMode", "true", "false", "postInPrivilegedMode", False),
        ("UnpostInPrivilegedMode", "true", "false", "unpostInPrivilegedMode", False),
    ],
    "Enum": [
        ("CodeLength", "9", "5", "codeLength", 5),
        ("CodeType", "String", "Number", "codeType", "Number"),
        ("QuickChoice", "true", "false", "quickChoice", False),
        ("UseStandardCommands", "false", "true", "useStandardCommands", True),
        ("CreateOnInput", "DontUse", "Use", "createOnInput", "Use"),
    ],
    "InformationRegister": [
        ("InformationRegisterPeriodicity", "Nonperiodical", "Day", "periodicity", "Day"),
        ("WriteMode", "Independent", "RecorderSubordinate", "writeMode", "RecorderSubordinate"),
        ("MainFilterOnPeriod", "false", "true", "mainFilterOnPeriod", True),
        ("EnableTotalsSliceFirst", "false", "true", "enableTotalsSliceFirst", True),
        ("EnableTotalsSliceLast", "false", "true", "enableTotalsSliceLast", True),
        ("DataHistory", "DontUse", "Use", "dataHistory", "Use"),
        ("UpdateDataHistoryImmediatelyAfterWrite", "false", "true", "updateDataHistoryImmediatelyAfterWrite", True),
        ("ExecuteAfterWriteDataHistoryVersionProcessing", "false", "true", "executeAfterWriteDataHistoryVersionProcessing", True),
    ],
    "AccumulationRegister": [
        ("RegisterType", "Balance", "Turnovers", "registerType", "Turnovers"),
        ("EnableTotalsSplitting", "true", "false", "enableTotalsSplitting", False),
    ],
    "AccountingRegister": [
        ("Correspondence", "false", "true", "correspondence", True),
        ("PeriodAdjustmentLength", "0", "3", "periodAdjustmentLength", 3),
        ("EnableTotalsSplitting", "true", "false", "enableTotalsSplitting", False),
    ],
    "CalculationRegister": [
        ("Periodicity", "Month", "Year", "periodicity", "Year"),
        ("ActionPeriod", "false", "true", "actionPeriod", True),
        ("BasePeriod", "false", "true", "basePeriod", True),
    ],
    "ChartOfAccounts": [
        ("MaxExtDimensionCount", "0", "3", "maxExtDimensionCount", 3),
        ("AutoOrderByCode", "true", "false", "autoOrderByCode", False),
        ("OrderLength", "9", "5", "orderLength", 5),
        ("DefaultPresentation", "AsCode", "AsDescription", "defaultPresentation", "AsDescription"),
        ("CodeSeries", "WholeChartOfAccounts", "WholeCatalog", "codeSeries", "WholeCatalog"),
    ],
    "ChartOfCharacteristicTypes": [
        ("CharacteristicExtValues", "", "Catalog.Значения", "characteristicExtValues", "Catalog.Значения"),
        ("CodeSeries", "WholeCharacteristicKind", "WholeCatalog", "codeSeries", "WholeCatalog"),
    ],
    "ChartOfCalculationTypes": [
        ("DependenceOnCalculationTypes", "DontUse", "OnActionPeriod", "dependenceOnCalculationTypes", "OnActionPeriod"),
        ("ActionPeriodUse", "false", "true", "actionPeriodUse", True),
    ],
    "ExchangePlan": [
        ("DistributedInfoBase", "false", "true", "distributedInfoBase", True),
        ("IncludeConfigurationExtensions", "false", "true", "includeConfigurationExtensions", True),
    ],
    "BusinessProcess": [
        ("NumberType", "String", "Number", "numberType", "Number"),
        ("NumberLength", "11", "9", "numberLength", 9),
        ("NumberPeriodicity", "Nonperiodical", "Year", "numberPeriodicity", "Year"),
        # CheckUnique defaults to true on a BusinessProcess, while the shared block's
        # default is false — the canonical emitter therefore always writes
        # checkUnique:true here (PS artifact, reproduced faithfully), so the
        # default-omitted direction is not asserted for this key.
        ("Autonumbering", "true", "false", "autonumbering", False),
        ("CreateTaskInPrivilegedMode", "true", "false", "createTaskInPrivilegedMode", False),
    ],
    "Task": [
        ("NumberLength", "14", "9", "numberLength", 9),
        ("TaskNumberAutoPrefix", "BusinessProcessNumber", "DontUse", "taskNumberAutoPrefix", "DontUse"),
        ("DefaultPresentation", "AsDescription", "AsNumber", "defaultPresentation", "AsNumber"),
    ],
}

TYPE_DIRS = {
    "Catalog": "Catalogs", "Document": "Documents", "Enum": "Enums", "Constant": "Constants",
    "InformationRegister": "InformationRegisters", "AccumulationRegister": "AccumulationRegisters",
    "AccountingRegister": "AccountingRegisters", "CalculationRegister": "CalculationRegisters",
    "ChartOfAccounts": "ChartsOfAccounts",
    "ChartOfCharacteristicTypes": "ChartsOfCharacteristicTypes",
    "ChartOfCalculationTypes": "ChartsOfCalculationTypes",
    "ExchangePlan": "ExchangePlans", "BusinessProcess": "BusinessProcesses", "Task": "Tasks",
    "Report": "Reports", "DataProcessor": "DataProcessors", "DefinedType": "DefinedTypes",
    "FunctionalOption": "FunctionalOptions", "DocumentJournal": "DocumentJournals",
    "Sequence": "Sequences", "FilterCriterion": "FilterCriteria",
    "DocumentNumerator": "DocumentNumerators", "SettingsStorage": "SettingsStorages",
    "CommonModule": "CommonModules", "EventSubscription": "EventSubscriptions",
    "CommonForm": "CommonForms", "CommonAttribute": "CommonAttributes",
    "SessionParameter": "SessionParameters",
    "FunctionalOptionsParameter": "FunctionalOptionsParameters",
    "WSReference": "WSReferences", "CommonPicture": "CommonPictures",
    "CommonTemplate": "CommonTemplates", "CommandGroup": "CommandGroups",
    "CommonCommand": "CommonCommands", "ScheduledJob": "ScheduledJobs",
    "WebService": "WebServices", "HTTPService": "HTTPServices",
    "ExternalDataSource": "ExternalDataSources",
    "Sequence": "Sequences",
    "ExchangePlan": "ExchangePlans",
}

INT_KEYS = {"levelCount", "codeLength", "descriptionLength", "numberLength",
            "periodAdjustmentLength", "maxExtDimensionCount", "orderLength"}
BOOL_KEYS = {"hierarchical", "limitLevelCount", "foldersOnTop", "autonumbering", "checkUnique",
             "quickChoice", "useStandardCommands", "includeHelpInContents", "postInPrivilegedMode",
             "unpostInPrivilegedMode", "mainFilterOnPeriod", "enableTotalsSliceFirst",
             "enableTotalsSliceLast", "updateDataHistoryImmediatelyAfterWrite",
             "executeAfterWriteDataHistoryVersionProcessing", "enableTotalsSplitting",
             "correspondence", "actionPeriod", "basePeriod", "autoOrderByCode",
             "dependenceOnCalculationTypes", "actionPeriodUse", "distributedInfoBase",
             "includeConfigurationExtensions", "createTaskInPrivilegedMode"}

class MetaDecompilePartial(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="meta-decompile-")
        self.root = Path(self._tmp.name)
        self._out = tempfile.TemporaryDirectory(prefix="meta-decompile-out-")
        self.outside = Path(self._out.name)
        (self.root / "Configuration.xml").write_text(
            f'<MetaDataObject xmlns="{MD}"><Configuration uuid="77777777-7777-7777-7777-777777777777">'
            '<Properties><Name>Т</Name></Properties><ChildObjects/></Configuration></MetaDataObject>',
            encoding="utf-8")
        self.cat = self.root / "Catalogs" / "Товары.xml"
        self.cat.parent.mkdir(parents=True)
        self.cat.write_text(catalog_xml(), encoding="utf-8")
        self.doc = self.root / "Documents" / "Заказ.xml"
        self.doc.parent.mkdir(parents=True)
        self.doc.write_text(document_xml(), encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()
        self._out.cleanup()

    def run_tool(self, *args):
        return subprocess.run([sys.executable, "-B", str(TOOL), *[str(a) for a in args]],
                              cwd=str(self.root), capture_output=True, text=True,
                              encoding="utf-8", errors="replace")

    def test_catalog_slice_json(self):
        run = self.run_tool("-ObjectPath", self.cat)
        self.assertEqual(0, run.returncode, run.stderr)
        dsl = json.loads(run.stdout)
        self.assertEqual("Catalog", dsl["type"])
        self.assertEqual("Товары", dsl["name"])
        self.assertTrue(dsl["hierarchical"])
        self.assertEqual(12, dsl["codeLength"])
        self.assertNotIn("descriptionLength", dsl)  # 25 is the default
        self.assertEqual(["Артикул: String | req"], dsl["attributes"])
        # Canonical map shape: name -> column list (no per-section customization here).
        self.assertEqual(["Количество: Number(15,3)"], dsl["tabularSections"]["Строки"])

    def test_document_slice_json(self):
        run = self.run_tool("-ObjectPath", self.doc)
        self.assertEqual(0, run.returncode, run.stderr)
        dsl = json.loads(run.stdout)
        self.assertEqual(7, dsl["numberLength"])
        self.assertEqual("Deny", dsl["posting"])
        self.assertNotIn("checkUnique", dsl)  # true is the Document default

    def test_exit_codes_and_unsupported_refusal(self):
        missing = self.run_tool("-ObjectPath", self.root / "nope.xml")
        self.assertEqual(2, missing.returncode)
        self.assertIn("файл не найден", missing.stderr)

        bad = self.root / "bad.xml"
        bad.write_text("<x/>", encoding="utf-8")
        self.assertEqual(3, self.run_tool("-ObjectPath", bad).returncode)

        unsupported = self.root / "Bot.xml"
        unsupported.write_text(
            f'<MetaDataObject xmlns="{MD}"><Bot uuid="66666666-6666-6666-6666-666666666666">'
            '<Properties><Name>Б</Name></Properties><ChildObjects/></Bot></MetaDataObject>',
            encoding="utf-8")
        run = self.run_tool("-ObjectPath", unsupported)
        self.assertEqual(3, run.returncode)
        self.assertIn("пока не поддержан", run.stderr)
        self.assertEqual("", run.stdout)

    def test_suppressed_tabular_standard_attributes_marker(self):
        path = self.root / "Catalogs" / "БезБлока.xml"
        path.write_text(
            f'<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" version="2.17">'
            '<Catalog uuid="abababab-abab-abab-abab-abababababab"><Properties><Name>БезБлока</Name></Properties>'
            '<ChildObjects><TabularSection uuid="bcbcbcbc-bcbc-bcbc-bcbc-bcbcbcbcbcbc">'
            '<Properties><Name>ТЧ</Name></Properties><ChildObjects/></TabularSection>'
            '</ChildObjects></Catalog></MetaDataObject>', encoding="utf-8")
        run = self.run_tool("-ObjectPath", path)
        self.assertEqual(0, run.returncode, run.stderr)
        dsl = json.loads(run.stdout)
        self.assertEqual({"lineNumber": "", "attributes": []}, dsl["tabularSections"]["ТЧ"])

    def test_eds_source_tables_fields_functions(self):
        source = self.root / "ExternalDataSources" / "Ист.xml"
        source.parent.mkdir(parents=True)
        source.write_text(
            f'<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" xmlns:xr="{XR}" version="2.17">'
            '<ExternalDataSource uuid="23232323-2323-2323-2323-232323232323"><Properties>'
            '<Name>Ист</Name><DataLockControlMode>Managed</DataLockControlMode></Properties>'
            '<ChildObjects><Table>Таблица</Table>'
            '<Function uuid="24242424-2424-2424-2424-242424242424"><Properties>'
            '<Name>Простая</Name><ReturnValue>true</ReturnValue>'
            '<Type><v8:Type>xs:string</v8:Type><v8:StringQualifiers><v8:Length>10</v8:Length>'
            '<v8:AllowedLength>Variable</v8:AllowedLength></v8:StringQualifiers></Type>'
            '<ExpressionInDataSource>SELECT 1</ExpressionInDataSource></Properties></Function>'
            '<Function uuid="25252525-2525-2525-2525-252525252525"><Properties>'
            '<Name>Сложная</Name><ReturnValue>false</ReturnValue>'
            '<Comment>без значения</Comment>'
            '<ExpressionInDataSource>SELECT 2</ExpressionInDataSource></Properties></Function>'
            '</ChildObjects></ExternalDataSource></MetaDataObject>', encoding="utf-8")
        table = source.parent / "Ист" / "Tables" / "Таблица.xml"
        table.parent.mkdir(parents=True)
        table.write_text(
            f'<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" xmlns:xr="{XR}" version="2.17">'
            '<Table uuid="26262626-2626-2626-2626-262626262626"><Properties>'
            '<Name>Таблица</Name><NameInDataSource>tbl</NameInDataSource>'
            '<TableDataType>ObjectData</TableDataType>'
            '<KeyFields><xr:Field>ExternalDataSource.Ист.Table.Таблица.Field.Код</xr:Field></KeyFields>'
            '<PresentationField>ExternalDataSource.Ист.Table.Таблица.Field.Наименование</PresentationField>'
            '<InputByString><xr:Field>ExternalDataSource.Ист.Table.Таблица.Field.Наименование</xr:Field></InputByString>'
            '<ReadOnly>true</ReadOnly></Properties><ChildObjects>'
            '<Field uuid="27272727-2727-2727-2727-272727272727"><Properties><Name>Код</Name>'
            '<Type><v8:Type>xs:string</v8:Type><v8:StringQualifiers><v8:Length>10</v8:Length>'
            '<v8:AllowedLength>Variable</v8:AllowedLength></v8:StringQualifiers></Type>'
            '<NameInDataSource>code</NameInDataSource><ReadOnly>true</ReadOnly>'
            '</Properties></Field>'
            '</ChildObjects></Table></MetaDataObject>', encoding="utf-8")

        run = self.run_tool("-ObjectPath", source)
        self.assertEqual(0, run.returncode, run.stderr)
        dsl = json.loads(run.stdout)
        self.assertEqual("Managed", dsl["dataLockControlMode"])
        self.assertIn("Таблица", dsl["tables"])
        table_dsl = dsl["tables"]["Таблица"]
        self.assertEqual("tbl", table_dsl["nameInDataSource"])
        self.assertEqual("ObjectData", table_dsl["tableDataType"])
        self.assertEqual(["Код"], table_dsl["keyFields"])
        self.assertEqual("Наименование", table_dsl["presentationField"])
        self.assertNotIn("inputByString", table_dsl, "auto inputByString was emitted")
        self.assertTrue(table_dsl["readOnly"])
        field = table_dsl["fields"][0]
        # Canonical Attr-ToDsl emits BOTH the shorthand flag and the explicit key.
        self.assertEqual({"name": "Код", "type": "String", "nameInDataSource": "code",
                          "readOnly": True, "flags": ["readonly"]}, field)
        # Short function form keeps only the expression; a procedure keeps returnValue:false.
        self.assertEqual("SELECT 1", dsl["functions"]["Простая"])
        self.assertEqual({"expression": "SELECT 2", "returnValue": False, "comment": "без значения"},
                         dsl["functions"]["Сложная"])

        # A missing table file is a hard error before any output is produced.
        (table).unlink()
        run = self.run_tool("-ObjectPath", source)
        self.assertEqual(2, run.returncode)
        self.assertIn("файл таблицы не найден", run.stderr)
        self.assertEqual("", run.stdout)

    def test_attr_extra_keys_are_ps_derived(self):
        """Attr-ToDsl extras: every key is cross-checked against the canonical .ps1
        (the tag/key pair appears there) and then verified in both directions —
        the platform default is omitted, a non-default value is emitted."""
        ps_text = (ROOT / "content/skills/1c-metadata-manage/tools/1c-meta-decompile"
                   "/scripts/meta-decompile.ps1").read_text(encoding="utf-8-sig")
        # (tag, canonical dsl key, default XML, non-default XML and expected value)
        cases = [
            ("FillChecking", "fillChecking", "DontCheck", "ShowWarning", "ShowWarning"),
            ("FullTextSearch", "fullTextSearch", "Use", "DontUse", "DontUse"),
            ("CreateOnInput", "createOnInput", "Auto", "Use", "Use"),
            ("QuickChoice", "quickChoice", "Auto", "Use", "Use"),
            ("DataHistory", "dataHistory", "Use", "DontUse", "DontUse"),
            ("Use", "use", "ForItem", "ForFolder", "ForFolder"),
            ("ChoiceHistoryOnInput", "choiceHistoryOnInput", "Auto", "DontUse", "DontUse"),
            ("ChoiceFoldersAndItems", "choiceFoldersAndItems", "Items", "Folders", "Folders"),
            ("TypeReductionMode", "typeReductionMode", "TransformValues", "Deny", "Deny"),
        ]
        for tag, key, default_xml, other_xml, expected in cases:
            self.assertIn(f"'{tag}'", ps_text, f"{tag} is not mentioned in the canonical .ps1")
            self.assertIn(f"'{key}'", ps_text, f"{key} is not mentioned in the canonical .ps1")
            dsl = self.decompile_attr(tag, default_xml)
            self.assertNotIn(key, dsl, f"attr {tag}: default {default_xml!r} emitted")
            dsl = self.decompile_attr(tag, other_xml)
            self.assertEqual(expected, dsl.get(key), f"attr {tag}: {dsl}")
        # Boolean extras: only true is captured.
        for tag, key in (("FillFromFillingValue", "fillFromFillingValue"),
                         ("PasswordMode", "passwordMode"),
                         ("Master", "master"),
                         ("MainFilter", "mainFilter"),
                         ("DenyIncompleteValues", "denyIncompleteValues"),
                         ("BaseDimension", "baseDimension"),
                         ("Balance", "balance")):
            self.assertIn(f"'{tag}'", ps_text)
            self.assertNotIn(key, self.decompile_attr(tag, "false"))
            self.assertTrue(self.decompile_attr(tag, "true").get(key), f"attr {tag} not captured")
        # useInTotals is captured only at false; string extras only when non-empty.
        self.assertNotIn("useInTotals", self.decompile_attr("UseInTotals", "true"))
        self.assertFalse(self.decompile_attr("UseInTotals", "false")["useInTotals"])
        self.assertNotIn("mask", self.decompile_attr("Mask", ""))

    def decompile_attr(self, tag, value):
        path = self.root / "Catalogs" / f"А{tag}.xml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f'<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" xmlns:xr="{XR}" version="2.17">'
            f'<Catalog uuid="45454545-4545-4545-4545-454545454545"><Properties><Name>А{tag}</Name>'
            f'</Properties><ChildObjects><Attribute uuid="46464646-4646-4646-4646-464646464646">'
            f'<Properties><Name>Поле</Name><Type><v8:Type>xs:string</v8:Type></Type>'
            f'<{tag}>{value}</{tag}></Properties></Attribute></ChildObjects></Catalog></MetaDataObject>',
            encoding="utf-8")
        run = self.run_tool("-ObjectPath", path)
        self.assertEqual(0, run.returncode, f"{tag}: {run.stderr}")
        dsl = json.loads(run.stdout)
        attr = dsl["attributes"][0]
        return attr if isinstance(attr, dict) else {}

    def test_predefined_nested_content_columns_sequence_and_audit(self):
        # Predefined: a folder with exactly one child must keep that child (the classic
        # PS unrolling bug) and flat items stay compact strings.
        cat = self.root / "Catalogs" / "Предопр.xml"
        cat.parent.mkdir(parents=True, exist_ok=True)
        cat.write_text(
            f'<MetaDataObject xmlns="{MD}" version="2.17"><Catalog uuid="51515151-5151-5151-5151-515151515151">'
            '<Properties><Name>Предопр</Name></Properties><ChildObjects/></Catalog></MetaDataObject>',
            encoding="utf-8")
        predef = self.root / "Catalogs" / "Предопр" / "Ext" / "Predefined.xml"
        predef.parent.mkdir(parents=True)
        predef.write_text(
            '<PredefinedData xmlns="http://v8.1c.ru/8.3/xcf/predef"><Item id="1">'
            '<Name>Группа</Name><IsFolder>true</IsFolder><ChildItems><Item id="2">'
            '<Name>Один</Name><Code>001</Code></Item></ChildItems></Item>'
            '<Item id="3"><Name>Плоский</Name><Code>7</Code></Item></PredefinedData>', encoding="utf-8")
        run = self.run_tool("-ObjectPath", cat)
        self.assertEqual(0, run.returncode, run.stderr)
        dsl = json.loads(run.stdout)
        folder = dsl["predefined"][0]
        self.assertTrue(folder["isFolder"])
        # No <Description> -> the canonical compact form carries an explicit [] .
        self.assertEqual(["(001) Один []"], folder["childItems"])
        self.assertEqual("(7) Плоский []", dsl["predefined"][1])

        # A broken auxiliary file is a refusal (exit 2), never a silently empty list.
        predef.write_text("<PredefinedData><Item>", encoding="utf-8")
        run = self.run_tool("-ObjectPath", cat)
        self.assertEqual(2, run.returncode)
        self.assertIn("не разобран", run.stderr)
        self.assertEqual("", run.stdout)

        # ExchangePlan content: AutoRecord=Allow gets the suffix.
        plan = self.root / "ExchangePlans" / "Обмен.xml"
        plan.parent.mkdir(parents=True)
        plan.write_text(
            f'<MetaDataObject xmlns="{MD}" version="2.17"><ExchangePlan uuid="52525252-5252-5252-5252-525252525252">'
            '<Properties><Name>Обмен</Name></Properties><ChildObjects/></ExchangePlan></MetaDataObject>',
            encoding="utf-8")
        content = self.root / "ExchangePlans" / "Обмен" / "Ext" / "Content.xml"
        content.parent.mkdir(parents=True)
        content.write_text(
            '<ExchangePlanContent xmlns="http://v8.1c.ru/8.3/xcf/extrnprops"><Item>'
            '<Metadata>Catalog.А</Metadata><AutoRecord>Allow</AutoRecord></Item>'
            '<Item><Metadata>Catalog.Б</Metadata></Item></ExchangePlanContent>', encoding="utf-8")
        run = self.run_tool("-ObjectPath", plan)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual(["Catalog.А: autoRecord", "Catalog.Б"],
                         json.loads(run.stdout)["content"])

        # DocumentJournal columns and Sequence dimension maps.
        journal = self.root / "DocumentJournals" / "Журнал.xml"
        journal.parent.mkdir(parents=True)
        journal.write_text(
            f'<MetaDataObject xmlns="{MD}" xmlns:xr="{XR}" version="2.17">'
            '<DocumentJournal uuid="53535353-5353-5353-5353-535353535353"><Properties>'
            '<Name>Журнал</Name></Properties><ChildObjects><Column uuid="54545454-5454-5454-5454-545454545454">'
            '<Properties><Name>Колонка</Name><Indexing>Index</Indexing><References>'
            '<xr:Item>Document.Д.Атрибут</xr:Item></References></Properties></Column>'
            '</ChildObjects></DocumentJournal></MetaDataObject>', encoding="utf-8")
        run = self.run_tool("-ObjectPath", journal)
        self.assertEqual(0, run.returncode, run.stderr)
        column = json.loads(run.stdout)["columns"][0]
        self.assertEqual({"name": "Колонка", "indexing": "Index",
                          "references": ["Document.Д.Атрибут"]}, column)

        sequence = self.root / "Sequences" / "Последовательность.xml"
        sequence.parent.mkdir(parents=True)
        sequence.write_text(
            f'<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" xmlns:xr="{XR}" version="2.17">'
            '<Sequence uuid="55555555-5555-5555-5555-555555555555"><Properties>'
            '<Name>Последовательность</Name></Properties><ChildObjects>'
            '<Dimension uuid="56565656-5656-5656-5656-565656565656"><Properties><Name>Измерение</Name>'
            '<Type><v8:Type>cfg:CatalogRef.А</v8:Type></Type>'
            '<DocumentMap><xr:Item>Document.Д.Атрибут</xr:Item></DocumentMap>'
            '<RegisterRecordsMap><xr:Item>AccumulationRegister.Р.Ресурс</xr:Item></RegisterRecordsMap>'
            '</Properties></Dimension></ChildObjects></Sequence></MetaDataObject>', encoding="utf-8")
        run = self.run_tool("-ObjectPath", sequence)
        self.assertEqual(0, run.returncode, run.stderr)
        dim = json.loads(run.stdout)["dimensions"][0]
        self.assertEqual("CatalogRef.А", dim["type"])
        self.assertEqual(["Document.Д.Атрибут"], dim["documentMap"])
        self.assertEqual(["AccumulationRegister.Р.Ресурс"], dim["registerRecordsMap"])

    def test_canonical_branch_audit_all_38_types(self):
        """Every canonical type must either decompile or be refused explicitly — no
        type may fall through to a silently empty draft."""
        ps_text = (ROOT / "content/skills/1c-metadata-manage/tools/1c-meta-decompile"
                   "/scripts/meta-decompile.ps1").read_text(encoding="utf-8-sig")
        m = re.search(r"\$objType -notin @\(([^)]*)\)", ps_text)
        canonical = re.findall(r"'([^']+)'", m.group(1))
        self.assertEqual(38, len(canonical), "canonical type list changed")
        self.assertEqual(set(canonical), SUPPORTED_TYPES, "SUPPORTED drifted from the canon")
        # The canonical decompiler does NOT read BSL module bodies: `.bsl` occurs only in
        # comments marking modules as out of scope, so their omission is equivalent, not a
        # phantom gap. Fail if canonical starts loading/writing a module file.
        self.assertNotRegex(ps_text, r"(?:Join-Path|Get-Content|ReadAllText|WriteAllText)[^\n]*\.bsl",
                            "canonical started touching module files; the port must follow")
        for obj_type in canonical:
            path = self.root / TYPE_DIRS[obj_type] / f"Аудит.xml"
            path.parent.mkdir(parents=True, exist_ok=True)
            if obj_type == "ExternalDataSource":
                path.write_text(
                    f'<MetaDataObject xmlns="{MD}" version="2.17"><ExternalDataSource '
                    'uuid="57575757-5757-5757-5757-575757575757"><Properties><Name>Аудит</Name>'
                    '</Properties><ChildObjects/></ExternalDataSource></MetaDataObject>',
                    encoding="utf-8")
            else:
                path.write_text(
                    f'<MetaDataObject xmlns="{MD}" version="2.17"><{obj_type} '
                    'uuid="57575757-5757-5757-5757-575757575757"><Properties><Name>Аудит</Name>'
                    f'</Properties><ChildObjects/></{obj_type}></MetaDataObject>', encoding="utf-8")
            run = self.run_tool("-ObjectPath", path)
            self.assertEqual(0, run.returncode, f"{obj_type}: {run.stderr}")
            dsl = json.loads(run.stdout)
            self.assertEqual(obj_type, dsl["type"])
            # No invented keys: a bare object yields only type/name (plus the canonical
            # shared-block artifacts already covered by the matrix tests).
            # `standardAttributes` is canonical here: the opt-out marker for a
            # register-like type without the block, or the block trigger for a
            # conditional type. `valueType`/`descriptionLength` are shared-block
            # artifacts covered by the matrix tests.
            self.assertTrue(set(dsl).issubset({"type", "name", "valueType", "descriptionLength",
                                               "standardAttributes"}),
                            f"{obj_type}: unexpected keys {sorted(dsl)}")

    def test_standard_attributes_profiles_optout_and_url_templates(self):
        # A conditional type WITHOUT deviations still emits the (empty) trigger map.
        plain = self.root / "Catalogs" / "БезОткл.xml"
        plain.parent.mkdir(parents=True, exist_ok=True)
        plain.write_text(
            f'<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" xmlns:xr="{XR}" version="2.17">'
            '<Catalog uuid="61616161-6161-6161-6161-616161616161"><Properties><Name>БезОткл</Name>'
            '</Properties><ChildObjects/></Catalog></MetaDataObject>', encoding="utf-8")
        # No <StandardAttributes> node at all: the canonical emitter adds no key.
        dsl = json.loads(self.run_tool("-ObjectPath", plain).stdout)
        self.assertNotIn("standardAttributes", dsl)
        # An EMPTY node on a conditional type is the block trigger -> empty map.
        plain.write_text(
            f'<MetaDataObject xmlns="{MD}" version="2.17"><Catalog '
            'uuid="61616161-6161-6161-6161-616161616161"><Properties><Name>БезОткл</Name>'
            '<StandardAttributes/></Properties><ChildObjects/></Catalog></MetaDataObject>',
            encoding="utf-8")
        dsl = json.loads(self.run_tool("-ObjectPath", plain).stdout)
        self.assertEqual({}, dsl["standardAttributes"])

        # A register without the block emits the documented opt-out marker.
        reg = self.root / "InformationRegisters" / "БезБлока.xml"
        reg.parent.mkdir(parents=True)
        reg.write_text(
            f'<MetaDataObject xmlns="{MD}" version="2.17"><InformationRegister '
            'uuid="62626262-6262-6262-6262-626262626262"><Properties><Name>БезБлока</Name>'
            '</Properties><ChildObjects/></InformationRegister></MetaDataObject>', encoding="utf-8")
        self.assertEqual("", json.loads(self.run_tool("-ObjectPath", reg).stdout)["standardAttributes"])

        # Deviations from the profile are captured; profile-equal attributes are not.
        noisy = self.root / "Catalogs" / "Откл.xml"
        noisy.write_text(
            f'<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" xmlns:xr="{XR}" version="2.17">'
            '<Catalog uuid="63636363-6363-6363-6363-636363636363"><Properties><Name>Откл</Name>'
            '<StandardAttributes>'
            '<xr:StandardAttribute name="Description"><xr:FillChecking>DontCheck</xr:FillChecking>'
            '</xr:StandardAttribute>'
            '<xr:StandardAttribute name="Owner"><xr:FillChecking>ShowError</xr:FillChecking>'
            '<xr:FillFromFillingValue>true</xr:FillFromFillingValue></xr:StandardAttribute>'
            '<xr:StandardAttribute name="ExchangeDate"><xr:FillChecking>ShowError</xr:FillChecking>'
            '</xr:StandardAttribute>'
            '</StandardAttributes></Properties><ChildObjects/></Catalog></MetaDataObject>',
            encoding="utf-8")
        dsl = json.loads(self.run_tool("-ObjectPath", noisy).stdout)
        self.assertEqual({"fillChecking": "DontCheck"}, dsl["standardAttributes"]["Description"],
                         "a deviation from the ShowError profile was not captured")
        self.assertNotIn("Owner", dsl["standardAttributes"],
                         "a profile-equal attribute was emitted")
        self.assertIn("ExchangeDate", dsl["standardAttributes"],
                      "an optional attribute outside the fixed list was dropped")

        # HTTPService: templates, methods and the handler-equals-NameMethod shorthand.
        service = self.root / "HTTPServices" / "Сервис.xml"
        service.parent.mkdir(parents=True)
        service.write_text(
            f'<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" version="2.17">'
            '<HTTPService uuid="64646464-6464-6464-6464-646464646464"><Properties><Name>Сервис</Name>'
            '</Properties><ChildObjects><URLTemplate uuid="65656565-6565-6565-6565-656565656565">'
            '<Properties><Name>Товары</Name><Template>/goods</Template></Properties><ChildObjects>'
            '<Method uuid="66666666-6666-6666-6666-666666666666"><Properties><Name>Список</Name>'
            '<HTTPMethod>POST</HTTPMethod><Handler>ТоварыСписок</Handler></Properties></Method>'
            '<Method uuid="67676767-6767-6767-6767-676767676767"><Properties><Name>Иной</Name>'
            '<Handler>Другой</Handler></Properties></Method>'
            '</ChildObjects></URLTemplate></ChildObjects></HTTPService></MetaDataObject>',
            encoding="utf-8")
        dsl = json.loads(self.run_tool("-ObjectPath", service).stdout)
        template = dsl["urlTemplates"]["Товары"]
        self.assertEqual("/goods", template["template"])
        self.assertEqual("POST", template["methods"]["Список"])
        self.assertEqual({"httpMethod": "GET", "handler": "Другой"}, template["methods"]["Иной"])

    def test_input_by_string_based_on_data_lock_fields_per_type(self):
        """Shared epilogue walks every canonical type: inputByString matches the
        Code/Description-derived default, basedOn and dataLockFields are captured when
        non-empty and omitted when empty."""
        for obj_type in ("Catalog", "Document", "ExchangePlan", "ChartOfCharacteristicTypes"):
            path = self.root / TYPE_DIRS[obj_type] / "Эпилог.xml"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                f'<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" xmlns:xr="{XR}" version="2.17">'
                f'<{obj_type} uuid="68686868-6868-6868-6868-686868686868"><Properties>'
                '<Name>Эпилог</Name><CodeLength>9</CodeLength><DescriptionLength>25</DescriptionLength>'
                '<InputByString>'
                '<xr:Field>Catalog.Эпилог.StandardAttribute.Description</xr:Field>'
                '<xr:Field>Catalog.Эпилог.StandardAttribute.Code</xr:Field>'
                '</InputByString>'
                '<BasedOn><xr:Item>Document.Основание</xr:Item></BasedOn>'
                '<DataLockFields><xr:Field>Catalog.Эпилог.Attribute.Поле</xr:Field></DataLockFields>'
                '</Properties><ChildObjects/></' + obj_type + '></MetaDataObject>', encoding="utf-8")
            probe = self.run_tool("-ObjectPath", path)
            self.assertEqual(0, probe.returncode, f"{obj_type}: {probe.stderr}")
            dsl = json.loads(probe.stdout)
            self.assertNotIn("inputByString", dsl,
                             f"{obj_type}: the derived default was emitted")
            self.assertEqual(["Document.Основание"], dsl["basedOn"], obj_type)
            self.assertEqual(["Attribute.Поле"], dsl["dataLockFields"], obj_type)

            # A non-default inputByString is captured in the short form.
            path.write_text(
                f'<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" xmlns:xr="{XR}" version="2.17">'
                f'<{obj_type} uuid="68686868-6868-6868-6868-686868686868"><Properties>'
                '<Name>Эпилог</Name><CodeLength>9</CodeLength><DescriptionLength>25</DescriptionLength>'
                '<InputByString><xr:Field>Catalog.Эпилог.StandardAttribute.Code</xr:Field>'
                '</InputByString></Properties><ChildObjects/></' + obj_type + '></MetaDataObject>',
                encoding="utf-8")
            probe = self.run_tool("-ObjectPath", path)
            self.assertEqual(0, probe.returncode, f"{obj_type}: {probe.stderr}")
            dsl = json.loads(probe.stdout)
            self.assertEqual(["StandardAttribute.Code"], dsl["inputByString"], obj_type)

    def test_final_canonical_key_audit(self):
        """Every DSL key the canonical .ps1 assigns is produced by the port, and the
        header carries the canonical upstream version."""
        ps_text = (ROOT / "content/skills/1c-metadata-manage/tools/1c-meta-decompile"
                   "/scripts/meta-decompile.ps1").read_text(encoding="utf-8-sig")
        py_text = (ROOT / "content/skills/1c-metadata-manage/tools/1c-meta-decompile"
                   "/scripts/meta-decompile.py").read_text(encoding="utf-8")
        keys = set(re.findall(r"\$dsl\[['\"]([A-Za-z][A-Za-z0-9]*)['\"]\]", ps_text))
        self.assertGreaterEqual(len(keys), 70, f"canonical key extraction broke: {len(keys)}")
        missing = sorted(k for k in keys
                         if f'"{k}"' not in py_text and f"'{k}'" not in py_text)
        self.assertEqual([], missing, f"canonical DSL keys not produced by the port: {missing}")
        extras = set(re.findall(r"\$extra\[['\"]([A-Za-z][A-Za-z0-9]*)['\"]\]", ps_text))
        missing_extras = sorted(k for k in extras
                                if f'"{k}"' not in py_text and f"'{k}'" not in py_text)
        self.assertEqual([], missing_extras, f"attr extras not produced: {missing_extras}")
        # Header: canonical upstream version, no stale partial clause.
        version = re.search(r"# meta-decompile (v[\d.]+)", ps_text).group(1)
        self.assertIn(f"meta-decompile {version}", py_text)
        self.assertNotIn("PARTIAL", py_text)
        self.assertNotIn("not in this slice yet", py_text)

    # ---------------------------------------------------------------- semantic gap matrix
    # Every entry is one case: (case id, object type, extra properties XML, extra children
    # XML, expected branch). The expected branch is derived from the canonical .ps1 branch
    # for that key, never from a generic "empty => omitted" rule.
    GAP_CASES = [
        ("owners", "Catalog",
         '<Owners><xr:Item>Catalog.Владелец</xr:Item></Owners>', "", {"owners": ["Владелец"]}),
        ("registerRecords", "Document",
         '<RegisterRecords><xr:Item>AccumulationRegister.Р</xr:Item></RegisterRecords>', "",
         {"registerRecords": ["AccumulationRegister.Р"]}),
        ("registeredDocuments", "DocumentJournal",
         '<RegisteredDocuments><xr:Item>Document.Д</xr:Item></RegisteredDocuments>', "",
         {"registeredDocuments": ["Document.Д"]}),
        ("numerator", "Document", "<Numerator>DocumentNumerator.Н</Numerator>", "",
         {"numerator": "DocumentNumerator.Н"}),
        ("task", "BusinessProcess", "<Task>Task.З</Task>", "", {"task": "Task.З"}),
        ("currentPerformer", "Task", "<CurrentPerformer>Catalog.П</CurrentPerformer>", "",
         {"currentPerformer": "Catalog.П"}),
        ("taskNumberAutoPrefix", "Task",
         "<TaskNumberAutoPrefix>DontUse</TaskNumberAutoPrefix>", "",
         {"taskNumberAutoPrefix": "DontUse"}),
        ("source", "EventSubscription",
         '<Source><v8:Type>cfg:DocumentObject.Д</v8:Type><v8:TypeSet>cfg:DocumentRef</v8:TypeSet></Source>',
         "",
         {"source": ["DocumentObject.Д", "DocumentRef"]}),
        ("characteristicExtValues", "ChartOfCharacteristicTypes",
         "<CharacteristicExtValues>Catalog.Значения</CharacteristicExtValues>", "",
         {"characteristicExtValues": "Catalog.Значения"}),
        ("descriptorFileName", "WebService",
         "<DescriptorFileName>custom.1cws</DescriptorFileName>", "",
         {"descriptorFileName": "custom.1cws"}),
        ("xdtoPackages", "WebService",
         '<XDTOPackages><xr:Item><xr:Value>Package.Пакет</xr:Value></xr:Item></XDTOPackages>', "",
         {"xdtoPackages": ["Package.Пакет"]}),
        ("locationURL", "WSReference", "<LocationURL>https://x/ws</LocationURL>", "",
         {"locationURL": "https://x/ws"}),
        ("location", "FunctionalOption", "<Location>Constant.К</Location>", "",
         {"location": "Constant.К"}),
        ("usePurposes", "CommonForm",
         '<UsePurposes><v8:Value xsi:type="app:ApplicationUsePurpose">MobilePlatformApplication'
         '</v8:Value></UsePurposes>', "",
         {"usePurposes": ["MobilePlatformApplication"]}),
        ("conditionalSeparation", "CommonAttribute",
         "<ConditionalSeparation>ОбластьДанных</ConditionalSeparation>", "",
         {"conditionalSeparation": "ОбластьДанных"}),
        ("dataSeparationUse", "CommonAttribute",
         "<DataSeparationUse>CommonAttribute.Использование</DataSeparationUse>", "",
         {"dataSeparationUse": "CommonAttribute.Использование"}),
        ("dataSeparationValue", "CommonAttribute",
         "<DataSeparationValue>CommonAttribute.Значение</DataSeparationValue>", "",
         {"dataSeparationValue": "CommonAttribute.Значение"}),
        ("description", "ScheduledJob", "<Description>Описание</Description>", "",
         {"description": "Описание"}),
        ("methodName", "ScheduledJob", "<MethodName>CommonModule.М.Проц</MethodName>", "",
         {"methodName": "CommonModule.М.Проц"}),
        ("key", "ScheduledJob", "<Key>Ключ</Key>", "", {"key": "Ключ"}),
        ("rootURL", "HTTPService", "<RootURL>MyService</RootURL>", "",
         {"rootURL": "MyService"}),
        ("commandParameterType", "CommonCommand",
         '<CommandParameterType><v8:Type>xs:string</v8:Type></CommandParameterType>', "",
         {"commandParameterType": "String(0)"}),
        ("shortcut", "CommonCommand", "<Shortcut>Ctrl+X</Shortcut>", "",
         {"shortcut": "Ctrl+X"}),
        ("defaultForm", "Report", "<DefaultForm>CommonForm.Ф</DefaultForm>", "",
         {"defaultForm": "CommonForm.Ф"}),
        ("auxiliaryForm", "DataProcessor", "<AuxiliaryForm>CommonForm.Ф</AuxiliaryForm>", "",
         {"auxiliaryForm": "CommonForm.Ф"}),
        ("mainDataCompositionSchema", "Report",
         "<MainDataCompositionSchema>Report.О.Схема</MainDataCompositionSchema>", "",
         {"mainDataCompositionSchema": "Report.О.Схема"}),
        ("defaultSettingsForm", "Report",
         "<DefaultSettingsForm>CommonForm.Н</DefaultSettingsForm>", "",
         {"defaultSettingsForm": "CommonForm.Н"}),
        ("auxiliarySettingsForm", "Report",
         "<AuxiliarySettingsForm>CommonForm.Н</AuxiliarySettingsForm>", "",
         {"auxiliarySettingsForm": "CommonForm.Н"}),
        ("defaultVariantForm", "Report",
         "<DefaultVariantForm>CommonForm.В</DefaultVariantForm>", "",
         {"defaultVariantForm": "CommonForm.В"}),
        ("variantsStorage", "Report", "<VariantsStorage>SettingsStorage.Х</VariantsStorage>", "",
         {"variantsStorage": "SettingsStorage.Х"}),
        ("settingsStorage", "Report", "<SettingsStorage>SettingsStorage.Х</SettingsStorage>", "",
         {"settingsStorage": "SettingsStorage.Х"}),
        ("format", "CommonAttribute",
         '<Format><v8:item><v8:lang>ru</v8:lang><v8:content>ЧЦ=10</v8:content></v8:item></Format>',
         "", {"format": "ЧЦ=10"}),
        ("editFormat", "CommonAttribute",
         '<EditFormat><v8:item><v8:lang>ru</v8:lang><v8:content>ЧЦ=5</v8:content></v8:item></EditFormat>',
         "", {"editFormat": "ЧЦ=5"}),
        ("tooltip", "CommonAttribute",
         '<ToolTip><v8:item><v8:lang>ru</v8:lang><v8:content>Подсказка</v8:content></v8:item></ToolTip>',
         "", {"tooltip": "Подсказка"}),
        ("extendedPresentation", "Constant",
         '<ExtendedPresentation><v8:item><v8:lang>ru</v8:lang>'
         '<v8:content>Расширенное</v8:content></v8:item></ExtendedPresentation>', "",
         {"extendedPresentation": "Расширенное"}),
        ("choiceForm", "Constant", "<ChoiceForm>Catalog.А.Form.Ф</ChoiceForm>", "",
         {"choiceForm": "Catalog.А.Form.Ф"}),
        ("linkByType", "Constant",
         '<LinkByType><DataPath>ChartOfAccounts.П.Order</DataPath><LinkItem>0</LinkItem></LinkByType>',
         "", {"linkByType": "ChartOfAccounts.П.Order"}),
        ("scheduleDate", "CalculationRegister",
         "<ScheduleDate>InformationRegister.Д</ScheduleDate>", "",
         {"scheduleDate": "InformationRegister.Д"}),
        ("scheduleValue", "CalculationRegister",
         "<ScheduleValue>InformationRegister.З</ScheduleValue>", "",
         {"scheduleValue": "InformationRegister.З"}),
        ("fillValue", "CommonAttribute", "", "", {"fillValue": {"emptyRef": True}}),
        ("characteristics", "Catalog",
         '<Characteristics><xr:Characteristic xmlns:xr="http://v8.1c.ru/8.3/xcf/readable">'
         '<xr:CharacteristicTypes from="Catalog.Х"><xr:KeyField>Наименование</xr:KeyField>'
         '<xr:TypesFilterField>Вид</xr:TypesFilterField><xr:DataPathField>-1</xr:DataPathField>'
         '</xr:CharacteristicTypes><xr:CharacteristicValues from="Catalog.Х">'
         '<xr:ObjectField>Ссылка</xr:ObjectField><xr:TypeField>Вид</xr:TypeField>'
         '<xr:ValueField>Значение</xr:ValueField></xr:CharacteristicValues>'
         '</xr:Characteristic></Characteristics>', "",
         {"characteristics[0].types.from": "Catalog.Х",
          "characteristics[0].values.type": "Вид"}),
    ]

    def test_semantic_gap_cases(self):
        """One parametrized case per previously untested key; the expected branch is the
        canonical one for that key (not a generic default rule)."""
        seen = set()
        for case, obj_type, props_xml, child_xml, expected in self.GAP_CASES:
            with self.subTest(case=case):
                self.assertNotIn(case, seen, f"duplicate case id {case}")
                seen.add(case)
                path = self.root / TYPE_DIRS[obj_type] / f"Сем{case}.xml"
                path.parent.mkdir(parents=True, exist_ok=True)
                default_type = "<Type><v8:Type>xs:string</v8:Type></Type>"
                if obj_type == "CommonAttribute":
                    props_xml = props_xml + (
                        "<FillValue xsi:type=\"xr:DesignTimeRef\"/>" if case == "fillValue"
                        else default_type)
                path.write_text(
                    f'<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" xmlns:xr="{XR}" '
                    f'xmlns:app="{APP}" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
                    f'version="2.17">'
                    f'<{obj_type} uuid="71717171-7171-7171-7171-717171717171"><Properties>'
                    f'<Name>Сем{case}</Name>{props_xml}</Properties>'
                    f'<ChildObjects>{child_xml}</ChildObjects></{obj_type}></MetaDataObject>',
                    encoding="utf-8")
                run = self.run_tool("-ObjectPath", path)
                self.assertEqual(0, run.returncode, f"{case}: {run.stderr}")
                dsl = json.loads(run.stdout)
                for dotted, value in expected.items():
                    node = dsl
                    for part in dotted.replace("]", "").split("."):
                        part_name, _, index = part.partition("[")
                        node = node[part_name]
                        if index:
                            node = node[int(index)]
                    self.assertEqual(value, node, f"{case}: {dotted}")

        # Coverage: the case list must cover every key the matrix marks as GAP.
        gap_keys = {"owners", "registerRecords", "registeredDocuments", "source", "task",
                    "numerator", "characteristicExtValues", "currentPerformer",
                    "descriptorFileName", "xdtoPackages", "locationURL", "usePurposes",
                    "conditionalSeparation", "dataSeparationUse", "dataSeparationValue",
                    "description", "format", "editFormat", "tooltip", "extendedPresentation",
                    "defaultForm", "auxiliaryForm", "defaultSettingsForm",
                    "auxiliarySettingsForm", "defaultVariantForm", "variantsStorage",
                    "settingsStorage", "mainDataCompositionSchema", "commandParameterType",
                    "choiceForm", "shortcut", "key", "methodName", "rootURL", "scheduleDate",
                    "scheduleValue", "taskNumberAutoPrefix", "fillValue", "linkByType",
                    "characteristics", "location"}
        self.assertEqual(gap_keys - seen, set(), "gap keys without a semantic case")

    def test_gap_attr_extras_branches(self):
        """Attr extras that the PS-derived matrix cannot express: values on structural
        nodes (accounting flags, dimension routing, schedule link), each with the
        canonical branch (true captured, false dropped; path captured verbatim)."""
        def attr(props, tag="Attribute"):
            return (f'<{tag} uuid="72727272-7272-7272-7272-727272727272"><Properties>'
                    f'<Name>Поле</Name><Type><v8:Type>xs:string</v8:Type></Type>{props}'
                    f'</Properties></{tag}>')

        cases = [
            ("balance", "AccountingRegister", attr("<Balance>true</Balance>", "Dimension"),
             {"balance": True}),
            ("balance-false", "AccountingRegister", attr("<Balance>false</Balance>", "Dimension"),
             {}),
            ("accountingFlag", "AccountingRegister",
             attr("<AccountingFlag>ChartOfAccounts.П.Вал</AccountingFlag>", "Dimension"),
             {"accountingFlag": "ChartOfAccounts.П.Вал"}),
            ("extDimensionAccountingFlag", "AccountingRegister",
             attr("<ExtDimensionAccountingFlag>ChartOfAccounts.П.Суб</ExtDimensionAccountingFlag>",
                  "Resource"),
             {"extDimensionAccountingFlag": "ChartOfAccounts.П.Суб"}),
            ("addressingDimension", "Task",
             attr("<AddressingDimension>Измерение</AddressingDimension>", "AddressingAttribute"),
             {"addressingDimension": "Измерение"}),
            ("mainFilter", "InformationRegister", attr("<MainFilter>true</MainFilter>", "Dimension"),
             {"mainFilter": True}),
            ("denyIncompleteValues", "InformationRegister",
             attr("<DenyIncompleteValues>true</DenyIncompleteValues>", "Dimension"),
             {"denyIncompleteValues": True}),
            ("baseDimension", "CalculationRegister",
             attr("<BaseDimension>true</BaseDimension>", "Dimension"), {"baseDimension": True}),
            ("scheduleLink", "CalculationRegister",
             attr("<ScheduleLink>ИнформационныйРегистр.График</ScheduleLink>", "Dimension"),
             {"scheduleLink": "ИнформационныйРегистр.График"}),
            ("fillValue-number", "Catalog",
             f'<Attribute uuid="73737373-73737373-7373-737373737373"><Properties><Name>С</Name>'
             f'<Type><v8:Type>xs:decimal</v8:Type><v8:NumberQualifiers><v8:Digits>5</v8:Digits>'
             f'<v8:FractionDigits>0</v8:FractionDigits><v8:AllowedSign>Any</v8:AllowedSign>'
             f'</v8:NumberQualifiers></Type><FillValue xsi:type="xs:decimal">7</FillValue>'
             f'</Properties></Attribute>', {"fillValue": 7}),
            ("linkByType-item", "Catalog",
             f'<Attribute uuid="74747474-7474-7474-7474-747474747474"><Properties><Name>Л</Name>'
             f'<Type><v8:Type>xs:string</v8:Type></Type><LinkByType>'
             f'<DataPath>ChartOfAccounts.П.Order</DataPath><LinkItem>2</LinkItem>'
             f'</LinkByType></Properties></Attribute>',
             {"linkByType": {"dataPath": "ChartOfAccounts.П.Order", "linkItem": 2}}),
        ]
        for case, obj_type, child_xml, expected in cases:
            with self.subTest(case=case):
                path = self.root / TYPE_DIRS[obj_type] / f"Экстра{case}.xml"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(
                    f'<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" xmlns:xr="{XR}" '
                    f'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="2.17">'
                    f'<{obj_type} uuid="75757575-7575-7575-7575-757575757575"><Properties>'
                    f'<Name>Экстра{case}</Name></Properties><ChildObjects>{child_xml}'
                    f'</ChildObjects></{obj_type}></MetaDataObject>', encoding="utf-8")
                run = self.run_tool("-ObjectPath", path)
                self.assertEqual(0, run.returncode, f"{case}: {run.stderr}")
                dsl = json.loads(run.stdout)
                first = (dsl.get("attributes") or dsl.get("dimensions")
                         or dsl.get("resources") or dsl.get("addressingAttributes"))
                node = first[0] if first else {}
                for key, value in expected.items():
                    self.assertEqual(value, node.get(key) if isinstance(node, dict) else None,
                                     f"{case}: {key}")

    def test_flag_enumeration_branches(self):
        """Feature flags: only the four canonical tokens appear, in canonical order; an
        unknown token is never invented, and the false/default state yields no key."""
        cases = [
            ({"FillChecking": "ShowError", "Indexing": "Index", "MultiLine": "true"}, ["req", "index", "multiline"]),
            ({"FillChecking": "DontCheck", "Indexing": "IndexWithAdditionalOrder"}, ["indexAdditional"]),
            ({"ReadOnly": "true", "AllowNull": "true"}, ["readonly", "nullable"]),
            ({}, []),
        ]
        for props, expected in cases:
            with self.subTest(expected=expected):
                body = "".join(f"<{k}>{v}</{k}>" for k, v in props.items())
                path = self.root / "Catalogs" / f"Флаги{len(expected)}.xml"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(
                    f'<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" version="2.17">'
                    '<Catalog uuid="76767676-7676-7676-7676-767676767676"><Properties>'
                    f'<Name>Флаги{len(expected)}</Name></Properties><ChildObjects>'
                    f'<Attribute uuid="77777777-7777-7777-7777-777777777777"><Properties>'
                    f'<Name>Поле</Name><Type><v8:Type>xs:string</v8:Type></Type>{body}'
                    '</Properties></Attribute></ChildObjects></Catalog></MetaDataObject>',
                    encoding="utf-8")
                run = self.run_tool("-ObjectPath", path)
                self.assertEqual(0, run.returncode, run.stderr)
                attr = json.loads(run.stdout)["attributes"][0]
                if isinstance(attr, dict):
                    self.assertEqual(expected, attr.get("flags", []))
                else:
                    # The compact form embeds the flags after " | ".
                    text = str(attr)
                    got = text.split(" | ", 1)[1].split(", ") if " | " in text else []
                    self.assertEqual(expected, got, f"short form flags: {attr}")

    def test_ns_prefixed_type_references(self):
        """Text type references: xs: primitives, dNpM current-config prefixes and a
        foreign namespace (Clark notation) are controlled, not copied blindly."""
        path = self.root / "Catalogs" / "Префиксы.xml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f'<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" xmlns:xr="{XR}" version="2.17">'
            '<Catalog uuid="78787878-7878-7878-7878-787878787878"><Properties>'
            '<Name>Префиксы</Name></Properties><ChildObjects>'
            '<Attribute uuid="79797979-7979-7979-7979-797979797979"><Properties><Name>С</Name>'
            '<Type><v8:Type>d5p1:CatalogRef.А</v8:Type></Type></Properties></Attribute>'
            '<Attribute uuid="80808080-8080-8080-8080-808080808080"><Properties><Name>Н</Name>'
            '<Type><v8:Type>xs:decimal</v8:Type><v8:NumberQualifiers><v8:Digits>9</v8:Digits>'
            '<v8:FractionDigits>2</v8:FractionDigits><v8:AllowedSign>Nonnegative</v8:AllowedSign>'
            '</v8:NumberQualifiers></Type></Properties></Attribute>'
            '</ChildObjects></Catalog></MetaDataObject>', encoding="utf-8")
        run = self.run_tool("-ObjectPath", path)
        self.assertEqual(0, run.returncode, run.stderr)
        attrs = json.loads(run.stdout)["attributes"]
        self.assertEqual("С: CatalogRef.А", attrs[0], "a dNpM prefix was not normalized")
        self.assertEqual("Н: Number(9,2,nonneg)", attrs[1])

    def test_aux_files_name_and_confinement_safety(self):
        """Auxiliary reads (Ext/Predefined.xml, Ext/Content.xml): the object name is a
        single segment, the resolved file must stay inside the dump root, and every
        abnormal state is a refusal — never a silent "absent"."""
        sentinel = self.outside / "Predefined.xml"
        sentinel.write_text("<<<MALFORMED SENTINEL>>>", encoding="utf-8")
        before = sentinel.read_bytes()

        def catalog_with_name(name):
            path = self.root / "Catalogs" / "Объект.xml"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                f'<MetaDataObject xmlns="{MD}" version="2.17"><Catalog '
                f'uuid="81818181-8181-8181-8181-818181818181"><Properties>'
                f'<Name>{name}</Name></Properties><ChildObjects/></Catalog></MetaDataObject>',
                encoding="utf-8")
            return path

        # (a) traversal name: the aux path would leave the dump. The traversal target
        # holds a VALID predefined file, so only the guard can stop the read.
        trav = self.root.parent / "outside-predef"
        trav.mkdir(exist_ok=True)
        (trav / "Ext").mkdir(exist_ok=True)
        (trav / "Ext" / "Predefined.xml").write_text(
            '<PredefinedData><Item><Name>Утёк</Name></Item></PredefinedData>', encoding="utf-8")
        for name in ("../../outside-predef", "/tmp/abs-predef", "..\\..\\outside-predef"):
            with self.subTest(name=name):
                path = catalog_with_name(name)
                run = self.run_tool("-ObjectPath", path)
                self.assertEqual(2, run.returncode, f"{name}: {run.stderr}")
                self.assertEqual("", run.stdout)
                self.assertIn("недопустимое имя", run.stderr)

        # (b) symlinked Ext directory pointing outside: refused before reading, so the
        # malformed sentinel file is never parsed and never leaks into a message.
        cat = catalog_with_name("Объект")
        ext_parent = self.root / "Catalogs" / "Объект"
        ext_parent.mkdir(parents=True, exist_ok=True)
        (ext_parent / "Ext").symlink_to(self.outside)
        run = self.run_tool("-ObjectPath", cat)
        self.assertEqual(2, run.returncode)
        self.assertEqual("", run.stdout)
        # The ancestor symlink is caught by the dump-root containment check, not by the
        # is-symlink branch (lstat follows the parent link and sees the real file).
        self.assertIn("вне корня выгрузки", run.stderr)
        self.assertEqual(before, sentinel.read_bytes())
        (ext_parent / "Ext").unlink()

        # (c) dangling aux symlink: absent is only a real absence, never a broken link.
        (ext_parent / "Ext").mkdir()
        (ext_parent / "Ext" / "Predefined.xml").symlink_to(self.outside / "missing.xml")
        run = self.run_tool("-ObjectPath", cat)
        self.assertEqual(2, run.returncode)
        self.assertIn("symlink", run.stderr)

        # (d) an aux path that is a directory is refused as "not a regular file".
        (ext_parent / "Ext" / "Predefined.xml").unlink()
        (ext_parent / "Ext" / "Predefined.xml").mkdir()
        run = self.run_tool("-ObjectPath", cat)
        self.assertEqual(2, run.returncode)
        self.assertIn("не обычный файл", run.stderr)

        # (e) a stat failure must fail closed: simulate PermissionError in-process,
        # where a subprocess could not be patched.
        (ext_parent / "Ext" / "Predefined.xml").rmdir()
        real_predef = ext_parent / "Ext" / "Predefined.xml"
        real_predef.write_text('<PredefinedData/>', encoding="utf-8")
        import importlib.util
        spec = importlib.util.spec_from_file_location("meta_decompile_mod", TOOL)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        from unittest import mock
        with mock.patch.object(module.os, "lstat", side_effect=PermissionError("denied")):
            with self.assertRaises(SystemExit) as ctx:
                module._read_aux(str(real_predef), "файл предопределённых",
                                 str(self.root))
        self.assertEqual(2, ctx.exception.code,
                         "a stat error was reported as an absent file")

    def test_eds_untrusted_table_names_and_symlink_refused(self):
        sentinel = self.outside / "Sentinel.xml"
        sentinel.write_text(
            f'<MetaDataObject xmlns="{MD}"><Table uuid="31313131-3131-3131-3131-313131313131">'
            '<Properties><Name>Sentinel</Name></Properties><ChildObjects/></Table></MetaDataObject>',
            encoding="utf-8")
        source = self.root / "ExternalDataSources" / "Ист.xml"
        source.parent.mkdir(parents=True, exist_ok=True)

        def write_source(table_name):
            source.write_text(
                f'<MetaDataObject xmlns="{MD}" version="2.17">'
                '<ExternalDataSource uuid="32323232-3232-3232-3232-323232323232"><Properties>'
                '<Name>Ист</Name></Properties><ChildObjects>'
                f'<Table>{table_name}</Table>'
                '</ChildObjects></ExternalDataSource></MetaDataObject>', encoding="utf-8")

        before = sentinel.read_bytes()
        # A traversal name must be refused before any read, with empty stdout.
        write_source("../../Sentinel")
        run = self.run_tool("-ObjectPath", source)
        self.assertEqual(2, run.returncode)
        self.assertEqual("", run.stdout)
        self.assertIn("недопустимое имя таблицы", run.stderr)

        # A symlinked Tables directory pointing outside must be refused as well.
        write_source("Таблица")
        tables_dir = source.parent / "Ист" / "Tables"
        (source.parent / "Ист").mkdir(parents=True, exist_ok=True)
        tables_dir.symlink_to(self.outside)
        (self.outside / "Таблица.xml").write_bytes(sentinel.read_bytes())
        run = self.run_tool("-ObjectPath", source)
        self.assertEqual(2, run.returncode)
        self.assertEqual("", run.stdout)
        self.assertIn("symlink", run.stderr)
        self.assertEqual(before, sentinel.read_bytes())

        # A regular table inside the source root still decompiles.
        tables_dir.unlink()
        tables_dir.mkdir()
        (tables_dir / "Таблица.xml").write_text(
            f'<MetaDataObject xmlns="{MD}" version="2.17"><Table uuid="34343434-3434-3434-3434-343434343434">'
            '<Properties><Name>Таблица</Name></Properties><ChildObjects/></Table></MetaDataObject>',
            encoding="utf-8")
        run = self.run_tool("-ObjectPath", source)
        self.assertEqual(0, run.returncode, run.stderr)

    def test_attr_extras_choice_links_params_characteristics_commands_operations(self):
        path = self.root / "Catalogs" / "Расширения.xml"
        path.write_text(
            f'<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" xmlns:xr="{XR}" '
            f'xmlns:app="{APP}" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="2.17">'
            '<Catalog uuid="35353535-3535-3535-3535-353535353535"><Properties>'
            '<Name>Расширения</Name></Properties><ChildObjects>'
            '<Attribute uuid="36363636-3636-3636-3636-363636363636"><Properties><Name>А</Name>'
            '<Type><v8:Type>xs:string</v8:Type></Type>'
            '<ChoiceParameterLinks><xr:Link><xr:Name>Отбор</xr:Name>'
            '<xr:DataPath xsi:type="xs:string">Отбор.Ссылка</xr:DataPath>'
            '<xr:ValueChange>Clear</xr:ValueChange></xr:Link></ChoiceParameterLinks>'
            '<ChoiceParameters><app:item name="Парам"><app:value xsi:type="xs:decimal">5</app:value>'
            '</app:item><app:item name="Пустой"><app:value xsi:nil="true"/></app:item></ChoiceParameters>'
            '</Properties></Attribute>'
            '<Command uuid="37373737-3737-3737-3737-373737373737"><Properties><Name>Моя</Name>'
            '<Group>ActionsPanelCreate</Group><ModifiesData>true</ModifiesData>'
            '<Representation>Text</Representation></Properties></Command>'
            '</ChildObjects></Catalog></MetaDataObject>', encoding="utf-8")
        run = self.run_tool("-ObjectPath", path)
        self.assertEqual(0, run.returncode, run.stderr)
        dsl = json.loads(run.stdout)
        attr = dsl["attributes"][0]
        self.assertEqual(["Отбор=Отбор.Ссылка"], attr["choiceParameterLinks"])
        self.assertEqual([{"name": "Парам", "value": 5}, {"name": "Пустой"}],
                         attr["choiceParameters"])
        command = dsl["commands"]["Моя"]
        self.assertEqual("ActionsPanelCreate", command["group"])
        self.assertTrue(command["modifiesData"])
        self.assertEqual("Text", command["representation"])

        ws = self.root / "WebServices" / "Сервис.xml"
        ws.parent.mkdir(parents=True)
        ws.write_text(
            f'<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" xmlns:xr="{XR}" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
            'xmlns:d5p1="urn:custom" version="2.17">'
            '<WebService uuid="38383838-3838-3838-3838-383838383838"><Properties><Name>Сервис</Name>'
            '<Namespace>urn:svc</Namespace></Properties><ChildObjects>'
            '<Operation uuid="39393939-3939-3939-3939-393939393939"><Properties><Name>Опер</Name>'
            '<XDTOReturningValueType xmlns:d5p1="urn:custom">d5p1:Тип</XDTOReturningValueType>'
            '<Nillable>true</Nillable><Transactioned>true</Transactioned>'
            '<ProcedureName>Другая</ProcedureName></Properties><ChildObjects>'
            '<Parameter uuid="40404040-4040-4040-4040-404040404040"><Properties><Name>П</Name>'
            '<XDTOValueType>xs:string</XDTOValueType><Nillable>false</Nillable>'
            '<TransferDirection>Out</TransferDirection></Properties></Parameter>'
            '</ChildObjects></Operation></ChildObjects></WebService></MetaDataObject>', encoding="utf-8")
        run = self.run_tool("-ObjectPath", ws)
        self.assertEqual(0, run.returncode, run.stderr)
        dsl = json.loads(run.stdout)
        self.assertEqual("urn:svc", dsl["namespace"])
        op = dsl["operations"]["Опер"]
        self.assertEqual("{urn:custom}Тип", op["returnType"])
        self.assertTrue(op["nillable"])
        self.assertTrue(op["transactioned"])
        self.assertEqual("Другая", op["handler"])
        self.assertEqual({"type": None, "nillable": False, "direction": "Out"},
                         {k: op["parameters"]["П"].get(k) for k in ("type", "nillable", "direction")})

    def test_enum_constant_and_register_families(self):
        cases = {
            "Enums/Статусы.xml": (enum_xml(), {
                "type": "Enum", "name": "Статусы", "codeLength": 5, "quickChoice": False,
            }),
            "Constants/ВалютаУчета.xml": (constant_xml(), {
                "type": "Constant", "name": "ВалютаУчета", "valueType": "CatalogRef.Валюты",
            }),
            "InformationRegisters/Курсы.xml": (ir_xml(), {
                "type": "InformationRegister", "name": "Курсы", "periodicity": "Day",
                "writeMode": "RecorderSubordinate",
            }),
            "AccumulationRegisters/Остатки.xml": (acc_reg_xml(), {
                "type": "AccumulationRegister", "name": "Остатки", "registerType": "Turnovers",
                "enableTotalsSplitting": False,
            }),
        }
        for rel, (xml, expected) in cases.items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(xml, encoding="utf-8")
            run = self.run_tool("-ObjectPath", path)
            self.assertEqual(0, run.returncode, f"{rel}: {run.stderr}")
            dsl = json.loads(run.stdout)
            for key, value in expected.items():
                self.assertEqual(value, dsl[key], f"{rel}: {key}")

        enum = json.loads(self.run_tool("-ObjectPath", self.root / "Enums" / "Статусы.xml").stdout)
        self.assertEqual([{"name": "Новый", "synonym": "Новый заказ"}, "Закрыт"], enum["values"])
        ir = json.loads(self.run_tool("-ObjectPath", self.root / "InformationRegisters" / "Курсы.xml").stdout)
        # `master` is not a shorthand flag: it forces the object form (canonical Attr-ToDsl).
        self.assertEqual({"name": "Валюта", "type": "CatalogRef.Валюты", "master": True},
                         ir["dimensions"][0])
        self.assertEqual("Курс: Number(10,4,nonneg)", ir["resources"][0])

    def test_accounting_and_calculation_register(self):
        accounting = self.root / "AccountingRegisters" / "Хоз.xml"
        accounting.parent.mkdir(parents=True)
        accounting.write_text(
            f'<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" version="2.17">'
            '<AccountingRegister uuid="12121212-1212-1212-1212-121212121212"><Properties>'
            '<Name>Хоз</Name><ChartOfAccounts>ChartOfAccounts.Основной</ChartOfAccounts>'
            '<Correspondence>true</Correspondence><PeriodAdjustmentLength>3</PeriodAdjustmentLength>'
            '</Properties><ChildObjects/></AccountingRegister></MetaDataObject>', encoding="utf-8")
        run = self.run_tool("-ObjectPath", accounting)
        self.assertEqual(0, run.returncode, run.stderr)
        dsl = json.loads(run.stdout)
        self.assertEqual("ChartOfAccounts.Основной", dsl["chartOfAccounts"])
        self.assertTrue(dsl["correspondence"])
        self.assertEqual(3, dsl["periodAdjustmentLength"])

        calc = self.root / "CalculationRegisters" / "Начисления.xml"
        calc.parent.mkdir(parents=True)
        calc.write_text(
            f'<MetaDataObject xmlns="{MD}" version="2.17">'
            '<CalculationRegister uuid="13131313-1313-1313-1313-131313131313"><Properties>'
            '<Name>Начисления</Name><ChartOfCalculationTypes>ChartOfCalculationTypes.Основные</ChartOfCalculationTypes>'
            '<Periodicity>Year</Periodicity><ActionPeriod>true</ActionPeriod>'
            '<Schedule>InformationRegister.График</Schedule>'
            '</Properties><ChildObjects/></CalculationRegister></MetaDataObject>', encoding="utf-8")
        run = self.run_tool("-ObjectPath", calc)
        self.assertEqual(0, run.returncode, run.stderr)
        dsl = json.loads(run.stdout)
        self.assertEqual("ChartOfCalculationTypes.Основные", dsl["chartOfCalculationTypes"])
        self.assertEqual("Year", dsl["periodicity"])
        self.assertTrue(dsl["actionPeriod"])
        self.assertEqual("InformationRegister.График", dsl["schedule"])

    def test_canonical_ps_property_matrix_is_independent(self):
        """Independent verification: triples are parsed from the canonical
        meta-decompile.ps1. The parser is conservative — only top-level
        `if ($objType -eq '...') {` blocks at brace depth 0 attribute a type, and every
        Add-*Prop line must end up attributed, otherwise the test fails instead of
        silently mis-assigning a nested if."""
        ps_path = (ROOT / "content/skills/1c-metadata-manage/tools/1c-meta-decompile"
                   "/scripts/meta-decompile.ps1")
        text = ps_path.read_text(encoding="utf-8-sig")
        shared = {}
        per_type = {}
        depth = 0
        context = None
        attributed = 0
        unparsed = []

        def record(key, tag, default):
            nonlocal attributed
            attributed += 1
            target = per_type.setdefault(context, {}) if context else shared
            target[tag] = (key, default)

        for line in text.splitlines():
            stripped = line.strip()
            if depth == 0:
                m = re.match(r"if \(\$objType -eq '([^']+)'\) \{", stripped)
                if m:
                    context = m.group(1)
                    depth = line.count("{") - line.count("}")
                    continue
            if depth > 0:
                depth += line.count("{") - line.count("}")
                if depth <= 0:
                    depth = 0
                    context = None
                    continue
            # A nested `if ($objType ...)` that we did not enter means the parser lost
            # track; fail loudly rather than attribute properties to the wrong type.
            # Only a statement that STARTS with an objType condition can open a block we
            # failed to attribute; a one-liner assignment like
            # `$codeLenDef = if ($objType -eq ...) {...}` is not a block.
            if (depth == 0
                    and re.match(r"^(?:\}\s*)?(?:else)?if \(\$objType", stripped)
                    and not re.match(r"if \(\$objType -notin ", stripped)
                    and (line.count("{") - line.count("}")) > 0):
                unparsed.append(stripped)

            call = re.match(r"Add-(BoolProp|EnumProp|IntProp)\s+'([^']+)'\s+'([^']+)'\s+(.+)$",
                            stripped)
            if not call:
                continue
            kind, key, tag, default_expr = call.groups()
            if default_expr.startswith("'"):
                value = default_expr[1:].split("'", 1)[0]
            elif default_expr in ("$true", "$false"):
                value = "true" if default_expr == "$true" else "false"
            elif re.match(r"^-?\d+$", default_expr):
                value = default_expr
            else:
                value = "__DYNAMIC__"
            record(key, tag, value)

        total_calls = len(re.findall(r"(?m)^\s*Add-(?:BoolProp|EnumProp|IntProp)\s+",
                                     text))
        self.assertEqual(total_calls, attributed,
                         f"PS parser attributed {attributed} of {total_calls} property calls")
        self.assertEqual([], unparsed, f"unattributed $objType conditions: {unparsed}")

        checked = 0
        skipped = []
        for obj_type, entries in per_type.items():
            if obj_type not in SUPPORTED_TYPES:
                continue
            merged = dict(shared)
            merged.update(entries)
            artifacts = set()
            for tag, (key, default) in entries.items():
                if tag in shared and shared[tag][1] != default:
                    artifacts.add(tag)
            for tag, (key, default) in merged.items():
                if tag in artifacts:
                    skipped.append(f"{obj_type}.{tag} (shared-default artifact)")
                    continue
                if default is None or default == "__DYNAMIC__":
                    skipped.append(f"{obj_type}.{tag} (dynamic default)")
                    continue
                dsl = self.decompile_inline(obj_type, tag, default)
                self.assertNotIn(key, dsl,
                                 f"{obj_type}.{tag}: canonical default {default!r} was emitted "
                                 f"as {dsl.get(key)!r}")
                if default in ("true", "false"):
                    other = "false" if default == "true" else "true"
                elif re.match(r"^-?\d+$", default):
                    other = str(int(default) + 1)
                else:
                    other = default + "X"
                dsl = self.decompile_inline(obj_type, tag, other)
                self.assertIn(key, dsl, f"{obj_type}.{tag}: non-default {other!r} dropped")
                checked += 1
        self.assertGreaterEqual(checked, 40, f"matrix verified too few properties: {checked}")
        # Honest accounting: what the matrix deliberately does not prove.
        self.assertTrue(skipped, "expected dynamic/artifact properties to be listed")

    def test_dynamic_defaults_hand_verified(self):
        """The PS defaults that are expressions ($codeLenDef, $descrLenDef, ...) cannot
        be parsed from the call itself; these hand cases pin their effective behaviour,
        including the canonical artifact where a type default differs from the shared one."""
        # The shared block computes descriptionLength per family ($descrLenDef), so its
        # own default is omitted for every type that the switch covers.
        for obj_type, tag, value in (("ExchangePlan", "DescriptionLength", "150"),
                                     ("ChartOfCharacteristicTypes", "DescriptionLength", "100"),
                                     ("ChartOfCalculationTypes", "DescriptionLength", "100")):
            dsl = self.decompile_inline(obj_type, tag, value)
            self.assertNotIn("descriptionLength", dsl, f"{obj_type}: family default emitted")
        # Task is NOT in the $descrLenDef switch: the shared block's default stays 25, so
        # the canonical 150 is always emitted (PS artifact, reproduced faithfully).
        dsl = self.decompile_inline("Task", "DescriptionLength", "150")
        self.assertEqual(150, dsl.get("descriptionLength"))
        # ChartOfCalculationTypes codeLength default is 5 ($codeLenDef), shared for the family.
        dsl = self.decompile_inline("ChartOfCalculationTypes", "CodeLength", "5")
        self.assertNotIn("codeLength", dsl)
        # createOnInput: Use only for Catalog/Document; DontUse is the default elsewhere.
        dsl = self.decompile_inline("Enum", "CreateOnInput", "DontUse")
        self.assertNotIn("createOnInput", dsl)
        # checkUnique: true is the default for ПВХ/ПС/Документ/Нумератор, false otherwise.
        self.assertNotIn("checkUnique", self.decompile_inline("ChartOfAccounts", "CheckUnique", "true"))
        self.assertNotIn("checkUnique", self.decompile_inline("Catalog", "CheckUnique", "false"))
        # codeSeries/presentation per family.
        self.assertNotIn("codeSeries",
                         self.decompile_inline("ChartOfAccounts", "CodeSeries", "WholeChartOfAccounts"))
        self.assertNotIn("defaultPresentation",
                         self.decompile_inline("ChartOfAccounts", "DefaultPresentation", "AsCode"))

    def test_property_matrix_default_omitted_nondefault_emitted(self):
        """Every property the canonical emitter knows: the default value must be
        omitted, a non-default value must be emitted under its canonical key."""
        for obj_type, entries in PROPERTY_MATRIX.items():
            for tag, default_xml, nondefault_xml, key, expected in entries:
                # default -> omitted
                dsl = self.decompile_inline(obj_type, tag, default_xml)
                default_native = self.native(key, entries, expected)
                if default_xml == "":
                    self.assertNotIn(key, dsl, f"{obj_type}.{tag}: empty default emitted")
                else:
                    self.assertNotIn(key, dsl,
                                     f"{obj_type}.{tag}: default '{default_xml}' was emitted as {dsl.get(key)!r}")
                # non-default -> emitted with the exact value
                dsl = self.decompile_inline(obj_type, tag, nondefault_xml)
                self.assertIn(key, dsl, f"{obj_type}.{tag}: non-default '{nondefault_xml}' dropped")
                self.assertEqual(expected, dsl[key],
                                 f"{obj_type}.{tag}: {dsl[key]!r} != {expected!r}")

    def decompile_inline(self, obj_type, tag, value_xml):
        body = ""
        if value_xml:
            if tag == "CharacteristicExtValues":
                body = f"<{tag}>{value_xml}</{tag}>"
            else:
                body = f"<{tag}>{value_xml}</{tag}>"
        path = self.root / TYPE_DIRS[obj_type] / f"М{tag}.xml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f'<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" xmlns:xr="{XR}" version="2.17">'
            f'<{obj_type} uuid="12121212-3434-5656-7878-909090909090"><Properties>'
            f'<Name>М{tag}</Name>{body}</Properties><ChildObjects/></{obj_type}></MetaDataObject>',
            encoding="utf-8")
        run = self.run_tool("-ObjectPath", path)
        self.assertEqual(0, run.returncode, f"{obj_type}.{tag}: {run.stderr}")
        return json.loads(run.stdout)

    def native(self, key, entries, expected):
        return expected

    def test_plans_and_process_families_children(self):
        coa = self.root / "ChartsOfAccounts" / "План.xml"
        coa.parent.mkdir(parents=True)
        coa.write_text(
            f'<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" xmlns:xr="{XR}" version="2.17">'
            '<ChartOfAccounts uuid="13131313-1313-1313-1313-131313131313"><Properties>'
            '<Name>План</Name><ExtDimensionTypes>ChartOfCharacteristicTypes.Виды</ExtDimensionTypes>'
            '<MaxExtDimensionCount>2</MaxExtDimensionCount><CodeMask>@@@</CodeMask>'
            '</Properties><ChildObjects>'
            '<AccountingFlag uuid="14141414-1414-1414-1414-141414141414"><Properties><Name>Вал</Name>'
            '<Type><v8:Type>xs:boolean</v8:Type></Type></Properties></AccountingFlag>'
            '<ExtDimensionAccountingFlag uuid="15151515-1515-1515-1515-151515151515"><Properties>'
            '<Name>СубконтоВал</Name><Type><v8:Type>xs:boolean</v8:Type></Type></Properties>'
            '</ExtDimensionAccountingFlag>'
            '</ChildObjects></ChartOfAccounts></MetaDataObject>', encoding="utf-8")
        run = self.run_tool("-ObjectPath", coa)
        self.assertEqual(0, run.returncode, run.stderr)
        dsl = json.loads(run.stdout)
        self.assertEqual("ChartOfCharacteristicTypes.Виды", dsl["extDimensionTypes"])
        self.assertEqual(2, dsl["maxExtDimensionCount"])
        self.assertEqual("@@@", dsl["codeMask"])
        self.assertEqual(["Вал: Boolean"], dsl["accountingFlags"])
        self.assertEqual(["СубконтоВал: Boolean"], dsl["extDimensionAccountingFlags"])

        coct = self.root / "ChartsOfCalculationTypes" / "Начисления.xml"
        coct.parent.mkdir(parents=True)
        coct.write_text(
            f'<MetaDataObject xmlns="{MD}" xmlns:xr="{XR}" version="2.17">'
            '<ChartOfCalculationTypes uuid="16161616-1616-1616-1616-161616161616"><Properties>'
            '<Name>Начисления</Name><BaseCalculationTypes>'
            '<xr:Item>ChartOfCalculationTypes.База</xr:Item></BaseCalculationTypes>'
            '</Properties><ChildObjects/></ChartOfCalculationTypes></MetaDataObject>', encoding="utf-8")
        run = self.run_tool("-ObjectPath", coct)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual(["ChartOfCalculationTypes.База"],
                         json.loads(run.stdout)["baseCalculationTypes"])

        task = self.root / "Tasks" / "Задача.xml"
        task.parent.mkdir(parents=True)
        task.write_text(
            f'<MetaDataObject xmlns="{MD}" xmlns:v8="{V8}" version="2.17">'
            '<Task uuid="17171717-1717-1717-1717-171717171717"><Properties><Name>Задача</Name>'
            '<Addressing>InformationRegister.Исполнители</Addressing>'
            '<MainAddressingAttribute>Исполнитель</MainAddressingAttribute>'
            '</Properties><ChildObjects>'
            '<AddressingAttribute uuid="18181818-1818-1818-1818-181818181818"><Properties>'
            '<Name>Исполнитель</Name><Type><v8:Type>cfg:CatalogRef.Пользователи</v8:Type></Type>'
            '</Properties></AddressingAttribute></ChildObjects></Task></MetaDataObject>',
            encoding="utf-8")
        run = self.run_tool("-ObjectPath", task)
        self.assertEqual(0, run.returncode, run.stderr)
        dsl = json.loads(run.stdout)
        self.assertEqual("InformationRegister.Исполнители", dsl["addressing"])
        self.assertEqual("Исполнитель", dsl["mainAddressingAttribute"])
        self.assertEqual(["Исполнитель: CatalogRef.Пользователи"], dsl["addressingAttributes"])

    def test_output_path_guard(self):
        run = self.run_tool("-ObjectPath", self.cat, "-OutputPath", self.cat)
        self.assertEqual(2, run.returncode)
        self.assertIn("inspected object", run.stderr)

        inside = self.root / "report.json"
        run = self.run_tool("-ObjectPath", self.cat, "-OutputPath", inside)
        self.assertEqual(2, run.returncode)
        self.assertFalse(inside.exists())

        link = self.outside / "link.json"
        link.symlink_to(self.outside / "target.json")
        run = self.run_tool("-ObjectPath", self.cat, "-OutputPath", link)
        self.assertEqual(2, run.returncode)
        self.assertIn("symlink", run.stderr)

        hard = self.outside / "hard.json"
        os.link(self.cat, hard)
        run = self.run_tool("-ObjectPath", self.cat, "-OutputPath", hard)
        self.assertEqual(2, run.returncode)
        self.assertIn("hardlinked", run.stderr)

        # A hardlink to ANOTHER dump file (registry) must be refused too: rewriting it
        # would change the source tree through the second name.
        registry_link = self.outside / "registry.json"
        os.link(self.root / "Configuration.xml", registry_link)
        before_registry = (self.root / "Configuration.xml").read_bytes()
        run = self.run_tool("-ObjectPath", self.cat, "-OutputPath", registry_link)
        self.assertEqual(2, run.returncode)
        self.assertIn("hardlinked", run.stderr)
        self.assertEqual(before_registry, (self.root / "Configuration.xml").read_bytes())

        # Same for a sibling source object.
        sibling_link = self.outside / "sibling.json"
        os.link(self.doc, sibling_link)
        run = self.run_tool("-ObjectPath", self.cat, "-OutputPath", sibling_link)
        self.assertEqual(2, run.returncode)
        self.assertIn("hardlinked", run.stderr)

        # A symlinked ANCESTOR directory is allowed: writing into an external root is
        # intended (only a direct symlink at the output path is refused).
        real_dir = self.outside / "realdir"
        real_dir.mkdir()
        link_dir = self.outside / "linkdir"
        link_dir.symlink_to(real_dir)
        via_ancestor = link_dir / "nested.json"
        run = self.run_tool("-ObjectPath", self.cat, "-OutputPath", via_ancestor)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertTrue((real_dir / "nested.json").is_file())

        safe = self.outside / "ok.json"
        run = self.run_tool("-ObjectPath", self.cat, "-OutputPath", safe)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual("Catalog", json.loads(safe.read_text(encoding="utf-8"))["type"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
