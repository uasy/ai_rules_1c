#!/usr/bin/env python3
# cfe-patch-method v2.17 — Source-aware method interceptor for 1C extension (CFE)
# Python port of cfe-patch-method.ps1 v2.17: bilingual BSL, CommonForm modules,
# generation and the -Check / -Actualize resync of controlled methods, including
# the control-key/parameter-count drift rules, in-place absorption and the
# <xr:PropertyState> flag of a created module file.
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.

import argparse
import os
import re
import sys
import tempfile
from lxml import etree

# ============================================================================
# Helpers
# ============================================================================

TYPE_DIR_MAP = {
    "Catalog": "Catalogs", "Document": "Documents", "Enum": "Enums",
    "CommonModule": "CommonModules", "Report": "Reports", "DataProcessor": "DataProcessors",
    "ExchangePlan": "ExchangePlans", "ChartOfAccounts": "ChartsOfAccounts",
    "ChartOfCharacteristicTypes": "ChartsOfCharacteristicTypes",
    "ChartOfCalculationTypes": "ChartsOfCalculationTypes",
    "BusinessProcess": "BusinessProcesses", "Task": "Tasks",
    "InformationRegister": "InformationRegisters", "AccumulationRegister": "AccumulationRegisters",
    "AccountingRegister": "AccountingRegisters", "CalculationRegister": "CalculationRegisters",
    "Catalogs": "Catalogs", "Documents": "Documents", "Enums": "Enums",
    "CommonModules": "CommonModules", "Reports": "Reports", "DataProcessors": "DataProcessors",
    "ExchangePlans": "ExchangePlans", "ChartsOfAccounts": "ChartsOfAccounts",
    "ChartsOfCharacteristicTypes": "ChartsOfCharacteristicTypes",
    "ChartsOfCalculationTypes": "ChartsOfCalculationTypes",
    "BusinessProcesses": "BusinessProcesses", "Tasks": "Tasks",
    "InformationRegisters": "InformationRegisters",
    "AccumulationRegisters": "AccumulationRegisters",
    "AccountingRegisters": "AccountingRegisters",
    "CalculationRegisters": "CalculationRegisters",
    "CommonForm": "CommonForms", "CommonForms": "CommonForms",
}

DIR_TO_TYPE = {
    "Catalogs": "Catalog", "Documents": "Document", "Enums": "Enum",
    "CommonModules": "CommonModule", "Reports": "Report", "DataProcessors": "DataProcessor",
    "ExchangePlans": "ExchangePlan", "ChartsOfAccounts": "ChartOfAccounts",
    "ChartsOfCharacteristicTypes": "ChartOfCharacteristicTypes",
    "ChartsOfCalculationTypes": "ChartOfCalculationTypes",
    "BusinessProcesses": "BusinessProcess", "Tasks": "Task",
    "InformationRegisters": "InformationRegister",
    "AccumulationRegisters": "AccumulationRegister",
    "AccountingRegisters": "AccountingRegister",
    "CalculationRegisters": "CalculationRegister",
    "CommonForms": "CommonForm",
}

# InterceptorType -> Russian decorator keyword (the normalized value the logic compares against)
DECORATOR_MAP = {
    "Before": "Перед", "After": "После", "Instead": "Вместо",
    "ModificationAndControl": "ИзменениеИКонтроль",
}

# InterceptorType -> keyword table key (emission goes through the table)
DECORATOR_KEY = {
    "Before": "Before", "After": "After", "Instead": "Around",
    "ModificationAndControl": "Control",
}

# Built-in language keywords in both spellings (platform string tables). A module
# written in English is ordinary source: read both, emit the spelling we read.
BSL_KEYWORDS = {
    "ru": {
        "Async": "Асинх", "Proc": "Процедура", "EndProc": "КонецПроцедуры",
        "Func": "Функция", "EndFunc": "КонецФункции", "Val": "Знач",
        "Region": "Область", "EndRegion": "КонецОбласти",
        "If": "Если", "Then": "Тогда", "ElsIf": "ИначеЕсли", "Else": "Иначе",
        "EndIf": "КонецЕсли",
        "And": "И", "Or": "Или", "Not": "НЕ",
        "Insert": "Вставка", "EndInsert": "КонецВставки",
        "Delete": "Удаление", "EndDelete": "КонецУдаления",
        "Before": "Перед", "After": "После", "Around": "Вместо",
        "Control": "ИзменениеИКонтроль", "Proceed": "ПродолжитьВызов",
        "Return": "Возврат", "ResultVar": "Результат",
        "Directives": ["НаКлиенте", "НаСервере", "НаСервереБезКонтекста",
                       "НаКлиентеНаСервереБезКонтекста", "НаКлиентеНаСервере"],
    },
    "en": {
        "Async": "Async", "Proc": "Procedure", "EndProc": "EndProcedure",
        "Func": "Function", "EndFunc": "EndFunction", "Val": "Val",
        "Region": "Region", "EndRegion": "EndRegion",
        "If": "If", "Then": "Then", "ElsIf": "ElsIf", "Else": "Else",
        "EndIf": "EndIf",
        "And": "And", "Or": "Or", "Not": "Not",
        "Insert": "Insert", "EndInsert": "EndInsert",
        "Delete": "Delete", "EndDelete": "EndDelete",
        "Before": "Before", "After": "After", "Around": "Around",
        "Control": "ChangeAndValidate", "Proceed": "ProceedWithCall",
        "Return": "Return", "ResultVar": "Result",
        "Directives": ["AtClient", "AtServer", "AtServerNoContext",
                       "AtClientAtServerNoContext", "AtClientAtServer"],
    },
}

BSL_LANG_KEYS = ("Async", "Proc", "EndProc", "Func", "EndFunc", "Region", "If",
                 "Insert", "Delete", "Before", "After", "Around", "Control")


def die(msg):
    print(msg, file=sys.stderr)
    sys.exit(1)


def kw_alt(key):
    """Regex alternation for a keyword in both spellings."""
    return "(?:" + BSL_KEYWORDS["ru"][key] + "|" + BSL_KEYWORDS["en"][key] + ")"


def get_bsl_lang(word):
    """Spelling language of a recognized keyword; anything not English is 'ru'."""
    w = (word or "").strip().lower()
    for key in BSL_LANG_KEYS:
        if BSL_KEYWORDS["en"][key].lower() == w:
            return "en"
    return "ru"


def marker_kind(line):
    """Insert/Delete/EndInsert/EndDelete at the start of a line, else None."""
    for key in ("EndInsert", "EndDelete", "Insert", "Delete"):
        if re.match(r"^\s*#" + kw_alt(key) + r"\b", line, re.IGNORECASE):
            return key
    return None


def get_interceptors(lines):
    """Interceptors in a module: normalized Russian Type, Raw spelling, method, line."""
    keys = ("Before", "After", "Control", "Around")
    alternatives = []
    norm = {}
    for key in keys:
        ru = BSL_KEYWORDS["ru"][key]
        en = BSL_KEYWORDS["en"][key]
        alternatives.extend([ru, en])
        norm[ru.lower()] = ru
        norm[en.lower()] = ru
    pattern = re.compile(r'^&(' + "|".join(alternatives) + r')\("([^"]+)"\)',
                         re.IGNORECASE)
    out = []
    for i, line in enumerate(lines):
        m = pattern.match(line.strip())
        if m:
            raw = m.group(1)
            out.append({"Type": norm[raw.lower()], "Raw": raw,
                        "Method": m.group(2), "Line": i})
    return out


