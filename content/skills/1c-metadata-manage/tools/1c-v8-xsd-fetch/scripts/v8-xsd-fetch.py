#!/usr/bin/env python3
# v8-xsd-fetch v1.2 — Download 1C platform XSD schemas (dump format) into .v8-xsd
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
#
# Python port of v8-xsd-fetch.ps1 v1.2 (upstream 4a8f523). No PowerShell host is
# needed: the GitHub calls use the standard library. Behaviour kept from the .ps1:
#   * -Versions is validated before any network access, -Ref is resolved to a
#     commit SHA through the commits API, and the tree is listed by that commit;
#     a truncated tree listing is refused;
#   * the schema directory is -OutPath, else .dev.env V8_XSD_PATH (a relative
#     path is resolved from the .dev.env directory), else .v8-project.json
#     xsdPath, else .v8-xsd next to .dev.env / .v8-project.json, else the cwd;
#   * files already present are kept without -Force; the ref/commit/time per
#     version goes to source.json, and a .gitignore of `*` keeps the schemas out
#     of Git; README.md is copied from ../templates/README.md.
# Local hardening: every downloaded file is written atomically (a network or
# write failure never leaves a truncated .xsd); repository-supplied version
# keys and file names are validated before any path use; a version directory
# and the service files (source.json / .gitignore / README.md) are confined to
# the real path of the schema root, so an existing symlink cannot redirect a
# write outside it.

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_COMMON_DIR = os.path.join(SCRIPT_DIR, "..", "..", "_common")
if _COMMON_DIR not in sys.path:
    sys.path.insert(0, _COMMON_DIR)
try:
    import dev_env as _dev_env
except Exception:  # noqa: BLE001 - an installed tree may predate the helper
    _dev_env = None

REPO = "yellow-hammer/namespace-forest"
REPO_URL = "https://github.com/" + REPO
USER_AGENT = "v8-xsd-fetch"
TIMEOUT_SECONDS = 30
VERSION_RE = re.compile(r"^\d+\.\d+$")
TREE_PATH_RE = re.compile(r"^schemas/designer/(\d+\.\d+)/([^/]+\.xsd)$")
GITIGNORE_TEXT = ("# XSD-схемы платформы 1С (собственность ООО «1С-Софт») "
                  "в Git не добавляются\n*\n")


def fail(msg):
    print("Error: %s" % msg, file=sys.stderr)
    sys.exit(1)


def version_key(version):
    return tuple(int(part) for part in version.split("."))


# --- GitHub access ---------------------------------------------------------------

def http_get(url, accept=None):
    """Return the response body as bytes; the tests substitute this function."""
    headers = {"User-Agent": USER_AGENT}
    if accept:
        headers["Accept"] = accept
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        return response.read()


def http_download(url):
    """Return a raw file as bytes; the tests substitute this function."""
    return http_get(url)


def fetch_commit_and_tree(ref, target):
    """Resolve ref to a commit SHA and list that commit's blobs by format version."""
    try:
        commit = http_get(
            "https://api.github.com/repos/%s/commits/%s"
            % (REPO, urllib.parse.quote(ref, safe="")),
            "application/vnd.github.sha").decode("utf-8").strip()
    except Exception as exc:  # noqa: BLE001 - the message is the report
        fail("не удалось получить состав %s@%s: %s\nСкачайте вручную каталоги "
             "schemas/designer/<версия> из %s в '%s'" % (REPO, ref, exc, REPO_URL, target))
    if not re.match(r"^[0-9a-f]{40}$", commit):
        fail("ответ commits API — не SHA коммита: '%s'\nСкачайте вручную каталоги "
             "schemas/designer/<версия> из %s в '%s'" % (commit, REPO_URL, target))
    try:
        raw_tree = http_get(
            "https://api.github.com/repos/%s/git/trees/%s?recursive=1" % (REPO, commit),
            "application/vnd.github+json").decode("utf-8")
        tree = json.loads(raw_tree)
    except Exception as exc:  # noqa: BLE001
        fail("не удалось получить состав %s@%s: %s\nСкачайте вручную каталоги "
             "schemas/designer/<версия> из %s в '%s'" % (REPO, ref, exc, REPO_URL, target))
    if isinstance(tree, dict) and tree.get("truncated"):
        fail("состав %s@%s (%s) отдан не полностью (truncated)\nСкачайте вручную "
             "каталоги schemas/designer/<версия> из %s в '%s'"
             % (REPO, ref, commit, REPO_URL, target))

    by_version = {}
    for node in (tree.get("tree") if isinstance(tree, dict) else None) or []:
        if not isinstance(node, dict) or node.get("type") != "blob":
            continue
        match = TREE_PATH_RE.match(str(node.get("path") or ""))
        if not match:
            continue
        version, name = match.group(1), match.group(2)
        by_version.setdefault(version, []).append({"path": node["path"], "name": name})
    return commit, by_version


