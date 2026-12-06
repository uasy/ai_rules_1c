#!/usr/bin/env python3
# cfe-transfer (S5a vertical Python port) — real transfer of an own CommonModule.
# The first write slice: own CommonModule descriptor + module + Configuration.xml
# registration. Everything else is refused before the first mutation. Transaction:
# stage all payloads, validate the staged descriptor with the sibling meta-validate,
# back up every target, commit atomically; a failure restores the backups and keeps
# them when the restore itself fails. The extension tree is never written.
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.

import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid as uuid_module

from lxml import etree

import _cfe_transfer_catalog as catalog
import _cfe_transfer_children as children
import _cfe_transfer_structured as structured
import _cfe_transfer_command as command_module
import _cfe_transfer_xdto as xdto_module
import _cfe_transfer_enum as enum_module
import _cfe_transfer_flat as flat
import _cfe_transfer_form_bsl as form_bsl
import _cfe_transfer_md as md
import _cfe_transfer_bsl_context as bsl_context
import _cfe_transfer_root as root_module
import _cfe_transfer_template as template
from _cfe_transfer_bsl import remove_prefix

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
TOOLS_DIR = os.path.normpath(os.path.join(SCRIPT_DIR, "..", ".."))
sys.path.insert(0, os.path.join(TOOLS_DIR, "_shared"))

CHILD_ORDER = (
    "Language", "Subsystem", "StyleItem", "Style", "CommonPicture",
    "SessionParameter", "Role", "CommonTemplate", "FilterCriterion",
    "CommonModule", "CommonAttribute", "ExchangePlan", "XDTOPackage",
    "WebService", "HTTPService", "WSReference", "EventSubscription",
    "ScheduledJob", "SettingsStorage", "FunctionalOption",
    "FunctionalOptionsParameter", "DefinedType", "Bot", "PaletteColor",
    "CommonCommand", "CommandGroup", "Constant", "CommonForm", "Catalog",
    "Document", "DocumentNumerator", "Sequence", "DocumentJournal", "Enum",
    "Report", "DataProcessor", "InformationRegister", "AccumulationRegister",
    "ChartOfCharacteristicTypes", "ChartOfAccounts", "AccountingRegister",
    "ChartOfCalculationTypes", "CalculationRegister", "BusinessProcess", "Task",
    "ExternalDataSource", "IntegrationService",
)


# The own kinds planned by _cfe_transfer_structured (shared pipeline).
STRUCTURED_KINDS = ("Report", "DataProcessor", "Document", "ExchangePlan",
                    "ChartOfCharacteristicTypes", "ChartOfAccounts",
                    "ChartOfCalculationTypes",
                    "InformationRegister", "AccumulationRegister",
                    "AccountingRegister", "CalculationRegister",
                    "BusinessProcess", "Task")
REGISTER_KINDS = ("InformationRegister", "AccumulationRegister",
                  "AccountingRegister", "CalculationRegister")
# Mixed-route selections that must share one source journal; the structured
# prefixes are derived so a new kind cannot silently drop out.


class TransferError(Exception):
    pass


class NoFormChanges(TransferError):
    """Planning found no form change to transfer; not an unsupported form."""
    pass


def fail(message):
    raise TransferError(message)


def _real(path):
    return os.path.realpath(os.path.abspath(path))


def _within(root, path):
    root_real = _real(root)
    path_real = _real(path)
    try:
        return os.path.commonpath([root_real, path_real]) == root_real
    except ValueError:
        return False


def _ensure_plain_target(target, config_dir):
    if os.path.islink(target):
        fail("target is a symbolic link: %s" % target)
    parent = os.path.dirname(target)
    current = os.path.abspath(config_dir)
    for part in os.path.relpath(parent, config_dir).split(os.sep):
        if part in ("", "."):
            continue
        current = os.path.join(current, part)
        if os.path.islink(current):
            fail("target path goes through a symbolic link: %s" % current)
    if not _within(config_dir, target):
        fail("target is outside the configuration tree: %s" % target)
    if os.path.lexists(target):
        info = os.stat(target)
        if not os.path.isfile(target):
            fail("target is not a regular file: %s" % target)
        if info.st_nlink > 1:
            fail("target is a hardlink (nlink=%d): %s" % (info.st_nlink, target))
        return info
    return None


def _safe_segment(value, what):
    text = value or ""
    if (not text or text in (".", "..") or "/" in text or "\\" in text
            or any(ord(ch) < 32 for ch in text) or text != text.strip()):
        fail("unsafe %s: %r" % (what, value))
    if text.startswith(".") or text.endswith("."):
        fail("unsafe %s: %r" % (what, value))
    return text


def _confined_source(ext_dir, rel):
    path = os.path.join(ext_dir, *rel.split("/"))
    if not _within(ext_dir, path):
        fail("source path escapes the extension tree: %s" % path)
    current = os.path.abspath(ext_dir)
    for part in rel.split("/"):
        current = os.path.join(current, part)
        if os.path.islink(current):
            fail("source path goes through a symbolic link: %s" % current)
    if not os.path.isfile(path):
        fail("source file not found: %s" % path)
    return path


def _object_dir(kind, target):
    """Configuration-relative directory of the object's child files."""
    return {"CommonModule": "CommonModules", "Catalog": "Catalogs",
            "CommonTemplate": "CommonTemplates",
            "CommonPicture": "CommonPictures",
            "StyleItem": "StyleItems",
            "Bot": "Bots",
            "WSReference": "WSReferences",
            "Sequence": "Sequences",
            "WebService": "WebServices",
            "HTTPService": "HTTPServices",
            "CommonForm": "CommonForms",
            "Style": "Styles",
            "SettingsStorage": "SettingsStorages",
            "FilterCriterion": "FilterCriteria",
            "ScheduledJob": "ScheduledJobs",
            "EventSubscription": "EventSubscriptions",
            "DefinedType": "DefinedTypes",
            "SessionParameter": "SessionParameters",
            "FunctionalOptionsParameter":
                "FunctionalOptionsParameters",
            "FunctionalOption": "FunctionalOptions",
            "Constant": "Constants",
            "DocumentNumerator": "DocumentNumerators",
            "CommandGroup": "CommandGroups", "Enum": "Enums",
            "CommonAttribute": "CommonAttributes",
            "CommonCommand": "CommonCommands",
            "XDTOPackage": "XDTOPackages",
            "PaletteColor": "PaletteColors",
            "DocumentJournal": "DocumentJournals",
            "Role": "Roles", "Subsystem": "Subsystems",
            "ExternalDataSource": "ExternalDataSources",
            "IntegrationService": "IntegrationServices"}[kind] + "/" + target


def _overlapping_roots(ext_dir, cfg_dir):
    ext_real, cfg_real = _real(ext_dir), _real(cfg_dir)
    if ext_real == cfg_real:
        fail("extension and configuration roots are the same: %s" % ext_real)
    try:
        if os.path.commonpath([ext_real, cfg_real]) == ext_real:
            fail("configuration is inside the extension tree: %s" % cfg_real)
        if os.path.commonpath([ext_real, cfg_real]) == cfg_real:
            fail("extension is inside the configuration tree: %s" % ext_real)
    except ValueError:
        pass


def _validator(name):
    return os.path.join(TOOLS_DIR, "1c-meta-validate", "scripts", "meta-validate.py")


def _xdto_validator():
    return os.path.join(TOOLS_DIR, "1c-xdto-manage", "scripts",
                        "xdto-validate.py")


def _template_validator(skill):
    return os.path.join(TOOLS_DIR, "1c-%s-validate" % skill, "scripts",
                        "%s-validate.py" % skill)


def _run_common_form_validator(stage_dir, entry):
    """CommonForm form-validate gate over the staged body; fail closed if absent."""
    if entry.get("Kind") != "CommonForm":
        return
    files = entry.get("Files") or {}
    if "Ext/Form.xml" not in files:
        return
    import _cfe_transfer_form_diff as form_diff
    validator = form_diff._default_validator_path()
    if not os.path.isfile(validator):
        fail("form-validate.py is missing: %s; nothing was written" % validator)
    staged = os.path.join(stage_dir, entry["ObjectDir"], "Ext", "Form.xml")
    staged_module = os.path.join(stage_dir, entry["ObjectDir"], "Ext",
                                 "Form", "Module.bsl")
    if not os.path.isfile(staged_module):
        staged_module = None
    errors = form_diff.get_form_validate_errors(
        staged, None, staged_module, validator_path=validator)
    if errors:
        fail("form-validate rejected %s: %s"
             % (entry["RelDescriptor"], errors[0]))


def _run_child_form_validator(stage_dir, entry):
    """form-validate over every staged own child form body (fail closed if absent)."""
    files = entry.get("Files") or {}
    bodies = [rel for rel in sorted(files)
              if rel.startswith("Forms/") and rel.endswith("/Ext/Form.xml")]
    if not bodies:
        return
    import _cfe_transfer_form_diff as form_diff
    validator = form_diff._default_validator_path()
    if not os.path.isfile(validator):
        fail("form-validate.py is missing: %s; nothing was written" % validator)
    for rel in bodies:
        staged = os.path.join(stage_dir, entry["ObjectDir"], *rel.split("/"))
        os.makedirs(os.path.dirname(staged), exist_ok=True)
        with open(staged, "wb") as handle:
            handle.write(files[rel])
        module_rel = rel[:-len("Ext/Form.xml")] + "Ext/Form/Module.bsl"
        staged_module = os.path.join(stage_dir, entry["ObjectDir"],
                                     *module_rel.split("/"))
        if module_rel in files:
            os.makedirs(os.path.dirname(staged_module), exist_ok=True)
            with open(staged_module, "wb") as handle:
                handle.write(files[module_rel])
        elif not os.path.isfile(staged_module):
            staged_module = None
        errors = form_diff.get_form_validate_errors(
            staged, None, staged_module, validator_path=validator)
        if errors:
            fail("form-validate rejected %s: %s" % (rel, errors[0]))


