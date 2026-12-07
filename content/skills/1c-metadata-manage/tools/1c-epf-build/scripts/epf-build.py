#!/usr/bin/env python3
# epf-build v1.32 — Build external data processor or report (EPF/ERF) from XML sources
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Synced with epf-build.ps1 v1.32 (upstream 4a8f523): platform source checks before the build
# (-Checks/-Context/-ConfigSrc, a temporary stub base with the object embedded), manual-query
# hints, absolute paths, batch-command guard, secret masking longest-first, /DumpResult verdict.
# Local: pure Python, no pwsh fallback; *nix platform layout and a Python stub-db-create.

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


def resolve_v8path(v8path):
    """Resolve path to a 1C executable (1cv8; ibcmd only when given explicitly)."""
    if not v8path:
        # 1c-rules: .dev.env is the single source of truth and wins over
        # .v8-project.json, which stays supported as the legacy fallback.
        v8path = dev_env.get_value('PLATFORM_PATH') or _find_project_v8path()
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



_PROJECT_MARKERS = (".dev.env", ".v8-project.json")
V8_BATCH_KEYS = [
    "/CheckConfig", "/CheckModules", "/CheckCanApplyConfigurationExtensions",
    "/DumpDBCfgList", "/DeleteCfg", "/UpdateCfg", "/CompareCfg", "/MergeCfg",
    "/ManageCfgSupport", "/RollbackCfg", "/ConvertFiles",
]
SOURCE_CHECKS = ("modules", "handlers", "unreferenced", "empty-handlers", "config")


def find_project_root(start=None):
    origin = os.path.abspath(start or os.getcwd())
    d = origin
    while True:
        if any(os.path.isfile(os.path.join(d, m)) for m in _PROJECT_MARKERS):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return origin
        d = parent


def _is_absolute(path):
    return bool(os.path.isabs(path) or re.match(r"^[A-Za-z]:[\\/]", path) or path.startswith("\\\\"))


def _same_path(a, b):
    try:
        a = os.path.normcase(os.path.abspath(a)).rstrip("\\/")
        b = os.path.normcase(os.path.abspath(b)).rstrip("\\/")
    except (TypeError, ValueError):
        return False
    return a == b


def resolve_infobase_path(path):
    path = platform_args.clean_infobase_path(path, "-InfoBasePath")
    if not path:
        return path
    if not _is_absolute(path):
        path = os.path.join(find_project_root(), path)
    return os.path.abspath(path).rstrip("\\/") if len(path) > 3 else os.path.abspath(path)


def resolve_work_path(path):
    if not path:
        return path
    if not _is_absolute(path):
        path = os.path.abspath(os.path.join(os.getcwd(), path))
    return path.rstrip("\\/") if len(path) > 3 else path


def find_project_db(info_base_path="", server="", ref=""):
    d = os.getcwd()
    while True:
        pf = os.path.join(d, ".v8-project.json")
        if os.path.isfile(pf):
            try:
                with open(pf, encoding="utf-8-sig") as handle:
                    data = json.load(handle)
            except (OSError, ValueError):
                return None
            for record in data.get("databases") or []:
                if info_base_path and record.get("path"):
                    if _same_path(os.path.join(d, str(record["path"])), info_base_path):
                        return record
                if server and ref and record.get("server") and record.get("ref"):
                    if (str(record["server"]).lower() == server.lower()
                            and str(record["ref"]).lower() == ref.lower()):
                        return record
            return None
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def reject_batch_commands(extra_args, engine):
    if engine == "ibcmd":
        return
    for token in extra_args:
        for key in V8_BATCH_KEYS:
            if platform_args.key_matches(token, key):
                print("Error: %s is a batch command; passed via -AdditionalV8Arguments it "
                      "would replace the skill's own operation (a command line runs only its "
                      "last batch command)" % key, file=sys.stderr)
                sys.exit(1)


