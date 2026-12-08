#!/usr/bin/env python3
"""Python port of cfe-update-from-bin.ps1 v1.0 using sibling Python runners.
Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.

DryRun still extracts via a throwaway file IB, but never changes ExtensionPath.
Identity checks and metadata-only sync follow the PS contract. Rollback is best
 effort, not crash-atomic; failed restores retain backups. No live-platform or
PowerShell parity certification; Windows Restart Manager diagnostics unavailable.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from lxml import etree

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / '_common'))
import dev_env
import platform_args

METADATA_DIRS = set(x.casefold() for x in '''Ext Languages Subsystems StyleItems Styles CommonPictures
SessionParameters Roles CommonTemplates FilterCriteria CommonModules CommonAttributes ExchangePlans XDTOPackages
WebServices HTTPServices WSReferences IntegrationServices EventSubscriptions ScheduledJobs Bots FunctionalOptions
FunctionalOptionsParameters DefinedTypes SettingsStorages CommonForms CommonCommands CommandGroups Constants Catalogs
Documents DocumentNumerators Sequences DocumentJournals Enums Reports DataProcessors ChartsOfCharacteristicTypes
ChartsOfAccounts ChartsOfCalculationTypes InformationRegisters AccumulationRegisters AccountingRegisters
CalculationRegisters BusinessProcesses Tasks ExternalDataSources PaletteColors Interfaces'''.split())
PLAIN_PREFIXES = set('''Configuration Language Subsystem StyleItem Style CommonPicture SessionParameter Role
CommonTemplate FilterCriterion CommonModule CommonAttribute ExchangePlan XDTOPackage WebService HTTPService
WSReference IntegrationService EventSubscription ScheduledJob Bot FunctionalOption FunctionalOptionsParameter
DefinedType SettingsStorage CommonForm CommonCommand CommandGroup Constant Catalog Document DocumentNumerator
Sequence DocumentJournal Enum Report DataProcessor ChartOfCharacteristicTypes ChartOfAccounts ChartOfCalculationTypes
InformationRegister AccumulationRegister AccountingRegister CalculationRegister BusinessProcess Task ExternalDataSource
PaletteColor Interface'''.split())
PLAIN_SUFFIXES = set('xml bsl txt bin mxl html png jpg jpeg gif ico bmp svg xsd'.split())


def clean(value, name):
    return platform_args.clean_infobase_path(value or '', name)


def absolute(value, base):
    return Path(os.path.abspath(os.path.join(str(base), value)))


def no_links(path):
    for cursor in (path,) + tuple(path.parents):
        if cursor.is_symlink() or (hasattr(cursor, 'is_junction') and cursor.is_junction()):
            raise ValueError('target path crosses a symlink or junction: ' + str(cursor))


def descriptor(directory):
    d = dict(Exists=False, ValidXml=False, IsExtension=False, Name='', Uuid='', Purpose='',
             Prefix='', Version='', FormatVersion='')
    file = directory / 'Configuration.xml'
    if not file.is_file():
        return d
    d['Exists'] = True
    try:
        root = etree.parse(str(file), etree.XMLParser(resolve_entities=False, no_network=True)).getroot()
    except (OSError, etree.XMLSyntaxError):
        return d
    d['ValidXml'] = True
    ns = {'md': 'http://v8.1c.ru/8.3/MDClasses'}
    node = root.find('md:Configuration', ns) if root.tag == '{%s}MetaDataObject' % ns['md'] else None
    if node is None:
        return d
    prop = node.find('md:Properties', ns)
    def text(key):
        return (prop.findtext('md:' + key, '', ns) or '').strip() if prop is not None else ''
    d.update(IsExtension=(text('ObjectBelonging') == 'Adopted' and prop is not None and
                          prop.find('md:ConfigurationExtensionPurpose', ns) is not None),
             Name=text('Name'), Uuid=node.get('uuid', ''), Purpose=text('ConfigurationExtensionPurpose'),
             Prefix=text('NamePrefix'), Version=text('Version'), FormatVersion=root.get('version', ''))
    return d


def retry(operation, *args):
    """Retry Windows sharing/lock violations only; report final OS error unchanged."""
    for delay in (0.1, 0.2, 0.4, 0.8, 1.0, None):
        try:
            return operation(*args)
        except OSError as exc:
            if getattr(exc, 'winerror', None) not in (32, 33) or delay is None:
                raise
            time.sleep(delay)


def file_map(root):
    files = {}
    if root.is_dir():
        for directory, dirs, names in os.walk(str(root), followlinks=False):
            for name in dirs + names:
                no_links(Path(directory) / name)
            for name in names:
                path = Path(directory) / name
                import stat
                info = path.stat()
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError('source tree contains a non-private regular file: ' + str(path))
                files[path.relative_to(root).as_posix()] = path
    return dict(sorted(files.items()))


def digest(path):
    def read():
        with path.open('rb') as handle:
            h = hashlib.sha256()
            for chunk in iter(lambda: handle.read(1024 * 1024), b''):
                h.update(chunk)
            return h.digest()
    return retry(read)


def managed(rel, fmt, staged_dirs):
    parts = rel.split('/')
    first = parts[0]
    if first.startswith('.'):
        return False
    if len(parts) == 1:
        if first.casefold() in ('configuration.xml', 'configdumpinfo.xml'):
            return True
        segments = first.split('.')
        return (fmt == 'Plain' and len(segments) >= 3 and segments[0] in PLAIN_PREFIXES
                and segments[-1].lower() in PLAIN_SUFFIXES)
    return first.casefold() in staged_dirs or (fmt != 'Plain' and first.casefold() in METADATA_DIRS)


def prune(root, fmt, staged_dirs):
    if not root.is_dir():
        return
    for top in root.iterdir():
        if not top.is_dir() or top.name.startswith('.') or not managed(top.name + '/file', fmt, staged_dirs):
            continue
        for path in sorted([p for p in top.rglob('*') if p.is_dir()], key=lambda p: len(p.parts), reverse=True) + [top]:
            if not any(path.iterdir()):
                path.rmdir()


def run_child(script, arguments, cwd):
    if not script.is_file():
        raise ValueError('required sibling script not found: ' + str(script))
    return subprocess.run([sys.executable, str(script)] + arguments, cwd=str(cwd),
                          input='', capture_output=True, encoding='utf-8', errors='replace')


def parser():
    p = argparse.ArgumentParser(description='Update/import CFE sources from a binary via an isolated IB', allow_abbrev=False)
    p.add_argument('-InputFile', '-CfeFile', required=True)
    p.add_argument('-ExtensionPath', '-OutputDir', required=True)
    for key in ('V8Path', 'ConfigPath'):
        p.add_argument('-' + key, default='')
    p.add_argument('-Extension', default=None)
    p.add_argument('-Format', choices=('Hierarchical', 'Plain'), default='Hierarchical')
    for key in ('DryRun', 'Force', 'NoValidate', 'Json'):
        p.add_argument('-' + key, action='store_true')
    for key in ('AdditionalV8Arguments', 'AdditionalIbcmdArguments'):
        p.add_argument('-' + key, action='append', default=[])
    return p


def execute(a):
    cwd = Path.cwd()
    if not clean(a.InputFile, '-InputFile') or not clean(a.ExtensionPath, '-ExtensionPath'):
        raise ValueError('-InputFile and -ExtensionPath must not be empty')
    source = absolute(clean(a.InputFile, '-InputFile'), cwd)
    target = absolute(clean(a.ExtensionPath, '-ExtensionPath'), cwd)
    platform = str(absolute(clean(a.V8Path, '-V8Path'), cwd)) if a.V8Path else ''
    config = str(absolute(clean(a.ConfigPath, '-ConfigPath'), cwd)) if a.ConfigPath else ''
    if a.Extension is not None:
        a.Extension = a.Extension.strip()
        if not a.Extension or '"' in a.Extension:
            raise ValueError('-Extension must not be empty or contain a quote character')
    if not source.is_file():
        raise ValueError('binary .cfe file not found: ' + str(source))
    if source.stat().st_size == 0:
        raise ValueError('binary .cfe file is empty (0 bytes): ' + str(source))
    if not a.Json and source.suffix.lower() != '.cfe':
        print('[WARN] Input file does not have .cfe extension: ' + str(source))
    if target == Path(target.anchor):
        raise ValueError('-ExtensionPath cannot be a drive root')
    if target.is_file():
        raise ValueError('-ExtensionPath points to a file, expected a directory')
    if target == source or target in source.parents:
        raise ValueError('-InputFile must be outside -ExtensionPath (sync can delete stale metadata files)')
    no_links(target)
    # Reject nested links before platform execution, including a linked descriptor.
    file_map(target)
    existing = descriptor(target)
    if existing['Exists']:
        if not existing['ValidXml']:
            raise ValueError('existing Configuration.xml is not valid XML; fix or remove it before updating')
        if not existing['IsExtension']:
            raise ValueError('target contains a main configuration; refusing to overwrite main configuration sources with a .cfe binary')
    scripts = Path(__file__).resolve().parents[2] / '1c-db-ops' / 'scripts'
    for name in ('db-create.py', 'db-load-cf.py', 'db-dump-xml.py'):
        if not (scripts / name).is_file():
            raise ValueError('required sibling script not found: ' + str(scripts / name))
    slot = a.Extension or existing['Name'] or 'TempCfeImport'
    if not config:
        env_file = dev_env.find_dev_env_file(str(cwd))
        if env_file:
            candidate = absolute(dev_env.get_value('EXPORT_PATH', str(cwd)), Path(env_file).parent)
            cd = descriptor(candidate)
            if candidate != target and cd['Exists'] and cd['ValidXml'] and not cd['IsExtension']:
                config = str(candidate)
    common = ['-V8Path=' + platform] if platform else []
    for key in ('AdditionalV8Arguments', 'AdditionalIbcmdArguments'):
        common.extend('-' + key + '=' + value for value in getattr(a, key))
    temp = Path(tempfile.mkdtemp(prefix='cfe_from_bin_'))
    ib, stage, backup = temp / 'ib', temp / 'xml', temp / 'backup'
    stage.mkdir()
    retain_backup = False
    # Mask project credentials echoed by child logs (the temporary IB has no credentials).
    secrets = [dev_env.get_value(k, str(cwd)) for k in ('IB_PASSWORD', 'REPOSITORY_PASSWORD')]
    def emit(text):
        if text:
            print(platform_args.protect_secrets(text.rstrip(), secrets))
    try:
        if not a.Json:
            print('Extracting .cfe binary via isolated temporary infobase...')
        steps = [('db-create.py', ['-InfoBasePath', str(ib)], 'create temporary infobase'),
                 ('db-load-cf.py', ['-InfoBasePath', str(ib), '-InputFile', str(source), '-Extension', slot, '-NoApplyCheck'],
                  'load .cfe binary into temporary infobase'),
                 ('db-dump-xml.py', ['-InfoBasePath', str(ib), '-ConfigDir', str(stage), '-Mode', 'Full',
                                     '-Extension', slot, '-Format', a.Format], 'dump extension XML from temporary infobase')]
        for name, arguments, action in steps:
            result = run_child(scripts / name, arguments + common, cwd)
            if result.returncode:
                print('Error: failed to %s (%s exit %s)' % (action, name[:-3], result.returncode), file=sys.stderr)
                emit(result.stdout)
                emit(result.stderr)
                return 1
        staged = descriptor(stage)
        if not staged['Exists'] or not staged['ValidXml']:
            raise ValueError('staged dump from .cfe did not produce a valid Configuration.xml')
        if not staged['IsExtension']:
            raise ValueError('binary unpacked as a main configuration (not a CFE extension); refusing to apply')
        warnings = []
        comparisons = [(a.Extension, staged['Name'], 'Binary .cfe name does not match requested -Extension')]
        if existing['Exists']:
            comparisons += [(existing['Name'], staged['Name'], 'Target directory holds a different extension name'),
                            (existing['Uuid'], staged['Uuid'], 'Extension root UUID changed')]
        for old, new, message in comparisons:
            if old and new and old.casefold() != new.casefold():
                if not a.Force:
                    raise ValueError(message + '. Investigate or pass -Force to override.')
                warnings.append(message + ': ' + old + ' -> ' + new)
        staged_files, target_files = file_map(stage), file_map(target)
        staged_dirs = {rel.split('/')[0].casefold() for rel in staged_files if '/' in rel}
        added, modified, unchanged, removed, preserved = [], [], [], [], []
        for rel, path in staged_files.items():
            if rel not in target_files:
                added.append(rel)
            elif digest(path) != digest(target_files[rel]):
                modified.append(rel)
            else:
                unchanged.append(rel)
        for rel in target_files:
            if rel not in staged_files:
                (removed if managed(rel, a.Format, staged_dirs) else preserved).append(rel)
        report = dict(status='dry-run' if a.DryRun else 'ok', mode='update' if existing['Exists'] else 'import',
                      inputFile=str(source), extensionPath=str(target), extensionName=staged['Name'],
                      extensionUuid=staged['Uuid'], purpose=staged['Purpose'], namePrefix=staged['Prefix'],
                      version=staged['Version'], formatVersion=staged['FormatVersion'],
                      previousName=existing['Name'] if existing['Exists'] else None,
                      previousUuid=existing['Uuid'] if existing['Exists'] else None,
                      warnings=warnings, added=added, modified=modified, removed=removed,
                      unchangedCount=len(unchanged), preservedCount=len(preserved),
                      validationStatus='skipped (dry-run)' if a.DryRun else 'skipped')
        validation_output = ''
        if not a.DryRun:
            no_links(target)
            target.mkdir(parents=True, exist_ok=True)
            backup.mkdir()
            backed_up, created = [], []
            try:
                for rel in modified + removed:
                    dst = backup / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    retry(shutil.copy2, str(target / rel), str(dst))
                    backed_up.append(rel)
                for rel in added + modified:
                    dst = target / rel
                    no_links(dst)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    # Register before copy: a failed copy can leave a partial new file.
                    if rel in added:
                        created.append(rel)
                    retry(shutil.copy2, str(staged_files[rel]), str(dst))
                for rel in removed:
                    no_links(target / rel)
                    retry((target / rel).unlink)
                prune(target, a.Format, staged_dirs)
            except (OSError, ValueError) as exc:
                restore_errors = []
                for rel in created:
                    try:
                        if (target / rel).exists():
                            (target / rel).unlink()
                    except OSError as restore:
                        restore_errors.append(str(restore))
                for rel in backed_up:
                    try:
                        (target / rel).parent.mkdir(parents=True, exist_ok=True)
                        retry(shutil.copy2, str(backup / rel), str(target / rel))
                    except OSError as restore:
                        restore_errors.append(str(restore))
                if restore_errors:
                    retain_backup = True
                    raise OSError('sync failed; rollback incomplete; recovery backup retained at %s: %s' % (backup, exc)) from exc
                prune(target, a.Format, staged_dirs)
                raise OSError('failed while syncing extension sources (rolled back): ' + str(exc)) from exc
            validator = Path(__file__).with_name('cfe-validate.py')
            if not a.NoValidate and a.Format == 'Hierarchical' and validator.is_file():
                args = ['-ExtensionPath', str(target)] + (['-ConfigPath', config] if config else [])
                result = run_child(validator, args, cwd)
                validation_output = ((result.stdout or '') + '\n' + (result.stderr or '')).strip()
                report['validationStatus'] = 'passed' if result.returncode == 0 else 'warnings/errors (exit %s)' % result.returncode
        if a.Json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            for warning in warnings:
                print('[WARN] ' + warning)
            print(('[DRY-RUN] CFE %s plan' if a.DryRun else '[OK] Extension sources synchronized (%s)') % report['mode']
                  + " for '" + staged['Name'] + "' -> " + str(target))
            print('  Summary: +%s added, ~%s modified, -%s removed, =%s unchanged (%s non-1C files preserved)' %
                  (len(added), len(modified), len(removed), len(unchanged), len(preserved)))
            if a.DryRun:
                for mark, paths in (('+', added), ('~', modified), ('-', removed)):
                    for rel in paths[:30]:
                        print('    ' + mark + ' ' + rel)
            else:
                print('  Validation (cfe-validate): ' + report['validationStatus'])
                if report['validationStatus'].startswith('warnings/errors'):
                    emit(validation_output)
        return 0
    finally:
        if not retain_backup:
            shutil.rmtree(str(temp), ignore_errors=True)


def main(argv=None):
    a = parser().parse_args(argv)
    try:
        return execute(a)
    except (OSError, ValueError, etree.XMLSyntaxError) as exc:
        print('Error: ' + str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
