#!/usr/bin/env python3
# form-validate v1.45 — Validate 1C managed form (Python port)
# Source: https://github.com/Nikolay-Shirokov/cc-1c-skills, synced at
#         4fc37e1f992057847228a69837337bd3c141c059 — the same upstream state the
#         vendored form-validate.ps1 was synced from (v1.42).
# Licence: MIT, Copyright (c) 2025-2026 Nick Shirokov. Full notice and permission
#          text: ../../../NOTICE.md (installed as
#          skills/1c-metadata-manage/NOTICE.md).
# Local: DynamicList attributes without MainTable and QueryText are an error —
#        the form loads but fails to open (12). A type spelled with an export folder
#        name (cfg:Catalogs.X) is an error (12). The handler check (22) also refuses
#        a handler declared twice (error) and warns on a missing / wrong compilation
#        directive and on more mandatory parameters than the platform passes. Local
#        checks numbered after upstream's last: 28 — the main attribute of a default
#        object / record form belongs to the owner and a zero-length Description /
#        Code is not bound; 29 — form-data conversion outside &НаСервере. (Local 1 —
#        version vs Configuration.xml — was replaced by upstream 14, local 15 —
#        Representation — by upstream 15, local 13 was merged into upstream 22.)
#        The data tables marked GENERATED are mechanical copies of the same tables
#        in form-validate.ps1 v1.42; regenerate from it, not by hand.

import argparse
import bisect
import os
import re
import sys

from lxml import etree

F_NS = "http://v8.1c.ru/8.3/xcf/logform"
V8_NS = "http://v8.1c.ru/8.1/data/core"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
DCS_NS = "http://v8.1c.ru/8.1/data-composition-system/settings"
MD_NS = "http://v8.1c.ru/8.3/MDClasses"

NSMAP = {"f": F_NS, "v8": V8_NS, "xsi": XSI_NS, "dcsset": DCS_NS, "md": MD_NS}

KNOWN_INVALID_TYPES = {
    'FormDataStructure', 'FormDataCollection', 'FormDataTree',
    'FormDataTreeItem', 'FormDataCollectionItem',
    'FormGroup', 'FormField', 'FormButton', 'FormDecoration', 'FormTable',
}

VALID_CLOSED_TYPES = {
    'xs:boolean', 'xs:string', 'xs:decimal', 'xs:dateTime', 'xs:binary',
    'v8:FillChecking', 'v8:Null', 'v8:StandardPeriod', 'v8:StandardBeginningDate', 'v8:Type',
    'v8:TypeDescription', 'v8:UUID', 'v8:ValueListType', 'v8:ValueTable', 'v8:ValueTree',
    'v8:Universal', 'v8:FixedArray', 'v8:FixedStructure',
    'v8ui:Color', 'v8ui:Font', 'v8ui:FormattedString', 'v8ui:HorizontalAlign',
    'v8ui:Picture', 'v8ui:SizeChangeMode', 'v8ui:VerticalAlign',
    'dcsset:DataCompositionComparisonType', 'dcsset:DataCompositionFieldPlacement',
    'dcsset:Filter', 'dcsset:SettingsComposer', 'dcsset:DataCompositionSettings',
    'dcssch:DataCompositionSchema',
    'dcscor:DataCompositionComparisonType', 'dcscor:DataCompositionGroupType',
    'dcscor:DataCompositionPeriodAdditionType', 'dcscor:DataCompositionSortDirection', 'dcscor:Field',
    'ent:AccountType', 'ent:AccumulationRecordType', 'ent:AccountingRecordType',
}

VALID_CFG_PREFIXES = {
    'AccountingRegisterRecordSet', 'AccumulationRegisterRecordSet',
    'BusinessProcessObject', 'BusinessProcessRef',
    'CatalogObject', 'CatalogRef',
    'ChartOfAccountsObject', 'ChartOfAccountsRef',
    'ChartOfCalculationTypesObject', 'ChartOfCalculationTypesRef',
    'ChartOfCharacteristicTypesObject', 'ChartOfCharacteristicTypesRef',
    'ConstantsSet', 'DataProcessorObject', 'DocumentObject', 'DocumentRef',
    'DynamicList', 'EnumRef', 'ExchangePlanObject', 'ExchangePlanRef',
    'ExternalDataProcessorObject', 'ExternalReportObject',
    'ExternalDataSourceTableObject', 'ExternalDataSourceTableRecordManager',
    'ExternalDataSourceTableRef',
    'InformationRegisterRecordManager', 'InformationRegisterRecordSet',
    'ReportObject', 'TaskObject', 'TaskRef',
}

# Export folder names that are sometimes written where a type belongs -> the
# reference type, if the kind has one.
EXPORT_FOLDER_TYPES = {
    'Catalogs': 'CatalogRef', 'Documents': 'DocumentRef', 'Enums': 'EnumRef',
    'ChartsOfAccounts': 'ChartOfAccountsRef', 'ChartsOfCharacteristicTypes': 'ChartOfCharacteristicTypesRef',
    'ChartsOfCalculationTypes': 'ChartOfCalculationTypesRef', 'BusinessProcesses': 'BusinessProcessRef',
    'ExchangePlans': 'ExchangePlanRef', 'Tasks': 'TaskRef', 'DefinedTypes': 'DefinedType',
    'InformationRegisters': '', 'AccumulationRegisters': '', 'AccountingRegisters': '',
    'CalculationRegisters': '', 'Constants': '', 'DataProcessors': '', 'Reports': '', 'DocumentJournals': '',
}

OWNER_KINDS = ('Catalog', 'Document', 'ChartOfAccounts', 'ChartOfCharacteristicTypes', 'ChartOfCalculationTypes',
               'ExchangePlan', 'BusinessProcess', 'Task', 'InformationRegister')

FORMAT_VERIFIED_MIN = "2.17"
FORMAT_VERIFIED_MAX = "2.21"

DIRECTIVE_MAP = {
    "наклиенте": "client", "atclient": "client",
    "насервере": "server", "atserver": "server",
    "насерверебезконтекста": "servernc", "atservernocontext": "servernc",
    "наклиентенасерверебезконтекста": "clientservernc", "atclientatservernocontext": "clientservernc",
    "наклиентенасервере": "clientserver", "atclientatserver": "clientserver",
}

# Largest number of parameters the platform passes to a handler, per element tag and
# event (a handler may declare fewer). Unlisted events are not arity-checked.
# Keys are lower case: the PowerShell hashtable matches them case-insensitively.
EVENT_ARITY = {k.lower(): v for k, v in {
    "Form|OnCreateAtServer": 2, "Form|OnOpen": 1, "Form|NotificationProcessing": 3, "Form|ExternalEvent": 3,
    "Form|FillCheckProcessingAtServer": 2, "Form|BeforeClose": 4, "Form|OnClose": 1, "Form|ChoiceProcessing": 2,
    "Form|OnReadAtServer": 1, "Form|BeforeWrite": 2, "Form|BeforeWriteAtServer": 3, "Form|OnWriteAtServer": 3,
    "Form|AfterWriteAtServer": 2, "Form|AfterWrite": 1,
    "InputField|OnChange": 1, "InputField|StartChoice": 4, "InputField|Clearing": 2, "InputField|ChoiceProcessing": 5,
    "InputField|AutoComplete": 6, "InputField|TextEditEnd": 5, "InputField|Opening": 2,
    "CheckBoxField|OnChange": 1, "LabelDecoration|Click": 2, "LabelDecoration|URLProcessing": 3,
    "LabelField|OnChange": 1, "LabelField|Click": 2, "LabelField|URLProcessing": 3, "RadioButtonField|OnChange": 1,
    "Pages|OnCurrentPageChange": 2,
    "Table|Selection": 4, "Table|OnActivateRow": 1, "Table|ChoiceProcessing": 3, "Table|OnStartEdit": 3,
    "Table|BeforeAddRow": 6, "Table|BeforeRowChange": 2, "Table|BeforeDeleteRow": 2, "Table|AfterDeleteRow": 1,
    "Table|OnChange": 1, "Table|OnEditEnd": 3,
    "Command|Action": 1,
}.items()}

DECL_RE = re.compile(r'^\s*(?:(?:Асинх|Async)\s+)?(?:Процедура|Функция|Procedure|Function)\s+([\w]+)\s*\(', re.I)
END_RE = re.compile(r'^\s*(?:КонецПроцедуры|КонецФункции|EndProcedure|EndFunction)\b', re.I)
PROC_END_RE = re.compile(r'(^|;)\s*(?:КонецПроцедуры|КонецФункции|EndProcedure|EndFunction)(?![\w])', re.I)
REGION_RE = re.compile(r'^\s*#(?:Область|Region)\s+(\S+)', re.I)
ENDREGION_RE = re.compile(r'^\s*#(?:КонецОбласти|EndRegion)(?![\w])', re.I)
CALL_RE = re.compile(r'(?<![\w.])(РеквизитФормыВЗначение|ЗначениеВРеквизитФормы|FormAttributeToValue|ValueToFormAttribute)\s*\(', re.I)
DIRECTIVE_RE = re.compile(r'^&\s*(\w+)')
GUID_RE = re.compile(r'^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$')
# A literal in a handler-name position assembled by concatenation: three spellings, three
# patterns (Python does not allow one group name twice, which the .NET original does).
HANDLER_ARG_PREFIXES = (
    re.compile(r'(?:ПодключитьОбработчикОжидания|AttachIdleHandler|ОписаниеОповещения|NotifyDescription)\s*\((?P<a>[^,]*)$', re.I),
    re.compile(r'(?:УстановитьДействие|SetAction)\s*\([^,]*,(?P<a>[^,]*)$', re.I),
    re.compile(r'\.(?:Действие|Action)\s*=(?P<a>[^;]*)$', re.I),
)

# --- GENERATED data tables: mechanical copies of form-validate.ps1 v1.42 ---
# Enum property values (key "<Type>.<Property>" or a shared "<Property>").
VALID_ENUM_VALUES = {
    'ActionPurpose': (
        'Usual', 'Create', 'Finish',
    ),
    'AppearanceInCard': (
        'Auto', 'Extended',
    ),
    'AppearanceMode': (
        'Auto', 'CommandBar', 'UsualGroup',
    ),
    'AutoAddIncomplete': (
        'true', 'false', 'auto',
    ),
    'AutoCapitalizationOnTextInput': (
        'Auto', 'None', 'Words', 'Sentences', 'AllCharacters',
    ),
    'AutoChoiceIncomplete': (
        'true', 'false', 'auto',
    ),
    'AutoCorrectionOnTextInput': (
        'Auto', 'Use', 'DontUse',
    ),
    'AutoMarkIncomplete': (
        'true', 'false', 'auto',
    ),
    'AutoSaveDataInSettings': (
        'DontUse', 'Use',
    ),
    'AutoShowClearButtonMode': (
        'Auto', 'Always', 'FilledOnly',
    ),
    'AutoShowOpenButtonMode': (
        'Auto', 'Always', 'FilledOnly',
    ),
    'AutoShowState': (
        'Auto', 'DontShow', 'Show', 'ShowOnComposition',
    ),
    'AutoTime': (
        'DontUse', 'Last', 'First', 'CurrentOrLast', 'CurrentOrFirst',
    ),
    'AutoWidthInTable': (
        'Auto', 'ByData', 'None', 'ByDataAndTitle',
    ),
    'AutofillHint': (
        'DontUse', 'FullName', 'GivenName', 'FamilyName', 'MiddleName', 'NamePrefix',
        'NameSuffix', 'Street', 'City', 'Region', 'Country', 'PostalCode',
        'UserName', 'Password', 'NewPassword', 'OneTimeCode', 'Email', 'PhoneNumber',
        'CreditCardNumber',
    ),
    'BackPictureEffect': (
        'Auto', 'None', 'Semitransparency', 'SemitransparencyAndBlur',
    ),
    'BackgroundShowMode': (
        'Auto', 'DontShow', 'ShowAndIncreaseSize', 'ShowAndDontIncreaseSize',
    ),
    'Behavior': (
        'Usual', 'Collapsible', 'PopUp', 'Auto',
    ),
    'BehaviorOnHorizontalCompression': (
        'Auto', 'HideItemsByImportance', 'MoveItemsByImportance',
    ),
    'ButtonImportance': (
        'Main', 'Normal', 'Supplementary',
    ),
    'CardBehaviorOnVerticalCompression': (
        'Auto', 'MoveItemsToSwipeablePages', 'HideItems',
    ),
    'CardPictureAndTitleAlign': (
        'Auto', 'LeftHorizontallySidesVertically', 'CenterHorizontallySidesVertically', 'CenterHorizontallyCenterVertically',
    ),
    'CardRepresentationType': (
        'Usual', 'Group',
    ),
    'CellActionsButtonViewMode': (
        'Auto', 'DontShow', 'ShowOnHover',
    ),
    'CellHyperlinkDisplayVariant': (
        'Auto', 'Always', 'OnRowHover',
    ),
    'CellHyperlinkRepresentation': (
        'Auto', 'Show', 'DontShow',
    ),
    'CellHyperlinksRepresentation': (
        'Auto', 'AutoForSingle', 'ForAll', 'DontShow',
    ),
    'CellMark': (
        'None', 'ShapeUnderTextOval', 'IconCircle',
    ),
    'CheckBoxType': (
        'Auto', 'CheckBox', 'Tumbler', 'Switcher',
    ),
    'ChildItemsTitleLocation': (
        'Auto', 'Left', 'LeftIfPossible', 'Top',
    ),
    'ChildItemsWidth': (
        'Auto', 'Equal', 'LeftWide', 'LeftWidest', 'LeftNarrow', 'LeftNarrowest',
    ),
    'ChildrenAlign': (
        'Auto', 'None', 'ItemsLeftTitlesLeft', 'ItemsRightTitlesLeft', 'ItemsLeftTitlesRight', 'ItemsRightTitlesRight',
        'TitlesLeftDataLeft', 'TitlesLeftDataRight', 'TitlesRightDataLeft', 'TitlesRightDataRight', 'TitlesLeftDataAuto',
    ),
    'ChoiceButton': (
        'true', 'false', 'auto',
    ),
    'ChoiceButtonRepresentation': (
        'Auto', 'ShowInDropList', 'ShowInDropListAndInInputField', 'ShowInInputField',
    ),
    'InputField.ChoiceFoldersAndItems': (
        'Items', 'Folders', 'FoldersAndItems', 'Auto',
    ),
    'Table.ChoiceFoldersAndItems': (
        'Items', 'Folders', 'FoldersAndItems',
    ),
    'ChoiceHistoryOnInput': (
        'Auto', 'DontUse',
    ),
    'ChoiceListButton': (
        'true', 'false', 'auto',
    ),
    'ClearButton': (
        'true', 'false', 'auto',
    ),
    'CollapseItemsByImportanceVariant': (
        'Auto', 'Use', 'DontUse',
    ),
    'CommandBarLocation': (
        'None', 'Auto', 'Top', 'Bottom',
    ),
    'ComplexSettingsViewMode': (
        'Show', 'DontShow',
    ),
    'ControlRepresentation': (
        'TitleHyperlink', 'Picture', 'Button', 'ButtonInParentElement',
    ),
    'ConversationsRepresentation': (
        'Auto', 'Show', 'DontShow',
    ),
    'CreateButton': (
        'true', 'false', 'auto',
    ),
    'Command.CurrentRowUse': (
        'Use', 'DontUse', 'Auto',
    ),
    'Pages.CurrentRowUse': (
        'Use', 'DontUse', 'Auto',
    ),
    'Table.CurrentRowUse': (
        'Auto', 'Choice', 'SelectionPresentation', 'SelectionPresentationAndChoice',
    ),
    'UsualGroup.CurrentRowUse': (
        'Use', 'DontUse', 'Auto',
    ),
    'DisplayImportance': (
        'Auto', 'VeryHigh', 'High', 'Usual', 'Low', 'VeryLow',
    ),
    'DrawingSelectionShowMode': (
        'Show', 'DontShow', 'Auto',
    ),
    'DropListButton': (
        'true', 'false', 'auto',
    ),
    'EditMode': (
        'Directly', 'Enter', 'EnterOnInput', 'Auto',
    ),
    'EditTextUpdate': (
        'Auto', 'DontUse', 'OnValueChange', 'Always',
    ),
    'EnterKeyBehavior': (
        'ControlNavigation', 'DefaultButton',
    ),
    'EqualColumnsWidth': (
        'true', 'false', 'auto',
    ),
    'EqualItemsWidth': (
        'true', 'false', 'auto',
    ),
    'ExtendedEdit': (
        'true', 'false', 'auto',
    ),
    'FileDragMode': (
        'AsFile', 'AsFileRef',
    ),
    'FillCheck': (
        'DontCheck', 'ShowError',
    ),
    'FixInCard': (
        'true', 'false', 'auto',
    ),
    'FixingInTable': (
        'None', 'Left', 'Right',
    ),
    'FooterHorizontalAlign': (
        'Left', 'Center', 'Right', 'Auto',
    ),
    'ColumnGroup.Group': (
        'Horizontal', 'Vertical', 'InCell',
    ),
    'Form.Group': (
        'Horizontal', 'Vertical', 'HorizontalIfPossible', 'AlwaysHorizontal', 'Auto', 'AutoScreenTypeSensitive',
    ),
    'Page.Group': (
        'Horizontal', 'Vertical', 'HorizontalIfPossible', 'AlwaysHorizontal', 'Auto', 'AutoScreenTypeSensitive',
    ),
    'UsualGroup.Group': (
        'Horizontal', 'Vertical', 'HorizontalIfPossible', 'AlwaysHorizontal', 'Auto', 'AutoScreenTypeSensitive',
    ),
    'GroupHorizontalAlign': (
        'Left', 'Center', 'Right', 'Auto',
    ),
    'GroupVerticalAlign': (
        'Top', 'Center', 'Bottom', 'Auto',
    ),
    'HeaderHorizontalAlign': (
        'Left', 'Center', 'Right', 'Auto',
    ),
    'InputField.HeightControlVariant': (
        'Auto', 'UseHeightInFormRows', 'UseContentHeight',
    ),
    'Table.HeightControlVariant': (
        'Auto', 'UseHeightInFormRows', 'UseHeightInTableRows', 'UseContentHeight',
    ),
    'HierarchyPanelLocation': (
        'Auto', 'None',
    ),
    'HorizontalAlign': (
        'Left', 'Center', 'Right', 'Auto',
    ),
    'HorizontalLinesBWA': (
        'true', 'false', 'auto',
    ),
    'HorizontalLocation': (
        'Left', 'Center', 'Right', 'Auto',
    ),
    'Table.HorizontalScrollBar': (
        'DontUse', 'UseAlways', 'AutoUse',
    ),
    'HorizontalSpacing': (
        'Auto', 'None', 'Half', 'Single', 'OneAndHalf', 'Double',
    ),
    'AutoCommandBar.HorizontalStretch': (
        'true', 'false', 'auto',
    ),
    'ButtonGroup.HorizontalStretch': (
        'true', 'false', 'auto',
    ),
    'CheckBoxField.HorizontalStretch': (
        'true', 'false', 'auto',
    ),
    'ColumnGroup.HorizontalStretch': (
        'true', 'false', 'auto',
    ),
    'CommandBar.HorizontalStretch': (
        'true', 'false', 'auto',
    ),
    'ContextMenu.HorizontalStretch': (
        'true', 'false', 'auto',
    ),
    'ExtendedTooltip.HorizontalStretch': (
        'true', 'false', 'auto',
    ),
    'InputField.HorizontalStretch': (
        'true', 'false', 'auto',
    ),
    'LabelDecoration.HorizontalStretch': (
        'true', 'false', 'auto',
    ),
    'LabelField.HorizontalStretch': (
        'true', 'false', 'auto',
    ),
    'Page.HorizontalStretch': (
        'true', 'false', 'auto',
    ),
    'Pages.HorizontalStretch': (
        'true', 'false', 'auto',
    ),
    'PictureDecoration.HorizontalStretch': (
        'true', 'false', 'auto',
    ),
    'Popup.HorizontalStretch': (
        'true', 'false', 'auto',
    ),
    'RadioButtonField.HorizontalStretch': (
        'true', 'false', 'auto',
    ),
    'SearchControlAddition.HorizontalStretch': (
        'true', 'false', 'auto',
    ),
    'SearchStringAddition.HorizontalStretch': (
        'true', 'false', 'auto',
    ),
    'UsualGroup.HorizontalStretch': (
        'true', 'false', 'auto',
    ),
    'ViewStatusAddition.HorizontalStretch': (
        'true', 'false', 'auto',
    ),
    'Importance': (
        'Main', 'Normal', 'Supplementary',
    ),
    'IncompleteChoiceMode': (
        'OnEnterPressed', 'OnActivate',
    ),
    'InitialListView': (
        'Beginning', 'End', 'Auto',
    ),
    'InitialRowActivation': (
        'Auto', 'Activate', 'NoActivate',
    ),
    'InitialTreeView': (
        'NoExpand', 'ExpandTopLevel', 'ExpandAllLevels',
    ),
    'IntervalsSelectionMode': (
        'Auto', 'Multiple', 'Single', 'None',
    ),
    'KeyType': (
        'Auto', 'FieldValue', 'RowKey', 'RowNumber',
    ),
    'LocationInCommandBar': (
        'Auto', 'InAdditionalSubmenu', 'InCommandBar', 'InCommandBarAndInAdditionalSubmenu',
    ),
    'MarkNegatives': (
        'true', 'false', 'auto',
    ),
    'MarkRequiredComplete': (
        'true', 'false', 'auto',
    ),
    'MarkingAppearance': (
        'DontShow', 'TopLeft', 'BottomRight', 'BothSides',
    ),
    'MobileDeviceTableType': (
        'Auto', 'List', 'Cards',
    ),
    'MultiLine': (
        'true', 'false', 'auto',
    ),
    'MultipleValuePictureShape': (
        'Auto', 'Rect', 'Circle', 'Square',
    ),
    'MultipleValuePictureSize': (
        'Auto', 'Small', 'Medium', 'Large',
    ),
    'MultipleValuesHyperlink': (
        'true', 'false', 'auto',
    ),
    'OnMainServerUnavalableBehavior': (
        'Auto', 'MakeDisable', 'DontChangeBehavior',
    ),
    'OnScreenKeyboardReturnKeyText': (
        'Auto', 'Return', 'Go', 'Join', 'Next', 'Search',
        'Send', 'Done', 'Continue',
    ),
    'OnlyInAllActions': (
        'true', 'false', 'auto',
    ),
    'OpenButton': (
        'true', 'false', 'auto',
    ),
    'Orientation': (
        'Horizontal', 'Vertical', 'HorizontalIfPossible',
    ),
    'Output': (
        'Auto', 'Enable', 'Disable',
    ),
    'PagesRepresentation': (
        'None', 'TabsOnTop', 'TabsOnBottom', 'TabsOnLeftHorizontal', 'TabsOnRightHorizontal', 'Swipe',
        'Auto',
    ),
    'PasswordMode': (
        'true', 'false', 'auto',
    ),
    'PictureLocation': (
        'Auto', 'Left', 'Right', 'Top', 'Bottom',
    ),
    'PictureSize': (
        'RealSize', 'Stretch', 'Proportionally', 'Tile', 'AutoSize', 'RealSizeIgnoreScale',
        'AutoSizeIgnoreScale', 'ByFontSize',
    ),
    'PlacementArea': (
        'mainCmdsLeft', 'autoCmds', 'userCmds', 'mainCmdsRight',
    ),
    'PointerType': (
        'Special', 'Regular',
    ),
    'QuickChoice': (
        'true', 'false', 'auto',
    ),
    'RadioButtonType': (
        'Auto', 'RadioButtons', 'Tumbler',
    ),
    'RefreshRequest': (
        'None', 'PullFromTop', 'PullFromBottom', 'PullFromTopOrBottom',
    ),
    'ReportFormType': (
        'Main', 'Settings', 'Variant',
    ),
    'ReportResultViewMode': (
        'Auto', 'Default', 'Compact',
    ),
    'Button.Representation': (
        'Text', 'Picture', 'PictureAndText', 'Auto',
    ),
    'ButtonGroup.Representation': (
        'Auto', 'Usual', 'Compact',
    ),
    'Command.Representation': (
        'Text', 'Picture', 'TextPicture', 'Auto',
    ),
    'Popup.Representation': (
        'Text', 'Picture', 'PictureAndText', 'Auto',
    ),
    'ProgressBarField.Representation': (
        'Smooth', 'Broken', 'BrokenTilt',
    ),
    'Table.Representation': (
        'List', 'HierarchicalList', 'Tree',
    ),
    'UsualGroup.Representation': (
        'Auto', 'None', 'StrongSeparation', 'WeakSeparation', 'NormalSeparation', 'GroupBox',
        'Line', 'Margin',
    ),
    'RepresentationInContextMenu': (
        'None', 'AdditionalInContextMenu', 'OnlyInContextMenu', 'Auto',
    ),
    'RowActionsShowType': (
        'Auto', 'DontShow', 'ShowOnHover', 'ShowAlways',
    ),
    'RowInputMode': (
        'EndOfList', 'EndOfWindow', 'AfterCurrentRow', 'BeforeCurrentRow',
    ),
    'RowSelectionMode': (
        'Auto', 'Cell', 'Row',
    ),
    'SaveColors': (
        'Auto', 'ForUser', 'ByKeyForUser', 'DontUse',
    ),
    'SaveDataInSettings': (
        'DontUse', 'UseList',
    ),
    'ScaleVariant': (
        'Auto', 'Normal', 'Compact', 'NormalIfPossible',
    ),
    'ScalingMode': (
        'Auto', 'Normal', 'Compact',
    ),
    'Page.ScrollOnCompress': (
        'true', 'false', 'auto',
    ),
    'UsualGroup.ScrollOnCompress': (
        'true', 'false', 'auto',
    ),
    'SearchControlLocation': (
        'Auto', 'None', 'CommandBar',
    ),
    'SearchOnInput': (
        'Use', 'DontUse', 'Auto',
    ),
    'SearchStringLocation': (
        'Auto', 'None', 'CommandBar', 'Top', 'Bottom', 'FormCaption',
        'PullFromTop',
    ),
    'SelectedRowsUse': (
        'Use', 'DontUse', 'Auto',
    ),
    'CalendarField.SelectionMode': (
        'Single', 'Multiple', 'Interval',
    ),
    'Table.SelectionMode': (
        'SingleRow', 'MultiRow',
    ),
    'SelectionShowMode': (
        'WhenActive', 'Always', 'DontShow', 'WhenMultipleCellsSelected', 'WhenMultipleCellsSelectedWhenActive',
    ),
    'Shape': (
        'Auto', 'Usual', 'Oval',
    ),
    'ShapeRepresentation': (
        'Auto', 'Always', 'WhenActive', 'None',
    ),
    'ShowCheckBoxesInDropList': (
        'true', 'false', 'auto',
    ),
    'ShowCommandBar': (
        'true', 'false', 'auto',
    ),
    'ShowHorizontalLinesFlag': (
        'true', 'false', 'auto',
    ),
    'ColumnGroup.ShowTitle': (
        'true', 'false', 'auto',
    ),
    'Form.ShowTitle': (
        'true', 'false', 'auto',
    ),
    'Page.ShowTitle': (
        'true', 'false', 'auto',
    ),
    'UsualGroup.ShowTitle': (
        'true', 'false', 'auto',
    ),
    'ShowTitleInCard': (
        'true', 'false', 'auto',
    ),
    'ShowVerticalLinesFlag': (
        'true', 'false', 'auto',
    ),
    'SkipOnInput': (
        'true', 'false', 'auto',
    ),
    'SpecialTextInputMode': (
        'Auto', 'None', 'DigitsAndPunctuation', 'URL', 'Email', 'PhoneNumber',
        'Digits',
    ),
    'SpellCheckingOnTextInput': (
        'Auto', 'Use', 'DontUse',
    ),
    'SpinButton': (
        'true', 'false', 'auto',
    ),
    'SpreadsheetDocumentMultipleSelectionPanelViewMode': (
        'Auto', 'DontShow', 'ShowOnMultipleSelection', 'ShowAlways',
    ),
    'TableLocation': (
        'Auto', 'Left', 'Right', 'None',
    ),
    'TextSize': (
        'Enlarged', 'Normal', 'Reduced',
    ),
    'ThroughAlign': (
        'Use', 'DontUse', 'Auto',
    ),
    'TimeChoiceMode': (
        'Auto', 'DontChoose', 'CustomTime', 'Interval1Minute', 'Interval5Minutes', 'Interval10Minutes',
        'Interval15Minutes', 'Interval15And20Minutes', 'Interval20Minutes', 'Interval30Minutes', 'Interval60Minutes',
    ),
    'TitleLocation': (
        'None', 'Auto', 'Left', 'Top', 'Right', 'Bottom',
    ),
    'ToolTipRepresentation': (
        'Auto', 'None', 'Balloon', 'Button', 'ShowAuto', 'ShowTop',
        'ShowLeft', 'ShowBottom', 'ShowRight',
    ),
    'TumblerRepresentation': (
        'Text', 'Picture', 'Auto',
    ),
    'Button.Type': (
        'CommandBarButton', 'UsualButton', 'Hyperlink', 'CommandBarHyperlink',
    ),
    'UpdateOnDataChange': (
        'Auto', 'DontUpdate',
    ),
    'UseAlternationRowColorBWA': (
        'true', 'false', 'auto',
    ),
    'UseCopy': (
        'true', 'false', 'auto',
    ),
    'UseForFoldersAndItems': (
        'Items', 'Folders', 'FoldersAndItems',
    ),
    'UsePostingMode': (
        'Regular', 'RealTime', 'Ask', 'Auto',
    ),
    'ValuesSelectionMode': (
        'Auto', 'Multiple', 'Single', 'None',
    ),
    'VerticalAlign': (
        'Top', 'Center', 'Bottom', 'Auto',
    ),
    'VerticalLinesBWA': (
        'true', 'false', 'auto',
    ),
    'VerticalScroll': (
        'auto', 'use', 'useIfNecessary', 'useWithoutStretch',
    ),
    'Table.VerticalScrollBar': (
        'DontUse', 'UseAlways', 'AutoUse',
    ),
    'VerticalSpacing': (
        'Auto', 'None', 'Half', 'Single', 'OneAndHalf', 'Double',
    ),
    'AutoCommandBar.VerticalStretch': (
        'true', 'false', 'auto',
    ),
    'ButtonGroup.VerticalStretch': (
        'true', 'false', 'auto',
    ),
    'ColumnGroup.VerticalStretch': (
        'true', 'false', 'auto',
    ),
    'CommandBar.VerticalStretch': (
        'true', 'false', 'auto',
    ),
    'ContextMenu.VerticalStretch': (
        'true', 'false', 'auto',
    ),
    'ExtendedTooltip.VerticalStretch': (
        'true', 'false', 'auto',
    ),
    'InputField.VerticalStretch': (
        'true', 'false', 'auto',
    ),
    'LabelDecoration.VerticalStretch': (
        'true', 'false', 'auto',
    ),
    'LabelField.VerticalStretch': (
        'true', 'false', 'auto',
    ),
    'Page.VerticalStretch': (
        'true', 'false', 'auto',
    ),
    'Pages.VerticalStretch': (
        'true', 'false', 'auto',
    ),
    'PictureDecoration.VerticalStretch': (
        'true', 'false', 'auto',
    ),
    'Popup.VerticalStretch': (
        'true', 'false', 'auto',
    ),
    'UsualGroup.VerticalStretch': (
        'true', 'false', 'auto',
    ),
    'ViewMode': (
        'All', 'QuickAccess',
    ),
    'ViewModeApplicationOnSetReportResult': (
        'Auto', 'Apply', 'DontApply',
    ),
    'ViewScalingMode': (
        'Auto', 'Normal', 'Large',
    ),
    'ViewStatusLocation': (
        'Auto', 'None', 'Top', 'Bottom',
    ),
    'WarningOnEditRepresentation': (
        'Show', 'DontShow', 'Auto',
    ),
    'WidthInCard': (
        'Auto', 'Full', 'Half',
    ),
    'WindowOpeningMode': (
        'Auto', 'DontBlock', 'LockOwner', 'LockWholeInterface', 'Independent', 'LockOwnerWindow',
    ),
}

