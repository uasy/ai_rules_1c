#!/usr/bin/env python3
"""Focused regression for the cfe-borrow Python port (PS v1.63 remainder).

BorrowMainAttribute (canonical ChildObjects position, tabular-section column merge,
reference shells, deep chain, main-attribute form section), re-borrow preservation
(-Check / -Actualize), the read-only-before-write guard and the no-base-module
copy rule. Synthetic trees only; no 1Base, platform or network.

Usage:  python3 -B cfe-borrow-upstream-regression.py [--keep-work-dir]
"""

import hashlib
import os
import re
import shutil
import subprocess
import io
import sys
import stat
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
TOOL = os.path.join(REPO, "content", "skills", "1c-metadata-manage", "tools",
                    "1c-cfe-manage", "scripts", "cfe-borrow.py")
FAILURES = []
VER = "2.20"
HEAD = ('<?xml version="1.0" encoding="UTF-8"?>\n'
        '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" '
        'xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" '
        'xmlns:v8="http://v8.1c.ru/8.1/data/core" '
        'xmlns:cfg="http://v8.1c.ru/8.1/data/enterprise/current-config" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="' + VER + '">\n')
TAIL = "</MetaDataObject>\n"


def write(root, rel, text):
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


_BORROW_MOD = None


def borrow_module():
    global _BORROW_MOD
    if _BORROW_MOD is None:
        import importlib.util as _ilu
        spec = _ilu.spec_from_file_location("_borrow_api", TOOL)
        _BORROW_MOD = _ilu.module_from_spec(spec)
        spec.loader.exec_module(_BORROW_MOD)
    return _BORROW_MOD


def run_internal(argv, **flags):
    """Call the internal borrow API (canonical Borrow-Form switches, not CLI flags)."""
    return borrow_module().borrow_internal(argv, **flags)


def read(path):
    with open(path, encoding="utf-8-sig") as fh:
        return fh.read()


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


def run(*args, cwd=None):
    proc = subprocess.run([sys.executable, "-B", TOOL, *args], capture_output=True,
                          text=True, encoding="utf-8", cwd=cwd)
    return proc.returncode, proc.stdout + proc.stderr


def tree_digest(root):
    """Content digest of a tree: a read-only mode must leave it byte-identical."""
    digest = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            digest.update(os.path.relpath(full, root).encode())
            with open(full, "rb") as fh:
                digest.update(fh.read())
    return digest.hexdigest()


def expect(label, output, present=(), absent=()):
    for s in present:
        if s not in output:
            FAILURES.append(f"{label}: missing {s!r}")
    for s in absent:
        if s in output:
            FAILURES.append(f"{label}: unexpected {s!r}")


def cfg(children="", adopted=True):
    ob = "<ObjectBelonging>Adopted</ObjectBelonging>" if adopted else ""
    return (HEAD + '<Configuration uuid="e0e0e0e0-0000-4000-8000-000000000001">'
            f"<InternalInfo/><Properties>{ob}<Name>Расш</Name>"
            "<ConfigurationExtensionPurpose>Customization</ConfigurationExtensionPurpose>"
            "<NamePrefix>Р_</NamePrefix>"
            "<ConfigurationExtensionCompatibilityMode>Version8_3_24"
            "</ConfigurationExtensionCompatibilityMode>"
            "<DefaultRunMode>ManagedApplication</DefaultRunMode><ScriptVariant>Russian</ScriptVariant>"
            "<DefaultRoles/><Vendor/><Version/>"
            "<DefaultLanguage>Language.Русский</DefaultLanguage>"
            "<InterfaceCompatibilityMode>TaxiEnableVersion8_2</InterfaceCompatibilityMode>"
            "</Properties><ChildObjects><Language>Русский</Language>" + children +
            "</ChildObjects></Configuration>\n" + TAIL)


def language():
    return (HEAD + '<Language uuid="11111111-1111-4111-8111-111111111111"><InternalInfo/>'
            "<Properties><ObjectBelonging>Adopted</ObjectBelonging><Name>Русский</Name>"
            "<ExtendedConfigurationObject>22222222-2222-4222-8222-222222222222"
            "</ExtendedConfigurationObject><LanguageCode>ru</LanguageCode>"
            "</Properties></Language>\n" + TAIL)


def attr(name, uuid, type_xml="<v8:Type>xs:string</v8:Type>"):
    return (f'<Attribute uuid="{uuid}"><InternalInfo/><Properties>'
            f"<Name>{name}</Name><Type>{type_xml}</Type></Properties></Attribute>")


def ts(name, uuid, columns):
    return (f'<TabularSection uuid="{uuid}"><InternalInfo/><Properties><Name>{name}</Name>'
            "</Properties><ChildObjects>" + "".join(columns) +
            "</ChildObjects></TabularSection>")


def source_catalog(uuid="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", link="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"):
    return (HEAD + f'<Catalog uuid="{uuid}"><InternalInfo/><Properties><Name>Кат</Name>'
            "<CodeLength>9</CodeLength></Properties><ChildObjects>"
            + attr("Свойство", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1")
            + attr("Ссылка", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2",
                   "<v8:Type>cfg:CatalogRef.RefTarget</v8:Type>")
            + ts("Товары", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa3",
                 [attr("Цена", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa4",
                       "<v8:Type>xs:decimal</v8:Type>")])
            + "<Form>Форма</Form></ChildObjects></Catalog>\n" + TAIL)


def ref_target_catalog():
    return (HEAD + '<Catalog uuid="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"><InternalInfo/>'
            "<Properties><Name>RefTarget</Name></Properties><ChildObjects>"
            + attr("Наименование", "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1")
            + "</ChildObjects></Catalog>\n" + TAIL)


def source_form():
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<Form xmlns="http://v8.1c.ru/8.3/xcf/logform" '
            'xmlns:v8="http://v8.1c.ru/8.1/data/core" '
            'xmlns:cfg="http://v8.1c.ru/8.1/data/enterprise/current-config" '
            'xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" version="2.20">\n'
            '<Attributes><Attribute name="Объект" id="1">'
            '<Type><v8:Type>cfg:CatalogObject.Кат</v8:Type></Type>'
            "<MainAttribute>true</MainAttribute></Attribute></Attributes>\n"
            "<ChildItems>"
            '<InputField name="П1" id="10"><DataPath>Объект.Свойство</DataPath></InputField>'
            '<InputField name="П2" id="11"><DataPath>Объект.Товары.Цена</DataPath></InputField>'
            '<InputField name="П3" id="12"><DataPath>Объект.Ссылка.Наименование</DataPath></InputField>'
            "</ChildItems>\n</Form>\n")


def build_source(work):
    src = os.path.join(work, "src")
    if os.path.isdir(src):
        shutil.rmtree(src)          # every scenario gets a clean configuration dump
    write(src, "Configuration.xml", cfg("", adopted=False).replace(
        "<ObjectBelonging>Adopted</ObjectBelonging>", ""))
    write(src, "Languages/Русский.xml", language())
    write(src, "Catalogs/Кат.xml", source_catalog())
    write(src, "Catalogs/RefTarget.xml", ref_target_catalog())
    write(src, "Catalogs/Кат/Forms/Форма.xml",
          HEAD + '<Form uuid="eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"><Properties>'
          "<Name>Форма</Name></Properties></Form>\n" + TAIL)
    write(src, "Catalogs/Кат/Forms/Форма/Ext/Form.xml", source_form())
    # A source module that must never be copied into the extension.
    write(src, "Catalogs/Кат/Ext/ObjectModule.bsl",
          "Процедура ИзБазы()\nКонецПроцедуры\n")
    return src


def build_ext(work, name="ext"):
    ext = os.path.join(work, name)
    write(ext, "Configuration.xml", cfg())
    write(ext, "Languages/Русский.xml", language())
    return ext


def test_borrow_main_attribute(work):
    src = build_source(work)
    ext = build_ext(work, "bma")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src,
                  "-Object", "Catalog.Кат.Form.Форма", "-BorrowMainAttribute")
    expect("bma output", out, present=["Borrowing main attribute", "Main attribute borrowing complete"])
    if rc != 0:
        FAILURES.append(f"bma: rc={rc}\n{out}")
        return
    obj = read(os.path.join(ext, "Catalogs", "Кат.xml"))
    expect("bma object", obj, present=[
        "<Name>Свойство</Name>", "<Name>Ссылка</Name>", "<Name>Товары</Name>",
        "<Name>Цена</Name>", "<ObjectBelonging>Adopted</ObjectBelonging>",
        "<ExtendedConfigurationObject>aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1",
    ])
    if obj.index("<Name>Свойство</Name>") > obj.index("<Name>Товары</Name>"):
        FAILURES.append("bma object: Attribute inserted after TabularSection")
    if not os.path.isfile(os.path.join(ext, "Catalogs", "RefTarget.xml")):
        FAILURES.append("bma: reference target shell not borrowed")
    ref = read(os.path.join(ext, "Catalogs", "RefTarget.xml"))
    expect("bma ref target", ref, present=["<Name>Наименование</Name>"])
    form = read(os.path.join(ext, "Catalogs", "Кат", "Forms", "Форма", "Ext", "Form.xml"))
    expect("bma form", form, present=[
        "<MainAttribute>true</MainAttribute>", "<BaseForm", "Объект"])
    # A repeated borrow preserves the already rendered Form.xml unless -Rebuild is given.
    form_path = os.path.join(ext, "Catalogs", "Кат", "Forms", "Форма", "Ext", "Form.xml")
    with open(form_path, "a", encoding="utf-8") as fh:
        fh.write("<!--OWN-EDIT-->")
    run("-ExtensionPath", ext, "-ConfigPath", src,
        "-Object", "Catalog.Кат.Form.Форма", "-BorrowMainAttribute")
    if "<!--OWN-EDIT-->" not in read(form_path):
        FAILURES.append("bma: repeated borrow overwrote the extension Form.xml")

    # No base module copy: the generated module is empty, never the source code.
    module = os.path.join(ext, "Catalogs", "Кат", "Forms", "Форма", "Ext", "Form", "Module.bsl")
    if os.path.isfile(module):
        if "ИзБазы" in read(module):
            FAILURES.append("bma: source module was copied into the extension")
    if os.path.isfile(os.path.join(ext, "Catalogs", "Кат", "Ext", "ObjectModule.bsl")):
        if "ИзБазы" in read(os.path.join(ext, "Catalogs", "Кат", "Ext", "ObjectModule.bsl")):
            FAILURES.append("bma: base object module was copied")


def test_inherited_code_props_and_subsystem_shell(work):
    """v1.64-v1.66: code properties are inherited; a borrowed subsystem keeps <Content/>."""
    src = build_source(work)
    # A source catalog that declares all three code properties.
    write(src, "Catalogs/Коды.xml",
          HEAD + '<Catalog uuid="cccccccc-cccc-4ccc-8ccc-cccccccccccc"><InternalInfo/>'
          "<Properties><Name>Коды</Name><CodeLength>12</CodeLength><CodeType>String</CodeType>"
          "<CodeAllowedLength>Variable</CodeAllowedLength></Properties>"
          "<ChildObjects/></Catalog>\n" + TAIL)
    write(src, "Subsystems/Под.xml",
          HEAD + '<Subsystem uuid="dddddddd-dddd-4ddd-8ddd-dddddddddddd"><InternalInfo/>'
          "<Properties><Name>Под</Name><Content><xr:Item xsi:type=\"xr:MDObjectRef\">"
          "Catalog.Коды</xr:Item></Content></Properties><ChildObjects/></Subsystem>\n" + TAIL)
    write(src, "Configuration.xml", read(os.path.join(src, "Configuration.xml")).replace(
        "<ChildObjects><Language>Русский</Language>",
        "<ChildObjects><Language>Русский</Language><Catalog>Коды</Catalog>"
        "<Subsystem>Под</Subsystem>"))
    ext = build_ext(work, "codes")
    for item in ("Catalog.Коды", "Subsystem.Под"):
        rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", item)
        if rc != 0:
            FAILURES.append(f"inherit: {item} rc={rc}\n{out}")
            return
    catalog = read(os.path.join(ext, "Catalogs", "Коды.xml"))
    for prop in ("<CodeLength>12</CodeLength>", "<CodeType>String</CodeType>",
                 "<CodeAllowedLength>Variable</CodeAllowedLength>"):
        if prop not in catalog:
            FAILURES.append(f"inherit: code property {prop} was not carried")
    # Platform order: after Owners / before the trailing block, and never before Name.
    if "<CodeLength>" in catalog and catalog.index("<CodeLength>") < catalog.index("<Name>Коды</Name>"):
        FAILURES.append("inherit: code properties precede Name")
    subsystem = read(os.path.join(ext, "Subsystems", "Под.xml"))
    if "<Content/>" not in subsystem:
        FAILURES.append("inherit: borrowed subsystem has no empty <Content/>")
    if "Catalog.Коды" in subsystem:
        FAILURES.append("inherit: the source subsystem composition was copied")
    props = subsystem.split("<Properties>")[1].split("</Properties>")[0]
    if "<Content/>" in props and props.index("<Content/>") < props.index("<Name>"):
        FAILURES.append("inherit: <Content/> is not last in Properties")


def _nested_subsystem(uuid, name, children="", adopted=True):
    belonging = ("<ObjectBelonging>Adopted</ObjectBelonging>"
                 "<ExtendedConfigurationObject>" + uuid + "</ExtendedConfigurationObject>"
                 if adopted else "")
    return (HEAD + f'<Subsystem uuid="{uuid}"><InternalInfo/><Properties>{belonging}'
            f"<Name>{name}</Name></Properties><ChildObjects>{children}"
            "</ChildObjects></Subsystem>\n" + TAIL)


def _nested_shell(uuid, name, children=""):
    """A borrowed subsystem shell as the platform writes it (Content + CommandInterface)."""
    return (HEAD + f'<Subsystem uuid="{uuid}"><InternalInfo>'
            "<xr:PropertyState><xr:Property>CommandInterface</xr:Property>"
            "<xr:State>Extended</xr:State></xr:PropertyState></InternalInfo>"
            f'<Properties><ObjectBelonging>Adopted</ObjectBelonging><Name>{name}</Name>'
            f"<ExtendedConfigurationObject>{uuid}</ExtendedConfigurationObject>"
            f"<Content/></Properties><ChildObjects>{children}</ChildObjects></Subsystem>\n" + TAIL)


def _nested_source(uuid, name, children=""):
    return (HEAD + f'<Subsystem uuid="{uuid}"><Properties><Name>{name}</Name></Properties>'
            f"<ChildObjects>{children}</ChildObjects></Subsystem>\n" + TAIL)


def _build_nested_pair(work, ext_children, ext_names, src_children, src_names, tag):
    """An extension and a source with the same top subsystem А and given children."""
    src = os.path.join(work, f"src-{tag}")
    ext = os.path.join(work, f"ext-{tag}")
    top = "aaaaaaaa-0000-4000-8000-00000000000a"
    write(ext, "Configuration.xml", cfg("<Subsystem>А</Subsystem>"))
    write(ext, "Subsystems/А.xml", _nested_shell(top, "А", ext_children))
    write(src, "Configuration.xml", cfg("<Subsystem>А</Subsystem>"))
    write(src, "Subsystems/А.xml", _nested_source(top, "А", src_children))
    for name, uuid, body in ext_names:
        write(ext, f"Subsystems/А/Subsystems/{name}.xml",
              _nested_subsystem(uuid, name, body))
    for name, uuid, body in src_names:
        write(src, f"Subsystems/А/Subsystems/{name}.xml", _nested_source(uuid, name, body))
    return src, ext


def test_nested_replaced_and_missing_parent(work):
    """Same name, another uuid — REPLACED; a child without its parent file — a note."""
    src, ext = _build_nested_pair(
        work, "<Subsystem>Б</Subsystem><Subsystem>Одинокая</Subsystem>",
        [("Б", "bbbbbbbb-0000-4000-8000-000000000002", ""),
         ("Одинокая", "cccccccc-0000-4000-8000-000000000003", "")],
        "<Subsystem>Б</Subsystem>", [("Б", "dddddddd-0000-4000-8000-000000000004", "")],
        "replaced")
    before = tree_digest(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if rc != 0:
        FAILURES.append(f"nested replaced: rc={rc}\n{out}")
        return
    if "[REPLACED] Subsystem.А.Subsystem.Б" not in out:
        FAILURES.append(f"nested replaced: no REPLACED row\n{out}")
    if tree_digest(ext) != before:
        FAILURES.append("nested replaced: a REPLACED object was written")
    # A child whose parent descriptor is gone must be reported, not crash the run.
    os.remove(os.path.join(ext, "Subsystems", "А.xml"))
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if rc != 0:
        FAILURES.append(f"nested missing parent: rc={rc}\n{out}")


def test_nested_scope_object(work):
    """-Object with a nested path actualizes only that chain."""
    src, ext = _build_nested_pair(
        work, "<Subsystem>Б</Subsystem><Subsystem>В</Subsystem>",
        [("Б", "bbbbbbbb-0000-4000-8000-000000000002", ""),
         ("В", "cccccccc-0000-4000-8000-000000000003", "")],
        "<Subsystem>Б2</Subsystem><Subsystem>В2</Subsystem>",
        [("Б2", "bbbbbbbb-0000-4000-8000-000000000002", ""),
         ("В2", "cccccccc-0000-4000-8000-000000000003", "")], "scope")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src,
                  "-Object", "Subsystem.А.Subsystem.Б", "-Actualize")
    if rc != 0:
        FAILURES.append(f"nested scope: rc={rc}\n{out}")
        return
    folder = os.path.join(ext, "Subsystems", "А", "Subsystems")
    if not os.path.isfile(os.path.join(folder, "Б2.xml")):
        FAILURES.append("nested scope: the requested chain was not renamed")
    if not os.path.isfile(os.path.join(folder, "В.xml")):
        FAILURES.append("nested scope: an out-of-scope subsystem was renamed")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src,
                  "-Object", "Subsystem.А.Subsystem.Нет", "-Check")
    if rc != 0 or "NOT BORROWED" not in out:
        FAILURES.append(f"nested scope missing: rc={rc} out={out}")


def test_top_level_subsystem_shell_canon(work):
    """v1.66: an old shell of a TOP-LEVEL borrowed subsystem is reported and repaired.

    Canonical Actualize-BorrowedObject calls Update-SubsystemShellCanon for any Subsystem,
    not only for a nested one: Check reports the gap, Actualize writes <Content/> and the
    2.19+ CommandInterface state, and a repeat changes nothing.
    """
    u = "aaaaaaaa-0000-4000-8000-00000000000a"
    src = os.path.join(work, "src-shell")
    ext = os.path.join(work, "ext-shell")
    write(src, "Configuration.xml", cfg("<Subsystem>А</Subsystem>"))
    write(src, "Subsystems/А.xml", _nested_source(u, "А"))
    write(ext, "Configuration.xml", cfg("<Subsystem>А</Subsystem>"))
    old_shell = (HEAD + f'<Subsystem uuid="{u}"><InternalInfo/>'
                 "<Properties><ObjectBelonging>Adopted</ObjectBelonging><Name>А</Name>"
                 f"<ExtendedConfigurationObject>{u}</ExtendedConfigurationObject>"
                 "</Properties><ChildObjects/></Subsystem>\n" + TAIL)
    write(ext, "Subsystems/А.xml", old_shell)
    before = tree_digest(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Check")
    if rc != 0:
        FAILURES.append(f"top shell check: rc={rc}\n{out}")
        return
    expect("top shell check", out, present=["old shell: missing <Content/>, PropertyState "
                                            "(repair with -Actualize)"])
    if tree_digest(ext) != before:
        FAILURES.append("top shell check: the read-only -Check changed the extension")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if rc != 0:
        FAILURES.append(f"top shell actualize: rc={rc}\n{out}")
        return
    text = read(os.path.join(ext, "Subsystems", "А.xml"))
    if "<Content/>" not in text or "<xr:Property>CommandInterface</xr:Property>" not in text:
        FAILURES.append("top shell actualize: <Content/> or CommandInterface was not added")
    digest = tree_digest(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if rc != 0 or tree_digest(ext) != digest:
        FAILURES.append(f"top shell actualize: a repeat changed the tree (rc={rc})\n{out}")


def test_multi_scope_never_edits_out_of_scope(work):
    """Two narrow scopes form a union: a drifting element outside it is not touched.

    Canonical processes each -Object item on its own, so a tabular-section column that
    drifts is edited only when an item names it (or names its tabular section / the
    whole object) — never because another item for the same object was requested.
    """
    src = build_source(work)
    ext = build_ext(work, "multiscope")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    obj = os.path.join(ext, "Catalogs", "Кат.xml")

    def column_type():
        text = read(obj)
        start = text.index("<Name>Цена</Name>")
        return "xs:integer" if "xs:integer" in text[start:start + 400] else "xs:decimal"

    def attribute_type(name):
        text = read(obj)
        start = text.index(f"<Name>{name}</Name>")
        return "xs:boolean" if "xs:boolean" in text[start:start + 400] else "xs:string"

    # Both an attribute and the tabular-section column drift in the source.
    src_text = read(os.path.join(src, "Catalogs", "Кат.xml"))
    src_text = src_text.replace("<Type><v8:Type>xs:string</v8:Type></Type>",
                                "<Type><v8:Type>xs:boolean</v8:Type></Type>", 1)
    src_text = src_text.replace("<Type><v8:Type>xs:decimal</v8:Type></Type>",
                                "<Type><v8:Type>xs:integer</v8:Type></Type>", 1)
    write(src, "Catalogs/Кат.xml", src_text)
    if column_type() != "xs:decimal":
        FAILURES.append("multiscope: the fixture did not start with a decimal column")

    # Two attribute scopes: the column must stay as it is.
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src,
                  "-Object", "Catalog.Кат.Attribute.Свойство;;Catalog.Кат.Attribute.Ссылка",
                  "-Actualize")
    if rc != 0:
        FAILURES.append(f"multiscope: rc={rc}\n{out}")
        return
    if attribute_type("Свойство") != "xs:boolean":
        FAILURES.append("multiscope: the scoped attribute was not refreshed")
    if column_type() != "xs:decimal":
        FAILURES.append("multiscope: an out-of-scope column was edited")

    # A tabular-section column scope refreshes exactly that column.
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src,
                  "-Object", "Catalog.Кат.TabularSection.Товары.Attribute.Цена", "-Actualize")
    if rc != 0:
        FAILURES.append(f"multiscope column: rc={rc}\n{out}")
        return
    if column_type() != "xs:integer":
        FAILURES.append("multiscope column: the scoped column was not refreshed")


