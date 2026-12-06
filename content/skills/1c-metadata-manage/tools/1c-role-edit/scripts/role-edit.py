#!/usr/bin/env python3
# role-edit v1.13 — Edit existing 1C role rights in place
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Synced with role-edit.ps1 v1.13 (upstream 7e66636): the shared canon lookup now translates
#        only Type positions of an address and matches synonyms/English names in any case
#        (names that look like a type are never rewritten); plus in-place rights/RLS/templates/flags
# and role metadata editing, the measured rights closure and cascade, canonical order of
# rights and objects, the role-default dropping rule, service-root expansion, the
# definition-file batch, and an XML write that keeps BOM / EOL / final newline.
# Local: the support guard is tools/_shared/support_guard.py; the automatic validator is
# the sibling role-validate.py (no pwsh) and its exit code is the run's result; a missing
# validator is refused before the edit, -NoValidate is the explicit opt-out.
"""Edit an existing 1C role (Rights.xml and Roles/<Name>.xml) in place."""

import argparse
import importlib.util
import os
import re
import subprocess
import sys

from lxml import etree


# ============================================================
# Shared rights tables and helpers: role-compile.py is the single source (the .ps1
# files keep two identical copies; the Python ports do not have to repeat that).
# ============================================================
_COMPILE_PATH = os.path.abspath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..", "1c-role-compile", "scripts",
    "role-compile.py"))
_compile_spec = importlib.util.spec_from_file_location("_role_compile_for_edit", _COMPILE_PATH)
rc = importlib.util.module_from_spec(_compile_spec)
_compile_spec.loader.exec_module(rc)

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "_shared"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "_common"))
import support_guard  # noqa: E402
import xml_eol  # noqa: E402


RIGHTS_NS = "http://v8.1c.ru/8.2/roles"
MD_NS = "http://v8.1c.ru/8.3/MDClasses"
V8_NS = "http://v8.1c.ru/8.1/data/core"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"

ALLOWED_OPERATIONS = [
    "add-rights", "set-rights", "remove-rights", "deny-rights", "set-rls", "remove-rls",
    "add-template", "set-template", "remove-template", "modify-property",
    "set-synonym", "set-comment",
]

FIELD_ALIASES = {
    "Ссылка": "Ref", "Код": "Code", "Наименование": "Description",
    "Родитель": "Parent", "Владелец": "Owner", "Дата": "Date", "Номер": "Number",
    "ПометкаУдаления": "DeletionMark", "ЭтоГруппа": "IsFolder", "Проведен": "Posted",
    "Проведён": "Posted", "ВерсияДанных": "DataVersion", "Предопределенный": "Predefined",
    "Предопределённый": "Predefined",
}


def qn(name, namespace=RIGHTS_NS):
    return f'{{{namespace}}}{name}'


def localname(tag):
    return etree.QName(tag).localname if isinstance(tag, str) else None


def child(parent, name):
    if parent is None:
        return None
    for node in parent:
        if localname(node.tag) == name:
            return node
    return None


def child_text(parent, name):
    node = child(parent, name)
    return (node.text or '') if node is not None else ''


def translate_field_name(name):
    for alias, canonical in FIELD_ALIASES.items():
        if alias.lower() == name.lower():
            return canonical
    return name


# Global set by main(): relative @files are looked up next to the definition file,
# otherwise next to the role's Rights.xml, then in the current directory.
TEXT_BASE_DIR = os.getcwd()


def resolve_text_from_file(value):
    value = '' if value is None else str(value)
    if not value.startswith('@'):
        return value
    file_path = value[1:]
    if os.path.isabs(file_path):
        candidates = [file_path]
    else:
        candidates = [os.path.join(TEXT_BASE_DIR, file_path),
                      os.path.join(os.getcwd(), file_path)]
    for candidate in candidates:
        if os.path.exists(candidate):
            with open(candidate, 'r', encoding='utf-8-sig') as handle:
                return handle.read().rstrip()
    print(f"[role-edit] Файл значения не найден: {file_path} "
          f"(искали: {', '.join(candidates)})", file=sys.stderr)
    sys.exit(1)


# --- XML whitespace helpers -------------------------------------------------

def get_child_indent(container, root):
    """Indentation of the children of *container*, from its whitespace nodes."""
    text = container.text
    if text and re.match(r'^\r?\n(\t+)$', text):
        return re.match(r'^\r?\n(\t+)$', text).group(1)
    for node in container:
        tail = node.tail
        if tail and re.match(r'^\r?\n(\t+)$', tail):
            return re.match(r'^\r?\n(\t+)$', tail).group(1)
    depth = 0
    current = container
    while current is not None and current is not root:
        depth += 1
        current = current.getparent()
    return "\t" * (depth + 1)


def insert_before(container, new_node, ref_node, child_indent):
    whitespace = "\r\n" + child_indent
    if ref_node is not None:
        previous = ref_node.getprevious()
        preceding = previous.tail if previous is not None else container.text
        if not preceding or not preceding.endswith(child_indent):
            if previous is not None:
                previous.tail = whitespace
            else:
                container.text = whitespace
        new_node.tail = whitespace
        container.insert(container.index(ref_node), new_node)
        return
    children = [node for node in container if isinstance(node.tag, str)]
    if children:
        last = children[-1]
        trailing = last.tail
        if trailing and re.match(r'^\r?\n', trailing):
            new_node.tail = trailing
            last.tail = whitespace
        else:
            new_node.tail = "\r\n" + child_indent[:-1]
            last.tail = whitespace
        container.append(new_node)
    else:
        parent_indent = child_indent[:-1]
        container.text = whitespace
        new_node.tail = "\r\n" + parent_indent
        container.append(new_node)


