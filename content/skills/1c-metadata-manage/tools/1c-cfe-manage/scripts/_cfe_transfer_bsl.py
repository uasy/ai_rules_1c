#!/usr/bin/env python3
# cfe-transfer (S2b partial Python port) — BSL reader and comparison helpers.
# NOT a complete port of cfe-transfer.ps1 v1.61. Covers CommonModule BSL checks:
# own methods, &Перед / &После / &Вместо heuristics, &ИзменениеИКонтроль
# (absorbed/pending/disputed), module code outside methods, declaration comparison
# and temporary marks. Convert-BslCode is scoped to CommonModule: own method names,
# module variables and top-level object names; literals and comments stay byte for
# byte. A prefix-collision class (two extension names with one target) is detected and
# reported MANUAL; other uncovered conversion cases are not claimed safe.
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.

import os
import re

# Keyword pairs of both spellings: the platform accepts either one in any module.
KW = {
    "ru": {
        "Async": "Асинх", "Proc": "Процедура", "EndProc": "КонецПроцедуры",
        "Func": "Функция", "EndFunc": "КонецФункции", "Val": "Знач",
        "Region": "Область", "EndRegion": "КонецОбласти",
        "If": "Если", "Then": "Тогда", "ElsIf": "ИначеЕсли", "Else": "Иначе",
        "EndIf": "КонецЕсли", "And": "И", "Or": "Или", "Not": "НЕ",
        "Insert": "Вставка", "EndInsert": "КонецВставки",
        "Delete": "Удаление", "EndDelete": "КонецУдаления",
        "Before": "Перед", "After": "После", "Around": "Вместо",
        "Control": "ИзменениеИКонтроль", "Proceed": "ПродолжитьВызов",
        "Return": "Возврат",
        "Directives": ["НаКлиенте", "НаСервере", "НаСервереБезКонтекста",
                       "НаКлиентеНаСервереБезКонтекста", "НаКлиентеНаСервере"],
    },
    "en": {
        "Async": "Async", "Proc": "Procedure", "EndProc": "EndProcedure",
        "Func": "Function", "EndFunc": "EndFunction", "Val": "Val",
        "Region": "Region", "EndRegion": "EndRegion",
        "If": "If", "Then": "Then", "ElsIf": "ElsIf", "Else": "Else",
        "EndIf": "EndIf", "And": "And", "Or": "Or", "Not": "Not",
        "Insert": "Insert", "EndInsert": "EndInsert",
        "Delete": "Delete", "EndDelete": "EndDelete",
        "Before": "Before", "After": "After", "Around": "Around",
        "Control": "ChangeAndValidate", "Proceed": "ProceedWithCall",
        "Return": "Return",
        "Directives": ["AtClient", "AtServer", "AtServerNoContext",
                       "AtClientAtServerNoContext", "AtClientAtServer"],
    },
}

LITERAL_RE = r'"(?:""|[^"\r\n])*(?:\r?\n[\t ]*(?:\|(?:""|[^"\r\n])*|//[^\r\n]*|(?=\r?\n|$)))*(?:"|(?=\r?\n|$))'
DECL_RE = (r'^\s*(?:' + KW["ru"]["Async"] + r'|' + KW["en"]["Async"] + r'\s+)?'
           r'(?:' + KW["ru"]["Proc"] + r'|' + KW["ru"]["Func"] + r'|'
           + KW["en"]["Proc"] + r'|' + KW["en"]["Func"] + r')\s+([\w]+)\s*\(')


def kw_alt(key):
    return '(?:%s|%s)' % (KW["ru"][key], KW["en"][key])


def bsl_lang(word):
    w = (word or "").strip().lower()
    for key in ("Async", "Proc", "EndProc", "Func", "EndFunc", "Region", "If",
                "Insert", "Delete", "Before", "After", "Around", "Control"):
        if KW["en"][key].lower() == w:
            return "en"
    return "ru"


def marker_kind(line):
    for key in ("EndInsert", "EndDelete", "Insert", "Delete"):
        if re.match(r'^\s*#(?:%s|%s)\b' % (KW["ru"][key], KW["en"][key]), line, re.I):
            return key
    return None


def get_interceptors(lines):
    keys = ("Before", "After", "Control", "Around")
    alt, norm = [], {}
    for key in keys:
        alt += [KW["ru"][key], KW["en"][key]]
        norm[KW["ru"][key].lower()] = KW["ru"][key]
        norm[KW["en"][key].lower()] = KW["ru"][key]
    pattern = re.compile(r'^&(%s)\("([^"]+)"\)' % "|".join(alt))
    result = []
    for index, line in enumerate(lines):
        match = pattern.match(line.strip())
        if match:
            result.append({"Type": norm[match.group(1).lower()],
                           "Raw": match.group(1), "Method": match.group(2),
                           "Line": index})
    return result


def split_top_level(text, sep=","):
    result, buf, depth, in_str = [], [], 0, False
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
    alt = "|".join(KW["ru"]["Directives"] + KW["en"]["Directives"])
    return bool(re.match(r'^&(%s)\s*$' % alt, trimmed))


def read_signature(lines, start):
    depth, in_str, open_found = 0, False, False
    params = []
    for li in range(start, len(lines)):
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
            params.append("\n")
    return None


