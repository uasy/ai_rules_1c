#!/usr/bin/env python3
# mxl-render v1.2 — draw a 1C spreadsheet layout (Template.xml) as a PNG sketch and
# estimate how its width prints on A4.
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
"""Approximate Linux backend for mxl-render.

The canonical tool is Windows-only (GDI+). This port draws the same layout as an
SVG document and rasterises it with an existing headless Chrome/Chromium. Text
metrics are the browser's, not GDI+, so the PNG is an *approximate sketch*: the
width/A4 verdict is computed from the layout's platform units, never from pixels.

No packages are installed and nothing is fetched: the HTML has no external
references, fonts are restricted to local family names, and pictures are not
drawn (as in the canonical header). The browser is started with shell=False and
without any sandbox-disabling flag; its temporary output becomes the requested
PNG only after a successful run.
"""

from __future__ import annotations

import argparse
import html
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

from lxml import etree

D_NS = "http://v8.1c.ru/8.2/data/spreadsheet"
V8_NS = "http://v8.1c.ru/8.1/data/core"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
NS = {"d": D_NS, "v8": V8_NS, "xsi": XSI_NS}

PX_PER_UNIT = 0.875          # 1/8 character, 7/8 px at 96 dpi
MM_PER_UNIT = 0.2315         # measured against 1C page breaking
A4_PORTRAIT = 820
A4_LANDSCAPE = 1196
MAX_WIDTH_PX = 20000
CHROME_TIMEOUT = 60


def run_error(message):
    print(message, file=sys.stderr)
    sys.exit(1)


def resolve_template(args):
    template_path = args.TemplatePath
    if not template_path:
        if not args.ProcessorName or not args.TemplateName:
            run_error("Specify -TemplatePath or both -ProcessorName and -TemplateName")
        template_path = os.path.join(args.SrcDir, args.ProcessorName, "Templates",
                                     args.TemplateName, "Ext", "Template.xml")
    if os.path.isdir(template_path):
        template_path = os.path.join(template_path, "Ext", "Template.xml")
    if not os.path.exists(template_path) and os.path.basename(template_path) == "Template.xml":
        candidate = os.path.join(os.path.dirname(template_path), "Ext", "Template.xml")
        if os.path.exists(candidate):
            template_path = candidate
    # A template descriptor exists as a file, so it is redirected whether or not it exists
    if template_path.endswith(".xml") and os.path.basename(template_path) != "Template.xml":
        stem = os.path.splitext(os.path.basename(template_path))[0]
        candidate = os.path.join(os.path.dirname(template_path), stem, "Ext", "Template.xml")
        if os.path.exists(candidate):
            template_path = candidate
    if not os.path.exists(template_path):
        run_error(f"File not found: {template_path}")
    return os.path.abspath(template_path)


def parse_layout(path):
    parser = etree.XMLParser(resolve_entities=False, no_network=True,
                             load_dtd=False, remove_blank_text=True)
    try:
        document = etree.parse(path, parser)
    except (etree.XMLSyntaxError, OSError) as exc:
        run_error(f"[ERROR] Cannot read XML: {exc}")
    root = document.getroot()
    if root.tag != f"{{{D_NS}}}document":
        run_error(f"Not a spreadsheet document layout (root <{root.tag}>): {path}")
    return root


def text_of(node, xpath):
    found = node.find(xpath, NS)
    return found.text if found is not None and found.text is not None else ""


def number_of(value, default=0.0):
    try:
        return float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return default


def safe_color(value):
    """Only local colour syntax; a URL or a remote reference is never passed to SVG/CSS."""
    if not value:
        return None
    value = value.strip()
    if re.fullmatch(r"#[0-9A-Fa-f]{6}", value):
        return value
    if value.startswith(("style:", "web:", "win:")):
        return None  # palette colour names are not resolved outside 1C
    return None


def safe_font(face):
    face = (face or "Arial").strip()
    if not re.fullmatch(r"[A-Za-zА-Яа-яЁё0-9 ._-]{1,64}", face):
        return "Arial"
    return face


