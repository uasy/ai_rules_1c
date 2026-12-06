#!/usr/bin/env python3
"""Focused parity checks for the Python 1c-cf-manage ports against upstream 4a8f523.

Run: python -B tools/tests/cf-ports-upstream-regression.py

The upstream .ps1 contracts (cf-edit v1.37, cf-init v1.18, cf-info v1.12,
cf-validate v1.14, the hygiene-check newcomer) are exercised through the real CLI
of each .py port: public parameters, exit codes, refusals before the write, the
documented behaviour of sort-childObjects / set-panels / set-home-page, the
format-version gates of cf-init and the XML style each writer keeps.

Every fixture is synthetic and materialized into a temp directory with exact
bytes (BOM, EOL, final newline), so no 1C platform is needed. Nothing here
reaches the network or a real infobase.

Locally hardened behaviour is pinned together with the ported contracts: the
sibling validator of cf-edit must run and its exit code must surface, the
support guard still refuses on an unreadable ParentConfigurations.bin, and the
empty / wrong-encoding JSON input is refused before any write.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from lxml import etree

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "content/skills/1c-metadata-manage/tools"
SCRIPTS = TOOLS / "1c-cf-manage/scripts"

MD_NS = "http://v8.1c.ru/8.3/MDClasses"
HP_NS = "http://v8.1c.ru/8.3/xcf/extrnprops"
XR_NS = "http://v8.1c.ru/8.3/xcf/readable"

CONFIG_UUID = "3cae246c-4551-4c47-862a-dc8e9be1c0f6"
CLASS_IDS = [
    "9cd510cd-abfc-11d4-9434-004095e12fc7",
    "9fcd25a0-4822-11d4-9414-008048da11f9",
    "e3687481-0a87-462c-a166-9f34594f9bba",
    "9de14907-ec23-4a07-96f0-85521cb6b53b",
    "51f2d5d8-ea4d-4064-8892-82951750031e",
    "e68182ea-4237-4383-967f-90c1e3370bc7",
    "fb282519-d103-4dd3-bc12-cb271d631dfc",
]


def run_tool(name, *args, cwd):
    process = subprocess.run(
        [sys.executable, "-B", str(SCRIPTS / (name + ".py")), *[str(arg) for arg in args]],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return process


def config_text(version="2.17", children=(), extra_properties=(), window="Normal", language=True):
    properties = [
        "<Name>Тест</Name>",
        "<DefaultLanguage>Language.Русский</DefaultLanguage>",
        "<DefaultRunMode>ManagedApplication</DefaultRunMode>",
        "<Version/>",
        f"<MainClientApplicationWindowMode>{window}</MainClientApplicationWindowMode>",
        "<DatabaseTablespacesUseMode>DontUse</DatabaseTablespacesUseMode>",
        *extra_properties,
    ]
    contained = "".join(
        "\t\t\t<xr:ContainedObject>\n"
        f"\t\t\t\t<xr:ClassId>{class_id}</xr:ClassId>\n"
        "\t\t\t\t<xr:ObjectId>d89cc1d9-05a5-4cf0-9e80-5346137b1348</xr:ObjectId>\n"
        "\t\t\t</xr:ContainedObject>\n"
        for class_id in CLASS_IDS
    )
    entries = list(children)
    if language:
        entries.insert(0, ("Language", "Русский"))
    child_xml = "".join(f"\t\t\t<{type_name}>{name}</{type_name}>\n" for type_name, name in entries)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<MetaDataObject xmlns="{MD_NS}" xmlns:xr="{XR_NS}" version="{version}">\n'
        f'\t<Configuration uuid="{CONFIG_UUID}">\n'
        "\t\t<InternalInfo>\n"
        f"{contained}"
        "\t\t</InternalInfo>\n"
        "\t\t<Properties>\n"
        + "".join(f"\t\t\t{line}\n" for line in properties)
        + "\t\t</Properties>\n"
        "\t\t<ChildObjects>\n"
        f"{child_xml}"
        "\t\t</ChildObjects>\n"
        "\t</Configuration>\n"
        "</MetaDataObject>"
    )


def write_config(root, version="2.17", children=(), extra_properties=(), window="Normal",
                 bom=True, eol="\n", final_newline=False, language=True):
    text = config_text(version, children, extra_properties, window, language)
    text = text.replace("\n", eol)
    if final_newline:
        text += eol
    data = (b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8")
    path = Path(root) / "Configuration.xml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def write_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def read_bytes(path):
    return Path(path).read_bytes()


def child_objects(config_path):
    tree = etree.parse(str(config_path))
    result = []
    for configuration in tree.getroot():
        if etree.QName(configuration).localname != "Configuration":
            continue
        for block in configuration:
            if etree.QName(block).localname != "ChildObjects":
                continue
            for child in block:
                if isinstance(child.tag, str):
                    result.append((etree.QName(child).localname, child.text or ""))
    return result


def snapshot(root):
    result = {}
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            full = os.path.join(dirpath, name)
            result[os.path.relpath(full, root).replace("\\", "/")] = read_bytes(full)
    return result


def properties_of(config_path):
    tree = etree.parse(str(config_path))
    root = tree.getroot()
    for configuration in root:
        if etree.QName(configuration).localname != "Configuration":
            continue
        for block in configuration:
            if etree.QName(block).localname == "Properties":
                return block
    raise AssertionError("no Properties block")


def add_object_file(root, type_name, name, folder=None):
    folder = folder or {"Catalog": "Catalogs", "Enum": "Enums", "Role": "Roles",
                        "Subsystem": "Subsystems"}[type_name]
    return write_bytes(Path(root) / folder / f"{name}.xml",
                       b'<?xml version="1.0" encoding="utf-8"?>\n<x/>')


class CfPortsUpstreamRegression(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory(prefix="cf ports ")
        self.addCleanup(self._temp.cleanup)
        self.project = Path(self._temp.name)

    # --- cf-edit: sort-childObjects ---------------------------------------
    def test_sort_child_objects_orders_names_and_is_idempotent(self):
        config = write_config(self.project, children=[
            ("Catalog", "б"), ("Catalog", "А"), ("Catalog", "Ёлка"),
            ("Catalog", "a"), ("Catalog", "B"), ("Catalog", "1"),
        ], language=False)
        run = run_tool("cf-edit", "-ConfigPath", config, "-Operation", "sort-childObjects",
                       "-Value", "Catalog", "-NoValidate", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual(
            ["1", "a", "B", "А", "б", "Ёлка"],
            [name for _type, name in child_objects(config)],
            "names are not in the Configurator order (digits, Latin, Cyrillic; ё as е)",
        )
        after_first = read_bytes(config)
        run = run_tool("cf-edit", "-ConfigPath", config, "-Operation", "sort-childObjects",
                       "-Value", "Catalog", "-NoValidate", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("Modified:      0", run.stdout)
        self.assertEqual(after_first, read_bytes(config), "a repeated sort rewrote the file")

    def test_sort_child_objects_without_value_reorders_groups_but_keeps_sensitive_ones(self):
        config = write_config(self.project, children=[
            ("Catalog", "B"), ("Enum", "E"), ("Catalog", "A"),
            ("Subsystem", "С2"), ("Subsystem", "С1"),
            ("CommonAttribute", "Общий"), ("Language", "Русский"), ("Role", "Роль"),
        ], language=False)
        run = run_tool("cf-edit", "-ConfigPath", config, "-Operation", "sort-childObjects",
                       "-NoValidate", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("Reordered type groups", run.stdout)
        self.assertEqual(
            [("Language", "Русский"), ("Subsystem", "С2"), ("Subsystem", "С1"),
             ("Role", "Роль"), ("CommonAttribute", "Общий"),
             ("Catalog", "A"), ("Catalog", "B"), ("Enum", "E")],
            child_objects(config),
            "groups are not canonical, or Subsystem names were reordered",
        )

    def test_sort_child_objects_explicit_type_leaves_group_order_alone(self):
        config = write_config(self.project, children=[
            ("Catalog", "B"), ("Enum", "Д"), ("Catalog", "A"),
        ], language=False)
        run = run_tool("cf-edit", "-ConfigPath", config, "-Operation", "sort-childObjects",
                       "-Value", "Catalog", "-NoValidate", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual([("Catalog", "A"), ("Enum", "Д"), ("Catalog", "B")],
                         child_objects(config),
                         "an explicit type must order names inside it only")

    def test_sort_unknown_type_is_refused_before_write(self):
        config = write_config(self.project, children=[("Catalog", "B"), ("Catalog", "A")], language=False)
        before = snapshot(self.project)
        run = run_tool("cf-edit", "-ConfigPath", config, "-Operation", "sort-childObjects",
                       "-Value", "Коты", "-NoValidate", cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("Unknown type 'Коты'", run.stderr)
        self.assertEqual(before, snapshot(self.project), "the refused sort changed the tree")

    # --- cf-edit: add / remove childObject placement ----------------------
    def test_add_child_object_default_end_after_last_of_the_type(self):
        config = write_config(self.project, children=[("Catalog", "Яблоко"), ("Enum", "Д")], language=False)
        add_object_file(self.project, "Catalog", "Абрикос")
        run = run_tool("cf-edit", "-ConfigPath", config, "-Operation", "add-childObject",
                       "-Value", "Catalog.Абрикос", "-NoValidate", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual([("Catalog", "Яблоко"), ("Catalog", "Абрикос"), ("Enum", "Д")],
                         child_objects(config),
                         "the default end position must stay after the last object of the type")

    def test_add_child_object_by_name_from_dev_env(self):
        config = write_config(self.project, children=[("Catalog", "Яблоко")], language=False)
        add_object_file(self.project, "Catalog", "Абрикос")
        write_bytes(self.project / ".dev.env", b"NEW_OBJECT_POSITION=byName\n")
        run = run_tool("cf-edit", "-ConfigPath", config, "-Operation", "add-childObject",
                       "-Value", "Catalog.Абрикос", "-NoValidate", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual([("Catalog", "Абрикос"), ("Catalog", "Яблоко")],
                         child_objects(config),
                         "NEW_OBJECT_POSITION=byName did not place the entry by name")

    def test_add_child_object_accepts_plural_and_russian_type(self):
        config = write_config(self.project, children=[], language=False)
        for name in ("Проба", "Проба2"):
            add_object_file(self.project, "Catalog", name)
        for spelling, name in (("Справочники", "Проба"), ("Catalogs", "Проба2")):
            run = run_tool("cf-edit", "-ConfigPath", config, "-Operation", "add-childObject",
                           "-Value", f"{spelling}.{name}", "-NoValidate", cwd=self.project)
            self.assertEqual(0, run.returncode, f"{spelling}: {run.stderr}")
        self.assertEqual([("Catalog", "Проба"), ("Catalog", "Проба2")], child_objects(config))
        run = run_tool("cf-edit", "-ConfigPath", config, "-Operation", "remove-childObject",
                       "-Value", "справочники.Проба", "-NoValidate", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual([("Catalog", "Проба2")], child_objects(config))

    # --- cf-edit: set-home-page -------------------------------------------
    def test_set_home_page_one_column_uses_column_and_configuration_version(self):
        config = write_config(self.project, version="2.20")
        value = json.dumps({
            "template": "OneColumn",
            "Column": [
                {"form": "Catalog.Товары", "visibility": "да"},
                {"form": "CommonForm.Главная", "visibility": "0"},
            ],
        }, ensure_ascii=False)
        run = run_tool("cf-edit", "-ConfigPath", config, "-Operation", "set-home-page",
                       "-Value", value, "-NoValidate", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        path = self.project / "Ext" / "HomePageWorkArea.xml"
        data = read_bytes(path)
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"), "a new file must carry the UTF-8 BOM")
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""), "a new file must use CRLF separators")
        self.assertFalse(data.endswith(b"\n"), "a new file must not end with a newline")
        text = data.decode("utf-8-sig")
        self.assertIn('version="2.20"', text, "the home page did not take the configuration version")
        self.assertIn("<Column>", text)
        self.assertNotIn("LeftColumn", text)
        self.assertIn("<xr:Common>true</xr:Common>", text, "visibility 'да' is not true")
        self.assertIn("<xr:Common>false</xr:Common>", text, "visibility '0' is not false")

    def test_set_home_page_column_refusals_happen_before_write(self):
        config = write_config(self.project)
        cases = [
            (json.dumps({"left": [], "Column": []}),
             "all mean the first column"),
            (json.dumps({"template": "TwoColumnsEqualWidth", "Column": []}),
             "single column of template 'OneColumn'"),
            ("{bad", "expects a JSON object with home page layout"),
            (json.dumps({"left": [{"form": "Catalog.Товары", "visibility": "yes"}]}), "visibility = \"yes\": expected true or false"),
        ]
        for value, message in cases:
            run = run_tool("cf-edit", "-ConfigPath", config, "-Operation", "set-home-page",
                           "-Value", value, "-NoValidate", cwd=self.project)
            self.assertEqual(1, run.returncode)
            self.assertIn(message, run.stderr)
            self.assertFalse((self.project / "Ext" / "HomePageWorkArea.xml").exists(),
                             f"refused set-home-page wrote a file: {message}")

    def test_set_home_page_two_columns_keeps_left_and_right(self):
        config = write_config(self.project)
        value = json.dumps({"template": "TwoColumnsEqualWidth",
                            "left": ["Catalog.Товары"], "right": ["CommonForm.Главная"]},
                           ensure_ascii=False)
        run = run_tool("cf-edit", "-ConfigPath", config, "-Operation", "set-home-page",
                       "-Value", value, "-NoValidate", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        text = read_bytes(self.project / "Ext" / "HomePageWorkArea.xml").decode("utf-8-sig")
        self.assertIn("<LeftColumn>", text)
        self.assertIn("<RightColumn>", text)
        self.assertNotIn("<Column>", text)

    # --- cf-edit: set-panels ---------------------------------------------
    def test_set_panels_refuses_bad_json_and_writes_the_canon(self):
        config = write_config(self.project)
        run = run_tool("cf-edit", "-ConfigPath", config, "-Operation", "set-panels",
                       "-Value", "{bad", "-NoValidate", cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("expects a JSON object with panel layout", run.stderr)
        self.assertFalse((self.project / "Ext" / "ClientApplicationInterface.xml").exists())

        run = run_tool("cf-edit", "-ConfigPath", config, "-Operation", "set-panels",
                       "-Value", json.dumps({"top": ["open"], "left": ["sections"]}),
                       "-NoValidate", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        data = read_bytes(self.project / "Ext" / "ClientApplicationInterface.xml")
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""), "the panel file is not CRLF-only")
        self.assertFalse(data.endswith(b"\n"), "the panel file ends with a newline")
        self.assertIn(b"<top>", data)
        self.assertIn(b"<left>", data)

    # --- cf-edit: definition file ---------------------------------------
    def test_definition_file_reads_utf16_bom_and_refuses_other_input(self):
        config = write_config(self.project, children=[])
        definition = self.project / "ops.json"
        definition.write_bytes(json.dumps(
            [{"operation": "modify-property", "value": "Version=1.2.3"}],
            ensure_ascii=False).encode("utf-16"))
        self.assertEqual(b"\xff\xfe", definition.read_bytes()[:2])
        run = run_tool("cf-edit", "-ConfigPath", config, "-DefinitionFile", definition,
                       "-NoValidate", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual("1.2.3", properties_of(config).find(f"{{{MD_NS}}}Version").text)

        broken = write_bytes(self.project / "cp1251.json", "Привет".encode("cp1251"))
        run = run_tool("cf-edit", "-ConfigPath", config, "-DefinitionFile", broken,
                       "-NoValidate", cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("is not valid UTF-8", run.stderr)
        empty = write_bytes(self.project / "empty.json", b"")
        run = run_tool("cf-edit", "-ConfigPath", config, "-DefinitionFile", empty,
                       "-NoValidate", cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("input is empty", run.stderr)
        run = run_tool("cf-edit", "-ConfigPath", config, "-DefinitionFile", self.project,
                       "-NoValidate", cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("Expected a JSON file, got a directory", run.stderr)
        run = run_tool("cf-edit", "-ConfigPath", config,
                       "-DefinitionFile", self.project / "нет.json", "-NoValidate", cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("File not found", run.stderr)

    def test_definition_file_non_object_root_is_refused_without_traceback(self):
        config = write_config(self.project, children=[])
        cases = [
            ('"just a string"', "got string"),
            ("42", "got number"),
            ("null", "got null"),
            ('[{"operation": "modify-property", "value": "Version=1"}, "bad"]',
             "operation at index 1 must be a JSON object, got string"),
        ]
        files = []
        for index, (payload, _message) in enumerate(cases):
            files.append(write_bytes(self.project / f"bad{index}.json", payload.encode("utf-8")))
        good = write_bytes(self.project / "ok.json", json.dumps(
            {"operation": "modify-property", "value": "Version=5.5"}).encode("utf-8"))
        before = snapshot(self.project)
        for (payload, message), definition in zip(cases, files):
            run = run_tool("cf-edit", "-ConfigPath", config, "-DefinitionFile", definition,
                           "-NoValidate", cwd=self.project)
            self.assertEqual(1, run.returncode, f"{payload}: {run.stderr}")
            self.assertNotIn("Traceback", run.stderr, f"{payload}: a stack trace instead of a refusal")
            self.assertIn(message, run.stderr, payload)
        self.assertEqual(before, snapshot(self.project),
                         "a refused definition file changed the tree")
        run = run_tool("cf-edit", "-ConfigPath", config, "-DefinitionFile", good,
                       "-NoValidate", cwd=self.project)
        self.assertEqual(0, run.returncode, f"a single operation object regressed: {run.stderr}")
        self.assertEqual("5.5", properties_of(config).find(f"{{{MD_NS}}}Version").text)

    # --- cf-edit: XML style and the sibling validator --------------------
    def test_xml_style_is_preserved_and_a_new_style_is_not_imposed(self):
        lf = write_config(self.project / "lf", bom=True, eol="\n", final_newline=False)
        run = run_tool("cf-edit", "-ConfigPath", lf, "-Operation", "modify-property",
                       "-Value", "Version=1.0", "-NoValidate", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        data = read_bytes(lf)
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r\n", data, "an LF file gained CRLF")
        self.assertFalse(data.endswith(b"\n"), "an LF file without a final newline gained one")
        self.assertIn(b'encoding="utf-8"', data)

        crlf = write_config(self.project / "crlf", bom=True, eol="\r\n", final_newline=True)
        run = run_tool("cf-edit", "-ConfigPath", crlf, "-Operation", "modify-property",
                       "-Value", "Version=1.0", "-NoValidate", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        data = read_bytes(crlf)
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""), "a CRLF file gained bare LF")
        self.assertTrue(data.endswith(b"\r\n"), "a CRLF file lost its final newline")

        plain = write_config(self.project / "plain", bom=False, eol="\n")
        run = run_tool("cf-edit", "-ConfigPath", plain, "-Operation", "modify-property",
                       "-Value", "Version=1.0", "-NoValidate", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertFalse(read_bytes(plain).startswith(b"\xef\xbb\xbf"),
                         "a file without a BOM gained one")

    def test_auto_validation_propagates_the_validator_exit_code(self):
        config = write_config(self.project, window="Fullscreen")
        run = run_tool("cf-edit", "-ConfigPath", config, "-Operation", "modify-property",
                       "-Value", "Version=2.0", cwd=self.project)
        self.assertEqual(1, run.returncode, "a failed cf-validate did not reach the exit code")
        self.assertIn("Running cf-validate", run.stdout)
        self.assertIn("изменение записано", run.stderr)

    def test_missing_sibling_validator_is_reported_not_skipped(self):
        tool_root = self.project / "tools"
        shutil.copytree(SCRIPTS, tool_root / "1c-cf-manage" / "scripts",
                        ignore=shutil.ignore_patterns("cf-validate.py", "__pycache__", "*.ps1"))
        shutil.copytree(TOOLS / "_shared", tool_root / "_shared",
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(TOOLS / "_common", tool_root / "_common",
                        ignore=shutil.ignore_patterns("__pycache__"))
        config = write_config(self.project / "src")
        run = subprocess.run(
            [sys.executable, "-B", str(tool_root / "1c-cf-manage" / "scripts" / "cf-edit.py"),
             "-ConfigPath", str(config), "-Operation", "modify-property", "-Value", "Version=3.0"],
            cwd=str(self.project), capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(1, run.returncode)
        self.assertIn("cf-validate не найден", run.stderr)
        self.assertIn("НЕ проверено", run.stderr)

    def test_support_guard_still_refuses_an_unreadable_state_file(self):
        config = write_config(self.project)
        write_bytes(self.project / "Ext" / "ParentConfigurations.bin",
                    b"\xef\xbb\xbfnot a support state, definitely longer than thirty-two bytes")
        write_bytes(self.project / ".dev.env", b"SUPPORT_GUARD=deny\n")
        before = snapshot(self.project)
        run = run_tool("cf-edit", "-ConfigPath", config, "-Operation", "modify-property",
                       "-Value", "Version=4.0", "-NoValidate", cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("support-guard", run.stderr)
        self.assertEqual(before, snapshot(self.project), "the refused run changed the tree")

    # --- cf-init ---------------------------------------------------------
    def _init(self, *args):
        run = run_tool("cf-init", "-Name", "Тест", "-OutputDir", "src", *args, cwd=self.project)
        return run

    def test_init_mobile_functionalities_follow_the_format_version(self):
        expected = {"2.13": 30, "2.16": 33, "2.17": 37, "2.18": 38}
        compat = {"2.13": "Version8_3_20", "2.16": "Version8_3_23",
                  "2.17": "Version8_3_24", "2.18": "Version8_3_25"}
        for version, count in expected.items():
            out = self.project / f"v{version}"
            run = run_tool("cf-init", "-Name", "Тест", "-OutputDir", out,
                           "-FormatVersion", version, "-CompatibilityMode", compat[version],
                           cwd=self.project)
            self.assertEqual(0, run.returncode, f"{version}: {run.stderr}")
            data = read_bytes(out / "Configuration.xml")
            self.assertEqual(count, data.count(b"<app:use>"),
                             f"{version}: wrong number of mobile functionalities")
            self.assertEqual(version in ("2.18",), b"TextToSpeech" in data,
                             f"{version}: TextToSpeech gate is wrong")
            self.assertIn(b"Version8_3_", data)

    def test_init_format_2_21_properties_and_namespace(self):
        run = run_tool("cf-init", "-Name", "Тест", "-OutputDir", "src",
                       "-FormatVersion", "2.21", "-CompatibilityMode", "Version8_5_1",
                       cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        data = read_bytes(self.project / "src" / "Configuration.xml")
        text = data.decode("utf-8-sig")
        self.assertIn('xmlns:pal="http://v8.1c.ru/8.1/data/ui/colors/palette"', text)
        for tag in ("<AuxiliaryReportForm/>", "<AuxiliaryCollaborationSystemUsersChoiceForm/>",
                    "<MainClientApplicationWindowInterfaceVariant>NavigationLeft", "<ClientApplicationTheme>Auto",
                    "<ClientApplicationWindowsOpenVariant>OpenDataInDialogs", "<Caption/>", "<ShortCaption/>",
                    "<Version85InterfaceMigrationMode>DontUse", "<DefaultReportAppearanceTemplate/>",
                    "<DatabaseTablespacesUseMode>DontUse", "<AllowedIncomingShareRequestTypes/>"):
            self.assertIn(tag, text, f"format 2.21 is missing {tag}")
        language = read_bytes(self.project / "src" / "Languages" / "Русский.xml").decode("utf-8-sig")
        self.assertIn('xmlns:pal=', language, "the language root does not share the 2.21 namespace")

    def test_init_refuses_a_compatibility_mode_newer_than_the_format(self):
        run = self._init("-FormatVersion", "2.17", "-CompatibilityMode", "Version8_3_27")
        self.assertEqual(1, run.returncode)
        self.assertIn("needs platform 8.3.27", run.stderr)
        self.assertFalse((self.project / "src" / "Configuration.xml").exists(),
                         "the refused scaffold was written")

    def test_init_refuses_a_malformed_format_and_warns_outside_the_range(self):
        run = self._init("-FormatVersion", "2.x")
        self.assertEqual(1, run.returncode)
        self.assertIn("Malformed -FormatVersion '2.x'", run.stderr)
        self.assertFalse((self.project / "src" / "Configuration.xml").exists())

        out = self.project / "old"
        run = run_tool("cf-init", "-Name", "Тест", "-OutputDir", out,
                       "-FormatVersion", "2.13", "-CompatibilityMode", "Version8_3_20", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("outside the tested range", run.stderr)
        self.assertTrue((out / "Configuration.xml").is_file())

        run = run_tool("cf-init", "-Name", "Тест", "-OutputDir", self.project / "new",
                       "-FormatVersion", "2.22", "-CompatibilityMode", "Version8_3_27", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("outside the tested range", run.stderr)

    def test_init_dont_use_compatibility_warning_is_case_insensitive(self):
        run = self._init("-CompatibilityMode", "dontuse")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("CompatibilityMode 'DontUse'", run.stderr)
        self.assertIn("Version8_3_8", run.stderr)

    def test_init_empty_vendor_and_synonym_escaping(self):
        run = run_tool("cf-init", "-Name", "Тест", "-OutputDir", "src",
                       "-Synonym", 'A "q" & <x>', cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        text = read_bytes(self.project / "src" / "Configuration.xml").decode("utf-8-sig")
        self.assertIn("<Vendor/>", text)
        self.assertIn("<Version/>", text)
        self.assertIn('<v8:content>A "q" &amp; &lt;x&gt;</v8:content>', text,
                      "the synonym text escape is wrong (quotes stay raw, & < > are escaped)")

    # --- cf-info ---------------------------------------------------------
    def test_info_reads_the_one_column_home_page_and_new_types(self):
        config = write_config(self.project, children=[
            ("PaletteColor", "Цвет1"), ("ExternalDataSource", "Источник"),
        ])
        hp = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<HomePageWorkArea xmlns="{HP_NS}" xmlns:xr="{XR_NS}" version="2.17">\n'
            "\t<WorkingAreaTemplate>OneColumn</WorkingAreaTemplate>\n"
            "\t<Column>\n"
            "\t\t<Item><Form>Catalog.Товары</Form><Height>10</Height></Item>\n"
            "\t\t<Item><Form>CommonForm.Главная</Form><Height>7</Height></Item>\n"
            "\t</Column>\n"
            "</HomePageWorkArea>\n"
        )
        write_bytes(self.project / "Ext" / "HomePageWorkArea.xml", hp.encode("utf-8-sig"))
        run = run_tool("cf-info", "-ConfigPath", config, cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("Шаблон: OneColumn", run.stdout)
        self.assertIn("Column: 2", run.stdout)
        self.assertNotIn("LeftColumn", run.stdout)
        self.assertIn("Внешние источники данных", run.stdout)
        self.assertIn("PaletteColor", run.stdout)

        run = run_tool("cf-info", "-ConfigPath", config, "-Section", "home-page", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("Column (2):", run.stdout)
        self.assertIn("CommonForm.Главная (h=7)", run.stdout)

    # --- cf-validate -----------------------------------------------------
    def test_validate_format_version_rank(self):
        cases = [
            ("2.16", 0, "below the tested range"),
            ("2.22", 0, "above the tested range"),
            ("2.17", 0, None),
            ("2.x", 1, "Malformed version '2.x'"),
        ]
        for index, (version, code, message) in enumerate(cases):
            config = write_config(self.project / f"v{index}", version=version)
            run = run_tool("cf-validate", "-ConfigPath", config, "-Detailed", cwd=self.project)
            self.assertEqual(code, run.returncode, f"{version}: {run.stdout}{run.stderr}")
            if message:
                self.assertIn(message, run.stdout, f"{version}: missing message")

    def test_validate_window_mode_enumeration(self):
        config = write_config(self.project / "ok", window="Workplace")
        run = run_tool("cf-validate", "-ConfigPath", config, cwd=self.project)
        self.assertEqual(0, run.returncode, run.stdout)
        config = write_config(self.project / "bad", window="Fullscreen")
        run = run_tool("cf-validate", "-ConfigPath", config, cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("MainClientApplicationWindowMode", run.stdout)
        self.assertIn("'Fullscreen'", run.stdout)

    def test_validate_checks_ext_body_format_stamps(self):
        config = write_config(self.project, version="2.17")
        body = self.project / "Ext" / "HomePageWorkArea.xml"
        stamp = ('<?xml version="1.0" encoding="UTF-8"?>\n'
                 f'<HomePageWorkArea xmlns="{HP_NS}" version="{{0}}">\n</HomePageWorkArea>\n')
        write_bytes(body, stamp.format("2.17").encode("utf-8-sig"))
        run = run_tool("cf-validate", "-ConfigPath", config, "-Detailed", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stdout)
        self.assertIn("1 stamped Ext part(s) agree", run.stdout)
        write_bytes(body, stamp.format("2.16").encode("utf-8-sig"))
        run = run_tool("cf-validate", "-ConfigPath", config, cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("Ext/HomePageWorkArea.xml is stamped 2.16", run.stdout)

    def test_validate_stopped_message_after_max_errors(self):
        config = write_config(self.project, window="Fullscreen",
                              extra_properties=["<ModalityUseMode>Bad</ModalityUseMode>"])
        run = run_tool("cf-validate", "-ConfigPath", config, "-MaxErrors", "1", cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("Stopped after 1 errors. Fix and re-run.", run.stdout)

    # --- dump-validate (already-equivalent contract) ---------------------
    def test_dump_validate_nested_subsystem_path_has_no_trailing_dot(self):
        root = self.project / "dump"
        header = f'<MetaDataObject xmlns="{MD_NS}" version="2.17">'
        write_bytes(root / "Configuration.xml", (
            header + "<Configuration><Properties><Name>Probe</Name></Properties>"
            "<ChildObjects><Subsystem>Main</Subsystem></ChildObjects></Configuration></MetaDataObject>"
        ).encode("utf-8-sig"))
        write_bytes(root / "Subsystems" / "Main.xml", (
            header + "<Subsystem><Properties><Name>Main</Name><Content/></Properties>"
            "<ChildObjects><Subsystem>Child</Subsystem></ChildObjects></Subsystem></MetaDataObject>"
        ).encode("utf-8-sig"))
        write_bytes(root / "Subsystems" / "Main" / "Subsystems" / "Child.xml", (
            header + "<Subsystem><Properties><Name>Child</Name><Content/></Properties>"
            "<ChildObjects/></Subsystem></MetaDataObject>"
        ).encode("utf-8-sig"))
        run = run_tool("dump-validate", "-ConfigPath", root, "-Format", "Json", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        payload = json.loads(run.stdout)
        self.assertEqual("valid", payload["status"])
        self.assertEqual([], payload["findings"])

    # --- hygiene-check ---------------------------------------------------
    def _hygiene_dump(self):
        dump = self.project / "dump"
        write_bytes(dump / "Configuration.xml", (
            f'<MetaDataObject xmlns="{MD_NS}" version="2.17"><Configuration>'
            "<Properties><Name>Probe</Name></Properties>"
            "<ChildObjects><Catalog>Товары</Catalog></ChildObjects></Configuration></MetaDataObject>"
        ).encode("utf-8-sig"))
        write_bytes(dump / "Catalogs" / "Товары.xml", (
            f'<MetaDataObject xmlns="{MD_NS}" version="2.17"><Catalog>'
            "<Properties><Name>Товары</Name></Properties>"
            "<ChildObjects><Form>Форма1</Form><Form>Пропавшая</Form></ChildObjects>"
            "</Catalog></MetaDataObject>"
        ).encode("utf-8-sig"))
        write_bytes(dump / "Catalogs" / "Товары" / "Forms" / "Форма1" / "Ext" / "Form.xml",
                    b'<?xml version="1.0" encoding="UTF-8"?>\n<Form/>\n')
        write_bytes(dump / "Catalogs" / "Товары" / "Forms" / "Лишняя.xml", b"<x/>")
        write_bytes(dump / "Catalogs" / "Осирота" / "x.txt", b"x")
        write_bytes(dump / ".remove-form-quarantine-1" / "x.txt", b"x")
        write_bytes(dump / "stray.bak", b"x")
        write_bytes(dump / "bad.bsl", (
            "#Область Тест\n"
            "\tСообщить(\"x\");\n"
            "\t// TODO сделать\n"
            "\t// TODO No.123 сделать\n"
            "#Если Сервер\n"
        ).encode("utf-8"))
        write_bytes(dump / "conflict.bsl", (
            "\ufeff<<<<<<< HEAD\r\nx\r\n=======\r\ny\r\n>>>>>>> branch\r\n"
        ).encode("utf-8"))
        return dump

    def test_hygiene_check_reports_bsl_and_nested_orphans_read_only(self):
        dump = self._hygiene_dump()
        before = snapshot(self.project)
        run = run_tool("hygiene-check", "-ConfigPath", dump, cwd=self.project)
        self.assertEqual(1, run.returncode, run.stdout + run.stderr)
        for expected in (
            "stray-file stray.bak",
            "stray-quarantine .remove-form-quarantine-1",
            "orphan-form Catalogs/Товары/Forms/Лишняя.xml",
            "missing-form Catalogs/Товары/Forms/Пропавшая.xml",
            "orphan-object-dir Catalogs/Осирота",
            "bsl-no-bom bad.bsl",
            "bsl-soobschit bad.bsl",
            "bsl-bare-todo bad.bsl",
            "bsl-unbalanced-directive bad.bsl",
            "bsl-conflict-marker conflict.bsl",
        ):
            self.assertIn(expected, run.stdout)
        self.assertNotIn("No.123", run.stdout, "a TODO with a task reference must be accepted")
        self.assertIn("Errors:", run.stdout)
        self.assertEqual(before, snapshot(self.project), "hygiene-check modified the tree")

    def test_hygiene_check_json_usage_and_outfile(self):
        dump = self._hygiene_dump()
        run = run_tool("hygiene-check", "-ConfigPath", dump, "-Format", "Json", cwd=self.project)
        self.assertEqual(1, run.returncode)
        payload = json.loads(run.stdout)
        self.assertEqual(1, payload["schema_version"])
        self.assertEqual("invalid", payload["status"])
        self.assertGreater(payload["errors"], 0)
        self.assertGreater(payload["warnings"], 0)
        self.assertEqual(payload["files_checked"], 3)
        self.assertTrue(all(set(f) == {"kind", "severity", "path", "message"} for f in payload["findings"]))

        run = run_tool("hygiene-check", cwd=self.project)
        self.assertEqual(2, run.returncode)
        self.assertIn("Specify -ConfigPath", run.stderr)

        run = run_tool("hygiene-check", "-ConfigPath", dump, "-OutFile",
                       dump / "report.txt", cwd=self.project)
        self.assertEqual(2, run.returncode)
        self.assertIn("outside the checked dump", run.stderr)
        self.assertFalse((dump / "report.txt").exists())

        run = run_tool("hygiene-check", "-Paths", self.project / "нет.bsl",
                       "-OutFile", self.project / "report.txt", cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("missing-path", run.stdout)
        self.assertTrue((self.project / "report.txt").is_file())

    def _symlink(self, target, link):
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError, AttributeError):
            self.skipTest("symlinks unavailable on this host")
        return link

    def test_hygiene_check_outfile_containment_is_canonical(self):
        dump = self._hygiene_dump()
        outside = self.project / "outside"
        outside.mkdir()
        link_dir = self._symlink(dump, outside / "link-to-dump")
        source = dump / "Configuration.xml"
        source_bytes = read_bytes(source)
        bsl_bytes = read_bytes(dump / "bad.bsl")
        target_link = self._symlink(source, outside / "report.txt")
        try:
            hard_link = outside / "hardlink.xml"
            os.link(source, hard_link)
        except (OSError, NotImplementedError):
            hard_link = None
        before = snapshot(self.project)

        # Direct target inside the dump, the dump directory itself, and the root file.
        for out in (dump / "report.txt", dump, source):
            run = run_tool("hygiene-check", "-ConfigPath", dump, "-OutFile", out, cwd=self.project)
            self.assertEqual(2, run.returncode, f"{out}: {run.stderr}")
            self.assertIn("outside the checked dump", run.stderr)

        # A symlinked parent directory routes the write back into the dump.
        run = run_tool("hygiene-check", "-ConfigPath", dump, "-OutFile",
                       link_dir / "report.txt", cwd=self.project)
        self.assertEqual(2, run.returncode, run.stderr)
        self.assertIn("outside the checked dump", run.stderr)

        # An existing symlink whose target is a checked source must not be written through.
        run = run_tool("hygiene-check", "-ConfigPath", dump, "-OutFile", target_link, cwd=self.project)
        self.assertEqual(2, run.returncode, run.stderr)
        self.assertIn("outside the checked dump", run.stderr)

        # A hard link outside the dump still points at the source; writing through it
        # would rewrite the dump, so the identity check must refuse.
        if hard_link is not None:
            run = run_tool("hygiene-check", "-ConfigPath", dump, "-OutFile", hard_link,
                           cwd=self.project)
            self.assertEqual(2, run.returncode, run.stderr)
            self.assertIn("outside the checked dump", run.stderr)
            self.assertEqual(source_bytes, read_bytes(source))

        # -ConfigPath may be the root file: the dump directory is still the protected root.
        run = run_tool("hygiene-check", "-ConfigPath", source, "-OutFile",
                       dump / "report.txt", cwd=self.project)
        self.assertEqual(2, run.returncode, run.stderr)

        self.assertEqual(before, snapshot(self.project),
                         "a refused OutFile changed the checked sources")
        self.assertEqual(source_bytes, read_bytes(source))
        self.assertEqual(bsl_bytes, read_bytes(dump / "bad.bsl"))

        # A normal path outside the dump is allowed and is the only file written.
        allowed = outside / "allowed.txt"
        run = run_tool("hygiene-check", "-ConfigPath", dump, "-OutFile", allowed, cwd=self.project)
        self.assertEqual(1, run.returncode, run.stderr)
        self.assertTrue(allowed.is_file(), "the allowed OutFile was not written")
        self.assertEqual(source_bytes, read_bytes(source))

    def test_hygiene_check_paths_mode_never_overwrites_a_checked_file(self):
        checked = self.project / "checked"
        bsl = write_bytes(checked / "ok.bsl", b"\xef\xbb\xbf// ok\r\n")
        other = write_bytes(checked / "other.bsl", b"\xef\xbb\xbf// other\r\n")
        data_file = write_bytes(checked / "data.txt", b"not metadata")
        outside = self.project / "outside"
        outside.mkdir()
        target_link = self._symlink(bsl, outside / "report.txt")
        try:
            hard_link = outside / "hardlink.txt"
            os.link(data_file, hard_link)
        except (OSError, NotImplementedError):
            hard_link = None
        before = snapshot(self.project)

        # A file inside a passed directory, the directory itself, and a listed file.
        for out in (other, checked / "new.txt", checked, bsl):
            run = run_tool("hygiene-check", "-Paths", checked, "-OutFile", out, cwd=self.project)
            self.assertEqual(2, run.returncode, f"{out}: {run.stderr}")
            self.assertIn("must not overwrite a checked file", run.stderr)
        run = run_tool("hygiene-check", "-Paths", bsl, "-OutFile", bsl, cwd=self.project)
        self.assertEqual(2, run.returncode, run.stderr)

        # Through a symlink to a checked file, too, and through a hard link to any file
        # of a passed directory.
        run = run_tool("hygiene-check", "-Paths", bsl, "-OutFile", target_link, cwd=self.project)
        self.assertEqual(2, run.returncode, run.stderr)
        self.assertIn("must not overwrite a checked file", run.stderr)
        if hard_link is not None:
            run = run_tool("hygiene-check", "-Paths", checked, "-OutFile", hard_link,
                           cwd=self.project)
            self.assertEqual(2, run.returncode, run.stderr)
            self.assertIn("must not overwrite a checked file", run.stderr)
            self.assertEqual(b"not metadata", read_bytes(data_file))

        self.assertEqual(before, snapshot(self.project),
                         "a refused OutFile changed a checked file")

        allowed = outside / "allowed.txt"
        run = run_tool("hygiene-check", "-Paths", checked, "-OutFile", allowed, cwd=self.project)
        self.assertEqual(0, run.returncode, run.stdout)
        self.assertTrue(allowed.is_file())
        self.assertEqual(b"\xef\xbb\xbf// ok\r\n", read_bytes(bsl))

    def test_hygiene_check_fail_on_warn_and_clean_run(self):
        clean = self.project / "clean"
        write_bytes(clean / "ok.bsl", b"\xef\xbb\xbf// ok\r\n")
        run = run_tool("hygiene-check", "-Paths", clean, cwd=self.project)
        self.assertEqual(0, run.returncode, run.stdout)
        self.assertIn("Hygiene OK", run.stdout)
        write_bytes(clean / "warn.bsl", b"// no bom\n")
        run = run_tool("hygiene-check", "-Paths", clean, "-FailOnWarn", cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("bsl-no-bom", run.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
