#!/usr/bin/env python3
"""Focused checks for the Python db-cfe-admin port (upstream db-cfe-admin.ps1 v1.11).

Run: python -B tools/tests/db-cfe-admin-python-regression.py

No real infobase operation: every 1cv8 / ibcmd call goes to a temporary Python stub that
records argv, keeps a small extension state (names + properties) and simulates /Out,
/DumpResult and the delete/update postconditions. Real .dev.env routing, path resolution,
masking and every destructive gate are exercised through the real CLI of the port.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "content/skills/1c-metadata-manage/tools/1c-db-ops/scripts/db-cfe-admin.py"

STUB = r'''#!/usr/bin/env python3
import json, os, sys

argv = sys.argv[1:]
name = os.path.basename(sys.argv[0])
state_path = os.environ["DB_STUB_STATE"]
log_path = os.environ["DB_STUB_LOG"]
with open(log_path, "a", encoding="utf-8") as handle:
    handle.write(json.dumps([name] + argv, ensure_ascii=False) + "\n")
with open(state_path, encoding="utf-8") as handle:
    state = json.load(handle)


def arg_after(flag):
    try:
        return argv[argv.index(flag) + 1]
    except (ValueError, IndexError):
        return None


def save():
    with open(state_path, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False)


def write(path, text):
    if path:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)


def write_result(path):
    if path and os.environ.get("DB_STUB_NO_RESULT") != "1":
        write(path, os.environ.get("DB_STUB_%s_RESULT" % step, "0"))


if name.startswith("ibcmd"):
    if "extension" in argv and "list" in argv:
        lines = []
        for ext in state["exts"]:
            for key in ("name", "purpose", "active", "safe-mode",
                        "unsafe-action-protection", "used-in-distributed-infobase",
                        "scope", "version"):
                if key in ext:
                    lines.append("%s : %s" % (key, ext[key]))
            lines.append("")
        sys.stdout.write("\n".join(lines))
        sys.exit(int(os.environ.get("DB_STUB_IBLIST_CODE", "0")))
    if "extension" in argv and "update" in argv:
        step = "UPDATE"
        requested = next((a.split("=", 1)[1] for a in argv if a.startswith("--name=")), "")
        if os.environ.get("DB_STUB_UPDATE_IGNORE") == "1":
            sys.exit(0)
        code = int(os.environ.get("DB_STUB_UPDATE_CODE", "0"))
        if code == 0:
            for ext in state["exts"]:
                if ext["name"].lower() == requested.lower():
                    for token in argv:
                        if token.startswith("--") and "=" in token:
                            key, value = token[2:].split("=", 1)
                            if key in ("safe-mode", "active", "unsafe-action-protection",
                                       "used-in-distributed-infobase", "scope",
                                       "security-profile-name"):
                                ext[key] = value
            save()
        sys.exit(code)
    sys.exit(0)

step = "LIST" if "/DumpDBCfgList" in argv else "OTHER"
if "/DumpDBCfgList" in argv:
    write(arg_after("/Out"), "\n".join(ext["name"] for ext in state["exts"]))
    write_result(arg_after("/DumpResult"))
    sys.exit(int(os.environ.get("DB_STUB_LIST_CODE", "0")))
if "/DeleteCfg" in argv:
    target = arg_after("-Extension") or ""
    if not target:
        open(os.environ["DB_STUB_EMPTY_NAME"], "w").write("empty")
        sys.exit(0)
    state["exts"] = [e for e in state["exts"] if e["name"].lower() != target.lower()]
    save()
    write_result(arg_after("/DumpResult"))
    sys.exit(int(os.environ.get("DB_STUB_DELETE_CODE", "0")))
if "/CheckCanApplyConfigurationExtensions" in argv:
    step = "APPLY"
    write(arg_after("/Out"), os.environ.get("DB_STUB_APPLY_LOG", ""))
    write_result(arg_after("/DumpResult"))
    sys.exit(int(os.environ.get("DB_STUB_APPLY_CODE", "0")))
if "/CheckConfig" in argv:
    step = "CONFIG"
    write(arg_after("/Out"), os.environ.get("DB_STUB_CONFIG_LOG", ""))
    write_result(arg_after("/DumpResult"))
    if os.environ.get("DB_STUB_SIGNAL") == "1":
        os.kill(os.getpid(), 15)
    sys.exit(int(os.environ.get("DB_STUB_CONFIG_CODE", "0")))
sys.exit(0)
'''


def posix_only(test):
    def wrapper(self):
        if os.name == "nt":
            self.skipTest("the platform stub is a Python script with a POSIX shebang")
        return test(self)
    return wrapper


class DbCfeAdminRegression(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="db cfe admin ")
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name).resolve()
        self.base = self.project / "bases" / "dev"
        self.base.mkdir(parents=True)
        (self.base / "1Cv8.1CD").write_bytes(b"fixture")
        self.bin = self.project / "bin"
        self.bin.mkdir()
        self.make_stub("1cv8")
        self.make_stub("ibcmd")
        self.state = self.project / "state.json"
        self.log = self.project / "argv.log"
        self.empty_name = self.project / "empty-name.marker"
        self.write_state([
            {"name": "ExtOne", "purpose": "customization", "active": "yes",
             "safe-mode": "yes", "unsafe-action-protection": "no",
             "used-in-distributed-infobase": "no", "scope": "infobase", "version": "1.0"},
            {"name": "ExtTwo", "purpose": "add-on", "active": "no",
             "safe-mode": "no", "unsafe-action-protection": "yes",
             "used-in-distributed-infobase": "no", "scope": "data-separation",
             "version": "2.0"},
        ])
        (self.project / ".dev.env").write_text(
            "REPOSITORY_PATH=//repo/share\n"
            "REPOSITORY_USER=repoUser\n"
            "REPOSITORY_PASSWORD=repoPass\n",
            encoding="utf-8",
        )
        (self.project / ".v8-project.json").write_text(json.dumps({
            "databases": [{
                "path": "bases/dev",
                "extensions": [{"name": "ExtOne", "repository": {
                    "path": "//ext/repo", "user": "extUser", "password": "extPass"}}],
            }],
        }), encoding="utf-8")
        self.env = dict(os.environ)
        self.env.update({
            "DB_STUB_STATE": str(self.state),
            "DB_STUB_LOG": str(self.log),
            "DB_STUB_EMPTY_NAME": str(self.empty_name),
        })
        for key in list(self.env):
            if key.startswith("DB_STUB_") and key not in (
                    "DB_STUB_STATE", "DB_STUB_LOG", "DB_STUB_EMPTY_NAME"):
                del self.env[key]

    # --- helpers ---------------------------------------------------------
    def make_stub(self, name):
        path = self.bin / name
        path.write_text(STUB, encoding="utf-8", newline="\n")
        path.chmod(0o755)
        return path

    def write_state(self, exts):
        self.state.write_text(json.dumps({"exts": exts}, ensure_ascii=False), encoding="utf-8")

    def read_state(self):
        return json.loads(self.state.read_text(encoding="utf-8"))

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()
                if line.strip()]

    def designer_calls(self):
        return [c for c in self.calls() if c[0] == "1cv8"]

    def ibcmd_calls(self):
        return [c for c in self.calls() if c[0] == "ibcmd"]

    def run_tool(self, *args, env=None):
        run_env = dict(self.env)
        run_env.update(env or {})
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *args],
            cwd=str(self.project),
            env=run_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    def list_args(self):
        return ("-Command", "list", "-V8Path", str(self.bin / "1cv8"),
                "-InfoBasePath", "bases/dev")

    def assert_pair(self, argv, key, value):
        self.assertIn(key, argv)
        self.assertEqual(value, argv[argv.index(key) + 1])

    def assert_designer_contract(self, argv, repo=("//repo/share", "repoUser", "repoPass")):
        self.assertEqual("DESIGNER", argv[1])
        self.assertEqual(str(self.base), argv[argv.index("/F") + 1])
        self.assertIn("/Out", argv)
        self.assertIn("/DumpResult", argv)
        self.assert_pair(argv, "/ConfigurationRepositoryF", repo[0])
        self.assert_pair(argv, "/ConfigurationRepositoryN", repo[1])
        self.assert_pair(argv, "/ConfigurationRepositoryP", repo[2])

    # --- list ------------------------------------------------------------
    @posix_only
    def test_list_names_and_properties(self):
        run = self.run_tool(*self.list_args())
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("[РАСШИРЕНИЯ]", run.stdout)
        self.assertIn("(2)", run.stdout)
        self.assertIn("Адаптация", run.stdout)
        self.assertIn("Дополнение", run.stdout)
        self.assertIn("Информационная база", run.stdout)
        self.assertIn("Область данных", run.stdout)
        self.assertNotIn("repoPass", run.stdout + run.stderr)
        self.assertNotIn("Secret123", run.stdout + run.stderr)
        designer = self.designer_calls()
        self.assertEqual(1, len(designer))
        self.assertIn("/DumpDBCfgList", designer[0])
        self.assertIn("-AllExtensions", designer[0])
        self.assert_designer_contract(designer[0])
        self.assertEqual(1, len(self.ibcmd_calls()))
        self.assertIn("list", self.ibcmd_calls()[0])

    @posix_only
    def test_list_without_ibcmd_shows_em_dash_and_reason(self):
        (self.bin / "ibcmd").unlink()
        run = self.run_tool(*self.list_args())
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("—", run.stdout)
        self.assertIn("свойства недоступны", run.stdout)
        self.assertEqual([], self.ibcmd_calls())

    @posix_only
    def test_list_name_filter_and_empty_base(self):
        run = self.run_tool(*self.list_args(), "-Name", "extone")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("(1)", run.stdout)
        self.assertIn("ExtOne", run.stdout)
        self.assertNotIn("ExtTwo", run.stdout)
        run = self.run_tool(*self.list_args(), "-Name", "Nope")
        self.assertEqual(1, run.returncode)
        self.assertIn("не найдено", run.stdout)
        self.write_state([])
        run = self.run_tool(*self.list_args())
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("(0)", run.stdout)
        self.assertIn("расширений нет", run.stdout)

    @posix_only
    def test_empty_name_never_reaches_the_platform(self):
        for command in ("list", "check", "set-properties", "delete"):
            self.log.unlink(missing_ok=True)
            run = self.run_tool("-Command", command, "-V8Path", str(self.bin / "1cv8"),
                                "-InfoBasePath", "bases/dev", "-Name", "")
            self.assertEqual(1, run.returncode, command)
            self.assertIn("-Name is empty", run.stderr)
            self.assertEqual([], self.calls(), command)
        self.assertFalse(self.empty_name.exists())

    # --- check -----------------------------------------------------------
    @posix_only
    def test_check_default_runs_apply_and_one_config_launch(self):
        run = self.run_tool("-Command", "check", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev", "-Name", "ExtOne",
                            "-UserName", "Admin", "-Password", "Secret123")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("Итог: пройдено 2 из 2", run.stdout)
        calls = self.designer_calls()
        self.assertEqual(2, len(calls))
        apply_call, config_call = calls
        self.assertIn("/CheckCanApplyConfigurationExtensions", apply_call)
        self.assert_pair(apply_call, "-Extension", "ExtOne")
        self.assertIn("/CheckConfig", config_call)
        self.assertIn("-ThinClient", config_call)
        self.assertIn("-Server", config_call)
        for flag in ("-ConfigLogIntegrity", "-IncorrectReferences", "-UnreferenceProcedures",
                     "-HandlersExistence", "-EmptyHandlers"):
            self.assertNotIn(flag, config_call)  # config not requested, modules is
        self.assert_pair(config_call, "-Extension", "ExtOne")
        # An extension of a registered database takes its OWN repository; the .dev.env
        # REPOSITORY_* is the main configuration's only.
        self.assert_designer_contract(config_call,
                                      ("//ext/repo", "extUser", "extPass"))
        self.assertIn("/N***", run.stdout)
        self.assertNotIn("Secret123", run.stdout + run.stderr)

    @posix_only
    def test_check_refusal_is_any_log_line_even_with_exit_0(self):
        run = self.run_tool(*self.list_args()[:1], "check", *self.list_args()[2:],
                            env={"DB_STUB_APPLY_CODE": "0",
                                 "DB_STUB_APPLY_LOG": "Ошибка: расширение не применится"})
        self.assertEqual(1, run.returncode)
        self.assertIn("ОШИБКА", run.stdout)
        self.assertIn("расширение не применится", run.stdout)
        self.assertIn("Итог: провалено 1 из 2", run.stdout)

    @posix_only
    def test_check_config_failure_and_missing_dump_result(self):
        # 101 and 1 are classified as a failed check; the /DumpResult verdict is only read on
        # exit 0 (the .ps1 contract), so there is no note for 101.
        run = self.run_tool("-Command", "check", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev", "-Checks", "config",
                            env={"DB_STUB_CONFIG_CODE": "101"})
        self.assertEqual(1, run.returncode)
        self.assertIn("ОШИБКА", run.stdout)
        self.assertEqual(1, len(self.designer_calls()))
        run = self.run_tool("-Command", "check", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev", "-Checks", "config",
                            env={"DB_STUB_CONFIG_CODE": "7"})
        self.assertEqual(1, run.returncode)
        self.assertIn("СБОЙ", run.stdout)
        self.assertIn("код 7", run.stdout)
        run = self.run_tool("-Command", "check", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev", "-Checks", "modules",
                            env={"DB_STUB_NO_RESULT": "1"})
        self.assertEqual(1, run.returncode)
        self.assertIn("/DumpResult wrote no result", run.stdout)

    @posix_only
    def test_check_posix_signal_is_annotated(self):
        run = self.run_tool("-Command", "check", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev", "-Checks", "config",
                            env={"DB_STUB_SIGNAL": "1"})
        self.assertEqual(1, run.returncode)
        self.assertIn("СБОЙ", run.stdout)
        self.assertIn("SIGTERM", run.stdout)
        self.assertIn("inconsistent state", run.stdout)

    @posix_only
    def test_check_all_extensions_contexts_and_validation(self):
        run = self.run_tool("-Command", "check", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev", "-Checks", "apply,modules",
                            "-Context", "WebClient,server")
        self.assertEqual(0, run.returncode, run.stderr)
        apply_call, config_call = self.designer_calls()
        self.assertNotIn("-Extension", apply_call)
        self.assertIn("-WebClient", config_call)
        self.assertIn("-Server", config_call)
        self.assertIn("-AllExtensions", config_call)
        self.assertIn("(WebClient, Server)", run.stdout)
        self.log.unlink(missing_ok=True)
        run = self.run_tool("-Command", "check", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev", "-Checks", "config",
                            "-Context", "WebClient")
        self.assertEqual(1, run.returncode)
        self.assertIn("add 'modules' to -Checks", run.stderr)
        self.assertEqual([], self.calls())
        run = self.run_tool("-Command", "check", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev", "-Checks", "nope")
        self.assertEqual(1, run.returncode)
        run = self.run_tool("-Command", "check", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev", "-Context", "Nope")
        self.assertEqual(1, run.returncode)
        self.assertIn("unknown context", run.stderr)

    # --- set-properties --------------------------------------------------
    @posix_only
    def test_set_properties_plan_dry_run_force_and_postcondition(self):
        args = ("-Command", "set-properties", "-V8Path", str(self.bin / "1cv8"),
                "-InfoBasePath", "bases/dev", "-Name", "ExtOne", "-SafeMode", "off")
        run = self.run_tool(*args)
        self.assertEqual(2, run.returncode)
        self.assertIn("(план)", run.stdout)
        self.assertIn("безопасный режим", run.stdout)
        self.assertIn("pass -Force", run.stderr)
        self.assertFalse(any("update" in c for c in self.ibcmd_calls()))
        run = self.run_tool(*args, "-DryRun")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("[DRY-RUN] Nothing changed.", run.stdout)
        self.assertFalse(any("update" in c for c in self.ibcmd_calls()))
        # PowerShell hashtables are case-insensitive: a lower-case name must still find ExtOne.
        run = self.run_tool("-Command", "set-properties", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev", "-Name", "extone",
                            "-SafeMode", "off", "-Force")
        self.assertEqual(0, run.returncode, run.stderr)
        update = [c for c in self.ibcmd_calls() if "update" in c]
        self.assertEqual(1, len(update))
        self.assertIn("--name=extone", update[0])  # the caller's spelling, as in the .ps1
        self.assertIn("--safe-mode=no", update[0])
        self.assertEqual("no", self.read_state()["exts"][0]["safe-mode"])
        self.assertIn("Итог: изменено 1", run.stdout)

    @posix_only
    def test_set_properties_stale_value_fails(self):
        run = self.run_tool("-Command", "set-properties", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev", "-Name", "ExtOne",
                            "-SafeMode", "off", "-Force",
                            env={"DB_STUB_UPDATE_IGNORE": "1"})
        self.assertEqual(1, run.returncode)
        self.assertIn("не применено 1", run.stdout)
        self.assertIn("просили 'нет'", run.stdout)

    @posix_only
    def test_set_properties_needs_ibcmd_and_known_extension(self):
        (self.bin / "ibcmd").unlink()
        run = self.run_tool("-Command", "set-properties", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev", "-Name", "ExtOne",
                            "-SafeMode", "off", "-Force")
        self.assertEqual(1, run.returncode)
        self.assertIn("cannot set properties", run.stderr)
        self.make_stub("ibcmd")
        run = self.run_tool("-Command", "set-properties", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev", "-Name", "Missing",
                            "-SafeMode", "off", "-Force")
        self.assertEqual(1, run.returncode)
        self.assertIn("not found", run.stderr)
        run = self.run_tool("-Command", "set-properties", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev", "-Name", "ExtOne")
        self.assertEqual(1, run.returncode)
        self.assertIn("needs at least one property", run.stderr)

    # --- delete ----------------------------------------------------------
    @posix_only
    def test_delete_gate_plan_dry_run_force_and_postcondition(self):
        args = ("-Command", "delete", "-V8Path", str(self.bin / "1cv8"),
                "-InfoBasePath", "bases/dev", "-Name", "extone")
        run = self.run_tool(*args)
        self.assertEqual(2, run.returncode)
        self.assertIn("будет удалено: ExtOne", run.stdout)
        self.assertFalse(any("/DeleteCfg" in c for c in self.designer_calls()))
        run = self.run_tool(*args, "-DryRun")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("[DRY-RUN] Nothing deleted.", run.stdout)
        run = self.run_tool(*args, "-Force")
        self.assertEqual(0, run.returncode, run.stderr)
        deletes = [c for c in self.designer_calls() if "/DeleteCfg" in c]
        self.assertEqual(1, len(deletes))
        self.assert_pair(deletes[0], "-Extension", "ExtOne")
        self.assertEqual(["ExtTwo"], [e["name"] for e in self.read_state()["exts"]])
        self.assertIn("удалено: ExtOne", run.stdout)
        self.assertIn("Итог: удалено 1, осталось 1", run.stdout)
        run = self.run_tool("-Command", "delete", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev", "-All", "-Force")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual([], self.read_state()["exts"])
        self.assertIn("Итог: удалено 1, осталось 0", run.stdout)

    @posix_only
    def test_delete_name_required_and_unknown(self):
        run = self.run_tool("-Command", "delete", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev", "-Force")
        self.assertEqual(1, run.returncode)
        self.assertIn("specify -Name <extension> or -All", run.stderr)
        run = self.run_tool("-Command", "delete", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev", "-Name", "Nope", "-Force")
        self.assertEqual(1, run.returncode)
        self.assertIn("not found", run.stderr)
        self.write_state([])
        run = self.run_tool("-Command", "delete", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev", "-All", "-Force")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("удалять нечего", run.stdout)
        self.assertFalse(self.empty_name.exists())

    # --- shared safety ---------------------------------------------------
    @posix_only
    def test_extra_arguments_validation_and_masking(self):
        run = self.run_tool("-Command", "check", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev",
                            "-AdditionalV8Arguments", "/CheckConfig")
        self.assertEqual(1, run.returncode)
        self.assertIn("batch command", run.stderr)
        self.assertEqual([], self.calls())
        run = self.run_tool("-Command", "check", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev",
                            "-AdditionalIbcmdArguments=--temp=/tmp/x")
        self.assertEqual(1, run.returncode)
        self.assertIn("does not apply to 'check'", run.stderr)
        self.assertEqual([], self.calls())
        run = self.run_tool("-Command", "list", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev", "-Password", "Secret123")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("/P***", run.stdout)
        self.assertNotIn("Secret123", run.stdout + run.stderr)
        self.assertNotIn("repoPass", run.stdout + run.stderr)

    @posix_only
    def test_command_connection_and_path_validation(self):
        run = self.run_tool("-V8Path", str(self.bin / "1cv8"))
        self.assertEqual(1, run.returncode)
        self.assertIn("specify a command", run.stderr)
        run = self.run_tool("-Command", "nope", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev")
        self.assertEqual(1, run.returncode)
        self.assertIn("unknown command", run.stderr)
        run = self.run_tool("-Command", "list", "-V8Path", str(self.bin / "1cv8"))
        self.assertEqual(1, run.returncode)
        self.assertIn("specify -InfoBasePath", run.stderr)
        os.remove(self.base / "1Cv8.1CD")
        run = self.run_tool(*self.list_args())
        self.assertEqual(1, run.returncode)
        self.assertIn("no 1Cv8.1CD", run.stderr)
        self.assertEqual([], self.calls())
        run = self.run_tool("-Command", "check", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev", "-DryRun")
        self.assertEqual(1, run.returncode)
        self.assertIn("-DryRun / -Force apply to delete and set-properties only", run.stderr)
        run = self.run_tool("-Command", "list", "-V8Path", str(self.bin / "1cv8"),
                            "-InfoBasePath", "bases/dev", "-All")
        self.assertEqual(1, run.returncode)
        self.assertIn("-All applies to delete only", run.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