def mask_secrets(text, secrets):
    for value in sorted((v for v in secrets if v), key=len, reverse=True):
        text = text.replace(value, "***")
    return text


def dump_result_error(result_file):
    code = ""
    try:
        with open(result_file, encoding="utf-8-sig", errors="replace") as handle:
            code = "".join(ch for ch in handle.read() if ch.isdigit() or ch == "-")
    except OSError:
        pass
    if code == "0":
        return ""
    if code:
        return "batch result %s reported by /DumpResult (0 = success)" % code
    return "/DumpResult wrote no result - the batch command did not complete"


def get_source_check_list(checks):
    """-Checks off wins; otherwise explicit list or the project externalCheck toggle."""
    if checks:
        values = [part.strip().lower() for part in checks.split(",") if part.strip()]
        if "off" in values:
            return []
        for value in values:
            if value not in SOURCE_CHECKS:
                print("Error: unknown check '%s' (expected: %s or off)"
                      % (value, ", ".join(SOURCE_CHECKS)), file=sys.stderr)
                sys.exit(1)
        return values
    d = os.getcwd()
    while True:
        pf = os.path.join(d, ".v8-project.json")
        if os.path.isfile(pf):
            try:
                with open(pf, encoding="utf-8-sig") as handle:
                    data = json.load(handle)
                if data.get("externalCheck") is False:
                    return []
            except (OSError, ValueError):
                pass
            break
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return ["modules", "handlers"]


def get_check_flags(checks, contexts):
    flags = []
    if "modules" in checks:
        flags += ["-" + context for context in contexts]
    if "handlers" in checks:
        flags.append("-HandlersExistence")
    if "unreferenced" in checks:
        flags.append("-UnreferenceProcedures")
    if "empty-handlers" in checks:
        flags.append("-EmptyHandlers")
    if "config" in checks:
        flags += ["-ConfigLogIntegrity", "-IncorrectReferences"]
    return flags


def is_external_source(source_file):
    """The platform check embeds the object into a stub configuration, so it needs a real
    ExternalDataProcessor/ExternalReport root. A non-object XML has nothing to check — the
    check is reported as skipped instead of failing the build (the .ps1 has no such path)."""
    try:
        with open(source_file, encoding="utf-8-sig", errors="replace") as handle:
            head = handle.read(4096)
    except OSError:
        return False
    return bool(re.search(r'<(ExternalDataProcessor|ExternalReport)[\s>]', head))


def scan_manual_query_lists(source_dir):
    object_dir = os.path.join(source_dir, os.path.splitext(os.path.basename(source_dir))[0])
    names = []
    if not os.path.isdir(object_dir):
        return names
    for root, _dirs, files in os.walk(object_dir):
        for filename in files:
            if filename != "Form.xml":
                continue
            try:
                with open(os.path.join(root, filename), encoding="utf-8-sig", errors="replace") as handle:
                    text = handle.read()
            except OSError:
                continue
            names += re.findall(r'(?s)<Attribute name="([^"]+)"(?:(?!</Attribute>).)*?<ManualQuery>true</ManualQuery>', text)
    return names


def write_manual_query_hint(platform_text, auto_created, manual_lists):
    if not auto_created or not manual_lists or not platform_text:
        return
    list_error = "Неверно указана главная таблица" in platform_text
    for name in manual_lists:
        if 'Неверный путь к данным: "%s.' % name in platform_text:
            list_error = True
    if list_error:
        print("[note] A form with a manual-query dynamic list cannot be built without an "
              "infobase: specify the database")


