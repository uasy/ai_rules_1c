#!/usr/bin/env python3
# cfe-transfer — form handler BSL writer.
# Canonical port of Read-BslFile / Write-BslFile, Get-CodeOnly, body shape,
# local/assigned names, Знач checks, Get-InterceptOps and Get-InterceptBody for
# &Перед / &После / &Вместо. Interceptor bodies are converted with the lexical
# Convert-BslCode maps (own methods, form attributes, module variables, renamed
# parameters); an unresolved conversion issue refuses the whole write instead of
# inserting raw names. Batch interceptors of one configuration method are grouped
# and applied once on the original body, ranked as the canonical function does.
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.

import hashlib
import os
import re

from _cfe_transfer_bsl import (enclosing_chain, get_method_safe,
                               lexical_spans, method_conditions,
                               module_layout, protect_parameter_members,
                               read_bsl_module, remove_prefix,
                               split_top_level)


class FormBslError(Exception):
    pass


class BslFile:
    """Read-BslFile: bytes format (BOM, EOL, final newline) plus lines."""

    def __init__(self, path, bom, eol, final, lines, data):
        self.path = path
        self.bom = bom
        self.eol = eol
        self.final = final
        self.lines = lines
        self.data = data
        self.digest = hashlib.sha256(data).hexdigest()

    @classmethod
    def empty(cls, path, eol="\n"):
        return cls(path, False, eol, True, [], b"")

    @classmethod
    def from_bytes(cls, path, data):
        """Parse already-captured bytes; the single place BOM/EOL/lines are derived."""
        bom = data.startswith(b"\xef\xbb\xbf")
        try:
            text = data[3:].decode("utf-8") if bom else data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise FormBslError("module is not UTF-8: %s (%s)" % (path, exc))
        if "\r\n" in text:
            eol = "\r\n"
        elif "\n" in text:
            eol = "\n"
        else:
            eol = "\r\n"
        final = text.endswith("\n") or text.endswith("\r")
        lines = [] if text == "" else re.split(r"\r\n|\n|\r", text)
        if final and lines:
            lines = lines[:-1]
        return cls(path, bom, eol, final, lines, data)

    @classmethod
    def read_optional(cls, path, journal, root=None):
        """Bytes of a known module path: None when the journal recorded absence."""
        if journal is None:
            raise FormBslError("journal is required for %s" % path)
        if root is None:
            raise FormBslError(
                "root is required for journaled module reads: %s" % path)
        import _cfe_transfer_bsl_context as bsl_context
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
        try:
            safe = bsl_context._safe_path(root, *rel.split(os.sep))
            data = journal.read_bytes(safe)
        except (bsl_context.ContextError, OSError) as exc:
            raise FormBslError("module cannot be read: %s (%s)" % (path, exc))
        if data is None:
            return None
        return cls.from_bytes(path, data)

    @classmethod
    def read(cls, path, journal=None, root=None):
        if journal is not None:
            parsed = cls.read_optional(path, journal, root)
            if parsed is None:
                raise FormBslError("module cannot be read: %s" % path)
            return parsed
        try:
            with open(path, "rb") as handle:
                data = handle.read()
        except OSError as exc:
            raise FormBslError("module cannot be read: %s (%s)"
                               % (path, type(exc).__name__))
        return cls.from_bytes(path, data)

    def render(self, lines):
        """Write-BslFile: join with the file's EOL, restore final newline and BOM."""
        text = self.eol.join(lines)
        if self.final:
            text += self.eol
        return (b"\xef\xbb\xbf" if self.bom else b"") + text.encode("utf-8")


def _code_only(lines, keep_strings=False):
    text = "\n".join(lines)
    spans, _significant = lexical_spans(lines)
    out = []
    position = 0
    for token in spans:
        out.append(text[position:token["Start"]])
        if token["Kind"] == "comment":
            pass
        elif token["Kind"] in ("string", "fragment"):
            if keep_strings:
                out.append(token["Value"])
            else:
                out.append('"' + "\n" * token["Value"].count("\n"))
                if token["Value"].endswith('"') and len(token["Value"]) >= 2:
                    out[-1] += '"'
        else:
            out.append(token["Value"])
        position = token["Start"] + token["Length"]
    out.append(text[position:])
    return "".join(out).split("\n")


def test_empty_body(lines):
    return "".join(_code_only(lines)).strip() == ""


def _word_set(code):
    return {match.lower() for line in code for match in re.findall(r"\w+", line)}


def _trimmed(lines):
    start, end = 0, len(lines) - 1
    while start <= end and not lines[start].strip():
        start += 1
    while end >= start and not lines[end].strip():
        end -= 1
    return [] if start > end else lines[start:end + 1]


def _var_end(lines, code):
    end = -1
    for index, line in enumerate(code):
        text = line.strip()
        if not text:
            continue
        if re.match(r"(?i)^\s*(?:Перем|Var)(?!\w)", text):
            end = index
            continue
        break
    return end


def _indent(line):
    match = re.match(r"^(\s*)", line or "")
    return match.group(1) if match else ""


def _framed(lines, frame):
    lines = list(lines)
    first = next((line for line in lines if line.strip()), "")
    indent = _indent(first)
    out = []
    if frame.get("Begin"):
        out.append(indent + frame["Begin"])
    out.extend(lines)
    if frame.get("End"):
        out.append(indent + frame["End"])
    return out


