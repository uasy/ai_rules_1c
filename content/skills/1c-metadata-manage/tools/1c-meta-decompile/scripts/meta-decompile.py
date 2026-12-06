#!/usr/bin/env python3
# meta-decompile v0.71 — 1C metadata XML -> meta-compile JSON draft (Python port)
# Source: https://github.com/Nikolay-Shirokov/cc-1c-skills
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Full vertical port of the canonical meta-decompile.ps1 v0.71: all 38 supported kinds,
# the shared property block, per-family properties, attributes/tabular sections with
# omit-on-default, standardAttributes profiles/conditional trigger/opt-out marker,
# characteristics, choice parameter links/parameters, commands with pictures, WebService
# operations (XDTO Clark notation), HTTPService URL templates and methods, DocumentJournal
# columns, Sequence dimension maps, ExternalDataSource tables/fields/functions and the
# auxiliary Ext/Predefined.xml + Ext/Content.xml files. A kind outside the canonical list,
# a non-MetaDataObject root or an unreadable input/auxiliary file is refused (exit 3/2)
# instead of emitting a partial draft. Module (.bsl) bodies are out of scope exactly as in
# the canon, which never reads them.
# Local hardening (not in the .ps1), read-only by nature: -OutputPath is refused over the
# inspected object, inside the dump tree, through a direct symlink or over any hardlinked
# file; external-data-source table names are single file-name segments and their resolved
# paths (and the source object's own name) must stay under the source root, with symlinked
# table files refused, so an untrusted registry cannot read outside the source tree.
# Auxiliary Ext/Predefined.xml and Ext/Content.xml are read only when the object name is a
# single path segment and the resolved file stays under the canonical dump root (an
# ancestor symlink leading outside is refused); absence is decided by lstat with only
# FileNotFoundError meaning absent, so a broken symlink, a directory or a stat error is a
# refusal (exit 2) instead of a silently empty draft.
import argparse
import json
import os
import re
import sys

from lxml import etree

MD = "http://v8.1c.ru/8.3/MDClasses"
V8 = "http://v8.1c.ru/8.1/data/core"
XR = "http://v8.1c.ru/8.3/xcf/readable"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
NS = {"md": MD, "v8": V8, "xr": XR, "xsi": XSI}

SUPPORTED = ("Catalog", "Document", "Enum", "Constant", "InformationRegister",
             "AccumulationRegister", "AccountingRegister", "CalculationRegister",
             "ChartOfAccounts", "ChartOfCharacteristicTypes", "ChartOfCalculationTypes",
             "ExchangePlan", "BusinessProcess", "Task",
             "Report", "DataProcessor", "DefinedType", "FunctionalOption", "DocumentJournal",
             "Sequence", "FilterCriterion", "DocumentNumerator", "SettingsStorage",
             "CommonModule", "EventSubscription", "CommonForm", "CommonAttribute",
             "SessionParameter", "FunctionalOptionsParameter", "WSReference", "CommonPicture",
             "CommonTemplate", "CommandGroup", "CommonCommand", "ScheduledJob",
             "WebService", "HTTPService", "ExternalDataSource")


def quote_json(text):
    out = ['"']
    for ch in str(text):
        if ch == '"':
            out.append('\\"')
        elif ch == '\\':
            out.append('\\\\')
        elif ch == '\n':
            out.append('\\n')
        elif ch == '\r':
            out.append('\\r')
        elif ch == '\t':
            out.append('\\t')
        elif ord(ch) < 32:
            out.append('\\u%04x' % ord(ch))
        else:
            out.append(ch)
    out.append('"')
    return ''.join(out)


def to_json(value, depth=0):
    """Canonical draft JSON: 2-space indent, key order preserved, a list of scalars
    stays on one line, a list of objects goes line by line."""
    pad = '  ' * depth
    pad1 = '  ' * (depth + 1)
    if value is None:
        return 'null'
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, dict):
        if not value:
            return '{}'
        items = [f'{pad1}{quote_json(k)}: {to_json(v, depth + 1)}' for k, v in value.items()]
        return '{\n' + ',\n'.join(items) + '\n' + pad + '}'
    if isinstance(value, (list, tuple)):
        if not value:
            return '[]'
        if all(not isinstance(x, (dict, list, tuple)) for x in value):
            return '[' + ', '.join(to_json(x, depth + 1) for x in value) + ']'
        items = [f'{pad1}{to_json(x, depth + 1)}' for x in value]
        return '[\n' + ',\n'.join(items) + '\n' + pad + ']'
    return quote_json(value)


def err(msg):
    print(f"meta-decompile: {msg}", file=sys.stderr)


def split_camel(name):
    if not name:
        return name
    result = re.sub(r'([а-яё])([А-ЯЁ])', r'\1 \2', name)
    result = re.sub(r'([a-z])([A-Z])', r'\1 \2', result)
    if len(result) > 1:
        result = result[0] + result[1:].lower()
    return result


def ml_value(node):
    if node is None:
        return None
    items = node.findall(f"{{{V8}}}item")
    if not items:
        return None
    out = []
    for item in items:
        lang = item.findtext(f"{{{V8}}}lang") or ""
        content = item.findtext(f"{{{V8}}}content")
        if content is None:
            content = ""
        out.append((lang, content))
    if len(out) == 1:
        return out[0][1]
    return {lang: content for lang, content in out}


def type_shorthand(type_node):
    if type_node is None:
        return ""
    parts = []
    children = [c for c in type_node if isinstance(c.tag, str)]
    for i, child in enumerate(children):
        local = etree.QName(child.tag).localname
        if local == "Type":
            raw = (child.text or "").strip()
            nxt = children[i + 1] if i + 1 < len(children) else None
            if re.search(r'(^|:)boolean$', raw):
                parts.append("Boolean")
            elif re.search(r'(^|:)string$', raw):
                sq = nxt if nxt is not None and etree.QName(nxt.tag).localname == "StringQualifiers" \
                    else type_node.find(f"{{{V8}}}StringQualifiers")
                length = "0"
                allowed = ""
                if sq is not None:
                    length = (sq.findtext(f"{{{V8}}}Length") or "0").strip()
                    if (sq.findtext(f"{{{V8}}}AllowedLength") or "").strip() == "Fixed":
                        allowed = ",fixed"
                parts.append("String" if length == "10" and not allowed else f"String({length}{allowed})")
            elif re.search(r'(^|:)decimal$', raw):
                nq = nxt if nxt is not None and etree.QName(nxt.tag).localname == "NumberQualifiers" \
                    else type_node.find(f"{{{V8}}}NumberQualifiers")
                digits = fraction = "0"
                sign = ""
                if nq is not None:
                    digits = (nq.findtext(f"{{{V8}}}Digits") or "0").strip()
                    fraction = (nq.findtext(f"{{{V8}}}FractionDigits") or "0").strip()
                    if (nq.findtext(f"{{{V8}}}AllowedSign") or "").strip() == "Nonnegative":
                        sign = ",nonneg"
                parts.append("Number" if digits == "10" and fraction == "0" and not sign
                             else f"Number({digits},{fraction}{sign})")
            elif re.search(r'(^|:)dateTime$', raw):
                dq = nxt if nxt is not None and etree.QName(nxt.tag).localname == "DateQualifiers" \
                    else type_node.find(f"{{{V8}}}DateQualifiers")
                fraction = "DateTime"
                if dq is not None:
                    fraction = (dq.findtext(f"{{{V8}}}DateFractions") or "DateTime").strip()
                parts.append(fraction)
            elif re.search(r'(^|:)base64Binary$', raw):
                bq = type_node.find(f"{{{V8}}}BinaryDataQualifiers")
                if bq is None:
                    parts.append("BinaryData(0)")
                else:
                    blen = (bq.findtext(f"{{{V8}}}Length") or "").strip()
                    bal = (bq.findtext(f"{{{V8}}}AllowedLength") or "").strip()
                    if bal == "Variable" and blen:
                        parts.append(f"BinaryData({blen})")
                    elif blen and blen != "4294967292":
                        parts.append(f"BinaryData({blen},fixed)")
                    else:
                        parts.append("BinaryData")
            elif re.search(r'^v8:ValueStorage$', raw):
                parts.append("ValueStorage")
            elif re.search(r'^v8:UUID$', raw):
                parts.append("UUID")
            else:
                parts.append(raw.split(":", 1)[1] if ":" in raw else raw)
        elif local == "TypeSet":
            raw = (child.text or "").strip()
            parts.append(raw.split(":", 1)[1] if ":" in raw else raw)
    return " + ".join(parts)


XSI_NIL = "{http://www.w3.org/2001/XMLSchema-instance}nil"
XSI_TYPE = "{http://www.w3.org/2001/XMLSchema-instance}type"
APP = "http://v8.1c.ru/8.2/managed-application/core"

_ENUM_EXTRAS = (
    ("FullTextSearch", "fullTextSearch", "Use"),
    ("CreateOnInput", "createOnInput", "Auto"),
    ("QuickChoice", "quickChoice", "Auto"),
    ("DataHistory", "dataHistory", "Use"),
    ("Use", "use", "ForItem"),
    ("ChoiceHistoryOnInput", "choiceHistoryOnInput", "Auto"),
    ("ChoiceFoldersAndItems", "choiceFoldersAndItems", "Items"),
    ("TypeReductionMode", "typeReductionMode", "TransformValues"),
)
_BOOL_EXTRAS = (
    ("FillFromFillingValue", "fillFromFillingValue"),
    ("PasswordMode", "passwordMode"),
    ("ExtendedEdit", "extendedEdit"),
    ("MarkNegatives", "markNegatives"),
    ("Master", "master"),
    ("MainFilter", "mainFilter"),
    ("DenyIncompleteValues", "denyIncompleteValues"),
    ("BaseDimension", "baseDimension"),
    ("Balance", "balance"),
    ("ReadOnly", "readOnly"),
    ("AllowNull", "allowNull"),
)
_STR_EXTRAS = (
    ("Comment", "comment"),
    ("Mask", "mask"),
    ("ChoiceForm", "choiceForm"),
    ("ScheduleLink", "scheduleLink"),
    ("AccountingFlag", "accountingFlag"),
    ("ExtDimensionAccountingFlag", "extDimensionAccountingFlag"),
    ("AddressingDimension", "addressingDimension"),
    ("NameInDataSource", "nameInDataSource"),
)


def _min_max(ap):
    result = {}
    for tag, key in (("MinValue", "minValue"), ("MaxValue", "maxValue")):
        node = ap.find(f"{{{MD}}}{tag}")
        if node is None:
            continue
        if (node.get(XSI_NIL) or "").strip() == "true":
            continue
        xtype = node.get(XSI_TYPE) or ""
        text = (node.text or "").strip()
        if re.search(r'decimal|int|double|float', xtype):
            try:
                result[key] = int(text) if re.match(r'^-?\d+$', text) else float(text)
            except ValueError:
                result[key] = text
        else:
            result[key] = text
    return result


def _fill_value(ap, type_str):
    node = ap.find(f"{{{MD}}}FillValue")
    if node is None:
        return None, False
    if type_str and '+' in type_str:
        category = 'Other'
    elif type_str.startswith('Boolean'):
        category = 'Boolean'
    elif type_str.startswith('String'):
        category = 'String'
    elif type_str.startswith('Number'):
        category = 'Number'
    elif re.match(r'^(Date|DateTime)', type_str or ''):
        category = 'Date'
    else:
        category = 'Other'
    is_nil = (node.get(XSI_NIL) or "").strip() == "true"
    xtype = node.get(XSI_TYPE) or ""
    text = node.text or ""
    default_nil = category != 'String' and category != 'Number'
    if is_nil:
        return (None, True) if not default_nil else (None, False)
    if 'DesignTimeRef' in xtype and not text:
        return {"emptyRef": True}, True
    if 'TypeDescription' in xtype and not text:
        return {"typeDescription": True}, True
    if 'boolean' in xtype:
        return text.strip() == "true", True
    if re.search(r'decimal|int|double|float', xtype):
        try:
            return (int(text) if re.match(r'^-?\d+$', text) else float(text)), True
        except ValueError:
            return text, True
    if category == 'Number' and text.strip() == '0':
        return None, False
    if category == 'String' and text == '':
        return None, False
    return text, True