# --- Schema directory ------------------------------------------------------------

def find_v8_project(start_dir):
    directory = os.path.abspath(start_dir)
    for _ in range(20):
        candidate = os.path.join(directory, ".v8-project.json")
        if os.path.isfile(candidate):
            return candidate
        parent = os.path.dirname(directory)
        if parent == directory:
            break
        directory = parent
    return None


def resolve_target(out_path):
    """-OutPath, else V8_XSD_PATH, else .v8-project.json xsdPath, else .v8-xsd."""
    cwd = os.path.abspath(os.getcwd())
    project = find_v8_project(cwd)
    env_dir = None
    env_value = ""
    if _dev_env is not None:
        env_file = _dev_env.find_dev_env_file()
        if env_file:
            env_dir = os.path.dirname(os.path.abspath(env_file))
            env_value = _dev_env.get_value("V8_XSD_PATH").strip()

    project_xsd = None
    project_dir = None
    if project:
        project_dir = os.path.dirname(project)
        try:
            with open(project, "r", encoding="utf-8-sig") as handle:
                config = json.load(handle)
        except Exception:  # noqa: BLE001 - a malformed registry is "not configured"
            config = None
        if isinstance(config, dict) and config.get("xsdPath"):
            relative = str(config["xsdPath"])
            project_xsd = (relative if os.path.isabs(relative)
                           else os.path.join(project_dir, relative))

    if out_path:
        target = out_path if os.path.isabs(out_path) else os.path.join(cwd, out_path)
    elif env_value:
        target = (env_value if os.path.isabs(env_value)
                  else os.path.join(env_dir, env_value))
    elif project_xsd:
        target = project_xsd
    elif env_dir:
        target = os.path.join(env_dir, ".v8-xsd")
    elif project_dir:
        target = os.path.join(project_dir, ".v8-xsd")
    else:
        target = os.path.join(cwd, ".v8-xsd")
    return os.path.abspath(target)


def parse_versions(raw):
    wanted = []
    if not raw:
        return wanted
    for value in re.split(r"[,;\s]+", raw):
        if not value:
            continue
        if not VERSION_RE.match(value):
            fail("неверная версия формата '%s' (ожидается вида 2.20)" % value)
        if value not in wanted:
            wanted.append(value)
    return wanted


# --- Downloads ------------------------------------------------------------------

def check_entry_name(name, path):
    """A repository-supplied file name must stay a plain .xsd name."""
    if (not isinstance(name, str) or not name or name in (".", "..")
            or "/" in name or "\\" in name or os.path.basename(name) != name):
        fail("недопустимое имя файла в составе репозитория: %r (%s)" % (name, path))


def real_within(root, path):
    """True when the real path of *path* is the root or lies below it."""
    root_real = os.path.normcase(os.path.realpath(root))
    path_real = os.path.normcase(os.path.realpath(path))
    try:
        return os.path.commonpath([root_real, path_real]) == root_real
    except ValueError:
        return False


