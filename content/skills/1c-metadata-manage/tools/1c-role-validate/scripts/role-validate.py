#!/usr/bin/env python3
# role-validate v1.12 — Validate 1C role Rights.xml structure
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Synced with role-validate.ps1 v1.10 (upstream 4a8f523): the 27-type rights tables with
# ExternalDataSource and the data-history rights, nested-kind rights with parent owners,
# the whole-service refusal, format version matching against the role descriptor / dump,
# and the MaxErrors stop. Local: the rights tables are shared with role-compile.py, so
# the two ports cannot drift; user-facing diagnostics are Russian.
"""Validate a role Rights.xml: root, flags, objects, rights, nested kinds, RLS, templates,
metadata, format version and registration in Configuration.xml."""

import argparse
import importlib.util
import os
import re
import sys

from lxml import etree


# The rights tables must be identical to role-compile (docs/role-manage.md §5). Sharing
# the module instead of copying the tables makes that structural rather than a promise.
_COMPILE_PATH = os.path.abspath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..", "1c-role-compile", "scripts",
    "role-compile.py"))
_compile_spec = importlib.util.spec_from_file_location("_role_compile_tables", _COMPILE_PATH)
role_compile = importlib.util.module_from_spec(_compile_spec)
_compile_spec.loader.exec_module(role_compile)

KNOWN_RIGHTS = role_compile.KNOWN_RIGHTS
NESTED_KIND_RIGHTS = role_compile.NESTED_KIND_RIGHTS
KIND_OWNERS = role_compile.KIND_OWNERS
NESTED_KIND_RIGHTS_BY_TYPE = role_compile.NESTED_KIND_RIGHTS_BY_TYPE
NO_RIGHTS_TYPES = role_compile.NO_RIGHTS_TYPES
get_object_type = role_compile.get_object_type
is_nested_object = role_compile.is_nested_object
get_nested_kind = role_compile.get_nested_kind
get_nested_rights = role_compile.get_nested_rights
find_similar = role_compile.find_similar

GUID_PATTERN = re.compile(
    r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$',
    re.IGNORECASE
)

RIGHTS_NS = 'http://v8.1c.ru/8.2/roles'

SERVICE_LEAF_HINTS = {
    "WebService": "{0}.Operation.<Operation>",
    "HTTPService": "{0}.URLTemplate.<Template>.Method.<Method>",
    "IntegrationService": "{0}.IntegrationServiceChannel.<Channel>",
}


def localname(tag):
    return etree.QName(tag).localname if isinstance(tag, str) else None


def namespace(tag):
    return etree.QName(tag).namespace if isinstance(tag, str) else None


def get_child_text(parent, child_name):
    for child in parent:
        if localname(child.tag) == child_name:
            return child.text or ''
    return ''


def format_type_error(object_name, object_type):
    if object_type in NO_RIGHTS_TYPES:
        return (f"{object_name}: тип '{object_type}' не имеет прав в роли — "
                f"уберите блок")
    similar = find_similar(object_type, list(KNOWN_RIGHTS))
    sug = f" Возможно: {', '.join(similar)}?" if similar else ""
    return f"{object_name}: неизвестный тип объекта '{object_type}'.{sug}"


def get_root_version(xml_path):
    """The version attribute of the file's ROOT element (first tag, first 4096 bytes)."""
    if not os.path.isfile(xml_path):
        return None
    with open(xml_path, 'rb') as handle:
        head = handle.read(4096)
    try:
        text = head.decode('utf-8', 'replace')
    except Exception:  # noqa: BLE001
        return None
    match = re.search(r'<[A-Za-z_][\w.:-]*(\s[^>]*)?/?>', text)
    if not match:
        return None
    version = re.search(r'(?:^|\s)version="([^"]*)"', match.group(1) or '')
    return version.group(1) if version else None


def test_external_object_root(xml_path):
    if not os.path.exists(xml_path):
        return False
    try:
        root = etree.parse(xml_path, etree.XMLParser(remove_blank_text=False)).getroot()
        for child in root:
            if isinstance(child.tag, str):
                return localname(child.tag) in ('ExternalDataProcessor', 'ExternalReport')
    except Exception:  # noqa: BLE001
        return False
    return False


def find_dump_anchor(start_dir):
    current = start_dir
    for _ in range(15):
        if not current:
            break
        if test_external_object_root(current + '.xml'):
            return current + '.xml'
        candidate = os.path.join(current, 'Configuration.xml')
        if os.path.isfile(candidate):
            return candidate
        parent = os.path.dirname(current)
        if not parent or parent == current:
            break
        current = parent
    return None


