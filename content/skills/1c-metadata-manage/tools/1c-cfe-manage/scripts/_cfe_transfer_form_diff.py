#!/usr/bin/env python3
# cfe-transfer — canonical form-diff helpers (Python port).
#
# A focused, branch-for-branch port of these functions of cfe-transfer.ps1 v1.61
# (the canonical source: 10 978 lines / 344 functions):
#
#   Get-FormDiff                  2349-2483   get_form_diff
#   Get-FormAdditionDifferences   2548-2590   get_form_addition_differences
#   Test-FormLocalizedText        2520-2532   test_form_localized_text
#   Get-PropTransfer              2534-2546   get_prop_transfer
#   Get-FormNameMap               6749-6766   get_form_name_map
#   Get-FormReferenceScope        6806-6815   get_form_reference_scope
#   Get-FormPropertyKey           6870-6892   get_form_property_key
#   Get-FormValidateErrors        7231-7256   get_form_validate_errors
#
# plus every helper they require: Read-FormDoc, Test-FormElement,
# Add-FormElements, Get-FormElementIndex, Get-LcsSet, Get-MovedSet,
# Get-PropMap, Get-NodeCanon/Add-NodeCanon, Test-SameProp, Get-CmpKey,
# Get-PropDisplay, Get-EventList, Get-EventKeySet, Get-SectionMap,
# Format-Type, Get-FormNameSet, Find-ScopedFormNames, Get-FormAttributeTargets,
# Get-TargetName/Remove-ExtPrefix/Find-NameIn/Find-NamesIn/Get-NameKey/Get-Short,
# Get-ConfigRefMap/Get-RefCmpKey, Resolve-FormReferenceName,
# Resolve-FormElementReference, Convert-FormPath, Get-FormReferenceKind,
# Convert-ScopedFormLeaf, Get-PropChangeText/Get-MoveText/Get-AppearanceText/
# Get-EventText.
#
# Contract:
#   * pure helpers: no source writes, no 1C platform, no PowerShell host, no
#     infobase, no network — only the explicitly passed paths are read;
#   * caller XML is never mutated (Get-FormPropertyKey clones, as the PS canon);
#   * names are matched case-insensitively where the PS index/hashtable is
#     case-insensitive; canonical text keeps its literals untouched;
#   * only the canonical service IDs are ignored in canonical text (`id` and
#     xmlns declarations); `name`, nested ids of other kinds and every other
#     attribute stay significant;
#   * get_form_diff is additive only: it returns the PS fields plus `Conflicts`
#     (duplicate form element names / ids), which canonical PS never reports
#     from this function — the caller decides the CONFLICT status;
#   * `DevPrefixes` is the Python equivalent of the `$script:settings.DevPrefix`
#     global (Get-NameKey / Get-TargetName); it is threaded explicitly.
#
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
"""Canonical form-diff helpers of cfe-transfer.ps1 (see the header above)."""

from __future__ import annotations

import copy
import os
import re
import subprocess
import sys
from collections import OrderedDict

from lxml import etree

from _cfe_transfer_bsl import module_layout

D_NS = "http://v8.1c.ru/8.3/xcf/logform"
V8_NS = "http://v8.1c.ru/8.1/data/core"
V8UI_NS = "http://v8.1c.ru/8.1/data/ui"
XR_NS = "http://v8.1c.ru/8.3/xcf/readable"
XS_NS = "http://www.w3.org/2001/XMLSchema"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
CFG_NS = "http://v8.1c.ru/8.1/data/enterprise/current-config"
DCSSET_NS = "http://v8.1c.ru/8.1/data-composition-system/settings"
DCSCOR_NS = "http://v8.1c.ru/8.1/data-composition-system/core"

NS = {
    "d": D_NS,
    "v8": V8_NS,
    "v8ui": V8UI_NS,
    "xr": XR_NS,
    "xs": XS_NS,
    "xsi": XSI_NS,
    "cfg": CFG_NS,
    "dcsset": DCSSET_NS,
    "dcscor": DCSCOR_NS,
}

# $script:formStructural and $skipElements of cfe-transfer.ps1 (case-insensitive
# hashtable keys there, compared case-insensitively here).
FORM_STRUCTURAL = frozenset((
    "ChildItems", "Attributes", "Commands", "Parameters", "Events",
    "CommandInterface", "BaseForm",
))
FORM_STRUCTURAL_CI = frozenset(name.lower() for name in FORM_STRUCTURAL)
SKIP_ELEMENTS = frozenset((
    "ExtendedTooltip", "ContextMenu", "AutoCommandBar", "SearchStringAddition",
    "ViewStatusAddition", "SearchControlAddition",
))
SKIP_ELEMENTS_CI = frozenset(name.lower() for name in SKIP_ELEMENTS)

# $script:formPathTags
FORM_PATH_TAGS = re.compile(
    r"(?:DataPath|TitleDataPath|FooterDataPath|HeaderDataPath|MultipleValue\w*DataPath)$",
    re.IGNORECASE)

# The form compiler's element-flag defaults (Get-FormAdditionDifferences).
FORM_DEFAULTS = OrderedDict((("Visible", "true"), ("Enabled", "true"),
                             ("ReadOnly", "false")))

# Convert-FormPath of the PS canon.
FORM_PATH = re.compile(
    r"^\s*~?(?P<head>\w+)(?:\[\d+\])?(?:\.(?P<member>\w+))?"
    r"(?:\[\d+\])?(?:\.\w+(?:\[\d+\])?)*\s*$", re.UNICODE)

# Get-RefCmpKey's split; the surrounding capture keeps the reference tokens.
FORM_REF_SPLIT = re.compile(
    r"((?<=>)(?:0:[0-9a-fA-F-]{36}|(?:style:|CommonPicture\.)\w+)(?=<))")

# Set by get_form_validate_errors when the sibling validator is not installed:
# the Python equivalent of $script:formValidateMissing.
FORM_VALIDATE_MISSING = False


# --------------------------------------------------------------------------
# Small XML helpers (XmlDocument semantics)
# --------------------------------------------------------------------------


def local_name(node_or_tag):
    if isinstance(node_or_tag, str):
        return etree.QName(node_or_tag).localname
    tag = getattr(node_or_tag, "tag", None)
    return etree.QName(tag).localname if isinstance(tag, str) else None


def namespace(node_or_tag):
    if isinstance(node_or_tag, str):
        return etree.QName(node_or_tag).namespace or ""
    tag = getattr(node_or_tag, "tag", None)
    return (etree.QName(tag).namespace or "") if isinstance(tag, str) else ""


def find_child(node, name, child_ns=None):
    """Direct element child by local name ($node.SelectSingleNode("d:$name"))."""
    if node is None:
        return None
    for child in node:
        if not isinstance(child.tag, str) or local_name(child) != name:
            continue
        if child_ns is None or namespace(child.tag) == child_ns:
            return child
    return None


def find_children(node, section, item, child_ns=None, section_ns=None):
    """$node.SelectNodes("d:$section/d:$item") — direct children only."""
    if node is None:
        return []
    result = []
    for block in node:
        if not isinstance(block.tag, str) or local_name(block) != section:
            continue
        if section_ns is not None and namespace(block.tag) != section_ns:
            continue
        for child in block:
            if not isinstance(child.tag, str) or local_name(child) != item:
                continue
            if child_ns is not None and namespace(child.tag) != child_ns:
                continue
            result.append(child)
    return result


