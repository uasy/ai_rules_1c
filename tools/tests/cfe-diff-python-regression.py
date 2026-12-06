#!/usr/bin/env python3
"""Focused regression for the cfe-diff Python port (v2.2 contract).

The report contract of cfe-diff.ps1 v2.2 — overview mode, -Name / -Expand,
-Limit / -Offset / -OutFile, the detail budget, folded borrowed objects — plus
the local inventory extensions the Python port keeps (PropertyState details,
every ChildObjects kind, root and command modules, nested subsystems, the
Unclassified sweep) and the form diff against <BaseForm>.

Nothing here needs a 1C platform, PowerShell or the network.

Usage:  python3 -B cfe-diff-python-regression.py [--keep-work-dir]
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
CFE_DIFF = os.path.join(REPO, "content", "skills", "1c-metadata-manage", "tools",
                        "1c-cfe-manage", "scripts", "cfe-diff.py")

HEAD = ('<?xml version="1.0" encoding="UTF-8"?>\n'
        '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" '
        'xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" '
        'xmlns:v8="http://v8.1c.ru/8.1/data/core" '
        'xmlns:cfg="http://v8.1c.ru/8.1/data/enterprise/current-config" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="2.20">\n')
TAIL = "</MetaDataObject>\n"
ADOPTED = "<ObjectBelonging>Adopted</ObjectBelonging>"
FORM_NS = ('xmlns="http://v8.1c.ru/8.3/xcf/logform" '
           'xmlns:dcsset="http://v8.1c.ru/8.1/data-composition-system/settings" '
           'xmlns:dcscor="http://v8.1c.ru/8.1/data-composition-system/core" '
           'xmlns:v8="http://v8.1c.ru/8.1/data/core" version="2.20"')

RICH_FORM = f"""<?xml version="1.0" encoding="UTF-8"?>
<Form {FORM_NS}>
	<Title>Новый заголовок</Title>
	<Events>
		<Event name="OnOpen" callType="After">К_Обработчик</Event>
	</Events>
	<ChildItems>
		<UsualGroup name="Группа" id="10">
			<Group>Vertical</Group>
			<ChildItems>
				<InputField name="Поле1" id="1"><DataPath>Объект.А</DataPath></InputField>
				<Button name="Кнопка" id="3"><CommandName>Form.Command.К</CommandName></Button>
			</ChildItems>
		</UsualGroup>
		<InputField name="Поле2" id="2"><ReadOnly>true</ReadOnly></InputField>
		<InputField name="Поле3" id="4"/>
	</ChildItems>
	<Attributes>
		<Attribute name="Объект" id="1"><MainAttribute>true</MainAttribute></Attribute>
		<Attribute name="Таблица" id="2">
			<Type><v8:Type>v8:ValueTable</v8:Type></Type>
			<Columns><Column name="Своя"><Type><v8:Type>xs:string</v8:Type></Type></Column></Columns>
		</Attribute>
	</Attributes>
	<Parameters><Parameter name="Парам"/></Parameters>
	<Commands><Command name="К" id="1"><Action>КПосле</Action></Command></Commands>
	<Attributes>
		<ConditionalAppearance>
			<dcsset:item>
				<dcsset:selection><dcsset:item><dcsset:field>Поле1</dcsset:field></dcsset:item></dcsset:selection>
				<dcsset:appearance><dcscor:item><dcscor:parameter>ЦветТекста</dcscor:parameter></dcscor:item></dcsset:appearance>
			</dcsset:item>
		</ConditionalAppearance>
	</Attributes>
	<CommandInterface><Commands><Command name="К"/></Commands></CommandInterface>
	<BaseForm version="2.20">
		<Events><Event name="OnOpen">Открытие</Event></Events>
		<ChildItems>
			<InputField name="Поле1" id="1"><DataPath>Объект.А</DataPath></InputField>
			<Button name="Кнопка" id="3"><CommandName>Form.Command.К</CommandName></Button>
			<InputField name="Поле2" id="2"/>
			<InputField name="Поле4" id="5"/>
		</ChildItems>
		<Attributes>
			<Attribute name="Объект" id="1"><MainAttribute>true</MainAttribute></Attribute>
			<Attribute name="Таблица" id="2"><Type><v8:Type>v8:ValueTable</v8:Type></Type></Attribute>
		</Attributes>
		<CommandInterface/>
	</BaseForm>