def load_palettes(root):
    fonts = []
    for node in root.findall("d:font", NS):
        size = number_of(node.get("height"), 10.0) or 10.0
        fonts.append({
            "face": safe_font(node.get("faceName")),
            "size": size,
            "bold": node.get("bold") == "true",
            "italic": node.get("italic") == "true",
            "underline": node.get("underline") == "true",
        })
    lines = []
    for node in root.findall("d:line", NS):
        width = int(number_of(node.get("width"), 1)) or 1
        style = node.find("v8ui:style", {"v8ui": "http://v8.1c.ru/8.1/data/ui"})
        lines.append({"width": width, "style": style.text if style is not None and style.text else "Solid"})
    formats = []
    for node in root.findall("d:format", NS):
        props = {}
        for child in node:
            if not isinstance(child.tag, str):
                continue
            if len([c for c in child if isinstance(c.tag, str)]) > 0:
                continue
            props[etree.QName(child).localname] = (child.text or "").strip()
        formats.append(props)
    return fonts, lines, formats


def load_sets(root):
    """Column sets keyed by id ('' is the default set); widths in platform units."""
    sets = {}
    default_size = 0
    for cols in root.findall("d:columns", NS):
        size = int(number_of(text_of(cols, "d:size"), 0))
        set_id = text_of(cols, "d:id")
        widths = {}
        for item in cols.findall("d:columnsItem", NS):
            index = int(number_of(text_of(item, "d:index"), 0))
            width = int(number_of(text_of(item, "d:column/d:width"), 0))
            if width > 0:
                widths[index] = width
        if not set_id:
            default_size = size
        sets.setdefault(set_id, {"size": size, "widths": widths})
    if "" not in sets:
        sets[""] = {"size": default_size, "widths": {}}
    return sets


def load_rows(root, sets, default_width):
    rows = {}
    max_row = -1
    for item in root.findall("d:rowsItem", NS):
        index = int(number_of(text_of(item, "d:index"), 0))
        index_to = int(number_of(text_of(item, "d:indexTo"), index))
        row = item.find("d:row", NS)
        if row is None:
            continue
        row_format = int(number_of(text_of(row, "d:formatIndex"), 0))
        set_id = text_of(row, "d:columnsID")
        cells = {}
        column = -1
        for group in row.findall("d:c", NS):
            explicit = text_of(group, "d:i")
            column = int(number_of(explicit, 0)) if explicit else column + 1
            cell = group.find("d:c", NS)
            if cell is None:
                continue
            texts = []
            for lang_item in cell.findall("d:tl/v8:item", NS):
                lang = text_of(lang_item, "v8:lang")
                content = text_of(lang_item, "v8:content")
                texts.append((lang, content))
            text = next((content for lang, content in texts if lang in ("ru", "en")), None)
            if text is None and texts:
                text = texts[0][1]
            cells[column] = {
                "format": int(number_of(text_of(cell, "d:f"), 0)),
                "parameter": text_of(cell, "d:parameter"),
                "text": text,
            }
        for row_index in range(index, index_to + 1):
            rows[row_index] = {"format": row_format, "set": set_id, "cells": cells}
        max_row = max(max_row, index_to)
    height = int(number_of(text_of(root, "d:height"), 0))
    return rows, max(height, max_row + 1)


def load_merges(root):
    anchors = {}
    covered = set()
    for node in root.findall("d:merge", NS):
        row = int(number_of(text_of(node, "d:r"), 0))
        col = int(number_of(text_of(node, "d:c"), 0))
        width = int(number_of(text_of(node, "d:w"), 0))
        height = int(number_of(text_of(node, "d:h"), 0))
        if min(row, col, width, height) < 0:
            continue
        set_id = text_of(node, "d:columnsID")
        anchors[(row, col)] = {"w": width, "h": height, "set": set_id}
        for r in range(row, row + height + 1):
            for c in range(col, col + width + 1):
                if (r, c) != (row, col):
                    covered.add((r, c, set_id))
    return anchors, covered