def inner_text(node):
    """XmlNode.InnerText: concatenated text, comments/PIs excluded."""
    if node is None:
        return ""
    parts = [node.text or ""]
    for child in node:
        if isinstance(child.tag, str):
            parts.append(inner_text(child))
        parts.append(child.tail or "")
    return "".join(parts)


def set_inner_text(node, value):
    """XmlNode.InnerText assignment: children removed, the text replaced."""
    for child in list(node):
        node.remove(child)
    node.text = value


def has_element_child(node):
    return node is not None and any(isinstance(child.tag, str) for child in node)


def outer_xml(node):
    return etree.tostring(node, encoding="unicode", with_tail=False)


def collapse(text):
    return re.sub(r"\s+", " ", text or "")


def get_short(text, limit=40):
    value = collapse(text).strip()
    return value if len(value) <= limit else value[:limit] + "\u2026"


def node_text(node):
    return inner_text(node).strip()


# --------------------------------------------------------------------------
# Case-insensitive ordered map (PowerShell @{} / [ordered]@{} keys)
# --------------------------------------------------------------------------


class CIDict(OrderedDict):
    """Ordered mapping whose string keys compare case-insensitively.

    The first spelling of a key is kept and later same-spelling writes update
    it; iteration stays in insertion order. This mirrors the case-insensitive
    hashtable/ordered-dictionary keys the PS canon indexes forms by.
    """

    @staticmethod
    def _fold(key):
        return key.lower() if isinstance(key, str) else key

    def _find(self, key):
        needle = self._fold(key)
        for candidate in super().keys():
            if self._fold(candidate) == needle:
                return candidate
        return _MISSING

    def __contains__(self, key):
        return self._find(key) is not _MISSING

    def __getitem__(self, key):
        actual = self._find(key)
        if actual is _MISSING:
            raise KeyError(key)
        return super().__getitem__(actual)

    def __setitem__(self, key, value):
        actual = self._find(key)
        super().__setitem__(key if actual is _MISSING else actual, value)

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default

    def pop(self, key, *default):
        actual = self._find(key)
        if actual is _MISSING:
            if default:
                return default[0]
            raise KeyError(key)
        return super().pop(actual)


_MISSING = object()


def ci_get(mapping, key, default=None):
    if mapping is None:
        return default
    try:
        return mapping[key]
    except (KeyError, TypeError):
        return default


# --------------------------------------------------------------------------
# Name helpers (Remove-ExtPrefix / Get-NameKey / Find-NameIn / Find-NamesIn)
# --------------------------------------------------------------------------


def _ieq(left, right):
    """PowerShell -ieq for two strings/None values."""
    if left is None or right is None:
        return left is None and right is None
    return str(left).lower() == str(right).lower()


def _ine(left, right):
    return not _ieq(left, right)


def remove_ext_prefix(text, prefix):
    if not prefix or not text:
        return text
    return re.sub(r"(?<!\w)" + re.escape(prefix) + r"(?=\w)", "", text,
                  flags=re.IGNORECASE)


def dev_prefix_regex(dev_prefixes=()):
    """$script:devRe: any configured development prefix as a whole token."""
    prefixes = [str(p) for p in (dev_prefixes or ()) if p]
    if not prefixes:
        return None
    alternatives = "|".join(re.escape(p)
                            for p in sorted(prefixes, key=len, reverse=True))
    return re.compile(r"(?<!\w)(?:" + alternatives + r")(?=\w)", re.IGNORECASE)


def get_name_key(name, prefix, dev_re=None):
    text = remove_ext_prefix(name, prefix)
    if dev_re is not None and text:
        text = dev_re.sub("", text)
    return text


def has_dev_prefix(name, dev_prefixes=()):
    return any(str(name).lower().startswith(str(p).lower())
               for p in (dev_prefixes or ()) if p)


def find_name_in(names, name, prefix, dev_prefixes=()):
    names = list(names or ())
    for candidate in names:
        if _ieq(candidate, name):
            return candidate
    dev_re = dev_prefix_regex(dev_prefixes)
    key = get_name_key(name, prefix, dev_re).lower()
    for candidate in names:
        if get_name_key(candidate, prefix, dev_re).lower() == key:
            return candidate
    return None


def find_names_in(names, name, prefix, dev_prefixes=()):
    names = list(names or ())
    result = [candidate for candidate in names if _ieq(candidate, name)]
    dev_re = dev_prefix_regex(dev_prefixes)
    key = get_name_key(name, prefix, dev_re).lower()
    result += [candidate for candidate in names if not _ieq(candidate, name)
               and get_name_key(candidate, prefix, dev_re).lower() == key]
    return result


def find_scoped_form_names(targets, name, prefix, owners, dev_prefixes=()):
    """Find-ScopedFormNames: same name, or a prefixed form not owned here."""
    owners = list(owners or ())
    return [candidate for candidate in find_names_in(targets, name, prefix,
                                                     dev_prefixes)
            if _ieq(candidate, name)
            or not any(_ieq(candidate, owner) for owner in owners)]


def get_target_name(name, prefix, taken, add_dev, dev_prefixes=()):
    """Get-TargetName: bare name, then the project's development prefix."""
    bare = remove_ext_prefix(name, prefix) if prefix else name
    prefixes = [str(p) for p in (dev_prefixes or ()) if p]
    with_dev = ("%s%s" % (prefixes[0], bare)
                if prefixes and not has_dev_prefix(bare, prefixes) else None)
    candidates = []
    if add_dev and with_dev:
        candidates.append(with_dev)
    else:
        candidates.append(bare)
        if with_dev:
            candidates.append(with_dev)
    for index, candidate in enumerate(candidates):
        if candidate.lower() in taken:
            continue
        note = ""
        if index > 0:
            note = "as %s: %s exists" % (candidate, candidates[0])
        elif candidate != name:
            note = "as %s" % candidate
        return {"Name": candidate, "Note": note, "Taken": False}
    verb = "exist" if len(candidates) > 1 else "exists"
    joined = ", ".join(candidates)
    if name.lower() in taken:
        return {"Name": name, "Taken": True,
                "Note": "%s %s" % (joined, verb)}
    return {"Name": name, "Taken": False,
            "Note": "kept prefix: %s %s" % (joined, verb)}


# --------------------------------------------------------------------------
# Form document and element index
# --------------------------------------------------------------------------


def read_form_doc(path=None, *, data=None):
    """Read-FormDoc: the form root, or None (unreadable / malformed).

    A safe parser is used: no DTD, no external entities, no network. Only the
    explicitly given path is opened. Captured ``data`` (bytes-like) wins over
    ``path`` and is parsed from memory, so a deleted or replaced source file does
    not change the result; a non-bytes value is a TypeError, never a silent None.
    """
    if data is not None:
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError("form data must be bytes-like, not %s"
                            % type(data).__name__)
        payload = bytes(data)
        parser = etree.XMLParser(resolve_entities=False, no_network=True,
                                 load_dtd=False, remove_blank_text=False)
        try:
            return etree.fromstring(payload, parser)
        except Exception:  # noqa: BLE001 - the canon turns any load failure into $null
            return None
    if not path or not os.path.isfile(path):
        return None
    try:
        parser = etree.XMLParser(resolve_entities=False, no_network=True,
                                 load_dtd=False, remove_blank_text=False)
        return etree.parse(path, parser).getroot()
    except Exception:  # noqa: BLE001 - the canon turns any load failure into $null
        return None


