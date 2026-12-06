#!/usr/bin/env python3
"""Focused tests for the shared Python support guard (``_shared/support_guard.py``).

Contract: a ParentConfigurations.bin that exists but cannot be read or parsed is an
*unknown* support state, never "no support". The write path reacts by SUPPORT_GUARD
policy (deny — refuse before the write, warn — explicit warning and continue,
off — deliberately proceed); the read-only status helper reports
"состояние поддержки не определено: <reason>". An empty file or 32 bytes or less is
still the removed-support container; valid locked / editable / off-support states and
a configuration with no bin at all keep their existing behaviour.

Synthetic config trees only: no infobase, no PowerShell host.
Run: python -B tools/tests/support-guard-python-regression.py
"""

from __future__ import annotations

import builtins
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
GUARD_PATH = ROOT / "content/skills/1c-metadata-manage/tools/_shared/support_guard.py"
FORM_EDIT = ROOT / "content/skills/1c-metadata-manage/tools/1c-form-edit/scripts/form-edit.py"
UUID = "11111111-1111-1111-1111-111111111111"

_spec = importlib.util.spec_from_file_location("support_guard_under_test", GUARD_PATH)
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)

FORM_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<Form xmlns="http://v8.1c.ru/8.3/xcf/logform" version="2.17">\n'
    "\t<ChildItems>\n"
    '\t\t<InputField name="Поле" id="1">\n\t\t\t<DataPath>Объект.Number</DataPath>\n\t\t</InputField>\n'
    "\t</ChildItems>\n"
    "</Form>\n"
)


def state_bin(flag: int = 1, g: int = 0, k: int = 1, uuid: str = UUID) -> bytes:
    return f"{{6,{g},{k},{flag},0,{uuid.lower()},}}\n".encode("utf-8")


def snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*")
            if p.is_file() and p.name != "definition.json"}


class SupportGuardPythonTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="support-guard-py-")
        self.tmp = Path(self._tmp.name)
        self._cwd = os.getcwd()

    def tearDown(self) -> None:
        os.chdir(self._cwd)
        self._tmp.cleanup()

    # --- fixtures ----------------------------------------------------------
    def case(self, name: str, mode: str = "deny", bin_data: bytes | None = None,
             with_bin: bool = True):
        root = self.tmp / name
        cfg = root / "src"
        (cfg / "Ext").mkdir(parents=True)
        form = cfg / "Documents" / "D" / "Forms" / "F" / "Ext" / "Form.xml"
        form.parent.mkdir(parents=True)
        form.write_text(FORM_XML, encoding="utf-8")
        (cfg / "Configuration.xml").write_text(
            f'<MetaDataObject><Configuration uuid="{UUID}"/></MetaDataObject>\n', encoding="utf-8")
        (root / ".dev.env").write_text(f"SUPPORT_GUARD={mode}\n", encoding="utf-8")
        bin_path = cfg / "Ext" / "ParentConfigurations.bin"
        if with_bin:
            bin_path.write_bytes(bin_data if bin_data is not None else state_bin())
        os.chdir(root)
        return root, bin_path, form

    def run_guard(self, form: Path, require: str = "editable"):
        err = io.StringIO()
        code = None
        try:
            with contextlib.redirect_stderr(err):
                guard.assert_edit_allowed(str(form), require)
        except SystemExit as exc:
            code = exc.code
        return code, err.getvalue()

    def status(self, form: Path) -> str:
        return guard.get_support_status_for_path(str(form))

    # --- 32 bytes or less is the removed-support container -----------------
    def test_marker_up_to_32_bytes_is_off_support(self) -> None:
        for size in (0, 16, 32):
            with self.subTest(size=size):
                _, _, form = self.case(f"marker-{size}", bin_data=b"\0" * size)
                code, err = self.run_guard(form)
                self.assertIsNone(code, f"{size}-byte bin must allow edits: {err}")
                self.assertEqual("снято с поддержки (правки свободны)", self.status(form))

    # --- unreadable / malformed state: deny / warn / off -------------------
    def test_malformed_bin_deny_refuses_before_the_write(self) -> None:
        _, bin_path, form = self.case("malformed-deny", bin_data=b"not a support state" * 4)
        code, err = self.run_guard(form)
        self.assertEqual(1, code, "deny must refuse on an unknown support state")
        self.assertIn("fail-closed", err)
        self.assertIn("неизвестно", err)
        self.assertIn(str(bin_path), err)
        self.assertIn("заголовок состояния поддержки не найден", err)
        self.assertNotIn("не на поддержке", self.status(form))
        self.assertTrue(self.status(form).startswith("состояние поддержки не определено: "))

    def test_malformed_bin_warn_warns_and_continues(self) -> None:
        _, _, form = self.case("malformed-warn", mode="warn", bin_data=b"garbage" * 8)
        code, err = self.run_guard(form)
        self.assertIsNone(code, "warn must continue")
        self.assertIn("Продолжаю по SUPPORT_GUARD=warn", err)
        self.assertNotIn("fail-closed", err)
        self.assertTrue(self.status(form).startswith("состояние поддержки не определено: "))

    def test_malformed_bin_off_continues_silently(self) -> None:
        _, _, form = self.case("malformed-off", mode="off", bin_data=b"garbage" * 8)
        code, err = self.run_guard(form)
        self.assertIsNone(code, "off is a deliberate opt-out")
        self.assertEqual("", err)

    # --- read errors (root chmod is not reliable, so patch open) -----------
    @staticmethod
    def patch_open_for(blocked: Path):
        real_open = builtins.open

        def fake_open(path, *args, **kwargs):
            if os.path.abspath(str(path)) == os.path.abspath(str(blocked)):
                raise PermissionError(13, "Permission denied", str(path))
            return real_open(path, *args, **kwargs)

        return mock.patch("builtins.open", new=fake_open)

    def test_read_error_deny_refuses_with_reason(self) -> None:
        _, bin_path, form = self.case("read-error-deny", bin_data=state_bin())
        with self.patch_open_for(bin_path):
            code, err = self.run_guard(form)
            status = self.status(form)
        self.assertEqual(1, code, "a read error is an unknown state under deny")
        self.assertIn("файл не читается (PermissionError)", err)
        self.assertIn("fail-closed", err)
        self.assertIn("PermissionError", status)
        self.assertTrue(status.startswith("состояние поддержки не определено: "))

    def test_read_error_warn_continues(self) -> None:
        _, bin_path, form = self.case("read-error-warn", mode="warn", bin_data=state_bin())
        with self.patch_open_for(bin_path):
            code, err = self.run_guard(form)
        self.assertIsNone(code)
        self.assertIn("файл не читается (PermissionError)", err)
        self.assertIn("Продолжаю по SUPPORT_GUARD=warn", err)

    # --- the guard itself failing is also an unknown state -----------------
    def test_guard_failure_follows_the_policy(self) -> None:
        for mode, expect_exit in (("deny", 1), ("warn", None), ("off", None)):
            with self.subTest(mode=mode):
                _, _, form = self.case(f"guard-failure-{mode}", mode=mode)
                with mock.patch.object(guard, "get_root_uuid", side_effect=RuntimeError("boom")):
                    code, err = self.run_guard(form)
                if expect_exit:
                    self.assertEqual(expect_exit, code)
                    self.assertIn("Проверка состояния поддержки не выполнена (RuntimeError)", err)
                    self.assertIn("fail-closed", err)
                else:
                    self.assertIsNone(code)
                    if mode == "warn":
                        self.assertIn("Продолжаю по SUPPORT_GUARD=warn", err)
                    else:
                        self.assertEqual("", err)

    def test_exception_text_is_not_leaked(self) -> None:
        sentinel = "TOKEN_SECRET_SENTINEL"
        _, _, form = self.case("secret-leak")
        out, err = io.StringIO(), io.StringIO()
        code = None
        with mock.patch.object(guard, "get_root_uuid", side_effect=RuntimeError(sentinel)):
            try:
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    guard.assert_edit_allowed(str(form), "editable")
            except SystemExit as exc:
                code = exc.code
            status = self.status(form)
        self.assertEqual(1, code)
        self.assertIn("RuntimeError", err.getvalue(), "the error class must stay for diagnostics")
        self.assertIn("RuntimeError", status)
        for text in (out.getvalue(), err.getvalue(), status):
            self.assertNotIn(sentinel, text, "the exception text must not leak")

    # --- valid states are not blanket-refused ------------------------------
    def test_valid_states_keep_their_behaviour(self) -> None:
        _, _, form = self.case("valid-locked", bin_data=state_bin(flag=0))
        self.assertEqual("на замке — прямая правка сломает обновления; дорабатывай через cfe-* либо включи редактирование объекта",
                         self.status(form))
        code, err = self.run_guard(form)
        self.assertEqual(1, code)
        self.assertIn("на замке", err)
        self.assertIn("support-edit", err)

        _, _, form = self.case("valid-editable", bin_data=state_bin(flag=1))
        self.assertEqual("редактируется с сохранением поддержки", self.status(form))
        self.assertIsNone(self.run_guard(form)[0])

        _, _, form = self.case("valid-off-support", bin_data=state_bin(flag=2))
        self.assertEqual("снято с поддержки (правки свободны)", self.status(form))
        self.assertIsNone(self.run_guard(form)[0])

        _, _, form = self.case("valid-k0", bin_data=state_bin(flag=0, k=0))
        self.assertEqual("снято с поддержки (правки свободны)", self.status(form))
        self.assertIsNone(self.run_guard(form)[0])

    def test_locked_warn_and_off_policies_continue(self) -> None:
        for mode in ("warn", "off"):
            with self.subTest(mode=mode):
                _, _, form = self.case(f"locked-{mode}", mode=mode, bin_data=state_bin(flag=0))
                code, err = self.run_guard(form)
                self.assertIsNone(code)
                if mode == "warn":
                    self.assertIn("ПРЕДУПРЕЖДЕНИЕ", err)
                else:
                    self.assertEqual("", err)

    def test_removed_requirement(self) -> None:
        _, _, form = self.case("removed-refused", bin_data=state_bin(flag=1))
        code, err = self.run_guard(form, require="removed")
        self.assertEqual(1, code)
        self.assertIn("не снят с поддержки", err)

        _, _, form = self.case("removed-allowed", bin_data=state_bin(flag=2))
        self.assertIsNone(self.run_guard(form, require="removed")[0])

    def test_read_only_configuration_deny_refuses(self) -> None:
        _, _, form = self.case("readonly", bin_data=state_bin(g=1))
        self.assertIn("read-only", self.status(form))
        code, err = self.run_guard(form)
        self.assertEqual(1, code)
        self.assertIn("read-only", err)

    def test_configuration_without_bin_is_not_banned(self) -> None:
        _, _, form = self.case("no-bin", with_bin=False)
        self.assertEqual("не на поддержке", self.status(form))
        self.assertIsNone(self.run_guard(form)[0])

    # --- real form-edit on a corrupted bin --------------------------------
    def _form_edit(self, root: Path, form: Path) -> subprocess.CompletedProcess[str]:
        definition = root / "definition.json"
        definition.write_text(json.dumps(
            {"elements": [{"input": "Новое", "path": "Объект.Новое"}]}, ensure_ascii=False),
            encoding="utf-8")
        return subprocess.run(
            [sys.executable, "-B", str(FORM_EDIT), "-FormPath", str(form),
             "-JsonPath", str(definition)],
            cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace")

    def test_form_edit_refuses_a_corrupted_bin_and_writes_nothing(self) -> None:
        root, bin_path, form = self.case("form-edit-corrupt", bin_data=b"broken" * 10)
        before = snapshot(root)
        run = self._form_edit(root, form)
        self.assertNotEqual(0, run.returncode,
                            "form-edit must not write with an unknown support state: %s" % run.stdout[-400:])
        self.assertIn("support-guard", run.stderr)
        self.assertIn("fail-closed", run.stderr)
        self.assertEqual(before, snapshot(root), "a refused run changed the files")
        self.assertNotIn("Новое", form.read_text(encoding="utf-8-sig"))

    def test_form_edit_off_policy_applies_the_edit(self) -> None:
        root, _, form = self.case("form-edit-off", mode="off", bin_data=b"broken" * 10)
        run = self._form_edit(root, form)
        self.assertEqual(0, run.returncode, run.stderr[-600:])
        self.assertIn("Новое", form.read_text(encoding="utf-8-sig"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