def _removed(lines, frame, deletion):
    if deletion != "comment":
        return []
    return _framed(["//" + line for line in lines], frame)


OPEN_RE = re.compile(r"(?i)(?<![\w.])(?:Если|If|Для|For|Пока|While|Попытка|Try)(?!\w)")
CLOSE_RE = re.compile(r"(?i)(?<![\w.])(?:КонецЕсли|EndIf|КонецЦикла|EndDo|"
                      r"КонецПопытки|EndTry)(?!\w)")
RET_RE = re.compile(r"(?i)(?<![\w.])(?:Возврат|Return)(?!\w)")
PROCEED_RE = re.compile(r"(?i)(?<![\w.])(?:ПродолжитьВызов|ProceedWithCall)\s*\(")
VAR_RE = re.compile(r"(?i)^\s*(?:Перем|Var)(?!\w)")
BARE_RET_RE = re.compile(r"(?i)^(?:Возврат|Return)\s*;?$")
VAL_RE = re.compile(r"(?i)^\s*(?:Знач|Val)\s")


def _body_shape(code):
    depth = []
    ret = []
    in_block = []
    current = 0
    last = -1
    for index, text in enumerate(code):
        depth.append(current)
        opens = len(OPEN_RE.findall(text))
        closes = len(CLOSE_RE.findall(text))
        is_ret = bool(RET_RE.search(text))
        ret.append(is_ret)
        in_block.append(is_ret and (current > 0 or opens > 0))
        current = max(0, current + opens - closes)
        trimmed = text.strip()
        if trimmed and not trimmed.startswith("#"):
            last = index
    term = -1
    if (last >= 0 and ret[last] and not in_block[last]
            and re.match(r"(?i)^(?:Возврат|Return)(?!\w)[^;]*;?$", code[last].strip())):
        term = last
    return {"Ret": ret, "InBlock": in_block, "Depth": depth, "Last": last,
            "Term": term}


def _local_names(code, params):
    skip = {str(param).lower() for param in (params or [])}
    result = {}

    def add(name):
        if name and name.lower() not in skip and name.lower() not in result:
            result[name.lower()] = name

    for line in code:
        for part in re.split(r"(?i);|(?<![\w.])(?:Тогда|Иначе|Цикл|Попытка|"
                             r"Исключение|Then|Else|Do|Try|Except)(?!\w)", line):
            match = re.match(r"^\s*([\w]+)\s*=", part)
            if match:
                add(match.group(1))
            match = re.match(r"(?i)^\s*(?:Для\s+Каждого|For\s+Each)\s+([\w]+)", part)
            if match:
                add(match.group(1))
            else:
                match = re.match(r"(?i)^\s*(?:Для|For)\s+([\w]+)\s*=", part)
                if match:
                    add(match.group(1))
        match = re.match(r"(?i)^\s*(?:Перем|Var)(?!\w)\s+([^;]*)", line)
        if match:
            for value in match.group(1).split(","):
                add((value.strip().split() or [""])[0])
    return result


def _assigned_names(code):
    result = set()
    for line in code:
        for part in re.split(r"(?i);|(?<![\w.])(?:Тогда|Иначе|Цикл|Попытка|"
                             r"Исключение|Then|Else|Do|Try|Except)(?!\w)", line):
            match = re.match(r"^\s*([\w]+)\s*=", part)
            if match:
                result.add(match.group(1).lower())
            match = re.match(r"(?i)^\s*(?:Для\s+Каждого|For\s+Each)\s+([\w]+)", part)
            if match:
                result.add(match.group(1).lower())
            else:
                match = re.match(r"(?i)^\s*(?:Для|For)\s+([\w]+)\s*=", part)
                if match:
                    result.add(match.group(1).lower())
    return result


def _val_flags(params_text):
    if not (params_text or "").strip():
        return []
    return [bool(VAL_RE.match(part)) for part in split_top_level(params_text)]


def _call_written_names(code, names, params, resolver):
    """Conservative Get-CallWrittenNames: only a resolvable callee can prove Знач."""
    if not names:
        return set()
    _all, significant = lexical_spans(code)
    locals_ = _local_names(code, params)
    written = set()
    skip = {"если", "if", "иначеесли", "elsif", "пока", "while", "возврат",
            "return", "и", "and", "или", "or", "не", "not", "по", "to", "из",
            "in", "вызватьисключение", "raise", "ждать", "await"}
    for index, token in enumerate(significant):
        if token["Kind"] != "word" or token["Value"].lower() in skip:
            continue
        if index + 1 >= len(significant) or significant[index + 1]["Value"] != "(":
            continue
        args = _arguments(significant, index + 1)
        values = {}
        for position, part in enumerate(args):
            while len(part) > 2 and significant[part[0]]["Value"] == "(" \
                    and significant[part[-1]]["Value"] == ")":
                part = part[1:-1]
            if len(part) != 1:
                continue
            value = significant[part[0]]["Value"].lower()
            if value in names:
                values[position] = value
        if not values:
            continue
        qualified = index > 0 and significant[index - 1]["Value"] == "."
        receiver = None
        if qualified and index >= 2 and significant[index - 2]["Kind"] == "word" \
                and (index < 3 or significant[index - 3]["Value"] != "."):
            receiver = significant[index - 2]["Value"]
            if receiver in (params or ()) or receiver.lower() in locals_:
                receiver = None
        targets = resolver(token["Value"], receiver)
        if not targets:
            written.update(values.values())
            continue
        for position, value in values.items():
            if any(position >= len(flags_) or not flags_[position]
                   for flags_ in targets):
                written.add(value)
    return written