def test_form_element(node):
    return (node is not None and isinstance(node.tag, str)
            and node.get("name") is not None and node.get("id") is not None)


def add_form_elements(node, parent_name, ancestors, index):
    """Add-FormElements: named form elements in document order, first wins."""
    kids = []
    if node is not None:
        for child in node:
            if not isinstance(child.tag, str):
                continue
            if local_name(child) == "ChildItems":
                for item in child:
                    if isinstance(item.tag, str) and test_form_element(item):
                        kids.append(item)
            elif test_form_element(child):
                kids.append(child)
    names = [kid.get("name") for kid in kids]
    for position, kid in enumerate(kids):
        name = names[position]
        if name in index:
            continue
        record = {
            "Name": name,
            "Node": kid,
            "Parent": parent_name,
            "Ancestors": list(ancestors),
            "Siblings": names,
            "Pos": position,
            "HasKids": False,
        }
        index[name] = record
        add_form_elements(kid, name, list(ancestors) + [name], index)
    if parent_name and parent_name in index and kids:
        index[parent_name]["HasKids"] = True


def get_form_element_index(part):
    """Get-FormElementIndex: ordered, case-insensitive name -> record."""
    index = CIDict()
    add_form_elements(part, "", [], index)
    return index


def get_lcs_set(left, right):
    """Names (lower-cased) of the longest common subsequence, case-insensitive."""
    n, m = len(left), len(right)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            if _ieq(left[i], right[j]):
                dp[i][j] = dp[i + 1][j + 1] + 1
            else:
                dp[i][j] = max(dp[i + 1][j], dp[i][j + 1])
    keep = {}
    i = j = 0
    while i < n and j < m:
        if _ieq(left[i], right[j]):
            keep[left[i].lower()] = True
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            i += 1
        else:
            j += 1
    return keep


def get_moved_set(index, base_index):
    """Get-MovedSet: new parent, or out of the base order among the siblings."""
    moved = {}
    groups = OrderedDict()
    for name in index.keys():
        if name not in base_index:
            continue
        main_parent = index[name]["Parent"]
        base_parent = base_index[name]["Parent"]
        if _ine(main_parent, base_parent):
            moved[name.lower()] = True
            continue
        group = "|" + (main_parent or "").lower()
        groups.setdefault(group, []).append(name)
    base_keys = list(base_index.keys())
    for main_order in groups.values():
        if len(main_order) < 2:
            continue
        in_group = {name.lower() for name in main_order}
        base_order = [key for key in base_keys if key.lower() in in_group]
        keep = get_lcs_set(main_order, base_order)
        for name in main_order:
            if name.lower() not in keep:
                moved[name.lower()] = True
    return moved


# --------------------------------------------------------------------------
# Property canonicalisation
# --------------------------------------------------------------------------


def get_prop_map(node, root=False):
    """Get-PropMap: direct non-element property children, duplicates get #2/#3."""
    result = CIDict()
    if node is None:
        return result
    for child in node:
        if not isinstance(child.tag, str):
            continue
        name = local_name(child)
        if name in ("ChildItems", "Events"):
            continue
        if root and name.lower() in FORM_STRUCTURAL_CI:
            continue
        if test_form_element(child):
            continue
        key = name
        repeat = 2
        while key in result:
            key = "%s#%d" % (name, repeat)
            repeat += 1
        result[key] = child
    return result


def add_node_canon(parts, node):
    """Add-NodeCanon: sorted local attributes, id/xmlns dropped, text collapsed."""
    attributes = []
    for name, value in node.attrib.items():
        local = etree.QName(name).localname
        if local == "xmlns" or local == "id":
            continue
        attributes.append("%s=%s" % (local, value))
    attributes.sort()
    parts.append("<" + local_name(node))
    if attributes:
        parts.append(" " + " ".join(attributes))
    parts.append(">")
    if node.text:
        parts.append(collapse(node.text).strip())
    for child in node:
        if isinstance(child.tag, str):
            add_node_canon(parts, child)
        elif child.tag is etree.Comment or child.tag is etree.ProcessingInstruction:
            pass
        if child.tail:
            parts.append(collapse(child.tail).strip())
    parts.append("</>")


def get_node_canon(node):
    """Get-NodeCanon: canonical text; only whitespace, id and xmlns are ignored."""
    if node is None:
        return ""
    if not isinstance(node.tag, str):
        return ""
    parts = []
    add_node_canon(parts, node)
    return "".join(parts)


def get_cmp_key(node, prefix):
    if node is None:
        return None
    canon = re.sub(r"(?<![\w])(?:cfg|d\d+p\d+):", "", get_node_canon(node),
                   flags=re.IGNORECASE)
    return remove_ext_prefix(canon, prefix)


def test_same_prop(left, right):
    if left is None or right is None:
        return left is None and right is None
    if collapse(outer_xml(left)) == collapse(outer_xml(right)):
        return True
    return get_cmp_key(left, "") == get_cmp_key(right, "")


def get_prop_display(node):
    if node is None:
        return ""
    content = None
    item = find_child(node, "item", V8_NS)
    if item is not None:
        candidate = find_child(item, "content", V8_NS)
        if candidate is not None and namespace(candidate.tag) == V8_NS:
            content = candidate
    if content is not None:
        return '"' + get_short(inner_text(content), 40) + '"'
    if has_element_child(node):
        return "{\u2026}"
    return get_short(inner_text(node), 40)


def get_event_list(node):
    """Get-EventList: direct Events/Event children of a form part."""
    result = []
    if node is None:
        return result
    events = find_child(node, "Events", D_NS)
    if events is None:
        return result
    for event in events:
        if (not isinstance(event.tag, str) or local_name(event) != "Event"
                or namespace(event.tag) != D_NS):
            continue
        result.append({
            "Name": event.get("name") or "",
            "CallType": event.get("callType") or "",
            "Handler": inner_text(event).strip(),
        })
    return result


def get_event_key_set(events):
    result = {}
    for event in events:
        result[("%s|%s" % (event["Name"], event["CallType"])).lower()] = True
    return result


def get_section_map(root, section, item):
    """Get-SectionMap: direct d:$section/d:$item, first name wins."""
    result = CIDict()
    for node in find_children(root, section, item, D_NS, D_NS):
        name = node.get("name")
        if name is not None and name not in result:
            result[name] = node
    return result


# --------------------------------------------------------------------------
# Format-Type (element / attribute type display)
# --------------------------------------------------------------------------