# Old value names the platform accepts and converts to modern ones (8.3.24 dump measurement).
ENUM_VALUE_ALIASES = {
    'TitlesLeftDataLeft': 'ItemsLeftTitlesLeft',
    'TitlesLeftDataRight': 'ItemsRightTitlesLeft',
    'TitlesRightDataLeft': 'ItemsLeftTitlesRight',
    'TitlesRightDataRight': 'ItemsRightTitlesRight',
    'GroupBox': 'StrongSeparation',
    'Margin': 'NormalSeparation',
    'Square': 'Rect',
}

# Node types whose enum properties are checked.
ENUM_SCOPE_TYPES = (
    'Attribute', 'AutoCommandBar', 'Button', 'ButtonGroup', 'CalendarField', 'ChartField',
    'CheckBoxField', 'Column', 'ColumnGroup', 'Command', 'CommandBar', 'ContextMenu',
    'ExtendedTooltip', 'Form', 'FormattedDocumentField', 'GanttChartField', 'GraphicalSchemaField', 'HTMLDocumentField',
    'InputField', 'LabelDecoration', 'LabelField', 'Page', 'Pages', 'PeriodField',
    'PictureDecoration', 'PictureField', 'PlannerField', 'Popup', 'ProgressBarField', 'RadioButtonField',
    'SearchControlAddition', 'SearchStringAddition', 'Settings', 'SpreadSheetDocumentField', 'Table', 'TextDocumentField',
    'TrackBarField', 'UsualGroup', 'ViewStatusAddition',
)

# A value from a neighbouring enum of the same property -> the value of this type (DSL input; in XML — an error).
ENUM_INPUT_SYNONYMS = {
    'Command.Representation': {
        'PictureAndText': 'TextPicture',
    },
    'Button.Representation': {
        'TextPicture': 'PictureAndText',
    },
    'Popup.Representation': {
        'TextPicture': 'PictureAndText',
    },
    'Table.SelectionMode': {
        'Single': 'SingleRow',
        'Multiple': 'MultiRow',
    },
    'CalendarField.SelectionMode': {
        'SingleRow': 'Single',
        'MultiRow': 'Multiple',
    },
}

# Child tag order of an element (copy of form-compile; check-enum-drift and check-inline-drift keep it).
CHILD_TAG_ORDER = {
    'AutoCommandBar': 'HorizontalAlign Autofill ChildItems',
    'Button': 'Type Visible TitleHeight UserVisible Representation DefaultButton SkipOnInput Enabled DefaultItem Width AutoMaxWidth MaxWidth Height AutoMaxHeight HorizontalStretch MaxHeight VerticalStretch GroupHorizontalAlign Check GroupVerticalAlign CommandName Parameter DataPath TextColor BackColor BorderColor Font Picture Title Shape ToolTipRepresentation RepresentationInContextMenu ShapeRepresentation PictureLocation LocationInCommandBar CommandUniqueness ExtendedTooltip',
    'ButtonGroup': 'EnableContentChange Visible Title GroupVerticalAlign ToolTip HorizontalStretch GroupHorizontalAlign ToolTipRepresentation CommandSource Representation VerticalStretch ExtendedTooltip ChildItems',
    'CalendarField': 'DataPath SkipOnInput Title TitleLocation ToolTip ToolTipRepresentation Width AutoMaxWidth Height HorizontalStretch SelectionMode ShowCurrentDate ShowMonthsPanel WidthInMonths HeightInMonths ContextMenu ExtendedTooltip Events',
    'ChartField': 'DataPath Enabled Title TitleFont Visible TitleLocation GroupHorizontalAlign Width AutoMaxWidth MaxHeight MaxWidth Height AutoMaxHeight HorizontalStretch VerticalStretch ContextMenu ExtendedTooltip Events',
    'CheckBoxField': 'DataPath Visible Enabled UserVisible DefaultItem ReadOnly SkipOnInput Title TitleTextColor TitleFont TitleLocation TitleHeight ToolTip FooterHorizontalAlign HorizontalAlign ToolTipRepresentation Shortcut GroupHorizontalAlign VerticalAlign GroupVerticalAlign WarningOnEditRepresentation WarningOnEdit EditMode AutoCellHeight CellHyperlink FixingInTable ShowInHeader FooterDataPath HeaderPicture HeaderHorizontalAlign ShowInFooter CheckBoxType EditFormat ItemHeight ItemTitleHeight ItemWidth EqualItemsWidth ThreeState ContextMenu ExtendedTooltip Events',
    'ColumnGroup': 'Visible Enabled ReadOnly UserVisible EnableContentChange Title GroupVerticalAlign TitleFont TitleTextColor ToolTip ToolTipRepresentation Width Height HorizontalStretch GroupHorizontalAlign VerticalStretch Group ShowTitle ShowInHeader HeaderDataPath HeaderHorizontalAlign HeaderFormat HeaderPicture FixingInTable ExtendedTooltip ChildItems',
    'CommandBar': 'Enabled Visible EnableContentChange Title ToolTip ToolTipRepresentation Width Height HorizontalStretch VerticalStretch GroupHorizontalAlign GroupVerticalAlign HorizontalLocation CommandSource ExtendedTooltip ChildItems',
    'FormattedDocumentField': 'DataPath DefaultItem Enabled ReadOnly SkipOnInput Title TitleLocation CommandSet Font ToolTip EditMode Width AutoMaxWidth Height AutoMaxHeight BorderColor HorizontalStretch MaxWidth ContextMenu ExtendedTooltip Events',
    'GanttChartField': 'DataPath DefaultItem TitleLocation Width Height HorizontalStretch VerticalStretch ContextMenu ExtendedTooltip Table Events',
    'GraphicalSchemaField': 'DataPath DefaultItem ReadOnly Title TitleLocation WarningOnEditRepresentation Width Height Edit ContextMenu ExtendedTooltip Events',
    'HTMLDocumentField': 'DataPath DefaultItem Enabled ReadOnly SkipOnInput Title TitleTextColor TitleFont TitleLocation ToolTipRepresentation Visible WarningOnEditRepresentation Width AutoMaxWidth MaxWidth Height AutoMaxHeight MaxHeight HorizontalStretch VerticalStretch Output BorderColor ContextMenu ExtendedTooltip Events',
    'InputField': 'DataPath Visible UserVisible DefaultItem Enabled ReadOnly SkipOnInput Title TitleBackColor TitleTextColor TitleFont TitleLocation TitleHeight ToolTip ToolTipRepresentation WarningOnEditRepresentation WarningOnEdit Shortcut HorizontalAlign VerticalAlign GroupHorizontalAlign GroupVerticalAlign EditMode CellHyperlink FixingInTable AutoCellHeight ShowInHeader HeaderHorizontalAlign HeaderPicture ShowInFooter FooterDataPath FooterText FooterTextColor FooterFont FooterHorizontalAlign FooterPicture Width AutoMaxWidth MaxWidth Height AutoMaxHeight MaxHeight HorizontalStretch AllowInputEmptyMultipleValues MultipleValuesFont MultipleValuesTextColor MultipleValuesBackColor VerticalStretch Wrap MarkNegatives PasswordMode MultiLine ExtendedEdit DropListButton ChoiceButton ChoiceButtonRepresentation ClearButton SpinButton OpenButton CreateButton Mask ListChoiceMode ExtendedEditMultipleValues AutoChoiceIncomplete Format MultipleValuePictureShape QuickChoice ChoiceFoldersAndItems EditFormat AutoMarkIncomplete ChooseType AutoShowOpenButtonMode IncompleteChoiceMode ShowCheckBoxesInDropList MultipleValueDataPath MultipleValuePictureDataPath MultipleValuePresentDataPath SpellCheckingOnTextInput TypeDomainEnabled TextEdit AvailableTypes ChoiceForm ChoiceParameterLinks ChoiceParameters EditTextUpdate MinValue ChoiceButtonPicture MaxValue ChoiceList AutoCorrectionOnTextInput AutoShowClearButtonMode ChoiceListButton ChoiceListHeight DropListWidth TextColor BackColor BorderColor Font HeightControlVariant SpecialTextInputMode InputHint ChoiceHistoryOnInput TypeLink ContextMenu ExtendedTooltip Events',
    'LabelDecoration': 'UserVisible Visible Enabled Width AutoMaxWidth MaxWidth Height AutoMaxHeight MaxHeight HorizontalStretch VerticalStretch SkipOnInput TextColor Font Shortcut Title ToolTip ToolTipRepresentation GroupHorizontalAlign GroupVerticalAlign Hyperlink HorizontalAlign VerticalAlign BackColor BorderColor Border TitleHeight ContextMenu ExtendedTooltip Events',
    'LabelField': 'DataPath Visible Enabled UserVisible DefaultItem ReadOnly SkipOnInput Title TitleTextColor TitleFont TitleLocation TitleHeight ToolTip ToolTipRepresentation HorizontalAlign VerticalAlign GroupHorizontalAlign GroupVerticalAlign WarningOnEditRepresentation WarningOnEdit EditMode FixingInTable CellHyperlink AutoCellHeight FooterText ShowInHeader HeaderHorizontalAlign FooterDataPath HeaderPicture ShowInFooter FooterHorizontalAlign Width AutoMaxWidth MaxWidth Height AutoMaxHeight MaxHeight HorizontalStretch MarkNegatives VerticalStretch Format Border BorderColor Hiperlink PasswordMode TextColor BackColor Font ContextMenu ExtendedTooltip Events',
    'Page': 'Visible Enabled ReadOnly EnableContentChange UserVisible Title GroupVerticalAlign Shortcut TitleTextColor TitleFont ToolTip ToolTipRepresentation Width Height HorizontalStretch VerticalStretch ChildrenAlign Picture Format Group ChildItemsWidth HorizontalSpacing VerticalSpacing HorizontalAlign VerticalAlign ShowTitle BackColor TitleDataPath ScrollOnCompress ExtendedTooltip ChildItems',
    'Pages': 'Enabled ReadOnly EnableContentChange UserVisible Visible Title TitleFont ToolTip ToolTipRepresentation Width Height HorizontalStretch VerticalStretch GroupHorizontalAlign GroupVerticalAlign PagesRepresentation CurrentRowUse ExtendedTooltip Events ChildItems',
    'PeriodField': 'DataPath TitleLocation ContextMenu ExtendedTooltip',
    'PictureDecoration': 'Enabled Visible Width AutoMaxWidth MaxWidth Height AutoMaxHeight MaxHeight HorizontalStretch VerticalStretch SkipOnInput TextColor Font Title ToolTip ToolTipRepresentation GroupHorizontalAlign GroupVerticalAlign Hyperlink PictureSize Zoomable ImageScale NonselectedPictureText EnableStartDrag EnableDrag Picture BorderColor Border FileDragMode ContextMenu ExtendedTooltip Events',
    'PictureField': 'DataPath TitleBackColor UserVisible Visible Enabled ReadOnly SkipOnInput Title TitleTextColor TitleLocation TitleHeight ToolTip GroupHorizontalAlign GroupVerticalAlign Shortcut ToolTipRepresentation HorizontalAlign WarningOnEditRepresentation EditMode AutoCellHeight FixingInTable CellHyperlink ShowInHeader FooterDataPath HeaderPicture FooterText HeaderHorizontalAlign ShowInFooter FooterHorizontalAlign Width AutoMaxWidth MaxWidth Height AutoMaxHeight MaxHeight HorizontalStretch VerticalStretch PictureSize Zoomable Hyperlink NonselectedPictureText EnableDrag TextColor ValuesPicture BorderColor Border Font FileDragMode ContextMenu ExtendedTooltip Events',
    'PlannerField': 'DataPath TitleLocation ContextMenu ExtendedTooltip Events',
    'Popup': 'UserVisible Visible EnableContentChange Title Shape TitleTextColor TitleFont ToolTip ToolTipRepresentation VerticalStretch Width HorizontalStretch Picture CommandSource Representation BackColor ShapeRepresentation BorderColor ExtendedTooltip ChildItems',
    'ProgressBarField': 'DataPath Title Visible ReadOnly TitleLocation ToolTip ToolTipRepresentation Width AutoMaxHeight AutoMaxWidth HorizontalStretch MaxValue ShowPercent ContextMenu ExtendedTooltip',
    'RadioButtonField': 'DataPath DefaultItem Enabled SkipOnInput UserVisible Visible ReadOnly Title TitleTextColor TitleFont TitleLocation FooterHorizontalAlign TitleHeight ToolTip ToolTipRepresentation EditMode GroupHorizontalAlign Shortcut VerticalAlign GroupVerticalAlign WarningOnEditRepresentation WarningOnEdit RadioButtonType ItemHeight ItemTitleHeight ItemWidth ColumnsCount EqualColumnsWidth ChoiceList Font TextColor ContextMenu ExtendedTooltip Events',
    'SpreadSheetDocumentField': 'DataPath Enabled ReadOnly SkipOnInput UserVisible Visible DefaultItem Title TitleLocation DrawingSelectionShowMode FooterHorizontalAlign GroupHorizontalAlign ToolTip ToolTipRepresentation CommandSet Width AutoMaxWidth MaxWidth Height AutoMaxHeight MaxHeight HorizontalStretch VerticalStretch ShowGrid ShowHeaders VerticalScrollBar HorizontalScrollBar Protection SelectionShowMode Edit Output PointerType ShowGroups EnableStartDrag EnableDrag BorderColor ShowCellNames ShowRowAndColumnNames ViewScalingMode ContextMenu ExtendedTooltip Events',
    'Table': 'Representation Visible UserVisible TitleLocation CommandBarLocation Autofill Enabled TitleHeight ReadOnly SkipOnInput DefaultItem ChangeRowSet ChangeRowOrder Width AutoMaxWidth MaxWidth Height AutoMaxHeight MaxHeight HeightInTableRows HeightControlVariant AutoMaxRowsCount MaxRowsCount ChoiceMode MultipleChoice RowInputMode SelectionMode RowSelectionMode Header FooterHeight HeaderHeight Footer HorizontalScrollBar VerticalScrollBar HorizontalLines VerticalLines UseAlternationRowColor AutoInsertNewRow AutoAddIncomplete AutoMarkIncomplete SearchOnInput InitialListView InitialTreeView HorizontalStretch Output VerticalStretch EnableStartDrag EnableDrag FileDragMode DataPath Font RowPictureDataPath RowsPicture BackColor BorderColor TextColor Title BehaviorOnHorizontalCompression GroupVerticalAlign Shortcut TitleTextColor TitleFont CommandSet ToolTip ToolTipRepresentation SearchStringLocation ViewStatusLocation SearchControlLocation GroupHorizontalAlign CurrentRowUse RefreshRequest AutoRefresh AutoRefreshPeriod Period ChoiceFoldersAndItems RestoreCurrentRow RowFilter TopLevelParent ShowRoot AllowRootChoice UpdateOnDataChange UserSettingsGroup AllowGettingCurrentRowURL ViewMode SettingsNamedItemDetailedRepresentation ContextMenu AutoCommandBar ExtendedTooltip SearchStringAddition ViewStatusAddition SearchControlAddition Events ChildItems',
    'TextDocumentField': 'DataPath DefaultItem ReadOnly Title TitleFont TitleLocation EditMode ToolTip Width AutoMaxWidth Font MaxWidth Height AutoMaxHeight ContextMenu ExtendedTooltip Events',
    'TrackBarField': 'DataPath Title TitleLocation HorizontalAlign ToolTip ToolTipRepresentation Width AutoMaxWidth HorizontalStretch MaxWidth Height AutoMaxHeight MinValue MarkingAppearance MaxValue LargeStep Step MarkingStep ContextMenu ExtendedTooltip Events',
    'UsualGroup': 'UserVisible Visible Enabled ReadOnly EnableContentChange Title TitleTextColor TitleFont ToolTip ToolTipRepresentation Shortcut Width Height HorizontalStretch VerticalStretch GroupHorizontalAlign GroupVerticalAlign Group ChildrenAlign HorizontalSpacing VerticalSpacing HorizontalAlign VerticalAlign Behavior CollapsedRepresentationTitle Collapsed ControlRepresentation Representation CurrentRowUse Format ShowLeftMargin United ChildItemsWidth ShowTitle BackColor ThroughAlign TitleDataPath ExtendedTooltip Events ChildItems',
}