</Form>
"""

COMMON_FORM = f"""<?xml version="1.0" encoding="UTF-8"?>
<Form {FORM_NS}>
	<Events><Event name="OnCreateAtServer">ПриСозданииНаСервере</Event></Events>
	<ChildItems><Button name="Кнопка" id="1"><CommandName>Form.Command.Печать</CommandName></Button></ChildItems>
	<Commands>
		<Command name="Печать" id="1"><Action>Печать</Action></Command>
		<Command name="К_ВРеестр" id="2"><Action callType="After">К_ВРеестрПосле</Action></Command>
	</Commands>
	<BaseForm version="2.20">
		<Events><Event name="OnCreateAtServer">ПриСозданииНаСервере</Event></Events>
		<ChildItems><Button name="Кнопка" id="1"><CommandName>Form.Command.Печать</CommandName></Button></ChildItems>
		<Commands><Command name="Печать" id="1"><Action>Печать</Action></Command></Commands>
	</BaseForm>
</Form>
"""


def state(*props):
    body = "".join(f"<xr:PropertyState><xr:Property>{p}</xr:Property>"
                   f"<xr:State>{s}</xr:State></xr:PropertyState>" for p, s in props)
    return f"<InternalInfo>{body}</InternalInfo>" if body else ""


def md(kind, name, adopted=True, internal="", props="", children=None):
    ob = ADOPTED if adopted else ""
    ch = "" if children is None else f"<ChildObjects>{children}</ChildObjects>"
    return (HEAD + f"<{kind}>{internal}<Properties>{ob}<Name>{name}</Name>{props}</Properties>"
            f"{ch}</{kind}>\n" + TAIL)


def attr(name, adopted):
    return (f"<Attribute><Properties>{ADOPTED if adopted else ''}"
            f"<Name>{name}</Name></Properties></Attribute>")


def config(name, prefix, children):
    return HEAD + (
        "<Configuration><Properties>"
        f"<Name>{name}</Name><NamePrefix>{prefix}</NamePrefix>"
        "<ConfigurationExtensionPurpose>Patch</ConfigurationExtensionPurpose>"
        f"</Properties><ChildObjects>{children}</ChildObjects></Configuration>\n") + TAIL


def build_ext(root):
    """One extension holding every construct the contract and the local
    inventory have to report."""
    write(root, "Configuration.xml", config("Контракт", "К_", (
        "<Language>Русский</Language>"
        "<Catalog>Товар</Catalog>"
        "<Document>Заказ</Document>"
        "<CommonForm>Печать</CommonForm>"
        "<ChartOfAccounts>План</ChartOfAccounts>"
        "<Auxiliary>Свой</Auxiliary>"
        "<Bot>Бот</Bot>")))
    write(root, "Languages/Русский.xml", md("Language", "Русский"))
    write(root, "Catalogs/Товар.xml", md(
        "Catalog", "Товар", internal=state(("ObjectModule", "Extended")),
        children=attr("Сотрудник", True) + attr("К_Флаг", False)
        + "<TabularSection><Properties>" + ADOPTED
        + "<Name>ТС</Name></Properties><ChildObjects>"
        + attr("К_Колонка", False) + "</ChildObjects></TabularSection>"
        + "<Template>К_Свой</Template><Template>К_Замена</Template>"
        + "<Command><Properties><Name>К_Команда</Name></Properties></Command>"
        + "<Form>Форма</Form>"))
    write(root, "Catalogs/Товар/Ext/ObjectModule.bsl",
          '&После("ПриЗаписи")\nПроцедура К_ПриЗаписиПосле(Отказ)\nКонецПроцедуры\n\n'
          '&After("ПриЗаписи2")\nProcedure К_Англ()\nEndProcedure\n\n'
          'Procedure К_Своя()\nEndProcedure\n\nА = 1;\n')
    write(root, "Catalogs/Товар/Ext/ManagerModule.bsl", "")
    write(root, "Catalogs/Товар/Ext/Help.xml", "<Help/>\n")
    write(root, "Catalogs/Товар/Templates/К_Свой.xml", md("Template", "К_Свой", adopted=False))
    write(root, "Catalogs/Товар/Templates/К_Свой/Ext/Template.xml", "<document/>\n")
    write(root, "Catalogs/Товар/Templates/К_Замена.xml",
          md("Template", "К_Замена", internal=state(("Template", "Extended"))))
    write(root, "Catalogs/Товар/Templates/К_Замена/Ext/Template.xml", "<document/>\n")
    write(root, "Catalogs/Товар/Commands/К_Команда/Ext/CommandModule.bsl",
          "&НаКлиенте\nПроцедура ОбработкаКоманды(Параметр, Параметры)\nКонецПроцедуры\n")
    write(root, "Catalogs/Товар/Forms/Форма.xml",
          md("Form", "Форма", internal=state(("Form", "Extended"))))
    write(root, "Catalogs/Товар/Forms/Форма/Ext/Form.xml", RICH_FORM)
    write(root, "Catalogs/Товар/Forms/Форма/Ext/Form/Module.bsl",
          '&После("ПриСозданииНаСервере")\n'
          "Процедура К_ПриСозданииПосле(Отказ)\nКонецПроцедуры\n\n"
          "Процедура К_Обработчик()\nКонецПроцедуры\n\n"
          "Процедура К_СвояФормы()\nКонецПроцедуры\n")
    write(root, "Documents/Заказ.xml", md(
        "Document", "Заказ", children=attr("К_Поле", False)))
    write(root, "CommonForms/Печать.xml",
          md("CommonForm", "Печать", internal=state(("Form", "Extended"))))
    write(root, "CommonForms/Печать/Ext/Form.xml", COMMON_FORM)
    write(root, "CommonForms/Печать/Ext/Form/Module.bsl",
          '&НаСервере\n&После("ПриСозданииНаСервере")\n'
          "Процедура К_ПечатьПосле(Отказ, СтандартнаяОбработка)\nКонецПроцедуры\n")
    write(root, "ChartsOfAccounts/План.xml", md(
        "ChartOfAccounts", "План", internal=state(("ObjectModule", "Extended"))))
    write(root, "ChartsOfAccounts/План/Ext/ObjectModule.bsl",
          '&После("ПередЗаписью")\n'
          "Процедура К_ПланПосле(Отказ)\nКонецПроцедуры\n\n"
          "Процедура К_ПланСвоя()\nКонецПроцедуры\n")
    write(root, "Auxiliary/Свой.xml", md(
        "Auxiliary", "Свой", adopted=False,
        children="<Field><Properties><Name>Поле</Name></Properties></Field>"))
    write(root, "Bots/Бот.xml", md("Bot", "Бот", adopted=False))
    write(root, "Ext/ManagedApplicationModule.bsl",
          '&После("ПриНачалеРаботыСистемы")\n'
          "Процедура К_После(Отказ)\nКонецПроцедуры\n\n"
          "Процедура К_Корневой()\nКонецПроцедуры\n\nА = 1;\n")


def build_budget_ext(root):
    """Same inventory, with enough own attributes to exceed the detail budget."""
    build_ext(root)
    path = os.path.join(root, "Documents", "Заказ.xml")
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    attrs = "".join(f"<Attribute><Properties><Name>К_Поле{i}</Name></Properties></Attribute>"
                    for i in range(60))
    text = text.replace("</Properties><ChildObjects>",
                        "</Properties><ChildObjects>" + attrs, 1)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def write(root, rel, text):
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def run_rc(*args, cwd=None):
    proc = subprocess.run([sys.executable, "-B", *args], capture_output=True,
                          text=True, encoding="utf-8", cwd=cwd)
    return proc.returncode, proc.stdout, proc.stderr


def run(*args, cwd=None):
    rc, out, err = run_rc(*args, cwd=cwd)
    if rc != 0:
        raise AssertionError(f"{os.path.basename(args[0])} exited {rc}:\n{err}")
    return out


def body_of(text):
    """Body lines of a report: everything before the per-extension summary."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("=== Summary "):
            return lines[:i]
    return lines