def format_type(type_node):
    if type_node is None or len(type_node) == 0:
        return ""
    type_set = find_child(type_node, "TypeSet", V8_NS)
    if type_set is not None and namespace(type_set.tag) == V8_NS:
        return re.sub(r"^(?:cfg|d\d+p\d+):", "", inner_text(type_set),
                      flags=re.IGNORECASE)
    types = [child for child in type_node
             if isinstance(child.tag, str) and local_name(child) == "Type"
             and namespace(child.tag) == V8_NS]
    if not types:
        return ""
    parts = []
    for type_element in types:
        raw = inner_text(type_element)
        key = raw.lower()
        if key == "xs:string":
            length_node = find_child(find_child(type_node, "StringQualifiers", V8_NS),
                                     "Length", V8_NS)
            allowed = find_child(find_child(type_node, "StringQualifiers", V8_NS),
                                 "AllowedLength", V8_NS)
            try:
                length = int(node_text(length_node)) if length_node is not None else 0
            except (TypeError, ValueError):
                length = 0
            if allowed is not None and node_text(allowed).lower() == "fixed":
                parts.append("string(%d,fixed)" % length)
            elif length > 0:
                parts.append("string(%d)" % length)
            else:
                parts.append("string")
        elif key == "xs:decimal":
            qualifiers = find_child(type_node, "NumberQualifiers", V8_NS)
            if qualifiers is not None:
                digits = node_text(find_child(qualifiers, "Digits", V8_NS)) or "0"
                fraction = node_text(find_child(qualifiers, "FractionDigits", V8_NS)) or "0"
                sign = find_child(qualifiers, "AllowedSign", V8_NS)
                if sign is not None and node_text(sign).lower() == "nonnegative":
                    parts.append("decimal(%s,%s,nonneg)" % (digits, fraction))
                else:
                    parts.append("decimal(%s,%s)" % (digits, fraction))
            else:
                # No qualifiers: the platform reads the number as 0,0.
                parts.append("decimal(0,0)")
        elif key == "xs:boolean":
            parts.append("boolean")
        elif key == "xs:datetime":
            fractions = find_child(find_child(type_node, "DateQualifiers", V8_NS),
                                   "DateFractions", V8_NS)
            if fractions is not None:
                value = node_text(fractions).lower()
                if value == "date":
                    parts.append("date")
                elif value == "time":
                    parts.append("time")
                else:
                    parts.append("dateTime")
            else:
                parts.append("dateTime")
        elif key == "xs:binary":
            parts.append("binary")
        elif key.startswith("cfg:") or re.match(r"^d\d+p\d+:", raw, re.IGNORECASE):
            parts.append(re.sub(r"^(?:cfg|d\d+p\d+):", "", raw, flags=re.IGNORECASE))
        elif key == "v8:valuetable":
            parts.append("ValueTable")
        elif key == "v8:valuetree":
            parts.append("ValueTree")
        elif key == "v8:valuelisttype":
            parts.append("ValueList")
        elif key == "v8:typedescription":
            parts.append("TypeDescription")
        elif key == "v8:universal":
            parts.append("Universal")
        elif key == "v8:fixedarray":
            parts.append("FixedArray")
        elif key == "v8:fixedstructure":
            parts.append("FixedStructure")
        elif key == "v8ui:formattedstring":
            parts.append("FormattedString")
        elif key == "v8ui:picture":
            parts.append("Picture")
        elif key == "v8ui:color":
            parts.append("Color")
        elif key == "v8ui:font":
            parts.append("Font")
        elif key.startswith("dcsset:"):
            parts.append(raw.replace("dcsset:", "DCS."))
        elif key.startswith("dcssch:"):
            parts.append(raw.replace("dcssch:", "DCS."))
        elif key.startswith("dcscor:"):
            parts.append(raw.replace("dcscor:", "DCS."))
        else:
            parts.append(raw)
    return " | ".join(parts)


# --------------------------------------------------------------------------
# Duplicate names / service ids (additive CONFLICT evidence)
# --------------------------------------------------------------------------


def get_form_conflicts(root):
    """Duplicate identities the canonical maps keep the first hit for.

    One form part has separate identity pools: named form elements, attributes,
    commands. A duplicate name is a CONFLICT because the index/section map would
    silently drop the later node; form-element service ids are compared within
    their own pool (attribute/command ids are allocated separately by the canon).
    The BaseForm subtree is not walked (it keeps the configuration's own ids).
    """
    conflicts = []
    element_names = {}
    element_ids = {}
    section_names = {"Attribute": {}, "Command": {}, "Parameter": {}}
    section_ids = {"Attribute": {}, "Command": {}}
    column_ids = {}
    if root is None:
        return conflicts

    def walk(container):
        # Same traversal as Add-FormElements: named elements of ChildItems and
        # named companions, never the Attributes/Commands sections.
        kids = []
        for child in container:
            if not isinstance(child.tag, str):
                continue
            if local_name(child) == "ChildItems":
                for item in child:
                    if isinstance(item.tag, str) and test_form_element(item):
                        kids.append(item)
            elif test_form_element(child):
                kids.append(child)
        for kid in kids:
            name = kid.get("name")
            key = (name or "").lower()
            duplicate = key in element_names
            if duplicate:
                conflicts.append("duplicate form item name %s" % name)
            else:
                element_names[key] = True
            node_id = kid.get("id")
            if node_id is not None:
                if node_id in element_ids:
                    conflicts.append("duplicate form id %s" % node_id)
                else:
                    element_ids[node_id] = True
            walk(kid)

    walk(root)
    for section, label in (("Attributes", "Attribute"),
                           ("Commands", "Command"),
                           ("Parameters", "Parameter")):
        seen = section_names[label]
        for item in find_children(root, section, label, D_NS, D_NS):
            name = item.get("name")
            if not name:
                continue
            key = name.lower()
            if key in seen:
                conflicts.append("duplicate form %s name %s"
                                 % (label.lower(), name))
            else:
                seen[key] = True
            if label in section_ids:
                node_id = item.get("id")
                if node_id is not None:
                    ids = section_ids[label]
                    if node_id in ids:
                        conflicts.append("duplicate form %s id %s"
                                         % (label.lower(), node_id))
                    else:
                        ids[node_id] = True
            if label == "Attribute":
                owner = name.lower()
                ids = column_ids.setdefault(owner, set())
                for column in find_children(item, "Columns", "Column",
                                            D_NS, D_NS):
                    node_id = column.get("id")
                    if node_id is None:
                        continue
                    if node_id in ids:
                        conflicts.append(
                            "duplicate form column id %s in %s"
                            % (node_id, name))
                    else:
                        ids.add(node_id)
    return conflicts


# --------------------------------------------------------------------------
# Get-FormDiff and its line helpers
# --------------------------------------------------------------------------