# ChildItems member tags and the format version they appeared in.
FORM_ELEMENT_TAGS = {
    'AutoCommandBar': '2.10',
    'Button': '2.10',
    'ButtonGroup': '2.10',
    'CalendarField': '2.10',
    'ChartField': '2.10',
    'CheckBoxField': '2.10',
    'ColumnGroup': '2.10',
    'CommandBar': '2.10',
    'ContextMenu': '2.10',
    'DendrogramField': '2.10',
    'FormattedDocumentField': '2.10',
    'GanttChartField': '2.10',
    'GeographicalSchemaField': '2.10',
    'GraphicalSchemaField': '2.10',
    'HTMLDocumentField': '2.10',
    'InputField': '2.10',
    'LabelDecoration': '2.10',
    'LabelField': '2.10',
    'PDFDocumentField': '2.14',
    'Page': '2.10',
    'Pages': '2.10',
    'PeriodField': '2.10',
    'PictureDecoration': '2.10',
    'PictureField': '2.10',
    'PlannerField': '2.10',
    'Popup': '2.10',
    'ProgressBarField': '2.10',
    'RadioButtonField': '2.10',
    'RowActionsPanel': '2.21',
    'SearchControlAddition': '2.10',
    'SearchStringAddition': '2.10',
    'SelectedItemsActionsPanel': '2.21',
    'SpreadSheetDocumentField': '2.10',
    'Table': '2.10',
    'TextDocumentField': '2.10',
    'TrackBarField': '2.10',
    'UsualGroup': '2.10',
    'ViewStatusAddition': '2.10',
}

# XSD typos the platform reads as the canonical tag.
FORM_ELEMENT_TAG_ALIASES = {
    'LableDecoration': 'LabelDecoration',
    'LableField': 'LabelField',
}

# Companion -> types that may own it.
COMPANION_PARENTS = {
    'ContextMenu': frozenset((
        'CalendarField', 'ChartField', 'CheckBoxField', 'DendrogramField', 'FormattedDocumentField', 'GanttChartField',
        'GeographicalSchemaField', 'GraphicalSchemaField', 'HTMLDocumentField', 'InputField', 'LabelDecoration', 'LabelField',
        'PDFDocumentField', 'PeriodField', 'PictureDecoration', 'PictureField', 'PlannerField', 'ProgressBarField',
        'RadioButtonField', 'SearchControlAddition', 'SearchStringAddition', 'SpreadSheetDocumentField', 'Table', 'TextDocumentField',
        'TrackBarField', 'ViewStatusAddition',
    )),
    'AutoCommandBar': frozenset((
        'Table',
    )),
    'SearchStringAddition': frozenset((
        'Table',
    )),
    'SearchControlAddition': frozenset((
        'Table',
    )),
    'ViewStatusAddition': frozenset((
        'PDFDocumentField', 'Table',
    )),
    'RowActionsPanel': frozenset((
        'AutoCommandBar', 'Button', 'ButtonGroup', 'CalendarField', 'ChartField', 'CheckBoxField',
        'ColumnGroup', 'CommandBar', 'ContextMenu', 'DendrogramField', 'FormattedDocumentField', 'GanttChartField',
        'GeographicalSchemaField', 'GraphicalSchemaField', 'HTMLDocumentField', 'InputField', 'LabelDecoration', 'LabelField',
        'PDFDocumentField', 'Page', 'Pages', 'PeriodField', 'PictureDecoration', 'PictureField',
        'PlannerField', 'Popup', 'ProgressBarField', 'RadioButtonField', 'RowActionsPanel', 'SearchControlAddition',
        'SearchStringAddition', 'SelectedItemsActionsPanel', 'SpreadSheetDocumentField', 'Table', 'TextDocumentField', 'TrackBarField',
        'UsualGroup', 'ViewStatusAddition',
    )),
    'SelectedItemsActionsPanel': frozenset((
        'AutoCommandBar', 'Button', 'ButtonGroup', 'CalendarField', 'ChartField', 'CheckBoxField',
        'ColumnGroup', 'CommandBar', 'ContextMenu', 'DendrogramField', 'FormattedDocumentField', 'GanttChartField',
        'GeographicalSchemaField', 'GraphicalSchemaField', 'HTMLDocumentField', 'InputField', 'LabelDecoration', 'LabelField',
        'PDFDocumentField', 'Page', 'Pages', 'PeriodField', 'PictureDecoration', 'PictureField',
        'PlannerField', 'Popup', 'ProgressBarField', 'RadioButtonField', 'RowActionsPanel', 'SearchControlAddition',
        'SearchStringAddition', 'SelectedItemsActionsPanel', 'SpreadSheetDocumentField', 'Table', 'TextDocumentField', 'TrackBarField',
        'UsualGroup', 'ViewStatusAddition',
    )),
}

# Types that may own <ChildItems>.
CONTAINER_TYPES = (
    'AutoCommandBar', 'ButtonGroup', 'ColumnGroup', 'CommandBar', 'ContextMenu', 'Page',
    'Pages', 'Popup', 'RowActionsPanel', 'SearchControlAddition', 'SelectedItemsActionsPanel', 'Table',
    'UsualGroup',
)

# Container -> members allowed in its ChildItems.
CHILD_ITEMS_PLACEMENT = {
    'AutoCommandBar': frozenset((
        'Button', 'ButtonGroup', 'Popup', 'SearchControlAddition', 'SearchStringAddition', 'ViewStatusAddition',
    )),
    'ButtonGroup': frozenset((
        'Button', 'ButtonGroup', 'Popup', 'SearchControlAddition', 'SearchStringAddition', 'ViewStatusAddition',
    )),
    'ColumnGroup': frozenset((
        'CheckBoxField', 'ColumnGroup', 'InputField', 'LabelField', 'PictureField',
    )),
    'CommandBar': frozenset((
        'Button', 'ButtonGroup', 'Popup', 'SearchControlAddition', 'SearchStringAddition', 'ViewStatusAddition',
    )),
    'ContextMenu': frozenset((
        'Button', 'ButtonGroup', 'Popup', 'SearchControlAddition', 'SearchStringAddition', 'ViewStatusAddition',
    )),
    'Form': frozenset((
        'Button', 'CalendarField', 'ChartField', 'CheckBoxField', 'CommandBar', 'DendrogramField',
        'FormattedDocumentField', 'GanttChartField', 'GeographicalSchemaField', 'GraphicalSchemaField', 'HTMLDocumentField', 'InputField',
        'LabelDecoration', 'LabelField', 'PDFDocumentField', 'Pages', 'PeriodField', 'PictureDecoration',
        'PictureField', 'PlannerField', 'ProgressBarField', 'RadioButtonField', 'SearchControlAddition', 'SearchStringAddition',
        'SpreadSheetDocumentField', 'Table', 'TextDocumentField', 'TrackBarField', 'UsualGroup', 'ViewStatusAddition',
    )),
    'Page': frozenset((
        'Button', 'CalendarField', 'ChartField', 'CheckBoxField', 'CommandBar', 'DendrogramField',
        'FormattedDocumentField', 'GanttChartField', 'GeographicalSchemaField', 'GraphicalSchemaField', 'HTMLDocumentField', 'InputField',
        'LabelDecoration', 'LabelField', 'PDFDocumentField', 'Pages', 'PeriodField', 'PictureDecoration',
        'PictureField', 'PlannerField', 'ProgressBarField', 'RadioButtonField', 'SearchControlAddition', 'SearchStringAddition',
        'SpreadSheetDocumentField', 'Table', 'TextDocumentField', 'TrackBarField', 'UsualGroup', 'ViewStatusAddition',
    )),
    'Pages': frozenset((
        'Page',
    )),
    'Popup': frozenset((
        'Button', 'ButtonGroup', 'Popup', 'SearchControlAddition', 'SearchStringAddition', 'ViewStatusAddition',
    )),
    'SearchControlAddition': frozenset((
        'Button', 'ButtonGroup', 'Popup', 'SearchControlAddition', 'SearchStringAddition', 'ViewStatusAddition',
    )),
    'Table': frozenset((
        'CheckBoxField', 'ColumnGroup', 'InputField', 'LabelField', 'PictureField',
    )),
    'UsualGroup': frozenset((
        'Button', 'CalendarField', 'ChartField', 'CheckBoxField', 'CommandBar', 'DendrogramField',
        'FormattedDocumentField', 'GanttChartField', 'GeographicalSchemaField', 'GraphicalSchemaField', 'HTMLDocumentField', 'InputField',
        'LabelDecoration', 'LabelField', 'PDFDocumentField', 'Pages', 'PeriodField', 'PictureDecoration',
        'PictureField', 'PlannerField', 'ProgressBarField', 'RadioButtonField', 'SearchControlAddition', 'SearchStringAddition',
        'SpreadSheetDocumentField', 'Table', 'TextDocumentField', 'TrackBarField', 'UsualGroup', 'ViewStatusAddition',
    )),
}