def get_module_rel_path(module_path):
    """Relative .bsl path segments from a logical ModulePath."""
    parts = module_path.split(".")
    if len(parts) < 2:
        die(f"Invalid ModulePath format: {module_path}. Expected: Type.Name.Module, "
            f"Type.Name.Form.FormName, CommonModule.Name or CommonForm.Name")
    obj_type, obj_name = parts[0], parts[1]
    if obj_type not in TYPE_DIR_MAP:
        die(f"Unknown object type: {obj_type}")
    dir_name = TYPE_DIR_MAP[obj_type]

    if obj_type == "CommonModule":
        return [dir_name, obj_name, "Ext", "Module.bsl"]
    if dir_name == "CommonForms":
        # A common form is the form itself: the module sits directly on it.
        return [dir_name, obj_name, "Ext", "Form", "Module.bsl"]
    if len(parts) >= 4 and parts[2] == "Form":
        return [dir_name, obj_name, "Forms", parts[3], "Ext", "Form", "Module.bsl"]
    if len(parts) >= 3:
        module_name = parts[2]
        return [dir_name, obj_name, "Ext", f"{module_name}.bsl"]
    die(f"Invalid ModulePath format: {module_path}")


def get_rel_parts_from_file_path(path):
    """Relative module path segments from a filesystem path, anchored on a known
    type directory (case-sensitive: 1C dirs are PascalCase)."""
    segs = [s for s in path.replace("\\", "/").split("/") if s]
    anchors = set(TYPE_DIR_MAP.values())
    for i, seg in enumerate(segs):
        if seg in anchors:
            return segs[i:]
    return None


def split_top_level(text, sep=","):
    """Split at a top-level separator, respecting parens and string literals."""
    result, depth, in_str, buf = [], 0, False, []
    for ch in text:
        if in_str:
            buf.append(ch)
            if ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
            buf.append(ch)
            continue
        if ch == "(":
            depth += 1
            buf.append(ch)
            continue
        if ch == ")":
            depth -= 1
            buf.append(ch)
            continue
        if ch == sep and depth == 0:
            result.append("".join(buf))
            buf = []
            continue
        buf.append(ch)
    result.append("".join(buf))
    return result


def is_context_directive(trimmed):
    alt = "|".join(BSL_KEYWORDS["ru"]["Directives"] + BSL_KEYWORDS["en"]["Directives"])
    return bool(re.match(r"^&(" + alt + r")\s*$", trimmed, re.IGNORECASE))


def read_signature(lines, start_idx):
    """Read a method signature from its declaration line.
    Returns (params_text, end_line_idx) or None."""
    depth, in_str, open_found = 0, False, False
    params = []
    for li in range(start_idx, len(lines)):
        line = lines[li]
        for ch in line:
            if in_str:
                if open_found:
                    params.append(ch)
                if ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
                if open_found:
                    params.append(ch)
                continue
            if ch == "(":
                depth += 1
                if not open_found:
                    open_found = True
                else:
                    params.append(ch)
                continue
            if ch == ")":
                depth -= 1
                if depth == 0:
                    return "".join(params), li
                params.append(ch)
                continue
            if open_found:
                params.append(ch)
        if open_found and depth >= 1:
            params.append("\r\n")
    return None


def get_effective_condition(frame, lang):
    """Effective condition of the current branch of an #Если frame."""
    kw = BSL_KEYWORDS[lang]
    conds = frame["Conds"]
    if frame["InElse"]:
        return f" {kw['And']} ".join(f"{kw['Not']} ({c})" for c in conds)
    if len(conds) == 1:
        return conds[0]
    parts = [f"{kw['Not']} ({c})" for c in conds[:-1]]
    last = conds[-1]
    parts.append(f"({last})" if re.search(r"\b(?:Или|Or)\b", last) else last)
    return f" {kw['And']} ".join(parts)


def get_enclosing_chain(lines, target_idx, lang):
    """Enclosing wrapper chain (regions + preprocessor) at a target line, outer->inner."""
    re_region = re.compile(r"^#" + kw_alt("Region") + r"\s+(\S+)", re.IGNORECASE)
    re_end_region = re.compile(r"^#" + kw_alt("EndRegion"), re.IGNORECASE)
    re_if = re.compile(r"^#\s*" + kw_alt("If") + r"(?!\w)\s*(.+?)\s*(?<!\w)"
                       + kw_alt("Then") + r"(?=\s|//|$)", re.IGNORECASE)
    re_elsif = re.compile(r"^#\s*" + kw_alt("ElsIf") + r"(?!\w)\s*(.+?)\s*(?<!\w)"
                          + kw_alt("Then") + r"(?=\s|//|$)", re.IGNORECASE)
    re_else = re.compile(r"^#\s*" + kw_alt("Else") + r"(?=\s|//|$)", re.IGNORECASE)
    re_endif = re.compile(r"^#\s*" + kw_alt("EndIf") + r"(?=\s|//|$)", re.IGNORECASE)
    stack = []
    for i in range(target_idx):
        t = lines[i].strip()
        m = re_region.match(t)
        if m:
            stack.append({"Kind": "region", "Name": m.group(1)})
            continue
        if re_end_region.match(t):
            for k in range(len(stack) - 1, -1, -1):
                if stack[k]["Kind"] == "region":
                    del stack[k]
                    break
            continue
        m = re_if.match(t)
        if m:
            stack.append({"Kind": "if", "Conds": [m.group(1).strip()], "InElse": False})
            continue
        m = re_elsif.match(t)
        if m:
            for k in range(len(stack) - 1, -1, -1):
                if stack[k]["Kind"] == "if":
                    stack[k]["Conds"].append(m.group(1).strip())
                    stack[k]["InElse"] = False
                    break
            continue
        if re_else.match(t):
            for k in range(len(stack) - 1, -1, -1):
                if stack[k]["Kind"] == "if":
                    stack[k]["InElse"] = True
                    break
            continue
        if re_endif.match(t):
            for k in range(len(stack) - 1, -1, -1):
                if stack[k]["Kind"] == "if":
                    del stack[k]
                    break
    chain = []
    for f in stack:
        if f["Kind"] == "region":
            chain.append({"Kind": "region", "Name": f["Name"]})
        else:
            chain.append({"Kind": "if", "Cond": get_effective_condition(f, lang)})
    return chain


def extract_method(lines, method_name):
    """Extract a method from source .bsl lines; None when not found."""
    decl_re = re.compile(r"^\s*(" + kw_alt("Async") + r"\s+)?(" + kw_alt("Proc")
                         + "|" + kw_alt("Func") + r")\s+(" + re.escape(method_name)
                         + r")\s*\(", re.IGNORECASE)
    for i, line in enumerate(lines):
        m = decl_re.match(line)
        if not m:
            continue
        is_async = bool(m.group(1))
        keyword = m.group(2)
        canonical = m.group(3)
        lang = get_bsl_lang(keyword)
        is_function = keyword.lower() in (BSL_KEYWORDS["ru"]["Func"].lower(),
                                          BSL_KEYWORDS["en"]["Func"].lower())

        sig = read_signature(lines, i)
        if not sig:
            die(f"Не удалось разобрать сигнатуру метода '{method_name}'")
        params_text, sig_end = sig

        param_names = []
        if params_text.strip():
            for seg in split_top_level(params_text):
                s = re.sub(r"^" + kw_alt("Val") + r"\s+", "", seg.strip(), flags=re.IGNORECASE)
                mm = re.match(r"^(\w+)", s)
                if mm:
                    param_names.append(mm.group(1))

        end_re = re.compile(r"^\s*" + kw_alt("EndFunc" if is_function else "EndProc")
                            + r"\b", re.IGNORECASE)
        body_start = sig_end + 1
        body_end = -1
        for j in range(body_start, len(lines)):
            if end_re.match(lines[j]):
                body_end = j
                break
        if body_end < 0:
            die(f"Не найден конец метода '{method_name}'")
        body_lines = lines[body_start:body_end]

        context = ""
        if i >= 1 and is_context_directive(lines[i - 1].strip()):
            context = lines[i - 1].strip()

        return {
            "Canonical": canonical, "Lang": lang, "IsFunction": is_function,
            "IsAsync": is_async, "ParamsText": params_text, "ParamNames": param_names,
            "Context": context, "BodyLines": body_lines,
            "Chain": get_enclosing_chain(lines, i, lang),
            "DeclIdx": i, "SigEndIdx": sig_end, "BodyEndIdx": body_end,
        }
    return None


