# form-edit v1.60 — Edit 1C managed form elements (Python port)
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# DynamicList attributes require settings.mainTable or settings.query
# and emit <Settings xsi:type="DynamicList">. An attribute without a source
# loads into the designer but the form fails to open
# ("не задан ни текст запроса, ни основная таблица").
# Local: keeps the target file's line endings and adds no "&#13;" when it rewrites
#        an existing XML file (tools/_shared/xml_eol.py).
# Button and Command children are written in the platform order, and a command's
# picture-and-text Representation is TextPicture (form-edit.ps1 does the same) -
# the earlier order and value were refused with an XDTO exception on load.
# Local: removeElements / removeCommands remove form elements and commands by name
# (Python only; form-edit.ps1 has no removal); a new element Events section goes
# before the element's ChildItems, as form-edit.ps1 puts it.
import argparse
import copy
import json
import os
import re
import sys

from lxml import etree

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")

# ============================================================
# Support guard (Ext/ParentConfigurations.bin) — see docs/support-manage.md
# Shared implementation: tools/_shared/support_guard.py (Python counterpart of the
# guard built into the PowerShell scripts — same .dev.env SUPPORT_GUARD key,
# .v8-project.json is documentation-only for this guard, see docs/db-manage.md).
# ============================================================
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "_shared"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support_guard  # noqa: E402
import xml_eol  # noqa: E402
import _form_bsl
import _form_write_tx
import _form_emit_bridge
import _form_events_catalog  # noqa: E402

# ── arg parsing ──────────────────────────────────────────────

parser = argparse.ArgumentParser(allow_abbrev=False)
parser.add_argument("-FormPath", "-Path", required=True)
parser.add_argument("-JsonPath", required=True)
args = parser.parse_args()

form_path = args.FormPath
json_path = args.JsonPath

# ── namespaces ───────────────────────────────────────────────

FORM_NS = "http://v8.1c.ru/8.3/xcf/logform"
V8_NS = "http://v8.1c.ru/8.1/data/core"
NS_XSI = "http://www.w3.org/2001/XMLSchema-instance"
NS = {
    "f": FORM_NS,
    "v8": V8_NS,
}

ALL_NS_DECL = (
    'xmlns="http://v8.1c.ru/8.3/xcf/logform"'
    ' xmlns:app="http://v8.1c.ru/8.2/managed-application/core"'
    ' xmlns:cfg="http://v8.1c.ru/8.1/data/enterprise/current-config"'
    ' xmlns:dcscor="http://v8.1c.ru/8.1/data-composition-system/core"'
    ' xmlns:dcssch="http://v8.1c.ru/8.1/data-composition-system/schema"'
    ' xmlns:dcsset="http://v8.1c.ru/8.1/data-composition-system/settings"'
    ' xmlns:ent="http://v8.1c.ru/8.1/data/enterprise"'
    ' xmlns:lf="http://v8.1c.ru/8.2/managed-application/logform"'
    ' xmlns:style="http://v8.1c.ru/8.1/data/ui/style"'
    ' xmlns:sys="http://v8.1c.ru/8.1/data/ui/fonts/system"'
    ' xmlns:v8="http://v8.1c.ru/8.1/data/core"'
    ' xmlns:v8ui="http://v8.1c.ru/8.1/data/ui"'
    ' xmlns:web="http://v8.1c.ru/8.1/data/ui/colors/web"'
    ' xmlns:win="http://v8.1c.ru/8.1/data/ui/colors/windows"'
    ' xmlns:xr="http://v8.1c.ru/8.3/xcf/readable"'
    ' xmlns:xs="http://www.w3.org/2001/XMLSchema"'
    ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
)


# Prefix for each namespace the tools write (from ALL_NS_DECL): used to declare on the
# form root whatever an inserted subtree needs, as the compiler does for a new form.
NS_URI_BY_PREFIX = {prefix: uri for prefix, uri
                    in re.findall(r'xmlns:([\w.-]+)="([^"]+)"', ALL_NS_DECL)}
NS_PREFIX_BY_URI = {uri: prefix for prefix, uri in NS_URI_BY_PREFIX.items()}


def ensure_root_namespaces(needed_uris):
    """Declare on the root the prefixes *needed_uris* use; lxml would invent ns0 otherwise."""
    global root
    declared = set((root.nsmap or {}).values())
    missing = {}
    for uri in needed_uris:
        prefix = NS_PREFIX_BY_URI.get(uri)
        if prefix and uri not in declared and prefix not in (root.nsmap or {}):
            missing[prefix] = uri
    if not missing:
        return
    nsmap = dict(root.nsmap or {})
    nsmap.update(missing)
    replacement = etree.Element(root.tag, nsmap=nsmap)
    for name, value in root.attrib.items():
        replacement.set(name, value)
    replacement.text = root.text
    for child in list(root):
        replacement.append(child)
    tree._setroot(replacement)
    root = replacement


def used_namespaces():
    """Namespaces referenced by names or by prefixed values (cfg:DynamicList, …)."""
    found = set()
    prefix_pattern = re.compile(r"(?<![\w.])(%s):" % "|".join(
        re.escape(prefix) for prefix in NS_PREFIX_BY_URI.values()))
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        if node.tag.startswith("{"):
            found.add(node.tag[1:].split("}", 1)[0])
        for name in node.attrib:
            if name.startswith("{"):
                found.add(name[1:].split("}", 1)[0])
        if len(node) == 0 and node.text:
            for prefix in set(prefix_pattern.findall(node.text)):
                found.add(NS_URI_BY_PREFIX[prefix])
    return found


def local_name(node):
    return etree.QName(node.tag).localname


# ── helpers ──────────────────────────────────────────────────

def esc_xml(s):
    return s.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;').replace('"', '&quot;')


# ── 1. Load Form.xml ────────────────────────────────────────

if not os.path.exists(form_path):
    print(f"File not found: {form_path}", file=sys.stderr)
    sys.exit(1)
if not os.path.exists(json_path):
    print(f"File not found: {json_path}", file=sys.stderr)
    sys.exit(1)

resolved_form_path = os.path.abspath(form_path)
support_guard.assert_edit_allowed(resolved_form_path, "editable")
xml_parser = etree.XMLParser(remove_blank_text=False)
try:
    tree = etree.parse(resolved_form_path, xml_parser)
except etree.XMLSyntaxError as e:
    print(f"[ERROR] XML parse error: {e}")
    sys.exit(1)

root = tree.getroot()

# ── 2. Load JSON ────────────────────────────────────────────

with open(json_path, "r", encoding="utf-8-sig") as f:
    defn = json.load(f)

# ── 3. Form name + header ───────────────────────────────────

form_name = os.path.splitext(os.path.basename(form_path))[0]
parent_dir = os.path.dirname(resolved_form_path)
if parent_dir:
    ext_dir = os.path.basename(parent_dir)
    if ext_dir == "Ext":
        form_dir = os.path.dirname(parent_dir)
        if form_dir:
            form_name = os.path.basename(form_dir)

print(f"=== form-edit: {form_name} ===")
print()

# ── 4. Scan max IDs per pool ────────────────────────────────

next_elem_id = 0
next_attr_id = 0
next_cmd_id = 0


def _scan_id(node, attr="id"):
    val = node.get(attr)
    if val and val != "-1":
        try:
            return int(val)
        except ValueError:
            pass
    return -1


# Scan element IDs
root_ci = root.find("f:ChildItems", NS)
if root_ci is not None:
    for elem in root_ci.iter():
        v = _scan_id(elem)
        if v > next_elem_id:
            next_elem_id = v

acb = root.find("f:AutoCommandBar", NS)
if acb is not None:
    v = _scan_id(acb)
    if v > next_elem_id:
        next_elem_id = v

# Scan attribute IDs (including column IDs - same pool)
for attr_el in root.findall("f:Attributes/f:Attribute", NS):
    v = _scan_id(attr_el)
    if v > next_attr_id:
        next_attr_id = v
    for col_el in attr_el.findall("f:Columns/f:Column", NS):
        v = _scan_id(col_el)
        if v > next_attr_id:
            next_attr_id = v

# Scan command IDs
for cmd_el in root.findall("f:Commands/f:Command", NS):
    v = _scan_id(cmd_el)
    if v > next_cmd_id:
        next_cmd_id = v

next_elem_id += 1
next_attr_id += 1
next_cmd_id += 1

# --- 4b. Auto-detect extension mode (BaseForm present) ---
is_extension = False
base_form = root.find("f:BaseForm", NS)
if base_form is not None:
    is_extension = True
    if next_attr_id < 1000000:
        next_attr_id = 1000000
    if next_cmd_id < 1000000:
        next_cmd_id = 1000000
    if next_elem_id < 1000000:
        next_elem_id = 1000000

# Extension name prefix (canon Get-ExtensionNamePrefix) and the form format, used by the
# event names, the catalog version checks and the stubs.
_ext_prefix = (_form_emit_bridge.extension_name_prefix(resolved_form_path) or "") if is_extension else ""
_format_version = _form_emit_bridge.format_version(root, resolved_form_path)
_preexisting_handlers = {id(n) for n in root.iter()
                         if isinstance(n.tag, str) and local_name(n) in ("Event", "Action")}


# ── 4c. Remove elements and commands ────────────────────────
# Local: "removeElements" / "removeCommands" take names. The whole plan is checked
# before anything changes: a name that is not in the form, a command that an element
# left in the form still names, or an element that another one still refers to stops
# the run with nothing written. Handlers in Module.bsl are left to the caller.

removed_elems = []
removed_cmds = []
removal_notes = []


def _find_form_element(name):
    for section in (root.find("f:AutoCommandBar", NS), root.find("f:ChildItems", NS)):
        if section is None:
            continue
        for node in section.iter():
            if not isinstance(node.tag, str) or node.get("name") != name:
                continue
            parent = node.getparent()
            if parent is not None and local_name(parent) == "ChildItems":
                return node
    return None


def _inside(node, subtrees):
    while node is not None:
        if any(node is s for s in subtrees):
            return True
        node = node.getparent()
    return False


def _detach(node):
    """Remove *node*; the whitespace that followed it goes to the node before it (or to
    the parent's text), so the next tag and the closing tag keep their lines."""
    parent = node.getparent()
    prev = node.getprevious()
    if prev is not None:
        prev.tail = node.tail
    else:
        parent.text = node.tail
    parent.remove(node)
    return parent


def _drop_if_empty(container):
    # A ChildItems or Commands section left without children is dropped: the
    # designer writes no empty section of these kinds.
    if container is not None and len(container) == 0 and local_name(container) in ("ChildItems", "Commands"):
        owner = _detach(container)
        # An owner left with nothing inside (a command bar without buttons) closes itself.
        if len(owner) == 0 and not (owner.text or "").strip():
            owner.text = None


remove_elem_names = [str(n) for n in (defn.get("removeElements") or [])]
remove_cmd_names = [str(n) for n in (defn.get("removeCommands") or [])]
# Canonical v1.60 spelling: remove operations live inside the elements list. They run
# before the additions, exactly like removeElements (whole plan checked, nothing written).
element_ops = defn.get("elements") or []
if not isinstance(element_ops, list):
    print("[ERROR] elements: ожидается список операций", file=sys.stderr)
    sys.exit(1)
element_additions = []
for op_index, op in enumerate(element_ops):
    if isinstance(op, dict) and "remove" in op:
        extra = set(op) - {"remove"}
        if extra:
            print(f"[ERROR] elements[{op_index}] remove: лишние ключи {sorted(extra)}", file=sys.stderr)
            sys.exit(1)
        values = op.get("remove")
        for name in (values if isinstance(values, list) else [values]):
            if name:
                remove_elem_names.append(str(name))
    else:
        element_additions.append(op)

if remove_elem_names or remove_cmd_names:
    elem_nodes = []
    for name in remove_elem_names:
        node = _find_form_element(name)
        if node is None:
            print(f"[ERROR] removeElements: element '{name}' not found in the form", file=sys.stderr)
            sys.exit(1)
        elem_nodes.append(node)

    cmd_nodes = []
    for name in remove_cmd_names:
        node = None
        for cmd_el in root.findall("f:Commands/f:Command", NS):
            if cmd_el.get("name") == name:
                node = cmd_el
                break
        if node is None:
            print(f"[ERROR] removeCommands: command '{name}' not found in the form", file=sys.stderr)
            sys.exit(1)
        cmd_nodes.append(node)

    removed_subtrees = elem_nodes + cmd_nodes
    for name in remove_cmd_names:
        ref = f"Form.Command.{name}"
        for node in root.iter(f"{{{FORM_NS}}}CommandName"):
            if (node.text or "").strip() == ref and not _inside(node, removed_subtrees):
                holder = node.getparent().get("name")
                print(f"[ERROR] removeCommands: '{name}' is still used by element '{holder}'"
                      " -- remove that element too", file=sys.stderr)
                sys.exit(1)
    for name in remove_elem_names:
        for node in root.iter():
            if not isinstance(node.tag, str) or _inside(node, removed_subtrees):
                continue
            text = (node.text or "").strip()
            if (local_name(node) == "Item" and text == name) or text.startswith(f"Items.{name}."):
                print(f"[ERROR] removeElements: '{name}' is still referred to by {local_name(node)}"
                      f" '{text}'", file=sys.stderr)
                sys.exit(1)

    for node in elem_nodes:
        name = node.get("name")
        handlers = [e.text for e in node.findall("f:Events/f:Event", NS) if e.text]
        _drop_if_empty(_detach(node))
        removed_elems.append(f"  - [{local_name(node)}] {name}")
        for h in handlers:
            removal_notes.append(f"  handler {h} of {name} stays in Module.bsl")
    for node in cmd_nodes:
        name = node.get("name")
        action = node.find("f:Action", NS)
        _drop_if_empty(_detach(node))
        removed_cmds.append(f"  - {name}")
        if action is not None and action.text:
            removal_notes.append(f"  handler {action.text} of command {name} stays in Module.bsl")
    root_ci = root.find("f:ChildItems", NS)



# ── 4d. Section operations: set / rename / remove (F2a, form-edit.ps1 v1.60) ──
# The DSL is the canon one: an operation object inside "attributes" / "commands" /
# "parameters" carries exactly one of `set` (name or list), `rename` + `to`
# (+ optional `renameInModule`, which needs the Module.bsl rewrite of F3 and is
# refused for now) or `remove`. A plain object is an addition and is left to the
# existing add paths. Nothing is written until every operation has been checked.

SECTION_TAGS = {"attributes": ("Attributes", "Attribute"),
                "commands": ("Commands", "Command"),
                "parameters": ("Parameters", "Parameter")}

ATTR_SET_KEYS = {
    "title": "Title", "type": "Type", "view": "View", "edit": "Edit",
    "savedData": "SavedData", "save": "Save", "fillCheck": "FillCheck",
    "fillChecking": "FillCheck", "useAlways": "UseAlways",
    "functionalOptions": "FunctionalOptions",
    "valueType": "Settings", "typeDescription": "Settings", "описаниеТипов": "Settings",
    "типЗначений": "Settings", "planner": "Settings", "chart": "Settings",
    "settings": "Settings",
}
# Dynamic-list settings keys -> tags they write (PS dlKeyTags) and the user-settings parts.
DL_KEY_TAGS = {
    "query": ("ManualQuery", "QueryText"), "manualQuery": ("ManualQuery",),
    "dynamicDataRead": ("DynamicDataRead",), "autoFillAvailableFields": ("AutoFillAvailableFields",),
    "fields": ("Field",), "calculatedFields": ("CalculatedField",),
    "parameters": ("Parameter",), "keyType": ("KeyType",), "keyFields": ("KeyField",),
    "mainTable": ("MainTable",), "getInvisibleFieldPresentations": ("GetInvisibleFieldPresentations",),
    "autoSaveUserSettings": ("AutoSaveUserSettings",), "listSettings": ("ListSettings",),
}
DL_LIST_PARTS = {"filter": "filter", "dataParameters": "dataParameters", "order": "order",
                 "conditionalAppearance": "conditionalAppearance"}
CMD_SET_KEYS = {
    "title": "Title", "tooltip": "ToolTip", "use": "Use", "shortcut": "Shortcut",
    "picture": "Picture", "loadTransparent": "Picture", "action": "Action",
    "actions": "Action", "callType": "Action", "functionalOptions": "FunctionalOptions",
    "representation": "Representation", "modifiesSavedData": "ModifiesSavedData",
    "currentRowUse": "CurrentRowUse", "table": "AssociatedTableElementId",
    "associatedTableElementId": "AssociatedTableElementId",
}
PARAM_SET_KEYS = {"type": "Type", "key": "KeyParameter"}
COL_SET_KEYS = {"title": "Title", "type": "Type", "fillCheck": "FillCheck",
                "fillChecking": "FillCheck", "functionalOptions": "FunctionalOptions",
                "view": "View", "edit": "Edit"}
COL_CHILD_ORDER = ["Title", "Type", "FillCheck", "FunctionalOptions", "View", "Edit"]
# Child order of a section node, as the compiler emits it (these nodes are not in
# form-compile's CHILD_TAG_ORDER, which covers form elements only).
SECTION_CHILD_ORDER = {
    "Attribute": ["Title", "Type", "MainAttribute", "SavedData", "FillCheck",
                  "UseAlways", "FunctionalOptions", "View", "Edit"],
    "Command": ["Title", "ToolTip", "Use", "Shortcut", "Picture", "Action",
                "FunctionalOptions", "Representation", "ModifiesSavedData",
                "CurrentRowUse", "AssociatedTableElementId"],
    "Parameter": ["Type", "KeyParameter"],
}

section_changes = []
section_warnings = []
pending_renames = []


def _section_node(tag):
    return root.find("f:" + tag, NS)


def _section_item(section_tag, item_tag, name):
    section = _section_node(section_tag)
    if section is None:
        return None
    for node in section.findall("f:" + item_tag, NS):
        if node.get("name") == name:
            return node
    return None


def _ensure_section(section_tag):
    section = _section_node(section_tag)
    if section is not None:
        return section
    section = etree.Element(f"{{{FORM_NS}}}{section_tag}")
    order = ["ChildItems", "Attributes", "Commands", "Parameters", "CommandInterface"]
    prev = None
    for tag in order[:order.index(section_tag)]:
        found = _section_node(tag)
        if found is not None:
            prev = found
    insert_root_section(section, prev)
    return section


def _is_borrowed(name, section_tag):
    base = root.find("f:BaseForm", NS)
    if base is None:
        return False
    item_tag = SECTION_TAGS[section_tag][1]
    for node in base.iter():
        if not isinstance(node.tag, str):
            continue
        if local_name(node) == item_tag and node.get("name") == name:
            return True
    return False


def _module_path():
    return os.path.join(os.path.dirname(resolved_form_path), "Form", "Module.bsl")


def _module_ref_lines(name):
    """Module lines that still mention *name* (the scanner reports, it never rewrites here)."""
    return [line for _number, line in module_reference_lines(name, "attribute")]


def _rename_path_text(text, old, new):
    prefix = ""
    value = text
    if value.startswith("~"):
        prefix, value = "~", value[1:]
    if value.lower() == old.lower():
        return prefix + new
    if value.lower().startswith(old.lower() + "."):
        return prefix + new + value[len(old):]
    return None


def _rename_attr_paths(old, new, attr_node):
    hits = {}
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        if local_name(node).endswith("DataPath") and len(node) == 0:
            text = (node.text or "").strip()
            renamed = _rename_path_text(text, old, new)
            if renamed is not None:
                node.text = renamed
                hits[local_name(node)] = hits.get(local_name(node), 0) + 1
    for section in root.iter():
        if not isinstance(section.tag, str) or local_name(section) != "ConditionalAppearance":
            continue
        for node in section.iter():
            if not isinstance(node.tag, str) or local_name(node) not in ("left", "right"):
                continue
            if not _attr(node, "type", NS_XSI).endswith(":Field"):
                continue
            renamed = _rename_path_text((node.text or "").strip(), old, new)
            if renamed is not None:
                node.text = renamed
                hits["ConditionalAppearance"] = hits.get("ConditionalAppearance", 0) + 1
    ci = _section_node("CommandInterface")
    if ci is not None:
        for item in ci.iter():
            if not isinstance(item.tag, str) or local_name(item) != "Attribute":
                continue
            renamed = _rename_path_text((item.text or "").strip(), old, new)
            if renamed is not None:
                item.text = renamed
                hits["CommandInterface"] = hits.get("CommandInterface", 0) + 1
    for tag in ("Save", "UseAlways"):
        holder = attr_node.find("f:" + tag, NS)
        if holder is None:
            continue
        for field in holder.findall("f:Field", NS):
            renamed = _rename_path_text((field.text or "").strip(), old, new)
            if renamed is not None:
                field.text = renamed
                hits[tag] = hits.get(tag, 0) + 1
    return hits


def _update_auto_title(node, old, new):
    title = node.find("f:Title", NS)
    if title is None:
        return False
    items = title.findall("v8:item", NS)
    if len(items) != 1:
        return False
    lang = items[0].find("v8:lang", NS)
    content = items[0].find("v8:content", NS)
    if lang is None or (lang.text or "") != "ru" or content is None:
        return False
    if (content.text or "") != _form_emit_bridge.title_from_name(old):
        return False
    content.text = _form_emit_bridge.title_from_name(new)
    return True


def _clone_bare(node):
    """Copy a probe node without its own namespace declarations.

    The probe is parsed standalone, so lxml keeps xmlns declarations on it. Inserted
    into the form they would be repeated on every node; the document root already
    declares them, so the copy must inherit instead."""
    clone = etree.Element(node.tag, attrib=dict(node.attrib))
    clone.text = node.text
    clone.tail = node.tail
    for child in node:
        if isinstance(child.tag, str):
            clone.append(_clone_bare(child))
        else:
            clone.append(copy.deepcopy(child))
    return clone


def _reindent(node, own_indent, tail):
    """Give a probe node the destination's indentation (its own whitespace is a probe's).

    The closing tag of *node* sits at ``own_indent``: the last child's tail carries
    that indentation, the other children carry ``own_indent + tab``."""
    kids = [c for c in node if isinstance(c.tag, str)]
    if kids:
        inner = own_indent + "\t"
        if (node.text or "").strip() == "":
            node.text = "\n" + inner
        for kid in kids:
            _reindent(kid, inner, "\n" + inner)
        kids[-1].tail = "\n" + own_indent
    elif node.text is not None and node.text.strip() == "":
        node.text = None
    node.tail = tail


