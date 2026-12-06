#!/usr/bin/env python3
# cfe-transfer (check engine) — own root object files and catalog children.
# A real check for an own object: the descriptor and every source file under the
# object directory are compared with the configuration (same path, target name
# mapped). Missing -> NOT_TRANSFERRED, different -> DIVERGED, same -> TRANSFERRED.
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.

import os
import re

from lxml import etree

from _cfe_transfer_bsl import (find_names_in, lexical_spans, proc_names,
                            read_bsl_module, remove_prefix)

import _cfe_transfer_md as md


def object_paths(type_name, name):
    directory = md.CHILD_TYPE_DIR.get(type_name)
    if directory is None:
        return None
    return {
        "Dir": directory,
        "Descriptor": "%s/%s.xml" % (directory, name),
        "ObjectDir": "%s/%s" % (directory, name),
    }


EXCLUDED_NAMES = {"__pycache__", ".DS_Store", ".git", ".svn", ".hg"}


def file_equal(left, right):
    try:
        with open(left, "rb") as left_handle, open(right, "rb") as right_handle:
            return left_handle.read() == right_handle.read()
    except OSError:
        return False


def cfg_issues(cfg_dir, path):
    """A configuration-side symlink or a path outside the real root is not clean."""
    root = os.path.realpath(cfg_dir)
    real = os.path.realpath(path)
    try:
        inside = os.path.commonpath([root, real]) == root
    except ValueError:
        inside = False
    result = []
    if not inside:
        result.append("configuration path leaves the configuration tree: %s" % path)
    current = os.path.abspath(cfg_dir)
    rel = os.path.relpath(os.path.abspath(path), current)
    for part in rel.split(os.sep):
        if part in ("", "."):
            continue
        current = os.path.join(current, part)
        if os.path.islink(current):
            result.append("configuration path goes through a symbolic link: %s" % current)
            break
    return result


def source_issues(ext_dir, type_name, name):
    """Symlinked directories/files may leak or loop: report MANUAL, never compare."""
    paths = object_paths(type_name, name)
    issues = []
    if paths is None:
        return issues
    base = os.path.join(ext_dir, paths["ObjectDir"])
    if not os.path.isdir(base):
        return issues
    if os.path.islink(base):
        return ["source object directory is a symbolic link: %s" % base]
    for root, dirs, files in os.walk(base, followlinks=False):
        for directory in list(dirs):
            if os.path.islink(os.path.join(root, directory)):
                issues.append("source directory is a symbolic link: %s"
                              % os.path.join(root, directory))
                dirs.remove(directory)
        for filename in files:
            full = os.path.join(root, filename)
            if os.path.islink(full):
                issues.append("source file is a symbolic link: %s" % full)
    return issues


def object_files(ext_dir, type_name, name):
    """Every source file under the object directory, relative to the extension root."""
    paths = object_paths(type_name, name)
    if paths is None:
        return []
    base = os.path.join(ext_dir, paths["ObjectDir"])
    result = []
    if not os.path.isdir(base) or os.path.islink(base):
        return result
    for root, dirs, files in os.walk(base, followlinks=False):
        dirs[:] = [directory for directory in dirs
                   if not os.path.islink(os.path.join(root, directory))
                   and directory not in EXCLUDED_NAMES]
        for filename in files:
            full = os.path.join(root, filename)
            if os.path.islink(full) or filename in EXCLUDED_NAMES:
                continue
            result.append(os.path.relpath(full, ext_dir).replace(os.sep, "/"))
    return sorted(result)


FIXED_SEGMENTS = {
    "Ext", "Forms", "Templates", "Commands", "Form", "Module.bsl", "Form.xml",
    "Template.xml", "ObjectModule.bsl", "CommandModule.bsl", "ManagerModule.bsl",
    "RecordSetModule.bsl", "ValueManagerModule.bsl",
}


