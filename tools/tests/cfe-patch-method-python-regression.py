#!/usr/bin/env python3
"""Focused regression for the cfe-patch-method Python port (v2.17).

Covers the generation path and the &ИзменениеИКонтроль resync:
bilingual RU/EN declarations, CommonForm module paths, the extended-property
flag (<xr:PropertyState>, format >= 2.19), EOL/BOM of the written module,
repeat and duplicate interceptors, control-key comparison, parameter-count
drift, ambiguous anchors with a conflict folder, in-place absorption and the
no-write guarantee of -Check.

No 1C platform, PowerShell, infobase or network is needed.

Usage:  python3 -B cfe-patch-method-python-regression.py [--keep-work-dir]
"""

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
TOOL = os.path.join(REPO, "content", "skills", "1c-metadata-manage", "tools",
                    "1c-cfe-manage", "scripts", "cfe-patch-method.py")
FAILURES = []

HEAD = ('<?xml version="1.0" encoding="UTF-8"?>\n'
        '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" '
        'xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" version="{ver}">\n')
TAIL = "</MetaDataObject>\n"


def run_rc(*args, cwd=None):
    proc = subprocess.run([sys.executable, "-B", TOOL, *args], capture_output=True,
                          text=True, encoding="utf-8", cwd=cwd)
    return proc.returncode, proc.stdout, proc.stderr


def run(*args, cwd=None):
    rc, out, err = run_rc(*args, cwd=cwd)
    if rc != 0:
        raise AssertionError(f"cfe-patch-method exited {rc}:\n{err}\n{out}")
    return out


def write(root, rel, text, nl="\n"):
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text.replace("\n", nl))


def read(path):
    with open(path, encoding="utf-8-sig") as fh:
        return fh.read()


def expect(label, output, present=(), absent=()):
    for s in present:
        if s not in output:
            FAILURES.append(f"{label}: missing {s!r}")
    for s in absent:
        if s in output:
            FAILURES.append(f"{label}: unexpected {s!r}")