def _arguments(tokens, open_index):
    depth = 0
    current = []
    result = []
    for index in range(open_index, len(tokens)):
        value = tokens[index]["Value"]
        if value in ("(", "["):
            depth += 1
        elif value in (")", "]"):
            depth -= 1
            if depth == 0:
                if current:
                    result.append(current)
                return result
        if depth >= 1 and index > open_index:
            if value == "," and depth == 1:
                result.append(current)
                current = []
            else:
                current.append(index)
    return result


def _intercept_ops(ext_m, cfg_m, kind, frame, deletion, convert):
    """Get-InterceptOps: edits that put one interceptor into the original body."""
    if bool(ext_m.get("IsAsync")) != bool(cfg_m.get("IsAsync")):
        return {"Why": "Async differs between the handler and the original"}
    ext_params = list(ext_m.get("ParamNames") or [])
    cfg_params = list(cfg_m.get("ParamNames") or [])
    if len(ext_params) != len(cfg_params):
        return {"Why": "parameters differ from the original's"}
    ext_val = _val_flags(ext_m.get("ParamsText") or "")
    cfg_val = _val_flags(cfg_m.get("ParamsText") or "")
    if ext_val != cfg_val:
        return {"Why": "the interceptor never applied: Val differs from the original's"}
    val_names = {cfg_params[i].lower() for i in range(len(cfg_params)) if cfg_val[i]}
    renames = {}
    for index, name in enumerate(ext_params):
        if name != cfg_params[index]:
            renames[name.lower()] = cfg_params[index]
    handler = convert(ext_m.get("BodyLines") or [], renames, cfg_params)
    original = list(cfg_m.get("BodyLines") or [])
    handler_code = _code_only(handler)
    original_code = _code_only(original)
    handler_shape = _body_shape(handler_code)
    original_shape = _body_shape(original_code)
    original_var_end = _var_end(original, original_code)

    def clash():
        handler_locals = _local_names(handler_code, cfg_params)
        original_locals = _local_names(original_code, cfg_params)
        handler_words = _word_set(handler_code)
        original_words = _word_set(original_code)
        names = [handler_locals[key] for key in handler_locals if key in original_words]
        names += [original_locals[key] for key in original_locals if key in handler_words]
        unique = []
        for name in names:
            if name not in unique:
                unique.append(name)
        if unique:
            return "variable %s is in both the handler and the original" % ", ".join(unique)
        return None

    def early_original():
        return any(original_shape["Ret"][i] and not (i == original_shape["Term"]
                                                     and BARE_RET_RE.match(original_code[i].strip()))
                   for i in range(len(original)))

    def original_tail():
        end = original_shape["Term"] if original_shape["Term"] >= 0 and \
            BARE_RET_RE.match(original_code[original_shape["Term"]].strip()) else len(original)
        for index in range(end - 1, -1, -1):
            if original[index].strip():
                return index
        return original_var_end

    def split(start, end, drop_term):
        variables, code = [], []
        for index in range(start, end + 1):
            if drop_term and index == handler_shape["Term"] and \
                    BARE_RET_RE.match(handler_code[index].strip()):
                continue
            if VAR_RE.match(handler_code[index]):
                variables.append(handler[index])
            else:
                code.append(handler[index])
        return {"Vars": variables, "Code": _trimmed(code)}

    def val_check(side, start):
        if side == "handler":
            assigned = _assigned_names(handler_code)
            names = [name for name in cfg_params if name.lower() in val_names
                     and name.lower() in assigned]
            if names:
                return ("the handler changes Val parameter %s: the original did not see it"
                        % ", ".join(names))
            written = _call_written_names(handler_code, val_names, cfg_params,
                                          resolve_call)
            names = [name for name in cfg_params if name.lower() in written]
            if names:
                return ("the handler may change Val parameter %s through a call"
                        % ", ".join(names))
        else:
            assigned = _assigned_names(original_code)
            words = _word_set(handler_code[start:])
            names = [name for name in cfg_params if name.lower() in val_names
                     and name.lower() in assigned and name.lower() in words]
            if names:
                return ("the original changes Val parameter %s: the handler did not see it"
                        % ", ".join(names))
            read_val = [name for name in cfg_params if name.lower() in val_names
                        and name.lower() in words]
            written = _call_written_names(original_code, {n.lower() for n in read_val},
                                          cfg_params, resolve_call)
            names = [name for name in cfg_params if name.lower() in written]
            if names:
                return ("the original may change Val parameter %s through a call"
                        % ", ".join(names))
        return None

    def resolve_call(name, receiver):
        if receiver is not None:
            return []
        methods = []
        for lines in (cfg_m.get("ModuleLines"), ext_m.get("ModuleLines")):
            method = get_method_safe(lines, name) if lines else None
            if method is not None:
                methods.append(_val_flags(method.get("ParamsText") or ""))
        return methods

    ops = []

    def put(after, part, rank):
        if part["Vars"]:
            ops.append({"Kind": "insert", "After": original_var_end,
                        "Lines": _framed(part["Vars"], frame), "Rank": 0})
        if part["Code"]:
            ops.append({"Kind": "insert", "After": after,
                        "Lines": _framed(part["Code"], frame), "Rank": rank})

    last = len(handler) - 1
    if kind in ("Перед", "После"):
        if cfg_m.get("IsFunction"):
            return {"Why": "a function cannot have &Перед/&После"}
        why = clash()
        if why:
            return {"Why": why}
        if kind == "Перед":
            for index in range(last + 1):
                if handler_shape["Ret"][index] and not (
                        index == handler_shape["Term"]
                        and BARE_RET_RE.match(handler_code[index].strip())):
                    return {"Why": "Возврат in the handler would skip the original"}
            why = val_check("handler", 0)
            if why:
                return {"Why": why}
            put(original_var_end, split(0, last, True), 1)
            return {"Ops": ops}
        if early_original():
            return {"Why": "the original returns early: the code after it would be skipped"}
        why = val_check("original", 0)
        if why:
            return {"Why": why}
        put(original_tail(), split(0, last, True), 2)
        return {"Ops": ops}
    calls = [index for index in range(last + 1) if PROCEED_RE.search(handler_code[index])]
    if not calls:
        new = _framed(_trimmed(handler), frame)
        removed = _removed(original, frame, deletion)
        if original:
            ops.append({"Kind": "replace", "Start": 0, "End": len(original) - 1,
                        "Lines": removed + new, "Rank": 1})
        else:
            ops.append({"Kind": "insert", "After": -1, "Lines": new, "Rank": 1})
        return {"Ops": ops}
    if len(calls) > 1:
        return {"Why": "ProceedWithCall is called more than once"}
    call = calls[0]
    if handler_shape["Depth"][call] > 0 or OPEN_RE.search(handler_code[call]):
        return {"Why": "ProceedWithCall sits inside a block"}
    text = handler_code[call].strip()
    match = re.match(r"(?i)^(?:ПродолжитьВызов|ProceedWithCall)\s*\((.*)\)\s*;?$", text)
    call_kind, var, arg_text = "call", None, None
    if match:
        arg_text = match.group(1)
    else:
        match = re.match(r"(?i)^([\w]+)\s*=\s*(?:ПродолжитьВызов|ProceedWithCall)"
                         r"\s*\((.*)\)\s*;?$", text)
        if match:
            call_kind, var, arg_text = "assign", match.group(1), match.group(2)
        else:
            match = re.match(r"(?i)^(?:Возврат|Return)\s+"
                             r"(?:ПродолжитьВызов|ProceedWithCall)\s*\((.*)\)\s*;?$",
                             text)
            if match:
                call_kind, arg_text = "return", match.group(1)
            else:
                return {"Why": "ProceedWithCall is part of an expression"}
    given = [part.strip().lower() for part in split_top_level(arg_text)
             if part.strip()]
    if given != [parameter.lower() for parameter in cfg_params]:
        return {"Why": "ProceedWithCall gets other arguments than the parameters"}
    why = clash()
    if why:
        return {"Why": why}
    why = val_check("original", call + 1)
    if why:
        return {"Why": why}
    before = split(0, call - 1, False)
    after = split(call + 1, last, call_kind == "call")
    if call_kind == "call":
        if cfg_m.get("IsFunction"):
            return {"Why": "the result of ProceedWithCall is not used"}
        if after["Code"] and early_original():
            return {"Why": "the original returns early: the code after it would be skipped"}
        put(original_var_end, before, 1)
        put(original_tail(), after, 2)
        return {"Ops": ops}
    if not cfg_m.get("IsFunction"):
        return {"Why": "ProceedWithCall of a procedure gives no value"}
    if call_kind == "return":
        if after["Code"]:
            return {"Why": "the code after Return ProceedWithCall is never reached"}
        put(original_var_end, before, 1)
        put(original_var_end, {"Vars": after["Vars"], "Code": []}, 0)
        return {"Ops": ops}
    rets = [index for index in range(len(original)) if original_shape["Ret"][index]]
    term = original_shape["Term"]
    raw = _code_only([original[term]], keep_strings=True)[0].strip() if term >= 0 else ""
    match = re.match(r"(?i)^(?:Возврат|Return)\s+(.+?)\s*;?$", raw)
    if len(rets) != 1 or term < 0 or not match:
        return {"Why": "the original returns other than by one Возврат at its end"}
    expression = match.group(1)
    put(original_var_end, before, 1)
    put(original_var_end, {"Vars": after["Vars"], "Code": []}, 0)
    set_lines = _framed(["%s%s = %s;" % (_indent(original[term]), var, expression)]
                        + after["Code"], frame)
    removed = _removed([original[term]], frame, deletion)
    ops.append({"Kind": "replace", "Start": term, "End": term,
                "Lines": removed + set_lines, "Rank": 2})
    return {"Ops": ops}