def effective_condition(frame, lang):
    not_kw, and_kw = KW[lang]["Not"], KW[lang]["And"]
    conds = frame["Conds"]
    if frame["InElse"]:
        return (" %s " % and_kw).join("%s (%s)" % (not_kw, c) for c in conds)
    if len(conds) == 1:
        return conds[0]
    parts = ["%s (%s)" % (not_kw, c) for c in conds[:-1]]
    last = conds[-1]
    parts.append("(%s)" % last if re.search(r'\b(?:Или|Or)\b', last) else last)
    return (" %s " % and_kw).join(parts)


def enclosing_chain(lines, target_idx, lang):
    re_region = re.compile(r'^#%s\s+(\S+)' % kw_alt("Region"), re.I)
    re_end_region = re.compile(r'^#%s' % kw_alt("EndRegion"), re.I)
    re_if = re.compile(r'^#\s*%s(?!\w)\s*(.+?)\s*(?<!\w)%s(?=\s|//|$)'
                       % (kw_alt("If"), kw_alt("Then")), re.I)
    re_elsif = re.compile(r'^#\s*%s(?!\w)\s*(.+?)\s*(?<!\w)%s(?=\s|//|$)'
                          % (kw_alt("ElsIf"), kw_alt("Then")), re.I)
    re_else = re.compile(r'^#\s*%s(?=\s|//|$)' % kw_alt("Else"), re.I)
    re_endif = re.compile(r'^#\s*%s(?=\s|//|$)' % kw_alt("EndIf"), re.I)
    stack = []
    for index in range(target_idx):
        text = lines[index].strip()
        m = re_region.match(text)
        if m:
            stack.append({"Kind": "region", "Name": m.group(1)})
            continue
        if re_end_region.match(text):
            for k in range(len(stack) - 1, -1, -1):
                if stack[k]["Kind"] == "region":
                    del stack[k]
                    break
            continue
        m = re_if.match(text)
        if m:
            stack.append({"Kind": "if", "Conds": [m.group(1).strip()], "InElse": False})
            continue
        m = re_elsif.match(text)
        if m:
            for k in range(len(stack) - 1, -1, -1):
                if stack[k]["Kind"] == "if":
                    stack[k]["Conds"].append(m.group(1).strip())
                    stack[k]["InElse"] = False
                    break
            continue
        if re_else.match(text):
            for k in range(len(stack) - 1, -1, -1):
                if stack[k]["Kind"] == "if":
                    stack[k]["InElse"] = True
                    break
            continue
        if re_endif.match(text):
            for k in range(len(stack) - 1, -1, -1):
                if stack[k]["Kind"] == "if":
                    del stack[k]
                    break
    chain = []
    for frame in stack:
        if frame["Kind"] == "region":
            chain.append({"Kind": "region", "Name": frame["Name"]})
        else:
            chain.append({"Kind": "if", "Cond": effective_condition(frame, lang),
                          "InElse": bool(frame["InElse"]),
                          "Branches": len(frame["Conds"])})
    return chain


def extract_method(lines, method_name):
    decl_re = re.compile(r'^\s*(%s\s+)?(%s|%s)\s+(%s)\s*\('
                         % (kw_alt("Async"), kw_alt("Proc"), kw_alt("Func"),
                            re.escape(method_name)), re.I)
    for index, line in enumerate(lines):
        match = decl_re.match(line)
        if not match:
            continue
        is_async = bool(match.group(1))
        keyword = match.group(2)
        canonical = match.group(3)
        lang = bsl_lang(keyword)
        is_function = keyword.lower() in (KW["ru"]["Func"].lower(),
                                          KW["en"]["Func"].lower())
        signature = read_signature(lines, index)
        if signature is None:
            raise ValueError("cannot parse the signature of '%s'" % method_name)
        params_text, sig_end = signature
        param_names = []
        if params_text.strip():
            for segment in split_top_level(params_text):
                stripped = re.sub(r'^%s\s+' % kw_alt("Val"), "", segment.strip(),
                                  flags=re.I)
                m = re.match(r'^([\w]+)', stripped)
                if m:
                    param_names.append(m.group(1))
        end_re = re.compile(r'^\s*%s\b' % kw_alt("EndFunc" if is_function else "EndProc"),
                            re.I)
        body_end = -1
        for j in range(sig_end + 1, len(lines)):
            if end_re.match(lines[j]):
                body_end = j
                break
        if body_end < 0:
            raise ValueError("cannot find the end of '%s'" % method_name)
        context = ""
        if index >= 1 and is_context_directive(lines[index - 1].strip()):
            context = lines[index - 1].strip()
        return {
            "Canonical": canonical, "Lang": lang, "IsFunction": is_function,
            "IsAsync": is_async, "ParamsText": params_text,
            "ParamNames": param_names, "Context": context,
            "BodyLines": lines[sig_end + 1:body_end],
            "Chain": enclosing_chain(lines, index, lang),
            "DeclIdx": index, "SigEndIdx": sig_end, "BodyEndIdx": body_end,
        }
    return None


END_IF_DIRECTIVE = re.compile(r'^\s*#\s*(?:КонецЕсли|EndIf)(?!\w)', re.I)
IF_DIRECTIVE = re.compile(r'^\s*#\s*(?:Если|If)(?!\w)', re.I)
ELSE_DIRECTIVE = re.compile(r'^\s*#\s*(?:Иначе|ИначеЕсли|Else|ElsIf)(?!\w)', re.I)


def _blank_or_comment(text):
    text = (text or "").strip()
    return text == "" or text.startswith("//")