def attr_to_dsl(attr_node):
    ap = attr_node.find(f"{{{MD}}}Properties")
    if ap is None:
        return None
    name = (ap.findtext(f"{{{MD}}}Name") or "").strip()
    type_str = type_shorthand(ap.find(f"{{{MD}}}Type"))
    flags = []
    if (ap.findtext(f"{{{MD}}}FillChecking") or "") == "ShowError":
        flags.append("req")
    idx = (ap.findtext(f"{{{MD}}}Indexing") or "")
    if idx == "Index":
        flags.append("index")
    elif idx == "IndexWithAdditionalOrder":
        flags.append("indexAdditional")
    if (ap.findtext(f"{{{MD}}}MultiLine") or "") == "true":
        flags.append("multiline")
    if (ap.findtext(f"{{{MD}}}ReadOnly") or "") == "true":
        flags.append("readonly")
    if (ap.findtext(f"{{{MD}}}AllowNull") or "") == "true":
        flags.append("nullable")
    syn_node = ap.find(f"{{{MD}}}Synonym")
    syn = ml_value(syn_node)
    syn_custom = isinstance(syn, dict) or (isinstance(syn, str) and syn != split_camel(name))
    syn_empty = syn_node is not None and syn is None
    extra = {}
    for tag, key, default in _ENUM_EXTRAS:
        value = ap.findtext(f"{{{MD}}}{tag}")
        if value and value.strip() != default:
            extra[key] = value.strip()
    for tag, key in _BOOL_EXTRAS:
        if (ap.findtext(f"{{{MD}}}{tag}") or "").strip() == "true":
            extra[key] = True
    if (ap.findtext(f"{{{MD}}}UseInTotals") or "").strip() == "false":
        extra["useInTotals"] = False
    if (ap.findtext(f"{{{MD}}}FillChecking") or "").strip() == "ShowWarning":
        extra["fillChecking"] = "ShowWarning"
    for tag, key in _STR_EXTRAS:
        value = ap.findtext(f"{{{MD}}}{tag}")
        if value:
            extra[key] = value
    for tag, key in (("ToolTip", "tooltip"), ("Format", "format"), ("EditFormat", "editFormat")):
        value = ml_value(ap.find(f"{{{MD}}}{tag}"))
        if value is not None:
            extra[key] = value
    extra.update(_min_max(ap))
    link_by_type = ap.find(f"{{{MD}}}LinkByType")
    if link_by_type is not None:
        data_path = (link_by_type.findtext(f"{{{MD}}}DataPath") or "").strip()
        if data_path:
            item_text = (link_by_type.findtext(f"{{{MD}}}LinkItem") or "").strip()
            item = int(item_text) if item_text.isdigit() else 0
            extra["linkByType"] = data_path if item == 0 else {"dataPath": data_path,
                                                               "linkItem": item}
    cpl = parse_choice_parameter_links(ap)
    if cpl is not None:
        extra["choiceParameterLinks"] = cpl
    cp = parse_choice_parameters(ap)
    if cp is not None:
        extra["choiceParameters"] = cp
    fill, fill_given = _fill_value(ap, type_str)
    if fill_given:
        extra["fillValue"] = fill
    # NameInDataSource defaults to the field name: capture only a difference.
    if extra.get("nameInDataSource") == name:
        del extra["nameInDataSource"]
    if syn_custom or syn_empty or extra:
        out = {"name": name, "type": type_str}
        if syn_custom:
            out["synonym"] = syn
        elif syn_empty:
            out["synonym"] = ""
        out.update(extra)
        if flags:
            out["flags"] = flags
        return out
    head = f"{name}: {type_str}" if type_str else name
    if flags:
        return f"{head} | {', '.join(flags)}"
    return head


def child_objects(node):
    return node.find(f"{{{MD}}}ChildObjects")


def attributes_dsl(obj_node):
    result = []
    co = child_objects(obj_node)
    if co is None:
        return result
    for attr in co.findall(f"{{{MD}}}Attribute"):
        dsl = attr_to_dsl(attr)
        if dsl is not None:
            result.append(dsl)
    return result


def tabular_sections_dsl(obj_node):
    """Canonical shape: a map name -> column list, or name -> object when the section
    itself is customized (synonym/tooltip/comment/fillChecking/use/lineNumber*).
    A suppressed <StandardAttributes> block is the `lineNumber: ""` marker."""
    result = {}
    co = child_objects(obj_node)
    if co is None:
        return result
    for ts in co.findall(f"{{{MD}}}TabularSection"):
        tp = ts.find(f"{{{MD}}}Properties")
        if tp is None:
            continue
        name = (_p(tp, "Name") or "").strip()
        cols = []
        tco = ts.find(f"{{{MD}}}ChildObjects")
        if tco is not None:
            for attr in tco.findall(f"{{{MD}}}Attribute"):
                dsl = attr_to_dsl(attr)
                if dsl is not None:
                    cols.append(dsl)
        syn_node = tp.find(f"{{{MD}}}Synonym")
        syn = ml_value(syn_node)
        syn_custom = isinstance(syn, dict) or (isinstance(syn, str) and syn != split_camel(name))
        tooltip = ml_value(tp.find(f"{{{MD}}}ToolTip"))
        comment = _p(tp, "Comment") or ""
        fill_checking = _p(tp, "FillChecking") or ""
        if fill_checking == "DontCheck":
            fill_checking = ""
        use = _p(tp, "Use") or ""
        if use == "ForItem":
            use = ""
        sa_node = tp.find(f"{{{MD}}}StandardAttributes")
        has_block = sa_node is not None and bool(sa_node.findall(f"{{{XR}}}StandardAttribute"))
        line_number = {}
        if sa_node is not None and has_block:
            ln = None
            for candidate in sa_node.findall(f"{{{XR}}}StandardAttribute"):
                if candidate.get("name") == "LineNumber":
                    ln = candidate
                    break
            if ln is not None:
                ln_syn = ml_value(ln.find(f"{{{XR}}}Synonym"))
                if ln_syn is not None:
                    line_number["synonym"] = ln_syn
                ln_comment = (ln.findtext(f"{{{XR}}}Comment") or "")
                if ln_comment:
                    line_number["comment"] = ln_comment
                ln_fts = (ln.findtext(f"{{{XR}}}FullTextSearch") or "")
                if ln_fts and ln_fts != "Use":
                    line_number["fullTextSearch"] = ln_fts
                for tag, key in (("ToolTip", "tooltip"), ("Format", "format"),
                                 ("EditFormat", "editFormat")):
                    value = ml_value(ln.find(f"{{{XR}}}{tag}"))
                    if value is not None:
                        line_number[key] = value
                ln_chi = (ln.findtext(f"{{{XR}}}ChoiceHistoryOnInput") or "")
                if ln_chi and ln_chi != "Auto":
                    line_number["choiceHistoryOnInput"] = ln_chi
                fv = ln.find(f"{{{XR}}}FillValue")
                if fv is not None and (fv.get(XSI_NIL) or "") != "true":
                    xtype = fv.get(XSI_TYPE) or ""
                    if re.search(r'decimal$', xtype):
                        text = (fv.text or "").strip()
                        try:
                            line_number["fillValue"] = int(text) if re.match(r'^-?\d+$', text) else float(text)
                        except ValueError:
                            pass
        line_number_length = _p(tp, "LineNumberLength")
        customized = (syn_custom or tooltip is not None or comment or fill_checking or use
                      or line_number or not has_block or line_number_length)
        if customized:
            entry = {}
            if syn_custom:
                entry["synonym"] = syn
            if tooltip is not None:
                entry["tooltip"] = tooltip
            if comment:
                entry["comment"] = comment
            if fill_checking:
                entry["fillChecking"] = fill_checking
            if use:
                entry["use"] = use
            if line_number_length:
                entry["lineNumberLength"] = int(line_number_length)
            if not has_block:
                entry["lineNumber"] = ""
            elif line_number:
                entry["lineNumber"] = line_number
            entry["attributes"] = cols
            result[name] = entry
        else:
            result[name] = cols
    return result


def bool_prop(props, tag, default, out, key):
    value = props.findtext(f"{{{MD}}}{tag}")
    if value is None:
        return
    value = value.strip() == "true"
    if value != default:
        out[key] = value


def str_prop(props, tag, default, out, key):
    value = props.findtext(f"{{{MD}}}{tag}")
    if value is not None and value.strip() not in ("", default):
        out[key] = value


def int_prop(props, tag, default, out, key):
    value = props.findtext(f"{{{MD}}}{tag}")
    if value is not None and value.strip() != "":
        try:
            number = int(value)
        except ValueError:
            return
        if number != default:
            out[key] = number


def _p(props, tag):
    return props.findtext(f"{{{MD}}}{tag}")


def _enum_prop(props, tag, default, out, key):
    value = _p(props, tag)
    if value is not None and value.strip() != "" and value.strip() != default:
        out[key] = value.strip()


def _int_prop(props, tag, default, out, key):
    value = _p(props, tag)
    if value is None or value.strip() == "":
        return
    try:
        number = int(value)
    except ValueError:
        return
    if number != default:
        out[key] = number


def _ref_items(props, tag):
    node = props.find(f"{{{MD}}}{tag}")
    if node is None:
        return []
    return [(item.text or "").strip() for item in node.findall(f"{{{XR}}}Item")]


def enum_values_dsl(obj_node):
    """Enum values: a bare string when the synonym is the auto one and there is no
    comment, otherwise an object {name, synonym?, comment?}."""
    result = []
    co = child_objects(obj_node)
    if co is None:
        return result
    for ev in co.findall(f"{{{MD}}}EnumValue"):
        evp = ev.find(f"{{{MD}}}Properties")
        if evp is None:
            continue
        name = (_p(evp, "Name") or "").strip()
        syn_node = evp.find(f"{{{MD}}}Synonym")
        syn = ml_value(syn_node)
        comment = _p(evp, "Comment") or ""
        custom = None
        if isinstance(syn, str):
            if syn != split_camel(name):
                custom = syn
        elif syn is not None:
            custom = syn
        elif syn_node is not None:
            custom = ""
        if custom is not None or comment:
            entry = {"name": name}
            if custom is not None:
                entry["synonym"] = custom
            if comment:
                entry["comment"] = comment
            result.append(entry)
        else:
            result.append(name)
    return result


def dimensions_dsl(obj_node):
    result = []
    co = child_objects(obj_node)
    if co is None:
        return result
    for dim in co.findall(f"{{{MD}}}Dimension"):
        dsl = attr_to_dsl(dim)
        if dsl is not None:
            result.append(dsl)
    return result


def resources_dsl(obj_node):
    result = []
    co = child_objects(obj_node)
    if co is None:
        return result
    for res in co.findall(f"{{{MD}}}Resource"):
        dsl = attr_to_dsl(res)
        if dsl is not None:
            result.append(dsl)
    return result


def catalog_props(props, dsl):
    bool_prop(props, "Hierarchical", False, dsl, "hierarchical")
    str_prop(props, "HierarchyType", "HierarchyFoldersAndItems", dsl, "hierarchyType")
    bool_prop(props, "LimitLevelCount", False, dsl, "limitLevelCount")
    int_prop(props, "LevelCount", 2, dsl, "levelCount")
    bool_prop(props, "FoldersOnTop", True, dsl, "foldersOnTop")
    owners = [v.split(".", 1)[1] if v.startswith("Catalog.") else v
              for v in _ref_items(props, "Owners")]
    if owners:
        dsl["owners"] = owners
    str_prop(props, "SubordinationUse", "ToItems", dsl, "subordinationUse")
    int_prop(props, "CodeLength", 9, dsl, "codeLength")
    int_prop(props, "DescriptionLength", 25, dsl, "descriptionLength")
    str_prop(props, "CodeType", "String", dsl, "codeType")
    str_prop(props, "CodeAllowedLength", "Variable", dsl, "codeAllowedLength")
    bool_prop(props, "Autonumbering", True, dsl, "autonumbering")
    bool_prop(props, "CheckUnique", False, dsl, "checkUnique")
    bool_prop(props, "QuickChoice", False, dsl, "quickChoice")
    str_prop(props, "ChoiceMode", "BothWays", dsl, "choiceMode")
    str_prop(props, "DefaultPresentation", "AsDescription", dsl, "defaultPresentation")
    str_prop(props, "DataLockControlMode", "Managed", dsl, "dataLockControlMode")
    str_prop(props, "FullTextSearch", "Use", dsl, "fullTextSearch")
    bool_prop(props, "UseStandardCommands", True, dsl, "useStandardCommands")
    str_prop(props, "CreateOnInput", "Use", dsl, "createOnInput")
    str_prop(props, "EditType", "InDialog", dsl, "editType")
    bool_prop(props, "IncludeHelpInContents", False, dsl, "includeHelpInContents")
    str_prop(props, "ChoiceHistoryOnInput", "Auto", dsl, "choiceHistoryOnInput")
    str_prop(props, "PredefinedDataUpdate", "Auto", dsl, "predefinedDataUpdate")
    str_prop(props, "SearchStringModeOnInputByString", "Begin", dsl, "searchStringModeOnInputByString")
    str_prop(props, "FullTextSearchOnInputByString", "DontUse", dsl, "fullTextSearchOnInputByString")


def document_props(props, dsl):
    str_prop(props, "Numerator", "", dsl, "numerator")
    str_prop(props, "NumberType", "String", dsl, "numberType")
    int_prop(props, "NumberLength", 11, dsl, "numberLength")
    str_prop(props, "NumberAllowedLength", "Variable", dsl, "numberAllowedLength")
    str_prop(props, "NumberPeriodicity", "Year", dsl, "numberPeriodicity")
    bool_prop(props, "CheckUnique", True, dsl, "checkUnique")
    bool_prop(props, "Autonumbering", True, dsl, "autonumbering")
    str_prop(props, "Posting", "Allow", dsl, "posting")
    str_prop(props, "RealTimePosting", "Deny", dsl, "realTimePosting")
    str_prop(props, "RegisterRecordsDeletion", "AutoDelete", dsl, "registerRecordsDeletion")
    str_prop(props, "RegisterRecordsWritingOnPost", "WriteSelected", dsl,
             "registerRecordsWritingOnPost")
    str_prop(props, "SequenceFilling", "AutoFill", dsl, "sequenceFilling")
    bool_prop(props, "PostInPrivilegedMode", True, dsl, "postInPrivilegedMode")
    bool_prop(props, "UnpostInPrivilegedMode", True, dsl, "unpostInPrivilegedMode")
    records = _ref_items(props, "RegisterRecords")
    if records:
        dsl["registerRecords"] = records
    _data_history(props, dsl)
    str_prop(props, "DataLockControlMode", "Managed", dsl, "dataLockControlMode")
    str_prop(props, "FullTextSearch", "Use", dsl, "fullTextSearch")
    bool_prop(props, "UseStandardCommands", True, dsl, "useStandardCommands")
    str_prop(props, "CreateOnInput", "Use", dsl, "createOnInput")
    str_prop(props, "EditType", "InDialog", dsl, "editType")
    bool_prop(props, "IncludeHelpInContents", False, dsl, "includeHelpInContents")
    str_prop(props, "ChoiceHistoryOnInput", "Auto", dsl, "choiceHistoryOnInput")
    str_prop(props, "SearchStringModeOnInputByString", "Begin", dsl, "searchStringModeOnInputByString")
    str_prop(props, "FullTextSearchOnInputByString", "DontUse", dsl, "fullTextSearchOnInputByString")


