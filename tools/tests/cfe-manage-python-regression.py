#!/usr/bin/env python3
"""Focused regression for the cfe-manage Python ports outside cfe-diff.

Covers the parts of the 07bc60b -> 4a8f523 PowerShell delta ported in this
sub-stage:

  - cfe-init v1.13: base DefaultLanguage/LanguageCode/ScriptVariant, format 2.21
    (palette namespace, Caption/ShortCaption), self-closing Vendor/Version/
    DefaultRoles, canonical CRLF + UTF-8 BOM writer, role suffix for an English
    base;
  - cfe-borrow: new-object positioning in ChildObjects — `end` (after the last
    record of the kind, Configurator's way) and `byName` from .dev.env, with the
    upstream .v8-project.json fallback;
  - cfe-validate v1.37: the 46-type list (Bot/PaletteColor/ExternalDataSource)
    and check 17 (format version of a descriptor and its stamped bodies).

No 1C platform, PowerShell, infobase or network is needed.

Usage:  python3 -B cfe-manage-python-regression.py [--keep-work-dir]
"""

import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
SCRIPTS = os.path.join(REPO, "content", "skills", "1c-metadata-manage", "tools",
                       "1c-cfe-manage", "scripts")
CFE_INIT = os.path.join(SCRIPTS, "cfe-init.py")
CFE_BORROW = os.path.join(SCRIPTS, "cfe-borrow.py")
CFE_VALIDATE = os.path.join(SCRIPTS, "cfe-validate.py")
FIXTURES = os.path.join(REPO, "tools", "tests", "fixtures", "cfe-borrow")

FAILURES = []


def run_rc(*args, cwd=None):
    proc = subprocess.run([sys.executable, "-B", *args], capture_output=True,
                          text=True, encoding="utf-8", cwd=cwd)
    return proc.returncode, proc.stdout, proc.stderr


def run(*args, cwd=None):
    rc, out, err = run_rc(*args, cwd=cwd)
    if rc != 0:
        raise AssertionError(f"{os.path.basename(args[0])} exited {rc}:\n{err}")
    return out


def write(root, rel, text, encoding="utf-8", newline="\n"):
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding=encoding, newline=newline) as fh:
        fh.write(text)


def expect(label, output, present=(), absent=()):
    for s in present:
        if s not in output:
            FAILURES.append(f"{label}: missing {s!r}")
    for s in absent:
        if s in output:
            FAILURES.append(f"{label}: unexpected {s!r}")


BASE_CONFIG_TMPL = '''<?xml version="1.0" encoding="UTF-8"?>
<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" version="{ver}">
<Configuration><Properties><Name>База</Name><DefaultLanguage>Language.Русский</DefaultLanguage>
<ScriptVariant>{script}</ScriptVariant><CompatibilityMode>Version8_3_24</CompatibilityMode>
<InterfaceCompatibilityMode>TaxiEnableVersion8_2</InterfaceCompatibilityMode></Properties>
<ChildObjects><Language>Русский</Language></ChildObjects></Configuration>
</MetaDataObject>
'''

BASE_LANG_TMPL = '''<?xml version="1.0" encoding="UTF-8"?>
<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" version="{ver}">
<Language uuid="11111111-2222-3333-4444-555555555555"><InternalInfo/><Properties>
<ObjectBelonging>Adopted</ObjectBelonging><Name>Русский</Name><LanguageCode>ru</LanguageCode>
</Properties></Language>
</MetaDataObject>
'''


def build_base(root, ver="2.21", script="English"):
    write(root, "Configuration.xml", BASE_CONFIG_TMPL.format(ver=ver, script=script))
    write(root, "Languages/Русский.xml", BASE_LANG_TMPL.format(ver=ver))


