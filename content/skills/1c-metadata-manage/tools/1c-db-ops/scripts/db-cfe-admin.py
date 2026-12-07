#!/usr/bin/env python3
# db-cfe-admin v1.11 — Configuration extensions in a 1C infobase: list, check, properties, delete
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Python port of db-cfe-admin.ps1 v1.11 (upstream 4a8f523). The .ps1 is the canon; every local
# delta lives here and is listed under `# Local:`.
# Local: *nix platform layout — auto-detect /opt/1cv8/<arch>/<ver>/1cv8 and the sibling
#        executable without .exe; POSIX signal annotation in ExitAnnotation; repository
#        credentials as key/value argument pairs (no quotes inside a token).
# The shared db-* contracts are the same as in the paired ports: .dev.env first (PLATFORM_PATH,
# PLATFORM_ARGS / IBCMD_ARGS, REPOSITORY_*), relative infobase path from the project root,
# absolute paths only, /DumpResult verdict beside /Out, batch commands refused in the extra
# arguments, an empty extension name never reaches /DeleteCfg, delete and set-properties require
# -Force (-DryRun prints the plan, neither exits 2).

import argparse
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "..", "_common"))
import dev_env  # noqa: E402
import platform_args  # noqa: E402

_PROJECT_MARKERS = (".dev.env", ".v8-project.json")
V8_BATCH_KEYS = [
    "/CheckConfig", "/CheckModules", "/CheckCanApplyConfigurationExtensions",
    "/DumpDBCfgList", "/DeleteCfg", "/UpdateCfg", "/CompareCfg", "/MergeCfg",
    "/ManageCfgSupport", "/RollbackCfg", "/ConvertFiles",
]

KNOWN_COMMANDS = ("list", "check", "set-properties", "delete")
KNOWN_CHECKS = ("apply", "modules", "config")
KNOWN_CONTEXTS = (
    "ThinClient", "WebClient", "MobileClient", "MobileClientStandalone", "MobileAppClient",
    "Server", "MobileAppServer", "ExternalConnection", "ExternalConnectionServer",
    "ThickClientManagedApplication", "ThickClientServerManagedApplication",
    "ThickClientOrdinaryApplication", "ThickClientServerOrdinaryApplication",
)
FLAG_CHOICES = ["on", "off", "yes", "no", "+", "-"]
CONFIG_CHECK_FLAGS = ["-ConfigLogIntegrity", "-IncorrectReferences", "-UnreferenceProcedures",
                      "-HandlersExistence", "-EmptyHandlers"]

PROP_RU = {
    "safe-mode": "безопасный режим",
    "active": "активно",
    "unsafe-action-protection": "защита от опасных действий",
    "used-in-distributed-infobase": "используется в РИБ",
    "scope": "область действия",
    "security-profile-name": "профиль безопасности",
    "purpose": "назначение",
    "version": "версия",
}
FLAG_RU = {"yes": "да", "no": "нет"}
SCOPE_RU = {"infobase": "Информационная база", "data-separation": "Область данных"}
PURPOSE_RU = {"customization": "Адаптация", "add-on": "Дополнение", "patch": "Исправление"}


# --- Shared db-* helpers (same copies as the paired ports) --------------------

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


def reject_batch_commands(extra_args):
    """A Designer command line runs only its LAST batch command: one smuggled through the
    additional arguments would replace the skill's own operation while /DumpResult says 0."""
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
    and places no literal quotes inside it — 1C does not understand the \\" escaping that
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