def enum_props(props, dsl):
    str_prop(props, "CodeType", "String", dsl, "codeType")
    int_prop(props, "CodeLength", 9, dsl, "codeLength")
    str_prop(props, "CodeAllowedLength", "Variable", dsl, "codeAllowedLength")
    int_prop(props, "DescriptionLength", 25, dsl, "descriptionLength")
    bool_prop(props, "Autonumbering", True, dsl, "autonumbering")
    bool_prop(props, "CheckUnique", False, dsl, "checkUnique")
    bool_prop(props, "QuickChoice", True, dsl, "quickChoice")
    str_prop(props, "ChoiceMode", "BothWays", dsl, "choiceMode")
    str_prop(props, "DefaultPresentation", "AsDescription", dsl, "defaultPresentation")
    str_prop(props, "DataLockControlMode", "Managed", dsl, "dataLockControlMode")
    str_prop(props, "FullTextSearch", "Use", dsl, "fullTextSearch")
    bool_prop(props, "UseStandardCommands", False, dsl, "useStandardCommands")
    str_prop(props, "CreateOnInput", "DontUse", dsl, "createOnInput")
    str_prop(props, "EditType", "InDialog", dsl, "editType")
    bool_prop(props, "IncludeHelpInContents", False, dsl, "includeHelpInContents")
    str_prop(props, "ChoiceHistoryOnInput", "Auto", dsl, "choiceHistoryOnInput")
    str_prop(props, "PredefinedDataUpdate", "Auto", dsl, "predefinedDataUpdate")
    str_prop(props, "SearchStringModeOnInputByString", "Begin", dsl, "searchStringModeOnInputByString")
    str_prop(props, "FullTextSearchOnInputByString", "DontUse", dsl, "fullTextSearchOnInputByString")


def constant_props(props, dsl):
    value_type = type_shorthand(props.find(f"{{{MD}}}Type"))
    type_node = props.find(f"{{{MD}}}Type")
    if type_node is not None and not list(type_node):
        dsl["valueType"] = ""
    elif value_type:
        dsl["valueType"] = value_type
    default_form = _p(props, "DefaultForm")
    if default_form:
        dsl["defaultForm"] = default_form
    extended = ml_value(props.find(f"{{{MD}}}ExtendedPresentation"))
    if extended is not None:
        dsl["extendedPresentation"] = extended
    bool_prop(props, "PasswordMode", False, dsl, "passwordMode")
    for tag, key in (("Format", "format"), ("EditFormat", "editFormat"), ("ToolTip", "tooltip")):
        value = ml_value(props.find(f"{{{MD}}}{tag}"))
        if value is not None:
            dsl[key] = value
    bool_prop(props, "MarkNegatives", False, dsl, "markNegatives")
    mask = _p(props, "Mask")
    if mask:
        dsl["mask"] = mask
    bool_prop(props, "MultiLine", False, dsl, "multiLine")
    bool_prop(props, "ExtendedEdit", False, dsl, "extendedEdit")
    dsl.update(_min_max(props))
    str_prop(props, "FillChecking", "DontCheck", dsl, "fillChecking")
    str_prop(props, "ChoiceFoldersAndItems", "Items", dsl, "choiceFoldersAndItems")
    str_prop(props, "QuickChoice", "Auto", dsl, "quickChoice")
    choice_form = _p(props, "ChoiceForm")
    if choice_form:
        dsl["choiceForm"] = choice_form
    node = props.find(f"{{{MD}}}LinkByType")
    if node is not None:
        data_path = (node.findtext(f"{{{MD}}}DataPath") or "").strip()
        if data_path:
            item_text = (node.findtext(f"{{{MD}}}LinkItem") or "").strip()
            item = int(item_text) if item_text.isdigit() else 0
            dsl["linkByType"] = data_path if item == 0 else {"dataPath": data_path, "linkItem": item}
    _data_history(props, dsl)


def information_register_props(props, dsl):
    str_prop(props, "InformationRegisterPeriodicity", "Nonperiodical", dsl, "periodicity")
    str_prop(props, "WriteMode", "Independent", dsl, "writeMode")
    bool_prop(props, "MainFilterOnPeriod", False, dsl, "mainFilterOnPeriod")
    bool_prop(props, "EnableTotalsSliceFirst", False, dsl, "enableTotalsSliceFirst")
    bool_prop(props, "EnableTotalsSliceLast", False, dsl, "enableTotalsSliceLast")
    str_prop(props, "DataHistory", "DontUse", dsl, "dataHistory")
    bool_prop(props, "UpdateDataHistoryImmediatelyAfterWrite", False, dsl,
              "updateDataHistoryImmediatelyAfterWrite")
    bool_prop(props, "ExecuteAfterWriteDataHistoryVersionProcessing", False, dsl,
              "executeAfterWriteDataHistoryVersionProcessing")
    str_prop(props, "DataLockControlMode", "Managed", dsl, "dataLockControlMode")
    str_prop(props, "FullTextSearch", "Use", dsl, "fullTextSearch")
    bool_prop(props, "UseStandardCommands", True, dsl, "useStandardCommands")
    str_prop(props, "EditType", "InDialog", dsl, "editType")
    bool_prop(props, "IncludeHelpInContents", False, dsl, "includeHelpInContents")


def accumulation_register_props(props, dsl):
    str_prop(props, "RegisterType", "Balance", dsl, "registerType")
    bool_prop(props, "EnableTotalsSplitting", True, dsl, "enableTotalsSplitting")
    str_prop(props, "DataLockControlMode", "Managed", dsl, "dataLockControlMode")
    str_prop(props, "FullTextSearch", "Use", dsl, "fullTextSearch")
    bool_prop(props, "UseStandardCommands", True, dsl, "useStandardCommands")
    str_prop(props, "EditType", "InDialog", dsl, "editType")
    bool_prop(props, "IncludeHelpInContents", False, dsl, "includeHelpInContents")


def accounting_register_props(props, dsl):
    str_prop(props, "ChartOfAccounts", "", dsl, "chartOfAccounts")
    bool_prop(props, "Correspondence", False, dsl, "correspondence")
    int_prop(props, "PeriodAdjustmentLength", 0, dsl, "periodAdjustmentLength")
    bool_prop(props, "EnableTotalsSplitting", True, dsl, "enableTotalsSplitting")
    str_prop(props, "DataLockControlMode", "Managed", dsl, "dataLockControlMode")
    str_prop(props, "FullTextSearch", "Use", dsl, "fullTextSearch")
    bool_prop(props, "UseStandardCommands", True, dsl, "useStandardCommands")
    str_prop(props, "EditType", "InDialog", dsl, "editType")
    bool_prop(props, "IncludeHelpInContents", False, dsl, "includeHelpInContents")


def calculation_register_props(props, dsl):
    str_prop(props, "ChartOfCalculationTypes", "", dsl, "chartOfCalculationTypes")
    str_prop(props, "Periodicity", "Month", dsl, "periodicity")
    bool_prop(props, "ActionPeriod", False, dsl, "actionPeriod")
    bool_prop(props, "BasePeriod", False, dsl, "basePeriod")
    str_prop(props, "Schedule", "", dsl, "schedule")
    str_prop(props, "ScheduleValue", "", dsl, "scheduleValue")
    str_prop(props, "ScheduleDate", "", dsl, "scheduleDate")
    str_prop(props, "DataLockControlMode", "Managed", dsl, "dataLockControlMode")
    str_prop(props, "FullTextSearch", "Use", dsl, "fullTextSearch")
    bool_prop(props, "UseStandardCommands", True, dsl, "useStandardCommands")
    str_prop(props, "EditType", "InDialog", dsl, "editType")
    bool_prop(props, "IncludeHelpInContents", False, dsl, "includeHelpInContents")


PROP_HANDLERS = {
    "Catalog": catalog_props,
    "Document": document_props,
    "Enum": enum_props,
    "Constant": constant_props,
    "InformationRegister": information_register_props,
    "AccumulationRegister": accumulation_register_props,
    "AccountingRegister": accounting_register_props,
    "CalculationRegister": calculation_register_props,
}


def _ref_list(props, tag, item_tag="Item"):
    node = props.find(f"{{{MD}}}{tag}")
    if node is None:
        return []
    items = node.findall(f"{{{XR}}}{item_tag}")
    return [(it.text or "").strip() for it in items]


CURRENT_TYPE = [None]


def shared_props(props, dsl, obj_type):
    """The canonical shared block: meta-decompile.ps1 emits these for EVERY type,
    with a few type-dependent defaults (Enum quickChoice/useStandardCommands,
    createOnInput Use only for Catalog/Document, checkUnique true for ПВХ/ПС/Документ/
    Нумератор, codeSeries/presentation per family). Faithful port = emit for all."""
    bool_prop(props, "Hierarchical", False, dsl, "hierarchical")
    str_prop(props, "HierarchyType", "HierarchyFoldersAndItems", dsl, "hierarchyType")
    bool_prop(props, "LimitLevelCount", False, dsl, "limitLevelCount")
    int_prop(props, "LevelCount", 2, dsl, "levelCount")
    bool_prop(props, "FoldersOnTop", True, dsl, "foldersOnTop")
    owners = _ref_list(props, "Owners")
    if owners:
        dsl["owners"] = [v.split(".", 1)[1] if v.startswith("Catalog.") else v for v in owners]
    str_prop(props, "SubordinationUse", "ToItems", dsl, "subordinationUse")
    descr_default = {"ExchangePlan": 150, "ChartOfCharacteristicTypes": 100,
                     "ChartOfCalculationTypes": 100}.get(obj_type, 25)
    code_default = 5 if obj_type == "ChartOfCalculationTypes" else 9
    create_default = "Use" if obj_type in ("Catalog", "Document") else "DontUse"
    code_series_default = {"ChartOfCharacteristicTypes": "WholeCharacteristicKind",
                           "ChartOfAccounts": "WholeChartOfAccounts"}.get(obj_type, "WholeCatalog")
    check_unique_default = obj_type in ("ChartOfCharacteristicTypes", "ChartOfAccounts",
                                        "Document", "DocumentNumerator")
    presentation_default = "AsCode" if obj_type == "ChartOfAccounts" else "AsDescription"
    int_prop(props, "CodeLength", code_default, dsl, "codeLength")
    int_prop(props, "DescriptionLength", descr_default, dsl, "descriptionLength")
    str_prop(props, "CodeType", "String", dsl, "codeType")
    str_prop(props, "CodeAllowedLength", "Variable", dsl, "codeAllowedLength")
    bool_prop(props, "Autonumbering", True, dsl, "autonumbering")
    bool_prop(props, "CheckUnique", check_unique_default, dsl, "checkUnique")
    str_prop(props, "CodeSeries", code_series_default, dsl, "codeSeries")
    str_prop(props, "DefaultPresentation", presentation_default, dsl, "defaultPresentation")
    if obj_type != "Constant":
        bool_prop(props, "QuickChoice", obj_type == "Enum", dsl, "quickChoice")
    str_prop(props, "ChoiceMode", "BothWays", dsl, "choiceMode")
    str_prop(props, "DataLockControlMode", "Managed", dsl, "dataLockControlMode")
    str_prop(props, "FullTextSearch", "Use", dsl, "fullTextSearch")
    bool_prop(props, "UseStandardCommands", obj_type not in ("Enum", "CommonForm"),
              dsl, "useStandardCommands")
    str_prop(props, "CreateOnInput", create_default, dsl, "createOnInput")
    str_prop(props, "EditType", "InDialog", dsl, "editType")
    bool_prop(props, "IncludeHelpInContents", False, dsl, "includeHelpInContents")
    str_prop(props, "ChoiceHistoryOnInput", "Auto", dsl, "choiceHistoryOnInput")
    str_prop(props, "PredefinedDataUpdate", "Auto", dsl, "predefinedDataUpdate")
    str_prop(props, "SearchStringModeOnInputByString", "Begin", dsl, "searchStringModeOnInputByString")
    str_prop(props, "FullTextSearchOnInputByString", "DontUse", dsl, "fullTextSearchOnInputByString")


def _catalog_like(props, dsl, *legacy):
    """Kept for the family handlers: the shared block now lives in shared_props(),
    which is exactly what the canonical emitter does for every type."""
    return


def _data_history(props, dsl):
    str_prop(props, "DataHistory", "DontUse", dsl, "dataHistory")
    bool_prop(props, "UpdateDataHistoryImmediatelyAfterWrite", False, dsl,
              "updateDataHistoryImmediatelyAfterWrite")
    bool_prop(props, "ExecuteAfterWriteDataHistoryVersionProcessing", False, dsl,
              "executeAfterWriteDataHistoryVersionProcessing")