def get_proc_names(lines):
    re_decl = re.compile(r"^\s*(?:" + kw_alt("Async") + r"\s+)?(?:"
                         + kw_alt("Proc") + "|" + kw_alt("Func")
                         + r")\s+([\w]+)\s*\(", re.IGNORECASE)
    return [m.group(1) for line in lines
            for m in [re_decl.match(line)] if m]


# ============================================================================
# Build interceptor block (without enclosing wrappers)
# ============================================================================

def build_interceptor_core(method, interceptor_type, interceptor_name):
    kw = BSL_KEYWORDS[method["Lang"]]
    decorator = kw[DECORATOR_KEY[interceptor_type]]
    async_prefix = f"{kw['Async']} " if method["IsAsync"] else ""
    keyword = kw["Func"] if method["IsFunction"] else kw["Proc"]
    end_keyword = kw["EndFunc"] if method["IsFunction"] else kw["EndProc"]

    lines = []
    if method["Context"]:
        lines.append(method["Context"])
    lines.append(f'&{decorator}("{method["Canonical"]}")')
    lines.append(f'{async_prefix}{keyword} {interceptor_name}({method["ParamsText"]})')

    if interceptor_type == "Before":
        lines.append("\t// TODO: код перед вызовом оригинального метода")
    elif interceptor_type == "After":
        lines.append("\t// TODO: код после вызова оригинального метода")
    elif interceptor_type == "Instead":
        joined = ", ".join(method["ParamNames"])
        if method["IsFunction"]:
            lines.append(f"\t{kw['ResultVar']} = {kw['Proceed']}({joined});")
            lines.append("\t// TODO: доработать поведение")
            lines.append(f"\t{kw['Return']} {kw['ResultVar']};")
        else:
            lines.append(f"\t{kw['Proceed']}({joined});")
            lines.append("\t// TODO: доработать поведение")
    elif interceptor_type == "ModificationAndControl":
        lines.extend(method["BodyLines"])

    lines.append(end_keyword)
    return lines


def build_wrapped_block(chain, core, lang):
    """Wrap the core in region / preprocessor lines, with blank-line air around
    each structural boundary. An empty chain returns the core as is."""
    kw = BSL_KEYWORDS[lang]
    out = []
    for w in chain:
        out.append(f'#{kw["Region"]} {w["Name"]}' if w["Kind"] == "region"
                   else f'#{kw["If"]} {w["Cond"]} {kw["Then"]}')
        out.append("")
    out.extend(core)
    for w in reversed(chain):
        out.append("")
        out.append(f'#{kw["EndRegion"]}' if w["Kind"] == "region"
                   else f'#{kw["EndIf"]}')
    return out


# ============================================================================
# Resync helpers (&ИзменениеИКонтроль)
# ============================================================================

def get_normalized(line):
    return re.sub(r"\s+", " ", line).strip()


def get_control_key(lines):
    """How the platform compares a &ИзменениеИКонтроль copy with the original:
    each line trimmed, blank lines dropped, everything else case-sensitive."""
    return "\n".join(line.strip() for line in lines if line.strip() != "")


def get_param_count(params_text):
    """The platform compares only the parameter COUNT of a controlled copy."""
    if not params_text or not params_text.strip():
        return 0
    return len([seg for seg in split_top_level(params_text) if seg.strip() != ""])


def parse_marked_body(body_lines):
    """Reconstruct the v1 body and the edit ops from a marked body."""
    v1, ops = [], []
    i = 0
    while i < len(body_lines):
        kind = marker_kind(body_lines[i])
        if kind == "Insert":
            open_line = body_lines[i]
            i += 1
            ins = []
            while i < len(body_lines) and marker_kind(body_lines[i]) != "EndInsert":
                ins.append(body_lines[i])
                i += 1
            close = body_lines[i] if i < len(body_lines) else None
            i += 1
            ops.append({"Kind": "insert", "After": len(v1) - 1, "Lines": ins,
                        "Open": open_line, "Close": close})
        elif kind == "Delete":
            open_line = body_lines[i]
            start_idx = len(v1)
            i += 1
            deleted = []
            while i < len(body_lines) and marker_kind(body_lines[i]) != "EndDelete":
                deleted.append(body_lines[i])
                v1.append(body_lines[i])
                i += 1
            close = body_lines[i] if i < len(body_lines) else None
            i += 1
            ops.append({"Kind": "delete", "Start": start_idx, "End": len(v1) - 1,
                        "Lines": deleted, "Open": open_line, "Close": close})
        else:
            v1.append(body_lines[i])
            i += 1
    return {"V1": v1, "Ops": ops}


def find_unique_index(v2norm, key):
    found = -1
    for k, value in enumerate(v2norm):
        if value == key:
            if found >= 0:
                return -1
            found = k
    return found


def find_unique_run(v2norm, keys):
    if not keys:
        return -1
    found = -1
    for k in range(0, len(v2norm) - len(keys) + 1):
        if all(v2norm[k + m] == keys[m] for m in range(len(keys))):
            if found >= 0:
                return -1
            found = k
    return found


def test_significant(norm_line):
    return norm_line != "" and not norm_line.startswith("//")


def get_significant_projection(norm):
    sig, mapping = [], []
    for i, value in enumerate(norm):
        if test_significant(value):
            sig.append(value)
            mapping.append(i)
    return {"Sig": sig, "Map": mapping}


def test_run_at(hay, keys, at):
    if not keys:
        return False
    if at < 0 or at + len(keys) > len(hay):
        return False
    return all(hay[at + m] == keys[m] for m in range(len(keys)))


def test_delete_absorbed(v2norm, before_ctx, after_ctx, mid=()):
    """A deletion is applied when its context lines enclose exactly `mid` (nothing
    for a plain deletion, the inserted code for a replacement), or the missing
    side sits at a body boundary (None = boundary side)."""
    mid = list(mid)
    n = len(mid)
    for i in range(0, len(v2norm) - n + 1):
        if before_ctx is not None:
            if i == 0 or v2norm[i - 1] != before_ctx:
                continue
        elif i != 0:
            break
        if not all(v2norm[i + m] == mid[m] for m in range(n)):
            continue
        e = i + n
        if after_ctx is not None:
            if e < len(v2norm) and v2norm[e] == after_ctx:
                return True
        elif e == len(v2norm):
            return True
    return False


def get_absorbed_in_place(ops, v1norm, v2norm, v2sig, payloads):
    """Edits already carried into the main configuration in place: v2 holds
    'line before + inserted code + line after'. A deletion together with the
    insertions next to it is one replacement; a plain insertion is checked the
    same way. Returns the set of absorbed op indices."""
    hit = set()
    ops = list(ops)
    for d, op in enumerate(ops):
        if op["Kind"] != "delete":
            continue
        b_idx = -1
        for z in range(op["Start"] - 1, -1, -1):
            if test_significant(v1norm[z]):
                b_idx = z
                break
        a_idx = len(v1norm)
        for z in range(op["End"] + 1, len(v1norm)):
            if test_significant(v1norm[z]):
                a_idx = z
                break
        group, mid = [], []
        for i, other in enumerate(ops):
            if other["Kind"] == "insert" and b_idx <= other["After"] < a_idx:
                group.append(i)
                mid.extend(payloads.get(i, []))
        if not mid:
            continue
        b_ctx = v1norm[b_idx] if b_idx >= 0 else None
        a_ctx = v1norm[a_idx] if a_idx < len(v1norm) else None
        if test_delete_absorbed(v2sig, b_ctx, a_ctx, mid):
            hit.add(d)
            hit.update(group)
    for i, op in enumerate(ops):
        if op["Kind"] != "insert" or i in hit:
            continue
        mid = payloads.get(i, [])
        if not mid:
            continue
        b_ctx = None
        for z in range(op["After"], -1, -1):
            if test_significant(v1norm[z]):
                b_ctx = v1norm[z]
                break
        a_ctx = None
        for z in range(op["After"] + 1, len(v1norm)):
            if test_significant(v1norm[z]):
                a_ctx = v1norm[z]
                break
        if test_delete_absorbed(v2sig, b_ctx, a_ctx, mid):
            hit.add(i)
    return hit


