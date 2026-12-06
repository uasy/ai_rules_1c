#!/usr/bin/env python3
# role-compile v1.51 — Compile 1C role from JSON
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Synced with role-compile.ps1 v1.51 (upstream 7e66636): the canon lookup translates only Type
#        positions and matches synonyms/English names case-insensitively; plus the full rights tables of the
# platform, nested-kind and service-root expansion, the measured rights closure, the
# canonical order of <object>/<right>, dropping values equal to the role default, the
# format version of the configuration / external object, the ChildObjects registration
# (end / byName, canonical type order), the lenient DSL boolean reader and the JSON
# input diagnostics. Local: the support guard is tools/_shared/support_guard.py, an
# existing role is refused unless -Force, and NEW_OBJECT_POSITION comes from .dev.env.
"""Compile a new 1C role (metadata + Rights.xml) from a JSON definition."""

import argparse
import json
import os
import re
import sys
import uuid

from lxml import etree

# ============================================================
# Support guard (Ext/ParentConfigurations.bin) — see docs/support-manage.md
# Shared implementation: tools/_shared/support_guard.py (Python counterpart of the
# guard built into the PowerShell scripts — same .dev.env SUPPORT_GUARD key,
# .v8-project.json is documentation-only for this guard, see docs/db-manage.md).
# ============================================================
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "_shared"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "_common"))
import support_guard  # noqa: E402
import dev_env  # noqa: E402


MD_NS = "http://v8.1c.ru/8.3/MDClasses"
RIGHTS_NS = "http://v8.1c.ru/8.2/roles"
V8_NS = "http://v8.1c.ru/8.1/data/core"


# --- XML helpers ---

def esc_xml(value):
    """Escape an ATTRIBUTE value: & < > and the quote inside "..."."""
    return (str(value).replace('&', '&amp;').replace('<', '&lt;')
            .replace('>', '&gt;').replace('"', '&quot;'))


def esc_xml_text(value):
    """Escape ELEMENT TEXT: only & < >. The platform keeps quotes raw in text."""
    return str(value).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def localname(tag):
    return etree.QName(tag).localname if isinstance(tag, str) else None


def child_by_localname(parent, name):
    if parent is None:
        return None
    for child in parent:
        if localname(child.tag) == name:
            return child
    return None


def text_of_child(parent, name):
    node = child_by_localname(parent, name)
    return (node.text or '') if node is not None else ''


# --- Input JSON: BOM declares the encoding; without a BOM strict UTF-8 ---

def read_json_input_file(path):
    if not os.path.exists(path):
        print(f"[ERROR] Файл не найден: {path}", file=sys.stderr)
        sys.exit(1)
    if os.path.isdir(path):
        print(f"[ERROR] Ожидался JSON-файл, получен каталог: {path}", file=sys.stderr)
        sys.exit(1)
    with open(path, 'rb') as handle:
        raw = handle.read()
    if raw[:3] == b'\xef\xbb\xbf':
        return raw[3:].decode('utf-8')
    if raw[:2] == b'\xff\xfe':
        return raw[2:].decode('utf-16-le')
    if raw[:2] == b'\xfe\xff':
        return raw[2:].decode('utf-16-be')
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError as exc:
        print(f"[ERROR] {path} не является корректным UTF-8: {exc} — сохраните файл "
              f"в UTF-8 или добавьте BOM, если это UTF-16", file=sys.stderr)
        sys.exit(1)


def parse_json_input(text, source, expected=None, inline=False):
    if not text or not text.strip():
        print(f"[ERROR] Пустые входные данные в {source}", file=sys.stderr)
        sys.exit(1)
    try:
        return json.loads(text)
    except Exception as exc:  # noqa: BLE001 - a user JSON error is one clean line
        what = f"{source}: ожидается {expected}" if expected else f"Некорректный JSON в {source}"
        if inline:
            got = re.sub(r'\s+', ' ', text).strip()
            label = "получено"
            if not got:
                got = "(пусто)"
            elif len(got) > 60:
                label = "получено (первые 60 символов)"
                got = got[:60]
            what = f"{what}, {label}: {got}"
        print(f"[ERROR] {what} ({exc})", file=sys.stderr)
        sys.exit(1)