def validate_repo_entries(by_version):
    """Untrusted tree keys/names: strict format before any path use or write."""
    for version in by_version:
        if not isinstance(version, str) or not VERSION_RE.match(version):
            fail("недопустимая версия формата в составе репозитория: %r" % (version,))
        for entry in by_version[version]:
            check_entry_name(entry.get("name"), entry.get("path"))


def version_directory(root_real, version):
    """Real directory of one format version, confined to the schema root."""
    if not VERSION_RE.match(version):
        fail("недопустимая версия формата: %r" % (version,))
    candidate = os.path.join(root_real, version)
    if os.path.lexists(candidate):
        resolved = os.path.realpath(candidate)
        if not os.path.isdir(resolved):
            fail("каталог версии %s — не каталог или неразрешимая ссылка: %s"
                 % (version, candidate))
        if not real_within(root_real, resolved):
            fail("каталог версии %s ведёт за пределы каталога схем: %s → %s"
                 % (version, candidate, resolved))
        return resolved
    return candidate


def prepare_service_file(root_real, name):
    """source.json / .gitignore / README.md must not be written through a symlink."""
    path = os.path.join(root_real, name)
    if os.path.islink(path):
        fail("файл %s — символическая ссылка; запись за пределы каталога схем запрещена"
             % path)
    if os.path.lexists(path) and not os.path.isfile(path):
        fail("путь %s занят не файлом" % path)
    return path


def safe_destination(version_dir, name, path):
    """Confine a repository-supplied file name to its (already real) version directory."""
    check_entry_name(name, path)
    destination = os.path.join(version_dir, name)
    if os.path.dirname(destination) != version_dir:
        fail("файл %s выходит за каталог версии %s" % (path, version_dir))
    return destination


def write_atomic(destination, data):
    directory = os.path.dirname(destination)
    handle, temporary = tempfile.mkstemp(prefix=".v8-xsd-", dir=directory)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        os.replace(temporary, destination)
    except BaseException:
        try:
            os.remove(temporary)
        except OSError:
            pass
        raise


def read_source_versions(path):
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except Exception:  # noqa: BLE001 - our own file; a broken one is rewritten
        return {}
    versions = data.get("versions") if isinstance(data, dict) else None
    result = {}
    if isinstance(versions, dict):
        for name, entry in versions.items():
            if not isinstance(entry, dict):
                continue
            result[str(name)] = {
                "ref": str(entry.get("ref") or ""),
                "commit": str(entry.get("commit") or ""),
                "fetched": str(entry.get("fetched") or ""),
            }
    return result


def json_string(value):
    return json.dumps(str(value), ensure_ascii=False)


def write_source_json(path, source_versions, local_versions):
    lines = []
    for version in local_versions:
        entry = source_versions.get(version) or {"ref": "", "commit": "", "fetched": ""}
        lines.append('    %s: { "ref": %s, "commit": %s, "fetched": %s }'
                     % (json_string(version), json_string(entry["ref"]),
                        json_string(entry["commit"]), json_string(entry["fetched"])))
    block = "{\n" + ",\n".join(lines) + "\n  }" if lines else "{}"
    text = '{\n  "repository": %s,\n  "versions": %s\n}\n' % (
        json_string(REPO_URL), block)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)


def local_version_dirs(target):
    try:
        names = os.listdir(target)
    except OSError:
        return []
    return sorted((name for name in names
                   if VERSION_RE.match(name) and os.path.isdir(os.path.join(target, name))),
                  key=version_key)


# --- Entry point ----------------------------------------------------------------

