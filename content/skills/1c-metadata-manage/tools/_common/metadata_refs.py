# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Not upstream code: a local Python helper (see NOTICE.md, "Hardened metadata
# Python entry points").
r"""metadata_refs — the reference *matching* engine shared by the Python ports.

Python counterpart of the find/scan part of the upstream
`tools/_common/MetadataReferences.ps1` (canon b02dde9): the same type tables and the
same scan order — derived XML/BSL types, manager and singular names, `<Tag>` form
slots, attribute references and the root `Configuration.xml` <Properties>. It backs
`meta-remove.py`.

Scope, stated narrowly: only the *find* portion is ported. The rewrite half of the
upstream helper (`Update-1CBslReferences`, `Update-1CXmlTextReferences`,
`Set-1CMetaSynonym`, …) and its consumers `meta-copy` / `meta-rename` are not ported
and stay PowerShell-only.

Matching is case-insensitive with identifier boundaries, as in the canon: `Catalog.Товары`
does not match `Catalog.ТоварыНаСкладах`, and after a dot a member name may start with a
letter or an underscore, never a digit. Boundary classes are spelled with Python's
Unicode-aware `\w`; the canon uses `\p{L}\p{Nd}_`, and Python's `\w` may also accept
`No`/`Nl` code points — a documented, non-material difference rather than an exact claim.
"""

import os
import re
import sys

# ── Type maps (canonical Get-1CMetaTypeMaps) ──────────────
TYPE_PLURAL_MAP = {
        "Catalog": "Catalogs",
        "Document": "Documents",
        "Enum": "Enums",
        "Constant": "Constants",
        "InformationRegister": "InformationRegisters",
        "AccumulationRegister": "AccumulationRegisters",
        "AccountingRegister": "AccountingRegisters",
        "CalculationRegister": "CalculationRegisters",
        "ChartOfAccounts": "ChartsOfAccounts",
        "ChartOfCharacteristicTypes": "ChartsOfCharacteristicTypes",
        "ChartOfCalculationTypes": "ChartsOfCalculationTypes",
        "BusinessProcess": "BusinessProcesses",
        "Task": "Tasks",
        "ExchangePlan": "ExchangePlans",
        "DocumentJournal": "DocumentJournals",
        "DocumentNumerator": "DocumentNumerators",
        "Report": "Reports",
        "DataProcessor": "DataProcessors",
        "CommonModule": "CommonModules",
        "ScheduledJob": "ScheduledJobs",
        "EventSubscription": "EventSubscriptions",
        "HTTPService": "HTTPServices",
        "WebService": "WebServices",
        "DefinedType": "DefinedTypes",
        "Role": "Roles",
        "Subsystem": "Subsystems",
        "CommonForm": "CommonForms",
        "CommonTemplate": "CommonTemplates",
        "CommonPicture": "CommonPictures",
        "CommonAttribute": "CommonAttributes",
        "CommonCommand": "CommonCommands",
        "CommandGroup": "CommandGroups",
        "SessionParameter": "SessionParameters",
        "FunctionalOption": "FunctionalOptions",
        "FunctionalOptionsParameter": "FunctionalOptionsParameters",
        "Sequence": "Sequences",
        "FilterCriterion": "FilterCriteria",
        "SettingsStorage": "SettingsStorages",
        "XDTOPackage": "XDTOPackages",
        "WSReference": "WSReferences",
        "StyleItem": "StyleItems",
        "Style": "Styles",
        "Language": "Languages",
        "ExternalDataSource": "ExternalDataSources",
        "Bot": "Bots",
        "PaletteColor": "PaletteColors",
        "IntegrationService": "IntegrationServices",
    }

