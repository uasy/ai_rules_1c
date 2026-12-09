#!/usr/bin/env python3
"""Focused builder environment checks with substituted processes; no 1C runtime."""
import ast
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[2] / 'content/skills/1c-ui-testing/scripts/build-test-extension.py'


class BuilderEnvironment(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        root = self.scratch.name
        self.ns = dict(os=os, subprocess=subprocess, tempfile=tempfile,
                       sys=__import__('sys'), ROOT=root, BASE=root + '/manager',
                       BUILD=root, IBCMD='/platform/ibcmd', V8='/platform/1cv8', env={})
        tree = ast.parse(SOURCE.read_text())
        functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                     and node.name in ('ibcmd', 'designer')]
        exec(compile(ast.Module(body=functions, type_ignores=[]), str(SOURCE), 'exec'), self.ns)

    def test_ibcmd_isolates_each_work_directory(self):
        paths = []

        def run(argv, **kwargs):
            data = next(arg[7:] for arg in argv if arg.startswith('--data='))
            self.assertTrue(Path(data).is_dir())
            self.assertIn('--db-path=' + self.ns['BASE'], argv)
            paths.append(data)
            return subprocess.CompletedProcess(argv, 0, 'ok', '')

        with patch.object(subprocess, 'run', side_effect=run):
            self.assertEqual(self.ns['ibcmd']('infobase', 'config', 'extension', 'list'), 'ok')
            self.ns['ibcmd']('infobase', 'config', 'apply')
        self.assertNotEqual(*paths)
        self.assertTrue(all(not Path(path).exists() for path in paths))

    def test_missing_designer_result_reports_process_output(self):
        with patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 17, 'startup', 'failed')):
            verdict, output = self.ns['designer']('/CheckModules')
        self.assertEqual(verdict, '')
        for expected in ('exit 17', 'startup', 'failed', 'operation.result', 'operation.log'):
            self.assertIn(expected, output)

    def test_home_override_is_explicit_and_child_only(self):
        original = os.environ.get('HOME')
        homes = []

        def run(argv, **kwargs):
            homes.append(kwargs['env'].get('HOME'))
            Path(self.ns['BUILD'], 'operation.result').write_text('0')
            return subprocess.CompletedProcess(argv, 0, '', '')

        with patch.dict(os.environ):
            os.environ.pop('UI_TEST_DESIGNER_HOME', None)
            with patch.object(subprocess, 'run', side_effect=run):
                self.assertEqual(self.ns['designer']('/CheckModules')[0], '0')
                self.ns['env']['UI_TEST_DESIGNER_HOME'] = 'isolated-home'
                self.ns['designer']('/CheckModules')
            self.assertEqual(os.environ.get('HOME'), original)
        self.assertEqual(homes, [original, self.ns['ROOT'] + '/isolated-home'])


if __name__ == '__main__':
    unittest.main()