def intercept_body(body, ops):
    """Get-InterceptBody: inserts after an index and range replacements applied."""
    inserts = {}
    replacements = {}
    ordered = sorted(enumerate(ops), key=lambda pair: (int(pair[1]["Rank"]),
                                                       pair[0]))
    for _index, op in ordered:
        if op["Kind"] == "insert":
            inserts.setdefault(int(op["After"]), []).append(op)
        else:
            replacements[int(op["Start"])] = op
    out = []
    for op in inserts.get(-1, []):
        out.extend(op["Lines"])
    index = 0
    while index < len(body):
        if index in replacements:
            op = replacements[index]
            out.extend(op["Lines"])
            for position in range(op["Start"], op["End"] + 1):
                for extra in inserts.get(position, []):
                    out.extend(extra["Lines"])
            index = op["End"] + 1
            continue
        out.append(body[index])
        for extra in inserts.get(index, []):
            out.extend(extra["Lines"])
        index += 1
    return out


def _expand_template(template):
    if not template:
        return None
    text = str(template)
    if not text.lstrip().startswith("//"):
        text = "// " + text
    return text


def frame_from_settings(settings):
    comment = settings.get("InsertComment")
    if not isinstance(comment, dict):
        return {"Begin": None, "End": None}
    return {"Begin": _expand_template(comment.get("begin")),
            "End": _expand_template(comment.get("end"))}


