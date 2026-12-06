#!/usr/bin/env python3
# add-template v1.30 — Add template to 1C object
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Synced with add-template.ps1 v1.30 (upstream 4a8f523): -Lang and a page-per-language HTML
#        template (descriptor Ext/Template.xml + Ext/Template/<lang>.html, never overwriting
#        an existing page), language-code validation before any write, the format version
#        taken from the object's own descriptor (an external processor/report has no
#        Configuration.xml above it), the xmlns:pal namespace of format 2.21, the canonical
#        position of <Template> inside the owner's <ChildObjects> (owner-specific child
#        order), and the dump canon on write (CRLF, no final newline; the HTML page stays LF).
# Local: keeps the target file's line endings and adds no "&#13;" when it rewrites
#        an existing XML file (tools/_shared/xml_eol.py).
#        -ObjectName also takes the object's XML path, like add-template.ps1.

import argparse
import os
import re
import shutil
import sys
import uuid

from lxml import etree

NSMAP = {"md": "http://v8.1c.ru/8.3/MDClasses"}
MD_NS = "http://v8.1c.ru/8.3/MDClasses"


# ============================================================
# Support guard (Ext/ParentConfigurations.bin) — see docs/support-manage.md
# Shared implementation: tools/_shared/support_guard.py (Python counterpart of the
# guard built into the PowerShell scripts — same .dev_env SUPPORT_GUARD key,
# .v8-project.json is documentation-only for this guard, see docs/db-manage.md).
# ============================================================
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "_shared"))
import support_guard  # noqa: E402
import xml_eol  # noqa: E402

TYPE_MAP = {
    # HTML keeps the descriptor in Template.xml; the page lives in Template/<lang>.html.
    "HTML": {"TemplateType": "HTMLDocument", "Ext": ".xml"},
    "Text": {"TemplateType": "TextDocument", "Ext": ".txt"},
    "SpreadsheetDocument": {"TemplateType": "SpreadsheetDocument", "Ext": ".xml"},
    "BinaryData": {"TemplateType": "BinaryData", "Ext": ".bin"},
    "DataCompositionSchema": {"TemplateType": "DataCompositionSchema", "Ext": ".xml"},
}

HTML_SKELETON = (
    '<!DOCTYPE html PUBLIC "-//W3C//DTD HTML 4.0 Transitional//EN"><html><head>'
    '<meta http-equiv="Content-Type" content="text/html; charset=utf-8"></meta></head><body>\n'
    '</body></html>'
)

# <ChildObjects> group order of the owner type (xs:sequence <Kind>ChildObjects from the
# MDClasses XSD, checked against a platform dump). A single order does not exist: for a
# Document, Form stands before TabularSection.
OBJECT_CHILD_ORDER = {
    "Catalog": ["Attribute", "TabularSection", "Form", "Template", "Command"],
    "Document": ["Attribute", "Form", "TabularSection", "Template", "Command"],
    "ExchangePlan": ["Attribute", "TabularSection", "Form", "Template", "Command"],
    "ChartOfCharacteristicTypes": ["Attribute", "TabularSection", "Form", "Template", "Command"],
    "ChartOfAccounts": ["Attribute", "TabularSection", "AccountingFlag",
                        "ExtDimensionAccountingFlag", "Form", "Template", "Command"],
    "ChartOfCalculationTypes": ["Attribute", "TabularSection", "Form", "Template", "Command"],
    "BusinessProcess": ["Attribute", "TabularSection", "Form", "Template", "Command"],
    "Task": ["Attribute", "TabularSection", "Form", "Template", "AddressingAttribute", "Command"],
    "DataProcessor": ["Attribute", "TabularSection", "Form", "Template", "Command"],
    "Report": ["Attribute", "TabularSection", "Form", "Template", "Command"],
    "ExternalDataProcessor": ["Attribute", "TabularSection", "Form", "Template"],
    "ExternalReport": ["Attribute", "TabularSection", "Form", "Template"],
    "Enum": ["EnumValue", "Form", "Template", "Command"],
    "InformationRegister": ["Resource", "Attribute", "Dimension", "Form", "Template", "Command"],
    "AccumulationRegister": ["Resource", "Attribute", "Dimension", "Form", "Template", "Command"],
    "AccountingRegister": ["Dimension", "Resource", "Attribute", "Form", "Template", "Command"],
    "CalculationRegister": ["Resource", "Attribute", "Dimension", "Recalculation",
                            "Form", "Template", "Command"],
    "DocumentJournal": ["Column", "Form", "Template", "Command"],
    "Table": ["Field", "Form", "Command", "Template"],
    "ExternalDataSource": ["Table", "Cube", "Function"],
    "Cube": ["DimensionTable", "Dimension", "Resource", "Form", "Command", "Template"],
    "DimensionTable": ["Field", "Form", "Command", "Template"],
    "FilterCriterion": ["Form", "Command"],
    "SettingsStorage": ["Form", "Template"],
    "TabularSection": ["Attribute"],
}