def _replace_tags(target, probe, tags):
    for tag in tags:
        for old_node in target.findall("f:" + tag, NS):
            target.remove(old_node)
    if probe is None:
        return
    parent_tag = local_name(target)
    for child in list(probe):
        if not isinstance(child.tag, str) or local_name(child) not in tags:
            continue
        target.append(_clone_bare(child))
    children = [c for c in target if isinstance(c.tag, str)]
    order = SECTION_CHILD_ORDER.get(parent_tag, [])

    def rank(child):
        tag = local_name(child)
        return order.index(tag) if tag in order else len(order)

    for child in children:
        target.remove(child)
    for child in sorted(children, key=rank):
        target.append(child)
    target_indent = get_child_indent(target.getparent()) or "\t\t"
    _reindent(target, target_indent, target.tail)


def _attr(node, name, namespace):
    """Attribute in a namespace, keeping the '' default as the canon does."""
    return node.get("{%s}%s" % (namespace, name)) or ""


def _attr_kind(node):
    """Kind of a form attribute: table / dynlist / scalar (the PS Get-AttrKind rule)."""
    types = [(t.text or "").strip() for t in node.findall("f:Type/v8:Type", NS)]
    if len(types) == 1 and types[0] in ("v8:ValueTable", "v8:ValueTree"):
        return "table"
    if len(types) == 1 and types[0] == "cfg:DynamicList":
        return "dynlist"
    return "scalar"


DCS_SET_NS = "http://v8.1c.ru/8.1/data-composition-system/settings"


def _settings_node(attr):
    for node in attr.findall("f:Settings", NS):
        if _attr(node, "type", NS_XSI) == "DynamicList":
            return node
    return None


def _apply_dynlist_settings(node, value, ctx):
    """Canonical `settings` of a dynamic list: only the parts given are re-emitted."""
    name = node.get("name")
    if _attr_kind(node) != "dynlist":
        print(f"[ERROR] {ctx}: settings — настройки динамического списка, а '{name}' не "
              "динамический список", file=sys.stderr)
        sys.exit(1)
    if not isinstance(value, dict) or not value:
        print(f"[ERROR] {ctx}: settings — объект с меняемыми настройками, напр. "
              "{\"query\": \"…\"}", file=sys.stderr)
        sys.exit(1)
    allowed = set(DL_KEY_TAGS) | set(DL_LIST_PARTS)
    unknown = sorted(set(value) - allowed)
    if unknown:
        print(f"[ERROR] {ctx}: settings — неизвестный ключ '{unknown[0]}'; допустимы: "
              f"{', '.join(sorted(allowed))}", file=sys.stderr)
        sys.exit(1)
    parts = [k for k in value if k in DL_LIST_PARTS]
    if parts and "listSettings" in value:
        print(f"[ERROR] {ctx}: settings — listSettings целиком или {', '.join(parts)} по частям, "
              "не вместе", file=sys.stderr)
        sys.exit(1)
    target = _settings_node(node)
    if target is None:
        print(f"[ERROR] {ctx}: у '{name}' нет настроек динамического списка", file=sys.stderr)
        sys.exit(1)
    try:
        with_settings = _form_emit_bridge.section_probe(
            "attributes", {"name": name, "title": "", "settings": value})
        without_settings = _form_emit_bridge.section_probe(
            "attributes", {"name": name, "title": "", "settings": {"_": None}})
    except _form_emit_bridge.FormEmitterError as exc:
        print(f"[ERROR] {ctx}: {exc}", file=sys.stderr)
        sys.exit(1)
    probe_settings = with_settings.find("f:Settings", NS)
    base_settings = without_settings.find("f:Settings", NS)
    if probe_settings is None:
        print(f"[ERROR] {ctx}: эмиттер не построил Settings", file=sys.stderr)
        sys.exit(1)
    # No baseline means the probe writes every settings tag: the diff is the whole probe.
    diff = _probe_diff(base_settings, probe_settings) if base_settings is not None \
        else {"tags": [local_name(c) for c in probe_settings if isinstance(c.tag, str) and len(c) == 0],
              "attributes": [], "companions": [], "items": False}
    tags = []
    for key in value:
        for tag in DL_KEY_TAGS.get(key, ()):
            if tag not in tags:
                tags.append(tag)
    for tag in diff["tags"]:
        if tag != "ListSettings" or "listSettings" in value:
            if tag not in tags:
                tags.append(tag)
    order = _form_emit_bridge.section_child_order().get("Settings", [])
    for tag in tags:
        for old in target.findall("f:" + tag, NS):
            target.remove(old)
        for new in probe_settings.findall("f:" + tag, NS):
            target.append(_clone_bare(new))
    children = [c for c in target if isinstance(c.tag, str)]

    def rank(child):
        tag = local_name(child)
        return order.index(tag) if tag in order else len(order)

    for child in children:
        target.remove(child)
    seen = {}
    for child in sorted(children, key=rank):
        tag = local_name(child)
        seen[tag] = seen.get(tag, 0) + 1
        target.append(child)
    if parts:
        list_settings = target.find("f:ListSettings", NS)
        probe_list = probe_settings.find("f:ListSettings", NS)
        if list_settings is None or len(list_settings) == 0:
            for old in target.findall("f:ListSettings", NS):
                target.remove(old)
            if probe_list is not None:
                clone = _clone_bare(probe_list)
                target.append(clone)
                _reindent(clone, _container_child_indent(target), clone.tail)
            tags.append("ListSettings")
        elif probe_list is not None:
            indent = _container_child_indent(list_settings)
            for key in parts:
                dc_name = DL_LIST_PARTS[key]
                for old in list_settings.findall("{%s}%s" % (DCS_SET_NS, dc_name)):
                    list_settings.remove(old)
                for new in probe_list.findall("{%s}%s" % (DCS_SET_NS, dc_name)):
                    clone = _clone_bare(new)
                    _append_child(list_settings, clone)
                    _reindent(clone, indent, clone.tail)
                tags.append(f"ListSettings/{dc_name}")
    _reindent(target, _container_child_indent(target.getparent()), target.tail)
    shown = ", ".join(f"settings.{key}" for key in value)
    section_changes.append(f"  ~ {name}: {shown} → {', '.join(tags)}")


PROBE_LOCKED_TAGS = ("DataPath", "CommandName", "Type")


def format_set_value(value):
    """A DSL value as the canon prints it in the change log."""
    if value is None:
        return " сброшено"
    if isinstance(value, bool):
        return "=" + str(value).lower()
    if isinstance(value, (int, float, str)):
        return f"={value}"
    return "=" + json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def probe_diff_label(diff):
    """Labels of a probe diff (canon Get-ProbeDiffLabel), companions expanded."""
    parts = list(diff["tags"]) + [f"@{name}" for name in diff["attributes"]]
    for companion in diff["companions"]:
        parts.append(companion)
    return parts


def format_type_node(node):
    """Type of an attribute as the canon prints it: string(150), decimal(15,2), A | B."""
    if node is None:
        return "(no type)"
    types = node.findall("f:Type/v8:Type", NS) + node.findall("f:Type/v8:TypeSet", NS) \
        + node.findall("f:Type/v8:TypeId", NS)
    if not types:
        return "(no type)"
    parts = []
    for type_node in types:
        value = re.sub(r"^(cfg|v8|xs|d\d+p\d+):", "", (type_node.text or "").strip())
        if value == "string":
            length = node.find("f:Type/v8:StringQualifiers/v8:Length", NS)
            if length is not None and (length.text or "").strip() not in ("", "0"):
                value = f"string({length.text.strip()})"
        elif value == "decimal":
            digits = node.find("f:Type/v8:NumberQualifiers/v8:Digits", NS)
            fraction = node.find("f:Type/v8:NumberQualifiers/v8:FractionDigits", NS)
            if digits is not None:
                value = f"decimal({digits.text.strip()},{(fraction.text or '0').strip() if fraction is not None else '0'})"
        elif value == "dateTime":
            fractions = node.find("f:Type/v8:DateQualifiers/v8:DateFractions", NS)
            if fractions is not None:
                value = {"Date": "date", "Time": "time",
                         "DateTime": "dateTime"}.get((fractions.text or "").strip(), value)
        parts.append(value)
    return " | ".join(parts)


def format_module_refs(lines):
    """Module references grouped under a refusal (canon Format-ModuleRefs)."""
    return "\n".join(f"  {line}" for line in lines)


def applicable_set_keys(element_tag):
    """Keys of the table whose tag exists on this element type (canon Get-ApplicableSetKeys)."""
    keys = []
    for name, tag in ATTR_SET_KEYS.items():
        if name in ("hidden", "disabled"):
            continue
        if _form_emit_bridge.child_rank(element_tag, tag) >= 0:
            keys.append(name)
    if _form_emit_bridge.child_rank(element_tag, "Events") >= 0:
        keys.append("on")
    return keys


def _apply_section_set(node, props, kind, ctx):
    key_tags = {"attributes": ATTR_SET_KEYS, "commands": CMD_SET_KEYS, "parameters": PARAM_SET_KEYS}[kind]
    item_tag = SECTION_TAGS[kind][1]
    if kind == "attributes" and "settings" in props:
        _apply_dynlist_settings(node, props["settings"], ctx)
        props = {k: v for k, v in props.items() if k != "settings"}
        if not props:
            return
    for key in props:
        if key == "name":
            print(f"[ERROR] {ctx}: имя через set не меняется — переименование: узла rename/to", file=sys.stderr)
            sys.exit(1)
        if key not in key_tags:
            print(f"[ERROR] {ctx}: неизвестный ключ '{key}'; допустимы: "
                  f"{', '.join(sorted(key_tags))}", file=sys.stderr)
            sys.exit(1)
        if kind == "attributes" and key in ("columns", "additionalColumns"):
            print(f"[ERROR] {ctx}: колонки задаются путём: {{ \"name\": \"{node.get('name')}.Колонка\", "
                  "… }} — добавить, set — изменить, remove — удалить", file=sys.stderr)
            sys.exit(1)
        if kind == "attributes" and key == "main":
            print(f"[ERROR] {ctx}: основной реквизит через set не назначается", file=sys.stderr)
            sys.exit(1)
        if kind == "attributes" and key_tags[key] == "Settings" and _attr_kind(node) == "dynlist":
            print(f"[ERROR] {ctx}: '{key}' к динамическому списку не применимо — его настройки "
                  "меняет settings", file=sys.stderr)
            sys.exit(1)
    if kind == "attributes":
        if (node.find("f:MainAttribute", NS) is not None
                and (node.find("f:MainAttribute", NS).text or "").strip() == "true"):
            if "type" in props:
                print(f"[ERROR] {ctx}: тип основного реквизита не меняется", file=sys.stderr)
                sys.exit(1)
        if "type" in props:
            before_kind = _attr_kind(node)
            try:
                type_probe = _form_emit_bridge.section_probe(
                    "attributes", {"name": node.get("name"), "title": "", "type": props["type"]},
                    version=_form_emit_bridge.format_version(root, resolved_form_path))
            except _form_emit_bridge.FormEmitterError as exc:
                print(f"[ERROR] {ctx}: {exc}", file=sys.stderr)
                sys.exit(1)
            after_kind = _attr_kind(type_probe)
            if after_kind != before_kind:
                what = {"table": "таблица значений/дерево", "dynlist": "динамический список",
                        "scalar": "значение"}
                print(f"[ERROR] {ctx}: тип меняет вид реквизита "
                      f"({what.get(before_kind, before_kind)} → {what.get(after_kind, after_kind)}) — "
                      "колонки, настройки и привязанные элементы не переносятся; такой реквизит "
                      "удаляют и добавляют заново", file=sys.stderr)
                sys.exit(1)
    spec = {"name": node.get("name")}
    spec.update(props)
    if kind == "attributes" and "title" not in props:
        spec["title"] = ""   # probe without an auto title, as the canon does
    try:
        probe = _form_emit_bridge.section_probe(
            kind, spec, version=_form_emit_bridge.format_version(root, resolved_form_path),
            ext_prefix=_form_emit_bridge.extension_name_prefix(resolved_form_path),
            definition=defn)
    except _form_emit_bridge.FormEmitterError as exc:
        print(f"[ERROR] {ctx}: {exc}", file=sys.stderr)
        sys.exit(1)
    tags = []
    for key in props:
        tag = key_tags[key]
        if tag not in tags:
            tags.append(tag)
    before_type = format_type_node(node)
    _replace_tags(node, probe, tags)
    if "type" in props:
        section_changes.append(f"  ~ {ctx}: type {before_type} → {format_type_node(node)}")
    if any(key != "type" for key in props):
        shown = ", ".join(f"{k}{format_set_value(props[k])}" for k in props if k != "type")
        section_changes.append(f"  ~ {ctx}: {shown}")


def _rename_args(op, section, idx):
    ctx = f"{section}[{idx}] rename '{op.get('rename')}'"
    extra = set(op) - {"rename", "to", "renameInModule"}
    if extra:
        print(f"[ERROR] {ctx}: лишние ключи {sorted(extra)}", file=sys.stderr)
        sys.exit(1)
    new = str(op.get("to") or "")
    if not new:
        print(f"[ERROR] {ctx}: укажи новое имя — to", file=sys.stderr)
        sys.exit(1)
    if not re.match(r"^[^\W\d]\w*$", new, re.UNICODE):
        print(f"[ERROR] {ctx}: '{new}' — не имя: буквы, цифры и _, первая не цифра", file=sys.stderr)
        sys.exit(1)
    in_module = False
    if "renameInModule" in op:
        in_module = op["renameInModule"] not in (False, None, 0, "false", "False", "")
    return ctx, str(op.get("rename") or ""), new, in_module


def _do_section_rename(kind, op, idx):
    section, item_tag = SECTION_TAGS[kind]
    ctx, old, new, in_module = _rename_args(op, section, idx)
    node = _section_item(section, item_tag, old)
    if node is None:
        print(f"[ERROR] {ctx}: элемент '{old}' не найден в форме", file=sys.stderr)
        sys.exit(1)
    old = node.get("name")
    if _is_borrowed(old, section):
        print(f"[ERROR] {ctx}: '{old}' заимствован — имя задаёт исходная форма", file=sys.stderr)
        sys.exit(1)
    if kind == "attributes" and (node.find("f:MainAttribute", NS) is not None
                                 and (node.find("f:MainAttribute", NS).text or "").strip() == "true"):
        print(f"[ERROR] {ctx}: основной реквизит не переименовывается", file=sys.stderr)
        sys.exit(1)
    duplicate = _section_item(section, item_tag, new)
    if duplicate is not None and duplicate is not node:
        print(f"[ERROR] {ctx}: '{new}' уже есть в форме", file=sys.stderr)
        sys.exit(1)
    hits = {}
    if kind == "attributes":
        hits = _rename_attr_paths(old, new, node)
    elif kind == "commands":
        for scope in root.iter():
            if not isinstance(scope.tag, str):
                continue
            for ref in scope.iter():
                if isinstance(ref.tag, str) and local_name(ref) == "CommandName" \
                        and (ref.text or "").strip() == f"Form.Command.{old}":
                    ref.text = f"Form.Command.{new}"
                    hits["CommandName"] = hits.get("CommandName", 0) + 1
        ci = _section_node("CommandInterface")
        if ci is not None:
            for ref in ci.iter():
                if isinstance(ref.tag, str) and local_name(ref) == "Command" \
                        and (ref.text or "").strip() == f"Form.Command.{old}":
                    ref.text = f"Form.Command.{new}"
                    hits["CommandInterface"] = hits.get("CommandInterface", 0) + 1
    node.set("name", new)
    titled = _update_auto_title(node, old, new)
    refs = ", ".join(f"{k} ×{v}" for k, v in hits.items()) or "ссылок в форме нет"
    section_changes.append(f"  ~ {section[:-1]} {old} → {new}: {refs}"
                           + ("; заголовок из имени обновлён" if titled else ""))
    # The module rewrite is planned here and applied after every check, together with Form.xml.
    if kind == "attributes":
        section_warnings.extend(attribute_collision_warnings(new))
    pending_renames.append((old, new, {"attributes": "attribute", "commands": "command",
                                       "parameters": "parameter"}[kind], in_module))


def _form_refs_to_attribute(name):
    users = []

    def is_path(text):
        return text.lower() == name.lower() or text.lower().startswith(name.lower() + ".")

    for node in root.iter():
        if not isinstance(node.tag, str) or not local_name(node).endswith("DataPath"):
            continue
        text = (node.text or "").strip()
        if is_path(text):
            holder = node.getparent()
            while holder is not None and not holder.get("name"):
                holder = holder.getparent()
            users.append(f"{holder.get('name') if holder is not None else '?'} ({local_name(node)})")
    for section in root.iter():
        if not isinstance(section.tag, str) or local_name(section) != "ConditionalAppearance":
            continue
        for node in section.iter():
            if isinstance(node.tag, str) and local_name(node) in ("left", "right") \
                    and _attr(node, "type", NS_XSI).endswith(":Field") \
                    and is_path((node.text or "").strip()):
                users.append(f"условное оформление ({node.text.strip()})")
    ci = _section_node("CommandInterface")
    if ci is not None:
        for item in ci.iter():
            if isinstance(item.tag, str) and local_name(item) == "Attribute":
                text = (item.text or "").strip().lstrip("~")
                if is_path(text):
                    users.append(f"командный интерфейс ({item.text.strip()})")
    return users


def _remove_section_item(kind, op, idx):
    section, item_tag = SECTION_TAGS[kind]
    ctx = f"{section}[{idx}] remove"
    if set(op) != {"remove"}:
        print(f"[ERROR] {ctx}: допустим только ключ remove", file=sys.stderr)
        sys.exit(1)
    name = str(op.get("remove") or "")
    node = _section_item(section, item_tag, name)
    if node is None:
        print(f"[ERROR] {ctx}: '{name}' не найден в форме", file=sys.stderr)
        sys.exit(1)
    name = node.get("name")
    if _is_borrowed(name, section):
        print(f"[ERROR] {ctx}: '{name}' заимствован — платформа не даёт удалять его в расширении",
              file=sys.stderr)
        sys.exit(1)
    if kind == "attributes":
        main = node.find("f:MainAttribute", NS)
        if main is not None and (main.text or "").strip() == "true":
            print(f"[ERROR] {ctx}: '{name}' — основной реквизит формы, он не удаляется", file=sys.stderr)
            sys.exit(1)
    module_refs = _module_ref_lines(name)
    if module_refs:
        print(f"[ERROR] {ctx}: к '{name}' обращается модуль формы — сначала уберите обращения "
              f"из кода:\n{format_module_refs(module_refs)}", file=sys.stderr)
        sys.exit(1)
    if kind == "attributes":
        users = _form_refs_to_attribute(name)
        if users:
            print(f"[ERROR] {ctx}: к реквизиту '{name}' привязаны: {'; '.join(sorted(set(users)))} — "
                  "удалите или перепривяжите их раньше", file=sys.stderr)
            sys.exit(1)
    if kind == "commands":
        command_ref = f"Form.Command.{name}"
        buttons = []
        for candidate in root.iter():
            if isinstance(candidate.tag, str) and local_name(candidate) == "CommandName" \
                    and (candidate.text or "").strip() == command_ref:
                holder = candidate.getparent()
                while holder is not None and local_name(holder) != "ChildItems":
                    holder = holder.getparent()
                owner = candidate.getparent()
                while owner is not None and not owner.get("name"):
                    owner = owner.getparent()
                if owner is not None:
                    buttons.append(owner)
        for button in buttons:
            _drop_if_empty(_detach(button))
            section_changes.append(f"  - кнопка удалённой команды {name}: {button.get('name')}")
        ci = _section_node("CommandInterface")
        if ci is not None:
            for item in list(ci.iter()):
                if isinstance(item.tag, str) and local_name(item) == "Command" \
                        and (item.text or "").strip() == command_ref:
                    holder = item.getparent()
                    while holder is not None and local_name(holder) != "Item":
                        holder = holder.getparent()
                    if holder is not None:
                        _drop_if_empty(_detach(holder))
    if kind == "parameters":
        for use in root.iter():
            if not isinstance(use.tag, str):
                continue
            if local_name(use) in ("parameter", "Parameter") and (use.text or "").strip() == name:
                print(f"[ERROR] {ctx}: параметр '{name}' ещё используется формой", file=sys.stderr)
                sys.exit(1)
    _drop_if_empty(_detach(node))
    section_changes.append(f"  - {section[:-1]} {name}")


def object_tabular_sections():
    """Tabular sections of the form owner from its description (`<Object>.xml`), or None."""
    directory = os.path.dirname(resolved_form_path)
    for _ in range(3):
        directory = os.path.dirname(directory)
        if not directory:
            return None
    path = directory + ".xml"
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8-sig", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return None
    return re.findall(r'<TabularSection uuid="[^"]*">[\s\S]*?<Properties>\s*<Name>([^<]+)</Name>',
                      text)


def _column_type_is_table(column):
    types = [(t.text or "").strip() for t in column.findall("f:Type/v8:Type", NS)]
    return len(types) == 1 and types[0] in ("v8:ValueTable", "v8:ValueTree")