def _method_block(ext_lines, method, frame, convert, renames, params):
    start = method["DeclIdx"]
    if start >= 1 and ext_lines[start - 1].strip().startswith("&"):
        start -= 1
    while start >= 1 and ext_lines[start - 1].strip().startswith("//"):
        start -= 1
    source = ext_lines[start:method["BodyEndIdx"] + 1]
    converted = convert(source, renames, params)
    out = []
    if frame.get("Begin"):
        out.append(frame["Begin"])
    out.extend(converted)
    if frame.get("End"):
        out[-1] = out[-1] + " " + frame["End"]
    return out


def _insert_method(cfg_lines, block):
    if cfg_lines and cfg_lines[-1].strip():
        cfg_lines.append("")
    cfg_lines.extend(block)


CALLBACK_APIS = re.compile(
    r"(?i)(ОписаниеОповещения|CallbackDescription|NotifyDescription|"
    r"ОбработчикОжидания|IdleHandler|УстановитьДействие|SetAction|"
    r"РеквизитФормыВЗначение|FormAttributeToValue)\s*\(")


def _refuse_callback_literals(lines, methods, attrs):
    """Without a catalog a literal callback name cannot be proven convertible."""
    for line in lines:
        if not CALLBACK_APIS.search(line):
            continue
        for literal in re.findall(r'"((?:[^"]|"")*)"', line):
            value = literal.replace('""', '"')
            key = value.lower()
            target = methods.get(key) or attrs.get(key)
            if target is not None and str(target).lower() != key:
                raise FormBslError(
                    "unsupported callback reference %r: no module catalog was "
                    "built" % value)


def _convert_factory(ext_module_path, cfg_module_path, prefix, methods, attrs,
                     ext_dir=None, cfg_dir=None, dev_prefixes=(),
                     settings=None, journal=None, planned_predefined=None):
    import _cfe_transfer_bsl_context as bsl_context
    ext_root = ext_dir or _module_root(ext_module_path)
    cfg_root = cfg_dir or _module_root(cfg_module_path)
    catalog = None
    ctx = None
    if ext_root and cfg_root:
        try:
            catalog = bsl_context.build_catalog(
                ext_root, cfg_root, prefix, dev_prefixes,
                planned_predefined=planned_predefined)
        except bsl_context.ContextError as exc:
            raise FormBslError("BSL context cannot be built: %s" % exc)
        rel = os.path.relpath(os.path.abspath(ext_module_path),
                              os.path.abspath(ext_root)).replace(os.sep, "/")
        ctx = catalog["Contexts"].get(rel.lower())
        if ctx is not None:
            ctx["Methods"].update({str(k).lower(): v for k, v in methods.items()})
            ctx["Attrs"].update({str(k).lower(): v for k, v in attrs.items()})
            catalog["Contexts"][rel.lower()] = ctx

    def convert(lines, renames, params):
        body = list(lines)
        if renames:
            pattern = re.compile(r"(?<![\w.])(%s)(?![\w])"
                                 % "|".join(re.escape(name) for name in renames),
                                 re.IGNORECASE)
            body = [pattern.sub(
                lambda match: renames.get(match.group(1).lower(), match.group(1)),
                line) for line in body]
        if ctx is not None and catalog is not None:
            result = bsl_context.convert(body, ctx, catalog, params,
                                         journal=journal)
            if result["Issues"]:
                issue = result["Issues"][0]
                raise FormBslError("conversion issue: %s (%s)"
                                   % (issue.get("Rename"), issue.get("Reason")))
            return protect_parameter_members(result["Lines"], params)
        _refuse_callback_literals(body, methods, attrs)
        from _cfe_transfer_bsl import convert_bsl_code
        issues = []
        converted = convert_bsl_code(body, methods=methods, attrs=attrs,
                                     params=params, issues=issues)
        if issues:
            issue = issues[0]
            raise FormBslError("conversion issue: %s (%s)"
                               % (issue.get("Rename"), issue.get("Reason")))
        return protect_parameter_members(converted, params)

    return convert


def _module_root(path):
    current = os.path.dirname(os.path.abspath(path))
    for _ in range(10):
        if os.path.isfile(os.path.join(current, "Configuration.xml")):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return None


