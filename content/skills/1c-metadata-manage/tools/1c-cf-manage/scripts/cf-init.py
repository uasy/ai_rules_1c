#!/usr/bin/env python3
# cf-init v1.18 — Create empty 1C configuration scaffold
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Synced with cf-init.ps1 v1.18 (upstream 4a8f523): -FormatVersion is any N.N value
#        (the verified range 2.17-2.21 is advised, not enforced), a CompatibilityMode
#        newer than the format version is refused before any write, the mobile
#        functionalities and the 2.16/2.17/2.21 properties follow the format version,
#        an empty Vendor/Version is the compact tag, and the emitted files use the
#        Configurator canon (CRLF, no final newline).
"""Generates minimal XML source files for a 1C configuration."""
import sys, os, re, argparse, uuid

# Verified range of the export format: 2.17 (8.3.24) … 2.21 (8.5). The platform that
# does the export sets it, independently of the compatibility mode; versions outside
# the range exist (8.3.23 and older), so they are warned about, not refused.
FORMAT_VERIFIED_MIN = "2.17"
FORMAT_VERIFIED_MAX = "2.21"

# Platform -> the format version it writes. A configuration with a compatibility mode
# newer than its format version is one no platform emits, and an older platform
# silently lowers the mode on load. The ladder mirrors docs/1c-configuration-spec.md §7.1.
PLATFORM_FORMAT_LADDER = {
    "8.3.20": "2.13", "8.3.21": "2.14", "8.3.22": "2.15", "8.3.23": "2.16", "8.3.24": "2.17",
    "8.3.25": "2.18", "8.3.26": "2.19", "8.3.27": "2.20", "8.5.1": "2.21",
}

def esc_xml_text(s):
    """Element text escape: & < > only; the platform keeps the quote and apostrophe raw."""
    return s.replace('&','&amp;').replace('<','&lt;').replace('>','&gt;')

def format_rank(ver):
    """"2.20" -> 220. String comparison is wrong ("2.9" > "2.17"); 0 means malformed."""
    m = re.match(r'^(\d+)\.(\d+)$', ver or '')
    if not m:
        return 0
    return int(m.group(1)) * 100 + int(m.group(2))

def new_uuid():
    return str(uuid.uuid4())