def _resolve_column(path, ctx, create=False):
    """Resolve a column path: own column of a table attribute or a nested additional one."""
    segments = str(path).split(".")
    if len(segments) < 2 or any(not seg for seg in segments):
        print(f"[ERROR] {ctx}: путь колонки — Таблица.Колонка или Объект.ТабличнаяЧасть.Колонка",
              file=sys.stderr)
        sys.exit(1)
    attr = _section_item("Attributes", "Attribute", segments[0])
    if attr is None:
        print(f"[ERROR] {ctx}: реквизит '{segments[0]}' не найден в форме", file=sys.stderr)
        sys.exit(1)
    attr_name = attr.get("name")
    col_name = segments[-1]
    columns = attr.find("f:Columns", NS)
    kind = _attr_kind(attr)
    if len(segments) == 2:
        if kind != "table":
            print(f"[ERROR] {ctx}: у '{attr_name}' нет своих колонок; доп. колонка табличной части — "
                  f"путь {attr_name}.ТабличнаяЧасть.Колонка", file=sys.stderr)
            sys.exit(1)
        container = columns
        table = None
    else:
        table = ".".join(segments[:-1])
        if kind != "table":
            # Additional column of an object tabular section: the owner must be the main
            # attribute and the path exactly Объект.ТабличнаяЧасть.Колонка (canon).
            main = attr.find("f:MainAttribute", NS)
            if main is None or (main.text or "").strip() != "true":
                print(f"[ERROR] {ctx}: доп. колонка табличной части — только у реквизита-объекта "
                      "формы (путь Объект.ТабличнаяЧасть.Колонка)", file=sys.stderr)
                sys.exit(1)
            if len(segments) != 3:
                print(f"[ERROR] {ctx}: путь доп. колонки — Объект.ТабличнаяЧасть.Колонка",
                      file=sys.stderr)
                sys.exit(1)
            sections = object_tabular_sections()
            if sections is not None and segments[1] not in sections:
                available = f"; есть: {', '.join(sections)}" if sections else ""
                print(f"[ERROR] {ctx}: у объекта нет табличной части '{segments[1]}'{available}",
                      file=sys.stderr)
                sys.exit(1)
            container = None
            if columns is not None:
                container = next((g for g in columns.findall("f:AdditionalColumns", NS)
                                  if g.get("table") == table), None)
            if container is None and create:
                _ensure_additional_group(attr, columns, table, ctx)
                columns = attr.find("f:Columns", NS)
                container = next((g for g in columns.findall("f:AdditionalColumns", NS)
                                  if g.get("table") == table), None)
            return {"attr": attr, "columns": columns, "container": container, "table": table,
                    "name": col_name, "column": next((c for c in (container or [])
                                                      if isinstance(c.tag, str)
                                                      and c.get("name") == col_name), None),
                    "segments": segments}
        # Each level of the path must be a column-table of the level above it.
        level = columns
        for depth in range(1, len(segments) - 1):
            prefix = ".".join(segments[:depth])
            if depth > 1:
                level = None
                if columns is not None:
                    level = next((g for g in columns.findall("f:AdditionalColumns", NS)
                                  if g.get("table") == prefix), None)
                if level is None:
                    if create:
                        _ensure_additional_group(attr, columns, prefix, ctx)
                        columns = attr.find("f:Columns", NS)
                        level = next((g for g in columns.findall("f:AdditionalColumns", NS)
                                      if g.get("table") == prefix), None)
                    if level is None:
                        print(f"[ERROR] {ctx}: вложенной таблицы '{prefix}' в форме нет — сначала "
                              "добавь её колонки", file=sys.stderr)
                        sys.exit(1)
            owner = None
            if level is not None:
                owner = next((c for c in level.findall("f:Column", NS)
                              if c.get("name") == segments[depth]), None)
            if owner is None:
                print(f"[ERROR] {ctx}: у '{prefix}' нет колонки '{segments[depth]}' — путь "
                      "вложенной таблицы идёт от колонки реквизита", file=sys.stderr)
                sys.exit(1)
            if not _column_type_is_table(owner):
                print(f"[ERROR] {ctx}: колонка '{prefix}.{segments[depth]}' — не таблица значений, "
                      "вложенных колонок у неё нет", file=sys.stderr)
                sys.exit(1)
        container = None
        if columns is not None:
            container = next((g for g in columns.findall("f:AdditionalColumns", NS)
                              if g.get("table") == table), None)
        if container is None and create:
            _ensure_additional_group(attr, columns, table, ctx)
            columns = attr.find("f:Columns", NS)
            container = next((g for g in columns.findall("f:AdditionalColumns", NS)
                              if g.get("table") == table), None)
    column = None
    if container is not None:
        column = next((c for c in container.findall("f:Column", NS) if c.get("name") == col_name), None)
    return {"attr": attr, "columns": columns, "container": container, "table": table,
            "name": col_name, "column": column, "segments": segments}


def _ensure_additional_group(attr, columns, table, ctx):
    if columns is None:
        columns = etree.Element(f"{{{FORM_NS}}}Columns")
        attr.append(columns)
    group = next((g for g in columns.findall("f:AdditionalColumns", NS)
                  if g.get("table") == table), None)
    if group is not None:
        return
    group = etree.Element(f"{{{FORM_NS}}}AdditionalColumns")
    group.set("table", table)
    indent = _append_child(columns, group)
    _reindent(group, indent, group.tail)


def _tail_tabs(text):
    match = re.search(r"\n(\t+)$", text or "")
    return match.group(1) if match else None


def _own_indent(node):
    """Indentation of *node*'s own opening line."""
    parent = node.getparent()
    if parent is None:
        return ""
    return _container_child_indent(parent)


def _closing_indent(container):
    """Indentation of *container*'s closing tag (aligned with its opening line)."""
    children = [c for c in container if isinstance(c.tag, str)]
    if children:
        tabs = _tail_tabs(children[-1].tail)
        if tabs:
            return tabs
    tabs = _tail_tabs(container.text)
    if tabs:
        return tabs
    return _own_indent(container)


def _container_child_indent(container):
    """Indentation of *container*'s children: one tab further in than its closing tag."""
    return _closing_indent(container) + "\t"


def _append_child(container, node, indent=None):
    """Append *node* as the last child, keeping every line on its own indentation."""
    own = indent or _container_child_indent(container)
    closing = _closing_indent(container)
    children = [c for c in container if isinstance(c.tag, str)]
    if children:
        children[-1].tail = "\n" + own
    elif (container.text or "").strip() == "":
        container.text = "\n" + own
    container.append(node)
    node.tail = "\n" + closing
    return own


def _column_id(attr):
    best = 0
    for node in attr.iter():
        if isinstance(node.tag, str) and local_name(node) == "Column":
            try:
                best = max(best, int(node.get("id") or 0))
            except ValueError:
                pass
    return best + 1


def _add_column(op, idx):
    ctx = f"attributes[{idx}] '{op.get('name')}'"
    props = {k: v for k, v in op.items() if k != "name"}
    unknown = set(props) - set(COL_SET_KEYS)
    if unknown:
        print(f"[ERROR] {ctx}: неизвестные ключи {sorted(unknown)}; допустимы: "
              f"{', '.join(sorted(COL_SET_KEYS))}", file=sys.stderr)
        sys.exit(1)
    if not props.get("type"):
        print(f"[ERROR] {ctx}: укажи тип колонки (type)", file=sys.stderr)
        sys.exit(1)
    resolved = _resolve_column(op.get("name"), ctx, create=True)
    if resolved["column"] is not None:
        print(f"[ERROR] {ctx}: колонка уже есть; изменить: {{ \"set\": \"{op.get('name')}\", … }}",
              file=sys.stderr)
        sys.exit(1)
    attr = resolved["attr"]
    if _is_borrowed(attr.get("name"), "attributes"):
        print(f"[ERROR] {ctx}: заимствованный реквизит — его колонки задаёт исходная форма",
              file=sys.stderr)
        sys.exit(1)
    if resolved["columns"] is None:
        resolved["columns"] = etree.Element(f"{{{FORM_NS}}}Columns")
        attr.append(resolved["columns"])
        resolved["columns"].tail = "\n" + (get_child_indent(attr) or "\t\t")
    container = resolved["container"]
    if container is None and resolved["table"]:
        container = etree.Element(f"{{{FORM_NS}}}AdditionalColumns")
        container.set("table", resolved["table"])
        resolved["columns"].append(container)
    if container is None:
        container = resolved["columns"]
    spec = {"name": resolved["name"]}
    spec.update(props)
    try:
        probe = _form_emit_bridge.column_probe(spec, attr.get("name"))
    except _form_emit_bridge.FormEmitterError as exc:
        print(f"[ERROR] {ctx}: {exc}", file=sys.stderr)
        sys.exit(1)
    probe = _clone_bare(probe)
    probe.set("id", str(_column_id(attr)))
    indent = _append_child(container, probe)
    _reindent(probe, indent, probe.tail)
    section_changes.append(f"  + {op.get('name')}: колонка добавлена")


def _apply_column_set(path, props, ctx):
    resolved = _resolve_column(path, ctx)
    if resolved["column"] is None:
        print(f"[ERROR] {ctx}: колонка не найдена", file=sys.stderr)
        sys.exit(1)
    if _is_borrowed(resolved["attr"].get("name"), "attributes"):
        print(f"[ERROR] {ctx}: колонка заимствованного реквизита — её свойства задаёт исходная форма",
              file=sys.stderr)
        sys.exit(1)
    for key in props:
        if key not in COL_SET_KEYS:
            print(f"[ERROR] {ctx}: неизвестный ключ '{key}'; допустимы: "
                  f"{', '.join(sorted(COL_SET_KEYS))}", file=sys.stderr)
            sys.exit(1)
    if "type" in props and not props["type"]:
        print(f"[ERROR] {ctx}: тип обязателен — укажи новый", file=sys.stderr)
        sys.exit(1)
    spec = {"name": resolved["name"]}
    spec.update(props)
    try:
        probe = _form_emit_bridge.column_probe(spec, resolved["attr"].get("name"))
    except _form_emit_bridge.FormEmitterError as exc:
        print(f"[ERROR] {ctx}: {exc}", file=sys.stderr)
        sys.exit(1)
    tags = []
    for key in props:
        tag = COL_SET_KEYS[key]
        if tag not in tags:
            tags.append(tag)
    target = resolved["column"]
    for tag in tags:
        for old_node in target.findall("f:" + tag, NS):
            target.remove(old_node)
    children = [c for c in probe if isinstance(c.tag, str)]
    for child in children:
        if local_name(child) in tags:
            target.append(_clone_bare(child))
    order = COL_CHILD_ORDER

    def rank(child):
        tag = local_name(child)
        return order.index(tag) if tag in order else len(order)

    for child in sorted([c for c in target if isinstance(c.tag, str)], key=rank):
        target.remove(child)
        target.append(child)
    indent = _container_child_indent(resolved["container"] if resolved["container"] is not None
                                     else resolved["columns"])
    _reindent(target, indent, target.tail)
    section_changes.append(f"  ~ {path}: " + ", ".join(f"{k}={props[k]!r}" for k in props))


def _rename_column_paths(base, old, new):
    hits = 0
    old_prefix = f"{base}.{old}"
    new_prefix = f"{base}.{new}"
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        name = local_name(node)
        if name.endswith("DataPath") and len(node) == 0:
            text = (node.text or "").strip()
            if text.lower() == old_prefix.lower() or text.lower().startswith(old_prefix.lower() + "."):
                node.text = new_prefix + text[len(old_prefix):]
                hits += 1
        elif name in ("left", "right") and _attr(node, "type", NS_XSI).endswith(":Field"):
            text = (node.text or "").strip()
            if text.lower().startswith(old_prefix.lower() + "."):
                node.text = new_prefix + text[len(old_prefix):]
                hits += 1
    for columns in root.iter():
        if not isinstance(columns.tag, str) or local_name(columns) != "Columns":
            continue
        for group in columns.findall("f:AdditionalColumns", NS):
            table = group.get("table") or ""
            if table.lower().startswith(old_prefix.lower() + "."):
                group.set("table", new_prefix + table[len(old_prefix):])
                hits += 1
    return hits


def _do_column_rename(op, idx):
    ctx, old_path, new, _in_module = _rename_args(op, "attributes", idx)
    resolved = _resolve_column(old_path, ctx)
    column = resolved["column"]
    if column is None:
        print(f"[ERROR] {ctx}: колонка не найдена", file=sys.stderr)
        sys.exit(1)
    if _is_borrowed(resolved["attr"].get("name"), "attributes"):
        print(f"[ERROR] {ctx}: колонка заимствованного реквизита — имя задаёт исходная форма",
              file=sys.stderr)
        sys.exit(1)
    duplicate = next((c for c in resolved["container"].findall("f:Column", NS)
                      if c.get("name") == new and c is not column), None) if resolved["container"] is not None else None
    if duplicate is not None:
        print(f"[ERROR] {ctx}: колонка '{new}' уже есть", file=sys.stderr)
        sys.exit(1)
    old = column.get("name")
    base = resolved["table"] or resolved["attr"].get("name")
    hits = _rename_column_paths(base, old, new)
    column.set("name", new)
    _update_auto_title(column, old, new)
    section_changes.append(f"  ~ {base}.{old} → {base}.{new}: перепривязано ссылок {hits}")
    add_module_candidates(
        f"колонка '{base}.{old}' переименована в '{new}' — колонки адресуются через строку "
        "таблицы, код не переписывается; проверьте эти строки:",
        r"\.\s*%s(?![\wА-Яа-яЁё])" % re.escape(old))


def _remove_column(path, ctx):
    resolved = _resolve_column(path, ctx)
    column = resolved["column"]
    if column is None:
        print(f"[ERROR] {ctx}: колонка не найдена", file=sys.stderr)
        sys.exit(1)
    if _is_borrowed(resolved["attr"].get("name"), "attributes"):
        print(f"[ERROR] {ctx}: колонка заимствованного реквизита — платформа не даёт удалять её",
              file=sys.stderr)
        sys.exit(1)
    base = resolved["table"] or resolved["attr"].get("name")
    old = column.get("name")
    users = _form_refs_to_attribute(f"{base}.{old}")
    if users:
        print(f"[ERROR] {ctx}: к колонке '{base}.{old}' привязаны: "
              f"{'; '.join(sorted(set(users)))} — удалите или перепривяжите их раньше",
              file=sys.stderr)
        sys.exit(1)
    parent = column.getparent()
    parent.remove(column)
    _drop_if_empty(parent)
    section_changes.append(f"  - колонка {base}.{old}")
    add_module_candidates(
        f"колонка '{base}.{old}' удалена — в Module.bsl могут остаться обращения; проверьте эти строки:",
        r"\.\s*%s(?![\wА-Яа-яЁё])" % re.escape(old))


def normalize_main_flag(attributes):
    """Canon Normalize-MainFlag: "true"/"false"/0/1 in `main` become booleans."""
    for attribute in attributes:
        if not isinstance(attribute, dict) or "main" not in attribute:
            continue
        value = attribute["main"]
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered == "true":
                attribute["main"] = True
            elif lowered == "false":
                attribute["main"] = False
        elif isinstance(value, int) and value in (0, 1):
            attribute["main"] = bool(value)
    return attributes


def _apply_section_ops(defn):
    additions = {"attributes": [], "commands": [], "parameters": []}
    for kind, section in (("attributes", "attributes"), ("commands", "commands"),
                          ("parameters", "parameters")):
        ops = defn.get(section) or []
        if not isinstance(ops, list):
            print(f"[ERROR] {section}: ожидается список операций", file=sys.stderr)
            sys.exit(1)
        for idx, op in enumerate(ops):
            if not isinstance(op, dict):
                print(f"[ERROR] {section}[{idx}]: операция — объект", file=sys.stderr)
                sys.exit(1)
            action = next((k for k in ("set", "rename", "remove") if k in op), None)
            if action is None:
                if kind == "attributes" and "." in str(op.get("name") or ""):
                    _add_column(op, idx)
                else:
                    additions[kind].append(op)
                continue
            if action == "set":
                targets = op.get("set")
                names = targets if isinstance(targets, list) else [targets]
                props = {k: v for k, v in op.items() if k != "set"}
                if not names or any(not n for n in names):
                    print(f"[ERROR] {section}[{idx}] set: укажи имя или список имён", file=sys.stderr)
                    sys.exit(1)
                if not props:
                    print(f"[ERROR] {section}[{idx}] set: не указано, что менять", file=sys.stderr)
                    sys.exit(1)
                for name in names:
                    if "." in str(name):
                        if kind != "attributes":
                            print(f"[ERROR] {section}[{idx}] set '{name}': путь колонки "
                                  "допустим только для реквизитов", file=sys.stderr)
                            sys.exit(1)
                        _apply_column_set(str(name), props, f"{section}[{idx}] set '{name}'")
                        continue
                    node = _section_item(SECTION_TAGS[kind][0], SECTION_TAGS[kind][1], str(name))
                    if node is None:
                        print(f"[ERROR] {section}[{idx}] set '{name}': не найдено в форме", file=sys.stderr)
                        sys.exit(1)
                    if _is_borrowed(node.get("name"), section):
                        print(f"[ERROR] {section}[{idx}] set '{name}': заимствованный узел — "
                              "свойства задаёт исходная форма", file=sys.stderr)
                        sys.exit(1)
                    _apply_section_set(node, props, kind, f"{section}[{idx}] set '{name}'")
            elif action == "rename":
                if kind == "attributes" and "." in str(op.get("rename") or ""):
                    _do_column_rename(op, idx)
                else:
                    _do_section_rename(kind, op, idx)
            else:
                remove_names = op.get("remove")
                remove_names = remove_names if isinstance(remove_names, list) else [remove_names]
                if kind == "attributes" and all("." in str(n) for n in remove_names if n):
                    for name in remove_names:
                        _remove_column(str(name), f"{section}[{idx}] remove '{name}'")
                else:
                    _remove_section_item(kind, op, idx)
    additions["attributes"] = normalize_main_flag(
        [dict(attribute) for attribute in additions["attributes"]])
    return additions


FORM_ROOT_ORDER = ["AutoTitle", "Title", "Properties", "AutoCommandBar", "Events", "Attributes",
                    "Parameters", "Commands", "ChildItems", "CommandSet", "CommandInterface",
                    "FormCommands"]


def _root_rank(tag):
    return FORM_ROOT_ORDER.index(tag) if tag in FORM_ROOT_ORDER else len(FORM_ROOT_ORDER)


def _insert_root_node(node):
    """Insert a new top-level node at its canonical place (PS Get-FormRootRank)."""
    rank = _root_rank(local_name(node))
    reference = None
    for child in root:
        if not isinstance(child.tag, str):
            continue
        if _root_rank(local_name(child)) > rank:
            reference = child
            break
    indent = get_child_indent(root) or "\t"
    if reference is not None:
        node.tail = reference.tail
        reference.tail = "\n" + indent
        root.insert(list(root).index(reference), node)
        _reindent(node, indent, "\n" + indent)
    else:
        last = next((c for c in reversed(root) if isinstance(c.tag, str)), None)
        if last is not None:
            node.tail = last.tail
            last.tail = "\n" + indent
            root.insert(list(root).index(last) + 1, node)
        else:
            node.tail = root.text or "\n"
            root.text = "\n" + indent
            root.append(node)
        _reindent(node, indent, "\n" + indent)


def _apply_form_properties(properties):
    """Canonical `properties`: the compiler writes each tag; null removes it."""
    if not isinstance(properties, dict):
        print("[ERROR] properties: ожидается объект { ключ: значение }", file=sys.stderr)
        sys.exit(1)
    for key, value in properties.items():
        if value is not None and not isinstance(value, (str, bool, int, float)):
            print(f"[ERROR] properties.{key}: значение — строка, число или true/false", file=sys.stderr)
            sys.exit(1)
        probe_value = "x" if value is None or str(value) == "" else value
        try:
            lines = _form_emit_bridge.properties_fragment({key: probe_value})
        except _form_emit_bridge.FormEmitterError as exc:
            print(f"[ERROR] properties.{key}: {exc}", file=sys.stderr)
            sys.exit(1)
        if not lines:
            print(f"[ERROR] properties.{key}: ключ не распознан", file=sys.stderr)
            sys.exit(1)
        frag = parse_fragment(f"<_F {ALL_NS_DECL}>" + "\n".join(lines) + "</_F>")
        nodes = [n for n in frag if isinstance(n.tag, str)]
        if len(nodes) != 1:
            print(f"[ERROR] properties.{key}: эмиттер написал {len(nodes)} тегов — ожидался один",
                  file=sys.stderr)
            sys.exit(1)
        new_node = _clone_bare(nodes[0])
        tag = local_name(new_node)
        existing = root.find("f:" + tag, NS)
        if value is None or str(value) == "":
            if existing is not None:
                _detach(existing)
                section_changes.append(f"  * {tag} убрано")
            continue
        if existing is not None:
            existing.addprevious(new_node)
            _detach(existing)
            new_node.tail = existing.tail if False else new_node.tail
            _reindent(new_node, get_child_indent(root) or "\t", "\n" + (get_child_indent(root) or "\t"))
        else:
            _insert_root_node(new_node)
        section_changes.append(f"  * {tag}={(new_node.text or '').strip()}")


def _apply_excluded_commands(spec):
    """Canonical `excludedCommands`: a list excludes, { remove: … } brings back."""
    section = root.find("f:CommandSet", NS)
    if isinstance(spec, dict):
        extra = set(spec) - {"remove"}
        if extra:
            print(f"[ERROR] excludedCommands: лишние ключи {sorted(extra)}", file=sys.stderr)
            sys.exit(1)
        values = spec.get("remove")
        names = values if isinstance(values, list) else [values]
        for name in names:
            hit = None
            if section is not None:
                hit = next((e for e in section.findall("f:ExcludedCommand", NS)
                            if (e.text or "").strip() == str(name)), None)
            if hit is None:
                print(f"[ERROR] excludedCommands: команда '{name}' не исключена в форме",
                      file=sys.stderr)
                sys.exit(1)
            section.remove(hit)
            section_changes.append(f"  - исключение команды {name}")
        if section is not None and len(section) == 0:
            _detach(section)
        return
    values = spec if isinstance(spec, list) else [spec]
    for name in values:
        if not name:
            continue
        if section is None:
            section = etree.Element(f"{{{FORM_NS}}}CommandSet")
            _insert_root_node(section)
            section = root.find("f:CommandSet", NS)
        existing = next((e for e in section.findall("f:ExcludedCommand", NS)
                         if (e.text or "").strip() == str(name)), None)
        if existing is not None:
            section_changes.append(f"  = команда {name} уже исключена")
            continue
        node = etree.Element(f"{{{FORM_NS}}}ExcludedCommand")
        node.text = str(name)
        _append_child(section, node)
        section_changes.append(f"  + исключена команда {name}")


CA_NAMESPACES = {
    "dcscor": "http://v8.1c.ru/8.1/data-composition-system/core",
    "dcssch": "http://v8.1c.ru/8.1/data-composition-system/schema",
    "dcsset": "http://v8.1c.ru/8.1/data-composition-system/settings",
    "ent": "http://v8.1c.ru/8.1/data/enterprise",
    "v8ui": "http://v8.1c.ru/8.1/data/ui",
    "xr": "http://v8.1c.ru/8.3/xcf/readable",
    "xsi": "http://www.w3.org/2001/XMLSchema-instance",
    "xs": "http://www.w3.org/2001/XMLSchema",
}


def _ensure_root_namespaces(needed):
    """Declare on the root the prefixes the inserted nodes use (lxml would invent ns0)."""
    declared = {}
    for prefix, uri in (root.nsmap or {}).items():
        declared[uri] = prefix
    missing = {p: u for p, u in needed.items() if u not in declared}
    if not missing:
        return
    new_nsmap = dict(root.nsmap)
    for prefix, uri in missing.items():
        if prefix in new_nsmap:
            continue
        new_nsmap[prefix] = uri
    replacement = etree.Element(root.tag, nsmap=new_nsmap)
    for name, value in root.attrib.items():
        replacement.set(name, value)
    replacement.text = root.text
    for child in list(root):
        replacement.append(child)
    tree._setroot(replacement)


