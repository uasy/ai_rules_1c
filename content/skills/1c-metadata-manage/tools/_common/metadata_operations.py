# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Local: clean-room Python port of the PowerShell copy/rename contracts.
"""Shared implementation of the Python meta-copy/meta-rename command contracts.

Only exported trees are processed. Copy rolls back its outputs on failure; rename
rolls back failed moves, but reports completed stages after reference-write errors,
matching the PowerShell recovery boundary. No platform or infobase is invoked.
"""
import argparse
import codecs
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import time
import uuid
from xml.dom import minidom
from xml.parsers.expat import ExpatError

import dev_env
import metadata_refs as refs

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS / '_shared'))
import support_guard


def safe_path(path, root=None):
    """Reject link aliases (including dangling leaves) before writes or moves."""
    path = Path(path).absolute()
    if root is not None:
        root = Path(root).absolute()
        if path != root and root not in path.parents:
            raise ValueError(f'Путь вне Configuration: {path}')
    for component in [*reversed(path.parents), path]:
        if component.is_symlink():
            raise ValueError(f'Отказ: symlink в пути: {component}')
    if path.exists():
        info = path.stat()
        if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise ValueError(f'Отказ: не обычный файл/каталог: {path}')
        if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
            raise ValueError(f'Отказ: hardlink файла: {path}')
    return path


def preflight_tree(cfg):
    """Fail closed before mutation; scanners must not hide a linked directory."""
    safe_path(cfg)
    for directory, dirs, files in os.walk(cfg, followlinks=False):
        for name in dirs + files:
            safe_path(Path(directory) / name, cfg)


GUID = re.compile(r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}', re.I)
ORDER = ('Language Subsystem StyleItem Style CommonPicture SessionParameter Role CommonTemplate '
         'FilterCriterion CommonModule CommonAttribute ExchangePlan XDTOPackage WebService HTTPService '
         'WSReference EventSubscription ScheduledJob SettingsStorage FunctionalOption FunctionalOptionsParameter '
         'DefinedType Bot PaletteColor CommonCommand CommandGroup Constant CommonForm Catalog Document '
         'DocumentNumerator Sequence DocumentJournal Enum Report DataProcessor InformationRegister '
         'AccumulationRegister ChartOfCharacteristicTypes ChartOfAccounts AccountingRegister '
         'ChartOfCalculationTypes CalculationRegister BusinessProcess Task ExternalDataSource IntegrationService').split()


def parse_xml(path):
    safe_path(path)
    data = Path(path).read_bytes()
    if re.search(br'<!DOCTYPE\b', data, re.I):
        raise ValueError(f'DTD запрещён: {path}')
    return minidom.parseString(data)


def text(node):
    return ''.join(c.data for c in node.childNodes if c.nodeType in (c.TEXT_NODE, c.CDATA_SECTION_NODE))


def child(node, name):
    return next((e for e in refs.element_children(node) if refs.local_name(e) == name), None)


def set_text(node, value):
    for c in list(node.childNodes):
        node.removeChild(c)
    node.appendChild(node.ownerDocument.createTextNode(value))


def retry_io(action, operation, *paths):
    """Bounded transient Windows lock retries; do not mask other I/O failures."""
    delays = (0.1, 0.2, 0.4, 0.8, 1.0)
    for attempt in range(len(delays) + 1):
        try:
            return action()
        except OSError as exc:
            locked = isinstance(exc, PermissionError) or getattr(exc, 'winerror', None) in (5, 32, 33, 145)
            if not locked or attempt == len(delays):
                hint = (' Закройте 1С/редактор/Проводник, проверьте права и блокировки; '
                        'повторите операцию. Определение PID владельца блокировки недоступно в Python.' if locked else '')
                raise OSError(f'{operation}: {" -> ".join(map(str, paths))}: {exc}.{hint}') from exc
            time.sleep(delays[attempt])


def write_bytes(path, data):
    safe_path(path)
    retry_io(lambda: Path(path).write_bytes(data), 'запись файла', path)