def remove_node_with_whitespace(node):
    parent = node.getparent()
    previous = node.getprevious()
    if previous is not None:
        previous.tail = node.tail
    else:
        parent.text = node.tail
    parent.remove(node)


def new_right_node(name, value, indent):
    node = etree.Element(qn('right'))
    name_node = etree.SubElement(node, qn('name'))
    name_node.text = name
    value_node = etree.SubElement(node, qn('value'))
    value_node.text = value
    node.text = "\r\n" + indent + "\t"
    name_node.tail = "\r\n" + indent + "\t"
    value_node.tail = "\r\n" + indent
    return node


def new_object_node(name, indent):
    node = etree.Element(qn('object'))
    name_node = etree.SubElement(node, qn('name'))
    name_node.text = name
    node.text = "\r\n" + indent + "\t"
    name_node.tail = "\r\n" + indent
    return node


def new_template_node(indent, name, condition):
    node = etree.Element(qn('restrictionTemplate'))
    name_node = etree.SubElement(node, qn('name'))
    name_node.text = name
    condition_node = etree.SubElement(node, qn('condition'))
    condition_node.text = condition
    node.text = "\r\n" + indent + "\t"
    name_node.tail = "\r\n" + indent + "\t"
    condition_node.tail = "\r\n" + indent
    return node


def new_restriction_node(indent, fields, condition):
    node = etree.Element(qn('restrictionByCondition'))
    node.text = "\r\n" + indent + "\t"
    previous = None
    for field in sorted(fields):
        field_node = etree.SubElement(node, qn('field'))
        field_node.text = field
        if previous is not None:
            previous.tail = "\r\n" + indent + "\t"
        field_node.tail = "\r\n" + indent + "\t"
        previous = field_node
    condition_node = etree.SubElement(node, qn('condition'))
    if condition:
        condition_node.text = condition
    if previous is not None:
        previous.tail = "\r\n" + indent + "\t"
    condition_node.tail = "\r\n" + indent
    return node


# --- Rights tree access -----------------------------------------------------

def object_nodes(root):
    return [node for node in root if localname(node.tag) == 'object']


def object_node_name(node):
    return child_text(node, 'name')


def find_object_node(root, name):
    for node in object_nodes(root):
        if object_node_name(node).lower() == name.lower():
            return node
    return None


def right_nodes(obj_node):
    return [node for node in obj_node if localname(node.tag) == 'right']


def right_node_name(node):
    return child_text(node, 'name')


def right_node_value(node):
    return child_text(node, 'value')


def find_right_node(obj_node, right_name):
    for node in right_nodes(obj_node):
        if right_node_name(node).lower() == right_name.lower():
            return node
    return None


def get_true_right_names(obj_node):
    return [right_node_name(node) for node in right_nodes(obj_node)
            if right_node_value(node) == 'true']


def insert_right_canonical(root, obj_node, new_node, object_name):
    parts = object_name.split('.')
    order = (rc.NESTED_RIGHT_ORDER.get(parts[-2]) if len(parts) >= 3
             else rc.RIGHT_ORDER.get(parts[0]))
    new_name = right_node_name(new_node)
    ref_node = None
    if order and new_name in order:
        new_index = order.index(new_name)
        for node in right_nodes(obj_node):
            name = right_node_name(node)
            if name in order and order.index(name) > new_index:
                ref_node = node
                break
    insert_before(obj_node, new_node, ref_node, get_child_indent(obj_node, root))


def insert_object_node(root, new_node, object_name, config_root, notes):
    indent = get_child_indent(root, root)
    object_uuid = rc.get_rights_object_uuid(object_name, config_root)
    ref_node = None
    if object_uuid:
        for node in object_nodes(root):
            other = rc.get_rights_object_uuid(object_node_name(node), config_root)
            if other and other > object_uuid:
                ref_node = node
                break
    elif not rc.test_standard_kind(object_name):
        notes.append(f"[WARN] {object_name}: объект не найден в выгрузке, uuid неизвестен — "
                     f"узел записан перед шаблонами (платформа переставит его при первой "
                     f"выгрузке)")
    if ref_node is None:
        templates = [node for node in root if localname(node.tag) == 'restrictionTemplate']
        if templates:
            ref_node = templates[0]
    insert_before(root, new_node, ref_node, indent)


def remove_object_if_empty(obj_node, notes):
    if right_nodes(obj_node):
        return False
    name = object_node_name(obj_node)
    remove_node_with_whitespace(obj_node)
    notes.append(f"     {name}: прав не осталось — узел объекта удалён")
    return True


# --- Dependencies -----------------------------------------------------------

def get_direct_deps(object_type, right_name):
    by_type = rc.RIGHT_DEPS_BY_TYPE.get(object_type)
    if by_type and right_name in by_type:
        return by_type[right_name]
    return rc.RIGHT_DEPS.get(right_name) or []


def get_allowed_rights(object_name):
    parts = object_name.split('.')
    if len(parts) >= 3:
        return rc.get_nested_rights(parts[0], rc.get_nested_kind(object_name))
    return rc.KNOWN_RIGHTS.get(parts[0])


def get_dependent_rights(object_name, right_name):
    object_type = object_name.split('.')[0]
    allowed = get_allowed_rights(object_name)
    if not allowed:
        return []
    result = []
    queue = [right_name]
    while queue:
        current = queue.pop(0)
        for candidate in allowed:
            if candidate in result or candidate == right_name:
                continue
            if current in get_direct_deps(object_type, candidate):
                result.append(candidate)
                queue.append(candidate)
    return result


