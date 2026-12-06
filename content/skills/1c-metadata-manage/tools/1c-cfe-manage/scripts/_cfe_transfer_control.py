#!/usr/bin/env python3
# cfe-transfer (S1b partial Python port) — &ИзменениеИКонтроль check.
# Ported from cfe-transfer.ps1 v1.61 (Get-ControlTransfer and its helpers) for
# CommonModule bodies; it classifies each #Вставка/#Удаление as absorbed,
# pending or disputed and is used for -Mode check only. NOT a complete port:
# transfer (writing) is not implemented.
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.

import re

from _cfe_transfer_bsl import (
    code_keys,
    convert_bsl_code,
    marker_kind,
    temp_mark,
)

TRIVIAL_RE = re.compile(
    r'(?i)^(?:КонецЕсли|Иначе|КонецЦикла|КонецПопытки|Исключение|Возврат|'
    r'Продолжить|Прервать|EndIf|Else|EndDo|EndTry|Except|Return|Continue|Break)\s*;?$')


def parse_marked_body(body_lines):
    v1, ops = [], []
    i = 0
    while i < len(body_lines):
        kind = marker_kind(body_lines[i])
        if kind == "Insert":
            op = {"Kind": "insert", "After": len(v1) - 1, "Lines": [],
                  "Open": body_lines[i]}
            i += 1
            while i < len(body_lines) and marker_kind(body_lines[i]) != "EndInsert":
                op["Lines"].append(body_lines[i])
                i += 1
            op["Close"] = body_lines[i] if i < len(body_lines) else None
            i += 1
            ops.append(op)
        elif kind == "Delete":
            op = {"Kind": "delete", "Start": len(v1), "Lines": [],
                  "Open": body_lines[i]}
            i += 1
            while i < len(body_lines) and marker_kind(body_lines[i]) != "EndDelete":
                op["Lines"].append(body_lines[i])
                v1.append(body_lines[i])
                i += 1
            op["Close"] = body_lines[i] if i < len(body_lines) else None
            i += 1
            op["End"] = len(v1) - 1
            ops.append(op)
        else:
            v1.append(body_lines[i])
            i += 1
    return {"V1": v1, "Ops": ops}


def source_projection(body_lines):
    desired, source, ranges = [], [], {}
    op_index, i = -1, 0
    while i < len(body_lines):
        kind = marker_kind(body_lines[i])
        if kind in ("Insert", "Delete"):
            op_index += 1
            i += 1
            start = len(desired)
            end_kind = "EndInsert" if kind == "Insert" else "EndDelete"
            while i < len(body_lines) and marker_kind(body_lines[i]) != end_kind:
                if kind == "Insert":
                    desired.append(body_lines[i])
                    source.append(i)
                i += 1
            ranges[op_index] = {"Start": start, "End": len(desired)}
            i += 1
        else:
            desired.append(body_lines[i])
            source.append(i)
            i += 1
    return {"Desired": desired, "Source": source, "Ranges": ranges}


def control_projection(body_lines, prefix, methods, attrs, globals_map, ambiguous=None):
    projection = source_projection(body_lines)
    converted = convert_bsl_code(projection["Desired"], methods, attrs, globals_map,
                                 ambiguous=ambiguous)
    keys = code_keys(converted, prefix)
    payloads, payload_keys = {}, {}
    for index, span in projection["Ranges"].items():
        lines = converted[span["Start"]:span["End"]]
        key_slice = keys[span["Start"]:span["End"]]
        payloads[index] = lines
        payload_keys[index] = key_slice
    return {"Desired": projection["Desired"], "Source": projection["Source"],
            "Ranges": projection["Ranges"], "Payloads": payloads,
            "PayloadKeys": payload_keys, "Keys": keys}


def significant_projection(norm):
    sig, mapping = [], []
    for index, value in enumerate(norm):
        if value and not value.startswith("//"):
            sig.append(value)
            mapping.append(index)
    return {"Sig": sig, "Map": mapping}


def run_count(hay, keys):
    count = 0
    if not keys:
        return 0
    for start in range(0, len(hay) - len(keys) + 1):
        if hay[start:start + len(keys)] == keys:
            count += 1
    return count