def chart_of_characteristic_types_props(props, dsl):
    _catalog_like(props, dsl, 100, 9, "DontUse", "Managed", "WholeCharacteristicKind",
                  True, "AsDescription", False, True)
    _data_history(props, dsl)
    ext = _p(props, "CharacteristicExtValues")
    if ext:
        dsl["characteristicExtValues"] = ext
    type_node = props.find(f"{{{MD}}}Type")
    if type_node is not None:
        shorthand = type_shorthand(type_node)
        if shorthand and shorthand != "Boolean + String(100) + Number(15,2) + DateTime":
            dsl["valueType"] = shorthand


def chart_of_accounts_props(props, dsl):
    _catalog_like(props, dsl, 25, 9, "DontUse", "Managed", "WholeChartOfAccounts",
                  True, "AsCode", False, True)
    ext = _p(props, "ExtDimensionTypes")
    if ext:
        dsl["extDimensionTypes"] = ext
    int_prop(props, "MaxExtDimensionCount", 3 if ext else 0, dsl, "maxExtDimensionCount")
    mask = _p(props, "CodeMask")
    if mask:
        dsl["codeMask"] = mask
    bool_prop(props, "AutoOrderByCode", True, dsl, "autoOrderByCode")
    int_prop(props, "OrderLength", 9, dsl, "orderLength")
    _data_history(props, dsl)


def chart_of_calculation_types_props(props, dsl):
    _catalog_like(props, dsl, 100, 5, "DontUse", "Managed", "WholeCatalog",
                  True, "AsDescription", False, True)
    str_prop(props, "DependenceOnCalculationTypes", "DontUse", dsl, "dependenceOnCalculationTypes")
    bool_prop(props, "ActionPeriodUse", False, dsl, "actionPeriodUse")
    base_types = _ref_list(props, "BaseCalculationTypes")
    if base_types:
        dsl["baseCalculationTypes"] = base_types
    _data_history(props, dsl)


def exchange_plan_props(props, dsl):
    _catalog_like(props, dsl, 150, 9, "DontUse", "Managed", "WholeCatalog",
                  False, "AsDescription", False, True)
    bool_prop(props, "DistributedInfoBase", False, dsl, "distributedInfoBase")
    bool_prop(props, "IncludeConfigurationExtensions", False, dsl, "includeConfigurationExtensions")
    _data_history(props, dsl)


def business_process_props(props, dsl):
    str_prop(props, "NumberType", "String", dsl, "numberType")
    int_prop(props, "NumberLength", 11, dsl, "numberLength")
    str_prop(props, "NumberAllowedLength", "Variable", dsl, "numberAllowedLength")
    str_prop(props, "NumberPeriodicity", "Nonperiodical", dsl, "numberPeriodicity")
    bool_prop(props, "CheckUnique", True, dsl, "checkUnique")
    bool_prop(props, "Autonumbering", True, dsl, "autonumbering")
    task = _p(props, "Task")
    if task:
        dsl["task"] = task
    bool_prop(props, "CreateTaskInPrivilegedMode", True, dsl, "createTaskInPrivilegedMode")
    str_prop(props, "DataLockControlMode", "Managed", dsl, "dataLockControlMode")
    str_prop(props, "FullTextSearch", "Use", dsl, "fullTextSearch")
    bool_prop(props, "UseStandardCommands", True, dsl, "useStandardCommands")
    str_prop(props, "EditType", "InDialog", dsl, "editType")
    bool_prop(props, "IncludeHelpInContents", False, dsl, "includeHelpInContents")
    str_prop(props, "ChoiceHistoryOnInput", "Auto", dsl, "choiceHistoryOnInput")


def task_props(props, dsl):
    str_prop(props, "NumberType", "String", dsl, "numberType")
    int_prop(props, "NumberLength", 14, dsl, "numberLength")
    str_prop(props, "NumberAllowedLength", "Variable", dsl, "numberAllowedLength")
    bool_prop(props, "CheckUnique", True, dsl, "checkUnique")
    bool_prop(props, "Autonumbering", True, dsl, "autonumbering")
    prefix = _p(props, "TaskNumberAutoPrefix")
    if prefix and prefix != "BusinessProcessNumber":
        dsl["taskNumberAutoPrefix"] = prefix
    int_prop(props, "DescriptionLength", 150, dsl, "descriptionLength")
    addressing = _p(props, "Addressing")
    if addressing:
        dsl["addressing"] = addressing
    main_attr = _p(props, "MainAddressingAttribute")
    if main_attr:
        dsl["mainAddressingAttribute"] = main_attr
    performer = _p(props, "CurrentPerformer")
    if performer:
        dsl["currentPerformer"] = performer
    str_prop(props, "DefaultPresentation", "AsDescription", dsl, "defaultPresentation")
    str_prop(props, "DataLockControlMode", "Managed", dsl, "dataLockControlMode")
    str_prop(props, "FullTextSearch", "Use", dsl, "fullTextSearch")
    bool_prop(props, "UseStandardCommands", True, dsl, "useStandardCommands")
    str_prop(props, "EditType", "InDialog", dsl, "editType")
    bool_prop(props, "IncludeHelpInContents", False, dsl, "includeHelpInContents")
    str_prop(props, "ChoiceHistoryOnInput", "Auto", dsl, "choiceHistoryOnInput")


PROP_HANDLERS.update({
    "ChartOfCharacteristicTypes": chart_of_characteristic_types_props,
    "ChartOfAccounts": chart_of_accounts_props,
    "ChartOfCalculationTypes": chart_of_calculation_types_props,
    "ExchangePlan": exchange_plan_props,
    "BusinessProcess": business_process_props,
    "Task": task_props,
})


def _children_by_tag(obj_node, tag):
    out = []
    co = child_objects(obj_node)
    if co is None:
        return out
    for node in co.findall(f"{{{MD}}}{tag}"):
        dsl = attr_to_dsl(node)
        if dsl is not None:
            out.append(dsl)
    return out


def _forms_and_presentations(props, dsl):
    for key, tag in (
            ("defaultObjectForm", "DefaultObjectForm"), ("defaultFolderForm", "DefaultFolderForm"),
            ("defaultListForm", "DefaultListForm"), ("defaultChoiceForm", "DefaultChoiceForm"),
            ("defaultFolderChoiceForm", "DefaultFolderChoiceForm"),
            ("auxiliaryObjectForm", "AuxiliaryObjectForm"),
            ("auxiliaryFolderForm", "AuxiliaryFolderForm"), ("auxiliaryListForm", "AuxiliaryListForm"),
            ("auxiliaryChoiceForm", "AuxiliaryChoiceForm"),
            ("auxiliaryFolderChoiceForm", "AuxiliaryFolderChoiceForm"),
            ("defaultRecordForm", "DefaultRecordForm"), ("auxiliaryRecordForm", "AuxiliaryRecordForm")):
        value = _p(props, tag)
        if value:
            dsl[key] = value
    for tag, key in (("ObjectPresentation", "objectPresentation"),
                     ("ExtendedObjectPresentation", "extendedObjectPresentation"),
                     ("RecordPresentation", "recordPresentation"),
                     ("ExtendedRecordPresentation", "extendedRecordPresentation"),
                     ("ListPresentation", "listPresentation"),
                     ("ExtendedListPresentation", "extendedListPresentation"),
                     ("Explanation", "explanation")):
        value = ml_value(props.find(f"{{{MD}}}{tag}"))
        if value is not None:
            dsl[key] = value


def _input_by_string(props, dsl, default_code=9, default_descr=25):
    node = props.find(f"{{{MD}}}InputByString")
    if node is None:
        return
    actual = [(f.text or "").strip() for f in node.findall(f"{{{XR}}}Field")]
    code_len = _p(props, "CodeLength")
    descr_len = _p(props, "DescriptionLength")
    code = int(code_len) if code_len not in (None, "") else default_code
    descr = int(descr_len) if descr_len not in (None, "") else default_descr
    expected = []
    if descr > 0:
        expected.append("StandardAttribute.Description")
    if code > 0:
        expected.append("StandardAttribute.Code")
    shortened = [re.sub(r'^.*?\.(StandardAttribute|Attribute)\.(.+)$', r'\1.\2', v) for v in actual]
    if shortened != expected:
        dsl["inputByString"] = shortened


def _common_epilogue(props, dsl, default_code=9, default_descr=25):
    _input_by_string(props, dsl, default_code, default_descr)
    based_on = _ref_list(props, "BasedOn")
    if based_on:
        dsl["basedOn"] = based_on
    node = props.find(f"{{{MD}}}DataLockFields")
    if node is not None:
        fields = [(f.text or "").strip() for f in node.findall(f"{{{XR}}}Field")]
        fields = [re.sub(r'^.*?\.(StandardAttribute|Attribute)\.(.+)$', r'\1.\2', v) for v in fields]
        if fields:
            dsl["dataLockFields"] = fields
    _forms_and_presentations(props, dsl)


def report_props(props, dsl):
    for key, tag in (("defaultForm", "DefaultForm"), ("auxiliaryForm", "AuxiliaryForm"),
                     ("mainDataCompositionSchema", "MainDataCompositionSchema"),
                     ("defaultSettingsForm", "DefaultSettingsForm"),
                     ("auxiliarySettingsForm", "AuxiliarySettingsForm"),
                     ("defaultVariantForm", "DefaultVariantForm"),
                     ("variantsStorage", "VariantsStorage"), ("settingsStorage", "SettingsStorage")):
        value = _p(props, tag)
        if value:
            dsl[key] = value
    extended = ml_value(props.find(f"{{{MD}}}ExtendedPresentation"))
    if extended is not None:
        dsl["extendedPresentation"] = extended
    bool_prop(props, "UseStandardCommands", True, dsl, "useStandardCommands")
    bool_prop(props, "IncludeHelpInContents", False, dsl, "includeHelpInContents")


def data_processor_props(props, dsl):
    for key, tag in (("defaultForm", "DefaultForm"), ("auxiliaryForm", "AuxiliaryForm")):
        value = _p(props, tag)
        if value:
            dsl[key] = value
    extended = ml_value(props.find(f"{{{MD}}}ExtendedPresentation"))
    if extended is not None:
        dsl["extendedPresentation"] = extended
    bool_prop(props, "UseStandardCommands", True, dsl, "useStandardCommands")
    bool_prop(props, "IncludeHelpInContents", False, dsl, "includeHelpInContents")


def defined_type_props(props, dsl):
    value_type = type_shorthand(props.find(f"{{{MD}}}Type"))
    if value_type:
        dsl["valueType"] = value_type


def functional_option_props(props, dsl):
    location = _p(props, "Location")
    if location:
        dsl["location"] = location
    bool_prop(props, "PrivilegedGetMode", True, dsl, "privilegedGetMode")
    node = props.find(f"{{{MD}}}Content")
    if node is not None:
        items = [(it.text or "").strip() for it in node.findall(f"{{{XR}}}Object")]
        if items:
            dsl["content"] = items


def document_journal_props(props, dsl):
    for key, tag in (("defaultForm", "DefaultForm"), ("auxiliaryForm", "AuxiliaryForm")):
        value = _p(props, tag)
        if value:
            dsl[key] = value
    registered = _ref_list(props, "RegisteredDocuments")
    if registered:
        dsl["registeredDocuments"] = registered


def sequence_props(props, dsl):
    str_prop(props, "MoveBoundaryOnPosting", "DontMove", dsl, "moveBoundaryOnPosting")
    documents = _ref_list(props, "Documents")
    if documents:
        dsl["documents"] = documents
    records = _ref_list(props, "RegisterRecords")
    if records:
        dsl["registerRecords"] = records


def filter_criterion_props(props, dsl):
    value_type = type_shorthand(props.find(f"{{{MD}}}Type"))
    if value_type:
        dsl["valueType"] = value_type
    node = props.find(f"{{{MD}}}Content")
    if node is not None:
        items = [(it.text or "").strip() for it in node.findall(f"{{{XR}}}Item")]
        if items:
            dsl["content"] = items
    for key, tag in (("defaultForm", "DefaultForm"), ("auxiliaryForm", "AuxiliaryForm")):
        value = _p(props, tag)
        if value:
            dsl[key] = value


def document_numerator_props(props, dsl):
    str_prop(props, "NumberType", "String", dsl, "numberType")
    int_prop(props, "NumberLength", 11, dsl, "numberLength")
    str_prop(props, "NumberAllowedLength", "Variable", dsl, "numberAllowedLength")
    str_prop(props, "NumberPeriodicity", "Year", dsl, "numberPeriodicity")
    bool_prop(props, "CheckUnique", True, dsl, "checkUnique")


def settings_storage_props(props, dsl):
    for key, tag in (("defaultSaveForm", "DefaultSaveForm"), ("defaultLoadForm", "DefaultLoadForm"),
                     ("auxiliarySaveForm", "AuxiliarySaveForm"),
                     ("auxiliaryLoadForm", "AuxiliaryLoadForm")):
        value = _p(props, tag)
        if value:
            dsl[key] = value


def common_module_props(props, dsl):
    for key, tag, default in (("global", "Global", False),
                              ("clientManagedApplication", "ClientManagedApplication", False),
                              ("server", "Server", False),
                              ("externalConnection", "ExternalConnection", False),
                              ("clientOrdinaryApplication", "ClientOrdinaryApplication", False),
                              ("serverCall", "ServerCall", False),
                              ("privileged", "Privileged", False)):
        bool_prop(props, tag, default, dsl, key)
    str_prop(props, "ReturnValuesReuse", "DontUse", dsl, "returnValuesReuse")


