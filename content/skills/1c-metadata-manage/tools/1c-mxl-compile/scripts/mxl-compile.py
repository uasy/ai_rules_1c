#!/usr/bin/env python3
# mxl-compile v1.64 — Compile 1C spreadsheet from JSON
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
import argparse
import json
import uuid
import math
import os
import re
import sys

from lxml import etree


# ============================================================
# Support guard (Ext/ParentConfigurations.bin) — see docs/support-manage.md
# Shared implementation: tools/_shared/support_guard.py (Python counterpart of the
# guard built into the PowerShell scripts — same .dev.env SUPPORT_GUARD key,
# .v8-project.json is documentation-only for this guard, see docs/db-manage.md).
# ============================================================
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "_shared"))
import support_guard  # noqa: E402


def esc_xml(s):
    return s.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;').replace('"', '&quot;')


def read_json_input_file(path):
    """Read JSON by its BOM; without a BOM expect strict UTF-8 (no replacement decode)."""
    if not os.path.exists(path):
        print(f"[ERROR] File not found: {path}", file=sys.stderr)
        sys.exit(1)
    if os.path.isdir(path):
        print(f"[ERROR] Expected a JSON file, got a directory: {path}", file=sys.stderr)
        sys.exit(1)
    with open(path, "rb") as handle:
        data = handle.read()
    try:
        if data[:3] == b"\xef\xbb\xbf":
            return data[3:].decode("utf-8")
        if data[:2] == b"\xff\xfe":
            return data[2:].decode("utf-16-le")
        if data[:2] == b"\xfe\xff":
            return data[2:].decode("utf-16-be")
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        print(f"[ERROR] {path} is not valid UTF-8: {exc} - save the file as UTF-8, "
              "or add a BOM if it is UTF-16", file=sys.stderr)
        sys.exit(1)


def convert_from_json_input(text, source):
    """Parse JSON with one stderr line instead of a traceback."""
    if text is None or not text.strip():
        print(f"[ERROR] Invalid JSON in {source} (input is empty)", file=sys.stderr)
        sys.exit(1)
    try:
        return json.loads(text)
    except Exception as exc:  # noqa: BLE001 - one clear line is the whole point
        print(f"[ERROR] Invalid JSON in {source} ({exc})", file=sys.stderr)
        sys.exit(1)


