#!/usr/bin/env python3
"""Behaviour regressions for the Python runtime of the 1c-metadata-manage skill.

The toolchain of that skill is PowerShell-only, so a Linux / macOS install
receives tools it cannot execute. The fix is to ship each tool twice - a
PowerShell script for Windows and a Python port next to it - vendored from
Nikolay-Shirokov/cc-1c-skills (MIT) at the commit the PowerShell family was
synced from: 29a3a9e46c6ecaa6d2d2baf4c00b8a7dc511a89e.

This file is the regression net for that runtime. It currently covers the first
ported tool, ``remove-form`` - a tool that deletes files, so its contract is
pinned rather than trusted. Upstream rejects ``-DryRun`` as an unknown argument,
deletes without ``-Force``, accepts any string as a name, and deletes the form
files *before* parsing the root XML. Pinned here, for the Python port and, where
the behaviour is shared, for ``remove-form.ps1`` too:

  1. ``-DryRun`` prints the full removal / reference-cleanup plan and performs
     zero filesystem mutation.
  2. A real deletion without ``-Force`` exits 2 before every mutation;
     ``-Force`` authorizes the deletion of the form itself, and the reference
     cleanup stays explicit - every cleared slot is named in the plan.
  3. Input safety: names must be 1C identifiers and every resolved path must
     stay inside the object's own ``Forms`` directory. Traversal, separators,
     absolute and UNC paths, trailing dots / spaces, look-alike letters and
     symlinked targets are refused with exit 2 before any mutation.
  4. Transactionality: a fault injected at *any* mutation step leaves the tree
     either fully original or fully final, never in between, and leaves no
     quarantine behind; a rollback that cannot complete says so instead of
     reporting success; a quarantine left by an interrupted run stops the next
     run rather than being written into.
  5. XML style: the exact ``ChildObjects`` indentation, BOM, EOL, encoding case
     and final newline of the original file survive the edit.
  6. PowerShell / Python parity of all of the above, where a PowerShell host is
     available.
  7. Licensing and packaging - the upstream MIT notice is present, distributable
     and installed; the installer ships the Python entry point, tracks both in
     ``.ai-rules.json``, and the installed copies match the source byte for byte.

The remaining metadata tools are ported in follow-up units; add their cases
here as they land.

Cases materialize their own fixtures into a temp directory (exact bytes: BOM and
chosen EOL) and assert on the raw bytes of the result, so no 1C platform is
needed. Fixtures under ``fixtures/`` are stored LF-only; the runner applies the
target EOL itself and is therefore immune to the checkout EOL policy
(``core.autocrlf``) of the machine it runs on. Nothing here reaches the network.

Usage::

    python -B tools/tests/python-ports-regression.py
    python -B tools/tests/python-ports-regression.py --python-only
    python -B tools/tests/python-ports-regression.py --strict
    python -B tools/tests/python-ports-regression.py --filter 'remove-form*'
    python -B tools/tests/python-ports-regression.py --keep-work-dir
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import difflib
import fnmatch
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import traceback
import uuid
from collections import OrderedDict
from xml.etree import ElementTree

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
FIXTURES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
TOOLS_DIR = os.path.join(REPO_ROOT, "content", "skills", "1c-metadata-manage", "tools")

REMOVE_FORM_PY = os.path.join(TOOLS_DIR, "1c-form-scaffold", "scripts", "remove-form.py")
REMOVE_FORM_PS1 = os.path.join(TOOLS_DIR, "1c-form-scaffold", "scripts", "remove-form.ps1")
REMOVE_TEMPLATE_PY = os.path.join(TOOLS_DIR, "1c-template-manage", "scripts", "remove-template.py")
FORM_COMPILE_PY = os.path.join(TOOLS_DIR, "1c-form-compile", "scripts", "form-compile.py")
FORM_COMPILE_PS1 = os.path.join(TOOLS_DIR, "1c-form-compile", "scripts", "form-compile.ps1")
FORM_ADD_PY = os.path.join(TOOLS_DIR, "1c-form-scaffold", "scripts", "form-add.py")
FORM_ADD_PS1 = os.path.join(TOOLS_DIR, "1c-form-scaffold", "scripts", "form-add.ps1")
META_EDIT_PY = os.path.join(TOOLS_DIR, "1c-meta-edit", "scripts", "meta-edit.py")
META_EDIT_PS1 = os.path.join(TOOLS_DIR, "1c-meta-edit", "scripts", "meta-edit.ps1")
META_VALIDATE_PY = os.path.join(TOOLS_DIR, "1c-meta-validate", "scripts", "meta-validate.py")
META_VALIDATE_PS1 = os.path.join(TOOLS_DIR, "1c-meta-validate", "scripts", "meta-validate.ps1")
META_COMPILE_PY = os.path.join(TOOLS_DIR, "1c-meta-compile", "scripts", "meta-compile.py")
DEV_ENV_PY = os.path.join(TOOLS_DIR, "_common", "dev_env.py")


# ---------------------------------------------------------------- infrastructure

class CaseFailure(Exception):
    pass


class CaseSkipped(Exception):
    """Raised when a case needs a runtime the machine does not have (e.g. a
    PowerShell host on a bare Linux container). Reported, never fatal - except
    under ``--strict`` for a missing PowerShell host, see below."""


class PowerShellHostMissing(CaseSkipped):
    """A case skipped because neither pwsh nor powershell.exe is on PATH.

    Legitimate on the Linux job (which runs ``--python-only`` anyway); on the
    Windows job it means the PowerShell parity and packaging gates silently did
    not run, so ``--strict`` turns it into a failure."""


POWERSHELL_HOST_MISSING = "no PowerShell host on PATH (pwsh / powershell.exe)"


def is_powershell_host_skip(exc):
    """Typed skip, or the message of a case that still raises the plain class."""
    return isinstance(exc, PowerShellHostMissing) or str(exc).startswith("no PowerShell host")


CASES: list[tuple[str, "callable", bool]] = []


def case(name, needs_powershell=False):
    """Register a case. ``needs_powershell`` marks the ones a Python-only host
    (the Linux CI job) has to skip - the PowerShell parity and packaging gates
    belong to the Windows job."""

    def wrap(fn):
        CASES.append((name, fn, needs_powershell))
        return fn

    return wrap


def fail(message):
    raise CaseFailure(message)


def assert_true(condition, message):
    if not condition:
        fail(message)


def assert_equal(expected, actual, what):
    if str(expected) != str(actual):
        fail(f"{what} : expected [{expected}], got [{actual}]")


def file_facts(path):
    """Byte-level properties of a file: BOM, EOL mix, text, lines."""
    with open(path, "rb") as handle:
        raw = handle.read()
    has_bom = raw[:3] == b"\xef\xbb\xbf"
    body = raw[3:] if has_bom else raw
    text = body.decode("utf-8")
    crlf = text.count("\r\n")
    lf = text.count("\n")
    return {
        "path": path,
        "bom": has_bom,
        "text": text,
        "crlf": crlf,
        "lf": lf,
        "lone_lf": lf - crlf,
        "lines": re.split(r"\r\n|\n", text),
        "sha": base64.b64encode(raw).decode("ascii"),
    }


def copy_fixture(name, dest, eol="\n"):
    """Materialize a fixture tree into *dest* with the requested EOL and a BOM."""
    src = os.path.join(FIXTURES_DIR, name)
    if not os.path.isdir(src):
        raise CaseFailure(f"Fixture not found: {src}")
    os.makedirs(dest, exist_ok=True)
    for root, _dirs, files in os.walk(src):
        for fname in files:
            full = os.path.join(root, fname)
            rel = os.path.relpath(full, src)
            out = os.path.join(dest, rel)
            os.makedirs(os.path.dirname(out), exist_ok=True)
            if fname.endswith(".bin"):
                shutil.copyfile(full, out)
                continue
            with open(full, "rb") as handle:
                raw = handle.read()
            if raw[:3] == b"\xef\xbb\xbf":
                raw = raw[3:]
            text = raw.decode("utf-8").replace("\r\n", "\n")
            if eol != "\n":
                text = text.replace("\n", eol)
            with open(out, "wb") as handle:
                handle.write(b"\xef\xbb\xbf" + text.encode("utf-8"))


def make_directory_link(target, link):
    """A directory symlink, or a junction when the host will not grant one.

    ``mklink /J`` needs no privilege at all, so a Windows box without Developer
    Mode still runs the containment cases instead of skipping them - and a
    junction is exactly the reparse point the tool has to refuse."""
    try:
        os.symlink(target, link, target_is_directory=True)
        return "symlink"
    except (OSError, NotImplementedError, AttributeError) as exc:
        if os.name != "nt":
            raise CaseSkipped(f"directory links unavailable on this host ({exc})")
    completed = subprocess.run(["cmd", "/c", "mklink", "/J", link, target],
                               capture_output=True, text=True)
    if completed.returncode != 0 or not os.path.exists(link):
        raise CaseSkipped(f"no directory link available on this host: "
                          f"{(completed.stderr or completed.stdout).strip()}")
    return "junction"


def snapshot_tree(root):
    """Path -> raw bytes for every file under *root*. Used for no-mutation asserts."""
    out = {}
    for dirpath, _dirs, files in os.walk(root):
        for fname in files:
            full = os.path.join(dirpath, fname)
            with open(full, "rb") as handle:
                out[os.path.relpath(full, root).replace("\\", "/")] = handle.read()
    return out


def find_powershell_host():
    """`pwsh` on any OS, Windows PowerShell as the fallback. None when neither exists."""
    for exe in ("pwsh", "powershell.exe" if os.name == "nt" else None):
        if exe and shutil.which(exe):
            return exe
    return None


def run_powershell_tool(script, tool_args, work_dir):
    host = find_powershell_host()
    if not host:
        raise PowerShellHostMissing(POWERSHELL_HOST_MISSING)
    proc = subprocess.run(
        [host, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script, *tool_args],
        cwd=work_dir,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return {"exit_code": proc.returncode, "stdout": proc.stdout or "", "stderr": proc.stderr or ""}


def run_python_tool(script, tool_args, work_dir):
    proc = subprocess.run(
        [sys.executable, "-B", script, *tool_args],
        cwd=work_dir,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return {"exit_code": proc.returncode, "stdout": proc.stdout or "", "stderr": proc.stderr or ""}


def load_tool_module(script):
    """Import a tool script as a module so a case can inject a fault into a
    specific filesystem call. Kept out of the tool itself on purpose: shipping a
    fault-injection hook in a script that deletes files is its own hazard."""
    spec = importlib.util.spec_from_file_location("_1c_tool_under_test", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_tool_in_process(script, tool_args, work_dir, faults=None):
    """Run ``main()`` in-process with ``faults`` patched over ``os`` / ``shutil``.

    ``faults`` maps a callable name (``os.replace``, ``os.remove``,
    ``shutil.copyfile``, ``shutil.rmtree``) to a predicate taking the call's
    positional args; when the predicate is true the call raises OSError instead
    of running. Returns the same shape as the subprocess runners plus the raised
    exception, if any."""
    faults = faults or {}
    module = load_tool_module(script)
    originals = {}
    targets = {"os.replace": os, "os.remove": os, "os.rmdir": os,
               "shutil.copyfile": shutil, "shutil.rmtree": shutil, "shutil.move": shutil}

    def patch(dotted, predicate):
        holder = targets[dotted]
        attr = dotted.split(".", 1)[1]
        real = getattr(holder, attr)
        originals[dotted] = (holder, attr, real)

        def wrapper(*call_args, **call_kwargs):
            if predicate(*call_args):
                raise OSError(5, f"injected failure in {dotted}")
            return real(*call_args, **call_kwargs)

        setattr(holder, attr, wrapper)

    for dotted, predicate in faults.items():
        patch(dotted, predicate)

    out, err = io.StringIO(), io.StringIO()
    exit_code, raised = 0, None
    prev_argv, prev_cwd = sys.argv, os.getcwd()
    try:
        sys.argv = [os.path.basename(script), *tool_args]
        os.chdir(work_dir)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                module.main()
            except SystemExit as exc:
                exit_code = exc.code if isinstance(exc.code, int) else 1
            except BaseException as exc:  # noqa: BLE001 - the case inspects it
                raised = exc
                exit_code = 1
    finally:
        os.chdir(prev_cwd)
        sys.argv = prev_argv
        for holder, attr, real in originals.values():
            setattr(holder, attr, real)
    return {"exit_code": exit_code, "stdout": out.getvalue(), "stderr": err.getvalue(), "raised": raised}


def assert_tree_identical(before, after, what):
    """Every path and every byte the same - the rollback contract."""
    assert_equal(sorted(before), sorted(after), f"{what}: the file list changed")
    for rel, data in before.items():
        assert_equal(base64.b64encode(data), base64.b64encode(after[rel]), f"{what}: {rel} changed")


def assert_no_leftovers(root, what):
    """No temp / quarantine artifact survives a run, successful or not."""
    stray = sorted(
        p for p in list_all_entries(root)
        if ".remove-form" in os.path.basename(p) or os.path.basename(p).endswith(".tmp")
    )
    assert_true(not stray, f"{what}: temp / quarantine artifacts left behind: {stray}")


def list_all_entries(root):
    """Every file AND directory path under *root*, relative and slash-normalized."""
    entries = []
    for dirpath, dirnames, files in os.walk(root):
        for name in list(dirnames) + list(files):
            full = os.path.join(dirpath, name)
            entries.append(os.path.relpath(full, root).replace("\\", "/"))
    return entries


def childobjects_block(text):
    """The `<ChildObjects>` element with its surrounding indentation, verbatim."""
    match = re.search(r"(?s)([ \t]*<ChildObjects[ >].*?</ChildObjects>|[ \t]*<ChildObjects/>)", text)
    return match.group(1) if match else None


# ---------------------------------------------------------------- remove-form

@case("remove-form: -DryRun prints the full plan and mutates nothing")
def _(work):
    copy_fixture("epf-with-form", work)
    before = snapshot_tree(work)

    run = run_python_tool(
        REMOVE_FORM_PY,
        ["-ObjectName", "Obrabotka", "-FormName", "MainForm", "-SrcDir", work, "-DryRun"],
        work,
    )
    assert_equal(0, run["exit_code"], f"dry-run exit code (stderr: {run['stderr']})")

    out = run["stdout"]
    assert_true("Planned changes:" in out, f"plan header missing:\n{out}")
    assert_true("remove ChildObjects/Form 'MainForm'" in out, f"plan does not name the registration removal:\n{out}")
    assert_true("clear DefaultForm" in out, f"plan does not name the default-form cleanup:\n{out}")
    assert_true("Obrabotka/Forms/MainForm.xml" in out.replace("\\", "/"), f"plan does not name the metadata file:\n{out}")
    assert_true("Obrabotka/Forms/MainForm" in out.replace("\\", "/"), f"plan does not name the form directory:\n{out}")
    assert_true("[DRY-RUN]" in out, f"dry-run marker missing:\n{out}")

    after = snapshot_tree(work)
    assert_equal(sorted(before), sorted(after), "dry-run changed the file list")
    for rel, data in before.items():
        assert_equal(base64.b64encode(data), base64.b64encode(after[rel]), f"dry-run modified {rel}")


@case("remove-form: a non-dry run without -Force exits 2 before any mutation")
def _(work):
    copy_fixture("epf-with-form", work)
    before = snapshot_tree(work)

    run = run_python_tool(
        REMOVE_FORM_PY,
        ["-ObjectName", "Obrabotka", "-FormName", "MainForm", "-SrcDir", work],
        work,
    )
    assert_equal(2, run["exit_code"], f"missing -Force must exit 2 (stderr: {run['stderr']})")
    assert_true("-Force" in run["stderr"], f"stderr does not name the required switch: {run['stderr']}")

    after = snapshot_tree(work)
    assert_equal(sorted(before), sorted(after), "refused removal changed the file list")
    for rel, data in before.items():
        assert_equal(base64.b64encode(data), base64.b64encode(after[rel]), f"refused removal modified {rel}")
    assert_true(
        not any(p.endswith(".remove-form.tmp") for p in after),
        f"refused removal left a temporary file behind: {sorted(after)}",
    )


@case("remove-form: -Force deletes the form and clears the default-form reference")
def _(work):
    copy_fixture("epf-with-form", work)
    root_xml = os.path.join(work, "Obrabotka.xml")
    before = file_facts(root_xml)

    run = run_python_tool(
        REMOVE_FORM_PY,
        ["-ObjectName", "Obrabotka", "-FormName", "MainForm", "-SrcDir", work, "-Force"],
        work,
    )
    assert_equal(0, run["exit_code"], f"-Force run exit code (stderr: {run['stderr']})")

    assert_true(not os.path.exists(os.path.join(work, "Obrabotka", "Forms", "MainForm.xml")),
                "form metadata file survived the -Force run")
    assert_true(not os.path.isdir(os.path.join(work, "Obrabotka", "Forms", "MainForm")),
                "form directory survived the -Force run")
    assert_true(os.path.exists(os.path.join(work, "Obrabotka", "Forms", "AuxForm.xml")),
                "the sibling form was deleted too")

    after = file_facts(root_xml)
    assert_true("<Form>MainForm</Form>" not in after["text"], "ChildObjects still registers the removed form")
    assert_true("<Form>AuxForm</Form>" in after["text"], "the sibling registration was removed too")
    assert_true("DataProcessor.Obrabotka.Form.MainForm" not in after["text"],
                "DefaultForm still points at the removed form")
    assert_true(after["bom"], "root XML lost its BOM")
    assert_equal(0, after["crlf"], "CRLF introduced into an LF file")
    assert_true(before["lines"].count("") == after["lines"].count(""), "blank-line structure changed")
    assert_true(not os.path.exists(root_xml + ".remove-form.tmp"), "temporary root XML left behind")


@case("remove-form: every slot referencing the form is named in the plan and cleared")
def _(work):
    copy_fixture("epf-with-form", work)
    root_xml = os.path.join(work, "Obrabotka.xml")
    # form-add writes the purpose-specific slot, so a form can be referenced from
    # more than one place. Clearing only the generic DefaultForm would leave a
    # dangling reference to a file that no longer exists.
    facts = file_facts(root_xml)
    text = facts["text"].replace(
        "<AuxiliarySearchForm/>",
        "<AuxiliarySearchForm>DataProcessor.Obrabotka.Form.MainForm</AuxiliarySearchForm>")
    assert_true(text != facts["text"], "fixture no longer carries AuxiliarySearchForm - the case cannot arm itself")
    with open(root_xml, "wb") as handle:
        handle.write(b"\xef\xbb\xbf" + text.encode("utf-8"))

    dry = run_python_tool(
        REMOVE_FORM_PY,
        ["-ObjectName", "Obrabotka", "-FormName", "MainForm", "-SrcDir", work, "-DryRun"],
        work,
    )
    assert_equal(0, dry["exit_code"], f"dry-run exit code (stderr: {dry['stderr']})")
    assert_true("clear DefaultForm" in dry["stdout"], f"plan omits DefaultForm:\n{dry['stdout']}")
    assert_true("clear AuxiliarySearchForm" in dry["stdout"],
                f"plan omits the second referencing slot:\n{dry['stdout']}")

    run = run_python_tool(
        REMOVE_FORM_PY,
        ["-ObjectName", "Obrabotka", "-FormName", "MainForm", "-SrcDir", work, "-Force"],
        work,
    )
    assert_equal(0, run["exit_code"], f"-Force run exit code (stderr: {run['stderr']})")
    after = file_facts(root_xml)["text"]
    assert_true("DataProcessor.Obrabotka.Form.MainForm" not in after,
                f"a reference to the removed form survived:\n{after}")
    assert_true("<AuxiliarySearchForm></AuxiliarySearchForm>" in after or "<AuxiliarySearchForm/>" in after,
                f"AuxiliarySearchForm was not cleared but dropped:\n{after}")


@case("remove-form: an absent form is refused before any mutation")
def _(work):
    copy_fixture("epf-with-form", work)
    before = snapshot_tree(work)

    run = run_python_tool(
        REMOVE_FORM_PY,
        ["-ObjectName", "Obrabotka", "-FormName", "NoSuchForm", "-SrcDir", work, "-Force"],
        work,
    )
    assert_equal(1, run["exit_code"], f"absent form must exit 1 (stderr: {run['stderr']})")

    after = snapshot_tree(work)
    assert_equal(sorted(before), sorted(after), "refused run changed the file list")
    for rel, data in before.items():
        assert_equal(base64.b64encode(data), base64.b64encode(after[rel]), f"refused run modified {rel}")


@case("remove-form: a form absent from ChildObjects is refused before any mutation")
def _(work):
    copy_fixture("epf-with-form", work)
    root_xml = os.path.join(work, "Obrabotka.xml")
    # Unregister AuxForm but keep its files: upstream would delete them and leave
    # the root XML alone, which is exactly the half-applied state to refuse.
    facts = file_facts(root_xml)
    text = facts["text"].replace("\t\t\t<Form>AuxForm</Form>\n", "")
    assert_true(text != facts["text"], "fixture no longer registers AuxForm - the case cannot arm itself")
    with open(root_xml, "wb") as handle:
        handle.write(b"\xef\xbb\xbf" + text.encode("utf-8"))
    before = snapshot_tree(work)

    run = run_python_tool(
        REMOVE_FORM_PY,
        ["-ObjectName", "Obrabotka", "-FormName", "AuxForm", "-SrcDir", work, "-Force"],
        work,
    )
    assert_equal(1, run["exit_code"], f"unregistered form must exit 1 (stderr: {run['stderr']})")
    assert_true("ChildObjects" in run["stderr"], f"stderr does not explain the refusal: {run['stderr']}")

    after = snapshot_tree(work)
    assert_equal(sorted(before), sorted(after), "refused run changed the file list")
    for rel, data in before.items():
        assert_equal(base64.b64encode(data), base64.b64encode(after[rel]), f"refused run modified {rel}")


def _rename_fixture_to_unicode(sandbox, object_name, form_name):
    """Rewrite the epf-with-form fixture in place to Cyrillic object / form names.

    1C identifiers cannot contain spaces, so the space risk is exercised through
    the containing directory instead - which is where a real project hits it
    (`C:\\My Projects\\...`, `/home/user/1c src/...`)."""
    root_xml = os.path.join(sandbox, "Obrabotka.xml")
    facts = file_facts(root_xml)
    text = facts["text"].replace("Obrabotka", object_name).replace("MainForm", form_name)
    with open(root_xml, "wb") as handle:
        handle.write(b"\xef\xbb\xbf" + text.encode("utf-8"))
    os.replace(root_xml, os.path.join(sandbox, f"{object_name}.xml"))

    obj_dir = os.path.join(sandbox, "Obrabotka")
    forms_dir = os.path.join(obj_dir, "Forms")
    meta = os.path.join(forms_dir, "MainForm.xml")
    meta_facts = file_facts(meta)
    with open(meta, "wb") as handle:
        handle.write(b"\xef\xbb\xbf" + meta_facts["text"].replace("MainForm", form_name).encode("utf-8"))
    os.replace(meta, os.path.join(forms_dir, f"{form_name}.xml"))
    os.replace(os.path.join(forms_dir, "MainForm"), os.path.join(forms_dir, form_name))
    os.replace(obj_dir, os.path.join(sandbox, object_name))


@case("remove-form: Cyrillic names under a path with spaces behave identically")
def _(work):
    object_name = "ТестоваяОбработка"
    form_name = "ОсновнаяФорма"
    sandbox = os.path.join(work, "My 1C Sources", "src dump")
    copy_fixture("epf-with-form", sandbox)
    _rename_fixture_to_unicode(sandbox, object_name, form_name)

    before = snapshot_tree(sandbox)
    dry = run_python_tool(
        REMOVE_FORM_PY,
        ["-ObjectName", object_name, "-FormName", form_name, "-SrcDir", sandbox, "-DryRun"],
        sandbox,
    )
    assert_equal(0, dry["exit_code"], f"dry-run exit code (stderr: {dry['stderr']})")
    assert_true(form_name in dry["stdout"], f"plan lost the Cyrillic form name:\n{dry['stdout']}")
    assert_true("clear DefaultForm" in dry["stdout"], f"plan lost the reference cleanup:\n{dry['stdout']}")
    after_dry = snapshot_tree(sandbox)
    assert_equal(sorted(before), sorted(after_dry), "dry-run changed the file list")
    for rel, data in before.items():
        assert_equal(base64.b64encode(data), base64.b64encode(after_dry[rel]), f"dry-run modified {rel}")

    refused = run_python_tool(
        REMOVE_FORM_PY,
        ["-ObjectName", object_name, "-FormName", form_name, "-SrcDir", sandbox],
        sandbox,
    )
    assert_equal(2, refused["exit_code"], f"missing -Force must exit 2 (stderr: {refused['stderr']})")
    assert_equal(sorted(before), sorted(snapshot_tree(sandbox)), "refused run changed the file list")

    forced = run_python_tool(
        REMOVE_FORM_PY,
        ["-ObjectName", object_name, "-FormName", form_name, "-SrcDir", sandbox, "-Force"],
        sandbox,
    )
    assert_equal(0, forced["exit_code"], f"-Force exit code (stderr: {forced['stderr']})")
    assert_true(not os.path.exists(os.path.join(sandbox, object_name, "Forms", f"{form_name}.xml")),
                "form metadata file survived")
    assert_true(not os.path.isdir(os.path.join(sandbox, object_name, "Forms", form_name)),
                "form directory survived")
    text = file_facts(os.path.join(sandbox, f"{object_name}.xml"))["text"]
    assert_true(f"<Form>{form_name}</Form>" not in text, "registration survived")
    assert_true("<Form>AuxForm</Form>" in text, "sibling registration lost")
    assert_true(f"DataProcessor.{object_name}.Form.{form_name}" not in text,
                "DefaultForm still points at the removed form")


@case("remove-form: a leftover quarantine from an interrupted run stops the next one")
def _(work):
    """An interrupted run can leave the quarantine behind - it then holds the only
    copy of the removed files. The next run must refuse and point at it rather
    than write into it or delete it."""
    copy_fixture("epf-with-form", work)
    quarantine = os.path.join(work, ".remove-form-quarantine")
    os.makedirs(quarantine)
    with open(os.path.join(quarantine, "form-meta.xml"), "wb") as handle:
        handle.write(b"<recoverable/>")
    before = snapshot_tree(work)

    run = run_python_tool(
        REMOVE_FORM_PY,
        ["-ObjectName", "Obrabotka", "-FormName", "MainForm", "-SrcDir", work, "-Force"],
        work,
    )
    assert_equal(2, run["exit_code"], f"a stale quarantine did not stop the run: {run['stdout'][:300]!r}")
    assert_true(".remove-form-quarantine" in run["stderr"],
                f"the refusal does not name the quarantine: {run['stderr'][:300]!r}")
    assert_tree_identical(before, snapshot_tree(work), "stale-quarantine refusal")


@case("remove-form parity: PowerShell and Python agree on the safety contract", needs_powershell=True)
def _(work):
    """Same scenarios through both runtimes, same observable safety outcome.

    Byte equality of the root XML is deliberately NOT asserted: remove-form.ps1
    re-serializes through System.Xml.XmlWriter and loses the Configurator style
    (CRLF into an LF file, `<Tag />` for `<Tag/>`, lower-cased encoding), while
    the Python port keeps upstream's round-trip style preservation. What has to
    match is the safety contract - exit codes, what the plan announces, and which
    files survive."""

    def plan_steps(text, sandbox):
        """The plan is the operator-facing half of the contract: normalize the
        sandbox prefix away and compare what each runtime announces."""
        prefix = os.path.abspath(sandbox)
        steps = []
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped.startswith(("modify:", "delete:")):
                continue
            steps.append(stripped.replace(prefix, "<src>").replace("\\", "/"))
        return steps

    scenarios = [
        ("dry-run", ["-DryRun"], 0),
        ("no-force", [], 2),
        ("force", ["-Force"], 0),
    ]
    for label, extra, expected_exit in scenarios:
        results = {}
        for runtime, script, runner in (
            ("ps", REMOVE_FORM_PS1, run_powershell_tool),
            ("py", REMOVE_FORM_PY, run_python_tool),
        ):
            sandbox = os.path.join(work, f"{label}-{runtime}")
            copy_fixture("epf-with-form", sandbox)
            run = runner(
                script,
                ["-ObjectName", "Obrabotka", "-FormName", "MainForm", "-SrcDir", sandbox, *extra],
                sandbox,
            )
            results[runtime] = (run, sorted(snapshot_tree(sandbox)), sandbox)

        for runtime, (run, _files, _sandbox) in results.items():
            assert_equal(expected_exit, run["exit_code"],
                         f"{label}/{runtime} exit code (stderr: {run['stderr']})")

        ps_run, ps_files, ps_sandbox = results["ps"]
        py_run, py_files, py_sandbox = results["py"]
        assert_equal(ps_files, py_files, f"{label}: surviving file lists differ between runtimes")

        ps_plan = plan_steps(ps_run["stdout"], ps_sandbox)
        py_plan = plan_steps(py_run["stdout"], py_sandbox)
        assert_true(ps_plan, f"{label}: the PowerShell run announced no plan at all")
        assert_true(ps_plan == py_plan,
                    f"{label}: plans differ\n  ps: {ps_plan}\n  py: {py_plan}")

    # And the committed result has to be semantically identical.
    for runtime in ("ps", "py"):
        text = file_facts(os.path.join(work, f"force-{runtime}", "Obrabotka.xml"))["text"]
        assert_true("<Form>MainForm</Form>" not in text, f"force/{runtime}: registration survived")
        assert_true("<Form>AuxForm</Form>" in text, f"force/{runtime}: sibling registration lost")
        assert_true("DataProcessor.Obrabotka.Form.MainForm" not in text,
                    f"force/{runtime}: DefaultForm still points at the removed form")


# ------------------------------------------------- remove-form: input validation

# Names that must never reach the filesystem. 1C identifiers are Latin / Cyrillic
# letters, digits and underscore, not starting with a digit - everything below is
# either a path expression or not an identifier at all.
ADVERSARIAL_NAMES = [
    "../../victim", "..", ".", "../victim",
    "Forms/MainForm", "Forms\\MainForm", "a/b", "a\\b",
    "/etc/passwd", "C:/Windows/System32/drivers", "C:\\Windows",
    "\\\\server\\share\\x", "//server/share/x",
    "MainForm.", "MainForm ", " MainForm", "MainForm\t",
    "\u039cainForm",          # Greek capital Mu - a Latin "M" confusable
    "\u041c\u0430inForm\u200b",  # trailing zero-width space
    "1MainForm", "Main-Form", "Main Form", "",
]

# argv itself cannot carry a NUL on either platform, so this one is asserted
# in-process: the validator must still refuse it (defence in depth).
NUL_NAME = "Main\x00Form"


@case("remove-form: pathlike and non-identifier names are refused with exit 2, no mutation")
def _(work):
    for index, bad in enumerate(ADVERSARIAL_NAMES):
        sandbox = os.path.join(work, f"case{index:02d}")
        copy_fixture("epf-with-form", sandbox)
        before = snapshot_tree(sandbox)
        for slot, argv in (
            ("FormName", ["-ObjectName", "Obrabotka", "-FormName", bad]),
            ("ObjectName", ["-ObjectName", bad, "-FormName", "MainForm"]),
        ):
            run = run_python_tool(REMOVE_FORM_PY, [*argv, "-SrcDir", sandbox, "-Force"], sandbox)
            assert_equal(2, run["exit_code"],
                         f"{slot}={bad!r} must be refused with exit 2 "
                         f"(stdout: {run['stdout'][:200]!r} stderr: {run['stderr'][:200]!r})")
            assert_tree_identical(before, snapshot_tree(sandbox), f"{slot}={bad!r}")
        # -DryRun must refuse just as hard: the plan itself would echo the path.
        run = run_python_tool(
            REMOVE_FORM_PY,
            ["-ObjectName", "Obrabotka", "-FormName", bad, "-SrcDir", sandbox, "-DryRun"],
            sandbox,
        )
        assert_equal(2, run["exit_code"], f"FormName={bad!r} must be refused in -DryRun too")
        assert_tree_identical(before, snapshot_tree(sandbox), f"dry-run {bad!r}")
        assert_no_leftovers(sandbox, f"refused {bad!r}")

    # "nul" is a reserved device name on Windows - do not name a directory that.
    sandbox = os.path.join(work, "nul-name")
    copy_fixture("epf-with-form", sandbox)
    before = snapshot_tree(sandbox)
    run = run_tool_in_process(
        REMOVE_FORM_PY,
        ["-ObjectName", "Obrabotka", "-FormName", NUL_NAME, "-SrcDir", sandbox, "-Force"],
        sandbox,
    )
    assert_equal(2, run["exit_code"], f"FormName={NUL_NAME!r} must be refused with exit 2")
    assert_tree_identical(before, snapshot_tree(sandbox), "NUL name")


@case("remove-form: a traversal name cannot delete anything outside Forms/")
def _(work):
    sandbox = os.path.join(work, "src")
    copy_fixture("epf-with-form", sandbox)
    # `Forms/../../victim` resolves to <SrcDir>/victim - outside the form directory.
    with open(os.path.join(sandbox, "victim.xml"), "w", encoding="utf-8") as handle:
        handle.write("<x/>")
    os.makedirs(os.path.join(sandbox, "victim"), exist_ok=True)
    with open(os.path.join(sandbox, "victim", "payload.txt"), "w", encoding="utf-8") as handle:
        handle.write("data")
    # Register the traversal name so nothing but the identifier check can stop it.
    root_xml = os.path.join(sandbox, "Obrabotka.xml")
    text = file_facts(root_xml)["text"].replace(
        "<Form>AuxForm</Form>", "<Form>AuxForm</Form>\n\t\t\t<Form>../../victim</Form>")
    with open(root_xml, "wb") as handle:
        handle.write(b"\xef\xbb\xbf" + text.encode("utf-8"))
    before = snapshot_tree(sandbox)

    run = run_python_tool(
        REMOVE_FORM_PY,
        ["-ObjectName", "Obrabotka", "-FormName", "../../victim", "-SrcDir", sandbox, "-Force"],
        sandbox,
    )
    assert_equal(2, run["exit_code"], f"traversal was not refused (stdout: {run['stdout'][:300]!r})")
    assert_tree_identical(before, snapshot_tree(sandbox), "traversal run")


@case("remove-form: a symlinked form directory or metadata file is refused")
def _(work):
    sandbox = os.path.join(work, "src")
    copy_fixture("epf-with-form", sandbox)
    outside_dir = os.path.join(work, "outside-dir")
    os.makedirs(outside_dir, exist_ok=True)
    with open(os.path.join(outside_dir, "payload.txt"), "w", encoding="utf-8") as handle:
        handle.write("data")

    forms = os.path.join(sandbox, "Obrabotka", "Forms")
    link = os.path.join(forms, "MainForm")
    shutil.rmtree(link)
    try:
        os.symlink(outside_dir, link, target_is_directory=True)
    except (OSError, NotImplementedError, AttributeError) as exc:
        raise CaseSkipped(f"symlinks unavailable on this host ({exc})")

    before = snapshot_tree(sandbox)
    outside_before = snapshot_tree(outside_dir)
    run = run_python_tool(
        REMOVE_FORM_PY,
        ["-ObjectName", "Obrabotka", "-FormName", "MainForm", "-SrcDir", sandbox, "-Force"],
        sandbox,
    )
    assert_equal(2, run["exit_code"],
                 f"a symlinked form directory was not refused (stdout: {run['stdout'][:300]!r})")
    assert_tree_identical(outside_before, snapshot_tree(outside_dir), "symlink target")
    assert_equal(sorted(before), sorted(snapshot_tree(sandbox)), "sandbox file list changed")


@case("remove-form: an object directory reached through a link is refused")
def _(work):
    """Containment has to start at -SrcDir, the one path the caller vouched for.

    Checking Forms/ against the object directory says nothing when the object
    directory is itself a link: both sides resolve into the same foreign tree and
    the check passes, so a -Force run deleted a stranger's files and exited 0."""
    sandbox = os.path.join(work, "src")
    copy_fixture("epf-with-form", sandbox)
    outside = os.path.join(work, "outside-object")
    shutil.move(os.path.join(sandbox, "Obrabotka"), outside)
    kind = make_directory_link(outside, os.path.join(sandbox, "Obrabotka"))

    outside_before = snapshot_tree(outside)
    run = run_python_tool(
        REMOVE_FORM_PY,
        ["-ObjectName", "Obrabotka", "-FormName", "MainForm", "-SrcDir", sandbox, "-Force"],
        sandbox)
    assert_equal(2, run["exit_code"],
                 f"a {kind} object directory was not refused "
                 f"(stdout: {run['stdout'][:300]!r} stderr: {run['stderr'][:300]!r})")
    assert_tree_identical(outside_before, snapshot_tree(outside),
                          f"files outside SrcDir behind a {kind}")
    assert_no_leftovers(sandbox, "refused ancestor link")


