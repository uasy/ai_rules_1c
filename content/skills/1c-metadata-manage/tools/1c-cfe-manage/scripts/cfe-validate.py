#!/usr/bin/env python3
# cfe-validate v1.41 — Validate 1C configuration extension XML structure (CFE)
# Python port of cfe-validate.ps1 v1.39: checks 1-21 and -ConfigPath. Read-only:
# the validated tree is never written. v1.39 adds check 21 (a borrowed Catalog /
# ChartOfCharacteristicTypes with its own Ext/Predefined.xml needs PropertyState
# Predefined=Extended, the declared code properties and <ExtensionState> on every
# item) and hoists the shared adopted-object probe out of check 15.
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
"""Validates extension Configuration.xml: root, InternalInfo, extension properties, ChildObjects, borrowed objects."""
import sys, os, argparse, re
from lxml import etree

NS = {
    'md':  'http://v8.1c.ru/8.3/MDClasses',
    'v8':  'http://v8.1c.ru/8.1/data/core',
    'xr':  'http://v8.1c.ru/8.3/xcf/readable',
    'xsi': 'http://www.w3.org/2001/XMLSchema-instance',
    'xs':  'http://www.w3.org/2001/XMLSchema',
    'app': 'http://v8.1c.ru/8.2/managed-application/core',
}

GUID_PATTERN = re.compile(
    r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
)
IDENT_PATTERN = re.compile(
    r'^[A-Za-z\u0410-\u042F\u0401\u0430-\u044F\u0451_]'
    r'[A-Za-z0-9\u0410-\u042F\u0401\u0430-\u044F\u0451_]*$'
)

# 7 fixed ClassIds for Configuration
VALID_CLASS_IDS = [
    '9cd510cd-abfc-11d4-9434-004095e12fc7',
    '9fcd25a0-4822-11d4-9414-008048da11f9',
    'e3687481-0a87-462c-a166-9f34594f9bba',
    '9de14907-ec23-4a07-96f0-85521cb6b53b',
    '51f2d5d8-ea4d-4064-8892-82951750031e',
    'e68182ea-4237-4383-967f-90c1e3370bc7',
    'fb282519-d103-4dd3-bc12-cb271d631dfc',
]

# 46 types in canonical order
CHILD_OBJECT_TYPES = [
    'Language', 'Subsystem', 'StyleItem', 'Style',
    'CommonPicture', 'SessionParameter', 'Role', 'CommonTemplate',
    'FilterCriterion', 'CommonModule', 'CommonAttribute', 'ExchangePlan',
    'XDTOPackage', 'WebService', 'HTTPService', 'WSReference',
    'EventSubscription', 'ScheduledJob', 'SettingsStorage', 'FunctionalOption',
    'FunctionalOptionsParameter', 'DefinedType', 'Bot', 'PaletteColor',
    'CommonCommand', 'CommandGroup',
    'Constant', 'CommonForm', 'Catalog', 'Document',
    'DocumentNumerator', 'Sequence', 'DocumentJournal', 'Enum',
    'Report', 'DataProcessor', 'InformationRegister', 'AccumulationRegister',
    'ChartOfCharacteristicTypes', 'ChartOfAccounts', 'AccountingRegister',
    'ChartOfCalculationTypes', 'CalculationRegister',
    'BusinessProcess', 'Task', 'ExternalDataSource', 'IntegrationService',
]

# Type -> directory mapping
CHILD_TYPE_DIR_MAP = {
    'Language': 'Languages', 'Subsystem': 'Subsystems', 'StyleItem': 'StyleItems', 'Style': 'Styles',
    'Bot': 'Bots', 'PaletteColor': 'PaletteColors',
    'CommonPicture': 'CommonPictures', 'SessionParameter': 'SessionParameters', 'Role': 'Roles',
    'CommonTemplate': 'CommonTemplates', 'FilterCriterion': 'FilterCriteria', 'CommonModule': 'CommonModules',
    'CommonAttribute': 'CommonAttributes', 'ExchangePlan': 'ExchangePlans', 'XDTOPackage': 'XDTOPackages',
    'WebService': 'WebServices', 'HTTPService': 'HTTPServices', 'WSReference': 'WSReferences',
    'EventSubscription': 'EventSubscriptions', 'ScheduledJob': 'ScheduledJobs',
    'SettingsStorage': 'SettingsStorages', 'FunctionalOption': 'FunctionalOptions',
    'FunctionalOptionsParameter': 'FunctionalOptionsParameters', 'DefinedType': 'DefinedTypes',
    'CommonCommand': 'CommonCommands', 'CommandGroup': 'CommandGroups', 'Constant': 'Constants',
    'CommonForm': 'CommonForms', 'Catalog': 'Catalogs', 'Document': 'Documents',
    'DocumentNumerator': 'DocumentNumerators', 'Sequence': 'Sequences',
    'DocumentJournal': 'DocumentJournals', 'Enum': 'Enums', 'Report': 'Reports',
    'DataProcessor': 'DataProcessors', 'InformationRegister': 'InformationRegisters',
    'AccumulationRegister': 'AccumulationRegisters',
    'ChartOfCharacteristicTypes': 'ChartsOfCharacteristicTypes',
    'ChartOfAccounts': 'ChartsOfAccounts', 'AccountingRegister': 'AccountingRegisters',
    'ChartOfCalculationTypes': 'ChartsOfCalculationTypes',
    'CalculationRegister': 'CalculationRegisters',
    'BusinessProcess': 'BusinessProcesses', 'Task': 'Tasks',
    'ExternalDataSource': 'ExternalDataSources',
    'IntegrationService': 'IntegrationServices',
}

# Valid enum values for extension properties
VALID_ENUM_VALUES = {
    'ConfigurationExtensionCompatibilityMode': [
        'DontUse', 'Version8_1', 'Version8_2_13', 'Version8_2_16',
        'Version8_3_1', 'Version8_3_2', 'Version8_3_3', 'Version8_3_4', 'Version8_3_5',
        'Version8_3_6', 'Version8_3_7', 'Version8_3_8', 'Version8_3_9', 'Version8_3_10',
        'Version8_3_11', 'Version8_3_12', 'Version8_3_13', 'Version8_3_14', 'Version8_3_15',
        'Version8_3_16', 'Version8_3_17', 'Version8_3_18', 'Version8_3_19', 'Version8_3_20',
        'Version8_3_21', 'Version8_3_22', 'Version8_3_23', 'Version8_3_24', 'Version8_3_25',
        'Version8_3_26', 'Version8_3_27', 'Version8_3_28', 'Version8_5_1',
    ],
    'DefaultRunMode': ['ManagedApplication', 'OrdinaryApplication', 'Auto'],
    'ScriptVariant': ['Russian', 'English'],
    'InterfaceCompatibilityMode': [
        'Version8_2', 'Version8_2EnableTaxi', 'Taxi', 'TaxiEnableVersion8_2',
        'TaxiEnableVersion8_5', 'Version8_5EnableTaxi', 'Version8_5',
    ],
}

EXPECTED_NS = 'http://v8.1c.ru/8.3/MDClasses'


def localname(node):
    return etree.QName(node.tag).localname if isinstance(node.tag, str) else ''


def get_root_version(xml_path):
    """`version` attribute of the ROOT element, read from the head of the file
    (a Form.xml also carries a <BaseForm version=...> below)."""
    if not os.path.isfile(xml_path):
        return None
    try:
        with open(xml_path, 'rb') as fh:
            head = fh.read(4096).decode('utf-8', errors='replace')
    except OSError:
        return None
    m = re.search(r'<[A-Za-z_][\w.:-]*(\s[^>]*)?/?>', head)
    if not m:
        return None
    v = re.search(r'(?:^|\s)version="([^"]*)"', m.group(1) or '')
    return v.group(1) if v else None


def format_rank(ver):
    """"2.20" -> 220; string comparison is wrong ("2.9" > "2.17")."""
    m = re.match(r'^(\d+)\.(\d+)$', ver or '')
    return int(m.group(1)) * 100 + int(m.group(2)) if m else 0


# Local: tables and helpers of cfe-validate.ps1 v1.37 (checks 14-20). The .ps1 is
# the canon; this port keeps the local richer unknown-type handling of its own
# checks 1-13 and never writes into the validated tree.
MODULE_KINDS_BY_TYPE = {
    "CommonModule": ["Module"], "HTTPService": ["Module"], "WebService": ["Module"],
    "Catalog": ["ObjectModule", "ManagerModule"], "Document": ["ObjectModule", "ManagerModule"],
    "Report": ["ObjectModule", "ManagerModule"], "DataProcessor": ["ObjectModule", "ManagerModule"],
    "ExchangePlan": ["ObjectModule", "ManagerModule"],
    "ChartOfCharacteristicTypes": ["ObjectModule", "ManagerModule"],
    "ChartOfAccounts": ["ObjectModule", "ManagerModule"],
    "ChartOfCalculationTypes": ["ObjectModule", "ManagerModule"],
    "BusinessProcess": ["ObjectModule", "ManagerModule"], "Task": ["ObjectModule", "ManagerModule"],
    "InformationRegister": ["RecordSetModule", "ManagerModule"],
    "AccumulationRegister": ["RecordSetModule", "ManagerModule"],
    "AccountingRegister": ["RecordSetModule", "ManagerModule"],
    "CalculationRegister": ["RecordSetModule", "ManagerModule"],
    "Sequence": ["RecordSetModule", "ManagerModule"],
    "Constant": ["ValueManagerModule", "ManagerModule"],
    "Enum": ["ManagerModule"], "DocumentJournal": ["ManagerModule"],
    "FilterCriterion": ["ManagerModule"],
}

STANDARD_OBJECT_FIELDS = [
    "Code", "Description", "Ref", "Parent", "Owner", "DeletionMark", "Predefined", "IsFolder",
    "LineNumber", "Number", "Date", "Posted", "PredefinedDataName", "RegisterRecords",
    "DataVersion", "RowsCount", "Код", "Наименование", "Ссылка", "Родитель", "Владелец",
    "ПометкаУдаления", "Предопределенный", "ЭтоГруппа", "НомерСтроки", "Номер", "Дата",
    "Проведен", "ИмяПредопределенныхДанных", "Движения", "ВерсияДанных", "КоличествоСтрок",
]

_MAIN_ATTR_SETS = {
    "CatalogObject": "Code Description Ref Parent Owner DeletionMark Predefined PredefinedDataName IsFolder Код Наименование Ссылка Родитель Владелец ПометкаУдаления Предопределенный ИмяПредопределенныхДанных ЭтоГруппа",
    "DocumentObject": "Number Date Posted Ref DeletionMark RegisterRecords Номер Дата Проведен Ссылка ПометкаУдаления Движения",
    "ChartOfCharacteristicTypesObject": "Code Description Ref Parent IsFolder DeletionMark Predefined PredefinedDataName ValueType Код Наименование Ссылка Родитель ЭтоГруппа ПометкаУдаления Предопределенный ИмяПредопределенныхДанных ТипЗначения",
    "ChartOfAccountsObject": "Code Description Ref Parent DeletionMark Predefined PredefinedDataName OffBalance Order Type ExtDimensionTypes Код Наименование Ссылка Родитель ПометкаУдаления Предопределенный ИмяПредопределенныхДанных Забалансовый Порядок Вид ВидыСубконто",
    "ChartOfCalculationTypesObject": "Code Description Ref DeletionMark Predefined PredefinedDataName ActionPeriodIsBasic BaseCalculationTypes LeadingCalculationTypes DisplacingCalculationTypes Код Наименование Ссылка ПометкаУдаления Предопределенный ИмяПредопределенныхДанных ПериодДействияБазовый БазовыеВидыРасчета ВедущиеВидыРасчета ВытесняющиеВидыРасчета",
    "ExchangePlanObject": "Code Description Ref DeletionMark ThisNode SentNo ReceivedNo Код Наименование Ссылка ПометкаУдаления ЭтотУзел НомерОтправленного НомерПринятого",
    "TaskObject": "Number Date Description Ref DeletionMark BusinessProcess RoutePoint Executed Номер Дата Наименование Ссылка ПометкаУдаления БизнесПроцесс ТочкаМаршрута Выполнена",
    "BusinessProcessObject": "Number Date Ref DeletionMark Started Completed HeadTask Номер Дата Ссылка ПометкаУдаления Стартован Завершен ВедущаяЗадача",
    "DataProcessorObject": "",
    "ReportObject": "SettingsComposer КомпоновщикНастроек",
    "InformationRegisterRecordManager": "Period Recorder LineNumber Active Период Регистратор НомерСтроки Активность",
    "InformationRegisterRecordSet": "Period Recorder LineNumber Active RowsCount Период Регистратор НомерСтроки Активность КоличествоСтрок",
    "AccumulationRegisterRecordSet": "Period Recorder LineNumber Active RecordType RowsCount Период Регистратор НомерСтроки Активность ВидДвижения КоличествоСтрок",
    "AccountingRegisterRecordSet": "Period Recorder LineNumber Active RecordType RowsCount Account AccountDr AccountCr ExtDimension1 ExtDimension2 ExtDimension3 ExtDimensionDr1 ExtDimensionDr2 ExtDimensionDr3 ExtDimensionCr1 ExtDimensionCr2 ExtDimensionCr3 Период Регистратор НомерСтроки Активность ВидДвижения КоличествоСтрок Счет СчетДт СчетКт Субконто1 Субконто2 Субконто3 СубконтоДт1 СубконтоДт2 СубконтоДт3 СубконтоКт1 СубконтоКт2 СубконтоКт3",
    "CalculationRegisterRecordSet": "Recorder LineNumber Active RowsCount CalculationType RegistrationPeriod ReversingEntry ActionPeriod BegOfActionPeriod EndOfActionPeriod BegOfBasePeriod EndOfBasePeriod Регистратор НомерСтроки Активность КоличествоСтрок ВидРасчета ПериодРегистрации Сторно ПериодДействия ПериодДействияНачало ПериодДействияКонец БазовыйПериодНачало БазовыйПериодКонец",
}
MAIN_ATTR_STANDARD_FIELDS = {
    category: {name.lower(): name for name in names.split() if name}
    for category, names in _MAIN_ATTR_SETS.items()
}

SETTINGS_COMPOSER_NAMES = ["SettingsComposer", "КомпоновщикНастроек"]
_SC_SETTINGS = "Use ReportStructurePicture ReportStructure HasSelection HasFilter HasOrder HasConditionalAppearance HasOutputParameters DataParameters Filter Selection Order ConditionalAppearance OutputParameters UserFields Использование КартинкаСтруктурыОтчета СтруктураОтчета НаличиеВыбора НаличиеОтбора НаличиеПорядка НаличиеУсловногоОформления НаличиеПараметровВывода ПараметрыДанных Отбор Выбор Порядок УсловноеОформление ПараметрыВывода ПользовательскиеПоля"
_SC_USER = "Use SettingPicture Setting ComparisonType ValuePicture Value EditInReportForm Использование КартинкаНастройки Настройка ВидСравнения КартинкаЗначения Значение РедактированиеВФормеОтчета"
SETTINGS_COMPOSER_TREE = {}
for _names, _blob in ((["Settings", "Настройки", "FixedSettings", "ФиксированныеНастройки"], _SC_SETTINGS),
                      (["UserSettings", "ПользовательскиеНастройки"], _SC_USER)):
    for _n in _names:
        SETTINGS_COMPOSER_TREE[_n.lower()] = {x.lower() for x in _blob.split() if x}

CONTROLLED_PROPS = ['Type', 'Owners', 'Global', 'ClientManagedApplication', 'Server',
                    'ExternalConnection', 'ClientOrdinaryApplication', 'ServerCall', 'Hierarchical',
                    'CodeLength', 'DescriptionLength', 'CodeType', 'CodeAllowedLength',
                    'NumberType', 'NumberLength', 'NumberAllowedLength',
                    'InformationRegisterPeriodicity', 'WriteMode', 'LanguageCode',
                    'RegisteredDocuments', 'ExtDimensionTypes', 'MaxExtDimensionCount']
ADDITIVE_PROPS = ['RegisterRecords', 'Content']
NO_OVERRIDE_PROPS = ['Hierarchical', 'InformationRegisterPeriodicity', 'WriteMode', 'Global',
                     'ClientManagedApplication', 'Server', 'ExternalConnection',
                     'ClientOrdinaryApplication', 'ServerCall', 'CodeAllowedLength', 'LanguageCode']