def get_form_diff(form_xml=None, *, data=None):
    """Get-FormDiff: structural diff of the main form part against BaseForm.

    Returns None when the file cannot be read, otherwise a dict with the PS
    fields (IsBorrowed, Root, Elements, Removed, Attributes, Columns, Commands,
    Parameters, Events, FormProps, Blocks, Appearance, Total, MainIndex) plus
    the additive Conflicts list. Element records are the get_form_element_index
    records; property changes are {Key, Old, New}.
    """
    root = read_form_doc(form_xml, data=data)
    if root is None:
        return None
    base = find_child(root, "BaseForm", D_NS)
    result = {
        "IsBorrowed": base is not None,
        "Root": root,
        "Elements": [],
        "Removed": [],
        "Attributes": [],
        "Columns": [],
        "Commands": [],
        "Parameters": [],
        "Events": [],
        "FormProps": [],
        "Blocks": [],
        "Appearance": [],
        "Total": 0,
        "MainIndex": None,
        "Conflicts": [],
    }
    if base is None:
        return result
    main_index = get_form_element_index(root)
    base_index = get_form_element_index(base)
    result["MainIndex"] = main_index
    moved_set = get_moved_set(main_index, base_index)
    for name in main_index.keys():
        main_record = main_index[name]
        if name not in base_index:
            # A context menu / tooltip that comes with an added element carries
            # nothing of its own.
            if (local_name(main_record["Node"]).lower() in SKIP_ELEMENTS_CI
                    and main_record["Parent"]
                    and main_record["Parent"] not in base_index
                    and not main_record["HasKids"]):
                continue
            result["Elements"].append({
                "Kind": "added", "Rec": main_record, "Props": [],
                "Moved": False, "OldParent": "",
            })
            continue
        base_record = base_index[name]
        main_props = get_prop_map(main_record["Node"])
        base_props = get_prop_map(base_record["Node"])
        props = []
        for key in main_props.keys():
            if key not in base_props:
                props.append({"Key": key, "Old": None, "New": main_props[key]})
            elif not test_same_prop(main_props[key], base_props[key]):
                props.append({"Key": key, "Old": base_props[key],
                              "New": main_props[key]})
        for key in base_props.keys():
            if key not in main_props:
                props.append({"Key": key, "Old": base_props[key], "New": None})
        moved = name.lower() in moved_set
        if props or moved:
            kind = "changed" if props else "moved"
            result["Elements"].append({
                "Kind": kind, "Rec": main_record, "Props": props,
                "Moved": moved, "OldParent": base_record["Parent"],
            })
        base_events = get_event_key_set(get_event_list(base_record["Node"]))
        for event in get_event_list(main_record["Node"]):
            if ("%s|%s" % (event["Name"], event["CallType"])).lower() \
                    not in base_events:
                result["Events"].append({
                    "Scope": name, "Name": event["Name"],
                    "CallType": event["CallType"], "Handler": event["Handler"],
                })
    for name in base_index.keys():
        if name in main_index:
            continue
        base_record = base_index[name]
        # A companion comes and goes with its element.
        if (local_name(base_record["Node"]).lower() in SKIP_ELEMENTS_CI
                and base_record["Parent"]
                and base_record["Parent"] not in main_index):
            continue
        result["Removed"].append(base_record["Name"])

    # Form events.
    base_events = get_event_key_set(get_event_list(base))
    for event in get_event_list(root):
        if ("%s|%s" % (event["Name"], event["CallType"])).lower() \
                not in base_events:
            result["Events"].append({
                "Scope": "", "Name": event["Name"],
                "CallType": event["CallType"], "Handler": event["Handler"],
            })

    # Attributes, commands, parameters added by the extension; a command present
    # in both parts that gained an action with callType is the configuration's
    # command intercepted.
    for section, item, target in (("Attributes", "Attribute", "Attributes"),
                                  ("Commands", "Command", "Commands"),
                                  ("Parameters", "Parameter", "Parameters")):
        main_map = get_section_map(root, section, item)
        base_map = get_section_map(base, section, item)
        for name in main_map.keys():
            node = main_map[name]
            changed = name in base_map
            if changed and item == "Attribute":
                had = CIDict()
                for column in find_children(base_map[name], "Columns", "Column",
                                            D_NS, D_NS):
                    had[column.get("name")] = True
                for column in find_children(node, "Columns", "Column",
                                            D_NS, D_NS):
                    column_name = column.get("name")
                    if not column_name or column_name in had:
                        continue
                    info = format_type(find_child(column, "Type", D_NS))
                    result["Columns"].append({
                        "Attr": name, "Name": column_name,
                        "Info": (": " + info) if info else "",
                        "Node": column,
                    })
            if changed and item != "Command":
                continue
            base_actions = {}
            if changed:
                for child in base_map[name]:
                    if (isinstance(child.tag, str)
                            and local_name(child) == "Action"
                            and namespace(child.tag) == D_NS):
                        base_actions[("%s|%s" % (
                            child.get("callType") or "",
                            inner_text(child).strip())).lower()] = True
            info = ""
            actions = []
            if item == "Command":
                action_texts = []
                for action in node:
                    if (not isinstance(action.tag, str)
                            or local_name(action) != "Action"
                            or namespace(action.tag) != D_NS):
                        continue
                    call_type = action.get("callType") or ""
                    handler = inner_text(action).strip()
                    if changed and (not call_type or
                                    ("%s|%s" % (call_type, handler)).lower()
                                    in base_actions):
                        continue
                    actions.append({"Handler": handler, "CallType": call_type})
                    action_texts.append(handler + ("[%s]" % call_type)
                                        if call_type else handler)
                if changed and not actions:
                    continue
                if action_texts:
                    info = " -> " + ", ".join(action_texts)
            else:
                type_info = format_type(find_child(node, "Type", D_NS))
                if type_info:
                    info = ": " + type_info
            result[target].append({
                "Name": name, "Info": info, "Actions": actions,
                "Changed": changed, "Node": node,
            })

    # Conditional appearance, rule by rule.
    def appearance_rules(part):
        rules = []
        if part is None:
            return rules
        for attributes in part:
            if not isinstance(attributes.tag, str) \
                    or local_name(attributes) != "Attributes" \
                    or namespace(attributes.tag) != D_NS:
                continue
            for block in attributes:
                if not isinstance(block.tag, str) \
                        or local_name(block) != "ConditionalAppearance" \
                        or namespace(block.tag) != D_NS:
                    continue
                for node in block:
                    if isinstance(node.tag, str) and local_name(node) == "item" \
                            and namespace(node.tag) == DCSSET_NS:
                        rules.append({"Key": get_cmp_key(node, ""),
                                      "Node": node})
        return rules

    main_rules = appearance_rules(root)
    base_rules = appearance_rules(base)
    left = [rule["Key"] for rule in base_rules]
    for rule in main_rules:
        if rule["Key"] in left:
            left.remove(rule["Key"])
        else:
            result["Appearance"].append({"Kind": "added", "Key": rule["Key"],
                                         "Node": rule["Node"]})
    left = [rule["Key"] for rule in main_rules]
    for rule in base_rules:
        if rule["Key"] in left:
            left.remove(rule["Key"])
        else:
            result["Appearance"].append({"Kind": "removed", "Key": rule["Key"],
                                         "Node": rule["Node"]})

    # Whole blocks: command interface.
    main_block = find_child(root, "CommandInterface", D_NS)
    base_block = find_child(base, "CommandInterface", D_NS)
    if not test_same_prop(main_block, base_block):
        result["Blocks"].append({"Name": "CommandInterface",
                                 "XPath": "d:CommandInterface",
                                 "Node": main_block})

    # Form properties.
    main_props = get_prop_map(root, root=True)
    base_props = get_prop_map(base, root=True)
    for key in main_props.keys():
        if key not in base_props:
            result["FormProps"].append({"Key": key, "Old": None,
                                        "New": main_props[key]})
        elif not test_same_prop(main_props[key], base_props[key]):
            result["FormProps"].append({"Key": key, "Old": base_props[key],
                                        "New": main_props[key]})
    for key in base_props.keys():
        if key not in main_props:
            result["FormProps"].append({"Key": key, "Old": base_props[key],
                                        "New": None})

    result["Conflicts"] = get_form_conflicts(root)
    result["Conflicts"] += ["BaseForm: " + message
                            for message in get_form_conflicts(base)]
    result["Total"] = sum(len(result[field]) for field in (
        "Elements", "Removed", "Attributes", "Columns", "Commands",
        "Parameters", "Events", "FormProps", "Blocks", "Appearance"))
    return result


def get_prop_change_text(prop):
    key = prop["Key"]
    if prop["Old"] is None:
        return "+%s=%s" % (key, get_prop_display(prop["New"]))
    if prop["New"] is None:
        return "-%s" % key
    return "%s: %s\u2192%s" % (key, get_prop_display(prop["Old"]),
                               get_prop_display(prop["New"]))


