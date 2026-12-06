#!/usr/bin/env python3
"""Focused regression for the cfe-validate Python port of the v1.37 delta.

Covers checks 14-16 and 18-20 plus -ConfigPath, the parts of the upstream delta
that were still missing: form main-attribute paths resolved against the
extension's objects, default roles granting rights on borrowed objects, the
<xr:PropertyState> mark of a borrowed object's module, the source-configuration
comparison (DefaultLanguage, ExtendedConfigurationObject, renames, duplicates,
own-name collisions, controlled properties), references to objects absent from
the extension and control modes against the compatibility mode.

The validator is read-only: every case hashes the whole tree before and after.

Usage:  python3 -B cfe-validate-upstream-regression.py [--keep-work-dir]
"""

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
TOOL = os.path.join(REPO, "content", "skills", "1c-metadata-manage", "tools",
                    "1c-cfe-manage", "scripts", "cfe-validate.py")

FAILURES = []
VER = "2.20"
HEAD = ('<?xml version="1.0" encoding="UTF-8"?>\n'
        '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" '
        'xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" '
        'xmlns:v8="http://v8.1c.ru/8.1/data/core" '
        'xmlns:cfg="http://v8.1c.ru/8.1/data/enterprise/current-config" '
        'xmlns:dcsset="http://v8.1c.ru/8.1/data-composition-system/settings" '
        'xmlns:dcscor="http://v8.1c.ru/8.1/data-composition-system/core" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="' + VER + '">\n')
TAIL = "</MetaDataObject>\n"


def write(root, rel, text):
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def tree_hash(root):
    digest = hashlib.sha256()
    for dirpath, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            full = os.path.join(dirpath, name)
            digest.update(os.path.relpath(full, root).encode())
            with open(full, "rb") as fh:
                digest.update(fh.read())
    return digest.hexdigest()


def run(*args):
    proc = subprocess.run([sys.executable, "-B", TOOL, *args], capture_output=True,
                          text=True, encoding="utf-8")
    return proc.returncode, proc.stdout + proc.stderr


def validate(root, *extra):
    before = tree_hash(root)
    result = run("-ExtensionPath", root, "-MaxErrors", "1000", "-Detailed", *extra)
    if tree_hash(root) != before:
        FAILURES.append(f"validator wrote into the validated tree: {root}")
    return result


def expect(label, output, present=(), absent=()):
    for s in present:
        if s not in output:
            FAILURES.append(f"{label}: missing {s!r}")
    for s in absent:
        if s in output:
            FAILURES.append(f"{label}: unexpected {s!r}")


def config(children, default_lang="Language.Русский", compat="Version8_3_24",
           default_roles="<DefaultRoles/>", extra_props=""):
    return (HEAD + '<Configuration uuid="e0e0e0e0-0000-4000-8000-000000000001">'
            "<InternalInfo/><Properties>"
            "<ObjectBelonging>Adopted</ObjectBelonging><Name>Расш</Name>"
            "<ConfigurationExtensionPurpose>Patch</ConfigurationExtensionPurpose>"
            "<NamePrefix>Р_</NamePrefix>"
            f"<ConfigurationExtensionCompatibilityMode>{compat}"
            "</ConfigurationExtensionCompatibilityMode>"
            "<DefaultRunMode>ManagedApplication</DefaultRunMode>"
            "<ScriptVariant>Russian</ScriptVariant>" + default_roles +
            "<Vendor/><Version/>"
            f"<DefaultLanguage>{default_lang}</DefaultLanguage>"
            "<InterfaceCompatibilityMode>TaxiEnableVersion8_2</InterfaceCompatibilityMode>"
            + extra_props + "</Properties><ChildObjects><Language>Русский</Language>"
            + children + "</ChildObjects></Configuration>\n" + TAIL)


def language(uuid="11111111-1111-4111-8111-111111111111"):
    return (HEAD + f'<Language uuid="{uuid}"><InternalInfo/><Properties>'
            "<ObjectBelonging>Adopted</ObjectBelonging><Name>Русский</Name>"
            f"<ExtendedConfigurationObject>{uuid}</ExtendedConfigurationObject>"
            "<LanguageCode>ru</LanguageCode>"
            "</Properties></Language>\n" + TAIL)


def generated(types, indent=""):
    body = "".join(
        f'<xr:GeneratedType name="{name}" category="{cat}">'
        f"<xr:TypeId>00000000-0000-4000-8000-{idx:012d}</xr:TypeId>"
        f"<xr:ValueId>00000000-0000-4000-9000-{idx:012d}</xr:ValueId>"
        "</xr:GeneratedType>" for idx, (name, cat) in enumerate(types))
    return f"<InternalInfo>{body}</InternalInfo>"


CATALOG_TYPES = [("Объект", "Object"), ("Ссылка", "Ref"), ("Выборка", "Selection"),
                 ("Список", "List"), ("Менеджер", "Manager")]


def with_generated(internal, types=CATALOG_TYPES):
    if internal is None or internal == "<InternalInfo/>":
        return generated(types)
    return internal


def catalog(name, uuid, internal=None, props="", children="", adopted=True):
    ob = "<ObjectBelonging>Adopted</ObjectBelonging>" if adopted else ""
    internal = with_generated(internal)
    return (HEAD + f'<Catalog uuid="{uuid}">{internal}<Properties>{ob}<Name>{name}</Name>'
            + props + "</Properties><ChildObjects>" + children +
            "</ChildObjects></Catalog>\n" + TAIL)