# Element type -> its property tags (dump corpus ∪ XSD).
ELEMENT_PROPERTY_TAGS = {
    'AutoCommandBar': frozenset((
        'AppearanceMode', 'Autofill', 'EnableContentChange', 'Enabled', 'Events', 'GroupHorizontalAlign',
        'GroupVerticalAlign', 'Height', 'HorizontalAlign', 'HorizontalStretch', 'ReadOnly', 'Shortcut',
        'Title', 'TitleFont', 'TitleTextColor', 'ToolTip', 'ToolTipRepresentation', 'UserVisible',
        'VerticalStretch', 'Visible', 'Width',
    )),
    'Button': frozenset((
        'AutoMaxHeight', 'AutoMaxWidth', 'BackColor', 'BackPicture', 'BackPictureEffect', 'BorderColor',
        'ButtonImportance', 'CardPictureAndTitleAlign', 'Check', 'CommandName', 'CommandUniqueness', 'DataPath',
        'DefaultButton', 'DefaultItem', 'Enabled', 'Events', 'Font', 'GroupHorizontalAlign',
        'GroupVerticalAlign', 'Height', 'HorizontalStretch', 'LocationInCommandBar', 'MaxHeight', 'MaxWidth',
        'MinWidth', 'OnMainServerUnavalableBehavior', 'OnlyInAllActions', 'Parameter', 'Picture', 'PictureHeight',
        'PictureLocation', 'PlacementArea', 'Representation', 'RepresentationInContextMenu', 'Shape', 'ShapeRepresentation',
        'Shortcut', 'ShowAsCard', 'SkipOnInput', 'TextColor', 'Title', 'TitleHeight',
        'ToolTipRepresentation', 'Type', 'UserVisible', 'VerticalStretch', 'Visible', 'Width',
    )),
    'ButtonGroup': frozenset((
        'CommandSource', 'EnableContentChange', 'Enabled', 'Events', 'GroupHorizontalAlign', 'GroupVerticalAlign',
        'Height', 'HorizontalStretch', 'PlacementArea', 'ReadOnly', 'Representation', 'Shortcut',
        'Title', 'TitleFont', 'TitleTextColor', 'ToolTip', 'ToolTipRepresentation', 'UserVisible',
        'VerticalStretch', 'Visible', 'Width',
    )),
    'CalendarField': frozenset((
        'AppearanceInCard', 'AutoCellHeight', 'AutoEditMode', 'AutoMaxHeight', 'AutoMaxWidth', 'AutoWidthInTable',
        'BeginOfRepresentationPeriod', 'Border', 'BorderColor', 'CalendarNavigation', 'CellHyperlink', 'CellHyperlinkDisplayVariant',
        'CellHyperlinkRepresentation', 'CellMark', 'CommandSet', 'DataPath', 'DefaultItem', 'DisplayImportance',
        'EditMode', 'EnableDrag', 'EnableStartDrag', 'Enabled', 'EndOfRepresentationPeriod', 'Events',
        'FixInCard', 'FixingInTable', 'Font', 'FooterBackColor', 'FooterDataPath', 'FooterFont',
        'FooterHorizontalAlign', 'FooterPicture', 'FooterText', 'FooterTextColor', 'GroupHorizontalAlign', 'GroupVerticalAlign',
        'HeaderHorizontalAlign', 'HeaderPicture', 'Height', 'HeightInMonths', 'HorizontalAlign', 'HorizontalStretch',
        'MarkRequiredComplete', 'MaxHeight', 'MaxWidth', 'MinWidth', 'OnMainServerUnavalableBehavior', 'ReadOnly',
        'SelectionMode', 'Shortcut', 'ShowCurrentDate', 'ShowInCard', 'ShowInFooter', 'ShowInHeader',
        'ShowMonthsPanel', 'ShowTitleInCard', 'SkipOnInput', 'Title', 'TitleBackColor', 'TitleFont',
        'TitleHeight', 'TitleLocation', 'TitleTextColor', 'ToolTip', 'ToolTipRepresentation', 'UserVisible',
        'VerticalAlign', 'VerticalStretch', 'Visible', 'WarningOnEdit', 'WarningOnEditRepresentation', 'Width',
        'WidthInCard', 'WidthInMonths',
    )),
    'ChartField': frozenset((
        'AppearanceInCard', 'AutoCellHeight', 'AutoEditMode', 'AutoMaxHeight', 'AutoMaxWidth', 'AutoWidthInTable',
        'CellHyperlink', 'CellHyperlinkDisplayVariant', 'CellHyperlinkRepresentation', 'CellMark', 'CommandSet', 'DataPath',
        'DefaultItem', 'DisplayImportance', 'EditMode', 'Enabled', 'Events', 'FixInCard',
        'FixingInTable', 'FooterBackColor', 'FooterDataPath', 'FooterFont', 'FooterHorizontalAlign', 'FooterPicture',
        'FooterText', 'FooterTextColor', 'GroupHorizontalAlign', 'GroupVerticalAlign', 'HeaderHorizontalAlign', 'HeaderPicture',
        'Height', 'HorizontalAlign', 'HorizontalStretch', 'MarkRequiredComplete', 'MaxHeight', 'MaxWidth',
        'MinWidth', 'OnMainServerUnavalableBehavior', 'ReadOnly', 'Shortcut', 'ShowInCard', 'ShowInFooter',
        'ShowInHeader', 'ShowTitleInCard', 'SkipOnInput', 'Title', 'TitleBackColor', 'TitleFont',
        'TitleHeight', 'TitleLocation', 'TitleTextColor', 'ToolTip', 'ToolTipRepresentation', 'UserVisible',
        'VerticalAlign', 'VerticalStretch', 'Visible', 'WarningOnEdit', 'WarningOnEditRepresentation', 'Width',
        'WidthInCard',
    )),
    'CheckBoxField': frozenset((
        'AppearanceInCard', 'AutoCellHeight', 'AutoEditMode', 'AutoWidthInTable', 'BackColor', 'BorderColor',
        'CellHyperlink', 'CellHyperlinkDisplayVariant', 'CellHyperlinkRepresentation', 'CellMark', 'CheckBoxType', 'CommandSet',
        'DataPath', 'DefaultItem', 'DisplayImportance', 'EditFormat', 'EditMode', 'Enabled',
        'EqualItemsWidth', 'Events', 'FixInCard', 'FixingInTable', 'Font', 'FooterBackColor',
        'FooterDataPath', 'FooterFont', 'FooterHorizontalAlign', 'FooterPicture', 'FooterText', 'FooterTextColor',
        'GroupHorizontalAlign', 'GroupVerticalAlign', 'HeaderHorizontalAlign', 'HeaderPicture', 'HorizontalAlign', 'HorizontalStretch',
        'ItemHeight', 'ItemTitleHeight', 'ItemWidth', 'MarkRequiredComplete', 'OnMainServerUnavalableBehavior', 'ReadOnly',
        'Shortcut', 'ShowInCard', 'ShowInFooter', 'ShowInHeader', 'ShowTitleInCard', 'SkipOnInput',
        'TextColor', 'ThreeState', 'Title', 'TitleBackColor', 'TitleFont', 'TitleHeight',
        'TitleLocation', 'TitleTextColor', 'ToolTip', 'ToolTipRepresentation', 'TumblerRepresentation', 'UserVisible',
        'VerticalAlign', 'Visible', 'WarningOnEdit', 'WarningOnEditRepresentation', 'WidthInCard',
    )),
    'ColumnGroup': frozenset((
        'EnableContentChange', 'Enabled', 'Events', 'FixInCard', 'FixingInTable', 'Group',
        'GroupHorizontalAlign', 'GroupVerticalAlign', 'HeaderDataPath', 'HeaderFormat', 'HeaderHorizontalAlign', 'HeaderPicture',
        'Height', 'HorizontalStretch', 'ReadOnly', 'Shortcut', 'ShowInCard', 'ShowInHeader',
        'ShowTitle', 'ShowTitleInCard', 'Title', 'TitleBackColor', 'TitleFont', 'TitleTextColor',
        'ToolTip', 'ToolTipRepresentation', 'UserVisible', 'VerticalStretch', 'Visible', 'Width',
    )),
    'CommandBar': frozenset((
        'AppearanceMode', 'CommandSource', 'EnableContentChange', 'Enabled', 'Events', 'GroupHorizontalAlign',
        'GroupVerticalAlign', 'Height', 'HorizontalLocation', 'HorizontalStretch', 'ReadOnly', 'Shortcut',
        'Title', 'TitleFont', 'TitleTextColor', 'ToolTip', 'ToolTipRepresentation', 'UserVisible',
        'VerticalStretch', 'Visible', 'Width',
    )),
    'ContextMenu': frozenset((
        'Autofill', 'EnableContentChange', 'Enabled', 'Events', 'GroupHorizontalAlign', 'GroupVerticalAlign',
        'Height', 'HorizontalStretch', 'ReadOnly', 'Shortcut', 'Title', 'TitleFont',
        'TitleTextColor', 'ToolTip', 'ToolTipRepresentation', 'UserVisible', 'VerticalStretch', 'Visible',
        'Width',
    )),
    'DendrogramField': frozenset((
        'AppearanceInCard', 'AutoCellHeight', 'AutoEditMode', 'AutoMaxHeight', 'AutoMaxWidth', 'AutoWidthInTable',
        'CellHyperlink', 'CellHyperlinkDisplayVariant', 'CellHyperlinkRepresentation', 'CellMark', 'CommandSet', 'DataPath',
        'DefaultItem', 'DisplayImportance', 'EditMode', 'Enabled', 'Events', 'FixInCard',
        'FixingInTable', 'FooterBackColor', 'FooterDataPath', 'FooterFont', 'FooterHorizontalAlign', 'FooterPicture',
        'FooterText', 'FooterTextColor', 'GroupHorizontalAlign', 'GroupVerticalAlign', 'HeaderHorizontalAlign', 'HeaderPicture',
        'Height', 'HorizontalAlign', 'HorizontalStretch', 'MarkRequiredComplete', 'MaxHeight', 'MaxWidth',
        'MinWidth', 'OnMainServerUnavalableBehavior', 'ReadOnly', 'Shortcut', 'ShowInCard', 'ShowInFooter',
        'ShowInHeader', 'ShowTitleInCard', 'SkipOnInput', 'Title', 'TitleBackColor', 'TitleFont',
        'TitleHeight', 'TitleLocation', 'TitleTextColor', 'ToolTip', 'ToolTipRepresentation', 'UserVisible',
        'VerticalAlign', 'VerticalStretch', 'Visible', 'WarningOnEdit', 'WarningOnEditRepresentation', 'Width',
        'WidthInCard',
    )),
    'FormattedDocumentField': frozenset((
        'AppearanceInCard', 'AutoCellHeight', 'AutoEditMode', 'AutoMaxHeight', 'AutoMaxWidth', 'AutoWidthInTable',
        'BackColor', 'BorderColor', 'CellHyperlink', 'CellHyperlinkDisplayVariant', 'CellHyperlinkRepresentation', 'CellMark',
        'CommandSet', 'DataPath', 'DefaultItem', 'DisplayImportance', 'EditMode', 'Enabled',
        'Events', 'FixInCard', 'FixingInTable', 'Font', 'FooterBackColor', 'FooterDataPath',
        'FooterFont', 'FooterHorizontalAlign', 'FooterPicture', 'FooterText', 'FooterTextColor', 'GroupHorizontalAlign',
        'GroupVerticalAlign', 'HeaderHorizontalAlign', 'HeaderPicture', 'Height', 'HorizontalAlign', 'HorizontalStretch',
        'MarkRequiredComplete', 'MaxHeight', 'MaxWidth', 'MinWidth', 'OnMainServerUnavalableBehavior', 'Output',
        'ReadOnly', 'Shortcut', 'ShowInCard', 'ShowInFooter', 'ShowInHeader', 'ShowTitleInCard',
        'SkipOnInput', 'TextColor', 'Title', 'TitleBackColor', 'TitleFont', 'TitleHeight',
        'TitleLocation', 'TitleTextColor', 'ToolTip', 'ToolTipRepresentation', 'UserVisible', 'VerticalAlign',
        'VerticalStretch', 'Visible', 'WarningOnEdit', 'WarningOnEditRepresentation', 'Width', 'WidthInCard',
    )),
    'GanttChartField': frozenset((
        'AppearanceInCard', 'AutoCellHeight', 'AutoEditMode', 'AutoMaxHeight', 'AutoMaxWidth', 'AutoWidthInTable',
        'CellHyperlink', 'CellHyperlinkDisplayVariant', 'CellHyperlinkRepresentation', 'CellMark', 'CommandSet', 'DataPath',
        'DefaultItem', 'DisplayImportance', 'EditMode', 'Enabled', 'Events', 'FixInCard',
        'FixingInTable', 'FooterBackColor', 'FooterDataPath', 'FooterFont', 'FooterHorizontalAlign', 'FooterPicture',
        'FooterText', 'FooterTextColor', 'GroupHorizontalAlign', 'GroupVerticalAlign', 'HeaderHorizontalAlign', 'HeaderPicture',
        'Height', 'HorizontalAlign', 'HorizontalStretch', 'IntervalsSelectionMode', 'MarkRequiredComplete', 'MaxHeight',
        'MaxWidth', 'MinWidth', 'OnMainServerUnavalableBehavior', 'ReadOnly', 'Shortcut', 'ShowHorizontalLinesFlag',
        'ShowInCard', 'ShowInFooter', 'ShowInHeader', 'ShowTitleInCard', 'ShowVerticalLinesFlag', 'SkipOnInput',
        'Table', 'TableLocation', 'Title', 'TitleBackColor', 'TitleFont', 'TitleHeight',
        'TitleLocation', 'TitleTextColor', 'ToolTip', 'ToolTipRepresentation', 'UserVisible', 'ValuesSelectionMode',
        'VerticalAlign', 'VerticalStretch', 'Visible', 'WarningOnEdit', 'WarningOnEditRepresentation', 'Width',
        'WidthInCard',
    )),
    'GeographicalSchemaField': frozenset((
        'AppearanceInCard', 'AutoCellHeight', 'AutoEditMode', 'AutoMaxHeight', 'AutoMaxWidth', 'AutoWidthInTable',
        'BorderColor', 'CellHyperlink', 'CellHyperlinkDisplayVariant', 'CellHyperlinkRepresentation', 'CellMark', 'CommandSet',
        'DataPath', 'DefaultItem', 'DisplayImportance', 'EditMode', 'Enabled', 'Events',
        'FixInCard', 'FixingInTable', 'FooterBackColor', 'FooterDataPath', 'FooterFont', 'FooterHorizontalAlign',
        'FooterPicture', 'FooterText', 'FooterTextColor', 'GroupHorizontalAlign', 'GroupVerticalAlign', 'HeaderHorizontalAlign',
        'HeaderPicture', 'Height', 'HorizontalAlign', 'HorizontalStretch', 'MarkRequiredComplete', 'MaxHeight',
        'MaxWidth', 'MinWidth', 'OnMainServerUnavalableBehavior', 'Output', 'ReadOnly', 'Shortcut',
        'ShowInCard', 'ShowInFooter', 'ShowInHeader', 'ShowTitleInCard', 'SkipOnInput', 'Title',
        'TitleBackColor', 'TitleFont', 'TitleHeight', 'TitleLocation', 'TitleTextColor', 'ToolTip',
        'ToolTipRepresentation', 'UserVisible', 'VerticalAlign', 'VerticalStretch', 'Visible', 'WarningOnEdit',
        'WarningOnEditRepresentation', 'Width', 'WidthInCard',
    )),
    'GraphicalSchemaField': frozenset((
        'AppearanceInCard', 'AutoCellHeight', 'AutoEditMode', 'AutoMaxHeight', 'AutoMaxWidth', 'AutoWidthInTable',
        'BorderColor', 'CellHyperlink', 'CellHyperlinkDisplayVariant', 'CellHyperlinkRepresentation', 'CellMark', 'CommandSet',
        'DataPath', 'DefaultItem', 'DisplayImportance', 'Edit', 'EditMode', 'Enabled',
        'Events', 'FixInCard', 'FixingInTable', 'FooterBackColor', 'FooterDataPath', 'FooterFont',
        'FooterHorizontalAlign', 'FooterPicture', 'FooterText', 'FooterTextColor', 'GroupHorizontalAlign', 'GroupVerticalAlign',
        'HeaderHorizontalAlign', 'HeaderPicture', 'Height', 'HorizontalAlign', 'HorizontalStretch', 'MarkRequiredComplete',
        'MaxHeight', 'MaxWidth', 'MinWidth', 'OnMainServerUnavalableBehavior', 'Output', 'ReadOnly',
        'Shortcut', 'ShowInCard', 'ShowInFooter', 'ShowInHeader', 'ShowTitleInCard', 'SkipOnInput',
        'Title', 'TitleBackColor', 'TitleFont', 'TitleHeight', 'TitleLocation', 'TitleTextColor',
        'ToolTip', 'ToolTipRepresentation', 'UserVisible', 'VerticalAlign', 'VerticalStretch', 'Visible',
        'WarningOnEdit', 'WarningOnEditRepresentation', 'Width', 'WidthInCard',
    )),
    'HTMLDocumentField': frozenset((
        'AppearanceInCard', 'AutoCellHeight', 'AutoEditMode', 'AutoMaxHeight', 'AutoMaxWidth', 'AutoWidthInTable',
        'Border', 'BorderColor', 'CellHyperlink', 'CellHyperlinkDisplayVariant', 'CellHyperlinkRepresentation', 'CellMark',
        'CommandSet', 'DataPath', 'DefaultItem', 'DisplayImportance', 'EditMode', 'Enabled',
        'Events', 'FixInCard', 'FixingInTable', 'FooterBackColor', 'FooterDataPath', 'FooterFont',
        'FooterHorizontalAlign', 'FooterPicture', 'FooterText', 'FooterTextColor', 'GroupHorizontalAlign', 'GroupVerticalAlign',
        'HeaderHorizontalAlign', 'HeaderPicture', 'Height', 'HorizontalAlign', 'HorizontalStretch', 'MarkRequiredComplete',
        'MaxHeight', 'MaxWidth', 'MinWidth', 'OnMainServerUnavalableBehavior', 'Output', 'ReadOnly',
        'Shortcut', 'ShowInCard', 'ShowInFooter', 'ShowInHeader', 'ShowTitleInCard', 'SkipOnInput',
        'Title', 'TitleBackColor', 'TitleFont', 'TitleHeight', 'TitleLocation', 'TitleTextColor',
        'ToolTip', 'ToolTipRepresentation', 'UserVisible', 'VerticalAlign', 'VerticalStretch', 'Visible',
        'WarningOnEdit', 'WarningOnEditRepresentation', 'Width', 'WidthInCard',
    )),
    'InputField': frozenset((
        'AllowInputEmptyMultipleValues', 'AllowMultipleValuesDuplicates', 'AppearanceInCard', 'AutoCapitalizationOnTextInput', 'AutoCellHeight', 'AutoChoiceIncomplete',
        'AutoCorrectionOnTextInput', 'AutoEditMode', 'AutoMarkIncomplete', 'AutoMaxHeight', 'AutoMaxWidth', 'AutoShowClearButtonMode',
        'AutoShowOpenButtonMode', 'AutoWidthInTable', 'AutofillHint', 'AvailableTypes', 'BackColor', 'BorderColor',
        'CellHyperlink', 'CellHyperlinkDisplayVariant', 'CellHyperlinkRepresentation', 'CellMark', 'ChoiceButton', 'ChoiceButtonPicture',
        'ChoiceButtonRepresentation', 'ChoiceButtonTitle', 'ChoiceFoldersAndItems', 'ChoiceForm', 'ChoiceHistoryOnInput', 'ChoiceList',
        'ChoiceListButton', 'ChoiceListHeight', 'ChoiceParameterLinks', 'ChoiceParameters', 'ChooseType', 'ClearButton',
        'CommandSet', 'CreateButton', 'DataPath', 'DefaultItem', 'DisplayImportance', 'DropListButton',
        'DropListHint', 'DropListWidth', 'EditFormat', 'EditMode', 'EditTextUpdate', 'Enabled',
        'Events', 'ExtendedEdit', 'ExtendedEditMultipleValues', 'FixInCard', 'FixingInTable', 'Font',
        'FooterBackColor', 'FooterDataPath', 'FooterFont', 'FooterHorizontalAlign', 'FooterPicture', 'FooterText',
        'FooterTextColor', 'Format', 'GroupHorizontalAlign', 'GroupVerticalAlign', 'HeaderHorizontalAlign', 'HeaderPicture',
        'Height', 'HeightControlVariant', 'HorizontalAlign', 'HorizontalStretch', 'IncompleteChoiceMode', 'InputHint',
        'ListChoiceMode', 'MarkNegatives', 'MarkRequiredComplete', 'Mask', 'MaxHeight', 'MaxValue',
        'MaxWidth', 'MinValue', 'MinWidth', 'MultiLine', 'MultipleValueDataPath', 'MultipleValuePictureDataPath',
        'MultipleValuePictureShape', 'MultipleValuePictureSize', 'MultipleValuePresentDataPath', 'MultipleValuesBackColor', 'MultipleValuesFont', 'MultipleValuesHyperlink',
        'MultipleValuesPicture', 'MultipleValuesTextColor', 'OnMainServerUnavalableBehavior', 'OnScreenKeyboardReturnKeyText', 'OpenButton', 'PasswordMode',
        'Picture', 'QuickChoice', 'ReadOnly', 'Shortcut', 'ShowCheckBoxesInDropList', 'ShowInCard',
        'ShowInFooter', 'ShowInHeader', 'ShowTitleInCard', 'SkipOnInput', 'SpecialTextInputMode', 'SpellCheckingOnTextInput',
        'SpinButton', 'TextColor', 'TextEdit', 'TextSize', 'TimeChoiceMode', 'Title',
        'TitleBackColor', 'TitleFont', 'TitleHeight', 'TitleLocation', 'TitleTextColor', 'ToolTip',
        'ToolTipRepresentation', 'TypeDomainEnabled', 'TypeLink', 'UserVisible', 'VerticalAlign', 'VerticalStretch',
        'Visible', 'WarningOnEdit', 'WarningOnEditRepresentation', 'Width', 'WidthInCard', 'Wrap',
    )),
    'LabelDecoration': frozenset((
        'AutoMaxHeight', 'AutoMaxWidth', 'BackColor', 'Border', 'BorderColor', 'Enabled',
        'Events', 'Font', 'GroupHorizontalAlign', 'GroupVerticalAlign', 'Height', 'HorizontalAlign',
        'HorizontalStretch', 'Hyperlink', 'MaxHeight', 'MaxWidth', 'MinWidth', 'OnMainServerUnavalableBehavior',
        'Shortcut', 'SkipOnInput', 'TextColor', 'Title', 'TitleHeight', 'ToolTip',
        'ToolTipRepresentation', 'UserVisible', 'VerticalAlign', 'VerticalStretch', 'Visible', 'Width',
    )),
    'LabelField': frozenset((
        'AppearanceInCard', 'AutoCellHeight', 'AutoEditMode', 'AutoMaxHeight', 'AutoMaxWidth', 'AutoWidthInTable',
        'BackColor', 'Border', 'BorderColor', 'CellHyperlink', 'CellHyperlinkDisplayVariant', 'CellHyperlinkRepresentation',
        'CellMark', 'CommandSet', 'DataPath', 'DefaultItem', 'DisplayImportance', 'EditMode',
        'Enabled', 'Events', 'FixInCard', 'FixingInTable', 'Font', 'FooterBackColor',
        'FooterDataPath', 'FooterFont', 'FooterHorizontalAlign', 'FooterPicture', 'FooterText', 'FooterTextColor',
        'Format', 'GroupHorizontalAlign', 'GroupVerticalAlign', 'HeaderHorizontalAlign', 'HeaderPicture', 'Height',
        'Hiperlink', 'HorizontalAlign', 'HorizontalStretch', 'MarkNegatives', 'MarkRequiredComplete', 'MaxHeight',
        'MaxWidth', 'MinWidth', 'OnMainServerUnavalableBehavior', 'PasswordMode', 'ReadOnly', 'Shortcut',
        'ShowInCard', 'ShowInFooter', 'ShowInHeader', 'ShowTitleInCard', 'SkipOnInput', 'TextColor',
        'Title', 'TitleBackColor', 'TitleFont', 'TitleHeight', 'TitleLocation', 'TitleTextColor',
        'ToolTip', 'ToolTipRepresentation', 'UseCopy', 'UserVisible', 'VerticalAlign', 'VerticalStretch',
        'Visible', 'WarningOnEdit', 'WarningOnEditRepresentation', 'Width', 'WidthInCard',
    )),
    'PDFDocumentField': frozenset((
        'AppearanceInCard', 'AutoCellHeight', 'AutoEditMode', 'AutoMaxHeight', 'AutoMaxWidth', 'AutoWidthInTable',
        'BorderColor', 'CellHyperlink', 'CellHyperlinkDisplayVariant', 'CellHyperlinkRepresentation', 'CellMark', 'CommandSet',
        'CurrentPageNumber', 'DataPath', 'DefaultItem', 'DisplayImportance', 'EditMode', 'Enabled',
        'Events', 'FixInCard', 'FixingInTable', 'FooterBackColor', 'FooterDataPath', 'FooterFont',
        'FooterHorizontalAlign', 'FooterPicture', 'FooterText', 'FooterTextColor', 'GroupHorizontalAlign', 'GroupVerticalAlign',
        'HeaderHorizontalAlign', 'HeaderPicture', 'Height', 'HorizontalAlign', 'HorizontalStretch', 'MarkRequiredComplete',
        'MaxHeight', 'MaxWidth', 'MinWidth', 'OnMainServerUnavalableBehavior', 'Orientation', 'Output',
        'ReadOnly', 'Scale', 'Shortcut', 'ShowInCard', 'ShowInFooter', 'ShowInHeader',
        'ShowTitleInCard', 'SkipOnInput', 'Title', 'TitleBackColor', 'TitleFont', 'TitleHeight',
        'TitleLocation', 'TitleTextColor', 'ToolTip', 'ToolTipRepresentation', 'UserVisible', 'VerticalAlign',
        'VerticalStretch', 'ViewStatusLocation', 'Visible', 'WarningOnEdit', 'WarningOnEditRepresentation', 'Width',
        'WidthInCard',
    )),
    'Page': frozenset((
        'BackColor', 'ChildItemsTitleLocation', 'ChildItemsWidth', 'ChildrenAlign', 'EnableContentChange', 'Enabled',
        'Events', 'Format', 'Group', 'GroupHorizontalAlign', 'GroupVerticalAlign', 'Height',
        'HorizontalAlign', 'HorizontalSpacing', 'HorizontalStretch', 'Picture', 'ReadOnly', 'ScrollOnCompress',
        'Shortcut', 'ShowTitle', 'Title', 'TitleDataPath', 'TitleFont', 'TitleTextColor',
        'ToolTip', 'ToolTipRepresentation', 'UserVisible', 'VerticalAlign', 'VerticalSpacing', 'VerticalStretch',
        'Visible', 'Width',
    )),
    'Pages': frozenset((
        'AssociatedTableElementId', 'CurrentRowUse', 'EnableContentChange', 'Enabled', 'Events', 'GroupHorizontalAlign',
        'GroupVerticalAlign', 'Height', 'HorizontalStretch', 'PagesRepresentation', 'ReadOnly', 'Shortcut',
        'Title', 'TitleFont', 'TitleTextColor', 'ToolTip', 'ToolTipRepresentation', 'UserVisible',
        'VerticalStretch', 'Visible', 'Width',
    )),
    'PeriodField': frozenset((
        'AppearanceInCard', 'AutoCellHeight', 'AutoEditMode', 'AutoMaxHeight', 'AutoMaxWidth', 'AutoWidthInTable',
        'Border', 'BorderColor', 'CellHyperlink', 'CellHyperlinkDisplayVariant', 'CellHyperlinkRepresentation', 'CellMark',
        'CommandSet', 'DataPath', 'DefaultItem', 'DisplayImportance', 'EditMode', 'Enabled',
        'Events', 'FixInCard', 'FixingInTable', 'Font', 'FooterBackColor', 'FooterDataPath',
        'FooterFont', 'FooterHorizontalAlign', 'FooterPicture', 'FooterText', 'FooterTextColor', 'GroupHorizontalAlign',
        'GroupVerticalAlign', 'HeaderHorizontalAlign', 'HeaderPicture', 'Height', 'HorizontalAlign', 'HorizontalStretch',
        'MarkRequiredComplete', 'MaxHeight', 'MaxWidth', 'MinWidth', 'OnMainServerUnavalableBehavior', 'ReadOnly',
        'Shortcut', 'ShowInCard', 'ShowInFooter', 'ShowInHeader', 'ShowTitleInCard', 'SkipOnInput',
        'Title', 'TitleBackColor', 'TitleFont', 'TitleHeight', 'TitleLocation', 'TitleTextColor',
        'ToolTip', 'ToolTipRepresentation', 'UserVisible', 'VerticalAlign', 'VerticalStretch', 'Visible',
        'WarningOnEdit', 'WarningOnEditRepresentation', 'Width', 'WidthInCard',
    )),
    'PictureDecoration': frozenset((
        'AutoMaxHeight', 'AutoMaxWidth', 'BackgroundShowMode', 'Border', 'BorderColor', 'EnableDrag',
        'EnableStartDrag', 'Enabled', 'Events', 'FileDragMode', 'Font', 'GroupHorizontalAlign',
        'GroupVerticalAlign', 'Height', 'HorizontalStretch', 'Hyperlink', 'ImageScale', 'MaxHeight',
        'MaxWidth', 'MinWidth', 'NonselectedPictureText', 'OnMainServerUnavalableBehavior', 'Picture', 'PictureColor',
        'PictureSize', 'Shortcut', 'SkipOnInput', 'TextColor', 'Title', 'ToolTip',
        'ToolTipRepresentation', 'UserVisible', 'VerticalStretch', 'Visible', 'Width', 'Zoomable',
    )),
    'PictureField': frozenset((
        'AppearanceInCard', 'AutoCellHeight', 'AutoEditMode', 'AutoMaxHeight', 'AutoMaxWidth', 'AutoWidthInTable',
        'BackgroundShowMode', 'Border', 'BorderColor', 'CellHyperlink', 'CellHyperlinkDisplayVariant', 'CellHyperlinkRepresentation',
        'CellMark', 'CommandSet', 'DataPath', 'DefaultItem', 'DisplayImportance', 'EditMode',
        'EnableDrag', 'EnableStartDrag', 'Enabled', 'Events', 'FileDragMode', 'FixInCard',
        'FixingInTable', 'Font', 'FooterBackColor', 'FooterDataPath', 'FooterFont', 'FooterHorizontalAlign',
        'FooterPicture', 'FooterText', 'FooterTextColor', 'GroupHorizontalAlign', 'GroupVerticalAlign', 'HeaderHorizontalAlign',
        'HeaderPicture', 'Height', 'HorizontalAlign', 'HorizontalStretch', 'Hyperlink', 'ImageScale',
        'MarkRequiredComplete', 'MaxHeight', 'MaxWidth', 'MinWidth', 'NonselectedPictureText', 'OnMainServerUnavalableBehavior',
        'PictureColor', 'PictureSize', 'ReadOnly', 'Shortcut', 'ShowInCard', 'ShowInFooter',
        'ShowInHeader', 'ShowTitleInCard', 'SkipOnInput', 'TextColor', 'Title', 'TitleBackColor',
        'TitleFont', 'TitleHeight', 'TitleLocation', 'TitleTextColor', 'ToolTip', 'ToolTipRepresentation',
        'UserVisible', 'ValuesPicture', 'VerticalAlign', 'VerticalStretch', 'Visible', 'WarningOnEdit',
        'WarningOnEditRepresentation', 'Width', 'WidthInCard', 'Zoomable',
    )),
    'PlannerField': frozenset((
        'AppearanceInCard', 'AutoCellHeight', 'AutoEditMode', 'AutoMaxHeight', 'AutoMaxWidth', 'AutoWidthInTable',
        'CellHyperlink', 'CellHyperlinkDisplayVariant', 'CellHyperlinkRepresentation', 'CellMark', 'CommandSet', 'DataPath',
        'DefaultItem', 'DimensionItemHyperlink', 'DisplayImportance', 'EditMode', 'EnableDrag', 'EnableStartDrag',
        'Enabled', 'Events', 'FixInCard', 'FixingInTable', 'FooterBackColor', 'FooterDataPath',
        'FooterFont', 'FooterHorizontalAlign', 'FooterPicture', 'FooterText', 'FooterTextColor', 'GroupHorizontalAlign',
        'GroupVerticalAlign', 'HeaderHorizontalAlign', 'HeaderPicture', 'Height', 'HorizontalAlign', 'HorizontalStretch',
        'MarkRequiredComplete', 'MaxHeight', 'MaxWidth', 'MinWidth', 'OnMainServerUnavalableBehavior', 'ReadOnly',
        'Shortcut', 'ShowInCard', 'ShowInFooter', 'ShowInHeader', 'ShowTitleInCard', 'SkipOnInput',
        'TimeScaleItemHyperlink', 'Title', 'TitleBackColor', 'TitleFont', 'TitleHeight', 'TitleLocation',
        'TitleTextColor', 'ToolTip', 'ToolTipRepresentation', 'UserVisible', 'VerticalAlign', 'VerticalStretch',
        'Visible', 'WarningOnEdit', 'WarningOnEditRepresentation', 'Width', 'WidthInCard', 'WrappedTimeScaleHeaderHyperlink',
    )),
    'Popup': frozenset((
        'BackColor', 'BorderColor', 'CommandSource', 'EnableContentChange', 'Enabled', 'Events',
        'GroupHorizontalAlign', 'GroupVerticalAlign', 'Height', 'HorizontalStretch', 'Importance', 'Picture',
        'PlacementArea', 'ReadOnly', 'Representation', 'Shape', 'ShapeRepresentation', 'Shortcut',
        'Title', 'TitleFont', 'TitleTextColor', 'ToolTip', 'ToolTipRepresentation', 'UserVisible',
        'VerticalStretch', 'Visible', 'Width',
    )),
    'ProgressBarField': frozenset((
        'AppearanceInCard', 'AutoCellHeight', 'AutoEditMode', 'AutoMaxHeight', 'AutoMaxWidth', 'AutoWidthInTable',
        'BorderColor', 'CellHyperlink', 'CellHyperlinkDisplayVariant', 'CellHyperlinkRepresentation', 'CellMark', 'CommandSet',
        'DataPath', 'DefaultItem', 'DisplayImportance', 'EditMode', 'Enabled', 'Events',
        'FixInCard', 'FixingInTable', 'FooterBackColor', 'FooterDataPath', 'FooterFont', 'FooterHorizontalAlign',
        'FooterPicture', 'FooterText', 'FooterTextColor', 'GroupHorizontalAlign', 'GroupVerticalAlign', 'HeaderHorizontalAlign',
        'HeaderPicture', 'Height', 'HorizontalAlign', 'HorizontalStretch', 'MarkRequiredComplete', 'MaxHeight',
        'MaxValue', 'MaxWidth', 'MinValue', 'MinWidth', 'OnMainServerUnavalableBehavior', 'Orientation',
        'ReadOnly', 'Representation', 'Shortcut', 'ShowInCard', 'ShowInFooter', 'ShowInHeader',
        'ShowPercent', 'ShowTitleInCard', 'SkipOnInput', 'Title', 'TitleBackColor', 'TitleFont',
        'TitleHeight', 'TitleLocation', 'TitleTextColor', 'ToolTip', 'ToolTipRepresentation', 'UserVisible',
        'VerticalAlign', 'VerticalStretch', 'Visible', 'WarningOnEdit', 'WarningOnEditRepresentation', 'Width',
        'WidthInCard',
    )),
    'RadioButtonField': frozenset((
        'AppearanceInCard', 'AutoCellHeight', 'AutoEditMode', 'AutoWidthInTable', 'BackColor', 'BorderColor',
        'CellHyperlink', 'CellHyperlinkDisplayVariant', 'CellHyperlinkRepresentation', 'CellMark', 'ChoiceList', 'ColumnsCount',
        'CommandSet', 'DataPath', 'DefaultItem', 'DisplayImportance', 'EditMode', 'Enabled',
        'EqualColumnsWidth', 'Events', 'FixInCard', 'FixingInTable', 'Font', 'FooterBackColor',
        'FooterDataPath', 'FooterFont', 'FooterHorizontalAlign', 'FooterPicture', 'FooterText', 'FooterTextColor',
        'GroupHorizontalAlign', 'GroupVerticalAlign', 'HeaderHorizontalAlign', 'HeaderPicture', 'HorizontalAlign', 'HorizontalStretch',
        'ItemHeight', 'ItemTitleHeight', 'ItemWidth', 'MarkRequiredComplete', 'OnMainServerUnavalableBehavior', 'Orientation',
        'RadioButtonType', 'ReadOnly', 'Shortcut', 'ShowInCard', 'ShowInFooter', 'ShowInHeader',
        'ShowTitleInCard', 'SkipOnInput', 'TextColor', 'Title', 'TitleBackColor', 'TitleFont',
        'TitleHeight', 'TitleLocation', 'TitleTextColor', 'ToolTip', 'ToolTipRepresentation', 'TumblerRepresentation',
        'UserVisible', 'VerticalAlign', 'Visible', 'WarningOnEdit', 'WarningOnEditRepresentation', 'WidthInCard',
    )),
    'RowActionsPanel': frozenset((
        'AppearanceMode', 'EnableContentChange', 'Enabled', 'Events', 'FillStdCommands', 'GroupHorizontalAlign',
        'GroupVerticalAlign', 'HAlign', 'Height', 'HorizontalStretch', 'ReadOnly', 'Shortcut',
        'Title', 'TitleFont', 'TitleTextColor', 'ToolTip', 'ToolTipRepresentation', 'UserVisible',
        'VerticalStretch', 'Visible', 'Width',
    )),
    'SearchControlAddition': frozenset((
        'AdditionSource', 'AutoMaxWidth', 'BackColor', 'BorderColor', 'Enabled', 'Events',
        'Font', 'GroupHorizontalAlign', 'GroupVerticalAlign', 'HorizontalStretch', 'MaxWidth', 'MinWidth',
        'PlacementArea', 'Source', 'TextColor', 'Title', 'ToolTip', 'ToolTipRepresentation',
        'UserVisible', 'Visible', 'Width',
    )),
    'SearchStringAddition': frozenset((
        'AdditionSource', 'AutoMaxWidth', 'BackColor', 'BorderColor', 'Enabled', 'Events',
        'Font', 'GroupHorizontalAlign', 'GroupVerticalAlign', 'HorizontalStretch', 'MaxWidth', 'MinWidth',
        'PlacementArea', 'Source', 'TextColor', 'Title', 'ToolTip', 'ToolTipRepresentation',
        'UserVisible', 'Visible', 'Width',
    )),
    'SelectedItemsActionsPanel': frozenset((
        'AppearanceMode', 'EnableContentChange', 'Enabled', 'Events', 'FillStdCommands', 'GroupHorizontalAlign',
        'GroupVerticalAlign', 'HAlign', 'Height', 'HorizontalStretch', 'ReadOnly', 'Shortcut',
        'Title', 'TitleFont', 'TitleTextColor', 'ToolTip', 'ToolTipRepresentation', 'UserVisible',
        'VerticalStretch', 'Visible', 'Width',
    )),
    'SpreadSheetDocumentField': frozenset((
        'AppearanceInCard', 'AutoCellHeight', 'AutoEditMode', 'AutoMaxHeight', 'AutoMaxWidth', 'AutoWidthInTable',
        'BlackAndWhiteView', 'BorderColor', 'CellActionsButtonViewMode', 'CellHyperlink', 'CellHyperlinkDisplayVariant', 'CellHyperlinkRepresentation',
        'CellMark', 'CommandSet', 'DataPath', 'DefaultItem', 'DisplayImportance', 'DrawingSelectionShowMode',
        'Edit', 'EditMode', 'EnableDrag', 'EnableStartDrag', 'Enabled', 'Events',
        'FixInCard', 'FixingInTable', 'FooterBackColor', 'FooterDataPath', 'FooterFont', 'FooterHorizontalAlign',
        'FooterPicture', 'FooterText', 'FooterTextColor', 'GroupHorizontalAlign', 'GroupVerticalAlign', 'HeaderHorizontalAlign',
        'HeaderPicture', 'Height', 'HorizontalAlign', 'HorizontalScrollBar', 'HorizontalStretch', 'MarkRequiredComplete',
        'MaxHeight', 'MaxWidth', 'MinWidth', 'OnMainServerUnavalableBehavior', 'Output', 'PointerType',
        'Protection', 'ReadOnly', 'SelectionShowMode', 'Shortcut', 'ShowCellNames', 'ShowGrid',
        'ShowGroups', 'ShowHeaders', 'ShowInCard', 'ShowInFooter', 'ShowInHeader', 'ShowRowAndColumnNames',
        'ShowTitleInCard', 'SkipOnInput', 'SpreadsheetDocumentMultipleSelectionPanelViewMode', 'Title', 'TitleBackColor', 'TitleFont',
        'TitleHeight', 'TitleLocation', 'TitleTextColor', 'ToolTip', 'ToolTipRepresentation', 'UserVisible',
        'VerticalAlign', 'VerticalScrollBar', 'VerticalStretch', 'ViewScalingMode', 'Visible', 'WarningOnEdit',
        'WarningOnEditRepresentation', 'Width', 'WidthInCard',
    )),
    'Table': frozenset((
        'AllowGettingCurrentRowURL', 'AllowRootChoice', 'AutoAddIncomplete', 'AutoInsertNewRow', 'AutoMarkIncomplete', 'AutoMaxCardHeight',
        'AutoMaxHeight', 'AutoMaxRowsCount', 'AutoMaxWidth', 'AutoRefresh', 'AutoRefreshPeriod', 'Autofill',
        'BackColor', 'BehaviorOnHorizontalCompression', 'BorderColor', 'CardBehaviorOnVerticalCompression', 'CellHyperlinksRepresentation', 'ChangeRowOrder',
        'ChangeRowSet', 'ChoiceFoldersAndItems', 'ChoiceMode', 'CommandBarLocation', 'CommandSet', 'ComplexSettingsViewMode',
        'CurrentRowUse', 'DataPath', 'DefaultItem', 'EnableDrag', 'EnableStartDrag', 'Enabled',
        'Events', 'FileDragMode', 'FixedLeft', 'FixedRight', 'Font', 'Footer',
        'FooterHeight', 'GroupHorizontalAlign', 'GroupVerticalAlign', 'Header', 'HeaderHeight', 'Height',
        'HeightControlVariant', 'HeightInTableRows', 'HierarchyPanelLocation', 'HorizontalLines', 'HorizontalLinesBWA', 'HorizontalScrollBar',
        'HorizontalStretch', 'IconSaveColorsKey', 'InitialListView', 'InitialRowActivation', 'InitialTreeView', 'MarkRequiredComplete',
        'MaxCardHeight', 'MaxHeight', 'MaxRowsCount', 'MaxWidth', 'MinWidth', 'MobileDeviceTableType',
        'MultipleChoice', 'OnMainServerUnavalableBehavior', 'Output', 'Period', 'ReadOnly', 'RefreshRequest',
        'Representation', 'RestoreCurrentRow', 'RowActionsShowType', 'RowFilter', 'RowInputMode', 'RowPictureDataPath',
        'RowSelectionMode', 'RowsPicture', 'SaveColors', 'SearchControlLocation', 'SearchOnInput', 'SearchStringLocation',
        'SelectionMode', 'SettingsNamedItemDetailedRepresentation', 'ShapeSaveColorsKey', 'Shortcut', 'ShowCommandBar', 'ShowRoot',
        'SkipOnInput', 'TextColor', 'Title', 'TitleFont', 'TitleHeight', 'TitleLocation',
        'TitleTextColor', 'ToolTip', 'ToolTipRepresentation', 'TopLevelParent', 'TreeSpecialSearch', 'UpdateOnDataChange',
        'UseAlternationRowColor', 'UseAlternationRowColorBWA', 'UserSettingsGroup', 'UserVisible', 'VerticalLines', 'VerticalLinesBWA',
        'VerticalScrollBar', 'VerticalStretch', 'ViewMode', 'ViewStatusLocation', 'Visible', 'Width',
    )),
    'TextDocumentField': frozenset((
        'AppearanceInCard', 'AutoCellHeight', 'AutoEditMode', 'AutoMaxHeight', 'AutoMaxWidth', 'AutoWidthInTable',
        'BackColor', 'BorderColor', 'CellHyperlink', 'CellHyperlinkDisplayVariant', 'CellHyperlinkRepresentation', 'CellMark',
        'CommandSet', 'DataPath', 'DefaultItem', 'DisplayImportance', 'EditMode', 'Enabled',
        'Events', 'FixInCard', 'FixingInTable', 'Font', 'FooterBackColor', 'FooterDataPath',
        'FooterFont', 'FooterHorizontalAlign', 'FooterPicture', 'FooterText', 'FooterTextColor', 'GroupHorizontalAlign',
        'GroupVerticalAlign', 'HeaderHorizontalAlign', 'HeaderPicture', 'Height', 'HorizontalAlign', 'HorizontalStretch',
        'MarkRequiredComplete', 'MaxHeight', 'MaxWidth', 'MinWidth', 'OnMainServerUnavalableBehavior', 'Output',
        'ReadOnly', 'Shortcut', 'ShowInCard', 'ShowInFooter', 'ShowInHeader', 'ShowTitleInCard',
        'SkipOnInput', 'TextColor', 'Title', 'TitleBackColor', 'TitleFont', 'TitleHeight',
        'TitleLocation', 'TitleTextColor', 'ToolTip', 'ToolTipRepresentation', 'UserVisible', 'VerticalAlign',
        'VerticalStretch', 'Visible', 'WarningOnEdit', 'WarningOnEditRepresentation', 'Width', 'WidthInCard',
    )),
    'TrackBarField': frozenset((
        'AppearanceInCard', 'AutoCellHeight', 'AutoEditMode', 'AutoMaxHeight', 'AutoMaxWidth', 'AutoWidthInTable',
        'BorderColor', 'CellHyperlink', 'CellHyperlinkDisplayVariant', 'CellHyperlinkRepresentation', 'CellMark', 'CommandSet',
        'DataPath', 'DefaultItem', 'DisplayImportance', 'EditMode', 'Enabled', 'Events',
        'FixInCard', 'FixingInTable', 'FooterBackColor', 'FooterDataPath', 'FooterFont', 'FooterHorizontalAlign',
        'FooterPicture', 'FooterText', 'FooterTextColor', 'GroupHorizontalAlign', 'GroupVerticalAlign', 'HeaderHorizontalAlign',
        'HeaderPicture', 'Height', 'HorizontalAlign', 'HorizontalStretch', 'LargeStep', 'MarkRequiredComplete',
        'MarkingAppearance', 'MarkingStep', 'MaxHeight', 'MaxValue', 'MaxWidth', 'MinValue',
        'MinWidth', 'OnMainServerUnavalableBehavior', 'Orientation', 'ReadOnly', 'Shortcut', 'ShowInCard',
        'ShowInFooter', 'ShowInHeader', 'ShowTitleInCard', 'SkipOnInput', 'Step', 'Title',
        'TitleBackColor', 'TitleFont', 'TitleHeight', 'TitleLocation', 'TitleTextColor', 'ToolTip',
        'ToolTipRepresentation', 'UserVisible', 'VerticalAlign', 'VerticalStretch', 'Visible', 'WarningOnEdit',
        'WarningOnEditRepresentation', 'Width', 'WidthInCard',
    )),
    'UsualGroup': frozenset((
        'AssociatedTableElementId', 'BackColor', 'BackPicture', 'BackPictureEffect', 'Behavior', 'CardRepresentationType',
        'ChildItemsTitleLocation', 'ChildItemsWidth', 'ChildrenAlign', 'Collapsed', 'CollapsedRepresentationItem', 'CollapsedRepresentationTitle',
        'ControlRepresentation', 'CurrentRowUse', 'EnableContentChange', 'Enabled', 'Events', 'Format',
        'Group', 'GroupHorizontalAlign', 'GroupVerticalAlign', 'Height', 'HiddenStateTitleBackColor', 'HorizontalAlign',
        'HorizontalSpacing', 'HorizontalStretch', 'Hyperlink', 'ReadOnly', 'Representation', 'ScrollOnCompress',
        'Shortcut', 'ShowAsCard', 'ShowLeftMargin', 'ShowTitle', 'ThroughAlign', 'Title',
        'TitleDataPath', 'TitleFont', 'TitleTextColor', 'ToolTip', 'ToolTipRepresentation', 'United',
        'UserVisible', 'VerticalAlign', 'VerticalSpacing', 'VerticalStretch', 'Visible', 'Width',
    )),
    'ViewStatusAddition': frozenset((
        'AdditionSource', 'AutoMaxWidth', 'BackColor', 'Border', 'BorderColor', 'ButtonColor',
        'Enabled', 'Events', 'Font', 'GroupHorizontalAlign', 'GroupVerticalAlign', 'HorizontalLocation',
        'HorizontalStretch', 'MaxWidth', 'MinWidth', 'PlacementArea', 'Source', 'TextColor',
        'Title', 'TitleFont', 'TitleTextColor', 'ToolTip', 'ToolTipRepresentation', 'UserVisible',
        'Visible', 'Width',
    )),
}