XMLNS_BASE = (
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

PALETTE_NS = ' xmlns:pal="http://v8.1c.ru/8.1/data/ui/colors/palette"'


# Local hardening: a template name is a metadata name AND a file/directory name. The .ps1
# interpolates it as is, so a traversal/absolute value would write outside the object; the
# port refuses anything but one 1C identifier (Cyrillic valid) and keeps every derived path
# inside the object's Templates directory after symlink resolution.
WINDOWS_DEVICE_NAMES = re.compile(r'(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$')


def ensure_metadata_identifier(value, what):
    """Local hardening: the value becomes a file and directory name, so only a single path
    component is accepted. Whether it is a well-formed 1C name stays the validator's call."""
    text = str(value)
    unsafe = (not text or text in (".", "..") or "/" in text or "\\" in text
              or "\x00" in text or os.path.isabs(text) or WINDOWS_DEVICE_NAMES.match(text))
    if unsafe:
        print(f"[ERROR] {what} '{text}' is not a safe file name: expected a single path "
              f"component (no path separators, '..' or drive prefix)", file=sys.stderr)
        sys.exit(1)
    return text


def assert_confined(path, root, what):
    """Local hardening: the derived path must stay inside *root* after symlink resolution."""
    path_real = os.path.realpath(os.path.abspath(path))
    root_real = os.path.realpath(os.path.abspath(root))
    try:
        inside = os.path.commonpath([path_real, root_real]) == root_real
    except ValueError:
        inside = False
    if not inside:
        print(f"[ERROR] {what} '{path}' resolves outside '{root}' — refusing to write there.",
              file=sys.stderr)
        sys.exit(1)


def esc_xml_text(value):
    """Element text escape (Local hardening): & < > only; quotes stay raw."""
    return str(value).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def parse_generated_xml(text, what):
    """Local hardening: the generated XML is parsed in memory before ANY write, so an
    unescaped name cannot produce a half-written, unloadable metadata file."""
    try:
        etree.fromstring(text.encode("utf-8"))
    except etree.XMLSyntaxError as exc:
        print(f"[ERROR] {what} generated invalid XML: {exc}", file=sys.stderr)
        sys.exit(1)


def format_rank(ver):
    """"2.20" -> 220; 0 means malformed."""
    match = re.match(r'^(\d+)\.(\d+)$', ver or '')
    if not match:
        return 0
    return int(match.group(1)) * 100 + int(match.group(2))


def xmlns_declarations(format_version):
    """2.21 inserts xmlns:pal after lf, before style (declarations stay alphabetical)."""
    if format_rank(format_version) >= 221:
        return XMLNS_BASE.replace(' xmlns:style=', PALETTE_NS + ' xmlns:style=')
    return XMLNS_BASE


def save_xml_with_bom(tree, path):
    """Save XML tree with UTF-8 BOM, the file's EOL style and its final-newline state."""
    with open(path, "rb") as handle:
        raw = handle.read()
    eol = "\r\n" if b"\r\n" in raw else "\n"
    final_newline = raw.endswith(b"\n")
    xml_eol.normalise_layout(tree)
    xml_bytes = etree.tostring(tree, xml_declaration=True, encoding="UTF-8")
    xml_bytes = xml_bytes.replace(b"<?xml version='1.0' encoding='UTF-8'?>", b'<?xml version="1.0" encoding="utf-8"?>')
    xml_bytes = xml_eol.apply(xml_bytes, eol)
    if final_newline:
        xml_bytes += eol.encode("ascii")
    with open(path, "wb") as f:
        f.write(b"\xef\xbb\xbf")
        f.write(xml_bytes)


def write_text_with_bom(path, text):
    """LF text with UTF-8 BOM, no EOL translation (the HTML page stays LF)."""
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        f.write(text)


def write_xml_file(path, text):
    """XML in the dump canon: CRLF separators, no final newline."""
    text = text.replace("\r\n", "\n").replace("\n", "\r\n").rstrip("\r\n")
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        f.write(text)


def test_lang_code(code):
    """ru, en, ... — letters, digits, dash, underscore; Windows device names are refused."""
    if not re.fullmatch(r'[A-Za-z0-9_-]+', code or ''):
        return False
    if re.fullmatch(r'(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])', code or ''):
        return False
    return True


def detect_format_version(d):
    while d:
        # An autonomous external processor/report root carries its own version stamp.
        ext_path = d + ".xml"
        if os.path.isfile(ext_path):
            with open(ext_path, "r", encoding="utf-8-sig", errors="replace") as f:
                ext_head = f.read(2000)
            ext_version = re.search(r'<MetaDataObject[^>]+version="(\d+\.\d+)"', ext_head)
            if re.search(r'<(ExternalDataProcessor|ExternalReport)[ >]', ext_head) and ext_version:
                return ext_version.group(1)
        cfg_path = os.path.join(d, "Configuration.xml")
        if os.path.isfile(cfg_path):
            with open(cfg_path, "r", encoding="utf-8-sig", errors="replace") as f:
                head = f.read(2000)
            match = re.search(r'<MetaDataObject[^>]+version="(\d+\.\d+)"', head)
            if match:
                return match.group(1)
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return "2.17"


def object_format_version(root_xml_path, src_dir):
    """The object's own descriptor carries the version always; a fallback walk-up is only
    for a descriptor without the stamp."""
    with open(root_xml_path, "r", encoding="utf-8-sig", errors="replace") as f:
        head = f.read(2000)
    match = re.search(r'<MetaDataObject[^>]+version="(\d+\.\d+)"', head)
    if match:
        return match.group(1)
    return detect_format_version(os.path.abspath(src_dir))


def find_child_anchor(container, tag, obj_type):
    """The <ChildObjects> element the new <tag> goes before; None means append.

    Right after the last element of its own tag, otherwise before the first element of a
    group that comes later in the owner type's canonical order. An unknown type or tag
    gives None, as before.
    """
    children = [c for c in container if isinstance(c.tag, str)]
    last_idx = -1
    for index, child in enumerate(children):
        if etree.QName(child).localname == tag:
            last_idx = index
    if last_idx >= 0:
        if last_idx + 1 < len(children):
            return children[last_idx + 1]
        return None
    order = OBJECT_CHILD_ORDER.get(obj_type)
    if not order or tag not in order:
        return None
    later = set(order[order.index(tag) + 1:])
    for child in children:
        if etree.QName(child).localname in later:
            return child
    return None


def read_descriptor_type(path):
    with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
        text = f.read()
    match = re.search(r'<TemplateType>([^<]+)</TemplateType>', text)
    return match.group(1) if match else None


def add_html_language(template_ext_dir, template_name, lang, format_version):
    """Add a page on another language to an existing HTML template.

    Template metadata and ChildObjects are not touched: both are already in place and a
    rewrite would change the UUID. The language is not checked against Languages/ — the
    platform accepts and returns it (measured on 8.3.27).
    """
    desc_path = os.path.join(template_ext_dir, "Template.xml")
    page_dir = os.path.join(template_ext_dir, "Template")
    legacy_page_path = os.path.join(template_ext_dir, "Template.html")
    desc_version = format_version
    legacy_pending = False
    page_path = os.path.join(page_dir, lang + ".html")

    # Parse the whole current state first and write only at the very end: a refusal halfway
    # would leave the template split (page present, descriptor absent), which the platform
    # silently ignores again.
    langs = []
    if os.path.isfile(desc_path):
        with open(desc_path, "r", encoding="utf-8-sig", errors="replace") as f:
            desc_text = f.read()
        version_match = re.search(r'<Help[^>]+version="(\d+\.\d+)"', desc_text)
        if version_match:
            desc_version = version_match.group(1)
        langs = re.findall(r'<Page>([^<]+)</Page>', desc_text)
        if os.path.isfile(legacy_page_path):
            print("[WARN] Рядом лежит старый Ext/Template.html — платформа его игнорирует.")
            print("       Перенесите нужное в Template/<язык>.html и удалите его.")
    elif os.path.isfile(legacy_page_path):
        # Pre-v1.24 layout: a single Ext/Template.html the platform silently ignores. Only a
        # skill version without -Lang could create it, so it is the default-language page.
        if os.path.isfile(os.path.join(page_dir, "ru.html")):
            print("Макет разобран: есть и старый Ext/Template.html, и Template/ru.html — что "
                  "из них актуально, решать не навыку.\nОставьте один файл и повторите.",
                  file=sys.stderr)
            sys.exit(1)
        legacy_pending = True
        langs = ["ru"]

    # The page file is NEVER overwritten: it may hold the template text. The error is only
    # when there is nothing to add: the language is in the descriptor AND the page is on disk.
    if lang in langs and os.path.isfile(page_path) and not legacy_pending:
        print(f"Страница макета на языке '{lang}' уже существует: {page_path}", file=sys.stderr)
        sys.exit(1)

    # Page order is by language code (ERP dumps keep it so in all 54 bilingual templates);
    # an ordinal comparison, not a cultural one, so the ports cannot diverge.
    if lang not in langs:
        langs = langs + [lang]
    langs = sorted(langs)

    pages_xml = "\n".join(f"\t<Page>{item}</Page>" for item in langs)
    desc_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Help xmlns="http://v8.1c.ru/8.3/xcf/extrnprops" '
        'xmlns:xs="http://www.w3.org/2001/XMLSchema" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        f'version="{desc_version}">\n'
        f'{pages_xml}\n'
        '</Help>'
    )

    # --- write ---
    os.makedirs(page_dir, exist_ok=True)
    if legacy_pending:
        shutil.move(legacy_page_path, os.path.join(page_dir, "ru.html"))
        print("[WARN] Макет был в старой раскладке (Ext/Template.html) — платформа её игнорирует.")
        print("       Страница считана как ru и перенесена в Template/ru.html.")
    write_xml_file(desc_path, desc_xml)
    if os.path.isfile(page_path):
        if not legacy_pending:
            print(f"[WARN] Страница {lang}.html уже лежала на диске — содержимое сохранено, "
                  f"дописан только <Page>.")
    else:
        write_text_with_bom(page_path, HTML_SKELETON)

    print(f"[OK] Добавлена страница макета: {template_name} ({lang})")
    print(f"     Содержимое: {page_path}")
    print(f"     Дескриптор: {desc_path}")
    sys.exit(0)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Add template to 1C object", allow_abbrev=False)
    parser.add_argument("-ObjectName", "-ProcessorName", required=True)
    parser.add_argument("-TemplateName", required=True)
    parser.add_argument("-TemplateType", required=True,
                        choices=["HTML", "Text", "SpreadsheetDocument", "BinaryData", "DataCompositionSchema"])
    parser.add_argument("-Synonym", default=None)
    parser.add_argument("-Lang", default="ru")
    parser.add_argument("-SrcDir", default="src")
    parser.add_argument("-SetMainSKD", action="store_true")
    args = parser.parse_args()

    object_name = args.ObjectName
    template_name = args.TemplateName
    template_type = args.TemplateType
    synonym = args.Synonym if args.Synonym is not None else template_name
    lang = args.Lang
    src_dir = args.SrcDir
    set_main_skd = args.SetMainSKD

    tmpl = TYPE_MAP[template_type]
    template_name = ensure_metadata_identifier(template_name, "Template name")

    # --- Checks ---

    object_type_folders = [
        "Reports", "DataProcessors", "Documents", "Catalogs",
        "InformationRegisters", "AccumulationRegisters",
        "ChartsOfCharacteristicTypes", "ChartsOfAccounts", "ChartsOfCalculationTypes",
        "BusinessProcesses", "Tasks", "ExchangePlans",
    ]

    # Local: like add-template.ps1, -ObjectName may be the object's XML path
    # (absolute, or relative to the working directory or to -SrcDir); the
    # template then goes beside the resolved object. A bare name still goes
    # through the SrcDir lookup below.
    if object_name.lower().endswith(".xml"):
        root_xml_path = object_name
        if not os.path.isabs(root_xml_path) and not os.path.isfile(root_xml_path):
            root_xml_path = os.path.join(src_dir, object_name)
        if not os.path.isfile(root_xml_path):
            print(f"Корневой файл объекта не найден: {root_xml_path}", file=sys.stderr)
            sys.exit(1)
        root_xml_path = os.path.abspath(root_xml_path)
        src_dir = os.path.dirname(root_xml_path)
        object_name = os.path.splitext(os.path.basename(root_xml_path))[0]
    else:
        root_xml_path = os.path.join(src_dir, f"{object_name}.xml")
    if not os.path.exists(root_xml_path):
        candidates = []
        for folder in object_type_folders:
            probe = os.path.join(src_dir, folder, f"{object_name}.xml")
            if os.path.exists(probe):
                candidates.append(os.path.join(src_dir, folder))
        if len(candidates) == 1:
            src_dir = candidates[0]
            root_xml_path = os.path.join(src_dir, f"{object_name}.xml")
            print(f"[INFO] SrcDir расширен до: {src_dir}")
        elif len(candidates) > 1:
            print(f"Объект '{object_name}' найден в нескольких подпапках: {', '.join(candidates)}", file=sys.stderr)
            print(f"Укажи SrcDir явно", file=sys.stderr)
            sys.exit(1)
        else:
            print(f"Корневой файл объекта не найден: {root_xml_path}", file=sys.stderr)
            print(f"Ожидается: <SrcDir>/<ObjectName>.xml", file=sys.stderr)
            print(f"Подсказка: SrcDir должен указывать на папку типа объектов (например Reports), а не на корень конфигурации", file=sys.stderr)
            sys.exit(1)

    format_version = object_format_version(root_xml_path, src_dir)

    processor_dir = os.path.join(src_dir, object_name)
    # Local hardening: -ObjectName is relative to SrcDir; a traversing value must not reach
    # outside it (an explicit .xml path above already replaced src_dir with its directory).
    assert_confined(processor_dir, src_dir, "Object directory")
    templates_dir = os.path.join(processor_dir, "Templates")
    template_meta_path = os.path.join(templates_dir, f"{template_name}.xml")

    # The language code goes into the XML text and into the page file name, so it is checked
    # before the write: an empty value would give a '.html' file and an empty <Page>, a path
    # separator would write outside the page directory, and a reserved Windows device name
    # would target the device itself.
    if not test_lang_code(lang):
        print(f"Недопустимый код языка: '{lang}'\nОжидается код вида ru, en (буквы, цифры, "
              f"дефис, подчёркивание; имена устройств Windows недопустимы)", file=sys.stderr)
        sys.exit(1)

    # An existing HTML template is not always a reason to refuse: the platform keeps several
    # languages in one template (<Page> each, pages beside), and a repeated call with another
    # -Lang adds a page. For the other types the previous refusal stands.
    add_lang_mode = False
    if os.path.exists(template_meta_path):
        existing_type = read_descriptor_type(template_meta_path)
        if template_type == "HTML" and existing_type == "HTMLDocument":
            add_lang_mode = True
        elif template_type == "HTML":
            print(f"Макет уже существует: {template_meta_path}\nЕго тип — {existing_type}, "
                  f"страницу на языке можно добавить только к HTML-макету", file=sys.stderr)
            sys.exit(1)
        else:
            print(f"Макет уже существует: {template_meta_path}", file=sys.stderr)
            sys.exit(1)

    support_guard.assert_edit_allowed(root_xml_path, "editable")

    # Local hardening: a symlinked Templates/<Name>/Ext must not redirect the write outside
    # the object (add-language writes the descriptor and the page there).
    assert_confined(templates_dir, processor_dir, "Templates directory")
    assert_confined(os.path.join(templates_dir, template_name, "Ext"), templates_dir,
                    "Template content directory")

    if add_lang_mode:
        add_html_language(os.path.join(templates_dir, template_name, "Ext"),
                          template_name, lang, format_version)

    # --- 3. Parse the owner and check the registration point BEFORE any write ---
    # Local hardening: the .ps1 creates the template directories and only then parses the
    # root, so a broken root (or a missing <ChildObjects>) left an orphan Templates tree.
    root_xml_full = os.path.abspath(root_xml_path)
    parser_xml = etree.XMLParser(remove_blank_text=False)
    tree = etree.parse(root_xml_full, parser_xml)
    root = tree.getroot()
    if root.find(".//md:ChildObjects", NSMAP) is None:
        print(f"Не найден элемент ChildObjects в {root_xml_path}", file=sys.stderr)
        sys.exit(1)

    # --- Build the metadata in memory and validate it before the first write ---
    template_ext_dir = os.path.join(templates_dir, template_name, "Ext")
    assert_confined(template_meta_path, templates_dir, "Template metadata path")
    assert_confined(template_ext_dir, templates_dir, "Template content directory")

    template_uuid = str(uuid.uuid4())

    template_meta_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<MetaDataObject {xmlns_declarations(format_version)} version="{format_version}">\n'
        f'\t<Template uuid="{template_uuid}">\n'
        '\t\t<Properties>\n'
        f'\t\t\t<Name>{esc_xml_text(template_name)}</Name>\n'
        '\t\t\t<Synonym>\n'
        '\t\t\t\t<v8:item>\n'
        '\t\t\t\t\t<v8:lang>ru</v8:lang>\n'
        f'\t\t\t\t\t<v8:content>{esc_xml_text(synonym)}</v8:content>\n'
        '\t\t\t\t</v8:item>\n'
        '\t\t\t</Synonym>\n'
        '\t\t\t<Comment/>\n'
        f'\t\t\t<TemplateType>{tmpl["TemplateType"]}</TemplateType>\n'
        '\t\t</Properties>\n'
        '\t</Template>\n'
        '</MetaDataObject>'
    )
    parse_generated_xml(template_meta_xml, "Template metadata")

    # --- 2. Template content (built and checked in memory as well) ---

    template_file_path = os.path.join(template_ext_dir, f"Template{tmpl['Ext']}")
    # Where the template body goes: the same path for every type except HTML, where the body
    # is a separate page and Template.xml is only the descriptor.
    template_body_path = template_file_path
    body_xml = None
    body_text = None
    page_dir = None

    if template_type == "HTML":
        # The platform keeps an HTML template in pairs, like help: the descriptor
        # Ext/Template.xml with the page list and the page Ext/Template/<lang>.html (images
        # in _files/ beside it). A single Ext/Template.html is silently ignored by the
        # platform: the load succeeds and the template in the base is empty.
        body_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<Help xmlns="http://v8.1c.ru/8.3/xcf/extrnprops" '
            'xmlns:xs="http://www.w3.org/2001/XMLSchema" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
            f'version="{format_version}">\n'
            f'\t<Page>{lang}</Page>\n'
            '</Help>'
        )
        page_dir = os.path.join(template_ext_dir, "Template")
        template_body_path = os.path.join(page_dir, f"{lang}.html")
        body_text = HTML_SKELETON
    elif template_type == "Text":
        body_text = ""
    elif template_type == "SpreadsheetDocument":
        body_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<SpreadsheetDocument xmlns="http://v8.1c.ru/spreadsheet/document"'
            ' xmlns:ss="http://v8.1c.ru/spreadsheet/document"'
            ' xmlns:v8="http://v8.1c.ru/8.1/data/core"'
            ' xmlns:xs="http://www.w3.org/2001/XMLSchema"/>'
        )
    elif template_type == "BinaryData":
        body_text = None
    elif template_type == "DataCompositionSchema":
        body_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<DataCompositionSchema xmlns="http://v8.1c.ru/8.1/data-composition-system/schema"\n'
            '\t\txmlns:dcscom="http://v8.1c.ru/8.1/data-composition-system/common"\n'
            '\t\txmlns:dcscor="http://v8.1c.ru/8.1/data-composition-system/core"\n'
            '\t\txmlns:dcsset="http://v8.1c.ru/8.1/data-composition-system/settings"\n'
            '\t\txmlns:v8="http://v8.1c.ru/8.1/data/core"\n'
            '\t\txmlns:v8ui="http://v8.1c.ru/8.1/data/ui"\n'
            '\t\txmlns:xs="http://www.w3.org/2001/XMLSchema"\n'
            '\t\txmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">\n'
            '\t<dataSource>\n'
            '\t\t<name>ИсточникДанных1</name>\n'
            '\t\t<dataSourceType>Local</dataSourceType>\n'
            '\t</dataSource>\n'
            '</DataCompositionSchema>'
        )

    if body_xml is not None:
        parse_generated_xml(body_xml, "Template content")

    # --- 4. Write: the first filesystem writes of the run ---
    os.makedirs(template_ext_dir, exist_ok=True)
    write_xml_file(template_meta_path, template_meta_xml)
    if template_type == "HTML":
        write_xml_file(template_file_path, body_xml)
        os.makedirs(page_dir, exist_ok=True)
        # The page keeps LF: the platform stores HTML exactly so.
        write_text_with_bom(template_body_path, body_text)
    elif body_xml is not None:
        write_xml_file(template_file_path, body_xml)
    elif template_type == "Text":
        write_text_with_bom(template_file_path, body_text)
    elif template_type == "BinaryData":
        with open(template_file_path, "wb"):
            pass  # empty file

    # --- 5. Modify root XML (already parsed before the writes) ---

    ns = MD_NS
    child_objects = root.find(".//md:ChildObjects", NSMAP)
    if child_objects is None:
        print(f"Не найден элемент ChildObjects в {root_xml_path}", file=sys.stderr)
        sys.exit(1)

    # Add <Template> to the owner's canonical child group position — idempotent: never
    # register the same template twice.
    already_registered = any(
        etree.QName(ch).localname == "Template" and (ch.text or "").strip() == template_name
        for ch in child_objects
    )

    template_elem = etree.Element(f"{{{ns}}}Template")
    template_elem.text = template_name

    if not already_registered:
        owner_type = etree.QName(child_objects.getparent()).localname
        insert_before = find_child_anchor(child_objects, "Template", owner_type)
        if insert_before is not None:
            index = list(child_objects).index(insert_before)
            template_elem.tail = "\n\t\t\t"
            child_objects.insert(index, template_elem)
        elif len([c for c in child_objects if isinstance(c.tag, str)]) == 0 and \
                (child_objects.text is None or child_objects.text.strip() == ""):
            # Empty ChildObjects (self-closing)
            child_objects.text = "\n\t\t\t"
            child_objects.append(template_elem)
            template_elem.tail = "\n\t\t"
        else:
            element_children = [c for c in child_objects if isinstance(c.tag, str)]
            if len(element_children) > 0:
                last_child = element_children[-1]
                old_tail = last_child.tail
                last_child.tail = "\n\t\t\t"
                child_objects.append(template_elem)
                template_elem.tail = old_tail if old_tail else "\n\t\t"
            else:
                child_objects.text = (child_objects.text or "") + "\n\t\t\t"
                child_objects.append(template_elem)
                template_elem.tail = "\n\t\t"

    # --- 4. MainDataCompositionSchema (for ExternalReport / Report) ---

    main_dcs_updated = False
    if template_type == "DataCompositionSchema":
        report_like_types = ["ExternalReport", "Report"]
        object_type_name = None
        object_type_node = None
        for rt in report_like_types:
            node = root.find(f".//md:{rt}", NSMAP)
            if node is not None:
                object_type_node = node
                object_type_name = rt
                break

        if object_type_node is not None:
            main_dcs = root.find(f".//md:{object_type_name}/md:Properties/md:MainDataCompositionSchema", NSMAP)
            if main_dcs is not None:
                is_empty = main_dcs.text is None or main_dcs.text.strip() == ""
                if is_empty or set_main_skd:
                    obj_name_node = root.find(f".//md:{object_type_name}/md:Properties/md:Name", NSMAP)
                    obj_name = obj_name_node.text if obj_name_node is not None else ""
                    main_dcs.text = f"{object_type_name}.{obj_name}.Template.{template_name}"
                    main_dcs_updated = True

    # Save with BOM
    save_xml_with_bom(tree, root_xml_full)

    print(f"[OK] Создан макет: {template_name} ({template_type})")
    print(f"     Метаданные: {template_meta_path}")
    print(f"     Содержимое: {template_body_path}")
    if template_type == "HTML":
        print(f"     Дескриптор: {template_file_path}")
    if already_registered:
        print(f"     Already registered: <Template>{template_name}</Template> in ChildObjects "
              f"(skipped duplicate)")
    if main_dcs_updated:
        print(f"     MainDataCompositionSchema: {main_dcs.text}")


if __name__ == "__main__":
    main()
