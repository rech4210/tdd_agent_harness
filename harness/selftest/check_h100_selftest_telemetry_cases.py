"""WO-H100: opt-in real selftest telemetry and truthful no-verdict KPI.

Tiny actual child processes and isolated Git roots; no consumer config/model calls.
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
RUNNER = ROOT / 'harness/selftest_runner.py'


class TelemetryCases(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='h100-telemetry-')
        self.base = Path(self.tmp.name).resolve()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.base / 'root'
        self.root.mkdir()
        self.logs = self.base / 'logs'
        self.order = self.base / 'order.txt'

    def make(self, files=None, git=True):
        shutil.copytree(ROOT / 'harness', self.root / 'harness', ignore=shutil.ignore_patterns('__pycache__', 'selftest', 'UPSTREAM'))
        shutil.copytree(ROOT / 'templates/config', self.root / 'config')
        (self.root / 'harness/selftest').mkdir()
        for name, body in (files or {'check_a': 'print("1/1 통과")'}).items():
            code = 'from pathlib import Path\nwith Path(' + json.dumps(str(self.order)) + ').open("a") as f: f.write(' + repr(name + '\n') + ')\n' + body + '\n'
            (self.root / 'harness/selftest' / (name + '.py')).write_text(code, encoding='utf-8')
        (self.root / '.gitignore').write_text('/reports/\n', encoding='utf-8')
        if git:
            for args in [('init', '-q', '-b', 'main'), ('config', 'core.autocrlf', 'false'), ('add', '.'), ('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'synthetic')]:
                subprocess.run(['git', *args], cwd=self.root, check=True, capture_output=True)

    def run_suite(self, *args, parallel=False, cwd=None):
        return subprocess.run([PY, '-B', str(RUNNER), '--root', str(self.root), '--log-dir', str(self.logs), *([] if parallel else ['--sequential']), *args], cwd=cwd, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60)

    def events(self):
        p = self.root / 'reports/events.jsonl'
        return [json.loads(l) for l in p.read_text(encoding='utf-8').splitlines() if l.strip()] if p.is_file() else []

    def own(self):
        return [e for e in self.events() if e.get('kind') == 'selftest_run']

    def telemetry(self):
        path = self.root / 'harness/selftest_telemetry.py'
        self.assertTrue(path.is_file(), 'telemetry module absent on baseline')
        spec = importlib.util.spec_from_file_location('h100_telemetry', path)
        sys.path.insert(0, str(self.root/'harness'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def kpi(self):
        p = subprocess.run([PY, '-B', str(self.root / 'harness/kpi.py')], cwd=self.root, capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.stdout

    def row(self,text):
        section=text.split('## 작업 지시서별',1)[1].split('\n## ',1)[0]
        lines=[l for l in section.splitlines() if l.startswith('|')]
        header=[c.strip() for c in lines[0].strip('|').split('|')]
        cells=next([c.strip() for c in l.strip('|').split('|')] for l in lines[2:] if l.startswith('| WO-H100 |'))
        return dict(zip(header,cells))

    def rows(self,events):
        code='import sys,json; sys.path.insert(0,"harness"); import kpi; print(json.dumps(kpi.selftest_rows(json.loads(sys.stdin.read())),ensure_ascii=False))'
        p=subprocess.run([PY,'-B','-c',code],input=json.dumps(events),cwd=self.root,capture_output=True,text=True,encoding='utf-8',timeout=30)
        self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        return json.loads(p.stdout)

    def heartbeat_body(self):
        return 'import time\nwhile True:\n    with open('+json.dumps(str(self.base/'heartbeat'))+',"a") as f: f.write(".")\n    time.sleep(0.05)'

    def quiet(self):
        path=self.base/'heartbeat'
        self.assertTrue(path.is_file(),'actual child never started heartbeat')
        before=path.read_bytes()
        time.sleep(0.4)
        self.assertEqual(path.read_bytes(),before,'child continued after runner cleanup')


    def test_02_success_real_result(self):
        self.make({'check_a':'import time; time.sleep(0.3); print("1/1 통과")'})
        before=datetime.now(timezone.utc)
        p = self.run_suite('--wo', 'WO-H100')
        after=datetime.now(timezone.utc)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.order.read_text().split(), ['check_a'])
        e, = self.own()
        self.assertEqual((e['planned'], e['executed'], e['exit_code'], e['completed'], e['stopped']), (1, 1, 0, True, False))
        self.assertEqual(e['files'][0]['name'], 'check_a')
        self.assertEqual(e['files'][0]['rc'], 0)
        self.assertEqual(e['files'][0]['status'], 'OK')
        self.assertGreaterEqual(e['seconds'], 0.3)
        start=datetime.fromisoformat(e['started_at'].replace('Z','+00:00')); end=datetime.fromisoformat(e['ended_at'].replace('Z','+00:00'))
        self.assertIsNotNone(start.utcoffset());self.assertIsNotNone(end.utcoffset())
        self.assertLessEqual(before-timedelta(seconds=1),start);self.assertLessEqual(start,end);self.assertLessEqual(end,after+timedelta(seconds=1))
        self.assertLess(abs((end-start).total_seconds()-e['seconds']),2)
        sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=self.root, text=True).strip()
        self.assertEqual(e['head'], sha)
        self.assertFalse(any(x.get('kind') in ('gate_run', 'model_usage') for x in self.events()))

    def test_03_failure_is_not_verdict(self):
        self.make({'check_a': 'raise SystemExit(3)', 'check_b': 'print("1/1 통과")'})
        p = self.run_suite('--wo', 'WO-H100')
        self.assertEqual(p.returncode, 1)
        e, = self.own()
        self.assertEqual((e['executed'], e['exit_code'], e['completed']), (2, 1, True))
        self.assertEqual([f['status'] for f in e['files']], ['FAIL', 'OK'])




    def test_04_only_does_not_count_old_weights(self):
        self.make({'check_a': 'print("1/1 통과")', 'check_b': 'print("1/1 통과")'})
        self.logs.mkdir()
        (self.logs / 'selftest-times.json').write_text(json.dumps({'files': [{'name': 'check_old', 'seconds': 5, 'rc': 0, 'status': 'OK', 'summary': None}]}), encoding='utf-8')
        p = self.run_suite('--wo', 'WO-H100', '--only', 'check_b')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        e, = self.own()
        self.assertEqual((e['planned'], e['executed']), (1, 1))
        self.assertEqual([f['name'] for f in e['files']], ['check_b'])
        self.assertEqual(self.order.read_text().split(), ['check_b'])


    def test_08_record_failure_is_explicit(self):
        self.make()
        (self.root / 'reports/events.jsonl').mkdir(parents=True)
        p = self.run_suite('--wo', 'WO-H100')
        self.assertEqual(p.returncode, 1)
        self.assertIn('DONE 1/1', p.stdout)
        self.assertIn('계측', p.stdout + p.stderr)
        self.assertIn('계측 기록 실패:',p.stdout+p.stderr)
        self.assertIn('events.jsonl',p.stdout+p.stderr)
        self.assertTrue((self.logs / 'selftest-times.json').is_file())
        self.assertEqual(self.order.read_text().split(), ['check_a'])
        data=json.loads((self.logs/'selftest-times.json').read_text(encoding='utf-8'))
        result=next(f for f in data['files'] if f['name']=='check_a')
        self.assertEqual((result['status'],result['rc']),('OK',0))


    def test_07_invalid_id_and_non_git_before_launch(self):
        self.make(git=False)
        for args in [('--wo', 'not-valid'), ('--wo', ''), ('--wo', 'WO-H100')]:
            p = self.run_suite(*args)
            self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
            self.assertFalse(self.order.exists())
            self.assertEqual(self.events(), [])
            self.assertFalse((self.root/'reports').exists())


    def test_09_record_schema_and_preservation(self):
        self.make()
        p = self.run_suite('--wo', 'WO-H100')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        event, = self.own()
        api = self.telemetry()
        path = self.root / 'reports/events.jsonl'
        original = path.read_bytes()
        self.assertFalse(api.record(self.root, copy.deepcopy(event)))
        mutations = [('schema', True), ('schema', 2), ('planned', True), ('planned', '1'), ('planned', 0), ('executed', -1), ('executed', 2), ('seconds', True), ('seconds', -1), ('seconds', float('nan')), ('seconds', float('inf')), ('completed', 1), ('stopped', 0), ('exit_code', True), ('exit_code', 3), ('head', 'A' * 40), ('head', 'abc'), ('wo', '../escape'), ('run_id', ''), ('run_id','a/b'), ('run_id','x\n'), ('run_id',1), ('run_id',None), ('run_id','x'*129), ('started_at', '2026-10-31T00:00:00'), ('ended_at', 'broken'), ('files', {}), ('files', [event['files'][0], event['files'][0]])]
        for index, (field, value) in enumerate(mutations):
            with self.subTest(field=field, value=repr(value)):
                broken = copy.deepcopy(event)
                broken['run_id'] = 'mutation_' + str(index)
                broken[field] = value
                with self.assertRaises(ValueError):
                    api.record(self.root, broken)
                self.assertEqual(path.read_bytes(), original)
        for field in ['head', 'files', 'executed']:
            broken = copy.deepcopy(event); broken['run_id'] = 'missing_' + field; del broken[field]
            with self.assertRaises(ValueError):
                api.record(self.root, broken)
            self.assertEqual(path.read_bytes(), original)
        for value in [None, [], True]:
            with self.assertRaises(ValueError):
                api.record(self.root, value)
            self.assertEqual(path.read_bytes(), original)
        for field, value in [('seconds', True), ('seconds', -1), ('rc', True), ('status', 'UNKNOWN'), ('name', '../escape'), ('summary', [])]:
            broken=copy.deepcopy(event); broken['run_id']='file_mutation'; broken['files'][0][field]=value
            with self.assertRaises(ValueError): api.record(self.root, broken)
            self.assertEqual(path.read_bytes(), original)
        duplicate=copy.deepcopy(event); duplicate.update(run_id='duplicate_files', planned=2, executed=2, files=[event['files'][0], event['files'][0]])
        with self.assertRaises(ValueError): api.record(self.root, duplicate)
        self.assertEqual(path.read_bytes(), original)
        conflict=copy.deepcopy(event); conflict['seconds']+=1
        with self.assertRaises(ValueError): api.record(self.root, conflict)
        self.assertEqual(path.read_bytes(), original)
        fresh=copy.deepcopy(event); fresh['run_id']='new_valid_run'
        self.assertTrue(api.record(self.root, fresh))
        self.assertEqual(len(self.own()), 2)
        self.assertTrue(path.read_bytes().startswith(original),'success rewrote old records')
        for change in ['fail_rc_zero','ok_rc_one','fail_exit_zero','stopped_exit_zero','incomplete_complete','overplanned','complete_and_stopped']:
            e=copy.deepcopy(event);e['run_id']=change
            if change=='fail_rc_zero':e.update(exit_code=1);e['files'][0].update(status='FAIL',rc=0)
            elif change=='ok_rc_one':e['files'][0]['rc']=1
            elif change=='fail_exit_zero':e['files'][0].update(status='FAIL',rc=3)
            elif change=='stopped_exit_zero':e.update(stopped=True,completed=False)
            elif change=='incomplete_complete':e['planned']=2
            elif change=='overplanned':e.update(executed=2,files=[event['files'][0],{**event['files'][0],'name':'check_b'}])
            else:e['stopped']=True
            before=path.read_bytes()
            with self.assertRaises(ValueError):api.record(self.root,e)
            self.assertEqual(path.read_bytes(),before)
        old=' { "kind" : "human_note", "wo":"WO-H100", "note":"원문  보존" }'.encode('utf-8')
        path.write_bytes(old)
        fresh['run_id']='append_without_newline'
        self.assertTrue(api.record(self.root,fresh))
        self.assertTrue(path.read_bytes().startswith(old))
        self.assertEqual(len(self.events()),2)
        invalid=copy.deepcopy(event);invalid.update(run_id='bad',schema=2)
        old=(json.dumps(invalid)+'\n').encode('utf-8');path.write_bytes(old)
        with self.assertRaises(ValueError):api.record(self.root,invalid)
        self.assertEqual(path.read_bytes(),old)









    def test_24_worktree_own_sha_and_parent_bytes(self):
        self.make();parent=self.root;linked=self.base/'different-head'
        parent_head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=parent,text=True).strip()
        subprocess.run(['git','worktree','add','--quiet','--detach',str(linked),'HEAD'],cwd=parent,check=True,capture_output=True)
        subprocess.run(['git','-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','--allow-empty','-qm','linked own commit'],cwd=linked,check=True,capture_output=True)
        linked_head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=linked,text=True).strip()
        self.assertNotEqual(linked_head,parent_head)
        events=parent/'reports/events.jsonl';events.parent.mkdir();events.write_bytes(b'{"kind":"fixture_seed"}')
        before=events.read_bytes();self.root=linked
        p=self.run_suite('--wo','WO-H100')
        self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        e,=self.own();self.assertEqual(e['head'],linked_head)
        self.assertEqual(events.read_bytes(),before)
        self.assertEqual(subprocess.check_output(['git','rev-parse','HEAD'],cwd=parent,text=True).strip(),parent_head)


    def test_20_root_must_be_its_own_git_toplevel(self):
        self.make()
        parent=self.root
        nested=parent/'nested'
        (nested/'harness/selftest').mkdir(parents=True)
        (nested/'harness/selftest/check_nested.py').write_text('from pathlib import Path\nPath('+json.dumps(str(self.order))+').write_text("ran")\n',encoding='utf-8')
        self.root=nested
        p=self.run_suite('--wo','WO-H100')
        self.assertEqual(p.returncode,2,p.stdout+p.stderr)
        self.assertFalse(self.order.exists(),'non-root folder ran children using ancestor Git identity')
        self.assertFalse((nested/'reports').exists())
        self.assertFalse((parent/'reports').exists())
        self.assertFalse(self.logs.exists(),'rejected root wrote execution logs')


    def test_25_empty_git_marker_does_not_create_identity(self):
        self.make();parent=self.root;nested=parent/'nested'
        (nested/'harness/selftest').mkdir(parents=True);(nested/'.git').mkdir()
        (nested/'harness/selftest/check_nested.py').write_text('from pathlib import Path\nPath('+json.dumps(str(self.order))+').write_text("ran")\n',encoding='utf-8')
        top=subprocess.check_output(['git','rev-parse','--show-toplevel'],cwd=nested,text=True).strip()
        self.assertEqual(Path(top).resolve(),parent.resolve())
        events=parent/'reports/events.jsonl';events.parent.mkdir();events.write_bytes(b'{"kind":"fixture_seed"}')
        before=events.read_bytes();self.root=nested
        p=self.run_suite('--wo','WO-H100')
        self.assertEqual(p.returncode,2,p.stdout+p.stderr)
        self.assertFalse(self.order.exists());self.assertFalse(self.logs.exists())
        self.assertFalse((nested/'reports').exists());self.assertEqual(events.read_bytes(),before)


    def test_26_independent_nested_repository_is_supported(self):
        self.make();parent=self.root
        parent_head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=parent,text=True).strip()
        events=parent/'reports/events.jsonl';events.parent.mkdir();events.write_bytes(b'{"kind":"fixture_seed"}')
        before=events.read_bytes();self.root=parent/'nested';self.root.mkdir();self.make()
        subprocess.run(['git','-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','--allow-empty','-qm','nested own commit'],cwd=self.root,check=True,capture_output=True)
        own_head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=self.root,text=True).strip()
        self.assertNotEqual(own_head,parent_head)
        p=self.run_suite('--wo','WO-H100')
        self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        e,=self.own();self.assertEqual(e['head'],own_head)
        self.assertEqual(events.read_bytes(),before)

    def _selected_decoder_call(self, encoding, env):
        # Actual Git UTF-8 path bytes and children; process-local decoder only.
        # Snapshot after test setup, before runner, to catch runner env changes.
        code=('import locale,os,runpy,sys\n'
              'locale.getencoding=lambda:'+repr(encoding)+'\n'
              'before=dict(os.environ)\nsys.argv=sys.argv[1:]\nstatus=0\n'
              'try: runpy.run_path(sys.argv[0],run_name="__main__")\n'
              'except SystemExit as ex: status=ex.code\n'
              'if dict(os.environ)!=before: raise SystemExit("runner changed process environment")\n'
              'raise SystemExit(status)\n')
        return subprocess.run([PY,'-B','-X','utf8=0','-c',code,str(RUNNER),'--root',str(self.root),'--log-dir',str(self.logs),'--sequential','--wo','WO-H100'],env=env,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=60)


    def test_18_aggregate_valid_invalid_and_conflict(self):
        self.make();p=self.run_suite('--wo','WO-H100');self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        good,=self.own();events=[]
        for name,sec in [('success',1.0),('failure',2.0),('stopped',3.0),('timeout',4.0)]:
            e=copy.deepcopy(good);e.update(run_id=name,seconds=sec)
            if name=='failure':e.update(exit_code=1);e['files'][0].update(status='FAIL',rc=3)
            if name=='stopped':e.update(exit_code=1,planned=2,completed=False,stopped=True);e['files'][0].update(status='KILLED',rc=1)
            if name=='timeout':e.update(exit_code=1);e['files'][0].update(status='TIMEOUT',rc=1)
            events.append(e)
        row,=self.rows(events+[copy.deepcopy(events[0])])
        self.assertEqual((row['실행 수'],row['성공'],row['실패'],row['중단'],row['실행 시간(초)']),(4,1,2,1,10.0))
        invalid=[]
        for i,(key,value) in enumerate([('seconds',True),('seconds',float('nan')),('executed',5)]):
            e=copy.deepcopy(good);e.update(run_id='invalid_'+str(i));e[key]=value;invalid.append(e)
        conflict=copy.deepcopy(events[0]);conflict['seconds']=9
        row,=self.rows(events+invalid+[conflict])
        self.assertEqual((row['실행 수'],row['성공'],row['실패'],row['중단'],row['실행 시간(초)']),(3,0,2,1,9.0))
        (self.root/'reports/events.jsonl').write_text(''.join(json.dumps(e)+'\n' for e in events+invalid+[conflict]),encoding='utf-8')
        self.assertIn('제외',self.kpi())

    def test_19_start_sha_and_nonverdict_gate(self):
        body='import subprocess\nsubprocess.run(["git","-c","user.name=Fixture","-c","user.email=fixture@example.invalid","commit","--allow-empty","-qm","during fixture"],check=True)'
        self.make({'check_a':body});before=subprocess.check_output(['git','rev-parse','HEAD'],cwd=self.root,text=True).strip()
        p=self.run_suite('--wo','WO-H100');self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        e,=self.own();after=subprocess.check_output(['git','rev-parse','HEAD'],cwd=self.root,text=True).strip()
        self.assertNotEqual(before,after);self.assertEqual(e['head'],before)
        reviewer={'wo':'WO-H100','kind':'gate_run','role':'reviewer','passed':False,'seconds':0.0,'ts':'2026-10-31T00:00:00Z'}
        (self.root/'reports/events.jsonl').write_text(json.dumps(reviewer)+'\n',encoding='utf-8')
        self.assertEqual(self.row(self.kpi())['전체 통과까지 실행 수'],'미판정')








    def _selected_decoder_call(self, encoding, env):
        # Actual Git UTF-8 path bytes and children; process-local decoder only.
        # Snapshot after test setup, before runner, to catch runner env changes.
        code=('import locale,os,runpy,sys\n'
              'locale.getencoding=lambda:'+repr(encoding)+'\n'
              'before=dict(os.environ)\nsys.argv=sys.argv[1:]\nstatus=0\n'
              'try: runpy.run_path(sys.argv[0],run_name="__main__")\n'
              'except SystemExit as ex: status=ex.code\n'
              'if dict(os.environ)!=before: raise SystemExit("runner changed process environment")\n'
              'raise SystemExit(status)\n')
        return subprocess.run([PY,'-B','-X','utf8=0','-c',code,str(RUNNER),'--root',str(self.root),'--log-dir',str(self.logs),'--sequential','--wo','WO-H100'],env=env,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=60)







class LaneWoAutofillCases(unittest.TestCase):
    """WO-H150 B2: --wo 없이 lane 브랜치에서 WO 자동 채움 (SPEC-h150 §2, test_b2_1 ~ test_b2_5)."""
    setUp = TelemetryCases.setUp
    make = TelemetryCases.make
    run_suite = TelemetryCases.run_suite
    events = TelemetryCases.events
    own = TelemetryCases.own

    def branch(self, name):
        subprocess.run(['git', 'checkout', '-q', '-b', name], cwd=self.root, check=True, capture_output=True)

    def test_b2_1_lane_branch_fills_wo(self):
        self.make()
        self.branch('lane-claude9/h321-x')
        p = self.run_suite()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        own = self.own()
        self.assertEqual(len(own), 1, p.stderr)
        self.assertEqual(own[0]['wo'], 'WO-H321')
        self.assertIn('WO 자동 채움', p.stderr)

    def test_b2_2_main_branch_skips_with_notice(self):
        self.make()
        p = self.run_suite()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.events(), [])
        self.assertFalse((self.root / 'reports').exists())
        self.assertIn('계측 생략', p.stderr)


    def test_b2_4_explicit_wo_wins(self):
        self.make()
        self.branch('lane-claude9/h321-x')
        p = self.run_suite('--wo', 'WO-H100')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        own = self.own()
        self.assertEqual(len(own), 1)
        self.assertEqual(own[0]['wo'], 'WO-H100')
        self.assertNotIn('WO 자동 채움', p.stderr)







if __name__ == '__main__':
    unittest.main(verbosity=2)
