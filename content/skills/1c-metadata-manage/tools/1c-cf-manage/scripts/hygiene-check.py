#!/usr/bin/env python3
# hygiene-check — Read-only dump hygiene and nested-orphan check for 1C Designer XML / BSL sources
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Python peer of hygiene-check.ps1 (upstream 4a8f523): same checks, same finding kinds,
#        severity, text/JSON payload and exit codes (0 clean, 1 findings, 2 usage).
# Local hardening: -OutFile containment is decided on CANONICAL paths (os.path.realpath +
#        commonpath) instead of the PS textual prefix test, so a directory symlink in the
#        parent or an existing file symlink cannot route the only write into a checked
#        source; OutFile equal to the checked root is refused, and with -Paths (no
#        -ConfigPath) every checked file and every passed directory is protected too. Case
#        follows the host (normcase on Windows only, never on POSIX). The .ps1 keeps its
#        own prefix check; this is a Python-side guard, not a change of the canon.
"""Read-only dump hygiene and nested-orphan check for 1C Designer XML / BSL sources.

Complements dump-validate (which covers root Configuration.xml composition):
  1. Nested orphans inside metadata objects: unregistered Forms/ and Templates/
     files or folders, missing files for registered <Form>/<Template>, orphan
     object directories without a sibling <Name>.xml, and stray temp/backup/
     quarantine files inside the dump.
  2. BSL hygiene (whole dump via -ConfigPath or targeted files via -Paths):
     invalid UTF-8, missing UTF-8 BOM, mixed CRLF/LF endings, unresolved
     git/resync conflict markers, unclosed #Область/#Если/#Вставка/#Удаление
     directives, uncommented Сообщить() calls, and bare TODO/FIXME without a
     task reference.
Read-only: never modifies, repairs or deletes any file. -OutFile is the only file
this tool writes, and it must be outside the checked dump: with -Paths only, it must
not overwrite a checked file or anything under a passed directory. The containment
test runs on canonical paths (realpath), so symlinked parents and existing symlinks
cannot bypass it.
"""
import argparse
import fnmatch
import json
import os
import re
import sys
from lxml import etree

METADATA_NAMESPACE = 'http://v8.1c.ru/8.3/MDClasses'

OBJECT_FOLDERS = [
    'Catalogs', 'Documents', 'Enums', 'ExchangePlans', 'ChartsOfCharacteristicTypes',
    'ChartsOfAccounts', 'ChartsOfCalculationTypes', 'BusinessProcesses', 'Tasks',
    'InformationRegisters', 'AccumulationRegisters', 'AccountingRegisters', 'CalculationRegisters',
    'Reports', 'DataProcessors', 'DocumentJournals', 'FilterCriteria', 'SettingsStorages',
    'ExternalDataSources',
]

STRAY_PATTERNS = ['*.bak', '*.orig', '*.tmp', '*.rej', '*~']

RE_CONFLICT = re.compile(r'^(?:<{7}\s|={7}\s*$|>{7}\s)')
RE_RESYNC_CONFLICT = re.compile(r'//\s*\[РЕСИНК-КОНФЛИКТ\]', re.IGNORECASE)
RE_SOOBSCHIT = re.compile(r'(?<![\w.])(?:Сообщить|Message)\s*\(', re.IGNORECASE)
RE_BARE_TODO = re.compile(r'//\s*(?:TODO|FIXME)\b(.*)$', re.IGNORECASE)
RE_TASK_REF = re.compile(
    r'(?:#\d+|No\.\s*\S+|№\s*\S+|[A-Z]{2,10}-\d+|\bТЗ[- ]?\d+|\b[0-9a-f]{7,}\b)', re.IGNORECASE)

RE_REGION_START = re.compile(r'^#\s*(?:Область|Region)\b', re.IGNORECASE)
RE_REGION_END = re.compile(r'^#\s*(?:КонецОбласти|EndRegion)\b', re.IGNORECASE)
RE_IF_START = re.compile(r'^#\s*(?:Если|If)\b', re.IGNORECASE)
RE_IF_END = re.compile(r'^#\s*(?:КонецЕсли|EndIf)\b', re.IGNORECASE)
RE_INS_START = re.compile(r'^#\s*(?:Вставка|Insert)\b', re.IGNORECASE)
RE_INS_END = re.compile(r'^#\s*(?:КонецВставки|EndInsert)\b', re.IGNORECASE)
RE_DEL_START = re.compile(r'^#\s*(?:Удаление|Delete)\b', re.IGNORECASE)
RE_DEL_END = re.compile(r'^#\s*(?:КонецУдаления|EndDelete)\b', re.IGNORECASE)


