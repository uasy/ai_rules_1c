#!/usr/bin/env python3
# cfe-transfer — BSL conversion catalog for form modules.
# Canonical port of Initialize-BslCatalog and Get-BslConversion: every extension
# module gets a context (own methods, form attributes, form item names, object
# data attributes, module variables), common modules resolve qualified owners,
# global exported methods resolve cross-module targets, and string callback APIs
# (NotifyDescription / AttachIdleHandler / SetAction / FormAttributeToValue) are
# converted from the same maps. Issues are returned, never silently dropped.
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.

import hashlib
import os
import re
import stat

from lxml import etree

import _cfe_transfer_form_diff as form_diff
from _cfe_transfer_bsl import (find_decl_after, get_interceptors, is_export,
                               lexical_spans, local_names, module_layout,
                               proc_names, read_bsl_module, remove_prefix)


class ContextError(Exception):
    """A catalog source could not be read; the caller must abort, not guess."""


class SourceJournal:
    """Every read is captured once; a second read of the same bytes is asserted.

    Parsing happens from the captured bytes, never from a second open, so a
    change between the digest and the parse is refused instead of trusted.
    """

    def __init__(self):
        self.hashes = {}

    def read_bytes(self, path):
        key = os.path.abspath(path)
        try:
            fd = os.open(key, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except FileNotFoundError:
            if key in self.hashes and self.hashes[key] is not None:
                raise ContextError("source disappeared while planning: %s" % key)
            self.hashes[key] = None
            return None
        except OSError as exc:
            raise ContextError("cannot read %s: %s" % (key, exc))
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise ContextError("not a regular source file: %s" % key)
            with os.fdopen(fd, "rb") as handle:
                fd = None
                data = handle.read()
        finally:
            if fd is not None:
                os.close(fd)
        digest = hashlib.sha256(data).hexdigest()
        if key in self.hashes and self.hashes[key] != digest:
            raise ContextError("source changed while planning: %s" % key)
        self.hashes[key] = digest
        return data

    def record(self, path):
        self.read_bytes(path)

    def snapshot(self):
        return dict(self.hashes)


def source_hash(path, root=None):
    """Current sha256 of a source; refuses symlinks and non-regular files.

    Only the final component is opened with O_NOFOLLOW: a parent replaced by a
    symlink between the check and the open is a documented residual race.
    """
    target = path
    if root is not None:
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
        if rel.startswith(".."):
            raise ContextError("source is outside its captured root: %s" % path)
        target = _safe_path(root, *rel.split(os.sep))
    try:
        fd = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ContextError("cannot read %s: %s" % (path, exc))
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ContextError("not a regular source file: %s" % path)
        with os.fdopen(fd, "rb") as handle:
            fd = None
            return hashlib.sha256(handle.read()).hexdigest()
    finally:
        if fd is not None:
            os.close(fd)


XML_PARSER = None


def _xml_parser():
    global XML_PARSER
    if XML_PARSER is None:
        XML_PARSER = etree.XMLParser(resolve_entities=False, no_network=True,
                                     load_dtd=False, remove_blank_text=False,
                                     strip_cdata=False)
    return XML_PARSER

MODULE_KINDS = (
    (re.compile(r"/Ext/Form/Module\.bsl$", re.IGNORECASE), "form"),
    (re.compile(r"^CommonModules/", re.IGNORECASE), "common"),
    (re.compile(r"/Ext/(?:ObjectModule|ManagerModule|RecordSetModule|"
                r"ValueManagerModule)\.bsl$", re.IGNORECASE), "object"),
)



DIRECT_COLLECTIONS = {
    "константы": "Constant", "constants": "Constant",
    "параметрысеанса": "SessionParameter", "sessionparameters": "SessionParameter",
    "библиотекакартинок": "CommonPicture", "picturelib": "CommonPicture",
    "документы": "Document", "documents": "Document",
    "регистрысведений": "InformationRegister", "informationregisters": "InformationRegister",
    "регистрынакопления": "AccumulationRegister", "accumulationregisters": "AccumulationRegister",
    "планысчетов": "ChartOfAccounts", "chartsofaccounts": "ChartOfAccounts",
    "планывидоврасчета": "ChartOfCalculationTypes",
    "планывидоврасчёта": "ChartOfCalculationTypes",
    "chartsofcalculationtypes": "ChartOfCalculationTypes",
    "регистрыбухгалтерии": "AccountingRegister", "accountingregisters": "AccountingRegister",
    "регистрырасчета": "CalculationRegister", "регистрырасчёта": "CalculationRegister",
    "calculationregisters": "CalculationRegister",
    "планыобмена": "ExchangePlan", "exchangeplans": "ExchangePlan",
    "бизнеспроцессы": "BusinessProcess", "businessprocesses": "BusinessProcess",
    "задачи": "Task", "tasks": "Task",
    "планывидовхарактеристик": "ChartOfCharacteristicTypes",
    "chartsofcharacteristictypes": "ChartOfCharacteristicTypes",
    "журналыдокументов": "DocumentJournal", "documentjournals": "DocumentJournal",
    "последовательности": "Sequence", "sequences": "Sequence",
    "внешниеисточникиданных": "ExternalDataSource",
    "externaldatasources": "ExternalDataSource",
}
PREDEFINED_KINDS = {"Catalog", "ChartOfCharacteristicTypes",
                    "ChartOfAccounts", "ChartOfCalculationTypes"}
KNOWN_KINDS = set(DIRECT_COLLECTIONS.values()) | {
    "Catalog", "Enum", "CommonForm", "CommonTemplate", "CommonModule",
    "FunctionalOption", "Document", "Constant", "SessionParameter",
    "CommonPicture", "InformationRegister", "AccumulationRegister",
    "ChartOfAccounts", "ChartOfCalculationTypes", "AccountingRegister",
    "CalculationRegister", "ExchangePlan", "BusinessProcess", "Task",
    "ChartOfCharacteristicTypes", "DocumentJournal", "Sequence",
    "ExternalDataSource",
}
KIND_ALIASES = {
    "Справочник": "Catalog", "Справочники": "Catalog", "Catalogs": "Catalog",
    "Перечисление": "Enum", "Перечисления": "Enum", "Enums": "Enum",
    "ПланВидовХарактеристик": "ChartOfCharacteristicTypes",
    "ПланСчетов": "ChartOfAccounts",
    "ПланВидовРасчёта": "ChartOfCalculationTypes",
    "ПланВидовРасчета": "ChartOfCalculationTypes",
    "Документ": "Document", "Документы": "Document", "Documents": "Document",
    "Отчет": "Report", "Отчёт": "Report", "Отчеты": "Report",
    "Обработка": "DataProcessor", "Обработки": "DataProcessor",
    "РегистрБухгалтерии": "AccountingRegister",
    "РегистрыБухгалтерии": "AccountingRegister",
    "РегистрРасчёта": "CalculationRegister",
    "РегистрРасчета": "CalculationRegister",
    "ПланОбмена": "ExchangePlan", "ПланыОбмена": "ExchangePlan",
    "БизнесПроцесс": "BusinessProcess",
    "БизнесПроцессы": "BusinessProcess",
    "Задача": "Task", "Задачи": "Task",
    "Константа": "Constant", "Константы": "Constant",
    "ПараметрСеанса": "SessionParameter",
    "ПараметрыСеанса": "SessionParameter",
    "РегистрСведений": "InformationRegister",
    "РегистрыСведений": "InformationRegister",
    "РегистрНакопления": "AccumulationRegister",
    "РегистрыНакопления": "AccumulationRegister",
    "ОбщаяФорма": "CommonForm", "ОбщиеФормы": "CommonForm",
    "ОбщийМакет": "CommonTemplate", "ОбщиеМакеты": "CommonTemplate",
    "ОбщаяКоманда": "CommonCommand", "ОбщиеКоманды": "CommonCommand",
}


def _cfg_pools(cfg_dir):
    pools = {}
    for obj in read_config_objects(cfg_dir):
        if obj["Type"] != "Language":
            pools.setdefault(obj["Type"], []).append(obj["Name"])
    return pools


def _descriptor_children_for(cfg_dir, kind, name, journal=None):
    path = _safe_path(cfg_dir, md_directory(kind), name + ".xml")
    state, root, error = read_xml_state(path, journal)
    if state == "unreadable":
        raise ContextError("descriptor %s/%s.xml cannot be read: %s"
                           % (md_directory(kind), name, error))
    if state == "absent":
        return None
    return next((child for child in root if isinstance(child.tag, str)), None)


def _child_names(element, tag):
    if element is None:
        return []
    children = next((child for child in element if isinstance(child.tag, str)
                     and form_diff.local_name(child.tag) == "ChildObjects"), None)
    if children is None:
        return []
    result = []
    for child in children:
        if isinstance(child.tag, str) and form_diff.local_name(child.tag) == tag:
            name = _child_name(child)
            if name:
                result.append(name)
    return result


def _child_name(child):
    """Get-MdChildName: an explicit Property Name, else the element text."""
    name = _prop_name(child, "Name")
    if name:
        return name
    return (child.text or "").strip()


def _child_element(element, tag, name):
    if element is None:
        return None
    children = next((child for child in element if isinstance(child.tag, str)
                     and form_diff.local_name(child.tag) == "ChildObjects"), None)
    if children is None:
        return None
    for child in children:
        if isinstance(child.tag, str) and form_diff.local_name(child.tag) == tag \
                and _child_name(child).lower() == name.lower():
            return child
    return None


KIND_ALIASES_CI = {key.lower(): value for key, value in KIND_ALIASES.items()}


def _canonical_kind(kind):
    key = _ci_key(kind)
    alias = KIND_ALIASES_CI.get(key)
    if alias:
        return alias
    for known in KNOWN_KINDS:
        if known.lower() == key:
            return known
    return None


def get_new_structured_target(entry_name, kind, pool, cfg_dir, prefix,
                              add_dev, dev_prefixes=(), target_uuid=None,
                              provisional=None, journal=None):
    """Get-NewStructuredTarget: a free target name for a transferred object."""
    taken = set(_ci_key(name) for name in (pool or ()))
    for key, value in (provisional or {}).items():
        if key.lower().startswith(kind.lower() + ".") and \
                value.get("Kind", kind).lower() == kind.lower() and \
                key.lower() != ("%s.%s" % (kind, entry_name)).lower():
            taken.add(_ci_key(value.get("Target", "")))
    directory = _safe_path(cfg_dir, md_directory(kind))
    try:
        entries = os.listdir(directory)
    except FileNotFoundError:
        entries = []
    except OSError as exc:
        raise ContextError("cannot list %s: %s" % (directory, exc))
    for filename in entries:
        base, extension = os.path.splitext(filename)
        if extension.lower() == ".xml":
            taken.add(_ci_key(base))
            if target_uuid:
                element = _descriptor_doc(
                    cfg_dir, "%s/%s" % (md_directory(kind), filename),
                    journal=journal)
                if element is not None and \
                        (element.get("uuid") or "").lower() == \
                        str(target_uuid).lower():
                    return {"Status": "CONFLICT",
                            "Reason": "%s UUID %s exists in an unregistered "
                                      "descriptor" % (kind, target_uuid)}
    choice = form_diff.get_target_name(entry_name, prefix, taken, add_dev,
                                       dev_prefixes)
    if choice.get("Taken"):
        return {"Status": "CONFLICT",
                "Reason": "name is taken in the configuration (%s)"
                          % choice.get("Note", "")}
    return {"Target": choice["Name"], "Note": choice.get("Note", "")}


def resolve_reference(value, prefix, catalog, cfg_dir, as_type=False,
                      journal=None):
    """Resolve-MdReference for direct references and descriptor tails."""
    match = re.match(r"^((?:\w+:)?)(\w+)\.(\w+)((?:\.\w+)*)$", value or "")
    if not match:
        return {"Value": value, "Status": "", "Reason": ""}
    ns_prefix, kind, name, tail = match.groups()
    base = _canonical_kind(kind)
    if base is None:
        return {"Value": value, "Status": "", "Reason": ""}
    root_id = "%s.%s" % (base, name)
    provisional = _ci_get(catalog.get("RootProvisional"), root_id)
    binding = _ci_get(catalog.get("RootBindings"), root_id)
    if _ci_contains(catalog.get("RootOwn"), root_id) and not binding \
            and not provisional:
        return {"Value": value, "Status": "WAITING",
                "Reason": "waiting for %s" % root_id,
                "Dependency": root_id}
    pools = catalog["CfgPools"].get(base, [])
    if binding:
        hits = [binding]
    elif provisional:
        hits = [provisional["Target"]]
    else:
        hits = form_diff.find_names_in(pools, name, prefix,
                                       catalog.get("DevPrefixes", ()))
    if not hits:
        return {"Value": value, "Status": "WAITING",
                "Reason": "%s.%s: the object is not in the configuration"
                          % (base, name)}
    if len(hits) > 1 and hits[0].lower() != name.lower():
        return {"Value": value, "Status": "MANUAL",
                "Reason": "%s.%s: ambiguous target (%s)"
                          % (base, name, ", ".join(hits))}
    target = hits[0]
    if not provisional:
        descriptor = _descriptor_children_for(cfg_dir, base, target)
        if descriptor is None:
            return {"Value": value, "Status": "MANUAL",
                    "Reason": "%s.%s: missing descriptor" % (base, target)}
    if tail and tail != ".EmptyRef":
        if base in PREDEFINED_KINDS and re.match(r"^\.(\w+)$", tail):
            item = tail[1:]
            bound = _ci_get(catalog.get("PredefinedBindings"),
                            "%s.%s" % (root_id, item))
            planned = _ci_get(catalog.get("PlannedPredefined"),
                              "%s.%s" % (root_id, item))
            if bound is None and planned is not None:
                return {"Value": "%s%s.%s.%s" % (ns_prefix, kind, target,
                                                 planned),
                        "Status": "", "Reason": ""}
            if bound is None:
                pending = _ci_get(catalog.get("PredefinedWaiting"),
                                  "%s.%s" % (root_id, item))
                if pending is not None:
                    return {"Value": value, "Status": "WAITING",
                            "Reason": pending, "Dependency": root_id}
            if bound is not None:
                return {"Value": "%s%s.%s.%s" % (ns_prefix, kind, target, bound),
                        "Status": "", "Reason": ""}
            file = _safe_path(cfg_dir, md_directory(base), target, "Ext",
                              "Predefined.xml")
            state, root, error = read_xml_state(file, journal)
            if state == "unreadable":
                raise ContextError("predefined %s.%s cannot be read: %s"
                                   % (base, target, error))
            names = []
            if state == "ok":
                names = [("".join(node.itertext())).strip()
                         for node in root.iter() if isinstance(node.tag, str)
                         and form_diff.local_name(node.tag) == "Name"]
            if item.lower() not in {name.lower() for name in names}:
                return {"Value": value, "Status": "WAITING",
                        "Reason": "predefined item %s.%s.%s is not in the configuration"
                                  % (base, target, item),
                        "Dependency": root_id}
            return {"Value": "%s%s.%s%s" % (ns_prefix, kind, target, tail),
                    "Status": "", "Reason": ""}
        child = re.match(r"^\.(Form|Template|Command)\.(\w+)$", tail, re.I)
        if child:
            tag, member = child.groups()
            names = _child_names(_descriptor_children_for(cfg_dir, base, target,
                                                          journal=journal),
                                 tag)
            found = form_diff.find_name_in(names, member, prefix,
                                          catalog.get("DevPrefixes", ()))
            if not found:
                return {"Value": value, "Status": "WAITING",
                        "Reason": "%s.%s.%s is not in the configuration"
                                  % (base, target, member)}
            return {"Value": "%s%s.%s.%s.%s" % (ns_prefix, kind, target, tag,
                                               found),
                    "Status": "", "Reason": ""}
        parts = tail.lstrip(".").split(".")
        if len(parts) % 2:
            return {"Value": value, "Status": "MANUAL",
                    "Reason": "unsupported metadata path: %s" % value}
        current = _descriptor_children_for(cfg_dir, base, target,
                                           journal=journal)
        result = ""
        for index in range(0, len(parts), 2):
            tag, member = parts[index], parts[index + 1]
            names = _child_names(current, tag)
            found = form_diff.find_name_in(names, member, prefix,
                                          catalog.get("DevPrefixes", ()))
            if not found:
                return {"Value": value, "Status": "WAITING",
                        "Reason": "%s: %s.%s is not in the configuration"
                                  % (value, tag, member)}
            result += ".%s.%s" % (tag, found)
            current = _child_element(current, tag, found)
        tail = result
    return {"Value": "%s%s.%s%s" % (ns_prefix, kind, target, tail),
            "Status": "", "Reason": ""}


def module_kind(rel):
    for pattern, kind in MODULE_KINDS:
        if pattern.search(rel):
            return kind
    return "other"


def _ci_key(key):
    return str(key).lower()


def _ci_get(mapping, key, default=None):
    """PowerShell hashtable lookup: case-insensitive."""
    if not mapping:
        return default
    return mapping.get(_ci_key(key), default)


def _ci_contains(mapping, key):
    return bool(mapping) and _ci_key(key) in mapping


def safe_source_path(root, *parts):
    """Public alias used by callers that read untrusted names from XML."""
    return _safe_path(root, *parts)


def _safe_path(root, *parts):
    """Confine to root lexically before any stat; refuse unsafe path pieces."""
    root_abs = os.path.abspath(root)
    clean = []
    for part in parts:
        piece = str(part)
        if piece in ("", "."):
            continue
        if (os.path.isabs(piece) or os.path.splitdrive(piece)[0]
                or "/" in piece or "\\" in piece):
            raise ContextError("absolute or separator path piece: %r" % piece)
        if piece == ".." or piece.split(".") == ["", "", ""]:
            raise ContextError("parent traversal in path piece: %r" % piece)
        clean.append(piece)
    target = os.path.normpath(os.path.join(root_abs, *clean))
    try:
        inside = os.path.commonpath([root_abs, target]) == root_abs
    except ValueError:
        inside = False
    if not inside or target == root_abs:
        raise ContextError("path escapes the source tree: %s"
                           % "/".join(str(item) for item in parts))
    current = root_abs
    for index, piece in enumerate(clean):
        current = os.path.join(current, piece)
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            return target
        except OSError as exc:
            raise ContextError("cannot stat %s: %s" % (current, exc))
        if stat.S_ISLNK(info.st_mode):
            raise ContextError("symbolic link is not a source: %s" % current)
        if index < len(clean) - 1 and not stat.S_ISDIR(info.st_mode):
            raise ContextError("path component is not a directory: %s" % current)
    return target


def read_xml_state(path, journal=None):
    """('absent' | 'ok' | 'unreadable', root, error). Absent means FileNotFound only."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return "absent", None, "missing file"
    except OSError as exc:
        return "unreadable", None, "%s: %s" % (type(exc).__name__, exc)
    if stat.S_ISLNK(info.st_mode):
        return "unreadable", None, "symbolic link is not a source"
    if not stat.S_ISREG(info.st_mode):
        return "unreadable", None, "not a regular file"
    try:
        if journal is not None:
            data = journal.read_bytes(path)
            if data is None:
                return "absent", None, "missing file"
            root = etree.fromstring(data, _xml_parser())
        else:
            with open(path, "rb") as handle:
                root = etree.fromstring(handle.read(), _xml_parser())
    except ContextError:
        raise
    except Exception as exc:  # noqa: BLE001 - parser diagnostics only
        return "unreadable", None, "%s: %s" % (type(exc).__name__, exc)
    if root is None:
        return "unreadable", None, "unparsable XML"
    return "ok", root, ""


def _module_lines(path, journal=None, root=None):
    """Read a module once through the journal; ('ok'|'absent'|'unreadable')."""
    if journal is None:
        return read_bsl_module(path)
    if root is None:
        raise ContextError("module read root is required: %s" % path)
    rel = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
    safe = _safe_path(root, *rel.split(os.sep))
    data = journal.read_bytes(safe)
    if data is None:
        return "absent", [], "missing file"
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        return "unreadable", [], str(exc)
    return "ok", text.splitlines(), ""


def read_config_objects(directory, journal=None):
    path = _safe_path(directory, "Configuration.xml")
    state, root, error = read_xml_state(path, journal)
    if state == "unreadable":
        raise ContextError("Configuration.xml cannot be read: %s" % error)
    if state == "absent":
        return []
    configuration = next((child for child in root
                          if isinstance(child.tag, str)
                          and form_diff.local_name(child.tag) == "Configuration"),
                         None)
    if configuration is None:
        return []
    children = next((child for child in configuration
                     if isinstance(child.tag, str)
                     and form_diff.local_name(child.tag) == "ChildObjects"), None)
    result = []
    if children is not None:
        for child in children:
            if isinstance(child.tag, str):
                result.append({"Type": form_diff.local_name(child.tag),
                               "Name": (child.text or "").strip()})
    return result


def _cfg_rel_for(rel, catalog):
    """The configuration-side path of an extension file (adopted names differ)."""
    parts = rel.replace("\\", "/").split("/")
    if len(parts) >= 2:
        target = catalog.get("Globals", {}).get(parts[1].lower())
        if target:
            parts[1] = target
    return "/".join(parts)


def _descriptor_for(rel, directory):
    parts = rel.replace("\\", "/").split("/")
    if "/Forms/" in rel:
        index = parts.index("Forms")
        return "/".join(parts[:index + 2]) + ".xml"
    return "/".join(parts[:2]) + ".xml"


def _descriptor_doc(directory, rel, required=False, journal=None):
    """An explicit descriptor path (already ends with .xml)."""
    parts = rel.replace("\\", "/").split("/")
    path = _safe_path(directory, *parts)
    state, root, error = read_xml_state(path, journal)
    if state == "unreadable":
        raise ContextError("descriptor %s cannot be read: %s"
                           % ("/".join(parts), error))
    if state == "absent":
        if required:
            raise ContextError("descriptor %s is missing" % "/".join(parts))
        return None
    element = next((child for child in root if isinstance(child.tag, str)), None)
    if element is None:
        raise ContextError("descriptor %s has no metadata element"
                           % "/".join(parts))
    return element


def _descriptor_children(directory, rel, required=False, journal=None):
    parts = _descriptor_for(rel, directory).split("/")
    path = _safe_path(directory, *parts)
    state, root, error = read_xml_state(path, journal)
    if state == "unreadable":
        raise ContextError("descriptor %s cannot be read: %s"
                           % ("/".join(parts), error))
    if state == "absent":
        if required:
            raise ContextError("descriptor %s is missing" % "/".join(parts))
        return None
    element = next((child for child in root if isinstance(child.tag, str)), None)
    if element is None:
        raise ContextError("descriptor %s has no metadata element"
                           % "/".join(parts))
    return element


def _child_objects(element):
    if element is None:
        return []
    children = next((child for child in element
                     if isinstance(child.tag, str)
                     and form_diff.local_name(child.tag) == "ChildObjects"), None)
    result = []
    if children is not None:
        for child in children:
            if isinstance(child.tag, str):
                result.append(child)
    return result


def _prop_name(element, name):
    if element is None:
        return ""
    props = next((child for child in element
                  if isinstance(child.tag, str)
                  and form_diff.local_name(child.tag) == "Properties"), None)
    if props is None:
        return ""
    node = next((child for child in props
                 if isinstance(child.tag, str)
                 and form_diff.local_name(child.tag) == name), None)
    return "".join(node.itertext()).strip() if node is not None else ""


def _member_type(root, field, column=None):
    """Type element of a descriptor member (Attribute or TabularSection)."""
    if root is None:
        return None
    member = _child_element(root, "Attribute", field)
    if member is None:
        member = _child_element(root, "TabularSection", field)
    if member is None:
        return None
    if column is not None:
        if form_diff.local_name(member.tag) != "TabularSection":
            return None
        member = _child_element(member, "Attribute", column)
        if member is None:
            return None
    props = next((child for child in member if isinstance(child.tag, str)
                  and form_diff.local_name(child.tag) == "Properties"), None)
    if props is None:
        return None
    return next((child for child in props if isinstance(child.tag, str)
                 and form_diff.local_name(child.tag) == "Type"), None)


def canon_node(node):
    """Get-NodeCanon / Add-NodeCanon over the raw element text, PS semantics."""
    if node is None:
        return ""
    if not isinstance(node.tag, str):
        return ""
    raw = etree.tostring(node, encoding="unicode", with_tail=False)
    out, index, length = [], 0, len(raw)
    while index < length:
        if raw.startswith("<![CDATA[", index):
            stop = raw.find("]]>", index)
            if stop < 0:
                stop = length
            out.append(_collapse(raw[index + 9:stop]))
            index = stop + 3
            continue
        if raw.startswith("<!--", index):
            stop = raw.find("-->", index)
            index = length if stop < 0 else stop + 3
            continue
        if raw.startswith("<?", index):
            stop = raw.find("?>", index)
            index = length if stop < 0 else stop + 2
            continue
        if raw.startswith("</", index):
            stop = raw.find(">", index)
            out.append("</>")
            index = length if stop < 0 else stop + 1
            continue
        if raw.startswith("<", index):
            stop = raw.find(">", index)
            if stop < 0:
                break
            tag = raw[index + 1:stop]
            self_closing = tag.endswith("/")
            if self_closing:
                tag = tag[:-1]
            parts = tag.split(None, 1)
            name = parts[0].split(":", 1)[-1]
            attrs = []
            if len(parts) > 1:
                for match in re.finditer(
                        r"([\w:.-]+)\s*=\s*(\"([^\"]*)\"|'([^']*)')",
                        parts[1]):
                    attr_name = match.group(1).split(":", 1)[-1]
                    if attr_name in ("xmlns", "id"):
                        continue
                    value = match.group(3) if match.group(3) is not None \
                        else match.group(4)
                    attrs.append("%s=%s" % (attr_name, value))
            attrs.sort()
            out.append("<" + name + ((" " + " ".join(attrs)) if attrs else "")
                       + ">")
            if self_closing:
                out.append("</>")
            index = stop + 1
            continue
        stop = raw.find("<", index)
        if stop < 0:
            stop = length
        out.append(_collapse(raw[index:stop]))
        index = stop
    return "".join(out)


def _collapse(text):
    if not text:
        return ""
    return re.sub(r"\s+", " ", text).strip()


MD_QUAL_KIND = {"string": "StringQualifiers", "decimal": "NumberQualifiers",
                "dateTime": "DateQualifiers",
                "base64Binary": "BinaryDataQualifiers"}
MD_QUAL_ORDER = ("NumberQualifiers", "StringQualifiers", "DateQualifiers",
                 "BinaryDataQualifiers")


def md_type_ref_base(kind, event_source=False):
    """Get-MdTypeRefBase: a *Ref/manager kind names its metadata object kind."""
    if re.match(r"^ExternalDataSource(?:Table(?:Ref|Object|Manager|List|"
                r"RecordSet|RecordManager|RecordKey|Record)?|CubesManager|"
                r"Cube(?:Manager|RecordSet|Record|Selection)?|TablesManager|"
                r"Manager)$", kind):
        return "ExternalDataSource"
    if kind == "Characteristic":
        return "ChartOfCharacteristicTypes"
    if re.match(r"^ChartOfCharacteristicTypes(?:Object|Manager|Selection|List|"
                r"TabularSectionRow|TabularSection)$", kind):
        return "ChartOfCharacteristicTypes"
    if kind in ("ConstantManager", "ConstantValueManager", "ConstantValueKey"):
        return "Constant"
    if re.match(r"^(BaseCalculationTypes|DisplacingCalculationTypes|"
                r"LeadingCalculationTypes)(Row)?$", kind):
        return "ChartOfCalculationTypes"
    if kind == "RecalculationsManager":
        return "CalculationRegister"
    if kind == "BusinessProcessRoutePointRef":
        return "BusinessProcess"
    match = re.match(r"^(FilterCriterion|IntegrationService|WSReference|"
                     r"SettingsStorage|Bot|Sequence|DocumentJournal)"
                     r"(?:Manager|List|RecordSet)$", kind)
    if match:
        return match.group(1)
    if kind.endswith("Ref") and len(kind) > 3:
        return kind[:-3]
    match = re.match(r"^(Report|DataProcessor)(?:Object|Manager|"
                     r"TabularSectionRow|TabularSection)$", kind)
    if match:
        return match.group(1)
    match = re.match(r"^(Document|InformationRegister|AccumulationRegister|"
                     r"AccountingRegister|CalculationRegister|ExchangePlan|"
                     r"BusinessProcess|Task|ChartOfAccounts|"
                     r"ChartOfCalculationTypes)(?:Object|Manager|RecordSet|"
                     r"RecordManager|RecordKey|Record|Selection|List|"
                     r"TabularSectionRow|TabularSection|RoutePointRef|"
                     r"ExtDimensions|ExtDimensionTypesRow|ExtDimensionTypes)$",
                     kind)
    if match:
        return match.group(1)
    if event_source:
        match = re.match(r"^(.+?)(?:Object|RecordSet|Manager)$", kind)
        if match and match.group(1) in KNOWN_KINDS:
            return match.group(1)
    return kind


def type_entry_key(local, value, prefix):
    item = value.strip()
    item = re.sub(r"^\w+:", "", item)
    dot = item.find(".")
    if dot >= 0 and prefix:
        item = item[:dot + 1] + remove_prefix(item[dot + 1:], prefix)
    return ("%s|%s" % (local, item)).lower()


def md_type_model(type_element, prefix=""):
    types, quals = [], {}
    if type_element is not None:
        for child in type_element:
            if not isinstance(child.tag, str):
                continue
            name = form_diff.local_name(child.tag)
            if name in ("Type", "TypeSet", "TypeId"):
                value = "".join(child.itertext()).strip()
                types.append({"Local": name, "Value": value,
                              "Key": type_entry_key(name, value, prefix)})
            elif name.endswith("Qualifiers"):
                quals[name] = child
    return {"Types": types, "Quals": quals}


def type_qual_kind(entry):
    value = re.sub(r"^\w+:", "", entry["Value"])
    if "." in value:
        return ""
    return MD_QUAL_KIND.get(value, "")


def test_type_model_equal(first, second):
    if len(first["Types"]) != len(second["Types"]):
        return False
    second_keys = {entry["Key"] for entry in second["Types"]}
    for entry in first["Types"]:
        if entry["Key"] not in second_keys:
            return False
    for name in set(first["Quals"]) | set(second["Quals"]):
        left = first["Quals"].get(name)
        right = second["Quals"].get(name)
        if left is None or right is None:
            return False
        if canon_node(left) != canon_node(right):
            return False
    return True


def _object_id_for_rel(rel):
    """Catalog.Расш_Товары for Catalogs/Расш_Товары/Forms/... module paths."""
    parts = rel.replace("\\", "/").split("/")
    if len(parts) < 3:
        return None
    for kind in KNOWN_KINDS:
        if md_directory(kind).lower() == parts[0].lower():
            return "%s.%s" % (kind, parts[1])
    return None


def _form_owner_aliases(root, object_id):
    """Form attributes whose type is <OwnerKind>Object.<owner> (DataAliases)."""
    if root is None or not object_id:
        return set()
    kind, name = object_id.split(".", 1)
    wanted = re.compile(r"^(?:cfg:)?%sObject\.%s$" % (re.escape(kind),
                                                       re.escape(name)),
                        re.IGNORECASE)
    aliases = set()
    for section in root.iter():
        if not isinstance(section.tag, str) or \
                form_diff.local_name(section.tag) != "Attribute":
            continue
        attr_name = section.get("name")
        if not attr_name:
            for child in section:
                if isinstance(child.tag, str) and \
                        form_diff.local_name(child.tag) == "Properties":
                    for prop in child:
                        if isinstance(prop.tag, str) \
                                and form_diff.local_name(prop.tag) == "Name":
                            attr_name = "".join(prop.itertext()).strip()
        for child in section:
            if not isinstance(child.tag, str) or \
                    form_diff.local_name(child.tag) != "Type":
                continue
            for typed in child.iter():
                if isinstance(typed.tag, str) \
                        and form_diff.local_name(typed.tag) == "Type" \
                        and wanted.match(("".join(typed.itertext())).strip()):
                    if attr_name:
                        aliases.add(attr_name.lower())
    return aliases


def _object_data_map(ext_dir, cfg_dir, rel, prefix, dev_prefixes,
                     journal=None, cfg_rel=None):
    ext_element = _descriptor_children(ext_dir, rel, journal=journal)
    cfg_element = _descriptor_children(cfg_dir, cfg_rel or rel,
                                       journal=journal)
    if ext_element is None:
        return {}, {}, {}
    cfg_names = [_prop_name(child, "Name") for child in _child_objects(cfg_element)]
    peers = {}
    for child in _child_objects(cfg_element):
        peers.setdefault(form_diff.local_name(child.tag), []).append(
            _prop_name(child, "Name"))
    attrs, collisions, missing = {}, {}, {}
    for child in _child_objects(ext_element):
        kind = form_diff.local_name(child.tag)
        if kind not in ("Attribute", "TabularSection"):
            continue
        name = _prop_name(child, "Name")
        if not name:
            continue
        hit = form_diff.find_name_in(peers.get(kind, []), name, prefix,
                                     dev_prefixes)
        target = hit or (remove_prefix(name, prefix) if prefix else name)
        if module_kind(rel) == "form":
            matches = form_diff.find_names_in(cfg_names, name, prefix,
                                              dev_prefixes)
            if len(matches) > 1:
                for alias in matches:
                    collisions[alias] = True
            if not hit and matches:
                missing[name] = True
        attrs[name.lower()] = target
    return attrs, collisions, missing


def md_directory(kind):
    return {
        "Catalog": "Catalogs", "CommonModule": "CommonModules",
        "CommonForm": "CommonForms", "CommonTemplate": "CommonTemplates",
        "CommonCommand": "CommonCommands", "Enum": "Enums",
        "Document": "Documents", "Report": "Reports",
        "DataProcessor": "DataProcessors", "Constant": "Constants",
        "SessionParameter": "SessionParameters",
        "CommonPicture": "CommonPictures",
        "InformationRegister": "InformationRegisters",
        "AccumulationRegister": "AccumulationRegisters",
        "AccountingRegister": "AccountingRegisters",
        "CalculationRegister": "CalculationRegisters",
        "ExchangePlan": "ExchangePlans", "BusinessProcess": "BusinessProcesses",
        "Task": "Tasks", "DocumentJournal": "DocumentJournals",
        "Sequence": "Sequences", "ExternalDataSource": "ExternalDataSources",
        "ChartOfCharacteristicTypes": "ChartsOfCharacteristicTypes",
        "ChartOfAccounts": "ChartsOfAccounts",
        "ChartOfCalculationTypes": "ChartOfCalculationTypes",
    }.get(kind, kind + "s")


def build_catalog(ext_dir, cfg_dir, prefix="", dev_prefixes=(),
                  require_files=False, add_dev_methods=False,
                  add_dev_objects=False, journal=None,
                  planned_predefined=None):
    """Initialize-BslCatalog for the extension's own .bsl files."""
    if journal is None:
        journal = SourceJournal()
    catalog = {"Contexts": {}, "Common": {}, "Globals": {},
               "GlobalOwners": [], "GlobalNames": {},
               "CfgCommonNames": {}, "CfgPools": {}, "RootOwn": {},
               "RootProvisional": {}, "RootBindings": {},
               "DevPrefixes": tuple(dev_prefixes or ()), "CfgDir": cfg_dir,
               "Prefix": prefix, "ExtDir": ext_dir, "PredefinedBindings": {},
               "PlannedPredefined": {},
               "PredefinedWaiting": {},
               "AddDevMethods": bool(add_dev_methods),
               "AddDevObjects": bool(add_dev_objects)}
    ext_objects = read_config_objects(ext_dir, journal)
    cfg_objects = read_config_objects(cfg_dir, journal)
    cfg_pools = {}
    for obj in cfg_objects:
        cfg_pools.setdefault(obj["Type"], []).append(obj["Name"])
    catalog["CfgPools"] = cfg_pools
    if planned_predefined:
        catalog["PlannedPredefined"].update(
            {_ci_key(key): value for key, value in planned_predefined.items()})
    for obj in ext_objects:
        if obj["Type"] == "Language":
            continue
        target = form_diff.find_name_in(cfg_pools.get(obj["Type"], []),
                                        obj["Name"], prefix, dev_prefixes)
        catalog["Globals"][obj["Name"].lower()] = (
            target or (remove_prefix(obj["Name"], prefix) if prefix
                       else obj["Name"]))
        element = _descriptor_doc(
            ext_dir, "%s/%s.xml" % (md_directory(obj["Type"]), obj["Name"]),
            journal=journal)
        adopted = (_prop_name(element, "ObjectBelonging").lower() == "adopted")
        object_id = "%s.%s" % (obj["Type"], obj["Name"])
        if not adopted:
            catalog["RootOwn"][_ci_key(object_id)] = {
                "Name": obj["Name"], "Type": obj["Type"]}
            if target:
                catalog["RootBindings"][_ci_key(object_id)] = target
    predefined, predefined_waiting = {}, {}
    import _cfe_transfer_predefined as predefined_mod
    for obj in ext_objects:
        kind = obj["Type"]
        if kind not in predefined_mod.KIND_TYPES:
            continue
        element = _descriptor_doc(
            ext_dir, "%s/%s.xml" % (md_directory(kind), obj["Name"]),
            journal=journal)
        adopted = _prop_name(element, "ObjectBelonging").lower() == "adopted"
        target = catalog["Globals"].get(obj["Name"].lower())
        if not target:
            continue
        source_path = _safe_path(ext_dir, md_directory(kind), obj["Name"],
                                 "Ext", "Predefined.xml")
        destination_path = _safe_path(cfg_dir, md_directory(kind), target,
                                      "Ext", "Predefined.xml")
        version = predefined_mod.descriptor_version(_safe_path(
            ext_dir, md_directory(kind), obj["Name"] + ".xml"))
        source = predefined_mod.read_predefined(source_path, kind, version,
                                                borrowed=adopted,
                                                journal=journal)
        if source is None:
            continue
        destination = predefined_mod.read_predefined(destination_path, kind,
                                                     version, journal=journal)
        plan = predefined_mod.borrow_plan(
            source, destination, "%s.%s" % (kind, obj["Name"]), prefix,
            add_dev_objects, dev_prefixes)
        if plan.get("Status"):
            predefined_waiting.update({
                _ci_key("%s.%s.%s" % (kind, obj["Name"], entry["Name"])):
                    plan["Reason"] for entry in source["Entries"]})
            continue
        predefined.update(plan["Bindings"])
        predefined_waiting.update(plan["Waiting"])
    catalog["PredefinedBindings"] = predefined
    catalog["PredefinedWaiting"] = predefined_waiting
    module_paths = []

    def _walk_error(error):
        raise ContextError("cannot list the extension tree: %s: %s"
                           % (getattr(error, "filename", ""),
                              error.strerror or error))

    for root_dir, dirs, files in os.walk(ext_dir, onerror=_walk_error,
                                         followlinks=False):
        dirs.sort()
        for filename in sorted(files):
            if not filename.lower().endswith(".bsl"):
                continue
            full = os.path.join(root_dir, filename)
            rel = os.path.relpath(full, ext_dir).replace(os.sep, "/")
            module_paths.append(rel)
    if require_files and not module_paths:
        return catalog
    for rel in sorted(module_paths):
        ext_state, ext_lines, ext_error = _module_lines(
            _safe_path(ext_dir, *rel.split("/")), journal, root=ext_dir)
        if ext_state != "ok":
            raise ContextError("extension module %s is %s: %s"
                               % (rel, ext_state, ext_error))
        cfg_rel = _cfg_rel_for(rel, catalog)
        cfg_state, cfg_lines, cfg_error = _module_lines(
            _safe_path(cfg_dir, *cfg_rel.split("/")), journal, root=cfg_dir)
        if cfg_state == "unreadable":
            raise ContextError("configuration module %s cannot be read: %s"
                               % (rel, cfg_error))
        cfg_lines = cfg_lines if cfg_state == "ok" else []
        kind = module_kind(rel)
        ctx = {
            "Rel": rel, "Ext": ext_lines, "Cfg": cfg_lines, "Kind": kind,
            "Methods": {}, "Attrs": {}, "DataAttrs": {}, "DataCollisions": {},
            "DataMissing": {}, "FormNames": {}, "Names": {},
            "AmbiguousFormAttrs": {},
        }
        catalog["Contexts"][rel.lower()] = ctx
        cfg_names = proc_names(cfg_lines)
        taken = {name.lower() for name in cfg_names}
        interceptor_names = set()
        for interceptor in get_interceptors(ext_lines):
            decl = find_decl_after(ext_lines, interceptor["Line"])
            if decl:
                interceptor_names.add(decl["Name"].lower())
        for name in proc_names(ext_lines):
            if name.lower() in interceptor_names:
                continue
            hits = form_diff.find_names_in(cfg_names, name, prefix, dev_prefixes)
            hit = hits[0] if hits else None
            if hit:
                target = hit
            else:
                choice = form_diff.get_target_name(
                    name, prefix, taken, catalog["AddDevMethods"],
                    dev_prefixes)
                target = choice["Name"]
            ctx["Methods"][name.lower()] = target
            ctx["Names"][name.lower()] = name
            taken.add(target.lower())
        for variable in module_layout(ext_lines)["Vars"]:
            for name in variable["Names"]:
                ctx["Attrs"][name.lower()] = (remove_prefix(name, prefix)
                                              if prefix else name)
                ctx["Names"][name.lower()] = name
        ctx["ObjectId"] = _object_id_for_rel(rel)
        ctx["DataAliases"] = set()

        if kind == "form":
            ext_form = os.path.join(ext_dir, *_form_xml(rel))
            cfg_form = os.path.join(cfg_dir, *_form_xml(cfg_rel))
            ext_root = form_diff.read_form_doc(ext_form)
            cfg_root = form_diff.read_form_doc(cfg_form)
            if ext_root is not None and cfg_root is not None:
                name_map = form_diff.get_form_name_map(
                    ext_root, cfg_root, prefix, dev_prefixes)
                cfg_names_all = [node.get("name") for node in cfg_root.iter()
                                 if isinstance(node.tag, str) and node.get("name")]
                for key in list(name_map):
                    hit = form_diff.find_name_in(cfg_names_all, key, prefix,
                                                 dev_prefixes)
                    if hit:
                        name_map[key] = hit
                ctx["FormNames"] = name_map
                ctx["DataAliases"] = _form_owner_aliases(ext_root,
                                                         ctx.get("ObjectId"))
                targets = form_diff.get_form_attribute_targets(
                    ext_root, cfg_root, prefix, dev_prefixes)
                ext_attrs = form_diff.get_section_map(ext_root, "Attributes",
                                                      "Attribute")
                cfg_attrs = form_diff.get_section_map(cfg_root, "Attributes",
                                                      "Attribute")
                for name in ext_attrs:
                    matches = form_diff.find_scoped_form_names(
                        list(cfg_attrs.keys()), name, prefix, list(ext_attrs.keys()),
                        dev_prefixes)
                    if len(matches) > 1 and matches[0].lower() != name.lower():
                        ctx["AmbiguousFormAttrs"][name.lower()] = ", ".join(matches)
                for name, target in targets.items():
                    ctx["Attrs"][name.lower()] = target
                    ctx["Names"][name.lower()] = name
        data_attrs, collisions, missing = _object_data_map(
            ext_dir, cfg_dir, rel, prefix, dev_prefixes, journal=journal,
            cfg_rel=cfg_rel)
        ctx["DataAttrs"].update(data_attrs)
        ctx["DataCollisions"].update(collisions)
        ctx["DataMissing"].update(missing)
        if kind == "common" and rel.lower().startswith("commonmodules/"):
            module_name = rel.split("/")[1].lower()
            catalog["Common"][module_name] = ctx
            if kind == "common":
                catalog["CfgCommonNames"][module_name] = rel.split("/")[1]
    # Configuration-only common modules are visible for qualified owner resolution.
    cfg_common_dir = os.path.join(cfg_dir, "CommonModules")
    if os.path.isdir(cfg_common_dir):
        for filename in sorted(os.listdir(cfg_common_dir)):
            if not filename.lower().endswith(".xml"):
                continue
            name = filename[:-4]
            rel = "CommonModules/%s/Ext/Module.bsl" % name
            if rel.lower() in catalog["Contexts"]:
                continue
            cfg_state, cfg_lines, cfg_error = _module_lines(_safe_path(
                cfg_dir, "CommonModules", filename[:-4], "Ext", "Module.bsl"),
                journal, root=cfg_dir)
            if cfg_state == "unreadable":
                raise ContextError("configuration module %s cannot be read: %s"
                                   % (rel, cfg_error))
            ctx = {"Rel": rel, "Ext": [], "Cfg": cfg_lines or [],
                "Kind": "common", "Methods": {}, "Attrs": {}, "DataAttrs": {},
                "DataCollisions": {}, "DataMissing": {}, "FormNames": {},
                "Names": {}, "AmbiguousFormAttrs": {}}
            catalog["Contexts"][rel.lower()] = ctx
            catalog["Common"][name.lower()] = ctx
    for root_dir in (cfg_dir, ext_dir):
        directory = os.path.join(root_dir, "CommonModules")
        if not os.path.isdir(directory):
            continue
        for filename in sorted(os.listdir(directory)):
            if not filename.lower().endswith(".xml"):
                continue
            name = filename[:-4]
            element = _descriptor_children(root_dir,
                                           "CommonModules/%s/Ext/Module.bsl"
                                           % name)
            if _prop_name(element, "Global").lower() != "true":
                continue
            rel = "CommonModules/%s/Ext/Module.bsl" % name
            ctx = catalog["Contexts"].get(rel.lower())
            if ctx is None:
                cfg_state, cfg_lines, cfg_error = _module_lines(
                    _safe_path(cfg_dir, *rel.split("/")), journal, root=cfg_dir)
                if cfg_state == "unreadable":
                    raise ContextError("configuration module %s cannot be read: %s"
                                       % (rel, cfg_error))
                ctx = {"Rel": rel, "Ext": [], "Cfg": cfg_lines or [], "Kind": "common",
                    "Methods": {}, "Attrs": {}, "DataAttrs": {},
                    "DataCollisions": {}, "DataMissing": {}, "FormNames": {},
                    "Names": {}, "AmbiguousFormAttrs": {}}
                catalog["Contexts"][rel.lower()] = ctx
            if ctx not in catalog["GlobalOwners"]:
                catalog["GlobalOwners"].append(ctx)
    for rel in ("Ext/ManagedApplicationModule.bsl",
                "Ext/OrdinaryApplicationModule.bsl"):
        ctx = catalog["Contexts"].get(rel.lower())
        cfg_rel = _cfg_rel_for(rel, catalog)
        cfg_state, cfg_lines, cfg_error = _module_lines(
            _safe_path(cfg_dir, *cfg_rel.split("/")), journal, root=cfg_dir)
        if cfg_state == "unreadable":
            raise ContextError("configuration module %s cannot be read: %s"
                               % (rel, cfg_error))
        if ctx is not None or cfg_state == "ok":
            ctx = ctx or {"Rel": rel, "Ext": [], "Cfg": cfg_lines or [],
                          "Kind": "application", "Methods": {}, "Attrs": {},
                          "DataAttrs": {}, "DataCollisions": {},
                          "DataMissing": {}, "FormNames": {}, "Names": {},
                          "AmbiguousFormAttrs": {}}
            catalog["GlobalOwners"].append(ctx)
    names = set()
    for ctx in catalog["GlobalOwners"]:
        names.update(name.lower() for name in proc_names(ctx["Ext"]))
        names.update(name.lower() for name in proc_names(ctx["Cfg"]))
    catalog["GlobalNames"] = {name: True for name in names}
    catalog["SourceDigests"] = journal.snapshot()
    return catalog


def _form_xml(rel):
    return rel.replace("\\", "/").replace("/Form/Module.bsl", "/Form.xml").split("/")


def get_owner(owner, ctx, catalog):
    key = (owner or "").strip().lower()
    if len(key) >= 2 and key.startswith('"') and key.endswith('"'):
        key = key[1:-1]
    else:
        key = re.sub(r"\s+", "", key)
    if key == "":
        return ctx
    if key in ("этаформа", "thisform") and ctx["Kind"] == "form":
        return ctx
    if key in ("этотобъект", "thisobject") and ctx["Kind"] in ("form", "object"):
        return ctx
    if key in catalog["Common"]:
        return catalog["Common"][key]
    return None


def _arguments(tokens, open_index):
    result, current, depth = [], [], 0
    for index in range(open_index + 1, len(tokens)):
        value = tokens[index]["Value"]
        kind = tokens[index]["Kind"]
        if kind == "punct":
            if value in ("(", "["):
                depth += 1
            elif value in (")", "]"):
                if depth == 0:
                    result.append(current)
                    break
                depth -= 1
            elif value == "," and depth == 0:
                result.append(current)
                current = []
                continue
        current.append(index)
    return result


def global_references(name, catalog):
    result = []
    key = name.lower()
    for ctx in catalog["GlobalOwners"]:
        ext_method = _method(ctx["Ext"], name)
        if ext_method and is_export(ctx["Ext"], ext_method) and key in ctx["Methods"]:
            target = ctx["Methods"][key]
            if ctx["Kind"] == "application" and _method(ctx["Cfg"], target) is None:
                target = name
            result.append({"Target": target, "Context": ctx})
        cfg_method = _method(ctx["Cfg"], name)
        if cfg_method and is_export(ctx["Cfg"], cfg_method):
            result.append({"Target": name, "Context": ctx})
    return result


def _method(lines, name):
    from _cfe_transfer_bsl import get_method_safe
    return get_method_safe(lines, name)


def convert(lines, ctx, catalog, params=None, file_map=None,
            include_warnings=False, journal=None):
    """Get-BslConversion (transfer mode) with issues/warnings/references."""
    all_tokens, significant = lexical_spans(lines)
    edits, handled = {}, {}
    issues, warnings, references = [], [], []
    methods = dict(ctx["Methods"])
    attrs = dict(ctx["Attrs"])
    if file_map:
        methods.update({str(k).lower(): v for k, v in file_map.items()})
    locals_ = None

    prefix = catalog.get("Prefix") or ""

    def local_names_lazy():
        nonlocal locals_
        if locals_ is None:
            from _cfe_transfer_bsl import code_only
            locals_ = local_names(code_only(lines), params or [])
        return locals_

    for index, token in enumerate(significant):
        if token["Kind"] != "word":
            continue
        key = token["Value"].lower()
        owner = ""
        qualified = index > 0 and significant[index - 1]["Value"] == "."
        if not qualified and key in DIRECT_COLLECTIONS and index + 2 < len(significant) \
                and significant[index + 1]["Value"] == "." \
                and significant[index + 2]["Kind"] == "word":
            kind = DIRECT_COLLECTIONS[key]
            object_id = "%s.%s" % (kind, significant[index + 2]["Value"])
            if _ci_contains(catalog.get("RootOwn"), object_id):
                reference = resolve_reference(object_id, prefix, catalog,
                                              catalog.get("CfgDir") or "")
                if reference["Status"]:
                    issues.append({"Token": token, "Rename": object_id,
                                   "Reason": reference["Reason"],
                                   "Status": reference["Status"]})
                else:
                    edits[significant[index + 2]["Start"]] = reference["Value"].split(".")[1]
        if not qualified and key in ("перечисления", "enums") \
                and index + 4 < len(significant) \
                and significant[index + 1]["Value"] == "." \
                and significant[index + 2]["Kind"] == "word" \
                and significant[index + 3]["Value"] == "." \
                and significant[index + 4]["Kind"] == "word" \
                and (index + 5 >= len(significant)
                     or significant[index + 5]["Value"] != "("):
            object_id = "Enum.%s" % significant[index + 2]["Value"]
            if _ci_contains(catalog.get("RootOwn"), object_id):
                path = "%s.EnumValue.%s" % (object_id,
                                            significant[index + 4]["Value"])
                reference = resolve_reference(path, prefix, catalog,
                                              catalog.get("CfgDir") or "")
                if reference["Status"]:
                    issues.append({"Token": token, "Rename": path,
                                   "Reason": reference["Reason"],
                                   "Status": reference["Status"]})
                else:
                    parts = reference["Value"].split(".")
                    edits[significant[index + 2]["Start"]] = parts[1]
                    edits[significant[index + 4]["Start"]] = parts[3]
        if qualified:
            start = index - 2
            while start > 1 and significant[start - 1]["Value"] == "." \
                    and significant[start - 2]["Kind"] == "word":
                start -= 2
            owner = "".join(part["Value"] for part in significant[start:index - 1])
        if not qualified and key in ctx.get("DataAliases", ()) \
                and index + 2 < len(significant) \
                and significant[index + 1]["Value"] == "." \
                and significant[index + 2]["Kind"] == "word":
            object_id = ctx.get("ObjectId")
            field = significant[index + 2]
            column = None
            if index + 4 < len(significant) \
                    and significant[index + 3]["Value"] == "." \
                    and significant[index + 4]["Kind"] == "word":
                column = significant[index + 4]
            if object_id:
                path = "%s.Attribute.%s" % (object_id, field["Value"])
                source_root = _descriptor_children_for(
                    catalog.get("ExtDir") or "", _canonical_kind(
                        object_id.split(".")[0]) or object_id.split(".")[0],
                    object_id.split(".", 1)[1], journal=journal)
                extensible_name = object_id.split(".", 1)[1]
                target_name = catalog.get("Globals", {}).get(
                    extensible_name.lower()) or (remove_prefix(
                        extensible_name, prefix) if prefix else extensible_name)
                target_root = _descriptor_children_for(
                    catalog.get("CfgDir") or "", _canonical_kind(
                        object_id.split(".")[0]) or object_id.split(".")[0],
                    target_name, journal=journal)
                if column is not None:
                    path = "%s.TabularSection.%s.Attribute.%s" % (
                        object_id, field["Value"], column["Value"])
                reference = resolve_reference(path, prefix, catalog,
                                              catalog.get("CfgDir") or "",
                                              journal=journal)
                if reference["Status"]:
                    issues.append({"Token": token, "Rename": path,
                                   "Reason": reference["Reason"],
                                   "Status": reference["Status"]})
                else:
                    parts2 = reference["Value"].split(".")
                    source_type = _member_type(
                        source_root, field["Value"],
                        column["Value"] if column is not None else None)
                    target_type = _member_type(
                        target_root, parts2[3],
                        parts2[5] if column is not None else None)
                    equal = source_type is not None and target_type is not None \
                        and test_type_model_equal(
                            md_type_model(source_type, prefix),
                            md_type_model(target_type, prefix))
                    if not equal:
                        issues.append({
                            "Token": token, "Rename": path,
                            "Status": "WAITING",
                            "Reason": "waiting for compatible type of %s"
                                      % path})
                    else:
                        edits[field["Start"]] = parts2[3]
                        if column is not None:
                            edits[column["Start"]] = parts2[5]
            continue
        if qualified and params and (owner.split(".", 1)[0] in params):
            continue
        oc = get_owner(owner, ctx, catalog)
        if qualified and oc and oc is not ctx:
            if owner.lower() in local_names_lazy():
                oc = None
        om = methods if oc is ctx else (oc["Methods"] if oc else {})
        is_call = index + 1 < len(significant) \
            and significant[index + 1]["Value"] == "("
        is_ctor = index > 0 and significant[index - 1]["Value"] in ("Новый", "New")
        if not qualified and not is_call and params and key in params:
            continue
        if not is_call and (not qualified or oc is ctx) \
                and key in ctx["AmbiguousFormAttrs"]:
            issues.append({"Token": token,
                           "Rename": "%s -> %s" % (token["Value"],
                                                   ctx["AmbiguousFormAttrs"][key]),
                           "Reason": "form attribute matches multiple target names"})
            continue
        if not is_ctor:
            if key in om and (is_call or not qualified):
                edits[token["Start"]] = om[key]
            elif not qualified and key in attrs:
                edits[token["Start"]] = attrs[key]
            elif qualified and not is_call and oc and key in oc["Attrs"]:
                edits[token["Start"]] = oc["Attrs"][key]
            elif not qualified and index + 1 < len(significant) \
                    and significant[index + 1]["Value"] == "." \
                    and key in catalog["Globals"]:
                edits[token["Start"]] = catalog["Globals"][key]
            elif qualified and oc is ctx and key in ctx["FormNames"] and \
                    owner.lower().split(".")[-1] in ("элементы", "items",
                                                     "команды", "commands"):
                edits[token["Start"]] = ctx["FormNames"][key]
            elif qualified and oc is ctx and owner.lower() in ("объект", "object") \
                    and ctx["Kind"] == "form" and key in ctx["DataAttrs"]:
                if key in ctx["DataMissing"]:
                    issues.append({"Token": token, "Status": "WAITING",
                                   "Reason": "waits for %s" % token["Value"]})
                else:
                    edits[token["Start"]] = ctx["DataAttrs"][key]
            elif qualified and not is_call and key in catalog["Globals"]:
                edits[token["Start"]] = catalog["Globals"][key]
        if not is_call:
            continue
        if not is_ctor:
            if qualified and oc:
                references.append({"Name": token["Value"], "Context": oc,
                                   "Kind": "method", "Token": token})
            elif not qualified:
                targets = []
                if key not in om and catalog["GlobalNames"].get(key) \
                        and _method(ctx["Cfg"], token["Value"]) is None:
                    targets = global_references(token["Value"], catalog)
                if len(targets) == 1 and targets[0]["Target"] != token["Value"]:
                    edits[token["Start"]] = targets[0]["Target"]
                if not targets:
                    references.append({"Name": token["Value"], "Context": ctx,
                                       "Kind": "method", "Token": token})
        if not is_ctor and (key in om or (qualified and oc
                                          and oc["Kind"] == "common")):
            continue
        if key in ("получитьфункциональнуюопцию", "getfunctionaloption") \
                and index + 3 < len(significant) \
                and significant[index + 1]["Value"] == "(" \
                and significant[index + 2]["Kind"] == "string" \
                and significant[index + 3]["Value"] in (",", ")"):
            literal = significant[index + 2]
            option = literal["Value"][1:-1]
            object_id = "FunctionalOption.%s" % option
            if _ci_contains(catalog.get("RootOwn"), object_id):
                reference = resolve_reference(object_id, prefix, catalog,
                                              catalog.get("CfgDir") or "")
                if reference["Status"]:
                    issues.append({"Token": literal, "Rename": object_id,
                                   "Reason": reference["Reason"],
                                   "Status": reference["Status"]})
                else:
                    edits[literal["Start"]] = '"%s"' % reference["Value"].split(".")[1]
            continue
        if key in ("предопределенноезначение", "предопределённоезначение",
                   "predefinedvalue") and index + 2 < len(significant) \
                and significant[index + 1]["Value"] == "(" \
                and significant[index + 2]["Kind"] == "string":
            literal = significant[index + 2]
            value = literal["Value"][1:-1]
            match = re.match(
                r"^(?P<head>(?:Catalog|Справочник|ChartOfCharacteristicTypes|"
                r"ПланВидовХарактеристик|ChartOfAccounts|ПланСчетов|"
                r"ChartOfCalculationTypes|ПланВидовРасч[её]та)\.)"
                r"(?P<name>\w+)\.(?P<item>\w+)$", value)
            if match:
                base = {"Catalog": "Catalog", "Справочник": "Catalog",
                        "ChartOfAccounts": "ChartOfAccounts",
                        "ПланСчетов": "ChartOfAccounts",
                        "ChartOfCalculationTypes": "ChartOfCalculationTypes",
                        "ПланВидовРасчёта": "ChartOfCalculationTypes",
                        "ПланВидовРасчета": "ChartOfCalculationTypes"}.get(
                            match.group(0).split(".")[0], "ChartOfCharacteristicTypes")
                object_id = "%s.%s.%s" % (base, match.group("name"),
                                          match.group("item"))
                reference = resolve_reference(object_id, prefix, catalog,
                                              catalog.get("CfgDir") or "")
                if reference["Status"]:
                    issues.append({"Token": literal, "Rename": object_id,
                                   "Reason": reference["Reason"],
                                   "Status": reference["Status"]})
                else:
                    parts = reference["Value"].split(".")
                    edits[literal["Start"]] = '"%s%s.%s"' % (
                        match.group("head"), parts[1], parts[2])
            continue
        if key in ("открытьформу", "openform", "получитьформу", "getform",
                   "получитьобщиймакет", "getcommontemplate") \
                and index + 2 < len(significant) \
                and significant[index + 1]["Value"] == "(" \
                and significant[index + 2]["Kind"] == "string":
            literal = significant[index + 2]
            value = literal["Value"][1:-1]
            if key in ("получитьобщиймакет", "getcommontemplate"):
                object_id = "CommonTemplate.%s" % value
                reference = resolve_reference(object_id, prefix, catalog,
                                              catalog.get("CfgDir") or "")
                if reference["Status"]:
                    issues.append({"Token": literal, "Rename": object_id,
                                   "Reason": reference["Reason"],
                                   "Status": reference["Status"]})
                else:
                    edits[literal["Start"]] = '"%s"' % reference["Value"].split(".")[1]
            else:
                match = re.match(r"^(?P<kind>\w+)\.(?P<name>\w+)"
                                 r"(?P<sep>\.(?:Form|Форма)\.)?(?P<form>\w+)?$",
                                 value)
                if match:
                    object_id = "%s.%s" % (match.group("kind"),
                                           match.group("name"))
                    reference = resolve_reference(object_id, prefix, catalog,
                                                  catalog.get("CfgDir") or "")
                    if reference["Status"]:
                        issues.append({"Token": literal, "Rename": object_id,
                                       "Reason": reference["Reason"],
                                       "Status": reference["Status"]})
                    else:
                        target = reference["Value"].split(".")[1]
                        if match.group("form"):
                            child = resolve_reference(
                                "%s.%s.Form.%s" % (match.group("kind"),
                                                   match.group("name"),
                                                   match.group("form")),
                                prefix, catalog, catalog.get("CfgDir") or "")
                            if child["Status"]:
                                issues.append({"Token": literal,
                                               "Rename": child["Reason"],
                                               "Reason": child["Reason"],
                                               "Status": child["Status"]})
                            else:
                                child_parts = child["Value"].split(".")
                                edits[literal["Start"]] = '"%s.%s%s%s"' % (
                                    match.group("kind"), target,
                                    match.group("sep"), child_parts[3])
                        else:
                            edits[literal["Start"]] = '"%s.%s"' % (
                                match.group("kind"), target)
            continue
        specs = []
        if key in ("описаниеоповещения", "notifydescription",
                   "callbackdescription"):
            if index == 0 or significant[index - 1]["Value"] not in ("Новый",
                                                                     "New"):
                continue
            specs = [{"Arg": 0, "Owner": 1, "Kind": "method"},
                     {"Arg": 3, "Owner": 4, "Kind": "method"}]
        elif key in ("подключитьобработчикожидания", "attachidlehandler",
                     "отключитьобработчикожидания", "detachidlehandler"):
            specs = [{"Arg": 0, "Owner": -1, "Kind": "method"}]
        elif key in ("установитьдействие", "setaction"):
            specs = [{"Arg": 1, "Owner": -1, "Kind": "method"}]
        elif key in ("реквизитформывзначение", "formattributetovalue"):
            specs = [{"Arg": 0, "Owner": -1, "Kind": "attribute"}]
        if not specs:
            continue
        args = _arguments(significant, index + 1)
        if key in ("setaction", "установитьдействие") and args \
                and len(args[0]) == 1:
            handled[significant[args[0][0]]["Start"]] = True
        for spec in specs:
            if len(args) <= spec["Arg"] or len(args[spec["Arg"]]) != 1:
                continue
            token_arg = significant[args[spec["Arg"]][0]]
            if token_arg["Kind"] != "string":
                continue
            value = token_arg["Value"][1:-1].replace('""', '"')
            value_key = value.lower()
            ref_owner = owner
            if spec["Owner"] >= 0:
                ref_owner = "?"
                if len(args) > spec["Owner"]:
                    ref_owner = "".join(significant[pos]["Value"]
                                        for pos in args[spec["Owner"]])
            rc = get_owner(ref_owner, ctx, catalog) \
                if not params or ref_owner not in params else None
            if spec["Owner"] >= 0 and rc and len(args) > spec["Owner"] \
                    and len(args[spec["Owner"]]) == 1:
                owner_token = significant[args[spec["Owner"]][0]]
                if owner_token["Kind"] == "string":
                    owner_value = owner_token["Value"][1:-1].lower()
                    handled[owner_token["Start"]] = True
                    if owner_value in catalog["Globals"]:
                        edits[owner_token["Start"]] = '"%s"' % catalog["Globals"][owner_value]
            if key in ("setaction", "установитьдействие") and ctx["Kind"] == "form" \
                    and re.match(r"(?i)^(Элементы|Items)\.", ref_owner):
                rc = ctx
            if key in ("attachidlehandler", "detachidlehandler",
                       "подключитьобработчикожидания",
                       "отключитьобработчикожидания") and not qualified \
                    and ctx["Kind"] != "form":
                targets = {entry["Target"] for entry in
                           global_references(value, catalog)}
                handled[token_arg["Start"]] = True
                if len(targets) == 1:
                    edits[token_arg["Start"]] = '"%s"' % next(iter(targets))
                elif len(targets) > 1:
                    issues.append({"Token": token_arg,
                                   "Rename": "%s -> %s" % (value,
                                                           ", ".join(sorted(targets))),
                                   "Reason": "global handler resolves to different target names"})
                continue
            if spec["Kind"] == "attribute" and rc \
                    and value_key in rc["AmbiguousFormAttrs"]:
                handled[token_arg["Start"]] = True
                issues.append({"Token": token_arg,
                               "Rename": "%s -> %s" % (value, rc["AmbiguousFormAttrs"][value_key]),
                               "Reason": "form attribute matches multiple target names"})
                continue
            if spec["Kind"] == "attribute":
                replace_map = rc["Attrs"] if rc and rc["Kind"] == "form" else {}
            elif rc is ctx:
                replace_map = methods
            elif rc:
                replace_map = rc["Methods"]
            else:
                replace_map = {}
            handled[token_arg["Start"]] = True
            if value_key in replace_map:
                edits[token_arg["Start"]] = '"%s"' % str(
                    replace_map[value_key]).replace('"', '""')
                references.append({"Name": value, "Context": rc,
                                   "Kind": spec["Kind"], "Token": token_arg})
            elif not rc:
                matches = []
                for candidate in catalog["Contexts"].values():
                    mapping = candidate["Attrs"] if spec["Kind"] == "attribute" else candidate["Methods"]
                    if value_key in mapping and str(mapping[value_key]).lower() != value_key:
                        matches.append("%s -> %s" % (value, mapping[value_key]))
                if matches:
                    issues.append({"Token": token_arg,
                                   "Rename": ", ".join(sorted(set(matches))),
                                   "Reason": "handler owner is unknown; the current module map cannot be used"})
    if include_warnings:
        for token in significant:
            if token["Kind"] != "string" or token["Start"] in handled:
                continue
            value = token["Value"][1:-1].replace('""', '"')
            key = value.lower()
            for mapping, kind in ((methods, "method"), (attrs, "attribute")):
                maps = [mapping]
                for candidate in catalog["Contexts"].values():
                    maps.append(candidate["Attrs"] if kind == "attribute" else candidate["Methods"])
                renames = {}
                for item_map in maps:
                    if key in item_map and str(item_map[key]).lower() != key:
                        renames[str(item_map[key])] = "%s -> %s" % (value, item_map[key])
                if renames:
                    warnings.append({"Token": token, "Kind": kind,
                                     "Rename": ", ".join(sorted(renames.values()))})
    out = []
    for token in all_tokens:
        out.append(edits.get(token["Start"], token["Value"]))
    return {"Lines": "".join(out).split("\n"), "Issues": issues,
            "Warnings": warnings, "References": references}