def resolve_insertion_point_exact(v2norm, before_lines, after_lines):
    """Index to 'insert after' (-1 = top), or None when ambiguous/conflicting."""
    nb, na = len(before_lines), len(after_lines)

    # Tier A: adjacent pair, widening symmetrically
    if nb >= 1 and na >= 1:
        cands = [k for k in range(len(v2norm) - 1)
                 if v2norm[k] == before_lines[nb - 1] and v2norm[k + 1] == after_lines[0]]
        if len(cands) == 1:
            return cands[0]
        if len(cands) > 1:
            w = 1
            while len(cands) > 1 and (w < nb or w < na):
                w += 1
                filtered = []
                for k in cands:
                    ok = True
                    if w <= nb:
                        if k - (w - 1) < 0 or v2norm[k - (w - 1)] != before_lines[nb - w]:
                            ok = False
                    if ok and w <= na:
                        if k + w >= len(v2norm) or v2norm[k + w] != after_lines[w - 1]:
                            ok = False
                    if ok:
                        filtered.append(k)
                if not filtered:
                    break
                cands = filtered
            if len(cands) == 1:
                return cands[0]
            return None

    # Tier B: one side changed -> single-side uniqueness
    if nb >= 1:
        bk = find_unique_index(v2norm, before_lines[nb - 1])
        if bk >= 0:
            return bk
    if na >= 1:
        ak = find_unique_index(v2norm, after_lines[0])
        if ak >= 0:
            return ak - 1
    return None


def resolve_insertion_point(v2norm, before_lines, after_lines):
    """Exact first (keeps the insert relative to a stable comment); on failure
    retry on significant lines only and map back to a full-v2 index."""
    k = resolve_insertion_point_exact(v2norm, before_lines, after_lines)
    if k is not None:
        return k
    proj = get_significant_projection(v2norm)
    bs = [x for x in before_lines if test_significant(x)]
    as_ = [x for x in after_lines if test_significant(x)]
    ksig = resolve_insertion_point_exact(proj["Sig"], bs, as_)
    if ksig is None:
        return None
    if ksig < 0:
        return -1
    return proj["Map"][ksig]


def get_truncated(s, n=60):
    t = s.strip()
    return t[:n] + "…" if len(t) > n else t


def get_module_path_from_rel(rel_parts):
    dir0, name = rel_parts[0], rel_parts[1]
    typ = DIR_TO_TYPE.get(dir0, dir0)
    if dir0 == "CommonModules":
        return f"CommonModule.{name}"
    if dir0 == "CommonForms":
        return f"CommonForm.{name}"
    if len(rel_parts) >= 7 and rel_parts[2] == "Forms":
        return f"{typ}.{name}.Form.{rel_parts[3]}"
    mod = rel_parts[-1]
    if mod.endswith(".bsl"):
        mod = mod[:-4]
    return f"{typ}.{name}.{mod}"


def get_rel_parts_under(root, full_path):
    rel = os.path.relpath(os.path.abspath(full_path), os.path.abspath(root))
    return [seg for seg in rel.replace("\\", "/").split("/") if seg]


def get_resync_conflict_reason(disputed):
    kinds = {d["Kind"] for d in disputed}
    parts = []
    if "insert" in kinds:
        parts.append("якорь вставки изменён")
    if "delete" in kinds:
        parts.append("удаляемое исчезло")
    return "; ".join(parts)


def write_conflict_folder(folder, method_id, ext_bsl, existing_name, method, v1,
                          marked_body, v2, v1norm, v2norm, disputed, lang):
    kw = BSL_KEYWORDS[lang]
    os.makedirs(folder, exist_ok=True)

    def write_lines(name, lines):
        with open(os.path.join(folder, name), "w", encoding="utf-8-sig",
                  newline="") as fh:
            fh.write("\r\n".join(lines) + "\r\n")

    write_lines("base.bsl", v1)
    write_lines("local.bsl", marked_body)
    write_lines("remote.bsl", v2)
    md = [f"# {method_id}", f"Править: {ext_bsl}",
          f'Метод:   {existing_name} (&{kw["Control"]}("{method["Canonical"]}"))',
          f"Причина: {get_resync_conflict_reason(disputed)}", "",
          "## Не размещено — перенести вручную"]
    cn = 0
    for d in disputed:
        cn += 1
        md.append("")
        if d["Kind"] == "insert":
            md.append(f"### Конфликт №{cn} — вставка")
            md.append("Как блок стоял в вашей версии (local):")
            md.extend(d.get("Before") or [])
            open_line = d.get("Open") or f'#{kw["Insert"]}'
            close_line = d.get("Close") or f'#{kw["EndInsert"]}'
            md.append(open_line)
            md.extend(d["Lines"])
            md.append(close_line)
            md.extend(d.get("After") or [])
            md.append("")
            md.append(f'Якорь (строки вокруг #{kw["Insert"]}) изменился/исчез в новом '
                      f'оригинале — блок не лёг автоматически (см. дифф base→remote ниже).')
            md.append(f"В модуле расширения блок припаркован в конце метода под меткой "
                      f"// [РЕСИНК-КОНФЛИКТ №{cn}] — найди по ней.")
            md.append("Куда переносить: если якорного кода в новом методе больше нет — он, "
                      "вероятно, вынесен/отрефакторен (ищите в диффе новый вызов/процедуру). "
                      "Размести адаптацию по смыслу: например пост-обработкой после нового "
                      "вызова, либо в заимствованной процедуре, куда переехал код. При "
                      "правке файла сохрани кодировку (UTF-8 с BOM).")
        else:
            md.append(f"### Конфликт №{cn} — удаление")
            md.append("Строки для удаления не найдены в новом оригинале (изменились/исчезли):")
            md.extend(f"  - {line.strip()}" for line in d["Lines"])
            md.append(f"В модуле расширения помечено меткой // [РЕСИНК-КОНФЛИКТ №{cn}].")
    md.append("")
    md.append("## Дифф base→remote (что изменилось в оригинале)")
    md.extend(f"- {line}" for line in v1 if get_normalized(line) not in v2norm)
    md.extend(f"+ {line}" for line in v2 if get_normalized(line) not in v1norm)
    md.append("")
    md.append("Рядом: base.bsl / local.bsl / remote.bsl")
    write_lines("conflict.md", md)