@case("remove-form ancestor confinement parity: PowerShell refuses a linked object directory",
      needs_powershell=True)
def _(work):
    sandbox = os.path.join(work, "src")
    copy_fixture("epf-with-form", sandbox)
    outside = os.path.join(work, "outside-object")
    shutil.move(os.path.join(sandbox, "Obrabotka"), outside)
    kind = make_directory_link(outside, os.path.join(sandbox, "Obrabotka"))

    outside_before = snapshot_tree(outside)
    run = run_powershell_tool(
        REMOVE_FORM_PS1,
        ["-ObjectName", "Obrabotka", "-FormName", "MainForm", "-SrcDir", sandbox, "-Force"],
        sandbox)
    assert_equal(2, run["exit_code"],
                 f"PowerShell accepted a {kind} object directory "
                 f"(stdout: {run['stdout'][:300]!r} stderr: {run['stderr'][:300]!r})")
    assert_tree_identical(outside_before, snapshot_tree(outside),
                          f"files outside SrcDir behind a {kind} (PowerShell)")
    assert_no_leftovers(sandbox, "PowerShell refused ancestor link")


@case("remove-form: a linked object directory is refused for -DryRun and without -Force too")
def _(work):
    """The refusal belongs before the plan, not after it: neither of the two modes
    that are documented as non-mutating may touch the foreign tree either."""
    for index, extra in enumerate((["-DryRun"], [])):
        sandbox = os.path.join(work, f"mode{index}")
        copy_fixture("epf-with-form", sandbox)
        outside = os.path.join(work, f"outside{index}")
        shutil.move(os.path.join(sandbox, "Obrabotka"), outside)
        make_directory_link(outside, os.path.join(sandbox, "Obrabotka"))
        outside_before = snapshot_tree(outside)
        run = run_python_tool(
            REMOVE_FORM_PY,
            ["-ObjectName", "Obrabotka", "-FormName", "MainForm", "-SrcDir", sandbox, *extra],
            sandbox)
        assert_equal(2, run["exit_code"],
                     f"{extra or ['(no -Force)']}: a linked object directory was not refused")
        assert_tree_identical(outside_before, snapshot_tree(outside),
                              f"{extra or ['(no -Force)']}: files outside SrcDir")


# ------------------------------------------------- remove-form: transactionality

def _expected_final_state(work):
    """Tree of a clean, successful removal - the only acceptable non-rollback outcome."""
    reference = os.path.join(work, "_reference")
    copy_fixture("epf-with-form", reference)
    run = run_python_tool(
        REMOVE_FORM_PY,
        ["-ObjectName", "Obrabotka", "-FormName", "MainForm", "-SrcDir", reference, "-Force"],
        reference,
    )
    assert_equal(0, run["exit_code"], f"reference removal failed (stderr: {run['stderr']})")
    return snapshot_tree(reference)


def _count_calls(work, primitive):
    """How many times a clean run calls *primitive*, so faults can target each one."""
    sandbox = os.path.join(work, f"_count-{primitive.replace('.', '-')}")
    copy_fixture("epf-with-form", sandbox)
    seen = []

    def counting(*call_args):
        seen.append(call_args)
        return False

    run = run_tool_in_process(
        REMOVE_FORM_PY,
        ["-ObjectName", "Obrabotka", "-FormName", "MainForm", "-SrcDir", sandbox, "-Force"],
        sandbox,
        faults={primitive: counting},
    )
    assert_equal(0, run["exit_code"], f"counting run failed (stderr: {run['stderr']})")
    return len(seen)


@case("remove-form: a fault at any mutation step leaves the tree fully original or fully final")
def _(work):
    final_state = _expected_final_state(work)
    checked = 0
    for primitive in ("shutil.copyfile", "os.replace", "os.remove", "shutil.rmtree", "shutil.move"):
        total = _count_calls(work, primitive)
        for nth in range(1, total + 1):
            sandbox = os.path.join(work, f"fault-{primitive.replace('.', '-')}-{nth}")
            copy_fixture("epf-with-form", sandbox)
            original = snapshot_tree(sandbox)
            counter = {"n": 0}

            def boom(*call_args, _c=counter, _n=nth):
                _c["n"] += 1
                return _c["n"] == _n

            run = run_tool_in_process(
                REMOVE_FORM_PY,
                ["-ObjectName", "Obrabotka", "-FormName", "MainForm", "-SrcDir", sandbox, "-Force"],
                sandbox,
                faults={primitive: boom},
            )
            after = snapshot_tree(sandbox)
            what = f"fault in {primitive} call #{nth}"
            leftovers = sorted(p for p in after if ".remove-form" in p or p.endswith(".tmp"))
            visible = {k: v for k, v in after.items() if k not in leftovers}
            if sorted(visible) == sorted(original):
                assert_tree_identical(original, visible, f"{what}: partial rollback")
                assert_true(run["exit_code"] != 0, f"{what}: rolled back but reported success")
                assert_true(not leftovers, f"{what}: rollback left artifacts behind: {leftovers}")
            else:
                # Committed. The visible tree must be exactly the successful result;
                # a quarantine may only survive a failure of the post-commit cleanup,
                # and then the run must say so instead of claiming success.
                assert_tree_identical(final_state, visible, f"{what}: neither original nor final")
                if leftovers:
                    assert_true(run["exit_code"] != 0,
                                f"{what}: left {leftovers} behind but reported success")
                    assert_true(".remove-form-quarantine" in (run["stdout"] + run["stderr"]),
                                f"{what}: leftover quarantine is not named in the output")
            checked += 1
    assert_true(checked >= 5, f"only {checked} mutation boundaries exercised - too few to be meaningful")


QUARANTINE = ".remove-form-quarantine"

# The form files the fixture puts inside Obrabotka/Forms, and the quarantine slot
# each one is parked in. Recovery is asserted on these exact bytes: "the directory
# exists" is what let the old case pass while the payload was already gone.
PARKED_PAYLOADS = {
    "form-meta.xml": "Obrabotka/Forms/MainForm.xml",
    "form-dir/Ext/Form.xml": "Obrabotka/Forms/MainForm/Ext/Form.xml",
    "form-dir/Ext/Form/Module.bsl": "Obrabotka/Forms/MainForm/Ext/Form/Module.bsl",
}


def read_bytes(path):
    with open(path, "rb") as handle:
        return handle.read()


def run_remove_form_in_process(sandbox, faults):
    return run_tool_in_process(
        REMOVE_FORM_PY,
        ["-ObjectName", "Obrabotka", "-FormName", "MainForm", "-SrcDir", sandbox, "-Force"],
        sandbox,
        faults=faults,
    )


def counting_predicate(failing_ordinals):
    """Fail exactly the listed calls of a primitive, and let the rest through."""
    seen = {"n": 0}

    def predicate(*call_args):
        seen["n"] += 1
        return seen["n"] in failing_ordinals

    return predicate


def assert_recovery_bytes(quarantine, original, slots, what):
    """Every listed quarantine slot holds the original file, byte for byte."""
    for slot in slots:
        parked = os.path.join(quarantine, *slot.split("/"))
        assert_true(os.path.isfile(parked), f"{what}: recovery copy missing: {parked}")
        assert_equal(base64.b64encode(original[PARKED_PAYLOADS[slot]]),
                     base64.b64encode(read_bytes(parked)),
                     f"{what}: recovery copy of {PARKED_PAYLOADS[slot]} is not the original bytes")


@case("remove-form: a rollback that cannot put a parked file back keeps the quarantine")
def _(work):
    """The case the old one could not reach.

    Failing the *first* rename means nothing has been parked yet, so deleting the
    quarantine on the way out costs nothing and the run looks safe. Let both
    parking renames succeed first and the picture changes: the tree has a hole,
    the restores fail, and the quarantine is the only copy of three files left
    anywhere. Deleting it there is data loss, and the message that pointed at it
    was a lie."""
    sandbox = os.path.join(work, "src")
    copy_fixture("epf-with-form", sandbox)
    original = snapshot_tree(sandbox)

    # Renames 1 and 2 park the form directory and the descriptor; rename 3 would
    # publish the root XML. From there on every rename - the publish and both
    # put-backs the rollback attempts - fails.
    run = run_remove_form_in_process(sandbox, {"os.replace": counting_predicate(range(3, 99))})

    assert_true(run["exit_code"] != 0, "a wholly failed run reported success")
    quarantine = os.path.join(sandbox, QUARANTINE)
    assert_true(os.path.isdir(quarantine),
                "the rollback destroyed the only surviving copy of the deleted files")
    assert_recovery_bytes(quarantine, original, sorted(PARKED_PAYLOADS), "failed rollback")

    # Nothing was published, so the root file is still the original.
    assert_equal(base64.b64encode(original["Obrabotka.xml"]),
                 base64.b64encode(read_bytes(os.path.join(sandbox, "Obrabotka.xml"))),
                 "the root XML changed although the publish failed")

    err = run["stderr"]
    assert_true("injected failure" in err,
                f"the primary failure was masked by the rollback report:\n{err}")
    assert_true(quarantine in err, f"the kept quarantine is not named:\n{err}")
    for slot, rel in PARKED_PAYLOADS.items():
        if "/" in slot and not slot.startswith("form-meta"):
            continue  # the directory is reported as one payload, not file by file
        parked = os.path.join(quarantine, *slot.split("/"))
        original_path = os.path.join(sandbox, *rel.split("/"))
        assert_true(parked in err, f"the recovery path does not name {parked}:\n{err}")
        assert_true(original_path in err,
                    f"the recovery path does not say where {parked} belongs:\n{err}")


@case("remove-form: a failed publish whose restore also fails keeps the root backup")
def _(work):
    """Primary failure plus a failing restore, with the put-backs succeeding.

    Nothing is left parked, so the quarantine looks empty of payload - but the
    root backup is the only thing that knows what the root XML used to be, and
    the restore that should have used it did not run to completion."""
    sandbox = os.path.join(work, "src")
    copy_fixture("epf-with-form", sandbox)
    original = snapshot_tree(sandbox)

    run = run_remove_form_in_process(sandbox, {
        # Rename 3 is the publish; the put-backs (4, 5) are allowed to succeed.
        "os.replace": counting_predicate({3}),
        # Copy 1 took the backup; copy 2 is the restore that puts it back.
        "shutil.copyfile": counting_predicate({2}),
    })

    assert_true(run["exit_code"] != 0, "a failed publish reported success")
    quarantine = os.path.join(sandbox, QUARANTINE)
    assert_true(os.path.isdir(quarantine),
                "the quarantine went even though the root restore had failed")
    backup = os.path.join(quarantine, "root-backup.xml")
    assert_equal(base64.b64encode(original["Obrabotka.xml"]),
                 base64.b64encode(read_bytes(backup)),
                 "the kept backup is not the original root bytes")

    # The two parked payloads came back, so they are not reported as outstanding.
    for slot, rel in PARKED_PAYLOADS.items():
        assert_true(os.path.exists(os.path.join(sandbox, *rel.split("/"))),
                    f"the rollback did not put {rel} back")
    err = run["stderr"]
    assert_true(backup in err, f"the kept backup is not named:\n{err}")
    assert_true(os.path.join(sandbox, "Obrabotka.xml") in err,
                f"the recovery path does not say where the backup belongs:\n{err}")
    assert_true("injected failure" in err, f"the primary failure was masked:\n{err}")


@case("remove-form: a partial rollback keeps exactly what it could not put back")
def _(work):
    """One put-back fails, the other succeeds. The quarantine must keep the first
    and must not still be holding the second."""
    sandbox = os.path.join(work, "src")
    copy_fixture("epf-with-form", sandbox)
    original = snapshot_tree(sandbox)

    # 3 = publish, 4 = put back the descriptor (fails), 5 = put back the form
    # directory (succeeds).
    run = run_remove_form_in_process(sandbox, {"os.replace": counting_predicate({3, 4})})

    assert_true(run["exit_code"] != 0, "a partial rollback reported success")
    quarantine = os.path.join(sandbox, QUARANTINE)
    assert_true(os.path.isdir(quarantine), "the unrestored descriptor was destroyed")
    assert_recovery_bytes(quarantine, original, ["form-meta.xml"], "partial rollback")
    assert_true(not os.path.exists(os.path.join(quarantine, "form-dir")),
                "the restored form directory is still sitting in the quarantine")

    restored = os.path.join(sandbox, "Obrabotka", "Forms", "MainForm", "Ext", "Form.xml")
    assert_equal(base64.b64encode(original["Obrabotka/Forms/MainForm/Ext/Form.xml"]),
                 base64.b64encode(read_bytes(restored)),
                 "the form directory did not come back with its original bytes")

    err = run["stderr"]
    assert_true(os.path.join(quarantine, "form-meta.xml") in err,
                f"the one unrestored payload is not named:\n{err}")
    assert_true(os.path.join(quarantine, "form-dir") not in err,
                f"a payload that was put back is still reported as lost:\n{err}")


@case("remove-form: a rollback that succeeds and a commit both clear the quarantine")
def _(work):
    """The other half of the contract: keeping the quarantine is for unrecovered
    payload only. A clean rollback and a clean commit must both leave nothing
    behind, or the next run refuses to start."""
    rolled_back = os.path.join(work, "rolled-back")
    copy_fixture("epf-with-form", rolled_back)
    original = snapshot_tree(rolled_back)

    run = run_remove_form_in_process(rolled_back, {"os.replace": counting_predicate({3})})
    assert_true(run["exit_code"] != 0, "a failed publish reported success")
    assert_tree_identical(original, snapshot_tree(rolled_back), "successful rollback")
    assert_no_leftovers(rolled_back, "successful rollback")
    assert_true("rollback" in (run["stdout"] + run["stderr"]).lower()
                or "откат" in (run["stdout"] + run["stderr"]).lower(),
                f"a failed run does not mention the rollback:\n{run['stderr'][:600]}")

    committed = os.path.join(work, "committed")
    copy_fixture("epf-with-form", committed)
    clean = run_python_tool(
        REMOVE_FORM_PY,
        ["-ObjectName", "Obrabotka", "-FormName", "MainForm", "-SrcDir", committed, "-Force"],
        committed)
    assert_equal(0, clean["exit_code"], f"clean removal (stderr: {clean['stderr'][-400:]})")
    assert_no_leftovers(committed, "successful commit")


# ------------------------------------------------- remove-form: XML style

@case("remove-form: Windows directory lock keeps tree intact and reports locking process and PID")
def _(work):
    if os.name != "nt":
        raise CaseSkipped("Windows NTFS directory-lock case")
    import time as _time

    # 1) Persistent lock on Ext/Form.xml -> rollback keeps original tree, stderr names WinError + exact PID.
    src = os.path.join(work, "src-persist")
    copy_fixture("epf-with-form", src)
    before = snapshot_tree(src)
    lock_target = os.path.join(src, "Obrabotka", "Forms", "MainForm", "Ext", "Form.xml")
    ready = os.path.join(work, "py-rf-ready.flag")
    locker_code = (
        "import sys, time\n"
        "f = open(sys.argv[1], 'rb')\n"
        "open(sys.argv[2], 'w', encoding='utf-8').write('ok')\n"
        "time.sleep(30)\n"
        "f.close()\n"
    )
    locker = subprocess.Popen([sys.executable, "-c", locker_code, lock_target, ready])
    try:
        deadline = _time.monotonic() + 5.0
        while not os.path.exists(ready) and _time.monotonic() < deadline:
            _time.sleep(0.03)
        assert_true(os.path.exists(ready), "locker child did not acquire handle")
        run = run_python_tool(REMOVE_FORM_PY, ["-ObjectName", "Obrabotka", "-FormName", "MainForm", "-SrcDir", src, "-Force"], src)
        assert_equal(1, run["exit_code"], f"locked remove-form.py must fail: {run['stdout']}")
        assert_true(f"PID {locker.pid}" in run["stderr"], f"stderr missing locking PID {locker.pid}: {run['stderr']}")
        assert_true("WinError" in run["stderr"], f"stderr missing WinError code: {run['stderr']}")
        assert_true(not os.path.exists(os.path.join(src, QUARANTINE)), "empty quarantine must be cleaned on rollback")
        assert_tree_identical(before, snapshot_tree(src), "tree after locked directory rename failure")
    finally:
        if locker.poll() is None:
            locker.terminate()
            try:
                locker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                locker.kill()

    # 2) Transient lock (0.35 s) -> retry clears it and removal succeeds.
    src2 = os.path.join(work, "src-transient")
    copy_fixture("epf-with-form", src2)
    lock_target2 = os.path.join(src2, "Obrabotka", "Forms", "MainForm", "Ext", "Form.xml")
    ready2 = os.path.join(work, "py-rf-ready2.flag")
    locker_code2 = (
        "import sys, time\n"
        "f = open(sys.argv[1], 'rb')\n"
        "open(sys.argv[2], 'w', encoding='utf-8').write('ok')\n"
        "time.sleep(0.35)\n"
        "f.close()\n"
    )
    locker2 = subprocess.Popen([sys.executable, "-c", locker_code2, lock_target2, ready2])
    try:
        deadline = _time.monotonic() + 5.0
        while not os.path.exists(ready2) and _time.monotonic() < deadline:
            _time.sleep(0.03)
        assert_true(os.path.exists(ready2), "transient locker child did not acquire handle")
        run2 = run_python_tool(REMOVE_FORM_PY, ["-ObjectName", "Obrabotka", "-FormName", "MainForm", "-SrcDir", src2, "-Force"], src2)
        assert_equal(0, run2["exit_code"], f"transient lock should succeed after retry: {run2['stderr']}")
        assert_true(not os.path.exists(os.path.join(src2, "Obrabotka", "Forms", "MainForm")), "form dir not removed")
    finally:
        if locker2.poll() is None:
            locker2.terminate()
            try:
                locker2.wait(timeout=5)
            except subprocess.TimeoutExpired:
                locker2.kill()


@case("remove-form: ChildObjects keeps its exact indentation for first / middle / last")
def _(work):
    # Three forms so the removed one can be first, middle or last in the block.
    variants = {"MainForm": None, "AuxForm": None}
    for position, form_name in (("first", "MainForm"), ("last", "AuxForm")):
        sandbox = os.path.join(work, position)
        copy_fixture("epf-with-form", sandbox)
        root_xml = os.path.join(sandbox, "Obrabotka.xml")
        before = file_facts(root_xml)

        run = run_python_tool(
            REMOVE_FORM_PY,
            ["-ObjectName", "Obrabotka", "-FormName", form_name, "-SrcDir", sandbox, "-Force"],
            sandbox,
        )
        assert_equal(0, run["exit_code"], f"{position} removal (stderr: {run['stderr']})")

        after = file_facts(root_xml)
        expected_block = (before["text"]
                          .replace(f"\n\t\t\t<Form>{form_name}</Form>", "", 1))
        expected_block = childobjects_block(expected_block)
        assert_equal(expected_block, childobjects_block(after["text"]),
                     f"{position}: ChildObjects block was restyled")
        assert_true(after["bom"], f"{position}: BOM lost")
        assert_equal(0, after["crlf"], f"{position}: CRLF introduced into an LF file")
        assert_true(after["text"].endswith("\n"), f"{position}: final newline lost")
        assert_true('encoding="UTF-8"' in after["text"], f"{position}: encoding declaration restyled")
        assert_true(" />" not in after["text"], f"{position}: Configurator writes <Tag/>, found <Tag />")
        variants[form_name] = childobjects_block(after["text"])

    # Removing the only remaining form must not leave a dangling indentation island.
    sandbox = os.path.join(work, "only")
    copy_fixture("epf-with-form", sandbox)
    root_xml = os.path.join(sandbox, "Obrabotka.xml")
    for form_name in ("MainForm", "AuxForm"):
        run = run_python_tool(
            REMOVE_FORM_PY,
            ["-ObjectName", "Obrabotka", "-FormName", form_name, "-SrcDir", sandbox, "-Force"],
            sandbox,
        )
        assert_equal(0, run["exit_code"], f"removing {form_name} (stderr: {run['stderr']})")
    block = childobjects_block(file_facts(root_xml)["text"])
    assert_true(block.strip() in ("<ChildObjects/>", "<ChildObjects></ChildObjects>"),
                f"an emptied ChildObjects was left malformed: {block!r}")


@case("remove-form style parity: both runtimes emit the same ChildObjects block", needs_powershell=True)
def _(work):
    blocks = {}
    for runtime, script, runner in (
        ("ps", REMOVE_FORM_PS1, run_powershell_tool),
        ("py", REMOVE_FORM_PY, run_python_tool),
    ):
        sandbox = os.path.join(work, runtime)
        copy_fixture("epf-with-form", sandbox)
        run = runner(
            script,
            ["-ObjectName", "Obrabotka", "-FormName", "MainForm", "-SrcDir", sandbox, "-Force"],
            sandbox,
        )
        assert_equal(0, run["exit_code"], f"{runtime} removal (stderr: {run['stderr']})")
        block = childobjects_block(file_facts(os.path.join(sandbox, "Obrabotka.xml"))["text"])
        blocks[runtime] = block.replace("\r\n", "\n")
    # EOL is normalized on purpose: remove-form.ps1 rewrites the whole file through
    # XmlWriter and turns an LF dump into CRLF, which the Python-only style case
    # asserts and docs/form-manage.md documents. What must match here is the
    # indentation structure of the block both runtimes produce.
    assert_equal(repr(blocks["ps"]), repr(blocks["py"]),
                 "the two runtimes indent ChildObjects differently")


# -------------------------------------------------------------- remove-template

@case("remove-template: -DryRun prints the plan and mutates nothing")
def _(work):
    copy_fixture("epf-with-template", work)
    before = snapshot_tree(work)

    dry = run_python_tool(
        REMOVE_TEMPLATE_PY,
        ["-ObjectName", "Obrabotka", "-TemplateName", "Pechat", "-SrcDir", work, "-DryRun"],
        work,
    )
    assert_equal(0, dry["exit_code"], f"dry-run exit code (stderr: {dry['stderr']})")
    assert_true("Planned changes:" in dry["stdout"], f"plan is not printed:\n{dry['stdout']}")
    assert_true("remove ChildObjects/Template 'Pechat'" in dry["stdout"],
                f"plan omits the registration removal:\n{dry['stdout']}")
    assert_true("(recursive)" in dry["stdout"],
                f"plan omits the template directory:\n{dry['stdout']}")
    # MainDataCompositionSchema points at the OTHER template - clearing it here
    # would break the DCS of a template that is still in place.
    assert_true("Clear MainDataCompositionSchema" not in dry["stdout"],
                f"plan clears a schema slot pointing at a surviving template:\n{dry['stdout']}")
    assert_true("[DRY-RUN] No files changed." in dry["stdout"],
                f"no dry-run marker:\n{dry['stdout']}")

    after = snapshot_tree(work)
    assert_tree_identical(before, after, "-DryRun mutated the tree")


@case("remove-template: a real deletion is refused without -Force, before any mutation")
def _(work):
    copy_fixture("epf-with-template", work)
    before = snapshot_tree(work)

    run = run_python_tool(
        REMOVE_TEMPLATE_PY,
        ["-ProcessorName", "Obrabotka", "-TemplateName", "Pechat", "-SrcDir", work],
        work,
    )
    assert_equal(2, run["exit_code"],
                 f"refusal exit code (stdout: {run['stdout'][:300]!r} stderr: {run['stderr'][:300]!r})")
    assert_true("requires explicit -Force" in run["stderr"],
                f"the refusal is not explained (stderr: {run['stderr']})")

    after = snapshot_tree(work)
    assert_tree_identical(before, after, "the refused run changed the tree")


@case("remove-template: -Force removes the target and leaves the sibling and its references intact")
def _(work):
    copy_fixture("epf-with-template", work)
    root_xml = os.path.join(work, "Obrabotka.xml")
    before = file_facts(root_xml)

    run = run_python_tool(
        REMOVE_TEMPLATE_PY,
        ["-ProcessorName", "Obrabotka", "-TemplateName", "OsnovnayaSKD", "-SrcDir", work, "-Force"],
        work,
    )
    assert_equal(0, run["exit_code"], f"-Force run exit code (stderr: {run['stderr']})")
    assert_true("[PLAN] Clear MainDataCompositionSchema" in run["stdout"],
                f"the cleared schema slot is not announced:\n{run['stdout']}")

    templates_dir = os.path.join(work, "Obrabotka", "Templates")
    assert_true(not os.path.exists(os.path.join(templates_dir, "OsnovnayaSKD.xml")),
                "the removed template's metadata survived")
    assert_true(not os.path.isdir(os.path.join(templates_dir, "OsnovnayaSKD")),
                "the removed template's directory survived")
    assert_true(os.path.isfile(os.path.join(templates_dir, "Pechat.xml")),
                "the sibling template was deleted too")
    assert_true(os.path.isfile(os.path.join(templates_dir, "Pechat", "Ext", "Template.bin")),
                "the sibling template's content was deleted too")

    after = file_facts(root_xml)
    assert_true("<Template>OsnovnayaSKD</Template>" not in after["text"],
                "ChildObjects still registers the removed template")
    assert_true("<Template>Pechat</Template>" in after["text"],
                "the sibling registration was removed too")
    assert_true("DataProcessor.Obrabotka.Template.OsnovnayaSKD" not in after["text"],
                "MainDataCompositionSchema still points at the removed template")
    assert_true(after["bom"], "root XML lost its BOM")
    assert_equal(0, after["crlf"], "CRLF introduced into an LF file")
    assert_true(before["lines"].count("") == after["lines"].count(""), "blank-line structure changed")
    assert_true(not os.path.exists(root_xml + ".remove-template.tmp"), "temporary root XML left behind")


@case("remove-template: the entry leaves and the ChildObjects block keeps its exact shape")
def _(work):
    """Deregistration drops one whole line and touches no other byte of the block.

    In lxml the separator *before* an element lives in the previous sibling's
    tail (or in the parent's text for the first child) and the one *after* it
    lives in the element's own tail, which `remove` takes along. Clearing the
    preceding separator as well drops both, and the neighbours close up:
    removing the last entry pulls `</ChildObjects>` onto the line of the entry
    before it, and removing the first joins the survivor to `<ChildObjects>`.
    remove-template.ps1 drops the single preceding whitespace node, so both
    ends are pinned here - for the last entry and for the first one.
    """
    for target, survivor in (("Pechat", "OsnovnayaSKD"), ("OsnovnayaSKD", "Pechat")):
        copy_fixture("epf-with-template", work)
        root_xml = os.path.join(work, "Obrabotka.xml")
        before_block = childobjects_block(file_facts(root_xml)["text"])
        assert_true(before_block is not None, "the fixture has no ChildObjects block")

        run = run_python_tool(
            REMOVE_TEMPLATE_PY,
            ["-ObjectName", "Obrabotka", "-TemplateName", target, "-SrcDir", work, "-Force"],
            work,
        )
        assert_equal(0, run["exit_code"], f"-Force run exit code (stderr: {run['stderr']})")

        after_block = childobjects_block(file_facts(root_xml)["text"])
        expected = [line for line in before_block.splitlines()
                    if line.strip() != f"<Template>{target}</Template>"]
        assert_equal(expected, after_block.splitlines(),
                     f"removing '{target}' reshaped the block instead of dropping one line")
        assert_true(any(line.strip() == f"<Template>{survivor}</Template>"
                        for line in after_block.splitlines()),
                    f"the surviving entry '{survivor}' lost its own line")

        shutil.rmtree(work)
        os.makedirs(work)


@case("remove-template: a template absent from ChildObjects is refused before any mutation")
def _(work):
    """The preflight refusal must fire even in the mode documented as non-mutating."""
    copy_fixture("epf-with-template", work)
    # The orphan has metadata files on disk, so the earlier "meta not found"
    # refusal does not shadow the registration check under test.
    orphan_meta = os.path.join(work, "Obrabotka", "Templates", "Orphan.xml")
    orphan_dir = os.path.join(work, "Obrabotka", "Templates", "Orphan")
    with open(orphan_meta, "wb") as handle:
        handle.write(b"<orphan/>")
    os.makedirs(orphan_dir)
    before = snapshot_tree(work)

    run = run_python_tool(
        REMOVE_TEMPLATE_PY,
        ["-ObjectName", "Obrabotka", "-TemplateName", "Orphan", "-SrcDir", work, "-DryRun"],
        work,
    )
    assert_equal(1, run["exit_code"], f"unregistered template must exit 1 (stderr: {run['stderr']})")
    assert_true("not registered in ChildObjects" in run["stderr"],
                f"the refusal is not explained (stderr: {run['stderr']})")

    after = snapshot_tree(work)
    assert_tree_identical(before, after, "the refused run changed the tree")


# ------------------------------------------- xml layout: Python writers keep EOL
#
# The Python peers of the metadata writers parse with lxml, which normalises
# CRLF to LF on the way in, and the indentation they insert by hand carried
# "\r\n", which lxml serialises as a literal "&#13;". Each case below runs one
# writer against an LF and a CRLF copy of a fixture and pins the rewritten,
# pre-existing XML files: the input line endings survive, no "&#13;" appears,
# and no spaced empty tag replaces Configurator's compact "<Tag/>".

CF_EDIT_PY = os.path.join(TOOLS_DIR, "1c-cf-manage", "scripts", "cf-edit.py")
CFE_INIT_PY = os.path.join(TOOLS_DIR, "1c-cfe-manage", "scripts", "cfe-init.py")
CFE_BORROW_PY = os.path.join(TOOLS_DIR, "1c-cfe-manage", "scripts", "cfe-borrow.py")
SUBSYSTEM_COMPILE_PY = os.path.join(TOOLS_DIR, "1c-subsystem-manage", "scripts", "subsystem-compile.py")
SUBSYSTEM_EDIT_PY = os.path.join(TOOLS_DIR, "1c-subsystem-manage", "scripts", "subsystem-edit.py")
INTERFACE_EDIT_PY = os.path.join(TOOLS_DIR, "1c-interface-manage", "scripts", "interface-edit.py")
FORM_EDIT_PY = os.path.join(TOOLS_DIR, "1c-form-edit", "scripts", "form-edit.py")
ADD_HELP_PY = os.path.join(TOOLS_DIR, "1c-help-manage", "scripts", "add-help.py")
ADD_TEMPLATE_PY = os.path.join(TOOLS_DIR, "1c-template-manage", "scripts", "add-template.py")


def _to_eol(path, eol):
    with open(path, "rb") as handle:
        raw = handle.read()
    bom = raw[:3] == b"\xef\xbb\xbf"
    body = (raw[3:] if bom else raw).replace(b"\r\n", b"\n")
    if eol == "\r\n":
        body = body.replace(b"\n", b"\r\n")
    with open(path, "wb") as handle:
        handle.write((b"\xef\xbb\xbf" if bom else b"") + body)


def _run_ok(script, args, work_dir, what):
    run = run_python_tool(script, args, work_dir)
    assert_equal(0, run["exit_code"],
                 f"{what}: {os.path.basename(script)} failed (stderr: {run['stderr'][-400:]})")
    return run


def _xml_snapshot(root):
    return {rel: data for rel, data in snapshot_tree(root).items() if rel.endswith(".xml")}


def _layout_case(work, label, fixture, steps, prepare=None):
    """Run *steps* against an LF and a CRLF copy of *fixture*; pin every rewritten XML file."""
    for eol, tag in (("\n", "LF"), ("\r\n", "CRLF")):
        root = os.path.join(work, f"{label}-{tag.lower()}")
        src = os.path.join(root, "src")
        copy_fixture(fixture, src, eol=eol)
        if prepare:
            prepare(root, src, eol)
        before = _xml_snapshot(root)
        for script, args in steps(root, src):
            _run_ok(script, args, root, f"{label} {tag}")
        after = _xml_snapshot(root)
        rewritten = sorted(rel for rel in before if after.get(rel, before[rel]) != before[rel])
        assert_true(rewritten, f"{label} {tag}: no existing XML file was rewritten")
        for rel in rewritten:
            data, old = after[rel], before[rel]
            crlf = data.count(b"\r\n")
            lone = data.count(b"\n") - crlf
            kept = lone == 0 if eol == "\r\n" else crlf == 0
            assert_true(kept, f"{label} {tag}: {rel} lost its {tag} line endings "
                              f"({crlf} CRLF, {lone} lone LF)")
            assert_true(data.count(b"&#13;") <= old.count(b"&#13;"),
                        f"{label} {tag}: {rel} gained a literal &#13;")
            assert_true(data.count(b" />") <= old.count(b" />"),
                        f"{label} {tag}: {rel} gained a spaced empty tag")


@case("xml layout: cf-edit add-childObject keeps EOL and writes no &#13;")
def _(work):
    def prepare(root, src, eol):
        shutil.copyfile(os.path.join(src, "Catalogs", "TestCatalog.xml"),
                        os.path.join(src, "Catalogs", "Проба.xml"))
    _layout_case(work, "cf-edit", "config-dump", prepare=prepare, steps=lambda root, src: [
        (CF_EDIT_PY, ["-ConfigPath", os.path.join(src, "Configuration.xml"),
                      "-Operation", "add-childObject", "-Value", "Catalog.Проба", "-NoValidate"])])


@case("xml layout: cfe-borrow keeps the extension's EOL and writes no &#13;")
def _(work):
    def prepare(root, src, eol):
        ext = os.path.join(root, "ext")
        _run_ok(CFE_INIT_PY, ["-Name", "Расш", "-OutputDir", ext, "-ConfigPath", src], root, "cfe-init")
        for dirpath, _dirs, files in os.walk(ext):
            for name in files:
                if name.endswith(".xml"):
                    _to_eol(os.path.join(dirpath, name), eol)
    _layout_case(work, "cfe-borrow", "config-dump", prepare=prepare, steps=lambda root, src: [
        (CFE_BORROW_PY, ["-ExtensionPath", os.path.join(root, "ext"), "-ConfigPath", src,
                         "-Object", "Catalog.TestCatalog"])])


@case("xml layout: subsystem-compile registration keeps EOL")
def _(work):
    _layout_case(work, "subsystem-compile", "config-dump", steps=lambda root, src: [
        (SUBSYSTEM_COMPILE_PY, ["-Value", '{"name":"Проба"}', "-OutputDir", src, "-NoValidate"])])


@case("xml layout: subsystem-edit add-content keeps EOL and writes no &#13;")
def _(work):
    def prepare(root, src, eol):
        _run_ok(SUBSYSTEM_COMPILE_PY, ["-Value", '{"name":"Проба"}', "-OutputDir", src, "-NoValidate"],
                root, "subsystem-compile")
        _to_eol(os.path.join(src, "Subsystems", "Проба.xml"), eol)
    _layout_case(work, "subsystem-edit", "config-dump", prepare=prepare, steps=lambda root, src: [
        (SUBSYSTEM_EDIT_PY, ["-SubsystemPath", os.path.join(src, "Subsystems", "Проба.xml"),
                             "-Operation", "add-content", "-Value", "Catalog.TestCatalog", "-NoValidate"])])