def write_utf8_bom(path, content):
    """XML in the Configurator dump canon: CRLF separators, no final newline."""
    text = content.replace("\r\n", "\n").replace("\n", "\r\n").rstrip("\r\n")
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        f.write(text)

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description='Create empty 1C configuration scaffold', allow_abbrev=False)
    parser.add_argument('-Name', dest='Name', required=True)
    parser.add_argument('-Synonym', dest='Synonym', default=None)
    parser.add_argument('-OutputDir', dest='OutputDir', default='src')
    parser.add_argument('-Version', dest='Version', default='')
    parser.add_argument('-Vendor', dest='Vendor', default='')
    parser.add_argument('-CompatibilityMode', dest='CompatibilityMode', default='Version8_3_24')
    # MDClasses export format version. It is set by the PLATFORM doing the export and
    # does not follow the compatibility mode: 8.3.24 writes 2.17, 8.3.27 writes 2.20.
    # The default 2.17 is the lower bound of the verified range; any N.N value is
    # accepted, because older platforms write 2.13-2.16 and newer ones 2.18-2.21.
    parser.add_argument('-FormatVersion', dest='FormatVersion', default='2.17')
    args = parser.parse_args()

    name = args.Name
    synonym = args.Synonym if args.Synonym else name
    output_dir = args.OutputDir
    version = args.Version
    vendor = args.Vendor
    compat = args.CompatibilityMode
    fmt_ver = args.FormatVersion

    # --- Format version and compatibility mode (before any write) ---
    # Explicitly case-insensitive: PowerShell -eq is case-insensitive by default and
    # Python's == is not, so a silent runtime difference would start right here.
    fmt_rank = format_rank(fmt_ver)
    if fmt_rank == 0:
        print(f"Malformed -FormatVersion '{fmt_ver}' (expected N.N, e.g. 2.17)", file=sys.stderr)
        sys.exit(1)
    if fmt_rank < format_rank(FORMAT_VERIFIED_MIN) or fmt_rank > format_rank(FORMAT_VERIFIED_MAX):
        print(f"WARNING: Format version '{fmt_ver}' is outside the tested range "
              f"{FORMAT_VERIFIED_MIN}-{FORMAT_VERIFIED_MAX} — the scaffold is emitted as requested "
              f"but was not verified on that platform", file=sys.stderr)

    # "DontUse" in Configurator is stored as the CURRENT platform version, not as DontUse
    # (measured on 8.3.25 and 8.3.27: both export Version8_3_8). Legal but not preserved.
    if compat and compat.lower() == 'dontuse':
        print("WARNING: CompatibilityMode 'DontUse' is not \"no restrictions\" — the platform "
              "stores it as Version8_3_8. For no compatibility restrictions use the target "
              "platform version (e.g. Version8_3_27 for 8.3.27).", file=sys.stderr)

    compat_match = re.match(r'^Version(\d+)_(\d+)_(\d+)$', compat or '')
    if compat_match:
        compat_platform = f"{compat_match.group(1)}.{compat_match.group(2)}.{compat_match.group(3)}"
        need_format = PLATFORM_FORMAT_LADDER.get(compat_platform)
        if need_format and fmt_rank < format_rank(need_format):
            print(f"CompatibilityMode '{compat}' needs platform {compat_platform} "
                  f"(format {need_format} or newer), but -FormatVersion is {fmt_ver} — no platform "
                  f"writes such a configuration, and loading it into an older platform silently "
                  f"lowers the mode. Use -FormatVersion {need_format} or an older "
                  f"-CompatibilityMode.", file=sys.stderr)
            sys.exit(1)

    # Format-version gates for the insertions below.
    is_221 = fmt_rank >= 221
    is_218 = fmt_rank >= 218
    is_217 = fmt_rank >= 217
    is_216 = fmt_rank >= 216

    # --- Resolve output dir ---
    if not os.path.isabs(output_dir):
        output_dir = os.path.join(os.getcwd(), output_dir)

    # --- Check existing ---
    cfg_file = os.path.join(output_dir, "Configuration.xml")
    if os.path.exists(cfg_file):
        print(f"Configuration.xml already exists: {cfg_file}", file=sys.stderr)
        sys.exit(1)

    # --- Generate UUIDs ---
    uuid_cfg = new_uuid()
    uuid_lang = new_uuid()
    co = [new_uuid() for _ in range(7)]

    # --- Mobile functionalities ---
    mobile_funcs = [
        ("Biometrics","true"), ("Location","false"), ("BackgroundLocation","false"),
        ("BluetoothPrinters","false"), ("WiFiPrinters","false"), ("Contacts","false"),
        ("Calendars","false"), ("PushNotifications","false"), ("LocalNotifications","false"),
        ("InAppPurchases","false"), ("PersonalComputerFileExchange","false"), ("Ads","false"),
        ("NumberDialing","false"), ("CallProcessing","false"), ("CallLog","false"),
        ("AutoSendSMS","false"), ("ReceiveSMS","false"), ("SMSLog","false"),
        ("Camera","false"), ("Microphone","false"), ("MusicLibrary","false"),
        ("PictureAndVideoLibraries","false"), ("AudioPlaybackAndVibration","false"),
        ("BackgroundAudioPlaybackAndVibration","false"), ("InstallPackages","false"),
        ("OSBackup","true"), ("ApplicationUsageStatistics","false"),
        ("BarcodeScanning","false"), ("BackgroundAudioRecording","false"),
        ("AllFilesAccess","false"),
    ]
    # Mobile functionalities are added in format steps, at the end of the list, by the
    # empty-IB dumps of the platforms themselves: 2.13 (8.3.20) — 30, 2.16 (8.3.23) — 33,
    # 2.17 (8.3.24) — 37, 2.18-2.21 — 38. The gate is needed both ways: a tag the platform
    # does not know breaks the load with an XDTO error, and a missing known tag makes the
    # platform fill in false and write it back on export (a round-trip diff).
    if is_216:
        mobile_funcs += [("Videoconferences","false"), ("NFC","false"), ("DocumentScanning","false")]
    if is_217:
        mobile_funcs += [("SpeechToText","false"), ("Geofences","false"),
                         ("IncomingShareRequests","false"), ("AllIncomingShareRequestsTypesProcessing","false")]
    if is_218:
        mobile_funcs += [("TextToSpeech","false")]

    mobile_xml = ""
    for func_name, func_use in mobile_funcs:
        mobile_xml += f"\r\n\t\t\t\t<app:functionality>\r\n\t\t\t\t\t<app:functionality>{func_name}</app:functionality>\r\n\t\t\t\t\t<app:use>{func_use}</app:use>\r\n\t\t\t\t</app:functionality>"

    # --- Synonym XML ---
    synonym_xml = ""
    if synonym:
        synonym_xml = f"\r\n\t\t\t\t<v8:item>\r\n\t\t\t\t\t<v8:lang>ru</v8:lang>\r\n\t\t\t\t\t<v8:content>{esc_xml_text(synonym)}</v8:content>\r\n\t\t\t\t</v8:item>\r\n\t\t\t"

    # The whole element, not only the value: with an empty value Configurator writes
    # <Vendor/>, not <Vendor></Vendor>.
    vendor_el = f"<Vendor>{esc_xml_text(vendor)}</Vendor>" if vendor else "<Vendor/>"
    version_el = f"<Version>{esc_xml_text(version)}</Version>" if version else "<Version/>"

    # --- Properties and namespace of format 2.21 (platform 8.5) ---
    # Values and POSITIONS taken from an 8.5.1 dump: the same sources exported from
    # 8.3.27 and 8.5.1 differ by exactly this. Order matters — the insertions go to
    # their own place, not to the end.
    nl = "\r\n"
    pal_ns = ""
    f221_aux_forms = ""; f221_window_variant = ""; f221_open_variant = ""
    f221_captions = ""; f221_migration = ""
    # Configuration properties absent from the older formats (empty-IB dumps of 8.3.20 and
    # 8.3.23: an unknown property is dropped by the platform with "Неверное свойство
    # объекта метаданных" in the load log). DefaultReportAppearanceTemplate and
    # DatabaseTablespacesUseMode exist in 2.16, absent in 2.13;
    # AllowedIncomingShareRequestTypes — from 2.17.
    gate_report_appearance = (nl + "\t\t\t<DefaultReportAppearanceTemplate/>") if is_216 else ""
    gate_tablespaces = (nl + "\t\t\t<DatabaseTablespacesUseMode>DontUse</DatabaseTablespacesUseMode>") if is_216 else ""
    gate_share_types = (nl + "\t\t\t<AllowedIncomingShareRequestTypes/>") if is_217 else ""
    if is_221:
        pal_ns = ' xmlns:pal="http://v8.1c.ru/8.1/data/ui/colors/palette"'
        f221_aux_forms = nl + nl.join("\t\t\t" + tag for tag in (
            "<AuxiliaryReportForm/>", "<AuxiliaryReportVariantForm/>",
            "<AuxiliaryReportSettingsForm/>", "<AuxiliaryDynamicListSettingsForm/>",
            "<AuxiliaryDataHistoryChangeHistoryForm/>", "<AuxiliaryDataHistoryVersionDataForm/>",
            "<AuxiliaryDataHistoryVersionDifferencesForm/>",
            "<AuxiliaryCollaborationSystemUsersChoiceForm/>",
        ))
        f221_window_variant = (
            nl + "\t\t\t<MainClientApplicationWindowInterfaceVariant>NavigationLeft"
                 "</MainClientApplicationWindowInterfaceVariant>"
            + nl + "\t\t\t<ClientApplicationTheme>Auto</ClientApplicationTheme>")
        f221_open_variant = nl + "\t\t\t<ClientApplicationWindowsOpenVariant>OpenDataInDialogs</ClientApplicationWindowsOpenVariant>"
        f221_captions = nl + "\t\t\t<Caption/>" + nl + "\t\t\t<ShortCaption/>"
        f221_migration = nl + "\t\t\t<Version85InterfaceMigrationMode>DontUse</Version85InterfaceMigrationMode>"

    class_ids = [
        "9cd510cd-abfc-11d4-9434-004095e12fc7",
        "9fcd25a0-4822-11d4-9414-008048da11f9",
        "e3687481-0a87-462c-a166-9f34594f9bba",
        "9de14907-ec23-4a07-96f0-85521cb6b53b",
        "51f2d5d8-ea4d-4064-8892-82951750031e",
        "e68182ea-4237-4383-967f-90c1e3370bc7",
        "fb282519-d103-4dd3-bc12-cb271d631dfc",
    ]

    contained_objects = ""
    for i in range(7):
        contained_objects += f"""\t\t\t<xr:ContainedObject>
\t\t\t\t<xr:ClassId>{class_ids[i]}</xr:ClassId>
\t\t\t\t<xr:ObjectId>{co[i]}</xr:ObjectId>
\t\t\t</xr:ContainedObject>\n"""

    cfg_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" xmlns:app="http://v8.1c.ru/8.2/managed-application/core" xmlns:cfg="http://v8.1c.ru/8.1/data/enterprise/current-config" xmlns:cmi="http://v8.1c.ru/8.2/managed-application/cmi" xmlns:ent="http://v8.1c.ru/8.1/data/enterprise" xmlns:lf="http://v8.1c.ru/8.2/managed-application/logform"{pal_ns} xmlns:style="http://v8.1c.ru/8.1/data/ui/style" xmlns:sys="http://v8.1c.ru/8.1/data/ui/fonts/system" xmlns:v8="http://v8.1c.ru/8.1/data/core" xmlns:v8ui="http://v8.1c.ru/8.1/data/ui" xmlns:web="http://v8.1c.ru/8.1/data/ui/colors/web" xmlns:win="http://v8.1c.ru/8.1/data/ui/colors/windows" xmlns:xen="http://v8.1c.ru/8.3/xcf/enums" xmlns:xpr="http://v8.1c.ru/8.3/xcf/predef" xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="{fmt_ver}">