def get_move_text(change):
    record = change["Rec"]
    after = record["Siblings"][record["Pos"] - 1] if record["Pos"] > 0 else ""
    position = ("after: %s" % after) if after else "first"
    if _ine(record["Parent"], change["OldParent"]):
        destination = record["Parent"] if record["Parent"] else "(form)"
        return "moved to %s (%s)" % (destination, position)
    return "moved (%s)" % position


def get_appearance_text(rule):
    fields = [inner_text(node).strip()
              for node in _select_path(rule,
                                       "dcsset:selection/dcsset:item/dcsset:field")]
    params = [inner_text(node).strip()
              for node in _select_path(rule,
                                       "dcsset:appearance/dcscor:item/dcscor:parameter")]
    field_text = ", ".join(fields) if fields else "(form)"
    return "%s: %s" % (field_text, ", ".join(params))


def get_event_text(event):
    call_type = "[%s]" % event["CallType"] if event["CallType"] else ""
    scope = "%s." % event["Scope"] if event["Scope"] else ""
    return "%s%s%s -> %s" % (scope, event["Name"], call_type, event["Handler"])


def _select_path(node, path):
    if node is None:
        return []
    return node.findall(path, NS)


# --------------------------------------------------------------------------
# Localized text and property transfer
# --------------------------------------------------------------------------


def _content_texts(node):
    if node is None:
        return []
    return [inner_text(item) for item in node.iter()
            if isinstance(item.tag, str) and local_name(item) == "content"
            and namespace(item.tag) == V8_NS]


def test_form_localized_text(left, right):
    """Test-FormLocalizedText: every v8:content text, CRLF-normalised, ordinal."""
    left_texts = _content_texts(left)
    right_texts = _content_texts(right)
    if len(left_texts) != len(right_texts):
        return False
    for left_text, right_text in zip(left_texts, right_texts):
        left_text = left_text.replace("\r\n", "\n").replace("\r", "\n")
        right_text = right_text.replace("\r\n", "\n").replace("\r", "\n")
        if left_text != right_text:
            return False
    return True


def get_prop_transfer(current_map, prop, prefix, scope, name_map,
                      ref_map=None):
    """Get-PropTransfer: 'ok' | 'pending' | 'differs' for one property change."""
    current = ci_get(current_map, prop["Key"])
    bad = []
    current_key = get_form_property_key(current, prefix, ref_map=ref_map)
    new_key = get_form_property_key(prop.get("New"), prefix, scope, name_map,
                                    bad, ref_map=ref_map)
    old_key = get_form_property_key(prop.get("Old"), prefix, scope, name_map,
                                    bad, ref_map=ref_map)
    if bad:
        return "differs"
    if _ieq(current_key, new_key) and test_form_localized_text(current,
                                                               prop.get("New")):
        return "ok"
    # A property the configuration never had: the extension's own, to be added.
    if prop.get("Old") is None and not current_key:
        return "pending"
    if _ieq(current_key, old_key) and test_form_localized_text(current,
                                                               prop.get("Old")):
        return "pending"
    return "differs"


# --------------------------------------------------------------------------
# Reference map and scoped reference conversion
# --------------------------------------------------------------------------


def _normalise_ref_map_key(key):
    """Validate one captured ref-map path; returns the normalised relative path."""
    if not isinstance(key, str):
        raise TypeError("ref map key must be str, not %s"
                        % type(key).__name__)
    text = key.replace("\\", "/")
    if text.startswith("/") or text.startswith("//") or re.match(r"^[A-Za-z]:", text):
        raise ValueError("ref map path must be relative: %r" % key)
    parts = text.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("ref map path has an empty or traversal segment: %r"
                         % key)
    return "/".join(parts)


def _ref_map_from_captured_bytes(data):
    """uuid/name records of one captured style or picture descriptor, or None."""
    try:
        root = etree.fromstring(data, etree.XMLParser(resolve_entities=False,
                                                      no_network=True,
                                                      load_dtd=False))
    except (etree.XMLSyntaxError, ValueError):
        return None
    obj = next((child for child in root if isinstance(child.tag, str)), None)
    if obj is None:
        return None
    uuid = obj.get("uuid")
    name = None
    for child in obj:
        if isinstance(child.tag, str) and local_name(child) == "Properties":
            for prop in child:
                if isinstance(prop.tag, str) and local_name(prop) == "Name":
                    name = inner_text(prop).strip()
                    break
            break
    if uuid and name:
        return uuid.lower(), name
    return None


def _config_ref_map_from_files(files):
    """Captured snapshot form: the mapping is the only source, never the disk."""
    try:
        items = list(files.items())
    except AttributeError as exc:  # noqa: F841 - a non-mapping is a caller error
        raise TypeError("ref map files must be a mapping, not %s"
                        % type(files).__name__)
    validated = {}
    order = []
    for key, value in items:
        if not isinstance(value, bytes):
            raise TypeError("ref map value for %r must be bytes, not %s"
                            % (key, type(value).__name__))
        plain = _normalise_ref_map_key(key)
        if plain in validated:
            raise ValueError("duplicate ref map path after normalisation: %s"
                             % plain)
        validated[plain] = value
        order.append(plain)
    result = {}
    for plain in order:
        parts = plain.split("/")
        if len(parts) != 2:
            continue
        folder, filename = parts
        if folder not in ("StyleItems", "CommonPictures"):
            continue
        if not filename.lower().endswith(".xml"):
            continue
        label = "style:" if folder == "StyleItems" else "CommonPicture."
        extracted = _ref_map_from_captured_bytes(validated[plain])
        if extracted is None:
            continue
        uuid, name = extracted
        result[uuid] = label + name
    return result


def get_config_ref_map(cfg_dir, *, files=None):
    """Get-ConfigRefMap: configuration uuid -> `style:`/`CommonPicture.` name.

    Only the two direct source folders of the explicitly given configuration
    dump are read; symlinked entries are skipped so the call cannot be used to
    read a file outside that dump. ``files`` is a captured snapshot mapping
    relative paths to bytes: it wins over ``cfg_dir``, touches no filesystem and
    keeps insertion order; ``None`` keeps the legacy path scan verbatim.
    """
    if files is not None:
        return _config_ref_map_from_files(files)
    result = {}
    if not cfg_dir or not os.path.isdir(cfg_dir):
        return result
    for folder, label in (("StyleItems", "style:"),
                          ("CommonPictures", "CommonPicture.")):
        directory = os.path.join(cfg_dir, folder)
        if not os.path.isdir(directory):
            continue
        try:
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
        except OSError:
            continue
        for entry in entries:
            if not entry.name.lower().endswith(".xml"):
                continue
            try:
                if not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue
            try:
                parser = etree.XMLParser(resolve_entities=False, no_network=True,
                                         load_dtd=False)
                root = etree.parse(entry.path, parser).getroot()
            except Exception:  # noqa: BLE001 - the canon skips an unreadable file
                continue
            obj = next((child for child in root
                        if isinstance(child.tag, str)), None)
            if obj is None:
                continue
            uuid = obj.get("uuid")
            name = None
            for child in obj:
                if isinstance(child.tag, str) and local_name(child) == "Properties":
                    for prop in child:
                        if isinstance(prop.tag, str) and local_name(prop) == "Name":
                            name = inner_text(prop).strip()
                            break
                    break
            if uuid and name:
                result[uuid.lower()] = label + name
    return result


