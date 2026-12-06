#!/usr/bin/env python3
"""Private emitter bridge: form-edit reuses the Python DSL emitters of form-compile.

The canonical ``form-compile.py`` is *not* modified. Its emitters are imported by
file path under a private module name and driven with an explicit state contract:

* before emission the module globals (id allocator, seen-name pool, format
  version, form owner, extension name prefix, definition, unknown-event
  accumulator, handler table) are snapshotted and set for this form;
* every element definition is ``deepcopy``-ed, so the caller's JSON is not
  mutated by the emitter's synonym normalization;
* the id allocator is seeded from the target form's current ``Form.xml`` and the
  updated value is returned (the caller keeps its own next-id variable);
* the unknown-event accumulator is flushed through the compiler's own reaction
  (an error below the closed 8.3 catalog, a warning on 8.5) *before* anything is
  written;
* the globals are restored in ``finally``; an emitter ``SystemExit`` or any
  unexpected exception becomes :class:`FormEmitterError`, so the editor refuses
  before the save.

This is the F1.0/F1.1 adapter (element DSL only). It is not a claim of full
v1.60 parity: attribute/command/parameter operations and module stubs are F2/F3.
"""

from __future__ import annotations

import copy
import importlib.util
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
FORM_COMPILE = os.path.normpath(os.path.join(
    _HERE, "..", "..", "1c-form-compile", "scripts", "form-compile.py"))

_STATE_ATTRS = (
    "_next_id",
    "_seen_element_names",
    "_format_version",
    "_form_owner",
    "_ext_name_prefix",
    "_defn",
    "_unknown_events",
    "_handler_bindings",
    "_handler_table",
    "_current_table_name",
    "obj_type",
)


class FormEmitterError(Exception):
    """The compiler emitters refused or failed; the editor must stop before writing."""