def _run_template_validator(stage_dir, entry):
    """Canonical gate: the accepted skd/mxl validators over a staged Template.xml.

    The validator is chosen from the payload manifest (``TemplateType`` for an
    own CommonTemplate, an explicit per-file manifest for child templates),
    never from the file name or the XML content.
    """
    manifest = entry.get("TemplateManifest") or {}
    if entry.get("Kind") != "CommonTemplate" and not manifest:
        # Child templates need an explicit per-file manifest; that pipeline is
        # a separate (not yet authorized) unit, so no name/type guessing here.
        return
    for rel in sorted(entry.get("Files") or {}):
        if rel != "Ext/Template.xml" and not rel.endswith("/Ext/Template.xml"):
            continue
        skill = manifest.get(rel)
        if skill is None:
            if rel == "Ext/Template.xml" and entry["Kind"] == "CommonTemplate":
                skill = ("skd" if entry.get("TemplateType")
                         == "DataCompositionSchema" else "mxl")
            else:
                fail("no template validation manifest for %s; nothing was "
                     "written" % rel)
        script = _template_validator(skill)
        if not os.path.isfile(script):
            fail("%s-validate.py is missing: %s; nothing was written"
                 % (skill, script))
        path = os.path.join(stage_dir, entry["ObjectDir"], *rel.split("/"))
        completed = subprocess.run(
            [sys.executable, "-B", script, "-TemplatePath", path],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace")
        if completed.returncode != 0:
            fail("%s-validate rejected the staged template %s: %s"
                 % (skill, rel,
                    (completed.stdout + completed.stderr).strip()))


def _run_xdto_validator(stage_dir, entry):
    """Canonical gate: the accepted xdto-validate port over a staged package."""
    if entry["Kind"] != "XDTOPackage":
        return
    for rel in sorted(entry.get("Files") or {}):
        if rel != "Ext/Package.bin":
            continue
        script = _xdto_validator()
        if not os.path.isfile(script):
            fail("xdto-validate.py is missing: %s; nothing was written"
                 % script)
        package = os.path.join(stage_dir, entry["ObjectDir"],
                               *rel.split("/"))
        completed = subprocess.run(
            [sys.executable, "-B", script, "-PackagePath", package,
             "-ConfigDir", stage_dir],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace")
        if completed.returncode != 0:
            fail("xdto-validate rejected the staged package %s: %s"
                 % (rel, (completed.stdout + completed.stderr).strip()))


def _run_validator(descriptor):
    validator = _validator("meta-validate")
    if not os.path.isfile(validator):
        fail("meta-validate.py is missing: %s" % validator)
    completed = subprocess.run([sys.executable, "-B", validator, "-ObjectPath",
                                descriptor], capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
    if completed.returncode != 0:
        fail("meta-validate rejected the staged descriptor: %s"
             % (completed.stdout + completed.stderr).strip())


def _stage_existing_owner_files(stage_dir, cfg_dir, journal, owner_rel):
    """Stage the existing payload of a modified owner for owner validation.

    A valid new child may live under an owner that already registers other
    forms; meta-validate resolves every registration against the staged tree, so
    the existing sibling descriptors/bodies/modules travel with the stage. A
    file already staged (the planned new child) is never overwritten.
    """
    object_rel = os.path.splitext(owner_rel)[0]
    source_root = os.path.join(cfg_dir, *object_rel.split("/"))
    if not os.path.isdir(source_root):
        return
    for root, dirs, files in os.walk(source_root):
        dirs.sort()
        for name in sorted(files):
            source = os.path.join(root, name)
            rel = os.path.relpath(source, cfg_dir).replace(os.sep, "/")
            target = os.path.join(stage_dir, *rel.split("/"))
            if os.path.exists(target):
                continue
            if journal is not None:
                data = _read(source, journal, cfg_dir)
            else:
                data = _read(source) if os.path.isfile(source) else None
            if data is None:
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as handle:
                handle.write(data)


def _run_owner_validators(stage_dir, entries, cfg_dir=None, journal=None):
    """meta-validate every owner descriptor the child plan modifies (PS stage)."""
    for rel in sorted({entry["OwnerFile"]["Rel"] for entry in entries
                       if entry.get("OwnerFile")}):
        if cfg_dir is not None:
            _stage_existing_owner_files(stage_dir, cfg_dir, journal, rel)
        _run_validator(os.path.join(stage_dir, *rel.split("/")))


def _read(path, journal=None, root=None):
    if journal is not None:
        import _cfe_transfer_bsl_context as bsl_context
        try:
            if root is not None:
                rel = os.path.relpath(os.path.abspath(path),
                                      os.path.abspath(root))
                path = bsl_context._safe_path(root, *rel.split(os.sep))
            return journal.read_bytes(path)
        except (bsl_context.ContextError, OSError) as exc:
            fail("cannot read source %s: %s" % (path, exc))
    with open(path, "rb") as handle:
        return handle.read()


def _read_required(path, journal=None, root=None):
    data = _read(path, journal, root)
    if data is None:
        fail("source disappeared while planning: %s" % path)
    return data


def _write_atomic(path, data, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if mode is None:
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            pass
        except OSError:
            raise
        else:
            if stat.S_ISREG(info.st_mode):
                mode = stat.S_IMODE(info.st_mode)
    handle, temporary = tempfile.mkstemp(prefix=".cfe-transfer-", dir=os.path.dirname(path))
    try:
        if mode is not None:
            fchmod = getattr(os, "fchmod", None)
            if fchmod is not None:
                fchmod(handle, mode)
            else:
                os.chmod(temporary, mode)
        with os.fdopen(handle, "wb") as stream:
            handle = None
            stream.write(data)
        os.replace(temporary, path)
    except BaseException:
        if handle is not None:
            try:
                os.close(handle)
            except OSError:
                pass
        try:
            os.remove(temporary)
        except OSError:
            pass
        raise


def _restore_backup(target, backup_path):
    info = os.lstat(backup_path)
    if not stat.S_ISREG(info.st_mode):
        raise OSError("backup is not a regular file: %s" % backup_path)
    _write_atomic(target, _read(backup_path), mode=stat.S_IMODE(info.st_mode))


def _register_child(config_bytes, child_tag, child_name):
    text = config_bytes.decode("utf-8-sig")
    eol = "\r\n" if "\r\n" in text else "\n"
    entry = "<%s>%s</%s>" % (child_tag, escape_text(child_name), child_tag)
    block = re.search(r"(?s)<ChildObjects\s*>.*?</ChildObjects>", text)
    if not block:
        empty = re.search(r"<ChildObjects\s*/>", text)
        if not empty:
            fail("Configuration.xml has no ChildObjects")
        replacement = "<ChildObjects>%s\t\t\t%s%s\t\t</ChildObjects>" % (
            eol, entry, eol)
        text = text[:empty.start()] + replacement + text[empty.end():]
        bom = b"\xef\xbb\xbf" if config_bytes.startswith(b"\xef\xbb\xbf") else b""
        return bom + text.encode("utf-8")
    existing = re.findall(r"<%s>([^<]*)</%s>" % (child_tag, child_tag), text)
    if any(value == escape_text(child_name) or value == child_name
           for value in existing):
        return config_bytes
    own_index = CHILD_ORDER.index(child_tag) if child_tag in CHILD_ORDER else -1
    anchor = None
    for match in re.finditer(r"(?m)^([ \t]*)<([A-Za-z]+)>[^<]*</\2>", text):
        if match.start() < block.start() or match.start() > block.end():
            continue
        other = match.group(2)
        other_index = CHILD_ORDER.index(other) if other in CHILD_ORDER else -1
        if own_index >= 0 and other_index > own_index:
            anchor = match
            break
    if anchor is not None:
        new_text = (text[:anchor.start()] + anchor.group(1) + entry + eol
                    + text[anchor.start():])
    else:
        close_at = text.rfind("</ChildObjects>", block.start(), block.end())
        new_text = text[:close_at] + "\t" + entry + eol + "\t\t" + text[close_at:]
    bom = b"\xef\xbb\xbf" if config_bytes.startswith(b"\xef\xbb\xbf") else b""
    return bom + new_text.encode("utf-8")


def escape_text(value):
    return (value.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def _target_name(prefix, name, cfg_names):
    stripped = remove_prefix(name, prefix)
    if stripped.lower() in cfg_names:
        return stripped, stripped
    if name.lower() in cfg_names:
        return name, name
    return stripped, None


def _parse_element(data):
    try:
        root = etree.fromstring(data)
    except Exception as exc:
        fail("descriptor is not well-formed XML: %s" % exc)
    return next((c for c in root if isinstance(c.tag, str)), None)


def _common_module_method_names(cfg_dir, target, journal):
    """Procedure names of a configuration CommonModule; absent module -> empty list."""
    import _cfe_transfer_bsl as bsl_module
    path = os.path.join(cfg_dir, "CommonModules", target, "Ext", "Module.bsl")
    lines = (bsl_module.read_bsl_lines(path, journal, cfg_dir)
             if journal is not None else bsl_module.read_bsl_lines(path))
    return list(bsl_module.proc_names(lines)) if lines else []


def _common_module_resolver(known_modules, prefix, cfg_pools, cfg_dir, journal,
                            root_provisional, root_bindings):
    """Per-plan state of an extension CommonModule referenced from written modules."""
    import _cfe_transfer_bsl as bsl_module
    canonical = {module_name.casefold(): module_name
                 for module_name in known_modules}
    cache = {}

    def resolve(name):
        # BSL identifiers are case-insensitive: the plan maps key the canonical
        # extension name, the call may spell it any way.
        canonical_name = canonical.get(name.casefold())
        if canonical_name is None:
            return None
        if canonical_name in cache:
            return cache[canonical_name]
        name = canonical_name
        root_id = "CommonModule.%s" % name
        provisional = (root_provisional or {}).get(root_id)
        binding = (root_bindings or {}).get(root_id)
        if provisional is not None:
            target = (provisional or {}).get("Target") or ""
            info = {"Mode": "provisional", "Target": target,
                    "MethodNames": None, "Status": "", "Reason": ""}
            if not target:
                info["Status"] = "MISSING"
                info["Reason"] = ("CommonModule.%s: the plan has no target"
                                  % name)
        elif binding:
            info = {"Mode": "binding", "Target": binding, "MethodNames":
                    _common_module_method_names(cfg_dir, binding, journal),
                    "Status": "", "Reason": ""}
        else:
            hits = bsl_module.find_names_in(cfg_pools.get("CommonModule", []),
                                            name, prefix)
            if not hits:
                info = {"Mode": "cfg", "Target": "", "MethodNames": None,
                        "Status": "MISSING",
                        "Reason": ("CommonModule.%s: the object is not in the "
                                   "configuration" % name)}
            elif len(hits) > 1 and hits[0].lower() != name.lower():
                info = {"Mode": "cfg", "Target": "", "MethodNames": None,
                        "Status": "AMBIG",
                        "Reason": ("CommonModule.%s: ambiguous target (%s)"
                                   % (name, ", ".join(hits)))}
            else:
                info = {"Mode": "cfg", "Target": hits[0],
                        "MethodNames": _common_module_method_names(
                            cfg_dir, hits[0], journal),
                        "Status": "", "Reason": ""}
        cache[canonical_name] = info
        return info

    return resolve


def _catalog_maps(ext_dir, cfg_dir, prefix, journal=None, root_own=None,
                  root_provisional=None, root_bindings=None):
    import _cfe_transfer_bsl_context as bsl_context
    try:
        import _cfe_transfer_check as check
        maps = check.root_reference_maps(
            ext_dir, cfg_dir, prefix, journal=journal, root_own=root_own,
            root_provisional=root_provisional, root_bindings=root_bindings)
    except (bsl_context.ContextError, OSError) as exc:
        if journal is not None:
            fail("catalog reference maps cannot be read: %s" % exc)
        return None
    except Exception:  # noqa: BLE001
        return None
    references = maps.get("references") or {}
    return {"object_targets": maps.get("object_targets"),
            "functional_options": maps.get("functional_options"),
            "enum_values": maps.get("enum_values"),
            "global_methods": maps.get("global_methods"),
            "references": references,
            "data_aliases": references.get("data_aliases") or {}}


def _semantic(data):
    """Descriptor bytes without identities: the only thing a re-run may compare."""
    try:
        root = etree.fromstring(data)
    except Exception:  # noqa: BLE001
        return data
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        for key in list(node.attrib):
            local = etree.QName(key).localname if isinstance(key, str) else key
            if local in ("uuid", "TypeId", "ValueId"):
                node.attrib.pop(key, None)
        if etree.QName(node.tag).localname in ("TypeId", "ValueId"):
            node.text = ""
    return etree.tostring(root)


def md_props_from_bytes(data):
    try:
        return etree.fromstring(data)
    except Exception:  # noqa: BLE001
        return None


def _props_of(root):
    if root is None:
        return None
    configuration = next((c for c in root if isinstance(c.tag, str)
                          and etree.QName(c.tag).localname == "Configuration"), None)
    if configuration is None:
        return None

    def prop(name):
        props = next((c for c in configuration if etree.QName(c.tag).localname == "Properties"), None)
        node = next((c for c in props if etree.QName(c.tag).localname == name), None) if props is not None else None
        return "".join(node.itertext()).strip() if node is not None else ""

    objects = []
    children = next((c for c in configuration if etree.QName(c.tag).localname == "ChildObjects"), None)
    if children is not None:
        for child in children:
            if isinstance(child.tag, str):
                objects.append({"Type": etree.QName(child.tag).localname,
                                "Name": (child.text or "").strip()})
    return {"Objects": objects, "Prefix": prop("NamePrefix")}


def _flat_uuid_target(kind, cfg_dir, cfg_props, registry_uuid, journal,
                      source_uuid):
    """Get-FlatTransferPlan uuid stage: one registered object with this uuid."""
    if not source_uuid:
        return None, None
    uuid = md.metadata_transfer_uuid(kind, source_uuid, registry_uuid)
    ids = []
    for obj in cfg_props.get("Objects") or ():
        directory = md.CHILD_TYPE_DIR.get(obj.get("Type"))
        if directory is None:
            continue
        path = os.path.join(cfg_dir, directory, obj["Name"] + ".xml")
        element = _first_element(path, journal,
                                 cfg_dir if journal is not None else None)
        if element is None:
            continue
        # PowerShell -eq on uuid strings is case-insensitive.
        if (element.get("uuid") or "").lower() == uuid.lower():
            ids.append((obj.get("Type"), obj["Name"]))
    if len(ids) > 1:
        fail("%s UUID %s collides in configuration" % (kind, uuid))
    if ids and ids[0][0] != kind:
        fail("%s UUID %s collides in configuration" % (kind, uuid))
    return uuid, (ids[0][1] if ids else None)


def _flat_taken(cfg_dir, directory, cfg_props, kind, journal):
    """Names taken by the registry, folders and descriptors of one flat kind."""
    taken = set()
    for obj in cfg_props.get("Objects") or ():
        if obj.get("Type") == kind:
            taken.add(obj["Name"].lower())
    folder = os.path.join(cfg_dir, directory)
    _guard_target_folder(cfg_dir, directory)
    try:
        entries = list(os.scandir(folder))
    except FileNotFoundError:
        return taken
    except OSError as exc:
        fail("cannot inspect %s folder: %s; nothing was written"
             % (directory, exc))
    for entry in entries:
        try:
            info = entry.stat(follow_symlinks=False)
        except OSError as exc:
            fail("cannot inspect %s: %s; nothing was written"
                 % (entry.path, exc))
        if stat.S_ISLNK(info.st_mode):
            fail("%s folder contains a symbolic link: %s; nothing was written"
                 % (directory, entry.path))
        if stat.S_ISDIR(info.st_mode) or entry.name.lower().endswith(".xml"):
            taken.add(entry.name[:-4].lower() if entry.name.lower()
                      .endswith(".xml") else entry.name.lower())
    return taken


def _flat_target(kind, prefix, name, cfg_pools):
    """Per-kind target resolution: no cross-kind name collisions, never a guess."""
    import _cfe_transfer_bsl as bsl
    candidates = bsl.find_names_in(cfg_pools.get(kind, []), name, prefix)
    if len(candidates) > 1:
        fail("%s %s matches several configuration objects: %s"
             % (kind, name, ", ".join(candidates)))
    if candidates:
        return candidates[0], candidates[0]
    return bsl.remove_prefix(name, prefix), None


def _configuration_version(cfg_dir, registry_bytes, journal):
    """Configuration.xml dump format, exactly as the plan's registry bytes carry it."""
    if registry_bytes is not None:
        try:
            return etree.fromstring(registry_bytes).get("version") or ""
        except Exception:  # noqa: BLE001
            return ""
    data = _read_required(os.path.join(cfg_dir, "Configuration.xml"), journal,
                          cfg_dir if journal is not None else None)
    try:
        return etree.fromstring(data).get("version") or ""
    except Exception:  # noqa: BLE001
        return ""


def build_plan(ext_dir, cfg_dir, name_filter, registry_bytes=None,
               journal=None, _enum_targets_override=None, _new_uuids=None):
    """Plan the batch, re-resolving Enum, CommonAttribute, CommonCommand and
    PaletteColor targets until they stop changing.

    Canonical `Initialize-RootTransfer` updates `rootProvisional` and re-plans
    whenever a plan target differs from the provisional one, guarded by the set
    of seen target signatures. Planning is read-only and deterministic, and the
    candidate/taken name sets are finite, so the loop ends at a fixed point or
    on a repeated signature (canonical MANUAL).
    """
    overrides = dict(_enum_targets_override or {})
    new_uuids = _new_uuids if _new_uuids is not None else {}
    seen = set()
    while True:
        plan, finals, provisionals = _build_plan_pass(
            ext_dir, cfg_dir, name_filter, registry_bytes, journal=journal,
            enum_targets_override=overrides, new_uuids=new_uuids)
        changes = {name: target for name, target in finals.items()
                   if provisionals.get(name) != target}
        if not changes:
            return plan
        signature = tuple(sorted(finals.items()))
        if signature in seen:
            fail("ambiguous targets for linked objects: %s; nothing was "
                 "written"
                 % ", ".join("%s.%s" % (kind, name)
                             for kind, name in sorted(finals)))
        seen.add(signature)
        overrides.update(finals)


def _build_plan_pass(ext_dir, cfg_dir, name_filter, registry_bytes=None,
                     journal=None, enum_targets_override=None,
                     new_uuids=None):
    _overlapping_roots(ext_dir, cfg_dir)
    xml_cache = {}

    def load_xml(path, required=False, root=None):
        if journal is not None and root is None:
            fail("internal: journaled descriptor read without a root: %s" % path)
        key = (path, root)
        if key not in xml_cache:
            data = _read(path, journal, root)
            if data is None:
                if required:
                    fail("source disappeared while planning: %s" % path)
                xml_cache[key] = (None, None)
            else:
                try:
                    parsed = etree.fromstring(data)
                except Exception:  # noqa: BLE001
                    xml_cache[key] = (data, None)
                else:
                    xml_cache[key] = (
                        data, next((c for c in parsed if isinstance(c.tag, str)),
                                   None))
        return xml_cache[key]

    ext_props = md_props_root(ext_dir, journal, ext_dir)
    if registry_bytes is not None:
        cfg_props = _props_of(md_props_from_bytes(registry_bytes))
    else:
        cfg_props = md_props_root(cfg_dir, journal, cfg_dir)
    if ext_props is None:
        fail("extension Configuration.xml not found: %s" % ext_dir)
    if cfg_props is None:
        fail("configuration Configuration.xml not found: %s" % cfg_dir)
    objects = []
    for obj in ext_props["Objects"]:
        if obj["Type"] == "Language":
            continue
        _safe_segment(obj["Name"], "extension object name")
        if name_filter and not _selected(obj, name_filter):
            continue
        objects.append(obj)
    import _cfe_transfer_child_plan as child_plan
    child_selections = child_plan.parse_selections(name_filter)
    if not objects and not child_selections:
        fail("-Name selects no object to transfer")
    cfg_pools = {}
    for obj in cfg_props["Objects"]:
        _safe_segment(obj["Name"], "configuration object name")
        cfg_pools.setdefault(obj["Type"], []).append(obj["Name"])
    cfg_by_lower = {}
    for obj in cfg_props["Objects"]:
        cfg_by_lower.setdefault(obj["Name"].lower(), obj)
    prefix = ext_props["Prefix"]
    registry_uuid = md.config_uuid_from_bytes(registry_bytes or b"")
    plan = []
    targets = {}
    # Plan-wide target context for Get-SkdTransferIssue: all selected own objects
    # are known before any payload is built, so a CommonTemplate may reference a
    # CommonModule from the same batch even when it is copied later.
    object_targets = {}
    own_kinds = ("CommonModule", "Catalog", "CommonTemplate", "CommonPicture",
                 "Bot", "WSReference", "Sequence", "WebService",
                 "HTTPService", "CommonForm", "Style", "StyleItem",
                 "SettingsStorage", "FilterCriterion", "DocumentJournal",
                 "ScheduledJob", "EventSubscription",
                 "DefinedType", "SessionParameter",
                 "FunctionalOptionsParameter", "FunctionalOption",
                 "Constant", "DocumentNumerator", "CommandGroup", "Enum",
                 "CommonAttribute", "CommonCommand", "XDTOPackage",
                 "PaletteColor", "Report", "DataProcessor", "Document",
                 "ExchangePlan", "ChartOfCharacteristicTypes",
                 "ChartOfAccounts", "ChartOfCalculationTypes",
                 "InformationRegister", "AccumulationRegister",
                 "AccountingRegister", "CalculationRegister",
                 "BusinessProcess", "Task", "Role", "Subsystem",
                 "ExternalDataSource", "IntegrationService")
    directories = {"CommonModule": "CommonModules", "Catalog": "Catalogs",
                   "CommonTemplate": "CommonTemplates",
                   "CommonPicture": "CommonPictures",
                   "StyleItem": "StyleItems",
                   "Bot": "Bots",
                   "WSReference": "WSReferences",
                   "Sequence": "Sequences",
                   "WebService": "WebServices",
                   "HTTPService": "HTTPServices",
                   "CommonForm": "CommonForms",
                   "Style": "Styles",
                   "SettingsStorage": "SettingsStorages",
                   "FilterCriterion": "FilterCriteria",
                   "DocumentJournal": "DocumentJournals",
                   "ScheduledJob": "ScheduledJobs",
                   "EventSubscription": "EventSubscriptions",
                   "DefinedType": "DefinedTypes",
                   "SessionParameter": "SessionParameters",
                   "FunctionalOptionsParameter":
                       "FunctionalOptionsParameters",
                   "FunctionalOption": "FunctionalOptions",
                   "Constant": "Constants",
                   "DocumentNumerator": "DocumentNumerators",
                   "CommandGroup": "CommandGroups", "Enum": "Enums",
                   "CommonAttribute": "CommonAttributes",
                   "CommonCommand": "CommonCommands",
                   "XDTOPackage": "XDTOPackages",
                   "PaletteColor": "PaletteColors",
                   "Report": "Reports",
                   "DataProcessor": "DataProcessors",
                   "Document": "Documents",
                   "ExchangePlan": "ExchangePlans",
                   "ChartOfCharacteristicTypes":
                       "ChartsOfCharacteristicTypes",
                   "ChartOfAccounts": "ChartsOfAccounts",
                   "ChartOfCalculationTypes": "ChartsOfCalculationTypes",
                   "InformationRegister": "InformationRegisters",
                   "AccumulationRegister": "AccumulationRegisters",
                   "AccountingRegister": "AccountingRegisters",
                   "CalculationRegister": "CalculationRegisters",
                   "BusinessProcess": "BusinessProcesses",
                   "Task": "Tasks", "Role": "Roles",
                   "Subsystem": "Subsystems",
                   "ExternalDataSource": "ExternalDataSources",
                   "IntegrationService": "IntegrationServices"}
    new_uuids = new_uuids if new_uuids is not None else {}
    import _cfe_transfer_bsl as _bsl_index
    import _cfe_transfer_form_diff as form_diff_mod
    import _cfe_transfer_settings as _transfer_settings
    _own_settings_cache = {}

    def _own_settings():
        """Project settings: dev prefixes and AddDevObjects (canonical defaults)."""
        if not _own_settings_cache:
            try:
                data = _transfer_settings.read_transfer_settings(
                    cfg_dir, journal=journal)
            except _transfer_settings.SettingsError as exc:
                fail("%s; nothing was written" % exc)
            _own_settings_cache["DevPrefix"] = tuple(data.get("DevPrefix") or ())
            _own_settings_cache["AddDevObjects"] = bool(
                (data.get("own") or {}).get("AddDevObjects", True))
        return (_own_settings_cache["DevPrefix"],
                _own_settings_cache["AddDevObjects"])

    commonattr_provisionals = {}
    command_provisionals = {}
    xdto_provisionals = {}
    palette_provisionals = {}
    styleitem_provisionals = {}
    bot_provisionals = {}
    wsreference_provisionals = {}
    sequence_provisionals = {}
    webservice_provisionals = {}
    httpservice_provisionals = {}
    commonform_provisionals = {}
    style_provisionals = {}
    settings_provisionals = {}
    filter_provisionals = {}
    journal_provisionals = {}
    structured_provisionals = {}
    structured_candidates = {}
    structured_known = {}
    structured_planned = {kind: set() for kind in STRUCTURED_KINDS}
    for obj in objects:
        kind, name = obj["Type"], obj["Name"]
        if kind not in own_kinds:
            continue
        template_manifest = None
        directory = directories[kind]
        rel_descriptor = "%s/%s.xml" % (directory, name)
        descriptor_path = os.path.join(ext_dir, rel_descriptor)
        element = (load_xml(descriptor_path, root=ext_dir)[1]
                   if os.path.isfile(descriptor_path) else None)
        if kind == "CommonPicture":
            target, already_name = _flat_target(kind, prefix, name, cfg_pools)
        elif kind == "StyleItem":
            override = (enum_targets_override or {}).get((kind, name))
            source_uuid = element.get("uuid") if element is not None else None
            _uuid, uid_target = _flat_uuid_target(
                kind, cfg_dir, cfg_props, registry_uuid, journal, source_uuid)
            if override:
                target, already_name = override, None
            elif uid_target is not None:
                target, already_name = uid_target, uid_target
            else:
                candidates = _bsl_index.find_names_in(
                    cfg_pools.get(kind, []), name, prefix)
                if candidates:
                    target, already_name = candidates[0], None
                else:
                    dev_prefixes, add_dev = _own_settings()
                    choice = form_diff_mod.get_target_name(
                        name, prefix,
                        _flat_taken(cfg_dir, directories[kind], cfg_props,
                                    kind, journal),
                        add_dev, dev_prefixes)
                    target, already_name = choice["Name"], None
        elif kind == "Bot":
            source_uuid = element.get("uuid") if element is not None else None
            _uuid, uid_target = _flat_uuid_target(
                kind, cfg_dir, cfg_props, registry_uuid, journal, source_uuid)
            override = (enum_targets_override or {}).get((kind, name))
            if uid_target is not None:
                target, already_name = uid_target, uid_target
            elif override:
                target, already_name = override, None
            else:
                candidates = _bsl_index.find_names_in(
                    cfg_pools.get(kind, []), name, prefix)
                if candidates:
                    target, already_name = candidates[0], None
                else:
                    dev_prefixes, add_dev = _own_settings()
                    choice = form_diff_mod.get_target_name(
                        name, prefix,
                        _flat_taken(cfg_dir, directories[kind], cfg_props,
                                    kind, journal),
                        add_dev, dev_prefixes)
                    target, already_name = choice["Name"], None
        elif kind == "WSReference":
            source_uuid = element.get("uuid") if element is not None else None
            _uuid, uid_target = _flat_uuid_target(
                kind, cfg_dir, cfg_props, registry_uuid, journal, source_uuid)
            override = (enum_targets_override or {}).get((kind, name))
            if uid_target is not None:
                target, already_name = uid_target, uid_target
            elif override:
                target, already_name = override, None
            else:
                candidates = _bsl_index.find_names_in(
                    cfg_pools.get(kind, []), name, prefix)
                if candidates:
                    target, already_name = candidates[0], None
                else:
                    dev_prefixes, add_dev = _own_settings()
                    choice = form_diff_mod.get_target_name(
                        name, prefix,
                        _flat_taken(cfg_dir, directories[kind], cfg_props,
                                    kind, journal),
                        add_dev, dev_prefixes)
                    target, already_name = choice["Name"], None
        elif kind == "Sequence":
            source_uuid = element.get("uuid") if element is not None else None
            _uuid, uid_target = _flat_uuid_target(
                kind, cfg_dir, cfg_props, registry_uuid, journal, source_uuid)
            override = (enum_targets_override or {}).get((kind, name))
            if uid_target is not None:
                target, already_name = uid_target, uid_target
            elif override:
                target, already_name = override, None
            else:
                candidates = _bsl_index.find_names_in(
                    cfg_pools.get(kind, []), name, prefix)
                if candidates:
                    target, already_name = candidates[0], None
                else:
                    dev_prefixes, add_dev = _own_settings()
                    choice = form_diff_mod.get_target_name(
                        name, prefix,
                        _flat_taken(cfg_dir, directories[kind], cfg_props,
                                    kind, journal),
                        add_dev, dev_prefixes)
                    target, already_name = choice["Name"], None
        elif kind == "WebService":
            source_uuid = element.get("uuid") if element is not None else None
            _uuid, uid_target = _flat_uuid_target(
                kind, cfg_dir, cfg_props, registry_uuid, journal, source_uuid)
            override = (enum_targets_override or {}).get((kind, name))
            if uid_target is not None:
                target, already_name = uid_target, uid_target
            elif override:
                target, already_name = override, None
            else:
                candidates = _bsl_index.find_names_in(
                    cfg_pools.get(kind, []), name, prefix)
                if candidates:
                    target, already_name = candidates[0], None
                else:
                    dev_prefixes, add_dev = _own_settings()
                    choice = form_diff_mod.get_target_name(
                        name, prefix,
                        _flat_taken(cfg_dir, directories[kind], cfg_props,
                                    kind, journal),
                        add_dev, dev_prefixes)
                    target, already_name = choice["Name"], None
        elif kind == "HTTPService":
            source_uuid = element.get("uuid") if element is not None else None
            _uuid, uid_target = _flat_uuid_target(
                kind, cfg_dir, cfg_props, registry_uuid, journal, source_uuid)
            override = (enum_targets_override or {}).get((kind, name))
            if uid_target is not None:
                target, already_name = uid_target, uid_target
            elif override:
                target, already_name = override, None
            else:
                candidates = _bsl_index.find_names_in(
                    cfg_pools.get(kind, []), name, prefix)
                if candidates:
                    target, already_name = candidates[0], None
                else:
                    dev_prefixes, add_dev = _own_settings()
                    choice = form_diff_mod.get_target_name(
                        name, prefix,
                        _flat_taken(cfg_dir, directories[kind], cfg_props,
                                    kind, journal),
                        add_dev, dev_prefixes)
                    target, already_name = choice["Name"], None
        elif kind == "CommonForm":
            source_uuid = element.get("uuid") if element is not None else None
            _uuid, uid_target = _flat_uuid_target(
                kind, cfg_dir, cfg_props, registry_uuid, journal, source_uuid)
            override = (enum_targets_override or {}).get((kind, name))
            if uid_target is not None:
                target, already_name = uid_target, uid_target
            elif override:
                target, already_name = override, None
            else:
                candidates = _bsl_index.find_names_in(
                    cfg_pools.get(kind, []), name, prefix)
                if candidates:
                    target, already_name = candidates[0], None
                else:
                    dev_prefixes, add_dev = _own_settings()
                    choice = form_diff_mod.get_target_name(
                        name, prefix,
                        _flat_taken(cfg_dir, directories[kind], cfg_props,
                                    kind, journal),
                        add_dev, dev_prefixes)
                    target, already_name = choice["Name"], None
        elif kind == "Style":
            source_uuid = element.get("uuid") if element is not None else None
            _uuid, uid_target = _flat_uuid_target(
                kind, cfg_dir, cfg_props, registry_uuid, journal, source_uuid)
            override = (enum_targets_override or {}).get((kind, name))
            if uid_target is not None:
                target, already_name = uid_target, uid_target
            elif override:
                target, already_name = override, None
            else:
                candidates = _bsl_index.find_names_in(
                    cfg_pools.get(kind, []), name, prefix)
                if candidates:
                    target, already_name = candidates[0], None
                else:
                    dev_prefixes, add_dev = _own_settings()
                    choice = form_diff_mod.get_target_name(
                        name, prefix,
                        _flat_taken(cfg_dir, directories[kind], cfg_props,
                                    kind, journal),
                        add_dev, dev_prefixes)
                    target, already_name = choice["Name"], None
        elif kind == "SettingsStorage":
            source_uuid = element.get("uuid") if element is not None else None
            _uuid, uid_target = _flat_uuid_target(
                kind, cfg_dir, cfg_props, registry_uuid, journal, source_uuid)
            override = (enum_targets_override or {}).get((kind, name))
            if uid_target is not None:
                target, already_name = uid_target, uid_target
            elif override:
                target, already_name = override, None
            else:
                candidates = _bsl_index.find_names_in(
                    cfg_pools.get(kind, []), name, prefix)
                if candidates:
                    target, already_name = candidates[0], None
                else:
                    dev_prefixes, add_dev = _own_settings()
                    choice = form_diff_mod.get_target_name(
                        name, prefix,
                        _flat_taken(cfg_dir, directories[kind], cfg_props,
                                    kind, journal),
                        add_dev, dev_prefixes)
                    target, already_name = choice["Name"], None
        elif kind == "FilterCriterion":
            source_uuid = element.get("uuid") if element is not None else None
            _uuid, uid_target = _flat_uuid_target(
                kind, cfg_dir, cfg_props, registry_uuid, journal, source_uuid)
            override = (enum_targets_override or {}).get((kind, name))
            if uid_target is not None:
                target, already_name = uid_target, uid_target
            elif override:
                target, already_name = override, None
            else:
                candidates = _bsl_index.find_names_in(
                    cfg_pools.get(kind, []), name, prefix)
                if candidates:
                    target, already_name = candidates[0], None
                else:
                    dev_prefixes, add_dev = _own_settings()
                    choice = form_diff_mod.get_target_name(
                        name, prefix,
                        _flat_taken(cfg_dir, directories[kind], cfg_props,
                                    kind, journal),
                        add_dev, dev_prefixes)
                    target, already_name = choice["Name"], None
        elif kind == "DocumentJournal":
            source_uuid = element.get("uuid") if element is not None else None
            _uuid, uid_target = _flat_uuid_target(
                kind, cfg_dir, cfg_props, registry_uuid, journal, source_uuid)
            override = (enum_targets_override or {}).get((kind, name))
            if uid_target is not None:
                target, already_name = uid_target, uid_target
            elif override:
                target, already_name = override, None
            else:
                candidates = _bsl_index.find_names_in(
                    cfg_pools.get(kind, []), name, prefix)
                if candidates:
                    target, already_name = candidates[0], None
                else:
                    dev_prefixes, add_dev = _own_settings()
                    choice = form_diff_mod.get_target_name(
                        name, prefix,
                        _flat_taken(cfg_dir, directories[kind], cfg_props,
                                    kind, journal),
                        add_dev, dev_prefixes)
                    target, already_name = choice["Name"], None
        elif kind == "CommonAttribute":
            source_uuid = element.get("uuid") if element is not None else None
            _uuid, uid_target = _flat_uuid_target(
                kind, cfg_dir, cfg_props, registry_uuid, journal, source_uuid)
            if uid_target is not None:
                target, already_name = uid_target, uid_target
            elif (enum_targets_override or {}).get((kind, name)):
                target, already_name = (enum_targets_override[(kind, name)],
                                        None)
            else:
                candidates = _bsl_index.find_names_in(
                    cfg_pools.get(kind, []), name, prefix)
                if candidates:
                    target, already_name = candidates[0], None
                else:
                    dev_prefixes, add_dev = _own_settings()
                    choice = form_diff_mod.get_target_name(
                        name, prefix,
                        _flat_taken(cfg_dir, directories[kind], cfg_props,
                                    kind, journal),
                        add_dev, dev_prefixes)
                    target = choice["Name"]
                    already_name = None
        elif kind == "XDTOPackage":
            override = (enum_targets_override or {}).get((kind, name))
            source_uuid = element.get("uuid") if element is not None else None
            _uuid, uid_target = _flat_uuid_target(
                kind, cfg_dir, cfg_props, registry_uuid, journal, source_uuid)
            if override:
                target, already_name = override, None
            elif uid_target is not None:
                target, already_name = uid_target, uid_target
            else:
                candidates = _bsl_index.find_names_in(
                    cfg_pools.get(kind, []), name, prefix)
                if candidates:
                    target, already_name = candidates[0], None
                else:
                    dev_prefixes, add_dev = _own_settings()
                    choice = form_diff_mod.get_target_name(
                        name, prefix,
                        _flat_taken(cfg_dir, directories[kind], cfg_props,
                                    kind, journal),
                        add_dev, dev_prefixes)
                    target, already_name = choice["Name"], None
        elif kind == "PaletteColor":
            override = (enum_targets_override or {}).get((kind, name))
            source_uuid = element.get("uuid") if element is not None else None
            _uuid, uid_target = _flat_uuid_target(
                kind, cfg_dir, cfg_props, registry_uuid, journal, source_uuid)
            if override:
                target, already_name = override, None
            elif uid_target is not None:
                target, already_name = uid_target, uid_target
            else:
                candidates = _bsl_index.find_names_in(
                    cfg_pools.get(kind, []), name, prefix)
                if candidates:
                    target, already_name = candidates[0], None
                else:
                    dev_prefixes, add_dev = _own_settings()
                    choice = form_diff_mod.get_target_name(
                        name, prefix,
                        _flat_taken(cfg_dir, directories[kind], cfg_props,
                                    kind, journal),
                        add_dev, dev_prefixes)
                    target, already_name = choice["Name"], None
        elif kind == "CommonCommand":
            override = (enum_targets_override or {}).get((kind, name))
            candidates = _bsl_index.find_names_in(cfg_pools.get(kind, []),
                                                  name, prefix)
            if override:
                target, already_name = override, None
            elif candidates:
                target, already_name = candidates[0], None
            else:
                dev_prefixes, add_dev = _own_settings()
                choice = form_diff_mod.get_target_name(
                    name, prefix,
                    _flat_taken(cfg_dir, directories[kind], cfg_props, kind,
                                journal),
                    add_dev, dev_prefixes)
                target, already_name = choice["Name"], None
        elif kind in STRUCTURED_KINDS:
            source_uuid = element.get("uuid") if element is not None else None
            _uuid, uid_target = _flat_uuid_target(
                kind, cfg_dir, cfg_props, registry_uuid, journal, source_uuid)
            candidates = _bsl_index.find_names_in(
                cfg_pools.get(kind, []), name, prefix)
            override = (enum_targets_override or {}).get((kind, name))
            if uid_target is not None:
                target, already_name = uid_target, uid_target
                structured_known[(kind, name)] = True
                structured_candidates[(kind, name)] = [uid_target]
            elif override and override in candidates:
                # The stable replan passes the previously chosen target: it is
                # evaluated first, so dependent projections see the final target
                # on the next pass instead of the first name candidate.
                target, already_name = override, None
                structured_candidates[(kind, name)] = (
                    [override] + [item for item in candidates
                                  if item != override])
            elif candidates:
                # Every name candidate is evaluated; the first one is only the
                # provisional target for the reference graph, never a pick.
                target, already_name = candidates[0], None
                structured_candidates[(kind, name)] = list(candidates)
            else:
                dev_prefixes, add_dev = _own_settings()
                taken = set(_flat_taken(cfg_dir, directories[kind], cfg_props,
                                        kind, journal))
                taken |= structured_planned[kind]
                choice = form_diff_mod.get_target_name(
                    name, prefix, taken, add_dev, dev_prefixes)
                if choice.get("Taken"):
                    fail("name taken in configuration (%s); nothing was "
                         "written" % choice.get("Note"))
                target, already_name = choice["Name"], None
            structured_planned[kind].add(target.lower())
        else:
            target, already_name = _target_name(prefix, name, cfg_by_lower)
        object_targets[(kind, name)] = {
            "Target": target, "Already": already_name,
            "Adopted": bool(element is not None and md.is_adopted(element))}
        if kind == "CommonAttribute":
            commonattr_provisionals[(kind, name)] = target
        if kind == "CommonCommand":
            command_provisionals[(kind, name)] = target
        if kind == "XDTOPackage":
            xdto_provisionals[(kind, name)] = target
        if kind == "PaletteColor":
            palette_provisionals[(kind, name)] = target
        if kind == "StyleItem":
            styleitem_provisionals[(kind, name)] = target
        if kind == "Bot":
            bot_provisionals[(kind, name)] = target
        if kind == "WSReference":
            wsreference_provisionals[(kind, name)] = target
        if kind == "Sequence":
            sequence_provisionals[(kind, name)] = target
        if kind == "WebService":
            webservice_provisionals[(kind, name)] = target
        if kind == "HTTPService":
            httpservice_provisionals[(kind, name)] = target
        if kind == "CommonForm":
            commonform_provisionals[(kind, name)] = target
        if kind == "Style":
            style_provisionals[(kind, name)] = target
        if kind == "SettingsStorage":
            settings_provisionals[(kind, name)] = target
        if kind == "FilterCriterion":
            filter_provisionals[(kind, name)] = target
        if kind == "DocumentJournal":
            journal_provisionals[(kind, name)] = target
        if kind in STRUCTURED_KINDS:
            structured_provisionals[(kind, name)] = target
    xdto_selected = [(obj["Name"],
                      object_targets[("XDTOPackage", obj["Name"])]["Target"])
                     for obj in objects if obj["Type"] == "XDTOPackage"]
    if xdto_selected:
        try:
            xdto_module.batch_check(
                ext_dir, cfg_props, cfg_dir,
                [item["Name"] for item in ext_props["Objects"]
                 if item["Type"] == "XDTOPackage"],
                xdto_selected, journal=journal)
        except xdto_module.XdtoRefusal as exc:
            fail(str(exc))
    root_own = {}
    root_source_ids = {}
    for (kind, name), info in sorted(object_targets.items()):
        object_id = "%s.%s" % (kind, name)
        root_source_ids[object_id] = True
        if not info["Adopted"]:
            root_own[object_id] = {"Name": name, "Type": kind}
    root_provisional = {
        object_id: {"Target": object_targets[(info["Type"], info["Name"])]["Target"]}
        for object_id, info in root_own.items()}
    root_bindings = {}
    pending_handlers = []
    import _cfe_transfer_bsl as bsl_index

    def _read_source(path):
        if journal is not None:
            return _read(path, journal, ext_dir)
        return _read(path) if os.path.isfile(path) else None

    # rootGlobalMethods: every non-borrowed extension CommonModule with
    # <Global>true</Global>, keyed by its own exported method spelling.
    global_index = {}
    for source in ext_props["Objects"]:
        if source["Type"] != "CommonModule":
            continue
        source_name = source["Name"]
        descriptor_bytes = _read_source(os.path.join(
            ext_dir, "CommonModules", source_name + ".xml"))
        if descriptor_bytes is None:
            continue
        try:
            element = next((child for child in etree.fromstring(descriptor_bytes)
                            if isinstance(child.tag, str)), None)
        except Exception:  # noqa: BLE001
            continue
        if element is None or md.is_adopted(element):
            continue
        properties = md.md_props(element)
        flag = md.md_prop(properties, "Global") if properties is not None else None
        if flag is None or "".join(flag.itertext()).strip().lower() != "true":
            continue
        module_bytes = _read_source(os.path.join(
            ext_dir, "CommonModules", source_name, "Ext", "Module.bsl"))
        if module_bytes is None:
            continue
        service = os.path.join(ext_dir, "CommonModules", source_name, "Ext",
                               "Module.bsl")
        lines = form_bsl.BslFile.from_bytes(service, module_bytes).lines
        for method in bsl_index.proc_names(lines):
            meta = bsl_index.get_method_safe(lines, method)
            if meta is None or not bsl_index.is_export(lines, meta):
                continue
            global_index.setdefault(method.casefold(), []).append(
                "CommonModule.%s" % source_name)

    # rootRegistrars: every source Document contributes register -> registrar ids,
    # regardless of selection (PS 6171). The source descriptor is read through the
    # journal and the DTD-safe parser; a broken source descriptor is a planning
    # failure, never silently skipped. PowerShell hashtables are case-insensitive,
    # so the register key and the owner check compare casefolded.
    root_registrars = {}
    all_source_ids_casefold = {("%s.%s" % (obj["Type"], obj["Name"])).casefold()
                               for obj in ext_props["Objects"]}
    for source in ext_props["Objects"]:
        if source["Type"] != "Document":
            continue
        descriptor_bytes = _read_source(os.path.join(
            ext_dir, "Documents", source["Name"] + ".xml"))
        if descriptor_bytes is None:
            # PS 6168/6174: an absent source descriptor leaves $ctx.Md.Props
            # empty, so the registrar block is skipped. The journal already
            # recorded the absence, so a later appearance is still refused.
            continue
        try:
            descriptor_root = flat._parse(descriptor_bytes,
                                          "source Document descriptor")
        except flat.FlatRefusal as exc:
            fail("%s; nothing was written" % exc)
        element = next((child for child in descriptor_root
                        if isinstance(child.tag, str)), None)
        properties = md.md_props(element) if element is not None else None
        records = md.md_prop(properties, "RegisterRecords") \
            if properties is not None else None
        if records is None:
            continue
        for reference in records:
            if not isinstance(reference.tag, str):
                continue
            value = "".join(reference.itertext()).strip()
            if value:
                root_registrars.setdefault(value.casefold(), []).append(
                    "Document.%s" % source["Name"])

    # Add-RegisterRegistrarCheck 5455-5484. The configuration registrar index is
    # built lazily, on the first recorder-subordinate register only: PS returns
    # before the index for Already entries and for an independent information
    # register, so an unrelated malformed configuration Document never blocks
    # them.
    registrar_index = []

    def _cfg_registrars():
        result = {}
        data = _read(os.path.join(cfg_dir, "Configuration.xml"), journal,
                     cfg_dir)
        if data is None:
            return result
        try:
            root = flat._parse(data, "configuration descriptor")
        except flat.FlatRefusal as exc:
            fail("%s; nothing was written" % exc)
        configuration = next((item for item in root
                              if isinstance(item.tag, str)), None)
        container = next((item for item in configuration
                          if isinstance(item.tag, str)
                          and md.local_name(item.tag) == "ChildObjects"),
                         None) if configuration is not None else None
        for child in container if container is not None else ():
            if not isinstance(child.tag, str):
                continue
            if md.local_name(child.tag) != "Document":
                continue
            document = "".join(child.itertext()).strip()
            if not document:
                continue
            rel = "Documents/%s.xml" % document
            data = _read(os.path.join(cfg_dir, *rel.split("/")), journal,
                         cfg_dir)
            if data is None:
                continue
            try:
                document_root = flat._parse(
                    data, "configuration Document descriptor")
            except flat.FlatRefusal as exc:
                fail("%s; nothing was written" % exc)
            element = next((item for item in document_root
                            if isinstance(item.tag, str)), None)
            properties = md.md_props(element) if element is not None else None
            records = md.md_prop(properties, "RegisterRecords") \
                if properties is not None else None
            for reference in (records if records is not None else ()):
                if not isinstance(reference.tag, str):
                    continue
                value = "".join(reference.itertext()).strip()
                if value:
                    result.setdefault(value.casefold(), []).append(rel)
        return result

    def _cfg_target_index():
        if not registrar_index:
            registrar_index.append(_cfg_registrars())
        return registrar_index[0]

    own_ids = []

    def _own_source_ids():
        """rootOwn for the registrar dependency: own source Documents only.

        A registrar is always a Document, so the index is limited to them; a
        missing descriptor is skipped (Get-ObjContext Exists false) and a
        malformed one fails, exactly as the canonical unguarded ``Load``.
        """
        if own_ids:
            return own_ids[0]
        result = set()
        for obj in ext_props["Objects"]:
            if obj["Type"] != "Document":
                continue
            object_id = "Document.%s" % obj["Name"]
            path = os.path.join(ext_dir, "Documents", obj["Name"] + ".xml")
            data = _read(path, journal, ext_dir)
            if data is None:
                continue
            try:
                root = flat._parse(data, "source Document descriptor")
            except flat.FlatRefusal as exc:
                fail("%s; nothing was written" % exc)
            element = next((item for item in root
                            if isinstance(item.tag, str)), None)
            if element is not None and md.is_adopted(element):
                continue
            result.add(object_id.casefold())
        own_ids.append(result)
        return result

    def _register_write_mode(name):
        """PS 5451-5452: md:Properties/md:WriteMode InnerText, raw, no trim."""
        path = os.path.join(ext_dir, "InformationRegisters", name + ".xml")
        data = _read(path, journal, ext_dir)
        if data is None:
            return ""
        try:
            root = flat._parse(data, "InformationRegister descriptor")
        except flat.FlatRefusal as exc:
            fail("%s; nothing was written" % exc)
        element = next((item for item in root
                        if isinstance(item.tag, str)), None)
        properties = md.md_props(element) if element is not None else None
        node = md.md_prop(properties, "WriteMode") \
            if properties is not None else None
        return node.xpath("string(.)") if node is not None else ""

    def registrar_check(kind, name, target):
        """Add-RegisterRegistrarCheck 5447-5484 for one planned register."""
        if kind not in REGISTER_KINDS:
            return None
        # 5448: only a plan that will write is checked; 5451-5453: an independent
        # information register has no registrar dependency.
        if kind == "InformationRegister" and _register_write_mode(
                name).casefold() != "recordersubordinate":
            return None
        target_id = "%s.%s" % (kind, target)
        found = _cfg_target_index().get(target_id.casefold())
        if found:
            rel = found[0]
            data = _read(os.path.join(cfg_dir, *rel.split("/")), journal,
                         cfg_dir)
            # The staged tree needs the actual configuration document, read
            # through the journal so a post-plan change is still verified.
            return {"ValidationFiles": [{"Rel": rel, "Bytes": data}]}
        registrars = sorted(root_registrars.get(
            ("%s.%s" % (kind, name)).casefold()) or [])
        provisional = {("%s.%s" % key).casefold()
                       for key in structured_provisionals}
        for registrar in registrars:
            if registrar.casefold() in provisional:
                # A planned registrar owns the link in this very transfer; the
                # staged descriptor check still verifies the projected link.
                return None
        own = _own_source_ids()
        pending = [registrar for registrar in registrars
                   if registrar.casefold() in own
                   and registrar.casefold() not in provisional]
        if pending:
            return {"Status": "WAITING",
                    "Reason": "waiting for %s to register movements in %s"
                              % (pending[0], "%s.%s" % (kind, name)),
                    "Dependency": pending[0]}
        if registrars:
            return {"Status": "WAITING",
                    "Reason": "%s needs a registrar: add it to RegisterRecords "
                              "of %s" % (target_id, ", ".join(registrars))}
        return {"Status": "MANUAL",
                "Reason": "%s has no registrar document; configure "
                          "RegisterRecords" % target_id}

    def _movements_ref(owner_id, register_name):
        register_kinds = []
        owner_key = owner_id.casefold()
        for kind in ("InformationRegister", "AccumulationRegister",
                     "AccountingRegister", "CalculationRegister"):
            ids = root_registrars.get(
                ("%s.%s" % (kind, register_name)).casefold()) or ()
            if owner_key in {value.casefold() for value in ids}:
                register_kinds.append(kind)
        if len(register_kinds) > 1:
            return {"Status": "MANUAL",
                    "Reason": "ambiguous register movement %s" % register_name}
        if not register_kinds:
            # PS 3489-3493 leaves a movement token it cannot attribute unchanged.
            return {}
        register_id = "%s.%s" % (register_kinds[0], register_name)
        if register_id.casefold() not in all_source_ids_casefold:
            # A configuration-only register is not a source object: the token is
            # not renamed (PS rootSourceIds gate).
            return {}
        resolved = md.resolve_md_reference(
            register_id, prefix, cfg_pools, cfg_dir, journal=journal,
            root=cfg_dir if journal is not None else None,
            root_own=root_own, root_provisional=root_provisional,
            root_bindings=root_bindings)
        if resolved.get("Status"):
            return {"Status": resolved["Status"],
                    "Reason": resolved.get("Reason") or "unresolved movement"}
        value = resolved.get("Value") or ""
        return {"Target": value.split(".", 1)[1] if "." in value else value}

    deferred_global = []
    current_global_owner = [None]

    def _global_call_ref(method_name):
        providers = global_index.get(method_name.casefold())
        if not providers:
            return None                 # unknown call: left unchanged
        deferred_global.append({"Method": method_name,
                                "Providers": list(providers),
                                "Owner": current_global_owner[0]})
        return True

    def _defer_handler(value):
        return {"Defer": True}

    style_first = {}
    style_self = set()
    current_style_deps = []
    style_sources = {}
    # PS rootSourceIds covers every extension object, not just the selection.
    for entry in ext_props["Objects"]:
        source_kind, source_name = entry["Type"], entry["Name"]
        if source_kind.casefold() in ("styleitem", "palettecolor"):
            style_sources[(source_kind.casefold(), source_name.casefold())] = (
                source_kind, source_name)
    enum_dev_prefixes, enum_add_dev_objects = _own_settings()
    # Canonical provisional pass: every Enum target is fixed before any
    # projection, so a reference to a same-batch enumeration resolves.
    enum_preplans = {}
    for _obj in objects:
        if _obj["Type"] != "Enum":
            continue
        try:
            enum_preplans[_obj["Name"]] = enum_module.preplan(
                ext_dir, cfg_dir, _obj["Name"], prefix, cfg_props, journal,
                registry_uuid, enum_dev_prefixes, enum_add_dev_objects,
                target_override=(enum_targets_override or {}).get(
                    ("Enum", _obj["Name"])))
        except enum_module.EnumRefusal as exc:
            fail("%s: %s; nothing was written" % (_obj["Name"], exc))

    _raw_catalog_maps = globals()["_catalog_maps"]

    def _maps_patched(*args, **kwargs):
        maps = _raw_catalog_maps(*args, **kwargs)
        if not maps:
            return maps
        object_targets = dict(maps.get("object_targets") or {})
        enum_values_map = dict(maps.get("enum_values") or {})
        for _enum_name, _pre in enum_preplans.items():
            _target = _pre["Target"]
            object_targets[("Enum", _enum_name.lower())] = _target
            _aliases = _pre["Aliases"]
            _alias_sources = {source.lower() for source in _aliases}
            for _value in _pre["Values"]:
                # Canonical provisional (a new enumeration) keeps value names;
                # a merged value referenced by its old name stays unresolved.
                if _pre["UuidMatch"] and _value.lower() in _alias_sources:
                    continue
                enum_values_map[(_enum_name.lower(), _value.lower())] = _value
            for _target_value in _aliases.values():
                enum_values_map[(_enum_name.lower(),
                                 _target_value.lower())] = _target_value
        maps["object_targets"] = object_targets
        maps["enum_values"] = enum_values_map
        return maps

    selected_own = {(obj["Type"], obj["Name"]) for obj in objects}
    current_style_source = [None]

    def _use_reference(value):
        """Convert-CatalogXml: FunctionalOptionsParameter Use items (not types)."""
        return md.resolve_md_reference(
            value, prefix, cfg_pools, cfg_dir, False,
            journal=journal, root=cfg_dir if journal is not None else None,
            root_own=root_own, root_provisional=root_provisional,
            root_bindings=root_bindings)

    def _source_reference(value):
        """Convert-CatalogXml: EventSubscription Source types, as_type resolution."""
        return md.resolve_md_reference(
            value, prefix, cfg_pools, cfg_dir, as_type=True,
            journal=journal, root=cfg_dir if journal is not None else None,
            root_own=root_own, root_provisional=root_provisional,
            root_bindings=root_bindings)

    def _commit_style_deps(kind, name, deps):
        """Commit the ordered chosen-attempt style dependencies of one object."""
        deps = list(deps or ())
        if not deps:
            return
        source_id = "%s.%s" % (kind, name)
        style_first[source_id] = deps[0]
        folded = source_id.casefold()
        if any(dep.casefold() == folded for dep in deps):
            style_self.add(source_id)

    def _style_reference(ref_kind, ref_name):
        """Resolve a style:/palette: leaf the way Convert-CatalogXml does."""
        found = style_sources.get((ref_kind.casefold(), ref_name.casefold()))
        if found is None:
            return None                 # outside the extension: value untouched
        source_kind, source_name = found
        if (source_kind, source_name) in selected_own:
            info = object_targets.get((source_kind, source_name))
            if info is None:
                return None
            if info["Already"] is None and current_style_source[0] is not None:
                current_style_deps.append(
                    "%s.%s" % (source_kind, source_name))
            return {"Target": info["Target"]}
        # An unselected own object resolves like any configuration reference:
        # pool name plus the descriptor existence check (PS 1624).
        resolved = md.resolve_md_reference(
            "%s.%s" % (source_kind, source_name), prefix, cfg_pools, cfg_dir,
            journal=journal, root=cfg_dir if journal is not None else None,
            root_own=root_own, root_provisional=root_provisional,
            root_bindings=root_bindings)
        if resolved.get("Status"):
            return {"Status": resolved["Status"],
                    "Reason": resolved.get("Reason") or "unresolved %s"
                              % ref_name}
        value = resolved.get("Value") or ""
        target = value.split(".", 1)[1] if "." in value else value
        if not target:
            return {"Status": "FAIL",
                    "Reason": "%s:%s cannot be resolved" % (ref_kind, ref_name)}
        return {"Target": target}

    cfg_version = None
    for obj in objects:
        kind, name = obj["Type"], obj["Name"]
        if kind not in own_kinds:
            fail("the transfer supports the own kinds %s; object kind %s "
                 "is not supported yet"
                 % (", ".join(sorted(own_kinds)), kind))
        if kind in STRUCTURED_KINDS:
            continue
        directory = directories[kind]
        rel_descriptor = "%s/%s.xml" % (directory, name)
        descriptor_path = _confined_source(ext_dir, rel_descriptor)
        descriptor_source, element = load_xml(descriptor_path, required=True,
                                              root=ext_dir)
        if element is None:
            fail("metadata object not found: %s" % descriptor_path)
        if md.is_adopted(element):
            fail("adopted %s is not transferred (own objects only)" % name)
        info = object_targets.get((kind, name))
        if info is None:
            fail("metadata object is not in the transfer plan: %s.%s" % (kind, name))
        target, already_name = info["Target"], info["Already"]
        _safe_segment(target, "target object name")
        if target.lower() in targets:
            fail("two extension objects converge on one target name: %s (%s, %s)"
                 % (target, targets[target.lower()], name))
        targets[target.lower()] = name
        files = {}
        module = None
        partial = False
        entry_warnings = []
        enum_force_write = False
        register_value = None
        enum_expected = {}
        projected_lines = None
        handler = None
        validation_files = None
        validation_watch = None
        template_type = None
        if kind in ("CommonModule", "Catalog", "CommonTemplate",
                    "ScheduledJob"):
            descriptor_root = (element.getparent() if element is not None
                               else None)
            descriptor_version = (descriptor_root.get("version") or ""
                                  if descriptor_root is not None else "")
            # PS checks ChildObjects presence (5498) before the dump version (5500).
            version_known = registry_bytes is None
            if registry_bytes is not None:
                try:
                    cfg_root = etree.fromstring(registry_bytes)
                except Exception:  # noqa: BLE001
                    cfg_root = None
                configuration = next(
                    (c for c in (cfg_root if cfg_root is not None else [])
                     if isinstance(c.tag, str)
                     and etree.QName(c.tag).localname == "Configuration"), None)
                version_known = configuration is not None and any(
                    isinstance(c.tag, str)
                    and etree.QName(c.tag).localname == "ChildObjects"
                    for c in configuration)
            if version_known and descriptor_version != _configuration_version(
                    cfg_dir, registry_bytes, journal):
                fail("%s: metadata dump formats differ; nothing was written"
                     % name)
        if kind == "CommonModule":
            import _cfe_transfer_bsl_context as bsl_context
            try:
                bsl_context._safe_path(ext_dir, directories[kind], name)
            except (bsl_context.ContextError, OSError) as exc:
                fail("own module path is unsafe: %s" % exc)
            base = os.path.join(ext_dir, directories[kind], name)
            try:
                inventory = flat._inventory(
                    kind, base, ext_dir, journal,
                    allow=re.compile(r"^Ext/Module\.bsl$"))
            except flat.FlatRefusal as exc:
                fail("%s: %s; nothing was written" % (name, exc))
            if "Ext/Module.bsl" not in inventory:
                fail("%s: missing module CommonModules/%s/Ext/Module.bsl; "
                     "nothing was written" % (name, name))
            module_rel = "CommonModules/%s/Ext/Module.bsl" % name
            module_path = os.path.join(ext_dir, *module_rel.split("/"))
            module = inventory["Ext/Module.bsl"]
            source_module = module_path
            if module is not None and source_module:
                try:
                    bsl_file = form_bsl.BslFile.from_bytes(source_module, module)
                except form_bsl.FormBslError as exc:
                    fail("own module %s cannot be read: %s" % (name, exc))
                maps = _maps_patched(ext_dir, cfg_dir, prefix, journal=journal,
                                     root_own=root_own,
                                     root_provisional=root_provisional,
                                     root_bindings=root_bindings)
                known_modules = {obj["Name"] for obj in ext_props["Objects"]
                                 if obj["Type"] == "CommonModule"}
                module_ref = _common_module_resolver(
                    known_modules, prefix, cfg_pools, cfg_dir, journal,
                    root_provisional, root_bindings)
                current_global_owner[0] = "CommonModule.%s" % name
                projected = root_module.root_projection(
                    bsl_file.lines, prefix, "CommonModule.%s" % name, target, {},
                    maps.get("object_targets"), maps.get("functional_options"),
                    maps.get("enum_values"), maps.get("global_methods"),
                    maps.get("references"), maps.get("data_aliases"),
                    common_module_ref=module_ref,
                    rename_declarations=False, rename_global_calls=False,
                    global_call_ref=_global_call_ref)
                if projected["Issue"]:
                    fail("%s: %s; nothing was written"
                         % (name, projected["Issue"]))
                projected_lines = projected["Lines"]
                if projected["Lines"] != bsl_file.lines:
                    module = bsl_file.render(projected["Lines"])
            descriptor = descriptor_source
            descriptor_text = descriptor.decode("utf-8-sig")
            descriptor_text = re.sub(
                r"(<Name>)[^<]*(</Name>)",
                lambda match: match.group(1) + escape_text(target) + match.group(2),
                descriptor_text, count=1)
            descriptor_bytes = descriptor_text.encode("utf-8")
            _parse_element(descriptor_bytes)
        else:
            existing_uuid = None
            if already_name is not None:
                current_path = os.path.join(cfg_dir, directory,
                                            already_name + ".xml")
                if journal is not None:
                    current_element = _first_element(current_path, journal,
                                                     cfg_dir)
                elif os.path.isfile(current_path):
                    current_element = _first_element(current_path)
                else:
                    current_element = None
                existing_uuid = (current_element.get("uuid")
                                 if current_element is not None else None)
            try:
                if kind == "Catalog":
                    maps = _maps_patched(ext_dir, cfg_dir, prefix,
                                         journal=journal, root_own=root_own,
                                         root_provisional=root_provisional,
                                         root_bindings=root_bindings)
                    known_modules = {obj["Name"] for obj in ext_props["Objects"]
                                     if obj["Type"] == "CommonModule"}
                    common_module_ref = _common_module_resolver(
                        known_modules, prefix, cfg_pools, cfg_dir, journal,
                        root_provisional, root_bindings)
                    descriptor_bytes, files = catalog.catalog_payload(
                        ext_dir, name, target, prefix, cfg_pools, cfg_dir, maps,
                        existing_uuid, registry_uuid, journal=journal,
                        root_own=root_own, root_provisional=root_provisional,
                        root_bindings=root_bindings,
                        common_module_ref=common_module_ref,
                        style_reference=_style_reference,
                        global_call_ref=_global_call_ref,
                        source_reference=_use_reference,
                        type_reference=_source_reference)
                elif kind == "CommonPicture":
                    if cfg_version is None:
                        cfg_version = _configuration_version(cfg_dir,
                                                             registry_bytes,
                                                             journal)
                    current_style_deps.clear()
                    current_style_source[0] = (kind, name)
                    payload = flat.flat_payload(
                        kind, ext_dir, name, target, registry_uuid, cfg_version,
                        journal=journal, style_reference=_style_reference)
                    current_style_source[0] = None
                    descriptor_bytes = payload["Descriptor"]
                    files = payload["Files"]
                    handler = payload.get("Handler")
                elif kind == "StyleItem":
                    if cfg_version is None:
                        cfg_version = _configuration_version(
                            cfg_dir, registry_bytes, journal)
                    directory = directories[kind]
                    source_uuid = (element.get("uuid")
                                   if element is not None else None)

                    def _style_payload(candidate_target):
                        current_style_deps.clear()
                        current_style_source[0] = ("StyleItem", name)
                        try:
                            payload = flat.flat_payload(
                                "StyleItem", ext_dir, name, candidate_target,
                                registry_uuid, cfg_version, journal=journal,
                                style_reference=_style_reference)
                        finally:
                            current_style_source[0] = None
                        payload["StyleDeps"] = list(current_style_deps)
                        return payload

                    _uuid, uid_target = _flat_uuid_target(
                        kind, cfg_dir, cfg_props, registry_uuid, journal,
                        source_uuid)
                    handler = None
                    if uid_target is not None:
                        payload = _style_payload(uid_target)
                        descriptor_bytes = payload["Descriptor"]
                        files = payload["Files"]
                        current_path = os.path.join(
                            cfg_dir, directory, uid_target + ".xml")
                        current_bytes = _read_required(current_path, journal,
                                                       cfg_dir)
                        if not _flat_equal(kind, current_bytes,
                                           descriptor_bytes):
                            fail("StyleItem descriptor differs: %s; nothing "
                                 "was written" % uid_target)
                        extras = _flat_extra_files(cfg_dir, directory,
                                                   uid_target, files, journal)
                        if extras:
                            fail("existing files differ: %s; nothing was "
                                 "written" % ", ".join(extras))
                        _commit_style_deps("StyleItem", name,
                                           payload.get("StyleDeps"))
                        target = uid_target
                        already_name = uid_target
                        already = True
                        partial = False
                        register_value = None
                        entry_warnings = []
                        enum_force_write = False
                        descriptor_bytes = current_bytes
                        files = {}
                    else:
                        matches = []
                        uncertain = []
                        for candidate in _bsl_index.find_names_in(
                                cfg_pools.get(kind, []), name, prefix):
                            current_path = os.path.join(
                                cfg_dir, directory, candidate + ".xml")
                            if journal is not None:
                                current_bytes = _read(current_path, journal,
                                                      cfg_dir)
                            else:
                                current_bytes = (
                                    (_read(current_path)
                                     if os.path.isfile(current_path)
                                     else None))
                            if current_bytes is None:
                                fail("missing descriptor %s/%s.xml; nothing "
                                     "was written" % (directory, candidate))
                            candidate_payload = _style_payload(candidate)
                            candidate_extras = _flat_extra_files(
                                cfg_dir, directory, candidate,
                                candidate_payload["Files"], journal)
                            if _flat_equal(kind, current_bytes,
                                           candidate_payload["Descriptor"]):
                                if candidate_extras:
                                    uncertain.append(candidate)
                                else:
                                    matches.append((candidate, current_bytes,
                                                    candidate_payload))
                        if len(matches) == 1 and not uncertain:
                            candidate, current_bytes, matched = matches[0]
                            _commit_style_deps("StyleItem", name,
                                               matched.get("StyleDeps"))
                            target = candidate
                            already_name = candidate
                            already = True
                            partial = False
                            register_value = None
                            entry_warnings = []
                            enum_force_write = False
                            descriptor_bytes = current_bytes
                            files = {}
                        elif matches or uncertain:
                            listed = ", ".join(
                                [item[0] for item in matches] + uncertain)
                            fail("check matching objects: %s; nothing was "
                                 "written" % listed)
                        else:
                            collision = _flat_unregistered_uuid(
                                cfg_dir, directory, kind, cfg_props,
                                registry_uuid, source_uuid, journal)
                            if collision is not None:
                                fail("StyleItem UUID %s exists in an "
                                     "unregistered descriptor; nothing was "
                                     "written" % collision)
                            dev_prefixes, add_dev = _own_settings()
                            choice = form_diff_mod.get_target_name(
                                name, prefix,
                                _flat_taken(cfg_dir, directory, cfg_props,
                                            kind, journal),
                                add_dev, dev_prefixes)
                            if choice.get("Taken"):
                                fail("name taken in configuration (%s); "
                                     "nothing was written"
                                     % choice.get("Note"))
                            target = choice["Name"]
                            payload = _style_payload(target)
                            _commit_style_deps("StyleItem", name,
                                               payload.get("StyleDeps"))
                            descriptor_bytes = payload["Descriptor"]
                            files = payload["Files"]
                            already_name = None
                            already = False
                            partial = False
                            register_value = target
                            entry_warnings = []
                            enum_force_write = True
                elif kind == "Bot":
                    if cfg_version is None:
                        cfg_version = _configuration_version(
                            cfg_dir, registry_bytes, journal)
                    directory = directories[kind]
                    source_uuid = (element.get("uuid")
                                   if element is not None else None)
                    maps = _maps_patched(ext_dir, cfg_dir, prefix,
                                         journal=journal, root_own=root_own,
                                         root_provisional=root_provisional,
                                         root_bindings=root_bindings)
                    known_modules = {obj["Name"] for obj in ext_props["Objects"]
                                     if obj["Type"] == "CommonModule"}
                    module_ref = _common_module_resolver(
                        known_modules, prefix, cfg_pools, cfg_dir, journal,
                        root_provisional, root_bindings)

                    def _bot_module(rel, data, candidate_target):
                        service = os.path.join(ext_dir, directory, name,
                                               *rel.split("/"))
                        bsl_file = form_bsl.BslFile.from_bytes(service, data)
                        current_global_owner[0] = "Bot.%s" % name
                        projected = root_module.root_projection(
                            bsl_file.lines, prefix, "Bot.%s" % name,
                            candidate_target, {},
                            maps.get("object_targets"),
                            maps.get("functional_options"),
                            maps.get("enum_values"),
                            maps.get("global_methods"),
                            maps.get("references"),
                            maps.get("data_aliases"),
                            common_module_ref=module_ref,
                            rename_declarations=False,
                            rename_global_calls=False,
                            global_call_ref=_global_call_ref,
                            shadow_locals=True)
                        if projected["Issue"]:
                            fail("%s: %s; nothing was written"
                                 % (name, projected["Issue"]))
                        if projected["Lines"] != bsl_file.lines:
                            return bsl_file.render(projected["Lines"])
                        return data

                    def _bot_payload(candidate_target):
                        payload = flat.flat_payload(
                            "Bot", ext_dir, name, candidate_target,
                            registry_uuid, cfg_version, journal=journal,
                            style_reference=_style_reference,
                            source_reference=_use_reference,
                            type_reference=_source_reference)
                        if "Ext/Module.bsl" in payload["Files"]:
                            payload["Files"]["Ext/Module.bsl"] = _bot_module(
                                "Ext/Module.bsl",
                                payload["Files"]["Ext/Module.bsl"],
                                candidate_target)
                        return payload

                    def _bot_files(candidate, payload):
                        missing = []
                        differing = []
                        for rel, data in sorted(payload["Files"].items()):
                            path = os.path.join(cfg_dir, directory, candidate,
                                                *rel.split("/"))
                            if journal is not None:
                                current = _read(path, journal, cfg_dir)
                            else:
                                current = (_read(path)
                                           if os.path.isfile(path) else None)
                            if current is None:
                                missing.append(rel)
                            elif rel.endswith(".bsl"):
                                if not _same_bsl_code(path, data, current):
                                    differing.append(rel)
                            elif current != data:
                                differing.append(rel)
                        extras = _flat_extra_files(
                            cfg_dir, directory, candidate, payload["Files"],
                            journal)
                        return missing, differing, extras

                    _uuid, uid_target = _flat_uuid_target(
                        kind, cfg_dir, cfg_props, registry_uuid, journal,
                        source_uuid)
                    handler = None
                    # The documented override is preplan-only (build_plan's
                    # fixed point): a registered target is a uuid identity.
                    # A new/name-matched target must never read cfg here.
                    if uid_target is not None:
                        candidate = uid_target
                        payload = _bot_payload(candidate)
                        descriptor_bytes = payload["Descriptor"]
                        files = payload["Files"]
                        current_path = os.path.join(cfg_dir, directory,
                                                    candidate + ".xml")
                        current_bytes = _read_required(current_path, journal,
                                                       cfg_dir)
                        if not _flat_equal(kind, current_bytes,
                                           descriptor_bytes):
                            fail("Bot descriptor differs: %s; nothing was "
                                 "written" % candidate)
                        missing, differing, extras = _bot_files(candidate,
                                                                payload)
                        if extras or differing:
                            fail("existing files differ: %s; nothing was "
                                 "written"
                                 % ", ".join(sorted(extras + differing)))
                        target = candidate
                        already_name = candidate
                        already = True
                        register_value = None
                        entry_warnings = []
                        enum_force_write = False
                        descriptor_bytes = current_bytes
                        if missing:
                            partial = True
                            files = {rel: files[rel] for rel in missing}
                        else:
                            partial = False
                            files = {}
                    else:
                        matches = []
                        uncertain = []
                        for candidate in _bsl_index.find_names_in(
                                cfg_pools.get(kind, []), name, prefix):
                            current_path = os.path.join(
                                cfg_dir, directory, candidate + ".xml")
                            if journal is not None:
                                current_bytes = _read(current_path, journal,
                                                      cfg_dir)
                            else:
                                current_bytes = (
                                    (_read(current_path)
                                     if os.path.isfile(current_path)
                                     else None))
                            if current_bytes is None:
                                fail("missing descriptor %s/%s.xml; nothing "
                                     "was written" % (directory, candidate))
                            candidate_payload = _bot_payload(candidate)
                            missing, differing, extras = _bot_files(
                                candidate, candidate_payload)
                            if _flat_equal(kind, current_bytes,
                                           candidate_payload["Descriptor"]):
                                if extras or differing or missing:
                                    uncertain.append(candidate)
                                else:
                                    matches.append((candidate, current_bytes,
                                                    candidate_payload,
                                                    missing))
                        if len(matches) == 1 and not uncertain:
                            candidate, current_bytes, matched, missing = \
                                matches[0]
                            target = candidate
                            already_name = candidate
                            already = True
                            register_value = None
                            entry_warnings = []
                            enum_force_write = False
                            descriptor_bytes = current_bytes
                            if missing:
                                partial = True
                                files = {rel: matched["Files"][rel]
                                         for rel in missing}
                            else:
                                partial = False
                                files = {}
                        elif matches or uncertain:
                            listed = ", ".join(
                                [item[0] for item in matches] + uncertain)
                            fail("check matching objects: %s; nothing was "
                                 "written" % listed)
                        else:
                            collision = _flat_unregistered_uuid(
                                cfg_dir, directory, kind, cfg_props,
                                registry_uuid, source_uuid, journal)
                            if collision is not None:
                                fail("Bot UUID %s exists in an unregistered "
                                     "descriptor; nothing was written"
                                     % collision)
                            dev_prefixes, add_dev = _own_settings()
                            choice = form_diff_mod.get_target_name(
                                name, prefix,
                                _flat_taken(cfg_dir, directory, cfg_props,
                                            kind, journal),
                                add_dev, dev_prefixes)
                            if choice.get("Taken"):
                                fail("name taken in configuration (%s); "
                                     "nothing was written"
                                     % choice.get("Note"))
                            target = choice["Name"]
                            payload = _bot_payload(target)
                            descriptor_bytes = payload["Descriptor"]
                            files = payload["Files"]
                            already_name = None
                            already = False
                            partial = False
                            register_value = target
                            entry_warnings = []
                            enum_force_write = True
                elif kind == "WSReference":
                    if cfg_version is None:
                        cfg_version = _configuration_version(
                            cfg_dir, registry_bytes, journal)
                    directory = directories[kind]
                    source_uuid = (element.get("uuid")
                                   if element is not None else None)

                    def _ws_payload(candidate_target):
                        return flat.flat_payload(
                            "WSReference", ext_dir, name, candidate_target,
                            registry_uuid, cfg_version, journal=journal,
                            style_reference=_style_reference,
                            source_reference=_use_reference,
                            type_reference=_source_reference)

                    def _ws_files(candidate, payload):
                        missing = []
                        differing = []
                        for rel, data in sorted(payload["Files"].items()):
                            path = os.path.join(cfg_dir, directory, candidate,
                                                *rel.split("/"))
                            if journal is not None:
                                current = _read(path, journal, cfg_dir)
                            else:
                                current = (_read(path)
                                           if os.path.isfile(path) else None)
                            if current is None:
                                missing.append(rel)
                            elif current != data:
                                differing.append(rel)
                        extras = _flat_extra_files(
                            cfg_dir, directory, candidate, payload["Files"],
                            journal)
                        return missing, differing, extras

                    _uuid, uid_target = _flat_uuid_target(
                        kind, cfg_dir, cfg_props, registry_uuid, journal,
                        source_uuid)
                    handler = None
                    if uid_target is not None:
                        candidate = uid_target
                        payload = _ws_payload(candidate)
                        descriptor_bytes = payload["Descriptor"]
                        files = payload["Files"]
                        current_path = os.path.join(cfg_dir, directory,
                                                    candidate + ".xml")
                        current_bytes = _read_required(current_path, journal,
                                                       cfg_dir)
                        if not _flat_equal(kind, current_bytes,
                                           descriptor_bytes):
                            fail("WSReference descriptor differs: %s; nothing "
                                 "was written" % candidate)
                        missing, differing, extras = _ws_files(candidate,
                                                               payload)
                        if extras or differing:
                            fail("existing files differ: %s; nothing was "
                                 "written"
                                 % ", ".join(sorted(extras + differing)))
                        target = candidate
                        already_name = candidate
                        already = True
                        register_value = None
                        entry_warnings = []
                        enum_force_write = False
                        descriptor_bytes = current_bytes
                        if missing:
                            partial = True
                            files = {rel: files[rel] for rel in missing}
                        else:
                            partial = False
                            files = {}
                    else:
                        matches = []
                        uncertain = []
                        for candidate in _bsl_index.find_names_in(
                                cfg_pools.get(kind, []), name, prefix):
                            current_path = os.path.join(
                                cfg_dir, directory, candidate + ".xml")
                            if journal is not None:
                                current_bytes = _read(current_path, journal,
                                                      cfg_dir)
                            else:
                                current_bytes = (
                                    (_read(current_path)
                                     if os.path.isfile(current_path)
                                     else None))
                            if current_bytes is None:
                                fail("missing descriptor %s/%s.xml; nothing "
                                     "was written" % (directory, candidate))
                            candidate_payload = _ws_payload(candidate)
                            missing, differing, extras = _ws_files(
                                candidate, candidate_payload)
                            if _flat_equal(kind, current_bytes,
                                           candidate_payload["Descriptor"]):
                                if extras or differing or missing:
                                    uncertain.append(candidate)
                                else:
                                    matches.append((candidate, current_bytes,
                                                    candidate_payload,
                                                    missing))
                        if len(matches) == 1 and not uncertain:
                            candidate, current_bytes, matched, missing = \
                                matches[0]
                            target = candidate
                            already_name = candidate
                            already = True
                            register_value = None
                            entry_warnings = []
                            enum_force_write = False
                            descriptor_bytes = current_bytes
                            if missing:
                                partial = True
                                files = {rel: matched["Files"][rel]
                                         for rel in missing}
                            else:
                                partial = False
                                files = {}
                        elif matches or uncertain:
                            listed = ", ".join(
                                [item[0] for item in matches] + uncertain)
                            fail("check matching objects: %s; nothing was "
                                 "written" % listed)
                        else:
                            collision = _flat_unregistered_uuid(
                                cfg_dir, directory, kind, cfg_props,
                                registry_uuid, source_uuid, journal)
                            if collision is not None:
                                fail("WSReference UUID %s exists in an "
                                     "unregistered descriptor; nothing was "
                                     "written" % collision)
                            dev_prefixes, add_dev = _own_settings()
                            choice = form_diff_mod.get_target_name(
                                name, prefix,
                                _flat_taken(cfg_dir, directory, cfg_props,
                                            kind, journal),
                                add_dev, dev_prefixes)
                            if choice.get("Taken"):
                                fail("name taken in configuration (%s); "
                                     "nothing was written"
                                     % choice.get("Note"))
                            target = choice["Name"]
                            payload = _ws_payload(target)
                            descriptor_bytes = payload["Descriptor"]
                            files = payload["Files"]
                            already_name = None
                            already = False
                            partial = False
                            register_value = target
                            entry_warnings = []
                            enum_force_write = True
                elif kind == "Sequence":
                    if cfg_version is None:
                        cfg_version = _configuration_version(
                            cfg_dir, registry_bytes, journal)
                    directory = directories[kind]
                    source_uuid = (element.get("uuid")
                                   if element is not None else None)
                    maps = _maps_patched(ext_dir, cfg_dir, prefix,
                                         journal=journal, root_own=root_own,
                                         root_provisional=root_provisional,
                                         root_bindings=root_bindings)
                    known_modules = {obj["Name"] for obj in ext_props["Objects"]
                                     if obj["Type"] == "CommonModule"}
                    module_ref = _common_module_resolver(
                        known_modules, prefix, cfg_pools, cfg_dir, journal,
                        root_provisional, root_bindings)
                    # Canonical rootOwn: an unselected own object is unbound
                    # (WAITING), never resolved against the configuration.
                    seq_targets = dict(maps.get("object_targets") or {})
                    selected_ids = set(object_targets)
                    for source_obj in ext_props["Objects"]:
                        if source_obj["Type"] != "Sequence":
                            continue
                        if ("Sequence", source_obj["Name"]) in selected_ids:
                            continue
                        key = ("Sequence", source_obj["Name"].lower())
                        seq_targets[key] = "WAITING"
                    maps["object_targets"] = seq_targets

                    def _sequence_module(rel, data, candidate_target):
                        service = os.path.join(ext_dir, directory, name,
                                               *rel.split("/"))
                        bsl_file = form_bsl.BslFile.from_bytes(service, data)
                        current_global_owner[0] = "Sequence.%s" % name
                        projected = root_module.root_projection(
                            bsl_file.lines, prefix, "Sequence.%s" % name,
                            candidate_target, {},
                            maps.get("object_targets"),
                            maps.get("functional_options"),
                            maps.get("enum_values"),
                            maps.get("global_methods"),
                            maps.get("references"),
                            maps.get("data_aliases"),
                            common_module_ref=module_ref,
                            rename_declarations=False,
                            rename_global_calls=False,
                            global_call_ref=_global_call_ref,
                            shadow_locals=True)
                        if projected["Issue"]:
                            fail("%s: %s; nothing was written"
                                 % (name, projected["Issue"]))
                        if projected["Lines"] != bsl_file.lines:
                            return bsl_file.render(projected["Lines"])
                        return data

                    def _sequence_payload(candidate_target):
                        payload = flat.flat_payload(
                            "Sequence", ext_dir, name, candidate_target,
                            registry_uuid, cfg_version, journal=journal,
                            style_reference=_style_reference,
                            source_reference=_use_reference,
                            type_reference=_source_reference)
                        if "Ext/RecordSetModule.bsl" in payload["Files"]:
                            payload["Files"]["Ext/RecordSetModule.bsl"] = \
                                _sequence_module(
                                    "Ext/RecordSetModule.bsl",
                                    payload["Files"]["Ext/RecordSetModule.bsl"],
                                    candidate_target)
                        return payload

                    def _sequence_files(candidate, payload):
                        missing = []
                        differing = []
                        for rel, data in sorted(payload["Files"].items()):
                            path = os.path.join(cfg_dir, directory, candidate,
                                                *rel.split("/"))
                            if journal is not None:
                                current = _read(path, journal, cfg_dir)
                            else:
                                current = (_read(path)
                                           if os.path.isfile(path) else None)
                            if current is None:
                                missing.append(rel)
                            elif rel.endswith(".bsl"):
                                if not _same_bsl_code(path, data, current):
                                    differing.append(rel)
                            elif current != data:
                                differing.append(rel)
                        extras = _flat_extra_files(
                            cfg_dir, directory, candidate, payload["Files"],
                            journal)
                        return missing, differing, extras

                    _uuid, uid_target = _flat_uuid_target(
                        kind, cfg_dir, cfg_props, registry_uuid, journal,
                        source_uuid)
                    handler = None
                    if uid_target is not None:
                        candidate = uid_target
                        payload = _sequence_payload(candidate)
                        descriptor_bytes = payload["Descriptor"]
                        files = payload["Files"]
                        current_path = os.path.join(cfg_dir, directory,
                                                    candidate + ".xml")
                        current_bytes = _read_required(current_path, journal,
                                                       cfg_dir)
                        if not _flat_equal(kind, current_bytes,
                                           descriptor_bytes):
                            fail("Sequence descriptor differs: %s; nothing "
                                 "was written" % candidate)
                        missing, differing, extras = _sequence_files(
                            candidate, payload)
                        if extras or differing:
                            fail("existing files differ: %s; nothing was "
                                 "written"
                                 % ", ".join(sorted(extras + differing)))
                        target = candidate
                        already_name = candidate
                        already = True
                        register_value = None
                        entry_warnings = []
                        enum_force_write = False
                        descriptor_bytes = current_bytes
                        if missing:
                            partial = True
                            files = {rel: files[rel] for rel in missing}
                        else:
                            partial = False
                            files = {}
                    else:
                        matches = []
                        uncertain = []
                        for candidate in _bsl_index.find_names_in(
                                cfg_pools.get(kind, []), name, prefix):
                            current_path = os.path.join(
                                cfg_dir, directory, candidate + ".xml")
                            if journal is not None:
                                current_bytes = _read(current_path, journal,
                                                      cfg_dir)
                            else:
                                current_bytes = (
                                    (_read(current_path)
                                     if os.path.isfile(current_path)
                                     else None))
                            if current_bytes is None:
                                fail("missing descriptor %s/%s.xml; nothing "
                                     "was written" % (directory, candidate))
                            candidate_payload = _sequence_payload(candidate)
                            missing, differing, extras = _sequence_files(
                                candidate, candidate_payload)
                            if _flat_equal(kind, current_bytes,
                                           candidate_payload["Descriptor"]):
                                if extras or differing or missing:
                                    uncertain.append(candidate)
                                else:
                                    matches.append((candidate, current_bytes,
                                                    candidate_payload,
                                                    missing))
                        if len(matches) == 1 and not uncertain:
                            candidate, current_bytes, matched, missing = \
                                matches[0]
                            target = candidate
                            already_name = candidate
                            already = True
                            register_value = None
                            entry_warnings = []
                            enum_force_write = False
                            descriptor_bytes = current_bytes
                            if missing:
                                partial = True
                                files = {rel: matched["Files"][rel]
                                         for rel in missing}
                            else:
                                partial = False
                                files = {}
                        elif matches or uncertain:
                            listed = ", ".join(
                                [item[0] for item in matches] + uncertain)
                            fail("check matching objects: %s; nothing was "
                                 "written" % listed)
                        else:
                            collision = _flat_unregistered_uuid(
                                cfg_dir, directory, kind, cfg_props,
                                registry_uuid, source_uuid, journal)
                            if collision is not None:
                                fail("Sequence UUID %s exists in an "
                                     "unregistered descriptor; nothing was "
                                     "written" % collision)
                            dev_prefixes, add_dev = _own_settings()
                            choice = form_diff_mod.get_target_name(
                                name, prefix,
                                _flat_taken(cfg_dir, directory, cfg_props,
                                            kind, journal),
                                add_dev, dev_prefixes)
                            if choice.get("Taken"):
                                fail("name taken in configuration (%s); "
                                     "nothing was written"
                                     % choice.get("Note"))
                            target = choice["Name"]
                            payload = _sequence_payload(target)
                            descriptor_bytes = payload["Descriptor"]
                            files = payload["Files"]
                            already_name = None
                            already = False
                            partial = False
                            register_value = target
                            entry_warnings = [
                                "Sequence.%s -> Sequence.%s — migrate stored "
                                "data before removing the extension"
                                % (name, target)]
                            enum_force_write = True
                elif kind in ("Role", "Subsystem", "ExternalDataSource",
                              "IntegrationService"):
                    if cfg_version is None:
                        cfg_version = _configuration_version(
                            cfg_dir, registry_bytes, journal)
                    directory = directories[kind]
                    source_uuid = (element.get("uuid")
                                   if element is not None else None)

                    def _flat_module(candidate_target, _kind=kind):
                        maps = _maps_patched(
                            ext_dir, cfg_dir, prefix, journal=journal,
                            root_own=root_own,
                            root_provisional=root_provisional,
                            root_bindings=root_bindings)
                        known_modules = {obj["Name"]
                                         for obj in ext_props["Objects"]
                                         if obj["Type"] == "CommonModule"}
                        module_ref = _common_module_resolver(
                            known_modules, prefix, cfg_pools, cfg_dir, journal,
                            root_provisional, root_bindings)

                        def project(rel, lines):
                            current_global_owner[0] = "%s.%s" % (_kind, name)
                            projected = root_module.root_projection(
                                lines, prefix, "%s.%s" % (_kind, name),
                                candidate_target, {},
                                maps.get("object_targets"),
                                maps.get("functional_options"),
                                maps.get("enum_values"),
                                maps.get("global_methods"),
                                maps.get("references"),
                                maps.get("data_aliases"),
                                common_module_ref=module_ref,
                                rename_declarations=False,
                                rename_global_calls=False,
                                global_call_ref=_global_call_ref,
                                shadow_locals=True)
                            if projected["Issue"]:
                                fail("%s: %s; nothing was written"
                                     % (name, projected["Issue"]))
                            return projected["Lines"]
                        return project

                    def _flat_object_payload(candidate_target, _kind=kind):
                        context_maps = _maps_patched(
                            ext_dir, cfg_dir, prefix, journal=journal,
                            root_own=root_own,
                            root_provisional=root_provisional,
                            root_bindings=root_bindings)
                        known_modules = {obj["Name"]
                                         for obj in ext_props["Objects"]
                                         if obj["Type"] == "CommonModule"}
                        module_ref = _common_module_resolver(
                            known_modules, prefix, cfg_pools, cfg_dir, journal,
                            root_provisional, root_bindings)
                        return flat.flat_payload(
                            _kind, ext_dir, name, candidate_target,
                            registry_uuid, cfg_version, journal=journal,
                            prefix=prefix, cfg_dir=cfg_dir,
                            source_reference=_use_reference,
                            type_reference=_source_reference,
                            style_reference=_style_reference,
                            module_reference=_flat_module(candidate_target),
                            pools=cfg_pools, maps=context_maps,
                            common_module_ref=module_ref,
                            global_call_ref=_global_call_ref)

                    handler = None
                    _uuid, uid_target = _flat_uuid_target(
                        kind, cfg_dir, cfg_props, registry_uuid, journal,
                        source_uuid)
                    if uid_target is not None:
                        candidate = uid_target
                        payload = _flat_object_payload(candidate)
                        descriptor_bytes = payload["Descriptor"]
                        files = payload["Files"]
                        current_path = os.path.join(cfg_dir, directory,
                                                    candidate + ".xml")
                        current_bytes = _read_required(current_path, journal,
                                                       cfg_dir)
                        if not _flat_equal(kind, current_bytes,
                                           descriptor_bytes):
                            fail("%s descriptor differs: %s; nothing was "
                                 "written" % (kind, candidate))
                        missing, differing, extras = _flat_known_files(
                            cfg_dir, directory, candidate, files, journal)
                        if extras or differing:
                            fail("existing files differ: %s; nothing was "
                                 "written"
                                 % ", ".join(sorted(extras + differing)))
                        target = candidate
                        already_name = candidate
                        already = True
                        register_value = None
                        entry_warnings = []
                        enum_force_write = False
                        descriptor_bytes = current_bytes
                        if missing:
                            partial = True
                            files = {rel: files[rel] for rel in missing}
                        else:
                            partial = False
                            files = {}
                    else:
                        matches = []
                        uncertain = []
                        for candidate in _bsl_index.find_names_in(
                                cfg_pools.get(kind, []), name, prefix):
                            current_path = os.path.join(
                                cfg_dir, directory, candidate + ".xml")
                            if journal is not None:
                                current_bytes = _read(current_path, journal,
                                                      cfg_dir)
                            else:
                                current_bytes = (
                                    (_read(current_path)
                                     if os.path.isfile(current_path)
                                     else None))
                            if current_bytes is None:
                                fail("missing descriptor %s/%s.xml; nothing "
                                     "was written" % (directory, candidate))
                            candidate_payload = _flat_object_payload(candidate)
                            candidate_missing, candidate_differing, \
                                candidate_extras = _flat_known_files(
                                    cfg_dir, directory, candidate,
                                    candidate_payload["Files"], journal)
                            if _flat_equal(kind, current_bytes,
                                           candidate_payload["Descriptor"]):
                                if candidate_extras or candidate_differing \
                                        or candidate_missing:
                                    uncertain.append(candidate)
                                else:
                                    matches.append((candidate, current_bytes))
                        if len(matches) == 1 and not uncertain:
                            candidate, current_bytes = matches[0]
                            target = candidate
                            already_name = candidate
                            already = True
                            partial = False
                            register_value = None
                            entry_warnings = []
                            enum_force_write = False
                            descriptor_bytes = current_bytes
                            files = {}
                        elif matches or uncertain:
                            listed = ", ".join(
                                [item[0] for item in matches] + uncertain)
                            fail("check matching objects: %s; nothing was "
                                 "written" % listed)
                        else:
                            collision = _flat_unregistered_uuid(
                                cfg_dir, directory, kind, cfg_props,
                                registry_uuid, source_uuid, journal)
                            if collision is not None:
                                fail("%s UUID %s exists in an unregistered "
                                     "descriptor; nothing was written"
                                     % (kind, collision))
                            dev_prefixes, add_dev = _own_settings()
                            choice = form_diff_mod.get_target_name(
                                name, prefix,
                                _flat_taken(cfg_dir, directory, cfg_props,
                                            kind, journal),
                                add_dev, dev_prefixes)
                            if choice.get("Taken"):
                                fail("name taken in configuration (%s); "
                                     "nothing was written"
                                     % choice.get("Note"))
                            target = choice["Name"]
                            payload = _flat_object_payload(target)
                            descriptor_bytes = payload["Descriptor"]
                            files = payload["Files"]
                            already_name = None
                            already = False
                            partial = False
                            register_value = target
                            entry_warnings = []
                            enum_force_write = True
                elif kind == "WebService":
                    if cfg_version is None:
                        cfg_version = _configuration_version(
                            cfg_dir, registry_bytes, journal)
                    directory = directories[kind]
                    source_uuid = (element.get("uuid")
                                   if element is not None else None)
                    maps = _maps_patched(ext_dir, cfg_dir, prefix,
                                         journal=journal, root_own=root_own,
                                         root_provisional=root_provisional,
                                         root_bindings=root_bindings)
                    known_modules = {obj["Name"] for obj in ext_props["Objects"]
                                     if obj["Type"] == "CommonModule"}
                    module_ref = _common_module_resolver(
                        known_modules, prefix, cfg_pools, cfg_dir, journal,
                        root_provisional, root_bindings)

                    def _webservice_module(rel, data, candidate_target):
                        service = os.path.join(ext_dir, directory, name,
                                               *rel.split("/"))
                        bsl_file = form_bsl.BslFile.from_bytes(service, data)
                        current_global_owner[0] = "WebService.%s" % name
                        projected = root_module.root_projection(
                            bsl_file.lines, prefix, "WebService.%s" % name,
                            candidate_target, {},
                            maps.get("object_targets"),
                            maps.get("functional_options"),
                            maps.get("enum_values"),
                            maps.get("global_methods"),
                            maps.get("references"),
                            maps.get("data_aliases"),
                            common_module_ref=module_ref,
                            rename_declarations=False,
                            rename_global_calls=False,
                            global_call_ref=_global_call_ref,
                            shadow_locals=True)
                        if projected["Issue"]:
                            fail("%s: %s; nothing was written"
                                 % (name, projected["Issue"]))
                        if projected["Lines"] != bsl_file.lines:
                            return bsl_file.render(projected["Lines"])
                        return data

                    def _webservice_payload(candidate_target):
                        payload = flat.flat_payload(
                            "WebService", ext_dir, name, candidate_target,
                            registry_uuid, cfg_version, journal=journal,
                            style_reference=_style_reference,
                            source_reference=_use_reference,
                            type_reference=_source_reference)
                        if "Ext/Module.bsl" in payload["Files"]:
                            payload["Files"]["Ext/Module.bsl"] = \
                                _webservice_module(
                                    "Ext/Module.bsl",
                                    payload["Files"]["Ext/Module.bsl"],
                                    candidate_target)
                        return payload

                    def _webservice_files(candidate, payload):
                        missing = []
                        differing = []
                        for rel, data in sorted(payload["Files"].items()):
                            path = os.path.join(cfg_dir, directory, candidate,
                                                *rel.split("/"))
                            if journal is not None:
                                current = _read(path, journal, cfg_dir)
                            else:
                                current = (_read(path)
                                           if os.path.isfile(path) else None)
                            if current is None:
                                missing.append(rel)
                            elif rel.endswith(".bsl"):
                                if not _same_bsl_code(path, data, current):
                                    differing.append(rel)
                            elif current != data:
                                differing.append(rel)
                        extras = _flat_extra_files(
                            cfg_dir, directory, candidate, payload["Files"],
                            journal)
                        return missing, differing, extras

                    _uuid, uid_target = _flat_uuid_target(
                        kind, cfg_dir, cfg_props, registry_uuid, journal,
                        source_uuid)
                    handler = None
                    if uid_target is not None:
                        candidate = uid_target
                        payload = _webservice_payload(candidate)
                        descriptor_bytes = payload["Descriptor"]
                        files = payload["Files"]
                        current_path = os.path.join(cfg_dir, directory,
                                                    candidate + ".xml")
                        current_bytes = _read_required(current_path, journal,
                                                       cfg_dir)
                        if not _flat_equal(kind, current_bytes,
                                           descriptor_bytes):
                            fail("WebService descriptor differs: %s; nothing "
                                 "was written" % candidate)
                        missing, differing, extras = _webservice_files(
                            candidate, payload)
                        if extras or differing:
                            fail("existing files differ: %s; nothing was "
                                 "written"
                                 % ", ".join(sorted(extras + differing)))
                        target = candidate
                        already_name = candidate
                        already = True
                        register_value = None
                        entry_warnings = []
                        enum_force_write = False
                        descriptor_bytes = current_bytes
                        if missing:
                            partial = True
                            files = {rel: files[rel] for rel in missing}
                        else:
                            partial = False
                            files = {}
                    else:
                        matches = []
                        uncertain = []
                        for candidate in _bsl_index.find_names_in(
                                cfg_pools.get(kind, []), name, prefix):
                            current_path = os.path.join(
                                cfg_dir, directory, candidate + ".xml")
                            if journal is not None:
                                current_bytes = _read(current_path, journal,
                                                      cfg_dir)
                            else:
                                current_bytes = (
                                    (_read(current_path)
                                     if os.path.isfile(current_path)
                                     else None))
                            if current_bytes is None:
                                fail("missing descriptor %s/%s.xml; nothing "
                                     "was written" % (directory, candidate))
                            candidate_payload = _webservice_payload(candidate)
                            missing, differing, extras = _webservice_files(
                                candidate, candidate_payload)
                            if _flat_equal(kind, current_bytes,
                                           candidate_payload["Descriptor"]):
                                if extras or differing or missing:
                                    uncertain.append(candidate)
                                else:
                                    matches.append((candidate, current_bytes,
                                                    candidate_payload,
                                                    missing))
                        if len(matches) == 1 and not uncertain:
                            candidate, current_bytes, matched, missing = \
                                matches[0]
                            target = candidate
                            already_name = candidate
                            already = True
                            register_value = None
                            entry_warnings = []
                            enum_force_write = False
                            descriptor_bytes = current_bytes
                            if missing:
                                partial = True
                                files = {rel: matched["Files"][rel]
                                         for rel in missing}
                            else:
                                partial = False
                                files = {}
                        elif matches or uncertain:
                            listed = ", ".join(
                                [item[0] for item in matches] + uncertain)
                            fail("check matching objects: %s; nothing was "
                                 "written" % listed)
                        else:
                            collision = _flat_unregistered_uuid(
                                cfg_dir, directory, kind, cfg_props,
                                registry_uuid, source_uuid, journal)
                            if collision is not None:
                                fail("WebService UUID %s exists in an "
                                     "unregistered descriptor; nothing was "
                                     "written" % collision)
                            dev_prefixes, add_dev = _own_settings()
                            choice = form_diff_mod.get_target_name(
                                name, prefix,
                                _flat_taken(cfg_dir, directory, cfg_props,
                                            kind, journal),
                                add_dev, dev_prefixes)
                            if choice.get("Taken"):
                                fail("name taken in configuration (%s); "
                                     "nothing was written"
                                     % choice.get("Note"))
                            target = choice["Name"]
                            payload = _webservice_payload(target)
                            descriptor_bytes = payload["Descriptor"]
                            files = payload["Files"]
                            already_name = None
                            already = False
                            partial = False
                            register_value = target
                            entry_warnings = []
                            enum_force_write = True
                elif kind == "HTTPService":
                    if cfg_version is None:
                        cfg_version = _configuration_version(
                            cfg_dir, registry_bytes, journal)
                    directory = directories[kind]
                    source_uuid = (element.get("uuid")
                                   if element is not None else None)
                    maps = _maps_patched(ext_dir, cfg_dir, prefix,
                                         journal=journal, root_own=root_own,
                                         root_provisional=root_provisional,
                                         root_bindings=root_bindings)
                    known_modules = {obj["Name"] for obj in ext_props["Objects"]
                                     if obj["Type"] == "CommonModule"}
                    module_ref = _common_module_resolver(
                        known_modules, prefix, cfg_pools, cfg_dir, journal,
                        root_provisional, root_bindings)

                    def _httpservice_module(rel, data, candidate_target):
                        service = os.path.join(ext_dir, directory, name,
                                               *rel.split("/"))
                        bsl_file = form_bsl.BslFile.from_bytes(service, data)
                        current_global_owner[0] = "HTTPService.%s" % name
                        projected = root_module.root_projection(
                            bsl_file.lines, prefix, "HTTPService.%s" % name,
                            candidate_target, {},
                            maps.get("object_targets"),
                            maps.get("functional_options"),
                            maps.get("enum_values"),
                            maps.get("global_methods"),
                            maps.get("references"),
                            maps.get("data_aliases"),
                            common_module_ref=module_ref,
                            rename_declarations=False,
                            rename_global_calls=False,
                            global_call_ref=_global_call_ref,
                            shadow_locals=True)
                        if projected["Issue"]:
                            fail("%s: %s; nothing was written"
                                 % (name, projected["Issue"]))
                        if projected["Lines"] != bsl_file.lines:
                            return bsl_file.render(projected["Lines"])
                        return data

                    def _httpservice_payload(candidate_target):
                        payload = flat.flat_payload(
                            "HTTPService", ext_dir, name, candidate_target,
                            registry_uuid, cfg_version, journal=journal,
                            style_reference=_style_reference,
                            source_reference=_use_reference,
                            type_reference=_source_reference)
                        if "Ext/Module.bsl" in payload["Files"]:
                            payload["Files"]["Ext/Module.bsl"] = \
                                _httpservice_module(
                                    "Ext/Module.bsl",
                                    payload["Files"]["Ext/Module.bsl"],
                                    candidate_target)
                        return payload

                    def _httpservice_files(candidate, payload):
                        missing = []
                        differing = []
                        for rel, data in sorted(payload["Files"].items()):
                            path = os.path.join(cfg_dir, directory, candidate,
                                                *rel.split("/"))
                            if journal is not None:
                                current = _read(path, journal, cfg_dir)
                            else:
                                current = (_read(path)
                                           if os.path.isfile(path) else None)
                            if current is None:
                                missing.append(rel)
                            elif rel.endswith(".bsl"):
                                if not _same_bsl_code(path, data, current):
                                    differing.append(rel)
                            elif current != data:
                                differing.append(rel)
                        extras = _flat_extra_files(
                            cfg_dir, directory, candidate, payload["Files"],
                            journal)
                        return missing, differing, extras

                    _uuid, uid_target = _flat_uuid_target(
                        kind, cfg_dir, cfg_props, registry_uuid, journal,
                        source_uuid)
                    handler = None
                    if uid_target is not None:
                        candidate = uid_target
                        payload = _httpservice_payload(candidate)
                        descriptor_bytes = payload["Descriptor"]
                        files = payload["Files"]
                        current_path = os.path.join(cfg_dir, directory,
                                                    candidate + ".xml")
                        current_bytes = _read_required(current_path, journal,
                                                       cfg_dir)
                        if not _flat_equal(kind, current_bytes,
                                           descriptor_bytes):
                            fail("HTTPService descriptor differs: %s; nothing "
                                 "was written" % candidate)
                        missing, differing, extras = _httpservice_files(
                            candidate, payload)
                        if extras or differing:
                            fail("existing files differ: %s; nothing was "
                                 "written"
                                 % ", ".join(sorted(extras + differing)))
                        target = candidate
                        already_name = candidate
                        already = True
                        register_value = None
                        entry_warnings = []
                        enum_force_write = False
                        descriptor_bytes = current_bytes
                        if missing:
                            partial = True
                            files = {rel: files[rel] for rel in missing}
                        else:
                            partial = False
                            files = {}
                    else:
                        matches = []
                        uncertain = []
                        for candidate in _bsl_index.find_names_in(
                                cfg_pools.get(kind, []), name, prefix):
                            current_path = os.path.join(
                                cfg_dir, directory, candidate + ".xml")
                            if journal is not None:
                                current_bytes = _read(current_path, journal,
                                                      cfg_dir)
                            else:
                                current_bytes = (
                                    (_read(current_path)
                                     if os.path.isfile(current_path)
                                     else None))
                            if current_bytes is None:
                                fail("missing descriptor %s/%s.xml; nothing "
                                     "was written" % (directory, candidate))
                            candidate_payload = _httpservice_payload(candidate)
                            missing, differing, extras = _httpservice_files(
                                candidate, candidate_payload)
                            if _flat_equal(kind, current_bytes,
                                           candidate_payload["Descriptor"]):
                                if extras or differing or missing:
                                    uncertain.append(candidate)
                                else:
                                    matches.append((candidate, current_bytes,
                                                    candidate_payload,
                                                    missing))
                        if len(matches) == 1 and not uncertain:
                            candidate, current_bytes, matched, missing = \
                                matches[0]
                            target = candidate
                            already_name = candidate
                            already = True
                            register_value = None
                            entry_warnings = []
                            enum_force_write = False
                            descriptor_bytes = current_bytes
                            if missing:
                                partial = True
                                files = {rel: matched["Files"][rel]
                                         for rel in missing}
                            else:
                                partial = False
                                files = {}
                        elif matches or uncertain:
                            listed = ", ".join(
                                [item[0] for item in matches] + uncertain)
                            fail("check matching objects: %s; nothing was "
                                 "written" % listed)
                        else:
                            collision = _flat_unregistered_uuid(
                                cfg_dir, directory, kind, cfg_props,
                                registry_uuid, source_uuid, journal)
                            if collision is not None:
                                fail("HTTPService UUID %s exists in an "
                                     "unregistered descriptor; nothing was "
                                     "written" % collision)
                            dev_prefixes, add_dev = _own_settings()
                            choice = form_diff_mod.get_target_name(
                                name, prefix,
                                _flat_taken(cfg_dir, directory, cfg_props,
                                            kind, journal),
                                add_dev, dev_prefixes)
                            if choice.get("Taken"):
                                fail("name taken in configuration (%s); "
                                     "nothing was written"
                                     % choice.get("Note"))
                            target = choice["Name"]
                            payload = _httpservice_payload(target)
                            descriptor_bytes = payload["Descriptor"]
                            files = payload["Files"]
                            already_name = None
                            already = False
                            partial = False
                            register_value = target
                            entry_warnings = []
                            enum_force_write = True
                elif kind == "CommonForm":
                    if cfg_version is None:
                        cfg_version = _configuration_version(
                            cfg_dir, registry_bytes, journal)
                    directory = directories[kind]
                    source_uuid = (element.get("uuid")
                                   if element is not None else None)
                    maps = _maps_patched(ext_dir, cfg_dir, prefix,
                                         journal=journal, root_own=root_own,
                                         root_provisional=root_provisional,
                                         root_bindings=root_bindings)
                    known_modules = {obj["Name"] for obj in ext_props["Objects"]
                                     if obj["Type"] == "CommonModule"}
                    module_ref = _common_module_resolver(
                        known_modules, prefix, cfg_pools, cfg_dir, journal,
                        root_provisional, root_bindings)

                    def _commonform_module(rel, data, candidate_target):
                        service = os.path.join(ext_dir, directory, name,
                                               *rel.split("/"))
                        if _blank_bsl(service, data):
                            return data
                        bsl_file = form_bsl.BslFile.from_bytes(service, data)
                        current_global_owner[0] = "CommonForm.%s" % name
                        projected = root_module.root_projection(
                            bsl_file.lines, prefix, "CommonForm.%s" % name,
                            candidate_target, {},
                            maps.get("object_targets"),
                            maps.get("functional_options"),
                            maps.get("enum_values"),
                            maps.get("global_methods"),
                            maps.get("references"),
                            maps.get("data_aliases"),
                            common_module_ref=module_ref,
                            rename_declarations=False,
                            rename_global_calls=False,
                            global_call_ref=_global_call_ref,
                            shadow_locals=True)
                        if projected["Issue"]:
                            fail("%s: %s; nothing was written"
                                 % (name, projected["Issue"]))
                        if projected["Lines"] != bsl_file.lines:
                            return bsl_file.render(projected["Lines"])
                        return data

                    def _commonform_payload(candidate_target):
                        payload = flat.flat_payload(
                            "CommonForm", ext_dir, name, candidate_target,
                            registry_uuid, cfg_version, journal=journal,
                            style_reference=_style_reference,
                            source_reference=_use_reference,
                            type_reference=_source_reference)
                        if "Ext/Form/Module.bsl" in payload["Files"]:
                            payload["Files"]["Ext/Form/Module.bsl"] = \
                                _commonform_module(
                                    "Ext/Form/Module.bsl",
                                    payload["Files"]["Ext/Form/Module.bsl"],
                                    candidate_target)
                        return payload

                    def _commonform_files(candidate, payload, existing):
                        missing = []
                        differing = []
                        for rel, data in sorted(payload["Files"].items()):
                            path = os.path.join(cfg_dir, directory, candidate,
                                                *rel.split("/"))
                            if journal is not None:
                                current = _read(path, journal, cfg_dir)
                            else:
                                current = (_read(path)
                                           if os.path.isfile(path) else None)
                            if current is None:
                                if (existing
                                        and rel == "Ext/Form/Module.bsl"):
                                    path = os.path.join(cfg_dir, directory,
                                                        candidate,
                                                        *rel.split("/"))
                                    if _blank_bsl(path, data):
                                        continue  # PS 5407 empty module
                                missing.append(rel)
                            elif rel.endswith(".bsl"):
                                if not _same_bsl_code(path, data, current):
                                    differing.append(rel)
                            elif rel == "Ext/Form.xml":
                                if _common_form_body_key(current) != \
                                        _common_form_body_key(data):
                                    differing.append(rel)
                            elif rel == "Ext/Help.xml":
                                if _catalog_key_data(current) != \
                                        _catalog_key_data(data):
                                    differing.append(rel)
                            elif current != data:
                                differing.append(rel)
                        extras = _flat_extra_files(
                            cfg_dir, directory, candidate, payload["Files"],
                            journal)
                        return missing, differing, extras

                    _uuid, uid_target = _flat_uuid_target(
                        kind, cfg_dir, cfg_props, registry_uuid, journal,
                        source_uuid)
                    handler = None
                    if uid_target is not None:
                        candidate = uid_target
                        payload = _commonform_payload(candidate)
                        descriptor_bytes = payload["Descriptor"]
                        files = payload["Files"]
                        current_path = os.path.join(cfg_dir, directory,
                                                    candidate + ".xml")
                        current_bytes = _read_required(current_path, journal,
                                                       cfg_dir)
                        if not _flat_equal(kind, current_bytes,
                                           descriptor_bytes):
                            fail("CommonForm descriptor differs: %s; nothing "
                                 "was written" % candidate)
                        missing, differing, extras = _commonform_files(
                            candidate, payload, True)
                        if extras or differing:
                            fail("existing files differ: %s; nothing was "
                                 "written"
                                 % ", ".join(sorted(extras + differing)))
                        target = candidate
                        already_name = candidate
                        already = True
                        register_value = None
                        entry_warnings = []
                        enum_force_write = False
                        descriptor_bytes = current_bytes
                        if missing:
                            partial = True
                            files = {rel: files[rel] for rel in missing}
                        else:
                            partial = False
                            files = {}
                    else:
                        matches = []
                        uncertain = []
                        for candidate in _bsl_index.find_names_in(
                                cfg_pools.get(kind, []), name, prefix):
                            current_path = os.path.join(
                                cfg_dir, directory, candidate + ".xml")
                            if journal is not None:
                                current_bytes = _read(current_path, journal,
                                                      cfg_dir)
                            else:
                                current_bytes = (
                                    (_read(current_path)
                                     if os.path.isfile(current_path)
                                     else None))
                            if current_bytes is None:
                                fail("missing descriptor %s/%s.xml; nothing "
                                     "was written" % (directory, candidate))
                            candidate_payload = _commonform_payload(candidate)
                            missing, differing, extras = _commonform_files(
                                candidate, candidate_payload, True)
                            if _flat_equal(kind, current_bytes,
                                           candidate_payload["Descriptor"]):
                                if extras or differing or missing:
                                    uncertain.append(candidate)
                                else:
                                    matches.append((candidate, current_bytes,
                                                    candidate_payload,
                                                    missing))
                        if len(matches) == 1 and not uncertain:
                            candidate, current_bytes, matched, missing = \
                                matches[0]
                            target = candidate
                            already_name = candidate
                            already = True
                            register_value = None
                            entry_warnings = []
                            enum_force_write = False
                            descriptor_bytes = current_bytes
                            if missing:
                                partial = True
                                files = {rel: matched["Files"][rel]
                                         for rel in missing}
                            else:
                                partial = False
                                files = {}
                        elif matches or uncertain:
                            listed = ", ".join(
                                [item[0] for item in matches] + uncertain)
                            fail("check matching objects: %s; nothing was "
                                 "written" % listed)
                        else:
                            collision = _flat_unregistered_uuid(
                                cfg_dir, directory, kind, cfg_props,
                                registry_uuid, source_uuid, journal)
                            if collision is not None:
                                fail("CommonForm UUID %s exists in an "
                                     "unregistered descriptor; nothing was "
                                     "written" % collision)
                            dev_prefixes, add_dev = _own_settings()
                            choice = form_diff_mod.get_target_name(
                                name, prefix,
                                _flat_taken(cfg_dir, directory, cfg_props,
                                            kind, journal),
                                add_dev, dev_prefixes)
                            if choice.get("Taken"):
                                fail("name taken in configuration (%s); "
                                     "nothing was written"
                                     % choice.get("Note"))
                            target = choice["Name"]
                            payload = _commonform_payload(target)
                            descriptor_bytes = payload["Descriptor"]
                            files = payload["Files"]
                            already_name = None
                            already = False
                            partial = False
                            register_value = target
                            entry_warnings = []
                            enum_force_write = True
                elif kind == "Style":
                    if cfg_version is None:
                        cfg_version = _configuration_version(
                            cfg_dir, registry_bytes, journal)
                    directory = directories[kind]
                    source_uuid = (element.get("uuid")
                                   if element is not None else None)

                    def _style_payload(candidate_target):
                        current_style_deps.clear()
                        current_style_source[0] = ("Style", name)
                        try:
                            payload = flat.flat_payload(
                                "Style", ext_dir, name, candidate_target,
                                registry_uuid, cfg_version, journal=journal,
                                source_reference=_use_reference,
                                type_reference=_source_reference,
                                style_reference=_style_reference)
                        finally:
                            current_style_source[0] = None
                        payload["StyleDeps"] = list(current_style_deps)
                        return payload

                    def _style_files(candidate, payload):
                        missing = []
                        differing = []
                        for rel, data in sorted(payload["Files"].items()):
                            path = os.path.join(cfg_dir, directory, candidate,
                                                *rel.split("/"))
                            if journal is not None:
                                current = _read(path, journal, cfg_dir)
                            else:
                                current = (_read(path)
                                           if os.path.isfile(path) else None)
                            if current is None:
                                missing.append(rel)
                            elif _catalog_key_data(current) != \
                                    _catalog_key_data(data):
                                differing.append(rel)
                        extras = _flat_extra_files(
                            cfg_dir, directory, candidate, payload["Files"],
                            journal)
                        return missing, differing, extras

                    _uuid, uid_target = _flat_uuid_target(
                        kind, cfg_dir, cfg_props, registry_uuid, journal,
                        source_uuid)
                    if uid_target is not None:
                        candidate = uid_target
                        payload = _style_payload(candidate)
                        descriptor_bytes = payload["Descriptor"]
                        files = payload["Files"]
                        current_path = os.path.join(cfg_dir, directory,
                                                    candidate + ".xml")
                        current_bytes = _read_required(current_path, journal,
                                                       cfg_dir)
                        if not _flat_equal(kind, current_bytes,
                                           descriptor_bytes):
                            fail("Style descriptor differs: %s; nothing was "
                                 "written" % candidate)
                        missing, differing, extras = _style_files(candidate,
                                                                  payload)
                        if extras or differing:
                            fail("existing files differ: %s; nothing was "
                                 "written"
                                 % ", ".join(sorted(extras + differing)))
                        _commit_style_deps("Style", name,
                                           payload.get("StyleDeps"))
                        target = candidate
                        already_name = candidate
                        already = True
                        register_value = None
                        entry_warnings = []
                        enum_force_write = False
                        descriptor_bytes = current_bytes
                        if missing:
                            partial = True
                            files = {rel: files[rel] for rel in missing}
                        else:
                            partial = False
                            files = {}
                    else:
                        matches = []
                        uncertain = []
                        for candidate in _bsl_index.find_names_in(
                                cfg_pools.get(kind, []), name, prefix):
                            current_path = os.path.join(
                                cfg_dir, directory, candidate + ".xml")
                            if journal is not None:
                                current_bytes = _read(current_path, journal,
                                                      cfg_dir)
                            else:
                                current_bytes = (
                                    (_read(current_path)
                                     if os.path.isfile(current_path)
                                     else None))
                            if current_bytes is None:
                                fail("missing descriptor %s/%s.xml; nothing "
                                     "was written" % (directory, candidate))
                            candidate_payload = _style_payload(candidate)
                            missing, differing, extras = _style_files(
                                candidate, candidate_payload)
                            if _flat_equal(kind, current_bytes,
                                           candidate_payload["Descriptor"]):
                                if extras or differing or missing:
                                    uncertain.append(candidate)
                                else:
                                    matches.append((candidate, current_bytes,
                                                    candidate_payload,
                                                    missing))
                        if len(matches) == 1 and not uncertain:
                            candidate, current_bytes, matched, missing = \
                                matches[0]
                            _commit_style_deps(
                                "Style", name, matched.get("StyleDeps"))
                            target = candidate
                            already_name = candidate
                            already = True
                            register_value = None
                            entry_warnings = []
                            enum_force_write = False
                            descriptor_bytes = current_bytes
                            if missing:
                                partial = True
                                files = {rel: matched["Files"][rel]
                                         for rel in missing}
                            else:
                                partial = False
                                files = {}
                        elif matches or uncertain:
                            listed = ", ".join(
                                [item[0] for item in matches] + uncertain)
                            fail("check matching objects: %s; nothing was "
                                 "written" % listed)
                        else:
                            collision = _flat_unregistered_uuid(
                                cfg_dir, directory, kind, cfg_props,
                                registry_uuid, source_uuid, journal)
                            if collision is not None:
                                fail("Style UUID %s exists in an "
                                     "unregistered descriptor; nothing was "
                                     "written" % collision)
                            dev_prefixes, add_dev = _own_settings()
                            choice = form_diff_mod.get_target_name(
                                name, prefix,
                                _flat_taken(cfg_dir, directory, cfg_props,
                                            kind, journal),
                                add_dev, dev_prefixes)
                            if choice.get("Taken"):
                                fail("name taken in configuration (%s); "
                                     "nothing was written"
                                     % choice.get("Note"))
                            target = choice["Name"]
                            payload = _style_payload(target)
                            _commit_style_deps("Style", name,
                                               payload.get("StyleDeps"))
                            descriptor_bytes = payload["Descriptor"]
                            files = payload["Files"]
                            already_name = None
                            already = False
                            partial = False
                            register_value = target
                            entry_warnings = []
                            enum_force_write = True
                elif kind in ("SettingsStorage", "FilterCriterion",
                              "DocumentJournal"):
                    if cfg_version is None:
                        cfg_version = _configuration_version(
                            cfg_dir, registry_bytes, journal)
                    directory = directories[kind]
                    source_uuid = (element.get("uuid")
                                   if element is not None else None)
                    maps = _maps_patched(ext_dir, cfg_dir, prefix,
                                         journal=journal, root_own=root_own,
                                         root_provisional=root_provisional,
                                         root_bindings=root_bindings)
                    known_modules = {obj["Name"] for obj in ext_props["Objects"]
                                     if obj["Type"] == "CommonModule"}
                    common_module_ref = _common_module_resolver(
                        known_modules, prefix, cfg_pools, cfg_dir, journal,
                        root_provisional, root_bindings)
                    source_descriptor = os.path.join(
                        ext_dir, directory, name + ".xml")

                    def _settings_payload(candidate_target):
                        previous_owner = current_global_owner[0]
                        current_global_owner[0] = "%s.%s" % (kind, name)
                        try:
                            return _settings_payload_inner(candidate_target)
                        finally:
                            current_global_owner[0] = previous_owner

                    def _settings_payload_inner(candidate_target):
                        source_root = flat._parse(
                            _read_required(source_descriptor, journal,
                                           ext_dir),
                            "SettingsStorage descriptor")
                        payload_fn = (flat.settingsstorage_payload
                                      if kind == "SettingsStorage"
                                      else (flat.filtercriterion_payload
                                            if kind == "FilterCriterion"
                                            else flat.documentjournal_payload))
                        return payload_fn(
                            source_root, ext_dir, name, candidate_target,
                            registry_uuid, journal=journal, prefix=prefix,
                            pools=cfg_pools, cfg_dir=cfg_dir, maps=maps,
                            source_reference=_use_reference,
                            type_reference=_source_reference,
                            style_reference=_style_reference,
                            global_call_ref=_global_call_ref,
                            common_module_ref=common_module_ref,
                            root_own=root_own,
                            root_provisional=root_provisional,
                            root_bindings=root_bindings,
                            root_source_ids=root_source_ids)

                    def _settings_files(candidate, payload):
                        missing = []
                        differing = []
                        for rel, data in sorted(payload["Files"].items()):
                            path = os.path.join(cfg_dir, directory, candidate,
                                                *rel.split("/"))
                            if journal is not None:
                                current = _read(path, journal, cfg_dir)
                            else:
                                current = (_read(path)
                                           if os.path.isfile(path) else None)
                            if current is None:
                                missing.append(rel)
                            elif rel.endswith(".bsl"):
                                if not _same_bsl_code(path, data, current):
                                    differing.append(rel)
                            elif rel.startswith("Forms/"):
                                if not children.equal_form_file(
                                        rel, current, data, path):
                                    differing.append(rel)
                            elif (rel.startswith("Commands/")
                                  and rel.endswith(".xml")
                                  and rel.count("/") == 1):
                                if _catalog_key_data(current) != \
                                        _catalog_key_data(data):
                                    differing.append(rel)
                            elif rel == "Ext/Help.xml":
                                if _catalog_key_data(current) != \
                                        _catalog_key_data(data):
                                    differing.append(rel)
                            elif (rel.startswith("Templates/")
                                  and rel.endswith(".xml")
                                  and rel.count("/") == 1):
                                if _catalog_key_data(current) != \
                                        _catalog_key_data(data):
                                    differing.append(rel)
                            elif current != data:
                                differing.append(rel)
                        extras = _flat_extra_files(
                            cfg_dir, directory, candidate, payload["Files"],
                            journal)
                        return missing, differing, extras

                    _uuid, uid_target = _flat_uuid_target(
                        kind, cfg_dir, cfg_props, registry_uuid, journal,
                        source_uuid)
                    template_manifest = None
                    if uid_target is not None:
                        candidate = uid_target
                        payload = _settings_payload(candidate)
                        template_manifest = payload.get("TemplateManifest")
                        descriptor_bytes = payload["Descriptor"]
                        files = payload["Files"]
                        current_path = os.path.join(cfg_dir, directory,
                                                    candidate + ".xml")
                        current_bytes = _read_required(current_path, journal,
                                                       cfg_dir)
                        if not _flat_equal(kind, current_bytes,
                                           descriptor_bytes):
                            fail("%s descriptor differs: %s; nothing was "
                                 "written" % (kind, candidate))
                        missing, differing, extras = _settings_files(
                            candidate, payload)
                        if extras or differing:
                            fail("existing files differ: %s; nothing was "
                                 "written"
                                 % ", ".join(sorted(extras + differing)))
                        target = candidate
                        already_name = candidate
                        already = True
                        register_value = None
                        entry_warnings = []
                        enum_force_write = False
                        descriptor_bytes = current_bytes
                        if missing:
                            partial = True
                            files = {rel: files[rel] for rel in missing}
                        else:
                            partial = False
                            files = {}
                    else:
                        matches = []
                        uncertain = []
                        for candidate in _bsl_index.find_names_in(
                                cfg_pools.get(kind, []), name, prefix):
                            current_path = os.path.join(
                                cfg_dir, directory, candidate + ".xml")
                            if journal is not None:
                                current_bytes = _read(current_path, journal,
                                                      cfg_dir)
                            else:
                                current_bytes = (
                                    (_read(current_path)
                                     if os.path.isfile(current_path)
                                     else None))
                            if current_bytes is None:
                                fail("missing descriptor %s/%s.xml; nothing "
                                     "was written" % (directory, candidate))
                            candidate_payload = _settings_payload(candidate)
                            missing, differing, extras = _settings_files(
                                candidate, candidate_payload)
                            if _flat_equal(kind, current_bytes,
                                           candidate_payload["Descriptor"]):
                                if extras or differing or missing:
                                    uncertain.append(candidate)
                                else:
                                    matches.append((candidate, current_bytes,
                                                    candidate_payload,
                                                    missing))
                        if len(matches) == 1 and not uncertain:
                            candidate, current_bytes, matched, missing = \
                                matches[0]
                            template_manifest = matched.get(
                                "TemplateManifest")
                            target = candidate
                            already_name = candidate
                            already = True
                            register_value = None
                            entry_warnings = []
                            enum_force_write = False
                            descriptor_bytes = current_bytes
                            if missing:
                                partial = True
                                files = {rel: matched["Files"][rel]
                                         for rel in missing}
                            else:
                                partial = False
                                files = {}
                        elif matches or uncertain:
                            listed = ", ".join(
                                [item[0] for item in matches] + uncertain)
                            fail("check matching objects: %s; nothing was "
                                 "written" % listed)
                        else:
                            collision = _flat_unregistered_uuid(
                                cfg_dir, directory, kind, cfg_props,
                                registry_uuid, source_uuid, journal)
                            if collision is not None:
                                fail("%s UUID %s exists in an unregistered "
                                     "descriptor; nothing was written"
                                     % (kind, collision))
                            dev_prefixes, add_dev = _own_settings()
                            choice = form_diff_mod.get_target_name(
                                name, prefix,
                                _flat_taken(cfg_dir, directory, cfg_props,
                                            kind, journal),
                                add_dev, dev_prefixes)
                            if choice.get("Taken"):
                                fail("name taken in configuration (%s); "
                                     "nothing was written"
                                     % choice.get("Note"))
                            target = choice["Name"]
                            payload = _settings_payload(target)
                            template_manifest = payload.get("TemplateManifest")
                            descriptor_bytes = payload["Descriptor"]
                            files = payload["Files"]
                            already_name = None
                            already = False
                            partial = False
                            register_value = target
                            entry_warnings = (
                                ["SettingsStorage.%s -> SettingsStorage.%s — "
                                 "migrate stored data before removing the "
                                 "extension" % (name, target)]
                                if kind == "SettingsStorage" else [])
                            enum_force_write = True
                elif kind == "CommandGroup":
                    if cfg_version is None:
                        cfg_version = _configuration_version(cfg_dir,
                                                             registry_bytes,
                                                             journal)
                    payload = flat.command_group_payload(
                        ext_dir, name, target, registry_uuid, cfg_version,
                        journal=journal,
                        source_reference=_use_reference,
                        type_reference=_source_reference)
                    descriptor_bytes = payload["Descriptor"]
                    files = payload["Files"]
                    handler = payload.get("Handler")
                elif kind == "Enum":
                    if cfg_version is None:
                        cfg_version = _configuration_version(cfg_dir,
                                                             registry_bytes,
                                                             journal)
                    _known_modules = {obj["Name"] for obj in ext_props["Objects"]
                                      if obj["Type"] == "CommonModule"}
                    _enum_module_ref = _common_module_resolver(
                        _known_modules, prefix, cfg_pools, cfg_dir, journal,
                        root_provisional, root_bindings)
                    _enum_maps = _maps_patched(
                        ext_dir, cfg_dir, prefix, journal=journal,
                        root_own=root_own,
                        root_provisional=root_provisional,
                        root_bindings=root_bindings)

                    _pre = enum_preplans[name]

                    def _enum_self_value_ref(enum_name, value_name):
                        if (enum_name or "").lower() != name.lower():
                            return None
                        return _pre["AliasesLower"].get(
                            (value_name or "").lower())

                    def _enum_module_project(rel, lines, enum_target):
                        current_global_owner[0] = "Enum.%s" % name
                        projected = root_module.root_projection(
                            lines, prefix, "Enum.%s" % name, enum_target, {},
                            _enum_maps.get("object_targets"),
                            _enum_maps.get("functional_options"),
                            _enum_maps.get("enum_values"),
                            _enum_maps.get("global_methods"),
                            _enum_maps.get("references"),
                            _enum_maps.get("data_aliases"),
                            common_module_ref=_enum_module_ref,
                            rename_declarations=False,
                            rename_global_calls=False,
                            global_call_ref=_global_call_ref,
                            enum_value_ref=_enum_self_value_ref)
                        if projected["Issue"]:
                            fail("%s: %s; nothing was written"
                                 % (name, projected["Issue"]))
                        return projected["Lines"]

                    try:
                        enum_result = enum_module.plan(
                            ext_dir, cfg_dir, name, prefix, cfg_props,
                            cfg_version=cfg_version, journal=journal,
                            config_uuid=registry_uuid, preplanned=_pre,
                            module_project=_enum_module_project,
                            source_reference=_use_reference,
                            type_reference=_source_reference,
                            dev_prefixes=enum_dev_prefixes,
                            add_dev_objects=enum_add_dev_objects)
                    except enum_module.EnumRefusal as exc:
                        fail("%s: %s; nothing was written" % (name, exc))
                    descriptor_bytes = enum_result["Descriptor"]
                    files = enum_result["Files"]
                    handler = None
                    # The plan target is authoritative for every path below.
                    target = enum_result["Target"]
                    if enum_result["Already"]:
                        already_name = enum_result["Target"]
                        already = True
                        partial = bool(enum_result.get("Partial"))
                        register_value = None
                    else:
                        already_name = None
                        already = False
                        partial = False
                        register_value = enum_result["Target"]
                    entry_warnings = enum_result.get("Warnings") or []
                    enum_force_write = bool(enum_result.get("ForceWrite"))
                    _enum_target = enum_result.get("Target")
                    if _enum_target:
                        _rels = ["Enums/%s.xml" % _enum_target]
                        _rels += ["Enums/%s/%s" % (_enum_target, rel)
                                  for rel in (enum_result.get("Files") or {})]
                        for _rel in _rels:
                            _path = os.path.join(cfg_dir, *_rel.split("/"))
                            if journal is not None:
                                _data = _read(_path, journal, cfg_dir)
                            else:
                                _data = (_read(_path)
                                         if os.path.isfile(_path) else None)
                            if _data is not None:
                                enum_expected[_rel] = _data
                elif kind == "CommonAttribute":
                    if cfg_version is None:
                        cfg_version = _configuration_version(cfg_dir,
                                                             registry_bytes,
                                                             journal)
                    directory = directories[kind]
                    source_uuid = (element.get("uuid")
                                   if element is not None else None)

                    def _ca_payload(candidate_target):
                        return flat.common_attribute_payload(
                            ext_dir, name, candidate_target, registry_uuid,
                            cfg_version, journal=journal,
                            source_reference=_use_reference,
                            type_reference=_source_reference)

                    _uuid, uid_target = _flat_uuid_target(
                        kind, cfg_dir, cfg_props, registry_uuid, journal,
                        source_uuid)
                    handler = None
                    if uid_target is not None:
                        # The uuid identity is authoritative over names.
                        payload = _ca_payload(uid_target)
                        descriptor_bytes = payload["Descriptor"]
                        files = payload["Files"]
                        current_path = os.path.join(
                            cfg_dir, directory, uid_target + ".xml")
                        current_bytes = _read_required(current_path, journal,
                                                       cfg_dir)
                        if not _flat_equal(kind, current_bytes,
                                           descriptor_bytes):
                            fail("CommonAttribute descriptor differs: %s; "
                                 "nothing was written" % uid_target)
                        extras = _flat_extra_files(cfg_dir, directory,
                                                   uid_target, files, journal)
                        if extras:
                            fail("existing files differ: %s; nothing was "
                                 "written" % ", ".join(extras))
                        target = uid_target
                        already_name = uid_target
                        already = True
                        partial = True
                        register_value = None
                        entry_warnings = []
                        enum_force_write = False
                        descriptor_bytes = current_bytes
                        files = {}
                    else:
                        matches = []
                        uncertain = []
                        for candidate in _bsl_index.find_names_in(
                                cfg_pools.get(kind, []), name, prefix):
                            # Get-FlatTransferPlan projects for every candidate:
                            # the descriptor Name follows the candidate target.
                            candidate_payload = _ca_payload(candidate)
                            current_path = os.path.join(
                                cfg_dir, directory, candidate + ".xml")
                            current_bytes = _read(current_path, journal,
                                                  cfg_dir)
                            if current_bytes is None:
                                fail("missing descriptor %s/%s.xml; nothing "
                                     "was written" % (directory, candidate))
                            candidate_extras = _flat_extra_files(
                                cfg_dir, directory, candidate,
                                candidate_payload["Files"], journal)
                            if _flat_equal(kind, current_bytes,
                                           candidate_payload["Descriptor"]):
                                if candidate_extras:
                                    uncertain.append(candidate)
                                else:
                                    matches.append((candidate, current_bytes))
                        if len(matches) == 1 and not uncertain:
                            candidate, current_bytes = matches[0]
                            target = candidate
                            already_name = candidate
                            already = True
                            partial = True
                            register_value = None
                            entry_warnings = []
                            enum_force_write = False
                            descriptor_bytes = current_bytes
                            files = {}
                        elif matches or uncertain:
                            listed = ", ".join([item[0] for item in matches]
                                               + uncertain)
                            fail("check matching objects: %s; nothing was "
                                 "written" % listed)
                        else:
                            dev_prefixes, add_dev = _own_settings()
                            collision = _flat_unregistered_uuid(
                                cfg_dir, directory, kind, cfg_props,
                                registry_uuid, source_uuid, journal)
                            if collision is not None:
                                fail("CommonAttribute UUID %s exists in an "
                                     "unregistered descriptor; nothing was "
                                     "written" % collision)
                            choice = form_diff_mod.get_target_name(
                                name, prefix,
                                _flat_taken(cfg_dir, directory, cfg_props,
                                            kind, journal),
                                add_dev, dev_prefixes)
                            if choice.get("Taken"):
                                fail("name taken in configuration (%s); "
                                     "nothing was written"
                                     % choice.get("Note"))
                            target = choice["Name"]
                            payload = _ca_payload(target)
                            descriptor_bytes = payload["Descriptor"]
                            files = payload["Files"]
                            already_name = None
                            already = False
                            partial = False
                            register_value = target
                            entry_warnings = [
                                "CommonAttribute.%s -> CommonAttribute.%s — "
                                "migrate stored data before removing the "
                                "extension" % (name, target)]
                            enum_force_write = True
                elif kind == "PaletteColor":
                    if cfg_version is None:
                        cfg_version = _configuration_version(
                            cfg_dir, registry_bytes, journal)
                    directory = directories[kind]
                    source_uuid = (element.get("uuid")
                                   if element is not None else None)

                    def _palette_payload(candidate_target):
                        current_style_deps.clear()
                        payload = flat.palette_color_payload(
                            ext_dir, name, candidate_target, registry_uuid,
                            cfg_version, journal=journal)
                        projected = flat._parse(payload["Descriptor"],
                                                "PaletteColor projection")
                        current_style_source[0] = ("PaletteColor", name)
                        try:
                            xdto_module._apply_reference(
                                projected, name, candidate_target,
                                _use_reference, _source_reference,
                                kind="PaletteColor",
                                style_reference=_style_reference,
                                leaf_only=True)
                        finally:
                            current_style_source[0] = None
                        payload["Descriptor"] = etree.tostring(
                            projected, xml_declaration=False,
                            encoding="UTF-8")
                        payload["StyleDeps"] = list(current_style_deps)
                        return payload

                    _uuid, uid_target = _flat_uuid_target(
                        kind, cfg_dir, cfg_props, registry_uuid, journal,
                        source_uuid)
                    handler = None
                    if uid_target is not None:
                        payload = _palette_payload(uid_target)
                        descriptor_bytes = payload["Descriptor"]
                        files = payload["Files"]
                        current_path = os.path.join(
                            cfg_dir, directory, uid_target + ".xml")
                        current_bytes = _read_required(current_path, journal,
                                                       cfg_dir)
                        if not _flat_equal(kind, current_bytes,
                                           descriptor_bytes):
                            fail("PaletteColor descriptor differs: %s; "
                                 "nothing was written" % uid_target)
                        extras = _flat_extra_files(cfg_dir, directory,
                                                   uid_target, files, journal)
                        if extras:
                            fail("existing files differ: %s; nothing was "
                                 "written" % ", ".join(extras))
                        _commit_style_deps("PaletteColor", name,
                                           payload.get("StyleDeps"))
                        target = uid_target
                        already_name = uid_target
                        already = True
                        partial = False
                        register_value = None
                        entry_warnings = []
                        enum_force_write = False
                        descriptor_bytes = current_bytes
                        files = {}
                    else:
                        matches = []
                        uncertain = []
                        for candidate in _bsl_index.find_names_in(
                                cfg_pools.get(kind, []), name, prefix):
                            current_path = os.path.join(
                                cfg_dir, directory, candidate + ".xml")
                            if journal is not None:
                                current_bytes = _read(current_path, journal,
                                                      cfg_dir)
                            else:
                                current_bytes = (
                                    (_read(current_path)
                                     if os.path.isfile(current_path)
                                     else None))
                            if current_bytes is None:
                                fail("missing descriptor %s/%s.xml; nothing "
                                     "was written" % (directory, candidate))
                            candidate_payload = _palette_payload(candidate)
                            candidate_extras = _flat_extra_files(
                                cfg_dir, directory, candidate,
                                candidate_payload["Files"], journal)
                            if _flat_equal(kind, current_bytes,
                                           candidate_payload["Descriptor"]):
                                if candidate_extras:
                                    uncertain.append(candidate)
                                else:
                                    matches.append((candidate, current_bytes,
                                                    candidate_payload))
                        if len(matches) == 1 and not uncertain:
                            candidate, current_bytes, matched = matches[0]
                            _commit_style_deps("PaletteColor", name,
                                               matched.get("StyleDeps"))
                            target = candidate
                            already_name = candidate
                            already = True
                            partial = False
                            register_value = None
                            entry_warnings = []
                            enum_force_write = False
                            descriptor_bytes = current_bytes
                            files = {}
                        elif matches or uncertain:
                            listed = ", ".join(
                                [item[0] for item in matches] + uncertain)
                            fail("check matching objects: %s; nothing was "
                                 "written" % listed)
                        else:
                            collision = _flat_unregistered_uuid(
                                cfg_dir, directory, kind, cfg_props,
                                registry_uuid, source_uuid, journal)
                            if collision is not None:
                                fail("PaletteColor UUID %s exists in an "
                                     "unregistered descriptor; nothing was "
                                     "written" % collision)
                            dev_prefixes, add_dev = _own_settings()
                            choice = form_diff_mod.get_target_name(
                                name, prefix,
                                _flat_taken(cfg_dir, directory, cfg_props,
                                            kind, journal),
                                add_dev, dev_prefixes)
                            if choice.get("Taken"):
                                fail("name taken in configuration (%s); "
                                     "nothing was written"
                                     % choice.get("Note"))
                            target = choice["Name"]
                            payload = _palette_payload(target)
                            _commit_style_deps("PaletteColor", name,
                                               payload.get("StyleDeps"))
                            descriptor_bytes = payload["Descriptor"]
                            files = payload["Files"]
                            already_name = None
                            already = False
                            partial = False
                            register_value = target
                            entry_warnings = []
                            enum_force_write = True
                elif kind == "CommonCommand":
                    if cfg_version is None:
                        cfg_version = _configuration_version(cfg_dir,
                                                             registry_bytes,
                                                             journal)
                    directory = directories[kind]
                    try:
                        payload = command_module.command_payload(
                            ext_dir, name, journal)
                    except command_module.CommandRefusal as exc:
                        fail("%s: %s; nothing was written" % (name, exc))
                    source_descriptor = payload["Descriptor"]
                    module_bytes = payload["Module"]
                    module_path = os.path.join(ext_dir, directory, name,
                                               "Ext", "CommandModule.bsl")
                    import _cfe_transfer_form_bsl as form_bsl_command
                    _source_root, source_element = command_module.parse_command(
                        source_descriptor)
                    source_uuid = source_element.get("uuid") or ""
                    _command_maps = _maps_patched(
                        ext_dir, cfg_dir, prefix, journal=journal,
                        root_own=root_own,
                        root_provisional=root_provisional,
                        root_bindings=root_bindings)
                    _command_modules = {obj["Name"]
                                        for obj in ext_props["Objects"]
                                        if obj["Type"] == "CommonModule"}
                    _command_module_ref = _common_module_resolver(
                        _command_modules, prefix, cfg_pools, cfg_dir, journal,
                        root_provisional, root_bindings)

                    def _project_command_lines(candidate_target):
                        bsl_file = form_bsl_command.BslFile.from_bytes(
                            module_path, module_bytes)
                        current_global_owner[0] = "CommonCommand.%s" % name
                        projected = root_module.root_projection(
                            bsl_file.lines, prefix,
                            "CommonCommand.%s" % name, candidate_target, {},
                            _command_maps.get("object_targets"),
                            _command_maps.get("functional_options"),
                            _command_maps.get("enum_values"),
                            _command_maps.get("global_methods"),
                            _command_maps.get("references"),
                            _command_maps.get("data_aliases"),
                            common_module_ref=_command_module_ref,
                            rename_declarations=False,
                            rename_global_calls=False,
                            global_call_ref=_global_call_ref)
                        if projected["Issue"]:
                            fail("%s: %s; nothing was written"
                                 % (name, projected["Issue"]))
                        return bsl_file, projected["Lines"]

                    matches = []
                    uncertain = []
                    for candidate in _bsl_index.find_names_in(
                            cfg_pools.get(kind, []), name, prefix):
                        cfg_descriptor_path = os.path.join(
                            cfg_dir, directory, candidate + ".xml")
                        if journal is not None:
                            cfg_descriptor = _read(cfg_descriptor_path,
                                                   journal, cfg_dir)
                        else:
                            cfg_descriptor = (_read(cfg_descriptor_path)
                                              if os.path.isfile(
                                                  cfg_descriptor_path)
                                              else None)
                        cfg_module_path = os.path.join(
                            cfg_dir, directory, candidate, "Ext",
                            "CommandModule.bsl")
                        if journal is not None:
                            cfg_module = _read(cfg_module_path, journal,
                                               cfg_dir)
                        else:
                            cfg_module = (_read(cfg_module_path)
                                          if os.path.isfile(cfg_module_path)
                                          else None)
                        if cfg_descriptor is None or cfg_module is None:
                            uncertain.append(candidate)
                            continue
                        candidate_descriptor = command_module.project(
                            source_descriptor, candidate, None,
                            _use_reference, _source_reference)
                        _candidate_file, candidate_lines = \
                            _project_command_lines(candidate)
                        same_props = command_module.props_key(
                            candidate_descriptor) == \
                            command_module.props_key(cfg_descriptor)
                        same_bsl = _bsl_index.root_object_code_key(
                            candidate_lines) == \
                            _bsl_index.root_object_code_key(
                                cfg_module.decode("utf-8-sig").splitlines())
                        if same_props and same_bsl:
                            matches.append((candidate, cfg_descriptor))
                            continue
                        cfg_uuid = ""
                        try:
                            _cfg_root, cfg_element = \
                                command_module.parse_command(cfg_descriptor)
                            cfg_uuid = cfg_element.get("uuid") or ""
                        except command_module.CommandRefusal:
                            cfg_uuid = ""
                        if source_uuid and cfg_uuid \
                                and source_uuid.lower() == cfg_uuid.lower():
                            uncertain.append(candidate)
                            continue
                        if same_bsl and command_module.has_nonempty_body(
                                candidate_lines):
                            uncertain.append(candidate)
                    handler = None
                    if len(matches) == 1 and not uncertain:
                        candidate, cfg_descriptor = matches[0]
                        target = candidate
                        already_name = candidate
                        already = True
                        partial = False
                        register_value = None
                        descriptor_bytes = cfg_descriptor
                        files = {}
                        module = None
                        entry_warnings = []
                        enum_force_write = False
                    elif matches or uncertain:
                        listed = ", ".join([item[0] for item in matches]
                                           + uncertain)
                        fail("check matching objects: %s; nothing was written"
                             % listed)
                    else:
                        dev_prefixes, add_dev = _own_settings()
                        choice = form_diff_mod.get_target_name(
                            name, prefix,
                            _flat_taken(cfg_dir, directory, cfg_props, kind,
                                        journal),
                            add_dev, dev_prefixes)
                        if choice.get("Taken"):
                            fail("name taken in configuration (%s); nothing "
                                 "was written" % choice.get("Note"))
                        target = choice["Name"]
                        uuid_key = (kind, name)
                        if uuid_key not in new_uuids:
                            new_uuids[uuid_key] = str(uuid_module.uuid4())
                        new_uuid = new_uuids[uuid_key]
                        descriptor_bytes = command_module.project(
                            source_descriptor, target, new_uuid,
                            _use_reference, _source_reference)
                        bsl_file, projected_lines = _project_command_lines(
                            target)
                        if projected_lines != bsl_file.lines:
                            module = bsl_file.render(projected_lines)
                        else:
                            module = module_bytes
                        files = {}
                        already_name = None
                        already = False
                        partial = False
                        register_value = target
                        entry_warnings = []
                        enum_force_write = True
                elif kind == "DocumentNumerator":
                    if cfg_version is None:
                        cfg_version = _configuration_version(cfg_dir,
                                                             registry_bytes,
                                                             journal)
                    payload = flat.document_numerator_payload(
                        ext_dir, name, target, registry_uuid, cfg_version,
                        journal=journal)
                    descriptor_bytes = payload["Descriptor"]
                    files = payload["Files"]
                    handler = payload.get("Handler")
                elif kind == "Constant":
                    if cfg_version is None:
                        cfg_version = _configuration_version(cfg_dir,
                                                             registry_bytes,
                                                             journal)
                    maps = _maps_patched(ext_dir, cfg_dir, prefix,
                                         journal=journal, root_own=root_own,
                                         root_provisional=root_provisional,
                                         root_bindings=root_bindings)
                    known_modules = {obj["Name"] for obj in ext_props["Objects"]
                                     if obj["Type"] == "CommonModule"}
                    module_ref = _common_module_resolver(
                        known_modules, prefix, cfg_pools, cfg_dir, journal,
                        root_provisional, root_bindings)

                    def _constant_module(rel, lines):
                        current_global_owner[0] = "Constant.%s" % name
                        projected = root_module.root_projection(
                            lines, prefix, "Constant.%s" % name, target, {},
                            maps.get("object_targets"),
                            maps.get("functional_options"),
                            maps.get("enum_values"),
                            maps.get("global_methods"),
                            maps.get("references"),
                            maps.get("data_aliases"),
                            common_module_ref=module_ref,
                            rename_declarations=False,
                            rename_global_calls=False,
                            global_call_ref=_global_call_ref)
                        if projected["Issue"]:
                            fail("%s: %s; nothing was written"
                                 % (name, projected["Issue"]))
                        return projected["Lines"]

                    payload = flat.constant_payload(
                        ext_dir, name, target, registry_uuid, cfg_version,
                        journal=journal,
                        source_reference=_use_reference,
                        type_reference=_source_reference,
                        module_reference=_constant_module)
                    descriptor_bytes = payload["Descriptor"]
                    files = payload["Files"]
                    handler = payload.get("Handler")
                elif kind == "FunctionalOption":
                    if cfg_version is None:
                        cfg_version = _configuration_version(cfg_dir,
                                                             registry_bytes,
                                                             journal)
                    payload = flat.functional_option_payload(
                        ext_dir, name, target, registry_uuid, cfg_version,
                        journal=journal,
                        source_reference=_use_reference)
                    descriptor_bytes = payload["Descriptor"]
                    files = payload["Files"]
                    handler = payload.get("Handler")
                elif kind == "FunctionalOptionsParameter":
                    if cfg_version is None:
                        cfg_version = _configuration_version(cfg_dir,
                                                             registry_bytes,
                                                             journal)
                    payload = flat.functional_options_parameter_payload(
                        ext_dir, name, target, registry_uuid, cfg_version,
                        journal=journal,
                        source_reference=_use_reference)
                    descriptor_bytes = payload["Descriptor"]
                    files = payload["Files"]
                    handler = payload.get("Handler")
                elif kind in ("DefinedType", "SessionParameter"):
                    if cfg_version is None:
                        cfg_version = _configuration_version(cfg_dir,
                                                             registry_bytes,
                                                             journal)
                    build = (flat.defined_type_payload
                             if kind == "DefinedType"
                             else flat.session_parameter_payload)
                    payload = build(ext_dir, name, target, registry_uuid,
                                    cfg_version, journal=journal,
                                    source_reference=_source_reference)
                    descriptor_bytes = payload["Descriptor"]
                    files = payload["Files"]
                    handler = payload.get("Handler")
                elif kind in ("ScheduledJob", "EventSubscription"):
                    if cfg_version is None:
                        cfg_version = _configuration_version(cfg_dir,
                                                             registry_bytes,
                                                             journal)
                    if kind == "EventSubscription":
                        payload = flat.event_subscription_payload(
                            ext_dir, name, target, registry_uuid, cfg_version,
                            journal=journal,
                            handler_reference=_defer_handler,
                            source_reference=_source_reference)
                        descriptor_bytes = payload["Descriptor"]
                        files = payload["Files"]
                        handler = payload.get("Handler")
                    else:
                        payload = flat.scheduled_job_payload(
                            ext_dir, name, target, registry_uuid, cfg_version,
                            journal=journal,
                            handler_reference=_defer_handler)
                        descriptor_bytes = payload["Descriptor"]
                        files = payload["Files"]
                        handler = payload.get("Handler")
                elif kind == "XDTOPackage":
                    directory = directories[kind]

                    def _xdto_payload(candidate_target):
                        return xdto_module.package_payload(
                            ext_dir, name, candidate_target, registry_uuid,
                            cfg_dir, cfg_props, journal=journal,
                            source_reference=_use_reference,
                            type_reference=_source_reference)

                    _source_uuid = (element.get("uuid")
                                    if element is not None else None)
                    _uuid, uid_target = _flat_uuid_target(
                        kind, cfg_dir, cfg_props, registry_uuid, journal,
                        _source_uuid)
                    handler = None
                    if uid_target is not None:
                        payload = _xdto_payload(uid_target)
                        validation_files = payload.get("ValidationFiles")
                        validation_watch = payload.get("ValidationWatch")
                        descriptor_bytes = payload["Descriptor"]
                        files = payload["Files"]
                        current_path = os.path.join(
                            cfg_dir, directory, uid_target + ".xml")
                        if journal is not None:
                            current_bytes = _read(current_path, journal,
                                                  cfg_dir)
                        else:
                            current_bytes = (_read(current_path)
                                             if os.path.isfile(current_path)
                                             else None)
                        if current_bytes is None:
                            fail("missing descriptor %s/%s.xml; nothing was "
                                 "written" % (directory, uid_target))
                        if not _flat_equal(kind, current_bytes,
                                           descriptor_bytes):
                            fail("XDTOPackage descriptor differs: %s; nothing "
                                 "was written" % uid_target)
                        extras = _flat_extra_files(cfg_dir, directory,
                                                   uid_target, files, journal)
                        missing = []
                        differing = []
                        for rel, data in sorted(files.items()):
                            path = os.path.join(cfg_dir, directory, uid_target,
                                                *rel.split("/"))
                            if journal is not None:
                                current = _read(path, journal, cfg_dir)
                            else:
                                current = (_read(path)
                                           if os.path.isfile(path) else None)
                            if current is None:
                                missing.append(rel)
                            elif current != data:
                                differing.append(rel)
                        if extras or differing:
                            fail("existing files differ: %s; nothing was "
                                 "written"
                                 % ", ".join(sorted(extras + differing)))
                        target = uid_target
                        already_name = uid_target
                        already = True
                        register_value = None
                        entry_warnings = []
                        enum_force_write = False
                        descriptor_bytes = current_bytes
                        if missing:
                            partial = True
                            files = {rel: files[rel] for rel in missing}
                        else:
                            partial = False
                            files = {}
                    else:
                        matches = []
                        uncertain = []
                        for candidate in _bsl_index.find_names_in(
                                cfg_pools.get(kind, []), name, prefix):
                            current_path = os.path.join(cfg_dir, directory,
                                                        candidate + ".xml")
                            if journal is not None:
                                current_bytes = _read(current_path, journal,
                                                      cfg_dir)
                            else:
                                current_bytes = (
                                    _read(current_path)
                                    if os.path.isfile(current_path) else None)
                            if current_bytes is None:
                                fail("missing descriptor %s/%s.xml; nothing "
                                     "was written" % (directory, candidate))
                            candidate_payload = _xdto_payload(candidate)
                            candidate_files = candidate_payload["Files"]
                            extras = _flat_extra_files(
                                cfg_dir, directory, candidate,
                                candidate_files, journal)
                            missing = []
                            differing = []
                            for rel, data in sorted(candidate_files.items()):
                                path = os.path.join(
                                    cfg_dir, directory, candidate,
                                    *rel.split("/"))
                                if journal is not None:
                                    current = _read(path, journal, cfg_dir)
                                else:
                                    current = (_read(path)
                                               if os.path.isfile(path) else None)
                                if current is None:
                                    missing.append(rel)
                                elif current != data:
                                    differing.append(rel)
                            if _flat_equal(kind, current_bytes,
                                           candidate_payload["Descriptor"]):
                                if extras or differing or missing:
                                    uncertain.append(candidate)
                                else:
                                    matches.append((candidate, current_bytes,
                                                    candidate_payload))
                        if len(matches) == 1 and not uncertain:
                            candidate, current_bytes, matched_payload = \
                                matches[0]
                            validation_files = matched_payload.get(
                                "ValidationFiles")
                            validation_watch = matched_payload.get(
                                "ValidationWatch")
                            target = candidate
                            already_name = candidate
                            already = True
                            partial = False
                            register_value = None
                            entry_warnings = []
                            enum_force_write = False
                            descriptor_bytes = current_bytes
                            files = {}
                        elif matches or uncertain:
                            listed = ", ".join(
                                [item[0] for item in matches] + uncertain)
                            fail("check matching objects: %s; nothing was "
                                 "written" % listed)
                        else:
                            collision = _flat_unregistered_uuid(
                                cfg_dir, directory, kind, cfg_props,
                                registry_uuid, _source_uuid, journal)
                            if collision is not None:
                                fail("XDTOPackage UUID %s exists in an "
                                     "unregistered descriptor; nothing was "
                                     "written" % collision)
                            dev_prefixes, add_dev = _own_settings()
                            choice = form_diff_mod.get_target_name(
                                name, prefix,
                                _flat_taken(cfg_dir, directory, cfg_props,
                                            kind, journal),
                                add_dev, dev_prefixes)
                            if choice.get("Taken"):
                                fail("name taken in configuration (%s); "
                                     "nothing was written"
                                     % choice.get("Note"))
                            target = choice["Name"]
                            payload = _xdto_payload(target)
                            validation_files = payload.get("ValidationFiles")
                            validation_watch = payload.get("ValidationWatch")
                            descriptor_bytes = payload["Descriptor"]
                            files = payload["Files"]
                            already_name = None
                            already = False
                            partial = False
                            register_value = target
                            entry_warnings = []
                            enum_force_write = True
                else:
                    payload = template.template_payload(
                        ext_dir, name, target, prefix, cfg_pools, cfg_dir,
                        existing_uuid, registry_uuid, root_own,
                        root_provisional, root_bindings, root_source_ids,
                        journal=journal)
                    descriptor_bytes = payload["Descriptor"]
                    files = payload["Files"]
                    template_type = payload.get("TemplateType")
            except (catalog.CatalogRefusal, template.TemplateRefusal,
                    command_module.CommandRefusal,
                    xdto_module.XdtoRefusal,
                    flat.FlatRefusal, children.ChildRefusal) as exc:
                fail("%s: %s; nothing was written" % (name, exc))
            if descriptor_bytes:
                # An inline child plans no standalone descriptor.
                _parse_element(descriptor_bytes)
            if already_name is not None and handler is None \
                    and kind not in ("Enum", "XDTOPackage"):
                current_path = os.path.join(cfg_dir, directory,
                                            already_name + ".xml")
                current_bytes = _read_required(current_path, journal, cfg_dir)
                flat_files_checked = False
                if kind in _FLAT_KINDS:
                    same = _flat_equal(kind, current_bytes, descriptor_bytes)
                    if same and kind not in ("Bot", "WSReference",
                                             "Sequence", "WebService",
                                             "HTTPService", "CommonForm",
                                             "Style", "SettingsStorage",
                                             "FilterCriterion",
                                             "DocumentJournal", "Role",
                                             "Subsystem",
                                             "ExternalDataSource",
                                             "IntegrationService"):
                        # Bot payload equality (descriptor + module code key +
                        # extras) was already verified against the full payload
                        # in its matrix; `files` holds only the missing subset.
                        same = _flat_payload_matches(
                            kind, cfg_dir, directory, already_name, files,
                            journal)
                    flat_files_checked = True
                else:
                    same = _semantic(current_bytes) == _semantic(descriptor_bytes)
                if not same:
                    fail("object %s is already registered with a different payload; "
                         "refusing to overwrite" % already_name)
                for rel, data in ([] if flat_files_checked
                                  else sorted(files.items())):
                    cfg_file = os.path.join(cfg_dir, directory, already_name,
                                            *rel.split("/"))
                    if journal is not None:
                        current_file = _read(cfg_file, journal, cfg_dir)
                    elif os.path.isfile(cfg_file):
                        current_file = _read(cfg_file)
                    else:
                        current_file = None
                    if current_file is None:
                        fail("object %s is already registered with a different "
                             "payload; refusing to overwrite" % already_name)
                    if rel.startswith("Forms/"):
                        same_file = children.equal_form_file(
                            rel, current_file, data, cfg_file)
                    else:
                        same_file = current_file == data
                    if not same_file:
                        fail("object %s is already registered with a different "
                             "payload; refusing to overwrite" % already_name)
        already = already_name is not None
        if not already and kind in _FLAT_KINDS:
            # Reuse the strict payload scanner: it guards the whole folder path
            # (file/FIFO/dangling link roots are refused there) and reports an
            # existing configuration file, which canonical PowerShell answers
            # with MANUAL "check matching objects".
            if not _flat_payload_matches(kind, cfg_dir, directory, target, {},
                                         journal):
                fail("target folder already has files: %s; check matching "
                     "objects; nothing was written"
                     % os.path.join(cfg_dir, directory, target))
        if not already:
            existing = [os.path.join(cfg_dir, directory, target + ".xml")]
            if files:
                existing += [os.path.join(cfg_dir, _object_dir(kind, target),
                                          *rel.split("/"))
                             for rel in sorted(files)]
            for path in existing:
                if os.path.islink(path):
                    fail("target is a symbolic link: %s" % path)
                if os.path.lexists(path):
                    info = os.stat(path)
                    if info.st_nlink > 1:
                        fail("target is a hardlink (nlink=%d): %s"
                             % (info.st_nlink, path))
                    fail("target %s already exists but is not registered in "
                         "Configuration.xml; refusing to overwrite" % target)
        if already:
            cfg_descriptor = os.path.join(cfg_dir, rel_descriptor.rsplit("/", 1)[0],
                                          already_name + ".xml")
            if not os.path.isfile(cfg_descriptor):
                fail("object is registered but its descriptor is missing: %s"
                     % cfg_descriptor)
            current = _parse_element(_read_required(cfg_descriptor, journal, cfg_dir))
            expected = _parse_element(descriptor_bytes)
            if handler is None and kind != "Enum" and (
                    current is None or expected is None
                    or md._unit_signature(current) != md._unit_signature(expected)):
                fail("object %s is already registered with a different payload; "
                     "refusing to overwrite" % already_name)
            if kind == "CommonModule":
                regression = os.path.join(cfg_dir, "CommonModules", already_name,
                                          "Ext", "Module.bsl")
                if journal is not None:
                    current_module = _read(regression, journal, cfg_dir)
                else:
                    current_module = (_read(regression)
                                      if os.path.isfile(regression) else None)
                if current_module is None:
                    fail("module %s is registered but its module file is "
                         "missing: %s; nothing was written"
                         % (already_name, regression))
                if current_module != module:
                    appended = _append_missing_methods(
                        regression, current_module, projected_lines, name)
                    if appended is not None:
                        module = appended
                        partial = True
        expected = {entry_rel: (
            _read(os.path.join(cfg_dir, entry_rel), journal, cfg_dir)
            if journal is not None
            else (None if not os.path.isfile(os.path.join(cfg_dir, entry_rel))
                  else _read(os.path.join(cfg_dir, entry_rel))))
            for entry_rel in (
                [("%s/%s.xml" % (directory, target))]
                + (["CommonModules/%s/Ext/Module.bsl" % target]
                   if kind == "CommonModule" else [])
                + ["%s/%s" % (_object_dir(kind, target), rel)
                   for rel in sorted(files)])}
        if kind == "XDTOPackage" and validation_watch:
            expected.update(validation_watch)

        entry = {
            "Name": name, "Kind": kind, "Target": target,
            "ObjectDir": _object_dir(kind, target),
            "Expected": (enum_expected if kind == "Enum" else expected),
            "Descriptor": descriptor_bytes,
            "Module": module,
            "Files": files,
            "TemplateManifest": locals().get("template_manifest"),
            "RelDescriptor": "%s/%s.xml" % (directory, target),
            "RelModule": (
                ("%s/%s/Ext/%s" % (directory, target,
                                   "Module.bsl" if kind == "CommonModule"
                                   else "CommandModule.bsl"))
                if kind in ("CommonModule", "CommonCommand") else None),
            "Register": (register_value
                         if kind in ("Enum", "XDTOPackage", "PaletteColor")
                         else target),
            "RegisterKind": kind,
            "ExpectedUuid": _expected_uuid(cfg_dir, directory, already_name,
                                           kind, journal),
            "Already": already,
            "Partial": partial,
            "Handler": handler,
            "TemplateType": template_type,
            "ValidationFiles": validation_files,
            "Warnings": entry_warnings,
            "ForceWrite": enum_force_write,
        }
        plan.append(entry)
        if handler is not None:
            pending_handlers.append(entry)
        root_bindings["%s.%s" % (kind, name)] = target
    for entry in pending_handlers:
        handler = entry["Handler"]
        resolved, validation = _resolve_transfer_handler(
            handler.get("Value") or "", prefix, plan, cfg_dir, cfg_pools,
            journal, root_own, root_provisional, root_bindings)
        handler["Node"].text = resolved
        entry["ValidationFiles"] = validation
        descriptor = etree.tostring(handler["Root"], xml_declaration=False,
                                    encoding="UTF-8")
        _parse_element(descriptor)
        entry["Descriptor"] = descriptor
        if entry["Already"]:
            current_path = os.path.join(cfg_dir, entry["RelDescriptor"])
            current_bytes = _read_required(current_path, journal, cfg_dir)
            if not _flat_equal(entry["Kind"], current_bytes, descriptor):
                fail("object %s is already registered with a different payload; "
                     "refusing to overwrite" % entry["Target"])
            for rel, data in sorted((entry.get("Files") or {}).items()):
                cfg_file = os.path.join(cfg_dir, entry["ObjectDir"],
                                        *rel.split("/"))
                if journal is not None:
                    same = _read(cfg_file, journal, cfg_dir) == data
                else:
                    same = os.path.isfile(cfg_file) and _read(cfg_file) == data
                if not same:
                    fail("object %s is already registered with a different "
                         "payload; refusing to overwrite" % entry["Target"])
    # Own Report/DataProcessor entries are complete plan entries before the
    # global-call gate, so a bare call inside their modules is validated by the
    # same single rootMethodBlocks pass as every other own kind.
    cfg_version = _configuration_version(cfg_dir, registry_bytes, journal)
    for obj in objects:
        kind, name = obj["Type"], obj["Name"]
        if kind not in STRUCTURED_KINDS:
            continue
        info = object_targets.get((kind, name))
        if info is None:
            continue
        target = info["Target"]
        if target.lower() in targets and targets[target.lower()] != name:
            fail("two extension objects converge on one target name: %s (%s, %s)"
                 % (target, targets[target.lower()], name))
        targets[target.lower()] = name
        maps = _maps_patched(ext_dir, cfg_dir, prefix, journal=journal,
                             root_own=root_own,
                             root_provisional=root_provisional,
                             root_bindings=root_bindings) or {}
        common_module_ref = _common_module_resolver(
            {item["Name"] for item in ext_props["Objects"]
             if item["Type"] == "CommonModule"},
            prefix, cfg_pools, cfg_dir, journal, root_provisional,
            root_bindings)
        previous_owner = current_global_owner[0]
        current_global_owner[0] = "%s.%s" % (kind, name)
        try:
            entry = structured.plan_entry(
                ext_dir, cfg_dir, kind, name, target,
                structured_candidates.get((kind, name)) or [],
                bool(structured_known.get((kind, name))), prefix, cfg_pools,
                registry_uuid, journal, maps, common_module_ref,
                _style_reference, _use_reference, _source_reference,
                _global_call_ref, cfg_version=cfg_version,
                movements_ref=(lambda register_name: _movements_ref(
                    "%s.%s" % (kind, name), register_name)),
                registrar_check=registrar_check)
        except (structured.StructuredRefusal, flat.FlatRefusal,
                children.ChildRefusal) as exc:
            # The payload helpers own the strict source scanners; a refusal they
            # raise is the canonical plan-level error for this object, never an
            # escaping traceback.
            fail("%s.%s: %s; nothing was written" % (kind, name, exc))
        finally:
            current_global_owner[0] = previous_owner
        # The chosen candidate is the plan target, but the pre-plan provisional
        # stays untouched: dependent objects projected earlier in this pass used
        # it, and the outer loop must see finals != provisionals to run a clean
        # second pass with this target forced first (PS rootProvisional re-plan).
        object_targets[(kind, name)]["Target"] = entry["Target"]
        root_bindings["%s.%s" % (kind, name)] = entry["Target"]
        plan.append(entry)
    planned_ids = {}
    for entry in plan:
        if entry["Kind"] not in STRUCTURED_KINDS:
            continue
        root_element = next((child for child in etree.fromstring(
            entry["Descriptor"]) if isinstance(child.tag, str)), None)
        uuid = root_element.get("uuid") if root_element is not None else None
        if not uuid:
            continue
        if uuid.lower() in planned_ids:
            fail("%s.%s and %s.%s project to the same UUID %s; nothing was "
                 "written" % (planned_ids[uuid.lower()][0],
                              planned_ids[uuid.lower()][1],
                              entry["Kind"], entry["Name"], uuid))
        planned_ids[uuid.lower()] = (entry["Kind"], entry["Name"])
    _reject_style_self(style_first, style_self)
    _reject_defined_type_cycles(plan)
    _validate_global_calls(deferred_global, plan, cfg_dir, journal, prefix,
                           cfg_pools, root_own, root_provisional,
                           root_bindings)
    finals = {(entry["Kind"], entry["Name"]): entry["Target"]
              for entry in plan
              if entry["Kind"] in (("Enum", "CommonAttribute",
                                   "CommonCommand", "PaletteColor",
                                   "StyleItem", "Bot", "WSReference",
                                   "Sequence", "WebService",
                                   "HTTPService", "CommonForm", "Style",
                                   "SettingsStorage", "FilterCriterion",
                                   "DocumentJournal") + STRUCTURED_KINDS)}
    provisionals = {("Enum", name): pre["Target"]
                    for name, pre in enum_preplans.items()}
    provisionals.update(commonattr_provisionals)
    provisionals.update(command_provisionals)
    provisionals.update(palette_provisionals)
    provisionals.update(styleitem_provisionals)
    provisionals.update(bot_provisionals)
    provisionals.update(wsreference_provisionals)
    provisionals.update(sequence_provisionals)
    provisionals.update(webservice_provisionals)
    provisionals.update(httpservice_provisionals)
    provisionals.update(commonform_provisionals)
    provisionals.update(style_provisionals)
    provisionals.update(settings_provisionals)
    provisionals.update(filter_provisionals)
    provisionals.update(journal_provisionals)
    provisionals.update(structured_provisionals)
    if child_selections:
        previous_global_owner = current_global_owner[0]
        try:
            child_entries = child_plan.build_entries(
                ext_dir, cfg_dir, name_filter, journal=journal,
                cfg_props=cfg_props, ext_props=ext_props, prefix=prefix,
                maps=_catalog_maps(ext_dir, cfg_dir, prefix,
                                   journal=journal) or {},
                callbacks={
                    "source_reference": _use_reference,
                    "type_reference": _source_reference,
                    "style_reference": _style_reference,
                    "global_call_ref": _global_call_ref,
                    "global_call_owner": lambda owner_id:
                        current_global_owner.__setitem__(0, owner_id),
                    "common_module_ref": _common_module_resolver(
                        {obj["Name"] for obj in ext_props["Objects"]
                         if obj["Type"] == "CommonModule"},
                        prefix, cfg_pools, cfg_dir, journal,
                        root_provisional, root_bindings)})
            child_plan.apply_status_failures(child_entries)
        except child_plan.ChildPlanError as exc:
            fail("%s; nothing was written" % exc)
        finally:
            current_global_owner[0] = previous_global_owner
        plan.extend(child_entries)
        # Child form modules defer their bare global calls too: the dependency
        # gate runs again once those plan entries exist (PS rootMethodBlocks).
        _validate_global_calls(deferred_global, plan, cfg_dir, journal, prefix,
                               cfg_pools, root_own, root_provisional,
                               root_bindings)
    return plan, finals, provisionals


_XR_NS = "http://v8.1c.ru/8.3/xcf/readable"
_FLAT_KINDS = ("CommonPicture", "StyleItem", "Style", "SettingsStorage",
               "FilterCriterion", "DocumentJournal",
               "Bot", "WSReference",
               "Sequence", "WebService", "HTTPService", "CommonForm",
               "Style",
               "ScheduledJob", "EventSubscription",
               "DefinedType", "SessionParameter", "FunctionalOptionsParameter",
               "FunctionalOption", "Constant", "DocumentNumerator",
               "CommandGroup", "CommonAttribute", "PaletteColor",
               "Role", "Subsystem", "ExternalDataSource",
               "IntegrationService")


# Mixed-route selections that must share one source journal. Derived from the
# kind tuples so a new kind cannot silently drop out of the shared journal.
MIXED_SHARED_PREFIXES = (
    "commonmodule.", "commontemplate.", "catalog.", "commonpicture.",
    "styleitem.", "xdtopackage.", "palettecolor.",
) + tuple("%s." % kind.lower() for kind in STRUCTURED_KINDS + _FLAT_KINDS)


def _comparison_root(data):
    """Descriptors are re-parsed here: use the project's secure parser and DTD guard."""
    import _cfe_transfer_bsl_context as bsl_context
    try:
        root = etree.fromstring(data, bsl_context._xml_parser())
    except Exception:  # noqa: BLE001
        return None
    info = root.getroottree().docinfo
    if info.doctype or info.internalDTD is not None:
        return None
    return root


def _flat_prop_node(root, prop):
    """First md:Properties/md:<prop> child, as SelectSingleNode does."""
    element = next((child for child in root if isinstance(child.tag, str)), None)
    properties = md.md_props(element) if element is not None else None
    if properties is None:
        return None
    for child in properties:
        if isinstance(child.tag, str) \
                and etree.QName(child.tag).localname == prop:
            return child
    return None


def _same_bsl_code(path, planned, current):
    """Test-CatalogFileEqual for a BSL payload: the root object code key."""
    import _cfe_transfer_bsl as bsl_module
    planned_lines = form_bsl.BslFile.from_bytes(path, planned).lines
    current_lines = form_bsl.BslFile.from_bytes(path, current).lines
    return (bsl_module.root_object_code_key(planned_lines)
            == bsl_module.root_object_code_key(current_lines))


def _md_properties(root):
    """First md:Properties element (SelectSingleNode md:Properties), or None."""
    element = next((child for child in root if isinstance(child.tag, str)),
                   None)
    if element is None:
        return None
    return next((child for child in element if isinstance(child.tag, str)
                 and etree.QName(child.tag).localname == "Properties"
                 and (etree.QName(child.tag).namespace or "") == md.MD_NS),
                None)


def _md_child(parent, name):
    """First md:<name> child (SelectSingleNode md:<name>), or None."""
    if parent is None:
        return None
    return next((child for child in parent if isinstance(child.tag, str)
                 and etree.QName(child.tag).localname == name
                 and (etree.QName(child.tag).namespace or "") == md.MD_NS),
                None)


def _drop_empty_md_picture(root):
    """Bot equality: drop the first empty md:Properties/md:Picture.

    Canonical SelectSingleNode path: md:Properties/md:Picture[not(*) and
    not(@*) and not(normalize-space())] evaluated on the object element, i.e.
    the first *matching* Picture in document order (across Properties blocks),
    not the first Picture with a later predicate check.
    """
    element = next((child for child in root if isinstance(child.tag, str)),
                   None)
    if element is None:
        return
    found = element.xpath(
        "md:Properties/md:Picture[not(*) and not(@*) "
        "and not(normalize-space())]", namespaces={"md": md.MD_NS})
    if found:
        found[0].getparent().remove(found[0])


def _blank_bsl(path, data):
    """True when the module has no code text (UTF-8 + optional BOM only).

    The port decodes UTF-8 only, like Read-BslFile; any other encoding raises
    FormBslError here, so the transfer fails closed before writing. PowerShell
    would mis-decode such bytes instead of raising, so this is a stricter
    port-side guard, not a claimed canonical encoding rule.
    """
    lines = form_bsl.BslFile.from_bytes(path, data).lines
    return not "".join(lines).strip()


def _catalog_key_data(data, drop_defaults=False):
    """Get-CatalogNodeKey over a body/form payload (uuid/xr ids ignored)."""
    root = _comparison_root(data)
    if root is None:
        return None
    element = root
    if element is None:
        return None
    if drop_defaults:
        for node in list(element.xpath(
                "*[local-name()='ChildItems' or local-name()='Attributes']"
                "[not(*) and not(@*) and not(normalize-space())]")):
            node.getparent().remove(node)
        for node in list(element.xpath(
                "*[local-name()='AutoCommandBar']/*[local-name()='Autofill']"
                "[text()='true' and not(*) and not(@*)]")):
            node.getparent().remove(node)
    for node in list(element.iter()):
        if not isinstance(node.tag, str):
            continue
        node.attrib.pop("uuid", None)
        if etree.QName(node.tag).localname in ("TypeId", "ValueId") \
                and (etree.QName(node.tag).namespace or "") == _XR_NS:
            parent = node.getparent()
            if parent is not None:
                parent.remove(node)
    for records in element.xpath(
            "descendant-or-self::md:Properties/md:RegisterRecords",
            namespaces={"md": md.MD_NS}):
        children = [child for child in records
                    if isinstance(child.tag, str)]
        for child in children:
            records.remove(child)
        for child in sorted(children,
                            key=lambda item: item.xpath("string(.)") or ""):
            records.append(child)
    xsi = "{http://www.w3.org/2001/XMLSchema-instance}"
    for fill in element.xpath(
            "descendant-or-self::md:AccountingFlag/md:Properties/md:FillValue"
            "|descendant-or-self::md:ExtDimensionAccountingFlag"
            "/md:Properties/md:FillValue",
            namespaces={"md": md.MD_NS}):
        # PS 4343 `-not $fill.InnerText`: whitespace text is non-empty there,
        # so only a truly empty FillValue is normalized.
        if fill.xpath("string(.)") or "":
            continue
        declared = fill.get(xsi + "type")
        if not declared:
            continue
        # PS 4343 `-split ':', 2` with `$type.Count -eq 2`: an unprefixed
        # QName never matches, whatever the default namespace is.
        parts = declared.split(":", 1)
        if len(parts) != 2:
            continue
        prefix, local = parts
        if local != "string":
            continue
        # PS 4344: the prefix is literally `xs` or resolves to XMLSchema.
        if not (prefix == "xs"
                or (fill.nsmap or {}).get(prefix)
                == "http://www.w3.org/2001/XMLSchema"):
            continue
        fill.attrib.pop(xsi + "type", None)
        fill.set(xsi + "nil", "true")
    return md.node_canon(element)


def _common_form_body_key(data):
    return _catalog_key_data(data, drop_defaults=True)


def _md_flat_prop_node(root, prop):
    """MD-exact type node: first md:Properties/md:<prop> in document order."""
    element = next((child for child in root if isinstance(child.tag, str)),
                   None)
    if element is None or prop not in ("Type", "TypeSet"):
        return None
    found = element.xpath("md:Properties/md:%s" % prop,
                          namespaces={"md": md.MD_NS})
    return found[0] if found else None


def _flat_equal(kind, current_bytes, planned_bytes):
    """Test-FlatMetadataEqual: the type model is compared, then the node is dropped.

    Only the flat kinds use this comparison; ``Properties/Source`` is the node for
    EventSubscription, ``Properties/Type`` for the others — exactly one node, the
    first match. A parse failure is a difference, never a bypass.
    """
    if kind not in _FLAT_KINDS and kind != "XDTOPackage":
        return _semantic(current_bytes) == _semantic(planned_bytes)
    current_root = _comparison_root(current_bytes)
    planned_root = _comparison_root(planned_bytes)
    if current_root is None or planned_root is None:
        return False
    if kind == "Bot":
        _drop_empty_md_picture(current_root)
        _drop_empty_md_picture(planned_root)
    if kind in ("Bot", "WSReference", "Sequence", "WebService",
                "HTTPService", "CommonForm"):
        prop_node = _md_flat_prop_node
    else:
        prop_node = _flat_prop_node
    prop = "Source" if kind == "EventSubscription" else "Type"
    current_node = prop_node(current_root, prop)
    planned_node = prop_node(planned_root, prop)
    if (current_node is None) != (planned_node is None):
        return False
    if current_node is not None:
        # PS calls Test-MdTypeModelEqual(source, target) and model_equal is
        # asymmetric (count + subset test): the planned (extension) model goes
        # first, the configuration model second.
        if not md.model_equal(md.type_model(planned_node, ""),
                              md.type_model(current_node, "")):
            return False
        for node in (current_node, planned_node):
            node.getparent().remove(node)
    # Get-CatalogNodeKey: unqualified uuid attributes and xr-namespaced
    # TypeId/ValueId descendants are ignored; anything else stays meaningful.
    canonical = []
    for root in (current_root, planned_root):
        element = next((child for child in root
                        if isinstance(child.tag, str)), None)
        if element is None:
            return False
        for node in list(element.iter()):
            if not isinstance(node.tag, str):
                continue
            node.attrib.pop("uuid", None)
            if etree.QName(node.tag).localname in ("TypeId", "ValueId") \
                    and (etree.QName(node.tag).namespace or "") == _XR_NS:
                parent = node.getparent()
                if parent is not None:
                    parent.remove(node)
        canonical.append(md.node_canon(element))
    return canonical[0] == canonical[1]


def _guard_target_folder(cfg_dir, *parts):
    """Existing read guard: every component must exist-or-absent and be plain."""
    try:
        return bsl_context._safe_path(cfg_dir, *parts)
    except bsl_context.ContextError as exc:
        fail("target folder is not a plain directory: %s; nothing was written"
             % exc)


def _flat_extra_files(cfg_dir, directory, target, files, journal):
    """Canonical `$different`: configuration files the plan does not cover."""
    folder = os.path.join(cfg_dir, directory, target)
    _guard_target_folder(cfg_dir, directory, target)
    try:
        info = os.lstat(folder)
    except FileNotFoundError:
        return []
    except OSError as exc:
        fail("cannot inspect %s: %s; nothing was written" % (folder, exc))
    if stat.S_ISLNK(info.st_mode):
        fail("target folder is a symbolic link: %s; nothing was written"
             % folder)
    if not stat.S_ISDIR(info.st_mode):
        fail("target folder is not a directory: %s; nothing was written"
             % folder)
    planned = {rel for rel in (files or {})}
    different = []
    stack = [folder]
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError as exc:
            fail("cannot inspect %s: %s; nothing was written" % (current, exc))
        for entry in entries:
            try:
                entry_info = entry.stat(follow_symlinks=False)
            except OSError as exc:
                fail("cannot inspect %s: %s; nothing was written"
                     % (entry.path, exc))
            if stat.S_ISLNK(entry_info.st_mode):
                fail("target folder contains a symbolic link: %s; nothing "
                     "was written" % entry.path)
            if stat.S_ISDIR(entry_info.st_mode):
                stack.append(entry.path)
                continue
            if not stat.S_ISREG(entry_info.st_mode):
                fail("target folder contains a non-regular file: %s; nothing "
                     "was written" % entry.path)
            rel = os.path.relpath(entry.path, folder).replace(os.sep, "/")
            if rel not in planned:
                different.append(rel)
    return sorted(different)


def _flat_known_files(cfg_dir, directory, candidate, files, journal):
    """Canonical known-UUID file classes: missing, differing, extra."""
    missing = []
    differing = []
    for rel, data in sorted(files.items()):
        path = os.path.join(cfg_dir, directory, candidate, *rel.split("/"))
        if journal is not None:
            current = _read(path, journal, cfg_dir)
        else:
            current = _read(path) if os.path.isfile(path) else None
        if current is None:
            missing.append(rel)
        elif rel.endswith(".bsl"):
            if not _same_bsl_code(path, data, current):
                differing.append(rel)
        elif current != data:
            differing.append(rel)
    extras = _flat_extra_files(cfg_dir, directory, candidate, files, journal)
    return missing, differing, extras


def _flat_unregistered_uuid(cfg_dir, directory, kind, cfg_props, registry_uuid,
                            source_uuid, journal):
    """Canonical: a descriptor with the transfer uuid outside the registry."""
    if not source_uuid:
        return None
    uuid = md.metadata_transfer_uuid(kind, source_uuid, registry_uuid)
    registered = {obj["Name"].lower() for obj in cfg_props.get("Objects") or ()
                  if obj.get("Type") == kind}
    folder = os.path.join(cfg_dir, directory)
    _guard_target_folder(cfg_dir, directory)
    try:
        entries = list(os.scandir(folder))
    except FileNotFoundError:
        return None
    except OSError as exc:
        fail("cannot inspect %s folder: %s; nothing was written"
             % (directory, exc))
    for entry in entries:
        if not entry.name.lower().endswith(".xml"):
            continue
        if entry.name[:-4].lower() in registered:
            continue
        try:
            info = entry.stat(follow_symlinks=False)
        except OSError as exc:
            fail("cannot inspect %s: %s; nothing was written"
                 % (entry.path, exc))
        if stat.S_ISLNK(info.st_mode):
            fail("%s folder contains a symbolic link: %s; nothing was written"
                 % (directory, entry.path))
        if not stat.S_ISREG(info.st_mode):
            continue
        data = _read(entry.path, journal, cfg_dir)
        element = _parse_element(data)
        if element is not None \
                and (element.get("uuid") or "").lower() == uuid.lower():
            return entry.name
    return None


def _flat_payload_matches(kind, cfg_dir, directory, target, files, journal):
    """Canonical flat payload check: planned files equal, no extra configuration file."""
    import _cfe_transfer_bsl as bsl_module
    folder = os.path.join(cfg_dir, directory, target)
    for rel, data in sorted(files.items()):
        path = os.path.join(cfg_dir, directory, target, *rel.split("/"))
        if journal is not None:
            existing = _read(path, journal, cfg_dir)
        else:
            existing = _read(path) if os.path.isfile(path) else None
        if existing is None:
            return False
        if rel.endswith(".bsl"):
            planned = form_bsl.BslFile.from_bytes(path, data).lines
            current = form_bsl.BslFile.from_bytes(path, existing).lines
            if bsl_module.root_object_code_key(planned) \
                    != bsl_module.root_object_code_key(current):
                return False
        elif existing != data:
            return False
    planned_rels = set(files)
    # Guard the whole folder path before any scan: _safe_path lstats every
    # component, so a symlinked folder (or ancestor) is refused even when the
    # folder is empty and no planned file was read.
    _guard_target_folder(cfg_dir, directory, target)
    try:
        root_info = os.lstat(folder)
    except FileNotFoundError:
        return not planned_rels       # absence is fine only for a descriptor-only object
    except OSError as exc:
        fail("cannot inspect target folder %s: %s; nothing was written"
             % (folder, exc))
    if stat.S_ISLNK(root_info.st_mode):
        fail("target folder is a symbolic link: %s; nothing was written" % folder)
    if not stat.S_ISDIR(root_info.st_mode):
        fail("target folder is not a directory: %s; nothing was written" % folder)
    stack = [folder]
    while stack:
        current = stack.pop()
        rel = os.path.relpath(current, cfg_dir).replace(os.sep, "/")
        _guard_target_folder(cfg_dir, *rel.split("/"))
        try:
            entries = list(os.scandir(current))
        except FileNotFoundError:
            fail("target folder entry disappeared: %s; nothing was written"
                 % current)
        except OSError as exc:
            fail("cannot inspect target folder %s: %s; nothing was written"
                 % (current, exc))
        for entry in entries:
            try:
                info = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                fail("target folder entry disappeared: %s; nothing was written"
                     % entry.path)
            except OSError as exc:
                fail("cannot inspect target entry %s: %s; nothing was written"
                     % (entry.path, exc))
            if stat.S_ISLNK(info.st_mode):
                fail("target folder contains a symbolic link: %s; nothing was "
                     "written" % entry.path)
            if stat.S_ISDIR(info.st_mode):
                stack.append(entry.path)
            elif stat.S_ISREG(info.st_mode):
                rel = os.path.relpath(entry.path, folder).replace(os.sep, "/")
                if rel not in planned_rels:
                    return False
            else:
                fail("target folder entry is not a regular file: %s; nothing "
                     "was written" % entry.path)
    return True


def _resolve_transfer_handler(value, prefix, plan, cfg_dir, cfg_pools,
                              journal, root_own, root_provisional,
                              root_bindings):
    """Resolve-TransferHandler: a handler name in the configuration spelling."""
    import _cfe_transfer_bsl as bsl
    match = re.match(r"^((?:CommonModule\.)?)(\w+)\.(\w+)$",
                     (value or "").strip(), re.I)
    if not match:
        fail("unsupported handler reference: '%s'; nothing was written"
             % (value or ""))
    qualifier, module, method = match.groups()
    resolved = md.resolve_md_reference(
        "CommonModule.%s" % module, prefix, cfg_pools, cfg_dir, journal=journal,
        root=cfg_dir if journal is not None else None, root_own=root_own,
        root_provisional=root_provisional, root_bindings=root_bindings)
    if resolved.get("Status"):
        fail("%s; nothing was written" % resolved.get("Reason"))
    target = (resolved.get("Value") or "").split(".", 1)[1]
    service = os.path.join(cfg_dir, "CommonModules", target, "Ext", "Module.bsl")
    descriptor = os.path.join(cfg_dir, "CommonModules", target + ".xml")
    binary = os.path.join(cfg_dir, "CommonModules", target, "Ext", "Module.bin")
    # The binary guard applies to every provider, planned bytes included.
    if journal is not None:
        binary_present = _read(binary, journal, cfg_dir) is not None
    else:
        binary_present = os.path.isfile(binary)
    if binary_present:
        fail("%s: handler module is binary; nothing was written" % value)
    # The plan entry is identified by the RESOLVED target, not by the reference
    # spelling: a prefix-less handler ("Модуль.Х") must find the planned
    # "Расш_Модуль" entry once it resolves to the same configuration module.
    candidates = [item for item in plan if item["Kind"] == "CommonModule"
                  and (item.get("Target") or "").lower() == target.lower()]
    if len(candidates) > 1:
        fail("%s: ambiguous handler provider for %s; nothing was written"
             % (value, target))
    planned = candidates[0] if candidates else None
    if planned is not None and (planned.get("Partial") or not planned["Already"]):
        module_bytes = planned["Module"]
        descriptor_bytes = planned["Descriptor"]
    else:
        if journal is not None:
            module_bytes = _read(service, journal, cfg_dir)
            descriptor_bytes = _read(descriptor, journal, cfg_dir)
        else:
            module_bytes = _read(service) if os.path.isfile(service) else None
            descriptor_bytes = _read(descriptor) if os.path.isfile(descriptor) else None
    if module_bytes is None or descriptor_bytes is None:
        fail("waiting for handler %s; nothing was written" % value)
    lines = form_bsl.BslFile.from_bytes(service, module_bytes).lines
    names = bsl.proc_names(lines)
    hits = bsl.find_names_in(names, method, prefix)
    exact = [hit for hit in hits if hit.lower() == method.lower()]
    if exact:
        hits = exact
    if not hits:
        fail("waiting for handler %s; nothing was written" % value)
    if len(hits) > 1:
        fail("%s: ambiguous handler (%s); nothing was written"
             % (value, ", ".join(hits)))
    declaration = bsl.get_method_safe(lines, hits[0])
    if declaration is None or not bsl.is_export(lines, declaration):
        fail("%s: handler %s.%s is not a readable export; nothing was written"
             % (value, target, hits[0]))
    validation = [{"Rel": "CommonModules/%s.xml" % target,
                   "Bytes": descriptor_bytes},
                  {"Rel": "CommonModules/%s/Ext/Module.bsl" % target,
                   "Bytes": module_bytes}]
    return qualifier + target + "." + hits[0], validation


_TYPE_REF_RE = re.compile(r"cfg:(\w+)\.(\w+)")
_FORM_TAG_RE = re.compile(r"^(Default|Auxiliary)[A-Za-z]*Form$")
_FORM_SHAPES = ("Forms/%s.xml", "Forms/%s/Form.xml", "Forms/%s/Ext/Form.xml")
_COMMON_FORM_SHAPES = ("CommonForms/%s.xml", "CommonForms/%s/Ext/Form.xml",
                       "CommonForms/%s/Form.xml")
# meta-validate form_owner_dir_map: the kinds whose object can own the referenced form
_FORM_OWNER_DIRS = {
    "Catalog": "Catalogs", "Document": "Documents",
    "DocumentJournal": "DocumentJournals", "Enum": "Enums", "Report": "Reports",
    "DataProcessor": "DataProcessors",
    "InformationRegister": "InformationRegisters",
    "AccumulationRegister": "AccumulationRegisters",
    "AccountingRegister": "AccountingRegisters",
    "CalculationRegister": "CalculationRegisters",
    "ChartOfAccounts": "ChartsOfAccounts",
    "ChartOfCharacteristicTypes": "ChartsOfCharacteristicTypes",
    "ChartOfCalculationTypes": "ChartsOfCalculationTypes",
    "BusinessProcess": "BusinessProcesses", "Task": "Tasks",
    "ExchangePlan": "ExchangePlans", "SettingsStorage": "SettingsStorages",
    "FilterCriterion": "FilterCriteria", "ExternalDataSource": "ExternalDataSources",
}


def _stage_dependency_context(stage_dir, cfg_dir, journal, entries):
    """Stage the existing configuration objects the projected batch refers to.

    The validator resolves references against files of the configuration, so a
    self-contained stage carries the referenced descriptors and the form payload
    shapes it accepts (journaled read, never a raw copy). Only files of objects
    outside this batch are staged; a planned file already in the stage is kept.
    """
    import _cfe_transfer_md as md_module
    wanted = {}
    for entry in entries:
        if not entry["Descriptor"]:
            continue                # inline child: no standalone descriptor
        text = entry["Descriptor"].decode("utf-8", "replace")
        for kind, name in _TYPE_REF_RE.findall(text):
            base = md_module.type_ref_base(kind)
            directory = md_module.CHILD_TYPE_DIR.get(base)
            if directory:
                wanted.setdefault("%s/%s.xml" % (directory, name), ())
        element = _parse_element(entry["Descriptor"])
        if element is None:
            continue
        for node in element.iter():
            if not isinstance(node.tag, str):
                continue
            local = etree.QName(node.tag).localname
            if not _FORM_TAG_RE.match(local) and local != "ChoiceForm":
                continue
            reference = (node.text or "").strip()
            parts = reference.split(".")
            if len(parts) == 2 and parts[0] == "CommonForm":
                for shape in _COMMON_FORM_SHAPES:
                    wanted.setdefault(shape % parts[1], ())
                continue
            if len(parts) != 4 or parts[2] != "Form":
                continue
            directory = _FORM_OWNER_DIRS.get(parts[0])
            if directory is None:
                continue
            wanted.setdefault("%s/%s.xml" % (directory, parts[1]), ())
            for shape in _FORM_SHAPES:
                wanted.setdefault("%s/%s/%s" % (directory, parts[1],
                                                shape % parts[3]), ())
    for rel in sorted(wanted):
        target = os.path.join(stage_dir, *rel.split("/"))
        if os.path.exists(target):
            continue
        source = os.path.join(cfg_dir, *rel.split("/"))
        if journal is not None:
            data = _read(source, journal, cfg_dir)
        else:
            data = _read(source) if os.path.isfile(source) else None
        if data is None:
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as handle:
            handle.write(data)


def _confirm_staged_registrars(stage_dir, pending):
    """Confirm-StagedMetadataOwner 5644-5648: a recorder needs a staged Document."""
    for entry in pending:
        if entry["Kind"] not in REGISTER_KINDS:
            continue
        staged_owner = os.path.join(stage_dir, entry["RelDescriptor"])
        try:
            owner_root = flat._parse(_read_required(staged_owner),
                                     "staged register descriptor")
        except (flat.FlatRefusal, OSError) as exc:
            fail("%s; nothing was written" % exc)
        owner_element = next((item for item in owner_root
                              if isinstance(item.tag, str)), None)
        owner_props = md.md_props(owner_element) \
            if owner_element is not None else None
        write_mode = md.md_prop(owner_props, "WriteMode") \
            if owner_props is not None else None
        # PS 5644-5645: the staged owner's md:WriteMode InnerText decides; a
        # namespaced prefix, CDATA, a comment or padding is read as XML, never
        # matched as a byte pattern.
        if entry["Kind"] == "InformationRegister" and (
                write_mode is None
                or write_mode.xpath("string(.)").casefold()
                != "recordersubordinate"):
            continue
        target = "%s.%s" % (entry["Kind"], entry["Target"])
        found = False
        documents = os.path.join(stage_dir, "Documents")
        for name in sorted(os.listdir(documents)) \
                if os.path.isdir(documents) else ():
            if not name.endswith(".xml"):
                continue
            path = os.path.join(documents, name)
            try:
                root = flat._parse(_read_required(path),
                                   "staged Document descriptor")
            except (flat.FlatRefusal, OSError) as exc:
                fail("%s; nothing was written" % exc)
            element = next((item for item in root
                            if isinstance(item.tag, str)), None)
            properties = md.md_props(element) if element is not None else None
            records = md.md_prop(properties, "RegisterRecords") \
                if properties is not None else None
            for reference in (records if records is not None else ()):
                if not isinstance(reference.tag, str):
                    continue
                if "".join(reference.itertext()).strip().casefold() \
                        == target.casefold():
                    found = True
                    break
            if found:
                break
        if not found:
            fail("validator: no staged registrar links to %s; nothing was "
                 "written" % target)


def _stage_validation_files(stage_dir, entry, name):
    """ValidationFiles: the exact bytes the plan proved, staged before validation."""
    for item in entry.get("ValidationFiles") or []:
        target = os.path.join(stage_dir, *item["Rel"].split("/"))
        data = item["Bytes"]
        if os.path.isfile(target):
            with open(target, "rb") as handle:
                if handle.read() == data:
                    continue
            fail("%s: staged validation file %s differs from the planned bytes; "
                 "nothing was written" % (name, item["Rel"]))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as handle:
            handle.write(data)


def _method_header(ext_lines, method, label):
    """Start of a method block: an optional single context annotation plus comments.

    The bounded slice copies the context directive only in the canonical shape the
    parser recognises (a canonical directive immediately above the declaration).
    Any other ``&`` line would be dropped silently, so it is refused instead.
    """
    import _cfe_transfer_bsl as bsl
    canonical = {name.lower() for name in
                 bsl.KW["ru"]["Directives"] + bsl.KW["en"]["Directives"]}

    def is_context(text):
        stripped = text.strip()
        return (stripped.startswith("&")
                and stripped[1:].strip().lower() in canonical)

    declaration = method["DeclIdx"]
    directives = []
    index = declaration - 1
    while index >= 0:
        text = ext_lines[index].strip()
        if text.startswith("&"):
            directives.append(index)
        elif text.startswith("//") or not text:
            pass
        else:
            break
        index -= 1
    if len(directives) > 1:
        fail("method %s has stacked directives; only a single context "
             "annotation is supported; nothing was written" % label)
    if directives:
        directive = directives[0]
        if not is_context(ext_lines[directive]):
            fail("method %s uses a directive that is not a context annotation "
                 "(%s); it is not copied; nothing was written"
                 % (label, ext_lines[directive].strip()))
        if directive != declaration - 1:
            fail("method %s separates its context annotation from the "
                 "declaration; this arrangement is not supported; nothing was "
                 "written" % label)
        start = directive
    else:
        start = declaration
    while start > 0 and ext_lines[start - 1].strip().startswith("//"):
        start -= 1
    return start


def _append_missing_methods(cfg_path, cfg_bytes, ext_lines, name):
    """Phase-1 incremental CommonModule transfer: append unconditional methods.

    Returns the new module bytes, or ``None`` when the registered module already
    carries every projected method (comments and layout may differ). Anything the
    bounded slice cannot place safely is refused before a single write.
    """
    import _cfe_transfer_bsl as bsl
    if ext_lines is None:
        fail("module %s: projected source is unavailable; nothing was written"
             % name)
    cfg_file = form_bsl.BslFile.from_bytes(cfg_path, cfg_bytes)
    # A directive the copy would ignore must never look like a match: validate
    # every source method header before the comparison, not only the missing ones.
    for source_name in bsl.proc_names(ext_lines):
        source_method = bsl.get_method_safe(ext_lines, source_name)
        if source_method is not None:
            _method_header(ext_lines, source_method,
                           "%s.%s" % (name, source_name))
    comparison = bsl.compare_root_module(ext_lines, cfg_file.lines)
    if comparison["Different"]:
        fail("module %s: method %s differs from the registered one; nothing was "
             "written" % (name, comparison["Different"][0]))
    if not comparison["Top"]:
        fail("module %s: code outside methods differs; nothing was written"
             % name)
    if not comparison["Missing"]:
        return None
    if bsl.method_conditions(bsl.enclosing_chain(cfg_file.lines,
                                                 len(cfg_file.lines), "en")):
        fail("module %s ends inside a preprocessor branch; placement is not "
             "ported; nothing was written" % name)
    lines = list(cfg_file.lines)
    at = bsl.module_end(lines)
    target_frames = bsl.enclosing_chain(lines, at, "en")
    target_key = ""
    if target_frames:
        guards = [frame for frame in target_frames if frame.get("Kind") == "if"]
        regions = [frame for frame in target_frames if frame.get("Kind") != "if"]
        if regions or len(guards) != 1:
            fail("module %s: the insertion point sits in nested or regional "
                 "scope; placement is not ported; nothing was written" % name)
        frame = guards[0]
        if (frame.get("InElse") or frame.get("Branches", 1) > 1
                or not frame.get("Cond", "").strip()):
            fail("module %s: the insertion point sits in an #Иначе or "
                 "#ИначеЕсли scope; placement is not ported; nothing was "
                 "written" % name)
        target_key = bsl.method_condition_key([frame["Cond"]])
    planned = []
    for method_name in comparison["Missing"]:
        method = bsl.get_method_safe(ext_lines, method_name)
        if method is None:
            fail("module %s: method %s cannot be read; nothing was written"
                 % (name, method_name))
        if bsl.crosses_branch(ext_lines, method):
            fail("module %s: method %s crosses a preprocessor branch; "
                 "placement is not ported; nothing was written"
                 % (name, method_name))
        frames = method.get("Chain") or []
        if any(frame.get("Kind") == "region" for frame in frames):
            fail("module %s: method %s is inside an #Область region; "
                 "placement is not ported; nothing was written"
                 % (name, method_name))
        guards = [frame for frame in frames if frame.get("Kind") == "if"]
        if len(guards) > 1:
            fail("module %s: method %s is nested in several preprocessor "
                 "conditions; placement is not ported; nothing was written"
                 % (name, method_name))
        guard = None
        if guards:
            frame = guards[0]
            if not frame.get("Cond", "").strip():
                fail("module %s: method %s has an empty preprocessor "
                     "condition; nothing was written" % (name, method_name))
            if frame.get("InElse") or frame.get("Branches", 1) > 1:
                fail("module %s: method %s sits in an #Иначе or #ИначеЕсли "
                     "branch; placement is not ported; nothing was written"
                     % (name, method_name))
            guard = (bsl.method_condition_key([frame["Cond"]]), frame["Cond"])
        if target_key:
            if guard is None or guard[0] != target_key:
                fail("module %s: the insertion point sits in a different "
                     "#Если scope; placement is not ported; nothing was "
                     "written" % name)
            guard = None
        start = _method_header(ext_lines, method,
                               "%s.%s" % (name, method_name))
        planned.append((guard, method["Lang"],
                        ext_lines[start:method["BodyEndIdx"] + 1]))
    if bsl.open_region_depth(cfg_file.lines) or bsl.open_region_depth(ext_lines):
        fail("module %s: module ends inside a #Область region; placement is "
             "not ported; nothing was written" % name)
    groups = []
    for guard, lang, block in planned:
        key = guard[0] if guard else None
        if groups and key is not None and groups[-1][0] == key \
                and groups[-1][1] == lang:
            groups[-1][2].append(block)
        else:
            groups.append((key, lang, [block], guard))
    chunk = []
    for _key, lang, blocks, guard in groups:
        if guard is not None:
            keywords = bsl.KW[lang]
            chunk.append("#%s %s %s" % (keywords["If"], guard[1],
                                        keywords["Then"]))
        for index, block in enumerate(blocks):
            if index:
                chunk.append("")
            chunk.extend(block)
        if guard is not None:
            chunk.append("#%s" % bsl.KW[lang]["EndIf"])
        chunk.append("")
    while chunk and chunk[-1] == "":
        chunk.pop()
    lines[at:at] = bsl.spaced_block(lines, at, chunk)
    rendered = cfg_file.render(lines)
    check = bsl.compare_root_module(
        ext_lines, form_bsl.BslFile.from_bytes(cfg_path, rendered).lines)
    if check["Missing"] or check["Different"] or not check["Top"]:
        fail("module %s: appended methods did not pass read-back; nothing was "
             "written" % name)
    return rendered


def _provider_target(plan, provider_name, cfg_dir, journal, prefix, cfg_pools,
                     root_own, root_provisional, root_bindings):
    """Configuration name of a global provider: planned target or cfg reference."""
    import _cfe_transfer_md as md_module
    entry = next((item for item in plan if item["Kind"] == "CommonModule"
                  and item["Name"].lower() == provider_name.lower()), None)
    if entry is not None:
        return entry, entry["Target"]
    resolved = md_module.resolve_md_reference(
        "CommonModule.%s" % provider_name, prefix, cfg_pools, cfg_dir,
        journal=journal, root=cfg_dir if journal is not None else None,
        root_own=root_own, root_provisional=root_provisional,
        root_bindings=root_bindings)
    if resolved.get("Status"):
        fail("%s: %s; nothing was written"
             % (resolved.get("Status"), resolved.get("Reason")))
    return None, (resolved.get("Value") or "").split(".", 1)[1]


def _cfg_exports_global_method(target, method, cfg_dir, journal):
    """True when the configuration module already exports this global method."""
    import _cfe_transfer_bsl as bsl_module
    import _cfe_transfer_md as md_module
    descriptor = os.path.join(cfg_dir, "CommonModules", target + ".xml")
    service = os.path.join(cfg_dir, "CommonModules", target, "Ext", "Module.bsl")
    if journal is not None:
        descriptor_bytes = _read(descriptor, journal, cfg_dir)
        module_bytes = _read(service, journal, cfg_dir)
    else:
        descriptor_bytes = _read(descriptor) if os.path.isfile(descriptor) else None
        module_bytes = _read(service) if os.path.isfile(service) else None
    if descriptor_bytes is None or module_bytes is None:
        return False
    element = _parse_element(descriptor_bytes)
    properties = md_module.md_props(element) if element is not None else None
    flag = (md_module.md_prop(properties, "Global")
            if properties is not None else None)
    if flag is None or "".join(flag.itertext()).strip().lower() != "true":
        return False
    lines = form_bsl.BslFile.from_bytes(service, module_bytes).lines
    names = [item for item in bsl_module.proc_names(lines)
             if item.lower() == method.lower()]
    if len(names) != 1:
        return False
    declaration = bsl_module.get_method_safe(lines, names[0])
    return declaration is not None and bsl_module.is_export(lines, declaration)


def _provider_module(plan, provider_name, cfg_dir, journal, prefix, cfg_pools,
                     root_own, root_provisional, root_bindings):
    """Final module of a global provider: planned, appended or configuration bytes."""
    import _cfe_transfer_md as md_module
    entry, target = _provider_target(
        plan, provider_name, cfg_dir, journal, prefix, cfg_pools, root_own,
        root_provisional, root_bindings)
    service = os.path.join(cfg_dir, "CommonModules", target, "Ext", "Module.bsl")
    binary = os.path.join(cfg_dir, "CommonModules", target, "Ext", "Module.bin")
    if journal is not None:
        binary_present = _read(binary, journal, cfg_dir) is not None
    else:
        binary_present = os.path.isfile(binary)
    if binary_present:
        fail("global method provider %s has a binary module; nothing was written"
             % provider_name)
    if entry is not None and (entry.get("Partial") or not entry["Already"]):
        return entry, target, entry["Module"], service
    if journal is not None:
        module_bytes = _read(service, journal, cfg_dir)
        descriptor_bytes = _read(os.path.join(cfg_dir, "CommonModules",
                                              target + ".xml"), journal, cfg_dir)
    else:
        module_bytes = _read(service) if os.path.isfile(service) else None
        descriptor = os.path.join(cfg_dir, "CommonModules", target + ".xml")
        descriptor_bytes = _read(descriptor) if os.path.isfile(descriptor) else None
    if descriptor_bytes is None:
        fail("global method provider %s is missing from the configuration; "
             "nothing was written" % target)
    element = _parse_element(descriptor_bytes)
    properties = md_module.md_props(element) if element is not None else None
    flag = (md_module.md_prop(properties, "Global")
            if properties is not None else None)
    if flag is None or "".join(flag.itertext()).strip().lower() != "true":
        fail("global method provider %s is not a global module in the "
             "configuration; nothing was written" % target)
    return entry, target, module_bytes, service


def _global_call_cycles(edges):
    state = {}
    for start in sorted(edges):
        if state.get(start):
            continue
        state[start] = 1
        path = [start]
        stack = [(start, iter(sorted(edges.get(start, ()))))]
        while stack:
            node, children = stack[-1]
            child = next(children, None)
            if child is None:
                state[node] = 2
                stack.pop()
                path.pop()
                continue
            if state.get(child) == 1:
                cycle = path[path.index(child):] + [child]
                fail("global method dependency cycle: %s; nothing was written"
                     % " -> ".join(cycle))
            if state.get(child) == 2:
                continue
            state[child] = 1
            path.append(child)
            stack.append((child, iter(sorted(edges.get(child, ())))))


def _validate_global_calls(deferred, plan, cfg_dir, journal, prefix, cfg_pools,
                           root_own, root_provisional, root_bindings):
    """rootMethodBlocks gate: a bare call must reach a final exported global method."""
    import _cfe_transfer_bsl as bsl_module
    edges = {}
    for call in deferred:
        providers = call["Providers"]
        if len(providers) > 1:
            fail("ambiguous global method %s: %s; nothing was written"
                 % (call["Method"], ", ".join(providers)))
        provider = providers[0]
        name = provider.split(".", 1)[1]
        entry, target, module_bytes, service = _provider_module(
            plan, name, cfg_dir, journal, prefix, cfg_pools, root_own,
            root_provisional, root_bindings)
        if module_bytes is None:
            fail("waiting for global method %s.%s; nothing was written"
                 % (provider, call["Method"]))
        lines = form_bsl.BslFile.from_bytes(service, module_bytes).lines
        names = [item for item in bsl_module.proc_names(lines)
                 if item.lower() == call["Method"].lower()]
        if len(names) != 1:
            fail("%s.%s: no unique exported method for the global call; nothing "
                 "was written" % (provider, call["Method"]))
        declaration = bsl_module.get_method_safe(lines, names[0])
        if declaration is None or not bsl_module.is_export(lines, declaration):
            fail("%s.%s is not an exported method; nothing was written"
                 % (provider, names[0]))
        owner = call["Owner"]
        if entry is not None and (entry.get("Partial") or not entry["Already"]):
            # A method the configuration already exports is final: no edge, so a
            # pre-existing pair of mutually calling modules is not a cycle.
            if _cfg_exports_global_method(target, names[0], cfg_dir, journal):
                continue
            # Provider ids are source ids too, so the graph stays consistent
            # when the target name differs from the extension name.
            edges.setdefault(owner.lower(), set()).add(provider.lower())
        else:
            continue
    if edges:
        _global_call_cycles(edges)


_TYPE_LEAF_NS = ("http://v8.1c.ru/8.1/data/core",
                 "http://v8.1c.ru/8.1/data/enterprise/current-config")
_TYPE_LEAF_VALUE = re.compile(r"^((?:\w+:)?)(\w+)\.(\w+)((?:\.\w+)*)$")


def _type_leaf_values(data):
    """Typed Type/TypeSet leaves of a projected descriptor (no arbitrary text)."""
    root = _comparison_root(data)
    if root is None:
        return []
    values = []
    for leaf in root.iter():
        if not isinstance(leaf.tag, str):
            continue
        if etree.QName(leaf.tag).localname not in ("Type", "TypeSet"):
            continue
        if (etree.QName(leaf.tag).namespace or "") not in _TYPE_LEAF_NS:
            continue
        values.append("".join(leaf.itertext()).strip())
    return values


def _reject_defined_type_cycles(plan):
    """A cycle through a NEW DefinedType is not transferable; other cycles are left alone."""
    import _cfe_transfer_md as md_module
    new_entries = [entry for entry in plan
                   if not entry["Already"] and not entry.get("Partial")]
    by_target = {}
    for entry in new_entries:
        by_target.setdefault((entry["Kind"].casefold(),
                              entry["Target"].casefold()), entry)
    edges = {}
    for entry in new_entries:
        source = (entry["Kind"].casefold(), entry["Target"].casefold())
        for value in _type_leaf_values(entry["Descriptor"]):
            match = _TYPE_LEAF_VALUE.match(value)
            if not match:
                continue                # xs:string, bare cfg:CatalogObject, ...
            kind, name = match.group(2), match.group(3)
            base = md_module.type_ref_base(kind)
            target = by_target.get((base.casefold(), name.casefold()))
            if target is None:
                continue                # configuration object: the edge is broken
            edges.setdefault(source, set()).add(
                (target["Kind"].casefold(), target["Target"].casefold()))

    def on_cycle(start):
        stack = list(edges.get(start, ()))
        seen = set()
        while stack:
            node = stack.pop()
            if node == start:
                return True
            if node in seen:
                continue
            seen.add(node)
            stack.extend(edges.get(node, ()))
        return False

    for entry in new_entries:
        if entry["Kind"] != "DefinedType":
            continue
        node = (entry["Kind"].casefold(), entry["Target"].casefold())
        if on_cycle(node):
            fail("type dependency cycle involving new DefinedType %s; "
                 "nothing was written" % entry["Target"])


def _reject_style_self(first_edges, self_edges):
    """Refuse a style self leaf that the batch cannot resolve.

    PS carries one dependency per plan round (the first WAITING style ref) and
    discovers SCCs >1 from those first edges; provisional targets of such a
    group resolve a later self leaf too. A self *first* dependency cannot form
    an SCC>1 and falls back to MANUAL. This guard reproduces exactly that:
    a self edge is allowed only when its node is in an SCC>1 of first edges.
    """
    if not self_edges:
        return
    from collections import defaultdict
    graph = defaultdict(set)
    for source, dependency in first_edges.items():
        graph[source.casefold()].add(dependency.casefold())
    nodes = set(graph)
    for targets_ in graph.values():
        nodes.update(targets_)
    reach = {}
    for start in nodes:
        seen = set()
        stack = [start]
        while stack:
            node = stack.pop()
            for dependency in graph.get(node, ()):
                if dependency not in seen:
                    seen.add(dependency)
                    stack.append(dependency)
        reach[start] = seen
    in_scc = {node for node in nodes
              if any(other != node and other in reach[node]
                     and node in reach[other] for other in nodes)}
    for source in sorted(self_edges):
        if source.casefold() not in in_scc:
            fail("dependency cycle in style references: %s -> %s; nothing "
                 "was written" % (source, source))


def _expected_uuid(cfg_dir, directory, already_name, kind, journal):
    """uuid of the registered target; a malformed descriptor is a refusal."""
    if already_name is None or kind not in ("Catalog", "CommonTemplate"):
        return None
    path = os.path.join(cfg_dir, directory, already_name + ".xml")
    element = _first_element(path, journal, cfg_dir if journal is not None else None)
    if element is None:
        fail("registered target descriptor cannot be read: %s" % path)
    return element.get("uuid")


def md_props_root(directory, journal=None, root=None):
    path = os.path.join(directory, "Configuration.xml")
    if journal is not None:
        if root is None:
            fail("internal: journaled configuration read without a root: %s" % path)
        data = _read(path, journal, root)
        if data is None:
            return None
        try:
            root = etree.fromstring(data)
        except Exception:
            return None
    else:
        if not os.path.isfile(path):
            return None
        try:
            root = etree.parse(path).getroot()
        except Exception:
            return None
    configuration = None
    for child in root:
        if isinstance(child.tag, str) and etree.QName(child.tag).localname == "Configuration":
            configuration = child
            break

    def prop(name):
        props = next((c for c in configuration if etree.QName(c.tag).localname == "Properties"), None)
        node = next((c for c in props if etree.QName(c.tag).localname == name), None) if props is not None else None
        return "".join(node.itertext()).strip() if node is not None else ""

    objects = []
    children = next((c for c in configuration if etree.QName(c.tag).localname == "ChildObjects"), None)
    if children is not None:
        for child in children:
            if isinstance(child.tag, str):
                objects.append({"Type": etree.QName(child.tag).localname,
                                "Name": (child.text or "").strip()})
    return {"Objects": objects, "Prefix": prop("NamePrefix")}


def _first_element(path, journal=None, root=None):
    try:
        data = _read(path, journal, root)
    except OSError:
        return None
    if data is None:
        return None
    try:
        root = etree.fromstring(data)
    except Exception:
        return None
    return next((c for c in root if isinstance(c.tag, str)), None)


def _selected(obj, name_filter):
    object_id = "%s.%s" % (obj["Type"], obj["Name"])
    for value in name_filter:
        if value.lower() == object_id.lower():
            return True
        if "." not in value and value.lower() == obj["Name"].lower():
            return True
    return False


def _remove_empty_parents(path, root, before=None):
    """Remove empty parent directories created by this run; never a pre-existing one."""
    root = os.path.abspath(root)
    before = before or set()
    current = os.path.dirname(os.path.abspath(path))
    while current.startswith(root + os.sep) and current != root:
        if current in before:
            break
        try:
            if os.path.isdir(current) and not os.listdir(current):
                os.rmdir(current)
                current = os.path.dirname(current)
            else:
                break
        except OSError:
            break


LOCK_NAME = ".cfe-transfer-registration.lock"


def _digest(data):
    import hashlib
    return hashlib.sha256(data).hexdigest()


def _snapshot_from(plan, registry_bytes):
    """Existence and bytes exactly as the plan read them, not a later re-read."""
    snapshot = {"Configuration.xml": registry_bytes}
    for entry in plan:
        for rel, data in (entry.get("Expected") or {}).items():
            snapshot[rel] = data
    return snapshot


def _verify_expected(cfg_dir, plan, journal=None):
    """Existing targets of already-registered entries must still match the plan."""
    for entry in plan:
        for rel, expected in (entry.get("Expected") or {}).items():
            path = os.path.join(cfg_dir, rel)
            if journal is not None:
                current = _read(path, journal, cfg_dir)
            else:
                current = (_read_required(path)
                           if os.path.isfile(path) else None)
            if current != expected:
                fail("%s changed after planning; nothing was written" % rel)


def _open_lock(cfg_dir):
    """Advisory lock file: create-new only, never overwrite or remove a foreign one."""
    path = os.path.join(cfg_dir, LOCK_NAME)
    if os.path.islink(path):
        fail("registration lock is a symbolic link: %s" % path)
    try:
        handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        fail("registration lock exists: %s. Wait for the other transfer; if it has "
             "ended, inspect the configuration before removing the leftover lock and "
             "retrying." % path)
    os.write(handle, b"cfe-transfer\n")
    os.close(handle)
    return path


def _release_lock(path):
    if not path:
        return
    try:
        if os.path.isfile(path) and not os.path.islink(path):
            os.remove(path)
    except OSError:
        pass


def _verify_snapshot(cfg_dir, snapshot):
    """Under the lock: nobody may have changed the plan targets since they were read."""
    for rel, expected in sorted(snapshot.items()):
        path = os.path.join(cfg_dir, rel)
        current = _read(path) if os.path.isfile(path) else None
        if current != expected:
            fail("%s changed after planning; nothing was written" % rel)


def _child_selection_ids(name_filter):
    """Borrowed-owner child ids in the filter (stage 2 selection)."""
    import _cfe_transfer_child_plan as child_plan
    try:
        return child_plan.parse_selections(name_filter)
    except child_plan.ChildPlanError as exc:
        # A malformed or non-canonical child selection is a clean refusal, never
        # a traceback from the preflight.
        fail("%s; nothing was written" % exc)


def transfer(ext_dir, cfg_dir, name_filter):
    # All preflight before the first mutation.
    _overlapping_roots(ext_dir, cfg_dir)
    try:
        import support_guard
    except Exception as exc:  # noqa: BLE001
        fail("support guard is unavailable (%s); nothing was written" % exc)
    try:
        support_guard.assert_edit_allowed(cfg_dir, "editable")
    except SystemExit as exc:
        fail("support guard refused the configuration (exit %s); nothing was written"
             % exc.code)
    validator = _validator("meta-validate")
    if not os.path.isfile(validator):
        fail("meta-validate.py is missing: %s; nothing was written" % validator)
    config_path = os.path.join(cfg_dir, "Configuration.xml")
    _ensure_plain_target(config_path, cfg_dir)
    journal = None
    ext_props = md_props_root(ext_dir)
    if ext_props is not None and any(
            (obj.get("Type") in ("XDTOPackage", "PaletteColor", "StyleItem",
                                 "Bot", "WSReference", "Sequence",
                                 "WebService", "HTTPService", "CommonForm",
                                 "Style", "Catalog", "SettingsStorage",
                                 "FilterCriterion", "DocumentJournal",
                                 "Role", "Subsystem", "ExternalDataSource",
                                 "IntegrationService")
             or obj.get("Type") in STRUCTURED_KINDS)
            and _selected(obj, name_filter)
            for obj in ext_props.get("Objects") or ()) \
            or _child_selection_ids(name_filter):
        journal = bsl_context.SourceJournal()
    initial_registry = (_read_required(config_path, journal, cfg_dir)
                        if journal is not None else _read(config_path))
    plan = build_plan(ext_dir, cfg_dir, name_filter, initial_registry,
                      journal=journal)
    if journal is None and any(entry["Kind"] in ("XDTOPackage",
                                                 "PaletteColor",
                                                 "StyleItem", "Bot",
                                                 "WSReference", "Sequence",
                                                 "WebService", "HTTPService",
                                                 "CommonForm", "Style",
                                                 "Catalog", "SettingsStorage",
                                                 "FilterCriterion",
                                                 "DocumentJournal", "Role",
                                                 "Subsystem",
                                                 "ExternalDataSource",
                                                 "IntegrationService")
                               or entry["Kind"] in STRUCTURED_KINDS
                               for entry in plan):
        journal = bsl_context.SourceJournal()
        initial_registry = _read_required(config_path, journal, cfg_dir)
        plan = build_plan(ext_dir, cfg_dir, name_filter, initial_registry,
                          journal=journal)
    if _read(config_path) != initial_registry:
        fail("Configuration.xml changed during planning; nothing was written")
    pending = [entry for entry in plan
               if not entry["Already"] or entry.get("Partial")
               or entry.get("ForceWrite")]
    if not pending:
        _verify_expected(cfg_dir, plan)
        if journal is not None:
            digests = journal.snapshot()
            _verify_source_digests(digests,
                                   _source_roots(digests, ext_dir, cfg_dir))
        return plan, []
    _verify_expected(cfg_dir, plan)
    snapshot = _snapshot_from(plan, initial_registry)
    try:
        support_guard.assert_edit_allowed(ext_dir, "editable")
    except SystemExit as exc:
        fail("support guard refused the extension source (exit %s); nothing was "
             "written" % exc.code)
    for entry in pending:
        targets = ([entry["RelDescriptor"]] if entry["RelDescriptor"] else [])
        owner_file = entry.get("OwnerFile")
        if owner_file:
            targets.append(owner_file["Rel"])
        if entry["Module"] is not None:
            targets.append(entry["RelModule"])
        targets += ["%s/%s" % (entry["ObjectDir"], rel)
                    for rel in sorted(entry.get("Files") or {})]
        for rel in targets:
            _ensure_plain_target(os.path.join(cfg_dir, rel), cfg_dir)
            try:
                support_guard.assert_edit_allowed(os.path.join(cfg_dir, rel),
                                                  "editable")
            except SystemExit as exc:
                fail("support guard refused target %s (exit %s); nothing was written"
                     % (rel, exc.code))

    # Registration is constructed from the very bytes the plan used, never re-read.
    config_after = initial_registry
    for entry in pending:
        if entry.get("Register") is None:
            continue
        config_after = _register_child(config_after, entry["RegisterKind"],
                                       entry["Register"])
    try:
        etree.fromstring(config_after)
    except Exception as exc:  # noqa: BLE001
        fail("registration produces invalid Configuration.xml: %s" % exc)
    for entry in pending:
        if entry["Descriptor"]:
            # An inline child plans no standalone descriptor.
            _parse_element(entry["Descriptor"])

    lock_path = _open_lock(cfg_dir)
    before_dirs = {os.path.abspath(os.path.join(root, name))
                   for root, dirs, _files in os.walk(cfg_dir) for name in dirs}
    stage = None
    backup = None
    written = []
    try:
        _verify_snapshot(cfg_dir, snapshot)
        # Outside the configuration root: the stage carries the batch registry,
        # every planned file and the referenced existing configuration objects, so
        # the validator resolves ownership and references against that tree.
        stage = tempfile.mkdtemp(prefix=".cfe-transfer-stage-")
        backup = tempfile.mkdtemp(prefix=".cfe-transfer-backup-", dir=cfg_dir)
        # Stage every payload first: a self-contained tree with the batch registry,
        # so ownership and composition checks see the same configuration.
        for entry in pending:
            owner_file = entry.get("OwnerFile")
            if owner_file:
                staged_owner = os.path.join(stage,
                                            *owner_file["Rel"].split("/"))
                os.makedirs(os.path.dirname(staged_owner), exist_ok=True)
                with open(staged_owner, "wb") as handle:
                    handle.write(owner_file["Data"])
        for entry in pending:
            staged_dir = os.path.join(stage, entry["ObjectDir"])
            os.makedirs(os.path.join(staged_dir, "Ext"), exist_ok=True)
            staged_descriptor = (os.path.join(stage, entry["RelDescriptor"])
                                 if entry["RelDescriptor"] else None)
            if staged_descriptor is not None:
                os.makedirs(os.path.dirname(staged_descriptor), exist_ok=True)
                with open(staged_descriptor, "wb") as handle:
                    handle.write(entry["Descriptor"])
            if entry["Module"] is not None:
                if not entry.get("RelModule"):
                    fail("planned module of %s has no relative path; nothing "
                         "was written" % entry["Target"])
                staged_module = os.path.join(stage, entry["RelModule"])
                os.makedirs(os.path.dirname(staged_module), exist_ok=True)
                with open(staged_module, "wb") as handle:
                    handle.write(entry["Module"])
            for rel, data in sorted((entry.get("Files") or {}).items()):
                target_file = os.path.join(staged_dir, *rel.split("/"))
                os.makedirs(os.path.dirname(target_file), exist_ok=True)
                with open(target_file, "wb") as handle:
                    handle.write(data)
            if entry.get("StageSiblings"):
                # A partial structured write rewrites an existing owner; the
                # staged tree needs that owner's existing payload so the
                # validator resolves every registration it keeps.
                _stage_existing_owner_files(stage, cfg_dir, journal,
                                            entry["RelDescriptor"])
        with open(os.path.join(stage, "Configuration.xml"), "wb") as handle:
            handle.write(config_after)
        _stage_dependency_context(stage, cfg_dir, None, pending)
        for entry in pending:
            _stage_validation_files(stage, entry, entry["Target"])
        _confirm_staged_registrars(stage, pending)
        for entry in pending:
            # An inline child has no standalone descriptor: its owner file (with
            # the inline registration) is what the validator must see.
            if entry["RelDescriptor"]:
                staged_path = os.path.join(stage, entry["RelDescriptor"])
            else:
                owner_file = entry.get("OwnerFile") or {}
                if not owner_file.get("Rel"):
                    fail("inline child %s has no owner file; nothing was written"
                         % entry["Target"])
                staged_path = os.path.join(stage, owner_file["Rel"])
            _run_validator(staged_path)
        _run_owner_validators(stage, pending, cfg_dir, journal)
        for entry in pending:
            _run_xdto_validator(stage, entry)
        for entry in pending:
            _run_template_validator(stage, entry)
            _run_common_form_validator(stage, entry)
            _run_child_form_validator(stage, entry)
            if entry.get("ExpectedUuid"):
                staged_root = _first_element(staged_descriptor)
                staged_uuid = (staged_root.get("uuid")
                               if staged_root is not None else None)
                if staged_uuid != entry["ExpectedUuid"]:
                    fail("staged descriptor uuid %s does not match the existing "
                         "object uuid %s" % (staged_uuid, entry["ExpectedUuid"]))
        # The staged validation may have taken time: no target and no source read
        # (including an absent one recorded as None) may have changed since the plan.
        if journal is not None:
            digests = journal.snapshot()
            _verify_source_digests(digests,
                                   _source_roots(digests, ext_dir, cfg_dir))
        _verify_snapshot(cfg_dir, snapshot)
        backups = {}
        targets = ([entry["RelDescriptor"] for entry in pending
                    if entry["RelDescriptor"]]
                   + [entry["OwnerFile"]["Rel"] for entry in pending
                      if entry.get("OwnerFile")]
                   + [entry["RelModule"] for entry in pending
                      if entry["Module"] is not None]
                   + ["%s/%s" % (entry["ObjectDir"], rel)
                      for entry in pending
                      for rel in sorted(entry.get("Files") or {})]
                   + ["Configuration.xml"])
        for rel in targets:
            target = os.path.join(cfg_dir, rel)
            backup_path = os.path.join(backup, rel.replace("/", os.sep))
            if os.path.exists(target):
                os.makedirs(os.path.dirname(backup_path), exist_ok=True)
                shutil.copy2(target, backup_path)
                backups[rel] = backup_path
            else:
                backups[rel] = None
        for entry in pending:
            for rel, data in sorted((entry.get("Files") or {}).items()):
                file_target = os.path.join(
                    cfg_dir, entry["ObjectDir"], *rel.split("/"))
                _write_atomic(file_target, data)
                written.append((file_target, backups[
                    "%s/%s" % (entry["ObjectDir"], rel)]))
            if not entry.get("Partial"):
                owner_file = entry.get("OwnerFile")
                if owner_file:
                    owner_target = os.path.join(cfg_dir,
                                                *owner_file["Rel"].split("/"))
                    _write_atomic(owner_target, owner_file["Data"])
                    written.append((owner_target,
                                    backups[owner_file["Rel"]]))
                if entry["RelDescriptor"]:
                    target = os.path.join(cfg_dir, entry["RelDescriptor"])
                    _write_atomic(target, entry["Descriptor"])
                    written.append((target, backups[entry["RelDescriptor"]]))
            if entry["Module"] is not None:
                module_target = os.path.join(cfg_dir, entry["RelModule"])
                _write_atomic(module_target, entry["Module"])
                written.append((module_target, backups[entry["RelModule"]]))
        if config_after != initial_registry:
            _write_atomic(config_path, config_after)
            written.append((config_path, backups["Configuration.xml"]))
        shutil.rmtree(backup, ignore_errors=True)
        return plan, written
    except BaseException as exc:
        rollback_failed = []
        for target, backup_path in reversed(written):
            try:
                if backup_path is not None:
                    _restore_backup(target, backup_path)
                elif os.path.exists(target):
                    os.remove(target)
            except OSError:
                rollback_failed.append(target)
        for entry in pending:
            created = [entry["RelDescriptor"], entry["RelModule"]] + [
                "%s/%s" % (entry["ObjectDir"], rel)
                for rel in sorted(entry.get("Files") or {})]
            for rel in created:
                if rel:
                    _remove_empty_parents(os.path.join(cfg_dir, rel), cfg_dir,
                                          before_dirs)
        if rollback_failed:
            fail("transfer failed; rollback failed for %s; backups kept at %s"
                 % (", ".join(rollback_failed), backup))
        if backup:
            shutil.rmtree(backup, ignore_errors=True)
        fail("transfer failed: %s; rolled back" % exc)
    finally:
        if stage:
            shutil.rmtree(stage, ignore_errors=True)
        if backup and os.path.isdir(backup) and not os.listdir(backup):
            shutil.rmtree(backup, ignore_errors=True)
        _release_lock(lock_path)


FORM_XML_KINDS = frozenset((
    "prop", "formprop", "column", "appearance", "element", "move",
    "attribute", "command", "parameter", "event-bind", "command-bind"))
FORM_MODULE_KINDS = frozenset(("event-bind", "command-bind", "intercept"))


def extension_all_adopted(ext_dir):
    """True when every non-Language object of the extension is adopted."""
    import _cfe_transfer_check as check
    props = check.read_config_props(ext_dir)
    if props is None:
        return False
    seen = False
    for obj in props["Objects"]:
        if obj["Type"] == "Language":
            continue
        seen = True
        directory = md.CHILD_TYPE_DIR.get(obj["Type"], obj["Type"])
        md_object = check.read_md_object(
            os.path.join(ext_dir, directory, obj["Name"] + ".xml"))
        if md_object is None or not md_object["Adopted"]:
            return False
    return seen


def selection_adoption(ext_dir, name_filter=()):
    """(adopted, own) counts among the selected non-Language objects."""
    import _cfe_transfer_check as check
    props = check.read_config_props(ext_dir)
    if props is None:
        return 0, 0
    adopted = own = 0
    for obj in props["Objects"]:
        if obj["Type"] == "Language":
            continue
        if name_filter and not _selected(obj, name_filter):
            continue
        directory = md.CHILD_TYPE_DIR.get(obj["Type"], obj["Type"])
        md_object = check.read_md_object(
            os.path.join(ext_dir, directory, obj["Name"] + ".xml"))
        if md_object is None:
            continue
        if md_object["Adopted"]:
            adopted += 1
        else:
            own += 1
    return adopted, own


def _source_roots(paths, ext_dir, cfg_dir):
    """Root of every journaled path; outside both trees stays None (settings)."""
    roots = {}
    for path in paths:
        absolute = os.path.abspath(path)
        root = None
        for candidate in (ext_dir, cfg_dir):
            candidate_abs = os.path.abspath(candidate)
            try:
                if os.path.commonpath([candidate_abs, absolute]) == candidate_abs:
                    root = candidate
                    break
            except ValueError:
                pass
        roots[path] = root
    return roots


def selection_partition(ext_dir, name_filter=(), journal=None):
    """Exact Type.Name ids split into (own, adopted) after the user filter."""
    import _cfe_transfer_check as check
    import _cfe_transfer_bsl_context as bsl_context
    try:
        props = check.read_config_props(ext_dir, journal, ext_dir)
    except (bsl_context.ContextError, OSError) as exc:
        fail("selected source cannot be read: %s" % exc)
    own, adopted = [], []
    if props is None:
        return own, adopted
    for obj in props["Objects"]:
        if obj["Type"] == "Language":
            continue
        if name_filter and not _selected(obj, name_filter):
            continue
        directory = md.CHILD_TYPE_DIR.get(obj["Type"], obj["Type"])
        try:
            md_object = check.read_md_object(
                os.path.join(ext_dir, directory, obj["Name"] + ".xml"),
                journal, ext_dir)
        except (bsl_context.ContextError, OSError) as exc:
            fail("selected source cannot be read: %s" % exc)
        if md_object is None:
            continue
        object_id = "%s.%s" % (obj["Type"], obj["Name"])
        (adopted if md_object["Adopted"] else own).append(object_id)
    return own, adopted


def _form_bsl_maps(ext_form, cfg_form, cfg_module, ext_module, prefix,
                   dev_prefixes=(), journal=None, ext_dir=None, cfg_dir=None):
    """Own methods, form attributes and module variables as Convert-BslCode maps."""
    import _cfe_transfer_form as form
    import _cfe_transfer_form_diff as form_diff
    from _cfe_transfer_bsl import (find_decl_after, get_interceptors,
                                   proc_names, remove_prefix)
    import _cfe_transfer_bsl_context as bsl_context
    cfg_state, cfg_lines, _error = bsl_context._module_lines(
        cfg_module, journal, cfg_dir)
    ext_state, ext_lines, _error = bsl_context._module_lines(
        ext_module, journal, ext_dir)
    if journal is not None and (ext_dir is None or cfg_dir is None):
        fail("form module context roots are required for journaled reads")
    if journal is not None:
        ext_root = form.parse_form(
            ext_form, data=_read_required(ext_form, journal, ext_dir))
        cfg_root = form.parse_form(
            cfg_form, data=_read_required(cfg_form, journal, cfg_dir))
    else:
        ext_root = form.parse_form(ext_form)
        cfg_root = form.parse_form(cfg_form)
    cfg_lines = cfg_lines if cfg_state == "ok" else []
    ext_lines = ext_lines if ext_state == "ok" else []
    cfg_names = proc_names(cfg_lines)
    methods = {}
    if ext_lines:
        interceptor_methods = set()
        for interceptor in get_interceptors(ext_lines):
            decl = find_decl_after(ext_lines, interceptor["Line"])
            if decl:
                interceptor_methods.add(decl["Name"].lower())
        for name in proc_names(ext_lines):
            if name.lower() in interceptor_methods:
                continue
            hit = form_diff.find_name_in(cfg_names, name, prefix, dev_prefixes)
            methods[name.lower()] = hit or (remove_prefix(name, prefix) if prefix else name)
    attrs = {}
    if ext_root is not None and cfg_root is not None:
        targets = form_diff.get_form_attribute_targets(
            ext_root, cfg_root, prefix, dev_prefixes)
        for name, target in targets.items():
            attrs[str(name).lower()] = str(target)
    from _cfe_transfer_bsl import module_layout
    for variable in module_layout(ext_lines).get("Vars") or ():
        for name in variable.get("Names") or ():
            attrs.setdefault(name.lower(),
                             remove_prefix(name, prefix) if prefix else name)
    return methods, attrs


def _read_lines(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            return "ok", handle.read().splitlines(), ""
    except FileNotFoundError:
        return "absent", [], ""
    except (OSError, UnicodeDecodeError) as exc:
        return "unreadable", [], str(exc)


def _prune_empty_parents(path, root):
    """Remove directories a rolled-back created file left empty, up to root."""
    root = os.path.abspath(root)
    current = os.path.dirname(os.path.abspath(path))
    while current.startswith(root + os.sep):
        try:
            os.rmdir(current)
        except OSError:
            break
        current = os.path.dirname(current)


def _digest(path):
    import hashlib
    try:
        with open(path, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()
    except OSError:
        return None


def _form_module_digest(path, journal=None, root=None):
    """sha256 of the extension form module; None when absent. Journal bytes win."""
    if journal is not None:
        if root is None:
            fail("form module digest root is required")
        data = _read(path, journal, root)
        if data is None:
            return None
        import hashlib
        return hashlib.sha256(data).hexdigest()
    if root is not None:
        import _cfe_transfer_bsl_context as bsl_context
        try:
            rel = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
            safe = bsl_context._safe_path(root, *rel.split(os.sep))
        except (bsl_context.ContextError, OSError) as exc:
            fail("form module source cannot be read: %s" % exc)
        return _digest(safe)
    return _digest(path)


def _predefined_owner_guard(ext_dir, cfg_dir, kind, name, cfg_hit, directory,
                            journal, source_path, version):
    """Borrowed owner identity, dump version and hierarchy, as PS 4601-4609."""
    import _cfe_transfer_bsl_context as bsl_context
    import _cfe_transfer_md as md
    cfg_objects = bsl_context.read_config_objects(cfg_dir, journal)
    if not any(obj["Type"] == kind and obj["Name"] == cfg_hit
               for obj in cfg_objects):
        fail("borrowed owner identity does not match")
    ext_rel = "%s/%s.xml" % (directory, name)
    cfg_rel = "%s/%s.xml" % (directory, cfg_hit)
    ext_owner = os.path.join(ext_dir, ext_rel)
    cfg_owner = os.path.join(cfg_dir, cfg_rel)
    if journal is not None:
        try:
            ext_owner = bsl_context._safe_path(ext_dir, *ext_rel.split("/"))
            cfg_owner = bsl_context._safe_path(cfg_dir, *cfg_rel.split("/"))
        except (bsl_context.ContextError, OSError) as exc:
            fail("predefined owner path is unsafe: %s" % exc)
    ext_state, ext_root, ext_error = bsl_context.read_xml_state(
        ext_owner, journal)
    cfg_state, cfg_root, cfg_error = bsl_context.read_xml_state(
        cfg_owner, journal)
    if ext_state != "ok" or cfg_state != "ok":
        fail("borrowed owner identity does not match: %s / %s"
             % (ext_error, cfg_error))
    ext_element = next((child for child in ext_root
                        if isinstance(child.tag, str)), None)
    cfg_element = next((child for child in cfg_root
                        if isinstance(child.tag, str)), None)
    if ext_element is None or cfg_element is None \
            or md.local_name(cfg_element.tag) != kind:
        fail("borrowed owner identity does not match")
    ext_props = next((child for child in ext_element
                      if isinstance(child.tag, str)
                      and md.local_name(child.tag) == "Properties"), None)
    extended = ""
    if ext_props is not None:
        node = next((child for child in ext_props
                     if isinstance(child.tag, str)
                     and md.local_name(child.tag)
                     == "ExtendedConfigurationObject"), None)
        if node is not None:
            extended = "".join(node.itertext()).strip()
    if (cfg_element.get("uuid") or "").lower() != extended.lower() or not extended:
        fail("borrowed owner identity does not match")
    if (cfg_root.get("version") or "") != version:
        fail("metadata dump formats differ")
    if kind == "Catalog":
        cfg_props = next((child for child in cfg_element
                          if isinstance(child.tag, str)
                          and md.local_name(child.tag) == "Properties"), None)
        hierarchical = ""
        if cfg_props is not None:
            node = next((child for child in cfg_props
                         if isinstance(child.tag, str)
                         and md.local_name(child.tag) == "Hierarchical"), None)
            if node is not None:
                hierarchical = "".join(node.itertext()).strip()
        tree = _predefined_source_tree(source_path, kind, version, journal)
        if hierarchical != "true" and any(
                entry["State"] == "Native" and (entry["Parent"] or entry["Folder"])
                for entry in tree["Entries"]):
            fail("the target catalog does not support hierarchy")


def _predefined_source_tree(source_path, kind, version, journal):
    import _cfe_transfer_predefined as pre
    state, root, error = _bsl_context_read(source_path, journal)
    if state != "ok":
        fail("predefined cannot be read: %s" % error)
    return pre.read_predefined(source_path, kind, version, borrowed=True,
                               journal=journal)


def _bsl_context_read(path, journal):
    import _cfe_transfer_bsl_context as bsl_context
    return bsl_context.read_xml_state(path, journal)


def predefined_sources_present(ext_dir):
    """True when an adopted object carries Ext/Predefined.xml (idempotence no-op)."""
    import _cfe_transfer_md as md
    for kind in ("Catalog", "ChartOfCharacteristicTypes", "ChartOfAccounts",
                 "ChartOfCalculationTypes"):
        directory = os.path.join(ext_dir, md.CHILD_TYPE_DIR.get(kind, kind + "s"))
        if not os.path.isdir(directory):
            continue
        for filename in os.listdir(directory):
            if not filename.lower().endswith(".xml"):
                continue
            name = filename[:-4]
            if os.path.isfile(os.path.join(directory, name, "Ext",
                                           "Predefined.xml")):
                return True
    return False


def _predefined_edit(ext_dir, cfg_dir, kind, name, cfg_hit, prefix,
                     dev_prefixes, journal, add_dev_objects=False,
                     outcome=None):
    """Plan predefined item writes applied by the same staged transaction."""
    import _cfe_transfer_predefined as pre
    import _cfe_transfer_md as md
    import _cfe_transfer_form_apply as form_apply
    import _cfe_transfer_bsl_context as bsl_context
    if kind not in pre.KIND_TYPES:
        return None

    def proof(status, source_present, native=0, bindings=0, kept=0,
              renamed=0, waiting=0):
        if outcome is None:
            return
        outcome["Predefined"] = {
            "SourcePresent": source_present, "Status": status,
            "Native": native, "Bindings": bindings, "Kept": kept,
            "Renamed": renamed, "Waiting": waiting}

    proof("NoChanges", False)
    directory = md.CHILD_TYPE_DIR.get(kind, kind + "s")
    source_path = os.path.join(ext_dir, directory, name, "Ext",
                               "Predefined.xml")
    target_path = os.path.join(cfg_dir, directory, cfg_hit, "Ext",
                               "Predefined.xml")
    if journal is not None:
        source_data = _read(source_path, journal, ext_dir)
        if source_data is None:
            proof("NoChanges", False)
            return None
    else:
        if not os.path.isfile(source_path):
            proof("NoChanges", False)
            return None
        source_data = None
    descriptor_path = os.path.join(ext_dir, directory, name + ".xml")
    if journal is not None:
        try:
            descriptor_path = bsl_context._safe_path(
                ext_dir, directory, name + ".xml")
        except (bsl_context.ContextError, OSError) as exc:
            fail("predefined descriptor is unsafe: %s" % exc)
    descriptor = pre.descriptor_version(descriptor_path, journal)
    _predefined_owner_guard(ext_dir, cfg_dir, kind, name, cfg_hit, directory,
                            journal, source_path, descriptor)
    source = pre.read_predefined(source_path, kind, descriptor, borrowed=True,
                                 journal=journal)
    if source is None:
        proof("NoChanges", source_data is not None)
        return None
    if journal is not None:
        target_data = _read(target_path, journal, cfg_dir)
        target_exists = target_data is not None
    else:
        target_data = None
        target_exists = os.path.isfile(target_path)
    if target_exists:
        destination = pre.read_predefined(target_path, kind, descriptor,
                                          journal=journal)
    else:
        destination = {"Entries": [], "ById": {}, "ByName": {}}
    owner_props = _predefined_owner_props(cfg_dir, directory, cfg_hit,
                                          journal=journal)
    plan = pre.borrow_plan(source, destination, "%s.%s" % (kind, name),
                           prefix, bool(add_dev_objects), dev_prefixes,
                           owner_props)
    status = plan.get("Status")
    if status:
        fail("predefined %s.%s: %s — %s"
             % (kind, name, status, plan.get("Reason") or ""))
    native_entries = [entry for entry in (source or {}).get("Entries", [])
                      if entry.get("State") == "Native"]
    renamed = plan.get("Renamed") or []
    waiting = plan.get("Waiting") or {}
    bindings = plan.get("Bindings") or {}
    kept = plan.get("Kept") or []
    if native_entries and not renamed and not waiting:
        proof_status = "Already"
    elif renamed:
        proof_status = "Pending"
    else:
        proof_status = "NoChanges"
    proof(proof_status, source_data is not None, native=len(native_entries),
          bindings=len(bindings), kept=len(kept), renamed=len(renamed),
          waiting=len(waiting))
    if not renamed:
        return None
    if journal is not None:
        if target_exists:
            document = form_apply.FormDocument.from_bytes(
                target_path, _read_required(target_path, journal, cfg_dir))
        else:
            document = form_apply.FormDocument.from_bytes(
                source_path, source_data)
            for child in list(document.root):
                document.root.remove(child)
    elif target_exists:
        document = form_apply.FormDocument.read(target_path)
    else:
        document = form_apply.FormDocument.read(source_path)
        for child in list(document.root):
            document.root.remove(child)
    if journal is not None:
        try:
            config_uuid_text = md.config_uuid(cfg_dir, journal=journal,
                                              root=cfg_dir)
        except (bsl_context.ContextError, OSError) as exc:
            fail("predefined owner uuid cannot be read: %s" % exc)
    else:
        config_uuid_text = md.config_uuid(cfg_dir)
    merged, added = pre.merge_predefined(
        document.root, source, destination, plan, kind, owner_props,
        config_uuid_text=config_uuid_text)
    if not added:
        return None
    data = document.to_bytes()
    extras = {"%s.%s.%s" % (kind, name, entry["Name"]): entry["Target"]
              for entry in plan["Renamed"]}
    return {"Path": target_path,
            "Bytes": data,
            "Before": (target_data if journal is not None
                       else (_read(target_path) if target_exists else None)),
            "Extras": extras, "OwnerProps": owner_props}


def _predefined_owner_props(cfg_dir, directory, cfg_hit, journal=None):
    import _cfe_transfer_md as md
    import _cfe_transfer_bsl_context as bsl_context
    path = os.path.join(cfg_dir, directory, cfg_hit + ".xml")
    if journal is not None:
        data = _read(path, journal, cfg_dir)
        if data is None:
            return None
        try:
            root = etree.fromstring(data, bsl_context._xml_parser())
        except Exception:  # noqa: BLE001 - legacy unreadable -> None
            return None
    else:
        state, root, _error = bsl_context.read_xml_state(path)
        if state != "ok":
            return None
    element = next((child for child in root if isinstance(child.tag, str)),
                   None)
    if element is None:
        return None
    return next((child for child in element if isinstance(child.tag, str)
                 and md.local_name(child.tag) == "Properties"), None)


def _capture_ref_map_files(cfg_dir, journal):
    """One journaled snapshot of StyleItems/CommonPictures for this plan."""
    import _cfe_transfer_bsl_context as bsl_context
    files = {}
    for folder in ("StyleItems", "CommonPictures"):
        try:
            directory = bsl_context._safe_path(cfg_dir, folder)
        except bsl_context.ContextError as exc:
            fail("reference map folder is unsafe: %s" % exc)
        try:
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
        except FileNotFoundError:
            continue
        except OSError as exc:
            fail("reference map folder cannot be read: %s (%s)"
                 % (directory, type(exc).__name__))
        for entry in entries:
            if not entry.name.lower().endswith(".xml"):
                continue
            try:
                is_symlink = entry.is_symlink()
            except OSError as exc:
                fail("reference map entry cannot be inspected: %s (%s)"
                     % (entry.path, type(exc).__name__))
            if is_symlink:
                continue
            try:
                regular = entry.is_file(follow_symlinks=False)
            except OSError as exc:
                fail("reference map entry cannot be inspected: %s (%s)"
                     % (entry.path, type(exc).__name__))
            if not regular:
                fail("reference map entry is not a regular file: %s"
                     % entry.path)
            rel = "%s/%s" % (folder, entry.name)
            files[rel] = _read_required(os.path.join(cfg_dir, folder, entry.name),
                                        journal, cfg_dir)
    return files


def _noop_proven(own, outcomes, adopted_ids):
    """Strict proof for the empty-union success: every selected object is Already."""
    if own["Pending"]:
        return False
    if any(not entry.get("Already") for entry in own["Plan"]):
        return False
    if outcomes is None:
        return False
    selected = {str(value) for value in adopted_ids}
    seen = set()
    for outcome in outcomes:
        object_id = outcome.get("Id")
        if object_id in seen or object_id not in selected:
            return False
        seen.add(object_id)
        if outcome.get("Status") not in ("Already", "NoChanges"):
            return False
        proof = outcome.get("Predefined") or {}
        native_ok = (proof.get("Status") == "Already"
                     and proof.get("SourcePresent")
                     and proof.get("Native", 0) >= 1
                     and proof.get("Bindings") == proof.get("Native")
                     and proof.get("Renamed") == 0
                     and proof.get("Waiting") == 0)
        if outcome.get("PredefinedSource") is not None and not native_ok:
            return False
        forms = outcome.get("Forms", 0)
        already = outcome.get("AlreadyForms", 0)
        nochange = outcome.get("NoChangeForms", 0)
        if forms < 1:
            if not native_ok:
                return False
            continue
        if forms != already + nochange:
            return False
        if already:
            if (outcome.get("Items", 0) < 1
                    or outcome.get("Transferred") != outcome.get("Items")):
                return False
        elif nochange != forms:
            return False
    return seen == selected


def build_form_plan(ext_dir, cfg_dir, name_filter, dev_prefixes=(),
                    journal=None, outcomes=None):
    """Plans for adopted-object form changes; module edits are refused here."""
    import _cfe_transfer_check as check
    import _cfe_transfer_form as form
    import _cfe_transfer_form_apply as form_apply
    import _cfe_transfer_bsl_context as bsl_context
    if journal is None:
        journal = bsl_context.SourceJournal()
    try:
        ext_props = check.read_config_props(ext_dir, journal, ext_dir)
        cfg_props = check.read_config_props(cfg_dir, journal, cfg_dir)
    except (bsl_context.ContextError, OSError) as exc:
        fail("form source cannot be read: %s" % exc)
    if ext_props is None or cfg_props is None:
        fail("Configuration.xml is missing")
    cfg_pools = {}
    for obj in cfg_props["Objects"]:
        cfg_pools.setdefault(obj["Type"], []).append(obj["Name"])
    prefix = ext_props["Prefix"]
    import _cfe_transfer_settings as transfer_settings
    try:
        settings = transfer_settings.read_transfer_settings(
            cfg_dir, journal=journal)
    except transfer_settings.SettingsError as exc:
        fail("%s; nothing was written" % exc)
    vendor_settings = settings["vendor"]
    plan = []
    source_digests = {}
    source_roots = {}
    ref_map_files = _capture_ref_map_files(cfg_dir, journal)
    for obj in ext_props["Objects"]:
        kind, name = obj["Type"], obj["Name"]
        if kind == "Language" or (name_filter and not _selected(obj, name_filter)):
            continue
        directory = md.CHILD_TYPE_DIR.get(kind, kind)
        try:
            ext_md = check.read_md_object(os.path.join(ext_dir, directory,
                                                       name + ".xml"),
                                          journal, ext_dir)
        except (bsl_context.ContextError, OSError) as exc:
            fail("form source cannot be read: %s" % exc)
        if ext_md is None:
            continue
        if not ext_md["Adopted"]:
            continue
        import _cfe_transfer_predefined as pre_kinds
        outcome = None
        if outcomes is not None:
            outcome = {"Id": "%s.%s" % (kind, name), "Status": None,
                       "Reason": "", "Forms": 0, "AlreadyForms": 0,
                       "NoChangeForms": 0, "Items": 0, "Transferred": 0,
                       "PredefinedSource": None}
            outcomes.append(outcome)
            if kind in pre_kinds.KIND_TYPES:
                source_pre = os.path.join(ext_dir, directory, name, "Ext",
                                          "Predefined.xml")
                outcome["PredefinedSource"] = _read(source_pre, journal, ext_dir)

        ranks = {"NoChanges": 0, "Already": 1, "Pending": 2, "Unverified": 3}

        def mark(status, reason):
            if outcome is None:
                return
            current = outcome["Status"]
            if current is None or ranks[status] > ranks[current]:
                outcome["Status"] = status
                outcome["Reason"] = reason

        form_names = []
        for child in md.child_objects(ext_md["Element"]):
            if md.local_name(child.tag) == "Form":
                child_name = md.md_child_name(child)
                if child_name:
                    form_names.append(child_name)
        if kind == "CommonForm":
            form_names.append(None)
        cfg_hit = check.find_name_in(cfg_pools.get(kind, []), name, prefix)
        if not form_names:
            mark("Unverified", "no form children")
            if cfg_hit:
                predefined_only = _predefined_edit(
                    ext_dir, cfg_dir, kind, name, cfg_hit, prefix,
                    dev_prefixes, journal,
                    bool(vendor_settings.get("AddDevObjects")),
                    outcome=outcome)
                proof = (outcome or {}).get("Predefined") or {}
                if predefined_only is not None:
                    if outcome is not None:
                        outcome["Status"] = "Pending"
                        outcome["Reason"] = "predefined changes are pending"
                    predefined_rel = "%s/%s/Ext/Predefined.xml" % (directory,
                                                                   name)
                    plan.append({
                        "Kind": "Predefined", "Name": predefined_rel,
                        "Display": "predefined " + predefined_rel,
                        "RelForm": None, "NoFormChange": True,
                        "ModuleBytes": None, "Prefix": prefix,
                        "Owner": os.path.join(cfg_dir, directory,
                                              cfg_hit + ".xml"),
                        "Predefined": dict(predefined_only),
                    })
                    _read(predefined_only["Path"], journal, cfg_dir)
                    source_digests.update(journal.snapshot())
                elif outcome is not None and proof.get("Status") == "Already":
                    outcome["Status"] = "Already"
                    outcome["Reason"] = "native predefined already transferred"
            continue
        if not cfg_hit:
            fail("adopted %s is not in the configuration" % name)
        predefined_edit = _predefined_edit(
            ext_dir, cfg_dir, kind, name, cfg_hit, prefix, dev_prefixes,
            journal, bool(vendor_settings.get("AddDevObjects")),
            outcome=outcome)
        object_planned = (predefined_edit or {}).get("Extras")
        for form_name in form_names:
            ext_form, cfg_form, rel = form.form_paths(
                ext_dir, cfg_dir, kind, name, form_name, prefix, cfg_hit)
            if not ext_form or not cfg_form:
                mark("Unverified", "form path is missing")
                continue
            if journal is not None:
                ext_form_data = _read(ext_form, journal, ext_dir)
                cfg_form_data = _read(cfg_form, journal, cfg_dir)
                if ext_form_data is None or cfg_form_data is None:
                    mark("Unverified", "form file is missing")
                    continue
            else:
                if not os.path.isfile(ext_form) or not os.path.isfile(cfg_form):
                    continue
            ext_module = os.path.join(os.path.dirname(ext_form), "Form",
                                      "Module.bsl")
            cfg_module = os.path.join(os.path.dirname(cfg_form), "Form",
                                      "Module.bsl")
            diff = (form.diff(ext_form, data=ext_form_data)
                    if journal is not None else form.diff(ext_form))
            if not diff or not diff.get("IsBorrowed") or diff.get("Total", 0) == 0:
                if outcome is not None and diff and diff.get("IsBorrowed"):
                    outcome["Forms"] += 1
                if not diff or not diff.get("IsBorrowed"):
                    mark("Unverified", "form is not borrowed")
                elif predefined_edit is None:
                    if outcome is not None:
                        outcome["NoChangeForms"] += 1
                    mark("NoChanges", "no form change")
                else:
                    mark("Pending", "predefined changes are pending")
                if predefined_edit is None:
                    continue
                data = cfg_form_data if journal is not None else _read(cfg_form)
                plan.append({
                    "Kind": "Form", "Name": rel, "Display": "predefined " + rel,
                    "RelForm": rel, "FormBytes": data, "ModuleBytes": None,
                    "Prefix": prefix, "CfgForm": cfg_form,
                    "CfgModule": cfg_module, "ExtForm": ext_form,
                    "ExtModule": ext_module,
                    "Owner": os.path.join(cfg_dir, directory, cfg_hit + ".xml"),
                    "ExpectedForm": data, "ExpectedModule": None,
                    "ExtDigest": _form_module_digest(ext_module, journal, ext_dir),
                    "ExtModuleRoot": ext_dir, "Items": [],
                    "NoFormChange": True,
                })
                _read(predefined_edit["Path"], journal, cfg_dir)
                source_digests.update(journal.snapshot())
                plan[-1]["Predefined"] = dict(predefined_edit)
                continue
            if journal is not None:
                try:
                    items = form.transfer_items(
                        diff, "Form", cfg_form, cfg_module, ext_module, prefix,
                        [], ext_dir=ext_dir, dev_prefixes=dev_prefixes,
                        journal=journal,
                        cfg_data=_read_required(cfg_form, journal, cfg_dir),
                        ext_module_root=ext_dir, cfg_module_root=cfg_dir,
                        ref_map_files=ref_map_files, cfg_dir=cfg_dir)
                except (bsl_context.ContextError, OSError) as exc:
                    fail("form %s items cannot be read: %s" % (rel, exc))
            else:
                items = form.transfer_items(
                    diff, "Form", cfg_form, cfg_module, ext_module, prefix, [],
                    ext_dir=ext_dir, dev_prefixes=dev_prefixes)
            ops = [item for item in items
                   if (item.get("Plan") or {}).get("Kind")]
            kinds = {(item.get("Plan") or {}).get("Kind") for item in ops}
            unsupported = kinds - (FORM_XML_KINDS | FORM_MODULE_KINDS)
            if unsupported:
                fail("form %s has unsupported plan kinds: %s"
                     % (rel, ", ".join(sorted(unsupported))))
            if not ops:
                if outcome is not None:
                    outcome["Forms"] += 1
                    outcome["Items"] += len(items)
                    outcome["Transferred"] += sum(
                        1 for item in items
                        if item.get("Status") == "TRANSFERRED")
                    if items and all(item.get("Status") == "TRANSFERRED"
                                     for item in items):
                        outcome["AlreadyForms"] += 1
                        mark("Already", "all form items already transferred")
                    else:
                        mark("Unverified", "form items are not transferred")
                if predefined_edit is None:
                    continue
                data = cfg_form_data if journal is not None else _read(cfg_form)
                plan.append({
                    "Kind": "Form", "Name": rel, "Display": "predefined " + rel,
                    "RelForm": rel, "FormBytes": data, "ModuleBytes": None,
                    "Prefix": prefix, "CfgForm": cfg_form,
                    "CfgModule": cfg_module, "ExtForm": ext_form,
                    "ExtModule": ext_module,
                    "Owner": os.path.join(cfg_dir, directory, cfg_hit + ".xml"),
                    "ExpectedForm": data, "ExpectedModule": None,
                    "ExtDigest": _form_module_digest(ext_module, journal, ext_dir),
                    "ExtModuleRoot": ext_dir, "Items": [],
                    "NoFormChange": True,
                })
                entry_predefined = dict(predefined_edit)
                _read(entry_predefined["Path"], journal, cfg_dir)
                source_digests.update(journal.snapshot())
                plan[-1]["Predefined"] = entry_predefined
                continue
            if outcome is not None:
                outcome["Forms"] += 1
                outcome["Items"] += len(items)
                outcome["Transferred"] += sum(
                    1 for item in items
                    if item.get("Status") == "TRANSFERRED")
                mark("Pending", "form changes are pending")
            module_needed = bool(kinds & FORM_MODULE_KINDS)
            for item in ops:
                plan_data = item.get("Plan") or {}
                if plan_data.get("Kind") == "command" and plan_data.get("Handlers"):
                    module_needed = True
                if plan_data.get("Kind") == "element":
                    node = plan_data["Rec"]["Node"]
                    if any(isinstance(child.tag, str)
                           and (child.text or "").strip()
                           and child.tag.rsplit("}", 1)[-1] in ("Event", "Action")
                           for child in node.iter()):
                        module_needed = True
            xml_ops = [item for item in ops
                       if (item.get("Plan") or {}).get("Kind") in FORM_XML_KINDS]
            if xml_ops:
                try:
                    if journal is not None:
                        data, applied, skipped = form_apply.apply_items(
                            cfg_form, ext_form, xml_ops, prefix, dev_prefixes,
                            cfg_data=_read_required(cfg_form, journal, cfg_dir),
                            ext_data=_read_required(ext_form, journal, ext_dir),
                            ref_map_files=ref_map_files, cfg_dir=cfg_dir)
                    else:
                        data, applied, skipped = form_apply.apply_items(
                            cfg_form, ext_form, xml_ops, prefix, dev_prefixes)
                except form_apply.FormApplyError as exc:
                    fail("form %s cannot be applied: %s; nothing was written"
                         % (rel, exc))
                if skipped or len(applied) != len(xml_ops):
                    fail("form %s could not apply every planned operation" % rel)
            else:
                data = cfg_form_data if journal is not None else _read(cfg_form)
            import _cfe_transfer_form_bsl as form_bsl
            if module_needed:
                try:
                    methods, attrs = _form_bsl_maps(
                        ext_form, cfg_form, cfg_module, ext_module, prefix,
                        dev_prefixes, journal, ext_dir=ext_dir,
                        cfg_dir=cfg_dir)
                except (bsl_context.ContextError, OSError) as exc:
                    fail("form %s module context cannot be read: %s" % (rel, exc))
                try:
                    module_bytes = form_bsl.apply_module(
                        cfg_module, ext_module, ops, prefix,
                        settings=vendor_settings, methods=methods, attrs=attrs,
                        ext_dir=ext_dir, cfg_dir=cfg_dir,
                        dev_prefixes=dev_prefixes, journal=journal,
                        planned_predefined=object_planned)
                except form_bsl.FormBslError as exc:
                    fail("form %s module edit failed: %s" % (rel, exc))
            else:
                module_bytes = None
            plan.append({
                "Kind": "Form", "Name": rel, "Display": "form " + rel,
                "RelForm": rel, "FormBytes": data,
                "ModuleBytes": module_bytes, "Prefix": prefix,
                "CfgForm": cfg_form, "CfgModule": cfg_module,
                "ExtForm": ext_form, "ExtModule": ext_module,
                "Owner": os.path.join(cfg_dir, directory, cfg_hit + ".xml"),
                "ExpectedForm": (cfg_form_data if journal is not None
                                 else _read(cfg_form)),
                "ExpectedModule": ((_read(cfg_module, journal, cfg_dir)
                                    if journal is not None
                                    else (_read(cfg_module)
                                          if os.path.isfile(cfg_module) else None))),
                "ExtDigest": _form_module_digest(ext_module, journal, ext_dir),
                "ExtModuleRoot": ext_dir,
                "Items": ops,
            })
            if predefined_edit is not None:
                entry_predefined = dict(predefined_edit)
                source_digests.update(journal.snapshot())
                plan[-1]["Predefined"] = entry_predefined
            if predefined_edit is not None:
                if journal is not None:
                    _read(predefined_edit["Path"], journal, cfg_dir)
                else:
                    journal.record(predefined_edit["Path"])
            for path, root in ((ext_form, ext_dir), (ext_module, ext_dir),
                               (cfg_form, cfg_dir), (cfg_module, cfg_dir)):
                _read(path, journal, root)
            snapshot = journal.snapshot()
            source_digests.update(snapshot)
            source_roots.update(_source_roots(snapshot, ext_dir, cfg_dir))
    if not plan:
        raise NoFormChanges("no supported form changes to transfer")
    seen_predefined = set()
    for entry in plan:
        predefined = entry.get("Predefined")
        if predefined is not None:
            key = os.path.abspath(predefined["Path"])
            if key in seen_predefined:
                entry.pop("Predefined", None)
            else:
                seen_predefined.add(key)
    final_snapshot = journal.snapshot()
    source_digests.update(final_snapshot)
    source_roots.update(_source_roots(final_snapshot, ext_dir, cfg_dir))
    for entry in plan:
        entry["SourceDigests"] = dict(source_digests)
        entry["SourceRoots"] = dict(source_roots)
    return plan


def _verify_source_digests(digests, roots, written_expected=None):
    import _cfe_transfer_bsl_context as bsl_context
    written_paths = {os.path.abspath(path)
                     for path in (written_expected or {})}
    for path, digest in (digests or {}).items():
        if os.path.abspath(path) in written_paths:
            continue
        try:
            current = bsl_context.source_hash(path, (roots or {}).get(path))
        except (bsl_context.ContextError, OSError) as exc:
            fail("source cannot be read: %s" % exc)
        if current != digest:
            fail("%s changed after planning; nothing was written" % path)


def _verify_entry(entry, written_expected):
    """Sources must stay as planned; targets must be original or our planned bytes."""
    written_paths = {os.path.abspath(path) for path in written_expected}
    _verify_source_digests(entry.get("SourceDigests"),
                           entry.get("SourceRoots"), written_expected)
    predefined = entry.get("Predefined")
    if entry.get("Kind") == "Predefined":
        pairs = ([(predefined["Path"], predefined["Before"],
                   predefined["Bytes"])] if predefined is not None else [])
    else:
        pairs = [(entry["CfgForm"], entry["ExpectedForm"], entry["FormBytes"])]
        if entry["ExpectedModule"] is not None:
            pairs.append((entry["CfgModule"], entry["ExpectedModule"],
                          entry.get("ModuleBytes")))
        if predefined is not None:
            pairs.append((predefined["Path"], predefined["Before"],
                          predefined["Bytes"]))
    for path, original, planned in pairs:
        if os.path.abspath(path) in written_paths:
            expected = written_expected[path]
        else:
            expected = original
        current = _read(path) if os.path.isfile(path) else None
        if current != expected:
            fail("%s changed after planning; nothing was written" % path)


def _prepare_own(ext_dir, cfg_dir, name_filter, journal=None):
    _overlapping_roots(ext_dir, cfg_dir)
    try:
        import support_guard
        support_guard.assert_edit_allowed(cfg_dir, "editable")
        support_guard.assert_edit_allowed(ext_dir, "editable")
    except SystemExit as exc:
        fail("support guard refused the transfer (exit %s); nothing was written"
             % exc.code)
    except ImportError as exc:
        fail("support guard is unavailable (%s); nothing was written" % exc)
    validator = _validator("meta-validate")
    if not os.path.isfile(validator):
        fail("meta-validate.py is missing: %s; nothing was written" % validator)
    config_path = os.path.join(cfg_dir, "Configuration.xml")
    _ensure_plain_target(config_path, cfg_dir)
    initial_registry = _read_required(config_path, journal, cfg_dir)
    plan = build_plan(ext_dir, cfg_dir, name_filter, initial_registry,
                      journal=journal)
    if _read_required(config_path, journal, cfg_dir) != initial_registry:
        fail("Configuration.xml changed during planning; nothing was written")
    pending = [entry for entry in plan
               if not entry["Already"] or entry.get("Partial")
               or entry.get("ForceWrite")]
    _verify_expected(cfg_dir, plan, journal)
    config_after = initial_registry
    for entry in pending:
        if entry.get("Register") is None:
            continue
        config_after = _register_child(config_after, entry["RegisterKind"],
                                       entry["Register"])
    try:
        etree.fromstring(config_after)
    except Exception as exc:  # noqa: BLE001
        fail("registration produces invalid Configuration.xml: %s" % exc)
    for entry in pending:
        if entry["Descriptor"]:
            _parse_element(entry["Descriptor"])
    source_digests = journal.snapshot() if journal is not None else {}
    source_roots = _source_roots(source_digests, ext_dir, cfg_dir)
    return {"Plan": plan, "Pending": pending,
            "InitialRegistry": initial_registry, "ConfigAfter": config_after,
            "Snapshot": _snapshot_from(plan, initial_registry),
            "SourceDigests": source_digests, "SourceRoots": source_roots,
            "ExtDir": ext_dir, "Validator": validator}


def _form_targets(cfg_dir, entry):
    targets = []
    if not entry.get("NoFormChange"):
        targets.append((entry["CfgForm"], entry["FormBytes"],
                        entry["ExpectedForm"]))
    if entry.get("ModuleBytes") is not None:
        targets.append((entry["CfgModule"], entry["ModuleBytes"],
                        entry["ExpectedModule"]))
    predefined = entry.get("Predefined")
    if predefined is not None:
        targets.append((predefined["Path"], predefined["Bytes"],
                        predefined["Before"]))
    return targets


def _capture_tree_files(root, sink):
    import _cfe_transfer_bsl_context as bsl_context
    root = os.path.abspath(root)
    try:
        root_info = os.lstat(root)
    except OSError as exc:
        fail("source tree cannot be read: %s" % exc)
    if stat.S_ISLNK(root_info.st_mode):
        fail("source tree root is a symbolic link: %s" % root)
    if not stat.S_ISDIR(root_info.st_mode):
        fail("source tree root is not a directory: %s" % root)

    def walk_error(exc):
        fail("source tree cannot be read: %s" % exc)

    for base, dirs, files in os.walk(root, followlinks=False,
                                     onerror=walk_error):
        dirs[:] = sorted(dirs)
        for name in dirs:
            full = os.path.join(base, name)
            try:
                info = os.lstat(full)
            except OSError as exc:
                fail("source directory cannot be read: %s" % exc)
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                fail("source directory is not a regular directory: %s" % full)
        for name in sorted(files):
            full = os.path.join(base, name)
            rel = os.path.relpath(full, root)
            try:
                path = bsl_context._safe_path(root, *rel.split(os.sep))
            except bsl_context.ContextError as exc:
                fail("source path is unsafe: %s" % exc)
            except OSError as exc:
                fail("source path cannot be read: %s" % exc)
            try:
                info = os.lstat(path)
            except FileNotFoundError:
                fail("source disappeared while capturing: %s" % path)
            except OSError as exc:
                fail("source cannot be read: %s" % exc)
            if not stat.S_ISREG(info.st_mode):
                fail("source is not a regular file: %s" % path)
            try:
                digest = bsl_context.source_hash(path, root)
            except (bsl_context.ContextError, OSError) as exc:
                fail("source cannot be read: %s" % exc)
            if digest is None:
                fail("source disappeared while capturing: %s" % path)
            path = os.path.abspath(path)
            if path in sink and sink[path][0] != digest:
                fail("source changed while capturing: %s" % path)
            sink[path] = (digest, root)


def _verify_capture(sink):
    import _cfe_transfer_bsl_context as bsl_context
    for path, (digest, root) in sink.items():
        try:
            rel = os.path.relpath(path, root)
            safe = bsl_context._safe_path(root, *rel.split(os.sep))
        except bsl_context.ContextError as exc:
            fail("source path is unsafe: %s" % exc)
        except OSError as exc:
            fail("source path cannot be read: %s" % exc)
        try:
            info = os.lstat(safe)
        except FileNotFoundError:
            fail("%s changed after planning; nothing was written" % path)
        except OSError as exc:
            fail("source cannot be read: %s" % exc)
        if not stat.S_ISREG(info.st_mode):
            fail("source is not a regular file: %s" % path)
        try:
            current = bsl_context.source_hash(safe, root)
        except (bsl_context.ContextError, OSError) as exc:
            fail("source cannot be read: %s" % exc)
        if current != digest:
            fail("%s changed after planning; nothing was written" % path)


def _dedupe_targets(targets):
    result = {}
    for rel, data, expected in targets:
        if rel in result:
            if result[rel][0] != data or result[rel][1] != expected:
                fail("two planned targets for %s differ; nothing was written"
                     % rel)
            continue
        result[rel] = (data, expected)
    return result


def transfer_mixed(ext_dir, cfg_dir, name_filter, dev_prefixes=()):
    """Unified prepare for own+adopted, one lock, one commit, target-only rollback."""
    import _cfe_transfer_form_diff as form_diff
    import support_guard
    _overlapping_roots(ext_dir, cfg_dir)
    sources = {}
    _capture_tree_files(ext_dir, sources)
    _capture_tree_files(cfg_dir, sources)
    import _cfe_transfer_bsl_context as bsl_context
    shared_journal = bsl_context.SourceJournal()
    own_ids, adopted_ids = selection_partition(ext_dir, name_filter,
                                               journal=shared_journal)
    import _cfe_transfer_child_plan as child_plan
    child_ids = child_plan.parse_selections(name_filter)
    if not own_ids and not adopted_ids and not child_ids:
        fail("no selected objects to transfer")
    own_journal = None
    if child_ids:
        own_journal = shared_journal
    if own_ids and all(str(value).lower().startswith(MIXED_SHARED_PREFIXES)
                       for value in own_ids):
        own_journal = shared_journal
    merged_ids = list(own_ids)
    for item in child_ids:
        if item["Id"] not in merged_ids:
            merged_ids.append(item["Id"])
    own = (_prepare_own(ext_dir, cfg_dir, merged_ids,
                        journal=own_journal)
           if (own_ids or child_ids)
           else {"Plan": [], "Pending": [], "InitialRegistry": None,
                 "ConfigAfter": None, "Snapshot": {}, "Validator": None,
                 "SourceDigests": {}, "SourceRoots": {}})
    form_plan = []
    outcomes = []
    if adopted_ids:
        try:
            form_plan = build_form_plan(ext_dir, cfg_dir, adopted_ids,
                                        dev_prefixes, journal=shared_journal,
                                        outcomes=outcomes)
        except NoFormChanges:
            form_plan = []
    if own_journal is not None and own_ids:
        own["SourceDigests"] = own_journal.snapshot()
        own["SourceRoots"] = _source_roots(own["SourceDigests"], ext_dir,
                                           cfg_dir)
    def rel_of(path):
        return os.path.relpath(path, cfg_dir).replace(os.sep, "/")

    targets = []
    for entry in own["Pending"]:
        owner_file = entry.get("OwnerFile")
        if owner_file:
            targets.append((owner_file["Rel"], owner_file["Data"],
                            owner_file["Before"]))
        if not entry.get("Partial"):
            targets.append((entry["RelDescriptor"], entry["Descriptor"],
                            (entry.get("Expected") or {}).get(
                                entry["RelDescriptor"])))
        if entry["Module"] is not None:
            targets.append((entry["RelModule"], entry["Module"],
                            (entry.get("Expected") or {}).get(
                                entry["RelModule"])))
        for rel, data in (entry.get("Files") or {}).items():
            full = "%s/%s" % (entry["ObjectDir"], rel)
            targets.append((full, data,
                            (entry.get("Expected") or {}).get(full)))
    for entry in form_plan:
        for path, data, expected in _form_targets(cfg_dir, entry):
            targets.append((rel_of(path), data, expected))
    if own["ConfigAfter"] is not None \
            and own["ConfigAfter"] != own["InitialRegistry"]:
        targets.append(("Configuration.xml", own["ConfigAfter"],
                        own["InitialRegistry"]))
    union = _dedupe_targets(targets)
    _verify_capture(sources)
    for rel, (data, expected) in union.items():
        if expected is None:
            continue
        captured = sources.get(os.path.abspath(
            os.path.join(cfg_dir, *rel.split("/"))))
        if captured is None \
                or captured[0] != hashlib.sha256(expected).hexdigest():
            fail("%s changed while planning; nothing was written" % rel)
    for rel in union:
        sources.pop(os.path.abspath(os.path.join(cfg_dir, *rel.split("/"))),
                    None)
    if not own["Pending"] and not form_plan and not union:
        if _noop_proven(own, outcomes, adopted_ids):
            _verify_capture(sources)
            final_digests = shared_journal.snapshot()
            _verify_source_digests(final_digests,
                                   _source_roots(final_digests, ext_dir,
                                                 cfg_dir))
            return own["Plan"], []
        fail("no supported changes to transfer")

    lock_acquired = False
    stage = None
    backup = None
    written = {}
    written_expected = {}
    written_backup = {}
    try:
        _open_lock(cfg_dir)
        lock_acquired = True
        stage = tempfile.mkdtemp(prefix=".cfe-transfer-stage-")
        backup = tempfile.mkdtemp(prefix=".cfe-transfer-backup-")
        if own["Snapshot"]:
            _verify_snapshot(cfg_dir, own["Snapshot"])
        for entry in form_plan:
            _verify_entry(entry, written_expected)
        _verify_capture(sources)
        for rel in union:
            full = os.path.join(cfg_dir, *rel.split("/"))
            _ensure_plain_target(full, cfg_dir)
            try:
                support_guard.assert_edit_allowed(full, "editable")
            except SystemExit as exc:
                fail("support guard refused target %s (exit %s); nothing was "
                     "written" % (rel, exc.code))
        for entry in own["Pending"]:
            owner_file = entry.get("OwnerFile")
            if owner_file:
                staged_owner = os.path.join(stage,
                                            *owner_file["Rel"].split("/"))
                os.makedirs(os.path.dirname(staged_owner), exist_ok=True)
                with open(staged_owner, "wb") as handle:
                    handle.write(owner_file["Data"])
            if entry["RelDescriptor"]:
                # An inline child has no standalone descriptor to stage.
                staged = os.path.join(stage, entry["RelDescriptor"])
                os.makedirs(os.path.dirname(staged), exist_ok=True)
                with open(staged, "wb") as handle:
                    handle.write(entry["Descriptor"])
            if entry["Module"] is not None:
                module_staged = os.path.join(stage, entry["RelModule"])
                os.makedirs(os.path.dirname(module_staged), exist_ok=True)
                with open(module_staged, "wb") as handle:
                    handle.write(entry["Module"])
            for rel, data in sorted((entry.get("Files") or {}).items()):
                target_file = os.path.join(stage, entry["ObjectDir"],
                                           *rel.split("/"))
                os.makedirs(os.path.dirname(target_file), exist_ok=True)
                with open(target_file, "wb") as handle:
                    handle.write(data)
            if entry.get("StageSiblings"):
                # Same staged context as the own route: a partial write of an
                # existing owner needs that owner's existing payload beside the
                # planned files, or the validator reports the kept children as
                # missing. Planned files are already staged and never overwritten.
                _stage_existing_owner_files(stage, cfg_dir, shared_journal,
                                            entry["RelDescriptor"])
        if own["Pending"]:
            registry = (own.get("ConfigAfter") or own.get("InitialRegistry"))
            if registry is None:
                with open(os.path.join(cfg_dir, "Configuration.xml"), "rb") as handle:
                    registry = handle.read()
            with open(os.path.join(stage, "Configuration.xml"), "wb") as handle:
                handle.write(registry)
            _stage_dependency_context(stage, cfg_dir, shared_journal,
                                      own["Pending"])
            for entry in own["Pending"]:
                _stage_validation_files(stage, entry, entry["Target"])
            for entry in own["Pending"]:
                if entry["RelDescriptor"]:
                    _run_validator(os.path.join(stage,
                                                entry["RelDescriptor"]))
            _run_owner_validators(stage, own["Pending"], cfg_dir,
                                   shared_journal)
            for entry in own["Pending"]:
                _run_xdto_validator(stage, entry)
            for entry in own["Pending"]:
                _run_template_validator(stage, entry)
            for entry in own["Pending"]:
                _run_common_form_validator(stage, entry)
            for entry in own["Pending"]:
                _run_child_form_validator(stage, entry)
            # Owner validation reads existing cfg siblings into shared_journal;
            # capture every read made during staging before the final/per-write
            # verification decides that the configuration still matches.
            digests = shared_journal.snapshot()
            own["SourceDigests"] = digests
            own["SourceRoots"] = _source_roots(digests, ext_dir, cfg_dir)
        for index, entry in enumerate(form_plan):
            if entry.get("NoFormChange"):
                continue
            staged = os.path.join(stage, "form-%d.xml" % index)
            with open(staged, "wb") as handle:
                handle.write(entry["FormBytes"])
            staged_module = None
            if entry.get("ModuleBytes") is not None:
                staged_module = os.path.join(stage, "module-%d.bsl" % index)
                with open(staged_module, "wb") as handle:
                    handle.write(entry["ModuleBytes"])
            errors = form_diff.get_form_validate_errors(
                staged, entry["CfgForm"], staged_module)
            if errors:
                fail("form-validate rejected %s: %s"
                     % (entry["RelForm"], errors[0]))
        for rel in union:
            _ensure_plain_target(os.path.join(cfg_dir, *rel.split("/")),
                                 cfg_dir)
        _verify_capture(sources)
        _verify_source_digests(own.get("SourceDigests"),
                               own.get("SourceRoots"), written_expected)
        for entry in form_plan:
            _verify_entry(entry, written_expected)
        for rel, (data, expected) in union.items():
            full = os.path.join(cfg_dir, *rel.split("/"))
            _ensure_plain_target(full, cfg_dir)
            current = _read(full) if os.path.isfile(full) else None
            if current != expected:
                fail("%s changed after planning; nothing was written" % rel)
        cfg_root = os.path.abspath(cfg_dir)
        created_dirs = []
        for rel, (data, expected) in union.items():
            full = os.path.join(cfg_dir, *rel.split("/"))
            _ensure_plain_target(full, cfg_dir)
            for entry in form_plan:
                _verify_entry(entry, written_expected)
            _verify_source_digests(own.get("SourceDigests"),
                                   own.get("SourceRoots"), written_expected)
            _verify_capture(sources)
            _ensure_plain_target(full, cfg_dir)
            current = _read(full) if os.path.isfile(full) else None
            if current != expected:
                fail("%s changed during transfer; nothing was written" % rel)
            parent = os.path.dirname(full)
            probe = parent
            missing = []
            while os.path.abspath(probe).startswith(cfg_root + os.sep) \
                    and not os.path.isdir(probe):
                missing.append(probe)
                probe = os.path.dirname(probe)
            os.makedirs(parent, exist_ok=True)
            created_dirs.extend(missing)
            _ensure_plain_target(full, cfg_dir)
            backup_file = None
            if expected is not None:
                backup_file = os.path.join(backup, *rel.split("/"))
                os.makedirs(os.path.dirname(backup_file), exist_ok=True)
                shutil.copy2(full, backup_file)
            # Component lstat is repeated as close to the replace as possible;
            # a concurrent swap between this check and os.replace is not closed.
            _ensure_plain_target(full, cfg_dir)
            _write_atomic(full, data)
            written[rel] = data
            written_backup[rel] = backup_file
            written_expected[full] = data
        shutil.rmtree(backup, ignore_errors=True)
        return own["Plan"] + form_plan, [(os.path.join(cfg_dir, *rel.split("/")),
                                          None) for rel in written]
    except BaseException as exc:
        failures = []
        for rel, data in reversed(list(written.items())):
            full = os.path.join(cfg_dir, *rel.split("/"))
            backup_file = written_backup.get(rel)
            try:
                _ensure_plain_target(full, cfg_dir)
                if backup_file is not None:
                    _restore_backup(full, backup_file)
                elif os.path.exists(full):
                    os.remove(full)
            except (OSError, TransferError):
                failures.append(full)
        for path in sorted(set(locals().get("created_dirs", [])),
                           key=len, reverse=True):
            try:
                os.rmdir(path)
            except OSError:
                pass
        if failures:
            fail("mixed transfer failed (%s); restore failed for %s; backups "
                 "kept at %s" % (exc, ", ".join(failures), backup))
        if backup:
            shutil.rmtree(backup, ignore_errors=True)
        if isinstance(exc, TransferError):
            raise
        fail("mixed transfer failed: %s; written targets restored" % exc)
    finally:
        if stage:
            shutil.rmtree(stage, ignore_errors=True)
        if lock_acquired:
            try:
                os.remove(os.path.join(cfg_dir, LOCK_NAME))
            except OSError:
                pass


def transfer_forms(ext_dir, cfg_dir, name_filter, dev_prefixes=()):
    """Atomic form+module transaction for adopted objects.

    Atomic means: no target is left half-written on a caught failure — every
    written file is restored from its backup. It is not a crash-atomic journal:
    a process kill between two os.replace calls can leave a mixed state.
    """
    _overlapping_roots(ext_dir, cfg_dir)
    try:
        import support_guard
    except Exception as exc:  # noqa: BLE001
        fail("support guard is unavailable (%s); nothing was written" % exc)
    try:
        support_guard.assert_edit_allowed(cfg_dir, "editable")
    except SystemExit as exc:
        fail("support guard refused the configuration (exit %s); nothing was written"
             % exc.code)
    config_path = os.path.join(cfg_dir, "Configuration.xml")
    _ensure_plain_target(config_path, cfg_dir)
    initial_registry = _read(config_path)
    plan = build_form_plan(ext_dir, cfg_dir, name_filter, dev_prefixes)
    if _read(config_path) != initial_registry:
        fail("Configuration.xml changed during planning; nothing was written")
    for entry in plan:
        guarded = [entry["Owner"]]
        if entry.get("Kind") == "Predefined":
            guarded.append(entry["Predefined"]["Path"])
        else:
            guarded.extend((entry["CfgForm"], entry["CfgModule"],
                            entry["ExtForm"], entry["ExtModule"]))
        for path in guarded:
            if not path or not os.path.isfile(path):
                continue
            if _within(cfg_dir, path):
                _ensure_plain_target(path, cfg_dir)
            try:
                support_guard.assert_edit_allowed(path, "editable")
            except SystemExit as exc:
                fail("support guard refused %s (exit %s); nothing was written"
                     % (path, exc.code))
    lock_path = _open_lock(cfg_dir)
    stage = None
    backup = None
    written = []
    try:
        for entry in plan:
            if entry.get("Kind") != "Predefined" \
                    and _form_module_digest(entry["ExtModule"],
                                            root=ext_dir) != entry["ExtDigest"]:
                fail("%s changed after planning; nothing was written"
                     % entry["ExtModule"])
            _verify_entry(entry, {})
        if _read(config_path) != initial_registry:
            fail("Configuration.xml changed after planning; nothing was written")
        stage = tempfile.mkdtemp(prefix=".cfe-transfer-stage-")
        backup = tempfile.mkdtemp(prefix=".cfe-transfer-backup-")
        import _cfe_transfer_form as form
        import _cfe_transfer_form_diff as form_diff
        for index, entry in enumerate(plan):
            if entry.get("NoFormChange"):
                continue
            staged = os.path.join(stage, entry["RelForm"])
            os.makedirs(os.path.dirname(staged), exist_ok=True)
            with open(staged, "wb") as handle:
                handle.write(entry["FormBytes"])
            if entry.get("ModuleBytes") is not None:
                staged_module = os.path.join(stage, "module-%d.bsl" % index)
                with open(staged_module, "wb") as handle:
                    handle.write(entry["ModuleBytes"])
            else:
                staged_module = (entry["CfgModule"]
                                 if os.path.isfile(entry["CfgModule"]) else None)
            errors = form_diff.get_form_validate_errors(
                staged, entry["CfgForm"], staged_module)
            if errors:
                fail("form-validate rejected %s: %s"
                     % (entry["RelForm"], errors[0]))
            readback = form.transfer_items(
                form.diff(entry["ExtForm"]), "Form", staged, staged_module,
                entry["ExtModule"], entry["Prefix"], [], ext_dir=ext_dir,
                dev_prefixes=dev_prefixes)
            transferred = [item["Text"] for item in readback
                           if item["Status"] == "TRANSFERRED"]
            for applied in entry["Items"]:
                key = applied.get("PlanKey") or applied.get("Text") or ""
                if not key:
                    continue
                plan_data = applied.get("Plan") or {}
                if plan_data.get("Kind") in ("command", "command-bind"):
                    name = plan_data.get("Name") or ""
                    confirmed = any(
                        text.startswith("command %s[" % name)
                        or text.startswith("command %s " % name)
                        or text.startswith("+ command %s" % name)
                        for text in transferred)
                else:
                    confirmed = any(
                        text == key or text.startswith(key + " ")
                        or text.startswith(key + ":") or text.startswith(key + "(")
                        for text in transferred)
                if not confirmed:
                    fail("read-back did not confirm %s in %s (transferred=%r)"
                         % (key, entry["RelForm"], transferred))
        if _read(config_path) != initial_registry:
            fail("Configuration.xml changed during transfer; nothing was written")
        for entry in plan:
            if entry.get("Kind") == "Predefined":
                continue
            if _read(entry["CfgForm"]) != entry["ExpectedForm"]:
                fail("%s changed during transfer; nothing was written"
                     % entry["RelForm"])
            if entry["ExpectedModule"] is not None:
                current = (_read(entry["CfgModule"])
                           if os.path.isfile(entry["CfgModule"]) else None)
                if current != entry["ExpectedModule"]:
                    fail("%s changed during transfer; nothing was written"
                         % entry["CfgModule"])
            if entry.get("Kind") != "Predefined" \
                    and _form_module_digest(entry["ExtModule"],
                                            root=ext_dir) != entry["ExtDigest"]:
                fail("%s changed during transfer; nothing was written"
                     % entry["ExtModule"])
        written_expected = {}
        for entry in plan:
            _verify_entry(entry, written_expected)
            targets = []
            if not entry.get("NoFormChange"):
                targets.append((entry["CfgForm"], entry["FormBytes"]))
            if entry.get("ModuleBytes") is not None:
                targets.append((entry["CfgModule"], entry["ModuleBytes"]))
            if entry.get("Predefined") is not None:
                targets.append((entry["Predefined"]["Path"],
                                entry["Predefined"]["Bytes"]))
            for target, data in targets:
                rel = os.path.relpath(target, cfg_dir)
                backup_path = os.path.join(backup, rel.replace(os.sep, "/"))
                if os.path.isfile(target):
                    os.makedirs(os.path.dirname(backup_path), exist_ok=True)
                    shutil.copy2(target, backup_path)
                else:
                    backup_path = None
                _write_atomic(target, data)
                written_expected[target] = data
                written.append((target, backup_path))
        shutil.rmtree(backup, ignore_errors=True)
        return plan, written
    except BaseException as exc:
        rollback_failed = []
        for target, backup_path in reversed(written):
            try:
                if backup_path is not None:
                    _restore_backup(target, backup_path)
                elif os.path.exists(target):
                    os.remove(target)
                    _prune_empty_parents(target, cfg_dir)
            except OSError:
                rollback_failed.append(target)
        if rollback_failed:
            fail("transfer failed; rollback failed for %s; backups kept at %s"
                 % (", ".join(rollback_failed), backup))
        if backup:
            shutil.rmtree(backup, ignore_errors=True)
        fail("transfer failed: %s; rolled back" % exc)
    finally:
        if stage:
            shutil.rmtree(stage, ignore_errors=True)
        if backup and os.path.isdir(backup) and not os.listdir(backup):
            shutil.rmtree(backup, ignore_errors=True)
        _release_lock(lock_path)