def get_ref_cmp_key(node, prefix, ref_map=None):
    """Get-RefCmpKey: canonical text with 0:<uuid> reference identities kept."""
    key = get_cmp_key(node, "")
    if not key:
        return key
    if not re.search(r"0:|style:|CommonPicture\.", key, re.IGNORECASE):
        return remove_ext_prefix(key, prefix)
    parts = FORM_REF_SPLIT.split(key)
    reference_map = ref_map or {}
    for index, part in enumerate(parts):
        if index % 2 == 0:
            parts[index] = remove_ext_prefix(part, prefix)
        elif part.startswith("0:"):
            uuid = part[2:].lower()
            if uuid in reference_map:
                parts[index] = reference_map[uuid]
    return "".join(parts)


def get_form_name_set(root):
    result = {}
    if root is None:
        return result
    for node in root.iter():
        if node is root or not isinstance(node.tag, str):
            continue
        name = node.get("name")
        if name is not None:
            result[name.lower()] = True
    return result


def get_form_attribute_targets(ext_root, cfg_root, prefix, cfg_lines,
                               dev_prefixes=()):
    """Get-FormAttributeTargets: extension attribute -> configuration name."""
    taken = get_form_name_set(cfg_root)
    ext_attrs = get_section_map(ext_root, "Attributes", "Attribute")
    cfg_attrs = get_section_map(cfg_root, "Attributes", "Attribute")
    for variable in module_layout(list(cfg_lines or [])).get("Vars", []):
        for name in variable.get("Names", []):
            taken[name.lower()] = True
    targets = CIDict()
    for name in ext_attrs.keys():
        if not prefix or not name.lower().startswith(prefix.lower()):
            continue
        hits = find_scoped_form_names(list(cfg_attrs.keys()), name, prefix,
                                      list(ext_attrs.keys()), dev_prefixes)
        if hits:
            targets[name.lower()] = hits[0]
            continue
        target = get_target_name(name, prefix, taken, False, dev_prefixes)
        targets[name.lower()] = target["Name"]
        if not target["Taken"]:
            taken[target["Name"].lower()] = True
    return targets


def get_form_name_map(ext_root, cfg_root, prefix, dev_prefixes=()):
    """Get-FormNameMap: extension main-part name -> configuration name."""
    taken = get_form_name_set(cfg_root)
    result = CIDict()
    if ext_root is None:
        return result
    for node in ext_root.iter():
        if node is ext_root or not isinstance(node.tag, str):
            continue
        name = node.get("name")
        if not name:
            continue
        key = name.lower()
        if key in result:
            continue
        if prefix and name.lower().startswith(prefix.lower()):
            target = get_target_name(name, prefix, taken, False, dev_prefixes)
            if not target["Taken"]:
                taken[target["Name"].lower()] = True
            result[key] = target["Name"]
    return result


def get_form_reference_scope(ext_root, cfg_root, prefix, cfg_lines,
                             dev_prefixes=()):
    """Get-FormReferenceScope for the extension's main part.

    Returns {Attributes: name -> {column: True}, AttributeTargets, Elements,
    Config, Prefix, DevPrefixes}. `DevPrefixes` is additive: the PS canonical
    keeps it in the $script:devRe global.
    """
    attributes = CIDict()
    for attribute in find_children(ext_root, "Attributes", "Attribute",
                                   D_NS, D_NS):
        columns = CIDict()
        for column in find_children(attribute, "Columns", "Column", D_NS, D_NS):
            name = column.get("name")
            if name is not None:
                columns[name] = True
        name = attribute.get("name")
        if name is not None:
            attributes[name] = columns
    return {
        "Attributes": attributes,
        "AttributeTargets": get_form_attribute_targets(
            ext_root, cfg_root, prefix, cfg_lines, dev_prefixes),
        "Elements": get_form_element_index(ext_root),
        "Config": cfg_root,
        "Prefix": prefix,
        "DevPrefixes": tuple(dev_prefixes or ()),
    }


def resolve_form_reference_name(name, targets, name_map, scope, bad, owners):
    scope_dev = scope.get("DevPrefixes", ()) if isinstance(scope, dict) else ()
    prefix = scope.get("Prefix", "") if isinstance(scope, dict) else ""
    hits = find_scoped_form_names(targets, name, prefix, owners, scope_dev)
    if len(hits) == 1 or (len(hits) > 1 and _ieq(hits[0], name)):
        return hits[0]
    if len(hits) > 1:
        bad.append("ambiguous form reference %s (matches %s); choose the "
                   "intended target" % (name, ", ".join(hits)))
        return name
    if name_map is not None and name.lower() in name_map:
        return name_map[name.lower()]
    return name


def resolve_form_element_reference(name, name_map, scope, bad):
    elements = scope["Elements"]
    if name not in elements:
        return name
    kind = local_name(elements[name]["Node"])
    index = get_form_element_index(scope["Config"])
    targets = [record["Name"] for record in index.values()
               if local_name(record["Node"]) == kind]
    return resolve_form_reference_name(name, targets, name_map, scope, bad,
                                       list(elements.keys()))


def convert_form_path(value, name_map, scope, bad):
    match = FORM_PATH.match(value)
    if not match:
        return value
    head = match.group("head")
    member = match.group("member")
    if head.lower() in ("items", "\u044d\u043b\u0435\u043c\u0435\u043d\u0442\u044b") \
            and member is not None:
        resolved = resolve_form_element_reference(member, name_map, scope, bad)
        return value[:match.start("member")] + resolved + value[match.end("member"):]
    attributes = scope["Attributes"]
    if head not in attributes:
        return value
    config_attributes = get_section_map(scope["Config"], "Attributes", "Attribute")
    target = resolve_form_reference_name(
        head, list(config_attributes.keys()), scope["AttributeTargets"], scope,
        bad, list(attributes.keys()))
    if member is not None and member in attributes[head]:
        columns = []
        if target in config_attributes:
            columns = [column.get("name")
                       for column in find_children(config_attributes[target],
                                                   "Columns", "Column",
                                                   D_NS, D_NS)
                       if column.get("name") is not None]
        resolved = resolve_form_reference_name(
            member, columns, name_map, scope, bad, list(attributes[head].keys()))
        value = value[:match.start("member")] + resolved + value[match.end("member"):]
    return value[:match.start("head")] + target + value[match.end("head"):]


def get_form_reference_kind(node):
    if node is None or not isinstance(node.tag, str):
        return None
    tag = local_name(node)
    tag_space = namespace(node.tag)
    parent = node.getparent()
    grandparent = parent.getparent() if parent is not None else None
    if ((tag_space == DCSSET_NS and tag == "field" and grandparent is not None
         and local_name(grandparent) == "selection")
            or (tag_space == D_NS and tag == "Item" and parent is not None
                and local_name(parent) == "AdditionSource")):
        return "element"
    type_attribute = node.get("{%s}type" % XSI_NS) or ""
    if (FORM_PATH_TAGS.search(tag)
            or (tag_space == DCSSET_NS and tag.lower() in ("left", "right")
                and type_attribute.endswith(":Field"))):
        return "path"
    return None


def convert_scoped_form_leaf(node, kind, name_map, scope, bad):
    if kind == "element":
        set_inner_text(node, resolve_form_element_reference(
            inner_text(node).strip(), name_map, scope, bad))
    elif kind == "path":
        set_inner_text(node, convert_form_path(inner_text(node), name_map,
                                               scope, bad))