def xml_bytes(doc, source):
    raw = Path(source).read_bytes()
    eol = b'\r\n' if b'\r\n' in raw else b'\n'
    result = doc.toxml(encoding='UTF-8')
    result = result.replace(b'\r\n', b'\n').replace(b'\n', eol)
    # The PS XML writer always emits UTF-8 BOM, unlike BSL (which keeps its BOM).
    return codecs.BOM_UTF8 + result


def save_xml(doc, path, source=None):
    write_bytes(path, xml_bytes(doc, source or path))


def rewrite_bsl(source, destination, specs, new_name):
    raw = Path(source).read_bytes()
    bom = raw.startswith(codecs.BOM_UTF8)
    value = raw.decode('utf-8-sig', errors='strict')
    updated, count = refs.update_bsl_references(value, specs, new_name)
    if count:
        write_bytes(destination, (codecs.BOM_UTF8 if bom else b'') + updated.encode('utf-8'))
    elif Path(source) != Path(destination):
        write_bytes(destination, raw)
    return count


def case_path(path):
    """Resolve existing spellings for Windows-compatible collision checks on POSIX."""
    path = Path(path).absolute()
    if path.exists():
        return path
    if path.parent.is_dir():
        return next((p for p in path.parent.iterdir() if p.name.lower() == path.name.lower()), path)
    return path


def identifier(value):
    return (re.fullmatch(r'[A-Za-z_А-яЁё][0-9A-Za-z_А-яЁё]{0,127}', value or '') is not None
            and re.fullmatch(r'(con|prn|aux|nul|com[1-9]|lpt[1-9])', value, re.I) is None)


def resolve_target(args):
    aliases = {}
    for kind, plural in refs.TYPE_PLURAL_MAP.items():
        for alias in (kind, plural, refs.TYPE_RU_MANAGER.get(kind), refs.TYPE_RU_SINGULAR.get(kind)):
            if alias:
                aliases[alias.lower()] = kind
    if args.ObjectPath:
        path = Path(args.ObjectPath).absolute()
        if path.is_dir():
            candidates = (path / (path.name + '.xml'), path.with_suffix('.xml'))
            path = next((p for p in candidates if p.is_file()), path)
        if not path.is_file() and path.stem.lower() == path.parent.name.lower():
            path = path.parent.parent / (path.stem + '.xml')
        if not path.is_file():
            raise ValueError(f'Object XML file not found: {args.ObjectPath}')
        kind = next((k for k, v in refs.TYPE_PLURAL_MAP.items() if v.lower() == path.parent.name.lower()), None)
        if not kind:
            raise ValueError(f'Cannot infer metadata type from directory: {path.parent}')
        cfg = Path(args.ConfigDir).absolute() if args.ConfigDir else path.parent.parent
    else:
        if not args.ConfigDir or not args.Object:
            raise ValueError('Provide either (-ConfigDir and -Object) or -ObjectPath.')
        cfg = Path(args.ConfigDir).absolute()
        parts = args.Object.split('.')
        if len(parts) != 2 or not all(p.strip() for p in parts):
            raise ValueError(f'Invalid object format {args.Object!r}. Expected: Type.Name.')
        kind = aliases.get(parts[0].strip().lower())
        if not kind:
            raise ValueError(f'Unknown metadata type: {parts[0]}')
        name = parts[1].strip()
        # Never allow object names to escape the selected type directory.
        if '/' in name or '\\' in name:
            raise ValueError(f'Invalid object name: {name}')
        path = case_path(cfg / refs.TYPE_PLURAL_MAP[kind] / (name + '.xml'))
    safe_path(cfg)
    safe_path(path, cfg)
    preflight_tree(cfg)
    if not (cfg / 'Configuration.xml').is_file():
        raise ValueError(f'Configuration.xml not found in: {cfg}')
    if not path.is_file():
        raise ValueError(f'Исходный объект не найден: {path}')
    return cfg, kind, path.stem, path, path.with_suffix('')