\t<Configuration uuid="{uuid_cfg}">
\t\t<InternalInfo>
{contained_objects}\t\t</InternalInfo>
\t\t<Properties>
\t\t\t<Name>{esc_xml_text(name)}</Name>
\t\t\t<Synonym>{synonym_xml}</Synonym>
\t\t\t<Comment/>
\t\t\t<NamePrefix/>
\t\t\t<ConfigurationExtensionCompatibilityMode>{compat}</ConfigurationExtensionCompatibilityMode>
\t\t\t<DefaultRunMode>ManagedApplication</DefaultRunMode>
\t\t\t<UsePurposes>
\t\t\t\t<v8:Value xsi:type="app:ApplicationUsePurpose">PlatformApplication</v8:Value>
\t\t\t</UsePurposes>
\t\t\t<ScriptVariant>Russian</ScriptVariant>
\t\t\t<DefaultRoles/>
\t\t\t{vendor_el}
\t\t\t{version_el}
\t\t\t<UpdateCatalogAddress/>
\t\t\t<IncludeHelpInContents>false</IncludeHelpInContents>
\t\t\t<UseManagedFormInOrdinaryApplication>false</UseManagedFormInOrdinaryApplication>
\t\t\t<UseOrdinaryFormInManagedApplication>false</UseOrdinaryFormInManagedApplication>
\t\t\t<AdditionalFullTextSearchDictionaries/>
\t\t\t<CommonSettingsStorage/>
\t\t\t<ReportsUserSettingsStorage/>
\t\t\t<ReportsVariantsStorage/>
\t\t\t<FormDataSettingsStorage/>
\t\t\t<DynamicListsUserSettingsStorage/>
\t\t\t<URLExternalDataStorage/>
\t\t\t<Content/>
\t\t\t<DefaultReportForm/>
\t\t\t<DefaultReportVariantForm/>
\t\t\t<DefaultReportSettingsForm/>{gate_report_appearance}
\t\t\t<DefaultDynamicListSettingsForm/>
\t\t\t<DefaultSearchForm/>
\t\t\t<DefaultDataHistoryChangeHistoryForm/>
\t\t\t<DefaultDataHistoryVersionDataForm/>
\t\t\t<DefaultDataHistoryVersionDifferencesForm/>
\t\t\t<DefaultCollaborationSystemUsersChoiceForm/>{f221_aux_forms}
\t\t\t<RequiredMobileApplicationPermissions/>
\t\t\t<UsedMobileApplicationFunctionalities>{mobile_xml}
\t\t\t</UsedMobileApplicationFunctionalities>
\t\t\t<StandaloneConfigurationRestrictionRoles/>
\t\t\t<MobileApplicationURLs/>{gate_share_types}{f221_window_variant}
\t\t\t<MainClientApplicationWindowMode>Normal</MainClientApplicationWindowMode>{f221_open_variant}
\t\t\t<DefaultInterface/>{f221_captions}
\t\t\t<DefaultStyle/>
\t\t\t<DefaultLanguage>Language.Русский</DefaultLanguage>
\t\t\t<BriefInformation/>
\t\t\t<DetailedInformation/>
\t\t\t<Copyright/>
\t\t\t<VendorInformationAddress/>
\t\t\t<ConfigurationInformationAddress/>
\t\t\t<DataLockControlMode>Managed</DataLockControlMode>
\t\t\t<ObjectAutonumerationMode>NotAutoFree</ObjectAutonumerationMode>
\t\t\t<ModalityUseMode>DontUse</ModalityUseMode>
\t\t\t<SynchronousPlatformExtensionAndAddInCallUseMode>DontUse</SynchronousPlatformExtensionAndAddInCallUseMode>
\t\t\t<InterfaceCompatibilityMode>TaxiEnableVersion8_2</InterfaceCompatibilityMode>{f221_migration}{gate_tablespaces}
\t\t\t<CompatibilityMode>{compat}</CompatibilityMode>
\t\t\t<DefaultConstantsForm/>
\t\t</Properties>
\t\t<ChildObjects>
\t\t\t<Language>Русский</Language>
\t\t</ChildObjects>
\t</Configuration>
</MetaDataObject>'''

    # --- Languages/Русский.xml ---
    lang_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" xmlns:app="http://v8.1c.ru/8.2/managed-application/core" xmlns:cfg="http://v8.1c.ru/8.1/data/enterprise/current-config" xmlns:cmi="http://v8.1c.ru/8.2/managed-application/cmi" xmlns:ent="http://v8.1c.ru/8.1/data/enterprise" xmlns:lf="http://v8.1c.ru/8.2/managed-application/logform"{pal_ns} xmlns:style="http://v8.1c.ru/8.1/data/ui/style" xmlns:sys="http://v8.1c.ru/8.1/data/ui/fonts/system" xmlns:v8="http://v8.1c.ru/8.1/data/core" xmlns:v8ui="http://v8.1c.ru/8.1/data/ui" xmlns:web="http://v8.1c.ru/8.1/data/ui/colors/web" xmlns:win="http://v8.1c.ru/8.1/data/ui/colors/windows" xmlns:xen="http://v8.1c.ru/8.3/xcf/enums" xmlns:xpr="http://v8.1c.ru/8.3/xcf/predef" xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="{fmt_ver}">
\t<Language uuid="{uuid_lang}">
\t\t<Properties>
\t\t\t<Name>Русский</Name>
\t\t\t<Synonym>
\t\t\t\t<v8:item>
\t\t\t\t\t<v8:lang>ru</v8:lang>
\t\t\t\t\t<v8:content>Русский</v8:content>
\t\t\t\t</v8:item>
\t\t\t</Synonym>
\t\t\t<Comment/>
\t\t\t<LanguageCode>ru</LanguageCode>
\t\t</Properties>
\t</Language>
</MetaDataObject>'''

    # --- Ext/ClientApplicationInterface.xml (default ERP-style panel layout) ---
    # Open panel on top, Sections panel on left; Functions/Favorites/History declared
    # via panelDef but not placed by default. Without this file the web client renders
    # section icons without labels (icon-only mode).
    open_panel_inst = new_uuid()
    sections_panel_inst = new_uuid()
    cai_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<ClientApplicationInterface xmlns="http://v8.1c.ru/8.2/managed-application/core" xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:type="InterfaceLayouter">
