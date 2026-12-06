#!/usr/bin/env python3
# Private helper of the cfe-borrow port: marker-aware resync of controlled methods
# (&ИзменениеИКонтроль). Shared with cfe-patch-method; kept in one file so the two
# ports cannot drift. Not a public tool.

import re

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

def marker_kind(line):
    """Insert/Delete/EndInsert/EndDelete at the start of a line, else None."""
    for key in ("EndInsert", "EndDelete", "Insert", "Delete"):
        if re.match(r"^\s*#" + kw_alt(key) + r"\b", line, re.IGNORECASE):
            return key
    return None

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

def kw_alt(key):
    """Regex alternation for a keyword in both spellings."""
    return "(?:" + BSL_KEYWORDS["ru"][key] + "|" + BSL_KEYWORDS["en"][key] + ")"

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


DECL_RE = None


def _decl_re():
    global DECL_RE
    if DECL_RE is None:
        DECL_RE = re.compile(r"^\s*(?:" + kw_alt("Async") + r"\s+)?(?:" + kw_alt("Proc")
                             + "|" + kw_alt("Func") + r")\s+([\w]+)\s*\(", re.IGNORECASE)
    return DECL_RE


def _method_span(lines, decl_idx):
    """(end_idx, is_func) of the routine starting at decl_idx, or (None, False)."""
    is_func = bool(re.match(r"^\s*(?:" + kw_alt("Async") + r"\s+)?"
                            + kw_alt("Func") + r"\b", lines[decl_idx], re.IGNORECASE))
    end = re.compile(r"^\s*" + kw_alt("EndFunc" if is_func else "EndProc") + r"\b",
                     re.IGNORECASE)
    for i in range(decl_idx + 1, len(lines)):
        if end.match(lines[i]):
            return i, is_func
    return None, is_func


def resync_module(ext_lines, src_lines):
    """Actualize every &ИзменениеИКонтроль body in an extension module from the new
    source. The extension's inserts/deletes are re-anchored; a block whose anchor
    disappeared is parked with a conflict marker instead of being guessed."""
    stats = {"checked": 0, "applied": 0, "conflicts": 0, "changed": False}
    out = list(ext_lines)
    # Walk backwards so earlier line indices stay valid while editing.
    for idx in range(len(out) - 1, -1, -1):
        m = re.match(r'^\s*&' + kw_alt("Control") + r'\("([^"]+)"\)', out[idx], re.IGNORECASE)
        if not m:
            continue
        name = m.group(1)
        decl_idx = idx + 1
        if decl_idx >= len(out) or not _decl_re().match(out[decl_idx]):
            continue
        end_idx, _is_func = _method_span(out, decl_idx)
        if end_idx is None:
            continue
        stats["checked"] += 1
        src_decl = next((i for i, line in enumerate(src_lines)
                         if _decl_re().match(line) and _decl_re().match(line).group(1).lower() == name.lower()), None)
        if src_decl is None:
            stats["conflicts"] += 1
            stats["changed"] = True
            continue
        src_end, _ = _method_span(src_lines, src_decl)
        if src_end is None:
            continue
        new_body = src_lines[src_decl + 1:src_end]
        marked = out[decl_idx + 1:end_idx]
        parsed = parse_marked_body(marked)
        new_norm = [get_normalized(line) for line in new_body]
        rebuilt = []
        conflict = False
        for op in parsed["Ops"]:
            if op["Kind"] == "delete":
                continue
            before = []
            if op["After"] >= 0:
                before = [get_normalized(x) for x in parsed["V1"][max(0, op["After"] - 2):op["After"] + 1]]
            after = [get_normalized(x) for x in parsed["V1"][op["After"] + 1:op["After"] + 4]]
            k = resolve_insertion_point(new_norm, before, after)
            if k is None:
                # The vendor line the block hung on may be gone: keep only the
                # neighbouring lines that still exist and retry, nearest first.
                alive = [x for x in before if x in new_norm]
                for w in range(len(alive), 0, -1):
                    k = resolve_insertion_point(new_norm, alive[-w:], after)
                    if k is not None:
                        break
            if k is None and after:
                for w in range(len(after) - 1, 0, -1):
                    k = resolve_insertion_point(new_norm, before, after[:w])
                    if k is not None:
                        break
            if k is None and not before and not after:
                k = len(new_norm) - 1 if new_norm else None
            payload = [get_normalized(line) for line in op["Lines"] if test_significant(get_normalized(line))]
            if payload:
                proj = get_significant_projection(new_norm)
                if k is None or not test_run_at(proj["Sig"], payload,
                                                len([x for x in proj["Map"] if x <= k])):
                    if k is None:
                        conflict = True
                        rebuilt.append({"park": op})
                        continue
            rebuilt.append({"op": op, "at": k})
        if conflict:
            stats["conflicts"] += 1
        body = []
        for item in rebuilt:
            if "park" in item:
                op = item["park"]
                new_norm_body = [get_normalized(x) for x in body] if body else []
                body.append("\t// [РЕСИНК-КОНФЛИКТ] блок не привязался — перенесите вручную")
                body.append(op.get("Open") or "#Вставка")
                body.extend(op["Lines"])
                body.append(op.get("Close") or "#КонецВставки")
                continue
            op, at = item["op"], item["at"]
            payload = [op.get("Open") or "#Вставка"] + op["Lines"] + [op.get("Close") or "#КонецВставки"]
            if at is None:
                body.extend(payload)
                continue
            # Insert after the resolved anchor line in the new body.
            pos = at + 1
            if pos > len(body):
                pos = len(body)
            body[pos:pos] = payload
        new_block = new_body
        insertions = [it for it in rebuilt if "op" in it]
        if insertions:
            # Rebuild: new source body with the edits spliced in by anchor.
            merged = []
            pending = {}
            for it in insertions:
                if it["at"] is not None:
                    pending.setdefault(it["at"], []).append(it["op"])
            for i, line in enumerate(new_body):
                merged.append(line)
                for op in pending.get(i, []):
                    merged.append(op.get("Open") or "#Вставка")
                    merged.extend(op["Lines"])
                    merged.append(op.get("Close") or "#КонецВставки")
            body = merged
            for item in rebuilt:
                if "park" in item:
                    op = item["park"]
                    body.append("\t// [РЕСИНК-КОНФЛИКТ] блок не привязался — перенесите вручную")
                    body.append(op.get("Open") or "#Вставка")
                    body.extend(op["Lines"])
                    body.append(op.get("Close") or "#КонецВставки")
        if body == marked:
            continue
        stats["applied"] += 1
        stats["changed"] = True
        out[decl_idx + 1:end_idx] = body
    return out, stats
