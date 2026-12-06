"""_form_bsl.py — BSL text scanner and module layout (private helper of form-edit).

Ported from `form-edit.ps1` `Get-BslScan` / `Get-ModuleOutline` / `Get-ModuleCodeOutline`.
The scanner separates *code* from string literals and `//` comments while keeping every
character position: `mask` has the same length as the line, literals and comments are
blanks there. Renames rewrite only `mask` positions, so text inside a literal or a comment
is never touched.

A literal may continue on the next line (the platform continues it after a leading `|`);
`""` is an escaped quote. Line numbers are 1-based, as in the module editor.
"""

import re

# A procedure/function header, an annotation above it, a region start.
PROC_RE = re.compile(r"^\s*(?:Асинх|Async)?\s*(Процедура|Функция|Procedure|Function)\s+([\w\u0400-\u04ff]+)", re.IGNORECASE)
END_RE = re.compile(r"^\s*(КонецПроцедуры|КонецФункции|EndProcedure|EndFunction)\b", re.IGNORECASE)
REGION_RE = re.compile(r"^\s*#Область\s+([^\s;]+)", re.IGNORECASE)
REGION_END_RE = re.compile(r"^\s*#КонецОбласти\b", re.IGNORECASE)


class Scan(object):
    """Result of :func:`scan`: the source lines plus the code/mask/literal views."""

    def __init__(self, lines, code, mask, literals, raw_lines):
        self.lines = lines
        self.code = code
        self.mask = mask
        self.literals = literals
        self.raw_lines = raw_lines


def scan(text):
    """Split *text* into lines, code, mask and string literals (same shapes as the canon)."""
    raw_lines = text.split("\n")
    lines = [line.replace("\r", "") for line in raw_lines]
    code, mask, literals = [], [], []
    in_str = False
    current = None
    current_line = 0
    current_prefix = ""
    current_col = -1
    for index, line in enumerate(lines):
        if not in_str and '"' not in line:
            cut = line.find("//")
            code.append(line[:cut] if cut >= 0 else line)
            mask.append(line[:cut] + " " * (len(line) - cut) if cut >= 0 else line)
            continue
        buffer = []
        mk = list(line)
        j = 0
        if in_str:
            while j < len(line) and line[j] in (" ", "\t"):
                j += 1
            if j + 1 < len(line) and line[j] == "/" and line[j + 1] == "/":
                code.append("")
                mask.append(" " * len(line))
                continue
            if j < len(line) and line[j] == "|":
                mk[j] = " "
                j += 1
            current += "\n"
            current_col = -1
        while j < len(line):
            char = line[j]
            if in_str:
                if char == '"':
                    if j + 1 < len(line) and line[j + 1] == '"':
                        current += '"'
                        mk[j] = " "
                        mk[j + 1] = " "
                        j += 2
                        continue
                    in_str = False
                    literals.append({"line": current_line, "text": current,
                                     "prefix": current_prefix, "col": current_col})
                    buffer.append('""')
                    j += 1
                    continue
                current += char
                mk[j] = " "
                j += 1
                continue
            if char == "/" and j + 1 < len(line) and line[j + 1] == "/":
                for q in range(j, len(mk)):
                    mk[q] = " "
                break
            if char == '"':
                in_str = True
                current = ""
                current_line = index + 1
                current_prefix = "".join(buffer)
                current_col = j + 1
                j += 1
                continue
            buffer.append(char)
            j += 1
        code.append("".join(buffer))
        mask.append("".join(mk))
    return Scan(lines, code, mask, literals, raw_lines)


def outline(mask_lines):
    """Procedures and regions of the module: names plus the line spans they occupy."""
    procs, regions = [], []
    open_region = None
    current = None
    for index, line in enumerate(mask_lines):
        number = index + 1
        match = REGION_RE.match(line)
        if match:
            entry = {"name": match.group(1), "start": number, "end": None, "depth": len(regions)}
            regions.append(entry)
            open_region = entry
            continue
        if REGION_END_RE.match(line):
            if open_region is not None and open_region["end"] is None:
                open_region["end"] = number
                open_region = None
            continue
        match = PROC_RE.match(line)
        if match:
            current = {"name": match.group(2), "start": number, "end": None,
                       "kind": "function" if match.group(1).lower().startswith(("функция", "function")) else "procedure"}
            procs.append(current)
            continue
        if END_RE.match(line) and current is not None:
            current["end"] = number
            current = None
    if current is not None:
        current["end"] = len(mask_lines)
    for region in regions:
        if region["end"] is None:
            region["end"] = len(mask_lines)
    return {"procs": procs, "regions": regions}


def var_declarations(mask_lines):
    """`Перем` declarations: name plus the line the name stands on."""
    text = "\n".join(mask_lines)
    starts, acc = [], 0
    for line in mask_lines:
        starts.append(acc)
        acc += len(line) + 1
    out = []
    for match in re.finditer(r"(?im)(?:^|;)\s*(?:&[^\s;]+\s+)*(?:Перем|Var)\s+([^;]*)", text):
        offset = match.start(1)
        for part in match.group(1).split(","):
            name = re.sub(r"\s+(Экспорт|Export)\s*$", "", part).strip()
            if not name:
                continue
            position = offset + part.find(name)
            line = 1
            for index, start in enumerate(starts):
                if start <= position:
                    line = index + 1
                else:
                    break
            out.append({"name": name, "line": line})
            offset += len(part) + 1
    return out


def method_at(methods, line):
    for method in methods:
        if method["start"] <= line <= method["end"]:
            return method
    return None


def find_spans(scan_result, name, kind):
    """Where *name* is used in code: positions to rewrite (attribute/command/parameter).

    A span is ``{"line", "col", "len", "method", "qualified", "doubtful"}``. Positions
    inside literals or comments never appear here: the mask holds blanks there.
    """
    spans = []
    if not scan_result:
        return spans
    pattern = re.compile(r"(?<!\w)%s(?!\w)" % re.escape(name), re.IGNORECASE)
    for index, line in enumerate(scan_result.mask):
        if name.lower() not in line.lower():
            continue
        for match in pattern.finditer(line):
            spans.append({"line": index + 1, "col": match.start(), "len": len(name),
                          "qualified": False, "doubtful": False})
    return spans


def rewrite_spans(scan_result, spans_with_names):
    """Replace ``(span, new_name)`` positions in the raw lines, keeping everything else."""
    by_line = {}
    for span, new_name in spans_with_names:
        by_line.setdefault(span["line"], []).append((span, new_name))
    for line_number, items in by_line.items():
        raw = scan_result.raw_lines[line_number - 1]
        carriage = raw.endswith("\r")
        text = raw[:-1] if carriage else raw
        for span, new_name in sorted(items, key=lambda pair: pair[0]["col"], reverse=True):
            text = text[:span["col"]] + new_name + text[span["col"] + span["len"]:]
        scan_result.raw_lines[line_number - 1] = text + ("\r" if carriage else "")
    return scan_result