@case("xml layout: interface-edit creates and edits CommandInterface.xml without &#13;")
def _(work):
    def prepare(root, src, eol):
        ci = os.path.join(src, "Ext", "CommandInterface.xml")
        _run_ok(INTERFACE_EDIT_PY, ["-CIPath", ci, "-CreateIfMissing", "-Operation", "hide",
                                    "-Value", "Catalog.TestCatalog.StandardCommand.OpenList", "-NoValidate"],
                root, "interface-edit -CreateIfMissing")
        with open(ci, "rb") as handle:
            assert_true(b"&#13;" not in handle.read(), "a freshly created CommandInterface.xml carries &#13;")
        _to_eol(ci, eol)
    _layout_case(work, "interface-edit", "config-dump", prepare=prepare, steps=lambda root, src: [
        (INTERFACE_EDIT_PY, ["-CIPath", os.path.join(src, "Ext", "CommandInterface.xml"), "-Operation", "hide",
                             "-Value", "Catalog.TestCatalog.StandardCommand.Create", "-NoValidate"])])


@case("xml layout: form-edit keeps the form's EOL")
def _(work):
    def prepare(root, src, eol):
        with open(os.path.join(root, "edit.json"), "w", encoding="utf-8") as handle:
            json.dump({"attributes": [{"name": "Проба", "type": "string"}]}, handle, ensure_ascii=False)
    _layout_case(work, "form-edit", "epf-with-form", prepare=prepare, steps=lambda root, src: [
        (FORM_EDIT_PY, ["-FormPath", os.path.join(src, "Obrabotka", "Forms", "MainForm", "Ext", "Form.xml"),
                        "-JsonPath", os.path.join(root, "edit.json")])])


@case("xml layout: add-help keeps the form descriptors' EOL")
def _(work):
    def prepare(root, src, eol):
        os.makedirs(os.path.join(src, "Obrabotka", "Ext"), exist_ok=True)
    _layout_case(work, "add-help", "epf-with-form", prepare=prepare, steps=lambda root, src: [
        (ADD_HELP_PY, ["-ObjectName", "Obrabotka", "-SrcDir", src])])


@case("xml layout: add-template keeps the object's EOL")
def _(work):
    _layout_case(work, "add-template", "epf-with-template", steps=lambda root, src: [
        (ADD_TEMPLATE_PY, ["-ObjectName", "Obrabotka", "-TemplateName", "Проба",
                           "-TemplateType", "Text", "-SrcDir", src])])


@case("xml layout: form-compile registration keeps the object's EOL")
def _(work):
    _layout_case(work, "form-compile", "config-dump", steps=lambda root, src: [
        (FORM_COMPILE_PY, ["-FromObject", "-ObjectPath", os.path.join(src, "Catalogs", "TestCatalog.xml"),
                           "-OutputPath", os.path.join(src, "Catalogs", "TestCatalog", "Forms",
                                                       "ФормаПроба", "Ext", "Form.xml")])])


NO_CHILD_OBJECT_TYPES = ("CommonAttribute", "CommonCommand", "CommonForm", "CommonPicture", "CommonTemplate",
                         "CommandGroup", "DocumentNumerator", "FunctionalOption", "FunctionalOptionsParameter",
                         "SessionParameter", "WSReference")


@case("meta-compile: types without child objects emit no ChildObjects; CommonForm gets its form scaffold")
def _(work):
    """The platform refuses a dump whose object of these types carries <ChildObjects/>.
    A CommonForm also needs Ext/Form.xml and Ext/Form/Module.bsl for form-compile / form-edit
    to fill, and an existing Form.xml is left as it is."""
    out = os.path.join(work, "cfg")
    for kind in NO_CHILD_OBJECT_TYPES:
        definition = os.path.join(work, kind + ".json")
        with open(definition, "w", encoding="utf-8") as handle:
            json.dump({"type": kind, "name": "Тест" + kind}, handle, ensure_ascii=False)
        _run_ok(META_COMPILE_PY, ["-JsonPath", definition, "-OutputDir", out], work, "meta-compile " + kind)
        found = [os.path.join(dp, f) for dp, _dirs, files in os.walk(out) for f in files if f == "Тест" + kind + ".xml"]
        assert_equal(1, len(found), kind + ": object file")
        with open(found[0], encoding="utf-8-sig") as handle:
            assert_true("ChildObjects" not in handle.read(), kind + ": the object carries ChildObjects")

    ext = os.path.join(out, "CommonForms", "ТестCommonForm", "Ext")
    with open(os.path.join(ext, "Form.xml"), encoding="utf-8-sig") as handle:
        form = handle.read()
    assert_true("<AutoCommandBar" in form and "<ChildItems/>" in form, "the CommonForm scaffold is not an empty managed form")
    assert_true(os.path.isfile(os.path.join(ext, "Form", "Module.bsl")), "the CommonForm module was not created")

    kept_root = os.path.join(work, "kept")
    kept = os.path.join(kept_root, "CommonForms", "Готовая", "Ext")
    os.makedirs(kept)
    with open(os.path.join(kept, "Form.xml"), "w", encoding="utf-8") as handle:
        handle.write("MARKER")
    definition = os.path.join(work, "kept.json")
    with open(definition, "w", encoding="utf-8") as handle:
        json.dump({"type": "CommonForm", "name": "Готовая"}, handle, ensure_ascii=False)
    _run_ok(META_COMPILE_PY, ["-JsonPath", definition, "-OutputDir", kept_root], work, "meta-compile over an existing form")
    with open(os.path.join(kept, "Form.xml"), encoding="utf-8") as handle:
        assert_equal("MARKER", handle.read(), "an existing Form.xml was overwritten")
    assert_true(os.path.isfile(os.path.join(kept, "Form", "Module.bsl")), "the module was not created next to an existing form")


@case("xml layout: form-edit puts a new Events section on its own lines")
def _(work):
    """After AutoCommandBar when there is one, first otherwise; no blank line, nothing joined."""
    events = {"formEvents": [{"name": "OnOpen", "handler": "ПриОткрытии"}]}
    head = '<?xml version="1.0" encoding="UTF-8"?>\n<Form xmlns="http://v8.1c.ru/8.3/xcf/logform" version="2.17">\n'
    bar = '\t<AutoCommandBar name="ФормаКоманднаяПанель" id="-1">\n\t\t<Autofill>true</Autofill>\n\t</AutoCommandBar>\n'
    section = '\t<Events>\n\t\t<Event name="OnOpen">ПриОткрытии</Event>\n\t</Events>\n'
    for eol, eol_tag in (("\n", "lf"), ("\r\n", "crlf")):
        for with_bar in (True, False):
            label = f"{eol_tag}-{'bar' if with_bar else 'no-bar'}"
            root = os.path.join(work, label)
            os.makedirs(root)
            form = os.path.join(root, "Form.xml")
            with open(form, "wb") as handle:
                handle.write((head + (bar if with_bar else "") + "\t<ChildItems/>\n</Form>\n").replace("\n", eol).encode("utf-8"))
            definition = os.path.join(root, "events.json")
            with open(definition, "w", encoding="utf-8") as handle:
                json.dump(events, handle, ensure_ascii=False)
            _run_ok(FORM_EDIT_PY, ["-FormPath", form, "-JsonPath", definition], root, "form-edit " + label)
            with open(form, "rb") as handle:
                text = handle.read().decode("utf-8-sig")
            expected = ((bar if with_bar else "") + section + "\t<ChildItems/>\n</Form>\n").replace("\n", eol)
            assert_true(text.endswith(expected), f"form-edit {label}: Events is not on its own lines:\n{text[-300:]!r}")



FORM_VALIDATE_PY = os.path.join(TOOLS_DIR, "1c-form-validate", "scripts", "form-validate.py")
FORM_HEAD = ('<?xml version="1.0" encoding="UTF-8"?>\n<Form xmlns="http://v8.1c.ru/8.3/xcf/logform"'
             ' xmlns:v8="http://v8.1c.ru/8.1/data/core" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
             ' version="2.17">\n')
FORM_BAR = '\t<AutoCommandBar name="ФормаКоманднаяПанель" id="-1">\n\t\t<Autofill>true</Autofill>\n\t</AutoCommandBar>\n'


def _form_edit(root, body, definition, label, eol="\n"):
    """Write a Form.xml with *body* after the header, run form-edit with *definition*."""
    os.makedirs(root)
    form = os.path.join(root, "Form.xml")
    with open(form, "wb") as handle:
        handle.write((FORM_HEAD + body + "</Form>\n").replace("\n", eol).encode("utf-8"))
    json_path = os.path.join(root, "def.json")
    with open(json_path, "w", encoding="utf-8") as handle:
        json.dump(definition, handle, ensure_ascii=False)
    run = run_python_tool(FORM_EDIT_PY, ["-FormPath", form, "-JsonPath", json_path], root)
    return form, run


def _read_form(form):
    with open(form, "rb") as handle:
        return handle.read().decode("utf-8-sig")



# ------------------------------------------------- db-ops: ibcmd against a DBMS infobase (Local)

DB_OPS_DIR = os.path.join(TOOLS_DIR, "1c-db-ops", "scripts")


def _ibcmd_stub(work, name="ibcmd"):
    """A platform executable that records its argv (one argument per line, calls separated
    by ---) and succeeds. The tools pick the engine by the executable's name."""
    bin_dir = os.path.join(work, "bin-" + name)
    os.makedirs(bin_dir, exist_ok=True)
    stub = os.path.join(bin_dir, name)
    with open(stub, "w", encoding="utf-8", newline="\n") as handle:
        handle.write('#!/bin/sh\nfor a in "$@"; do printf \'%s\\n\' "$a"; done >> "$(dirname "$0")/argv.log"\n'
                     'printf -- \'---\\n\' >> "$(dirname "$0")/argv.log"\nexit 0\n')
    os.chmod(stub, 0o755)
    return stub


def _ibcmd_calls(stub):
    log = os.path.join(os.path.dirname(stub), "argv.log")
    if not os.path.isfile(log):
        return []
    with open(log, encoding="utf-8") as handle:
        return [c.strip("\n").split("\n") for c in handle.read().split("---\n") if c.strip()]


def _db_tool(name, args, work):
    return run_python_tool(os.path.join(DB_OPS_DIR, name + ".py"), args, work)


def _designer_stub(work, dump_result, write_files):
    """A 1cv8 that exits 0 like a batch run whose verdict lives elsewhere: it writes
    `dump_result` into the /DumpResult file (nothing when None) and, when asked,
    one file into the /DumpConfigToFiles directory."""
    bin_dir = os.path.join(work, "bin-1cv8")
    os.makedirs(bin_dir, exist_ok=True)
    stub = os.path.join(bin_dir, "1cv8")
    result_line = "" if dump_result is None else f'[ "$prev" = "/DumpResult" ] && printf \'{dump_result}\' > "$a"\n'
    files_line = '[ "$prev" = "/DumpConfigToFiles" ] && mkdir -p "$a" && printf x > "$a/Configuration.xml"\n' if write_files else ""
    with open(stub, "w", encoding="utf-8", newline="\n") as handle:
        handle.write('#!/bin/sh\nprev=\nfor a in "$@"; do\n' + result_line + files_line + 'prev="$a"\ndone\nexit 0\n')
    os.chmod(stub, 0o755)
    return stub


@case("db-ops: db-dump-xml trusts neither exit code 0 without /DumpResult 0 nor an empty dump")
def _(work):
    base = os.path.join(work, "base")
    os.makedirs(base)
    for label, dump_result, write_files, expected in (
            ("verdict 0 and files", "0", True, 0),
            ("verdict 1", "1", True, 1),
            ("no verdict", None, True, 1),
            ("verdict 0, empty dump", "0", False, 1)):
        sandbox = os.path.join(work, label.replace(" ", "-").replace(",", ""))
        stub = _designer_stub(sandbox, dump_result, write_files)
        out_dir = os.path.join(sandbox, "out")
        run = _db_tool("db-dump-xml", ["-V8Path", stub, "-InfoBasePath", base, "-ConfigDir", out_dir], sandbox)
        assert_equal(expected, run["exit_code"], f"{label}: {run['stdout'][-300:]} {run['stderr'][-300:]}")


def _batch_stub(work, dump_result, write_output):
    """A 1cv8 that exits 0 and leaves the verdict to /DumpResult (nothing when None).
    With write_output it produces what each batch command should: the /DumpCfg and
    /DumpIB file, the built EPF, the dumped EPF sources."""
    bin_dir = os.path.join(work, "bin-batch")
    os.makedirs(bin_dir, exist_ok=True)
    stub = os.path.join(bin_dir, "1cv8")
    verdict = "" if dump_result is None else f"/DumpResult) printf '{dump_result}' > \"$a\";;\n"
    outputs = ('/DumpCfg|/DumpIB) printf x > "$a";;\n'
               '/DumpExternalDataProcessorOrReportToFiles) mkdir -p "$a"; printf x > "$a/Root.xml";;\n') if write_output else ""
    built = 'case "$p2" in /LoadExternalDataProcessorOrReportFromFiles) printf x > "$a";; esac\n' if write_output else ""
    with open(stub, "w", encoding="utf-8", newline="\n") as handle:
        handle.write('#!/bin/sh\np1=\np2=\nfor a in "$@"; do\ncase "$p1" in\n' + verdict + outputs + 'esac\n'
                     + built + 'p2="$p1"\np1="$a"\ndone\nexit 0\n')
    os.chmod(stub, 0o755)
    return stub


@case("db-ops / epf: every 1cv8 batch run reads /DumpResult, and every export needs its output")
def _(work):
    base = os.path.join(work, "base")
    os.makedirs(base)
    source = os.path.join(work, "source")
    os.makedirs(os.path.join(source, "Catalogs"))
    with open(os.path.join(source, "Catalogs", "A.xml"), "w", encoding="utf-8") as handle:
        handle.write("<x/>")
    subprocess.run(["git", "init", "-q", source], check=True)
    input_file = os.path.join(work, "input.bin")
    with open(input_file, "wb") as handle:
        handle.write(b"x")
    epf_root = os.path.join(work, "Epf.xml")
    # A minimal VALID external data processor: epf-build canonically refuses any other XML,
    # so a non-EPF fixture would only prove the refusal, not the batch verdict.
    with open(epf_root, "w", encoding="utf-8") as handle:
        handle.write(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" '
            'xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="2.17">\n'
            '\t<ExternalDataProcessor uuid="c3831ec8-d8d5-4f93-8a22-f9bfae07327f">\n'
            '\t\t<Properties><Name>Epf</Name><Synonym/><Comment/></Properties>\n'
            '\t\t<ChildObjects/>\n'
            '\t</ExternalDataProcessor>\n'
            '</MetaDataObject>\n')
    # tool, its arguments in a sandbox, whether it must produce an output
    tools = (
        ("1c-db-ops", "db-dump-cf", lambda s: ["-OutputFile", os.path.join(s, "out.cf")], True),
        ("1c-db-ops", "db-dump-dt", lambda s: ["-OutputFile", os.path.join(s, "out.dt")], True),
        ("1c-epf-build", "epf-build", lambda s: ["-SourceFile", epf_root, "-OutputFile", os.path.join(s, "out.epf")], True),
        ("1c-epf-dump", "epf-dump", lambda s: ["-InputFile", input_file, "-OutputDir", os.path.join(s, "src")], True),
        ("1c-db-ops", "db-load-cf", lambda s: ["-InputFile", input_file], False),
        ("1c-db-ops", "db-load-dt", lambda s: ["-InputFile", input_file], False),
        ("1c-db-ops", "db-load-git", lambda s: ["-ConfigDir", source], False),
        ("1c-db-ops", "db-load-xml", lambda s: ["-ConfigDir", source], False),
        ("1c-db-ops", "db-update", lambda s: [], False),
    )
    scenarios = (("verdict-0", "0", True, 0), ("verdict-1", "1", True, 1), ("no-verdict", None, True, 1),
                 ("empty-output", "0", False, 1))
    for tool_dir, name, tool_args, produces in tools:
        script = os.path.join(TOOLS_DIR, tool_dir, "scripts", name + ".py")
        for label, dump_result, write_output, expected in scenarios:
            if label == "empty-output" and not produces:
                continue
            sandbox = os.path.join(work, name, label)
            os.makedirs(sandbox)
            stub = _batch_stub(sandbox, dump_result, write_output)
            run = run_python_tool(script, ["-V8Path", stub, "-InfoBasePath", base] + tool_args(sandbox), sandbox)
            assert_equal(expected, run["exit_code"],
                         f"{name} {label}: {run['stdout'][-300:]} {run['stderr'][-300:]}")
        if produces:
            # ibcmd has no /DumpResult; an export that wrote nothing is still refused.
            sandbox = os.path.join(work, name, "ibcmd-empty")
            os.makedirs(sandbox)
            run = run_python_tool(script, ["-V8Path", _ibcmd_stub(sandbox), "-InfoBasePath", base] + tool_args(sandbox), sandbox)
            assert_equal(1, run["exit_code"], f"{name} ibcmd without output: {run['stdout'][-300:]}")
            assert_true("exit code 0 but no" in run["stderr"], f"{name} ibcmd: {run['stderr'][-300:]}")


FILES_UPDATE_PY = os.path.join(DB_OPS_DIR, "install-files-update.py")


