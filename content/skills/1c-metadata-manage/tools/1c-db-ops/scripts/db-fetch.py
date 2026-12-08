#!/usr/bin/env python3
"""Python port of db-fetch.ps1 v1.0; delegates platform CLI to db-dump-xml.py.
Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.

No PowerShell/runtime parity or live-platform certification is implied. Python uses
argv lists, not Windows CRT strings; Windows Restart Manager lock diagnostics are
not available. Full/partial snapshots publish by directory rename; Changes is in-place.
"""
import argparse
import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid
from lxml import etree

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / '_common'))
import dev_env
import platform_args


def clean(value, name):
    # The shared helper prints the rejected input; a compound connection may
    # contain credentials. Keep its validation but never echo that input.
    import contextlib
    import io
    diagnostic = io.StringIO()
    try:
        with contextlib.redirect_stderr(diagnostic):
            return platform_args.clean_infobase_path(value or '', name)
    except SystemExit as exc:
        message = diagnostic.getvalue().strip()
        if message.startswith('Error: '):
            message = message[7:]
        raise ValueError(message.replace(value, '***') if value else message) from exc


def absolute(value, base):
    return Path(os.path.abspath(os.path.join(str(base), value)))


def no_links(path, stop=None):
    """Check lexical ancestors before resolving paths (including dangling symlinks)."""
    for cursor in (path,) + tuple(path.parents):
        if cursor.is_symlink() or (hasattr(cursor, 'is_junction') and cursor.is_junction()):
            raise ValueError('snapshot path crosses a symlink or junction: ' + str(cursor))
        if stop is not None and cursor == stop:
            break


def safe_output_file(path):
    """Existing sidecars must be private regular files, never alias another tree."""
    no_links(path)
    if path.exists():
        import stat
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('snapshot output is not a private regular file: ' + str(path))


def overlap(a, b):
    a, b = str(a).casefold(), str(b).casefold()
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep) or b.startswith(a.rstrip(os.sep) + os.sep)


def segment(value, name):
    value = value.strip()
    if not value or '..' in value or value == '.' or value.endswith('.') or any(c in value for c in '\\/:*?"<>|'):
        raise ValueError(name + ' contains invalid path characters or is empty')
    return value


def project_root(start):
    git = None
    for directory in (start,) + tuple(start.parents)[:19]:
        if any((directory / m).is_file() for m in ('.dev.env', '.v8-project.json')):
            return directory
        if git is None and (directory / '.git').exists():
            git = directory
    return git or start


def descriptor(directory):
    result = dict(Exists=False, IsExtension=False, Name='', Uuid='', FormatVersion='')
    file = directory / 'Configuration.xml'
    if not file.is_file():
        return result
    tree = etree.parse(str(file), etree.XMLParser(resolve_entities=False, no_network=True))
    root = tree.getroot()
    ns = {'md': 'http://v8.1c.ru/8.3/MDClasses'}
    node = root.find('md:Configuration', ns) if root.tag == '{%s}MetaDataObject' % ns['md'] else None
    result['Exists'] = True
    if node is not None:
        prop = node.find('md:Properties', ns)
        def text(name):
            return (prop.findtext('md:' + name, '', ns) or '').strip() if prop is not None else ''
        result.update(IsExtension=(text('ObjectBelonging') == 'Adopted' or
                                  (prop is not None and prop.find('md:ConfigurationExtensionPurpose', ns) is not None)),
                      Name=text('Name'), Uuid=node.get('uuid', ''), FormatVersion=root.get('version', ''))
    return result


def run_child(script, arguments, cwd):
    if not script.is_file():
        raise ValueError('sibling script not found: ' + str(script))
    return subprocess.run([sys.executable, str(script)] + arguments, cwd=str(cwd),
                          input='', capture_output=True, encoding='utf-8', errors='replace')


def parser():
    p = argparse.ArgumentParser(description='Dump an isolated infobase snapshot', allow_abbrev=False)
    for key in ('V8Path', 'InfoBasePath', 'InfoBaseServer', 'InfoBaseRef', 'ProjectRoot', 'BuildDir',
                'SnapshotName', 'Objects', 'ObjectsFile', 'RepositoryPath', 'RepositoryUser', 'RepositoryPassword'):
        p.add_argument('-' + key, default='')
    for key in ('UserName', 'Password', 'Extension'):
        p.add_argument('-' + key, default=None)
    for key in ('AllExtensions', 'Incremental', 'Json'):
        p.add_argument('-' + key, action='store_true')
    p.add_argument('-Format', choices=('Hierarchical', 'Plain'), default='Hierarchical')
    for key in ('AdditionalV8Arguments', 'AdditionalIbcmdArguments'):
        p.add_argument('-' + key, action='append', default=[])
    return p