def uuid_slots(doc, predefined=False):
    for el in refs.descendant_elements(doc):
        if el.hasAttribute('uuid') and GUID.fullmatch(el.getAttribute('uuid').strip()):
            yield el, 'uuid', el.getAttribute('uuid').strip()
        if refs.local_name(el) in ('TypeId', 'ValueId', 'ObjectId') and GUID.fullmatch(text(el).strip()):
            yield el, None, text(el).strip()
        if predefined and refs.local_name(el) == 'Item' and GUID.fullmatch(el.getAttribute('id').strip()):
            yield el, 'id', el.getAttribute('id').strip()


def is_predefined(path):
    return str(path).replace('\\', '/').lower().endswith('/ext/predefined.xml')


def object_files(main, directory):
    return [main, *(sorted(p for p in directory.rglob('*') if p.is_file()) if directory.is_dir() else [])]


def uuid_snapshot(main, directory):
    result = set()
    for path in object_files(main, directory):
        if path.suffix.lower() == '.xml':
            try:
                result.update(value.lower() for _, _, value in uuid_slots(parse_xml(path), is_predefined(path)))
            except (ExpatError, ValueError):
                continue
    return result


def regenerate(doc, used, predefined=False):
    count = 0
    for el, attr, _ in list(uuid_slots(doc, predefined)):
        value = str(uuid.uuid4())
        while value in used:
            value = str(uuid.uuid4())
        used.add(value)
        if attr:
            el.setAttribute(attr, value)
        else:
            set_text(el, value)
        count += 1
    return count


def position_setting(cfg):
    value = dev_env.get_value('NEW_OBJECT_POSITION').strip()
    if value:
        return value.lower() == 'byname'
    for start in (Path.cwd(), cfg):
        for folder in [start, *list(start.parents)[:19]]:
            pj = folder / '.v8-project.json'
            if pj.is_file():
                try:
                    obj = json.loads(pj.read_text(encoding='utf-8-sig'))
                    for db in obj.get('databases', []):
                        source = (folder / db.get('configSrc', '')).absolute()
                        if db.get('configSrc') and db.get('newObjectPosition') and (source == cfg or source in cfg.parents):
                            return db['newObjectPosition'] == 'byName'
                    return obj.get('newObjectPosition') == 'byName'
                except (OSError, ValueError):
                    return False
    return False


def name_key(value):
    return tuple((1 if c.isdigit() else 2 if c.isalpha() else 0, c) for c in value.lower().replace('ё', 'е')), value


def config_children(doc):
    config = child(doc.documentElement, 'Configuration')
    return child(config, 'ChildObjects') if config else None


def register_copy(cfg, kind, name):
    path = cfg / 'Configuration.xml'
    doc = parse_xml(path)
    container = config_children(doc)
    if container is None:
        raise ValueError('Не удалось зарегистрировать объект: Configuration.xml без ChildObjects')
    nodes = refs.element_children(container)
    element = doc.createElementNS(refs.MD_NS, kind)
    element.appendChild(doc.createTextNode(name))
    same = [e for e in nodes if refs.local_name(e) == kind]
    anchor = None
    if position_setting(cfg) and kind not in ('CommonAttribute', 'Subsystem', 'CommandGroup', 'Language'):
        anchor = next((e for e in same if name_key(text(e)) > name_key(name)), None)
    if anchor is None and same:
        anchor = same[-1].nextSibling
    if anchor is None and not same and kind in ORDER:
        anchor = next((e for e in nodes if refs.local_name(e) in ORDER and ORDER.index(refs.local_name(e)) > ORDER.index(kind)), None)
    container.insertBefore(element, anchor)
    container.insertBefore(doc.createTextNode('\n\t\t\t'), element)
    save_xml(doc, path)


def camel_synonym(name):
    value = name.replace('_', ' ')
    value = re.sub(r'(?<=[a-zа-яё0-9])(?=[A-ZА-ЯЁ])', ' ', value)
    value = re.sub(r'(?<=[A-ZА-ЯЁ])(?=[A-ZА-ЯЁ][a-zа-яё])', ' ', value)
    words = value.split()
    return ' '.join(w if i == 0 or (len(w) > 1 and re.fullmatch(r'[A-ZА-ЯЁ0-9]+', w)) else w.lower() for i, w in enumerate(words))


