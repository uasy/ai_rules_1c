#!/usr/bin/env python3
# db-load-dt v1.26 — Load 1C information base from DT file
# Synced with db-load-dt.ps1 v1.26 (upstream 4a8f523): a relative -InputFile resolves from
# the working directory, a relative -InfoBasePath from the project root and only absolute paths
# reach the platform, the matching .v8-project.json record supplies the platform version, batch
# commands are refused in the extra arguments.
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Local: the ibcmd branch also restores into an existing DBMS infobase without a 1C cluster
#        (-Dbms / -DbServer / -DbName / -DbUser / -DbPassword) and takes -IbcmdDataPath /
#        -IbcmdTempPath. db-load-dt.ps1 has none of this. A new infobase from a DT is
#        db-create -UseTemplate (with -Locale).

import argparse
import atexit
import glob
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "..", "_common"))
import dev_env  # noqa: E402
import platform_args  # noqa: E402


def _find_project_v8path():
    """Walk up from CWD to find .v8-project.json and read its v8path."""
    d = os.getcwd()
    while True:
        pf = os.path.join(d, ".v8-project.json")
        if os.path.isfile(pf):
            try:
                with open(pf, encoding="utf-8-sig") as f:
                    data = json.load(f)
                v = data.get("v8path")
                if v:
                    return v
            except Exception:
                pass
            return None
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def _version_dir(p):
    """Version dir for both Windows (.../1cv8/<ver>/bin/1cv8.exe) and *nix (.../1cv8/<ver>/1cv8)."""
    parent = os.path.dirname(p)
    if os.path.basename(parent).lower() == "bin":
        parent = os.path.dirname(parent)
    return os.path.basename(parent)


def _version_key(p):
    """Numeric sort key from version dir name."""
    return [int(x) for x in re.findall(r"\d+", _version_dir(p))]


# --- Upstream 4a8f523 contracts ---------------------------------------------
# platform_args.py is shared with tools outside this port, so the helpers below
# are repeated in the paired db-* scripts — same as the .ps1 copies upstream.

_PROJECT_MARKERS = (".dev.env", ".v8-project.json")
V8_BATCH_KEYS = [
    "/CheckConfig", "/CheckModules", "/CheckCanApplyConfigurationExtensions",
    "/DumpDBCfgList", "/DeleteCfg", "/UpdateCfg", "/CompareCfg", "/MergeCfg",
    "/ManageCfgSupport", "/RollbackCfg", "/ConvertFiles",
]


def find_project_root(start=None):
    """Nearest directory with .dev.env or .v8-project.json walking up; the start directory
    (normally the working directory) when neither exists — upstream canon."""
    origin = os.path.abspath(start or os.getcwd())
    d = origin
    while True:
        if any(os.path.isfile(os.path.join(d, m)) for m in _PROJECT_MARKERS):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return origin
        d = parent


def _same_path(a, b):
    try:
        na = os.path.normcase(os.path.normpath(os.path.abspath(a))).rstrip("\\/")
        nb = os.path.normcase(os.path.normpath(os.path.abspath(b))).rstrip("\\/")
    except Exception:
        return False
    return na == nb


def find_project_db(info_base_path="", server="", ref=""):
    """The .v8-project.json databases[] record matching this connection, or None."""
    d = os.getcwd()
    while True:
        pf = os.path.join(d, ".v8-project.json")
        if os.path.isfile(pf):
            try:
                with open(pf, encoding="utf-8-sig") as f:
                    proj = json.load(f)
            except Exception:
                return None
            for rec in proj.get("databases") or []:
                if info_base_path and rec.get("path"):
                    if _same_path(os.path.join(d, str(rec["path"])), info_base_path):
                        return rec
                if server and ref and rec.get("server") and rec.get("ref"):
                    if (str(rec["server"]).lower() == server.lower()
                            and str(rec["ref"]).lower() == ref.lower()):
                        return rec
            return None
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def _is_absolute(p):
    return bool(os.path.isabs(p) or re.match(r"^[A-Za-z]:[\\/]", p) or p.startswith("\\\\"))


def resolve_infobase_path(path):
    """A relative -InfoBasePath is relative to the project root; the platform always gets
    an absolute path (ibcmd would resolve a relative --db-path from its --data directory)."""
    path = platform_args.clean_infobase_path(path, "-InfoBasePath")
    if not path:
        return path
    if not _is_absolute(path):
        path = os.path.join(find_project_root(), path)
    path = os.path.abspath(path)
    if len(path) > 3:
        path = path.rstrip("\\/")
    return path


def resolve_work_path(path):
    """A relative file/directory argument is relative to the working directory (upstream);
    only an absolute path reaches the platform."""
    if not path:
        return path
    if not _is_absolute(path):
        path = os.path.abspath(os.path.join(os.getcwd(), path))
    if len(path) > 3:
        path = path.rstrip("\\/")
    return os.path.abspath(path)