def execute(a):
    cwd = Path.cwd()
    if a.Extension is not None and not a.Extension.strip():
        raise ValueError('-Extension must not be empty')
    if a.Extension and a.AllExtensions:
        raise ValueError('-Extension and -AllExtensions cannot be used together')
    root = absolute(clean(a.ProjectRoot, '-ProjectRoot'), cwd) if a.ProjectRoot else project_root(cwd)
    if not root.is_dir():
        raise ValueError('-ProjectRoot directory not found: ' + str(root))
    env = {k: dev_env.get_value(k, str(root)) for k in ('INFOBASE_KIND', 'INFOBASE_PATH', 'IB_USER',
           'IB_PASSWORD', 'EXPORT_PATH', 'EXTENSIONS_PATH')}
    a.V8Path = str(absolute(clean(a.V8Path, '-V8Path'), cwd)) if a.V8Path else ''
    a.InfoBasePath = clean(a.InfoBasePath, '-InfoBasePath')
    for key in ('InfoBaseServer', 'InfoBaseRef'):
        value = getattr(a, key).strip().strip('"\'').strip()
        if '"' in value:
            raise ValueError('-InfoBaseServer / -InfoBaseRef contains a quote character')
        setattr(a, key, value)
    used_env = False
    if not (a.InfoBasePath or a.InfoBaseServer or a.InfoBaseRef):
        connection = clean(env['INFOBASE_PATH'], 'INFOBASE_PATH')
        if connection:
            kind = (env['INFOBASE_KIND'] or 'file').strip().lower()
            if kind == 'server':
                import re
                parts = re.split(r'[/\\]', connection, maxsplit=1)
                if len(parts) != 2 or not all(p.strip() for p in parts):
                    raise ValueError(".dev.env INFOBASE_KIND=server requires INFOBASE_PATH in 'server/ref' format")
                a.InfoBaseServer, a.InfoBaseRef = (p.strip() for p in parts)
            elif kind == 'file':
                a.InfoBasePath = connection
            else:
                raise ValueError('unsupported INFOBASE_KIND in .dev.env: ' + kind)
            used_env = True
            if a.UserName is None:
                a.UserName = env['IB_USER']
            if a.Password is None:
                a.Password = env['IB_PASSWORD']
    if not a.InfoBasePath and not (a.InfoBaseServer and a.InfoBaseRef):
        raise ValueError('specify -InfoBasePath or -InfoBaseServer + -InfoBaseRef (or configure INFOBASE_PATH in .dev.env)')
    if a.InfoBasePath:
        a.InfoBasePath = str(absolute(a.InfoBasePath, root))
    if a.ObjectsFile:
        a.ObjectsFile = str(absolute(clean(a.ObjectsFile, '-ObjectsFile'), cwd))
    build = absolute(clean(a.BuildDir, '-BuildDir'), root) if a.BuildDir else root / '.build'
    if build == Path(build.anchor) or overlap(build, root) and build == root:
        raise ValueError('-BuildDir cannot be a drive root or the project root itself: ' + str(build))
    slot = build / 'snapshots'
    name = segment(a.SnapshotName, '-SnapshotName') if a.SnapshotName else ''
    if name:
        slot /= name
    kind = 'extension' if a.Extension else 'all-extensions' if a.AllExtensions else 'main'
    ext = segment(a.Extension, '-Extension') if a.Extension else ''
    target = slot / 'cfe' / ext if ext else slot / ('cfe-all' if a.AllExtensions else 'cf')
    protected = [('.git', root / '.git')]
    for key in ('EXPORT_PATH', 'EXTENSIONS_PATH'):
        if env[key]:
            path = absolute(clean(env[key], key), root)
            if path != root:
                protected.append((key, path))
    registry = root / '.v8-project.json'
    if registry.is_file():
        try:
            data = json.loads(registry.read_text(encoding='utf-8-sig'))
            for db in data.get('databases') or []:
                if db and db.get('configSrc'):
                    path = absolute(str(db['configSrc']), root)
                    if path != root:
                        protected.append(('.v8-project.json configSrc', path))
        except (ValueError, TypeError, AttributeError):
            pass
    if a.InfoBasePath:
        protected.append(('InfoBasePath', Path(a.InfoBasePath)))
    for label, path in protected:
        if overlap(build, path) or overlap(target, path):
            raise ValueError('isolated snapshot directory overlaps ' + label + '; refusing to touch working sources or infobase')
    for marker in ('.git', '.dev.env', 'AGENTS.md'):
        if (build / marker).exists() or (target / marker).exists():
            raise ValueError("snapshot directory contains project marker '" + marker + "'")
    no_links(build, root)
    no_links(target, root)
    ignore = build / '.gitignore'
    for leaf in (ignore, build / 'snapshot-meta.json', Path(str(target) + '.meta.json')):
        safe_output_file(leaf)
    build.mkdir(parents=True, exist_ok=True)
    if not ignore.is_file():
        ignore.write_text('# Isolated 1C infobase snapshots and build staging artifacts - never commit to Git\n*\n', encoding='utf-8')
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = bool(a.Objects or a.ObjectsFile)
    incremental = a.Incremental and not partial and not a.AllExtensions and (target / 'ConfigDumpInfo.xml').is_file()
    mode = 'Partial' if partial else 'Changes' if incremental else 'Full'
    scope = 'partial' if partial else 'incremental' if incremental else 'full'
    staging = None if incremental else Path(tempfile.mkdtemp(prefix='.staging-', dir=str(build)))
    backup = None
    dump_target = staging or target
    secrets = [a.Password, a.UserName, a.RepositoryPassword, a.RepositoryUser, env['IB_PASSWORD'],
               dev_env.get_value('REPOSITORY_PASSWORD', str(root))]
    def emit(text):
        if text:
            print(platform_args.protect_secrets(text.rstrip(), secrets))
    try:
        arguments = ['-ConfigDir', str(dump_target), '-Mode', mode, '-Format', a.Format]
        for key in ('V8Path', 'InfoBasePath', 'InfoBaseServer', 'InfoBaseRef', 'UserName', 'Password',
                    'Extension', 'Objects', 'ObjectsFile', 'RepositoryPath', 'RepositoryUser', 'RepositoryPassword'):
            value = getattr(a, key)
            if value:
                arguments.append('-' + key + '=' + value)
        if a.AllExtensions:
            arguments.append('-AllExtensions')
        for key in ('AdditionalV8Arguments', 'AdditionalIbcmdArguments'):
            arguments.extend('-' + key + '=' + value for value in getattr(a, key))
        if not a.Json:
            print('Fetching isolated %s snapshot (%s) -> %s' % (kind, scope, target))
        result = run_child(Path(__file__).with_name('db-dump-xml.py'), arguments, root)
        if not a.Json or result.returncode:
            emit(result.stdout)
            emit(result.stderr)
        if result.returncode:
            print('Error: isolated snapshot dump failed (db-dump-xml exit %s)' % result.returncode, file=sys.stderr)
            return result.returncode
        desc = descriptor(dump_target) if not a.AllExtensions else dict(Exists=False, Name='', Uuid='', FormatVersion='')
        if not partial and desc['Exists']:
            if kind == 'main' and desc['IsExtension']:
                raise ValueError('expected main configuration snapshot, but dump descriptor is an extension')
            if kind == 'extension' and not desc['IsExtension']:
                raise ValueError('expected extension snapshot, but dump descriptor is a main configuration')
        warnings = []
        if staging:
            # Recheck the lexical paths before destructive publication.
            no_links(target, root)
            if target.exists():
                backup = build / ('.old-' + uuid.uuid4().hex[:8])
                target.rename(backup)
            try:
                staging.rename(target)
                staging = None
            except OSError:
                if backup and backup.exists() and not target.exists():
                    backup.rename(target)
                    backup = None
                raise
            if backup:
                try:
                    shutil.rmtree(str(backup))
                except OSError as exc:
                    warnings.append('Could not remove previous snapshot %s: %s' % (backup, exc))
                backup = None
        meta = dict(snapshotDir=str(target), buildDir=str(build), projectRoot=str(root), target=kind,
                    extension=a.Extension or None, allExtensions=a.AllExtensions, snapshotName=name or None,
                    scope=scope, format=a.Format, createdAt=datetime.datetime.now().astimezone().isoformat(),
                    fileCount=sum(1 for p in target.rglob('*') if p.is_file()),
                    hasConfigurationXml=(target / 'Configuration.xml').is_file(),
                    hasConfigDumpInfoXml=(target / 'ConfigDumpInfo.xml').is_file(),
                    descriptorName=desc['Name'] or None, descriptorUuid=desc['Uuid'] or None,
                    formatVersion=desc['FormatVersion'] or None,
                    infobaseKind='server' if a.InfoBaseServer and a.InfoBaseRef else 'file',
                    infobaseTarget=a.InfoBaseServer + '/' + a.InfoBaseRef if a.InfoBaseServer and a.InfoBaseRef else a.InfoBasePath,
                    connectionSource='.dev.env' if used_env else 'args', warnings=warnings)
        text = json.dumps(meta, ensure_ascii=False, indent=2)
        for leaf in (build / 'snapshot-meta.json', Path(str(target) + '.meta.json')):
            safe_output_file(leaf)
        (build / 'snapshot-meta.json').write_text(text + '\n', encoding='utf-8')
        Path(str(target) + '.meta.json').write_text(text + '\n', encoding='utf-8')
        if a.Json:
            print(text)
        else:
            for warning in warnings:
                print('[WARN] ' + warning)
            print('[OK] Isolated snapshot ready: %s (%s files)' % (target, meta['fileCount']))
            print('     Metadata: ' + str(target) + '.meta.json')
            print('     Working copy untouched; .build/ is ignored via ' + str(ignore))
        return 0
    finally:
        if staging is not None and staging.exists():
            shutil.rmtree(str(staging), ignore_errors=True)
        # Never destroy the only old snapshot when restoring publication failed.


def main(argv=None):
    a = parser().parse_args(argv)
    try:
        return execute(a)
    except (OSError, ValueError, etree.XMLSyntaxError) as exc:
        env_start = str(absolute(a.ProjectRoot, Path.cwd())) if a.ProjectRoot else str(Path.cwd())
        message = platform_args.protect_secrets(str(exc), [a.Password, a.RepositoryPassword,
                    dev_env.get_value('IB_PASSWORD', env_start), dev_env.get_value('REPOSITORY_PASSWORD', env_start)])
        print('Error: ' + message, file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