def canonical_path(path):
    """Absolute path with every existing symlink resolved (a missing leaf stays appended)."""
    return os.path.realpath(os.path.abspath(path))


def comparable_path(path):
    """Canonical path in the host's case semantics: normcase on Windows only.

    Lower-casing unconditionally (the previous guard) would treat two distinct files on a
    case-sensitive POSIX filesystem as the same path.
    """
    path = canonical_path(path)
    return os.path.normcase(path) if os.name == 'nt' else path


def is_within(path, root):
    """True when the canonical *path* is *root* itself or lies below it."""
    path_c, root_c = comparable_path(path), comparable_path(root)
    if path_c == root_c:
        return True
    try:
        return os.path.commonpath([path_c, root_c]) == root_c
    except ValueError:  # different drives on Windows: not comparable, not inside
        return False


class HygieneCheck:
    def __init__(self):
        self.findings = []
        self.files_checked = 0
        self.root_path = ''
        # Canonical paths the only write must never touch: the checked root, directories
        # passed in -Paths, every inspected file and their (device, inode) identities.
        self.protected_roots = []
        self.protected_files = set()
        self.protected_ids = set()
        # (device, inode) -> refusal reason for files under a protected tree.
        self.tree_ids = {}

    def protect_root(self, path):
        canonical = comparable_path(path)
        if canonical not in self.protected_roots:
            self.protected_roots.append(canonical)

    def protect_tree_ids(self, root, reason):
        """Identity (device, inode) of every file under a protected tree.

        A containment test on paths alone misses a hard link outside the dump that points
        at a source file: writing "outside" would rewrite the dump. The scan already walks
        the tree, so the identities are collected once here.
        """
        for full in walk_files(root):
            try:
                status = os.stat(full)
            except OSError:
                continue
            self.tree_ids.setdefault((status.st_dev, status.st_ino), reason)

    def protect_file(self, path):
        canonical = comparable_path(path)
        self.protected_files.add(canonical)
        try:
            status = os.stat(canonical)
        except OSError:
            return
        self.protected_ids.add((status.st_dev, status.st_ino))

    def outfile_refusal(self, out_path):
        """Return the refusal reason for -OutFile, or None when the write is safe."""
        out_canonical = comparable_path(out_path)
        if self.root_path and is_within(out_canonical, self.root_path):
            return 'root'
        for root in self.protected_roots:
            if is_within(out_canonical, root):
                return 'paths'
        if out_canonical in self.protected_files:
            return 'paths'
        try:
            status = os.stat(out_canonical)
        except OSError:
            return None
        identity = (status.st_dev, status.st_ino)
        if identity in self.tree_ids:
            return self.tree_ids[identity]
        if identity in self.protected_ids:
            return 'paths'
        return None

    def add_finding(self, kind, severity, rel_path, message):
        self.findings.append({
            'kind': kind,
            'severity': severity,
            'path': rel_path,
            'message': message,
        })

    def rel_path(self, full_path):
        if not self.root_path:
            return full_path.replace('\\', '/')
        root = self.root_path.rstrip('\\/')
        if full_path.lower().startswith(root.lower() + '\\') or \
                full_path.lower().startswith(root.lower() + '/'):
            return full_path[len(root) + 1:].replace('\\', '/')
        return full_path.replace('\\', '/')

    # --- BSL hygiene ---
    def test_bsl_file(self, full_path):
        self.files_checked += 1
        self.protect_file(full_path)
        rel = self.rel_path(full_path)
        try:
            with open(full_path, 'rb') as handle:
                data = handle.read()
        except OSError as exc:
            self.add_finding('bsl-unreadable', 'error', rel, f'Cannot read file: {exc}')
            return

        if not data:
            return

        has_bom = data[:3] == b'\xef\xbb\xbf'
        if not has_bom:
            self.add_finding('bsl-no-bom', 'warning', rel,
                             'BSL file is missing UTF-8 BOM (Configurator expects UTF-8 with BOM).')

        try:
            text = data[3:].decode('utf-8') if has_bom else data.decode('utf-8')
        except UnicodeDecodeError:
            self.add_finding('bsl-invalid-utf8', 'error', rel,
                             'BSL file contains invalid UTF-8 byte sequence.')
            return

        # Line endings
        has_crlf = '\r\n' in text
        without_crlf = text.replace('\r\n', '')
        has_bare_lf = '\n' in without_crlf
        has_bare_cr = '\r' in without_crlf
        if has_bare_cr or (has_crlf and has_bare_lf):
            self.add_finding('bsl-mixed-eol', 'warning', rel,
                             'BSL file mixes CRLF and LF (or contains bare CR).')

        lines = text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
        in_multiline_str = False
        stack = []
        soobschit_count = 0
        bare_todo_count = 0

        for index, line in enumerate(lines):
            line_no = index + 1
            trim = line.lstrip()

            if RE_CONFLICT.match(line):
                self.add_finding('bsl-conflict-marker', 'error', rel,
                                 f'Line {line_no}: unresolved Git merge conflict marker.')
                continue
            if RE_RESYNC_CONFLICT.search(line):
                self.add_finding('bsl-resync-conflict', 'error', rel,
                                 f'Line {line_no}: unresolved cfe-patch-method [РЕСИНК-КОНФЛИКТ] marker.')

            if in_multiline_str and not trim.startswith('|'):
                in_multiline_str = False

            # Strip string literals & extract code vs comment
            code_parts = []
            comment_part = ''
            k = 0
            while k < len(line):
                ch = line[k]
                if in_multiline_str:
                    if ch == '"':
                        if k + 1 < len(line) and line[k + 1] == '"':
                            k += 2
                            continue
                        in_multiline_str = False
                    k += 1
                    continue
                if ch == '"':
                    in_multiline_str = True
                    k += 1
                    continue
                if ch == '/' and k + 1 < len(line) and line[k + 1] == '/':
                    comment_part = line[k:]
                    break
                code_parts.append(ch)
                k += 1

            code = ''.join(code_parts)
            code_trim = code.strip()

            # Preprocessor balance (skip lines inside multiline strings)
            if code_trim.startswith('#'):
                if RE_REGION_START.match(code_trim):
                    stack.append(('Region', line_no))
                elif RE_REGION_END.match(code_trim):
                    if not stack or stack[-1][0] != 'Region':
                        self.add_finding('bsl-unbalanced-directive', 'error', rel,
                                         f'Line {line_no}: unexpected #КонецОбласти / #EndRegion.')
                    else:
                        stack.pop()
                elif RE_IF_START.match(code_trim):
                    stack.append(('If', line_no))
                elif RE_IF_END.match(code_trim):
                    if not stack or stack[-1][0] != 'If':
                        self.add_finding('bsl-unbalanced-directive', 'error', rel,
                                         f'Line {line_no}: unexpected #КонецЕсли / #EndIf.')
                    else:
                        stack.pop()
                elif RE_INS_START.match(code_trim):
                    stack.append(('Insert', line_no))
                elif RE_INS_END.match(code_trim):
                    if not stack or stack[-1][0] != 'Insert':
                        self.add_finding('bsl-unbalanced-directive', 'error', rel,
                                         f'Line {line_no}: unexpected #КонецВставки / #EndInsert.')
                    else:
                        stack.pop()
                elif RE_DEL_START.match(code_trim):
                    stack.append(('Delete', line_no))
                elif RE_DEL_END.match(code_trim):
                    if not stack or stack[-1][0] != 'Delete':
                        self.add_finding('bsl-unbalanced-directive', 'error', rel,
                                         f'Line {line_no}: unexpected #КонецУдаления / #EndDelete.')
                    else:
                        stack.pop()

            if soobschit_count < 3 and RE_SOOBSCHIT.search(code):
                soobschit_count += 1
                self.add_finding('bsl-soobschit', 'warning', rel,
                                 f'Line {line_no}: direct Сообщить() / Message() call '
                                 f'(use СообщениеПользователю or БСП wrapper).')

            if bare_todo_count < 3 and comment_part:
                match = RE_BARE_TODO.search(comment_part)
                if match and not RE_TASK_REF.search(match.group(1)):
                    bare_todo_count += 1
                    self.add_finding('bsl-bare-todo', 'warning', rel,
                                     f'Line {line_no}: TODO/FIXME without task reference '
                                     f'(use TODO No.<task>).')

        while stack:
            kind, line_no = stack.pop()
            self.add_finding('bsl-unbalanced-directive', 'error', rel,
                             f'Line {line_no}: unclosed #{kind} directive.')

    # --- Nested orphans inside a metadata object ---
    def test_object_nested_orphans(self, obj_xml_path):
        self.files_checked += 1
        self.protect_file(obj_xml_path)
        obj_dir = os.path.join(os.path.dirname(obj_xml_path), os.path.splitext(os.path.basename(obj_xml_path))[0])
        if os.path.isdir(obj_dir):
            # The forms/templates descriptors inside are listed by this check; never write
            # into the object's own directory either.
            self.protect_root(obj_dir)
        if not os.path.isdir(obj_dir):
            return

        try:
            parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
            document = etree.parse(obj_xml_path, parser)
            xml_root = document.getroot()
        except Exception as exc:  # noqa: BLE001 - every unreadable file is a finding
            self.add_finding('xml-unreadable', 'error', self.rel_path(obj_xml_path),
                             f'Cannot parse metadata XML: {exc}')
            return

        root_child = None
        for node in xml_root:
            if isinstance(node.tag, str):
                root_child = node
                break
        if root_child is None:
            return

        child_objects = root_child.find(f'{{{METADATA_NAMESPACE}}}ChildObjects')
        registered_forms = {}
        registered_templates = {}
        if child_objects is not None:
            for child in child_objects:
                if not isinstance(child.tag, str):
                    continue
                text = ''.join(child.itertext()).strip()
                if not text:
                    continue
                local = etree.QName(child).localname
                if local == 'Form':
                    registered_forms[text] = True
                elif local == 'Template':
                    registered_templates[text] = True

        pairs = (
            ('Forms', registered_forms, 'orphan-form', 'missing-form'),
            ('Templates', registered_templates, 'orphan-template', 'missing-template'),
        )
        for sub_name, registered, orphan_kind, missing_kind in pairs:
            sub_dir = os.path.join(obj_dir, sub_name)

            if os.path.isdir(sub_dir):
                seen_on_disk = {}
                for file_name in sorted(os.listdir(sub_dir)):
                    full = os.path.join(sub_dir, file_name)
                    if not os.path.isfile(full) or not file_name.lower().endswith('.xml'):
                        continue
                    stem = os.path.splitext(file_name)[0]
                    seen_on_disk[stem] = True
                    if stem not in registered:
                        self.add_finding(orphan_kind, 'error', self.rel_path(full),
                                         f"Unregistered {sub_name} descriptor '{stem}' "
                                         f"(not in parent ChildObjects).")
                for dir_name in sorted(os.listdir(sub_dir)):
                    full = os.path.join(sub_dir, dir_name)
                    if not os.path.isdir(full):
                        continue
                    if dir_name not in registered and dir_name not in seen_on_disk:
                        self.add_finding(orphan_kind, 'error', self.rel_path(full),
                                         f"Orphan {sub_name} directory '{dir_name}' "
                                         f"(no descriptor and not in parent ChildObjects).")

            for name in registered:
                descriptor = os.path.join(sub_dir, name + '.xml')
                if not os.path.isfile(descriptor):
                    self.add_finding(missing_kind, 'error', self.rel_path(descriptor),
                                     f"Registered {sub_name} entry '{name}' has no descriptor file on disk.")