def reject_batch_commands(extra_args, engine):
    """A Designer command line runs only its LAST batch command: one smuggled through the
    additional arguments would replace the skill's own operation while /DumpResult says 0."""
    if engine == "ibcmd":
        return
    for tok in extra_args:
        for key in V8_BATCH_KEYS:
            if platform_args.key_matches(tok, key):
                print("Error: %s is a batch command; passed via -AdditionalV8Arguments it "
                      "would replace the skill's own operation (a command line runs only its "
                      "last batch command)" % key, file=sys.stderr)
                sys.exit(1)


def resolve_v8path(v8path, db_record=None):
    """Resolve path to a 1C executable (1cv8; ibcmd only when given explicitly)."""
    if not v8path:
        # 1c-rules: .dev.env is the single source of truth and wins over
        # .v8-project.json (the matching database record's v8path, then the root).
        v8path = dev_env.get_value('PLATFORM_PATH')
        if not v8path and db_record:
            v8path = db_record.get('v8path') or ""
        if not v8path:
            v8path = _find_project_v8path()
    if not v8path:
        if os.name == "nt":
            candidates = (
                glob.glob(r"C:\Program Files\1cv8\*\bin\1cv8.exe")
                + glob.glob(r"C:\Program Files (x86)\1cv8\*\bin\1cv8.exe")
            )
        else:
            # PY-only: PS-порт на *nix не исполняется, поэтому *nix-раскладки нет в .ps1.
            candidates = glob.glob("/opt/1cv8/*/*/1cv8") + glob.glob("/opt/1cv8/*/1cv8")
            # Real Linux packages install to /opt/1cv8/<arch>/<ver>/1cv8 (two levels,
            # e.g. /opt/1cv8/x86_64/8.3.27.2074/1cv8) — the single-level glob below is
            # kept only as a fallback for a non-standard flat layout.
        if candidates:
            v8path = max(candidates, key=_version_key)
            print(f"Auto-selected platform {_version_dir(v8path)}: {v8path}")
        else:
            print("Error: 1C executable not found. Specify -V8Path", file=sys.stderr)
            sys.exit(1)
    if os.path.isdir(v8path):
        # PY-only: на *nix исполняемый называется "1cv8" (без .exe); ibcmd — только явным путём.
        exe = "1cv8.exe" if os.name == "nt" else "1cv8"
        v8path = os.path.join(v8path, exe)
    if not os.path.isfile(v8path):
        print(f"Error: 1C executable not found at {v8path}", file=sys.stderr)
        sys.exit(1)
    return v8path


IBCMD_NOUSER_HINT = (
    "[ibcmd] No -UserName/-Password given; the infobase may require authentication. "
    "On Windows ibcmd reads credentials from the console (stdin is ignored), so this "
    "call may block instead of failing. If it does not return promptly, abort and "
    "re-run with -UserName and -Password.\n"
)