def resolve_config_src(value, info_base_path, server, ref):
    if value:
        if not os.path.isdir(value):
            print(f"Error: -ConfigSrc not found: {value}", file=sys.stderr)
            sys.exit(1)
        return os.path.abspath(value)
    env_file = dev_env.find_dev_env_file()
    if env_file:
        root = os.path.dirname(env_file)
        exp = dev_env.get_value("EXPORT_PATH")
        candidate = (root if not exp else
                     (exp if _is_absolute(exp) else os.path.join(root, exp)))
        if os.path.isfile(os.path.join(candidate, "Configuration.xml")):
            return os.path.abspath(candidate)
        if exp:
            print("WARNING: .dev.env EXPORT_PATH is not a configuration dump "
                  f"(no Configuration.xml): {candidate} — общие модули конфигурации проверке недоступны")
    record = find_project_db(info_base_path, server, ref)
    if not record or not record.get("configSrc"):
        return None
    path = str(record["configSrc"])
    if not _is_absolute(path):
        d = os.getcwd()
        while True:
            pf = os.path.join(d, ".v8-project.json")
            if os.path.isfile(pf):
                path = os.path.join(d, path)
                break
            parent = os.path.dirname(d)
            if parent == d:
                break
            d = parent
    if not os.path.isdir(path):
        print(f"WARNING: configSrc базы не найден: {path} — общие модули конфигурации проверке недоступны")
        return None
    return path


def resolve_source_path(line, source_dir):
    match = re.search(r'(?:Обработка|Отчет|DataProcessor|Report)\.([^.]+)\.(?:Форма|Form)\.([^.]+)\.', line)
    if match:
        candidate = os.path.join(source_dir, match.group(1), "Forms", match.group(2), "Ext", "Form", "Module.bsl")
        if os.path.isfile(candidate):
            return candidate
    match = re.search(r'(?:Обработка|Отчет|DataProcessor|Report)\.([^.]+)\.(МодульОбъекта|ObjectModule)', line)
    if match:
        candidate = os.path.join(source_dir, match.group(1), "Ext", "ObjectModule.bsl")
        if os.path.isfile(candidate):
            return candidate
    match = re.search(r'(?:Обработка|Отчет|DataProcessor|Report)\.([^.]+)\.(МодульМенеджера|ManagerModule)', line)
    if match:
        candidate = os.path.join(source_dir, match.group(1), "Ext", "ManagerModule.bsl")
        if os.path.isfile(candidate):
            return candidate
    return None


def undefined_module_hint(line, code_line, hinted, config_src):
    match = re.search(r"Переменная не определена \(([^)]+)\)", line)
    if not match:
        return None
    name = match.group(1)
    if not re.search(r"<<\?>>\s*" + re.escape(name) + r"\s*\.", code_line):
        return None
    if name.lower() in hinted:
        return None
    hinted.add(name.lower())
    if not config_src:
        return "похоже на общий модуль конфигурации — выгрузка конфигурации проверке не передана"
    folder = os.path.join(config_src, "CommonModules")
    if os.path.isdir(folder) and any(os.path.splitext(f)[0].lower() == name.lower()
                                     for f in os.listdir(folder) if f.lower().endswith(".xml")):
        return (f"общий модуль {name} есть в configSrc, но недоступен в контексте проверки "
                "(см. «Проверка: …» в строке выше)")
    return f"общего модуля {name} нет в configSrc ({config_src})"