def attribute(name, uuid, type_xml="<v8:Type>xs:string</v8:Type>", adopted=True, extra=""):
    ob = "<ObjectBelonging>Adopted</ObjectBelonging>" if adopted else ""
    return (f'<Attribute uuid="{uuid}"><InternalInfo/><Properties>{ob}<Name>{name}</Name>'
            f"<Type>{type_xml}</Type>{extra}</Properties></Attribute>")


def base_tree(work, name, children_xml, objects, forms=None, default_lang="Language.Русский",
              compat="Version8_3_24", default_roles="<DefaultRoles/>"):
    root = os.path.join(work, name)
    write(root, "Configuration.xml", config(children_xml, default_lang, compat, default_roles))
    write(root, "Languages/Русский.xml", language())
    for rel, text in objects.items():
        write(root, rel, text)
    for fi in forms or []:
        write(root, fi["meta"], fi["meta_text"])
        write(root, fi["form"], fi["form_text"])
    return root


def object_form(type_dir, obj, form, main_attr_name, main_attr_type, datapaths,
                extra_attrs="", extra_form="", base_form=True):
    attrs = (f'<Attribute name="{main_attr_name}" id="1">'
             f'<Type><v8:Type>{main_attr_type}</v8:Type></Type>'
             "<MainAttribute>true</MainAttribute></Attribute>" + extra_attrs)
    items = "".join(f'<InputField name="П{idx}" id="{idx + 10}">'
                    f"<DataPath>{dp}</DataPath></InputField>"
                    for idx, dp in enumerate(datapaths))
    form_text = (HEAD.replace("<MetaDataObject", "<Form").replace("MDClasses", "xcf/logform")
                 .replace(f'version="{VER}">', f'version="{VER}">'))
    form_text = ('<?xml version="1.0" encoding="UTF-8"?>\n'
                 '<Form xmlns="http://v8.1c.ru/8.3/xcf/logform" '
                 'xmlns:v8="http://v8.1c.ru/8.1/data/core" '
                 'xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" version="' + VER + '">\n'
                 f"<Attributes>{attrs}</Attributes><ChildItems>{items}</ChildItems>"
                 + extra_form +
                 ('<BaseForm version="2.20"><Attributes/></BaseForm>' if base_form else '') +
                 "</Form>\n")
    meta_text = (HEAD + f'<Form uuid="99999999-9999-4999-8999-999999999999"><Properties>'
                 f"<ObjectBelonging>Adopted</ObjectBelonging><Name>{form}</Name>"
                 "</Properties></Form>\n" + TAIL)
    return {
        "meta": f"{type_dir}/{obj}/Forms/{form}.xml",
        "meta_text": meta_text,
        "form": f"{type_dir}/{obj}/Forms/{form}/Ext/Form.xml",
        "form_text": form_text,
    }


def test_check14(work):
    children = "<Catalog>Кат</Catalog>"
    ts = ('<TabularSection uuid="33333333-3333-4333-8333-333333333301">'
          "<Properties><ObjectBelonging>Adopted</ObjectBelonging><Name>Товары</Name>"
          "</Properties><ChildObjects>"
          + attribute("Цена", "33333333-3333-4333-8333-333333333302") +
          "</ChildObjects></TabularSection>")
    objs = {
        "Catalogs/Кат.xml": catalog(
            "Кат", "33333333-3333-4333-8333-333333333300",
            children=attribute("Пометка", "33333333-3333-4333-8333-333333333303")
            + ts + "<Form>Форма</Form>"),
    }
    forms = [object_form("Catalogs", "Кат", "Форма", "Объект", "cfg:CatalogObject.Кат",
                         ["Объект.Пометка", "Объект.Товары.Цена", "Объект.Товары.НетТакой",
                          "Объект.НетТакого"])]
    root = base_tree(work, "c14", children, objs, forms)
    before = tree_hash(root)
    rc, out = validate(root)
    expect("check14", out, present=[
        "14. Catalog.Кат.Form.Форма: path 'Объект.НетТакого'",
        "14. Catalog.Кат.Form.Форма: path 'Объект.Товары.НетТакой'",
    ], absent=["path 'Объект.Пометка'", "path 'Объект.Товары.Цена'"])
    if tree_hash(root) != before:
        FAILURES.append("check14: validator wrote the tree")

    # A main attribute of a type absent from the extension is an error.
    forms2 = [object_form("Catalogs", "Кат", "Форма", "Объект", "cfg:CatalogObject.Нет",
                          ["Объект.Пометка"])]
    root2 = base_tree(work, "c14-missing", children, objs, forms2)
    _rc, out2 = validate(root2)
    expect("check14 missing object", out2, present=[
        "object Catalog.Нет is not in the extension (borrow it)"])

    # A root that is not declared in the form itself is an error.
    forms3 = [object_form("Catalogs", "Кат", "Форма", "Объект", "cfg:CatalogObject.Кат",
                          ["Чужой.Поле"])]
    root3 = base_tree(work, "c14-undeclared", children, objs, forms3)
    _rc, out3 = validate(root3)
    expect("check14 undeclared", out3, present=[
        "form attribute 'Чужой' is not declared in the form"])