def module_tail(lines):
    """Get-ModuleTail: the module end, or the #Иначе of a whole-module wrapper."""
    if lines is None:
        return 0
    count = len(lines)
    index = count - 1
    while index >= 0 and _blank_or_comment(lines[index]):
        index -= 1
    if index < 0 or not END_IF_DIRECTIVE.match(lines[index]):
        return count
    depth, otherwise = 0, -1
    for position in range(index, -1, -1):
        text = lines[position]
        if END_IF_DIRECTIVE.match(text):
            depth += 1
        elif IF_DIRECTIVE.match(text):
            depth -= 1
            if depth > 0:
                continue
            for above in range(position):
                if not _blank_or_comment(lines[above]):
                    return count
            return otherwise if otherwise >= 0 else index
        elif depth == 1 and ELSE_DIRECTIVE.match(text):
            otherwise = position
    return count


def module_end(lines):
    """Get-ModuleEnd: where a new method block goes (before the module body code)."""
    tail = module_tail(lines)
    layout = module_layout(lines)
    body = [index for index in layout["Statements"]
            if layout["AfterMethods"] <= index < tail]
    if not body:
        return tail
    start = body[0]
    while start > 0 and re.match(r'^(//|&)', lines[start - 1].strip()):
        start -= 1
    return start


def spaced_block(lines, at, block):
    """Get-SpacedBlock: keep the inserted block apart from its neighbours."""
    result = []
    if at > 0 and lines[at - 1].strip():
        result.append("")
    result.extend(block)
    if at < len(lines) and lines[at].strip():
        result.append("")
    return result


def root_object_code_key(lines):
    """Get-RootObjectCodeKey: tokens, comments and layout dropped, words lowered.

    Unlike ``code_keys`` nothing is prefix-stripped and literals keep their
    spelling, so two modules match only when their code really is the same.
    """
    _all, significant = lexical_spans(lines)
    parts = []
    for token in significant:
        value = token["Value"]
        parts.append(value.lower() if token["Kind"] == "word" else value)
    return "\0".join(parts)


def top_code_key(lines):
    """Get-RootTopCodeKey: module code outside methods plus its guard keys."""
    layout = module_layout(lines)
    indexes = sorted([item["Idx"] for item in layout["Vars"]]
                     + list(layout["Statements"]))
    indexes = [index for index in indexes if index < len(lines)]
    key = root_object_code_key([lines[index] for index in indexes])
    guards = [method_condition_key(method_conditions(
        enclosing_chain(lines, index, "en"))) for index in indexes]
    return key + "\0" + "\0".join(guards)


def open_region_depth(lines):
    """How many #Область regions are still open at the end of the module."""
    depth = 0
    for line in lines:
        text = line.strip()
        if re.match(r'^#\s*(?:%s|%s)(?!\w)' % (KW["ru"]["Region"] if "Region" in KW["ru"]
                                                else "Область",
                                                KW["en"]["Region"]), text, re.I):
            depth += 1
        elif re.match(r'^#\s*(?:КонецОбласти|%s)(?!\w)' % KW["en"]["EndRegion"],
                      text, re.I):
            depth = max(0, depth - 1)
    return depth


def compare_root_module(from_lines, to_lines):
    """Compare-RootModule: which extension methods are missing or different."""
    names = proc_names(from_lines)
    current = proc_names(to_lines)
    folded = [name.lower() for name in names]
    current_folded = [name.lower() for name in current]
    matched, different, missing = 0, [], []
    for name in names:
        key = name.lower()
        if folded.count(key) != 1:
            different.append(name)
            continue
        method = get_method_safe(from_lines, name)
        if method is None:
            different.append(name)
            continue
        if key not in current_folded:
            missing.append(name)
            continue
        if current_folded.count(key) != 1:
            different.append(name)
            continue
        target = get_method_safe(to_lines, name)
        if target is None:
            different.append(name)
            continue
        if own_declaration_difference(from_lines, method, to_lines, target):
            different.append(name)
            continue
        if root_object_code_key(method["BodyLines"]) \
                != root_object_code_key(target["BodyLines"]):
            different.append(name)
            continue
        matched += 1
    return {"Matched": matched, "Total": len(names), "Missing": missing,
            "Different": different,
            "Top": top_code_key(from_lines) == top_code_key(to_lines)}


def get_method_safe(lines, method_name):
    if not lines or not method_name:
        return None
    try:
        return extract_method(lines, method_name)
    except Exception:  # noqa: BLE001 - a broken method is DIVERGED, not a crash
        return None


def proc_decls(lines):
    result = []
    for index, line in enumerate(lines):
        if re.match(DECL_RE, line, re.I):
            result.append({"Name": re.match(DECL_RE, line, re.I).group(1), "Idx": index})
    return result


def proc_names(lines):
    return [decl["Name"] for decl in proc_decls(lines)]


def find_decl_after(lines, annotation_idx):
    last = min(len(lines) - 1, annotation_idx + 5)
    for j in range(annotation_idx + 1, last + 1):
        match = re.match(DECL_RE, lines[j], re.I)
        if match:
            return {"Name": match.group(1), "Idx": j}
        trimmed = lines[j].strip()
        if trimmed and not trimmed.startswith("&") and not trimmed.startswith("//"):
            break
    return None