# --- Value parsers ----------------------------------------------------------

def parse_batch_value(value):
    return [part.strip() for part in str(value).split(';;') if part.strip()]


def split_at_top_level_colon(text, open_char, close_char):
    depth = 0
    for index, char in enumerate(text):
        if char == open_char:
            depth += 1
        elif char == close_char:
            if depth > 0:
                depth -= 1
        elif char == ':' and depth == 0:
            return {'Left': text[:index].strip(), 'Right': text[index + 1:].strip(),
                    'Found': True}
    return {'Left': text.strip(), 'Right': '', 'Found': False}


def parse_rights_spec(text, errors, allow_no_rights=False):
    split = split_at_top_level_colon(text, '[', ']')
    if not split['Found']:
        if not allow_no_rights:
            errors.append(f"{text} : ожидается 'Тип.Имя: Право1, Право2' или "
                          f"'Тип.Имя: @пресет'")
            return None
        object_name = rc.translate_object_name(split['Left'])
        if not rc.validate_object_name(object_name, errors):
            return None
        return {'Name': object_name, 'Rights': []}
    object_name = rc.translate_object_name(split['Left'])
    if not rc.validate_object_name(object_name, errors):
        return None
    object_type = rc.get_object_type(object_name)
    rights_str = split['Right']
    if rights_str.startswith('@'):
        right_names = rc.resolve_preset(object_type, rights_str)
    else:
        right_names = [rc.translate_right_name(part.strip())
                       for part in re.split(r',\s*', rights_str) if part.strip()]
    valid = []
    for right_name in right_names:
        if rc.validate_right_name(object_name, right_name, errors):
            valid.append(right_name)
    return {'Name': object_name, 'Rights': valid}


def parse_rls_address(text, errors, condition_required=False):
    split = split_at_top_level_colon(text, '[', ']')
    address = split['Left']
    condition = split['Right']
    if condition_required and not split['Found']:
        errors.append(f"{text} : ожидается 'Тип.Имя.Право: условие' (условие может быть пустым)")
        return None
    fields = []
    if address.endswith(']'):
        open_index = address.rfind('[')
        if open_index < 0:
            errors.append(f"{text} : не закрыта скобка списка полей")
            return None
        fields_part = address[open_index + 1:len(address) - 1]
        address = address[:open_index].strip()
        fields = [translate_field_name(part.strip())
                  for part in fields_part.split(',') if part.strip()]
        if not fields:
            errors.append(f"{text} : пустой список полей — уберите скобки, если "
                          f"ограничение на все поля")
            return None
    last_dot = address.rfind('.')
    if last_dot < 1:
        errors.append(f"{text} : ожидается 'Тип.Имя.Право', последний сегмент — имя права")
        return None
    object_name = rc.translate_object_name(address[:last_dot])
    right_name = rc.translate_right_name(address[last_dot + 1:])
    if not rc.validate_object_name(object_name, errors):
        return None
    if not rc.validate_right_name(object_name, right_name, errors):
        errors.append(f"{text} : разобрано как объект '{object_name}' и право '{right_name}'")
        return None
    return {'Object': object_name, 'Right': right_name, 'Fields': fields,
            'Condition': resolve_text_from_file(condition)}


def parse_template_spec(text, errors, name_only=False):
    split = split_at_top_level_colon(text, '(', ')')
    if name_only:
        return {'Name': split['Left'], 'Condition': None}
    if not split['Found']:
        errors.append(f"{text} : ожидается 'Имя(Параметры): условие'")
        return None
    return {'Name': split['Left'], 'Condition': resolve_text_from_file(split['Right'])}


def template_identifier(name):
    paren = name.find('(')
    return name[:paren].strip() if paren > 0 else name.strip()


def get_template_nodes(root):
    return [node for node in root if localname(node.tag) == 'restrictionTemplate']


def find_template_node(root, name):
    wanted = template_identifier(name)
    for node in get_template_nodes(root):
        node_name = child_text(node, 'name')
        if template_identifier(node_name).lower() == wanted.lower():
            return node
    return None


# --- Operations queue -------------------------------------------------------