QUAL_KIND_BY_TYPE = {'Type|xs:string': 'StringQualifiers', 'Type|xs:decimal': 'NumberQualifiers',
                     'Type|xs:dateTime': 'DateQualifiers', 'Type|xs:binary': 'BinaryDataQualifiers'}

CHECK18_PROPS = {'n': 0}

RESTRICTED_DATA_CHILD = {'ChartOfCharacteristicTypes', 'ChartOfAccounts', 'ChartOfCalculationTypes',
                         'InformationRegister', 'AccumulationRegister', 'AccountingRegister',
                         'CalculationRegister'}


def source_config_root(raw):
    root = raw or ''
    if not os.path.isabs(root):
        root = os.path.join(os.getcwd(), root)
    if os.path.exists(root) and not os.path.isdir(root):
        root = os.path.dirname(root)
    return root


def data_child_banned(type_name):
    return type_name in RESTRICTED_DATA_CHILD

NESTED_FILE_DIRS = {"Form": "Forms", "Template": "Templates", "Subsystem": "Subsystems",
                    "Recalculation": "Recalculations"}

REF_TYPE_KIND = {}
for _k in ("Catalog", "Document", "Enum", "ChartOfCharacteristicTypes", "ChartOfAccounts",
           "ChartOfCalculationTypes", "ExchangePlan", "BusinessProcess", "Task"):
    for _s in ("Ref", "Object", "Selection", "List", "Manager"):
        REF_TYPE_KIND[_k + _s] = _k
for _k in ("InformationRegister", "AccumulationRegister", "AccountingRegister", "CalculationRegister"):
    for _s in ("RecordSet", "RecordKey", "Record", "Manager", "Selection", "List", "RecordManager"):
        REF_TYPE_KIND[_k + _s] = _k
for _k in ("DataProcessor", "Report"):
    REF_TYPE_KIND[_k + "Object"] = _k
    REF_TYPE_KIND[_k + "Manager"] = _k
REF_TYPE_KIND["ConstantValueManager"] = "Constant"
REF_TYPE_KIND["ConstantManager"] = "Constant"
REF_TYPE_KIND["DefinedType"] = "DefinedType"
REF_TYPE_KIND["Characteristic"] = "ChartOfCharacteristicTypes"
REF_TYPE_KIND["BusinessProcessRoutePointRef"] = "BusinessProcess"
REF_TYPE_KIND["DocumentJournalSelection"] = "DocumentJournal"

MAIN_ATTR_DEFAULT_NAMES = ['Объект', 'Список', 'Запись', 'Отчет', 'НаборЗаписей', 'НаборКонстант',
                           'Object', 'List', 'Record', 'Report', 'RecordSet', 'ConstantsSet']
MAIN_ATTR_PATTERN = re.compile(
    r'<Attribute name="([^"]+)"[^>]*>(?:(?!</Attribute>).)*?<MainAttribute>true</MainAttribute>', re.S)
MAIN_ATTR_RE = re.compile(
    r'<v8:Type[^>]*>(?:\w+:)?(\w+?)(Object|RecordManager|RecordSet)\.([^<]+)</v8:Type>')


def local_name(node):
    return etree.QName(node.tag).localname if isinstance(node.tag, str) else ''


def norm_text(node):
    return ((node.text or '').strip()) if node is not None else ''


def ci_get(mapping, key, default=None):
    """Case-insensitive lookup of an OrdinalIgnoreCase .NET table."""
    if key in mapping:
        return mapping[key]
    low = key.lower()
    for k, v in mapping.items():
        if isinstance(k, str) and k.lower() == low:
            return v
    return default


def get_md_type_list(el):
    result = []
    type_node = el.find('md:Properties/md:Type', NS)
    if type_node is None:
        return result
    for tn in type_node:
        if not isinstance(tn.tag, str):
            continue
        name = local_name(tn)
        if name == 'Type':
            result.append((tn.text or '').strip())
        elif name == 'TypeSet':
            text = (tn.text or '').strip()
            m = re.match(r'^(?:\w+:)?DefinedType\.(.+)$', text)
            result.append(f'#DefinedType.{m.group(1)}' if m else '#TypeSet')
    return result


def get_std_ref_types(kind, name, seg, ext_index):
    if kind != 'Catalog':
        return None
    if seg in ('Parent', 'Родитель'):
        return [f'cfg:CatalogRef.{name}']
    if seg in ('Owner', 'Владелец'):
        entry = ci_get(ext_index, f'{kind}.{name}')
        if entry and len(entry['owners']) == 1:
            m = re.match(r'^(\w+)\.(.+)$', entry['owners'][0])
            if m:
                return [f'cfg:{m.group(1)}Ref.{m.group(2)}']
    return None


def get_ref_tail_error(types, segs, i, ext_index, ext_listed):
    while i < len(segs):
        expanded = []
        for t in types:
            if str(t).startswith('#DefinedType.'):
                entry = ci_get(ext_index, 'DefinedType.' + str(t)[13:])
                if not entry:
                    return None
                expanded.extend(entry['types'])
            else:
                expanded.append(t)
        types = expanded
        if '#TypeSet' in types:
            return None
        if len(types) >= 2:
            return (i, f'{segs[i - 1]} has a composite type — the path cannot continue past it')
        if len(types) != 1:
            return None
        rm = re.match(r'^(?:\w+:)?(\w+?)Ref\.(.+)$', str(types[0]))
        if not rm:
            return None
        t_kind, t_name = rm.group(1), rm.group(2)
        t_std = MAIN_ATTR_STANDARD_FIELDS.get(f'{t_kind}Object')
        if t_std is None:
            return None
        t_key = f'{t_kind}.{t_name}'
        seg = segs[i]
        if seg.lower() in t_std:
            std_types = get_std_ref_types(t_kind, t_name, seg, ext_index)
            if std_types is None:
                return None
            types = std_types
            i += 1
            continue
        t_entry = ci_get(ext_index, t_key)
        if not t_entry:
            if ci_get(ext_listed, t_key):
                return None
            return (i, f'{t_key} has no attribute {seg} in the extension: the object is not '
                       f'borrowed, and through a reference only its standard attributes are visible')
        if seg.lower() not in t_entry['names']:
            return (i, f'{t_key} has no attribute {seg} in the extension (an unborrowed source '
                       f'attribute is not visible to extension forms)')
        if seg.lower() in t_entry['ts_columns']:
            if i + 1 >= len(segs):
                return None
            col = segs[i + 1]
            if col.lower() in STANDARD_OBJECT_FIELDS:
                return None
            if col.lower() not in t_entry['ts_columns'][seg.lower()]:
                return (i + 1, f'tabular section {seg} of {t_key} has no column {col} in the extension')
            types = t_entry['ts_columns'][seg.lower()][col.lower()]
            i += 2
            continue
        types = t_entry['names'][seg.lower()]
        i += 1
    return None


def add_ref_tail_bad_path(bad_paths, root_name, segs, types, i, ext_index, ext_listed):
    tail = get_ref_tail_error(types, segs, i, ext_index, ext_listed)
    if tail:
        bad_paths[f"{root_name}." + '.'.join(segs[:tail[0] + 1])] = tail[1]


def get_main_attr_target(main_attr_xml):
    for m in MAIN_ATTR_RE.finditer(main_attr_xml):
        if m.group(1) in CHILD_TYPE_DIR_MAP:
            return {'key': f'{m.group(1)}.{m.group(3)}',
                    'category': f'{m.group(1)}{m.group(2)}',
                    'type_name': f'{m.group(1)}{m.group(2)}.{m.group(3)}'}
    return None


def get_settings_composer_error(segs):
    if len(segs) < 2:
        return None
    node = ci_get(SETTINGS_COMPOSER_TREE, segs[1])
    if node is None:
        names = ('Настройки, ПользовательскиеНастройки, ФиксированныеНастройки'
                 if segs[0] == 'КомпоновщикНастроек'
                 else 'Settings, UserSettings, FixedSettings')
        return (1, f'the settings composer has no such property (available to forms: {names})')
    if len(segs) >= 3 and segs[2].lower() not in node:
        return (2, f'{segs[1]} has no such column or settings collection available to forms')
    return None


def get_md_id_value(el, from_extension):
    if from_extension:
        n = None
        for c in el:
            if local_name(c) == 'Properties':
                n = next((x for x in c if local_name(x) == 'ExtendedConfigurationObject'), None)
        return (n.text or '').strip() if n is not None else None
    return el.get('uuid')


def test_adopted_md_el(el, from_extension):
    if not from_extension:
        return False
    for c in el:
        if local_name(c) != 'Properties':
            continue
        for x in c:
            if local_name(x) == 'ObjectBelonging' and (x.text or '').strip() == 'Adopted':
                return True
    return False


def add_md_id_file(idx, obj_file, key, from_extension):
    if not os.path.isfile(obj_file):
        return False
    try:
        doc = etree.parse(obj_file, etree.XMLParser(remove_blank_text=False))
    except Exception:
        return False
    obj_el = next((c for c in doc.getroot() if isinstance(c.tag, str)), None)
    if obj_el is None:
        return False
    v = get_md_id_value(obj_el, from_extension)
    if v or test_adopted_md_el(obj_el, from_extension):
        idx[key] = v
    own_dir = os.path.join(os.path.dirname(obj_file), os.path.splitext(os.path.basename(obj_file))[0])
    add_md_id_entries(idx, obj_el, key, from_extension, own_dir)
    return True


def add_md_id_entries(idx, el, prefix, from_extension, own_dir):
    co = next((c for c in el if local_name(c) == 'ChildObjects'), None)
    if co is None:
        return
    for sub in co:
        if not isinstance(sub.tag, str):
            continue
        name_node = None
        for c in sub:
            if local_name(c) == 'Properties':
                name_node = next((x for x in c if local_name(x) == 'Name'), None)
        if name_node is not None:
            name = (name_node.text or '').strip()
            key = f'{prefix}.{local_name(sub)}.{name}'
            v = get_md_id_value(sub, from_extension)
            if v or test_adopted_md_el(sub, from_extension):
                idx[key] = v
            add_md_id_entries(idx, sub, key, from_extension, '')
        elif own_dir and local_name(sub) in NESTED_FILE_DIRS and (sub.text or '').strip():
            sub_name = (sub.text or '').strip()
            sub_file = os.path.join(own_dir, NESTED_FILE_DIRS[local_name(sub)], f'{sub_name}.xml')
            add_md_id_file(idx, sub_file, f'{prefix}.{local_name(sub)}.{sub_name}', from_extension)


def get_md_id_index(type_dir, type_name, obj_name, from_extension):
    idx = {}
    if not add_md_id_file(idx, os.path.join(type_dir, f'{obj_name}.xml'),
                          f'{type_name}.{obj_name}', from_extension):
        return None
    return idx


def get_source_object_name(type_dir, obj_name):
    f = os.path.join(type_dir, f'{obj_name}.xml')
    if not os.path.isfile(f):
        if not os.path.isdir(type_dir):
            return None
        twin = None
        for n in sorted(os.listdir(type_dir)):
            stem, ext = os.path.splitext(n)
            if ext.lower() == '.xml' and stem.lower() == obj_name.lower():
                twin = os.path.join(type_dir, n)
                break
        if not twin:
            return None
        f = twin
    try:
        doc = etree.parse(f, etree.XMLParser(remove_blank_text=False))
    except Exception:
        return None
    for c in doc.getroot():
        if not isinstance(c.tag, str):
            continue
        for p in c:
            if local_name(p) != 'Properties':
                continue
            for x in p:
                if local_name(x) == 'Name':
                    return (x.text or '').strip()
        return None
    return None


_SRC_UUID_NAMES = {}


def find_source_object_by_uuid(type_dir, uuid):
    if type_dir not in _SRC_UUID_NAMES:
        found = {}
        if os.path.isdir(type_dir):
            for n in os.listdir(type_dir):
                if not n.lower().endswith('.xml'):
                    continue
                try:
                    with open(os.path.join(type_dir, n), encoding='utf-8-sig', errors='replace') as fh:
                        head = fh.read(16384)
                except OSError:
                    continue
                um = re.search(r'<MetaDataObject\b[^>]*>\s*<\w+\s[^>]*?uuid="([^"]+)"', head)
                nm = re.search(r'<Name>([^<]*)</Name>', head)
                if um and nm:
                    found[um.group(1).lower()] = nm.group(1).strip()
        _SRC_UUID_NAMES[type_dir] = found
    return _SRC_UUID_NAMES[type_dir].get((uuid or '').lower())


def find_idx_key_by_uuid(idx, uuid):
    u = (uuid or '').lower()
    for k, v in idx.items():
        if v and v.lower() == u:
            return k
    return None


def get_link_renamed_text(key, new_key, namesake):
    tail = (f"; the name {key.split('.')[-1]} now belongs to a different object" if namesake else '')
    if key.startswith('Language.'):
        return (f'18. {key}: renamed in the source configuration to {new_key} (the same '
                f'language: its UUID matches ExtendedConfigurationObject in the extension){tail} — '
                f'the platform does not apply the extension. Rename the language in the extension '
                f'the same way: a language holds no data, so this is safe')
    return (f'18. {key}: renamed in the source configuration to {new_key} (the same object: its '
            f'UUID matches ExtendedConfigurationObject in the extension), the extension still '
            f'uses the old name{tail} — the platform does not apply the extension. '
            f'/cfe-borrow -Actualize renames it in the extension following the UUID and keeps '
            f'what the extension added (attributes, forms, code); then fix the code mentions it lists')


def get_link_missing_text(key, has_link):
    how = ('neither by name nor by its UUID (ExtendedConfigurationObject) — deleted there or '
           'recreated under another name' if has_link else 'no object with this name')
    return (f'18. {key}: missing from the source configuration, {how}. The extension cannot be '
            f'applied. Ask the user whether to remove it from the extension or restore it in the '
            f'source; do not delete it by hand: the extension\'s own data may be bound to it')


def get_language_link_fix(key):
    n = key[len('Language.'):]
    return (f'Set it to the uuid attribute of the language in the source configuration '
            f'(Languages/{n}.xml): a language holds no data, so this is safe')


def get_link_recreated_text(key, src_uuid, ext_uuid):
    if key.startswith('Language.'):
        return (f'18. {key}: ExtendedConfigurationObject (the link to the source object) is '
                f'{ext_uuid}, but the language in the source configuration has UUID {src_uuid} — '
                f'the platform does not apply the extension. {get_language_link_fix(key)}')
    return (f'18. {key}: the source object with this name is a different object (UUID {src_uuid}): '
            f'the one the extension borrowed (ExtendedConfigurationObject {ext_uuid}) is no longer '
            f'in the source — recreated or deleted. The platform does not apply the extension. '
            f'Do not edit the UUID by hand or re-borrow: the extension\'s own data is bound to '
            f'the old object — ask the user')


def get_link_zero_text(key, with_source):
    how = '' if with_source else ' with -ConfigPath'
    fix = get_language_link_fix(key) if key.startswith('Language.') else f'Restore the link: /cfe-borrow -Actualize{how}'
    return (f'18. {key}: ExtendedConfigurationObject (the link to the source object) is zero — '
            f'it matches nothing, so the platform loads the extension but does not apply it. {fix}')