def invoke_resync(ext_bsl, ext_lines, dup, method, logical_module, conflict_folder,
                  report_only=False):
    """Resync one &ИзменениеИКонтроль interceptor. Returns a status dict."""
    method_id = f"{logical_module}.{method['Canonical']}"
    dec_line = dup["Line"]
    sig_line_idx = dec_line + 1
    decl_re = re.compile(r"^\s*(" + kw_alt("Async") + r"\s+)?(" + kw_alt("Proc")
                         + "|" + kw_alt("Func") + r")\s+([\w]+)\s*\(", re.IGNORECASE)
    if sig_line_idx >= len(ext_lines):
        return {"Id": method_id, "Status": "ОШИБКА", "ExtBsl": ext_bsl,
                "Reason": "не разобрать сигнатуру перехватчика"}
    sig_decl = decl_re.match(ext_lines[sig_line_idx])
    if not sig_decl:
        return {"Id": method_id, "Status": "ОШИБКА", "ExtBsl": ext_bsl,
                "Reason": "не разобрать сигнатуру перехватчика"}
    # The block being rewritten keeps the extension's spelling, not the source's.
    lang = get_bsl_lang(sig_decl.group(2))
    kw = BSL_KEYWORDS[lang]
    existing_name = sig_decl.group(3)
    sig = read_signature(ext_lines, sig_line_idx)
    if not sig:
        return {"Id": method_id, "Status": "ОШИБКА", "ExtBsl": ext_bsl,
                "Reason": "не разобрать сигнатуру"}
    sig_end, ext_params_text = sig[1], sig[0]
    is_func = bool(re.match(r"^\s*(?:" + kw_alt("Async") + r"\s+)?"
                            + kw_alt("Func") + r"\b", ext_lines[sig_line_idx],
                            re.IGNORECASE))
    end_re = re.compile(r"^\s*" + kw_alt("EndFunc" if is_func else "EndProc") + r"\b",
                        re.IGNORECASE)
    block_end = -1
    for j in range(sig_end + 1, len(ext_lines)):
        if end_re.match(ext_lines[j]):
            block_end = j
            break
    if block_end < 0:
        return {"Id": method_id, "Status": "ОШИБКА", "ExtBsl": ext_bsl,
                "Reason": "не найден конец перехватчика"}

    marked_body = ext_lines[sig_end + 1:block_end]
    parsed = parse_marked_body(marked_body)
    v1, ops = parsed["V1"], parsed["Ops"]
    v2 = method["BodyLines"]
    v1norm = [get_normalized(line) for line in v1]
    v2norm = [get_normalized(line) for line in v2]

    ext_param_count = get_param_count(ext_params_text)
    src_param_count = get_param_count(method["ParamsText"])
    params_drift = ext_param_count != src_param_count
    params_reason = (f"список параметров: в оригинале {src_param_count}, "
                     f"в перехватчике {ext_param_count}") if params_drift else ""

    if not params_drift and get_control_key(v1) == get_control_key(v2):
        return {"Id": method_id, "Status": "АКТУАЛЕН", "ExtBsl": ext_bsl}

    insert_top = []
    insert_after = {}
    del_start = {}
    del_end = {}
    disputed = []
    transferred = []
    absorbed = []
    absorbed_notes = []
    v2proj = get_significant_projection(v2norm)
    payloads = {}
    for oi, op in enumerate(ops):
        if op["Kind"] == "insert":
            payloads[oi] = [get_normalized(line) for line in op["Lines"]
                            if test_significant(get_normalized(line))]
    replaced = get_absorbed_in_place(ops, v1norm, v2norm, v2proj["Sig"], payloads)
    for oi, op in enumerate(ops):
        if oi in replaced:
            absorbed.append({"Kind": op["Kind"]})
            if op["Kind"] == "insert":
                absorbed_notes.extend(line.strip() for line in op["Lines"]
                                      if get_normalized(line).startswith("//"))
            continue
        if op["Kind"] == "insert":
            before_lines = []
            if op["After"] >= 0:
                bs = max(0, op["After"] - 2)
                before_lines = v1norm[bs:op["After"] + 1]
            after_lines = v1norm[op["After"] + 1:min(len(v1norm), op["After"] + 3 + 1)]
            k = resolve_insertion_point(v2norm, before_lines, after_lines)
            payload_sig = [get_normalized(line) for line in op["Lines"]
                           if test_significant(get_normalized(line))]
            is_absorbed = False
            if payload_sig:
                if k is None:
                    is_absorbed = find_unique_run(v2proj["Sig"], payload_sig) >= 0
                else:
                    sig_start = len([m for m in v2proj["Map"] if m <= k])
                    is_absorbed = test_run_at(v2proj["Sig"], payload_sig, sig_start)
            if is_absorbed:
                absorbed.append({"Kind": "insert"})
                absorbed_notes.extend(line.strip() for line in op["Lines"]
                                      if get_normalized(line).startswith("//"))
            elif k is None:
                dbefore = []
                if op["After"] >= 0:
                    bz = max(0, op["After"] - 2)
                    dbefore = v1[bz:op["After"] + 1]
                dafter = v1[op["After"] + 1:min(len(v1), op["After"] + 3 + 1)]
                disputed.append({"Kind": "insert", "Lines": op["Lines"],
                                 "Open": op.get("Open"), "Close": op.get("Close"),
                                 "Before": dbefore, "After": dafter})
            elif k < 0:
                insert_top.append(op)
                transferred.append({"Kind": "insert"})
            else:
                insert_after.setdefault(k, []).append(op)
                transferred.append({"Kind": "insert"})
        else:
            keys = v1norm[op["Start"]:op["End"] + 1]
            p = find_unique_run(v2norm, keys)
            if p >= 0:
                del_start[p] = op.get("Open")
                del_end[p + len(keys) - 1] = op.get("Close")
                transferred.append({"Kind": "delete"})
            else:
                del_before = None
                for z in range(op["Start"] - 1, -1, -1):
                    if test_significant(v1norm[z]):
                        del_before = v1norm[z]
                        break
                del_after = None
                for z in range(op["End"] + 1, len(v1norm)):
                    if test_significant(v1norm[z]):
                        del_after = v1norm[z]
                        break
                if test_delete_absorbed(v2proj["Sig"], del_before, del_after):
                    absorbed.append({"Kind": "delete"})
                else:
                    disputed.append({"Kind": "delete", "Lines": op["Lines"]})

    if report_only:
        status = ("КОНФЛИКТ" if disputed else
                  "ПЕРЕНЕСЕНО В ОСНОВНУЮ" if not transferred and absorbed else "ДРЕЙФ")
        if params_drift and status == "ПЕРЕНЕСЕНО В ОСНОВНУЮ":
            status = "ДРЕЙФ"
        reason = (get_resync_conflict_reason(disputed) if disputed else
                  "все правки уже в основной конфигурации"
                  if status == "ПЕРЕНЕСЕНО В ОСНОВНУЮ" else "")
        if params_drift:
            reason = f"{params_reason}; {reason}" if reason else params_reason
        return {"Id": method_id, "Status": status, "ExtBsl": ext_bsl,
                "Transferred": len(transferred), "Absorbed": len(absorbed),
                "Disputed": len(disputed), "Reason": reason,
                "AbsorbedNotes": absorbed_notes}

    def mk(orig, key):
        return orig if orig else f'#{kw[key]}'

    new_body = []
    for blk in insert_top:
        new_body.append(mk(blk.get("Open"), "Insert"))
        new_body.extend(blk["Lines"])
        new_body.append(mk(blk.get("Close"), "EndInsert"))
    for k in range(len(v2)):
        if k in del_start:
            new_body.append(mk(del_start[k], "Delete"))
        new_body.append(v2[k])
        if k in del_end:
            new_body.append(mk(del_end[k], "EndDelete"))
        if k in insert_after:
            for blk in insert_after[k]:
                new_body.append(mk(blk.get("Open"), "Insert"))
                new_body.extend(blk["Lines"])
                new_body.append(mk(blk.get("Close"), "EndInsert"))
    if disputed:
        new_body.append("\t// [РЕСИНК-КОНФЛИКТ] блоки ниже не легли автоматически — "
                        "перенесите вручную (по № см. conflict.md / index.md в "
                        "merge-воркспейсе, путь в выводе).")
        cn = 0
        for d in disputed:
            cn += 1
            if d["Kind"] == "insert":
                new_body.append(f"\t// [РЕСИНК-КОНФЛИКТ №{cn}] вставка — исходный якорь "
                                f"изменён в новом оригинале.")
                new_body.append(mk(d.get("Open"), "Insert"))
                new_body.extend(d["Lines"])
                new_body.append(mk(d.get("Close"), "EndInsert"))
            else:
                new_body.append(f"\t// [РЕСИНК-КОНФЛИКТ №{cn}] удаление — строки не "
                                f"найдены в новом оригинале:")
                new_body.extend("\t// " + line.strip() for line in d["Lines"])
    async_prefix = f"{kw['Async']} " if method["IsAsync"] else ""
    keyword = kw["Func"] if method["IsFunction"] else kw["Proc"]
    end_keyword = kw["EndFunc"] if method["IsFunction"] else kw["EndProc"]
    new_block = []
    if method["Context"]:
        new_block.append(method["Context"])
    new_block.append(f'&{kw["Control"]}("{method["Canonical"]}")')
    new_block.append(f"{async_prefix}{keyword} {existing_name}({method['ParamsText']})")
    new_block.extend(new_body)
    new_block.append(end_keyword)

    block_start = dec_line
    if dec_line >= 1 and is_context_directive(ext_lines[dec_line - 1].strip()):
        block_start = dec_line - 1
    out = ext_lines[:block_start] + new_block + ext_lines[block_end + 1:]
    write_text(ext_bsl, "\r\n".join(out) + "\r\n")

    conflict_dir = None
    if disputed:
        conflict_dir = conflict_folder
        write_conflict_folder(conflict_folder, method_id, ext_bsl, existing_name,
                              method, v1, marked_body, v2, v1norm, v2norm,
                              disputed, lang)
    status = ("ЧАСТИЧНО" if disputed else
              "ПЕРЕНЕСЕНО В ОСНОВНУЮ" if not transferred and absorbed else "АКТУАЛИЗИРОВАН")
    reason = (get_resync_conflict_reason(disputed) if disputed else
              "все правки уже в основной конфигурации — перехватчик можно удалить"
              if status == "ПЕРЕНЕСЕНО В ОСНОВНУЮ" else "")
    return {"Id": method_id, "Status": status, "ExtBsl": ext_bsl,
            "Transferred": len(transferred), "Absorbed": len(absorbed),
            "Disputed": len(disputed), "ConflictDir": conflict_dir,
            "Reason": reason, "AbsorbedNotes": absorbed_notes}