# Platform palettes (core83/core85.dll, identical 8.3.20…8.5).
WEB_COLORS = (
    'AliceBlue', 'AntiqueWhite', 'Aqua', 'Aquamarine', 'Azure', 'Beige',
    'Bisque', 'Black', 'BlanchedAlmond', 'Blue', 'BlueViolet', 'Brown',
    'BurlyWood', 'CadetBlue', 'Chartreuse', 'Chocolate', 'Coral', 'CornFlowerBlue',
    'CornSilk', 'Cream', 'Crimson', 'Cyan', 'DarkBlue', 'DarkCyan',
    'DarkGoldenRod', 'DarkGray', 'DarkGreen', 'DarkKhaki', 'DarkMagenta', 'DarkOliveGreen',
    'DarkOrange', 'DarkOrchid', 'DarkRed', 'DarkSalmon', 'DarkSeaGreen', 'DarkSlateBlue',
    'DarkSlateGray', 'DarkTurquoise', 'DarkViolet', 'DeepPink', 'DeepSkyBlue', 'DimGray',
    'DodgerBlue', 'FireBrick', 'FloralWhite', 'ForestGreen', 'Fuchsia', 'Gainsboro',
    'GhostWhite', 'Gold', 'Goldenrod', 'Gray', 'Green', 'GreenYellow',
    'HoneyDew', 'HotPink', 'IndianRed', 'Indigo', 'Ivory', 'Khaki',
    'Lavender', 'LavenderBlush', 'LawnGreen', 'LemonChiffon', 'LightBlue', 'LightCoral',
    'LightCyan', 'LightGoldenRod', 'LightGoldenRodYellow', 'LightGray', 'LightGreen', 'LightPink',
    'LightSalmon', 'LightSeaGreen', 'LightSkyBlue', 'LightSlateGray', 'LightSlateBlue', 'LightSteelBlue',
    'LightYellow', 'Lime', 'LimeGreen', 'Linen', 'Magenta', 'Maroon',
    'MediumAquaMarine', 'MediumBlue', 'MediumGray', 'MediumGreen', 'MediumOrchid', 'MediumPurple',
    'MediumSeaGreen', 'MediumSlateBlue', 'MediumSpringGreen', 'MediumTurquoise', 'MediumVioletRed', 'MidnightBlue',
    'MintCream', 'MistyRose', 'Moccasin', 'NavajoWhite', 'Navy', 'OldLace',
    'Olive', 'Olivedrab', 'Orange', 'OrangeRed', 'Orchid', 'PaleGoldenrod',
    'PaleGreen', 'PaleTurquoise', 'PaleVioletRed', 'PapayaWhip', 'PeachPuff', 'Peru',
    'Pink', 'Plum', 'PowderBlue', 'Purple', 'Red', 'RosyBrown',
    'RoyalBlue', 'SaddleBrown', 'Salmon', 'SandyBrown', 'Seagreen', 'SeaShell',
    'Sienna', 'Silver', 'SkyBlue', 'SlateBlue', 'SlateGray', 'Snow',
    'SpringGreen', 'SteelBlue', 'Tan', 'Teal', 'Thistle', 'Tomato',
    'Turquoise', 'Violet', 'VioletRed', 'Wheat', 'White', 'WhiteSmoke',
    'Yellow', 'YellowGreen',
)
WIN_COLORS = (
    'ScrollBar', 'Desktop', 'ActiveTitleBar', 'InactiveTitleBar', 'MenuBar', 'WindowBackground',
    'WindowFrame', 'MenuItemText', 'WindowText', 'ActiveTitleBarText', 'ActiveBorder', 'InactiveBorder',
    'ApplicationWorkspace', 'Highlight', 'HighlightText', 'ButtonFace', 'ButtonShadow', 'DisabledText',
    'ButtonText', 'InactiveTitleBarText', 'ButtonHighlight', 'ButtonDarkShadow', 'ButtonLightShadow', 'ToolTipText',
    'ToolTip', 'HotLight', 'GradientActiveCaption', 'GradientInactiveCaption', 'MiddleGradientActiveCaption', 'MiddleGradientInactiveCaption',
)


def localname(el):
    return etree.QName(el.tag).localname


def lname(node):
    """lxml local name of an element, no namespace check."""
    return etree.QName(node).localname


def in_form_ns(node):
    return etree.QName(node).namespace == F_NS


def inner_text(node):
    """XmlNode.InnerText: concatenated text of the node and its descendants."""
    return "".join(node.itertext())


def read_lines(path):
    # File.ReadAllLines: CR, LF and CRLF end a line; no empty line after the last break.
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as handle:
        text = handle.read()
    lines = re.split(r'\r\n|\r|\n', text)
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def read_module_text(path):
    """UTF-8 form module text; None when the bytes are not valid UTF-8."""
    try:
        with open(path, "rb") as handle:
            data = handle.read()
        return data.decode("utf-8-sig", errors="strict")
    except (OSError, UnicodeDecodeError):
        return None


def format_rank(version):
    """'2.20' -> 220. String comparison would be wrong ('2.9' > '2.17')."""
    m = re.match(r'^(\d+)\.(\d+)$', version or "")
    return int(m.group(1)) * 100 + int(m.group(2)) if m else 0


def directive_of(text):
    dm = DIRECTIVE_RE.match(text)
    if dm and dm.group(1).lower() in DIRECTIVE_MAP:
        return DIRECTIVE_MAP[dm.group(1).lower()]
    return None


def is_external_object_root(xml_path):
    """Root of a standalone external data processor / report (mirrors the support-guard family)."""
    if not os.path.isfile(xml_path):
        return False
    try:
        doc = etree.parse(xml_path, etree.XMLParser(remove_blank_text=True, resolve_entities=False))
        for el in doc.getroot():
            if isinstance(el.tag, str):
                return localname(el) in ('ExternalDataProcessor', 'ExternalReport')
        return False
    except Exception:
        return False


def root_version(xml_path):
    """Format stamp — the version attribute of the file's ROOT element (mirrors root_version family)."""
    if not os.path.isfile(xml_path):
        return None
    try:
        with open(xml_path, "rb") as handle:
            head = handle.read(4096).decode("utf-8", errors="replace")
    except OSError:
        return None
    m = re.search(r'<[A-Za-z_][\w.:-]*(\s[^>]*)?/?>', head)
    if not m:
        return None
    v = re.search(r'(?:^|\s)version="([^"]*)"', m.group(1) or "")
    return v.group(1) if v else None


def find_dump_anchor(start_dir):
    """Nearest dump anchor upwards: a standalone EPF/ERF root or Configuration.xml."""
    d = start_dir
    for _ in range(15):
        if not d:
            break
        if is_external_object_root(d + ".xml"):
            return d + ".xml"
        cfg = os.path.join(d, "Configuration.xml")
        if os.path.isfile(cfg):
            return cfg
        parent = os.path.dirname(d)
        if not parent or parent == d:
            break
        d = parent
    return None


def ext_body_owner(body_path):
    """Owner of X/Ext/<file>.xml: descriptor X.xml next to X, else Configuration.xml inside X."""
    ext_dir = os.path.dirname(body_path)
    if os.path.basename(ext_dir) != "Ext":
        return None
    obj_dir = os.path.dirname(ext_dir)
    if os.path.isfile(obj_dir + ".xml"):
        return obj_dir + ".xml"
    cfg = os.path.join(obj_dir, "Configuration.xml")
    if os.path.isfile(cfg):
        return cfg
    return None


def bsl_scan(text):
    """BSL scanner: string literals and // comments are separated from code; line numbers kept.

    lines — the text lines; code — the same lines without comments, a literal replaced by "";
    mask — lines of the same length with literals and comments blanked; literals — one entry
    per literal: {line, text, prefix (code left of it), col (-1 for a multi-line literal)}.
    """
    lines = text.replace("\r", "").split("\n")
    code, mask, lits = [], [], []
    in_str = False
    cur = ""
    cur_line = 0
    cur_prefix = ""
    cur_col = -1
    for i, line in enumerate(lines):
        if not in_str and '"' not in line:
            k = line.find("//")
            code.append(line[:k] if k >= 0 else line)
            mask.append(line[:k] + " " * (len(line) - k) if k >= 0 else line)
            continue
        sb, mk = line[:], list(line)
        j = 0
        if in_str:
            # continuation of a multi-line literal: spaces, then '|'
            while j < len(line) and line[j] in (" ", "\t"):
                j += 1
            # a '//...' line between literal lines is a comment; the literal continues
            if j + 1 < len(line) and line[j] == "/" and line[j + 1] == "/":
                code.append("")
                mask.append(" " * len(line))
                continue
            if j < len(line) and line[j] == "|":
                mk[j] = " "
                j += 1
            cur += "\n"
            cur_col = -1
        while j < len(line):
            c = line[j]
            if in_str:
                if c == '"':
                    if j + 1 < len(line) and line[j + 1] == '"':
                        cur += '"'
                        mk[j] = mk[j + 1] = " "
                        j += 2
                        continue
                    in_str = False
                    lits.append({"line": cur_line, "text": cur, "prefix": cur_prefix, "col": cur_col})
                    sb += '""'
                    j += 1
                    continue
                cur += c
                mk[j] = " "
                j += 1
                continue
            if c == "/" and j + 1 < len(line) and line[j + 1] == "/":
                for q in range(j, len(mk)):
                    mk[q] = " "
                break
            if c == '"':
                in_str = True
                cur = ""
                cur_line = i + 1
                cur_prefix = sb
                cur_col = j + 1
                j += 1
                continue
            sb += c
            j += 1
        code.append(sb)
        mask.append("".join(mk))
    return {"Lines": lines, "Code": code, "Mask": mask, "Literals": lits}


def module_outline(lines):
    """Procedures/functions (name, first and last line; first includes annotations) — lines are 1-based."""
    procs = []
    cur = None
    for i, line in enumerate(lines):
        if cur is not None:
            # the end is at line start or after ';' (`Возврат Х;КонецФункции`)
            if PROC_END_RE.search(line):
                cur["end"] = i + 1
                procs.append(cur)
                cur = None
            continue
        m = DECL_RE.match(line)
        if m:
            s = i
            while s > 0 and re.match(r'^\s*&', lines[s - 1]):
                s -= 1
            cur = {"name": m.group(1), "start": s + 1, "end": i + 1}
            continue
    return {"procs": procs}