class Editor:
    def __init__(self, root, config_root, role_name, role_sfno, role_sfab, format_rank):
        self.root = root
        self.config_root = config_root
        self.role_name = role_name
        self.role_sfno = role_sfno
        self.role_sfab = role_sfab
        self.format_rank = format_rank
        self.pending = []
        self.errors = []
        self.notes = []
        self.add_count = 0
        self.remove_count = 0
        self.modify_count = 0
        self.rights_dirty = False
        self.meta_dirty = False
        self.dropped_by_default = []
        self.meta_doc = None

    # --- rights storage ---
    def test_right_stored(self, object_name, right_name, value):
        default = rc.get_default_right_value(
            object_name, self.role_sfno, self.role_sfab)
        if value != default:
            return True
        self.dropped_by_default.append(f"{object_name}.{right_name}")
        return False

    # --- Do*: parse the values, collect the queue ---
    def do_add_rights(self, batch_value):
        for item in parse_batch_value(batch_value):
            spec = parse_rights_spec(item, self.errors)
            if not spec:
                continue
            expanded_input = {
                'Name': spec['Name'],
                'Rights': [{'Name': name, 'Value': "true", 'Condition': None}
                           for name in spec['Rights']],
            }
            for expanded in rc.expand_service_entry(
                    expanded_input, self.config_root, self.role_name, self.errors):
                self.pending.append({
                    'Kind': 'add-rights',
                    'Spec': {'Name': expanded['Name'],
                             'Rights': [right['Name'] for right in expanded['Rights']]},
                })

    def do_set_rights(self, batch_value):
        for item in parse_batch_value(batch_value):
            spec = parse_rights_spec(item, self.errors)
            if spec:
                self.pending.append({'Kind': 'set-rights', 'Spec': spec})

    def do_remove_rights(self, batch_value):
        for item in parse_batch_value(batch_value):
            spec = parse_rights_spec(item, self.errors, allow_no_rights=True)
            if spec:
                self.pending.append({'Kind': 'remove-rights', 'Spec': spec})

    def do_deny_rights(self, batch_value):
        for item in parse_batch_value(batch_value):
            spec = parse_rights_spec(item, self.errors)
            if spec:
                self.pending.append({'Kind': 'deny-rights', 'Spec': spec})

    def do_set_rls(self, batch_value):
        for item in parse_batch_value(batch_value):
            spec = parse_rls_address(item, self.errors, condition_required=True)
            if spec:
                self.pending.append({'Kind': 'set-rls', 'Spec': spec})

    def do_remove_rls(self, batch_value):
        for item in parse_batch_value(batch_value):
            spec = parse_rls_address(item, self.errors)
            if spec:
                self.pending.append({'Kind': 'remove-rls', 'Spec': spec})

    def do_add_template(self, batch_value):
        for item in parse_batch_value(batch_value):
            spec = parse_template_spec(item, self.errors)
            if spec:
                self.pending.append({'Kind': 'add-template', 'Spec': spec})

    def do_set_template(self, batch_value):
        for item in parse_batch_value(batch_value):
            spec = parse_template_spec(item, self.errors)
            if spec:
                self.pending.append({'Kind': 'set-template', 'Spec': spec})

    def do_remove_template(self, batch_value):
        for item in parse_batch_value(batch_value):
            spec = parse_template_spec(item, self.errors, name_only=True)
            if spec:
                self.pending.append({'Kind': 'remove-template', 'Spec': spec})

    def do_modify_property(self, batch_value):
        allowed = ["setForNewObjects", "setForAttributesByDefault",
                   "independentRightsOfChildObjects"]
        for item in parse_batch_value(batch_value):
            equals = item.find('=')
            if equals < 1:
                self.errors.append(f"{item} : ожидается 'свойство=true' или 'свойство=false'")
                continue
            name = item[:equals].strip()
            value = item[equals + 1:].strip().lower()
            canonical = None
            for candidate in allowed:
                if candidate.lower() == name.lower():
                    canonical = candidate
                    break
            if canonical is None:
                self.errors.append(f"{name} : неизвестное свойство роли, допустимы "
                                   f"{', '.join(allowed)}")
                continue
            if value not in ('true', 'false'):
                self.errors.append(f"{item} : значение должно быть true или false")
                continue
            self.pending.append({'Kind': 'modify-property',
                                 'Spec': {'Name': canonical, 'Value': value}})

    def do_set_meta(self, field, value):
        self.pending.append({'Kind': 'set-meta',
                             'Spec': {'Field': field,
                                      'Text': resolve_text_from_file(value)}})

    # --- Apply* ---
    def apply_add_rights(self, spec):
        obj_node = find_object_node(self.root, spec['Name'])
        created = False
        if obj_node is None:
            obj_node = new_object_node(spec['Name'], get_child_indent(self.root, self.root))
            insert_object_node(self.root, obj_node, spec['Name'],
                               self.config_root, self.notes)
            created = True
        existing = [right_node_name(node) for node in right_nodes(obj_node)]
        wanted = list(spec['Rights'])
        merged = []
        for name in existing + wanted:
            if name.lower() not in [item.lower() for item in merged]:
                merged.append(name)
        closure = rc.close_rights_dependencies(
            spec['Name'],
            [{'Name': name, 'Value': "true", 'Condition': None} for name in merged],
            self.format_rank)
        final = [right['Name'] for right in closure['Rights']]
        added = []
        indent = get_child_indent(obj_node, self.root)
        for right_name in final:
            if not self.test_right_stored(spec['Name'], right_name, "true"):
                continue
            node = find_right_node(obj_node, right_name)
            if node is not None:
                if right_node_value(node) != 'true':
                    child(node, 'value').text = 'true'
                    added.append(right_name)
                    self.modify_count += 1
                    self.rights_dirty = True
                continue
            insert_right_canonical(
                self.root, obj_node, new_right_node(right_name, 'true', indent), spec['Name'])
            added.append(right_name)
            self.add_count += 1
            self.rights_dirty = True
        if created and not added:
            remove_node_with_whitespace(obj_node)
            return
        if added:
            extra = [name for name in added if name not in wanted]
            note = f"     {spec['Name']}: добавлено — {', '.join(added)}"
            if extra:
                note += f" (по зависимости: {', '.join(extra)})"
            self.notes.append(note)
        else:
            self.notes.append(f"     {spec['Name']}: права уже выданы, изменений нет")

    def apply_set_rights(self, spec):
        obj_node = find_object_node(self.root, spec['Name'])
        if obj_node is None:
            self.apply_add_rights(spec)
            return
        dropped_rls = 0
        for node in right_nodes(obj_node):
            if child(node, 'restrictionByCondition') is not None:
                dropped_rls += 1
            remove_node_with_whitespace(node)
            self.remove_count += 1
        closure = rc.close_rights_dependencies(
            spec['Name'],
            [{'Name': name, 'Value': "true", 'Condition': None} for name in spec['Rights']],
            self.format_rank)
        indent = get_child_indent(obj_node, self.root)
        for right in closure['Rights']:
            if not self.test_right_stored(spec['Name'], right['Name'], "true"):
                continue
            insert_right_canonical(
                self.root, obj_node, new_right_node(right['Name'], 'true', indent), spec['Name'])
            self.add_count += 1
        self.rights_dirty = True
        self.notes.append(f"     {spec['Name']}: набор прав заменён")
        if dropped_rls:
            self.notes.append(f"[WARN] {spec['Name']}: снято ограничений RLS: {dropped_rls}")
        remove_object_if_empty(obj_node, self.notes)

    def apply_remove_rights(self, spec):
        obj_node = find_object_node(self.root, spec['Name'])
        if obj_node is None:
            self.notes.append(f"     {spec['Name']}: объекта нет в роли, пропуск")
            return
        if not spec['Rights']:
            remove_node_with_whitespace(obj_node)
            self.remove_count += 1
            self.rights_dirty = True
            self.notes.append(f"     {spec['Name']}: узел объекта удалён")
            return
        to_remove = []
        for right_name in spec['Rights']:
            to_remove.append(right_name)
            for dependent in get_dependent_rights(spec['Name'], right_name):
                if dependent not in to_remove:
                    to_remove.append(dependent)
        removed = []
        for right_name in to_remove:
            node = find_right_node(obj_node, right_name)
            if node is None:
                continue
            remove_node_with_whitespace(node)
            removed.append(right_name)
            self.remove_count += 1
            self.rights_dirty = True
        if not removed:
            self.notes.append(f"     {spec['Name']}: перечисленных прав нет, изменений нет")
            return
        cascade = [name for name in removed if name not in spec['Rights']]
        note = f"     {spec['Name']}: снято — {', '.join(removed)}"
        if cascade:
            note += f" (каскадом: {', '.join(cascade)})"
        self.notes.append(note)
        remove_object_if_empty(obj_node, self.notes)

    def apply_deny_rights(self, spec):
        obj_node = find_object_node(self.root, spec['Name'])
        created = False
        if obj_node is None:
            obj_node = new_object_node(spec['Name'], get_child_indent(self.root, self.root))
            insert_object_node(self.root, obj_node, spec['Name'],
                               self.config_root, self.notes)
            created = True
        to_deny = []
        for right_name in spec['Rights']:
            to_deny.append(right_name)
            for dependent in get_dependent_rights(spec['Name'], right_name):
                if dependent not in to_deny:
                    to_deny.append(dependent)
        denied = []
        indent = get_child_indent(obj_node, self.root)
        for right_name in to_deny:
            if not self.test_right_stored(spec['Name'], right_name, "false"):
                continue
            node = find_right_node(obj_node, right_name)
            if node is not None:
                if right_node_value(node) == 'false':
                    continue
                child(node, 'value').text = 'false'
                self.modify_count += 1
            else:
                insert_right_canonical(
                    self.root, obj_node, new_right_node(right_name, 'false', indent),
                    spec['Name'])
                self.add_count += 1
            denied.append(right_name)
            self.rights_dirty = True
        if not denied:
            if created:
                remove_node_with_whitespace(obj_node)
            prefix = f"{spec['Name']}."
            if any(item.startswith(prefix) for item in self.dropped_by_default):
                reason = "запрет совпадает с умолчанием роли и платформой не хранится"
            else:
                reason = "права уже запрещены"
            self.notes.append(f"     {spec['Name']}: {reason}, изменений нет")
            return
        cascade = [name for name in denied if name not in spec['Rights']]
        note = f"     {spec['Name']}: запрещено — {', '.join(denied)}"
        if cascade:
            note += f" (каскадом: {', '.join(cascade)})"
        self.notes.append(note)

    # --- RLS ---
    def apply_set_rls(self, spec):
        obj_node = find_object_node(self.root, spec['Object'])
        error = (f"{spec['Object']}.{spec['Right']}: право не выдано — сначала add-rights, "
                 f"ограничение без права платформа игнорирует")
        if obj_node is None:
            self.errors.append(error)
            return
        right_node = find_right_node(obj_node, spec['Right'])
        if right_node is None or right_node_value(right_node) != 'true':
            self.errors.append(error)
            return
        indent = get_child_indent(obj_node, self.root) + "\t"
        existing = [node for node in right_node if localname(node.tag) == 'restrictionByCondition']
        target = None
        for node in existing:
            if same_field_set(get_restriction_fields(node), spec['Fields']):
                target = node
                break
        for match in re.finditer(r'#([A-Za-zА-Яа-яЁё0-9_]+)\s*\(', str(spec['Condition'])):
            template_name = match.group(1)
            if template_name in ('Если', 'Тогда', 'Иначе', 'КонецЕсли'):
                continue
            if find_template_node(self.root, template_name) is None:
                print(f"[role-edit] {spec['Object']}.{spec['Right']}: условие ссылается на "
                      f"шаблон '{template_name}', которого в роли нет", file=sys.stderr)
        new_node = new_restriction_node(indent, spec['Fields'], spec['Condition'])
        if target is not None:
            parent = target.getparent()
            new_node.tail = target.tail
            parent.replace(target, new_node)
            self.modify_count += 1
            self.notes.append(f"     {spec['Object']}.{spec['Right']}: ограничение заменено")
        else:
            ref_node = None
            if not spec['Fields']:
                for node in existing:
                    if get_restriction_fields(node):
                        ref_node = node
                        break
            insert_before(right_node, new_node, ref_node, indent)
            self.add_count += 1
            self.notes.append(f"     {spec['Object']}.{spec['Right']}: ограничение добавлено")
        self.rights_dirty = True

    def apply_remove_rls(self, spec):
        obj_node = find_object_node(self.root, spec['Object'])
        if obj_node is None:
            self.notes.append(f"     {spec['Object']}: объекта нет в роли, пропуск")
            return
        right_node = find_right_node(obj_node, spec['Right'])
        if right_node is None:
            self.notes.append(f"     {spec['Object']}.{spec['Right']}: права нет в роли, пропуск")
            return
        removed = 0
        for node in [item for item in right_node
                     if localname(item.tag) == 'restrictionByCondition']:
            if spec['Fields'] and not same_field_set(get_restriction_fields(node), spec['Fields']):
                continue
            remove_node_with_whitespace(node)
            removed += 1
        if not removed:
            self.notes.append(f"     {spec['Object']}.{spec['Right']}: ограничений нет, "
                              f"изменений нет")
            return
        self.remove_count += removed
        self.rights_dirty = True
        self.notes.append(f"     {spec['Object']}.{spec['Right']}: снято ограничений — {removed}")

    # --- templates ---
    def apply_add_template(self, spec, allow_replace=False):
        existing = find_template_node(self.root, spec['Name'])
        if existing is not None and not allow_replace:
            self.errors.append(f"{spec['Name']}: шаблон с таким именем уже есть — "
                               f"используйте set-template")
            return
        indent = get_child_indent(self.root, self.root)
        new_node = new_template_node(indent, spec['Name'], spec['Condition'])
        if existing is not None:
            parent = existing.getparent()
            new_node.tail = existing.tail
            parent.replace(existing, new_node)
            self.modify_count += 1
            self.notes.append(f"     {spec['Name']}: шаблон заменён")
        else:
            insert_before(self.root, new_node, None, indent)
            self.add_count += 1
            self.notes.append(f"     {spec['Name']}: шаблон добавлен")
        self.rights_dirty = True

    def apply_remove_template(self, spec):
        node = find_template_node(self.root, spec['Name'])
        if node is None:
            self.notes.append(f"     {spec['Name']}: шаблона нет в роли, пропуск")
            return
        identifier = template_identifier(spec['Name'])
        users = []
        for obj_node in object_nodes(self.root):
            for right_node in right_nodes(obj_node):
                for restriction in [item for item in right_node
                                    if localname(item.tag) == 'restrictionByCondition']:
                    condition_node = child(restriction, 'condition')
                    if condition_node is not None and re.search(
                            '#' + re.escape(identifier) + r'\s*\(',
                            condition_node.text or ''):
                        users.append(f"{object_node_name(obj_node)}."
                                     f"{right_node_name(right_node)}")
        remove_node_with_whitespace(node)
        self.remove_count += 1
        self.rights_dirty = True
        self.notes.append(f"     {spec['Name']}: шаблон удалён")
        if users:
            print(f"[role-edit] На шаблон '{identifier}' ещё ссылаются: "
                  f"{', '.join(users)}", file=sys.stderr)

    # --- flags and metadata ---
    def apply_modify_property(self, spec):
        node = None
        for candidate in self.root:
            if localname(candidate.tag) == spec['Name']:
                node = candidate
                break
        if node is None:
            self.notes.append(f"[WARN] {spec['Name']}: свойства нет в файле роли, пропуск")
            return
        if (node.text or '') == spec['Value']:
            self.notes.append(f"     {spec['Name']}: уже {spec['Value']}, изменений нет")
            return
        node.text = spec['Value']
        if spec['Name'] == 'setForNewObjects':
            self.role_sfno = spec['Value']
        if spec['Name'] == 'setForAttributesByDefault':
            self.role_sfab = spec['Value']
        self.modify_count += 1
        self.rights_dirty = True
        self.notes.append(f"     {spec['Name']} = {spec['Value']}")
        if spec['Name'] == 'setForNewObjects' and spec['Value'] == 'true':
            print("[role-edit] setForNewObjects=true: платформа пересчитает хранимые права "
                  "роли при первой же загрузке — часть явных записей исчезнет",
                  file=sys.stderr)

    def edit_role_metadata(self, field, text):
        role_xml_path = self.role_xml_path
        if not os.path.isfile(role_xml_path):
            self.errors.append(f"Файл метаданных роли не найден: {role_xml_path}")
            return
        if self.meta_doc is None:
            self.meta_doc = etree.parse(
                role_xml_path, etree.XMLParser(remove_blank_text=False))
        meta_root = self.meta_doc.getroot()
        properties = None
        for node in meta_root.iter():
            if localname(node.tag) == 'Role':
                properties = child(node, 'Properties')
                break
        if properties is None:
            self.errors.append(f"В метаданных роли нет блока <Properties>: {role_xml_path}")
            return
        node = child(properties, field)
        indent = get_child_indent(properties, meta_root)
        if field == 'Synonym':
            new_node = etree.Element(qn('Synonym', MD_NS))
            if text:
                item = etree.SubElement(new_node, qn('item', V8_NS))
                lang = etree.SubElement(item, qn('lang', V8_NS))
                lang.text = 'ru'
                content = etree.SubElement(item, qn('content', V8_NS))
                content.text = text
                new_node.text = "\r\n" + indent + "\t"
                item.text = "\r\n" + indent + "\t\t"
                lang.tail = "\r\n" + indent + "\t\t"
                content.tail = "\r\n" + indent + "\t"
                item.tail = "\r\n" + indent
        else:
            new_node = etree.Element(qn('Comment', MD_NS))
            new_node.text = text or None
        if node is not None:
            new_node.tail = node.tail
            properties.replace(node, new_node)
        else:
            insert_before(properties, new_node, None, indent)
        self.meta_dirty = True
        self.modify_count += 1
        self.notes.append(f"     {field} обновлён в метаданных роли")