def write_resync_index(run_root, results, ext_name, config_path, verb):
    conflicts = [r for r in results if r["Status"] == "ЧАСТИЧНО"]
    if not conflicts:
        return None
    os.makedirs(run_root, exist_ok=True)
    total = len(results)
    actual = len([r for r in results if r["Status"] == "АКТУАЛЕН"])
    upd = len([r for r in results if r["Status"] == "АКТУАЛИЗИРОВАН"])
    lines = [f"[{verb}] {ext_name} -> {config_path}",
             f"Итог: {actual}/{total} актуальны · актуализировано: {upd} · "
             f"конфликтов: {len(conflicts)}", "",
             "Конфликты — править .bsl расширения:"]
    for c in conflicts:
        lines.append(f"  ЧАСТИЧНО  {c['Id']}")
        lines.append(f"            -> {c['ExtBsl']}   ({c.get('Reason', '')})")
    with open(os.path.join(run_root, "index.md"), "w", encoding="utf-8-sig",
              newline="") as fh:
        fh.write("\r\n".join(lines) + "\r\n")
    return run_root


# ============================================================================
# Extended-property flag (<xr:PropertyState>, format >= 2.19)
# ============================================================================

def get_format_rank(ver):
    m = re.match(r"^(\d+)\.(\d+)$", ver or "")
    return int(m.group(1)) * 100 + int(m.group(2)) if m else 0


def detect_format_version(directory):
    d = os.path.abspath(directory)
    while d:
        # A standalone external processor/report has no Configuration.xml of its
        # own: the version is on its own root file.
        ext_path = d + ".xml"
        if os.path.isfile(ext_path):
            try:
                with open(ext_path, encoding="utf-8-sig", errors="replace") as fh:
                    ext_head = fh.read(2000)
            except OSError:
                ext_head = ""
            if (re.search(r"<(ExternalDataProcessor|ExternalReport)[ >]", ext_head)
                    and re.search(r'<MetaDataObject[^>]+version="(\d+\.\d+)"', ext_head)):
                return re.search(r'<MetaDataObject[^>]+version="(\d+\.\d+)"', ext_head).group(1)
        cfg_path = os.path.join(d, "Configuration.xml")
        if os.path.isfile(cfg_path):
            try:
                with open(cfg_path, encoding="utf-8-sig", errors="replace") as fh:
                    head = fh.read(2000)
            except OSError:
                head = ""
            m = re.search(r'<MetaDataObject[^>]+version="(\d+\.\d+)"', head)
            if m:
                return m.group(1)
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return "2.17"


def build_property_state_xml(property_name, indent, nl="\r\n"):
    """PropertyState block joined with the target file's own EOL (upstream v2.17).

    Building it with a fixed CRLF inserted mixed line endings into an LF dump.
    """
    lines = (
        f"{indent}<xr:PropertyState>",
        f"{indent}\t<xr:Property>{property_name}</xr:Property>",
        f"{indent}\t<xr:State>Extended</xr:State>",
        f"{indent}</xr:PropertyState>",
    )
    return nl.join(lines)


def set_property_state_flag(obj_file, property_name, format_version):
    if get_format_rank(format_version) < 219:
        return
    if not os.path.isfile(obj_file):
        return
    # newline="" keeps the file's own EOL: with universal newlines the CRLF was
    # translated away on read, so the block EOL and a byte-identical rewrite were lost.
    with open(obj_file, encoding="utf-8-sig", errors="replace", newline="") as fh:
        text = fh.read()
    nl = "\r\n" if "\r\n" in text else "\n"

    def write(text_value):
        with open(obj_file, "w", encoding="utf-8-sig", newline="") as fh:
            fh.write(text_value)

    # The FIRST <InternalInfo> belongs to the object itself: attributes and
    # sub-objects below have their own, inside <ChildObjects>.
    empty = re.search(r"([ \t]*)<InternalInfo\s*/>", text)
    opening = re.search(r"([ \t]*)<InternalInfo>(.*?)</InternalInfo>", text, re.S)
    if empty and (not opening or empty.start() < opening.start()):
        ind = empty.group(1)
        block = build_property_state_xml(property_name, ind + "\t", nl)
        replacement = f"{ind}<InternalInfo>{nl}{block}{nl}{ind}</InternalInfo>"
        text = text[:empty.start()] + replacement + text[empty.end():]
    elif opening:
        if re.search(r"<xr:Property>" + re.escape(property_name) + r"</xr:Property>",
                     opening.group(2) or ""):
            return
        ind = opening.group(1)
        block = build_property_state_xml(property_name, ind + "\t", nl)
        close_at = opening.end() - len("</InternalInfo>") - len(ind)
        text = text[:close_at] + block + nl + text[close_at:]
    else:
        return
    write(text)


def get_module_flag_target(rel_parts, ext_root):
    """Object descriptor and property for a module file right under <obj>/Ext."""
    if len(rel_parts) != 4 or rel_parts[2] != "Ext":
        return None
    prop = os.path.splitext(rel_parts[3])[0]
    return {"File": os.path.join(ext_root, rel_parts[0], f"{rel_parts[1]}.xml"),
            "Property": prop}


# ============================================================================
# Main
# ============================================================================

def read_lines(path):
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        text = f.read()
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def write_text(path, text):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        f.write(text)


def resolve_dir(raw):
    p = raw
    if not os.path.isabs(p):
        p = os.path.join(os.getcwd(), p)
    if os.path.isfile(p):
        p = os.path.dirname(p)
    return p


# Local hardening (the .ps1 stays as upstream): the source-inside-extension guard
# and every derived write target are compared canonically — realpath + normcase
# and commonpath, not a raw prefix. A sibling "extension2" is not inside
# "extension", while a symlink that resolves into the extension is.
def norm_host_path(path):
    return os.path.normcase(os.path.realpath(path))


def path_within(root, target):
    root_norm = norm_host_path(root)
    target_norm = norm_host_path(target)
    try:
        return os.path.commonpath([root_norm, target_norm]) == root_norm
    except ValueError:
        # different drives on Windows
        return False


