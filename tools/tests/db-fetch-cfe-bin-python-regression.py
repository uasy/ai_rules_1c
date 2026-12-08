#!/usr/bin/env python3
"""Synthetic filesystem/process tests only; never launches 1C or PowerShell."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[2] / 'content/skills/1c-metadata-manage/tools'

def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, str(TOOLS / relative))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

FETCH = load('fetch_port', '1c-db-ops/scripts/db-fetch.py')
CFE = load('cfe_bin_port', '1c-cfe-manage/scripts/cfe-update-from-bin.py')


def xml(extension=False, name='Demo', identity='id-1'):
    props = '<Name>%s</Name>' % name
    if extension:
        props += '<ObjectBelonging>Adopted</ObjectBelonging><ConfigurationExtensionPurpose>Customization</ConfigurationExtensionPurpose>'
    return ('<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" version="2.20">'
            '<Configuration uuid="%s"><Properties>%s</Properties></Configuration></MetaDataObject>' % (identity, props))


def put(root, rel, data):
    file = root / rel
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(data, encoding='utf-8')


def tree(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob('*') if p.is_file()} if root.exists() else {}


class Ports(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='db_cfe_regression_')
        self.root = Path(self.temp.name)
        self.old = Path.cwd()
        os.chdir(str(self.root))
        self.addCleanup(os.chdir, str(self.old))
        self.addCleanup(self.temp.cleanup)
        self.calls = []
        self.stage_files = {'Configuration.xml': xml(True), 'CommonModules/New.xml': 'new'}
        self.fail_step = ''
        self.validation_code = 0

    def invoke(self, module, args, fake=None):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(module, 'run_child', side_effect=fake or self.cfe_child), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = module.main(args)
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def fetch_child(self, script, args, cwd):
        self.calls.append((script, args, cwd))
        dst = Path(args[args.index('-ConfigDir') + 1])
        put(dst, 'Configuration.xml', xml(any(x.startswith('-Extension=') for x in args)))
        put(dst, 'ConfigDumpInfo.xml', '<dump/>')
        return subprocess.CompletedProcess(args, 0, 'child log', '')

    def fetch(self, extra=(), fake=None):
        return self.invoke(FETCH, ['-ProjectRoot', str(self.root), '-InfoBasePath', str(self.root / 'ib'), '-Json'] + list(extra), fake or self.fetch_child)

    def cfe_child(self, script, args, cwd):
        self.calls.append((script, args, cwd))
        if script.name == self.fail_step:
            return subprocess.CompletedProcess(args, 7, 'failed log', 'failure diagnostic')
        if script.name == 'db-dump-xml.py':
            dst = Path(args[args.index('-ConfigDir') + 1])
            for rel, data in self.stage_files.items():
                put(dst, rel, data)
        code = self.validation_code if script.name == 'cfe-validate.py' else 0
        return subprocess.CompletedProcess(args, code, '[WARN] validator finding' if code else '', '')

    def cfe(self, extra=()):
        put(self.root, 'release.cfe', 'binary fixture')
        return self.invoke(CFE, ['-CfeFile', 'release.cfe', '-OutputDir', 'extension', '-Json'] + list(extra))

    def test_fetch_full_replaces_stale_and_sidecars(self):
        target = self.root / '.build/snapshots/cf'
        put(target, 'stale.xml', 'old')
        code, out, err = self.fetch()
        self.assertEqual((code, err), (0, ''))
        meta = json.loads(out)
        self.assertEqual(meta['scope'], 'full')
        self.assertFalse((target / 'stale.xml').exists())
        self.assertEqual(meta['fileCount'], 2)
        self.assertEqual(json.loads(Path(str(target) + '.meta.json').read_text()), meta)
        self.assertNotIn('snapshot-meta.json', tree(target))
        self.assertEqual(list((self.root / '.build').glob('.staging-*')), [])

    def test_fetch_incremental_and_partial_selection(self):
        target = self.root / '.build/snapshots/cf'
        put(target, 'ConfigDumpInfo.xml', '<old/>')
        code, out, _ = self.fetch(['-Incremental'])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)['scope'], 'incremental')
        self.assertEqual(self.calls[-1][1][self.calls[-1][1].index('-Mode') + 1], 'Changes')
        code, out, _ = self.fetch(['-Incremental', '-Objects', 'Catalog.X'])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)['scope'], 'partial')

    def test_fetch_extension_all_and_format_forwarding(self):
        code, out, _ = self.fetch(['-Extension', 'Модуль', '-SnapshotName', 'before', '-Format', 'Plain', '-AdditionalV8Arguments=/Lru'])
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)['snapshotDir'].endswith('/before/cfe/Модуль'))
        self.assertIn('-AdditionalV8Arguments=/Lru', self.calls[-1][1])
        code, out, _ = self.fetch(['-AllExtensions', '-Incremental'])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)['target'], 'all-extensions')
        self.assertEqual(json.loads(out)['scope'], 'full')

    def test_fetch_dev_env_credentials_and_explicit_empty(self):
        put(self.root, '.dev.env', 'INFOBASE_KIND=server\nINFOBASE_PATH=server/ref\nIB_USER=private-user\nIB_PASSWORD=private-secret\nEXTENSION_NAME=Ignored\n')
        def child(script, args, cwd):
            self.calls.append((script, args, cwd))
            dst = Path(args[args.index('-ConfigDir') + 1])
            put(dst, 'Configuration.xml', xml())
            return subprocess.CompletedProcess(args, 0, 'private-user private-secret', '')
        args = ['-ProjectRoot', str(self.root), '-Json']
        code, out, _ = self.invoke(FETCH, args, child)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)['connectionSource'], '.dev.env')
        self.assertIn('-Password=private-secret', self.calls[-1][1])
        self.assertNotIn('private-secret', out)
        self.assertFalse(any(x.startswith('-Extension=') for x in self.calls[-1][1]))
        code, _, _ = self.invoke(FETCH, args + ['-UserName', '', '-Password', ''], child)
        self.assertEqual(code, 0)
        self.assertNotIn('-Password=private-secret', self.calls[-1][1])
        self.assertNotIn('-UserName=private-user', self.calls[-1][1])

    def test_fetch_explicit_connection_does_not_inherit_credentials(self):
        put(self.root, '.dev.env', 'INFOBASE_PATH=env-ib\nIB_PASSWORD=do-not-inherit\n')
        code, _, _ = self.fetch()
        self.assertEqual(code, 0)
        self.assertFalse(any('do-not-inherit' in x for x in self.calls[-1][1]))

    def test_fetch_blocked_inputs_no_child(self):
        for extra in (['-Extension', ''], ['-Extension', 'X', '-AllExtensions'], ['-SnapshotName', '../escape'],
                      ['-BuildDir', str(self.root)], ['-BuildDir', str(self.root / 'ib')],
                      ['-BuildDir', str(self.root / '.git/nested')], ['-InfoBasePath', 'File="x";Usr=secret']):
            with self.subTest(extra=extra):
                code, _, _ = self.fetch(extra)
                self.assertEqual(code, 1)
        self.assertEqual(self.calls, [])

    def test_fetch_source_overlap_and_symlink(self):
        put(self.root, '.dev.env', 'EXPORT_PATH=src/cf\n')
        self.assertEqual(self.fetch(['-BuildDir', 'src'])[0], 1)
        (self.root / 'outside').mkdir()
        (self.root / 'linked').symlink_to(self.root / 'outside', target_is_directory=True)
        self.assertEqual(self.fetch(['-BuildDir', 'linked'])[0], 1)
        self.assertEqual(self.calls, [])

    def test_fetch_child_failure_code_redaction_and_preservation(self):
        target = self.root / '.build/snapshots/cf'
        put(target, 'old.xml', 'old')
        before = tree(target)
        def fail(script, args, cwd):
            return subprocess.CompletedProcess(args, 9, 'user secret repository-secret', 'secret')
        code, out, err = self.fetch(['-UserName', 'user', '-Password', 'secret', '-RepositoryPassword', 'repository-secret'], fail)
        self.assertEqual(code, 9)
        self.assertNotIn('secret', out + err)
        self.assertEqual(tree(target), before)
        self.assertFalse(list((self.root / '.build').glob('.staging-*')))

    def test_fetch_descriptor_mismatch_preserves_old(self):
        target = self.root / '.build/snapshots/cf'
        put(target, 'old.xml', 'old')
        def wrong(script, args, cwd):
            put(Path(args[args.index('-ConfigDir') + 1]), 'Configuration.xml', xml(True))
            return subprocess.CompletedProcess(args, 0, '', '')
        self.assertEqual(self.fetch(fake=wrong)[0], 1)
        self.assertEqual(tree(target), {'old.xml': b'old'})

    def test_fetch_swap_failure_restores_old(self):
        target = self.root / '.build/snapshots/cf'
        put(target, 'old.xml', 'old')
        rename = Path.rename
        def fail_stage(path, dst):
            if path.name.startswith('.staging-'):
                raise OSError('injected publish error')
            return rename(path, dst)
        with patch.object(Path, 'rename', fail_stage):
            self.assertEqual(self.fetch()[0], 1)
        self.assertEqual(tree(target), {'old.xml': b'old'})

    def test_cfe_import_isolated_sequence_and_validation(self):
        code, out, err = self.cfe(['-V8Path', '/mock/platform', '-AdditionalIbcmdArguments=--timeout=2'])
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(json.loads(out)['validationStatus'], 'passed')
        self.assertEqual([x[0].name for x in self.calls], ['db-create.py', 'db-load-cf.py', 'db-dump-xml.py', 'cfe-validate.py'])
        self.assertIn('-NoApplyCheck', self.calls[1][1])
        self.assertIn('TempCfeImport', self.calls[1][1])
        paths = [Path(c[1][c[1].index('-InfoBasePath') + 1]) for c in self.calls[:3]]
        self.assertEqual(len(set(paths)), 1)
        self.assertFalse(paths[0].parent.exists())
        self.assertTrue((self.root / 'extension/Configuration.xml').is_file())

    def test_cfe_dry_run_exact_diff_preserves_target(self):
        target = self.root / 'extension'
        put(target, 'Configuration.xml', xml(True))
        put(target, 'CommonModules/Old.xml', 'old')
        put(target, 'README.md', 'mine')
        put(target, '.git/config', 'mine')
        before = tree(target)
        code, out, _ = self.cfe(['-DryRun'])
        report = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(report['added'], ['CommonModules/New.xml'])
        self.assertEqual(report['removed'], ['CommonModules/Old.xml'])
        self.assertEqual(report['preservedCount'], 2)
        self.assertEqual(report['unchangedCount'], 1)
        self.assertEqual(report['validationStatus'], 'skipped (dry-run)')
        self.assertEqual(tree(target), before)
        self.assertEqual(len(self.calls), 3)

    def test_cfe_apply_preserves_user_files_and_unchanged_mtime(self):
        target = self.root / 'extension'
        put(target, 'Configuration.xml', xml(True))
        put(target, 'CommonModules/Old.xml', 'old')
        put(target, 'notes.txt', 'mine')
        stamp = (target / 'Configuration.xml').stat().st_mtime_ns
        code, out, _ = self.cfe(['-NoValidate'])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)['validationStatus'], 'skipped')
        self.assertFalse((target / 'CommonModules/Old.xml').exists())
        self.assertEqual((target / 'notes.txt').read_text(), 'mine')
        self.assertEqual((target / 'Configuration.xml').stat().st_mtime_ns, stamp)

    def test_cfe_plain_removes_only_known_prefixes(self):
        target = self.root / 'extension'
        put(target, 'Configuration.xml', xml(True))
        for rel in ('Catalog.Old.xml', 'notes.txt', 'custom.xml', 'report.html', 'catalog.lower.xml'):
            put(target, rel, 'old')
        self.stage_files = {'Configuration.xml': xml(True), 'Catalog.New.xml': 'new'}
        code, out, _ = self.cfe(['-Format', 'Plain'])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)['removed'], ['Catalog.Old.xml'])
        self.assertEqual(json.loads(out)['preservedCount'], 4)
        self.assertEqual(len(self.calls), 3)

    def test_cfe_main_and_invalid_existing_block_before_child(self):
        for value in (xml(False), '<broken'):
            put(self.root, 'extension/Configuration.xml', value)
            self.assertEqual(self.cfe(['-Force'])[0], 1)
        self.assertEqual(self.calls, [])

    def test_cfe_identity_force_and_staged_main_refusal(self):
        put(self.root, 'extension/Configuration.xml', xml(True, 'Old', 'old-id'))
        before = tree(self.root / 'extension')
        self.assertEqual(self.cfe()[0], 1)
        self.assertEqual(tree(self.root / 'extension'), before)
        code, out, _ = self.cfe(['-Force', '-DryRun'])
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(out)['warnings']), 2)
        self.stage_files = {'Configuration.xml': xml(False)}
        self.assertEqual(self.cfe(['-Force'])[0], 1)
        self.assertEqual(tree(self.root / 'extension'), before)

    def test_cfe_expected_name_mismatch_and_missing_descriptor(self):
        self.assertEqual(self.cfe(['-Extension', 'Other'])[0], 1)
        self.stage_files = {'Catalogs/X.xml': 'no descriptor'}
        self.assertEqual(self.cfe()[0], 1)
        self.assertFalse((self.root / 'extension').exists())

    def test_cfe_child_failures_stop_and_leave_target(self):
        for step, count in (('db-create.py', 1), ('db-load-cf.py', 2), ('db-dump-xml.py', 3)):
            self.calls = []
            self.fail_step = step
            code, out, err = self.cfe()
            self.assertEqual(code, 1)
            self.assertIn('exit 7', err)
            self.assertIn('failure diagnostic', out)
            self.assertEqual(len(self.calls), count)
            self.assertFalse((self.root / 'extension').exists())
            first = self.calls[0][1]
            self.assertFalse(Path(first[first.index('-InfoBasePath') + 1]).parent.exists())

    def test_cfe_validation_failure_is_report_not_sync_failure(self):
        self.validation_code = 4
        code, out, _ = self.cfe()
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)['validationStatus'], 'warnings/errors (exit 4)')

    def test_cfe_partial_write_rolls_back(self):
        target = self.root / 'extension'
        put(target, 'Configuration.xml', xml(True))
        put(target, 'CommonModules/Old.xml', 'old')
        before = tree(target)
        real_copy = shutil.copy2
        def bad_copy(src, dst):
            if Path(dst) == target / 'CommonModules/New.xml':
                Path(dst).write_text('partial')
                raise OSError('injected partial write')
            return real_copy(src, dst)
        with patch.object(CFE.shutil, 'copy2', side_effect=bad_copy):
            code, _, err = self.cfe()
        self.assertEqual(code, 1)
        self.assertIn('rolled back', err)
        self.assertEqual(tree(target), before)

    def test_cfe_symlink_and_empty_input_blocked(self):
        (self.root / 'outside').mkdir()
        (self.root / 'extension').symlink_to(self.root / 'outside', target_is_directory=True)
        self.assertEqual(self.cfe()[0], 1)
        self.assertEqual(self.calls, [])
        put(self.root, 'empty.cfe', '')
        code, _, _ = self.invoke(CFE, ['-InputFile', 'empty.cfe', '-ExtensionPath', 'other'])
        self.assertEqual(code, 1)

    def test_process_argv_no_shell_stdin_closed(self):
        script = TOOLS / '1c-db-ops/scripts/db-create.py'
        result = subprocess.CompletedProcess([], 0, '', '')
        for module in (FETCH, CFE):
            with patch.object(module.subprocess, 'run', return_value=result) as run:
                module.run_child(script, ['-Password=a b;$(no-shell)'], self.root)
            args, kwargs = run.call_args
            self.assertEqual(args[0], [sys.executable, str(script), '-Password=a b;$(no-shell)'])
            self.assertEqual(kwargs['input'], '')
            self.assertNotIn('shell', kwargs)

    def test_fetch_output_aliases_blocked_before_child(self):
        outside = self.root / 'outside.json'
        outside.write_text('untouched')
        build = self.root / '.build'
        target = build / 'snapshots/cf'
        target.parent.mkdir(parents=True)
        for leaf in (build / '.gitignore', build / 'snapshot-meta.json', Path(str(target) + '.meta.json')):
            for hardlink in (False, True):
                if hardlink:
                    os.link(str(outside), str(leaf))
                else:
                    leaf.symlink_to(outside)
                self.assertEqual(self.fetch()[0], 1)
                self.assertEqual(outside.read_text(), 'untouched')
                leaf.unlink()
        self.assertEqual(self.calls, [])

    def test_cfe_input_inside_target_blocked(self):
        put(self.root, 'extension/Ext/input.cfe', 'binary')
        code, _, _ = self.invoke(CFE, ['-InputFile', 'extension/Ext/input.cfe', '-ExtensionPath', 'extension'])
        self.assertEqual(code, 1)
        self.assertEqual(self.calls, [])

    def test_cfe_hardlink_blocks_before_child(self):
        put(self.root, 'outside.txt', 'untouched')
        (self.root / 'extension').mkdir()
        os.link(str(self.root / 'outside.txt'), str(self.root / 'extension/notes.txt'))
        self.assertEqual(self.cfe()[0], 1)
        self.assertEqual(self.calls, [])
        self.assertEqual((self.root / 'outside.txt').read_text(), 'untouched')

    def test_cfe_late_guard_failure_rolls_back(self):
        target = self.root / 'extension'
        put(target, 'Configuration.xml', xml(True))
        self.stage_files['CommonModules/Z.xml'] = 'z'
        before = tree(target)
        real_check = CFE.no_links
        count = [0]
        def guard(path):
            if path == target / 'CommonModules/Z.xml':
                count[0] += 1
                if count[0] == 1:
                    raise ValueError('injected late safety guard')
            return real_check(path)
        with patch.object(CFE, 'no_links', side_effect=guard):
            code, _, err = self.cfe()
        self.assertEqual(code, 1)
        self.assertIn('rolled back', err)
        self.assertEqual(tree(target), before)

    def test_missing_platform_real_python_children_only(self):
        # Explicit nonexistent executable prevents platform autodiscovery/launch.
        put(self.root, 'release.cfe', 'binary fixture')
        for module, args in ((FETCH, ['-ProjectRoot', str(self.root), '-InfoBasePath', str(self.root / 'ib')]),
                             (CFE, ['-InputFile', 'release.cfe', '-ExtensionPath', 'extension'])):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = module.main(args + ['-V8Path', str(self.root / 'missing-platform'), '-Json'])
            self.assertEqual(code, 1)
            self.assertIn('executable not found', out.getvalue() + err.getvalue())
        self.assertFalse((self.root / 'extension').exists())
        self.assertFalse((self.root / '.build/snapshots/cf').exists())

    def test_missing_sibling_error(self):
        for module in (FETCH, CFE):
            with self.assertRaises(ValueError):
                module.run_child(self.root / 'missing.py', [], self.root)


if __name__ == '__main__':
    unittest.main(verbosity=2)