def load_areas(root):
    areas = []
    for node in root.findall("d:namedItem", NS):
        if node.get(f"{{{XSI_NS}}}type") != "NamedItemCells":
            continue
        area = node.find("d:area", NS)
        if area is None:
            continue
        kind = text_of(area, "d:type") or "Rows"
        areas.append({
            "name": text_of(node, "d:name"),
            "type": kind,
            "r1": int(number_of(text_of(area, "d:beginRow"), 0)),
            "r2": int(number_of(text_of(area, "d:endRow"), 0)),
            "c1": int(number_of(text_of(area, "d:beginColumn"), 0)),
            "c2": int(number_of(text_of(area, "d:endColumn"), 0)),
        })
    return areas


def escape_xml(value):
    return html.escape(str(value), quote=False)


def escape_attr(value):
    return html.escape(str(value), quote=True)


def build_svg(root, area_name=None, zoom=1.0, max_height=None):
    fonts, lines, formats = load_palettes(root)
    sets = load_sets(root)
    default_width = 72
    default_fmt = int(number_of(text_of(root, "d:defaultFormatIndex"), 0))
    rows, row_count = load_rows(root, sets, default_width)
    merges, covered = load_merges(root)
    areas = load_areas(root)
    if area_name:
        area = next((a for a in areas if a["name"] == area_name), None)
        if area is None:
            run_error(f"Area '{area_name}' not found. Named areas: " +
                      ", ".join(a["name"] for a in areas))
        if area["type"] == "Rows":
            row_range = (max(0, area["r1"]), area["r2"])
            col_range = None
        else:
            col_range = (area["c1"], area["c2"])
            row_range = None
    else:
        row_range = col_range = None

    # Widths: the default set, or the first set used by a row
    set_id = ""
    for row in rows.values():
        set_id = row.get("set") or ""
        break
    active = sets.get(set_id) or sets[""]
    # used columns: explicit columnsItem indexes, cells and merges
    used = max([active["size"]] + [i + 1 for i in active["widths"]])
    for row in rows.values():
        if row.get("cells"):
            used = max(used, max(row["cells"]) + 1)
    for (r, c), merge in merges.items():
        used = max(used, c + merge["w"] + 1)
    if col_range:
        used = min(used, col_range[1] + 1)
        first_col = max(0, col_range[0])
    else:
        first_col = 0
    widths = [active["widths"].get(i, default_width) for i in range(used)]
    x = [0.0]
    for width in widths:
        x.append(x[-1] + width * PX_PER_UNIT * zoom)
    total_width = x[-1]
    if total_width > MAX_WIDTH_PX:
        run_error(f"Layout width {total_width:.0f} px exceeds the {MAX_WIDTH_PX} px limit")
    row_indices = sorted(rows)
    if row_range:
        row_indices = [r for r in row_indices if row_range[0] <= r <= row_range[1]]
    if not row_indices:
        run_error("Layout has no rows to draw")

    # Row heights come from rowsItem/row/height (XML points x 4; px = height / 3)
    heights = {}
    for item in root.findall("d:rowsItem", NS):
        index = int(number_of(text_of(item, "d:index"), 0))
        index_to = int(number_of(text_of(item, "d:indexTo"), index))
        row = item.find("d:row", NS)
        if row is None:
            continue
        h = number_of(text_of(row, "d:height"), 0)
        px = (h / 3.0) if h > 0 else 18.0
        for r in range(index, index_to + 1):
            heights[r] = px
    y = [0.0]
    truncated = False
    for r in row_indices:
        next_y = y[-1] + heights.get(r, 18.0) * zoom
        if max_height is not None and next_y > max_height and len(y) > 1:
            truncated = True
            break
        y.append(next_y)
    row_indices = row_indices[:len(y) - 1]

    def cell_format(row, col):
        row_info = rows.get(row, {})
        cell = row_info.get("cells", {}).get(col)
        index = cell["format"] if cell else row_info.get("format", 0)
        if not index:
            index = default_fmt
        return formats[index - 1] if 1 <= index <= len(formats) else {}

    def line_width(index):
        try:
            idx = int(index)
        except (TypeError, ValueError):
            return 0
        if 1 <= idx <= len(lines):
            return max(1.0, lines[idx - 1]["width"] * zoom)
        return 0

    def cell_text(row, col):
        cell = rows.get(row, {}).get("cells", {}).get(col)
        if not cell:
            return ""
        if cell.get("text"):
            return cell["text"]
        if cell.get("parameter"):
            return f"<{cell['parameter']}>"
        return ""

    def anchor_for(row, col):
        merge = merges.get((row, col))
        if merge:
            return merge
        return None

    def is_covered(row, col):
        if (row, col, "") in covered or (row, col, set_id) in covered:
            return True
        for key in covered:
            if key[0] == row and key[1] == col:
                return True
        return False

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{total_width:.0f}" '
        f'height="{y[-1]:.0f}" viewBox="0 0 {total_width:.0f} {y[-1]:.0f}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
    ]
    # fills
    for r_i, row in enumerate(row_indices):
        for c in range(first_col, used):
            if is_covered(row, c):
                continue
            fmt = cell_format(row, c)
            fill = safe_color(fmt.get("backColor"))
            if fill:
                parts.append(f'<rect x="{x[c]:.2f}" y="{y[r_i]:.2f}" '
                             f'width="{x[c + 1] - x[c]:.2f}" height="{y[r_i + 1] - y[r_i]:.2f}" '
                             f'fill="{fill}"/>')
    # borders and text
    for r_i, row in enumerate(row_indices):
        for c in range(first_col, used):
            if is_covered(row, c):
                continue
            fmt = cell_format(row, c)
            merge = anchor_for(row, c)
            c2 = min(used - 1, c + merge["w"]) if merge else c
            r2_index = min(len(row_indices) - 1, r_i + (merge["h"] if merge else 0))
            x1, x2 = x[c], x[c2 + 1]
            y1 = y[r_i]
            y2 = y[r2_index + 1]
            for border, (bx1, by1, bx2, by2) in (
                ("leftBorder", (x1, y1, x1, y2)),
                ("rightBorder", (x2, y1, x2, y2)),
                ("topBorder", (x1, y1, x2, y1)),
                ("bottomBorder", (x1, y2, x2, y2)),
            ):
                width = line_width(fmt.get(border))
                if width:
                    parts.append(f'<line x1="{bx1:.2f}" y1="{by1:.2f}" x2="{bx2:.2f}" '
                                 f'y2="{by2:.2f}" stroke="#000000" stroke-width="{width:.2f}"/>')
            text = cell_text(row, c)
            if not text:
                continue
            font = fonts[min(len(fonts) - 1, max(0, int(number_of(fmt.get("font"), 1)) - 1))] if fonts else None
            size = (font["size"] if font else 10.0) * zoom * 96 / 72
            weight = "bold" if font and font["bold"] else "normal"
            style = "italic" if font and font["italic"] else "normal"
            align = fmt.get("horizontal", "Left")
            anchor = {"Center": "middle", "Right": "end"}.get(align, "start")
            tx = {"Center": (x1 + x2) / 2, "Right": x2 - 1}.get(align, x1 + 1)
            ty = (y1 + y2) / 2 + size * 0.35
            parts.append(
                f'<text x="{tx:.2f}" y="{ty:.2f}" text-anchor="{anchor}" '
                f'font-family="{escape_attr(safe_font(font["face"] if font else "Arial"))}" '
                f'font-size="{size:.2f}" font-weight="{weight}" font-style="{style}" '
                f'fill="#000000">{escape_xml(text)}</text>')
    parts.append("</svg>")
    return "\n".join(parts), total_width, y[-1], truncated