TYPE_DERIVED_PREFIXES = {
        "Catalog": ["CatalogRef", "CatalogObject", "CatalogManager", "CatalogSelection", "CatalogList", "CatalogTabularSection", "CatalogTabularSectionRow"],
        "Document": ["DocumentRef", "DocumentObject", "DocumentManager", "DocumentSelection", "DocumentList", "DocumentTabularSection", "DocumentTabularSectionRow"],
        "Enum": ["EnumRef", "EnumManager", "EnumList"],
        "Constant": ["ConstantManager", "ConstantValueManager", "ConstantValueKey"],
        "InformationRegister": ["InformationRegisterRecord", "InformationRegisterManager", "InformationRegisterSelection", "InformationRegisterList", "InformationRegisterRecordSet", "InformationRegisterRecordKey", "InformationRegisterRecordManager"],
        "AccumulationRegister": ["AccumulationRegisterRecord", "AccumulationRegisterManager", "AccumulationRegisterSelection", "AccumulationRegisterList", "AccumulationRegisterRecordSet", "AccumulationRegisterRecordKey"],
        "AccountingRegister": ["AccountingRegisterRecord", "AccountingRegisterManager", "AccountingRegisterSelection", "AccountingRegisterList", "AccountingRegisterRecordSet", "AccountingRegisterRecordKey", "AccountingRegisterExtDimensions"],
        "CalculationRegister": ["CalculationRegisterRecord", "CalculationRegisterManager", "CalculationRegisterSelection", "CalculationRegisterList", "CalculationRegisterRecordSet", "CalculationRegisterRecordKey", "RecalculationsManager", "RecalculationRecord", "RecalculationRecordSet", "RecalculationManager"],
        "ChartOfAccounts": ["ChartOfAccountsRef", "ChartOfAccountsObject", "ChartOfAccountsManager", "ChartOfAccountsSelection", "ChartOfAccountsList", "ChartOfAccountsExtDimensionTypes", "ChartOfAccountsExtDimensionTypesRow", "ChartOfAccountsTabularSection", "ChartOfAccountsTabularSectionRow"],
        "ChartOfCharacteristicTypes": ["ChartOfCharacteristicTypesRef", "ChartOfCharacteristicTypesObject", "ChartOfCharacteristicTypesManager", "ChartOfCharacteristicTypesSelection", "ChartOfCharacteristicTypesList", "Characteristic", "ChartOfCharacteristicTypesTabularSection", "ChartOfCharacteristicTypesTabularSectionRow"],
        "ChartOfCalculationTypes": ["ChartOfCalculationTypesRef", "ChartOfCalculationTypesObject", "ChartOfCalculationTypesManager", "ChartOfCalculationTypesSelection", "ChartOfCalculationTypesList", "DisplacingCalculationTypes", "DisplacingCalculationTypesRow", "BaseCalculationTypes", "BaseCalculationTypesRow", "LeadingCalculationTypes", "LeadingCalculationTypesRow", "ChartOfCalculationTypesTabularSection", "ChartOfCalculationTypesTabularSectionRow"],
        "BusinessProcess": ["BusinessProcessRef", "BusinessProcessObject", "BusinessProcessManager", "BusinessProcessSelection", "BusinessProcessList", "BusinessProcessRoutePointRef", "BusinessProcessTabularSection", "BusinessProcessTabularSectionRow"],
        "Task": ["TaskRef", "TaskObject", "TaskManager", "TaskSelection", "TaskList", "TaskTabularSection", "TaskTabularSectionRow"],
        "ExchangePlan": ["ExchangePlanRef", "ExchangePlanObject", "ExchangePlanManager", "ExchangePlanSelection", "ExchangePlanList", "ExchangePlanTabularSection", "ExchangePlanTabularSectionRow"],
        "DocumentJournal": ["DocumentJournalManager", "DocumentJournalSelection", "DocumentJournalList"],
        "Report": ["ReportObject", "ReportManager", "ReportTabularSection", "ReportTabularSectionRow"],
        "DataProcessor": ["DataProcessorObject", "DataProcessorManager", "DataProcessorTabularSection", "DataProcessorTabularSectionRow"],
        "DefinedType": ["DefinedType"],
        "Sequence": ["SequenceRecord", "SequenceManager", "SequenceRecordSet"],
        "FilterCriterion": ["FilterCriterionManager", "FilterCriterionList"],
        "SettingsStorage": ["SettingsStorageManager"],
        "WSReference": ["WSReferenceManager"],
        "ExternalDataSource": ["ExternalDataSourceManager", "ExternalDataSourceTablesManager", "ExternalDataSourceCubesManager", "ExternalDataSourceTableManager", "ExternalDataSourceTableObject", "ExternalDataSourceTableRef", "ExternalDataSourceTableList", "ExternalDataSourceTableRecord", "ExternalDataSourceTableRecordSet", "ExternalDataSourceTableRecordKey", "ExternalDataSourceTableRecordManager", "ExternalDataSourceCubeManager", "ExternalDataSourceCubeRecordSet", "ExternalDataSourceCubeDimensionTableManager", "ExternalDataSourceCubeDimensionTableObject", "ExternalDataSourceCubeDimensionTableRef", "ExternalDataSourceCubeDimensionTableList", "ExternalDataSourceCubeDimensionTableRecord", "ExternalDataSourceCubeDimensionTableRecordSet", "ExternalDataSourceCubeDimensionTableRecordKey", "ExternalDataSourceCubeDimensionTableRecordManager"],
    }