def find_project_v8path(db_record):
    """-V8Path -> .dev.env PLATFORM_PATH -> the matching record's v8path -> root v8path."""
    v8path = dev_env.get_value("PLATFORM_PATH")
    if not v8path and db_record:
        v8path = db_record.get("v8path") or ""
    if v8path:
        return v8path
    d = os.getcwd()
    while True:
        pf = os.path.join(d, ".v8-project.json")
        if os.path.isfile(pf):
            try:
                with open(pf, encoding="utf-8-sig") as f:
                    proj = json.load(f)
                if proj.get("v8path"):
                    return str(proj["v8path"])
            except Exception:
                pass
            return None
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def exit_annotation(code):
    """Annotate an abnormal process exit so a crash is not reported as a bare number. A batch
    DESIGNER that crashes may leave the infobase locked or half-updated — surface that instead
    of a plain code. Windows exception codes and POSIX signals are both covered (the .ps1 does
    the Windows part only)."""
    win = {
        -1073741819: "0xC0000005 (access violation)",
        -1073741515: "0xC0000135 (missing DLL)",
        -1073740791: "0xC0000409 (stack overrun)",
    }
    if code in win:
        return (" — abnormal termination, exception %s; the infobase may be left in an "
                "inconsistent state; verify it before retrying" % win[code])
    if code < 0:
        try:
            name = signal.Signals(-code).name
        except (ValueError, AttributeError):
            name = "signal %d" % (-code)
        return (" — abnormal termination, %s; the infobase may be left in an inconsistent "
                "state; verify it before retrying" % name)
    return ""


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


def format_prop_value(key, value):
    if value is None or value == "":
        return ""
    v = str(value)
    if key == "scope" and v in SCOPE_RU:
        return SCOPE_RU[v]
    if key == "purpose" and v in PURPOSE_RU:
        return PURPOSE_RU[v]
    if v in FLAG_RU:
        return FLAG_RU[v]
    return v


def prop_record(records, extension):
    """PowerShell hashtables are case-insensitive; a Python dict is not, so the extension name
    from the caller is matched case-insensitively here (the platform preserves its own case)."""
    for key, record in (records or {}).items():
        if key.lower() == extension.lower():
            return record
    return None


def prop_cell(record, key):
    """The value for the table; «—» when no properties were read at all."""
    if not record:
        return "—"
    if record.get(key):
        return format_prop_value(key, record[key])
    return ""


def write_table(headers, rows):
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(str(cell)))
    line = "  " + "".join(str(h).ljust(widths[i] + 2) for i, h in enumerate(headers))
    print(line.rstrip())
    for row in rows:
        line = "  " + "".join(str(cell).ljust(widths[i] + 2) for i, cell in enumerate(row))
        print(line.rstrip())


def convert_from_ibcmd_records(text):
    """ibcmd output: «key : value» lines, records separated by a blank line."""
    records = []
    cur = {}
    for line in (text or "").splitlines():
        if not line.strip():
            if cur:
                records.append(cur)
                cur = {}
            continue
        idx = line.find(":")
        if idx < 0:
            continue
        key = line[:idx].strip()
        value = line[idx + 1:].strip().strip('"')
        if key:
            cur[key] = value
    if cur:
        records.append(cur)
    return records