def run_ibcmd(cmd, has_username=False, warn_no_user=True):
    """Run an ibcmd command non-interactively.

    input="" closes stdin (EOF) so ibcmd's auth prompt fast-fails instead of hanging.
    On Windows without -UserName ibcmd reads the console directly and may still block —
    that residual case is flagged via IBCMD_NOUSER_HINT (model-facing).
    """
    if warn_no_user and os.name == "nt" and not has_username:
        sys.stderr.write(IBCMD_NOUSER_HINT)
        sys.stderr.flush()
    return subprocess.run(cmd, input="", capture_output=True, encoding="utf-8", errors="replace")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        description="Load 1C information base from DT file",
        allow_abbrev=False,
    )
    parser.add_argument("-V8Path", default="")
    parser.add_argument("-InfoBasePath", default="")
    parser.add_argument("-InfoBaseServer", default="")
    parser.add_argument("-InfoBaseRef", default="")
    parser.add_argument("-UserName", default="")
    parser.add_argument("-Password", default="")
    parser.add_argument("-InputFile", required=True)
    parser.add_argument("-JobsCount", type=int, default=0)
    parser.add_argument("-UnlockCode", default="")
    parser.add_argument("-AdditionalV8Arguments", action="append", default=[],
                        help="Extra 1cv8 arguments (comma-separated or repeated). "
                             "A value starting with '-' needs the -Flag=value form.")
    parser.add_argument("-AdditionalIbcmdArguments", action="append", default=[],
                        help="Extra ibcmd arguments, --key=value form "
                             "(comma-separated or repeated). Use -Flag=value to pass them.")
    platform_args.add_ibcmd_connection_arguments(parser, with_locale=False)
    args = parser.parse_args()

    args.InfoBasePath = resolve_infobase_path(args.InfoBasePath)
    args.InputFile = resolve_work_path(args.InputFile)
    db_record = find_project_db(args.InfoBasePath, args.InfoBaseServer, args.InfoBaseRef)
    v8path = resolve_v8path(args.V8Path, db_record)
    engine = "ibcmd" if os.path.basename(v8path).lower().startswith("ibcmd") else "1cv8"
    extra_args = platform_args.resolve_extra_args(
        engine, args.AdditionalV8Arguments, args.AdditionalIbcmdArguments)
    reject_batch_commands(extra_args, engine)

    # --- Validate connection ---
    ib_conn, is_dbms, db_secrets = platform_args.ibcmd_connection(args, engine, extra_args)
    if engine != "ibcmd" and not args.InfoBasePath and (not args.InfoBaseServer or not args.InfoBaseRef):
        print("Error: specify -InfoBasePath or -InfoBaseServer + -InfoBaseRef", file=sys.stderr)
        sys.exit(1)

    # --- Validate input file ---
    if not os.path.isfile(args.InputFile):
        print(f"Error: input file not found: {args.InputFile}", file=sys.stderr)
        sys.exit(1)

    # --- ibcmd branch (file or DBMS infobase, no 1C cluster) ---
    if engine == "ibcmd":
        def make_data_dir():
            d = tempfile.mkdtemp(prefix="ibcmd_data_")
            atexit.register(shutil.rmtree, d, ignore_errors=True)
            return d
        work_dirs = platform_args.ibcmd_work_dirs(args, make_data_dir)
        secrets = [args.Password, args.UserName] + db_secrets

        # --create-database creates the database AND registers the infobase in it, so it
        # fails with "уже зарегистрирована" on an infobase that already exists. A file
        # target without 1Cv8.1CD keeps the upstream create-on-restore; a DBMS target must
        # already hold an infobase — a new one is db-create -UseTemplate <dt> -Locale.
        target_new = not is_dbms and not os.path.isfile(os.path.join(args.InfoBasePath, "1Cv8.1CD"))

        arguments = ["infobase", "restore"] + ib_conn
        if target_new:
            arguments.append("--create-database")
        if args.UserName:
            arguments.append(f"--user={args.UserName}")
        if args.Password:
            arguments.append(f"--password={args.Password}")
        arguments.append(args.InputFile)
        arguments = arguments + work_dirs + extra_args
        print("Running: ibcmd " + platform_args.protect_secrets(
            ' '.join(platform_args.format_args_for_display(arguments, engine)), secrets))
        result = run_ibcmd([v8path] + arguments, bool(args.UserName))
        if result.returncode == 0:
            print(f"Information base restored successfully from: {args.InputFile}")
        else:
            hint = ("; a new DBMS infobase is created by db-create -UseTemplate <dt> -Locale ru_RU"
                    if is_dbms else "")
            print(f"Error restoring information base (code: {result.returncode}){hint}", file=sys.stderr)
        if result.stdout:
            print(result.stdout)
        if result.stderr:
            print(result.stderr, file=sys.stderr)
        sys.exit(result.returncode)

    # --- Temp dir ---
    temp_dir = os.path.join(tempfile.gettempdir(), f"db_load_dt_{random.randint(0, 999999)}")
    os.makedirs(temp_dir, exist_ok=True)

    try:
        # --- Build arguments ---
        arguments = ["DESIGNER"]

        if args.InfoBaseServer and args.InfoBaseRef:
            arguments.extend(["/S", f"{args.InfoBaseServer}/{args.InfoBaseRef}"])
        else:
            arguments.extend(["/F", args.InfoBasePath])

        if args.UserName:
            arguments.append(f"/N{args.UserName}")
        if args.Password:
            arguments.append(f"/P{args.Password}")
        if args.UnlockCode:
            arguments.append(f"/UC{args.UnlockCode}")

        arguments.extend(["/RestoreIB", args.InputFile])
        if args.JobsCount > 0:
            arguments.extend(["-JobsCount", str(args.JobsCount)])

        # --- Output ---
        out_file = os.path.join(temp_dir, "load_dt_log.txt")
        arguments.extend(["/Out", out_file])
        result_file = os.path.join(temp_dir, "batch_result.txt")
        arguments.extend(["/DumpResult", result_file])
        arguments.append("/DisableStartupDialogs")

        # --- Execute ---
        arguments = arguments + extra_args
        print("Running: 1cv8.exe " + platform_args.protect_secrets(
            ' '.join(platform_args.format_args_for_display(arguments, engine)),
            [args.Password, args.UserName]))
        result = subprocess.run(
            [v8path] + arguments,
            capture_output=True,
            text=True,
        )
        exit_code = result.returncode
        # The platform's own batch verdict (/DumpResult) before the exit code.
        exit_code = platform_args.batch_verdict(exit_code, result_file)

        # --- Result ---
        if exit_code == 0:
            print(f"Information base restored successfully from: {args.InputFile}")
        else:
            print(f"Error restoring information base (code: {exit_code})", file=sys.stderr)

        if os.path.isfile(out_file):
            try:
                with open(out_file, "r", encoding="utf-8-sig") as f:
                    log_content = f.read()
                if log_content:
                    print("--- Log ---")
                    print(log_content)
                    print("--- End ---")
            except Exception:
                pass

        sys.exit(exit_code)

    finally:
        if os.path.isdir(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