def width_report(root, total_width, svg_height, truncated, max_height):
    units = round(total_width / PX_PER_UNIT)
    width_mm = units * MM_PER_UNIT
    lines = ["Width (whole layout):",
             (f"  layout: {units} units, about {round(width_mm)} mm "
              "(1 unit = 1/8 character = 0.2315 mm, measured against 1C page breaking)")]
    if units <= A4_PORTRAIT:
        target = "within the portrait target"
    elif units <= A4_LANDSCAPE:
        target = f"within the landscape target only ({units} > {A4_PORTRAIT})"
    else:
        target = f"wider than both targets ({units} > {A4_LANDSCAPE})"
    lines.append(f"  A4 targets: portrait {A4_PORTRAIT}, landscape {A4_LANDSCAPE} units - {target}")
    if truncated:
        lines.append(f"Rows: TRUNCATED at -MaxHeight {max_height} px "
                     "- draw one area with -Area, or raise -MaxHeight")
    return lines


def find_chrome():
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        path = shutil.which(name)
        if path:
            return path
    return None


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
    # No dump around it: protect the input file itself, nothing else
    return None, set()


def check_output_path(output_path, source_path):
    if not output_path:
        run_error("Specify -OutputPath for the PNG")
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
        run_error(f"Refusing to write the PNG inside the source tree ({source_root}); "
                  "choose an output path outside the dump/object")
    for protected in sorted(protected_files):
        if output_real == protected:
            run_error(f"Refusing to overwrite the owner descriptor ({protected}) with the PNG")
    if output_real == canonical_path(source_path):
        run_error("Refusing to overwrite the source Template.xml with the PNG")
    # lexists also catches a broken symbolic link, which exists() reports as absent
    if os.path.lexists(output):
        if os.path.islink(output):
            run_error("Refusing to write the PNG through a symbolic link")
        try:
            stat = os.stat(output)
            if stat.st_nlink > 1:
                run_error("Refusing to write the PNG over a hard-linked file (nlink > 1)")
        except FileNotFoundError:
            pass
        except OSError as exc:
            # The audit itself failed: refuse rather than assume the target is safe
            run_error(f"Refusing to write the PNG: cannot inspect the target ({exc})")
        for protected in sorted(protected_files):
            if os.path.exists(protected) and os.path.samefile(output, protected):
                run_error(f"Refusing to overwrite the owner descriptor ({protected}) with the PNG")
        try:
            if os.path.samefile(output, source_path):
                run_error("Refusing to overwrite the source Template.xml with the PNG")
        except FileNotFoundError:
            pass
        except OSError as exc:
            run_error(f"Refusing to write the PNG: cannot inspect the target ({exc})")
    return output