TYPE_RU_DERIVED_PREFIXES = {
        "Catalog": ["СправочникСсылка", "СправочникОбъект", "СправочникМенеджер", "СправочникВыборка", "СправочникСписок", "СправочникТабличнаяЧасть", "СправочникСтрокаТабличнойЧасти"],
        "Document": ["ДокументСсылка", "ДокументОбъект", "ДокументМенеджер", "ДокументВыборка", "ДокументСписок", "ДокументТабличнаяЧасть", "ДокументСтрокаТабличнойЧасти"],
        "Enum": ["ПеречислениеСсылка", "ПеречислениеМенеджер", "ПеречислениеСписок"],
        "Constant": ["КонстантаМенеджер", "КонстантаМенеджерЗначения", "КонстантаКлючЗначения"],
        "InformationRegister": ["РегистрСведенийЗапись", "РегистрСведенийМенеджер", "РегистрСведенийВыборка", "РегистрСведенийСписок", "РегистрСведенийНаборЗаписей", "РегистрСведенийКлючЗаписи", "РегистрСведенийМенеджерЗаписи"],
        "AccumulationRegister": ["РегистрНакопленияЗапись", "РегистрНакопленияМенеджер", "РегистрНакопленияВыборка", "РегистрНакопленияСписок", "РегистрНакопленияНаборЗаписей", "РегистрНакопленияКлючЗаписи"],
        "AccountingRegister": ["РегистрБухгалтерииЗапись", "РегистрБухгалтерииМенеджер", "РегистрБухгалтерииВыборка", "РегистрБухгалтерииСписок", "РегистрБухгалтерииНаборЗаписей", "РегистрБухгалтерииКлючЗаписи", "РегистрБухгалтерииСубконто"],
        "CalculationRegister": ["РегистрРасчетаЗапись", "РегистрРасчетаМенеджер", "РегистрРасчетаВыборка", "РегистрРасчетаСписок", "РегистрРасчетаНаборЗаписей", "РегистрРасчетаКлючЗаписи", "ПерерасчетыМенеджер", "ПерерасчетЗапись", "ПерерасчетНаборЗаписей", "ПерерасчетМенеджер"],
        "ChartOfAccounts": ["ПланСчетовСсылка", "ПланСчетовОбъект", "ПланСчетовМенеджер", "ПланСчетовВыборка", "ПланСчетовСписок", "ВидыСубконтоПланаСчетов", "СтрокаВидовСубконтоПланаСчетов", "ПланСчетовТабличнаяЧасть", "ПланСчетовСтрокаТабличнойЧасти"],
        "ChartOfCharacteristicTypes": ["ПланВидовХарактеристикСсылка", "ПланВидовХарактеристикОбъект", "ПланВидовХарактеристикМенеджер", "ПланВидовХарактеристикВыборка", "ПланВидовХарактеристикСписок", "Характеристика", "ПланВидовХарактеристикТабличнаяЧасть", "ПланВидовХарактеристикСтрокаТабличнойЧасти"],
        "ChartOfCalculationTypes": ["ПланВидовРасчетаСсылка", "ПланВидовРасчетаОбъект", "ПланВидовРасчетаМенеджер", "ПланВидовРасчетаВыборка", "ПланВидовРасчетаСписок", "ПланВидовРасчетаТабличнаяЧасть", "ПланВидовРасчетаСтрокаТабличнойЧасти"],
        "BusinessProcess": ["БизнесПроцессСсылка", "БизнесПроцессОбъект", "БизнесПроцессМенеджер", "БизнесПроцессВыборка", "БизнесПроцессСписок", "ТочкаМаршрутаБизнесПроцессаСсылка", "БизнесПроцессТабличнаяЧасть", "БизнесПроцессСтрокаТабличнойЧасти"],
        "Task": ["ЗадачаСсылка", "ЗадачаОбъект", "ЗадачаМенеджер", "ЗадачаВыборка", "ЗадачаСписок", "ЗадачаТабличнаяЧасть", "ЗадачаСтрокаТабличнойЧасти"],
        "ExchangePlan": ["ПланОбменаСсылка", "ПланОбменаОбъект", "ПланОбменаМенеджер", "ПланОбменаВыборка", "ПланОбменаСписок", "ПланОбменаТабличнаяЧасть", "ПланОбменаСтрокаТабличнойЧасти"],
        "DocumentJournal": ["ЖурналДокументовМенеджер", "ЖурналДокументовВыборка", "ЖурналДокументовСписок"],
        "Report": ["ОтчетОбъект", "ОтчетМенеджер", "ОтчетТабличнаяЧасть", "ОтчетСтрокаТабличнойЧасти"],
        "DataProcessor": ["ОбработкаОбъект", "ОбработкаМенеджер", "ОбработкаТабличнаяЧасть", "ОбработкаСтрокаТабличнойЧасти"],
        "Sequence": ["ПоследовательностьЗапись", "ПоследовательностьМенеджер", "ПоследовательностьНаборЗаписей"],
        "FilterCriterion": ["КритерийОтбораМенеджер", "КритерийОтбораСписок"],
        "SettingsStorage": ["ХранилищеНастроекМенеджер"],
        "ExternalDataSource": ["ВнешнийИсточникДанныхМенеджер", "ВнешнийИсточникДанныхМенеджерТаблиц", "ВнешнийИсточникДанныхМенеджерКубов", "ВнешнийИсточникДанныхТаблицаМенеджер", "ВнешнийИсточникДанныхТаблицаОбъект", "ВнешнийИсточникДанныхТаблицаСсылка", "ВнешнийИсточникДанныхТаблицаСписок", "ВнешнийИсточникДанныхТаблицаЗапись", "ВнешнийИсточникДанныхТаблицаНаборЗаписей", "ВнешнийИсточникДанныхТаблицаКлючЗаписи", "ВнешнийИсточникДанныхТаблицаМенеджерЗаписи"],
    }