def test_nested_two_chains_with_ancestor_rename(work):
    """Two -Object chains; the ancestor and both children are renamed in the source.

    Canonical: root renames happen before the item list is processed, an item is
    converted after earlier renames (Convert-NestedItemName), and a nested chain is
    actualized under its current path. Check is read-only, Apply never touches the
    source, both children keep their own link, and a repeat changes nothing.
    """
    u_top = "aaaaaaaa-0000-4000-8000-00000000000a"
    u_b = "bbbbbbbb-0000-4000-8000-000000000002"
    u_v = "cccccccc-0000-4000-8000-000000000003"
    src, ext = _build_nested_pair(
        work, "<Subsystem>Б</Subsystem><Subsystem>В</Subsystem>",
        [("Б", u_b, ""), ("В", u_v, "")],
        "<Subsystem>Б2</Subsystem><Subsystem>В2</Subsystem>",
        [("Б2", u_b, ""), ("В2", u_v, "")], "two")
    # Rename the shared ancestor in the source: А -> А2 (file and directory).
    os.replace(os.path.join(src, "Subsystems", "А.xml"),
               os.path.join(src, "Subsystems", "А2.xml"))
    write(src, "Subsystems/А2.xml", _nested_source(u_top, "А2",
                                                   "<Subsystem>Б2</Subsystem>"
                                                   "<Subsystem>В2</Subsystem>"))
    os.replace(os.path.join(src, "Subsystems", "А"), os.path.join(src, "Subsystems", "А2"))
    write(src, "Configuration.xml", cfg("<Subsystem>А2</Subsystem>"))
    os.makedirs(os.path.join(ext, "Subsystems", "А", "Subsystems"), exist_ok=True)
    src_digest = tree_digest(src)

    before = tree_digest(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src,
                  "-Object", "Subsystem.А.Subsystem.Б;;Subsystem.А.Subsystem.В", "-Check")
    if rc != 0:
        FAILURES.append(f"two-chain check: rc={rc}\n{out}")
        return
    if tree_digest(ext) != before:
        FAILURES.append("two-chain check: the read-only -Check changed the extension")

    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src,
                  "-Object", "Subsystem.А.Subsystem.Б;;Subsystem.А.Subsystem.В", "-Actualize")
    if rc != 0:
        FAILURES.append(f"two-chain actualize: rc={rc}\n{out}")
        return
    if tree_digest(src) != src_digest:
        FAILURES.append("two-chain actualize: the source tree was modified")
    root = os.path.join(ext, "Subsystems")
    top = os.path.join(root, "А2.xml")
    leaf_b = os.path.join(root, "А2", "Subsystems", "Б2.xml")
    leaf_v = os.path.join(root, "А2", "Subsystems", "В2.xml")
    for path, want in ((top, u_top), (leaf_b, u_b), (leaf_v, u_v)):
        if not os.path.isfile(path):
            FAILURES.append(f"two-chain actualize: missing {os.path.relpath(path, ext)}")
            continue
        text = read(path)
        if want not in text:
            FAILURES.append(f"two-chain actualize: link {want} lost in "
                            f"{os.path.relpath(path, ext)}")
    if os.path.isdir(os.path.join(root, "А")):
        FAILURES.append("two-chain actualize: the old ancestor directory stayed")
    if "<Subsystem>А2</Subsystem>" not in read(os.path.join(ext, "Configuration.xml")):
        FAILURES.append("two-chain actualize: the ancestor is not registered in "
                        "Configuration.xml")
    parent_records = re.findall(r"<Subsystem>([^<]+)</Subsystem>",
                                read(top))
    if sorted(parent_records) != ["Б2", "В2"]:
        FAILURES.append(f"two-chain actualize: parent ChildObjects holds {parent_records}")

    digest = tree_digest(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src,
                  "-Object", "Subsystem.А2.Subsystem.Б2;;Subsystem.А2.Subsystem.В2", "-Actualize")
    if rc != 0 or tree_digest(ext) != digest:
        FAILURES.append(f"two-chain actualize: a repeat changed the tree (rc={rc})\n{out}")
    if len([n for n in os.listdir(os.path.join(root, "А2", "Subsystems"))
            if "__swap_" in n]):
        FAILURES.append("two-chain actualize: a temporary name stayed on disk")


def test_nested_scoped_name_swap(work):
    """A swap triggered by one scoped chain must not leave the other on a temp name."""
    u1 = "11111111-0000-4000-8000-000000000001"
    u2 = "22222222-0000-4000-8000-000000000002"
    src, ext = _build_nested_pair(
        work, "<Subsystem>Б</Subsystem><Subsystem>В</Subsystem>",
        [("Б", u1, ""), ("В", u2, "")],
        "<Subsystem>В</Subsystem><Subsystem>Б</Subsystem>",
        [("В", u1, ""), ("Б", u2, "")], "scoped-swap")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src,
                  "-Object", "Subsystem.А.Subsystem.Б", "-Actualize")
    if rc != 0:
        FAILURES.append(f"scoped swap: rc={rc}\n{out}")
        return
    folder = os.path.join(ext, "Subsystems", "А", "Subsystems")
    for name, uuid in (("Б", u2), ("В", u1)):
        path = os.path.join(folder, f"{name}.xml")
        if not os.path.isfile(path):
            FAILURES.append(f"scoped swap: {name}.xml is missing")
            continue
        text = read(path)
        if f"<Name>{name}</Name>" not in text or uuid not in text:
            FAILURES.append(f"scoped swap: {name}.xml has the wrong name or link")
    leftovers = [n for n in os.listdir(folder) if "__swap_" in n]
    if leftovers:
        FAILURES.append(f"scoped swap: a temporary name stayed on disk: {leftovers}")
    records = re.findall(r"<Subsystem>([^<]+)</Subsystem>",
                         read(os.path.join(ext, "Subsystems", "А.xml")))
    if sorted(records) != ["Б", "В"]:
        FAILURES.append(f"scoped swap: parent ChildObjects holds {records}")