def fingerprint(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def ext_config(ver, children="<Catalog>X</Catalog>"):
    return (HEAD.format(ver=ver) +
            "<Configuration><InternalInfo/><Properties>"
            "<ObjectBelonging>Adopted</ObjectBelonging><Name>Расш</Name>"
            "<ConfigurationExtensionPurpose>Patch</ConfigurationExtensionPurpose>"
            "<NamePrefix>Расш_</NamePrefix>"
            "<ConfigurationExtensionCompatibilityMode>Version8_3_24"
            "</ConfigurationExtensionCompatibilityMode>"
            "<DefaultRunMode>ManagedApplication</DefaultRunMode>"
            "<ScriptVariant>Russian</ScriptVariant><DefaultRoles/><Vendor/><Version/>"
            "<DefaultLanguage>Language.Русский</DefaultLanguage>"
            "<InterfaceCompatibilityMode>TaxiEnableVersion8_2</InterfaceCompatibilityMode>"
            "</Properties><ChildObjects>" + children + "</ChildObjects></Configuration>\n" +
            TAIL)


def catalog_descriptor(ver, name="X", empty_internal=True):
    internal = "<InternalInfo/>" if empty_internal else "<InternalInfo>"
    close = "" if empty_internal else "</InternalInfo>"
    return (HEAD.format(ver=ver) +
            f'<Catalog uuid="33333333-3333-4333-8333-333333333333">{internal}{close}'
            "<Properties><ObjectBelonging>Adopted</ObjectBelonging>"
            f"<Name>{name}</Name></Properties><ChildObjects/></Catalog>\n" + TAIL)


def build_tree(work, name, source_module, ver="2.20", empty_internal=True,
               children="<Catalog>X</Catalog>"):
    root = os.path.join(work, name)
    write(root, "ext/Configuration.xml", ext_config(ver, children))
    write(root, "ext/Catalogs/X.xml", catalog_descriptor(ver, empty_internal=empty_internal))
    write(root, "src/Configuration.xml", HEAD.format(ver=ver) +
          "<Configuration><Properties><Name>База</Name></Properties>"
          "<ChildObjects/></Configuration>\n" + TAIL)
    write(root, "src/Catalogs/X/Ext/ObjectModule.bsl", source_module)
    return root


def test_generation(work):
    ru = ("Процедура М(А, Б)\n"
          "\tА = 1;\n"
          "КонецПроцедуры\n")
    root = build_tree(work, "gen-ru", ru)
    ext_bsl = os.path.join(root, "ext", "Catalogs", "X", "Ext", "ObjectModule.bsl")
    out = run("-ExtensionPath", os.path.join(root, "ext"),
              "-ConfigPath", os.path.join(root, "src"),
              "-ModulePath", "Catalog.X.ObjectModule",
              "-MethodName", "М", "-InterceptorType", "After")
    expect("generation RU", out, present=[
        '&После("М")', 'Расш_М(А, Б)', "создан модуль"])
    if not os.path.isfile(ext_bsl):
        FAILURES.append("generation RU: module file was not created")
        return
    text = read(ext_bsl)
    raw = open(ext_bsl, "rb").read()
    if raw[:3] != b"\xef\xbb\xbf":
        FAILURES.append("generation RU: no UTF-8 BOM")
    if b"\r\n" not in raw or b"\n" in raw.replace(b"\r\n", b""):
        FAILURES.append("generation RU: module is not CRLF")
    expect("generation RU body", text, present=[
        '&После("М")', 'Процедура Расш_М(А, Б)', "КонецПроцедуры"])

    # Property state (format >= 2.19) on the object descriptor.
    desc = read(os.path.join(root, "ext", "Catalogs", "X.xml"))
    expect("property state", desc, present=[
        "<xr:PropertyState>", "<xr:Property>ObjectModule</xr:Property>",
        "<xr:State>Extended</xr:State>"])

    # Repeat: the same (method, type) is a duplicate, the file is untouched.
    before = fingerprint(ext_bsl)
    out = run("-ExtensionPath", os.path.join(root, "ext"),
              "-ConfigPath", os.path.join(root, "src"),
              "-ModulePath", "Catalog.X.ObjectModule",
              "-MethodName", "М", "-InterceptorType", "After")
    expect("duplicate", out, present=["[ПРОПУЩЕН]", '&После("М")'])
    if fingerprint(ext_bsl) != before:
        FAILURES.append("duplicate: file changed on a repeated interceptor")
    if read(ext_bsl).count('&После("М")') != 1:
        FAILURES.append("duplicate: interceptor was written twice")

    # Different type on a taken procedure name: base name + decorator suffix.
    out = run("-ExtensionPath", os.path.join(root, "ext"),
              "-ConfigPath", os.path.join(root, "src"),
              "-ModulePath", "Catalog.X.ObjectModule",
              "-MethodName", "М", "-InterceptorType", "Before")
    expect("collision", out, present=['&Перед("М")', "Расш_М_Перед(А, Б)"])

    # Format 2.17: no PropertyState element is written.
    root17 = build_tree(work, "gen-17", ru, ver="2.17")
    run("-ExtensionPath", os.path.join(root17, "ext"),
        "-ConfigPath", os.path.join(root17, "src"),
        "-ModulePath", "Catalog.X.ObjectModule",
        "-MethodName", "М", "-InterceptorType", "After")
    desc17 = read(os.path.join(root17, "ext", "Catalogs", "X.xml"))
    expect("property state 2.17", desc17, absent=["xr:PropertyState"])

    # English source: the interceptor is emitted in the source spelling.
    en = ("Procedure M2(A, B)\n"
          "\tA = 1;\n"
          "EndProcedure\n")
    root_en = build_tree(work, "gen-en", en)
    out = run("-ExtensionPath", os.path.join(root_en, "ext"),
              "-ConfigPath", os.path.join(root_en, "src"),
              "-ModulePath", "Catalog.X.ObjectModule",
              "-MethodName", "M2", "-InterceptorType", "After")
    en_text = read(os.path.join(root_en, "ext", "Catalogs", "X", "Ext", "ObjectModule.bsl"))
    expect("generation EN", en_text, present=['&After("M2")', "Procedure Расш_M2(A, B)",
                                              "EndProcedure"],
           absent=["Процедура", "КонецПроцедуры"])

    # A function: Before/After is refused, Instead emits ProceedWithCall/Result.
    fn = ("Функция Ф(А)\n"
          "\tВозврат А;\n"
          "КонецФункции\n")
    root_fn = build_tree(work, "gen-fn", fn)
    rc, _out, err = run_rc("-ExtensionPath", os.path.join(root_fn, "ext"),
                           "-ConfigPath", os.path.join(root_fn, "src"),
                           "-ModulePath", "Catalog.X.ObjectModule",
                           "-MethodName", "Ф", "-InterceptorType", "Before")
    if rc != 1 or "функция" not in err:
        FAILURES.append(f"function guard: rc={rc} {err!r}")
    run("-ExtensionPath", os.path.join(root_fn, "ext"),
        "-ConfigPath", os.path.join(root_fn, "src"),
        "-ModulePath", "Catalog.X.ObjectModule",
        "-MethodName", "Ф", "-InterceptorType", "Instead")
    fn_text = read(os.path.join(root_fn, "ext", "Catalogs", "X", "Ext", "ObjectModule.bsl"))
    expect("function Instead", fn_text, present=["Результат = ПродолжитьВызов(А);",
                                                 "Возврат Результат;"])

    # CommonForm logical path: the module sits directly on the form.
    common_src = ("&НаСервере\n"
                  "Процедура ПФ()\n"
                  "\tА = 1;\n"
                  "КонецПроцедуры\n")
    root_cf = build_tree(work, "gen-cf", common_src,
                         children="<CommonForm>Ф</CommonForm>")
    write(root_cf, "ext/CommonForms/Ф.xml", HEAD.format(ver="2.20") +
          '<CommonForm uuid="44444444-4444-4444-8444-444444444444"><Properties>'
          "<ObjectBelonging>Adopted</ObjectBelonging><Name>Ф</Name></Properties>"
          "</CommonForm>\n" + TAIL)
    write(root_cf, "src/CommonForms/Ф/Ext/Form/Module.bsl", common_src)
    out = run("-ExtensionPath", os.path.join(root_cf, "ext"),
              "-ConfigPath", os.path.join(root_cf, "src"),
              "-ModulePath", "CommonForm.Ф", "-MethodName", "ПФ",
              "-InterceptorType", "After")
    expect("CommonForm", out, present=["CommonForms/Ф/Ext/Form/Module.bsl",
                                       '&После("ПФ")', "&НаСервере"])


def resync_tree(work, name, source_body, ext_body, params=("А",)):
    """Source method М plus an already-written interceptor in the extension."""
    src = "Процедура М(" + ", ".join(params) + ")\n" + source_body + "КонецПроцедуры\n"
    root = build_tree(work, name, src)
    write(root, "ext/Catalogs/X/Ext/ObjectModule.bsl", ext_body)
    return root


def run_mode(root, mode):
    return run_rc("-ExtensionPath", os.path.join(root, "ext"),
                  "-ConfigPath", os.path.join(root, "src"),
                  "-ModulePath", "Catalog.X.ObjectModule", mode)


def descriptor_lf(ver="2.20", name="X"):
    """Catalog descriptor with an empty <InternalInfo/> (patch target)."""
    return catalog_descriptor(ver, name=name, empty_internal=True)


def test_property_state_eol_follows_target(work):
    """v2.17: the PropertyState block takes the descriptor's own EOL.

    Before the fix the block was built with CRLF unconditionally, so an LF
    descriptor came out with mixed line endings.
    """
    ru = ("Процедура М(А, Б)\n"
          "\tА = 1;\n"
          "КонецПроцедуры\n")
    for label, nl, expect_crlf in (("lf", "\n", False), ("crlf", "\r\n", True)):
        root = build_tree(work, "eol-" + label, ru)
        desc_path = os.path.join(root, "ext", "Catalogs", "X.xml")
        with open(desc_path, "w", encoding="utf-8", newline="") as fh:
            fh.write(descriptor_lf(ver="2.20").replace("\n", nl))
        run("-ExtensionPath", os.path.join(root, "ext"),
            "-ConfigPath", os.path.join(root, "src"),
            "-ModulePath", "Catalog.X.ObjectModule",
            "-MethodName", "М", "-InterceptorType", "After")
        raw = open(desc_path, "rb").read()
        if b"<xr:PropertyState>" not in raw:
            FAILURES.append(f"eol {label}: no PropertyState written")
            continue
        if expect_crlf and b"\r\n" not in raw:
            FAILURES.append(f"eol {label}: CRLF descriptor lost its CRLF")
        if not expect_crlf:
            if b"\r" in raw:
                FAILURES.append(f"eol {label}: CRLF inserted into an LF descriptor")
            if b"\r\n" in raw:
                FAILURES.append(f"eol {label}: mixed line endings in an LF descriptor")


def test_resync(work):
    # Actual: the control key ignores blank lines, so an extra blank line in the
    # source is not drift and -Check writes nothing.
    src_body = "\tА = 1;\n\tБ = 2;\n"
    ext = ('&ИзменениеИКонтроль("М")\nПроцедура Расш_М(А)\n\tА = 1;\n\tБ = 2;\n'
           'КонецПроцедуры\n')
    root = resync_tree(work, "res-actual", src_body, ext)
    bsl = os.path.join(root, "ext", "Catalogs", "X", "Ext", "ObjectModule.bsl")
    before = fingerprint(bsl)
    rc, out, err = run_mode(root, "-Check")
    expect("resync actual", out, present=["[КОНТРОЛЬ]", "актуальны"])
    if rc != 0:
        FAILURES.append(f"resync actual: rc={rc} {out} {err!r}")
    if fingerprint(bsl) != before:
        FAILURES.append("resync actual: -Check wrote the module")
    src = os.path.join(root, "src", "Catalogs", "X", "Ext", "ObjectModule.bsl")
    source_text = read(src)
    write(root, "src/Catalogs/X/Ext/ObjectModule.bsl",
          source_text.replace("\tА = 1;\n", "\tА = 1;\n\n", 1))
    rc, out, err = run_mode(root, "-Check")
    expect("resync blank-insensitive", out, present=["актуальны"])
    if rc != 0:
        FAILURES.append(f"resync blank-insensitive: rc={rc} {out}")

    # Drift: a vendor line added to the original -> -Check exits 1, no writes;
    # -Actualize updates the body and the next -Check is actual.
    src_body = "\tА = 1;\n\tБ = 2;\n"
    ext = ('&ИзменениеИКонтроль("М")\nПроцедура Расш_М(А)\n\tА = 1;\n\tБ = 2;\n'
           'КонецПроцедуры\n')
    root = resync_tree(work, "res-drift", src_body, ext)
    bsl = os.path.join(root, "ext", "Catalogs", "X", "Ext", "ObjectModule.bsl")
    src = os.path.join(root, "src", "Catalogs", "X", "Ext", "ObjectModule.bsl")
    write(root, "src/Catalogs/X/Ext/ObjectModule.bsl",
          read(src).replace("\tА = 1;\n", "\tА = 1;\n\tВ = 3;\n", 1))
    before = fingerprint(bsl)
    rc, out, err = run_mode(root, "-Check")
    if rc != 1:
        FAILURES.append(f"resync drift -Check: rc={rc} {out}")
    expect("resync drift", out, present=["ДРЕЙФ"])
    if fingerprint(bsl) != before:
        FAILURES.append("resync drift: -Check wrote the module")
    out = run("-ExtensionPath", os.path.join(root, "ext"),
              "-ConfigPath", os.path.join(root, "src"),
              "-ModulePath", "Catalog.X.ObjectModule", "-Actualize")
    expect("resync actualize", out, present=["АКТУАЛИЗИРОВАН"])
    if "\tВ = 3;" not in read(bsl):
        FAILURES.append("resync actualize: vendor line not carried into the body")
    rc, out, err = run_mode(root, "-Check")
    if rc != 0 or "актуальны" not in out:
        FAILURES.append(f"resync after actualize: rc={rc} {out}")

    # Parameter-count drift is drift even with an identical body; -Actualize
    # rewrites the signature from the source.
    src_body = "\tА = 1;\n"
    ext = ('&ИзменениеИКонтроль("М")\nПроцедура Расш_М(А)\n\tА = 1;\n'
           'КонецПроцедуры\n')
    root = resync_tree(work, "res-params", src_body, ext, params=("А", "Б"))
    bsl = os.path.join(root, "ext", "Catalogs", "X", "Ext", "ObjectModule.bsl")
    rc, out, err = run_mode(root, "-Check")
    if rc != 1 or "список параметров" not in out:
        FAILURES.append(f"resync params -Check: rc={rc} {out}")
    run("-ExtensionPath", os.path.join(root, "ext"),
        "-ConfigPath", os.path.join(root, "src"),
        "-ModulePath", "Catalog.X.ObjectModule", "-Actualize")
    if "Расш_М(А, Б)" not in read(bsl):
        FAILURES.append("resync params: signature was not updated")
    rc, out, err = run_mode(root, "-Check")
    if rc != 0:
        FAILURES.append(f"resync params after actualize: rc={rc} {out}")

    # Ambiguous insert anchor: two candidate look-alike lines -> conflict folder
    # and a parked block, never a silent guess.
    src_body = "\tА = 1;\n\tВ = 3;\n\tА = 1;\n"
    ext = ('&ИзменениеИКонтроль("М")\nПроцедура Расш_М(А)\n\tА = 1;\n'
           '#Вставка\n\tБ = 2;\n#КонецВставки\n\tА = 1;\nКонецПроцедуры\n')
    root = resync_tree(work, "res-conflict", src_body, ext)
    bsl = os.path.join(root, "ext", "Catalogs", "X", "Ext", "ObjectModule.bsl")
    out = run("-ExtensionPath", os.path.join(root, "ext"),
              "-ConfigPath", os.path.join(root, "src"),
              "-ModulePath", "Catalog.X.ObjectModule", "-Actualize")
    expect("resync conflict", out, present=["ЧАСТИЧНО"])
    conflict_text = read(bsl)
    if "\tБ = 2;" not in conflict_text or "[РЕСИНК-КОНФЛИКТ" not in conflict_text:
        FAILURES.append("resync conflict: the disputed block was lost or not parked")
    conflict_dir = None
    for line in out.splitlines():
        if "Merge-воркспейс конфликтов" in line:
            conflict_dir = line.rsplit(":", 1)[1].strip()
    conflict_md = []
    if conflict_dir and os.path.isdir(conflict_dir):
        for dirpath, _dirs, files in os.walk(conflict_dir):
            conflict_md.extend(os.path.join(dirpath, f) for f in files if f == "conflict.md")
    if not conflict_md:
        FAILURES.append(f"resync conflict: conflict.md missing ({conflict_dir})")

    # In-place absorption: deletion + insertion already applied in the original
    # -> 'ПЕРЕНЕСЕНО В ОСНОВНУЮ', the interceptor can be removed.
    src_body = "\tА = 1;\n\tВ = 3;\n"
    ext = ('&ИзменениеИКонтроль("М")\nПроцедура Расш_М(А)\n\tА = 1;\n'
           '#Удаление\n\tБ = 2;\n#КонецУдаления\n#Вставка\n\tВ = 3;\n'
           '#КонецВставки\nКонецПроцедуры\n')
    root = resync_tree(work, "res-absorbed", src_body, ext)
    rc, out, err = run_mode(root, "-Check")
    expect("resync absorbed", out, present=["ПЕРЕНЕСЕНО В ОСНОВНУЮ"])
    if rc != 0:
        FAILURES.append(f"resync absorbed: rc={rc} {out} {err!r}")


def test_guard_paths(work):
    ru = ("Процедура М(А)\n"
          "\tА = 1;\n"
          "КонецПроцедуры\n")

    # A sibling with a shared prefix is NOT inside the extension: the old raw
    # startswith refused it. The source stays byte-identical, the module appears.
    root = os.path.join(work, "guard-sibling")
    write(root, "ext/Configuration.xml", ext_config("2.20"))
    write(root, "ext/Catalogs/X.xml", catalog_descriptor("2.20"))
    src = os.path.join(root, "extension2", "Catalogs", "X", "Ext", "ObjectModule.bsl")
    write(root, "extension2/Catalogs/X/Ext/ObjectModule.bsl", ru)
    src_hash = fingerprint(src)
    rc, out, err = run_rc("-ExtensionPath", os.path.join(root, "ext"),
                          "-ModulePath", src, "-MethodName", "М",
                          "-InterceptorType", "After")
    if rc != 0:
        FAILURES.append(f"guard sibling: sibling extension2 refused: {err!r}")
    if fingerprint(src) != src_hash:
        FAILURES.append("guard sibling: source module was modified")
    if not os.path.isfile(os.path.join(root, "ext", "Catalogs", "X", "Ext",
                                       "ObjectModule.bsl")):
        FAILURES.append("guard sibling: interceptor was not written into the extension")

    # A real path inside the extension is refused before any write.
    root = os.path.join(work, "guard-inside")
    write(root, "ext/Configuration.xml", ext_config("2.20"))
    write(root, "ext/Catalogs/X.xml", catalog_descriptor("2.20"))
    inside = os.path.join(root, "ext", "Catalogs", "X", "Ext", "ObjectModule.bsl")
    write(root, "ext/Catalogs/X/Ext/ObjectModule.bsl", ru)
    inside_hash = fingerprint(inside)
    rc, out, err = run_rc("-ExtensionPath", os.path.join(root, "ext"),
                          "-ModulePath", inside, "-MethodName", "М",
                          "-InterceptorType", "After")
    if rc != 1 or "внутрь расширения" not in err:
        FAILURES.append(f"guard inside: rc={rc} {err!r}")
    if fingerprint(inside) != inside_hash:
        FAILURES.append("guard inside: file changed on a refused source path")

    # A symlink that only looks outside but resolves into the extension is refused.
    root = os.path.join(work, "guard-symlink")
    write(root, "ext/Configuration.xml", ext_config("2.20"))
    write(root, "ext/Catalogs/X.xml", catalog_descriptor("2.20"))
    inside = os.path.join(root, "ext", "Catalogs", "X", "Ext", "ObjectModule.bsl")
    write(root, "ext/Catalogs/X/Ext/ObjectModule.bsl", ru)
    link_dir = os.path.join(root, "source_link")
    try:
        os.symlink(os.path.join(root, "ext"), link_dir)
    except OSError as exc:
        FAILURES.append(f"guard symlink: cannot create symlink: {exc}")
        link_dir = None
    if link_dir:
        inside_hash = fingerprint(inside)
        rc, out, err = run_rc("-ExtensionPath", os.path.join(root, "ext"),
                              "-ModulePath", os.path.join(link_dir, "Catalogs", "X",
                                                          "Ext", "ObjectModule.bsl"),
                              "-MethodName", "М", "-InterceptorType", "After")
        if rc != 1 or "внутрь расширения" not in err:
            FAILURES.append(f"guard symlink: rc={rc} {err!r}")
        if fingerprint(inside) != inside_hash:
            FAILURES.append("guard symlink: file changed through a symlinked source")

    # A symlinked type directory that resolves outside the extension is refused:
    # the derived target module must not be written through it.
    root = os.path.join(work, "guard-linkdir")
    write(root, "ext/Configuration.xml", ext_config("2.20"))
    write(root, "ext/Catalogs/X.xml", catalog_descriptor("2.20"))
    outside_cat = os.path.join(root, "outside", "Catalogs")
    write(root, "outside/Catalogs/X/Ext/ObjectModule.bsl", ru)
    outside_bsl = os.path.join(outside_cat, "X", "Ext", "ObjectModule.bsl")
    outside_hash = fingerprint(outside_bsl)
    shutil.rmtree(os.path.join(root, "ext", "Catalogs"))
    try:
        os.symlink(outside_cat, os.path.join(root, "ext", "Catalogs"))
    except OSError as exc:
        FAILURES.append(f"guard linkdir: cannot create symlink: {exc}")
        outside_cat = None
    if outside_cat:
        write(root, "src/Configuration.xml", HEAD.format(ver="2.20") +
              "<Configuration><Properties><Name>База</Name></Properties>"
              "<ChildObjects/></Configuration>\n" + TAIL)
        write(root, "src/Catalogs/X/Ext/ObjectModule.bsl", ru)
        rc, out, err = run_rc("-ExtensionPath", os.path.join(root, "ext"),
                              "-ConfigPath", os.path.join(root, "src"),
                              "-ModulePath", "Catalog.X.ObjectModule",
                              "-MethodName", "М", "-InterceptorType", "After")
        if rc != 1 or "выходит за пределы" not in err:
            FAILURES.append(f"guard linkdir: rc={rc} {err!r}")
        if fingerprint(outside_bsl) != outside_hash:
            FAILURES.append("guard linkdir: module written outside the extension")

    # A file-path ModulePath with ".." after the type anchor cannot escape.
    root = os.path.join(work, "guard-dotdot")
    write(root, "ext/Configuration.xml", ext_config("2.20"))
    write(root, "ext/Catalogs/X.xml", catalog_descriptor("2.20"))
    escape = os.path.join(root, "escape", "Ext")
    rc, out, err = run_rc("-ExtensionPath", os.path.join(root, "ext"),
                          "-ModulePath", os.path.join(root, "ext", "Catalogs", "..",
                                                      "..", "escape", "Catalogs", "X",
                                                      "Ext", "ObjectModule.bsl"),
                          "-MethodName", "М", "-InterceptorType", "After")
    if rc != 1:
        FAILURES.append(f"guard dotdot: rc={rc} {out} {err!r}")
    if os.path.exists(os.path.join(escape, "ObjectModule.bsl")):
        FAILURES.append("guard dotdot: module written outside the extension")

    # Logical ModulePath with an absolute embedded segment is refused.
    root = os.path.join(work, "guard-abs")
    write(root, "ext/Configuration.xml", ext_config("2.20"))
    write(root, "src/Configuration.xml", HEAD.format(ver="2.20") +
          "<Configuration><Properties><Name>База</Name></Properties>"
          "<ChildObjects/></Configuration>\n" + TAIL)
    escape = os.path.join(root, "absolute")
    rc, out, err = run_rc("-ExtensionPath", os.path.join(root, "ext"),
                          "-ConfigPath", os.path.join(root, "src"),
                          "-ModulePath", f"Catalog.{escape}.ObjectModule",
                          "-MethodName", "М", "-InterceptorType", "After")
    # An absolute embedded segment turns the value into the file-path branch,
    # which has no type anchor: refused before any write, never joined.
    if rc != 1:
        FAILURES.append(f"guard logical absolute: rc={rc} {err!r}")
    if os.path.exists(os.path.join(escape, "Ext", "ObjectModule.bsl")):
        FAILURES.append("guard logical absolute: module written outside")

    # Normal CommonForm file path still works.
    common = ("&НаСервере\n"
              "Процедура ПФ()\n"
              "\tА = 1;\n"
              "КонецПроцедуры\n")
    root = os.path.join(work, "guard-commonform")
    write(root, "ext/Configuration.xml", ext_config("2.20", "<CommonForm>Ф</CommonForm>"))
    write(root, "ext/CommonForms/Ф.xml", HEAD.format(ver="2.20") +
          '<CommonForm uuid="44444444-4444-4444-8444-444444444444"><Properties>'
          "<ObjectBelonging>Adopted</ObjectBelonging><Name>Ф</Name></Properties>"
          "</CommonForm>\n" + TAIL)
    src = os.path.join(root, "src2", "CommonForms", "Ф", "Ext", "Form", "Module.bsl")
    write(root, "src2/CommonForms/Ф/Ext/Form/Module.bsl", common)
    rc, out, err = run_rc("-ExtensionPath", os.path.join(root, "ext"),
                          "-ModulePath", src, "-MethodName", "ПФ",
                          "-InterceptorType", "After")
    if rc != 0:
        FAILURES.append(f"guard CommonForm file path: rc={rc} {err!r}")
    elif not os.path.isfile(os.path.join(root, "ext", "CommonForms", "Ф", "Ext",
                                         "Form", "Module.bsl")):
        FAILURES.append("guard CommonForm file path: module not written")


def main():
    keep = "--keep-work-dir" in sys.argv
    work = tempfile.mkdtemp(prefix="cfe-patch-py-")
    try:
        test_generation(work)
        test_property_state_eol_follows_target(work)
        test_resync(work)
        test_guard_paths(work)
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
    print("=== cfe-patch-method python regression: all checks passed ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
