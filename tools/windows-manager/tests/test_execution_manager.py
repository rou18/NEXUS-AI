"""Exercise the real Windows launcher with an isolated state DB and harmless services."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
POWERSHELL = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"

# These replace only the service adapters in a private fixture installation.
# All process creation, owner checks, recovery gates, journaling and dispatch remain real.
ADAPTER = r"""
function Get-NexusCatalog($Root) {
    foreach ($id in @('base','chat','api','broken','other','denied','manual')) {
        $deps=@()
        if($id -eq 'other') {$deps=@('broken')}
        [pscustomobject]@{Id=$id;Dependencies=$deps;Interactive=$false;ManualOnly=($id -eq 'manual');
          Modes=@('Unattended');TimeoutSeconds=3}
    }
}
function Get-NexusProbe($Service,$Root) {
    $status='Stopped'; $idNum=0
    if($Service.Id -eq 'denied') {$status='AuthRequired'}
    if($Service.Id -eq 'broken' -and !(Test-Path "$Root/fixed")) {$status='Unavailable'}
    $stamp=Join-Path $Root ($Service.Id+'.pid')
    if(Test-Path $stamp) {
        $idNum=[int](Get-Content $stamp -Raw)
        if(Get-Process -Id $idNum -ErrorAction SilentlyContinue) {$status='Ready'}
    }
    [pscustomobject]@{State=$status;Pid=$idNum;Port=0;Detail=$status}
}
function Get-NexusLaunch($Service,$Root) {
    if($Service.Id -in @('manual','denied')) { throw 'Unexpected launch' }
    $arguments=@('-I','-B',(Join-Path $Root 'worker.py'),$Service.Id)
    [pscustomobject]@{Exe=(Get-NexusPython);Args=$arguments;Visible=$false}
}
"""

@unittest.skipUnless(os.name=="nt","Windows launcher")
class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix="nexus manager ")
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        shutil.copytree(PACKAGE/'manager', self.root/'manager')
        shutil.copy(PACKAGE/'NEXUS-Manager.ps1',self.root)
        (self.root/'manager/Services.ps1').write_text(ADAPTER,encoding='utf-8-sig')
        (self.root/'config').mkdir()
        (self.root/'config/desktop.example.json').write_text('{"mode":"local"}')
        (self.root/'nexus').mkdir()
        (self.root/'nexus/launcher.py').touch()
        self.state=self.root/'.nexus'
        self.state.mkdir()
        with closing(sqlite3.connect(self.state/'state.db')) as db, db:
            db.executescript("""
            create table tasks(id text primary key,data text);
            create table approvals(id text,task text,hash text,action text,expires real,used int);
            create table checkpoints(task text,path text,before blob,after text);
            create table events(seq integer,task text,kind text,data text);
            create table api_jobs(id integer,task text,status text,operation text);
            """)
        (self.root/'worker.py').write_text(
            'import os,sys,time,pathlib\n'
            'assert "GH_TOKEN" not in os.environ\n'
            'pathlib.Path(sys.argv[1]+".pid").write_text(str(os.getpid()))\n'
            'time.sleep(80)\n')
        self.addCleanup(self.cleanup_workers)

    def call(self,action,*args,expect=0):
        command=[str(POWERSHELL),'-NoProfile','-ExecutionPolicy','RemoteSigned','-File',
                 str(self.root/'NEXUS-Manager.ps1'),'-Action',action,'-Mode','Unattended','-Json',*args]
        # Windows descendants may inherit redirected standard handles. Waiting
        # for EOF on a PIPE can then outlive the manager itself. File-backed
        # capture waits for the manager process, not the lifetime of its services.
        with tempfile.TemporaryFile(mode='w+b') as stdout, tempfile.TemporaryFile(mode='w+b') as stderr:
            p=subprocess.run(command,stdout=stdout,stderr=stderr,timeout=90,
                             env={**os.environ,'GH_TOKEN':'test-dummy'})
            stdout.seek(0)
            stderr.seek(0)
            out=stdout.read().decode('utf-8',errors='replace')
            err=stderr.read().decode('utf-8',errors='replace')
        self.assertEqual(p.returncode,expect,(out[-2500:],err[-1000:]))
        return json.loads(out)

    def cleanup_workers(self):
        # Only the known test-owned processes from this registry can be stopped.
        if (self.state/'execution-manager/owned.json').exists():
            self.call('Stop')

    def test_duplicate_partial_failure_repair_stop_and_approval(self):
        first=self.call('Start',expect=2)
        outcomes={s['Id']:s['Outcome'] for s in first['Services']}
        self.assertEqual(outcomes['base'],'Started')
        self.assertEqual(outcomes['denied'],'NotStarted')
        self.assertEqual(outcomes['other'],'DependencyBlocked')
        self.assertEqual(outcomes['broken'],'NotStarted')
        self.assertEqual(outcomes['manual'],'Manual')
        pid=(self.root/'base.pid').read_text()
        self.assertEqual(self.call('Start','-Service','base')['Services'][0]['Outcome'],'AlreadyReady')
        self.assertEqual((self.root/'base.pid').read_text(),pid)
        (self.root/'fixed').touch()
        self.assertEqual(self.call('Repair','-Service','broken')['Services'][0]['Outcome'],'Started')
        self.assertEqual((self.root/'base.pid').read_text(),pid)
        log=next((self.state/'execution-manager').glob('events-*.jsonl')).read_text()
        self.assertNotIn('test-dummy',log)
        self.assertEqual(self.call('Stop','-Service','base')['Services'][0]['Outcome'],'Stopped')

    def test_stop_flag_and_recovery_gates(self):
        (self.state/'STOP').touch()
        result=self.call('Start','-Service','chat',expect=2)
        self.assertEqual(result['Services'][0]['Outcome'],'Held')
        self.assertTrue((self.state/'STOP').exists())
        self.assertFalse((self.root/'chat.pid').exists())
        (self.state/'STOP').unlink()
        with closing(sqlite3.connect(self.state/'state.db')) as db, db:
            db.execute("insert into api_jobs values (1,'test','running','resume')")
        result=self.call('Start','-Service','api',expect=2)
        self.assertEqual(result['Services'][0]['Outcome'],'Held')
        self.assertFalse((self.root/'api.pid').exists())
        with closing(sqlite3.connect(self.state/'state.db')) as db, db:
            self.assertEqual(db.execute('select status from api_jobs').fetchone()[0],'running')

    def test_captured_start_returns_while_service_stays_alive(self):
        result = subprocess.run(
            [str(POWERSHELL), '-NoProfile', '-ExecutionPolicy', 'RemoteSigned', '-File',
             str(self.root/'NEXUS-Manager.ps1'), '-Action', 'Start', '-Service', 'base', '-Json'],
            capture_output=True, check=True, timeout=25)
        self.assertEqual(json.loads(result.stdout)['Services'][0]['Outcome'], 'Started')
        self.assertEqual(self.call('Status', '-Service', 'base')['Services'][0]['Ownership'], 'Managed')

if __name__=='__main__':unittest.main()
