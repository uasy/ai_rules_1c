#!/usr/bin/env python3
# mxl-decompile v1.32 — Decompile 1C spreadsheet to JSON
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.

import argparse
import json
import os
import re
import sys
import tempfile
from collections import OrderedDict
from lxml import etree

# --- Namespace map ---

NSMAP = {
    "d": "http://v8.1c.ru/8.2/data/spreadsheet",
    "v8": "http://v8.1c.ru/8.1/data/core",
    "v8ui": "http://v8.1c.ru/8.1/data/ui",
    "xsi": "http://www.w3.org/2001/XMLSchema-instance",
}

XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"


def find(node, xpath):
    return node.find(xpath, NSMAP)


def findall(node, xpath):
    return node.findall(xpath, NSMAP)


def text_of(node):
    if node is not None and node.text:
        return node.text
    return None


def int_of(node, default=0):
    if node is not None and node.text:
        return int(node.text)
    return default


# --- Output guard: the JSON must never land in the source tree ---


def canonical_path(path):
    """Real path with normalised case; a symlinked ancestor cannot alias a different tree."""
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def looks_like_owner_descriptor(path):
    """True when the sibling ``<Object>.xml`` is an EPF/ERF descriptor.

    The root tag is read with the XML parser rather than a prefix-sensitive regex: a
    descriptor may carry a namespace prefix or a long prolog. A descriptor that exists
    but cannot be parsed fails closed — the object directory is still an owner tree.
    """
    try:
        with open(path, "rb") as handle:
            for _event, element in etree.iterparse(handle, events=("start",), huge_tree=False):
                return etree.QName(element).localname in ("ExternalDataProcessor", "ExternalReport")
    except (etree.XMLSyntaxError, OSError):
        # Present but unreadable/unparsable: treat it as the owner descriptor
        return True
    return False


def find_source_owner(source_path):
    """Owner tree of the source: ``(root, protected_files)`` or ``(None, set())``.

    The walk starts from the *real* directory of the template, so a template reached
    through an alias still resolves to the dump it really lives in. A standalone
    EPF/ERF keeps its descriptor *next to* the object directory, outside the root, so
    that descriptor is returned separately and must be protected too.
    """
    current = os.path.dirname(canonical_path(source_path))
    for _ in range(20):
        config = canonical_path(os.path.join(current, "Configuration.xml"))
        if os.path.isfile(config):
            return current, {config}
        external = current + ".xml"
        if os.path.isfile(external):
            descriptor = canonical_path(external)
            if looks_like_owner_descriptor(descriptor):
                return current, {descriptor}
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    # No dump around it: there is no owner tree to protect, only the input file itself
    return None, set()


def check_output_path(output_path, source_path):
    """Refuse a JSON path inside the source tree, over its metafiles, or over its input."""
    output = os.path.abspath(output_path)
    # Both sides are compared as real normalised paths: a symlinked alias of the dump
    # must not look "outside" while writing into the source tree.
    output_real = canonical_path(output)
    source_root, protected_files = find_source_owner(source_path)
    inside = False
    if source_root:
        try:
            inside = os.path.commonpath([output_real, source_root]) == source_root
        except ValueError:
            inside = False
    if inside:
        print(f"Refusing to write the JSON inside the source tree ({source_root}): "
              "the dump holds Configuration.xml, Module.bsl and templates; "
              "choose an output path outside the dump/object", file=sys.stderr)
        sys.exit(1)
    for protected in sorted(protected_files):
        if output_real == protected:
            print(f"Refusing to overwrite the owner descriptor ({protected})", file=sys.stderr)
            sys.exit(1)
    if output_real == canonical_path(source_path):
        print("Refusing to overwrite the source Template.xml with the JSON", file=sys.stderr)
        sys.exit(1)
    # lexists also catches a broken symbolic link, which exists() reports as absent
    if os.path.lexists(output):
        if os.path.islink(output):
            print("Refusing to write the JSON through a symbolic link", file=sys.stderr)
            sys.exit(1)
        try:
            if os.stat(output).st_nlink > 1:
                print("Refusing to write the JSON over a hard-linked file (nlink > 1)", file=sys.stderr)
                sys.exit(1)
        except FileNotFoundError:
            pass
        except OSError as exc:
            # The audit itself failed: refuse rather than assume the target is safe
            print(f"Refusing to write the JSON: cannot inspect the target ({exc})", file=sys.stderr)
            sys.exit(1)
        for protected in sorted(protected_files):
            if os.path.exists(protected) and os.path.samefile(output, protected):
                print(f"Refusing to overwrite the owner descriptor ({protected})", file=sys.stderr)
                sys.exit(1)
        try:
            if os.path.samefile(output, source_path):
                print("Refusing to overwrite the source Template.xml with the JSON", file=sys.stderr)
                sys.exit(1)
        except FileNotFoundError:
            pass
        except OSError as exc:
            print(f"Refusing to write the JSON: cannot inspect the target ({exc})", file=sys.stderr)
            sys.exit(1)
    directory = os.path.dirname(output) or "."
    if not os.path.isdir(directory):
        # The tool never creates the destination directory: a refused or mistyped path
        # must not leave a new folder behind.
        print(f"Output directory does not exist: {directory}", file=sys.stderr)
        sys.exit(1)
    return output