def test_check15(work):
    children = "<Role>Роль</Role><Catalog>Кат</Catalog>"
    objs = {
        "Roles/Роль.xml": (HEAD + '<Role uuid="44444444-4444-4444-8444-444444444444">'
                          "<Properties><ObjectBelonging>Adopted</ObjectBelonging>"
                          "<Name>Роль</Name></Properties></Role>\n" + TAIL),
        "Roles/Роль/Ext/Rights.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<Rights xmlns="http://v8.1c.ru/8.2/roles">'
            '<object><name>Catalog.Кат</name><right><name>Read</name></right></object>'
            '<object><name>Configuration.Расш</name></object></Rights>\n'),
        "Catalogs/Кат.xml": catalog("Кат", "33333333-3333-4333-8333-333333333300"),
    }
    root = base_tree(work, "c15", children, objs,
                     default_roles="<DefaultRoles><xr:Item xsi:type=\"xr:MDObjectRef\">"
                                   "Role.Роль</xr:Item></DefaultRoles>")
    rc, out = validate(root)
    expect("check15", out, present=[
        "15. Role 'Роль' is in DefaultRoles and grants rights on borrowed Catalog.Кат"])
    if rc != 1:
        FAILURES.append(f"check15: expected exit 1, got {rc}")


def predefined_objects(state="Extended", code_props=True, item_state=True):
    """Borrowed Catalog with Ext/Predefined.xml (check 21 material)."""
    internal = generated(CATALOG_TYPES)
    if state:
        internal = internal[:-len("</InternalInfo>")] + (
            "<xr:PropertyState><xr:Property>Predefined</xr:Property>"
            f"<xr:State>{state}</xr:State></xr:PropertyState></InternalInfo>")
    props = "<CodeLength>9</CodeLength>"
    if code_props:
        props += "<CodeType>String</CodeType>"
    props += "<CodeAllowedLength>Variable</CodeAllowedLength>"
    item = '<Item id="1"><Name>Первый</Name>'
    if item_state:
        item += "<ExtensionState>Native</ExtensionState>"
    item += "</Item>"
    return {
        "Catalogs/Кат.xml": catalog("Кат", "33333333-3333-4333-8333-333333333300",
                                    internal=internal, props=props),
        "Catalogs/Кат/Ext/Predefined.xml": (
            HEAD + '<PredefinedData xsi:type="CatalogPredefinedItems">' + item +
            "</PredefinedData>\n" + TAIL),
    }


def test_check21(work):
    """v1.39: borrowed predefined — Extended state, code properties, item state."""
    ok_objects = predefined_objects()
    root = base_tree(work, "c21-ok", "<Catalog>Кат</Catalog>", ok_objects)
    rc, out = validate(root)
    expect("check21 ok", out, present=["21. Borrowed predefined: Predefined=Extended"],
           absent=["[ERROR] 21.", "[WARN]  21."])

    missing_state = base_tree(work, "c21-state", "<Catalog>Кат</Catalog>",
                              predefined_objects(state=""))
    rc, out = validate(missing_state)
    expect("check21 state", out, present=[
        "21. Catalog.Кат: Ext/Predefined.xml is present, but <xr:PropertyState> "
        "for Predefined is (missing)"])

    wrong_state = base_tree(work, "c21-absent", "<Catalog>Кат</Catalog>",
                            predefined_objects(state="Absent"))
    rc, out = validate(wrong_state)
    expect("check21 state value", out, present=["for Predefined is Absent (expected Extended)"],
           absent=["21. Borrowed predefined"])

    no_code = base_tree(work, "c21-code", "<Catalog>Кат</Catalog>",
                        predefined_objects(code_props=False))
    rc, out = validate(no_code)
    expect("check21 code", out, present=[
        "Properties does not declare CodeType — declare the source values"])

    item_state = base_tree(work, "c21-item", "<Catalog>Кат</Catalog>",
                           predefined_objects(item_state=False))
    rc, out = validate(item_state)
    expect("check21 item state", out, present=[
        "1 item(s) in Ext/Predefined.xml have no <ExtensionState>"])


def test_check16(work):
    children = "<Catalog>Кат</Catalog>"
    flagged = generated(CATALOG_TYPES)[:-len("</InternalInfo>")] + (
        "<xr:PropertyState><xr:Property>ObjectModule</xr:Property>"
        "<xr:State>Extended</xr:State></xr:PropertyState></InternalInfo>")
    objs = {"Catalogs/Кат.xml": catalog("Кат", "33333333-3333-4333-8333-333333333300",
                                        internal="<InternalInfo/>")}
    root = base_tree(work, "c16-missing-flag", children, objs)
    write(root, "Catalogs/Кат/Ext/ObjectModule.bsl", "Процедура А()\nКонецПроцедуры\n")
    _rc, out = validate(root)
    expect("check16 missing flag", out, present=[
        "16. Catalog.Кат — ObjectModule.bsl exists but <xr:PropertyState> for ObjectModule is missing"])

    objs2 = {"Catalogs/Кат.xml": catalog("Кат", "33333333-3333-4333-8333-333333333300",
                                         internal=flagged)}
    root2 = base_tree(work, "c16-missing-file", children, objs2)
    _rc, out2 = validate(root2)
    expect("check16 missing file", out2, present=[
        "16. Catalog.Кат — <xr:PropertyState> for ObjectModule is present but ObjectModule.bsl is missing"])

    root3 = base_tree(work, "c16-ok", children, objs2)
    write(root3, "Catalogs/Кат/Ext/ObjectModule.bsl", "Процедура А()\nКонецПроцедуры\n")
    _rc, out3 = validate(root3)
    expect("check16 ok", out3, present=["16. Borrowed object modules: extended property marks are consistent"])


def source_config(children="<Catalog>Кат</Catalog>", default_lang="Language.Русский"):
    return config(children, default_lang).replace("<ObjectBelonging>Adopted</ObjectBelonging>", "")


