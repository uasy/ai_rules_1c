#!/usr/bin/env python3
# db-dump-xml v1.32 — Dump 1C configuration to XML files
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Synced with db-dump-xml.ps1 v1.32 (upstream 4a8f523): -Mode "" chooses the mode (a listed
# object set is always Partial, a first Changes dump becomes Full, a missing ConfigDumpInfo.xml
# refuses incremental), -ObjectsFile, -Mode UpdateInfo, repository credentials and their
# masking, 1cv8 Changes without -force (a format mismatch is then reported, with a hint),
# ibcmd --sync and a full export over a non-empty directory through a temp directory, only
# absolute paths reach the platform, batch commands are refused in the extra arguments.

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


# --- Upstream 4a8f523 contracts (db-dump-xml.ps1 v1.32) ---------------------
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


def copy_tree_over(source, destination):
    """Copy a tree over a directory: files are replaced, extra files in the receiver stay —
    the way Designer writes a full dump (stale objects, .git and the like are untouched)."""
    root = os.path.abspath(source).rstrip("\\/")
    for dirpath, _dirnames, filenames in os.walk(root):
        rel = os.path.relpath(dirpath, root)
        target_dir = destination if rel == "." else os.path.join(destination, rel)
        os.makedirs(target_dir, exist_ok=True)
        for name in filenames:
            shutil.copy2(os.path.join(dirpath, name), os.path.join(target_dir, name))


def format_mismatch_hint(text):
    """Incremental dump refused because of a format version: the directory was dumped by
    another platform (1cv8 and ibcmd wording differ)."""
    if re.search(r"верси\S* формат\S* .{0,40}(отличается|не совпадают)", text or ""):
        print("[подсказка] Каталог выгружен в другой версии формата. -Mode Full перевыгрузит "
              "конфигурацию")
        print("  целиком в формате текущей платформы — изменятся все файлы каталога.")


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
        description="Dump 1C configuration to XML files",
        allow_abbrev=False,
    )
    parser.add_argument("-V8Path", default="", help="Path to 1cv8.exe or its bin directory")
    parser.add_argument("-InfoBasePath", default="", help="Path to file infobase")
    parser.add_argument("-InfoBaseServer", default="", help="1C server (for server infobase)")
    parser.add_argument("-InfoBaseRef", default="", help="Infobase name on server")
    parser.add_argument("-UserName", default="", help="1C user name")
    parser.add_argument("-Password", default="", help="1C user password")
    parser.add_argument("-ConfigDir", required=True, help="Directory for configuration dump")
    parser.add_argument(
        "-Mode",
        default="",
        choices=["", "Full", "Changes", "Partial", "UpdateInfo"],
        help="Dump mode (default: Changes; a listed object set is always Partial)",
    )
    parser.add_argument("-Objects", default="", help="Comma-separated metadata object names (for Partial mode)")
    parser.add_argument("-ObjectsFile", default="",
                        help="File with object names, one per line (# comments allowed)")
    parser.add_argument("-Extension", default="", help="Extension name to dump")
    parser.add_argument("-AllExtensions", action="store_true", help="Dump all extensions")
    parser.add_argument(
        "-Format",
        default="Hierarchical",
        choices=["Hierarchical", "Plain"],
        help="Dump format (default: Hierarchical)",
    )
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
    args.ObjectsFile = resolve_work_path(args.ObjectsFile)
    db_record = find_project_db(args.InfoBasePath, args.InfoBaseServer, args.InfoBaseRef)

    # --- Resolve V8Path ---
    v8path = resolve_v8path(args.V8Path, db_record)
    engine = "ibcmd" if os.path.basename(v8path).lower().startswith("ibcmd") else "1cv8"
    extra_args = platform_args.resolve_extra_args(
        engine, args.AdditionalV8Arguments, args.AdditionalIbcmdArguments)
    reject_batch_commands(extra_args, engine)
    repo = repository_settings(args, db_record, args.Extension)

    # --- Validate connection ---
    if engine == "ibcmd":
        if not args.InfoBasePath:
            print("Error: ibcmd supports file infobases only (use -InfoBasePath)", file=sys.stderr)
            sys.exit(1)
    elif not args.InfoBasePath and (not args.InfoBaseServer or not args.InfoBaseRef):
        print("Error: specify -InfoBasePath or -InfoBaseServer + -InfoBaseRef", file=sys.stderr)
        sys.exit(1)

    # --- Object list and mode ---
    # The object list comes as a string or a file: the file lets another skill hand over what
    # it already printed (for example /db-repo update with the objects it received).
    if args.ObjectsFile:
        if not os.path.isfile(args.ObjectsFile):
            print(f"Error: -ObjectsFile not found: {args.ObjectsFile}", file=sys.stderr)
            sys.exit(1)
        with open(args.ObjectsFile, encoding="utf-8-sig", errors="replace") as f:
            from_file = [ln.strip() for ln in f if ln.strip() and not ln.strip().startswith("#")]
        args.Objects = ",".join([o.strip() for o in args.Objects.split(",") if o.strip()] + from_file)
    # A listed object set is a partial operation: otherwise the list would be silently ignored
    # and the Changes default would dump "changed since the last dump" instead of what was asked.
    if args.Objects:
        if args.Mode == "UpdateInfo":
            print("Error: -Mode UpdateInfo does not take an object list - it only refreshes "
                  "ConfigDumpInfo.xml", file=sys.stderr)
            sys.exit(1)
        if args.Mode in ("Full", "Changes"):
            print(f"[note] objects are listed - only they are dumped; -Mode {args.Mode} not applied")
        args.Mode = "Partial"
    if not args.Mode:
        args.Mode = "Changes"
    if args.Mode == "Partial" and not args.Objects:
        print("Error: -Objects or -ObjectsFile required for Partial mode", file=sys.stderr)
        sys.exit(1)

    # --- Changes: the increment is kept from the previous dump's versions file ---
    # Without ConfigDumpInfo.xml the platform refuses the increment. An empty directory (or one
    # with only .git, README and the like) is a first dump, which is full. A dump whose versions
    # file is missing is left alone: a full dump would overwrite everything, and that is the
    # user's decision. With -AllExtensions the versions files live in the extension subdirectories.
    if args.Mode == "Changes":
        if args.AllExtensions:
            first_dump = not platform_args.output_dir_non_empty(args.ConfigDir)
        else:
            first_dump = (not os.path.isfile(os.path.join(args.ConfigDir, "ConfigDumpInfo.xml"))
                          and not os.path.isfile(os.path.join(args.ConfigDir, "Configuration.xml")))
        if first_dump:
            print("[note] the directory has no dump yet - the first dump is full")
            args.Mode = "Full"
        elif not args.AllExtensions and \
                not os.path.isfile(os.path.join(args.ConfigDir, "ConfigDumpInfo.xml")):
            print(f"Error: no ConfigDumpInfo.xml in {args.ConfigDir} - incremental dump "
                  "(Changes) is impossible", file=sys.stderr)
            print("  -Mode Full will dump the whole configuration over the directory.", file=sys.stderr)
            sys.exit(1)

    # --- Create output dir if needed ---
    if not os.path.exists(args.ConfigDir):
        os.makedirs(args.ConfigDir, exist_ok=True)
        print(f"Created output directory: {args.ConfigDir}")

    # --- ibcmd branch (file infobase only; hierarchical Full/Changes) ---
    if engine == "ibcmd":
        if args.Format == "Plain":
            print("Error: ibcmd config export supports hierarchical format only (use -Format Hierarchical or 1cv8)", file=sys.stderr)
            sys.exit(1)
        # A full export into a non-empty directory is refused by ibcmd ("directory is not
        # empty") while Designer writes over it. To make both engines behave alike, such an
        # export goes to a temporary directory and is copied over ConfigDir.
        if args.AllExtensions and args.Mode == "Changes":
            print("[note] ibcmd exports all extensions only fully")
        overlay = (args.Mode != "Partial") and (args.AllExtensions or args.Mode == "Full") \
            and platform_args.output_dir_non_empty(args.ConfigDir)
        temp_dir = tempfile.mkdtemp(prefix="db_dump_xml_")
        atexit.register(shutil.rmtree, temp_dir, ignore_errors=True)
        out_dir = os.path.join(temp_dir, "export") if overlay else args.ConfigDir
        data_dir = os.path.join(temp_dir, "data")
        os.makedirs(data_dir, exist_ok=True)
        if args.Mode == "UpdateInfo":
            print("Error: ibcmd config export does not support Mode UpdateInfo; use 1cv8", file=sys.stderr)
            sys.exit(1)
        elif args.AllExtensions:
            arguments = ["infobase", "config", "export", "all-extensions", out_dir,
                         f"--db-path={args.InfoBasePath}"]
        elif args.Mode == "Partial":
            obj_list = [o.strip() for o in args.Objects.split(",") if o.strip()]
            arguments = ["infobase", "config", "export", "objects"] + obj_list
            arguments += [f"--out={out_dir}", f"--db-path={args.InfoBasePath}"]
            if args.Extension:
                arguments.append(f"--extension={args.Extension}")
        else:
            arguments = ["infobase", "config", "export", f"--db-path={args.InfoBasePath}"]
            if args.Extension:
                arguments.append(f"--extension={args.Extension}")
            # Increment is --sync; without --force: ibcmd honestly refuses on a format mismatch.
            if args.Mode == "Changes":
                arguments.append("--sync")
            arguments.append(out_dir)
        if args.UserName:
            arguments.append(f"--user={args.UserName}")
        if args.Password:
            arguments.append(f"--password={args.Password}")
        arguments.append(f"--data={data_dir}")
        arguments = arguments + extra_args
        print("Running: ibcmd " + platform_args.protect_secrets(
            ' '.join(platform_args.format_args_for_display(arguments, engine)),
            [args.Password, args.UserName]))
        result = run_ibcmd([v8path] + arguments, bool(args.UserName))
        exit_code = result.returncode
        out_missing = exit_code == 0 and not platform_args.output_dir_non_empty(out_dir)
        if out_missing:
            exit_code = 1
        copy_error = None
        if exit_code == 0 and overlay:
            try:
                copy_tree_over(out_dir, args.ConfigDir)
            except Exception as exc:  # noqa: BLE001 - any copy failure is a failed dump
                copy_error = str(exc)
                exit_code = 1
        if exit_code == 0:
            print(f"Configuration exported successfully to: {args.ConfigDir}")
        elif copy_error:
            print(f"Error: export succeeded, but copying it over {args.ConfigDir} failed: "
                  f"{copy_error}", file=sys.stderr)
            print("  The directory may be partially updated - repeat the dump.", file=sys.stderr)
        elif out_missing:
            print(f"Error: exit code 0 but no files under {args.ConfigDir} \u2014 configuration was not exported", file=sys.stderr)
        else:
            print(f"Error exporting configuration (code: {exit_code})", file=sys.stderr)
        if result.stdout:
            print(result.stdout)
        if result.stderr:
            print(result.stderr, file=sys.stderr)
        if exit_code != 0:
            format_mismatch_hint((result.stdout or "") + "\n" + (result.stderr or ""))
        sys.exit(exit_code)

    # --- Temp dir ---
    temp_dir = os.path.join(tempfile.gettempdir(), f"db_dump_xml_{random.randint(0, 999999)}")
    os.makedirs(temp_dir, exist_ok=True)

    try:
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
        # A base under a repository accepts no Designer operation without these, and for a base
        # outside a repository they are harmless.
        arguments += repository_args(repo)

        arguments += ["/DumpConfigToFiles", args.ConfigDir]
        arguments += ["-Format", args.Format]

        if args.Mode == "Full":
            print("Executing full configuration dump...")
        elif args.Mode == "Changes":
            print("Executing incremental configuration dump...")
            # Without -force: with it a format mismatch silently dumps everything again.
            arguments.append("-update")
        elif args.Mode == "Partial":
            print("Executing partial configuration dump...")
            object_list = [obj.strip() for obj in args.Objects.split(",") if obj.strip()]

            list_file = os.path.join(temp_dir, "dump_list.txt")
            with open(list_file, "w", encoding="utf-8-sig") as f:
                f.write("\n".join(object_list))

            arguments += ["-listFile", list_file]
            print(f"Objects to dump: {len(object_list)}")
            for obj in object_list:
                print(f"  {obj}")
        elif args.Mode == "UpdateInfo":
            print("Updating ConfigDumpInfo.xml...")
            arguments.append("-configDumpInfoOnly")

        # --- Extensions ---
        if args.Extension:
            arguments += ["-Extension", args.Extension]
        elif args.AllExtensions:
            arguments.append("-AllExtensions")

        # --- Output ---
        out_file = os.path.join(temp_dir, "dump_log.txt")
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

        # --- Result ---
        # Postcondition: exit 0 with an empty output directory is a false success.
        out_missing = exit_code == 0 and not platform_args.output_dir_non_empty(args.ConfigDir)
        if out_missing:
            exit_code = 1
        if exit_code == 0:
            print("Dump completed successfully")
            print(f"Configuration dumped to: {args.ConfigDir}")
        elif out_missing:
            print(f"Error: exit code 0 but no files under {args.ConfigDir} \u2014 configuration was not dumped", file=sys.stderr)
        else:
            print(f"Error dumping configuration (code: {exit_code})", file=sys.stderr)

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
            format_mismatch_hint((log_content or "") + "\n" + (result.stdout or "")
                                 + "\n" + (result.stderr or ""))

        sys.exit(exit_code)

    finally:
        if os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
