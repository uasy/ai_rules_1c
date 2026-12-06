#!/usr/bin/env python3
# meta-compile v1.133 — Compile 1C metadata object from JSON (Python port)
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Synced with the vendored meta-compile.ps1 v1.133 (upstream 7e66636): the `modules`
# key (false skips the four empty module stubs) and the `schedule` key of a
# ScheduledJob (validated before any write, written to Ext/Schedule.xml), plus JSON input
# encodings, the -Force refusal, DSL booleans/enums, the type system, standard
# attributes, formats 2.18/2.21, external data sources (source/tables/functions),
# FilterCriterion/SettingsStorage commands and the canonical CRLF writer.
# Local (same contract as the .ps1): an existing object is refused unless -Force —
# a recompile replaces the file whole and gives the object a NEW uuid; NEW_OBJECT_POSITION
# and SUPPORT_GUARD come from .dev.env first (.v8-project.json is the fallback); the
# support guard fails closed on an unreadable Ext/ParentConfigurations.bin.
# Local hardening (not in the .ps1 canon): every artifact is written under the
# realpath-confined output directory; a DSL name used as a file-name segment is
# refused on separators, '.'/'..' and drive/UNC prefixes; all external-data-source
# documents are precomputed before the first mkdir/write, so a late error (invalid
# field type or function expression) leaves no partial tree.

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from lxml import etree

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")

# ============================================================
# Support guard (Ext/ParentConfigurations.bin) — see docs/support-manage.md
# Shared implementation: tools/_shared/support_guard.py (Python counterpart of the
# guard built into the PowerShell scripts — same .dev.env SUPPORT_GUARD key,
# .v8-project.json is documentation-only for this guard, see docs/db-manage.md).
# ============================================================
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "_shared"))
import support_guard  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "_common"))
import meta_dsl  # noqa: E402
import dev_env  # noqa: E402

# ---------------------------------------------------------------------------
# Inline utilities
# ---------------------------------------------------------------------------

def esc_xml(s):
    return s.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;').replace('"', '&quot;')

def new_uuid():
    return str(uuid.uuid4())

_write_root = None


def _assert_inside(path):
    """Refuse to write outside the output directory (canonical realpath, so an
    existing symlink in the path is resolved). Local hardening: the .ps1 canon does
    not confine table names or symlinked directories."""
    if _write_root is None:
        return
    real = os.path.realpath(path)
    try:
        common = os.path.commonpath([_write_root, real])
    except ValueError:
        common = ''
    if common != _write_root:
        print(f'[ERROR] refusing to write outside the output directory: {path}', file=sys.stderr)
        sys.exit(1)


def safe_segment(name, what):
    """A DSL name used as a file-name segment: no separators, no '.'/'..', no
    drive/UNC prefix, no control characters. Cyrillic, spaces and other valid
    characters are allowed."""
    text = str(name)
    bad = (text == '' or text in ('.', '..')
           or '/' in text or '\\' in text
           or re.match(r'^[A-Za-z]:', text) is not None
           or re.search(r'[\x00-\x1f]', text) is not None)
    if bad:
        print(f"[ERROR] {what} {text!r} is not a single file-name segment", file=sys.stderr)
        sys.exit(1)


def confined_path(root, *parts):
    """Join under root and refuse a path that realpath resolves outside root."""
    path = os.path.join(root, *parts)
    _assert_inside(path)
    return path


def write_utf8_bom(path, content):
    """Write a NEW artifact: BOM, CRLF lines, no final newline.

    Canonical .ps1 builds every new document through StringBuilder.AppendLine and writes
    it with Write-XmlFileKeepEol, which only trims the trailing newline: the document
    EOL is CRLF (the Configurator's own style) and the last byte is `>`. Existing files
    are edited elsewhere with their owner's EOL preserved (write_text_keep_eol).
    """
    text = content.replace('\r\n', '\n').replace('\r', '\n')
    text = text.replace('\n', '\r\n').rstrip('\r\n')
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        f.write(text)


def write_text_keep_eol(path, content):
    """Rewrite an EXISTING file keeping its EOL and content exactly (registration)."""
    _assert_inside(path)
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        f.write(content)


def read_json_input(path):
    """Read the DSL JSON: BOM declares the encoding, otherwise strict UTF-8.

    Mirrors Read-JsonInputFile of the .ps1 — Get-Content -Encoding UTF8 silently
    replaces bad bytes with U+FFFD and the JSON then parses into «replacement»
    names, so a wrong encoding is an error before any write.
    """
    if not os.path.exists(path):
        print(f'[ERROR] File not found: {path}', file=sys.stderr)
        sys.exit(1)
    if os.path.isdir(path):
        print(f'[ERROR] Expected a JSON file, got a directory: {path}', file=sys.stderr)
        sys.exit(1)
    with open(path, 'rb') as f:
        raw = f.read()
    if raw[:3] == b'\xef\xbb\xbf':
        return raw[3:].decode('utf-8')
    if raw[:2] == b'\xff\xfe':
        return raw[2:].decode('utf-16-le')
    if raw[:2] == b'\xfe\xff':
        return raw[2:].decode('utf-16-be')
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError as exc:
        print(f'[ERROR] {path} is not valid UTF-8: {exc} — save the file as UTF-8, '
              'or add a BOM if it is UTF-16', file=sys.stderr)
        sys.exit(1)


def parse_json_input(text, source):
    """ConvertFrom-JsonInput: one stderr line instead of an exception dump."""
    if not text.strip():
        print(f'[ERROR] Invalid JSON in {source} (input is empty)', file=sys.stderr)
        sys.exit(1)
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        print(f'[ERROR] Invalid JSON in {source} ({exc})', file=sys.stderr)
        sys.exit(1)


def convert_to_dsl_bool(value, key, default):
    """Forgiving DSL flag: true/да/истина/1 and false/нет/ложь/0 (also 1/0 as numbers).

    An unrecognized value is an error before any write: a silent `false` from
    «yes» is worse than a refusal. Mirrors ConvertTo-DslBool of the .ps1.
    """
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ('true', 'да', 'истина', '1'):
            return True
        if text in ('false', 'нет', 'ложь', '0'):
            return False
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        if value == 1:
            return True
        if value == 0:
            return False
    shown = f'"{value}"' if isinstance(value, str) else str(value)
    print(f'[ERROR] {key} = {shown}: expected true or false', file=sys.stderr)
    sys.exit(1)


def get_dsl_bool(obj, keys, default):
    """First key found (synonym, case-insensitive) -> convert_to_dsl_bool."""
    if obj is None or isinstance(obj, str) or isinstance(obj, (int, float, bool)):
        return default
    if not isinstance(obj, dict):
        return default
    for key in keys:
        if key in obj:
            return convert_to_dsl_bool(obj[key], key, default)
    return default

SCHEDULE_KEYS = ('beginTime', 'endTime', 'completionTime', 'beginDate', 'endDate',
                 'daysRepeatPeriod', 'weeksPeriod', 'repeatPeriodInDay', 'repeatPause',
                 'completionInterval', 'dayInMonth', 'weekDayInMonth', 'weekDays', 'months')
SCHEDULE_INTS = (('daysRepeatPeriod', 1, 0, 1000000), ('weeksPeriod', 1, 0, 1000000),
                 ('repeatPeriodInDay', 0, 0, 86400), ('repeatPause', 0, 0, 86400),
                 ('completionInterval', 0, 0, 86400), ('dayInMonth', 0, 0, 31),
                 ('weekDayInMonth', 0, 0, 5))


def _schedule_fail(message):
    print(f'[ERROR] schedule: {message}', file=sys.stderr)
    sys.exit(1)


def _is_schedule_int(value):
    """Integer as the canon accepts it: a JSON number or a raw digit string.

    The canon matches the raw value against a digit-string pattern and never trims,
    so `" 1 "` is refused; the port keeps the same no-trim rule. Narrow known
    difference: .NET's digit class is Unicode-wide while this check is ASCII
    `[0-9]`; the canon's later integer conversion is ASCII-only in practice, so no
    broader rule is invented here.
    """
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, str) and re.fullmatch(r'[0-9]+', value) is not None


def get_schedule_params(sched):
    """Validate the `schedule` key exactly as the canonical .ps1 does (v1.132).

    Parsed and checked BEFORE any write: a bad key or value is `[ERROR] schedule: …`
    on stderr, exit 1, no files. Detailed daily schedules (ent:DetailedDailySchedules)
    are not supported by the canon either.
    """
    if not isinstance(sched, dict):
        _schedule_fail('expected an object, e.g. {"beginTime": "08:15", "weekDays": [1,2,3,4,5]}')
    given = {}
    for name in sched:
        if name not in SCHEDULE_KEYS:
            _schedule_fail(f"unknown key '{name}'. Valid: {', '.join(SCHEDULE_KEYS)}")
        given[name] = sched[name]

    params = {}
    for key in ('beginTime', 'endTime', 'completionTime'):
        raw = given.get(key)
        value = '00:00:00' if raw is None else str(raw).strip()
        if re.fullmatch(r'\d{1,2}:\d{2}', value):
            value = value + ':00'
        m = re.fullmatch(r'(\d{1,2}):(\d{2}):(\d{2})', value)
        if (m is None or int(m.group(1)) > 23 or int(m.group(2)) > 59
                or int(m.group(3)) > 59):
            _schedule_fail(f'{key} = "{raw}": expected HH:MM:SS (or HH:MM), 00:00:00..23:59:59')
        params[key] = f'{int(m.group(1)):02d}:{m.group(2)}:{m.group(3)}'

    for key in ('beginDate', 'endDate'):
        raw = given.get(key)
        value = '0001-01-01' if raw is None else str(raw).strip()
        ok = re.fullmatch(r'\d{4}-\d{2}-\d{2}', value) is not None
        if ok:
            try:
                datetime.datetime.strptime(value, '%Y-%m-%d')
            except ValueError:
                ok = False
        if not ok:
            _schedule_fail(f'{key} = "{raw}": expected a date YYYY-MM-DD')
        params[key] = value

    for key, default, low, high in SCHEDULE_INTS:
        raw = given.get(key)
        value = default
        if raw is not None:
            if not _is_schedule_int(raw):
                _schedule_fail(f'{key} = {raw}: expected an integer {low}..{high}')
            value = int(raw)
            if value < low or value > high:
                _schedule_fail(f'{key} = {value}: expected an integer {low}..{high}')
        params[key] = str(value)

    for key, high in (('weekDays', 7), ('months', 12)):
        raw = given.get(key)
        if raw is None:
            params[key] = ' '.join(str(i) for i in range(1, high + 1))
            continue
        values = raw if isinstance(raw, list) else [raw]
        numbers = []
        for element in values:
            if not _is_schedule_int(element):
                _schedule_fail(f'{key} contains "{element}": expected integers 1..{high}')
            number = int(element)
            if number < 1 or number > high:
                _schedule_fail(f'{key} contains "{element}": expected integers 1..{high}')
            numbers.append(number)
        params[key] = ' '.join(str(n) for n in sorted(set(numbers)))
    return params


# ---------------------------------------------------------------------------
# XML builder (lines list)
# ---------------------------------------------------------------------------

lines = []

def X(text):
    lines.append(text)

def emit_mltext(indent, tag, text):
    # None / empty string -> self-closing tag; a dict -> one item per language.
    if text is None or (isinstance(text, str) and text == '') or not text:
        X(f'{indent}<{tag}/>')
        return
    X(f'{indent}<{tag}>')
    emit_ml_items(f'{indent}\t', text)
    X(f'{indent}</{tag}>')

# ---------------------------------------------------------------------------
# CamelCase splitter
# ---------------------------------------------------------------------------

def split_camel_case(name):
    if not name:
        return name
    result = re.sub(r'([а-яё])([А-ЯЁ])', r'\1 \2', name)
    result = re.sub(r'([a-z])([A-Z])', r'\1 \2', result)
    if len(result) > 1:
        result = result[0] + result[1:].lower()
    return result

# ---------------------------------------------------------------------------
# 1. Load and validate JSON
# ---------------------------------------------------------------------------

parser = argparse.ArgumentParser(allow_abbrev=False)
parser.add_argument('-JsonPath', required=True)
parser.add_argument('-OutputDir', required=True)
parser.add_argument('-Force', action='store_true')
args = parser.parse_args()

json_path = args.JsonPath
output_dir = args.OutputDir
force = args.Force
_write_root = os.path.realpath(output_dir)

json_text = read_json_input(json_path)
defn = parse_json_input(json_text, json_path)

support_guard.assert_edit_allowed(output_dir, "editable")

# --- Batch mode: JSON array of objects ---
if isinstance(defn, list):
    batch_ok = 0
    batch_fail = 0
    for idx, item in enumerate(defn, 1):
        tmp_fd, tmp_path = tempfile.mkstemp(suffix='.json', prefix=f'meta-compile-batch-{idx}-')
        try:
            with os.fdopen(tmp_fd, 'w', encoding='utf-8') as f:
                json.dump(item, f, ensure_ascii=False, indent=2)
            cmd = [sys.executable, __file__, '-JsonPath', tmp_path, '-OutputDir', output_dir]
            if force:
                cmd.append('-Force')
            rc = subprocess.call(cmd)
            if rc == 0:
                batch_ok += 1
            else:
                batch_fail += 1
        finally:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
    print()
    print(f"=== Batch: {len(defn)} objects, {batch_ok} compiled, {batch_fail} failed ===")
    sys.exit(1 if batch_fail > 0 else 0)

# Normalize field synonyms: accept "objectType" as alias for "type"
if not defn.get('type') and defn.get('objectType'):
    defn['type'] = defn['objectType']

# Object type synonyms (Russian -> English)
object_type_synonyms = {
    'Справочник': 'Catalog',
    'Каталог': 'Catalog',
    'Документ': 'Document',
    'Перечисление': 'Enum',
    'Константа': 'Constant',
    'РегистрСведений': 'InformationRegister',
    'РегистрНакопления': 'AccumulationRegister',
    'РегистрБухгалтерии': 'AccountingRegister',
    'РегистрРасчёта': 'CalculationRegister',
    'РегистрРасчета': 'CalculationRegister',
    'ПланСчетов': 'ChartOfAccounts',
    'ПланВидовХарактеристик': 'ChartOfCharacteristicTypes',
    'ПланВидовРасчёта': 'ChartOfCalculationTypes',
    'ПланВидовРасчета': 'ChartOfCalculationTypes',
    'БизнесПроцесс': 'BusinessProcess',
    'Задача': 'Task',
    'ПланОбмена': 'ExchangePlan',
    'ЖурналДокументов': 'DocumentJournal',
    'Отчёт': 'Report',
    'Отчет': 'Report',
    'Обработка': 'DataProcessor',
    'ОбщийМодуль': 'CommonModule',
    'РегламентноеЗадание': 'ScheduledJob',
    'ПодпискаНаСобытие': 'EventSubscription',
    'HTTPСервис': 'HTTPService',
    'ВебСервис': 'WebService',
    'ОпределяемыйТип': 'DefinedType',
    'ФункциональнаяОпция': 'FunctionalOption',
    'ОбщийРеквизит': 'CommonAttribute',
    'ОбщаяКоманда': 'CommonCommand',
    'ОбщаяФорма': 'CommonForm',
    'ОбщаяКартинка': 'CommonPicture',
    'ОбщийМакет': 'CommonTemplate',
    'ГруппаКоманд': 'CommandGroup',
    'Нумератор': 'DocumentNumerator',
    'КритерийОтбора': 'FilterCriterion',
    'ПараметрФункциональныхОпций': 'FunctionalOptionsParameter',
    'Последовательность': 'Sequence',
    'ПараметрСеанса': 'SessionParameter',
    'ХранилищеНастроек': 'SettingsStorage',
    'WSСсылка': 'WSReference',
    'ВнешнийИсточникДанных': 'ExternalDataSource',
}

# Enum property value synonyms — model often gets these slightly wrong
enum_value_aliases = {
    # RegisterType (AccumulationRegister)
    'Balances': 'Balance', 'Остатки': 'Balance', 'Обороты': 'Turnovers',
    # WriteMode (InformationRegister)
    'RecordSubordinate': 'RecorderSubordinate', 'Subordinate': 'RecorderSubordinate',
    'ПодчинениеРегистратору': 'RecorderSubordinate', 'Независимый': 'Independent',
    # DependenceOnCalculationTypes (ChartOfCalculationTypes)
    'NotDependOnCalculationTypes': 'DontUse', 'NoDependence': 'DontUse', 'NotUsed': 'DontUse',
    'Depend': 'OnActionPeriod', 'ПоПериодуДействия': 'OnActionPeriod',
    # InformationRegisterPeriodicity
    'None': 'Nonperiodical', 'Daily': 'Day', 'Monthly': 'Month',
    'Quarterly': 'Quarter', 'Yearly': 'Year',
    'Непериодический': 'Nonperiodical', 'Секунда': 'Second', 'День': 'Day',
    'Месяц': 'Month', 'Квартал': 'Quarter', 'Год': 'Year',
    'ПозицияРегистратора': 'RecorderPosition',
    # DataLockControlMode
    'Автоматический': 'Automatic', 'Управляемый': 'Managed',
    # FullTextSearch
    'Использовать': 'Use', 'НеИспользовать': 'DontUse',
    # Posting
    'Разрешить': 'Allow', 'Запретить': 'Deny',
    # EditType
    'ВДиалоге': 'InDialog', 'ВСписке': 'InList', 'ОбаСпособа': 'BothWays',
    # DefaultPresentation
    'ВВидеНаименования': 'AsDescription', 'ВВидеКода': 'AsCode',
    # FillChecking
    'НеПроверять': 'DontCheck', 'Ошибка': 'ShowError',
    # Indexing
    'НеИндексировать': 'DontIndex', 'Индексировать': 'Index',
    'ИндексироватьСДопУпорядочиванием': 'IndexWithAdditionalOrder',
}

# Valid enum values per property (from meta-validate)
valid_enum_values = {
    'RegisterType': ['Balance', 'Turnovers'],
    'WriteMode': ['Independent', 'RecorderSubordinate'],
    'InformationRegisterPeriodicity': ['Nonperiodical', 'Second', 'Day', 'Month', 'Quarter', 'Year', 'RecorderPosition'],
    'DependenceOnCalculationTypes': ['DontUse', 'OnActionPeriod', 'OnRegistrationPeriod'],
    # AutomaticAndManaged — only on an external data source and its tables.
    'DataLockControlMode': ['Automatic', 'Managed', 'AutomaticAndManaged'],
    'FullTextSearch': ['Use', 'DontUse'],
    'DataHistory': ['Use', 'DontUse'],
    'DefaultPresentation': ['AsDescription', 'AsCode'],
    # AsNumber («в виде номера») exists only on a Task; the platform rejects it elsewhere.
    'Task.DefaultPresentation': ['AsDescription', 'AsNumber'],
    'Posting': ['Allow', 'Deny'],
    'RealTimePosting': ['Allow', 'Deny'],
    'EditType': ['InDialog', 'InList', 'BothWays'],
    'HierarchyType': ['HierarchyFoldersAndItems', 'HierarchyOfItems'],
    'CodeType': ['String', 'Number'],
    'CodeAllowedLength': ['Variable', 'Fixed'],
    'NumberType': ['String', 'Number'],
    'NumberAllowedLength': ['Variable', 'Fixed'],
    'RegisterRecordsDeletion': ['AutoDelete', 'AutoDeleteOnUnpost', 'AutoDeleteOff'],
    'RegisterRecordsWritingOnPost': ['WriteModified', 'WriteSelected'],
    'ReturnValuesReuse': ['DontUse', 'DuringRequest', 'DuringSession'],
    'ReuseSessions': ['DontUse', 'Use', 'AutoUse'],
    'FillChecking': ['DontCheck', 'ShowError'],
    'Indexing': ['DontIndex', 'Index', 'IndexWithAdditionalOrder'],
    'SubordinationUse': ['ToItems', 'ToFolders', 'ToFoldersAndItems'],
    'CodeSeries': ['WholeCatalog', 'WithinSubordination', 'WithinOwnerSubordination',
                   'WholeCharacteristicKind', 'WholeChartOfAccounts'],
    'ChoiceMode': ['BothWays', 'QuickChoice', 'FromForm'],
    'CreateOnInput': ['Auto', 'Use', 'DontUse'],
    'ChoiceHistoryOnInput': ['Auto', 'DontUse'],
    'PredefinedDataUpdate': ['Auto', 'DontAutoUpdate', 'AutoUpdate'],
    'SearchStringModeOnInputByString': ['Begin', 'AnyPart'],
    'FullTextSearchOnInputByString': ['Use', 'DontUse'],
    'Category': ['NavigationPanel', 'ActionsPanel', 'FormCommandBar', 'FormNavigationPanel'],
    # Values from the platform XSD; those not met in the BP/UNF/ERP dumps were confirmed
    # by load and dump on 8.3.24 and 8.5.1. A name with a different meaning per owner is
    # keyed «Context.Property» only.
    'ChoiceFoldersAndItems': ['Items', 'Folders', 'FoldersAndItems'],
    'NumberPeriodicity': ['Nonperiodical', 'Year', 'Quarter', 'Month', 'Day'],
    'ParameterUseMode': ['Single', 'Multiple'],
    'Representation': ['Auto', 'Text', 'Picture', 'PictureAndText'],
    'OnMainServerUnavalableBehavior': ['Auto', 'MakeDisable', 'DontChangeBehavior'],
    'FormType': ['Managed', 'Ordinary'],
    'MoveBoundaryOnPosting': ['DontMove', 'Move'],
    'SequenceFilling': ['AutoFill', 'AutoFillOff'],
    'TaskNumberAutoPrefix': ['BusinessProcessNumber', 'DontUse'],
    'AutoUse': ['DontUse', 'Use'],
    'DataSeparation': ['DontUse', 'Separate'],
    'UsersSeparation': ['DontUse', 'Separate'],
    'AuthenticationSeparation': ['DontUse', 'Separate'],
    'ConfigurationExtensionsSeparation': ['DontUse', 'Separate'],
    'SeparatedDataUse': ['Independently', 'IndependentlyAndSimultaneously'],
    'TemplateType': ['SpreadsheetDocument', 'BinaryData', 'ActiveDocument', 'HTMLDocument',
                     'TextDocument', 'GeographicalSchema', 'GraphicalSchema',
                     'DataCompositionSchema', 'DataCompositionAppearanceTemplate', 'AddIn'],
    'UseInInterfaceCompatibilityMode': ['Any', 'Taxi', 'Version85'],
    'TypeReductionMode': ['TransformValues', 'DeleteData', 'Deny'],
    'TransactionsIsolationLevel': ['Auto', 'ReadUncommitted', 'ReadCommitted',
                                   'RepeatableRead', 'Serializable'],
    'TableType': ['Table', 'Expression'],
    'TableDataType': ['NonobjectData', 'ObjectData'],
    'ChoiceDataGetModeOnInputByString': ['Directly', 'Background'],
    'HTTPMethod': ['GET', 'HEAD', 'PUT', 'POST', 'DELETE', 'PATCH', 'MERGE', 'OPTIONS',
                   'TRACE', 'CONNECT', 'PROPFIND', 'PROPPATCH', 'MOVE', 'COPY', 'LOCK',
                   'UNLOCK', 'MKCOL', 'Any'],
    'TransferDirection': ['In', 'Out', 'InOut'],
    'ValueChange': ['Clear', 'DontChange'],
    # QuickChoice is boolean on a catalog-like owner; as an enum it appears here only.
    'Constant.QuickChoice': ['Auto', 'Use', 'DontUse'],
    'CommonAttribute.QuickChoice': ['Auto', 'Use', 'DontUse'],
    'Attribute.QuickChoice': ['Auto', 'Use', 'DontUse'],
    # Use: on an attribute and a tabular section — for items/folders; on a common-attribute
    # content item — Auto/Use/DontUse; on a scheduled job it is boolean, on a functional
    # option parameter a list (no common key).
    'Attribute.Use': ['ForItem', 'ForFolder', 'ForFolderAndItem'],
    'TabularSection.Use': ['ForItem', 'ForFolder', 'ForFolderAndItem'],
    'CommonAttributeContent.Use': ['Auto', 'Use', 'DontUse'],
}

def _valid_enum_list(prop_name):
    """A «Type.Property» refinement wins over the common list of the property."""
    valid = valid_enum_values.get(f'{obj_type}.{prop_name}')
    if valid is None:
        valid = valid_enum_values.get(prop_name)
    return valid

def normalize_enum_value(prop_name, value):
    valid = _valid_enum_list(prop_name)
    # 1. Alias dictionary — silent auto-correct. The dictionary is shared by every
    # property, so an alias is taken only when its result is in THIS list
    # (otherwise «None» would become Nonperiodical everywhere).
    if value in enum_value_aliases:
        aliased = enum_value_aliases[value]
        if not valid or aliased in valid:
            return aliased
    # 2. Case-insensitive match against valid values — silent
    if valid:
        for v in valid:
            if v.lower() == value.lower():
                return v
        # 3. Known property, unknown value — error with hint
        print(f"Invalid value '{value}' for property '{prop_name}'. Valid values: {', '.join(valid)}", file=sys.stderr)
        sys.exit(1)
    # 4. Unknown property — pass-through (no validation data)
    return value

def convert_from_quick_choice_bool(value):
    """QuickChoice in the DSL may be a boolean: true -> Use, false -> DontUse."""
    if isinstance(value, bool):
        return 'Use' if value else 'DontUse'
    if value == 'true':
        return 'Use'
    if value == 'false':
        return 'DontUse'
    return None

def get_enum_field(obj, field, prop_name):
    """An enum value from a DSL object field. Absent is only None or an empty
    string: false is a value and is checked by the list, not silently replaced
    by the default."""
    if obj is None or not isinstance(obj, dict):
        return ''
    val = obj.get(field)
    if val is None or str(val) == '':
        return ''
    return normalize_enum_value(prop_name, str(val))

def get_enum_prop(prop_name, field_name, default):
    val = defn.get(field_name)
    # Absent is only None or an empty string: a false enum value is a value.
    if val is None or str(val) == '':
        return normalize_enum_value(prop_name, default)
    if prop_name == 'QuickChoice':
        qcb = convert_from_quick_choice_bool(val)
        if qcb:
            return qcb
    return normalize_enum_value(prop_name, str(val))

# ---------------------------------------------------------------------------
# Generic property emitters (ported from meta-compile.ps1 v1.68).
# The forgiving-input helpers they build on live in _common/meta_dsl.py.
# ---------------------------------------------------------------------------

def test_def_key(name):
    """True when the JSON definition mentions the key at all — distinguishes
    "not specified" (use the default) from "explicitly empty"."""
    return isinstance(defn, dict) and name in defn


def get_bool_prop(field_name, default):
    return get_dsl_bool(defn, [field_name], default)


def emit_ml_items(indent, val):
    """Multi-language items. A dict is {lang: text}; anything else is ru text."""
    if isinstance(val, dict):
        for k, v in val.items():
            X(f'{indent}<v8:item>')
            X(f'{indent}\t<v8:lang>{k}</v8:lang>')
            X(f'{indent}\t<v8:content>{meta_dsl.esc_xml_text(v)}</v8:content>')
            X(f'{indent}</v8:item>')
    else:
        X(f'{indent}<v8:item>')
        X(f'{indent}\t<v8:lang>ru</v8:lang>')
        X(f'{indent}\t<v8:content>{meta_dsl.esc_xml_text(val)}</v8:content>')
        X(f'{indent}</v8:item>')


def emit_dsl(fragment):
    """Emit a multi-line fragment produced by meta_dsl (which joins with CRLF)
    through X(), one line at a time, so the writer keeps a single line list."""
    for line in fragment.replace('\r\n', '\n').split('\n'):
        X(line)


def emit_min_max_value(indent, tag, val):
    X(f'{indent}{meta_dsl.build_min_max_value_xml(tag, val)}')


def _is_empty_ref(value):
    """The decompiler's empty-reference marker {emptyRef: true}. Arrays are excluded
    explicitly: a list's `emptyRef` would expand to its members' properties."""
    if value is None or isinstance(value, (str, list, tuple)):
        return False
    return bool(get_dsl_bool(value, ['emptyRef'], False))


def choice_parameter_links_xml(indent, cpl, tag='ChoiceParameterLinks'):
    """ChoiceParameterLinks — [{name, dataPath, valueChange?}]. valueChange defaults
    to Clear (the .ps1 canon). The tag differs by owner: a plain one on an attribute,
    `xr:` on a standard attribute."""
    items = cpl if isinstance(cpl, list) else ([cpl] if cpl else [])
    if not items:
        return f'{indent}<{tag}/>'
    out = [f'{indent}<{tag}>']
    for lk in items:
        if isinstance(lk, str):
            lk = meta_dsl.parse_ch_link_shorthand(lk)
        name = meta_dsl.get_ch_el_prop(lk, ['name', 'имя']) or ''
        dp = meta_dsl.expand_data_path(meta_dsl.get_ch_el_prop(lk, ['dataPath', 'path', 'путь']) or '')
        vc_raw = meta_dsl.get_ch_el_prop(lk, ['valueChange', 'режимИзменения'])
        vc = 'Clear'
        if vc_raw:
            low = str(vc_raw).lower()
            if re.match(r'^(clear|очистить|очистка)$', low):
                vc = 'Clear'
            elif re.match(r'^(dontchange|неизменять|неменять|нет)$', low):
                vc = 'DontChange'
            else:
                vc = normalize_enum_value('ValueChange', str(vc_raw))
        out.append(f'{indent}\t<xr:Link>')
        out.append(f'{indent}\t\t<xr:Name>{esc_xml(str(name))}</xr:Name>')
        out.append(f'{indent}\t\t<xr:DataPath xsi:type="xs:string">{esc_xml(str(dp))}</xr:DataPath>')
        out.append(f'{indent}\t\t<xr:ValueChange>{vc}</xr:ValueChange>')
        out.append(f'{indent}\t</xr:Link>')
    out.append(f'{indent}</{tag}>')
    return '\n'.join(out)


def choice_parameters_xml(indent, cp, tag='ChoiceParameters'):
    """ChoiceParameters — [{name, type?, value?}]. An empty-reference marker keeps the
    DesignTimeRef type; a list becomes v8:FixedArray with v8:Value children; no value
    at all -> nil."""
    items = cp if isinstance(cp, list) else ([cp] if cp else [])
    if not items:
        return f'{indent}<{tag}/>'
    out = [f'{indent}<{tag}>']
    for item in items:
        if isinstance(item, str):
            item = meta_dsl.parse_ch_param_shorthand(item)
        name = meta_dsl.get_ch_el_prop(item, ['name', 'имя']) or ''
        ptype = meta_dsl.get_ch_el_prop(item, ['type', 'тип'])
        has_val = isinstance(item, dict) and ('value' in item or 'значение' in item)
        val = item.get('value', item.get('значение')) if has_val else None
        val_is_array = isinstance(val, (list, tuple))
        out.append(f'{indent}\t<app:item name="{esc_xml(str(name))}">')
        if not has_val:
            out.append(f'{indent}\t\t<app:value xsi:nil="true"/>')
        elif _is_empty_ref(val):
            out.append(f'{indent}\t\t<app:value xsi:type="xr:DesignTimeRef"/>')
        elif val_is_array:
            out.append(f'{indent}\t\t<app:value xsi:type="v8:FixedArray">')
            for v in val:
                if v is None:
                    out.append(f'{indent}\t\t\t<v8:Value xsi:nil="true"/>')
                    continue
                if _is_empty_ref(v):
                    out.append(f'{indent}\t\t\t<v8:Value xsi:type="xr:DesignTimeRef"/>')
                    continue
                norm = meta_dsl.normalize_choice_value_t(v, ptype)
                if norm['Text'] == '':
                    out.append(f'{indent}\t\t\t<v8:Value xsi:type="{norm["XsiType"]}"/>')
                else:
                    out.append(f'{indent}\t\t\t<v8:Value xsi:type="{norm["XsiType"]}">'
                               f'{meta_dsl.esc_xml_text(norm["Text"])}</v8:Value>')
            out.append(f'{indent}\t\t</app:value>')
        else:
            norm = meta_dsl.normalize_choice_value_t(val, ptype)
            if norm['Text'] == '':
                out.append(f'{indent}\t\t<app:value xsi:type="{norm["XsiType"]}"/>')
            else:
                out.append(f'{indent}\t\t<app:value xsi:type="{norm["XsiType"]}">'
                           f'{meta_dsl.esc_xml_text(norm["Text"])}</app:value>')
        out.append(f'{indent}\t</app:item>')
    out.append(f'{indent}</{tag}>')
    return '\n'.join(out)


def emit_choice_parameter_links(indent, cpl, tag='ChoiceParameterLinks'):
    emit_dsl(choice_parameter_links_xml(indent, cpl, tag))


def emit_choice_parameters(indent, cp, tag='ChoiceParameters'):
    emit_dsl(choice_parameters_xml(indent, cp, tag))


def emit_link_by_type(indent, spec):
    emit_dsl(meta_dsl.build_link_by_type_xml(indent, spec))


def emit_verbatim_ref(indent, tag, val):
    """A reference emitted exactly as given (no normalisation)."""
    if val:
        X(f'{indent}<{tag}>{esc_xml(str(val))}</{tag}>')
    else:
        X(f'{indent}<{tag}/>')


def normalize_form_ref(s):
    """Forgiving form reference: Russian metadata root -> English, "Форма" ->
    "Form", and a bare 3-part path gets the missing "Form" segment
    ("Справочник.Валюты.ФормаЭлемента" -> "Catalog.Валюты.Form.ФормаЭлемента")."""
    if not s:
        return s
    parts = str(s).split('.')
    if len(parts) < 3:
        return s
    root = meta_dsl.FILL_REF_ROOTS.get(parts[0].lower())
    if root:
        parts[0] = root
    for k in range(1, len(parts)):
        if parts[k].lower() == 'форма':
            parts[k] = 'Form'
    if 'Form' not in parts and len(parts) == 3:
        parts = [parts[0], parts[1], 'Form', parts[2]]
    return '.'.join(parts)


def emit_form_ref(indent, tag, val):
    if val:
        X(f'{indent}<{tag}>{esc_xml(normalize_form_ref(str(val)))}</{tag}>')
    else:
        X(f'{indent}<{tag}/>')


def emit_field_block(indent, tag, fields):
    """<Tag> holding a list of <xr:Field> (InputByString / DataLockFields).
    `fields` are already-expanded full paths; empty -> self-closing tag."""
    arr = [f for f in (fields or []) if str(f) != '']
    if not arr:
        X(f'{indent}<{tag}/>')
        return
    X(f'{indent}<{tag}>')
    for f in arr:
        X(f'{indent}\t<xr:Field>{esc_xml(str(f))}</xr:Field>')
    X(f'{indent}</{tag}>')


def emit_md_ref_list(indent, tag, items):
    arr = list(items) if items else []
    if not arr:
        X(f'{indent}<{tag}/>')
        return
    X(f'{indent}<{tag}>')
    for it in arr:
        X(f'{indent}\t<xr:Item xsi:type="xr:MDObjectRef">'
          f'{esc_xml(meta_dsl.normalize_md_object_ref(str(it)))}</xr:Item>')
    X(f'{indent}</{tag}>')


def emit_based_on(indent, items):
    emit_md_ref_list(indent, 'BasedOn', [i for i in (items or []) if i])


# --- Characteristics ---

def resolve_char_std_en(name):
    n = str(name).lower()
    if n in ('ref', 'ссылка'):
        return 'Ref'
    if n in ('parent', 'родитель'):
        return 'Parent'
    if n in ('owner', 'владелец'):
        return 'Owner'
    return None


CHAR_FROM_TABULAR_ROOTS = ('Catalog', 'Document', 'ChartOfCharacteristicTypes',
                           'ChartOfCalculationTypes', 'ChartOfAccounts', 'ExchangePlan',
                           'BusinessProcess', 'Task')
CHAR_PART_SYNONYMS = {'ТабличнаяЧасть': 'TabularSection', 'Измерение': 'Dimension',
                      'Ресурс': 'Resource', 'Реквизит': 'Attribute'}


def normalize_char_from(frm):
    """Forgiving `from` path of a characteristic source."""
    if not frm:
        return frm
    parts = str(frm).split('.')
    if parts[0] in object_type_synonyms:
        parts[0] = object_type_synonyms[parts[0]]
    for i in range(1, len(parts)):
        parts[i] = CHAR_PART_SYNONYMS.get(parts[i], parts[i])
    if len(parts) == 3 and parts[0] in CHAR_FROM_TABULAR_ROOTS:
        parts = [parts[0], parts[1], 'TabularSection', parts[2]]
    return '.'.join(parts)


def expand_char_field(field, frm):
    s = str(field) if field is not None else ''
    if not s:
        return s
    if s == '-1':      # field not set (an "empty" characteristic) — keep as is
        return '-1'
    if re.match(r'^(StandardAttribute|Attribute|Dimension|Resource)\.', s):
        return f'{frm}.{s}'
    if '.' not in s:
        en = resolve_char_std_en(s)
        if en:
            return f'{frm}.StandardAttribute.{en}'
        return f'{frm}.Attribute.{s}'
    return s


def get_char_int_field(obj, names):
    """A numeric flag field of Characteristics (default -1). Polymorphic: usually a
    number, but DataPathField sometimes carries a PATH to a field (8 cases in the
    corpus) — then the string is passed through, an int() would crash on it."""
    v = meta_dsl.get_ch_el_prop(obj, names)
    if v is None or str(v) == '':
        return -1
    if re.match(r'^-?\d+$', str(v)):
        return int(v)
    return str(v)


def emit_characteristics(indent, chars):
    items = chars if isinstance(chars, list) else ([chars] if chars else [])
    if not items:
        X(f'{indent}<Characteristics/>')
        return
    g = meta_dsl.get_ch_el_prop
    X(f'{indent}<Characteristics>')
    for ch in items:
        types = g(ch, ['types', 'characteristicTypes', 'типы'])
        values = g(ch, ['values', 'characteristicValues', 'значения'])
        t_from = normalize_char_from(str(g(types, ['from', 'source', 'источник']) or ''))
        v_from = normalize_char_from(str(g(values, ['from', 'source', 'источник']) or ''))
        key = expand_char_field(g(types, ['key', 'keyField']), t_from)
        tff = expand_char_field(g(types, ['filterField', 'typesFilterField']), t_from)
        obj_f = expand_char_field(g(values, ['object', 'objectField']), v_from)
        typ_f = expand_char_field(g(values, ['type', 'typeField']), v_from)
        val_f = expand_char_field(g(values, ['value', 'valueField']), v_from)
        # numeric flag fields (usually -1, occasionally 0)
        dpf = get_char_int_field(types, ['dataPathField'])
        mvu = get_char_int_field(types, ['multipleValuesUseField'])
        mvk = get_char_int_field(values, ['multipleValuesKeyField'])
        mvo = get_char_int_field(values, ['multipleValuesOrderField'])

        X(f'{indent}\t<xr:Characteristic>')
        X(f'{indent}\t\t<xr:CharacteristicTypes from="{esc_xml(t_from)}">')
        X(f'{indent}\t\t\t<xr:KeyField>{esc_xml(key)}</xr:KeyField>')
        X(f'{indent}\t\t\t<xr:TypesFilterField>{esc_xml(tff)}</xr:TypesFilterField>')
        # filterValue: None -> nil; bare -> xs:string; full path -> DesignTimeRef; bool -> xs:boolean
        tfv_raw = g(types, ['filterValue', 'typesFilterValue'])
        if tfv_raw is None:
            X(f'{indent}\t\t\t<xr:TypesFilterValue xsi:nil="true"/>')
        else:
            n = meta_dsl.normalize_choice_value(tfv_raw)
            if n['Text'] == '':
                X(f'{indent}\t\t\t<xr:TypesFilterValue xsi:type="{n["XsiType"]}"/>')
            else:
                X(f'{indent}\t\t\t<xr:TypesFilterValue xsi:type="{n["XsiType"]}">'
                  f'{esc_xml(n["Text"])}</xr:TypesFilterValue>')
        # A numeric value (usually -1 or 0) goes as is; a path is expanded like any
        # other characteristic field (expanding the number would give ".Attribute.0").
        dpf_out = (str(dpf) if re.match(r'^-?\d+$', str(dpf))
                   else esc_xml(expand_char_field(str(dpf), t_from)))
        X(f'{indent}\t\t\t<xr:DataPathField>{dpf_out}</xr:DataPathField>')
        X(f'{indent}\t\t\t<xr:MultipleValuesUseField>{mvu}</xr:MultipleValuesUseField>')
        X(f'{indent}\t\t</xr:CharacteristicTypes>')
        X(f'{indent}\t\t<xr:CharacteristicValues from="{esc_xml(v_from)}">')
        X(f'{indent}\t\t\t<xr:ObjectField>{esc_xml(obj_f)}</xr:ObjectField>')
        X(f'{indent}\t\t\t<xr:TypeField>{esc_xml(typ_f)}</xr:TypeField>')
        X(f'{indent}\t\t\t<xr:ValueField>{esc_xml(val_f)}</xr:ValueField>')
        X(f'{indent}\t\t\t<xr:MultipleValuesKeyField>{mvk}</xr:MultipleValuesKeyField>')
        X(f'{indent}\t\t\t<xr:MultipleValuesOrderField>{mvo}</xr:MultipleValuesOrderField>')
        X(f'{indent}\t\t</xr:CharacteristicValues>')
        X(f'{indent}\t</xr:Characteristic>')
    X(f'{indent}</Characteristics>')



if not defn.get('type'):
    print("JSON must have 'type' field", file=sys.stderr)
    sys.exit(1)

obj_type = str(defn['type'])
if obj_type in object_type_synonyms:
    obj_type = object_type_synonyms[obj_type]

valid_types = [
    'Catalog', 'Document', 'Enum', 'Constant', 'InformationRegister',
    'AccumulationRegister', 'AccountingRegister', 'CalculationRegister',
    'ChartOfAccounts', 'ChartOfCharacteristicTypes', 'ChartOfCalculationTypes',
    'BusinessProcess', 'Task', 'ExchangePlan', 'DocumentJournal',
    'Report', 'DataProcessor', 'CommonModule', 'ScheduledJob',
    'EventSubscription', 'HTTPService', 'WebService', 'DefinedType',
    'CommonAttribute', 'CommonCommand', 'CommonForm', 'CommonPicture', 'CommonTemplate',
    'CommandGroup', 'DocumentNumerator', 'FilterCriterion', 'FunctionalOption',
    'FunctionalOptionsParameter', 'Sequence', 'SessionParameter', 'SettingsStorage',
    'WSReference', 'ExternalDataSource',
]
# -notin is case-insensitive in PowerShell, so "catalog" passed the check and then
# went into the tag name and Configuration.xml verbatim; here the case is forgiven
# and normalized to the canon spelling.
canon_type = next((t for t in valid_types if t.lower() == obj_type.lower()), None)
if canon_type:
    obj_type = canon_type
if obj_type not in valid_types:
    print(f"Unsupported type: {obj_type}. Valid: {', '.join(valid_types)}", file=sys.stderr)
    sys.exit(1)

if not defn.get('name'):
    print("JSON must have 'name' field", file=sys.stderr)
    sys.exit(1)

obj_name = str(defn['name'])

# Hand the shared DSL helpers this script's primitives and the object context.
# resolve_type_str is assigned after the type tables are built, below.
meta_dsl.ctx.esc_xml = esc_xml
meta_dsl.ctx.obj_type = obj_type
meta_dsl.ctx.obj_name = obj_name

# `modules` (default true) and `schedule` are read BEFORE the first write, exactly as the
# canonical .ps1 does: `modules: false` skips the four empty module stubs (a report on a
# DCS with no code); a bad `schedule` key or value is a refusal with no files written.
create_object_modules = get_dsl_bool(defn, ['modules'], True)
schedule_params = None
if isinstance(defn, dict) and defn.get('schedule') is not None:
    if obj_type != 'ScheduledJob':
        print(f'[ERROR] schedule is only valid for type ScheduledJob (got {obj_type})',
              file=sys.stderr)
        sys.exit(1)
    schedule_params = get_schedule_params(defn['schedule'])

# Auto-synonym
synonym = str(defn['synonym']) if defn.get('synonym') else split_camel_case(obj_name)
comment = str(defn['comment']) if defn.get('comment') else ''

# ---------------------------------------------------------------------------
# 4. Type system
# ---------------------------------------------------------------------------

type_synonyms = {
    'число': 'Number',
    'строка': 'String',
    'булево': 'Boolean',
    'дата': 'Date',
    'датавремя': 'DateTime',
    'время': 'Time',
    'time': 'Time',
    # ValueStorage / UUID — forgiving input (the Russian form -> canon).
    'valuestorage': 'ValueStorage',
    # base64Binary is the XML type name of BinaryData: the platform reads
    # xs:base64Binary as ДвоичныеДанные (measured on 8.3.24).
    'base64binary': 'BinaryData',
    # BinaryData is a SEPARATE type, not ValueStorage: the platform writes it as
    # xs:base64Binary with qualifiers (fields of external data sources).
    'binarydata': 'BinaryData',
    'двоичныеданные': 'BinaryData',
    'хранилищезначений': 'ValueStorage',
    'хранилищезначения': 'ValueStorage',
    'uuid': 'UUID',
    'уникальныйидентификатор': 'UUID',
    # DB types — forgiving input for a model that designs an external source from an
    # information_schema. Mapping measured on PostgreSQL: the same Configurator gives
    # when importing a table structure. Only unambiguous ones: boolean is NOT included
    # (it is Boolean in the DSL, while psqlODBC imports it as String(5)).
    'integer': 'Number(10,0)',
    'int': 'Number(10,0)',
    'int4': 'Number(10,0)',
    'bigint': 'Number(19,0)',
    'int8': 'Number(19,0)',
    'smallint': 'Number(5,0)',
    'int2': 'Number(5,0)',
    'varchar': 'String',
    'character varying': 'String',
    'numeric': 'Number',
    'decimal': 'Number',
    'timestamp': 'DateTime',
    'bytea': 'BinaryData',
    'таблицазначений': 'ValueTable',
    'деревозначений': 'ValueTree',
    'списокзначений': 'ValueListType',
    'стандартныйпериод': 'StandardPeriod',
    'number': 'Number',
    'string': 'String',
    'boolean': 'Boolean',
    'date': 'Date',
    'datetime': 'DateTime',
    'bool': 'Boolean',
    # Reference synonyms (Russian, lowercase)
    'справочникссылка': 'CatalogRef',
    'документссылка': 'DocumentRef',
    'перечислениессылка': 'EnumRef',
    'плансчетовссылка': 'ChartOfAccountsRef',
    'планвидовхарактеристикссылка': 'ChartOfCharacteristicTypesRef',
    'планвидоврасчётассылка': 'ChartOfCalculationTypesRef',
    'планвидоврасчетассылка': 'ChartOfCalculationTypesRef',
    'планобменассылка': 'ExchangePlanRef',
    'бизнеспроцессссылка': 'BusinessProcessRef',
    'задачассылка': 'TaskRef',
    'определяемыйтип': 'DefinedType',
    'definedtype': 'DefinedType',
    # English lowercase ref synonyms
    'catalogref': 'CatalogRef',
    'documentref': 'DocumentRef',
    'enumref': 'EnumRef',
    'внешнийисточникданныхтаблицассылка': 'ExternalDataSourceTableRef',
    'бизнеспроцессменеджер': 'BusinessProcessManager',
    'бизнеспроцессобъект': 'BusinessProcessObject',
    'документменеджер': 'DocumentManager',
    'документобъект': 'DocumentObject',
    'журналдокументовменеджер': 'DocumentJournalManager',
    'задачаменеджер': 'TaskManager',
    'задачаобъект': 'TaskObject',
    'константаменеджерзначения': 'ConstantValueManager',
    'любаяссылка': 'AnyRef',
    'любаяссылкаиб': 'AnyIBRef',
    'наборзаписейперерасчета': 'RecalculationRecordSet',
    'наборзаписейпоследовательности': 'SequenceRecordSet',
    'наборзаписейрб': 'AccountingRegisterRecordSet',
    'наборзаписейрн': 'AccumulationRegisterRecordSet',
    'наборзаписейрр': 'CalculationRegisterRecordSet',
    'наборзаписейрс': 'InformationRegisterRecordSet',
    'обработкаменеджер': 'DataProcessorManager',
    'отчетменеджер': 'ReportManager',
    'пврменеджер': 'ChartOfCalculationTypesManager',
    'пвробъект': 'ChartOfCalculationTypesObject',
    'пврссылка': 'ChartOfCalculationTypesRef',
    'пвхменеджер': 'ChartOfCharacteristicTypesManager',
    'пвхобъект': 'ChartOfCharacteristicTypesObject',
    'пвхссылка': 'ChartOfCharacteristicTypesRef',
    'перечислениеменеджер': 'EnumManager',
    'планобменаменеджер': 'ExchangePlanManager',
    'планобменаобъект': 'ExchangePlanObject',
    'плансчетовменеджер': 'ChartOfAccountsManager',
    'плансчетовобъект': 'ChartOfAccountsObject',
    'регистрбухгалтериименеджер': 'AccountingRegisterManager',
    'регистрнакопленияменеджер': 'AccumulationRegisterManager',
    'регистррасчетаменеджер': 'CalculationRegisterManager',
    'регистрсведенийменеджер': 'InformationRegisterManager',
    'справочникменеджер': 'CatalogManager',
    'справочникобъект': 'CatalogObject',
    'характеристика': 'Characteristic',
}

def resolve_type_str(type_str):
    if not type_str:
        return type_str
    # Forgiving input: a leading prefix arrives pasted from a dump. Stripping it is
    # required for the dictionary lookup; cfg: always means the current configuration.
    # A generated dNpM: is stripped only from a reference type with a dot: alone the
    # prefix is ambiguous (in a form d5p1:Chart etc. address other namespaces).
    if type_str.startswith('cfg:'):
        type_str = type_str[4:]
    elif '.' in type_str and re.match(r'^d\d+p\d+:', type_str):
        type_str = type_str[type_str.index(':') + 1:]
    # Tails that meta-info appends to a type set: "(все)"/"(all)" and a composition
    # counter. Only those known forms are cut: parentheses belong to parameterized
    # types (Number(15,2)), a blind cut would break them.
    type_str = re.sub(r'\s*\((?:все|all)\)\s*$', '', type_str).strip()
    type_str = re.sub(r'\s*[—-]\s*(?:типов|types):\s*\d+\s*$', '', type_str).strip()
    type_str = re.sub(r'\s*\((?:типов|types):\s*\d+\)\s*$', '', type_str).strip()
    # Parameterized types: Number(15,2), Строка(100), etc.
    m = re.match(r'^([^(]+)\((.+)\)$', type_str)
    if m:
        base_name = m.group(1).strip()
        params = m.group(2)
        resolved = type_synonyms.get(base_name.lower())
        if resolved:
            return f'{resolved}({params})'
        return type_str
    # Reference types: СправочникСсылка.Организации -> CatalogRef.Организации
    if '.' in type_str:
        dot_idx = type_str.index('.')
        prefix = type_str[:dot_idx]
        suffix = type_str[dot_idx:]  # includes the dot
        resolved = type_synonyms.get(prefix.lower())
        if resolved:
            return f'{resolved}{suffix}'
        return type_str
    # Simple name lookup
    resolved = type_synonyms.get(type_str.lower())
    if resolved:
        return resolved
    return type_str


meta_dsl.ctx.resolve_type_str = resolve_type_str

# Platform types that need the v8: prefix (collections / periods, common on
# data-processor and report attributes).
V8_PLATFORM_TYPES = ('ValueTable', 'ValueTree', 'ValueList', 'ValueListType', 'StandardPeriod',
                     'StandardBeginningDate', 'PointInTime', 'TypeDescription',
                     'FixedArray', 'FixedMap', 'FixedStructure')
# Types living in their own namespace (declared locally on <v8:Type>).
TYPE_NAMESPACE_MAP = {
    'Chart': ('http://v8.1c.ru/8.2/data/chart', 'd5p1'),
    'SettingsComposer': ('http://v8.1c.ru/8.1/data-composition-system/settings', 'dcsset'),
    'SpreadsheetDocument': ('http://v8.1c.ru/8.2/data/spreadsheet', 'mxl'),
}
# current-config (cfg:, declared at the root): bare types and object types.
# Reference types (*Ref.X / DefinedType.X) go through a local d5p1 instead.
CFG_BARE_TYPES = ('ConstantsSet', 'ReportBuilder', 'FilterCriterion')
CFG_OBJECT_KINDS = ('Catalog', 'Document', 'Enum', 'ChartOfAccounts', 'ChartOfCharacteristicTypes',
                    'ChartOfCalculationTypes', 'ExchangePlan', 'BusinessProcess', 'Task',
                    'InformationRegister', 'AccumulationRegister', 'AccountingRegister',
                    'CalculationRegister', 'DataProcessor', 'Report', 'DocumentJournal',
                    'Constant', 'ConstantValue', 'Sequence', 'Recalculation')
REF_KIND_RE = (r'^(CatalogRef|DocumentRef|EnumRef|ChartOfAccountsRef|ChartOfCharacteristicTypesRef|'
               r'ChartOfCalculationTypesRef|ExchangePlanRef|BusinessProcessRef|'
               r'BusinessProcessRoutePointRef|TaskRef)')


def parse_primitive_type(type_str, def_digits=10, def_fraction=0, def_length=10):
    """Parse a DSL primitive type: Number / String / Date / DateTime / Time.

    Synonyms (decimal, numeric, Число, Строка, Дата …), any case, spaces inside
    the parentheses. Returns None when it is not a primitive, a dict with
    'Error' when the base is recognized but the parameters are not, otherwise
    the qualifier description. Mirrors Parse-PrimitiveType of the .ps1.
    """
    m = re.match(r'^\s*([^\s(]+)\s*(\(.*)?$', type_str)
    if not m:
        return None
    rest = m.group(2) or ''
    kind = {
        'number': 'Number', 'decimal': 'Number', 'numeric': 'Number', 'число': 'Number',
        'string': 'String', 'строка': 'String',
        'date': 'Date', 'дата': 'Date', 'datetime': 'DateTime', 'датавремя': 'DateTime',
        'time': 'Time', 'время': 'Time',
    }.get(m.group(1).lower())
    if not kind:
        return None
    bad = {'Error': f"Invalid type '{type_str}'. Expected Number, Number(D), Number(D,F), "
                    "Number(D,F,nonneg), String, String(N), String(N,fixed), Date, DateTime, Time"}
    parts = []
    if rest:
        rm = re.match(r'^\((.*)\)\s*$', rest)
        if not rm:
            return bad
        parts = [p.strip().lower() for p in rm.group(1).split(',')]
    if kind == 'Number':
        sign = 'Any'
        if parts and parts[-1] in ('nonneg', 'any'):
            if parts[-1] == 'nonneg':
                sign = 'Nonnegative'
            parts = parts[:-1]
        if len(parts) > 2:
            return bad
        for p in parts:
            if not re.match(r'^[0-9]{1,9}$', p):
                return bad
        digits = int(parts[0]) if len(parts) >= 1 else def_digits
        fraction = int(parts[1]) if len(parts) >= 2 else (0 if len(parts) == 1 else def_fraction)
        # The platform silently zeroes a fractional part on an unlimited number (0,F)
        if digits > 38 or fraction > digits:
            return bad
        return {'Kind': 'Number', 'Digits': digits, 'Fraction': fraction, 'Sign': sign}
    if kind == 'String':
        allowed = 'Variable'
        if len(parts) == 2:
            if parts[1] in ('fixed', 'fix'):
                allowed = 'Fixed'
            elif parts[1] != 'variable':
                return bad
        if len(parts) > 2 or (parts and not re.match(r'^[0-9]{1,9}$', parts[0])):
            return bad
        length = int(parts[0]) if parts else def_length
        # The platform silently drops a fixed length on an unlimited string
        if allowed == 'Fixed' and length == 0:
            return bad
        return {'Kind': 'String', 'Length': length, 'Allowed': allowed}
    if parts:
        return bad
    return {'Kind': 'Date', 'Fractions': kind}


def warn_defined_type_in_composite(start):
    """A defined type / characteristic may be chosen only alone in the Configurator.

    The loader accepts a composite one (a typical ERP attribute has two defined
    types in a row), so this is a warning, not a refusal.
    """
    fragment = '\n'.join(lines[start:])
    if len(re.findall(r'<v8:(?:Type|TypeSet)[ >]', fragment)) < 2:
        return
    defined = re.findall(r'<v8:TypeSet>cfg:((?:DefinedType|Characteristic)\.[^<]+)</v8:TypeSet>', fragment)
    if defined:
        print('WARNING: Составной тип содержит (' + ', '.join(defined) +
              '). Конфигуратор даёт выбрать определяемый тип и характеристику только '
              'единственными — собрать такое руками не получится. Платформа загрузит.',
              file=sys.stderr)


def get_emitted_type_sets(start):
    """Which of the just-emitted members became a type SET (v8:TypeSet)."""
    fragment = '\n'.join(lines[start:])
    return re.findall(r'<v8:TypeSet>cfg:([^<]+)</v8:TypeSet>', fragment)


# The current-config prefix for reference types. 'cfg' for files whose header declares
# it (object XML, Ext/Form.xml of a common form). None while building Ext/Predefined.xml,
# whose header does NOT declare it: there the platform itself falls back to a local
# declaration.
cfg_prefix = 'cfg'


def emit_type_content(indent, type_str):
    if not type_str:
        return

    # Composite type: "Type1 + Type2 + Type3". The platform writes ALL
    # <v8:Type>/<v8:TypeSet> first and only then the qualifier blocks, while the
    # recursion below would emit each part whole (type together with its own
    # qualifiers). The order of the qualifier blocks is canonical too and does NOT
    # mirror the type order: Number, String, Date (acc+erp corpus, no counterexample).
    if ' + ' in type_str:
        parts = [p for p in re.split(r'\s*\+\s*', type_str) if p]
        type_lines = []
        qual_blocks = {}
        for part in parts:
            start = len(lines)
            emit_type_content(indent, part.strip())
            chunk = lines[start:]
            del lines[start:]
            current = None
            for line in chunk:
                if line == '':
                    continue
                qm = re.search(r'<v8:(String|Number|Date)Qualifiers>', line)
                if qm:
                    current = qm.group(1)
                    qual_blocks[current] = []
                if current:
                    qual_blocks[current].append(line)
                    if re.search(r'</v8:(String|Number|Date)Qualifiers>', line):
                        current = None
                else:
                    type_lines.append(line)
        for line in type_lines:
            X(line)
        for q in ('Number', 'String', 'Date'):
            if q in qual_blocks:
                for line in qual_blocks[q]:
                    X(line)
        return

    type_str = resolve_type_str(type_str)

    if type_str == 'Boolean':
        X(f'{indent}<v8:Type>xs:boolean</v8:Type>')
        return

    # Primitives: String / Number / Date / DateTime / Time. A bare stored-attribute
    # type is String(10) and Number(10,0): the platform allows unlimited, but that
    # is not the default we give.
    prim = parse_primitive_type(type_str, 10, 0, 10)
    if prim is not None:
        if 'Error' in prim:
            print(prim['Error'], file=sys.stderr)
            sys.exit(1)
        if prim['Kind'] == 'String':
            X(f'{indent}<v8:Type>xs:string</v8:Type>')
            X(f'{indent}<v8:StringQualifiers>')
            X(f'{indent}\t<v8:Length>{prim["Length"]}</v8:Length>')
            X(f'{indent}\t<v8:AllowedLength>{prim["Allowed"]}</v8:AllowedLength>')
            X(f'{indent}</v8:StringQualifiers>')
        elif prim['Kind'] == 'Number':
            X(f'{indent}<v8:Type>xs:decimal</v8:Type>')
            X(f'{indent}<v8:NumberQualifiers>')
            X(f'{indent}\t<v8:Digits>{prim["Digits"]}</v8:Digits>')
            X(f'{indent}\t<v8:FractionDigits>{prim["Fraction"]}</v8:FractionDigits>')
            X(f'{indent}\t<v8:AllowedSign>{prim["Sign"]}</v8:AllowedSign>')
            X(f'{indent}</v8:NumberQualifiers>')
        else:
            # Date / DateTime / Time — one xs:dateTime shape, DateFractions varies.
            X(f'{indent}<v8:Type>xs:dateTime</v8:Type>')
            X(f'{indent}<v8:DateQualifiers>')
            X(f'{indent}\t<v8:DateFractions>{prim["Fractions"]}</v8:DateFractions>')
            X(f'{indent}</v8:DateQualifiers>')
        return

    # TypeSet: a defined type, or a characteristic of a ChartOfCharacteristicTypes.
    if re.match(r'^(DefinedType|Characteristic)\.(.+)$', type_str):
        X(f'{indent}<v8:TypeSet>cfg:{type_str}</v8:TypeSet>')
        return
    # A bare ref kind (CatalogRef / ... / AnyRef with no object name) is the set
    # "any object of this category" -> TypeSet, not a named Type.
    if re.match(REF_KIND_RE + r'$', type_str) or type_str in ('AnyRef', 'AnyIBRef'):
        X(f'{indent}<v8:TypeSet>cfg:{type_str}</v8:TypeSet>')
        return

    # ValueStorage (ХранилищеЗначения) — v8:ValueStorage. xs:base64Binary reads as
    # BinaryData, a separate type emitted with qualifiers (external-source fields).
    if re.match(r'^BinaryData(\(|$)', type_str, re.I):
        bm = re.match(r'^BinaryData(\((\d+)(,\s*(fixed|variable))?\))?$', type_str, re.I)
        if not bm:
            print(f"Неверный тип '{type_str}': ждётся BinaryData, BinaryData(Длина) "
                  "или BinaryData(Длина,fixed|variable).", file=sys.stderr)
            sys.exit(1)
        blen = bm.group(2) if bm.group(2) else '4294967292'
        if bm.group(4):
            ballowed = 'Fixed' if bm.group(4).lower() == 'fixed' else 'Variable'
        elif bm.group(2):
            ballowed = 'Variable'
        else:
            ballowed = 'Fixed'
        X(f'{indent}<v8:Type>xs:base64Binary</v8:Type>')
        X(f'{indent}<v8:BinaryDataQualifiers>')
        X(f'{indent}\t<v8:Length>{blen}</v8:Length>')
        X(f'{indent}\t<v8:AllowedLength>{ballowed}</v8:AllowedLength>')
        X(f'{indent}</v8:BinaryDataQualifiers>')
        return
    if type_str == 'ValueStorage':
        X(f'{indent}<v8:Type>v8:ValueStorage</v8:Type>')
        return
    if type_str == 'UUID':
        X(f'{indent}<v8:Type>v8:UUID</v8:Type>')
        return
    if type_str in V8_PLATFORM_TYPES:
        X(f'{indent}<v8:Type>v8:{type_str}</v8:Type>')
        return
    if type_str in TYPE_NAMESPACE_MAP:
        ns, prefix = TYPE_NAMESPACE_MAP[type_str]
        X(f'{indent}<v8:Type xmlns:{prefix}="{ns}">{prefix}:{type_str}</v8:Type>')
        return

    if type_str in CFG_BARE_TYPES:
        X(f'{indent}<v8:Type>cfg:{type_str}</v8:Type>')
        return
    m = re.match(r'^(\w+?)(Object|List|Manager|Selection|RecordSet|RecordKey|RecordManager)\.(.+)$', type_str)
    if m and m.group(1) in CFG_OBJECT_KINDS:
        X(f'{indent}<v8:Type>cfg:{type_str}</v8:Type>')
        return
    # A bare object metatype (no name) — e.g. in an event subscription's Source:
    #   Object / RecordSet -> "any object of the category" = TypeSet
    #   Manager / List / Selection / RecordKey / RecordManager -> the manager or
    #   list type itself = a single Type.
    # ConstantValueManager is the exception: a set of constant value managers.
    m = re.match(r'^(\w+?)(Object|RecordSet)$', type_str)
    if (m and m.group(1) in CFG_OBJECT_KINDS) or type_str == 'ConstantValueManager':
        X(f'{indent}<v8:TypeSet>cfg:{type_str}</v8:TypeSet>')
        return
    m = re.match(r'^(\w+?)(Manager|List|Selection|RecordKey|RecordManager)$', type_str)
    if m and m.group(1) in CFG_OBJECT_KINDS:
        X(f'{indent}<v8:Type>cfg:{type_str}</v8:Type>')
        return

    # Reference types — the root cfg:, as the platform writes them. A local
    # xmlns:d5p1 on the same URI the header already declares is formally equivalent
    # but a load/dump round-trip rewrites every such type to cfg: (diff noise).
    # ExternalDataSourceTableRef is the only reference type with TWO parts after
    # the prefix (Source.Table), so `(.+)$` matters here.
    if re.match(REF_KIND_RE + r'\.(.+)$|^ExternalDataSourceTableRef\.(.+)$', type_str):
        if cfg_prefix:
            X(f'{indent}<v8:Type>{cfg_prefix}:{type_str}</v8:Type>')
        else:
            X(f'{indent}<v8:Type xmlns:d5p1="http://v8.1c.ru/8.1/data/enterprise/current-config">'
              f'd5p1:{type_str}</v8:Type>')
        return

    # A name with its own prefix is valid input (v8:ValueTable, ent:AccountType,
    # v8ui:Color …): the caller chose its namespace. meta-validate checks the name.
    if ':' in type_str:
        X(f'{indent}<v8:Type>{type_str}</v8:Type>')
        return

    # A bare name matching no known shape is not a platform type. It used to go
    # into the XML verbatim and the refusal came from the platform only when the
    # whole configuration was loaded («Неизвестное имя типа»), without the object.
    print(f"Неизвестный тип '{type_str}'. Допустимые формы: String(N), Number(D,F), Boolean, "
          "Date/DateTime/Time, ValueStorage, UUID, BinaryData; ссылочные <Вид>Ref.<Имя>; "
          "DefinedType.<Имя>, Characteristic.<Имя>; типы платформы с префиксом "
          "(v8:ValueTable, ent:AccountType).", file=sys.stderr)
    sys.exit(1)


def emit_value_type(indent, type_str):
    X(f'{indent}<Type>')
    start = len(lines)
    emit_type_content(f'{indent}\t', type_str)
    warn_defined_type_in_composite(start)
    X(f'{indent}</Type>')

def emit_fill_value(indent, type_str, spec=None, has_spec=False, type_empty=False):
    """FillValue — the form of the type's empty value by default; an explicit key
    `fillValue` sets a real value or the decompiler markers {nil} / {emptyRef}."""
    cat = 'Other' if type_empty else meta_dsl.get_fill_type_category(type_str)
    if not has_spec:
        # An empty <Type/> (attribute without a type) -> nil, like a composite/reference
        # type: an untyped attribute has no typed empty value.
        if cat == 'String':
            X(f'{indent}<FillValue xsi:type="xs:string"/>')
        elif cat == 'Number':
            X(f'{indent}<FillValue xsi:type="xs:decimal">0</FillValue>')
        else:
            X(f'{indent}<FillValue xsi:nil="true"/>')
        return
    if spec is None:
        X(f'{indent}<FillValue xsi:nil="true"/>')
        return
    if get_dsl_bool(spec, ['nil'], False):
        X(f'{indent}<FillValue xsi:nil="true"/>')
        return
    if get_dsl_bool(spec, ['emptyRef'], False):
        X(f'{indent}<FillValue xsi:type="xr:DesignTimeRef"/>')
        return
    if isinstance(spec, bool):
        X(f'{indent}<FillValue xsi:type="xs:boolean">{"true" if spec else "false"}</FillValue>')
        return
    if isinstance(spec, (int, float)):
        X(f'{indent}<FillValue xsi:type="xs:decimal">{meta_dsl.format_fill_num(spec)}</FillValue>')
        return
    r = meta_dsl.resolve_fill_value_spec(str(spec), type_str)
    if r['Text'] == '' and r['XsiType'] == 'xs:string':
        X(f'{indent}<FillValue xsi:type="xs:string"/>')
        return
    X(f'{indent}<FillValue xsi:type="{r["XsiType"]}">{meta_dsl.esc_xml_text(r["Text"])}</FillValue>')

# ---------------------------------------------------------------------------
# 5. Attribute shorthand parser
# ---------------------------------------------------------------------------

def build_type_str(obj, value_type_only=False):
    """The value type from a DSL object. `value_type_only` is for the root definition of
    an object: there the `type` key means the metadata kind (Constant, Catalog, …), not
    the value type, so it must not be picked up."""
    t = str(obj.get('valueType') or ('' if value_type_only else obj.get('type')) or '')
    if t and '(' not in t:
        prim = parse_primitive_type(resolve_type_str(t), 10, 0, 10)
        if prim and 'Kind' in prim:
            if prim['Kind'] == 'String' and obj.get('length'):
                t = f"String({obj['length']})"
            elif prim['Kind'] == 'Number' and (obj.get('length') or obj.get('precision')
                                               or obj.get('nonneg') or obj.get('nonnegative')):
                length = obj.get('length') or prim['Digits']
                prec = obj.get('precision') or 0
                nn = ',nonneg' if obj.get('nonneg') or obj.get('nonnegative') else ''
                t = f"Number({length},{prec}{nn})"
    return t

def parse_attribute_shorthand(val):
    def add_nonneg(type_str, flags):
        if not type_str or 'nonneg' not in flags:
            return type_str
        prim = parse_primitive_type(resolve_type_str(type_str), 10, 0, 10)
        if prim and 'Kind' in prim and prim['Kind'] == 'Number':
            return f"Number({prim['Digits']},{prim['Fraction']},nonneg)"
        return type_str

    if isinstance(val, str):
        parsed = {
            'name': '', 'type': '', 'typeEmpty': False, 'synonym': '',
            'comment': '', 'flags': [], 'hasFillValue': False, 'fillValue': None,
        }
        parts = val.split('|', 1)
        main_part = parts[0].strip()
        if len(parts) > 1:
            parsed['flags'] = [f.strip().lower() for f in parts[1].split(',') if f.strip()]
        colon_parts = main_part.split(':', 1)
        parsed['name'] = colon_parts[0].strip()
        if len(colon_parts) > 1:
            parsed['type'] = colon_parts[1].strip()
        parsed['type'] = add_nonneg(parsed['type'], parsed['flags'])
        parsed['synonym'] = split_camel_case(parsed['name'])
        return parsed

    # Object form. synonym/tooltip/format/editFormat pass through (a string OR {ru,en}),
    # never stringified. fillCheck is a synonym of fillChecking (from a form; bool
    # true -> ShowError). quickChoice is forgiven as bool (true -> Use, false -> DontUse).
    name = str(val.get('name', ''))
    fc = ''
    if val.get('fillChecking'):
        fc = str(val['fillChecking'])
    elif val.get('fillCheck') is not None:
        if isinstance(val['fillCheck'], bool):
            fc = 'ShowError' if val['fillCheck'] else ''
        else:
            fc = str(val['fillCheck'])
    if val.get('quickChoice') is not None:
        qcb = convert_from_quick_choice_bool(val['quickChoice'])
        qc = qcb if qcb else normalize_enum_value('Attribute.QuickChoice', str(val['quickChoice']))
    else:
        qc = ''
    has_type = 'type' in val
    type_empty = has_type and str(val.get('type') or '').strip() == '' and not val.get('valueType')
    return {
        'name': name,
        'type': add_nonneg(build_type_str(val), list(val.get('flags') or [])),
        # An explicit `type: ""` (key present, empty value) != absent: it means an empty
        # <Type/> (an attribute without a type / arbitrary).
        'typeEmpty': type_empty,
        'synonym': val['synonym'] if val.get('synonym') is not None else split_camel_case(name),
        'tooltip': val.get('tooltip'),
        'comment': str(val['comment']) if val.get('comment') else '',
        'flags': list(val.get('flags') or []),
        # Enum values go through the allowed list, as object properties do: otherwise a
        # DSL value (ShowWarning, «Ошибка») went into the XML as is and the load failed.
        'fillChecking': normalize_enum_value('FillChecking', fc) if fc else '',
        'indexing': normalize_enum_value('Indexing', str(val['indexing'])) if val.get('indexing') else '',
        'multiLine': bool(get_dsl_bool(val, ['multiLine'], False)),
        'choiceHistoryOnInput': get_enum_field(val, 'choiceHistoryOnInput', 'ChoiceHistoryOnInput'),
        'fullTextSearch': get_enum_field(val, 'fullTextSearch', 'FullTextSearch'),
        'fillFromFillingValue': bool(get_dsl_bool(val, ['fillFromFillingValue'], False)),
        'createOnInput': get_enum_field(val, 'createOnInput', 'CreateOnInput'),
        'quickChoice': qc,
        'dataHistory': get_enum_field(val, 'dataHistory', 'DataHistory'),
        'use': normalize_enum_value('Attribute.Use', str(val['use'])) if val.get('use') else '',
        'passwordMode': bool(get_dsl_bool(val, ['passwordMode'], False)),
        'format': val.get('format'),
        'editFormat': val.get('editFormat'),
        'mask': str(val['mask']) if val.get('mask') else '',
        'extendedEdit': bool(get_dsl_bool(val, ['extendedEdit'], False)),
        'markNegatives': bool(get_dsl_bool(val, ['markNegatives'], False)),
        'choiceForm': str(val['choiceForm']) if val.get('choiceForm') else '',
        'choiceFoldersAndItems': (normalize_enum_value('ChoiceFoldersAndItems', str(val['choiceFoldersAndItems']))
                                  if val.get('choiceFoldersAndItems') else ''),
        'minValue': val.get('minValue'),
        'maxValue': val.get('maxValue'),
        'hasFillValue': 'fillValue' in val,
        'fillValue': val.get('fillValue'),
        'linkByType': val.get('linkByType'),
        'choiceParameterLinks': val.get('choiceParameterLinks'),
        'choiceParameters': val.get('choiceParameters'),
        'master': bool(get_dsl_bool(val, ['master'], False)),
        'mainFilter': bool(get_dsl_bool(val, ['mainFilter'], False)),
        'denyIncompleteValues': bool(get_dsl_bool(val, ['denyIncompleteValues'], False)),
        'useInTotals': (bool(get_dsl_bool(val, ['useInTotals'], False))
                        if val.get('useInTotals') is not None else True),
        'baseDimension': bool(get_dsl_bool(val, ['baseDimension'], False)),
        'scheduleLink': val.get('scheduleLink'),
        'balance': bool(get_dsl_bool(val, ['balance'], False)),
        'accountingFlag': val.get('accountingFlag'),
        'extDimensionAccountingFlag': val.get('extDimensionAccountingFlag'),
        'addressingDimension': val.get('addressingDimension'),
        # Type-reduction mode of an information-register dimension (format 2.18). The key
        # must reach the emitter: without it a non-default value (Deny / DeleteData) was
        # silently replaced with TransformValues.
        'typeReductionMode': (normalize_enum_value('TypeReductionMode', str(val['typeReductionMode']))
                              if val.get('typeReductionMode') else None),
        # External data source field (context eds-field).
        'nameInDataSource': str(val['nameInDataSource']) if val.get('nameInDataSource') else '',
        'readOnly': bool(get_dsl_bool(val, ['readOnly'], False)),
        'allowNull': bool(get_dsl_bool(val, ['allowNull'], False)),
    }

def parse_enum_value_shorthand(val):
    if isinstance(val, str):
        return {
            'name': val,
            'synonym': split_camel_case(val),
            'comment': '',
        }
    name = str(val.get('name', ''))
    return {
        'name': name,
        'synonym': str(val['synonym']) if val.get('synonym') else split_camel_case(name),
        'comment': str(val['comment']) if val.get('comment') else '',
    }

# ---------------------------------------------------------------------------
# 6. GeneratedType categories
# ---------------------------------------------------------------------------

generated_types = {
    'Sequence': [
        {'prefix': 'SequenceRecord', 'category': 'Record'},
        {'prefix': 'SequenceManager', 'category': 'Manager'},
        {'prefix': 'SequenceRecordSet', 'category': 'RecordSet'},
    ],
    'FilterCriterion': [
        {'prefix': 'FilterCriterionManager', 'category': 'Manager'},
        {'prefix': 'FilterCriterionList', 'category': 'List'},
    ],
    'SettingsStorage': [
        {'prefix': 'SettingsStorageManager', 'category': 'Manager'},
    ],
    'WSReference': [
        {'prefix': 'WSReferenceManager', 'category': 'Manager'},
    ],
    'Catalog': [
        {'prefix': 'CatalogObject', 'category': 'Object'},
        {'prefix': 'CatalogRef', 'category': 'Ref'},
        {'prefix': 'CatalogSelection', 'category': 'Selection'},
        {'prefix': 'CatalogList', 'category': 'List'},
        {'prefix': 'CatalogManager', 'category': 'Manager'},
    ],
    'Document': [
        {'prefix': 'DocumentObject', 'category': 'Object'},
        {'prefix': 'DocumentRef', 'category': 'Ref'},
        {'prefix': 'DocumentSelection', 'category': 'Selection'},
        {'prefix': 'DocumentList', 'category': 'List'},
        {'prefix': 'DocumentManager', 'category': 'Manager'},
    ],
    'Enum': [
        {'prefix': 'EnumRef', 'category': 'Ref'},
        {'prefix': 'EnumManager', 'category': 'Manager'},
        {'prefix': 'EnumList', 'category': 'List'},
    ],
    'Constant': [
        {'prefix': 'ConstantManager', 'category': 'Manager'},
        {'prefix': 'ConstantValueManager', 'category': 'ValueManager'},
        {'prefix': 'ConstantValueKey', 'category': 'ValueKey'},
    ],
    'InformationRegister': [
        {'prefix': 'InformationRegisterRecord', 'category': 'Record'},
        {'prefix': 'InformationRegisterManager', 'category': 'Manager'},
        {'prefix': 'InformationRegisterSelection', 'category': 'Selection'},
        {'prefix': 'InformationRegisterList', 'category': 'List'},
        {'prefix': 'InformationRegisterRecordSet', 'category': 'RecordSet'},
        {'prefix': 'InformationRegisterRecordKey', 'category': 'RecordKey'},
        {'prefix': 'InformationRegisterRecordManager', 'category': 'RecordManager'},
    ],
    'AccumulationRegister': [
        {'prefix': 'AccumulationRegisterRecord', 'category': 'Record'},
        {'prefix': 'AccumulationRegisterManager', 'category': 'Manager'},
        {'prefix': 'AccumulationRegisterSelection', 'category': 'Selection'},
        {'prefix': 'AccumulationRegisterList', 'category': 'List'},
        {'prefix': 'AccumulationRegisterRecordSet', 'category': 'RecordSet'},
        {'prefix': 'AccumulationRegisterRecordKey', 'category': 'RecordKey'},
    ],
    'AccountingRegister': [
        {'prefix': 'AccountingRegisterRecord', 'category': 'Record'},
        {'prefix': 'AccountingRegisterExtDimensions', 'category': 'ExtDimensions'},
        {'prefix': 'AccountingRegisterRecordSet', 'category': 'RecordSet'},
        {'prefix': 'AccountingRegisterRecordKey', 'category': 'RecordKey'},
        {'prefix': 'AccountingRegisterSelection', 'category': 'Selection'},
        {'prefix': 'AccountingRegisterList', 'category': 'List'},
        {'prefix': 'AccountingRegisterManager', 'category': 'Manager'},
    ],
    'CalculationRegister': [
        {'prefix': 'CalculationRegisterRecord', 'category': 'Record'},
        {'prefix': 'CalculationRegisterManager', 'category': 'Manager'},
        {'prefix': 'CalculationRegisterSelection', 'category': 'Selection'},
        {'prefix': 'CalculationRegisterList', 'category': 'List'},
        {'prefix': 'CalculationRegisterRecordSet', 'category': 'RecordSet'},
        {'prefix': 'CalculationRegisterRecordKey', 'category': 'RecordKey'},
        {'prefix': 'RecalculationsManager', 'category': 'Recalcs'},
    ],
    'ChartOfAccounts': [
        {'prefix': 'ChartOfAccountsObject', 'category': 'Object'},
        {'prefix': 'ChartOfAccountsRef', 'category': 'Ref'},
        {'prefix': 'ChartOfAccountsSelection', 'category': 'Selection'},
        {'prefix': 'ChartOfAccountsList', 'category': 'List'},
        {'prefix': 'ChartOfAccountsManager', 'category': 'Manager'},
        {'prefix': 'ChartOfAccountsExtDimensionTypes', 'category': 'ExtDimensionTypes'},
        {'prefix': 'ChartOfAccountsExtDimensionTypesRow', 'category': 'ExtDimensionTypesRow'},
    ],
    'ChartOfCharacteristicTypes': [
        {'prefix': 'ChartOfCharacteristicTypesObject', 'category': 'Object'},
        {'prefix': 'ChartOfCharacteristicTypesRef', 'category': 'Ref'},
        {'prefix': 'ChartOfCharacteristicTypesSelection', 'category': 'Selection'},
        {'prefix': 'ChartOfCharacteristicTypesList', 'category': 'List'},
        {'prefix': 'ChartOfCharacteristicTypesCharacteristic', 'category': 'Characteristic'},
        {'prefix': 'ChartOfCharacteristicTypesManager', 'category': 'Manager'},
    ],
    'ChartOfCalculationTypes': [
        {'prefix': 'ChartOfCalculationTypesObject', 'category': 'Object'},
        {'prefix': 'ChartOfCalculationTypesRef', 'category': 'Ref'},
        {'prefix': 'ChartOfCalculationTypesSelection', 'category': 'Selection'},
        {'prefix': 'ChartOfCalculationTypesList', 'category': 'List'},
        {'prefix': 'ChartOfCalculationTypesManager', 'category': 'Manager'},
        {'prefix': 'DisplacingCalculationTypes', 'category': 'DisplacingCalculationTypes'},
        {'prefix': 'DisplacingCalculationTypesRow', 'category': 'DisplacingCalculationTypesRow'},
        {'prefix': 'BaseCalculationTypes', 'category': 'BaseCalculationTypes'},
        {'prefix': 'BaseCalculationTypesRow', 'category': 'BaseCalculationTypesRow'},
        {'prefix': 'LeadingCalculationTypes', 'category': 'LeadingCalculationTypes'},
        {'prefix': 'LeadingCalculationTypesRow', 'category': 'LeadingCalculationTypesRow'},
    ],
    'BusinessProcess': [
        {'prefix': 'BusinessProcessObject', 'category': 'Object'},
        {'prefix': 'BusinessProcessRef', 'category': 'Ref'},
        {'prefix': 'BusinessProcessSelection', 'category': 'Selection'},
        {'prefix': 'BusinessProcessList', 'category': 'List'},
        {'prefix': 'BusinessProcessManager', 'category': 'Manager'},
        {'prefix': 'BusinessProcessRoutePointRef', 'category': 'RoutePointRef'},
    ],
    'Task': [
        {'prefix': 'TaskObject', 'category': 'Object'},
        {'prefix': 'TaskRef', 'category': 'Ref'},
        {'prefix': 'TaskSelection', 'category': 'Selection'},
        {'prefix': 'TaskList', 'category': 'List'},
        {'prefix': 'TaskManager', 'category': 'Manager'},
    ],
    'ExchangePlan': [
        {'prefix': 'ExchangePlanObject', 'category': 'Object'},
        {'prefix': 'ExchangePlanRef', 'category': 'Ref'},
        {'prefix': 'ExchangePlanSelection', 'category': 'Selection'},
        {'prefix': 'ExchangePlanList', 'category': 'List'},
        {'prefix': 'ExchangePlanManager', 'category': 'Manager'},
    ],
    'DefinedType': [
        {'prefix': 'DefinedType', 'category': 'DefinedType'},
    ],
    'ExternalDataSource': [
        {'prefix': 'ExternalDataSourceManager', 'category': 'Manager'},
        {'prefix': 'ExternalDataSourceTablesManager', 'category': 'TablesManager'},
        {'prefix': 'ExternalDataSourceCubesManager', 'category': 'CubesManager'},
    ],
    'DocumentJournal': [
        {'prefix': 'DocumentJournalSelection', 'category': 'Selection'},
        {'prefix': 'DocumentJournalList', 'category': 'List'},
        {'prefix': 'DocumentJournalManager', 'category': 'Manager'},
    ],
    'Report': [
        {'prefix': 'ReportObject', 'category': 'Object'},
        {'prefix': 'ReportManager', 'category': 'Manager'},
    ],
    'DataProcessor': [
        {'prefix': 'DataProcessorObject', 'category': 'Object'},
        {'prefix': 'DataProcessorManager', 'category': 'Manager'},
    ],
}

def emit_internal_info(indent, object_type, object_name):
    types = generated_types.get(object_type)
    if not types:
        return
    X(f'{indent}<InternalInfo>')
    if object_type == 'ExchangePlan':
        X(f'{indent}\t<xr:ThisNode>{new_uuid()}</xr:ThisNode>')
    for gt in types:
        full_name = f"{gt['prefix']}.{object_name}"
        X(f'{indent}\t<xr:GeneratedType name="{full_name}" category="{gt["category"]}">')
        X(f'{indent}\t\t<xr:TypeId>{new_uuid()}</xr:TypeId>')
        X(f'{indent}\t\t<xr:ValueId>{new_uuid()}</xr:ValueId>')
        X(f'{indent}\t</xr:GeneratedType>')
    X(f'{indent}</InternalInfo>')

# ---------------------------------------------------------------------------
# 7. StandardAttributes
# ---------------------------------------------------------------------------

standard_attributes_by_type = {
    # The order inside every list is the dump canon, taken from the acc+erp corpus
    # (no spread inside a type). Conditional members are listed in
    # std_attr_conditions: they take their position here, while presence is decided
    # by the object properties.
    'Catalog': ['PredefinedDataName', 'Predefined', 'Ref', 'DeletionMark', 'IsFolder', 'Owner', 'Parent', 'Description', 'Code'],
    'Document': ['Posted', 'Ref', 'DeletionMark', 'Date', 'Number'],
    'Enum': ['Order', 'Ref'],
    'InformationRegister': ['Active', 'LineNumber', 'Recorder', 'Period'],
    'AccumulationRegister': ['RecordType', 'Active', 'LineNumber', 'Recorder', 'Period'],
    'AccountingRegister': ['PeriodAdjustment', 'Account', 'RecordType', 'Active', 'LineNumber', 'Recorder', 'Period'],
    'CalculationRegister': ['RegistrationPeriod', 'ReversingEntry', 'Active', 'EndOfBasePeriod', 'BegOfBasePeriod',
                            'EndOfActionPeriod', 'BegOfActionPeriod', 'ActionPeriod', 'CalculationType', 'LineNumber', 'Recorder'],
    'ChartOfAccounts': ['PredefinedDataName', 'Order', 'OffBalance', 'Type', 'Description', 'Code', 'Parent', 'Predefined', 'DeletionMark', 'Ref'],
    'ChartOfCharacteristicTypes': ['PredefinedDataName', 'ValueType', 'Description', 'Code', 'IsFolder', 'Parent', 'Predefined', 'DeletionMark', 'Ref'],
    'ChartOfCalculationTypes': ['PredefinedDataName', 'Predefined', 'Ref', 'DeletionMark', 'ActionPeriodIsBasic', 'Description', 'Code'],
    'BusinessProcess': ['Started', 'HeadTask', 'Completed', 'Ref', 'DeletionMark', 'Date', 'Number'],
    'Task': ['Executed', 'Description', 'RoutePoint', 'BusinessProcess', 'Ref', 'DeletionMark', 'Date', 'Number'],
    # ПВХ: IsFolder is in the fixed list — it is present on all 23 corpus objects with
    # this block. The calculation register list is unconditional: the platform writes
    # the action/base period attributes for any ActionPeriod/BasePeriod/Periodicity.
    'ExchangePlan': ['ThisNode', 'ReceivedNo', 'SentNo', 'Ref', 'DeletionMark', 'Description', 'Code'],
    'DocumentJournal': ['Type', 'Ref', 'Date', 'Posted', 'DeletionMark', 'Number'],
}

# Types where the platform materializes the block ONLY when at least one standard
# attribute is customized -> in the DSL that is the presence of `standardAttributes`.
# Other types emit the block always (their rule is not derived yet).
std_attr_conditional_types = ('Catalog', 'ExchangePlan', 'ChartOfCharacteristicTypes', 'ChartOfAccounts',
                              'ChartOfCalculationTypes', 'Document')

# Profile of a materialized block: values the platform fills by itself when the block
# appears, independent of the dump structure. Taken from the corpus (acc+erp) and
# confirmed by synthetic runs. Catalog only for now; other types get their own when piloted.
std_attr_profile = {
    'Catalog': {
        'Owner': {'FillChecking': 'ShowError', 'FillFromFillingValue': 'true'},
        'Parent': {'FillFromFillingValue': 'true'},
        'Description': {'FillChecking': 'ShowError'},
    },
    'ExchangePlan': {
        'Description': {'FillChecking': 'ShowError'},
        'Code': {'FillChecking': 'ShowError'},
    },
    'ChartOfCharacteristicTypes': {
        'Description': {'FillChecking': 'ShowError'},
        'Parent': {'FillFromFillingValue': 'true'},
    },
    'ChartOfAccounts': {
        'Description': {'FillChecking': 'ShowError'},
        'Code': {'FillChecking': 'ShowError'},
        'Parent': {'FillFromFillingValue': 'true'},
    },
    'ChartOfCalculationTypes': {
        'Description': {'FillChecking': 'ShowError'},
    },
    'Document': {
        'Date': {'FillChecking': 'ShowError'},
    },
}

# Conditional members: presence is decided by the object properties (the predicate
# MUST take the definition as an argument — a closure would not see the caller's $def)
# OR by the key being present in the DSL (a decompiler lists every name of the block,
# so the disjunction keeps the round-trip).
std_attr_conditions = {
    'AccountingRegister': {
        'PeriodAdjustment': lambda d: int(str(d.get('periodAdjustmentLength') or 0)) > 0,
        'RecordType': lambda d: not get_dsl_bool(d, ['correspondence'], False),
    },
    'AccumulationRegister': {
        'RecordType': lambda d: normalize_enum_value(
            'RegisterType', str(d.get('registerType') or 'Balance')) == 'Balance',
    },
}

# Tail group: names absent from the type list that go AFTER it. An accounting register
# has subconto pairs, whose count is set by MaxExtDimensionCount of the chart of
# accounts rather than by a constant — a pattern, not a list.
std_attr_tail_pattern = {
    'AccountingRegister': re.compile(r'^ExtDimension(Type)?\d+$'),
}

# The tail composition is set not by the DSL but by the referenced object: there are
# as many subconto pairs as the chart's MaxExtDimensionCount. Read it from the dump —
# like the format version from Configuration.xml — so a register described by an
# incomplete DSL matches what the platform materializes.
std_attr_tail_hint = None


def derive_std_attr_tail(object_type, d, object_name, out_dir):
    global std_attr_tail_hint
    if object_type != 'AccountingRegister':
        return []
    ref = str(d.get('chartOfAccounts') or '')
    if not ref:
        return []
    chart_name = re.sub(r'^.*\.', '', ref)
    path = os.path.join(out_dir, 'ChartsOfAccounts', f'{chart_name}.xml')
    if not os.path.isfile(path):
        std_attr_tail_hint = (f"ChartOfAccounts '{chart_name}' not found in dump — ExtDimension pairs "
                              "not generated (platform will add them on load)")
        return []
    with open(path, 'r', encoding='utf-8-sig') as fh:
        text = fh.read()
    m = re.search(r'<MaxExtDimensionCount>(\d+)</MaxExtDimensionCount>', text)
    n = int(m.group(1)) if m else 0
    out = []
    for i in range(1, n + 1):
        # ExtDimensionN is linked to Account via LinkByType (LinkItem = number);
        # ExtDimensionTypeN is not.
        out.append((f'ExtDimension{i}', {'LinkByType': {
            'dataPath': f'AccountingRegister.{object_name}.StandardAttribute.Account', 'linkItem': i}}))
        out.append((f'ExtDimensionType{i}', {}))
    return out


def _std_attr_dsl_overrides(d):
    ov = {}
    if d is None or not isinstance(d, dict):
        return ov
    if d.get('synonym') is not None:
        ov['Synonym'] = d['synonym']
    if d.get('tooltip') is not None:
        ov['ToolTip'] = d['tooltip']
    if d.get('fillChecking'):
        ov['FillChecking'] = normalize_enum_value('FillChecking', str(d['fillChecking']))
    if d.get('fillFromFillingValue') is not None:
        ov['FillFromFillingValue'] = 'true' if get_dsl_bool(d, ['fillFromFillingValue'], False) else 'false'
    x = get_enum_field(d, 'fullTextSearch', 'FullTextSearch')
    if x:
        ov['FullTextSearch'] = x
    x = get_enum_field(d, 'dataHistory', 'DataHistory')
    if x:
        ov['DataHistory'] = x
    if d.get('fillValue') is not None:
        ov['FillValue'] = d['fillValue']
    if d.get('choiceParameterLinks') is not None:
        ov['ChoiceParameterLinks'] = d['choiceParameterLinks']
    if d.get('choiceParameters') is not None:
        ov['ChoiceParameters'] = d['choiceParameters']
    if d.get('comment'):
        ov['Comment'] = str(d['comment'])
    if d.get('mask'):
        ov['Mask'] = str(d['mask'])
    if d.get('format') is not None:
        ov['Format'] = d['format']
    if d.get('editFormat') is not None:
        ov['EditFormat'] = d['editFormat']
    if d.get('choiceForm'):
        ov['ChoiceForm'] = str(d['choiceForm'])
    if d.get('linkByType') is not None:
        ov['LinkByType'] = d['linkByType']
    return ov


def emit_standard_attributes(indent, object_type):
    attrs = standard_attributes_by_type.get(object_type)
    if not attrs:
        return
    sa = defn.get('standardAttributes')
    if object_type in std_attr_conditional_types and sa is None:
        return
    if isinstance(sa, str) and sa == '':
        return
    profile = std_attr_profile.get(object_type, {})
    cond = std_attr_conditions.get(object_type, {})
    tail_rx = std_attr_tail_pattern.get(object_type)
    extra, tail = [], []
    if isinstance(sa, dict):
        for key in sa.keys():
            if key in attrs:
                continue
            if tail_rx and tail_rx.match(str(key)):
                tail.append(key)
            else:
                extra.append(key)
    derived_ov = {}
    for name, ov in derive_std_attr_tail(object_type, defn, obj_name, output_dir):
        derived_ov[name] = ov
        if name not in tail:
            tail.append(name)
    tail.sort(key=lambda n: (int((re.search(r'\d+', n) or re.match(r'0', '0')).group(0)) if re.search(r'\d+', n) else 0,
                             1 if re.search(r'Type\d+$', n) else 0))
    X(f'{indent}<StandardAttributes>')
    for a in list(extra) + list(attrs) + tail:
        if a in cond:
            present = (isinstance(sa, dict) and a in sa) or bool(cond[a](defn))
            if not present:
                continue
        ov = dict(profile.get(a, {}))
        ov.update(derived_ov.get(a, {}))
        if isinstance(sa, dict) and sa.get(a) is not None:
            ov.update(_std_attr_dsl_overrides(sa.get(a)))
        emit_standard_attribute(f'{indent}\t', a, ov)
    X(f'{indent}</StandardAttributes>')


def emit_tabular_standard_attributes(indent, line_number=None):
    ov = {}
    if isinstance(line_number, dict):
        if line_number.get('synonym') is not None:
            ov['Synonym'] = line_number['synonym']
        if line_number.get('comment'):
            ov['Comment'] = str(line_number['comment'])
        x = get_enum_field(line_number, 'fullTextSearch', 'FullTextSearch')
        if x:
            ov['FullTextSearch'] = x
        if line_number.get('tooltip') is not None:
            ov['ToolTip'] = line_number['tooltip']
        if line_number.get('format') is not None:
            ov['Format'] = line_number['format']
        if line_number.get('editFormat') is not None:
            ov['EditFormat'] = line_number['editFormat']
        x = get_enum_field(line_number, 'choiceHistoryOnInput', 'ChoiceHistoryOnInput')
        if x:
            ov['ChoiceHistoryOnInput'] = x
        if line_number.get('fillValue') is not None:
            ov['FillValue'] = line_number['fillValue']
    X(f'{indent}<StandardAttributes>')
    emit_standard_attribute(f'{indent}\t', 'LineNumber', ov)
    X(f'{indent}</StandardAttributes>')


def resolve_type_prefix_syn(ref):
    """Forgiving metadata-object reference: resolve only the type prefix
    (ПланВидовХарактеристик.X -> ChartOfCharacteristicTypes.X)."""
    if ref and '.' in ref:
        d = ref.index('.')
        prefix, suffix = ref[:d], ref[d + 1:]
        prefix = object_type_synonyms.get(prefix, prefix)
        return f'{prefix}.{suffix}'
    return ref


def emit_standard_attribute(indent, attr_name, ov=None):
    """A standard attribute. `ov` overrides individual properties — used e.g.
    for ExtDimensionType (FillChecking=ShowError) and for the ExtDimensionN ->
    Account link on an accounting register."""
    def ov_or(key, default):
        if ov and key in ov:
            return ov[key]
        return default

    fc = ov_or('FillChecking', 'DontCheck')
    ffv = ov_or('FillFromFillingValue', 'false')
    dh = ov_or('DataHistory', 'Use')
    fts = ov_or('FullTextSearch', 'Use')
    syn = ov_or('Synonym', '')
    tt = ov_or('ToolTip', '')
    cf = ov_or('ChoiceForm', '')
    cmt = ov_or('Comment', '')
    msk = ov_or('Mask', '')
    fmt = ov_or('Format', None)
    efmt = ov_or('EditFormat', None)
    chi = ov_or('ChoiceHistoryOnInput', 'Auto')
    fv_raw = ov_or('FillValue', None)
    cpl = ov_or('ChoiceParameterLinks', None)
    cp = ov_or('ChoiceParameters', None)

    X(f'{indent}<xr:StandardAttribute name="{attr_name}">')
    # LinkByType of a standard attribute (e.g. ExtDimensionN -> Account on an
    # accounting register). DataPath is emitted verbatim (already a full path).
    lbt = ov_or('LinkByType', None)
    if lbt:
        lbt_dp = str(lbt.get('dataPath')) if isinstance(lbt, dict) and lbt.get('dataPath') else str(lbt)
        lbt_li = lbt.get('linkItem', 0) if isinstance(lbt, dict) else 0
        X(f'{indent}\t<xr:LinkByType>')
        X(f'{indent}\t\t<xr:DataPath>{esc_xml(lbt_dp)}</xr:DataPath>')
        X(f'{indent}\t\t<xr:LinkItem>{lbt_li}</xr:LinkItem>')
        X(f'{indent}\t</xr:LinkByType>')
    else:
        X(f'{indent}\t<xr:LinkByType/>')
    X(f'{indent}\t<xr:FillChecking>{fc}</xr:FillChecking>')
    X(f'{indent}\t<xr:MultiLine>false</xr:MultiLine>')
    X(f'{indent}\t<xr:FillFromFillingValue>{ffv}</xr:FillFromFillingValue>')
    X(f'{indent}\t<xr:CreateOnInput>Auto</xr:CreateOnInput>')
    # Format 2.18 (8.3.25): the platform writes a type-reduction mode on EVERY
    # standard attribute; always TransformValues except Owner, which is Deny.
    if is_format_218:
        trm = ov_or('TypeReductionMode', 'Deny' if attr_name == 'Owner' else 'TransformValues')
        X(f'{indent}\t<xr:TypeReductionMode>{trm}</xr:TypeReductionMode>')
    X(f'{indent}\t<xr:MaxValue xsi:nil="true"/>')
    if tt:
        emit_mltext(f'{indent}\t', 'xr:ToolTip', tt)
    else:
        X(f'{indent}\t<xr:ToolTip/>')
    X(f'{indent}\t<xr:ExtendedEdit>false</xr:ExtendedEdit>')
    if fmt:
        emit_mltext(f'{indent}\t', 'xr:Format', fmt)
    else:
        X(f'{indent}\t<xr:Format/>')
    if cf:
        X(f'{indent}\t<xr:ChoiceForm>{esc_xml(str(cf))}</xr:ChoiceForm>')
    else:
        X(f'{indent}\t<xr:ChoiceForm/>')
    X(f'{indent}\t<xr:QuickChoice>Auto</xr:QuickChoice>')
    X(f'{indent}\t<xr:ChoiceHistoryOnInput>{chi}</xr:ChoiceHistoryOnInput>')
    if efmt:
        emit_mltext(f'{indent}\t', 'xr:EditFormat', efmt)
    else:
        X(f'{indent}\t<xr:EditFormat/>')
    X(f'{indent}\t<xr:PasswordMode>false</xr:PasswordMode>')
    X(f'{indent}\t<xr:DataHistory>{dh}</xr:DataHistory>')
    X(f'{indent}\t<xr:MarkNegatives>false</xr:MarkNegatives>')
    X(f'{indent}\t<xr:MinValue xsi:nil="true"/>')
    if syn:
        emit_mltext(f'{indent}\t', 'xr:Synonym', syn)
    else:
        X(f'{indent}\t<xr:Synonym/>')
    if cmt:
        X(f'{indent}\t<xr:Comment>{meta_dsl.esc_xml_text(cmt)}</xr:Comment>')
    else:
        X(f'{indent}\t<xr:Comment/>')
    X(f'{indent}\t<xr:FullTextSearch>{fts}</xr:FullTextSearch>')
    # FillValue: nil by default; an override is a DTR path / string / bool (typed), or
    # an explicit empty reference / empty typed value marker.
    if fv_raw is None:
        X(f'{indent}\t<xr:FillValue xsi:nil="true"/>')
    elif get_dsl_bool(fv_raw, ['emptyRef'], False):
        X(f'{indent}\t<xr:FillValue xsi:type="xr:DesignTimeRef"/>')
    elif get_dsl_bool(fv_raw, ['typeDescription'], False):
        X(f'{indent}\t<xr:FillValue xsi:type="v8:TypeDescription"/>')
    else:
        norm = meta_dsl.normalize_choice_value(fv_raw)
        if not norm['Text']:
            X(f'{indent}\t<xr:FillValue xsi:type="{norm["XsiType"]}"/>')
        else:
            X(f'{indent}\t<xr:FillValue xsi:type="{norm["XsiType"]}">'
              f'{meta_dsl.esc_xml_text(norm["Text"])}</xr:FillValue>')
    emit_choice_parameter_links(f'{indent}\t', cpl, 'xr:ChoiceParameterLinks')
    if msk:
        X(f'{indent}\t<xr:Mask>{meta_dsl.esc_xml_text(msk)}</xr:Mask>')
    else:
        X(f'{indent}\t<xr:Mask/>')
    emit_choice_parameters(f'{indent}\t', cp, 'xr:ChoiceParameters')
    X(f'{indent}</xr:StandardAttribute>')


# ---------------------------------------------------------------------------
# 8. Attribute emitter
# ---------------------------------------------------------------------------

RESERVED_ATTR_NAMES = {
    'Ref', 'DeletionMark', 'Code', 'Description', 'Date', 'Number', 'Posted',
    'Parent', 'Owner', 'IsFolder', 'Predefined', 'PredefinedDataName',
    'Recorder', 'Period', 'LineNumber', 'Active', 'Order', 'Type', 'OffBalance',
    'Started', 'Completed', 'HeadTask', 'Executed', 'RoutePoint', 'BusinessProcess',
    'ThisNode', 'SentNo', 'ReceivedNo', 'CalculationType', 'RegistrationPeriod',
    'ReversingEntry', 'Account', 'ValueType', 'ActionPeriodIsBasic',
}
RESERVED_ATTR_NAMES_RU = {
    '\u0421\u0441\u044b\u043b\u043a\u0430', '\u041f\u043e\u043c\u0435\u0442\u043a\u0430\u0423\u0434\u0430\u043b\u0435\u043d\u0438\u044f',
    '\u041a\u043e\u0434', '\u041d\u0430\u0438\u043c\u0435\u043d\u043e\u0432\u0430\u043d\u0438\u0435',
    '\u0414\u0430\u0442\u0430', '\u041d\u043e\u043c\u0435\u0440', '\u041f\u0440\u043e\u0432\u0435\u0434\u0435\u043d',
    '\u0420\u043e\u0434\u0438\u0442\u0435\u043b\u044c', '\u0412\u043b\u0430\u0434\u0435\u043b\u0435\u0446',
    '\u042d\u0442\u043e\u0413\u0440\u0443\u043f\u043f\u0430', '\u041f\u0440\u0435\u0434\u043e\u043f\u0440\u0435\u0434\u0435\u043b\u0435\u043d\u043d\u044b\u0439',
    '\u0418\u043c\u044f\u041f\u0440\u0435\u0434\u043e\u043f\u0440\u0435\u0434\u0435\u043b\u0435\u043d\u043d\u044b\u0445\u0414\u0430\u043d\u043d\u044b\u0445',
    '\u0420\u0435\u0433\u0438\u0441\u0442\u0440\u0430\u0442\u043e\u0440', '\u041f\u0435\u0440\u0438\u043e\u0434',
    '\u041d\u043e\u043c\u0435\u0440\u0421\u0442\u0440\u043e\u043a\u0438', '\u0410\u043a\u0442\u0438\u0432\u043d\u043e\u0441\u0442\u044c',
    '\u041f\u043e\u0440\u044f\u0434\u043e\u043a', '\u0422\u0438\u043f', '\u0417\u0430\u0431\u0430\u043b\u0430\u043d\u0441\u043e\u0432\u044b\u0439',
    '\u0421\u0442\u0430\u0440\u0442\u043e\u0432\u0430\u043d', '\u0417\u0430\u0432\u0435\u0440\u0448\u0435\u043d',
    '\u0412\u0435\u0434\u0443\u0449\u0430\u044f\u0417\u0430\u0434\u0430\u0447\u0430',
    '\u0412\u044b\u043f\u043e\u043b\u043d\u0435\u043d\u0430', '\u0422\u043e\u0447\u043a\u0430\u041c\u0430\u0440\u0448\u0440\u0443\u0442\u0430',
    '\u0411\u0438\u0437\u043d\u0435\u0441\u041f\u0440\u043e\u0446\u0435\u0441\u0441',
    '\u042d\u0442\u043e\u0442\u0423\u0437\u0435\u043b', '\u041d\u043e\u043c\u0435\u0440\u041e\u0442\u043f\u0440\u0430\u0432\u043b\u0435\u043d\u043d\u043e\u0433\u043e',
    '\u041d\u043e\u043c\u0435\u0440\u041f\u0440\u0438\u043d\u044f\u0442\u043e\u0433\u043e',
    '\u0412\u0438\u0434\u0420\u0430\u0441\u0447\u0435\u0442\u0430', '\u041f\u0435\u0440\u0438\u043e\u0434\u0420\u0435\u0433\u0438\u0441\u0442\u0440\u0430\u0446\u0438\u0438',
    '\u0421\u0442\u043e\u0440\u043d\u043e\u0417\u0430\u043f\u0438\u0441\u044c',
    '\u0421\u0447\u0435\u0442', '\u0422\u0438\u043f\u0417\u043d\u0430\u0447\u0435\u043d\u0438\u044f',
    '\u041f\u0435\u0440\u0438\u043e\u0434\u0414\u0435\u0439\u0441\u0442\u0432\u0438\u044f\u0411\u0430\u0437\u043e\u0432\u044b\u0439',
}

# Standard attribute names per object context: a hard refusal (catalog/document).
RESERVED_BY_CONTEXT = {
    'catalog': ('Ref', 'DeletionMark', 'Predefined', 'PredefinedDataName', 'Code', 'Description', 'Owner', 'Parent', 'IsFolder'),
    'document': ('Ref', 'DeletionMark', 'Date', 'Number', 'Posted'),
}
RESERVED_ATTR_EN_RU = {
    'Ref': 'Ссылка', 'DeletionMark': 'ПометкаУдаления', 'Code': 'Код', 'Description': 'Наименование',
    'Date': 'Дата', 'Number': 'Номер', 'Posted': 'Проведен', 'Parent': 'Родитель', 'Owner': 'Владелец',
    'IsFolder': 'ЭтоГруппа', 'Predefined': 'Предопределенный', 'PredefinedDataName': 'ИмяПредопределенныхДанных',
    'Recorder': 'Регистратор', 'Period': 'Период', 'LineNumber': 'НомерСтроки', 'Active': 'Активность',
    'Order': 'Порядок', 'Type': 'Тип', 'OffBalance': 'Забалансовый',
    'Started': 'Стартован', 'Completed': 'Завершен', 'HeadTask': 'ВедущаяЗадача',
    'Executed': 'Выполнена', 'RoutePoint': 'ТочкаМаршрута', 'BusinessProcess': 'БизнесПроцесс',
    'ThisNode': 'ЭтотУзел', 'SentNo': 'НомерОтправленного', 'ReceivedNo': 'НомерПринятого',
    'CalculationType': 'ВидРасчета', 'RegistrationPeriod': 'ПериодРегистрации', 'ReversingEntry': 'СторноЗапись',
    'Account': 'Счет', 'ValueType': 'ТипЗначения', 'ActionPeriodIsBasic': 'ПериодДействияБазовый',
}


def emit_attribute(indent, parsed, context, elem_tag='Attribute'):
    """$context: catalog, document, object, processor, tabular, processor-tabular,
    register, account (chart-of-accounts attribute: like catalog, without <Use>),
    account-flag (an accounting flag: like account, without Indexing/FullTextSearch,
    Boolean by default), cct (a ChartOfCharacteristicTypes attribute: like catalog
    but <Use> after Indexing), task-addressing, register-info, register-accum,
    register-calc, register-account, register-other."""
    attr_name = parsed['name']
    ctx_reserved = RESERVED_BY_CONTEXT.get(context)
    if ctx_reserved:
        for en in ctx_reserved:
            ru = RESERVED_ATTR_EN_RU.get(en, '')
            if attr_name.lower() == en.lower() or (ru and attr_name.lower() == ru.lower()):
                print(f"Имя реквизита '{attr_name}' зарезервировано стандартным реквизитом "
                      f"({en}/{ru}) объекта '{context}'. Выберите другое имя.", file=sys.stderr)
                sys.exit(1)
    elif context not in ('tabular', 'processor-tabular', 'eds-field') and \
            (attr_name in RESERVED_ATTR_NAMES or attr_name in RESERVED_ATTR_NAMES_RU):
        print(f"WARNING: Attribute '{attr_name}' conflicts with a standard attribute name. "
              "This may cause errors when loading into 1C.", file=sys.stderr)
    uid = new_uuid()
    X(f'{indent}<{elem_tag} uuid="{uid}">')
    X(f'{indent}\t<Properties>')
    X(f'{indent}\t\t<Name>{esc_xml(parsed["name"])}</Name>')
    emit_mltext(f'{indent}\t\t', 'Synonym', parsed['synonym'])
    if parsed.get('comment'):
        X(f'{indent}\t\t<Comment>{meta_dsl.esc_xml_text(parsed["comment"])}</Comment>')
    else:
        X(f'{indent}\t\t<Comment/>')

    # Type
    type_str = parsed['type']
    if parsed.get('typeEmpty'):
        # An explicit empty type (an attribute without a type / arbitrary) -> <Type/>.
        X(f'{indent}\t\t<Type/>')
    elif type_str:
        emit_value_type(f'{indent}\t\t', type_str)
    elif context == 'account-flag':
        # An accounting flag is Boolean by default.
        X(f'{indent}\t\t<Type>')
        X(f'{indent}\t\t\t<v8:Type>xs:boolean</v8:Type>')
        X(f'{indent}\t\t</Type>')
    else:
        # Default: an unqualified string.
        X(f'{indent}\t\t<Type>')
        X(f'{indent}\t\t\t<v8:Type>xs:string</v8:Type>')
        X(f'{indent}\t\t</Type>')

    pw_mode = 'true' if get_dsl_bool(parsed, ['passwordMode'], False) else 'false'
    X(f'{indent}\t\t<PasswordMode>{pw_mode}</PasswordMode>')
    emit_mltext(f'{indent}\t\t', 'Format', parsed.get('format'))
    emit_mltext(f'{indent}\t\t', 'EditFormat', parsed.get('editFormat'))
    emit_mltext(f'{indent}\t\t', 'ToolTip', parsed.get('tooltip'))
    X(f'{indent}\t\t<MarkNegatives>'
      f'{"true" if get_dsl_bool(parsed, ["markNegatives"], False) else "false"}</MarkNegatives>')
    if parsed.get('mask'):
        X(f'{indent}\t\t<Mask>{meta_dsl.esc_xml_text(parsed["mask"])}</Mask>')
    else:
        X(f'{indent}\t\t<Mask/>')
    multi_line = 'true' if (get_dsl_bool(parsed, ['multiLine'], False) or 'multiline' in parsed.get('flags', [])) else 'false'
    X(f'{indent}\t\t<MultiLine>{multi_line}</MultiLine>')
    X(f'{indent}\t\t<ExtendedEdit>'
      f'{"true" if get_dsl_bool(parsed, ["extendedEdit"], False) else "false"}</ExtendedEdit>')
    emit_min_max_value(f'{indent}\t\t', 'MinValue', parsed.get('minValue'))
    emit_min_max_value(f'{indent}\t\t', 'MaxValue', parsed.get('maxValue'))

    # FillFromFillingValue — not for tabular/processor/chart/register-other/register-accum.
    # The `master` shorthand of a leading register dimension conventionally also sets
    # FillFromFillingValue=true (authoring ergonomics; the decompiler writes master:true
    # plus an explicit fillFromFillingValue -> the round-trip holds).
    if context not in ('tabular', 'processor', 'chart', 'register-other', 'register-accum',
                       'register-calc', 'register-account'):
        ffv = 'true' if (get_dsl_bool(parsed, ['fillFromFillingValue'], False)
                         or (elem_tag == 'Dimension' and 'master' in parsed.get('flags', []))) else 'false'
        X(f'{indent}\t\t<FillFromFillingValue>{ffv}</FillFromFillingValue>')

    # FillValue — the same restriction
    if context not in ('tabular', 'processor', 'chart', 'register-other', 'register-accum',
                       'register-calc', 'register-account'):
        emit_fill_value(f'{indent}\t\t', type_str, parsed.get('fillValue'),
                        bool(parsed.get('hasFillValue')), bool(parsed.get('typeEmpty')))

    # FillChecking
    fill_checking = 'DontCheck'
    if 'req' in parsed.get('flags', []):
        fill_checking = 'ShowError'
    if parsed.get('fillChecking'):
        fill_checking = parsed['fillChecking']
    X(f'{indent}\t\t<FillChecking>{fill_checking}</FillChecking>')

    # An external data source field (eds-field) has no ChoiceFoldersAndItems/LinkByType,
    # and its ChoiceForm stands AFTER ChoiceHistoryOnInput — the order is taken from a
    # platform dump. (eds-field is not emitted by this port: no EDS support yet.)
    if context != 'eds-field':
        X(f'{indent}\t\t<ChoiceFoldersAndItems>'
          f'{parsed.get("choiceFoldersAndItems") or "Items"}</ChoiceFoldersAndItems>')
    emit_choice_parameter_links(f'{indent}\t\t', parsed.get('choiceParameterLinks'))
    emit_choice_parameters(f'{indent}\t\t', parsed.get('choiceParameters'))
    qc = parsed.get('quickChoice') or 'Auto'
    X(f'{indent}\t\t<QuickChoice>{qc}</QuickChoice>')
    coi = parsed.get('createOnInput') or 'Auto'
    X(f'{indent}\t\t<CreateOnInput>{coi}</CreateOnInput>')
    if context != 'eds-field':
        if parsed.get('choiceForm'):
            X(f'{indent}\t\t<ChoiceForm>{meta_dsl.esc_xml_text(parsed["choiceForm"])}</ChoiceForm>')
        else:
            X(f'{indent}\t\t<ChoiceForm/>')
        emit_link_by_type(f'{indent}\t\t', parsed.get('linkByType'))
    chi = parsed.get('choiceHistoryOnInput') or 'Auto'
    X(f'{indent}\t\t<ChoiceHistoryOnInput>{chi}</ChoiceHistoryOnInput>')

    # An external-source field: ChoiceForm stands AFTER ChoiceHistoryOnInput, then
    # NameInDataSource / ReadOnly / AllowNull — the order is taken from a platform dump.
    if context == 'eds-field':
        if parsed.get('choiceForm'):
            X(f'{indent}\t\t<ChoiceForm>{meta_dsl.esc_xml_text(parsed["choiceForm"])}</ChoiceForm>')
        else:
            X(f'{indent}\t\t<ChoiceForm/>')
        nids = parsed.get('nameInDataSource') or parsed.get('name')
        X(f'{indent}\t\t<NameInDataSource>{meta_dsl.esc_xml_text(nids)}</NameInDataSource>')
        ro = 'true' if (get_dsl_bool(parsed, ['readOnly'], False) or 'readonly' in parsed.get('flags', [])) else 'false'
        X(f'{indent}\t\t<ReadOnly>{ro}</ReadOnly>')
        an = 'true' if (get_dsl_bool(parsed, ['allowNull'], False) or 'nullable' in parsed.get('flags', [])) else 'false'
        X(f'{indent}\t\t<AllowNull>{an}</AllowNull>')

    # Information-register dimension: Master/MainFilter/DenyIncompleteValues (between
    # ChoiceHistoryOnInput and Indexing).
    if elem_tag == 'Dimension' and context == 'register-info':
        master = 'true' if (get_dsl_bool(parsed, ['master'], False) or 'master' in parsed.get('flags', [])) else 'false'
        main_filter = 'true' if (get_dsl_bool(parsed, ['mainFilter'], False) or 'mainfilter' in parsed.get('flags', [])) else 'false'
        deny_incomplete = 'true' if (get_dsl_bool(parsed, ['denyIncompleteValues'], False) or 'denyincomplete' in parsed.get('flags', [])) else 'false'
        X(f'{indent}\t\t<Master>{master}</Master>')
        X(f'{indent}\t\t<MainFilter>{main_filter}</MainFilter>')
        X(f'{indent}\t\t<DenyIncompleteValues>{deny_incomplete}</DenyIncompleteValues>')

    # Accumulation-register dimension: DenyIncompleteValues.
    if elem_tag == 'Dimension' and context == 'register-accum':
        deny_incomplete = 'true' if (get_dsl_bool(parsed, ['denyIncompleteValues'], False) or 'denyincomplete' in parsed.get('flags', [])) else 'false'
        X(f'{indent}\t\t<DenyIncompleteValues>{deny_incomplete}</DenyIncompleteValues>')

    # Calculation-register dimension: DenyIncompleteValues + BaseDimension.
    if elem_tag == 'Dimension' and context == 'register-calc':
        deny_incomplete = 'true' if (get_dsl_bool(parsed, ['denyIncompleteValues'], False) or 'denyincomplete' in parsed.get('flags', [])) else 'false'
        base_dimension = 'true' if (get_dsl_bool(parsed, ['baseDimension'], False) or 'base' in parsed.get('flags', [])) else 'false'
        X(f'{indent}\t\t<DenyIncompleteValues>{deny_incomplete}</DenyIncompleteValues>')
        X(f'{indent}\t\t<BaseDimension>{base_dimension}</BaseDimension>')
    # Calculation register: ScheduleLink of dimensions and attributes (NOT resources),
    # before Indexing. Empty by default.
    if context == 'register-calc' and elem_tag in ('Dimension', 'Attribute'):
        if parsed.get('scheduleLink'):
            X(f'{indent}\t\t<ScheduleLink>{meta_dsl.esc_xml_text(parsed["scheduleLink"])}</ScheduleLink>')
        else:
            X(f'{indent}\t\t<ScheduleLink/>')

    # Accounting-register dimension/resource: Balance + AccountingFlag, then
    # DenyIncompleteValues (dimension) / ExtDimensionAccountingFlag (resource).
    if context == 'register-account' and elem_tag in ('Dimension', 'Resource'):
        balance = 'true' if (get_dsl_bool(parsed, ['balance'], False) or 'balance' in parsed.get('flags', [])) else 'false'
        X(f'{indent}\t\t<Balance>{balance}</Balance>')
        if parsed.get('accountingFlag'):
            X(f'{indent}\t\t<AccountingFlag>{meta_dsl.esc_xml_text(parsed["accountingFlag"])}</AccountingFlag>')
        else:
            X(f'{indent}\t\t<AccountingFlag/>')
        if elem_tag == 'Dimension':
            deny_incomplete = 'true' if (get_dsl_bool(parsed, ['denyIncompleteValues'], False) or 'denyincomplete' in parsed.get('flags', [])) else 'false'
            X(f'{indent}\t\t<DenyIncompleteValues>{deny_incomplete}</DenyIncompleteValues>')
        elif parsed.get('extDimensionAccountingFlag'):
            X(f'{indent}\t\t<ExtDimensionAccountingFlag>{meta_dsl.esc_xml_text(parsed["extDimensionAccountingFlag"])}</ExtDimensionAccountingFlag>')
        else:
            X(f'{indent}\t\t<ExtDimensionAccountingFlag/>')

    # Use — on catalog/ПВХ attributes. The position DIFFERS: a catalog writes Use BEFORE
    # Indexing, ПВХ AFTER it (acc+erp corpus: Catalog `Use,Indexing,FullTextSearch`,
    # ПВХ `Indexing,Use,FullTextSearch,DataHistory`). Hence the separate "cct" context.
    use = parsed.get('use') or 'ForItem'
    if context == 'catalog':
        X(f'{indent}\t\t<Use>{use}</Use>')

    # Indexing/FullTextSearch/DataHistory — not for non-stored objects (processor,
    # processor-tabular) and not for external-source fields.
    if context not in ('processor', 'processor-tabular', 'eds-field'):
        # Accounting flags have no <Indexing>/<FullTextSearch>, but have <DataHistory>.
        if context != 'account-flag':
            # A resource of an accumulation/calculation/accounting register has NO
            # <Indexing> (only <FullTextSearch>); a dimension/attribute has it.
            if not (context in ('register-accum', 'register-calc', 'register-account') and elem_tag == 'Resource'):
                indexing = 'DontIndex'
                if 'index' in parsed.get('flags', []):
                    indexing = 'Index'
                if 'indexadditional' in parsed.get('flags', []):
                    indexing = 'IndexWithAdditionalOrder'
                if parsed.get('indexing'):
                    indexing = parsed['indexing']
                X(f'{indent}\t\t<Indexing>{indexing}</Indexing>')
            if context == 'cct':
                X(f'{indent}\t\t<Use>{use}</Use>')
            # Task addressing attribute: AddressingDimension between Indexing and FullTextSearch.
            if context == 'task-addressing' and elem_tag == 'AddressingAttribute':
                if parsed.get('addressingDimension'):
                    X(f'{indent}\t\t<AddressingDimension>'
                      f'{meta_dsl.esc_xml_text(parsed["addressingDimension"])}</AddressingDimension>')
                else:
                    X(f'{indent}\t\t<AddressingDimension/>')
            fts = parsed.get('fullTextSearch') or 'Use'
            X(f'{indent}\t\t<FullTextSearch>{fts}</FullTextSearch>')
        # Accumulation-register dimension: UseInTotals (after FullTextSearch, default true).
        if elem_tag == 'Dimension' and context == 'register-accum':
            use_in_totals = 'false' if (not get_dsl_bool(parsed, ['useInTotals'], True)
                                        or 'nouseintotals' in parsed.get('flags', [])) else 'true'
            X(f'{indent}\t\t<UseInTotals>{use_in_totals}</UseInTotals>')
        # DataHistory — not for Chart* types and the non-information register family.
        if context not in ('chart', 'register-other', 'register-accum', 'register-calc', 'register-account'):
            dh = parsed.get('dataHistory') or 'Use'
            X(f'{indent}\t\t<DataHistory>{dh}</DataHistory>')
    # Format 2.18 (8.3.25): type-reduction mode — last in Properties and ONLY on an
    # information-register dimension.
    if is_format_218 and elem_tag == 'Dimension' and context == 'register-info':
        trm = parsed.get('typeReductionMode') or 'TransformValues'
        X(f'{indent}\t\t<TypeReductionMode>{trm}</TypeReductionMode>')

    X(f'{indent}\t</Properties>')
    X(f'{indent}</{elem_tag}>')

# ---------------------------------------------------------------------------
# 9. TabularSection emitter
# ---------------------------------------------------------------------------

def emit_tabular_section(indent, ts_name, columns, object_type, object_name,
                         ts_synonym=None, ts_tooltip=None, ts_comment=None,
                         ts_line_number=None, ts_fill_checking=None, ts_use=None,
                         ts_line_number_length=None):
    uid = new_uuid()
    X(f'{indent}<TabularSection uuid="{uid}">')
    type_prefix = f'{object_type}TabularSection'
    row_prefix = f'{object_type}TabularSectionRow'
    X(f'{indent}\t<InternalInfo>')
    X(f'{indent}\t\t<xr:GeneratedType name="{type_prefix}.{object_name}.{ts_name}" category="TabularSection">')
    X(f'{indent}\t\t\t<xr:TypeId>{new_uuid()}</xr:TypeId>')
    X(f'{indent}\t\t\t<xr:ValueId>{new_uuid()}</xr:ValueId>')
    X(f'{indent}\t\t</xr:GeneratedType>')
    X(f'{indent}\t\t<xr:GeneratedType name="{row_prefix}.{object_name}.{ts_name}" category="TabularSectionRow">')
    X(f'{indent}\t\t\t<xr:TypeId>{new_uuid()}</xr:TypeId>')
    X(f'{indent}\t\t\t<xr:ValueId>{new_uuid()}</xr:ValueId>')
    X(f'{indent}\t\t</xr:GeneratedType>')
    X(f'{indent}\t</InternalInfo>')
    ts_synonym = ts_synonym if ts_synonym is not None else split_camel_case(ts_name)
    X(f'{indent}\t<Properties>')
    X(f'{indent}\t\t<Name>{esc_xml(ts_name)}</Name>')
    emit_mltext(f'{indent}\t\t', 'Synonym', ts_synonym)
    if ts_comment:
        X(f'{indent}\t\t<Comment>{meta_dsl.esc_xml_text(ts_comment)}</Comment>')
    else:
        X(f'{indent}\t\t<Comment/>')
    emit_mltext(f'{indent}\t\t', 'ToolTip', ts_tooltip)
    ts_fc = normalize_enum_value('FillChecking', str(ts_fill_checking)) if ts_fill_checking else 'DontCheck'
    X(f'{indent}\t\t<FillChecking>{ts_fc}</FillChecking>')
    # The TS standard-attributes block (LineNumber) is emitted ALWAYS, except for the
    # `lineNumber: ""` suppression (a home convention of suppressed dumps): ~6% of
    # tabular sections historically omit the block (the rule is not derivable).
    if not (isinstance(ts_line_number, str) and ts_line_number == ''):
        emit_tabular_standard_attributes(f'{indent}\t\t', ts_line_number)
    # Use is present on hierarchical reference types (Catalog, ChartOfCharacteristicTypes);
    # a Document has no Use. Default ForItem; ForFolderAndItem/ForFolder on an explicit key.
    if object_type in ('Catalog', 'ChartOfCharacteristicTypes'):
        use = normalize_enum_value('TabularSection.Use', str(ts_use)) if ts_use else 'ForItem'
        X(f'{indent}\t\t<Use>{use}</Use>')
    # Format 2.20 (8.3.27): tabular row-number length. Last in Properties; the default
    # comes from the compatibility mode. ONLY on objects stored in the DB: processors and
    # reports get no such tag (0 of 235+257 processor TS, 0 of 106+8 report TS checked).
    if is_format_220 and object_type not in ('DataProcessor', 'Report', 'ExternalDataProcessor', 'ExternalReport'):
        if ts_line_number_length is not None and str(ts_line_number_length) != '':
            lnl = int(ts_line_number_length)
        else:
            lnl = line_number_length_default
        X(f'{indent}\t\t<LineNumberLength>{lnl}</LineNumberLength>')
    X(f'{indent}\t</Properties>')
    ts_context = 'processor-tabular' if object_type in ('DataProcessor', 'Report') else 'tabular'
    X(f'{indent}\t<ChildObjects>')
    for col in columns:
        parsed = parse_attribute_shorthand(col)
        emit_attribute(f'{indent}\t\t', parsed, ts_context)
    X(f'{indent}\t</ChildObjects>')
    X(f'{indent}</TabularSection>')

# ---------------------------------------------------------------------------
# 10. EnumValue emitter
# ---------------------------------------------------------------------------

def emit_enum_value(indent, parsed):
    uid = new_uuid()
    X(f'{indent}<EnumValue uuid="{uid}">')
    X(f'{indent}\t<Properties>')
    X(f'{indent}\t\t<Name>{esc_xml(parsed["name"])}</Name>')
    emit_mltext(f'{indent}\t\t', 'Synonym', parsed['synonym'])
    if parsed.get('comment'):
        X(f'{indent}\t\t<Comment>{meta_dsl.esc_xml_text(parsed["comment"])}</Comment>')
    else:
        X(f'{indent}\t\t<Comment/>')
    # Enum value color — a format 2.21 (8.5) property, last in Properties.
    if is_format_221:
        color = parsed.get('color') or 'auto'
        X(f'{indent}\t\t<Color>{meta_dsl.esc_xml_text(str(color))}</Color>')
    X(f'{indent}\t</Properties>')
    X(f'{indent}</EnumValue>')

# ---------------------------------------------------------------------------
# 11. Dimension emitter
# ---------------------------------------------------------------------------

def emit_dimension(indent, parsed, register_type):
    uid = new_uuid()
    X(f'{indent}<Dimension uuid="{uid}">')
    X(f'{indent}\t<Properties>')
    X(f'{indent}\t\t<Name>{esc_xml(parsed["name"])}</Name>')
    emit_mltext(f'{indent}\t\t', 'Synonym', parsed['synonym'])
    X(f'{indent}\t\t<Comment/>')
    type_str = parsed['type']
    if type_str:
        emit_value_type(f'{indent}\t\t', type_str)
    else:
        X(f'{indent}\t\t<Type>')
        X(f'{indent}\t\t\t<v8:Type>xs:string</v8:Type>')
        X(f'{indent}\t\t</Type>')
    X(f'{indent}\t\t<PasswordMode>false</PasswordMode>')
    X(f'{indent}\t\t<Format/>')
    X(f'{indent}\t\t<EditFormat/>')
    X(f'{indent}\t\t<ToolTip/>')
    X(f'{indent}\t\t<MarkNegatives>false</MarkNegatives>')
    X(f'{indent}\t\t<Mask/>')
    multi_line = 'true' if (get_dsl_bool(parsed, ['multiLine'], False) or 'multiline' in parsed.get('flags', [])) else 'false'
    X(f'{indent}\t\t<MultiLine>{multi_line}</MultiLine>')
    X(f'{indent}\t\t<ExtendedEdit>false</ExtendedEdit>')
    X(f'{indent}\t\t<MinValue xsi:nil="true"/>')
    X(f'{indent}\t\t<MaxValue xsi:nil="true"/>')
    flags = parsed.get('flags', [])
    if register_type == 'InformationRegister':
        fill_from = 'true' if 'master' in flags else 'false'
        X(f'{indent}\t\t<FillFromFillingValue>{fill_from}</FillFromFillingValue>')
        X(f'{indent}\t\t<FillValue xsi:nil="true"/>')
    fill_checking = 'DontCheck'
    if 'req' in flags:
        fill_checking = 'ShowError'
    X(f'{indent}\t\t<FillChecking>{fill_checking}</FillChecking>')
    X(f'{indent}\t\t<ChoiceFoldersAndItems>Items</ChoiceFoldersAndItems>')
    X(f'{indent}\t\t<ChoiceParameterLinks/>')
    X(f'{indent}\t\t<ChoiceParameters/>')
    X(f'{indent}\t\t<QuickChoice>Auto</QuickChoice>')
    X(f'{indent}\t\t<CreateOnInput>Auto</CreateOnInput>')
    X(f'{indent}\t\t<ChoiceForm/>')
    X(f'{indent}\t\t<LinkByType/>')
    X(f'{indent}\t\t<ChoiceHistoryOnInput>Auto</ChoiceHistoryOnInput>')
    if register_type == 'InformationRegister':
        master = 'true' if 'master' in flags else 'false'
        main_filter = 'true' if 'mainfilter' in flags else 'false'
        deny_incomplete = 'true' if 'denyincomplete' in flags else 'false'
        X(f'{indent}\t\t<Master>{master}</Master>')
        X(f'{indent}\t\t<MainFilter>{main_filter}</MainFilter>')
        X(f'{indent}\t\t<DenyIncompleteValues>{deny_incomplete}</DenyIncompleteValues>')
    if register_type == 'AccumulationRegister':
        deny_incomplete = 'true' if 'denyincomplete' in flags else 'false'
        X(f'{indent}\t\t<DenyIncompleteValues>{deny_incomplete}</DenyIncompleteValues>')
    indexing = 'DontIndex'
    if 'index' in flags:
        indexing = 'Index'
    X(f'{indent}\t\t<Indexing>{indexing}</Indexing>')
    X(f'{indent}\t\t<FullTextSearch>Use</FullTextSearch>')
    if register_type == 'AccumulationRegister':
        use_in_totals = 'false' if 'nouseintotals' in flags else 'true'
        X(f'{indent}\t\t<UseInTotals>{use_in_totals}</UseInTotals>')
    if register_type == 'InformationRegister':
        X(f'{indent}\t\t<DataHistory>Use</DataHistory>')
    # Format 2.18 (8.3.25): type-reduction mode goes last in Properties and only
    # on information-register dimensions — the platform writes it nowhere else.
    if is_format_218 and register_type == 'InformationRegister':
        trm = parsed.get('typeReductionMode') or 'TransformValues'
        X(f'{indent}\t\t<TypeReductionMode>{trm}</TypeReductionMode>')
    X(f'{indent}\t</Properties>')
    X(f'{indent}</Dimension>')

# ---------------------------------------------------------------------------
# 12. Resource emitter
# ---------------------------------------------------------------------------

def emit_resource(indent, parsed, register_type):
    uid = new_uuid()
    X(f'{indent}<Resource uuid="{uid}">')
    X(f'{indent}\t<Properties>')
    X(f'{indent}\t\t<Name>{esc_xml(parsed["name"])}</Name>')
    emit_mltext(f'{indent}\t\t', 'Synonym', parsed['synonym'])
    X(f'{indent}\t\t<Comment/>')
    type_str = parsed['type']
    if type_str:
        emit_value_type(f'{indent}\t\t', type_str)
    else:
        X(f'{indent}\t\t<Type>')
        X(f'{indent}\t\t\t<v8:Type>xs:decimal</v8:Type>')
        X(f'{indent}\t\t\t<v8:NumberQualifiers>')
        X(f'{indent}\t\t\t\t<v8:Digits>15</v8:Digits>')
        X(f'{indent}\t\t\t\t<v8:FractionDigits>2</v8:FractionDigits>')
        X(f'{indent}\t\t\t\t<v8:AllowedSign>Any</v8:AllowedSign>')
        X(f'{indent}\t\t\t</v8:NumberQualifiers>')
        X(f'{indent}\t\t</Type>')
    X(f'{indent}\t\t<PasswordMode>false</PasswordMode>')
    X(f'{indent}\t\t<Format/>')
    X(f'{indent}\t\t<EditFormat/>')
    X(f'{indent}\t\t<ToolTip/>')
    X(f'{indent}\t\t<MarkNegatives>false</MarkNegatives>')
    X(f'{indent}\t\t<Mask/>')
    multi_line = 'true' if (get_dsl_bool(parsed, ['multiLine'], False) or 'multiline' in parsed.get('flags', [])) else 'false'
    X(f'{indent}\t\t<MultiLine>{multi_line}</MultiLine>')
    X(f'{indent}\t\t<ExtendedEdit>false</ExtendedEdit>')
    X(f'{indent}\t\t<MinValue xsi:nil="true"/>')
    X(f'{indent}\t\t<MaxValue xsi:nil="true"/>')
    if register_type == 'InformationRegister':
        X(f'{indent}\t\t<FillFromFillingValue>false</FillFromFillingValue>')
        X(f'{indent}\t\t<FillValue xsi:nil="true"/>')
    flags = parsed.get('flags', [])
    fill_checking = 'DontCheck'
    if 'req' in flags:
        fill_checking = 'ShowError'
    X(f'{indent}\t\t<FillChecking>{fill_checking}</FillChecking>')
    X(f'{indent}\t\t<ChoiceFoldersAndItems>Items</ChoiceFoldersAndItems>')
    X(f'{indent}\t\t<ChoiceParameterLinks/>')
    X(f'{indent}\t\t<ChoiceParameters/>')
    X(f'{indent}\t\t<QuickChoice>Auto</QuickChoice>')
    X(f'{indent}\t\t<CreateOnInput>Auto</CreateOnInput>')
    X(f'{indent}\t\t<ChoiceForm/>')
    X(f'{indent}\t\t<LinkByType/>')
    X(f'{indent}\t\t<ChoiceHistoryOnInput>Auto</ChoiceHistoryOnInput>')
    if register_type == 'InformationRegister':
        X(f'{indent}\t\t<Indexing>DontIndex</Indexing>')
        X(f'{indent}\t\t<FullTextSearch>Use</FullTextSearch>')
        X(f'{indent}\t\t<DataHistory>Use</DataHistory>')
    if register_type == 'AccumulationRegister':
        X(f'{indent}\t\t<FullTextSearch>Use</FullTextSearch>')
    X(f'{indent}\t</Properties>')
    X(f'{indent}</Resource>')

# ---------------------------------------------------------------------------
# 13. Property emitters per type
# ---------------------------------------------------------------------------

def emit_catalog_properties(indent):
    i = indent
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    if defn.get('comment'):
        X(f'{i}<Comment>{meta_dsl.esc_xml_text(defn["comment"])}</Comment>')
    else:
        X(f'{i}<Comment/>')
    hierarchical = 'true' if get_dsl_bool(defn, ['hierarchical'], False) else 'false'
    hierarchy_type = get_enum_prop('HierarchyType', 'hierarchyType', 'HierarchyFoldersAndItems')
    X(f'{i}<Hierarchical>{hierarchical}</Hierarchical>')
    X(f'{i}<HierarchyType>{hierarchy_type}</HierarchyType>')
    limit_level_count = 'true' if get_dsl_bool(defn, ['limitLevelCount'], False) else 'false'
    level_count = str(defn['levelCount']) if defn.get('levelCount') is not None else '2'
    folders_on_top = 'false' if not get_dsl_bool(defn, ['foldersOnTop'], True) else 'true'
    X(f'{i}<LimitLevelCount>{limit_level_count}</LimitLevelCount>')
    X(f'{i}<LevelCount>{level_count}</LevelCount>')
    X(f'{i}<FoldersOnTop>{folders_on_top}</FoldersOnTop>')
    use_std_cmds = 'true' if get_bool_prop('useStandardCommands', True) else 'false'
    X(f'{i}<UseStandardCommands>{use_std_cmds}</UseStandardCommands>')
    owners = defn.get('owners', [])
    if owners:
        X(f'{i}<Owners>')
        for owner_ref in owners:
            full_ref = meta_dsl.normalize_md_object_ref(str(owner_ref), 'Catalog')
            X(f'{i}\t<xr:Item xsi:type="xr:MDObjectRef">{esc_xml(full_ref)}</xr:Item>')
        X(f'{i}</Owners>')
    else:
        X(f'{i}<Owners/>')
    subordination_use = get_enum_prop('SubordinationUse', 'subordinationUse', 'ToItems')
    X(f'{i}<SubordinationUse>{subordination_use}</SubordinationUse>')
    code_length = str(defn['codeLength']) if defn.get('codeLength') is not None else '9'
    description_length = str(defn['descriptionLength']) if defn.get('descriptionLength') is not None else '25'
    code_type = get_enum_prop('CodeType', 'codeType', 'String')
    code_allowed_length = get_enum_prop('CodeAllowedLength', 'codeAllowedLength', 'Variable')
    autonumbering = 'false' if not get_dsl_bool(defn, ['autonumbering'], True) else 'true'
    check_unique = 'true' if get_dsl_bool(defn, ['checkUnique'], False) else 'false'
    X(f'{i}<CodeLength>{code_length}</CodeLength>')
    X(f'{i}<DescriptionLength>{description_length}</DescriptionLength>')
    X(f'{i}<CodeType>{code_type}</CodeType>')
    X(f'{i}<CodeAllowedLength>{code_allowed_length}</CodeAllowedLength>')
    code_series = get_enum_prop('CodeSeries', 'codeSeries', 'WholeCatalog')
    X(f'{i}<CodeSeries>{code_series}</CodeSeries>')
    X(f'{i}<CheckUnique>{check_unique}</CheckUnique>')
    X(f'{i}<Autonumbering>{autonumbering}</Autonumbering>')
    default_presentation = get_enum_prop('DefaultPresentation', 'defaultPresentation', 'AsDescription')
    X(f'{i}<DefaultPresentation>{default_presentation}</DefaultPresentation>')
    emit_standard_attributes(i, 'Catalog')
    emit_characteristics(i, defn.get('characteristics'))
    X(f'{i}<PredefinedDataUpdate>'
      f'{get_enum_prop("PredefinedDataUpdate", "predefinedDataUpdate", "Auto")}'
      f'</PredefinedDataUpdate>')
    X(f'{i}<EditType>{get_enum_prop("EditType", "editType", "InDialog")}</EditType>')
    quick_choice = 'true' if get_dsl_bool(defn, ['quickChoice'], False) else 'false'
    choice_mode = get_enum_prop('ChoiceMode', 'choiceMode', 'BothWays')
    X(f'{i}<QuickChoice>{quick_choice}</QuickChoice>')
    X(f'{i}<ChoiceMode>{choice_mode}</ChoiceMode>')
    # InputByString: an explicit `inputByString` override (names are auto-resolved,
    # [] means empty), otherwise [Description if D>0] + [Code if C>0].
    if test_def_key('inputByString'):
        ib_fields = [meta_dsl.expand_data_path(str(f)) for f in (defn.get('inputByString') or [])]
    else:
        ib_fields = []
        if int(description_length) > 0:
            ib_fields.append(f'Catalog.{obj_name}.StandardAttribute.Description')
        if int(code_length) > 0:
            ib_fields.append(f'Catalog.{obj_name}.StandardAttribute.Code')
    emit_field_block(i, 'InputByString', ib_fields)
    X(f'{i}<SearchStringModeOnInputByString>'
      f'{get_enum_prop("SearchStringModeOnInputByString", "searchStringModeOnInputByString", "Begin")}'
      f'</SearchStringModeOnInputByString>')
    X(f'{i}<FullTextSearchOnInputByString>'
      f'{get_enum_prop("FullTextSearchOnInputByString", "fullTextSearchOnInputByString", "DontUse")}'
      f'</FullTextSearchOnInputByString>')
    X(f'{i}<ChoiceDataGetModeOnInputByString>Directly</ChoiceDataGetModeOnInputByString>')
    for tag, key in (('DefaultObjectForm', 'defaultObjectForm'),
                     ('DefaultFolderForm', 'defaultFolderForm'),
                     ('DefaultListForm', 'defaultListForm'),
                     ('DefaultChoiceForm', 'defaultChoiceForm'),
                     ('DefaultFolderChoiceForm', 'defaultFolderChoiceForm'),
                     ('AuxiliaryObjectForm', 'auxiliaryObjectForm'),
                     ('AuxiliaryFolderForm', 'auxiliaryFolderForm'),
                     ('AuxiliaryListForm', 'auxiliaryListForm'),
                     ('AuxiliaryChoiceForm', 'auxiliaryChoiceForm'),
                     ('AuxiliaryFolderChoiceForm', 'auxiliaryFolderChoiceForm')):
        emit_form_ref(i, tag, defn.get(key))
    incl_help = 'true' if get_bool_prop('includeHelpInContents', False) else 'false'
    X(f'{i}<IncludeHelpInContents>{incl_help}</IncludeHelpInContents>')
    emit_based_on(i, defn.get('basedOn'))
    dl_fields = ([meta_dsl.expand_data_path(str(f)) for f in (defn.get('dataLockFields') or [])]
                 if test_def_key('dataLockFields') else [])
    emit_field_block(i, 'DataLockFields', dl_fields)
    data_lock_control_mode = get_enum_prop('DataLockControlMode', 'dataLockControlMode', 'Managed')
    X(f'{i}<DataLockControlMode>{data_lock_control_mode}</DataLockControlMode>')
    full_text_search = get_enum_prop('FullTextSearch', 'fullTextSearch', 'Use')
    X(f'{i}<FullTextSearch>{full_text_search}</FullTextSearch>')
    for tag, key in (('ObjectPresentation', 'objectPresentation'),
                     ('ExtendedObjectPresentation', 'extendedObjectPresentation'),
                     ('ListPresentation', 'listPresentation'),
                     ('ExtendedListPresentation', 'extendedListPresentation'),
                     ('Explanation', 'explanation')):
        emit_mltext(i, tag, defn.get(key))
    X(f'{i}<CreateOnInput>{get_enum_prop("CreateOnInput", "createOnInput", "Use")}</CreateOnInput>')
    X(f'{i}<ChoiceHistoryOnInput>'
      f'{get_enum_prop("ChoiceHistoryOnInput", "choiceHistoryOnInput", "Auto")}'
      f'</ChoiceHistoryOnInput>')
    X(f'{i}<DataHistory>DontUse</DataHistory>')
    X(f'{i}<UpdateDataHistoryImmediatelyAfterWrite>false</UpdateDataHistoryImmediatelyAfterWrite>')
    X(f'{i}<ExecuteAfterWriteDataHistoryVersionProcessing>false</ExecuteAfterWriteDataHistoryVersionProcessing>')

def emit_document_properties(indent):
    i = indent
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    if defn.get('comment'):
        X(f'{i}<Comment>{meta_dsl.esc_xml_text(defn["comment"])}</Comment>')
    else:
        X(f'{i}<Comment/>')
    use_std_cmd = 'true' if get_bool_prop('useStandardCommands', True) else 'false'
    X(f'{i}<UseStandardCommands>{use_std_cmd}</UseStandardCommands>')
    emit_verbatim_ref(i, 'Numerator', defn.get('numerator'))

    number_type = get_enum_prop('NumberType', 'numberType', 'String')
    number_length = str(defn['numberLength']) if defn.get('numberLength') is not None else '11'
    number_allowed_length = get_enum_prop('NumberAllowedLength', 'numberAllowedLength', 'Variable')
    number_periodicity = get_enum_prop('NumberPeriodicity', 'numberPeriodicity', 'Year')
    check_unique = 'false' if not get_dsl_bool(defn, ['checkUnique'], True) else 'true'
    autonumbering = 'false' if not get_dsl_bool(defn, ['autonumbering'], True) else 'true'
    X(f'{i}<NumberType>{number_type}</NumberType>')
    X(f'{i}<NumberLength>{number_length}</NumberLength>')
    X(f'{i}<NumberAllowedLength>{number_allowed_length}</NumberAllowedLength>')
    X(f'{i}<NumberPeriodicity>{number_periodicity}</NumberPeriodicity>')
    X(f'{i}<CheckUnique>{check_unique}</CheckUnique>')
    X(f'{i}<Autonumbering>{autonumbering}</Autonumbering>')

    emit_standard_attributes(i, 'Document')
    emit_characteristics(i, defn.get('characteristics'))
    emit_based_on(i, defn.get('basedOn'))

    # InputByString: an explicit `inputByString` override, otherwise [Number if N>0].
    # Number is in the input-by-string default only at a non-zero NumberLength, like
    # the code of a catalog («Указано неверное поле для ввода по строке: Номер»,
    # 8.3.24 / 8.5.1).
    if test_def_key('inputByString'):
        ib_fields = [meta_dsl.expand_data_path(str(f)) for f in (defn.get('inputByString') or [])]
    else:
        ib_fields = ([f'Document.{obj_name}.StandardAttribute.Number']
                     if int(number_length) > 0 else [])
    emit_field_block(i, 'InputByString', ib_fields)
    X(f'{i}<CreateOnInput>{get_enum_prop("CreateOnInput", "createOnInput", "Use")}</CreateOnInput>')
    X(f'{i}<SearchStringModeOnInputByString>'
      f'{get_enum_prop("SearchStringModeOnInputByString", "searchStringModeOnInputByString", "Begin")}'
      f'</SearchStringModeOnInputByString>')
    X(f'{i}<FullTextSearchOnInputByString>'
      f'{get_enum_prop("FullTextSearchOnInputByString", "fullTextSearchOnInputByString", "DontUse")}'
      f'</FullTextSearchOnInputByString>')
    X(f'{i}<ChoiceDataGetModeOnInputByString>Directly</ChoiceDataGetModeOnInputByString>')
    for tag, key in (('DefaultObjectForm', 'defaultObjectForm'),
                     ('DefaultListForm', 'defaultListForm'),
                     ('DefaultChoiceForm', 'defaultChoiceForm'),
                     ('AuxiliaryObjectForm', 'auxiliaryObjectForm'),
                     ('AuxiliaryListForm', 'auxiliaryListForm'),
                     ('AuxiliaryChoiceForm', 'auxiliaryChoiceForm')):
        emit_form_ref(i, tag, defn.get(key))

    X(f'{i}<Posting>{get_enum_prop("Posting", "posting", "Allow")}</Posting>')
    X(f'{i}<RealTimePosting>{get_enum_prop("RealTimePosting", "realTimePosting", "Deny")}</RealTimePosting>')
    X(f'{i}<RegisterRecordsDeletion>'
      f'{get_enum_prop("RegisterRecordsDeletion", "registerRecordsDeletion", "AutoDelete")}'
      f'</RegisterRecordsDeletion>')
    X(f'{i}<RegisterRecordsWritingOnPost>'
      f'{get_enum_prop("RegisterRecordsWritingOnPost", "registerRecordsWritingOnPost", "WriteSelected")}'
      f'</RegisterRecordsWritingOnPost>')
    X(f'{i}<SequenceFilling>{get_enum_prop("SequenceFilling", "sequenceFilling", "AutoFill")}</SequenceFilling>')

    # RegisterRecords — the document's movements (MDObjectRef list; type synonyms resolved)
    reg_records = []
    for rr in (defn.get('registerRecords') or []):
        rr_str = str(rr)
        if '.' in rr_str:
            dot_idx = rr_str.index('.')
            rr_prefix = rr_str[:dot_idx]
            rr_suffix = rr_str[dot_idx + 1:]
            rr_prefix = object_type_synonyms.get(rr_prefix, rr_prefix)
            reg_records.append(f'{rr_prefix}.{rr_suffix}')
        else:
            reg_records.append(rr_str)
    emit_md_ref_list(i, 'RegisterRecords', reg_records)

    post_in_priv = 'false' if not get_dsl_bool(defn, ['postInPrivilegedMode'], True) else 'true'
    unpost_in_priv = 'false' if not get_dsl_bool(defn, ['unpostInPrivilegedMode'], True) else 'true'
    X(f'{i}<PostInPrivilegedMode>{post_in_priv}</PostInPrivilegedMode>')
    X(f'{i}<UnpostInPrivilegedMode>{unpost_in_priv}</UnpostInPrivilegedMode>')
    incl_help = 'true' if get_bool_prop('includeHelpInContents', False) else 'false'
    X(f'{i}<IncludeHelpInContents>{incl_help}</IncludeHelpInContents>')
    dl_fields = ([meta_dsl.expand_data_path(str(f)) for f in (defn.get('dataLockFields') or [])]
                 if test_def_key('dataLockFields') else [])
    emit_field_block(i, 'DataLockFields', dl_fields)
    X(f'{i}<DataLockControlMode>'
      f'{get_enum_prop("DataLockControlMode", "dataLockControlMode", "Managed")}'
      f'</DataLockControlMode>')
    X(f'{i}<FullTextSearch>{get_enum_prop("FullTextSearch", "fullTextSearch", "Use")}</FullTextSearch>')

    for tag, key in (('ObjectPresentation', 'objectPresentation'),
                     ('ExtendedObjectPresentation', 'extendedObjectPresentation'),
                     ('ListPresentation', 'listPresentation'),
                     ('ExtendedListPresentation', 'extendedListPresentation'),
                     ('Explanation', 'explanation')):
        emit_mltext(i, tag, defn.get(key))
    X(f'{i}<ChoiceHistoryOnInput>'
      f'{get_enum_prop("ChoiceHistoryOnInput", "choiceHistoryOnInput", "Auto")}'
      f'</ChoiceHistoryOnInput>')
    X(f'{i}<DataHistory>{get_enum_prop("DataHistory", "dataHistory", "DontUse")}</DataHistory>')
    upd_dh = 'true' if get_bool_prop('updateDataHistoryImmediatelyAfterWrite', False) else 'false'
    X(f'{i}<UpdateDataHistoryImmediatelyAfterWrite>{upd_dh}</UpdateDataHistoryImmediatelyAfterWrite>')
    exec_dh = 'true' if get_bool_prop('executeAfterWriteDataHistoryVersionProcessing', False) else 'false'
    X(f'{i}<ExecuteAfterWriteDataHistoryVersionProcessing>{exec_dh}'
      f'</ExecuteAfterWriteDataHistoryVersionProcessing>')


def emit_enum_properties(indent):
    i = indent
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    if defn.get('comment'):
        X(f'{i}<Comment>{meta_dsl.esc_xml_text(defn["comment"])}</Comment>')
    else:
        X(f'{i}<Comment/>')
    use_std_cmds = 'true' if get_bool_prop('useStandardCommands', False) else 'false'
    X(f'{i}<UseStandardCommands>{use_std_cmds}</UseStandardCommands>')

    emit_standard_attributes(i, 'Enum')
    emit_characteristics(i, defn.get('characteristics'))

    quick_choice = 'false' if not get_dsl_bool(defn, ['quickChoice'], True) else 'true'
    X(f'{i}<QuickChoice>{quick_choice}</QuickChoice>')
    X(f'{i}<ChoiceMode>{get_enum_prop("ChoiceMode", "choiceMode", "BothWays")}</ChoiceMode>')
    for tag, key in (('DefaultListForm', 'defaultListForm'),
                     ('DefaultChoiceForm', 'defaultChoiceForm'),
                     ('AuxiliaryListForm', 'auxiliaryListForm'),
                     ('AuxiliaryChoiceForm', 'auxiliaryChoiceForm')):
        emit_form_ref(i, tag, defn.get(key))
    for tag, key in (('ListPresentation', 'listPresentation'),
                     ('ExtendedListPresentation', 'extendedListPresentation'),
                     ('Explanation', 'explanation')):
        emit_mltext(i, tag, defn.get(key))
    X(f'{i}<ChoiceHistoryOnInput>'
      f'{get_enum_prop("ChoiceHistoryOnInput", "choiceHistoryOnInput", "Auto")}'
      f'</ChoiceHistoryOnInput>')


def emit_constant_properties(indent):
    i = indent
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    if defn.get('comment'):
        X(f'{i}<Comment>{meta_dsl.esc_xml_text(defn["comment"])}</Comment>')
    else:
        X(f'{i}<Comment/>')

    # Type from valueType. An explicitly empty '' means <Type/> (an untyped
    # constant); a missing key falls back to String.
    value_type = build_type_str(defn, value_type_only=True)
    type_empty = defn.get('valueType') is not None and str(defn['valueType']).strip() == ''
    if type_empty:
        X(f'{i}<Type/>')
    else:
        emit_value_type(i, value_type or 'String')

    use_std_cmds = 'true' if get_bool_prop('useStandardCommands', True) else 'false'
    X(f'{i}<UseStandardCommands>{use_std_cmds}</UseStandardCommands>')
    emit_verbatim_ref(i, 'DefaultForm', defn.get('defaultForm'))
    emit_mltext(i, 'ExtendedPresentation', defn.get('extendedPresentation'))
    emit_mltext(i, 'Explanation', defn.get('explanation'))
    X(f'{i}<PasswordMode>{"true" if get_bool_prop("passwordMode", False) else "false"}</PasswordMode>')
    emit_mltext(i, 'Format', defn.get('format'))
    emit_mltext(i, 'EditFormat', defn.get('editFormat'))
    emit_mltext(i, 'ToolTip', defn.get('tooltip'))
    X(f'{i}<MarkNegatives>{"true" if get_bool_prop("markNegatives", False) else "false"}</MarkNegatives>')
    if defn.get('mask'):
        X(f'{i}<Mask>{meta_dsl.esc_xml_text(defn["mask"])}</Mask>')
    else:
        X(f'{i}<Mask/>')
    X(f'{i}<MultiLine>{"true" if get_bool_prop("multiLine", False) else "false"}</MultiLine>')
    X(f'{i}<ExtendedEdit>{"true" if get_bool_prop("extendedEdit", False) else "false"}</ExtendedEdit>')
    emit_min_max_value(i, 'MinValue', defn.get('minValue'))
    emit_min_max_value(i, 'MaxValue', defn.get('maxValue'))
    X(f'{i}<FillChecking>{get_enum_prop("FillChecking", "fillChecking", "DontCheck")}</FillChecking>')
    X(f'{i}<ChoiceFoldersAndItems>'
      f'{get_enum_prop("ChoiceFoldersAndItems", "choiceFoldersAndItems", "Items")}'
      f'</ChoiceFoldersAndItems>')
    emit_choice_parameter_links(i, defn.get('choiceParameterLinks'))
    emit_choice_parameters(i, defn.get('choiceParameters'))
    X(f'{i}<QuickChoice>{get_enum_prop("QuickChoice", "quickChoice", "Auto")}</QuickChoice>')
    if defn.get('choiceForm'):
        X(f'{i}<ChoiceForm>{esc_xml(str(defn["choiceForm"]))}</ChoiceForm>')
    else:
        X(f'{i}<ChoiceForm/>')
    emit_link_by_type(i, defn.get('linkByType'))
    X(f'{i}<ChoiceHistoryOnInput>'
      f'{get_enum_prop("ChoiceHistoryOnInput", "choiceHistoryOnInput", "Auto")}'
      f'</ChoiceHistoryOnInput>')

    X(f'{i}<DataLockControlMode>'
      f'{get_enum_prop("DataLockControlMode", "dataLockControlMode", "Managed")}'
      f'</DataLockControlMode>')
    X(f'{i}<DataHistory>{get_enum_prop("DataHistory", "dataHistory", "DontUse")}</DataHistory>')
    upd_dh = 'true' if get_bool_prop('updateDataHistoryImmediatelyAfterWrite', False) else 'false'
    X(f'{i}<UpdateDataHistoryImmediatelyAfterWrite>{upd_dh}</UpdateDataHistoryImmediatelyAfterWrite>')
    exec_dh = 'true' if get_bool_prop('executeAfterWriteDataHistoryVersionProcessing', False) else 'false'
    X(f'{i}<ExecuteAfterWriteDataHistoryVersionProcessing>{exec_dh}'
      f'</ExecuteAfterWriteDataHistoryVersionProcessing>')


def emit_information_register_properties(indent):
    i = indent
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    if defn.get('comment'):
        X(f'{i}<Comment>{meta_dsl.esc_xml_text(defn["comment"])}</Comment>')
    else:
        X(f'{i}<Comment/>')
    use_std_cmd = 'true' if get_bool_prop('useStandardCommands', True) else 'false'
    X(f'{i}<UseStandardCommands>{use_std_cmd}</UseStandardCommands>')
    X(f'{i}<EditType>{get_enum_prop("EditType", "editType", "InDialog")}</EditType>')
    for tag, key in (('DefaultRecordForm', 'defaultRecordForm'),
                     ('DefaultListForm', 'defaultListForm'),
                     ('AuxiliaryRecordForm', 'auxiliaryRecordForm'),
                     ('AuxiliaryListForm', 'auxiliaryListForm')):
        emit_form_ref(i, tag, defn.get(key))

    emit_standard_attributes(i, 'InformationRegister')

    periodicity = get_enum_prop('InformationRegisterPeriodicity', 'periodicity', 'Nonperiodical')
    write_mode = get_enum_prop('WriteMode', 'writeMode', 'Independent')
    # MainFilterOnPeriod is taken independently — deriving it from periodicity is
    # wrong against the reference corpus.
    main_filter_on_period = 'true' if get_bool_prop('mainFilterOnPeriod', False) else 'false'
    X(f'{i}<InformationRegisterPeriodicity>{periodicity}</InformationRegisterPeriodicity>')
    X(f'{i}<WriteMode>{write_mode}</WriteMode>')
    X(f'{i}<MainFilterOnPeriod>{main_filter_on_period}</MainFilterOnPeriod>')
    incl_help = 'true' if get_bool_prop('includeHelpInContents', False) else 'false'
    X(f'{i}<IncludeHelpInContents>{incl_help}</IncludeHelpInContents>')

    X(f'{i}<DataLockControlMode>'
      f'{get_enum_prop("DataLockControlMode", "dataLockControlMode", "Managed")}'
      f'</DataLockControlMode>')
    X(f'{i}<FullTextSearch>{get_enum_prop("FullTextSearch", "fullTextSearch", "Use")}</FullTextSearch>')

    en_tot_first = 'true' if get_bool_prop('enableTotalsSliceFirst', False) else 'false'
    en_tot_last = 'true' if get_bool_prop('enableTotalsSliceLast', False) else 'false'
    X(f'{i}<EnableTotalsSliceFirst>{en_tot_first}</EnableTotalsSliceFirst>')
    X(f'{i}<EnableTotalsSliceLast>{en_tot_last}</EnableTotalsSliceLast>')
    for tag, key in (('RecordPresentation', 'recordPresentation'),
                     ('ExtendedRecordPresentation', 'extendedRecordPresentation'),
                     ('ListPresentation', 'listPresentation'),
                     ('ExtendedListPresentation', 'extendedListPresentation'),
                     ('Explanation', 'explanation')):
        emit_mltext(i, tag, defn.get(key))
    X(f'{i}<DataHistory>{get_enum_prop("DataHistory", "dataHistory", "DontUse")}</DataHistory>')
    upd_dh = 'true' if get_bool_prop('updateDataHistoryImmediatelyAfterWrite', False) else 'false'
    X(f'{i}<UpdateDataHistoryImmediatelyAfterWrite>{upd_dh}</UpdateDataHistoryImmediatelyAfterWrite>')
    exec_dh = 'true' if get_bool_prop('executeAfterWriteDataHistoryVersionProcessing', False) else 'false'
    X(f'{i}<ExecuteAfterWriteDataHistoryVersionProcessing>{exec_dh}'
      f'</ExecuteAfterWriteDataHistoryVersionProcessing>')


def emit_accumulation_register_properties(indent):
    i = indent
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    if defn.get('comment'):
        X(f'{i}<Comment>{meta_dsl.esc_xml_text(defn["comment"])}</Comment>')
    else:
        X(f'{i}<Comment/>')
    use_std_cmd = 'true' if get_bool_prop('useStandardCommands', True) else 'false'
    X(f'{i}<UseStandardCommands>{use_std_cmd}</UseStandardCommands>')
    emit_form_ref(i, 'DefaultListForm', defn.get('defaultListForm'))
    emit_form_ref(i, 'AuxiliaryListForm', defn.get('auxiliaryListForm'))

    X(f'{i}<RegisterType>{get_enum_prop("RegisterType", "registerType", "Balance")}</RegisterType>')
    incl_help = 'true' if get_bool_prop('includeHelpInContents', False) else 'false'
    X(f'{i}<IncludeHelpInContents>{incl_help}</IncludeHelpInContents>')

    emit_standard_attributes(i, 'AccumulationRegister')

    X(f'{i}<DataLockControlMode>'
      f'{get_enum_prop("DataLockControlMode", "dataLockControlMode", "Managed")}'
      f'</DataLockControlMode>')
    X(f'{i}<FullTextSearch>{get_enum_prop("FullTextSearch", "fullTextSearch", "Use")}</FullTextSearch>')

    enable_totals_splitting = 'false' if not get_dsl_bool(defn, ['enableTotalsSplitting'], True) else 'true'
    X(f'{i}<EnableTotalsSplitting>{enable_totals_splitting}</EnableTotalsSplitting>')

    for tag, key in (('ListPresentation', 'listPresentation'),
                     ('ExtendedListPresentation', 'extendedListPresentation'),
                     ('Explanation', 'explanation')):
        emit_mltext(i, tag, defn.get(key))


def emit_defined_type_properties(indent):
    i = indent
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    if defn.get('comment'):
        X(f'{i}<Comment>{meta_dsl.esc_xml_text(defn["comment"])}</Comment>')
    else:
        X(f'{i}<Comment/>')

    # Composite value type joined with ' + '. Accepts valueType (string) or
    # valueTypes (array); emission goes through the shared emit_value_type, which
    # handles d5p1 refs, cfg: refs, platform types and qualifiers.
    if defn.get('valueType'):
        vt_raw = defn['valueType']
        vt = ' + '.join(str(v) for v in vt_raw) if isinstance(vt_raw, list) else str(vt_raw)
    elif defn.get('valueTypes'):
        vt = ' + '.join(str(v) for v in defn['valueTypes'])
    else:
        vt = ''
    if vt:
        # The composition of a defined type is concrete types only: the platform
        # rejects a type set inside it with «Недопустимый тип» (measured on 8.3.24.1691
        # for DefinedType, Characteristic, AnyRef and bare references). Refuse here,
        # so the error names the reason instead of coming from the Configurator.
        start = len(lines)
        emit_value_type(i, vt)
        sets = get_emitted_type_sets(start)
        if sets:
            print(f"Определяемый тип '{obj_name}': в составе тип-множество — {', '.join(sets)}. "
                  "Платформа такую конфигурацию не загрузит («Недопустимый тип»). Состав "
                  "определяемого типа — только конкретные типы (CatalogRef.<Имя>, "
                  "Number(15,2) и т.п.).", file=sys.stderr)
            sys.exit(1)
    else:
        X(f'{i}<Type/>')


def emit_common_module_properties(indent):
    i = indent
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    if defn.get('comment'):
        X(f'{i}<Comment>{meta_dsl.esc_xml_text(defn["comment"])}</Comment>')
    else:
        X(f'{i}<Comment/>')
    context = str(defn['context']) if defn.get('context') else ''
    global_val = 'true' if get_dsl_bool(defn, ['global'], False) else 'false'
    server = 'false'
    server_call = 'false'
    client_managed = 'false'
    client_ordinary = 'false'
    external_connection = 'false'
    privileged = 'false'
    if context == 'server' or context == 'serverCall':
        server = 'true'
        server_call = 'true'
    elif context == 'client':
        client_managed = 'true'
    elif context == 'serverClient':
        server = 'true'
        client_managed = 'true'
    else:
        if get_dsl_bool(defn, ['server'], False):
            server = 'true'
        if get_dsl_bool(defn, ['serverCall'], False):
            server_call = 'true'
        if get_dsl_bool(defn, ['clientManagedApplication'], False):
            client_managed = 'true'
        if get_dsl_bool(defn, ['clientOrdinaryApplication'], False):
            client_ordinary = 'true'
        if get_dsl_bool(defn, ['externalConnection'], False):
            external_connection = 'true'
        if get_dsl_bool(defn, ['privileged'], False):
            privileged = 'true'
    X(f'{i}<Global>{global_val}</Global>')
    X(f'{i}<ClientManagedApplication>{client_managed}</ClientManagedApplication>')
    X(f'{i}<Server>{server}</Server>')
    X(f'{i}<ExternalConnection>{external_connection}</ExternalConnection>')
    X(f'{i}<ClientOrdinaryApplication>{client_ordinary}</ClientOrdinaryApplication>')
    X(f'{i}<ServerCall>{server_call}</ServerCall>')
    X(f'{i}<Privileged>{privileged}</Privileged>')
    return_values_reuse = get_enum_prop('ReturnValuesReuse', 'returnValuesReuse', 'DontUse')
    X(f'{i}<ReturnValuesReuse>{return_values_reuse}</ReturnValuesReuse>')

def emit_scheduled_job_properties(indent):
    i = indent
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    if defn.get('comment'):
        X(f'{i}<Comment>{meta_dsl.esc_xml_text(defn["comment"])}</Comment>')
    else:
        X(f'{i}<Comment/>')
    method_name = str(defn['methodName']) if defn.get('methodName') else ''
    if method_name and not method_name.startswith('CommonModule.'):
        method_name = f'CommonModule.{method_name}'
    X(f'{i}<MethodName>{esc_xml(method_name)}</MethodName>')
    # Description is a flat string and defaults to EMPTY — substituting the
    # synonym here breaks the decompile/compile round-trip.
    description = str(defn['description']) if defn.get('description') else ''
    if description:
        X(f'{i}<Description>{meta_dsl.esc_xml_text(description)}</Description>')
    else:
        X(f'{i}<Description/>')
    key = str(defn['key']) if defn.get('key') else ''
    X(f'{i}<Key>{esc_xml(key)}</Key>')
    use = 'true' if get_dsl_bool(defn, ['use'], False) else 'false'
    X(f'{i}<Use>{use}</Use>')
    predefined = 'true' if get_dsl_bool(defn, ['predefined'], False) else 'false'
    X(f'{i}<Predefined>{predefined}</Predefined>')
    restart_count = str(defn['restartCountOnFailure']) if defn.get('restartCountOnFailure') is not None else '3'
    restart_interval = str(defn['restartIntervalOnFailure']) if defn.get('restartIntervalOnFailure') is not None else '10'
    X(f'{i}<RestartCountOnFailure>{restart_count}</RestartCountOnFailure>')
    X(f'{i}<RestartIntervalOnFailure>{restart_interval}</RestartIntervalOnFailure>')


def emit_event_subscription_properties(indent):
    i = indent
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    if defn.get('comment'):
        X(f'{i}<Comment>{meta_dsl.esc_xml_text(defn["comment"])}</Comment>')
    else:
        X(f'{i}<Comment/>')
    # Source is a set of source types. Object types (CatalogObject.X /
    # DocumentObject.X / ...RecordSet / ...Manager) go out as cfg:, reference
    # types as d5p1 — emit_type_content owns that split, so Russian roots are
    # accepted here too.
    sources = list(defn.get('source', []))
    if sources:
        X(f'{i}<Source>')
        for src in sources:
            emit_type_content(f'{i}\t', resolve_type_str(str(src)))
        X(f'{i}</Source>')
    else:
        X(f'{i}<Source/>')
    event = str(defn['event']) if defn.get('event') else 'BeforeWrite'
    X(f'{i}<Event>{event}</Event>')
    handler = str(defn['handler']) if defn.get('handler') else ''
    if handler and not handler.startswith('CommonModule.'):
        handler = f'CommonModule.{handler}'
    X(f'{i}<Handler>{esc_xml(handler)}</Handler>')


# --- 13b. Report, DataProcessor ---

def emit_report_properties(indent):
    i = indent
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    if defn.get('comment'):
        X(f'{i}<Comment>{meta_dsl.esc_xml_text(defn["comment"])}</Comment>')
    else:
        X(f'{i}<Comment/>')
    # UseStandardCommands defaults to true: with false and no explicit command
    # placement the object is reachable only through a navigation link.
    use_std_cmds = 'true' if get_bool_prop('useStandardCommands', True) else 'false'
    X(f'{i}<UseStandardCommands>{use_std_cmds}</UseStandardCommands>')

    for tag, key in (('DefaultForm', 'defaultForm'),
                     ('AuxiliaryForm', 'auxiliaryForm'),
                     ('MainDataCompositionSchema', 'mainDataCompositionSchema'),
                     ('DefaultSettingsForm', 'defaultSettingsForm'),
                     ('AuxiliarySettingsForm', 'auxiliarySettingsForm'),
                     ('DefaultVariantForm', 'defaultVariantForm')):
        emit_verbatim_ref(i, tag, defn.get(key))
    # Auxiliary report variant form — a format 2.21 (8.5) property.
    if is_format_221:
        emit_verbatim_ref(i, 'AuxiliaryVariantForm', defn.get('auxiliaryVariantForm'))
    for tag, key in (('VariantsStorage', 'variantsStorage'),
                     ('SettingsStorage', 'settingsStorage')):
        emit_verbatim_ref(i, tag, defn.get(key))
    incl_help = 'true' if get_bool_prop('includeHelpInContents', False) else 'false'
    X(f'{i}<IncludeHelpInContents>{incl_help}</IncludeHelpInContents>')
    emit_mltext(i, 'ExtendedPresentation', defn.get('extendedPresentation'))
    emit_mltext(i, 'Explanation', defn.get('explanation'))


def emit_data_processor_properties(indent):
    i = indent
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    if defn.get('comment'):
        X(f'{i}<Comment>{meta_dsl.esc_xml_text(defn["comment"])}</Comment>')
    else:
        X(f'{i}<Comment/>')
    use_std_cmds = 'true' if get_bool_prop('useStandardCommands', True) else 'false'
    X(f'{i}<UseStandardCommands>{use_std_cmds}</UseStandardCommands>')

    emit_verbatim_ref(i, 'DefaultForm', defn.get('defaultForm'))
    emit_verbatim_ref(i, 'AuxiliaryForm', defn.get('auxiliaryForm'))
    incl_help = 'true' if get_bool_prop('includeHelpInContents', False) else 'false'
    X(f'{i}<IncludeHelpInContents>{incl_help}</IncludeHelpInContents>')
    emit_mltext(i, 'ExtendedPresentation', defn.get('extendedPresentation'))
    emit_mltext(i, 'Explanation', defn.get('explanation'))


# --- 13c. ExchangePlan, ChartOfCharacteristicTypes, DocumentJournal ---

def emit_exchange_plan_properties(indent):
    i = indent
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    if defn.get('comment'):
        X(f'{i}<Comment>{meta_dsl.esc_xml_text(defn["comment"])}</Comment>')
    else:
        X(f'{i}<Comment/>')
    use_std_cmd = 'true' if get_bool_prop('useStandardCommands', True) else 'false'
    X(f'{i}<UseStandardCommands>{use_std_cmd}</UseStandardCommands>')

    code_length = str(defn['codeLength']) if defn.get('codeLength') is not None else '9'
    description_length = str(defn['descriptionLength']) if defn.get('descriptionLength') is not None else '150'
    code_allowed_length = get_enum_prop('CodeAllowedLength', 'codeAllowedLength', 'Variable')
    X(f'{i}<CodeLength>{code_length}</CodeLength>')
    X(f'{i}<CodeAllowedLength>{code_allowed_length}</CodeAllowedLength>')
    X(f'{i}<DescriptionLength>{description_length}</DescriptionLength>')
    X(f'{i}<DefaultPresentation>'
      f'{get_enum_prop("DefaultPresentation", "defaultPresentation", "AsDescription")}'
      f'</DefaultPresentation>')
    X(f'{i}<EditType>{get_enum_prop("EditType", "editType", "InDialog")}</EditType>')
    quick_choice = 'true' if get_dsl_bool(defn, ['quickChoice'], False) else 'false'
    X(f'{i}<QuickChoice>{quick_choice}</QuickChoice>')
    X(f'{i}<ChoiceMode>{get_enum_prop("ChoiceMode", "choiceMode", "BothWays")}</ChoiceMode>')

    if test_def_key('inputByString'):
        ib_fields = [meta_dsl.expand_data_path(str(f)) for f in (defn.get('inputByString') or [])]
    else:
        ib_fields = []
        if int(description_length) > 0:
            ib_fields.append(f'ExchangePlan.{obj_name}.StandardAttribute.Description')
        if int(code_length) > 0:
            ib_fields.append(f'ExchangePlan.{obj_name}.StandardAttribute.Code')
    emit_field_block(i, 'InputByString', ib_fields)
    X(f'{i}<SearchStringModeOnInputByString>'
      f'{get_enum_prop("SearchStringModeOnInputByString", "searchStringModeOnInputByString", "Begin")}'
      f'</SearchStringModeOnInputByString>')
    X(f'{i}<FullTextSearchOnInputByString>'
      f'{get_enum_prop("FullTextSearchOnInputByString", "fullTextSearchOnInputByString", "DontUse")}'
      f'</FullTextSearchOnInputByString>')
    X(f'{i}<ChoiceDataGetModeOnInputByString>Directly</ChoiceDataGetModeOnInputByString>')
    for tag, key in (('DefaultObjectForm', 'defaultObjectForm'),
                     ('DefaultListForm', 'defaultListForm'),
                     ('DefaultChoiceForm', 'defaultChoiceForm'),
                     ('AuxiliaryObjectForm', 'auxiliaryObjectForm'),
                     ('AuxiliaryListForm', 'auxiliaryListForm'),
                     ('AuxiliaryChoiceForm', 'auxiliaryChoiceForm')):
        emit_form_ref(i, tag, defn.get(key))

    emit_standard_attributes(i, 'ExchangePlan')
    emit_characteristics(i, defn.get('characteristics'))
    emit_based_on(i, defn.get('basedOn'))

    distributed = 'true' if get_dsl_bool(defn, ['distributedInfoBase'], False) else 'false'
    include_ext = 'true' if get_dsl_bool(defn, ['includeConfigurationExtensions'], False) else 'false'
    X(f'{i}<DistributedInfoBase>{distributed}</DistributedInfoBase>')
    X(f'{i}<IncludeConfigurationExtensions>{include_ext}</IncludeConfigurationExtensions>')

    X(f'{i}<CreateOnInput>{get_enum_prop("CreateOnInput", "createOnInput", "DontUse")}</CreateOnInput>')
    X(f'{i}<ChoiceHistoryOnInput>'
      f'{get_enum_prop("ChoiceHistoryOnInput", "choiceHistoryOnInput", "Auto")}'
      f'</ChoiceHistoryOnInput>')
    incl_help = 'true' if get_bool_prop('includeHelpInContents', False) else 'false'
    X(f'{i}<IncludeHelpInContents>{incl_help}</IncludeHelpInContents>')
    dl_fields = ([meta_dsl.expand_data_path(str(f)) for f in (defn.get('dataLockFields') or [])]
                 if test_def_key('dataLockFields') else [])
    emit_field_block(i, 'DataLockFields', dl_fields)
    X(f'{i}<DataLockControlMode>'
      f'{get_enum_prop("DataLockControlMode", "dataLockControlMode", "Managed")}'
      f'</DataLockControlMode>')
    X(f'{i}<FullTextSearch>{get_enum_prop("FullTextSearch", "fullTextSearch", "Use")}</FullTextSearch>')

    for tag, key in (('ObjectPresentation', 'objectPresentation'),
                     ('ExtendedObjectPresentation', 'extendedObjectPresentation'),
                     ('ListPresentation', 'listPresentation'),
                     ('ExtendedListPresentation', 'extendedListPresentation'),
                     ('Explanation', 'explanation')):
        emit_mltext(i, tag, defn.get(key))
    X(f'{i}<DataHistory>{get_enum_prop("DataHistory", "dataHistory", "DontUse")}</DataHistory>')
    upd_dh = 'true' if get_bool_prop('updateDataHistoryImmediatelyAfterWrite', False) else 'false'
    X(f'{i}<UpdateDataHistoryImmediatelyAfterWrite>{upd_dh}</UpdateDataHistoryImmediatelyAfterWrite>')
    exec_dh = 'true' if get_bool_prop('executeAfterWriteDataHistoryVersionProcessing', False) else 'false'
    X(f'{i}<ExecuteAfterWriteDataHistoryVersionProcessing>{exec_dh}'
      f'</ExecuteAfterWriteDataHistoryVersionProcessing>')


def emit_chart_of_characteristic_types_properties(indent):
    i = indent
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    if defn.get('comment'):
        X(f'{i}<Comment>{meta_dsl.esc_xml_text(defn["comment"])}</Comment>')
    else:
        X(f'{i}<Comment/>')
    use_std_cmd = 'true' if get_bool_prop('useStandardCommands', True) else 'false'
    X(f'{i}<UseStandardCommands>{use_std_cmd}</UseStandardCommands>')
    incl_help = 'true' if get_bool_prop('includeHelpInContents', False) else 'false'
    X(f'{i}<IncludeHelpInContents>{incl_help}</IncludeHelpInContents>')

    # CharacteristicExtValues — the catalog of additional characteristic values
    emit_verbatim_ref(i, 'CharacteristicExtValues', defn.get('characteristicExtValues'))

    # Type — the characteristic's value type (composite). valueType may be a
    # "A + B + C" string or an array; with no key at all we emit the platform default.
    vt = defn.get('valueType')
    if not vt and defn.get('valueTypes'):
        vt = ' + '.join(str(v) for v in defn['valueTypes'])
    elif isinstance(vt, list):
        vt = ' + '.join(str(v) for v in vt)
    if vt:
        start = len(lines)
        emit_value_type(i, str(vt))
        # The value type of a ChartOfCharacteristicTypes offers only a single DefinedType
        # set in the Configurator; a bare metatype and AnyRef are not offered, and AnyRef
        # silently becomes AnyIBRef on a dump. The platform loads it — a warning, not an error.
        for ts in get_emitted_type_sets(start):
            if not re.match(r'^DefinedType\.', ts):
                print(f"WARNING: План видов характеристик '{obj_name}': тип значения '{ts}' "
                      "Конфигуратор не предлагает (в дереве выбора это папка без флажка). "
                      "Платформа загрузит, но AnyRef вернётся как AnyIBRef. Обычно нужен "
                      "конкретный тип или ОпределяемыйТип.<Имя>.", file=sys.stderr)
    else:
        X(f'{i}<Type>')
        X(f'{i}\t<v8:Type>xs:boolean</v8:Type>')
        X(f'{i}\t<v8:Type>xs:string</v8:Type>')
        X(f'{i}\t<v8:StringQualifiers>')
        X(f'{i}\t\t<v8:Length>100</v8:Length>')
        X(f'{i}\t\t<v8:AllowedLength>Variable</v8:AllowedLength>')
        X(f'{i}\t</v8:StringQualifiers>')
        X(f'{i}\t<v8:Type>xs:decimal</v8:Type>')
        X(f'{i}\t<v8:NumberQualifiers>')
        X(f'{i}\t\t<v8:Digits>15</v8:Digits>')
        X(f'{i}\t\t<v8:FractionDigits>2</v8:FractionDigits>')
        X(f'{i}\t\t<v8:AllowedSign>Any</v8:AllowedSign>')
        X(f'{i}\t</v8:NumberQualifiers>')
        X(f'{i}\t<v8:Type>xs:dateTime</v8:Type>')
        X(f'{i}\t<v8:DateQualifiers>')
        X(f'{i}\t\t<v8:DateFractions>DateTime</v8:DateFractions>')
        X(f'{i}\t</v8:DateQualifiers>')
        X(f'{i}</Type>')

    hierarchical = 'true' if get_dsl_bool(defn, ['hierarchical'], False) else 'false'
    X(f'{i}<Hierarchical>{hierarchical}</Hierarchical>')
    folders_on_top = 'false' if not get_dsl_bool(defn, ['foldersOnTop'], True) else 'true'
    X(f'{i}<FoldersOnTop>{folders_on_top}</FoldersOnTop>')

    code_length = str(defn['codeLength']) if defn.get('codeLength') is not None else '9'
    description_length = str(defn['descriptionLength']) if defn.get('descriptionLength') is not None else '100'
    X(f'{i}<CodeLength>{code_length}</CodeLength>')
    X(f'{i}<CodeAllowedLength>'
      f'{get_enum_prop("CodeAllowedLength", "codeAllowedLength", "Variable")}</CodeAllowedLength>')
    X(f'{i}<DescriptionLength>{description_length}</DescriptionLength>')
    X(f'{i}<CodeSeries>{get_enum_prop("CodeSeries", "codeSeries", "WholeCharacteristicKind")}</CodeSeries>')
    check_unique = 'false' if not get_dsl_bool(defn, ['checkUnique'], True) else 'true'
    X(f'{i}<CheckUnique>{check_unique}</CheckUnique>')
    autonumbering = 'false' if not get_dsl_bool(defn, ['autonumbering'], True) else 'true'
    X(f'{i}<Autonumbering>{autonumbering}</Autonumbering>')
    X(f'{i}<DefaultPresentation>'
      f'{get_enum_prop("DefaultPresentation", "defaultPresentation", "AsDescription")}'
      f'</DefaultPresentation>')

    emit_standard_attributes(i, 'ChartOfCharacteristicTypes')
    emit_characteristics(i, defn.get('characteristics'))
    X(f'{i}<PredefinedDataUpdate>'
      f'{get_enum_prop("PredefinedDataUpdate", "predefinedDataUpdate", "Auto")}</PredefinedDataUpdate>')
    X(f'{i}<EditType>{get_enum_prop("EditType", "editType", "InDialog")}</EditType>')
    quick_choice = 'true' if get_dsl_bool(defn, ['quickChoice'], False) else 'false'
    X(f'{i}<QuickChoice>{quick_choice}</QuickChoice>')
    X(f'{i}<ChoiceMode>{get_enum_prop("ChoiceMode", "choiceMode", "BothWays")}</ChoiceMode>')

    if test_def_key('inputByString'):
        ib_fields = [meta_dsl.expand_data_path(str(f)) for f in (defn.get('inputByString') or [])]
    else:
        ib_fields = []
        if int(description_length) > 0:
            ib_fields.append(f'ChartOfCharacteristicTypes.{obj_name}.StandardAttribute.Description')
        if int(code_length) > 0:
            ib_fields.append(f'ChartOfCharacteristicTypes.{obj_name}.StandardAttribute.Code')
    emit_field_block(i, 'InputByString', ib_fields)
    X(f'{i}<CreateOnInput>{get_enum_prop("CreateOnInput", "createOnInput", "DontUse")}</CreateOnInput>')
    X(f'{i}<SearchStringModeOnInputByString>'
      f'{get_enum_prop("SearchStringModeOnInputByString", "searchStringModeOnInputByString", "Begin")}'
      f'</SearchStringModeOnInputByString>')
    X(f'{i}<ChoiceDataGetModeOnInputByString>Directly</ChoiceDataGetModeOnInputByString>')
    X(f'{i}<FullTextSearchOnInputByString>'
      f'{get_enum_prop("FullTextSearchOnInputByString", "fullTextSearchOnInputByString", "DontUse")}'
      f'</FullTextSearchOnInputByString>')
    X(f'{i}<ChoiceHistoryOnInput>'
      f'{get_enum_prop("ChoiceHistoryOnInput", "choiceHistoryOnInput", "Auto")}</ChoiceHistoryOnInput>')
    for tag, key in (('DefaultObjectForm', 'defaultObjectForm'),
                     ('DefaultFolderForm', 'defaultFolderForm'),
                     ('DefaultListForm', 'defaultListForm'),
                     ('DefaultChoiceForm', 'defaultChoiceForm'),
                     ('DefaultFolderChoiceForm', 'defaultFolderChoiceForm'),
                     ('AuxiliaryObjectForm', 'auxiliaryObjectForm'),
                     ('AuxiliaryFolderForm', 'auxiliaryFolderForm'),
                     ('AuxiliaryListForm', 'auxiliaryListForm'),
                     ('AuxiliaryChoiceForm', 'auxiliaryChoiceForm'),
                     ('AuxiliaryFolderChoiceForm', 'auxiliaryFolderChoiceForm')):
        emit_form_ref(i, tag, defn.get(key))
    emit_based_on(i, defn.get('basedOn'))
    dl_fields = ([meta_dsl.expand_data_path(str(f)) for f in (defn.get('dataLockFields') or [])]
                 if test_def_key('dataLockFields') else [])
    emit_field_block(i, 'DataLockFields', dl_fields)
    X(f'{i}<DataLockControlMode>'
      f'{get_enum_prop("DataLockControlMode", "dataLockControlMode", "Managed")}</DataLockControlMode>')
    X(f'{i}<FullTextSearch>{get_enum_prop("FullTextSearch", "fullTextSearch", "Use")}</FullTextSearch>')
    for tag, key in (('ObjectPresentation', 'objectPresentation'),
                     ('ExtendedObjectPresentation', 'extendedObjectPresentation'),
                     ('ListPresentation', 'listPresentation'),
                     ('ExtendedListPresentation', 'extendedListPresentation'),
                     ('Explanation', 'explanation')):
        emit_mltext(i, tag, defn.get(key))
    X(f'{i}<DataHistory>{get_enum_prop("DataHistory", "dataHistory", "DontUse")}</DataHistory>')
    upd_dh = 'true' if get_bool_prop('updateDataHistoryImmediatelyAfterWrite', False) else 'false'
    X(f'{i}<UpdateDataHistoryImmediatelyAfterWrite>{upd_dh}</UpdateDataHistoryImmediatelyAfterWrite>')
    exec_dh = 'true' if get_bool_prop('executeAfterWriteDataHistoryVersionProcessing', False) else 'false'
    X(f'{i}<ExecuteAfterWriteDataHistoryVersionProcessing>{exec_dh}'
      f'</ExecuteAfterWriteDataHistoryVersionProcessing>')


def emit_document_journal_properties(indent):
    i = indent
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    if defn.get('comment'):
        X(f'{i}<Comment>{meta_dsl.esc_xml_text(defn["comment"])}</Comment>')
    else:
        X(f'{i}<Comment/>')

    emit_verbatim_ref(i, 'DefaultForm', defn.get('defaultForm'))
    emit_verbatim_ref(i, 'AuxiliaryForm', defn.get('auxiliaryForm'))
    use_std_cmds = 'true' if get_bool_prop('useStandardCommands', True) else 'false'
    X(f'{i}<UseStandardCommands>{use_std_cmds}</UseStandardCommands>')

    # RegisteredDocuments — the documents this journal registers
    emit_md_ref_list(i, 'RegisteredDocuments', defn.get('registeredDocuments'))

    incl_help = 'true' if get_bool_prop('includeHelpInContents', False) else 'false'
    X(f'{i}<IncludeHelpInContents>{incl_help}</IncludeHelpInContents>')

    emit_standard_attributes(i, 'DocumentJournal')

    for tag, key in (('ListPresentation', 'listPresentation'),
                     ('ExtendedListPresentation', 'extendedListPresentation'),
                     ('Explanation', 'explanation')):
        emit_mltext(i, tag, defn.get(key))


def emit_chart_of_accounts_properties(indent):
    i = indent
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    if defn.get('comment'):
        X(f'{i}<Comment>{meta_dsl.esc_xml_text(defn["comment"])}</Comment>')
    else:
        X(f'{i}<Comment/>')
    use_std_cmd = 'true' if get_bool_prop('useStandardCommands', True) else 'false'
    X(f'{i}<UseStandardCommands>{use_std_cmd}</UseStandardCommands>')
    incl_help = 'true' if get_bool_prop('includeHelpInContents', False) else 'false'
    X(f'{i}<IncludeHelpInContents>{incl_help}</IncludeHelpInContents>')
    emit_based_on(i, defn.get('basedOn'))

    # ExtDimensionTypes — the chart of characteristic types holding the extra
    # dimension kinds (ПланВидовХарактеристик.X is accepted).
    ext_dim_types = resolve_type_prefix_syn(str(defn['extDimensionTypes'])) if defn.get('extDimensionTypes') else ''
    if ext_dim_types:
        X(f'{i}<ExtDimensionTypes>{esc_xml(ext_dim_types)}</ExtDimensionTypes>')
    else:
        X(f'{i}<ExtDimensionTypes/>')

    # Without a characteristics chart the platform refuses a count > 0, so the
    # default is 0 without one and 3 with one.
    if defn.get('maxExtDimensionCount') is not None:
        max_ext_dim = str(defn['maxExtDimensionCount'])
    else:
        max_ext_dim = '3' if ext_dim_types else '0'
    X(f'{i}<MaxExtDimensionCount>{max_ext_dim}</MaxExtDimensionCount>')

    if defn.get('codeMask'):
        X(f'{i}<CodeMask>{meta_dsl.esc_xml_text(defn["codeMask"])}</CodeMask>')
    else:
        X(f'{i}<CodeMask/>')

    code_length = str(defn['codeLength']) if defn.get('codeLength') is not None else '9'
    description_length = str(defn['descriptionLength']) if defn.get('descriptionLength') is not None else '25'
    X(f'{i}<CodeLength>{code_length}</CodeLength>')
    X(f'{i}<DescriptionLength>{description_length}</DescriptionLength>')
    X(f'{i}<CodeSeries>{get_enum_prop("CodeSeries", "codeSeries", "WholeChartOfAccounts")}</CodeSeries>')
    check_unique = 'false' if not get_dsl_bool(defn, ['checkUnique'], True) else 'true'
    X(f'{i}<CheckUnique>{check_unique}</CheckUnique>')
    X(f'{i}<DefaultPresentation>'
      f'{get_enum_prop("DefaultPresentation", "defaultPresentation", "AsCode")}</DefaultPresentation>')

    emit_standard_attributes(i, 'ChartOfAccounts')
    emit_characteristics(i, defn.get('characteristics'))

    # StandardTabularSections — ExtDimensionTypes. The wrapper is fixed by the
    # platform (Synonym with an empty lang, Comment/ToolTip/FillChecking) and
    # nests four standard attributes.
    X(f'{i}<StandardTabularSections>')
    X(f'{i}\t<xr:StandardTabularSection name="ExtDimensionTypes">')
    X(f'{i}\t\t<xr:Synonym>')
    X(f'{i}\t\t\t<v8:item>')
    X(f'{i}\t\t\t\t<v8:lang/>')
    X(f'{i}\t\t\t\t<v8:content>Виды субконто</v8:content>')
    X(f'{i}\t\t\t</v8:item>')
    X(f'{i}\t\t</xr:Synonym>')
    X(f'{i}\t\t<xr:Comment/>')
    X(f'{i}\t\t<xr:ToolTip/>')
    X(f'{i}\t\t<xr:FillChecking>DontCheck</xr:FillChecking>')
    X(f'{i}\t\t<xr:StandardAttributes>')
    for st_attr in ('TurnoversOnly', 'Predefined', 'ExtDimensionType', 'LineNumber'):
        st_ov = {'FillChecking': 'ShowError'} if st_attr == 'ExtDimensionType' else None
        emit_standard_attribute(f'{i}\t\t\t', st_attr, st_ov)
    X(f'{i}\t\t</xr:StandardAttributes>')
    X(f'{i}\t</xr:StandardTabularSection>')
    X(f'{i}</StandardTabularSections>')

    X(f'{i}<PredefinedDataUpdate>'
      f'{get_enum_prop("PredefinedDataUpdate", "predefinedDataUpdate", "Auto")}</PredefinedDataUpdate>')
    X(f'{i}<EditType>{get_enum_prop("EditType", "editType", "InDialog")}</EditType>')
    quick_choice = 'true' if get_dsl_bool(defn, ['quickChoice'], False) else 'false'
    X(f'{i}<QuickChoice>{quick_choice}</QuickChoice>')
    X(f'{i}<ChoiceMode>{get_enum_prop("ChoiceMode", "choiceMode", "BothWays")}</ChoiceMode>')

    if test_def_key('inputByString'):
        ib_fields = [meta_dsl.expand_data_path(str(f)) for f in (defn.get('inputByString') or [])]
    else:
        ib_fields = []
        if int(description_length) > 0:
            ib_fields.append(f'ChartOfAccounts.{obj_name}.StandardAttribute.Description')
        if int(code_length) > 0:
            ib_fields.append(f'ChartOfAccounts.{obj_name}.StandardAttribute.Code')
    emit_field_block(i, 'InputByString', ib_fields)
    X(f'{i}<SearchStringModeOnInputByString>'
      f'{get_enum_prop("SearchStringModeOnInputByString", "searchStringModeOnInputByString", "Begin")}'
      f'</SearchStringModeOnInputByString>')
    X(f'{i}<FullTextSearchOnInputByString>'
      f'{get_enum_prop("FullTextSearchOnInputByString", "fullTextSearchOnInputByString", "DontUse")}'
      f'</FullTextSearchOnInputByString>')
    X(f'{i}<ChoiceDataGetModeOnInputByString>Directly</ChoiceDataGetModeOnInputByString>')
    X(f'{i}<CreateOnInput>{get_enum_prop("CreateOnInput", "createOnInput", "DontUse")}</CreateOnInput>')
    X(f'{i}<ChoiceHistoryOnInput>'
      f'{get_enum_prop("ChoiceHistoryOnInput", "choiceHistoryOnInput", "Auto")}</ChoiceHistoryOnInput>')
    for tag, key in (('DefaultObjectForm', 'defaultObjectForm'),
                     ('DefaultListForm', 'defaultListForm'),
                     ('DefaultChoiceForm', 'defaultChoiceForm'),
                     ('AuxiliaryObjectForm', 'auxiliaryObjectForm'),
                     ('AuxiliaryListForm', 'auxiliaryListForm'),
                     ('AuxiliaryChoiceForm', 'auxiliaryChoiceForm')):
        emit_form_ref(i, tag, defn.get(key))

    auto_order = 'false' if not get_dsl_bool(defn, ['autoOrderByCode'], True) else 'true'
    X(f'{i}<AutoOrderByCode>{auto_order}</AutoOrderByCode>')
    order_length = str(defn['orderLength']) if defn.get('orderLength') is not None else '9'
    X(f'{i}<OrderLength>{order_length}</OrderLength>')

    dl_fields = ([meta_dsl.expand_data_path(str(f)) for f in (defn.get('dataLockFields') or [])]
                 if test_def_key('dataLockFields') else [])
    emit_field_block(i, 'DataLockFields', dl_fields)
    X(f'{i}<DataLockControlMode>'
      f'{get_enum_prop("DataLockControlMode", "dataLockControlMode", "Managed")}</DataLockControlMode>')
    X(f'{i}<FullTextSearch>{get_enum_prop("FullTextSearch", "fullTextSearch", "Use")}</FullTextSearch>')
    X(f'{i}<DataHistory>{get_enum_prop("DataHistory", "dataHistory", "DontUse")}</DataHistory>')
    upd_dh = 'true' if get_bool_prop('updateDataHistoryImmediatelyAfterWrite', False) else 'false'
    X(f'{i}<UpdateDataHistoryImmediatelyAfterWrite>{upd_dh}</UpdateDataHistoryImmediatelyAfterWrite>')
    exec_dh = 'true' if get_bool_prop('executeAfterWriteDataHistoryVersionProcessing', False) else 'false'
    X(f'{i}<ExecuteAfterWriteDataHistoryVersionProcessing>{exec_dh}'
      f'</ExecuteAfterWriteDataHistoryVersionProcessing>')

    for tag, key in (('ObjectPresentation', 'objectPresentation'),
                     ('ExtendedObjectPresentation', 'extendedObjectPresentation'),
                     ('ListPresentation', 'listPresentation'),
                     ('ExtendedListPresentation', 'extendedListPresentation'),
                     ('Explanation', 'explanation')):
        emit_mltext(i, tag, defn.get(key))


def emit_accounting_register_properties(indent):
    i = indent
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    if defn.get('comment'):
        X(f'{i}<Comment>{meta_dsl.esc_xml_text(defn["comment"])}</Comment>')
    else:
        X(f'{i}<Comment/>')
    use_std_cmd = 'true' if get_bool_prop('useStandardCommands', True) else 'false'
    X(f'{i}<UseStandardCommands>{use_std_cmd}</UseStandardCommands>')
    incl_help = 'true' if get_bool_prop('includeHelpInContents', False) else 'false'
    X(f'{i}<IncludeHelpInContents>{incl_help}</IncludeHelpInContents>')

    emit_verbatim_ref(i, 'ChartOfAccounts', defn.get('chartOfAccounts'))

    correspondence = 'true' if get_dsl_bool(defn, ['correspondence'], False) else 'false'
    X(f'{i}<Correspondence>{correspondence}</Correspondence>')
    period_adj_len = str(defn['periodAdjustmentLength']) if defn.get('periodAdjustmentLength') is not None else '0'
    X(f'{i}<PeriodAdjustmentLength>{period_adj_len}</PeriodAdjustmentLength>')

    emit_form_ref(i, 'DefaultListForm', defn.get('defaultListForm'))
    emit_form_ref(i, 'AuxiliaryListForm', defn.get('auxiliaryListForm'))

    emit_standard_attributes(i, 'AccountingRegister')

    X(f'{i}<DataLockControlMode>'
      f'{get_enum_prop("DataLockControlMode", "dataLockControlMode", "Managed")}</DataLockControlMode>')
    enable_totals_splitting = 'false' if not get_dsl_bool(defn, ['enableTotalsSplitting'], True) else 'true'
    X(f'{i}<EnableTotalsSplitting>{enable_totals_splitting}</EnableTotalsSplitting>')
    X(f'{i}<FullTextSearch>{get_enum_prop("FullTextSearch", "fullTextSearch", "Use")}</FullTextSearch>')

    for tag, key in (('ListPresentation', 'listPresentation'),
                     ('ExtendedListPresentation', 'extendedListPresentation'),
                     ('Explanation', 'explanation')):
        emit_mltext(i, tag, defn.get(key))


# Standard tabular sections of a chart of calculation types — the wrapper shape
# is fixed by the platform; only the section name and synonym differ.
CALC_TYPES_STD_TABULAR = (
    ('LeadingCalculationTypes', 'Ведущие виды расчета'),
    ('DisplacingCalculationTypes', 'Вытесняющие виды расчета'),
    ('BaseCalculationTypes', 'Базовые виды расчета'),
)


def emit_calc_types_std_tabular(i):
    X(f'{i}<StandardTabularSections>')
    for name, syn in CALC_TYPES_STD_TABULAR:
        X(f'{i}\t<xr:StandardTabularSection name="{name}">')
        X(f'{i}\t\t<xr:Synonym>')
        X(f'{i}\t\t\t<v8:item>')
        X(f'{i}\t\t\t\t<v8:lang/>')
        X(f'{i}\t\t\t\t<v8:content>{meta_dsl.esc_xml_text(syn)}</v8:content>')
        X(f'{i}\t\t\t</v8:item>')
        X(f'{i}\t\t</xr:Synonym>')
        X(f'{i}\t\t<xr:Comment/>')
        X(f'{i}\t\t<xr:ToolTip/>')
        X(f'{i}\t\t<xr:FillChecking>DontCheck</xr:FillChecking>')
        X(f'{i}\t\t<xr:StandardAttributes>')
        for st_attr in ('Predefined', 'CalculationType', 'LineNumber'):
            st_ov = {'FillChecking': 'ShowError'} if st_attr == 'CalculationType' else None
            emit_standard_attribute(f'{i}\t\t\t', st_attr, st_ov)
        X(f'{i}\t\t</xr:StandardAttributes>')
        X(f'{i}\t</xr:StandardTabularSection>')
    X(f'{i}</StandardTabularSections>')


def emit_chart_of_calculation_types_properties(indent):
    i = indent
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    if defn.get('comment'):
        X(f'{i}<Comment>{meta_dsl.esc_xml_text(defn["comment"])}</Comment>')
    else:
        X(f'{i}<Comment/>')
    use_std_cmd = 'true' if get_bool_prop('useStandardCommands', True) else 'false'
    X(f'{i}<UseStandardCommands>{use_std_cmd}</UseStandardCommands>')

    code_length = str(defn['codeLength']) if defn.get('codeLength') is not None else '5'
    description_length = str(defn['descriptionLength']) if defn.get('descriptionLength') is not None else '100'
    X(f'{i}<CodeLength>{code_length}</CodeLength>')
    X(f'{i}<DescriptionLength>{description_length}</DescriptionLength>')
    X(f'{i}<CodeType>{get_enum_prop("CodeType", "codeType", "String")}</CodeType>')
    X(f'{i}<CodeAllowedLength>'
      f'{get_enum_prop("CodeAllowedLength", "codeAllowedLength", "Variable")}</CodeAllowedLength>')
    X(f'{i}<DefaultPresentation>'
      f'{get_enum_prop("DefaultPresentation", "defaultPresentation", "AsDescription")}</DefaultPresentation>')
    X(f'{i}<EditType>{get_enum_prop("EditType", "editType", "InDialog")}</EditType>')
    quick_choice = 'true' if get_dsl_bool(defn, ['quickChoice'], False) else 'false'
    X(f'{i}<QuickChoice>{quick_choice}</QuickChoice>')
    X(f'{i}<ChoiceMode>{get_enum_prop("ChoiceMode", "choiceMode", "BothWays")}</ChoiceMode>')

    if test_def_key('inputByString'):
        ib_fields = [meta_dsl.expand_data_path(str(f)) for f in (defn.get('inputByString') or [])]
    else:
        ib_fields = []
        if int(description_length) > 0:
            ib_fields.append(f'ChartOfCalculationTypes.{obj_name}.StandardAttribute.Description')
        if int(code_length) > 0:
            ib_fields.append(f'ChartOfCalculationTypes.{obj_name}.StandardAttribute.Code')
    emit_field_block(i, 'InputByString', ib_fields)
    X(f'{i}<SearchStringModeOnInputByString>'
      f'{get_enum_prop("SearchStringModeOnInputByString", "searchStringModeOnInputByString", "Begin")}'
      f'</SearchStringModeOnInputByString>')
    X(f'{i}<FullTextSearchOnInputByString>'
      f'{get_enum_prop("FullTextSearchOnInputByString", "fullTextSearchOnInputByString", "DontUse")}'
      f'</FullTextSearchOnInputByString>')
    X(f'{i}<ChoiceDataGetModeOnInputByString>Directly</ChoiceDataGetModeOnInputByString>')
    X(f'{i}<CreateOnInput>{get_enum_prop("CreateOnInput", "createOnInput", "DontUse")}</CreateOnInput>')
    X(f'{i}<ChoiceHistoryOnInput>'
      f'{get_enum_prop("ChoiceHistoryOnInput", "choiceHistoryOnInput", "Auto")}</ChoiceHistoryOnInput>')
    for tag, key in (('DefaultObjectForm', 'defaultObjectForm'),
                     ('DefaultListForm', 'defaultListForm'),
                     ('DefaultChoiceForm', 'defaultChoiceForm'),
                     ('AuxiliaryObjectForm', 'auxiliaryObjectForm'),
                     ('AuxiliaryListForm', 'auxiliaryListForm'),
                     ('AuxiliaryChoiceForm', 'auxiliaryChoiceForm')):
        emit_form_ref(i, tag, defn.get(key))
    emit_based_on(i, defn.get('basedOn'))

    X(f'{i}<DependenceOnCalculationTypes>'
      f'{get_enum_prop("DependenceOnCalculationTypes", "dependenceOnCalculationTypes", "DontUse")}'
      f'</DependenceOnCalculationTypes>')
    # BaseCalculationTypes — references to charts of calculation types
    # (ПланВидовРасчета.X is accepted).
    base_types = [resolve_type_prefix_syn(str(b)) for b in (defn.get('baseCalculationTypes') or [])]
    emit_md_ref_list(i, 'BaseCalculationTypes', base_types)
    action_period_use = 'true' if get_dsl_bool(defn, ['actionPeriodUse'], False) else 'false'
    X(f'{i}<ActionPeriodUse>{action_period_use}</ActionPeriodUse>')

    emit_standard_attributes(i, 'ChartOfCalculationTypes')
    emit_characteristics(i, defn.get('characteristics'))
    emit_calc_types_std_tabular(i)

    X(f'{i}<PredefinedDataUpdate>'
      f'{get_enum_prop("PredefinedDataUpdate", "predefinedDataUpdate", "Auto")}</PredefinedDataUpdate>')
    incl_help = 'true' if get_bool_prop('includeHelpInContents', False) else 'false'
    X(f'{i}<IncludeHelpInContents>{incl_help}</IncludeHelpInContents>')
    dl_fields = ([meta_dsl.expand_data_path(str(f)) for f in (defn.get('dataLockFields') or [])]
                 if test_def_key('dataLockFields') else [])
    emit_field_block(i, 'DataLockFields', dl_fields)
    X(f'{i}<DataLockControlMode>'
      f'{get_enum_prop("DataLockControlMode", "dataLockControlMode", "Managed")}</DataLockControlMode>')
    X(f'{i}<FullTextSearch>{get_enum_prop("FullTextSearch", "fullTextSearch", "Use")}</FullTextSearch>')

    for tag, key in (('ObjectPresentation', 'objectPresentation'),
                     ('ExtendedObjectPresentation', 'extendedObjectPresentation'),
                     ('ListPresentation', 'listPresentation'),
                     ('ExtendedListPresentation', 'extendedListPresentation'),
                     ('Explanation', 'explanation')):
        emit_mltext(i, tag, defn.get(key))
    X(f'{i}<DataHistory>{get_enum_prop("DataHistory", "dataHistory", "DontUse")}</DataHistory>')
    upd_dh = 'true' if get_bool_prop('updateDataHistoryImmediatelyAfterWrite', False) else 'false'
    X(f'{i}<UpdateDataHistoryImmediatelyAfterWrite>{upd_dh}</UpdateDataHistoryImmediatelyAfterWrite>')
    exec_dh = 'true' if get_bool_prop('executeAfterWriteDataHistoryVersionProcessing', False) else 'false'
    X(f'{i}<ExecuteAfterWriteDataHistoryVersionProcessing>{exec_dh}'
      f'</ExecuteAfterWriteDataHistoryVersionProcessing>')


def emit_calculation_register_properties(indent):
    i = indent
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    if defn.get('comment'):
        X(f'{i}<Comment>{meta_dsl.esc_xml_text(defn["comment"])}</Comment>')
    else:
        X(f'{i}<Comment/>')
    use_std_cmd = 'true' if get_bool_prop('useStandardCommands', True) else 'false'
    X(f'{i}<UseStandardCommands>{use_std_cmd}</UseStandardCommands>')
    emit_form_ref(i, 'DefaultListForm', defn.get('defaultListForm'))
    emit_form_ref(i, 'AuxiliaryListForm', defn.get('auxiliaryListForm'))

    X(f'{i}<Periodicity>'
      f'{get_enum_prop("InformationRegisterPeriodicity", "periodicity", "Month")}</Periodicity>')
    action_period = 'true' if get_dsl_bool(defn, ['actionPeriod'], False) else 'false'
    X(f'{i}<ActionPeriod>{action_period}</ActionPeriod>')
    base_period = 'true' if get_dsl_bool(defn, ['basePeriod'], False) else 'false'
    X(f'{i}<BasePeriod>{base_period}</BasePeriod>')

    emit_verbatim_ref(i, 'Schedule', defn.get('schedule'))
    emit_verbatim_ref(i, 'ScheduleValue', defn.get('scheduleValue'))
    emit_verbatim_ref(i, 'ScheduleDate', defn.get('scheduleDate'))
    emit_verbatim_ref(i, 'ChartOfCalculationTypes', defn.get('chartOfCalculationTypes'))

    incl_help = 'true' if get_bool_prop('includeHelpInContents', False) else 'false'
    X(f'{i}<IncludeHelpInContents>{incl_help}</IncludeHelpInContents>')

    emit_standard_attributes(i, 'CalculationRegister')

    X(f'{i}<DataLockControlMode>'
      f'{get_enum_prop("DataLockControlMode", "dataLockControlMode", "Managed")}</DataLockControlMode>')
    X(f'{i}<FullTextSearch>{get_enum_prop("FullTextSearch", "fullTextSearch", "Use")}</FullTextSearch>')

    for tag, key in (('ListPresentation', 'listPresentation'),
                     ('ExtendedListPresentation', 'extendedListPresentation'),
                     ('Explanation', 'explanation')):
        emit_mltext(i, tag, defn.get(key))


def emit_business_process_properties(indent):
    i = indent
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    if defn.get('comment'):
        X(f'{i}<Comment>{meta_dsl.esc_xml_text(defn["comment"])}</Comment>')
    else:
        X(f'{i}<Comment/>')
    use_std_cmd = 'true' if get_bool_prop('useStandardCommands', True) else 'false'
    X(f'{i}<UseStandardCommands>{use_std_cmd}</UseStandardCommands>')
    X(f'{i}<EditType>{get_enum_prop("EditType", "editType", "InDialog")}</EditType>')

    if test_def_key('inputByString'):
        ib_fields = [meta_dsl.expand_data_path(str(f)) for f in (defn.get('inputByString') or [])]
    else:
        bp_len = 11 if defn.get('numberLength') is None else int(str(defn['numberLength']))
        ib_fields = [f'BusinessProcess.{obj_name}.StandardAttribute.Number'] if bp_len > 0 else []
    emit_field_block(i, 'InputByString', ib_fields)
    X(f'{i}<CreateOnInput>{get_enum_prop("CreateOnInput", "createOnInput", "DontUse")}</CreateOnInput>')
    X(f'{i}<SearchStringModeOnInputByString>'
      f'{get_enum_prop("SearchStringModeOnInputByString", "searchStringModeOnInputByString", "Begin")}'
      f'</SearchStringModeOnInputByString>')
    X(f'{i}<ChoiceDataGetModeOnInputByString>Directly</ChoiceDataGetModeOnInputByString>')
    X(f'{i}<FullTextSearchOnInputByString>'
      f'{get_enum_prop("FullTextSearchOnInputByString", "fullTextSearchOnInputByString", "DontUse")}'
      f'</FullTextSearchOnInputByString>')
    for tag, key in (('DefaultObjectForm', 'defaultObjectForm'),
                     ('DefaultListForm', 'defaultListForm'),
                     ('DefaultChoiceForm', 'defaultChoiceForm'),
                     ('AuxiliaryObjectForm', 'auxiliaryObjectForm'),
                     ('AuxiliaryListForm', 'auxiliaryListForm'),
                     ('AuxiliaryChoiceForm', 'auxiliaryChoiceForm')):
        emit_form_ref(i, tag, defn.get(key))
    X(f'{i}<ChoiceHistoryOnInput>'
      f'{get_enum_prop("ChoiceHistoryOnInput", "choiceHistoryOnInput", "Auto")}</ChoiceHistoryOnInput>')

    number_length = str(defn['numberLength']) if defn.get('numberLength') is not None else '11'
    check_unique = 'false' if not get_dsl_bool(defn, ['checkUnique'], True) else 'true'
    X(f'{i}<NumberType>{get_enum_prop("NumberType", "numberType", "String")}</NumberType>')
    X(f'{i}<NumberLength>{number_length}</NumberLength>')
    X(f'{i}<NumberAllowedLength>'
      f'{get_enum_prop("NumberAllowedLength", "numberAllowedLength", "Variable")}</NumberAllowedLength>')
    X(f'{i}<CheckUnique>{check_unique}</CheckUnique>')

    emit_standard_attributes(i, 'BusinessProcess')
    emit_characteristics(i, defn.get('characteristics'))

    autonumbering = 'false' if not get_dsl_bool(defn, ['autonumbering'], True) else 'true'
    X(f'{i}<Autonumbering>{autonumbering}</Autonumbering>')
    emit_based_on(i, defn.get('basedOn'))
    X(f'{i}<NumberPeriodicity>'
      f'{get_enum_prop("NumberPeriodicity", "numberPeriodicity", "Nonperiodical")}</NumberPeriodicity>')

    emit_verbatim_ref(i, 'Task', defn.get('task'))
    create_task_priv = 'true' if get_bool_prop('createTaskInPrivilegedMode', True) else 'false'
    X(f'{i}<CreateTaskInPrivilegedMode>{create_task_priv}</CreateTaskInPrivilegedMode>')

    dl_fields = ([meta_dsl.expand_data_path(str(f)) for f in (defn.get('dataLockFields') or [])]
                 if test_def_key('dataLockFields') else [])
    emit_field_block(i, 'DataLockFields', dl_fields)
    X(f'{i}<DataLockControlMode>'
      f'{get_enum_prop("DataLockControlMode", "dataLockControlMode", "Managed")}</DataLockControlMode>')
    incl_help = 'true' if get_bool_prop('includeHelpInContents', False) else 'false'
    X(f'{i}<IncludeHelpInContents>{incl_help}</IncludeHelpInContents>')
    X(f'{i}<FullTextSearch>{get_enum_prop("FullTextSearch", "fullTextSearch", "Use")}</FullTextSearch>')

    for tag, key in (('ObjectPresentation', 'objectPresentation'),
                     ('ExtendedObjectPresentation', 'extendedObjectPresentation'),
                     ('ListPresentation', 'listPresentation'),
                     ('ExtendedListPresentation', 'extendedListPresentation'),
                     ('Explanation', 'explanation')):
        emit_mltext(i, tag, defn.get(key))
    X(f'{i}<DataHistory>{get_enum_prop("DataHistory", "dataHistory", "DontUse")}</DataHistory>')
    upd_dh = 'true' if get_bool_prop('updateDataHistoryImmediatelyAfterWrite', False) else 'false'
    X(f'{i}<UpdateDataHistoryImmediatelyAfterWrite>{upd_dh}</UpdateDataHistoryImmediatelyAfterWrite>')
    exec_dh = 'true' if get_bool_prop('executeAfterWriteDataHistoryVersionProcessing', False) else 'false'
    X(f'{i}<ExecuteAfterWriteDataHistoryVersionProcessing>{exec_dh}'
      f'</ExecuteAfterWriteDataHistoryVersionProcessing>')


def emit_task_properties(indent):
    i = indent
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    if defn.get('comment'):
        X(f'{i}<Comment>{meta_dsl.esc_xml_text(defn["comment"])}</Comment>')
    else:
        X(f'{i}<Comment/>')
    use_std_cmd = 'true' if get_bool_prop('useStandardCommands', True) else 'false'
    X(f'{i}<UseStandardCommands>{use_std_cmd}</UseStandardCommands>')

    number_length = str(defn['numberLength']) if defn.get('numberLength') is not None else '14'
    check_unique = 'false' if not get_dsl_bool(defn, ['checkUnique'], True) else 'true'
    autonumbering = 'false' if not get_dsl_bool(defn, ['autonumbering'], True) else 'true'
    task_number_auto_prefix = str(defn['taskNumberAutoPrefix']) if defn.get('taskNumberAutoPrefix') else 'BusinessProcessNumber'
    description_length = str(defn['descriptionLength']) if defn.get('descriptionLength') is not None else '150'
    X(f'{i}<NumberType>{get_enum_prop("NumberType", "numberType", "String")}</NumberType>')
    X(f'{i}<NumberLength>{number_length}</NumberLength>')
    X(f'{i}<NumberAllowedLength>'
      f'{get_enum_prop("NumberAllowedLength", "numberAllowedLength", "Variable")}</NumberAllowedLength>')
    X(f'{i}<CheckUnique>{check_unique}</CheckUnique>')
    X(f'{i}<Autonumbering>{autonumbering}</Autonumbering>')
    X(f'{i}<TaskNumberAutoPrefix>{task_number_auto_prefix}</TaskNumberAutoPrefix>')
    X(f'{i}<DescriptionLength>{description_length}</DescriptionLength>')
    emit_verbatim_ref(i, 'Addressing', defn.get('addressing'))
    emit_verbatim_ref(i, 'MainAddressingAttribute', defn.get('mainAddressingAttribute'))
    emit_verbatim_ref(i, 'CurrentPerformer', defn.get('currentPerformer'))
    emit_based_on(i, defn.get('basedOn'))
    emit_standard_attributes(i, 'Task')
    emit_characteristics(i, defn.get('characteristics'))
    X(f'{i}<DefaultPresentation>'
      f'{get_enum_prop("DefaultPresentation", "defaultPresentation", "AsDescription")}</DefaultPresentation>')
    X(f'{i}<EditType>{get_enum_prop("EditType", "editType", "InDialog")}</EditType>')

    if test_def_key('inputByString'):
        ib_fields = [meta_dsl.expand_data_path(str(f)) for f in (defn.get('inputByString') or [])]
    else:
        ib_fields = [f'Task.{obj_name}.StandardAttribute.Number']
    emit_field_block(i, 'InputByString', ib_fields)
    X(f'{i}<SearchStringModeOnInputByString>'
      f'{get_enum_prop("SearchStringModeOnInputByString", "searchStringModeOnInputByString", "Begin")}'
      f'</SearchStringModeOnInputByString>')
    X(f'{i}<FullTextSearchOnInputByString>'
      f'{get_enum_prop("FullTextSearchOnInputByString", "fullTextSearchOnInputByString", "DontUse")}'
      f'</FullTextSearchOnInputByString>')
    X(f'{i}<ChoiceDataGetModeOnInputByString>Directly</ChoiceDataGetModeOnInputByString>')
    X(f'{i}<CreateOnInput>{get_enum_prop("CreateOnInput", "createOnInput", "DontUse")}</CreateOnInput>')
    for tag, key in (('DefaultObjectForm', 'defaultObjectForm'),
                     ('DefaultListForm', 'defaultListForm'),
                     ('DefaultChoiceForm', 'defaultChoiceForm'),
                     ('AuxiliaryObjectForm', 'auxiliaryObjectForm'),
                     ('AuxiliaryListForm', 'auxiliaryListForm'),
                     ('AuxiliaryChoiceForm', 'auxiliaryChoiceForm')):
        emit_form_ref(i, tag, defn.get(key))
    X(f'{i}<ChoiceHistoryOnInput>'
      f'{get_enum_prop("ChoiceHistoryOnInput", "choiceHistoryOnInput", "Auto")}</ChoiceHistoryOnInput>')
    incl_help = 'true' if get_bool_prop('includeHelpInContents', False) else 'false'
    X(f'{i}<IncludeHelpInContents>{incl_help}</IncludeHelpInContents>')
    dl_fields = ([meta_dsl.expand_data_path(str(f)) for f in (defn.get('dataLockFields') or [])]
                 if test_def_key('dataLockFields') else [])
    emit_field_block(i, 'DataLockFields', dl_fields)
    X(f'{i}<DataLockControlMode>'
      f'{get_enum_prop("DataLockControlMode", "dataLockControlMode", "Managed")}</DataLockControlMode>')
    X(f'{i}<FullTextSearch>{get_enum_prop("FullTextSearch", "fullTextSearch", "Use")}</FullTextSearch>')
    for tag, key in (('ObjectPresentation', 'objectPresentation'),
                     ('ExtendedObjectPresentation', 'extendedObjectPresentation'),
                     ('ListPresentation', 'listPresentation'),
                     ('ExtendedListPresentation', 'extendedListPresentation'),
                     ('Explanation', 'explanation')):
        emit_mltext(i, tag, defn.get(key))
    X(f'{i}<DataHistory>{get_enum_prop("DataHistory", "dataHistory", "DontUse")}</DataHistory>')
    upd_dh = 'true' if get_bool_prop('updateDataHistoryImmediatelyAfterWrite', False) else 'false'
    X(f'{i}<UpdateDataHistoryImmediatelyAfterWrite>{upd_dh}</UpdateDataHistoryImmediatelyAfterWrite>')
    exec_dh = 'true' if get_bool_prop('executeAfterWriteDataHistoryVersionProcessing', False) else 'false'
    X(f'{i}<ExecuteAfterWriteDataHistoryVersionProcessing>{exec_dh}'
      f'</ExecuteAfterWriteDataHistoryVersionProcessing>')


def emit_http_service_properties(indent):
    i = indent
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    X(f'{i}<Comment/>')
    root_url = str(defn['rootURL']) if defn.get('rootURL') else obj_name.lower()
    X(f'{i}<RootURL>{esc_xml(root_url)}</RootURL>')
    reuse_sessions = get_enum_prop('ReuseSessions', 'reuseSessions', 'DontUse')
    X(f'{i}<ReuseSessions>{reuse_sessions}</ReuseSessions>')
    session_max_age = str(defn['sessionMaxAge']) if defn.get('sessionMaxAge') is not None else '20'
    X(f'{i}<SessionMaxAge>{session_max_age}</SessionMaxAge>')

def emit_web_service_properties(indent):
    i = indent
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    X(f'{i}<Comment/>')
    namespace = str(defn['namespace']) if defn.get('namespace') else ''
    X(f'{i}<Namespace>{esc_xml(namespace)}</Namespace>')
    xdto_packages = str(defn['xdtoPackages']) if defn.get('xdtoPackages') else ''
    if xdto_packages:
        X(f'{i}<XDTOPackages>{xdto_packages}</XDTOPackages>')
    else:
        X(f'{i}<XDTOPackages/>')
    reuse_sessions = get_enum_prop('ReuseSessions', 'reuseSessions', 'DontUse')
    X(f'{i}<ReuseSessions>{reuse_sessions}</ReuseSessions>')
    session_max_age = str(defn['sessionMaxAge']) if defn.get('sessionMaxAge') is not None else '20'
    X(f'{i}<SessionMaxAge>{session_max_age}</SessionMaxAge>')


# --- 13g. ChildObjects emitters for new types ---

def emit_column(indent, col_def):
    uid = new_uuid()
    name = ''
    col_synonym = ''
    indexing = 'DontIndex'
    references = []
    if isinstance(col_def, str):
        name = col_def
        col_synonym = split_camel_case(name)
    else:
        name = str(col_def.get('name', ''))
        col_synonym = str(col_def['synonym']) if col_def.get('synonym') else split_camel_case(name)
        if col_def.get('indexing'):
            indexing = str(col_def['indexing'])
        if col_def.get('references'):
            references = list(col_def['references'])
    X(f'{indent}<Column uuid="{uid}">')
    X(f'{indent}\t<Properties>')
    X(f'{indent}\t\t<Name>{esc_xml(name)}</Name>')
    emit_mltext(f'{indent}\t\t', 'Synonym', col_synonym)
    X(f'{indent}\t\t<Comment/>')
    X(f'{indent}\t\t<Indexing>{indexing}</Indexing>')
    if references:
        X(f'{indent}\t\t<References>')
        for ref in references:
            X(f'{indent}\t\t\t<xr:Item xsi:type="xr:MDObjectRef">{ref}</xr:Item>')
        X(f'{indent}\t\t</References>')
    else:
        X(f'{indent}\t\t<References/>')
    X(f'{indent}\t</Properties>')
    X(f'{indent}</Column>')

def emit_accounting_flag(indent, flag_name):
    uid = new_uuid()
    flag_synonym = split_camel_case(flag_name)
    X(f'{indent}<AccountingFlag uuid="{uid}">')
    X(f'{indent}\t<Properties>')
    X(f'{indent}\t\t<Name>{esc_xml(flag_name)}</Name>')
    emit_mltext(f'{indent}\t\t', 'Synonym', flag_synonym)
    X(f'{indent}\t\t<Comment/>')
    X(f'{indent}\t\t<Type>')
    X(f'{indent}\t\t\t<v8:Type>xs:boolean</v8:Type>')
    X(f'{indent}\t\t</Type>')
    X(f'{indent}\t\t<PasswordMode>false</PasswordMode>')
    X(f'{indent}\t\t<Format/>')
    X(f'{indent}\t\t<EditFormat/>')
    X(f'{indent}\t\t<ToolTip/>')
    X(f'{indent}\t\t<MarkNegatives>false</MarkNegatives>')
    X(f'{indent}\t\t<Mask/>')
    X(f'{indent}\t\t<MultiLine>false</MultiLine>')
    X(f'{indent}\t\t<ExtendedEdit>false</ExtendedEdit>')
    X(f'{indent}\t\t<MinValue xsi:nil="true"/>')
    X(f'{indent}\t\t<MaxValue xsi:nil="true"/>')
    X(f'{indent}\t\t<FillChecking>DontCheck</FillChecking>')
    X(f'{indent}\t\t<ChoiceParameterLinks/>')
    X(f'{indent}\t\t<ChoiceParameters/>')
    X(f'{indent}\t\t<QuickChoice>Auto</QuickChoice>')
    X(f'{indent}\t\t<ChoiceForm/>')
    X(f'{indent}\t\t<LinkByType/>')
    X(f'{indent}\t\t<ChoiceHistoryOnInput>Auto</ChoiceHistoryOnInput>')
    X(f'{indent}\t</Properties>')
    X(f'{indent}</AccountingFlag>')

def emit_ext_dimension_accounting_flag(indent, flag_name):
    uid = new_uuid()
    flag_synonym = split_camel_case(flag_name)
    X(f'{indent}<ExtDimensionAccountingFlag uuid="{uid}">')
    X(f'{indent}\t<Properties>')
    X(f'{indent}\t\t<Name>{esc_xml(flag_name)}</Name>')
    emit_mltext(f'{indent}\t\t', 'Synonym', flag_synonym)
    X(f'{indent}\t\t<Comment/>')
    X(f'{indent}\t\t<Type>')
    X(f'{indent}\t\t\t<v8:Type>xs:boolean</v8:Type>')
    X(f'{indent}\t\t</Type>')
    X(f'{indent}\t\t<PasswordMode>false</PasswordMode>')
    X(f'{indent}\t\t<Format/>')
    X(f'{indent}\t\t<EditFormat/>')
    X(f'{indent}\t\t<ToolTip/>')
    X(f'{indent}\t\t<MarkNegatives>false</MarkNegatives>')
    X(f'{indent}\t\t<Mask/>')
    X(f'{indent}\t\t<MultiLine>false</MultiLine>')
    X(f'{indent}\t\t<ExtendedEdit>false</ExtendedEdit>')
    X(f'{indent}\t\t<MinValue xsi:nil="true"/>')
    X(f'{indent}\t\t<MaxValue xsi:nil="true"/>')
    X(f'{indent}\t\t<FillChecking>DontCheck</FillChecking>')
    X(f'{indent}\t\t<ChoiceParameterLinks/>')
    X(f'{indent}\t\t<ChoiceParameters/>')
    X(f'{indent}\t\t<QuickChoice>Auto</QuickChoice>')
    X(f'{indent}\t\t<ChoiceForm/>')
    X(f'{indent}\t\t<LinkByType/>')
    X(f'{indent}\t\t<ChoiceHistoryOnInput>Auto</ChoiceHistoryOnInput>')
    X(f'{indent}\t</Properties>')
    X(f'{indent}</ExtDimensionAccountingFlag>')

def emit_url_template(indent, tmpl_name, tmpl_def):
    uid = new_uuid()
    tmpl_synonym = split_camel_case(tmpl_name)
    template = ''
    methods = {}
    if isinstance(tmpl_def, str):
        template = tmpl_def
    else:
        template = str(tmpl_def['template']) if tmpl_def.get('template') else f'/{tmpl_name.lower()}'
        if tmpl_def.get('methods'):
            for k, v in tmpl_def['methods'].items():
                methods[k] = str(v)
    X(f'{indent}<URLTemplate uuid="{uid}">')
    X(f'{indent}\t<Properties>')
    X(f'{indent}\t\t<Name>{esc_xml(tmpl_name)}</Name>')
    emit_mltext(f'{indent}\t\t', 'Synonym', tmpl_synonym)
    X(f'{indent}\t\t<Template>{esc_xml(template)}</Template>')
    X(f'{indent}\t</Properties>')
    if methods:
        X(f'{indent}\t<ChildObjects>')
        for method_name, http_method in sorted(methods.items()):
            method_uuid = new_uuid()
            method_synonym = split_camel_case(method_name)
            handler = f'{tmpl_name}{method_name}'
            X(f'{indent}\t\t<Method uuid="{method_uuid}">')
            X(f'{indent}\t\t\t<Properties>')
            X(f'{indent}\t\t\t\t<Name>{esc_xml(method_name)}</Name>')
            emit_mltext(f'{indent}\t\t\t\t', 'Synonym', method_synonym)
            X(f'{indent}\t\t\t\t<HTTPMethod>{http_method}</HTTPMethod>')
            X(f'{indent}\t\t\t\t<Handler>{esc_xml(handler)}</Handler>')
            X(f'{indent}\t\t\t</Properties>')
            X(f'{indent}\t\t</Method>')
        X(f'{indent}\t</ChildObjects>')
    else:
        X(f'{indent}\t<ChildObjects/>')
    X(f'{indent}</URLTemplate>')

def emit_xdto_type(indent, tag, value):
    """An XDTO type: a qualified {uri}local name keeps its own namespace, otherwise
    the value goes as text."""
    m = re.match(r'^\{([^}]+)\}(.+)$', str(value or ''))
    if m:
        X(f'{indent}<{tag} xmlns:d1p1="{esc_xml(m.group(1))}">d1p1:{esc_xml(m.group(2))}</{tag}>')
    else:
        X(f'{indent}<{tag}>{meta_dsl.esc_xml_text(str(value or ""))}</{tag}>')


def emit_operation(indent, op_name, op_def):
    uid = new_uuid()
    op_synonym = split_camel_case(op_name)
    return_type = 'xs:string'
    nillable = 'false'
    transactioned = 'false'
    handler = op_name
    op_comment = ''
    # DataLockControlMode is Managed on all 192 corpus operations.
    data_lock = 'Managed'
    params = {}
    if isinstance(op_def, str):
        return_type = op_def
    else:
        if op_def.get('returnType'):
            return_type = str(op_def['returnType'])
        if get_dsl_bool(op_def, ['nillable'], False):
            nillable = 'true'
        if get_dsl_bool(op_def, ['transactioned'], False):
            transactioned = 'true'
        if op_def.get('handler'):
            handler = str(op_def['handler'])
        if op_def.get('procedureName'):
            handler = str(op_def['procedureName'])
        if op_def.get('synonym') is not None:
            op_synonym = op_def['synonym']
        if op_def.get('comment'):
            op_comment = str(op_def['comment'])
        if op_def.get('dataLockControlMode'):
            data_lock = str(op_def['dataLockControlMode'])
        if op_def.get('parameters'):
            # Parameter order follows the DSL (which is the source XML order).
            for k, v in op_def['parameters'].items():
                params[k] = v
    X(f'{indent}<Operation uuid="{uid}">')
    X(f'{indent}\t<Properties>')
    X(f'{indent}\t\t<Name>{esc_xml(op_name)}</Name>')
    emit_mltext(f'{indent}\t\t', 'Synonym', op_synonym)
    if op_comment:
        X(f'{indent}\t\t<Comment>{meta_dsl.esc_xml_text(op_comment)}</Comment>')
    else:
        X(f'{indent}\t\t<Comment/>')
    emit_xdto_type(f'{indent}\t\t', 'XDTOReturningValueType', return_type)
    X(f'{indent}\t\t<Nillable>{nillable}</Nillable>')
    X(f'{indent}\t\t<Transactioned>{transactioned}</Transactioned>')
    X(f'{indent}\t\t<ProcedureName>{esc_xml(handler)}</ProcedureName>')
    X(f'{indent}\t\t<DataLockControlMode>{data_lock}</DataLockControlMode>')
    X(f'{indent}\t</Properties>')
    if params:
        X(f'{indent}\t<ChildObjects>')
        for param_name, param_def in params.items():
            param_uuid = new_uuid()
            param_synonym = split_camel_case(param_name)
            param_type = 'xs:string'
            param_nillable = 'true'
            param_dir = 'In'
            param_comment = ''
            if isinstance(param_def, str):
                param_type = param_def
            else:
                if param_def.get('type'):
                    param_type = str(param_def['type'])
                if not get_dsl_bool(param_def, ['nillable'], True):
                    param_nillable = 'false'
                if param_def.get('direction'):
                    param_dir = normalize_enum_value('TransferDirection', str(param_def['direction']))
                if param_def.get('synonym') is not None:
                    param_synonym = param_def['synonym']
                if param_def.get('comment'):
                    param_comment = str(param_def['comment'])
            X(f'{indent}\t\t<Parameter uuid="{param_uuid}">')
            X(f'{indent}\t\t\t<Properties>')
            X(f'{indent}\t\t\t\t<Name>{esc_xml(param_name)}</Name>')
            emit_mltext(f'{indent}\t\t\t\t', 'Synonym', param_synonym)
            if param_comment:
                X(f'{indent}\t\t\t\t<Comment>{meta_dsl.esc_xml_text(param_comment)}</Comment>')
            else:
                X(f'{indent}\t\t\t\t<Comment/>')
            emit_xdto_type(f'{indent}\t\t\t\t', 'XDTOValueType', param_type)
            X(f'{indent}\t\t\t\t<Nillable>{param_nillable}</Nillable>')
            X(f'{indent}\t\t\t\t<TransferDirection>{param_dir}</TransferDirection>')
            X(f'{indent}\t\t\t</Properties>')
            X(f'{indent}\t\t</Parameter>')
        X(f'{indent}\t</ChildObjects>')
    else:
        X(f'{indent}\t<ChildObjects/>')
    X(f'{indent}</Operation>')


def emit_addressing_attribute(indent, addr_def):
    uid = new_uuid()
    name = ''
    attr_synonym = ''
    type_str = ''
    addressing_dimension = ''
    indexing = 'Index'
    parsed = parse_attribute_shorthand(addr_def)
    name = parsed['name']
    attr_synonym = parsed['synonym']
    type_str = parsed['type']
    if not isinstance(addr_def, str):
        if addr_def.get('addressingDimension'):
            addressing_dimension = str(addr_def['addressingDimension'])
        if addr_def.get('indexing'):
            indexing = str(addr_def['indexing'])
    X(f'{indent}<AddressingAttribute uuid="{uid}">')
    X(f'{indent}\t<Properties>')
    X(f'{indent}\t\t<Name>{esc_xml(name)}</Name>')
    emit_mltext(f'{indent}\t\t', 'Synonym', attr_synonym)
    X(f'{indent}\t\t<Comment/>')
    if type_str:
        emit_value_type(f'{indent}\t\t', type_str)
    else:
        X(f'{indent}\t\t<Type>')
        X(f'{indent}\t\t\t<v8:Type>xs:string</v8:Type>')
        X(f'{indent}\t\t</Type>')
    if addressing_dimension:
        X(f'{indent}\t\t<AddressingDimension>{addressing_dimension}</AddressingDimension>')
    else:
        X(f'{indent}\t\t<AddressingDimension/>')
    X(f'{indent}\t\t<Indexing>{indexing}</Indexing>')
    X(f'{indent}\t\t<FullTextSearch>Use</FullTextSearch>')
    X(f'{indent}\t\t<DataHistory>Use</DataHistory>')
    X(f'{indent}\t</Properties>')
    X(f'{indent}</AddressingAttribute>')

def capture_lines(fn, *args):
    """Run an emitter and return the lines it appended, removing them from the shared
    builder — the same interception the .ps1 does by remembering the StringBuilder length."""
    start = len(lines)
    fn(*args)
    chunk = lines[start:]
    del lines[start:]
    return chunk


# ---------------------------------------------------------------------------
# 13h. External data sources: the source is one file, each of its tables is a
# separate file, functions live INSIDE the source file as full nodes.
# ---------------------------------------------------------------------------

def get_eds_tables(val):
    """Tables: name -> list of fields OR an object with properties and a
    fields/columns key. Normalized to {name: {props, fields}} — the shape mirrors
    tabularSections."""
    tables = {}
    if not val:
        return tables

    def entry(v):
        if isinstance(v, list):
            return {'props': None, 'fields': list(v)}
        props = v if isinstance(v, dict) else None
        if isinstance(v, dict):
            fields = v.get('fields')
            if fields is None:
                fields = v.get('columns') or []
            fields = list(fields)
        else:
            fields = []
        return {'props': props, 'fields': fields}

    if isinstance(val, list):
        for t in val:
            tables[str(t.get('name'))] = entry(t)
    else:
        for k, v in val.items():
            tables[k] = entry(v)
    return tables


def get_eds_field_ref(src_name, table_name, field_name):
    """A table field reference: a short name in the DSL, a full path in the XML."""
    if not field_name:
        return ''
    if str(field_name).startswith('ExternalDataSource.'):
        return str(field_name)
    return f'ExternalDataSource.{src_name}.Table.{table_name}.Field.{field_name}'


def emit_eds_field_ref_list(indent, tag, names, src_name, table_name):
    items = [n for n in (names or []) if n]
    if not items:
        X(f'{indent}<{tag}/>')
        return
    X(f'{indent}<{tag}>')
    for n in items:
        X(f'{indent}\t<xr:Field>{meta_dsl.esc_xml_text(get_eds_field_ref(src_name, table_name, n))}</xr:Field>')
    X(f'{indent}</{tag}>')


def emit_eds_field_ref_scalar(indent, tag, name, src_name, table_name):
    if not name:
        X(f'{indent}<{tag}/>')
        return
    X(f'{indent}<{tag}>{meta_dsl.esc_xml_text(get_eds_field_ref(src_name, table_name, name))}</{tag}>')


def emit_external_data_source_properties(indent):
    i = indent
    _head(i)
    X(f'{i}<DataLockControlMode>'
      f'{get_enum_prop("DataLockControlMode", "dataLockControlMode", "Automatic")}'
      f'</DataLockControlMode>')


def emit_eds_function(indent, fn_name, val):
    """A function of an external data source. Its parameters are not metadata
    objects: they are written in the expression as &1, &2."""
    expr = ''
    returns = ''
    return_value = True
    fn_synonym = None
    fn_comment = ''
    if isinstance(val, str):
        expr = val
    else:
        expr = str(val.get('expression') or val.get('expressionInDataSource') or '')
        returns = str(val.get('returns') or val.get('returnType') or '')
        if val.get('returnValue') is not None:
            return_value = get_dsl_bool(val, ['returnValue'], False)
        fn_synonym = val.get('synonym')
        fn_comment = str(val['comment']) if val.get('comment') else ''
    if not expr:
        print(f"Функция '{fn_name}' внешнего источника данных: не задано выражение "
              "(ключ expression).", file=sys.stderr)
        sys.exit(1)
    if fn_synonym is None:
        fn_synonym = split_camel_case(fn_name)
    type_lines = []
    if return_value:
        type_lines = capture_lines(emit_value_type, f'{indent}\t\t', returns or 'String')
    X(f'{indent}<Function uuid="{new_uuid()}">')
    X(f'{indent}\t<Properties>')
    X(f'{indent}\t\t<Name>{esc_xml(fn_name)}</Name>')
    emit_mltext(f'{indent}\t\t', 'Synonym', fn_synonym)
    if fn_comment:
        X(f'{indent}\t\t<Comment>{meta_dsl.esc_xml_text(fn_comment)}</Comment>')
    else:
        X(f'{indent}\t\t<Comment/>')
    X(f'{indent}\t\t<ReturnValue>{"true" if return_value else "false"}</ReturnValue>')
    if return_value and type_lines:
        lines.extend(type_lines)
    else:
        X(f'{indent}\t\t<Type/>')
    X(f'{indent}\t\t<ExpressionInDataSource>{meta_dsl.esc_xml_text(expr)}</ExpressionInDataSource>')
    X(f'{indent}\t</Properties>')
    X(f'{indent}</Function>')


def emit_eds_table_properties(indent, src_name, table_name, t, char_lines, form_lines):
    """Table properties: exactly 38 nodes in the platform's dump order."""
    i = indent
    t = t if isinstance(t, dict) else None
    tbl_synonym = t.get('synonym') if t and t.get('synonym') is not None else split_camel_case(table_name)
    X(f'{i}<Name>{esc_xml(table_name)}</Name>')
    emit_mltext(f'{i}', 'Synonym', tbl_synonym)
    if t and t.get('comment'):
        X(f'{i}<Comment>{meta_dsl.esc_xml_text(str(t["comment"]))}</Comment>')
    else:
        X(f'{i}<Comment/>')
    table_type = normalize_enum_value('TableType', str(t['tableType'])) if t and t.get('tableType') else 'Table'
    X(f'{i}<TableType>{table_type}</TableType>')
    # The source name defaults to the object name — so does the platform.
    if t and t.get('nameInDataSource'):
        nids = str(t['nameInDataSource'])
    elif table_type == 'Expression':
        nids = ''
    else:
        nids = table_name
    if nids:
        X(f'{i}<NameInDataSource>{meta_dsl.esc_xml_text(nids)}</NameInDataSource>')
    else:
        X(f'{i}<NameInDataSource/>')
    expr = str(t.get('expressionInDataSource') or t.get('expression') or '') if t else ''
    if expr:
        X(f'{i}<ExpressionInDataSource>{meta_dsl.esc_xml_text(expr)}</ExpressionInDataSource>')
    else:
        X(f'{i}<ExpressionInDataSource/>')
    data_type = normalize_enum_value('TableDataType', str(t['tableDataType'])) if t and t.get('tableDataType') else 'NonobjectData'
    X(f'{i}<TableDataType>{data_type}</TableDataType>')
    emit_eds_field_ref_list(i, 'KeyFields', t.get('keyFields') if t else None, src_name, table_name)
    emit_eds_field_ref_scalar(i, 'PresentationField', t.get('presentationField') if t else None, src_name, table_name)
    emit_eds_field_ref_scalar(i, 'ParentField', t.get('parentField') if t else None, src_name, table_name)
    # There is no separate "unfilled parent" flag: NULL vs a set value differ by the
    # shape of the value itself. IMPORTANT: the platform resets a set value to an empty
    # string when loading XML — checked on its own dump — so a table with a parent field
    # defaults to an empty string (as after a load), and without one — to nil.
    if t and t.get('parentField'):
        X(f'{i}<UnfilledParentValue xsi:type="xs:string"/>')
    else:
        X(f'{i}<UnfilledParentValue xsi:nil="true"/>')
    if char_lines:
        lines.extend(char_lines)
    else:
        X(f'{i}<Characteristics/>')
    X(f'{i}<UseStandardCommands>'
      f'{"false" if t and not get_dsl_bool(t, ["useStandardCommands"], True) else "true"}'
      f'</UseStandardCommands>')
    X(f'{i}<QuickChoice>{"true" if t and get_dsl_bool(t, ["quickChoice"], False) else "false"}</QuickChoice>')
    # Input by string: with no key it is derived from the presentation field (as the
    # platform does on load). An explicit list, even an empty one, is respected as is.
    ibs_given = bool(t is not None and 'inputByString' in t)
    if ibs_given:
        ibs = t.get('inputByString')
    elif t and t.get('presentationField'):
        ibs = [t['presentationField']]
    else:
        ibs = None
    emit_eds_field_ref_list(i, 'InputByString', ibs, src_name, table_name)
    X(f'{i}<CreateOnInput>'
      f'{get_enum_field(t, "createOnInput", "CreateOnInput") or "Auto"}</CreateOnInput>')
    X(f'{i}<SearchStringModeOnInputByString>'
      f'{get_enum_field(t, "searchStringModeOnInputByString", "SearchStringModeOnInputByString") or "Begin"}'
      f'</SearchStringModeOnInputByString>')
    X(f'{i}<ChoiceDataGetModeOnInputByString>'
      f'{normalize_enum_value("ChoiceDataGetModeOnInputByString", str(t["choiceDataGetModeOnInputByString"])) if t and t.get("choiceDataGetModeOnInputByString") else "Directly"}'
      f'</ChoiceDataGetModeOnInputByString>')
    X(f'{i}<ChoiceHistoryOnInput>'
      f'{get_enum_field(t, "choiceHistoryOnInput", "ChoiceHistoryOnInput") or "Auto"}'
      f'</ChoiceHistoryOnInput>')
    # Four form slots are always present: the table properties have exactly 38 nodes.
    if form_lines:
        lines.extend(form_lines)
    else:
        for tag in ('DefaultObjectForm', 'DefaultRecordForm', 'DefaultListForm', 'DefaultChoiceForm'):
            X(f'{i}<{tag}/>')
    for pres_tag in ('ObjectPresentation', 'ExtendedObjectPresentation', 'RecordPresentation',
                     'ExtendedRecordPresentation', 'ListPresentation', 'ExtendedListPresentation',
                     'Explanation'):
        key = pres_tag[0].lower() + pres_tag[1:]
        emit_mltext(i, pres_tag, t.get(key) if t else None)
    X(f'{i}<IncludeHelpInContents>'
      f'{"true" if t and get_dsl_bool(t, ["includeHelpInContents"], False) else "false"}'
      f'</IncludeHelpInContents>')
    X(f'{i}<ReadOnly>{"true" if t and get_dsl_bool(t, ["readOnly"], False) else "false"}</ReadOnly>')
    X(f'{i}<TransactionsIsolationLevel>'
      f'{normalize_enum_value("TransactionsIsolationLevel", str(t["transactionsIsolationLevel"])) if t and t.get("transactionsIsolationLevel") else "Auto"}'
      f'</TransactionsIsolationLevel>')
    emit_eds_field_ref_scalar(i, 'DataVersionField', t.get('dataVersionField') if t else None, src_name, table_name)
    X(f'{i}<EditType>{get_enum_field(t, "editType", "EditType") or "InDialog"}</EditType>')
    emit_md_ref_list(i, 'BasedOn', t.get('basedOn') if t else None)
    emit_eds_field_ref_list(i, 'DataLockFields', t.get('dataLockFields') if t else None, src_name, table_name)
    X(f'{i}<DataLockControlMode>'
      f'{str(t["dataLockControlMode"]) if t and t.get("dataLockControlMode") else "Automatic"}'
      f'</DataLockControlMode>')


def build_eds_table_xml(src_name, table_name, entry):
    """A separate XML document for one table. Returns text; the global line builder
    is saved and restored, the same trick the composite type uses."""
    global lines
    main_lines = lines
    lines = []
    try:
        props = entry.get('props') if isinstance(entry, dict) else None
        char_def = props.get('characteristics') if isinstance(props, dict) else None
        char_lines = capture_lines(emit_characteristics, '\t\t\t', char_def)
        form_lines = []
        for form_tag in ('DefaultObjectForm', 'DefaultRecordForm', 'DefaultListForm', 'DefaultChoiceForm'):
            key = form_tag[0].lower() + form_tag[1:]
            form_val = props.get(key) if isinstance(props, dict) else None
            # A short form name expands to the table's full path: the platform rejects
            # a bare name («Неизвестный объект метаданных»).
            if form_val and '.' not in str(form_val):
                form_val = f'ExternalDataSource.{obj_name}.Table.{table_name}.Form.{form_val}'
            form_lines += capture_lines(emit_form_ref, '\t\t\t', form_tag, form_val)
        field_lines = []
        for f in (entry.get('fields') if isinstance(entry, dict) else []) or []:
            field_lines += capture_lines(emit_attribute, '\t\t\t', parse_attribute_shorthand(f),
                                         'eds-field', 'Field')
        X('<?xml version="1.0" encoding="UTF-8"?>')
        X(f'<MetaDataObject {xmlns_decl} version="{format_version}">')
        X(f'\t<Table uuid="{new_uuid()}">')
        # The table's InternalInfo is emitted here, not through generated_types: the
        # element name is three-part (Prefix.Source.Table), which the shared map lacks.
        X('\t\t<InternalInfo>')
        for prefix, category in (
                ('ExternalDataSourceTableManager', 'Manager'),
                ('ExternalDataSourceTableObject', 'Object'),
                ('ExternalDataSourceTableRef', 'Ref'),
                ('ExternalDataSourceTableList', 'List'),
                ('ExternalDataSourceTableRecord', 'Record'),
                ('ExternalDataSourceTableRecordSet', 'RecordSet'),
                ('ExternalDataSourceTableRecordKey', 'RecordKey'),
                ('ExternalDataSourceTableRecordManager', 'RecordManager')):
            X(f'\t\t\t<xr:GeneratedType name="{prefix}.{src_name}.{table_name}" category="{category}">')
            X(f'\t\t\t\t<xr:TypeId>{new_uuid()}</xr:TypeId>')
            X(f'\t\t\t\t<xr:ValueId>{new_uuid()}</xr:ValueId>')
            X('\t\t\t</xr:GeneratedType>')
        X('\t\t</InternalInfo>')
        X('\t\t<Properties>')
        emit_eds_table_properties('\t\t\t', src_name, table_name, props, char_lines, form_lines)
        X('\t\t</Properties>')
        if field_lines:
            X('\t\t<ChildObjects>')
            lines.extend(field_lines)
            X('\t\t</ChildObjects>')
        else:
            X('\t\t<ChildObjects/>')
        X('\t</Table>')
        X('</MetaDataObject>')
        return '\n'.join(lines)
    finally:
        lines = main_lines


# ---------------------------------------------------------------------------
# 14. Namespaces
# ---------------------------------------------------------------------------

xmlns_decl = 'xmlns="http://v8.1c.ru/8.3/MDClasses" xmlns:app="http://v8.1c.ru/8.2/managed-application/core" xmlns:cfg="http://v8.1c.ru/8.1/data/enterprise/current-config" xmlns:cmi="http://v8.1c.ru/8.2/managed-application/cmi" xmlns:ent="http://v8.1c.ru/8.1/data/enterprise" xmlns:lf="http://v8.1c.ru/8.2/managed-application/logform" xmlns:style="http://v8.1c.ru/8.1/data/ui/style" xmlns:sys="http://v8.1c.ru/8.1/data/ui/fonts/system" xmlns:v8="http://v8.1c.ru/8.1/data/core" xmlns:v8ui="http://v8.1c.ru/8.1/data/ui" xmlns:web="http://v8.1c.ru/8.1/data/ui/colors/web" xmlns:win="http://v8.1c.ru/8.1/data/ui/colors/windows" xmlns:xen="http://v8.1c.ru/8.3/xcf/enums" xmlns:xpr="http://v8.1c.ru/8.3/xcf/predef" xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'

# ---------------------------------------------------------------------------
# 14a. Detect format version from existing Configuration.xml
# ---------------------------------------------------------------------------

def detect_format_version(d):
    while d:
        # An autonomous external processor/report has no Configuration.xml; its root
        # carries the version. Without it forms and templates inside a 2.21 processor
        # would be written as 2.17.
        ext_path = f'{d}.xml'
        if os.path.isfile(ext_path):
            with open(ext_path, 'r', encoding='utf-8-sig') as f:
                ext_head = f.read(2000)
            if re.search(r'<(ExternalDataProcessor|ExternalReport)[ >]', ext_head):
                m = re.search(r'<MetaDataObject[^>]+version="(\d+\.\d+)"', ext_head)
                if m:
                    return m.group(1)
        cfg_path = os.path.join(d, "Configuration.xml")
        if os.path.isfile(cfg_path):
            with open(cfg_path, "r", encoding="utf-8-sig") as f:
                head = f.read(2000)
            m = re.search(r'<MetaDataObject[^>]+version="(\d+\.\d+)"', head)
            if m:
                return m.group(1)
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return "2.17"

def detect_compatibility_mode(d):
    """<CompatibilityMode> from the nearest Configuration.xml up the tree."""
    while d:
        cfg_path = os.path.join(d, "Configuration.xml")
        if os.path.isfile(cfg_path):
            try:
                with open(cfg_path, "r", encoding="utf-8-sig") as f:
                    head = f.read(65536)
                m = re.search(r'<CompatibilityMode>([^<]+)</CompatibilityMode>', head)
                if m:
                    return m.group(1).strip()
            except Exception:
                pass
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return "Version8_3_24"


def compat_mode_rank(mode):
    m = re.match(r'^Version(\d+)_(\d+)(?:_(\d+))?$', mode or '')
    if m:
        return int(m.group(1)) * 10000 + int(m.group(2)) * 100 + int(m.group(3) or 0)
    return 0


def format_rank(ver):
    m = re.match(r'^(\d+)\.(\d+)$', ver or '')
    if m:
        return int(m.group(1)) * 100 + int(m.group(2))
    return 0


format_version = detect_format_version(output_dir)
compat_mode = detect_compatibility_mode(output_dir)
# Every property has its own threshold: TypeReductionMode appeared in format 2.18
# (platform 8.3.25), LineNumberLength in 2.20 (8.3.27). One shared flag is wrong:
# on a 2.18/2.19 project it would suppress the TypeReductionMode those platforms write.
is_format_218 = format_rank(format_version) >= 218
is_format_220 = format_rank(format_version) >= 220
is_format_221 = format_rank(format_version) >= 221
# 2.21 (8.5) added the palette namespace to the header — for <Color> of an enum value.
# Inserted in place (after lf, before style): the platform keeps declarations alphabetical.
if is_format_221:
    xmlns_decl = xmlns_decl.replace(
        ' xmlns:style=',
        ' xmlns:pal="http://v8.1c.ru/8.1/data/ui/colors/palette" xmlns:style=', 1)
# Default row-number length of a tabular section: 9 from 8.3.27, 5 before.
line_number_length_default = 9 if compat_mode_rank(compat_mode) >= 80327 else 5

# ---------------------------------------------------------------------------
# 15. Main assembler
# ---------------------------------------------------------------------------

obj_uuid = new_uuid()

# ---------------------------------------------------------------------------
# Object types without child objects (common attributes / commands / forms /
# pictures / templates, session parameters, storages, references, numerators,
# filter criteria, functional options, sequences, command groups).
# ---------------------------------------------------------------------------

def _comment(i):
    if defn.get('comment'):
        X(f'{i}<Comment>{meta_dsl.esc_xml_text(defn["comment"])}</Comment>')
    else:
        X(f'{i}<Comment/>')


def _head(i):
    X(f'{i}<Name>{esc_xml(obj_name)}</Name>')
    emit_mltext(i, 'Synonym', synonym)
    _comment(i)


def _value_type_or_empty(i):
    """Composite value type from valueType / valueTypes; <Type/> when absent."""
    if defn.get('valueType'):
        vt_raw = defn['valueType']
        vt = ' + '.join(str(v) for v in vt_raw) if isinstance(vt_raw, list) else str(vt_raw)
    elif defn.get('valueTypes'):
        vt = ' + '.join(str(v) for v in defn['valueTypes'])
    else:
        vt = ''
    if vt:
        emit_value_type(i, vt)
    else:
        X(f'{i}<Type/>')


def emit_command_picture(indent, cmd):
    pic = cmd.get('picture')
    if not pic:
        X(f'{indent}<Picture/>')
        return
    lt = True
    tpx = None
    if isinstance(pic, str):
        src = pic
        if not get_dsl_bool(cmd, ['loadTransparent'], True):
            lt = False
    else:
        src = str(pic.get('src') or pic.get('ref') or '')
        if not get_dsl_bool(pic, ['loadTransparent'], True):
            lt = False
        tpx = pic.get('transparentPixel')
    if not src:
        X(f'{indent}<Picture/>')
        return
    X(f'{indent}<Picture>')
    m = re.match(r'^abs:(.*)$', src)
    if m:
        X(f'{indent}\t<xr:Abs>{esc_xml(m.group(1))}</xr:Abs>')
    else:
        X(f'{indent}\t<xr:Ref>{esc_xml(src)}</xr:Ref>')
    X(f'{indent}\t<xr:LoadTransparent>{"true" if lt else "false"}</xr:LoadTransparent>')
    if tpx:
        X(f'{indent}\t<xr:TransparentPixel x="{tpx.get("x")}" y="{tpx.get("y")}"/>')
    X(f'{indent}</Picture>')


# ---------------------------------------------------------------------------
# Object command interface: command groups and the <Command> emitter.
# ---------------------------------------------------------------------------

# Groups of a SECTION's command interface (navigation / actions panel): such a
# command takes NO parameter. Form groups do allow one.
SECTION_COMMAND_GROUPS = (
    'NavigationPanelImportant', 'NavigationPanelOrdinary', 'NavigationPanelSeeAlso',
    'ActionsPanelCreate', 'ActionsPanelReports', 'ActionsPanelTools',
)
FORM_COMMAND_GROUPS = (
    'FormCommandBarImportant', 'FormCommandBarCreateBasedOn',
    'FormNavigationPanelImportant', 'FormNavigationPanelGoTo', 'FormNavigationPanelSeeAlso',
)
VALID_COMMAND_GROUPS = SECTION_COMMAND_GROUPS + FORM_COMMAND_GROUPS
# Forgiving input: the Russian captions of the groups map to the canonical names.
COMMAND_GROUP_ALIASES = {
    'Панель навигации.Важное': 'NavigationPanelImportant',
    'Панель навигации.Обычное': 'NavigationPanelOrdinary',
    'Панель навигации.См. также': 'NavigationPanelSeeAlso',
    'Панель действий.Создать': 'ActionsPanelCreate',
    'Панель действий.Отчеты': 'ActionsPanelReports',
    'Панель действий.Отчёты': 'ActionsPanelReports',
    'Панель действий.Сервис': 'ActionsPanelTools',
    'Командная панель формы.Важное': 'FormCommandBarImportant',
    'Командная панель формы.Создать на основании': 'FormCommandBarCreateBasedOn',
    'Панель навигации формы.Важное': 'FormNavigationPanelImportant',
    'Панель навигации формы.Перейти': 'FormNavigationPanelGoTo',
    'Панель навигации формы.См. также': 'FormNavigationPanelSeeAlso',
}


def resolve_command_group(raw, cmd_name):
    """Russian synonym -> canonical; ГруппаКоманд.X -> CommandGroup.X.
    1C requires a group, so an empty value is an error with a hint."""
    g = str(raw or '').strip()
    if not g:
        print(f"Команде '{cmd_name}' не задана группа (group). 1С требует группу. "
              f"Валидные: {', '.join(VALID_COMMAND_GROUPS)}; либо CommandGroup.<Имя> - "
              f"кастомная группа.", file=sys.stderr)
        sys.exit(1)
    if g in COMMAND_GROUP_ALIASES:
        return COMMAND_GROUP_ALIASES[g]
    m = re.match(r'^(?:CommandGroup|ГруппаКоманд)\.(.+)$', g)
    if m:
        return f'CommandGroup.{m.group(1)}'
    return g


# Standard command names per object kind (EN + RU, lowercase): a command with such
# a name does not load («Имя команды не может совпадать с именем стандартной
# команды»; case-insensitive, independent of UseStandardCommands — measured 8.3.24/8.3.27).
RESERVED_COMMAND_NAMES = {
    'Catalog': {'openlist', 'открытьсписок', 'create', 'создать', 'createfolder', 'создатьгруппу',
                'openbyvalue', 'открытьпозначению', 'createbasedon', 'создатьнаосновании'},
    'ChartOfCharacteristicTypes': {'openlist', 'открытьсписок', 'create', 'создать',
                                   'createfolder', 'создатьгруппу', 'createbasedon', 'создатьнаосновании'},
    'Task': {'openlist', 'открытьсписок', 'create', 'создать', 'openbyvalue',
             'открытьпозначению', 'createbasedon', 'создатьнаосновании'},
    'Document': {'openlist', 'открытьсписок', 'create', 'создать', 'createbasedon', 'создатьнаосновании'},
    'BusinessProcess': {'openlist', 'открытьсписок', 'create', 'создать',
                        'createbasedon', 'создатьнаосновании'},
    'ChartOfAccounts': {'openlist', 'открытьсписок', 'create', 'создать',
                        'createbasedon', 'создатьнаосновании'},
    'ChartOfCalculationTypes': {'openlist', 'открытьсписок', 'create', 'создать',
                                'createbasedon', 'создатьнаосновании'},
    'InformationRegister': {'openlist', 'открытьсписок', 'create', 'создать',
                            'openbyvalue', 'открытьпозначению'},
    'AccumulationRegister': {'openlist', 'открытьсписок'},
    'AccountingRegister': {'openlist', 'открытьсписок'},
    'CalculationRegister': {'openlist', 'открытьсписок'},
    'DocumentJournal': {'openlist', 'открытьсписок'},
    'DataProcessor': {'open', 'открыть'},
    'Report': {'open', 'открыть'},
}


def emit_command(indent, cmd_name, cmd):
    reserved = RESERVED_COMMAND_NAMES.get(obj_type)
    if reserved and str(cmd_name).lower() in reserved:
        print(f"meta-compile: имя команды '{cmd_name}' совпадает со стандартной командой "
              f"объекта '{obj_type}'. Выберите другое имя.", file=sys.stderr)
        sys.exit(1)
    X(f'{indent}<Command uuid="{new_uuid()}">')
    X(f'{indent}\t<Properties>')
    X(f'{indent}\t\t<Name>{esc_xml(cmd_name)}</Name>')
    syn = cmd.get('synonym') if cmd.get('synonym') is not None else split_camel_case(cmd_name)
    emit_mltext(f'{indent}\t\t', 'Synonym', syn)
    if cmd.get('comment'):
        X(f'{indent}\t\t<Comment>{meta_dsl.esc_xml_text(cmd["comment"])}</Comment>')
    else:
        X(f'{indent}\t\t<Comment/>')
    group = resolve_command_group(cmd.get('group'), cmd_name)
    if cmd.get('commandParameterType') and group in SECTION_COMMAND_GROUPS:
        print(f"Команда '{cmd_name}': тип параметра (commandParameterType) недоступен для команд "
              f"командного интерфейса раздела ('{group}'). Тип параметра - только для групп формы "
              f"(FormCommandBar*/FormNavigationPanel*) или CommandGroup.<Имя>.", file=sys.stderr)
        sys.exit(1)
    X(f'{indent}\t\t<Group>{esc_xml(group)}</Group>')
    if cmd.get('commandParameterType'):
        X(f'{indent}\t\t<CommandParameterType>')
        emit_type_content(f'{indent}\t\t\t', str(cmd['commandParameterType']))
        X(f'{indent}\t\t</CommandParameterType>')
    else:
        X(f'{indent}\t\t<CommandParameterType/>')
    pum = (normalize_enum_value('ParameterUseMode', str(cmd['parameterUseMode']))
           if cmd.get('parameterUseMode') else 'Single')
    X(f'{indent}\t\t<ParameterUseMode>{pum}</ParameterUseMode>')
    md = 'true' if get_dsl_bool(cmd, ['modifiesData'], False) else 'false'
    X(f'{indent}\t\t<ModifiesData>{md}</ModifiesData>')
    rep_ = (normalize_enum_value('Representation', str(cmd['representation']))
            if cmd.get('representation') else 'Auto')
    X(f'{indent}\t\t<Representation>{rep_}</Representation>')
    emit_mltext(f'{indent}\t\t', 'ToolTip', cmd.get('tooltip'))
    emit_command_picture(f'{indent}\t\t', cmd)
    if cmd.get('shortcut'):
        X(f'{indent}\t\t<Shortcut>{esc_xml(str(cmd["shortcut"]))}</Shortcut>')
    else:
        X(f'{indent}\t\t<Shortcut/>')
    osu = (normalize_enum_value('OnMainServerUnavalableBehavior', str(cmd['onMainServerUnavalableBehavior']))
           if cmd.get('onMainServerUnavalableBehavior') else 'Auto')
    X(f'{indent}\t\t<OnMainServerUnavalableBehavior>{osu}</OnMainServerUnavalableBehavior>')
    X(f'{indent}\t</Properties>')
    X(f'{indent}</Command>')


def collect_commands(raw):
    """`commands` accepts a list of {name, ...} or a {name: {...}} mapping."""
    if not raw:
        return []
    if isinstance(raw, dict):
        return [(k, v) for k, v in raw.items()]
    return [(str(c.get('name')), c) for c in raw]


def emit_common_attribute_properties(indent):
    i = indent
    _head(i)
    # The type defaults to String(0) — NOT defn['type'], which is the metadata
    # object kind ("CommonAttribute").
    vt = str(defn['valueType']) if defn.get('valueType') else 'String(0)'
    emit_value_type(i, vt)
    X(f'{i}<PasswordMode>{"true" if get_bool_prop("passwordMode", False) else "false"}</PasswordMode>')
    emit_mltext(i, 'Format', defn.get('format'))
    emit_mltext(i, 'EditFormat', defn.get('editFormat'))
    emit_mltext(i, 'ToolTip', defn.get('tooltip'))
    X(f'{i}<MarkNegatives>{"true" if get_bool_prop("markNegatives", False) else "false"}</MarkNegatives>')
    if defn.get('mask'):
        X(f'{i}<Mask>{meta_dsl.esc_xml_text(defn["mask"])}</Mask>')
    else:
        X(f'{i}<Mask/>')
    X(f'{i}<MultiLine>{"true" if get_bool_prop("multiLine", False) else "false"}</MultiLine>')
    X(f'{i}<ExtendedEdit>{"true" if get_bool_prop("extendedEdit", False) else "false"}</ExtendedEdit>')
    emit_min_max_value(i, 'MinValue', defn.get('minValue'))
    emit_min_max_value(i, 'MaxValue', defn.get('maxValue'))
    ffv = 'true' if get_bool_prop('fillFromFillingValue', False) else 'false'
    X(f'{i}<FillFromFillingValue>{ffv}</FillFromFillingValue>')
    if defn.get('fillValue') is not None:
        X(f'{i}{meta_dsl.build_fill_value_explicit_xml(vt, defn["fillValue"])}')
    else:
        emit_fill_value(i, vt)
    X(f'{i}<FillChecking>{get_enum_prop("FillChecking", "fillChecking", "DontCheck")}</FillChecking>')
    X(f'{i}<ChoiceFoldersAndItems>'
      f'{get_enum_prop("ChoiceFoldersAndItems", "choiceFoldersAndItems", "Items")}</ChoiceFoldersAndItems>')
    emit_choice_parameter_links(i, defn.get('choiceParameterLinks'))
    emit_choice_parameters(i, defn.get('choiceParameters'))
    X(f'{i}<QuickChoice>{get_enum_prop("QuickChoice", "quickChoice", "Auto")}</QuickChoice>')
    X(f'{i}<CreateOnInput>{get_enum_prop("CreateOnInput", "createOnInput", "Auto")}</CreateOnInput>')
    if defn.get('choiceForm'):
        X(f'{i}<ChoiceForm>{esc_xml(str(defn["choiceForm"]))}</ChoiceForm>')
    else:
        X(f'{i}<ChoiceForm/>')
    emit_link_by_type(i, defn.get('linkByType'))
    X(f'{i}<ChoiceHistoryOnInput>'
      f'{get_enum_prop("ChoiceHistoryOnInput", "choiceHistoryOnInput", "Auto")}</ChoiceHistoryOnInput>')

    # Content — the objects the common attribute was added to
    content = defn.get('content') or []
    if content:
        X(f'{i}<Content>')
        for c in content:
            md = c if isinstance(c, str) else str(c.get('metadata', ''))
            use = ('Use' if isinstance(c, str)
                   else normalize_enum_value('CommonAttributeContent.Use', str(c.get('use') or 'Use')))
            cs = '' if isinstance(c, str) else str(c.get('conditionalSeparation') or '')
            X(f'{i}\t<xr:Item>')
            X(f'{i}\t\t<xr:Metadata>{esc_xml(meta_dsl.normalize_md_object_ref(md))}</xr:Metadata>')
            X(f'{i}\t\t<xr:Use>{use}</xr:Use>')
            if cs:
                X(f'{i}\t\t<xr:ConditionalSeparation>{esc_xml(cs)}</xr:ConditionalSeparation>')
            else:
                X(f'{i}\t\t<xr:ConditionalSeparation/>')
            X(f'{i}\t</xr:Item>')
        X(f'{i}</Content>')
    else:
        X(f'{i}<Content/>')

    X(f'{i}<AutoUse>{get_enum_prop("AutoUse", "autoUse", "DontUse")}</AutoUse>')
    X(f'{i}<DataSeparation>{get_enum_prop("DataSeparation", "dataSeparation", "DontUse")}</DataSeparation>')
    X(f'{i}<SeparatedDataUse>'
      f'{get_enum_prop("SeparatedDataUse", "separatedDataUse", "Independently")}</SeparatedDataUse>')
    emit_verbatim_ref(i, 'DataSeparationValue', defn.get('dataSeparationValue'))
    emit_verbatim_ref(i, 'DataSeparationUse', defn.get('dataSeparationUse'))
    emit_verbatim_ref(i, 'ConditionalSeparation', defn.get('conditionalSeparation'))
    X(f'{i}<UsersSeparation>{get_enum_prop("UsersSeparation", "usersSeparation", "DontUse")}</UsersSeparation>')
    X(f'{i}<AuthenticationSeparation>'
      f'{get_enum_prop("AuthenticationSeparation", "authenticationSeparation", "DontUse")}'
      f'</AuthenticationSeparation>')
    X(f'{i}<ConfigurationExtensionsSeparation>'
      f'{get_enum_prop("ConfigurationExtensionsSeparation", "configurationExtensionsSeparation", "DontUse")}'
      f'</ConfigurationExtensionsSeparation>')
    X(f'{i}<Indexing>{get_enum_prop("Indexing", "indexing", "DontIndex")}</Indexing>')
    X(f'{i}<FullTextSearch>{get_enum_prop("FullTextSearch", "fullTextSearch", "Use")}</FullTextSearch>')
    X(f'{i}<DataHistory>{get_enum_prop("DataHistory", "dataHistory", "Use")}</DataHistory>')


def emit_common_command_properties(indent):
    i = indent
    _head(i)
    emit_verbatim_ref(i, 'Group', defn.get('group'))
    X(f'{i}<Representation>{get_enum_prop("Representation", "representation", "Auto")}</Representation>')
    emit_mltext(i, 'ToolTip', defn.get('tooltip'))
    emit_command_picture(i, defn)
    emit_verbatim_ref(i, 'Shortcut', defn.get('shortcut'))
    incl_help = 'true' if get_bool_prop('includeHelpInContents', False) else 'false'
    X(f'{i}<IncludeHelpInContents>{incl_help}</IncludeHelpInContents>')
    if defn.get('commandParameterType'):
        X(f'{i}<CommandParameterType>')
        emit_type_content(f'{i}\t', str(defn['commandParameterType']))
        X(f'{i}</CommandParameterType>')
    else:
        X(f'{i}<CommandParameterType/>')
    X(f'{i}<ParameterUseMode>{get_enum_prop("ParameterUseMode", "parameterUseMode", "Single")}</ParameterUseMode>')
    X(f'{i}<ModifiesData>{"true" if get_bool_prop("modifiesData", False) else "false"}</ModifiesData>')
    X(f'{i}<OnMainServerUnavalableBehavior>'
      f'{get_enum_prop("OnMainServerUnavalableBehavior", "onMainServerUnavalableBehavior", "Auto")}'
      f'</OnMainServerUnavalableBehavior>')


def emit_common_form_properties(indent):
    i = indent
    _head(i)
    X(f'{i}<FormType>{get_enum_prop("FormType", "formType", "Managed")}</FormType>')
    incl_help = 'true' if get_bool_prop('includeHelpInContents', False) else 'false'
    X(f'{i}<IncludeHelpInContents>{incl_help}</IncludeHelpInContents>')
    # UsePurposes — which applications the form is used in
    purposes = list(defn['usePurposes']) if defn.get('usePurposes') else \
        ['PlatformApplication', 'MobilePlatformApplication']
    if purposes:
        X(f'{i}<UsePurposes>')
        for p in purposes:
            X(f'{i}\t<v8:Value xsi:type="app:ApplicationUsePurpose">{p}</v8:Value>')
        X(f'{i}</UsePurposes>')
    else:
        X(f'{i}<UsePurposes/>')
    # Use in the interface compatibility mode — a format 2.21 (8.5) property,
    # between UsePurposes and UseStandardCommands.
    if is_format_221:
        X(f'{i}<UseInInterfaceCompatibilityMode>'
          f'{get_enum_prop("UseInInterfaceCompatibilityMode", "useInInterfaceCompatibilityMode", "Any")}'
          f'</UseInInterfaceCompatibilityMode>')
    use_std_cmds = 'true' if get_bool_prop('useStandardCommands', False) else 'false'
    X(f'{i}<UseStandardCommands>{use_std_cmds}</UseStandardCommands>')
    emit_mltext(i, 'ExtendedPresentation', defn.get('extendedPresentation'))
    emit_mltext(i, 'Explanation', defn.get('explanation'))


def emit_common_picture_properties(indent):
    i = indent
    _head(i)
    afc = 'true' if get_bool_prop('availabilityForChoice', False) else 'false'
    afa = 'true' if get_bool_prop('availabilityForAppearance', False) else 'false'
    X(f'{i}<AvailabilityForChoice>{afc}</AvailabilityForChoice>')
    X(f'{i}<AvailabilityForAppearance>{afa}</AvailabilityForAppearance>')


def emit_common_template_properties(indent):
    i = indent
    _head(i)
    X(f'{i}<TemplateType>'
      f'{get_enum_prop("TemplateType", "templateType", "SpreadsheetDocument")}</TemplateType>')


def emit_session_parameter_properties(indent):
    _head(indent)
    _value_type_or_empty(indent)


def emit_settings_storage_properties(indent):
    i = indent
    _head(i)
    for tag, key in (('DefaultSaveForm', 'defaultSaveForm'),
                     ('DefaultLoadForm', 'defaultLoadForm'),
                     ('AuxiliarySaveForm', 'auxiliarySaveForm'),
                     ('AuxiliaryLoadForm', 'auxiliaryLoadForm')):
        emit_verbatim_ref(i, tag, defn.get(key))


def emit_ws_reference_properties(indent):
    i = indent
    _head(i)
    url = defn.get('locationURL') or defn.get('locationUrl') or ''
    if url:
        X(f'{i}<LocationURL>{meta_dsl.esc_xml_text(url)}</LocationURL>')
    else:
        X(f'{i}<LocationURL/>')


def emit_document_numerator_properties(indent):
    i = indent
    _head(i)
    number_length = str(defn['numberLength']) if defn.get('numberLength') is not None else '11'
    X(f'{i}<NumberType>{get_enum_prop("NumberType", "numberType", "String")}</NumberType>')
    X(f'{i}<NumberLength>{number_length}</NumberLength>')
    X(f'{i}<NumberAllowedLength>'
      f'{get_enum_prop("NumberAllowedLength", "numberAllowedLength", "Variable")}</NumberAllowedLength>')
    X(f'{i}<NumberPeriodicity>'
      f'{get_enum_prop("NumberPeriodicity", "numberPeriodicity", "Year")}</NumberPeriodicity>')
    X(f'{i}<CheckUnique>{"true" if get_bool_prop("checkUnique", True) else "false"}</CheckUnique>')


def emit_filter_criterion_properties(indent):
    i = indent
    _head(i)
    _value_type_or_empty(i)
    use_std_cmds = 'true' if get_bool_prop('useStandardCommands', True) else 'false'
    X(f'{i}<UseStandardCommands>{use_std_cmds}</UseStandardCommands>')
    # Content — the attributes the criterion filters on
    emit_md_ref_list(i, 'Content', defn.get('content'))
    emit_verbatim_ref(i, 'DefaultForm', defn.get('defaultForm'))
    emit_verbatim_ref(i, 'AuxiliaryForm', defn.get('auxiliaryForm'))
    for tag, key in (('ListPresentation', 'listPresentation'),
                     ('ExtendedListPresentation', 'extendedListPresentation'),
                     ('Explanation', 'explanation')):
        emit_mltext(i, tag, defn.get(key))


def emit_functional_option_properties(indent):
    i = indent
    _head(i)
    # Location — where the option's value is stored (Constant.X /
    # InformationRegister.X.Resource.Y / <Kind>.X.Attribute.Y). Accepts
    # `location` or `value`.
    loc = defn.get('location') or defn.get('value') or ''
    if loc:
        X(f'{i}<Location>{esc_xml(meta_dsl.normalize_md_object_ref(str(loc)))}</Location>')
    else:
        X(f'{i}<Location/>')
    # PrivilegedGetMode defaults to true (the whole reference corpus has it set).
    pgm = 'true' if get_bool_prop('privilegedGetMode', True) else 'false'
    X(f'{i}<PrivilegedGetMode>{pgm}</PrivilegedGetMode>')
    # Content — the objects that depend on the option
    content = defn.get('content') or []
    if content:
        X(f'{i}<Content>')
        for obj in content:
            X(f'{i}\t<xr:Object>{esc_xml(meta_dsl.normalize_md_object_ref(str(obj)))}</xr:Object>')
        X(f'{i}</Content>')
    else:
        X(f'{i}<Content/>')


def emit_functional_options_parameter_properties(indent):
    i = indent
    _head(i)
    # Use — the register dimensions / attributes the parameter is bound to
    emit_md_ref_list(i, 'Use', defn.get('use'))


def emit_sequence_properties(indent):
    i = indent
    _head(i)
    X(f'{i}<MoveBoundaryOnPosting>'
      f'{get_enum_prop("MoveBoundaryOnPosting", "moveBoundaryOnPosting", "DontMove")}'
      f'</MoveBoundaryOnPosting>')
    emit_md_ref_list(i, 'Documents', defn.get('documents'))
    emit_md_ref_list(i, 'RegisterRecords', defn.get('registerRecords'))
    X(f'{i}<DataLockControlMode>'
      f'{get_enum_prop("DataLockControlMode", "dataLockControlMode", "Managed")}</DataLockControlMode>')


def emit_command_group_properties(indent):
    i = indent
    _head(i)
    X(f'{i}<Representation>{get_enum_prop("Representation", "representation", "Auto")}</Representation>')
    emit_mltext(i, 'ToolTip', defn.get('tooltip'))
    emit_command_picture(i, defn)
    X(f'{i}<Category>{get_enum_prop("Category", "category", "NavigationPanel")}</Category>')


def emit_sequence_dimension(indent, dim_def):
    """A dimension of a Sequence — like a register dimension, plus the
    DocumentMap / RegisterRecordsMap reference lists."""
    parsed = parse_attribute_shorthand(dim_def)
    X(f'{indent}<Dimension uuid="{new_uuid()}">')
    X(f'{indent}\t<Properties>')
    X(f'{indent}\t\t<Name>{esc_xml(parsed["name"])}</Name>')
    emit_mltext(f'{indent}\t\t', 'Synonym', parsed.get('synonym'))
    if parsed.get('comment'):
        X(f'{indent}\t\t<Comment>{meta_dsl.esc_xml_text(parsed["comment"])}</Comment>')
    else:
        X(f'{indent}\t\t<Comment/>')
    if parsed.get('typeEmpty') or not parsed.get('type'):
        X(f'{indent}\t\t<Type/>')
    else:
        emit_value_type(f'{indent}\t\t', parsed['type'])
    dm = None if isinstance(dim_def, str) else dim_def.get('documentMap')
    rrm = None if isinstance(dim_def, str) else dim_def.get('registerRecordsMap')
    emit_md_ref_list(f'{indent}\t\t', 'DocumentMap', dm)
    emit_md_ref_list(f'{indent}\t\t', 'RegisterRecordsMap', rrm)
    X(f'{indent}\t</Properties>')
    X(f'{indent}</Dimension>')



X('<?xml version="1.0" encoding="UTF-8"?>')
X(f'<MetaDataObject {xmlns_decl} version="{format_version}">')
X(f'\t<{obj_type} uuid="{obj_uuid}">')

# InternalInfo
emit_internal_info('\t\t', obj_type, obj_name)

# Properties
X('\t\t<Properties>')

property_emitters = {
    'Catalog': emit_catalog_properties,
    'Document': emit_document_properties,
    'Enum': emit_enum_properties,
    'Constant': emit_constant_properties,
    'InformationRegister': emit_information_register_properties,
    'AccumulationRegister': emit_accumulation_register_properties,
    'DefinedType': emit_defined_type_properties,
    'CommonModule': emit_common_module_properties,
    'ScheduledJob': emit_scheduled_job_properties,
    'EventSubscription': emit_event_subscription_properties,
    'Report': emit_report_properties,
    'DataProcessor': emit_data_processor_properties,
    'ExchangePlan': emit_exchange_plan_properties,
    'ChartOfCharacteristicTypes': emit_chart_of_characteristic_types_properties,
    'DocumentJournal': emit_document_journal_properties,
    'ChartOfAccounts': emit_chart_of_accounts_properties,
    'AccountingRegister': emit_accounting_register_properties,
    'ChartOfCalculationTypes': emit_chart_of_calculation_types_properties,
    'CalculationRegister': emit_calculation_register_properties,
    'BusinessProcess': emit_business_process_properties,
    'Task': emit_task_properties,
    'HTTPService': emit_http_service_properties,
    'WebService': emit_web_service_properties,
    'CommonAttribute': emit_common_attribute_properties,
    'CommonCommand': emit_common_command_properties,
    'CommonForm': emit_common_form_properties,
    'CommonPicture': emit_common_picture_properties,
    'CommonTemplate': emit_common_template_properties,
    'CommandGroup': emit_command_group_properties,
    'DocumentNumerator': emit_document_numerator_properties,
    'FilterCriterion': emit_filter_criterion_properties,
    'FunctionalOption': emit_functional_option_properties,
    'FunctionalOptionsParameter': emit_functional_options_parameter_properties,
    'Sequence': emit_sequence_properties,
    'SessionParameter': emit_session_parameter_properties,
    'SettingsStorage': emit_settings_storage_properties,
    'WSReference': emit_ws_reference_properties,
    'ExternalDataSource': emit_external_data_source_properties,
}

property_emitters[obj_type]('\t\t\t')

X('\t\t</Properties>')

# ChildObjects
has_children = False

# --- Types with Attributes + TabularSections ---
types_with_attr_ts = [
    'Catalog', 'Document', 'Report', 'DataProcessor', 'ExchangePlan',
    'ChartOfCharacteristicTypes', 'ChartOfAccounts', 'ChartOfCalculationTypes',
    'BusinessProcess', 'Task',
]

if obj_type in types_with_attr_ts:
    def _as_list(val):
        """Normalize attributes: dict {"K":"V"} → ["K:V"], list/other → list."""
        if val is None:
            return []
        if isinstance(val, dict):
            return [f"{k}:{v}" for k, v in val.items()]
        return list(val)

    attrs = []
    if defn.get('attributes'):
        for a in _as_list(defn['attributes']):
            attrs.append(parse_attribute_shorthand(a))
    ts_sections = {}
    ts_order = []
    if defn.get('tabularSections'):
        ts_data = defn['tabularSections']
        if isinstance(ts_data, list):
            for ts in ts_data:
                ts_name = ts['name']
                ts_cols = _as_list(ts.get('attributes', []))
                ts_sections[ts_name] = ts_cols
                ts_order.append(ts_name)
        else:
            for k, v in ts_data.items():
                ts_sections[k] = _as_list(v)
                ts_order.append(k)
    # ChartOfAccounts: AccountingFlags + ExtDimensionAccountingFlags
    acct_flags = []
    ext_dim_flags = []
    if obj_type == 'ChartOfAccounts':
        if defn.get('accountingFlags'):
            acct_flags = _as_list(defn['accountingFlags'])
        if defn.get('extDimensionAccountingFlags'):
            ext_dim_flags = _as_list(defn['extDimensionAccountingFlags'])
    # Task: AddressingAttributes
    addr_attrs = []
    if obj_type == 'Task' and defn.get('addressingAttributes'):
        addr_attrs = _as_list(defn['addressingAttributes'])
    obj_commands = collect_commands(defn.get('commands'))
    child_count = (len(attrs) + len(ts_sections) + len(acct_flags) + len(ext_dim_flags)
                   + len(addr_attrs) + len(obj_commands))
    if child_count > 0:
        has_children = True
        X('\t\t<ChildObjects>')
        if obj_type == 'Catalog':
            context = 'catalog'
        elif obj_type == 'Document':
            context = 'document'
        elif obj_type in ('DataProcessor', 'Report'):
            context = 'processor'
        elif obj_type == 'ChartOfCharacteristicTypes':
            # like catalog (Use/FillFromFillingValue/DataHistory), but Use AFTER Indexing
            context = 'cct'
        elif obj_type in ('ChartOfAccounts', 'ChartOfCalculationTypes'):
            # like catalog, but WITHOUT <Use> (chart attributes are not catalog-hierarchical)
            context = 'account'
        else:
            context = 'object'
        for a in attrs:
            emit_attribute('\t\t\t', a, context)
        for ts_name in ts_order:
            ts_def = defn.get('tabularSections')
            ts_meta = {}
            if isinstance(ts_def, list):
                ts_meta = next((x for x in ts_def if x.get('name') == ts_name), {})
            elif isinstance(ts_def, dict):
                ts_meta = ts_def.get(ts_name) or {}
            if not isinstance(ts_meta, dict):
                ts_meta = {}
            columns = ts_sections[ts_name]
            emit_tabular_section('\t\t\t', ts_name, columns, obj_type, obj_name,
                                 ts_meta.get('synonym'), ts_meta.get('tooltip'), ts_meta.get('comment'),
                                 ts_meta.get('lineNumber'), ts_meta.get('fillChecking'),
                                 ts_meta.get('use'), ts_meta.get('lineNumberLength'))
        for af in acct_flags:
            emit_attribute('\t\t\t', parse_attribute_shorthand(af), 'account-flag', 'AccountingFlag')
        for edf in ext_dim_flags:
            emit_attribute('\t\t\t', parse_attribute_shorthand(edf), 'account-flag', 'ExtDimensionAccountingFlag')
        for aa in addr_attrs:
            emit_attribute('\t\t\t', parse_attribute_shorthand(aa), 'task-addressing', 'AddressingAttribute')
        for cmd_name, cmd in obj_commands:
            emit_command('\t\t\t', cmd_name, cmd)
        X('\t\t</ChildObjects>')
    else:
        X('\t\t<ChildObjects/>')

# --- Enum: enum values ---
if obj_type == 'Enum':
    values = []
    if defn.get('values'):
        for v in defn['values']:
            values.append(parse_enum_value_shorthand(v))
    if values:
        has_children = True
        X('\t\t<ChildObjects>')
        for v in values:
            emit_enum_value('\t\t\t', v)
        X('\t\t</ChildObjects>')
    else:
        X('\t\t<ChildObjects/>')

# --- Constant, DefinedType, ScheduledJob, EventSubscription: no ChildObjects ---

# --- Registers: dimensions + resources + attributes ---
if obj_type in ('InformationRegister', 'AccumulationRegister', 'AccountingRegister', 'CalculationRegister'):
    dims = []
    resources = []
    reg_attrs = []
    if defn.get('dimensions'):
        for d in defn['dimensions']:
            dims.append(parse_attribute_shorthand(d))
    if defn.get('resources'):
        for r in defn['resources']:
            resources.append(parse_attribute_shorthand(r))
    if defn.get('attributes'):
        for a in defn['attributes']:
            reg_attrs.append(parse_attribute_shorthand(a))
    reg_commands = collect_commands(defn.get('commands'))
    if dims or resources or reg_attrs or reg_commands:
        has_children = True
        X('\t\t<ChildObjects>')
        # Every register family: resources/dimensions go through the rich attribute
        # emitter (the shared object-property layer).
        dim_res_ctx = {'InformationRegister': 'register-info', 'AccumulationRegister': 'register-accum',
                       'CalculationRegister': 'register-calc', 'AccountingRegister': 'register-account'}.get(obj_type)
        # Kind order is the dump canon (acc+erp corpus): most registers Resource, Attribute,
        # Dimension, while the accounting register is Dimension, Resource, Attribute.
        kind_order = ('dim', 'res', 'attr') if obj_type == 'AccountingRegister' else ('res', 'attr', 'dim')
        # CalculationRegister.Attribute carries <ScheduleLink> -> its own context.
        reg_ctx = {'InformationRegister': 'register-info', 'CalculationRegister': 'register-calc'}.get(
            obj_type, 'register-other')
        for kind in kind_order:
            if kind == 'res':
                for r in resources:
                    if dim_res_ctx:
                        emit_attribute('\t\t\t', r, dim_res_ctx, 'Resource')
                    else:
                        emit_resource('\t\t\t', r, obj_type)
            elif kind == 'dim':
                for d in dims:
                    if dim_res_ctx:
                        emit_attribute('\t\t\t', d, dim_res_ctx, 'Dimension')
                    else:
                        emit_dimension('\t\t\t', d, obj_type)
            else:
                for a in reg_attrs:
                    emit_attribute('\t\t\t', a, reg_ctx)
        for cmd_name, cmd in reg_commands:
            emit_command('\t\t\t', cmd_name, cmd)
        X('\t\t</ChildObjects>')
    else:
        X('\t\t<ChildObjects/>')

# --- DocumentJournal: columns ---
if obj_type == 'DocumentJournal':
    columns = list(defn.get('columns', []))
    dj_commands = collect_commands(defn.get('commands'))
    if columns or dj_commands:
        has_children = True
        X('\t\t<ChildObjects>')
        for col in columns:
            emit_column('\t\t\t', col)
        for cmd_name, cmd in dj_commands:
            emit_command('\t\t\t', cmd_name, cmd)
        X('\t\t</ChildObjects>')
    else:
        X('\t\t<ChildObjects/>')

# --- HTTPService: URLTemplates ---
if obj_type == 'HTTPService':
    url_templates = {}
    url_tmpl_order = []
    if defn.get('urlTemplates'):
        for k, v in defn['urlTemplates'].items():
            url_templates[k] = v
            url_tmpl_order.append(k)
    if url_templates:
        has_children = True
        X('\t\t<ChildObjects>')
        for tmpl_name in url_tmpl_order:
            emit_url_template('\t\t\t', tmpl_name, url_templates[tmpl_name])
        X('\t\t</ChildObjects>')
    else:
        X('\t\t<ChildObjects/>')

# --- WebService: Operations ---
if obj_type == 'WebService':
    operations = {}
    op_order = []
    if defn.get('operations'):
        for k, v in defn['operations'].items():
            operations[k] = v
            op_order.append(k)
    if operations:
        has_children = True
        X('\t\t<ChildObjects>')
        for op_name in op_order:
            emit_operation('\t\t\t', op_name, operations[op_name])
        X('\t\t</ChildObjects>')
    else:
        X('\t\t<ChildObjects/>')

# --- Sequence: dimensions ---
if obj_type == 'Sequence':
    seq_dims = list(defn.get('dimensions') or [])
    if seq_dims:
        has_children = True
        X('\t\t<ChildObjects>')
        for d in seq_dims:
            emit_sequence_dimension('\t\t\t', d)
        X('\t\t</ChildObjects>')
    else:
        X('\t\t<ChildObjects/>')

# --- Types carrying no child objects at all: emit the empty element so the
# --- file still matches the schema.
if obj_type in ('FilterCriterion', 'SettingsStorage'):
    fc_commands = collect_commands(defn.get('commands'))
    if fc_commands:
        has_children = True
        X('\t\t<ChildObjects>')
        for cmd_name, cmd in fc_commands:
            emit_command('\t\t\t', cmd_name, cmd)
        X('\t\t</ChildObjects>')
    else:
        X('\t\t<ChildObjects/>')

# --- FilterCriterion / SettingsStorage: ChildObjects (forms are out of scope; a
# FilterCriterion may carry a <Command>) ---
if obj_type in ('FilterCriterion', 'SettingsStorage'):
    fc_commands = collect_commands(defn.get('commands'))
    if fc_commands:
        has_children = True
        X('\t\t<ChildObjects>')
        for cmd_name, cmd in fc_commands:
            emit_command('\t\t\t', cmd_name, cmd)
        X('\t\t</ChildObjects>')
    else:
        X('\t\t<ChildObjects/>')

# --- ExternalDataSource: Tables (by name) + Functions (full nodes) ---
eds_tables = {}
if obj_type == 'ExternalDataSource':
    eds_tables = get_eds_tables(defn.get('tables'))
    eds_functions = defn.get('functions') or {}
    if eds_tables or eds_functions:
        has_children = True
        X('\t\t<ChildObjects>')
        for tbl_name in eds_tables:
            X(f'\t\t\t<Table>{esc_xml(tbl_name)}</Table>')
        for fn_name, fn_val in eds_functions.items():
            emit_eds_function('\t\t\t', fn_name, fn_val)
        X('\t\t</ChildObjects>')
    else:
        X('\t\t<ChildObjects/>')

# --- CommonModule: no ChildObjects ---

X(f'\t</{obj_type}>')
X('</MetaDataObject>')

metadata_xml = '\n'.join(lines) + '\n'

# ---------------------------------------------------------------------------
# 16. Write files
# ---------------------------------------------------------------------------

type_plural_map = {
    'Catalog': 'Catalogs',
    'Document': 'Documents',
    'Enum': 'Enums',
    'Constant': 'Constants',
    'InformationRegister': 'InformationRegisters',
    'AccumulationRegister': 'AccumulationRegisters',
    'AccountingRegister': 'AccountingRegisters',
    'CalculationRegister': 'CalculationRegisters',
    'ChartOfAccounts': 'ChartsOfAccounts',
    'ChartOfCharacteristicTypes': 'ChartsOfCharacteristicTypes',
    'ChartOfCalculationTypes': 'ChartsOfCalculationTypes',
    'BusinessProcess': 'BusinessProcesses',
    'Task': 'Tasks',
    'ExchangePlan': 'ExchangePlans',
    'DocumentJournal': 'DocumentJournals',
    'Report': 'Reports',
    'DataProcessor': 'DataProcessors',
    'CommonModule': 'CommonModules',
    'ScheduledJob': 'ScheduledJobs',
    'EventSubscription': 'EventSubscriptions',
    'HTTPService': 'HTTPServices',
    'WebService': 'WebServices',
    'DefinedType': 'DefinedTypes',
    'FunctionalOption': 'FunctionalOptions',
    'Sequence': 'Sequences',
    'FilterCriterion': 'FilterCriteria',
    'DocumentNumerator': 'DocumentNumerators',
    'SettingsStorage': 'SettingsStorages',
    'CommonForm': 'CommonForms',
    'SessionParameter': 'SessionParameters',
    'CommonCommand': 'CommonCommands',
    'CommandGroup': 'CommandGroups',
    'CommonAttribute': 'CommonAttributes',
    'FunctionalOptionsParameter': 'FunctionalOptionsParameters',
    'WSReference': 'WSReferences',
    'CommonPicture': 'CommonPictures',
    'CommonTemplate': 'CommonTemplates',
    'ExternalDataSource': 'ExternalDataSources',
}

type_plural = type_plural_map[obj_type]
type_dir = os.path.join(output_dir, type_plural)

# Local hardening: the object/source name becomes a file-name segment.
safe_segment(obj_name, f'{obj_type} name')

# Main XML file
main_xml_path = confined_path(type_dir, f'{obj_name}.xml')

# No silent overwrite. Recompiling an existing object replaces its file whole and
# gives it a NEW uuid: the link to the infobase object and every reference to it
# (code, subsystem content, attribute types) break, and files of children the new
# JSON does not name are left orphaned. The .ps1 canon refuses before any write;
# -Force is the explicit opt-in. Existing objects are changed with meta-edit.
if os.path.exists(main_xml_path) and not force:
    print(f"[ERROR] {obj_type} '{obj_name}' already exists ({type_plural}/{obj_name}.xml). "
          "Recompiling replaces the file and gives the object a NEW uuid: the link to the "
          "infobase object and references to it break. Change an existing object with "
          "meta-edit; pass -Force only to replace it deliberately.", file=sys.stderr)
    sys.exit(1)

# Types that don't have subdirectory structure
types_no_sub_dir = ['DefinedType', 'ScheduledJob', 'EventSubscription']

obj_sub_dir = confined_path(type_dir, obj_name)
ext_dir = os.path.join(obj_sub_dir, 'Ext')

# Local hardening: build EVERY external-data-source document and validate its path
# before the first mkdir/write. A late failure in the second table would otherwise
# leave a half-written tree (main XML already replaced, first table written).
eds_table_docs = []
if obj_type == 'ExternalDataSource' and eds_tables:
    tables_dir = confined_path(obj_sub_dir, 'Tables')
    for tbl_name, entry in eds_tables.items():
        safe_segment(tbl_name, 'ExternalDataSource table name')
        table_path = confined_path(tables_dir, f'{tbl_name}.xml')
        try:
            table_xml = build_eds_table_xml(obj_name, tbl_name, entry)
        except SystemExit:
            raise
        except Exception as exc:  # noqa: BLE001 - one-line refusal, no traceback
            print(f"[ERROR] ExternalDataSource table '{tbl_name}': {exc}", file=sys.stderr)
            sys.exit(1)
        eds_table_docs.append((table_path, table_xml))

os.makedirs(type_dir, exist_ok=True)
if obj_type not in types_no_sub_dir:
    os.makedirs(obj_sub_dir, exist_ok=True)

if os.path.exists(main_xml_path):
    # Reached only with -Force (refused above otherwise).
    print(f"WARNING: {obj_type} '{obj_name}' уже существует ({type_plural}/{obj_name}.xml) — "
          "файл будет перезаписан, объект получит НОВЫЙ uuid, ссылки на прежний сломаются. "
          "Для правки существующего объекта используйте meta-edit.", file=sys.stderr)

write_utf8_bom(main_xml_path, metadata_xml)

# External data source tables — precomputed above, written only after the whole
# artifact set passed validation.
eds_tables_created = []
for table_path, table_xml in eds_table_docs:
    os.makedirs(os.path.dirname(table_path), exist_ok=True)
    write_utf8_bom(table_path, table_xml)
    eds_tables_created.append(table_path)

# Module files
modules_created = []

types_with_object_module = [
    'Catalog', 'Document', 'Report', 'DataProcessor', 'ExchangePlan',
    'ChartOfAccounts', 'ChartOfCharacteristicTypes', 'ChartOfCalculationTypes',
    'BusinessProcess', 'Task',
]
types_with_record_set_module = [
    'InformationRegister', 'AccumulationRegister', 'AccountingRegister', 'CalculationRegister',
]
types_with_manager_module = ['Report', 'DataProcessor', 'Constant', 'Enum']
types_with_value_manager_module = ['Constant']
types_with_module = ['CommonModule', 'HTTPService', 'WebService']

# ---------------------------------------------------------------------------
# Predefined data (Ext/Predefined.xml): catalogs / characteristic kinds,
# accounts, calculation types.
# ---------------------------------------------------------------------------

PREDEF_ROOT_BY_TYPE = {
    'Catalog': 'CatalogPredefinedItems',
    'ChartOfCharacteristicTypes': 'PlanOfCharacteristicKindPredefinedItems',
}
SUBCONTO_TURNOVER_TOKENS = ('turnover', 'толькообороты', 'только обороты', 'оборотный')
PREDEF_HEADER = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<PredefinedData xmlns="http://v8.1c.ru/8.3/xcf/predef" '
    'xmlns:v8="http://v8.1c.ru/8.1/data/core" '
    'xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" '
    'xmlns:xs="http://www.w3.org/2001/XMLSchema" '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
    'xsi:type="{xsi_type}" version="{version}">\n'
)


def predef_get(o, keys):
    if isinstance(o, dict):
        for k in keys:
            if k in o:
                return o[k]
    return None


def resolve_predef_item(val):
    """Grammar "(Code) Name [Description]: Type", or the object form with
    Russian key synonyms. `type` is the value type of a predefined
    characteristic: None -> no block, '' -> empty <Type/>, 'A + B' -> filled."""
    if isinstance(val, str):
        s = val
        type_ = None
        desc_raw = None
        has_desc = False
        m = re.search(r'\[(.*)\]', s)
        if m:
            desc_raw = m.group(1)
            has_desc = True
            s = re.sub(r'\s*\[.*\]', '', s)
        if ':' in s:
            s, type_ = s.split(':', 1)
            type_ = type_.strip()
        m = re.match(r'^\s*(?:\(([^)]*)\)\s*)?(\S+)\s*$', s.strip())
        name = m.group(2) if m else s.strip()
        code = m.group(1) if (m and m.group(1) is not None) else ''
        desc = desc_raw if has_desc else split_camel_case(name)
        return {'name': name, 'code': code, 'desc': desc, 'isFolder': False,
                'children': [], 'type': type_}

    name = str(predef_get(val, ['name', 'имя']) or '')
    code_v = predef_get(val, ['code', 'код'])
    code = str(code_v) if code_v is not None else ''
    has_desc = isinstance(val, dict) and ('description' in val or 'наименование' in val)
    desc_v = predef_get(val, ['description', 'наименование'])
    desc = str(desc_v) if has_desc else split_camel_case(name)
    is_folder = get_dsl_bool(val, ['isFolder', 'группа'], False)
    subs = predef_get(val, ['childItems', 'подчиненные'])
    type_v = predef_get(val, ['type', 'тип'])
    if isinstance(type_v, list):
        type_v = ' + '.join(str(t) for t in type_v)
    return {'name': name, 'code': code, 'desc': desc, 'isFolder': is_folder,
            'children': list(subs) if subs else [], 'type': type_v}


def _capture_type_content(indent, type_str):
    """emit_type_content writes through X(); capture it into a string instead."""
    global lines
    saved = lines
    lines = []
    try:
        emit_type_content(indent, type_str)
        return ''.join(ln + '\n' for ln in lines)
    finally:
        lines = saved


def emit_predef_item(out, val, indent, code_type):
    r = resolve_predef_item(val)
    out.append(f'{indent}<Item id="{new_uuid()}">\n')
    out.append(f'{indent}\t<Name>{meta_dsl.esc_xml_text(r["name"])}</Name>\n')
    if not r['code']:
        out.append(f'{indent}\t<Code/>\n')
    elif code_type == 'Number':
        out.append(f'{indent}\t<Code xsi:type="xs:decimal">{meta_dsl.esc_xml_text(r["code"])}</Code>\n')
    else:
        out.append(f'{indent}\t<Code>{meta_dsl.esc_xml_text(r["code"])}</Code>\n')
    if r['desc'] == '':
        out.append(f'{indent}\t<Description/>\n')
    else:
        out.append(f'{indent}\t<Description>{meta_dsl.esc_xml_text(r["desc"])}</Description>\n')
    # Type sits between Description and IsFolder (characteristic kinds only).
    if r['type'] is not None and str(r['type']) == '':
        out.append(f'{indent}\t<Type/>\n')
    elif r['type']:
        out.append(f'{indent}\t<Type>\n')
        out.append(_capture_type_content(f'{indent}\t\t', str(r['type'])))
        out.append(f'{indent}\t</Type>\n')
    out.append(f'{indent}\t<IsFolder>{"true" if r["isFolder"] else "false"}</IsFolder>\n')
    if r['children']:
        out.append(f'{indent}\t<ChildItems>\n')
        for c in r['children']:
            emit_predef_item(out, c, f'{indent}\t\t', code_type)
        out.append(f'{indent}\t</ChildItems>\n')
    out.append(f'{indent}</Item>\n')


def build_predefined_xml(items, xsi_type, code_type):
    global cfg_prefix
    saved_prefix = cfg_prefix
    cfg_prefix = None
    try:
        out = [PREDEF_HEADER.format(xsi_type=xsi_type, version=format_version)]
        for it in items:
            emit_predef_item(out, it, '\t', code_type)
        out.append('</PredefinedData>\n')
        return ''.join(out)
    finally:
        cfg_prefix = saved_prefix


def emit_predef_account_flags(out, indent, tag, ref_kind, object_name, flag_names, true_set):
    if not flag_names:
        out.append(f'{indent}<{tag}/>\n')
        return
    true_names = {str(t) for t in (true_set or [])}
    out.append(f'{indent}<{tag}>\n')
    for fn in flag_names:
        v = 'true' if fn in true_names else 'false'
        out.append(f'{indent}\t<Flag ref="ChartOfAccounts.{object_name}.{ref_kind}.{fn}">{v}</Flag>\n')
    out.append(f'{indent}</{tag}>\n')


def emit_predef_account(out, val, indent, object_name, acct_flag_names,
                        ext_dim_flag_names, ext_dim_types_ref=''):
    g = predef_get
    name = str(g(val, ['name', 'имя']) or '')
    code_v = g(val, ['code', 'код'])
    code = str(code_v) if code_v is not None else ''
    has_desc = isinstance(val, dict) and ('description' in val or 'наименование' in val)
    desc_v = g(val, ['description', 'наименование'])
    desc = str(desc_v) if has_desc else split_camel_case(name)
    acct_type = str(g(val, ['accountType', 'видСчета', 'вид']) or '') or 'ActivePassive'
    off = 'true' if get_dsl_bool(val, ['offBalance', 'забалансовый'], False) else 'false'
    order = str(g(val, ['order', 'порядок']) or '')
    flags = g(val, ['flags', 'признаки'])
    subconto = g(val, ['subconto', 'extDimensionTypes', 'видыСубконто'])
    children = g(val, ['childItems', 'подчиненные'])

    out.append(f'{indent}<Item id="{new_uuid()}">\n')
    out.append(f'{indent}\t<Name>{meta_dsl.esc_xml_text(name)}</Name>\n')
    out.append(f'{indent}\t<Code/>\n' if not code
               else f'{indent}\t<Code>{meta_dsl.esc_xml_text(code)}</Code>\n')
    out.append(f'{indent}\t<Description/>\n' if desc == ''
               else f'{indent}\t<Description>{meta_dsl.esc_xml_text(desc)}</Description>\n')
    out.append(f'{indent}\t<AccountType>{acct_type}</AccountType>\n')
    out.append(f'{indent}\t<OffBalance>{off}</OffBalance>\n')
    out.append(f'{indent}\t<Order>{meta_dsl.esc_xml_text(order)}</Order>\n')
    emit_predef_account_flags(out, f'{indent}\t', 'AccountingFlags', 'AccountingFlag',
                              object_name, acct_flag_names, flags)

    sub_arr = list(subconto) if subconto else []
    if not sub_arr:
        out.append(f'{indent}\t<ExtDimensionTypes/>\n')
    else:
        out.append(f'{indent}\t<ExtDimensionTypes>\n')
        for sc in sub_arr:
            # String form "Kind | Flag1, Flag2" (flags after |, turnover=false);
            # object form {type, turnover?, flags?}.
            sc_turn_v = None
            sc_flags = None
            if isinstance(sc, str):
                if '|' in sc:
                    head, tail = sc.split('|', 1)
                    sc_type = head.strip()
                    sc_flags = [f.strip() for f in tail.split(',') if f.strip()]
                else:
                    sc_type = sc.strip()
            else:
                sc_type = str(g(sc, ['type', 'тип']) or '')
                sc_turn_v = g(sc, ['turnover', 'толькоОбороты', 'оборотный'])
                sc_flags = g(sc, ['flags', 'признаки'])
            # A bare value name is prefixed with the chart's characteristic-kind
            # reference; a dotted one only gets its type prefix resolved.
            if '.' not in sc_type:
                if ext_dim_types_ref:
                    sc_type = f'{ext_dim_types_ref}.{sc_type}'
            else:
                sc_type = resolve_type_prefix_syn(sc_type)
            # "turnover only" may arrive as a token inside flags — pull it out.
            sc_turn = 'true' if convert_to_dsl_bool(sc_turn_v, 'turnover', False) else 'false'
            sc_flags_real = []
            for f in (sc_flags or []):
                if str(f).strip().lower() in SUBCONTO_TURNOVER_TOKENS:
                    sc_turn = 'true'
                else:
                    sc_flags_real.append(f)
            out.append(f'{indent}\t\t<ExtDimensionType name="{esc_xml(sc_type)}">\n')
            out.append(f'{indent}\t\t\t<Turnover>{sc_turn}</Turnover>\n')
            emit_predef_account_flags(out, f'{indent}\t\t\t', 'AccountingFlags',
                                      'ExtDimensionAccountingFlag', object_name,
                                      ext_dim_flag_names, sc_flags_real)
            out.append(f'{indent}\t\t</ExtDimensionType>\n')
        out.append(f'{indent}\t</ExtDimensionTypes>\n')

    child_arr = list(children) if children else []
    if child_arr:
        out.append(f'{indent}\t<ChildItems>\n')
        for c in child_arr:
            emit_predef_account(out, c, f'{indent}\t\t', object_name, acct_flag_names,
                                ext_dim_flag_names, ext_dim_types_ref)
        out.append(f'{indent}\t</ChildItems>\n')
    out.append(f'{indent}</Item>\n')


def build_predefined_account_xml(items, object_name, acct_flag_names,
                                 ext_dim_flag_names, ext_dim_types_ref=''):
    global cfg_prefix
    saved_prefix = cfg_prefix
    cfg_prefix = None
    try:
        out = [PREDEF_HEADER.format(xsi_type='ChartOfAccountsPredefinedItems', version=format_version)]
        for it in items:
            emit_predef_account(out, it, '\t', object_name, acct_flag_names,
                                ext_dim_flag_names, ext_dim_types_ref)
        out.append('</PredefinedData>\n')
        return ''.join(out)
    finally:
        cfg_prefix = saved_prefix


def emit_predef_calc_type(out, val, indent):
    r = resolve_predef_item(val)
    apib = 'false'
    if not isinstance(val, str):
        if get_dsl_bool(val, ['actionPeriodIsBase', 'периодДействияБазовый'], False):
            apib = 'true'
    out.append(f'{indent}<Item id="{new_uuid()}">\n')
    out.append(f'{indent}\t<Name>{meta_dsl.esc_xml_text(r["name"])}</Name>\n')
    out.append(f'{indent}\t<Code/>\n' if not r['code']
               else f'{indent}\t<Code>{meta_dsl.esc_xml_text(r["code"])}</Code>\n')
    out.append(f'{indent}\t<Description/>\n' if r['desc'] == ''
               else f'{indent}\t<Description>{meta_dsl.esc_xml_text(r["desc"])}</Description>\n')
    out.append(f'{indent}\t<ActionPeriodIsBase>{apib}</ActionPeriodIsBase>\n')
    out.append(f'{indent}</Item>\n')


def build_predefined_calc_type_xml(items):
    global cfg_prefix
    saved_prefix = cfg_prefix
    cfg_prefix = None
    try:
        out = [PREDEF_HEADER.format(xsi_type='CalculationTypePredefinedItems', version=format_version)]
        for it in items:
            emit_predef_calc_type(out, it, '\t')
        out.append('</PredefinedData>\n')
        return ''.join(out)
    finally:
        cfg_prefix = saved_prefix


def ensure_ext_dir():
    os.makedirs(ext_dir, exist_ok=True)

if create_object_modules and obj_type in types_with_object_module:
    module_path = os.path.join(ext_dir, 'ObjectModule.bsl')
    if not os.path.isfile(module_path):
        ensure_ext_dir()
        write_utf8_bom(module_path, '')
        modules_created.append(module_path)

if create_object_modules and obj_type in types_with_manager_module:
    module_path = os.path.join(ext_dir, 'ManagerModule.bsl')
    if not os.path.isfile(module_path):
        ensure_ext_dir()
        write_utf8_bom(module_path, '')
        modules_created.append(module_path)

if create_object_modules and obj_type in types_with_value_manager_module:
    module_path = os.path.join(ext_dir, 'ValueManagerModule.bsl')
    if not os.path.isfile(module_path):
        ensure_ext_dir()
        write_utf8_bom(module_path, '')
        modules_created.append(module_path)

if create_object_modules and obj_type in types_with_record_set_module:
    module_path = os.path.join(ext_dir, 'RecordSetModule.bsl')
    if not os.path.isfile(module_path):
        ensure_ext_dir()
        write_utf8_bom(module_path, '')
        modules_created.append(module_path)

if obj_type in types_with_module:
    module_path = os.path.join(ext_dir, 'Module.bsl')
    if not os.path.isfile(module_path):
        ensure_ext_dir()
        write_utf8_bom(module_path, '')
        modules_created.append(module_path)

# CommonForm: an empty managed form and its module for form-compile / form-edit to fill.
# Existing files are never overwritten.
if obj_type == 'CommonForm':
    ensure_ext_dir()
    cf_form_xml_path = os.path.join(ext_dir, 'Form.xml')
    if not os.path.isfile(cf_form_xml_path):
        cf_form_ns = 'xmlns="http://v8.1c.ru/8.3/xcf/logform" xmlns:app="http://v8.1c.ru/8.2/managed-application/core" xmlns:cfg="http://v8.1c.ru/8.1/data/enterprise/current-config" xmlns:dcscor="http://v8.1c.ru/8.1/data-composition-system/core" xmlns:dcsset="http://v8.1c.ru/8.1/data-composition-system/settings" xmlns:ent="http://v8.1c.ru/8.1/data/enterprise" xmlns:lf="http://v8.1c.ru/8.2/managed-application/logform" xmlns:style="http://v8.1c.ru/8.1/data/ui/style" xmlns:sys="http://v8.1c.ru/8.1/data/ui/fonts/system" xmlns:v8="http://v8.1c.ru/8.1/data/core" xmlns:v8ui="http://v8.1c.ru/8.1/data/ui" xmlns:web="http://v8.1c.ru/8.1/data/ui/colors/web" xmlns:win="http://v8.1c.ru/8.1/data/ui/colors/windows" xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
        # The 2.21 Form header also carries the palette namespace — see the xmlns comment.
        if is_format_221:
            cf_form_ns = cf_form_ns.replace(
                ' xmlns:style=',
                ' xmlns:pal="http://v8.1c.ru/8.1/data/ui/colors/palette" xmlns:style=', 1)
        # The platform always writes xmlns:dcssch into the header, except in a compatibility
        # mode below 8.3.19 (there only when used; an empty scaffold does not use it).
        cf_rank = compat_mode_rank(compat_mode)
        if not (0 < cf_rank < 80319):
            cf_form_ns = cf_form_ns.replace(
                ' xmlns:dcsset=',
                ' xmlns:dcssch="http://v8.1c.ru/8.1/data-composition-system/schema" xmlns:dcsset=', 1)
        write_utf8_bom(cf_form_xml_path,
                       '<?xml version="1.0" encoding="UTF-8"?>\n'
                       f'<Form {cf_form_ns} version="{format_version}">\n'
                       '\t<AutoCommandBar name="ФормаКоманднаяПанель" id="-1">\n'
                       '\t\t<Autofill>true</Autofill>\n'
                       '\t</AutoCommandBar>\n'
                       '\t<ChildItems/>\n'
                       '</Form>\n')
        modules_created.append(cf_form_xml_path)
    cf_module_dir = os.path.join(ext_dir, 'Form')
    os.makedirs(cf_module_dir, exist_ok=True)
    cf_module_path = os.path.join(cf_module_dir, 'Module.bsl')
    if not os.path.isfile(cf_module_path):
        write_utf8_bom(cf_module_path, '')
        modules_created.append(cf_module_path)

# Special files
if obj_type == 'ExchangePlan':
    content_path = os.path.join(ext_dir, 'Content.xml')
    if not os.path.isfile(content_path):
        ensure_ext_dir()
        content_xml = f'<?xml version="1.0" encoding="UTF-8"?>\r\n<ExchangePlanContent xmlns="http://v8.1c.ru/8.3/xcf/extrnprops" xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" version="{format_version}"/>\r\n'
        write_utf8_bom(content_path, content_xml)
        modules_created.append(content_path)

if obj_type == 'BusinessProcess':
    flowchart_path = os.path.join(ext_dir, 'Flowchart.xml')
    if not os.path.isfile(flowchart_path):
        ensure_ext_dir()
        flowchart_xml = f'<?xml version="1.0" encoding="UTF-8"?>\r\n<Flowchart xmlns="http://v8.1c.ru/8.3/MDClasses" version="{format_version}"/>\r\n'
        write_utf8_bom(flowchart_path, flowchart_xml)
        modules_created.append(flowchart_path)

# --- ScheduledJob schedule (Ext/Schedule.xml) — only with the `schedule` key; the
# --- parameters were validated above, before any write.
if obj_type == 'ScheduledJob' and schedule_params:
    sp = schedule_params
    ensure_ext_dir()
    sched_path = os.path.join(ext_dir, 'Schedule.xml')
    sched_ns = ('xmlns="http://v8.1c.ru/8.3/xcf/extrnprops" '
                'xmlns:ent="http://v8.1c.ru/8.1/data/enterprise" '
                'xmlns:xs="http://www.w3.org/2001/XMLSchema" '
                'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"')
    sched_attrs = ' '.join([
        f'BeginDate="{sp["beginDate"]}"', f'EndDate="{sp["endDate"]}"',
        f'BeginTime="{sp["beginTime"]}"', f'EndTime="{sp["endTime"]}"',
        f'CompletionTime="{sp["completionTime"]}"',
        f'CompletionInterval="{sp["completionInterval"]}"',
        f'RepeatPeriodInDay="{sp["repeatPeriodInDay"]}"',
        f'RepeatPause="{sp["repeatPause"]}"',
        f'WeekDayInMonth="{sp["weekDayInMonth"]}"', f'DayInMonth="{sp["dayInMonth"]}"',
        f'WeeksPeriod="{sp["weeksPeriod"]}"',
        f'DaysRepeatPeriod="{sp["daysRepeatPeriod"]}"',
    ])
    sched_parts = [
        '<?xml version="1.0" encoding="UTF-8"?>\r\n',
        f'<JobSchedule {sched_ns} version="{format_version}">\r\n',
        f'\t<Schedule {sched_attrs}>\r\n',
    ]
    for tag, value in (('WeekDays', sp['weekDays']), ('Months', sp['months'])):
        sched_parts.append(f'\t\t<ent:{tag}>{value}</ent:{tag}>\r\n' if value
                           else f'\t\t<ent:{tag}/>\r\n')
    sched_parts.append('\t</Schedule>\r\n</JobSchedule>\r\n')
    write_utf8_bom(sched_path, ''.join(sched_parts))
    modules_created.append(sched_path)

# --- Predefined data (Ext/Predefined.xml). The root element depends on the
# --- object kind; an absent or empty `predefined` key writes no file at all.
predefined_items = list(defn.get('predefined') or [])
if predefined_items:
    predef_xml = None
    if obj_type == 'ChartOfAccounts':
        # Predefined ACCOUNTS have their own grammar: flags are expanded in the
        # order the chart declares them.
        af_names = [parse_attribute_shorthand(af)['name']
                    for af in (defn.get('accountingFlags') or [])]
        edf_names = [parse_attribute_shorthand(edf)['name']
                     for edf in (defn.get('extDimensionAccountingFlags') or [])]
        edt_ref = resolve_type_prefix_syn(str(defn['extDimensionTypes'])) \
            if defn.get('extDimensionTypes') else ''
        predef_xml = build_predefined_account_xml(predefined_items, obj_name,
                                                  af_names, edf_names, edt_ref)
    elif obj_type == 'ChartOfCalculationTypes':
        predef_xml = build_predefined_calc_type_xml(predefined_items)
    elif obj_type in PREDEF_ROOT_BY_TYPE:
        cat_code_type = str(defn['codeType']) if defn.get('codeType') else 'String'
        predef_xml = build_predefined_xml(predefined_items, PREDEF_ROOT_BY_TYPE[obj_type],
                                          cat_code_type)
    if predef_xml is not None:
        ensure_ext_dir()
        predef_path = os.path.join(ext_dir, 'Predefined.xml')
        write_utf8_bom(predef_path, predef_xml)
        modules_created.append(predef_path)

# ---------------------------------------------------------------------------
# 17. Register in Configuration.xml
# ---------------------------------------------------------------------------

config_xml_path = os.path.join(output_dir, 'Configuration.xml')

child_tag = obj_type


# Куда навык ставит новую запись в <ChildObjects> — настройка NEW_OBJECT_POSITION.
# Значения: end (по умолчанию) — после последнего объекта того же вида, так дописывает
# Конфигуратор; byName — по имени среди объектов того же вида (АПК:1108, стандарт требует
# алфавитного порядка в дереве).
# 1c-rules: источник правды — .dev.env NEW_OBJECT_POSITION (через tools/_common/dev_env.py,
# питон-двойник DevEnv.ps1); .v8-project.json остаётся запасным путём апстрима
# (databases[].newObjectPosition базы, чей configSrc охватывает каталог конфигурации,
# иначе корневое поле) — так же устроен SUPPORT_GUARD в tools/_shared/support_guard.py.
# Файл ищем от рабочего каталога вверх, каталог конфигурации — запасной путь.

def _find_v8_project(start_dir):
    d = start_dir
    for _ in range(20):
        if not d:
            break
        candidate = os.path.join(d, '.v8-project.json')
        if os.path.isfile(candidate):
            return candidate
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return None


def _norm_dir(path):
    # TrimEnd('\\', '/') поверх GetFullPath — сравнение префиксов каталогов.
    return os.path.abspath(path).rstrip('\\/')


def _get_new_object_position(cfg_dir):
    try:
        pos = (dev_env.get_value('NEW_OBJECT_POSITION') or '').strip()
        # Значение ЗАДАНО (непусто) → .dev.env решает, .v8-project.json ниже не спрашиваем.
        # Нераспознанное значение = документированный дефолт end, а не «как будто не задано»:
        # иначе опечатка молча уводила бы порядок в настройку запасного файла.
        # Пусто / ключа нет → '' от хелпера, и запасной путь апстрима остаётся в силе.
        if pos:
            return 'byName' if pos.lower() == 'byname' else 'end'
        pj = _find_v8_project(os.getcwd())
        if not pj and cfg_dir:
            pj = _find_v8_project(_norm_dir(cfg_dir))
        if not pj:
            return 'end'
        with open(pj, 'r', encoding='utf-8-sig') as fh:
            proj = json.load(fh)
        proj_dir = os.path.dirname(os.path.abspath(pj))
        cfg_full = _norm_dir(cfg_dir or '.')
        for db in (proj.get('databases') or []):
            src = db.get('configSrc')
            db_pos = db.get('newObjectPosition')
            if src and db_pos:
                src_full = _norm_dir(os.path.join(proj_dir, src))
                if cfg_full == src_full or cfg_full.startswith(src_full + os.sep):
                    return 'byName' if str(db_pos) == 'byName' else 'end'
        if str(proj.get('newObjectPosition') or '') == 'byName':
            return 'byName'
        return 'end'
    except Exception:  # noqa: BLE001 - сломанная настройка не должна ронять компиляцию
        return 'end'


# Виды, у которых порядок в дереве несёт смысл: автоматически их не упорядочиваем.
# CommonAttribute — исключение самого стандарта (#std467): у общих реквизитов-разделителей
# порядок в дереве задаёт порядок установки параметров сеанса. Subsystem и CommandGroup:
# пока они не перечислены в <SubsystemsOrder> / <GroupsOrder> файла Ext/CommandInterface.xml,
# порядок дерева задаёт порядок в интерфейсе, а платформа эти списки сама не заводит.
# Language исключён из осторожности, без замера: языков обычно один-два, и в типовых их
# порядок не алфавитный.
_ORDER_SENSITIVE_TYPES = ('CommonAttribute', 'Subsystem', 'CommandGroup', 'Language')


def _name_sort_key(name):
    """Пары «ранг+символ»: регистр не учитывается, подчёркивание раньше цифр, цифры раньше
    букв, буквы по кодам (латиница раньше кириллицы), ё на месте е. Культурные таблицы не
    используются — они разные на разных ОС и в разных рантаймах, а так сравнение одинаково
    везде."""
    import unicodedata
    key = []
    for ch in name.lower():
        if ch == 'ё':
            ch = 'е'
        category = unicodedata.category(ch)
        if category == 'Nd':
            key.append('1')
        elif category.startswith('L'):
            key.append('2')
        else:
            key.append('0')
        key.append(ch)
    return ''.join(key)


def _compare_metadata_names(a, b):
    """Равные ключи разводит ordinal-сравнение исходных строк. Возвращает -1 | 0 | 1."""
    key_a, key_b = _name_sort_key(a), _name_sort_key(b)
    if key_a < key_b:
        return -1
    if key_a > key_b:
        return 1
    if a < b:
        return -1
    if a > b:
        return 1
    return 0

# Канонический порядок видов в <ChildObjects>. Нужен, чтобы новая группа вида вставала на
# своё место: иначе платформа переставит её при первой же выгрузке и даст диф на ровном месте.
_CHILD_OBJECT_TYPES = (
    'Language', 'Subsystem', 'StyleItem', 'Style',
    'CommonPicture', 'SessionParameter', 'Role', 'CommonTemplate',
    'FilterCriterion', 'CommonModule', 'CommonAttribute', 'ExchangePlan',
    'XDTOPackage', 'WebService', 'HTTPService', 'WSReference',
    'EventSubscription', 'ScheduledJob', 'SettingsStorage', 'FunctionalOption',
    'FunctionalOptionsParameter', 'DefinedType', 'Bot', 'PaletteColor', 'CommonCommand', 'CommandGroup',
    'Constant', 'CommonForm', 'Catalog', 'Document',
    'DocumentNumerator', 'Sequence', 'DocumentJournal', 'Enum',
    'Report', 'DataProcessor', 'InformationRegister', 'AccumulationRegister',
    'ChartOfCharacteristicTypes', 'ChartOfAccounts', 'AccountingRegister',
    'ChartOfCalculationTypes', 'CalculationRegister',
    'BusinessProcess', 'Task', 'ExternalDataSource', 'IntegrationService',
)


def register_in_child_objects(parent_xml_path, parent_tag, child_tag, child_name):
    """Регистрация объекта в <ChildObjects> родительского XML.
    Возвращает исход: added | already | no-childobj | no-config."""
    if not os.path.isfile(parent_xml_path):
        return 'no-config'

    # DOM — только на чтение: найти ChildObjects и отсечь дубликат.
    md_ns = {'md': 'http://v8.1c.ru/8.3/MDClasses'}
    try:
        doc = etree.parse(parent_xml_path)
        child_objects = doc.find(f'.//md:{parent_tag}/md:ChildObjects', md_ns)
    except etree.XMLSyntaxError:
        child_objects = None
    if child_objects is None:
        return 'no-childobj'
    for e in child_objects.findall(f'md:{child_tag}', md_ns):
        if (e.text or '') == child_name:
            return 'already'

    # Правка по сырому тексту: сериализация DOM переписала бы файл целиком (регистр encoding,
    # `<a />` вместо `<a/>`, EOL), а текстовая вставка хранит его байт-в-байт — дельта ровно
    # в одну строку. Правим чужой файл, значит наследуем его стиль.
    with open(parent_xml_path, 'rb') as fh:
        config_content = fh.read().decode('utf-8-sig')
    eol = '\r\n' if '\r\n' in config_content else '\n'
    entry = f'<{child_tag}>{meta_dsl.esc_xml_text(child_name)}</{child_tag}>'

    block = re.search(r'(?s)<ChildObjects\s*>.*?</ChildObjects>', config_content)
    if not block:
        # Самозакрытый <ChildObjects/> раскрываем первой записью
        empty = re.search(r'<ChildObjects\s*/>', config_content)
        if not empty:
            return 'no-childobj'
        replacement = f'<ChildObjects>{eol}\t\t\t{entry}{eol}\t\t</ChildObjects>'
        write_text_keep_eol(parent_xml_path,
                            config_content[:empty.start()] + replacement + config_content[empty.end():])
        return 'added'

    # byName: перед первым объектом того же вида, чьё имя больше нового.
    # Виды с осмысленным порядком в дереве пропускаем — см. _ORDER_SENSITIVE_TYPES.
    if child_tag not in _ORDER_SENSITIVE_TYPES and \
            _get_new_object_position(os.path.dirname(os.path.abspath(parent_xml_path))) == 'byName':
        line_rx = re.compile(r'(?m)^([ \t]*)<' + re.escape(child_tag) + r'>([^<]*)</' + re.escape(child_tag) + r'>')
        for m in line_rx.finditer(config_content, block.start(), block.end()):
            if _compare_metadata_names(m.group(2), child_name) > 0:
                write_text_keep_eol(parent_xml_path,
                                    config_content[:m.start()] + m.group(1) + entry + eol
                                    + config_content[m.start():])
                return 'added'

    block_start, block_end = block.span()
    close_same = f'</{child_tag}>'
    last_same = config_content.rfind(close_same, block_start, block_end)
    if last_same >= 0:
        # После последнего объекта того же вида (группы по видам сохраняются)
        insert_at = last_same + len(close_same)
        write_text_keep_eol(parent_xml_path,
                            config_content[:insert_at] + f'{eol}\t\t\t{entry}' + config_content[insert_at:])
    else:
        # Группы своего вида ещё нет: ставим её в канонический порядок видов — перед первой
        # группой вида старше по _CHILD_OBJECT_TYPES. Дописать в конец блока нельзя: платформа
        # переставит группу при первой же выгрузке и даст диф на ровном месте.
        own_idx = _CHILD_OBJECT_TYPES.index(child_tag) if child_tag in _CHILD_OBJECT_TYPES else -1
        anchor = None
        if own_idx >= 0:
            type_rx = re.compile(r'(?m)^([ \t]*)<(\w+)>[^<]*</\2>')
            for tm in type_rx.finditer(config_content, block_start, block_end):
                other_idx = _CHILD_OBJECT_TYPES.index(tm.group(2)) if tm.group(2) in _CHILD_OBJECT_TYPES else -1
                if other_idx > own_idx:
                    anchor = tm
                    break
        if anchor:
            write_text_keep_eol(parent_xml_path,
                                config_content[:anchor.start()] + anchor.group(1) + entry + eol
                                + config_content[anchor.start():])
        else:
            # Видов старше в файле нет — новая строка перед </ChildObjects>,
            # отступ закрывающего тега переиспользуется
            close_at = config_content.rfind('</ChildObjects>', block_start, block_end)
            write_text_keep_eol(parent_xml_path,
                                config_content[:close_at] + f'\t{entry}{eol}\t\t' + config_content[close_at:])
    return 'added'


reg_result = register_in_child_objects(config_xml_path, 'Configuration', child_tag, obj_name)

# ---------------------------------------------------------------------------
# 18. Summary
# ---------------------------------------------------------------------------

attr_count = len(defn.get('attributes', []))
ts_count = 0
if defn.get('tabularSections'):
    ts_data = defn['tabularSections']
    if isinstance(ts_data, list):
        ts_count = len(ts_data)
    else:
        ts_count = len(ts_data)
dim_count = len(defn.get('dimensions', []))
res_count = len(defn.get('resources', []))
val_count = len(defn.get('values', []))
col_count = len(defn.get('columns', []))

print(f"[OK] {obj_type} '{obj_name}' compiled")
print(f'     UUID: {obj_uuid}')
print(f'     File: {main_xml_path}')

details = []
if attr_count > 0:
    details.append(f'Attributes: {attr_count}')
if ts_count > 0:
    details.append(f'TabularSections: {ts_count}')
if dim_count > 0:
    details.append(f'Dimensions: {dim_count}')
if res_count > 0:
    details.append(f'Resources: {res_count}')
if val_count > 0:
    details.append(f'Values: {val_count}')
if col_count > 0:
    details.append(f'Columns: {col_count}')

if details:
    print(f"     {', '.join(details)}")

for mc in modules_created:
    print(f'     Module: {mc}')

if reg_result == 'added':
    print(f'     Configuration.xml: <{child_tag}>{obj_name}</{child_tag}> added to ChildObjects')
elif reg_result == 'already':
    print(f'     Configuration.xml: <{child_tag}>{obj_name}</{child_tag}> already registered')
elif reg_result == 'no-childobj':
    print('WARNING: Configuration.xml found but <ChildObjects> not found', file=sys.stderr)
elif reg_result == 'no-config':
    print(f'     Configuration.xml: not found at {config_xml_path} (register manually)')

# Cross-reference hints
if std_attr_tail_hint:
    print(f'[HINT] {std_attr_tail_hint}')
if obj_type == 'AccountingRegister' and not defn.get('chartOfAccounts'):
    print('[HINT] AccountingRegister requires ChartOfAccounts reference:')
    print('       /meta-edit -Operation modify-property -Value "ChartOfAccounts=ChartOfAccounts.XXX"')
if obj_type == 'CalculationRegister' and not defn.get('chartOfCalculationTypes'):
    print('[HINT] CalculationRegister requires ChartOfCalculationTypes reference:')
    print('       /meta-edit -Operation modify-property -Value "ChartOfCalculationTypes=ChartOfCalculationTypes.XXX"')
if obj_type == 'BusinessProcess' and not defn.get('task'):
    print('[HINT] BusinessProcess requires Task reference:')
    print('       /meta-edit -Operation modify-property -Value "Task=Task.XXX"')
if obj_type == 'ChartOfAccounts':
    max_ext_dim = int(defn['maxExtDimensionCount']) if defn.get('maxExtDimensionCount') is not None else 0
    if max_ext_dim > 0 and not defn.get('extDimensionTypes'):
        print('[HINT] ChartOfAccounts with MaxExtDimensionCount>0 requires ExtDimensionTypes:')
        print('       /meta-edit -Operation modify-property -Value "ExtDimensionTypes=ChartOfCharacteristicTypes.XXX"')