def _apply_conditional_appearance(items):
    """Canonical `conditionalAppearance`: rules go to the form's Attributes/ConditionalAppearance."""
    if not items:
        return
    attrs = root.find("f:Attributes", NS)
    if attrs is None:
        attrs = etree.Element(f"{{{FORM_NS}}}Attributes")
        _insert_root_node(attrs)
        attrs = root.find("f:Attributes", NS)
    try:
        lines = _form_emit_bridge.conditional_appearance_fragment(items, "\t\t")
    except _form_emit_bridge.FormEmitterError as exc:
        print(f"[ERROR] conditionalAppearance: {exc}", file=sys.stderr)
        sys.exit(1)
    if not lines:
        print("[ERROR] conditionalAppearance: правил нет", file=sys.stderr)
        sys.exit(1)
    _ensure_root_namespaces(CA_NAMESPACES)
    frag = parse_fragment(f"<_F {ALL_NS_DECL}>" + "\n".join(lines) + "</_F>")
    wrapper = next((n for n in frag if isinstance(n.tag, str)), None)
    if wrapper is None:
        print("[ERROR] conditionalAppearance: эмиттер не написал правил", file=sys.stderr)
        sys.exit(1)
    rules = [c for c in wrapper if isinstance(c.tag, str)]
    target = attrs.find("f:ConditionalAppearance", NS)
    if target is None:
        target = _clone_bare(wrapper)
        for rule in list(target):
            target.remove(rule)
        _insert_root_child(attrs, target)
        target = attrs.find("f:ConditionalAppearance", NS)
    indent = get_child_indent(target) or "\t\t"
    for rule in rules:
        clone = _clone_bare(rule)
        own = _append_child(target, clone)
        _reindent(clone, own, clone.tail)
    section_changes.append(f"  + условное оформление: правил {len(rules)}")


def _insert_root_child(parent, node):
    """Append *node* inside a root-level section at the section's child indentation."""
    indent = get_child_indent(parent) or "\t\t"
    if len(parent) == 0:
        parent.text = "\n" + indent
    parent.append(node)
    node.tail = "\n" + (get_child_indent(root) or "\t")


def _apply_command_interface(ci):
    """Canonical `commandInterface`: panels are appended to (PS Add-FormCommandInterface)."""
    if not ci:
        return
    try:
        lines = _form_emit_bridge.command_interface_fragment(ci)
    except _form_emit_bridge.FormEmitterError as exc:
        print(f"[ERROR] commandInterface: {exc}", file=sys.stderr)
        sys.exit(1)
    if not lines:
        return
    frag = parse_fragment(f"<_F {ALL_NS_DECL}>" + "\n".join(lines) + "</_F>")
    wrapper = next((n for n in frag if isinstance(n.tag, str)), None)
    if wrapper is None:
        print("[ERROR] commandInterface: эмиттер не написал панелей", file=sys.stderr)
        sys.exit(1)
    panels = [n for n in wrapper if isinstance(n.tag, str)]
    section = root.find("f:CommandInterface", NS)
    if section is None:
        section = etree.Element(f"{{{FORM_NS}}}CommandInterface")
        _insert_root_node(section)
        section = root.find("f:CommandInterface", NS)
        for panel in panels:
            clone = _clone_bare(panel)
            _insert_root_child(section, clone)
            section_changes.append(
                f"  + командный интерфейс, {local_name(panel)}: пунктов "
                f"{len(panel.findall('f:Item', NS))}")
        return
    for panel in panels:
        tag = local_name(panel)
        target = section.find("f:" + tag, NS)
        items = panel.findall("f:Item", NS)
        if target is None:
            clone = _clone_bare(panel)
            if tag == "NavigationPanel":
                bar = section.find("f:CommandBar", NS)
                if bar is not None:
                    bar.addprevious(clone)
                else:
                    section.append(clone)
            else:
                section.append(clone)
            _reindent(clone, get_child_indent(section) or "\t\t",
                      "\n" + (get_child_indent(root) or "\t"))
        else:
            for item in items:
                clone = _clone_bare(item)
                own = _append_child(target, clone)
                _reindent(clone, own, clone.tail)
        section_changes.append(f"  + командный интерфейс, {tag}: пунктов {len(items)}")


section_additions = {"attributes": [], "commands": [], "parameters": []}


def _add_parameters(params):
    if not params:
        return []
    section = _ensure_section("Parameters")
    indent = get_child_indent(section) or "\t\t"
    added = []
    for spec in params:
        try:
            probe = _form_emit_bridge.section_probe(
                "parameters", spec, indent,
                version=_form_emit_bridge.format_version(root, resolved_form_path),
                definition=defn)
        except _form_emit_bridge.FormEmitterError as exc:
            print(f"[ERROR] parameters: {exc}", file=sys.stderr)
            sys.exit(1)
        name = probe.get("name")
        if _section_item("Parameters", "Parameter", name) is not None:
            print(f"[ERROR] Parameter '{name}' already exists in form — parameter names must be unique",
                  file=sys.stderr)
            sys.exit(1)
        probe = _clone_bare(probe)
        section.append(probe)
        _reindent(probe, indent, "\n" + indent)
        added.append(f"  + {name}")
    section_indent = get_child_indent(root) or "\t"
    list(section)[-1].tail = "\n" + section_indent
    return added


def new_elem_id():
    global next_elem_id
    _id = next_elem_id
    next_elem_id += 1
    return _id


def new_attr_id():
    global next_attr_id
    _id = next_attr_id
    next_attr_id += 1
    return _id


def new_cmd_id():
    global next_cmd_id
    _id = next_cmd_id
    next_cmd_id += 1
    return _id


new_id = new_elem_id  # alias for element emitters

# ── 5. Fragment helpers (StringBuilder + Emit-* from form-compile) ──

xml_lines = []


def X(text):
    xml_lines.append(text)


# --- Type emitter ---

_FORM_TYPE_SYNONYMS = {
    "строка": "string", "число": "decimal", "булево": "boolean",
    "дата": "date", "датавремя": "dateTime",
    "number": "decimal", "bool": "boolean",
    "справочникссылка": "CatalogRef", "справочникобъект": "CatalogObject",
    "документссылка": "DocumentRef", "документобъект": "DocumentObject",
    "перечислениессылка": "EnumRef",
    "плансчетовссылка": "ChartOfAccountsRef",
    "планвидовхарактеристикссылка": "ChartOfCharacteristicTypesRef",
    "планвидоврасчётассылка": "ChartOfCalculationTypesRef",
    "планвидоврасчетассылка": "ChartOfCalculationTypesRef",
    "планобменассылка": "ExchangePlanRef",
    "бизнеспроцессссылка": "BusinessProcessRef",
    "задачассылка": "TaskRef",
    "определяемыйтип": "DefinedType",
}


def resolve_type_str(type_str):
    if not type_str:
        return type_str
    m = re.match(r'^([^(]+)\((.+)\)$', type_str)
    if m:
        base, params = m.group(1).strip(), m.group(2)
        r = _FORM_TYPE_SYNONYMS.get(base.lower())
        return f"{r}({params})" if r else type_str
    if '.' in type_str:
        i = type_str.index('.')
        prefix, suffix = type_str[:i], type_str[i:]
        r = _FORM_TYPE_SYNONYMS.get(prefix.lower())
        return f"{r}{suffix}" if r else type_str
    r = _FORM_TYPE_SYNONYMS.get(type_str.lower())
    return r if r else type_str


def emit_type(type_str, indent):
    if not type_str:
        X(f"{indent}<Type/>")
        return
    type_string = str(type_str)
    parts = [p.strip() for p in re.split(r'[|+]', type_string)]
    X(f"{indent}<Type>")
    for part in parts:
        emit_single_type(part, indent + "\t")
    X(f"{indent}</Type>")


def is_dynamic_list_type(type_str):
    return type_str in ("DynamicList", "cfg:DynamicList")


def has_dynamic_list_source(settings):
    if not isinstance(settings, dict):
        return False
    main = str(settings.get("mainTable") or "").strip()
    query = str(settings.get("query") or "").strip()
    return main != "" or query != ""


def emit_dynamic_list_settings(settings, indent):
    settings = settings if isinstance(settings, dict) else {}
    X(f'{indent}<Settings xsi:type="DynamicList">')
    si = indent + "\t"
    has_query = bool(settings.get("query")) and bool(str(settings["query"]).strip())
    if settings.get("manualQuery") is not None:
        mq = "true" if settings["manualQuery"] else "false"
    else:
        mq = "true" if has_query else "false"
    X(f"{si}<ManualQuery>{mq}</ManualQuery>")
    ddr = "false" if settings.get("dynamicDataRead") is False else "true"
    X(f"{si}<DynamicDataRead>{ddr}</DynamicDataRead>")
    if has_query:
        X(f"{si}<QueryText>{esc_xml(str(settings['query']))}</QueryText>")
    main = str(settings.get("mainTable") or "").strip()
    if main != "":
        X(f"{si}<MainTable>{esc_xml(main)}</MainTable>")
    X(f"{indent}</Settings>")


def emit_single_type(type_str, indent):
    type_str = resolve_type_str(type_str)
    if type_str == "boolean":
        X(f"{indent}<v8:Type>xs:boolean</v8:Type>")
        return

    m = re.match(r'^string(\((\d+)\))?$', type_str)
    if m:
        length = m.group(2) if m.group(2) else "0"
        X(f"{indent}<v8:Type>xs:string</v8:Type>")
        X(f"{indent}<v8:StringQualifiers>")
        X(f"{indent}\t<v8:Length>{length}</v8:Length>")
        X(f"{indent}\t<v8:AllowedLength>Variable</v8:AllowedLength>")
        X(f"{indent}</v8:StringQualifiers>")
        return

    m = re.match(r'^decimal\((\d+),(\d+)(,nonneg)?\)$', type_str)
    if m:
        digits = m.group(1)
        fraction = m.group(2)
        sign = "Nonnegative" if m.group(3) else "Any"
        X(f"{indent}<v8:Type>xs:decimal</v8:Type>")
        X(f"{indent}<v8:NumberQualifiers>")
        X(f"{indent}\t<v8:Digits>{digits}</v8:Digits>")
        X(f"{indent}\t<v8:FractionDigits>{fraction}</v8:FractionDigits>")
        X(f"{indent}\t<v8:AllowedSign>{sign}</v8:AllowedSign>")
        X(f"{indent}</v8:NumberQualifiers>")
        return

    m = re.match(r'^(date|dateTime|time)$', type_str)
    if m:
        fractions_map = {"date": "Date", "dateTime": "DateTime", "time": "Time"}
        fractions = fractions_map[type_str]
        X(f"{indent}<v8:Type>xs:dateTime</v8:Type>")
        X(f"{indent}<v8:DateQualifiers>")
        X(f"{indent}\t<v8:DateFractions>{fractions}</v8:DateFractions>")
        X(f"{indent}</v8:DateQualifiers>")
        return

    v8_types = {
        "ValueTable": "v8:ValueTable", "ValueTree": "v8:ValueTree", "ValueList": "v8:ValueListType",
        "TypeDescription": "v8:TypeDescription", "Universal": "v8:Universal",
        "FixedArray": "v8:FixedArray", "FixedStructure": "v8:FixedStructure",
    }
    if type_str in v8_types:
        X(f"{indent}<v8:Type>{v8_types[type_str]}</v8:Type>")
        return

    ui_types = {"FormattedString": "v8ui:FormattedString", "Picture": "v8ui:Picture", "Color": "v8ui:Color", "Font": "v8ui:Font"}
    if type_str in ui_types:
        X(f"{indent}<v8:Type>{ui_types[type_str]}</v8:Type>")
        return

    if type_str == "DynamicList":
        X(f"{indent}<v8:Type>cfg:DynamicList</v8:Type>")
        return

    if type_str.startswith("DataComposition"):
        dcs_map = {
            "DataCompositionSettings": "dcsset:DataCompositionSettings",
            "DataCompositionSchema": "dcssch:DataCompositionSchema",
            "DataCompositionComparisonType": "dcscor:DataCompositionComparisonType",
        }
        if type_str in dcs_map:
            X(f"{indent}<v8:Type>{dcs_map[type_str]}</v8:Type>")
            return

    if re.match(r'^(CatalogRef|CatalogObject|DocumentRef|DocumentObject|EnumRef|ChartOfAccountsRef|ChartOfCharacteristicTypesRef|ChartOfCalculationTypesRef|ExchangePlanRef|BusinessProcessRef|TaskRef|InformationRegisterRecordSet|AccumulationRegisterRecordSet|DataProcessorObject)\.', type_str):
        X(f"{indent}<v8:Type>cfg:{type_str}</v8:Type>")
        return

    if "." in type_str:
        X(f"{indent}<v8:Type>cfg:{type_str}</v8:Type>")
    else:
        X(f"{indent}<v8:Type>{type_str}</v8:Type>")


def emit_mltext(tag, text, indent):
    X(f"{indent}<{tag}>")
    X(f"{indent}\t<v8:item>")
    X(f"{indent}\t\t<v8:lang>ru</v8:lang>")
    X(f"{indent}\t\t<v8:content>{esc_xml(text)}</v8:content>")
    X(f"{indent}\t</v8:item>")
    X(f"{indent}</{tag}>")


# --- Event handler name generator ---

event_suffix_map = {
    "OnChange": "\u041f\u0440\u0438\u0418\u0437\u043c\u0435\u043d\u0435\u043d\u0438\u0438",
    "StartChoice": "\u041d\u0430\u0447\u0430\u043b\u043e\u0412\u044b\u0431\u043e\u0440\u0430",
    "ChoiceProcessing": "\u041e\u0431\u0440\u0430\u0431\u043e\u0442\u043a\u0430\u0412\u044b\u0431\u043e\u0440\u0430",
    "AutoComplete": "\u0410\u0432\u0442\u043e\u041f\u043e\u0434\u0431\u043e\u0440",
    "Clearing": "\u041e\u0447\u0438\u0441\u0442\u043a\u0430",
    "Opening": "\u041e\u0442\u043a\u0440\u044b\u0442\u0438\u0435",
    "Click": "\u041d\u0430\u0436\u0430\u0442\u0438\u0435",
    "OnActivateRow": "\u041f\u0440\u0438\u0410\u043a\u0442\u0438\u0432\u0438\u0437\u0430\u0446\u0438\u0438\u0421\u0442\u0440\u043e\u043a\u0438",
    "BeforeAddRow": "\u041f\u0435\u0440\u0435\u0434\u041d\u0430\u0447\u0430\u043b\u043e\u043c\u0414\u043e\u0431\u0430\u0432\u043b\u0435\u043d\u0438\u044f",
    "BeforeDeleteRow": "\u041f\u0435\u0440\u0435\u0434\u0423\u0434\u0430\u043b\u0435\u043d\u0438\u0435\u043c",
    "BeforeRowChange": "\u041f\u0435\u0440\u0435\u0434\u041d\u0430\u0447\u0430\u043b\u043e\u043c\u0418\u0437\u043c\u0435\u043d\u0435\u043d\u0438\u044f",
    "OnStartEdit": "\u041f\u0440\u0438\u041d\u0430\u0447\u0430\u043b\u0435\u0420\u0435\u0434\u0430\u043a\u0442\u0438\u0440\u043e\u0432\u0430\u043d\u0438\u044f",
    "OnEndEdit": "\u041f\u0440\u0438\u041e\u043a\u043e\u043d\u0447\u0430\u043d\u0438\u0438\u0420\u0435\u0434\u0430\u043a\u0442\u0438\u0440\u043e\u0432\u0430\u043d\u0438\u044f",
    "Selection": "\u0412\u044b\u0431\u043e\u0440\u0421\u0442\u0440\u043e\u043a\u0438",
    "OnCurrentPageChange": "\u041f\u0440\u0438\u0421\u043c\u0435\u043d\u0435\u0421\u0442\u0440\u0430\u043d\u0438\u0446\u044b",
    "TextEditEnd": "\u041e\u043a\u043e\u043d\u0447\u0430\u043d\u0438\u0435\u0412\u0432\u043e\u0434\u0430\u0422\u0435\u043a\u0441\u0442\u0430",
    "URLProcessing": "\u041e\u0431\u0440\u0430\u0431\u043e\u0442\u043a\u0430\u041d\u0430\u0432\u0438\u0433\u0430\u0446\u0438\u043e\u043d\u043d\u043e\u0439\u0421\u0441\u044b\u043b\u043a\u0438",
    "DragStart": "\u041d\u0430\u0447\u0430\u043b\u043e\u041f\u0435\u0440\u0435\u0442\u0430\u0441\u043a\u0438\u0432\u0430\u043d\u0438\u044f",
    "Drag": "\u041f\u0435\u0440\u0435\u0442\u0430\u0441\u043a\u0438\u0432\u0430\u043d\u0438\u0435",
    "DragCheck": "\u041f\u0440\u043e\u0432\u0435\u0440\u043a\u0430\u041f\u0435\u0440\u0435\u0442\u0430\u0441\u043a\u0438\u0432\u0430\u043d\u0438\u044f",
    "Drop": "\u041f\u043e\u043c\u0435\u0449\u0435\u043d\u0438\u0435",
    "AfterDeleteRow": "\u041f\u043e\u0441\u043b\u0435\u0423\u0434\u0430\u043b\u0435\u043d\u0438\u044f",
}


def get_handler_name(element_name, event_name):
    suffix = event_suffix_map.get(event_name)
    if suffix:
        return f"{element_name}{suffix}"
    return f"{element_name}{event_name}"


# --- Element helpers ---

def get_element_name(el, type_key):
    if "name" in el and el["name"]:
        return str(el["name"])
    return str(el[type_key])


def dsl_type_key(el):
    """Element type key by the compiler's own key list (radio/labelField/… included)."""
    for key in _form_emit_bridge.type_keys():
        if key in el and el[key] is not None:
            return key
    return None


def _assert_edit_unique(name, seen, ctx):
    # Уникальность имён внутри JSON-определения (1С: своя коллекция — свой неймспейс).
    if name in seen:
        print(f"[ERROR] Duplicate {ctx} '{name}' in JSON definition — names must be unique in 1C form")
        sys.exit(1)
    seen.add(name)


known_events = {
    "input": ["OnChange", "StartChoice", "ChoiceProcessing", "AutoComplete", "TextEditEnd", "Clearing", "Creating", "EditTextChange"],
    "check": ["OnChange"],
    "label": ["Click", "URLProcessing"],
    "labelField": ["OnChange", "StartChoice", "ChoiceProcessing", "Click", "URLProcessing", "Clearing"],
    "table": ["Selection", "BeforeAddRow", "AfterDeleteRow", "BeforeDeleteRow", "OnActivateRow", "OnEditEnd", "OnStartEdit", "BeforeRowChange", "BeforeEditEnd", "ValueChoice", "OnActivateCell", "OnActivateField", "Drag", "DragStart", "DragCheck", "DragEnd", "OnGetDataAtServer", "BeforeLoadUserSettingsAtServer", "OnUpdateUserSettingSetAtServer", "OnChange"],
    "pages": ["OnCurrentPageChange"],
    "page": ["OnCurrentPageChange"],
    "button": ["Click"],
    "picField": ["OnChange", "StartChoice", "ChoiceProcessing", "Click", "Clearing"],
    "calendar": ["OnChange", "OnActivate"],
    "picture": ["Click"],
    "cmdBar": [],
    "popup": [],
    "group": [],
}


# ── 6. Find element by name recursively ─────────────────────

def find_element(start_node, target_name):
    for child in start_node:
        if not isinstance(child.tag, str):
            continue
        child_name = child.get("name")
        if child_name == target_name:
            return child
        ci = child.find("f:ChildItems", NS)
        if ci is not None:
            found = find_element(ci, target_name)
            if found is not None:
                return found
    return None


# ── 7. Detect indent level of a container's children ────────

def get_child_indent(container):
    for child_node in container:
        if not isinstance(child_node.tag, str):
            # text nodes - check preceding/following text
            pass
    # Check text content of container (tail/text)
    for i, child in enumerate(container):
        # Check text before this child
        if i == 0:
            txt = container.text
        else:
            txt = container[i - 1].tail
        if txt:
            m = re.search(r'\n(\t+)$', txt)
            if m:
                return m.group(1)

    # Fallback: count depth from root
    depth = 0
    current = container
    while current is not None:
        parent = current.getparent()
        if parent is None:
            break
        depth += 1
        current = parent
    return "\t" * (depth + 1)


# ── 8. Insert node into container ───────────────────────────

def insert_root_section(section, insert_after):
    """Put a new top-level section of the form on its own line after *insert_after*
    (at the end when there is none); it takes over the separator that followed."""
    children = list(root)
    if insert_after is None and children:
        insert_after = children[-1]
    if insert_after is not None:
        section.tail = insert_after.tail
        insert_after.tail = "\n\t"
        root.insert(children.index(insert_after) + 1, section)
    else:
        section.tail = root.text or "\n"
        root.text = "\n\t"
        root.append(section)


def insert_into_container(container, new_node, after_name, child_indent):
    ref_idx = None

    if after_name:
        # Find the after-element
        after_elem = None
        for i, child in enumerate(container):
            if isinstance(child.tag, str) and child.get("name") == after_name:
                after_elem = child
                ref_idx = i + 1
                break
        if after_elem is None:
            print(f"[WARN] after='{after_name}' not found in target container, appending at end")

    children = list(container)
    if ref_idx is not None:
        # Insert after the after-element
        if ref_idx < len(children):
            children[ref_idx - 1].tail = "\n" + child_indent
            children[ref_idx - 1].addnext(new_node)
            new_node.tail = "\n" + child_indent
        else:
            # Append at end
            if len(children) > 0:
                children[-1].tail = "\n" + child_indent
            container.append(new_node)
            parent_indent = child_indent[:-1] if len(child_indent) > 1 else ""
            new_node.tail = "\n" + parent_indent
    else:
        # Append at end
        if len(children) > 0:
            # Insert before trailing whitespace (append after last child)
            children[-1].tail = "\n" + child_indent
            container.append(new_node)
            parent_indent = child_indent[:-1] if len(child_indent) > 1 else ""
            new_node.tail = "\n" + parent_indent
        else:
            # Container is empty
            container.text = "\n" + child_indent
            container.append(new_node)
            parent_indent = child_indent[:-1] if len(child_indent) > 1 else ""
            new_node.tail = "\n" + parent_indent