def write_atomic(path, text):
    """Write through a temp file in the same directory, then os.replace."""
    directory = os.path.dirname(path) or "."
    handle = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=directory, prefix=".mxl-decompile-",
        suffix=".tmp", delete=False)
    temporary = handle.name
    try:
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


# --- Main ---

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Decompile 1C spreadsheet to JSON", allow_abbrev=False)
    parser.add_argument("-TemplatePath", "-Path", required=True, help="Path to Template.xml")
    parser.add_argument("-OutputPath", default=None, help="Output JSON path (stdout if omitted)")
    args = parser.parse_args()

    template_path = args.TemplatePath
    output_path = args.OutputPath

    # --- 1. Load and parse XML ---

    if not os.path.isfile(template_path):
        print(f"File not found: {template_path}", file=sys.stderr)
        sys.exit(1)

    parser_xml = etree.XMLParser(remove_blank_text=False)
    tree = etree.parse(template_path, parser_xml)
    root = tree.getroot()

    # --- 2. Extract font palette ---

    raw_fonts = []
    for f_node in findall(root, "d:font"):
        raw_height = f_node.get("height")
        try:
            raw_size = float(raw_height) if raw_height else 0
        except ValueError:
            raw_size = 0
        raw_fonts.append({
            "Face": f_node.get("faceName", ""),
            "Size": int(raw_size) if raw_size == int(raw_size) else raw_size,
            "Ref": f_node.get("ref") or "",
            "Kind": f_node.get("kind") or "",
            "XmlnsSys": f_node.nsmap.get("sys") if f_node.nsmap else None,
            "Bold": f_node.get("bold") == "true",
            "Italic": f_node.get("italic") == "true",
            "Underline": f_node.get("underline") == "true",
            "Strikeout": f_node.get("strikeout") == "true",
        })

    # --- 3. Extract line palette ---

    raw_lines = []
    for l_node in findall(root, "d:line"):
        style_node = find(l_node, "v8ui:style")
        raw_lines.append({"Width": int(l_node.get("width", "0")) or 1,
                          "Gap": l_node.get("gap") == "true",
                          "Style": text_of(style_node) or "Solid"})

    # --- 4. Extract format palette ---

    raw_formats = []
    for fmt_node in findall(root, "d:format"):
        fmt = {
            "FontIdx": -1,
            "LB": -1, "TB": -1, "RB": -1, "BB": -1,
            "Width": 0, "Height": 0,
            "HA": "", "VA": "",
            "Wrap": False, "FillType": "", "DataFormat": "",
        }

        n = find(fmt_node, "d:font")
        if n is not None and n.text:
            fmt["FontIdx"] = int(n.text)
        n = find(fmt_node, "d:leftBorder")
        if n is not None and n.text:
            fmt["LB"] = int(n.text)
        n = find(fmt_node, "d:topBorder")
        if n is not None and n.text:
            fmt["TB"] = int(n.text)
        n = find(fmt_node, "d:rightBorder")
        if n is not None and n.text:
            fmt["RB"] = int(n.text)
        n = find(fmt_node, "d:bottomBorder")
        if n is not None and n.text:
            fmt["BB"] = int(n.text)

        n = find(fmt_node, "d:width")
        if n is not None and n.text:
            fmt["Width"] = int(n.text)
        n = find(fmt_node, "d:height")
        if n is not None and n.text:
            fmt["Height"] = int(n.text)

        n = find(fmt_node, "d:horizontalAlignment")
        if n is not None and n.text:
            fmt["HA"] = n.text
        n = find(fmt_node, "d:verticalAlignment")
        if n is not None and n.text:
            fmt["VA"] = n.text

        n = find(fmt_node, "d:textPlacement")
        if n is not None and n.text == "Wrap":
            fmt["Wrap"] = True

        n = find(fmt_node, "d:fillType")
        if n is not None and n.text:
            fmt["FillType"] = n.text

        n = find(fmt_node, "d:format/v8:item/v8:content")
        if n is not None and n.text:
            fmt["DataFormat"] = n.text

        fmt["Extra"] = []
        for child in fmt_node:
            if not isinstance(child.tag, str):
                continue
            tag = etree.QName(child).localname
            if tag in ("font", "leftBorder", "topBorder", "rightBorder", "bottomBorder",
                       "width", "height", "horizontalAlignment", "verticalAlignment",
                       "textPlacement", "fillType", "format"):
                continue
            value = text_of(child)
            if tag == "valueType":
                values = [text_of(t) for t in child if isinstance(t.tag, str)
                          and etree.QName(t).localname in ("Type", "TypeSet")]
                for child_type in child:
                    if isinstance(child_type.tag, str) and etree.QName(child_type).localname == "Type":
                        values = [text_of(child_type)]
                fmt["ValueType"] = " + ".join(v for v in values if v)
                continue
            if tag == "containsValue":
                fmt["ContainsValue"] = value == "true"
                continue
            if tag == "controlType":
                fmt["ControlType"] = value
                continue
            fmt["Extra"].append((tag, value, child.nsmap.get("d3p1") if child.nsmap else None))

        raw_formats.append(fmt)

    def get_format(idx):
        if idx <= 0 or idx > len(raw_formats):
            return None
        return raw_formats[idx - 1]

    # --- 5. Extract columns and default width ---

    column_layouts = OrderedDict()
    total_columns = 0
    default_fmt_idx = 0
    n = find(root, "d:defaultFormatIndex")
    if n is not None and n.text:
        default_fmt_idx = int(n.text)
    default_width = 10
    if default_fmt_idx > 0:
        def_fmt = get_format(default_fmt_idx)
        if def_fmt and def_fmt["Width"] > 0:
            default_width = def_fmt["Width"]

    for cols in findall(root, "d:columns"):
        size = int_of(find(cols, "d:size"))
        set_id = text_of(find(cols, "d:id"))
        widths = OrderedDict()
        for ci in findall(cols, "d:columnsItem"):
            col_idx = int_of(find(ci, "d:index"))
            direct = int_of(find(ci, "d:column/d:width"))
            if direct > 0:
                widths[col_idx] = direct
                continue
            fmt = get_format(int_of(find(ci, "d:column/d:formatIndex")))
            if fmt and fmt["Width"] > 0:
                widths[col_idx] = fmt["Width"]
        layout = {"columns": size, "widths": widths}
        if set_id:
            column_layouts[set_id] = layout
        else:
            total_columns = size
            default_width = 10
            if default_fmt_idx > 0:
                def_fmt = get_format(default_fmt_idx)
                if def_fmt and def_fmt["Width"] > 0:
                    default_width = def_fmt["Width"]
            column_layouts[''] = layout

    default_layout = column_layouts.get('', {"columns": total_columns, "widths": OrderedDict()})
    total_columns = default_layout["columns"]

    def compress_widths(widths, default):
        result_map = OrderedDict()
        for col0 in sorted(widths):
            width = widths[col0]
            if width != default:
                result_map[str(col0 + 1)] = width
        return result_map

    # --- 6. Extract merges ---

    merge_map = {}
    for m_node in findall(root, "d:merge"):
        r = int_of(find(m_node, "d:r"))
        c = int_of(find(m_node, "d:c"))
        w = int_of(find(m_node, "d:w"))
        h_node = find(m_node, "d:h")
        h = int_of(h_node) if h_node is not None else 0
        merge_set = text_of(find(m_node, "d:columnsID"))
        merge_map[(r, c, merge_set)] = {"W": w, "H": h}

    # --- 7. Extract named items ---

    named_areas = []
    for ni_node in findall(root, "d:namedItem"):
        xsi_type = ni_node.get(f"{{{XSI_NS}}}type", "")
        if xsi_type != "NamedItemCells":
            continue
        area_node = find(ni_node, "d:area")
        if area_node is None:
            continue

        def coord(tag):
            node = find(area_node, f"d:{tag}")
            return int(node.text) if node is not None and node.text else -1

        named_areas.append({
            "Name": text_of(find(ni_node, "d:name")) or "",
            "Ord": len(named_areas),
            "Type": text_of(find(area_node, "d:type")) or "",
            "BeginRow": coord("beginRow"),
            "EndRow": coord("endRow"),
            "BeginCol": coord("beginColumn"),
            "EndCol": coord("endColumn"),
            "ColumnsId": text_of(find(area_node, "d:columnsID")),
        })

    # --- 8. Extract rows ---

    row_data = {}
    for ri_node in findall(root, "d:rowsItem"):
        row_idx = int_of(find(ri_node, "d:index"))
        row_node = find(ri_node, "d:row")

        index_to = row_idx
        it_node = find(ri_node, "d:indexTo")
        if it_node is not None and it_node.text:
            index_to = int(it_node.text)

        row_column_set = text_of(find(row_node, "d:columnsID"))
        row_fmt_idx = 0
        fmt_node = find(row_node, "d:formatIndex")
        if fmt_node is not None and fmt_node.text:
            row_fmt_idx = int(fmt_node.text)

        is_empty = False
        empty_node = find(row_node, "d:empty")
        if empty_node is not None and empty_node.text == "true":
            is_empty = True

        cells = []
        if not is_empty:
            col = -1
            for c_group in findall(row_node, "d:c"):
                i_node = find(c_group, "d:i")
                if i_node is not None and i_node.text:
                    col = int(i_node.text)
                else:
                    col += 1

                c_content = find(c_group, "d:c")
                if c_content is None:
                    continue

                cell_fmt_idx = 0
                f_node = find(c_content, "d:f")
                if f_node is not None and f_node.text:
                    cell_fmt_idx = int(f_node.text)

                param = None
                p_node = find(c_content, "d:parameter")
                if p_node is not None and p_node.text:
                    param = p_node.text

                detail = None
                d_node = find(c_content, "d:detailParameter")
                if d_node is not None and d_node.text:
                    detail = d_node.text

                text = None
                t_node = find(c_content, "d:tl/v8:item/v8:content")
                if t_node is not None and t_node.text:
                    text = t_node.text

                value = None
                v_node = find(c_content, "d:v")
                if v_node is not None:
                    value = v_node.text if v_node.text is not None else ""
                note = None
                note_node = find(c_content, "d:note")
                if note_node is not None:
                    note_text = find(note_node, "d:tl/v8:item/v8:content")
                    note = note_text.text if note_text is not None and note_text.text is not None else ""

                cells.append({
                    "Col": col,
                    "FormatIdx": cell_fmt_idx,
                    "Param": param,
                    "Detail": detail,
                    "Text": text,
                    "Value": value,
                    "Note": note,
                })

        for r in range(row_idx, index_to + 1):
            row_data[r] = {
                "ColumnSet": row_column_set,
                "FormatIdx": row_fmt_idx,
                "Cells": cells,
                "Empty": is_empty,
            }

    # --- 9. Build style key (ignoring fillType) ---

    def get_border_desc(fmt):
        if not fmt:
            return {"Border": "none", "Thick": False}

        lb = fmt["LB"] >= 0
        tb = fmt["TB"] >= 0
        rb = fmt["RB"] >= 0
        bb = fmt["BB"] >= 0

        if not lb and not tb and not rb and not bb:
            return {"Border": "none", "Thick": False}

        thick = False
        for b_idx in [fmt["LB"], fmt["TB"], fmt["RB"], fmt["BB"]]:
            if b_idx >= 0 and b_idx < len(raw_lines) and raw_lines[b_idx]["Width"] >= 2:
                thick = True
                break

        if lb and tb and rb and bb:
            return {"Border": "all", "Thick": thick}

        sides = []
        if tb:
            sides.append("top")
        if bb:
            sides.append("bottom")
        if lb:
            sides.append("left")
        if rb:
            sides.append("right")

        return {"Border": ",".join(sides), "Thick": thick}

    def get_style_key(fmt):
        if not fmt:
            return "empty"
        fi = fmt["FontIdx"] if fmt["FontIdx"] >= 0 else 0
        bd = get_border_desc(fmt)
        extras = repr(sorted((tag, value) for tag, value, _ns in fmt.get("Extra", [])
                              if tag not in ("containsValue", "valueType", "controlType")))
        return (f"f={fi}|b={bd['Border']}|bw={bd['Thick']}|ha={fmt['HA']}|va={fmt['VA']}"
                f"|wr={fmt['Wrap']}|df={fmt['DataFormat']}|xt={extras}"
                f"|vt={fmt.get('ValueType', '')}|cv={fmt.get('ContainsValue')}"
                f"|ct={fmt.get('ControlType', '')}")

    # --- 10. Name fonts ---

    font_names = {}
    font_defs = OrderedDict()

    def get_font_key(f):
        if f.get("Ref"):
            return f"ref={f['Ref']}"
        return f"{f['Face']}|{f['Size']}|{f['Bold']}|{f['Italic']}|{f['Underline']}|{f['Strikeout']}"

    font_key_map = {}
    start_index = 0
    # A real font can be the default only when it is a concrete font, not a reference
    if raw_fonts and not raw_fonts[0].get("Ref"):
        font_names[0] = "default"
        font_defs["default"] = raw_fonts[0]
        font_key_map[get_font_key(raw_fonts[0])] = "default"
        start_index = 1

    for i in range(start_index, len(raw_fonts)):
        f = raw_fonts[i]
        df = raw_fonts[0]
        f_key = get_font_key(f)
        if f_key in font_key_map:
            font_names[i] = font_key_map[f_key]
            continue
        if f.get("Ref"):
            ref_name = (f["Ref"].split(":")[-1] or "font").lower()
            base_ref = ref_name
            suffix = 2
            while ref_name in font_defs:
                ref_name = f"{base_ref}{suffix}"
                suffix += 1
            font_names[i] = ref_name
            font_defs[ref_name] = f
            font_key_map[f_key] = ref_name
            continue

        name = None

        if df and f["Face"] == df["Face"] and f["Size"] == df["Size"]:
            if f["Bold"] and not df["Bold"] and not f["Italic"] and not f["Underline"] and not f["Strikeout"]:
                name = "bold"
            elif f["Italic"] and not df["Italic"] and not f["Bold"]:
                name = "italic"
            elif f["Underline"] and not df["Underline"] and not f["Bold"] and not f["Italic"]:
                name = "underline"
        elif df and f["Face"] == df["Face"] and f["Size"] > df["Size"] and f["Bold"]:
            name = "header"
        elif df and f["Face"] == df["Face"] and f["Size"] < df["Size"]:
            name = "small"

        if not name:
            parts = []
            if f["Face"] and (not df or f["Face"] != df["Face"]):
                parts.append(f["Face"].lower())
            parts.append(str(f["Size"]))
            if f["Bold"]:
                parts.append("bold")
            if f["Italic"]:
                parts.append("italic")
            if f["Underline"]:
                parts.append("underline")
            if f["Strikeout"]:
                parts.append("strikeout")
            name = "-".join(parts)

        base_name = name
        suffix = 2
        while name in font_defs:
            name = f"{base_name}{suffix}"
            suffix += 1

        font_names[i] = name
        font_defs[name] = f
        font_key_map[f_key] = name

    # --- 11. Collect and name styles ---

    style_keys = OrderedDict()
    format_to_style_key = {}

    for rd in row_data.values():
        for cell in rd["Cells"]:
            fmt = get_format(cell["FormatIdx"])
            if not fmt:
                continue
            key = get_style_key(fmt)
            if key not in style_keys:
                style_keys[key] = fmt
            format_to_style_key[cell["FormatIdx"]] = key

    def name_style(fmt):
        if not fmt:
            return "default"
        parts = []

        fi = fmt["FontIdx"] if fmt["FontIdx"] >= 0 else 0
        if fi in font_names and font_names[fi] != "default":
            parts.append(font_names[fi])

        bd = get_border_desc(fmt)
        if bd["Border"] != "none":
            if bd["Border"] == "all":
                parts.append("bordered")
            else:
                parts.append(f"border-{bd['Border']}")

        if fmt["HA"] == "Center":
            parts.append("center")
        elif fmt["HA"] == "Right":
            parts.append("right")
        if fmt["VA"] == "Center":
            parts.append("vcenter")
        elif fmt["VA"] == "Top":
            parts.append("vtop")
        if fmt["Wrap"]:
            parts.append("wrap")
        if fmt["DataFormat"]:
            parts.append("fmt")

        if len(parts) == 0:
            return "default"
        return "-".join(parts)

    style_names = OrderedDict()
    style_defs = OrderedDict()

    for key in style_keys:
        fmt = style_keys[key]
        name = name_style(fmt)

        base_name = name
        suffix = 2
        while name in style_defs:
            name = f"{base_name}{suffix}"
            suffix += 1

        style_names[key] = name

        s_def = OrderedDict()
        fi = fmt["FontIdx"] if fmt["FontIdx"] >= 0 else 0
        if fi in font_names and font_names[fi] != "default":
            s_def["font"] = font_names[fi]
        if fmt["HA"]:
            a_map = {"Left": "left", "Center": "center", "Right": "right"}
            a = a_map.get(fmt["HA"])
            if a:
                s_def["align"] = a
        if fmt["VA"]:
            va_map = {"Top": "top", "Center": "center"}
            a = va_map.get(fmt["VA"])
            if a:
                s_def["valign"] = a
        bd = get_border_desc(fmt)
        if bd["Border"] != "none":
            s_def["border"] = bd["Border"]
            if bd["Thick"]:
                s_def["borderWidth"] = "thick"
        if fmt["Wrap"]:
            s_def["wrap"] = True
        if fmt["DataFormat"]:
            s_def["format"] = fmt["DataFormat"]
        for tag, value, _ns in fmt.get("Extra", []):
            if tag in ("containsValue", "valueType", "controlType"):
                continue
            s_def[tag] = value
        style_defs[name] = s_def

    def get_style_name(fmt_idx):
        key = format_to_style_key.get(fmt_idx)
        if key and key in style_names:
            return style_names[key]
        return "default"

    # --- 12. Build areas ---

    dsl_areas = []

    for area in named_areas:
        area_rows = []

        for global_row in range(area["BeginRow"], area["EndRow"] + 1):
            rd = row_data.get(global_row)

            if not rd or rd["Empty"]:
                area_rows.append(OrderedDict())
                continue

            dsl_row = OrderedDict()

            # Row height
            if rd["FormatIdx"] > 0:
                row_fmt = get_format(rd["FormatIdx"])
                if row_fmt and row_fmt["Height"] > 0:
                    dsl_row["height"] = row_fmt["Height"]

            # Separate content cells from gap-fill cells
            content_cells = []
            gap_cells = []

            for cell in rd["Cells"]:
                has_content = (cell["Param"] or cell["Text"] or cell.get("Value") is not None
                               or cell.get("Note") is not None)
                row_set = rd.get("ColumnSet", "")
                has_merge = ((global_row, cell['Col'], row_set) in merge_map
                             or (global_row, cell['Col'], "") in merge_map)

                if has_content or has_merge:
                    content_cells.append(cell)
                else:
                    gap_cells.append(cell)

            # Detect rowStyle
            row_style_name = None
            row_style_key = None

            if len(gap_cells) > 0:
                gap_keys = {}
                for gc in gap_cells:
                    fmt = get_format(gc["FormatIdx"])
                    gap_keys[get_style_key(fmt)] = True

                if len(gap_keys) == 1:
                    row_style_key = list(gap_keys.keys())[0]
                    if row_style_key in style_names:
                        row_style_name = style_names[row_style_key]

            if row_style_name and row_style_name != "default":
                dsl_row["rowStyle"] = row_style_name

            # Build cell list
            dsl_cells = []

            for cell in sorted(content_cells, key=lambda c: c["Col"]):
                dsl_cell = OrderedDict()
                dsl_cell["col"] = cell["Col"] + 1

                # Span/rowspan from merge
                mk = (global_row, cell['Col'], rd.get("ColumnSet", ""))
                if mk in merge_map or (global_row, cell['Col'], "") in merge_map:
                    m = merge_map.get(mk) or merge_map[(global_row, cell['Col'], "")]
                    if m["W"] > 0:
                        dsl_cell["span"] = m["W"] + 1
                    if m["H"] > 0:
                        dsl_cell["rowspan"] = m["H"] + 1

                # Style
                cell_fmt = get_format(cell["FormatIdx"])
                cell_style_key = get_style_key(cell_fmt)

                if row_style_key and cell_style_key == row_style_key:
                    pass  # Inherits rowStyle
                else:
                    sn = get_style_name(cell["FormatIdx"])
                    if sn != "default" or not row_style_name:
                        dsl_cell["style"] = sn

                # Content
                fill_type = cell_fmt["FillType"] if cell_fmt else ""

                if cell["Param"]:
                    dsl_cell["param"] = cell["Param"]
                    if cell["Detail"]:
                        dsl_cell["detail"] = cell["Detail"]
                elif fill_type == "Template" and cell["Text"]:
                    dsl_cell["template"] = cell["Text"]
                elif cell["Text"]:
                    dsl_cell["text"] = cell["Text"]
                if cell.get("Value") is not None:
                    dsl_cell["value"] = cell["Value"]
                if cell.get("Note") is not None:
                    dsl_cell["note"] = cell["Note"]
                if cell_fmt and cell_fmt.get("ContainsValue"):
                    if cell_fmt.get("ValueType"):
                        dsl_cell["valueType"] = cell_fmt["ValueType"]
                    control = cell_fmt.get("ControlType")
                    if control == "35af3d93-d7c7-4a2e-a8eb-bac87a1a3f26":
                        dsl_cell["controlType"] = "checkbox"
                    elif control:
                        dsl_cell["controlType"] = "input"

                dsl_cells.append(dsl_cell)

            if len(dsl_cells) > 0:
                dsl_row["cells"] = dsl_cells
            area_rows.append(dsl_row)

        # Compress consecutive empty rows ({}) into { empty = N }
        compressed_rows = []
        empty_run = 0
        for r in area_rows:
            if len(r) == 0:
                empty_run += 1
            else:
                if empty_run > 0:
                    if empty_run == 1:
                        compressed_rows.append(OrderedDict())
                    else:
                        compressed_rows.append(OrderedDict([("empty", empty_run)]))
                    empty_run = 0
                compressed_rows.append(r)
        if empty_run > 0:
            if empty_run == 1:
                compressed_rows.append(OrderedDict())
            else:
                compressed_rows.append(OrderedDict([("empty", empty_run)]))

        dsl_areas.append(OrderedDict([
            ("name", area["Name"]),
            ("rows", compressed_rows),
        ]))

    # A layout without named areas still has a grid: emit one unnamed area covering the rows
    if not dsl_areas and row_data:
        covered = sorted(row_data)
        area_rows = []
        for r in range(covered[0], covered[-1] + 1):
            rd = row_data.get(r)
            if rd is None:
                continue
            dsl_row = OrderedDict()
            if rd.get("ColumnSet"):
                dsl_row["columnSet"] = rd["ColumnSet"]
            if rd["FormatIdx"] > 0:
                fmt = get_format(rd["FormatIdx"])
                if fmt:
                    key = get_style_key(fmt)
                    if key in style_names and style_names[key] != "default":
                        dsl_row["rowStyle"] = style_names[key]
            cell_list = []
            for cell in sorted(rd["Cells"], key=lambda c: c["Col"]):
                if cell.get("Value") is None and cell.get("Text") is None and cell.get("Param") is None:
                    continue
                dsl_cell = OrderedDict([("col", cell["Col"] + 1)])
                mk = (r, cell["Col"], rd.get("ColumnSet", ""))
                merge = merge_map.get(mk) or merge_map.get((r, cell["Col"], ""))
                if merge:
                    if merge["W"] > 0:
                        dsl_cell["span"] = merge["W"] + 1
                    if merge["H"] > 0:
                        dsl_cell["rowspan"] = merge["H"] + 1
                cell_fmt = get_format(cell["FormatIdx"])
                if cell_fmt:
                    key = get_style_key(cell_fmt)
                    if key in style_names and style_names[key] != "default":
                        dsl_cell["style"] = style_names[key]
                if cell["Param"]:
                    dsl_cell["param"] = cell["Param"]
                elif cell.get("Text") is not None:
                    dsl_cell["text"] = cell["Text"]
                if cell.get("Value") is not None:
                    dsl_cell["value"] = cell["Value"]
                if cell.get("Note") is not None:
                    dsl_cell["note"] = cell["Note"]
                if cell_fmt and cell_fmt.get("ContainsValue"):
                    if cell_fmt.get("ValueType"):
                        dsl_cell["valueType"] = cell_fmt["ValueType"]
                    control = cell_fmt.get("ControlType")
                    if control == "35af3d93-d7c7-4a2e-a8eb-bac87a1a3f26":
                        dsl_cell["controlType"] = "checkbox"
                    elif control:
                        dsl_cell["controlType"] = "input"
                cell_list.append(dsl_cell)
            if cell_list:
                dsl_row["cells"] = cell_list
            area_rows.append(dsl_row)
        dsl_areas.append(OrderedDict([("rows", area_rows)]))

    # --- 13. Compress columnWidths ---

    def compress_layout_widths(widths, default):
        compressed = OrderedDict()
        if not widths:
            return compressed
        width_to_cols = {}
        for col0, width in widths.items():
            if width == default:
                continue
            width_to_cols.setdefault(width, []).append(str(col0 + 1))
        for width, cols in width_to_cols.items():
            cols_sorted = sorted(cols, key=int)
            ranges = []
            range_start = cols_sorted[0]
            range_prev = cols_sorted[0]
            for i in range(1, len(cols_sorted)):
                if int(cols_sorted[i]) == int(range_prev) + 1:
                    range_prev = cols_sorted[i]
                else:
                    ranges.append(range_start if range_start == range_prev
                                  else f"{range_start}-{range_prev}")
                    range_start = cols_sorted[i]
                    range_prev = cols_sorted[i]
            ranges.append(range_start if range_start == range_prev
                          else f"{range_start}-{range_prev}")
            for rng in ranges:
                compressed[rng] = width
        return compressed

    compressed_widths = compress_layout_widths(default_layout["widths"], default_width)

    # --- 14. Build fonts output ---

    fonts_out = OrderedDict()
    for name, f in font_defs.items():
        f_out = OrderedDict()
        if f.get("Ref"):
            f_out["ref"] = f["Ref"]
            fonts_out[name] = f_out
            continue
        f_out["face"] = f["Face"]
        f_out["size"] = f["Size"]
        if f["Bold"]:
            f_out["bold"] = True
        if f["Italic"]:
            f_out["italic"] = True
        if f["Underline"]:
            f_out["underline"] = True
        if f["Strikeout"]:
            f_out["strikeout"] = True
        fonts_out[name] = f_out

    # --- 15. Assemble result ---

    result = OrderedDict()
    result["columns"] = total_columns
    result["defaultWidth"] = default_width
    if len(compressed_widths) > 0:
        result["columnWidths"] = compressed_widths
    extra_sets = OrderedDict()
    for set_id, layout in column_layouts.items():
        if not set_id:
            continue
        entry = OrderedDict()
        entry["columns"] = layout["columns"]
        set_widths = compress_layout_widths(layout["widths"], default_width)
        if set_widths:
            entry["columnWidths"] = set_widths
        extra_sets[set_id] = entry
    if extra_sets:
        result["columnSets"] = extra_sets

    # Remove empty "default" style
    if "default" in style_defs and len(style_defs["default"]) == 0:
        del style_defs["default"]

    # Remove unused styles
    used_styles = set()
    for a in dsl_areas:
        for r in a["rows"]:
            if "rowStyle" in r:
                used_styles.add(r["rowStyle"])
            if "cells" in r:
                for c in r["cells"]:
                    if "style" in c:
                        used_styles.add(c["style"])
    to_remove = [s for s in style_defs if s not in used_styles]
    for s in to_remove:
        del style_defs[s]

    result["fonts"] = fonts_out
    result["styles"] = style_defs
    result["areas"] = dsl_areas

    # --- 15b. Pictures, drawings, print settings, header/footer, groups, named areas ---
    pictures_out = OrderedDict()
    picture_index_names = {}
    for pic in findall(root, "d:picture"):
        index = int_of(find(pic, "d:index"))
        node = find(pic, "d:picture")
        name = f"pic{index + 1}"
        entry = OrderedDict()
        if node is not None:
            if node.get("ref"):
                entry["ref"] = node.get("ref")
                name = node.get("ref").split(":")[-1] or name
            elif node.text is not None:
                entry["data"] = "".join(node.itertext()).strip()
            if node.get("t") == "true" or node.get("t") == "1":
                if node.get("tx") is not None and node.get("ty") is not None:
                    entry["transparent"] = {"x": int(node.get("tx")), "y": int(node.get("ty"))}
                else:
                    entry["transparent"] = True
        pictures_out[name] = entry
        picture_index_names[index + 1] = name
    if pictures_out:
        result["pictures"] = pictures_out

    drawings_out = []
    for drawing in findall(root, "d:drawing"):
        item = OrderedDict()
        drawing_type = text_of(find(drawing, "d:drawingType")) or "Picture"
        item["type"] = drawing_type
        name = text_of(find(drawing, "d:name"))
        if name:
            item["name"] = name
        picture_idx = int_of(find(drawing, "d:pictureIndex"))
        if picture_idx and picture_idx in picture_index_names:
            item["picture"] = picture_index_names[picture_idx]
        begin = OrderedDict()
        begin["row"] = int_of(find(drawing, "d:beginRow")) + 1
        begin["col"] = int_of(find(drawing, "d:beginColumn")) + 1
        if int_of(find(drawing, "d:beginRowOffset")):
            begin["dy"] = int_of(find(drawing, "d:beginRowOffset"))
        if int_of(find(drawing, "d:beginColumnOffset")):
            begin["dx"] = int_of(find(drawing, "d:beginColumnOffset"))
        end = OrderedDict()
        end["row"] = int_of(find(drawing, "d:endRow")) + 1
        end["col"] = int_of(find(drawing, "d:endColumn")) + 1
        if int_of(find(drawing, "d:endRowOffset")):
            end["dy"] = int_of(find(drawing, "d:endRowOffset"))
        if int_of(find(drawing, "d:endColumnOffset")):
            end["dx"] = int_of(find(drawing, "d:endColumnOffset"))
        item["begin"] = begin
        item["end"] = end
        if drawing_type == "Text":
            item["text"] = text_of(find(drawing, "d:text/v8:item/v8:content"))
        drawings_out.append(item)
    if drawings_out:
        result["drawings"] = drawings_out

    print_node = find(root, "d:printSettings")
    if print_node is not None:
        print_settings = OrderedDict()
        for tag in ("pageOrientation", "scale", "collate", "copies", "perPage",
                    "topMargin", "leftMargin", "bottomMargin", "rightMargin",
                    "headerSize", "footerSize", "fitToPage", "blackAndWhite",
                    "printerName", "paper", "paperSource", "pageWidth", "pageHeight",
                    "duplexType", "pagePlacementAlternation", "firstPageNumber"):
            value = text_of(find(print_node, "d:" + tag))
            if not value:
                continue
            if value in ("true", "false"):
                print_settings[tag] = value == "true"
            elif re.match(r'^-?\d+$', value):
                print_settings[tag] = int(value)
            else:
                print_settings[tag] = value
        if print_settings:
            result["printSettings"] = print_settings

    for key in ("header", "footer"):
        block = OrderedDict()
        for slot in ("left", "center", "right"):
            value = text_of(find(root, f"d:{slot}{key.capitalize()}/d:tl/v8:item/v8:content"))
            if value:
                block[slot] = value
        if block:
            result[key] = block

    for tag, key in (("vg", "rowGroups"), ("hg", "columnGroups")):
        groups = []
        for group in findall(root, "d:" + tag):
            begin = int_of(find(group, "d:b"))
            end = int_of(find(group, "d:e")) or begin
            item = OrderedDict()
            item["rows" if tag == "vg" else "cols"] = str(begin) if begin == end else f"{begin}-{end}"
            name = text_of(find(group, "d:name"))
            if name:
                item["name"] = name
            groups.append(item)
        if groups:
            result[key] = groups

    named_areas_out = []
    for ni_node in findall(root, "d:namedItem"):
        if ni_node.get(f"{{{XSI_NS}}}type") != "NamedItemCells":
            continue
        area_node = find(ni_node, "d:area")
        begin_row = int_of(find(area_node, "d:beginRow"))
        end_row = int_of(find(area_node, "d:endRow"))
        begin_col = int_of(find(area_node, "d:beginColumn"))
        end_col = int_of(find(area_node, "d:endColumn"))
        item = OrderedDict()
        item["name"] = text_of(find(ni_node, "d:name"))
        if begin_row >= 0:
            item["rows"] = str(begin_row + 1) if begin_row == end_row else f"{begin_row + 1}-{end_row + 1}"
        if begin_col >= 0:
            item["cols"] = str(begin_col + 1) if begin_col == end_col else f"{begin_col + 1}-{end_col + 1}"
        columns_id = text_of(find(area_node, "d:columnsID")) if area_node is not None else ""
        if columns_id:
            item["columnSet"] = columns_id
        if item.get("name") and (item.get("rows") or item.get("cols")):
            named_areas_out.append(item)
    if named_areas_out:
        result["namedAreas"] = named_areas_out

    # --- 16. Convert to JSON ---

    json_str = json.dumps(result, ensure_ascii=False, indent=2)

    # --- 17. Output ---

    if output_path:
        abs_path = os.path.join(os.getcwd(), output_path) if not os.path.isabs(output_path) else output_path
        guarded_path = check_output_path(abs_path, template_path)
        write_atomic(guarded_path, json_str)
        print(f"[OK] Decompiled: {output_path}")
    else:
        print(json_str)

    print(f"     Areas: {len(named_areas)}, Rows: {len(row_data)}, Columns: {total_columns}", file=sys.stderr)
    print(f"     Fonts: {len(font_defs)}, Styles: {len(style_defs)}, Merges: {len(merge_map)}", file=sys.stderr)


if __name__ == "__main__":
    main()