FAILURES = []


def expect(label, output, present=(), absent=()):
    for s in present:
        if s not in output:
            FAILURES.append(f"{label}: missing {s!r}")
    for s in absent:
        if s in output:
            FAILURES.append(f"{label}: unexpected {s!r}")


def main():
    keep = "--keep-work-dir" in sys.argv
    work = tempfile.mkdtemp(prefix="cfe-diff-py-")
    ext = os.path.join(work, "ext")
    try:
        # The type map is a literal copy of the PowerShell canon (plus the local
        # Language entry); a wrong plural must not hide behind folder scanning.
        ps_text = open(os.path.join(os.path.dirname(CFE_DIFF), "cfe-diff.ps1"),
                       encoding="utf-8").read()
        ps_block = ps_text.split("$childTypeDirMap = @{", 1)[1].split("}", 1)[0]
        ps_map = dict(re.findall(r'"([A-Za-z]+)"="([A-Za-z]+)"', ps_block))
        py_text = open(CFE_DIFF, encoding="utf-8").read()
        py_block = py_text.split("CHILD_TYPE_DIR_MAP = {", 1)[1].split("\n}", 1)[0]
        py_map = dict(re.findall(r'"([A-Za-z]+)": "([A-Za-z]+)"', py_block))
        local_extra = {"Language": "Languages"}
        if ps_map != {k: v for k, v in py_map.items() if k not in local_extra}:
            diff = {k: (ps_map.get(k), py_map.get(k)) for k in set(ps_map) | set(py_map)
                    if ps_map.get(k) != py_map.get(k) and k not in local_extra}
            FAILURES.append(f"type map differs from cfe-diff.ps1: {diff}")
        if py_map.get("ChartOfAccounts") != "ChartsOfAccounts":
            FAILURES.append("type map: ChartOfAccounts must map to ChartsOfAccounts")

        build_ext(ext)

        # --- The overview: contract, inventory, form diff, modules ---
        out = run(CFE_DIFF, "-ExtensionPath", ext)
        expect("overview", out, present=[
            "=== cfe-diff overview: Контракт (Patch) ===",
            "NamePrefix: К_",
            "[CONFIGURATION] root modules — 1 interceptor, 1 own method, module code",
            '&После("ПриНачалеРаботыСистемы")',
            "method К_Корневой",
            "[BORROWED]   Catalog.Товар — ",
            "3 interceptors", "2 own methods", "module code",
            "own 1 attribute", "own 1 attribute in ТС",
            "own 1 template", "own 1 command", "1 borrowed template replaced",
            "1 form changed", "1 extended property",
            "attribute К_Флаг",
            "attribute ТС.К_Колонка",
            "template К_Свой",
            "command К_Команда",
            "Template.К_Замена (borrowed, content replaced)",
            '&После("ПриЗаписи")',
            '&After("ПриЗаписи2")',
            "method К_Своя",
            "method К_СвояФормы",
            "module code outside methods",
            "(no interceptors)",
            "Catalogs/Товар/Forms/Форма/Ext/Form.xml: ",
            "+ [Group:V] Группа (first)",
            "> [Input] Поле1: moved to Группа (first)",
            "> [Button] Кнопка: moved to Группа (after: Поле1)",
            "+ [Input] Поле3 (after: Поле2)",
            "~ [Input] Поле2: +ReadOnly=true",
            "+ Таблица.Своя: string",
            "+ К -> КПосле",
            "+ Парам",
            "OnOpen[After] -> К_Обработчик",
            "+ rule Поле1: ЦветТекста",
            "~ +Title=Новый заголовок",
            "~ CommandInterface changed",
            "! removed (unexpected): Поле4",
            "[BORROWED]   ChartOfAccounts.План — 1 interceptor, 1 own method",
            "ChartsOfAccounts/План/Ext/ObjectModule.bsl:",
            "method К_ПланСвоя",
            "[BORROWED]   CommonForm.Печать — 1 interceptor",
            '&После("ПриСозданииНаСервере")',
            "+ К_ВРеестр -> К_ВРеестрПосле[After]",
            "[OWN]        Auxiliary.Свой — 1 field",
            "[OWN]        Bot.Бот",
            "=== Summary Контракт: 5 borrowed (4 changed, 1 without changes), "
            "2 own objects ===",
            "Borrowed without changes: Language 1",
            "=== Unclassified files: 1 ===",
            "[UNCLASSIFIED] Catalogs/Товар/Ext/Help.xml",
        ], absent=["unknown type", "file not found", "removed (unexpected): Поле1",
                   "template К_Замена (own", "method К_Обработчик", "TRUNCATED",
                   "Details omitted", "[INFO] -Name"])

        # The form headline carries the same counts as its body.
        if "+2 elements, ~3 elements" not in out:
            FAILURES.append("overview: form headline does not match its body")

        # --- -Expand: the folded unchanged object becomes visible ---
        out_expand = run(CFE_DIFF, "-ExtensionPath", ext, "-Expand", "*")
        expect("-Expand *", out_expand, present=[
            "Borrowed without changes:",
            "    Language: Русский",
            "=== Unclassified files: 1 ===",
        ], absent=["Borrowed without changes: Language 1", "Hint: use -Expand"])
        out_one = run(CFE_DIFF, "-ExtensionPath", ext, "-Expand", "Language.Русский")
        expect("-Expand one", out_one, present=[
            "[BORROWED]   Language.Русский — no changes",
        ], absent=["Borrowed without changes:", "Hint: use -Expand"])

        # --- -Name narrows, shows details and says how narrow it is ---
        out_name = run(CFE_DIFF, "-ExtensionPath", ext, "-Name", "Catalog.Товар")
        expect("-Name", out_name, present=[
            "[BORROWED]   Catalog.Товар — ",
            "attribute К_Флаг",
            "[CONFIGURATION] root modules — ",
            "[INFO] -Name: report narrowed to 1/7 object(s).",
            "=== Summary Контракт: 1 borrowed, 0 own objects ===",
            "[UNCLASSIFIED] Catalogs/Товар/Ext/Help.xml",
        ], absent=["[OWN]", "[BORROWED]   Document.Заказ", "Language"])
        out_miss = run(CFE_DIFF, "-ExtensionPath", ext, "-Name", "Catalog.Нет")
        expect("-Name miss", out_miss, present=[
            "[INFO] -Name: no object matches 'Catalog.Нет'",
            "[INFO] -Name: report narrowed to 0/7 object(s).",
        ])

        # --- Detail budget: whole report vs. -Name details ---
        big = os.path.join(work, "big")
        build_budget_ext(big)
        out_big = run(CFE_DIFF, "-ExtensionPath", big)
        expect("detail budget", out_big, present=[
            "Details omitted (",
            "Use -Name <Type.Name>[,<Type.Name>] for item details.",
        ], absent=["attribute К_Флаг", "(no interceptors)"])
        ids = ("Language.Русский,Document.Заказ,CommonForm.Печать,"
               "ChartOfAccounts.План,Auxiliary.Свой,Bot.Бот,Catalog.Товар")
        out_big_name = run(CFE_DIFF, "-ExtensionPath", big, "-Limit", "100000",
                           "-Name", ids)
        expect("-Name restores details", out_big_name, present=[
            "attribute К_Флаг",
            "(no interceptors)",
            "[CONFIGURATION] root modules — ",
            "[INFO] -Name: report narrowed to 7/7 object(s).",
        ], absent=["Details omitted", "TRUNCATED"])

        # --- Pagination of the body; the footer always stays ---
        full = run(CFE_DIFF, "-ExtensionPath", ext, "-Limit", "100000")
        full_body = body_of(full)
        total = len(full_body)
        paged = run(CFE_DIFF, "-ExtensionPath", ext, "-Limit", "5", "-Offset", "3")
        paged_lines = paged.splitlines()
        want_offset = f"[INFO] Offset 3: body starts at line 4 of {total}."
        if not paged_lines or paged_lines[0] != want_offset:
            FAILURES.append(f"paging: missing offset marker {want_offset!r}")
        marker = [i for i, l in enumerate(paged_lines) if l.startswith("[TRUNCATED]")]
        if not marker:
            FAILURES.append("paging: no [TRUNCATED] marker")
        elif paged_lines[1:marker[0]] != full_body[3:8]:
            FAILURES.append("paging: body slice does not match -Offset/-Limit")
        want = f"[TRUNCATED] Shown 5 of {total} lines. Use -Offset 8 to continue."
        if want not in paged:
            FAILURES.append(f"paging: missing {want!r}")
        # An offset page that happens to reach the end still must not look like
        # the start of the report.
        tail_page = run(CFE_DIFF, "-ExtensionPath", ext, "-Limit", "100000", "-Offset", "3")
        expect("offset page", tail_page, present=[want_offset], absent=["[TRUNCATED]"])
        tail_lines = tail_page.splitlines()
        if tail_lines[1:1 + len(full_body) - 3] != full_body[3:]:
            FAILURES.append("offset page: body does not start at the requested line")
        beyond = run(CFE_DIFF, "-ExtensionPath", ext, "-Limit", "5",
                     "-Offset", str(total + 5))
        expect("paging beyond", beyond, present=[
            f"[INFO] Offset {total + 5} exceeds total lines ({total}).",
            "=== Summary Контракт:",
        ], absent=["[TRUNCATED]"])

        # --- -OutFile: BOM, message, same lines as stdout ---
        target = os.path.join(work, "report.txt")
        out_file = run(CFE_DIFF, "-ExtensionPath", ext, "-OutFile", target)
        expect("-OutFile message", out_file, present=[f"Output written to {target}"])
        with open(target, "rb") as fh:
            if fh.read(3) != b"\xef\xbb\xbf":
                FAILURES.append("-OutFile: no UTF-8 BOM")
        with open(target, encoding="utf-8-sig") as fh:
            if fh.read().splitlines() != out.splitlines():
                FAILURES.append("-OutFile: saved report differs from stdout")

        # --- Mode compatibility: A is overview, transfer modes point away ---
        out_a = run(CFE_DIFF, "-ExtensionPath", ext, "-Mode", "A")
        if out_a != out:
            FAILURES.append("cfe-diff -Mode A is not identical to overview")
        for mode in ("B", "transfer", "check-transfer"):
            rc, _out, err = run_rc(CFE_DIFF, "-ExtensionPath", ext, "-Mode", mode)
            if rc != 1 or "cfe-transfer" not in err:
                FAILURES.append(f"-Mode {mode}: rc={rc} {err!r}")
        rc, _out, err = run_rc(CFE_DIFF, "-ExtensionPath", ext, "-Mode", "C")
        if rc != 1 or "Invalid -Mode" not in err:
            FAILURES.append(f"invalid -Mode: rc={rc} {err!r}")

        # --- Path forms: a file, a parent folder, a comma list, refusals ---
        out_file_path = run(CFE_DIFF, "-ExtensionPath",
                            os.path.join(ext, "Configuration.xml"))
        expect("file path", out_file_path, present=["=== cfe-diff overview: Контракт"])
        parent = os.path.join(work, "parent")
        os.makedirs(parent)
        shutil.copytree(ext, os.path.join(parent, "A"))
        second = os.path.join(parent, "B")
        build_ext(second)
        write(second, "Configuration.xml", config("Второе", "В_", "<Bot>Бот</Bot>"))
        out_parent = run(CFE_DIFF, "-ExtensionPath", parent)
        expect("parent folder", out_parent, present=[
            "=== cfe-diff overview: Контракт",
            "=== cfe-diff overview: Второе",
            "=== Unclassified files: 1 in Контракт ===",
        ])
        out_list = run(CFE_DIFF, "-ExtensionPath",
                       os.path.join(parent, "A") + "," + second)
        expect("comma list", out_list, present=[
            "=== cfe-diff overview: Контракт", "=== cfe-diff overview: Второе"])
        not_ext = os.path.join(work, "not-ext")
        write(not_ext, "Configuration.xml", HEAD + "<Configuration><Properties>"
              "<Name>НеРасширение</Name></Properties></Configuration>\n" + TAIL)
        rc, _out, err = run_rc(CFE_DIFF, "-ExtensionPath", not_ext)
        if rc != 1 or "Not an extension" not in err:
            FAILURES.append(f"not-an-extension: rc={rc} {err!r}")
        rc, _out, err = run_rc(CFE_DIFF, "-ExtensionPath", os.path.join(work, "absent"))
        if rc != 1 or "Extension not found" not in err:
            FAILURES.append(f"missing extension: rc={rc} {err!r}")
        empty = os.path.join(work, "empty")
        os.makedirs(empty)
        rc, _out, err = run_rc(CFE_DIFF, "-ExtensionPath", empty)
        if rc != 1 or "no extension subfolders" not in err:
            FAILURES.append(f"empty folder: rc={rc} {err!r}")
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
    print("=== cfe-diff python regression: all checks passed ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
