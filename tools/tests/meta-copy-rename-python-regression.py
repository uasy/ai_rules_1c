#!/usr/bin/env python3
"""Isolated Python copy/rename contract regressions; no PS/live-platform parity claim."""
import codecs
from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid
from xml.dom import minidom

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / 'content/skills/1c-metadata-manage/tools'
sys.path.insert(0, str(TOOLS / '_common'))
import metadata_operations as ops
import metadata_refs as refs

NAME = 'Товары'
NEW = 'НовыеТовары'
NS = refs.MD_NS


def put(path, value, eol='\r\n', bom=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((codecs.BOM_UTF8 if bom else b'') + value.replace('\n', eol).encode())


def fixture(base):
    put(base / '.dev.env', 'SUPPORT_GUARD=deny\nNEW_OBJECT_POSITION=byName', eol='\n', bom=False)
    put(base / 'Configuration.xml', f'<MetaDataObject xmlns="{NS}"><Configuration uuid="{uuid.uuid4()}"><Properties><Name>Test</Name><Comment>Catalog.{NAME}</Comment><DefaultReportForm>Catalog.{NAME}.Form.Main</DefaultReportForm><Home><Value name="Catalog.{NAME}"/></Home></Properties><ChildObjects><Catalog>{NAME}</Catalog></ChildObjects></Configuration></MetaDataObject>')
    root_id, child_id, class_id = [str(uuid.uuid4()) for _ in range(3)]
    put(base / f'Catalogs/{NAME}.xml', f'<MetaDataObject xmlns="{NS}" xmlns:xr="urn:xr"><Catalog uuid="{root_id}"><InternalInfo><xr:GeneratedType name="CatalogRef.{NAME}"><xr:TypeId>{child_id}</xr:TypeId><xr:ClassId>{class_id}</xr:ClassId></xr:GeneratedType></InternalInfo><Properties><Name>{NAME}</Name><Synonym><item xmlns="http://v8.1c.ru/8.1/data/core"><lang>en</lang><content>Old synonym</content></item></Synonym><Comment>Catalog.{NAME}</Comment><DefaultObjectForm>Catalog.{NAME}.Form.Main</DefaultObjectForm></Properties><ChildObjects/></Catalog></MetaDataObject>')
    own = base / f'Catalogs/{NAME}'
    for folder, typ in [('Forms', 'Form'), ('Templates', 'Template'), ('Tables', 'Table')]:
        put(own / f'{folder}/Main.xml', f'<MetaDataObject xmlns="{NS}"><{typ} uuid="{uuid.uuid4()}"><Properties><Name>Main</Name><Ref>Catalog.{NAME}</Ref></Properties></{typ}></MetaDataObject>')
    put(own / 'Forms/Main/Ext/Form.xml', f'<Form xmlns:q="urn:q"><Type>CatalogRef.{NAME}</Type><List q:table="Catalog.{NAME}"/><Expr><![CDATA[Catalog.{NAME}.Form.Main]]></Expr><Title>Catalog.{NAME}</Title><!--Catalog.{NAME}--></Form>')
    (own / 'Forms/Main/Ext/Form.bin').write_bytes(b'\x00opaque-form')
    put(own / 'Templates/Main/Ext/Template.xml', f'<Template><Expression>Catalog.{NAME}</Expression></Template>')
    (own / 'Templates/Main/Ext/Template.bin').write_bytes(b'\x01opaque-template')
    put(own / 'Ext/Predefined.xml', f'<Predefined><Item id="{uuid.uuid4()}"><Name>First</Name><Type>Catalog.{NAME}</Type></Item></Predefined>')
    bsl = f'Справочники.{NAME}.Выбрать(); // Catalog.{NAME}\nX = "Catalog.{NAME}";\nX = "query\n// Catalog.{NAME}\n|Catalog.{NAME}";\nCatalog.{NAME}Extra; Catalog.{NAME};\n'
    put(own / 'Ext/ObjectModule.bsl', bsl, bom=False)
    put(base / 'CommonModules/Use/Ext/Module.bsl', bsl)
    put(base / 'Subsystems/Main.xml', f'<Subsystem><Content>Catalog.{NAME}</Content></Subsystem>')
    put(base / 'Ext/HomePageWorkArea.xml', f'<Home xmlns:q="urn:q"><Value q:name="Catalog.{NAME}"/><Title>Catalog.{NAME}</Title><Expression><![CDATA[Catalog.{NAME}]]></Expression></Home>')
    put(base / 'ConfigDumpInfo.xml', f'<ConfigDumpInfo><Metadata name="Catalog.{NAME}" id="keep"/><Metadata name="Catalog.{NAME}.Form.Main" id="child"/><Metadata name="Catalog.{NAME}Extra" id="external"/></ConfigDumpInfo>')
    return root_id, child_id, class_id


def snapshot(base):
    return {p.relative_to(base).as_posix(): p.read_bytes() for p in base.rglob('*') if p.is_file()}


class Regression(unittest.TestCase):
    def setUp(self):
        # Keep all generated data inside the workspace; TemporaryDirectory removes only its own root.
        self.temp = tempfile.TemporaryDirectory(prefix='.meta-copy-rename-', dir=ROOT)
        self.base = Path(self.temp.name)
        self.ids = fixture(self.base)

    def tearDown(self):
        self.temp.cleanup()

    def run_tool(self, mode, *extra):
        command = [sys.executable, str(TOOLS / f'1c-{mode}/scripts/{mode}.py'), '-ConfigDir', str(self.base), '-Object', f'Справочник.{NAME}', '-NewName', NEW, *extra]
        return subprocess.run(command, cwd=self.base, capture_output=True, text=True)

    def test_copy_fresh_uuids_internal_refs_external_untouched(self):
        before = snapshot(self.base)
        result = self.run_tool('meta-copy', '-NoValidate')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for path, data in before.items():
            if path != 'Configuration.xml':
                self.assertEqual((self.base / path).read_bytes(), data)
        old = self.base / f'Catalogs/{NAME}'
        new = self.base / f'Catalogs/{NEW}'
        self.assertFalse(ops.uuid_snapshot(old.with_suffix('.xml'), old) & ops.uuid_snapshot(new.with_suffix('.xml'), new))
        main = new.with_suffix('.xml').read_text(encoding='utf-8-sig')
        self.assertIn(self.ids[2], main)  # fixed ClassId
        self.assertIn(f'CatalogRef.{NEW}', main)
        self.assertIn('Новые товары', main)
        self.assertIn('<lang>en</lang>', main)
        self.assertEqual((new / 'Forms/Main/Ext/Form.bin').read_bytes(), b'\x00opaque-form')
        form = (new / 'Forms/Main/Ext/Form.xml').read_text(encoding='utf-8-sig')
        self.assertIn(f'<![CDATA[Catalog.{NEW}.Form.Main]]>', form)
        self.assertIn(f'q:table="Catalog.{NEW}"', form)
        self.assertIn(f'<Title>Catalog.{NAME}</Title>', form)
        self.assertIn(f'<!--Catalog.{NAME}-->', form)
        module = (new / 'Ext/ObjectModule.bsl').read_bytes()
        self.assertFalse(module.startswith(codecs.BOM_UTF8))
        self.assertIn(f'Справочники.{NEW}'.encode(), module)
        self.assertIn(f'// Catalog.{NAME}'.encode(), module)
        self.assertIn(f'Catalog.{NAME}Extra'.encode(), module)
        self.assertNotIn(b'\n', module.replace(b'\r\n', b''))

    def test_lf_xml_and_bsl_styles_are_preserved(self):
        for path in self.base.rglob('*'):
            if path.is_file() and path.suffix in ('.xml', '.bsl'):
                path.write_bytes(path.read_bytes().replace(b'\r\n', b'\n'))
        result = self.run_tool('meta-copy', '-NoValidate')
        self.assertEqual(result.returncode, 0, result.stderr)
        for path in [self.base / f'Catalogs/{NEW}.xml', self.base / f'Catalogs/{NEW}/Forms/Main/Ext/Form.xml', self.base / f'Catalogs/{NEW}/Ext/ObjectModule.bsl']:
            self.assertNotIn(b'\r', path.read_bytes())

    def test_keep_self_refs_keeps_optional_but_not_structural(self):
        result = self.run_tool('meta-copy', '-KeepSelfReferences', '-NoValidate')
        self.assertEqual(result.returncode, 0, result.stderr)
        new = self.base / f'Catalogs/{NEW}'
        self.assertIn(f'Catalog.{NAME}', (new / 'Ext/ObjectModule.bsl').read_text())
        self.assertIn(f'Catalog.{NAME}', (new / 'Templates/Main/Ext/Template.xml').read_text(encoding='utf-8-sig'))
        self.assertIn(f'CatalogRef.{NEW}', (new / 'Forms/Main/Ext/Form.xml').read_text(encoding='utf-8-sig'))

    def test_rename_preserves_uuids_and_all_reference_classes(self):
        source = self.base / f'Catalogs/{NAME}'
        before = ops.uuid_snapshot(source.with_suffix('.xml'), source)
        result = self.run_tool('meta-rename', '-NoValidate')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        dest = self.base / f'Catalogs/{NEW}'
        self.assertEqual(before, ops.uuid_snapshot(dest.with_suffix('.xml'), dest))
        self.assertFalse(source.exists())
        for path in ('Subsystems/Main.xml', 'Ext/HomePageWorkArea.xml', 'ConfigDumpInfo.xml', 'Configuration.xml'):
            self.assertIn(f'Catalog.{NEW}', (self.base / path).read_text(encoding='utf-8-sig'))
        dump = (self.base / 'ConfigDumpInfo.xml').read_text(encoding='utf-8-sig')
        self.assertIn('id="keep"', dump)
        self.assertIn(f'Catalog.{NAME}Extra', dump)
        self.assertIn(f'<Comment>Catalog.{NAME}</Comment>', (self.base / 'Configuration.xml').read_text(encoding='utf-8-sig'))
        external = (self.base / 'CommonModules/Use/Ext/Module.bsl').read_bytes()
        self.assertTrue(external.startswith(codecs.BOM_UTF8))
        self.assertIn(f'Справочники.{NEW}'.encode(), external)
        self.assertIn(f'// Catalog.{NAME}'.encode(), external)

    def test_skip_references_still_updates_subsystems_own_xml_and_dump(self):
        external = (self.base / 'CommonModules/Use/Ext/Module.bsl').read_bytes()
        result = self.run_tool('meta-rename', '-SkipReferences', '-NoValidate')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.base / 'CommonModules/Use/Ext/Module.bsl').read_bytes(), external)
        self.assertIn(f'Catalog.{NEW}', (self.base / 'Subsystems/Main.xml').read_text(encoding='utf-8-sig'))
        self.assertIn(f'Catalog.{NEW}', (self.base / 'ConfigDumpInfo.xml').read_text(encoding='utf-8-sig'))
        self.assertIn(f'Catalog.{NAME}.Form.Main', (self.base / 'Configuration.xml').read_text(encoding='utf-8-sig'))

    def test_dry_runs_are_byte_identical(self):
        for mode in ('meta-copy', 'meta-rename'):
            before = snapshot(self.base)
            result = self.run_tool(mode, '-DryRun')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('[DRY-RUN]', result.stdout)
            self.assertEqual(before, snapshot(self.base))

    def test_case_only_rename(self):
        command = [sys.executable, str(TOOLS / '1c-meta-rename/scripts/meta-rename.py'), '-Path', str(self.base / f'Catalogs/{NAME}'), '-NewName', NAME.lower(), '-NoValidate']
        result = subprocess.run(command, cwd=self.base, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.base / f'Catalogs/{NAME.lower()}.xml').is_file())
        self.assertFalse((self.base / f'Catalogs/{NAME}.xml').exists())
        self.assertFalse(list(self.base.rglob('*.__rename_tmp_*')))

    def test_case_insensitive_collision(self):
        put(self.base / f'Catalogs/{NEW.lower()}.xml', '<Existing/>')
        for mode in ('meta-copy', 'meta-rename'):
            before = snapshot(self.base)
            self.assertEqual(self.run_tool(mode, '-NoValidate').returncode, 1)
            self.assertEqual(before, snapshot(self.base))

    def test_registered_collision_and_adopted_refusal(self):
        cfg = self.base / 'Configuration.xml'
        cfg.write_bytes(cfg.read_bytes().replace(b'</ChildObjects>', f'<Catalog>{NEW}</Catalog></ChildObjects>'.encode()))
        before = snapshot(self.base)
        self.assertEqual(self.run_tool('meta-copy', '-NoValidate').returncode, 1)
        self.assertEqual(before, snapshot(self.base))
        source = self.base / f'Catalogs/{NAME}.xml'
        source.write_bytes(source.read_bytes().replace(b'</Properties>', b'<ObjectBelonging>Adopted</ObjectBelonging></Properties>'))
        self.assertIn('Adopted', self.run_tool('meta-rename', '-NewName', 'ДругиеТовары', '-NoValidate').stderr)

    def test_unknown_support_refuses_even_dry_run(self):
        (self.base / 'Ext/ParentConfigurations.bin').write_bytes(b'not a supported container' * 8)
        for mode in ('meta-copy', 'meta-rename'):
            before = snapshot(self.base)
            result = self.run_tool(mode, '-DryRun')
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn('support-guard', result.stderr)
            self.assertEqual(before, snapshot(self.base))

    def test_vendor_locked_rename_and_readonly_copy_refused(self):
        support = self.base / 'Ext/ParentConfigurations.bin'
        support.write_text('{6,0,1,' + '0,0,' + self.ids[0] + ',padding-padding-padding}', encoding='utf-8')
        before = snapshot(self.base)
        result = self.run_tool('meta-rename', '-NoValidate')
        self.assertEqual(result.returncode, 1)
        self.assertIn('support-guard', result.stderr)
        self.assertEqual(before, snapshot(self.base))
        support.write_text('{6,1,1,' + 'padding-padding-padding-padding-padding}', encoding='utf-8')
        before = snapshot(self.base)
        self.assertEqual(self.run_tool('meta-copy', '-NoValidate').returncode, 1)
        self.assertEqual(before, snapshot(self.base))

    def test_guard_warn_and_off_are_explicit(self):
        (self.base / 'Ext/ParentConfigurations.bin').write_bytes(b'unknown-state' * 8)
        for mode in ('warn', 'off'):
            put(self.base / '.dev.env', f'SUPPORT_GUARD={mode}', bom=False)
            result = self.run_tool('meta-copy', '-DryRun')
            self.assertEqual(result.returncode, 0, result.stderr)
            if mode == 'warn':
                self.assertIn('SUPPORT_GUARD=warn', result.stderr)

    def test_invalid_names_refused(self):
        for name in ('../escape', 'CON', '1First', 'x' * 129):
            result = self.run_tool('meta-copy', '-NewName', name, '-NoValidate')
            self.assertEqual(result.returncode, 1)

    def test_xml_and_bsl_engine_common_module_and_boundaries(self):
        bundle = refs.reference_pattern_specs('CommonModule', 'ОбщийМодуль')
        doc = minidom.parseString('<Root xmlns:q="urn:q"><Handler> ОбщийМодуль.Call </Handler><MethodName>ОбщийМодуль.Call</MethodName><Expression><![CDATA[ОбщийМодуль.Call()]]></Expression><Name>ОбщийМодуль.Call</Name><Comment>ОбщийМодуль.Call</Comment><X q:ref="CommonModule.ОбщийМодуль" id="CommonModule.ОбщийМодуль"/><GeneratedType name="CommonModule.ОбщийМодуль"/></Root>')
        refs.update_xml_references(doc, bundle['xml_specs'], 'ОбщийМодуль', 'Новый', 'CommonModule', update_generated_types=True)
        value = doc.toxml()
        self.assertIn('<Handler> Новый.Call </Handler>', value)
        self.assertIn('<![CDATA[Новый.Call()]]>', value)
        self.assertIn('q:ref="CommonModule.Новый"', value)
        self.assertIn('id="CommonModule.ОбщийМодуль"', value)
        self.assertIn('<Name>ОбщийМодуль.Call</Name>', value)
        self.assertIn('<Comment>ОбщийМодуль.Call</Comment>', value)
        code = 'ОбщийМодуль.Call(); Other.ОбщийМодуль.Call(); ОбщийМодуль.1; // ОбщийМодуль.Call()\nX="ОбщийМодуль.Call()";'
        changed, _ = refs.update_bsl_references(code, bundle['bsl_specs'], 'Новый')
        self.assertIn('Новый.Call(); Other.ОбщийМодуль.Call(); ОбщийМодуль.1; // ОбщийМодуль.Call()', changed)
        self.assertIn('X="Новый.Call()";', changed)

    def test_literal_call_replacement_is_not_regex_template(self):
        bundle = refs.reference_pattern_specs('CommonTemplate', 'Макет')
        value, count = refs.update_bsl_references('GetCommonTemplate("Макет");', bundle['bsl_specs'], 'Новый')
        self.assertEqual(value, 'GetCommonTemplate("Новый");')
        self.assertEqual(count, 1)

    def test_copy_failure_rolls_back_configuration_and_outputs(self):
        before = snapshot(self.base)
        real = ops.write_bytes
        def fail(path, data):
            if str(path).endswith('Configuration.xml') and f'<Catalog>{NEW}</Catalog>'.encode() in data:
                raise PermissionError('fixture locked Configuration.xml')
            return real(path, data)
        output = io.StringIO()
        with patch.object(ops, 'write_bytes', side_effect=fail), redirect_stdout(output), redirect_stderr(output):
            result = ops.main('meta-copy', ['-ConfigDir', str(self.base), '-Object', f'Catalog.{NAME}', '-NewName', NEW, '-NoValidate'])
        self.assertEqual(result, 1)
        self.assertEqual(before, snapshot(self.base))
        self.assertIn('откачены', output.getvalue())

    def test_directory_move_failure_rolls_back_main(self):
        real = ops.move_case_safe
        def fail(source, dest):
            if Path(source).is_dir():
                raise PermissionError('fixture directory lock')
            return real(source, dest)
        before = snapshot(self.base)
        with patch.object(ops, 'move_case_safe', side_effect=fail), redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            result = ops.main('meta-rename', ['-ConfigDir', str(self.base), '-Object', f'Catalog.{NAME}', '-NewName', NEW, '-NoValidate'])
        self.assertEqual(result, 1)
        self.assertEqual(before, snapshot(self.base))

    def test_reference_write_failure_reports_partial_phase(self):
        real = ops.write_bytes
        def fail(path, data):
            if str(path).endswith('HomePageWorkArea.xml'):
                raise PermissionError('fixture external lock')
            return real(path, data)
        output = io.StringIO()
        with patch.object(ops, 'write_bytes', side_effect=fail), redirect_stderr(output), redirect_stdout(output):
            result = ops.main('meta-rename', ['-ConfigDir', str(self.base), '-Object', f'Catalog.{NAME}', '-NewName', NEW, '-NoValidate'])
        self.assertEqual(result, 1)
        self.assertIn('ЧАСТИЧНО ОБНОВЛЁННОМ', output.getvalue())
        self.assertIn('HomePageWorkArea.xml', output.getvalue())
        self.assertIn('обновлён Configuration.xml', output.getvalue())
        self.assertTrue((self.base / f'Catalogs/{NEW}.xml').is_file())

    def test_validation_exit_propagated_after_output_written(self):
        with patch.object(ops.subprocess, 'run', return_value=subprocess.CompletedProcess([], 7)), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            result = ops.main('meta-copy', ['-ConfigDir', str(self.base), '-Object', f'Catalog.{NAME}', '-NewName', NEW])
        self.assertEqual(result, 7)
        self.assertTrue((self.base / f'Catalogs/{NEW}.xml').is_file())

    def test_link_aliases_refused_without_mutation(self):
        import os
        cases = ('source_dir', 'config', 'dangling_target', 'external_bsl', 'hardlink_registry')
        for case in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory(prefix='.meta-link-', dir=ROOT) as folder:
                base = Path(folder)
                fixture(base)
                other = base / 'outside'
                other.mkdir()
                if case == 'source_dir':
                    original = base / f'Catalogs/{NAME}'
                    saved = base / 'saved'
                    original.rename(saved)
                    original.symlink_to(saved, target_is_directory=True)
                elif case == 'config':
                    original = base / 'Configuration.xml'
                    saved = other / 'config.xml'
                    original.rename(saved)
                    original.symlink_to(saved)
                elif case == 'dangling_target':
                    (base / f'Catalogs/{NEW}.xml').symlink_to(other / 'absent.xml')
                elif case == 'external_bsl':
                    original = base / 'CommonModules/Use/Ext/Module.bsl'
                    saved = other / 'Module.bsl'
                    original.rename(saved)
                    original.symlink_to(saved)
                else:
                    os.link(base / 'Configuration.xml', other / 'alias.xml')
                before = snapshot(base)
                for mode in ('meta-copy', 'meta-rename'):
                    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                        result = ops.main(mode, ['-ConfigDir', str(base), '-Object', f'Catalog.{NAME}', '-NewName', NEW, '-NoValidate'])
                    self.assertEqual(result, 1)
                    self.assertEqual(before, snapshot(base))

    def test_objectpath_outside_configdir_refused(self):
        with tempfile.TemporaryDirectory(prefix='.meta-other-', dir=ROOT) as folder:
            other = Path(folder)
            fixture(other)
            before = snapshot(other)
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                result = ops.main('meta-copy', ['-ConfigDir', str(self.base), '-ObjectPath', str(other / f'Catalogs/{NAME}.xml'), '-NewName', NEW, '-NoValidate'])
            self.assertEqual(result, 1)
            self.assertEqual(before, snapshot(other))

    def test_lock_retry_is_bounded_and_diagnostic(self):
        with patch.object(ops.time, 'sleep') as sleep:
            with self.assertRaisesRegex(OSError, 'fixture.*source.*destination'):
                ops.retry_io(lambda: (_ for _ in ()).throw(PermissionError('locked')), 'fixture', 'source', 'destination')
            self.assertEqual(sleep.call_count, 5)

    def test_invalid_utf8_bsl_copy_rolls_back(self):
        (self.base / f'Catalogs/{NAME}/Ext/ObjectModule.bsl').write_bytes(b'bad UTF8 ' + bytes([255]))
        before = snapshot(self.base)
        result = self.run_tool('meta-copy', '-NoValidate')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(before, snapshot(self.base))

    def test_real_validator_is_invoked(self):
        result = self.run_tool('meta-copy')
        self.assertIn('--- Running meta-validate ---', result.stdout)
        # The deliberately minimal fixture need not satisfy all metadata invariants.
        self.assertIn(result.returncode, (0, 1))
        self.assertTrue((self.base / f'Catalogs/{NEW}.xml').is_file())


if __name__ == '__main__':
    unittest.main(verbosity=2)