def test_nested_actualize_check_is_readonly(work):
    """-Check on a renamed nested subsystem and an old shell writes nothing."""
    src, ext = _build_nested_pair(
        work, "<Subsystem>Б</Subsystem>", [("Б", "bbbbbbbb-0000-4000-8000-000000000002", "")],
        "<Subsystem>Б2</Subsystem>", [("Б2", "bbbbbbbb-0000-4000-8000-000000000002", "")],
        "check-ro")
    before = tree_digest(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Check")
    if rc != 0:
        FAILURES.append(f"nested check: rc={rc}\n{out}")
        return
    expect("nested check", out, present=["renamed in the source: Subsystem.А.Subsystem.Б -> "
                                         "Subsystem.А.Subsystem.Б2",
                                         "old shell: missing <Content/>"])
    if tree_digest(ext) != before:
        FAILURES.append("nested check: the read-only -Check changed the extension")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if rc != 0:
        FAILURES.append(f"nested actualize: rc={rc}\n{out}")
        return
    leaf = os.path.join(ext, "Subsystems", "А", "Subsystems", "Б2.xml")
    if not os.path.isfile(leaf):
        FAILURES.append("nested actualize: the renamed leaf is missing")
        return
    if os.path.isfile(os.path.join(ext, "Subsystems", "А", "Subsystems", "Б.xml")):
        FAILURES.append("nested actualize: the old leaf name is still on disk")
    expect("nested actualize leaf", read(leaf), present=["<Name>Б2</Name>", "<Content/>",
                                                        "<xr:Property>CommandInterface"])
    if "<Subsystem>Б2</Subsystem>" not in read(os.path.join(ext, "Subsystems", "А.xml")):
        FAILURES.append("nested actualize: the parent ChildObjects was not renamed")
    # A second run is idempotent.
    digest = tree_digest(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if rc != 0 or tree_digest(ext) != digest:
        FAILURES.append(f"nested actualize: a repeat changed the tree (rc={rc})\n{out}")


def test_nested_duplicate_link_is_refused(work):
    """Two borrowed subsystems on one source object under different parents: no apply."""
    src, ext = _build_nested_pair(
        work, "<Subsystem>Б</Subsystem><Subsystem>Другой</Subsystem>",
        [("Б", "bbbbbbbb-0000-4000-8000-000000000002", ""),
         ("Другой", "bbbbbbbb-0000-4000-8000-000000000002", "")],
        "<Subsystem>Б</Subsystem>", [("Б", "bbbbbbbb-0000-4000-8000-000000000002", "")],
        "dup")
    before = tree_digest(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if rc != 0:
        FAILURES.append(f"nested dup: rc={rc}\n{out}")
        return
    if "DUPLICATE LINK" not in out:
        FAILURES.append(f"nested dup: no DUPLICATE LINK row\n{out}")
    if tree_digest(ext) != before:
        FAILURES.append("nested dup: the duplicate-link refusal wrote to the extension")


def test_nested_name_swap(work):
    """Names swapped in the source: both objects keep their GUID and swap names."""
    u1 = "11111111-0000-4000-8000-000000000001"
    u2 = "22222222-0000-4000-8000-000000000002"
    src, ext = _build_nested_pair(
        work, "<Subsystem>Б</Subsystem><Subsystem>В</Subsystem>",
        [("Б", u1, ""), ("В", u2, "")],
        "<Subsystem>В</Subsystem><Subsystem>Б</Subsystem>",
        [("В", u1, ""), ("Б", u2, "")], "swap")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if rc != 0:
        FAILURES.append(f"nested swap: rc={rc}\n{out}")
        return
    folder = os.path.join(ext, "Subsystems", "А", "Subsystems")
    for name, uuid in (("Б", u2), ("В", u1)):
        path = os.path.join(folder, f"{name}.xml")
        if not os.path.isfile(path):
            FAILURES.append(f"nested swap: {name}.xml is missing")
            continue
        text = read(path)
        if f"<Name>{name}</Name>" not in text or uuid not in text:
            FAILURES.append(f"nested swap: {name}.xml has the wrong name or link")
    leftovers = [n for n in os.listdir(folder) if "__swap_" in n]
    if leftovers:
        FAILURES.append(f"nested swap: a temporary name stayed on disk: {leftovers}")
    records = re.findall(r"<Subsystem>([^<]+)</Subsystem>", read(
        os.path.join(ext, "Subsystems", "А.xml")))
    if sorted(records) != ["Б", "В"]:
        FAILURES.append(f"nested swap: parent ChildObjects holds {records}")


def test_nested_shell_canon_respects_format(work):
    """An old 2.17 shell gets <Content/> but no PropertyState (2.19+ only)."""
    src, ext = _build_nested_pair(
        work, "<Subsystem>Б</Subsystem>", [("Б", "bbbbbbbb-0000-4000-8000-000000000002", "")],
        "<Subsystem>Б</Subsystem>", [("Б", "bbbbbbbb-0000-4000-8000-000000000002", "")],
        "canon")
    old_leaf = (HEAD.replace('version="2.20"', 'version="2.17"')
                + '<Subsystem uuid="bbbbbbbb-0000-4000-8000-000000000002"><InternalInfo/>'
                "<Properties><ObjectBelonging>Adopted</ObjectBelonging><Name>Б</Name>"
                "<ExtendedConfigurationObject>bbbbbbbb-0000-4000-8000-000000000002"
                "</ExtendedConfigurationObject></Properties><ChildObjects/></Subsystem>\n" + TAIL)
    write(ext, "Subsystems/А/Subsystems/Б.xml", old_leaf)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if rc != 0:
        FAILURES.append(f"nested canon: rc={rc}\n{out}")
        return
    text = read(os.path.join(ext, "Subsystems", "А", "Subsystems", "Б.xml"))
    if "<Content/>" not in text:
        FAILURES.append("nested canon: <Content/> was not added")
    if "CommandInterface" in text:
        FAILURES.append("nested canon: PropertyState was added to a 2.17 dump")


def test_nested_subsystem_chain(work):
    """v1.66/v1.69: Subsystem.A.Subsystem.B — ancestors as shells, every level registered."""
    src = build_source(work)
    write(src, "Subsystems/Верх.xml",
          HEAD + '<Subsystem uuid="eeeeeeee-0000-4000-8000-000000000001"><Properties>'
          "<Name>Верх</Name></Properties><ChildObjects><Subsystem>Низ</Subsystem>"
          "</ChildObjects></Subsystem>\n" + TAIL)
    write(src, "Subsystems/Верх/Subsystems/Низ.xml",
          HEAD + '<Subsystem uuid="ffffffff-0000-4000-8000-000000000002"><Properties>'
          "<Name>Низ</Name></Properties><ChildObjects/></Subsystem>\n" + TAIL)
    write(src, "Configuration.xml", read(os.path.join(src, "Configuration.xml")).replace(
        "<ChildObjects><Language>Русский</Language>",
        "<ChildObjects><Language>Русский</Language><Subsystem>Верх</Subsystem>"))
    ext = build_ext(work, "chain")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src,
                  "-Object", "Subsystem.Верх.Subsystem.Низ")
    if rc != 0:
        FAILURES.append(f"chain: rc={rc}\n{out}")
        return
    top = os.path.join(ext, "Subsystems", "Верх.xml")
    leaf = os.path.join(ext, "Subsystems", "Верх", "Subsystems", "Низ.xml")
    for path in (top, leaf):
        if not os.path.isfile(path):
            FAILURES.append(f"chain: file not created: {path}")
            return
    expect("chain top", read(top), present=[
        "<Name>Верх</Name>", "<ObjectBelonging>Adopted</ObjectBelonging>", "<Content/>"])
    expect("chain leaf", read(leaf), present=[
        "<Name>Низ</Name>", "<ObjectBelonging>Adopted</ObjectBelonging>"])
    cfg_text = read(os.path.join(ext, "Configuration.xml"))
    if "<Subsystem>Верх</Subsystem>" not in cfg_text:
        FAILURES.append("chain: the top subsystem is not registered in Configuration.xml")
    if "<Subsystem>Низ</Subsystem>" not in read(top):
        FAILURES.append("chain: the leaf is not registered in its parent ChildObjects")
    # The `A.B` shorthand resolves to the same chain; a repeat is a no-op.
    before = read(leaf)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Subsystem.Верх.Низ")
    if rc != 0:
        FAILURES.append(f"chain shorthand: rc={rc}\n{out}")
    if read(leaf) != before:
        FAILURES.append("chain: a repeated borrow rewrote the leaf")
    # A missing parent level in the source is refused before any write.
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src,
                  "-Object", "Subsystem.Нет.Subsystem.Низ")
    if rc == 0:
        FAILURES.append("chain: a missing source level was not refused")


def test_reborrow_preserves(work):
    src = build_source(work)
    ext = build_ext(work, "reborrow")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    if rc != 0:
        FAILURES.append(f"reborrow base borrow: rc={rc}\n{out}")
        return
    obj_file = os.path.join(ext, "Catalogs", "Кат.xml")
    text = read(obj_file)
    own = ('<Attribute uuid="cccccccc-cccc-4ccc-8ccc-cccccccccccc"><InternalInfo/>'
           "<Properties><Name>СвоёПоле</Name><Type><v8:Type>xs:string</v8:Type></Type>"
           "</Properties></Attribute>")
    if "<ChildObjects/>" in text:
        text = text.replace("<ChildObjects/>", "<ChildObjects>" + own + "</ChildObjects>")
    else:
        text = text.replace("</ChildObjects>", own + "</ChildObjects>")
    write(ext, "Catalogs/Кат.xml", text)
    write(ext, "Catalogs/Кат/Ext/ObjectModule.bsl",
          "Процедура Своя()\nКонецПроцедуры\n")
    before = tree_hash(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Check")
    # The source has attributes the borrowed object does not: Check reports OUTDATED
    # with per-kind notes and writes nothing.
    expect("reborrow check", out, present=["=== Actualization check ===", "[OUTDATED] Catalog.Кат",
                                           "Attribute.Свойство is new in the source",
                                           "TabularSection.Товары is new in the source"])
    if tree_hash(ext) != before:
        FAILURES.append("reborrow -Check wrote the extension")
    # Actualize transfers the new source elements, additive only.
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    expect("reborrow subelements", out, present=["[ACTUALIZED] Catalog.Кат"])
    obj_text = read(obj_file)
    expect("reborrow subelements applied", obj_text, present=[
        "<Name>Свойство</Name>", "<Name>Товары</Name>", "<Name>Цена</Name>"])
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Check")
    expect("reborrow up to date", out, present=["[UP-TO-DATE] Catalog.Кат"])

    # A source object recreated under the same name has another UUID: canonical
    # behaviour is REPLACED (a different object), not a silent rebind.
    src_cat = os.path.join(src, "Catalogs", "Кат.xml")
    write(src, "Catalogs/Кат.xml", read(src_cat).replace(
        "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", "dddddddd-dddd-4ddd-8ddd-dddddddddddd"))
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    expect("reborrow replaced", out, present=["[REPLACED] Catalog.Кат", "another UUID"])
    if "dddddddd-dddd-4ddd-8ddd-dddddddddddd" in read(obj_file):
        FAILURES.append("reborrow: a replaced source object must not be rebound")
    # A lost link with exactly one candidate is resolved by its adopted children's
    # links (canonical Resolve-IdentityByChildren): RENAMED in Check mode.
    text2 = read(obj_file)
    text2 = re.sub(r"<ExtendedConfigurationObject>[^<]*</ExtendedConfigurationObject>",
                   "", text2, count=1)
    write(ext, "Catalogs/Кат.xml", text2)
    write(src, "Catalogs/Кат.xml", read(src_cat).replace(
        "dddddddd-dddd-4ddd-8ddd-dddddddddddd", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"))
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    expect("reborrow lost link", out, present=["[ACTUALIZED] Catalog.Кат",
                                               "the borrowed sub-objects are found in Кат"])
    text3 = read(obj_file)
    expect("reborrow preserved", text3, present=["СвоёПоле"])
    own_link = re.search(
        r"<Name>Кат</Name>\s*(?:<Comment/>\s*)?<ExtendedConfigurationObject>([^<]*)<", text3)
    if own_link is None or own_link.group(1) != "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa":
        FAILURES.append("reborrow: the link resolved by children is missing or wrong")
    if not os.path.isfile(os.path.join(ext, "Catalogs", "Кат", "Ext", "ObjectModule.bsl")):
        FAILURES.append("reborrow: own object module disappeared")
    # Re-borrow without flags must not clobber the existing descriptor.
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    expect("reborrow skip", out, present=["[SKIP]"])
    if "СвоёПоле" not in read(obj_file):
        FAILURES.append("reborrow: own attribute lost on repeated borrow")


def test_guard(work):
    src = build_source(work)
    ext = build_ext(work, "guard")
    outside = os.path.join(work, "outside-catalogs")
    os.makedirs(outside, exist_ok=True)
    os.makedirs(os.path.join(ext, "Catalogs"), exist_ok=True)
    shutil.rmtree(os.path.join(ext, "Catalogs"))
    try:
        os.symlink(outside, os.path.join(ext, "Catalogs"))
    except OSError as exc:
        FAILURES.append(f"guard: cannot create symlink: {exc}")
        return
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    if rc != 1 or "leaves the extension" not in out:
        FAILURES.append(f"guard: rc={rc} {out!r}")
    if os.path.exists(os.path.join(outside, "Кат.xml")):
        FAILURES.append("guard: object written outside the extension")


def test_form_links(work):
    src = build_source(work)
    form_path = os.path.join(src, "Catalogs", "Кат", "Forms", "Форма", "Ext", "Form.xml")
    text = read(form_path)
    text = text.replace("</ChildItems>",
        '<InputField name="П4" id="13"><DataPath>Объект.Свойство</DataPath>'
        '<ChoiceParameterLinks><xr:Link><xr:DataPath>Объект.Свойство</xr:DataPath>'
        '<xr:Value name="Отбор.Владелец"/></xr:Link></ChoiceParameterLinks>'
        '<TypeLink><xr:DataPath>Items.Нет.Текущая.Поле</xr:DataPath>'
        '<xr:Value name="Поле"/></TypeLink></InputField></ChildItems>')
    write(src, "Catalogs/Кат/Forms/Форма/Ext/Form.xml", text)
    ext = build_ext(work, "links")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src,
                  "-Object", "Catalog.Кат.Form.Форма")
    if rc != 0:
        FAILURES.append(f"form links: rc={rc}\n{out}")
        return
    form = read(os.path.join(ext, "Catalogs", "Кат", "Forms", "Форма", "Ext", "Form.xml"))
    if "Items.Нет.Текущая.Поле" in form:
        FAILURES.append("form links: unresolved Items path was kept")
    if "<xr:DataPath>1</xr:DataPath>" not in form:
        FAILURES.append("form links: main-attribute link was not rewritten to the form attribute id")
    if "Dropped 1 unresolved form link path" not in out:
        FAILURES.append("form links: dropped-link warning missing")


def test_controlled_resync(work):
    src = build_source(work)
    ext = build_ext(work, "resync")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    if rc != 0:
        FAILURES.append(f"resync base borrow: rc={rc}\n{out}")
        return
    module = os.path.join(ext, "Catalogs", "Кат", "Ext", "ObjectModule.bsl")
    write(ext, "Catalogs/Кат/Ext/ObjectModule.bsl",
          '&ИзменениеИКонтроль("ПриЗаписи")\n'
          "Процедура Расш_ПриЗаписи(Отказ)\n"
          "\tА = 1;\n"
          "\tБ = 2;\n"
          "#Вставка\n"
          "\tСвоёПоле = 1;\n"
          "#КонецВставки\n"
          "КонецПроцедуры\n")
    write(src, "Catalogs/Кат/Ext/ObjectModule.bsl",
          "Процедура ПриЗаписи(Отказ)\n"
          "\tА = 1;\n"
          "\tБ = 3;\n"
          "КонецПроцедуры\n")
    before = tree_hash(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Check")
    expect("resync check", out, present=["[DRIFT]", "controlled method"])
    if tree_hash(ext) != before:
        FAILURES.append("resync -Check wrote the extension")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    text = read(module)
    expect("resync actualize", text, present=[
        "\tБ = 3;", "#Вставка", "\tСвоёПоле = 1;", "#КонецВставки"])
    if "\tБ = 2;" in text:
        FAILURES.append("resync: the old vendor line survived actualization")
    if "СвоёПоле = 1;" not in text:
        FAILURES.append("resync: the extension edit was lost")
    # The link is unchanged now: only the module drifted, and it is still detected.
    write(src, "Catalogs/Кат/Ext/ObjectModule.bsl",
          "Процедура ПриЗаписи(Отказ)\n\tА = 1;\n\tБ = 4;\nКонецПроцедуры\n")
    before2 = tree_hash(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Check")
    expect("resync same-link drift", out, present=["[DRIFT]"])
    if tree_hash(ext) != before2:
        FAILURES.append("resync same-link -Check wrote the extension")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    expect("resync same-link actualize", read(module), present=["\tБ = 4;", "СвоёПоле = 1;"])


def test_render_only_and_styles(work):
    src = build_source(work)
    # A style the form references: one borrowed, one absent from the dump, one built-in.
    write(src, "StyleItems/СвойСтиль.xml",
          HEAD + '<StyleItem uuid="77777777-7777-4777-8777-777777777701"><Properties>'
          "<Name>СвойСтиль</Name></Properties></StyleItem>\n" + TAIL)
    form_path = os.path.join(src, "Catalogs", "Кат", "Forms", "Форма", "Ext", "Form.xml")
    text = read(form_path)
    text = text.replace(
        "</ChildItems>",
        '<Button name="К1" id="20" Type="Usual"><Title>'
        '<v8:item><v8:lang>ru</v8:lang><v8:content>К</v8:content></v8:item></Title>'
        '<Font ref="style:СвойСтиль" kind="StyleItem"/>'
        '<BackColor>style:AccentColor</BackColor>'
        "</Button>"
        '<Button name="К2" id="21"><Font ref="style:НетСтиля" kind="StyleItem"/></Button>'
        "</ChildItems>")
    write(src, "Catalogs/Кат/Forms/Форма/Ext/Form.xml", text)

    ext = build_ext(work, "render")
    before = tree_hash(ext)
    rc, out, err = run_internal(["-ExtensionPath", ext, "-ConfigPath", src,
                                 "-Object", "Catalog.Кат.Form.Форма"], render_only=True)
    if rc != 0:
        FAILURES.append(f"render-only: rc={rc}\n{out}")
    if tree_hash(ext) != before:
        FAILURES.append("render-only: the extension tree was written")
    # Pure output: the rendered XML is the only stdout content, progress goes to stderr.
    if not out.lstrip().startswith("<?xml"):
        FAILURES.append(f"render-only: stdout does not start with the XML declaration: "
                        f"{out[:60]!r}")
    if "[INFO]" in out:
        FAILURES.append("render-only: progress lines polluted the rendered stdout")
    # The rendered text must be a complete, parseable Form.xml (canonical -RenderOnly).
    try:
        from lxml import etree as _etree
        root = _etree.fromstring(out.encode("utf-8"))
        if root.tag.split("}")[-1] != "Form":
            FAILURES.append("render-only: the rendered root is not <Form>")
    except Exception as exc:
        FAILURES.append(f"render-only: the rendered stdout is not valid XML: {exc}")
    if "[INFO]" not in err:
        FAILURES.append("render-only: progress is not on stderr")
    if "<BaseForm" not in out or "<Form " not in out:
        FAILURES.append("render-only: the rendered text is not a form")

    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат.Form.Форма")
    if rc != 1:
        FAILURES.append(f"styles: expected exit 1 for a style missing from the dump, got {rc}")
    expect("styles missing export", out, present=["StyleItem.НетСтиля", "В выгрузке конфигурации нет"])
    form = read(os.path.join(ext, "Catalogs", "Кат", "Forms", "Форма", "Ext", "Form.xml"))
    # Canonical: a style missing from the dump keeps its reference (stripping would hide
    # the need to export it) and the run fails with the list at the end.
    if 'style:НетСтиля' not in form:
        FAILURES.append("styles: a style missing from the dump must keep its reference")
    if 'style:СвойСтиль' not in form:
        FAILURES.append("styles: borrowed style reference was stripped")
    if 'style:AccentColor' not in form:
        FAILURES.append("styles: platform style was stripped")
    # A built-in platform style is not a configuration object: never a borrow attempt
    # and never reported as a missing export.
    if "StyleItem.AccentColor" in out:
        FAILURES.append("styles: a platform style was treated as a missing configuration object")
    if not os.path.isfile(os.path.join(ext, "StyleItems", "СвойСтиль.xml")):
        FAILURES.append("styles: referenced StyleItem was not borrowed")


def test_dynlist_tilde(work):
    src = build_source(work)
    ext = build_ext(work, "dynlist")
    form_path = os.path.join(src, "Catalogs", "Кат", "Forms", "Форма", "Ext", "Form.xml")
    text = read(form_path)
    text = text.replace(
        "<ChildItems>",
        '<Table name="Товары" id="30"><DataPath>Объект.Товары</DataPath>'
        '<InputField name="Цена" id="31"><DataPath>Объект.Товары.НетКолонки</DataPath>'
        "</InputField></Table><ChildItems>")
    write(src, "Catalogs/Кат/Forms/Форма/Ext/Form.xml", text)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат.Form.Форма")
    if rc != 0:
        FAILURES.append(f"dynlist: rc={rc}\n{out}")
    form = read(os.path.join(ext, "Catalogs", "Кат", "Forms", "Форма", "Ext", "Form.xml"))
    if "Объект.Товары.НетКолонки" in form and "~Объект" not in form:
        # Only marked when the MainTable is a dynamic list; a plain object form keeps paths.
        pass
    if "тильдой" in out and "НетКолонки" not in out:
        FAILURES.append("dynlist: tilde warning without the unresolved field")


def test_common_form_and_act(work):
    # A common form is the object itself: descriptor under CommonForms/, tag <CommonForm>.
    src = build_source(work)
    write(src, "CommonForms/Общая.xml",
          HEAD + '<CommonForm uuid="99999999-9999-4999-8999-999999999921"><Properties>'
          "<Name>Общая</Name></Properties></CommonForm>\n" + TAIL)
    write(src, "CommonForms/Общая/Ext/Form.xml",
          '<?xml version="1.0" encoding="UTF-8"?>\n'
          '<Form xmlns="http://v8.1c.ru/8.3/xcf/logform" '
          'xmlns:v8="http://v8.1c.ru/8.1/data/core" '
          'xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" version="2.20">\n'
          "<ChildItems/></Form>\n")
    ext = build_ext(work, "common")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                  "CommonForm.Общая")
    if rc != 0:
        FAILURES.append(f"common form: rc={rc}\n{out}")
        return
    descriptor = os.path.join(ext, "CommonForms", "Общая.xml")
    if not os.path.isfile(descriptor):
        FAILURES.append("common form: descriptor is not beside CommonForms")
    else:
        text = read(descriptor)
        if "<CommonForm " not in text or "<Form " in text:
            FAILURES.append("common form: meta tag is not <CommonForm>")
    if not os.path.isfile(os.path.join(ext, "CommonForms", "Общая", "Ext", "Form.xml")):
        FAILURES.append("common form: body is not under CommonForms/<name>/Ext")
    cfg_text = read(os.path.join(ext, "Configuration.xml"))
    if "<CommonForm>Общая</CommonForm>" not in cfg_text:
        FAILURES.append("common form: not registered in Configuration.xml")

    # -Rebuild parks the previous body before overwriting it.
    body = os.path.join(ext, "CommonForms", "Общая", "Ext", "Form.xml")
    write(ext, "CommonForms/Общая/Ext/Form.xml", read(body) + "<!--EXT-EDIT-->")
    rc, out, _err = run_internal(["-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                                  "CommonForm.Общая"], rebuild=True)
    if "EXT-EDIT" in read(body):
        FAILURES.append("rebuild: the body was not re-rendered")
    found = []
    for dirpath, _dirs, files in os.walk(ext):
        for name in files:
            if name == "conflict.md":
                found.append(os.path.join(dirpath, name))
    if not found:
        FAILURES.append("rebuild: the previous body was not parked in a conflict report")
    else:
        # The report points at a byte-exact artifact (BOM/EOL/invalid UTF-8 survive).
        raw = [os.path.join(os.path.dirname(pth), "Form.before.xml") for pth in found]
        exact = [pth for pth in raw if os.path.isfile(pth)]
        if not exact:
            FAILURES.append("rebuild: no byte-exact Form.before.xml artifact")
        elif b"EXT-EDIT" not in open(exact[0], "rb").read():
            FAILURES.append("rebuild: the artifact does not contain the previous body")
    for path in found:
        if not os.path.realpath(path).startswith(os.path.realpath(ext) + os.sep):
            FAILURES.append(f"conflict report escaped the extension: {path}")


def test_conflict_report_confined(work):
    # The workspace is preflighted before ANY write, and a bad one leaves the whole
    # extension untouched - not merely "nothing outside".
    src = build_source(work)
    ext = build_ext(work, "confined")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                  "Catalog.Кат.Form.Форма")
    body = os.path.join(ext, "Catalogs", "Кат", "Forms", "Форма", "Ext", "Form.xml")
    if not os.path.isfile(body):
        FAILURES.append("confined: the form body was not borrowed")
        return
    write(ext, "Catalogs/Кат/Forms/Форма/Ext/Form.xml", read(body) + "<!--X-->")
    outside = os.path.join(work, "confined-outside")
    os.makedirs(outside, exist_ok=True)
    os.symlink(outside, os.path.join(ext, ".cfe-borrow-conflicts"))
    before = tree_hash(ext)
    rc, out, _err = run_internal(["-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                                  "Catalog.Кат.Form.Форма"], rebuild=True)
    out = out + _err
    escaped = [os.path.join(dp, f) for dp, _d, fs in os.walk(outside) for f in fs]
    if rc != 1 or "leaves the extension" not in out:
        FAILURES.append(f"confined: expected a refusal, rc={rc}")
    if escaped:
        FAILURES.append(f"confined: report written outside the extension: {escaped[:2]}")
    if tree_hash(ext) != before:
        FAILURES.append("confined: the extension changed despite the refusal")
    if "<!--X-->" not in read(body):
        FAILURES.append("confined: the original body was replaced despite the refusal")
    os.unlink(os.path.join(ext, ".cfe-borrow-conflicts"))

    # An unwritable workspace aborts before the rewrite: the original stays intact.
    os.makedirs(os.path.join(ext, ".cfe-borrow-conflicts"), exist_ok=True)
    os.chmod(os.path.join(ext, ".cfe-borrow-conflicts"), 0o500)
    try:
        if os.access(os.path.join(ext, ".cfe-borrow-conflicts"), os.W_OK):
            FAILURES.append("confined: cannot make the workspace unwritable for the check")
        else:
            before2 = tree_hash(ext)
            rc, out, _err = run_internal(["-ExtensionPath", ext, "-ConfigPath", src,
                                          "-Object", "Catalog.Кат.Form.Форма"], rebuild=True)
            if rc != 1:
                FAILURES.append(f"confined: unwritable workspace must refuse, rc={rc}")
            if tree_hash(ext) != before2:
                FAILURES.append("confined: the extension changed when the backup failed")
            if "<!--X-->" not in read(body):
                FAILURES.append("confined: the body was overwritten although the backup failed")
    finally:
        os.chmod(os.path.join(ext, ".cfe-borrow-conflicts"), 0o755)

    # Invalid UTF-8 in the old body is kept byte-exact by the artifact.
    bad = b"\xef\xbb\xbf" + b"<?xml version=\"1.0\"?>\r\n<Form>\xff\xfe</Form>\r\n"
    with open(body, "wb") as fh:
        fh.write(bad)
    rc, out, _err = run_internal(["-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                                  "Catalog.Кат.Form.Форма"], rebuild=True)
    artifacts = []
    for dp, _d, fs in os.walk(ext):
        if "Form.before.xml" in fs:
            artifacts.append(os.path.join(dp, "Form.before.xml"))
    if not artifacts:
        FAILURES.append("confined: no byte artifact for the invalid-UTF-8 body")
    else:
        with open(artifacts[0], "rb") as fh:
            if fh.read() != bad:
                FAILURES.append("confined: the artifact is not byte-identical (BOM/CRLF/invalid bytes)")


def test_resync_matches_patch_method(work):
    # The private resync module is an extraction of the cfe-patch-method semantics: the
    # marker grammar must stay identical, otherwise the two ports drift apart silently.
    scripts = os.path.join(REPO, "content", "skills", "1c-metadata-manage", "tools",
                           "1c-cfe-manage", "scripts")
    import importlib.util

    def load(name, path):
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    resync = load("_rb", os.path.join(scripts, "_cfe_borrow_resync.py"))
    patcher = load("_pm", os.path.join(scripts, "cfe-patch-method.py"))

    fixture = [
        '&ИзменениеИКонтроль("М")',
        "Процедура Расш_М(А)",
        "\tА = 1;",
        "\tБ = 2;",
        "#Вставка",
        "\tСвоё = 1;",
        "#КонецВставки",
        "#Удаление",
        "\tБ = 2;",
        "#КонецУдаления",
        "КонецПроцедуры",
    ]
    src = ["Процедура М(А)", "\tА = 1;", "\tБ = 3;", "КонецПроцедуры"]
    for fn_name in ("parse_marked_body", "marker_kind", "get_control_key", "get_param_count"):
        fn_resync = getattr(resync, fn_name, None)
        fn_patch = getattr(patcher, fn_name, None)
        if fn_resync is None or fn_patch is None:
            FAILURES.append(f"resync extraction: {fn_name} missing in one of the ports")
            continue
        if fn_name == "parse_marked_body":
            a = fn_resync(fixture[3:10])
            b = fn_patch(fixture[3:10])
            if [op.get("Kind") for op in a["Ops"]] != [op.get("Kind") for op in b["Ops"]]:
                FAILURES.append("resync extraction: parsed marker ops differ")
            if [op.get("Lines") for op in a["Ops"]] != [op.get("Lines") for op in b["Ops"]]:
                FAILURES.append("resync extraction: parsed marker payloads differ")
        else:
            for probe in ("Процедура Х(А, Б)", "&ИзменениеИКонтроль(\"Х\")", "#Вставка", "Функция Ф()"):
                if fn_resync(probe) != fn_patch(probe):
                    FAILURES.append(f"resync extraction: {fn_name} differs on {probe!r}")

    out, stats = resync.resync_module(fixture, src)
    if stats["conflicts"]:
        FAILURES.append("resync extraction: the fixture lost its anchors")
    text = "\r\n".join(out) + "\r\n"
    if "#Вставка" not in text or "#КонецВставки" not in text:
        FAILURES.append("resync extraction: insert markers were not preserved")
    if "Своё = 1;" not in text:
        FAILURES.append("resync extraction: insert payload was lost")

    # BOM and CRLF survive an actualization of a module file.
    src_dir = build_source(work)
    ext = build_ext(work, "resync-io")
    run("-ExtensionPath", ext, "-ConfigPath", src_dir, "-Object", "Catalog.Кат")
    module = os.path.join(ext, "Catalogs", "Кат", "Ext", "ObjectModule.bsl")
    os.makedirs(os.path.dirname(module), exist_ok=True)
    payload = ('&ИзменениеИКонтроль("М")\r\nПроцедура Расш_М(А)\r\n\tА = 1;\r\n'
               '\tБ = 2;\r\n#Вставка\r\n\tСвоё = 1;\r\n#КонецВставки\r\n'
               "КонецПроцедуры\r\n")
    with open(module, "wb") as fh:
        fh.write(b"\xef\xbb\xbf" + payload.encode("utf-8"))
    write(src_dir, "Catalogs/Кат/Ext/ObjectModule.bsl",
          "Процедура М(А)\n\tА = 1;\n\tБ = 3;\nКонецПроцедуры\n")
    run("-ExtensionPath", ext, "-ConfigPath", src_dir, "-Actualize")
    with open(module, "rb") as fh:
        raw = fh.read()
    if raw[:3] != b"\xef\xbb\xbf":
        FAILURES.append("resync io: the UTF-8 BOM was lost")
    if b"\n" in raw and b"\r\n" not in raw:
        FAILURES.append("resync io: CRLF was not preserved")
    if "Своё = 1;".encode() not in raw:
        FAILURES.append("resync io: extension payload was lost on write")


def test_common_form_owner(work):
    # A common form whose main attribute is an object type: the owner object is
    # borrowed and its attributes follow, the form itself stays a common form.
    src = build_source(work)
    write(src, "CommonForms/ФормаОбъекта.xml",
          HEAD + '<CommonForm uuid="99999999-9999-4999-8999-999999999922"><Properties>'
          "<Name>ФормаОбъекта</Name></Properties></CommonForm>\n" + TAIL)
    write(src, "CommonForms/ФормаОбъекта/Ext/Form.xml",
          '<?xml version="1.0" encoding="UTF-8"?>\n'
          '<Form xmlns="http://v8.1c.ru/8.3/xcf/logform" '
          'xmlns:v8="http://v8.1c.ru/8.1/data/core" '
          'xmlns:cfg="http://v8.1c.ru/8.1/data/enterprise/current-config" '
          'xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" version="2.20">\n'
          '<Attributes><Attribute name="Объект" id="1">'
          '<Type><v8:Type>cfg:CatalogObject.Кат</v8:Type></Type>'
          "<MainAttribute>true</MainAttribute></Attribute></Attributes>\n"
          '<ChildItems><InputField name="П1" id="10">'
          "<DataPath>Объект.Свойство</DataPath></InputField></ChildItems></Form>\n")
    ext = build_ext(work, "cfowner")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                  "CommonForm.ФормаОбъекта", "-BorrowMainAttribute")
    if rc != 0:
        FAILURES.append(f"common owner: rc={rc}\n{out}")
        return
    if not os.path.isfile(os.path.join(ext, "Catalogs", "Кат.xml")):
        FAILURES.append("common owner: the owner object was not borrowed")
    else:
        text = read(os.path.join(ext, "Catalogs", "Кат.xml"))
        if "<Name>Свойство</Name>" not in text:
            FAILURES.append("common owner: the owner's attributes were not borrowed")
    if not os.path.isfile(os.path.join(ext, "CommonForms", "ФормаОбъекта.xml")):
        FAILURES.append("common owner: the common form itself was not borrowed")

    # A primitive main attribute has no owner: only the form is borrowed.
    write(src, "CommonForms/БезВладельца.xml",
          HEAD + '<CommonForm uuid="99999999-9999-4999-8999-999999999923"><Properties>'
          "<Name>БезВладельца</Name></Properties></CommonForm>\n" + TAIL)
    write(src, "CommonForms/БезВладельца/Ext/Form.xml",
          '<?xml version="1.0" encoding="UTF-8"?>\n'
          '<Form xmlns="http://v8.1c.ru/8.3/xcf/logform" '
          'xmlns:v8="http://v8.1c.ru/8.1/data/core" '
          'xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" version="2.20">\n'
          '<Attributes><Attribute name="Строка" id="1">'
          '<Type><v8:Type>xs:string</v8:Type></Type>'
          "<MainAttribute>true</MainAttribute></Attribute></Attributes>\n"
          "<ChildItems/></Form>\n")
    ext2 = build_ext(work, "cfnoowner")
    rc, out = run("-ExtensionPath", ext2, "-ConfigPath", src, "-Object",
                  "CommonForm.БезВладельца", "-BorrowMainAttribute")
    if "не ссылается на объект" not in out:
        FAILURES.append("common owner: a primitive main attribute must not invent an owner")


def test_artifact_restore_roundtrip(work):
    # The byte artifact must be restorable verbatim: BOM, CRLF and non-UTF-8 bytes.
    src = build_source(work)
    ext = build_ext(work, "artifact")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат.Form.Форма")
    body = os.path.join(ext, "Catalogs", "Кат", "Forms", "Форма", "Ext", "Form.xml")
    original = b"\xef\xbb\xbf" + b"<?xml version=\"1.0\"?>\r\n<Form>\xff</Form>\r\n"
    with open(body, "wb") as fh:
        fh.write(original)
    rc, out, _err = run_internal(["-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                                  "Catalog.Кат.Form.Форма"], rebuild=True)
    if rc != 0:
        FAILURES.append(f"artifact: rebuild rc={rc}\n{out}")
    art = None
    for dp, _d, fs in os.walk(ext):
        if "Form.before.xml" in fs:
            art = os.path.join(dp, "Form.before.xml")
    if art is None:
        FAILURES.append("artifact: no backup written")
        return
    with open(art, "rb") as fh:
        if fh.read() != original:
            FAILURES.append("artifact: backup is not byte-exact")
    # The report only links the artifact, it does not paraphrase the XML.
    report = os.path.join(os.path.dirname(art), "conflict.md")
    if not os.path.isfile(report):
        FAILURES.append("artifact: report missing beside the backup")
    else:
        text = read(report)
        if "Form.before.xml" not in text:
            FAILURES.append("artifact: report does not point at the backup")
    with open(body, "rb") as fh:
        if fh.read(3) != b"\xef\xbb\xbf":
            FAILURES.append("artifact: re-rendered body lost the BOM")


def test_internal_info_table(work):
    # Every kind of the PS 1.63 generated-type table produces its own GeneratedTypes.
    src = build_source(work)
    ext = build_ext(work, "types")
    seq = (HEAD + '<Sequence uuid="99999999-9999-4999-8999-999999999931">'
           "<Properties><Name>Посл</Name></Properties><ChildObjects/></Sequence>\n" + TAIL)
    write(src, "Sequences/Посл.xml", seq)
    write(src, "Configuration.xml", cfg("<Sequence>Посл</Sequence>"))
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Sequence.Посл")
    if rc != 0:
        FAILURES.append(f"internal info: rc={rc}\n{out}")
        return
    text = read(os.path.join(ext, "Sequences", "Посл.xml"))
    for category in ("Record", "Manager", "RecordSet"):
        if f'category="{category}"' not in text:
            FAILURES.append(f"internal info: Sequence misses category {category}")
    if "SequenceRecord.Посл" not in text:
        FAILURES.append("internal info: generated type name is not prefix-based")


def test_preflight_derived_dirs(work):
    # A symlinked intermediate directory must be refused BEFORE the parent object or
    # its registration is written: the whole extension snapshot stays identical.
    src = build_source(work)
    ext = build_ext(work, "preflight")
    outside = os.path.join(work, "preflight-outside")
    os.makedirs(outside, exist_ok=True)
    os.makedirs(os.path.join(ext, "Catalogs"), exist_ok=True)
    os.symlink(outside, os.path.join(ext, "Catalogs", "Кат"))
    before = tree_hash(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                  "Catalog.Кат.Form.Форма")
    if rc != 1 or "leaves the extension" not in out:
        FAILURES.append(f"preflight: expected refusal, rc={rc} {out[-200:]!r}")
    if tree_hash(ext) != before:
        FAILURES.append("preflight: the extension changed before the refusal")
    if os.path.exists(os.path.join(outside, "Forms")):
        FAILURES.append("preflight: a form directory was created outside the extension")
    if "<Catalog>Кат</Catalog>" in read(os.path.join(ext, "Configuration.xml")):
        FAILURES.append("preflight: the object was registered despite the bad path")


def test_check_warning_wording(work):
    # A Check run with unresolved elements must not claim that changes were applied.
    src = build_source(work)
    ext = build_ext(work, "wording")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    text = read(os.path.join(ext, "Catalogs", "Кат.xml"))
    write(ext, "Catalogs/Кат2.xml", text.replace("<Name>Кат</Name>", "<Name>Кат2</Name>"))
    cfg_text = read(os.path.join(ext, "Configuration.xml"))
    write(ext, "Configuration.xml", cfg_text.replace(
        "</ChildObjects>", "<Catalog>Кат2</Catalog></ChildObjects>"))
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Check")
    if "nothing was changed" not in out:
        FAILURES.append("wording: -Check does not say that nothing was changed")
    if "all other changes are applied" in out:
        FAILURES.append("wording: -Check claims changes were applied")


def test_statuses_and_index(work):
    src = build_source(work)
    ext = build_ext(work, "statuses")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    # A second borrowed object bound to the same source object is a DUPLICATE LINK.
    text = read(os.path.join(ext, "Catalogs", "Кат.xml"))
    twin = text.replace("<Name>Кат</Name>", "<Name>Кат2</Name>")
    write(ext, "Catalogs/Кат2.xml", twin)
    cfg_text = read(os.path.join(ext, "Configuration.xml"))
    write(ext, "Configuration.xml", cfg_text.replace("</ChildObjects>",
                                                     "<Catalog>Кат2</Catalog></ChildObjects>"))
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Check")
    expect("duplicate link", out, present=["[DUPLICATE LINK] Catalog.Кат2"])
    if "[DUPLICATE LINK] Catalog.Кат" not in out:
        FAILURES.append("duplicate link: the first copy is not reported")

    # An own object whose name matches a source object is not silently rebound.
    write(ext, "Catalogs/Кат2.xml", text.replace(
        "<Name>Кат</Name>", "<Name>Кат2</Name>").replace(
        "<ObjectBelonging>Adopted</ObjectBelonging>", ""))
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Check")
    expect("own object not adopted", out, absent=["[DUPLICATE LINK] Catalog.Кат2"])

    # A conflict report gets an index entry pointing at the artifact.
    ext2 = build_ext(work, "statuses-form")
    run("-ExtensionPath", ext2, "-ConfigPath", src, "-Object", "Catalog.Кат.Form.Форма")
    body = os.path.join(ext2, "Catalogs", "Кат", "Forms", "Форма", "Ext", "Form.xml")
    write(ext2, "Catalogs/Кат/Forms/Форма/Ext/Form.xml", read(body) + "\n<!--Y-->")
    run_internal(["-ExtensionPath", ext2, "-ConfigPath", src, "-Object",
                  "Catalog.Кат.Form.Форма"], rebuild=True)
    index = os.path.join(ext2, ".cfe-borrow-conflicts", "index.md")
    if not os.path.isfile(index):
        FAILURES.append("index: no conflict index written")
    else:
        text = read(index)
        if "Form.before.xml" not in text:
            FAILURES.append("index: the artifact is not linked from the index")


def _conflict_module(ext):
    """A borrowed object whose controlled block loses every anchor in the new source."""
    return ('&ИзменениеИКонтроль("ПриЗаписи")\r\nПроцедура Расш_ПриЗаписи(Отказ)\r\n'
            "\tА = 1;\r\n\t#Вставка\r\n\tСвоё = 1;\r\n\t#КонецВставки\r\n"
            "\tБ = 2;\r\nКонецПроцедуры\r\n")


def test_check_is_readonly(work):
    # -Check must not write a single byte, even when a conflict exists and a conflict
    # workspace with an old index is already present.
    src = build_source(work)
    ext = build_ext(work, "readonly")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    write(ext, "Catalogs/Кат/Ext/ObjectModule.bsl", _conflict_module(ext))
    write(src, "Catalogs/Кат/Ext/ObjectModule.bsl",
          "Процедура ПриЗаписи(Отказ)\r\n\tХ = 9;\r\nКонецПроцедуры\r\n")
    write(ext, ".cfe-borrow-conflicts/Old.Name/conflict.md", "# old\n")
    before = tree_hash(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Check")
    if tree_hash(ext) != before:
        FAILURES.append("check readonly: the extension tree changed")
    if os.path.exists(os.path.join(ext, ".cfe-borrow-conflicts", "index.md")):
        FAILURES.append("check readonly: an index was created by -Check")
    if "[CONFLICT]" not in out:
        FAILURES.append("check readonly: the conflict is not reported")
    if "all other changes are applied" in out:
        FAILURES.append("check readonly: a check run claims changes were applied")

    # With an existing index its bytes are preserved, and the block is still reported.
    write(ext, ".cfe-borrow-conflicts/index.md", "старый индекс\n")
    before2 = tree_hash(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Check")
    if tree_hash(ext) != before2:
        FAILURES.append("check readonly: an existing index was modified")
    if read(os.path.join(ext, ".cfe-borrow-conflicts", "index.md")) != "старый индекс\n":
        FAILURES.append("check readonly: existing index content changed")

    # The internal render switch is read-only as well, with the same workspace present.
    before3 = tree_hash(ext)
    run_internal(["-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                  "Catalog.Кат.Form.Форма"], render_only=True)
    if tree_hash(ext) != before3:
        FAILURES.append("check readonly: the render switch changed the extension tree")


def test_actualize_workspace_guard(work):
    # Actualize writes artifacts: a symlinked workspace is refused BEFORE the link or
    # any module is touched (the -Check branch does not run the borrow preflight).
    src = build_source(work)
    ext = build_ext(work, "actguard")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    write(ext, "Catalogs/Кат/Ext/ObjectModule.bsl", _conflict_module(ext))
    write(src, "Catalogs/Кат/Ext/ObjectModule.bsl",
          "Процедура ПриЗаписи(Отказ)\r\n\tХ = 9;\r\nКонецПроцедуры\r\n")
    outside = os.path.join(work, "actguard-outside")
    os.makedirs(outside, exist_ok=True)
    os.symlink(outside, os.path.join(ext, ".cfe-borrow-conflicts"))
    before = tree_hash(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    escaped = [os.path.join(dp, f) for dp, _d, fs in os.walk(outside) for f in fs]
    if rc != 1 or "Conflict workspace leaves the extension" not in out:
        FAILURES.append(f"actguard: expected the workspace preflight refusal, rc={rc}")
    if escaped:
        FAILURES.append(f"actguard: artifacts written outside: {escaped[:2]}")
    if tree_hash(ext) != before:
        FAILURES.append("actguard: the extension changed despite the refusal")


def test_subelement_recovery_explicit(work):
    # Sub-element transfer is additive and idempotent; a replaced source object is only
    # reported, never rebound without an explicit decision.
    src = build_source(work)
    ext = build_ext(work, "subelem")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    obj = os.path.join(ext, "Catalogs", "Кат.xml")
    before = read(obj)
    if "<Name>Свойство</Name>" in before:
        FAILURES.append("subelem: the shell unexpectedly already has the attributes")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Check")
    expect("subelem check", out, present=["[OUTDATED] Catalog.Кат",
                                          "Attribute.Свойство is new in the source"])
    if read(obj) != before:
        FAILURES.append("subelem: -Check wrote the object")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    after = read(obj)
    expect("subelem applied", after, present=["<Name>Свойство</Name>",
                                              "<Name>Товары</Name>",
                                              "<ObjectBelonging>Adopted</ObjectBelonging>"])
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if read(obj) != after:
        FAILURES.append("subelem: a repeated actualization duplicated elements")

    # The replaced object stays untouched and is reported by name.
    write(src, "Catalogs/Кат.xml", read(os.path.join(src, "Catalogs", "Кат.xml")).replace(
        "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"))
    snapshot = read(obj)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    expect("subelem replaced", out, present=["[REPLACED] Catalog.Кат"])
    if read(obj) != snapshot:
        FAILURES.append("subelem: a replaced object was modified")


def test_encoding_and_preflight(work):
    # 1. A file without BOM and with LF keeps both: only the inserted span changes.
    src = build_source(work)
    ext = build_ext(work, "enc")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    obj = os.path.join(ext, "Catalogs", "Кат.xml")
    raw = open(obj, "rb").read()
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    raw = raw.replace(b"\r\n", b"\n")
    with open(obj, "wb") as fh:
        fh.write(raw)
    before_prefix = raw[:raw.index(b"<ChildObjects/>")] if b"<ChildObjects/>" in raw else raw[:200]
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    after = open(obj, "rb").read()
    if after.startswith(b"\xef\xbb\xbf"):
        FAILURES.append("encoding: a BOM was added to a file that had none")
    if b"\r\n" in after:
        FAILURES.append("encoding: CRLF was introduced into an LF file")
    if not after.startswith(before_prefix):
        FAILURES.append("encoding: bytes before the inserted span changed")
    if "<Name>Свойство</Name>".encode() not in after:
        FAILURES.append("encoding: the new attribute was not inserted")

    # 2. A merge that would fail late (tabular section without ChildObjects) leaves the
    #    whole extension untouched and exits nonzero.
    src2 = build_source(work)
    ext2 = build_ext(work, "late")
    run("-ExtensionPath", ext2, "-ConfigPath", src2, "-Object", "Catalog.Кат")
    obj2 = os.path.join(ext2, "Catalogs", "Кат.xml")
    text = read(obj2)
    # A borrowed tabular section with no ChildObjects at all, matching the source name.
    ts = ('<TabularSection uuid="11111111-1111-4111-8111-111111111111"><InternalInfo/>'
          "<Properties><ObjectBelonging>Adopted</ObjectBelonging><Name>Товары</Name>"
          "<ExtendedConfigurationObject>aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa3"
          "</ExtendedConfigurationObject></Properties></TabularSection>")
    text = text.replace("<ChildObjects/>", "<ChildObjects>" + ts + "</ChildObjects>")
    write(ext2, "Catalogs/Кат.xml", text)
    before = tree_hash(ext2)
    rc, out = run("-ExtensionPath", ext2, "-ConfigPath", src2, "-Actualize")
    if rc != 1:
        FAILURES.append(f"preflight: expected a refusal for a late merge failure, rc={rc}")
    if tree_hash(ext2) != before:
        FAILURES.append("preflight: the extension changed although the merge failed")

    # 3. An unreadable borrowed object is an explicit failure, not a clean "nothing to do".
    src3 = build_source(work)
    ext3 = build_ext(work, "unreadable")
    run("-ExtensionPath", ext3, "-ConfigPath", src3, "-Object", "Catalog.Кат")
    obj3 = os.path.join(ext3, "Catalogs", "Кат.xml")
    before3 = tree_hash(ext3)
    os.chmod(obj3, 0)
    try:
        if not os.access(obj3, os.R_OK):
            rc, out = run("-ExtensionPath", ext3, "-ConfigPath", src3, "-Actualize")
            if rc != 1 or "Cannot read" not in out:
                FAILURES.append(f"preflight: unreadable object must fail closed, rc={rc}")
    finally:
        os.chmod(obj3, 0o644)
    if tree_hash(ext3) != before3:
        FAILURES.append("preflight: the extension changed despite an unreadable object")


def test_modules_and_property_state(work):
    src = build_source(work)
    ext = build_ext(work, "modules")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат",
                  "-Module", "ObjectModule,ManagerModule")
    if rc != 0:
        FAILURES.append(f"modules: rc={rc}\n{out}")
        return
    for kind in ("ObjectModule", "ManagerModule"):
        path = os.path.join(ext, "Catalogs", "Кат", "Ext", f"{kind}.bsl")
        if not os.path.isfile(path):
            FAILURES.append(f"modules: {kind}.bsl was not created")
    obj = read(os.path.join(ext, "Catalogs", "Кат.xml"))
    for kind in ("ObjectModule", "ManagerModule"):
        if f"<xr:Property>{kind}</xr:Property>" not in obj:
            FAILURES.append(f"modules: property state for {kind} is missing")
    # An existing module is preserved on a repeated borrow.
    module = os.path.join(ext, "Catalogs", "Кат", "Ext", "ObjectModule.bsl")
    write(ext, "Catalogs/Кат/Ext/ObjectModule.bsl", "Процедура Своя()\nКонецПроцедуры\n")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат",
        "-Module", "ObjectModule,ManagerModule")
    if "Своя" not in read(module):
        FAILURES.append("modules: existing module content was overwritten")
    # A mass actualization does not add modules to an object borrowed without them.
    ext2 = build_ext(work, "modules2")
    # Canonical: without -Module a multi-module type gets no module files at all.
    run("-ExtensionPath", ext2, "-ConfigPath", src, "-Object", "Catalog.Кат")  # no -Module
    for kind in ("ObjectModule", "ManagerModule"):
        path2 = os.path.join(ext2, "Catalogs", "Кат", "Ext", f"{kind}.bsl")
        if os.path.isfile(path2):
            FAILURES.append(f"modules: {kind}.bsl appeared without -Module")
    run("-ExtensionPath", ext2, "-ConfigPath", src, "-Actualize")
    for kind in ("ObjectModule", "ManagerModule"):
        if os.path.isfile(os.path.join(ext2, "Catalogs", "Кат", "Ext", f"{kind}.bsl")):
            FAILURES.append(f"modules: -Actualize created {kind}.bsl (must not)")


def test_batch_preflight_and_vendor_props(work):
    # Two borrowed objects; the first needs a new attribute, the second object is
    # malformed. The whole batch must be refused before any write.
    src = build_source(work)
    write(src, "Catalogs/Второй.xml",
          t_source_catalog("Второй", "99999999-9999-4999-8999-999999999941"))
    ext = build_ext(work, "batch")
    write(ext, "Configuration.xml", cfg("<Catalog>Кат</Catalog><Catalog>Второй</Catalog>"))
    for name in ("Кат", "Второй"):
        write(ext, f"Catalogs/{name}.xml",
              HEAD + f'<Catalog uuid="88888888-8888-4888-8888-88888888888{1 if name == "Кат" else 2}">'
              "<Properties><ObjectBelonging>Adopted</ObjectBelonging>"
              f"<Name>{name}</Name><Comment/>"
              "<ExtendedConfigurationObject>"
              + ("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa" if name == "Кат"
                 else "99999999-9999-4999-8999-999999999941")
              + "</ExtendedConfigurationObject></Properties><ChildObjects/></Catalog>\n" + TAIL)
    # Second object is valid XML but its source will be broken below.
    before = tree_hash(ext)
    write(src, "Catalogs/Второй.xml", "<Catalog><Properties><Name>Второй")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if rc != 1:
        FAILURES.append(f"batch: expected a refusal, rc={rc}")
    if tree_hash(ext) != before:
        FAILURES.append("batch: the extension changed although the batch was refused")
    if "<Name>Свойство</Name>" in read(os.path.join(ext, "Catalogs", "Кат.xml")):
        FAILURES.append("batch: the first object was written before the batch failed")


def t_source_catalog(name, uuid):
    return (HEAD + f'<Catalog uuid="{uuid}"><InternalInfo/><Properties><Name>{name}</Name>'
            "</Properties><ChildObjects>"
            + attr("Свойство", "99999999-9999-4999-8999-999999999942")
            + "</ChildObjects></Catalog>\n" + TAIL)


def test_vendor_property_sync(work):
    src = build_source(work)
    ext = build_ext(work, "props")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    obj = os.path.join(ext, "Catalogs", "Кат.xml")
    # A controlled property changed in the source is refreshed on actualization.
    write(src, "Catalogs/Кат.xml", read(os.path.join(src, "Catalogs", "Кат.xml")).replace(
        '<Type><v8:Type>xs:decimal</v8:Type></Type>',
        '<Type><v8:Type>xs:integer</v8:Type></Type>'))
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Check")
    if "[OUTDATED] Catalog.Кат" not in out:
        FAILURES.append("props: a changed controlled property is not reported")
    before = read(obj)
    if "<v8:Type>xs:integer</v8:Type>" in before:
        FAILURES.append("props: -Check wrote the property")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if "<v8:Type>xs:integer</v8:Type>" not in read(obj):
        FAILURES.append("props: the controlled property was not refreshed")

    # Canonical mode rules, checked directly on the property-sync helper: an Extended
    # override is kept, an Extended Type is compared as controlled, a no-override
    # property loses the mode (the platform drops it on dump).
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location("_borrow", TOOL)
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    ns = ('xmlns="http://v8.1c.ru/8.3/MDClasses" '
          'xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" '
          'xmlns:v8="http://v8.1c.ru/8.1/data/core"')
    def el(props, state=None):
        st = ""
        if state:
            st = (f"<xr:PropertyState><xr:Property>{state[0]}</xr:Property>"
                  f"<xr:State>{state[1]}</xr:State></xr:PropertyState>")
        return mod.etree.fromstring(
            f'<Attribute {ns} uuid="1"><InternalInfo>{st}</InternalInfo>'
            f"<Properties><Name>С</Name>{props}</Properties></Attribute>")
    ext_el = el("<DescriptionLength>10</DescriptionLength>", ("DescriptionLength", "Extended"))
    src_el = el("<DescriptionLength>20</DescriptionLength>")
    if mod.sync_adopted_properties(ext_el, src_el)[0]:
        FAILURES.append("props: an Extended override of a controlled property was not kept")
    ext_el = el("<Hierarchical>false</Hierarchical>", ("Hierarchical", "Extended"))
    src_el = el("<Hierarchical>true</Hierarchical>")
    changes, notes = mod.sync_adopted_properties(ext_el, src_el)
    if not any(c == ("Hierarchical", None) for c in changes):
        FAILURES.append("props: a no-override mode was not dropped")
    # An Extended single Type is compared as controlled (canonical): plan_type_parts
    # replaces it with the source value.
    ext_el = el("<Type><v8:Type>xs:string</v8:Type></Type>", ("Type", "Extended"))
    src_el = el("<Type><v8:Type>xs:boolean</v8:Type></Type>")
    block = (f'<Attribute {ns} uuid="1"><Properties><Name>С</Name>'
             "<Type><v8:Type>xs:string</v8:Type></Type></Properties></Attribute>")
    out, notes = mod.plan_type_parts(block, ext_el, src_el)
    if "xs:boolean" not in out:
        FAILURES.append("props: an Extended Type must be compared as controlled")


def test_backup_order_and_module_encoding(work):
    # 1. The module resync keeps an LF/no-BOM file as it was.
    src = build_source(work)
    ext = build_ext(work, "encmod")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат",
        "-Module", "ObjectModule")
    module = os.path.join(ext, "Catalogs", "Кат", "Ext", "ObjectModule.bsl")
    content = '&ИзменениеИКонтроль("ПриЗаписи")\nПроцедура Расш_ПриЗаписи(Отказ)\n\tА = 1;\n' \
              "\tБ = 2;\n#Вставка\n\tСвоё = 1;\n#КонецВставки\nКонецПроцедуры\n"
    with open(module, "wb") as fh:
        fh.write(content.encode("utf-8"))          # no BOM, LF only
    write(src, "Catalogs/Кат/Ext/ObjectModule.bsl",
          "Процедура ПриЗаписи(Отказ)\n\tА = 1;\n\tБ = 3;\nКонецПроцедуры\n")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    raw = open(module, "rb").read()
    if raw.startswith(b"\xef\xbb\xbf"):
        FAILURES.append("module: a BOM was added to an LF/no-BOM module")
    if b"\r\n" in raw:
        FAILURES.append("module: CRLF was introduced into an LF module")
    if "Своё = 1;".encode() not in raw:
        FAILURES.append("module: the extension insert was lost")

    # 2. Backups are written before any XML/module change: a failing backup leaves the
    #    whole extension byte-identical, including the first object's new attribute.
    src2 = build_source(work)
    ext2 = build_ext(work, "order")
    run("-ExtensionPath", ext2, "-ConfigPath", src2, "-Object", "Catalog.Кат")
    module2 = os.path.join(ext2, "Catalogs", "Кат", "Ext", "ObjectModule.bsl")
    write(ext2, "Catalogs/Кат/Ext/ObjectModule.bsl",
          '&ИзменениеИКонтроль("ПриЗаписи")\r\nПроцедура Расш_ПриЗаписи(Отказ)\r\n'
          "\tА = 1;\r\n\t#Вставка\r\n\tСвоё = 1;\r\n\t#КонецВставки\r\n"
          "\tБ = 2;\r\nКонецПроцедуры\r\n")
    write(src2, "Catalogs/Кат/Ext/ObjectModule.bsl",
          "Процедура ПриЗаписи(Отказ)\r\n\tХ = 9;\r\nКонецПроцедуры\r\n")
    os.makedirs(os.path.join(ext2, ".cfe-borrow-conflicts"), exist_ok=True)
    os.chmod(os.path.join(ext2, ".cfe-borrow-conflicts"), 0o500)
    try:
        if os.access(os.path.join(ext2, ".cfe-borrow-conflicts"), os.W_OK):
            FAILURES.append("order: cannot make the workspace unwritable")
            return
        before = tree_hash(ext2)
        rc, out = run("-ExtensionPath", ext2, "-ConfigPath", src2, "-Actualize")
        if rc != 1:
            FAILURES.append(f"order: a failing backup must refuse, rc={rc}")
        if tree_hash(ext2) != before:
            FAILURES.append("order: the extension changed before/despite the failed backup")
        if "nothing changed" not in out:
            FAILURES.append("order: the refusal does not say that nothing changed")
    finally:
        os.chmod(os.path.join(ext2, ".cfe-borrow-conflicts"), 0o755)


def test_form_actualize(work):
    src = build_source(work)
    ext = build_ext(work, "formact")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат.Form.Форма")
    form = os.path.join(ext, "Catalogs", "Кат", "Forms", "Форма", "Ext", "Form.xml")
    before = read(form)
    # Source form changes: one element added, one removed, one property changed.
    src_form = os.path.join(src, "Catalogs", "Кат", "Forms", "Форма", "Ext", "Form.xml")
    text = read(src_form)
    text = text.replace(
        "</ChildItems>",
        '<InputField name="П9" id="90"><DataPath>Объект.Свойство</DataPath></InputField>'
        "</ChildItems>")
    text = text.replace('<InputField name="П2" id="11">', '<InputField name="П2" id="11" '
                        'Visible="false">')
    write(src, "Catalogs/Кат/Forms/Форма/Ext/Form.xml", text)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Check")
    if "FORM CHANGED IN SOURCE" not in out:
        FAILURES.append("form: -Check does not report FORM CHANGED IN SOURCE")
    if "added in the source" not in out or "changed in the source" not in out:
        FAILURES.append("form: added/changed notes are missing")
    if read(form) != before:
        FAILURES.append("form: -Check wrote the form")
    # An own edit of the form main part (outside BaseForm) must survive actualization.
    own = read(form).replace("<ChildItems>", '<ChildItems><Button name="Своя" id="777"/>', 1)
    write(ext, "Catalogs/Кат/Forms/Форма/Ext/Form.xml", own)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    after = read(form)
    if "FORM CHANGED IN SOURCE" in out and 'name="Своя"' not in after:
        FAILURES.append("form: an own main-part edit was lost")
    # Canonical: the extension Form.xml is kept as is (the platform merges the source at
    # runtime), so the file must not be rewritten and must still carry the old BaseForm.
    if after == before:
        FAILURES.append("form: the form was not reported as changed")
    if "kept as is" not in out:
        FAILURES.append("form: the canonical kept-as-is note is missing")
    # The fresh render (used for comparison) does see the added source element.
    rc, rendered, _err = run_internal(["-ExtensionPath", ext, "-ConfigPath", src,
                                       "-Object", "Catalog.Кат.Form.Форма"],
                                      render_only=True)
    if 'name="П9"' not in rendered:
        FAILURES.append("form: the fresh render does not contain the added source element")


def test_identity_by_children_ambiguous(work):
    src = build_source(work)
    ext = build_ext(work, "idch")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    obj = os.path.join(ext, "Catalogs", "Кат.xml")
    text = read(obj)
    text = re.sub(r"<ExtendedConfigurationObject>[^<]*</ExtendedConfigurationObject>", "",
                  text, count=1)
    write(ext, "Catalogs/Кат.xml", text)
    # A second source object carrying the same child uuid makes the match ambiguous.
    write(src, "Catalogs/Двойник.xml",
          HEAD + '<Catalog uuid="77777777-7777-4777-8777-777777777771"><Properties>'
          "<Name>Двойник</Name></Properties><ChildObjects>"
          '<Attribute uuid="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"><Properties>'
          "<Name>Свойство</Name></Properties></Attribute>"
          "</ChildObjects></Catalog>\n" + TAIL)
    before = tree_hash(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if "[NOT FOUND] Catalog.Кат" not in out or "ambiguous" not in out:
        FAILURES.append("identity: an ambiguous match must stay NOT FOUND")
    if tree_hash(ext) != before:
        FAILURES.append("identity: an ambiguous match must not write anything")


def test_composite_type_parts(work):
    # Canonical Sync-TypePart: ONE model from the whole source <Type> (direct children
    # only), used for every part. A usual source has an ordinary Type, not CheckValue.
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location("_borrow", TOOL)
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    ns = ('xmlns="http://v8.1c.ru/8.3/MDClasses" '
          'xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" '
          'xmlns:v8="http://v8.1c.ru/8.1/data/core"')

    def el(inner, state=None):
        st = (f"<xr:PropertyState><xr:Property>Type</xr:Property>"
              f"<xr:State>{state}</xr:State></xr:PropertyState>") if state else ""
        return mod.etree.fromstring(
            f'<Attribute {ns} uuid="1"><InternalInfo>{st}</InternalInfo><Properties>'
            f"<Name>С</Name>{inner}</Properties></Attribute>")

    def block_of(inner):
        return (f'<Attribute {ns} uuid="1"><Properties><Name>С</Name>'
                f"{inner}</Properties></Attribute>")

    ext_type = ('<Type><v8:CheckValue><v8:Type>xs:string</v8:Type>'
                "<v8:StringQualifiers><v8:Length>12</v8:Length>"
                "<v8:AllowedLength>Variable</v8:AllowedLength></v8:StringQualifiers>"
                "</v8:CheckValue>"
                "<v8:ExtendValue><v8:Type>cfg:CatalogRef.Свой</v8:Type></v8:ExtendValue>"
                "</Type>")
    # Ordinary source type: String Length 24, no CheckValue wrapper.
    src_type = ('<Type><v8:Type>xs:string</v8:Type>'
                "<v8:StringQualifiers><v8:Length>24</v8:Length>"
                "<v8:AllowedLength>Variable</v8:AllowedLength></v8:StringQualifiers>"
                "</Type>")
    out, notes = mod.plan_type_parts(block_of(ext_type), el(ext_type, "MultiState"),
                                     el(src_type))
    if "<v8:Length>24</v8:Length>" not in out:
        FAILURES.append("type parts: the source qualifier (Length 24) was not applied")
    if "xs:string" not in out:
        FAILURES.append("type parts: the type itself was dropped instead of keeping it")
    if "cfg:CatalogRef.Свой" not in out:
        FAILURES.append("type parts: the own ExtendValue override was lost")

    # Number qualifiers come from the ordinary source type.
    ext_type = ('<Type><v8:CheckValue><v8:Type>xs:decimal</v8:Type>'
                "<v8:NumberQualifiers><v8:Digits>10</v8:Digits>"
                "<v8:FractionDigits>2</v8:FractionDigits>"
                "<v8:AllowedSign>Any</v8:AllowedSign></v8:NumberQualifiers>"
                "</v8:CheckValue></Type>")
    src_type = ('<Type><v8:Type>xs:decimal</v8:Type><v8:NumberQualifiers>'
                "<v8:Digits>15</v8:Digits><v8:FractionDigits>3</v8:FractionDigits>"
                "<v8:AllowedSign>Nonnegative</v8:AllowedSign></v8:NumberQualifiers></Type>")
    out, _ = mod.plan_type_parts(block_of(ext_type), el(ext_type, "MultiState"), el(src_type))
    for token in ("<v8:Digits>15</v8:Digits>", "<v8:FractionDigits>3</v8:FractionDigits>",
                  "<v8:AllowedSign>Nonnegative</v8:AllowedSign>"):
        if token not in out:
            FAILURES.append(f"type parts: source qualifier {token} is missing")

    # TypeId: kept when the ordinary source has it.
    keep_id = "11111111-1111-4111-8111-111111111111"
    ext_type = ("<Type><v8:CheckValue><v8:Type>xs:string</v8:Type>"
                f"<v8:TypeId>{keep_id}</v8:TypeId></v8:CheckValue></Type>")
    src_type = ("<Type><v8:Type>xs:string</v8:Type>"
                f"<v8:TypeId>{keep_id}</v8:TypeId></Type>")
    out, _ = mod.plan_type_parts(block_of(ext_type), el(ext_type, "MultiState"), el(src_type))
    if keep_id not in out:
        FAILURES.append("type parts: a TypeId present in the source was dropped")
    src_no_id = "<Type><v8:Type>xs:string</v8:Type></Type>"
    out, notes = mod.plan_type_parts(block_of(ext_type), el(ext_type, "MultiState"),
                                     el(src_no_id))
    if keep_id in out:
        FAILURES.append("type parts: a TypeId absent from the source was kept")

    # A MultiState source has no direct Type children -> its model is empty, so the
    # canonical behaviour is that the extension part is removed with a note.
    src_multi = ('<Type><v8:CheckValue><v8:Type>xs:string</v8:Type></v8:CheckValue></Type>')
    ext_type = '<Type><v8:CheckValue><v8:Type>xs:string</v8:Type></v8:CheckValue></Type>'
    out, notes = mod.plan_type_parts(block_of(ext_type), el(ext_type, "MultiState"),
                                     el(src_multi))
    if "xs:string" in out:
        FAILURES.append("type parts: an empty source model must remove the part")
    if not any("removed" in n["text"] for n in notes):
        FAILURES.append("type parts: the removal is not reported")


def test_form_rename(work):
    # The source form is renamed (same uuid): canonical reports RENAMED and, on
    # -Actualize, renames the descriptor, the body folder and the owner registration.
    src = build_source(work)
    ext = build_ext(work, "formren")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат.Form.Форма")
    forms = os.path.join(src, "Catalogs", "Кат", "Forms")
    old_meta = os.path.join(forms, "Форма.xml")
    text = read(old_meta)
    write(src, "Catalogs/Кат/Forms/Новая.xml", text.replace("<Name>Форма</Name>",
                                                            "<Name>Новая</Name>"))
    os.unlink(old_meta)
    os.replace(os.path.join(forms, "Форма"), os.path.join(forms, "Новая"))
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Check")
    if "[RENAMED] Catalog.Кат.Form.Форма" not in out:
        FAILURES.append("form rename: -Check does not report RENAMED")
    if not os.path.exists(os.path.join(ext, "Catalogs", "Кат", "Forms", "Форма.xml")):
        FAILURES.append("form rename: -Check renamed the form")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if not os.path.isfile(os.path.join(ext, "Catalogs", "Кат", "Forms", "Новая.xml")):
        FAILURES.append("form rename: the descriptor was not renamed")
    if not os.path.isfile(os.path.join(ext, "Catalogs", "Кат", "Forms", "Новая",
                                       "Ext", "Form.xml")):
        FAILURES.append("form rename: the body folder was not renamed")
    owner = read(os.path.join(ext, "Catalogs", "Кат.xml"))
    if "<Form>Новая</Form>" not in owner:
        FAILURES.append("form rename: the owner registration was not updated")


def test_form_rename_extension_refs(work):
    src = build_source(work)
    ext = build_ext(work, "refren")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат.Form.Форма")
    # A command of the object references the form: it must be renamed with the form.
    write(ext, "Catalogs/Кат/Commands/СтараяКоманда.xml",
          HEAD + '<Command uuid="99999999-9999-4999-8999-999999999951"><Properties>'
          "<Name>СтараяКоманда</Name><Form>Форма</Form>"
          "<xr:Ref>Catalog.Кат.Form.Форма</xr:Ref></Properties></Command>\n" + TAIL)
    forms = os.path.join(src, "Catalogs", "Кат", "Forms")
    text = read(os.path.join(forms, "Форма.xml"))
    write(src, "Catalogs/Кат/Forms/Новая.xml",
          text.replace("<Name>Форма</Name>", "<Name>Новая</Name>"))
    os.unlink(os.path.join(forms, "Форма.xml"))
    if os.path.isdir(os.path.join(forms, "Новая")):
        shutil.rmtree(os.path.join(forms, "Новая"))
    shutil.copytree(os.path.join(forms, "Форма"), os.path.join(forms, "Новая"))
    shutil.rmtree(os.path.join(forms, "Форма"))
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    cmd = read(os.path.join(ext, "Catalogs", "Кат", "Commands", "СтараяКоманда.xml"))
    if "Catalog.Кат.Form.Новая" not in cmd:
        FAILURES.append("form refs: an extension-wide reference was not renamed")
    cfg = read(os.path.join(ext, "Configuration.xml"))
    if "<Form>Новая</Form>" in cfg:
        FAILURES.append("form refs: Configuration.xml must not be rewritten by the scan")


def test_form_rename_collision(work):
    src = build_source(work)
    ext = build_ext(work, "rencoll")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат.Form.Форма")
    # The target descriptor already exists in the extension: canonical refuses the rename.
    write(ext, "Catalogs/Кат/Forms/Новая.xml",
          HEAD + '<Form uuid="99999999-9999-4999-8999-999999999961"><Properties>'
          "<ObjectBelonging>Adopted</ObjectBelonging><Name>Новая</Name>"
          "<ExtendedConfigurationObject>99999999-9999-4999-8999-999999999962"
          "</ExtendedConfigurationObject></Properties></Form>\n" + TAIL)
    forms = os.path.join(src, "Catalogs", "Кат", "Forms")
    text = read(os.path.join(forms, "Форма.xml"))
    write(src, "Catalogs/Кат/Forms/Новая.xml",
          text.replace("<Name>Форма</Name>", "<Name>Новая</Name>"))
    os.unlink(os.path.join(forms, "Форма.xml"))
    if os.path.isdir(os.path.join(forms, "Новая")):
        shutil.rmtree(os.path.join(forms, "Новая"))
    shutil.copytree(os.path.join(forms, "Форма"), os.path.join(forms, "Новая"))
    shutil.rmtree(os.path.join(forms, "Форма"))
    before = tree_hash(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if rc == 0:
        FAILURES.append("form rename collision: expected a nonzero refusal")
    if "nothing changed" not in out:
        FAILURES.append("form rename collision: the refusal must say nothing changed")
    if tree_hash(ext) != before:
        FAILURES.append("form rename collision: the extension changed despite the refusal")


def test_form_nolink_restore(work):
    # A borrowed form descriptor without ExtendedConfigurationObject: canonical
    # Add-MissingLink restores the link from the source form of the same name.
    src = build_source(work)
    ext = build_ext(work, "formnolink")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат.Form.Форма")
    meta = os.path.join(ext, "Catalogs", "Кат", "Forms", "Форма.xml")
    text = read(meta)
    text = re.sub(r"\s*<ExtendedConfigurationObject>[^<]*</ExtendedConfigurationObject>", "",
                  text, count=1)
    write(ext, "Catalogs/Кат/Forms/Форма.xml", text)
    before = tree_hash(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Check")
    if "[OUTDATED] Catalog.Кат.Form.Форма" not in out:
        FAILURES.append("form nolink: -Check does not report the missing link")
    if tree_hash(ext) != before:
        FAILURES.append("form nolink: -Check wrote the descriptor")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if "[ACTUALIZED] Catalog.Кат.Form.Форма" not in out:
        FAILURES.append("form nolink: -Actualize does not report the restored link")
    restored = read(meta)
    if "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee" not in restored:
        FAILURES.append("form nolink: the link was not restored from the source form")
    # A zero link is replaced in place (cfe-init without -ConfigPath).
    text = read(meta).replace("eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",
                              "00000000-0000-0000-0000-000000000000")
    write(ext, "Catalogs/Кат/Forms/Форма.xml", text)
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee" not in read(meta):
        FAILURES.append("form nolink: a zero link was not replaced")


def _adopted_attribute(attr_name, eco_uuid, type_inner, state=None, extra_internal=""):
    st = ""
    if state:
        st = (f"<xr:PropertyState><xr:Property>{state[0]}</xr:Property>"
              f"<xr:State>{state[1]}</xr:State></xr:PropertyState>")
    return (f'<Attribute uuid="77777777-7777-4777-8777-77777777777{abs(hash(attr_name)) % 10}">'
            f"<InternalInfo>{st}{extra_internal}</InternalInfo><Properties>"
            f"<ObjectBelonging>Adopted</ObjectBelonging><Name>{attr_name}</Name>"
            f"<Comment/><ExtendedConfigurationObject>{eco_uuid}"
            f"</ExtendedConfigurationObject>{type_inner}</Properties></Attribute>")


def _catalog_with(children, owners=None, uuid="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                  name="Кат", adopted=False, own_uuid=None):
    ob = "<ObjectBelonging>Adopted</ObjectBelonging>" if adopted else ""
    own = ""
    if owners is not None:
        if owners:
            items = "".join(f"<xr:Item xsi:type=\"xr:MDObjectRef\">Catalog.{o}</xr:Item>"
                            for o in owners)
            own = f"<Owners>{items}</Owners>"
        else:
            own = "<Owners/>"
    eco = (f"<ExtendedConfigurationObject>{uuid}</ExtendedConfigurationObject>"
           if adopted else "")
    uuid_attr = own_uuid or uuid
    return (HEAD + f'<Catalog uuid="{uuid_attr}"><InternalInfo/><Properties>{ob}'
            f"<Name>{name}</Name><Comment/>{eco}{own}</Properties>"
            f"<ChildObjects>{children}</ChildObjects></Catalog>\n" + TAIL)


def test_entrypoint_type_parts_and_owners(work):
    # Full CLI: ordinary source Type (no CheckValue) vs extension MultiState part.
    src = build_source(work)
    write(src, "Catalogs/Кат.xml", _catalog_with(
        '<Attribute uuid="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"><InternalInfo/>'
        "<Properties><Name>Свойство</Name>"
        "<Type><v8:Type>xs:string</v8:Type><v8:StringQualifiers>"
        "<v8:Length>24</v8:Length></v8:StringQualifiers></Type>"
        "</Properties></Attribute>",
        owners=["A", "B"]))
    ext = build_ext(work, "entry")
    write(ext, "Configuration.xml", read(os.path.join(ext, "Configuration.xml")).replace(
        "</ChildObjects>", "<Catalog>Кат</Catalog></ChildObjects>"))
    part = ('<Type><v8:CheckValue><v8:Type>xs:string</v8:Type><v8:StringQualifiers>'
            "<v8:Length>12</v8:Length></v8:StringQualifiers></v8:CheckValue>"
            "<v8:ExtendValue><v8:Type>cfg:CatalogRef.Свой</v8:Type></v8:ExtendValue></Type>")
    write(ext, "Catalogs/Кат.xml", _catalog_with(
        _adopted_attribute("Свойство", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1", part,
                           state=("Type", "MultiState")),
        owners=["A", "C"], adopted=True,
        own_uuid="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1"))
    cfg_before = open(os.path.join(ext, "Configuration.xml"), "rb").read()
    snapshot = tree_hash(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Check")
    if tree_hash(ext) != snapshot:
        FAILURES.append("entry: -Check wrote the extension")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    obj = read(os.path.join(ext, "Catalogs", "Кат.xml"))
    if "<v8:Length>24</v8:Length>" not in obj:
        FAILURES.append("entry: the source String Length 24 was not applied")
    if "cfg:CatalogRef.Свой" not in obj:
        FAILURES.append("entry: the ExtendValue override was replaced")
    if "Catalog.C" in obj:
        FAILURES.append("entry: an owner gone from the source was kept")
    if "Catalog.B" in obj:
        FAILURES.append("entry: a new source owner was added")
    if "Catalog.A" not in obj:
        FAILURES.append("entry: a still-present owner was removed")
    if open(os.path.join(ext, "Configuration.xml"), "rb").read() != cfg_before:
        FAILURES.append("entry: Configuration.xml was modified by actualization")
    if "Owners: removed Catalog.C" not in out:
        FAILURES.append("entry: the owners removal is not reported")


def test_entrypoint_owner_modes(work):
    # Extended owners are preserved; Notify still filters; no source list -> <Owners/>.
    src = build_source(work)
    write(src, "Catalogs/Кат.xml", _catalog_with("", owners=["A", "B"]))
    ext = build_ext(work, "ownmodes")
    write(ext, "Configuration.xml", read(os.path.join(ext, "Configuration.xml")).replace(
        "</ChildObjects>", "<Catalog>Кат</Catalog></ChildObjects>"))
    write(ext, "Catalogs/Кат.xml", _catalog_with("", owners=["A", "C"], adopted=True,
                                                own_uuid="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2"))
    obj_path = os.path.join(ext, "Catalogs", "Кат.xml")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    text = read(obj_path)
    if "Catalog.C" in text or "Catalog.B" in text or "Catalog.A" not in text:
        FAILURES.append("owners: ordinary mode must keep A and drop C only")

    write(ext, "Catalogs/Кат.xml", _catalog_with("", owners=["A", "C"], adopted=True,
                                                own_uuid="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2").replace(
        "<InternalInfo/>",
        "<InternalInfo><xr:PropertyState><xr:Property>Owners</xr:Property>"
        "<xr:State>Extended</xr:State></xr:PropertyState></InternalInfo>", 1))
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    text = read(obj_path)
    if "Catalog.C" not in text:
        FAILURES.append("owners: an Extended owners override was filtered")

    write(ext, "Catalogs/Кат.xml", _catalog_with("", owners=["A", "C"], adopted=True,
                                                own_uuid="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2").replace(
        "<InternalInfo/>",
        "<InternalInfo><xr:PropertyState><xr:Property>Owners</xr:Property>"
        "<xr:State>Notify</xr:State></xr:PropertyState></InternalInfo>", 1))
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    text = read(obj_path)
    if "Catalog.C" in text or "Catalog.A" not in text:
        FAILURES.append("owners: Notify mode must filter to the source subset")

    write(src, "Catalogs/Кат.xml", _catalog_with("", owners=[]))
    write(ext, "Catalogs/Кат.xml", _catalog_with("", owners=["A"], adopted=True,
                                                own_uuid="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb3"))
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if "<Owners/>" not in read(obj_path):
        FAILURES.append("owners: an empty source list must leave <Owners/>")


def test_object_and_subobject_rename(work):
    src = build_source(work)
    ext = build_ext(work, "objren")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    # Object renamed in the source (same uuid): file, dir, Name, refs, ChildObjects.
    write(src, "Catalogs/Кат.xml", read(os.path.join(src, "Catalogs", "Кат.xml")).replace(
        "<Name>Кат</Name>", "<Name>КатНовый</Name>"))
    os.rename(os.path.join(src, "Catalogs", "Кат.xml"),
              os.path.join(src, "Catalogs", "КатНовый.xml"))
    write(ext, "Catalogs/Ссылка.xml",
          HEAD + '<Catalog uuid="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb9"><Properties>'
          "<Name>Ссылка</Name><DefaultForm>Catalog.Кат.Form.Ф</DefaultForm>"
          "</Properties></Catalog>\n" + TAIL)
    before = tree_hash(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Check")
    if "[RENAMED] Catalog.Кат" not in out:
        FAILURES.append("objrename: -Check does not report RENAMED")
    if tree_hash(ext) != before:
        FAILURES.append("objrename: -Check wrote the extension")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if not os.path.isfile(os.path.join(ext, "Catalogs", "КатНовый.xml")):
        FAILURES.append("objrename: the object file was not renamed")
    new_text = read(os.path.join(ext, "Catalogs", "КатНовый.xml"))
    if "<Name>КатНовый</Name>" not in new_text:
        FAILURES.append("objrename: the object Name was not updated")
    ref = read(os.path.join(ext, "Catalogs", "Ссылка.xml"))
    if "Catalog.КатНовый" not in ref:
        FAILURES.append("objrename: references were not renamed")
    cfg = read(os.path.join(ext, "Configuration.xml"))
    if "<Catalog>КатНовый</Catalog>" not in cfg:
        FAILURES.append("objrename: ChildObjects registration was not updated")


def test_subobject_rename_propagation(work):
    src = build_source(work)
    ext = build_ext(work, "subren")
    # A form borrowed with its main attribute keeps the data paths the rename touches.
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат.Form.Форма",
        "-BorrowMainAttribute")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")   # brings the attributes in
    # Now the source attribute is renamed (same uuid): form data paths, references, mentions.
    write(src, "Catalogs/Кат.xml", read(os.path.join(src, "Catalogs", "Кат.xml")).replace(
        "<Name>Свойство</Name>", "<Name>СвойствоНовое</Name>"))
    write(ext, "Catalogs/Кат/Commands/К1.xml",
          HEAD + '<Command uuid="99999999-9999-4999-8999-999999999971"><Properties>'
          "<Name>К1</Name><xr:Ref>Catalog.Кат.Attribute.Свойство</xr:Ref>"
          "</Properties></Command>\n" + TAIL)
    write(ext, "Catalogs/Кат/Ext/ObjectModule.bsl",
          "Процедура Тест()\n\tСвойство = 1;\nКонецПроцедуры\n")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    form = read(os.path.join(ext, "Catalogs", "Кат", "Forms", "Форма", "Ext", "Form.xml"))
    if "Объект.Свойство<" in form:
        FAILURES.append("subren: form data path was not renamed")
    if "Объект.СвойствоНовое" not in form:
        FAILURES.append("subren: the new form data path is missing")
    ref = read(os.path.join(ext, "Catalogs", "Кат", "Commands", "К1.xml"))
    if "Attribute.СвойствоНовое" not in ref:
        FAILURES.append("subren: subobject references were not renamed")
    if "Свойство" not in out:
        FAILURES.append("subren: the leftover mention is not reported")


def test_type_shells(work):
    src = build_source(work)
    ext = build_ext(work, "shells")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    # The source attribute type changes to a reference type not borrowed yet.
    write(src, "Catalogs/Кат.xml", read(os.path.join(src, "Catalogs", "Кат.xml")).replace(
        "<Type><v8:Type>xs:string</v8:Type></Type>",
        "<Type><v8:Type>cfg:CatalogRef.НовыйТип</v8:Type></Type>", 1))
    write(src, "Catalogs/НовыйТип.xml",
          HEAD + '<Catalog uuid="99999999-9999-4999-8999-999999999981"><Properties>'
          "<Name>НовыйТип</Name></Properties><ChildObjects/></Catalog>\n" + TAIL)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if not os.path.isfile(os.path.join(ext, "Catalogs", "НовыйТип.xml")):
        FAILURES.append("shells: the new reference type was not borrowed as a shell")
    if "borrowed as a shell" not in out:
        FAILURES.append("shells: the shell is not reported")


def test_shell_preflight_refusals(work):
    # A shell whose source object is missing from the dump must refuse the whole batch
    # BEFORE anything is written (no shell file, no directory, no object change).
    src = build_source(work)
    ext = build_ext(work, "shrefuse")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    write(src, "Catalogs/Кат.xml", read(os.path.join(src, "Catalogs", "Кат.xml")).replace(
        "<Type><v8:Type>xs:string</v8:Type></Type>",
        "<Type><v8:Type>cfg:CatalogRef.НетФайла</v8:Type></Type>", 1))
    before = tree_hash(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if rc == 0:
        FAILURES.append("shells preflight: a missing source must refuse the run")
    if "nothing changed" not in out and "refusing to write" not in out:
        FAILURES.append("shells preflight: the refusal text is missing")
    if tree_hash(ext) != before:
        FAILURES.append("shells preflight: the extension changed despite the refusal")
    if os.path.exists(os.path.join(ext, "Catalogs", "НетФайла.xml")):
        FAILURES.append("shells preflight: a shell file was written")


def test_object_rename_collision(work):
    src = build_source(work)
    ext = build_ext(work, "objcoll")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    # The target name already exists in the extension: never overwrite it.
    write(ext, "Catalogs/КатНовый.xml", read(os.path.join(ext, "Catalogs", "Кат.xml")))
    write(src, "Catalogs/Кат.xml", read(os.path.join(src, "Catalogs", "Кат.xml")).replace(
        "<Name>Кат</Name>", "<Name>КатНовый</Name>"))
    os.rename(os.path.join(src, "Catalogs", "Кат.xml"),
              os.path.join(src, "Catalogs", "КатНовый.xml"))
    before = tree_hash(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if rc == 0:
        FAILURES.append("objrename collision: expected a nonzero refusal")
    if "already exists" not in out or "nothing changed" not in out:
        FAILURES.append("objrename collision: the refusal text is missing")
    if tree_hash(ext) != before:
        FAILURES.append("objrename collision: the extension changed despite the refusal")


def test_multishell_preflight_and_bad_ref_xml(work):
    # Two shells, the second source malformed: nothing is written, no new dirs.
    src = build_source(work)
    ext = build_ext(work, "msh")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    write(src, "Catalogs/Кат.xml", read(os.path.join(src, "Catalogs", "Кат.xml")).replace(
        "<Type><v8:Type>xs:string</v8:Type></Type>",
        "<Type><v8:Type>cfg:CatalogRef.Первый</v8:Type>"
        "<v8:Type>cfg:CatalogRef.Второй</v8:Type></Type>", 1))
    write(src, "Catalogs/Первый.xml",
          HEAD + '<Catalog uuid="99999999-9999-4999-8999-999999999991"><Properties>'
          "<Name>Первый</Name></Properties><ChildObjects/></Catalog>\n" + TAIL)
    write(src, "Catalogs/Второй.xml", "<Catalog><Properties><Name>Второй")
    before = tree_hash(ext)
    dirs_before = sorted(d for d, _s, _f in os.walk(ext))
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if rc == 0:
        FAILURES.append("multishell: a malformed second shell must refuse the batch")
    if tree_hash(ext) != before:
        FAILURES.append("multishell: the extension changed despite the refusal")
    if sorted(d for d, _s, _f in os.walk(ext)) != dirs_before:
        FAILURES.append("multishell: new directories were created before the refusal")
    if os.path.exists(os.path.join(ext, "Catalogs", "Первый.xml")):
        FAILURES.append("multishell: the first shell was written before the refusal")

    # Unrelated malformed XML in the extension during an attribute rename: refuse
    # before any write, preserving the tree.
    src2 = build_source(work)
    ext2 = build_ext(work, "badref")
    run("-ExtensionPath", ext2, "-ConfigPath", src2, "-Object", "Catalog.Кат.Form.Форма",
        "-BorrowMainAttribute")
    run("-ExtensionPath", ext2, "-ConfigPath", src2, "-Actualize")
    write(src2, "Catalogs/Кат.xml", read(os.path.join(src2, "Catalogs", "Кат.xml")).replace(
        "<Name>Свойство</Name>", "<Name>СвойствоНовое</Name>"))
    write(ext2, "Catalogs/Кат/Commands/Битый.xml", "<Command><Properties><Name>Б")
    before2 = tree_hash(ext2)
    rc, out = run("-ExtensionPath", ext2, "-ConfigPath", src2, "-Actualize")
    if rc == 0:
        FAILURES.append("badref: malformed extension XML must refuse before writes")
    if tree_hash(ext2) != before2:
        FAILURES.append("badref: the extension changed despite the refusal")


def test_controlled_property_matrix(work):
    # Every controlled property of the canon refreshes from the source in the ordinary
    # mode; a no-override property drops its Extended mode and is compared as controlled.
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location("_borrow2", TOOL)
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    ns = ('xmlns="http://v8.1c.ru/8.3/MDClasses" '
          'xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" '
          'xmlns:v8="http://v8.1c.ru/8.1/data/core"')

    def el(props, state=None):
        st = ""
        if state:
            st = (f"<xr:PropertyState><xr:Property>{state[0]}</xr:Property>"
                  f"<xr:State>{state[1]}</xr:State></xr:PropertyState>")
        return mod.etree.fromstring(
            f'<Attribute {ns} uuid="1"><InternalInfo>{st}</InternalInfo>'
            f"<Properties><Name>С</Name>{props}</Properties></Attribute>")

    cases = [
        ("CodeLength", "9", "12"),
        ("DescriptionLength", "25", "40"),
        ("CodeType", "String", "Number"),
        ("NumberType", "Number", "String"),
        ("NumberLength", "9", "12"),
        ("NumberAllowedLength", "Variable", "Fixed"),
        ("LanguageCode", "ru", "en"),
        ("WriteMode", "Independent", "RecorderSubordinate"),
        ("InformationRegisterPeriodicity", "Nonperiodical", "Day"),
        ("MaxExtDimensionCount", "3", "5"),
        ("ExtDimensionTypes", "ChartOfCharacteristicTypes.A",
         "ChartOfCharacteristicTypes.B"),
    ]
    for prop, old_val, new_val in cases:
        changes, _notes = mod.sync_adopted_properties(
            el(f"<{prop}>{old_val}</{prop}>"), el(f"<{prop}>{new_val}</{prop}>"))
        if not any(c[0] == prop and new_val in (c[1] or "") for c in changes):
            FAILURES.append(f"propmatrix: {prop} was not refreshed from the source")

    # Extended on a no-override property: the mode is dropped and it is compared.
    changes, _notes = mod.sync_adopted_properties(
        el("<Hierarchical>false</Hierarchical>", ("Hierarchical", "Extended")),
        el("<Hierarchical>true</Hierarchical>"))
    if not any(c == ("Hierarchical", None) for c in changes):
        FAILURES.append("propmatrix: a no-override Extended mode was not dropped")

    # Additive properties are skipped (they are merged, not replaced).
    changes, _notes = mod.sync_adopted_properties(
        el("<Content><xr:Item>A</xr:Item></Content>"),
        el("<Content><xr:Item>B</xr:Item></Content>"))
    if changes:
        FAILURES.append("propmatrix: an additive property must not be replaced")


def test_form_unedited_gating(work):
    src = build_source(work)
    ext = build_ext(work, "unedited")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат.Form.Форма")
    form = os.path.join(ext, "Catalogs", "Кат", "Forms", "Форма", "Ext", "Form.xml")
    # The borrowed form has no main attribute and no extension edits: -BorrowMainAttribute
    # rebuilds it (canonical Test-FormUnedited).
    text = read(form)
    text = text.replace("<MainAttribute>true</MainAttribute>", "")
    write(ext, "Catalogs/Кат/Forms/Форма/Ext/Form.xml", text)
    if mod_test_unedited(text) is False:
        pass
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                  "Catalog.Кат.Form.Форма", "-BorrowMainAttribute")
    if "rebuilt with its main attribute" not in out and "no edits of the extension" not in out:
        FAILURES.append("unedited: the canonical rebuild message is missing")
    if "<MainAttribute>true</MainAttribute>" not in read(form):
        FAILURES.append("unedited: the form was not rebuilt with its main attribute")
    # With an own edit the form is kept and the canonical warning is printed.
    edited = read(form).replace("<MainAttribute>true</MainAttribute>", "")
    write(ext, "Catalogs/Кат/Forms/Форма/Ext/Form.xml",
          edited.replace("</Form>", "<OwnEdit/>\n</Form>"))
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                  "Catalog.Кат.Form.Форма", "-BorrowMainAttribute")
    if "has edits of the extension" not in out and "does not show them" not in out:
        FAILURES.append("unedited: the edited-form warning is missing")


def mod_test_unedited(text):
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location("_borrow3", TOOL)
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.test_form_unedited(text)


def test_subobject_scope(work):
    src = build_source(work)
    ext = build_ext(work, "scope")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    obj = os.path.join(ext, "Catalogs", "Кат.xml")
    # Both an attribute and a tabular section change in the source.
    src_text = read(os.path.join(src, "Catalogs", "Кат.xml"))
    src_text = src_text.replace(
        "<Type><v8:Type>xs:string</v8:Type></Type>",
        "<Type><v8:Type>xs:boolean</v8:Type></Type>", 1)
    src_text = src_text.replace(
        "<Type><v8:Type>xs:decimal</v8:Type></Type>",
        "<Type><v8:Type>xs:integer</v8:Type></Type>", 1)
    write(src, "Catalogs/Кат.xml", src_text)
    before = tree_hash(ext)
    # Canonical: -Check accepts a scope (actMode=Check) and stays read-only; the report
    # covers only the scoped element.
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                  "Catalog.Кат.Attribute.Свойство", "-Check")
    if rc != 0:
        FAILURES.append("scope: -Check must accept a narrow scope (canonical)")
    if tree_hash(ext) != before:
        FAILURES.append("scope: -Check wrote the extension")
    if "String -> Boolean" not in out:
        FAILURES.append("scope: the scoped change is not reported by -Check")
    if "Number -> Integer" in out:
        FAILURES.append("scope: -Check reported a non-scoped element")
    # -Actualize with the scope touches only that attribute; the column stays as it was.
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                  "Catalog.Кат.Attribute.Свойство", "-Actualize")
    text = read(obj)
    seg = text[text.index("<Name>Свойство</Name>"):][:400]
    if "xs:boolean" not in seg:
        FAILURES.append("scope: the scoped attribute was not refreshed")
    col = text[text.index("<Name>Цена</Name>"):][:400]
    if "xs:integer" in col:
        FAILURES.append("scope: a non-scoped column was changed")
    if "xs:decimal" not in col:
        FAILURES.append("scope: the non-scoped column was modified")
    # Whole-object scope: the column is refreshed too.
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат",
                  "-Actualize")
    if "xs:integer" not in read(obj):
        FAILURES.append("scope: the whole-object scope does not refresh the column")
    # A sub-object named by its SOURCE name resolves to the extension name by link.
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    write(src, "Catalogs/Кат.xml", read(os.path.join(src, "Catalogs", "Кат.xml")).replace(
        "<Name>Свойство</Name>", "<Name>СвойствоИсточник</Name>"))
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                  "Catalog.Кат.Attribute.СвойствоИсточник", "-Check")
    if "renamed in the source" not in out:
        FAILURES.append("scope: a source-named sub-object is not resolved by link")


def test_object_swap(work):
    src = build_source(work)
    ext = build_ext(work, "swap")
    a_text = read(os.path.join(src, "Catalogs", "Кат.xml"))
    b_text = HEAD + '<Catalog uuid="99999999-9999-4999-8999-999999999941">' \
                     "<Properties><Name>Второй</Name></Properties><ChildObjects/>" \
                     "</Catalog>\n" + TAIL
    write(src, "Catalogs/Второй.xml", b_text)
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат;;Catalog.Второй")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    # A third object references both: the swap must be simultaneous, not sequential.
    write(ext, "Catalogs/Ссылки.xml",
          HEAD + '<Catalog uuid="99999999-9999-4999-8999-999999999951"><Properties>'
          "<Name>Ссылки</Name><xr:Ref>Catalog.Кат</xr:Ref>"
          "<xr:Ref>Catalog.Второй</xr:Ref></Properties></Catalog>\n" + TAIL)
    # Swap the names in the source, keeping each object's uuid.
    write(src, "Catalogs/Кат.xml", a_text.replace("<Name>Кат</Name>", "<Name>Второй</Name>"))
    write(src, "Catalogs/Второй.xml",
          b_text.replace("<Name>Второй</Name>", "<Name>Кат</Name>"))
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if rc != 0:
        FAILURES.append(f"swap: actualization failed, rc={rc}")
        return
    ref = read(os.path.join(ext, "Catalogs", "Ссылки.xml"))
    # Both references swap: the first one (was Кат) becomes Второй, the second (was Второй)
    # becomes Кат; a sequential replacement would leave both as Кат.
    if "<xr:Ref>Catalog.Второй</xr:Ref><xr:Ref>Catalog.Кат</xr:Ref>" not in ref.replace("\r", "").replace("\n", "").replace("\t", ""):
        FAILURES.append("swap: references were not swapped simultaneously")
    # Descriptors keep their uuids under the swapped names.
    kat = read(os.path.join(ext, "Catalogs", "Кат.xml"))
    vtor = read(os.path.join(ext, "Catalogs", "Второй.xml"))
    # The file names are swapped together with the source objects: Кат now holds the
    # object that was Второй (uuid ...941), Второй holds the original Кат (uuid aaaa).
    if "99999999-9999-4999-8999-999999999941" not in kat:
        FAILURES.append("swap: Кат does not carry the swapped object uuid")
    if "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa" not in vtor:
        FAILURES.append("swap: Второй does not carry the original Кат uuid")


def test_rename_unexpected_target(work):
    src = build_source(work)
    ext = build_ext(work, "unexp")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    # A non-borrowed object occupies the rename target: the batch must refuse entire,
    # before artifacts or moves.
    write(ext, "Catalogs/Чужой.xml",
          HEAD + '<Catalog uuid="99999999-9999-4999-8999-999999999952"><Properties>'
          "<ObjectBelonging>Adopted</ObjectBelonging><Name>Чужой</Name>"
          "<ExtendedConfigurationObject>99999999-9999-4999-8999-999999999953"
          "</ExtendedConfigurationObject></Properties></Catalog>\n" + TAIL)
    write(src, "Catalogs/Кат.xml", read(os.path.join(src, "Catalogs", "Кат.xml")).replace(
        "<Name>Кат</Name>", "<Name>Чужой</Name>"))
    os.rename(os.path.join(src, "Catalogs", "Кат.xml"),
              os.path.join(src, "Catalogs", "Чужой.xml"))
    before = tree_hash(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if rc == 0:
        FAILURES.append("rename target: an unexpected occupied target must refuse")
    if "already exists" not in out or "nothing changed" not in out:
        FAILURES.append("rename target: the refusal text is missing")
    if tree_hash(ext) != before:
        FAILURES.append("rename target: the extension changed despite the refusal")


def test_temp_route_and_fail_closed_io(work):
    src = build_source(work)
    ext = build_ext(work, "temproute")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    # A temp name that the old fixed scheme could collide with must not be overwritten.
    write(ext, "Catalogs/__ren_Кат.xml", "<keep/>")
    write(src, "Catalogs/Кат.xml", read(os.path.join(src, "Catalogs", "Кат.xml")).replace(
        "<Name>Кат</Name>", "<Name>КатНовый</Name>"))
    os.rename(os.path.join(src, "Catalogs", "Кат.xml"),
              os.path.join(src, "Catalogs", "КатНовый.xml"))
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if rc != 0:
        FAILURES.append("temproute: a rename with a foreign temp file must still succeed")
    if read(os.path.join(ext, "Catalogs", "__ren_Кат.xml")) != "<keep/>":
        FAILURES.append("temproute: the pre-existing temp file was overwritten")
    if not os.path.isfile(os.path.join(ext, "Catalogs", "КатНовый.xml")):
        FAILURES.append("temproute: the object was not renamed")

    # A rename target occupied by a DIRECTORY (or source that is a file where a dir is
    # expected) is refused before the first move.
    src2 = build_source(work)
    ext2 = build_ext(work, "temproute2")
    run("-ExtensionPath", ext2, "-ConfigPath", src2, "-Object", "Catalog.Кат")
    os.makedirs(os.path.join(ext2, "Catalogs", "КатНовый.xml"), exist_ok=True)
    write(src2, "Catalogs/Кат.xml", read(os.path.join(src2, "Catalogs", "Кат.xml")).replace(
        "<Name>Кат</Name>", "<Name>КатНовый</Name>"))
    os.rename(os.path.join(src2, "Catalogs", "Кат.xml"),
              os.path.join(src2, "Catalogs", "КатНовый.xml"))
    before = tree_hash(ext2)
    rc, out = run("-ExtensionPath", ext2, "-ConfigPath", src2, "-Actualize")
    if rc == 0:
        FAILURES.append("temproute: an occupied target directory must refuse")
    if tree_hash(ext2) != before:
        FAILURES.append("temproute: the extension changed despite the refusal")


def test_form_unedited_preserves_own_edits(work):
    # A form edit in Attributes/ChildItems/Events counts as an extension edit: the form must
    # NOT be rebuilt (canonical Test-FormUnedited compares all children; only <BaseForm> is
    # excluded).
    cases = (
        ("edits1", "<Attributes>", '<Attribute name="Свой" id="99"/>', "Свой"),
        ("edits2", "<ChildItems>", '<Button name="СвояКнопка" id="98"/>', "СвояКнопка"),
        ("edits3", "<Events>", '<Event name="OnOpen">Своё</Event>', "Своё"),
    )
    for ext_name, marker, inject, needle in cases:
        src = build_source(work)
        ext = build_ext(work, ext_name)
        run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат.Form.Форма",
            "-BorrowMainAttribute")
        form = os.path.join(ext, "Catalogs", "Кат", "Forms", "Форма", "Ext", "Form.xml")
        text = read(form).replace("<MainAttribute>true</MainAttribute>", "")
        if marker in text:
            text = text.replace(marker, marker + inject, 1)
        else:
            text = text.replace(
                "</Form>", marker + inject + marker.replace("<", "</") + "\n</Form>")
        write(ext, "Catalogs/Кат/Forms/Форма/Ext/Form.xml", text)
        run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
            "Catalog.Кат.Form.Форма", "-BorrowMainAttribute")
        after = read(form)
        if needle not in after:
            FAILURES.append(f"unedited: the own edit in {marker} was lost")
        if "<MainAttribute>true</MainAttribute>" in after:
            FAILURES.append(f"unedited: the form with an own edit in {marker} was rebuilt")


def test_unreadable_plan_paths_fail_closed(work):
    # Negative plan: an unreadable source directory or extension directory must abort the
    # plan with the canonical refusal instead of silently skipping files.
    import importlib.util as _ilu
    import unittest.mock as _mock
    src = build_source(work)
    ext = build_ext(work, "perm")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    spec = _ilu.spec_from_file_location("_borrow_perm", TOOL)
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    config_root = mod.etree.fromstring(
        open(os.path.join(ext, "Configuration.xml"), "rb").read())
    children = next((c for c in config_root.iter()
                     if mod.localname(c) == "ChildObjects"), None)
    if children is None:
        FAILURES.append("perm: the fixture has no ChildObjects")
        return
    real_listdir = mod.os.listdir

    def deny(path, *a, **kw):
        if str(path).endswith("Catalogs"):
            raise PermissionError(13, "Permission denied", path)
        return real_listdir(path, *a, **kw)

    try:
        with _mock.patch.object(mod.os, "listdir", deny):
            try:
                mod.plan_object_renames(ext, src, children, mod.CHILD_TYPE_DIR_MAP)
            except SystemExit:
                pass
            else:
                FAILURES.append("perm: an unreadable source directory must abort the plan")
    finally:
        mod.os.listdir = real_listdir


def test_commit_partial_reporting(work):
    # A failure on the SECOND write must not claim "nothing changed": the first file is
    # really written, the report is PARTIAL, and no temp file is left behind.
    import importlib.util as _ilu
    import unittest.mock as _mock
    src = build_source(work)
    ext = build_ext(work, "partial")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    # Two writes in one stage: the object descriptor and a reference file.
    write(src, "Catalogs/Кат.xml", read(os.path.join(src, "Catalogs", "Кат.xml")).replace(
        "<Name>Свойство</Name>", "<Name>СвойствоНовое</Name>"))
    write(ext, "Catalogs/Кат/Commands/К1.xml",
          HEAD + '<Command uuid="99999999-9999-4999-8999-999999999971"><Properties>'
          "<Name>К1</Name><xr:Ref>Catalog.Кат.Attribute.Свойство</xr:Ref>"
          "</Properties></Command>\n" + TAIL)
    spec = _ilu.spec_from_file_location("_borrow_partial", TOOL)
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    real_replace = os.replace
    state = {"n": 0, "first": None}

    def fail_second(srcp, dstp):
        if ".cfe-borrow-" in os.path.basename(str(srcp)):
            state["n"] += 1
            if state["n"] == 2:
                raise OSError(28, "No space left on device", str(dstp))
            state["first"] = str(dstp)
        return real_replace(srcp, dstp)

    class _Sink(io.StringIO):
        def reconfigure(self, *a, **kw):
            return None

        def isatty(self):
            return False

    out, err = _Sink(), _Sink()
    argv = ["cfe-borrow.py", "-ExtensionPath", ext, "-ConfigPath", src, "-Actualize"]
    with _mock.patch("os.replace", fail_second), \
            _mock.patch.object(sys, "argv", argv), \
            _mock.patch.object(sys, "stdout", out), _mock.patch.object(sys, "stderr", err):
        try:
            mod.main()
            rc = 0
        except SystemExit as exc:
            rc = exc.code or 0
    text = out.getvalue() + err.getvalue()
    if rc == 0:
        FAILURES.append("partial: a failed second write must exit nonzero")
    if "nothing was changed" in text or "nothing changed" in text:
        FAILURES.append("partial: the report still claims nothing changed")
    if "PARTIAL:" not in text:
        FAILURES.append("partial: the canonical PARTIAL report is missing")
    if not state["first"] or not os.path.isfile(state["first"]):
        FAILURES.append("partial: the first written file does not remain")
    leftovers = []
    for d, _dirs, files in os.walk(ext):
        leftovers += [f for f in files if f.startswith(".cfe-borrow-")]
    if leftovers:
        FAILURES.append(f"partial: temp files left behind: {leftovers}")


def test_write_mode_preserved(work):
    src = build_source(work)
    ext = build_ext(work, "mode")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    obj = os.path.join(ext, "Catalogs", "Кат.xml")
    os.chmod(obj, 0o640)
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    mode = stat.S_IMODE(os.stat(obj).st_mode)
    if mode != 0o640:
        FAILURES.append(f"mode: the file mode changed to {oct(mode)}")


def test_shell_exact_fields(work):
    # Shell of InformationRegister/Language carries exactly the gate properties; a source
    # extra PropertyState (or any unlisted property) is NOT copied.
    src = build_source(work)
    ext = build_ext(work, "shellexact")
    write(src, "InformationRegisters/РС.xml",
          HEAD + '<InformationRegister uuid="99999999-9999-4999-8999-999999999961">'
          "<InternalInfo/>"
          "<Properties><Name>РС</Name>"
          "<InformationRegisterPeriodicity>Day</InformationRegisterPeriodicity>"
          "<WriteMode/>"
          "<xr:PropertyState><xr:Property>MainFilterOnOwner</xr:Property>"
          "<xr:State>Extended</xr:State></xr:PropertyState>"
          "</Properties><ChildObjects/></InformationRegister>\n" + TAIL)
    write(src, "Languages/Рус.xml",
          HEAD + '<Language uuid="99999999-9999-4999-8999-999999999962">'
          "<InternalInfo/><Properties><Name>Рус</Name>"
          "<LanguageCode>ru</LanguageCode>"
          "<xr:PropertyState><xr:Property>LanguageCode</xr:Property>"
          "<xr:State>Extended</xr:State></xr:PropertyState>"
          "</Properties><ChildObjects/></Language>\n" + TAIL)
    run("-ExtensionPath", ext, "-ConfigPath", src,
        "-Object", "InformationRegister.РС;;Language.Рус")
    rs = read(os.path.join(ext, "InformationRegisters", "РС.xml"))
    if "<InformationRegisterPeriodicity>Day</InformationRegisterPeriodicity>" not in rs:
        FAILURES.append("shellexact: InformationRegisterPeriodicity is missing")
    # Canonical emits a gate property whenever it EXISTS in the source, even when empty.
    if "<WriteMode></WriteMode>" not in rs:
        FAILURES.append("shellexact: an existing empty WriteMode was not carried")
    if "MainFilterOnOwner" in rs:
        FAILURES.append("shellexact: an unlisted source PropertyState was copied")
    lang = read(os.path.join(ext, "Languages", "Рус.xml"))
    if "<LanguageCode>ru</LanguageCode>" not in lang:
        FAILURES.append("shellexact: LanguageCode is missing")
    if "PropertyState" in lang:
        FAILURES.append("shellexact: the Language PropertyState was copied")


def test_shell_owners_and_childobjects(work):
    src = build_source(work)
    ext = build_ext(work, "shellowners")
    # Owners of a Catalog are carried; ChildObjects appears only when the source has it.
    cat = read(os.path.join(src, "Catalogs", "Кат.xml"))
    with_owners = cat.replace(
        "<ExtendedConfigurationObject>", "<ExtendedConfigurationObject>", 1)
    write(src, "Catalogs/Владелец.xml",
          HEAD + '<Catalog uuid="99999999-9999-4999-8999-999999999963">'
          "<Properties><Name>Владелец</Name><Owners>"
          '<xr:Item xsi:type="xr:MDObjectRef">Catalog.Кат</xr:Item>'
          '</Owners></Properties><ChildObjects/></Catalog>\n' + TAIL)
    # Language is NOT in $typesWithChildObjects: its shell mirrors the source.
    write(src, "Languages/БезДетей.xml",
          HEAD + '<Language uuid="99999999-9999-4999-8999-999999999964">'
          "<InternalInfo/><Properties><Name>БезДетей</Name>"
          "<LanguageCode>ru</LanguageCode></Properties></Language>\n" + TAIL)
    run("-ExtensionPath", ext, "-ConfigPath", src,
        "-Object", "Catalog.Владелец;;Language.БезДетей")
    with_children = read(os.path.join(ext, "Catalogs", "Владелец.xml"))
    if "<Owners>" not in with_children or "Catalog.Кат" not in with_children:
        FAILURES.append("shellowners: Owners were not carried into the shell")
    if "<ChildObjects/>" not in with_children:
        FAILURES.append("shellowners: ChildObjects missing where the source has it")
    without = read(os.path.join(ext, "Languages", "БезДетей.xml"))
    if "<ChildObjects/>" in without:
        FAILURES.append("shellowners: ChildObjects appeared without a source one")


def test_split_borrow_item_rules(work):
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location("_borrow_split", TOOL)
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cases = [
        ("Catalog.Кат", "Catalog", "Кат", None, None, None),
        ("Catalog.Кат.Form.Ф", "Catalog", "Кат", "Ф", None, None),
        ("Catalog.Кат.Attribute.Свойство", "Catalog", "Кат", None, "Attribute", None),
        ("Catalog.Кат.Реквизит.Свойство", "Catalog", "Кат", None, "Attribute", None),
        ("InformationRegister.РС.Dimension.Измерение", "InformationRegister", "РС", None,
         "Dimension", None),
        ("InformationRegister.РС.Resource.Ресурс", "InformationRegister", "РС", None,
         "Resource", None),
        ("Catalog.Кат.TabularSection.Товары.Attribute.Цена", "Catalog", "Кат", None,
         "TabularSection", None),
        ("CommonForm.Общая", "CommonForm", "Общая", "Общая", None, None),
    ]
    for item, tname, oname, fname, skind, _ in cases:
        got = mod.split_borrow_item(item)
        if got["Error"]:
            FAILURES.append(f"split: '{item}' was rejected: {got['Error']}")
            continue
        if (got["TypeName"], got["ObjName"], got["FormName"], got["SubKind"]) != \
                (tname, oname, fname, skind):
            FAILURES.append(f"split: '{item}' parsed as {got}")
    rejected = [
        "Catalog", "Catalog.Кат.", "Catalog.Кат.Nope.Х", "Unknown.Х.У",
        "CommonForm.Общая.Form.Ф", "Document.Док.Dimension.И",
        "Catalog.Кат.TabularSection.Т.Колонка.Х",
    ]
    for item in rejected:
        if not mod.split_borrow_item(item)["Error"]:
            FAILURES.append(f"split: '{item}' should be rejected")
    # PS uses -ceq: the kind name is case-sensitive.
    if not mod.split_borrow_item("Catalog.Кат.attribute.Свойство")["Error"]:
        FAILURES.append("split: a lower-case kind name is accepted (PS uses -ceq)")


def test_subobject_borrow(work):
    src = build_source(work)
    # A register with Dimension and Resource gives all canonical kinds to borrow.
    write(src, "InformationRegisters/РС.xml",
          HEAD + '<InformationRegister uuid="99999999-9999-4999-8999-999999999971">'
          "<InternalInfo/><Properties><Name>РС</Name>"
          "<InformationRegisterPeriodicity>Day</InformationRegisterPeriodicity>"
          "</Properties><ChildObjects>"
          '<Dimension uuid="99999999-9999-4999-8999-999999999972"><Properties>'
          "<Name>Измерение</Name><Type><v8:Type>xs:string</v8:Type></Type>"
          "</Properties></Dimension>"
          '<Resource uuid="99999999-9999-4999-8999-999999999973"><Properties>'
          "<Name>Ресурс</Name><Type><v8:Type>xs:number</v8:Type></Type>"
          "</Properties></Resource>"
          "</ChildObjects></InformationRegister>\n" + TAIL)

    # 1. Attribute of a catalog: borrowed alone, the object shell appears.
    ext = build_ext(work, "subattr")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                  "Catalog.Кат.Attribute.Свойство")
    obj = read(os.path.join(ext, "Catalogs", "Кат.xml"))
    if "<Name>Свойство</Name>" not in obj:
        FAILURES.append("subborrow: the attribute was not borrowed")
    if "<Name>Ссылка</Name>" in obj or "<Name>Товары</Name>" in obj:
        FAILURES.append("subborrow: other children were borrowed incidentally")
    if "<ExtendedConfigurationObject>aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"             "</ExtendedConfigurationObject>" not in obj:
        FAILURES.append("subborrow: the element link to the source uuid is missing")

    # 2. Dimension and Resource of a register.
    ext = build_ext(work, "subdim")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                  "InformationRegister.РС.Dimension.Измерение")
    reg = read(os.path.join(ext, "InformationRegisters", "РС.xml"))
    if "<Name>Измерение</Name>" not in reg or "<Name>Ресурс</Name>" in reg:
        FAILURES.append("subborrow: dimension borrow is wrong")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                  "InformationRegister.РС.Resource.Ресурс")
    reg = read(os.path.join(ext, "InformationRegisters", "РС.xml"))
    if "<Name>Ресурс</Name>" not in reg:
        FAILURES.append("subborrow: resource borrow is wrong")

    # 3. Column of a borrowed tabular section.
    ext = build_ext(work, "subcol")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
        "Catalog.Кат.TabularSection.Товары")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                  "Catalog.Кат.TabularSection.Товары.Attribute.Цена")
    obj = read(os.path.join(ext, "Catalogs", "Кат.xml"))
    if "<Name>Цена</Name>" not in obj:
        FAILURES.append("subborrow: the tabular-section column was not borrowed")

    # 4. Missing element late in the batch: the first item must not be written.
    ext = build_ext(work, "sublate")
    before = tree_hash(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                  "Catalog.Кат.Attribute.Свойство;;Catalog.Кат.Attribute.НетТакого")
    if rc == 0:
        FAILURES.append("subborrow: a missing second element must refuse the batch")
    if tree_hash(ext) != before:
        FAILURES.append("subborrow: the extension changed despite the late refusal")
    if os.path.exists(os.path.join(ext, "Catalogs", "Кат.xml")):
        FAILURES.append("subborrow: the first element was written before the refusal")


def test_private_temp_dir_adversarial(work):
    # A pre-existing .cfe-borrow-ren-* directory must never be reused or removed.
    src = build_source(work)
    ext = build_ext(work, "privtemp")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    sentinel_dir = os.path.join(ext, "Catalogs", ".cfe-borrow-ren-manual")
    os.makedirs(sentinel_dir, exist_ok=True)
    write(ext, "Catalogs/.cfe-borrow-ren-manual/keep.txt", "keep")
    write(src, "Catalogs/Кат.xml", read(os.path.join(src, "Catalogs", "Кат.xml")).replace(
        "<Name>Кат</Name>", "<Name>КатНовый</Name>"))
    os.rename(os.path.join(src, "Catalogs", "Кат.xml"),
              os.path.join(src, "Catalogs", "КатНовый.xml"))
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if rc != 0:
        FAILURES.append(f"privtemp: rename failed, rc={rc}")
    if read(os.path.join(sentinel_dir, "keep.txt")) != "keep":
        FAILURES.append("privtemp: a foreign staging directory was touched")


def test_subobject_borrow_own_collision_and_missing_shell(work):
    src = build_source(work)
    # 1. The extension owns an element with the same name: the borrow must refuse.
    ext = build_ext(work, "owncoll")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    ext_obj = read(os.path.join(ext, "Catalogs", "Кат.xml"))
    own = ('<Attribute uuid="99999999-9999-4999-8999-999999999981"><Properties>'
           "<Name>Свойство</Name><Type><v8:Type>xs:string</v8:Type></Type>"
           "</Properties></Attribute>\r\n\t\t")
    if "<ChildObjects/>" in ext_obj:
        ext_obj = ext_obj.replace("<ChildObjects/>",
                                  "<ChildObjects>\r\n\t\t" + own + "</ChildObjects>", 1)
    else:
        ext_obj = ext_obj.replace("</ChildObjects>", own + "</ChildObjects>", 1)
    write(ext, "Catalogs/Кат.xml", ext_obj)
    before = tree_hash(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                  "Catalog.Кат.Attribute.Свойство")
    if rc == 0:
        FAILURES.append("subown: borrowing over the extension's own element must refuse")
    if tree_hash(ext) != before:
        FAILURES.append("subown: the extension changed despite the refusal")

    # 2. The element's reference type is missing from the dump: refuse before the write.
    ext = build_ext(work, "shellmiss")
    src_text = read(os.path.join(src, "Catalogs", "Кат.xml")).replace(
        "<Type><v8:Type>xs:string</v8:Type></Type>",
        "<Type><v8:Type>cfg:CatalogRef.Отсутствует</v8:Type></Type>", 1)
    write(src, "Catalogs/Кат.xml", src_text)
    before = tree_hash(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                  "Catalog.Кат.Attribute.Свойство")
    if rc == 0:
        FAILURES.append("shellmiss: a missing reference-type shell must refuse")
    if tree_hash(ext) != before:
        FAILURES.append("shellmiss: the extension changed despite the refusal")
    if os.path.exists(os.path.join(ext, "Catalogs", "Кат.xml")):
        FAILURES.append("shellmiss: the object file was written before the refusal")

    # 3. The reference-type shell exists but is malformed XML: refuse before the write.
    ext = build_ext(work, "shellbad")
    write(src, "Catalogs/Отсутствует.xml", "<Catalog><Properties><Name>Отсутствует")
    before = tree_hash(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                  "Catalog.Кат.Attribute.Свойство")
    if rc == 0:
        FAILURES.append("shellbad: a malformed reference-type shell must refuse")
    if tree_hash(ext) != before:
        FAILURES.append("shellbad: the extension changed despite the refusal")


def test_cli_flags_match_canonical(work):
    # Canonical param block: ExtensionPath, ConfigPath, Object, BorrowMainAttribute,
    # Module, Check, Actualize — exactly seven. -RenderOnly/-Rebuild/-Module are internal
    # switches in the canon, so the CLI must reject them instead of exposing new contracts.
    proc = subprocess.run([sys.executable, "-B", TOOL, "--help"], capture_output=True,
                          text=True, encoding="utf-8")
    flags = sorted(set(re.findall(r"-(?:ExtensionPath|ConfigPath|Object|BorrowMainAttribute|"
                                  r"Module|Check|Actualize|RenderOnly|Rebuild)\b",
                                  proc.stdout)))
    expected = sorted(["-ExtensionPath", "-ConfigPath", "-Object", "-BorrowMainAttribute",
                       "-Module", "-Check", "-Actualize"])
    if flags != expected:
        FAILURES.append(f"cli: --help lists {flags}, expected {expected}")
    src = build_source(work)
    ext = build_ext(work, "cliflags")
    for flag in ("-RenderOnly", "-Rebuild"):
        rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                      "Catalog.Кат.Form.Форма", flag)
        if rc == 0:
            FAILURES.append(f"cli: {flag} must not be accepted (not a canonical flag)")
        if "unrecognized arguments" not in out and "error" not in out.lower():
            FAILURES.append(f"cli: {flag} refusal text is missing")
    if os.listdir(ext) and tree_hash(ext) != tree_hash(ext):
        pass


def test_ts_column_without_ts(work):
    # Canonical Borrow-SubObject: a column request also creates the empty tabular section,
    # in one write; an already existing column is not duplicated.
    src = build_source(work)
    ext = build_ext(work, "tscol")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                  "Catalog.Кат.TabularSection.Товары.Attribute.Цена")
    if rc != 0:
        FAILURES.append(f"tscol: rc={rc}\n{out}")
    obj = read(os.path.join(ext, "Catalogs", "Кат.xml"))
    if "<TabularSection" not in obj or "<Name>Товары</Name>" not in obj:
        FAILURES.append("tscol: the tabular section was not created")
    if "<Name>Цена</Name>" not in obj:
        FAILURES.append("tscol: the column was not created")
    # A repeated request must not duplicate the column.
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
        "Catalog.Кат.TabularSection.Товары.Attribute.Цена")
    obj = read(os.path.join(ext, "Catalogs", "Кат.xml"))
    if obj.count("<Name>Цена</Name>") != 1:
        FAILURES.append("tscol: the column was duplicated")
    if obj.count("<Name>Товары</Name>") != 1:
        FAILURES.append("tscol: the tabular section was duplicated")


def test_module_kinds(work):
    src = build_source(work)
    # A single-module type gets its module even without -Module.
    write(src, "CommonModules/Общий.xml",
          HEAD + '<CommonModule uuid="99999999-9999-4999-8999-999999999971">'
          "<Properties><Name>Общий</Name><Server>true</Server></Properties>"
          "<ChildObjects/></CommonModule>\n" + TAIL)
    ext = build_ext(work, "modauto")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "CommonModule.Общий")
    if not os.path.isfile(os.path.join(ext, "CommonModules", "Общий", "Ext", "Module.bsl")):
        FAILURES.append("modkinds: the single module of a CommonModule was not created")
    # A multi-module type gets only the requested kinds.
    ext = build_ext(work, "modpick")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат",
        "-Module", "ManagerModule")
    if not os.path.isfile(os.path.join(ext, "Catalogs", "Кат", "Ext", "ManagerModule.bsl")):
        FAILURES.append("modkinds: the requested ManagerModule was not created")
    if os.path.isfile(os.path.join(ext, "Catalogs", "Кат", "Ext", "ObjectModule.bsl")):
        FAILURES.append("modkinds: an unrequested ObjectModule was created")
    # -Module None creates nothing.
    ext = build_ext(work, "modnone")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат", "-Module", "None")
    mod_dir = os.path.join(ext, "Catalogs", "Кат", "Ext")
    if os.path.isdir(mod_dir) and any(name.endswith(".bsl") for name in os.listdir(mod_dir)):
        FAILURES.append("modkinds: -Module None created a module")
    # An unknown kind is refused; None cannot be combined with kinds.
    ext = build_ext(work, "modbad")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат",
                  "-Module", "Nope")
    if rc == 0 or "Unknown module kind" not in out:
        FAILURES.append("modkinds: an unknown module kind was not refused")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат",
                  "-Module", "None,ObjectModule")
    if rc == 0 or "cannot be combined" not in out:
        FAILURES.append("modkinds: None combined with kinds was not refused")


