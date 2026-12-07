#!/usr/bin/env python3
# db-load-git v1.39 — Load Git changes into 1C database
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Synced with db-load-git.ps1 v1.39 (upstream 4a8f523): --no-renames (a rename is a deletion
# plus an addition), deletion verdicts for a partial load, -AllExtensions refused (one
# extension at a time), a Configuration.xml in the change set reported as a full load,
# repository credentials and their log hints, -ApplyCheck|-NoApplyCheck, -StrictLog for silent
# rejections, absolute paths only, batch commands refused in the extra arguments.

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


# --- Upstream 4a8f523 contracts (db-load-git.ps1 v1.39) ----------------------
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
# Top-level dump directories → the element in the configuration <ChildObjects>.
TYPE_DIR_TAG = {
    "Languages": "Language", "Subsystems": "Subsystem", "StyleItems": "StyleItem",
    "Styles": "Style", "CommonPictures": "CommonPicture",
    "SessionParameters": "SessionParameter", "Roles": "Role",
    "CommonTemplates": "CommonTemplate", "FilterCriteria": "FilterCriterion",
    "CommonModules": "CommonModule", "Bots": "Bot", "PaletteColors": "PaletteColor",
    "CommonAttributes": "CommonAttribute", "ExchangePlans": "ExchangePlan",
    "XDTOPackages": "XDTOPackage", "WebServices": "WebService",
    "HTTPServices": "HTTPService", "WSReferences": "WSReference",
    "EventSubscriptions": "EventSubscription", "ScheduledJobs": "ScheduledJob",
    "SettingsStorages": "SettingsStorage", "FunctionalOptions": "FunctionalOption",
    "FunctionalOptionsParameters": "FunctionalOptionsParameter",
    "DefinedTypes": "DefinedType", "CommonCommands": "CommonCommand",
    "CommandGroups": "CommandGroup", "Constants": "Constant",
    "CommonForms": "CommonForm", "Catalogs": "Catalog", "Documents": "Document",
    "DocumentNumerators": "DocumentNumerator", "Sequences": "Sequence",
    "DocumentJournals": "DocumentJournal", "Enums": "Enum", "Reports": "Report",
    "DataProcessors": "DataProcessor", "InformationRegisters": "InformationRegister",
    "AccumulationRegisters": "AccumulationRegister",
    "ChartsOfCharacteristicTypes": "ChartOfCharacteristicTypes",
    "ChartsOfAccounts": "ChartOfAccounts", "AccountingRegisters": "AccountingRegister",
    "ChartsOfCalculationTypes": "ChartOfCalculationTypes",
    "CalculationRegisters": "CalculationRegister", "BusinessProcesses": "BusinessProcess",
    "Tasks": "Task", "ExternalDataSources": "ExternalDataSource",
    "IntegrationServices": "IntegrationService",
}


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
    for match in re.finditer(r"объект метаданных (\S+) не захвачен в хранилище", log_text):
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


def deletion_verdicts(deleted, loaded, root, fmt):
    """What a partial load does with paths deleted in git. A deleted OBJECT (its XML) leaves
    the base only when its owner is in the list and the composition (ChildObjects) no longer
    holds it. A deleted PART of an object (a module, Ext/ files) is never deleted by a partial
    load — the platform silently skips a missing file, even a listed one. Paths outside object
    directories (README, docs/...) are not configuration and are not judged."""
    result = []
    ours = [d for d in deleted
            if d.split("/")[0] in TYPE_DIR_TAG and len(d.split("/")) >= 2]
    if fmt == "Plain":
        return [{"path": d, "applied": False,
                 "reason": "Plain format - a partial load does not apply deletions"} for d in ours]
    for d in ours:
        segs = d.split("/")
        ext_idx = segs.index("Ext") if "Ext" in segs else -1
        if ext_idx < 0 and d.endswith(".xml") and (len(segs) == 2 or len(segs) >= 4):
            if len(segs) == 2:
                owner = "Configuration.xml"
                tag = TYPE_DIR_TAG[segs[0]]
            else:
                owner = "/".join(segs[:len(segs) - 2]) + ".xml"
                tag = re.sub(r"s$", "", segs[-2])
            if owner in deleted:
                continue
            name = os.path.splitext(segs[-1])[0]
            if owner not in loaded:
                result.append({"path": d, "applied": False,
                               "reason": "owner %s is not changed - the composition in the "
                                         "base is unchanged" % owner})
                continue
            owner_path = os.path.join(root, owner)
            try:
                with open(owner_path, encoding="utf-8-sig", errors="replace") as f:
                    owner_text = f.read()
            except OSError:
                result.append({"path": d, "applied": False,
                               "reason": "owner %s cannot be read" % owner})
                continue
            match = re.search(r"(?s)<ChildObjects>.*</ChildObjects>", owner_text)
            pattern = (r"(?m)^\s*<" + re.escape(tag) + ">" + re.escape(name)
                       + "</" + re.escape(tag) + r">\s*$")
            if match and re.search(pattern, match.group(0)):
                result.append({"path": d, "applied": False,
                               "reason": "%s still lists the object in its composition" % owner})
            else:
                result.append({"path": d, "applied": True, "reason": "through %s" % owner})
            continue
        if ext_idx < 0:
            continue
        if ("/".join(segs[:ext_idx]) + ".xml") in deleted:
            continue
        result.append({"path": d, "applied": False,
                       "reason": "part of an object - a partial load does not delete files "
                                 "(an empty file instead of a deletion clears the module)"})
    return result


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


def get_object_xml_from_subfile(relative_path):
    """Map sub-file path (BSL, HTML, etc.) to object XML path."""
    parts = re.split(r"[\\/]", relative_path)
    if len(parts) >= 2:
        return f"{parts[0]}/{parts[1]}.xml"
    return None


def run_git(config_dir, git_args):
    """Run a git command in config_dir and return output lines on success."""
    result = subprocess.run(
        ["git", "-c", "core.quotePath=false"] + git_args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=config_dir,
    )
    if result.returncode == 0:
        return [line for line in result.stdout.splitlines() if line.strip()]
    return []


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        description="Load Git changes into 1C database",
        allow_abbrev=False,
    )
    parser.add_argument("-V8Path", default="", help="Path to 1cv8.exe or its bin directory")
    parser.add_argument("-InfoBasePath", default="", help="Path to file infobase")
    parser.add_argument("-InfoBaseServer", default="", help="1C server (for server infobase)")
    parser.add_argument("-InfoBaseRef", default="", help="Infobase name on server")
    parser.add_argument("-UserName", default="", help="1C user name")
    parser.add_argument("-Password", default="", help="1C user password")
    parser.add_argument("-ConfigDir", required=True, help="Directory with XML configuration (git repo)")
    parser.add_argument(
        "-Source",
        default="All",
        choices=["All", "Staged", "Unstaged", "Commit"],
        help="Change source (default: All)",
    )
    parser.add_argument("-CommitRange", default="", help="Commit range (for Source=Commit), e.g. HEAD~3..HEAD")
    parser.add_argument("-Extension", default="", help="Extension name to load")
    parser.add_argument("-AllExtensions", action="store_true", help="Load all extensions")
    parser.add_argument(
        "-Format",
        default="Hierarchical",
        choices=["Hierarchical", "Plain"],
        help="File format (default: Hierarchical)",
    )
    parser.add_argument("-DryRun", action="store_true", help="Only show what would be loaded (no actual load)")
    parser.add_argument("-UpdateDB", action="store_true", help="Also update database configuration after load")
    parser.add_argument("-StrictLog", action="store_true",
                        help="elevate the exit code on silent rejections / an applicability refusal")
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
    args = parser.parse_args()
    args.InfoBasePath = resolve_infobase_path(args.InfoBasePath)
    args.ConfigDir = resolve_work_path(args.ConfigDir)
    db_record = find_project_db(args.InfoBasePath, args.InfoBaseServer, args.InfoBaseRef)
    engine = "1cv8"  # 1cv8 unless the resolved executable is ibcmd
    extra_args = platform_args.resolve_extra_args(
        engine, args.AdditionalV8Arguments, args.AdditionalIbcmdArguments)
    reject_batch_commands(extra_args, engine)
    repo = repository_settings(args, db_record, args.Extension)

    # --- Resolve V8Path (skip if DryRun) ---
    v8path = None
    if not args.DryRun:
        v8path = resolve_v8path(args.V8Path, db_record)

    # --- Detect engine + validate connection (skip if DryRun) ---
    engine = "1cv8"
    if not args.DryRun:
        engine = "ibcmd" if os.path.basename(v8path).lower().startswith("ibcmd") else "1cv8"
        if engine == "ibcmd":
            if not args.InfoBasePath:
                print("Error: ibcmd supports file infobases only (use -InfoBasePath)", file=sys.stderr)
                sys.exit(1)
        elif not args.InfoBasePath and (not args.InfoBaseServer or not args.InfoBaseRef):
            print("Error: specify -InfoBasePath or -InfoBaseServer + -InfoBaseRef", file=sys.stderr)
            sys.exit(1)

    # --- Validate config dir ---
    if not os.path.exists(args.ConfigDir):
        print(f"Error: config directory not found: {args.ConfigDir}", file=sys.stderr)
        sys.exit(1)

    # --- Validate Commit mode ---
    if args.Source == "Commit" and not args.CommitRange:
        print("Error: -CommitRange required for Source=Commit", file=sys.stderr)
        sys.exit(1)

    # --- -AllExtensions: a partial load goes one extension at a time ---
    # Designer rejects the combination with -listFile itself, ibcmd does not support it at all.
    if args.AllExtensions:
        print("Error: -AllExtensions cannot be combined with a partial load", file=sys.stderr)
        print("  Load extensions one by one: -Extension <name>, -ConfigDir - the extension directory.",
              file=sys.stderr)
        sys.exit(1)

    # --- Check git ---
    try:
        subprocess.run(["git", "--version"], capture_output=True, text=True, check=True)
    except (subprocess.CalledProcessError, FileNotFoundError):
        print("Error: git not found in PATH", file=sys.stderr)
        sys.exit(1)

    # --- Get changed files from Git ---
    changed_files = []

    if args.Source == "Staged":
        print("Getting staged changes...")
        # --no-renames: a rename otherwise shows only the new path, while the old path is a
        # deletion the user must be warned about.
        changed_files += run_git(args.ConfigDir, ["diff", "--cached", "--name-only",
                                                  "--no-renames", "--relative"])
    elif args.Source == "Unstaged":
        print("Getting unstaged changes...")
        changed_files += run_git(args.ConfigDir, ["diff", "--name-only", "--no-renames",
                                                  "--relative"])
        changed_files += run_git(args.ConfigDir, ["ls-files", "--others", "--exclude-standard"])
    elif args.Source == "Commit":
        print(f"Getting changes from {args.CommitRange}...")
        changed_files += run_git(args.ConfigDir, ["diff", "--name-only", "--no-renames",
                                                  "--relative", args.CommitRange])
    elif args.Source == "All":
        print("Getting all uncommitted changes...")
        changed_files += run_git(args.ConfigDir, ["diff", "--cached", "--name-only",
                                                  "--no-renames", "--relative"])
        changed_files += run_git(args.ConfigDir, ["diff", "--name-only", "--no-renames",
                                                  "--relative"])
        changed_files += run_git(args.ConfigDir, ["ls-files", "--others", "--exclude-standard"])

    # Deduplicate and filter blanks
    changed_files = list(dict.fromkeys(f for f in changed_files if f.strip()))

    if len(changed_files) == 0:
        print("No changes found")
        sys.exit(0)

    print(f"Git changes detected: {len(changed_files)} files")

    # --- Filter and map to config files ---
    config_files = []
    support_skipped = []
    deleted_files = []

    for file in changed_files:
        file = file.strip().replace("\\", "/")
        if not file:
            continue

        # Skip service files (not partially loadable). Support-state files are
        # tracked to warn: support changes apply only via a full load.
        if file.endswith("ParentConfigurations.bin"):
            support_skipped.append(file)
            continue
        if file == "ConfigDumpInfo.xml" or file.endswith("/ConfigDumpInfo.xml"):
            continue

        full_path = os.path.join(args.ConfigDir, file)
        if not os.path.exists(full_path):
            deleted_files.append(file)

        if file.endswith(".xml"):
            # XML file — add directly if exists
            if os.path.exists(full_path):
                if file not in config_files:
                    config_files.append(file)
        else:
            # Non-XML (BSL, HTML, etc.) — map to parent object XML + include all Ext/ files
            object_xml = get_object_xml_from_subfile(file)
            if object_xml:
                full_xml_path = os.path.join(args.ConfigDir, object_xml)
                if os.path.exists(full_xml_path):
                    if object_xml not in config_files:
                        config_files.append(object_xml)
                    if os.path.exists(full_path) and file not in config_files:
                        config_files.append(file)

                    # Add all files from Ext/ directory of the object
                    parts = re.split(r"[\\/]", file)
                    if len(parts) >= 2:
                        ext_dir = os.path.join(args.ConfigDir, parts[0], parts[1], "Ext")
                        if os.path.isdir(ext_dir):
                            for root, dirs, files in os.walk(ext_dir):
                                for fname in files:
                                    abs_path = os.path.join(root, fname)
                                    rel_path = os.path.relpath(abs_path, args.ConfigDir).replace("\\", "/")
                                    if rel_path not in config_files:
                                        config_files.append(rel_path)

    if support_skipped:
        print("[ВНИМАНИЕ] Состояние поддержки изменено в коммите, но частично не загружается (исключено):", file=sys.stderr)
        for sf in support_skipped:
            print(f"  - {sf}", file=sys.stderr)
        print("  Смена состояния поддержки применяется только полной загрузкой (db-load-xml -Mode Full).", file=sys.stderr)

    verdicts = deletion_verdicts(deleted_files, config_files, args.ConfigDir, args.Format)
    unapplied = [v for v in verdicts if not v["applied"]]
    for v in verdicts:
        if v["applied"]:
            print(f"[note] the deletion applies {v['reason']}: {v['path']}")
    if unapplied:
        print("[ВНИМАНИЕ] Deletions a partial load will NOT apply — they stay in the base:",
              file=sys.stderr)
        for v in unapplied:
            print(f"  - {v['path']}: {v['reason']}", file=sys.stderr)
        print("  A full load applies them (db-load-xml -Mode Full).", file=sys.stderr)

    if len(config_files) == 0:
        if unapplied:
            print("Error: changes found, but none of them can be applied by a partial load "
                  "(see above)", file=sys.stderr)
            sys.exit(1)
        print("No configuration files found in changes")
        sys.exit(0)

    # Configuration.xml is the «Конфигурация» object: the platform loads its children, i.e. the
    # whole configuration. It reaches the list from the diff itself, so the user did not choose it.
    if any(f.replace("\\", "/").lower() == "configuration.xml" for f in config_files):
        print("[ВНИМАНИЕ] В изменениях есть Configuration.xml: платформа выполнит ПОЛНУЮ загрузку")
        print("  конфигурации, а не только изменённых объектов.")

    print(f"Files for loading: {len(config_files)}")
    for f in config_files:
        print(f"  {f}")

    # --- DryRun: stop here ---
    if args.DryRun:
        print("")
        print("DryRun mode - no changes applied")
        sys.exit(0)

    # --- Temp dir ---
    temp_dir = os.path.join(tempfile.gettempdir(), f"db_load_git_{random.randint(0, 999999)}")
    os.makedirs(temp_dir, exist_ok=True)

    try:
        if engine == "ibcmd":
            # --- ibcmd branch (file infobase only; import specific files) ---
            if args.Format == "Plain":
                print("Error: ibcmd config import supports hierarchical format only (use -Format Hierarchical or 1cv8)", file=sys.stderr)
                sys.exit(1)
            arguments = ["infobase", "config", "import", "files"] + config_files
            arguments += [f"--base-dir={args.ConfigDir}", f"--db-path={args.InfoBasePath}"]
            if args.Extension:
                arguments.append(f"--extension={args.Extension}")
            ib_data = tempfile.mkdtemp(prefix="ibcmd_data_")
            atexit.register(shutil.rmtree, ib_data, ignore_errors=True)
            if args.UserName:
                arguments.append(f"--user={args.UserName}")
            if args.Password:
                arguments.append(f"--password={args.Password}")
            arguments.append(f"--data={ib_data}")
            arguments = arguments + extra_args
            print("Running: ibcmd " + platform_args.protect_secrets(
                ' '.join(platform_args.format_args_for_display(arguments, engine)),
                [args.Password, args.UserName]))
            result = run_ibcmd([v8path] + arguments, bool(args.UserName))
            if result.returncode != 0:
                print(f"Error loading changes (code: {result.returncode})", file=sys.stderr)
                if result.stdout:
                    print(result.stdout)
                if result.stderr:
                    print(result.stderr, file=sys.stderr)
                sys.exit(result.returncode)
            print(f"Changes loaded successfully ({len(config_files)} files)")
            if result.stdout:
                print(result.stdout)
            exit_code = 0
            if args.UpdateDB:
                apply_args = ["infobase", "config", "apply", f"--db-path={args.InfoBasePath}", "--force"]
                if args.UserName:
                    apply_args.append(f"--user={args.UserName}")
                if args.Password:
                    apply_args.append(f"--password={args.Password}")
                apply_args.append(f"--data={ib_data}")
                apply_args = apply_args + extra_args
                print("Running: ibcmd " + platform_args.protect_secrets(
                    ' '.join(platform_args.format_args_for_display(apply_args, engine)),
                    [args.Password, args.UserName]))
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
            # The applicability check is an 1cv8 pass over a file infobase connection.
            if exit_code == 0 and args.Extension and apply_check_enabled(args, db_record):
                ac_conn = ["/F", args.InfoBasePath]
                if args.UserName:
                    ac_conn.append(f"/N{args.UserName}")
                if args.Password:
                    ac_conn.append(f"/P{args.Password}")
                if report_apply_check(v8path, ac_conn, args.Extension, []) \
                        and (args.StrictLog or args.ApplyCheck):
                    exit_code = 1
            sys.exit(exit_code)

        # --- Write list file (UTF-8 with BOM) ---
        list_file = os.path.join(temp_dir, "load_list.txt")
        with open(list_file, "w", encoding="utf-8-sig") as f:
            f.write("\n".join(config_files))

        # --- Build arguments ---
        # The connection arguments are collected apart: the applicability check runs with them.
        # A base under a repository accepts no Designer operation without these.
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
        arguments += ["-listFile", list_file]
        arguments += ["-Format", args.Format]
        arguments.append("-partial")
        arguments.append("-updateConfigDumpInfo")

        # --- Extensions ---
        if args.Extension:
            arguments += ["-Extension", args.Extension]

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
        print("")
        print("Executing partial configuration load...")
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
        print("")
        if exit_code == 0:
            print("Load completed successfully")
        else:
            print(f"Error loading configuration (code: {exit_code})", file=sys.stderr)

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
                pass

        repository_hints(log_content)

        # Only on success: after a failure the whole log is already printed and the block would
        # repeat it under a "reported success" heading.
        silent_failures = silent_rejections(log_content)
        if exit_code == 0 and silent_failures:
            print("[warning] platform reported success, but the log contains %d problem(s):"
                  % len(silent_failures), file=sys.stderr)
            for line in silent_failures:
                print("  " + line, file=sys.stderr)
            if args.StrictLog:
                exit_code = 1

        # The extension may have loaded "successfully" and still be one the platform will not
        # apply — a separate pass, because one command line runs only its last batch command.
        if exit_code == 0 and args.Extension and apply_check_enabled(args, db_record):
            if report_apply_check(v8path, conn_args, args.Extension, extra_args) \
                    and (args.StrictLog or args.ApplyCheck):
                exit_code = 1

        sys.exit(exit_code)

    finally:
        if os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