TYPE_RU_MANAGER = {
        "Catalog": "Справочники",
        "Document": "Документы",
        "Enum": "Перечисления",
        "Constant": "Константы",
        "InformationRegister": "РегистрыСведений",
        "AccumulationRegister": "РегистрыНакопления",
        "AccountingRegister": "РегистрыБухгалтерии",
        "CalculationRegister": "РегистрыРасчета",
        "ChartOfAccounts": "ПланыСчетов",
        "ChartOfCharacteristicTypes": "ПланыВидовХарактеристик",
        "ChartOfCalculationTypes": "ПланыВидовРасчета",
        "BusinessProcess": "БизнесПроцессы",
        "Task": "Задачи",
        "ExchangePlan": "ПланыОбмена",
        "Report": "Отчеты",
        "DataProcessor": "Обработки",
        "DocumentJournal": "ЖурналыДокументов",
        "DocumentNumerator": "НумераторыДокументов",
        "CommonModule": "ОбщиеМодули",
        "ScheduledJob": "РегламентныеЗадания",
        "EventSubscription": "ПодпискиНаСобытия",
        "HTTPService": "HTTPСервисы",
        "WebService": "WebСервисы",
        "DefinedType": "ОпределяемыеТипы",
        "Role": "Роли",
        "Subsystem": "Подсистемы",
        "CommonForm": "ОбщиеФормы",
        "CommonTemplate": "ОбщиеМакеты",
        "CommonPicture": "ОбщиеКартинки",
        "CommonAttribute": "ОбщиеРеквизиты",
        "CommonCommand": "ОбщиеКоманды",
        "CommandGroup": "ГруппыКоманд",
        "SessionParameter": "ПараметрыСеанса",
        "FunctionalOption": "ФункциональныеОпции",
        "FunctionalOptionsParameter": "ПараметрыФункциональныхОпций",
        "Sequence": "Последовательности",
        "FilterCriterion": "КритерииОтбора",
        "SettingsStorage": "ХранилищаНастроек",
        "XDTOPackage": "ПакетыXDTO",
        "WSReference": "WSСсылки",
        "StyleItem": "ЭлементыСтиля",
        "Style": "Стили",
        "Language": "Языки",
        "ExternalDataSource": "ВнешниеИсточникиДанных",
        "Bot": "Боты",
        "PaletteColor": "ЦветаПалитры",
        "IntegrationService": "СервисыИнтеграции",
    }

TYPE_RU_SINGULAR = {
        "Catalog": "Справочник",
        "Document": "Документ",
        "Enum": "Перечисление",
        "Constant": "Константа",
        "InformationRegister": "РегистрСведений",
        "AccumulationRegister": "РегистрНакопления",
        "AccountingRegister": "РегистрБухгалтерии",
        "CalculationRegister": "РегистрРасчета",
        "ChartOfAccounts": "ПланСчетов",
        "ChartOfCharacteristicTypes": "ПланВидовХарактеристик",
        "ChartOfCalculationTypes": "ПланВидовРасчета",
        "BusinessProcess": "БизнесПроцесс",
        "Task": "Задача",
        "ExchangePlan": "ПланОбмена",
        "Report": "Отчет",
        "DataProcessor": "Обработка",
        "DocumentJournal": "ЖурналДокументов",
        "DocumentNumerator": "НумераторДокументов",
        "CommonModule": "ОбщийМодуль",
        "ScheduledJob": "РегламентноеЗадание",
        "EventSubscription": "ПодпискаНаСобытие",
        "HTTPService": "HTTPСервис",
        "WebService": "WebСервис",
        "DefinedType": "ОпределяемыйТип",
        "Role": "Роль",
        "Subsystem": "Подсистема",
        "CommonForm": "ОбщаяФорма",
        "CommonTemplate": "ОбщийМакет",
        "CommonPicture": "ОбщаяКартинка",
        "CommonAttribute": "ОбщийРеквизит",
        "CommonCommand": "ОбщаяКоманда",
        "CommandGroup": "ГруппаКоманд",
        "SessionParameter": "ПараметрСеанса",
        "FunctionalOption": "ФункциональнаяОпция",
        "FunctionalOptionsParameter": "ПараметрФункциональныхОпций",
        "Sequence": "Последовательность",
        "FilterCriterion": "КритерийОтбора",
        "SettingsStorage": "ХранилищеНастроек",
        "XDTOPackage": "ПакетXDTO",
        "WSReference": "WSСсылка",
        "StyleItem": "ЭлементСтиля",
        "Style": "Стиль",
        "Language": "Язык",
        "ExternalDataSource": "ВнешнийИсточникДанных",
        "Bot": "Бот",
        "PaletteColor": "ЦветПалитры",
        "IntegrationService": "СервисИнтеграции",
    }

