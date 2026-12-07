#!/usr/bin/env python3
# db-update v1.31 — Update 1C database configuration
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Synced with db-update.ps1 v1.31 (upstream 4a8f523): -Dynamic on/off/yes/no/+/-
#        (auto|disable too), -SessionTerminate disable|prompt|force right after /UpdateDBCfg,
#        repository credentials (-Repository* / .dev.env REPOSITORY_* / registry record),
#        -ApplyCheck|-NoApplyCheck, -StrictLog, log failures always exit 1, a relative
#        -InfoBasePath resolves from the project root and only an absolute path reaches the
#        platform, batch commands are refused in the extra arguments.
# Local: the ibcmd branch also applies to a DBMS infobase without a 1C cluster (-Dbms /
#        -DbServer / -DbName / -DbUser / -DbPassword) and takes -IbcmdDataPath / -IbcmdTempPath;
#        -SessionTerminate drives session termination for both engines. db-update.ps1 has none
#        of the DBMS part.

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


# --- Upstream 4a8f523 contracts (db-update.ps1 v1.31) ------------------------
# platform_args.py is shared with tools outside this port, so the helpers below
# are repeated in the paired db-* scripts — same as the .ps1 copies upstream.

_PROJECT_MARKERS = (".dev.env", ".v8-project.json")
V8_BATCH_KEYS = [
    "/CheckConfig", "/CheckModules", "/CheckCanApplyConfigurationExtensions",
    "/DumpDBCfgList", "/DeleteCfg", "/UpdateCfg", "/CompareCfg", "/MergeCfg",
    "/ManageCfgSupport", "/RollbackCfg", "/ConvertFiles",
]
SILENT_REJECTION_PATTERNS = [
    "Неверное свойство объекта метаданных",
    "не входит в состав объекта метаданных",
    "Неизвестное имя типа",
    "Неизвестный объект метаданных",
    "Ни один из документов не является регистратором для регистра",
    "Неверное значение перечисления",
    "не может быть приведен к типу",
    "Для работы с конфигурацией необходима версия платформы не меньше",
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


def repository_settings(args, db_record, extension=""):
    """-Repository* > .dev.env REPOSITORY_* (main configuration) > registry record.
    An extension's own repository is described only by the registry."""
    rec = None
    if db_record:
        if extension:
            for ext in db_record.get("extensions") or []:
                if str(ext.get("name", "")).lower() == extension.lower():
                    rec = ext.get("repository")
                    break
        else:
            rec = db_record.get("repository")
    if not extension:
        env_path = dev_env.get_value("REPOSITORY_PATH")
        if env_path:
            rec = {"path": env_path,
                   "user": dev_env.get_value("REPOSITORY_USER"),
                   "password": dev_env.get_value("REPOSITORY_PASSWORD")}
    rec = rec or {}
    path = args.RepositoryPath or rec.get("path") or ""
    user = args.RepositoryUser or rec.get("user") or ""
    password = args.RepositoryPassword or rec.get("password") or ""
    return {"path": str(path).strip().strip('"') if path else "",
            "user": user, "password": password}


def repository_args(repo):
    """Repository access keys as key/value argument pairs, not a glued token: the canonical
    Designer invocation is `/ConfigurationRepositoryF '<path>'` (content/commands/update1cbase.md)
    and repo-ops.ps1 passes the same shape. Python argv keeps a path with a space as one value
    and places no literal quotes inside it — 1C does not understand the \" escaping that
    subprocess.list2cmdline would add on Windows."""
    out = []
    if not repo or not repo.get("path"):
        return out
    out += ["/ConfigurationRepositoryF", str(repo["path"])]
    if repo.get("user"):
        out += ["/ConfigurationRepositoryN", str(repo["user"])]
    if repo.get("password"):
        out += ["/ConfigurationRepositoryP", str(repo["password"])]
    return out


def dump_result_error(result_file):
    """'': success; otherwise the reason reported by /DumpResult (upstream Get-DumpResultError)."""
    code = ""
    try:
        with open(result_file, encoding="utf-8-sig", errors="replace") as f:
            code = "".join(ch for ch in f.read() if ch.isdigit() or ch == "-")
    except OSError:
        pass
    if code == "0":
        return ""
    if code:
        return "batch result %s reported by /DumpResult (0 = success)" % code
    return "/DumpResult wrote no result - the batch command did not complete"


def silent_rejections(log_text):
    """Log lines the platform reports WITHOUT raising the exit code (upstream canon)."""
    found = []
    for line in (log_text or "").splitlines():
        for pat in SILENT_REJECTION_PATTERNS:
            if pat in line:
                found.append(line.strip())
                break
    return found


def apply_check_enabled(args, db_record):
    """-NoApplyCheck wins; the project toggle is opt-in; otherwise off (/update1cbase Step 2c)."""
    if args.NoApplyCheck:
        return False
    if args.ApplyCheck:
        return True
    if db_record and db_record.get("extensionApplyCheck") is not None:
        return bool(db_record["extensionApplyCheck"])
    return False


def invoke_apply_check(v8path, conn_args, extension, extra_args):
    """Separate /CheckCanApplyConfigurationExtensions pass: one command line runs only its last
    batch command. 1cv8 only; beside an ibcmd executable the sibling 1cv8 is used."""
    leaf = os.path.basename(v8path).lower()
    exe_dir = os.path.dirname(v8path)
    v8 = os.path.join(exe_dir, "1cv8.exe" if os.name == "nt" else "1cv8") if leaf.startswith("ibcmd") else v8path
    if not os.path.isfile(v8):
        return {"skipped": True, "reason": "1cv8 not found at %s" % v8,
                "exit_code": 0, "lines": [], "dump_error": ""}
    temp_dir = tempfile.mkdtemp(prefix="apply_check_")
    try:
        a = ["DESIGNER"] + list(conn_args) + ["/CheckCanApplyConfigurationExtensions"]
        if extension:
            a += ["-Extension", extension]
        out_file = os.path.join(temp_dir, "check_log.txt")
        result_file = os.path.join(temp_dir, "check_result.txt")
        a += ["/Out", out_file, "/DumpResult", result_file, "/DisableStartupDialogs"]
        a += extra_args
        res = subprocess.run([v8] + a, capture_output=True, text=True)
        lines = []
        if os.path.isfile(out_file):
            try:
                with open(out_file, encoding="utf-8-sig", errors="replace") as f:
                    lines = [ln.strip() for ln in f.read().splitlines() if ln.strip()]
            except OSError:
                pass
        return {"skipped": False, "reason": "", "exit_code": res.returncode,
                "lines": lines, "dump_error": dump_result_error(result_file)}
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def report_apply_check(v8path, conn_args, extension, extra_args):
    """True when the platform will not apply the loaded extension."""
    ac = invoke_apply_check(v8path, conn_args, extension, extra_args)
    if ac["skipped"]:
        print("[note] applicability check skipped: %s" % ac["reason"])
        return False
    if ac["exit_code"] != 0 or ac["lines"] or ac["dump_error"]:
        print("[warning] the extension is loaded, but the platform will not apply it:",
              file=sys.stderr)
        for line in ac["lines"]:
            print("  " + line, file=sys.stderr)
        if ac["dump_error"] and not ac["lines"]:
            print("  " + ac["dump_error"], file=sys.stderr)
        return True
    return False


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


def check_session_terminate(args, engine, extra_args):
    """-SessionTerminate is the one source of the session-termination key: the platform reads
    it right after /UpdateDBCfg (and ignores it at the end of the line), so a copy in the
    extra arguments is refused rather than silently misapplied."""
    for tok in extra_args:
        if platform_args.key_matches(tok, "--session-terminate") or \
                platform_args.key_matches(tok, "-SessionTerminate"):
            print("Error: session termination is set by -SessionTerminate; remove it from "
                  "the additional arguments", file=sys.stderr)
            sys.exit(1)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        description="Update 1C database configuration",
        allow_abbrev=False,
    )
    parser.add_argument("-V8Path", default="")
    parser.add_argument("-InfoBasePath", default="")
    parser.add_argument("-InfoBaseServer", default="")
    parser.add_argument("-InfoBaseRef", default="")
    parser.add_argument("-UserName", default="")
    parser.add_argument("-Password", default="")
    parser.add_argument("-Extension", default="")
    parser.add_argument("-AllExtensions", action="store_true")
    parser.add_argument("-Dynamic", default="",
                        choices=["", "+", "-", "on", "off", "yes", "no", "auto", "disable"],
                        help="dynamic update: on/off (yes/no, +/-); auto|disable are the ibcmd "
                             "spellings. Normalised to +/- and mapped per engine")
    parser.add_argument("-Server", action="store_true")
    parser.add_argument("-WarningsAsErrors", action="store_true")
    parser.add_argument("-StrictLog", action="store_true",
                        help="elevate the exit code when the applicability check refuses")
    parser.add_argument("-NoApplyCheck", action="store_true",
                        help="skip the extension applicability check (wins over -ApplyCheck)")
    parser.add_argument("-ApplyCheck", action="store_true",
                        help="after an extension update run /CheckCanApplyConfigurationExtensions "
                             "in a separate Designer pass; a refusal exits 1")
    parser.add_argument("-RepositoryPath", default="")
    parser.add_argument("-RepositoryUser", default="")
    parser.add_argument("-RepositoryPassword", default="")
    parser.add_argument("-SessionTerminate", default="", choices=["", "disable", "prompt", "force"],
                        help="terminate active sessions when the update needs an exclusive lock: "
                             "1cv8 /UpdateDBCfg -SessionTerminate, ibcmd --session-terminate=. "
                             "prompt asks the user; force is for dev/test infobases only")
    parser.add_argument("-AdditionalV8Arguments", action="append", default=[],
                        help="Extra 1cv8 arguments (comma-separated or repeated). "
                             "A value starting with '-' needs the -Flag=value form.")
    parser.add_argument("-AdditionalIbcmdArguments", action="append", default=[],
                        help="Extra ibcmd arguments, --key=value form "
                             "(comma-separated or repeated). Use -Flag=value to pass them.")
    platform_args.add_ibcmd_connection_arguments(parser, with_locale=False)
    args = parser.parse_args()

    args.InfoBasePath = resolve_infobase_path(args.InfoBasePath)
    db_record = find_project_db(args.InfoBasePath, args.InfoBaseServer, args.InfoBaseRef)
    if args.Dynamic:
        args.Dynamic = "+" if args.Dynamic.lower() in ("+", "on", "yes", "auto") else "-"

    v8path = resolve_v8path(args.V8Path, db_record)

    engine = "ibcmd" if os.path.basename(v8path).lower().startswith("ibcmd") else "1cv8"
    extra_args = platform_args.resolve_extra_args(
        engine, args.AdditionalV8Arguments, args.AdditionalIbcmdArguments)
    reject_batch_commands(extra_args, engine)

    # --- Validate connection ---
    ib_conn, is_dbms, db_secrets = platform_args.ibcmd_connection(args, engine, extra_args)
    check_session_terminate(args, engine, extra_args)
    if engine != "ibcmd" and not args.InfoBasePath and (not args.InfoBaseServer or not args.InfoBaseRef):
        print("Error: specify -InfoBasePath or -InfoBaseServer + -InfoBaseRef", file=sys.stderr)
        sys.exit(1)
    repo = repository_settings(args, db_record, args.Extension)

    def apply_conn_args():
        """The applicability check is an 1cv8 pass; for an ibcmd run only a file infobase
        connection can be rebuilt, a DBMS infobase without a cluster cannot be checked."""
        if engine != "ibcmd":
            return list(v8_conn_args)
        if not args.InfoBasePath:
            return None
        conn = ["/F", args.InfoBasePath]
        if args.UserName:
            conn.append(f"/N{args.UserName}")
        if args.Password:
            conn.append(f"/P{args.Password}")
        return conn

    # --- ibcmd branch (file or DBMS infobase, no 1C cluster) ---
    if engine == "ibcmd":
        if args.AllExtensions:
            print("Error: ibcmd config apply does not support -AllExtensions (use -Extension)", file=sys.stderr)
            sys.exit(1)
        arguments = ["infobase", "config", "apply"] + ib_conn + ["--force"]
        if args.Dynamic == "+":
            arguments.append("--dynamic=auto")
        elif args.Dynamic == "-":
            arguments.append("--dynamic=disable")
        if args.Extension:
            arguments.append(f"--extension={args.Extension}")
        if args.SessionTerminate:
            arguments.append(f"--session-terminate={args.SessionTerminate}")
        def make_data_dir():
            d = tempfile.mkdtemp(prefix="ibcmd_data_")
            atexit.register(shutil.rmtree, d, ignore_errors=True)
            return d
        if args.UserName:
            arguments.append(f"--user={args.UserName}")
        if args.Password:
            arguments.append(f"--password={args.Password}")
        arguments = arguments + platform_args.ibcmd_work_dirs(args, make_data_dir) + extra_args
        print("Running: ibcmd " + platform_args.protect_secrets(
            ' '.join(platform_args.format_args_for_display(arguments, engine)),
            [args.Password, args.UserName] + db_secrets))
        result = run_ibcmd([v8path] + arguments, bool(args.UserName))
        if result.returncode == 0:
            print("Database configuration updated successfully")
        else:
            print(f"Error updating database configuration (code: {result.returncode})", file=sys.stderr)
        if result.stdout:
            print(result.stdout)
        if result.stderr:
            print(result.stderr, file=sys.stderr)
        # The applicability check is an 1cv8 pass; a DBMS infobase without a cluster has no
        # 1cv8 connection to rebuild, so the check is reported as skipped.
        if result.returncode == 0 and (args.Extension or args.AllExtensions) \
                and apply_check_enabled(args, db_record):
            conn = apply_conn_args()
            if conn is None:
                print("[note] applicability check skipped: no 1cv8 file-infobase connection "
                      "for a DBMS infobase reached through ibcmd")
            elif report_apply_check(v8path, conn, args.Extension, []) \
                    and (args.StrictLog or args.ApplyCheck):
                sys.exit(1)
        sys.exit(result.returncode)

    # --- Temp dir ---
    temp_dir = os.path.join(tempfile.gettempdir(), f"db_update_{random.randint(0, 999999)}")
    os.makedirs(temp_dir, exist_ok=True)

    try:
        # --- Build arguments ---
        # The connection arguments are collected apart: the applicability check runs with the
        # same set. A base under a repository accepts no Designer operation without them, and
        # for a base outside a repository they are harmless.
        v8_conn_args = []
        if args.InfoBaseServer and args.InfoBaseRef:
            v8_conn_args.extend(["/S", f"{args.InfoBaseServer}/{args.InfoBaseRef}"])
        else:
            v8_conn_args.extend(["/F", args.InfoBasePath])

        if args.UserName:
            v8_conn_args.append(f"/N{args.UserName}")
        if args.Password:
            v8_conn_args.append(f"/P{args.Password}")
        v8_conn_args += repository_args(repo)

        arguments = ["DESIGNER"] + v8_conn_args

        arguments.append("/UpdateDBCfg")

        # --- Options ---
        if args.Dynamic:
            arguments.append(f"-Dynamic{args.Dynamic}")
        # 1c-rules: the platform reads -SessionTerminate only as an option of /UpdateDBCfg,
        # i.e. before /Out (and ignores it at the end of the line).
        if args.SessionTerminate:
            arguments.extend(["-SessionTerminate", args.SessionTerminate])
        if args.Server:
            arguments.append("-Server")
        if args.WarningsAsErrors:
            arguments.append("-WarningsAsErrors")

        # --- Extensions ---
        if args.Extension:
            arguments.extend(["-Extension", args.Extension])
        elif args.AllExtensions:
            arguments.append("-AllExtensions")

        # --- Output ---
        out_file = os.path.join(temp_dir, "update_log.txt")
        arguments.extend(["/Out", out_file])
        result_file = os.path.join(temp_dir, "batch_result.txt")
        arguments.extend(["/DumpResult", result_file])
        arguments.append("/DisableStartupDialogs")

        # --- Execute ---
        arguments = arguments + extra_args
        print("Running: 1cv8.exe " + platform_args.protect_secrets(
            ' '.join(platform_args.format_args_for_display(arguments, engine)),
            [args.Password, args.UserName, repo["password"]]))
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
            print("Database configuration updated successfully")
        else:
            print(f"Error updating database configuration (code: {exit_code})", file=sys.stderr)

        log_content = ""
        if os.path.isfile(out_file):
            try:
                with open(out_file, "r", encoding="utf-8-sig") as f:
                    log_content = f.read()
                if log_content:
                    print("--- Log ---")
                    print(log_content)
                    print("--- End ---")
            except Exception:
                log_content = ""

        # 1c-rules: in db-update these lines are a failure, not a warning — the database
        # configuration is not the one that was asked for, and the update writes its own
        # failure line while exiting 0.
        silent_failures = silent_rejections(log_content)
        for line in log_content.splitlines():
            if re.search(r"Ошибка (при )?обновлени[яи] конфигурации базы данных", line):
                silent_failures.append(line.strip())
        if exit_code == 0 and silent_failures:
            print("[error] platform reported success, but the log contains %d failure line(s):"
                  % len(silent_failures), file=sys.stderr)
            for line in silent_failures:
                print("  " + line, file=sys.stderr)
            exit_code = 1

        # The extension may have loaded "successfully" and still be one the platform will not
        # apply — ask it in a separate pass (one command line runs only its last batch command).
        if exit_code == 0 and (args.Extension or args.AllExtensions) \
                and apply_check_enabled(args, db_record):
            if report_apply_check(v8path, v8_conn_args, args.Extension, extra_args) \
                    and (args.StrictLog or args.ApplyCheck):
                exit_code = 1

        sys.exit(exit_code)

    finally:
        if os.path.isdir(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