def get_restriction_fields(restriction_node):
    return [node.text or '' for node in restriction_node
            if localname(node.tag) == 'field']


def same_field_set(left, right):
    if len(left) != len(right):
        return False
    return sorted(item.lower() for item in left) == sorted(item.lower() for item in right)


# --- XML style on save ------------------------------------------------------

def detect_xml_style(path):
    if not os.path.isfile(path):
        return None
    with open(path, 'rb') as handle:
        raw = handle.read()
    bom = raw[:3] == b'\xef\xbb\xbf'
    body = (raw[3:] if bom else raw).decode('utf-8', 'replace')
    match = re.search(r'encoding="([^"]+)"', body[:200])
    return {
        'bom': bom,
        'crlf': "\r\n" in body,
        'enc': match.group(1) if match else 'utf-8',
        'final_nl': body.endswith('\n'),
    }


def finalize_xml_text(text, style):
    if text.startswith('\ufeff'):
        text = text[1:]
    enc_decl = style['enc'] if style else 'UTF-8'
    text = text.replace('encoding="utf-8"', 'encoding="' + enc_decl + '"')
    text = re.sub(
        r'(?s)<!\[CDATA\[.*?\]\]>|<!--.*?-->|<\?.*?\?>|(?<=\S) />',
        lambda match: '/>' if match.group(0) == ' />' else match.group(0),
        text)
    text = text.replace("\r\n", "\n").rstrip("\n")
    if style and style['final_nl']:
        text += "\n"
    if (not style) or style['crlf']:
        text = text.replace("\n", "\r\n")
    return text