def top_code_line(lines):
    decl_re = re.compile(DECL_RE, re.I)
    end_re = re.compile(r'^\s*(?:%s|%s)\b' % (kw_alt("EndProc"), kw_alt("EndFunc")),
                        re.I)
    in_proc = False
    for index, line in enumerate(lines):
        text = line.strip()
        if in_proc:
            if end_re.match(text):
                in_proc = False
            continue
        if decl_re.match(text):
            in_proc = True
            continue
        if (not text or text.startswith("//") or text.startswith("&")
                or text.startswith("#")):
            continue
        return index
    return -1


def temp_mark(line):
    pos = line.find("//")
    if pos < 0:
        return None
    text = line[pos:].lstrip("/").strip()
    if re.match(r'(?i)^не\s*переносить\s+элементы\s+формы', text):
        return None
    match = re.match(r'(?i)^(?:не\s*переносить|временно)(?![\w])\s*[:\-–—]?\s*(.*)$',
                     text)
    return match.group(1).strip() if match else None


def method_temp_mark(lines, method, above_only=False):
    for index in range(method["DeclIdx"] - 1, -1, -1):
        text = lines[index].strip()
        if text.startswith("&"):
            continue
        if not text.startswith("//"):
            break
        mark = temp_mark(text)
        if mark is not None:
            return mark
    if above_only:
        return None
    for line in method["BodyLines"]:
        text = line.strip()
        if not text:
            continue
        if not text.startswith("//"):
            break
        mark = temp_mark(text)
        if mark is not None:
            return mark
    return None


def set_temp_mark(item, mark, label):
    if mark is None:
        return item
    if item["Status"] == "TRANSFERRED":
        item["Marked"] = True
        item["Text"] += " — temporarily marked: %s" % (mark or "no reason")
    else:
        item["Status"] = "TEMPORARY"
        item["Text"] = "%s — %s" % (label, mark or "temporary")
    return item


def remove_prefix(text, prefix):
    if not prefix or not text:
        return text
    return re.sub(r'(?<!\w)%s(?=\w)' % re.escape(prefix), "", text, flags=re.I)


def name_key(name, prefix):
    return remove_prefix(name, prefix)


def find_name_in(names, name, prefix):
    for candidate in names:
        if candidate.lower() == name.lower():
            return candidate
    key = name_key(name, prefix).lower()
    for candidate in names:
        if name_key(candidate, prefix).lower() == key:
            return candidate
    return None


def find_names_in(names, name, prefix):
    result = [c for c in names if c.lower() == name.lower()]
    key = name_key(name, prefix).lower()
    result += [c for c in names if c.lower() != name.lower()
               and name_key(c, prefix).lower() == key]
    return result


def code_only(lines, keep_strings=False):
    result = []
    for line in lines:
        out, in_str, index = [], False, 0
        while index < len(line):
            ch = line[index]
            if in_str:
                if keep_strings:
                    out.append(ch)
                if ch == '"':
                    if index + 1 < len(line) and line[index + 1] == '"':
                        if keep_strings:
                            out.append('"')
                        index += 1
                    else:
                        in_str = False
                index += 1
                continue
            if ch == '"':
                in_str = True
                if keep_strings:
                    out.append(ch)
                index += 1
                continue
            if ch == "/" and index + 1 < len(line) and line[index + 1] == "/":
                break
            out.append(ch)
            index += 1
        result.append("".join(out))
    return result


def is_export(lines, method):
    text = code_only([lines[method["SigEndIdx"]]], keep_strings=True)[0]
    pos = text.rfind(")")
    return pos >= 0 and bool(re.match(r'^\s*(?:Экспорт|Export)(?![\w])',
                                      text[pos + 1:], re.I))


def has_inline_body(lines, method):
    """A statement on the signature line (after the closing parenthesis)."""
    text = code_only([lines[method["SigEndIdx"]]], keep_strings=True)[0]
    pos = text.rfind(")")
    if pos < 0:
        return False
    tail = re.sub(r'(?i)^\s*(?:Экспорт|Export)\b', "", text[pos + 1:]).strip()
    return bool(tail)


def own_method_context(method):
    context = method["Context"].lstrip("&")
    for index, russian in enumerate(KW["ru"]["Directives"]):
        if context.lower() in (russian.lower(), KW["en"]["Directives"][index].lower()):
            return KW["en"]["Directives"][index]
    return context


def own_method_parameters(text):
    clean = "\n".join(code_only(text.splitlines(), keep_strings=True)).strip()
    if not clean:
        return []
    pattern = re.compile(r'(?is)^\s*(?:(?P<val>%s)\s+)?\w+\s*(?:=\s*(?P<default>.+))?$'
                         % kw_alt("Val"))
    result = []
    for part in split_top_level(clean):
        match = pattern.match(part)
        if not match:
            return None
        value = None
        if match.group("default") is not None:
            raw = match.group("default").strip()
            lower = raw.lower()
            if lower in ("истина", "true"):
                value = "true"
            elif lower in ("ложь", "false"):
                value = "false"
            elif lower in ("неопределено", "undefined"):
                value = "undefined"
            elif raw.startswith('"'):
                value = raw
            else:
                value = re.sub(r'\s+', "", raw).lower()
        result.append({"ByValue": match.group("val") is not None, "Default": value})
    return result


def method_conditions(chain):
    return [frame["Cond"] for frame in chain if frame["Kind"] == "if"]