def parse_png(path, expected_width, expected_height):
    """Validate PNG signature, chunk CRCs, IHDR dimensions and IEND; no decoder needed."""
    with open(path, "rb") as handle:
        data = handle.read()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        run_error("Chrome produced an invalid PNG (signature); nothing was written")
    position = 8
    width = height = None
    saw_header = False
    saw_end = False
    while position + 8 <= len(data):
        length = struct.unpack(">I", data[position:position + 4])[0]
        chunk_type = data[position + 4:position + 8]
        end = position + 12 + length
        if end > len(data):
            run_error("Chrome produced a truncated PNG; nothing was written")
        chunk_data = data[position + 8:position + 8 + length]
        crc = struct.unpack(">I", data[position + 8 + length:end])[0]
        if zlib.crc32(chunk_type + chunk_data) & 0xFFFFFFFF != crc:
            run_error("Chrome produced a PNG with a bad chunk CRC; nothing was written")
        if chunk_type == b"IHDR":
            if length < 8:
                run_error("Chrome produced a PNG with a bad IHDR; nothing was written")
            width, height = struct.unpack(">II", chunk_data[:8])
            saw_header = True
        elif chunk_type == b"IEND":
            saw_end = True
            break
        position = end
    if not saw_header or not saw_end:
        run_error("Chrome produced an incomplete PNG; nothing was written")
    if (width, height) != (int(expected_width), int(expected_height)):
        run_error(f"Chrome PNG is {width}x{height}, expected {int(expected_width)}x{int(expected_height)}; "
                  "nothing was written")
    return width, height