def test_cfe_init(work):
    base = os.path.join(work, "init-base")
    build_base(base)
    out_dir = os.path.join(work, "init-out")
    out = run(CFE_INIT, "-Name", "Расш", "-Synonym", "Тест & Расш",
              "-ConfigPath", base, "-OutputDir", out_dir)
    expect("cfe-init", out, present=[
        "[OK] Создано расширение: Расш",
        "[INFO] Base config DefaultLanguage: Русский",
        "[INFO] Base config Language UUID: 11111111-2222-3333-4444-555555555555",
    ])
    cfg = os.path.join(out_dir, "Configuration.xml")
    lang = os.path.join(out_dir, "Languages", "Русский.xml")
    role = os.path.join(out_dir, "Roles", "Расш_DefaultRole.xml")
    for path in (cfg, lang, role):
        if not os.path.isfile(path):
            FAILURES.append(f"cfe-init: missing {path}")
    if not os.path.isfile(cfg):
        return
    with open(cfg, "rb") as fh:
        raw = fh.read()
    if raw[:3] != b"\xef\xbb\xbf":
        FAILURES.append("cfe-init: Configuration.xml has no UTF-8 BOM")
    if b"\r\n" not in raw or raw.endswith(b"\r\n"):
        FAILURES.append("cfe-init: Configuration.xml is not CRLF-terminated without a final break")
    text = raw.decode("utf-8-sig")
    expect("cfe-init 2.21", text, present=[
        'xmlns:pal="http://v8.1c.ru/8.1/data/ui/colors/palette"',
        "<Caption/>", "<ShortCaption/>", "<Vendor/>", "<Version/>",
        "<DefaultLanguage>Language.Русский</DefaultLanguage>",
        "<Language>Русский</Language>",
        "<Role>Расш_DefaultRole</Role>",
        '<v8:lang>ru</v8:lang>',
    ])
    # pal goes in place: after lf, before style.
    lf = text.index('xmlns:lf=')
    pal = text.index('xmlns:pal=')
    style = text.index('xmlns:style=')
    if not (lf < pal < style):
        FAILURES.append("cfe-init: palette namespace is not placed between lf and style")
    if "&amp;" not in text or "&lt;" in text:
        FAILURES.append("cfe-init: synonym text is not escaped as element text")
    # The same header variable is used by every emitted file, so 2.21 carries pal there too.
    if 'xmlns:pal' not in open(lang, encoding="utf-8-sig").read():
        FAILURES.append("cfe-init: 2.21 language file lost the palette namespace")

    # 2.17 base: no 2.21 additions, Russian role suffix.
    base17 = os.path.join(work, "init-base17")
    build_base(base17, ver="2.17", script="Russian")
    out17 = os.path.join(work, "init-out17")
    run(CFE_INIT, "-Name", "Б", "-ConfigPath", base17, "-OutputDir", out17)
    text17 = open(os.path.join(out17, "Configuration.xml"), encoding="utf-8-sig").read()
    expect("cfe-init 2.17", text17, present=["<DefaultRoles>", "<Role>Б_ОсновнаяРоль</Role>"],
           absent=["xmlns:pal", "<Caption/>", "<ShortCaption/>"])
    if not os.path.isfile(os.path.join(out17, "Roles", "Б_ОсновнаяРоль.xml")):
        FAILURES.append("cfe-init: Russian base did not give the ОсновнаяРоль suffix")


def build_borrow_tree(work, name):
    root = os.path.join(work, name)
    shutil.copytree(os.path.join(FIXTURES, "extension"), os.path.join(root, "ext"))
    shutil.copytree(os.path.join(FIXTURES, "base"), os.path.join(root, "base"))
    return root


def child_catalogs(root):
    import re
    text = open(os.path.join(root, "ext", "Configuration.xml"), encoding="utf-8-sig").read()
    return re.findall(r"<Catalog>([^<]+)</Catalog>", text)


