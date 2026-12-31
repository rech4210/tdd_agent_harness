"""WO-H102 private Red: real Git and archive IO; no consumer/default gate change."""
from __future__ import annotations
import base64
import copy
import hashlib
import importlib.util
import json
import io
import os
import re
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT=Path(__file__).resolve().parents[2]
TOOL=ROOT/'scripts/doc_sweep.py'
PY=sys.executable
DEVELOPMENT=(ROOT/'public/export.toml').is_file() and (ROOT/'scripts/export_public.py').is_file()
if not TOOL.is_file() and not DEVELOPMENT:
    print('SKIP development-only doc_sweep unavailable in public export')
    raise SystemExit(0)

def digest(plan):
    body={k:v for k,v in plan.items() if k!='digest'}
    return hashlib.sha256(json.dumps(body,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode('utf-8')).hexdigest()

class SweepCases(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='h102-')
        self.addCleanup(self.temp.cleanup)
        self.base=Path(self.temp.name).resolve();self.root=self.base/'repo';self.root.mkdir()
        self.archive=self.base/'archive'
        self._index_cache={}
        if hasattr(type(self), '_fixture_root'):
            # WO-H200: 사라지는 git 잠금 파일(maintenance.lock 등)을 복사하다 실패하지 않게 *.lock 은 건너뛴다
            shutil.copytree(type(self)._fixture_root, self.root, dirs_exist_ok=True, ignore=shutil.ignore_patterns('*.lock'))
            self.expected_sources={'dev/WO-H10.md','dev/review/evidence/wo-h10/raw.txt','dev/review/evidence/wo-h10/sub/증적.txt','dev/review/evidence/wo-h10/solo/only.txt','briefs/IMPL-H10.md','briefs/IMPL-H10-한글.md'}
            self.closed='dev/review/JUDGE-wo-h10.md'
            self.mod=None
            return
        self.write('.gitattributes',b'* -text\n')
        self.write('.gitignore',b'/.jobs/\n')
        self.write('HARNESS_STATUS.md',b'# WO-H999 active\n')
        self.write('dev/ARCHIVE-INDEX.md','# archive index 한글\r\n'.encode('utf-8'))
        self.write('README.md',b'# Keep\n[closed](dev/WO-H10.md)\n')
        self.write('dev/WO-H10.md','# WO-H10\n- 상태: 완료\n'.encode('utf-8'))
        self.write('dev/review/JUDGE-wo-h10.md',b'# WO-H10 accepted\n[work](../WO-H10.md)\n')
        self.write('dev/review/evidence/wo-h10/.gitattributes',b'* -text\n')
        self.write('dev/review/evidence/wo-h10/raw.txt',b'raw\x00\xef\xbb\xbf\r\n  \r\n')
        self.write('dev/review/evidence/wo-h10/sub/증적.txt','nested 한글\r\n'.encode('utf-8'))
        self.write('dev/review/evidence/wo-h10/solo/only.txt',b'only source in directory\n')
        self.write('dev/review/evidence/wo-h10/sub/.gitattributes',b'* -text\n')
        self.write('dev/review/evidence/wo-h10/.gitignore',b'ignored.tmp\n')
        self.write('briefs/IMPL-H10.md',b'# exact owner\n')
        self.write('briefs/IMPL-H10-한글.md',b'# owner suffix\n')
        self.write('briefs/IMPL-H100.md',b'# other owner\n')
        self.git('init','-q','-b','main')
        # WO-H200: 사례 저장소에서만 자동 정리를 끈다(전역 설정은 건드리지 않음) — 커밋 뒤 백그라운드 maintenance 경합
        self.git('config','gc.auto','0');self.git('config','maintenance.auto','false')
        self.git('add','.');self.commit('fixture')
        self.write('Instruction.md',b'opaque user data\xff\x00')
        self.write('dev/review/evidence/wo-h10/user-note.bin',b'opaque sibling\x00')
        self.write('dev/review/evidence/wo-h10/ignored.tmp',b'ignored opaque\xff')
        self.write('briefs/IMPL-H10-draft.md',b'untracked draft')
        fixture=tempfile.TemporaryDirectory(prefix='h102-base-')
        type(self).addClassCleanup(fixture.cleanup)
        type(self)._fixture_root=Path(fixture.name)/'repo'
        shutil.copytree(self.root, type(self)._fixture_root, ignore=shutil.ignore_patterns('*.lock'))
        self.expected_sources={'dev/WO-H10.md','dev/review/evidence/wo-h10/raw.txt','dev/review/evidence/wo-h10/sub/증적.txt','dev/review/evidence/wo-h10/solo/only.txt','briefs/IMPL-H10.md','briefs/IMPL-H10-한글.md'}
        self.closed='dev/review/JUDGE-wo-h10.md'
        self.mod=None

    def write(self,path,data):
        p=self.root/path;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(data)

    def git(self,*args):
        p=subprocess.run(['git',*args],cwd=self.root,capture_output=True,check=True)
        return p.stdout

    def commit(self,message):
        self.git('-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm',message)

    def api(self):
        self.assertTrue(TOOL.is_file(),'doc_sweep tool is not implemented')
        if self.mod is None:
            spec=importlib.util.spec_from_file_location('h102_doc_sweep',TOOL)
            self.mod=importlib.util.module_from_spec(spec);sys.modules[spec.name]=self.mod;spec.loader.exec_module(self.mod)
        return self.mod

    def plan(self):return self.api().plan_archive(self.root,'WO-H10',self.closed,self.archive)

    def snapshot(self):
        status=self.git('status','--porcelain=v2','--branch','-z')
        head=next(part[len(b'# branch.oid '):] for part in status.split(b'\0') if part.startswith(b'# branch.oid '))+b'\n'
        index_bytes=(self.root/'.git/index').read_bytes()
        if index_bytes not in self._index_cache:
            self._index_cache[index_bytes]=self.git('ls-files','--stage','-z')
        return {'head':head,'index':self._index_cache[index_bytes],'status':status,'files':{p.relative_to(self.root).as_posix():p.read_bytes() for p in self.root.rglob('*') if p.is_file() and '.git' not in p.relative_to(self.root).parts and '.jobs' not in p.relative_to(self.root).parts}}

    def cli(self,*args):
        return subprocess.run([PY,'-B',str(TOOL),*args],capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=45)


    def test_03_apply_real_archive_links_ledger_and_git_preservation(self):
        before=self.snapshot();p=self.plan();result=self.api().apply_plan(self.root,p,p['digest'])
        self.assertEqual(result['status'],'complete');self.assertFalse(result['already_applied'])
        where=Path(result['archive_dir']);self.assertTrue(where.resolve().is_relative_to(self.archive.resolve()))
        self.assertEqual(where.parent.resolve(),self.archive.resolve());self.assertNotEqual(where.resolve(),self.archive.resolve())
        self.assertEqual(result['plan_digest'],p['digest']);self.assertTrue((where/'MANIFEST.json').is_file())
        for s in p['sources']:
            self.assertFalse((self.root/s['path']).exists());self.assertEqual((where/s['path']).read_bytes(),before['files'][s['path']])
        ledger=(self.root/'dev/ARCHIVE-INDEX.md').read_bytes();self.assertTrue(ledger.startswith(before['files']['dev/ARCHIVE-INDEX.md']))
        self.assertIn(b'doc-sweep-',ledger)
        manifest=(where/'MANIFEST.json').read_text(encoding='utf-8')
        for value in [p['head'],p['main_head'],p['digest']]+[s['sha256'] for s in p['sources']]:self.assertIn(value,manifest)
        backups={hashlib.sha256(f.read_bytes()).hexdigest() for f in where.rglob('*') if f.is_file()}
        for c in p['rewrites']+[p['ledger']]:self.assertIn(c['before_sha256'],backups)
        entries=re.findall(rb'<a id="(doc-sweep-[^"]+)"></a>\r?\n([^\n]+)',ledger)
        self.assertEqual(len(entries),len(p['sources']));self.assertEqual(len({a for a,_ in entries}),len(entries))
        for source in p['sources']:
            rows=[(a,row) for a,row in entries if source['path'].encode() in row]
            self.assertEqual(len(rows),1);anchor,row=rows[0];self.assertIn(source['sha256'].encode(),row);self.assertIn((where/source['path']).as_posix().encode(),row)
            if source['path']=='dev/WO-H10.md':
                self.assertEqual((self.root/'README.md').read_bytes(),b'# Keep\n[closed](dev/ARCHIVE-INDEX.md#'+anchor+b')\n')
                self.assertEqual((self.root/self.closed).read_bytes(),b'# WO-H10 accepted\n[work](../ARCHIVE-INDEX.md#'+anchor+b')\n')
        for change in p['rewrites']:
            data=(self.root/change['path']).read_bytes();self.assertEqual(data,base64.b64decode(change['after_b64']));self.assertEqual(hashlib.sha256(data).hexdigest(),change['after_sha256'])
        readme=(self.root/'README.md').read_text(encoding='utf-8');self.assertIn('ARCHIVE-INDEX.md#',readme);self.assertTrue(readme.startswith('# Keep\n[closed]('))
        self.assertTrue((self.root/self.closed).exists());self.assertTrue((self.root/'dev/review/evidence/wo-h10/.gitattributes').exists())
        self.assertEqual((self.root/'Instruction.md').read_bytes(),before['files']['Instruction.md']);self.assertEqual((self.root/'dev/review/evidence/wo-h10/user-note.bin').read_bytes(),b'opaque sibling\x00')
        self.assertEqual(self.git('rev-parse','HEAD'),before['head']);self.assertEqual(self.git('ls-files','--stage','-z'),before['index'])
        self.assertFalse((self.root/'.jobs/doc-sweep/apply.lock').exists())
        solo=self.root/'dev/review/evidence/wo-h10/solo';self.assertTrue(solo.is_dir());self.assertEqual(list(solo.iterdir()),[])
        for path in ['dev/review/evidence/wo-h10/.gitignore','dev/review/evidence/wo-h10/sub/.gitattributes','dev/review/evidence/wo-h10/ignored.tmp','briefs/IMPL-H10-draft.md']:
            self.assertEqual((self.root/path).read_bytes(),before['files'][path])

    def test_04_apply_retry_is_noop_and_conflict_is_rejected(self):
        p=self.plan();first=self.api().apply_plan(self.root,p,p['digest']);before=self.snapshot()
        archive_before={f.relative_to(self.archive).as_posix():f.read_bytes() for f in self.archive.rglob('*') if f.is_file()}
        again=self.api().apply_plan(self.root,copy.deepcopy(p),p['digest'])
        self.assertTrue(again['already_applied']);self.assertEqual(again['archive_dir'],first['archive_dir']);self.assertEqual(self.snapshot(),before)
        self.assertEqual({f.relative_to(self.archive).as_posix():f.read_bytes() for f in self.archive.rglob('*') if f.is_file()},archive_before)
        self.write('README.md',b'foreign change')
        before=self.snapshot()
        with self.assertRaises(ValueError):self.api().apply_plan(self.root,p,p['digest'])
        self.assertEqual(self.snapshot(),before)

    def test_05_stale_head_preserves_everything(self):
        p=self.plan();self.git('-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','--allow-empty','-qm','new head');before=self.snapshot()
        with self.assertRaises(ValueError):self.api().apply_plan(self.root,p,p['digest'])
        self.assertEqual(self.snapshot(),before);self.assertFalse(self.archive.exists())


    def test_07_nonmerged_and_current_work_are_blocked(self):
        self.git('switch','-qc','feature');self.write('dev/WO-H10.md',b'new unmerged version');self.git('add','dev/WO-H10.md');self.commit('feature')
        p=self.plan();self.assertTrue(p['blockers']);before=self.snapshot()
        with self.assertRaises(ValueError):self.api().apply_plan(self.root,p,p['digest'])
        self.assertEqual(self.snapshot(),before);self.assertFalse(self.archive.exists())
        self.git('switch','-q','main');self.write('HARNESS_STATUS.md',b'# WO-H10 current\n');self.git('add','HARNESS_STATUS.md');self.commit('current owner')
        p=self.plan();self.assertTrue(p['blockers'])


    def test_11_partial_remove_failure_rolls_back(self):
        m=self.api();p=self.plan();before=self.snapshot();original=m._unlink_file;removed=[]
        def fail(path):
            if len(removed)==1:raise OSError('injected remove failure')
            original(path);removed.append(Path(path));self.assertFalse(Path(path).exists())
        with mock.patch.object(m,'_unlink_file',fail):
            with self.assertRaises(ValueError):m.apply_plan(self.root,p,p['digest'])
        self.assertEqual(len(removed),1);self.assertEqual(self.snapshot(),before)
        self.assertFalse((self.root/'.jobs/doc-sweep/apply.lock').exists())


    def test_52_pd1_f2_loss_reproduction_stops_with_missing_ids(self):
        # PD1 F2 유실 재현 사례 (수용 기준, B6 + FX1 정본 독립 강조 문단 포함)
        before_plan = (
            "# 강화 계획 v1.18\n\n"
            "## 8.1 일감 목록\n\n"
            "| ID | 일감 | 의존 |\n"
            "|:---|:---|:---|\n"
            "| F1 | 수렴 생략 규칙 | B2 |\n"
            "| F2 | T1 시범(다음 T1 한 건): 경계 사례 설계 | G1 |\n"
            "| F3 ✅ | 패스트트랙 | C3 |\n\n"
            "**F2 T1 시범 (다음 T1 일감 때, 독립 일감 아님, R1-02 복원).**\n"
            "- 사실 및 조건: ① 경계 사례 설계를 구현 1회차 전에 수행한다.\n"
        )
        # 이동 후: F1은 보관 파일에 들어갔지만, F2는 활성 및 보관 문서 어디에도 없음
        after_active_plan = (
            "# 강화 계획 v1.19\n\n"
            "## 8.1 일감 목록\n\n"
            "| 순위 | 일감 |\n"
            "|:---|:---|\n"
            "| 1 | B1 소비 설정 |\n"
        )
        after_done_plan = (
            "# 완료 보관 계획\n\n"
            "| ID | 일감 |\n"
            "|:---|:---|\n"
            "| F1 | 수렴 생략 규칙 |\n"
            "| F3 | 패스트트랙 |\n"
        )
        p_before = self.root / "dev" / "PLAN-before.md"
        p_active = self.root / "dev" / "PLAN-active.md"
        p_done = self.root / "dev" / "PLAN-done.md"
        p_before.write_text(before_plan, encoding="utf-8")
        p_active.write_text(after_active_plan, encoding="utf-8")
        p_done.write_text(after_done_plan, encoding="utf-8")

        m = self.api()
        self.assertEqual(m.extract_uncompleted_requirement_ids(before_plan), {"F1", "F2"})
        self.assertEqual(m.extract_all_requirement_ids(before_plan), {"F1", "F2", "F3"})

        # CLI 실행: doc_sweep.py check-ids
        r = subprocess.run(
            [PY, str(TOOL), "check-ids", "--before", str(p_before), "--after", str(p_active), str(p_done)],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(r.returncode, 1, f"Expected returncode 1 but got {r.returncode}: {r.stderr}")
        self.assertIn("FAIL missing requirement IDs", r.stderr)
        self.assertIn("F2", r.stderr)


if __name__=='__main__':unittest.main(verbosity=2)