def find_unique_index(hay, key):
    found = -1
    for index, value in enumerate(hay):
        if value == key:
            if found >= 0:
                return -1
            found = index
    return found


def find_unique_run(hay, keys):
    if not keys:
        return -1
    found = -1
    for start in range(0, len(hay) - len(keys) + 1):
        if hay[start:start + len(keys)] == keys:
            if found >= 0:
                return -1
            found = start
    return found


def test_run_at(hay, keys, at):
    if not keys or at < 0 or at + len(keys) > len(hay):
        return False
    return hay[at:at + len(keys)] == keys


def test_delete_absorbed(norm, before_ctx, after_ctx, mid=None):
    mid = mid or []
    n = len(mid)
    for i in range(0, len(norm) - n + 1):
        if before_ctx is not None:
            if i == 0 or norm[i - 1] != before_ctx:
                continue
        elif i != 0:
            break
        if norm[i:i + n] != mid:
            continue
        end = i + n
        if after_ctx is not None:
            if end < len(norm) and norm[end] == after_ctx:
                return True
        elif end == len(norm):
            return True
    return False


def absorbed_in_place(ops, v1norm, v2norm, v2sig, payloads):
    hit = {}
    for d, op in enumerate(ops):
        if op["Kind"] != "delete":
            continue
        b_idx = -1
        for z in range(op["Start"] - 1, -1, -1):
            if v1norm[z] and not v1norm[z].startswith("//"):
                b_idx = z
                break
        a_idx = len(v1norm)
        for z in range(op["End"] + 1, len(v1norm)):
            if v1norm[z] and not v1norm[z].startswith("//"):
                a_idx = z
                break
        group, mid = [], []
        for i, candidate in enumerate(ops):
            if (candidate["Kind"] == "insert" and b_idx <= candidate["After"] < a_idx):
                group.append(i)
                mid.extend(payloads.get(i, []))
        if not mid:
            continue
        b_ctx = v1norm[b_idx] if b_idx >= 0 else None
        a_ctx = v1norm[a_idx] if a_idx < len(v1norm) else None
        if test_delete_absorbed(v2sig, b_ctx, a_ctx, mid):
            hit[d] = True
            for i in group:
                hit[i] = True
    for i, op in enumerate(ops):
        if op["Kind"] != "insert" or i in hit:
            continue
        mid = payloads.get(i, [])
        if not mid:
            continue
        b_ctx = None
        for z in range(op["After"], -1, -1):
            if v1norm[z] and not v1norm[z].startswith("//"):
                b_ctx = v1norm[z]
                break
        a_ctx = None
        for z in range(op["After"] + 1, len(v1norm)):
            if v1norm[z] and not v1norm[z].startswith("//"):
                a_ctx = v1norm[z]
                break
        if test_delete_absorbed(v2sig, b_ctx, a_ctx, mid):
            hit[i] = True
    return hit


def resolve_insertion_point_exact(norm, before_lines, after_lines):
    nb, na = len(before_lines), len(after_lines)
    if nb >= 1 and na >= 1:
        candidates = [k for k in range(0, len(norm) - 1)
                      if norm[k] == before_lines[-1] and norm[k + 1] == after_lines[0]]
        if len(candidates) == 1:
            return candidates[0]
        if len(candidates) > 1:
            width = 1
            while len(candidates) > 1 and (width < nb or width < na):
                width += 1
                filtered = []
                for k in candidates:
                    ok = True
                    if width <= nb:
                        if (k - (width - 1)) < 0 or norm[k - (width - 1)] != before_lines[nb - width]:
                            ok = False
                    if ok and width <= na:
                        if (k + width) >= len(norm) or norm[k + width] != after_lines[width - 1]:
                            ok = False
                    if ok:
                        filtered.append(k)
                if not filtered:
                    break
                candidates = filtered
            if len(candidates) == 1:
                return candidates[0]
            return None
    if nb >= 1:
        bk = find_unique_index(norm, before_lines[-1])
        if bk >= 0:
            return bk
    if na >= 1:
        ak = find_unique_index(norm, after_lines[0])
        if ak >= 0:
            return ak - 1
    return None