def module_lang(lines):
    """Get-ModuleLang: the first region or method declaration decides."""
    for line in lines:
        if re.match(r"^\s*(?:#Область|Процедура|Функция)(?!\w)", line):
            return "ru"
        if re.match(r"^\s*(?:#Region|Procedure|Function)(?!\w)", line):
            return "en"
    return "ru"


def _regions(lines):
    stack, result = [], []
    for index, line in enumerate(lines):
        match = re.match(r"(?i)^\s*#(?:Область|Region)\s+(\S+)", line)
        if match:
            stack.append({"Name": match.group(1), "Start": index, "End": -1})
        elif re.match(r"(?i)^\s*#(?:КонецОбласти|EndRegion)(?!\w)", line):
            if stack:
                region = stack.pop()
                region["End"] = index
                result.append(region)
    return result


NOTIFY_RE = re.compile(
    r"(?i)(?:Новый|New)\s+(?:ОписаниеОповещения|NotifyDescription|"
    r"CallbackDescription)\s*\(\s*\"([\w]+)\"")
OBJECT_EVENTS = (
    "ПередЗаписью", "ПриЗаписи", "ОбработкаЗаполнения",
    "ОбработкаПроверкиЗаполнения", "ПриКопировании", "ПередУдалением",
    "ОбработкаПроведения", "ОбработкаУдаленияПроведения",
    "ПриУстановкеНовогоКода", "ПриУстановкеНовогоНомера",
    "ОбработкаПолученияДанныхВыбора", "ОбработкаПолученияФормы",
    "ОбработкаПолученияПредставления",
    "ОбработкаПолученияПолейПредставления", "ПриКомпоновкеРезультата",
    "BeforeWrite", "OnWrite", "Filling", "FillCheckProcessing", "OnCopy",
    "BeforeDelete", "Posting", "UndoPosting", "OnSetNewCode",
    "OnSetNewNumber", "ChoiceDataGetProcessing", "FormGetProcessing",
    "PresentationGetProcessing", "PresentationFieldsGetProcessing",
    "OnComposeResult",
)
_OBJECT_EVENTS_CI = {name.lower() for name in OBJECT_EVENTS}


def _method_role(name, kind, bindings, notify_names):
    key = name.lower()
    if kind == "form" and key in bindings:
        return bindings[key]
    if kind == "form" and key in notify_names:
        return {"role": "notifications", "table": ""}
    if kind == "object" and name.lower() in _OBJECT_EVENTS_CI:
        return {"role": "objectEvents", "table": ""}
    if kind != "form":
        return {"role": "api", "table": ""}
    return {"role": "service", "table": ""}


PREPROCESSOR_WORDS = {
    "не": "not", "и": "and", "или": "or", "клиент": "client",
    "сервер": "server", "наклиенте": "atclient", "насервере": "atserver",
    "внешнеесоединение": "externalconnection", "тонкийклиент": "thinclient",
    "вебклиент": "webclient", "мобильныйклиент": "mobileclient",
    "толстыйклиентобычноеприложение": "thickclientordinaryapplication",
    "толстыйклиентуправляемоеприложение": "thickclientmanagedapplication",
    "мобильноеприложениеклиент": "mobileappclient",
    "мобильноеприложениесервер": "mobileappserver",
    "мобильныйавтономныйсервер": "mobilestandaloneserver",
}


def condition_key(conditions):
    """Get-MethodConditionKey: language-independent key of preprocessor conditions."""
    keys = []
    for condition in conditions or ():
        tokens = []
        for match in re.finditer(r"\w+|[^\s]", condition):
            word = match.group(0).lower()
            tokens.append(PREPROCESSOR_WORDS.get(word, word))
        keys.append(" ".join(tokens))
    return "\n".join(keys)


def module_tail(lines):
    """Get-ModuleTail: the module end, or before the #Иначе of a whole-module wrapper."""
    count = len(lines)

    def skip(text):
        text = text.strip()
        return text == "" or text.startswith("//")

    index = count - 1
    while index >= 0 and skip(lines[index]):
        index -= 1
    if index < 0 or not re.match(r"(?i)^\s*#\s*(?:КонецЕсли|EndIf)(?!\w)", lines[index]):
        return count
    depth, other = 0, -1
    for position in range(index, -1, -1):
        text = lines[position]
        if re.match(r"(?i)^\s*#\s*(?:КонецЕсли|EndIf)(?!\w)", text):
            depth += 1
        elif re.match(r"(?i)^\s*#\s*(?:Если|If)(?!\w)", text):
            depth -= 1
            if depth > 0:
                continue
            for before in range(position):
                if not skip(lines[before]):
                    return count
            return other if other >= 0 else index
        elif depth == 1 and re.match(
                r"(?i)^\s*#\s*(?:Иначе|ИначеЕсли|Else|ElsIf)(?!\w)", text):
            other = position
    return count


def module_end(lines):
    """Get-ModuleEnd: before the module-body statements that follow the last method."""
    tail = module_tail(lines)
    layout = module_layout(lines)
    body = [index for index in layout["Statements"]
            if layout["AfterMethods"] <= index < tail]
    if not body:
        return tail
    start = body[0]
    while start > 0 and re.match(r"^\s*(?://|&)", lines[start - 1]):
        start -= 1
    return start