def _load_emitters():
    if not os.path.isfile(FORM_COMPILE):
        raise FormEmitterError(
            "form-compile.py не найден по пути %s — эмиттеры недоступны" % FORM_COMPILE)
    spec = importlib.util.spec_from_file_location("_form_compile_emitters_for_edit", FORM_COMPILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_EMITTERS = None


def emitters():
    global _EMITTERS
    if _EMITTERS is None:
        _EMITTERS = _load_emitters()
    return _EMITTERS


# ── Context helpers (read-only, same sources as form-compile) ──────────────

def format_version(form_root, form_path):
    """The form's own version attribute; falls back to the compiler's config lookup."""
    version = form_root.get("version") if form_root is not None else None
    if version:
        return version
    return emitters().detect_format_version(os.path.dirname(os.path.abspath(form_path)))


def extension_name_prefix(form_path):
    return emitters().get_extension_name_prefix(os.path.dirname(os.path.abspath(form_path)))


def owner_from_definition(definition):
    """Form owner kind from the main attribute type, as form-compile derives it."""
    for attr in (definition or {}).get("attributes") or []:
        if not isinstance(attr, dict):
            continue
        main = attr.get("main")
        if main is True or main == 1 or (isinstance(main, str) and main.strip().lower() == "true"):
            return emitters().get_form_owner_kind(str(attr.get("type") or ""))
    return ""


def existing_element_names(form_root):
    """Names of existing form elements/companions, for the compiler's uniqueness pool."""
    if form_root is None:
        return set()
    names = set()
    lf = "{http://v8.1c.ru/8.3/xcf/logform}"
    stack = [form_root]
    while stack:
        node = stack.pop()
        tag = node.tag
        if isinstance(tag, str) and tag.rsplit("}", 1)[-1] in (
                "ChildItems", "AutoCommandBar", "ContextMenu", "CommandBar", "Popup"):
            for child in node.iter():
                if child is node:
                    continue
                name = child.get("name") if isinstance(child.tag, str) else None
                if name:
                    names.add(name.lower())
        stack.extend(child for child in node if isinstance(child.tag, str))
    return names


# ── Emission ───────────────────────────────────────────────────────────────

def emit_elements(elements, indent, *, next_id, existing_names, version,
                  form_owner="", ext_prefix="", definition=None, in_cmd_bar=False):
    """Emit ``elements`` as Form.xml child lines.

    ``next_id`` is the first free element id (form-edit's next_elem_id); the
    compiler's allocator counts the last used id, so it is seeded with
    ``next_id - 1``. Returns ``(lines, next_id_after)``. Raises
    :class:`FormEmitterError` before the caller writes anything when the compiler
    refuses the definition.
    """
    module = emitters()
    snapshot = {name: copy.deepcopy(getattr(module, name)) for name in _STATE_ATTRS}
    try:
        module._next_id = int(next_id) - 1
        module._seen_element_names = {str(n).lower() for n in (existing_names or ())}
        module._format_version = str(version or "")
        module._form_owner = str(form_owner or "")
        module._ext_name_prefix = str(ext_prefix or "")
        module._defn = copy.deepcopy(definition or {})
        module._unknown_events = []
        module._handler_bindings = []
        module._handler_table = {"name": ""}
        module._current_table_name = {"name": None}

        lines = []
        for element in elements:
            module.emit_element(lines, copy.deepcopy(element), indent, in_cmd_bar=in_cmd_bar)
        module.report_unknown_events()
        # The compiler sorts child tags into the XSD order and normalizes enum
        # spellings after emission; the editor must do the same, or its subtree
        # would differ from form-compile byte for byte. The fragment is wrapped in
        # a synthetic container: a top-level element would otherwise look like a
        # form root and its enum values (e.g. Button.Representation) would be
        # skipped by the normalizer.
        wrapped = "<ChildItems>\n" + "\n".join(lines) + "\n</ChildItems>"
        normalized = module.sort_element_tag_order(module.normalize_enum_tags(wrapped))
        return normalized.split("\n")[1:-1], module._next_id + 1
    except SystemExit:
        raise FormEmitterError(
            "form-compile emitters отказали в определении элемента (см. сообщение выше); "
            "форма не изменена")
    except FormEmitterError:
        raise
    except Exception as exc:  # noqa: BLE001 - any emitter failure aborts before the write
        raise FormEmitterError(
            "form-compile emitters не смогли построить элемент (%s); форма не изменена"
            % type(exc).__name__)
    finally:
        for name, value in snapshot.items():
            setattr(module, name, value)


# ── Section probes (F2): a single attribute / command / parameter ──────────
# The editor changes one node by generating the same node with the compiler's own
# emitter and transplanting the tags it was asked to change, so `set` never
# invents a second dialect and never touches tags the caller did not name.

_SECTION_EMITTERS = {
    "attributes": "emit_attributes",
    "commands": "emit_commands",
    "parameters": "emit_parameters",
}

_SECTION_TAGS = {
    "attributes": ("Attributes", "Attribute"),
    "commands": ("Commands", "Command"),
    "parameters": ("Parameters", "Parameter"),
}


def section_probe(kind, spec, indent="\t\t", *, version="2.17", form_owner="",
                  ext_prefix="", definition=None):
    """Emit one section node (``<Attribute>`` / ``<Command>`` / ``<Parameter>``).

    Raises :class:`FormEmitterError` when the compiler refuses the spec."""
    module = emitters()
    emitter_name = _SECTION_EMITTERS.get(kind)
    tags = _SECTION_TAGS.get(kind)
    if emitter_name is None or tags is None:
        raise FormEmitterError("неизвестная секция %r" % (kind,))
    snapshot = {name: copy.deepcopy(getattr(module, name)) for name in _STATE_ATTRS}
    try:
        module._next_id = 0
        module._seen_element_names = set()
        module._format_version = str(version or "")
        module._form_owner = str(form_owner or "")
        module._ext_name_prefix = str(ext_prefix or "")
        module._defn = copy.deepcopy(definition or {})
        module._unknown_events = []
        module._handler_bindings = []
        module._handler_table = {"name": ""}
        module._current_table_name = {"name": None}
        lines = []
        getattr(module, emitter_name)(lines, [copy.deepcopy(spec)], indent)
        text = module.sort_element_tag_order(module.normalize_enum_tags("\n".join(lines)))
        from lxml import etree as _etree
        root = _etree.fromstring(("<_F " + FRAGMENT_NS + ">" + text + "</_F>").encode("utf-8"))
        ns = "{http://v8.1c.ru/8.3/xcf/logform}"
        section = root.find(ns + tags[0])
        node = section.find(ns + tags[1]) if section is not None else None
        if node is None:
            raise FormEmitterError("эмиттер не построил <%s>" % tags[1])
        return node
    except SystemExit:
        raise FormEmitterError(
            "form-compile emitters отказали в спецификации секции (см. сообщение выше)")
    except FormEmitterError:
        raise
    except Exception as exc:  # noqa: BLE001 - any probe failure aborts before the write
        raise FormEmitterError(
            "form-compile emitters не смогли построить секцию (%s)" % type(exc).__name__)
    finally:
        for name, value in snapshot.items():
            setattr(module, name, value)


def child_rank(parent_tag, child_tag):
    """Canonical child position of ``child_tag`` inside ``parent_tag`` (-1 — unknown)."""
    return emitters().get_child_rank(parent_tag, child_tag)


def title_from_name(name):
    return emitters().title_from_name(name)


FRAGMENT_NS = (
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


def _parse_fragment(lines, tag):
    from lxml import etree as _etree
    text = "\n".join(lines)
    wrapped = ("<_F " + FRAGMENT_NS + ">" + text + "</_F>")
    root = _etree.fromstring(wrapped.encode("utf-8"))
    ns = "{http://v8.1c.ru/8.3/xcf/logform}"
    node = root.find(ns + tag)
    if node is None:
        raise FormEmitterError("эмиттер не построил <%s>" % tag)
    return node


def element_probe(spec, indent="\t\t", *, in_cmd_bar=False, version="2.17",
                  form_owner="", ext_prefix="", definition=None):
    """Emit one form element with the compiler's element emitter (one probe node)."""
    module = emitters()
    snapshot = {name: copy.deepcopy(getattr(module, name)) for name in _STATE_ATTRS}
    try:
        module._next_id = 0
        module._seen_element_names = set()
        module._format_version = str(version or "")
        module._form_owner = str(form_owner or "")
        module._ext_name_prefix = str(ext_prefix or "")
        module._defn = copy.deepcopy(definition or {})
        module._unknown_events = []
        module._handler_bindings = []
        module._handler_table = {"name": ""}
        module._current_table_name = {"name": None}
        lines = []
        warnings = []
        import io
        import contextlib
        buffer = io.StringIO()
        with contextlib.redirect_stderr(buffer):
            module.emit_element(lines, copy.deepcopy(spec), indent, in_cmd_bar=in_cmd_bar)
        warnings = [line for line in buffer.getvalue().splitlines() if line.strip()]
        for line in warnings:
            if "unknown key" in line:
                raise FormEmitterError("неизвестное свойство: " + line.split("unknown key", 1)[1].strip())
        wrapped = "<ChildItems>\n" + "\n".join(lines) + "\n</ChildItems>"
        normalized = module.sort_element_tag_order(module.normalize_enum_tags(wrapped))
        body = normalized.split("\n")[1:-1]
        from lxml import etree as _etree
        root = _etree.fromstring(
            ("<_F " + FRAGMENT_NS + ">" + "\n".join(body) + "</_F>").encode("utf-8"))
        ns = "{http://v8.1c.ru/8.3/xcf/logform}"
        node = next((c for c in root if isinstance(c.tag, str)), None)
        if node is None:
            raise FormEmitterError("эмиттер не построил элемент")
        return node
    except SystemExit:
        raise FormEmitterError("form-compile emitters отказали в спецификации элемента")
    except FormEmitterError:
        raise
    except Exception as exc:  # noqa: BLE001 - abort before any write
        raise FormEmitterError(
            "form-compile emitters не смогли построить элемент (%s)" % type(exc).__name__)
    finally:
        for name, value in snapshot.items():
            setattr(module, name, value)


def column_probe(spec, attr_name, indent="\t\t"):
    """Emit one column of a ValueTable attribute (the PS Get-ColumnProbe wrapper)."""
    node = section_probe("attributes", {"name": attr_name, "title": "", "type": "ValueTable",
                                       "columns": [copy.deepcopy(spec)]}, indent)
    columns = node.find("{http://v8.1c.ru/8.3/xcf/logform}Columns")
    column = columns.find("{http://v8.1c.ru/8.3/xcf/logform}Column") if columns is not None else None
    if column is None:
        raise FormEmitterError("эмиттер не построил колонку")
    return column


def element_probe_warnings(spec, indent="\t\t", *, in_cmd_bar=False, version="2.17",
                          form_owner="", ext_prefix="", definition=None):
    """Warnings the compiler printed for this element (unknown keys raise instead)."""
    module = emitters()
    snapshot = {name: copy.deepcopy(getattr(module, name)) for name in _STATE_ATTRS}
    try:
        module._next_id = 0
        module._seen_element_names = set()
        module._format_version = str(version or "")
        module._form_owner = str(form_owner or "")
        module._ext_name_prefix = str(ext_prefix or "")
        module._defn = copy.deepcopy(definition or {})
        module._unknown_events = []
        module._handler_bindings = []
        module._handler_table = {"name": ""}
        module._current_table_name = {"name": None}
        import io
        import contextlib
        buffer = io.StringIO()
        with contextlib.redirect_stderr(buffer):
            module.emit_element([], copy.deepcopy(spec), indent, in_cmd_bar=in_cmd_bar)
        return [line for line in buffer.getvalue().splitlines() if line.strip()]
    finally:
        for name, value in snapshot.items():
            setattr(module, name, value)


def type_keys():
    """The compiler's element type keys, in its dispatch order (includes radio, …)."""
    return list(emitters().TYPE_KEYS)


def enum_default_values():
    """Enum defaults of the compiler's normalizer: 'Type.Tag' -> the value it does not write."""
    module = emitters()
    return {key: str(value) for key, value in module.enum_default_values.items()}


def section_child_order():
    """Child order of section nodes (Attribute/Column/Command/Parameter/Settings), as the PS canon."""
    return {
        "Attribute": ["Title", "Type", "Settings", "MainAttribute", "View", "Edit", "SavedData",
                      "Save", "FillCheck", "UseAlways", "FunctionalOptions", "Columns",
                      "Settings#DynamicList"],
        "Column": ["Title", "Type", "FillCheck", "FunctionalOptions", "View", "Edit"],
        "Command": ["Title", "ToolTip", "Use", "Shortcut", "Picture", "Action", "FunctionalOptions",
                    "Representation", "ModifiesSavedData", "CurrentRowUse", "AssociatedTableElementId"],
        "Parameter": ["Type", "KeyParameter"],
        "Settings": ["AutoFillAvailableFields", "ManualQuery", "DynamicDataRead", "QueryText",
                     "Field", "CalculatedField", "Parameter", "KeyType", "KeyField", "MainTable",
                     "AutoSaveUserSettings", "GetInvisibleFieldPresentations", "ListSettings"],
    }


def _emit_section_lines(emitter, args, *, root_type="", wrap_tag=None):
    """Run one section emitter into lines and put the fragment into compiler tag order."""
    module = emitters()
    snapshot = {name: copy.deepcopy(getattr(module, name)) for name in _STATE_ATTRS}
    try:
        module._next_id = 0
        module._seen_element_names = set()
        module._handler_bindings = []
        module._handler_table = {"name": ""}
        module._current_table_name = {"name": None}
        lines = []
        kwargs = {"wrap_tag": wrap_tag} if wrap_tag is not None else {}
        try:
            getattr(module, emitter)(lines, *args, **kwargs)
        except SystemExit:
            raise FormEmitterError("form-compile emitters отказали в спецификации секции")
        except Exception as exc:  # noqa: BLE001 - abort before any write
            raise FormEmitterError(
                "form-compile emitters не смогли построить секцию (%s)" % type(exc).__name__)
        text = "\n".join(lines)
        text = module.normalize_enum_tags(text, root_type)
        text = module.sort_element_tag_order(text)
        return text.split("\n") if text else []
    finally:
        for name, value in snapshot.items():
            setattr(module, name, value)


def properties_fragment(props):
    """Form properties as XML lines, written by the compiler's own emitter."""
    return _emit_section_lines("emit_properties", (copy.deepcopy(props), "\t"), root_type="Form")


def conditional_appearance_fragment(items, indent="\t\t"):
    return _emit_section_lines(
        "emit_conditional_appearance",
        (copy.deepcopy(items), indent),
        wrap_tag="ConditionalAppearance")


def command_interface_fragment(ci, indent="\t"):
    return _emit_section_lines("emit_command_interface", (copy.deepcopy(ci), indent))


def form_owner_kind(type_text):
    """Owner kind of a form by its main attribute type (the canon Get-FormOwnerKind)."""
    return emitters().get_form_owner_kind(str(type_text or ""))


def table_source_of(definition, path):
    """Attribute type the table at *path* is bound to ('' when undetermined)."""
    return emitters().get_table_source({"path": str(path or ""), "_defn": definition})