def invoke_source_check(v8path, base_path, flags, source_dir, extra_args, config_src):
    exe_dir = os.path.dirname(v8path)
    leaf = os.path.basename(v8path).lower()
    v8 = os.path.join(exe_dir, "1cv8.exe" if os.name == "nt" else "1cv8") if leaf.startswith("ibcmd") else v8path
    if not os.path.isfile(v8):
        print(f"[note] source check skipped: 1cv8 not found at {v8}")
        return False
    temp_dir = tempfile.mkdtemp(prefix="epf_check_")
    try:
        out_file = os.path.join(temp_dir, "check_log.txt")
        result_file = os.path.join(temp_dir, "check_result.txt")
        arguments = (["DESIGNER", "/F", base_path, "/CheckConfig"] + flags
                     + ["/Out", out_file, "/DumpResult", result_file, "/DisableStartupDialogs"]
                     + extra_args)
        print("Running: 1cv8.exe " + mask_secrets(
            " ".join(platform_args.format_args_for_display(arguments, "1cv8")),
            [line for line in arguments if line.startswith("/P")]))
        result = subprocess.run([v8] + arguments, capture_output=True, text=True)
        lines = []
        if os.path.isfile(out_file):
            try:
                with open(out_file, encoding="utf-8-sig", errors="replace") as handle:
                    lines = [line for line in handle.read().splitlines() if line.strip()]
            except OSError:
                pass
        dump_error = dump_result_error(result_file)
        if result.returncode == 0 and not dump_error:
            return False
        print("Error: платформа нашла проблемы в исходниках — сборка отменена", file=sys.stderr)
        if not lines:
            print(f"  платформа вернула код {result.returncode} без сообщений", file=sys.stderr)
        if dump_error and result.returncode == 0:
            print("  " + dump_error, file=sys.stderr)
        hinted = set()
        for index, line in enumerate(lines):
            print("  " + line.rstrip(), file=sys.stderr)
            source_path = resolve_source_path(line, source_dir)
            if source_path:
                print("    -> " + source_path, file=sys.stderr)
            if index > 0:
                hint = undefined_module_hint(lines[index - 1], line, hinted, config_src)
                if hint:
                    print("    [hint] " + hint, file=sys.stderr)
        return True
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def new_stub_base(stub_script, source_dir, v8path, base_path, embed, config_src,
                  additional_v8, additional_ibcmd):
    command = [sys.executable, stub_script, "-SourceDir", source_dir,
               "-V8Path", v8path, "-TempBasePath", base_path]
    if embed:
        command += ["-EmbedSourceFile", embed]
        if config_src:
            command += ["-ConfigSrc", config_src]
    for value in additional_v8:
        command += ["-AdditionalV8Arguments", value]
    for value in additional_ibcmd:
        command += ["-AdditionalIbcmdArguments", value]
    return subprocess.run(command).returncode


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        description="Build external data processor or report (EPF/ERF) from XML sources",
        allow_abbrev=False,
    )
    parser.add_argument("-V8Path", default="", help="Path to 1cv8.exe or its bin directory")
    parser.add_argument("-InfoBasePath", default="", help="Path to file infobase")
    parser.add_argument("-InfoBaseServer", default="", help="1C server (for server infobase)")
    parser.add_argument("-InfoBaseRef", default="", help="Infobase name on server")
    parser.add_argument("-UserName", default="", help="1C user name")
    parser.add_argument("-Password", default="", help="1C user password")
    parser.add_argument("-SourceFile", required=True, help="Path to root XML source file")
    parser.add_argument("-OutputFile", required=True, help="Path to output EPF/ERF file")
    parser.add_argument("-Checks", default="",
                        help="Source checks: modules, handlers, unreferenced, empty-handlers, "
                             "config, or off (default: modules,handlers)")
    parser.add_argument("-Context", default="", help="Syntax-check contexts (default: ThinClient,Server)")
    parser.add_argument("-ConfigSrc", default="", help="Configuration dump with common modules")
    parser.add_argument("-AdditionalV8Arguments", action="append", default=[],
                        help="Extra 1cv8 arguments (comma-separated or repeated). "
                             "A value starting with '-' needs the -Flag=value form.")
    parser.add_argument("-AdditionalIbcmdArguments", action="append", default=[],
                        help="Extra ibcmd arguments, --key=value form "
                             "(comma-separated or repeated). Use -Flag=value to pass them.")
    args = parser.parse_args()
    args.InfoBasePath = resolve_infobase_path(args.InfoBasePath)
    args.SourceFile = resolve_work_path(args.SourceFile)
    args.OutputFile = resolve_work_path(args.OutputFile)
    args.ConfigSrc = resolve_work_path(args.ConfigSrc)
    if not os.path.isfile(args.SourceFile):
        print(f"Error: source file not found: {args.SourceFile}", file=sys.stderr)
        sys.exit(1)
    if not is_external_source(args.SourceFile):
        print("Error: the source is not an ExternalDataProcessor/ExternalReport XML — "
              "nothing to build", file=sys.stderr)
        sys.exit(1)

    # --- Resolve V8Path ---
    v8path = resolve_v8path(args.V8Path)
    engine = "ibcmd" if os.path.basename(v8path).lower().startswith("ibcmd") else "1cv8"
    extra_args = platform_args.resolve_extra_args(
        engine, args.AdditionalV8Arguments, args.AdditionalIbcmdArguments)
    reject_batch_commands(extra_args, engine)
    if engine == "ibcmd" and args.InfoBaseServer and args.InfoBaseRef:
        print("Error: ibcmd supports file infobases only (use -InfoBasePath or omit for stub)", file=sys.stderr)
        sys.exit(1)

    # --- Source checks: a broken EPF must not reach the user ---
    check_list = get_source_check_list(args.Checks)
    contexts = [part.strip() for part in args.Context.split(",") if part.strip()]
    if not contexts:
        contexts = ["ThinClient", "Server"]
    elif check_list and "modules" not in check_list:
        print("Error: -Context задан, но в -Checks нет modules — контексты относятся только к ней",
              file=sys.stderr)
        sys.exit(1)
    source_dir = os.path.dirname(os.path.abspath(args.SourceFile))
    manual_query_lists = scan_manual_query_lists(args.SourceFile)
    check_config_src = resolve_config_src(args.ConfigSrc, args.InfoBasePath,
                                          args.InfoBaseServer, args.InfoBaseRef) if check_list else None
    stub_script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stub-db-create.py")
    check_base = None

    # --- Auto-create stub database if no connection specified ---
    auto_created_base = None
    if not args.InfoBasePath and (not args.InfoBaseServer or not args.InfoBaseRef):
        auto_base_path = os.path.join(tempfile.gettempdir(), f"epf_stub_db_{random.randint(0, 999999)}")
        print("No database specified. Creating temporary stub database...")
        code = new_stub_base(stub_script, source_dir, v8path, auto_base_path,
                             args.SourceFile if check_list else None, check_config_src,
                             args.AdditionalV8Arguments, args.AdditionalIbcmdArguments)
        if code != 0:
            if check_list:
                print("Error: платформа не приняла исходники при подготовке проверки — сборка отменена",
                      file=sys.stderr)
                print("  сообщение платформы выше; имя объекта в нём конфигурационное: "
                      "DataProcessor/Report = проверяемая внешняя обработка/отчёт", file=sys.stderr)
            else:
                print("Error: failed to create stub database", file=sys.stderr)
            sys.exit(1)
        args.InfoBasePath = auto_base_path
        auto_created_base = auto_base_path
        if check_list:
            check_base = auto_base_path
    elif check_list:
        # The user's base must not receive the tested object: checks get their own stub.
        check_base = os.path.join(tempfile.gettempdir(), f"epf_check_db_{random.randint(0, 999999)}")
        print("Creating temporary database for the source check...")
        code = new_stub_base(stub_script, source_dir, v8path, check_base, args.SourceFile,
                             check_config_src, args.AdditionalV8Arguments,
                             args.AdditionalIbcmdArguments)
        if code != 0:
            print("Error: платформа не приняла исходники при подготовке проверки — сборка отменена",
                  file=sys.stderr)
            print("  сообщение платформы выше; имя объекта в нём конфигурационное: "
                  "DataProcessor/Report = проверяемая внешняя обработка/отчёт", file=sys.stderr)
            sys.exit(1)

    # --- Validate source file ---
    if not os.path.isfile(args.SourceFile):
        print(f"Error: source file not found: {args.SourceFile}", file=sys.stderr)
        sys.exit(1)

    # --- Run the source check: the check is an 1cv8 pass, never ibcmd ---
    if check_list and check_base:
        check_extra = [] if engine == "ibcmd" else extra_args
        found = invoke_source_check(v8path, check_base, get_check_flags(check_list, contexts),
                                    source_dir, check_extra, check_config_src)
        if found:
            if auto_created_base and os.path.exists(auto_created_base):
                shutil.rmtree(auto_created_base, ignore_errors=True)
            if check_base and os.path.exists(check_base):
                shutil.rmtree(check_base, ignore_errors=True)
            sys.exit(1)

    # --- Ensure output directory exists ---
    out_dir = os.path.dirname(args.OutputFile)
    if out_dir and not os.path.exists(out_dir):
        os.makedirs(out_dir, exist_ok=True)

    # --- Temp dir ---
    temp_dir = os.path.join(tempfile.gettempdir(), f"epf_build_{random.randint(0, 999999)}")
    os.makedirs(temp_dir, exist_ok=True)

    try:
        if engine == "ibcmd":
            # --- ibcmd branch: build EPF/ERF via config import --out ---
            src_dir = os.path.dirname(os.path.abspath(args.SourceFile))
            arguments = ["infobase", "config", "import", src_dir, f"--out={args.OutputFile}", f"--db-path={args.InfoBasePath}"]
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
            result = run_ibcmd([v8path] + arguments, warn_no_user=False)
            exit_code = result.returncode
            out_missing = exit_code == 0 and not platform_args.output_file_non_empty(args.OutputFile)
            if out_missing:
                exit_code = 1
            if exit_code == 0:
                print(f"External data processor/report built successfully: {args.OutputFile}")
            elif out_missing:
                print(f"Error: exit code 0 but no non-empty file at {args.OutputFile} \u2014 build produced no output", file=sys.stderr)
            else:
                print(f"Error building external data processor/report (code: {exit_code})", file=sys.stderr)
            if result.stdout:
                print(result.stdout)
            if result.stderr:
                print(result.stderr, file=sys.stderr)
            if exit_code != 0:
                write_manual_query_hint((result.stdout or "") + (result.stderr or ""),
                                        auto_created_base, manual_query_lists)
            sys.exit(exit_code)

        # --- Build arguments ---
        arguments = ["DESIGNER"]

        if args.InfoBaseServer and args.InfoBaseRef:
            arguments += ["/S", f"{args.InfoBaseServer}/{args.InfoBaseRef}"]
        else:
            arguments += ["/F", args.InfoBasePath]

        if args.UserName:
            arguments.append(f"/N{args.UserName}")
        if args.Password:
            arguments.append(f"/P{args.Password}")

        arguments += ["/LoadExternalDataProcessorOrReportFromFiles", args.SourceFile, args.OutputFile]

        # --- Output ---
        out_file = os.path.join(temp_dir, "build_log.txt")
        arguments += ["/Out", out_file]
        result_file = os.path.join(temp_dir, "batch_result.txt")
        arguments += ["/DumpResult", result_file]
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
        # Postcondition: exit 0 without the expected output is a false success.
        out_missing = exit_code == 0 and not platform_args.output_file_non_empty(args.OutputFile)
        if out_missing:
            exit_code = 1
        if exit_code == 0:
            print(f"Build completed successfully: {args.OutputFile}")
        elif out_missing:
            print(f"Error: exit code 0 but no non-empty file at {args.OutputFile} \u2014 build produced no output", file=sys.stderr)
        else:
            print(f"Error building (code: {exit_code})", file=sys.stderr)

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
        if exit_code != 0:
            write_manual_query_hint((log_content or "") + (result.stdout or ""),
                                    auto_created_base, manual_query_lists)

        sys.exit(exit_code)

    finally:
        if os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)
        if auto_created_base and os.path.exists(auto_created_base):
            shutil.rmtree(auto_created_base, ignore_errors=True)
        if check_base and check_base != auto_created_base and os.path.exists(check_base):
            shutil.rmtree(check_base, ignore_errors=True)


if __name__ == "__main__":
    main()