def resolve_method_conditions(lines, place, method, lang="ru"):
    """Resolve-MethodConditions: a place whose preprocessor guard matches the method's."""
    conditions = method_conditions(method.get("Chain") or [])
    at = module_end(lines) if place.get("Create") else place.get("At", len(lines))
    target = method_conditions(enclosing_chain(lines, at, lang))
    key = condition_key(conditions)
    target_key = condition_key(target)
    if target and target_key != key:
        at = module_end(lines)
        target = method_conditions(enclosing_chain(lines, at, lang))
        target_key = condition_key(target)
        if target and target_key != key:
            layout = module_layout(lines)
            whole_guard = module_tail(lines) < len(lines)
            found = False
            for index in range(at - 1, layout["AfterMethods"] - 1, -1):
                if not re.match(
                        r"(?i)^\s*#\s*(?:Если|If|ИначеЕсли|ElsIf|Иначе|Else)\b",
                        lines[index]):
                    continue
                scope = method_conditions(enclosing_chain(lines, index, lang))
                scope_key = condition_key(scope)
                if (scope and scope_key == key) or (not scope and not whole_guard):
                    at, target_key, found = index, scope_key, True
                    break
            if not found:
                return None
        place = {"At": at, "Region": ""}
    if target_key == key:
        place["Guards"] = []
        place["GuardKey"] = ""
    else:
        place["Guards"] = conditions
        place["GuardKey"] = key
    return place


def join_blocks(blocks, lang="ru"):
    """Join-OwnMethodBlocks: blocks glued with their preprocessor guards."""
    keywords = {"if": "Если" if lang == "ru" else "If",
                "then": "Тогда" if lang == "ru" else "Then",
                "endif": "КонецЕсли" if lang == "ru" else "EndIf"}
    out = []
    previous = None
    for block in blocks:
        same = previous is not None \
            and previous.get("GuardKey", "") == block.get("GuardKey", "")
        if previous is not None and not same:
            for _guard in previous.get("Guards") or ():
                out.append("#" + keywords["endif"])
        if out:
            out.append("")
        if not same:
            for guard in block.get("Guards") or ():
                out.append("#%s %s %s" % (keywords["if"], guard,
                                          keywords["then"]))
            previous = block
        out.extend(block["Lines"])
    if previous is not None:
        for _guard in previous.get("Guards") or ():
            out.append("#" + keywords["endif"])
    return out


def _method_place(cfg_lines, ext_method, role, settings, prefix=""):
    regions = _regions(cfg_lines)
    names = {region["Name"].lower(): region for region in regions}
    table = role.get("table") or ""
    if table:
        table = remove_prefix(table, prefix) if prefix else table

    def resolve(text):
        return str(text).replace("{table}", table).lower()

    service = [resolve(name) for name in
               (settings.get("Regions") or {}).get("service", ())]
    for frame in reversed((ext_method.get("Chain") or [])):
        if frame.get("Kind") != "region":
            continue
        region = names.get((frame.get("Name") or "").lower())
        if region is None:
            continue
        if role["role"] != "service" and (region["Name"].lower() in service):
            break
        return {"At": region["End"], "Region": region["Name"]}
    raw_role = [str(name) for name in
                (settings.get("Regions") or {}).get(role["role"], ())]
    role_names = [str(name).replace("{table}", table) for name in raw_role]
    for name in role_names:
        region = names.get(name.lower())
        if region is not None:
            return {"At": region["End"], "Region": region["Name"]}
    if settings.get("CreateRegions") and role_names:
        return {"Create": role_names[0]}
    for name in service:
        region = names.get(name)
        if region is not None:
            return {"At": region["End"], "Region": region["Name"]}
    return {"At": module_end(cfg_lines), "Region": ""}


def _insert_lines_at(lines, at, block, before=True):
    if before:
        lines[at:at] = block
    else:
        lines[at + 1:at + 1] = block