def event_subscription_props(props, dsl):
    node = props.find(f"{{{MD}}}Source")
    if node is not None:
        sources = []
        for child in node:
            if not isinstance(child.tag, str):
                continue
            local = etree.QName(child.tag).localname
            if local in ("Type", "TypeSet"):
                raw = (child.text or "").strip()
                sources.append(raw.split(":", 1)[1] if ":" in raw else raw)
        if sources:
            dsl["source"] = sources
    str_prop(props, "Event", "BeforeWrite", dsl, "event")
    handler = _p(props, "Handler")
    if handler:
        dsl["handler"] = handler


def common_form_props(props, dsl):
    str_prop(props, "FormType", "Managed", dsl, "formType")
    node = props.find(f"{{{MD}}}UsePurposes")
    if node is not None:
        purposes = [(v.text or "").strip() for v in node.findall(f"{{{V8}}}Value")]
        default = ["PlatformApplication", "MobilePlatformApplication"]
        if purposes and purposes != default:
            dsl["usePurposes"] = purposes
    extended = ml_value(props.find(f"{{{MD}}}ExtendedPresentation"))
    if extended is not None:
        dsl["extendedPresentation"] = extended
    bool_prop(props, "UseStandardCommands", False, dsl, "useStandardCommands")
    bool_prop(props, "IncludeHelpInContents", False, dsl, "includeHelpInContents")


def common_attribute_props(props, dsl):
    value_type = type_shorthand(props.find(f"{{{MD}}}Type"))
    if value_type and value_type != "String(0)":
        dsl["valueType"] = value_type
    bool_prop(props, "PasswordMode", False, dsl, "passwordMode")
    for tag, key in (("Format", "format"), ("EditFormat", "editFormat"), ("ToolTip", "tooltip")):
        value = ml_value(props.find(f"{{{MD}}}{tag}"))
        if value is not None:
            dsl[key] = value
    bool_prop(props, "MarkNegatives", False, dsl, "markNegatives")
    mask = _p(props, "Mask")
    if mask:
        dsl["mask"] = mask
    bool_prop(props, "MultiLine", False, dsl, "multiLine")
    bool_prop(props, "ExtendedEdit", False, dsl, "extendedEdit")
    dsl.update(_min_max(props))
    bool_prop(props, "FillFromFillingValue", False, dsl, "fillFromFillingValue")
    node = props.find(f"{{{MD}}}FillValue")
    if node is not None:
        if (node.get(XSI_NIL) or "") == "true":
            if (value_type or "String(0)").startswith(("String", "Number")):
                dsl["fillValue"] = {"nil": True}
        else:
            xtype = node.get(XSI_TYPE) or ""
            text = node.text or ""
            if "DesignTimeRef" in xtype and text == "":
                dsl["fillValue"] = {"emptyRef": True}
            elif re.search(r'decimal$', xtype):
                if text != "0":
                    try:
                        dsl["fillValue"] = int(text) if re.match(r'^-?\d+$', text) else float(text)
                    except ValueError:
                        pass
            elif text:
                dsl["fillValue"] = text
    str_prop(props, "FillChecking", "DontCheck", dsl, "fillChecking")
    str_prop(props, "ChoiceFoldersAndItems", "Items", dsl, "choiceFoldersAndItems")
    str_prop(props, "QuickChoice", "Auto", dsl, "quickChoice")
    str_prop(props, "CreateOnInput", "Auto", dsl, "createOnInput")
    choice_form = _p(props, "ChoiceForm")
    if choice_form:
        dsl["choiceForm"] = choice_form
    str_prop(props, "ChoiceHistoryOnInput", "Auto", dsl, "choiceHistoryOnInput")
    node = props.find(f"{{{MD}}}Content")
    if node is not None:
        content = []
        for item in node.findall(f"{{{XR}}}Item"):
            metadata = (item.findtext(f"{{{XR}}}Metadata") or "").strip()
            use = (item.findtext(f"{{{XR}}}Use") or "Use").strip()
            conditional = (item.findtext(f"{{{XR}}}ConditionalSeparation") or "").strip()
            if use == "Use" and not conditional:
                content.append(metadata)
            else:
                entry = {"metadata": metadata}
                if use != "Use":
                    entry["use"] = use
                if conditional:
                    entry["conditionalSeparation"] = conditional
                content.append(entry)
        if content:
            dsl["content"] = content
    str_prop(props, "AutoUse", "DontUse", dsl, "autoUse")
    str_prop(props, "DataSeparation", "DontUse", dsl, "dataSeparation")
    str_prop(props, "SeparatedDataUse", "Independently", dsl, "separatedDataUse")
    for tag, key in (("DataSeparationValue", "dataSeparationValue"),
                     ("DataSeparationUse", "dataSeparationUse"),
                     ("ConditionalSeparation", "conditionalSeparation")):
        value = _p(props, tag)
        if value:
            dsl[key] = value
    str_prop(props, "UsersSeparation", "DontUse", dsl, "usersSeparation")
    str_prop(props, "AuthenticationSeparation", "DontUse", dsl, "authenticationSeparation")
    str_prop(props, "ConfigurationExtensionsSeparation", "DontUse", dsl,
             "configurationExtensionsSeparation")
    str_prop(props, "Indexing", "DontIndex", dsl, "indexing")
    str_prop(props, "DataHistory", "Use", dsl, "dataHistory")
    str_prop(props, "FullTextSearch", "Use", dsl, "fullTextSearch")


def session_parameter_props(props, dsl):
    value_type = type_shorthand(props.find(f"{{{MD}}}Type"))
    if value_type:
        dsl["valueType"] = value_type


def functional_options_parameter_props(props, dsl):
    node = props.find(f"{{{MD}}}Use")
    if node is not None:
        items = [(it.text or "").strip() for it in node.findall(f"{{{XR}}}Item")]
        if items:
            dsl["use"] = items


def ws_reference_props(props, dsl):
    url = _p(props, "LocationURL")
    if url:
        dsl["locationURL"] = url


def common_picture_props(props, dsl):
    bool_prop(props, "AvailabilityForChoice", False, dsl, "availabilityForChoice")
    bool_prop(props, "AvailabilityForAppearance", False, dsl, "availabilityForAppearance")


def common_template_props(props, dsl):
    str_prop(props, "TemplateType", "SpreadsheetDocument", dsl, "templateType")


def command_group_props(props, dsl):
    str_prop(props, "Representation", "Auto", dsl, "representation")
    command_picture(props, dsl)
    tooltip = ml_value(props.find(f"{{{MD}}}ToolTip"))
    if tooltip is not None:
        dsl["tooltip"] = tooltip
    str_prop(props, "Category", "NavigationPanel", dsl, "category")


def common_command_props(props, dsl):
    group = _p(props, "Group")
    if group:
        dsl["group"] = group
    str_prop(props, "Representation", "Auto", dsl, "representation")
    tooltip = ml_value(props.find(f"{{{MD}}}ToolTip"))
    if tooltip is not None:
        dsl["tooltip"] = tooltip
    shortcut = _p(props, "Shortcut")
    if shortcut:
        dsl["shortcut"] = shortcut
    param_type = type_shorthand(props.find(f"{{{MD}}}CommandParameterType"))
    if param_type:
        dsl["commandParameterType"] = param_type
    str_prop(props, "ParameterUseMode", "Single", dsl, "parameterUseMode")
    bool_prop(props, "ModifiesData", False, dsl, "modifiesData")
    str_prop(props, "OnMainServerUnavalableBehavior", "Auto", dsl,
             "onMainServerUnavalableBehavior")


def scheduled_job_props(props, dsl):
    for tag, key in (("MethodName", "methodName"), ("Description", "description"), ("Key", "key")):
        value = _p(props, tag)
        if value:
            dsl[key] = value
    bool_prop(props, "Use", False, dsl, "use")
    bool_prop(props, "Predefined", False, dsl, "predefined")
    int_prop(props, "RestartCountOnFailure", 3, dsl, "restartCountOnFailure")
    int_prop(props, "RestartIntervalOnFailure", 10, dsl, "restartIntervalOnFailure")


def web_service_props(props, dsl):
    namespace = _p(props, "Namespace")
    if namespace:
        dsl["namespace"] = namespace
    node = props.find(f"{{{MD}}}XDTOPackages")
    if node is not None:
        packages = []
        for item in node.findall(f"{{{XR}}}Item"):
            value = item.find(f"{{{XR}}}Value")
            if value is not None:
                packages.append((value.text or "").strip())
        if packages:
            dsl["xdtoPackages"] = packages
    descriptor = _p(props, "DescriptorFileName")
    if descriptor and descriptor != f"{dsl['name']}.1cws":
        dsl["descriptorFileName"] = descriptor
    str_prop(props, "ReuseSessions", "DontUse", dsl, "reuseSessions")
    int_prop(props, "SessionMaxAge", 20, dsl, "sessionMaxAge")


def http_service_props(props, dsl):
    root_url = _p(props, "RootURL")
    if root_url and root_url != dsl["name"].lower():
        dsl["rootURL"] = root_url
    str_prop(props, "ReuseSessions", "DontUse", dsl, "reuseSessions")
    int_prop(props, "SessionMaxAge", 20, dsl, "sessionMaxAge")


PROP_HANDLERS.update({
    "Report": report_props,
    "DataProcessor": data_processor_props,
    "DefinedType": defined_type_props,
    "FunctionalOption": functional_option_props,
    "DocumentJournal": document_journal_props,
    "Sequence": sequence_props,
    "FilterCriterion": filter_criterion_props,
    "DocumentNumerator": document_numerator_props,
    "SettingsStorage": settings_storage_props,
    "CommonModule": common_module_props,
    "EventSubscription": event_subscription_props,
    "CommonForm": common_form_props,
    "CommonAttribute": common_attribute_props,
    "SessionParameter": session_parameter_props,
    "FunctionalOptionsParameter": functional_options_parameter_props,
    "WSReference": ws_reference_props,
    "CommonPicture": common_picture_props,
    "CommonTemplate": common_template_props,
    "CommandGroup": command_group_props,
    "CommonCommand": common_command_props,
    "ScheduledJob": scheduled_job_props,
    "WebService": web_service_props,
    "HTTPService": http_service_props,
})


def _short_field_ref(ref):
    return ref.split(".")[-1] if ref else None


def _eds_field_list(props, tag):
    node = props.find(f"{{{MD}}}{tag}")
    if node is None:
        return []
    return [_short_field_ref((f.text or "").strip()) for f in node.findall(f"{{{XR}}}Field")]


def _eds_table_dsl(table_path, table_name):
    """One EDS table file -> DSL entry. Empty dict means the short form (fields only)."""
    root = etree.parse(str(table_path)).getroot()
    obj = next((c for c in root if isinstance(c.tag, str)), None)
    if obj is None:
        return None, []
    props = obj.find(f"{{{MD}}}Properties")
    if props is None:
        return None, []
    table = {}
    syn_node = props.find(f"{{{MD}}}Synonym")
    syn = ml_value(syn_node)
    if isinstance(syn, str):
        if syn != split_camel(table_name):
            table["synonym"] = syn
    elif syn is not None:
        table["synonym"] = syn
    elif syn_node is not None:
        table["synonym"] = ""
    comment = _p(props, "Comment")
    if comment:
        table["comment"] = comment
    table_type = _p(props, "TableType")
    if table_type and table_type != "Table":
        table["tableType"] = table_type
    name_in_source = _p(props, "NameInDataSource")
    if name_in_source and name_in_source != table_name:
        table["nameInDataSource"] = name_in_source
    expression = _p(props, "ExpressionInDataSource")
    if expression:
        table["expressionInDataSource"] = expression
    data_type = _p(props, "TableDataType")
    if data_type and data_type != "NonobjectData":
        table["tableDataType"] = data_type
    keys = _eds_field_list(props, "KeyFields")
    if keys:
        table["keyFields"] = keys
    for tag, key in (("PresentationField", "presentationField"),
                     ("ParentField", "parentField"), ("DataVersionField", "dataVersionField")):
        value = _short_field_ref(_p(props, tag))
        if value:
            table[key] = value
    ibs = _eds_field_list(props, "InputByString")
    auto = [table["presentationField"]] if table.get("presentationField") else []
    if ibs != auto:
        table["inputByString"] = ibs
    lock_fields = _eds_field_list(props, "DataLockFields")
    if lock_fields:
        table["dataLockFields"] = lock_fields
    if (_p(props, "ReadOnly") or "") == "true":
        table["readOnly"] = True
    isolation = _p(props, "TransactionsIsolationLevel")
    if isolation and isolation != "Auto":
        table["transactionsIsolationLevel"] = isolation
    lock_mode = _p(props, "DataLockControlMode")
    if lock_mode and lock_mode != "Automatic":
        table["dataLockControlMode"] = lock_mode
    if (_p(props, "UseStandardCommands") or "") == "false":
        table["useStandardCommands"] = False
    if (_p(props, "QuickChoice") or "") == "true":
        table["quickChoice"] = True
    edit_type = _p(props, "EditType")
    if edit_type and edit_type != "InDialog":
        table["editType"] = edit_type
    for tag, key in (("DefaultObjectForm", "defaultObjectForm"),
                     ("DefaultRecordForm", "defaultRecordForm"),
                     ("DefaultListForm", "defaultListForm"),
                     ("DefaultChoiceForm", "defaultChoiceForm")):
        value = _p(props, tag)
        if value:
            table[key] = value
    based_on = _ref_list(props, "BasedOn")
    if based_on:
        table["basedOn"] = based_on
    fields = []
    child = obj.find(f"{{{MD}}}ChildObjects")
    if child is not None:
        for field in child.findall(f"{{{MD}}}Field"):
            dsl = attr_to_dsl(field)
            if dsl is not None:
                fields.append(dsl)
    return table, fields


