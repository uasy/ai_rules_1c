#!/usr/bin/env python3
"""Focused parity checks for the Python 1c-db-ops ports against upstream 4a8f523.

Run: python -B tools/tests/db-ports-upstream-regression.py

The upstream .ps1 contracts are exercised through the real CLI of each .py port:
argument construction, ordering, exit codes, refusals and the documented local
extensions. No real 1cv8 / ibcmd is executed: every platform call goes to a
temporary POSIX-shell stub that records its argv and simulates /Out, /DumpResult
and the output of a batch command. Real git is used only for db-load-git change
collection (offline, temp repository).
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "content/skills/1c-metadata-manage/tools/1c-db-ops/scripts"

STUB = r"""#!/bin/sh
log="$DB_STUB_LOG"
for a in "$@"; do printf '%s\n' "$a" >> "$log"; done
printf '\036\n' >> "$log"
is_check=0
for a in "$@"; do [ "$a" = "/CheckCanApplyConfigurationExtensions" ] && is_check=1; done
prev=
for a in "$@"; do
  if [ "$prev" = "/Out" ]; then printf '%s' "${DB_STUB_OUT:-}" > "$a"; fi
  if [ "$prev" = "/DumpResult" ] && [ "$is_check" = 0 ]; then printf '%s' "${DB_STUB_RESULT:-0}" > "$a"; fi
  if [ "$prev" = "/DumpResult" ] && [ "$is_check" = 1 ]; then printf '%s' "${DB_STUB_CHECK_RESULT:-0}" > "$a"; fi
  if [ "$prev" = "/DumpConfigToFiles" ]; then
    mkdir -p "$a"; printf x > "$a/Configuration.xml"
  fi
  if [ "$prev" = "/DumpCfg" ] || [ "$prev" = "/DumpIB" ]; then printf x > "$a"; fi
  prev="$a"
done
if [ "$is_check" = 1 ]; then
  [ -n "$DB_STUB_CHECK_OUT" ] && printf '%s' "$DB_STUB_CHECK_OUT" >> "$DB_STUB_CHECK_LOG"
  exit "${DB_STUB_CHECK_CODE:-0}"
fi
if [ "${DB_STUB_EXPORT:-0}" = 1 ]; then
  last=""
  for a in "$@"; do case "$a" in */export) last="$a";; esac; done
  [ -n "$last" ] && mkdir -p "$last" && printf x > "$last/exported.xml"