def target_rel(rel, type_name, name, target, prefix):
    parts = rel.split("/")
    if len(parts) >= 2 and parts[0] == object_paths(type_name, name)["Dir"] \
            and parts[1] == name:
        parts = [parts[0], target] + parts[2:]
    out = []
    for index, part in enumerate(parts):
        if index < 2 or part in FIXED_SEGMENTS:
            out.append(part)
            continue
        stem, dot, extension = part.partition(".")
        out.append(remove_prefix(stem, prefix) + (dot + extension if dot else ""))
    return "/".join(out)


def _strip_prefix_tree(node, prefix):
    if isinstance(node.tag, str):
        node.text = remove_prefix(node.text or "", prefix) or None
        for key, value in list(node.attrib.items()):
            node.set(key, remove_prefix(value, prefix))
        for child in node:
            _strip_prefix_tree(child, prefix)
    return node


def normalize_xml(path, prefix, target=None):
    try:
        root = etree.parse(path).getroot()
    except Exception:  # noqa: BLE001
        return None
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        for key in list(node.attrib):
            local = etree.QName(key).localname if isinstance(key, str) else key
            if local in ("uuid", "id", "version") or                     (local in ("name",) and node.get("name") is not None):
                if local == "name":
                    continue
                del node.attrib[key]
    if target:
        for node in root.iter():
            if not isinstance(node.tag, str):
                continue
            for child in node:
                if isinstance(child.tag, str) and etree.QName(child.tag).localname == "Name":
                    child.text = target
    return _strip_prefix_tree(root, prefix)


def xml_equal(ext_path, cfg_path, prefix, target):
    left = normalize_xml(ext_path, prefix, target)
    right = normalize_xml(cfg_path, prefix, None)
    if left is None or right is None:
        return False
    return md._unit_signature(left) == md._unit_signature(right)


COLLECTIONS = {
    "Справочники": "Catalog", "Catalogs": "Catalog", "Документы": "Document",
    "Documents": "Document", "Перечисления": "Enum", "Enums": "Enum",
    "ОбщиеКоманды": "CommonCommand", "CommonCommands": "CommonCommand",
    "Константы": "Constant", "Constants": "Constant",
    "РегистрыСведений": "InformationRegister",
    "InformationRegisters": "InformationRegister",
    "ПараметрыСеанса": "SessionParameter", "SessionParameters": "SessionParameter",
    "БиблиотекаКартинок": "CommonPicture", "PictureLib": "CommonPicture",
    "РегистрыНакопления": "AccumulationRegister",
    "AccumulationRegisters": "AccumulationRegister",
    "Обработки": "DataProcessor", "DataProcessors": "DataProcessor",
    "Отчеты": "Report", "Reports": "Report",
    "ПланыВидовХарактеристик": "ChartOfCharacteristicTypes",
    "ChartsOfCharacteristicTypes": "ChartOfCharacteristicTypes",
    "Последовательности": "Sequence", "Sequences": "Sequence",
    # directMdCollections (PS 3405-3421): the exchange-plan aliases are needed for
    # a self/foreign reference from an ExchangePlan module; the register and
    # journal aliases are the supported providers of Document movements.
    "ПланыОбмена": "ExchangePlan", "ExchangePlans": "ExchangePlan",
    "РегистрыБухгалтерии": "AccountingRegister",
    "AccountingRegisters": "AccountingRegister",
    "РегистрыРасчета": "CalculationRegister",
    "РегистрыРасчёта": "CalculationRegister",
    "CalculationRegisters": "CalculationRegister",
    "ЖурналыДокументов": "DocumentJournal",
    "DocumentJournals": "DocumentJournal",
    "ПланыСчетов": "ChartOfAccounts", "ChartsOfAccounts": "ChartOfAccounts",
    "ПланыВидовРасчета": "ChartOfCalculationTypes",
    "ПланыВидовРасчёта": "ChartOfCalculationTypes",
    "ChartsOfCalculationTypes": "ChartOfCalculationTypes",
    "БизнесПроцессы": "BusinessProcess",
    "BusinessProcesses": "BusinessProcess",
    "Задачи": "Task", "Tasks": "Task",
}


