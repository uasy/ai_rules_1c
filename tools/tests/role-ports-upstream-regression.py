#!/usr/bin/env python3
"""Focused parity checks for the Python 1c-role-* ports against upstream 4a8f523.

Run: python -B tools/tests/role-ports-upstream-regression.py

The upstream .ps1 contracts (role-compile v1.51, role-edit v1.12, role-info v1.7,
role-validate v1.10) are exercised through the real CLI of each .py port: the rights
tables and nested kinds, service-root expansion, the measured rights closure, canonical
order of <object>/<right>, dropping values equal to the role default, format versions,
ChildObjects registration, RLS / templates / synonyms, and refusals before a write.

Every fixture is synthetic XML materialized into a temp directory with exact bytes
(BOM, EOL, final newline); no 1C platform, infobase or network is touched. The local
safety contracts are pinned as well: the support guard still refuses an unreadable
ParentConfigurations.bin, role-edit refuses a missing Python validator before writing,
and its auto-validation propagates the validator exit code.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from lxml import etree

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "content/skills/1c-metadata-manage/tools"
COMPILE = TOOLS / "1c-role-compile/scripts/role-compile.py"
EDIT = TOOLS / "1c-role-edit/scripts/role-edit.py"
INFO = TOOLS / "1c-role-info/scripts/role-info.py"
VALIDATE = TOOLS / "1c-role-validate/scripts/role-validate.py"

MD_NS = "http://v8.1c.ru/8.3/MDClasses"
RIGHTS_NS = "http://v8.1c.ru/8.2/roles"
V8_NS = "http://v8.1c.ru/8.1/data/core"

CONFIG_UUID = "11111111-2222-3333-4444-555555555555"
ROLE_UUID = "aaaaaaaa-0000-0000-0000-000000000001"
CATALOG_UUID = "bbbbbbbb-0000-0000-0000-000000000001"
ATTRIBUTE_UUID = "bbbbbbbb-0000-0000-0000-000000000002"


def write_xml(path, text, bom=False, crlf=False, final_nl=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    body = text.replace("\n", "\r\n") if crlf else text
    if final_nl and not body.endswith("\r\n" if crlf else "\n"):
        body += "\r\n" if crlf else "\n"
    data = (b"\xef\xbb\xbf" if bom else b"") + body.encode("utf-8")
    path.write_bytes(data)


def config_xml(version="2.17", children=(), empty_child_objects=False):
    child_lines = "".join("\n\t\t\t" + item for item in children)
    if empty_child_objects:
        child_block = "\t\t<ChildObjects/>"
    elif children:
        child_block = f"\t\t<ChildObjects>{child_lines}\n\t\t</ChildObjects>"
    else:
        child_block = "\t\t<ChildObjects/>"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<MetaDataObject xmlns="{MD_NS}" xmlns:v8="{V8_NS}" version="{version}">\n'
        f'\t<Configuration uuid="{CONFIG_UUID}">\n'
        "\t\t<Properties><Name>Тест</Name></Properties>\n"
        f"{child_block}\n"
        "\t</Configuration>\n"
        "</MetaDataObject>"
    )


def role_metadata_xml(name, version="2.17", role_uuid=ROLE_UUID,
                      synonym="Роль", comment=""):
    comment_xml = f"<Comment>{comment}</Comment>" if comment else "<Comment/>"
    synonym_xml = (
        "<Synonym><v8:item><v8:lang>ru</v8:lang>"
        f"<v8:content>{synonym}</v8:content></v8:item></Synonym>") if synonym else "<Synonym/>"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<MetaDataObject xmlns="{MD_NS}" xmlns:v8="{V8_NS}" version="{version}">\n'
        f'\t<Role uuid="{role_uuid}">\n'
        "\t\t<Properties>\n"
        f"\t\t\t<Name>{name}</Name>\n"
        f"\t\t\t{synonym_xml}\n"
        f"\t\t\t{comment_xml}\n"
        "\t\t</Properties>\n"
        "\t</Role>\n"
        "</MetaDataObject>"
    )


def rights_xml(objects, version="2.17", sfno="false", sfab="true", templates=()):
    """objects: [{'name': ..., 'rights': [(name, value, restrictions?)]}]
    restrictions: [{'fields': [...], 'condition': '...'}].
    """
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<Rights xmlns="{RIGHTS_NS}" xmlns:xs="http://www.w3.org/2001/XMLSchema" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        f'xsi:type="Rights" version="{version}">',
        f"\t<setForNewObjects>{sfno}</setForNewObjects>",
        f"\t<setForAttributesByDefault>{sfab}</setForAttributesByDefault>",
        "\t<independentRightsOfChildObjects>false</independentRightsOfChildObjects>",
    ]
    for obj in objects:
        lines.append("\t<object>")
        lines.append(f"\t\t<name>{obj['name']}</name>")
        for right in obj["rights"]:
            right_name, value = right[0], right[1]
            restrictions = right[2] if len(right) > 2 else []
            lines.append("\t\t<right>")
            lines.append(f"\t\t\t<name>{right_name}</name>")
            lines.append(f"\t\t\t<value>{value}</value>")
            for restriction in restrictions:
                lines.append("\t\t\t<restrictionByCondition>")
                for field_name in restriction.get("fields", []):
                    lines.append(f"\t\t\t\t<field>{field_name}</field>")
                condition = restriction.get("condition")
                if condition:
                    condition = (condition.replace("&", "&amp;").replace("<", "&lt;")
                                 .replace(">", "&gt;"))
                    lines.append(f"\t\t\t\t<condition>{condition}</condition>")
                else:
                    lines.append("\t\t\t\t<condition/>")
                lines.append("\t\t\t</restrictionByCondition>")
            lines.append("\t\t</right>")
        lines.append("\t</object>")
    for template in templates:
        lines.append("\t<restrictionTemplate>")
        lines.append(f"\t\t<name>{template['name']}</name>")
        lines.append(f"\t\t<condition>{template['condition']}</condition>")
        lines.append("\t</restrictionTemplate>")
    lines.append("</Rights>")
    return "\n".join(lines)


def catalog_xml(name, attributes=(), sections=(), catalog_uuid=CATALOG_UUID):
    children = []
    for index, attribute in enumerate(attributes, start=1):
        attribute_name, attribute_uuid = attribute
        children.append(
            f'<Attribute uuid="{attribute_uuid}"><Properties><Name>{attribute_name}</Name>'
            "</Properties></Attribute>")
    for index, section in enumerate(sections, start=1):
        section_name, section_uuid, section_attributes = section
        inner = "".join(
            f'<Attribute uuid="{a_uuid}"><Properties><Name>{a_name}</Name></Properties></Attribute>'
            for a_name, a_uuid in section_attributes)
        children.append(
            f'<TabularSection uuid="{section_uuid}"><Properties><Name>{section_name}</Name>'
            f"</Properties><ChildObjects>{inner}</ChildObjects></TabularSection>")
    body = "".join(children)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<MetaDataObject xmlns="{MD_NS}" xmlns:v8="{V8_NS}" version="2.17">\n'
        f'\t<Catalog uuid="{catalog_uuid}">\n'
        f"\t\t<Properties><Name>{name}</Name></Properties>\n"
        f"\t\t<ChildObjects>{body}</ChildObjects>\n"
        "\t</Catalog>\n"
        "</MetaDataObject>"
    )


def http_service_xml(name, methods=("GET", "POST")):
    method_xml = "".join(
        f'<Method uuid="cccccccc-0000-0000-0000-00000000000{index}">'
        f"<Properties><Name>{method}</Name></Properties></Method>"
        for index, method in enumerate(methods, start=3))
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<MetaDataObject xmlns="{MD_NS}" xmlns:v8="{V8_NS}" version="2.17">\n'
        '\t<HTTPService uuid="cccccccc-0000-0000-0000-000000000001">\n'
        f"\t\t<Properties><Name>{name}</Name></Properties>\n"
        "\t\t<ChildObjects>\n"
        '\t\t\t<URLTemplate uuid="cccccccc-0000-0000-0000-000000000002">'
        "<Properties><Name>Files</Name></Properties><ChildObjects>"
        f"{method_xml}</ChildObjects></URLTemplate>\n"
        "\t\t</ChildObjects>\n"
        "\t</HTTPService>\n"
        "</MetaDataObject>"
    )


class RolePortsUpstreamRegression(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="role ports ")
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name).resolve()
        self.src = self.project / "src"
        self.src.mkdir()
        self.env = dict(os.environ)
        self.env["PYTHONIOENCODING"] = "utf-8"

    # --- helpers ---------------------------------------------------------
    def write_config(self, version="2.17", role_names=(), extra_children=(),
                     empty_child_objects=False):
        children = [f"<Role>{name}</Role>" for name in role_names]
        children.extend(extra_children)
        write_xml(self.src / "Configuration.xml",
                  config_xml(version, children, empty_child_objects))

    def write_role(self, name="Менеджер", rights=None, metadata=None,
                   rights_version="2.17", role_version="2.17"):
        write_xml(self.src / "Roles" / f"{name}.xml",
                  metadata or role_metadata_xml(name, role_version))
        write_xml(self.src / "Roles" / name / "Ext" / "Rights.xml",
                  rights if rights is not None
                  else rights_xml([{"name": "Catalog.Товары",
                                    "rights": [("Read", "true")]}],
                                  version=rights_version))

    def run_tool(self, script, *args, cwd=None, env=None):
        run_env = dict(self.env)
        run_env.update(env or {})
        return subprocess.run(
            [sys.executable, "-B", str(script), *[str(arg) for arg in args]],
            cwd=str(cwd or self.project), capture_output=True, text=True,
            encoding="utf-8", errors="replace", env=run_env)

    def compile(self, definition, *args, cwd=None):
        json_path = self.project / "role.json"
        json_path.write_text(json.dumps(definition, ensure_ascii=False), encoding="utf-8")
        return self.run_tool(COMPILE, "-JsonPath", json_path, "-OutputDir", "src",
                             *args, cwd=cwd)

    def edit(self, role_path, *args, cwd=None):
        return self.run_tool(EDIT, "-RolePath", role_path, *args, cwd=cwd)

    def rights_path(self, name="Менеджер"):
        return self.src / "Roles" / name / "Ext" / "Rights.xml"

    def parsed_rights(self, name="Менеджер"):
        return etree.parse(str(self.rights_path(name))).getroot()

    def object_map(self, name="Менеджер"):
        root = self.parsed_rights(name)
        result = {}
        for obj in root:
            if etree.QName(obj.tag).localname != "object":
                continue
            obj_name = ""
            rights = {}
            for node in obj:
                local = etree.QName(node.tag).localname
                if local == "name":
                    obj_name = node.text or ""
                elif local == "right":
                    right_name = value = ""
                    for inner in node:
                        if etree.QName(inner.tag).localname == "name":
                            right_name = inner.text or ""
                        elif etree.QName(inner.tag).localname == "value":
                            value = inner.text or ""
                    rights[right_name] = value
            result[obj_name] = rights
        return result

    # --- role-compile ----------------------------------------------------
    def test_compile_writes_canonical_rights_and_registers_the_role(self):
        self.write_config(role_names=("БазовыеПрава",),
                          extra_children=("<Catalog>Товары</Catalog>",))
        write_xml(self.src / "Catalogs" / "Товары.xml",
                  catalog_xml("Товары", [("Цена", ATTRIBUTE_UUID)]))
        run = self.compile({
            "name": "Менеджер",
            "synonym": "Менеджер продаж",
            "comment": "Тест",
            "setForAttributesByDefault": False,
            "objects": [
                "Справочник.Товары: @view",
                {"name": "Справочник.Товары.Реквизит.Цена",
                 "rights": {"Редактирование": True}},
            ],
        })
        self.assertEqual(0, run.returncode, run.stderr)
        objects = self.object_map()
        self.assertEqual(["Catalog.Товары", "Catalog.Товары.Attribute.Цена"],
                         list(objects))
        catalog_rights = objects["Catalog.Товары"]
        self.assertEqual(["Read", "View", "InputByString"], list(catalog_rights))
        attribute_rights = objects["Catalog.Товары.Attribute.Цена"]
        self.assertEqual(["View", "Edit"], list(attribute_rights))

        metadata = (self.src / "Roles" / "Менеджер.xml").read_bytes()
        self.assertTrue(metadata.startswith(b"\xef\xbb\xbf"))
        self.assertIn("Менеджер продаж".encode("utf-8"), metadata)
        self.assertIn(b"<Comment>\xd0\xa2\xd0\xb5\xd1\x81\xd1\x82</Comment>", metadata)
        self.assertFalse(metadata.endswith(b"\n"))

        config_text = (self.src / "Configuration.xml").read_text(encoding="utf-8-sig")
        self.assertLess(config_text.index("<Role>БазовыеПрава</Role>"),
                        config_text.index("<Role>Менеджер</Role>"))

    def test_compile_translates_only_type_positions(self):
        """v1.51: only Type positions translate; a name that looks like a type stays."""
        self.write_config(role_names=(), extra_children=("<Catalog>Документ</Catalog>",))
        write_xml(self.src / "Catalogs" / "Документ.xml",
                  catalog_xml("Документ", [("ИНН", ATTRIBUTE_UUID)]))
        run = self.compile({
            "name": "Позиции",
            "setForAttributesByDefault": False,
            "objects": [
                "Справочник.Документ.Реквизит.ИНН: @view",
            ],
        })
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual(["Catalog.Документ.Attribute.ИНН"], list(self.object_map("Позиции")))

    def test_compile_accepts_any_case_of_alias_and_english_name(self):
        """v1.51: the canon lookup is case-insensitive for synonyms and English names."""
        self.write_config(role_names=(), extra_children=("<Catalog>Товары</Catalog>",))
        write_xml(self.src / "Catalogs" / "Товары.xml", catalog_xml("Товары", []))
        run = self.compile({
            "name": "Регистр",
            "setForAttributesByDefault": False,
            "objects": ["catalog.Товары: read"],
        })
        self.assertEqual(0, run.returncode, run.stderr)
        objects = self.object_map("Регистр")
        self.assertEqual(["Catalog.Товары"], list(objects))
        self.assertEqual(["Read"], list(objects["Catalog.Товары"]))

    def test_compile_refusal_writes_nothing(self):
        self.write_config(role_names=("Старая",))
        before = (self.src / "Configuration.xml").read_bytes()
        run = self.compile({"name": "Плохая",
                            "objects": ["Перечисление.Виды: Чтение"]})
        self.assertEqual(1, run.returncode)
        self.assertIn("не имеет прав", run.stderr)
        self.assertFalse((self.src / "Roles").exists())
        self.assertEqual(before, (self.src / "Configuration.xml").read_bytes())

    def test_compile_refuses_existing_role_and_force_replaces_it(self):
        self.write_config(role_names=("Готово",))
        self.write_role("Готово", rights=None)
        before_uuid = etree.parse(str(self.src / "Roles" / "Готово.xml")).getroot(
        )[0].get("uuid")

        run = self.compile({"name": "Готово", "objects": ["Catalog.Товары: Read"]})
        self.assertEqual(1, run.returncode)
        self.assertIn("уже существует", run.stderr)
        after_uuid = etree.parse(str(self.src / "Roles" / "Готово.xml")).getroot(
        )[0].get("uuid")
        self.assertEqual(before_uuid, after_uuid)

        forced = self.compile({"name": "Готово", "objects": ["Catalog.Товары: Read"]},
                              "-Force")
        self.assertEqual(0, forced.returncode, forced.stderr)
        new_uuid = etree.parse(str(self.src / "Roles" / "Готово.xml")).getroot(
        )[0].get("uuid")
        self.assertNotEqual(before_uuid, new_uuid)

    def test_compile_expands_a_service_root_to_leaves(self):
        self.write_config()
        write_xml(self.src / "HTTPServices" / "API.xml", http_service_xml("API"))
        run = self.compile({"name": "Сервис",
                            "objects": ["HTTPСервис.API: Использование"]})
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("раскрыт", run.stdout)
        self.assertEqual(
            ["HTTPService.API.URLTemplate.Files.Method.GET",
             "HTTPService.API.URLTemplate.Files.Method.POST"],
            list(self.object_map("Сервис")))

    def test_compile_service_without_metadata_is_refused_before_write(self):
        self.write_config()
        run = self.compile({"name": "Сервис",
                            "objects": ["HTTPСервис.Нет: Использование"]})
        self.assertEqual(1, run.returncode)
        self.assertIn("метаданные сервиса не найдены", run.stderr)
        self.assertFalse((self.src / "Roles").exists())

    def test_compile_drops_a_value_equal_to_the_role_default(self):
        self.write_config()
        write_xml(self.src / "Catalogs" / "Товары.xml",
                  catalog_xml("Товары", [("Цена", ATTRIBUTE_UUID)]))
        run = self.compile({
            "name": "Умолчание",
            "objects": [{"name": "Справочник.Товары.Реквизит.Цена",
                         "rights": {"Просмотр": True}}],
        })
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("Не записаны права", run.stderr)
        rights = (self.rights_path("Умолчание")).read_text(encoding="utf-8-sig")
        self.assertNotIn("<object>", rights)

    def test_compile_format_2_21_adds_the_palette_namespace(self):
        self.write_config(version="2.21")
        run = self.compile({"name": "Новая",
                            "objects": ["Catalog.Товары: Read"]})
        self.assertEqual(0, run.returncode, run.stderr)
        metadata = (self.src / "Roles" / "Новая.xml").read_text(encoding="utf-8-sig")
        self.assertIn('xmlns:pal="http://v8.1c.ru/8.1/data/ui/colors/palette"',
                      metadata)
        self.assertIn('version="2.21"', metadata)
        rights = self.rights_path("Новая").read_text(encoding="utf-8-sig")
        self.assertIn('version="2.21"', rights)
        self.assertNotIn("xmlns:pal=", rights)

    def test_compile_registration_byname_from_dev_env(self):
        self.write_config(role_names=("A", "C"))
        (self.project / ".dev.env").write_text("NEW_OBJECT_POSITION=byName\n",
                                               encoding="utf-8")
        run = self.compile({"name": "B", "objects": ["Catalog.Товары: Read"]})
        self.assertEqual(0, run.returncode, run.stderr)
        config_text = (self.src / "Configuration.xml").read_text(encoding="utf-8-sig")
        self.assertLess(config_text.index("<Role>A</Role>"), config_text.index("<Role>B</Role>"))
        self.assertLess(config_text.index("<Role>B</Role>"), config_text.index("<Role>C</Role>"))

    def test_compile_registration_uses_the_canonical_type_group_order(self):
        self.write_config(extra_children=("<Catalog>Товары</Catalog>",))
        run = self.compile({"name": "Роль", "objects": ["Catalog.Товары: Read"]})
        self.assertEqual(0, run.returncode, run.stderr)
        config_text = (self.src / "Configuration.xml").read_text(encoding="utf-8-sig")
        self.assertLess(config_text.index("<Role>Роль</Role>"),
                        config_text.index("<Catalog>Товары</Catalog>"))

    def test_compile_reads_utf16_bom_and_refuses_non_utf8(self):
        self.write_config()
        json_path = self.project / "utf16.json"
        json_path.write_bytes(
            b"\xff\xfe" + json.dumps({"name": "Роль", "objects": ["Catalog.Товары: Read"]},
                                     ensure_ascii=False).encode("utf-16-le"))
        run = self.run_tool(COMPILE, "-JsonPath", "utf16.json", "-OutputDir", "src")
        self.assertEqual(0, run.returncode, run.stderr)

        bad = self.project / "cp1251.json"
        bad.write_bytes('{"name":"Роль"}'.encode("cp1251"))
        bad_run = self.run_tool(COMPILE, "-JsonPath", "cp1251.json", "-OutputDir", "src")
        self.assertEqual(1, bad_run.returncode)
        self.assertIn("UTF-8", bad_run.stderr)

    def test_compile_support_guard_refuses_an_unreadable_state(self):
        self.write_config()
        (self.src / "Ext").mkdir()
        (self.src / "Ext" / "ParentConfigurations.bin").write_bytes(
            b"{broken support state " + b"x" * 40)
        run = self.compile({"name": "Роль", "objects": ["Catalog.Товары: Read"]})
        self.assertEqual(1, run.returncode)
        self.assertIn("support-guard", run.stderr)
        self.assertFalse((self.src / "Roles").exists())

    def test_compile_configuration_closure_keeps_legacy_window_modes(self):
        self.write_config(version="2.17")
        run = self.compile({"name": "Окна",
                            "objects": ["Конфигурация: ТонкийКлиент"]})
        self.assertEqual(0, run.returncode, run.stderr)
        rights = self.object_map("Окна")["Configuration"]
        for right in ("MainWindowModeNormal", "MainWindowModeWorkplace",
                      "MainWindowModeEmbeddedWorkplace", "MainWindowModeFullscreenWorkplace",
                      "MainWindowModeKiosk", "AnalyticsSystemClient"):
            self.assertEqual("true", rights.get(right), right)

    # --- role-validate ---------------------------------------------------
    def test_validate_accepts_the_new_rights_tables(self):
        self.write_config(role_names=("Менеджер",))
        self.write_role(rights=rights_xml([
            {"name": "CalculationRegister.Начисления",
             "rights": [("Update", "true"), ("Edit", "true")]},
            {"name": "ExternalDataSource.База",
             "rights": [("Use", "true"), ("Administration", "true")]},
            {"name": "BusinessProcess.Процесс",
             "rights": [("InteractiveDeleteMarked", "true")]},
        ]))
        run = self.run_tool(VALIDATE, "-RightsPath", "src/Roles/Менеджер")
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertIn("Validation OK", run.stdout)

    def test_validate_nested_kinds_and_owner_binding(self):
        self.write_config(role_names=("Менеджер",))
        self.write_role(rights=rights_xml([
            {"name": "Catalog.Товары.Field.Цена", "rights": [("View", "true")]},
            {"name": "ExternalDataSource.База.Cube.Куб.Dimension.Измерение",
             "rights": [("Edit", "true")]},
        ]))
        run = self.run_tool(VALIDATE, "-RightsPath", "src/Roles/Менеджер")
        self.assertEqual(1, run.returncode)
        self.assertIn("вид 'Field' бывает только у ExternalDataSource", run.stdout)
        self.assertIn("право 'Edit' недопустимо для вида 'Dimension'", run.stdout)

    def test_validate_whole_service_right_is_an_error(self):
        self.write_config(role_names=("Менеджер",))
        self.write_role(rights=rights_xml([
            {"name": "HTTPService.API", "rights": [("Use", "true")]},
        ]))
        run = self.run_tool(VALIDATE, "-RightsPath", "src/Roles/Менеджер")
        self.assertEqual(1, run.returncode)
        self.assertIn("право на сервис целиком не действует", run.stdout)
        self.assertIn("URLTemplate", run.stdout)

    def test_validate_type_diagnostics(self):
        self.write_config(role_names=("Менеджер",))
        self.write_role(rights=rights_xml([
            {"name": "Enum.Виды", "rights": [("Read", "true")]},
            {"name": "Typo.Объект", "rights": [("Read", "true")]},
        ]))
        run = self.run_tool(VALIDATE, "-RightsPath", "src/Roles/Менеджер")
        self.assertEqual(1, run.returncode)
        self.assertIn("не имеет прав в роли", run.stdout)
        self.assertIn("неизвестный тип объекта", run.stdout)

    def test_validate_format_version_descriptor_and_dump(self):
        self.write_config(role_names=("Менеджер",), version="2.20")
        self.write_role(rights_version="2.17", role_version="2.20")
        run = self.run_tool(VALIDATE, "-RightsPath", "src/Roles/Менеджер")
        self.assertEqual(1, run.returncode)
        self.assertIn("отличается от дескриптора роли", run.stdout)

        self.write_role(rights_version="2.17", role_version="2.17")
        dump_run = self.run_tool(VALIDATE, "-RightsPath", "src/Roles/Менеджер")
        self.assertEqual(0, dump_run.returncode, dump_run.stdout)
        self.assertIn("отличается от выгрузки", dump_run.stdout)

    def test_validate_stops_after_max_errors(self):
        self.write_config(role_names=("Менеджер",))
        self.write_role(rights=rights_xml([
            {"name": f"Bogus.Объект{index}", "rights": [("Read", "true")]}
            for index in range(5)
        ]))
        run = self.run_tool(VALIDATE, "-RightsPath", "src/Roles/Менеджер",
                            "-MaxErrors", "2")
        self.assertEqual(1, run.returncode)
        self.assertIn("Stopped after 2 errors", run.stdout)
        self.assertNotIn(" objects, ", run.stdout)

    def test_validate_positional_path_and_outfile(self):
        self.write_config(role_names=("Менеджер",))
        self.write_role()
        out_file = self.project / "report.txt"
        run = self.run_tool(VALIDATE, "src/Roles/Менеджер", "-OutFile", out_file)
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        raw = out_file.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertIn("Validation OK", raw.decode("utf-8-sig"))

        extra = self.run_tool(VALIDATE, "src/Roles/Менеджер", "src/Roles/Менеджер.xml")
        self.assertNotEqual(0, extra.returncode)
        self.assertFalse((self.src / "Roles" / "Менеджер.xml").read_text(
            encoding="utf-8-sig").startswith("=== Validation"))

    def test_info_accepts_a_positional_path_and_writes_bom(self):
        self.write_config(role_names=("Менеджер",))
        self.write_role()
        out_file = self.project / "info.txt"
        run = self.run_tool(INFO, "src/Roles/Менеджер/Ext/Rights.xml",
                            "-OutFile", out_file)
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        raw = out_file.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        text = raw.decode("utf-8-sig")
        self.assertIn("Менеджер", text)
        self.assertIn("Read", text)

    # --- role-edit -------------------------------------------------------
    def edit_fixture(self, objects=None, sfno="false", sfab="true",
                     rights_version="2.17", bom=False, crlf=False, final_nl=False,
                     templates=()):
        self.write_config(role_names=("Менеджер",))
        write_xml(self.src / "Catalogs" / "Товары.xml",
                  catalog_xml("Товары", [("Цена", ATTRIBUTE_UUID)]))
        write_xml(self.src / "Roles" / "Менеджер.xml",
                  role_metadata_xml("Менеджер"), bom=bom, crlf=crlf, final_nl=final_nl)
        write_xml(self.rights_path(),
                  rights_xml(objects or [{"name": "Catalog.Товары",
                                          "rights": [("Read", "true")]}],
                             version=rights_version, sfno=sfno, sfab=sfab,
                             templates=templates),
                  bom=bom, crlf=crlf, final_nl=final_nl)

    def test_edit_add_rights_closure_and_canonical_order(self):
        self.edit_fixture()
        run = self.edit("src/Roles/Менеджер", "-Operation", "add-rights",
                        "-Value", "Справочник.Товары: @edit", "-NoValidate")
        self.assertEqual(0, run.returncode, run.stderr)
        rights = self.object_map()["Catalog.Товары"]
        self.assertEqual(
            ["Read", "Insert", "Update", "Delete", "View", "InteractiveInsert", "Edit",
             "InteractiveSetDeletionMark", "InteractiveClearDeletionMark", "InputByString"],
            list(rights))
        self.assertIn("добавлено —", run.stdout)

    def test_edit_deny_rights_cascades_on_an_attribute(self):
        self.edit_fixture(objects=[
            {"name": "Catalog.Товары", "rights": [("Read", "true")]},
            {"name": "Catalog.Товары.Attribute.Цена", "rights": [("View", "true")]},
        ])
        run = self.edit("src/Roles/Менеджер", "-Operation", "deny-rights",
                        "-Value", "Справочник.Товары.Реквизит.Цена: Просмотр",
                        "-NoValidate")
        self.assertEqual(0, run.returncode, run.stderr)
        rights = self.object_map()["Catalog.Товары.Attribute.Цена"]
        self.assertEqual({"View": "false", "Edit": "false"}, rights)

    def test_edit_remove_rights_cascades_and_drops_the_empty_object(self):
        self.edit_fixture(objects=[
            {"name": "Catalog.Товары", "rights": [("Read", "true"), ("Update", "true")]},
        ])
        run = self.edit("src/Roles/Менеджер", "-Operation", "remove-rights",
                        "-Value", "Справочник.Товары: Чтение", "-NoValidate")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("каскадом", run.stdout)
        self.assertEqual({}, self.object_map())

    def test_edit_rls_fields_and_template_reference(self):
        self.edit_fixture()
        definition = self.project / "ops.json"
        definition.write_text(json.dumps([
            {"operation": "add-template",
             "value": "ByCompany(Company): Компания = &Company"},
            {"operation": "set-rls",
             "value": "Catalog.Товары.Read[Ссылка, Код]: #ByCompany(Company)"},
        ], ensure_ascii=False), encoding="utf-8")
        run = self.edit("src/Roles/Менеджер", "-DefinitionFile", definition,
                        "-NoValidate")
        self.assertEqual(0, run.returncode, run.stderr)
        root = self.parsed_rights()
        restrictions = [node for node in root.iter()
                        if etree.QName(node.tag).localname == "restrictionByCondition"]
        self.assertEqual(1, len(restrictions))
        fields = [node.text for node in restrictions[0]
                  if etree.QName(node.tag).localname == "field"]
        self.assertEqual(["Code", "Ref"], fields)
        templates = [node for node in root
                     if etree.QName(node.tag).localname == "restrictionTemplate"]
        self.assertEqual(1, len(templates))

    def test_edit_unknown_template_reference_warns(self):
        self.edit_fixture()
        run = self.edit("src/Roles/Менеджер", "-Operation", "set-rls",
                        "-Value", "Catalog.Товары.Read: #Missing(Ref)",
                        "-NoValidate")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("шаблон 'Missing'", run.stderr)

    def test_edit_invalid_definition_writes_nothing(self):
        self.edit_fixture()
        before = self.rights_path().read_bytes()
        definition = self.project / "ops.json"
        definition.write_text(json.dumps([
            {"operation": "add-rights", "value": "Catalog.Товары: Update"},
            {"operation": "bogus", "value": ""},
        ]), encoding="utf-8")
        run = self.edit("src/Roles/Менеджер", "-DefinitionFile", definition,
                        "-NoValidate")
        self.assertEqual(1, run.returncode)
        self.assertIn("Неизвестная операция", run.stderr)
        self.assertEqual(before, self.rights_path().read_bytes())

    def test_edit_auto_validation_propagates_the_exit_code(self):
        self.edit_fixture(objects=[
            {"name": "Catalog.Товары", "rights": [("Read", "true")]},
            {"name": "Catalog.Товары.Field.Цена", "rights": [("View", "true")]},
        ])
        run = self.edit("src/Roles/Менеджер", "-Operation", "add-rights",
                        "-Value", "Catalog.Товары: Update")
        self.assertEqual(1, run.returncode)
        self.assertIn("role-validate завершился с кодом 1", run.stderr)
        self.assertIn("Update", self.object_map()["Catalog.Товары"])

        no_validate = self.edit("src/Roles/Менеджер", "-Operation", "add-rights",
                                "-Value", "Catalog.Товары: Delete", "-NoValidate")
        self.assertEqual(0, no_validate.returncode, no_validate.stderr)

    def test_edit_missing_python_validator_is_refused_before_write(self):
        self.edit_fixture()
        before = self.rights_path().read_bytes()
        copied = self.project / "copied-tools"
        shutil.copytree(TOOLS / "1c-role-edit/scripts",
                        copied / "1c-role-edit/scripts")
        shutil.copytree(TOOLS / "1c-role-compile/scripts",
                        copied / "1c-role-compile/scripts")
        (copied / "_shared").mkdir()
        (copied / "_common").mkdir()
        for name in ("support_guard.py", "xml_eol.py"):
            shutil.copy2(TOOLS / "_shared" / name, copied / "_shared" / name)
        shutil.copy2(TOOLS / "_common" / "dev_env.py", copied / "_common" / "dev_env.py")

        run = self.run_tool(copied / "1c-role-edit/scripts/role-edit.py",
                            "-RolePath", "src/Roles/Менеджер",
                            "-Operation", "add-rights",
                            "-Value", "Catalog.Товары: Update")
        self.assertEqual(1, run.returncode)
        self.assertIn("role-validate не найден", run.stderr)
        self.assertEqual(before, self.rights_path().read_bytes())

    def test_edit_keeps_bom_crlf_and_final_newline(self):
        self.edit_fixture(bom=True, crlf=True, final_nl=True)
        run = self.edit("src/Roles/Менеджер", "-Operation", "add-rights",
                        "-Value", "Catalog.Товары: Update", "-NoValidate")
        self.assertEqual(0, run.returncode, run.stderr)
        raw = self.rights_path().read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"\r\n", raw)
        self.assertIsNone(re.search(b"(?<!\r)\n", raw), "a lone LF remained")
        self.assertTrue(raw.endswith(b"\r\n"))

    def test_edit_synonym_and_comment_leave_rights_untouched(self):
        self.edit_fixture()
        before_rights = self.rights_path().read_bytes()
        definition = self.project / "meta.json"
        definition.write_text(json.dumps([
            {"operation": "set-synonym", "value": "Новый менеджер"},
            {"operation": "set-comment", "value": "Новый комментарий"},
        ], ensure_ascii=False), encoding="utf-8")
        run = self.edit("src/Roles/Менеджер", "-DefinitionFile", definition,
                        "-NoValidate")
        self.assertEqual(0, run.returncode, run.stderr)
        metadata = etree.parse(str(self.src / "Roles" / "Менеджер.xml")).getroot()
        texts = [node.text for node in metadata.iter()
                 if etree.QName(node.tag).localname == "content"]
        self.assertEqual(["Новый менеджер"], texts)
        comments = [node.text for node in metadata.iter()
                    if etree.QName(node.tag).localname == "Comment"]
        self.assertEqual(["Новый комментарий"], comments)
        self.assertEqual(before_rights, self.rights_path().read_bytes())

    def test_edit_support_guard_refuses_an_unreadable_state(self):
        self.edit_fixture()
        before = self.rights_path().read_bytes()
        (self.src / "Ext").mkdir(exist_ok=True)
        (self.src / "Ext" / "ParentConfigurations.bin").write_bytes(
            b"{broken support state " + b"x" * 40)
        run = self.edit("src/Roles/Менеджер", "-Operation", "add-rights",
                        "-Value", "Catalog.Товары: Update", "-NoValidate")
        self.assertEqual(1, run.returncode)
        self.assertIn("support-guard", run.stderr)
        self.assertEqual(before, self.rights_path().read_bytes())

    def test_edit_set_rights_replaces_and_reports_dropped_rls(self):
        self.edit_fixture(objects=[{
            "name": "Catalog.Товары",
            "rights": [("Read", "true", [{"fields": [], "condition": "ГДЕ Истина"}])],
        }])
        run = self.edit("src/Roles/Менеджер", "-Operation", "set-rights",
                        "-Value", "Catalog.Товары: Read", "-NoValidate")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("снято ограничений RLS: 1", run.stdout)
        root = self.parsed_rights()
        self.assertEqual([], [node for node in root.iter()
                              if etree.QName(node.tag).localname
                              == "restrictionByCondition"])

    def test_edit_remove_template_reports_its_users(self):
        self.edit_fixture(objects=[{
            "name": "Catalog.Товары",
            "rights": [("Read", "true", [{"fields": [],
                                          "condition": "#ByCompany(Company)"}])],
        }], templates=({"name": "ByCompany(Company)", "condition": "Истина"},))
        run = self.edit("src/Roles/Менеджер", "-Operation", "remove-template",
                        "-Value", "ByCompany", "-NoValidate")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("ещё ссылаются", run.stderr)
        self.assertIn("Catalog.Товары.Read", run.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