def external_data_source_props(props, dsl, source_path=None, obj_name=None):
    lock_mode = _p(props, "DataLockControlMode")
    if lock_mode and lock_mode != "Automatic":
        dsl["dataLockControlMode"] = lock_mode
    if not source_path or not obj_name:
        return
    validate_segment(obj_name, "объекта для каталога источника")
    source_dir = os.path.join(os.path.dirname(os.path.realpath(source_path)), obj_name)
    obj = None
    root = etree.parse(str(source_path)).getroot()
    for child in root:
        if isinstance(child.tag, str):
            obj = child
            break
    if obj is None:
        return
    child_objs = obj.find(f"{{{MD}}}ChildObjects")
    if child_objs is None:
        return
    tables = {}
    # The containment root also covers the source's own directory chain, not just the
    # object folder, so a source placed in a sibling tree cannot be used to read outside.
    source_root = os.path.realpath(os.path.dirname(os.path.realpath(source_path)))
    for table_node in child_objs.findall(f"{{{MD}}}Table"):
        table_name = (table_node.text or "").strip()
        # The registry is untrusted XML: a name is a single file-name segment, and the
        # resolved path must stay under the source root (a symlinked Tables directory or
        # a '..' name must not read outside and leak external content into the draft).
        validate_segment(table_name, "таблицы в реестре источника")
        tables_dir = os.path.join(source_dir, "Tables")
        table_path = os.path.join(tables_dir, f"{table_name}.xml")
        if os.path.islink(tables_dir) or os.path.islink(table_path):
            err(f"каталог или файл таблицы — symlink, чтение отклонено: {table_path}")
            sys.exit(2)
        real_table = os.path.realpath(table_path)
        try:
            inside = os.path.commonpath([source_root, real_table]) == source_root
        except ValueError:
            inside = False
        if not inside:
            err(f"файл таблицы вне каталога источника: {table_path}")
            sys.exit(2)
        if not os.path.isfile(table_path):
            err(f"файл таблицы не найден: {table_path}")
            sys.exit(2)
        table, fields = _eds_table_dsl(table_path, table_name)
        if table is None:
            continue
        tables[table_name] = fields if not table else {**table, "fields": fields}
    if tables:
        dsl["tables"] = tables
    functions = {}
    for fn_node in child_objs.findall(f"{{{MD}}}Function"):
        fp = fn_node.find(f"{{{MD}}}Properties")
        if fp is None:
            continue
        fn_name = (_p(fp, "Name") or "").strip()
        fn_expr = _p(fp, "ExpressionInDataSource") or ""
        fn_returns = type_shorthand(fp.find(f"{{{MD}}}Type"))
        fn_syn = ml_value(fp.find(f"{{{MD}}}Synonym"))
        fn_comment = _p(fp, "Comment") or ""
        no_value = (_p(fp, "ReturnValue") or "") == "false"
        syn_custom = False
        if isinstance(fn_syn, dict):
            syn_custom = True
        elif isinstance(fn_syn, str):
            syn_custom = fn_syn != split_camel(fn_name) and fn_syn != ""
        if not no_value and not fn_comment and not syn_custom and fn_returns != "String":
            functions[fn_name] = {"expression": fn_expr, "returns": fn_returns}
        elif not no_value and not fn_comment and not syn_custom:
            functions[fn_name] = fn_expr
        else:
            entry = {"expression": fn_expr}
            if no_value:
                entry["returnValue"] = False
            elif fn_returns:
                entry["returns"] = fn_returns
            if syn_custom:
                entry["synonym"] = fn_syn
            if fn_comment:
                entry["comment"] = fn_comment
            functions[fn_name] = entry
    if functions:
        dsl["functions"] = functions


def _ch_scalar(node):
    if node is None:
        return None
    if (node.get(XSI_NIL) or "") == "true":
        return None
    xtype = node.get(XSI_TYPE) or ""
    text = node.text or ""
    if re.search(r'boolean$', xtype):
        return text.strip() == "true"
    if re.search(r'decimal$', xtype):
        try:
            return int(text) if re.match(r'^-?\d+$', text) else float(text)
        except ValueError:
            return text
    if re.search(r'DesignTimeRef$', xtype) and text == "":
        return {"emptyRef": True}
    return text


def _choice_param_value(node):
    xtype = node.get(XSI_TYPE) or ""
    if re.search(r'FixedArray$', xtype):
        return [_ch_scalar(v) for v in node.findall(f"{{{V8}}}Value")]
    return _ch_scalar(node)


def parse_choice_parameter_links(parent, ns="md", tag="ChoiceParameterLinks"):
    uri = MD if ns == "md" else XR
    node = parent.find(f"{{{uri}}}{tag}")
    if node is None:
        return None
    links = node.findall(f"{{{XR}}}Link")
    if not links:
        return None
    result = []
    for link in links:
        name = (link.findtext(f"{{{XR}}}Name") or "").strip()
        data_path = (link.findtext(f"{{{XR}}}DataPath") or "").strip()
        change = (link.findtext(f"{{{XR}}}ValueChange") or "Clear").strip()
        if change == "Clear":
            result.append(f"{name}={data_path}")
        else:
            result.append({"name": name, "dataPath": data_path, "valueChange": change})
    return result


def parse_choice_parameters(parent, ns="md", tag="ChoiceParameters"):
    uri = MD if ns == "md" else XR
    node = parent.find(f"{{{uri}}}{tag}")
    if node is None:
        return None
    items = node.findall(f"{{{APP}}}item")
    if not items:
        return None
    result = []
    for item in items:
        name = item.get("name")
        value_node = item.find(f"{{{APP}}}value")
        if value_node is None or (value_node.get(XSI_NIL) or "") == "true":
            result.append({"name": name})
        else:
            result.append({"name": name, "value": _choice_param_value(value_node)})
    return result


def shorten_char_field(full, source):
    if full and source and full.startswith(source + "."):
        rest = full[len(source) + 1:]
        m = re.match(r'^StandardAttribute\.(Ref|Parent|Owner)$', rest)
        if m:
            return m.group(1)
        m = re.match(r'^Attribute\.(.+)$', rest)
        if m:
            return m.group(1)
        return rest
    return full


def characteristics_dsl(props):
    node = props.find(f"{{{MD}}}Characteristics")
    if node is None:
        return None
    items = node.findall(f"{{{XR}}}Characteristic")
    if not items:
        return None
    result = []
    for ch in items:
        types_node = ch.find(f"{{{XR}}}CharacteristicTypes")
        values_node = ch.find(f"{{{XR}}}CharacteristicValues")
        if types_node is None or values_node is None:
            continue
        t_from = types_node.get("from") or ""
        v_from = values_node.get("from") or ""

        def field(node_, name, source):
            value = (node_.findtext(f"{{{XR}}}{name}") or "") if node_ is not None else ""
            return shorten_char_field(value, source)

        def int_field(node_, name):
            raw = (node_.findtext(f"{{{XR}}}{name}") or "").strip() if node_ is not None else ""
            return int(raw) if raw else -1

        types = {"from": t_from, "key": field(types_node, "KeyField", t_from),
                 "filterField": field(types_node, "TypesFilterField", t_from)}
        filter_value = types_node.find(f"{{{XR}}}TypesFilterValue")
        if filter_value is not None and (filter_value.get(XSI_NIL) or "") != "true":
            types["filterValue"] = _ch_scalar(filter_value)
        data_path_field = (types_node.findtext(f"{{{XR}}}DataPathField") or "").strip()
        if data_path_field and data_path_field != "-1":
            types["dataPathField"] = (int(data_path_field) if re.match(r'^-?\d+$', data_path_field)
                                      else shorten_char_field(data_path_field, t_from))
        mvu = int_field(types_node, "MultipleValuesUseField")
        if mvu != -1:
            types["multipleValuesUseField"] = mvu
        values = {"from": v_from, "object": field(values_node, "ObjectField", v_from),
                  "type": field(values_node, "TypeField", v_from),
                  "value": field(values_node, "ValueField", v_from)}
        mvk = int_field(values_node, "MultipleValuesKeyField")
        if mvk != -1:
            values["multipleValuesKeyField"] = mvk
        mvo = int_field(values_node, "MultipleValuesOrderField")
        if mvo != -1:
            values["multipleValuesOrderField"] = mvo
        result.append({"types": types, "values": values})
    return result or None


def command_picture(cp, entry):
    picture = cp.find(f"{{{MD}}}Picture")
    if picture is None:
        return
    ref = picture.findtext(f"{{{XR}}}Ref")
    absolute = picture.findtext(f"{{{XR}}}Abs")
    if not ref and not absolute:
        return
    source = ref if ref else f"abs:{absolute}"
    transparent = picture.find(f"{{{XR}}}LoadTransparent")
    load_false = transparent is not None and (transparent.text or "").strip() == "false"
    pixel = picture.find(f"{{{XR}}}TransparentPixel")
    if pixel is not None:
        obj = {"src": source}
        if load_false:
            obj["loadTransparent"] = False
        obj["transparentPixel"] = {"x": int(pixel.get("x") or 0), "y": int(pixel.get("y") or 0)}
        entry["picture"] = obj
    else:
        entry["picture"] = source
        if load_false:
            entry["loadTransparent"] = False


def commands_dsl(obj_node):
    co = child_objects(obj_node)
    if co is None:
        return None
    result = {}
    for cmd in co.findall(f"{{{MD}}}Command"):
        cp = cmd.find(f"{{{MD}}}Properties")
        if cp is None:
            continue
        name = (_p(cp, "Name") or "").strip()
        entry = {}
        syn = ml_value(cp.find(f"{{{MD}}}Synonym"))
        if isinstance(syn, str):
            if syn != split_camel(name):
                entry["synonym"] = syn
        elif syn is not None:
            entry["synonym"] = syn
        comment = _p(cp, "Comment")
        if comment:
            entry["comment"] = comment
        group = _p(cp, "Group")
        if group:
            entry["group"] = group
        param_type = type_shorthand(cp.find(f"{{{MD}}}CommandParameterType"))
        if param_type:
            entry["commandParameterType"] = param_type
        use_mode = _p(cp, "ParameterUseMode")
        if use_mode and use_mode != "Single":
            entry["parameterUseMode"] = use_mode
        if (_p(cp, "ModifiesData") or "") == "true":
            entry["modifiesData"] = True
        representation = _p(cp, "Representation")
        if representation and representation != "Auto":
            entry["representation"] = representation
        tooltip = ml_value(cp.find(f"{{{MD}}}ToolTip"))
        if tooltip is not None:
            entry["tooltip"] = tooltip
        command_picture(cp, entry)
        shortcut = _p(cp, "Shortcut")
        if shortcut:
            entry["shortcut"] = shortcut
        behavior = _p(cp, "OnMainServerUnavalableBehavior")
        if behavior and behavior != "Auto":
            entry["onMainServerUnavalableBehavior"] = behavior
        result[name] = entry
    return result or None


def xdto_value(node):
    """`dNpM:Local` with a declared foreign namespace -> Clark notation {uri}Local;
    platform prefixes (v8/xr/xs/xsi) stay verbatim."""
    if node is None:
        return None
    text = (node.text or "")
    m = re.match(r'^([\w.-]+):(.+)$', text)
    if m:
        prefix, local = m.group(1), m.group(2)
        if prefix not in ("xs", "xsi", "v8", "xr"):
            uri = node.nsmap.get(prefix)
            if uri:
                return f"{{{uri}}}{local}"
    return text


def operations_dsl(obj_node):
    co = child_objects(obj_node)
    if co is None:
        return None
    result = {}
    for op in co.findall(f"{{{MD}}}Operation"):
        op_props = op.find(f"{{{MD}}}Properties")
        if op_props is None:
            continue
        name = (_p(op_props, "Name") or "").strip()
        entry = {}
        syn = ml_value(op_props.find(f"{{{MD}}}Synonym"))
        if isinstance(syn, str):
            if syn != split_camel(name):
                entry["synonym"] = syn
        elif syn is not None:
            entry["synonym"] = syn
        comment = _p(op_props, "Comment")
        if comment:
            entry["comment"] = comment
        return_type = xdto_value(op_props.find(f"{{{MD}}}XDTOReturningValueType"))
        if return_type and return_type != "xs:string":
            entry["returnType"] = return_type
        if (_p(op_props, "Nillable") or "") == "true":
            entry["nillable"] = True
        if (_p(op_props, "Transactioned") or "") == "true":
            entry["transactioned"] = True
        procedure = _p(op_props, "ProcedureName")
        if procedure and procedure != name:
            entry["handler"] = procedure
        params = {}
        op_child = op.find(f"{{{MD}}}ChildObjects")
        parameter_nodes = op_child.findall(f"{{{MD}}}Parameter") if op_child is not None else []
        for par in parameter_nodes:
            pp = par.find(f"{{{MD}}}Properties")
            if pp is None:
                continue
            pname = (_p(pp, "Name") or "").strip()
            pinfo = {}
            psyn = ml_value(pp.find(f"{{{MD}}}Synonym"))
            if isinstance(psyn, str):
                if psyn != split_camel(pname):
                    pinfo["synonym"] = psyn
            elif psyn is not None:
                pinfo["synonym"] = psyn
            pcomment = _p(pp, "Comment")
            if pcomment:
                pinfo["comment"] = pcomment
            ptype = xdto_value(pp.find(f"{{{MD}}}XDTOValueType"))
            if ptype and ptype != "xs:string":
                pinfo["type"] = ptype
            if (_p(pp, "Nillable") or "true") == "false":
                pinfo["nillable"] = False
            direction = _p(pp, "TransferDirection")
            if direction and direction != "In":
                pinfo["direction"] = direction
            params[pname] = pinfo
        if params:
            entry["parameters"] = params
        result[name] = entry
    return result or None