def convert_to_dsl_bool(value, key, default):
    """Forgetful DSL flags: true/false, да/нет/истина/ложь, 1/0 (any case, number too)."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "да", "истина", "1"):
            return True
        if text in ("false", "нет", "ложь", "0"):
            return False
    elif isinstance(value, (int, float)):
        if value == 1:
            return True
        if value == 0:
            return False
    shown = f'"{value}"' if isinstance(value, str) else str(value)
    print(f"[ERROR] {key} = {shown}: expected true or false", file=sys.stderr)
    sys.exit(1)


def get_dsl_bool(obj, keys, default):
    """First present key from keys → DSL bool; no key or not an object → default."""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return default
    if isinstance(obj, dict):
        for key in keys:
            if key in obj:
                return convert_to_dsl_bool(obj[key], key, default)
    return default


def format_rank(version):
    """'2.20' → 220, '2.9' → 209; string comparison of versions is wrong."""
    match = re.match(r'^(\d+)\.(\d+)$', version or '')
    return int(match.group(1)) * 100 + int(match.group(2)) if match else 0


def detect_format_version(directory):
    """The <document> root has no version; take it from the dump it is written into."""
    current = directory
    for _ in range(20):
        if not current:
            break
        external = current + ".xml"
        if os.path.isfile(external):
            try:
                head = open(external, "r", encoding="utf-8-sig", errors="replace").read(2000)
            except OSError:
                head = ""
            if re.search(r"<(ExternalDataProcessor|ExternalReport)[ >]", head):
                match = re.search(r'<MetaDataObject[^>]+version="(\d+\.\d+)"', head)
                if match:
                    return match.group(1)
        config = os.path.join(current, "Configuration.xml")
        if os.path.isfile(config):
            try:
                head = open(config, "r", encoding="utf-8-sig", errors="replace").read(2000)
            except OSError:
                head = ""
            match = re.search(r'<MetaDataObject[^>]+version="(\d+\.\d+)"', head)
            if match:
                return match.group(1)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return "2.17"


def write_utf8_bom(path, content):
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        f.write(content)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description='Compile 1C spreadsheet from JSON', allow_abbrev=False)
    parser.add_argument('-JsonPath', type=str, required=True)
    parser.add_argument('-OutputPath', type=str, required=True)
    args = parser.parse_args()

    # --- 1. Load and validate JSON ---
    json_path = args.JsonPath
    if not os.path.exists(json_path):
        print(f"File not found: {json_path}", file=sys.stderr)
        sys.exit(1)

    defn = convert_from_json_input(read_json_input_file(json_path), json_path)

    if not defn.get('columns'):
        print("Required field 'columns' is missing", file=sys.stderr)
        sys.exit(1)
    if not defn.get('areas'):
        print("Required field 'areas' is missing", file=sys.stderr)
        sys.exit(1)

    total_columns = int(defn['columns'])
    default_width = int(defn['defaultWidth']) if defn.get('defaultWidth') else 10

    # --- 2. Build font palette ---
    font_map = {}   # name -> 0-based index
    font_entries = []  # list of dicts

    def add_font(name, font_def):
        # A font may be a reference to a configuration style (style:) or a system font (sys:);
        # the prefix decides kind.
        if font_def and font_def.get('ref'):
            ref = str(font_def['ref'])
            kind = 'WindowsFont' if ref.startswith('sys:') else 'StyleItem'
            font_map[name] = len(font_entries)
            font_entries.append({'Ref': ref, 'Kind': kind})
            return
        face = font_def.get('face', 'Arial') if font_def else 'Arial'
        # Font size may be fractional (8.3, 11.3); an integer stays an integer.
        raw_size = font_def.get('size', 10) if font_def else 10
        try:
            size = float(str(raw_size).replace(',', '.'))
        except (TypeError, ValueError):
            size = 10.0
        bold = 'true' if get_dsl_bool(font_def, ['bold'], False) else 'false'
        italic = 'true' if get_dsl_bool(font_def, ['italic'], False) else 'false'
        underline = 'true' if get_dsl_bool(font_def, ['underline'], False) else 'false'
        strikeout = 'true' if get_dsl_bool(font_def, ['strikeout'], False) else 'false'

        idx = len(font_entries)
        font_map[name] = idx
        font_entries.append({
            'Face': face,
            'Size': size,
            'Bold': bold,
            'Italic': italic,
            'Underline': underline,
            'Strikeout': strikeout,
        })

    # Add user-defined fonts
    has_default = False
    if defn.get('fonts'):
        for fname, fdef in defn['fonts'].items():
            if fname == 'default':
                has_default = True
            add_font(fname, fdef)

    # Ensure default font exists
    if not has_default:
        add_font('default', {'face': 'Arial', 'size': 10})

    # --- 3. Line palette (registered on demand, like the format palette) ---
    line_registry = []

    def register_line(style='Solid', width=1, kind='Cell'):
        key = (str(style), int(width), kind)
        if key not in line_registry:
            line_registry.append(key)
        return line_registry.index(key)

    thin_line_index = register_line('Solid', 1)
    thick_line_index = register_line('Solid', 2)

    # --- 4. Parse column width specs ---
    def parse_column_spec(spec):
        cols = []
        for part in spec.split(','):
            part = part.strip()
            m = re.match(r'^(\d+)-(\d+)$', part)
            if m:
                from_col = int(m.group(1))
                to_col = int(m.group(2))
                for i in range(from_col, to_col + 1):
                    cols.append(i)
            else:
                cols.append(int(part))
        return cols

    # Positional row sugar: a list is cells left to right; ">"/"|" continue the previous
    # cell; "{Name}" is a parameter; a language object is multilingual text.
    def expand_positional(cells):
        out = []
        col = 1
        for item in cells:
            if item is None:
                col += 1
                continue
            if item == '>':
                if not out:
                    print("Positional cells: '>' without a left cell", file=sys.stderr)
                    sys.exit(1)
                out[-1]['span'] = out[-1].get('span', 1) + 1
                col += 1
                continue
            if item == '|':
                if not out:
                    print("Positional cells: '|' without an upper cell", file=sys.stderr)
                    sys.exit(1)
                out[-1]['rowspan'] = out[-1].get('rowspan', 1) + 1
                col += 1
                continue
            if isinstance(item, str):
                match = re.match(r'^\{(.+)\}$', item)
                cell = {'col': col, 'param': match.group(1)} if match else {'col': col, 'text': item}
            elif isinstance(item, dict):
                if all(key not in item for key in ('col', 'text', 'param', 'template', 'detail',
                                                   'valueType', 'note', 'style')):
                    cell = {'col': col, 'text': item}
                else:
                    cell = dict(item)
                    cell.setdefault('col', col)
            else:
                cell = {'col': col, 'text': str(item)}
            out.append(cell)
            col += cell.get('span', 1)
        return out

    def expand_area_rows(area):
        rows = []
        for row in area.get('rows') or []:
            if isinstance(row, list):
                rows.append({'cells': expand_positional(row)})
            elif isinstance(row.get('cells'), list) and row['cells'] and all(
                    not isinstance(cell, dict) or 'col' not in cell for cell in row['cells']):
                row = dict(row)
                row['cells'] = expand_positional(row['cells'])
                rows.append(row)
            else:
                rows.append(row)
        return rows

    # Column layouts: the default one plus named extra layouts (deterministic UUIDs)
    column_sets = {}
    for name, spec in (defn.get('columnSets') or {}).items():
        set_id = name if re.match(r'^[0-9a-fA-F-]{36}$', name) else str(
            uuid.uuid5(uuid.NAMESPACE_URL, 'mxl-column-set:' + str(name)))
        set_columns = int(spec.get('columns') or 0)
        # Per-set default width from the page target, like the default layout: "Nx" shares
        # count as N units, absolute widths are subtracted, the rest share the remainder.
        set_default = int(spec.get('defaultWidth') or defn.get('defaultWidth') or 10)
        page_value = defn.get('page')
        target = None
        if page_value:
            text_page = str(page_value)
            target = int(text_page) if re.match(r'^\d+$', text_page) else {
                'A4-portrait': 820, 'A4-landscape': 1196}.get(text_page)
        if target and set_columns:
            units = 0.0
            absolute = 0
            specified = set()
            for key, value in (spec.get('columnWidths') or {}).items():
                for c in parse_column_spec(str(key)):
                    specified.add(c)
                    match = re.match(r'^([0-9.]+)x$', str(value))
                    if match:
                        units += float(match.group(1))
                    else:
                        absolute += int(value)
            units += sum(1 for c in range(1, set_columns + 1) if c not in specified)
            if units > 0:
                set_default = math.floor((target - absolute) / units)
        widths = {}
        for key, value in (spec.get('columnWidths') or {}).items():
            match = re.match(r'^([0-9.]+)x$', str(value))
            width = round(float(match.group(1)) * set_default) if match else int(value)
            for c in parse_column_spec(str(key)):
                widths[c] = width
        column_sets[name] = {'id': set_id, 'columns': set_columns,
                             'defaultWidth': set_default, 'widths': widths,
                             'styles': spec.get('columnStyles') or {}}

    def get_column_style(area, col, column_set):
        styles = (column_sets.get(column_set, {}).get('styles') if column_set else None) or defn.get('columnStyles') or {}
        for key, style_name in styles.items():
            if col in parse_column_spec(str(key)):
                return style_name
        return None

    # --- 4a. Auto-calculate defaultWidth from page format ---
    page_targets = {
        'A4-landscape': 1196,
        'A4-portrait': 820,
    }

    page_name = None
    target_width = None
    if defn.get('page'):
        page_name = str(defn['page'])

        if re.match(r'^\d+$', page_name):
            target_width = int(page_name)
        elif page_name in page_targets:
            target_width = page_targets[page_name]
        else:
            print(f"WARNING: Unknown page format '{page_name}'. Known: {', '.join(page_targets.keys())}, or a number.", file=sys.stderr)

        if target_width:
            total_units = 0.0
            absolute_sum = 0
            specified_cols = {}

            if defn.get('columnWidths'):
                for prop_name, prop_value in defn['columnWidths'].items():
                    val = str(prop_value)
                    cols = parse_column_spec(prop_name)
                    for c in cols:
                        specified_cols[int(c)] = True
                        m = re.match(r'^([0-9.]+)x$', val)
                        if m:
                            total_units += float(m.group(1))
                        else:
                            absolute_sum += int(val)

            for c in range(1, total_columns + 1):
                if c not in specified_cols:
                    total_units += 1.0

            if total_units > 0:
                default_width = round((target_width - absolute_sum) / total_units)

    # Build column width map: 1-based col -> width
    col_width_map = {}
    if defn.get('columnWidths'):
        for prop_name, prop_value in defn['columnWidths'].items():
            val = str(prop_value)
            m = re.match(r'^([0-9.]+)x$', val)
            if m:
                width = round(float(m.group(1)) * default_width)
            else:
                width = int(val)
            columns = parse_column_spec(prop_name)
            for c in columns:
                col_width_map[c] = width

    # --- 4b. Input-field types and pictures ---
    CONTROL_GUIDS = {'input': '381ed624-9217-4e63-85db-c4c3cb87daae',
                     'checkbox': '35af3d93-d7c7-4a2e-a8eb-bac87a1a3f26'}

    def parse_value_type(spec):
        """valueType shorthand → list of XML Type/qualifier lines (None for an empty type)."""
        spec = re.sub(r'^(?:xs:|v8:)', '', str(spec or '').strip())
        if spec == '':
            return []
        lines = []
        for part in [p.strip() for p in spec.split('+') if p.strip()]:
            prim = re.match(r'(?i)^(boolean|bool|булево)$', part)
            if prim:
                lines.append('<v8:Type>xs:boolean</v8:Type>')
                continue
            prim = re.match(r'(?i)^(string|строка)(?:\((\d+)(?:,(fix|fixed))?\))?$', part)
            if prim:
                length = prim.group(2) or '0'
                allowed = 'Fixed' if prim.group(3) else 'Variable'
                lines.append('<v8:Type>xs:string</v8:Type>')
                lines.append('<v8:StringQualifiers>')
                lines.append(f'<v8:Length>{length}</v8:Length>')
                lines.append(f'<v8:AllowedLength>{allowed}</v8:AllowedLength>')
                lines.append('</v8:StringQualifiers>')
                continue
            prim = re.match(r'(?i)^(number|decimal|numeric|число)(?:\((\d+)(?:,(\d+))?(?:,(nonneg))?\))?$', part)
            if prim:
                digits = prim.group(2) or '10'
                fraction = prim.group(3) if prim.group(3) is not None else ('0' if prim.group(2) else '2')
                sign = 'Nonnegative' if prim.group(4) else 'Any'
                lines.append('<v8:Type>xs:decimal</v8:Type>')
                lines.append('<v8:NumberQualifiers>')
                lines.append(f'<v8:Digits>{digits}</v8:Digits>')
                lines.append(f'<v8:FractionDigits>{fraction}</v8:FractionDigits>')
                lines.append(f'<v8:AllowedSign>{sign}</v8:AllowedSign>')
                lines.append('</v8:NumberQualifiers>')
                continue
            prim = re.match(r'(?i)^(date|дата|datetime|датавремя|time|время)$', part)
            if prim:
                kind = prim.group(1).lower()
                fraction = 'Date' if kind in ('date', 'дата') else ('Time' if kind in ('time', 'время') else 'DateTime')
                lines.append('<v8:Type>xs:dateTime</v8:Type>')
                lines.append('<v8:DateQualifiers>')
                lines.append(f'<v8:DateFractions>{fraction}</v8:DateFractions>')
                lines.append('</v8:DateQualifiers>')
                continue
            ref = re.match(r'^(?:([\wА-Яа-я]+)\.)?([A-Za-zА-Яа-я]+Ref)(?:\.(.+))?$', part)
            if ref:
                alias = {'СправочникСсылка': 'CatalogRef', 'ДокументСсылка': 'DocumentRef',
                         'ПеречислениеСсылка': 'EnumRef'}.get(ref.group(1), ref.group(1) or ref.group(2))
                if ref.group(3):
                    lines.append('<v8:Type xmlns:d5p1="http://v8.1c.ru/8.1/data/enterprise/current-config">'
                                 f'd5p1:{alias}.{ref.group(3)}</v8:Type>')
                else:
                    lines.append('<v8:TypeSet xmlns:d5p1="http://v8.1c.ru/8.1/data/enterprise/current-config">'
                                 f'd5p1:{alias}</v8:TypeSet>')
                continue
            print(f"Invalid valueType '{part}'", file=sys.stderr)
            sys.exit(1)
        return lines

    def control_guid(kind):
        name = str(kind or 'input').strip().lower()
        if name in ('input', 'полеввода'):
            return CONTROL_GUIDS['input']
        if name in ('checkbox', 'флажок'):
            return CONTROL_GUIDS['checkbox']
        print(f"Unknown controlType '{kind}'", file=sys.stderr)
        sys.exit(1)

    # --- 4c. Pictures palette (1-based references) ---
    picture_names = {}
    picture_entries = []
    for name, entry in (defn.get('pictures') or {}).items():
        entry = entry or {}
        ref = str(entry.get('ref') or '')
        data = entry.get('data')
        # The platform stores a picture as base64. Text is inserted verbatim, so anything
        # outside base64/whitespace would either break the XML or write a non-picture.
        if data is not None and re.search(r'[^A-Za-z0-9+/=\s]', str(data)):
            print(f"pictures[{name}]: 'data' is not base64", file=sys.stderr)
            sys.exit(1)
        transparent = entry.get('transparent')
        picture_entries.append({'Ref': ref, 'Data': data, 'Transparent': transparent})
        picture_names[name] = len(picture_entries)

    FORMAT_ORDER = ['print', 'drawingBorder',
                    'drawingHaveLeftBorder', 'drawingHaveTopBorder',
                    'drawingHaveRightBorder', 'drawingHaveBottomBorder',
                    'font', 'leftBorder', 'topBorder', 'rightBorder', 'bottomBorder',
                    'border', 'height', 'borderColor', 'width', 'autoWidthCalculation',
                    'widthWeightFactor', 'horizontalAlignment', 'verticalAlignment',
                    'textColor', 'backColor', 'patternColor', 'pattern', 'textPlacement',
                    'fillType', 'protection', 'hidden', 'textOrientation', 'detailsUse',
                    'bySelectedColumns', 'markNegatives', 'containsValue', 'valueType',
                    'format', 'controlType', 'hyperLink', 'autoMarkIncomplete', 'indent',
                    'autoIndent', 'editFormat', 'columnSizeChange', 'mask', 'picIndex',
                    'pictureSizeMode', 'picHorizontalAlignment', 'picVerticalAlignment',
                    'textPosition']
    FORMAT_ENUMS = {
        'columnSizeChange': ['Normal', 'QuickChange'],
        'detailsUse': ['Cell', 'Row', 'WithoutProcessing'],
        'horizontalAlignment': ['Auto', 'Center', 'Justify', 'Left', 'Right'],
        'pattern': ['WithoutPattern', 'Solid'] + [f'Pattern{i}' for i in range(1, 18)],
        'picHorizontalAlignment': ['Auto', 'Center', 'Left', 'Right'],
        'picVerticalAlignment': ['Bottom', 'Center', 'Top'],
        'pictureSizeMode': ['AutoSize', 'Proportionally', 'RealSize'],
        'textPlacement': ['Auto', 'Block', 'Cut', 'Wrap'],
        'textPosition': ['Auto', 'Bottom', 'Right', 'Top'],
        'verticalAlignment': ['Bottom', 'Center', 'Top'],
    }
    STYLE_SYNONYMS = {
        'align': 'horizontalAlignment', 'textalign': 'horizontalAlignment',
        'halign': 'horizontalAlignment', 'valign': 'verticalAlignment',
        'verticalalign': 'verticalAlignment', 'background': 'backColor',
        'bgcolor': 'backColor', 'color': 'textColor', 'forecolor': 'textColor',
        'borderleft': 'leftBorder', 'bordertop': 'topBorder',
        'borderright': 'rightBorder', 'borderbottom': 'bottomBorder',
        'protected': 'protection', 'отступ': 'indent', 'узор': 'pattern',
        'гиперссылка': 'hyperLink', 'ориентациятекста': 'textOrientation',
        'размещениетекста': 'textPlacement', 'цветфона': 'backColor',
        'цветтекста': 'textColor', 'цветрамки': 'borderColor', 'цветузора': 'patternColor',
        'горизонтальноеположение': 'horizontalAlignment',
        'вертикальноеположение': 'verticalAlignment', 'защита': 'protection',
    }

    def normalize_style_keys(style):
        normalized = {}
        for key, value in style.items():
            canon = STYLE_SYNONYMS.get(str(key).lower(), key)
            normalized[canon] = value
        return normalized

    def normalize_enum(tag, value):
        allowed = FORMAT_ENUMS.get(tag)
        text = str(value)
        if not allowed:
            return text
        for candidate in allowed:
            if candidate.lower() == text.lower():
                return candidate
        print(f"Invalid {tag} value '{value}'. Expected one of: {', '.join(allowed)}",
              file=sys.stderr)
        sys.exit(1)

    # --- 5. Style resolver ---
    def resolve_style(style_name, fill_type):
        font_idx = -1
        lb = -1; tb = -1; rb = -1; bb = -1
        ha = ''; va = ''; nf = ''
        wrap = False
        text_placement = ''
        colors = {}
        orientation = 0

        style_props = {}
        if style_name and defn.get('styles'):
            style = defn['styles'].get(style_name)
            if style:
                style = normalize_style_keys(style)
                # Font
                if style.get('font') and style['font'] in font_map:
                    font_idx = font_map[style['font']]

                # Borders: canonical side keys (line string/dict) or the old "border" list
                def line_index(value, default_width=1):
                    if isinstance(value, dict):
                        return register_line(value.get('style') or 'Solid',
                                             int(value.get('width') or default_width))
                    text = str(value or '').lower()
                    if text in ('thin', 'true', 'yes'):
                        return register_line('Solid', 1)
                    if text in ('thick',):
                        return register_line('Solid', 2)
                    if text in ('none', 'false', 'no', ''):
                        return -1
                    return register_line(value if value else 'Solid', default_width)

                sides = {'left': 'leftBorder', 'top': 'topBorder',
                         'right': 'rightBorder', 'bottom': 'bottomBorder'}
                for side, key in sides.items():
                    if style.get(key) is not None:
                        idx = line_index(style[key])
                        if side == 'left':
                            lb = idx
                        elif side == 'top':
                            tb = idx
                        elif side == 'right':
                            rb = idx
                        else:
                            bb = idx
                if style.get('border') is not None and style['border'] != 'none':
                    line_idx = line_index(style['border'], 2 if style.get('borderWidth') == 'thick' else 1)
                    for side in str(style['border']).split(','):
                        side = side.strip()
                        if side in ('all', 'true', 'solid'):
                            lb = line_idx; tb = line_idx; rb = line_idx; bb = line_idx
                        elif side in sides:
                            if side == 'left':
                                lb = line_idx
                            elif side == 'top':
                                tb = line_idx
                            elif side == 'right':
                                rb = line_idx
                            else:
                                bb = line_idx

                # Alignment: canonical keys plus old synonyms
                align = style.get('horizontalAlignment') or style.get('align') or style.get('halign')
                if align:
                    align_map = {'left': 'Left', 'center': 'Center', 'right': 'Right',
                                 'justify': 'Justify', 'auto': 'Auto'}
                    ha = align_map.get(str(align).lower(), '')
                valign = style.get('verticalAlignment') or style.get('valign')
                if valign:
                    valign_map = {'top': 'Top', 'center': 'Center', 'bottom': 'Bottom'}
                    va = valign_map.get(str(valign).lower(), '')

                placement = style.get('textPlacement')
                if placement:
                    text_placement = {'wrap': 'Wrap', 'cut': 'Cut', 'block': 'Block',
                                      'auto': 'Auto'}.get(str(placement).lower(), '')
                if get_dsl_bool(style, ['wrap'], False):
                    wrap = True
                    text_placement = 'Wrap'
                if style.get('textOrientation') is not None:
                    orientation = int(style['textOrientation'])
                if style.get('picIndex') is not None:
                    try:
                        pic_name = style.get('picIndex')
                        colors['picIndex'] = picture_names.get(str(pic_name), int(pic_name)) if not str(pic_name).isdigit() else int(pic_name)
                    except (ValueError, TypeError):
                        pass

                # Colours stay in the platform notation; an unknown name is the platform's error
                for key, tag in (('textColor', 'textColor'), ('backColor', 'backColor'),
                                 ('borderColor', 'borderColor'), ('patternColor', 'patternColor')):
                    if style.get(key):
                        colors[tag] = str(style[key])

                # Number format
                if style.get('format'):
                    nf = style['format']

                # The rest of the platform's format tags: emitted in the platform order below
                handled = {'font', 'leftBorder', 'topBorder', 'rightBorder', 'bottomBorder',
                           'border', 'borderWidth', 'horizontalAlignment', 'verticalAlignment',
                           'textPlacement', 'textOrientation', 'textColor', 'backColor',
                           'borderColor', 'patternColor', 'format', 'align', 'valign',
                           'halign', 'wrap', 'picIndex'}
                for tag in FORMAT_ORDER:
                    if tag in handled or tag not in style:
                        continue
                    value = style[tag]
                    if tag in FORMAT_ENUMS:
                        value = normalize_enum(tag, value)
                    elif tag in ('print', 'protection', 'hidden', 'bySelectedColumns',
                                 'markNegatives', 'hyperLink', 'autoMarkIncomplete',
                                 'autoWidthCalculation'):
                        value = 'true' if get_dsl_bool({tag: value}, [tag], False) else 'false'
                    style_props[tag] = value

        return {
            'FontIdx': font_idx,
            'LB': lb, 'TB': tb, 'RB': rb, 'BB': bb,
            'HA': ha, 'VA': va,
            'Wrap': wrap,
            'FillType': fill_type,
            'NumberFormat': nf,
            'TextPlacement': text_placement,
            'TextOrientation': orientation,
            'Colors': colors,
            'Props': style_props,
        }

    # --- 6. Format palette builder ---
    format_registry = {}   # key -> props
    format_order = []       # ordered keys for index assignment

    def get_format_key(font_idx=-1, lb=-1, tb=-1, rb=-1, bb=-1, ha='', va='',
                       wrap=False, fill_type='', number_format='', width=-1, height=-1,
                       text_placement='', orientation=0, colors=None, input_type=None,
                       control_type=None, props=None):
        color_key = '|'.join(f'{k}={v}' for k, v in sorted((colors or {}).items()))
        return (f'f={font_idx}|lb={lb}|tb={tb}|rb={rb}|bb={bb}|ha={ha}|va={va}|wr={wrap}'
                f'|ft={fill_type}|nf={number_format}|w={width}|h={height}'
                f'|tp={text_placement}|to={orientation}|col={color_key}'
                f'|it={input_type}|ct={control_type}|pr={props or {}}')

    def register_format(key, props):
        if key not in format_registry:
            format_registry[key] = props
            format_order.append(key)
        # Return 1-based index
        return format_order.index(key) + 1

    # 6a. Default width format
    default_format_key = get_format_key(width=default_width)
    default_format_index = register_format(default_format_key, {'Width': default_width})

    # 6b. Column width formats
    col_format_map = {}  # 1-based col -> format index
    for col in sorted(col_width_map):
        w = col_width_map[col]
        key = get_format_key(width=w)
        idx = register_format(key, {'Width': w})
        col_format_map[int(col)] = idx

    # 6c. Helper: determine fillType from cell content
    def get_fill_type(cell):
        if cell.get('param'):
            return 'Parameter'
        if cell.get('template'):
            return 'Template'
        if cell.get('text'):
            return 'Text'
        return ''

    # Helper: register a cell format and return its index
    def register_cell_format(style_name, fill_type, input_type=None, control_type=None):
        resolved = resolve_style(style_name, fill_type)
        key = get_format_key(
            font_idx=resolved['FontIdx'],
            lb=resolved['LB'], tb=resolved['TB'], rb=resolved['RB'], bb=resolved['BB'],
            ha=resolved['HA'], va=resolved['VA'],
            wrap=resolved['Wrap'], fill_type=resolved['FillType'],
            number_format=resolved['NumberFormat'],
            text_placement=resolved['TextPlacement'], orientation=resolved['TextOrientation'],
            colors=resolved['Colors'], input_type=input_type, control_type=control_type,
            props=resolved.get('Props', {}))
        props = {
            'FontIdx': resolved['FontIdx'],
            'LB': resolved['LB'], 'TB': resolved['TB'],
            'RB': resolved['RB'], 'BB': resolved['BB'],
            'HA': resolved['HA'], 'VA': resolved['VA'],
            'Wrap': resolved['Wrap'],
            'FillType': resolved['FillType'],
            'NumberFormat': resolved['NumberFormat'],
            'TextPlacement': resolved['TextPlacement'],
            'TextOrientation': resolved['TextOrientation'],
            'Colors': resolved['Colors'],
            'InputType': input_type,
            'ControlType': control_type,
            'Props': resolved.get('Props', {}),
        }
        return register_format(key, props)

    # Pre-register all formats from areas
    for area in defn['areas']:
        for row in area.get('rows', []):
            # Skip list-of-values shorthand rows (treated as empty rows like PS1)
            if isinstance(row, list):
                continue
            # Skip empty row placeholder
            if row.get('empty'):
                continue

            # Row height format
            if row.get('height'):
                h_key = get_format_key(height=int(row['height']))
                register_format(h_key, {'Height': int(row['height'])})

            # rowStyle: name/apply before the helper exists; same rules as row_style_spec
            row_style = row.get('rowStyle')
            style_name = None
            apply_where = 'both'
            if isinstance(row_style, str):
                style_name = row_style
            elif isinstance(row_style, dict):
                style_name = row_style.get('style')
                apply_where = str(row_style.get('apply') or 'both').lower()
            if style_name and apply_where != 'cells':
                register_cell_format(style_name, '')
            cells_style_name = style_name if apply_where != 'row' else None

            # Explicit cell formats
            if row.get('cells'):
                for cell in row['cells']:
                    cell_style = cell.get('style') or cells_style_name or 'default'
                    ft = get_fill_type(cell)
                    value_type = cell.get('valueType')
                    control = control_guid(cell.get('controlType')) if value_type else None
                    register_cell_format(cell_style, ft, value_type, control)

    def row_style_spec(value, where):
        if value is None:
            return {'name': None, 'apply': 'both'}
        if isinstance(value, str):
            return {'name': value, 'apply': 'both'}
        if not isinstance(value, dict):
            print(f"{where}: rowStyle must be a string or an object", file=sys.stderr)
            sys.exit(1)
        name = value.get('style')
        apply = str(value.get('apply') or 'both').lower()
        if apply not in ('both', 'row', 'cells'):
            print(f"{where}: unknown rowStyle apply '{apply}'. Allowed: both, row, cells", file=sys.stderr)
            sys.exit(1)
        if not name:
            print(f"{where}: rowStyle object requires 'style'", file=sys.stderr)
            sys.exit(1)
        return {'name': name, 'apply': apply}

    def cell_value_props(cell, where):
        value_type = cell.get('valueType')
        control_type = cell.get('controlType')
        if value_type is None:
            if control_type is not None and str(control_type) != '':
                print(f"{where}: cell 'controlType' requires 'valueType'", file=sys.stderr)
                sys.exit(1)
            if cell.get('value') is not None:
                print(f"{where}: cell 'value' requires 'valueType'", file=sys.stderr)
                sys.exit(1)
            if cell.get('control') not in (None, ''):
                print(f"{where}: cell 'control' requires 'valueType'", file=sys.stderr)
                sys.exit(1)
            return None
        if cell.get('text') is not None or cell.get('template') is not None:
            print(f"{where}: cell with 'valueType' cannot have 'text' or 'template'", file=sys.stderr)
            sys.exit(1)
        control = cell.get('control')
        if control not in (None, ''):
            import base64
            normalized = re.sub(r'\s', '', str(control)).lower()
            if normalized in ('input', 'checkbox', 'none', 'полеввода', 'флажок'):
                print(f"{where}: cell 'control' must be the base64 settings blob kept by "
                      "mxl-decompile; the kind goes into 'controlType'", file=sys.stderr)
                sys.exit(1)
            try:
                base64.b64decode(str(control), validate=True)
            except Exception:
                print(f"{where}: cell 'control' is not valid base64", file=sys.stderr)
                sys.exit(1)
        return {'valueType': value_type, 'controlType': control_type, 'control': control}

    def cell_note(cell, where):
        raw = cell.get('note')
        if raw is None:
            return None
        if isinstance(raw, dict):
            note = {'text': raw.get('text', ''), 'style': raw.get('style'),
                    'autoSize': get_dsl_bool(raw, ['autoSize'], True)}
        else:
            note = {'text': str(raw), 'style': None, 'autoSize': True}
        if note['style'] is not None:
            # Note appearance is a format too; a missing style is not an error
            register_cell_format(str(note['style']), '')
        return note

    def value_xsi_type(value_type):
        text = str(value_type or '').strip().lower()
        if text.startswith('boolean') or text in ('bool', 'булево'):
            return 'xs:boolean'
        if text.startswith(('number', 'decimal', 'numeric', 'число')):
            return 'xs:decimal'
        if text.startswith(('date', 'datetime', 'time', 'дата', 'время')):
            return 'xs:dateTime'
        return 'xs:string'

    # --- 7. Generate XML ---
    lines = []

    out_path = args.OutputPath
    if not os.path.isabs(out_path):
        out_path = os.path.join(os.getcwd(), out_path)
    format_version = detect_format_version(os.path.dirname(out_path))

    # 7a. Header
    lines.append('<?xml version="1.0" encoding="UTF-8"?>')
    namespaces = ('xmlns="http://v8.1c.ru/8.2/data/spreadsheet" '
                  'xmlns:style="http://v8.1c.ru/8.1/data/ui/style" '
                  'xmlns:v8="http://v8.1c.ru/8.1/data/core" '
                  'xmlns:v8ui="http://v8.1c.ru/8.1/data/ui" '
                  'xmlns:xs="http://www.w3.org/2001/XMLSchema" '
                  'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"')
    if format_rank(format_version) >= 221:
        # 2.21 (8.5) added the palette namespace; the platform keeps declarations alphabetically
        namespaces = namespaces.replace(
            ' xmlns:style=', ' xmlns:pal="http://v8.1c.ru/8.1/data/ui/colors/palette" xmlns:style=')
    lines.append(f'<document {namespaces}>')

    # 7b. Language settings
    lines.append('\t<languageSettings>')
    lines.append('\t\t<currentLanguage>ru</currentLanguage>')
    lines.append('\t\t<defaultLanguage>ru</defaultLanguage>')
    lines.append('\t\t<languageInfo>')
    lines.append('\t\t\t<id>ru</id>')
    lines.append('\t\t\t<code>\u0420\u0443\u0441\u0441\u043a\u0438\u0439</code>')
    lines.append('\t\t\t<description>\u0420\u0443\u0441\u0441\u043a\u0438\u0439</description>')
    lines.append('\t\t</languageInfo>')
    lines.append('\t</languageSettings>')

    # 7c. Columns
    lines.append('\t<columns>')
    lines.append(f'\t\t<size>{total_columns}</size>')

    # Emit columnsItem for columns with non-default widths
    for col in sorted(col_format_map.keys()):
        fmt_idx = col_format_map[col]
        col_idx = col - 1  # Convert to 0-based
        lines.append('\t\t<columnsItem>')
        lines.append(f'\t\t\t<index>{col_idx}</index>')
        lines.append('\t\t\t<column>')
        lines.append(f'\t\t\t\t<formatIndex>{fmt_idx}</formatIndex>')
        lines.append('\t\t\t</column>')
        lines.append('\t\t</columnsItem>')

    lines.append('\t</columns>')

    for set_spec in column_sets.values():
        lines.append('\t<columns>')
        lines.append(f'\t\t<id>{set_spec["id"]}</id>')
        lines.append(f'\t\t<size>{set_spec["columns"]}</size>')
        for col in sorted(set_spec['widths']):
            lines.append('\t\t<columnsItem>')
            lines.append(f'\t\t\t<index>{col - 1}</index>')
            lines.append('\t\t\t<column>')
            lines.append(f'\t\t\t\t<width>{set_spec["widths"][col]}</width>')
            lines.append('\t\t\t</column>')
            lines.append('\t\t</columnsItem>')
        lines.append('\t</columns>')

    # 7d. Rows -- main generation loop
    global_row = 0
    merges = []
    named_items = []
    active_rowspans = []  # list of {ColStart, ColEnd, StartLocalRow, EndLocalRow}

    row_column_set = {}
    for area in defn['areas']:
        area_start_row = global_row
        area_name = area.get('name', '')
        column_set = area.get('columnSet')
        if column_set and column_set not in column_sets:
            print(f"Area '{area_name}': undeclared columnSet '{column_set}'", file=sys.stderr)
            sys.exit(1)
        effective_columns = (column_sets[column_set]['columns'] if column_set else total_columns)
        active_rowspans = []
        local_row = 0
        gap = {'start': None, 'end': None, 'format': 0}

        def flush_gap():
            if gap['start'] is None:
                return
            lines.append('\t<rowsItem>')
            lines.append(f'\t\t<index>{gap["start"]}</index>')
            if gap['end'] > gap['start']:
                lines.append(f'\t\t<indexTo>{gap["end"]}</indexTo>')
            lines.append('\t\t<row>')
            if column_set:
                lines.append(f'\t\t\t<columnsID>{column_sets[column_set]["id"]}</columnsID>')
            if gap['format'] > 0:
                lines.append(f'\t\t\t<formatIndex>{gap["format"]}</formatIndex>')
            lines.append('\t\t\t<empty>true</empty>')
            lines.append('\t\t</row>')
            lines.append('\t</rowsItem>')
            gap.update(start=None, end=None, format=0)

        def add_gap(format_index=0):
            if gap['start'] is None or gap['format'] != format_index:
                flush_gap()
                gap['start'] = global_row
            gap['end'] = global_row
            gap['format'] = format_index

        for row in expand_area_rows(area):
            spec = row_style_spec(row.get('rowStyle'), f"area \"{area_name}\" row {local_row + 1}")
            cells_style = spec['name'] if spec['apply'] != 'row' else None
            # Empty row placeholder: emit N empty rows
            if row.get('empty'):
                count = int(row['empty'])
                for _ in range(count):
                    add_gap(0)
                    global_row += 1
                    local_row += 1
                continue

            # Build set of columns occupied by rowspans from previous rows
            rowspan_occupied = {}
            for rs in active_rowspans:
                if local_row > rs['StartLocalRow'] and local_row <= rs['EndLocalRow']:
                    for c in range(rs['ColStart'], rs['ColEnd'] + 1):
                        rowspan_occupied[c] = True

            row_has_content = False
            row_cells = []

            # Format of the row itself: its height, hidden, and the row style when it applies
            row_format_idx = 0
            row_props = {}
            if spec['name'] and spec['apply'] != 'cells':
                resolved = resolve_style(spec['name'], '')
                row_props.update(resolved.get('Props') or {})
                for key, value in (('font', resolved.get('FontIdx')),):
                    pass
            if row.get('height'):
                row_props['height'] = int(row['height'])
            if get_dsl_bool(row, ['hidden'], False):
                row_props['hidden'] = 'true'
            if row_props:
                row_format_idx = register_format(get_format_key(props=row_props), {'Props': row_props})

            if row.get('cells') and len(row['cells']) > 0:
                row_has_content = True

                # Build set of occupied columns (1-based)
                occupied_cols = dict(rowspan_occupied)
                for cell in row['cells']:
                    col_start = int(cell['col'])
                    col_span = int(cell.get('span', 1))
                    for c in range(col_start, col_start + col_span):
                        occupied_cols[c] = True

                # Generate explicit cells
                for cell in row['cells']:
                    col_start = int(cell['col'])
                    col_span = int(cell.get('span', 1))
                    rowspan = int(cell.get('rowspan', 1))
                    if col_start < 1 or col_start + col_span - 1 > effective_columns:
                        print(f"Area '{area_name}' row {local_row + 1}: column {col_start} "
                              f"outside the {effective_columns}-column layout", file=sys.stderr)
                        sys.exit(1)
                    cell_style = (cell.get('style') or get_column_style(area, col_start, column_set)
                                  or cells_style or 'default')
                    ft = get_fill_type(cell)
                    value_props = cell_value_props(cell, f"area \"{area_name}\" row {local_row + 1}")
                    input_type = value_props['valueType'] if value_props else None
                    control = (control_guid(value_props['controlType'])
                               if value_props and value_props.get('controlType') else None)
                    fmt_idx = register_cell_format(cell_style, ft, input_type, control)
                    note_value = cell_note(cell, f"area \"{area_name}\" row {local_row + 1}")

                    cell_info = {
                        'Col': col_start - 1,  # 0-based
                        'FormatIdx': fmt_idx,
                        'Param': cell.get('param'),
                        'Detail': cell.get('detail'),
                        'Text': cell.get('text'),
                        'Template': cell.get('template'),
                        'Value': cell.get('value'),
                        'ValueType': input_type,
                        'Control': value_props.get('control') if value_props else None,
                        'Note': note_value,
                        'PictureParam': cell.get('pictureParameter'),
                    }
                    row_cells.append(cell_info)

                    # Track rowspan for subsequent rows
                    if rowspan > 1:
                        active_rowspans.append({
                            'ColStart': col_start,
                            'ColEnd': col_start + col_span - 1,
                            'StartLocalRow': local_row,
                            'EndLocalRow': local_row + rowspan - 1,
                        })

                    # Collect merge
                    if col_span > 1 or rowspan > 1:
                        merge = {'R': global_row, 'C': col_start - 1, 'W': col_span - 1}
                        if rowspan > 1:
                            merge['H'] = rowspan - 1
                        merges.append(merge)

                # Generate gap-fill cells for rowStyle
                if row.get('rowStyle'):
                    gap_fmt_idx = register_cell_format(cells_style, '')
                    for c in range(1, effective_columns + 1):
                        if c not in occupied_cols:
                            row_cells.append({
                                'Col': c - 1,
                                'FormatIdx': gap_fmt_idx,
                                'Param': None,
                                'Detail': None,
                                'Text': None,
                                'Template': None,
                                'Value': None,
                                'ValueType': None,
                                'Note': None,
                            })

                # Sort cells by column
                row_cells.sort(key=lambda x: x['Col'])

            elif cells_style:
                # Row with only rowStyle, no explicit cells
                row_has_content = True
                gap_fmt_idx = register_cell_format(cells_style, '')
                for c in range(1, effective_columns + 1):
                    if c in rowspan_occupied:
                        continue
                    row_cells.append({
                        'Col': c - 1,
                        'FormatIdx': gap_fmt_idx,
                        'Param': None,
                        'Detail': None,
                        'Text': None,
                        'Template': None,
                        'Value': None,
                        'ValueType': None,
                        'Note': None,
                        'Control': None,
                        'PictureParam': None,
                    })

            if not row_has_content:
                add_gap(row_format_idx)
                local_row += 1
                global_row += 1
                continue
            flush_gap()

            # Emit rowsItem
            lines.append('\t<rowsItem>')
            lines.append(f'\t\t<index>{global_row}</index>')
            lines.append('\t\t<row>')

            if row_format_idx > 0:
                lines.append(f'\t\t\t<formatIndex>{row_format_idx}</formatIndex>')
            if column_set:
                lines.append(f'\t\t\t<columnsID>{column_sets[column_set]["id"]}</columnsID>')

            if False:
                pass
            else:
                prev_col = -1
                for cell_info in row_cells:
                    lines.append('\t\t\t<c>')
                    # <i> only on a column break; contiguous cells omit it
                    if cell_info['Col'] != prev_col + 1:
                        lines.append(f'\t\t\t\t<i>{cell_info["Col"]}</i>')
                    prev_col = cell_info['Col']
                    lines.append('\t\t\t\t<c>')
                    lines.append(f'\t\t\t\t\t<f>{cell_info["FormatIdx"]}</f>')
                    if cell_info['Param']:
                        lines.append(f'\t\t\t\t\t<parameter>{esc_xml(cell_info["Param"])}</parameter>')
                    for key in ('Text', 'Template'):
                        if cell_info.get(key) is not None:
                            lines.append('\t\t\t\t\t<tl>')
                            lines.append('\t\t\t\t\t\t<v8:item>')
                            lines.append('\t\t\t\t\t\t\t<v8:lang>ru</v8:lang>')
                            lines.append(f'\t\t\t\t\t\t\t<v8:content>{esc_xml(str(cell_info[key]))}</v8:content>')
                            lines.append('\t\t\t\t\t\t</v8:item>')
                            lines.append('\t\t\t\t\t</tl>')
                    if cell_info['ValueType'] is not None:
                        value = cell_info['Value']
                        text = '' if value is None else (str(value).lower() if isinstance(value, bool) else str(value))
                        lines.append(f'\t\t\t\t\t<v xsi:type="{value_xsi_type(cell_info["ValueType"])}">'
                                     f'{esc_xml(text)}</v>')
                    if cell_info.get('Control'):
                        control_text = str(cell_info['Control'])
                        lines.append('\t\t\t\t\t<control xsi:type="xs:base64Binary">'
                                     f'{esc_xml(control_text)}</control>')
                    if cell_info['Detail']:
                        lines.append(f'\t\t\t\t\t<detailParameter>{esc_xml(cell_info["Detail"])}</detailParameter>')
                    if cell_info.get('PictureParam'):
                        lines.append(f'\t\t\t\t\t<pictureParameter>{esc_xml(cell_info["PictureParam"])}</pictureParameter>')
                    if cell_info['Note']:
                        note = cell_info['Note']
                        note_text = note.get('text') if isinstance(note, dict) else note
                        if note_text is not None:
                            lines.append('\t\t\t\t\t<note>')
                            lines.append('\t\t\t\t\t\t<tl>')
                            lines.append('\t\t\t\t\t\t\t<v8:item>')
                            lines.append('\t\t\t\t\t\t\t\t<v8:lang>ru</v8:lang>')
                            lines.append(f'\t\t\t\t\t\t\t\t<v8:content>{esc_xml(str(note_text))}</v8:content>')
                            lines.append('\t\t\t\t\t\t\t</v8:item>')
                            lines.append('\t\t\t\t\t\t</tl>')
                            lines.append('\t\t\t\t\t</note>')
                    lines.append('\t\t\t\t</c>')
                    lines.append('\t\t\t</c>')

            lines.append('\t\t</row>')
            lines.append('\t</rowsItem>')

            row_column_set[global_row] = column_sets.get(column_set, {}).get('id', '') if column_set else ''
            local_row += 1
            global_row += 1

        flush_gap()
        area_end_row = global_row - 1
        named_items.append({
            'Name': area_name,
            'BeginRow': area_start_row,
            'EndRow': area_end_row,
        })

    total_row_count = global_row

    def area_axis(value):
        match = re.match(r'^(\d+)(?:-(\d+))?$', str(value).strip())
        if not match:
            print(f"Invalid named area range '{value}'", file=sys.stderr)
            sys.exit(1)
        begin = int(match.group(1))
        return begin, int(match.group(2) or begin)

    def area_range(value, axis, where):
        if value is None:
            return None
        text = str(value).strip()
        if text == '':
            return None
        if ',' in text:
            print(f"namedAreas: '{axis}' must be a single number or range, got list \"{text}\": {where}",
                  file=sys.stderr)
            sys.exit(1)
        match = re.match(r'^(\d+)\s*-\s*(\d+)$', text)
        if match:
            begin, end = int(match.group(1)), int(match.group(2))
        elif re.match(r'^\d+$', text):
            begin = end = int(text)
        else:
            print(f"namedAreas: invalid '{axis}' value \"{text}\": {where}", file=sys.stderr)
            sys.exit(1)
        if begin < 1:
            begin = 1
        if end < begin:
            print(f"namedAreas: '{axis}' range is reversed \"{text}\": {where}", file=sys.stderr)
            sys.exit(1)
        return begin, end

    def normalize_range(value, axis, where):
        if value is None:
            return None
        begin, end = value
        if begin < 1:
            begin = 1
        if end < 1:
            end = 1
        if end < begin:
            print(f"namedAreas: '{axis}' range is reversed ({begin}-{end}): {where}", file=sys.stderr)
            sys.exit(1)
        return begin, end

    def area_address(text, where):
        """R1C1:R2C2 / R1:R2 / C1:C2; both endpoints must name the same axes."""
        source = text.strip()
        row_only = re.match(r'(?i)^R(\d+)(?::R(\d+))?$', source)
        if row_only:
            r1 = int(row_only.group(1))
            r2 = int(row_only.group(2)) if row_only.group(2) else r1
            return (r1, r2), None
        col_only = re.match(r'(?i)^C(\d+)(?::C(\d+))?$', source)
        if col_only:
            c1 = int(col_only.group(1))
            c2 = int(col_only.group(2)) if col_only.group(2) else c1
            return None, (c1, c2)
        rect = re.match(r'(?i)^R(\d+)C(\d+)(?::R(\d+)C(\d+))?$', source)
        if rect:
            r1, c1 = int(rect.group(1)), int(rect.group(2))
            r2 = int(rect.group(3)) if rect.group(3) else r1
            c2 = int(rect.group(4)) if rect.group(4) else c1
            return (r1, r2), (c1, c2)
        # A row endpoint carrying a column while the other does not ('R1:R2C3') is a typo,
        # not a rectangle: refuse instead of silently dropping the column.
        if re.match(r'(?i).*R\d+.*C\d+.*', source) or re.match(r'(?i).*C\d+.*R\d+.*', source):
            print(f"namedAreas: inconsistent address endpoints \"{source}\": {where}", file=sys.stderr)
            sys.exit(1)
        print(f"namedAreas: invalid address \"{source}\": {where}", file=sys.stderr)
        sys.exit(1)

    for named in defn.get('namedAreas') or []:
        name = str(named.get('name') or '')
        where = f"namedAreas \"{name}\""
        if not name:
            print("namedAreas: 'name' is required", file=sys.stderr)
            sys.exit(1)
        rows_range = area_range(named.get('rows'), 'rows', where)
        cols_range = area_range(named.get('cols'), 'cols', where)
        if rows_range is None and cols_range is None:
            address = named.get('area') or named.get('at') or named.get('address')
            if address:
                rows_range, cols_range = area_address(str(address), where)
                rows_range = normalize_range(rows_range, 'rows', where)
                cols_range = normalize_range(cols_range, 'cols', where)
        if rows_range is None and cols_range is None:
            print(f"namedAreas: at least one of 'rows'/'cols' is required: {where}", file=sys.stderr)
            sys.exit(1)
        if 'columnSet' in named:
            set_value = named.get('columnSet')
            set_id = ''
            if set_value not in (None, ''):
                if str(set_value) not in column_sets:
                    print(f"namedAreas: unknown 'columnSet' \"{set_value}\": {where}", file=sys.stderr)
                    sys.exit(1)
                set_id = column_sets[str(set_value)]['id']
        elif rows_range:
            # Only rows that exist are inspected: a 1..10^12 range must not allocate a range
            covered = {row_column_set[index] for index in row_column_set
                       if rows_range[0] - 1 <= index <= rows_range[1] - 1}
            set_id = next(iter(covered)) if len(covered) == 1 else ''
        else:
            set_id = ''
        begin_row = rows_range[0] - 1 if rows_range else -1
        end_row = rows_range[1] - 1 if rows_range else -1
        begin_col = cols_range[0] - 1 if cols_range else -1
        end_col = cols_range[1] - 1 if cols_range else -1
        area_type = ('Rectangle' if begin_row >= 0 and begin_col >= 0 else
                     ('Columns' if begin_col >= 0 else 'Rows'))
        named_items.append({'Name': name, 'BeginRow': begin_row, 'EndRow': end_row,
                            'BeginCol': begin_col, 'EndCol': end_col,
                            'Type': area_type, 'ColumnSet': set_id})

    # 7d-ter. Drawings declared by the DSL; names become NamedItemDrawing entries
    drawing_names = []
    for index, drawing in enumerate(defn.get('drawings') or [], 1):
        drawing_type = str(drawing.get('type') or 'Picture')
        begin = drawing.get('begin') or {}
        end = drawing.get('end') or {}
        drawing_id = drawing.get('id') or index
        lines.append('\t<drawing>')
        lines.append(f'\t\t<id>{drawing_id}</id>')
        if drawing.get('name'):
            drawing_names.append({'Name': str(drawing['name']), 'Id': drawing_id})
        if drawing_type == 'Text' and drawing.get('text') is not None:
            lines.append('\t\t<drawingType>Text</drawingType>')
            lines.append('\t\t<text>')
            lines.append('\t\t\t<v8:item><v8:lang>ru</v8:lang>'
                         f'<v8:content>{esc_xml(str(drawing["text"]))}</v8:content></v8:item>')
            lines.append('\t\t</text>')
        else:
            lines.append(f'\t\t<drawingType>{esc_xml(drawing_type)}</drawingType>')
        lines.append(f'\t\t<beginRow>{int(begin.get("row", 0))}</beginRow>')
        lines.append(f'\t\t<beginRowOffset>{int(begin.get("dy", 0))}</beginRowOffset>')
        lines.append(f'\t\t<endRow>{int(end.get("row", 0))}</endRow>')
        lines.append(f'\t\t<endRowOffset>{int(end.get("dy", 0))}</endRowOffset>')
        lines.append(f'\t\t<beginColumn>{int(begin.get("col", 0))}</beginColumn>')
        lines.append(f'\t\t<beginColumnOffset>{int(begin.get("dx", 0))}</beginColumnOffset>')
        lines.append(f'\t\t<endColumn>{int(end.get("col", 0))}</endColumn>')
        lines.append(f'\t\t<endColumnOffset>{int(end.get("dx", 0))}</endColumnOffset>')
        lines.append('\t\t<autoSize>false</autoSize>')
        lines.append(f'\t\t<pictureSize>{esc_xml(str(drawing.get("pictureSize") or "Stretch"))}</pictureSize>')
        lines.append(f'\t\t<zOrder>{int(drawing.get("zOrder", index))}</zOrder>')
        picture = drawing.get('picture')
        if picture and picture in picture_names:
            lines.append(f'\t\t<pictureIndex>{picture_names[picture]}</pictureIndex>')
        lines.append('\t</drawing>')

    # 7d-quater. Header / footer slots
    def emit_header_slot(tag, value):
        if value is None:
            return
        formatted = isinstance(value, dict) and 'formatted' in value
        text = value.get('formatted') if formatted else value
        lines.append(f'\t<{tag}>')
        lines.append('\t\t<f>-1</f>')
        text_tag = 'tfl' if formatted else 'tl'
        if isinstance(text, dict):
            pairs = list(text.items())
        else:
            pairs = [('ru', str(text))]
        if not pairs:
            lines.append(f'\t\t<{text_tag}/>')
        else:
            lines.append(f'\t\t<{text_tag}>')
            for lang, content in pairs:
                lines.append('\t\t\t<v8:item>')
                lines.append(f'\t\t\t\t<v8:lang>{esc_xml(str(lang))}</v8:lang>')
                lines.append(f'\t\t\t\t<v8:content>{esc_xml(str(content))}</v8:content>')
                lines.append('\t\t\t</v8:item>')
            lines.append(f'\t\t</{text_tag}>')
        lines.append(f'\t</{tag}>')

    for header_key, suffix in (('header', 'Header'), ('footer', 'Footer')):
        block = defn.get(header_key) or {}
        for slot in ('left', 'center', 'right'):
            if slot in block:
                emit_header_slot(slot + suffix, block[slot])
        for slot in ('verticalAlignment', 'startPage', 'show'):
            if slot in block:
                lines.append(f'\t<{slot}{suffix}>{esc_xml(str(block[slot]).lower() if isinstance(block[slot], bool) else str(block[slot]))}</{slot}{suffix}>')

    # 7e-bis. Row / column groups
    def parse_group_range(value, axis, where):
        if value is None or str(value).strip() == '':
            print(f"{where}: '{axis}' is required", file=sys.stderr)
            sys.exit(1)
        text = str(value).strip()
        match = re.match(r'^(\d+)\s*-\s*(\d+)$', text)
        if match:
            begin, end = int(match.group(1)), int(match.group(2))
        elif re.match(r'^\d+$', text):
            begin = end = int(text)
        else:
            print(f"{where}: invalid '{axis}' value '{text}'", file=sys.stderr)
            sys.exit(1)
        if begin < 1:
            begin = 1
        if end < begin:
            print(f"{where}: '{axis}' range is reversed '{text}'", file=sys.stderr)
            sys.exit(1)
        return begin, end

    def build_groups(key, axis):
        groups = []
        for index, group in enumerate(defn.get(key) or [], 1):
            where = f"{key}[{index}]"
            begin, end = parse_group_range(group.get('rows' if axis == 'rows' else 'cols'), axis, where)
            title = ''
            if group.get('titleLocation') not in (None, ''):
                location = str(group['titleLocation']).strip().lower()
                if location not in ('auto', 'begin', 'end'):
                    print(f"{where}: unknown 'titleLocation' value '{group['titleLocation']}'. Allowed: begin, end, auto", file=sys.stderr)
                    sys.exit(1)
                title = {'auto': '', 'begin': 'Begin', 'end': 'End'}[location]
            groups.append({'begin': begin - 1, 'end': end - 1,
                           'name': group.get('name'),
                           'collapsed': get_dsl_bool(group, ['collapsed'], False),
                           'title': title})
        for i in range(len(groups)):
            for j in range(i + 1, len(groups)):
                a, b = groups[i], groups[j]
                if a['end'] < b['begin'] or b['end'] < a['begin']:
                    continue
                if ((a['begin'] <= b['begin'] and b['end'] <= a['end'])
                        or (b['begin'] <= a['begin'] and a['end'] <= b['end'])):
                    continue
                print(f"{key}: ranges must nest or be disjoint, got a partial overlap "
                      f"({a['begin'] + 1}-{a['end'] + 1} and {b['begin'] + 1}-{b['end'] + 1})",
                      file=sys.stderr)
                sys.exit(1)
        return sorted(groups, key=lambda item: (item['begin'], -item['end']))

    row_groups = build_groups('rowGroups', 'rows')
    column_groups = build_groups('columnGroups', 'cols')

    # 7e. Scalar metadata
    lines.append(f'\t<templateMode>true</templateMode>')
    lines.append(f'\t<defaultFormatIndex>{default_format_index}</defaultFormatIndex>')
    lines.append(f'\t<height>{total_row_count}</height>')
    if row_groups:
        levels = 0
        for group in row_groups:
            depth = 1 + sum(1 for other in row_groups
                            if other is not group and other['begin'] <= group['begin']
                            and group['end'] <= other['end']
                            and not (other['begin'] == group['begin'] and other['end'] == group['end']))
            levels = max(levels, depth)
        lines.append(f'\t<vgLevels>{levels}</vgLevels>')
    lines.append(f'\t<vgRows>{total_row_count}</vgRows>')

    def emit_groups(tag, groups):
        for group in groups:
            lines.append(f'\t<{tag}>')
            lines.append(f'\t\t<b>{group["begin"]}</b>')
            if group['end'] != group['begin']:
                lines.append(f'\t\t<e>{group["end"]}</e>')
            if group.get('name') is not None:
                name_value = group['name']
                pairs = list(name_value.items()) if isinstance(name_value, dict) else [('ru', str(name_value))]
                lines.append('\t\t<t>')
                for lang, content in pairs:
                    lines.append('\t\t\t<v8:item>')
                    lines.append(f'\t\t\t\t<v8:lang>{esc_xml(str(lang))}</v8:lang>')
                    lines.append(f'\t\t\t\t<v8:content>{esc_xml(str(content))}</v8:content>')
                    lines.append('\t\t\t</v8:item>')
                lines.append('\t\t</t>')
            if group['collapsed']:
                lines.append('\t\t<o>false</o>')
            if group['title']:
                lines.append(f'\t\t<g>{group["title"]}</g>')
            lines.append(f'\t</{tag}>')

    emit_groups('vg', row_groups)
    emit_groups('hg', column_groups)

    # 7f. Merges
    for m in merges:
        lines.append('\t<merge>')
        lines.append(f'\t\t<r>{m["R"]}</r>')
        lines.append(f'\t\t<c>{m["C"]}</c>')
        if m.get('H'):
            lines.append(f'\t\t<h>{m["H"]}</h>')
        lines.append(f'\t\t<w>{m["W"]}</w>')
        lines.append('\t</merge>')

    # 7g. Named items — sorted by the PS ordinal key (lower-case UTF-16 code units)
    def ordinal_key(name):
        lowered = str(name).lower()
        encoded = lowered.encode('utf-16-be')
        return ''.join(f'{int.from_bytes(encoded[i:i + 2], "big"):04X}'
                       for i in range(0, len(encoded), 2))

    sortable = [{'Name': item['Name'], 'Cells': item} for item in named_items]
    sortable += [{'Name': item['Name'], 'Drawing': item} for item in drawing_names]
    for entry in sorted(sortable, key=lambda item: ordinal_key(item['Name'])):
        if 'Drawing' in entry:
            drawing_name = entry['Drawing']
            lines.append('\t<namedItem xsi:type="NamedItemDrawing">')
            lines.append(f'\t\t<name>{esc_xml(drawing_name["Name"])}</name>')
            lines.append(f'\t\t<drawingID>{drawing_name["Id"]}</drawingID>')
            lines.append('\t</namedItem>')
            continue
        ni = entry['Cells']
        lines.append('\t<namedItem xsi:type="NamedItemCells">')
        lines.append(f'\t\t<name>{esc_xml(ni["Name"])}</name>')
        lines.append('\t\t<area>')
        lines.append(f'\t\t\t<type>{ni.get("Type", "Rows")}</type>')
        lines.append(f'\t\t\t<beginRow>{ni["BeginRow"]}</beginRow>')
        lines.append(f'\t\t\t<endRow>{ni["EndRow"]}</endRow>')
        if ni.get('ColumnSet'):
            set_id = (column_sets.get(ni['ColumnSet'], {}).get('id')
                      if ni['ColumnSet'] in column_sets else ni['ColumnSet'])
            lines.append(f'\t\t\t<columnsID>{set_id}</columnsID>')
        lines.append(f'\t\t\t<beginColumn>{ni.get("BeginCol", -1)}</beginColumn>')
        lines.append(f'\t\t\t<endColumn>{ni.get("EndCol", -1)}</endColumn>')
        lines.append('\t\t</area>')
        lines.append('\t</namedItem>')

    # 7g-bis. Print settings
    PRINT_ORDER = ['pageOrientation', 'scale', 'collate', 'copies', 'perPage',
                   'topMargin', 'leftMargin', 'bottomMargin', 'rightMargin', 'headerSize',
                   'footerSize', 'fitToPage', 'blackAndWhite', 'printerName', 'paper',
                   'paperSource', 'pageWidth', 'pageHeight', 'duplexType',
                   'pagePlacementAlternation', 'firstPageNumber']
    print_settings = defn.get('printSettings')
    if print_settings:
        unknown = [key for key in print_settings if key not in PRINT_ORDER]
        if unknown:
            print(f"printSettings: unknown key \"{unknown[0]}\". Allowed: {', '.join(PRINT_ORDER)}",
                  file=sys.stderr)
            sys.exit(1)
        emitted = []
        for tag in PRINT_ORDER:
            if tag not in print_settings or print_settings[tag] is None:
                continue
            value = print_settings[tag]
            if isinstance(value, bool):
                value = 'true' if value else 'false'
            emitted.append(f'\t\t<{tag}>{esc_xml(str(value))}</{tag}>')
        if emitted:
            lines.append('\t<printSettings>')
            lines.extend(emitted)
            lines.append('\t</printSettings>')

    # 7h. Line palette
    for style_name, width, kind in line_registry:
        line_kind = 'SpreadsheetDocumentDrawingLineType' if kind == 'Drawing' else 'SpreadsheetDocumentCellLineType'
        lines.append(f'\t<line width="{width}" gap="false">')
        lines.append(f'\t\t<v8ui:style xsi:type="v8ui:{line_kind}">{esc_xml(style_name)}</v8ui:style>')
        lines.append('\t</line>')

    # 7i. Font palette
    def format_font_size(size):
        value = float(size)
        return str(int(value)) if value == int(value) else repr(value)

    for fe in font_entries:
        if fe.get('Ref'):
            ref = esc_xml(str(fe['Ref']))
            if str(fe['Ref']).startswith('sys:'):
                lines.append(f'\t<font xmlns:sys="http://v8.1c.ru/8.1/data/ui/fonts/system" '
                             f'ref="{ref}" kind="{fe["Kind"]}"/>')
            else:
                lines.append(f'\t<font ref="{ref}" kind="{fe["Kind"]}"/>')
            continue
        lines.append(f'\t<font faceName="{esc_xml(str(fe["Face"]))}" height="{format_font_size(fe["Size"])}" '
                     f'bold="{fe["Bold"]}" italic="{fe["Italic"]}" underline="{fe["Underline"]}" '
                     f'strikeout="{fe["Strikeout"]}" kind="Absolute" scale="100"/>')

    # 7j. Format palette
    for key in format_order:
        fmt = format_registry[key]
        lines.append('\t<format>')

        values = {}
        if fmt.get('FontIdx') is not None and fmt.get('FontIdx', -1) >= 0:
            values['font'] = str(fmt['FontIdx'])
        for key, tag in (('LB', 'leftBorder'), ('TB', 'topBorder'),
                         ('RB', 'rightBorder'), ('BB', 'bottomBorder')):
            if fmt.get(key) is not None and fmt.get(key, -1) >= 0:
                values[tag] = str(fmt[key])
        if fmt.get('Width'):
            values['width'] = str(fmt['Width'])
        if fmt.get('Height'):
            values['height'] = str(fmt['Height'])
        if fmt.get('HA'):
            values['horizontalAlignment'] = fmt['HA']
        if fmt.get('VA'):
            values['verticalAlignment'] = fmt['VA']
        if fmt.get('FillType'):
            values['fillType'] = fmt['FillType']
        for tag in ('textColor', 'backColor', 'borderColor', 'patternColor'):
            value = (fmt.get('Colors') or {}).get(tag)
            if value:
                values[tag] = value
        if (fmt.get('Colors') or {}).get('picIndex'):
            values['picIndex'] = str(fmt['Colors']['picIndex'])
        if fmt.get('TextPlacement'):
            values['textPlacement'] = fmt['TextPlacement']
        if fmt.get('TextOrientation'):
            values['textOrientation'] = str(fmt['TextOrientation'])
        if fmt.get('InputType') is not None:
            values['containsValue'] = 'true'
        for tag, value in (fmt.get('Props') or {}).items():
            values[tag] = str(value)

        ML_TAGS = {'format', 'editFormat', 'mask'}
        for tag in FORMAT_ORDER:
            if tag == 'valueType':
                if fmt.get('InputType') is not None:
                    if str(fmt.get('InputType')) == '':
                        lines.append('\t\t<valueType/>')
                    else:
                        lines.append('\t\t<valueType>')
                        for type_line in parse_value_type(fmt.get('InputType')):
                            lines.append('\t\t\t' + type_line)
                        lines.append('\t\t</valueType>')
                continue
            if tag == 'controlType':
                if fmt.get('ControlType'):
                    lines.append(f'\t\t<controlType>{fmt["ControlType"]}</controlType>')
                continue
            if tag not in values:
                continue
            value = values[tag]
            if tag in ML_TAGS:
                lines.append(f'\t\t<{tag}>')
                lines.append('\t\t\t<v8:item>')
                lines.append('\t\t\t\t<v8:lang>ru</v8:lang>')
                lines.append(f'\t\t\t\t<v8:content>{esc_xml(str(value))}</v8:content>')
                lines.append('\t\t\t</v8:item>')
                lines.append(f'\t\t</{tag}>')
            elif tag in ('textColor', 'backColor', 'borderColor', 'patternColor') and ':' in value and not value.startswith('style:'):
                prefix, _, name = value.partition(':')
                ns = {'web': 'http://v8.1c.ru/8.1/data/ui/colors/web',
                      'win': 'http://v8.1c.ru/8.1/data/ui/colors/windows'}.get(prefix)
                if ns:
                    lines.append(f'\t\t<{tag} xmlns:d3p1="{ns}">d3p1:{esc_xml(name)}</{tag}>')
                else:
                    lines.append(f'\t\t<{tag}>{esc_xml(str(value))}</{tag}>')
            elif tag == 'border':
                lines.append(f'\t\t<border>{value}</border>')
            else:
                lines.append(f'\t\t<{tag}>{esc_xml(str(value))}</{tag}>')

        lines.append('\t</format>')

    # 7k. Picture palette (last block; references are 1-based)
    for index, entry in enumerate(picture_entries):
        lines.append('\t<picture>')
        lines.append(f'\t\t<index>{index}</index>')
        transparent = entry.get('Transparent')
        attr = ''
        if isinstance(transparent, dict):
            attr = f' t="true" tx="{int(transparent.get("x", 0))}" ty="{int(transparent.get("y", 0))}"'
        elif transparent:
            attr = ' t="true"'
        if entry.get('Ref'):
            lines.append(f'\t\t<picture{attr} ref="{esc_xml(entry["Ref"])}"/>')
        elif entry.get('Data') is None:
            lines.append(f'\t\t<picture{attr}/>')
        else:
            data = str(entry['Data'])
            first, _, rest = data.partition('\n')
            lines.append(f'\t\t<picture{attr}>{first}{rest}</picture>')
        lines.append('\t</picture>')

    # 7l. Close document
    lines.append('</document>')

    # --- 8. Write output ---
    out_path = args.OutputPath
    if not os.path.isabs(out_path):
        out_path = os.path.join(os.getcwd(), out_path)

    content = '\n'.join(lines) + '\n'
    # Writing the XML over its own DSL input would destroy the only source of the layout;
    # a symlink or hard link to the input is the same accident, so both sides are compared
    # as real normalised paths plus samefile.
    json_abs = os.path.abspath(json_path)
    if (os.path.normcase(os.path.realpath(out_path)) == os.path.normcase(os.path.realpath(json_abs))
            or (os.path.exists(out_path) and os.path.samefile(out_path, json_abs))):
        print(f"[ERROR] Refusing to overwrite the DSL input with the compiled spreadsheet: "
              f"{json_path}", file=sys.stderr)
        sys.exit(1)
    # Preflight the whole assembled document before the guard, mkdir or write: any shape
    # error (untrusted picture text, a bad header, an unclosed tag) must leave no artifact.
    try:
        etree.fromstring(content.encode('utf-8'))
    except etree.XMLSyntaxError as exc:
        print(f"[ERROR] Assembled XML is not well-formed: {exc}", file=sys.stderr)
        sys.exit(1)

    support_guard.assert_edit_allowed(out_path, "editable")

    out_dir = os.path.dirname(out_path)
    if out_dir and not os.path.exists(out_dir):
        os.makedirs(out_dir, exist_ok=True)

    write_utf8_bom(out_path, content)

    # --- 9. Summary ---
    print(f"[OK] Compiled: {args.OutputPath}")
    if defn.get('page'):
        print(f"     Page: {page_name} -> target {target_width}, defaultWidth={default_width}")
    print(f"     Areas: {len(named_items)}, Rows: {total_row_count}, Columns: {total_columns}")
    print(f"     Fonts: {len(font_entries)}, Lines: {len(line_registry)}, Formats: {len(format_registry)}")
    print(f"     Format version: {format_version}")
    print(f"     Merges: {len(merges)}")


if __name__ == '__main__':
    main()