NON_REF_CONFIG_PROPS = frozenset([
    "Name",
    "Synonym",
    "Comment",
    "Caption",
    "ShortCaption",
    "NamePrefix",
    "Vendor",
    "Version",
    "BriefInformation",
    "DetailedInformation",
    "Copyright",
    "UpdateCatalogAddress",
    "VendorInformationAddress",
    "ConfigurationInformationAddress",
    "ScriptVariant",
    "DefaultRunMode",
    "UsePurposes",
    "IncludeHelpInContents",
    "UseManagedFormInOrdinaryApplication",
    "UseOrdinaryFormInManagedApplication",
    "ConfigurationExtensionCompatibilityMode",
    "ConfigurationExtensionPurpose",
    "KeepMappingToExtendedConfigurationObjectsByIDs",
    "ObjectBelonging",
    "RequiredMobileApplicationPermissions",
    "UsedMobileApplicationFunctionalities",
    "MobileApplicationURLs",
    "AllowedIncomingShareRequestTypes",
    "MainClientApplicationWindowMode",
    "MainClientApplicationWindowInterfaceVariant",
    "ClientApplicationTheme",
    "ClientApplicationWindowsOpenVariant",
    "DataLockControlMode",
    "ObjectAutonumerationMode",
    "ModalityUseMode",
    "SynchronousPlatformExtensionAndAddInCallUseMode",
    "InterfaceCompatibilityMode",
    "Version85InterfaceMigrationMode",
    "DatabaseTablespacesUseMode",
    "CompatibilityMode",
    "MobileApplicationFunctionalities",
    "TextToSpeech",
])

DESCRIPTIVE_XML_TAGS = frozenset([
    "Synonym",
    "Comment",
    "ToolTip",
    "Explanation",
    "Title",
    "BriefInformation",
    "DetailedInformation",
    "Copyright",
    "ObjectPresentation",
    "ExtendedObjectPresentation",
    "ListPresentation",
    "ExtendedListPresentation",
    "RecordPresentation",
    "ExtendedRecordPresentation",
    "UpdateCatalogAddress",
    "VendorInformationAddress",
    "ConfigurationInformationAddress",
    "Namespace",
    "RootURL",
    "URL",
])


MD_NS = "http://v8.1c.ru/8.3/MDClasses"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"


class UnreadableFile(OSError):
    """A tree file could not be read. The canon throws here instead of skipping, so a
    caller must abort before any mutation: an unreadable XML/BSL may contain a
    reference the scan cannot see."""


def _is_word_char(ch):
    """A word character as the canon means it: a letter, a decimal digit, an underscore."""
    return ch == "_" or ch.isalpha() or ch.isdecimal()


def _boundary_prefix(pattern, disallow_leading_dot):
    if disallow_leading_dot:
        return r"(?<![\w.])"
    if pattern and _is_word_char(pattern[0]):
        return r"(?<!\w)"
    return ""


def _boundary_suffix(pattern, require_ident_after_dot):
    if require_ident_after_dot:
        # Canonical is ps-class letters plus underscore: a letter or an underscore may
        # start the member name, a digit may not. [^\W\d] is the Python spelling.
        return r"(?=[^\W\d])"
    if pattern and _is_word_char(pattern[-1]):
        return r"(?!\w)"
    return ""


def ref_pattern_regex(pattern, disallow_leading_dot=False, require_ident_after_dot=False):
    """Canonical New-1CRefPatternRegex: identifier boundaries, case-insensitive."""
    return re.compile(
        _boundary_prefix(pattern, disallow_leading_dot)
        + re.escape(pattern)
        + _boundary_suffix(pattern, require_ident_after_dot),
        re.IGNORECASE)