\t<top>
\t\t<panel id="{open_panel_inst}">
\t\t\t<uuid>cbab57f2-a0f3-4f0a-89ea-4cb19570ab75</uuid>
\t\t</panel>
\t</top>
\t<left>
\t\t<panel id="{sections_panel_inst}">
\t\t\t<uuid>b553047f-c9aa-4157-978d-448ecad24248</uuid>
\t\t</panel>
\t</left>
\t<panelDef id="b553047f-c9aa-4157-978d-448ecad24248"/>
\t<panelDef id="13322b22-3960-4d68-93a6-fe2dd7f28ca3"/>
\t<panelDef id="c933ac92-92cd-459d-81cc-e0c8a83ced99"/>
\t<panelDef id="cbab57f2-a0f3-4f0a-89ea-4cb19570ab75"/>
\t<panelDef id="b2735bd3-d822-4430-ba59-c9e869693b24"/>
</ClientApplicationInterface>'''

    # --- Create directories ---
    os.makedirs(output_dir, exist_ok=True)
    lang_dir = os.path.join(output_dir, "Languages")
    os.makedirs(lang_dir, exist_ok=True)
    ext_dir = os.path.join(output_dir, "Ext")
    os.makedirs(ext_dir, exist_ok=True)

    # --- Write files ---
    write_utf8_bom(cfg_file, cfg_xml)
    lang_file = os.path.join(lang_dir, "Русский.xml")
    write_utf8_bom(lang_file, lang_xml)
    cai_file = os.path.join(ext_dir, "ClientApplicationInterface.xml")
    write_utf8_bom(cai_file, cai_xml)

    print(f"[OK] Создана конфигурация: {name}")
    print(f"     Каталог:            {output_dir}")
    print(f"     Configuration.xml:  {cfg_file}")
    print(f"     Languages:          {lang_file}")
    print(f"     Ext/CAI:            {cai_file}")

if __name__ == '__main__':
    main()