PREPROCESSOR_WORDS = {
    "не": "not", "и": "and", "или": "or", "клиент": "client", "сервер": "server",
    "наклиенте": "atclient", "насервере": "atserver",
    "внешнеесоединение": "externalconnection", "тонкийклиент": "thinclient",
    "вебклиент": "webclient", "мобильныйклиент": "mobileclient",
    "толстыйклиентобычноеприложение": "thickclientordinaryapplication",
    "толстыйклиентуправляемоеприложение": "thickclientmanagedapplication",
    "мобильноеприложениеклиент": "mobileappclient",
    "мобильноеприложениесервер": "mobileappserver",
    "мобильныйавтономныйсервер": "mobilestandaloneserver",
}


def method_condition_key(conditions):
    keys = []
    for condition in conditions:
        tokens = [PREPROCESSOR_WORDS.get(m.group(0).lower(), m.group(0).lower())
                  for m in re.finditer(r'\w+|[^\s]', condition)]
        keys.append(" ".join(tokens))
    return "\n".join(keys)


def own_declaration_difference(ext_lines, ext_method, cfg_lines, cfg_method):
    if ext_method["IsFunction"] != cfg_method["IsFunction"]:
        return "procedure/function differs"
    if ext_method["IsAsync"] != cfg_method["IsAsync"]:
        return "Async modifier differs"
    if is_export(ext_lines, ext_method) != is_export(cfg_lines, cfg_method):
        return "Export modifier differs"
    if own_method_context(ext_method).lower() != own_method_context(cfg_method).lower():
        return "execution context differs"
    if (method_condition_key(method_conditions(ext_method["Chain"]))
            != method_condition_key(method_conditions(cfg_method["Chain"]))):
        return "preprocessor condition differs"
    left = own_method_parameters(ext_method["ParamsText"])
    right = own_method_parameters(cfg_method["ParamsText"])
    if left is None or right is None:
        return "cannot compare parameter declarations"
    if len(left) != len(right):
        return "parameter count differs"
    for index, (a, b) in enumerate(zip(left, right), 1):
        if a["ByValue"] != b["ByValue"]:
            return "parameter %d has a different Val modifier" % index
        if a["Default"] != b["Default"]:
            return "parameter %d has a different default value" % index
    return None


def crosses_branch(lines, method):
    if not method:
        return False
    depth = 0
    for index in range(method["DeclIdx"], method["BodyEndIdx"] + 1):
        line = lines[index]
        if re.match(r'^\s*#\s*(?:%s|%s)\b' % (KW["ru"]["If"], KW["en"]["If"]),
                    line, re.I):
            depth += 1
        elif re.match(r'^\s*#\s*(?:%s|%s)\b' % (KW["ru"]["EndIf"], KW["en"]["EndIf"]),
                      line, re.I):
            if depth == 0:
                return True
            depth -= 1
        elif depth == 0 and re.match(
                r'^\s*#\s*(?:%s|%s|%s|%s)\b' % (KW["ru"]["ElsIf"], KW["ru"]["Else"],
                                                KW["en"]["ElsIf"], KW["en"]["Else"]),
                line, re.I):
            return True
    return depth != 0


def code_keys(lines, prefix, significant=False):
    """Comparison keys: literals are encoded, names lose the extension prefix,
    whitespace is collapsed and the text is lower-cased."""
    text = "\n".join(lines)
    out, pos = [], 0
    for match in re.finditer(r'//[^\r\n]*|' + LITERAL_RE, text):
        segment = text[pos:match.start()]
        out.append(remove_prefix(segment, prefix).lower())
        value = match.group(0)
        if value.startswith("//"):
            out.append(remove_prefix(value, prefix).lower())
        else:
            encoded = value.encode("utf-16-le").hex().upper()
            out.append("~" + encoded + "~")
        pos = match.end()
    out.append(remove_prefix(text[pos:], prefix).lower())
    keys = "".join(out).split("\n")
    result = []
    for key in keys:
        normalized = re.sub(r'\s+', " ", key).strip()
        if significant and (not normalized or normalized.startswith("//")):
            continue
        result.append(normalized)
    return result


def sig_lines(lines, prefix):
    return code_keys(lines, prefix, significant=True)


CALL_TYPES = {"before": "Перед", "after": "После", "override": "Вместо",
              "перед": "Перед", "после": "После", "вместо": "Вместо"}


def call_type_kind(call_type):
    """Get-CallTypeKind: Before/After/Override -> Перед/После/Вместо."""
    return CALL_TYPES.get((call_type or "").strip().lower())


def protect_parameter_members(lines, params):
    """Protect-BslParameterMembers: `Param.Member` must not be renamed as a parameter."""
    names = {str(param).lower() for param in (params or ()) if param}
    if not names:
        return list(lines)
    pattern = re.compile(r"(?<=\w)\.(%s)\b"
                         % "|".join(re.escape(name) for name in names), re.I)
    return [pattern.sub(lambda match: "." + match.group(1), line) for line in lines]


def rename_code_words(lines, renames):
    """Rename-CodeWords: whole words only, never a member access or a literal."""
    if not renames:
        return list(lines)
    pattern = re.compile(r"(?<![\w.])(%s)(?!\w)"
                         % "|".join(re.escape(name) for name in renames), re.I)
    return [pattern.sub(lambda match: renames.get(match.group(1).lower(),
                                                  match.group(1)), line)
            for line in lines]


def convert_param_names(lines, params):
    """Convert-BslCode($BodyLines, @{}, $ep): parameter names are converted first."""
    if not params:
        return list(lines)
    names = {str(param).lower() for param in params if param}
    pattern = re.compile(r"(?<![\w.])(%s)(?!\w)"
                         % "|".join(re.escape(name) for name in names), re.I)
    return [pattern.sub(lambda match: match.group(1), line) for line in lines]