def ref_replace_regex(prefix_text, obj_name, suffix_text="",
                      disallow_leading_dot=False, require_ident_after_dot=False):
    """Canonical New-1CRefReplaceRegex with the named groups pre/name/post."""
    lead = _boundary_prefix(prefix_text or obj_name, disallow_leading_dot)
    if require_ident_after_dot:
        trail = r"(?=[^\W\d])"
    elif suffix_text and _is_word_char(suffix_text[-1]):
        trail = r"(?!\w)"
    elif not suffix_text and obj_name and _is_word_char(obj_name[-1]):
        trail = r"(?!\w)"
    else:
        trail = ""
    return re.compile(
        f"{lead}(?P<pre>{re.escape(prefix_text)})(?P<name>{re.escape(obj_name)})"
        f"(?P<post>{re.escape(suffix_text)}){trail}",
        re.IGNORECASE)


def _eds_table_prefixes():
    return (
        "ExternalDataSourceTableManager", "ExternalDataSourceTableObject",
        "ExternalDataSourceTableRef", "ExternalDataSourceTableList",
        "ExternalDataSourceTableRecord", "ExternalDataSourceTableRecordSet",
        "ExternalDataSourceTableRecordKey", "ExternalDataSourceTableRecordManager",
    )


def _eds_table_prefixes_ru():
    return (
        "ВнешнийИсточникДанныхТаблицаМенеджер", "ВнешнийИсточникДанныхТаблицаОбъект",
        "ВнешнийИсточникДанныхТаблицаСсылка", "ВнешнийИсточникДанныхТаблицаСписок",
        "ВнешнийИсточникДанныхТаблицаЗапись", "ВнешнийИсточникДанныхТаблицаНаборЗаписей",
        "ВнешнийИсточникДанныхТаблицаКлючЗаписи", "ВнешнийИсточникДанныхТаблицаМенеджерЗаписи",
    )


def reference_pattern_specs(obj_type, obj_name, eds_source=""):
    """Canonical Get-1CReferencePatternSpecs: the XML and BSL specs of one object."""
    target_ref = (f"ExternalDataSource.{eds_source}.Table.{obj_name}"
                  if eds_source else f"{obj_type}.{obj_name}")
    xml_specs, bsl_specs = [], []
    xml_seen, bsl_seen = set(), set()

    def add(label, regex, replace_regex, in_xml, in_bsl, common_module_call=False):
        spec = {"label": label, "regex": regex, "replace_regex": replace_regex,
                "is_common_module_call": common_module_call}
        key = label.lower()
        if in_xml and key not in xml_seen:
            xml_seen.add(key)
            xml_specs.append(spec)
        if in_bsl and key not in bsl_seen:
            bsl_seen.add(key)
            bsl_specs.append(spec)

    if eds_source:
        for prefix in _eds_table_prefixes():
            pat = f"{prefix}.{eds_source}.{obj_name}"
            add(pat, ref_pattern_regex(pat),
                ref_replace_regex(f"{prefix}.{eds_source}.", obj_name), True, True)
        for prefix in _eds_table_prefixes_ru():
            pat = f"{prefix}.{eds_source}.{obj_name}"
            add(pat, ref_pattern_regex(pat),
                ref_replace_regex(f"{prefix}.{eds_source}.", obj_name), False, True)
    else:
        for prefix in TYPE_DERIVED_PREFIXES.get(obj_type, ()):
            pat = f"{prefix}.{obj_name}"
            add(pat, ref_pattern_regex(pat),
                ref_replace_regex(f"{prefix}.", obj_name), True, True)
        for prefix in TYPE_RU_DERIVED_PREFIXES.get(obj_type, ()):
            pat = f"{prefix}.{obj_name}"
            add(pat, ref_pattern_regex(pat),
                ref_replace_regex(f"{prefix}.", obj_name), False, True)
        ru_mgr = TYPE_RU_MANAGER.get(obj_type)
        if ru_mgr:
            pat = f"{ru_mgr}.{obj_name}"
            add(pat, ref_pattern_regex(pat),
                ref_replace_regex(f"{ru_mgr}.", obj_name), True, True)
        plural = TYPE_PLURAL_MAP.get(obj_type)
        if plural:
            pat = f"{plural}.{obj_name}"
            add(pat, ref_pattern_regex(pat),
                ref_replace_regex(f"{plural}.", obj_name), True, True)
        ru_sing = TYPE_RU_SINGULAR.get(obj_type)
        if ru_sing:
            pat = f"{ru_sing}.{obj_name}"
            add(pat, ref_pattern_regex(pat),
                ref_replace_regex(f"{ru_sing}.", obj_name), True, True)
        add(target_ref, ref_pattern_regex(target_ref),
            ref_replace_regex(f"{obj_type}.", obj_name), True, True)

    if obj_type == "CommonPicture":
        for prefix in ("БиблиотекаКартинок", "PictureLib"):
            pat = f"{prefix}.{obj_name}"
            add(pat, ref_pattern_regex(pat),
                ref_replace_regex(f"{prefix}.", obj_name), True, True)
    if obj_type == "StyleItem":
        pat = f"style:{obj_name}"
        add(pat, ref_pattern_regex(pat), ref_replace_regex("style:", obj_name), True, False)
    if obj_type == "CommonModule":
        for tag_name in ("Handler", "MethodName"):
            pat = f"<{tag_name}>{obj_name}."
            add(pat, ref_pattern_regex(pat, require_ident_after_dot=True),
                ref_replace_regex(f"<{tag_name}>", obj_name, ".",
                                  require_ident_after_dot=True), True, False)
        mod_call = f"{obj_name}."
        add(mod_call, ref_pattern_regex(mod_call, disallow_leading_dot=True,
                                        require_ident_after_dot=True),
            ref_replace_regex("", obj_name, ".", disallow_leading_dot=True,
                              require_ident_after_dot=True), True, True, True)

    escaped = re.escape(obj_name)
    literal_calls = {
        "CommonTemplate": ("ПолучитьОбщийМакет|GetCommonTemplate", "ПолучитьОбщийМакет"),
        "Role": ("РольДоступна|IsInRole", "РольДоступна"),
        "FunctionalOption": ("ПолучитьФункциональнуюОпцию|GetFunctionalOption",
                             "ПолучитьФункциональнуюОпцию"),
    }
    if obj_type in literal_calls:
        calls, label_name = literal_calls[obj_type]
        rx = re.compile(
            rf'(?<![\w])(?P<pre>(?:{calls})\s*\(\s*")(?P<name>{escaped})(?P<post>"\s*\))',
            re.IGNORECASE)
        add(f'{label_name}("{obj_name}")', rx, rx, False, True)

    return {"target_ref": target_ref, "xml_specs": xml_specs, "bsl_specs": bsl_specs}