def to_dsl_bool(value, key, default):
    """true|да|истина|1 / false|нет|ложь|0 (case-insensitive); anything else is refused."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in ('true', 'да', 'истина', '1'):
            return True
        if normalized in ('false', 'нет', 'ложь', '0'):
            return False
    elif isinstance(value, (int, float)):
        if value == 1:
            return True
        if value == 0:
            return False
    shown = f'"{value}"' if isinstance(value, str) else str(value)
    print(f"[ERROR] {key} = {shown}: ожидается true или false", file=sys.stderr)
    sys.exit(1)


# --- Russian synonyms -> canonical English names ---

TYPE_ALIASES = {
    "Справочник": "Catalog",
    "Документ": "Document",
    "РегистрСведений": "InformationRegister",
    "РегистрНакопления": "AccumulationRegister",
    "РегистрБухгалтерии": "AccountingRegister",
    "РегистрРасчета": "CalculationRegister",
    "РегистрРасчёта": "CalculationRegister",
    "Константа": "Constant",
    "ПланСчетов": "ChartOfAccounts",
    "ПланВидовХарактеристик": "ChartOfCharacteristicTypes",
    "ПланВидовРасчета": "ChartOfCalculationTypes",
    "ПланВидовРасчёта": "ChartOfCalculationTypes",
    "ПланОбмена": "ExchangePlan",
    "БизнесПроцесс": "BusinessProcess",
    "Задача": "Task",
    "Обработка": "DataProcessor",
    "Отчет": "Report",
    "Отчёт": "Report",
    "ОбщаяФорма": "CommonForm",
    "ОбщаяКоманда": "CommonCommand",
    "Подсистема": "Subsystem",
    "КритерийОтбора": "FilterCriterion",
    "ЖурналДокументов": "DocumentJournal",
    "Последовательность": "Sequence",
    "ВебСервис": "WebService",
    "HTTPСервис": "HTTPService",
    "СервисИнтеграции": "IntegrationService",
    "ПараметрСеанса": "SessionParameter",
    "ОбщийРеквизит": "CommonAttribute",
    "Конфигурация": "Configuration",
    "ВнешнийИсточникДанных": "ExternalDataSource",
    # Types without rights in roles: the alias exists for the meaningful refusal.
    "Перечисление": "Enum",
    "ОбщийМодуль": "CommonModule",
    "ОпределяемыйТип": "DefinedType",
    "ОбщаяКартинка": "CommonPicture",
    "ОбщийМакет": "CommonTemplate",
    "Язык": "Language",
    "ФункциональнаяОпция": "FunctionalOption",
    "ПараметрФункциональныхОпций": "FunctionalOptionsParameter",
    "ПодпискаНаСобытие": "EventSubscription",
    "РегламентноеЗадание": "ScheduledJob",
    "ЭлементСтиля": "StyleItem",
    "ХранилищеНастроек": "SettingsStorage",
    "ПакетXDTO": "XDTOPackage",
    "WSСсылка": "WSReference",
    "Нумератор": "DocumentNumerator",
    # Nested
    "Реквизит": "Attribute",
    "СтандартныйРеквизит": "StandardAttribute",
    "ТабличнаяЧасть": "TabularSection",
    "Измерение": "Dimension",
    "Ресурс": "Resource",
    "Команда": "Command",
    "РеквизитАдресации": "AddressingAttribute",
}

RIGHT_ALIASES = {
    "Чтение": "Read",
    "Добавление": "Insert",
    "Изменение": "Update",
    "Удаление": "Delete",
    "Просмотр": "View",
    "Редактирование": "Edit",
    "ВводПоСтроке": "InputByString",
    "Проведение": "Posting",
    "ОтменаПроведения": "UndoPosting",
    "ИнтерактивноеДобавление": "InteractiveInsert",
    "ИнтерактивнаяПометкаУдаления": "InteractiveSetDeletionMark",
    "ИнтерактивноеСнятиеПометкиУдаления": "InteractiveClearDeletionMark",
    "ИнтерактивноеУдаление": "InteractiveDelete",
    "ИнтерактивноеУдалениеПомеченных": "InteractiveDeleteMarked",
    "ИнтерактивноеПроведение": "InteractivePosting",
    "ИнтерактивноеПроведениеНеоперативное": "InteractivePostingRegular",
    "ИнтерактивнаяОтменаПроведения": "InteractiveUndoPosting",
    "ИнтерактивноеИзменениеПроведенных": "InteractiveChangeOfPosted",
    "Использование": "Use",
    "Получение": "Get",
    "Установка": "Set",
    "Старт": "Start",
    "ИнтерактивныйСтарт": "InteractiveStart",
    "ИнтерактивнаяАктивация": "InteractiveActivate",
    "Выполнение": "Execute",
    "ИнтерактивноеВыполнение": "InteractiveExecute",
    "УправлениеИтогами": "TotalsControl",
    "Администрирование": "Administration",
    "АдминистрированиеДанных": "DataAdministration",
    "ТонкийКлиент": "ThinClient",
    "ВебКлиент": "WebClient",
    "ТолстыйКлиент": "ThickClient",
    "ВнешнееСоединение": "ExternalConnection",
    "Вывод": "Output",
    "СохранениеДанныхПользователя": "SaveUserData",
    "МобильныйКлиент": "MobileClient",
}


def _canon_map(aliases):
    """Casefolded alias -> canonical English name (Russian synonym or any case of it)."""
    table = {}
    for alias, canonical in aliases.items():
        table[alias.casefold()] = canonical
    for canonical in aliases.values():
        table[canonical.casefold()] = canonical
    return table


TYPE_NAMES_CANON = _canon_map(TYPE_ALIASES)
RIGHT_NAMES_CANON = _canon_map(RIGHT_ALIASES)


def translate_object_name(name):
    """Translate only the TYPE positions of an alternating Type.Name path.

    `Справочник.Контрагенты.Реквизит.ИНН` -> `Catalog.Контрагенты.Attribute.ИНН`.
    A name segment is never translated: an object or attribute called `Документ`
    must not become `Document`, or the node is not found / written under a foreign
    name (upstream v1.13/v1.51). Lookup is casefolded, as the PowerShell hashtable
    is case-insensitive.
    """
    parts = name.split('.')
    return '.'.join(TYPE_NAMES_CANON.get(part.casefold(), part) if index % 2 == 0 else part
                    for index, part in enumerate(parts))


def translate_right_name(name):
    return RIGHT_NAMES_CANON.get(name.casefold(), name)


# --- Known rights per object type (source: docs/1c-role-spec.md) ---

KNOWN_RIGHTS = {
    "Configuration": [
        "Administration", "DataAdministration", "UpdateDataBaseConfiguration",
        "ConfigurationExtensionsAdministration", "ActiveUsers", "EventLog", "ExclusiveMode",
        "ThinClient", "ThickClient", "WebClient", "MobileClient", "ExternalConnection",
        "Automation", "Output", "SaveUserData", "TechnicalSpecialistMode",
        "InteractiveOpenExtDataProcessors", "InteractiveOpenExtReports",
        "AnalyticsSystemClient", "CollaborationSystemInfoBaseRegistration",
        "MainWindowModeNormal", "MainWindowModeWorkplace",
        "MainWindowModeEmbeddedWorkplace", "MainWindowModeFullscreenWorkplace", "MainWindowModeKiosk",
    ],
    "Catalog": [
        "Read", "Insert", "Update", "Delete", "View", "Edit", "InputByString",
        "InteractiveInsert", "InteractiveSetDeletionMark", "InteractiveClearDeletionMark",
        "InteractiveDelete", "InteractiveDeleteMarked",
        "InteractiveDeletePredefinedData", "InteractiveSetDeletionMarkPredefinedData",
        "InteractiveClearDeletionMarkPredefinedData", "InteractiveDeleteMarkedPredefinedData",
        "ReadDataHistory", "ViewDataHistory", "UpdateDataHistory",
        "UpdateDataHistoryOfMissingData", "ReadDataHistoryOfMissingData",
        "UpdateDataHistorySettings", "UpdateDataHistoryVersionComment",
        "EditDataHistoryVersionComment", "SwitchToDataHistoryVersion",
    ],
    "Document": [
        "Read", "Insert", "Update", "Delete", "View", "Edit", "InputByString",
        "Posting", "UndoPosting",
        "InteractiveInsert", "InteractiveSetDeletionMark", "InteractiveClearDeletionMark",
        "InteractiveDelete", "InteractiveDeleteMarked",
        "InteractivePosting", "InteractivePostingRegular", "InteractiveUndoPosting",
        "InteractiveChangeOfPosted",
        "ReadDataHistory", "ViewDataHistory", "UpdateDataHistory",
        "UpdateDataHistoryOfMissingData", "ReadDataHistoryOfMissingData",
        "UpdateDataHistorySettings", "UpdateDataHistoryVersionComment",
        "EditDataHistoryVersionComment", "SwitchToDataHistoryVersion",
    ],
    "InformationRegister": [
        "Read", "Update", "View", "Edit", "TotalsControl",
        "ReadDataHistory", "ViewDataHistory", "UpdateDataHistory",
        "UpdateDataHistoryOfMissingData", "ReadDataHistoryOfMissingData",
        "UpdateDataHistorySettings", "UpdateDataHistoryVersionComment",
        "EditDataHistoryVersionComment", "SwitchToDataHistoryVersion",
    ],
    "AccumulationRegister": ["Read", "Update", "View", "Edit", "TotalsControl"],
    "AccountingRegister": ["Read", "Update", "View", "Edit", "TotalsControl"],
    "CalculationRegister": ["Read", "Update", "View", "Edit"],
    "Constant": [
        "Read", "Update", "View", "Edit",
        "ReadDataHistory", "ViewDataHistory", "UpdateDataHistory",
        "UpdateDataHistorySettings", "UpdateDataHistoryVersionComment",
        "EditDataHistoryVersionComment", "SwitchToDataHistoryVersion",
    ],
    "ChartOfAccounts": [
        "Read", "Insert", "Update", "Delete", "View", "Edit", "InputByString",
        "InteractiveInsert", "InteractiveSetDeletionMark", "InteractiveClearDeletionMark",
        "InteractiveDelete", "InteractiveDeleteMarked",
        "InteractiveDeletePredefinedData", "InteractiveSetDeletionMarkPredefinedData",
        "InteractiveClearDeletionMarkPredefinedData", "InteractiveDeleteMarkedPredefinedData",
        "ReadDataHistory", "ReadDataHistoryOfMissingData", "UpdateDataHistory",
        "UpdateDataHistoryOfMissingData", "UpdateDataHistorySettings",
        "UpdateDataHistoryVersionComment", "ViewDataHistory",
        "EditDataHistoryVersionComment", "SwitchToDataHistoryVersion",
    ],
    "ChartOfCharacteristicTypes": [
        "Read", "Insert", "Update", "Delete", "View", "Edit", "InputByString",
        "InteractiveInsert", "InteractiveSetDeletionMark", "InteractiveClearDeletionMark",
        "InteractiveDelete", "InteractiveDeleteMarked",
        "InteractiveDeletePredefinedData", "InteractiveSetDeletionMarkPredefinedData",
        "InteractiveClearDeletionMarkPredefinedData", "InteractiveDeleteMarkedPredefinedData",
        "ReadDataHistory", "ViewDataHistory", "UpdateDataHistory",
        "ReadDataHistoryOfMissingData", "UpdateDataHistoryOfMissingData",
        "UpdateDataHistorySettings", "UpdateDataHistoryVersionComment",
        "EditDataHistoryVersionComment", "SwitchToDataHistoryVersion",
    ],
    "ChartOfCalculationTypes": [
        "Read", "Insert", "Update", "Delete", "View", "Edit", "InputByString",
        "InteractiveInsert", "InteractiveSetDeletionMark", "InteractiveClearDeletionMark",
        "InteractiveDelete", "InteractiveDeleteMarked",
        "InteractiveDeletePredefinedData", "InteractiveSetDeletionMarkPredefinedData",
        "InteractiveClearDeletionMarkPredefinedData", "InteractiveDeleteMarkedPredefinedData",
        "ReadDataHistory", "ReadDataHistoryOfMissingData", "UpdateDataHistory",
        "UpdateDataHistoryOfMissingData", "UpdateDataHistorySettings",
        "UpdateDataHistoryVersionComment", "ViewDataHistory",
        "EditDataHistoryVersionComment", "SwitchToDataHistoryVersion",
    ],
    "ExchangePlan": [
        "Read", "Insert", "Update", "Delete", "View", "Edit", "InputByString",
        "InteractiveInsert", "InteractiveSetDeletionMark", "InteractiveClearDeletionMark",
        "InteractiveDelete", "InteractiveDeleteMarked",
        "ReadDataHistory", "ViewDataHistory", "UpdateDataHistory",
        "ReadDataHistoryOfMissingData", "UpdateDataHistoryOfMissingData",
        "UpdateDataHistorySettings", "UpdateDataHistoryVersionComment",
        "EditDataHistoryVersionComment", "SwitchToDataHistoryVersion",
    ],
    "BusinessProcess": [
        "Read", "Insert", "Update", "Delete", "View", "Edit", "InputByString",
        "Start", "InteractiveInsert", "InteractiveSetDeletionMark",
        "InteractiveClearDeletionMark", "InteractiveDelete", "InteractiveDeleteMarked",
        "InteractiveActivate", "InteractiveStart", "ReadDataHistory",
        "ReadDataHistoryOfMissingData", "UpdateDataHistory",
        "UpdateDataHistoryOfMissingData", "UpdateDataHistorySettings",
        "UpdateDataHistoryVersionComment", "ViewDataHistory",
        "EditDataHistoryVersionComment", "SwitchToDataHistoryVersion",
    ],
    "Task": [
        "Read", "Insert", "Update", "Delete", "View", "Edit", "InputByString",
        "Execute", "InteractiveInsert", "InteractiveSetDeletionMark",
        "InteractiveClearDeletionMark", "InteractiveDelete", "InteractiveDeleteMarked",
        "InteractiveActivate", "InteractiveExecute", "ReadDataHistory",
        "ReadDataHistoryOfMissingData", "UpdateDataHistory",
        "UpdateDataHistoryOfMissingData", "UpdateDataHistorySettings",
        "UpdateDataHistoryVersionComment", "ViewDataHistory",
        "EditDataHistoryVersionComment", "SwitchToDataHistoryVersion",
    ],
    "DataProcessor": ["Use", "View"],
    "Report": ["Use", "View"],
    "CommonForm": ["View"],
    "CommonCommand": ["View"],
    "Subsystem": ["View"],
    "FilterCriterion": ["View"],
    "DocumentJournal": ["Read", "View"],
    "Sequence": ["Read", "Update"],
    "WebService": ["Use"],
    "HTTPService": ["Use"],
    "IntegrationService": ["Use"],
    "SessionParameter": ["Get", "Set"],
    "CommonAttribute": ["View", "Edit"],
    "ExternalDataSource": [
        "Use", "Administration", "StandardAuthenticationChange",
        "SessionStandardAuthenticationChange", "SessionOSAuthenticationChange",
    ],
}

# Nested kinds (the next-to-last path segment) → allowed rights. Closed lists, taken
# from typical configurations and a role dump with rights across the whole editor tree.
NESTED_KIND_RIGHTS = {
    "Attribute": ["View", "Edit"],
    "StandardAttribute": ["View", "Edit"],
    "TabularSection": ["View", "Edit"],
    "StandardTabularSection": ["View", "Edit"],
    "Dimension": ["View", "Edit"],
    "Resource": ["View", "Edit"],
    "AccountingFlag": ["View", "Edit"],
    "ExtDimensionAccountingFlag": ["View", "Edit"],
    "AddressingAttribute": ["View", "Edit"],
    "Field": ["View", "Edit"],
    "Command": ["View"],
    "Subsystem": ["View"],
    "Operation": ["Use"],
    "Method": ["Use"],
    "IntegrationServiceChannel": ["Use"],
    "Recalculation": ["Read", "Update"],
    "Cube": ["Read", "View"],
    "DimensionTable": ["Read", "View"],
    "Function": ["Use", "View"],
    "Table": ["Read", "Insert", "Update", "Delete", "View", "Edit",
              "InputByString", "InteractiveInsert", "InteractiveDelete"],
}

# Kinds that exist only under one parent type: otherwise Catalog.Товары.Field.Цена
# would pass as a valid nested object.
KIND_OWNERS = {
    "Table": "ExternalDataSource",
    "Cube": "ExternalDataSource",
    "Function": "ExternalDataSource",
    "Field": "ExternalDataSource",
    "DimensionTable": "ExternalDataSource",
    "Recalculation": "CalculationRegister",
    "Operation": "WebService",
    "Method": "HTTPService",
    "IntegrationServiceChannel": "IntegrationService",
}

# A service right lives on a LEAF (URL-template method, operation, channel), never on
# the service itself: the root node is absent from every typical role and from the
# Configurator tree. A short `HTTPService.X: Use` expresses the intent and is expanded
# into leaves from the service metadata.
SERVICE_LEAVES = {
    "WebService": {"Dir": "WebServices", "Kinds": ["Operation"]},
    "HTTPService": {"Dir": "HTTPServices", "Kinds": ["URLTemplate", "Method"]},
    "IntegrationService": {"Dir": "IntegrationServices", "Kinds": ["IntegrationServiceChannel"]},
}

# The same kind under different parents has a different set: a register dimension is
# View + Edit, an external-data-source cube dimension is View only.
NESTED_KIND_RIGHTS_BY_TYPE = {
    "ExternalDataSource": {
        "Dimension": ["View"],
        "Resource": ["View"],
    },
}

# Types without rights in roles (they are absent from the role editor tree). The table
# does NOT drive behaviour — the missing KNOWN_RIGHTS entry does; here it is only the
# reason shown to the user.
NO_RIGHTS_TYPES = [
    "Enum", "CommonModule", "DefinedType", "CommonPicture", "CommonTemplate", "Language",
    "FunctionalOption", "FunctionalOptionsParameter", "EventSubscription", "ScheduledJob",
    "StyleItem", "Style", "SettingsStorage", "XDTOPackage", "WSReference", "DocumentNumerator",
]

# --- Presets (@view, @edit) ---

PRESETS = {
    "view": {
        "Catalog": ["Read", "View", "InputByString"],
        "ExchangePlan": ["Read", "View", "InputByString"],
        "Document": ["Read", "View", "InputByString"],
        "ChartOfAccounts": ["Read", "View", "InputByString"],
        "ChartOfCharacteristicTypes": ["Read", "View", "InputByString"],
        "ChartOfCalculationTypes": ["Read", "View", "InputByString"],
        "BusinessProcess": ["Read", "View", "InputByString"],
        "Task": ["Read", "View", "InputByString"],
        "InformationRegister": ["Read", "View"],
        "AccumulationRegister": ["Read", "View"],
        "AccountingRegister": ["Read", "View"],
        "CalculationRegister": ["Read", "View"],
        "Constant": ["Read", "View"],
        "DocumentJournal": ["Read", "View"],
        "Sequence": ["Read"],
        "CommonForm": ["View"],
        "CommonCommand": ["View"],
        "Subsystem": ["View"],
        "FilterCriterion": ["View"],
        "SessionParameter": ["Get"],
        "CommonAttribute": ["View"],
        "DataProcessor": ["Use", "View"],
        "Report": ["Use", "View"],
        "Configuration": ["ThinClient", "WebClient", "Output", "SaveUserData", "MainWindowModeNormal"],
    },
    "edit": {
        "Catalog": ["Read", "Insert", "Update", "Delete", "View", "Edit", "InputByString",
                    "InteractiveInsert", "InteractiveSetDeletionMark", "InteractiveClearDeletionMark"],
        "ExchangePlan": ["Read", "Insert", "Update", "Delete", "View", "Edit", "InputByString",
                         "InteractiveInsert", "InteractiveSetDeletionMark", "InteractiveClearDeletionMark"],
        "Document": ["Read", "Insert", "Update", "Delete", "View", "Edit", "InputByString",
                     "Posting", "UndoPosting", "InteractiveInsert", "InteractiveSetDeletionMark",
                     "InteractiveClearDeletionMark", "InteractivePosting", "InteractivePostingRegular",
                     "InteractiveUndoPosting", "InteractiveChangeOfPosted"],
        "ChartOfAccounts": ["Read", "Insert", "Update", "Delete", "View", "Edit", "InputByString",
                            "InteractiveInsert", "InteractiveSetDeletionMark", "InteractiveClearDeletionMark"],
        "ChartOfCharacteristicTypes": ["Read", "Insert", "Update", "Delete", "View", "Edit",
                                       "InputByString", "InteractiveInsert", "InteractiveSetDeletionMark",
                                       "InteractiveClearDeletionMark"],
        "ChartOfCalculationTypes": ["Read", "Insert", "Update", "Delete", "View", "Edit",
                                    "InputByString", "InteractiveInsert", "InteractiveSetDeletionMark",
                                    "InteractiveClearDeletionMark"],
        "BusinessProcess": ["Read", "Insert", "Update", "Delete", "View", "Edit", "InputByString",
                            "Start", "InteractiveInsert", "InteractiveSetDeletionMark",
                            "InteractiveClearDeletionMark", "InteractiveActivate", "InteractiveStart"],
        "Task": ["Read", "Insert", "Update", "Delete", "View", "Edit", "InputByString",
                 "Execute", "InteractiveInsert", "InteractiveSetDeletionMark",
                 "InteractiveClearDeletionMark", "InteractiveActivate", "InteractiveExecute"],
        "InformationRegister": ["Read", "Update", "View", "Edit"],
        "AccumulationRegister": ["Read", "Update", "View", "Edit"],
        "AccountingRegister": ["Read", "Update", "View", "Edit"],
        "Constant": ["Read", "Update", "View", "Edit"],
        "DocumentJournal": ["Read", "View"],
        "Sequence": ["Read", "Update"],
        "SessionParameter": ["Get", "Set"],
        "CommonAttribute": ["View", "Edit"],
    },
}

# --- Canonical order of rights and nodes (measured on the platform) ---

RIGHT_ORDER = {
    "AccountingRegister": ["Read", "Update", "View", "Edit", "TotalsControl"],
    "AccumulationRegister": ["Read", "Update", "View", "Edit", "TotalsControl"],
    "BusinessProcess": [
        "Read", "Insert", "Update", "Delete", "View", "InteractiveInsert", "Edit",
        "InteractiveDelete", "InteractiveSetDeletionMark", "InteractiveClearDeletionMark",
        "InteractiveDeleteMarked", "InputByString", "InteractiveActivate", "Start",
        "InteractiveStart", "ReadDataHistory", "ReadDataHistoryOfMissingData",
        "UpdateDataHistory", "UpdateDataHistoryOfMissingData", "UpdateDataHistorySettings",
        "UpdateDataHistoryVersionComment", "ViewDataHistory",
        "EditDataHistoryVersionComment", "SwitchToDataHistoryVersion",
    ],
    "CalculationRegister": ["Read", "Update", "View", "Edit"],
    "Catalog": [
        "Read", "Insert", "Update", "Delete", "View", "InteractiveInsert", "Edit",
        "InteractiveDelete", "InteractiveSetDeletionMark", "InteractiveClearDeletionMark",
        "InteractiveDeleteMarked", "InputByString", "InteractiveDeletePredefinedData",
        "InteractiveSetDeletionMarkPredefinedData", "InteractiveClearDeletionMarkPredefinedData",
        "InteractiveDeleteMarkedPredefinedData", "ReadDataHistory",
        "ReadDataHistoryOfMissingData", "UpdateDataHistory",
        "UpdateDataHistoryOfMissingData", "UpdateDataHistorySettings",
        "UpdateDataHistoryVersionComment", "ViewDataHistory",
        "EditDataHistoryVersionComment", "SwitchToDataHistoryVersion",
    ],
    "ChartOfAccounts": [
        "Read", "Insert", "Update", "Delete", "View", "InteractiveInsert", "Edit",
        "InteractiveDelete", "InteractiveSetDeletionMark", "InteractiveClearDeletionMark",
        "InteractiveDeleteMarked", "InputByString", "InteractiveDeletePredefinedData",
        "InteractiveSetDeletionMarkPredefinedData", "InteractiveClearDeletionMarkPredefinedData",
        "InteractiveDeleteMarkedPredefinedData", "ReadDataHistory",
        "ReadDataHistoryOfMissingData", "UpdateDataHistory",
        "UpdateDataHistoryOfMissingData", "UpdateDataHistorySettings",
        "UpdateDataHistoryVersionComment", "ViewDataHistory",
        "EditDataHistoryVersionComment", "SwitchToDataHistoryVersion",
    ],
    "ChartOfCalculationTypes": [
        "Read", "Insert", "Update", "Delete", "View", "InteractiveInsert", "Edit",
        "InteractiveDelete", "InteractiveSetDeletionMark", "InteractiveClearDeletionMark",
        "InteractiveDeleteMarked", "InputByString", "InteractiveDeletePredefinedData",
        "InteractiveSetDeletionMarkPredefinedData", "InteractiveClearDeletionMarkPredefinedData",
        "InteractiveDeleteMarkedPredefinedData", "ReadDataHistory",
        "ReadDataHistoryOfMissingData", "UpdateDataHistory",
        "UpdateDataHistoryOfMissingData", "UpdateDataHistorySettings",
        "UpdateDataHistoryVersionComment", "ViewDataHistory",
        "EditDataHistoryVersionComment", "SwitchToDataHistoryVersion",
    ],
    "ChartOfCharacteristicTypes": [
        "Read", "Insert", "Update", "Delete", "View", "InteractiveInsert", "Edit",
        "InteractiveDelete", "InteractiveSetDeletionMark", "InteractiveClearDeletionMark",
        "InteractiveDeleteMarked", "InputByString", "InteractiveDeletePredefinedData",
        "InteractiveSetDeletionMarkPredefinedData", "InteractiveClearDeletionMarkPredefinedData",
        "InteractiveDeleteMarkedPredefinedData", "ReadDataHistory",
        "ReadDataHistoryOfMissingData", "UpdateDataHistory",
        "UpdateDataHistoryOfMissingData", "UpdateDataHistorySettings",
        "UpdateDataHistoryVersionComment", "ViewDataHistory",
        "EditDataHistoryVersionComment", "SwitchToDataHistoryVersion",
    ],
    "CommonAttribute": ["View", "Edit"],
    "CommonCommand": ["View"],
    "CommonForm": ["View"],
    "Configuration": [
        "Administration", "DataAdministration", "UpdateDataBaseConfiguration",
        "ExclusiveMode", "ActiveUsers", "EventLog", "ThinClient", "WebClient",
        "MobileClient", "ThickClient", "ExternalConnection", "Automation",
        "TechnicalSpecialistMode", "CollaborationSystemInfoBaseRegistration",
        "MainWindowModeNormal", "MainWindowModeWorkplace", "MainWindowModeEmbeddedWorkplace",
        "MainWindowModeFullscreenWorkplace", "MainWindowModeKiosk", "AnalyticsSystemClient",
        "SaveUserData", "ConfigurationExtensionsAdministration",
        "InteractiveOpenExtDataProcessors", "InteractiveOpenExtReports", "Output",
    ],
    "Constant": [
        "Read", "Update", "View", "Edit", "ReadDataHistory", "UpdateDataHistory",
        "UpdateDataHistorySettings", "UpdateDataHistoryVersionComment", "ViewDataHistory",
        "EditDataHistoryVersionComment", "SwitchToDataHistoryVersion",
    ],
    "DataProcessor": ["Use", "View"],
    "Document": [
        "Read", "Insert", "Update", "Delete", "Posting", "UndoPosting", "View",
        "InteractiveInsert", "Edit", "InteractiveDelete", "InteractiveSetDeletionMark",
        "InteractiveClearDeletionMark", "InteractiveDeleteMarked", "InteractivePosting",
        "InteractivePostingRegular", "InteractiveUndoPosting", "InteractiveChangeOfPosted",
        "InputByString", "ReadDataHistory", "ReadDataHistoryOfMissingData",
        "UpdateDataHistory", "UpdateDataHistoryOfMissingData", "UpdateDataHistorySettings",
        "UpdateDataHistoryVersionComment", "ViewDataHistory",
        "EditDataHistoryVersionComment", "SwitchToDataHistoryVersion",
    ],
    "DocumentJournal": ["Read", "View"],
    "ExchangePlan": [
        "Read", "Insert", "Update", "Delete", "View", "InteractiveInsert", "Edit",
        "InteractiveDelete", "InteractiveSetDeletionMark", "InteractiveClearDeletionMark",
        "InteractiveDeleteMarked", "InputByString", "ReadDataHistory",
        "ReadDataHistoryOfMissingData", "UpdateDataHistory",
        "UpdateDataHistoryOfMissingData", "UpdateDataHistorySettings",
        "UpdateDataHistoryVersionComment", "ViewDataHistory",
        "EditDataHistoryVersionComment", "SwitchToDataHistoryVersion",
    ],
    "FilterCriterion": ["View"],
    "HTTPService": ["Use"],
    "InformationRegister": [
        "Read", "Update", "View", "Edit", "TotalsControl", "ReadDataHistory",
        "ReadDataHistoryOfMissingData", "UpdateDataHistory",
        "UpdateDataHistoryOfMissingData", "UpdateDataHistorySettings",
        "UpdateDataHistoryVersionComment", "ViewDataHistory",
        "EditDataHistoryVersionComment", "SwitchToDataHistoryVersion",
    ],
    "IntegrationService": ["Use"],
    "Report": ["Use", "View"],
    "Sequence": ["Read", "Update"],
    "SessionParameter": ["Get", "Set"],
    "Subsystem": ["View"],
    "Task": [
        "Read", "Insert", "Update", "Delete", "View", "InteractiveInsert", "Edit",
        "InteractiveDelete", "InteractiveSetDeletionMark", "InteractiveClearDeletionMark",
        "InteractiveDeleteMarked", "InputByString", "InteractiveActivate", "Execute",
        "InteractiveExecute", "ReadDataHistory", "ReadDataHistoryOfMissingData",
        "UpdateDataHistory", "UpdateDataHistoryOfMissingData", "UpdateDataHistorySettings",
        "UpdateDataHistoryVersionComment", "ViewDataHistory",
        "EditDataHistoryVersionComment", "SwitchToDataHistoryVersion",
    ],
    "WebService": ["Use"],
}

NESTED_RIGHT_ORDER = {
    "AccountingFlag": ["View", "Edit"],
    "AddressingAttribute": ["View", "Edit"],
    "Attribute": ["View", "Edit"],
    "Command": ["View"],
    "Dimension": ["View", "Edit"],
    "ExtDimensionAccountingFlag": ["View", "Edit"],
    "IntegrationServiceChannel": ["Use"],
    "Method": ["Use"],
    "Operation": ["Use"],
    "Recalculation": ["Read", "Update"],
    "Resource": ["View", "Edit"],
    "StandardAttribute": ["View", "Edit"],
    "StandardTabularSection": ["View", "Edit"],
    "Subsystem": ["View"],
    "TabularSection": ["View", "Edit"],
}

# Metadata object directories — needed to read the uuid and order <object>.
TYPE_DIRS = {
    "Catalog": "Catalogs", "Document": "Documents", "DocumentJournal": "DocumentJournals",
    "Sequence": "Sequences", "Constant": "Constants", "Report": "Reports",
    "DataProcessor": "DataProcessors", "InformationRegister": "InformationRegisters",
    "AccumulationRegister": "AccumulationRegisters",
    "AccountingRegister": "AccountingRegisters",
    "CalculationRegister": "CalculationRegisters",
    "ChartOfAccounts": "ChartsOfAccounts",
    "ChartOfCharacteristicTypes": "ChartsOfCharacteristicTypes",
    "ChartOfCalculationTypes": "ChartsOfCalculationTypes",
    "ExchangePlan": "ExchangePlans", "BusinessProcess": "BusinessProcesses",
    "Task": "Tasks", "Subsystem": "Subsystems", "CommonForm": "CommonForms",
    "CommonCommand": "CommonCommands", "CommonAttribute": "CommonAttributes",
    "FilterCriterion": "FilterCriteria", "SessionParameter": "SessionParameters",
    "WebService": "WebServices", "HTTPService": "HTTPServices",
    "IntegrationService": "IntegrationServices", "ExternalDataSource": "ExternalDataSources",
}

# --- Measured rights dependencies ---

RIGHT_DEPS = {
    "Delete": ["Read"],
    "Edit": ["Read", "Update", "View"],
    "EditDataHistoryVersionComment": ["Read", "ReadDataHistory", "UpdateDataHistoryVersionComment", "View"],
    "Execute": ["Read", "Update"],
    "InputByString": ["Read", "View"],
    "Insert": ["Read"],
    "InteractiveActivate": ["Read", "Update"],
    "InteractiveChangeOfPosted": ["Edit", "Read", "Update", "View"],
    "InteractiveClearDeletionMark": ["Edit", "Read", "Update", "View"],
    "InteractiveClearDeletionMarkPredefinedData": ["Edit", "InteractiveClearDeletionMark", "Read", "Update", "View"],
    "InteractiveDelete": ["Delete", "Edit", "Read", "Update", "View"],
    "InteractiveDeleteMarked": ["Delete", "Edit", "Read", "Update", "View"],
    "InteractiveDeleteMarkedPredefinedData": ["Delete", "Edit", "InteractiveDeleteMarked", "Read", "Update", "View"],
    "InteractiveDeletePredefinedData": ["Delete", "Edit", "InteractiveDelete", "Read", "Update", "View"],
    "InteractiveExecute": ["Execute", "Read", "Update"],
    "InteractiveInsert": ["Edit", "Insert", "Read", "Update", "View"],
    "InteractivePosting": ["Edit", "Posting", "Read", "Update", "View"],
    "InteractivePostingRegular": ["Edit", "InteractivePosting", "Posting", "Read", "Update", "View"],
    "InteractiveSetDeletionMark": ["Edit", "Read", "Update", "View"],
    "InteractiveSetDeletionMarkPredefinedData": ["Edit", "InteractiveSetDeletionMark", "Read", "Update", "View"],
    "InteractiveStart": ["Read", "Start", "Update"],
    "InteractiveUndoPosting": ["Edit", "Read", "UndoPosting", "Update", "View"],
    "Posting": ["Read", "Update"],
    "ReadDataHistory": ["Read"],
    "ReadDataHistoryOfMissingData": ["Read", "ReadDataHistory"],
    "Start": ["Read", "Update"],
    "SwitchToDataHistoryVersion": ["Read", "View"],
    "UndoPosting": ["Read", "Update"],
    "Update": ["Read"],
    "UpdateDataHistory": ["Read", "ReadDataHistory"],
    "UpdateDataHistoryOfMissingData": ["Read", "ReadDataHistory", "ReadDataHistoryOfMissingData", "UpdateDataHistory"],
    "UpdateDataHistoryVersionComment": ["Read", "ReadDataHistory"],
    "View": ["Read"],
    "ViewDataHistory": ["Read", "ReadDataHistory", "View"],
}

RIGHT_DEPS_BY_TYPE = {
    "ChartOfAccounts": {
        "ReadDataHistory": [],
        "ReadDataHistoryOfMissingData": ["ReadDataHistory"],
        "UpdateDataHistory": ["ReadDataHistory"],
        "UpdateDataHistoryOfMissingData": ["ReadDataHistory", "ReadDataHistoryOfMissingData", "UpdateDataHistory"],
        "UpdateDataHistoryVersionComment": ["ReadDataHistory"],
    },
    "DataProcessor": {"View": ["Use"]},
    "InformationRegister": {
        "UpdateDataHistoryOfMissingData": ["Read", "ReadDataHistory", "UpdateDataHistory"],
    },
    "Report": {"View": ["Use"]},
}

CONFIGURATION_LEGACY_DEPS = [
    "AnalyticsSystemClient", "MainWindowModeEmbeddedWorkplace",
    "MainWindowModeFullscreenWorkplace", "MainWindowModeKiosk",
    "MainWindowModeNormal", "MainWindowModeWorkplace",
]
CONFIGURATION_LEGACY_RANK = 218

ATTRIBUTE_KINDS = [
    "Attribute", "StandardAttribute", "TabularSection", "StandardTabularSection",
    "Dimension", "Resource", "AccountingFlag", "ExtDimensionAccountingFlag",
    "AddressingAttribute",
]


# --- Name helpers ---

def get_object_type(object_name):
    dot = object_name.find('.')
    return object_name if dot < 0 else object_name[:dot]


def is_nested_object(object_name):
    return len(object_name.split('.')) >= 3


def get_nested_kind(object_name):
    parts = object_name.split('.')
    if len(parts) < 3:
        return None
    return parts[-2]


def get_nested_rights(object_type, kind):
    by_type = NESTED_KIND_RIGHTS_BY_TYPE.get(object_type)
    if by_type and kind in by_type:
        return list(by_type[kind])
    if kind in NESTED_KIND_RIGHTS:
        return list(NESTED_KIND_RIGHTS[kind])
    return None


def find_similar(needle, haystack):
    needle_lower = needle.lower()
    return [item for item in haystack
            if needle_lower in item.lower() or item.lower() in needle_lower][:3]


def resolve_preset(object_type, preset_name):
    preset = preset_name.lstrip('@')
    if preset not in PRESETS:
        print(f"WARNING: неизвестный пресет '@{preset}'. Известны: @view, @edit", file=sys.stderr)
        return []
    type_map = PRESETS[preset]
    if object_type not in type_map:
        available = [f"@{key}" for key in PRESETS if object_type in PRESETS[key]]
        avail_str = ', '.join(available) if available else 'нет'
        print(f"WARNING: пресет '@{preset}' не определён для типа '{object_type}'. "
              f"Доступны: {avail_str}", file=sys.stderr)
        return []
    return list(type_map[object_type])


def validate_object_name(object_name, errors):
    object_type = get_object_type(object_name)
    if object_type not in KNOWN_RIGHTS:
        if object_type in NO_RIGHTS_TYPES:
            errors.append(f"{object_name}: тип '{object_type}' не имеет прав в роли — "
                          f"уберите объект из списка")
        else:
            similar = find_similar(object_type, list(KNOWN_RIGHTS))
            sug = f" Возможно: {', '.join(similar)}?" if similar else ""
            errors.append(f"{object_name}: неизвестный тип объекта '{object_type}'.{sug}")
        return False
    if is_nested_object(object_name):
        kind = get_nested_kind(object_name)
        owner = KIND_OWNERS.get(kind)
        if owner and object_type != owner:
            errors.append(f"{object_name}: вид '{kind}' бывает только у {owner}")
            return False
        if get_nested_rights(object_type, kind) is None:
            errors.append(f"{object_name}: неизвестный вид вложенности '{kind}'")
            return False
    return True


def validate_right_name(object_name, right_name, errors):
    object_type = get_object_type(object_name)
    if object_type not in KNOWN_RIGHTS:
        return False
    if is_nested_object(object_name):
        kind = get_nested_kind(object_name)
        valid_nested = get_nested_rights(object_type, kind)
        if valid_nested is None:
            return False
        if right_name not in valid_nested:
            errors.append(f"{object_name}: право '{right_name}' недопустимо для вида "
                          f"'{kind}' (допустимо: {', '.join(valid_nested)})")
            return False
        return True
    valid_rights = KNOWN_RIGHTS[object_type]
    if right_name not in valid_rights:
        suggestions = find_similar(right_name, valid_rights)
        sug_str = f" Возможно: {', '.join(suggestions)}?" if suggestions else ""
        errors.append(f"{object_name}: право '{right_name}' не существует у типа "
                      f"'{object_type}'.{sug_str}")
        return False
    return True


def resolve_text_from_file(value, base_dir):
    """`@path` in an RLS condition / template body / synonym is read from the file."""
    value = '' if value is None else str(value)
    if not value.startswith('@'):
        return value
    file_path = value[1:]
    if os.path.isabs(file_path):
        candidates = [file_path]
    else:
        candidates = [os.path.join(base_dir, file_path), os.path.join(os.getcwd(), file_path)]
    for candidate in candidates:
        if os.path.exists(candidate):
            with open(candidate, 'r', encoding='utf-8-sig') as handle:
                return handle.read().rstrip()
    print(f"Файл значения не найден: {file_path} (искали: {', '.join(candidates)})",
          file=sys.stderr)
    sys.exit(1)


# --- Service roots: expand to leaves ---

_service_meta_cache = {}
_is_default_role = None


def get_service_meta(object_type, service_name, config_root):
    key = f"{object_type}.{service_name}"
    if key in _service_meta_cache:
        return _service_meta_cache[key]
    spec = SERVICE_LEAVES[object_type]
    xml_path = os.path.join(config_root, spec['Dir'], f"{service_name}.xml")
    result = {'Path': xml_path, 'Found': False, 'Adopted': False, 'Leaves': []}
    if os.path.isfile(xml_path):
        try:
            root = etree.parse(xml_path, etree.XMLParser(remove_blank_text=False)).getroot()
            service_root = None
            for child in root:
                if localname(child.tag) == object_type:
                    service_root = child
                    break
            if service_root is not None:
                result['Found'] = True
                properties = child_by_localname(service_root, 'Properties')
                if properties is not None:
                    belonging = text_of_child(properties, 'ObjectBelonging')
                    result['Adopted'] = belonging == 'Adopted'
                level = [(service_root, f"{object_type}.{service_name}")]
                for kind in spec['Kinds']:
                    next_level = []
                    for node, node_name in level:
                        child_objects = child_by_localname(node, 'ChildObjects')
                        if child_objects is None:
                            continue
                        for child in child_objects:
                            if localname(child.tag) != kind:
                                continue
                            props = child_by_localname(child, 'Properties')
                            if props is None:
                                continue
                            name = text_of_child(props, 'Name')
                            if name:
                                next_level.append((child, f"{node_name}.{kind}.{name}"))
                    level = next_level
                result['Leaves'] = [name for _, name in level]
        except Exception:  # noqa: BLE001 - broken XML → nothing to expand; the refusal follows
            pass
    _service_meta_cache[key] = result
    return result


def service_leaf_hint(object_type, service_name):
    if object_type == "HTTPService":
        return f"{object_type}.{service_name}.URLTemplate.<Шаблон>.Method.<Метод>: Use"
    if object_type == "WebService":
        return f"{object_type}.{service_name}.Operation.<Операция>: Use"
    return f"{object_type}.{service_name}.IntegrationServiceChannel.<Канал>: Use"


def test_default_role(config_root, name):
    global _is_default_role
    if _is_default_role is not None:
        return _is_default_role
    _is_default_role = False
    cfg_path = os.path.join(config_root, "Configuration.xml")
    if os.path.isfile(cfg_path):
        with open(cfg_path, 'r', encoding='utf-8-sig') as handle:
            text = handle.read()
        if '<ConfigurationExtensionPurpose>' in text:
            match = re.search(r'(?s)<DefaultRoles>(.*?)</DefaultRoles>', text)
            if match:
                _is_default_role = re.search(
                    re.escape(f"Role.{name}") + r'\s*<', match.group(1)) is not None
    return _is_default_role


def expand_service_entry(parsed, config_root, role_name, errors):
    obj_name = parsed['Name']
    object_type = get_object_type(obj_name)
    if object_type not in SERVICE_LEAVES:
        return [parsed]
    parts = obj_name.split('.')
    if len(parts) < 2:
        return [parsed]
    service_name = parts[1]
    meta = get_service_meta(object_type, service_name, config_root)
    if meta['Adopted'] and test_default_role(config_root, role_name):
        errors.append(
            f"{obj_name}: '{role_name}' — основная роль расширения (входит в DefaultRoles), "
            f"а {object_type}.{service_name} заимствован; назначать права на заимствованные "
            f"объекты основными ролями расширения платформа запрещает. Заведите отдельную "
            f"роль и не включайте её в основные.")
        return []
    if len(parts) > 2:
        # A full leaf path was given explicitly — nothing to expand.
        return [parsed]
    hint = service_leaf_hint(object_type, service_name)
    if not meta['Found']:
        errors.append(
            f"{obj_name}: метаданные сервиса не найдены ({meta['Path']}); право на сервис "
            f"целиком платформа игнорирует — укажите листья явно: {hint}")
        return []
    if not meta['Leaves']:
        errors.append(
            f"{obj_name}: у сервиса нет ни одного вложенного объекта, раскрывать нечего; "
            f"право на сервис целиком платформа игнорирует. Для заимствованного сервиса "
            f"заимствуйте нужные методы, затем: {hint}")
        return []
    expanded = [{'Name': leaf, 'Rights': parsed['Rights']} for leaf in meta['Leaves']]
    print(f"     {obj_name} -> раскрыт (вложенных объектов: {len(expanded)})")
    return expanded


# --- uuid lookup and canonical order ---

def get_rights_object_uuid(object_name, config_root):
    parts = object_name.split('.')
    if parts[0] == 'Configuration':
        cfg_path = os.path.join(config_root, "Configuration.xml")
        if not os.path.isfile(cfg_path):
            return None
        with open(cfg_path, 'r', encoding='utf-8-sig') as handle:
            head = handle.read()
        match = re.search(r'<Configuration uuid="([0-9a-fA-F-]+)"', head, re.IGNORECASE)
        return match.group(1) if match else None
    directory = TYPE_DIRS.get(parts[0])
    if not directory or len(parts) < 2:
        return None
    owner_path = os.path.join(config_root, directory, f"{parts[1]}.xml")
    index = 2
    while len(parts) > index + 1 and parts[index] == 'Subsystem':
        owner_path = os.path.join(
            os.path.dirname(owner_path),
            os.path.splitext(os.path.basename(owner_path))[0],
            "Subsystems", f"{parts[index + 1]}.xml")
        index += 2
    if not os.path.isfile(owner_path):
        return None
    try:
        root = etree.parse(owner_path, etree.XMLParser(remove_blank_text=False)).getroot()
    except Exception:  # noqa: BLE001
        return None
    node = None
    for child in root:
        if isinstance(child.tag, str):
            node = child
            break
    if node is None:
        return None
    while index + 1 < len(parts):
        kind = parts[index]
        name = parts[index + 1]
        child_objects = child_by_localname(node, 'ChildObjects')
        found = None
        if child_objects is not None:
            for child in child_objects:
                if localname(child.tag) != kind:
                    continue
                props = child_by_localname(child, 'Properties')
                if props is not None and text_of_child(props, 'Name') == name:
                    found = child
                    break
        if found is None:
            return None
        node = found
        index += 2
    return node.get('uuid') or None


def test_standard_kind(object_name):
    parts = object_name.split('.')
    if len(parts) < 3:
        return False
    return parts[-2].startswith("Standard")


def sort_objects_by_uuid(objects, config_root):
    known, unknown = [], []
    for obj in objects:
        object_uuid = get_rights_object_uuid(obj['Name'], config_root)
        if object_uuid:
            known.append((object_uuid, obj))
        else:
            if not test_standard_kind(obj['Name']):
                print(f"[role-compile] {obj['Name']}: объект не найден в выгрузке, uuid "
                      f"неизвестен — узел записан в конец (платформа переставит его при "
                      f"первой выгрузке)", file=sys.stderr)
            unknown.append(obj)
    known.sort(key=lambda pair: pair[0])
    return [obj for _, obj in known] + unknown


def sort_rights_canonical(object_name, rights):
    parts = object_name.split('.')
    order = NESTED_RIGHT_ORDER.get(parts[-2]) if len(parts) >= 3 else RIGHT_ORDER.get(parts[0])
    if not order:
        return rights
    by_name = {}
    for right in rights:
        by_name.setdefault(right['Name'], right)
    result = []
    for name in order:
        if name in by_name:
            result.append(by_name.pop(name))
    for right in rights:
        if right['Name'] in by_name:
            result.append(right)
            by_name.pop(right['Name'], None)
    return result


def get_default_right_value(object_name, set_for_new_objects, set_for_attributes_by_default):
    parts = object_name.split('.')
    if len(parts) < 3:
        return set_for_new_objects
    if parts[0] == 'ExternalDataSource':
        return "false"
    if parts[-2] in ATTRIBUTE_KINDS:
        return set_for_attributes_by_default
    return "false"


def close_rights_dependencies(object_name, rights, format_rank):
    parts = object_name.split('.')
    nested = len(parts) >= 3
    object_type = parts[0]
    allowed = (get_nested_rights(object_type, get_nested_kind(object_name))
               if nested else KNOWN_RIGHTS.get(object_type))
    if not allowed:
        return {'Rights': rights, 'Added': []}
    have = {}
    for right in rights:
        have.setdefault(right['Name'], dict(right))
    by_type = RIGHT_DEPS_BY_TYPE.get(object_type)
    added = []

    def deps_for(name):
        if by_type and name in by_type:
            return by_type[name]
        return RIGHT_DEPS.get(name)

    queue = [name for name, right in have.items() if right['Value'] == "true"]
    while queue:
        name = queue.pop(0)
        need = deps_for(name)
        if need is None:
            continue
        for dep in need:
            if dep not in allowed:
                continue
            if dep in have:
                if have[dep]['Value'] != "true":
                    have[dep]['Value'] = "true"
                    added.append(dep)
                    queue.append(dep)
                continue
            have[dep] = {'Name': dep, 'Value': "true", 'Condition': None}
            added.append(dep)
            queue.append(dep)

    deny_queue = [name for name, right in have.items() if right['Value'] != "true"]
    while deny_queue:
        name = deny_queue.pop(0)
        for candidate in allowed:
            if candidate == name:
                continue
            need = deps_for(candidate)
            if not need or name not in need:
                continue
            if candidate in have:
                continue
            have[candidate] = {'Name': candidate, 'Value': "false", 'Condition': None}
            added.append(candidate)
            deny_queue.append(candidate)

    if object_type == 'Configuration' and format_rank <= CONFIGURATION_LEGACY_RANK and have:
        for dep in CONFIGURATION_LEGACY_DEPS:
            if dep in have:
                continue
            have[dep] = {'Name': dep, 'Value': "true", 'Condition': None}
            added.append(dep)
    return {'Rights': list(have.values()), 'Added': added}


# --- Format version ---

def detect_format_version(directory):
    current = directory
    while current:
        ext_path = current + '.xml'
        if os.path.isfile(ext_path):
            with open(ext_path, 'r', encoding='utf-8-sig') as handle:
                head = handle.read(2000)
            match = re.search(r'<MetaDataObject[^>]+version="(\d+\.\d+)"', head)
            if re.search(r'<(ExternalDataProcessor|ExternalReport)[ >]', head) and match:
                return match.group(1)
        cfg_path = os.path.join(current, "Configuration.xml")
        if os.path.isfile(cfg_path):
            with open(cfg_path, 'r', encoding='utf-8-sig') as handle:
                head = handle.read(2000)
            match = re.search(r'<MetaDataObject[^>]+version="(\d+\.\d+)"', head)
            if match:
                return match.group(1)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return "2.17"


def get_format_rank(version):
    match = re.match(r'^(\d+)\.(\d+)$', version or '')
    if not match:
        return 0
    return int(match.group(1)) * 100 + int(match.group(2))


# --- Parse one object entry ---

def parse_object_entry(entry, errors):
    if isinstance(entry, str):
        colon = entry.find(':')
        if colon < 0:
            print(f"WARNING: некорректная строка '{entry}' — ожидается 'Объект.Имя: @пресет' "
                  f"или 'Объект.Имя: Право1, Право2'", file=sys.stderr)
            return None
        object_name = translate_object_name(entry[:colon].strip())
        rights_str = entry[colon + 1:].strip()
        if not validate_object_name(object_name, errors):
            return None
        object_type = get_object_type(object_name)
        if rights_str.startswith('@'):
            right_names = resolve_preset(object_type, rights_str)
        else:
            right_names = [translate_right_name(part.strip())
                           for part in re.split(r',\s*', rights_str) if part.strip()]
            for right_name in right_names:
                validate_right_name(object_name, right_name, errors)
        rights = [{'Name': name, 'Value': "true", 'Condition': None}
                  for name in right_names]
        return {'Name': object_name, 'Rights': rights}

    if not isinstance(entry, dict):
        print(f"WARNING: запись объекта должна быть строкой или объектом, получено: "
              f"{entry!r}", file=sys.stderr)
        return None
    raw_name = entry.get('name')
    object_name = translate_object_name('' if raw_name is None else str(raw_name))
    if not object_name:
        print("WARNING: в записи объекта нет поля 'name'", file=sys.stderr)
        return None
    if not validate_object_name(object_name, errors):
        return None
    object_type = get_object_type(object_name)
    rights_map = {}

    if entry.get('preset'):
        for right_name in resolve_preset(object_type, str(entry['preset'])):
            rights_map[right_name] = {'Value': "true", 'Condition': None}

    rights_value = entry.get('rights')
    if rights_value is not None:
        if isinstance(rights_value, list):
            for item in rights_value:
                right_name = translate_right_name(str(item))
                validate_right_name(object_name, right_name, errors)
                rights_map[right_name] = {'Value': "true", 'Condition': None}
        elif isinstance(rights_value, dict):
            for prop_name, prop_value in rights_value.items():
                right_name = translate_right_name(prop_name)
                validate_right_name(object_name, right_name, errors)
                value = "true" if to_dsl_bool(prop_value, prop_name, False) else "false"
                rights_map[right_name] = {'Value': value, 'Condition': None}

    if entry.get('rls'):
        for prop_name, prop_value in entry['rls'].items():
            right_name = translate_right_name(prop_name)
            if right_name in rights_map:
                rights_map[right_name]['Condition'] = resolve_text_from_file(prop_value, TEXT_BASE_DIR)
            else:
                print(f"WARNING: {object_name}: RLS для '{right_name}', но этого права нет "
                      f"в списке прав", file=sys.stderr)

    return {'Name': object_name,
            'Rights': [{'Name': name, 'Value': value['Value'], 'Condition': value['Condition']}
                       for name, value in rights_map.items()]}


# --- ChildObjects registration ---

def find_v8_project(start):
    directory = os.path.abspath(start)
    while True:
        candidate = os.path.join(directory, ".v8-project.json")
        if os.path.isfile(candidate):
            return candidate
        parent = os.path.dirname(directory)
        if parent == directory:
            return None
        directory = parent


def get_new_object_position(cfg_dir):
    """'end' (default) or 'byName'; .dev.env NEW_OBJECT_POSITION wins."""
    try:
        if not cfg_dir:
            cfg_dir = "."
        dev_env_pos = dev_env.get_value("NEW_OBJECT_POSITION", cfg_dir).strip()
        if not dev_env_pos:
            dev_env_pos = dev_env.get_value("NEW_OBJECT_POSITION").strip()
        if dev_env_pos:
            return "byName" if dev_env_pos.lower() == "byname" else "end"
        project_file = find_v8_project(os.getcwd()) or find_v8_project(os.path.abspath(cfg_dir))
        if not project_file:
            return "end"
        with open(project_file, 'r', encoding='utf-8-sig') as handle:
            project = json.load(handle)
        project_dir = os.path.dirname(project_file)
        cfg_full = os.path.abspath(cfg_dir).rstrip("/\\")
        for entry in (project.get('databases') or []):
            if entry.get('configSrc') and entry.get('newObjectPosition'):
                src = os.path.abspath(os.path.join(project_dir, entry['configSrc'])).rstrip("/\\")
                if cfg_full == src or cfg_full.startswith(src + os.sep):
                    return "byName" if str(entry['newObjectPosition']).lower() == "byname" else "end"
        return "byName" if str(project.get('newObjectPosition') or "").lower() == "byname" else "end"
    except Exception:  # noqa: BLE001 - a malformed registry is "not configured"
        return "end"


def test_order_sensitive_type(type_name):
    return type_name in ("CommonAttribute", "Subsystem", "CommandGroup", "Language")


def metadata_name_key(name):
    out = []
    for char in name.lower():
        if char == '\u0451':
            char = '\u0435'
        if char.isdigit():
            out.append('1')
        elif char.isalpha():
            out.append('2')
        else:
            out.append('0')
        out.append(char)
    return ''.join(out)


def compare_metadata_names(left, right):
    key_left, key_right = metadata_name_key(left), metadata_name_key(right)
    if key_left < key_right:
        return -1
    if key_left > key_right:
        return 1
    if left < right:
        return -1
    if left > right:
        return 1
    return 0


CHILD_OBJECT_TYPES = [
    "Language", "Subsystem", "StyleItem", "Style",
    "CommonPicture", "SessionParameter", "Role", "CommonTemplate",
    "FilterCriterion", "CommonModule", "CommonAttribute", "ExchangePlan",
    "XDTOPackage", "WebService", "HTTPService", "WSReference",
    "EventSubscription", "ScheduledJob", "SettingsStorage", "FunctionalOption",
    "FunctionalOptionsParameter", "DefinedType", "Bot", "PaletteColor",
    "CommonCommand", "CommandGroup", "Constant", "CommonForm", "Catalog", "Document",
    "DocumentNumerator", "Sequence", "DocumentJournal", "Enum",
    "Report", "DataProcessor", "InformationRegister", "AccumulationRegister",
    "ChartOfCharacteristicTypes", "ChartOfAccounts", "AccountingRegister",
    "ChartOfCalculationTypes", "CalculationRegister",
    "BusinessProcess", "Task", "ExternalDataSource", "IntegrationService",
]


def register_in_child_objects(parent_xml_path, parent_tag, child_tag, child_name):
    """Register a child in <ChildObjects>; returns added | already | no-childobj | no-config."""
    if not os.path.isfile(parent_xml_path):
        return "no-config"

    try:
        root = etree.parse(parent_xml_path, etree.XMLParser(remove_blank_text=False)).getroot()
    except Exception:  # noqa: BLE001
        return "no-config"

    child_objects = None
    for child in root:
        if localname(child.tag) == parent_tag:
            child_objects = child_by_localname(child, 'ChildObjects')
            break
    if child_objects is None:
        for node in root.iter():
            if localname(node.tag) == parent_tag:
                child_objects = child_by_localname(node, 'ChildObjects')
                break
    if child_objects is None:
        return "no-childobj"
    for child in child_objects:
        if localname(child.tag) == child_tag and (child.text or '') == child_name:
            return "already"

    with open(parent_xml_path, 'rb') as handle:
        raw = handle.read()
    if raw[:3] == b'\xef\xbb\xbf':
        raw = raw[3:]
    content = raw.decode('utf-8')
    eol = "\r\n" if "\r\n" in content else "\n"
    entry = f"<{child_tag}>{esc_xml_text(child_name)}</{child_tag}>"

    block = re.search(r'(?s)<ChildObjects\s*>.*?</ChildObjects>', content)
    if not block:
        empty = re.search(r'<ChildObjects\s*/>', content)
        if not empty:
            return "no-childobj"
        replacement = f"<ChildObjects>{eol}\t\t\t{entry}{eol}\t\t</ChildObjects>"
        new_content = content[:empty.start()] + replacement + content[empty.end():]
        write_utf8_bom(parent_xml_path, new_content)
        return "added"

    if (not test_order_sensitive_type(child_tag)
            and get_new_object_position(os.path.dirname(os.path.abspath(parent_xml_path))) == "byName"):
        pattern = re.compile(rf"(?m)^([ \t]*)<{child_tag}>([^<]*)</{child_tag}>")
        for match in pattern.finditer(content, block.start(), block.end()):
            if compare_metadata_names(match.group(2), child_name) > 0:
                new_content = (content[:match.start()] + match.group(1) + entry + eol
                               + content[match.start():])
                write_utf8_bom(parent_xml_path, new_content)
                return "added"

    close_same = f"</{child_tag}>"
    last_same = content.rfind(close_same, block.start(), block.end())
    if last_same >= 0:
        insert_at = last_same + len(close_same)
        new_content = (content[:insert_at] + f"{eol}\t\t\t{entry}"
                       + content[insert_at:])
    else:
        own_index = CHILD_OBJECT_TYPES.index(child_tag) if child_tag in CHILD_OBJECT_TYPES else -1
        anchor = None
        if own_index >= 0:
            type_pattern = re.compile(r"(?m)^([ \t]*)<(\w+)>[^<]*</\2>")
            for match in type_pattern.finditer(content, block.start(), block.end()):
                other = match.group(2)
                other_index = CHILD_OBJECT_TYPES.index(other) if other in CHILD_OBJECT_TYPES else -1
                if other_index > own_index:
                    anchor = match
                    break
        if anchor is not None:
            new_content = (content[:anchor.start()] + anchor.group(1) + entry + eol
                           + content[anchor.start():])
        else:
            close_at = content.rfind("</ChildObjects>", block.start(), block.end())
            new_content = (content[:close_at] + f"\t{entry}{eol}\t\t"
                           + content[close_at:])
    write_utf8_bom(parent_xml_path, new_content)
    return "added"


def write_utf8_bom(path, content):
    with open(path, 'w', encoding='utf-8-sig', newline='') as handle:
        handle.write(content)


# --- Emission ---

XMLNS_DECL = (
    'xmlns="http://v8.1c.ru/8.3/MDClasses" '
    'xmlns:app="http://v8.1c.ru/8.2/managed-application/core" '
    'xmlns:cfg="http://v8.1c.ru/8.1/data/enterprise/current-config" '
    'xmlns:cmi="http://v8.1c.ru/8.2/managed-application/cmi" '
    'xmlns:ent="http://v8.1c.ru/8.1/data/enterprise" '
    'xmlns:lf="http://v8.1c.ru/8.2/managed-application/logform" '
    'xmlns:style="http://v8.1c.ru/8.1/data/ui/style" '
    'xmlns:sys="http://v8.1c.ru/8.1/data/ui/fonts/system" '
    'xmlns:v8="http://v8.1c.ru/8.1/data/core" '
    'xmlns:v8ui="http://v8.1c.ru/8.1/data/ui" '
    'xmlns:web="http://v8.1c.ru/8.1/data/ui/colors/web" '
    'xmlns:win="http://v8.1c.ru/8.1/data/ui/colors/windows" '
    'xmlns:xen="http://v8.1c.ru/8.3/xcf/enums" '
    'xmlns:xpr="http://v8.1c.ru/8.3/xcf/predef" '
    'xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" '
    'xmlns:xs="http://www.w3.org/2001/XMLSchema" '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
)


def emit_metadata_xml(role_name, synonym, comment, role_uuid, format_version):
    xmlns_decl = XMLNS_DECL
    if get_format_rank(format_version) >= 221:
        xmlns_decl = xmlns_decl.replace(
            ' xmlns:style=',
            ' xmlns:pal="http://v8.1c.ru/8.1/data/ui/colors/palette" xmlns:style=')
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<MetaDataObject {xmlns_decl} version="{format_version}">',
        f'\t<Role uuid="{role_uuid}">',
        '\t\t<Properties>',
        f'\t\t\t<Name>{role_name}</Name>',
        '\t\t\t<Synonym>',
        '\t\t\t\t<v8:item>',
        '\t\t\t\t\t<v8:lang>ru</v8:lang>',
        f'\t\t\t\t\t<v8:content>{esc_xml_text(synonym)}</v8:content>',
        '\t\t\t\t</v8:item>',
        '\t\t\t</Synonym>',
        (f'\t\t\t<Comment>{esc_xml_text(comment)}</Comment>' if comment
         else '\t\t\t<Comment/>'),
        '\t\t</Properties>',
        '\t</Role>',
        '</MetaDataObject>',
    ]
    return "\n".join(lines)


def emit_rights_xml(objects, templates, flags, format_version):
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<Rights xmlns="http://v8.1c.ru/8.2/roles" '
        f'xmlns:xs="http://www.w3.org/2001/XMLSchema" '
        f'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        f'xsi:type="Rights" version="{format_version}">',
        f'\t<setForNewObjects>{flags["setForNewObjects"]}</setForNewObjects>',
        f'\t<setForAttributesByDefault>{flags["setForAttributesByDefault"]}</setForAttributesByDefault>',
        f'\t<independentRightsOfChildObjects>{flags["independentRightsOfChildObjects"]}</independentRightsOfChildObjects>',
    ]
    total_rights = 0
    for obj in objects:
        lines.append('\t<object>')
        lines.append(f'\t\t<name>{obj["Name"]}</name>')
        for right in obj['Rights']:
            lines.append('\t\t<right>')
            lines.append(f'\t\t\t<name>{right["Name"]}</name>')
            lines.append(f'\t\t\t<value>{right["Value"]}</value>')
            if right['Condition']:
                lines.append('\t\t\t<restrictionByCondition>')
                lines.append(f'\t\t\t\t<condition>{esc_xml_text(right["Condition"])}</condition>')
                lines.append('\t\t\t</restrictionByCondition>')
            lines.append('\t\t</right>')
            total_rights += 1
        lines.append('\t</object>')
    template_count = 0
    for template in templates:
        lines.append('\t<restrictionTemplate>')
        lines.append(f'\t\t<name>{esc_xml_text(str(template["name"]))}</name>')
        lines.append(f'\t\t<condition>{esc_xml_text(str(template["condition"]))}</condition>')
        lines.append('\t</restrictionTemplate>')
        template_count += 1
    lines.append('</Rights>')
    return "\n".join(lines), total_rights, template_count


# Set by main() before entries are parsed: relative @files are looked up next to the
# JSON definition of the role.
TEXT_BASE_DIR = os.getcwd()


def main():
    global TEXT_BASE_DIR
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description='Compile 1C role from JSON', allow_abbrev=False)
    parser.add_argument('-JsonPath', required=True)
    parser.add_argument('-OutputDir', required=True)
    parser.add_argument('-Force', action='store_true')
    args = parser.parse_args()

    if not os.path.exists(args.JsonPath):
        print(f"[ERROR] Файл не найден: {args.JsonPath}", file=sys.stderr)
        sys.exit(1)

    json_text = read_json_input_file(args.JsonPath)
    definition = parse_json_input(json_text, args.JsonPath)
    if not isinstance(definition, dict):
        print("[ERROR] JSON должен быть объектом с полем 'name'", file=sys.stderr)
        sys.exit(1)
    if not definition.get('name'):
        print("[ERROR] В JSON нет поля 'name' (программное имя роли)", file=sys.stderr)
        sys.exit(1)

    role_name = str(definition['name'])
    synonym = str(definition['synonym']) if definition.get('synonym') else role_name
    comment = str(definition['comment']) if definition.get('comment') else ''

    if not definition.get('objects') and definition.get('rights'):
        definition['objects'] = definition['rights']

    resolved_output_dir = (args.OutputDir if os.path.isabs(args.OutputDir)
                           else os.path.join(os.getcwd(), args.OutputDir))
    TEXT_BASE_DIR = os.path.dirname(os.path.abspath(args.JsonPath))

    errors = []
    parsed_objects = []
    seen_names = set()
    object_entries = definition.get('objects') or []
    if isinstance(object_entries, (str, dict)):
        object_entries = [object_entries]
    for entry in object_entries:
        parsed = parse_object_entry(entry, errors)
        if not parsed:
            continue
        for expanded in expand_service_entry(parsed, resolved_output_dir, role_name, errors):
            key = expanded['Name'].lower()
            if key in seen_names:
                print(f"WARNING: {expanded['Name']}: объект указан дважды, вторая запись "
                      f"пропущена", file=sys.stderr)
                continue
            seen_names.add(key)
            parsed_objects.append(expanded)

    # Refusal BEFORE any write: a role is three files, and a partially written role is
    # worse than none. Every reason is printed at once.
    if errors:
        print(f"[role-compile] Роль не создана: {len(errors)} ошибок в описании прав.",
              file=sys.stderr)
        for message in errors:
            print(f"  ERROR: {message}", file=sys.stderr)
        sys.exit(1)

    support_guard.assert_edit_allowed(resolved_output_dir, "editable")
    format_version = detect_format_version(resolved_output_dir)
    format_rank = get_format_rank(format_version)
    role_uuid = str(uuid.uuid4())

    metadata_xml = emit_metadata_xml(role_name, synonym, comment, role_uuid, format_version)

    flags = {
        'setForNewObjects': ("true" if to_dsl_bool(definition.get('setForNewObjects'),
                                                    'setForNewObjects', False) else "false"),
        'setForAttributesByDefault': ("true" if to_dsl_bool(
            definition.get('setForAttributesByDefault'), 'setForAttributesByDefault', True) else "false"),
        'independentRightsOfChildObjects': ("true" if to_dsl_bool(
            definition.get('independentRightsOfChildObjects'),
            'independentRightsOfChildObjects', False) else "false"),
    }

    closure_notes = []
    for obj in parsed_objects:
        closed = close_rights_dependencies(obj['Name'], obj['Rights'], format_rank)
        obj['Rights'] = closed['Rights']
        if closed['Added']:
            closure_notes.append(f"     {obj['Name']}: по зависимости добавлено — "
                                 f"{', '.join(closed['Added'])}")

    parsed_objects = sort_objects_by_uuid(parsed_objects, resolved_output_dir)
    for obj in parsed_objects:
        obj['Rights'] = sort_rights_canonical(obj['Name'], obj['Rights'])

    dropped_by_default = []
    kept_objects = []
    for obj in parsed_objects:
        default_value = get_default_right_value(
            obj['Name'], flags['setForNewObjects'], flags['setForAttributesByDefault'])
        kept = []
        for right in obj['Rights']:
            if right['Value'] == default_value and not right['Condition']:
                dropped_by_default.append(f"{obj['Name']}.{right['Name']}")
                continue
            kept.append(right)
        obj['Rights'] = kept
        if kept:
            kept_objects.append(obj)
    parsed_objects = kept_objects

    templates = []
    template_entries = definition.get('templates') or []
    if isinstance(template_entries, (str, dict)):
        template_entries = [template_entries]
    for template in template_entries:
        templates.append({
            'name': str(template.get('name', '')),
            'condition': resolve_text_from_file(template.get('condition', ''), TEXT_BASE_DIR),
        })

    rights_xml, total_rights, template_count = emit_rights_xml(
        parsed_objects, templates, flags, format_version)

    out_dir = (args.OutputDir if os.path.isabs(args.OutputDir)
               else os.path.join(os.getcwd(), args.OutputDir))
    leaf = os.path.basename(out_dir.rstrip(os.sep).rstrip('/'))
    if leaf == 'Roles':
        roles_dir = out_dir
        config_dir = os.path.dirname(out_dir)
    else:
        roles_dir = os.path.join(out_dir, 'Roles')
        config_dir = out_dir

    metadata_path = os.path.join(roles_dir, f'{role_name}.xml')
    if os.path.exists(metadata_path) and not args.Force:
        print(f"[ERROR] Роль '{role_name}' уже существует ({metadata_path}). Повторная "
              f"компиляция заменит её с НОВЫМ uuid: связь с ролью в базе и все ссылки "
              f"на неё сломаются. Существующую роль меняйте через role-edit; -Force "
              f"перезаписывает её осознанно.", file=sys.stderr)
        sys.exit(1)

    os.makedirs(roles_dir, exist_ok=True)
    role_sub_dir = os.path.join(roles_dir, role_name)
    ext_dir = os.path.join(role_sub_dir, 'Ext')
    os.makedirs(ext_dir, exist_ok=True)
    rights_path = os.path.join(ext_dir, 'Rights.xml')

    write_utf8_bom(metadata_path, metadata_xml)
    write_utf8_bom(rights_path, rights_xml)

    config_xml_path = os.path.join(config_dir, 'Configuration.xml')
    registration = register_in_child_objects(config_xml_path, "Configuration", "Role", role_name)

    print(f"[OK] Роль '{role_name}' создана")
    print(f"     UUID: {role_uuid}")
    print(f"     Metadata: {metadata_path}")
    print(f"     Rights:   {rights_path}")
    print(f"     Objects: {len(parsed_objects)}, Rights: {total_rights}, Templates: {template_count}")
    if dropped_by_default:
        print(f"[role-compile] Не записаны права, совпадающие с умолчанием роли (платформа "
              f"их не хранит): {', '.join(dropped_by_default)}", file=sys.stderr)
        print("  Запрет хранится у реквизитов и табличных частей (они наследуют права "
              "объекта) либо в роли с setForNewObjects=true; выдача прав — наоборот.",
              file=sys.stderr)
    for note in closure_notes:
        print(note)
    if registration == 'added':
        print(f"     Configuration.xml: <Role>{role_name}</Role> добавлен в ChildObjects")
    elif registration == 'already':
        print(f"     Configuration.xml: <Role>{role_name}</Role> уже зарегистрирован")
    elif registration == 'no-childobj':
        print("WARNING: Configuration.xml найден, но <ChildObjects> не найден",
              file=sys.stderr)
    elif registration == 'no-config':
        print(f"WARNING: Configuration.xml не найден в {config_xml_path} — зарегистрируйте "
              f"роль вручную", file=sys.stderr)


if __name__ == '__main__':
    main()