def test_borrow_position(work):
    root = build_borrow_tree(work, "pos-end")
    run(CFE_BORROW, "-ExtensionPath", "ext", "-ConfigPath", "base", "-Object", "Catalog.Alpha",
        cwd=root)
    if child_catalogs(root) != ["Zeta", "Alpha"]:
        FAILURES.append(f"cfe-borrow end position: {child_catalogs(root)}")

    root = build_borrow_tree(work, "pos-name")
    write(root, ".dev.env", "NEW_OBJECT_POSITION=byname\n")
    run(CFE_BORROW, "-ExtensionPath", "ext", "-ConfigPath", "base", "-Object", "Catalog.Alpha",
        cwd=root)
    if child_catalogs(root) != ["Alpha", "Zeta"]:
        FAILURES.append(f"cfe-borrow byName position: {child_catalogs(root)}")

    # .dev.env wins even with a contradicting upstream project file.
    root = build_borrow_tree(work, "pos-env-wins")
    write(root, ".dev.env", "NEW_OBJECT_POSITION=end\n")
    write(root, ".v8-project.json", '{"newObjectPosition": "byName"}')
    run(CFE_BORROW, "-ExtensionPath", "ext", "-ConfigPath", "base", "-Object", "Catalog.Alpha",
        cwd=root)
    if child_catalogs(root) != ["Zeta", "Alpha"]:
        FAILURES.append(f"cfe-borrow .dev.env precedence: {child_catalogs(root)}")

    root = build_borrow_tree(work, "pos-project")
    write(root, ".v8-project.json", '{"newObjectPosition": "byName"}')
    run(CFE_BORROW, "-ExtensionPath", "ext", "-ConfigPath", "base", "-Object", "Catalog.Alpha",
        cwd=root)
    if child_catalogs(root) != ["Alpha", "Zeta"]:
        FAILURES.append(f"cfe-borrow .v8-project fallback: {child_catalogs(root)}")


EXT_HEAD = ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" '
            'xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" version="2.20">\n')
EXT_TAIL = "</MetaDataObject>\n"
ADOPTED_CFG = '''<?xml version="1.0" encoding="UTF-8"?>
<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" version="2.20">
<Configuration><InternalInfo/><Properties><ObjectBelonging>Adopted</ObjectBelonging>
<Name>Валид</Name><ConfigurationExtensionPurpose>Patch</ConfigurationExtensionPurpose>
<NamePrefix>В_</NamePrefix><ConfigurationExtensionCompatibilityMode>Version8_3_24</ConfigurationExtensionCompatibilityMode>
<DefaultRunMode>ManagedApplication</DefaultRunMode><ScriptVariant>Russian</ScriptVariant>
<DefaultRoles/><Vendor/><Version/><DefaultLanguage>Language.Русский</DefaultLanguage>
<InterfaceCompatibilityMode>TaxiEnableVersion8_2</InterfaceCompatibilityMode></Properties>
<ChildObjects><Language>Русский</Language><Catalog>X</Catalog></ChildObjects></Configuration>
</MetaDataObject>
'''


def build_validate_tree(work, name, body_version="2.20", base_form_version=None):
    root = os.path.join(work, name)
    write(root, "Configuration.xml", ADOPTED_CFG)
    write(root, "Languages/Русский.xml",
          EXT_HEAD + '<Language uuid="11111111-1111-4111-8111-111111111111"><InternalInfo/>'
          '<Properties><ObjectBelonging>Adopted</ObjectBelonging><Name>Русский</Name>'
          '<ExtendedConfigurationObject>22222222-2222-4222-8222-222222222222</ExtendedConfigurationObject>'
          '<LanguageCode>ru</LanguageCode></Properties></Language>\n' + EXT_TAIL)
    write(root, "Catalogs/X.xml",
          EXT_HEAD + '<Catalog uuid="33333333-3333-4333-8333-333333333333"><InternalInfo/>'
          '<Properties><ObjectBelonging>Adopted</ObjectBelonging><Name>X</Name>'
          '<ExtendedConfigurationObject>44444444-4444-4444-8444-444444444444</ExtendedConfigurationObject>'
          '</Properties><ChildObjects><Attribute><Properties><ObjectBelonging>Adopted</ObjectBelonging>'
          '<Name>А</Name><Type><v8:Type xmlns:v8="http://v8.1c.ru/8.1/data/core">xs:string</v8:Type>'
          '</Type></Properties></Attribute><Form>Ф</Form></ChildObjects></Catalog>\n' + EXT_TAIL)
    write(root, "Catalogs/X/Ext/Predefined.xml",
          f'<?xml version="1.0" encoding="UTF-8"?>\n<PredefinedData version="{body_version}"/>\n')
    if base_form_version is not None:
        write(root, "Catalogs/X/Forms/Ф.xml",
              EXT_HEAD + '<Form uuid="55555555-5555-4555-8555-555555555555"><Properties>'
              '<ObjectBelonging>Adopted</ObjectBelonging><Name>Ф</Name></Properties></Form>\n' + EXT_TAIL)
        write(root, "Catalogs/X/Forms/Ф/Ext/Form.xml",
              f'<?xml version="1.0" encoding="UTF-8"?>\n<Form xmlns="http://v8.1c.ru/8.3/xcf/logform" '
              f'version="{body_version}"><ChildItems/>'
              f'<BaseForm version="{base_form_version}"/></Form>\n')
    return root