def get_ext_body_owner(body_path):
    ext_dir = os.path.dirname(body_path)
    if os.path.basename(ext_dir) != 'Ext':
        return None
    object_dir = os.path.dirname(ext_dir)
    if os.path.isfile(object_dir + '.xml'):
        return object_dir + '.xml'
    config = os.path.join(object_dir, 'Configuration.xml')
    if os.path.isfile(config):
        return config
    return None


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        description='Validate 1C role Rights.xml structure', allow_abbrev=False)
    parser.add_argument('path', nargs='?', default=None,
                        help='Rights.xml / role folder (positional, as in the .ps1 canon)')
    parser.add_argument('-RightsPath', '-Path', dest='RightsPath', default=None)
    parser.add_argument('-OutFile', dest='OutFile', default='')
    parser.add_argument('-Detailed', dest='Detailed', action='store_true')
    parser.add_argument('-MaxErrors', dest='MaxErrors', type=int, default=30)
    args = parser.parse_args()

    if args.path and args.RightsPath:
        parser.error('укажите путь либо позиционно, либо через -RightsPath, но не оба сразу')
    rights_path = args.RightsPath or args.path
    if not rights_path:
        parser.error('обязательный параметр -RightsPath (или позиционный путь) не задан')
    out_file = args.OutFile

    if not os.path.isabs(rights_path):
        rights_path = os.path.join(os.getcwd(), rights_path)

    # A: Directory → Ext/Rights.xml
    if os.path.isdir(rights_path):
        rights_path = os.path.join(rights_path, 'Ext', 'Rights.xml')
    # B1: Missing Ext/
    if not os.path.exists(rights_path):
        filename = os.path.basename(rights_path)
        if filename == 'Rights.xml':
            candidate = os.path.join(os.path.dirname(rights_path), 'Ext', filename)
            if os.path.exists(candidate):
                rights_path = candidate

    resolved_path = os.path.abspath(rights_path)

    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "_common"))
    import foreign_hint  # noqa: E402
    _foreign = foreign_hint.file_hint(resolved_path)
    if _foreign is not None and _foreign["skill"] != "role-validate":
        print(f"[ERROR] {_foreign['error']}")
        sys.exit(1)

    # Auto-detect metadata: Roles/Name/Ext/Rights.xml → Roles/Name.xml
    ext_dir = os.path.dirname(resolved_path)
    role_dir = os.path.dirname(ext_dir)
    roles_dir = os.path.dirname(role_dir)
    role_dir_name = os.path.basename(role_dir)
    metadata_path = os.path.join(roles_dir, f'{role_dir_name}.xml')

    lines = []
    errors = 0
    warnings = 0
    ok_count = 0
    stopped = False

    def report_ok(message):
        nonlocal ok_count
        ok_count += 1
        if args.Detailed:
            lines.append(f'[OK]    {message}')

    def report_warn(message):
        nonlocal warnings
        warnings += 1
        lines.append(f'[WARN]  {message}')

    def report_error(message):
        nonlocal errors, stopped
        errors += 1
        lines.append(f'[ERROR] {message}')
        if errors >= args.MaxErrors:
            stopped = True

    def write_output(text):
        if out_file:
            out_path = out_file if os.path.isabs(out_file) else os.path.join(os.getcwd(), out_file)
            out_dir = os.path.dirname(out_path)
            if out_dir and not os.path.exists(out_dir):
                os.makedirs(out_dir, exist_ok=True)
            with open(out_path, 'w', encoding='utf-8-sig', newline='') as handle:
                handle.write(text)
            print(f'Written to: {out_path}')
        else:
            print(text)

    if not os.path.exists(rights_path):
        report_error(f'Файл не найден: {rights_path}')
        write_output('\n'.join(lines))
        sys.exit(1)

    try:
        xml_doc = etree.parse(rights_path, etree.XMLParser(remove_blank_text=False))
        report_ok('XML well-formed')
    except etree.XMLSyntaxError as exc:
        report_error(f'XML не разобран: {exc}')
        write_output('\n'.join(lines))
        sys.exit(1)

    root = xml_doc.getroot()
    root_local = localname(root.tag)
    root_ns = namespace(root.tag) or ''

    if root_local != 'Rights':
        report_error(f"Корневой элемент '{root_local}', ожидался 'Rights'")
    elif root_ns != RIGHTS_NS:
        report_warn(f"Пространство имён '{root_ns}', ожидалось '{RIGHTS_NS}'")
    else:
        report_ok('Root element: <Rights> with correct namespace')

    flag_names = ['setForNewObjects', 'setForAttributesByDefault',
                  'independentRightsOfChildObjects']
    flags_found = 0
    for flag in flag_names:
        nodes = root.findall(f'{{{RIGHTS_NS}}}{flag}')
        if nodes:
            value = nodes[0].text or ''
            if value not in ('true', 'false'):
                report_warn(f"{flag} = '{value}' (ожидалось 'true' или 'false')")
            flags_found += 1
        else:
            report_warn(f'Отсутствует глобальный флаг: {flag}')
    if flags_found == 3:
        report_ok('3 global flags present')

    objects = [node for node in root.iter()
               if localname(node.tag) == 'object' and namespace(node.tag) == RIGHTS_NS]
    obj_count = len(objects)
    right_count = 0
    rls_count = 0

    for obj in objects:
        if stopped:
            break
        obj_name = ''
        for child in obj:
            if localname(child.tag) == 'name':
                obj_name = child.text or ''
                break
        if not obj_name:
            report_error('Объект без <name>')
            continue

        object_type = get_object_type(obj_name)
        is_nested = is_nested_object(obj_name)
        nested_kind = get_nested_kind(obj_name) if is_nested else None
        type_known = object_type in KNOWN_RIGHTS

        if not type_known:
            report_error(format_type_error(obj_name, object_type))
        elif (is_nested and nested_kind in KIND_OWNERS
              and object_type != KIND_OWNERS[nested_kind]):
            report_error(f"{obj_name}: вид '{nested_kind}' бывает только у "
                         f"{KIND_OWNERS[nested_kind]}")
        elif is_nested and get_nested_rights(object_type, nested_kind) is None:
            report_error(f"{obj_name}: неизвестный вид вложенности '{nested_kind}'")
        elif not is_nested and object_type in SERVICE_LEAF_HINTS:
            report_error(f"{obj_name}: право на сервис целиком не действует — назначайте "
                         f"права на вложенные объекты: "
                         f"{SERVICE_LEAF_HINTS[object_type].format(obj_name)}")

        for child in obj:
            if stopped:
                break
            if localname(child.tag) != 'right':
                continue
            right_name = ''
            right_value = ''
            for node in child:
                if localname(node.tag) == 'name':
                    right_name = node.text or ''
                elif localname(node.tag) == 'value':
                    right_value = node.text or ''
                elif localname(node.tag) == 'restrictionByCondition':
                    rls_count += 1
                    condition = None
                    for inner in node:
                        if localname(inner.tag) == 'condition':
                            condition = inner
                            break
                    if condition is None or not (condition.text or ''):
                        report_warn(f"{obj_name}: условие RLS для '{right_name}' пусто")

            if not right_name:
                report_error(f'{obj_name}: <right> без <name>')
                continue
            if right_value not in ('true', 'false'):
                report_error(f"{obj_name}: у права '{right_name}' недопустимое значение "
                             f"'{right_value}'")
                continue

            right_count += 1

            if not type_known:
                continue
            if is_nested:
                valid_nested = get_nested_rights(object_type, nested_kind)
                if valid_nested is not None and right_name not in valid_nested:
                    report_error(f"{obj_name}: право '{right_name}' недопустимо для вида "
                                 f"'{nested_kind}' (допустимо: {', '.join(valid_nested)})")
            else:
                valid_rights = KNOWN_RIGHTS[object_type]
                if right_name not in valid_rights:
                    similar = find_similar(right_name, valid_rights)
                    sug = f" Возможно: {', '.join(similar)}?" if similar else ""
                    report_error(f"{obj_name}: право '{right_name}' не существует у типа "
                                 f"'{object_type}'.{sug}")

    if not stopped:
        report_ok(f'{obj_count} objects, {right_count} rights')
        if rls_count > 0:
            report_ok(f'{rls_count} RLS restrictions')

    templates = [node for node in root.iter()
                 if localname(node.tag) == 'restrictionTemplate'
                 and namespace(node.tag) == RIGHTS_NS]
    if not stopped and templates:
        template_names = []
        for template in templates:
            template_name = ''
            template_condition = ''
            for child in template:
                if localname(child.tag) == 'name':
                    template_name = child.text or ''
                elif localname(child.tag) == 'condition':
                    template_condition = child.text or ''
            if not template_name:
                report_warn('Шаблон ограничения без <name>')
            else:
                paren = template_name.find('(')
                template_names.append(template_name[:paren] if paren > 0 else template_name)
            if not template_condition:
                report_warn(f"Шаблон '{template_name}': пустое <condition>")
        report_ok(f'{len(templates)} templates: {", ".join(template_names)}')

    inferred_role_name = ''
    if not stopped and os.path.isfile(metadata_path):
        lines.append('')
        try:
            meta_root = etree.parse(
                metadata_path, etree.XMLParser(remove_blank_text=False)).getroot()
            role_node = None
            for node in meta_root.iter():
                if localname(node.tag) == 'Role':
                    role_node = node
                    break
            if role_node is None:
                report_error('Metadata: элемент <Role> не найден')
            else:
                uuid_value = role_node.get('uuid', '')
                if GUID_PATTERN.match(uuid_value):
                    report_ok(f'Metadata: UUID valid ({uuid_value})')
                else:
                    report_error(f"Metadata: недопустимый формат UUID '{uuid_value}'")
                name_node = None
                for node in role_node.iter():
                    if localname(node.tag) == 'Name':
                        name_node = node
                        break
                if name_node is not None and (name_node.text or ''):
                    report_ok(f'Metadata: Name = {name_node.text}')
                    inferred_role_name = name_node.text
                else:
                    report_error('Metadata: <Name> пуст или отсутствует')
                synonym_node = None
                for node in role_node.iter():
                    if localname(node.tag) == 'Synonym':
                        synonym_node = node
                        break
                if synonym_node is not None and len(synonym_node) > 0:
                    report_ok('Metadata: Synonym present')
                else:
                    report_warn('Metadata: <Synonym> пуст')
        except etree.XMLSyntaxError as exc:
            report_error(f'Metadata XML не разобран: {exc}')

    # --- Format version: Rights.xml must match the role descriptor; the dump is a warning.
    rights_version = root.get('version')
    if not stopped and rights_version:
        owner_path = get_ext_body_owner(resolved_path)
        owner_version = get_root_version(owner_path) if owner_path else None
        dump_anchor = find_dump_anchor(os.path.dirname(resolved_path))
        dump_version = get_root_version(dump_anchor) if dump_anchor else None
        if owner_version and rights_version != owner_version:
            report_error(
                f"Версия формата {rights_version} отличается от дескриптора роли "
                f"{os.path.basename(owner_path)} ({owner_version}) — платформа откажется "
                f"загружать части одного объекта в разных форматах")
        elif dump_version and rights_version != dump_version:
            report_warn(
                f"Версия формата {rights_version} отличается от выгрузки ({dump_version}) — "
                f"платформа загрузит, но выгрузка перестала быть однородной (типично после "
                f"слияния веток, выгруженных разными платформами)")
        elif owner_version or dump_version:
            report_ok(f'Format version: {rights_version}, matches the descriptor and the dump')

    config_dir = os.path.dirname(roles_dir)
    config_xml_path = os.path.join(config_dir, 'Configuration.xml')

    if not inferred_role_name:
        inferred_role_name = role_dir_name

    if not stopped and os.path.isfile(metadata_path):
        try:
            meta_root2 = etree.parse(
                metadata_path, etree.XMLParser(remove_blank_text=False)).getroot()
            for node in meta_root2.iter():
                if localname(node.tag) == 'Role':
                    for inner in node.iter():
                        if localname(inner.tag) == 'Name' and (inner.text or ''):
                            inferred_role_name = inner.text
                            break
                    break
        except etree.XMLSyntaxError:
            pass

    if not stopped and os.path.exists(config_xml_path):
        lines.append('')
        try:
            config_root = etree.parse(
                config_xml_path, etree.XMLParser(remove_blank_text=False)).getroot()
            child_objects = None
            for node in config_root.iter():
                if localname(node.tag) == 'Configuration':
                    for inner in node:
                        if localname(inner.tag) == 'ChildObjects':
                            child_objects = inner
                            break
                    break
            if child_objects is not None:
                role_nodes = [node for node in child_objects
                              if localname(node.tag) == 'Role']
                found = any((node.text or '') == inferred_role_name for node in role_nodes)
                if found:
                    report_ok(f'Configuration.xml: <Role>{inferred_role_name}</Role> registered')
                else:
                    report_warn(f'Configuration.xml: <Role>{inferred_role_name}</Role> NOT '
                                f'found in ChildObjects')
        except etree.XMLSyntaxError as exc:
            report_warn(f'Configuration.xml: ошибка разбора — {exc}')

    lines.insert(0, f'=== Validation: Role.{inferred_role_name} ===')

    checks = ok_count + errors + warnings
    if errors == 0 and warnings == 0 and not args.Detailed:
        result = f'=== Validation OK: Role.{inferred_role_name} ({checks} checks) ==='
    else:
        lines.append('')
        if stopped:
            lines.append(f'Stopped after {args.MaxErrors} errors. Fix and re-run.')
        lines.append(f'=== Result: {errors} errors, {warnings} warnings ({checks} checks) ===')
        result = '\n'.join(lines)
    write_output(result)
    sys.exit(1 if errors > 0 else 0)


if __name__ == '__main__':
    main()