def safe_child(root, parts, label):
    target = os.path.join(root, *parts) if parts else root
    if not path_within(root, target):
        die(f"{label} выходит за пределы {root}: {target}")
    return target


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        description="Source-aware method interceptor for 1C extension (CFE)",
        allow_abbrev=False)
    parser.add_argument("-ExtensionPath", required=True)
    parser.add_argument("-ConfigPath", default="")
    parser.add_argument("-ModulePath", default="")
    parser.add_argument("-MethodName", default="")
    parser.add_argument("-InterceptorType", default="",
                        choices=["", "Before", "After", "Instead", "ModificationAndControl"])
    parser.add_argument("-Check", action="store_true", help="report drift only, no writes")
    parser.add_argument("-Actualize", action="store_true",
                        help="actualize drifted controlled methods")
    args = parser.parse_args()

    extension_path = resolve_dir(args.ExtensionPath)
    cfg_file = os.path.join(extension_path, "Configuration.xml")
    if not os.path.isfile(cfg_file):
        die(f"Configuration.xml не найден в расширении: {extension_path}")

    # --- Read NamePrefix / extension name ---
    cfg_ns = {"md": "http://v8.1c.ru/8.3/MDClasses"}
    cfg_root = etree.parse(cfg_file).getroot()
    props = cfg_root.xpath("//md:Configuration/md:Properties", namespaces=cfg_ns)
    props_node = props[0] if props else None
    name_prefix = "Расш_"
    ext_name = "Расширение"
    if props_node is not None:
        pn = props_node.xpath("md:NamePrefix", namespaces=cfg_ns)
        if pn and (pn[0].text or "").strip():
            name_prefix = pn[0].text
        en = props_node.xpath("md:Name", namespaces=cfg_ns)
        if en and (en[0].text or "").strip():
            ext_name = en[0].text

    # ========================================================================
    # Batch modes: -Check / -Actualize over &ИзменениеИКонтроль
    # ========================================================================
    if args.Check or args.Actualize:
        if args.Check and args.Actualize:
            die("Укажите либо -Check, либо -Actualize, не оба.")
        if not args.ConfigPath:
            die("Для -Check/-Actualize нужен -ConfigPath (сверка с исходником).")
        config_path = resolve_dir(args.ConfigPath)
        if not os.path.isfile(os.path.join(config_path, "Configuration.xml")):
            die(f"Configuration.xml не найден в конфигурации-источнике: {config_path}")

        report_only = bool(args.Check)
        verb = "КОНТРОЛЬ" if args.Check else "АКТУАЛИЗАЦИЯ"

        target_bsls = []
        if args.ModulePath:
            rel_parts = get_module_rel_path(args.ModulePath)
            mb = os.path.join(extension_path, *rel_parts)
            if os.path.isfile(mb):
                target_bsls.append(mb)
        else:
            for dirpath, _dirs, filenames in os.walk(extension_path):
                for fn in sorted(filenames):
                    if fn.lower().endswith(".bsl"):
                        target_bsls.append(os.path.join(dirpath, fn))

        run_root = os.path.join(tempfile.gettempdir(), "cfe-resync",
                                re.sub(r'[\\/:*?"<>|]', "_", ext_name))
        if args.Actualize and os.path.isdir(run_root):
            import shutil
            shutil.rmtree(run_root, ignore_errors=True)

        results = []
        for tb in target_bsls:
            scan = read_lines(tb)
            mnames = [ic["Method"] for ic in get_interceptors(scan)
                      if ic["Type"] == "ИзменениеИКонтроль"]
            if args.MethodName:
                mnames = [m for m in mnames if m.lower() == args.MethodName.lower()]
            unique = []
            for m in mnames:
                if m not in unique:
                    unique.append(m)
            if not unique:
                continue
            rel = get_rel_parts_under(extension_path, tb)
            logical_module = get_module_path_from_rel(rel)
            src_bsl = os.path.join(config_path, *rel)
            rel_joined = os.path.join(*rel[:-1]) if len(rel) > 1 else ""
            for mname in unique:
                mid = f"{logical_module}.{mname}"
                if not os.path.isfile(src_bsl):
                    results.append({"Id": mid, "Status": "ИСТОЧНИК-НЕ-НАЙДЕН",
                                    "ExtBsl": tb})
                    continue
                src_lines = read_lines(src_bsl)
                method = extract_method(src_lines, mname)
                if not method:
                    results.append({"Id": mid, "Status": "МЕТОД-ИСЧЕЗ", "ExtBsl": tb})
                    continue
                tb_lines = read_lines(tb)
                ic = next((x for x in get_interceptors(tb_lines)
                           if x["Type"] == "ИзменениеИКонтроль"
                           and x["Method"].lower() == mname.lower()), None)
                if not ic:
                    continue
                folder = safe_child(run_root, [rel_joined, method["Canonical"]],
                                    "Папка конфликта")
                results.append(invoke_resync(tb, tb_lines, ic, method, logical_module,
                                             folder, report_only=report_only))

        total = len(results)
        actual = len([r for r in results if r["Status"] == "АКТУАЛЕН"])
        print(f"[{verb}] {ext_name} -> {config_path}   (на контроле: {total})")
        for p in results:
            if p["Status"] == "АКТУАЛЕН":
                continue
            line = f"  {p['Status']:<22} {p['Id']}"
            if p.get("Reason"):
                line += f"   {p['Reason']}"
            print(line)
            for note in p.get("AbsorbedNotes") or []:
                print(f"     ⚠ комментарий не перенесён (код в основной конфигурации): {note}")
        transferred = len([r for r in results if r["Status"] == "ПЕРЕНЕСЕНО В ОСНОВНУЮ"])
        if args.Check:
            drift = len([r for r in results if r["Status"] == "ДРЕЙФ"])
            conflicts = len([r for r in results if r["Status"] == "КОНФЛИКТ"])
            gone = len([r for r in results if r["Status"] in ("МЕТОД-ИСЧЕЗ",
                                                              "ИСТОЧНИК-НЕ-НАЙДЕН")])
            print(f"Итог: {actual}/{total} актуальны · дрейф: {drift} · конфликтов: "
                  f"{conflicts} · перенесено в основную: {transferred} · внимания: {gone}")
            if drift + conflicts + gone > 0:
                print(f"Починить: /cfe-patch-method -Actualize -ExtensionPath "
                      f"{extension_path} -ConfigPath {config_path}")
                sys.exit(1)
            if transferred > 0:
                print(f"Перенесённые в основную конфигурацию правки подчистит: "
                      f"/cfe-patch-method -Actualize -ExtensionPath {extension_path} "
                      f"-ConfigPath {config_path}")
            sys.exit(0)
        upd = len([r for r in results if r["Status"] == "АКТУАЛИЗИРОВАН"])
        part = len([r for r in results if r["Status"] == "ЧАСТИЧНО"])
        print(f"Итог: {actual}/{total} актуальны · актуализировано: {upd} · "
              f"частично: {part} · перенесено в основную: {transferred}")
        idx = write_resync_index(run_root, results, ext_name, config_path, verb)
        if idx:
            print(f"Merge-воркспейс конфликтов (см. index.md): {idx}")
        sys.exit(0)

    # ========================================================================
    # Generation mode
    # ========================================================================
    if not args.ModulePath or not args.MethodName or not args.InterceptorType:
        die("Нужны -ModulePath, -MethodName, -InterceptorType (генерация перехватчика). "
            "Для проверки/актуализации контролируемых методов используйте -Check или -Actualize.")

    module_path = args.ModulePath
    method_name = args.MethodName
    interceptor_type = args.InterceptorType
    config_path = args.ConfigPath
    has_config_path = bool(config_path)
    if has_config_path:
        config_path = resolve_dir(config_path)

    is_file_path = bool(re.search(r"[\\/]", module_path)) or module_path.endswith(".bsl")
    if is_file_path:
        mp_abs = module_path if os.path.isabs(module_path) else os.path.join(os.getcwd(), module_path)
        rel_parts = get_rel_parts_from_file_path(module_path)
        if not rel_parts:
            die(f"Не удалось определить объект по пути модуля: {module_path}\n"
                f"(нет распознаваемой типовой папки — Catalogs/Documents/CommonModules/…)")
        ext_bsl = safe_child(extension_path, rel_parts, "Целевой модуль расширения")
        if has_config_path:
            src_bsl = os.path.join(config_path, *rel_parts)
        else:
            if path_within(extension_path, mp_abs):
                die("Путь модуля указывает внутрь расширения, а не на источник. "
                    "Укажите путь к модулю-источнику или -ConfigPath.")
            src_bsl = mp_abs
    else:
        if not has_config_path:
            die("Не указан -ConfigPath. Укажите путь к исходникам конфигурации или "
                "передайте путь к файлу модуля в -ModulePath.")
        if not os.path.isfile(os.path.join(config_path, "Configuration.xml")):
            die(f"Configuration.xml не найден в конфигурации-источнике: {config_path}")
        rel_parts = get_module_rel_path(module_path)
        ext_bsl = safe_child(extension_path, rel_parts, "Целевой модуль расширения")
        src_bsl = os.path.join(config_path, *rel_parts)

    if not os.path.isfile(src_bsl):
        die(f"Модуль-источник не найден: {src_bsl}\n(проверьте ModulePath и ConfigPath)")

    src_lines = read_lines(src_bsl)
    method = extract_method(src_lines, method_name)
    if not method:
        die(f"Метод '{method_name}' не найден в модуле-источнике: {src_bsl}")

    if method["IsFunction"] and interceptor_type in ("Before", "After"):
        die(f"Метод '{method_name}' — функция. Для функций доступны только Instead и "
            f"ModificationAndControl (перехват &Перед/&После к функциям неприменим).")

    decorator_ru = DECORATOR_MAP[interceptor_type]
    decorator_out = BSL_KEYWORDS[method["Lang"]][DECORATOR_KEY[interceptor_type]]

    ext_exists = os.path.isfile(ext_bsl)
    ext_lines = read_lines(ext_bsl) if ext_exists else []
    existing_interceptors = get_interceptors(ext_lines) if ext_exists else []
    existing_proc_names = get_proc_names(ext_lines) if ext_exists else []

    dup = next((ic for ic in existing_interceptors
                if ic["Type"] == decorator_ru
                and ic["Method"].lower() == method_name.lower()), None)

    if dup:
        if interceptor_type != "ModificationAndControl":
            print(f'[ПРОПУЩЕН] Перехватчик &{dup["Raw"]}("{method_name}") уже есть в '
                  f'модуле — дубль не создаётся.')
            print(f"     Файл: {ext_bsl}")
            sys.exit(0)
        rel = get_rel_parts_under(extension_path, ext_bsl)
        logical_module = get_module_path_from_rel(rel)
        rel_joined = os.path.join(*rel[:-1]) if len(rel) > 1 else ""
        run_root = os.path.join(tempfile.gettempdir(), "cfe-resync",
                                re.sub(r'[\\/:*?"<>|]', "_", ext_name))
        folder = safe_child(run_root, [rel_joined, method["Canonical"]],
                            "Папка конфликта")
        res = invoke_resync(ext_bsl, ext_lines, dup, method, logical_module, folder)
        if res["Status"] == "АКТУАЛЕН":
            print(f'[АКТУАЛЕН] &ИзменениеИКонтроль("{method_name}") — оригинал не '
                  f'менялся, изменений нет.')
        elif res["Status"] == "АКТУАЛИЗИРОВАН":
            msg = (f'[АКТУАЛИЗИРОВАН] &ИзменениеИКонтроль("{method_name}") — тело '
                   f'обновлено, правок сохранено: {res["Transferred"]}')
            if res["Absorbed"] > 0:
                msg += f', перенесено в основную конфигурацию: {res["Absorbed"]}'
            print(msg)
        elif res["Status"] == "ПЕРЕНЕСЕНО В ОСНОВНУЮ":
            print(f'[ПЕРЕНЕСЕНО В ОСНОВНУЮ] &ИзменениеИКонтроль("{method_name}") — '
                  f'все правки ({res["Absorbed"]}) уже в основной конфигурации, '
                  f'перехватчик можно удалить.')
        elif res["Status"] == "ЧАСТИЧНО":
            idx = write_resync_index(run_root, [res], ext_name, config_path, "АКТУАЛИЗАЦИЯ")
            msg = (f'[АКТУАЛИЗИРОВАН-ЧАСТИЧНО] &ИзменениеИКонтроль("{method_name}") — '
                   f'сохранено: {res["Transferred"]}, конфликтов: {res["Disputed"]}')
            if res["Absorbed"] > 0:
                msg += f', перенесено в основную: {res["Absorbed"]}'
            print(msg)
            print(f'     Конфликт помечен // [РЕСИНК-КОНФЛИКТ]. Папка метода: '
                  f'{res["ConflictDir"]}')
            if idx:
                print(f"     Индекс: {idx}")
        else:
            print(f'[{res["Status"]}] &ИзменениеИКонтроль("{method_name}") — '
                  f'{res.get("Reason", "")}')
        for note in res.get("AbsorbedNotes") or []:
            print(f"     ⚠ комментарий не перенесён (код в основной конфигурации): {note}")
        print(f"     Файл: {ext_bsl}")
        sys.exit(0)

    # --- New interceptor: name, block, region-aware placement ---
    candidate = f"{name_prefix}{method['Canonical']}"
    taken = {name.lower() for name in existing_proc_names}
    interceptor_name = candidate
    if candidate.lower() in taken:
        interceptor_name = (f"{candidate}_"
                            f"{BSL_KEYWORDS[method['Lang']][DECORATOR_KEY[interceptor_type]]}")

    core = build_interceptor_core(method, interceptor_type, interceptor_name)

    chain = method["Chain"]
    reuse_region_idx, reuse_line_idx = -1, -1
    if ext_exists:
        for c in range(len(chain) - 1, -1, -1):
            if chain[c]["Kind"] == "region":
                rname = chain[c]["Name"]
                rre = re.compile(r"^#" + kw_alt("Region") + r"\s+"
                                 + re.escape(rname) + r"\s*$", re.IGNORECASE)
                for li, line in enumerate(ext_lines):
                    if rre.match(line.strip()):
                        reuse_region_idx, reuse_line_idx = c, li
                        break
            if reuse_region_idx >= 0:
                break

    if reuse_region_idx >= 0:
        inner_chain = chain[reuse_region_idx + 1:]
        block = build_wrapped_block(inner_chain, core, method["Lang"])

        depth, close_idx = 0, -1
        for li in range(reuse_line_idx, len(ext_lines)):
            t = ext_lines[li].strip()
            if re.match(r"^#" + kw_alt("Region") + r"\s", t, re.IGNORECASE):
                depth += 1
            elif re.match(r"^#" + kw_alt("EndRegion"), t, re.IGNORECASE):
                depth -= 1
                if depth == 0:
                    close_idx = li
                    break
        if close_idx < 0:
            die("Не найден #КонецОбласти для региона (переиспользование)")

        last_content = close_idx - 1
        while last_content >= 0 and ext_lines[last_content].strip() == "":
            last_content -= 1
        out = ext_lines[:last_content + 1] + [""] + block + [""] + ext_lines[close_idx:]
        write_text(ext_bsl, "\r\n".join(out) + "\r\n")
        placement = f"в существующий регион '{chain[reuse_region_idx]['Name']}'"
    else:
        block = build_wrapped_block(chain, core, method["Lang"])
        block_text = "\r\n".join(block) + "\r\n"
        os.makedirs(os.path.dirname(ext_bsl), exist_ok=True)
        if ext_exists:
            with open(ext_bsl, encoding="utf-8-sig", errors="replace") as fh:
                existing = fh.read()
            if not existing.strip():
                write_text(ext_bsl, block_text)
                placement = "заполнен модуль"
            else:
                sep = "\r\n" if existing.endswith("\n") else "\r\n\r\n"
                write_text(ext_bsl, existing + sep + block_text)
                placement = "дописан в модуль"
        else:
            write_text(ext_bsl, block_text)
            placement = "создан модуль"

    flag_target = get_module_flag_target(rel_parts, extension_path)
    if flag_target:
        if not path_within(extension_path, flag_target["File"]):
            die(f"Дескриптор объекта выходит за пределы расширения: {flag_target['File']}")
        set_property_state_flag(flag_target["File"], flag_target["Property"],
                                detect_format_version(extension_path))

    params_flat = re.sub(r"\s+", " ", method["ParamsText"])
    print(f'[OK] Перехватчик &{decorator_out}("{method_name}") — {placement}')
    print(f"     Файл:       {ext_bsl}")
    print(f"     Процедура:  {interceptor_name}({params_flat})")
    if method["Context"]:
        print(f'     Контекст:   {method["Context"]}')
    if chain:
        desc = " > ".join(f'Область:{w["Name"]}' if w["Kind"] == "region"
                          else f'Если:{w["Cond"]}' for w in chain)
        print(f"     Обрамление: {desc}")


if __name__ == "__main__":
    main()
