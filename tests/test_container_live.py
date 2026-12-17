import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from nexus.state import Store, Blocked
from nexus.devtools import run_check


@unittest.skipUnless(os.environ.get('NEXUS_CONTAINER_TESTS') == '1', 'explicit local Docker integration')
class ContainerLiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name) / 'state')
        self.addCleanup(self.store.close)

    def test_real_tests_and_isolation(self):
        code = '''import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
test('addition',()=>assert.equal(2+3,5));
test('mount is read only',()=>assert.throws(()=>fs.writeFileSync('/project/forbidden.txt','x')));
test('host secrets unavailable',()=>{assert.equal(process.env.NVIDIA_API_KEY,undefined);assert.equal(fs.existsSync('/var/run/docker.sock'),false);assert.equal(fs.existsSync('/control/state.db'),false)});
'''
        value = run_check({'kind': 'node_test', 'path': 'safe.test.mjs'}, {'safe.test.mjs': code}, self.store, 'live')
        self.assertEqual(value['tests'], 3)
        self.assertEqual(value['failed'], 0)

    def test_team_tests_must_execute_a_function_in_the_actual_developer_file(self):
        check = {'kind': 'node_test', 'path': 'suite.test.mjs'}
        files = {'math.mjs': 'export const add = (a, b) => a+b;'}
        prelude = "import test from 'node:test';import assert from 'node:assert/strict';"
        # A real passing node:test + a real import still prove nothing about the copied function.
        files[check['path']] = prelude + "import './math.mjs';const add=(a,b)=>a+b;test('sum',()=>assert.equal(add(2,3),5));"
        with self.assertRaisesRegex(Blocked, 'Container development check failed:.*math.mjs'):
            run_check(check, files, self.store, 'live', covered_modules=['math.mjs'])
        files[check['path']] = prelude + "import {add} from './math.mjs';test('sum',()=>assert.equal(add(2,3),5));"
        result = run_check(check, files, self.store, 'live', covered_modules=['math.mjs'])
        self.assertGreaterEqual(result['executed_functions']['math.mjs'], 1)

    def test_fake_success_and_failing_test_are_rejected(self):
        for code in ['process.exit(0)', "console.error('NEXUS_TEST_RESULT {\"tests\":2,\"failed\":0}')",
                     "import test from 'node:test';import assert from 'node:assert/strict';test('fail',()=>assert.equal(1,2))"]:
            with self.subTest(code=code), self.assertRaises(Blocked):
                run_check({'kind': 'node_test', 'path': 'bad.mjs'}, {'bad.mjs': code}, self.store, 'bad')
        code="import test from 'node:test';import assert from 'node:assert/strict';test('first cause',()=>assert.fail('semantic failure'));console.log('padding\\n'.repeat(1000));"
        with self.assertRaises(Blocked) as raised:
            run_check({'kind':'node_test','path':'bad.mjs'},{'bad.mjs':code},self.store,'summary')
        self.assertIn('semantic failure',str(raised.exception)[:1800])

    def test_stop_during_running_container(self):
        timer = threading.Timer(2, lambda: (self.store.root / 'STOP').touch())
        timer.start()
        try:
            with self.assertRaisesRegex(Blocked, '긴급 중단'):
                run_check({'kind': 'node_test', 'path': 'wait.mjs'},
                          {'wait.mjs': "import test from 'node:test';test('wait',async()=>new Promise(r=>setTimeout(r,50000)));"}, self.store, 'stop')
        finally: timer.join()

    def test_browser_runs_script_and_checks_rendered_dom(self):
        files = {'index.html': '<!doctype html><html><body><p id="result">WAIT</p><script src="app.js"></script></body></html>',
                 'app.js': "document.getElementById('result').textContent='NEXUS_BROWSER_READY';"}
        value = run_check({'kind': 'browser_text', 'path': 'index.html', 'expected': 'NEXUS_BROWSER_READY'}, files, self.store, 'browser')
        self.assertTrue(value['passed'])
        self.assertIn('NEXUS_BROWSER_READY', value['stdout'])

    def test_browser_title_does_not_hide_runtime_failure(self):
        files={'index.html':'<h1>NEXUS AI</h1><script src="broken.mjs" type="module"></script>',
               'broken.mjs':"throw new Error('mount failed');"}
        with self.assertRaisesRegex(Blocked,'mount failed'):
            run_check({'kind':'browser_text','path':'index.html','expected':'NEXUS AI'},files,self.store,'broken-browser')

    def test_module_load_failure_feedback_keeps_the_actual_cause(self):
        with self.assertRaisesRegex(Blocked,'ERR_MODULE_NOT_FOUND|Cannot find module'):
            run_check({'kind':'node_test','path':'missing.test.mjs'},
                      {'missing.test.mjs':"import './missing.mjs';"},self.store,'missing-module')
