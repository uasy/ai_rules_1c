#!/usr/bin/env python3
# db-load-xml v1.41 — Load 1C configuration from XML files
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Synced with db-load-xml.ps1 v1.41 (upstream 4a8f523): a listed file set is always a partial
#        load (-Mode "" by default; an explicit Full is ignored with a note), -AllExtensions
#        with a partial load is refused, a list including Configuration.xml is reported as a
#        whole-configuration load, repository credentials and their log hints, -ApplyCheck /
#        -NoApplyCheck, a relative -InfoBasePath resolves from the project root and only an
#        absolute path reaches the platform, batch commands are refused in the extra arguments.
# Local: the ibcmd branch also loads into a DBMS infobase without a 1C cluster (-Dbms /
#        -DbServer / -DbName / -DbUser / -DbPassword), takes -IbcmdDataPath / -IbcmdTempPath /
#        -SessionTerminate and applies the loaded extension on -UpdateDB. db-load-xml.ps1 has
#        none of this.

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


# --- Upstream 4a8f523 contracts (db-load-xml.ps1 v1.41) ----------------------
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
    # Compatibility mode above the platform: the objects never reach the base and the refusal
    # surfaces at run time. Trimmed to the invariant part — the version in the message varies.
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
    only an absolute path reaches the platform (ibcmd drops leading «..»)."""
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


def repository_hints(log_text):
    """The platform names the reason but not the action; the action is added here."""
    if not log_text:
        return
    if "текущая конфигурация помещена в хранилище" in log_text:
        print("[hint] a full load into a repository-bound base is impossible.")
        print("       Use -Mode Partial after locking the objects: 1c-repository-manage, "
              "repo-ops -Operation lock -Objects <...>")
    for match in re.finditer(r"объект метаданных ([^\s]+) не захвачен в хранилище", log_text):
        obj = match.group(1)
        if obj == "Configuration":
            print("[hint] the configuration root is not captured — it is needed to add or "
                  "remove a top-level object.")
            print("       Capture «Конфигурация» through 1c-repository-manage; if the tool "
                  "cannot take the root, ask the user to capture it in Designer")
        else:
            print("[hint] object not captured in the repository: 1c-repository-manage, "
                  'repo-ops -Operation lock -Objects "%s"' % obj)
    if "Соединение с хранилищем конфигурации не установлено" in log_text:
        print("[hint] no repository connection. Two reasons:")
        print("       the credentials are unknown — set REPOSITORY_PATH / REPOSITORY_USER / "
              "REPOSITORY_PASSWORD in .dev.env (or -RepositoryPath / -RepositoryUser / "
              "-RepositoryPassword);")
        print("       or the repository is unreachable — for a network one check the server "
              "and port.")


def whole_config_scope_hint(file_list, extension):
    """A listed Configuration.xml is the «Конфигурация» object: the platform loads its children,
    i.e. the whole configuration, not only the listed objects."""
    norm = [str(f).replace("\\", "/").lower() for f in file_list or []]
    if "configuration.xml" not in norm:
        return
    what = "расширения" if extension else "конфигурации"
    print("[ВНИМАНИЕ] В списке Configuration.xml — платформа выполнит ПОЛНУЮ загрузку %s," % what)
    print("  а не только перечисленных объектов.")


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
    """-SessionTerminate is the one source of the session-termination key: reject a
    duplicate in the extra arguments, and for 1cv8 accept only what Designer takes."""
    if not args.SessionTerminate:
        return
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
        description="Load 1C configuration from XML files",
        allow_abbrev=False,
    )
    parser.add_argument("-V8Path", default="", help="Path to 1cv8.exe or its bin directory")
    parser.add_argument("-InfoBasePath", default="", help="Path to file infobase")
    parser.add_argument("-InfoBaseServer", default="", help="1C server (for server infobase)")
    parser.add_argument("-InfoBaseRef", default="", help="Infobase name on server")
    parser.add_argument("-UserName", default="", help="1C user name")
    parser.add_argument("-Password", default="", help="1C user password")
    parser.add_argument("-ConfigDir", required=True, help="Directory with XML configuration sources")
    parser.add_argument(
        "-Mode",
        default="",
        choices=["", "Full", "Partial"],
        help="Load mode (default: Full; a listed file set is always Partial)",
    )
    parser.add_argument("-Files", default="", help="Comma-separated relative file paths (for Partial mode)")
    parser.add_argument("-ListFile", default="", help="Path to file list (alternative to -Files, for Partial mode)")
    parser.add_argument("-Extension", default="", help="Extension name to load")
    parser.add_argument("-AllExtensions", action="store_true", help="Load all extensions")
    parser.add_argument(
        "-Format",
        default="Hierarchical",
        choices=["Hierarchical", "Plain"],
        help="File format (default: Hierarchical)",
    )
    parser.add_argument("-UpdateDB", action="store_true", help="Also update database configuration after load")
    parser.add_argument("-SessionTerminate", default="", choices=["", "disable", "prompt", "force"],
                        help="ibcmd only, with -UpdateDB: terminate active sessions when the "
                             "update needs an exclusive lock (force — dev/test infobases only)")
    parser.add_argument(
        "-StrictLog",
        action="store_true",
        help="Treat silent rejection warnings in the log as errors (elevate exit code to 1)",
    )
    parser.add_argument("-NoApplyCheck", action="store_true",
                        help="skip the extension applicability check (wins over -ApplyCheck)")
    parser.add_argument("-ApplyCheck", action="store_true",
                        help="after an extension load run /CheckCanApplyConfigurationExtensions "
                             "in a separate Designer pass; a refusal exits 1")
    parser.add_argument("-RepositoryPath", default="")
    parser.add_argument("-RepositoryUser", default="")
    parser.add_argument("-RepositoryPassword", default="")
    parser.add_argument("-AdditionalV8Arguments", action="append", default=[],
                        help="Extra 1cv8 arguments (comma-separated or repeated). "
                             "A value starting with '-' needs the -Flag=value form.")
    parser.add_argument("-AdditionalIbcmdArguments", action="append", default=[],
                        help="Extra ibcmd arguments, --key=value form "
                             "(comma-separated or repeated). Use -Flag=value to pass them.")
    platform_args.add_ibcmd_connection_arguments(parser, with_locale=False)
    args = parser.parse_args()

    args.InfoBasePath = resolve_infobase_path(args.InfoBasePath)
    args.ConfigDir = resolve_work_path(args.ConfigDir)
    args.ListFile = resolve_work_path(args.ListFile)
    db_record = find_project_db(args.InfoBasePath, args.InfoBaseServer, args.InfoBaseRef)

    # --- Resolve V8Path ---
    v8path = resolve_v8path(args.V8Path, db_record)

    engine = "ibcmd" if os.path.basename(v8path).lower().startswith("ibcmd") else "1cv8"
    extra_args = platform_args.resolve_extra_args(
        engine, args.AdditionalV8Arguments, args.AdditionalIbcmdArguments)
    reject_batch_commands(extra_args, engine)

    # --- Validate connection ---
    ib_conn, is_dbms, db_secrets = platform_args.ibcmd_connection(args, engine, extra_args)
    if engine != "ibcmd" and args.SessionTerminate:
        print("Error: -SessionTerminate applies to the ibcmd -UpdateDB step only "
              "(for 1cv8 use db-update -SessionTerminate)", file=sys.stderr)
        sys.exit(1)
    if args.SessionTerminate and not args.UpdateDB:
        print("Error: -SessionTerminate needs -UpdateDB (a load alone does not update the database)",
              file=sys.stderr)
        sys.exit(1)
    check_session_terminate(args, engine, extra_args)
    if engine != "ibcmd" and not args.InfoBasePath and (not args.InfoBaseServer or not args.InfoBaseRef):
        print("Error: specify -InfoBasePath or -InfoBaseServer + -InfoBaseRef", file=sys.stderr)
        sys.exit(1)
    repo = repository_settings(args, db_record, args.Extension)

    # --- Validate config dir ---
    if not os.path.exists(args.ConfigDir):
        print(f"Error: config directory not found: {args.ConfigDir}", file=sys.stderr)
        sys.exit(1)

    # A listed file set is always a partial load: otherwise the list would be silently ignored
    # and the Full default would replace the whole configuration of the base.
    if args.Files or args.ListFile:
        if args.Mode == "Full":
            print("[note] files are listed - only they are loaded; -Mode Full not applied")
        args.Mode = "Partial"
    if not args.Mode:
        args.Mode = "Full"

    # --- Validate Partial mode ---
    if args.Mode == "Partial" and not args.Files and not args.ListFile:
        print("Error: -Files or -ListFile required for Partial mode", file=sys.stderr)
        sys.exit(1)
    # A partial load goes one extension at a time: Designer rejects the combination itself and
    # ibcmd would load every extension whole, ignoring the list.
    if args.Mode == "Partial" and args.AllExtensions:
        print("Error: -AllExtensions cannot be combined with a partial load (-Files/-ListFile)",
              file=sys.stderr)
        print("  Load extensions one by one: -Extension <name>, -ConfigDir - the extension directory.",
              file=sys.stderr)
        sys.exit(1)

    # --- ibcmd branch (file or DBMS infobase, no 1C cluster; hierarchical format) ---
    if engine == "ibcmd":
        if args.Format == "Plain":
            print("Error: ibcmd config import supports hierarchical format only (use -Format Hierarchical or 1cv8)", file=sys.stderr)
            sys.exit(1)
        if args.AllExtensions:
            if args.UpdateDB:
                print("Error: ibcmd config apply does not support all extensions at once; "
                      "load with -AllExtensions, then run db-update -Extension <name> per extension",
                      file=sys.stderr)
                sys.exit(1)
            arguments = ["infobase", "config", "import", "all-extensions", args.ConfigDir] + ib_conn
        elif args.Mode == "Partial":
            # partial: import specific files (relative to ConfigDir)
            if args.ListFile:
                if not os.path.isfile(args.ListFile):
                    print(f"Error: list file not found: {args.ListFile}", file=sys.stderr)
                    sys.exit(1)
                with open(args.ListFile, encoding="utf-8-sig") as f:
                    file_list = [ln.strip() for ln in f if ln.strip()]
            elif args.Files:
                file_list = [p.strip() for p in args.Files.split(",") if p.strip()]
            else:
                file_list = []
            if not file_list:
                print("Error: -Files or -ListFile required for partial import", file=sys.stderr)
                sys.exit(1)
            whole_config_scope_hint(file_list, args.Extension)
            arguments = ["infobase", "config", "import", "files"] + file_list
            arguments += [f"--base-dir={args.ConfigDir}"] + ib_conn
            if args.Extension:
                arguments.append(f"--extension={args.Extension}")
        else:
            arguments = ["infobase", "config", "import"] + ib_conn
            if args.Extension:
                arguments.append(f"--extension={args.Extension}")
            arguments.append(args.ConfigDir)
        def make_data_dir():
            d = tempfile.mkdtemp(prefix="ibcmd_data_")
            atexit.register(shutil.rmtree, d, ignore_errors=True)
            return d
        # One --data for both steps: the import and the apply share the server directory.
        work_dirs = platform_args.ibcmd_work_dirs(args, make_data_dir)
        secrets = [args.Password, args.UserName] + db_secrets
        if args.UserName:
            arguments.append(f"--user={args.UserName}")
        if args.Password:
            arguments.append(f"--password={args.Password}")
        arguments = arguments + work_dirs + extra_args
        print("Running: ibcmd " + platform_args.protect_secrets(
            ' '.join(platform_args.format_args_for_display(arguments, engine)), secrets))
        result = run_ibcmd([v8path] + arguments, bool(args.UserName))
        if result.returncode != 0:
            print(f"Error loading configuration from files (code: {result.returncode})", file=sys.stderr)
            if result.stdout:
                print(result.stdout)
            if result.stderr:
                print(result.stderr, file=sys.stderr)
            sys.exit(result.returncode)
        print(f"Configuration loaded successfully from: {args.ConfigDir}")
        if result.stdout:
            print(result.stdout)
        exit_code = 0
        if args.UpdateDB:
            apply_args = ["infobase", "config", "apply"] + ib_conn + ["--force"]
            # The loaded extension is what gets applied, not the main configuration.
            if args.Extension:
                apply_args.append(f"--extension={args.Extension}")
            if args.SessionTerminate:
                apply_args.append(f"--session-terminate={args.SessionTerminate}")
            if args.UserName:
                apply_args.append(f"--user={args.UserName}")
            if args.Password:
                apply_args.append(f"--password={args.Password}")
            apply_args = apply_args + work_dirs + extra_args
            print("Running: ibcmd " + platform_args.protect_secrets(
                ' '.join(platform_args.format_args_for_display(apply_args, engine)), secrets))
            ar = run_ibcmd([v8path] + apply_args, bool(args.UserName))
            exit_code = ar.returncode
            if exit_code == 0:
                print("Database configuration updated successfully")
            else:
                print(f"Error updating database configuration (code: {exit_code})", file=sys.stderr)
            if ar.stdout:
                print(ar.stdout)
            if ar.stderr:
                print(ar.stderr, file=sys.stderr)
        # The applicability check is an 1cv8 pass; a DBMS infobase without a cluster has no
        # 1cv8 connection to rebuild, so the check is reported as skipped.
        if exit_code == 0 and (args.Extension or args.AllExtensions) \
                and apply_check_enabled(args, db_record):
            if not args.InfoBasePath:
                print("[note] applicability check skipped: no 1cv8 file-infobase connection "
                      "for a DBMS infobase reached through ibcmd")
            else:
                ac_conn = ["/F", args.InfoBasePath]
                if args.UserName:
                    ac_conn.append(f"/N{args.UserName}")
                if args.Password:
                    ac_conn.append(f"/P{args.Password}")
                if report_apply_check(v8path, ac_conn, args.Extension, []) \
                        and (args.StrictLog or args.ApplyCheck):
                    exit_code = 1
        sys.exit(exit_code)

    # --- Temp dir ---
    temp_dir = os.path.join(tempfile.gettempdir(), f"db_load_xml_{random.randint(0, 999999)}")
    os.makedirs(temp_dir, exist_ok=True)

    try:
        # --- Build arguments ---
        # The connection arguments are collected apart: the applicability check runs with the
        # same set. A base under a repository accepts no Designer operation without them.
        conn_args = []
        if args.InfoBaseServer and args.InfoBaseRef:
            conn_args += ["/S", f"{args.InfoBaseServer}/{args.InfoBaseRef}"]
        else:
            conn_args += ["/F", args.InfoBasePath]

        if args.UserName:
            conn_args.append(f"/N{args.UserName}")
        if args.Password:
            conn_args.append(f"/P{args.Password}")
        conn_args += repository_args(repo)

        arguments = ["DESIGNER"] + conn_args

        arguments += ["/LoadConfigFromFiles", args.ConfigDir]

        if args.Mode == "Full":
            print("Executing full configuration load...")
        else:
            print("Executing partial configuration load...")

            # Build list file
            if args.ListFile:
                if not os.path.isfile(args.ListFile):
                    print(f"Error: list file not found: {args.ListFile}", file=sys.stderr)
                    sys.exit(1)
                with open(args.ListFile, encoding="utf-8-sig") as f:
                    raw_list = [ln.strip() for ln in f if ln.strip()]
            else:
                raw_list = [f.strip() for f in args.Files.split(",") if f.strip()]

            # Support-state service files are NOT partially loadable — exclude with a hint.
            support_re = re.compile(r"ParentConfigurations\.bin$|(^|[\\/])ConfigDumpInfo\.xml$")
            support_files = [x for x in raw_list if support_re.search(x)]
            file_list = [x for x in raw_list if not support_re.search(x)]
            if support_files:
                print("[ВНИМАНИЕ] Служебные файлы состояния поддержки исключены из частичной загрузки (частично не грузятся):", file=sys.stderr)
                for sf in support_files:
                    print(f"  - {sf}", file=sys.stderr)
                print("  Смена состояния поддержки применяется только полной загрузкой: -Mode Full.", file=sys.stderr)
            if not file_list:
                print("Error: после исключения служебных файлов поддержки загружать нечего. Для смены поддержки используйте -Mode Full.", file=sys.stderr)
                sys.exit(1)
            whole_config_scope_hint(file_list, args.Extension)
            generated_list_file = os.path.join(temp_dir, "load_list.txt")
            with open(generated_list_file, "w", encoding="utf-8-sig") as f:
                f.write("\n".join(file_list))
            print(f"Files to load: {len(file_list)}")
            for fl in file_list:
                print(f"  {fl}")

            arguments += ["-listFile", generated_list_file]
            arguments.append("-partial")
            arguments.append("-updateConfigDumpInfo")

        arguments += ["-Format", args.Format]

        # --- Extensions ---
        if args.Extension:
            arguments += ["-Extension", args.Extension]
        elif args.AllExtensions:
            arguments.append("-AllExtensions")

        # --- UpdateDB ---
        if args.UpdateDB:
            arguments.append("/UpdateDBCfg")

        # --- Output ---
        out_file = os.path.join(temp_dir, "load_log.txt")
        arguments += ["/Out", out_file]
        result_file = os.path.join(temp_dir, "batch_result.txt")
        arguments += ["/DumpResult", result_file]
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

        # --- Read log ---
        log_content = ""
        if os.path.isfile(out_file):
            try:
                with open(out_file, "r", encoding="utf-8-sig") as f:
                    log_content = f.read()
            except Exception:
                log_content = ""

        # --- Scan log for silent rejections ---
        # The platform often writes load-time rejections into /Out but exits with code 0.
        silent_failures = silent_rejections(log_content)

        # --- Result ---
        # Default: mirror platform's verdict via exit code. Log content (including any
        # rejection warnings) is always printed to stdout for visibility. With -StrictLog,
        # elevate exit code to 1 when rejection patterns are found even if platform said 0.
        if exit_code == 0:
            print("Load completed successfully")
        else:
            print(f"Error loading configuration (code: {exit_code})", file=sys.stderr)

        if log_content:
            print("--- Log ---")
            print(log_content)
            print("--- End ---")

        repository_hints(log_content)

        # Only on success: after a failure the whole log is already printed and the block would
        # repeat it under a "reported success" heading.
        if exit_code == 0 and silent_failures:
            print("[warning] platform reported success, but the log contains %d problem(s):"
                  % len(silent_failures), file=sys.stderr)
            for line in silent_failures:
                print("  " + line, file=sys.stderr)
            if args.StrictLog:
                exit_code = 1

        # The extension may have loaded "successfully" and still be one the platform will not
        # apply — ask it in a separate pass (one command line runs only its last batch command).
        if exit_code == 0 and (args.Extension or args.AllExtensions) \
                and apply_check_enabled(args, db_record):
            if report_apply_check(v8path, conn_args, args.Extension, extra_args) \
                    and (args.StrictLog or args.ApplyCheck):
                exit_code = 1

        sys.exit(exit_code)

    finally:
        if os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