def apply_module(cfg_module_path, ext_module_path, items, prefix="",
                 settings=None, methods=None, attrs=None, ext_dir=None,
                 cfg_dir=None, dev_prefixes=(), journal=None,
                 planned_predefined=None):
    """Apply module-side form plans; returns new bytes or None. Writes nothing."""
    if journal is not None:
        ext_file = BslFile.read_optional(ext_module_path, journal, ext_dir)
        if ext_file is None:
            raise FormBslError("extension module is missing or unreadable: %s"
                               % ext_module_path)
        cfg_file = BslFile.read_optional(cfg_module_path, journal, cfg_dir)
        if cfg_file is None:
            cfg_file = BslFile.empty(cfg_module_path, ext_file.eol)
    else:
        cfg_state, _cfg_lines, cfg_error = read_bsl_module(cfg_module_path)
        if cfg_state == "unreadable":
            raise FormBslError("config module cannot be read: %s" % cfg_error)
        ext_state, _ext_lines, ext_error = read_bsl_module(ext_module_path)
        if ext_state != "ok":
            raise FormBslError("extension module is missing or unreadable: %s"
                               % (ext_error or ext_module_path))
        ext_file = BslFile.read(ext_module_path)
        if cfg_state == "absent":
            cfg_file = BslFile.empty(cfg_module_path, ext_file.eol)
        else:
            cfg_file = BslFile.read(cfg_module_path)
    settings = settings or {}
    frame = frame_from_settings(settings)
    deletion = settings.get("Deletion") or "comment"
    methods = dict(methods or {})
    attrs = dict(attrs or {})
    convert = _convert_factory(ext_module_path, cfg_module_path, prefix,
                               methods, attrs, ext_dir, cfg_dir, dev_prefixes,
                               settings, journal, planned_predefined)
    intercepts = {}
    inserts = []
    for item in items:
        plan = item.get("Plan") or {}
        kind = plan.get("Kind")
        if kind == "intercept":
            method = plan.get("CfgM")
            if method is None or plan.get("ExtM") is None:
                raise FormBslError("intercept plan has no methods")
            intercepts.setdefault(method["DeclIdx"], []).append(plan)
            continue
        if kind == "event-bind" and plan.get("Handler"):
            inserts.append(plan["Handler"])
        elif kind in ("command", "command-bind"):
            for entry in plan.get("Handlers") or ():
                if entry.get("Handler"):
                    inserts.append(entry["Handler"])
        elif kind == "element":
            for node in plan["Rec"]["Node"].iter():
                if isinstance(node.tag, str) and (node.text or "").strip() \
                        and node.tag.rsplit("}", 1)[-1] in ("Event", "Action"):
                    inserts.append(node.text.strip())
        elif kind == "event-bind":
            raise FormBslError("event-bind plan has no handler")
        elif kind not in ("prop", "formprop", "column", "appearance", "element",
                          "move", "attribute", "parameter", "command",
                          "command-bind"):
            raise FormBslError("unsupported module plan %r" % kind)
    lines = list(cfg_file.lines)
    original_bodies = {}
    for decl_index, plans in sorted(intercepts.items(), reverse=True):
        first = plans[0]["CfgM"]
        base_body = list(first["BodyLines"])
        all_ops = []
        for plan in plans:
            plan["ExtM"].setdefault("ModuleLines", ext_file.lines)
            plan["CfgM"].setdefault("ModuleLines", cfg_file.lines)
            result = _intercept_ops(plan["ExtM"], first, plan["Type"], frame,
                                    deletion, convert)
            if result.get("Why"):
                raise FormBslError("%s: %s" % (plan.get("Label") or "interceptor",
                                               result["Why"]))
            all_ops.extend(result["Ops"])
        original_bodies[decl_index] = base_body
        new_body = intercept_body(base_body, all_ops)
        start = first["SigEndIdx"] + 1
        end = first["BodyEndIdx"]
        lines[start:end] = new_body
    bindings = {}
    ext_form = ext_module_path.replace("Form/Module.bsl", "Form.xml").replace(
        os.sep, "/").replace("/Form/Module.bsl", "/Form.xml")
    if os.path.isfile(ext_form):
        import _cfe_transfer_form as form
        bindings = form.form_bindings(ext_form)
    notify_names = {}
    for line in ext_file.lines:
        for match in NOTIFY_RE.finditer(line):
            notify_names[match.group(1).lower()] = True
    inserts.sort(key=lambda name: name.lower())
    placed = []
    for handler in inserts:
        method = get_method_safe(ext_file.lines, handler)
        if method is None:
            raise FormBslError("handler %s is not found in the extension module"
                               % handler)
        target = remove_prefix(handler, prefix) if prefix else handler
        if get_method_safe(lines, target) is not None:
            continue
        role = _method_role(handler, "form", bindings, notify_names)
        place = _method_place(lines, method, role, settings, prefix)
        place = resolve_method_conditions(lines, place, method,
                                          module_lang(lines))
        if place is None:
            raise FormBslError(
                "handler %s: no compatible preprocessor scope in the "
                "configuration module" % handler)
        block = _method_block(ext_file.lines, method, frame, convert, {},
                              list(method.get("ParamNames") or []))
        placed.append({"Place": place, "Lines": block,
                       "Guards": list(place.get("Guards") or ()),
                       "GuardKey": place.get("GuardKey") or ""})
    groups = {}
    for entry in placed:
        place = entry["Place"]
        key = ("Create", place["Create"]) if place.get("Create") \
            else ("At", int(place.get("At", len(lines))))
        groups.setdefault(key, []).append(entry)
    for key in sorted(groups, key=lambda item: (
            item[1] if isinstance(item[1], int) else len(lines),
            str(item[1])), reverse=True):
        blocks = [{"Lines": entry["Lines"], "Guards": entry["Guards"],
                   "GuardKey": entry["GuardKey"]} for entry in groups[key]]
        joined = join_blocks(blocks, module_lang(lines))
        if key[0] == "Create":
            lang = module_lang(lines)
            begin = "#Область" if lang == "ru" else "#Region"
            end = "#КонецОбласти" if lang == "ru" else "#EndRegion"
            insert = ["", "%s %s" % (begin, key[1]), ""] + joined + [
                "", end]
            at = len(lines)
            if lines and lines[-1].strip():
                insert = [""] + insert
            lines[at:at] = insert
        else:
            at = key[1]
            insert = [""] + joined
            if at < len(lines) and lines[at].strip():
                insert.append("")
            lines[at:at] = insert
    if not intercepts and not placed:
        return None
    return cfg_file.render(lines)