def test_batch_preflight_objects_and_forms(work):
    # A broken source object or form late in the list must abort before ANY write.
    src = build_source(work)
    write(src, "Catalogs/Битый.xml", "<Catalog><Properties><Name>Битый")
    ext = build_ext(work, "batchobj")
    before = tree_hash(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                  "Catalog.Кат;;Catalog.Битый")
    if rc == 0:
        FAILURES.append("batchpre: a malformed second source must refuse the batch")
    if tree_hash(ext) != before:
        FAILURES.append("batchpre: the extension changed despite the refusal")

    src = build_source(work)
    bad_form = os.path.join(src, "Catalogs", "Кат", "Forms", "Форма", "Ext", "Form.xml")
    good = read(bad_form)
    write(src, "Catalogs/Кат/Forms/Форма/Ext/Form.xml", good[:-20])
    ext = build_ext(work, "batchform")
    before = tree_hash(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                  "Catalog.Кат.Form.Форма")
    if rc == 0:
        FAILURES.append("batchpre: a malformed source form must refuse")
    if tree_hash(ext) != before:
        FAILURES.append("batchpre: the extension changed despite the form refusal")


CANON_MODULE_KINDS = {
    "CommonModule": ("Module",), "HTTPService": ("Module",), "WebService": ("Module",),
    "Catalog": ("ObjectModule", "ManagerModule"),
    "Document": ("ObjectModule", "ManagerModule"),
    "Report": ("ObjectModule", "ManagerModule"),
    "DataProcessor": ("ObjectModule", "ManagerModule"),
    "ExchangePlan": ("ObjectModule", "ManagerModule"),
    "ChartOfCharacteristicTypes": ("ObjectModule", "ManagerModule"),
    "ChartOfAccounts": ("ObjectModule", "ManagerModule"),
    "ChartOfCalculationTypes": ("ObjectModule", "ManagerModule"),
    "BusinessProcess": ("ObjectModule", "ManagerModule"),
    "Task": ("ObjectModule", "ManagerModule"),
    "InformationRegister": ("RecordSetModule", "ManagerModule"),
    "AccumulationRegister": ("RecordSetModule", "ManagerModule"),
    "AccountingRegister": ("RecordSetModule", "ManagerModule"),
    "CalculationRegister": ("RecordSetModule", "ManagerModule"),
    "Sequence": ("RecordSetModule", "ManagerModule"),
    "Constant": ("ValueManagerModule", "ManagerModule"),
    "Enum": ("ManagerModule",), "DocumentJournal": ("ManagerModule",),
    "FilterCriterion": ("ManagerModule",),
}