def move_case_safe(source, destination):
    source, destination = safe_path(source), safe_path(destination)
    if source.parent != destination.parent:
        raise ValueError(f'Небезопасный путь перемещения: {source} -> {destination}')
    def move(a, b):
        if b.exists():
            raise FileExistsError(f'Целевой путь уже существует: {b}')
        retry_io(lambda: a.rename(b), 'переименование/перемещение', a, b)
    if source.name.lower() == destination.name.lower():
        temp = source.with_name(source.name + '.__rename_tmp_' + uuid.uuid4().hex[:8])
        move(source, temp)
        try:
            move(temp, destination)
        except Exception:
            move(temp, source)
            raise
    else:
        move(source, destination)


def remove_copy_path(path, expected):
    # Explicit identity check before rollback deletion; no source tree may be removed.
    if Path(path).absolute() != expected:
        raise ValueError(f'Небезопасный путь отката: {path}')
    if path.is_dir():
        retry_io(lambda: shutil.rmtree(path), 'откат каталога копии', path)
    elif path.exists():
        retry_io(path.unlink, 'откат файла копии', path)


def validate(path, no_validate):
    if no_validate:
        return 0
    print('\n--- Running meta-validate ---', flush=True)
    result = subprocess.run([sys.executable, str(TOOLS / '1c-meta-validate/scripts/meta-validate.py'), '-ObjectPath', str(path)])
    if result.returncode:
        print(f'[ERROR] meta-validate завершился с кодом {result.returncode}: объект записан, но не прошёл проверку.', file=sys.stderr)
    return result.returncode