# ── 9. Generate fragment, parse, import nodes ────────────────

def parse_fragment(xml_text):
    frag_parser = etree.XMLParser(remove_blank_text=False)
    frag_doc = etree.fromstring(xml_text.encode("utf-8"), frag_parser)
    return frag_doc


def import_element_nodes(frag_root):
    nodes = []
    for child in frag_root:
        if isinstance(child.tag, str):
            nodes.append(child)
    return nodes


# ── 9f. Form properties (canonical `properties`) ────────────

if "properties" in defn:
    _apply_form_properties(defn.get("properties") or {})

# ── 9g. Excluded commands (canonical `excludedCommands`) ────

if "excludedCommands" in defn:
    _apply_excluded_commands(defn.get("excludedCommands"))

# ── 10. Add elements ────────────────────────────────────────


COMPANION_TAGS = ("ContextMenu", "ExtendedTooltip", "AutoCommandBar", "SearchStringAddition",
                  "ViewStatusAddition", "SearchControlAddition")
DSL_TAG_TO_KEY = {
    "radio": "RadioButtonField", "columnGroup": "ColumnGroup", "buttonGroup": "ButtonGroup",
    "searchString": "SearchStringAddition", "viewStatus": "ViewStatusAddition",
    "searchControl": "SearchControlAddition", "spreadsheet": "SpreadSheetDocumentField",
    "html": "HTMLDocumentField", "textDoc": "TextDocumentField",
    "formattedDoc": "FormattedDocumentField", "progressBar": "ProgressBarField",
    "trackBar": "TrackBarField", "chart": "ChartField", "ganttChart": "GanttChartField",
    "graphicalSchema": "GraphicalSchemaField", "planner": "PlannerField",
    "periodField": "PeriodField", "dendrogram": "DendrogramField", "group": "UsualGroup",
    "input": "InputField", "check": "CheckBoxField", "label": "LabelDecoration",
    "labelField": "LabelField", "table": "Table", "pages": "Pages", "page": "Page",
    "button": "Button", "picture": "PictureDecoration", "picField": "PictureField",
    "calendar": "CalendarField", "cmdBar": "CommandBar", "popup": "Popup",
}
TAG_TO_DSL_KEY = {v: k for k, v in DSL_TAG_TO_KEY.items()}
ELEMENT_SET_FORBIDDEN = ("name", "path", "children", "columns")
ELEMENT_POSITION_KEYS = ("into", "after", "before", "first")

# ── Event catalog, handler stubs and the form module (F3) ───────────────────
# Ported from form-edit.ps1: the catalog data is generated in _form_events_catalog,
# the scanner/layout in _form_bsl. Everything below only *plans*: the module text is
# built in memory and written together with Form.xml after every check has passed.

PLATFORM_FORMAT_RANK = {"8.3.20": 213, "8.3.23": 216, "8.3.24": 217, "8.3.25": 218,
                        "8.3.26": 219, "8.3.27": 220, "8.5": 221}
EVENT_CATALOG_CLOSED_RANK = 220
CALL_TYPES = ("Before", "After", "Override")
CALL_TYPE_SUFFIX = {"Before": "Перед", "After": "После", "Override": "Вместо"}
# Canon Get-FormEventOrder: forms of a document order their events by the owner's own list.
FORM_EVENT_ORDER = {
    "Document": (
        "AfterWrite", "BeforeReopenFromOtherServer", "ValueChoice", "OnReopenFromOtherServer",
        "OnSaveDataInSettingsAtServer", "ChoiceProcessing", "AfterWriteAtServer",
        "OnPasteFromClipboard", "NotificationProcessing", "OnReadAtServer",
        "NewWriteProcessing", "OnOpen", "URLListGetProcessing", "BeforeClose", "ExternalEvent",
        "CollaborationSystemUsersAutoComplete", "URLGetProcessing", "OnReopen",
        "OnLoadDataFromSettingsAtServer", "BeforeWrite", "BeforeWriteAtServer",
        "NavigationProcessing", "OnCreateAtServer",
        "CollaborationSystemUsersChoiceFormGetProcessing", "ActivationProcessing",
        "OnChangeDisplaySettings", "OnWriteAtServer", "OnClose",
        "OnMainServerAvailabilityChange", "URLProcessing", "FillCheckProcessingAtServer",
        "BeforeLoadDataFromSettingsAtServer", "AddInDetachmentOnError",
    ),
}
REGION_TEMPLATE = ("ОбработчикиСобытийФормы", "ОбработчикиСобытийЭлементовШапкиФормы",
                   "ОбработчикиКомандФормы", "ОбработчикиОповещений", "СлужебныеПроцедурыИФункции")
item_literal_context = (r"((?<!\w)(Найти|Find|ПолеКомпоновкиДанных|DataCompositionField)\s*\(\s*|"
                        r"(?<!\w)(ПутьКДанным|DataPath)\s*=\s*|(?<!\w)(Элементы|Items)\s*,\s*)$")
attr_literal_context = (r"((?<!\w)(ПолеКомпоновкиДанных|DataCompositionField|РеквизитФормыВЗначение|"
                        r"FormAttributeToValue)\s*\(\s*|(?<!\w)(ЗначениеВРеквизитФормы|ValueToFormAttribute)"
                        r"\s*\(.*,\s*|(?<!\w)(ПутьКДанным|DataPath)\s*=\s*)$")

handler_bindings = []
unknown_events = []
left_handlers = []
module_changes = []
module_warnings = []
# `_preexisting_handlers` is filled right after the extension detection (section 4b): the
# set must be captured before any edit, not here.


def format_rank(version):
    match = re.match(r"^(\d+)\.(\d+)$", str(version or ""))
    return int(match.group(1)) * 100 + int(match.group(2)) if match else 0


def _catalog_entry(xml_tag, event_name):
    return _form_events_catalog.event_entry(xml_tag, event_name)


def resolve_event_name(xml_tag, name, ctx):
    """Event names are camel-case catalog keys; anything else is a typo, not an event."""
    if not name:
        print(f"[ERROR] {ctx}: имя события пустое — у элемента списка нужен ключ \"event\"",
              file=sys.stderr)
        sys.exit(1)
    events = _form_events_catalog.EVENT_CATALOG.get(xml_tag or "")
    if events and name in events:
        return name
    if name[:1].isupper():
        return name
    hint = ("чтобы снять обработчик, задайте событию null: { \"OnOpen\": null }"
            if name in ("remove", "delete") else
            "ключи событий — имена событий (OnOpen), значения — имена обработчиков")
    print(f"[ERROR] {ctx}: '{name}' — не имя события; {hint}", file=sys.stderr)
    sys.exit(1)


def normalize_call_type(raw, element_name, event_name):
    if not raw:
        return ""
    value = str(raw)
    if value in CALL_TYPES:
        return value
    print(f"[ERROR] элемент '{element_name}', событие '{event_name}': callType '{value}' — "
          "ожидается Before, After или Override", file=sys.stderr)
    sys.exit(1)


def get_event_params(entry, version):
    """Parameters of the handler stub for the current form format."""
    params = entry[2]
    if not isinstance(params, list):
        return str(params)
    rank = format_rank(version)
    result = str(params[1])
    index = 0
    while index < len(params):
        since = PLATFORM_FORMAT_RANK.get(str(params[index]))
        if since is not None and (rank == 0 or rank >= since):
            result = str(params[index + 1])
        index += 2
    return result


def get_handler_name(element_name, event_name, xml_tag, call_type="", ext_prefix=""):
    entry = _catalog_entry(xml_tag, event_name)
    name = f"{element_name}{entry[0]}" if entry and entry[0] else f"{element_name}{event_name}"
    if call_type:
        name = f"{ext_prefix}{name}{CALL_TYPE_SUFFIX.get(call_type, call_type)}"
    return name


def form_owner_kind():
    """Owner kind of this form by its main attribute (canon Update-FormOwner)."""
    for attr in root.findall("f:Attributes/f:Attribute", NS):
        main = attr.find("f:MainAttribute", NS)
        if main is None or (main.text or "").strip() != "true":
            continue
        type_node = attr.find("f:Type/v8:Type", NS)
        if type_node is not None:
            return _form_emit_bridge.form_owner_kind(type_node.text or "")
    return ""


def event_rank(xml_tag, name, call_type=""):
    weight = {"": 0, "Before": 0, "After": 1, "Override": 2}.get(call_type or "", 0)
    position = 10 ** 6
    owner_order = FORM_EVENT_ORDER.get(form_owner_kind()) if xml_tag == "Form" else None
    if owner_order is not None:
        if name in owner_order:
            position = owner_order.index(name)
    else:
        entry = _catalog_entry(xml_tag, name)
        if entry:
            try:
                position = int(entry[5])
            except (TypeError, ValueError, IndexError):
                position = 10 ** 6
    return position * 4 + weight


def table_source(node):
    """Source type of a table element (canon Get-TableSource / Get-DataPathSource)."""
    if node is None:
        return ""
    data_path = node.find("f:DataPath", NS)
    if data_path is None or not (data_path.text or "").strip():
        return ""
    root_name = data_path.text.strip().split(".")[0]
    for attr in root.findall("f:Attributes/f:Attribute", NS):
        if attr.get("name") != root_name:
            continue
        type_node = attr.find("f:Type/v8:Type", NS)
        if type_node is None:
            return ""
        return re.sub(r"^[^:]*:", "", (type_node.text or "").strip())
    return ""


def test_event_pairs(pairs, xml_tag, element_name, source=""):
    """Collect unknown events and warn about version/owner restrictions (canon)."""
    what = "формы" if xml_tag == "Form" else f"{xml_tag} '{element_name}'"
    events = _form_events_catalog.EVENT_CATALOG.get(xml_tag)
    for pair in pairs:
        event = str(pair["name"])
        entry = _catalog_entry(xml_tag, event)
        if not entry:
            unknown_events.append({"tag": xml_tag, "name": element_name, "ev": event,
                                   "noEvents": not events})
            continue
        since = str(entry[3]) if len(entry) > 3 else ""
        if since and format_rank(_format_version) < PLATFORM_FORMAT_RANK.get(since, 0):
            print(f"[WARN] событие '{event}' {what} есть с платформы {since} — более ранние "
                  "платформы потеряют его при загрузке", file=sys.stderr)
        only = str(entry[4]) if len(entry) > 4 else ""
        owner = _form_emit_bridge.owner_from_definition(defn)
        if only and xml_tag == "Form":
            if owner and owner not in [x.strip() for x in only.split(",")]:
                print(f"[WARN] событие '{event}' {what} есть только у форм {only} "
                      f"(эта форма: {owner}) — платформа потеряет его при загрузке",
                      file=sys.stderr)
        elif only and source and source != only:
            print(f"[WARN] событие '{event}' {what} есть только у таблицы с источником {only} "
                  f"(источник: {source}) — платформа потеряет его при загрузке", file=sys.stderr)