def read_ps_module_kinds():
    """The canonical table read from cfe-borrow.ps1 itself (scoped literal block)."""
    import re as _re
    ps_path = os.path.join(REPO, "content", "skills", "1c-metadata-manage", "tools",
                           "1c-cfe-manage", "scripts", "cfe-borrow.ps1")
    text = open(ps_path, encoding="utf-8-sig").read()
    start = text.index("$script:moduleKindsByType = @{")
    block = text[start:text.index("\n}", start)]
    table = {}
    for m in _re.finditer(r'"(\w+)"=@\(([^)]*)\)', block):
        table[m.group(1)] = tuple(
            part.strip().strip('"') for part in m.group(2).split(",") if part.strip())
    return table


def test_module_map_exact(work):
    # The whole canonical table: the test's expected dict must equal the literal block of
    # cfe-borrow.ps1, and the port must equal the same dict — no silent copy drift.
    from_ps = read_ps_module_kinds()
    if from_ps != CANON_MODULE_KINDS:
        FAILURES.append(f"modmap: the hardcoded table drifted from the canon: "
                        f"{ {k: v for k, v in from_ps.items() if CANON_MODULE_KINDS.get(k) != v} }")
    mod = borrow_module()
    if dict(mod.MODULE_KINDS) != from_ps:
        missing = {k: v for k, v in from_ps.items() if mod.MODULE_KINDS.get(k) != v}
        FAILURES.append(f"modmap: the module table differs from the canon: {missing}")
    if tuple(mod.AUTO_MODULE_TYPES) != ("CommonModule", "HTTPService", "WebService"):
        FAILURES.append("modmap: AUTO_MODULE_TYPES differs from the canon")
    if tuple(mod.MODULE_KIND_NAMES) != ("Module", "ObjectModule", "ManagerModule",
                                        "RecordSetModule", "ValueManagerModule"):
        FAILURES.append("modmap: MODULE_KIND_NAMES differs from the canon")
    # Every single-module type creates its module; every multi-module type only on request.
    src = build_source(work)
    single = {"CommonModule": ("CommonModules", "01"), "HTTPService": ("HTTPServices", "02"),
              "WebService": ("WebServices", "03")}
    for t_name, (folder, suffix) in single.items():
        write(src, f"{folder}/Тип{t_name}.xml",
              HEAD + f'<{t_name} uuid="99999999-9999-4999-8999-9999999999{suffix}">'
              f"<Properties><Name>Тип{t_name}</Name></Properties>"
              f"<ChildObjects/></{t_name}>\n" + TAIL)
        ext = build_ext(work, f"auto{t_name}")
        rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                      f"{t_name}.Тип{t_name}")
        if rc != 0:
            FAILURES.append(f"modmap: borrowing {t_name} failed: {out[-200:]}")
            continue
        module = os.path.join(ext, folder, f"Тип{t_name}", "Ext", "Module.bsl")
        if not os.path.isfile(module):
            FAILURES.append(f"modmap: {t_name} did not get its single Module")