def get_form_property_key(node, prefix, scope=None, name_map=None, bad=None,
                          ref_map=None):
    """Get-FormPropertyKey: canonical key with scoped references resolved.

    `scope` is a get_form_reference_scope result (or None); `bad` is an optional
    list that receives unresolved / ambiguous reference messages exactly as the
    PS $bad ArrayList does. The caller XML is never mutated.
    """
    if node is None:
        return get_ref_cmp_key(None, prefix, ref_map)
    references = []
    if scope is not None:
        kind = get_form_reference_kind(node)
        if kind == "element" and local_name(node) == "Item":
            owner = node.getparent()
        else:
            owner = node
        if owner is node:
            node = copy.deepcopy(node)
        else:
            if owner is None:
                return get_ref_cmp_key(None, prefix, ref_map)
            cloned_owner = copy.deepcopy(owner)
            node = find_child(cloned_owner, "Item", D_NS)
            if node is None:
                return get_ref_cmp_key(None, prefix, ref_map)
    leaves = []
    if not has_element_child(node):
        leaves.append(node)
    for candidate in node.iter():
        if candidate is node or not isinstance(candidate.tag, str):
            continue
        if not has_element_child(candidate):
            leaves.append(candidate)
    for leaf in leaves:
        kind = get_form_reference_kind(leaf)
        if not kind:
            continue
        if scope is not None:
            convert_scoped_form_leaf(leaf, kind, name_map, scope, bad)
        references.append(inner_text(leaf).strip())
    key = get_ref_cmp_key(node, prefix, ref_map)
    if references:
        key = (key or "") + "|" + "|".join(references)
    return key


# --------------------------------------------------------------------------
# Get-FormAdditionDifferences
# --------------------------------------------------------------------------


def get_form_addition_differences(source, target, prefix, scope, name_map,
                                  ref_map=None):
    """Keys of an added element that the configuration does not already hold.

    The PS canon returns a stream of keys; an empty list means the whole added
    node is already in the configuration (TRANSFERRED), any key means DIVERGED.
    """
    expected = get_prop_map(source)
    actual = get_prop_map(target)
    defaults = FORM_DEFAULTS
    dev_prefixes = tuple(scope.get("DevPrefixes", ())) \
        if isinstance(scope, dict) else ()
    keys = list(expected.keys())
    for default_key in defaults:
        if default_key not in expected and default_key in actual:
            keys.append(default_key)
    result = []
    for key in keys:
        node = expected.get(key)
        default_key = next((candidate for candidate in defaults
                            if _ieq(candidate, key)), None)
        if default_key is not None and (node is None or key not in actual):
            explicit = node if node is not None else actual[key]
            value = inner_text(explicit).strip()
            if value == "0":
                value = "false"
            elif value == "1":
                value = "true"
            if value != defaults[default_key]:
                result.append(key)
            continue
        if key == "Columns" and local_name(source) == "Attribute":
            columns = get_section_map(source, "Columns", "Column")
            targets = get_section_map(target, "Columns", "Column")
            target_names = list(targets.keys())
            if len(columns) != len(targets):
                result.append(key)
                continue
            position = 0
            differs = False
            for name in columns.keys():
                hits = find_scoped_form_names(target_names, name, prefix,
                                              list(columns.keys()), dev_prefixes)
                if (not hits
                        or (len(hits) > 1 and not _ieq(hits[0], name))
                        or not _ieq(hits[0], target_names[position])
                        or get_form_addition_differences(
                            columns[name], targets[hits[0]], prefix, scope,
                            name_map, ref_map)):
                    differs = True
                    break
                position += 1
            if differs:
                result.append(key)
            continue
        compare_prefix = prefix
        if key == "CommandName" \
                and inner_text(node).strip().startswith("Form.Command."):
            commands = get_section_map(scope["Config"], "Commands", "Command")
            hit = find_name_in(
                list(commands.keys()),
                inner_text(node).strip()[len("Form.Command."):], prefix,
                dev_prefixes)
            if hit:
                node = copy.deepcopy(node)
                set_inner_text(node, "Form.Command." + hit)
                compare_prefix = ""
        prop = {"Key": key, "New": node}
        if get_prop_transfer(actual, prop, compare_prefix, scope, name_map,
                             ref_map) != "ok":
            result.append(key)
    return result


# --------------------------------------------------------------------------
# Get-FormValidateErrors
# --------------------------------------------------------------------------


def _default_validator_path():
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.normpath(os.path.join(
        here, "..", "..", "1c-form-validate", "scripts", "form-validate.py"))


def get_form_validate_errors(path, context_path=None, module_path=None,
                             *, validator_path=None, runner=None):
    """Get-FormValidateErrors: [ERROR] lines of the form validator.

    `validator_path` defaults to the sibling Python validator (the port of
    form-validate.ps1); when it is not installed FORM_VALIDATE_MISSING is set
    and [] is returned, exactly like $script:formValidateMissing. `runner` is a
    test seam: runner(argv) -> (exit_code, combined_output). Raises RuntimeError
    with the canonical messages when the validator did not complete.
    """
    global FORM_VALIDATE_MISSING
    validator = validator_path or _default_validator_path()
    if not os.path.isfile(validator):
        FORM_VALIDATE_MISSING = True
        return []
    arguments = ["-FormPath", str(path), "-MaxErrors", "2147483647"]
    if context_path:
        arguments += ["-ContextFormPath", str(context_path)]
    if module_path:
        arguments += ["-ModulePath", str(module_path)]
    command = [sys.executable, "-B", validator] + arguments
    if runner is None:
        process = subprocess.run(command, capture_output=True, text=True,
                                 encoding="utf-8", errors="replace")
        exit_code = process.returncode
        output = "".join(part for part in (process.stdout, process.stderr)
                         if part)
    else:
        exit_code, output = runner(command)
    errors = []
    complete = False
    for raw_line in str(output).splitlines():
        line = raw_line
        position = line.find("[ERROR]")
        if position >= 0:
            errors.append(re.sub(r"\s+", " ", line[position + 7:]).strip())
        if re.match(r"^Stopped after \d+ errors", line, re.IGNORECASE):
            raise RuntimeError(
                "form-validate stopped before checking the entire form")
        if re.match(r"^(=== (Validation OK|Result):|Errors: \d+, Warnings: \d+)",
                    line, re.IGNORECASE):
            complete = True
    if (not complete or exit_code not in (0, 1)
            or (exit_code == 1 and not errors)):
        raise RuntimeError("form-validate did not complete (exit %s)"
                           % exit_code)
    return errors


__all__ = [
    "CIDict",
    "FORM_VALIDATE_MISSING",
    "read_form_doc",
    "test_form_element",
    "add_form_elements",
    "get_form_element_index",
    "get_lcs_set",
    "get_moved_set",
    "get_prop_map",
    "get_node_canon",
    "test_same_prop",
    "get_cmp_key",
    "get_prop_display",
    "get_event_list",
    "get_event_key_set",
    "get_section_map",
    "format_type",
    "get_form_conflicts",
    "get_form_diff",
    "get_prop_change_text",
    "get_move_text",
    "get_appearance_text",
    "get_event_text",
    "test_form_localized_text",
    "get_prop_transfer",
    "get_config_ref_map",
    "get_ref_cmp_key",
    "get_form_name_map",
    "get_form_reference_scope",
    "get_form_attribute_targets",
    "get_form_property_key",
    "get_form_addition_differences",
    "get_form_validate_errors",
    "remove_ext_prefix",
    "get_name_key",
    "find_name_in",
    "find_names_in",
    "find_scoped_form_names",
    "get_target_name",
]