def write_platform_output(text):
    """Print what the platform wrote to the console as its own labelled block. Silence stays
    silent: in batch mode 1cv8 reports through /Out and prints nothing here."""
    if not text:
        return
    t = text.rstrip()
    if not t:
        return
    limit = 65536
    if len(t) > limit:
        t = ("[... обрезано, показаны последние %d символов ...]\r\n" % limit) + t[-limit:]
    print("--- Вывод платформы ---")
    print(t)
    print("--- End ---")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        description="Configuration extensions in a 1C infobase: list, check, properties, delete",
        allow_abbrev=False,
    )
    # Parser errors in the .ps1 end through the trap with code 1; argparse's default 2 would
    # collide with «no -Force», so a malformed command line is an ordinary error.
    parser.error = lambda message: (print("Error: " + message, file=sys.stderr), sys.exit(1))
    parser.add_argument("-Command", default="")
    parser.add_argument("-V8Path", default="")
    parser.add_argument("-InfoBasePath", default="")
    parser.add_argument("-InfoBaseServer", default="")
    parser.add_argument("-InfoBaseRef", default="")
    parser.add_argument("-UserName", default="")
    parser.add_argument("-Password", default="")
    parser.add_argument("-Name", "-Extension", dest="Name", default=None)
    parser.add_argument("-All", action="store_true")
    parser.add_argument("-DryRun", action="store_true")
    parser.add_argument("-Force", action="store_true")
    parser.add_argument("-Checks", default="")
    parser.add_argument("-Context", default="")
    parser.add_argument("-SafeMode", default=None, choices=FLAG_CHOICES)
    parser.add_argument("-Active", default=None, choices=FLAG_CHOICES)
    parser.add_argument("-UnsafeActionProtection", default=None, choices=FLAG_CHOICES)
    parser.add_argument("-UsedInDistributedInfobase", default=None, choices=FLAG_CHOICES)
    parser.add_argument("-Scope", default=None, choices=["infobase", "data-separation"])
    parser.add_argument("-SecurityProfile", default=None)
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

    # --- Command and name validation ---
    cmd = (args.Command or "").strip().lower()
    if not cmd:
        print("Error: specify a command: %s" % " | ".join(KNOWN_COMMANDS), file=sys.stderr)
        sys.exit(1)
    if cmd not in KNOWN_COMMANDS:
        print("Error: unknown command '%s' (expected: %s)"
              % (args.Command, " | ".join(KNOWN_COMMANDS)), file=sys.stderr)
        sys.exit(1)
    # An empty name is destructive: /DeleteCfg -Extension "" exits 0, writes /DumpResult 0 and
    # deletes the FIRST extension of the list. It never reaches the platform in any command.
    if args.Name is not None and not str(args.Name).strip():
        print("Error: -Name is empty; omit it to address all extensions, or pass a name",
              file=sys.stderr)
        sys.exit(1)
    name = str(args.Name).strip() if args.Name is not None else ""
    has_name = bool(name)
    if (args.DryRun or args.Force) and cmd not in ("delete", "set-properties"):
        print("Error: -DryRun / -Force apply to delete and set-properties only", file=sys.stderr)
        sys.exit(1)
    if args.All and cmd != "delete":
        print("Error: -All applies to delete only (list and check address all extensions "
              "when -Name is omitted)", file=sys.stderr)
        sys.exit(1)
    if cmd == "delete":
        if has_name and args.All:
            print("Error: -Name and -All are mutually exclusive - pass one or the other",
                  file=sys.stderr)
            sys.exit(1)
        if not has_name and not args.All:
            print("Error: specify -Name <extension> or -All (an omitted name never means all)",
                  file=sys.stderr)
            sys.exit(1)
    if cmd == "set-properties" and not has_name:
        print("Error: set-properties needs -Name <extension>", file=sys.stderr)
        sys.exit(1)

    # --- Checks and contexts ---
    checks = []
    if args.Checks:
        checks = [c.strip().lower() for c in args.Checks.split(",") if c.strip()]
        for c in checks:
            if c not in KNOWN_CHECKS:
                print("Error: unknown check '%s' (expected: %s)"
                      % (c, ", ".join(KNOWN_CHECKS)), file=sys.stderr)
                sys.exit(1)
    if not checks:
        checks = ["apply", "modules"]
    contexts = []
    if args.Context:
        for c in [x.strip() for x in args.Context.split(",") if x.strip()]:
            match = next((k for k in KNOWN_CONTEXTS if k.lower() == c.lower()), None)
            if not match:
                print("Error: unknown context '%s' (expected: %s)"
                      % (c, ", ".join(KNOWN_CONTEXTS)), file=sys.stderr)
                sys.exit(1)
            contexts.append(match)
    if args.Context and "modules" not in checks:
        print("Error: -Context applies to the syntax check - add 'modules' to -Checks",
              file=sys.stderr)
        sys.exit(1)
    if not contexts:
        contexts = ["ThinClient", "Server"]

    # --- Properties for set-properties ---
    prop_flags = {}
    if args.SafeMode:
        prop_flags["safe-mode"] = "yes" if args.SafeMode.lower() in ("on", "yes", "+") else "no"
    if args.Active:
        prop_flags["active"] = "yes" if args.Active.lower() in ("on", "yes", "+") else "no"
    if args.UnsafeActionProtection:
        prop_flags["unsafe-action-protection"] = (
            "yes" if args.UnsafeActionProtection.lower() in ("on", "yes", "+") else "no")
    if args.UsedInDistributedInfobase:
        prop_flags["used-in-distributed-infobase"] = (
            "yes" if args.UsedInDistributedInfobase.lower() in ("on", "yes", "+") else "no")
    if args.Scope:
        prop_flags["scope"] = args.Scope
    if args.SecurityProfile is not None:
        prop_flags["security-profile-name"] = args.SecurityProfile
    if cmd == "set-properties" and not prop_flags:
        print("Error: set-properties needs at least one property (-SafeMode, -Active, "
              "-UnsafeActionProtection, -UsedInDistributedInfobase, -Scope, -SecurityProfile)",
              file=sys.stderr)
        sys.exit(1)

    # --- Connection ---
    args.InfoBasePath = resolve_infobase_path(args.InfoBasePath)
    if not args.InfoBasePath and (not args.InfoBaseServer or not args.InfoBaseRef):
        print("Error: specify -InfoBasePath or -InfoBaseServer + -InfoBaseRef", file=sys.stderr)
        sys.exit(1)
    if args.InfoBasePath and not os.path.isfile(os.path.join(args.InfoBasePath, "1Cv8.1CD")):
        print("Error: information base not found at %s (no 1Cv8.1CD)" % args.InfoBasePath,
              file=sys.stderr)
        sys.exit(1)

    db_record = find_project_db(args.InfoBasePath, args.InfoBaseServer, args.InfoBaseRef)

    # --- Additional arguments: each utility has its own list ---
    hints = {"/F": "-InfoBasePath", "/S": "-InfoBaseServer + -InfoBaseRef",
             "/N": "-UserName", "/P": "-Password", "--db-path": "-InfoBasePath",
             "--user": "-UserName", "--password": "-Password"}
    v8_extra = platform_args.resolve_extra_args("1cv8", args.AdditionalV8Arguments, [],
                                                hints=hints)
    ib_extra = platform_args.resolve_extra_args("ibcmd", [], args.AdditionalIbcmdArguments,
                                                hints=hints)
    reject_batch_commands(v8_extra)
    if args.AdditionalIbcmdArguments and cmd in ("check", "delete"):
        print("Error: -AdditionalIbcmdArguments does not apply to '%s' - it runs the Designer "
              "only" % cmd, file=sys.stderr)
        sys.exit(1)

    repo = repository_settings(args, db_record, name)
    base_label = args.InfoBasePath if args.InfoBasePath else \
        "%s/%s" % (args.InfoBaseServer, args.InfoBaseRef)

    # --- Resolve V8Path ---
    v8path = args.V8Path
    if not v8path:
        v8path = find_project_v8path(db_record)
    if not v8path:
        # PY-only: PS has no *nix layout; the .py port runs on *nix and keeps this fallback.
        candidates = []
        if os.name == "nt":
            candidates = (glob.glob(r"C:\Program Files\1cv8\*\bin\1cv8.exe")
                          + glob.glob(r"C:\Program Files (x86)\1cv8\*\bin\1cv8.exe"))
        else:
            candidates = (glob.glob("/opt/1cv8/*/*/1cv8")
                          + glob.glob("/opt/1cv8/*/1cv8"))
        if candidates:
            def version_key(p):
                parts = re.findall(r"\d+", os.path.basename(os.path.dirname(p))
                                   if os.path.basename(os.path.dirname(p)) != "bin"
                                   else os.path.basename(os.path.dirname(os.path.dirname(p))))
                return [int(x) for x in parts]
            v8path = max(candidates, key=version_key)
            print("Auto-selected platform %s: %s"
                  % (os.path.basename(os.path.dirname(v8path)), v8path))
        else:
            print("Error: 1C executable not found. Specify -V8Path", file=sys.stderr)
            sys.exit(1)
    if os.path.isdir(v8path):
        # PLATFORM_PATH (.dev.env) may point at the platform install dir — 1cv8 lives in bin.
        candidates = []
        for sub in ("", "bin"):
            candidates += [os.path.join(v8path, sub, "1cv8.exe"),
                           os.path.join(v8path, sub, "1cv8")]
        found = next((c for c in candidates if os.path.isfile(c)), "")
        if found:
            v8path = found
        else:
            v8path = os.path.join(v8path, "1cv8.exe" if os.name == "nt" else "1cv8")
    if not os.path.isfile(v8path):
        print("Error: 1C executable not found at %s" % v8path, file=sys.stderr)
        sys.exit(1)

    # --- Platform utilities: both are needed, the command picks ---
    bin_dir = os.path.dirname(v8path)
    suffix = os.path.splitext(v8path)[1]
    if os.path.basename(v8path).lower().startswith("ibcmd"):
        ibcmd_exe = v8path
        v8_exe = os.path.join(bin_dir, "1cv8" + suffix)
    else:
        v8_exe = v8path
        ibcmd_exe = os.path.join(bin_dir, "ibcmd" + suffix)
    has_v8 = os.path.isfile(v8_exe)
    has_ibcmd = os.path.isfile(ibcmd_exe)

    # --- Platform runners ---
    def run_process(exe, arguments):
        try:
            return subprocess.run([exe] + arguments, input="", capture_output=True,
                                  text=True, encoding="utf-8", errors="replace")
        except OSError as exc:
            print("Error: cannot start %s: %s" % (exe, exc), file=sys.stderr)
            sys.exit(1)

    def invoke_designer(op_args):
        """Designer: connection, repository credentials and /Out are owned here."""
        if not has_v8:
            print("Error: 1C executable not found at %s" % v8_exe, file=sys.stderr)
            sys.exit(1)
        temp_dir = tempfile.mkdtemp(prefix="db_cfe_admin_")
        try:
            arguments = ["DESIGNER"]
            if args.InfoBaseServer and args.InfoBaseRef:
                arguments += ["/S", "%s/%s" % (args.InfoBaseServer, args.InfoBaseRef)]
            else:
                arguments += ["/F", args.InfoBasePath]
            if args.UserName:
                arguments.append("/N" + args.UserName)
            if args.Password:
                arguments.append("/P" + args.Password)
            # A base under a repository accepts no Designer operation without these.
            arguments += repository_args(repo)
            arguments += op_args
            out_file = os.path.join(temp_dir, "out.txt")
            arguments += ["/Out", out_file]
            result_file = os.path.join(temp_dir, "result.txt")
            arguments += ["/DumpResult", result_file]
            arguments.append("/DisableStartupDialogs")
            arguments += v8_extra
            print("Running: 1cv8.exe " + platform_args.protect_secrets(
                " ".join(platform_args.format_args_for_display(arguments, "1cv8")),
                [args.Password, args.UserName, repo["password"]]))
            result = run_process(v8_exe, arguments)
            log = ""
            if os.path.isfile(out_file):
                try:
                    with open(out_file, encoding="utf-8-sig", errors="replace") as f:
                        log = f.read().strip()
                except OSError:
                    log = ""
            # Only an exit-0 run needs the second signal: a non-zero code already fails.
            dump_error = dump_result_error(result_file) if result.returncode == 0 else ""
            return {"ExitCode": result.returncode, "Log": log,
                    "Output": result.stdout + result.stderr, "DumpError": dump_error}
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def invoke_ibcmd(op_args):
        arguments = list(op_args)
        arguments.append("--db-path=%s" % args.InfoBasePath)
        if args.UserName:
            arguments.append("--user=%s" % args.UserName)
        if args.Password:
            arguments.append("--password=%s" % args.Password)
        arguments += ib_extra
        print("Running: ibcmd " + platform_args.protect_secrets(
            " ".join(platform_args.format_args_for_display(arguments, "ibcmd")),
            [args.Password, args.UserName]))
        result = run_process(ibcmd_exe, arguments)
        return {"ExitCode": result.returncode, "Output": result.stdout + result.stderr}

    def write_platform_failure(result, what):
        print("Error: %s (code: %s)%s"
              % (what, result["ExitCode"], exit_annotation(result["ExitCode"])),
              file=sys.stderr)
        if result.get("DumpError"):
            print("  " + result["DumpError"], file=sys.stderr)
        if result.get("Log"):
            print("--- Log ---")
            print(result["Log"])
            print("--- End ---")
        write_platform_output(result.get("Output"))

    # --- Extension properties: ibcmd only, and only for a file infobase ---
    def properties_unavailable_reason():
        if not args.InfoBasePath:
            return ("свойства читает ibcmd, а он подключается к файловой базе (--db-path)")
        if not has_ibcmd:
            return ("рядом с 1cv8 нет ibcmd (%s) - эта установка платформы его не содержит"
                    % ibcmd_exe)
        return None

    def extension_properties():
        """Map «extension name» -> property record. Empty when ibcmd is unavailable."""
        if properties_unavailable_reason():
            return {}
        r = invoke_ibcmd(["infobase", "config", "extension", "list"])
        if r["ExitCode"] != 0:
            return {}
        result = {}
        for rec in convert_from_ibcmd_records(r["Output"]):
            if rec.get("name"):
                result[str(rec["name"])] = rec
        return result

    def extension_names():
        """Names from Designer, so it works without ibcmd and on a server infobase."""
        r = invoke_designer(["/DumpDBCfgList", "-AllExtensions"])
        if r["ExitCode"] != 0 or r["DumpError"]:
            write_platform_failure(r, "cannot list extensions")
            sys.exit(1)
        return [line.strip() for line in (r["Log"] or "").splitlines() if line.strip()]

    # ========================================================================
    # Commands
    # ========================================================================

    if cmd == "list":
        names = extension_names()
        if has_name:
            names = [n for n in names if n.lower() == name.lower()]
            if not names:
                print("[РАСШИРЕНИЯ] %s   (0)" % base_label)
                print("  расширение '%s' в базе не найдено" % name)
                sys.exit(1)
        print("[РАСШИРЕНИЯ] %s   (%d)" % (base_label, len(names)))
        if not names:
            print("  расширений нет")
            sys.exit(0)
        props = extension_properties()
        reason = properties_unavailable_reason()
        rows = []
        for n in names:
            rec = props.get(n)
            rows.append([n, prop_cell(rec, "purpose"), prop_cell(rec, "active"),
                         prop_cell(rec, "safe-mode"), prop_cell(rec, "unsafe-action-protection"),
                         prop_cell(rec, "used-in-distributed-infobase"),
                         prop_cell(rec, "scope")])
        write_table(["Имя", "Назначение", "Активно", "Безопасный режим", "Защита", "РИБ",
                     "Область"], rows)
        if reason:
            print("  свойства недоступны: %s" % reason)
        sys.exit(0)

    if cmd == "check":
        # The extension list is not requested up front: the platform itself answers
        # «extension not found», and an extra Designer launch costs more.
        target = name if has_name else None
        print("[ПРОВЕРКА] %s · %s" % (base_label, target if target else "все расширения"))
        failed = 0
        done = 0
        rows = []

        if "apply" in checks:
            op_args = ["/CheckCanApplyConfigurationExtensions"]
            if target:
                op_args += ["-Extension", target]
            r = invoke_designer(op_args)
            done += 1
            log_lines = [ln for ln in (r["Log"] or "").splitlines() if ln.strip()]
            # The return code of this command is unreliable: some refusals (&Вместо on a
            # missing method) come with code 0 and only a line in /Out, and an applicable
            # extension writes an empty log. A refusal is therefore any log line.
            if r["ExitCode"] == 0 and not log_lines and not r["DumpError"]:
                rows.append({"Label": "применимость", "Status": "ОК", "Note": "",
                             "Lines": []})
            elif r["ExitCode"] in (0, 1):
                failed += 1
                note = r["DumpError"] if not log_lines else ""
                rows.append({"Label": "применимость", "Status": "ОШИБКА", "Note": note,
                             "Lines": log_lines})
            else:
                failed += 1
                note = "код %s%s" % (r["ExitCode"], exit_annotation(r["ExitCode"]))
                rows.append({"Label": "применимость", "Status": "СБОЙ", "Note": note,
                             "Lines": log_lines})

        # modules and config share one /CheckConfig launch. Without context flags the platform
        # reports «ошибок не обнаружено» on a definitely broken module — the set is explicit.
        want_modules = "modules" in checks
        want_config = "config" in checks
        if want_modules or want_config:
            op_args = ["/CheckConfig"]
            if want_modules:
                for c in contexts:
                    op_args.append("-" + c)
            if want_config:
                op_args += CONFIG_CHECK_FLAGS
            if target:
                op_args += ["-Extension", target]
            else:
                op_args.append("-AllExtensions")
            r = invoke_designer(op_args)
            label = ("модули и конфигурация" if want_modules and want_config
                     else "модули" if want_modules else "конфигурация")
            done += 1
            log_lines = [ln for ln in (r["Log"] or "").splitlines() if ln.strip()]
            if r["ExitCode"] == 0 and not r["DumpError"]:
                note = "(%s)" % ", ".join(contexts) if want_modules else ""
                rows.append({"Label": label, "Status": "ОК", "Note": note, "Lines": []})
            elif r["ExitCode"] in (0, 1, 101):
                failed += 1
                rows.append({"Label": label, "Status": "ОШИБКА", "Note": r["DumpError"],
                             "Lines": log_lines})
            else:
                failed += 1
                note = "код %s%s" % (r["ExitCode"], exit_annotation(r["ExitCode"]))
                rows.append({"Label": label, "Status": "СБОЙ", "Note": note,
                             "Lines": log_lines})

        # Platform messages are printed line by line under their check: they name the extension
        # and the place of the error, and with several extensions one joined line is unreadable.
        width = max((len(row["Label"]) for row in rows), default=0)
        for row in rows:
            line = "  " + row["Label"].ljust(width + 2) + row["Status"].ljust(9)
            if row["Note"]:
                line += row["Note"]
            print(line.rstrip())
            for ln in row["Lines"]:
                print("      " + ln.strip())
        if failed > 0:
            print("Итог: провалено %d из %d" % (failed, done))
            sys.exit(1)
        print("Итог: пройдено %d из %d" % (done, done))
        sys.exit(0)

    if cmd == "set-properties":
        reason = properties_unavailable_reason()
        if reason:
            print("Error: cannot set properties - %s" % reason, file=sys.stderr)
            sys.exit(1)
        before = extension_properties()
        before_rec = prop_record(before, name)
        if before_rec is None:
            print("Error: extension '%s' not found in the infobase" % name, file=sys.stderr)
            sys.exit(1)
        # The change is shown before it is made; only -Force makes it.
        if args.DryRun or not args.Force:
            print("[СВОЙСТВА] %s · %s   (план)" % (base_label, name))
            for key, want in prop_flags.items():
                was = format_prop_value(key, (before_rec or {}).get(key))
                print("  " + PROP_RU.get(key, key).ljust(30) + "%s → %s"
                      % (was, format_prop_value(key, want)))
            if args.DryRun:
                print("[DRY-RUN] Nothing changed.")
                sys.exit(0)
            print("Error: set-properties changes the infobase - pass -Force (review the plan "
                  "with -DryRun first)", file=sys.stderr)
            sys.exit(2)
        op_args = ["infobase", "config", "extension", "update", "--name=%s" % name]
        for key, want in prop_flags.items():
            op_args.append("--%s=%s" % (key, want))
        r = invoke_ibcmd(op_args)
        if r["ExitCode"] != 0:
            print("Error: cannot set properties (code: %s)%s"
                  % (r["ExitCode"], exit_annotation(r["ExitCode"])), file=sys.stderr)
            write_platform_output(r["Output"])
            sys.exit(1)
        # Postcondition: the state is re-read, not taken from the exit code.
        after = extension_properties()
        after_rec = prop_record(after, name)
        if after_rec is None:
            print("Error: extension '%s' disappeared after the update" % name, file=sys.stderr)
            sys.exit(1)
        print("[СВОЙСТВА] %s · %s" % (base_label, name))
        changed = 0
        stale = []
        for key, want in prop_flags.items():
            was = format_prop_value(key, (before_rec or {}).get(key))
            now = format_prop_value(key, (after_rec or {}).get(key))
            expected = format_prop_value(key, want)
            if was != now:
                print("  " + PROP_RU.get(key, key).ljust(30) + "%s → %s" % (was, now))
                changed += 1
            elif now != expected:
                stale.append("%s: просили '%s', в базе осталось '%s'"
                             % (PROP_RU.get(key, key), expected, now))
        if stale:
            for s in stale:
                print("  " + s)
            print("Итог: изменено %d, не применено %d" % (changed, len(stale)))
            sys.exit(1)
        if changed == 0:
            print("  свойства уже в этом состоянии")
        print("Итог: изменено %d" % changed)
        sys.exit(0)

    if cmd == "delete":
        names = extension_names()
        if not names:
            print("[УДАЛЕНИЕ] %s" % base_label)
            print("  расширений нет - удалять нечего")
            sys.exit(0)
        if has_name:
            match = [n for n in names if n.lower() == name.lower()]
            if not match:
                print("Error: extension '%s' not found in the infobase" % name,
                      file=sys.stderr)
                sys.exit(1)
            targets = match
        else:
            targets = names
        print("[УДАЛЕНИЕ] %s   (будет удалено: %d)" % (base_label, len(targets)))
        # The plan first; only -Force deletes. Extension data goes with the extension.
        if args.DryRun or not args.Force:
            for t in targets:
                print("  будет удалено: %s" % t)
            if args.DryRun:
                print("[DRY-RUN] Nothing deleted.")
                sys.exit(0)
            print("Error: delete removes the extension and its data from the infobase - pass "
                  "-Force (review the plan with -DryRun first)", file=sys.stderr)
            sys.exit(2)
        for t in targets:
            # The name is non-empty by construction: an empty one is refused by the parser,
            # and the list came from the platform.
            r = invoke_designer(["/DeleteCfg", "-Extension", t])
            if r["ExitCode"] != 0:
                write_platform_failure(r, "cannot delete extension '%s'" % t)
                sys.exit(1)
            print("  удалено: %s" % t)
        # Postcondition: the list is re-read — the exit code alone proves nothing.
        rest = extension_names()
        for t in targets:
            if any(n.lower() == t.lower() for n in rest):
                print("Error: platform reported success, but '%s' is still in the infobase"
                      % t, file=sys.stderr)
                sys.exit(1)
        print("Итог: удалено %d, осталось %d" % (len(targets), len(rest)))
        sys.exit(0)


if __name__ == "__main__":
    main()