def get_own_name_collisions(obj_file, prefix, ext_idx, src_idx):
    result = []
    try:
        doc = etree.parse(obj_file, etree.XMLParser(remove_blank_text=False))
    except Exception:
        return result
    obj_el = next((c for c in doc.getroot() if isinstance(c.tag, str)), None)
    co = next((c for c in obj_el if local_name(c) == 'ChildObjects'), None) if obj_el is not None else None
    if co is None:
        return result
    own_dir = os.path.join(os.path.dirname(obj_file), os.path.splitext(os.path.basename(obj_file))[0])
    keys = []
    for sub in co:
        if not isinstance(sub.tag, str):
            continue
        if local_name(sub) in ('Form', 'Template'):
            f_name = (sub.text or '').strip()
            if not f_name:
                continue
            f_file = os.path.join(own_dir, NESTED_FILE_DIRS[local_name(sub)], f'{f_name}.xml')
            if not os.path.isfile(f_file):
                continue
            try:
                f_doc = etree.parse(f_file, etree.XMLParser(remove_blank_text=False))
            except Exception:
                continue
            has_ext = has_adopted = False
            for el in f_doc.getroot().iter():
                if local_name(el) == 'ExtendedConfigurationObject':
                    has_ext = True
                if local_name(el) == 'ObjectBelonging' and (el.text or '').strip() == 'Adopted':
                    has_adopted = True
            if has_ext or has_adopted:
                continue
            keys.append(f'{prefix}.{local_name(sub)}.{f_name}')
            continue
        if local_name(sub) not in ('Attribute', 'TabularSection', 'EnumValue', 'Command'):
            continue
        name_node = None
        for c in sub:
            if local_name(c) == 'Properties':
                name_node = next((x for x in c if local_name(x) == 'Name'), None)
        if name_node is None:
            continue
        name = (name_node.text or '').strip()
        k = f'{prefix}.{local_name(sub)}.{name}'
        keys.append(k)
        if local_name(sub) != 'TabularSection' or ci_get(ext_idx, k) is None:
            continue
        cols = next((c for c in sub if local_name(c) == 'ChildObjects'), None)
        if cols is not None:
            for col in cols:
                if local_name(col) != 'Attribute':
                    continue
                cn = None
                for c in col:
                    if local_name(c) == 'Properties':
                        cn = next((x for x in c if local_name(x) == 'Name'), None)
                if cn is not None:
                    keys.append(f'{k}.Attribute.{(cn.text or "").strip()}')
    src_ci = {k.lower(): k for k in src_idx}
    ext_ci = {k.lower(): k for k in ext_idx}
    for k in keys:
        if k.lower() in ext_ci:
            continue
        if k.lower() in src_ci:
            result.append({'own': k, 'src': src_ci[k.lower()]})
    return result


def get_md_prop_states(el):
    states = {}
    for c in el:
        if local_name(c) != 'InternalInfo':
            continue
        for ps in c:
            if local_name(ps) != 'PropertyState':
                continue
            p = s = None
            for x in ps:
                if local_name(x) == 'Property':
                    p = x
                elif local_name(x) == 'State':
                    s = x
            if p is not None and s is not None:
                states[(p.text or '').strip()] = (s.text or '').strip()
    return states


def get_norm_outer_xml(node):
    text = etree.tostring(node, encoding='unicode')
    text = re.sub(r'\s+xmlns(?::\w+)?="[^"]*"', '', text)
    return re.sub(r'>\s+<', '><', text).strip()


def get_type_desc(type_node):
    types, quals = [], {}
    for c in type_node:
        if not isinstance(c.tag, str):
            continue
        name = local_name(c)
        if name in ('Type', 'TypeSet', 'TypeId'):
            types.append(f'{name}|{(c.text or "").strip()}')
        elif name.endswith('Qualifiers'):
            quals[name] = get_norm_outer_xml(c)
    return {'types': types, 'quals': quals}


def format_type_desc(type_node):
    parts = []
    for c in type_node:
        if not isinstance(c.tag, str) or local_name(c) not in ('Type', 'TypeSet', 'TypeId'):
            continue
        v = (c.text or '').strip()
        if v == 'xs:string':
            l = type_node.find('StringQualifiers/Length', {'': ''})
            if l is None:
                for q in type_node:
                    if local_name(q) == 'StringQualifiers':
                        l = next((x for x in q if local_name(x) == 'Length'), None)
            v = f'String({(l.text or "").strip()})' if l is not None else 'String'
        elif v == 'xs:decimal':
            dg = fd = None
            for q in type_node:
                if local_name(q) == 'NumberQualifiers':
                    dg = next((x for x in q if local_name(x) == 'Digits'), None)
                    fd = next((x for x in q if local_name(x) == 'FractionDigits'), None)
            v = f'Number({(dg.text or "").strip()},{((fd.text or "0").strip() if fd is not None else 0)})' if dg is not None else 'Number'
        elif v == 'xs:boolean':
            v = 'Boolean'
        elif v == 'xs:dateTime':
            v = 'Date'
        else:
            v = re.sub(r'^\w+:', '', v)
        parts.append(v)
    return ', '.join(parts)


def test_type_part_fits(part, src, exact):
    if exact and len(part['types']) != len(src['types']):
        return False
    for t in part['types']:
        if t not in src['types']:
            return False
        kind = QUAL_KIND_BY_TYPE.get(t)
        if kind and kind in part['quals'] and part['quals'][kind] != src['quals'].get(kind):
            return False
        if kind and exact and (kind in part['quals']) != (kind in src['quals']):
            return False
    return True


ADOPTED_CACHE = {}


def test_object_adopted(config_dir, type_name, obj_name):
    """Whether the configuration object under `config_dir` is a borrowed one.

    Uses the extension-side descriptor's ObjectBelonging, cached per `Type.Name` —
    the same helper the PowerShell canon shares between checks 15 and 21.
    """
    key = f'{type_name}.{obj_name}'
    if key in ADOPTED_CACHE:
        return ADOPTED_CACHE[key]
    ADOPTED_CACHE[key] = False
    if type_name in CHILD_TYPE_DIR_MAP:
        obj_path = os.path.join(config_dir, CHILD_TYPE_DIR_MAP[type_name], f'{obj_name}.xml')
        if os.path.isfile(obj_path):
            try:
                o_doc = etree.parse(obj_path, etree.XMLParser(remove_blank_text=False))
                ob = o_doc.getroot().find(
                    f'.//md:{type_name}/md:Properties/md:ObjectBelonging', NS)
                if ob is not None and (ob.text or '') == 'Adopted':
                    ADOPTED_CACHE[key] = True
            except Exception:
                pass
    return ADOPTED_CACHE[key]


def get_md_element_map(obj_file, key):
    mp = {}
    if not os.path.isfile(obj_file):
        return mp
    try:
        doc = etree.parse(obj_file, etree.XMLParser(remove_blank_text=False))
    except Exception:
        return mp
    obj_el = next((c for c in doc.getroot() if isinstance(c.tag, str)), None)
    if obj_el is None:
        return mp
    mp[key] = obj_el
    stack = [(obj_el, key)]
    while stack:
        cur, cur_key = stack.pop()
        co = next((c for c in cur if local_name(c) == 'ChildObjects'), None)
        if co is None:
            continue
        for sub in co:
            if not isinstance(sub.tag, str):
                continue
            n = None
            for c in sub:
                if local_name(c) == 'Properties':
                    n = next((x for x in c if local_name(x) == 'Name'), None)
            if n is None:
                continue
            k = f'{cur_key}.{local_name(sub)}.{(n.text or "").strip()}'
            mp[k] = sub
            stack.append((sub, k))
    return mp


def compare_adopted_properties(r, key, ext_el, src_el):
    ok = True
    ep = next((c for c in ext_el if local_name(c) == 'Properties'), None)
    sp = next((c for c in src_el if local_name(c) == 'Properties'), None)
    if ep is None or sp is None:
        return True
    states = get_md_prop_states(ext_el)
    hint = 'refresh with /cfe-borrow (report: -Check)'
    for c in ep:
        if not isinstance(c.tag, str):
            continue
        prop = local_name(c)
        if prop in ('ObjectBelonging', 'Name', 'Comment', 'ExtendedConfigurationObject'):
            continue
        state = states.get(prop)
        no_override = ''
        if state == 'Extended' and prop in NO_OVERRIDE_PROPS:
            no_override = (' — override mode is not supported for this property: the platform '
                           'accepts it once, drops it on dump, and the next load fails')
            state = None
        if state == 'Extended' and prop != 'Type':
            continue
        if prop in ADDITIVE_PROPS:
            continue
        s = next((x for x in sp if local_name(x) == prop), None)
        if s is None:
            continue
        if prop not in CONTROLLED_PROPS:
            if get_norm_outer_xml(c) != get_norm_outer_xml(s):
                r.warn(f'18. {key}: {prop} ({(c.text or "").strip()}) differs from the source '
                       f'configuration ({(s.text or "").strip()}) — not a known controlled property: '
                       f'if the platform controls it, the extension is not applied')
            continue
        if prop == 'Owners':
            src_items = [(x.text or '').strip() for x in s if isinstance(x.tag, str)]
            prop_ok = True
            for it in (x for x in c if isinstance(x.tag, str)):
                if (it.text or '').strip() not in src_items:
                    r.error(f'18. {key}: owner {(it.text or "").strip()} is declared in the extension '
                            f'but not in the source configuration — the platform rejects the extension '
                            f'(«Значение контролируемого свойства Владельцы не совпадает»); {hint}')
                    ok = prop_ok = False
            continue
        if prop == 'Type':
            sd = get_type_desc(s)
            xsi_type = c.get('{http://www.w3.org/2001/XMLSchema-instance}type') or ''
            if state == 'MultiState' or 'ExtendedProperty' in xsi_type:
                prop_ok = True
                for part in c:
                    if not isinstance(part.tag, str) or local_name(part) not in ('CheckValue', 'NotifyValue'):
                        continue
                    if not test_type_part_fits(get_type_desc(part), sd, False):
                        label = 'check' if local_name(part) == 'CheckValue' else 'notify'
                        r.error(f'18. {key}: Type ({label} part) {format_type_desc(part)} does not '
                                f'match the source configuration ({format_type_desc(s)}) — the platform '
                                f'loads the extension but does not apply it («Значение контролируемого '
                                f'свойства Тип не совпадает»); {hint}')
                        ok = prop_ok = False
                if prop_ok:
                    CHECK18_PROPS['n'] += 1
                continue
            if not test_type_part_fits(get_type_desc(c), sd, True):
                r.error(f'18. {key}: Type {format_type_desc(c)} differs from the source configuration '
                        f'({format_type_desc(s)}) — the platform loads the extension but does not apply '
                        f'it («Значение контролируемого свойства Тип не совпадает»); {hint}')
                ok = False
            else:
                CHECK18_PROPS['n'] += 1
            continue
        if get_norm_outer_xml(c) == get_norm_outer_xml(s):
            CHECK18_PROPS['n'] += 1
            continue
        was, now = (c.text or '').strip(), (s.text or '').strip()
        if state == 'Notify':
            r.warn(f'18. {key}: {prop} ({was}) differs from the source configuration ({now}), mode '
                   f'Notify — the extension is applied, the applicability check reports the mismatch; {hint}')
        elif no_override:
            r.error(f'18. {key}: {prop} ({was}) differs from the source configuration ({now})'
                    f'{no_override} («Значение контролируемого свойства … не совпадает»); {hint}')
            ok = False
        else:
            r.error(f'18. {key}: {prop} ({was}) differs from the source configuration ({now}) — the '
                    f'platform loads the extension but does not apply it («Значение контролируемого '
                    f'свойства … не совпадает»); {hint}')
            ok = False
    return ok


def get_rel_files(directory, rel=''):
    out = []
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return out
    files = [n for n in names if os.path.isfile(os.path.join(directory, n))]
    dirs = [n for n in names if os.path.isdir(os.path.join(directory, n))]
    for n in files:
        out.append(((f'{rel}/{n}' if rel else n), os.path.join(directory, n)))
    for d in dirs:
        out.extend(get_rel_files(os.path.join(directory, d), (f'{rel}/{d}' if rel else d)))
    return out


def build_extension_model(config_dir, child_obj_node):
    """Extension objects as the platform describes them in the extension: own and
    borrowed attributes/TS/columns, owners and types, plus every form text."""
    ext_index, ext_listed, forms_with_text, form_list = {}, {}, [], []
    for child in child_obj_node:
        if not isinstance(child.tag, str):
            continue
        type_name = local_name(child)
        if type_name == 'Language' or type_name not in CHILD_TYPE_DIR_MAP:
            continue
        child_name = (child.text or '').strip()
        ext_listed[f'{type_name}.{child_name}'] = True
        dir_name = CHILD_TYPE_DIR_MAP[type_name]
        obj_dir = os.path.join(config_dir, dir_name)
        obj_file = os.path.join(obj_dir, f'{child_name}.xml')
        if type_name == 'CommonForm':
            form_xml = os.path.join(config_dir, dir_name, child_name, 'Ext', 'Form.xml')
            if os.path.isfile(form_xml):
                form_list.append({'type_name': type_name, 'obj_name': child_name,
                                  'form_name': child_name, 'dir_name': dir_name})
        if not os.path.isfile(obj_file):
            continue
        try:
            doc = etree.parse(obj_file, etree.XMLParser(remove_blank_text=False))
        except Exception:
            continue
        obj_el = next((c for c in doc.getroot() if isinstance(c.tag, str)), None)
        if obj_el is None:
            continue
        names, ts_columns = {}, {}
        co = next((c for c in obj_el if local_name(c) == 'ChildObjects'), None)
        if co is not None:
            for sub in co:
                if not isinstance(sub.tag, str) or local_name(sub) not in (
                        'Attribute', 'Dimension', 'Resource', 'TabularSection',
                        'AddressingAttribute', 'AccountingFlag', 'ExtDimensionAccountingFlag'):
                    continue
                name_node = None
                for c in sub:
                    if local_name(c) == 'Properties':
                        name_node = next((x for x in c if local_name(x) == 'Name'), None)
                if name_node is None:
                    continue
                nm = (name_node.text or '').strip()
                names[nm.lower()] = get_md_type_list(sub)
                if local_name(sub) != 'TabularSection':
                    continue
                cols = {}
                sub_co = next((c for c in sub if local_name(c) == 'ChildObjects'), None)
                if sub_co is not None:
                    for col in sub_co:
                        if local_name(col) != 'Attribute':
                            continue
                        cn = None
                        for c in col:
                            if local_name(c) == 'Properties':
                                cn = next((x for x in c if local_name(x) == 'Name'), None)
                        if cn is not None:
                            cols[(cn.text or '').strip().lower()] = get_md_type_list(col)
                ts_columns[nm.lower()] = cols
        owners = []
        props = next((c for c in obj_el if local_name(c) == 'Properties'), None)
        if props is not None:
            for x in props:
                if local_name(x) == 'Owners':
                    owners = [(i.text or '').strip() for i in x if isinstance(i.tag, str)]
        ext_dim = max_ext = None
        if props is not None:
            ext_dim = next((x for x in props if local_name(x) == 'ExtDimensionTypes'), None)
            max_ext = next((x for x in props if local_name(x) == 'MaxExtDimensionCount'), None)
        types = get_md_type_list(obj_el) if type_name == 'DefinedType' else []
        ext_index[f'{type_name}.{child_name}'] = {
            'names': names, 'ts_columns': ts_columns, 'owners': owners,
            'ext_dim_types': bool(ext_dim is not None and (ext_dim.text or '').strip()
                                  and max_ext is not None and (max_ext.text or '').strip()),
            'types': types,
        }
        if co is not None:
            for sub in co:
                if local_name(sub) != 'Form' or not isinstance(sub.tag, str):
                    continue
                form_name = (sub.text or '').strip()
                if form_name:
                    form_list.append({'type_name': type_name, 'obj_name': child_name,
                                      'form_name': form_name, 'dir_name': dir_name})
    for fi in form_list:
        form_xml = os.path.join(config_dir, fi['dir_name'], fi['obj_name'], 'Forms',
                               fi['form_name'], 'Ext', 'Form.xml')
        if fi['type_name'] == 'CommonForm':
            form_xml = os.path.join(config_dir, fi['dir_name'], fi['obj_name'], 'Ext', 'Form.xml')
        if not os.path.isfile(form_xml):
            continue
        try:
            with open(form_xml, encoding='utf-8-sig', errors='replace') as fh:
                raw = fh.read()
        except OSError:
            continue
        rel = f"{fi['type_name']}.{fi['obj_name']}"
        if fi['type_name'] == 'CommonForm':
            ctx = f"{fi['type_name']}.{fi['obj_name']}"
        else:
            ctx = f"{fi['type_name']}.{fi['obj_name']}.Form.{fi['form_name']}"
        forms_with_text.append({'raw': raw, 'ctx': ctx,
                                'form_rel': os.path.relpath(os.path.dirname(os.path.dirname(form_xml)),
                                                            config_dir).replace('\\', '/')})
    return ext_index, ext_listed, forms_with_text


# Local read-only hardening: -OutFile is a report, never a metadata mutation. The
# canonical .ps1 writes wherever it is told; this port refuses an output that lands
# inside the validated extension or the -ConfigPath source tree, or that is a
# symlink/hardlink to a file there. An ordinary external file is still allowed.
def _norm_host_path(path):
    return os.path.normcase(os.path.realpath(path))


def _path_within(root, target):
    root_norm = _norm_host_path(root)
    target_norm = _norm_host_path(target)
    try:
        return os.path.commonpath([root_norm, target_norm]) == root_norm
    except ValueError:
        return False