def heuristic_transfer(ext_method, cfg_method, prefix):
    proceed_re = re.compile(r'(?i)%s\s*\(' % kw_alt("Proceed"))
    ext_params, cfg_params = ext_method["ParamNames"], cfg_method["ParamNames"]
    renames = {}
    for index in range(min(len(ext_params), len(cfg_params))):
        if ext_params[index].lower() != cfg_params[index].lower():
            renames[ext_params[index].lower()] = cfg_params[index]
    # Canonical order: Convert-BslCode($ep) -> Rename-CodeWords -> Protect($cp).
    from_collector = []
    converted = convert_bsl_code(ext_method["BodyLines"], attrs={},
                                 params=ext_params, issues=from_collector)
    if from_collector:
        return None
    code = converted
    code = rename_code_words(code, renames)
    code = protect_parameter_members(code, cfg_params)
    result_vars, lines = [], []
    for key in sig_lines(code, prefix):
        if proceed_re.search(key):
            match = re.match(r'^([\w]+)\s*=', key)
            if match:
                result_vars.append(match.group(1))
            continue
        lines.append(key)
    if result_vars:
        ret_re = re.compile(r'(?i)^%s\s+(?:%s)\s*;?$'
                            % (kw_alt("Return"),
                               "|".join(re.escape(v) for v in result_vars)))
        lines = [line for line in lines if not ret_re.match(line)]
    trivial = re.compile(
        r'(?i)^(?:КонецЕсли|Иначе|КонецЦикла|КонецПопытки|Исключение|Возврат|'
        r'Продолжить|Прервать|EndIf|Else|EndDo|EndTry|Except|Return|Continue|Break)\s*;?$')
    meaningful = [line for line in lines if not trivial.match(line)]
    if meaningful:
        lines = meaningful
    if not lines:
        return None
    hay = sig_lines(cfg_method["BodyLines"], prefix)
    found, start = 0, 0
    for line in lines:
        for index in range(start, len(hay)):
            if hay[index].lower() == line.lower():
                found += 1
                start = index + 1
                break
    return {"Found": found, "Total": len(lines)}


def heuristic_status(result):
    if result["Found"] == result["Total"]:
        return "TRANSFERRED"
    if result["Found"] == 0:
        return "NOT_TRANSFERRED"
    return "PARTIAL"


SPAN_RE = re.compile(r'//[^\r\n]*|' + LITERAL_RE + r'|\w+|\s+|[^\w\s]')
STMT_RE = re.compile(r'(?i);|(?<![\w.])(?:Тогда|Иначе|Цикл|Попытка|Исключение|Then|Else|Do|Try|Except)(?!\w)')
VAR_RE = re.compile(r'(?i)^\s*(?:Перем|Var)(?!\w)')


def lexical_spans(lines):
    text = "\n".join(lines)
    all_tokens, significant = [], []
    for match in SPAN_RE.finditer(text):
        value = match.group(0)
        if value.startswith("//"):
            kind = "comment"
        elif value.startswith('"') and len(value) >= 2 and value.endswith('"'):
            kind = "string"
        elif value.startswith('"'):
            kind = "fragment"
        elif re.match(r'^\w+$', value):
            kind = "word"
        else:
            kind = "punct"
        token = {"Kind": kind, "Value": value, "Start": match.start(),
                 "Length": len(value)}
        all_tokens.append(token)
        if kind != "comment" and not re.match(r'^\s+$', value):
            significant.append(token)
    return all_tokens, significant


def local_names(lines, params):
    skip = {str(p).lower() for p in (params or [])}
    result = set()

    def add(name):
        if name and name.lower() not in skip:
            result.add(name.lower())

    for line in lines:
        for part in STMT_RE.split(line):
            match = re.match(r'^\s*([\w]+)\s*=', part)
            if match:
                add(match.group(1))
            match = re.match(r'(?i)^\s*(?:Для\s+Каждого|For\s+Each)\s+([\w]+)', part)
            if match:
                add(match.group(1))
            else:
                match = re.match(r'(?i)^\s*(?:Для|For)\s+([\w]+)\s*=', part)
                if match:
                    add(match.group(1))
        match = re.match(r'(?i)^\s*(?:Перем|Var)(?!\w)\s+([^;]*)', line)
        if match:
            for value in match.group(1).split(","):
                add((value.strip().split() or [""])[0])
    return result


