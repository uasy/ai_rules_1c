#!/usr/bin/env python3
# cfe-transfer — read-only project settings.
# Canonical source of development prefixes: `.v8-project.json`, found from the
# working directory first and then from the configuration directory (the PS
# Get-TransferSettings order). The database record whose `configSrc` contains
# the configuration wins over the project level; that is the same matching rule
# as the canonical script. `cfeTransfer` sections (insertComment, deletion,
# createRegions, regions, addDevPrefix) are read into the canonical own/vendor
# shape and validated. This module never writes JSON and never invents a
# user-facing flag. The support guard keeps its own `.dev.env` precedence and
# never falls back to `editingAllowedCheck`.
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.

import json
import os


class SettingsError(Exception):
    pass


REGION_DEFAULTS = {
    "formEvents": ("ОбработчикиСобытийФормы",),
    "headerItemEvents": ("ОбработчикиСобытийЭлементовШапкиФормы",),
    "tableItemEvents": ("ОбработчикиСобытийЭлементовТаблицыФормы{table}",),
    "commands": ("ОбработчикиКомандФормы",),
    "notifications": ("ОбработчикиОповещений", "СлужебныеПроцедурыИФункции"),
    "objectEvents": ("ОбработчикиСобытий",),
    "api": ("ПрограммныйИнтерфейс",),
    "service": ("СлужебныеПроцедурыИФункции",),
}


def find_v8_project(start_dir):
    """Nearest `.v8-project.json` walking up at most 20 levels (read-only)."""
    directory = os.path.abspath(start_dir) if start_dir else None
    for _ in range(20):
        if not directory:
            break
        candidate = os.path.join(directory, ".v8-project.json")
        if os.path.isfile(candidate):
            return candidate
        parent = os.path.dirname(directory)
        if not parent or parent == directory:
            break
        directory = parent
    return None


def _norm_path(path):
    return os.path.normpath(os.path.abspath(path)).rstrip("\\/")


def _contains(cfg_dir, source_dir):
    cfg = _norm_path(cfg_dir).lower()
    source = _norm_path(source_dir).lower()
    if cfg == source:
        return True
    for separator in (os.sep, "/", "\\"):
        if cfg.startswith(source + separator):
            return True
    return False


def _dev_prefixes(value):
    if value is None:
        return ()
    values = value if isinstance(value, list) else [value]
    return tuple(str(item) for item in values if item)


def _section(value):
    """ConvertTo-Plain already gives dicts; tolerate a non-dict section."""
    return value if isinstance(value, dict) else {}


def _kind_settings(project, database, kind):
    base = {
        "InsertComment": None,
        "Deletion": "comment",
        "CreateRegions": kind == "own",
        "Regions": {name: tuple(defaults)
                    for name, defaults in REGION_DEFAULTS.items()},
        "AddDevObjects": True,
        "AddDevMethods": False,
    }
    root = _section(project.get("cfeTransfer"))
    if database is not None and "cfeTransfer" in database:
        root = _section(database.get("cfeTransfer"))
    sections = [root, _section(root.get(kind))]
    for source in sections:
        if not source:
            continue
        if "insertComment" in source:
            base["InsertComment"] = source["insertComment"]
        if "deletion" in source:
            base["Deletion"] = str(source["deletion"]).lower()
        if "createRegions" in source:
            base["CreateRegions"] = bool(source["createRegions"])
        regions = source.get("regions")
        if isinstance(regions, dict):
            for key, value in regions.items():
                values = value if isinstance(value, list) else [value]
                base["Regions"][key] = tuple(str(item) for item in values)
        add_dev = source.get("addDevPrefix")
        if isinstance(add_dev, dict):
            if "objects" in add_dev:
                base["AddDevObjects"] = bool(add_dev["objects"])
            if "methods" in add_dev:
                base["AddDevMethods"] = bool(add_dev["methods"])
    if base["Deletion"] not in ("comment", "remove"):
        raise SettingsError("cfeTransfer.deletion: expected comment or remove, "
                            "got %r" % base["Deletion"])
    return base


def read_transfer_settings(cfg_dir, start_dir=None, journal=None):
    """Read-only transfer settings for the configuration directory.

    Returns ``{DevPrefix, Path, Database, vendor, own}``. A `.v8-project.json`
    that exists but cannot be read or parsed is a hard error: it is never
    replaced with an empty or guessed configuration.
    """
    project = find_v8_project(start_dir or os.getcwd())
    if not project:
        project = find_v8_project(os.path.abspath(cfg_dir))
    if not project:
        return {"DevPrefix": (), "Path": None, "Database": None,
                "vendor": _kind_settings({}, None, "vendor"),
                "own": _kind_settings({}, None, "own")}
    try:
        if journal is not None:
            raw = journal.read_bytes(project)
            if raw is None:
                raise SettingsError("cannot read %s: missing file" % project)
            data = json.loads(raw.decode("utf-8-sig"))
        else:
            with open(project, "r", encoding="utf-8-sig") as handle:
                data = json.load(handle)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise SettingsError("cannot read %s: %s" % (project, exc))
    if not isinstance(data, dict):
        raise SettingsError("cannot read %s: expected a JSON object" % project)
    project_dir = os.path.dirname(project)
    database = None
    for entry in data.get("databases") or ():
        if not isinstance(entry, dict):
            continue
        source = entry.get("configSrc")
        if not source:
            continue
        if _contains(cfg_dir, os.path.join(project_dir, str(source))):
            database = entry
            break
    if database is not None and "devPrefix" in database:
        value = database.get("devPrefix")
    else:
        value = data.get("devPrefix")
    return {
        "DevPrefix": _dev_prefixes(value),
        "Path": project,
        "Database": database,
        "vendor": _kind_settings(data, database, "vendor"),
        "own": _kind_settings(data, database, "own"),
    }


def guard_mode(start_dir=None):
    """`.dev.env` SUPPORT_GUARD precedence, default deny; never a JSON fallback."""
    try:
        shared = os.path.normpath(os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "..", "..", "_common"))
        import sys
        if shared not in sys.path:
            sys.path.insert(0, shared)
        import dev_env
        mode = dev_env.get_support_guard_mode(start_dir)
    except Exception:  # noqa: BLE001 - the guard falls back to its deny default
        return "deny"
    return mode or "deny"