def _tree_inodes(root):
    found = set()
    if not os.path.isdir(root):
        return found
    for dirpath, dirs, files in os.walk(root):
        for name in files:
            try:
                st = os.stat(os.path.join(dirpath, name))
            except OSError:
                continue
            found.add((st.st_dev, st.st_ino))
    return found


def output_path_conflict(out_file, roots):
    """Why -OutFile must not be written, or None when it is an ordinary report."""
    if not out_file:
        return None
    out_abs = os.path.abspath(out_file)
    for root in roots:
        if not root:
            continue
        if _path_within(root, out_abs):
            return f'-OutFile points inside the validated tree: {out_abs}'
    if os.path.exists(out_abs):
        try:
            st = os.stat(out_abs)
        except OSError:
            return None
        for root in roots:
            if root and (st.st_dev, st.st_ino) in _tree_inodes(root):
                return (f'-OutFile is a hardlink/symlink to a file of the validated tree: '
                        f'{out_abs}')
    return None


class Reporter:
    def __init__(self, max_errors, detailed=False):
        self.errors = 0
        self.warnings = 0
        self.ok_count = 0
        self.stopped = False
        self.max_errors = max_errors
        self.detailed = detailed
        self.lines = []
        self.obj_name = '(unknown)'
        # Local: roots whose files -OutFile must never overwrite (extension and -ConfigPath).
        self.protected_roots = []

    def out(self, msg=''):
        self.lines.append(msg)

    def ok(self, msg):
        self.ok_count += 1
        if self.detailed:
            self.lines.append(f'[OK]    {msg}')

    def error(self, msg):
        self.errors += 1
        self.lines.append(f'[ERROR] {msg}')
        if self.errors >= self.max_errors:
            self.stopped = True

    def warn(self, msg):
        self.warnings += 1
        self.lines.append(f'[WARN]  {msg}')

    def text(self):
        return '\r\n'.join(self.lines) + '\r\n'

    def finalize(self, out_file):
        # Local read-only guard; the .ps1 would overwrite anything it is pointed at.
        conflict = output_path_conflict(out_file, self.protected_roots)
        if conflict:
            print(f'[ERROR] {conflict} — refusing to write the report; choose a path outside '
                  f'the extension and the source configuration', file=sys.stderr)
            sys.exit(1)
        checks = self.ok_count + self.errors + self.warnings
        if self.errors == 0 and self.warnings == 0 and not self.detailed:
            result = f'=== Validation OK: Extension.{self.obj_name} ({checks} checks) ==='
        else:
            self.out('')
            if self.stopped and self.errors >= self.max_errors:
                self.out(f'Stopped after {self.max_errors} errors. Fix and re-run.')
            self.out(f'=== Result: {self.errors} errors, {self.warnings} warnings ({checks} checks) ===')
            result = self.text()

        print(result, end='' if '\r\n' in result else '\n')

        if out_file:
            with open(out_file, 'w', encoding='utf-8-sig', newline='') as f:
                f.write(result)
            print(f'Written to: {out_file}')


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        description='Validate 1C configuration extension XML structure (CFE)', allow_abbrev=False
    )
    parser.add_argument('-ExtensionPath', '-Path', dest='ExtensionPath', required=True)
    parser.add_argument('-Detailed', action='store_true')
    parser.add_argument('-MaxErrors', dest='MaxErrors', type=int, default=30)
    parser.add_argument('-OutFile', dest='OutFile', default='')
    parser.add_argument('-ConfigPath', dest='ConfigPath', default='')
    args = parser.parse_args()

    extension_path = args.ExtensionPath
    max_errors = args.MaxErrors
    out_file = args.OutFile

    # --- Resolve path ---
    if not os.path.isabs(extension_path):
        extension_path = os.path.join(os.getcwd(), extension_path)

    if os.path.isdir(extension_path):
        candidate = os.path.join(extension_path, 'Configuration.xml')
        if os.path.exists(candidate):
            extension_path = candidate
        else:
            print(f'[ERROR] No Configuration.xml found in directory: {extension_path}')
            sys.exit(1)

    if not os.path.exists(extension_path):
        print(f'[ERROR] File not found: {extension_path}')
        sys.exit(1)

    resolved_path = os.path.abspath(extension_path)
    config_dir = os.path.dirname(resolved_path)

    if out_file and not os.path.isabs(out_file):
        out_file = os.path.join(os.getcwd(), out_file)

    r = Reporter(max_errors, detailed=args.Detailed)

    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "_common"))
    import foreign_hint  # noqa: E402
    _foreign = foreign_hint.file_hint(resolved_path)
    if _foreign is not None and _foreign["skill"] != "cfe-validate":
        r.error(_foreign["error"])
        r.finalize(out_file)
        sys.exit(1)
    # Local: both trees are read-only for this validator, including through -OutFile.
    r.protected_roots = [config_dir]
    if args.ConfigPath:
        r.protected_roots.append(source_config_root(args.ConfigPath))
    r.out('')

    # --- 1. Parse XML ---
    xml_doc = None
    try:
        xml_parser = etree.XMLParser(remove_blank_text=False)
        xml_doc = etree.parse(resolved_path, xml_parser)
    except etree.XMLSyntaxError as e:
        r.lines.insert(0, '=== Validation: Extension (parse failed) ===')
        r.out('')
        r.error(f'1. XML parse failed: {e}')
        r.finalize(out_file)
        sys.exit(1)

    root = xml_doc.getroot()

    # --- Check 1: Root structure ---
    check1_ok = True
    root_local = etree.QName(root.tag).localname
    root_ns = etree.QName(root.tag).namespace or ''

    if root_local != 'MetaDataObject':
        r.error(f"1. Root element is '{root_local}', expected 'MetaDataObject'")
        r.finalize(out_file)
        sys.exit(1)

    if root_ns != EXPECTED_NS:
        r.error(f"1. Root namespace is '{root_ns}', expected '{EXPECTED_NS}'")
        check1_ok = False

    version = root.get('version', '')
    version_rank = format_rank(version)
    FORMAT_VERIFIED_MIN = '2.17'
    FORMAT_VERIFIED_MAX = '2.21'
    if not version:
        r.warn('1. Missing version attribute on MetaDataObject')
    elif version_rank == 0:
        r.error(f"1. Malformed version '{version}' (expected N.N)")
    elif version_rank < format_rank(FORMAT_VERIFIED_MIN):
        r.warn(f"1. Format version '{version}' is below the tested range "
               f'{FORMAT_VERIFIED_MIN}-{FORMAT_VERIFIED_MAX} — skills were not verified on it')
    elif version_rank > format_rank(FORMAT_VERIFIED_MAX):
        r.warn(f"1. Format version '{version}' is above the tested range "
               f'{FORMAT_VERIFIED_MIN}-{FORMAT_VERIFIED_MAX} — skills were not verified on it')

    # Must have Configuration child
    cfg_node = None
    for child in root:
        if not isinstance(child.tag, str):
            continue
        if etree.QName(child.tag).localname == 'Configuration' and etree.QName(child.tag).namespace == EXPECTED_NS:
            cfg_node = child
            break

    if cfg_node is None:
        r.error('1. No <Configuration> element found inside MetaDataObject')
        r.finalize(out_file)
        sys.exit(1)

    # UUID
    cfg_uuid = cfg_node.get('uuid', '')
    if not cfg_uuid:
        r.error('1. Missing uuid on <Configuration>')
        check1_ok = False
    elif not GUID_PATTERN.match(cfg_uuid):
        r.error(f"1. Invalid uuid '{cfg_uuid}' on <Configuration>")
        check1_ok = False

    # Get name early for header
    props_node = cfg_node.find('md:Properties', NS)
    name_node = props_node.find('md:Name', NS) if props_node is not None else None
    obj_name = (name_node.text or '') if name_node is not None and name_node.text else '(unknown)'
    r.obj_name = obj_name

    r.lines.insert(0, f'=== Validation: Extension.{obj_name} ===')

    if check1_ok:
        r.ok(f'1. Root structure: MetaDataObject/Configuration, version {version}')

    if r.stopped:
        r.finalize(out_file)
        sys.exit(1)

    # --- Check 2: InternalInfo ---
    internal_info = cfg_node.find('md:InternalInfo', NS)
    check2_ok = True

    if internal_info is None:
        r.error('2. InternalInfo: missing')
    else:
        contained = internal_info.findall('xr:ContainedObject', NS)
        if len(contained) != 7:
            r.warn(f'2. InternalInfo: expected 7 ContainedObject, found {len(contained)}')

        found_class_ids = {}
        for co in contained:
            class_id_el = co.find('xr:ClassId', NS)
            object_id_el = co.find('xr:ObjectId', NS)

            if class_id_el is None or not (class_id_el.text or ''):
                r.error('2. ContainedObject missing ClassId')
                check2_ok = False
                continue

            cid = class_id_el.text
            if cid not in VALID_CLASS_IDS:
                r.error(f'2. Unknown ClassId: {cid}')
                check2_ok = False

            if cid in found_class_ids:
                r.error(f'2. Duplicate ClassId: {cid}')
                check2_ok = False
            found_class_ids[cid] = True

            if object_id_el is None or not (object_id_el.text or ''):
                r.error(f'2. ContainedObject missing ObjectId for ClassId {cid}')
                check2_ok = False
            elif not GUID_PATTERN.match(object_id_el.text):
                r.error(f"2. Invalid ObjectId '{object_id_el.text}' for ClassId {cid}")
                check2_ok = False

        missing_ids = [cid for cid in VALID_CLASS_IDS if cid not in found_class_ids]
        if len(missing_ids) > 0:
            r.warn(f'2. Missing ClassIds: {len(missing_ids)} of 7')

        if check2_ok:
            r.ok(f'2. InternalInfo: {len(contained)} ContainedObject, all ClassIds valid')

    if r.stopped:
        r.finalize(out_file)
        sys.exit(1)

    # --- Check 3: Extension-specific properties ---
    def_lang = ''

    if props_node is None:
        r.error('3. Properties block missing')
    else:
        check3_ok = True

        # ObjectBelonging = Adopted
        ob_node = props_node.find('md:ObjectBelonging', NS)
        ob_val = (ob_node.text or '') if ob_node is not None else ''
        if ob_val != 'Adopted':
            r.error(f"3. ObjectBelonging must be 'Adopted', got '{ob_val}'")
            check3_ok = False

        # Name
        if name_node is None or not (name_node.text or ''):
            r.error('3. Name is missing or empty')
            check3_ok = False
        else:
            name_val = name_node.text
            if not IDENT_PATTERN.match(name_val):
                r.error(f"3. Name '{name_val}' is not a valid 1C identifier")
                check3_ok = False

        # ConfigurationExtensionPurpose
        purpose_node = props_node.find('md:ConfigurationExtensionPurpose', NS)
        valid_purposes = ['Patch', 'Customization', 'AddOn']
        if purpose_node is None or not (purpose_node.text or ''):
            r.error('3. ConfigurationExtensionPurpose is missing')
            check3_ok = False
        elif purpose_node.text not in valid_purposes:
            r.error(f"3. ConfigurationExtensionPurpose '{purpose_node.text}' invalid (expected: Patch, Customization, AddOn)")
            check3_ok = False

        # NamePrefix
        prefix_node = props_node.find('md:NamePrefix', NS)
        if prefix_node is None or not (prefix_node.text or ''):
            r.warn('3. NamePrefix is empty')

        # KeepMappingToExtendedConfigurationObjectsByIDs
        keep_map_node = props_node.find('md:KeepMappingToExtendedConfigurationObjectsByIDs', NS)
        if keep_map_node is None:
            r.warn('3. KeepMappingToExtendedConfigurationObjectsByIDs is missing')

        # DefaultLanguage
        def_lang_node = props_node.find('md:DefaultLanguage', NS)
        def_lang = (def_lang_node.text or '') if def_lang_node is not None else ''

        if check3_ok:
            purpose_val = purpose_node.text if purpose_node is not None and purpose_node.text else '?'
            prefix_val = (prefix_node.text or '') if prefix_node is not None and prefix_node.text else '(empty)'
            r.ok(f'3. Extension properties: Name="{obj_name}", Purpose={purpose_val}, Prefix={prefix_val}')

    if r.stopped:
        r.finalize(out_file)
        sys.exit(1)

    # --- Check 4: Enum property values ---
    if props_node is not None:
        enum_checked = 0
        check4_ok = True

        for prop_name, allowed in VALID_ENUM_VALUES.items():
            prop_node = props_node.find(f'md:{prop_name}', NS)
            if prop_node is not None and prop_node.text:
                val = prop_node.text
                if val not in allowed:
                    r.error(f"4. Property '{prop_name}' has invalid value '{val}'")
                    check4_ok = False
                enum_checked += 1

        if check4_ok:
            r.ok(f'4. Property values: {enum_checked} enum properties checked')
    else:
        r.warn('4. No Properties block to check')

    if r.stopped:
        r.finalize(out_file)
        sys.exit(1)

    # --- Check 5: ChildObjects -- valid types, no duplicates, order ---
    child_obj_node = cfg_node.find('md:ChildObjects', NS)

    if child_obj_node is None:
        r.error('5. ChildObjects block missing')
    else:
        check5_ok = True
        total_count = 0
        child_object_index = {}
        duplicates = {}
        type_first_index = {}
        last_type_order = -1
        order_ok = True

        for child in child_obj_node:
            if not isinstance(child.tag, str):
                continue
            type_name = etree.QName(child.tag).localname
            obj_name_val = child.text or ''

            if type_name in CHILD_OBJECT_TYPES:
                type_idx = CHILD_OBJECT_TYPES.index(type_name)
            else:
                type_idx = -1

            if type_idx < 0:
                r.error(f"5. Unknown type '{type_name}' in ChildObjects")
                check5_ok = False
            else:
                if type_name not in type_first_index:
                    type_first_index[type_name] = type_idx
                    if type_idx < last_type_order:
                        r.warn(f"5. Type '{type_name}' is out of canonical order (after type at position {last_type_order})")
                        order_ok = False
                    last_type_order = type_idx

            if type_name not in child_object_index:
                child_object_index[type_name] = {}
            if obj_name_val in child_object_index[type_name]:
                dup_key = f'{type_name}.{obj_name_val}'
                if dup_key not in duplicates:
                    r.error(f'5. Duplicate: {dup_key}')
                    duplicates[dup_key] = True
                    check5_ok = False
            else:
                child_object_index[type_name][obj_name_val] = True

            total_count += 1

        type_count = len(child_object_index)
        if check5_ok:
            order_info = ', order correct' if order_ok else ''
            r.ok(f'5. ChildObjects: {type_count} types, {total_count} objects{order_info}')

    if r.stopped:
        r.finalize(out_file)
        sys.exit(1)

    # --- Check 6: DefaultLanguage references existing Language in ChildObjects ---
    if def_lang and child_obj_node is not None:
        lang_name = def_lang
        if lang_name.startswith('Language.'):
            lang_name = lang_name[9:]

        found = False
        for child in child_obj_node:
            if not isinstance(child.tag, str):
                continue
            if etree.QName(child.tag).localname == 'Language' and (child.text or '') == lang_name:
                found = True
                break

        if found:
            r.ok(f'6. DefaultLanguage "{def_lang}" found in ChildObjects')
        else:
            r.error(f'6. DefaultLanguage "{def_lang}" not found in ChildObjects')
    else:
        if not def_lang:
            r.warn('6. Cannot check DefaultLanguage (empty)')
        else:
            r.warn('6. Cannot check DefaultLanguage (no ChildObjects)')

    if r.stopped:
        r.finalize(out_file)
        sys.exit(1)

    # --- Check 7: Language files exist ---
    if child_obj_node is not None:
        lang_names = []
        for child in child_obj_node:
            if not isinstance(child.tag, str):
                continue
            if etree.QName(child.tag).localname == 'Language':
                lang_names.append(child.text or '')

        if len(lang_names) > 0:
            exist_count = 0
            for ln in lang_names:
                lang_file = os.path.join(config_dir, 'Languages', ln + '.xml')
                if os.path.exists(lang_file):
                    exist_count += 1
                else:
                    r.warn(f'7. Language file missing: Languages/{ln}.xml')
            if exist_count == len(lang_names):
                r.ok(f'7. Language files: {exist_count}/{len(lang_names)} exist')
        else:
            r.warn('7. No Language entries in ChildObjects')
    else:
        r.warn('7. Cannot check language files (no ChildObjects)')

    if r.stopped:
        r.finalize(out_file)
        sys.exit(1)

    # --- Check 8: Object directories exist ---
    if child_obj_node is not None:
        dirs_to_check = {}
        for child in child_obj_node:
            if not isinstance(child.tag, str):
                continue
            type_name = etree.QName(child.tag).localname
            if type_name == 'Language':
                continue
            if type_name in CHILD_TYPE_DIR_MAP:
                dir_name = CHILD_TYPE_DIR_MAP[type_name]
                dirs_to_check[dir_name] = dirs_to_check.get(dir_name, 0) + 1

        missing_dirs = []
        for dir_name, count in dirs_to_check.items():
            dir_path = os.path.join(config_dir, dir_name)
            if not os.path.isdir(dir_path):
                missing_dirs.append(f'{dir_name} ({count} objects)')

        if len(missing_dirs) == 0:
            r.ok(f'8. Object directories: {len(dirs_to_check)} directories, all exist')
        else:
            for md in missing_dirs:
                r.warn(f'8. Missing directory: {md}')
    else:
        pass  # no ChildObjects

    if r.stopped:
        r.finalize(out_file)
        sys.exit(1)

    # --- Check 9: Borrowed objects validation + Check 10: Sub-items ---
    MD = NS['md']
    XR = NS['xr']
    GENERATED_TYPE_CATEGORIES = {
        'Catalog': ['Object', 'Ref', 'Selection', 'List', 'Manager'],
        'Document': ['Object', 'Ref', 'Selection', 'List', 'Manager'],
        'Enum': ['Ref', 'Manager', 'List'],
        'Constant': ['Manager', 'ValueManager', 'ValueKey'],
        'Report': ['Object', 'Manager'],
        'DataProcessor': ['Object', 'Manager'],
        'ExchangePlan': ['Object', 'Ref', 'Selection', 'List', 'Manager'],
        'Task': ['Object', 'Ref', 'Selection', 'List', 'Manager'],
        'BusinessProcess': ['Object', 'Ref', 'Selection', 'List', 'Manager', 'RoutePointRef'],
        'ChartOfCharacteristicTypes': ['Object', 'Ref', 'Selection', 'List', 'Manager',
                                       'Characteristic'],
        'ChartOfAccounts': ['Object', 'Ref', 'Selection', 'List', 'Manager',
                            'ExtDimensionTypes', 'ExtDimensionTypesRow'],
        'ChartOfCalculationTypes': ['Object', 'Ref', 'Selection', 'List', 'Manager',
                                    'DisplacingCalculationTypes',
                                    'DisplacingCalculationTypesRow', 'BaseCalculationTypes',
                                    'BaseCalculationTypesRow', 'LeadingCalculationTypes',
                                    'LeadingCalculationTypesRow'],
        'InformationRegister': ['Record', 'Manager', 'Selection', 'List', 'RecordSet',
                                'RecordKey', 'RecordManager'],
        'AccumulationRegister': ['Record', 'Manager', 'Selection', 'List', 'RecordSet',
                                 'RecordKey'],
        'AccountingRegister': ['Record', 'Manager', 'Selection', 'List', 'RecordSet',
                               'RecordKey', 'ExtDimensions'],
        'CalculationRegister': ['Record', 'Manager', 'Selection', 'List', 'RecordSet',
                                'RecordKey', 'Recalcs'],
        'DocumentJournal': ['Selection', 'List', 'Manager'],
        'Sequence': ['Record', 'Manager', 'RecordSet'],
        'FilterCriterion': ['Manager', 'List'],
        'SettingsStorage': ['Manager'],
        'ExternalDataSource': ['Manager', 'TablesManager', 'CubesManager'],
        'IntegrationService': ['Manager'],
        'WSReference': ['Manager'],
        'DefinedType': ['DefinedType'],
    }
    OWN_OBJECT_RESTRICTED = {'Sequence': 'Error', 'SettingsStorage': 'Error',
                             'CommonAttribute': 'Error', 'BusinessProcess': '8.3.25',
                             'Task': '8.3.25', 'DocumentJournal': '8.3.26'}
    OWN_CHILD_RESTRICTED = {
        'ChartOfCharacteristicTypes': 'Error', 'ChartOfAccounts': 'Error',
        'ChartOfCalculationTypes': 'Error', 'InformationRegister': 'Error',
        'AccumulationRegister': 'Error', 'AccountingRegister': 'Error',
        'CalculationRegister': 'Error', 'BusinessProcess': 'Since8325', 'Task': 'Since8325',
    }
    OWN_DATA_CHILD_TAGS = ('Attribute', 'TabularSection', 'Dimension', 'Resource',
                           'AccountingFlag', 'ExtDimensionAccountingFlag', 'AddressingAttribute')
    enum_values_index = {}
    form_list = []
    no_link_items = []

    def is_borrowed_sub_item(sub_item):
        """Check if sub-item has explicit borrowed metadata (ObjectBelonging or ExtendedConfigurationObject)."""
        sub_props = sub_item.find(f'{{{MD}}}Properties')
        if sub_props is None:
            return False
        sub_ob = sub_props.find(f'{{{MD}}}ObjectBelonging')
        if sub_ob is not None and (sub_ob.text or ''):
            return True
        sub_ext = sub_props.find(f'{{{MD}}}ExtendedConfigurationObject')
        return sub_ext is not None and bool(sub_ext.text or '')

    def validate_borrowed_sub_item(check_num, context, sub_type, sub_item):
        """Validate a borrowed Attribute/EnumValue/TabularSection sub-item."""
        sub_props = sub_item.find(f'{{{MD}}}Properties')
        if sub_props is None:
            r.error(f'{check_num}. {context}: {sub_type} missing Properties')
            return False
        ok = True
        sub_ob = sub_props.find(f'{{{MD}}}ObjectBelonging')
        if sub_ob is None or (sub_ob.text or '') != 'Adopted':
            r.error(f"{check_num}. {context}: {sub_type} ObjectBelonging must be 'Adopted'")
            ok = False
        sub_name = sub_props.find(f'{{{MD}}}Name')
        if sub_name is None or not (sub_name.text or ''):
            r.error(f'{check_num}. {context}: {sub_type} missing Name')
            ok = False
        sub_ext = sub_props.find(f'{{{MD}}}ExtendedConfigurationObject')
        sub_name_val = (sub_name.text or '') if sub_name is not None else '?'
        if sub_ext is None or not (sub_ext.text or ''):
            no_link_items.append(f'{context}.{sub_type}.{sub_name_val}')
        elif not GUID_PATTERN.match(sub_ext.text):
            r.error(f'{check_num}. {context}: {sub_type}.{sub_name_val} invalid ExtendedConfigurationObject')
            ok = False
        return ok

    if child_obj_node is not None:
        borrowed_count = 0
        borrowed_ok_count = 0
        check9_ok = True
        check10_ok = True
        sub_item_count = 0

        for child in child_obj_node:
            if r.stopped:
                break
            if not isinstance(child.tag, str):
                continue
            type_name = etree.QName(child.tag).localname
            child_name = (child.text or '').strip()
            if type_name == 'Language':
                continue

            if type_name not in CHILD_TYPE_DIR_MAP:
                continue
            dir_name = CHILD_TYPE_DIR_MAP[type_name]
            obj_file = os.path.join(config_dir, dir_name, child_name + '.xml')
            # A common form is the form itself: its Form.xml is checked by checks 11-14 too.
            if (type_name == 'CommonForm'
                    and os.path.isfile(os.path.join(config_dir, dir_name, child_name,
                                                    'Ext', 'Form.xml'))):
                form_list.append({'TypeName': type_name, 'ObjName': child_name,
                                  'FormName': child_name, 'DirName': dir_name,
                                  'IsCommon': True})

            if not os.path.exists(obj_file):
                continue

            # Parse object XML
            try:
                obj_parser = etree.XMLParser(remove_blank_text=False)
                obj_doc = etree.parse(obj_file, obj_parser)
            except Exception as e:
                r.warn(f'9. Cannot parse {dir_name}/{child_name}.xml: {e}')
                continue

            obj_root = obj_doc.getroot()

            # Find the object element (Catalog, Document, etc.)
            obj_el = None
            for c in obj_root:
                if isinstance(c.tag, str):
                    obj_el = c
                    break
            if obj_el is None:
                continue

            obj_props = obj_el.find(f'{{{MD}}}Properties')
            if obj_props is None:
                continue

            # --- Check 9: ObjectBelonging + ExtendedConfigurationObject ---
            ob_node = obj_props.find(f'{{{MD}}}ObjectBelonging')
            is_adopted = ob_node is not None and (ob_node.text or '') == 'Adopted'
            if is_adopted:
                borrowed_count += 1

                ext_obj = obj_props.find(f'{{{MD}}}ExtendedConfigurationObject')
                if ext_obj is None or not (ext_obj.text or ''):
                    no_link_items.append(f'{type_name}.{child_name}')
                    borrowed_ok_count += 1
                elif not GUID_PATTERN.match(ext_obj.text):
                    r.error(f"9. Borrowed {type_name}.{child_name}: invalid ExtendedConfigurationObject UUID '{ext_obj.text}'")
                    check9_ok = False
                else:
                    borrowed_ok_count += 1

                expected_cats = GENERATED_TYPE_CATEGORIES.get(type_name)
                if expected_cats:
                    obj_info = obj_el.find(f'{{{MD}}}InternalInfo')
                    found_cats = {}
                    if obj_info is not None:
                        for gt in obj_info.findall(f'{{{XR}}}GeneratedType'):
                            cat = gt.get('category')
                            if cat:
                                found_cats[cat] = True
                    missing_cats = [c for c in expected_cats if c not in found_cats]
                    if missing_cats:
                        word = 'y' if len(missing_cats) == 1 else 'ies'
                        r.error(f"9. Borrowed {type_name}.{child_name}: missing GeneratedType "
                                f"categor{word} {', '.join(missing_cats)}")
                        check9_ok = False
            else:
                own_obj_rule = OWN_OBJECT_RESTRICTED.get(type_name)
                if own_obj_rule == 'Error':
                    r.error(f'9. {type_name}.{child_name}: own object of this kind in an extension '
                            f'— the platform loads the extension but does not update the database '
                            f'(«Добавление дочерних объектов этого типа к заимствованным в '
                            f'расширениях недопустимо»)')
                    check9_ok = False
                elif own_obj_rule:
                    r.warn(f'9. {type_name}.{child_name}: own object of this kind — below platform '
                           f'{own_obj_rule} the database is not updated («Добавление дочерних '
                           f'объектов этого типа к заимствованным в расширениях недопустимо»)')

            # --- Check 10: Sub-items (Attribute, TabularSection, EnumValue, Form) ---
            obj_child_objects = obj_el.find(f'{{{MD}}}ChildObjects')

            # Own data sub-objects in a borrowed object of a kind where they are forbidden
            own_rule = OWN_CHILD_RESTRICTED.get(type_name) if is_adopted else None
            if own_rule and obj_child_objects is not None:
                own_found = []
                for oc in obj_child_objects:
                    if not isinstance(oc.tag, str) or etree.QName(oc.tag).localname not in OWN_DATA_CHILD_TAGS:
                        continue
                    oc_name = oc.find(f'{{{MD}}}Properties/{{{MD}}}Name')
                    oc_label = (f"{etree.QName(oc.tag).localname}."
                                f"{(oc_name.text or '').strip() if oc_name is not None else '?'}")
                    if not is_borrowed_sub_item(oc):
                        own_found.append(oc_label)
                        continue
                    if etree.QName(oc.tag).localname != 'TabularSection':
                        continue
                    for occ in oc.findall(f'{{{MD}}}ChildObjects/{{{MD}}}Attribute'):
                        if is_borrowed_sub_item(occ):
                            continue
                        occ_name = occ.find(f'{{{MD}}}Properties/{{{MD}}}Name')
                        own_found.append(f"{oc_label}.Attribute."
                                         f"{(occ_name.text or '').strip() if occ_name is not None else '?'}")
                for own_label in own_found:
                    if r.stopped:
                        break
                    if own_rule == 'Error':
                        r.error(f'10. {type_name}.{child_name}: own {own_label} in a borrowed '
                                f'object — the platform loads the extension but does not update '
                                f'the database («Добавление дочерних объектов этого типа к '
                                f'заимствованным в расширениях недопустимо»)')
                        check10_ok = False
                    else:
                        r.warn(f'10. {type_name}.{child_name}: own {own_label} in a borrowed '
                               f'object — below platform 8.3.25 the database is not updated '
                               f'(«Добавление дочерних объектов этого типа к заимствованным в '
                               f'расширениях недопустимо»)')

            if obj_child_objects is not None:
                ctx = f'{type_name}.{child_name}'
                for sub_item in obj_child_objects:
                    if r.stopped:
                        break
                    if not isinstance(sub_item.tag, str):
                        continue
                    sub_type = etree.QName(sub_item.tag).localname

                    if sub_type == 'Attribute':
                        if not is_borrowed_sub_item(sub_item):
                            continue
                        sub_item_count += 1
                        if not validate_borrowed_sub_item('10', ctx, 'Attribute', sub_item):
                            check10_ok = False

                    elif sub_type == 'TabularSection':
                        if not is_borrowed_sub_item(sub_item):
                            continue
                        sub_item_count += 1
                        if not validate_borrowed_sub_item('10', ctx, 'TabularSection', sub_item):
                            check10_ok = False
                        else:
                            # Check InternalInfo GeneratedTypes
                            ts_info = sub_item.find(f'{{{MD}}}InternalInfo')
                            ts_name_el = sub_item.find(f'{{{MD}}}Properties/{{{MD}}}Name')
                            ts_label = (ts_name_el.text or '?') if ts_name_el is not None else '?'
                            if ts_info is None:
                                r.error(f'10. {ctx}: TabularSection.{ts_label} missing InternalInfo')
                                check10_ok = False
                            else:
                                gt_nodes = ts_info.findall(f'{{{XR}}}GeneratedType')
                                has_ts = any(gt.get('category') == 'TabularSection' for gt in gt_nodes)
                                has_tsr = any(gt.get('category') == 'TabularSectionRow' for gt in gt_nodes)
                                if not has_ts or not has_tsr:
                                    r.error(f'10. {ctx}: TabularSection.{ts_label} missing GeneratedType (need TabularSection + TabularSectionRow)')
                                    check10_ok = False
                            # Recurse into TS ChildObjects/Attribute
                            ts_child_objs = sub_item.find(f'{{{MD}}}ChildObjects')
                            if ts_child_objs is not None:
                                for ts_attr in ts_child_objs:
                                    if not isinstance(ts_attr.tag, str):
                                        continue
                                    if etree.QName(ts_attr.tag).localname != 'Attribute':
                                        continue
                                    if not is_borrowed_sub_item(ts_attr):
                                        continue
                                    sub_item_count += 1
                                    if not validate_borrowed_sub_item(
                                            '10', f'{ctx}.TabularSection.{ts_label}',
                                            'Attribute', ts_attr):
                                        check10_ok = False

                    elif sub_type == 'EnumValue' and type_name == 'Enum':
                        if not is_borrowed_sub_item(sub_item):
                            continue
                        sub_item_count += 1
                        if validate_borrowed_sub_item('10', ctx, 'EnumValue', sub_item):
                            ev_name = sub_item.find(f'{{{MD}}}Properties/{{{MD}}}Name')
                            if ev_name is not None and (ev_name.text or ''):
                                enum_values_index.setdefault(child_name, {})[ev_name.text] = True
                        else:
                            check10_ok = False

                    elif sub_type == 'Form':
                        form_name = (sub_item.text or '').strip()
                        if form_name:
                            form_meta_file = os.path.join(config_dir, dir_name, child_name,
                                                         'Forms', form_name + '.xml')
                            if not os.path.exists(form_meta_file):
                                r.error(f'10. {ctx}: Form.{form_name} metadata file missing')
                                check10_ok = False
                            form_list.append({
                                'TypeName': type_name, 'ObjName': child_name,
                                'FormName': form_name, 'DirName': dir_name,
                                'IsCommon': False,
                            })
                            sub_item_count += 1

            if r.stopped:
                break

        if check9_ok:
            if borrowed_count == 0:
                r.ok('9. Borrowed objects: none found')
            else:
                r.ok(f'9. Borrowed objects: {borrowed_ok_count}/{borrowed_count} validated')

        if sub_item_count == 0:
            r.ok('10. Sub-items: none found')
        elif check10_ok:
            r.ok(f'10. Sub-items: {sub_item_count} validated (Attributes, TabularSections, EnumValues, Forms)')

    if r.stopped:
        r.finalize(out_file)
        sys.exit(1)

    # --- Check 11: Borrowed form structure ---
    borrowed_forms_with_tree = []
    check11_ok = True
    form_count = 0

    for fi in form_list:
        if r.stopped:
            break
        form_count += 1
        is_common = fi.get('IsCommon', False)
        form_rel = (f"{fi['DirName']}/{fi['ObjName']}" if is_common
                    else f"{fi['DirName']}/{fi['ObjName']}/Forms/{fi['FormName']}")
        form_base = os.path.join(config_dir, *form_rel.split('/'))
        form_meta_file = os.path.join(os.path.dirname(form_base), fi['FormName'] + '.xml')
        form_xml_file = os.path.join(form_base, 'Ext', 'Form.xml')
        module_bsl_file = os.path.join(form_base, 'Ext', 'Form', 'Module.bsl')
        ctx = (f"{fi['TypeName']}.{fi['ObjName']}" if is_common
               else f"{fi['TypeName']}.{fi['ObjName']}.Form.{fi['FormName']}")
        owner_key = '' if is_common else f"{fi['TypeName']}.{fi['ObjName']}"

        is_borrowed = False
        if os.path.exists(form_meta_file):
            try:
                fm_doc = etree.parse(form_meta_file, etree.XMLParser(remove_blank_text=False))
                fm_root = fm_doc.getroot()
                fm_el = None
                for c in fm_root:
                    if isinstance(c.tag, str):
                        fm_el = c
                        break
                if fm_el is not None:
                    fm_props = fm_el.find(f'{{{MD}}}Properties')
                    if fm_props is not None:
                        fm_ob = fm_props.find(f'{{{MD}}}ObjectBelonging')
                        is_borrowed = fm_ob is not None and (fm_ob.text or '') == 'Adopted'
                        # A common form's descriptor is the object itself; check 9 already read it.
                        if is_borrowed and not is_common:
                            fm_ext = fm_props.find(f'{{{MD}}}ExtendedConfigurationObject')
                            if fm_ext is None:
                                no_link_items.append(ctx)
                            elif not GUID_PATTERN.match(fm_ext.text or ''):
                                r.error(f'11. {ctx}: invalid ExtendedConfigurationObject')
                                check11_ok = False
                        fm_type = fm_props.find(f'{{{MD}}}FormType')
                        if fm_type is not None and (fm_type.text or '') != 'Managed':
                            r.error(f"11. {ctx}: FormType must be 'Managed', got '{fm_type.text}'")
                            check11_ok = False
            except Exception as e:
                r.warn(f'11. {ctx}: Cannot parse metadata: {e}')

        if not os.path.exists(form_xml_file):
            r.error(f'11. {ctx}: Ext/Form.xml missing')
            check11_ok = False
            continue

        # Only an own form must carry a module file; a borrowed form gets none until it has code.
        if not is_borrowed and not os.path.exists(module_bsl_file):
            r.warn(f'11. {ctx}: Ext/Form/Module.bsl missing')

        try:
            with open(form_xml_file, 'r', encoding='utf-8-sig') as f:
                form_raw_text = f.read()
        except OSError as e:
            r.warn(f'11. {ctx}: Cannot read Ext/Form.xml: {e}')
            continue

        # Local fail-closed: the .ps1 only reads Form.xml as text; a body that is not
        # well-formed XML would otherwise be judged by regexes alone and pass silently.
        try:
            etree.parse(form_xml_file, etree.XMLParser(remove_blank_text=False))
        except Exception as e:
            r.warn(f'11. {ctx}: Ext/Form.xml is not well-formed XML: {e}')

        if '<BaseForm' in form_raw_text:
            if not re.search(r'<BaseForm[^>]+version=', form_raw_text):
                r.warn(f'11. {ctx}: <BaseForm> missing version attribute')
            borrowed_forms_with_tree.append({
                'Path': form_xml_file, 'RawText': form_raw_text, 'Context': ctx,
                'OwnerKey': owner_key,
            })

    if form_count == 0:
        r.ok('11. Borrowed forms: none found')
    elif check11_ok:
        bf_count = len(borrowed_forms_with_tree)
        r.ok(f'11. Borrowed forms: {form_count} validated ({bf_count} with BaseForm)')

    if no_link_items:
        shown = ', '.join(no_link_items[:5])
        if len(no_link_items) > 5:
            shown += ', …'
        r.warn(f'9. {len(no_link_items)} borrowed element(s) without '
               f'ExtendedConfigurationObject ({shown}), the link to the source object: the '
               f'platform binds them by name only — if the source object is deleted and recreated '
               f'under the same name, the extension silently binds to the new one. Restore the '
               f'link: /cfe-borrow -Actualize')

    if r.stopped:
        r.finalize(out_file)
        sys.exit(1)

    # --- Check 12: Form dependency references ---
    PLATFORM_STYLE_ITEMS = {
        'TableHeaderBackColor', 'AccentColor', 'NormalTextFont',
        'FormBackColor', 'ToolTipBackColor', 'BorderColor',
        'FieldBackColor', 'FieldTextColor', 'ButtonBackColor',
        'ButtonTextColor', 'AlternateRowColor', 'SpecialTextColor',
        'TextFont', 'ImportantColor', 'FormTextColor',
        'SmallTextFont', 'ExtraLargeTextFont', 'LargeTextFont',
        'NormalTextColor', 'GroupHeaderBackColor', 'GroupHeaderFont',
        'ErrorColor', 'SuccessColor', 'WarningColor',
        'FieldSelectionBackColor', 'ReportGroup1BackColor', 'ReportGroup2BackColor',
    }
    check12_ok = True
    dep_check_count = 0
    ext_index, _ext_listed12, _forms12 = build_extension_model(config_dir, child_obj_node)

    for bf in borrowed_forms_with_tree:
        if r.stopped:
            break
        raw = bf['RawText']
        ctx = bf['Context']
        missing_errors = []
        missing_items = []

        # CommonPicture references (platform pictures are StdPicture.*)
        cp_refs = {}
        for m in re.finditer(r'<xr:Ref>CommonPicture\.(\w+)</xr:Ref>', raw):
            cp_refs[m.group(1)] = True
        cp_index = child_object_index.get('CommonPicture', {})
        for cp_name in cp_refs:
            dep_check_count += 1
            if cp_name not in cp_index:
                missing_errors.append(f'CommonPicture.{cp_name}')

        # StyleItem references (a Latin platform name vs. the configuration's own)
        si_refs = {}
        for m in re.finditer(r'style:([A-Za-z\u0410-\u044F\u0401\u0451_][A-Za-z0-9\u0410-\u044F\u0401\u0451_]*)', raw):
            si_refs[m.group(1)] = True
        si_index = child_object_index.get('StyleItem', {})
        for si_name in si_refs:
            dep_check_count += 1
            if si_name in PLATFORM_STYLE_ITEMS:
                continue
            if si_name not in si_index:
                missing_errors.append(f'StyleItem.{si_name}')

        # Enum DesignTimeRef references
        enum_refs = {}
        for m in re.finditer(r'xr:DesignTimeRef">Enum\.(\w+)\.EnumValue\.(\w+)', raw):
            enum_refs[f'{m.group(1)}.{m.group(2)}'] = {'Enum': m.group(1), 'Value': m.group(2)}
        e_index = child_object_index.get('Enum', {})
        for entry in enum_refs.values():
            dep_check_count += 1
            if entry['Enum'] not in e_index:
                missing_items.append(f"Enum.{entry['Enum']}")
            elif entry['Enum'] not in enum_values_index or entry['Value'] not in enum_values_index.get(entry['Enum'], {}):
                missing_items.append(f"Enum.{entry['Enum']}.EnumValue.{entry['Value']}")

        for mi in missing_errors:
            r.error(f'12. {ctx}: references {mi} not borrowed in extension (the platform refuses to load the form)')
            check12_ok = False

        # Path root of the form: its main attribute, then <AdditionalColumns table="Объект.X">.
        root_match = MAIN_ATTR_PATTERN.search(raw)
        root_name = root_match.group(1) if root_match else ''
        ac_tables = {}
        if root_name:
            own_part = raw.split('<BaseForm', 1)[0]
            for m in re.finditer(r'<AdditionalColumns table="' + re.escape(root_name) + r'\.(\w+)"', own_part):
                ac_tables[m.group(1)] = True
        ac_target = get_main_attr_target(root_match.group(0)) if root_match else None
        owner_key = ac_target['key'] if ac_target else None
        if owner_key is None and root_match and '<v8:Type' not in root_match.group(0) and bf.get('OwnerKey'):
            owner_key = bf['OwnerKey']
        if ac_tables and owner_key:
            owner_entry = ci_get(ext_index, owner_key)
            for tbl_name in ac_tables:
                dep_check_count += 1
                if not owner_entry or tbl_name.lower() not in owner_entry['ts_columns']:
                    r.error(f'12. {ctx}: <AdditionalColumns table="{root_name}.{tbl_name}"> — '
                            f'TabularSection.{tbl_name} is neither borrowed nor added in extension')
                    check12_ok = False

        for mi in missing_items:
            r.warn(f'12. {ctx}: references {mi} not borrowed in extension')
            check12_ok = False

    if len(borrowed_forms_with_tree) == 0:
        r.ok('12. Form dependencies: no borrowed forms with tree')
    elif check12_ok:
        r.ok(f'12. Form dependencies: {dep_check_count} references checked')

    if r.stopped:
        r.finalize(out_file)
        sys.exit(1)

    # --- Check 13: TypeLink with human-readable paths ---
    check13_ok = True
    type_link_count = 0

    for bf in borrowed_forms_with_tree:
        raw = bf['RawText']
        ctx = bf['Context']
        matches = re.findall(r'<TypeLink>\s*<xr:DataPath>Items\.[^<]*</xr:DataPath>', raw)
        if matches:
            type_link_count += len(matches)
            r.warn(f'13. {ctx}: {len(matches)} TypeLink(s) with human-readable Items.* DataPath (should be stripped)')
            check13_ok = False

    if len(borrowed_forms_with_tree) == 0:
        r.ok('13. TypeLink: no borrowed forms with tree')
    elif check13_ok:
        r.ok('13. TypeLink: clean')


    # --- Check 14: form main-attribute paths against the extension's objects ---
    ext_index, ext_listed, forms_with_text = build_extension_model(config_dir, child_obj_node)
    if not r.stopped and forms_with_text:
        check14_ok = True
        path_check_count = 0
        for fw in forms_with_text:
            raw, ctx = fw['raw'], fw['ctx']
            own = raw.split('<BaseForm', 1)[0]
            root_match14 = MAIN_ATTR_PATTERN.search(own)
            declared = set()
            attr_section = re.search(r'(?s)<Attributes>(.*?)</Attributes>', own)
            if attr_section:
                for am in re.finditer(r'<Attribute name="([^"]+)"', attr_section.group(1)):
                    declared.add(am.group(1).lower())
            undeclared = {}
            for m in re.finditer(r'<(?:\w+:)?\w*DataPath[^>]*>([^<]+)</(?:\w+:)?\w*DataPath>', own):
                dp = m.group(1).strip()
                if not dp or re.match(r'^\d', dp):
                    continue
                path_root = re.sub(r'\[\d+\]', '', dp)
                path_root = re.sub(r'^~', '', path_root).split('.', 1)[0]
                if path_root == 'Items' or path_root.lower() in declared:
                    continue
                undeclared.setdefault(path_root, [])
                if dp not in undeclared[path_root]:
                    undeclared[path_root].append(dp)
            if undeclared:
                hint_roots = []
                hint_exact = False
                if root_match14 is None and '<BaseForm' in raw:
                    src_root = source_config_root(args.ConfigPath)
                    src_form = ''
                    if src_root:
                        src_form = os.path.join(src_root, fw['form_rel'], 'Ext', 'Form.xml')
                    if src_form and os.path.isfile(src_form):
                        try:
                            with open(src_form, encoding='utf-8-sig', errors='replace') as fh:
                                src_raw = fh.read()
                        except OSError:
                            src_raw = ''
                        src_match = MAIN_ATTR_PATTERN.search(src_raw.split('<BaseForm', 1)[0])
                        if src_match:
                            hint_roots = [src_match.group(1)]
                            hint_exact = True
                    else:
                        base_match = MAIN_ATTR_PATTERN.search(raw.split('<BaseForm', 1)[1])
                        hint_exact = base_match is not None
                        hint_roots = [base_match.group(1)] if base_match else MAIN_ATTR_DEFAULT_NAMES
                for path_root, paths in undeclared.items():
                    sample = "', '".join(paths[:3])
                    more = f' (and {len(paths) - 3} more)' if len(paths) > 3 else ''
                    hint = ''
                    if path_root in hint_roots:
                        if hint_exact:
                            hint = (' — the form was borrowed without its main attribute, '
                                    're-borrow it with -BorrowMainAttribute Form')
                        else:
                            hint = (f" — if '{path_root}' is the source form's main attribute, "
                                    f're-borrow the form with -BorrowMainAttribute Form')
                    r.error(f"14. {ctx}: path '{sample}'{more} — form attribute '{path_root}' "
                            f'is not declared in the form{hint}')
                check14_ok = False

            if root_match14 is None:
                continue
            root_name = root_match14.group(1)
            target = get_main_attr_target(root_match14.group(0))
            if target is None:
                continue
            owner_key = target['key']
            owner_entry = ci_get(ext_index, owner_key)
            if owner_entry is None:
                if ci_get(ext_listed, owner_key):
                    continue
                r.error(f"14. {ctx}: main attribute '{root_name}' of type {target['type_name']} — "
                        f'object {owner_key} is not in the extension (borrow it)')
                check14_ok = False
                continue
            std_fields = MAIN_ATTR_STANDARD_FIELDS.get(target['category'])
            if std_fields is None:
                continue
            ts_columns = {k: dict(v) for k, v in owner_entry['ts_columns'].items()}
            root_pat = re.escape(root_name)
            for acm in re.finditer(r'(?s)<AdditionalColumns table="' + root_pat + r'\.(\w+)">(.*?)</AdditionalColumns>', own):
                tbl = acm.group(1).lower()
                ts_columns.setdefault(tbl, {})
                for cm in re.finditer(r'<Column name="(\w+)"', acm.group(2)):
                    ts_columns[tbl].setdefault(cm.group(1).lower(), [])
            bad_paths = {}
            for m in re.finditer(r'<(?:\w+:)?\w*DataPath[^>]*>' + root_pat + r'\.([^<]+)</(?:\w+:)?\w*DataPath>', own):
                segments = [re.sub(r'\[.*$', '', s) for s in m.group(1).split('.')]
                seg0 = segments[0]
                path_check_count += 1
                if seg0.lower() in std_fields:
                    if (target['category'] == 'ChartOfAccountsObject'
                            and seg0 in ('ExtDimensionTypes', 'ВидыСубконто')
                            and not owner_entry['ext_dim_types']):
                        bad_paths[f'{root_name}.{seg0}'] = (
                            f'{owner_key} in the extension lacks ExtDimensionTypes or '
                            f'MaxExtDimensionCount — the standard tabular section '
                            f'ExtDimensionTypes is not visible to the form (copy both properties '
                            f'and borrow the extra dimension types chart)')
                        continue
                    if target['category'] == 'ReportObject' and seg0 in SETTINGS_COMPOSER_NAMES:
                        sc_err = get_settings_composer_error(segments)
                        if sc_err:
                            bad_paths[f"{root_name}." + '.'.join(segments[:sc_err[0] + 1])] = sc_err[1]
                        continue
                    if len(segments) >= 2:
                        target_parts = owner_key.split('.', 1)
                        std_types = get_std_ref_types(target_parts[0], target_parts[1], seg0, ext_index)
                        if std_types:
                            add_ref_tail_bad_path(bad_paths, root_name, segments, std_types, 1,
                                                  ext_index, ext_listed)
                    continue
                if seg0.lower() not in owner_entry['names']:
                    bad_paths[f'{root_name}.{seg0}'] = (
                        f'{owner_key} has no such attribute or tabular section in the extension '
                        f'(an unborrowed source attribute is not visible to extension forms)')
                    continue
                if len(segments) < 2:
                    continue
                if seg0.lower() not in ts_columns:
                    add_ref_tail_bad_path(bad_paths, root_name, segments,
                                          owner_entry['names'][seg0.lower()], 1, ext_index, ext_listed)
                    continue
                seg1 = segments[1]
                if seg1.lower() in STANDARD_OBJECT_FIELDS:
                    continue
                if (seg1.startswith('Total')
                        and seg1[5:].lower() in ts_columns[seg0.lower()]):
                    continue
                if seg1.lower() not in ts_columns[seg0.lower()]:
                    bad_paths[f'{root_name}.{seg0}.{seg1}'] = (
                        f'tabular section {seg0} has no column {seg1} in the extension, and the '
                        f'form <Columns> does not declare it')
                    continue
                if len(segments) > 2:
                    add_ref_tail_bad_path(bad_paths, root_name, segments,
                                          ts_columns[seg0.lower()][seg1.lower()], 2, ext_index, ext_listed)
            for bad in sorted(bad_paths):
                r.error(f"14. {ctx}: path '{bad}' — {bad_paths[bad]}")
                check14_ok = False
        if check14_ok:
            r.ok(f'14. Form object paths: {path_check_count} checked')

    # --- Check 15: default roles must not grant rights on borrowed objects ---
    default_role_nodes = []
    if props_node is not None:
        default_roles = props_node.find('md:DefaultRoles', NS)
        if default_roles is not None:
            default_role_nodes = [x for x in default_roles if isinstance(x.tag, str)]
    if default_role_nodes:
        check15_ok = True
        check15_count = 0
        for rn in default_role_nodes:
            role_ref = (rn.text or '').strip()
            m = re.match(r'^Role\.(.+)$', role_ref)
            if not m:
                continue
            def_role_name = m.group(1)
            rights_path = os.path.join(config_dir, 'Roles', def_role_name, 'Ext', 'Rights.xml')
            if not os.path.isfile(rights_path):
                continue
            try:
                r_doc = etree.parse(rights_path, etree.XMLParser(remove_blank_text=False))
            except Exception:
                continue
            for name_node in r_doc.getroot().findall('{http://v8.1c.ru/8.2/roles}object/{http://v8.1c.ru/8.2/roles}name'):
                full_name = (name_node.text or '').strip()
                segs = full_name.split('.')
                if len(segs) < 2 or segs[0] == 'Configuration':
                    continue
                check15_count += 1
                if test_object_adopted(config_dir, segs[0], segs[1]):
                    r.error(f"15. Role '{def_role_name}' is in DefaultRoles and grants rights on "
                            f'borrowed {segs[0]}.{segs[1]} ({full_name}): the platform forbids this. '
                            f'Move these rights to a separate role outside DefaultRoles.')
                    check15_ok = False
        if check15_ok and check15_count > 0:
            r.ok(f'15. Default roles: no rights on borrowed objects ({check15_count} checked)')

    if r.stopped:
        r.finalize(out_file)
        sys.exit(1)

    # --- Check 16: module of a borrowed object and its extended-property mark ---
    if format_rank(version) >= 219 and child_obj_node is not None:
        state_issues = []
        state_checked = 0
        for child in child_obj_node:
            if not isinstance(child.tag, str):
                continue
            type_name = local_name(child)
            if type_name not in MODULE_KINDS_BY_TYPE or type_name not in CHILD_TYPE_DIR_MAP:
                continue
            state_obj_name = (child.text or '').strip()
            if not state_obj_name:
                continue
            type_dir = os.path.join(config_dir, CHILD_TYPE_DIR_MAP[type_name])
            obj_file = os.path.join(type_dir, f'{state_obj_name}.xml')
            if not os.path.isfile(obj_file):
                continue
            try:
                with open(obj_file, encoding='utf-8-sig', errors='replace') as fh:
                    obj_text = fh.read()
            except OSError:
                continue
            if '<ObjectBelonging>Adopted</ObjectBelonging>' not in obj_text:
                continue
            for kind in MODULE_KINDS_BY_TYPE[type_name]:
                state_checked += 1
                has_file = os.path.isfile(os.path.join(type_dir, state_obj_name, 'Ext', f'{kind}.bsl'))
                has_flag = f'<xr:Property>{kind}</xr:Property>' in obj_text
                if has_file and not has_flag:
                    state_issues.append(f'{type_name}.{state_obj_name} — {kind}.bsl exists but '
                                        f'<xr:PropertyState> for {kind} is missing')
                elif has_flag and not has_file:
                    state_issues.append(f'{type_name}.{state_obj_name} — <xr:PropertyState> for '
                                        f'{kind} is present but {kind}.bsl is missing')
        if state_checked > 0:
            if not state_issues:
                r.ok(f'16. Borrowed object modules: extended property marks are consistent ({state_checked})')
            else:
                for issue in state_issues:
                    r.warn(f'16. {issue}')

    # --- Check 17: format version agrees inside the extension and with Configuration.xml ---
    # A descriptor and its stamped bodies (X/Ext/*.xml), a form/template descriptor and its body,
    # Configuration.xml and its Ext/*.xml are loaded only in one format version. A whole object in
    # another version loads, so that is a warning (a dump merged from different platforms).
    if version:
        ver_descriptors = [resolved_path]
        if child_obj_node is not None:
            for child in child_obj_node:
                if not isinstance(child.tag, str):
                    continue
                if localname(child) not in CHILD_TYPE_DIR_MAP:
                    continue
                ver_obj_name = (child.text or '').strip()
                if not ver_obj_name:
                    continue
                ver_type_dir = os.path.join(config_dir, CHILD_TYPE_DIR_MAP[localname(child)])
                ver_obj_file = os.path.join(ver_type_dir, f'{ver_obj_name}.xml')
                if not os.path.isfile(ver_obj_file):
                    continue
                ver_descriptors.append(ver_obj_file)
                for sub in ('Forms', 'Templates'):
                    sub_dir = os.path.join(ver_type_dir, ver_obj_name, sub)
                    if not os.path.isdir(sub_dir):
                        continue
                    for n in sorted(os.listdir(sub_dir)):
                        path = os.path.join(sub_dir, n)
                        if os.path.isfile(path) and n.lower().endswith('.xml'):
                            ver_descriptors.append(path)

        def ver_rel(path):
            return os.path.relpath(path, config_dir).replace('\\', '/')

        ver_errors = 0
        ver_bodies_ok = 0
        ver_off = []
        for desc in ver_descriptors:
            if r.stopped:
                break
            is_root = os.path.abspath(desc) == os.path.abspath(resolved_path)
            desc_ver = version if is_root else get_root_version(desc)
            if not desc_ver:
                continue
            if not is_root and desc_ver != version:
                ver_off.append(f'{ver_rel(desc)} {desc_ver}')
            ext_dir = (os.path.join(config_dir, 'Ext') if is_root
                       else os.path.join(os.path.dirname(desc),
                                         os.path.splitext(os.path.basename(desc))[0], 'Ext'))
            if not os.path.isdir(ext_dir):
                continue
            for bn in sorted(os.listdir(ext_dir)):
                body = os.path.join(ext_dir, bn)
                if not (os.path.isfile(body) and bn.lower().endswith('.xml')):
                    continue
                body_ver = get_root_version(body)
                if not body_ver:
                    continue
                if bn == 'Form.xml':
                    # A borrowed form repeats the stamp in <BaseForm version=...>; the platform
                    # compares that with the descriptor too.
                    try:
                        with open(body, encoding='utf-8-sig', errors='replace') as fh:
                            body_text = fh.read()
                    except OSError:
                        body_text = ''
                    bfm = re.search(r'<BaseForm\s[^>]*?version="([^"]*)"', body_text)
                    if bfm and bfm.group(1) != desc_ver:
                        ver_errors += 1
                        r.error(f'17. {ver_rel(body)} <BaseForm> is stamped {bfm.group(1)}, '
                                f'its descriptor {ver_rel(desc)} {desc_ver} — the platform '
                                f'refuses to load parts of one object in different formats')
                        if r.stopped:
                            break
                if body_ver == desc_ver:
                    ver_bodies_ok += 1
                    continue
                ver_errors += 1
                r.error(f'17. {ver_rel(body)} is stamped {body_ver}, its descriptor '
                        f'{ver_rel(desc)} {desc_ver} — the platform refuses to load parts of '
                        f'one object in different formats')
                if r.stopped:
                    break
        if ver_off:
            shown = ', '.join(ver_off[:5])
            if len(ver_off) > 5:
                shown += f', … (+{len(ver_off) - 5})'
            r.warn(f'17. Format version differs from the extension ({version}): {shown} — '
                   f'the platform loads it, but the dump is no longer uniform (typical after '
                   f'merging branches dumped by different platforms)')
        elif ver_errors == 0 and ver_bodies_ok > 0:
            r.ok(f'17. Format version: {ver_bodies_ok} stamped part(s) agree with their '
                 f'descriptors and the extension')


    # --- Check 18: borrowed objects and the main language against the source ---
    # The .ps1 canon: a link mismatch is accepted at load but the extension is not
    # applied, and the message never says where the foreign UUID came from.
    src_root = None
    src_cfg_doc = None
    if args.ConfigPath:
        src_root = source_config_root(args.ConfigPath)
        src_cfg_file = os.path.join(src_root, 'Configuration.xml')
        if not os.path.isfile(src_cfg_file):
            r.warn(f"18. -ConfigPath '{args.ConfigPath}': Configuration.xml not found — "
                   f'comparison with the source configuration skipped')
            src_root = None
        else:
            try:
                src_cfg_doc = etree.parse(src_cfg_file, etree.XMLParser(remove_blank_text=False))
            except Exception:
                r.warn(f"18. -ConfigPath '{args.ConfigPath}': Configuration.xml is unreadable — "
                       f'comparison with the source configuration skipped')
                src_root = None

    if not r.stopped and child_obj_node is not None:
        zero_guid = '00000000-0000-0000-0000-000000000000'
        check18_ok = True
        check18_count = 0
        if src_root and src_cfg_doc is not None:
            src_def = src_cfg_doc.getroot().find(
                './/{http://v8.1c.ru/8.3/MDClasses}Configuration/'
                '{http://v8.1c.ru/8.3/MDClasses}Properties/'
                '{http://v8.1c.ru/8.3/MDClasses}DefaultLanguage')
            src_def_lang = (src_def.text or '').strip() if src_def is not None else ''
            ext_def_lang = (def_lang or '').strip()
            if ext_def_lang and src_def_lang:
                check18_count += 1
                if ext_def_lang != src_def_lang:
                    r.error(f'18. Extension DefaultLanguage "{def_lang}" differs from the source '
                            f'configuration "{src_def_lang}" — the platform loads the extension but '
                            f'does not apply it («ОсновнойЯзык не совпадает»)')
                    check18_ok = False

        dup_keys = set()
        link_owners = {}
        ext_idx_cache = {}
        for child in child_obj_node:
            if not isinstance(child.tag, str) or local_name(child) not in CHILD_TYPE_DIR_MAP:
                continue
            dn = (child.text or '').strip()
            if not dn:
                continue
            cache_key = f'{local_name(child)}.{dn}'
            if cache_key in ext_idx_cache:
                continue
            dix = get_md_id_index(os.path.join(config_dir, CHILD_TYPE_DIR_MAP[local_name(child)]),
                                  local_name(child), dn, True)
            ext_idx_cache[cache_key] = dix
            if not dix:
                continue
            for k, link in dix.items():
                if not link or link == zero_guid:
                    continue
                link_owners.setdefault(link.lower(), []).append(k)
        for link, keys in link_owners.items():
            if len(keys) < 2:
                continue
            for k in keys:
                dup_keys.add(k)
        for link, keys in link_owners.items():
            if len(keys) < 2:
                continue
            owner_dup = [k for k in keys if any(
                '.'.join(k.split('.')[:n]) in dup_keys
                for n in range(2, len(k.split('.')), 2))]
            if len(owner_dup) == len(keys):
                continue
            r.error(f"18. {', '.join(keys)}: bound to the same source object "
                    f'(ExtendedConfigurationObject {link}) — the platform does not load the '
                    f'extension («Не найден объект …»). Ask the user which one is extra and remove '
                    f'it by hand: both may hold data; do not rename one into the other')
            check18_ok = False

        for child in child_obj_node:
            if r.stopped:
                break
            if not isinstance(child.tag, str):
                continue
            type_name = local_name(child)
            if type_name not in CHILD_TYPE_DIR_MAP:
                continue
            obj_name18 = (child.text or '').strip()
            if not obj_name18:
                continue
            dir_name = CHILD_TYPE_DIR_MAP[type_name]
            cache_key = f'{type_name}.{obj_name18}'
            ext_idx = ext_idx_cache.get(cache_key)
            if ext_idx is None:
                ext_idx = get_md_id_index(os.path.join(config_dir, dir_name), type_name,
                                          obj_name18, True)
            if not ext_idx:
                continue
            if f'{type_name}.{obj_name18}' in dup_keys:
                continue
            if not src_root:
                for key in ext_idx:
                    check18_count += 1
                    if ext_idx[key] == zero_guid:
                        r.warn(get_link_zero_text(key, False))
                continue

            src_dir = os.path.join(src_root, dir_name)
            src_name = get_source_object_name(src_dir, obj_name18)
            if src_name and src_name != obj_name18 and src_name.lower() == obj_name18.lower():
                r.error(f'18. {type_name}.{obj_name18}: the source configuration has this name in a '
                        f'different case ({type_name}.{src_name}) — the platform rejects the '
                        f'extension («контролируемое свойство Имя не совпадает»)')
                check18_ok = False
                continue
            src_idx = get_md_id_index(src_dir, type_name, obj_name18, False)
            top_key = f'{type_name}.{obj_name18}'
            top_link = ext_idx.get(top_key)
            top_real = bool(top_link and top_link != zero_guid)
            top_other = (top_real and src_idx is not None and src_idx.get(top_key)
                         and src_idx[top_key].lower() != top_link.lower())
            if src_idx is None or top_other:
                renamed_to = find_source_object_by_uuid(src_dir, top_link) if top_real else None
                if renamed_to:
                    r.error(get_link_renamed_text(top_key, f'{type_name}.{renamed_to}',
                                                  src_idx is not None))
                elif src_idx is None:
                    r.error(get_link_missing_text(top_key, top_real))
                else:
                    r.error(get_link_recreated_text(top_key, src_idx.get(top_key), top_link))
                check18_ok = False
                continue

            link_bad = set()
            for key in list(ext_idx):
                ext_id = ext_idx[key]
                if key in dup_keys:
                    link_bad.add(key)
                    continue
                if ext_id:
                    check18_count += 1
                if key not in src_idx:
                    case_twin = next((sk for sk in src_idx if sk.lower() == key.lower()), None)
                    if case_twin:
                        r.error(f'18. {key}: the source configuration has this name in a different '
                                f'case ({case_twin}) — the platform loads the extension but does not '
                                f'apply it («контролируемое свойство Имя не совпадает»)')
                    else:
                        real = bool(ext_id and ext_id != zero_guid)
                        nk = find_idx_key_by_uuid(src_idx, ext_id) if real else None
                        if nk:
                            r.error(get_link_renamed_text(key, nk, False))
                        else:
                            r.error(get_link_missing_text(key, real))
                    link_bad.add(key)
                    check18_ok = False
                elif ext_id and ext_id.lower() != (src_idx[key] or '').lower():
                    if ext_id == zero_guid:
                        r.error(get_link_zero_text(key, True))
                    else:
                        nk = find_idx_key_by_uuid(src_idx, ext_id)
                        if nk:
                            r.error(get_link_renamed_text(key, nk, True))
                        else:
                            r.error(get_link_recreated_text(key, src_idx[key], ext_id))
                    link_bad.add(key)
                    check18_ok = False
                if r.stopped:
                    break
            if r.stopped:
                break

            data_banned = data_child_banned(type_name)
            obj_file18 = os.path.join(config_dir, dir_name, f'{obj_name18}.xml')
            for nc in get_own_name_collisions(obj_file18, f'{type_name}.{obj_name18}',
                                              ext_idx, src_idx):
                if data_banned and nc['own'].split('.')[2] not in ('Form', 'Command', 'Template'):
                    continue
                r.error(f"18. {nc['own']}: own sub-object, but the source configuration has an "
                        f"unborrowed sub-object with this name ({nc['src']}) — the platform loads "
                        f'the extension but does not update the database («Уже существует объект '
                        f'с именем …»)')
                check18_ok = False
                if r.stopped:
                    break
            if r.stopped:
                break

            ext_els = get_md_element_map(obj_file18, f'{type_name}.{obj_name18}')
            src_els = get_md_element_map(os.path.join(src_dir, f'{obj_name18}.xml'),
                                         f'{type_name}.{obj_name18}')
            for k, ext_el in ext_els.items():
                if k not in src_els or k not in ext_idx or k in link_bad:
                    continue
                if not compare_adopted_properties(r, k, ext_el, src_els[k]):
                    check18_ok = False
                if r.stopped:
                    break

        if not args.ConfigPath:
            r.out('[INFO]  18. Borrowed objects and the default language were not compared with '
                  'the source configuration: -ConfigPath not set')
        elif src_root and check18_ok and check18_count > 0:
            props_agree = (f'; {CHECK18_PROPS["n"]} controlled property value(s) agree'
                           if CHECK18_PROPS['n'] > 0 else '')
            r.ok(f'18. Source config: {check18_count} link(s) agree (DefaultLanguage, '
                 f'ExtendedConfigurationObject){props_agree}')

    # --- Check 19: references to objects absent from the extension ---
    if not r.stopped and child_obj_node is not None:
        ref_seen = set()
        check19 = {'count': 0, 'ok': True}

        def report_ref(where, prop, kind, name, level):
            if kind not in CHILD_TYPE_DIR_MAP:
                return
            target = f'{kind}.{name}'
            check19['count'] += 1
            if ci_get(ext_listed, target):
                return
            key = f'{where}|{prop}|{target}'
            if key in ref_seen:
                return
            ref_seen.add(key)
            check19['ok'] = False
            if level == 'type':
                r.warn(f'19. {where}: {prop} refers to {target}, which is not in the extension — '
                       f'below 8.3.25 it does not load («Неизвестное имя типа»), from 8.3.25 it is '
                       f'allowed. Borrow {target}')
            elif level == 'adt':
                r.warn(f'19. {where}: {prop} refers to {target}, which is not in the extension — '
                       f'below 8.3.25 it does not load («Неизвестное имя типа»), from 8.3.25 it is '
                       f'allowed only in borrowed objects and forms. Borrow {target}')
            elif level == 'owndt':
                r.error(f'19. {where}: type {prop} includes {target}, which is not in the extension '
                        f'— the platform does not load the extension («Недопустимый тип»). '
                        f'Borrow {target}')
            elif level == 'never':
                r.error(f'19. {where}: {prop} refers to {target}, which is not in the extension — '
                        f'the platform does not load the extension. Borrow {target}')
            elif level == 'rights':
                r.error(f'19. {where}: rights on {target}, which is not in the extension — the '
                        f'platform drops them. Borrow {target}')
            else:
                r.error(f'19. {where}: {prop} refers to {target}, which is not in the extension — '
                        f'below 8.3.25 it does not load («Неизвестный объект метаданных»), from '
                        f'8.3.25 it loads but the link is empty at runtime. Borrow {target}')

        ref_type_re = re.compile(r'<v8:(Type|TypeSet)>(?:\w+:)?(\w+)\.([^<.\s]+)</v8:\1>')
        ref_list_re = re.compile(r'(?s)<(Owners|RegisterRecords|BasedOn|RegisteredDocuments|Content)>(.*?)</\1>')
        ref_item_re = re.compile(r'>(\w+)\.([^<.\s]+)</xr:Item>')
        ref_tag_re = re.compile(r'<(ChartOfAccounts|Task|ExtDimensionTypes)>(\w+)\.([^<.\s]+)</\1>')
        ref_rights_re = re.compile(r'<object>\s*<name>(\w+)\.([^<.\s]+)')

        def read_text(path):
            try:
                with open(path, encoding='utf-8-sig', errors='replace') as fh:
                    return fh.read()
            except OSError:
                return None

        def scan_types(text, where, prop, level):
            for m in ref_type_re.finditer(text):
                k = REF_TYPE_KIND.get(m.group(2))
                if k:
                    report_ref(where, prop, k, m.group(3), level)
                if r.stopped:
                    return

        for child in child_obj_node:
            if r.stopped:
                break
            if not isinstance(child.tag, str):
                continue
            type_name = local_name(child)
            child_name = (child.text or '').strip()
            if type_name == 'Language' or type_name not in CHILD_TYPE_DIR_MAP:
                continue
            obj_dir = os.path.join(config_dir, CHILD_TYPE_DIR_MAP[type_name])
            obj_file = os.path.join(obj_dir, f'{child_name}.xml')
            text = read_text(obj_file)
            if text is None:
                continue
            where = f'{type_name}.{child_name}'
            texts = [(where, text)]
            if type_name == 'Subsystem':
                sub_dir = os.path.join(obj_dir, child_name)
                if os.path.isdir(sub_dir):
                    for rel, full in get_rel_files(sub_dir, ''):
                        segs = rel.split('/')
                        if len(segs) < 2 or segs[-2] != 'Subsystems' or not rel.lower().endswith('.xml'):
                            continue
                        t = read_text(full)
                        if t is not None:
                            texts.append((f'{where}/{rel}', t))
            for where_text, t in texts:
                type_level, type_prop = 'type', 'type'
                if type_name == 'DefinedType':
                    type_prop = 'Type'
                    type_level = 'adt' if '<ObjectBelonging>Adopted</ObjectBelonging>' in t else 'never'
                elif type_name == 'EventSubscription':
                    type_level, type_prop = 'never', 'Source'
                scan_types(t, where_text, type_prop, type_level)
                if r.stopped:
                    break
                if type_name != 'DefinedType' and '<ObjectBelonging>Adopted</ObjectBelonging>' not in t:
                    for dm in re.finditer(r'<v8:TypeSet>(?:\w+:)?DefinedType\.([^<.\s]+)</v8:TypeSet>', t):
                        dt_name = dm.group(1)
                        dt_text = read_text(os.path.join(config_dir, CHILD_TYPE_DIR_MAP['DefinedType'],
                                                         f'{dt_name}.xml'))
                        if dt_text is None or '<ObjectBelonging>Adopted</ObjectBelonging>' not in dt_text:
                            continue
                        for m in ref_type_re.finditer(dt_text):
                            k = REF_TYPE_KIND.get(m.group(2))
                            if k and k != 'DefinedType':
                                report_ref(where_text, f'DefinedType.{dt_name}', k, m.group(3), 'owndt')
                            if r.stopped:
                                break
                        if r.stopped:
                            break
                    if r.stopped:
                        break
                lists = [] if type_name == 'Sequence' else ref_list_re.finditer(t)
                for lm in lists:
                    for im in ref_item_re.finditer(lm.group(2)):
                        report_ref(where_text, lm.group(1), im.group(1), im.group(2), 'object')
                        if r.stopped:
                            break
                    if r.stopped:
                        break
                for tm in ref_tag_re.finditer(t):
                    lvl = 'never' if tm.group(1) == 'ExtDimensionTypes' else 'object'
                    report_ref(where_text, tm.group(1), tm.group(2), tm.group(3), lvl)
                    if r.stopped:
                        break
            if r.stopped:
                break
            form_root = os.path.join(obj_dir, child_name)
            if os.path.isdir(form_root):
                for rel, full in get_rel_files(form_root, ''):
                    segs = rel.split('/')
                    if len(segs) < 2 or segs[-1] != 'Form.xml' or segs[-2] != 'Ext':
                        continue
                    t = read_text(full)
                    if t is None:
                        continue
                    rel_ctx = where if len(segs) <= 2 else f'{where}/' + '/'.join(segs[:-2])
                    scan_types(t, rel_ctx, 'type', 'type')
                    if r.stopped:
                        break
            if r.stopped:
                break
            if type_name == 'Role':
                t = read_text(os.path.join(obj_dir, child_name, 'Ext', 'Rights.xml'))
                if t is not None:
                    for rm in ref_rights_re.finditer(t):
                        report_ref(where, 'rights', rm.group(1), rm.group(2), 'rights')
                        if r.stopped:
                            break
        if check19['ok'] and check19['count'] > 0:
            r.ok(f"19. References: {check19['count']} reference(s) to objects, all present in the extension")

    # --- Check 20: control modes against the extension compatibility mode ---
    if not r.stopped and child_obj_node is not None and props_node is not None:
        cm_node = props_node.find('md:ConfigurationExtensionCompatibilityMode', NS)
        cm_text = (cm_node.text or '').strip() if cm_node is not None else ''
        cm_minor = None
        m = re.match(r'^Version8_3_(\d+)$', cm_text)
        if m:
            cm_minor = int(m.group(1))
        elif re.match(r'^Version8_[12]', cm_text):
            cm_minor = 0
        if cm_minor is not None and cm_minor < 18:
            mode_checked = 0
            check20_ok = True
            for child in child_obj_node:
                if r.stopped:
                    break
                if not isinstance(child.tag, str) or local_name(child) not in CHILD_TYPE_DIR_MAP:
                    continue
                n20 = (child.text or '').strip()
                if not n20:
                    continue
                f20 = os.path.join(config_dir, CHILD_TYPE_DIR_MAP[local_name(child)], f'{n20}.xml')
                if not os.path.isfile(f20):
                    continue
                els20 = get_md_element_map(f20, f'{local_name(child)}.{n20}')
                for k, el in els20.items():
                    states = get_md_prop_states(el)
                    p20 = next((c for c in el if local_name(c) == 'Properties'), None)
                    for prop, st in states.items():
                        if p20 is None or next((x for x in p20 if local_name(x) == prop), None) is None:
                            continue
                        need = None
                        what = ''
                        if prop == 'Type' and st in ('MultiState', 'Extended'):
                            need, what = 18, 'type override'
                        elif st == 'Notify':
                            need, what = 15, 'mode Notify'
                        elif st == 'Extended':
                            need, what = 14, 'property override'
                        if not need:
                            continue
                        mode_checked += 1
                        if cm_minor < need:
                            r.error(f'20. {k}: {prop} — {what} requires extension compatibility mode '
                                    f'8.3.{need} or later (current: {cm_text}) — the platform '
                                    f'rejects the extension («… недопустимо в режиме совместимости»)')
                            check20_ok = False
            if mode_checked > 0 and check20_ok:
                r.ok(f'20. Control modes fit the extension compatibility mode {cm_text} ({mode_checked})')
        for child in child_obj_node:
            if r.stopped:
                break
            if not isinstance(child.tag, str) or local_name(child) != 'Document':
                continue
            n20 = (child.text or '').strip()
            if not n20:
                continue
            f20 = os.path.join(config_dir, CHILD_TYPE_DIR_MAP['Document'], f'{n20}.xml')
            if not os.path.isfile(f20):
                continue
            root20 = get_md_element_map(f20, f'Document.{n20}').get(f'Document.{n20}')
            if root20 is None:
                continue
            p20 = next((c for c in root20 if local_name(c) == 'Properties'), None)
            if p20 is None or next((x for x in p20 if local_name(x) == 'Numerator'), None) is not None:
                continue
            states = get_md_prop_states(root20)
            num_ov = [p for p in ('NumberType', 'NumberLength', 'NumberAllowedLength')
                      if states.get(p) == 'Extended'
                      and next((x for x in p20 if local_name(x) == p), None) is not None]
            if num_ov:
                r.error(f'20. Document.{n20}: numbering is overridden ({", ".join(num_ov)}), but '
                        f'Numerator is not declared — the platform rejects the extension («… '
                        f'отключать контролируемость свойства «Нумератор» недопустимо»). Declare '
                        f'Numerator with the source value')

    # --- Check 21 (v1.39): a borrowed object with its own predefined items ---
    # The platform demands PropertyState Predefined=Extended (format 2.19+) and the
    # source code properties on a borrowed object that carries own predefined items;
    # every item of Ext/Predefined.xml must declare <ExtensionState>.
    if format_rank(version) >= 219 and child_obj_node is not None:
        check21_count = 0
        check21_ok = True
        for c21_child in child_obj_node:
            if r.stopped:
                break
            if not isinstance(c21_child.tag, str):
                continue
            c21_type = local_name(c21_child)
            if c21_type not in ('Catalog', 'ChartOfCharacteristicTypes'):
                continue
            if c21_type not in CHILD_TYPE_DIR_MAP:
                continue
            c21_name = (c21_child.text or '').strip()
            if not c21_name:
                continue
            c21_dir = os.path.join(config_dir, CHILD_TYPE_DIR_MAP[c21_type])
            c21_obj_file = os.path.join(c21_dir, f'{c21_name}.xml')
            c21_pd_file = os.path.join(c21_dir, c21_name, 'Ext', 'Predefined.xml')
            if not os.path.isfile(c21_obj_file) or not os.path.isfile(c21_pd_file):
                continue
            if not test_object_adopted(config_dir, c21_type, c21_name):
                continue

            check21_count += 1
            c21_el = get_md_element_map(c21_obj_file, f'{c21_type}.{c21_name}').get(
                f'{c21_type}.{c21_name}')
            if c21_el is None:
                continue
            states = get_md_prop_states(c21_el)
            state_key = next((k for k in states if k and k.lower() == 'predefined'), None)
            shown = states[state_key] if state_key else '(missing)'
            if shown != 'Extended':
                r.error(f'21. {c21_type}.{c21_name}: Ext/Predefined.xml is present, but '
                        f'<xr:PropertyState> for Predefined is {shown} (expected Extended) — the '
                        f'platform refuses to apply the extension («… отключать контролируемость '
                        f'данного свойства недопустимо»). Run /meta-edit add-predefined')
                check21_ok = False
            c21_props = next((c for c in c21_el if local_name(c) == 'Properties'), None)
            c21_need = (('CodeLength', 'CodeType', 'CodeAllowedLength')
                        if c21_type == 'Catalog' else ('CodeLength', 'CodeAllowedLength'))
            c21_missing = []
            for c21_prop in c21_need:
                node = (next((x for x in c21_props if local_name(x) == c21_prop), None)
                        if c21_props is not None else None)
                if node is None or not (node.text or '').strip():
                    c21_missing.append(c21_prop)
            if c21_missing:
                r.error(f'21. {c21_type}.{c21_name}: Ext/Predefined.xml is present, but Properties '
                        f'does not declare {", ".join(c21_missing)} — declare the source values '
                        f'with /meta-edit modify-property')
                check21_ok = False
            try:
                c21_pd_doc = etree.parse(c21_pd_file, etree.XMLParser(remove_blank_text=False))
            except Exception:
                continue
            c21_bad = 0
            for c21_item in c21_pd_doc.getroot().iter():
                if not isinstance(c21_item.tag, str) or local_name(c21_item) != 'Item':
                    continue
                if not any(isinstance(gc.tag, str) and local_name(gc) == 'ExtensionState'
                           for gc in c21_item):
                    c21_bad += 1
            if c21_bad > 0:
                r.warn(f'21. {c21_type}.{c21_name}: {c21_bad} item(s) in Ext/Predefined.xml have '
                       f'no <ExtensionState> — extension items must be Native')
                check21_ok = False
        if check21_count > 0 and check21_ok:
            r.ok(f'21. Borrowed predefined: Predefined=Extended and code properties are declared '
                 f'({check21_count} checked)')

    # --- Breadcrumb: drift of controlled methods (&ИзменениеИКонтроль) is NOT checked here ---
    ext_root_dir = os.path.dirname(resolved_path)
    ctrl_count = 0
    ctrl_re = re.compile(r'^\s*&ИзменениеИКонтроль\(', re.M)
    for dirpath, _dirnames, filenames in os.walk(ext_root_dir):
        for fn in filenames:
            if not fn.lower().endswith('.bsl'):
                continue
            try:
                with open(os.path.join(dirpath, fn), encoding='utf-8-sig', errors='replace') as f:
                    ctrl_count += len(ctrl_re.findall(f.read()))
            except OSError:
                pass
    if ctrl_count > 0:
        r.out(f'[INFO]  Контролируемых методов (&ИзменениеИКонтроль): {ctrl_count} - их '
              f'актуальность здесь не проверяется. Сверьте: /cfe-patch-method -Check '
              f'-ExtensionPath <ext> -ConfigPath <cf>')

    # --- Final output ---
    r.finalize(out_file)
    sys.exit(1 if r.errors > 0 else 0)


if __name__ == '__main__':
    main()