def render_png(html_text, output_path, width, height, chrome=None):
    """Render HTML with headless Chrome; the output appears only after success."""
    chrome = chrome or find_chrome()
    if not chrome:
        run_error("No Chrome/Chromium found: the approximate PNG backend needs an "
                  "existing browser. Nothing was written.")
    output = os.path.abspath(output_path)
    output_dir = os.path.dirname(output) or os.getcwd()
    os.makedirs(output_dir, exist_ok=True)
    temp_dir = tempfile.mkdtemp(prefix="mxl-render-", dir=output_dir)
    try:
        html_path = os.path.join(temp_dir, "layout.html")
        png_path = os.path.join(temp_dir, "shot.png")
        profile_dir = os.path.join(temp_dir, "profile")
        with open(html_path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(html_text)
        command = [
            chrome,
            "--headless",
            "--disable-gpu",
            "--hide-scrollbars",
            "--force-device-scale-factor=1",
            f"--user-data-dir={profile_dir}",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-default-apps",
            "--disable-extensions",
            "--disable-sync",
            "--metrics-recording-only",
            "--no-first-run",
            f"--window-size={int(width)},{int(height)}",
            f"--screenshot={png_path}",
            Path(html_path).as_uri(),
        ]
        env = dict(os.environ)
        env["HOME"] = temp_dir
        env.pop("http_proxy", None)
        env.pop("https_proxy", None)
        try:
            completed = subprocess.run(command, shell=False, capture_output=True,
                                       timeout=CHROME_TIMEOUT, env=env)
        except subprocess.TimeoutExpired:
            run_error(f"Chrome did not finish within {CHROME_TIMEOUT} s; nothing was written")
        except OSError as exc:
            run_error(f"Cannot start Chrome: {exc}; nothing was written")
        if completed.returncode != 0:
            detail = (completed.stderr or b"").decode("utf-8", "replace").strip()
            run_error("Chrome failed"
                      + (f" (sandbox/runtime): {detail}" if detail else "")
                      + "; nothing was written")
        if not os.path.exists(png_path):
            run_error("Chrome produced no screenshot; nothing was written")
        parse_png(png_path, width, height)
        os.replace(png_path, output)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description="Render a 1C spreadsheet layout as a PNG sketch",
                                     allow_abbrev=False)
    parser.add_argument("-TemplatePath", "-Path", default="")
    parser.add_argument("-ProcessorName", default="")
    parser.add_argument("-TemplateName", default="")
    parser.add_argument("-SrcDir", default="src")
    parser.add_argument("-OutputPath", default="")
    parser.add_argument("-Area", default="")
    parser.add_argument("-Zoom", type=float, default=1.0)
    parser.add_argument("-MaxHeight", type=int, default=16000)
    args = parser.parse_args(argv)
    if args.Zoom <= 0 or args.Zoom > 4:
        run_error("-Zoom must be greater than 0 and at most 4")
    if args.MaxHeight < 200:
        run_error("-MaxHeight must be at least 200 pixels")
    source = resolve_template(args)
    root = parse_layout(source)
    output = check_output_path(args.OutputPath, source) if args.OutputPath else None
    svg, width, height, truncated = build_svg(root, args.Area or None, args.Zoom,
                                              args.MaxHeight)
    html_text = ("<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
                 "<style>html,body{margin:0;padding:0;background:#fff}</style></head>"
                 f"<body>{svg}</body></html>")
    for line in width_report(root, width, height, truncated, args.MaxHeight):
        print(line)
    print("Backend: approximate (headless Chrome); text metrics are not GDI+.")
    if output is None:
        run_error("Specify -OutputPath for the PNG; nothing was written")
    render_png(html_text, output, width, height)
    print(f"[OK] PNG: {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