fi
exit "${DB_STUB_CODE:-0}"
"""


def posix_only(test):
    def wrapper(self):
        if os.name == "nt":
            self.skipTest("the platform stub is a POSIX shell script")
        return test(self)
    return wrapper


class DbPortsUpstreamRegression(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="db ports ")
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name).resolve()
        (self.project / "bases" / "dev").mkdir(parents=True)
        (self.project / "templates").mkdir()
        (self.project / "templates" / "base.dt").write_bytes(b"fixture")
        bin_dir = self.project / "bin"
        bin_dir.mkdir()
        for name in ("1cv8", "ibcmd"):
            stub = bin_dir / name
            stub.write_text(STUB, encoding="utf-8", newline="\n")
            stub.chmod(0o755)
        self.log = self.project / "argv.log"
        self.env = dict(os.environ)
        self.env["DB_STUB_LOG"] = str(self.log)
        self.env.pop("DB_STUB_OUT", None)
        self.env.pop("DB_STUB_RESULT", None)
        self.env.pop("DB_STUB_CHECK_CODE", None)
        self.env.pop("DB_STUB_CHECK_OUT", None)
        self.env.pop("DB_STUB_EXPORT", None)
        self.env.pop("DB_STUB_CODE", None)
        (self.project / ".dev.env").write_text(
            "REPOSITORY_PATH=//repo/share\n"
            "REPOSITORY_USER=repoUser\n"
            "REPOSITORY_PASSWORD=repoPass\n",
            encoding="utf-8",
        )

    # --- helpers ---------------------------------------------------------
    def exe(self, name="1cv8"):
        return str(self.project / "bin" / name)

    def calls(self):
        if not self.log.exists():
            return []
        calls, current = [], []
        for line in self.log.read_text(encoding="utf-8").split("\n"):
            if line == "\x1e":
                if current:
                    calls.append(current)
                current = []
            elif line != "":
                current.append(line)
        if current:
            calls.append(current)
        return calls

    def run_tool(self, name, *args, env=None, cwd=None):
        run_env = dict(self.env)
        run_env.update(env or {})
        run = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / (name + ".py")), *args],
            cwd=str(cwd or self.project),
            env=run_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        return run

    def assert_repository(self, argv, path, user, password):
        """Canonical Designer shape: the key and its value are separate arguments."""
        for key, value in (("/ConfigurationRepositoryF", path),
                           ("/ConfigurationRepositoryN", user),
                           ("/ConfigurationRepositoryP", password)):
            self.assertIn(key, argv)
            self.assertEqual(value, argv[argv.index(key) + 1])

    def assert_connection(self, argv, info_base):
        index = argv.index("/F")
        self.assertEqual(str(self.project / info_base), argv[index + 1])

    def assert_in_order(self, argv, *tokens):
        indexes = []
        for token in tokens:
            index = -1
            for i, value in enumerate(argv):
                if value == token or value.startswith(token):
                    index = i
                    break
            self.assertGreaterEqual(index, 0, f"{token} missing in {argv}")
            indexes.append(index)
        self.assertEqual(indexes, sorted(indexes), f"order broken in {argv}")

    # --- db-update -------------------------------------------------------
    @posix_only
    def test_update_1cv8_connection_repository_and_session_terminate(self):
        run = self.run_tool(
            "db-update", "-V8Path", self.exe(), "-InfoBasePath", "bases/dev",
            "-Dynamic", "on", "-SessionTerminate", "force",
            "-UserName", "Admin", "-Password", "Secret123",
        )
        self.assertEqual(0, run.returncode, run.stderr)
        calls = self.calls()
        self.assertEqual(1, len(calls))
        argv = calls[0]
        self.assertEqual("DESIGNER", argv[0])
        self.assert_connection(argv, "bases/dev")
        self.assert_repository(argv, "//repo/share", "repoUser", "repoPass")
        self.assertIn("/N***", run.stdout)
        self.assertIn("DESIGNER", run.stdout)
        self.assertNotIn("Secret123", run.stdout + run.stderr)
        self.assertNotIn("repoPass", run.stdout + run.stderr)
        self.assert_in_order(argv, "/UpdateDBCfg", "-Dynamic+", "-SessionTerminate", "force")
        self.assertLess(argv.index("-SessionTerminate"), argv.index("/Out"))

    @posix_only
    def test_update_dynamic_spellings_and_1cv8_prompt(self):
        for value, expected in (("disable", "-Dynamic-"), ("auto", "-Dynamic+"),
                                ("off", "-Dynamic-"), ("yes", "-Dynamic+")):
            self.log.unlink(missing_ok=True)
            run = self.run_tool("db-update", "-V8Path", self.exe(),
                                "-InfoBasePath", "bases/dev", "-Dynamic", value)
            self.assertEqual(0, run.returncode, f"{value}: {run.stderr}")
            self.assertIn(expected, self.calls()[0], value)
        self.log.unlink(missing_ok=True)
        run = self.run_tool("db-update", "-V8Path", self.exe(), "-InfoBasePath", "bases/dev",
                            "-SessionTerminate", "prompt")
        self.assertEqual(0, run.returncode, run.stderr)
        argv = self.calls()[0]
        self.assertEqual("prompt", argv[argv.index("-SessionTerminate") + 1])

    @posix_only
    def test_update_log_failure_lines_exit_1_and_batch_command_refused(self):
        run = self.run_tool("db-update", "-V8Path", self.exe(), "-InfoBasePath", "bases/dev",
                            env={"DB_STUB_OUT": "Ошибка обновления конфигурации базы данных: x"})
        self.assertEqual(1, run.returncode)
        self.assertIn("failure line", run.stderr)
        self.log.unlink(missing_ok=True)
        run = self.run_tool("db-update", "-V8Path", self.exe(), "-InfoBasePath", "bases/dev",
                            "-AdditionalV8Arguments", "/CheckConfig")
        self.assertEqual(1, run.returncode)
        self.assertIn("batch command", run.stderr)
        self.assertEqual([], self.calls(), "the platform was called despite the refusal")

    @posix_only
    def test_relative_infobase_without_project_markers_uses_cwd(self):
        with tempfile.TemporaryDirectory(prefix="plain ") as plain:
            base = Path(plain) / "bases" / "dev"
            base.mkdir(parents=True)
            run = self.run_tool("db-update", "-V8Path", self.exe(), "-InfoBasePath", "bases/dev",
                                cwd=Path(plain))
            self.assertEqual(0, run.returncode, run.stderr)
            argv = self.calls()[0]
            self.assertEqual(str(base), argv[argv.index("/F") + 1])

    def test_infobase_path_accepts_a_bare_file_wrapper_and_refuses_a_compound_string(self):
        """Canonical ConvertTo-CleanPath (upstream b02dde9): a bare File="..." wrapper is
        unwrapped for -InfoBasePath; a compound connection string is refused instead of
        being silently truncated, a drive-relative C:x and an inner quote are refused."""
        base = self.project / "bases" / "dev"
        base.mkdir(parents=True, exist_ok=True)
        (self.project / ".dev.env").write_text("PLATFORM_PATH=bin\n", encoding="utf-8")
        for value in (f'File="{base}"', f"File={base};", f'  "File=""{base}"""  '.replace('""', '"')):
            run = self.run_tool("db-update", "-V8Path", self.exe(), "-InfoBasePath", value)
            self.assertEqual(0, run.returncode, f"{value}: {run.stderr}")
            argv = self.calls()[-1]
            self.assertEqual(str(base), argv[argv.index("/F") + 1], value)
        for value, expected in (
                (f"File={base};Usr=admin", "compound connection string"),
                ("C:bases", "relative to the current directory of drive C:"),
                (f'{base}"x', "contains a quote character")):
            run = self.run_tool("db-update", "-V8Path", self.exe(), "-InfoBasePath", value)
            self.assertNotEqual(0, run.returncode, value)
            self.assertIn(expected, run.stderr, value)

    @posix_only
    def test_extension_repository_comes_from_the_registry_record(self):
        (self.project / ".v8-project.json").write_text(json.dumps({
            "databases": [{
                "path": "bases/dev",
                "extensions": [{"name": "Ext1", "repository": {
                    "path": "//ext/repo", "user": "euUser", "password": "extPass9"}}],
            }],
        }), encoding="utf-8")
        run = self.run_tool("db-update", "-V8Path", self.exe(), "-InfoBasePath", "bases/dev",
                            "-Extension", "Ext1")
        self.assertEqual(0, run.returncode, run.stderr)
        argv = self.calls()[0]
        self.assert_repository(argv, "//ext/repo", "euUser", "extPass9")
        self.assertIn("/ConfigurationRepositoryP", run.stdout)
        self.assertNotIn("extPass9", run.stdout + run.stderr)

    @posix_only
    def test_update_apply_check_is_separate_and_opt_in(self):
        run = self.run_tool("db-update", "-V8Path", self.exe(), "-InfoBasePath", "bases/dev",
                            "-Extension", "Ext1", "-ApplyCheck",
                            env={"DB_STUB_CHECK_CODE": "1"})
        self.assertEqual(1, run.returncode)
        calls = self.calls()
        self.assertEqual(2, len(calls), calls)
        self.assertEqual("DESIGNER", calls[1][0])
        self.assertIn("/CheckCanApplyConfigurationExtensions", calls[1])
        self.assertNotIn("/UpdateDBCfg", calls[1])
        self.assertIn("-Extension", calls[1])
        self.assertIn("will not apply", run.stderr)
        self.log.unlink(missing_ok=True)
        run = self.run_tool("db-update", "-V8Path", self.exe(), "-InfoBasePath", "bases/dev",
                            "-Extension", "Ext1", "-NoApplyCheck", "-ApplyCheck",
                            env={"DB_STUB_CHECK_CODE": "1"})
        self.assertEqual(0, run.returncode)
        self.assertEqual(1, len(self.calls()))

    @posix_only
    def test_update_ibcmd_dynamic_session_and_dbms(self):
        run = self.run_tool("db-update", "-V8Path", self.exe("ibcmd"),
                            "-InfoBasePath", "bases/dev", "-Dynamic", "disable",
                            "-SessionTerminate", "force")
        self.assertEqual(0, run.returncode, run.stderr)
        argv = self.calls()[0]
        self.assertEqual(["infobase", "config", "apply"], argv[:3])
        self.assertIn("--dynamic=disable", argv)
        self.assertIn("--session-terminate=force", argv)
        self.log.unlink(missing_ok=True)
        run = self.run_tool("db-update", "-V8Path", self.exe("ibcmd"),
                            "-Dbms", "PostgreSQL", "-DbServer", "pg", "-DbName", "base1",
                            "-DbUser", "u1", "-DbPassword", "Secr3t")
        self.assertEqual(0, run.returncode, run.stderr)
        argv = self.calls()[0]
        self.assertIn("--dbms=PostgreSQL", argv)
        self.assertIn("--db-pwd=Secr3t", argv)
        self.assertNotIn("Secr3t", run.stdout + run.stderr)

    # --- db-load-xml -----------------------------------------------------
    @posix_only
    def test_load_xml_listed_files_are_partial_and_configuration_xml_is_flagged(self):
        config = self.project / "src"
        (config / "Catalogs").mkdir(parents=True)
        (config / "Catalogs" / "A.xml").write_text("<x/>", encoding="utf-8")
        run = self.run_tool("db-load-xml", "-V8Path", self.exe(), "-InfoBasePath", "bases/dev",
                            "-ConfigDir", "src", "-Files", "Catalogs/A.xml", "-Mode", "Full")
        self.assertEqual(0, run.returncode, run.stderr)
        argv = self.calls()[0]
        self.assertIn("-listFile", argv)
        self.assertIn("-partial", argv)
        self.assertIn("not applied", run.stdout)
        self.log.unlink(missing_ok=True)
        run = self.run_tool("db-load-xml", "-V8Path", self.exe(), "-InfoBasePath", "bases/dev",
                            "-ConfigDir", "src", "-Files", "Configuration.xml")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("ПОЛНУЮ загрузку", run.stdout)

    @posix_only
    def test_load_xml_refusals_and_apply_check(self):
        config = self.project / "src"
        config.mkdir()
        run = self.run_tool("db-load-xml", "-V8Path", self.exe(), "-InfoBasePath", "bases/dev",
                            "-ConfigDir", "src", "-AllExtensions", "-Files", "a.xml")
        self.assertEqual(1, run.returncode)
        self.assertIn("cannot be combined with a partial load", run.stderr)
        self.assertEqual([], self.calls())
        run = self.run_tool("db-load-xml", "-V8Path", self.exe(), "-InfoBasePath", "bases/dev",
                            "-ConfigDir", "src", "-Extension", "Ext1", "-ApplyCheck",
                            env={"DB_STUB_CHECK_CODE": "1"})
        self.assertEqual(1, run.returncode)
        calls = self.calls()
        self.assertEqual(2, len(calls), calls)
        self.assertEqual("DESIGNER", calls[0][0])
        self.assertEqual("DESIGNER", calls[1][0])
        self.assertIn("/LoadConfigFromFiles", calls[0])
        self.assertNotIn("/LoadConfigFromFiles", calls[1])
        self.assertIn("/CheckCanApplyConfigurationExtensions", calls[1])

    # --- db-dump-xml -----------------------------------------------------
    @posix_only
    def test_dump_xml_objects_and_objects_file_switch_to_partial(self):
        config = self.project / "out"
        config.mkdir()
        obj_file = self.project / "objects.txt"
        obj_file.write_text("# comment\nCatalogs/A.xml\n", encoding="utf-8")
        run = self.run_tool("db-dump-xml", "-V8Path", self.exe(), "-InfoBasePath", "bases/dev",
                            "-ConfigDir", "out", "-ObjectsFile", "objects.txt")
        self.assertEqual(0, run.returncode, run.stderr)
        argv = self.calls()[0]
        self.assertIn("-listFile", argv)
        self.assertIn("Objects to dump: 1", run.stdout)
        run = self.run_tool("db-dump-xml", "-V8Path", self.exe(), "-InfoBasePath", "bases/dev",
                            "-ConfigDir", "out", "-Mode", "UpdateInfo", "-Objects", "Catalog.A")
        self.assertEqual(1, run.returncode)
        self.assertIn("does not take an object list", run.stderr)

    @posix_only
    def test_dump_xml_changes_auto_full_without_force(self):
        config = self.project / "empty"
        config.mkdir()
        run = self.run_tool("db-dump-xml", "-V8Path", self.exe(), "-InfoBasePath", "bases/dev",
                            "-ConfigDir", "empty")
        self.assertEqual(0, run.returncode, run.stderr)
        argv = self.calls()[0]
        self.assertNotIn("-update", argv)
        self.assertIn("first dump is full", run.stdout)
        self.log.unlink(missing_ok=True)
        (config / "ConfigDumpInfo.xml").write_text("<x/>", encoding="utf-8")
        run = self.run_tool("db-dump-xml", "-V8Path", self.exe(), "-InfoBasePath", "bases/dev",
                            "-ConfigDir", "empty", "-Mode", "Changes")
        self.assertEqual(0, run.returncode, run.stderr)
        argv = self.calls()[0]
        self.assertIn("-update", argv)
        self.assertNotIn("-force", argv)
        (config / "ConfigDumpInfo.xml").unlink()
        run = self.run_tool("db-dump-xml", "-V8Path", self.exe(), "-InfoBasePath", "bases/dev",
                            "-ConfigDir", "empty", "-Mode", "Changes")
        self.assertEqual(1, run.returncode)
        self.assertIn("ConfigDumpInfo.xml", run.stderr)

    @posix_only
    def test_dump_xml_ibcmd_sync_and_full_overlay(self):
        config = self.project / "out"
        config.mkdir()
        (config / "ConfigDumpInfo.xml").write_text("<x/>", encoding="utf-8")
        (config / "Configuration.xml").write_text("<x/>", encoding="utf-8")
        run = self.run_tool("db-dump-xml", "-V8Path", self.exe("ibcmd"),
                            "-InfoBasePath", "bases/dev", "-ConfigDir", "out", "-Mode", "Changes")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("--sync", self.calls()[0])
        self.log.unlink(missing_ok=True)
        run = self.run_tool("db-dump-xml", "-V8Path", self.exe("ibcmd"),
                            "-InfoBasePath", "bases/dev", "-ConfigDir", "out", "-Mode", "Full",
                            env={"DB_STUB_EXPORT": "1"})
        self.assertEqual(0, run.returncode, run.stderr)
        argv = self.calls()[0]
        self.assertEqual(["infobase", "config", "export"], argv[:3])
        self.assertNotEqual(str(config), argv[-1], "a full export must go to a temp directory")
        self.assertTrue((config / "exported.xml").is_file(), "the temp export was not copied over")

    # --- db-create / db-dump-cf / db-run ---------------------------------
    @posix_only
    def test_create_paths_are_absolute_and_batch_commands_refused(self):
        run = self.run_tool("db-create", "-V8Path", self.exe(), "-InfoBasePath", "bases/new",
                            "-UseTemplate", "templates/base.dt")
        self.assertEqual(0, run.returncode, run.stderr)
        argv = self.calls()[0]
        self.assertTrue(any(v.startswith("File=") and v.endswith(str(self.project / "bases" / "new"))
                            for v in argv), argv)
        self.assertIn(str(self.project / "templates" / "base.dt"), argv)
        self.log.unlink(missing_ok=True)
        run = self.run_tool("db-create", "-V8Path", self.exe(), "-InfoBasePath", "bases/new",
                            "-AdditionalV8Arguments", "/DumpDBCfgList")
        self.assertEqual(1, run.returncode)
        self.assertEqual([], self.calls())

    @posix_only
    def test_output_and_run_paths(self):
        run = self.run_tool("db-dump-cf", "-V8Path", self.exe(), "-InfoBasePath", "bases/dev",
                            "-OutputFile", "out.cf")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("/DumpCfg", self.calls()[0])
        self.assertEqual(str(self.project / "out.cf"),
                         self.calls()[0][self.calls()[0].index("/DumpCfg") + 1])
        self.log.unlink(missing_ok=True)
        run = self.run_tool("db-run", "-V8Path", self.exe(), "-InfoBasePath", "bases/dev")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assert_connection(self.calls()[0], "bases/dev")

    # --- db-load-git -----------------------------------------------------
    @posix_only
    def test_load_git_refuses_all_extensions_and_detects_renames(self):
        source = self.project / "src"
        (source / "Catalogs").mkdir(parents=True)
        (source / "Catalogs" / "Old.xml").write_text("<x/>", encoding="utf-8")
        (source / "Configuration.xml").write_text("<x/>", encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(source)], check=True)
        subprocess.run(["git", "-C", str(source), "add", "."], check=True)
        subprocess.run(["git", "-C", str(source), "-c", "user.name=t", "-c", "user.email=t@e",
                        "commit", "-qm", "init"], check=True)
        subprocess.run(["git", "-C", str(source), "mv", "Catalogs/Old.xml", "Catalogs/New.xml"],
                       check=True)
        run = self.run_tool("db-load-git", "-V8Path", self.exe(), "-InfoBasePath", "bases/dev",
                            "-ConfigDir", "src", "-AllExtensions")
        self.assertEqual(1, run.returncode)
        self.assertIn("cannot be combined with a partial load", run.stderr)
        run = self.run_tool("db-load-git", "-V8Path", self.exe(), "-InfoBasePath", "bases/dev",
                            "-ConfigDir", "src", "-Source", "Staged", "-DryRun")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("Deletions a partial load will NOT apply", run.stderr)
        self.assertIn("Catalogs/Old.xml", run.stderr)

    def test_load_git_deletion_verdicts(self):
        spec = importlib.util.spec_from_file_location("db_load_git", SCRIPTS / "db-load-git.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        root = self.project / "dump"
        (root / "Catalogs").mkdir(parents=True)
        (root / "Catalogs" / "A.xml").write_text("<x/>", encoding="utf-8")
        owner = root / "Configuration.xml"
        owner.write_text("<Configuration>\n  <ChildObjects>\n    <Catalog>A</Catalog>\n"
                         "  </ChildObjects>\n</Configuration>\n", encoding="utf-8")
        verdicts = module.deletion_verdicts(["Catalogs/A.xml"], ["Configuration.xml"], str(root),
                                            "Hierarchical")
        self.assertEqual(1, len(verdicts))
        self.assertFalse(verdicts[0]["applied"])
        self.assertIn("still lists", verdicts[0]["reason"])
        owner.write_text("<Configuration><ChildObjects/></Configuration>", encoding="utf-8")
        verdicts = module.deletion_verdicts(["Catalogs/A.xml"], ["Configuration.xml"], str(root),
                                            "Hierarchical")
        self.assertTrue(verdicts[0]["applied"])
        part = module.deletion_verdicts(["Catalogs/A/Ext/ObjectModule.bsl"], [], str(root),
                                        "Hierarchical")
        self.assertFalse(part[0]["applied"])
        self.assertIn("part of an object", part[0]["reason"])
        plain = module.deletion_verdicts(["Catalogs/A.xml"], [], str(root), "Plain")
        self.assertFalse(plain[0]["applied"])
        self.assertIn("Plain", plain[0]["reason"])

    # --- shared safety ---------------------------------------------------
    @posix_only
    def test_session_terminate_in_extra_arguments_is_refused(self):
        run = self.run_tool("db-update", "-V8Path", self.exe(), "-InfoBasePath", "bases/dev",
                            "-AdditionalV8Arguments=-SessionTerminate=force")
        self.assertEqual(1, run.returncode)
        self.assertIn("-SessionTerminate", run.stderr)
        self.assertEqual([], self.calls())


if __name__ == "__main__":
    unittest.main(verbosity=2)