def copy_object(args, cfg, kind, old, source, source_dir, doc):
    target = source.with_name(args.NewName + '.xml')
    target_dir = source.with_name(args.NewName)
    specs = refs.reference_pattern_specs(kind, old)
    used = uuid_snapshot(source, source_dir)
    original_uuids = used.copy()
    cfg_path = cfg / 'Configuration.xml'
    original_config = cfg_path.read_bytes()
    created_file = created_dir = config_attempted = False
    regen_count = ref_files = 0
    phase = 'создание собственного XML'
    try:
        root = refs.element_children(doc.documentElement)[0]
        props = child(root, 'Properties')
        node = child(props, 'Name')
        if node:
            set_text(node, args.NewName)
        refs.set_meta_synonym(doc, props, args.Synonym or camel_synonym(args.NewName))
        regen_count += regenerate(doc, used)
        ref_files += bool(refs.update_xml_references(doc, specs['xml_specs'], old, args.NewName, kind, update_generated_types=True))
        created_file = True  # cleanup also covers a failed partial file write
        save_xml(doc, target, source)
        if source_dir.is_dir():
            phase = 'копирование подфайлов'
            target_dir.mkdir()
            created_dir = True
            for sf in object_files(source, source_dir)[1:]:
                relative = sf.relative_to(source_dir)
                df = target_dir / relative
                df.parent.mkdir(parents=True, exist_ok=True)
                rel = relative.as_posix()
                if sf.suffix.lower() == '.xml':
                    structural = bool(re.fullmatch(r'(Forms|Templates|Tables)/[^/]+\.xml|Ext/Predefined\.xml|Forms/[^/]+/Ext/Form\.xml|Ext/CommandInterface\.xml', rel, re.I))
                    raw = sf.read_bytes()
                    has_uuid = bool(re.search(br'\buuid\s*=|TypeId>|ValueId>|ObjectId>', raw, re.I))
                    rewrite = structural or (not args.KeepSelfReferences and old.lower() in raw.decode('utf-8-sig', errors='strict').lower())
                    if structural or has_uuid or rewrite:
                        sub = parse_xml(sf)
                        count = regenerate(sub, used, is_predefined(sf))
                        regen_count += count
                        n = refs.update_xml_references(sub, specs['xml_specs'], old, args.NewName, kind, update_generated_types=bool(re.fullmatch(r'Tables/[^/]+\.xml', rel, re.I))) if rewrite else 0
                        ref_files += bool(n)
                        if structural or n or count:
                            save_xml(sub, df, sf)
                        else:
                            write_bytes(df, raw)
                    else:
                        write_bytes(df, raw)
                elif sf.suffix.lower() == '.bsl' and not args.KeepSelfReferences:
                    ref_files += bool(rewrite_bsl(sf, df, specs['bsl_specs'], args.NewName))
                else:
                    write_bytes(df, sf.read_bytes())
        phase = 'регистрация Configuration.xml'
        config_attempted = True
        register_copy(cfg, kind, args.NewName)
        phase = 'проверка UUID'
        seen = set()
        for path in object_files(target, target_dir):
            if path.suffix.lower() != '.xml':
                continue
            try:
                values = {v.lower() for _, _, v in uuid_slots(parse_xml(path), is_predefined(path))}
            except (ExpatError, ValueError):
                continue
            if values & original_uuids or values & seen:
                raise ValueError(f'Обнаружен дубликат/неперегенерированный UUID: {path}')
            seen.update(values)
    except Exception as exc:
        failures = []
        if config_attempted:
            try:
                write_bytes(cfg_path, original_config)
            except OSError as rollback:
                failures.append(str(rollback))
        for path, created in ((target_dir, created_dir), (target, created_file)):
            if created:
                try:
                    remove_copy_path(path, path.absolute())
                except OSError as rollback:
                    failures.append(str(rollback))
        state = 'ОТКАТ НЕПОЛОН: ' + '; '.join(failures) if failures else 'изменения откачены'
        raise RuntimeError(f'Копирование прервано на этапе {phase}; {state}: {exc}') from exc
    result = validate(target, args.NoValidate)
    print(f'\n=== meta-copy summary ===\n  Source: {kind}.{old}\n  Target: {kind}.{args.NewName}\n  File: {target}\n  New root UUID: {root.getAttribute("uuid")}\n  Regen UUIDs: {regen_count} (0 collisions with source)\n  Self-ref files: {ref_files}\n  Configuration: <{kind}>{args.NewName}</{kind}> (added)')
    return result