def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        description="Download 1C platform XSD schemas (dump format) into .v8-xsd",
        allow_abbrev=False)
    parser.add_argument("-Versions", default="")
    parser.add_argument("-OutPath", default="")
    parser.add_argument("-Ref", default="main")
    parser.add_argument("-Force", action="store_true")
    parser.add_argument("-List", action="store_true")
    args = parser.parse_args(argv)

    # Версии проверяются до сети
    wanted = parse_versions(args.Versions)

    target = resolve_target(args.OutPath)
    if os.path.isfile(target):
        fail("каталог схем '%s' — это файл" % target)

    commit, by_version = fetch_commit_and_tree(args.Ref, target)
    validate_repo_entries(by_version)
    available = sorted(by_version, key=version_key)
    if not available:
        fail("в %s@%s нет каталогов schemas/designer/<версия>" % (REPO, args.Ref))

    if args.List:
        print("Версии формата в %s@%s:" % (REPO, args.Ref))
        for version in available:
            mark = ("  (есть локально)"
                    if os.path.isdir(os.path.join(target, version)) else "")
            print("  %s — %d схем%s" % (version, len(by_version[version]), mark))
        print("Каталог схем: %s" % target)
        return 0

    if not wanted:
        wanted = available
    missing = [version for version in wanted if version not in by_version]
    if missing:
        fail("версии %s нет в %s@%s (есть: %s)"
             % (", ".join(missing), REPO, args.Ref, ", ".join(available)))

    os.makedirs(target, exist_ok=True)
    # The target itself is the user's choice; everything below it is confined to its
    # real path, so an existing symlinked version directory cannot redirect a write.
    root_real = os.path.realpath(target)
    if not os.path.isdir(root_real):
        fail("каталог схем '%s' не является каталогом" % target)
    # All preflight before the first write: version directories, then the service files.
    version_dirs = {version: version_directory(root_real, version) for version in wanted}
    gitignore_path = prepare_service_file(root_real, ".gitignore")
    readme_path = prepare_service_file(root_real, "README.md")
    source_path = prepare_service_file(root_real, "source.json")

    # Схемы — собственность 1С-Софт, в Git им не место: .gitignore со звёздочкой
    # прячет весь каталог (вместе с собой) в любом репозитории.
    if not os.path.lexists(gitignore_path):
        with open(gitignore_path, "w", encoding="utf-8", newline="") as handle:
            handle.write(GITIGNORE_TEXT)
    fetched = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    source_versions = read_source_versions(source_path)

    total_new = 0
    for version in sorted(wanted, key=version_key):
        version_dir = version_dirs[version]
        os.makedirs(version_dir, exist_ok=True)
        if not os.path.isdir(version_dir) or not real_within(root_real, version_dir):
            fail("каталог версии %s ведёт за пределы каталога схем: %s"
                 % (version, version_dir))
        got = kept = 0
        for entry in by_version[version]:
            destination = safe_destination(version_dir, entry["name"], entry["path"])
            if os.path.isfile(destination) and not args.Force:
                kept += 1
                continue
            # Файлы берём по коммиту, а не по ветке: весь набор — из одного состояния
            url = "https://raw.githubusercontent.com/%s/%s/%s" % (REPO, commit, entry["path"])
            try:
                data = http_download(url)
            except Exception as exc:  # noqa: BLE001 - the message is the report
                fail("не удалось скачать %s: %s" % (entry["path"], exc))
            write_atomic(destination, data)
            got += 1
        total_new += got
        if got:
            source_versions[version] = {"ref": args.Ref, "commit": commit,
                                        "fetched": fetched}
        line = "  %s: скачано %d" % (version, got)
        if kept:
            line += ", уже было %d" % kept
        print(line)

    template = os.path.join(SCRIPT_DIR, "..", "templates", "README.md")
    if not os.path.lexists(readme_path) and os.path.isfile(template):
        shutil.copyfile(template, readme_path)
    write_source_json(source_path, source_versions, local_version_dirs(root_real))

    print("Схемы: %s (скачано файлов: %d)" % (target, total_new))
    return 0


if __name__ == "__main__":
    sys.exit(main())