def _local(node, name):
    """First child with a given local name, namespace-agnostic (Ext files use their own
    namespaces: PredefinedData, ExchangePlanContent, ...)."""
    if node is None:
        return None
    for child in node:
        if isinstance(child.tag, str) and etree.QName(child.tag).localname == name:
            return child
    return None


def _local_all(node, name):
    if node is None:
        return []
    return [child for child in node
            if isinstance(child.tag, str) and etree.QName(child.tag).localname == name]


def _predef_flat(item, code_type=None):
    name = (_local(item, "Name").text or "").strip()
    code = (_local(item, "Code").text or "").strip() if _local(item, "Code") is not None else ""
    desc_node = _local(item, "Description")
    desc = (desc_node.text or "") if desc_node is not None else ""
    folder_node = _local(item, "IsFolder")
    is_folder = folder_node is not None and (folder_node.text or "").strip() == "true"
    child_container = _local(item, "ChildItems")
    kids = _local_all(child_container, "Item") if child_container is not None else []
    type_node = _local(item, "Type")
    type_str = type_shorthand(type_node) if type_node is not None else None
    auto = split_camel(name)
    ambiguous = bool(re.search(r'[):]', code)) or bool(re.search(r'[\s:\[\]()]', name))
    if not is_folder and not kids and (type_str is None or type_str != "") and not ambiguous:
        text = f"({code}) {name}" if code else name
        if desc == "":
            text = f"{text} []"
        elif desc != auto:
            text = f"{text} [{desc}]"
        if type_str:
            text = f"{text}: {type_str}"
        return text
    entry = {"name": name}
    if code:
        entry["code"] = code
    if desc == "":
        entry["description"] = ""
    elif desc != auto:
        entry["description"] = desc
    if type_str is not None:
        entry["type"] = type_str
    if is_folder:
        entry["isFolder"] = True
    if kids:
        entry["childItems"] = [_predef_flat(kid) for kid in kids]
    return entry


def _predef_account(item, ext_prefix):
    name = (_local(item, "Name").text or "").strip()
    code_node = _local(item, "Code")
    code = (code_node.text or "").strip() if code_node is not None else ""
    desc_node = _local(item, "Description")
    desc = (desc_node.text or "") if desc_node is not None else ""
    account_node = _local(item, "AccountType")
    account_type = (account_node.text or "").strip() if account_node is not None else "ActivePassive"
    off_node = _local(item, "OffBalance")
    off = off_node is not None and (off_node.text or "").strip() == "true"
    order_node = _local(item, "Order")
    order = (order_node.text or "").strip() if order_node is not None else ""
    flags = []
    for flag in _local_all(_local(item, "AccountingFlags") or etree.Element("x"), "Flag"):
        if (flag.text or "").strip() == "true":
            flags.append((flag.get("ref") or "").split(".")[-1])
    subconto = []
    for ext in _local_all(_local(item, "ExtDimensionTypes") or etree.Element("x"), "ExtDimensionType"):
        sc_type = ext.get("name") or ""
        if ext_prefix and sc_type.startswith(ext_prefix):
            sc_type = sc_type[len(ext_prefix):]
        sc_flags = []
        turnover = _local(ext, "Turnover")
        if turnover is not None and (turnover.text or "").strip() == "true":
            sc_flags.append("Turnover")
        for flag in _local_all(_local(ext, "AccountingFlags") or etree.Element("x"), "Flag"):
            if (flag.text or "").strip() == "true":
                sc_flags.append((flag.get("ref") or "").split(".")[-1])
        subconto.append(f"{sc_type} | {', '.join(sc_flags)}" if sc_flags else sc_type)
    kids_container = _local(item, "ChildItems")
    kids = _local_all(kids_container, "Item") if kids_container is not None else []
    entry = {"name": name}
    if code:
        entry["code"] = code
    if desc != split_camel(name):
        entry["description"] = desc
    entry["accountType"] = account_type
    if off:
        entry["offBalance"] = True
    entry["order"] = order
    if flags:
        entry["flags"] = flags
    if subconto:
        entry["subconto"] = subconto
    if kids:
        entry["childItems"] = [_predef_account(kid, ext_prefix) for kid in kids]
    return entry


def _predef_calc_type(item):
    name = (_local(item, "Name").text or "").strip()
    code_node = _local(item, "Code")
    code = (code_node.text or "").strip() if code_node is not None else ""
    desc_node = _local(item, "Description")
    desc = (desc_node.text or "") if desc_node is not None else ""
    base_node = _local(item, "ActionPeriodIsBase")
    base = base_node is not None and (base_node.text or "").strip() == "true"
    auto = split_camel(name)
    if not base:
        text = f"({code}) {name}" if code else name
        if desc == "":
            text = f"{text} []"
        elif desc != auto:
            text = f"{text} [{desc}]"
        return text
    entry = {"name": name}
    if code:
        entry["code"] = code
    if desc != auto:
        entry["description"] = desc
    entry["actionPeriodIsBase"] = True
    return entry


import stat as _stat


def validate_segment(name, what):
    """A DSL/XML name used as a single file-name segment. Reused by every auxiliary
    read (EDS tables, the source folder, the object folder) so no caller can join
    `..`, an absolute path or a backslash path into a filesystem path."""
    text = "" if name is None else str(name)
    bad = (text == "" or text in (".", "..")
           or "/" in text or "\\" in text
           or re.match(r"^[A-Za-z]:", text) is not None
           or re.search(r"[\x00-\x1f]", text) is not None)
    if bad:
        err(f"недопустимое имя {what}: {text!r}")
        sys.exit(2)
    return text


def dump_root_for(source_path):
    """The canonical configuration root of the dump (nearest ancestor with
    Configuration.xml), else the object's own directory."""
    start = os.path.dirname(os.path.realpath(source_path))
    probe = start
    while probe:
        if os.path.isfile(os.path.join(probe, "Configuration.xml")):
            return os.path.realpath(probe)
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    return start


def _read_aux(path, what, dump_root):
    """Read an auxiliary XML file (`Ext/Predefined.xml`, `Ext/Content.xml`).

    Local hardening (the .ps1 canon only checks that the file exists):
    - absence is decided by lstat and ONLY FileNotFoundError means absent;
    - a symlink (including a broken one) and any non-regular file are refused;
    - a stat/lstat OSError fails closed instead of reporting "absent";
    - the resolved target must stay under the canonical dump root, so an ancestor
      symlink that leads outside is refused (a symlink inside the dump is allowed).
    """
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        err(f"{what} не проверен: {path}: {exc}")
        sys.exit(2)
    if _stat.S_ISLNK(info.st_mode):
        err(f"{what} — symlink, чтение отклонено: {path}")
        sys.exit(2)
    if not _stat.S_ISREG(info.st_mode):
        err(f"{what} — не обычный файл, чтение отклонено: {path}")
        sys.exit(2)
    real = os.path.realpath(path)
    try:
        inside = os.path.commonpath([dump_root, real]) == dump_root
    except ValueError:
        inside = False
    if not inside:
        err(f"{what} вне корня выгрузки, чтение отклонено: {path}")
        sys.exit(2)
    try:
        return etree.parse(str(path)).getroot()
    except (etree.XMLSyntaxError, OSError) as exc:
        err(f"{what} не разобран: {path}: {exc}")
        sys.exit(2)


def predefined_dsl(source_path, obj_name, obj_type, ext_prefix):
    """Ext/Predefined.xml of the object: flat items, folders, accounts and calculation
    types. An unreadable auxiliary file is a refusal, never a silent empty list."""
    validate_segment(obj_name, "объекта для каталога предопределённых")
    obj_dir = os.path.dirname(os.path.realpath(source_path))
    path = os.path.join(obj_dir, obj_name, "Ext", "Predefined.xml")
    root = _read_aux(path, "файл предопределённых", dump_root_for(source_path))
    if root is None:
        return None
    items = _local_all(root, "Item")
    if obj_type == "ChartOfAccounts":
        parsed = [_predef_account(item, ext_prefix) for item in items]
    elif obj_type == "ChartOfCalculationTypes":
        parsed = [_predef_calc_type(item) for item in items]
    else:
        parsed = [_predef_flat(item) for item in items]
    return parsed or None


def exchange_plan_content_dsl(source_path, obj_name):
    """Ext/Content.xml: the exchange-plan composition. AutoRecord=Allow is the only
    non-default and is written as the `: autoRecord` suffix."""
    validate_segment(obj_name, "объекта для каталога состава плана обмена")
    obj_dir = os.path.dirname(os.path.realpath(source_path))
    path = os.path.join(obj_dir, obj_name, "Ext", "Content.xml")
    root = _read_aux(path, "файл состава плана обмена", dump_root_for(source_path))
    if root is None:
        return None
    result = []
    for item in _local_all(root, "Item"):
        metadata = _local(item, "Metadata")
        if metadata is None or not (metadata.text or "").strip():
            continue
        ref = metadata.text.strip()
        auto = _local(item, "AutoRecord")
        allow = auto is not None and (auto.text or "").strip() == "Allow"
        result.append(f"{ref}: autoRecord" if allow else ref)
    return result or None


def journal_columns_dsl(obj_node):
    co = child_objects(obj_node)
    if co is None:
        return None
    result = []
    for column in co.findall(f"{{{MD}}}Column"):
        cp = column.find(f"{{{MD}}}Properties")
        if cp is None:
            continue
        name = (_p(cp, "Name") or "").strip()
        entry = {"name": name}
        syn = ml_value(cp.find(f"{{{MD}}}Synonym"))
        if isinstance(syn, str):
            if syn != split_camel(name):
                entry["synonym"] = syn
        elif syn is not None:
            entry["synonym"] = syn
        comment = _p(cp, "Comment")
        if comment:
            entry["comment"] = comment
        indexing = _p(cp, "Indexing")
        if indexing and indexing != "DontIndex":
            entry["indexing"] = indexing
        refs_node = cp.find(f"{{{MD}}}References")
        refs = []
        if refs_node is not None:
            for item in refs_node.findall(f"{{{XR}}}Item"):
                refs.append((item.text or "").strip())
        entry["references"] = refs
        result.append(entry)
    return result or None


def sequence_dimensions_dsl(obj_node):
    """Sequence dimensions carry DocumentMap / RegisterRecordsMap (not part of the
    generic attribute shape)."""
    co = child_objects(obj_node)
    if co is None:
        return None
    result = []
    for dim in co.findall(f"{{{MD}}}Dimension"):
        dp = dim.find(f"{{{MD}}}Properties")
        if dp is None:
            continue
        name = (_p(dp, "Name") or "").strip()
        entry = {"name": name}
        syn = ml_value(dp.find(f"{{{MD}}}Synonym"))
        if isinstance(syn, str):
            if syn != split_camel(name):
                entry["synonym"] = syn
        elif syn is not None:
            entry["synonym"] = syn
        comment = _p(dp, "Comment")
        if comment:
            entry["comment"] = comment
        type_str = type_shorthand(dp.find(f"{{{MD}}}Type"))
        if type_str:
            entry["type"] = type_str
        for tag, key in (("DocumentMap", "documentMap"), ("RegisterRecordsMap", "registerRecordsMap")):
            node = dp.find(f"{{{MD}}}{tag}")
            if node is None:
                continue
            items = [(it.text or "").strip() for it in node.findall(f"{{{XR}}}Item")]
            if items:
                entry[key] = items
        result.append(entry)
    return result or None


STD_PROFILE = {
    "Catalog": {"Owner": {"fillChecking": "ShowError", "fillFromFillingValue": True},
                "Parent": {"fillFromFillingValue": True},
                "Description": {"fillChecking": "ShowError"}},
    "ExchangePlan": {"Description": {"fillChecking": "ShowError"},
                     "Code": {"fillChecking": "ShowError"}},
    "ChartOfCharacteristicTypes": {"Description": {"fillChecking": "ShowError"},
                                   "Parent": {"fillFromFillingValue": True}},
    "ChartOfAccounts": {"Description": {"fillChecking": "ShowError"},
                        "Code": {"fillChecking": "ShowError"},
                        "Parent": {"fillFromFillingValue": True}},
    "ChartOfCalculationTypes": {"Description": {"fillChecking": "ShowError"}},
    "Document": {"Date": {"fillChecking": "ShowError"}},
}