def rename_object(args, cfg, kind, old, source, source_dir, doc):
    target = source.with_name(args.NewName + '.xml')
    target_dir = source.with_name(args.NewName)
    scan = refs.find_metadata_references(str(cfg), kind, old, exclude_file=str(source), exclude_dir_prefixes=[str(source_dir) + os.sep], include_subsystems=True)
    before = uuid_snapshot(source, source_dir)
    root_uuid = refs.element_children(doc.documentElement)[0].getAttribute('uuid')
    had_dir = source_dir.is_dir()
    moved = False
    try:
        move_case_safe(source, target)
        moved = True
        if had_dir:
            move_case_safe(source_dir, target_dir)
    except Exception as exc:
        rollback = ''
        if moved:
            try:
                move_case_safe(target, source)
            except Exception as error:
                rollback = f'; ОТКАТ НЕПОЛОН: {error}'
        raise RuntimeError(f'Не удалось переименовать файлы объекта: {exc}{rollback}') from exc
    completed = ['файлы объекта переименованы']
    phase = f'обновление собственного XML ({target})'
    try:
        root = refs.element_children(doc.documentElement)[0]
        props = child(root, 'Properties')
        node = child(props, 'Name')
        if node:
            set_text(node, args.NewName)
        if args.Synonym:
            refs.set_meta_synonym(doc, props, args.Synonym)
        refs.update_xml_references(doc, scan['xml_specs'], old, args.NewName, kind, update_generated_types=True)
        save_xml(doc, target)
        completed.append('обновлён собственный XML')
        for path in object_files(target, target_dir)[1:]:
            phase = f'обновление собственного подфайла ({path})'
            if path.suffix.lower() == '.xml':
                if old.lower() not in path.read_text(encoding='utf-8-sig', errors='strict').lower():
                    continue
                try:
                    sub = parse_xml(path)
                except (ExpatError, ValueError) as exc:
                    print(f'[WARN] Не удалось разобрать XML {path}: {exc} — файл пропущен')
                    continue
                n = refs.update_xml_references(sub, scan['xml_specs'], old, args.NewName, kind, update_generated_types=bool(re.search(r'/Tables/[^/]+\.xml$', path.as_posix(), re.I)))
                if n:
                    save_xml(sub, path)
            elif path.suffix.lower() == '.bsl' and not args.SkipReferences:
                rewrite_bsl(path, path, scan['bsl_specs'], args.NewName)
        completed.append('обновлены собственные подфайлы')
        phase = 'обновление Configuration.xml'
        cfg_path = cfg / 'Configuration.xml'
        config = parse_xml(cfg_path)
        container = config_children(config)
        if container is not None:
            for e in refs.element_children(container):
                if refs.local_name(e) == kind and text(e).strip().lower() == old.lower():
                    set_text(e, args.NewName)
                    break
        if not args.SkipReferences:
            refs.update_configuration_properties(config, scan['xml_specs'], f'{kind}.{old}', f'{kind}.{args.NewName}', old, args.NewName)
        save_xml(config, cfg_path)
        completed.append('обновлён Configuration.xml')
        for filename in scan['matched_xml_files']:
            path = Path(filename)
            subsystem = path.relative_to(cfg).parts[0].lower() == 'subsystems'
            if args.SkipReferences and not subsystem:
                continue
            phase = f'обновление внешнего XML ({path})'
            try:
                ext = parse_xml(path)
            except (ExpatError, ValueError) as exc:
                print(f'[WARN] Не удалось разобрать XML {path}: {exc} — файл пропущен')
                continue
            n = refs.update_xml_references(ext, scan['xml_specs'], old, args.NewName, kind)
            if n:
                save_xml(ext, path)
        if not args.SkipReferences:
            for filename in scan['matched_bsl_files']:
                phase = f'обновление внешнего BSL ({filename})'
                rewrite_bsl(filename, filename, scan['bsl_specs'], args.NewName)
        completed.append('обновлены внешние ссылки')
        dump = cfg / 'ConfigDumpInfo.xml'
        if dump.is_file():
            phase = 'обновление ConfigDumpInfo.xml'
            try:
                info = parse_xml(dump)
            except (ExpatError, ValueError, OSError) as exc:
                print(f'[WARN] Не удалось обновить ConfigDumpInfo.xml: {exc}')
            else:
                count = 0
                pattern = re.compile(r'^' + re.escape(f'{kind}.{old}') + r'(?P<rest>(?:\..+)?)$', re.I)
                for el in refs.descendant_elements(info):
                    if refs.local_name(el) == 'Metadata':
                        value, n = pattern.subn(lambda m: f'{kind}.{args.NewName}' + m['rest'], el.getAttribute('name'))
                        if n:
                            el.setAttribute('name', value)
                            count += n
                if count:
                    save_xml(info, dump)
                completed.append(f'обновлён ConfigDumpInfo.xml ({count})')
    except Exception as exc:
        raise RuntimeError(f'Переименование прервано на этапе {phase}: {exc}\n[WARN] Выгрузка находится в ЧАСТИЧНО ОБНОВЛЁННОМ состоянии. Уже выполнено: {"; ".join(completed)}. Проверьте git status / git diff и завершите обновление ссылок или откатите изменения.') from exc
    if before != uuid_snapshot(target, target_dir) or support_guard.get_root_uuid(str(target)).lower() != root_uuid.lower():
        raise RuntimeError('Нарушена инвариантность UUID при переименовании')
    result = validate(target, args.NoValidate)
    print(f'\n=== meta-rename summary ===\n  Source: {kind}.{old}\n  Target: {kind}.{args.NewName}\n  File: {target}\n  UUID preserved: {root_uuid} ({len(before)} object/child/form/template UUIDs intact)')
    if args.SkipReferences:
        print('[WARN] -SkipReferences specified: external XML/BSL references were NOT rewritten (subsystems still updated)')
    return result