def root_code_key(lines):
    """Directives, literals and their spelling are kept; comments and layout are not."""
    _all, significant = lexical_spans(lines)
    result = []
    for token in significant:
        value = token["Value"]
        if token["Kind"] == "word":
            value = value.lower()
        result.append(value)
    return "\0".join(result)


COLLECTIONS_LOWER = {key.lower(): value for key, value in COLLECTIONS.items()}


FORM_APIS = ("открытьформу", "openform", "получитьформу", "getform")
TEMPLATE_APIS = ("получитьобщиймакет", "getcommontemplate")
OWN_TEMPLATE_APIS = ("получитьмакет", "gettemplatemaker", "gettemplates")
PREDEFINED_APIS = ("предопределенноезначение", "предопределённоезначение",
                   "predefinedvalue")
PREDEFINED_KINDS = {
    "справочник": "Catalog", "catalog": "Catalog",
    "планвидовхарактеристик": "ChartOfCharacteristicTypes",
    "chartofcharacteristictypes": "ChartOfCharacteristicTypes",
    "плансчетов": "ChartOfAccounts", "chartofaccounts": "ChartOfAccounts",
    "планвидоврасчета": "ChartOfCalculationTypes",
    "планвидоврасчёта": "ChartOfCalculationTypes",
    "chartofcalculationtypes": "ChartOfCalculationTypes",
}


def _string_call(words, index):
    """The literal of a single-argument call `api("literal")`/`api("literal", ...)`."""
    if index + 3 >= len(words):
        return None
    if words[index + 1]["Value"] != "(":
        return None
    literal = words[index + 2]
    if literal["Kind"] != "string" or not literal["Value"].startswith('"'):
        return None
    if words[index + 3]["Value"] not in (")", ","):
        return None
    return literal


def _resolve_string_ref(api, inner, maps, self_id, self_name):
    """Port of the string branches of Get-CatalogChildBsl. Returns (text, issue)."""
    body = inner.replace('""', '"')
    if api in FORM_APIS:
        match = re.match(r"(?i)^(CommonForm|ОбщаяФорма)\.(\w+)$", body)
        if match:
            target = (maps.get("common_forms") or {}).get(match.group(2).lower())
            if target in (None, "MISSING", "AMBIG"):
                return None, "common form %s is missing or ambiguous" % match.group(2)
            return "%s.%s" % (match.group(1), target), None
        match = re.match(
            r"(?i)^(Report|Отчет|Отчёт|DataProcessor|Обработка|Document|Документ|"
            r"ChartOfCharacteristicTypes|ПланВидовХарактеристик|ChartOfAccounts|"
            r"ПланСчетов|ChartOfCalculationTypes|ПланВидовРасчета|ПланВидовРасчёта|"
            r"AccountingRegister|РегистрБухгалтерии|CalculationRegister|"
            r"РегистрРасчета|РегистрРасчёта|ExchangePlan|ПланОбмена|"
            r"BusinessProcess|БизнесПроцесс|Task|Задача)\.(\w+)\.(Form|Форма)\.(\w+)$",
            body)
        if match:
            root_kind = _form_kind(match.group(1))
            key = (root_kind, match.group(2).lower(), match.group(4).lower())
            target = (maps.get("forms") or {}).get(key)
            if target in (None, "MISSING", "AMBIG"):
                return None, "form %s is missing or ambiguous" % body
            return "%s.%s.%s.%s" % (match.group(1), match.group(2),
                                    match.group(3), target), None
        match = re.match(r"(?i)^(?:Catalog|Справочник)\.(\w+)\.(Form|Форма)\.(\w+)$",
                         body)
        if match:
            key = ("Catalog", match.group(1).lower(), match.group(3).lower())
            target = (maps.get("forms") or {}).get(key)
            if target in (None, "MISSING", "AMBIG"):
                return None, "form %s is missing or ambiguous" % body
            return "Справочник.%s.%s.%s" % (match.group(1), match.group(2), target), None
        return None, None
    if api in TEMPLATE_APIS:
        match = re.match(r"(?i)^(\w+)$", body)
        if match:
            target = (maps.get("common_templates") or {}).get(match.group(1).lower())
            if target in (None, "MISSING", "AMBIG"):
                return None, "common template %s is missing or ambiguous" % body
            return target, None
        return None, None
    if api in OWN_TEMPLATE_APIS:
        match = re.match(r"(?i)^(\w+)$", body)
        if match and maps.get("self_owner"):
            owner = maps["self_owner"]
            key = (owner[0], owner[1], match.group(1).lower())
            target = (maps.get("templates") or {}).get(key)
            if target in (None, "MISSING", "AMBIG"):
                return None, "template %s is missing or ambiguous" % body
            return target, None
        return None, None
    if api in PREDEFINED_APIS:
        match = re.match(r"^(\w+)\.(\w+)\.(\w+)$", body)
        if match:
            kind = PREDEFINED_KINDS.get(match.group(1).lower())
            if kind is None:
                return None, None
            target = (maps.get("predefined") or {}).get(
                (kind, match.group(2).lower(), match.group(3).lower()))
            if target in (None, "MISSING", "AMBIG"):
                return None, "predefined %s.%s.%s is missing or ambiguous" % (
                    kind, match.group(2), match.group(3))
            owner = (maps.get("objects") or {}).get((kind, match.group(2).lower()),
                                                    match.group(2))
            if owner in ("MISSING", "AMBIG"):
                return None, "predefined owner %s.%s is missing or ambiguous" % (
                    kind, match.group(2))
            return "%s.%s.%s" % (match.group(1), owner, target), None
        return None, None
    return None, None