STD_FIXED = {
    "Catalog": ("PredefinedDataName", "Predefined", "Ref", "DeletionMark", "IsFolder", "Owner",
                "Parent", "Description", "Code"),
    "ExchangePlan": ("Ref", "DeletionMark", "Code", "Description", "ThisNode", "SentNo", "ReceivedNo"),
    "ChartOfCharacteristicTypes": ("PredefinedDataName", "Predefined", "Ref", "DeletionMark",
                                   "Description", "Code", "Parent", "ValueType"),
    "ChartOfAccounts": ("PredefinedDataName", "Order", "OffBalance", "Type", "Description",
                        "Code", "Parent", "Predefined", "DeletionMark", "Ref"),
    "ChartOfCalculationTypes": ("PredefinedDataName", "Predefined", "Ref", "DeletionMark",
                                "ActionPeriodIsBasic", "Description", "Code"),
    "Document": ("Ref", "DeletionMark", "Date", "Number", "Posted"),
    "Enum": ("Order", "Ref"),
    "DocumentJournal": ("Type", "Ref", "Date", "Posted", "DeletionMark", "Number"),
}

STD_CONDITIONAL = ("Catalog", "ExchangePlan", "ChartOfCharacteristicTypes", "ChartOfAccounts",
                   "ChartOfCalculationTypes", "Document")
STD_OPTOUT_TYPES = ("InformationRegister", "AccumulationRegister", "AccountingRegister",
                    "CalculationRegister", "BusinessProcess", "Task", "Enum", "DocumentJournal")


def standard_attributes_dsl(props, obj_type):
    """Only deviations from the materialized-block profile are captured: the compiler
    reconstructs the profile itself. A conditional type with no deviations emits an
    empty map (the block trigger); a register-like type WITHOUT the block emits the
    documented opt-out marker `standardAttributes: ""`."""
    node = props.find(f"{{{MD}}}StandardAttributes")
    if node is None:
        if obj_type in STD_OPTOUT_TYPES:
            return "", True
        return None, False
    profile = STD_PROFILE.get(obj_type, {})
    fixed = STD_FIXED.get(obj_type, ())
    result = {}
    for sa in node.findall(f"{{{XR}}}StandardAttribute"):
        name = sa.get("name")
        prof = profile.get(name, {})
        overrides = {}
        fill_checking = (sa.findtext(f"{{{XR}}}FillChecking") or "DontCheck").strip()
        prof_fill = prof.get("fillChecking", "DontCheck")
        if fill_checking != prof_fill:
            overrides["fillChecking"] = fill_checking
        fill_from = (sa.findtext(f"{{{XR}}}FillFromFillingValue") or "").strip() == "true"
        if fill_from != bool(prof.get("fillFromFillingValue")):
            overrides["fillFromFillingValue"] = fill_from
        syn = ml_value(sa.find(f"{{{XR}}}Synonym"))
        if syn is not None:
            overrides["synonym"] = syn
        tooltip = ml_value(sa.find(f"{{{XR}}}ToolTip"))
        if tooltip is not None:
            overrides["tooltip"] = tooltip
        fts = (sa.findtext(f"{{{XR}}}FullTextSearch") or "").strip()
        if fts and fts != "Use":
            overrides["fullTextSearch"] = fts
        history = (sa.findtext(f"{{{XR}}}DataHistory") or "").strip()
        if history and history != "Use":
            overrides["dataHistory"] = history
        fill_value = sa.find(f"{{{XR}}}FillValue")
        if fill_value is not None and (fill_value.get(XSI_NIL) or "") != "true":
            xtype = fill_value.get(XSI_TYPE) or ""
            text = fill_value.text or ""
            if "DesignTimeRef" in xtype and text == "":
                overrides["fillValue"] = {"emptyRef": True}
            elif "TypeDescription" in xtype and text == "":
                overrides["fillValue"] = {"typeDescription": True}
            else:
                overrides["fillValue"] = _ch_scalar(fill_value)
        comment = (sa.findtext(f"{{{XR}}}Comment") or "")
        if comment:
            overrides["comment"] = comment
        mask = (sa.findtext(f"{{{XR}}}Mask") or "")
        if mask:
            overrides["mask"] = mask
        for tag, key in (("Format", "format"), ("EditFormat", "editFormat")):
            value = ml_value(sa.find(f"{{{XR}}}{tag}"))
            if value is not None:
                overrides[key] = value
        choice_form = (sa.findtext(f"{{{XR}}}ChoiceForm") or "")
        if choice_form:
            overrides["choiceForm"] = choice_form
        cpl = parse_choice_parameter_links(sa, ns="xr")
        if cpl is not None:
            overrides["choiceParameterLinks"] = cpl
        cp = parse_choice_parameters(sa, ns="xr")
        if cp is not None:
            overrides["choiceParameters"] = cp
        link = sa.find(f"{{{XR}}}LinkByType")
        if link is not None:
            data_path = (link.findtext(f"{{{XR}}}DataPath") or "").strip()
            if data_path:
                item_text = (link.findtext(f"{{{XR}}}LinkItem") or "").strip()
                item = int(item_text) if item_text.isdigit() else 0
                overrides["linkByType"] = {"dataPath": data_path, "linkItem": item}
        reduction = (sa.findtext(f"{{{XR}}}TypeReductionMode") or "").strip()
        if reduction:
            default = "Deny" if name == "Owner" else "TransformValues"
            if reduction != default:
                overrides["TypeReductionMode"] = reduction
        if overrides or name not in fixed:
            result[name] = overrides
    if result or obj_type in STD_CONDITIONAL:
        return result, True
    return None, False


def url_templates_dsl(obj_node):
    co = child_objects(obj_node)
    if co is None:
        return None
    result = {}
    for tmpl in co.findall(f"{{{MD}}}URLTemplate"):
        tp = tmpl.find(f"{{{MD}}}Properties")
        if tp is None:
            continue
        name = (_p(tp, "Name") or "").strip()
        entry = {}
        template = _p(tp, "Template")
        if template:
            entry["template"] = template
        syn = ml_value(tp.find(f"{{{MD}}}Synonym"))
        if syn is not None and not (isinstance(syn, str) and syn == split_camel(name)):
            entry["synonym"] = syn
        comment = _p(tp, "Comment")
        if comment:
            entry["comment"] = comment
        methods = {}
        child = tmpl.find(f"{{{MD}}}ChildObjects")
        for method in child.findall(f"{{{MD}}}Method") if child is not None else []:
            mp = method.find(f"{{{MD}}}Properties")
            if mp is None:
                continue
            m_name = (_p(mp, "Name") or "").strip()
            http = _p(mp, "HTTPMethod") or "GET"
            handler = _p(mp, "Handler") or ""
            m_syn = ml_value(mp.find(f"{{{MD}}}Synonym"))
            m_comment = _p(mp, "Comment") or ""
            syn_default = m_syn is None or (isinstance(m_syn, str) and m_syn == split_camel(m_name))
            if handler == f"{name}{m_name}" and syn_default and not m_comment:
                methods[m_name] = http
            else:
                info = {"httpMethod": http}
                if handler:
                    info["handler"] = handler
                if not syn_default:
                    info["synonym"] = m_syn
                if m_comment:
                    info["comment"] = m_comment
                methods[m_name] = info
        if methods:
            entry["methods"] = methods
        result[name] = entry
    return result or None


def compile_object(root, source_path=None):
    obj = None
    for child in root:
        if isinstance(child.tag, str):
            obj = child
            break
    if obj is None:
        err("пустой MetaDataObject")
        sys.exit(3)
    obj_type = etree.QName(obj.tag).localname
    props = obj.find(f"{{{MD}}}Properties")
    if props is None:
        err(f"у {obj_type} нет Properties")
        sys.exit(3)
    name = (props.findtext(f"{{{MD}}}Name") or "").strip()
    dsl = {"type": obj_type, "name": name}
    syn_node = props.find(f"{{{MD}}}Synonym")
    syn = ml_value(syn_node)
    if isinstance(syn, str):
        if syn != split_camel(name):
            dsl["synonym"] = syn
    elif syn is not None:
        dsl["synonym"] = syn
    elif syn_node is not None:
        dsl["synonym"] = ""
    comment = props.findtext(f"{{{MD}}}Comment")
    if comment:
        dsl["comment"] = comment
    CURRENT_TYPE[0] = obj_type
    shared_props(props, dsl, obj_type)
    if obj_type == "ExternalDataSource":
        external_data_source_props(props, dsl, source_path, name)
    else:
        PROP_HANDLERS[obj_type](props, dsl)
    _common_epilogue(props, dsl)
    if obj_type == "Enum":
        values = enum_values_dsl(obj)
        if values:
            dsl["values"] = values
    if obj_type == "ChartOfAccounts":
        flags = _children_by_tag(obj, "AccountingFlag")
        if flags:
            dsl["accountingFlags"] = flags
        ext_flags = _children_by_tag(obj, "ExtDimensionAccountingFlag")
        if ext_flags:
            dsl["extDimensionAccountingFlags"] = ext_flags
    if obj_type == "Task":
        addressing = _children_by_tag(obj, "AddressingAttribute")
        if addressing:
            dsl["addressingAttributes"] = addressing
    if obj_type.endswith("Register"):
        dims = dimensions_dsl(obj)
        if dims:
            dsl["dimensions"] = dims
        resources = resources_dsl(obj)
        if resources:
            dsl["resources"] = resources
    characteristics = characteristics_dsl(props)
    if characteristics:
        dsl["characteristics"] = characteristics
    commands = commands_dsl(obj)
    if commands:
        dsl["commands"] = commands
    if obj_type == "DocumentJournal":
        columns = journal_columns_dsl(obj)
        if columns:
            dsl["columns"] = columns
    if obj_type == "Sequence":
        sequence_dims = sequence_dimensions_dsl(obj)
        if sequence_dims:
            dsl["dimensions"] = sequence_dims
    if source_path:
        predefined = predefined_dsl(source_path, name, obj_type, dsl.get("extDimensionTypes"))
        if predefined:
            dsl["predefined"] = predefined
        if obj_type == "ExchangePlan":
            content = exchange_plan_content_dsl(source_path, name)
            if content:
                dsl["content"] = content
    std_attrs, std_present = standard_attributes_dsl(props, obj_type)
    if std_present:
        dsl["standardAttributes"] = std_attrs
    if obj_type == "HTTPService":
        templates = url_templates_dsl(obj)
        if templates:
            dsl["urlTemplates"] = templates
    if obj_type == "WebService":
        operations = operations_dsl(obj)
        if operations:
            dsl["operations"] = operations
    attrs = attributes_dsl(obj)
    if attrs:
        dsl["attributes"] = attrs
    tss = tabular_sections_dsl(obj)
    if tss:
        dsl["tabularSections"] = tss
    return dsl


def guard_output(out_path, source_path):
    """Read-only source guard for -OutputPath.

    Local hardening (the .ps1 canon has no such guard): refuse a path that is the
    inspected object, lies inside the dump tree, goes through a direct symlink, or is
    an existing file with more than one link. Any hardlink is refused, not only one to
    the inspected object: a link to Configuration.xml or to any sibling dump file would
    make an in-place rewrite change the source tree through the other name.
    A symlink ANCESTOR is allowed — writing into an external directory is intended.
    """
    real = os.path.realpath(out_path)
    src_real = os.path.realpath(source_path)
    if real == src_real:
        err(f"refusing -OutputPath over the inspected object: {out_path}")
        sys.exit(2)
    dump_root = None
    probe = os.path.dirname(src_real)
    while probe:
        if os.path.isfile(os.path.join(probe, "Configuration.xml")):
            dump_root = probe
            break
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    if dump_root is None:
        dump_root = os.path.dirname(src_real)
    try:
        inside = os.path.commonpath([dump_root, real]) == dump_root
    except ValueError:
        inside = False
    if inside:
        err(f"refusing -OutputPath inside the source tree: {out_path}")
        sys.exit(2)
    if os.path.lexists(out_path):
        if os.path.islink(out_path):
            err(f"refusing -OutputPath through a symlink: {out_path}")
            sys.exit(2)
        st = os.stat(out_path)
        if st.st_nlink > 1:
            err(f"refusing -OutputPath over a hardlinked file ({st.st_nlink} links): {out_path} "
                "— rewriting it would change another name of the same inode")
            sys.exit(2)
    return out_path


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("-ObjectPath", "-Path", required=True)
    parser.add_argument("-OutputPath", default="")
    args = parser.parse_args()
    path = args.ObjectPath
    if not os.path.isfile(path):
        err(f"файл не найден: {path}")
        sys.exit(2)
    try:
        root = etree.parse(path).getroot()
    except etree.XMLSyntaxError as exc:
        err(f"XML не разобран: {exc}")
        sys.exit(3)
    if etree.QName(root.tag).localname != "MetaDataObject":
        err(f"ожидался root <MetaDataObject>, получен <{etree.QName(root.tag).localname}>")
        sys.exit(3)
    obj = next((c for c in root if isinstance(c.tag, str)), None)
    if obj is None:
        err("пустой MetaDataObject")
        sys.exit(3)
    obj_type = etree.QName(obj.tag).localname
    if obj_type not in SUPPORTED:
        err(f"тип '{obj_type}' пока не поддержан в этом срезе "
            f"({', '.join(SUPPORTED)})")
        sys.exit(3)
    dsl = compile_object(root, path)
    text = to_json(dsl)
    if args.OutputPath:
        out_path = args.OutputPath
        if not os.path.isabs(out_path):
            out_path = os.path.join(os.getcwd(), out_path)
        out_path = guard_output(out_path, path)
        with open(out_path, "w", encoding="utf-8") as handle:
            handle.write(text + "\n")
        print(f"Output written to {out_path}")
    else:
        print(text)


if __name__ == "__main__":
    main()