def main(mode, argv=None):
    parser = argparse.ArgumentParser(description=f'{mode} 1C metadata object (Python port)')
    for name in ('ConfigDir', 'Object', 'NewName', 'Synonym'):
        parser.add_argument('-' + name, required=name == 'NewName')
    parser.add_argument('-ObjectPath', '-Path', dest='ObjectPath')
    for name in ('DryRun', 'NoValidate', 'KeepSelfReferences' if mode == 'meta-copy' else 'SkipReferences'):
        parser.add_argument('-' + name, action='store_true')
    args = parser.parse_args(argv)
    try:
        if not identifier(args.NewName):
            raise ValueError(f'Недопустимое имя целевого объекта (-NewName): {args.NewName!r}. Ничего не изменено.')
        cfg, kind, old, source, source_dir = resolve_target(args)
        copying = mode == 'meta-copy'
        case_only = old.lower() == args.NewName.lower()
        if (copying and case_only) or old == args.NewName:
            raise ValueError('Целевое имя совпадает с исходным. Ничего не изменено.')
        target = source.with_name(args.NewName + '.xml')
        target_dir = source.with_name(args.NewName)
        for dst, src in ((target, source), (target_dir, source_dir)):
            safe_path(dst, cfg)
            existing = case_path(dst)
            if existing.exists() and not (case_only and not copying and existing == src):
                raise ValueError(f'Целевой путь уже существует: {existing}. Ничего не изменено.')
        config = parse_xml(cfg / 'Configuration.xml')
        container = config_children(config)
        if not case_only and container is not None and any(refs.local_name(e) == kind and text(e).strip().lower() == args.NewName.lower() for e in refs.element_children(container)):
            raise ValueError('Объект уже зарегистрирован в Configuration.xml. Ничего не изменено.')
        doc = parse_xml(source)
        roots = refs.element_children(doc.documentElement)
        if refs.local_name(doc.documentElement) != 'MetaDataObject' or not roots or refs.local_name(roots[0]) != kind:
            raise ValueError(f'Некорректный корневой элемент (ожидался {kind}): {source}')
        root = roots[0]
        props = child(root, 'Properties')
        if props is None:
            raise ValueError(f'Отсутствует блок Properties: {source}')
        belonging = child(props, 'ObjectBelonging')
        if belonging is not None and text(belonging).strip().lower() == 'adopted':
            raise ValueError('Нельзя копировать/переименовать заимствованный объект расширения (ObjectBelonging=Adopted). Ничего не изменено.')
        if not copying and not root.getAttribute('uuid'):
            raise ValueError('Отсутствует атрибут uuid у корневого элемента.')
        support_guard.assert_edit_allowed(str(target if copying else source), 'editable')
        if not args.NoValidate and not args.DryRun and not (TOOLS / '1c-meta-validate/scripts/meta-validate.py').is_file():
            raise ValueError('Обязательная автопроверка недоступна: meta-validate не найден. Восстановите навык либо используйте -NoValidate.')
        print(f'=== {mode}: {kind}.{old} -> {kind}.{args.NewName} ===')
        if args.DryRun:
            if not copying:
                scan = refs.find_metadata_references(str(cfg), kind, old, exclude_file=str(source), exclude_dir_prefixes=[str(source_dir) + os.sep], include_subsystems=True)
                print(f'  External XML: {len(scan["matched_xml_files"])} file(s)\n  External BSL: {len(scan["matched_bsl_files"])} file(s)')
            print(f'[DRY-RUN] No changes will be made\n  Source: {source}\n  Target: {target}\n  Subfiles: {len(object_files(source, source_dir)) - 1}\n  Registry: Configuration.xml')
            return 0
        return (copy_object if copying else rename_object)(args, cfg, kind, old, source, source_dir, doc)
    except Exception as exc:
        print(f'[ERROR] {exc}', file=sys.stderr)
        return 1