def form_slot_regex(obj_type, obj_name, target_ref):
    if obj_type == "CommonForm":
        inner = re.escape(f"CommonForm.{obj_name}")
    elif obj_type == "ExternalDataSource":
        inner = re.escape(f"ExternalDataSource.{obj_name}") + r"(?:\.Table\.[^<]+)?\.Form\.[^<]+"
    else:
        inner = re.escape(target_ref) + r"\.Form\.[^<]+"
    return re.compile(rf"<([A-Za-z0-9_.]+)>({inner})</\1>", re.IGNORECASE)


def form_slot_value_matches(value, obj_type, obj_name, target_ref):
    """Canonical Test-1CFormSlotValue."""
    if not value:
        return False
    lowered = value.lower()
    if obj_type == "CommonForm":
        return lowered == f"commonform.{obj_name}".lower()
    if lowered.startswith(f"{target_ref}.Form.".lower()):
        return True
    if obj_type == "ExternalDataSource":
        return re.match(
            r"^" + re.escape(f"ExternalDataSource.{obj_name}") + r"\.Table\.[^.]+\.Form\.",
            value, re.IGNORECASE) is not None
    return False


def configuration_property_references(xml_path, target_ref, xml_specs, skip_slots=None):
    """Canonical Get-1CConfigurationPropertyReferences: the <Properties> of the root
    Configuration.xml — leaf text and non-namespace attributes."""
    from lxml import etree

    found = []
    try:
        parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
        root = etree.parse(xml_path, parser).getroot()
    except OSError as exc:
        raise UnreadableFile(exc.errno, exc.strerror, xml_path) from exc
    except Exception as exc:
        raise UnreadableFile(0, str(exc), xml_path) from exc
    props = None
    for child in root:
        if isinstance(child.tag, str) and child.tag == f"{{{MD_NS}}}Configuration":
            for sub in child:
                if isinstance(sub.tag, str) and sub.tag == f"{{{MD_NS}}}Properties":
                    props = sub
                    break
            break
    if props is None:
        return found
    skip_attrs = {"uuid", "id", "version", "category", "formatted", "format"}
    seen = set()

    def matches(value):
        lowered = value.lower()
        if lowered == target_ref.lower() or lowered.startswith(target_ref.lower() + "."):
            return True
        return any(spec["regex"].search(value) for spec in xml_specs)

    def matches_attribute(value):
        # Canonical: an attribute value never matches the CommonModule call spec.
        lowered = value.lower()
        if lowered == target_ref.lower() or lowered.startswith(target_ref.lower() + "."):
            return True
        return any(spec["regex"].search(value) for spec in xml_specs
                   if not spec["is_common_module_call"])

    for prop in props:
        if not isinstance(prop.tag, str):
            continue
        local = etree.QName(prop.tag).localname
        if local in NON_REF_CONFIG_PROPS:
            continue
        leaves = [leaf for leaf in prop.iter() if isinstance(leaf.tag, str) and len(leaf) == 0]
        if not leaves:
            leaves = [prop]
        for leaf in leaves:
            value = (leaf.text or "").strip()
            if not value or not matches(value):
                continue
            label = f"<{local}>{value}"
            key = label.lower()
            if (skip_slots is None or key not in skip_slots) and key not in seen:
                seen.add(key)
                found.append(label)
        for element in prop.iter():
            if not isinstance(element.tag, str):
                continue
            for name, value in element.attrib.items():
                qname = etree.QName(name)
                if qname.namespace == "http://www.w3.org/2000/xmlns/":
                    continue
                if qname.namespace == XSI_NS:
                    continue
                if qname.localname in skip_attrs:
                    continue
                value = value.strip()
                if not value or not matches_attribute(value):
                    continue
                label = f"<{local} @{qname.localname}>{value}"
                key = label.lower()
                if (skip_slots is None or key not in skip_slots) and key not in seen:
                    seen.add(key)
                    found.append(label)
                break
    return found