def convert_bsl_code(lines, methods=None, attrs=None, globals_map=None, params=None,
                     ambiguous=None, issues=None):
    """CommonModule-scoped Convert-BslCode: own method names, module variables and
    top-level metadata names are rewritten to their configuration targets.
    Literals and comments stay byte for byte.

    An optional ``issues`` list collects the conversions that were not applied
    (Convert-BslCode ``Issues``): such a method can never be reported clean."""
    methods = methods or {}
    attrs = attrs or {}
    globals_map = globals_map or {}
    ambiguous = ambiguous or set()
    locals_set = local_names(code_only(lines, keep_strings=False), params)
    all_tokens, significant = lexical_spans(lines)
    edits = {}
    for index, token in enumerate(significant):
        if token["Kind"] != "word":
            continue
        key = token["Value"].lower()
        qualified = index > 0 and significant[index - 1]["Value"] == "."
        if key in locals_set or key in {str(p).lower() for p in (params or [])}:
            continue
        if key in ambiguous:
            if issues is not None:
                issues.append({"Status": "MANUAL", "Token": token,
                               "Rename": token["Value"],
                               "Reason": "ambiguous name %s" % token["Value"]})
            continue
        is_call = index + 1 < len(significant) and significant[index + 1]["Value"] == "("
        if not qualified and is_call and key in methods:
            edits[token["Start"]] = methods[key]
            continue
        if not qualified and not is_call and key in attrs:
            edits[token["Start"]] = attrs[key]
            continue
        if (not qualified and index + 1 < len(significant)
                and significant[index + 1]["Value"] == "." and key in globals_map):
            edits[token["Start"]] = globals_map[key]
    out = []
    for token in all_tokens:
        out.append(edits.get(token["Start"], token["Value"]))
    return "".join(out).split("\n")


def contains_ambiguous_call(lines, ambiguous):
    if not ambiguous:
        return False
    _all, significant = lexical_spans(lines)
    for index, token in enumerate(significant):
        if token["Kind"] != "word":
            continue
        if (token["Value"].lower() in ambiguous and index + 1 < len(significant)
                and significant[index + 1]["Value"] == "("):
            return True
    return False


def module_layout(lines):
    decl_re = re.compile(DECL_RE, re.I)
    end_re = re.compile(r'^\s*(?:%s|%s)\b' % (kw_alt("EndProc"), kw_alt("EndFunc")),
                        re.I)

    def lead(index):
        start = index
        while start > 0 and (lines[start - 1].strip().startswith("//")
                             or lines[start - 1].strip().startswith("&")):
            start -= 1
        return start

    variables, statements = [], []
    first_method, method_depth, after_methods = -1, 0, 0
    in_proc, depth = False, 0
    for index, line in enumerate(lines):
        text = line.strip()
        if in_proc:
            if end_re.match(text):
                in_proc = False
                after_methods = index + 1
            continue
        if decl_re.match(text):
            in_proc = True
            if first_method < 0:
                first_method = lead(index)
                method_depth = depth
            continue
        if re.match(r'^#(?:%s|%s)(?!\w)' % (KW["ru"]["If"], KW["en"]["If"]), text,
                    re.I):
            depth += 1
            continue
        if re.match(r'^#(?:%s|%s)(?!\w)' % (KW["ru"]["EndIf"], KW["en"]["EndIf"]),
                    text, re.I):
            if depth > 0:
                depth -= 1
            continue
        if (not text or text.startswith("//") or text.startswith("&")
                or text.startswith("#")):
            continue
        if VAR_RE.match(text):
            names = []
            match = re.match(r'(?i)^\s*(?:Перем|Var)(?!\w)\s+([^;]*)', text)
            if match:
                for value in match.group(1).split(","):
                    name = (value.strip().split() or [""])[0]
                    if name:
                        names.append(name)
            variables.append({"Start": lead(index), "Idx": index, "Names": names,
                              "Depth": depth, "BeforeMethods": first_method < 0})
        else:
            statements.append(index)
    last_var = -1
    for variable in variables:
        if variable["BeforeMethods"] and (first_method < 0
                                          or variable["Depth"] == method_depth):
            last_var = variable["Idx"]
    return {"Vars": variables, "Statements": statements, "LastVar": last_var,
            "FirstMethod": first_method, "AfterMethods": after_methods}


def bsl_plan_issue(plan, ambiguous=None):
    """Port of Get-BslPlanIssue: the first conversion issue of a transfer plan.

    ``plan`` carries ``Rel``, ``Kind`` plus ``ExtM``/``Handlers`` entries with
    ``BodyLines``, ``SigEndIdx`` and ``ParamNames``; ``ExtLines`` for top code.
    """
    methods = []
    if plan.get("ExtM"):
        methods.append(plan["ExtM"])
    for handler in plan.get("Handlers") or ():
        if handler.get("ExtM"):
            methods.append(handler["ExtM"])
    allowed = None
    if plan.get("Kind") == "topcode":
        methods.append({"BodyLines": plan.get("ExtLines") or [],
                        "SigEndIdx": -1, "ParamNames": []})
        allowed = set(top_code_keys(plan.get("ExtLines") or [],
                                    plan.get("Prefix") or ""))
    for method in methods:
        body = list(method.get("BodyLines") or [])
        source_map = None
        if plan.get("Kind") == "control":
            projection = source_projection(body)
            body = projection["Desired"]
            source_map = projection["Source"]
        issues = []
        convert_bsl_code(body, attrs=plan.get("Globals") or {},
                         params=method.get("ParamNames") or [],
                         ambiguous=ambiguous, issues=issues)
        for issue in issues:
            offset = "\n".join(body).count("\n", 0, issue["Token"]["Start"])
            if allowed is not None and offset not in allowed:
                continue
            if source_map is not None and 0 <= offset < len(source_map):
                offset = source_map[offset]
            return {"Method": method, "Issue": issue, "Offset": offset}
    return None