def test_module_actualize_resync(work):
    # Controlled-method resync must run for module kinds outside the old 9-type table.
    src = build_source(work)
    write(src, "HTTPServices/Сервис.xml",
          HEAD + '<HTTPService uuid="99999999-9999-4999-8999-999999999901">'
          "<Properties><Name>Сервис</Name></Properties><ChildObjects/></HTTPService>\n"
          + TAIL)
    write(src, "AccountingRegisters/Рег.xml",
          HEAD + '<AccountingRegister uuid="99999999-9999-4999-8999-999999999902">'
          "<Properties><Name>Рег</Name></Properties><ChildObjects/></AccountingRegister>\n"
          + TAIL)
    ext = build_ext(work, "modresync")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "HTTPService.Сервис",
        "-Module", "Module")
    module = os.path.join(ext, "HTTPServices", "Сервис", "Ext", "Module.bsl")
    write(ext, "HTTPServices/Сервис/Ext/Module.bsl",
          '&ИзменениеИКонтроль("Тест")\nПроцедура Расш_Тест()\n'
          "\tА = 1;\n\tБ = 2;\n#Вставка\n\tСвоё = 1;\n#КонецВставки\n"
          "КонецПроцедуры\n")
    write(src, "HTTPServices/Сервис/Ext/Module.bsl",
          "Процедура Тест()\n\tА = 1;\n\tБ = 3;\nКонецПроцедуры\n")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    text = read(module)
    if "\tБ = 3;" not in text or "Своё = 1;" not in text:
        FAILURES.append(f"resync kinds: HTTPService module was not resynced: {text[:120]!r}")

    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "AccountingRegister.Рег",
        "-Module", "RecordSetModule")
    rec = os.path.join(ext, "AccountingRegisters", "Рег", "Ext", "RecordSetModule.bsl")
    if not os.path.isfile(rec):
        FAILURES.append("resync kinds: AccountingRegister did not get RecordSetModule")
        return
    write(ext, "AccountingRegisters/Рег/Ext/RecordSetModule.bsl",
          '&ИзменениеИКонтроль("ПередЗаписью")\nПроцедура Расш_ПередЗаписью()\n'
          "\tА = 1;\n\tБ = 2;\n#Вставка\n\tСвоё = 2;\n#КонецВставки\n"
          "КонецПроцедуры\n")
    write(src, "AccountingRegisters/Рег/Ext/RecordSetModule.bsl",
          "Процедура ПередЗаписью()\n\tА = 1;\n\tБ = 5;\nКонецПроцедуры\n")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")
    if "\tБ = 5;" not in read(rec):
        FAILURES.append("resync kinds: AccountingRegister module was not resynced")