def save_xml_preserving_style(tree, path):
    style = detect_xml_style(path)
    xml_eol.normalise_layout(tree)
    data = etree.tostring(tree, xml_declaration=True, encoding='UTF-8')
    data = data.replace(b"<?xml version='1.0' encoding='UTF-8'?>",
                        b'<?xml version="1.0" encoding="utf-8"?>')
    text = finalize_xml_text(data.decode('utf-8'), style)
    with open(path, 'wb') as handle:
        if style is None or style['bom']:
            handle.write(b'\xef\xbb\xbf')
        handle.write(text.encode('utf-8'))


# --- Path resolution --------------------------------------------------------

def resolve_role_paths(input_path):
    if not os.path.exists(input_path):
        print(f"[role-edit] Путь не найден: {input_path}", file=sys.stderr)
        sys.exit(1)
    full = os.path.abspath(input_path)
    rights_path = None
    if os.path.isfile(full):
        if os.path.basename(full) == 'Rights.xml':
            rights_path = full
        else:
            directory = os.path.dirname(full)
            name = os.path.splitext(os.path.basename(full))[0]
            rights_path = os.path.join(directory, name, 'Ext', 'Rights.xml')
    else:
        for candidate in (os.path.join(full, 'Ext', 'Rights.xml'),
                          os.path.join(full, 'Rights.xml')):
            if os.path.isfile(candidate):
                rights_path = candidate
                break
    if not rights_path or not os.path.isfile(rights_path):
        print(f"[role-edit] Rights.xml не найден для пути: {input_path}", file=sys.stderr)
        print("  Ожидается каталог роли, Roles/Имя.xml или Roles/Имя/Ext/Rights.xml.",
              file=sys.stderr)
        sys.exit(1)
    rights_path = os.path.abspath(rights_path)
    role_dir = os.path.dirname(os.path.dirname(rights_path))
    role_name = os.path.basename(role_dir)
    roles_dir = os.path.dirname(role_dir)
    return {
        'RightsPath': rights_path,
        'RoleXmlPath': os.path.join(roles_dir, role_name + '.xml'),
        'RoleName': role_name,
        'ConfigRoot': os.path.dirname(roles_dir),
    }