def get_event_hint(xml_tag, name):
    def distance(a, b):
        prev = list(range(len(b) + 1))
        for i in range(1, len(a) + 1):
            cur = [i] + [0] * len(b)
            for j in range(1, len(b) + 1):
                cost = 0 if a[i - 1].lower() == b[j - 1].lower() else 1
                cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            prev = cur
        return prev[len(b)]

    parts = []
    events = _form_events_catalog.EVENT_CATALOG.get(xml_tag) or {}
    if events:
        limit = max(2, len(name) // 3)
        near = sorted((distance(name, key), key) for key in events if distance(name, key) <= limit)
        if near:
            parts.append("Did you mean: " + ", ".join(key for _, key in near[:3]) + "?")
    elsewhere = sorted(tag for tag in _form_events_catalog.EVENT_CATALOG
                       if tag != xml_tag and _catalog_entry(tag, name))
    if elsewhere:
        parts.append(f"'{name}' is an event of: " + ", ".join(elsewhere) + ".")
    return " ".join(parts)


def report_unknown_events():
    """Unknown events once per run: error on 8.3 (nothing written), warning on 8.5."""
    if not unknown_events:
        return
    groups, seen = {}, []
    for item in unknown_events:
        key = (item["tag"], item["ev"])
        if key not in groups:
            groups[key] = {"item": item, "names": []}
            seen.append(key)
        if item["name"] and item["name"] not in groups[key]["names"]:
            groups[key]["names"].append(item["name"])
    lines, known_tags = [], []
    for key in seen:
        group = groups[key]
        item = group["item"]
        where = ("формы" if item["tag"] == "Form"
                 else f"{item['tag']} " + ", ".join(f"'{n}'" for n in group["names"]))
        hint = get_event_hint(item["tag"], item["ev"])
        line = f"  '{item['ev']}' для {where}"
        if item["noEvents"]:
            line += f" — у {item['tag']} нет событий." + (f" {hint}" if hint else "")
        elif hint:
            line += f" — {hint}"
        elif item["tag"] not in known_tags:
            known_tags.append(item["tag"])
        lines.append(line)
    for tag in known_tags:
        known = ", ".join(sorted(_form_events_catalog.EVENT_CATALOG[tag]))
        lines.append(f"  События {tag}: {known}")
    if format_rank(_format_version) <= EVENT_CATALOG_CLOSED_RANK:
        print("[ERROR] неизвестные события — форма не записана:", file=sys.stderr)
        for line in lines:
            print(line, file=sys.stderr)
        sys.exit(1)
    print("[WARN] неизвестные события (формат 8.5 — платформа может их потерять):", file=sys.stderr)
    for line in lines:
        print(line, file=sys.stderr)


def register_handler(handler, kind, xml_tag="", event_name="", table=""):
    if not handler:
        return
    handler_bindings.append({"handler": handler, "kind": kind, "xmlTag": xml_tag,
                             "eventName": event_name, "table": table})


def add_left_handlers(handlers):
    for handler in handlers:
        if handler:
            left_handlers.append(handler)


def get_handler_stub(binding):
    """Stub text for a binding, or None when the event has no known signature."""
    if binding["kind"] == "command":
        directive, params = "НаКлиенте", "Команда"
    else:
        entry = _catalog_entry(binding["xmlTag"], binding["eventName"])
        if not entry:
            return None
        directive = str(entry[1])
        params = get_event_params(entry, _format_version)
    return [f"&{directive}", f"Процедура {binding['handler']}({params})",
            "\t// Вставить содержимое обработчика.", "КонецПроцедуры"]


def get_region_rank(name):
    lowered = name.lower()
    if lowered == "описаниепеременных":
        return 0
    if lowered == "обработчикисобытийформы":
        return 1
    if lowered in ("обработчикисобытийэлементовшапкиформы", "обработчикисобытийэлементовформы"):
        return 2
    if lowered.startswith("обработчикисобытийэлементовтаблицыформы"):
        return 3
    if lowered == "обработчикикомандформы":
        return 4
    if lowered == "обработчикиоповещений":
        return 5
    if lowered == "служебныепроцедурыифункции":
        return 6
    return -1


def get_handler_region_name(binding, regions):
    if binding["kind"] == "form":
        return "ОбработчикиСобытийФормы"
    if binding["kind"] == "command":
        return "ОбработчикиКомандФормы"
    if binding["table"]:
        return f"ОбработчикиСобытийЭлементовТаблицыФормы{binding['table']}"
    if any(region["name"].lower() in ("обработчикисобытийэлементовформы",
                                      "обработчикисобытийэлементовшапкиформы")
           for region in regions):
        return "ОбработчикиСобытийЭлементовФормы"
    return "ОбработчикиСобытийЭлементовШапкиФормы"


def add_stub_to_module(lines, stub, binding):
    """Insert a stub into its region (canon: region by rank, created only when missing)."""
    outline_ = _form_bsl.outline(lines)
    if not outline_["regions"]:
        while lines and not lines[-1].strip():
            lines.pop()
        if lines:
            lines.append("")
        lines.extend(stub)
        return
    name = get_handler_region_name(binding, outline_["regions"])
    target = None
    for region in outline_["regions"]:
        if region["name"] == name and (target is None or region["start"] < target["start"]):
            target = region
    if target is not None:
        index = target["end"] - 1
        while index - 1 > target["start"] - 1 and not lines[index - 1].strip():
            index -= 1
            lines.pop(index)
        lines[index:index] = [""] + stub + [""]
        return
    block = [f"#Область {name}", ""] + stub + ["", "#КонецОбласти"]
    rank = get_region_rank(name)
    top = sorted((r for r in outline_["regions"] if r["depth"] == 0), key=lambda r: r["start"])
    after = before = None
    for region in top:
        region_rank = get_region_rank(region["name"])
        if region_rank < 0:
            continue
        if region_rank <= rank:
            after = region
        elif before is None:
            before = region
    if after is not None:
        lines[after["end"]:after["end"]] = [""] + block
        return
    if before is not None:
        lines[before["start"] - 1:before["start"] - 1] = block + [""]
        return
    while lines and not lines[-1].strip():
        lines.pop()
    lines.extend([""] + block)


def _module_path():
    return os.path.join(os.path.dirname(resolved_form_path), "Form", "Module.bsl")


def _read_module_bytes():
    path = _module_path()
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except OSError:
        return None, None
    bom = raw.startswith(b"\xef\xbb\xbf")
    try:
        text = raw[3:].decode("utf-8") if bom else raw.decode("utf-8")
    except UnicodeDecodeError:
        return None, "not-utf8"
    return {"raw": raw, "text": text, "bom": bom, "path": path}, None


def plan_module(renames):
    """One module payload for this run: renamed code first, then the handler stubs.

    Both changes in one command must survive together — the stub insertion works on the
    already renamed text, so a single write carries both."""
    renames = [(old, new, kind) for old, new, kind in (renames or [])]
    if not handler_bindings and not renames:
        return None
    state, problem = _read_module_bytes()
    shown = os.path.join(os.path.dirname(resolved_form_path), "Form", "Module.bsl")
    if problem == "not-utf8":
        module_warnings.append(f"[WARN] модуль формы не в UTF-8: {shown} — заготовки не созданы")
        return None
    created = False
    if state is None:
        if not renames and os.path.basename(os.path.dirname(resolved_form_path)) != "Ext":
            module_warnings.append(f"[WARN] модуль формы не найден: {shown} — заготовки не созданы")
            return None
        if os.path.basename(os.path.dirname(resolved_form_path)) != "Ext":
            module_warnings.append(f"[WARN] модуль формы не найден: {shown} — заготовки не созданы")
            return None
        created = True
        text, bom, eol, tail = "\r\n".join(
            line for region in REGION_TEMPLATE for line in [f"#Область {region}", "", "#КонецОбласти", ""]
        ).rstrip("\r\n"), True, "\r\n", 0
        state = {"raw": b"", "text": text, "bom": True, "path": _module_path()}
    else:
        text, bom = state["text"], state["bom"]
        eol = "\r\n" if ("\r\n" in text or "\n" not in text) else "\n"
        normalized = text.replace("\r\n", "\n")
        tail = len(normalized) - len(normalized.rstrip("\n"))
        text = normalized.rstrip("\n")

    changed = created
    if renames:
        scan_result = _form_bsl.scan(text)
        spans_with_names = []
        for old, new, kind in renames:
            for span in _find_module_spans(scan_result, old, kind):
                if span.get("doubtful"):
                    continue
                spans_with_names.append((span, new))
        if spans_with_names:
            _form_bsl.rewrite_spans(scan_result, spans_with_names)
            text = "\n".join(line[:-1] if line.endswith("\r") else line
                             for line in scan_result.raw_lines)
            for span, new in spans_with_names:
                module_changes.append(
                    f"  Module.bsl:{span['line']}: '{old_name_at(scan_result, span)}' → '{new}'")
            changed = True

    lines = text.split("\n") if text else []
    status = {}
    for binding in handler_bindings:
        outline_ = _form_bsl.outline(lines)
        if any(proc["name"] == binding["handler"] for proc in outline_["procs"]):
            status[binding["handler"]] = "exists"
            continue
        stub = get_handler_stub(binding)
        if stub is None:
            status[binding["handler"]] = (
                f"не добавлено: нет сигнатуры для события '{binding['eventName']}' "
                f"({binding['xmlTag']})")
            continue
        add_stub_to_module(lines, stub, binding)
        status[binding["handler"]] = "added"
        changed = True
    if handler_bindings:
        report = [f"Handlers ({shown}{', модуль создан' if created else ''}):"]
        outline_end = _form_bsl.outline(lines)
        rows = []
        for order, binding in enumerate(handler_bindings):
            state_text = status[binding["handler"]]
            proc = next((p for p in outline_end["procs"] if p["name"] == binding["handler"]), None)
            if state_text == "added":
                rows.append((proc["start"], order, f"  + {binding['handler']} — пустая заготовка, "
                                                  f"строки {proc['start']}-{proc['end']}"))
            elif state_text == "exists":
                rows.append((proc["start"], order, f"  = {binding['handler']} — уже есть, "
                                                  f"строки {proc['start']}-{proc['end']}"))
            else:
                rows.append((10 ** 6, order, f"  ? {binding['handler']} — {state_text}"))
        for _, _, line in sorted(rows):
            report.append(line)
        module_changes.extend(report)
    if not changed:
        return None
    out = eol.join(lines) + eol * tail
    return {"text": out, "bom": bom, "path": state["path"], "created": created}


def old_name_at(scan_result, span):
    line = scan_result.raw_lines[span["line"] - 1]
    return line[span["col"]:span["col"] + span["len"]]


def _find_module_spans(scan_result, name, kind):
    """Attribute/command/parameter references in module code (canon Find-ModuleSpans)."""
    if scan_result is None:
        return []
    methods = _module_methods(scan_result)
    pattern = re.compile(r"(?<!\w)%s(?!\w)" % re.escape(name), re.IGNORECASE)
    spans = []
    for index, line in enumerate(scan_result.mask):
        if name.lower() not in line.lower():
            continue
        method = _form_bsl.method_at(methods, index + 1)
        if kind == "attribute":
            if method is not None and method.get("no_ctx"):
                continue
            for match in pattern.finditer(line):
                before = line[:match.start()]
                qualified = False
                if re.search(r"\.\s*$", before):
                    if not re.search(r"(?<![\w.])(ЭтаФорма|ЭтотОбъект|ThisForm|ThisObject)\s*\.\s*$",
                                     before, re.IGNORECASE):
                        continue
                    qualified = True
                if not qualified and method is not None and _name_is_local(scan_result, name, method):
                    continue
                spans.append({"line": index + 1, "col": match.start(), "len": len(name),
                              "qualified": qualified, "doubtful": False})
        else:
            words = ("Команды", "Commands") if kind == "command" else ("Параметры", "Parameters")
            doubtful = method is not None and (method.get("no_ctx")
                                               or _word_is_local(scan_result, words, method))
            for match in re.finditer(r"(?<!\w)(?:%s)\s*\.\s*(%s)(?!\w)"
                                     % ("|".join(words), re.escape(name)), line, re.IGNORECASE):
                spans.append({"line": index + 1, "col": match.start(1), "len": len(match.group(1)),
                              "qualified": True, "doubtful": doubtful})
    return spans


def _module_methods(scan_result):
    """Procedures with their header line and whether the form context is unavailable there."""
    cached = getattr(_module_methods, "_cache", None)
    if cached is not None and cached[0] is scan_result:
        return cached[1]
    outline_ = _form_bsl.outline(scan_result.mask)
    no_ctx_re = re.compile(r"^\s*&\s*(НаСервереБезКонтекста|НаКлиентеНаСервереБезКонтекста|"
                           r"AtServerNoContext|AtClientAtServerNoContext)(?!\w)", re.IGNORECASE)
    methods = []
    for proc in outline_["procs"]:
        no_ctx = False
        header = proc["start"] - 1
        # Annotations sit above the header: `Get-ModuleOutline` starts a procedure at its
        # first annotation line, so look upwards before scanning the body.
        above = header - 1
        while above >= 0 and re.match(r"^\s*&", scan_result.mask[above]):
            if no_ctx_re.match(scan_result.mask[above]):
                no_ctx = True
            header = above
            above -= 1
        for index in range(proc["start"] - 1, proc["end"]):
            line = scan_result.mask[index]
            if re.match(r"^\s*&", line):
                if no_ctx_re.match(line):
                    no_ctx = True
                continue
            header = index
            break
        signature, index = "", header
        while index < proc["end"]:
            signature += " " + scan_result.mask[index]
            if ")" in signature:
                break
            index += 1
        params = []
        match = re.search(r"\(([^)]*)\)", signature)
        if match:
            for part in match.group(1).split(","):
                name = re.sub(r"^\s*(Знач|Val)\s+", "", part).split("=")[0].strip()
                if name:
                    params.append(name)
        methods.append({"name": proc["name"], "start": proc["start"], "end": proc["end"],
                        "header": header + 1, "no_ctx": no_ctx, "params": params})
    _module_methods._cache = (scan_result, methods)
    return methods


def _declared_names(scan_result, name):
    """Methods where *name* is a local (parameter or `Перем`)."""
    methods = _module_methods(scan_result)
    locals_ = {}
    for method in methods:
        if name in method["params"]:
            locals_[method["name"]] = method["header"]
    for declaration in _form_bsl.var_declarations(scan_result.mask):
        if declaration["name"] != name:
            continue
        method = _form_bsl.method_at(methods, declaration["line"])
        if method is None:
            continue
        locals_.setdefault(method["name"], declaration["line"])
    return locals_


def _name_is_local(scan_result, name, method):
    return method["name"] in _declared_names(scan_result, name)


def _word_is_local(scan_result, words, method):
    return any(method["name"] in _declared_names(scan_result, word) for word in words)


def attribute_collision_warnings(new_name):
    """Warnings the canon prints when a renamed attribute collides with the module."""
    state, _ = _read_module_bytes()
    if state is None:
        return []
    scan_result = _form_bsl.scan(state["text"])
    methods = _module_methods(scan_result)
    warnings = []
    for declaration in _form_bsl.var_declarations(scan_result.mask):
        if declaration["name"] != new_name:
            continue
        if _form_bsl.method_at(methods, declaration["line"]) is None:
            warnings.append(
                f"[WARN] переменная модуля '{new_name}' совпадает с именем реквизита формы — "
                f"модуль не скомпилируется (\"Переменная с указанным именем уже определена\"); "
                f"переименуйте переменную:")
            warnings.append(f"  {_format_module_line(scan_result, declaration['line'])}")
    assigns = []
    for index, line in enumerate(scan_result.mask):
        if not re.search(r"(^|;)\s*%s\s*=" % re.escape(new_name), line, re.IGNORECASE):
            continue
        method = _form_bsl.method_at(methods, index + 1)
        if method is None or method["no_ctx"]:
            continue
        if method["name"] in _declared_names(scan_result, new_name):
            continue
        assigns.append(index + 1)
    if assigns:
        warnings.append(
            f"[WARN] '{new_name}' присваивается без объявления — это была локальная переменная, "
            f"теперь эти строки пишут в реквизит формы; объявите её (Перем) или переименуйте, "
            f"если это не задумано:")
        for line in assigns:
            warnings.append(f"  {_format_module_line(scan_result, line)}")
    return warnings


def _format_module_line(scan_result, line_number):
    line = scan_result.lines[line_number - 1] if line_number - 1 < len(scan_result.lines) else ""
    methods = _module_methods(scan_result)
    method = _form_bsl.method_at(methods, line_number)
    suffix = f" [{method['name']}]" if method else ""
    return f"Module.bsl:{line_number}{suffix}: {line.strip()}"


def add_module_candidates(header, pattern):
    """Lines of the module that may still reference a column (canon Add-ModuleCandidates)."""
    state, _problem = _read_module_bytes()
    if state is None:
        return
    scan_result = _form_bsl.scan(state["text"])
    regex = re.compile(pattern, re.IGNORECASE)
    hits = [index + 1 for index, line in enumerate(scan_result.code) if regex.search(line)]
    if not hits:
        return
    section_warnings.append(f"[WARN] {header}")
    for line in hits:
        section_warnings.append(f"  {_format_module_line(scan_result, line)}")


def module_reference_lines(name, kind="attribute"):
    """Lines of the module that still mention *name* (report, never a rewrite)."""
    state, _ = _read_module_bytes()
    if state is None:
        return []
    scan_result = _form_bsl.scan(state["text"])
    return [(span["line"], _format_module_line(scan_result, span["line"]))
            for span in _find_module_spans(scan_result, name, kind)]


PROBE_TYPE_VALUES = {"group": "vertical", "columnGroup": "vertical"}
ENUM_DEFAULTS = None


def enum_defaults():
    """Lazily read the compiler's own default table (no second copy to drift)."""
    global ENUM_DEFAULTS
    if ENUM_DEFAULTS is None:
        ENUM_DEFAULTS = _form_emit_bridge.enum_default_values()
    return ENUM_DEFAULTS


def _probe_parts(node):
    """Tags / attributes / companions of a probe — the material a `set` can change."""
    tags = {}
    companions = {}
    attributes = {}
    items = None
    for child in node:
        if not isinstance(child.tag, str):
            continue
        tag = local_name(child)
        if tag == "Events":
            continue
        if tag == "ChildItems":
            items = sorted(_strip_ids(etree.tostring(child, encoding="unicode")))
            continue
        if tag in COMPANION_TAGS and child.get("name"):
            companions[tag] = child
            continue
        text = _strip_ids(etree.tostring(child, encoding="unicode"))
        tags[tag] = tags.get(tag, "") + text
    for name, value in node.attrib.items():
        if name in ("name", "id") or name.startswith("xmlns") or "}" in name:
            continue
        attributes[name] = value
    return {"tags": tags, "companions": companions, "attributes": attributes, "items": items}


def _strip_ids(text):
    return re.sub(r'\s*id="-?\d+"', "", re.sub(r"\s+", " ", text))


def _probe_diff(base, probe):
    """What *probe* has and *base* has not (tags, attributes, companions, composition)."""
    base_parts = _probe_parts(base)
    probe_parts = _probe_parts(probe)
    tags = sorted({t for t in list(base_parts["tags"]) + list(probe_parts["tags"])
                   if base_parts["tags"].get(t) != probe_parts["tags"].get(t)})
    attributes = sorted({a for a in list(base_parts["attributes"]) + list(probe_parts["attributes"])
                         if base_parts["attributes"].get(a) != probe_parts["attributes"].get(a)})
    companions = [c for c in probe_parts["companions"]
                  if c not in base_parts["companions"]]
    items = base_parts["items"] != probe_parts["items"]
    return {"tags": tags, "attributes": attributes, "companions": companions, "items": items}


def _probe_diff_found(diff):
    return bool(diff["tags"] or diff["attributes"] or diff["companions"] or diff["items"])


def _probe_diff_present(target, diff):
    for tag in diff["tags"]:
        if target.find("f:" + tag, NS) is not None:
            return True
    for attribute in diff["attributes"]:
        if target.get(attribute) is not None:
            return True
    for companion in diff["companions"]:
        if next((c for c in target if isinstance(c.tag, str) and local_name(c) == companion), None) is not None:
            return True
    return False


def _element_set_spec(node, props):
    """DSL spec that reproduces *node*'s identity plus *props* (PS Invoke-SetProbe)."""
    tag = local_name(node)
    dsl_key = TAG_TO_DSL_KEY.get(tag)
    if dsl_key is None:
        print(f"[ERROR] у {tag} менять свойства нельзя", file=sys.stderr)
        sys.exit(1)
    name = node.get("name")
    spec = {dsl_key: PROBE_TYPE_VALUES.get(dsl_key, name), "name": name}
    data_path = node.find("f:DataPath", NS)
    if data_path is not None and data_path.text:
        spec["path"] = data_path.text.strip()
    spec.update(props)
    return spec


def _probe_element(node, props, ctx):
    spec = _element_set_spec(node, props)
    try:
        return _form_emit_bridge.element_probe(
            spec, version=_form_emit_bridge.format_version(root, resolved_form_path),
            in_cmd_bar=_in_command_bar(node),
            form_owner=_form_emit_bridge.owner_from_definition(defn),
            ext_prefix=_form_emit_bridge.extension_name_prefix(resolved_form_path),
            definition=defn)
    except _form_emit_bridge.FormEmitterError as exc:
        print(f"[ERROR] {ctx}: {exc}", file=sys.stderr)
        sys.exit(1)


def _in_command_bar(node):
    parent = node.getparent()
    while parent is not None:
        if isinstance(parent.tag, str) and local_name(parent) in COMPANION_TAGS + ("ButtonGroup",):
            return True
        parent = parent.getparent()
    return False


def _element_owners(node):
    parent = node.getparent()
    return parent


def _apply_probe_diff(target, probe, diff):
    """Write the tags / attributes / companions of *probe* that the diff names."""
    for tag in diff["tags"]:
        for old in target.findall("f:" + tag, NS):
            target.remove(old)
        for child in probe.findall("f:" + tag, NS):
            target.append(_clone_bare(child))
    parent_tag = local_name(target)
    order = _form_emit_bridge.section_child_order().get(parent_tag, [])
    if order:
        children = [c for c in target if isinstance(c.tag, str)]

        def rank(child):
            tag = local_name(child)
            if tag == "Settings" and _attr(child, "type", NS_XSI) == "DynamicList":
                tag = "Settings#DynamicList"
            return order.index(tag) if tag in order else len(order)

        for child in children:
            target.remove(child)
        for child in sorted(children, key=rank):
            target.append(child)
    for attribute in diff["attributes"]:
        if probe.get(attribute) is None:
            if target.get(attribute) is not None:
                del target.attrib[attribute]
        else:
            target.set(attribute, probe.get(attribute))
    for companion in diff["companions"]:
        old = next((c for c in target if isinstance(c.tag, str) and local_name(c) == companion), None)
        new = next(c for c in probe if isinstance(c.tag, str) and local_name(c) == companion)
        if old is not None:
            target.remove(old)
        target.append(_clone_bare(new))
    indent = get_child_indent(parent_tag and target.getparent()) or "\t\t"
    _reindent(target, indent, target.tail)


def _remove_diff(target, diff):
    for tag in diff["tags"]:
        for old in target.findall("f:" + tag, NS):
            target.remove(old)
    for attribute in diff["attributes"]:
        if target.get(attribute) is not None:
            del target.attrib[attribute]
    for companion in diff["companions"]:
        for old in [c for c in target if isinstance(c.tag, str) and local_name(c) == companion]:
            target.remove(old)
    indent = get_child_indent(target.getparent()) or "\t\t"
    _reindent(target, indent, target.tail)


def _line_indent(node):
    """Indentation of *node*'s own opening line (the whitespace that precedes it)."""
    previous = node.getprevious()
    parent = node.getparent()
    text = previous.tail if previous is not None else (parent.text if parent is not None else None)
    match = re.search(r"\n(\t+)$", text or "")
    return match.group(1) if match else ""


def _prepare_block(node):
    """Give *node* multi-line content when it was written compact; returns the child indent."""
    parent = node.getparent()
    own = _line_indent(node) or (_container_child_indent(parent) if parent is not None else "\t")
    indent = own + "\t"
    inline = node.text is None or "\n" not in (node.text or "")
    if inline and (len(node) == 0 or True):
        if (node.text or "").strip() == "":
            node.text = "\n" + indent
        kids = [c for c in node if isinstance(c.tag, str)]
        for index, child in enumerate(kids):
            _reindent(child, indent, "\n" + (own if index == len(kids) - 1 else indent))
        if not kids:
            node.text = "\n" + indent
    return indent


def _element_events(node, props, ctx):
    """`on` / `handlers` / `events` of an element: bind, replace or unbind (canon)."""
    tag = local_name(node)
    name = node.get("name")
    pairs = []
    removals = []
    if "handlers" in props and "on" not in props:
        print(f"[ERROR] {ctx}: handlers задаются вместе с on", file=sys.stderr)
        sys.exit(1)
    if "on" in props:
        on = props["on"]
        handlers_map = props.get("handlers") or {}
        for item in (on if isinstance(on, list) else [on]):
            if isinstance(item, dict):
                event = resolve_event_name(tag, str(item.get("event") or ""), ctx)
                handler = str(item.get("handler") or "")
                call_type = normalize_call_type(item.get("callType"), name, event)
            else:
                event = resolve_event_name(tag, str(item), ctx)
                handler = str(handlers_map.get(event) or "")
                call_type = ""
            # In an extension a handler without callType is read as Before and written back so
            # (canon Add-ElementEvents): the convention name carries the suffix from that.
            if not call_type and is_extension:
                call_type = "Before"
            if not handler:
                handler = get_handler_name(name, event, tag, call_type, _ext_prefix)
            pairs.append({"name": event, "handler": handler, "callType": call_type})
    if "events" in props:
        events = props["events"]
        if isinstance(events, list):
            for item in events:
                if isinstance(item, dict):
                    event = resolve_event_name(tag, str(item.get("event") or ""), ctx)
                    handler = str(item.get("handler") or "")
                    call_type = normalize_call_type(item.get("callType"), name, event)
                else:
                    event = resolve_event_name(tag, str(item), ctx)
                    handler = ""
                    call_type = ""
                if not call_type and is_extension:
                    call_type = "Before"
                if not handler:
                    entry = _catalog_entry(tag, event)
                    if not entry:
                        print(f"[ERROR] {ctx}: у события {event} нет имени по конвенции — "
                              "укажите обработчик", file=sys.stderr)
                        sys.exit(1)
                    handler = get_handler_name(name, event, tag, call_type, _ext_prefix)
                pairs.append({"name": event, "handler": handler, "callType": call_type})
        elif isinstance(events, dict):
            for event_name, value in events.items():
                event = resolve_event_name(tag, event_name, ctx)
                values = value if isinstance(value, list) else [value]
                if not values:
                    print(f"[ERROR] {ctx}: событие {event} — пустой список; чтобы снять "
                          "обработчик, укажите null", file=sys.stderr)
                    sys.exit(1)
                for entry in values:
                    if isinstance(entry, dict):
                        handler = str(entry.get("handler") or "")
                        call_type = normalize_call_type(entry.get("callType"), name, event)
                    else:
                        handler = "" if entry is None else str(entry)
                        call_type = ""
                    if not handler:
                        removals.append((event, call_type))
                        continue
                    if not call_type and is_extension:
                        call_type = "Before"
                    pairs.append({"name": event, "handler": handler, "callType": call_type})
        else:
            print(f"[ERROR] {ctx}: events — объект {{ Событие: обработчик }} или список событий",
                  file=sys.stderr)
            sys.exit(1)
    for event, call_type in removals:
        hits = _remove_event_bindings(node, event, call_type)
        if not hits:
            suffix = f"[{call_type}]" if call_type else ""
            print(f"[ERROR] {ctx}: событие {event}{suffix} у '{name}' не обрабатывается — "
                  "снимать нечего", file=sys.stderr)
            sys.exit(1)
        for hit in hits:
            section_changes.append(f"  - {name}: событие {event} → {hit}")
            add_left_handlers([hit])
    if not pairs:
        return
    test_event_pairs(pairs, tag, name, table_source(node) if tag == "Table" else "")
    for pair in pairs:
        register_handler(pair["handler"], "element", tag, pair["name"])
    ordered = sorted(pairs, key=lambda p: event_rank(tag, p["name"], p["callType"]))
    child_indent = _prepare_block(node)
    section = node.find("f:Events", NS)
    if section is None:
        section = etree.Element(f"{{{FORM_NS}}}Events")
        _append_child(node, section, child_indent)
        _reindent(section, child_indent, section.tail)
    for pair in ordered:
        existing = next((e for e in section.findall("f:Event", NS)
                         if e.get("name") == pair["name"]
                         and (e.get("callType") or "") == pair["callType"]), None)
        if existing is not None:
            old = (existing.text or "").strip()
            if old == pair["handler"]:
                section_changes.append(f"  = {name}: событие {pair['name']} → "
                                       f"{pair['handler']} уже привязано")
                continue
            existing.text = pair["handler"]
            add_left_handlers([old])
            section_changes.append(f"  ~ {name}: событие {pair['name']}: {old} → {pair['handler']}")
            continue
        event_node = etree.Element(f"{{{FORM_NS}}}Event")
        event_node.set("name", pair["name"])
        if pair["callType"]:
            event_node.set("callType", pair["callType"])
        event_node.text = pair["handler"]
        _append_child(section, event_node)
        section_changes.append(f"  + {name}: событие {pair['name']} → {pair['handler']}")
    _sort_events(section, tag)


def _sort_events(section, xml_tag, indent=None):
    events = [e for e in section if isinstance(e.tag, str)]
    order = {id(e): index for index, e in enumerate(events)}
    ordered = sorted(events, key=lambda e: (event_rank(xml_tag, e.get("name"),
                                                       e.get("callType") or ""),
                                            order[id(e)]))
    for event_node in events:
        section.remove(event_node)
    parent_indent = indent if indent is not None else (_line_indent(section) or "\t")
    child_indent = parent_indent + "\t"
    section.text = "\n" + child_indent
    for index, event_node in enumerate(ordered):
        section.append(event_node)
        event_node.tail = "\n" + (parent_indent if index == len(ordered) - 1 else child_indent)


def _remove_event_bindings(owner, event, call_type):
    section = owner.find("f:Events", NS)
    if section is None:
        return []
    hits = []
    for node in list(section.findall("f:Event", NS)):
        if node.get("name") != event:
            continue
        if call_type and (node.get("callType") or "") != call_type:
            continue
        hits.append((node.text or "").strip())
        section.remove(node)
    if hits and len(section) == 0:
        _detach(section)
    return hits


def _form_events(spec):
    """Canonical `events` at the form level: bind, replace or unbind."""
    pairs, removals = [], []
    if isinstance(spec, list):
        for item in spec:
            if isinstance(item, dict):
                event = resolve_event_name("Form", str(item.get("event") or ""), "Form events")
                handler = str(item.get("handler") or "")
                call_type = normalize_call_type(item.get("callType"), "Форма", event)
            else:
                event = resolve_event_name("Form", str(item), "Form events")
                handler = ""
                call_type = ""
            if not call_type and is_extension:
                call_type = "Before"
            if not handler:
                if not _catalog_entry("Form", event):
                    print(f"[ERROR] events: у события формы {event} укажите имя обработчика — "
                          "имени по конвенции для него нет", file=sys.stderr)
                    sys.exit(1)
                handler = get_handler_name("", event, "Form", call_type, _ext_prefix)
            pairs.append({"name": event, "handler": handler, "callType": call_type})
    elif isinstance(spec, dict):
        for event_name, value in spec.items():
            event = resolve_event_name("Form", event_name, "Form events")
            values = value if isinstance(value, list) else [value]
            if not values:
                print(f"[ERROR] events: событие формы {event} — пустой список; чтобы снять "
                      "обработчик, укажите null", file=sys.stderr)
                sys.exit(1)
            for entry in values:
                if isinstance(entry, dict):
                    handler = str(entry.get("handler") or "")
                    call_type = normalize_call_type(entry.get("callType"), "Форма", event)
                else:
                    handler = "" if entry is None else str(entry)
                    call_type = ""
                if not handler:
                    removals.append((event, call_type))
                    continue
                if not call_type and is_extension:
                    call_type = "Before"
                pairs.append({"name": event, "handler": handler, "callType": call_type})
    else:
        print("[ERROR] events — объект { Событие: обработчик } или список событий", file=sys.stderr)
        sys.exit(1)
    for event, call_type in removals:
        hits = _remove_event_bindings(root, event, call_type)
        if not hits:
            suffix = f"[{call_type}]" if call_type else ""
            print(f"[ERROR] events: событие формы {event}{suffix} не обрабатывается — "
                  "снимать нечего", file=sys.stderr)
            sys.exit(1)
        for hit in hits:
            section_changes.append(f"  - событие формы {event} → {hit}")
            add_left_handlers([hit])
    if not pairs:
        return
    test_event_pairs(pairs, "Form", "")
    for pair in pairs:
        register_handler(pair["handler"], "form", "Form", pair["name"])
    section = root.find("f:Events", NS)
    if section is None:
        section = etree.Element(f"{{{FORM_NS}}}Events")
        _insert_root_node(section)
        section = root.find("f:Events", NS)
    ordered = sorted(pairs, key=lambda p: event_rank("Form", p["name"], p["callType"]))
    for pair in ordered:
        existing = next((e for e in section.findall("f:Event", NS)
                         if e.get("name") == pair["name"]
                         and (e.get("callType") or "") == pair["callType"]), None)
        if existing is not None:
            old = (existing.text or "").strip()
            if old == pair["handler"]:
                section_changes.append(f"  = событие формы {pair['name']} → {pair['handler']} "
                                       "уже привязано")
                continue
            existing.text = pair["handler"]
            add_left_handlers([old])
            section_changes.append(f"  ~ событие формы {pair['name']}: {old} → {pair['handler']}")
            continue
        event_node = etree.Element(f"{{{FORM_NS}}}Event")
        event_node.set("name", pair["name"])
        if pair["callType"]:
            event_node.set("callType", pair["callType"])
        event_node.text = pair["handler"]
        _append_child(section, event_node)
        section_changes.append(f"  + событие формы {pair['name']} → {pair['handler']}")
    _sort_events(section, "Form")


def resolve_unbound_handlers():
    """Handlers detached in this run that the form no longer binds."""
    if not left_handlers:
        return
    bound = set()
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        if local_name(node) in ("Event", "Action"):
            if any(local_name(a) == "BaseForm" for a in node.iterancestors()):
                continue
            bound.add((node.text or "").strip().lower())
    for handler in left_handlers:
        if handler.lower() not in bound:
            removal_notes.append(f"  {handler} — обработчик больше не привязан, удалите если не нужен")


def _element_set(op, idx):
    """Canonical `set`: one node's properties, written by the compiler's own emitter."""
    ctx = f"elements[{idx}] set"
    values = op.get("set")
    names = values if isinstance(values, list) else [values]
    if not names or any(not n for n in names):
        print(f"[ERROR] {ctx}: укажи имя элемента или список имён", file=sys.stderr)
        sys.exit(1)
    props = {k: v for k, v in op.items() if k != "set"}
    if not props:
        print(f"[ERROR] {ctx}: не указано, что менять", file=sys.stderr)
        sys.exit(1)
    for name in names:
        node = _find_any_element(str(name))
        if node is None:
            print(f"[ERROR] {ctx}: элемент '{name}' не найден в форме", file=sys.stderr)
            sys.exit(1)
        tag = local_name(node)
        call_ctx = f"{ctx} '{name}'"
        if tag not in TAG_TO_DSL_KEY:
            print(f"[ERROR] {call_ctx}: у {tag} менять свойства нельзя", file=sys.stderr)
            sys.exit(1)
        removals = []
        applies = []
        events_props = {k: props[k] for k in ("on", "handlers", "events") if k in props}
        if events_props:
            _element_events(node, events_props, call_ctx)
            props = {k: v for k, v in props.items() if k not in events_props}
            if not props:
                continue
        for key, value in props.items():
            if key in ELEMENT_SET_FORBIDDEN:
                print(f"[ERROR] {call_ctx}: '{key}' через set не меняется", file=sys.stderr)
                sys.exit(1)
            if key in ELEMENT_POSITION_KEYS:
                print(f"[ERROR] {call_ctx}: '{key}' — место элемента меняет move, не set",
                      file=sys.stderr)
                sys.exit(1)
            if key in DSL_TAG_TO_KEY or key == "autoCmdBar":
                print(f"[ERROR] {call_ctx}: '{key}' — ключ типа элемента; тип через set не меняется",
                      file=sys.stderr)
                sys.exit(1)
            rest = {k: v for k, v in props.items()
                    if k != key and v is not None and k not in ("on", "handlers", "events")}
            without = _probe_element(node, rest, call_ctx)
            if value is None:
                full_spec = dict(rest)
                full_spec[key] = True
                try:
                    full_true = _probe_element(node, full_spec, call_ctx)
                    full_false = _probe_element(node, {**rest, key: False}, call_ctx)
                except SystemExit:
                    raise
                diff = _probe_diff(without, full_true)
                if not _probe_diff_found(diff):
                    diff = _probe_diff(without, full_false)
                if not _probe_diff_found(diff):
                    print(f"[ERROR] {call_ctx}: '{key}' сбросить нельзя — неизвестное свойство "
                          "или у него нет значения по умолчанию; укажите значение", file=sys.stderr)
                    sys.exit(1)
                if _probe_diff_present(node, diff):
                    removals.append(diff)
                    section_changes.append(f"  * {name}: {key} сброшено")
                else:
                    section_changes.append(f"  = {name}: {key} — уже по умолчанию")
                continue
            spec_props = dict(rest)
            spec_props[key] = value
            full = _probe_element(node, spec_props, call_ctx)
            diff = _probe_diff(without, full)
            if _probe_diff_found(diff):
                if diff["items"]:
                    print(f"[ERROR] {call_ctx}: '{key}' меняет состав '{name}' — элементы "
                          "добавляются отдельными операциями", file=sys.stderr)
                    sys.exit(1)
                for tag_name in diff["tags"]:
                    if tag_name in PROBE_LOCKED_TAGS:
                        print(f"[ERROR] {call_ctx}: '{key}' меняет {tag_name} — привязка и тип "
                              "элемента через set не меняются", file=sys.stderr)
                        sys.exit(1)
                if not diff["tags"] and not diff["attributes"] and not diff["companions"]:
                    print(f"[ERROR] {call_ctx}: '{key}' не распознано", file=sys.stderr)
                    sys.exit(1)
                applies.append((diff, full))
                section_changes.append(f"  * {name}: {key}{format_set_value(value)} → "
                                       f"{', '.join(probe_diff_label(diff))}")
                continue
            if isinstance(value, bool):
                opposite = _probe_element(node, {**rest, key: (not value)}, call_ctx)
                inverse = _probe_diff(without, opposite)
                if _probe_diff_found(inverse):
                    if _probe_diff_present(node, inverse):
                        removals.append(inverse)
                        section_changes.append(f"  * {name}: {key}={str(value).lower()} — умолчание "
                                               f"платформы, {', '.join(inverse['tags'])} не пишется")
                    else:
                        section_changes.append(f"  = {name}: {key}={str(value).lower()} — уже по умолчанию")
                    continue
            print(f"[ERROR] {call_ctx}: '{key}' к {tag} не применимо или значение совпадает "
                  "с умолчанием (чтобы вернуть умолчание — null); доступно: "
                  f"{', '.join(applicable_set_keys(tag))} и остальные ключи элемента из "
                  "form-compile", file=sys.stderr)
            sys.exit(1)
        # Everything is checked: only now the node changes.
        for diff in removals:
            _remove_diff(node, diff)
        for diff, probe in applies:
            _apply_probe_diff(node, probe, diff)
        # The platform does not write a default enum value: a carried tag with it goes.
        for child in [c for c in node if isinstance(c.tag, str)]:
            if len(child):
                continue
            key = f"{tag}.{local_name(child)}"
            if enum_defaults().get(key) == (child.text or "").strip():
                node.remove(child)


def _auto_cmd_bar(op, idx):
    """Canonical `autoCmdBar`: autofill / horizontalAlign / buttons of the form's command bar."""
    ctx = f"elements[{idx}] autoCmdBar"
    bar = root.find("f:AutoCommandBar", NS)
    if bar is None:
        print(f"[ERROR] {ctx}: у формы нет командной панели", file=sys.stderr)
        sys.exit(1)
    extra = set(op) - {"autoCmdBar", "children", "autofill", "horizontalAlign"}
    if extra:
        print(f"[ERROR] {ctx}: лишние ключи {sorted(extra)}", file=sys.stderr)
        sys.exit(1)
    changes = []
    if "autofill" in op:
        value = op["autofill"]
        if value is None:
            print(f"[ERROR] {ctx}: autofill — true или false", file=sys.stderr)
            sys.exit(1)
        if isinstance(value, str):
            value = value.strip().lower() in ("true", "1", "yes", "да")
        tag = bar.find("f:Autofill", NS)
        text = "true" if value else "false"
        if tag is None:
            tag = etree.SubElement(bar, f"{{{FORM_NS}}}Autofill")
            tag.text = text
        else:
            tag.text = text
        changes.append(f"  * {bar.get('name')}: autofill={text} → Autofill")
    if op.get("horizontalAlign"):
        tag = bar.find("f:HorizontalAlign", NS)
        text = str(op["horizontalAlign"])
        if tag is None:
            tag = etree.SubElement(bar, f"{{{FORM_NS}}}HorizontalAlign")
        tag.text = text
        changes.append(f"  * {bar.get('name')}: horizontalAlign={text} → HorizontalAlign")
    children = op.get("children") or []
    if not isinstance(children, list):
        print(f"[ERROR] {ctx}: children — список кнопок, групп кнопок или подменю", file=sys.stderr)
        sys.exit(1)
    for child in children:
        if not isinstance(child, dict):
            print(f"[ERROR] {ctx}: в children — не элемент (нужна кнопка, группа кнопок или подменю)",
                  file=sys.stderr)
            sys.exit(1)
        for position in ("into", "after", "before", "first"):
            if position in child:
                print(f"[ERROR] {ctx}: у кнопок в children нет позиции — они встают в конец панели "
                      "по порядку", file=sys.stderr)
                sys.exit(1)
        if dsl_type_key(child) is None:
            print(f"[ERROR] {ctx}: в children — не элемент (нужна кнопка, группа кнопок или подменю)",
                  file=sys.stderr)
            sys.exit(1)
    for child in children:
        single = dict(child)
        single["_into_name"] = bar.get("name")
        _add_element_to_container(single, ctx)
    changes.extend(f"  + {get_element_name(c, dsl_type_key(c))}: кнопка панели" for c in children)
    section_changes.extend(changes)


def _find_container_node(name):
    """Named node that can hold children: a group/table/bar/menu by its name."""
    for candidate in root.iter():
        if not isinstance(candidate.tag, str) or candidate.get("name") != name:
            continue
        if local_name(candidate) in COMPANION_TAGS or local_name(candidate) in (
                "UsualGroup", "ButtonGroup", "Table", "Page", "Pages", "ColumnGroup",
                "CommandBar", "Popup", "Button"):
            return candidate
    return None


def _add_element_to_container(spec, ctx):
    """Add one element under an explicit container (canonical autoCmdBar child)."""
    global next_elem_id
    spec = dict(spec)
    into = spec.pop("_into_name", spec.get("into", None))
    spec.pop("into", None)
    holder = _find_container_node(str(into)) if into else None
    if holder is None:
        print(f"[ERROR] {ctx}: контейнер '{into}' не найден", file=sys.stderr)
        sys.exit(1)
    tag = local_name(holder)
    in_bar = tag in ("AutoCommandBar", "CommandBar", "ContextMenu") or tag == "Popup"
    container = holder
    if not in_bar:
        container = holder.find("f:ChildItems", NS)
        if container is None:
            container = etree.SubElement(holder, f"{{{FORM_NS}}}ChildItems")
    indent = get_child_indent(container) or "\t\t"
    try:
        lines, next_elem_id = _form_emit_bridge.emit_elements(
            [spec], indent, next_id=next_elem_id,
            existing_names=_form_emit_bridge.existing_element_names(root),
            version=_form_emit_bridge.format_version(root, resolved_form_path),
            form_owner=_form_emit_bridge.owner_from_definition(defn),
            ext_prefix=_form_emit_bridge.extension_name_prefix(resolved_form_path),
            definition=defn, in_cmd_bar=in_bar)
    except _form_emit_bridge.FormEmitterError as exc:
        print(f"[ERROR] {ctx}: {exc}", file=sys.stderr)
        sys.exit(1)
    xml_lines.clear()
    X(f"<_F {ALL_NS_DECL}>")
    xml_lines.extend(lines)
    X("</_F>")
    add_into_container_nodes(container, parse_fragment("\n".join(xml_lines)), indent)


def add_into_container_nodes(container, fragment, indent):
    root_indent = get_child_indent(root) or "\t"
    closing = "\n" + (root_indent if container is root.find("f:ChildItems", NS) or container is root
                       else (indent[:-1] if len(indent) > 1 else "\t"))
    for node in import_element_nodes(fragment):
        if (container.text or "").strip() == "" and len(container) == 0:
            container.text = "\n" + indent
        container.append(node)
        node.tail = closing


def next_elem_id_of():
    """Id the next added element must take: the form's max + 1 (the compiler seeds from it)."""
    best = 0
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        try:
            best = max(best, int(node.get("id") or 0))
        except ValueError:
            pass
    return best + 1


def _find_any_element(name):
    for candidate in root.iter():
        if not isinstance(candidate.tag, str) or candidate.get("name") != name:
            continue
        parent = candidate.getparent()
        if parent is not None and local_name(parent) == "ChildItems":
            return candidate
    return None


def _container_of(name):
    node = _find_any_element(name)
    return node.getparent() if node is not None else None


CONTAINER_TAGS = ("UsualGroup", "Page", "Pages", "Table", "ColumnGroup", "CommandBar",
                  "AutoCommandBar", "ButtonGroup", "Popup", "ContextMenu")
BAR_TAGS = ("CommandBar", "AutoCommandBar", "ButtonGroup", "Popup", "ContextMenu")
BAR_ITEM_TAGS = ("Button", "ButtonGroup", "Popup")
ADDITION_TAGS = ("SearchStringAddition", "ViewStatusAddition", "SearchControlAddition")
TABLE_ITEM_TAGS = ("InputField", "CheckBoxField", "LabelField", "PictureField", "ColumnGroup")


def _nearest_table(node, inclusive):
    current = node if inclusive else (node.getparent() if node is not None else None)
    while current is not None:
        if isinstance(current.tag, str) and local_name(current) == "Table":
            return current
        current = current.getparent()
    return None


def _is_inside(node, ancestor):
    current = node
    while current is not None:
        if current is ancestor:
            return True
        current = current.getparent()
    return False


def _container_label(container):
    if container is root:
        return "форма"
    name = container.get("name")
    return f"{local_name(container)} '{name}'" if name else local_name(container)


def assert_placement(dsl_key, name, node, container, ctx):
    """Canonical Assert-Placement: which element type may sit in which container."""
    tag = DSL_TAG_TO_KEY.get(dsl_key, dsl_key)
    is_root = container is root
    container_tag = "Form" if is_root else local_name(container)
    label = _container_label(container)
    if not is_root and container_tag not in CONTAINER_TAGS:
        print(f"[ERROR] {ctx}: '{label}' ({container_tag}) не контейнер — в него нельзя положить "
              "элемент", file=sys.stderr)
        sys.exit(1)
    if node is not None and _is_inside(container, node):
        print(f"[ERROR] {ctx}: '{name}' нельзя перенести внутрь самого себя — '{label}' лежит "
              f"внутри '{name}'", file=sys.stderr)
        sys.exit(1)
    if tag == "Page" and container_tag != "Pages":
        print(f"[ERROR] {ctx}: страница '{name}' может лежать только в группе страниц (Pages), "
              f"а '{label}' — {container_tag}", file=sys.stderr)
        sys.exit(1)
    if container_tag == "Pages" and tag != "Page":
        print(f"[ERROR] {ctx}: в группе страниц '{label}' лежат только страницы (Page), а "
              f"'{name}' — {tag}", file=sys.stderr)
        sys.exit(1)
    if container_tag in BAR_TAGS and tag not in BAR_ITEM_TAGS and tag not in ADDITION_TAGS:
        print(f"[ERROR] {ctx}: в командной панели '{label}' лежат только кнопки, группы кнопок, "
              f"подменю и дополнения таблицы, а '{name}' — {tag}", file=sys.stderr)
        sys.exit(1)
    if tag in ("ButtonGroup", "Popup") and container_tag not in BAR_TAGS:
        print(f"[ERROR] {ctx}: '{name}' ({tag}) лежит только в командной панели, контекстном меню, "
              f"подменю или группе кнопок, а '{label}' — {container_tag}", file=sys.stderr)
        sys.exit(1)
    if tag == "ColumnGroup" and _nearest_table(container, True) is None:
        print(f"[ERROR] {ctx}: группа колонок '{name}' может лежать только внутри таблицы",
              file=sys.stderr)
        sys.exit(1)
    in_table = None if is_root else _nearest_table(container, True)
    if in_table is not None and container_tag not in BAR_TAGS and tag not in TABLE_ITEM_TAGS:
        print(f"[ERROR] {ctx}: в таблице '{in_table.get('name')}' лежат только колонки "
              f"(поля и группы колонок), а '{name}' — {tag}", file=sys.stderr)
        sys.exit(1)
    if node is not None and tag not in BAR_ITEM_TAGS:
        source = _nearest_table(node, False)
        destination = None if is_root else _nearest_table(container, True)
        if source is not destination:
            if source is not None:
                print(f"[ERROR] {ctx}: '{name}' принадлежит таблице '{source.get('name')}' — "
                      "вынести его за её пределы или в другую таблицу нельзя", file=sys.stderr)
                sys.exit(1)
            print(f"[ERROR] {ctx}: '{name}' не принадлежит таблице — внутрь таблицы "
                  f"'{destination.get('name')}' его перенести нельзя", file=sys.stderr)
            sys.exit(1)


def _move_elements(op, idx):
    ctx = f"elements[{idx}] move"
    extra = set(op) - {"move", "after", "before", "into", "first"}
    if extra:
        print(f"[ERROR] {ctx}: лишние ключи {sorted(extra)}", file=sys.stderr)
        sys.exit(1)
    values = op.get("move")
    names = values if isinstance(values, list) else [values]
    if not names or any(not n for n in names):
        print(f"[ERROR] {ctx}: укажи имя элемента или список имён", file=sys.stderr)
        sys.exit(1)
    nodes = []
    seen = set()
    for name in names:
        if str(name) in seen:
            print(f"[ERROR] {ctx}: '{name}' указан дважды", file=sys.stderr)
            sys.exit(1)
        seen.add(str(name))
        node = _find_any_element(str(name))
        if node is None:
            print(f"[ERROR] {ctx}: элемент '{name}' не найден в форме", file=sys.stderr)
            sys.exit(1)
        nodes.append(node)
    positions = [k for k in ("after", "before", "into", "first") if k in op]
    if len(positions) > 1 and positions != ["into", "first"]:
        print(f"[ERROR] {ctx}: позиция — что-то одно из after / before / into / first",
              file=sys.stderr)
        sys.exit(1)
    into = op.get("into")
    anchor_name = op.get("after") or op.get("before")
    if into:
        holder = _find_any_element(str(into))
        if holder is None:
            print(f"[ERROR] {ctx}: контейнер '{into}' не найден", file=sys.stderr)
            sys.exit(1)
        container = holder.find("f:ChildItems", NS)
        if container is None:
            container = etree.SubElement(holder, f"{{{FORM_NS}}}ChildItems")
    elif anchor_name:
        container = _container_of(str(anchor_name))
        if container is None:
            print(f"[ERROR] {ctx}: якорь '{anchor_name}' не найден", file=sys.stderr)
            sys.exit(1)
    else:
        container = root.find("f:ChildItems", NS)
        if container is None:
            container = etree.Element(f"{{{FORM_NS}}}ChildItems")
            _insert_root_node(container)
            container = root.find("f:ChildItems", NS)
    anchor = None
    if anchor_name:
        anchor = next((c for c in container
                       if isinstance(c.tag, str) and c.get("name") == str(anchor_name)), None)
        if anchor is None:
            print(f"[ERROR] {ctx}: якорь '{anchor_name}' не в целевом контейнере",
                  file=sys.stderr)
            sys.exit(1)
    for node in nodes:
        if node is anchor:
            print(f"[ERROR] {ctx}: '{node.get('name')}' не может быть якорем собственного переноса",
                  file=sys.stderr)
            sys.exit(1)
        key = TAG_TO_DSL_KEY.get(local_name(node))
        if key is None:
            print(f"[ERROR] {ctx}: '{node.get('name')}' — служебный узел "
                  f"({local_name(node)}) своего элемента, переносится только вместе с ним",
                  file=sys.stderr)
            sys.exit(1)
        placement_container = container.getparent() if local_name(container) == "ChildItems" \
            else container
        assert_placement(key, node.get("name"), node, placement_container, ctx)
    indent = _container_child_indent(container)
    root_indent = get_child_indent(root) or "\t"
    for node in nodes:
        name = node.get("name")
        if node.getparent() is not container:
            _detach(node)
        if anchor is not None:
            if op.get("before"):
                anchor.addprevious(node)
            else:
                anchor.addnext(node)
                anchor = node
        elif op.get("first"):
            first = next((c for c in container if isinstance(c.tag, str) and c is not node), None)
            if first is not None:
                first.addprevious(node)
            elif node.getparent() is not container:
                container.append(node)
        elif node.getparent() is not container:
            container.append(node)
        last = next((c for c in reversed(container) if isinstance(c.tag, str)), None)
        closing = root_indent if container is root.find("f:ChildItems", NS) \
            else (indent[:-1] if len(indent) > 1 else "\t")
        _reindent(node, indent, "\n" + (closing if last is node else indent))
        section_changes.append(f"  ~ элемент {name}: перенесён")


added_elems = []
companion_count = 0

elements_list = element_additions
if elements_list:
    # Resolve target container
    target_ci = None
    into_name = defn.get("into")
    after_name = defn.get("after")

    if into_name:
        target_group = find_element(root_ci, into_name)
        if target_group is None:
            print(f"[ERROR] Target group '{into_name}' not found")
            sys.exit(1)
        target_ci = target_group.find("f:ChildItems", NS)
        if target_ci is None:
            # Create ChildItems for the group
            target_ci = etree.SubElement(target_group, f"{{{FORM_NS}}}ChildItems")
    elif after_name:
        after_elem = find_element(root_ci, after_name)
        if after_elem is None:
            print(f"[ERROR] Element '{after_name}' not found")
            sys.exit(1)
        target_ci = after_elem.getparent()
    else:
        target_ci = root_ci

    if target_ci is None:
        # Create ChildItems section in form — insert after Events or AutoCommandBar
        target_ci = etree.Element(f"{{{FORM_NS}}}ChildItems")
        insert_after = root.find("f:Events", NS)
        if insert_after is None:
            insert_after = root.find("f:AutoCommandBar", NS)
        insert_root_section(target_ci, insert_after)
        root_ci = target_ci

    # Canonical element moves run before the additions of this definition. Each move
    # is checked whole (names exist, anchors exist) before anything is detached.
    move_ops = [op for op in elements_list if isinstance(op, dict) and "move" in op]
    if move_ops:
        for move_index, op in enumerate(move_ops):
            _move_elements(op, move_index)
        elements_list = [op for op in elements_list if not (isinstance(op, dict) and "move" in op)]
        if elements_list:
            target_ci = target_ci if target_ci is not None else root.find("f:ChildItems", NS)

    # Canonical order: the list runs in place, so a `set` that follows an addition sees
    # the element the addition just created. Runs of additions keep the batch emitter
    # (shared compiler state, companion ids); set / autoCmdBar run where they stand.
    element_chunks = []
    for element_op in elements_list:
        if not isinstance(element_op, dict):
            print("[ERROR] elements: операция — объект", file=sys.stderr)
            sys.exit(1)
        actions = [k for k in ("move", "set", "remove", "autoCmdBar") if k in element_op]
        if len(actions) > 1:
            print(f"[ERROR] elements: одна запись — одно действие, а здесь "
                  f"{' и '.join(actions)}", file=sys.stderr)
            sys.exit(1)
        if actions and actions[0] == "autoCmdBar":
            element_chunks.append(("autoCmdBar", [element_op]))
        elif actions and actions[0] == "set":
            element_chunks.append(("set", [element_op]))
        elif actions:
            element_chunks.append((actions[0], [element_op]))
        else:
            if element_chunks and element_chunks[-1][0] == "add":
                element_chunks[-1][1].append(element_op)
            else:
                element_chunks.append(("add", [element_op]))
    add_ops = [op for kind, ops in element_chunks if kind == "add" for op in ops]

    # Detect indent level
    child_indent = get_child_indent(target_ci)

    # Имена элементов уникальны (требование 1С). Сначала — внутри самого JSON-определения
    # (рекурсивно по children/columns).
    def _walk_elem_names(el, seen):
        tk = dsl_type_key(el)
        if tk:
            _assert_edit_unique(get_element_name(el, tk), seen, "element name")
        for c in el.get("children", []):
            _walk_elem_names(c, seen)
        for c in el.get("columns", []):
            _walk_elem_names(c, seen)

    dsl_elem_names = set()
    for el in add_ops:
        _walk_elem_names(el, dsl_elem_names)

    # Затем — против уже существующих элементов формы (дубль = битый XML, форма не откроется).
    for el in add_ops:
        type_key = dsl_type_key(el)
        if not type_key:
            print("[ERROR] elements: не понять действие — нужен тип элемента (input, group, …), "
                  "move, set, remove или autoCmdBar", file=sys.stderr)
            sys.exit(1)
        if type_key:
            el_name = get_element_name(el, type_key)
            existing = find_element(root_ci, el_name) if root_ci is not None else None
            if existing is not None:
                print(f"[ERROR] Element '{el_name}' already exists in form (id={existing.get('id')}) — element names must be unique")
                sys.exit(1)

    # Remember starting element ID for companion counting
    start_elem_id = next_elem_id

    def emit_additions(batch):
        """Emit and insert one run of additions; returns the new id counter."""
        global next_elem_id, after_name
        try:
            bridge_lines, next_elem_id = _form_emit_bridge.emit_elements(
                batch, child_indent,
                next_id=next_elem_id,
                existing_names=_form_emit_bridge.existing_element_names(root),
                version=_form_emit_bridge.format_version(root, resolved_form_path),
                form_owner=_form_emit_bridge.owner_from_definition(defn),
                ext_prefix=_form_emit_bridge.extension_name_prefix(resolved_form_path),
                definition=defn)
        except _form_emit_bridge.FormEmitterError as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            sys.exit(1)
        xml_lines.clear()
        X(f"<_F {ALL_NS_DECL}>")
        xml_lines.extend(bridge_lines)
        X("</_F>")
        frag_root = parse_fragment("\n".join(xml_lines))
        for node in import_element_nodes(frag_root):
            insert_into_container(target_ci, node, after_name, child_indent)
            after_name = node.get("name")
        tag_map = {
            "group": "Group", "input": "Input", "check": "Check", "label": "Label",
            "labelField": "LabelField", "table": "Table", "pages": "Pages", "page": "Page",
            "button": "Button", "picture": "Picture", "picField": "PicField",
            "calendar": "Calendar", "cmdBar": "CmdBar", "popup": "Popup",
        }
        for el in batch:
            type_key = dsl_type_key(el)
            name = get_element_name(el, type_key)
            path_str = f" -> {el['path']}" if el.get("path") else ""
            on_list = el.get("on")
            evt_str = f" {{{', '.join(str(e) for e in on_list)}}}" if on_list else ""
            added_elems.append(f"  + [{tag_map.get(type_key, type_key)}] {name}{path_str}{evt_str}")

    for chunk_kind, chunk_ops in element_chunks:
        if chunk_kind == "add":
            emit_additions(chunk_ops)
        elif chunk_kind == "set":
            _element_set(chunk_ops[0], 0)
        elif chunk_kind == "autoCmdBar":
            _auto_cmd_bar(chunk_ops[0], 0)

    total_new_elem_ids = next_elem_id - start_elem_id
    companion_count = total_new_elem_ids - len(elements_list)

# ── 11. Add attributes ──────────────────────────────────────

section_additions = _apply_section_ops(defn)

added_attrs = []

attrs_list = section_additions["attributes"]
if attrs_list:
    attrs_section = root.find("f:Attributes", NS)
    if attrs_section is None:
        # Create Attributes section — insert after ChildItems or after Events
        attrs_section = etree.Element(f"{{{FORM_NS}}}Attributes")
        insert_after = root_ci
        if insert_after is None:
            insert_after = root.find("f:Events", NS)
        if insert_after is None:
            insert_after = root.find("f:AutoCommandBar", NS)
        insert_root_section(attrs_section, insert_after)

    attr_child_indent = get_child_indent(attrs_section)
    if not attr_child_indent:
        attr_child_indent = "\t\t"

    # Уникальность имён реквизитов: внутри JSON-определения (+ колонки в пределах реквизита) и
    # против уже существующих реквизитов формы.
    dsl_attr_names = set()
    for attr in attrs_list:
        _assert_edit_unique(str(attr["name"]), dsl_attr_names, "attribute name")
        if attr.get("columns"):
            dsl_col_names = set()
            for col in attr["columns"]:
                _assert_edit_unique(str(col["name"]), dsl_col_names, f"column name of '{attr['name']}'")
        if attrs_section.find(f"f:Attribute[@name='{attr['name']}']", NS) is not None:
            print(f"[ERROR] Attribute '{attr['name']}' already exists in form — attribute names must be unique")
            sys.exit(1)
        if is_dynamic_list_type(str(attr.get("type") or "")) and not has_dynamic_list_source(attr.get("settings")):
            print(f"[ERROR] Attribute '{attr['name']}': DynamicList requires settings.mainTable or settings.query — otherwise the form fails to open")
            sys.exit(1)

    # Generate attribute fragments
    xml_lines.clear()
    X(f"<_F {ALL_NS_DECL}>")
    for attr in attrs_list:
        attr_id = new_attr_id()
        attr_name = str(attr["name"])
        X(f'{attr_child_indent}<Attribute name="{attr_name}" id="{attr_id}">')
        inner = attr_child_indent + "\t"

        if attr.get("title"):
            emit_mltext("Title", str(attr["title"]), inner)
        if attr.get("type"):
            emit_type(str(attr["type"]), inner)
        else:
            X(f"{inner}<Type/>")
        if attr.get("main") is True:
            X(f"{inner}<MainAttribute>true</MainAttribute>")
        if attr.get("savedData") is True:
            X(f"{inner}<SavedData>true</SavedData>")
        if attr.get("fillChecking"):
            X(f"{inner}<FillChecking>{attr['fillChecking']}</FillChecking>")

        type_str = str(attr["type"]) if attr.get("type") else "(no type)"
        is_dynamic_list = is_dynamic_list_type(type_str)
        columns = attr.get("columns")
        if columns and len(columns) > 0 and not is_dynamic_list:
            X(f"{inner}<Columns>")
            col_id = 1
            for col in columns:
                X(f'{inner}\t<Column name="{col["name"]}" id="{col_id}">')
                if col.get("title"):
                    emit_mltext("Title", str(col["title"]), inner + "\t\t")
                emit_type(str(col["type"]), inner + "\t\t")
                X(f'{inner}\t</Column>')
                col_id += 1
            X(f"{inner}</Columns>")

        if is_dynamic_list:
            emit_dynamic_list_settings(attr.get("settings"), inner)

        X(f"{attr_child_indent}</Attribute>")
        added_attrs.append(f"  + {attr_name}: {type_str} (id={attr_id})")
    X("</_F>")

    frag_text = "\n".join(xml_lines)
    frag_root = parse_fragment(frag_text)
    imported_attrs = import_element_nodes(frag_root)

    for node in imported_attrs:
        insert_into_container(attrs_section, node, None, attr_child_indent)

# ── 12. Add commands ────────────────────────────────────────

added_cmds = []

cmds_list = section_additions["commands"]
if cmds_list:
    cmds_section = root.find("f:Commands", NS)
    if cmds_section is None:
        # Create Commands section — insert after Parameters or Attributes
        cmds_section = etree.Element(f"{{{FORM_NS}}}Commands")
        insert_after = root.find("f:Parameters", NS)
        if insert_after is None:
            insert_after = root.find("f:Attributes", NS)
        if insert_after is None:
            insert_after = root_ci
        insert_root_section(cmds_section, insert_after)

    cmd_child_indent = get_child_indent(cmds_section)
    if not cmd_child_indent:
        cmd_child_indent = "\t\t"

    # Уникальность имён команд: внутри JSON-определения и против существующих команд формы.
    dsl_cmd_names = set()
    for cmd in cmds_list:
        _assert_edit_unique(str(cmd["name"]), dsl_cmd_names, "command name")
        if cmds_section.find(f"f:Command[@name='{cmd['name']}']", NS) is not None:
            print(f"[ERROR] Command '{cmd['name']}' already exists in form — command names must be unique")
            sys.exit(1)

    xml_lines.clear()
    X(f"<_F {ALL_NS_DECL}>")
    for cmd in cmds_list:
        cmd_id = new_cmd_id()
        cmd_name = str(cmd["name"])
        X(f'{cmd_child_indent}<Command name="{cmd_name}" id="{cmd_id}">')
        inner = cmd_child_indent + "\t"

        if cmd.get("title"):
            emit_mltext("Title", str(cmd["title"]), inner)

        # Platform order: Title, Shortcut, Picture, Action, Representation. A
        # Picture after Action was refused with an XDTO exception on load.
        if cmd.get("shortcut"):
            X(f"{inner}<Shortcut>{cmd['shortcut']}</Shortcut>")
        if cmd.get("picture"):
            X(f"{inner}<Picture>")
            X(f"{inner}\t<xr:Ref>{cmd['picture']}</xr:Ref>")
            X(f"{inner}\t<xr:LoadTransparent>true</xr:LoadTransparent>")
            X(f"{inner}</Picture>")

        if cmd.get("actions"):
            for act in cmd["actions"]:
                act_handler = str(act["handler"])
                call_type_attr = f' callType="{act["callType"]}"' if act.get("callType") else ""
                X(f"{inner}<Action{call_type_attr}>{act_handler}</Action>")
        elif cmd.get("action"):
            call_type_attr = f' callType="{cmd["callType"]}"' if cmd.get("callType") else ""
            X(f"{inner}<Action{call_type_attr}>{cmd['action']}</Action>")

        if cmd.get("representation"):
            # A command spells picture-and-text TextPicture; PictureAndText is the button's
            # spelling and is not a value of the command property.
            cmd_repr = "TextPicture" if str(cmd["representation"]) == "PictureAndText" else str(cmd["representation"])
            X(f"{inner}<Representation>{cmd_repr}</Representation>")

        X(f"{cmd_child_indent}</Command>")
        action_str = ""
        if cmd.get("action"):
            action_str = f" -> {cmd['action']}"
        elif cmd.get("actions"):
            action_str = f" -> {len(cmd['actions'])} action(s)"
        added_cmds.append(f"  + {cmd_name}{action_str} (id={cmd_id})")
    X("</_F>")

    frag_text = "\n".join(xml_lines)
    frag_root = parse_fragment(frag_text)
    imported_cmds = import_element_nodes(frag_root)

    for node in imported_cmds:
        insert_into_container(cmds_section, node, None, cmd_child_indent)

# ── 12a. Add form parameters (F2a) ─────────────────────────

added_params = _add_parameters(section_additions["parameters"])

# ── 12b. Add form-level events ──────────────────────────────

# Canonical v1.60 spelling: `events` at the form level (the local `formEvents` stays).
if "events" in defn:
    _form_events(defn.get("events"))

added_form_events = []

form_events_list = defn.get("formEvents") or []
if form_events_list:
    events_section = root.find("f:Events", NS)
    if events_section is None:
        events_section = etree.Element(f"{{{FORM_NS}}}Events")
        # Insert after AutoCommandBar (Events come after AutoCommandBar in 1C)
        acb_node = root.find("f:AutoCommandBar", NS)
        if acb_node is not None:
            # The separator that followed AutoCommandBar now follows Events.
            acb_idx = list(root).index(acb_node)
            events_section.tail = acb_node.tail
            acb_node.tail = "\n\t"
            root.insert(acb_idx + 1, events_section)
        else:
            # No AutoCommandBar: Events goes first, ahead of every other child.
            events_section.tail = root.text or "\n"
            root.text = "\n\t"
            root.insert(0, events_section)

    evt_child_indent = get_child_indent(events_section)
    if not evt_child_indent:
        evt_child_indent = "\t\t"

    xml_lines.clear()
    X(f"<_F {ALL_NS_DECL}>")
    for fe in form_events_list:
        fe_name = str(fe["name"])
        fe_handler = str(fe["handler"])
        call_type_attr = f' callType="{fe["callType"]}"' if fe.get("callType") else ""
        X(f'{evt_child_indent}<Event name="{fe_name}"{call_type_attr}>{fe_handler}</Event>')
        ct_str = f"[{fe['callType']}]" if fe.get("callType") else ""
        added_form_events.append(f"  + {fe_name}{ct_str} -> {fe_handler}")
    X("</_F>")

    frag_text = "\n".join(xml_lines)
    frag_root = parse_fragment(frag_text)
    imported_events = import_element_nodes(frag_root)

    for node in imported_events:
        insert_into_container(events_section, node, None, evt_child_indent)

# ── 12c. Add element-level events ───────────────────────────

added_elem_events = []

elem_events_list = defn.get("elementEvents") or []
if elem_events_list:
    if root_ci is None:
        root_ci = root.find("f:ChildItems", NS)

    for ee in elem_events_list:
        target_name = str(ee["element"])
        target_el = find_element(root_ci, target_name)
        if target_el is None:
            print(f"[WARN] Element '{target_name}' not found -- skipping elementEvent")
            continue

        # Find or create Events element within the target. A new section goes where
        # form-edit.ps1 puts it: before the element's ChildItems (a table's columns, a
        # group's children), otherwise last - the loader refuses Events after ChildItems.
        # Each tag stays on its own line.
        target_events = target_el.find("f:Events", NS)
        if target_events is None:
            target_events = etree.Element(f"{{{FORM_NS}}}Events")
            el_indent = get_child_indent(target_el)
            ci_node = target_el.find("f:ChildItems", NS)
            if ci_node is not None:
                ci_node.addprevious(target_events)
                target_events.tail = "\n" + el_indent
            else:
                last = target_el[-1] if len(target_el) else None
                if last is not None:
                    target_events.tail = last.tail
                    last.tail = "\n" + el_indent
                else:
                    target_el.text = "\n" + el_indent
                    target_events.tail = "\n" + el_indent[:-1]
                target_el.append(target_events)
            ee_child_indent = el_indent + "\t"
        else:
            ee_child_indent = get_child_indent(target_events)
            if not ee_child_indent:
                parent_indent = get_child_indent(target_el)
                ee_child_indent = parent_indent + "\t"

        ee_name = str(ee["name"])
        ee_handler = str(ee["handler"])
        call_type_attr = f' callType="{ee["callType"]}"' if ee.get("callType") else ""

        xml_lines.clear()
        X(f"<_F {ALL_NS_DECL}>")
        X(f'{ee_child_indent}<Event name="{ee_name}"{call_type_attr}>{ee_handler}</Event>')
        X("</_F>")

        frag_text = "\n".join(xml_lines)
        frag_root = parse_fragment(frag_text)
        imported_ee = import_element_nodes(frag_root)

        for node in imported_ee:
            insert_into_container(target_events, node, None, ee_child_indent)

        ct_str = f"[{ee['callType']}]" if ee.get("callType") else ""
        added_elem_events.append(f"  + {target_name}.{ee_name}{ct_str} -> {ee_handler}")

# ── 12d. Conditional appearance (canonical `conditionalAppearance`) ──

if "conditionalAppearance" in defn:
    _apply_conditional_appearance(defn.get("conditionalAppearance"))

# ── 12e. Command interface (canonical `commandInterface`) ──

if "commandInterface" in defn:
    _apply_command_interface(defn.get("commandInterface"))

# ── 12f. Module plan (in memory; nothing is written yet) ────

# Canonical order: unknown events are judged before anything is written (8.3 — error,
# 8.5 — warning), then the module text is built, then both files are written together.
report_unknown_events()
resolve_unbound_handlers()

module_plan = plan_module([(old, new, kind) for old, new, kind, in_module in pending_renames
                           if in_module])
for old, new, kind, in_module in pending_renames:
    if in_module:
        continue
    refs = module_reference_lines(old, kind)
    if refs:
        keyword = {"attribute": "реквизит", "command": "команда",
                   "parameter": "параметр"}.get(kind, "имя")
        section_warnings.append(
            f"[WARN] Module.bsl ещё ссылается на {keyword} '{old}' — переименуйте в '{new}' "
            "(или добавьте \"renameInModule\": true):")
        for _number, line in refs:
            section_warnings.append(f"  {line}")
if module_changes:
    for line in module_changes:
        print(line)
    print()
module_changes.clear()
if module_warnings:
    for line in module_warnings:
        print(line)
    print()
module_warnings.clear()

# ── 12g. Extension-only callType pass (canon) ───────────────

# In an extension the platform reads a handler without `callType` as Before and writes it back,
# so new handlers get it here: only nodes this run added (existing ones and the <BaseForm> copy
# keep what the file had).
if is_extension:
    for node in root.iter():
        if not isinstance(node.tag, str) or local_name(node) not in ("Event", "Action"):
            continue
        if id(node) in _preexisting_handlers or node.get("callType"):
            continue
        if any(local_name(a) == "BaseForm" for a in node.iterancestors()):
            continue
        node.set("callType", "Before")

# `callType` exists only in an extension form.
if not is_extension:
    for node in root.iter():
        if isinstance(node.tag, str) and node.get("callType"):
            print(f"[ERROR] callType '{node.get('callType')}' у '{(node.text or '').strip()}' — "
                  "вид вызова обработчика задаётся только в форме расширения", file=sys.stderr)
            sys.exit(1)

# ── 13. Save ────────────────────────────────────────────────

ensure_root_namespaces(used_namespaces())
form_eol = xml_eol.target_eol(resolved_form_path)
xml_eol.normalise_layout(tree)
xml_bytes = etree.tostring(tree, xml_declaration=True, encoding="UTF-8")
# Fix XML declaration quotes
xml_bytes = xml_bytes.replace(b"<?xml version='1.0' encoding='UTF-8'?>", b'<?xml version="1.0" encoding="UTF-8"?>')
if not xml_bytes.endswith(b"\n"):
    xml_bytes += b"\n"
xml_bytes = xml_eol.apply(xml_bytes, form_eol)

# Multi-file write: Form.xml and Form/Module.bsl change in one run. Both payloads are ready
# before the first byte is written; the originals are kept so a failed second write leaves
# the first file exactly as it was.
_writes = [(resolved_form_path, b'\xef\xbb\xbf' + xml_bytes)]
if module_plan is not None:
    _writes.append((module_plan["path"],
                    (b'\xef\xbb\xbf' if module_plan["bom"] else b'')
                    + module_plan["text"].encode("utf-8")))
# The module is a second source file of the same form: the same guard applies before writing.
# `editable` is the shared guard's value for a change; anything else would fall into the
# locked branch and is not a way to ask for a write.
if module_plan is not None:
    support_guard.assert_edit_allowed(module_plan["path"], "editable")
try:
    _form_write_tx.commit(os.path.dirname(resolved_form_path), _writes)
except _form_write_tx.WriteError as exc:
    print(f"[ERROR] {exc}", file=sys.stderr)
    for line in exc.details:
        print(f"  {line}", file=sys.stderr)
    if exc.recoveries:
        print("[ERROR] изменения не откатились полностью — исходные байты сохранены:",
              file=sys.stderr)
        for path, artifact in exc.recoveries:
            print(f"  {path} → {artifact}", file=sys.stderr)
    sys.exit(1)

# ── 14. Summary ─────────────────────────────────────────────

if is_extension:
    print("[EXTENSION] BaseForm detected -- IDs start at 1000000+")
    print()

if removed_elems:
    print("Removed elements:")
    for line in removed_elems:
        print(line)
    print()

if removed_cmds:
    print("Removed commands:")
    for line in removed_cmds:
        print(line)
    print()

if removal_notes:
    print("[INFO] Module.bsl is not edited:")
    for line in removal_notes:
        print(line)
    print()

if module_changes:
    for line in module_changes:
        print(line)
    print()

if module_warnings:
    for line in module_warnings:
        print(line)
    print()

if section_changes:
    print("Changed sections:")
    for line in section_changes:
        print(line)
    print()

if section_warnings:
    for line in section_warnings:
        print(line)
    print()

if added_params:
    print("Added parameters:")
    for line in added_params:
        print(line)
    print()

if added_form_events:
    print("Added form events:")
    for line in added_form_events:
        print(line)
    print()

if added_elem_events:
    print("Added element events:")
    for line in added_elem_events:
        print(line)
    print()

if added_elems:
    pos_str = ""
    if defn.get("into"):
        pos_str += f"into {defn['into']}"
    if defn.get("after"):
        if pos_str:
            pos_str += ", "
        pos_str += f"after {defn['after']}"
    if pos_str:
        pos_str = f" ({pos_str})"
    print(f"Added elements{pos_str}:")
    for line in added_elems:
        print(line)
    print()

if added_attrs:
    print("Added attributes:")
    for line in added_attrs:
        print(line)
    print()

if added_cmds:
    print("Added commands:")
    for line in added_cmds:
        print(line)
    print()

print("---")
total_parts = []
if removed_elems:
    total_parts.append(f"{len(removed_elems)} element(s) removed")
if removed_cmds:
    total_parts.append(f"{len(removed_cmds)} command(s) removed")
if added_form_events:
    total_parts.append(f"{len(added_form_events)} form event(s)")
if added_elem_events:
    total_parts.append(f"{len(added_elem_events)} element event(s)")
if added_elems:
    comp_str = f" (+{companion_count} companions)" if companion_count > 0 else ""
    total_parts.append(f"{len(added_elems)} element(s){comp_str}")
if added_attrs:
    total_parts.append(f"{len(added_attrs)} attribute(s)")
if added_cmds:
    total_parts.append(f"{len(added_cmds)} command(s)")
if added_params:
    total_parts.append(f"{len(added_params)} parameter(s)")
if section_changes:
    total_parts.append(f"{len(section_changes)} section change(s)")
print(f"Total: {', '.join(total_parts)}")
print("Run /form-validate to verify.")