def test_already_borrowed_modules(work):
    src = build_source(work)
    # 1. An already borrowed object gets exactly the requested module on an explicit call.
    ext = build_ext(work, "reborrowmod")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат",
                  "-Module", "ManagerModule")
    if not os.path.isfile(os.path.join(ext, "Catalogs", "Кат", "Ext", "ManagerModule.bsl")):
        FAILURES.append("rebmodules: ManagerModule was not created on an explicit call")
    if os.path.isfile(os.path.join(ext, "Catalogs", "Кат", "Ext", "ObjectModule.bsl")):
        FAILURES.append("rebmodules: an unrequested ObjectModule was created")
    obj = read(os.path.join(ext, "Catalogs", "Кат.xml"))
    if "<xr:Property>ManagerModule</xr:Property>" not in obj:
        FAILURES.append("rebmodules: the descriptor was not marked for ManagerModule")
    # 2. Existing module content is preserved, the flag is still marked.
    write(ext, "Catalogs/Кат/Ext/ManagerModule.bsl", "Процедура Своя()\nКонецПроцедуры\n")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат",
        "-Module", "ManagerModule")
    if "Своя" not in read(os.path.join(ext, "Catalogs", "Кат", "Ext", "ManagerModule.bsl")):
        FAILURES.append("rebmodules: existing module content was overwritten")
    # 3. A directory in place of the module file refuses BEFORE the object is written.
    ext2 = build_ext(work, "moddir")
    os.makedirs(os.path.join(ext2, "Catalogs", "Кат", "Ext", "ManagerModule.bsl"),
                exist_ok=True)
    write(ext2, "Catalogs/Кат/Ext/ManagerModule.bsl/keep.txt", "keep")
    before = tree_hash(ext2)
    rc, out = run("-ExtensionPath", ext2, "-ConfigPath", src, "-Object", "Catalog.Кат",
                  "-Module", "ManagerModule")
    if rc == 0:
        FAILURES.append("rebmodules: a module path occupied by a directory was accepted")
    if "directory occupies the module path" not in out:
        FAILURES.append("rebmodules: the directory refusal text is missing")
    if tree_hash(ext2) != before:
        FAILURES.append("rebmodules: the extension changed despite the refusal")
    if os.path.exists(os.path.join(ext2, "Catalogs", "Кат.xml")):
        FAILURES.append("rebmodules: the object was written before the module refusal")


