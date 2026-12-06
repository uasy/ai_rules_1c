#!/usr/bin/env python3
"""Focused parity checks for the Python 1c-interface-manage / 1c-subsystem-manage ports.

Run: python -B tools/tests/interface-subsystem-upstream-regression.py

The upstream .ps1 contracts of the 4a8f523 delta are exercised through the real CLI of
each .py port: JSON input diagnostics (inline value, definition file, BOM / UTF-16 /
strict UTF-8), lenient DSL booleans, element-text escaping, Russian singular/plural type
aliases, the canonical registration of a new subsystem in the parent <ChildObjects>
(canonical type order in Configuration.xml, the document's own indentation, the rest of
the parent bytes untouched), the xmlns:pal namespace of format 2.21, the external object
root in the format-version lookup, check 14 in both validators, the stopped message, and
the validator exit code as the run's result.

Locally hardened behaviour is pinned together with the ported contracts: a scalar
-DefinitionFile root is refused with one line before any write, a missing sibling
validator is reported instead of skipped, the shared support guard still refuses an
unreadable ParentConfigurations.bin, and every refusal leaves the checked sources
byte-identical.

Fixtures are synthetic and materialized into a temp directory with exact bytes (BOM,
EOL, final newline); no 1C platform is needed. Nothing here reaches the network or a real
infobase.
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
IFACE = TOOLS / "1c-interface-manage/scripts"
SUBS = TOOLS / "1c-subsystem-manage/scripts"

MD_NS = "http://v8.1c.ru/8.3/MDClasses"
XR_NS = "http://v8.1c.ru/8.3/xcf/readable"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
V8_NS = "http://v8.1c.ru/8.1/data/core"
CI_NS = "http://v8.1c.ru/8.3/xcf/extrnprops"

CONFIG_UUID = "3cae246c-4551-4c47-862a-dc8e9be1c0f6"


def run_tool(directory, script, *args, cwd):
    return subprocess.run(
        [sys.executable, "-B", str(directory / script), *[str(arg) for arg in args]],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def write_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def read_bytes(path):
    return Path(path).read_bytes()


def write_text(path, text, bom=True, eol="\n", final_newline=False):
    text = text.replace("\n", eol)
    if final_newline:
        text += eol
    return write_bytes(path, (b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8"))


def snapshot(root):
    result = {}
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            full = os.path.join(dirpath, name)
            result[os.path.relpath(full, root).replace("\\", "/")] = read_bytes(full)
    return result


def config_text(version="2.17", children=()):
    entries = "".join(f"\t\t\t<{type_name}>{name}</{type_name}>\n" for type_name, name in children)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<MetaDataObject xmlns="{MD_NS}" xmlns:xr="{XR_NS}" xmlns:xsi="{XSI_NS}" '
        f'version="{version}">\n'
        f'\t<Configuration uuid="{CONFIG_UUID}">\n'
        "\t\t<Properties>\n"
        "\t\t\t<Name>T</Name>\n"
        "\t\t\t<DefaultLanguage>Language.Русский</DefaultLanguage>\n"
        "\t\t</Properties>\n"
        "\t\t<ChildObjects>\n"
        f"{entries}"
        "\t\t</ChildObjects>\n"
        "\t</Configuration>\n"
        "</MetaDataObject>"
    )


def write_config(root, version="2.17", children=(), **kwargs):
    return write_text(Path(root) / "Configuration.xml", config_text(version, children), **kwargs)


def command_interface_text(version="2.17", body=""):
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<CommandInterface xmlns="{CI_NS}" xmlns:xr="{XR_NS}" xmlns:xs="http://www.w3.org/2001/XMLSchema" '
        f'xmlns:xsi="{XSI_NS}" version="{version}">\n'
        f"{body}"
        "</CommandInterface>"
    )


def write_command_interface(root, version="2.17", body="", **kwargs):
    return write_text(Path(root) / "Ext" / "CommandInterface.xml",
                      command_interface_text(version, body), **kwargs)


def subsystem_text(name="X", version="2.17", content=(), children=(),
                   include_in_ci="true", use_one="false", with_content=True):
    content_xml = ""
    if not with_content:
        content_xml = ""
    elif content:
        items = "".join(f'\t\t\t\t<xr:Item xsi:type="xr:MDObjectRef">{item}</xr:Item>\n'
                        for item in content)
        content_xml = "\t\t\t<Content>\n" + items + "\t\t\t</Content>\n"
    else:
        content_xml = "\t\t\t<Content/>\n"
    children_xml = ""
    if children:
        children_xml = "\t\t<ChildObjects>\n" + "".join(
            f"\t\t\t<Subsystem>{child}</Subsystem>\n" for child in children) + "\t\t</ChildObjects>\n"
    else:
        children_xml = "\t\t<ChildObjects/>\n"
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<MetaDataObject xmlns="{MD_NS}" xmlns:xr="{XR_NS}" xmlns:v8="{V8_NS}" '
        f'xmlns:xsi="{XSI_NS}" version="{version}">\n'
        '\t<Subsystem uuid="11111111-1111-1111-1111-111111111111">\n'
        "\t\t<Properties>\n"
        f"\t\t\t<Name>{name}</Name>\n"
        "\t\t\t<Synonym/>\n"
        "\t\t\t<Comment/>\n"
        "\t\t\t<IncludeHelpInContents>true</IncludeHelpInContents>\n"
        f"\t\t\t<IncludeInCommandInterface>{include_in_ci}</IncludeInCommandInterface>\n"
        f"\t\t\t<UseOneCommand>{use_one}</UseOneCommand>\n"
        "\t\t\t<Explanation/>\n"
        "\t\t\t<Picture/>\n"
        f"{content_xml}"
        "\t\t</Properties>\n"
        f"{children_xml}"
        "\t</Subsystem>\n"
        "</MetaDataObject>"
    )


def write_subsystem(path, *, eol="\n", bom=True, final_newline=False, **kwargs):
    return write_text(path, subsystem_text(**kwargs), bom=bom, eol=eol, final_newline=final_newline)


def child_objects(config_path):
    tree = etree.parse(str(config_path))
    for configuration in tree.getroot():
        if etree.QName(configuration).localname != "Configuration":
            continue
        for block in configuration:
            if etree.QName(block).localname == "ChildObjects":
                return [(etree.QName(c).localname, c.text or "") for c in block
                        if isinstance(c.tag, str)]
    return []


def section_commands(ci_path, section):
    tree = etree.parse(str(ci_path))
    for node in tree.getroot():
        if etree.QName(node).localname != section:
            continue
        result = []
        for command in node:
            if not isinstance(command.tag, str):
                continue
            group = command.find(f"{{{CI_NS}}}CommandGroup")
            result.append((command.get("name", ""), (group.text or "") if group is not None else ""))
        return result
    return []


class InterfaceSubsystemUpstreamRegression(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory(prefix="iface subsys ")
        self.addCleanup(self._temp.cleanup)
        self.project = Path(self._temp.name)
        self.src = self.project / "src"

    def _iface(self, *args, cwd=None):
        return run_tool(IFACE, "interface-edit.py", *args, cwd=cwd or self.project)

    def _isubsys(self, *args, cwd=None):
        return run_tool(SUBS, "subsystem-edit.py", *args, cwd=cwd or self.project)

    # --- interface-edit --------------------------------------------------
    def test_interface_edit_operations_and_russian_type_aliases(self):
        write_config(self.project)
        ci = write_command_interface(self.project)
        run = self._iface("-CIPath", ci, "-Operation", "hide",
                          "-Value", "Справочники.Товары.StandardCommand.OpenList", "-NoValidate")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("[NORM]", run.stdout)
        names = [name for name, _group in section_commands(ci, "CommandsVisibility")]
        self.assertEqual(["Catalog.Товары.StandardCommand.OpenList"], names)

        run = self._iface("-CIPath", ci, "-Operation", "show",
                          "-Value", "Справочники.Товары.StandardCommand.OpenList", "-NoValidate")
        self.assertEqual(0, run.returncode, run.stderr)
        tree = etree.parse(str(ci))
        common = tree.getroot().find(f"{{{CI_NS}}}CommandsVisibility/{{{CI_NS}}}Command/"
                                     f"{{{CI_NS}}}Visibility/{{{XR_NS}}}Common")
        self.assertEqual("true", (common.text or "").strip())

        run = self._iface("-CIPath", ci, "-Operation", "place",
                          "-Value", json.dumps({"command": "Справочники.Товары.StandardCommand.Create",
                                                "group": "Группа1"}, ensure_ascii=False), "-NoValidate")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual([("Catalog.Товары.StandardCommand.Create", "Группа1")],
                         section_commands(ci, "CommandsPlacement"))

        run = self._iface("-CIPath", ci, "-Operation", "order",
                          "-Value", json.dumps({"group": "Группа1",
                                                "commands": ["Справочники.Товары.StandardCommand.Create"]},
                                               ensure_ascii=False), "-NoValidate")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual([("Catalog.Товары.StandardCommand.Create", "Группа1")],
                         section_commands(ci, "CommandsOrder"))

    def test_interface_edit_json_diagnostics_and_no_write(self):
        write_config(self.project)
        ci = write_command_interface(self.project)
        before = read_bytes(ci)
        cases = [
            (["-CIPath", ci, "-Operation", "place", "-Value", "{bad"],
             "expects a JSON object {command, group}"),
            (["-CIPath", ci, "-Operation", "hide", "-Value", "[bad"],
             "expects a JSON array of command names"),
            (["-CIPath", ci, "-Operation", "order", "-Value", '{"group":"G"}'],
             "order requires {group, commands:[...]}"),
        ]
        for args, message in cases:
            run = self._iface(*args, "-NoValidate")
            self.assertEqual(1, run.returncode)
            self.assertIn(message, run.stderr)
            self.assertNotIn("Traceback", run.stderr)
        self.assertEqual(before, read_bytes(ci), "a refused operation changed CommandInterface.xml")

    def test_interface_edit_definition_file_input_contract(self):
        write_config(self.project)
        ci = write_command_interface(self.project)
        definition = write_bytes(self.project / "ops.json", json.dumps(
            [{"operation": "hide", "value": "Справочники.Товары.StandardCommand.OpenList"}],
            ensure_ascii=False).encode("utf-16"))
        run = self._iface("-CIPath", ci, "-DefinitionFile", definition, "-NoValidate")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual(["Catalog.Товары.StandardCommand.OpenList"],
                         [name for name, _ in section_commands(ci, "CommandsVisibility")])

        cases = [
            (write_bytes(self.project / "scalar.json", b'"string"'), "got string"),
            (write_bytes(self.project / "number.json", b"42"), "got number"),
            (write_bytes(self.project / "null.json", b"null"), "got null"),
            (write_bytes(self.project / "cp1251.json", "Привет".encode("cp1251")), "is not valid UTF-8"),
            (write_bytes(self.project / "empty.json", b""), "input is empty"),
        ]
        list_path = write_bytes(self.project / "list.json",
                                b'[{"operation": "hide", "value": "Catalog.T.StandardCommand.OpenList"}, "bad"]')
        before = snapshot(self.project)
        for path, message in cases:
            run = self._iface("-CIPath", ci, "-DefinitionFile", path, "-NoValidate")
            self.assertEqual(1, run.returncode, f"{path.name}: {run.stderr}")
            self.assertIn(message, run.stderr)
            self.assertNotIn("Traceback", run.stderr)
        self.assertEqual(before, snapshot(self.project), "a refused definition file changed the tree")

    def test_interface_edit_creates_canonical_file(self):
        write_config(self.project)
        ci = self.project / "src" / "Ext" / "CommandInterface.xml"
        run = self._iface("-CIPath", ci, "-CreateIfMissing", "-Operation", "hide",
                          "-Value", "Catalog.T.StandardCommand.OpenList", "-NoValidate")
        self.assertEqual(0, run.returncode, run.stderr)
        data = read_bytes(ci)
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"), "no BOM")
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""), "not CRLF-only")
        self.assertFalse(data.endswith(b"\n"), "a new file must not end with a newline")
        self.assertIn(b'version="2.17"', data)

    def test_interface_edit_keeps_existing_eol_and_auto_validation_exit(self):
        for eol, tag in (("\n", "LF"), ("\r\n", "CRLF")):
            root = self.project / tag
            write_config(root, eol=eol)
            ci = write_command_interface(root, eol=eol)
            run = self._iface("-CIPath", ci, "-Operation", "hide",
                              "-Value", "Catalog.T.StandardCommand.OpenList", "-NoValidate")
            self.assertEqual(0, run.returncode, run.stderr)
            data = read_bytes(ci)
            crlf = data.count(b"\r\n")
            lone = data.count(b"\n") - crlf
            if eol == "\r\n":
                self.assertEqual(0, lone, f"{tag}: the file gained a bare LF")
            else:
                self.assertEqual(0, crlf, f"{tag}: the file gained CRLF")
            self.assertNotIn(b"&#13;", data)

        # A failing sibling validator is the run's result.
        root = self.project / "bad"
        write_config(root)
        ci = write_command_interface(root, body="")
        write_text(ci, command_interface_text().replace(
            "</CommandInterface>", '\t<CommandsWrongOrder/>\n</CommandInterface>'))
        run = self._iface("-CIPath", ci, "-Operation", "hide",
                          "-Value", "Catalog.T.StandardCommand.OpenList")
        self.assertEqual(1, run.returncode, "the validator exit code did not surface")
        self.assertIn("Running interface-validate", run.stdout)
        self.assertIn("изменение записано", run.stderr)

    def test_interface_edit_missing_sibling_validator_is_reported(self):
        tool_root = self.project / "tools"
        shutil.copytree(IFACE, tool_root / "1c-interface-manage" / "scripts",
                        ignore=shutil.ignore_patterns("interface-validate.py", "__pycache__", "*.ps1"))
        shutil.copytree(TOOLS / "_shared", tool_root / "_shared",
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(TOOLS / "_common", tool_root / "_common",
                        ignore=shutil.ignore_patterns("__pycache__"))
        write_config(self.project)
        ci = write_command_interface(self.project)
        run = subprocess.run(
            [sys.executable, "-B",
             str(tool_root / "1c-interface-manage" / "scripts" / "interface-edit.py"),
             "-CIPath", str(ci), "-Operation", "hide", "-Value", "Catalog.T.StandardCommand.OpenList"],
            cwd=str(self.project), capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(1, run.returncode)
        self.assertIn("interface-validate не найден", run.stderr)
        self.assertIn("остановлен до записи", run.stderr)
        self.assertIn("-NoValidate", run.stderr)
        self.assertTrue(ci.is_file(), "the existing CommandInterface.xml disappeared")

    def test_interface_edit_create_if_missing_is_transactional(self):
        """A missing target must not be created before the definition and the validator are
        validated: a refusal leaves neither the file nor its directories."""
        write_config(self.project)
        target = self.project / "src" / "Ext" / "CommandInterface.xml"
        self.assertFalse(os.path.exists(target.parent))
        definitions = {
            "scalar": write_bytes(self.project / "scalar.json", b'"string"'),
            "unknown-op": write_bytes(self.project / "unknown.json",
                                      b'[{"operation": "nope"}]'),
            "bad-value": write_bytes(self.project / "badvalue.json",
                                     b'{"operation": "place", "value": "{bad"}'),
        }
        before = snapshot(self.project)
        for label, definition in definitions.items():
            run = self._iface("-CIPath", target, "-CreateIfMissing",
                              "-DefinitionFile", definition, "-NoValidate")
            self.assertEqual(1, run.returncode, f"{label}: {run.stderr}")
            self.assertFalse(os.path.exists(target), f"{label}: the new file was created")
            self.assertFalse(os.path.exists(target.parent), f"{label}: the parent directory was created")
            self.assertEqual(before, snapshot(self.project), f"{label}: the tree changed")

        # A missing sibling validator is refused before the write; -NoValidate is the escape.
        tool_root = self.project / "tools"
        shutil.copytree(IFACE, tool_root / "1c-interface-manage" / "scripts",
                        ignore=shutil.ignore_patterns("interface-validate.py", "__pycache__", "*.ps1"))
        shutil.copytree(TOOLS / "_shared", tool_root / "_shared",
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(TOOLS / "_common", tool_root / "_common",
                        ignore=shutil.ignore_patterns("__pycache__"))
        copied = tool_root / "1c-interface-manage" / "scripts" / "interface-edit.py"
        run = subprocess.run(
            [sys.executable, "-B", str(copied), "-CIPath", str(target), "-CreateIfMissing",
             "-Operation", "hide", "-Value", "Catalog.T.StandardCommand.OpenList"],
            cwd=str(self.project), capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(1, run.returncode)
        self.assertIn("остановлен до записи", run.stderr)
        self.assertFalse(os.path.exists(target), "the validator preflight wrote the file")
        self.assertFalse(os.path.exists(target.parent), "the validator preflight created the directory")

        run = subprocess.run(
            [sys.executable, "-B", str(copied), "-CIPath", str(target), "-CreateIfMissing",
             "-Operation", "hide", "-Value", "Catalog.T.StandardCommand.OpenList", "-NoValidate"],
            cwd=str(self.project), capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(0, run.returncode, run.stderr)
        data = read_bytes(target)
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""))
        self.assertFalse(data.endswith(b"\n"))

    # --- interface-validate ---------------------------------------------
    def test_interface_validate_check14_owner_and_dump(self):
        write_config(self.project, version="2.17")
        ci = write_command_interface(self.project, version="2.17")
        run = run_tool(IFACE, "interface-validate.py", "-CIPath", ci, "-Detailed", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stdout)
        self.assertIn("matches the owner and the dump", run.stdout)

        write_text(ci, command_interface_text(version="2.16"))
        run = run_tool(IFACE, "interface-validate.py", "-CIPath", ci, cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("differs from its owner Configuration.xml (2.17)", run.stdout)

        # Owner agrees, the rest of the dump does not: a warning, not an error.
        write_config(self.project, version="2.17")
        write_subsystem(self.src / "Subsystems" / "X.xml", name="X", version="2.16")
        ci = write_command_interface(self.src / "Subsystems" / "X", version="2.16")
        run = run_tool(IFACE, "interface-validate.py", "-CIPath", ci, cwd=self.project)
        self.assertEqual(0, run.returncode, run.stdout)
        self.assertIn("differs from the dump (2.17)", run.stdout)
        self.assertIn("[WARN]", run.stdout)

    def test_interface_validate_stopped_message(self):
        write_config(self.project)
        ci = write_command_interface(
            self.project,
            body='\t<CommandsVisibility>\n\t\t<Command name=""/>\n\t\t<Command name=""/>\n'
                 '\t</CommandsVisibility>\n')
        run = run_tool(IFACE, "interface-validate.py", "-CIPath", ci, "-MaxErrors", "1",
                       cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("Stopped after 1 errors. Fix and re-run.", run.stdout)

    # --- subsystem-compile ----------------------------------------------
    def test_subsystem_compile_registers_in_canonical_position(self):
        write_config(self.src, children=[("Language", "Русский"), ("Catalog", "Товары"),
                                         ("Enum", "Виды")])
        run = run_tool(SUBS, "subsystem-compile.py", "-Value", '{"name":"Новая"}',
                       "-OutputDir", self.src, "-NoValidate", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual([("Language", "Русский"), ("Subsystem", "Новая"),
                          ("Catalog", "Товары"), ("Enum", "Виды")],
                         child_objects(self.src / "Configuration.xml"),
                         "the subsystem group is not in canonical position")

    def test_subsystem_compile_expands_empty_childobjects_and_keeps_style(self):
        config = write_text(self.src / "Configuration.xml", config_text().replace(
            "\t\t<ChildObjects>\n\t\t</ChildObjects>", "\t\t<ChildObjects/>"))
        before = read_bytes(config)
        run = run_tool(SUBS, "subsystem-compile.py", "-Value", '{"name":"Новая"}',
                       "-OutputDir", self.src, "-NoValidate", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        data = read_bytes(config)
        self.assertEqual(before[:3], data[:3], "the BOM state changed")
        self.assertIn(b"<ChildObjects>", data)
        self.assertIn("<Subsystem>Новая</Subsystem>", data.decode("utf-8-sig"))
        self.assertEqual(0, data.count(b"\r\n"), "the LF parent gained CRLF")
        self.assertIn(b"\n\t\t</ChildObjects>", data)

    def test_subsystem_compile_nested_parent_and_indent(self):
        write_config(self.project)
        parent = write_subsystem(self.src / "Subsystems" / "X.xml", name="X", children=("Старая",))
        before_text = parent.read_text(encoding="utf-8-sig")
        run = run_tool(SUBS, "subsystem-compile.py", "-Value", '{"name":"Вложенная"}',
                       "-OutputDir", self.src, "-Parent", parent, "-NoValidate", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        text = parent.read_text(encoding="utf-8-sig")
        self.assertIn("\t\t\t<Subsystem>Старая</Subsystem>\n\t\t\t<Subsystem>Вложенная</Subsystem>\n\t\t</ChildObjects>", text)
        self.assertTrue((self.src / "Subsystems" / "X" / "Subsystems" / "Вложенная.xml").is_file())
        self.assertEqual(before_text.split("\n")[0], text.split("\n")[0],
                         "the parent descriptor header changed")

    def test_subsystem_compile_bool_dsl_bot_and_221_namespace(self):
        write_config(self.project, version="2.21", children=[("Language", "Русский")])
        run = run_tool(SUBS, "subsystem-compile.py", "-Value", json.dumps({
            "name": "Новая",
            "content": ["Bots.Бот1", "Справочники.Товары"],
            "includeInCommandInterface": "нет",
            "useOneCommand": 1,
        }, ensure_ascii=False), "-OutputDir", self.src, "-NoValidate", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        data = read_bytes(self.src / "Subsystems" / "Новая.xml")
        text = data.decode("utf-8-sig")
        self.assertIn('xmlns:pal="http://v8.1c.ru/8.1/data/ui/colors/palette"', text)
        self.assertIn('version="2.21"', text)
        self.assertIn(">Bot.Бот1</xr:Item>", text)
        self.assertIn("<IncludeInCommandInterface>false</IncludeInCommandInterface>", text)
        self.assertIn("<UseOneCommand>true</UseOneCommand>", text)
        self.assertFalse(data.endswith(b"\n"), "the subsystem file ends with a newline")

        before = snapshot(self.project)
        run = run_tool(SUBS, "subsystem-compile.py", "-Value",
                       '{"name":"Плох","includeInCommandInterface":"yes"}',
                       "-OutputDir", self.src, "-NoValidate", cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn('includeInCommandInterface = "yes": expected true or false', run.stderr)
        self.assertEqual(before, snapshot(self.project), "a refused definition wrote a file")

    def test_subsystem_compile_json_input_contract(self):
        write_config(self.project)
        definition = write_bytes(self.project / "def.json", json.dumps(
            {"name": "ИзФайла", "useOneCommand": "да"}, ensure_ascii=False).encode("utf-16"))
        run = run_tool(SUBS, "subsystem-compile.py", "-DefinitionFile", definition,
                       "-OutputDir", self.src, "-NoValidate", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertTrue((self.src / "Subsystems" / "ИзФайла.xml").is_file())
        cases = [
            (write_bytes(self.project / "scalar.json", b'"scalar"'), "JSON must have 'name' field"),
            (write_bytes(self.project / "cp1251.json", "Привет".encode("cp1251")), "is not valid UTF-8"),
            (write_bytes(self.project / "empty.json", b""), "input is empty"),
        ]
        before = snapshot(self.project)
        for path, message in cases:
            run = run_tool(SUBS, "subsystem-compile.py", "-DefinitionFile", path,
                           "-OutputDir", self.src, "-NoValidate", cwd=self.project)
            self.assertEqual(1, run.returncode)
            self.assertIn(message, run.stderr)
            self.assertNotIn("Traceback", run.stderr)
        self.assertEqual(before, snapshot(self.project), "a refused definition wrote a file")

    def test_subsystem_compile_external_root_format_version(self):
        epf = self.project / "epf"
        write_text(epf / "Obrabotka.xml",
                   f'<?xml version="1.0" encoding="utf-8"?>\n'
                   f'<MetaDataObject xmlns="{MD_NS}" version="2.21">\n'
                   f"\t<ExternalDataProcessor uuid=\"{CONFIG_UUID}\"><Properties><Name>Obrabotka</Name></Properties></ExternalDataProcessor>\n"
                   f"</MetaDataObject>")
        out = epf / "Obrabotka"
        out.mkdir()
        run = run_tool(SUBS, "subsystem-compile.py", "-Value", '{"name":"Внутри"}',
                       "-OutputDir", out, "-NoValidate", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        text = read_bytes(out / "Subsystems" / "Внутри.xml").decode("utf-8-sig")
        self.assertIn('version="2.21"', text)
        self.assertIn('xmlns:pal=', text)

    def test_subsystem_compile_auto_validation_exit(self):
        write_config(self.project)
        run = run_tool(SUBS, "subsystem-compile.py", "-Value", '{"name":"1Плохое"}',
                       "-OutputDir", self.src, cwd=self.project)
        self.assertEqual(1, run.returncode, "the validator exit code did not surface")
        self.assertIn("Running subsystem-validate", run.stdout)
        self.assertIn("файл записан, но проверка не пройдена", run.stderr)

    # --- Local hardening: no-write preflight / deferred sidecars --------
    def test_subsystem_compile_missing_validator_writes_nothing(self):
        write_config(self.src)
        tool_root = self.project / "tools"
        shutil.copytree(SUBS, tool_root / "1c-subsystem-manage" / "scripts",
                        ignore=shutil.ignore_patterns("subsystem-validate.py", "__pycache__", "*.ps1"))
        shutil.copytree(TOOLS / "_shared", tool_root / "_shared",
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(TOOLS / "_common", tool_root / "_common",
                        ignore=shutil.ignore_patterns("__pycache__"))
        compiled = tool_root / "1c-subsystem-manage" / "scripts" / "subsystem-compile.py"
        before = snapshot(self.project)
        run = subprocess.run(
            [sys.executable, "-B", str(compiled), "-Value", '{"name":"Новая"}',
             "-OutputDir", str(self.src)],
            cwd=str(self.project), capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(1, run.returncode)
        self.assertIn("остановлен до записи", run.stderr)
        self.assertFalse((self.src / "Subsystems").exists(), "the preflight created a directory")
        self.assertEqual(before, snapshot(self.project), "the preflight wrote a file")

        run = subprocess.run(
            [sys.executable, "-B", str(compiled), "-Value", '{"name":"Новая"}',
             "-OutputDir", str(self.src), "-NoValidate"],
            cwd=str(self.project), capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertTrue((self.src / "Subsystems" / "Новая.xml").is_file())

    def test_subsystem_edit_second_invalid_operation_leaves_no_sidecar(self):
        write_config(self.src)
        path = write_subsystem(self.src / "Subsystems" / "X.xml", name="X")
        definition = write_bytes(self.project / "ops.json", json.dumps(
            [{"operation": "add-child", "value": "Вложенная"}, {"operation": "nope"}],
            ensure_ascii=False).encode("utf-8"))
        before = snapshot(self.project)
        run = self._isubsys("-SubsystemPath", path, "-DefinitionFile", definition, "-NoValidate")
        self.assertEqual(1, run.returncode)
        self.assertIn("Unknown operation: nope", run.stderr)
        self.assertFalse((self.src / "Subsystems" / "X").exists(),
                         "the deferred stub directory was created by a refused run")
        self.assertEqual(before, snapshot(self.project), "a refused run changed the tree")

    def test_subsystem_edit_add_content_creates_missing_element(self):
        """A scaffold without <Content> (borrowed or older dump) must not block add-content."""
        write_config(self.src)
        path = write_subsystem(self.src / "Subsystems" / "X.xml", name="X", with_content=False)
        self.assertNotIn(b"<Content", path.read_bytes())
        run = self._isubsys("-SubsystemPath", path, "-Operation", "add-content",
                            "-Value", "Справочник.Номенклатура", "-NoValidate")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("Created <Content> element", run.stdout)
        tree = etree.parse(str(path))
        subsystem = tree.getroot()[0]
        props = subsystem.find(f"{{{MD_NS}}}Properties")
        names = [etree.QName(child).localname for child in props if isinstance(child.tag, str)]
        self.assertEqual("Content", names[-1], f"Content is not last in Properties: {names}")
        items = [((i.text or "").strip()) for i in props.findall(f"{{{MD_NS}}}Content/{{{XR_NS}}}Item")]
        self.assertEqual(["Catalog.Номенклатура"], items)

    def test_subsystem_edit_remove_content_missing_element_is_noop(self):
        """No <Content> means empty content: remove warns per item and writes nothing."""
        write_config(self.src)
        path = write_subsystem(self.src / "Subsystems" / "X.xml", name="X", with_content=False)
        before = snapshot(self.project)
        run = self._isubsys("-SubsystemPath", path, "-Operation", "remove-content",
                            "-Value", "Справочник.Номенклатура", "-NoValidate")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("Content item not found", run.stdout)
        self.assertEqual(before, snapshot(self.project), "a no-op remove rewrote the tree")

    def test_subsystem_edit_missing_validator_writes_nothing(self):
        write_config(self.src)
        path = write_subsystem(self.src / "Subsystems" / "X.xml", name="X")
        tool_root = self.project / "tools"
        shutil.copytree(SUBS, tool_root / "1c-subsystem-manage" / "scripts",
                        ignore=shutil.ignore_patterns("subsystem-validate.py", "__pycache__", "*.ps1"))
        shutil.copytree(TOOLS / "_shared", tool_root / "_shared",
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(TOOLS / "_common", tool_root / "_common",
                        ignore=shutil.ignore_patterns("__pycache__"))
        edited = tool_root / "1c-subsystem-manage" / "scripts" / "subsystem-edit.py"
        before = snapshot(self.project)
        run = subprocess.run(
            [sys.executable, "-B", str(edited), "-SubsystemPath", str(path),
             "-Operation", "add-child", "-Value", "Вложенная"],
            cwd=str(self.project), capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(1, run.returncode)
        self.assertIn("остановлен до записи", run.stderr)
        self.assertEqual(before, snapshot(self.project), "the preflight wrote a file")

    def test_subsystem_edit_batch_add_then_remove_child_has_no_net_sidecar(self):
        write_config(self.src)
        path = write_subsystem(self.src / "Subsystems" / "X.xml", name="X")
        definition = write_bytes(self.project / "ops.json", json.dumps(
            [{"operation": "add-child", "value": "Временная"},
             {"operation": "remove-child", "value": "Временная"}],
            ensure_ascii=False).encode("utf-8"))
        run = self._isubsys("-SubsystemPath", path, "-DefinitionFile", definition, "-NoValidate")
        self.assertEqual(0, run.returncode, run.stderr)
        text = read_bytes(path).decode("utf-8-sig")
        self.assertNotIn("Временная", text, "the removed child stayed registered")
        self.assertFalse((self.src / "Subsystems" / "X" / "Subsystems" / "Временная.xml").exists(),
                         "an add+remove batch left an orphan stub")
        self.assertFalse((self.src / "Subsystems" / "X" / "Subsystems").exists(),
                         "an add+remove batch created the child directory")

    def test_subsystem_edit_symlinked_child_directory_leaves_parent_untouched(self):
        write_config(self.src)
        path = write_subsystem(self.src / "Subsystems" / "X.xml", name="X")
        outside = self.project / "outside"
        outside.mkdir()
        child_dir = self.src / "Subsystems" / "X" / "Subsystems"
        child_dir.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.symlink(outside, child_dir)
        except (OSError, NotImplementedError, AttributeError):
            self.skipTest("symlinks unavailable on this host")
        before = snapshot(self.project)
        run = self._isubsys("-SubsystemPath", path, "-Operation", "add-child",
                            "-Value", "Вложенная", "-NoValidate")
        self.assertEqual(1, run.returncode)
        self.assertIn("resolves outside", run.stderr)
        self.assertEqual(before, snapshot(self.project),
                         "the parent was saved before the confinement refusal")
        self.assertEqual([], list(outside.iterdir()), "the symlink redirected the stub")

    def test_subsystem_names_that_are_not_identifiers_are_refused(self):
        write_config(self.src)
        path = write_subsystem(self.src / "Subsystems" / "X.xml", name="X")
        before = snapshot(self.project)
        for name in ("../../escape", "a/b", "..", "C:\\abs", "con"):
            run = self._isubsys("-SubsystemPath", path, "-Operation", "add-child",
                                "-Value", name, "-NoValidate")
            self.assertEqual(1, run.returncode, f"{name}: {run.stderr}")
            self.assertIn("is not a safe file name", run.stderr)
        run = run_tool(SUBS, "subsystem-compile.py", "-Value",
                       json.dumps({"name": "../escape"}, ensure_ascii=False),
                       "-OutputDir", self.src, "-NoValidate", cwd=self.project)
        self.assertEqual(1, run.returncode)
        self.assertIn("is not a safe file name", run.stderr)
        self.assertEqual(before, snapshot(self.project), "a refused name wrote outside the tree")

    # --- subsystem-edit --------------------------------------------------
    def test_subsystem_edit_content_aliases_and_eol(self):
        write_config(self.project)
        for eol, tag in (("\n", "LF"), ("\r\n", "CRLF")):
            root = self.project / tag
            write_config(root, eol=eol)
            path = write_subsystem(root / "Subsystems" / "X.xml", name="X", eol=eol)
            run = self._isubsys("-SubsystemPath", path, "-Operation", "add-content",
                                "-Value", "РегистрыРасчёта.Р1", "-NoValidate", cwd=root)
            self.assertEqual(0, run.returncode, run.stderr)
            data = read_bytes(path)
            crlf = data.count(b"\r\n")
            lone = data.count(b"\n") - crlf
            if eol == "\r\n":
                self.assertEqual(0, lone, f"{tag}: the file gained a bare LF")
            else:
                self.assertEqual(0, crlf, f"{tag}: the file gained CRLF")
            self.assertNotIn(b"&#13;", data)
            self.assertFalse(data.endswith(b"\n"), f"{tag}: a final newline was added")
            self.assertIn(b"CalculationRegister.", data)

    def test_subsystem_edit_set_property_and_refusals(self):
        write_config(self.project)
        path = write_subsystem(self.src / "Subsystems" / "X.xml", name="X")
        before = read_bytes(path)
        run = self._isubsys("-SubsystemPath", path, "-Operation", "set-property",
                            "-Value", "{bad", "-NoValidate")
        self.assertEqual(1, run.returncode)
        self.assertIn("expects a JSON object {name, value}", run.stderr)
        self.assertEqual(before, read_bytes(path), "a refused operation changed the subsystem")

        run = self._isubsys("-SubsystemPath", path, "-Operation", "set-property",
                            "-Value", json.dumps({"name": "Comment", "value": 'A & <B> "q"'},
                                                 ensure_ascii=False), "-NoValidate")
        self.assertEqual(0, run.returncode, run.stderr)
        text = read_bytes(path).decode("utf-8-sig")
        self.assertIn("<Comment>A &amp; &lt;B&gt; \"q\"</Comment>", text)

    def test_subsystem_edit_definition_scalar_and_valid(self):
        write_config(self.project)
        path = write_subsystem(self.src / "Subsystems" / "X.xml", name="X")
        scalar = write_bytes(self.project / "scalar.json", b'"string"')
        before = snapshot(self.project)
        run = self._isubsys("-SubsystemPath", path, "-DefinitionFile", scalar, "-NoValidate")
        self.assertEqual(1, run.returncode)
        self.assertIn("got string", run.stderr)
        self.assertNotIn("Traceback", run.stderr)
        self.assertEqual(before, snapshot(self.project), "a refused definition changed the tree")

        definition = write_bytes(self.project / "ops.json", json.dumps(
            [{"operation": "add-content", "value": ["Справочники.Товары", "Bots.Бот"]}],
            ensure_ascii=False).encode("utf-8"))
        run = self._isubsys("-SubsystemPath", path, "-DefinitionFile", definition, "-NoValidate")
        self.assertEqual(0, run.returncode, run.stderr)
        text = read_bytes(path).decode("utf-8-sig")
        self.assertIn(">Catalog.Товары<", text)
        self.assertIn(">Bot.Бот<", text)

    def test_subsystem_edit_auto_validation_exit(self):
        write_config(self.project)
        path = write_subsystem(self.src / "Subsystems" / "X.xml", name="X")
        run = self._isubsys("-SubsystemPath", path, "-Operation", "set-property",
                            "-Value", json.dumps({"name": "Name", "value": ""}))
        self.assertEqual(1, run.returncode, "the validator exit code did not surface")
        self.assertIn("Running subsystem-validate", run.stdout)
        self.assertIn("изменение записано", run.stderr)

    def test_subsystem_edit_child_stub_221_namespace(self):
        write_config(self.project, version="2.21")
        path = write_subsystem(self.src / "Subsystems" / "X.xml", name="X", version="2.21")
        run = self._isubsys("-SubsystemPath", path, "-Operation", "add-child",
                            "-Value", "Дочка", "-NoValidate")
        self.assertEqual(0, run.returncode, run.stderr)
        stub = read_bytes(self.src / "Subsystems" / "X" / "Subsystems" / "Дочка.xml")
        text = stub.decode("utf-8-sig")
        self.assertIn('version="2.21"', text)
        self.assertIn('xmlns:pal=', text)
        self.assertFalse(stub.endswith(b"\n"), "the stub ends with a newline")

    # --- subsystem-info (no substantive delta) ---------------------------
    def test_subsystem_info_overview_runs(self):
        write_config(self.project)
        path = write_subsystem(self.src / "Subsystems" / "X.xml", name="X",
                               content=("Catalog.Товары",))
        run = run_tool(SUBS, "subsystem-info.py", "-SubsystemPath", path, cwd=self.project)
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertIn("X", run.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