def test_check18(work):
    ext_children = "<Catalog>Кат</Catalog>"
    ext_objs = {
        "Catalogs/Кат.xml": catalog(
            "Кат", "33333333-3333-4333-8333-333333333300",
            props="<ExtendedConfigurationObject>aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
                  "</ExtendedConfigurationObject>")
    }
    src = os.path.join(work, "src18")
    write(src, "Configuration.xml", source_config())
    write(src, "Languages/Русский.xml", language())
    write(src, "Catalogs/Кат.xml", catalog(
        "Кат", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", adopted=False))
    root = base_tree(work, "c18", ext_children, ext_objs)
    rc, out = validate(root, "-ConfigPath", src)
    expect("check18 ok", out, present=["18. Source config: 3 link(s) agree"])
    if rc != 0:
        FAILURES.append(f"check18 ok: expected exit 0, got {rc}\n{out}")

    # DefaultLanguage mismatch.
    src_bad = os.path.join(work, "src18-lang")
    shutil.copytree(src, src_bad)
    write(src_bad, "Configuration.xml", source_config(default_lang="Language.Английский"))
    write(src_bad, "Languages/Английский.xml", language("55555555-5555-4555-8555-555555555555"))
    _rc, out2 = validate(root, "-ConfigPath", src_bad)
    expect("check18 language", out2, present=['Extension DefaultLanguage "Language.Русский" differs'])

    # Recreated object: same name, different UUID in the source.
    src_re = os.path.join(work, "src18-recreated")
    shutil.copytree(src, src_re)
    write(src_re, "Catalogs/Кат.xml", catalog(
        "Кат", "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", adopted=False))
    _rc, out3 = validate(root, "-ConfigPath", src_re)
    expect("check18 recreated", out3, present=["is a different object (UUID", "Do not edit the UUID by hand"])

    # Renamed object: the link UUID is still in the source under another name.
    src_ren = os.path.join(work, "src18-renamed")
    shutil.copytree(src, src_ren)
    shutil.move(os.path.join(src_ren, "Catalogs", "Кат.xml"),
                os.path.join(src_ren, "Catalogs", "Кат2.xml"))
    write(src_ren, "Catalogs/Кат2.xml", catalog(
        "Кат2", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", adopted=False))
    _rc, out4 = validate(root, "-ConfigPath", src_ren)
    expect("check18 renamed", out4, present=[
        "renamed in the source configuration to Catalog.Кат2"])

    # Duplicate link: two extension objects bound to one source object.
    dup_objs = dict(ext_objs)
    dup_objs["Catalogs/Кат2.xml"] = catalog(
        "Кат2", "33333333-3333-4333-8333-333333333311",
        props="<ExtendedConfigurationObject>aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
              "</ExtendedConfigurationObject>")
    root_dup = base_tree(work, "c18-dup", "<Catalog>Кат</Catalog><Catalog>Кат2</Catalog>",
                         dup_objs)
    _rc, out5 = validate(root_dup, "-ConfigPath", src)
    expect("check18 duplicate", out5, present=["bound to the same source object"])

    # Own sub-object with the name of an unborrowed source sub-object.
    src_own = os.path.join(work, "src18-ownname")
    shutil.copytree(src, src_own)
    write(src_own, "Catalogs/Кат.xml", catalog(
        "Кат", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", adopted=False,
        children=attribute("СвойИсточника", "cccccccc-cccc-4ccc-8ccc-cccccccccccc")))
    own_objs = {
        "Catalogs/Кат.xml": catalog(
            "Кат", "33333333-3333-4333-8333-333333333300",
            props="<ExtendedConfigurationObject>aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
                  "</ExtendedConfigurationObject>",
            children=attribute("СвойИсточника", "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
                               adopted=False))
    }
    root_own = base_tree(work, "c18-ownname", "<Catalog>Кат</Catalog>", own_objs)
    _rc, out6 = validate(root_own, "-ConfigPath", src_own)
    expect("check18 own-name collision", out6, present=[
        "Catalog.Кат.Attribute.СвойИсточника: own sub-object"])

    # A controlled property that differs from the source.
    src_prop = os.path.join(work, "src18-prop")
    shutil.copytree(src, src_prop)
    write(src_prop, "Catalogs/Кат.xml", catalog(
        "Кат", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", adopted=False,
        props="<CodeLength>9</CodeLength>"))
    own_prop = {
        "Catalogs/Кат.xml": catalog(
            "Кат", "33333333-3333-4333-8333-333333333300",
            props="<ExtendedConfigurationObject>aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
                  "</ExtendedConfigurationObject><CodeLength>5</CodeLength>")
    }
    root_prop = base_tree(work, "c18-prop", "<Catalog>Кат</Catalog>", own_prop)
    _rc, out7 = validate(root_prop, "-ConfigPath", src_prop)
    expect("check18 controlled property", out7, present=[
        "18. Catalog.Кат: CodeLength (5) differs from the source configuration (9)",
        "Значение контролируемого свойства"])

    # Missing -ConfigPath keeps the source comparison out but mentions it.
    _rc, out8 = validate(root)
    expect("check18 no ConfigPath", out8, present=["-ConfigPath not set"])

    # A ConfigPath without Configuration.xml is a warning, not a crash.
    _rc, out9 = validate(root, "-ConfigPath", os.path.join(work, "absent-src"))
    expect("check18 bad ConfigPath", out9, present=["Configuration.xml not found"])


def test_check19(work):
    children = "<Catalog>Кат</Catalog><Role>Роль</Role><EventSubscription>Подп</EventSubscription>"
    objs = {
        "Catalogs/Кат.xml": catalog(
            "Кат", "33333333-3333-4333-8333-333333333300", adopted=False,
            children=attribute("Ссылка", "33333333-3333-4333-8333-333333333301",
                               type_xml="<v8:Type>cfg:CatalogRef.Нет</v8:Type>",
                               adopted=False)),
        "Roles/Роль.xml": (HEAD + '<Role uuid="44444444-4444-4444-8444-444444444444">'
                          "<Properties><ObjectBelonging>Adopted</ObjectBelonging>"
                          "<Name>Роль</Name></Properties></Role>\n" + TAIL),
        "Roles/Роль/Ext/Rights.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<Rights xmlns="http://v8.1c.ru/8.2/roles">'
            '<object><name>Catalog.Нет</name></object></Rights>\n'),
        "EventSubscriptions/Подп.xml": (
            HEAD + '<EventSubscription uuid="77777777-7777-4777-8777-777777777777">'
            "<Properties><ObjectBelonging>Adopted</ObjectBelonging><Name>Подп</Name>"
            "<Source><v8:Type>cfg:CatalogRef.Нет</v8:Type></Source>"
            "<Event>BeforeWrite</Event><Handler>ОбщийМодуль.Х</Handler>"
            "</Properties></EventSubscription>\n" + TAIL),
    }
    root = base_tree(work, "c19", children, objs)
    before = tree_hash(root)
    _rc, out = validate(root)
    expect("check19", out, present=[
        "19. Catalog.Кат: type refers to Catalog.Нет",
        "19. Role.Роль: rights on Catalog.Нет",
        "19. EventSubscription.Подп: Source refers to Catalog.Нет",
    ])
    if tree_hash(root) != before:
        FAILURES.append("check19: validator wrote the tree")


def test_check20(work):
    children = "<Catalog>Кат</Catalog>"
    prop_state = ('<InternalInfo><xr:PropertyState><xr:Property>DescriptionLength</xr:Property>'
                  "<xr:State>Extended</xr:State></xr:PropertyState></InternalInfo>")
    objs = {
        "Catalogs/Кат.xml": catalog(
            "Кат", "33333333-3333-4333-8333-333333333300", internal=prop_state,
            props="<DescriptionLength>50</DescriptionLength>"),
    }
    root = base_tree(work, "c20", children, objs, compat="Version8_3_13")
    _rc, out = validate(root)
    expect("check20 mode", out, present=[
        "20. Catalog.Кат: DescriptionLength — property override requires extension "
        "compatibility mode 8.3.14 or later (current: Version8_3_13)"])

    # Numerator override without a declared Numerator.
    num_state = ('<InternalInfo><xr:PropertyState><xr:Property>NumberLength</xr:Property>'
                 "<xr:State>Extended</xr:State></xr:PropertyState></InternalInfo>")
    doc = (HEAD + '<Document uuid="88888888-8888-4888-8888-888888888888">'
           + num_state.replace("</InternalInfo>", generated(CATALOG_TYPES)[len("<InternalInfo>"):])
           + "<Properties><ObjectBelonging>Adopted</ObjectBelonging>"
           "<Name>Док</Name><NumberLength>9</NumberLength></Properties>"
           "<ChildObjects/></Document>\n" + TAIL)
    root2 = base_tree(work, "c20-num", "<Document>Док</Document>", {"Documents/Док.xml": doc},
                      compat="Version8_3_24")
    _rc, out2 = validate(root2)
    expect("check20 numerator", out2, present=[
        "20. Document.Док: numbering is overridden (NumberLength), but Numerator is not declared"])


def test_broken_inputs(work):
    # A listed descriptor that is not XML: check 9 warns, the run does not crash and
    # the tree stays untouched. Canonical .ps1 catches the load error and warns.
    objs = {"Catalogs/Кат.xml": catalog("Кат", "33333333-3333-4333-8333-333333333300")}
    root = base_tree(work, "broken-descriptor", "<Catalog>Кат</Catalog>", objs)
    write(root, "Catalogs/Кат.xml", "<Catalog><Properties><Name>Кат")
    before = tree_hash(root)
    rc, out = validate(root)
    expect("broken descriptor", out, present=["9. Cannot parse Catalogs/Кат.xml"])
    if "Traceback" in out:
        FAILURES.append("broken descriptor: traceback")
    if tree_hash(root) != before:
        FAILURES.append("broken descriptor: tree changed")

    # A listed form descriptor that is not XML: check 11 warns.
    forms = [object_form("Catalogs", "Кат", "Форма", "Объект", "cfg:CatalogObject.Кат",
                         ["Объект.Пометка"])]
    objs2 = {"Catalogs/Кат.xml": catalog(
        "Кат", "33333333-3333-4333-8333-333333333300",
        children=attribute("Пометка", "33333333-3333-4333-8333-333333333303")
        + "<Form>Форма</Form>")}
    root2 = base_tree(work, "broken-form-meta", "<Catalog>Кат</Catalog>", objs2, forms)
    write(root2, "Catalogs/Кат/Forms/Форма.xml", "<Form><Properties><Name>Форма")
    rc, out2 = validate(root2)
    expect("broken form metadata", out2, present=["11. Catalog.Кат.Form.Форма: Cannot parse metadata"])
    if "Traceback" in out2:
        FAILURES.append("broken form metadata: traceback")

    # The Form.xml body is not XML: local fail-closed warning (the .ps1 reads it as text only).
    root3 = base_tree(work, "broken-form-body", "<Catalog>Кат</Catalog>", objs2, forms)
    write(root3, "Catalogs/Кат/Forms/Форма/Ext/Form.xml", "<Form><ChildItems>")
    before3 = tree_hash(root3)
    rc, out3 = validate(root3)
    expect("broken form body", out3, present=["Ext/Form.xml is not well-formed XML"])
    if "Traceback" in out3:
        FAILURES.append("broken form body: traceback")
    if tree_hash(root3) != before3:
        FAILURES.append("broken form body: tree changed")

    # An unreadable listed descriptor: warning, no traceback (skip if the host can read it anyway).
    root4 = base_tree(work, "unreadable-descriptor", "<Catalog>Кат</Catalog>", objs)
    target = os.path.join(root4, "Catalogs", "Кат.xml")
    before4 = tree_hash(root4)
    os.chmod(target, 0)
    try:
        if not os.access(target, os.R_OK):
            rc, out4 = run("-ExtensionPath", root4, "-MaxErrors", "1000", "-Detailed")
            expect("unreadable descriptor", out4, present=["9. Cannot parse Catalogs/Кат.xml"])
            if "Traceback" in out4:
                FAILURES.append("unreadable descriptor: traceback")
    finally:
        os.chmod(target, 0o644)
    if tree_hash(root4) != before4:
        FAILURES.append("unreadable descriptor: tree changed")

    # Missing source configuration with -ConfigPath: canonical warning, no crash.
    root5 = base_tree(work, "missing-source", "<Catalog>Кат</Catalog>",
                      {"Catalogs/Кат.xml": catalog("Кат", "33333333-3333-4333-8333-333333333300")})
    rc, out5 = validate(root5, "-ConfigPath", os.path.join(work, "absent-source"))
    expect("missing source", out5, present=["Configuration.xml not found"])
    if "Traceback" in out5:
        FAILURES.append("missing source: traceback")

    # Malformed source Configuration.xml: warning, no crash.
    src = os.path.join(work, "bad-source")
    write(src, "Configuration.xml", "<MetaDataObject><Configuration>")
    rc, out6 = validate(root5, "-ConfigPath", src)
    expect("malformed source", out6, present=["Configuration.xml is unreadable"])
    if "Traceback" in out6:
        FAILURES.append("malformed source: traceback")

    # Unreadable source Configuration.xml: warning, no crash.
    src2 = os.path.join(work, "locked-source")
    write(src2, "Configuration.xml", config("<Catalog>Кат</Catalog>"))
    locked = os.path.join(src2, "Configuration.xml")
    os.chmod(locked, 0)
    try:
        if not os.access(locked, os.R_OK):
            rc, out7 = validate(root5, "-ConfigPath", src2)
            expect("unreadable source", out7, present=["Configuration.xml is unreadable"])
            if "Traceback" in out7:
                FAILURES.append("unreadable source: traceback")
    finally:
        os.chmod(locked, 0o644)

    # A malformed main Configuration.xml is the canonical hard stop.
    root8 = base_tree(work, "broken-main", "<Catalog>Кат</Catalog>",
                      {"Catalogs/Кат.xml": catalog("Кат", "33333333-3333-4333-8333-333333333300")})
    write(root8, "Configuration.xml", "<MetaDataObject><Configuration>")
    rc, out8 = validate(root8)
    if rc != 1 or "1. XML parse failed" not in out8:
        FAILURES.append(f"broken main config: rc={rc} {out8!r}")
    if "Traceback" in out8:
        FAILURES.append("broken main config: traceback")

    # MaxErrors: the canonical stop message and exit 1.
    children = "".join(f"<Нет{i}>О{i}</Нет{i}>" for i in range(3))
    root9 = base_tree(work, "max-errors", children, {})
    rc, out9 = run("-ExtensionPath", root9, "-MaxErrors", "2", "-Detailed")
    expect("max errors", out9, present=["Stopped after 2 errors. Fix and re-run."])
    if rc != 1:
        FAILURES.append(f"max errors: rc={rc}")


def test_check9_10_hunks(work):
    # GeneratedType completeness of a borrowed shell (check 9).
    objs = {"Catalogs/Кат.xml": catalog(
        "Кат", "33333333-3333-4333-8333-333333333300",
        internal="<InternalInfo><xr:Other/></InternalInfo>")}
    root = base_tree(work, "c9-generated", "<Catalog>Кат</Catalog>", objs)
    _rc, out = validate(root)
    expect("check9 generated", out, present=[
        "9. Borrowed Catalog.Кат: missing GeneratedType categories Object, Ref, Selection, List, Manager"])

    # Own object of a restricted kind: hard error for Sequence, warning for BusinessProcess.
    seq = (HEAD + '<Sequence uuid="99999999-9999-4999-8999-999999999901">'
           "<Properties><Name>Посл</Name></Properties><ChildObjects/></Sequence>\n" + TAIL)
    root2 = base_tree(work, "c9-own-seq", "<Sequence>Посл</Sequence>",
                      {"Sequences/Посл.xml": seq})
    _rc, out2 = validate(root2)
    expect("check9 own sequence", out2, present=[
        "9. Sequence.Посл: own object of this kind in an extension"])

    bp = (HEAD + '<BusinessProcess uuid="99999999-9999-4999-8999-999999999902">'
          "<Properties><Name>БП</Name></Properties><ChildObjects/></BusinessProcess>\n" + TAIL)
    root3 = base_tree(work, "c9-own-bp", "<BusinessProcess>БП</BusinessProcess>",
                      {"BusinessProcesses/БП.xml": bp})
    _rc, out3 = validate(root3)
    expect("check9 own bp", out3, present=[
        "9. BusinessProcess.БП: own object of this kind — below platform 8.3.25"])

    # Own data sub-object inside a borrowed object where it is forbidden (check 10).
    coc = catalog("ПВХ", "99999999-9999-4999-8999-999999999903",
                  internal=None,
                  children=attribute("СвойРеквизит", "99999999-9999-4999-8999-999999999904",
                                     adopted=False))
    coc = coc.replace("<Catalog ", "<ChartOfCharacteristicTypes ").replace("</Catalog>", "</ChartOfCharacteristicTypes>")
    root4 = base_tree(work, "c10-own-child", "<ChartOfCharacteristicTypes>ПВХ</ChartOfCharacteristicTypes>",
                      {"ChartsOfCharacteristicTypes/ПВХ.xml": coc})
    _rc, out4 = validate(root4)
    expect("check10 own child", out4, present=[
        "10. ChartOfCharacteristicTypes.ПВХ: own Attribute.СвойРеквизит in a borrowed object"])

    # A borrowed element without ExtendedConfigurationObject: one aggregate warning (noLinkItems).
    cat = catalog("Кат", "33333333-3333-4333-8333-333333333300",
                  children='<Attribute uuid="33333333-3333-4333-8333-333333333305">'
                           "<Properties><ObjectBelonging>Adopted</ObjectBelonging>"
                           "<Name>БезСвязи</Name></Properties></Attribute>")
    root5 = base_tree(work, "c10-nolink", "<Catalog>Кат</Catalog>",
                      {"Catalogs/Кат.xml": cat})
    _rc, out5 = validate(root5)
    expect("noLinkItems", out5, present=[
        "2 borrowed element(s) without ExtendedConfigurationObject (Catalog.Кат, "
        "Catalog.Кат.Attribute.БезСвязи)"])


def test_check11_12_hunks(work):
    # A borrowed common form has no Module.bsl and must not be warned about; an own one must.
    common_adopted = (HEAD + '<CommonForm uuid="99999999-9999-4999-8999-999999999911">'
                      "<Properties><ObjectBelonging>Adopted</ObjectBelonging>"
                      "<Name>Ф</Name></Properties></CommonForm>\n" + TAIL)
    root = base_tree(work, "c11-common-borrowed", "<CommonForm>Ф</CommonForm>",
                     {"CommonForms/Ф.xml": common_adopted})
    write(root, "CommonForms/Ф/Ext/Form.xml",
          '<?xml version="1.0" encoding="UTF-8"?>\n<Form xmlns="http://v8.1c.ru/8.3/xcf/logform" '
          'version="2.20"><ChildItems/></Form>\n')
    _rc, out = validate(root)
    expect("check11 common borrowed", out, absent=["Ext/Form/Module.bsl missing"])

    common_own = common_adopted.replace(
        "<ObjectBelonging>Adopted</ObjectBelonging>", "").replace(
        '<CommonForm uuid="99999999-9999-4999-8999-999999999911">',
        '<CommonForm uuid="99999999-9999-4999-8999-999999999912">')
    root2 = base_tree(work, "c11-common-own", "<CommonForm>Ф</CommonForm>",
                      {"CommonForms/Ф.xml": common_own})
    write(root2, "CommonForms/Ф/Ext/Form.xml",
          '<?xml version="1.0" encoding="UTF-8"?>\n<Form xmlns="http://v8.1c.ru/8.3/xcf/logform" '
          'version="2.20"><ChildItems/></Form>\n')
    _rc, out2 = validate(root2)
    expect("check11 common own", out2, present=["11. CommonForm.Ф: Ext/Form/Module.bsl missing"])

    # An invalid link on a borrowed object form descriptor is a check 11 error.
    forms = [object_form("Catalogs", "Кат", "Форма", "Объект", "cfg:CatalogObject.Кат",
                         ["Объект.Пометка"])]
    forms[0]["meta_text"] = (HEAD + '<Form uuid="99999999-9999-4999-8999-999999999999">'
                             "<Properties><ObjectBelonging>Adopted</ObjectBelonging>"
                             "<Name>Форма</Name><ExtendedConfigurationObject>not-a-guid"
                             "</ExtendedConfigurationObject></Properties></Form>\n" + TAIL)
    objs = {"Catalogs/Кат.xml": catalog(
        "Кат", "33333333-3333-4333-8333-333333333300",
        children=attribute("Пометка", "33333333-3333-4333-8333-333333333303")
        + "<Form>Форма</Form>")}
    root3 = base_tree(work, "c11-bad-link", "<Catalog>Кат</Catalog>", objs, forms)
    _rc, out3 = validate(root3)
    expect("check11 bad link", out3, present=[
        "11. Catalog.Кат.Form.Форма: invalid ExtendedConfigurationObject"])

    # Check 12: a missing CommonPicture/StyleItem is an error, a missing Enum value a warning;
    # <AdditionalColumns> on an absent tabular section is an error.
    extra = ('<xr:Ref>CommonPicture.НетКартинки</xr:Ref>'
             '<v8:Value>style:НетСтиля</v8:Value>'
             '<AdditionalColumns table="Объект.НетТЧ">'
             '<Column name="Поле"/></AdditionalColumns>')
    forms4 = [object_form("Catalogs", "Кат", "Форма", "Объект", "cfg:CatalogObject.Кат",
                          ["Объект.Пометка"], extra_form=extra)]
    objs4 = {"Catalogs/Кат.xml": catalog(
        "Кат", "33333333-3333-4333-8333-333333333300",
        children=attribute("Пометка", "33333333-3333-4333-8333-333333333303")
        + "<Form>Форма</Form>")}
    root4 = base_tree(work, "c12-refs", "<Catalog>Кат</Catalog>", objs4, forms4)
    _rc, out4 = validate(root4)
    expect("check12 refs", out4, present=[
        "12. Catalog.Кат.Form.Форма: references CommonPicture.НетКартинки not borrowed in "
        "extension (the platform refuses to load the form)",
        "12. Catalog.Кат.Form.Форма: references StyleItem.НетСтиля not borrowed in extension "
        "(the platform refuses to load the form)",
        '<AdditionalColumns table="Объект.НетТЧ"> — TabularSection.НетТЧ is neither borrowed '
        "nor added in extension"])


def test_version_range(work):
    objs = {"Catalogs/Кат.xml": catalog("Кат", "33333333-3333-4333-8333-333333333300")}
    root = base_tree(work, "v-low", "<Catalog>Кат</Catalog>", objs)
    text = open(os.path.join(root, "Configuration.xml"), encoding="utf-8").read()
    write(root, "Configuration.xml", text.replace('version="2.20"', 'version="2.16"'))
    _rc, out = validate(root)
    expect("version low", out, present=["1. Format version '2.16' is below the tested range 2.17-2.21"])

    root2 = base_tree(work, "v-high", "<Catalog>Кат</Catalog>", objs)
    text2 = open(os.path.join(root2, "Configuration.xml"), encoding="utf-8").read()
    write(root2, "Configuration.xml", text2.replace('version="2.20"', 'version="2.99"'))
    _rc, out2 = validate(root2)
    expect("version high", out2, present=["1. Format version '2.99' is above the tested range 2.17-2.21"])

    root3 = base_tree(work, "v-bad", "<Catalog>Кат</Catalog>", objs)
    text3 = open(os.path.join(root3, "Configuration.xml"), encoding="utf-8").read()
    write(root3, "Configuration.xml", text3.replace('version="2.20"', 'version="2.x"'))
    rc, out3 = validate(root3)
    expect("version malformed", out3, present=["1. Malformed version '2.x' (expected N.N)"])
    if rc != 1:
        FAILURES.append(f"version malformed: expected exit 1, got {rc}")


def test_outfile_guard(work):
    objs = {"Catalogs/Кат.xml": catalog("Кат", "33333333-3333-4333-8333-333333333300")}
    root = base_tree(work, "outfile", "<Catalog>Кат</Catalog>", objs)
    ext_cfg = os.path.join(root, "Configuration.xml")
    before = open(ext_cfg, "rb").read()
    sentinel = tree_hash(root)

    # The extension descriptor itself is never a report target.
    rc, out = run("-ExtensionPath", root, "-MaxErrors", "1000", "-OutFile", ext_cfg)
    if rc != 1 or "refusing to write the report" not in out:
        FAILURES.append(f"outfile descriptor: rc={rc} {out!r}")
    if open(ext_cfg, "rb").read() != before:
        FAILURES.append("outfile descriptor: Configuration.xml changed")

    # A new path inside the extension is refused before it exists.
    inside = os.path.join(root, "report.txt")
    rc, out = run("-ExtensionPath", root, "-MaxErrors", "1000", "-OutFile", inside)
    if rc != 1 or os.path.exists(inside):
        FAILURES.append(f"outfile inside: rc={rc} exists={os.path.exists(inside)}")

    # A symlink to the descriptor is refused; its bytes stay identical.
    link = os.path.join(work, "outfile-link.txt")
    try:
        os.symlink(ext_cfg, link)
        rc, out = run("-ExtensionPath", root, "-MaxErrors", "1000", "-OutFile", link)
        if rc != 1 or open(ext_cfg, "rb").read() != before:
            FAILURES.append(f"outfile symlink: rc={rc} changed={open(ext_cfg, 'rb').read() != before}")
    except OSError as exc:
        FAILURES.append(f"outfile symlink: cannot create: {exc}")

    # A hardlink to a tree file is refused as well.
    hard = os.path.join(work, "outfile-hard.txt")
    try:
        os.link(ext_cfg, hard)
        rc, out = run("-ExtensionPath", root, "-MaxErrors", "1000", "-OutFile", hard)
        if rc != 1 or open(ext_cfg, "rb").read() != before:
            FAILURES.append(f"outfile hardlink: rc={rc} changed={open(ext_cfg, 'rb').read() != before}")
    except OSError as exc:
        FAILURES.append(f"outfile hardlink: cannot create: {exc}")

    # The source configuration given by -ConfigPath is protected too.
    src = os.path.join(work, "outfile-src")
    write(src, "Configuration.xml", source_config())
    src_cfg = os.path.join(src, "Configuration.xml")
    src_before = open(src_cfg, "rb").read()
    rc, out = run("-ExtensionPath", root, "-MaxErrors", "1000", "-ConfigPath", src,
                  "-OutFile", src_cfg)
    if rc != 1 or open(src_cfg, "rb").read() != src_before:
        FAILURES.append(f"outfile source: rc={rc}")

    # An ordinary external report is allowed and keeps the BOM semantics.
    external = os.path.join(work, "outfile-external.txt")
    rc, out = run("-ExtensionPath", root, "-MaxErrors", "1000", "-OutFile", external)
    if rc != 0 or not os.path.isfile(external):
        FAILURES.append(f"outfile external: rc={rc} exists={os.path.isfile(external)}")
    else:
        with open(external, "rb") as fh:
            if fh.read(3) != b"\xef\xbb\xbf":
                FAILURES.append("outfile external: no UTF-8 BOM")

    if tree_hash(root) != sentinel:
        FAILURES.append("outfile guard: validated tree changed")


def main():
    keep = "--keep-work-dir" in sys.argv
    work = tempfile.mkdtemp(prefix="cfe-validate-up-")
    try:
        test_check14(work)
        test_check15(work)
        test_check16(work)
        test_check18(work)
        test_check19(work)
        test_check20(work)
        test_check21(work)
        test_broken_inputs(work)
        test_check9_10_hunks(work)
        test_check11_12_hunks(work)
        test_version_range(work)
        test_outfile_guard(work)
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
    print("=== cfe-validate upstream regression: all checks passed ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