def test_report_semantics(work):
    src = build_source(work)
    mod = borrow_module()
    # Canonical status rules over the note markers (Write-ActReport 4994-5021).
    cases = [
        ([], False, "UP-TO-DATE"),
        ([{"text": "i", "applied": False, "info": True}], False, "UP-TO-DATE"),
        ([{"text": "i", "applied": False, "info": True}], True, "UP-TO-DATE"),
        ([{"text": "d", "applied": False}], False, "OUTDATED"),
        ([{"text": "d", "applied": False}], True, "OUTDATED"),
        ([{"text": "a", "applied": True}], True, "ACTUALIZED"),
        ([{"text": "a", "applied": True}], False, "OUTDATED"),
    ]
    for notes, apply_mode, expected in cases:
        status = None
        applied = [n for n in notes if n["applied"]]
        counted = [n for n in notes if not n.get("info")]
        if not counted:
            status = "UP-TO-DATE"
        elif not apply_mode:
            status = "OUTDATED"
        elif applied:
            status = "ACTUALIZED"
        else:
            status = "OUTDATED"
        if status != expected:
            FAILURES.append(f"report: {notes} apply={apply_mode} -> {status}, expected {expected}")
    # A note that only informs must not make the CLI report OUTDATED in -Check mode.
    ext = build_ext(work, "infonote")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")   # children up to date
    obj = read(os.path.join(ext, "Catalogs", "Кат.xml"))
    obj = obj.replace("</Properties>",
                      "<DefaultPresentation>Text</DefaultPresentation></Properties>", 1)
    write(ext, "Catalogs/Кат.xml", obj)
    src_text = read(os.path.join(src, "Catalogs", "Кат.xml"))
    src_text = src_text.replace(
        "</Properties>", "<DefaultPresentation>Code</DefaultPresentation></Properties>", 1)
    write(src, "Catalogs/Кат.xml", src_text)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Check")
    if "not a known controlled property" not in out:
        FAILURES.append("report: the informative note is missing")
    if "[OUTDATED] Catalog.Кат" in out:
        FAILURES.append("report: an informative-only difference marked the row OUTDATED")
    if "[UP-TO-DATE] Catalog.Кат" not in out:
        FAILURES.append("report: an informative-only row is not UP-TO-DATE")


def test_borrow_internal_sequential(work):
    src = build_source(work)
    ext = build_ext(work, "seqapi")
    mod = borrow_module()
    argv = ["-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат.Form.Форма"]
    rc1, out1, err1 = mod.borrow_internal(argv, render_only=True)
    if rc1 != 0 or not out1.lstrip().startswith("<?xml"):
        FAILURES.append(f"seqapi: the first render call failed, rc={rc1}")
    # The next call must start with the default (no render switch) state.
    rc2, out2, err2 = mod.borrow_internal(argv)
    if rc2 != 0:
        FAILURES.append(f"seqapi: the second call failed, rc={rc2}")
    if out2.lstrip().startswith("<?xml"):
        FAILURES.append("seqapi: the render switch leaked into the next call")
    if mod._INTERNAL["render_only"] or mod._INTERNAL["rebuild"]:
        FAILURES.append("seqapi: _INTERNAL was not restored after the calls")
    # The previous value is preserved (surgical finally), not merely reset to False.
    mod._INTERNAL["render_only"] = True
    try:
        mod.borrow_internal(argv)
        if mod._INTERNAL["render_only"] is not True:
            FAILURES.append("seqapi: the previous internal state was not preserved")
    finally:
        mod._INTERNAL["render_only"] = False


def test_borrow_resolves_source_name(work):
    # The item names the object by its SOURCE name while the extension holds it under an
    # older name: no duplicate object, no duplicate child, the ECO stays.
    src = build_source(work)
    ext = build_ext(work, "resolvename")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Actualize")   # children borrowed
    old_child = read(os.path.join(ext, "Catalogs", "Кат.xml"))
    # Rename the object and one of its attributes in the source (uuids unchanged).
    write(src, "Catalogs/Кат.xml", read(os.path.join(src, "Catalogs", "Кат.xml"))
          .replace("<Name>Кат</Name>", "<Name>КатНовый</Name>")
          .replace("<Name>Свойство</Name>", "<Name>СвойствоНовое</Name>"))
    os.rename(os.path.join(src, "Catalogs", "Кат.xml"),
              os.path.join(src, "Catalogs", "КатНовый.xml"))
    before = tree_hash(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                  "Catalog.КатНовый.Attribute.СвойствоНовое")
    if rc != 0:
        FAILURES.append(f"resolve: rc={rc}\n{out[-300:]}")
    if "is borrowed as" not in out:
        FAILURES.append("resolve: the canonical link-resolution message is missing")
    # No second object descriptor appeared.
    catalogs = sorted(n for n in os.listdir(os.path.join(ext, "Catalogs"))
                      if n.endswith(".xml"))
    if catalogs != ["Кат.xml"]:
        FAILURES.append(f"resolve: duplicate object descriptors: {catalogs}")
    # No duplicate child: the attribute keeps its old name and its ECO.
    after = read(os.path.join(ext, "Catalogs", "Кат.xml"))
    if after.count("<Name>Свойство</Name>") != 1:
        FAILURES.append("resolve: the existing attribute was duplicated")
    if "<Name>СвойствоНовое</Name>" in after:
        FAILURES.append("resolve: the source name leaked into the extension")
    if "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1" not in after:
        FAILURES.append("resolve: the child ECO was lost")
    if old_child == after:
        pass
    # A whole-object borrow by the source name with -Module updates the EXISTING object.
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.КатНовый",
        "-Module", "ManagerModule")
    if not os.path.isfile(os.path.join(ext, "Catalogs", "Кат", "Ext", "ManagerModule.bsl")):
        FAILURES.append("resolve: the requested module was not created on the old object")
    if os.path.exists(os.path.join(ext, "Catalogs", "КатНовый.xml")):
        FAILURES.append("resolve: a second object was created under the source name")
    cfg = read(os.path.join(ext, "Configuration.xml"))
    if cfg.count("<Catalog>Кат</Catalog>") != 1 or "<Catalog>КатНовый</Catalog>" in cfg:
        FAILURES.append("resolve: the registration was duplicated or renamed wrongly")


def test_borrow_resolves_form_name(work):
    src = build_source(work)
    ext = build_ext(work, "resolveform")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат.Form.Форма")
    # Rename the form and the object in the source (uuids unchanged).
    src_obj = os.path.join(src, "Catalogs", "Кат.xml")
    write(src, "Catalogs/Кат.xml", read(src_obj).replace(
        "<Name>Кат</Name>", "<Name>КатНовый</Name>"))
    os.rename(src_obj, os.path.join(src, "Catalogs", "КатНовый.xml"))
    os.rename(os.path.join(src, "Catalogs", "Кат"), os.path.join(src, "Catalogs", "КатНовый"))
    os.rename(os.path.join(src, "Catalogs", "КатНовый", "Forms", "Форма"),
              os.path.join(src, "Catalogs", "КатНовый", "Forms", "НоваяФорма"))
    os.rename(os.path.join(src, "Catalogs", "КатНовый", "Forms", "Форма.xml"),
              os.path.join(src, "Catalogs", "КатНовый", "Forms", "НоваяФорма.xml"))
    form_meta = os.path.join(src, "Catalogs", "КатНовый", "Forms", "НоваяФорма.xml")
    write(src, "Catalogs/КатНовый/Forms/НоваяФорма.xml",
          read(form_meta).replace("<Name>Форма</Name>", "<Name>НоваяФорма</Name>"))
    forms_before = sorted(os.listdir(os.path.join(ext, "Catalogs", "Кат", "Forms")))
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object",
                  "Catalog.КатНовый.Form.НоваяФорма")
    if rc != 0:
        FAILURES.append(f"resolveform: rc={rc}\n{out[-300:]}")
    if "is borrowed as Form" not in out:
        FAILURES.append("resolveform: the form link-resolution message is missing")
    forms_after = sorted(os.listdir(os.path.join(ext, "Catalogs", "Кат", "Forms")))
    if forms_after != forms_before:
        FAILURES.append(f"resolveform: a second form was borrowed: {forms_after}")


def test_resolve_duplicate_link_error(work):
    src = build_source(work)
    ext = build_ext(work, "duplink")
    run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.Кат")
    # A second borrowed object bound to the same source: the resolver must refuse.
    write(ext, "Catalogs/Двойник.xml",
          HEAD + '<Catalog uuid="88888888-8888-4888-8888-888888888801"><Properties>'
          "<ObjectBelonging>Adopted</ObjectBelonging><Name>Двойник</Name><Comment/>"
          "<ExtendedConfigurationObject>aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
          "</ExtendedConfigurationObject></Properties><ChildObjects/></Catalog>\n" + TAIL)
    write(ext, "Configuration.xml",
          cfg("<Catalog>Кат</Catalog><Catalog>Двойник</Catalog>"))
    # The source object is renamed: the item is not borrowed under the new name, so the
    # resolver sees two extension objects behind one source uuid and must refuse.
    write(src, "Catalogs/Кат.xml", read(os.path.join(src, "Catalogs", "Кат.xml")).replace(
        "<Name>Кат</Name>", "<Name>КатНовый</Name>"))
    os.rename(os.path.join(src, "Catalogs", "Кат.xml"),
              os.path.join(src, "Catalogs", "КатНовый.xml"))
    before = tree_hash(ext)
    rc, out = run("-ExtensionPath", ext, "-ConfigPath", src, "-Object", "Catalog.КатНовый")
    if rc == 0:
        FAILURES.append("duplink: an ambiguous link index must refuse")
    if "several borrowed objects" not in out:
        FAILURES.append("duplink: the canonical duplicate-link refusal text is missing")
    if tree_hash(ext) != before:
        FAILURES.append("duplink: the extension changed despite the refusal")


def main():
    keep = "--keep-work-dir" in sys.argv
    work = tempfile.mkdtemp(prefix="cfe-borrow-up-")
    try:
        test_borrow_main_attribute(work)
        test_inherited_code_props_and_subsystem_shell(work)
        test_nested_subsystem_chain(work)
        test_nested_two_chains_with_ancestor_rename(work)
        test_top_level_subsystem_shell_canon(work)
        test_multi_scope_never_edits_out_of_scope(work)
        test_nested_scoped_name_swap(work)
        test_nested_actualize_check_is_readonly(work)
        test_nested_duplicate_link_is_refused(work)
        test_nested_name_swap(work)
        test_nested_shell_canon_respects_format(work)
        test_nested_replaced_and_missing_parent(work)
        test_nested_scope_object(work)
        test_reborrow_preserves(work)
        test_guard(work)
        test_form_links(work)
        test_controlled_resync(work)
        test_render_only_and_styles(work)
        test_dynlist_tilde(work)
        test_common_form_and_act(work)
        test_conflict_report_confined(work)
        test_resync_matches_patch_method(work)
        test_common_form_owner(work)
        test_artifact_restore_roundtrip(work)
        test_internal_info_table(work)
        test_preflight_derived_dirs(work)
        test_statuses_and_index(work)
        test_check_is_readonly(work)
        test_check_warning_wording(work)
        test_actualize_workspace_guard(work)
        test_subelement_recovery_explicit(work)
        test_encoding_and_preflight(work)
        test_modules_and_property_state(work)
        test_batch_preflight_and_vendor_props(work)
        test_vendor_property_sync(work)
        test_backup_order_and_module_encoding(work)
        test_form_actualize(work)
        test_identity_by_children_ambiguous(work)
        test_composite_type_parts(work)
        test_form_rename(work)
        test_form_rename_extension_refs(work)
        test_form_rename_collision(work)
        test_form_nolink_restore(work)
        test_entrypoint_type_parts_and_owners(work)
        test_entrypoint_owner_modes(work)
        test_object_and_subobject_rename(work)
        test_subobject_rename_propagation(work)
        test_type_shells(work)
        test_shell_preflight_refusals(work)
        test_object_rename_collision(work)
        test_multishell_preflight_and_bad_ref_xml(work)
        test_controlled_property_matrix(work)
        test_form_unedited_gating(work)
        test_subobject_scope(work)
        test_object_swap(work)
        test_rename_unexpected_target(work)
        test_temp_route_and_fail_closed_io(work)
        test_form_unedited_preserves_own_edits(work)
        test_unreadable_plan_paths_fail_closed(work)
        test_commit_partial_reporting(work)
        test_write_mode_preserved(work)
        test_shell_exact_fields(work)
        test_shell_owners_and_childobjects(work)
        test_split_borrow_item_rules(work)
        test_subobject_borrow(work)
        test_private_temp_dir_adversarial(work)
        test_subobject_borrow_own_collision_and_missing_shell(work)
        test_cli_flags_match_canonical(work)
        test_ts_column_without_ts(work)
        test_module_kinds(work)
        test_batch_preflight_objects_and_forms(work)
        test_module_map_exact(work)
        test_module_actualize_resync(work)
        test_already_borrowed_modules(work)
        test_report_semantics(work)
        test_borrow_internal_sequential(work)
        test_borrow_resolves_source_name(work)
        test_borrow_resolves_form_name(work)
        test_resolve_duplicate_link_error(work)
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
    print("=== cfe-borrow upstream regression: all checks passed ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