def _form_kind(word):
    lowered = word.lower()
    if lowered in ("report", "отчет", "отчёт"):
        return "Report"
    if lowered in ("document", "документ"):
        return "Document"
    if lowered in ("dataprocessor", "обработка"):
        return "DataProcessor"
    if lowered in ("chartofcharacteristictypes", "планвидовхарактеристик"):
        return "ChartOfCharacteristicTypes"
    if lowered in ("chartofaccounts", "плансчетов"):
        return "ChartOfAccounts"
    if lowered in ("chartofcalculationtypes", "планвидоврасчета", "планвидоврасчёта"):
        return "ChartOfCalculationTypes"
    if lowered in ("accountingregister", "регистрбухгалтерии"):
        return "AccountingRegister"
    if lowered in ("calculationregister", "регистррасчета", "регистррасчёта"):
        return "CalculationRegister"
    if lowered in ("exchangeplan", "планобмена"):
        return "ExchangePlan"
    if lowered in ("businessprocess", "бизнеспроцесс"):
        return "BusinessProcess"
    return "Task"


def root_projection(lines, prefix, self_id, self_name, bindings, object_targets=None,
                   functional_options=None, enum_values=None, global_methods=None,
                   references=None, data_aliases=None, common_module_ref=None,
                   rename_declarations=True, rename_global_calls=True,
                   global_call_ref=None, enum_value_ref=None,
                   shadow_locals=False, child_aliases=None,
                   child_alias_resolve=None, movements_ref=None):
    """Port of Get-RootBslProjection for own object modules. Unresolved or ambiguous
    metadata references return {"Issue": ...} instead of silently keeping a name that
    could compare equal to the wrong target.

    ``child_aliases``/``child_alias_resolve`` carry the borrowed-child form alias
    branch (PS 3497-3513): the member after an owner-object alias is renamed
    through ``Resolve-FormOwnerDataPath``; the alias token itself is kept.
    """
    object_targets = object_targets or {}
    functional_options = functional_options or {}
    enum_values = enum_values or {}
    global_methods = global_methods or {}
    references = references or {}
    data_aliases = data_aliases or {}
    all_tokens, significant = lexical_spans(lines)
    edits = {}
    issue = None
    declared = {name.lower() for name in proc_names(lines)}
    shadow_global = set()
    shadow_methods = []
    line_starts = []
    if shadow_locals:
        import bisect
        import _cfe_transfer_bsl as bsl_shadow
        offset = 0
        for item in lines or ():
            line_starts.append(offset)
            offset += len(item) + 1
        for var in bsl_shadow.module_layout(lines or []).get("Vars") or ():
            shadow_global.update(str(name).lower()
                                 for name in var.get("Names") or ())
        for decl in bsl_shadow.proc_decls(lines or []):
            method = bsl_shadow.get_method_safe(lines or [], decl["Name"])
            if method is None:
                continue
            names = {str(name).lower()
                     for name in method.get("ParamNames") or ()}
            names |= bsl_shadow.local_names(
                bsl_shadow.code_only(method.get("BodyLines") or [],
                                     keep_strings=False),
                method.get("ParamNames") or ())
            shadow_methods.append((method["DeclIdx"], method["BodyEndIdx"],
                                   names))
    words = significant
    for index, token in enumerate(words):
        if token["Kind"] != "word":
            continue
        if shadow_locals:
            key = token["Value"].lower()
            if key in shadow_global:
                continue
            line = bisect.bisect_right(line_starts, token["Start"]) - 1
            if any(start <= line <= end and key in names
                   for start, end, names in shadow_methods):
                continue
        if index > 0 and words[index - 1]["Value"] == ".":
            continue
        # Functional option call: the handler name is a string literal.
        if (token["Value"].lower() in ("получитьфункциональнуюопцию",
                                       "getfunctionaloption")
                and index + 3 < len(words) and words[index + 1]["Value"] == "("
                and words[index + 2]["Kind"] == "string"
                and words[index + 2]["Value"].startswith('"')
                and words[index + 3]["Value"] in (")", ",")):
            literal = words[index + 2]
            option = literal["Value"][1:-1].replace('""', '"')
            target = functional_options.get(option.lower())
            if target in ("MISSING", "AMBIG"):
                issue = issue or "ambiguous or missing functional option %s" % option
            elif target:
                edits[literal["Start"]] = '"%s"' % target
        # String API calls: CommonForm/CommonTemplate/PredefinedValue/OpenForm/GetTemplate.
        if token["Kind"] == "word":
            literal = _string_call(words, index)
            if literal is not None and (index == 0 or words[index - 1]["Value"] != "."):
                text, ref_issue = _resolve_string_ref(
                    token["Value"].lower(), literal["Value"][1:-1], references,
                    self_id, self_name)
                if ref_issue:
                    issue = issue or ref_issue
                elif text is not None:
                    edits[literal["Start"]] = '"%s"' % text.replace('"', '""')
        # Borrowed-child form alias: Alias.Member -> Alias.TargetMember (PS 3497).
        if child_aliases and token["Value"].lower() in child_aliases:
            if (index + 2 < len(words) and words[index + 1]["Value"] == "."
                    and words[index + 2]["Kind"] == "word"
                    and child_alias_resolve is not None):
                resolved = child_alias_resolve(
                    token["Value"], words[index + 2]["Value"])
                if resolved.get("Status"):
                    issue = issue or "%s: %s" % (
                        resolved["Status"], resolved.get("Reason") or "")
                elif resolved.get("Value"):
                    parts = resolved["Value"].split(".")
                    if len(parts) > 1:
                        edits[words[index + 2]["Start"]] = parts[1]
            continue
        # A data alias of an object added by the extension (catalog child attribute).
        if token["Value"].lower() in data_aliases:
            edits[token["Start"]] = data_aliases[token["Value"].lower()]
            continue
        # Document movement collection: Движения.<Register> / RegisterRecords.<Register>.
        # PS 3489-3493 resolves the register kind through rootRegistrars; an
        # ambiguous register is MANUAL, a single kind renames the register token.
        if (movements_ref is not None
                and token["Value"].lower() in ("движения", "registerrecords")
                and index + 2 < len(words)
                and words[index + 1]["Value"] == "."
                and words[index + 2]["Kind"] == "word"):
            resolved = movements_ref(words[index + 2]["Value"])
            if resolved.get("Status"):
                issue = issue or resolved.get("Reason") or "unsupported movement"
            elif resolved.get("Target"):
                edits[words[index + 2]["Start"]] = resolved["Target"]
            continue
        # Collection.Name -> collection type with the target name.
        kind = COLLECTIONS_LOWER.get(token["Value"].lower())
        if (index + 2 < len(words) and words[index + 1]["Value"] == "."
                and kind):
            ref = words[index + 2]
            target = object_targets.get((kind, ref["Value"].lower()))
            self_kind = self_id.split(".", 1)[0]
            if (target in (None, "MISSING", "AMBIG")
                    and kind == self_kind
                    and remove_prefix(ref["Value"], prefix).lower()
                    == self_name.lower()):
                # The object under transfer refers to itself (rootOwn/provisional).
                target = self_name
            if target == "WAITING":
                issue = issue or "waiting for %s.%s" % (kind, ref["Value"])
            elif target in (None, "MISSING", "AMBIG"):
                issue = issue or "%s.%s is missing or ambiguous in the configuration" % (
                    token["Value"], ref["Value"])
            else:
                edits[ref["Start"]] = target
            if (kind == "Enum" and index + 4 < len(words)
                    and words[index + 3]["Value"] == "."):
                value = words[index + 4]
                value_target = None
                if enum_value_ref is not None:
                    value_target = enum_value_ref(ref["Value"],
                                                  value["Value"])
                if value_target is None:
                    value_target = enum_values.get(
                        (ref["Value"].lower(), value["Value"].lower()))
                if value_target in (None, "MISSING", "AMBIG"):
                    issue = issue or "enum value %s.%s is missing or ambiguous" % (
                        ref["Value"], value["Value"])
                else:
                    edits[value["Start"]] = value_target
            continue
        # Direct CommonModule reference: only a known extension module is handled
        # (PS rootSourceIds); the caller supplies its plan state and method names.
        if (common_module_ref is not None and index + 2 < len(words)
                and words[index + 1]["Value"] == "."
                and words[index + 2]["Kind"] == "word"):
            ref = words[index + 2]
            if ("%s.%s" % ("CommonModule", token["Value"])).casefold() \
                    == self_id.casefold():
                edits[token["Start"]] = self_name
                continue
            info = common_module_ref(token["Value"])
            if info is not None:
                status = info.get("Status") or ""
                target = info.get("Target") or ""
                if status or not target:
                    issue = issue or info.get("Reason") or (
                        "%s: the module is not in the configuration"
                        % token["Value"])
                else:
                    edits[token["Start"]] = target
                    mode = info.get("Mode")
                    if (mode in ("binding", "cfg") and index + 3 < len(words)
                            and words[index + 3]["Value"] == "("):
                        if mode == "binding":
                            # PS 3519-3522: an exact (case-insensitive) method
                            # existence check, never a prefix match, never a rename.
                            names = info.get("MethodNames") or []
                            if not any(str(value).casefold()
                                       == ref["Value"].casefold()
                                       for value in names):
                                issue = issue or "waiting for %s.%s" % (
                                    token["Value"], ref["Value"])
                        else:
                            hits = find_names_in(info.get("MethodNames") or [],
                                                 ref["Value"], prefix)
                            if not hits:
                                issue = issue or "waiting for %s.%s" % (
                                    token["Value"], ref["Value"])
                            elif (len(hits) > 1
                                  and hits[0].lower() != ref["Value"].lower()):
                                issue = issue or "ambiguous method %s.%s: %s" % (
                                    token["Value"], ref["Value"], ", ".join(hits))
                            else:
                                edits[ref["Start"]] = hits[0]
                continue
        # Own object name.
        if token["Value"].lower() == self_name.lower():
            edits[token["Start"]] = self_name
            continue
        # Declaration of an own method.
        if prefix and index > 0 and words[index - 1]["Value"].lower() in (
                "процедура", "функция", "procedure", "function"):
            if rename_declarations:
                edits[token["Start"]] = remove_prefix(token["Value"], prefix)
            continue
        # A global method of another own module.
        if prefix and index + 1 < len(words) and words[index + 1]["Value"] == "(":
            if (not rename_global_calls
                    and token["Value"].lower() in declared):
                # A locally declared method wins over any same-named global one;
                # PS excludes declared methods from the global branch entirely.
                continue
            if not rename_global_calls and global_call_ref is not None:
                # The caller owns the dependency gate (rootMethodBlocks): it says
                # whether this bare call names a provider at all, and decides the
                # dependency after every plan is built.
                if global_call_ref(token["Value"]) is not None:
                    continue
            target = global_methods.get(token["Value"].lower())
            if target in ("MISSING", "AMBIG"):
                issue = issue or "global method %s is missing or ambiguous" % token["Value"]
            elif target:
                if token["Value"].lower() in declared:
                    if rename_global_calls:
                        edits[token["Start"]] = remove_prefix(token["Value"],
                                                             prefix)
                elif rename_global_calls:
                    edits[token["Start"]] = target
                else:
                    # PS gates a foreign global call on method-level plan items
                    # (rootMethodBlocks); that comparison is not ported.
                    issue = issue or (
                        "global method %s: dependency check is not ported "
                        "(rootMethodBlocks)" % token["Value"])
            elif token["Value"].lower() in declared:
                if rename_global_calls:
                    edits[token["Start"]] = remove_prefix(token["Value"], prefix)
            elif rename_global_calls \
                    and token["Value"].lower().startswith(prefix.lower()):
                issue = issue or "global method %s is not declared in the extension" % (
                    token["Value"])
    if issue:
        return {"Lines": list(lines), "Issue": issue}
    if not edits:
        return {"Lines": list(lines), "Issue": None}
    return {"Lines": "".join(edits.get(token["Start"], token["Value"])
                            for token in all_tokens).split("\n"), "Issue": None}