def bsl_procedures(lines):
    # name (lower case) -> list of {Name, Line, Directive, Params, Required}
    result = {}
    for i, line in enumerate(lines):
        m = DECL_RE.match(line)
        if not m:
            continue
        name = m.group(1)
        # Directive: walk back over blank lines, comments and annotations.
        directive = None
        for j in range(i - 1, -1, -1):
            s = lines[j].strip()
            if not s or s.startswith("//"):
                continue
            if s.startswith("&"):
                found = directive_of(s)
                if found:
                    directive = found
                continue
            break
        # Parameters: the text between the declaration's parentheses (strings and
        # comments skipped, may span lines).
        buf = []
        depth = 0
        in_str = False
        closed = False
        j = i
        while j < min(i + 40, len(lines)) and not closed:
            s = lines[j]
            k = m.end() - 1 if j == i else 0
            while k < len(s):
                ch = s[k]
                if in_str:
                    buf.append(ch)
                    if ch == '"':
                        in_str = False
                    k += 1
                    continue
                if ch == '"':
                    in_str = True
                    buf.append(ch)
                elif ch == '/' and k + 1 < len(s) and s[k + 1] == '/':
                    break
                elif ch == '(':
                    depth += 1
                    if depth > 1:
                        buf.append(ch)
                elif ch == ')':
                    depth -= 1
                    if depth == 0:
                        closed = True
                        break
                    buf.append(ch)
                elif depth >= 1:
                    buf.append(ch)
                k += 1
            buf.append(' ')
            j += 1
        params = required = None
        if closed:
            parts = []
            cur = []
            p_in_str = False
            p_depth = 0
            for ch in "".join(buf):
                if p_in_str:
                    cur.append(ch)
                    if ch == '"':
                        p_in_str = False
                    continue
                if ch == '"':
                    p_in_str = True
                if ch == '(':
                    p_depth += 1
                if ch == ')':
                    p_depth -= 1
                if ch == ',' and p_depth == 0:
                    parts.append("".join(cur))
                    cur = []
                    continue
                cur.append(ch)
            parts.append("".join(cur))
            parts = [part for part in parts if part.strip()]
            params = len(parts)
            required = sum(1 for part in parts if "=" not in part)
        result.setdefault(name.lower(), []).append(
            {"Name": name, "Line": i + 1, "Directive": directive, "Params": params, "Required": required})
    return result


def var_declarations(mask):
    """Перем declarations by statement (several per line, statement spans lines): name and line."""
    text = "\n".join(mask)
    starts = []
    acc = 0
    for line in mask:
        starts.append(acc)
        acc += len(line) + 1
    out = []
    for m in re.finditer(r'(?:^|;)\s*(?:&[^\s;]+\s+)*(?:Перем|Var)\s+([^;]*)', text, re.I | re.M):
        off = m.start(1)
        for part in m.group(1).split(','):
            nm = re.sub(r'\s+(?:Экспорт|Export)\s*$', '', part, flags=re.I).strip()
            if nm:
                pos = off + part.index(nm)
                b = bisect.bisect_left(starts, pos)
                out.append({"Name": nm, "Line": b + 1 if b < len(starts) and starts[b] == pos else b})
            off += len(part) + 1
    return out