def walk_files(root):
    for dirpath, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            yield os.path.join(dirpath, name)


def walk_dirs(root):
    for dirpath, dirs, _files in os.walk(root):
        dirs.sort()
        for name in sorted(dirs):
            yield os.path.join(dirpath, name)


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(
        description='Read-only dump hygiene and nested-orphan check for 1C Designer XML / BSL sources',
        allow_abbrev=False,
    )
    parser.add_argument('-ConfigPath', '-Path', dest='ConfigPath', default=None)
    parser.add_argument('-Paths', dest='Paths', action='append', default=None,
                        help='Comma-separated BSL/XML files or directories (may be repeated)')
    parser.add_argument('-Format', dest='Format', default='Text', type=lambda v: v.capitalize(),
                        choices=['Text', 'Json'])
    parser.add_argument('-OutFile', dest='OutFile', default=None)
    parser.add_argument('-FailOnWarn', dest='FailOnWarn', action='store_true')
    args = parser.parse_args()

    paths = []
    for chunk in (args.Paths or []):
        paths.extend(part.strip() for part in chunk.split(',') if part.strip())

    check = HygieneCheck()

    if not args.ConfigPath and not paths:
        print('Specify -ConfigPath <dump-directory> and/or -Paths <bsl-or-xml-files>.', file=sys.stderr)
        sys.exit(2)

    # --- Main ---
    if args.ConfigPath:
        resolved_cfg = os.path.abspath(args.ConfigPath)
        if os.path.isfile(resolved_cfg) and os.path.basename(resolved_cfg).lower() == 'configuration.xml':
            resolved_cfg = os.path.dirname(resolved_cfg)
        if not os.path.isdir(resolved_cfg):
            print(f'Directory not found: {args.ConfigPath}', file=sys.stderr)
            sys.exit(2)
        check.root_path = resolved_cfg
        check.protect_root(resolved_cfg)
        check.protect_tree_ids(resolved_cfg, 'root')

        # 1. Stray backup / temp / quarantine artifacts inside the dump
        for pattern in STRAY_PATTERNS:
            for full in walk_files(resolved_cfg):
                if fnmatch.fnmatch(os.path.basename(full).lower(), pattern.lower()):
                    check.add_finding('stray-file', 'warning', check.rel_path(full),
                                      'Stray temporary/backup file inside configuration dump.')
        for full in walk_dirs(resolved_cfg):
            if fnmatch.fnmatch(os.path.basename(full).lower(), '.remove-form-quarantine*'):
                check.add_finding('stray-quarantine', 'error', check.rel_path(full),
                                  'Leftover remove-form quarantine directory inside dump.')

        # 2. Orphan object directories (Catalogs/Foo/ without Catalogs/Foo.xml) and nested
        # Forms/Templates orphans
        for folder in OBJECT_FOLDERS:
            kind_dir = os.path.join(resolved_cfg, folder)
            if not os.path.isdir(kind_dir):
                continue

            for file_name in sorted(os.listdir(kind_dir)):
                full = os.path.join(kind_dir, file_name)
                if os.path.isfile(full) and file_name.lower().endswith('.xml'):
                    check.test_object_nested_orphans(full)

            for dir_name in sorted(os.listdir(kind_dir)):
                full = os.path.join(kind_dir, dir_name)
                if not os.path.isdir(full):
                    continue
                xml_sibling = full + '.xml'
                if not os.path.isfile(xml_sibling):
                    check.add_finding('orphan-object-dir', 'error', check.rel_path(full),
                                      f"Object directory without sibling descriptor '{dir_name}.xml'.")

        # 3. BSL files across the dump (unless -Paths explicitly narrows BSL scope)
        if not paths:
            for full in walk_files(resolved_cfg):
                if full.lower().endswith('.bsl'):
                    check.test_bsl_file(full)

    if paths:
        for path in paths:
            if not os.path.exists(path):
                check.add_finding('missing-path', 'error', path, 'Specified path does not exist.')
                continue
            resolved = os.path.abspath(path)
            if os.path.isdir(resolved):
                check.protect_root(resolved)
                check.protect_tree_ids(resolved, 'paths')
                for full in walk_files(resolved):
                    if full.lower().endswith('.bsl'):
                        check.test_bsl_file(full)
            elif resolved.lower().endswith('.bsl'):
                check.test_bsl_file(resolved)
            elif resolved.lower().endswith('.xml'):
                check.test_object_nested_orphans(resolved)

    err_count = sum(1 for f in check.findings if f['severity'] == 'error')
    warn_count = sum(1 for f in check.findings if f['severity'] == 'warning')
    failed = err_count > 0 or (args.FailOnWarn and warn_count > 0)
    status = 'invalid' if err_count > 0 else ('warnings' if warn_count > 0 else 'valid')

    if args.Format == 'Json':
        payload = {
            'schema_version': 1,
            'status': status,
            'root': check.root_path,
            'files_checked': check.files_checked,
            'errors': err_count,
            'warnings': warn_count,
            'findings': list(check.findings),
        }
        out_text = json.dumps(payload, ensure_ascii=False, indent=2)
    else:
        lines_out = []
        for finding in check.findings:
            tag = '[ERROR]' if finding['severity'] == 'error' else '[WARN] '
            lines_out.append(f"{tag} {finding['kind']} {finding['path']}: {finding['message']}")
        if err_count == 0 and warn_count == 0:
            lines_out.append(f'=== Hygiene OK ({check.files_checked} files checked) ===')
        else:
            lines_out.append('---')
            lines_out.append(f'Errors: {err_count}, Warnings: {warn_count} ({check.files_checked} files checked)')
        out_text = os.linesep.join(lines_out)

    if args.OutFile:
        out_full = os.path.abspath(args.OutFile)
        refusal = check.outfile_refusal(out_full)
        if refusal == 'root':
            print('OutFile must be outside the checked dump directory.', file=sys.stderr)
            sys.exit(2)
        if refusal == 'paths':
            print('OutFile must not overwrite a checked file or a directory passed in -Paths.',
                  file=sys.stderr)
            sys.exit(2)
        with open(out_full, 'w', encoding='utf-8-sig', newline='') as handle:
            handle.write(out_text)

    print(out_text)
    if failed:
        sys.exit(1)
    sys.exit(0)


if __name__ == '__main__':
    main()