def projection_equal(ext_path, cfg_path, prefix, type_name, name, target,
                     object_targets=None, functional_options=None,
                     enum_values=None, global_methods=None, references=None,
                     data_aliases=None):
    try:
        with open(ext_path, "r", encoding="utf-8-sig") as handle:
            left = handle.read().splitlines()
        with open(cfg_path, "r", encoding="utf-8-sig") as handle:
            right = handle.read().splitlines()
    except (OSError, UnicodeDecodeError):
        return False
    bindings = {}
    for source, mapped in ((name, target), (remove_prefix(name, prefix), target)):
        if source:
            bindings[source.lower()] = target
            bindings[("расш_" + source).lower()] = target
    projected = root_projection(left, prefix, "%s.%s" % (type_name, name), target,
                                bindings, object_targets, functional_options,
                                enum_values, global_methods, references,
                                data_aliases)
    if projected["Issue"]:
        return projected["Issue"]
    return root_code_key(projected["Lines"]) == root_code_key(right)


def root_object_items(ext_dir, cfg_dir, type_name, name, target, prefix="",
                      object_targets=None, functional_options=None,
                      enum_values=None, global_methods=None, references=None,
                      data_aliases=None):
    """Own object payload: descriptor + source files, mapped to the target name."""
    paths = object_paths(type_name, name)
    if paths is None:
        return []
    issues = source_issues(ext_dir, type_name, name)
    if issues:
        return [{"Status": "MANUAL", "Text": "own object %s — %s" % (target, reason),
                 "Loc": "", "Section": paths["Descriptor"], "Sub": [], "Plan": None,
                 "Marked": False} for reason in issues]
    items = []
    ext_descriptor = os.path.join(ext_dir, paths["Descriptor"])
    cfg_descriptor = os.path.join(cfg_dir, paths["Dir"], target + ".xml")
    if not os.path.isfile(cfg_descriptor):
        return [{"Status": "NOT_TRANSFERRED", "Text": "own object %s" % target,
                 "Loc": "", "Section": paths["Descriptor"], "Sub": [], "Plan": None,
                 "Marked": False}]
    if not xml_equal(ext_descriptor, cfg_descriptor, prefix, target):
        items.append({"Status": "DIVERGED",
                      "Text": "own object %s (descriptor differs)" % target,
                      "Loc": "", "Section": paths["Descriptor"], "Sub": [],
                      "Plan": None, "Marked": False})
    else:
        items.append({"Status": "TRANSFERRED", "Text": "own object %s" % target,
                      "Loc": "", "Section": paths["Descriptor"], "Sub": [],
                      "Plan": None, "Marked": False})
    for rel in object_files(ext_dir, type_name, name):
        issue_note = None
        mapped = target_rel(rel, type_name, name, target, prefix)
        cfg_file = os.path.join(cfg_dir, mapped)
        side_issues = cfg_issues(cfg_dir, cfg_file)
        if side_issues:
            items.append({"Status": "MANUAL", "Text": "own file %s — %s"
                          % (rel, "; ".join(side_issues)), "Loc": "",
                          "Section": rel, "Sub": [], "Plan": None,
                          "Marked": False})
            continue
        if rel.lower().endswith(".bsl"):
            ext_state, _ext_lines, ext_error = read_bsl_module(
                os.path.join(ext_dir, rel))
            if ext_state == "unreadable":
                items.append({"Status": "MANUAL",
                              "Text": "own file %s — source module cannot be read: %s"
                                      % (rel, ext_error), "Loc": "", "Section": rel,
                              "Sub": [], "Plan": None, "Marked": False})
                continue
            if os.path.isfile(cfg_file):
                cfg_state, _cfg_lines, cfg_error = read_bsl_module(cfg_file)
                if cfg_state == "unreadable":
                    items.append({"Status": "MANUAL",
                                  "Text": "own file %s — configuration module "
                                          "cannot be read: %s"
                                          % (rel, cfg_error), "Loc": "",
                                  "Section": rel, "Sub": [], "Plan": None,
                                  "Marked": False})
                    continue
        if not os.path.isfile(cfg_file):
            status = "NOT_TRANSFERRED"
        elif rel.lower().endswith(".bsl"):
            local_refs = dict(references or {})
            local_refs["self_owner"] = (type_name, name.lower())
            projected = projection_equal(
                os.path.join(ext_dir, rel), cfg_file, prefix, type_name, name, target,
                object_targets, functional_options, enum_values, global_methods,
                local_refs, data_aliases)
            if isinstance(projected, str):
                status = "MANUAL"
                issue_note = projected
            else:
                status = "TRANSFERRED" if projected else "DIVERGED"
        elif rel.lower().endswith(".xml"):
            status = "TRANSFERRED" if xml_equal(
                os.path.join(ext_dir, rel), cfg_file, prefix, None) else "DIVERGED"
        else:
            status = ("TRANSFERRED" if file_equal(os.path.join(ext_dir, rel), cfg_file)
                      else "DIVERGED")
        suffix = rel[len(paths["ObjectDir"]) + 1:] if rel.startswith(
            paths["ObjectDir"] + "/") else rel
        text = "own file %s" % suffix
        if issue_note:
            text += " — " + issue_note
        items.append({"Status": status, "Text": text,
                      "Loc": "", "Section": rel, "Sub": [], "Plan": None,
                      "Marked": False})
    return items


def catalog_file_set(ext_dir, cfg_dir, name, target):
    return root_object_items(ext_dir, cfg_dir, "Catalog", name, target)


def catalog_child_items(ext_dir, cfg_dir, name, target):
    return [item for item in catalog_file_set(ext_dir, cfg_dir, name, target)
            if item["Status"] != "TRANSFERRED"]