def bsl_manual_details(plan, problem):
    """Port of Get-BslManualDetails: the human lines of a blocked method."""
    method = problem["Method"]
    issue = problem["Issue"]
    offset = problem["Offset"]
    body = method.get("BodyLines") or []
    line = method.get("SigEndIdx", -1) + 2 + offset
    origin = "from: extension %s:%d" % (plan.get("Rel", ""), line)
    if issue.get("Status") == "WAITING":
        return [origin,
                "next: transfer the dependency, then re-run -Mode transfer"]
    code = (body[offset] if 0 <= offset < len(body) else "").strip()
    return [origin, "code: %s" % code, "rename: %s" % issue.get("Rename", ""),
            "next: resolve the handler context in the extension, or copy the "
            "complete method and verify its handler by hand; then re-run "
            "-Mode transfer"]


def top_code_keys(lines, prefix, methods=None, attrs=None, globals_map=None):
    converted = convert_bsl_code(lines, methods, attrs, globals_map) \
        if (methods or attrs or globals_map) else lines
    keys = code_keys(code_only(converted, keep_strings=True), prefix)
    layout = module_layout(lines)
    indexes = sorted([v["Idx"] for v in layout["Vars"]] + layout["Statements"])
    return {str(index): keys[index] for index in indexes if index < len(keys)}


def module_statements(lines, layout, keys):
    parts, scopes = [], []
    depth, paren, last_scope = 0, 0, None
    result = []
    for index in layout["Statements"]:
        scope = method_condition_key(method_conditions(
            enclosing_chain(lines, index, "en")))
        for match in re.finditer(r'\w+|[^\s]', keys.get(index, "")):
            token = match.group(0).lower()
            if token in ("(", "["):
                paren += 1
            elif token in (")", "]"):
                paren -= 1
            if paren == 0:
                if token in ("if", "если", "try", "попытка", "for", "для",
                             "while", "пока"):
                    depth += 1
                elif token in ("endif", "конецесли", "endtry", "конецпопытки",
                               "enddo", "конеццикла"):
                    depth -= 1
            if token == ";" and paren == 0 and depth == 0:
                if parts:
                    result.append({"Text": " ".join(parts), "Scope": "\0".join(scopes)})
                parts, scopes, last_scope = [], [], None
            else:
                if not parts or last_scope != scope:
                    scopes.append("%d:%s" % (len(parts), scope))
                    last_scope = scope
                parts.append(token)
    if parts:
        result.append({"Text": " ".join(parts), "Scope": "\0".join(scopes)})
    return result


def module_statement_match(ext_lines, ext_layout, ext_keys, cfg_lines, cfg_layout,
                           cfg_keys):
    wanted = module_statements(ext_lines, ext_layout, ext_keys)
    separator = re.compile(r' (?:;|then|тогда|do|цикл|else|иначе|except|исключение) ')
    keys = set()
    for item in wanted:
        for fragment in separator.split(item["Text"]):
            if " " in fragment:
                keys.add(fragment)
        keys.add(item["Text"])
    found, any_match = 0, False
    for item in module_statements(cfg_lines, cfg_layout, cfg_keys):
        if item["Text"] in keys:
            any_match = True
        elif not any_match:
            for fragment in separator.split(item["Text"]):
                if " " in fragment and fragment in keys:
                    any_match = True
                    break
        if (found < len(wanted) and wanted[found]["Text"] == item["Text"]
                and wanted[found]["Scope"] == item["Scope"]):
            found += 1
    return {"Found": found, "Total": len(wanted), "Any": any_match}


def has_procedure(lines, name):
    """True when the module declares a procedure/function with this name.
    Uses the lexical scanner, so comments and strings cannot fake a declaration."""
    _all, significant = lexical_spans(lines)
    wanted = (name or "").lower()
    for index, token in enumerate(significant):
        if token["Kind"] != "word":
            continue
        if token["Value"].lower() not in (KW["ru"]["Proc"].lower(),
                                          KW["ru"]["Func"].lower(),
                                          KW["en"]["Proc"].lower(),
                                          KW["en"]["Func"].lower()):
            continue
        nxt = index + 1
        if nxt >= len(significant) or significant[nxt]["Kind"] != "word":
            continue
        if significant[nxt]["Value"].lower() != wanted:
            continue
        if nxt + 1 < len(significant) and significant[nxt + 1]["Value"] == "(":
            return True
    return False


def read_bsl_lines(path, journal=None, root=None):
    if not path:
        return None
    if journal is not None:
        import _cfe_transfer_bsl_context as bsl_context
        if root is None:
            raise bsl_context.ContextError(
                "bsl read root is required: %s" % path)
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
        safe = bsl_context._safe_path(root, *rel.split(os.sep))
        data = journal.read_bytes(safe)
        if data is None:
            return None
        try:
            return data.decode("utf-8-sig").splitlines()
        except UnicodeDecodeError as exc:
            raise bsl_context.ContextError(
                "module cannot be decoded: %s (%s)" % (path, exc))
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            return handle.read().splitlines()
    except (OSError, UnicodeDecodeError):
        # A module that cannot be read yields no lines; the caller decides whether
        # that is "absent" or a fail-closed MANUAL report.
        return None


def read_bsl_module(path):
    """Read a BSL module with an explicit state.

    ``('absent'|'ok'|'unreadable', lines, error)``: only ``FileNotFoundError`` is
    an absent module. An existing module that cannot be opened or decoded is
    ``unreadable`` and must become MANUAL, never silently "not there".
    """
    if not path:
        return "absent", [], ""
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            return "ok", handle.read().splitlines(), ""
    except FileNotFoundError:
        return "absent", [], ""
    except (OSError, UnicodeDecodeError) as exc:
        return "unreadable", [], "%s: %s" % (type(exc).__name__, exc)