def form_data_conversions(lines):
    # {Line, Procedure, Directive, Call} for every unqualified conversion call
    found = []
    cur = cur_directive = pending = None
    in_str = False
    for i, line in enumerate(lines):
        # Strip string literals (a multi-line literal continues on lines starting with |) and comments.
        if in_str and not line.lstrip().startswith("|"):
            in_str = False
        code = []
        k = 0
        while k < len(line):
            ch = line[k]
            if in_str:
                if ch == '"':
                    if k + 1 < len(line) and line[k + 1] == '"':
                        k += 2
                        continue
                    in_str = False
                k += 1
                continue
            if ch == '"':
                in_str = True
                k += 1
                continue
            if ch == '/' and k + 1 < len(line) and line[k + 1] == '/':
                break
            code.append(ch)
            k += 1
        c = "".join(code)
        s = c.strip()
        if s.startswith("&"):
            found_directive = directive_of(s)
            if found_directive:
                pending = found_directive
            continue
        dmatch = DECL_RE.match(c)
        if dmatch:
            cur = dmatch.group(1)
            cur_directive = pending
            pending = None
        if END_RE.match(c):
            cur = cur_directive = None
            continue
        for cm in CALL_RE.finditer(c):
            found.append({"Line": i + 1, "Procedure": cur, "Directive": cur_directive, "Call": cm.group(1)})
    return found


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Validate 1C managed form", allow_abbrev=False)
    parser.add_argument("-FormPath", "-Path", required=True)
    parser.add_argument("-Detailed", action="store_true")
    parser.add_argument("-MaxErrors", type=int, default=30)
    parser.add_argument("-ContextFormPath", default="")
    parser.add_argument("-ModulePath", default="")
    args = parser.parse_args()

    form_path = args.FormPath
    detailed = args.Detailed
    max_errors = args.MaxErrors

    # --- Resolve path ---
    # A: Directory -> Ext/Form.xml
    if os.path.isdir(form_path):
        form_path = os.path.join(form_path, "Ext", "Form.xml")
    else:
        if not os.path.isabs(form_path):
            candidate = os.path.join(os.getcwd(), form_path)
            if os.path.exists(candidate):
                form_path = candidate
    # B1: Missing Ext/ (e.g. Forms/Форма/Form.xml -> Forms/Форма/Ext/Form.xml)
    if not os.path.exists(form_path):
        fn = os.path.basename(form_path)
        if fn == "Form.xml":
            c = os.path.join(os.path.dirname(form_path), "Ext", fn)
            if os.path.exists(c):
                form_path = c
    # B2: Descriptor (Forms/Форма.xml -> Forms/Форма/Ext/Form.xml)
    if not os.path.exists(form_path) and form_path.endswith(".xml"):
        stem = os.path.splitext(os.path.basename(form_path))[0]
        c = os.path.join(os.path.dirname(form_path), stem, "Ext", "Form.xml")
        if os.path.exists(c):
            form_path = c

    if not os.path.exists(form_path):
        print(f"File not found: {form_path}", file=sys.stderr)
        sys.exit(1)

    if args.ContextFormPath and not os.path.isfile(args.ContextFormPath):
        print(f"Context form file not found: {args.ContextFormPath}", file=sys.stderr)
        sys.exit(1)
    context_path = os.path.abspath(args.ContextFormPath or form_path)
    if args.ModulePath and not os.path.isfile(args.ModulePath):
        print(f"Module file not found: {args.ModulePath}", file=sys.stderr)
        sys.exit(1)
    form_module_path = args.ModulePath or os.path.join(os.path.dirname(context_path), "Form", "Module.bsl")

    # --- Load XML ---
    try:
        tree = etree.parse(form_path, etree.XMLParser(remove_blank_text=True))
    except Exception as e:
        print(f"[ERROR] XML parse error: {e}")
        print("")
        print("---")
        print("Errors: 1, Warnings: 0")
        sys.exit(1)

    root = tree.getroot()

    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "_common"))
    import foreign_hint  # noqa: E402
    _foreign = foreign_hint.file_hint(form_path)
    if _foreign is not None and _foreign["skill"] != "form-validate":
        print(f"[ERROR] {_foreign['error']}")
        print("")
        print("---")
        print("Errors: 1, Warnings: 0")
        sys.exit(1)

    # --- Detect context: config vs EPF/ERF ---
    # The nearest dump anchor wins: a standalone processor stays standalone even when its
    # sources sit inside a tree with Configuration.xml.
    dump_anchor = find_dump_anchor(os.path.dirname(context_path))
    is_config_context = bool(dump_anchor and os.path.basename(dump_anchor) == "Configuration.xml")

    # --- Counters ---
    errors = 0
    warnings = 0
    ok_count = 0
    stopped = False
    header_shown = False

    def write_header():
        nonlocal header_shown
        if header_shown:
            return
        header_shown = True
        print(f"=== Validation: Form.{form_name} ===")
        print("")

    def report_ok(msg):
        nonlocal ok_count
        ok_count += 1
        if detailed:
            print(f"[OK]    {msg}")

    def report_error(msg):
        nonlocal errors, stopped
        errors += 1
        write_header()
        print(f"[ERROR] {msg}")
        if errors >= max_errors:
            stopped = True

    def report_warn(msg):
        nonlocal warnings
        warnings += 1
        write_header()
        print(f"[WARN]  {msg}")

    # --- Form name from path ---
    display_path = context_path if args.ContextFormPath else form_path
    form_name = os.path.splitext(os.path.basename(display_path))[0]
    parent_dir = os.path.dirname(display_path)
    if parent_dir and os.path.basename(parent_dir) == "Ext":
        form_dir = os.path.dirname(parent_dir)
        if form_dir:
            form_name = os.path.basename(form_dir)

    if detailed:
        write_header()

    # Early BaseForm detection
    base_form_node = root.find(f"{{{F_NS}}}BaseForm")
    has_base_form = base_form_node is not None

    # --- Check 1: Root element and version ---
    if localname(root) != "Form":
        report_error(f"Root element is '{localname(root)}', expected 'Form'")
    else:
        version = root.get("version", "")
        version_rank = format_rank(version)
        if not version:
            report_warn("Form version attribute missing")
        elif version_rank == 0:
            report_error(f"Malformed version '{version}' (expected N.N)")
        elif version_rank < format_rank(FORMAT_VERIFIED_MIN):
            report_warn(f"Format version '{version}' is below the tested range {FORMAT_VERIFIED_MIN}-{FORMAT_VERIFIED_MAX} \u2014 skills were not verified on it")
        elif version_rank > format_rank(FORMAT_VERIFIED_MAX):
            report_warn(f"Format version '{version}' is above the tested range {FORMAT_VERIFIED_MIN}-{FORMAT_VERIFIED_MAX} \u2014 skills were not verified on it")
        else:
            report_ok(f"Root element: Form version={version}")

    # --- Check 2: AutoCommandBar ---
    if not stopped:
        acb = root.find(f"{{{F_NS}}}AutoCommandBar")
        if acb is not None:
            acb_name = acb.get("name", "")
            acb_id = acb.get("id", "")
            if acb_id == "-1":
                report_ok(f"AutoCommandBar: name='{acb_name}', id={acb_id}")
            elif re.match(r'^-?\d+$', acb_id):
                report_warn(f"AutoCommandBar id='{acb_id}', usually '-1'")
            else:
                report_error(f"AutoCommandBar id='{acb_id}' is not a number")
        else:
            report_error("AutoCommandBar element missing")

    # --- Collect all elements with IDs ---
    element_ids = {}   # id -> name
    element_names = {}  # lower name -> id (element names are unique within the form)
    all_elements = []  # list of dicts {Name, Tag, Id, ParentName, Node}

    def collect_elements(node, parent_name):
        for child in node:
            if not isinstance(child.tag, str):
                continue
            name = child.get("name", "")
            eid = child.get("id", "")
            if name and eid:
                tag = localname(child)
                all_elements.append({"Name": name, "Tag": tag, "Id": eid, "ParentName": parent_name, "Node": child})
                if eid != "-1":
                    if eid in element_ids:
                        report_error(f"Duplicate element id={eid}: '{name}' and '{element_ids[eid]}'")
                    else:
                        element_ids[eid] = name
                    # Имена элементов уникальны (требование 1С)
                    if name.lower() in element_names:
                        report_error(f"Duplicate element name '{name}': id={eid} and id={element_names[name.lower()]}")
                    else:
                        element_names[name.lower()] = eid
                child_items = child.find(f"{{{F_NS}}}ChildItems")
                if child_items is not None:
                    collect_elements(child_items, name)

    child_items_root = root.find(f"{{{F_NS}}}ChildItems")
    if child_items_root is not None:
        collect_elements(child_items_root, "(root)")
    acb = root.find(f"{{{F_NS}}}AutoCommandBar")
    if acb is not None:
        acb_children = acb.find(f"{{{F_NS}}}ChildItems")
        if acb_children is not None:
            collect_elements(acb_children, "\u0424\u043e\u0440\u043c\u0430\u041a\u043e\u043c\u0430\u043d\u0434\u043d\u0430\u044f\u041f\u0430\u043d\u0435\u043b\u044c")

    # --- Check 3: Unique element IDs ---
    if not stopped:
        id_counts = {}
        for el in all_elements:
            if el["Id"] == "-1":
                continue
            id_counts[el["Id"]] = id_counts.get(el["Id"], 0) + 1
        dup_count = sum(1 for v in id_counts.values() if v > 1)
        if dup_count == 0:
            report_ok(f"Unique element IDs: {len(element_ids)} elements")

    # --- Collect attributes (separate ID pool) ---
    attr_map = {}   # lower name -> node
    attr_ids = {}   # id -> name
    attrs_parent = root.find(f"{{{F_NS}}}Attributes")
    attr_nodes = attrs_parent.findall(f"{{{F_NS}}}Attribute") if attrs_parent is not None else []

    for attr in attr_nodes:
        attr_name = attr.get("name", "")
        attr_id = attr.get("id", "")
        if attr_name:
            # Имена реквизитов уникальны среди реквизитов (отдельный неймспейс от элементов)
            if attr_name.lower() in attr_map:
                report_error(f"Duplicate attribute name '{attr_name}': id={attr_id} and id={attr_map[attr_name.lower()].get('id', '')}")
            attr_map[attr_name.lower()] = attr
        if attr_id:
            if attr_id in attr_ids:
                report_error(f"Duplicate attribute id={attr_id}: '{attr_name}' and '{attr_ids[attr_id]}'")
            else:
                attr_ids[attr_id] = attr_name

        # Column IDs are a separate sub-pool per attribute — check uniqueness within parent
        col_ids = {}
        col_names = {}  # имена колонок уникальны в пределах своего реквизита
        columns = attr.find(f"{{{F_NS}}}Columns")
        if columns is not None:
            for col in columns.findall(f"{{{F_NS}}}Column"):
                col_id = col.get("id", "")
                col_name = col.get("name", "")
                if col_id:
                    if col_id in col_ids:
                        report_error(f"Duplicate column id={col_id} in '{attr_name}': '{col_name}' and '{col_ids[col_id]}'")
                    else:
                        col_ids[col_id] = col_name
                if col_name:
                    if col_name.lower() in col_names:
                        report_error(f"Duplicate column name '{col_name}' in '{attr_name}': id={col_id} and id={col_names[col_name.lower()]}")
                    else:
                        col_names[col_name.lower()] = col_id

        type_val = ""
        for tn in attr.findall(f"{{{F_NS}}}Type/{{{V8_NS}}}Type"):
            text = inner_text(tn)
            if text:
                type_val = text
                break
        if type_val == "cfg:DynamicList":
            main_table = attr.find(f"{{{F_NS}}}Settings/{{{F_NS}}}MainTable")
            query_text = attr.find(f"{{{F_NS}}}Settings/{{{F_NS}}}QueryText")
            has_main = main_table is not None and inner_text(main_table).strip()
            has_query = query_text is not None and inner_text(query_text).strip()
            if not has_main and not has_query:
                report_error(f"Attribute '{attr_name}': DynamicList has neither MainTable nor QueryText \u2014 the form will fail to open")

    if not stopped:
        if attr_ids:
            report_ok(f"Unique attribute IDs: {len(attr_ids)} entries")

    # --- Collect commands (separate ID pool) ---
    cmd_map = {}   # lower name -> node
    cmd_ids = {}   # id -> name
    cmds_parent = root.find(f"{{{F_NS}}}Commands")
    cmd_nodes = cmds_parent.findall(f"{{{F_NS}}}Command") if cmds_parent is not None else []

    for cmd in cmd_nodes:
        cmd_name = cmd.get("name", "")
        cmd_id = cmd.get("id", "")
        if cmd_name:
            if cmd_name.lower() in cmd_map:
                report_error(f"Duplicate command name '{cmd_name}': id={cmd_id} and id={cmd_map[cmd_name.lower()].get('id', '')}")
            cmd_map[cmd_name.lower()] = cmd
        if cmd_id:
            if cmd_id in cmd_ids:
                report_error(f"Duplicate command id={cmd_id}: '{cmd_name}' and '{cmd_ids[cmd_id]}'")
            else:
                cmd_ids[cmd_id] = cmd_name

    if not stopped:
        if cmd_ids:
            report_ok(f"Unique command IDs: {len(cmd_ids)} entries")

    # --- Collect parameters (separate name pool, no id) ---
    param_names = set()
    params_parent = root.find(f"{{{F_NS}}}Parameters")
    if params_parent is not None:
        for param in params_parent.findall(f"{{{F_NS}}}Parameter"):
            param_name = param.get("name", "")
            if param_name:
                if param_name.lower() in param_names:
                    report_error(f"Duplicate parameter name '{param_name}'")
                else:
                    param_names.add(param_name.lower())

    # --- Check 4: Companion elements ---
    companion_rules = {
        "InputField": ["ContextMenu", "ExtendedTooltip"],
        "CheckBoxField": ["ContextMenu", "ExtendedTooltip"],
        "LabelDecoration": ["ContextMenu", "ExtendedTooltip"],
        "LabelField": ["ContextMenu", "ExtendedTooltip"],
        "PictureDecoration": ["ContextMenu", "ExtendedTooltip"],
        "PictureField": ["ContextMenu", "ExtendedTooltip"],
        "CalendarField": ["ContextMenu", "ExtendedTooltip"],
        "UsualGroup": ["ExtendedTooltip"],
        "Pages": ["ExtendedTooltip"],
        "Page": ["ExtendedTooltip"],
        "Button": ["ExtendedTooltip"],
        "Table": ["ContextMenu", "AutoCommandBar", "SearchStringAddition", "ViewStatusAddition", "SearchControlAddition"],
    }

    if not stopped:
        companion_errors = 0
        companion_checked = 0
        for el in all_elements:
            if stopped:
                break
            tag = el["Tag"]
            el_name = el["Name"]
            node = el["Node"]
            if tag not in companion_rules:
                continue
            companion_checked += 1
            for comp_tag in companion_rules[tag]:
                if node.find(f"{{{F_NS}}}{comp_tag}") is None:
                    report_error(f"[{tag}] '{el_name}': missing companion <{comp_tag}>")
                    companion_errors += 1
        if companion_errors == 0 and companion_checked > 0:
            report_ok(f"Companion elements: {companion_checked} elements checked")

    # --- Check 5: DataPath -> Attribute references ---
    if not stopped:
        path_errors = 0
        path_checked = 0
        reported_paths = set()

        binding_tags = ["DataPath", "TitleDataPath", "FooterDataPath", "HeaderDataPath",
                        "MultipleValueDataPath", "MultipleValuePresentDataPath", "RowPictureDataPath", "MultipleValuePictureDataPath"]
        skip_tags = {"ContextMenu", "ExtendedTooltip", "AutoCommandBar", "SearchStringAddition",
                     "ViewStatusAddition", "SearchControlAddition"}

        # A borrowed form without a main attribute: the Объект.* path is exactly that case.
        # The hint goes only to the root that would be the main attribute.
        main_root_names = []
        if has_base_form:
            main_root_names = ['Объект', 'Список', 'Запись', 'Отчет', 'НаборЗаписей', 'НаборКонстант',
                               'Object', 'List', 'Record', 'Report', 'RecordSet', 'ConstantsSet']
            main_base = None
            base_attrs = root.findall(f"{{{F_NS}}}BaseForm/{{{F_NS}}}Attributes/{{{F_NS}}}Attribute")
            for candidate in base_attrs:
                ma = candidate.find(f"{{{F_NS}}}MainAttribute")
                if ma is not None and inner_text(ma).strip() == "true":
                    main_base = candidate
                    break
            if main_base is not None and main_base.get("name"):
                main_root_names = [main_base.get("name")]
            for attr in attr_nodes:
                ma = attr.find(f"{{{F_NS}}}MainAttribute")
                if ma is not None and inner_text(ma).strip() == "true":
                    main_root_names = []
                    break
        main_root_lower = [n.lower() for n in main_root_names]

        def no_main_hint(root_attr):
            return " (the borrowed form declares no MainAttribute)" if root_attr.lower() in main_root_lower else ""

        for el in all_elements:
            if stopped:
                break
            tag = el["Tag"]
            el_name = el["Name"]
            node = el["Node"]
            if tag in skip_tags:
                continue
            # Base elements of a borrowed form (id < 1000000) are checked too: the platform
            # rejects a dangling binding on them as well.
            for b_tag in binding_tags:
                if stopped:
                    break
                dp_node = node.find(f"{{{F_NS}}}{b_tag}")
                if dp_node is None:
                    continue
                data_path = inner_text(dp_node).strip()
                if not data_path:
                    continue
                # References the Configurator writes as numbers cannot be resolved from Form.xml:
                # "10", "1/0:<uuid>", "306:<uuid>/8:<uuid>", "1/-5". An attribute name never starts with a digit.
                if re.match(r'^\d', data_path):
                    continue
                path_checked += 1
                clean_path = re.sub(r'\[\d+\]', '', data_path)
                if clean_path.startswith('~'):
                    clean_path = clean_path[1:]
                segments = clean_path.split(".")
                root_attr = segments[0]

                # Resolve Items.<TableName>.CurrentData.<Field>... as a CHAIN: a table inside a
                # nested table is itself bound through Items.*.
                items_hops = 0
                items_broken = False
                while root_attr.lower() == 'items':
                    items_hops += 1
                    if items_hops > 10:
                        items_broken = True
                        break
                    if len(segments) < 3 or segments[2].lower() != 'currentdata':
                        report_warn(f"[{tag}] '{el_name}': {b_tag}='{data_path}' \u2014 unknown Items.* shape, expected Items.<Table>.CurrentData.*")
                        items_broken = True
                        break
                    table_name = segments[1]
                    table_el = None
                    for candidate in all_elements:
                        if candidate["Tag"] == 'Table' and candidate["Name"].lower() == table_name.lower():
                            table_el = candidate
                            break
                    if table_el is None:
                        report_error(f"[{tag}] '{el_name}': {b_tag}='{data_path}' \u2014 table element '{table_name}' not found")
                        path_errors += 1
                        items_broken = True
                        break
                    table_dp_node = table_el["Node"].find(f"{{{F_NS}}}DataPath")
                    if table_dp_node is None or not inner_text(table_dp_node).strip():
                        items_broken = True
                        break
                    table_dp = re.sub(r'\[\d+\]', '', inner_text(table_dp_node).strip())
                    if table_dp.startswith('~'):
                        table_dp = table_dp[1:]
                    segments = table_dp.split(".")
                    root_attr = segments[0]
                if items_broken:
                    continue

                if root_attr.lower() not in attr_map:
                    report_error(f"[{tag}] '{el_name}': {b_tag}='{data_path}' \u2014 attribute '{root_attr}' not found{no_main_hint(root_attr)}")
                    path_errors += 1
                    reported_paths.add(data_path.lower())

        # Other bindings — <xr:DataPath> in <ChoiceParameterLinks>/<TypeLink> and any *DataPath
        # outside the tags above: the root must be a form attribute too. Own part only.
        try:
            with open(form_path, encoding="utf-8", errors="replace") as handle:
                own_text = handle.read().split("<BaseForm", 1)[0]
        except OSError:
            own_text = ""
        undeclared = {}
        for m in re.finditer(r'<(?:\w+:)?\w*DataPath[^>]*>([^<]+)</(?:\w+:)?\w*DataPath>', own_text):
            dp = m.group(1).strip()
            if not dp or re.match(r'^\d', dp) or dp.lower() in reported_paths:
                continue
            root_attr = re.split(r'\.', re.sub(r'^~', '', re.sub(r'\[\d+\]', '', dp)), maxsplit=1)[0]
            if root_attr.lower() == 'items' or root_attr.lower() in attr_map:
                continue
            entry = undeclared.setdefault(root_attr.lower(), {"root": root_attr, "paths": []})
            if dp not in entry["paths"]:
                entry["paths"].append(dp)
        for key in list(undeclared.keys()):
            if stopped:
                break
            entry = undeclared[key]
            root_attr = entry["root"]
            shown = entry["paths"]
            sample = ", ".join(shown[:3])
            suffix = f" (and {len(shown) - 3} more)" if len(shown) > 3 else ""
            report_error(f"Path(s) rooted at '{root_attr}' \u2014 attribute '{root_attr}' not found{no_main_hint(root_attr)}: {sample}{suffix}")
            path_errors += 1

        if path_errors == 0 and path_checked > 0:
            report_ok(f"Data bindings: {path_checked} paths checked")
        elif path_errors == 0:
            report_ok("Data bindings: none")

    # --- Check 6: Button command references ---
    if not stopped:
        cmd_errors = 0
        cmd_checked = 0
        for el in all_elements:
            if stopped:
                break
            if el["Tag"] != "Button":
                continue
            cmd_node = el["Node"].find(f"{{{F_NS}}}CommandName")
            if cmd_node is None:
                continue
            cmd_ref = inner_text(cmd_node).strip()
            if not cmd_ref:
                continue
            m = re.match(r'^Form\.Command\.(.+)$', cmd_ref)
            if m:
                cmd_name_ref = m.group(1)
                cmd_checked += 1
                if cmd_name_ref.lower() not in cmd_map:
                    report_error(f"[Button] '{el['Name']}': CommandName='{cmd_ref}' \u2014 command '{cmd_name_ref}' not found in Commands")
                    cmd_errors += 1
        if cmd_errors == 0 and cmd_checked > 0:
            report_ok(f"Command references: {cmd_checked} buttons checked")
        elif cmd_checked == 0:
            report_ok("Command references: none")

    # --- Check 7: Events have handler names ---
    if not stopped:
        event_errors = 0
        event_checked = 0
        form_events = root.find(f"{{{F_NS}}}Events")
        if form_events is not None:
            for evt in form_events.findall(f"{{{F_NS}}}Event"):
                event_checked += 1
                if not inner_text(evt).strip():
                    report_error(f"Form event '{evt.get('name', '')}': empty handler name")
                    event_errors += 1
        for el in all_elements:
            if stopped:
                break
            events_node = el["Node"].find(f"{{{F_NS}}}Events")
            if events_node is None:
                continue
            for evt in events_node.findall(f"{{{F_NS}}}Event"):
                event_checked += 1
                if not inner_text(evt).strip():
                    report_error(f"[{el['Tag']}] '{el['Name']}' event '{evt.get('name', '')}': empty handler name")
                    event_errors += 1
        if event_errors == 0 and event_checked > 0:
            report_ok(f"Event handlers: {event_checked} events checked")
        elif event_checked == 0:
            report_ok("Event handlers: none")

    # --- Check 8: Command actions ---
    if not stopped:
        action_errors = 0
        action_checked = 0
        for cmd in cmd_nodes:
            if stopped:
                break
            action_node = cmd.find(f"{{{F_NS}}}Action")
            action_checked += 1
            if action_node is None or not inner_text(action_node).strip():
                report_warn(f"Command '{cmd.get('name', '')}': no Action \u2014 handler must be assigned at runtime, otherwise the command does nothing")
                action_errors += 1
        if action_errors == 0 and action_checked > 0:
            report_ok(f"Command actions: {action_checked} commands checked")
        elif action_checked == 0:
            report_ok("Command actions: none")

    # --- Check 9: MainAttribute count ---
    if not stopped:
        main_count = 0
        for attr in attr_nodes:
            main_node = attr.find(f"{{{F_NS}}}MainAttribute")
            if main_node is not None and inner_text(main_node) == "true":
                main_count += 1
        if main_count <= 1:
            main_info = "1 main attribute" if main_count == 1 else "no main attribute"
            report_ok(f"MainAttribute: {main_info}")
        else:
            report_error(f"Multiple MainAttribute=true ({main_count} found, expected 0 or 1)")

    # --- Check 10: Title must be multilingual XML (not plain text) ---
    if not stopped:
        title_node = root.find(f"{{{F_NS}}}Title")
        if title_node is not None:
            v8items = title_node.findall(f"{{{V8_NS}}}item")
            if not v8items and inner_text(title_node).strip() != "":
                report_error(f"Form Title is plain text ('{inner_text(title_node).strip()}') \u2014 must be multilingual XML (<v8:item>). Use top-level 'title' key in form-compile DSL.")
            else:
                report_ok("Title: multilingual XML")

    # --- Check 11: Extension-specific validations ---
    is_extension = base_form_node is not None
    if not stopped and is_extension:
        bf_version = base_form_node.get("version", "")
        if bf_version:
            report_ok(f"BaseForm: version={bf_version}")
        else:
            report_warn("BaseForm: version attribute missing")

        valid_call_types = ("Before", "After", "Override")
        ct_errors = 0
        ct_checked = 0

        form_events_node = root.find(f"{{{F_NS}}}Events")
        if form_events_node is not None:
            for evt in form_events_node.findall(f"{{{F_NS}}}Event"):
                ct = evt.get("callType", "")
                if ct:
                    ct_checked += 1
                    if ct not in valid_call_types:
                        report_error(f"Form event '{evt.get('name', '')}': invalid callType='{ct}' (expected: Before, After, Override)")
                        ct_errors += 1
        for el in all_elements:
            if stopped:
                break
            events_node = el["Node"].find(f"{{{F_NS}}}Events")
            if events_node is None:
                continue
            for evt in events_node.findall(f"{{{F_NS}}}Event"):
                ct = evt.get("callType", "")
                if ct:
                    ct_checked += 1
                    if ct not in valid_call_types:
                        report_error(f"[{el['Tag']}] '{el['Name']}' event '{evt.get('name', '')}': invalid callType='{ct}'")
                        ct_errors += 1
        for cmd in cmd_nodes:
            if stopped:
                break
            for action in cmd.findall(f"{{{F_NS}}}Action"):
                ct = action.get("callType", "")
                if ct:
                    ct_checked += 1
                    if ct not in valid_call_types:
                        report_error(f"Command '{cmd.get('name', '')}' Action: invalid callType='{ct}'")
                        ct_errors += 1
        if not stopped and ct_errors == 0 and ct_checked > 0:
            report_ok(f"callType values: {ct_checked} checked")

        # 11c. Extension ID ranges — warn if extension-added attrs/commands have id < 1000000
        base_attr_names = set()
        base_cmd_names = set()
        for b_attr in base_form_node.findall(f"{{{F_NS}}}Attributes/{{{F_NS}}}Attribute"):
            if b_attr.get("name"):
                base_attr_names.add(b_attr.get("name").lower())
        for b_cmd in base_form_node.findall(f"{{{F_NS}}}Commands/{{{F_NS}}}Command"):
            if b_cmd.get("name"):
                base_cmd_names.add(b_cmd.get("name").lower())

        id_warn_count = 0
        for attr in attr_nodes:
            a_name = attr.get("name", "")
            a_id = attr.get("id", "")
            if a_name and a_name.lower() not in base_attr_names and a_id:
                try:
                    if int(a_id) < 1000000:
                        report_warn(f"Attribute '{a_name}' (id={a_id}): extension-added attribute has id < 1000000")
                        id_warn_count += 1
                except ValueError:
                    pass
        for cmd in cmd_nodes:
            c_name = cmd.get("name", "")
            c_id = cmd.get("id", "")
            if c_name and c_name.lower() not in base_cmd_names and c_id:
                try:
                    if int(c_id) < 1000000:
                        report_warn(f"Command '{c_name}' (id={c_id}): extension-added command has id < 1000000")
                        id_warn_count += 1
                except ValueError:
                    pass
        if not stopped and id_warn_count == 0:
            ext_attr_count = sum(1 for a in attr_nodes if a.get("name", "").lower() not in base_attr_names)
            ext_cmd_count = sum(1 for c in cmd_nodes if c.get("name", "").lower() not in base_cmd_names)
            if ext_attr_count + ext_cmd_count > 0:
                report_ok(f"Extension ID ranges: {ext_attr_count} attr(s), {ext_cmd_count} cmd(s) \u2014 all >= 1000000")

    # Check callType without BaseForm (structural warning)
    if not stopped and not is_extension:
        call_type_without_base = False
        fe_node = root.find(f"{{{F_NS}}}Events")
        if fe_node is not None:
            for evt in fe_node.findall(f"{{{F_NS}}}Event"):
                if evt.get("callType", ""):
                    call_type_without_base = True
                    break
        if not call_type_without_base:
            for cmd in cmd_nodes:
                for action in cmd.findall(f"{{{F_NS}}}Action"):
                    if action.get("callType", ""):
                        call_type_without_base = True
                        break
                if call_type_without_base:
                    break
        if call_type_without_base:
            report_warn("callType attributes found but no BaseForm \u2014 possible incorrect structure")

    # --- Check 12: Type values validation ---
    if not stopped:
        type_ok = True
        type_checked = 0
        # XDTO type names are case-sensitive: compare everywhere with the exact case.
        for tn in root.iter(f"{{{V8_NS}}}Type"):
            if stopped:
                break
            tv = inner_text(tn).strip()
            if not tv:
                continue
            type_checked += 1
            if tv in KNOWN_INVALID_TYPES:
                report_error(f"12. Type '{tv}': invalid runtime/UI type (not valid in XDTO schema)")
                type_ok = False
                continue
            if tv in VALID_CLOSED_TYPES:
                continue
            m = re.match(r'^cfg:(.+)$', tv)
            if m:
                cfg_val = m.group(1)
                # A type without an object name: dynamic list, constants set, any report.
                if cfg_val in ("DynamicList", "ConstantsSet", "ReportObject"):
                    continue
                # Local: cfg:Catalogs.X is the export folder name, not a type — the platform refuses it.
                fm = re.match(r'^([^.]+)\.', cfg_val)
                if fm and fm.group(1) in EXPORT_FOLDER_TYPES:
                    folder = fm.group(1)
                    hint = f" \u2014 a reference type is 'cfg:{EXPORT_FOLDER_TYPES[folder]}.<Name>'" if EXPORT_FOLDER_TYPES[folder] else ""
                    report_error(f"12. Type '{tv}': export folder name '{folder}' instead of a type{hint}")
                    type_ok = False
                    continue
                if fm:
                    pfx = fm.group(1)
                    if pfx in VALID_CFG_PREFIXES:
                        # ExternalDataProcessorObject/ExternalReportObject valid only for EPF/ERF, not config
                        if is_config_context and pfx in ("ExternalDataProcessorObject", "ExternalReportObject"):
                            report_error(f"12. Type '{tv}': External* type in configuration context (use DataProcessorObject/ReportObject instead)")
                            type_ok = False
                        continue
                report_warn(f"12. Type '{tv}': unrecognized cfg prefix")
                type_ok = False
                continue
            if ':' in tv:
                continue
            report_warn(f"12. Type '{tv}': bare type without namespace prefix")
            type_ok = False
        if type_checked == 0:
            report_ok("12. Types: no type values to check")
        elif type_ok:
            report_ok(f"12. Types: {type_checked} values, all valid")

    # --- Check 13: prefixes in values are declared in the file itself ---
    # `cfg:DataProcessorObject.X` inside <v8:Type> with an undeclared xmlns:cfg is valid XML
    # the platform cannot read at all: "XDTO exception while reading the file".
    if not stopped:
        prefix_errors = 0
        prefix_checked = 0
        prefix_pattern = re.compile(r'^([A-Za-z_][A-Za-z0-9_.-]*):.+$')

        def prefix_declared(node, prefix):
            return prefix in node.nsmap or any(prefix in anc.nsmap for anc in node.iterancestors())

        for node in root.iter():
            if not isinstance(node.tag, str):
                continue
            if lname(node) not in ('Type', 'TypeSet'):
                continue
            if len(node):
                continue   # leaf nodes only: the wrapper <Type> and the nested <v8:Type> carry the same value
            val = inner_text(node).strip()
            if not val:
                continue
            m = prefix_pattern.match(val)
            if not m:
                continue
            prefix_checked += 1
            pfx = m.group(1)
            if not prefix_declared(node, pfx):
                report_error(f"13. Type '{val}': namespace prefix '{pfx}:' is not declared \u2014 the platform cannot read the file (XDTO)")
                prefix_errors += 1

        for node in root.iter():
            if not isinstance(node.tag, str):
                continue
            if f"{{{XSI_NS}}}type" not in node.attrib:
                continue
            val = node.get(f"{{{XSI_NS}}}type")
            m = prefix_pattern.match(val)
            if not m:
                continue
            prefix_checked += 1
            pfx = m.group(1)
            if not prefix_declared(node, pfx):
                report_error(f"13. xsi:type='{val}': namespace prefix '{pfx}:' is not declared \u2014 the platform cannot read the file (XDTO)")
                prefix_errors += 1

        if prefix_checked == 0:
            report_ok("13. Namespace prefixes: nothing to check")
        elif prefix_errors == 0:
            report_ok(f"13. Namespace prefixes: {prefix_checked} values, all declared")

    # --- Check 14: the form's format version == its descriptor; compare with the dump ---
    # The form body and its Forms/<Name>.xml descriptor are loaded in one version only.
    if not stopped:
        form_ver = root.get("version", "")
        owner_path = ext_body_owner(context_path)
        owner_ver = root_version(owner_path) if owner_path else None
        dump_ver = root_version(dump_anchor) if dump_anchor else None
        base_form_el = root.find(f"{{{F_NS}}}BaseForm")
        base_form_ver = base_form_el.get("version", "") if base_form_el is not None else ""

        if not form_ver:
            report_ok("14. Format version: not comparable")
        elif owner_ver and form_ver != owner_ver:
            report_error(f"14. Format version {form_ver} differs from the form descriptor {os.path.basename(owner_path)} ({owner_ver}) \u2014 the platform refuses to load parts of one object in different formats")
        elif owner_ver and base_form_ver and base_form_ver != owner_ver:
            report_error(f"14. <BaseForm> format version {base_form_ver} differs from the form descriptor {os.path.basename(owner_path)} ({owner_ver}) \u2014 the platform refuses to load parts of one object in different formats")
        elif dump_ver and form_ver != dump_ver:
            report_warn(f"14. Format version {form_ver} differs from the dump ({dump_ver}) \u2014 the platform loads it, but the dump is no longer uniform (typical after merging branches dumped by different platforms)")
        elif owner_ver or dump_ver:
            report_ok(f"14. Format version: {form_ver}, matches the descriptor and the dump")

    # --- Nodes whose enum/property values and child order are checked ---
    # Form nodes of a type in the scope (outside <BaseForm> — the platform writes it): the root,
    # named nodes and dynamic-list settings (unnamed; the label names the attribute).
    def enum_check_nodes(scope):
        out = [{"Node": root, "Type": "Form", "Label": "Form"}]
        for n in root.iter():
            if not isinstance(n.tag, str):
                continue
            if not in_form_ns(n):
                continue
            if lname(n) not in scope:
                continue
            named = "name" in n.attrib
            settings = lname(n) == "Settings" and n.get(f"{{{XSI_NS}}}type") == "DynamicList"
            if not (named or settings):
                continue
            if any(lname(a) == "BaseForm" for a in n.iterancestors()):
                continue
            if named:
                label = f"{lname(n)} '{n.get('name')}'"
            else:
                parent = n.getparent()
                label = f"{lname(n)} of {lname(parent)} '{parent.get('name')}'"
            out.append({"Node": n, "Type": lname(n), "Label": label})
        return out

    # --- Check 15: enum property values ---
    # The platform reads an enum by its exact name: another case or a value outside the list is an
    # XDTO load error. An old name (synonym) is accepted and converted — a warning.
    if not stopped:
        enum_checked = 0
        check15_ok = True
        for it in enum_check_nodes(ENUM_SCOPE_TYPES):
            if stopped:
                break
            label = it["Label"]
            for c in it["Node"]:
                if not isinstance(c.tag, str) or not in_form_ns(c):
                    continue
                if len(c) or not inner_text(c):
                    continue
                prop = lname(c)
                allowed = VALID_ENUM_VALUES.get(f"{it['Type']}.{prop}")
                if allowed is None:
                    allowed = VALID_ENUM_VALUES.get(prop)
                if allowed is None:
                    continue
                val = inner_text(c)
                enum_checked += 1
                if val in ENUM_VALUE_ALIASES and ENUM_VALUE_ALIASES[val] in allowed and val in allowed:
                    report_warn(f"15. {label}: {prop} '{val}' is an old name \u2014 the platform converts it to '{ENUM_VALUE_ALIASES[val]}'")
                elif val not in allowed:
                    hint = [a for a in allowed if a.lower() == val.lower()]
                    if hint:
                        report_error(f"15. {label}: {prop} '{val}' \u2014 wrong case, the platform will not load it; use '{hint[0]}'")
                    else:
                        syn = ENUM_INPUT_SYNONYMS.get(f"{it['Type']}.{prop}")
                        use = [v for k, v in syn.items() if k.lower() == val.lower()] if syn else []
                        if use:
                            report_error(f"15. {label}: {prop} '{val}' is not valid for {it['Type']}, the platform will not load it; use '{use[0]}'")
                        else:
                            report_error(f"15. {label}: {prop} has invalid value '{val}' (allowed: {', '.join(allowed)})")
                    check15_ok = False
        if check15_ok:
            report_ok(f"15. Enum values: {enum_checked} checked")

    # --- Check 16: element property order ---
    # The platform writes child tags in its own order; another order is accepted and reordered on dump.
    if not stopped:
        child_rank = {}
        for tag, order_text in CHILD_TAG_ORDER.items():
            child_rank[tag] = {name: index for index, name in enumerate(order_text.split(' '))}
        order_bad = 0
        for it in enum_check_nodes(set(CHILD_TAG_ORDER.keys())):
            if it["Type"] == "Form":
                continue
            ranks = child_rank.get(it["Type"])
            prev = None
            prev_rank = -1
            for c in it["Node"]:
                if not isinstance(c.tag, str):
                    continue
                r = ranks.get(lname(c), -1) if ranks else -1
                if r < 0:
                    continue
                if r < prev_rank:
                    report_warn(f"16. {it['Type']} '{it['Node'].get('name')}': <{lname(c)}> stands after <{prev}>, the platform writes it before \u2014 it reorders them on dump")
                    order_bad += 1
                    break
                prev = lname(c)
                prev_rank = r
        if order_bad == 0:
            report_ok("16. Property order: matches the platform")

    # --- Check 17: dynamic list settings under a compatibility mode below 8.3.19 ---
    # Such a configuration accepts Field / CalculatedField / Parameter on load and keeps them in the
    # infobase, but never writes them to the XML dump.
    if not stopped and is_config_context:
        try:
            with open(dump_anchor, encoding="utf-8", errors="replace") as handle:
                cfg_head = handle.read(65536)
        except OSError:
            cfg_head = ""
        m = re.search(r'<CompatibilityMode>([^<]+)</CompatibilityMode>', cfg_head)
        if m:
            compat_mode = m.group(1).strip()
        elif '<ConfigurationExtensionPurpose>' in cfg_head:
            m = re.search(r'<ConfigurationExtensionCompatibilityMode>([^<]+)</ConfigurationExtensionCompatibilityMode>', cfg_head)
            compat_mode = m.group(1).strip() if m else ""
        else:
            compat_mode = ""
        cm = re.match(r'^Version(\d+)_(\d+)(?:_(\d+))?$', compat_mode)
        compat_rank = (int(cm.group(1)) * 10000 + int(cm.group(2)) * 100 + int(cm.group(3) or 0)) if cm else 0
        if 0 < compat_rank < 80319:
            dyn_bad = 0
            for a in attr_nodes:
                st = a.find(f"{{{F_NS}}}Settings")
                if st is None or st.get(f"{{{XSI_NS}}}type") != 'DynamicList':
                    continue
                if st.find(f"{{{F_NS}}}Field") is not None or st.find(f"{{{F_NS}}}CalculatedField") is not None or st.find(f"{{{F_NS}}}Parameter") is not None:
                    report_warn(f"17. Dynamic list '{a.get('name', '')}': Field/CalculatedField/Parameter under compatibility mode {compat_mode} (< 8.3.19) are kept in the infobase but not written to the XML dump")
                    dyn_bad += 1
            if dyn_bad == 0:
                report_ok(f"17. Dynamic list settings: dumpable under {compat_mode}")

    # Members of ChildItems outside <BaseForm> (the platform writes it) — form elements,
    # command bars and menus.
    members = []
    if not stopped:
        members = [m for ci in root.iter(f"{{{F_NS}}}ChildItems") for m in ci
                   if isinstance(m.tag, str) and not any(lname(a) == "BaseForm" for a in m.iterancestors())]
    member_types = {}   # node id -> canonical tag (for 19/20; unknown tags are not checked further)

    # --- Check 18: form element tag ---
    # The tag of a ChildItems member comes from the format dictionary (XSD logform) and is not
    # newer than the form's format version.
    if not stopped:
        check18_ok = True
        form_rank = format_rank(root.get("version", ""))
        for m in members:
            if stopped:
                break
            tag = lname(m)
            if "name" in m.attrib:
                label = f"<{tag}> '{m.get('name')}'"
            elif "id" in m.attrib:
                label = f"<{tag}> id={m.get('id')}"
            else:
                label = f"<{tag}>"
            # Without name/id the platform loads the element with an empty name / id=0
            missing = [a for a in ("name", "id") if not m.get(a)]
            if missing:
                report_error(f"18. {label}: missing {' and '.join(missing)} attribute{'s' if len(missing) > 1 else ''}")
                check18_ok = False
            known = tag if tag in FORM_ELEMENT_TAGS else None
            alias = tag if tag in FORM_ELEMENT_TAG_ALIASES else None
            if known:
                since = FORM_ELEMENT_TAGS[known]
                if form_rank > 0 and format_rank(since) > form_rank:
                    report_error(f"18. {label}: not available in format {root.get('version', '')} (since {since})")
                    check18_ok = False
                else:
                    member_types[id(m)] = known
            elif alias:
                report_warn(f"18. {label} is an old name \u2014 the platform reads it as <{FORM_ELEMENT_TAG_ALIASES[alias]}>")
                member_types[id(m)] = FORM_ELEMENT_TAG_ALIASES[alias]
            else:
                hint = next((k for k in FORM_ELEMENT_TAGS if k.lower() == tag.lower()), None)
                if not hint:
                    hint = next((FORM_ELEMENT_TAG_ALIASES[k] for k in FORM_ELEMENT_TAG_ALIASES if k.lower() == tag.lower()), None)
                if hint:
                    report_error(f"18. {label}: wrong case, use <{hint}>")
                else:
                    report_error(f"18. {label} is not a form element type")
                check18_ok = False
        if check18_ok:
            report_ok(f"18. Element types: {len(members)} checked")

    # --- Check 19: element companions ---
    # A context menu, a command bar and table additions exist only on their own types; each — once.
    if not stopped:
        check19_ok = True
        for m in members:
            if stopped:
                break
            if id(m) not in member_types:
                continue
            etype = member_types[id(m)]
            seen = set()
            for c in m:
                if not isinstance(c.tag, str) or not in_form_ns(c):
                    continue
                ct = lname(c)
                if ct != "ExtendedTooltip" and ct not in COMPANION_PARENTS:
                    continue
                if ct.lower() in seen:
                    report_error(f"19. {etype} '{m.get('name')}': duplicate <{ct}>")
                    check19_ok = False
                    continue
                seen.add(ct.lower())
                if ct == "ExtendedTooltip":
                    continue
                if etype not in COMPANION_PARENTS[ct]:
                    report_error(f"19. {etype} '{m.get('name')}' cannot have <{ct}>")
                    check19_ok = False
        if check19_ok:
            report_ok("19. Companions: match element types")

    # --- Check 20: element properties ---
    # A child tag is a property of its type (dump corpus ∪ XSD); ChildItems — containers only.
    if not stopped:
        check20_ok = True
        for m in members:
            if stopped:
                break
            if id(m) not in member_types:
                continue
            etype = member_types[id(m)]
            allowed = ELEMENT_PROPERTY_TAGS.get(etype)
            for c in m:
                if not isinstance(c.tag, str) or not in_form_ns(c):
                    continue
                pt = lname(c)
                if pt == "ExtendedTooltip" or pt in COMPANION_PARENTS:
                    continue
                if pt == "ChildItems":
                    if etype not in CONTAINER_TYPES:
                        report_error(f"20. {etype} '{m.get('name')}' cannot have <ChildItems>")
                        check20_ok = False
                    continue
                if allowed is None or pt in allowed:
                    continue
                hints = sorted(a for a in allowed if a.lower() == pt.lower())
                if hints:
                    report_warn(f"20. {etype} '{m.get('name')}': <{pt}> \u2014 wrong case, use <{hints[0]}>")
                else:
                    report_warn(f"20. {etype} '{m.get('name')}': <{pt}> is not a property of {etype}")
                check20_ok = False
        if check20_ok:
            report_ok("20. Element properties: match element types")

    # --- Check 21: element placement in a container ---
    # What may be put into a container follows the form editor (its fingerprint is the dump corpus).
    if not stopped:
        check21_ok = True
        for m in members:
            if stopped:
                break
            if id(m) not in member_types:
                continue
            owner = m.getparent().getparent()
            if owner is root:
                owner_type = "Form"
            elif id(owner) in member_types:
                owner_type = member_types[id(owner)]
            elif lname(owner) in CHILD_ITEMS_PLACEMENT:
                owner_type = lname(owner)
            else:
                owner_type = None
            if not owner_type or owner_type not in CHILD_ITEMS_PLACEMENT:
                continue
            if member_types[id(m)] in CHILD_ITEMS_PLACEMENT[owner_type]:
                continue
            where = "the form" if owner_type == "Form" else f"{owner_type} '{owner.get('name')}'"
            report_warn(f"21. {member_types[id(m)]} '{m.get('name')}' cannot be placed in {where}")
            check21_ok = False
        if check21_ok:
            report_ok("21. Element placement: match containers")

    # --- Check 23: addition source ---
    # The source of a search string, view status and search control is a table (a view status may
    # also name a PDF field). A nonexistent Item is silently dropped with the link.
    if not stopped:
        check23_ok = True
        addition_types = {'SearchStringAddition': 'SearchStringRepresentation',
                          'ViewStatusAddition': 'ViewStatusRepresentation',
                          'SearchControlAddition': 'SearchControl'}
        type_by_name = {}
        for m in members:
            n = m.get("name", "")
            if n and n.lower() not in type_by_name:
                type_by_name[n.lower()] = member_types.get(id(m))
        additions = []
        for m in members:
            if id(m) not in member_types:
                continue
            if member_types[id(m)] in addition_types:
                additions.append({"Node": m, "Tag": member_types[id(m)], "Owner": None})
            for c in m:
                if not isinstance(c.tag, str) or not in_form_ns(c):
                    continue
                if lname(c) in addition_types:
                    additions.append({"Node": c, "Tag": lname(c), "Owner": m.get("name")})
        for a in additions:
            if stopped:
                break
            src = a["Node"].find(f"{{{F_NS}}}AdditionSource")
            if src is None:
                continue
            label = f"{a['Tag']} '{a['Node'].get('name')}'"
            item_node = src.find(f"{{{F_NS}}}Item")
            item = inner_text(item_node).strip() if item_node is not None else ""
            if not item:
                report_error(f"23. {label}: source item is empty")
                check23_ok = False
                continue
            if item.lower() not in type_by_name:
                report_error(f"23. {label}: source item '{item}' not found in the form \u2014 the platform drops the link on load")
                check23_ok = False
                continue
            item_type = type_by_name[item.lower()]
            sources = ('Table', 'PDFDocumentField') if a["Tag"] == 'ViewStatusAddition' else ('Table',)
            if item_type is not None and item_type not in sources:
                report_warn(f"23. {label}: source item '{item}' is {item_type}, expected {' or '.join(sources)}")
                check23_ok = False
            elif a["Owner"] and item != a["Owner"]:
                report_warn(f"23. {label}: source item '{item}' is not its owner '{a['Owner']}'")
                check23_ok = False
            type_node = src.find(f"{{{F_NS}}}Type")
            src_type = inner_text(type_node).strip() if type_node is not None else ""
            if src_type != addition_types[a["Tag"]]:
                report_warn(f"23. {label}: source type '{src_type}' does not match the addition, expected {addition_types[a['Tag']]}")
                check23_ok = False
        if check23_ok:
            report_ok("23. Addition sources: match items")

    # --- Check 22: handlers — the form module ---
    # Form.xml bindings (events, command actions) are matched against the procedures of the module
    # <Form.xml directory>/Form/Module.bsl. Only the form module is read.
    if not stopped:
        if not os.path.isfile(form_module_path):
            report_ok("22. Form module handlers: no module \u2014 skipped")
        else:
            module_text = read_module_text(form_module_path)
            if module_text is None:
                report_warn("22. Form module is not UTF-8 \u2014 handlers are not checked")
            else:
                bsl = bsl_scan(module_text)
                outline = module_outline(bsl["Code"])
                procs = {}
                for p in outline["procs"]:
                    if p["name"].lower() not in procs:
                        procs[p["name"].lower()] = p
                bound = set()
                check22_ok = True

                events = root.xpath(".//f:Events/f:Event[not(ancestor::f:BaseForm)]", namespaces=NSMAP)
                for evt in events:
                    if stopped:
                        break
                    h = inner_text(evt).strip()
                    if not h:
                        continue
                    bound.add(h.lower())
                    evt_name = evt.get("name", "")
                    if GUID_RE.match(evt_name):
                        continue
                    if has_base_form and not evt.get("callType"):
                        continue
                    if h.lower() in procs:
                        continue
                    owner = evt.getparent().getparent()
                    what = f"Form event '{evt_name}'" if owner is root else f"Event '{evt_name}' of {lname(owner)} '{owner.get('name')}'"
                    report_error(f"22. {what}: handler '{h}' not found in the form module")
                    check22_ok = False
                for cmd in cmd_nodes:
                    if stopped:
                        break
                    for act in cmd.findall(f"{{{F_NS}}}Action"):
                        h = inner_text(act).strip()
                        if not h:
                            continue
                        bound.add(h.lower())
                        if has_base_form and not act.get("callType"):
                            continue
                        if h.lower() in procs:
                            continue
                        report_error(f"22. Command '{cmd.get('name', '')}': action '{h}' not found in the form module")
                        check22_ok = False

                # Local (former check 13): the bound procedures themselves — declared once, the right
                # compilation directive, no more mandatory parameters than the platform passes.
                declared = bsl_procedures(bsl["Code"])
                handler_refs = []
                for evt in events:
                    h = inner_text(evt).strip()
                    if not h:
                        continue
                    evt_name = evt.get("name", "")
                    if GUID_RE.match(evt_name):
                        continue
                    if has_base_form and not evt.get("callType"):
                        continue
                    owner = evt.getparent().getparent()
                    owner_tag = "Form" if owner is root else lname(owner)
                    where = f"Form event '{evt_name}'" if owner is root else f"Event '{evt_name}' of {lname(owner)} '{owner.get('name')}'"
                    handler_refs.append({"Owner": owner_tag, "Event": evt_name, "Handler": h, "Where": where})
                for cmd in cmd_nodes:
                    for act in cmd.findall(f"{{{F_NS}}}Action"):
                        h = inner_text(act).strip()
                        if not h:
                            continue
                        if has_base_form and not act.get("callType"):
                            continue
                        handler_refs.append({"Owner": "Command", "Event": "Action", "Handler": h,
                                             "Where": f"Command '{cmd.get('name', '')}'"})
                seen_duplicates = set()
                for ref in handler_refs:
                    if stopped:
                        break
                    decls = declared.get(ref["Handler"].lower())
                    if not decls:
                        continue   # reported above: not found
                    if len(decls) > 1:
                        if ref["Handler"].lower() not in seen_duplicates:
                            seen_duplicates.add(ref["Handler"].lower())
                            report_error(f"22. Handler '{ref['Handler']}' is declared {len(decls)} times in the form module (lines {', '.join(str(d['Line']) for d in decls)}) \u2014 the module does not compile")
                            check22_ok = False
                        continue
                    decl = decls[0]
                    if not re.match(r'^[A-Za-z]\w*$', ref["Event"]):
                        continue
                    if not decl["Directive"]:
                        report_warn(f"22. {ref['Where']}: handler '{decl['Name']}' (Module.bsl:{decl['Line']}) has no compilation directive \u2014 it compiles &НаСервере")
                        check22_ok = False
                    else:
                        server_event = ref["Event"].endswith("AtServer")
                        if server_event and decl["Directive"] not in ("server", "servernc"):
                            report_warn(f"22. {ref['Where']}: handler '{decl['Name']}' (Module.bsl:{decl['Line']}) is not a server procedure \u2014 a *AtServer event needs &НаСервере")
                            check22_ok = False
                        elif not server_event and decl["Directive"] != "client":
                            report_warn(f"22. {ref['Where']}: handler '{decl['Name']}' (Module.bsl:{decl['Line']}) is not &НаКлиенте \u2014 client events and commands run on the client")
                            check22_ok = False
                    arity_key = f"{ref['Owner']}|{ref['Event']}".lower()
                    if arity_key in EVENT_ARITY and decl["Required"] is not None and decl["Required"] > EVENT_ARITY[arity_key]:
                        report_warn(f"22. {ref['Where']}: handler '{decl['Name']}' (Module.bsl:{decl['Line']}) requires {decl['Required']} parameters, the platform passes at most {EVENT_ARITY[arity_key]}")
                        check22_ok = False

                # A procedure without a binding. Not dangling: exported, with an extension annotation,
                # Подключаемый_* (attached by SSL), named in the module code or equal to a literal,
                # or ending with a concatenation piece in a handler position.
                lits = set()
                tails = []
                for lit in bsl["Literals"]:
                    t = str(lit["text"]).strip()
                    if not t:
                        continue
                    lits.add(t.lower())
                    for prefix_re in HANDLER_ARG_PREFIXES:
                        m = prefix_re.search(lit["prefix"])
                        if m and '+' in (m.group('a') or ''):
                            tails.append(t)
                            break
                word_count = {}
                for w in re.split(r'\W+', "\n".join(bsl["Code"])):
                    if not w:
                        continue
                    word_count[w.lower()] = word_count.get(w.lower(), 0) + 1
                for p in outline["procs"]:
                    if stopped:
                        break
                    n = p["name"]
                    if n.lower() in bound or n.lower() in lits:
                        continue
                    if n.lower().startswith("подключаемый_"):
                        continue
                    k = p["start"] - 1
                    ann = []
                    while k < p["end"] - 1 and re.match(r'^\s*&', bsl["Code"][k]):
                        ann.append(bsl["Code"][k])
                        k += 1
                    hdr = bsl["Code"][k]
                    e = k
                    while ')' not in hdr and e + 1 < p["end"]:
                        e += 1
                        hdr += ' ' + bsl["Code"][e]
                    if re.search(r'\)\s*(?:Экспорт|Export)(?!\w)', hdr, re.I):
                        continue
                    if any(re.search(r'^\s*&\s*(?:Перед|После|Вместо|ИзменениеИКонтроль|Before|After|Around|ChangeAndValidate)\s*\(', line, re.I) for line in ann):
                        continue
                    if word_count.get(n.lower(), 0) > 1:
                        continue
                    if any(n.lower().endswith(t.lower()) for t in tails):
                        continue
                    report_warn(f"22. Procedure '{n}' (Module.bsl:{k + 1}) is not bound in Form.xml and not referenced in the form module \u2014 dead code, unless a common module attaches it by name")
                    check22_ok = False
                if check22_ok:
                    report_ok("22. Form module handlers: bindings match procedures")

    # Form attributes by name (case-insensitive, as 1C names). In an extension form — the base
    # form's attributes too. An own copy of a borrowed attribute wins.
    def form_attribute_map():
        result = {}
        candidates = []
        attrs = root.find(f"{{{F_NS}}}Attributes")
        if attrs is not None:
            candidates.extend(attrs.findall(f"{{{F_NS}}}Attribute"))
        base = root.find(f"{{{F_NS}}}BaseForm")
        if base is not None:
            base_attrs = base.find(f"{{{F_NS}}}Attributes")
            if base_attrs is not None:
                candidates.extend(base_attrs.findall(f"{{{F_NS}}}Attribute"))
        for a in candidates:
            n = a.get("name", "")
            if n and n.lower() not in result:
                result[n.lower()] = a
        return result

    # --- Check 24: module variables against form attributes ---
    # A module variable (Перем outside procedures) named like a form attribute does not compile.
    if not stopped:
        if not os.path.isfile(form_module_path):
            report_ok("24. Module variables: no module \u2014 skipped")
        else:
            module_text = read_module_text(form_module_path)
            if module_text is None:
                report_warn("24. Form module is not UTF-8 \u2014 module variables are not checked")
            else:
                bsl = bsl_scan(module_text)
                outline = module_outline(bsl["Code"])
                in_proc = [False] * (len(bsl["Code"]) + 1)
                for p in outline["procs"]:
                    for k in range(p["start"], min(p["end"], len(bsl["Code"])) + 1):
                        in_proc[k] = True
                form_attrs = form_attribute_map()
                check24_ok = True
                for v in var_declarations(bsl["Mask"]):
                    line_no = v["Line"]
                    if (0 < line_no < len(in_proc) and in_proc[line_no]) or v["Name"].lower() not in form_attrs:
                        continue
                    report_error(f"24. Module variable '{v['Name']}' (Module.bsl:{line_no}) has the same name as form attribute '{form_attrs[v['Name'].lower()].get('name')}' \u2014 the platform will not compile the module: \"Переменная с указанным именем уже определена\"")
                    check24_ok = False
                if check24_ok:
                    report_ok("24. Module variables: no clash with form attributes")

    # --- Check 25: conditional appearance fields ---
    # A conditional appearance filter field is a path from a form attribute. A stale path is accepted
    # silently — the rule just never fires.
    if not stopped:
        ca_node = root.find(f"{{{F_NS}}}Attributes/{{{F_NS}}}ConditionalAppearance")
        if ca_node is None:
            report_ok("25. Conditional appearance fields: none")
        else:
            ca_attrs = form_attribute_map()
            ca_cols = {}
            check25_ok = True
            seen25 = set()
            for t in ca_node.xpath(".//dcsset:left | .//dcsset:right", namespaces=NSMAP):
                if not t.get(f"{{{XSI_NS}}}type", "").endswith(':Field'):
                    continue
                path = inner_text(t).strip()
                if not path or path.lower() in seen25:
                    continue
                seen25.add(path.lower())
                segs = path.split(".")
                attr = ca_attrs.get(segs[0].lower())
                if attr is None:
                    report_warn(f"25. Conditional appearance: filter field '{path}' \u2014 the form has no attribute '{segs[0]}' \u2014 a stale path, the platform accepts it without error")
                    check25_ok = False
                    continue
                ts = [inner_text(tn).strip() for tn in attr.findall(f"{{{F_NS}}}Type/{{{V8_NS}}}Type")]
                if len(segs) < 2 or len(ts) != 1 or ts[0] not in ('v8:ValueTable', 'v8:ValueTree'):
                    continue
                an = attr.get("name", "")
                if an.lower() not in ca_cols:
                    cols = set()
                    columns = attr.find(f"{{{F_NS}}}Columns")
                    if columns is not None:
                        for c in columns.findall(f"{{{F_NS}}}Column"):
                            if c.get("name"):
                                cols.add(c.get("name").lower())
                    ca_cols[an.lower()] = cols
                if segs[1].lower() not in ca_cols[an.lower()]:
                    report_warn(f"25. Conditional appearance: filter field '{path}' \u2014 attribute '{segs[0]}' has no column '{segs[1]}' \u2014 a stale path, the platform accepts it without error")
                    check25_ok = False
            if check25_ok:
                report_ok("25. Conditional appearance fields: rooted at form attributes")

    # --- Check 26: reference value in a filter/parameter (dcscor:DesignTimeValue) ---
    # The "Enum.X.EnumValue.Y" form (choice-list format) is not resolved here: the load passes, the
    # value stays a string, and the condition never matches.
    if not stopped:
        check26_ok = True
        for n in root.iter():
            if not isinstance(n.tag, str):
                continue
            if not n.get(f"{{{XSI_NS}}}type", "").endswith(':DesignTimeValue'):
                continue
            v = inner_text(n).strip()
            m = re.match(r'^(?:Enum|Перечисление)\.([^.]+)\.(?:EnumValue|ЗначениеПеречисления)\.(.+)$', v, re.I)
            if m:
                fixed = "Перечисление." + m.group(1) + "." + m.group(2)
                report_error(f"26. Design-time value '{v}' \u2014 the platform does not resolve the EnumValue form here, the condition never matches; write '{fixed}'")
                check26_ok = False
        if check26_ok:
            report_ok("26. Design-time values: resolvable")

    # --- Check 27: web:/win: color names from the platform palette ---
    # A name outside the palette makes the platform reject the whole Form.xml ("XDTO exception").
    # The platform compares the name case-insensitively (web:red == web:Red).
    if not stopped:
        check27_ok = True
        seen27 = set()
        for n in root.iter():
            if not isinstance(n.tag, str) or len(n):
                continue
            xt = n.get(f"{{{XSI_NS}}}type", "")
            if not (xt.endswith(':Color') or lname(n).endswith('Color')):
                continue
            v = inner_text(n).strip()
            m = re.match(r'^(web|win):(\w+)$', v, re.I)
            if not m or v.lower() in seen27:
                continue
            seen27.add(v.lower())
            palette = WEB_COLORS if m.group(1).lower() == 'web' else WIN_COLORS
            if m.group(2) not in palette:
                hint = " (the platform name is win:DisabledText)" if m.group(1).lower() == 'win' and m.group(2).lower() == 'graytext' else ""
                report_error(f"27. Color '{v}' is not in the platform {m.group(1)}: palette{hint} \u2014 the platform rejects the whole form on load")
                check27_ok = False
        if check27_ok:
            report_ok("27. Color names: in platform palettes")

    # --- Check 28 (local, was 12b): the owner of a default object / record form ---
    owner_descriptor = None
    if not stopped and form_name:
        form_dir_path = os.path.dirname(os.path.dirname(context_path))
        forms_dir_path = os.path.dirname(form_dir_path)
        if os.path.basename(forms_dir_path) == "Forms":
            owner_dir_path = os.path.dirname(forms_dir_path)
            owner_xml_path = owner_dir_path + ".xml"
            if os.path.isfile(owner_xml_path):
                try:
                    owner_descriptor = etree.parse(owner_xml_path, etree.XMLParser(remove_blank_text=True, resolve_entities=False)).getroot()
                except Exception:
                    owner_descriptor = None
    if owner_descriptor is not None:
        owner_node = None
        for c in owner_descriptor:
            if isinstance(c.tag, str):
                owner_node = c
                break
        owner_props = owner_node.find(f"{{{MD_NS}}}Properties") if owner_node is not None else None
        owner_kind = lname(owner_node) if owner_node is not None else ""
        owner_name_node = owner_props.find(f"{{{MD_NS}}}Name") if owner_props is not None else None
        owner_name = inner_text(owner_name_node).strip() if owner_name_node is not None else ""
        main_attr = None
        for attr in attr_nodes:
            main_node = attr.find(f"{{{F_NS}}}MainAttribute")
            if main_node is not None and inner_text(main_node) == "true":
                main_attr = attr
                break
        main_types = []
        if main_attr is not None:
            for tn in main_attr.findall(f"{{{F_NS}}}Type/{{{V8_NS}}}Type"):
                if inner_text(tn).strip():
                    main_types.append(inner_text(tn).strip())
        if owner_props is not None and owner_name and owner_kind in OWNER_KINDS:
            own_form_ref = f"{owner_kind}.{owner_name}.Form.{form_name}"
            slots = []
            for slot in ("DefaultObjectForm", "DefaultFolderForm", "DefaultRecordForm",
                         "AuxiliaryObjectForm", "AuxiliaryFolderForm", "AuxiliaryRecordForm"):
                slot_node = owner_props.find(f"{{{MD_NS}}}{slot}")
                if slot_node is not None and inner_text(slot_node).strip() == own_form_ref:
                    slots.append(slot)
            if slots and main_attr is not None:
                expected_type = f"cfg:InformationRegisterRecordManager.{owner_name}" if owner_kind == "InformationRegister" else f"cfg:{owner_kind}Object.{owner_name}"
                if len(main_types) != 1 or main_types[0] != expected_type:
                    report_error(f"28. Main attribute '{main_attr.get('name')}' has type '{', '.join(main_types)}', but the form is {' / '.join(slots)} of {owner_kind}.{owner_name} \u2014 expected '{expected_type}' (form copied from another object?)")
                else:
                    report_ok(f"28. Owner: main attribute '{main_attr.get('name')}' is {expected_type}")
            if main_attr is not None and len(main_types) == 1 and main_types[0] == f"cfg:{owner_kind}Object.{owner_name}":
                main_name = main_attr.get("name", "")
                bound_paths = {inner_text(dp).strip() for dp in root.iter(f"{{{F_NS}}}DataPath")}
                for length_tag, bind_tag in (("DescriptionLength", "Description"), ("CodeLength", "Code")):
                    length_node = owner_props.find(f"{{{MD_NS}}}{length_tag}")
                    if length_node is not None and inner_text(length_node).strip() == "0" and f"{main_name}.{bind_tag}" in bound_paths:
                        report_error(f"28. '{main_name}.{bind_tag}' is bound, but {owner_kind}.{owner_name} has {length_tag}=0 \u2014 the object has no {bind_tag}")

    # --- Check 29 (local, was 14): form data conversion needs the server form context ---
    # РеквизитФормыВЗначение / ЗначениеВРеквизитФормы need the form context on the server — a call in
    # a procedure explicitly compiled &НаКлиенте, &НаСервереБезКонтекста or
    # &НаКлиентеНаСервереБезКонтекста is an error. Without a directive a form module is server-side.
    if not stopped:
        conv_text = read_module_text(form_module_path) if os.path.isfile(form_module_path) else None
        if conv_text is not None:
            conversion_errors = 0
            for conv in form_data_conversions(conv_text.replace("\r", "").split("\n")):
                if stopped:
                    break
                if conv["Directive"] and conv["Directive"] != "server":
                    dir_name = {
                        "client": "&НаКлиенте",
                        "servernc": "&НаСервереБезКонтекста",
                        "clientservernc": "&НаКлиентеНаСервереБезКонтекста",
                    }.get(conv["Directive"], "&НаКлиентеНаСервере")
                    report_error(f"29. Module.bsl line {conv['Line']}: {conv['Call']} in '{conv['Procedure']}' compiled {dir_name} \u2014 it needs the form context on the server (&НаСервере)")
                    conversion_errors += 1
            if conversion_errors == 0:
                report_ok("29. Form data conversion: server context only")

    # --- Summary ---
    checks = ok_count + errors + warnings

    if errors == 0 and warnings == 0 and not detailed:
        print(f"=== Validation OK: Form.{form_name} ({checks} checks) ===")
    else:
        print("")
        if detailed:
            print("---")
            print(f"Total: {len(all_elements)} elements, {len(attr_nodes)} attributes, {len(cmd_nodes)} commands")
        if stopped:
            print(f"Stopped after {max_errors} errors. Fix and re-run.")
        print(f"=== Result: {errors} errors, {warnings} warnings ({checks} checks) ===")

    sys.exit(1 if errors > 0 else 0)


if __name__ == "__main__":
    main()