def find_metadata_references(config_dir, obj_type, obj_name, eds_source="",
                             exclude_file="", exclude_dir_prefixes=(),
                             include_subsystems=False):
    """Canonical Find-1CMetadataReferences: scan *.xml/*.bsl under the dump."""
    bundle = reference_pattern_specs(obj_type, obj_name, eds_source)
    target_ref = bundle["target_ref"]
    xml_specs, bsl_specs = bundle["xml_specs"], bundle["bsl_specs"]
    slot_re = form_slot_regex(obj_type, obj_name, target_ref)
    references, form_slot_files = [], {}
    matched_xml, matched_bsl = [], []
    config_xml_has_prop_refs = False
    lowered_name = obj_name.lower()

    for dirpath, dirnames, filenames in os.walk(config_dir):
        dirnames.sort()
        for filename in sorted(filenames):
            path = os.path.join(dirpath, filename)
            ext = os.path.splitext(filename)[1].lower()
            if ext not in (".xml", ".bsl"):
                continue
            if exclude_file and path.lower() == exclude_file.lower():
                continue
            if any(path.lower().startswith(p.lower()) for p in exclude_dir_prefixes if p):
                continue
            rel = os.path.relpath(path, config_dir).replace(os.sep, "\\")
            is_config_xml = rel.lower() == "configuration.xml"
            is_subsystem = rel.lower().startswith("subsystems\\") or rel.lower().startswith("subsystems/")
            if rel.lower() == "configdumpinfo.xml":
                continue
            try:
                with open(path, "r", encoding="utf-8-sig", errors="replace") as handle:
                    content = handle.read()
            except OSError as exc:
                # Canonical ReadAllText throws and the run stops; skipping the file
                # would hide a reference and allow a delete that the canon refuses.
                raise UnreadableFile(exc.errno, exc.strerror, path) from exc
            if lowered_name not in content.lower():
                continue

            config_slot_patterns = None
            had_slot = False
            if ext == ".xml":
                slots = list(slot_re.finditer(content))
                if slots:
                    had_slot = True
                    form_slot_files[path] = rel
                    if is_config_xml:
                        config_slot_patterns = set()
                        config_xml_has_prop_refs = True
                    elif not is_subsystem or include_subsystems:
                        if path.lower() not in {p.lower() for p in matched_xml}:
                            matched_xml.append(path)
                    for match in slots:
                        label = f"<{match.group(1)}>{match.group(2)}"
                        references.append({"file": rel, "pattern": label, "form_slot": True})
                        if config_slot_patterns is not None:
                            config_slot_patterns.add(label.lower())

            if is_config_xml:
                for label in configuration_property_references(
                        path, target_ref, xml_specs, config_slot_patterns):
                    config_xml_has_prop_refs = True
                    references.append({"file": rel, "pattern": label, "form_slot": False})
                continue
            if is_subsystem and not include_subsystems:
                continue

            stripped = slot_re.sub("", content) if had_slot else content
            specs = bsl_specs if ext == ".bsl" else xml_specs
            for spec in specs:
                if spec["regex"].search(stripped):
                    references.append({"file": rel, "pattern": spec["label"],
                                       "form_slot": False})
                    if ext == ".bsl":
                        if path.lower() not in {p.lower() for p in matched_bsl}:
                            matched_bsl.append(path)
                    else:
                        if path.lower() not in {p.lower() for p in matched_xml}:
                            matched_xml.append(path)
                    break

    return {
        "target_ref": target_ref,
        "xml_specs": xml_specs,
        "bsl_specs": bsl_specs,
        "form_slot_regex": slot_re,
        "references": references,
        "form_slot_files": form_slot_files,
        "matched_xml_files": matched_xml,
        "matched_bsl_files": matched_bsl,
        "config_xml_has_prop_refs": config_xml_has_prop_refs,
    }