def main():
    global TEXT_BASE_DIR
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(
        description='Edit an existing 1C role rights in place', allow_abbrev=False)
    parser.add_argument('-RolePath', '-Path', '-RightsPath', dest='RolePath', required=True)
    parser.add_argument('-DefinitionFile', default=None)
    parser.add_argument('-Operation', default=None)
    parser.add_argument('-Value', default='')
    parser.add_argument('-NoValidate', action='store_true')
    args = parser.parse_args()

    if args.DefinitionFile and args.Operation:
        print("[role-edit] Укажите либо -DefinitionFile, либо -Operation, но не оба сразу",
              file=sys.stderr)
        sys.exit(1)
    if not args.DefinitionFile and not args.Operation:
        print("[role-edit] Укажите -Operation с -Value или -DefinitionFile", file=sys.stderr)
        sys.exit(1)

    paths = resolve_role_paths(args.RolePath)
    rights_path = paths['RightsPath']
    role_xml_path = paths['RoleXmlPath']
    config_root = paths['ConfigRoot']

    TEXT_BASE_DIR = (os.path.dirname(os.path.abspath(args.DefinitionFile))
                     if args.DefinitionFile else os.path.dirname(rights_path))

    guard_target = role_xml_path if os.path.exists(role_xml_path) else rights_path
    support_guard.assert_edit_allowed(guard_target, "editable")

    validator_path = os.path.abspath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "..", "1c-role-validate",
        "scripts", "role-validate.py"))
    if not args.NoValidate and not os.path.isfile(validator_path):
        print(f"[ERROR] Обязательная автопроверка не может быть выполнена: role-validate "
              f"не найден по пути {validator_path}. Роль не изменена; -NoValidate "
              f"отключает проверку явно.", file=sys.stderr)
        sys.exit(1)

    try:
        tree = etree.parse(rights_path, etree.XMLParser(remove_blank_text=False))
    except etree.XMLSyntaxError as exc:
        print(f"[role-edit] Rights.xml не разобран: {exc}", file=sys.stderr)
        sys.exit(1)
    root = tree.getroot()
    format_version = root.get('version') or '2.17'
    format_rank = rc.get_format_rank(format_version)
    role_sfno = child_text(root, 'setForNewObjects') or 'false'
    role_sfab = child_text(root, 'setForAttributesByDefault') or 'true'

    editor = Editor(root, config_root, paths['RoleName'], role_sfno, role_sfab, format_rank)
    editor.role_xml_path = role_xml_path

    operations = []
    if args.DefinitionFile:
        if not os.path.exists(args.DefinitionFile):
            print(f"[ERROR] Файл не найден: {args.DefinitionFile}", file=sys.stderr)
            sys.exit(1)
        json_text = rc.read_json_input_file(args.DefinitionFile)
        parsed = rc.parse_json_input(
            json_text, f"-DefinitionFile '{args.DefinitionFile}'",
            "JSON-объект или массив операций")
        items = parsed if isinstance(parsed, list) else [parsed]
        for item in items:
            if not isinstance(item, dict):
                editor.errors.append(f"Операция должна быть объектом: {item!r}")
                continue
            operation = item.get('operation')
            if operation is None:
                operation = item.get('op')
            value = item.get('value')
            operations.append({
                'Operation': '' if operation is None else str(operation),
                'Value': '' if value is None else str(value),
            })
    else:
        operations.append({'Operation': args.Operation, 'Value': args.Value})

    for operation in operations:
        name = operation['Operation'].strip()
        value = operation['Value']
        lowered = name.lower()
        if lowered == 'add-rights':
            editor.do_add_rights(value)
        elif lowered == 'set-rights':
            editor.do_set_rights(value)
        elif lowered == 'remove-rights':
            editor.do_remove_rights(value)
        elif lowered == 'deny-rights':
            editor.do_deny_rights(value)
        elif lowered == 'set-rls':
            editor.do_set_rls(value)
        elif lowered == 'remove-rls':
            editor.do_remove_rls(value)
        elif lowered == 'add-template':
            editor.do_add_template(value)
        elif lowered == 'set-template':
            editor.do_set_template(value)
        elif lowered == 'remove-template':
            editor.do_remove_template(value)
        elif lowered == 'modify-property':
            editor.do_modify_property(value)
        elif lowered == 'set-synonym':
            editor.do_set_meta('Synonym', value)
        elif lowered == 'set-comment':
            editor.do_set_meta('Comment', value)
        else:
            editor.errors.append(f"Неизвестная операция: {name}")

    def refuse():
        print(f"[role-edit] Правка не применена: {len(editor.errors)} ошибок во входе.",
              file=sys.stderr)
        for message in editor.errors:
            print(f"  ERROR: {message}", file=sys.stderr)
        sys.exit(1)

    # Refusal BEFORE applying and writing: a half-applied edit is worse than none.
    if editor.errors:
        refuse()

    for item in editor.pending:
        kind = item['Kind']
        spec = item['Spec']
        if kind == 'add-rights':
            editor.apply_add_rights(spec)
        elif kind == 'set-rights':
            editor.apply_set_rights(spec)
        elif kind == 'deny-rights':
            editor.apply_deny_rights(spec)
        elif kind == 'remove-rights':
            editor.apply_remove_rights(spec)
        elif kind == 'add-template':
            editor.apply_add_template(spec)
        elif kind == 'set-template':
            editor.apply_add_template(spec, allow_replace=True)
        elif kind == 'remove-template':
            editor.apply_remove_template(spec)
        elif kind == 'set-rls':
            editor.apply_set_rls(spec)
        elif kind == 'remove-rls':
            editor.apply_remove_rls(spec)
        elif kind == 'modify-property':
            editor.apply_modify_property(spec)
        elif kind == 'set-meta':
            editor.edit_role_metadata(spec['Field'], spec['Text'])

    if editor.errors:
        refuse()

    if editor.rights_dirty:
        save_xml_preserving_style(tree, rights_path)
    if editor.meta_dirty:
        save_xml_preserving_style(editor.meta_doc, role_xml_path)

    print(f"[OK] Роль '{paths['RoleName']}' обновлена")
    print(f"     Rights:   {rights_path}")
    for note in editor.notes:
        print(note)
    print(f"     Added: {editor.add_count}, Removed: {editor.remove_count}, "
          f"Modified: {editor.modify_count}")
    if editor.dropped_by_default:
        print(f"[role-edit] Не записаны права, совпадающие с умолчанием роли (платформа "
              f"их не хранит): {', '.join(editor.dropped_by_default)}", file=sys.stderr)
        print("  Запрет хранится у реквизитов и табличных частей (они наследуют права "
              "объекта) либо в роли с setForNewObjects=true; выдача прав — наоборот.",
              file=sys.stderr)

    validate_exit_code = 0
    if not args.NoValidate:
        sys.stdout.flush()
        print("")
        print("--- Running role-validate ---")
        completed = subprocess.run(
            [sys.executable, "-B", validator_path, "-RightsPath", rights_path])
        validate_exit_code = completed.returncode
        if validate_exit_code != 0:
            print(f"[ERROR] role-validate завершился с кодом {validate_exit_code}: "
                  f"изменение записано, но роль не проходит проверку. Разберите вывод "
                  f"выше перед загрузкой в базу.", file=sys.stderr)
    sys.exit(validate_exit_code)


if __name__ == '__main__':
    main()