def resolve_insertion_point(norm, before_lines, after_lines):
    k = resolve_insertion_point_exact(norm, before_lines, after_lines)
    if k is not None:
        return k
    proj = significant_projection(norm)
    bs = [x for x in before_lines if x and not x.startswith("//")]
    a_s = [x for x in after_lines if x and not x.startswith("//")]
    ksig = resolve_insertion_point_exact(proj["Sig"], bs, a_s)
    if ksig is None:
        return None
    if ksig < 0:
        return -1
    return proj["Map"][ksig]


def compare_sequence(left, right):
    return left == right


def test_sequence_without_run(longer, shorter, keys):
    if not keys or len(longer) != len(shorter) + len(keys):
        return False
    first = len(shorter)
    while first > 0 and longer[first + len(keys) - 1] == shorter[first - 1]:
        first -= 1
    for i in range(0, len(shorter) + 1):
        if i >= first and test_run_at(longer, keys, i):
            return True
        if i < len(shorter) and longer[i] != shorter[i]:
            break
    return False


def expected_without_edit(projection, index, restored_keys):
    span = projection["Ranges"][index]
    result = []
    for i in range(0, span["Start"]):
        if projection["Keys"][i] and not projection["Keys"][i].startswith("//"):
            result.append(projection["Keys"][i])
    result.extend(restored_keys)
    for i in range(span["End"], len(projection["Keys"])):
        if projection["Keys"][i] and not projection["Keys"][i].startswith("//"):
            result.append(projection["Keys"][i])
    return result


def find_commented_run(v2norm, keys, before_ctx, after_ctx):
    keys = list(keys)
    if not keys:
        return -1
    run = []

    def check():
        for start in range(0, len(run) - len(keys) + 1):
            if [entry["C"] for entry in run[start:start + len(keys)]] != keys:
                continue
            first = run[start]["I"]
            last = run[start + len(keys) - 1]["I"]
            b = None
            for z in range(first - 1, -1, -1):
                if v2norm[z] and not v2norm[z].startswith("//"):
                    b = v2norm[z]
                    break
            a = None
            for z in range(last + 1, len(v2norm)):
                if v2norm[z] and not v2norm[z].startswith("//"):
                    a = v2norm[z]
                    break
            if b == before_ctx or a == after_ctx:
                return last
        return -1

    for index, line in enumerate(v2norm):
        if line == "":
            continue
        if line.startswith("//"):
            content = re.sub(r'\s+', " ", line[2:]).strip()
            if content:
                run.append({"C": content, "I": index})
            continue
        result = check()
        if result >= 0:
            return result
        run = []
    return check()


def find_run_in_context(v2norm, v2proj, keys, sig_keys, before_ctx, after_ctx):
    sig = v2proj["Sig"]
    n = len(sig_keys)
    if n == 0:
        return -1
    lead = 0
    while lead < len(keys) and not keys[lead]:
        lead += 1
    found = -1
    for i in range(0, len(sig) - n + 1):
        if not test_run_at(sig, sig_keys, i):
            continue
        if before_ctx is not None:
            if i == 0 or sig[i - 1] != before_ctx:
                continue
        elif i != 0:
            continue
        end = i + n
        if after_ctx is not None:
            if end >= len(sig) or sig[end] != after_ctx:
                continue
        elif end != len(sig):
            continue
        at = v2proj["Map"][i] - lead
        if not test_run_at(v2norm, keys, at):
            continue
        if found >= 0:
            return -1
        found = at
    return found


def short(text, limit=60):
    value = re.sub(r'\s+', " ", text or "").strip()
    return value if len(value) <= limit else value[:limit] + "…"


def dispute_reason(kind, line, key, side, v2norm):
    if kind == "delete":
        return "deleted lines changed in config: %s" % short(line)
    if not key:
        return "insert anchor changed in config"
    commented = any(value.startswith("//")
                    and re.sub(r'^/+\s*', "", value) == key for value in v2norm)
    how = "commented out" if commented else "changed"
    return "line %s insert %s in config: %s" % (side, how, short(line))