def test_validate_check17(work):
    ext = build_validate_tree(work, "val-ok")
    rc, out, err = run_rc(CFE_VALIDATE, "-ExtensionPath", ext, "-MaxErrors", "1000", "-Detailed")
    expect("cfe-validate 17 ok", out, present=["17. Format version: 1 stamped part(s) agree"])

    ext = build_validate_tree(work, "val-body", body_version="2.21")
    rc, out, err = run_rc(CFE_VALIDATE, "-ExtensionPath", ext, "-MaxErrors", "1000", "-Detailed")
    expect("cfe-validate 17 body", out, present=[
        "17. Catalogs/X/Ext/Predefined.xml is stamped 2.21, its descriptor Catalogs/X.xml 2.20"])

    ext = build_validate_tree(work, "val-baseform", body_version="2.20",
                              base_form_version="2.19")
    rc, out, err = run_rc(CFE_VALIDATE, "-ExtensionPath", ext, "-MaxErrors", "1000", "-Detailed")
    expect("cfe-validate 17 BaseForm", out, present=[
        "<BaseForm> is stamped 2.19"])

    # The 46-type list: Bot / PaletteColor / ExternalDataSource are legal children.
    ext = os.path.join(work, "val-types")
    write(ext, "Configuration.xml", ADOPTED_CFG.replace(
        "<Catalog>X</Catalog>",
        "<Bot>Б</Bot><PaletteColor>П</PaletteColor><ExternalDataSource>И</ExternalDataSource>"))
    write(ext, "Languages/Русский.xml",
          open(os.path.join(work, "val-ok", "Languages", "Русский.xml"),
               encoding="utf-8-sig").read())
    for folder, kind, name in (("Bots", "Bot", "Б"), ("PaletteColors", "PaletteColor", "П"),
                               ("ExternalDataSources", "ExternalDataSource", "И")):
        write(ext, f"{folder}/{name}.xml",
              EXT_HEAD + f'<{kind} uuid="66666666-6666-4666-8666-{len(name):012d}"><InternalInfo/>'
              f'<Properties><ObjectBelonging>Adopted</ObjectBelonging><Name>{name}</Name>'
              '<ExtendedConfigurationObject>77777777-7777-4777-8777-777777777777'
              f'</ExtendedConfigurationObject></Properties></{kind}>\n' + EXT_TAIL)
    rc, out, err = run_rc(CFE_VALIDATE, "-ExtensionPath", ext, "-MaxErrors", "1000", "-Detailed")
    expect("cfe-validate types", out, absent=[
        "Invalid child object type: Bot", "Invalid child object type: PaletteColor",
        "Invalid child object type: ExternalDataSource"])


def main():
    keep = "--keep-work-dir" in sys.argv
    work = tempfile.mkdtemp(prefix="cfe-manage-py-")
    try:
        test_cfe_init(work)
        test_borrow_position(work)
        test_validate_check17(work)
    finally:
        if keep:
            print(f"work dir kept: {work}")
        else:
            shutil.rmtree(work, ignore_errors=True)

    if FAILURES:
        for f in FAILURES:
            print(f"FAIL {f}")
        print(f"=== {len(FAILURES)} failure(s) ===")
        return 1
    print("=== cfe-manage python regression: all checks passed ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