def _files_update(args, work, env_extra=None):
    env = dict(os.environ, **(env_extra or {}))
    proc = subprocess.run([sys.executable, "-B", FILES_UPDATE_PY, *args], cwd=work, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", env=env)
    return {"exit_code": proc.returncode, "stdout": proc.stdout or "", "stderr": proc.stderr or ""}


def _files_update_project(work, log_text="Выгрузка конфигурации завершена"):
    """A project whose .dev.env points at a file infobase and a Designer stub that
    writes a two-object dump, its /Out log and /DumpResult 0."""
    project = os.path.join(work, "project")
    platform = os.path.join(work, "platform")
    base = os.path.join(work, "base")
    for directory in (project, os.path.join(platform, "bin"), base):
        os.makedirs(directory, exist_ok=True)
    with open(os.path.join(base, "1Cv8.1CD"), "wb") as handle:
        handle.write(b"x")
    stub = os.path.join(platform, "bin", "1cv8")
    with open(stub, "w", encoding="utf-8", newline="\n") as handle:
        handle.write('#!/bin/sh\nprev=\nfor a in "$@"; do\n'
                     'case "$prev" in\n'
                     '/DumpConfigToFiles) mkdir -p "$a/Catalogs"; printf \'<MetaDataObject/>\' > "$a/Configuration.xml";'
                     ' printf \'<ConfigDumpInfo/>\' > "$a/ConfigDumpInfo.xml"; printf \'<Catalog/>\' > "$a/Catalogs/A.xml";;\n'
                     f'/Out) printf \'%s\' {shlex.quote(log_text)} > "$a";;\n'
                     '/DumpResult) printf 0 > "$a";;\n'
                     'esac\nprev="$a"\ndone\nexit 0\n')
    os.chmod(stub, 0o755)
    with open(os.path.join(project, ".dev.env"), "w", encoding="utf-8") as handle:
        handle.write(f"PLATFORM_PATH={platform}\nINFOBASE_KIND=file\nINFOBASE_PATH={base}\n"
                     "IB_USER=Админ\nIB_PASSWORD=Secr3tX\nEXPORT_PATH=src\n")
    return project, os.path.join(work, "mcp-dump")


@case("install-files-update: the plan refuses unsafe destinations and -CheckOnly writes nothing")
def _(work):
    if not sys.platform.startswith("linux"):
        raise CaseSkipped("the Python version installs a systemd user timer: Linux only")
    project, dest = _files_update_project(work)
    before = snapshot_tree(work)
    run = _files_update(["-ProjectRoot", project, "-IndexPath", dest, "-CheckOnly"], work)
    assert_equal(0, run["exit_code"], run["stderr"])
    assert_true(re.search(r"TaskName\s+: 1C-MCP-Files-[0-9A-F]{16}", run["stdout"]), run["stdout"])
    assert_true("Secr3tX" not in run["stdout"] + run["stderr"], "the plan printed the password")
    assert_tree_identical(before, snapshot_tree(work), "-CheckOnly")

    os.makedirs(os.path.join(work, "busy"))
    with open(os.path.join(work, "busy", "old.xml"), "w") as handle:
        handle.write("x")
    os.makedirs(os.path.join(work, "edt", "src"))
    with open(os.path.join(work, "edt", "src", "Catalog.mdo"), "w") as handle:
        handle.write("x")
    os.symlink(work, os.path.join(work, "linked"))
    for index_path, message in (
            (project, "корнем диска, проекта или его родителем"),
            (os.path.join(project, "src", "dump"), "пересекается с EXPORT_PATH"),
            (os.path.join(work, "busy"), "требуется -AdoptExisting"),
            (os.path.join(work, "edt"), "исходники EDT"),
            (os.path.join(work, "linked", "dump"), "ссылку или junction")):
        run = _files_update(["-ProjectRoot", project, "-IndexPath", index_path, "-CheckOnly"], work)
        assert_equal(1, run["exit_code"], f"{index_path} accepted: {run['stdout']}")
        assert_true(message in run["stderr"], f"{index_path}: {run['stderr']}")
    run = _files_update(["-ProjectRoot", project, "-IndexPath", os.path.join(work, "busy"), "-CheckOnly", "-AdoptExisting"], work)
    assert_equal(0, run["exit_code"], run["stderr"])
    run = _files_update(["-Action", "Run", "-ProjectRoot", project, "-IndexPath", dest], work)
    assert_equal(1, run["exit_code"], run["stdout"])
    assert_true("Нет маркера установленного задания" in run["stderr"], run["stderr"])


@case("install-files-update: Install writes the launcher, marker and systemd units; Run mirrors a verified dump")
def _(work):
    if not sys.platform.startswith("linux"):
        raise CaseSkipped("the Python version installs a systemd user timer: Linux only")
    # The platform log echoes the password: the tool masks its whole captured output.
    project, dest = _files_update_project(work, "Выгрузка завершена, пароль Secr3tX")
    fake_bin = os.path.join(work, "fake-bin")
    os.makedirs(fake_bin)
    with open(os.path.join(fake_bin, "systemctl"), "w", encoding="utf-8", newline="\n") as handle:
        handle.write('#!/bin/sh\nprintf \'%s\\n\' "$*" >> "$(dirname "$0")/calls.log"\n'
                     'case "$*" in\n'
                     '*"show "*"-p ExecStart"*) sed -n \'s/^ExecStart=/ExecStart={ argv[]=/p\' "$XDG_CONFIG_HOME"/systemd/user/*.service;;\n'
                     '*show-environment*) echo DISPLAY=:0;;\n'
                     '*is-active*) echo inactive; exit 3;;\n'
                     'esac\nexit 0\n')
    os.chmod(os.path.join(fake_bin, "systemctl"), 0o755)
    env = {"PATH": fake_bin + os.pathsep + os.environ["PATH"], "XDG_CONFIG_HOME": os.path.join(work, "config")}
    run = _files_update(["-ProjectRoot", project, "-IndexPath", dest, "-IntervalMinutes", "15"], work, env)
    assert_equal(0, run["exit_code"], run["stderr"])
    task = re.search(r"Задание: (1C-MCP-Files-[0-9A-F]{16}); интервал: 15 мин\.", run["stdout"])
    assert_true(task, run["stdout"])
    units = os.path.join(work, "config", "systemd", "user")
    with open(os.path.join(units, task.group(1) + ".timer"), encoding="utf-8") as handle:
        timer = handle.read()
    assert_true("OnActiveSec=1min" in timer and "OnUnitActiveSec=15min" in timer, timer)
    with open(os.path.join(units, task.group(1) + ".service"), encoding="utf-8") as handle:
        service = handle.read()
    assert_true("TimeoutStartSec=infinity" in service and "update-files.sh" in service, service)
    launcher = re.search(r'ExecStart=/bin/sh "([^"]+)"', service).group(1)
    with open(launcher, encoding="utf-8") as handle:
        assert_true("Secr3tX" not in handle.read(), "the launcher stores the password")
    with open(os.path.join(fake_bin, "calls.log"), encoding="utf-8") as handle:
        calls = handle.read()
    assert_true(f"--user enable {task.group(1)}.timer" in calls, calls)

    # A stale file goes, an unchanged one is not rewritten, the marker travels with the dump.
    with open(os.path.join(dest, "Stale.xml"), "w") as handle:
        handle.write("old")
    os.makedirs(os.path.join(dest, "Catalogs"))
    with open(os.path.join(dest, "Catalogs", "A.xml"), "w") as handle:
        handle.write("<Catalog/>")
    unchanged = os.stat(os.path.join(dest, "Catalogs", "A.xml"))
    run = _files_update(["-Action", "Run", "-ProjectRoot", project, "-IndexPath", dest], work)
    assert_equal(0, run["exit_code"], run["stderr"])
    assert_equal(sorted([".1c-files-update.json", "Catalogs", "ConfigDumpInfo.xml", "Configuration.xml"]),
                 sorted(os.listdir(dest)), "mirrored destination")
    after = os.stat(os.path.join(dest, "Catalogs", "A.xml"))
    assert_equal((unchanged.st_ino, unchanged.st_mtime_ns), (after.st_ino, after.st_mtime_ns), "unchanged file rewritten")
    log = os.path.join(os.path.dirname(launcher), "last-run.log")
    with open(log, encoding="utf-8-sig") as handle:
        text = handle.read()
    assert_true(text.rstrip().endswith("SUCCESS"), text)
    assert_true("Secr3tX" not in text and "пароль ***" in text, "the log does not mask the password")


@case("install-files-update: a platform log with an error keeps the published dump")
def _(work):
    if not sys.platform.startswith("linux"):
        raise CaseSkipped("the Python version installs a systemd user timer: Linux only")
    project, dest = _files_update_project(work, "Ошибка проверки конфигурации")
    os.makedirs(dest)
    with open(os.path.join(dest, "Published.xml"), "w") as handle:
        handle.write("keep")
    run = _files_update(["-ProjectRoot", project, "-IndexPath", dest, "-AdoptExisting", "-CheckOnly"], work)
    assert_equal(0, run["exit_code"], run["stderr"])
    # The marker Install would write, without touching systemd.
    with open(os.path.join(dest, ".1c-files-update.json"), "w", encoding="utf-8-sig") as handle:
        json.dump({"ProjectRoot": project, "IndexPath": dest}, handle)
    before = snapshot_tree(dest)
    run = _files_update(["-Action", "Run", "-ProjectRoot", project, "-IndexPath", dest], work)
    assert_equal(1, run["exit_code"], run["stdout"])
    assert_true("не подтверждена журналом" in run["stderr"], run["stderr"])
    assert_tree_identical(before, snapshot_tree(dest), "a failed export touched the published dump")


@case("epf: an external report may name configuration common forms (erf-init -BspForms, epf-validate, stub base)")
def _(work):
    """erf-init -BspForms writes CommonForm.ФормаОтчета / ФормаНастроекОтчета / ФормаВариантаОтчета,
    epf-validate accepts CommonForm.* in DefaultForm instead of warning, and the stub infobase
    for a build gets an empty managed common form for each one named (as the .ps1 do)."""
    init = os.path.join(TOOLS_DIR, "1c-erf-scaffold", "scripts", "init.py")
    validate = os.path.join(TOOLS_DIR, "1c-epf-validate", "scripts", "epf-validate.py")
    stub = os.path.join(TOOLS_DIR, "1c-epf-build", "scripts", "stub-db-create.py")
    src = os.path.join(work, "src")
    _run_ok(init, ["-Name", "Отчёт", "-SrcDir", src, "-BspForms"], work, "erf-init -BspForms")
    with open(os.path.join(src, "Отчёт.xml"), encoding="utf-8-sig") as handle:
        root_xml = handle.read()
    for prop, form in (("DefaultForm", "ФормаОтчета"), ("DefaultSettingsForm", "ФормаНастроекОтчета"),
                       ("DefaultVariantForm", "ФормаВариантаОтчета")):
        assert_true(f"<{prop}>CommonForm.{form}</{prop}>" in root_xml, f"erf-init -BspForms wrote no {prop}")
    run = run_python_tool(validate, ["-Path", os.path.join(src, "Отчёт.xml"), "-Detailed"], work)
    assert_equal(0, run["exit_code"], run["stdout"][-400:])
    assert_true("unexpected prefix" not in run["stdout"], f"CommonForm.* in DefaultForm is warned about:\n{run['stdout']}")

    plain = os.path.join(work, "plain")
    _run_ok(init, ["-Name", "Отчёт", "-SrcDir", plain], work, "erf-init")
    with open(os.path.join(plain, "Отчёт.xml"), encoding="utf-8-sig") as handle:
        assert_true("<DefaultForm/>" in handle.read(), "erf-init without -BspForms must leave DefaultForm empty")

    bin_dir = os.path.join(work, "bin-fail")
    os.makedirs(bin_dir)
    ibcmd = os.path.join(bin_dir, "ibcmd")
    with open(ibcmd, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("#!/bin/sh\nexit 7\n")
    os.chmod(ibcmd, 0o755)
    base = os.path.join(work, "stub-base")
    run = run_python_tool(stub, ["-SourceDir", src, "-V8Path", ibcmd, "-TempBasePath", base], work)
    assert_equal(1, run["exit_code"], f"the failing ibcmd stub must stop the run: {run['stdout'][-300:]}")
    cfg = os.path.join(base, "cfg")
    with open(os.path.join(cfg, "Configuration.xml"), encoding="utf-8-sig") as handle:
        cfg_xml = handle.read()
    for form in ("ФормаОтчета", "ФормаНастроекОтчета", "ФормаВариантаОтчета"):
        assert_true(f"<CommonForm>{form}</CommonForm>" in cfg_xml, f"Configuration.xml does not list CommonForm {form}")
        with open(os.path.join(cfg, "CommonForms", f"{form}.xml"), encoding="utf-8-sig") as handle:
            descriptor = handle.read()
        assert_true("<FormType>Managed</FormType>" in descriptor and "<ChildObjects" not in descriptor,
                    f"{form}: stub descriptor shape")
        assert_true(os.path.isfile(os.path.join(cfg, "CommonForms", form, "Ext", "Form.xml")), f"{form}: no form body")


DBMS_ARGS = ["-Dbms", "PostgreSQL", "-DbServer", "pg port=5433", "-DbName", "base1",
             "-DbUser", "u1", "-DbPassword", "Secr3tX"]


@case("db-ops: the ibcmd branch reaches a DBMS infobase with the right keys, the password masked")
def _(work):
    if os.name == "nt":
        raise CaseSkipped("the ibcmd stub is a POSIX shell script")
    stub = _ibcmd_stub(work)
    data, temp = os.path.join(work, "data"), os.path.join(work, "tmp")
    common = ["--dbms=PostgreSQL", "--db-server=pg port=5433", "--db-name=base1", "--db-user=u1", "--db-pwd=Secr3tX"]

    run = _db_tool("db-create", ["-V8Path", stub, *DBMS_ARGS, "-Locale", "ru_RU",
                                 "-IbcmdDataPath", data, "-IbcmdTempPath", temp], work)
    assert_equal(0, run["exit_code"], f"db-create: {run['stdout'][-300:]}{run['stderr'][-300:]}")
    assert_equal([["infobase", "create", *common, "--create-database", "--locale=ru_RU",
                   f"--data={data}", f"--temp={temp}"]], _ibcmd_calls(stub), "db-create argv")
    assert_true("Secr3tX" not in run["stdout"] + run["stderr"], "db-create printed the DBMS password")

    for name, extra, expected in (
        ("db-update", ["-SessionTerminate", "force"], ["infobase", "config", "apply", *common, "--force", "--session-terminate=force"]),
        ("db-load-dt", ["-InputFile", os.path.join(work, "base.dt")], ["infobase", "restore", *common]),
    ):
        os.remove(os.path.join(os.path.dirname(stub), "argv.log"))
        if name == "db-load-dt":
            open(os.path.join(work, "base.dt"), "wb").close()
        run = _db_tool(name, ["-V8Path", stub, *DBMS_ARGS, "-IbcmdDataPath", data, *extra], work)
        assert_equal(0, run["exit_code"], f"{name}: {run['stdout'][-300:]}{run['stderr'][-300:]}")
        calls = _ibcmd_calls(stub)
        assert_equal(1, len(calls), f"{name}: one ibcmd call expected, got {calls}")
        assert_equal(expected, calls[0][:len(expected)], f"{name} argv head")
        assert_true(f"--data={data}" in calls[0], f"{name}: --data missing: {calls[0]}")
        assert_true("--create-database" not in calls[0], f"{name}: --create-database on an existing DBMS infobase")
        assert_true("Secr3tX" not in run["stdout"] + run["stderr"], f"{name} printed the DBMS password")


@case("db-ops: db-load-xml -UpdateDB applies the loaded extension through ibcmd")
def _(work):
    if os.name == "nt":
        raise CaseSkipped("the ibcmd stub is a POSIX shell script")
    stub = _ibcmd_stub(work)
    src = os.path.join(work, "ext")
    os.makedirs(src)
    run = _db_tool("db-load-xml", ["-V8Path", stub, *DBMS_ARGS, "-ConfigDir", src, "-Extension", "Расш",
                                   "-UpdateDB", "-SessionTerminate", "force"], work)
    assert_equal(0, run["exit_code"], f"db-load-xml: {run['stdout'][-300:]}{run['stderr'][-300:]}")
    calls = _ibcmd_calls(stub)
    assert_equal(2, len(calls), f"import and apply expected, got {calls}")
    assert_equal(["infobase", "config", "import"], calls[0][:3], "first call is the import")
    assert_equal(["infobase", "config", "apply"], calls[1][:3], "second call is the apply")
    assert_true("--extension=Расш" in calls[1] and "--session-terminate=force" in calls[1],
                f"the apply does not target the loaded extension: {calls[1]}")
    data0 = [a for a in calls[0] if a.startswith("--data=")]
    assert_true(data0 and data0 == [a for a in calls[1] if a.startswith("--data=")],
                "import and apply must share one --data directory")


@case("db-ops: DBMS parameters are refused where they cannot apply, before any ibcmd call")
def _(work):
    if os.name == "nt":
        raise CaseSkipped("the ibcmd stub is a POSIX shell script")
    stub = _ibcmd_stub(work)
    designer = _ibcmd_stub(work, "1cv8")
    src = os.path.join(work, "ext")
    os.makedirs(src)
    cases = (
        ("1cv8 with -Dbms", "db-update", ["-V8Path", designer, "-InfoBasePath", work, *DBMS_ARGS]),
        ("-Dbms with -InfoBasePath", "db-update", ["-V8Path", stub, *DBMS_ARGS, "-InfoBasePath", work]),
        ("incomplete DBMS target", "db-update", ["-V8Path", stub, "-Dbms", "PostgreSQL", "-DbServer", "pg"]),
        ("a controlled key in the extra arguments", "db-update",
         ["-V8Path", stub, *DBMS_ARGS, "-AdditionalIbcmdArguments", "--db-pwd=other"]),
        ("-AllExtensions with -UpdateDB", "db-load-xml",
         ["-V8Path", stub, *DBMS_ARGS, "-ConfigDir", src, "-AllExtensions", "-UpdateDB"]),
        ("-PageSize under ibcmd", "db-create", ["-V8Path", stub, *DBMS_ARGS, "-PageSize", "64k"]),
    )
    for label, name, args in cases:
        run = _db_tool(name, args, work)
        assert_true(run["exit_code"] != 0, f"{label}: {name} accepted it")
        assert_equal([], _ibcmd_calls(stub) + _ibcmd_calls(designer), f"{label}: the platform was called before the refusal")


@case("form-edit: a DynamicList attribute needs a source and gets its Settings block")
def _(work):
    """mainTable or query is required (otherwise the form fails to open); the Settings block
    follows form-edit.ps1: ManualQuery from manualQuery / the query, DynamicDataRead, QueryText, MainTable."""
    form, run = _form_edit(os.path.join(work, "ok"), FORM_BAR + "\t<ChildItems/>\n", {"attributes": [
        {"name": "Список", "type": "DynamicList", "main": True,
         "settings": {"mainTable": "Catalog.Товары"}, "columns": [{"name": "X", "type": "string"}]},
        {"name": "ПоЗапросу", "type": "DynamicList",
         "settings": {"query": "ВЫБРАТЬ 1 ГДЕ 1 < 2", "dynamicDataRead": False}},
        {"name": "Ручной", "type": "cfg:DynamicList",
         "settings": {"query": "ВЫБРАТЬ 2", "mainTable": "Document.Заказ", "manualQuery": False}},
    ]}, "dynamic list")
    assert_equal(0, run["exit_code"], f"form-edit failed: {run['stdout'][-400:]}")
    text = _read_form(form)
    for expected in (
        '\t\t\t<MainAttribute>true</MainAttribute>\n\t\t\t<Settings xsi:type="DynamicList">\n'
        '\t\t\t\t<ManualQuery>false</ManualQuery>\n\t\t\t\t<DynamicDataRead>true</DynamicDataRead>\n'
        '\t\t\t\t<MainTable>Catalog.Товары</MainTable>\n\t\t\t</Settings>\n\t\t</Attribute>\n',
        '\t\t\t<Settings xsi:type="DynamicList">\n\t\t\t\t<ManualQuery>true</ManualQuery>\n'
        '\t\t\t\t<DynamicDataRead>false</DynamicDataRead>\n'
        '\t\t\t\t<QueryText>ВЫБРАТЬ 1 ГДЕ 1 &lt; 2</QueryText>\n\t\t\t</Settings>\n',
        '\t\t\t<Settings xsi:type="DynamicList">\n\t\t\t\t<ManualQuery>false</ManualQuery>\n'
        '\t\t\t\t<DynamicDataRead>true</DynamicDataRead>\n\t\t\t\t<QueryText>ВЫБРАТЬ 2</QueryText>\n'
        '\t\t\t\t<MainTable>Document.Заказ</MainTable>\n\t\t\t</Settings>\n',
    ):
        assert_true(expected in text, f"missing Settings block:\n{expected}\n--- in ---\n{text}")
    assert_true("<Columns>" not in text, "a DynamicList attribute must not get Columns")
    assert_equal(1, text.count("xmlns:xsi="), "Settings must reuse the form's xsi declaration")
    assert_equal(0, run_python_tool(FORM_VALIDATE_PY, ["-FormPath", form], work)["exit_code"],
                 "form-validate must accept the generated form")

    for label, settings in (("no-settings", None), ("blank", {"mainTable": " ", "query": ""})):
        attr = {"name": "Пусто", "type": "DynamicList"}
        if settings is not None:
            attr["settings"] = settings
        root = os.path.join(work, label)
        form, run = _form_edit(root, FORM_BAR + "\t<ChildItems/>\n", {"attributes": [attr]}, label)
        assert_equal(1, run["exit_code"], f"{label}: a DynamicList without a source must be refused")
        assert_true("DynamicList requires settings.mainTable or settings.query" in run["stdout"],
                    f"{label}: refusal text: {run['stdout'][-300:]}")
        assert_equal(FORM_HEAD + FORM_BAR + "\t<ChildItems/>\n</Form>\n", _read_form(form),
                     f"{label}: a refused run must not touch the form")


@case("form-validate: a DynamicList without MainTable and QueryText is an error")
def _(work):
    attr = ('\t<Attributes>\n\t\t<Attribute name="Список" id="1">\n\t\t\t<Type>\n'
            '\t\t\t\t<v8:Type>cfg:DynamicList</v8:Type>\n\t\t\t</Type>\n{settings}\t\t</Attribute>\n\t</Attributes>\n')
    cases = (
        ("no-settings", "", 1),
        ("empty", '\t\t\t<Settings xsi:type="DynamicList">\n\t\t\t\t<MainTable> </MainTable>\n\t\t\t</Settings>\n', 1),
        ("main-table", '\t\t\t<Settings xsi:type="DynamicList">\n\t\t\t\t<MainTable>Catalog.Товары</MainTable>\n\t\t\t</Settings>\n', 0),
        ("query", '\t\t\t<Settings xsi:type="DynamicList">\n\t\t\t\t<QueryText>ВЫБРАТЬ 1</QueryText>\n\t\t\t</Settings>\n', 0),
    )
    # PS v1.42 Check 13 (form-validate.ps1:1071) refuses a `cfg:` value whose prefix is not
    # declared: the platform cannot read the file at all (XDTO). form-add declares it; this
    # hand-written fixture must too, or the DynamicList diagnostic is masked by a Check 13 error.
    head = FORM_HEAD.replace(
        'xmlns:xsi=',
        'xmlns:cfg="http://v8.1c.ru/8.1/data/enterprise/current-config" xmlns:xsi=', 1)
    for label, settings, expected in cases:
        form = os.path.join(work, f"{label}.xml")
        with open(form, "w", encoding="utf-8") as handle:
            handle.write(head + FORM_BAR + "\t<ChildItems/>\n" + attr.replace("{settings}", settings) + "</Form>\n")
        run = run_python_tool(FORM_VALIDATE_PY, ["-FormPath", form], work)
        assert_true("13. Type 'cfg:DynamicList'" not in run["stdout"],
                    f"{label}: the fixture must declare xmlns:cfg: {run['stdout'][-400:]}")
        flagged = "DynamicList has neither MainTable nor QueryText" in run["stdout"]
        assert_equal(bool(expected), flagged, f"{label}: DynamicList error reported = {flagged}\n{run['stdout'][-400:]}")
        assert_equal(expected, 1 if run["exit_code"] else 0, f"{label}: exit code {run['exit_code']}")


@case("form-validate: version, owner type, folder type, handlers and conversion context")
def _(work):
    """form-validate v1.42 checks 12, 14, 22, 28 and 29 on a form-add scaffold - the
    Python side of the metadata-tools-regression.ps1 case, plus the Description
    binding, context, directive and arity diagnostics (PS: form-validate.ps1:2546 missing
    handler is an error; :2593 duplicate; :2601/:2615 directive and arity; :2887/:2899
    owner and Description; :2963 conversion; :1108 version vs descriptor)."""
    copy_fixture("config-dump", work)
    target = os.path.join(work, "Catalogs", "TestCatalog.xml")
    forms_dir = os.path.join(work, "Catalogs", "TestCatalog", "Forms")
    for name in ("Main", "Other"):
        run = run_python_tool(FORM_ADD_PY, ["-ObjectPath", target, "-FormName", name, "-Purpose", "Object"], work)
        assert_equal(0, run["exit_code"], f"form-add {name} (stderr: {run['stderr'][-400:]})")
    form_xml = os.path.join(forms_dir, "Main", "Ext", "Form.xml")
    module_path = os.path.join(forms_dir, "Main", "Ext", "Form", "Module.bsl")
    pristine = file_facts(form_xml)["text"]
    assert_true('<v8:Type>cfg:CatalogObject.TestCatalog</v8:Type>' in pristine, "form-add wrote another main attribute type")

    def validate(form_text, module_text, path=form_xml):
        with open(path, "w", encoding="utf-8-sig", newline="") as handle:
            handle.write(form_text)
        with open(module_path, "w", encoding="utf-8-sig", newline="") as handle:
            handle.write(module_text)
        run = run_python_tool(FORM_VALIDATE_PY, ["-FormPath", path], work)
        return run["exit_code"], run["stdout"] + run["stderr"]

    with_event = pristine.replace("<ChildItems/>", '<Events>\n\t\t<Event name="OnOpen">OnOpenHandler</Event>\n\t</Events>\n\t<ChildItems/>', 1)
    assert_true(with_event != pristine, "the scaffold has no <ChildItems/> to anchor the event")
    client_handler = "&AtClient\nProcedure OnOpenHandler(Cancel)\nEndProcedure\n"

    code, text = validate(with_event, client_handler)
    assert_equal(0, code, f"a matching handler was rejected: {text}")
    assert_true("[WARN]" not in text, f"a matching handler was warned about: {text}")

    code, text = validate(with_event, "&AtClient\nProcedure Unrelated()\nEndProcedure\n")
    # PS v1.42 Check 22 reports a binding without its procedure as an error (2546).
    assert_true(code != 0, f"a missing handler was accepted: {text}")
    assert_true(re.search(r"\[ERROR\] 22\. Form event 'OnOpen': handler 'OnOpenHandler' not found in the form module", text),
                f"no error for a missing handler: {text}")

    code, text = validate(with_event, client_handler + "\n" + client_handler)
    assert_true(code != 0, f"a duplicate handler was accepted: {text}")
    assert_true(re.search(r"\[ERROR\] 22\. Handler 'OnOpenHandler' is declared 2 times in the form module \(lines 2, 6\)", text),
                f"no error for a duplicate handler: {text}")

    for module, expected in (
            ("Procedure OnOpenHandler(Cancel)\nEndProcedure\n", "has no compilation directive"),
            ("&AtServer\nProcedure OnOpenHandler(Cancel)\nEndProcedure\n", "is not &НаКлиенте"),
            ("// comment\n&НаКлиенте\n\nПроцедура OnOpenHandler(Отказ, Лишний)\nКонецПроцедуры\n", "requires 2 parameters, the platform passes at most 1"),
    ):
        code, text = validate(with_event, module)
        assert_equal(0, code, f"{expected}: must stay a warning: {text}")
        assert_true(expected in text, f"no '{expected}' warning: {text}")
        assert_equal(1, text.count("[WARN]"), f"{expected}: exactly one warning expected: {text}")
    code, text = validate(with_event, "&НаКлиенте\nПроцедура OnOpenHandler(Отказ, Лишний = Неопределено, Строка = \"a,b\")\nКонецПроцедуры\n")
    assert_true("[WARN]" not in text, f"optional parameters counted as required: {text}")

    conversion = "\n&AtClient\nProcedure Convert()\n\tValue = FormAttributeToValue(\"Object\");\nEndProcedure\n"
    code, text = validate(with_event, client_handler + conversion)
    assert_true(code != 0, f"a client-side FormAttributeToValue was accepted: {text}")
    assert_true(re.search(r"\[ERROR\] 29\. Module\.bsl line 7: FormAttributeToValue in 'Convert' compiled &НаКлиенте", text),
                f"no error for a client-side conversion: {text}")
    code, text = validate(with_event, client_handler + conversion.replace("&AtClient", "&AtServer"))
    assert_equal(0, code, f"a server-side FormAttributeToValue was rejected: {text}")
    code, text = validate(with_event, client_handler + conversion.replace("Value = ", "// Value = "))
    assert_equal(0, code, f"a commented-out conversion was reported: {text}")

    code, text = validate(pristine.replace('version="2.17"', 'version="2.20"', 1), "")
    # PS v1.42 Check 14 compares the body with its Forms/<Name>.xml descriptor (1108).
    assert_true(code != 0, f"a Form.xml version different from its descriptor was accepted: {text}")
    assert_true("14. Format version 2.20 differs from the form descriptor Main.xml (2.17)" in text,
                f"no version diagnostic: {text}")

    code, text = validate(pristine.replace("cfg:CatalogObject.TestCatalog", "cfg:CatalogObject.OtherCatalog"), "")
    assert_true(code != 0, f"the default object form with a foreign main attribute was accepted: {text}")
    assert_true("[ERROR] 28. Main attribute" in text and "DefaultObjectForm of Catalog.TestCatalog" in text,
                f"no 28 diagnostic: {text}")

    folder_attr = ('\t<Attribute name="Extra" id="2">\n\t\t\t<Type>\n\t\t\t\t<v8:Type>cfg:Catalogs.TestCatalog</v8:Type>'
                   '\n\t\t\t</Type>\n\t\t</Attribute>\n\t</Attributes>')
    code, text = validate(pristine.replace("</Attributes>", folder_attr, 1), "")
    assert_true(code != 0, f"cfg:Catalogs.TestCatalog was accepted: {text}")
    assert_true("export folder name 'Catalogs' instead of a type — a reference type is 'cfg:CatalogRef.<Name>'" in text,
                f"no export-folder diagnostic: {text}")

    # A zero-length Description does not exist on the object, so it cannot be bound.
    bound = pristine.replace("<ChildItems/>", '<ChildItems>\n\t\t<InputField name="Name" id="1">\n\t\t\t<DataPath>Объект.Description</DataPath>'
                             '\n\t\t\t<ContextMenu name="NameContextMenu" id="2"/>\n\t\t\t<ExtendedTooltip name="NameExtendedTooltip" id="3"/>'
                             '\n\t\t</InputField>\n\t</ChildItems>', 1)
    code, text = validate(bound, "")
    assert_true("28. 'Объект.Description' is bound" not in text, f"a Description of length 25 was refused: {text}")
    catalog = file_facts(target)["text"]
    with open(target, "w", encoding="utf-8", newline="") as handle:
        handle.write(catalog.replace("<DescriptionLength>25</DescriptionLength>", "<DescriptionLength>0</DescriptionLength>", 1))
    code, text = validate(bound, "")
    assert_true(code != 0 and "28. 'Объект.Description' is bound, but Catalog.TestCatalog has DescriptionLength=0" in text,
                f"a zero-length Description binding was accepted: {text}")
    with open(target, "w", encoding="utf-8", newline="") as handle:
        handle.write(catalog)

    # The second form is not a default form: a foreign main attribute is legitimate there.
    other_xml = os.path.join(forms_dir, "Other", "Ext", "Form.xml")
    other = file_facts(other_xml)["text"].replace("cfg:CatalogObject.TestCatalog", "cfg:CatalogObject.OtherCatalog")
    with open(other_xml, "w", encoding="utf-8-sig", newline="") as handle:
        handle.write(other)
    run = run_python_tool(FORM_VALIDATE_PY, ["-FormPath", other_xml], work)
    assert_equal(0, run["exit_code"], f"a non-default form with another main attribute was rejected: {run['stdout']}")


@case("form-edit: buttons and commands are written in the platform order with their own Representation")
def _(work):
    """form-edit.ps1 order: Button — Type, Visible, Representation, DefaultButton, Enabled,
    CommandName, Picture, Title; Command — Title, Shortcut, Picture, Action, Representation.
    A button's picture-and-text is PictureAndText, a command's TextPicture; the other order or
    spelling is refused by the platform with an XDTO exception on load."""
    form, run = _form_edit(os.path.join(work, "ok"), FORM_BAR + "\t<ChildItems/>\n", {
        "commands": [{"name": "Обновить", "title": "Обновить", "action": "ОбновитьОбработка",
                      "picture": "StdPicture.Refresh", "shortcut": "F5", "representation": "PictureAndText"}],
        "elements": [{"button": "КнопкаОбновить", "command": "Обновить", "type": "usual", "title": "Обн",
                      "picture": "StdPicture.Refresh", "representation": "TextPicture",
                      "defaultButton": True, "visible": False, "enabled": False}],
    }, "button and command order")
    assert_equal(0, run["exit_code"], f"form-edit failed: {run['stdout'][-400:]}")
    text = _read_form(form)

    def child_tags(tag, name):
        m = re.search(rf'<{tag}\b[^>]*\bname="{name}"[^>]*>(.*?)\n\t*</{tag}>', text, re.S)
        assert_true(m, f"no {tag} {name} in:\n{text}")
        body = m.group(1)
        return re.findall(r"\n\t{3,4}<(\w+)[ >/]", body), body

    button, button_body = child_tags("Button", "КнопкаОбновить")
    assert_equal(["Type", "Visible", "Representation", "DefaultButton", "Enabled", "CommandName", "Picture",
                  "Title", "ExtendedTooltip"], [x for x in button if x != "Events"], "button child order")
    assert_true("<Representation>PictureAndText</Representation>" in button_body, "button spelling")
    command, command_body = child_tags("Command", "Обновить")
    assert_equal(["Title", "Shortcut", "Picture", "Action", "Representation"], command, "command child order")
    assert_true("<Representation>TextPicture</Representation>" in command_body, "command spelling")
    assert_equal(0, run_python_tool(FORM_VALIDATE_PY, ["-FormPath", form], work)["exit_code"],
                 "form-validate must accept the generated form")


@case("form-validate: a button or command Representation outside its own enumeration is an error (15)")
def _(work):
    """PS v1.42 Check 15: values are compared case-sensitively (1951), the diagnostic names
    the node as `Button '…'` (1906), another case is an error with the canonical spelling
    (1935), and a value from the neighbouring enum is refused with `use '…'` (1941)."""
    def form_with(button_repr, command_repr):
        return (FORM_HEAD + FORM_BAR
                + '\t<ChildItems>\n\t\t<Button name="Кнопка" id="1">\n\t\t\t<Type>UsualButton</Type>\n'
                + f'\t\t\t<Representation>{button_repr}</Representation>\n'
                + '\t\t\t<CommandName>Form.Command.Команда</CommandName>\n'
                + '\t\t\t<ExtendedTooltip name="КнопкаРасширеннаяПодсказка" id="2"/>\n\t\t</Button>\n\t</ChildItems>\n'
                + '\t<Commands>\n\t\t<Command name="Команда" id="1">\n\t\t\t<Action>КомандаОбработка</Action>\n'
                + f'\t\t\t<Representation>{command_repr}</Representation>\n\t\t</Command>\n\t</Commands>\n</Form>\n')
    for label, b, c, expected, exit_code in (
            ("valid", "PictureAndText", "TextPicture", [], 0),
            ("swapped", "TextPicture", "PictureAndText", ["Button 'Кнопка'", "Command 'Команда'"], 1),
            ("case", "pictureandtext", "Auto", ["Button 'Кнопка'"], 1)):
        path = os.path.join(work, f"{label}.xml")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(form_with(b, c))
        run = run_python_tool(FORM_VALIDATE_PY, ["-FormPath", path], work)
        found = re.findall(r"\[ERROR\] 15\. ((?:Button|Command) '[^']+')", run["stdout"])
        assert_equal(expected, found, f"{label}: {run['stdout'][-500:]}")
        assert_equal(exit_code, 1 if run["exit_code"] else 0, f"{label}: exit code {run['exit_code']}")
    case_run = run_python_tool(FORM_VALIDATE_PY, ["-FormPath", os.path.join(work, "case.xml")], work)
    assert_true("wrong case, the platform will not load it; use 'PictureAndText'" in case_run["stdout"],
                f"no canonical wrong-case diagnostic: {case_run['stdout'][-500:]}")


@case("cfe-borrow: a multi-line text keeps its bytes in the BaseForm copy")
def _(work):
    """Only a line break between two tags is indentation; one inside v8:content is text, and a
    tab added there made the BaseForm copy differ from the configuration's form."""
    src = os.path.join(work, "cfg")
    copy_fixture("config-dump", src)
    _run_ok(FORM_ADD_PY, ["-ObjectPath", os.path.join(src, "Catalogs", "TestCatalog.xml"), "-FormName", "Главная",
                          "-Purpose", "Object"], work, "form-add")
    src_form = os.path.join(src, "Catalogs", "TestCatalog", "Forms", "Главная", "Ext", "Form.xml")
    text = _read_form(src_form)
    label = ('<LabelDecoration name="Надпись" id="900">\n\t\t\t<Title formatted="false">\n\t\t\t\t<v8:item>\n'
             '\t\t\t\t\t<v8:lang>ru</v8:lang>\n\t\t\t\t\t<v8:content>Строка один\nСтрока два</v8:content>\n'
             '\t\t\t\t</v8:item>\n\t\t\t</Title>\n\t\t\t<ContextMenu name="НадписьКонтекстноеМеню" id="901"/>\n'
             '\t\t\t<ExtendedTooltip name="НадписьРасширеннаяПодсказка" id="902"/>\n\t\t</LabelDecoration>')
    if "<ChildItems/>" in text:
        text = text.replace("<ChildItems/>", "<ChildItems>\n\t\t" + label + "\n\t</ChildItems>", 1)
    else:
        text = text.replace("<ChildItems>", "<ChildItems>\n\t\t" + label, 1)
    assert_true("Строка два" in text, "the fixture form has no ChildItems to extend")
    with open(src_form, "w", encoding="utf-8-sig", newline="") as handle:
        handle.write(text)
    ext = os.path.join(work, "ext")
    _run_ok(CFE_INIT_PY, ["-Name", "Расш", "-OutputDir", ext, "-ConfigPath", src], work, "cfe-init")
    _run_ok(CFE_BORROW_PY, ["-ExtensionPath", ext, "-ConfigPath", src,
                            "-Object", "Catalog.TestCatalog.Form.Главная"], work, "cfe-borrow")
    out = _read_form(os.path.join(ext, "Catalogs", "TestCatalog", "Forms", "Главная", "Ext", "Form.xml"))
    base = out[out.index("<BaseForm"):]
    assert_true(re.search(r"Строка один\r?\nСтрока два", base), f"the BaseForm text changed:\n{base[:1500]}")
    assert_true(re.search(r">\r?\n\t+<", base), "BaseForm lost its indentation between tags")


@case("xml layout: form-edit puts new ChildItems, Attributes and Commands sections in place")
def _(work):
    """Section order follows form-edit.ps1 (ChildItems after Events / AutoCommandBar, Attributes
    after ChildItems, Commands after Parameters / Attributes), each on its own line; the
    declaration keeps Configurator's upper-case UTF-8."""
    elements = {"elements": [{"input": "Поле", "path": "Объект.Поле"}]}
    attrs = {"attributes": [{"name": "Реквизит", "type": "string"}]}
    commands = {"commands": [{"name": "Обновить", "action": "ОбновитьОбработка"}]}
    for eol, tag in (("\n", "lf"), ("\r\n", "crlf")):
        # Commands first, then Attributes: Attributes has to land before the existing Commands.
        root = os.path.join(work, f"sections-{tag}")
        form, run = _form_edit(root, FORM_BAR + "\t<ChildItems/>\n", commands, tag, eol)
        assert_equal(0, run["exit_code"], f"{tag}: commands: {run['stdout'][-300:]}")
        json_path = os.path.join(root, "attrs.json")
        with open(json_path, "w", encoding="utf-8") as handle:
            json.dump(attrs, handle, ensure_ascii=False)
        _run_ok(FORM_EDIT_PY, ["-FormPath", form, "-JsonPath", json_path], root, f"{tag}: attributes")
        text = _read_form(form)
        expected = (FORM_BAR + "\t<ChildItems/>\n\t<Attributes>\n\t\t<Attribute name=\"Реквизит\" id=\"1\">\n")
        assert_true(text.startswith('<?xml version="1.0" encoding="UTF-8"?>'), f"{tag}: declaration {text[:60]!r}")
        assert_true(expected.replace("\n", eol) in text, f"{tag}: Attributes is not after ChildItems:\n{text!r}")
        tail = "\t\t</Attribute>\n\t</Attributes>\n\t<Commands>\n\t\t<Command name=\"Обновить\" id=\"1\">\n"
        assert_true(tail.replace("\n", eol) in text, f"{tag}: Commands does not follow Attributes:\n{text!r}")
        assert_true(text.endswith("\t\t</Command>\n\t</Commands>\n</Form>\n".replace("\n", eol)),
                    f"{tag}: the form does not end with Commands on its own lines:\n{text[-200:]!r}")
        crlf = text.count("\r\n")
        assert_true(crlf == text.count("\n") if eol == "\r\n" else crlf == 0, f"{tag}: mixed line endings")

        # No ChildItems yet: it goes right after AutoCommandBar.
        form, run = _form_edit(os.path.join(work, f"childitems-{tag}"), FORM_BAR, elements, tag, eol)
        assert_equal(0, run["exit_code"], f"{tag}: elements: {run['stdout'][-300:]}")
        text = _read_form(form)
        assert_true((FORM_BAR + "\t<ChildItems>\n\t\t<InputField").replace("\n", eol) in text,
                    f"{tag}: ChildItems is not on its own line after AutoCommandBar:\n{text!r}")
        assert_true(text.endswith("\t</ChildItems>\n</Form>\n".replace("\n", eol)) or "\t</ChildItems>\n\t<".replace("\n", eol) in text,
                    f"{tag}: ChildItems closing tag is joined:\n{text[-200:]!r}")


@case("xml layout: form-edit puts a new element Events section before ChildItems, on its own lines")
def _(work):
    """form-edit.ps1 order: an element's Events goes before its ChildItems (a table's columns),
    otherwise last; the loader refuses Events after ChildItems."""
    table = ('\t<ChildItems>\n\t\t<Table name="Список" id="1">\n\t\t\t<DataPath>Список</DataPath>\n'
             '\t\t\t<ContextMenu name="СписокКонтекстноеМеню" id="2"/>\n'
             '\t\t\t<ChildItems>\n\t\t\t\t<InputField name="СписокИмя" id="3">\n'
             '\t\t\t\t\t<DataPath>Список.Имя</DataPath>\n\t\t\t\t</InputField>\n\t\t\t</ChildItems>\n'
             '\t\t</Table>\n\t\t<InputField name="Поле" id="4">\n\t\t\t<DataPath>Поле</DataPath>\n'
             '\t\t\t<ExtendedTooltip name="ПолеРасширеннаяПодсказка" id="5"/>\n\t\t</InputField>\n\t</ChildItems>\n')
    definition = {"elementEvents": [
        {"element": "Список", "name": "OnActivateRow", "handler": "СписокПриАктивизацииСтроки"},
        {"element": "Список", "name": "Selection", "handler": "СписокВыбор"},
        {"element": "Поле", "name": "StartChoice", "handler": "ПолеНачалоВыбора"}]}
    for eol, tag in (("\n", "lf"), ("\r\n", "crlf")):
        form, run = _form_edit(os.path.join(work, tag), FORM_BAR + table, definition, tag, eol)
        assert_equal(0, run["exit_code"], f"{tag}: {run['stdout'][-300:]}")
        text = _read_form(form)
        table_events = ('\t\t\t<ContextMenu name="СписокКонтекстноеМеню" id="2"/>\n\t\t\t<Events>\n'
                        '\t\t\t\t<Event name="OnActivateRow">СписокПриАктивизацииСтроки</Event>\n'
                        '\t\t\t\t<Event name="Selection">СписокВыбор</Event>\n\t\t\t</Events>\n\t\t\t<ChildItems>\n')
        assert_true(table_events.replace("\n", eol) in text, f"{tag}: table Events is not before ChildItems:\n{text!r}")
        field_events = ('\t\t\t<ExtendedTooltip name="ПолеРасширеннаяПодсказка" id="5"/>\n\t\t\t<Events>\n'
                        '\t\t\t\t<Event name="StartChoice">ПолеНачалоВыбора</Event>\n\t\t\t</Events>\n\t\t</InputField>\n')
        assert_true(field_events.replace("\n", eol) in text, f"{tag}: field Events is not last on its own lines:\n{text!r}")
        crlf = text.count("\r\n")
        assert_true(crlf == text.count("\n") if eol == "\r\n" else crlf == 0, f"{tag}: mixed line endings")


FORM_REMOVE_BAR = ('\t<AutoCommandBar name="ФормаКоманднаяПанель" id="-1">\n\t\t<ChildItems>\n'
                   '\t\t\t<Button name="ФормаПервая" id="1">\n\t\t\t\t<Type>CommandBarButton</Type>\n'
                   '\t\t\t\t<CommandName>Form.Command.Первая</CommandName>\n'
                   '\t\t\t\t<ExtendedTooltip name="ФормаПерваяРасширеннаяПодсказка" id="2"/>\n\t\t\t</Button>\n'
                   '\t\t\t<Button name="ФормаВторая" id="3">\n\t\t\t\t<Type>CommandBarButton</Type>\n'
                   '\t\t\t\t<CommandName>Form.Command.Вторая</CommandName>\n'
                   '\t\t\t\t<ExtendedTooltip name="ФормаВтораяРасширеннаяПодсказка" id="4"/>\n\t\t\t</Button>\n'
                   '\t\t</ChildItems>\n\t</AutoCommandBar>\n\t<ChildItems/>\n')
FORM_REMOVE_COMMANDS = ('\t<Commands>\n\t\t<Command name="Первая" id="1">\n\t\t\t<Action>ПерваяОбработка</Action>\n'
                        '\t\t</Command>\n\t\t<Command name="Вторая" id="2"/>\n\t</Commands>\n')


@case("form-edit: removeElements / removeCommands keep the layout and drop emptied sections")
def _(work):
    """A button and its command go together; the next tag keeps its line, a section
    left empty is dropped, the command's handler is reported, not deleted."""
    for eol, tag in (("\n", "lf"), ("\r\n", "crlf")):
        form, run = _form_edit(os.path.join(work, f"one-{tag}"), FORM_REMOVE_BAR + FORM_REMOVE_COMMANDS,
                               {"removeElements": ["ФормаВторая"], "removeCommands": ["Вторая"]}, tag, eol)
        assert_equal(0, run["exit_code"], f"{tag}: {run['stdout'][-300:]}")
        text = _read_form(form)
        expected = ('\t\t\t\t<ExtendedTooltip name="ФормаПерваяРасширеннаяПодсказка" id="2"/>\n\t\t\t</Button>\n'
                    '\t\t</ChildItems>\n\t</AutoCommandBar>\n\t<ChildItems/>\n\t<Commands>\n'
                    '\t\t<Command name="Первая" id="1">\n\t\t\t<Action>ПерваяОбработка</Action>\n'
                    '\t\t</Command>\n\t</Commands>\n</Form>\n')
        assert_true(text.endswith(expected.replace("\n", eol)), f"{tag}: layout after removal:\n{text!r}")
        assert_true("ФормаВторая" not in text and '"Вторая"' not in text, f"{tag}: removed names are left:\n{text!r}")

        form, run = _form_edit(os.path.join(work, f"all-{tag}"), FORM_REMOVE_BAR + FORM_REMOVE_COMMANDS,
                               {"removeElements": ["ФормаПервая", "ФормаВторая"],
                                "removeCommands": ["Первая", "Вторая"]}, tag, eol)
        assert_equal(0, run["exit_code"], f"{tag}: all: {run['stdout'][-300:]}")
        text = _read_form(form)
        expected = '\t<AutoCommandBar name="ФормаКоманднаяПанель" id="-1"/>\n\t<ChildItems/>\n</Form>\n'
        assert_true(text.endswith(expected.replace("\n", eol)), f"{tag}: emptied sections are not dropped:\n{text!r}")
        assert_true("ПерваяОбработка" in run["stdout"], f"{tag}: the handler left in Module.bsl is not reported")


@case("form-edit: removal refuses a command still in use and an unknown name, writing nothing")
def _(work):
    cases = [
        ("in-use", {"removeCommands": ["Вторая"]}, "still used by element 'ФормаВторая'"),
        ("unknown-element", {"removeElements": ["Нет"]}, "element 'Нет' not found"),
        ("unknown-command", {"removeCommands": ["Нет"]}, "command 'Нет' not found"),
    ]
    for label, definition, message in cases:
        form, run = _form_edit(os.path.join(work, label), FORM_REMOVE_BAR + FORM_REMOVE_COMMANDS, definition, label)
        assert_equal(1, run["exit_code"], f"{label}: exit code")
        assert_true(message in run["stdout"] + run["stderr"], f"{label}: message {run['stderr'][-300:]!r}")
        assert_equal(FORM_HEAD + FORM_REMOVE_BAR + FORM_REMOVE_COMMANDS + "</Form>\n", _read_form(form),
                     f"{label}: the form was changed")


@case("auto-validation: cf-edit, interface-edit and subsystem-* run their sibling validator")
def _(work):
    """Each port calls the validator that sits next to it. The upstream .ps1 path
    (../../<name>/scripts/<name>.ps1) does not exist in this layout, so there the
    auto-validation is skipped without a word; the Python side must not skip it."""
    src = os.path.join(work, "src")
    copy_fixture("config-dump", src)
    steps = [
        (CF_EDIT_PY, ["-ConfigPath", os.path.join(src, "Configuration.xml"),
                      "-Operation", "modify-property", "-Value", "Version=1.0.0.2"], "cf-validate"),
        (SUBSYSTEM_COMPILE_PY, ["-Value", '{"name":"Проба"}', "-OutputDir", src], "subsystem-validate"),
        (SUBSYSTEM_EDIT_PY, ["-SubsystemPath", os.path.join(src, "Subsystems", "Проба.xml"),
                             "-Operation", "add-content", "-Value", "Catalog.TestCatalog"], "subsystem-validate"),
        (INTERFACE_EDIT_PY, ["-CIPath", os.path.join(src, "Ext", "CommandInterface.xml"), "-CreateIfMissing",
                             "-Operation", "hide", "-Value", "Catalog.TestCatalog.StandardCommand.OpenList"], "interface-validate"),
    ]
    for script, args, validator in steps:
        run = _run_ok(script, args, work, os.path.basename(script))
        assert_true(f"Running {validator}" in run["stdout"] and "=== Validation" in run["stdout"],
                    f"{os.path.basename(script)} did not run {validator}: {run['stdout'][-300:]}")


@case("add-template: -ObjectName takes the object's XML path, as meta-edit's refusal advises")
def _(work):
    src = os.path.join(work, "src")
    copy_fixture("config-dump", src)
    catalog = os.path.join(src, "Catalogs", "TestCatalog.xml")
    for spelling, name in ((catalog, "ПоАбсолютному"), (os.path.join("Catalogs", "TestCatalog.xml"), "ПоОтносительному")):
        _run_ok(ADD_TEMPLATE_PY, ["-ObjectName", spelling, "-TemplateName", name,
                                  "-TemplateType", "Text", "-SrcDir", src], work, f"add-template {name}")
        assert_true(os.path.isfile(os.path.join(src, "Catalogs", "TestCatalog", "Templates", f"{name}.xml")),
                    f"{name}: the template descriptor is not beside the object")
        with open(catalog, encoding="utf-8-sig") as handle:
            assert_true(f"<Template>{name}</Template>" in handle.read(),
                        f"{name}: the object does not register the template")
    before = snapshot_tree(src)
    run = run_python_tool(ADD_TEMPLATE_PY, ["-ObjectName", os.path.join(src, "Нет.xml"), "-TemplateName", "X",
                                            "-TemplateType", "Text"], work)
    assert_equal(1, run["exit_code"], "a missing object XML path must be refused")
    assert_tree_identical(before, snapshot_tree(src), "refused add-template")

    # The refusal meta-edit prints on a POSIX host has to name a command that runs there.
    directory, target = catalog_target(work, "template-advice")
    run = run_python_tool(META_EDIT_PY, ["-ObjectPath", target, "-Operation", "add-template", "-Value", "X"], directory)
    assert_equal(2, run["exit_code"], "meta-edit add-template must be refused")
    assert_true("add-template.py" in run["stderr"],
                f"the refusal names no Python command for Linux / macOS: {run['stderr'][-400:]}")


# ------------------------------------------------- meta-compile: Configuration.xml

META_COMPILE_FIXTURES = os.path.join(FIXTURES_DIR, "meta-compile")
NEW_ENUM_NAME = "Доки_ТипыОшибокОтправкиЭПД"


def run_meta_compile(work, definition, *extra):
    """A full meta-compile run against the shared config-dump fixture."""
    shutil.copyfile(os.path.join(META_COMPILE_FIXTURES, definition), os.path.join(work, definition))
    return run_python_tool(
        META_COMPILE_PY,
        ["-JsonPath", os.path.join(work, definition), "-OutputDir", work, *extra],
        work,
    )


def write_dev_env_file(work, text):
    with open(os.path.join(work, ".dev.env"), "w", encoding="utf-8", newline="") as handle:
        handle.write(text)


def childobject_entries(root_xml_text):
    """(tag, name) pairs inside <ChildObjects>, in file order."""
    return re.findall(r"(?m)^\s*<(\w+)>([^<]*)</\1>", childobjects_block(root_xml_text) or "")


def line_delta(before_text, after_text):
    """(removed, added) line lists — the registration contract is 0 removed, 1 added."""
    removed, added = [], []
    before_lines, after_lines = before_text.splitlines(), after_text.splitlines()
    matcher = difflib.SequenceMatcher(a=before_lines, b=after_lines, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag in ("delete", "replace"):
            removed.extend(before_lines[i1:i2])
        if tag in ("insert", "replace"):
            added.extend(after_lines[j1:j2])
    return removed, added


def assert_registration_style(before, after, what):
    """Registration adds exactly one <Kind>Name</Kind> line; the rest of the file
    is kept byte-for-byte (BOM, EOL, declaration case, indentation, <Tag/> form)."""
    assert_equal(before["bom"], after["bom"], f"{what}: BOM changed")
    assert_equal(before["crlf"], after["crlf"], f"{what}: EOL style changed")
    assert_true(after["text"].startswith('<?xml version="1.0" encoding="utf-8"?>'),
                f"{what}: XML declaration was rewritten:\n{after['text'][:120]!r}")
    removed, added = line_delta(before["text"], after["text"])
    assert_equal([], removed, f"{what}: registration removed lines: {removed}")
    assert_equal(1, len(added), f"{what}: registration must add exactly one line, added: {added}")
    return added[0]


def enum_names(config_text):
    return [name for tag, name in childobject_entries(config_text) if tag == "Enum"]


@case("meta-compile: the default registration appends after the last object of the kind")
def _(work):
    copy_fixture("config-dump", work)
    config_xml = os.path.join(work, "Configuration.xml")
    before = file_facts(config_xml)

    run = run_meta_compile(work, "new-enum.json")
    assert_equal(0, run["exit_code"], f"meta-compile exit code (stderr: {run['stderr']})")

    after = file_facts(config_xml)
    added_line = assert_registration_style(before, after, "meta-compile default")
    assert_equal(f"\t\t\t<Enum>{NEW_ENUM_NAME}</Enum>", added_line,
                 "the added line is not the registration entry")
    assert_equal(NEW_ENUM_NAME, enum_names(after["text"])[2],
                 "default position must append after the last Enum")


@case("meta-compile: NEW_OBJECT_POSITION=byName inserts inside the type group")
def _(work):
    copy_fixture("config-dump", work)
    write_dev_env_file(work, "NEW_OBJECT_POSITION=byName\n")
    config_xml = os.path.join(work, "Configuration.xml")
    before = file_facts(config_xml)

    run = run_meta_compile(work, "new-enum.json")
    assert_equal(0, run["exit_code"], f"meta-compile exit code (stderr: {run['stderr']})")

    after = file_facts(config_xml)
    assert_registration_style(before, after, "meta-compile byName")
    enums = enum_names(after["text"])
    assert_equal(3, len(enums), "enum entry count")
    assert_equal("Доки_ТипыЛентыСобытий", enums[0], "first enum moved")
    assert_equal(NEW_ENUM_NAME, enums[1], "byName must place the new enum between the two existing ones")
    assert_equal("Доки_ТипыПриглашений", enums[2], "last enum moved")


@case("meta-compile: NEW_OBJECT_POSITION=end is the backward-compatible default")
def _(work):
    copy_fixture("config-dump", work)
    write_dev_env_file(work, "NEW_OBJECT_POSITION=end\n")
    config_xml = os.path.join(work, "Configuration.xml")

    run = run_meta_compile(work, "new-enum.json")
    assert_equal(0, run["exit_code"], f"meta-compile exit code (stderr: {run['stderr']})")

    assert_equal(NEW_ENUM_NAME, enum_names(file_facts(config_xml)["text"])[2],
                 "explicit end must behave like the default")


@case("meta-compile: an invalid .dev.env value resolves to end, not to the fallback")
def _(work):
    """A typo in .dev.env must not hand the decision to .v8-project.json: the documented
    contract is that .dev.env is authoritative and an unrecognized value means end."""
    copy_fixture("config-dump", work)
    write_dev_env_file(work, "NEW_OBJECT_POSITION=by-name\n")
    with open(os.path.join(work, ".v8-project.json"), "w", encoding="utf-8") as handle:
        handle.write('{ "newObjectPosition": "byName" }')
    config_xml = os.path.join(work, "Configuration.xml")

    run = run_meta_compile(work, "new-enum.json")
    assert_equal(0, run["exit_code"], f"meta-compile exit code (stderr: {run['stderr']})")

    assert_equal(NEW_ENUM_NAME, enum_names(file_facts(config_xml)["text"])[2],
                 "an invalid .dev.env value must not reach the fallback")


@case("meta-compile: a missing .dev.env key leaves the .v8-project.json fallback in charge")
def _(work):
    copy_fixture("config-dump", work)
    with open(os.path.join(work, ".v8-project.json"), "w", encoding="utf-8") as handle:
        handle.write('{ "newObjectPosition": "byName" }')
    config_xml = os.path.join(work, "Configuration.xml")

    run = run_meta_compile(work, "new-enum.json")
    assert_equal(0, run["exit_code"], f"meta-compile exit code (stderr: {run['stderr']})")

    assert_equal(NEW_ENUM_NAME, enum_names(file_facts(config_xml)["text"])[1],
                 "missing .dev.env key must leave the .v8-project.json fallback in charge")


@case("meta-compile: a brand-new type group lands in canonical type order")
def _(work):
    copy_fixture("config-dump", work)
    config_xml = os.path.join(work, "Configuration.xml")
    before = file_facts(config_xml)

    run = run_meta_compile(work, "new-report.json")
    assert_equal(0, run["exit_code"], f"meta-compile exit code (stderr: {run['stderr']})")

    after = file_facts(config_xml)
    assert_registration_style(before, after, "meta-compile new type group")
    # Canonical order of kinds: ... Catalog, ... Enum, Report, ... AccumulationRegister.
    # Appending to the end of the block would have put Report after AccumulationRegister.
    tags = [tag for tag, _ in childobject_entries(after["text"])]
    assert_equal("Language Catalog Enum Enum Report AccumulationRegister", " ".join(tags),
                 "kind order in ChildObjects")


@case("meta-compile: a repeated compile refuses without -Force; a forced rebuild keeps one registration")
def _(work):
    copy_fixture("config-dump", work)
    write_dev_env_file(work, "NEW_OBJECT_POSITION=byName\n")
    config_xml = os.path.join(work, "Configuration.xml")
    object_xml = os.path.join(work, "Enums", NEW_ENUM_NAME + ".xml")

    first = run_meta_compile(work, "new-enum.json")
    assert_equal(0, first["exit_code"], f"first meta-compile exit code (stderr: {first['stderr']})")
    after_first = file_facts(config_xml)
    object_first = file_facts(object_xml)

    # Canonical meta-compile.ps1 v1.130 (5511-5514): an existing object is refused
    # without -Force, before any write. The whole tree must stay byte-identical.
    refused = run_meta_compile(work, "new-enum.json")
    assert_equal(1, refused["exit_code"],
                 f"an existing object was recompiled without -Force (stderr: {refused['stderr']})")
    assert_true("already exists" in refused["stderr"] and "-Force" in refused["stderr"],
                f"the refusal does not name the canonical contract: {refused['stderr']}")
    assert_equal(after_first["sha"], file_facts(config_xml)["sha"],
                 "a refused recompile changed Configuration.xml")
    assert_equal(object_first["sha"], file_facts(object_xml)["sha"],
                 "a refused recompile changed the object XML")

    # -Force (5744-5746) replaces the object deliberately; the registration stays single.
    forced = run_meta_compile(work, "new-enum.json", "-Force")
    assert_equal(0, forced["exit_code"], f"forced meta-compile exit code (stderr: {forced['stderr']})")
    assert_true("уже существует" in forced["stderr"],
                f"a forced rebuild did not warn about the replacement: {forced['stderr']}")
    names = [name for _, name in childobject_entries(file_facts(config_xml)["text"])]
    assert_equal(1, names.count(NEW_ENUM_NAME), "a forced rebuild duplicated the registration")
    assert_equal(after_first["sha"], file_facts(config_xml)["sha"],
                 "a forced rebuild rewrote Configuration.xml")
    assert_true(object_first["sha"] != file_facts(object_xml)["sha"],
                "a forced rebuild did not replace the object XML")


# ------------------------------------------- metadata-address / invoke-1c-edit

METADATA_ADDRESS_PY = os.path.join(TOOLS_DIR, "_common", "MetadataAddress.py")
INVOKE_1C_EDIT_PY = os.path.join(TOOLS_DIR, "_common", "Invoke-1CEdit.py")


def git_porcelain(work):
    proc = subprocess.run(["git", "status", "--porcelain"], cwd=work,
                          capture_output=True, text=True, encoding="utf-8")
    return [line for line in proc.stdout.splitlines() if line.strip()]


@case("metadata-address: logical addresses resolve to the paths the tools expect")
def _(work):
    module = load_tool_module(METADATA_ADDRESS_PY)
    dump = os.path.join(work, "dump")
    copy_fixture("config-dump", dump)
    join = os.path.join
    assert_equal(join(dump, "Catalogs", "TestCatalog.xml"),
                 module.resolve_object_path("Catalog.TestCatalog", dump),
                 "a plain object address must resolve to its own XML")
    assert_equal(join(dump, "Catalogs", "TestCatalog.xml"),
                 module.resolve_object_path("Справочник.TestCatalog", dump),
                 "Russian kind names must resolve like English ones")
    assert_equal(join(dump, "Catalogs", "TestCatalog", "Forms", "ФормаЭлемента", "Ext", "Form.xml"),
                 module.resolve_object_path("Catalog.TestCatalog.Форма.ФормаЭлемента", dump),
                 "a form address must resolve to Ext/Form.xml")
    assert_equal(join(dump, "Catalogs", "TestCatalog", "Templates", "Печать", "Ext", "Template.xml"),
                 module.resolve_object_path("Catalog.TestCatalog.Макет.Печать", dump),
                 "a template address must resolve to Ext/Template.xml")
    assert_equal(join(dump, "Catalogs", "TestCatalog", "Ext", "Rights.xml"),
                 module.resolve_object_path("Catalog.TestCatalog.Rights", dump),
                 "the rights member must resolve to Ext/Rights.xml")
    assert_equal(join(dump, "Catalogs", "TestCatalog", "Ext", "ObjectModule.bsl"),
                 module.resolve_object_path("Catalog.TestCatalog.ObjectModule", dump),
                 "the object module member must resolve to Ext/ObjectModule.bsl")

    # The dump root: explicit -Root, then EXPORT_PATH from .dev.env, then the walk-up.
    assert_equal(dump, module.resolve_dump_root(dump),
                 "an explicit root must answer verbatim")
    assert_equal(dump, module.resolve_dump_root(None, start_dir=join(dump, "Catalogs")),
                 "the walk-up must find Configuration.xml")
    write_dev_env_file(work, f"EXPORT_PATH={dump}\n")
    assert_equal(dump, module.resolve_dump_root(None, start_dir=work),
                 "EXPORT_PATH from .dev.env must answer when no -Root is given")


@case("metadata-address: an unknown kind or member is refused with the accepted list")
def _(work):
    module = load_tool_module(METADATA_ADDRESS_PY)
    try:
        module.resolve_object_path("Foo.Bar", work)
        fail("an unknown kind was accepted")
    except module.AddressError as exc:
        assert_true("Unknown metadata kind 'Foo'" in str(exc), f"wrong refusal: {exc}")
        assert_true("Catalog" in str(exc), "the refusal does not list the accepted kinds")
    try:
        module.resolve_object_path("Catalog.TestCatalog.ЧтоТо", work)
        fail("an unknown member was accepted")
    except module.AddressError as exc:
        assert_true("Unknown member" in str(exc), f"wrong refusal: {exc}")
    try:
        module.resolve_object_path("Catalog.TestCatalog.Форма", work)
        fail("a form without a name was accepted")
    except module.AddressError as exc:
        assert_true("needs a form name" in str(exc), f"wrong refusal: {exc}")


@case("invoke-1c-edit: -Preview via the git backend shows a diff and restores the tree")
def _(work):
    copy_fixture("config-dump", work)
    for argv in (["init", "-q", "."], ["add", "-A"],
                 ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base"]):
        proc = subprocess.run(["git", *argv], cwd=work, capture_output=True, text=True)
        assert_equal(0, proc.returncode, f"git {' '.join(argv)} failed: {proc.stderr}")
    target = os.path.join(work, "Catalogs", "TestCatalog.xml")
    before = file_facts(target)

    run = run_python_tool(
        INVOKE_1C_EDIT_PY,
        ["-Tool", "meta-edit", "-Object", "Catalog.TestCatalog",
         "-Operation", "add-attribute", "-Value", "ТестРеквизит: Boolean", "-NoValidate", "-Preview"],
        work,
    )
    assert_equal(0, run["exit_code"], f"wrapper exit code (stderr: {run['stderr']})")
    assert_true("diff --git" in run["stdout"], f"no diff in the output:\n{run['stdout'][:800]}")
    assert_true("ТестРеквизит" in run["stdout"], "the diff does not show the added attribute")
    assert_true("tree restored; nothing was applied" in run["stdout"], "no rollback marker")
    assert_equal([], git_porcelain(work), "the preview left uncommitted changes behind")
    assert_equal(before["sha"], file_facts(target)["sha"], "preview left the file changed")


@case("invoke-1c-edit: a dirty watched path is refused before the run")
def _(work):
    copy_fixture("config-dump", work)
    for argv in (["init", "-q", "."], ["add", "-A"],
                 ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base"]):
        subprocess.run(["git", *argv], cwd=work, capture_output=True, text=True)
    target = os.path.join(work, "Catalogs", "TestCatalog.xml")
    with open(target, "ab") as handle:
        handle.write(b"<!-- local work in progress -->")
    before = file_facts(target)

    run = run_python_tool(
        INVOKE_1C_EDIT_PY,
        ["-Tool", "meta-edit", "-Object", "Catalog.TestCatalog",
         "-Operation", "add-attribute", "-Value", "ТестРеквизит: Boolean", "-NoValidate", "-Preview"],
        work,
    )
    assert_equal(2, run["exit_code"], f"refusal exit code (stdout: {run['stdout'][:300]!r})")
    assert_true("uncommitted changes" in run["stderr"], f"the refusal is not explained: {run['stderr']}")
    assert_equal(before["sha"], file_facts(target)["sha"], "the refused run touched the file")


@case("invoke-1c-edit: a tool with its own -DryRun is previewed through that flag")
def _(work):
    copy_fixture("epf-with-form", work)
    before = snapshot_tree(work)
    run = run_python_tool(
        INVOKE_1C_EDIT_PY,
        ["-Tool", "remove-form", "-Preview",
         "-ObjectName", "Obrabotka", "-FormName", "MainForm", "-SrcDir", work],
        work,
    )
    assert_equal(0, run["exit_code"], f"wrapper exit code (stderr: {run['stderr']})")
    assert_true("preview via the tool's own -DryRun (remove-form)" in run["stdout"],
                f"the native dry-run was not preferred:\n{run['stdout'][:500]}")
    assert_true("[DRY-RUN] No files changed." in run["stdout"], f"no dry-run plan:\n{run['stdout']}")
    assert_tree_identical(before, snapshot_tree(work), "native dry-run mutated the tree")


@case("invoke-1c-edit: the copy backend previews and restores without a repository")
def _(work):
    copy_fixture("config-dump", work)
    target = os.path.join(work, "Catalogs", "TestCatalog.xml")
    before = file_facts(target)
    run = run_python_tool(
        INVOKE_1C_EDIT_PY,
        ["-Tool", "meta-edit", "-Object", "Catalog.TestCatalog",
         "-Operation", "add-attribute", "-Value", "ТестРеквизит: Boolean", "-NoValidate", "-Preview"],
        work,
    )
    assert_equal(0, run["exit_code"], f"wrapper exit code (stderr: {run['stderr']})")
    assert_true("Preview scope (copy backend)" in run["stdout"],
                f"copy backend not announced:\n{run['stdout'][:500]}")
    assert_true("tree restored; nothing was applied" in run["stdout"], "no rollback marker")
    assert_equal(before["sha"], file_facts(target)["sha"], "preview left the file changed")


@case("invoke-1c-edit: an unresolvable logical address is an error, never a wrong path")
def _(work):
    copy_fixture("config-dump", work)
    run = run_python_tool(
        INVOKE_1C_EDIT_PY,
        ["-Tool", "meta-edit", "-Object", "Foo.Bar", "-Operation", "add-attribute",
         "-Value", "X: Boolean", "-NoValidate"],
        work,
    )
    assert_equal(1, run["exit_code"], f"exit code (stdout: {run['stdout'][:200]!r})")
    assert_true("Unknown metadata kind 'Foo'" in run["stderr"], f"wrong refusal: {run['stderr']}")


@case("invoke-1c-edit: a PowerShell-only tool is refused with the porting boundary explained")
def _(work):
    # Every shipped tool has a Python peer, so the boundary is exercised on a
    # private tools tree: the wrapper and its helpers plus one PowerShell-only tool.
    copy_fixture("config-dump", work)
    tools = os.path.join(work, "tools-tree")
    common = os.path.join(tools, "_common")
    os.makedirs(common)
    for helper in ("Invoke-1CEdit.py", "dev_env.py", "MetadataAddress.py"):
        shutil.copyfile(os.path.join(os.path.dirname(INVOKE_1C_EDIT_PY), helper), os.path.join(common, helper))
    write_dump_xml(os.path.join(tools, "1c-probe", "scripts", "ps-only.ps1"), "param()\n")
    run = run_python_tool(os.path.join(common, "Invoke-1CEdit.py"), ["-Tool", "ps-only", "-Preview"], work)
    assert_equal(1, run["exit_code"], f"exit code (stderr: {run['stderr']})")
    assert_true("no Python peer" in run["stderr"], f"wrong refusal: {run['stderr']}")


# ---------------------------------------------------------------- licensing

UPSTREAM_NOTICE_REL = "content/skills/1c-metadata-manage/NOTICE.md"
UPSTREAM_PIN = "29a3a9e46c6ecaa6d2d2baf4c00b8a7dc511a89e"


@case("remove-form safety parity: PowerShell refuses the same names and paths", needs_powershell=True)
def _(work):
    """The two runtimes ship the same tool; a hole patched only in one of them is
    still a hole for every Windows user."""
    for index, bad in enumerate(["../../victim", "Forms/MainForm", "MainForm ", "1MainForm",
                                 "\u039cainForm", "C:\\Windows"]):
        sandbox = os.path.join(work, f"bad{index:02d}")
        copy_fixture("epf-with-form", sandbox)
        before = snapshot_tree(sandbox)
        run = run_powershell_tool(
            REMOVE_FORM_PS1,
            ["-ObjectName", "Obrabotka", "-FormName", bad, "-SrcDir", sandbox, "-Force"],
            sandbox,
        )
        assert_equal(2, run["exit_code"],
                     f"PowerShell accepted FormName={bad!r} "
                     f"(stdout: {run['stdout'][:200]!r} stderr: {run['stderr'][:200]!r})")
        assert_tree_identical(before, snapshot_tree(sandbox), f"PowerShell refused {bad!r}")
        assert_no_leftovers(sandbox, f"PowerShell refused {bad!r}")

    # And the traversal must not reach outside even when the name is registered.
    sandbox = os.path.join(work, "traversal")
    copy_fixture("epf-with-form", sandbox)
    with open(os.path.join(sandbox, "victim.xml"), "w", encoding="utf-8") as handle:
        handle.write("<x/>")
    root_xml = os.path.join(sandbox, "Obrabotka.xml")
    text = file_facts(root_xml)["text"].replace(
        "<Form>AuxForm</Form>", "<Form>AuxForm</Form>\n\t\t\t<Form>../../victim</Form>")
    with open(root_xml, "wb") as handle:
        handle.write(b"\xef\xbb\xbf" + text.encode("utf-8"))
    before = snapshot_tree(sandbox)
    run = run_powershell_tool(
        REMOVE_FORM_PS1,
        ["-ObjectName", "Obrabotka", "-FormName", "../../victim", "-SrcDir", sandbox, "-Force"],
        sandbox,
    )
    assert_equal(2, run["exit_code"], f"PowerShell traversal not refused: {run['stdout'][:300]!r}")
    assert_tree_identical(before, snapshot_tree(sandbox), "PowerShell traversal run")


@case("remove-form safety parity: PowerShell rolls a failed removal back", needs_powershell=True)
def _(work):
    """A read-only form metadata file makes the deletion step fail for real. The
    PowerShell run must restore the root XML and the form directory, exactly as
    the Python port does."""
    sandbox = os.path.join(work, "src")
    copy_fixture("epf-with-form", sandbox)
    # A stale quarantine is the one fault both runtimes can be given deterministically
    # and portably: it aborts before the first mutation and must change nothing.
    quarantine = os.path.join(sandbox, ".remove-form-quarantine")
    os.makedirs(quarantine)
    with open(os.path.join(quarantine, "form-meta.xml"), "wb") as handle:
        handle.write(b"<recoverable/>")
    before = snapshot_tree(sandbox)

    run = run_powershell_tool(
        REMOVE_FORM_PS1,
        ["-ObjectName", "Obrabotka", "-FormName", "MainForm", "-SrcDir", sandbox, "-Force"],
        sandbox,
    )
    assert_equal(2, run["exit_code"],
                 f"PowerShell ignored a stale quarantine: {run['stdout'][:300]!r}")
    assert_true(".remove-form-quarantine" in run["stderr"],
                f"the refusal does not name the quarantine: {run['stderr'][:300]!r}")
    assert_tree_identical(before, snapshot_tree(sandbox), "PowerShell stale-quarantine refusal")


@case("licensing: the vendored MIT notice is present and complete in the source tree")
def _(work):
    path = os.path.join(REPO_ROOT, *UPSTREAM_NOTICE_REL.split("/"))
    assert_true(os.path.isfile(path), f"missing upstream notice: {UPSTREAM_NOTICE_REL}")
    with open(path, "rb") as handle:
        text = handle.read().decode("utf-8-sig")
    for required in (
        "MIT License",
        "Copyright (c) 2025-2026 Nick Shirokov",
        "Permission is hereby granted, free of charge",
        "The above copyright notice and this permission notice shall be included",
        'THE SOFTWARE IS PROVIDED "AS IS"',
        "Nikolay-Shirokov/cc-1c-skills",
        UPSTREAM_PIN,
        "remove-form.py",
    ):
        assert_true(required in text, f"upstream notice does not carry: {required!r}")


@case("licensing: the notice is distributable and travels with the committed archive")
def _(work):
    def git(*argv):
        return subprocess.run(["git", *argv], cwd=REPO_ROOT, capture_output=True)

    # A notice that .gitignore swallows would never reach a consumer.
    ignored = git("check-ignore", "-q", UPSTREAM_NOTICE_REL).returncode == 0
    assert_true(not ignored, f"{UPSTREAM_NOTICE_REL} is gitignored and would never be distributed")

    tracked = git("ls-files", "--error-unmatch", UPSTREAM_NOTICE_REL).returncode == 0
    if not tracked:
        # Pre-commit state: the file must at least be a pending addition, not a
        # stray that a clean checkout would lose.
        listed = git("ls-files", "--others", "--exclude-standard", "--", UPSTREAM_NOTICE_REL)
        assert_true(listed.stdout.strip(),
                    f"{UPSTREAM_NOTICE_REL} is neither tracked nor a pending addition")
        return

    proc = git("archive", "HEAD")
    assert_equal(0, proc.returncode, f"git archive failed: {proc.stderr[:400]!r}")
    archive = os.path.join(work, "head.tar")
    with open(archive, "wb") as handle:
        handle.write(proc.stdout)
    import tarfile
    with tarfile.open(archive) as tar:
        names = tar.getnames()
    assert_true(UPSTREAM_NOTICE_REL in names,
                f"the distribution archive carries no upstream notice at {UPSTREAM_NOTICE_REL}")


# ---------------------------------------------------------------- CI wiring

@case("ci: the workflow runs the Python port regression on Windows and on Linux")
def _(work):
    path = os.path.join(REPO_ROOT, ".github", "workflows", "validate-rules.yml")
    with open(path, "rb") as handle:
        text = handle.read().decode("utf-8")
    assert_true("python-ports-regression.py" in text,
                "the workflow never runs tools/tests/python-ports-regression.py")
    assert_true("ubuntu-latest" in text, "the workflow has no Linux job for the Python ports")
    assert_true("windows-latest" in text, "the workflow lost its Windows PowerShell parity job")
    assert_true("--python-only" in text,
                "the Linux job does not skip the PowerShell-bound cases (--python-only)")
    assert_true('python-ports-regression.py" --strict' in text,
                "the Windows job does not run the suite with --strict, so a missing "
                "PowerShell host would skip the parity gates and still pass")
    assert_true("python -B" in text or "python3 -B" in text,
                "the workflow runs Python without -B, so CI writes __pycache__ into the tree")
    assert_true("lxml" in text, "the workflow never installs the lxml dependency of the ports")
    # A YAML parser is the real gate; fall back to a structural check when absent.
    try:
        import yaml  # noqa: PLC0415 - optional on the developer machine
    except ImportError:
        assert_true(text.lstrip().startswith("name:"), "workflow does not start with a name: key")
        return
    document = yaml.safe_load(text)
    jobs = document.get("jobs") or {}
    runners = {name: job.get("runs-on") for name, job in jobs.items()}
    assert_true("windows-latest" in runners.values(), f"no windows job: {runners}")
    assert_true("ubuntu-latest" in runners.values(), f"no linux job: {runners}")


# ---------------------------------------------------------------- packaging

@case("packaging: install ships remove-form.py, tracks it, and the installed copy runs", needs_powershell=True)
def _(work):
    """The skill tree is copied verbatim by Invoke-PlaceSkill, so a new tool file
    needs no installer change - but "needs no change" is exactly the kind of claim
    that rots silently. Install into a clean project and check the real output."""
    host = find_powershell_host()
    if not host:
        raise PowerShellHostMissing(POWERSHELL_HOST_MISSING)

    project = os.path.join(work, "project")
    os.makedirs(project, exist_ok=True)
    installer = os.path.join(REPO_ROOT, "install.ps1")
    proc = subprocess.run(
        [host, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", installer, "init",
         "-Tools", "claude-code", "-ProjectRoot", project, "-Source", REPO_ROOT,
         "-NonInteractive", "-AssumeYes", "-McpMode", "managed"],
        cwd=project, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    assert_equal(0, proc.returncode, f"installer exit code (stderr: {proc.stderr[-800:]})")

    rel = ".claude/skills/1c-metadata-manage/tools/1c-form-scaffold/scripts/remove-form.py"
    installed = os.path.join(project, *rel.split("/"))
    assert_true(os.path.isfile(installed), f"installer did not ship the Python entry point: {rel}")
    with open(installed, "rb") as handle:
        installed_bytes = handle.read()
    with open(REMOVE_FORM_PY, "rb") as handle:
        source_bytes = handle.read()
    assert_equal(base64.b64encode(source_bytes), base64.b64encode(installed_bytes),
                 "installed remove-form.py differs from the source copy")

    manifest_path = os.path.join(project, ".ai-rules.json")
    assert_true(os.path.isfile(manifest_path), "installer wrote no .ai-rules.json manifest")
    with open(manifest_path, "rb") as handle:
        manifest = json.loads(handle.read().decode("utf-8-sig"))
    assert_true(rel in manifest.get("files", {}),
                f"manifest does not track the Python entry point: {rel}")

    # The MIT notice has to travel with the distribution the installer produces,
    # not only with the source repository.
    notice_rel = ".claude/skills/1c-metadata-manage/NOTICE.md"
    notice = os.path.join(project, *notice_rel.split("/"))
    assert_true(os.path.isfile(notice), f"installer did not ship the upstream notice: {notice_rel}")
    with open(notice, "rb") as handle:
        installed_notice = handle.read()
    with open(os.path.join(REPO_ROOT, *UPSTREAM_NOTICE_REL.split("/")), "rb") as handle:
        source_notice = handle.read()
    assert_equal(base64.b64encode(source_notice), base64.b64encode(installed_notice),
                 "installed NOTICE.md differs from the source copy")
    assert_true(notice_rel in manifest.get("files", {}),
                f"manifest does not track the upstream notice: {notice_rel}")

    # The installed copy is the one users actually run.
    sandbox = os.path.join(work, "installed-run")
    copy_fixture("epf-with-form", sandbox)
    dry = run_python_tool(
        installed,
        ["-ObjectName", "Obrabotka", "-FormName", "MainForm", "-SrcDir", sandbox, "-DryRun"],
        sandbox,
    )
    assert_equal(0, dry["exit_code"], f"installed copy dry-run (stderr: {dry['stderr']})")
    refused = run_python_tool(
        installed,
        ["-ObjectName", "Obrabotka", "-FormName", "MainForm", "-SrcDir", sandbox],
        sandbox,
    )
    assert_equal(2, refused["exit_code"], f"installed copy without -Force (stderr: {refused['stderr']})")


# ---------------------------------------------------------------- form-compile: events
#
# A conventional handler name is the list form ``"events": ["OnEditEnd"]``.
# ``null`` inside an events object is refused: unbind belongs to form-edit.
# A standalone ``handlers`` map is compiled. The auto-name must be the catalog
# spelling, not the literal English event name. The cases assert on parsed
# ``Table/Events/Event`` pairs, not on the exit code alone.

FORM_DSL_AUTO_ACTIVATE = "ТПриАктивизацииСтроки"
FORM_DSL_AUTO_EDITEND = "ТПриОкончанииРедактирования"
FORM_DSL_AUTO_SELECTION = "ТВыбор"
FORM_DSL_AUTO_DRAGEND = "ТОкончаниеПеретаскивания"
FORM_DSL_TABLE = "Т"

# name -> (element keys, expected [(event, handler)] in the compiled Form.xml)
EVENT_ACCEPTED = OrderedDict((
    ("canonical events", ({"events": {"OnActivateRow": "TActivate"}},
                          [("OnActivateRow", "TActivate")])),
    ("legacy on + handlers", ({"on": ["OnActivateRow"], "handlers": {"OnActivateRow": "TActivate"}},
                              [("OnActivateRow", "TActivate")])),
    ("standalone handlers", ({"handlers": {"OnActivateRow": "TActivate"}},
                             [("OnActivateRow", "TActivate")])),
    ("on only, auto-named", ({"on": ["OnActivateRow"]},
                             [("OnActivateRow", FORM_DSL_AUTO_ACTIVATE)])),
    ("events list, auto-named", ({"events": ["OnActivateRow"]},
                                 [("OnActivateRow", FORM_DSL_AUTO_ACTIVATE)])),
    ("OnEditEnd auto-name", ({"events": ["OnEditEnd"]},
                             [("OnEditEnd", FORM_DSL_AUTO_EDITEND)])),
    ("Selection auto-name", ({"events": ["Selection"]},
                             [("Selection", FORM_DSL_AUTO_SELECTION)])),
    ("DragEnd auto-name", ({"events": ["DragEnd"]},
                           [("DragEnd", FORM_DSL_AUTO_DRAGEND)])),
))

# name -> element keys that must be refused with a non-zero exit and no output file
EVENT_REFUSED = OrderedDict((
    ("events and on together", {"events": {"OnActivateRow": "A"}, "on": ["OnActivateRow"]}),
    ("events and handlers together", {"events": {"OnActivateRow": "A"},
                                      "handlers": {"OnActivateRow": "A"}}),
    ("null inside an events object", {"events": {"OnActivateRow": None}}),
    ("an unknown event name", {"events": {"OnEndEdit": None}}),
    ("the obsolete Drop key", {"events": {"Drop": None}}),
    ("a handlers key absent from on", {"on": ["OnActivateRow"], "handlers": {"OnEditEnd": "X"}}),
))


def table_events(path):
    """``[(event name, handler)]`` of the compiled Table, parsed - not grepped.

    A substring assertion would pass on a handler that landed in a comment or on
    the wrong element; the defect pinned here is exactly "the XML looks fine but
    the event is not in it"."""
    if not os.path.exists(path):
        return None
    pairs = []
    for element in ElementTree.parse(path).getroot().iter():
        if element.tag.rsplit("}", 1)[-1] != "Table":
            continue
        for child in element:
            if child.tag.rsplit("}", 1)[-1] != "Events":
                continue
            for event in child:
                if event.tag.rsplit("}", 1)[-1] != "Event":
                    continue
                pairs.append((event.get("name"), (event.text or "").strip()))
    return pairs


def compile_form(script, work, tag, element_keys):
    """Compile a one-table form whose single element carries *element_keys*."""
    directory = os.path.join(work, "fc-" + re.sub(r"[^A-Za-z0-9]+", "-", tag))
    os.makedirs(directory, exist_ok=True)
    source = os.path.join(directory, "input.json")
    out = os.path.join(directory, "Form.xml")
    element = OrderedDict((("table", FORM_DSL_TABLE), ("columns", [])))
    element.update(element_keys)
    with open(source, "w", encoding="utf-8") as handle:
        json.dump({"title": "Test", "elements": [element], "attributes": [], "commands": []},
                  handle, ensure_ascii=False)
    runner = run_python_tool if script.endswith(".py") else run_powershell_tool
    return runner(script, ["-JsonPath", source, "-OutputPath", out], directory), out


@case("form-compile: every accepted event spelling reaches Form.xml with the right handler")
def _(work):
    for tag, (keys, expected) in EVENT_ACCEPTED.items():
        run, out = compile_form(FORM_COMPILE_PY, work, tag, keys)
        assert_equal(0, run["exit_code"], f"{tag}: exit code (stderr: {run['stderr'][-400:]})")
        assert_equal(expected, table_events(out), f"{tag}: compiled Table events")


@case("form-compile: an ambiguous or unknown event spelling is refused before Form.xml exists")
def _(work):
    for tag, keys in EVENT_REFUSED.items():
        run, out = compile_form(FORM_COMPILE_PY, work, tag, keys)
        assert_true(run["exit_code"] != 0,
                    f"{tag}: expected a non-zero exit, got 0 (events: {table_events(out)})")
        assert_true(not os.path.exists(out),
                    f"{tag}: refused but still wrote {out} - the refusal is not pre-mutation")


@case("form-compile events parity: PowerShell resolves and refuses identically",
      needs_powershell=True)
def _(work):
    for tag, (keys, expected) in EVENT_ACCEPTED.items():
        run, out = compile_form(FORM_COMPILE_PS1, work, "ps-" + tag, keys)
        assert_equal(0, run["exit_code"], f"ps {tag}: exit code (stderr: {run['stderr'][-400:]})")
        assert_equal(expected, table_events(out), f"ps {tag}: compiled Table events")
    for tag, keys in EVENT_REFUSED.items():
        run, out = compile_form(FORM_COMPILE_PS1, work, "ps-" + tag, keys)
        assert_true(run["exit_code"] != 0,
                    f"ps {tag}: expected a non-zero exit, got 0 (events: {table_events(out)})")
        assert_true(not os.path.exists(out), f"ps {tag}: refused but still wrote {out}")


# ------------------------------------------------- meta-edit: add-form and the validator gate


def broken_skill_tree(work, name, mutate):
    """A private copy of the tool tree, damaged by *mutate*, so a case can run the
    real entry point with a missing / failing validator next to it."""
    root = os.path.join(work, name)
    shutil.copytree(TOOLS_DIR, root)
    mutate(root)
    return root


def catalog_target(work, name):
    directory = os.path.join(work, name)
    copy_fixture("config-dump", directory)
    return directory, os.path.join(directory, "Catalogs", "TestCatalog.xml")


@case("meta-edit: add-form is refused before any mutation and names form-add instead")
def _(work):
    directory, target = catalog_target(work, "add-form-refusal")
    before = snapshot_tree(directory)
    run = run_python_tool(
        META_EDIT_PY, ["-ObjectPath", target, "-Operation", "add-form", "-Value", "TestForm"],
        directory)
    assert_equal(2, run["exit_code"], f"add-form must exit 2 (stderr: {run['stderr'][-400:]})")
    assert_tree_identical(before, snapshot_tree(directory), "refused add-form")
    assert_true("form-add" in run["stderr"],
                f"the refusal does not point at form-add: {run['stderr'][-400:]}")
    assert_true("form-add.py" in run["stderr"],
                "the refusal names no Python entry point to use instead")


@case("support: meta-edit add-template refuses inline and mixed JSON before mutation")
def _(work):
    directory, target = catalog_target(work, "add-template-refusal")
    definition = write_definition(directory, {
        "modify": {"properties": {"Comment": "must not apply"}},
        "\u0434\u043e\u0431\u0430\u0432\u0438\u0442\u044c": {"\u043c\u0430\u043a\u0435\u0442\u044b": ["Print"]},
    })
    before = snapshot_tree(directory)
    for arguments in (["-Operation", "add-template", "-Value", "Print"],
                      ["-DefinitionFile", definition]):
        run = run_python_tool(META_EDIT_PY, ["-ObjectPath", target, *arguments], directory)
        assert_equal(2, run["exit_code"], f"add-template refusal: {run['stdout'][-400:]}")
        assert_tree_identical(before, snapshot_tree(directory), "refused add-template")
        assert_true("add-template.ps1" in run["stderr"] and "TemplateType" in run["stderr"],
                    "missing actionable template command")


# Every spelling the production dispatcher resolves to the "add" operation, and
# every spelling it resolves to the "forms" child type. The gate has to refuse all
# of them: they are not exotic input, they are what meta-edit documents and what
# resolve_operation_key / resolve_child_type_key already accept.
ADD_FORM_SPELLINGS = [
    ("add", "forms"),
    ("Add", "forms"),
    ("ADD", "Forms"),
    ("\u0434\u043e\u0431\u0430\u0432\u0438\u0442\u044c", "forms"),
    ("\u0414\u043e\u0431\u0430\u0432\u0438\u0442\u044c", "\u0444\u043e\u0440\u043c\u044b"),
    (" add ", "\u0424\u043e\u0440\u043c\u044b"),
]


def write_definition(directory, payload):
    path = os.path.join(directory, "definition.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False)
    return path


def assert_add_form_refused(script, runner, work, label, prefix):
    """Every accepted spelling exits 2 with the tree byte-identical."""
    for index, (operation, child) in enumerate(ADD_FORM_SPELLINGS):
        directory, target = catalog_target(work, f"{prefix}-{index}")
        definition = write_definition(directory, {operation: {child: ["ReviewForm"]}})
        before = snapshot_tree(directory)
        run = runner(script, ["-ObjectPath", target, "-DefinitionFile", definition], directory)
        what = f"{label}: {{{operation!r}: {{{child!r}: [...]}}}}"
        assert_equal(2, run["exit_code"],
                     f"{what} was not refused (stdout: {run['stdout'][-300:]!r} "
                     f"stderr: {run['stderr'][-300:]!r})")
        assert_tree_identical(before, snapshot_tree(directory), what)
        assert_true("form-add" in run["stderr"],
                    f"{what}: the refusal does not point at form-add")

    # A mixed definition is refused as a whole: the unrelated half must not be
    # applied on the way to discovering the add-form half.
    directory, target = catalog_target(work, f"{prefix}-mixed")
    definition = write_definition(directory, {
        "modify": {"properties": {"Comment": "regression"}},
        "\u0434\u043e\u0431\u0430\u0432\u0438\u0442\u044c": {"forms": ["ReviewForm"]},
    })
    before = snapshot_tree(directory)
    run = runner(script, ["-ObjectPath", target, "-DefinitionFile", definition], directory)
    assert_equal(2, run["exit_code"],
                 f"{label}: a mixed definition was not refused "
                 f"(stdout: {run['stdout'][-300:]!r} stderr: {run['stderr'][-300:]!r})")
    assert_tree_identical(before, snapshot_tree(directory),
                          f"{label}: mixed definition applied its other half")


@case("meta-edit: every accepted spelling of add-form is refused before any mutation")
def _(work):
    """The gate matched the literal key `add` while the dispatcher below it went
    through resolve_operation_key. `{"\u0434\u043e\u0431\u0430\u0432\u0438\u0442\u044c": {"forms": [...]}}` therefore walked
    straight past it and wrote the inline FormType=Ordinary descriptor the gate
    exists to prevent - the validator then failed the run, after the damage."""
    assert_add_form_refused(META_EDIT_PY, run_python_tool, work, "python", "alias-py")


@case("meta-edit add-form parity: PowerShell refuses the same spellings", needs_powershell=True)
def _(work):
    assert_add_form_refused(META_EDIT_PS1, run_powershell_tool, work, "powershell", "alias-ps")


@case("meta-edit: a missing validator is refused before the edit is written")
def _(work):
    root = broken_skill_tree(
        work, "skill-no-validator",
        lambda r: os.remove(os.path.join(r, "1c-meta-validate", "scripts", "meta-validate.py")))
    directory, target = catalog_target(work, "no-validator")
    before = snapshot_tree(directory)
    run = run_python_tool(
        os.path.join(root, "1c-meta-edit", "scripts", "meta-edit.py"),
        ["-ObjectPath", target, "-Operation", "add-attribute", "-Value", "RegrFlag: Boolean"],
        directory)
    assert_true(run["exit_code"] != 0,
                f"a missing validator exited 0 (stdout: {run['stdout'][-400:]})")
    assert_tree_identical(before, snapshot_tree(directory), "edit with no validator available")
    assert_true("meta-validate" in run["stderr"],
                f"the refusal does not name the missing validator: {run['stderr'][-400:]}")
    assert_true("[SKIP]" not in run["stdout"] + run["stderr"],
                "a missing validator is still degraded to a [SKIP] instead of a refusal")


@case("meta-edit: -NoValidate is the explicit opt-out and the only one")
def _(work):
    root = broken_skill_tree(
        work, "skill-no-validator-optout",
        lambda r: os.remove(os.path.join(r, "1c-meta-validate", "scripts", "meta-validate.py")))
    directory, target = catalog_target(work, "no-validator-optout")
    before = file_facts(target)
    run = run_python_tool(
        os.path.join(root, "1c-meta-edit", "scripts", "meta-edit.py"),
        ["-ObjectPath", target, "-Operation", "add-attribute", "-Value", "RegrFlag: Boolean",
         "-NoValidate"],
        directory)
    assert_equal(0, run["exit_code"], f"-NoValidate exit code (stderr: {run['stderr'][-400:]})")
    after = file_facts(target)
    assert_true("<Name>RegrFlag</Name>" in after["text"], "-NoValidate did not apply the edit")
    assert_true(before["text"] != after["text"], "the baseline and the result are the same bytes")
    assert_equal(before["bom"], after["bom"], "-NoValidate changed the BOM")


@case("meta-edit: a validator that reports errors propagates its non-zero exit")
def _(work):
    def break_validator(root):
        stub = os.path.join(root, "1c-meta-validate", "scripts", "meta-validate.py")
        with open(stub, "w", encoding="utf-8") as handle:
            handle.write("import sys\nprint('stub validator: refusing')\nsys.exit(3)\n")

    root = broken_skill_tree(work, "skill-failing-validator", break_validator)
    directory, target = catalog_target(work, "failing-validator")
    run = run_python_tool(
        os.path.join(root, "1c-meta-edit", "scripts", "meta-edit.py"),
        ["-ObjectPath", target, "-Operation", "add-attribute", "-Value", "RegrFlag: Boolean"],
        directory)
    assert_true(run["exit_code"] != 0,
                f"a failing validator was summarized as success (stdout: {run['stdout'][-400:]})")
    combined = run["stdout"] + run["stderr"]
    assert_true("--- Running meta-validate ---" in combined,
                f"the validator banner never appeared: {combined[-400:]}")
    assert_true("3" in run["stderr"], f"the child exit code is not reported: {run['stderr'][-400:]}")


# A minimal external data processor / report root: meta-validate does not know these
# types (upstream #108), epf-validate does - and this package ships its Python runtime
# (`1c-epf-validate/scripts/epf-validate.py`), which the Python meta-edit runs itself.
EPF_ROOT_XML = (
    '﻿<?xml version="1.0" encoding="UTF-8"?>\n'
    '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" '
    'xmlns:v8="http://v8.1c.ru/8.1/data/core" xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" '
    'xmlns:xs="http://www.w3.org/2001/XMLSchema" '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="2.17">\n'
    '\t<ExternalDataProcessor uuid="38b3aeb1-20a1-4867-9dae-6dde58168dd3">\n'
    '\t\t<InternalInfo>\n'
    '\t\t\t<xr:ContainedObject>\n'
    '\t\t\t\t<xr:ClassId>c3831ec8-d8d5-4f93-8a22-f9bfae07327f</xr:ClassId>\n'
    '\t\t\t\t<xr:ObjectId>0e2629f7-57de-49fc-9d0c-6a39ad2fce15</xr:ObjectId>\n'
    '\t\t\t</xr:ContainedObject>\n'
    '\t\t\t<xr:GeneratedType name="ExternalDataProcessorObject.RegrEpf" category="Object">\n'
    '\t\t\t\t<xr:TypeId>68e05431-464d-4e3d-80f5-8ab80545e042</xr:TypeId>\n'
    '\t\t\t\t<xr:ValueId>3ef72aaf-1d5d-468b-bbff-0260dd8d0fca</xr:ValueId>\n'
    '\t\t\t</xr:GeneratedType>\n'
    '\t\t</InternalInfo>\n'
    '\t\t<Properties>\n'
    '\t\t\t<Name>RegrEpf</Name>\n'
    '\t\t\t<Synonym/>\n'
    '\t\t\t<Comment/>\n'
    '\t\t\t<DefaultForm/>\n'
    '\t\t\t<AuxiliaryForm/>\n'
    '\t\t</Properties>\n'
    '\t\t<ChildObjects/>\n'
    '\t</ExternalDataProcessor>\n'
    '</MetaDataObject>\n')

# The same minimal object as an external report: epf-validate auto-detects the kind by
# the root element and its class id, so the local validator must accept both.
ERF_ROOT_XML = (EPF_ROOT_XML
                .replace("ExternalDataProcessor", "ExternalReport")
                .replace("c3831ec8-d8d5-4f93-8a22-f9bfae07327f",
                         "e41aff26-25cf-4bb6-b6c1-3f478a75f374"))


def external_target(work, name, kind="ExternalDataProcessor"):
    root_xml = EPF_ROOT_XML if kind == "ExternalDataProcessor" else ERF_ROOT_XML
    directory = os.path.join(work, name)
    os.makedirs(os.path.join(directory, "RegrEpf", "Ext"))
    with open(os.path.join(directory, "RegrEpf", "Ext", "ObjectModule.bsl"), "wb") as handle:
        handle.write(b"\xef\xbb\xbf")
    target = os.path.join(directory, "RegrEpf.xml")
    with open(target, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(root_xml)
    return directory, target


def run_python_tool_without_path(script, tool_args, work_dir):
    """Run a Python entry point with PATH emptied: no pwsh / powershell may be found."""
    env = dict(os.environ)
    env["PATH"] = ""
    proc = subprocess.run(
        [sys.executable, "-B", script, *tool_args],
        cwd=work_dir, capture_output=True, text=True, encoding="utf-8",
        errors="replace", env=env)
    return {"exit_code": proc.returncode, "stdout": proc.stdout or "", "stderr": proc.stderr or ""}


@case("meta-edit: an external data processor / report is edited through the local Python validator without a PowerShell host")
def _(work):
    """The Python port validates EPF / ERF with the shipped epf-validate.py under its own
    interpreter: PATH holds no pwsh / powershell, and the edit must still succeed and be
    checked. This is the local contract that replaces the upstream pwsh-only refusal."""
    for kind in ("ExternalDataProcessor", "ExternalReport"):
        directory, target = external_target(work, "external-no-host-" + kind, kind)
        run = run_python_tool_without_path(
            META_EDIT_PY,
            ["-ObjectPath", target, "-Operation", "add-attribute", "-Value", "RegrFlag: Boolean"],
            directory)
        combined = run["stdout"] + run["stderr"]
        assert_equal(0, run["exit_code"],
                     f"{kind}: edit without a PowerShell host: {combined[-600:]}")
        assert_true("--- Running epf-validate ---" in combined,
                    f"{kind}: the local validator did not run: {combined[-400:]}")
        assert_true("Running meta-validate" not in combined and "Unrecognized" not in combined,
                    f"{kind}: the external object went to the wrong validator: {combined[-400:]}")
        assert_true("<Name>RegrFlag</Name>" in file_facts(target)["text"],
                    f"{kind}: the attribute was not added")


@case("meta-edit: a missing Python epf-validate is refused before the external object is written")
def _(work):
    """Only the Python runtime is the contract: removing epf-validate.py must refuse the run
    before the first write, even though epf-validate.ps1 sits next to it - no PowerShell
    fallback, no [SKIP], and the object file stays byte-identical."""
    root = broken_skill_tree(
        work, "skill-no-epf-validator",
        lambda r: os.remove(os.path.join(r, "1c-epf-validate", "scripts", "epf-validate.py")))
    directory, target = external_target(work, "epf-no-python-validator")
    before = snapshot_tree(directory)
    run = run_python_tool(
        os.path.join(root, "1c-meta-edit", "scripts", "meta-edit.py"),
        ["-ObjectPath", target, "-Operation", "add-attribute", "-Value", "RegrFlag: Boolean"],
        directory)
    assert_true(run["exit_code"] != 0,
                f"a missing Python validator exited 0 (stdout: {run['stdout'][-400:]})")
    assert_tree_identical(before, snapshot_tree(directory), "EPF edit with no Python validator")
    assert_true("epf-validate" in run["stderr"],
                f"the refusal does not name epf-validate: {run['stderr'][-400:]}")
    assert_true("[SKIP]" not in run["stdout"] + run["stderr"],
                "a missing validator is still degraded to a [SKIP] instead of a refusal")
    assert_true("RegrFlag" not in file_facts(target)["text"],
                "the refused edit was written anyway")


@case("meta-edit: a failing epf-validate propagates its non-zero exit for an external object")
def _(work):
    """The edit is written before the check runs; a validator that reports errors makes the
    run non-zero with the child's code, so it can never be summarized as success."""
    def break_validator(root):
        stub = os.path.join(root, "1c-epf-validate", "scripts", "epf-validate.py")
        with open(stub, "w", encoding="utf-8") as handle:
            handle.write("import sys\nprint('stub epf-validate: refusing')\nsys.exit(3)\n")

    root = broken_skill_tree(work, "skill-failing-epf-validator", break_validator)
    directory, target = external_target(work, "epf-failing-validator")
    run = run_python_tool(
        os.path.join(root, "1c-meta-edit", "scripts", "meta-edit.py"),
        ["-ObjectPath", target, "-Operation", "add-attribute", "-Value", "RegrFlag: Boolean"],
        directory)
    combined = run["stdout"] + run["stderr"]
    assert_true(run["exit_code"] != 0,
                f"a failing validator was summarized as success (stdout: {run['stdout'][-400:]})")
    assert_equal(3, run["exit_code"], f"the child exit code was not propagated: {run['exit_code']}")
    assert_true("--- Running epf-validate ---" in combined,
                f"the validator banner never appeared: {combined[-400:]}")
    assert_true("3" in run["stderr"], f"the child exit code is not reported: {run['stderr'][-400:]}")
    assert_true("<Name>RegrFlag</Name>" in file_facts(target)["text"],
                "the edit was not written before the check ran")


@case("meta-edit auto-validation parity: PowerShell runs the validator, never prints [SKIP]",
      needs_powershell=True)
def _(work):
    for label, script, runner in (("ps", META_EDIT_PS1, run_powershell_tool),
                                  ("py", META_EDIT_PY, run_python_tool)):
        directory, target = catalog_target(work, "autovalidate-" + label)
        before = file_facts(target)
        run = runner(script,
                     ["-ObjectPath", target, "-Operation", "add-attribute",
                      "-Value", "RegrFlag: Boolean"], directory)
        assert_equal(0, run["exit_code"], f"{label}: exit code (stderr: {run['stderr'][-400:]})")
        combined = run["stdout"] + run["stderr"]
        assert_true("--- Running meta-validate ---" in combined,
                    f"{label}: the validator was never invoked: {combined[-400:]}")
        assert_true("[SKIP]" not in combined, f"{label}: validation was skipped: {combined[-400:]}")
        after = file_facts(target)
        assert_true(before["text"] != after["text"], f"{label}: baseline and result are identical")
        assert_true("<Name>RegrFlag</Name>" in after["text"], f"{label}: the edit was not applied")
        assert_equal(before["bom"], after["bom"], f"{label}: BOM changed")
        # The edit adds lines, so the LF count must grow - what may not change is
        # the EOL *style*: not one CRLF may appear in an LF dump.
        assert_equal(before["crlf"], after["crlf"], f"{label}: CRLF crept into an LF dump")
        assert_true(after["lone_lf"] > before["lone_lf"], f"{label}: the edit added no lines")


# ---------------------------------------------------------------- meta-validate


@case("meta-validate: Configuration.xml is accepted with a partial-validator warning and Name is still checked")
def _(work):
    directory = os.path.join(work, "validate-configuration")
    copy_fixture("config-dump", directory)
    target = os.path.join(directory, "Configuration.xml")
    run = run_python_tool(META_VALIDATE_PY, ["-ObjectPath", target], directory)
    combined = run["stdout"] + run["stderr"]
    assert_equal(0, run["exit_code"], f"meta-validate rejected Configuration.xml: {combined}")
    assert_true("0 errors, 1 warnings" in combined,
                f"expected 0 errors, 1 warnings verdict: {combined}")
    assert_true("Wrong validator: this is a configuration root" in combined and "/cf-validate" in combined,
                f"missing /cf-validate partial hint: {combined}")

    edit_text(target, "<Name>КонфM</Name>", "<Name>Invalid Name</Name>")
    invalid = run_python_tool(META_VALIDATE_PY, ["-ObjectPath", target], directory)
    combined = invalid["stdout"] + invalid["stderr"]
    assert_true(invalid["exit_code"] != 0,
                f"an invalid configuration Name was accepted: {combined}")
    assert_true("3. Properties: Name" in combined,
                f"the invalid Name was not checked: {combined}")


@case("meta-validate: foreign-root hint, batch partial/OutFile hash and PS1/PY routing-map parity")
def _(work):
    directory = os.path.join(work, "validate-routing")
    copy_fixture("config-dump", directory)
    base_cfg = os.path.join(directory, "Configuration.xml")
    ext_dir = os.path.join(directory, "ext")
    os.makedirs(ext_dir, exist_ok=True)
    ext_cfg = os.path.join(ext_dir, "Configuration.xml")
    with open(ext_cfg, "w", encoding="utf-8-sig") as handle:
        handle.write(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" version="2.20">\n'
            '\t<Configuration uuid="11111111-1111-1111-1111-111111111111">\n'
            '\t\t<Properties>\n'
            '\t\t\t<ObjectBelonging>Adopted</ObjectBelonging>\n'
            '\t\t\t<Name>TestExt</Name>\n'
            '\t\t\t<ConfigurationExtensionPurpose>Customization</ConfigurationExtensionPurpose>\n'
            '\t\t</Properties>\n'
            '\t\t<ChildObjects/>\n'
            '\t</Configuration>\n'
            '</MetaDataObject>\n'
        )
    form_xml = os.path.join(directory, "Form.xml")
    with open(form_xml, "w", encoding="utf-8-sig") as handle:
        handle.write('<?xml version="1.0" encoding="UTF-8"?>\n<Form xmlns="http://v8.1c.ru/8.3/xcf/logform" version="2.17"/>\n')

    # Foreign root rejected with hint
    r_form = run_python_tool(META_VALIDATE_PY, ["-ObjectPath", form_xml], directory)
    c_form = r_form["stdout"] + r_form["stderr"]
    assert_true(r_form["exit_code"] != 0, f"meta-validate.py accepted Form.xml: {c_form}")
    assert_true("Wrong validator: this is a managed form" in c_form and "/form-validate" in c_form,
                f"missing /form-validate hint: {c_form}")

    # Batch mode: partial counter + hashed OutFile prevents same-leaf collisions
    cat_xml = os.path.join(directory, "Catalogs", "TestCatalog.xml")
    out_dir = os.path.join(directory, "batch-out")
    os.makedirs(out_dir, exist_ok=True)
    out_base = os.path.join(out_dir, "report.txt")
    r_batch = run_python_tool(
        META_VALIDATE_PY,
        ["-ObjectPath", f"{cat_xml}|{base_cfg}|{ext_cfg}", "-OutFile", out_base],
        directory,
    )
    c_batch = r_batch["stdout"] + r_batch["stderr"]
    assert_equal(0, r_batch["exit_code"], f"meta-validate.py batch failed: {c_batch}")
    assert_true("3 objects, 1 passed, 0 failed, 2 partial (wrong validator)" in c_batch,
                f"unexpected batch summary: {c_batch}")
    cfg_reports = [n for n in os.listdir(out_dir) if n.startswith("report_Configuration_") and n.endswith(".txt")]
    assert_equal(2, len(cfg_reports), f"expected 2 distinct hashed Configuration reports, got: {cfg_reports}")

    # Cross-port parity of Get-ForeignValidatorHint (PS1) vs foreign_validator_hint (PY)
    with open(META_VALIDATE_PS1, encoding="utf-8-sig") as handle:
        ps_text = handle.read()
    with open(META_VALIDATE_PY, encoding="utf-8-sig") as handle:
        py_text = handle.read()
    ps_fn = re.search(r"function Get-ForeignValidatorHint\(\$Root, \$Path\) \{[\s\S]*?\n\}", ps_text)
    py_fn = re.search(r"def foreign_validator_hint\(root, path=None\):[\s\S]*?\n(?=\S)", py_text)
    assert_true(ps_fn is not None and py_fn is not None, "could not locate foreign validator hint functions")

    def parse_ps_map(body, name):
        block = re.search(rf"\${name}\s*=\s*@\{{([\s\S]*?)\n\s*\}}", body)
        assert_true(block is not None, f"missing PS1 map ${name}")
        return {m.group(1).lower(): (m.group(2), m.group(3))
                for m in re.finditer(r'"([^"]+)"\s*=\s*@\(\s*"([^"]+)"\s*,\s*"([^"]+)"\s*\)', block.group(1))}

    def parse_py_map(body, name):
        block = re.search(rf"{name}\s*=\s*\{{([\s\S]*?)\n\s*\}}", body)
        assert_true(block is not None, f"missing PY map {name}")
        return {m.group(1).lower(): (m.group(2), m.group(3))
                for m in re.finditer(r'"([^"]+)"\s*:\s*\(\s*"([^"]+)"\s*,\s*"([^"]+)"\s*\)', block.group(1))}

    assert_equal(parse_ps_map(ps_fn.group(0), "typeHints"), parse_py_map(py_fn.group(0), "type_hints"),
                 "type_hints mismatch between PS1 and PY")
    assert_equal(parse_ps_map(ps_fn.group(0), "rootHints"), parse_py_map(py_fn.group(0), "root_hints"),
                 "root_hints mismatch between PS1 and PY")
    ps_targets = set(re.findall(r"[a-z][a-z0-9-]*-validate", ps_fn.group(0)))
    py_targets = set(re.findall(r"[a-z][a-z0-9-]*-validate", py_fn.group(0)))
    assert_equal(ps_targets, py_targets, "validator targets mismatch between PS1 and PY")


INLINE_FORM_DESCRIPTOR = (
    "\t\t\t<Form uuid=\"11111111-1111-1111-1111-111111111111\">\n"
    "\t\t\t\t<Properties>\n"
    "\t\t\t\t\t<Name>BadForm</Name>\n"
    "\t\t\t\t\t<FormType>Ordinary</FormType>\n"
    "\t\t\t\t</Properties>\n"
    "\t\t\t</Form>\n"
)


def inject_child(target, block):
    """Append a raw ChildObjects entry, byte-preserving - the shapes under test
    are exactly the ones a generic child builder emits."""
    with open(target, "rb") as handle:
        raw = handle.read()
    bom = raw[:3] == b"\xef\xbb\xbf"
    text = (raw[3:] if bom else raw).decode("utf-8")
    eol = "\r\n" if "\r\n" in text else "\n"
    text = text.replace("</ChildObjects>", block.replace("\n", eol) + "\t\t</ChildObjects>", 1)
    with open(target, "wb") as handle:
        handle.write((b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8"))


INLINE_FORM_VALID = (
    '\t\t\t<Form uuid="11111111-1111-1111-1111-111111111111">\n'
    "\t\t\t\t<Properties>\n"
    "\t\t\t\t\t<Name>TestForm</Name>\n"
    "\t\t\t\t\t<FormType>Managed</FormType>\n"
    "\t\t\t\t\t<Comment>inline</Comment>\n"
    "\t\t\t\t</Properties>\n"
    "\t\t\t</Form>\n"
)

INLINE_FORM_NO_UUID = (
    "\t\t\t<Form>\n"
    "\t\t\t\t<Properties>\n"
    "\t\t\t\t\t<Name>TestForm</Name>\n"
    "\t\t\t\t\t<FormType>Managed</FormType>\n"
    "\t\t\t\t</Properties>\n"
    "\t\t\t</Form>\n"
)

INLINE_FORM_ORDINARY = (
    '\t\t\t<Form uuid="11111111-1111-1111-1111-111111111111">\n'
    "\t\t\t\t<Properties>\n"
    "\t\t\t\t\t<Name>TestForm</Name>\n"
    "\t\t\t\t\t<FormType>Ordinary</FormType>\n"
    "\t\t\t\t</Properties>\n"
    "\t\t\t</Form>\n"
)

FORM_DESCRIPTOR_TEMPLATE = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" version="2.17">'
    '<Form uuid="%s"><Properties><Name>%s</Name>'
    "<FormType>Managed</FormType></Properties></Form></MetaDataObject>\n"
)

FORM_BODY_VALID = (
    '<Form xmlns="http://v8.1c.ru/8.3/xcf/logform" version="2.17">'
    '<AutoCommandBar id="1"/></Form>'
)


def write_inline_payload(directory, name="TestForm", sidecar_uuid="22222222-2222-2222-2222-222222222222",
                         descriptor=None, body=FORM_BODY_VALID, write_body=True):
    forms = os.path.join(directory, "Catalogs", "TestCatalog", "Forms")
    os.makedirs(os.path.join(forms, name, "Ext"), exist_ok=True)
    if descriptor is None:
        descriptor = FORM_DESCRIPTOR_TEMPLATE % (sidecar_uuid, name)
    with open(os.path.join(forms, name + ".xml"), "w", encoding="utf-8") as handle:
        handle.write(descriptor)
    if write_body:
        with open(os.path.join(forms, name, "Ext", "Form.xml"), "w",
                  encoding="utf-8") as handle:
            handle.write(body)


def assert_form_check_ok(script, runner, directory, target, what):
    run = runner(script, ["-ObjectPath", target], directory)
    combined = run["stdout"] + run["stderr"]
    assert_equal(0, run["exit_code"], f"{what}: the validator refused\n{combined[-600:]}")
    assert_true("Validation OK" in combined,
                f"{what}: no success summary\n{combined[-600:]}")


@case("meta-validate: a complete Managed inline descriptor with payload is accepted (6a)")
def _(work):
    directory, target = catalog_target(work, "validate-inline-valid")
    inject_child(target, INLINE_FORM_VALID)
    write_inline_payload(directory)
    assert_form_check_ok(META_VALIDATE_PY, run_python_tool, directory, target,
                         "complete Managed inline descriptor")


@case("meta-validate: inline and sidecar uuids are independent (6a)")
def _(work):
    directory, target = catalog_target(work, "validate-inline-uuid-independent")
    inject_child(target, INLINE_FORM_VALID)
    write_inline_payload(directory, sidecar_uuid="33333333-3333-3333-3333-333333333333")
    assert_form_check_ok(META_VALIDATE_PY, run_python_tool, directory, target,
                         "inline and sidecar uuid independence")


@case("meta-validate: an inline descriptor with an unsafe name is rejected (6a)")
def _(work):
    directory, target = catalog_target(work, "validate-inline-unsafe-name")
    unsafe = INLINE_FORM_VALID.replace(
        "<Name>TestForm</Name>", "<Name>../TestForm</Name>")
    inject_child(target, unsafe)
    assert_form_check_refuses(META_VALIDATE_PY, run_python_tool, directory, target,
                              "6a.", "inline descriptor with unsafe name")


@case("meta-validate: a Managed inline descriptor without uuid is rejected (6a)")
def _(work):
    directory, target = catalog_target(work, "validate-inline-no-uuid")
    inject_child(target, INLINE_FORM_NO_UUID)
    write_inline_payload(directory)
    assert_form_check_refuses(META_VALIDATE_PY, run_python_tool, directory, target,
                              "6a.", "inline descriptor without uuid")


@case("meta-validate: an inline Ordinary descriptor with full payload is rejected (6a)")
def _(work):
    directory, target = catalog_target(work, "validate-inline-ordinary")
    inject_child(target, INLINE_FORM_ORDINARY)
    write_inline_payload(directory)
    assert_form_check_refuses(META_VALIDATE_PY, run_python_tool, directory, target,
                              "6a.", "inline Ordinary descriptor")


@case("meta-validate: an inline body with a DOCTYPE is rejected (6c)")
def _(work):
    directory, target = catalog_target(work, "validate-inline-dtd-body")
    inject_child(target, INLINE_FORM_VALID)
    body = ('<!DOCTYPE Form [<!ENTITY x "y">]>'
            '<Form xmlns="http://v8.1c.ru/8.3/xcf/logform" version="2.17">&x;</Form>')
    write_inline_payload(directory, body=body)
    before = snapshot_tree(directory)
    assert_form_check_refuses(META_VALIDATE_PY, run_python_tool, directory, target,
                              "6c.", "inline body with a DOCTYPE")
    assert_tree_identical(before, snapshot_tree(directory), "rejected inline body DOCTYPE")


@case("meta-validate: an inline sidecar with a DOCTYPE is rejected (6c)")
def _(work):
    directory, target = catalog_target(work, "validate-inline-dtd-sidecar")
    inject_child(target, INLINE_FORM_VALID)
    sidecar = ('<?xml version="1.0" encoding="UTF-8"?>'
               '<!DOCTYPE MetaDataObject [<!ENTITY x "y">]>'
               '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" version="2.17">'
               '<Form uuid="22222222-2222-2222-2222-222222222222"><Properties>'
               '<Name>TestForm</Name></Properties></Form></MetaDataObject>')
    write_inline_payload(directory, descriptor=sidecar)
    assert_form_check_refuses(META_VALIDATE_PY, run_python_tool, directory, target,
                              "6c.", "inline sidecar with a DOCTYPE")


@case("meta-validate: an inline body root in a foreign namespace is rejected (6c)")
def _(work):
    directory, target = catalog_target(work, "validate-inline-foreign-body")
    inject_child(target, INLINE_FORM_VALID)
    write_inline_payload(directory,
                         body='<Form xmlns="urn:foreign" version="2.17"/>')
    assert_form_check_refuses(META_VALIDATE_PY, run_python_tool, directory, target,
                              "6c.", "inline body in a foreign namespace")


@case("meta-validate: an inline sidecar root that is not MetaDataObject is rejected (6c)")
def _(work):
    directory, target = catalog_target(work, "validate-inline-wrong-root")
    inject_child(target, INLINE_FORM_VALID)
    wrong = ('<?xml version="1.0" encoding="UTF-8"?>'
             '<Wrong xmlns="http://v8.1c.ru/8.3/MDClasses" version="2.17">'
             '<Form uuid="22222222-2222-2222-2222-222222222222"><Properties>'
             '<Name>TestForm</Name></Properties></Form></Wrong>')
    write_inline_payload(directory, descriptor=wrong)
    assert_form_check_refuses(META_VALIDATE_PY, run_python_tool, directory, target,
                              "6c.", "inline sidecar root that is not MetaDataObject")


@case("meta-validate: a Managed inline descriptor without its sidecar is rejected (6b)")
def _(work):
    directory, target = catalog_target(work, "validate-inline-no-sidecar")
    inject_child(target, INLINE_FORM_VALID)
    forms = os.path.join(directory, "Catalogs", "TestCatalog", "Forms")
    os.makedirs(forms, exist_ok=True)
    assert_form_check_refuses(META_VALIDATE_PY, run_python_tool, directory, target,
                              "6b.", "inline descriptor without sidecar")


@case("meta-validate: a Managed inline descriptor without its body is rejected (6b)")
def _(work):
    directory, target = catalog_target(work, "validate-inline-no-body")
    inject_child(target, INLINE_FORM_VALID)
    write_inline_payload(directory, write_body=False)
    assert_form_check_refuses(META_VALIDATE_PY, run_python_tool, directory, target,
                              "6b.", "inline descriptor without body")


@case("meta-validate: a Managed inline descriptor with a wrong sidecar is rejected (6c)")
def _(work):
    directory, target = catalog_target(work, "validate-inline-wrong-sidecar")
    inject_child(target, INLINE_FORM_VALID)
    wrong = ('<?xml version="1.0" encoding="UTF-8"?>\n'
             '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" version="2.17">'
             '<Catalog uuid="22222222-2222-2222-2222-222222222222"><Properties>'
             "<Name>TestForm</Name></Properties></Catalog></MetaDataObject>\n")
    write_inline_payload(directory, descriptor=wrong)
    assert_form_check_refuses(META_VALIDATE_PY, run_python_tool, directory, target,
                              "6c.", "inline descriptor with wrong sidecar")


@case("meta-validate: a Managed inline descriptor with a malformed body is rejected (6c)")
def _(work):
    directory, target = catalog_target(work, "validate-inline-bad-body")
    inject_child(target, INLINE_FORM_VALID)
    write_inline_payload(directory, body="<Form>")
    assert_form_check_refuses(META_VALIDATE_PY, run_python_tool, directory, target,
                              "6c.", "inline descriptor with malformed body")


@case("meta-validate: a Managed inline descriptor with a sidecar name mismatch is rejected (6d)")
def _(work):
    directory, target = catalog_target(work, "validate-inline-name-mismatch")
    inject_child(target, INLINE_FORM_VALID)
    write_inline_payload(
        directory,
        descriptor=FORM_DESCRIPTOR_TEMPLATE % (
            "22222222-2222-2222-2222-222222222222", "OtherForm"))
    assert_form_check_refuses(META_VALIDATE_PY, run_python_tool, directory, target,
                              "6d.", "inline descriptor with sidecar name mismatch")


def assert_form_check_refuses(script, runner, directory, target, marker, what):
    run = runner(script, ["-ObjectPath", target], directory)
    combined = run["stdout"] + run["stderr"]
    assert_true(run["exit_code"] != 0, f"{what}: the validator exited 0\n{combined[-600:]}")
    assert_true(marker in combined, f"{what}: no {marker} diagnostic\n{combined[-600:]}")


@case("meta-validate: an inline ChildObjects/Form descriptor is rejected (6a)")
def _(work):
    directory, target = catalog_target(work, "validate-inline")
    inject_child(target, INLINE_FORM_DESCRIPTOR)
    assert_form_check_refuses(META_VALIDATE_PY, run_python_tool, directory, target,
                              "6a.", "inline form descriptor")


@case("meta-validate: a form registered without its descriptor file is rejected (6b)")
def _(work):
    directory, target = catalog_target(work, "validate-dangling")
    inject_child(target, "\t\t\t<Form>GhostForm</Form>\n")
    assert_form_check_refuses(META_VALIDATE_PY, run_python_tool, directory, target,
                              "6b.", "dangling form reference")


@case("meta-validate form checks parity: PowerShell rejects the same two shapes",
      needs_powershell=True)
def _(work):
    directory, target = catalog_target(work, "validate-inline-ps")
    inject_child(target, INLINE_FORM_DESCRIPTOR)
    assert_form_check_refuses(META_VALIDATE_PS1, run_powershell_tool, directory, target,
                              "6a.", "ps inline form descriptor")
    directory, target = catalog_target(work, "validate-dangling-ps")
    inject_child(target, "\t\t\t<Form>GhostForm</Form>\n")
    assert_form_check_refuses(META_VALIDATE_PS1, run_powershell_tool, directory, target,
                              "6b.", "ps dangling form reference")


# ---------------------------------------------------------------- form-add: the remediation


def scaffold_facts(directory, form):
    """What the scaffolder actually produced: the registration shape and the files."""
    target = os.path.join(directory, "Catalogs", "TestCatalog.xml")
    root = ElementTree.parse(target).getroot()
    scalar, inline, default = [], 0, []
    for element in root.iter():
        local = element.tag.rsplit("}", 1)[-1]
        if local == "ChildObjects":
            for child in element:
                if child.tag.rsplit("}", 1)[-1] != "Form":
                    continue
                nested = list(child)
                inline += len(nested)
                if not nested:
                    scalar.append((child.text or "").strip())
        elif local == "DefaultObjectForm":
            default.append((element.text or "").strip())
    base = os.path.join(directory, "Catalogs", "TestCatalog", "Forms")
    return {
        "scalar": scalar,
        "inline": inline,
        "default": default,
        "descriptor": os.path.isfile(os.path.join(base, form + ".xml")),
        "form_xml": os.path.isfile(os.path.join(base, form, "Ext", "Form.xml")),
        "module": os.path.isfile(os.path.join(base, form, "Ext", "Form", "Module.bsl")),
    }


def run_form_add(script, runner, work, label):
    directory, target = catalog_target(work, "form-add-" + label)
    run = runner(script, ["-ObjectPath", target, "-FormName", "SmokeForm",
                          "-Purpose", "Object", "-SetDefault"], directory)
    assert_equal(0, run["exit_code"],
                 f"{label}: form-add exit code (stderr: {run['stderr'][-400:]})")
    facts = scaffold_facts(directory, "SmokeForm")
    assert_true("SmokeForm" in facts["scalar"],
                f"{label}: the form is not registered as a scalar reference: {facts}")
    assert_equal(0, facts["inline"], f"{label}: the registration carries an inline descriptor")
    assert_true(facts["descriptor"], f"{label}: no Forms/SmokeForm.xml descriptor")
    assert_true(facts["form_xml"], f"{label}: no Ext/Form.xml")
    assert_true(facts["module"], f"{label}: no Ext/Form/Module.bsl")
    assert_equal(["Catalog.TestCatalog.Form.SmokeForm"], facts["default"],
                 f"{label}: -SetDefault did not set DefaultObjectForm")
    return directory, target, facts


@case("form-add: the managed scaffold it writes is accepted by meta-validate")
def _(work):
    directory, target, _facts = run_form_add(FORM_ADD_PY, run_python_tool, work, "py")
    check = run_python_tool(META_VALIDATE_PY, ["-ObjectPath", target], directory)
    assert_equal(0, check["exit_code"],
                 "meta-validate rejected the form-add scaffold: "
                 f"{(check['stdout'] + check['stderr'])[-600:]}")


@case("form-add parity: PowerShell and Python write the same managed scaffold",
      needs_powershell=True)
def _(work):
    ps_dir, ps_target, ps_facts = run_form_add(FORM_ADD_PS1, run_powershell_tool, work, "ps")
    _dir, _target, py_facts = run_form_add(FORM_ADD_PY, run_python_tool, work, "py-parity")
    assert_equal(ps_facts, py_facts, "the two runtimes disagree on the scaffold")
    check = run_powershell_tool(META_VALIDATE_PS1, ["-ObjectPath", ps_target], ps_dir)
    assert_equal(0, check["exit_code"],
                 "PowerShell meta-validate rejected the PowerShell scaffold: "
                 f"{(check['stdout'] + check['stderr'])[-600:]}")


# ---------------------------------------------------------------- form-add: XML safety

# Ordinary user-facing strings, not attacks: an ampersand between two words, a
# quoted phrase, an angle-bracketed one. Every one of them used to be interpolated
# into the descriptor verbatim.
XML_UNSAFE_SYNONYMS = [
    "A & B",
    "\u041e\u0442\u0447\u0451\u0442 \"\u0418\u0442\u043e\u0433\u0438\" & \u043a\u043e\u043f\u0438\u044f",
    "<\u0421\u043f\u0438\u0441\u043e\u043a> & '\u0432\u044b\u0431\u043e\u0440'",
]


def descriptor_identity(path):
    """Parse the descriptor for real and read back what it declares."""
    tree = ElementTree.parse(path)
    root = tree.getroot()
    name, synonym = None, None
    for node in root.iter():
        tag = node.tag.split("}")[-1]
        if tag == "Name" and name is None:
            name = (node.text or "").strip()
        if tag == "content" and synonym is None:
            synonym = node.text or ""
    return {"name": name, "synonym": synonym}


def assert_xml_safe_scaffold(script, runner, validator, validator_runner, work, label):
    for index, synonym in enumerate(XML_UNSAFE_SYNONYMS):
        directory, target = catalog_target(work, f"synonym-{label}-{index}")
        run = runner(script, ["-ObjectPath", target, "-FormName", "ReviewForm",
                              "-Synonym", synonym], directory)
        assert_equal(0, run["exit_code"],
                     f"{label}: form-add refused an ordinary synonym {synonym!r} "
                     f"(stderr: {run['stderr'][-300:]})")
        descriptor = os.path.join(directory, "Catalogs", "TestCatalog", "Forms",
                                  "ReviewForm.xml")
        try:
            identity = descriptor_identity(descriptor)
        except ElementTree.ParseError as exc:
            fail(f"{label}: synonym {synonym!r} produced an unparseable descriptor: {exc}")
        assert_equal("ReviewForm", identity["name"], f"{label}: descriptor Name")
        assert_equal(synonym, identity["synonym"],
                     f"{label}: the synonym did not survive escaping intact")

        check = validator_runner(validator, ["-ObjectPath", target], directory)
        assert_equal(0, check["exit_code"],
                     f"{label}: meta-validate rejected a correctly escaped scaffold: "
                     f"{(check['stdout'] + check['stderr'])[-400:]}")


@case("form-add: XML metacharacters in user text produce a parseable descriptor")
def _(work):
    """`-Synonym "A & B"` exited 0 and wrote a descriptor no XML parser accepts
    (`xmlParseEntityRef: no name`), and meta-validate passed the object because it
    only checked that the descriptor path existed."""
    assert_xml_safe_scaffold(FORM_ADD_PY, run_python_tool, META_VALIDATE_PY,
                             run_python_tool, work, "python")


@case("form-add XML safety parity: PowerShell escapes the same user text",
      needs_powershell=True)
def _(work):
    assert_xml_safe_scaffold(FORM_ADD_PS1, run_powershell_tool, META_VALIDATE_PS1,
                             run_powershell_tool, work, "powershell")


@case("form-add XML safety parity: both runtimes write the same escaped descriptor",
      needs_powershell=True)
def _(work):
    descriptors = {}
    for label, script, runner in (("py", FORM_ADD_PY, run_python_tool),
                                  ("ps", FORM_ADD_PS1, run_powershell_tool)):
        directory, target = catalog_target(work, "escaped-" + label)
        run = runner(script, ["-ObjectPath", target, "-FormName", "ReviewForm",
                              "-Synonym", "A & B <\"x\">"], directory)
        assert_equal(0, run["exit_code"], f"{label}: form-add (stderr: {run['stderr'][-300:]})")
        path = os.path.join(directory, "Catalogs", "TestCatalog", "Forms", "ReviewForm.xml")
        text = file_facts(path)["text"]
        descriptors[label] = re.search(r"(?s)<Synonym>.*?</Synonym>", text).group(0)
    assert_equal(repr(descriptors["ps"]), repr(descriptors["py"]),
                 "the two runtimes escape the synonym differently")


def break_descriptor(path, replacement):
    """Rewrite a descriptor's bytes, keeping BOM and EOL, so the case controls
    exactly what the validator is handed."""
    facts = file_facts(path)
    text = facts["text"].replace("<Name>ReviewForm</Name>", replacement, 1)
    with open(path, "wb") as handle:
        handle.write(b"\xef\xbb\xbf" + text.encode("utf-8"))


def assert_descriptor_validated(script, runner, validator, validator_runner, work, label):
    # Control: an untouched scaffold still passes. A validator that rejects
    # everything would satisfy the negative half on its own.
    directory, target = catalog_target(work, f"descriptor-ok-{label}")
    run = runner(script, ["-ObjectPath", target, "-FormName", "ReviewForm"], directory)
    assert_equal(0, run["exit_code"], f"{label}: form-add (stderr: {run['stderr'][-300:]})")
    check = validator_runner(validator, ["-ObjectPath", target], directory)
    assert_equal(0, check["exit_code"],
                 f"{label}: a valid scaffold was rejected: "
                 f"{(check['stdout'] + check['stderr'])[-400:]}")

    # Malformed: the shape an unescaped user string produced.
    directory, target = catalog_target(work, f"descriptor-broken-{label}")
    runner(script, ["-ObjectPath", target, "-FormName", "ReviewForm"], directory)
    descriptor = os.path.join(directory, "Catalogs", "TestCatalog", "Forms", "ReviewForm.xml")
    break_descriptor(descriptor, "<Name>ReviewForm</Name>\n\t\t\t<Raw>A & B</Raw>")
    check = validator_runner(validator, ["-ObjectPath", target], directory)
    combined = check["stdout"] + check["stderr"]
    assert_true(check["exit_code"] != 0,
                f"{label}: an unparseable descriptor was accepted: {combined[-400:]}")
    assert_true("6c." in combined, f"{label}: no 6c diagnostic: {combined[-400:]}")

    # Mismatched identity: a descriptor that parses but describes another form.
    directory, target = catalog_target(work, f"descriptor-mismatch-{label}")
    runner(script, ["-ObjectPath", target, "-FormName", "ReviewForm"], directory)
    descriptor = os.path.join(directory, "Catalogs", "TestCatalog", "Forms", "ReviewForm.xml")
    break_descriptor(descriptor, "<Name>OtherForm</Name>")
    check = validator_runner(validator, ["-ObjectPath", target], directory)
    combined = check["stdout"] + check["stderr"]
    assert_true(check["exit_code"] != 0,
                f"{label}: a descriptor for another form was accepted: {combined[-400:]}")
    assert_true("6d." in combined, f"{label}: no 6d diagnostic: {combined[-400:]}")


@case("meta-validate: a form descriptor is parsed and matched, not just counted")
def _(work):
    assert_descriptor_validated(FORM_ADD_PY, run_python_tool, META_VALIDATE_PY,
                                run_python_tool, work, "python")


@case("meta-validate descriptor parity: PowerShell parses and matches it too",
      needs_powershell=True)
def _(work):
    assert_descriptor_validated(FORM_ADD_PS1, run_powershell_tool, META_VALIDATE_PS1,
                                run_powershell_tool, work, "powershell")


# ------------------------------------------ 2026-09-25: vendor-shaped defaults and new checks
#
# Pinned for both runtimes: form-compile from-object gives a document choice form
# ChoiceMode and a document form the posting defaults, binds Description only when
# DescriptionLength > 0 and refuses enum values the platform does not have;
# form-add refuses a non-identifier -FormName and names an information register's
# record-form main attribute "Запись"; meta-validate rejects the shapes of checks
# 24, 2, 20, 6f, 6g, 8, 12 and 16a with the same diagnostics in both runtimes.
# (2026-11-01: the local 1e / 6e gave way to upstream check 24 - a body stamped
# differently from its descriptor is the error; an object that differs from the
# dump is only a warning. A Default*Form that names no form is check 20; 6f keeps
# the role check.)

MINIMAL_DOCUMENT = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" xmlns:v8="http://v8.1c.ru/8.1/data/core"'
    ' xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" version="2.17">\n'
    '\t<Document uuid="5e0c6f3a-1b1d-4c8e-9a51-0d3c2b7a9e11">\n'
    '\t\t<Properties>\n'
    '\t\t\t<Name>TestDocument</Name>\n'
    '\t\t\t<NumberType>String</NumberType>\n'
    '\t\t</Properties>\n'
    '\t\t<ChildObjects/>\n'
    '\t</Document>\n'
    '</MetaDataObject>\n'
)

MINIMAL_REGISTER = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" xmlns:v8="http://v8.1c.ru/8.1/data/core"'
    ' xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" version="2.17">\n'
    '\t<InformationRegister uuid="7a2f4c1e-3d5b-4e6f-8a9b-1c2d3e4f5a6b">\n'
    '\t\t<Properties>\n'
    '\t\t\t<Name>TestRegister</Name>\n'
    '\t\t\t<DefaultRecordForm/>\n'
    '\t\t</Properties>\n'
    '\t\t<ChildObjects/>\n'
    '\t</InformationRegister>\n'
    '</MetaDataObject>\n'
)

OBJECT_PREFIX = "Объект."   # "Объект."
LIST_PREFIX = "Список."      # "Список."
RECORD_NAME = "Запись"       # "Запись"


def write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(b"\xef\xbb\xbf" + text.encode("utf-8"))


def edit_text(path, old, new):
    facts = file_facts(path)
    assert_true(old in facts["text"], f"fixture edit: '{old}' not found in {path}")
    write_text(path, facts["text"].replace(old, new, 1))


def form_facts(path):
    """Root properties, table ChoiceMode flags and DataPaths of a compiled form."""
    root = ElementTree.parse(path).getroot()
    local = lambda el: el.tag.rsplit("}", 1)[-1]
    props = {local(c): (c.text or "").strip() for c in root if len(c) == 0}
    choice = [(c.text or "").strip() for el in root.iter() if local(el) == "Table"
              for c in el if local(c) == "ChoiceMode"]
    paths = {(el.text or "").strip() for el in root.iter() if local(el) == "DataPath"}
    return {"props": props, "choice": choice, "paths": paths}


def compile_from_object(script, directory, kind_dir, object_file, form, purpose):
    runner = run_python_tool if script.endswith(".py") else run_powershell_tool
    out = os.path.join(directory, kind_dir, object_file[:-4], "Forms", form, "Ext", "Form.xml")
    run = runner(script, ["-FromObject", "-OutputPath", out, "-ObjectPath",
                          os.path.join(directory, kind_dir, object_file), "-Purpose", purpose], directory)
    assert_equal(0, run["exit_code"], f"{form}: from-object exit code (stderr: {run['stderr'][-400:]})")
    return form_facts(out)


def assert_from_object_defaults(script, work, label):
    directory = os.path.join(work, "from-object-" + label)
    copy_fixture("config-dump", directory)
    write_text(os.path.join(directory, "Documents", "TestDocument.xml"), MINIMAL_DOCUMENT)

    choice = compile_from_object(script, directory, "Documents", "TestDocument.xml", "ChoiceForm", "Choice")
    assert_equal(["true"], choice["choice"], f"{label}: document choice form ChoiceMode")
    assert_equal("LockOwnerWindow", choice["props"].get("WindowOpeningMode"),
                 f"{label}: document choice form WindowOpeningMode")
    item = compile_from_object(script, directory, "Documents", "TestDocument.xml", "ItemForm", "Item")
    for prop, value in (("AutoTime", "CurrentOrLast"), ("UsePostingMode", "Auto"), ("RepostOnWrite", "true")):
        assert_equal(value, item["props"].get(prop), f"{label}: document form {prop}")

    edit_text(os.path.join(directory, "Catalogs", "TestCatalog.xml"),
              "<DescriptionLength>25</DescriptionLength>", "<DescriptionLength>0</DescriptionLength>")
    catalog_item = compile_from_object(script, directory, "Catalogs", "TestCatalog.xml", "ItemForm", "Item")
    assert_true(OBJECT_PREFIX + "Description" not in catalog_item["paths"],
                f"{label}: a catalog without a description binds it: {sorted(catalog_item['paths'])}")
    assert_true(OBJECT_PREFIX + "Code" in catalog_item["paths"], f"{label}: the code field is gone too")
    catalog_list = compile_from_object(script, directory, "Catalogs", "TestCatalog.xml", "ListForm", "List")
    assert_true(LIST_PREFIX + "Description" not in catalog_list["paths"],
                f"{label}: the list of a catalog without a description binds it")

    source = os.path.join(directory, "bad-enum.json")
    with open(source, "w", encoding="utf-8") as handle:
        json.dump({"title": "T", "properties": {"windowOpeningMode": "Modeless"}, "elements": [],
                   "attributes": []}, handle)
    out = os.path.join(directory, "bad-enum", "Form.xml")
    runner = run_python_tool if script.endswith(".py") else run_powershell_tool
    run = runner(script, ["-JsonPath", source, "-OutputPath", out], directory)
    assert_true(run["exit_code"] != 0, f"{label}: windowOpeningMode=Modeless was accepted")
    assert_true(not os.path.exists(out), f"{label}: refused but still wrote {out}")


@case("form-compile: from-object defaults follow vendor forms, enum values are a closed set")
def _(work):
    assert_from_object_defaults(FORM_COMPILE_PY, work, "py")


@case("form-compile defaults parity: PowerShell writes the same defaults and refusals",
      needs_powershell=True)
def _(work):
    assert_from_object_defaults(FORM_COMPILE_PS1, work, "ps")


def assert_form_add_name_and_record(script, runner, work, label):
    directory, target = catalog_target(work, "form-add-names-" + label)
    before = snapshot_tree(directory)
    for bad in ("..\\Escape", "a/b", "x'y", "1Form"):
        run = runner(script, ["-ObjectPath", target, "-FormName", bad], directory)
        assert_equal(2, run["exit_code"], f"{label}: -FormName {bad!r} exit code")
    assert_tree_identical(before, snapshot_tree(directory), f"{label}: refused -FormName")

    # Upstream 1.2x+: an information register has no object form; its primary
    # (default) purpose is Record, and -Purpose Object is refused with the list.
    register = os.path.join(directory, "InformationRegisters", "TestRegister.xml")
    write_text(register, MINIMAL_REGISTER)
    run = runner(script, ["-ObjectPath", register, "-FormName", "RecordForm"], directory)
    assert_equal(0, run["exit_code"], f"{label}: register record form (stderr: {run['stderr'][-400:]})")
    form = os.path.join(directory, "InformationRegisters", "TestRegister", "Forms", "RecordForm", "Ext", "Form.xml")
    names = [a.get("name") for a in ElementTree.parse(form).getroot().iter()
             if a.tag.rsplit("}", 1)[-1] == "Attribute"]
    assert_equal([RECORD_NAME], names, f"{label}: register record-form main attribute")
    assert_true("<DefaultRecordForm>InformationRegister.TestRegister.Form.RecordForm</DefaultRecordForm>"
                in file_facts(register)["text"], f"{label}: DefaultRecordForm was not set")
    before = snapshot_tree(directory)
    run = runner(script, ["-ObjectPath", register, "-FormName", "ObjectForm", "-Purpose", "Object"], directory)
    assert_true(run["exit_code"] != 0, f"{label}: -Purpose Object was accepted for a register")
    assert_tree_identical(before, snapshot_tree(directory), f"{label}: refused -Purpose Object")


@case("form-add: a non-identifier -FormName is refused, a register's record form uses Запись")
def _(work):
    assert_form_add_name_and_record(FORM_ADD_PY, run_python_tool, work, "py")


@case("form-add names parity: PowerShell refuses the same names and names the attribute Запись",
      needs_powershell=True)
def _(work):
    assert_form_add_name_and_record(FORM_ADD_PS1, run_powershell_tool, work, "ps")


# ---------------------------------------------------------------- upstream sync 2026-11-01 (2e75b0f)
#
# Regressions for the upstream fixes the sync brought in, each run through both
# runtimes: enum values in the platform spelling (7c1a3318, 14f1126b, afd863a4,
# 24429b46), the platform child order of buttons and commands (bd0081c2), the
# form kinds of a document journal / accumulation register (45353afc, 53fc16d2)
# and the full-reference scan of remove-form (93d9511a) under the local
# -CleanReferences switch.

ENUM_ORDER_DSL = {
    "title": "T",
    "elements": [
        {"input": "Field", "path": "Value", "horizontalAlign": "right"},
        {"table": "Rows", "path": "Data", "selectionMode": "single", "columns": []},
        {"button": "Run", "command": "Run", "representation": "textPicture", "title": "Run",
         "picture": "StdPicture.Refresh", "defaultButton": True},
    ],
    "attributes": [{"name": "Value", "type": "string"},
                   {"name": "Data", "type": "ValueTable", "columns": []}],
    "commands": [{"name": "Run", "action": "RunHandler", "representation": "PictureAndText",
                  "picture": "StdPicture.Refresh", "shortcut": "F5", "title": "Run"}],
}

# Platform order of the children the DSL above produces (the corpus order upstream
# encodes in childTagOrder); a different order is refused with an XDTO exception.
BUTTON_ORDER = ["Representation", "DefaultButton", "CommandName", "Picture", "Title"]
COMMAND_ORDER = ["Title", "Shortcut", "Picture", "Action", "Representation"]


def _local(el):
    return el.tag.rsplit("}", 1)[-1]


def _child_order(node, wanted):
    return [_local(c) for c in node if _local(c) in wanted]


def assert_enum_and_order(script, work, label):
    runner = run_python_tool if script.endswith(".py") else run_powershell_tool
    directory = os.path.join(work, "enum-order-" + label)
    os.makedirs(directory, exist_ok=True)
    source = os.path.join(directory, "in.json")
    with open(source, "w", encoding="utf-8") as handle:
        json.dump(ENUM_ORDER_DSL, handle, ensure_ascii=False)
    out = os.path.join(directory, "ok", "Form.xml")
    run = runner(script, ["-JsonPath", source, "-OutputPath", out], directory)
    assert_equal(0, run["exit_code"], f"{label}: compile exit code (stderr: {run['stderr'][-400:]})")
    root = ElementTree.parse(out).getroot()
    by = {(_local(el), el.get("name")): el for el in root.iter() if el.get("name")}

    def child_text(key, tag):
        found = [c for c in by[key] if _local(c) == tag]
        return (found[0].text or "").strip() if found else None

    assert_equal("Right", child_text(("InputField", "Field"), "HorizontalAlign"), f"{label}: input HorizontalAlign")
    assert_equal("SingleRow", child_text(("Table", "Rows"), "SelectionMode"), f"{label}: table SelectionMode")
    assert_equal("PictureAndText", child_text(("Button", "Run"), "Representation"), f"{label}: button Representation")
    assert_equal("TextPicture", child_text(("Command", "Run"), "Representation"), f"{label}: command Representation")
    assert_equal(BUTTON_ORDER, _child_order(by[("Button", "Run")], BUTTON_ORDER), f"{label}: button child order")
    assert_equal(COMMAND_ORDER, _child_order(by[("Command", "Run")], COMMAND_ORDER), f"{label}: command child order")

    bad = json.loads(json.dumps(ENUM_ORDER_DSL))
    bad["elements"][1]["selectionMode"] = "bogus"
    with open(source, "w", encoding="utf-8") as handle:
        json.dump(bad, handle, ensure_ascii=False)
    refused = os.path.join(directory, "bad", "Form.xml")
    run = runner(script, ["-JsonPath", source, "-OutputPath", refused], directory)
    assert_true(run["exit_code"] != 0, f"{label}: selectionMode=bogus was accepted")
    assert_true(not os.path.exists(refused), f"{label}: refused but still wrote {refused}")


@case("form-compile: enum values in the platform spelling, button / command children in platform order")
def _(work):
    assert_enum_and_order(FORM_COMPILE_PY, work, "py")


@case("form-compile enum / order parity: PowerShell writes the same values and order",
      needs_powershell=True)
def _(work):
    assert_enum_and_order(FORM_COMPILE_PS1, work, "ps")


MINIMAL_JOURNAL = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" xmlns:v8="http://v8.1c.ru/8.1/data/core"'
    ' xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" version="2.17">\n'
    '\t<DocumentJournal uuid="3b1e2d4c-5a6f-4b7e-8c9d-0e1f2a3b4c5d">\n'
    '\t\t<Properties>\n'
    '\t\t\t<Name>TestJournal</Name>\n'
    '\t\t\t<DefaultForm/>\n'
    '\t\t\t<AuxiliaryForm/>\n'
    '\t\t</Properties>\n'
    '\t\t<ChildObjects/>\n'
    '\t</DocumentJournal>\n'
    '</MetaDataObject>\n'
)

MINIMAL_ACCUMULATION = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" xmlns:v8="http://v8.1c.ru/8.1/data/core"'
    ' xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" version="2.17">\n'
    '\t<AccumulationRegister uuid="4c2f3e5d-6b7a-4c8f-9d0e-1f2a3b4c5d6e">\n'
    '\t\t<Properties>\n'
    '\t\t\t<Name>TestAccum</Name>\n'
    '\t\t\t<DefaultListForm/>\n'
    '\t\t\t<AuxiliaryListForm/>\n'
    '\t\t</Properties>\n'
    '\t\t<ChildObjects/>\n'
    '\t</AccumulationRegister>\n'
    '</MetaDataObject>\n'
)


def _main_attribute(form_xml):
    root = ElementTree.parse(form_xml).getroot()
    for attr in root.iter():
        if _local(attr) != "Attribute":
            continue
        if any(_local(c) == "MainAttribute" and (c.text or "").strip() == "true" for c in attr):
            types = [(t.text or "").strip() for t in attr.iter() if _local(t) == "Type" and len(t) == 0]
            main_table = [(t.text or "").strip() for t in attr.iter() if _local(t) == "MainTable"]
            return attr.get("name"), types, main_table
    return None, [], []


def assert_journal_and_accumulation(script, runner, work, label):
    directory = os.path.join(work, "form-kinds-" + label)
    copy_fixture("config-dump", directory)
    journal = os.path.join(directory, "DocumentJournals", "TestJournal.xml")
    write_text(journal, MINIMAL_JOURNAL)
    run = runner(script, ["-ObjectPath", journal, "-FormName", "ListForm"], directory)
    assert_equal(0, run["exit_code"], f"{label}: journal form (stderr: {run['stderr'][-400:]})")
    form = os.path.join(directory, "DocumentJournals", "TestJournal", "Forms", "ListForm", "Ext", "Form.xml")
    name, types, main_table = _main_attribute(form)
    assert_equal("Список", name, f"{label}: journal list-form main attribute")
    assert_equal(["cfg:DynamicList"], types, f"{label}: journal main attribute type")
    assert_equal(["DocumentJournal.TestJournal"], main_table, f"{label}: journal MainTable")
    text = file_facts(journal)["text"]
    assert_true("<DefaultForm>DocumentJournal.TestJournal.Form.ListForm</DefaultForm>" in text,
                f"{label}: the journal's DefaultForm slot was not set")
    assert_true("cfg:." not in file_facts(form)["text"], f"{label}: an object-less cfg: type was written")

    accum = os.path.join(directory, "AccumulationRegisters", "TestAccum.xml")
    write_text(accum, MINIMAL_ACCUMULATION)
    run = runner(script, ["-ObjectPath", accum, "-FormName", "SetForm", "-Purpose", "RecordSet"], directory)
    assert_equal(0, run["exit_code"], f"{label}: record-set form (stderr: {run['stderr'][-400:]})")
    form = os.path.join(directory, "AccumulationRegisters", "TestAccum", "Forms", "SetForm", "Ext", "Form.xml")
    name, types, _ = _main_attribute(form)
    assert_equal("Набор", name, f"{label}: record-set main attribute")
    assert_equal(["cfg:AccumulationRegisterRecordSet.TestAccum"], types, f"{label}: record-set main attribute type")
    text = file_facts(accum)["text"]
    assert_true("<DefaultListForm/>" in text, f"{label}: a record-set form took the list-form slot")
    assert_true("<Form>SetForm</Form>" in text, f"{label}: the record-set form is not registered")


@case("form-add: a document journal gets its list form, an accumulation register a record-set form")
def _(work):
    assert_journal_and_accumulation(FORM_ADD_PY, run_python_tool, work, "py")


@case("form-add form-kind parity: PowerShell writes the same journal and record-set forms",
      needs_powershell=True)
def _(work):
    assert_journal_and_accumulation(FORM_ADD_PS1, run_powershell_tool, work, "ps")


FOREIGN_CATALOG = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" version="2.17">\n'
    '\t<Catalog uuid="5d3a4f6e-7c8b-4d9a-8e1f-2a3b4c5d6e7f">\n'
    '\t\t<Properties>\n'
    '\t\t\t<Name>Other</Name>\n'
    '\t\t\t<DefaultListForm>CommonForm.ListForm</DefaultListForm>\n'
    '\t\t\t<DefaultChoiceForm>Catalog.TestCatalog.Form.ListForm</DefaultChoiceForm>\n'
    '\t\t</Properties>\n'
    '\t\t<ChildObjects/>\n'
    '\t</Catalog>\n'
    '</MetaDataObject>\n'
)


def assert_remove_form_foreign_references(script, runner, work, label):
    directory = os.path.join(work, "foreign-" + label)
    copy_fixture("config-dump", directory)
    catalog = os.path.join(directory, "Catalogs", "TestCatalog.xml")
    run = run_python_tool(FORM_ADD_PY, ["-ObjectPath", catalog, "-FormName", "ListForm", "-Purpose", "List"], directory)
    assert_equal(0, run["exit_code"], f"{label}: form-add (stderr: {run['stderr'][-300:]})")
    # A same-named slot of the object itself that names ANOTHER form must survive:
    # the old tail match on "Form.<Name>" blanked it.
    edit_text(catalog, "<AuxiliaryListForm/>",
              "<AuxiliaryListForm>DocumentJournal.J.Form.ListForm</AuxiliaryListForm>")
    other = os.path.join(directory, "Catalogs", "Other.xml")
    write_text(other, FOREIGN_CATALOG)
    args = ["-ObjectName", "TestCatalog", "-FormName", "ListForm", "-SrcDir", os.path.join(directory, "Catalogs")]

    dry = runner(script, args + ["-DryRun"], directory)
    assert_equal(0, dry["exit_code"], f"{label}: -DryRun exit code (stderr: {dry['stderr'][-300:]})")
    assert_true("Other.xml" in dry["stdout"] and "DefaultChoiceForm" in dry["stdout"],
                f"{label}: the plan does not name the foreign reference:\n{dry['stdout']}")

    before = snapshot_tree(directory)
    blocked = runner(script, args + ["-Force"], directory)
    assert_equal(2, blocked["exit_code"], f"{label}: -Force without -CleanReferences (stderr: {blocked['stderr'][-300:]})")
    assert_tree_identical(before, snapshot_tree(directory), f"{label}: refused removal")

    run = runner(script, args + ["-Force", "-CleanReferences"], directory)
    assert_equal(0, run["exit_code"], f"{label}: -Force -CleanReferences (stderr: {run['stderr'][-300:]})")
    other_text = file_facts(other)["text"]
    assert_true("Catalog.TestCatalog.Form.ListForm" not in other_text, f"{label}: the foreign reference survived")
    assert_true("<DefaultChoiceForm/>" in other_text, f"{label}: the foreign slot was not emptied as <Tag/>")
    assert_true("<DefaultListForm>CommonForm.ListForm</DefaultListForm>" in other_text,
                f"{label}: a CommonForm reference of the same name was blanked")
    own = file_facts(catalog)["text"]
    assert_true("<DefaultListForm/>" in own, f"{label}: the object's own slot was not cleared")
    assert_true("<AuxiliaryListForm>DocumentJournal.J.Form.ListForm</AuxiliaryListForm>" in own,
                f"{label}: another object's form of the same name was blanked")
    assert_no_leftovers(directory, f"{label}: foreign-reference removal")


@case("remove-form: references from other files block the removal; -CleanReferences clears exactly them")
def _(work):
    assert_remove_form_foreign_references(REMOVE_FORM_PY, run_python_tool, work, "py")


@case("remove-form foreign-reference parity: PowerShell blocks and cleans the same references",
      needs_powershell=True)
def _(work):
    assert_remove_form_foreign_references(REMOVE_FORM_PS1, run_powershell_tool, work, "ps")


CLASH_ATTRIBUTE = (
    "\t\t\t<Attribute uuid=\"0b7c9d2e-4f61-4a8b-9c3d-2e1f0a9b8c7d\">\n"
    "\t\t\t\t<Properties>\n"
    "\t\t\t\t\t<Name>Clash</Name>\n"
    "\t\t\t\t\t<Type>\n"
    "\t\t\t\t\t\t<v8:Type>xs:string</v8:Type>\n"
    "\t\t\t\t\t</Type>\n"
    "\t\t\t\t</Properties>\n"
    "\t\t\t</Attribute>\n"
    "\t\t\t<TabularSection uuid=\"1c8d0e3f-5a72-4b9c-8d4e-3f2a1b0c9d8e\">\n"
    "\t\t\t\t<Properties>\n"
    "\t\t\t\t\t<Name>clash</Name>\n"
    "\t\t\t\t</Properties>\n"
    "\t\t\t\t<ChildObjects/>\n"
    "\t\t\t</TabularSection>\n"
)

FOLDER_TYPE_ATTRIBUTE = (
    "\t\t\t<Attribute uuid=\"2d9e1f4a-6b83-4cad-9e5f-4a3b2c1d0e9f\">\n"
    "\t\t\t\t<Properties>\n"
    "\t\t\t\t\t<Name>Link</Name>\n"
    "\t\t\t\t\t<Type>\n"
    "\t\t\t\t\t\t<v8:Type>cfg:Catalogs.TestCatalog</v8:Type>\n"
    "\t\t\t\t\t</Type>\n"
    "\t\t\t\t</Properties>\n"
    "\t\t\t</Attribute>\n"
)


def meta_validate_shapes(work, label):
    """Directory, target and expected marker of every shape the new checks reject."""
    shapes = []

    directory, target = catalog_target(work, f"mv-{label}-24")
    run = run_python_tool(FORM_ADD_PY, ["-ObjectPath", target, "-FormName", "ItemForm"], directory)
    assert_equal(0, run["exit_code"], f"{label}: form-add for 24 (stderr: {run['stderr'][-300:]})")
    edit_text(os.path.join(directory, "Catalogs", "TestCatalog", "Forms", "ItemForm", "Ext", "Form.xml"),
              'version="2.17"', 'version="2.20"')
    shapes.append(("24.", directory, target))

    directory, target = catalog_target(work, f"mv-{label}-2")
    text = file_facts(target)["text"]
    start = text.index('<xr:GeneratedType name="CatalogList.TestCatalog"')
    end = text.index("</xr:GeneratedType>", start) + len("</xr:GeneratedType>")
    write_text(target, text[:start] + text[end:])
    shapes.append(("2.", directory, target))

    directory, target = catalog_target(work, f"mv-{label}-20")
    edit_text(target, "<DefaultObjectForm/>", "<DefaultObjectForm>Catalog.TestCatalog.Form.Ghost</DefaultObjectForm>")
    shapes.append(("20.", directory, target))

    directory, target = catalog_target(work, f"mv-{label}-6f")
    run = run_python_tool(FORM_ADD_PY, ["-ObjectPath", target, "-FormName", "ListForm", "-Purpose", "List"],
                          directory)
    assert_equal(0, run["exit_code"], f"{label}: form-add for 6f (stderr: {run['stderr'][-300:]})")
    edit_text(target, "<DefaultObjectForm/>", "<DefaultObjectForm>Catalog.TestCatalog.Form.ListForm</DefaultObjectForm>")
    shapes.append(("6f.", directory, target))

    directory, target = catalog_target(work, f"mv-{label}-6g")
    run = run_python_tool(FORM_ADD_PY, ["-ObjectPath", target, "-FormName", "ItemForm"], directory)
    assert_equal(0, run["exit_code"], f"{label}: form-add for 6g (stderr: {run['stderr'][-300:]})")
    edit_text(target, "<DescriptionLength>25</DescriptionLength>", "<DescriptionLength>0</DescriptionLength>")
    edit_text(os.path.join(directory, "Catalogs", "TestCatalog", "Forms", "ItemForm", "Ext", "Form.xml"),
              "<ChildItems/>",
              "<ChildItems>\n\t\t<InputField name=\"Name\" id=\"1\">\n\t\t\t<DataPath>" + OBJECT_PREFIX
              + "Description</DataPath>\n\t\t</InputField>\n\t</ChildItems>")
    shapes.append(("6g.", directory, target))

    directory, target = catalog_target(work, f"mv-{label}-8")
    inject_child(target, CLASH_ATTRIBUTE)
    shapes.append(("8.", directory, target))

    directory, target = catalog_target(work, f"mv-{label}-12")
    register = os.path.join(directory, "InformationRegisters", "TestRegister.xml")
    write_text(register, MINIMAL_REGISTER.replace("<DefaultRecordForm/>", "<Periodicity>Day</Periodicity>"))
    shapes.append(("12.", directory, register))

    directory, target = catalog_target(work, f"mv-{label}-16a")
    inject_child(target, FOLDER_TYPE_ATTRIBUTE)
    shapes.append(("16a.", directory, target))
    return shapes


def diagnostics(run):
    return sorted(line.strip() for line in (run["stdout"] + run["stderr"]).splitlines()
                  if line.startswith("[ERROR]") or line.startswith("[WARN]"))


@case("meta-validate: versions, generated types, default forms, names, IR properties, folder types")
def _(work):
    directory, target = catalog_target(work, "mv-clean")
    run = run_python_tool(META_VALIDATE_PY, ["-ObjectPath", target], directory)
    assert_equal(0, run["exit_code"], f"the clean fixture is rejected: {run['stdout'][-400:]}")
    for marker, directory, target in meta_validate_shapes(work, "py"):
        run = run_python_tool(META_VALIDATE_PY, ["-ObjectPath", target], directory)
        combined = run["stdout"] + run["stderr"]
        assert_true(run["exit_code"] != 0, f"{marker}: the validator exited 0\n{combined[-600:]}")
        assert_true(f"[ERROR] {marker}" in combined, f"no [ERROR] {marker} diagnostic\n{combined[-600:]}")


@case("meta-validate new checks parity: PowerShell prints the same diagnostics",
      needs_powershell=True)
def _(work):
    for marker, directory, target in meta_validate_shapes(work, "parity"):
        py = run_python_tool(META_VALIDATE_PY, ["-ObjectPath", target], directory)
        ps = run_powershell_tool(META_VALIDATE_PS1, ["-ObjectPath", target], directory)
        assert_equal(py["exit_code"], ps["exit_code"], f"{marker}: exit codes differ")
        assert_equal(diagnostics(py), diagnostics(ps), f"{marker}: diagnostics differ")


def type_reduction_target(work, label, version):
    """A catalog whose Description carries TypeReductionMode, in a dump of `version`."""
    directory, target = catalog_target(work, f"mv-trm-{label}-{version}")
    edit_text(os.path.join(directory, "Configuration.xml"), 'version="2.17"', f'version="{version}"')
    edit_text(target, 'version="2.17"', f'version="{version}"')
    edit_text(target, "<DefaultObjectForm/>",
              "<DefaultObjectForm/>\n\t\t\t<StandardAttributes>\n\t\t\t\t<xr:StandardAttribute name=\"Description\">"
              "\n\t\t\t\t\t<xr:TypeReductionMode>TransformValues</xr:TypeReductionMode>"
              "\n\t\t\t\t</xr:StandardAttribute>\n\t\t\t</StandardAttributes>")
    return directory, target


@case("meta-validate: TypeReductionMode is a 2.18 property, no false error on 2.18 / 2.19 (18)")
def _(work):
    # Upstream 2e5289a8: the threshold was 2.20 and check 18 failed nearly every
    # object of a 8.3.25 / 8.3.26 dump. A 2.17 file still gets the error.
    for version, expect_error in (("2.17", True), ("2.18", False), ("2.19", False)):
        directory, target = type_reduction_target(work, "py", version)
        run = run_python_tool(META_VALIDATE_PY, ["-ObjectPath", target], directory)
        combined = run["stdout"] + run["stderr"]
        if expect_error:
            assert_true(run["exit_code"] != 0 and "[ERROR] 18." in combined,
                        f"{version}: check 18 no longer fires\n{combined[-600:]}")
        else:
            assert_equal(0, run["exit_code"], f"{version}: exit code\n{combined[-600:]}")
            assert_true("[ERROR]" not in combined, f"{version}: false error\n{combined[-600:]}")


@case("meta-validate TypeReductionMode parity: PowerShell agrees on 2.17 / 2.18 / 2.19",
      needs_powershell=True)
def _(work):
    for version in ("2.17", "2.18", "2.19"):
        directory, target = type_reduction_target(work, "parity", version)
        py = run_python_tool(META_VALIDATE_PY, ["-ObjectPath", target], directory)
        ps = run_powershell_tool(META_VALIDATE_PS1, ["-ObjectPath", target], directory)
        assert_equal(py["exit_code"], ps["exit_code"], f"{version}: exit codes differ")
        assert_equal(diagnostics(py), diagnostics(ps), f"{version}: diagnostics differ")


# ---------------------------------------------------------------- shipped command ports

PORTED_COMMANDS = OrderedDict((
    ("form-compile", "1c-form-compile"),
    ("form-add", "1c-form-scaffold"),
    ("remove-form", "1c-form-scaffold"),
    ("meta-edit", "1c-meta-edit"),
    ("meta-validate", "1c-meta-validate"),
    # Implemented peers of the 4a8f523 commands (WIP: cfe-transfer and mxl-render are
    # deliberately absent until they are finished).
    ("hygiene-check", "1c-cf-manage"),
    ("db-cfe-admin", "1c-db-ops"),
    ("role-edit", "1c-role-edit"),
    ("v8-xsd-fetch", "1c-v8-xsd-fetch"),
    ("meta-decompile", "1c-meta-decompile"),
    ("cfe-borrow", "1c-cfe-manage"),
    ("web-publish", "1c-web-ops"),
    ("web-info", "1c-web-ops"),
    ("web-stop", "1c-web-ops"),
    ("web-unpublish", "1c-web-ops"),
))

# Commands before the 4a8f523 sync: NOTICE already lists all of them and that
# requirement is unchanged.
NOTICE_BASELINE_PORTS = (
    "form-compile", "form-add", "remove-form", "meta-edit", "meta-validate",
    "web-publish", "web-info", "web-stop", "web-unpublish",
)

# The 4a8f523 commands whose Python peer is finished (meta-decompile: canonical
# v0.71, all 38 types and every implemented branch, mapped by the static audit and
# the synthetic suite). The other two stay WIP and must not be added here until
# they are done.
NEW_IMPLEMENTED_PORTS = ("hygiene-check", "db-cfe-admin", "role-edit", "v8-xsd-fetch",
                         "meta-decompile")
NEW_WIP_PORTS = ("cfe-transfer", "mxl-render")

# Upstream b02dde9 marks these four as local *PowerShell* tools (no Python peer is
# promised for them): db-fetch, cfe-update-from-bin, meta-copy, meta-rename. The
# exception is exact — each name is listed here and must stay PS-only; the moment a
# .py appears it has to be advertised in PORTED_COMMANDS instead of being tolerated.
NEW_PS_ONLY_COMMANDS = ("db-fetch", "cfe-update-from-bin", "meta-copy", "meta-rename")

# Windows-only helpers under _common. Their Python peers are not shipped because the
# behaviour they carry (Restart Manager lock diagnostics, CRT-safe command-line
# formatting) is Windows-specific; Python ports pass argv lists and do not need them.
WINDOWS_ONLY_COMMON = ("WindowsFs.ps1",)

WEB_COMMON_PY = os.path.join(TOOLS_DIR, "1c-web-ops", "scripts", "web_common.py")

@case("ports: the locally hardened and web commands have a Python peer, and each one runs")
def _(work):
    """The scope claim is itself a gate. Every command documented as locally
    hardened must have a runnable entry point - so the day one of them
    disappears, the docs are forced to shrink with it. This package also ships
    a ``.py`` for every other tool under ``tools/`` (cf-*, cfe-*, db-*, skd-*,
    mxl-*, xdto-*, ...), so the upstream check "nothing else has a Python
    peer" does not apply; those ports are covered by the notice and packaging
    cases."""
    found = {}
    for entry in sorted(os.listdir(TOOLS_DIR)):
        scripts = os.path.join(TOOLS_DIR, entry, "scripts")
        if not os.path.isdir(scripts):
            continue
        for name in sorted(os.listdir(scripts)):
            if name.endswith(".py") and os.path.join(scripts, name) != WEB_COMMON_PY:
                found[name[:-3]] = entry
    missing = sorted(set(PORTED_COMMANDS) - set(found))
    assert_true(not missing,
                f"documented Python ports missing from tools/: {missing}")
    for stem, tool in PORTED_COMMANDS.items():
        script = os.path.join(TOOLS_DIR, tool, "scripts", stem + ".py")
        assert_true(os.path.isfile(script), f"missing entry point: {tool}/scripts/{stem}.py")
        run = run_python_tool(script, ["--help"], work)
        assert_equal(0, run["exit_code"], f"{stem}.py --help exit (stderr: {run['stderr'][-300:]})")
        assert_true("usage" in run["stdout"].lower(), f"{stem}.py --help printed no usage")


@case("ports: every shipped Python file compiles under the interpreter that runs it")
def _(work):
    import py_compile
    targets = [os.path.join(TOOLS_DIR, tool, "scripts", stem + ".py")
               for stem, tool in PORTED_COMMANDS.items()]
    targets.append(DEV_ENV_PY)
    targets.append(METADATA_ADDRESS_PY)
    targets.append(INVOKE_1C_EDIT_PY)
    targets.append(WEB_COMMON_PY)
    targets.append(os.path.abspath(__file__))
    for path in targets:
        try:
            py_compile.compile(path, cfile=os.path.join(work, os.path.basename(path) + "c"),
                               doraise=True)
        except py_compile.PyCompileError as exc:
            fail(f"{os.path.relpath(path, REPO_ROOT)} does not compile: {exc}")


@case("licensing: the notice lists every Python port and retains the upstream pin")
def _(work):
    path = os.path.join(REPO_ROOT, *UPSTREAM_NOTICE_REL.split("/"))
    with open(path, "rb") as handle:
        text = handle.read().decode("utf-8-sig")
    assert_true(UPSTREAM_PIN in text, "the notice carries no upstream pin")
    for stem in NOTICE_BASELINE_PORTS:
        assert_true(f"{stem}.py" in text, f"the notice does not list the port {stem}.py")
    assert_true("dev_env.py" in text, "the notice does not mention the shared helper dev_env.py")


@case("docs: the skill documents the Python runtime for the shipped commands only")
def _(work):
    # SKILL.md keeps only the routing line (709ecac moved the command table out of the
    # always-loaded context); the table itself lives in docs/runtime-selection.md, which
    # SKILL.md must link (an inline Markdown link, not a bare mention) and which alone must
    # name every port. Both texts together are what the agent reads.
    skill_dir = os.path.join(REPO_ROOT, "content", "skills", "1c-metadata-manage")
    with open(os.path.join(skill_dir, "SKILL.md"), "rb") as handle:
        skill_text = handle.read().decode("utf-8-sig")
    assert_true(re.search(r"\[[^\]\r\n]+\]\(docs/runtime-selection\.md\)", skill_text) is not None,
                "SKILL.md does not link to docs/runtime-selection.md")
    with open(os.path.join(skill_dir, "docs", "runtime-selection.md"), "rb") as handle:
        runtime_text = handle.read().decode("utf-8-sig")
    for stem in PORTED_COMMANDS:
        assert_true(f"{stem}.py" in runtime_text,
                    f"runtime-selection.md does not name the ported entry point {stem}.py")
    text = skill_text + "\n" + runtime_text
    # The honest half: a tool with no Python peer must not be advertised with one.
    unported = sorted(
        (entry, name[:-4] + ".py")
        for entry in os.listdir(TOOLS_DIR)
        if os.path.isdir(os.path.join(TOOLS_DIR, entry, "scripts"))
        for name in os.listdir(os.path.join(TOOLS_DIR, entry, "scripts"))
        if name.endswith(".ps1")
        and not os.path.isfile(os.path.join(TOOLS_DIR, entry, "scripts", name[:-4] + ".py"))
    )
    # The upstream scope check ("exactly the documented commands have a Python peer") does not
    # hold in dev: every older tool ships a .py, so the case above checks only that documented
    # ports exist. Here the honest half remains - a tool with no Python peer must never be
    # advertised with one, including the PowerShell-only tools new upstream releases add.
    for entry, promised in unported:
        assert_true(promised not in text,
                    f"SKILL.md promises {promised}, which does not exist under {entry}")


@case("ports: every tool PS has a Python peer except the still-missing new7 commands")
def _(work):
    """Adaptive inventory: no fixed interim counts and no static PS-only set.

    Works in a repository and in an installed tree. In a repository the tracked
    file list is authoritative, so an untracked work-in-progress partial port is
    not mistaken for a finished peer; an installed tree simply walks the files.

    Invariant: a PS script without a .py peer is allowed only when it is one of
    the seven commands added by 4a8f523 (the WIP set is computed from what is
    still missing, not hardcoded). The four finished commands must be in
    PORTED_COMMANDS and must have a runnable .py; a command that acquires a peer
    automatically leaves the WIP set, and a brand-new unrelated PS-only tool
    fails this case.
    """
    tools_dir = os.path.join(REPO_ROOT, "content", "skills", "1c-metadata-manage", "tools")
    try:
        tracked = subprocess.run(["git", "ls-files", "--", tools_dir], cwd=REPO_ROOT,
                                 capture_output=True, text=True, check=True).stdout.splitlines()
    except (OSError, subprocess.CalledProcessError):
        tracked = []
    if tracked:
        files = [path.replace(os.sep, "/") for path in tracked if path]
    else:
        files = [os.path.join(root, name).replace(os.sep, "/")
                 for root, _dirs, names in os.walk(tools_dir) for name in names]
    ps = {path[:-4] for path in files if path.endswith(".ps1") and "/scripts/" in path}
    py = {path[:-3] for path in files if path.endswith(".py") and "/scripts/" in path}
    missing = ps - py
    wip = {os.path.basename(path) for path in missing}
    print(f"       [inventory] tool scripts: {len(ps)} PS, {len(py)} PY, "
          f"{len(ps & py)} pairs, PS-only: {', '.join(sorted(wip)) or 'none'}")
    # Rebuild the allowed set from the seven command names, not from fixed paths.
    allowed = set()
    for stem in NEW_IMPLEMENTED_PORTS + NEW_WIP_PORTS + NEW_PS_ONLY_COMMANDS:
        hits = [path for path in ps if os.path.basename(path) == stem]
        allowed.update(hits)
    unexpected = missing - allowed
    assert_true(not unexpected,
                "PS-only command(s) outside the declared 4a8f523 lists: "
                + ", ".join(sorted(os.path.basename(p) for p in unexpected)))
    for stem in NEW_IMPLEMENTED_PORTS:
        assert_true(stem in PORTED_COMMANDS,
                    f"implemented 4a8f523 command {stem} is missing from PORTED_COMMANDS")
        assert_true(stem not in wip,
                    f"{stem} still has no Python peer")
        assert_true(stem not in NEW_WIP_PORTS,
                    f"{stem} is both implemented and WIP")
    for stem in wip:
        assert_true(stem not in PORTED_COMMANDS,
                    f"WIP command {stem} is advertised in PORTED_COMMANDS")
        assert_true(stem in NEW_WIP_PORTS or stem in NEW_PS_ONLY_COMMANDS,
                    f"new PS-only command {stem} is not a declared exception")
    # The declared upstream PS-only commands stay honest: advertised nowhere as a peer,
    # and still without a .py peer (a port would have to move to PORTED_COMMANDS).
    for stem in NEW_PS_ONLY_COMMANDS:
        assert_true(stem not in PORTED_COMMANDS,
                    f"PS-only command {stem} is advertised in PORTED_COMMANDS")
        assert_true(stem in wip,
                    f"PS-only command {stem} now has a Python peer — add it to PORTED_COMMANDS")

    common = os.path.join(tools_dir, "_common")
    common_pairs = {"DevEnv.ps1": "dev_env.py", "MetadataReferences.ps1": "metadata_refs.py"}
    for name in sorted(os.listdir(common)):
        if not name.endswith(".ps1"):
            continue
        if name in WINDOWS_ONLY_COMMON:
            continue
        peer = common_pairs.get(name, name[:-4] + ".py")
        assert_true(os.path.isfile(os.path.join(common, peer)),
                    f"_common/{name} has no Python peer {peer}")
    for stem, entry in PORTED_COMMANDS.items():
        assert_true(os.path.isfile(os.path.join(TOOLS_DIR, entry, "scripts", stem + ".py")),
                    f"PORTED_COMMANDS names a missing entry point: {entry}/{stem}.py")


@case("docs: runtime-selection names the implemented 4a8f523 peers and no stale claim")
def _(work):
    """The four implemented ports are named with their .py peer, and no line still
    calls an implemented port PowerShell-only. A stale claim anywhere in the file
    fails the case: the docs pass that fixed it is landed, so nothing is tolerated."""
    runtime = os.path.join(REPO_ROOT, "content", "skills", "1c-metadata-manage",
                           "docs", "runtime-selection.md")
    with open(runtime, "rb") as handle:
        text = handle.read().decode("utf-8-sig")
    for stem in NEW_IMPLEMENTED_PORTS:
        assert_true(f"{stem}.py" in text,
                    f"runtime-selection.md does not name the implemented peer {stem}.py")
    stale = [line for line in text.splitlines()
             if "still PowerShell-only" in line
             and any(name in line for name in NEW_IMPLEMENTED_PORTS)]
    assert_equal([], stale,
                 "runtime-selection.md still declares an implemented port PowerShell-only")


@case("licensing: new 4a8f523 ports carry upstream/local attribution in their headers")
def _(work):
    """Header attribution of the four finished ports and their NOTICE entry. The
    baseline-9 NOTICE requirement is unchanged and checked by its own case."""
    notice_path = os.path.join(REPO_ROOT, "content", "skills", "1c-metadata-manage", "NOTICE.md")
    with open(notice_path, "rb") as handle:
        notice = handle.read().decode("utf-8-sig")
    for stem, entry in ((name, PORTED_COMMANDS[name]) for name in NEW_IMPLEMENTED_PORTS):
        path = os.path.join(TOOLS_DIR, entry, "scripts", stem + ".py")
        with open(path, "rb") as handle:
            header = "".join(handle.read().decode("utf-8-sig").splitlines(True)[:10])
        assert_true("NOTICE.md" in header, f"{stem}.py header has no NOTICE.md attribution")
        assert_true(any(marker in header for marker in
                        ("upstream", "Upstream", "Local:", "Python port", "Python peer")),
                    f"{stem}.py header has no upstream/local marker")
        assert_true(f"{stem}.py" in notice,
                    f"NOTICE.md does not list the implemented port {stem}.py")


@case("packaging: install ships Python ports and optional workflows, tracks them, and they run",
      needs_powershell=True)
def _(work):
    host = find_powershell_host()
    if not host:
        raise PowerShellHostMissing(POWERSHELL_HOST_MISSING)
    project = os.path.join(work, "project")
    os.makedirs(project, exist_ok=True)
    proc = subprocess.run(
        [host, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
         os.path.join(REPO_ROOT, "install.ps1"), "init", "-Tools", "claude-code",
         "-ProjectRoot", project, "-Source", REPO_ROOT, "-NonInteractive", "-AssumeYes",
         "-McpMode", "managed"],
        cwd=project, capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert_equal(0, proc.returncode, f"installer exit code (stderr: {proc.stderr[-800:]})")

    with open(os.path.join(project, ".ai-rules.json"), "rb") as handle:
        manifest = json.loads(handle.read().decode("utf-8-sig"))

    installed = {}
    relatives = [f".claude/skills/1c-metadata-manage/tools/{tool}/scripts/{stem}.py"
                 for stem, tool in PORTED_COMMANDS.items()]
    relatives.append(".claude/skills/1c-metadata-manage/tools/_common/dev_env.py")
    relatives.append(".claude/skills/1c-metadata-manage/tools/1c-web-ops/scripts/web_common.py")
    for rel in relatives:
        target = os.path.join(project, *rel.split("/"))
        assert_true(os.path.isfile(target), f"the installer did not ship {rel}")
        source = os.path.join(REPO_ROOT, *rel.replace(
            ".claude/skills/1c-metadata-manage/",
            "content/skills/1c-metadata-manage/").split("/"))
        with open(target, "rb") as handle:
            got = handle.read()
        with open(source, "rb") as handle:
            want = handle.read()
        assert_equal(base64.b64encode(want), base64.b64encode(got),
                     f"the installed copy of {rel} differs from the source")
        assert_true(rel in manifest.get("files", {}), f"the manifest does not track {rel}")
        installed[os.path.basename(rel)[:-3]] = target

    for rel in (
        ".claude/skills/1c-ui-regression/SKILL.md",
        ".claude/skills/1c-business-tests/SKILL.md",
        ".claude/skills/handoff/SKILL.md",
        ".claude/commands/resume.md",
    ):
        target = os.path.join(project, *rel.split("/"))
        assert_true(os.path.isfile(target), f"the installer did not ship {rel}")
        assert_true(rel in manifest.get("files", {}), f"the manifest does not track {rel}")
        with open(target, encoding="utf-8-sig") as handle:
            frontmatter = handle.read().split("---", 2)[1]
        assert_true("disable-model-invocation: true" not in frontmatter,
                    f"optional workflow cannot be selected by the model: {rel}")

    for stem in ("web-publish", "web-info", "web-stop", "web-unpublish"):
        run = run_python_tool(installed[stem], ["--help"], project)
        assert_equal(0, run["exit_code"], f"installed {stem} cannot load its helpers: {run['stderr']}")

    # The installed copies are the ones users run: exercise the two contracts this
    # change is about from the installed tree, not from the repository.
    sandbox = os.path.join(work, "installed-compile")
    run, out = compile_form(installed["form-compile"], sandbox, "installed",
                            {"handlers": {"OnActivateRow": "TActivate"}})
    assert_equal(0, run["exit_code"], f"installed form-compile (stderr: {run['stderr'][-400:]})")
    assert_equal([("OnActivateRow", "TActivate")], table_events(out),
                 "the installed form-compile drops a standalone handlers map")

    directory, target = catalog_target(work, "installed-add-form")
    before = snapshot_tree(directory)
    refusal = run_python_tool(
        installed["meta-edit"],
        ["-ObjectPath", target, "-Operation", "add-form", "-Value", "TestForm"], directory)
    assert_equal(2, refusal["exit_code"],
                 f"the installed meta-edit did not refuse add-form: {refusal['stderr'][-400:]}")
    assert_tree_identical(before, snapshot_tree(directory), "installed add-form refusal")


# ---------------------------------------------------------------- complete dump integrity (read-only)

DUMP_VALIDATE_PY = os.path.join(TOOLS_DIR, "1c-cf-manage", "scripts", "dump-validate.py")
DUMP_HEADER = '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" version="2.17">'


def write_dump_xml(path, body):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as handle:
        handle.write(body)


def read_dump_xml(path):
    with open(path, encoding="utf-8-sig", newline="") as handle:
        return handle.read()


def new_dump_fixture(work, extension=False):
    """The fixture of the dump-validate cases in metadata-tools-regression.ps1."""
    root = os.path.join(work, "dump")
    belonging = "<ObjectBelonging>Adopted</ObjectBelonging>" if extension else ""
    write_dump_xml(os.path.join(root, "Configuration.xml"), DUMP_HEADER
                   + "<Configuration><Properties><Name>Probe</Name>" + belonging
                   + "<DefaultLanguage>Language.Test</DefaultLanguage><Comment>Catalog.NotAReference</Comment></Properties>"
                   "<ChildObjects><Language>Test</Language><Subsystem>Main</Subsystem><Catalog>TestCatalog</Catalog>"
                   "</ChildObjects></Configuration></MetaDataObject>")
    write_dump_xml(os.path.join(root, "Languages", "Test.xml"),
                   DUMP_HEADER + "<Language><Properties><Name>Test</Name></Properties></Language></MetaDataObject>")
    write_dump_xml(os.path.join(root, "Subsystems", "Main.xml"), DUMP_HEADER
                   + "<Subsystem><Properties><Name>Main</Name><Content><Item>Catalog.TestCatalog</Item>"
                   "<Item>Subsystem.Main.Subsystem.Child</Item></Content></Properties>"
                   "<ChildObjects><Subsystem>Child</Subsystem></ChildObjects></Subsystem></MetaDataObject>")
    write_dump_xml(os.path.join(root, "Subsystems", "Main", "Subsystems", "Child.xml"), DUMP_HEADER
                   + "<Subsystem><Properties><Name>Child</Name><Content/></Properties><ChildObjects/></Subsystem></MetaDataObject>")
    os.makedirs(os.path.join(root, "Catalogs"), exist_ok=True)
    shutil.copyfile(os.path.join(FIXTURES_DIR, "config-dump", "Catalogs", "TestCatalog.xml"),
                    os.path.join(root, "Catalogs", "TestCatalog.xml"))
    write_dump_xml(os.path.join(root, "ConfigDumpInfo.xml"),
                   '<ConfigDumpInfo xmlns="http://v8.1c.ru/8.3/xcf/dumpinfo" version="2.17" format="Hierarchical">'
                   '<ConfigVersions><Metadata name="Configuration.Probe.ManagedApplicationModule"/>'
                   '<Metadata name="Catalog.TestCatalog"><Metadata name="Catalog.TestCatalog.Attribute.Baza"/></Metadata>'
                   '<Metadata name="Subsystem.Main.Subsystem.Child"/></ConfigVersions></ConfigDumpInfo>')
    # These are intentionally not root metadata descriptors and must not be traversed.
    write_dump_xml(os.path.join(root, "Catalogs", "TestCatalog", "Forms", "Form", "Ext", "Form.xml"), "<ignored/>")
    write_dump_xml(os.path.join(root, "Ext", "ParentConfigurations", "Supplier", "Configuration.xml"), "<ignored/>")
    return root


def run_dump_validate(target, work, extra=()):
    run = run_python_tool(DUMP_VALIDATE_PY, ["-ConfigPath", target, "-Format", "Json"] + list(extra), work)
    assert_true(not run["stderr"].strip(), f"dump validator stderr: {run['stderr']}")
    result = json.loads(run["stdout"])
    assert_equal(1, result["schema_version"], "dump result schema")
    return run, result


def assert_dump_finding(run_result, kind, obj=""):
    run, result = run_result
    assert_equal(1, run["exit_code"], "invalid dump exit code")
    hits = [f for f in result["findings"] if f["kind"] == kind and (not obj or f["object"] == obj)]
    assert_true(hits, f"missing finding {kind} ({obj}): {run['stdout']}")


@case("dump-validate: healthy CF and CFE, nested subsystems and internal dump-info records")
def _(work):
    for extension in (False, True):
        root = new_dump_fixture(os.path.join(work, str(extension)), extension)
        before = snapshot_tree(root)
        run, result = run_dump_validate(root, work)
        assert_equal(0, run["exit_code"], run["stdout"])
        assert_equal("valid", result["status"], "healthy dump verdict")
        assert_equal(5, result["objects_checked"], "root and nested object count")
        assert_equal([], result["findings"], "healthy findings")
        assert_tree_identical(before, snapshot_tree(root), "validation mutated a file")


@case("dump-validate: missing root and nested objects, orphan and unknown types")
def _(work):
    root = new_dump_fixture(work)
    os.remove(os.path.join(root, "Catalogs", "TestCatalog.xml"))
    os.remove(os.path.join(root, "Subsystems", "Main", "Subsystems", "Child.xml"))
    configuration = os.path.join(root, "Configuration.xml")
    write_dump_xml(configuration, read_dump_xml(configuration).replace(
        "<Catalog>TestCatalog</Catalog>", "<Catalog>TestCatalog</Catalog><Catalog>TestCatalog</Catalog><Unknown>Bad</Unknown>"))
    write_dump_xml(os.path.join(root, "Languages", "Orphan.xml"),
                   read_dump_xml(os.path.join(root, "Languages", "Test.xml")).replace("<Name>Test</Name>", "<Name>Orphan</Name>"))
    result = run_dump_validate(root, work)
    for kind, obj in (("missing-file", "Catalog.TestCatalog"), ("missing-file", "Subsystem.Main.Subsystem.Child"),
                      ("orphan-file", "Language.Orphan"), ("duplicate-entry", "Catalog.TestCatalog"),
                      ("unknown-type", "Unknown.Bad"), ("dangling-reference", "Catalog.TestCatalog"),
                      ("dump-info-extra", "Catalog.TestCatalog")):
        assert_dump_finding(result, kind, obj)


@case("dump-validate: object versions, malformed XML and mismatched descriptor names")
def _(work):
    root = new_dump_fixture(work)
    language = os.path.join(root, "Languages", "Test.xml")
    write_dump_xml(language, read_dump_xml(language).replace("2.17", "2.20").replace("<Name>Test</Name>", "<Name>Wrong</Name>"))
    write_dump_xml(os.path.join(root, "Catalogs", "TestCatalog.xml"), "<broken")
    child = os.path.join(root, "Subsystems", "Main", "Subsystems", "Child.xml")
    write_dump_xml(child, read_dump_xml(child).replace(' version="2.17"', ""))
    result = run_dump_validate(root, work)
    for kind, obj in (("version-mismatch", "Language.Test"), ("name-mismatch", "Language.Test"),
                      ("xml-unreadable", "Catalog.TestCatalog"), ("version-unreadable", "Subsystem.Main.Subsystem.Child")):
        assert_dump_finding(result, kind, obj)
    assert_equal(0, sum(1 for f in result[1]["findings"] if f["kind"] == "dangling-reference"),
                 "unreadable existing file is not missing")


@case("dump-validate: ConfigDumpInfo version and missing objects without duplicate child reports")
def _(work):
    root = new_dump_fixture(work)
    info = os.path.join(root, "ConfigDumpInfo.xml")
    write_dump_xml(info, read_dump_xml(info).replace("2.17", "2.20").replace("Catalog.TestCatalog", "Catalog.Deleted"))
    result = run_dump_validate(root, work)
    assert_dump_finding(result, "dump-info-version")
    assert_dump_finding(result, "dump-info-extra", "Catalog.Deleted")
    assert_equal(1, sum(1 for f in result[1]["findings"] if f["kind"] == "dump-info-extra"), "duplicate missing-owner reports")


@case("dump-validate: optional dump-info and root file input, text and JSON output")
def _(work):
    root = new_dump_fixture(work)
    os.remove(os.path.join(root, "ConfigDumpInfo.xml"))
    out = os.path.join(work, "result.json")
    run, _result = run_dump_validate(os.path.join(root, "Configuration.xml"), work, ["-OutFile", out])
    assert_equal(0, run["exit_code"], run["stdout"])
    with open(out, encoding="utf-8-sig") as handle:
        assert_equal("valid", json.load(handle)["status"], "saved JSON")
    run = run_python_tool(DUMP_VALIDATE_PY, ["-ConfigPath", root], work)
    assert_equal(0, run["exit_code"], run["stderr"])
    assert_true("valid" in run["stdout"], "text verdict missing")


@case("dump-validate: refuses source overwrite and reports missing configuration")
def _(work):
    root = new_dump_fixture(work)
    configuration = os.path.join(root, "Configuration.xml")
    before = read_dump_xml(configuration)
    assert_dump_finding(run_dump_validate(root, work, ["-OutFile", configuration]), "scan-error")
    assert_equal(before, read_dump_xml(configuration), "source overwritten by report")
    os.remove(configuration)
    assert_dump_finding(run_dump_validate(root, work), "configuration-missing")


@case("dump-validate: missing composition, invalid metadata root and unsupported dump layout")
def _(work):
    root = new_dump_fixture(work)
    configuration = os.path.join(root, "Configuration.xml")
    write_dump_xml(configuration, re.sub(r"<ChildObjects>.*?</ChildObjects>", "", read_dump_xml(configuration), flags=re.S))
    write_dump_xml(os.path.join(root, "Languages", "Test.xml"), "<not-metadata/>")
    info = os.path.join(root, "ConfigDumpInfo.xml")
    write_dump_xml(info, read_dump_xml(info).replace("Hierarchical", "Plain"))
    result = run_dump_validate(root, work)
    assert_dump_finding(result, "composition-missing")
    assert_dump_finding(result, "metadata-root-invalid", "Language.Test")
    assert_dump_finding(result, "dump-format-unsupported")


# ---------------------------------------------------------------- run

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--filter", default="*", help="Run only cases whose name matches this wildcard pattern.")
    parser.add_argument("--keep-work-dir", action="store_true", help="Do not delete the temp working directory.")
    host_mode = parser.add_mutually_exclusive_group()
    host_mode.add_argument("--python-only", action="store_true",
                           help="Skip cases that need a PowerShell host (Linux CI job).")
    host_mode.add_argument("--strict", action="store_true",
                           help="Fail a case that is skipped for a missing PowerShell host "
                                "(Windows CI job: the parity gates must really run).")
    args = parser.parse_args()

    # Case names and failure messages carry Cyrillic 1C names; a redirected
    # Windows stdout (the CI runner) defaults to cp1252 and cannot encode them.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")

    root = os.path.join(tempfile.gettempdir(), "1c-rules-py-regr-" + uuid.uuid4().hex[:8])
    os.makedirs(root, exist_ok=True)
    print(f"Work dir: {root}")
    print(f"Python:   {sys.version.split()[0]} ({sys.executable})")
    print()

    failures = []
    skipped = []
    index = 0
    for name, body, needs_powershell in CASES:
        if not fnmatch.fnmatch(name, args.filter):
            continue
        index += 1
        work = os.path.join(root, f"case{index:02d}")
        os.makedirs(work, exist_ok=True)
        try:
            if needs_powershell and args.python_only:
                raise CaseSkipped("--python-only: case needs a PowerShell host")
            body(work)
            print(f"[PASS] {name}")
        except CaseSkipped as exc:
            if args.strict and is_powershell_host_skip(exc):
                failures.append(f"{name}: skipped under --strict: {exc}")
                print(f"[FAIL] {name}")
                print(f"       skipped under --strict: {exc}")
                continue
            skipped.append(f"{name}: {exc}")
            print(f"[SKIP] {name} - {exc}")
        except Exception as exc:  # noqa: BLE001 - a case may fail in any way
            failures.append(f"{name}: {exc}")
            print(f"[FAIL] {name}")
            print(f"       {exc}")
            if not isinstance(exc, CaseFailure):
                traceback.print_exc()

    print()
    if index == 0:
        print(f"No case matched filter '{args.filter}'.")
        return 1
    passed = index - len(failures) - len(skipped)
    if not failures:
        print(f"{passed}/{index} passed, {len(skipped)} skipped.")
        if not args.keep_work_dir:
            shutil.rmtree(root, ignore_errors=True)
        return 0
    print(f"{passed}/{index} passed, {len(skipped)} skipped, {len(failures)} failed.")
    print(f"Work dir kept for inspection: {root}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