def test_payload_beside(v2sig, mid, before_ctx, after_ctx):
    if before_ctx is not None and TRIVIAL_RE.match(before_ctx):
        before_ctx = None
    if after_ctx is not None and TRIVIAL_RE.match(after_ctx):
        after_ctx = None
    if before_ctx is None and after_ctx is None:
        return False
    n = len(mid)
    for i in range(0, len(v2sig) - n + 1):
        if v2sig[i:i + n] != mid:
            continue
        if before_ctx is not None and i > 0 and v2sig[i - 1] == before_ctx:
            return True
        if (after_ctx is not None and (i + n) < len(v2sig)
                and v2sig[i + n] == after_ctx):
            return True
    return False


def block_temp_mark(op):
    if op.get("Open"):
        mark = temp_mark(op["Open"])
        if mark is not None:
            return mark
    if op["Kind"] != "insert":
        return None
    for line in op["Lines"]:
        text = line.strip()
        if not text:
            continue
        if not text.startswith("//"):
            break
        mark = temp_mark(text)
        if mark is not None:
            return mark
    return None


def control_transfer(ext_method, cfg_method, prefix, methods, attrs, globals_map,
                     ambiguous=None):
    parsed = parse_marked_body(ext_method["BodyLines"])
    projection = control_projection(ext_method["BodyLines"], prefix, methods, attrs,
                                    globals_map, ambiguous)
    ops = parsed["Ops"]
    v1norm = code_keys(convert_bsl_code(parsed["V1"], methods, attrs, globals_map,
                                        ambiguous=ambiguous), prefix)
    v2norm = code_keys(cfg_method["BodyLines"], prefix)
    v2proj = significant_projection(v2norm)
    v1sig = significant_projection(v1norm)["Sig"]
    absorbed = pending = temp = marked_done = 0
    disputed, temp_why = [], None
    plan = []
    payloads = {}
    for oi, op in enumerate(ops):
        op["SourceIndex"] = oi
        if op["Kind"] == "insert":
            payloads[oi] = [key for key in projection["PayloadKeys"].get(oi, [])
                            if key and not key.startswith("//")]
    desired_sig = [key for key in projection["Keys"]
                   if key and not key.startswith("//")]
    has_temp_edits = any(block_temp_mark(op) is not None for op in ops)
    has_body_change = not compare_sequence(v1sig, desired_sig)
    at_original = has_body_change and compare_sequence(v1norm, v2norm)
    at_desired = has_body_change and compare_sequence(desired_sig, v2proj["Sig"])
    replaced = {} if (at_original or at_desired) else absorbed_in_place(
        ops, v1norm, v2norm, v2proj["Sig"], payloads)
    deleted = {}
    for op in ops:
        if op["Kind"] == "delete":
            for m in range(op["Start"], op["End"] + 1):
                deleted[m] = True
    deleted_done = {}
    for oi, op in enumerate(ops):
        k, p = None, -1
        if op["Kind"] == "insert":
            payload_sig = payloads[oi]
            if not payload_sig:
                continue
            if at_desired:
                res = "absorbed"
            elif at_original:
                k = op["After"]
                res = "pending"
            else:
                base_runs = run_count(v1sig, payload_sig)
                current_runs = run_count(v2proj["Sig"], payload_sig)
                desired_runs = (run_count(desired_sig, payload_sig)
                                if base_runs > 0 else 0)
                if has_temp_edits:
                    desired_runs = min(desired_runs, base_runs + 1)
                missing_repeat = (base_runs > 0 and desired_runs > base_runs
                                  and current_runs < desired_runs)
                before_lines = []
                if op["After"] >= 0:
                    for m in range(max(0, op["After"] - 2), op["After"] + 1):
                        before_lines.append(v1norm[m])
                after_lines = []
                for m in range(op["After"] + 1, min(len(v1norm) - 1, op["After"] + 3) + 1):
                    after_lines.append(v1norm[m])
                k = resolve_insertion_point(v2norm, before_lines, after_lines)
                is_new = current_runs > base_runs
                if k is None:
                    is_absorbed = is_new and find_unique_run(v2proj["Sig"], payload_sig) >= 0
                else:
                    sig_start = len([x for x in v2proj["Map"] if x <= k])
                    is_absorbed = test_run_at(v2proj["Sig"], payload_sig, sig_start)
                b_idx = -1
                for z in range(op["After"], -1, -1):
                    if z not in deleted and v1norm[z] and not v1norm[z].startswith("//"):
                        b_idx = z
                        break
                a_idx = -1
                for z in range(op["After"] + 1, len(v1norm)):
                    if z not in deleted and v1norm[z] and not v1norm[z].startswith("//"):
                        a_idx = z
                        break
                b_ctx = v1norm[b_idx] if b_idx >= 0 else None
                a_ctx = v1norm[a_idx] if a_idx >= 0 else None
                if not is_absorbed and is_new and k is not None:
                    is_absorbed = test_run_at(v2proj["Sig"], payload_sig,
                                              sig_start - len(payload_sig))
                if not is_absorbed and is_new:
                    is_absorbed = test_payload_beside(v2proj["Sig"], payload_sig,
                                                      b_ctx, a_ctx)
                free_spot = False
                if (k is not None and op["After"] in deleted_done
                        and deleted_done[op["After"]] >= 0
                        and k >= deleted_done[op["After"]]):
                    free_spot = True
                    for z in range(deleted_done[op["After"]] + 1, k + 1):
                        if v2norm[z] and not v2norm[z].startswith("//"):
                            free_spot = False
                            break
                    nxt = None
                    for z in range(k + 1, len(v2norm)):
                        if v2norm[z] and not v2norm[z].startswith("//"):
                            nxt = v2norm[z]
                            break
                    if nxt != a_ctx:
                        free_spot = False
                plain = all(TRIVIAL_RE.match(key) for key in payload_sig)
                wrong_position = False
                if (has_body_change and base_runs > 0
                        and len(v2proj["Sig"]) == len(desired_sig)):
                    if len(ops) == 1:
                        wrong_position = test_sequence_without_run(
                            v2proj["Sig"], v1sig, payload_sig)
                    elif desired_runs > base_runs:
                        without_edit = expected_without_edit(projection, oi, [])
                        wrong_position = test_sequence_without_run(
                            v2proj["Sig"], without_edit, payload_sig)
                if wrong_position:
                    res = "repeated insertion is at a different position in config"
                elif is_absorbed or oi in replaced:
                    res = ("repeated insertion is ambiguous in config"
                           if missing_repeat else "absorbed")
                elif (k is not None and op["After"] in deleted_done
                      and not free_spot):
                    res = "inserted code next to the carried-over deletion differs in config"
                elif k is not None and is_new and not plain:
                    res = "inserted code is in config already, elsewhere in the method"
                elif k is not None:
                    res = "pending"
                elif b_idx >= 0:
                    res = dispute_reason("insert", parsed["V1"][b_idx], b_ctx, "before",
                                         v2norm)
                elif a_idx >= 0:
                    res = dispute_reason("insert", parsed["V1"][a_idx], a_ctx, "after",
                                         v2norm)
                else:
                    res = dispute_reason("insert", "", "", "", v2norm)
        else:
            c_at = -1
            keys = [v1norm[m] for m in range(op["Start"], op["End"] + 1)]
            sig_keys = [key for key in keys if key and not key.startswith("//")]
            if at_desired:
                res = "absorbed"
                if not sig_keys and keys:
                    live_before = 0
                    for m in range(0, projection["Ranges"][oi]["Start"]):
                        if projection["Keys"][m] and not projection["Keys"][m].startswith("//"):
                            live_before += 1
                    first_gap = (v2proj["Map"][live_before - 1] + 1
                                 if live_before > 0 else 0)
                    end_gap = (v2proj["Map"][live_before]
                               if live_before < len(v2proj["Map"]) else len(v2norm))
                    gap_keys = v2norm[first_gap:end_gap]
                    offset = find_unique_run(gap_keys, keys)
                    if offset >= 0:
                        p = first_gap + offset
                        res = "pending"
                    elif run_count(gap_keys, keys) > 1:
                        res = "comment-only deletion has multiple matches in config"
            elif at_original:
                p = op["Start"]
                res = "pending"
            else:
                del_before = None
                for z in range(op["Start"] - 1, -1, -1):
                    if v1norm[z] and not v1norm[z].startswith("//"):
                        del_before = v1norm[z]
                        break
                del_after = None
                for z in range(op["End"] + 1, len(v1norm)):
                    if v1norm[z] and not v1norm[z].startswith("//"):
                        del_after = v1norm[z]
                        break
                ins_runs = sum(run_count(payloads[key], sig_keys) for key in payloads)
                v1_runs = run_count(v1sig, sig_keys)
                current_runs = run_count(v2proj["Sig"], sig_keys)
                desired_runs = (run_count(desired_sig, sig_keys)
                                if v1_runs > 1 else v1_runs)
                if has_temp_edits:
                    desired_runs = max(desired_runs, v1_runs - 1)
                missing_deletion = (v1_runs > 1 and desired_runs < v1_runs
                                    and current_runs > desired_runs)
                live_left = sig_keys and current_runs == (v1_runs - 1 + ins_runs)
                stays = live_left and (ins_runs > 0 or v1_runs > 1)
                c_at = (find_commented_run(v2norm, sig_keys, del_before, del_after)
                        if live_left else -1)
                wrong_position = False
                if (has_body_change and v1_runs > 1
                        and len(v2proj["Sig"]) == len(desired_sig)):
                    if len(ops) == 1:
                        wrong_position = test_sequence_without_run(
                            v1sig, v2proj["Sig"], sig_keys)
                    elif desired_runs < v1_runs:
                        without_edit = expected_without_edit(projection, oi, sig_keys)
                        wrong_position = test_sequence_without_run(
                            without_edit, v2proj["Sig"], sig_keys)
                if wrong_position:
                    res = "repeated deletion is at a different position in config"
                elif oi in replaced and not missing_deletion:
                    res = "absorbed"
                    c_at = -1
                elif c_at >= 0 and not missing_deletion:
                    res = "absorbed"
                elif (not missing_deletion and stays
                      and test_delete_absorbed(v2proj["Sig"], del_before, del_after)):
                    res = "absorbed"
                elif (p := find_unique_run(v2norm, keys)) >= 0:
                    res = "pending"
                elif (v1_runs > 1
                      and (p := find_run_in_context(v2norm, v2proj, keys, sig_keys,
                                                   del_before, del_after)) >= 0):
                    res = "pending"
                else:
                    p = -1
                    if (not missing_deletion
                            and test_delete_absorbed(v2proj["Sig"], del_before, del_after)):
                        res = "absorbed"
                    else:
                        first = next((line for line in op["Lines"]
                                      if line.strip() and not line.strip().startswith("//")),
                                     "")
                        res = dispute_reason("delete", first, "", "", v2norm)
        if op["Kind"] == "delete" and res == "absorbed":
            at = -1 if oi in replaced else c_at
            for m in range(op["Start"], op["End"] + 1):
                deleted_done[m] = at
        mark = block_temp_mark(op)
        pk = k if op["Kind"] == "insert" else p
        if mark is not None and res != "absorbed":
            plan.append({"Op": op, "Res": "temp", "At": pk})
            temp += 1
            if temp_why is None:
                temp_why = mark
            continue
        plan.append({"Op": op, "Res": res, "At": pk})
        if res == "absorbed":
            absorbed += 1
            if mark is not None:
                marked_done += 1
        elif res == "pending":
            pending += 1
        else:
            disputed.append(res)
    total = absorbed + pending + len(disputed)
    if total == 0:
        if temp > 0:
            return {"Status": "TEMPORARY", "Count": "%d edit%s"
                    % (temp, "" if temp == 1 else "s"), "Note": temp_why, "Plan": plan}
        return None
    count = "%d/%d edits" % (absorbed, total)
    if temp > 0:
        count += ", %d temporary" % temp
    if disputed:
        more = " (+%d more)" % (len(disputed) - 1) if len(disputed) > 1 else ""
        return {"Status": "DIVERGED", "Count": count,
                "Note": disputed[0] + more, "Plan": plan}
    status = ("TRANSFERRED" if absorbed == total
              else "NOT_TRANSFERRED" if absorbed == 0 else "PARTIAL")
    note = "%d marked temporary" % marked_done if marked_done else ""
    return {"Status": status, "Count": count, "Note": note,
            "Marked": marked_done > 0, "Plan": plan}
