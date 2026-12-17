import hashlib
import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from nexus.state import Blocked, Store
try:
    from nexus import devtools
except ImportError:
    devtools = None


class DeveloperToolsTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(devtools, 'Container development adapter is missing')
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name) / 'state')
        self.addCleanup(self.store.close)

    def test_rejects_private_paths_collisions_and_oversized_context(self):
        bad = ['../escape.js', '/absolute.js', 'C:/x.js', '.git/config', '.env',
               'node_modules/x.js', 'private/key.js', 'control/state.db', 'a\\x.js',
               'NUL.js', 'x:stream', 'a/../x.js']
        for name in bad:
            with self.subTest(name=name), self.assertRaises(Blocked):
                devtools.run_check({'kind': 'node_syntax', 'path': name}, {name: ''}, self.store, 't')
        for files in [{'a.js': '', 'A.js': ''}, {'a.js': 'x' * (2 * 1024 * 1024 + 1)},
                      {f'a{i}.js': '' for i in range(101)}]:
            with self.assertRaises(Blocked):
                devtools.run_check({'kind': 'node_syntax', 'path': next(iter(files))}, files, self.store, 't')

    def test_container_command_is_pinned_local_readonly_and_resource_bounded(self):
        command = devtools._command('docker', Path(self.temp.name), 'nexus-check-test', ['--check', '/project/a.js'], Path(self.temp.name) / 'config')
        joined = ' '.join(command)
        for flag in ['--network=none', '--read-only', '--user=1000:1000', '--cap-drop=ALL',
                     '--security-opt=no-new-privileges', '--memory=256m', '--cpus=1',
                     '--pids-limit=64', '--pull=never', '--entrypoint=node']:
            self.assertIn(flag, command)
        self.assertIn('readonly', joined)
        self.assertIn('size=64m', joined)
        self.assertRegex(joined, r'node@sha256:[0-9a-f]{64}')
        self.assertNotIn('--privileged', command)
        with patch.dict('os.environ', {'DOCKER_HOST': 'tcp://evil', 'NVIDIA_API_KEY': 'secret', 'NODE_OPTIONS': '--require=evil'}):
            env = devtools._environment()
        self.assertNotIn('DOCKER_HOST', env)
        self.assertNotIn('NVIDIA_API_KEY', env)
        self.assertNotIn('NODE_OPTIONS', env)

    def test_syntax_evidence_hashes_exact_snapshot(self):
        files = {'app.mjs': 'export const add=(a,b)=>a+b;'}
        with patch.object(devtools, '_container', return_value={'exit_code': 0, 'stdout': '', 'stderr': ''}):
            result = devtools.run_check({'kind': 'node_syntax', 'path': 'app.mjs'}, files, self.store, 't')
        self.assertTrue(result['passed'])
        self.assertEqual(result['sha256'], hashlib.sha256(files['app.mjs'].encode()).hexdigest())

    def test_exit_zero_without_real_tests_does_not_pass(self):
        files = {'app.test.mjs': 'process.exit(0)'}
        outputs = ['', '# tests 1\n# pass 1\n# fail 0\n',
                   'NEXUS_TEST_RESULT {"tests":0,"failed":0}\n',
                   'NEXUS_TEST_RESULT {"tests":1,"failed":1}\n']
        for output in outputs:
            with self.subTest(output=output), patch.object(devtools, '_container', return_value={'exit_code': 0, 'stdout': '', 'stderr': output}), self.assertRaises(Blocked):
                devtools.run_check({'kind': 'node_test', 'path': 'app.test.mjs'}, files, self.store, 't')

    def test_real_test_summary_and_failure_exit(self):
        output = {'exit_code': 0, 'stdout': 'TAP version 13\n', 'stderr': 'NEXUS_TEST_RESULT {"tests":2,"failed":0}\n'}
        with patch.object(devtools, '_container', return_value=output):
            result = devtools.run_check({'kind': 'node_test', 'path': 't.mjs'}, {'t.mjs': ''}, self.store, 't')
        self.assertEqual(result['tests'], 2)
        with patch.object(devtools, '_container', return_value=dict(output, exit_code=1)), self.assertRaises(Blocked):
            devtools.run_check({'kind': 'node_test', 'path': 't.mjs'}, {'t.mjs': ''}, self.store, 't')

    def test_repair_feedback_keeps_first_semantic_failure_before_long_stack_output(self):
        output={'exit_code':1,'stdout':'irrelevant stack line\n'*300,
            'stderr':'NEXUS_TEST_FAILURE {"name":"valid page","message":"Expected seq 1 but got gap"}\nNEXUS_TEST_RESULT {"tests":0,"failed":1}\n'}
        with patch.object(devtools,'_container',return_value=output),self.assertRaises(Blocked) as raised:
            devtools.run_check({'kind':'node_test','path':'t.mjs'},{'t.mjs':''},self.store,'t')
        self.assertIn('Expected seq 1 but got gap',str(raised.exception)[:1800])

    def test_web_build_is_deterministic_and_references_must_exist(self):
        files = {'index.html': '<!doctype html><html><head><title>App</title><link rel="stylesheet" href="style.css"></head><body><script type="module" src="app.mjs"></script></body></html>',
                 'app.mjs': 'export const add=(a,b)=>a+b;', 'style.css': 'body { color: black; }'}
        with patch.object(devtools, '_container', return_value={'exit_code': 0, 'stdout': '', 'stderr': ''}):
            one = devtools.run_check({'kind': 'web_build', 'path': 'index.html'}, files, self.store, 't')
            two = devtools.run_check({'kind': 'web_build', 'path': 'index.html'}, files, self.store, 'other')
        blob = Path(one['artifact']['path']).read_bytes()
        self.assertEqual(one['artifact']['sha256'], two['artifact']['sha256'])
        self.assertEqual(hashlib.sha256(blob).hexdigest(), one['artifact']['sha256'])
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            self.assertEqual(sorted(archive.namelist()), ['app.mjs', 'index.html', 'style.css'])
        for html in ['<script src="missing.js"></script>', '<script src="https://evil/x.js"></script>',
                     '<script>alert(1)</script>', '<link href="../secret">', '<base href="/">']:
            with self.subTest(html=html), self.assertRaises(Blocked):
                devtools.run_check({'kind': 'web_build', 'path': 'index.html'}, {'index.html': html}, self.store, 't')

    def test_stop_before_execution_creates_no_artifact(self):
        self.store.stop()
        with self.assertRaises(Blocked):
            devtools.run_check({'kind': 'node_syntax', 'path': 'a.js'}, {'a.js': ''}, self.store, 't')
        self.assertFalse((self.store.root / 'artifacts').exists())

    def test_zero_registered_tests_give_repairable_feedback_without_passing(self):
        result={'exit_code':0,'stdout':'','stderr':'NEXUS_TEST_RESULT {"tests":0,"failed":0}\n'}
        with patch.object(devtools,'_container',return_value=result):
            with self.assertRaisesRegex(Blocked,'Container development check failed:.*node:test'):
                devtools.run_check({'kind':'node_test','path':'scene.test.mjs'},
                                  {'scene.test.mjs':'export function testScene() {}'},self.store,'t')

    def test_inline_script_is_repairable_but_never_executed(self):
        with patch.object(devtools,'_container') as execute:
            with self.assertRaisesRegex(Blocked,'Container development check failed:.*external JavaScript'):
                devtools.run_check({'kind':'web_build','path':'index.html'},
                    {'index.html':'<script type="module">mountMetrics(document)</script>'},self.store,'inline')
        execute.assert_not_called()

    def test_untrusted_reporter_rows_never_crash_or_pass(self):
        for value in ('{broken','[]','null','true','7'):
            for exit_code,prefix in ((1,'NEXUS_TEST_FAILURE '),(0,'NEXUS_TEST_RESULT ')):
                output={'exit_code':exit_code,'stdout':'actual loader error','stderr':prefix+value+'\n'}
                with self.subTest(value=value,exit_code=exit_code),patch.object(devtools,'_container',return_value=output):
                    with self.assertRaises(Blocked):
                        devtools.run_check({'kind':'node_test','path':'bad.mjs'},{'bad.mjs':''},self.store,'bad')

    def test_browser_startup_failure_is_not_model_revision_feedback(self):
        output={'exit_code':1,'stdout':'','stderr':'NEXUS_BROWSER_UNAVAILABLE Chromium startup timeout'}
        with patch.object(devtools,'_container',return_value=output):
            with self.assertRaisesRegex(Blocked,'^Browser environment unavailable'):
                devtools.run_check({'kind':'node_syntax','path':'app.mjs'},{'app.mjs':''},self.store,'startup')


    def test_python_test_run_check_needs_real_unittest_summary(self):
        files = {'organizer.py': 'def organize_files(path):\n    return path\n',
                 'test_organizer.py': 'import unittest\nfrom organizer import organize_files\n'
                                      'class TestOrganizer(unittest.TestCase):\n'
                                      '    def test_ok(self):\n'
                                      '        self.assertTrue(callable(organize_files))\n'}
        check = {'kind': 'python_test', 'path': 'test_organizer.py'}
        with patch.object(devtools, '_container', return_value={'exit_code': 0, 'stdout': '', 'stderr': 'Ran 1 test in 0.010s\n\nOK\n'}):
            result = devtools.run_check(check, files, self.store, 't')
        self.assertTrue(result['passed'])
        self.assertEqual(result['tests'], 1)
        self.assertEqual(result['runner'], 'unittest')
        self.assertEqual(result['image'], devtools.PYTHON_IMAGE)
        for stderr in ['OK\n', 'Ran 0 tests in 0.010s\nOK\n', 'Ran 1 test in 0.010s\nFAILED (errors=1)\n']:
            with self.subTest(stderr=stderr), patch.object(
                    devtools, '_container', return_value={'exit_code': 0, 'stdout': '', 'stderr': stderr}), \
                    self.assertRaises(Blocked):
                devtools.run_check(check, files, self.store, 't')

    def test_python_test_failure_feedback_keeps_traceback(self):
        files = {'organizer.py': 'def organize_files(path):\n    return path\n',
                 'test_organizer.py': 'import unittest\nfrom organizer import organize_files\n'
                                      'class TestOrganizer(unittest.TestCase):\n'
                                      '    def test_ok(self):\n'
                                      '        self.assertTrue(callable(organize_files))\n'}
        check = {'kind': 'python_test', 'path': 'test_organizer.py'}
        stderr = ('test_ok (test_organizer.TestOrganizer.test_ok) ... ok\n'
                  'test_missing (test_organizer.TestOrganizer.test_missing) ... ERROR\n'
                  '\n======================================================================\n'
                  'ERROR: test_missing (test_organizer.TestOrganizer.test_missing)\n'
                  '----------------------------------------------------------------------\n'
                  'Traceback (most recent call last):\n'
                  '  File "test_organizer.py", line 9, in test_missing\n'
                  '    self.assertEqual(organize_files("x"), "y")\n'
                  'AssertionError: \'x\' != \'y\'\n'
                  '\n----------------------------------------------------------------------\n'
                  'Ran 2 tests in 0.010s\n\nFAILED (errors=1)\n')
        noise = 'passing test noise ' * 200
        with patch.object(devtools, '_container', return_value={'exit_code': 1, 'stdout': noise, 'stderr': stderr}), \
                self.assertRaises(Blocked) as caught:
            devtools.run_check(check, files, self.store, 't')
        self.assertIn('AssertionError', str(caught.exception))
        self.assertIn('test_missing', str(caught.exception))

    def test_python_test_check_schema_and_name_rules(self):
        devtools.validate_check({'kind': 'python_test', 'path': 'test_organizer.py'})
        devtools.validate_check({'kind': 'python_test', 'path': 'pkg/organizer_test.py'})
        self.assertEqual(devtools._python_module('pkg/test_x.py'), 'pkg.test_x')
        with self.assertRaises(Blocked):
            devtools._python_module('test_x.txt')
        for path in ['test_.py', 'tester.py', 'test_organizer.txt', 'test_x.py.exe']:
            with self.subTest(path=path), self.assertRaises(Blocked):
                devtools.validate_check({'kind': 'python_test', 'path': path})

    def test_python_snapshot_gating(self):
        with self.assertRaises(Blocked):
            devtools._snapshot({'app.py': 'print(1)\n'})
        snapshot = devtools._snapshot({'app.py': 'print(1)\n'}, allow_python=True)
        self.assertEqual(snapshot['app.py'], b'print(1)\n')

    def test_python_test_structure_requires_real_unittest(self):
        good = ('import unittest\n'
                'from organizer import organize_files\n'
                'class TestOrganizer(unittest.TestCase):\n'
                '    def test_organizes(self):\n'
                '        self.assertTrue(callable(organize_files))\n')
        modules = devtools._python_test_structure(good, 'test_organizer.py')
        self.assertIn('organizer', modules)
        with self.assertRaises(Blocked):
            devtools._python_test_structure('import os\nprint(os.getcwd())\n', 'test_organizer.py')
        with self.assertRaises(Blocked):
            devtools._python_test_structure('import unittest\nclass Probe:\n    pass\n', 'test_organizer.py')

    def test_python_test_must_import_program(self):
        files = {'organizer.py': 'def organize_files(path):\n    return path\n',
                 'test_organizer.py': 'import unittest\n\nclass TestOrganizer(unittest.TestCase):\n'
                                      '    def test_noop(self):\n        pass\n'}
        modules = devtools._python_test_structure(files['test_organizer.py'], 'test_organizer.py')
        with self.assertRaises(Blocked):
            devtools._python_imports_program(modules, files, 'test_organizer.py')


    def test_korean_paths_survive_snapshot_and_container_command(self):
        name = '\ubcf4\uace0\uc11c/\uc694\uc57d.md'
        content = '# \ud55c\uae00 \uc694\uc57d\n'
        snapshot = devtools._snapshot({name: content})
        self.assertEqual(snapshot[name], content.encode('utf-8'))
        staging = Path(self.temp.name) / '\ud55c\uae00 \uc791\uc5c5'
        command = devtools._command(
            Path('docker'), staging, 'nexus-check-x', ['/tools/x.js'],
            Path('config'))
        text = ' '.join(command)
        self.assertIn(str(staging / 'project'), text)
        self.assertIn(str(staging / 'tools'), text)
        # The child process receives real Unicode arguments, not an encoded
        # byte string that Windows would split into a wrong path.
        self.assertTrue(all(isinstance(arg, str) for arg in command))


if __name__ == '__main__':
    unittest.main()
