"""AR1: literal semantic oracles and actual legacy-reader comparisons (read-only)."""
from __future__ import annotations

import importlib
import argparse
import builtins
import runpy
import io
import hashlib
from contextlib import ExitStack, redirect_stdout, redirect_stderr
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'harness'))
sys.dont_write_bytecode = True
DEVELOPMENT = (ROOT / 'public/export.toml').is_file() and (ROOT / 'scripts/export_public.py').is_file()
if not DEVELOPMENT and not (ROOT / 'scripts' / 'claims_reader.py').is_file():
    print('SKIP development-only claims reader unavailable in public export')
    raise SystemExit(0)

HEADER = '| 일감 | lane · 리드 | WO | 브랜치 | 집은 시각 | 상태 | 사용 턴 |\n|:---|:---|:---|:---|:---|:---|:---|\n'
ACTIVE = ['AR1', 'codex3 · Codex', 'WO-H172', 'lane-codex3/h172-ar1', '2026-11-10 20:50', '진행', '']
MERGED = ['FL1', 'codex3 · Codex', 'WO-H169', 'lane-codex3/h169-fl1', '2026-11-10', '병합 abc1234 · 재검토 REVISE(HD-104)', '리드 codex/gpt-6.1-sol 2 · 생략: 패스트트랙']


def document(rows, style='plain'):
    def line(cells):
        if style == 'emphasis':
            cells = [f'**{c}**' if c else c for c in cells]
        padding = '   ' if style == 'spaces' else ' '
        value = '|' + '|'.join(padding + c + padding for c in cells)
        return value + ('' if style == 'no-tail' else '|') + '\n'
    return HEADER + ''.join(line(cells) for cells in rows)


def semantic(result):
    return [(r.job, r.lane, r.wo, r.branch, r.claimed_at,
             r.status.kind, r.status.merge_hash, r.status.marker, r.turns)
            for r in result.records]


class ClaimsReaderCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not (ROOT / 'scripts/claims_reader.py').is_file() and not DEVELOPMENT:
            raise unittest.SkipTest('development-only claims reader unavailable')
        cls.reader = importlib.import_module('scripts.claims_reader')

    def test_literal_oracle_all_fields(self):
        result = self.reader.parse_claims(document([ACTIVE, MERGED]))
        self.assertTrue(result.ok, result.issues)
        self.assertEqual(semantic(result), [
            ('AR1', 'codex3 · Codex', 'WO-H172', 'lane-codex3/h172-ar1', '2026-11-10 20:50', '진행', None, None, ''),
            ('FL1', 'codex3 · Codex', 'WO-H169', 'lane-codex3/h169-fl1', '2026-11-10', '병합', 'abc1234', '재검토 REVISE(HD-104)', MERGED[6]),
        ])

    def test_separate_emphasis_spans_preserve_identity(self):
        row = ACTIVE.copy(); row[0] = '**A** x **B**'
        parsed = self.reader.parse_claims(document([row]))
        self.assertTrue(parsed.ok, parsed.issues)
        self.assertEqual(parsed.records[0].job, row[0])

    def test_invalid_utf8_does_not_replace_ownership_identity(self):
        with tempfile.TemporaryDirectory(prefix='ar1-encoding-') as tmp:
            path = Path(tmp) / 'claims.md'
            original = document([ACTIVE]).encode().replace(b'lane-codex3', b'lane-\xff-codex3')
            path.write_bytes(original)
            try:
                result = self.reader.read_claims(path)
            except UnicodeDecodeError:
                pass
            else:
                self.assertFalse(result.ok)
                self.assertFalse(result.records)
            self.assertEqual(path.read_bytes(), original)

    def test_semantically_equal_format_variants(self):
        active = ACTIVE.copy(); active[6] = '리드 codex/gpt-6.1-sol 1'
        expected = semantic(self.reader.parse_claims(document([active, MERGED])))
        for style in ('no-tail', 'spaces', 'emphasis'):
            with self.subTest(style=style):
                parsed = self.reader.parse_claims(document([active, MERGED], style))
                self.assertTrue(parsed.ok, parsed.issues)
                self.assertEqual(semantic(parsed), expected)

    def test_legacy_six_columns_preserve_absent_turns(self):
        parsed = self.reader.parse_claims(document([MERGED[:6]]))
        self.assertTrue(parsed.ok, parsed.issues)
        self.assertIsNone(parsed.records[0].turns)

    def test_contract_violations_ignore_outer_format(self):
        second_owner = ACTIVE.copy()
        second_owner[1:4] = ['codex4 · Codex', 'WO-H172', 'lane-codex4/h172-other']
        bad_status = ACTIVE.copy(); bad_status[5] = '완료'
        missing_hash = MERGED.copy(); missing_hash[5] = '병합'
        bad_wo = ACTIVE.copy(); bad_wo[2] = 'WO-H17**2'
        bad_turns = MERGED.copy(); bad_turns[6] = '리드 미관측 · 생략: '
        empty_closed_turns = MERGED.copy(); empty_closed_turns[6] = ''
        empty_branch = ACTIVE.copy(); empty_branch[3] = ''
        embedded_status = ACTIVE.copy(); embedded_status[5] = '진**행'
        hash6 = MERGED.copy(); hash6[5] = '병합 abc123'
        hash41 = MERGED.copy(); hash41[5] = '병합 ' + 'a' * 41
        nonhex = MERGED.copy(); nonhex[5] = '병합 zz12345'
        waiting1 = ACTIVE.copy(); waiting1[5] = '대기'
        waiting2 = second_owner.copy(); waiting2[5] = '대기'
        reused = ACTIVE.copy(); reused[2] = 'WO-H173'
        for rows in ([ACTIVE, second_owner], [bad_status], [missing_hash], [bad_wo],
                     [bad_turns], [empty_closed_turns], [ACTIVE, reused], [empty_branch],
                     [embedded_status], [hash6], [hash41], [nonhex], [waiting1, waiting2],
                     [ACTIVE[:5]], [ACTIVE + ['extra']]):
            for style in ('plain', 'no-tail', 'spaces', 'emphasis'):
                if style == 'no-tail' and rows[0] is empty_closed_turns:
                    continue  # empty final column without tail is indistinguishable from a valid legacy six-column row
                with self.subTest(rows=rows, style=style):
                    parsed = self.reader.parse_claims(document(rows, style))
                    self.assertFalse(parsed.ok)
                    self.assertTrue(parsed.issues)
                    self.assertTrue(all(i.code and i.line > 0 and i.message for i in parsed.issues))

    def test_identity_and_legitimate_turn_star_are_not_erased(self):
        row = ACTIVE.copy()
        row[0] = 'AR1 case**note'; row[3] = 'lane-codex3/h1**72-ar1'
        row[4] = '2026-11-10 (old**note)'; row[6] = '리드 codex/gpt-6.1-sol 2*'
        for style in ('plain', 'no-tail', 'spaces', 'emphasis'):
            parsed = self.reader.parse_claims(document([row], style))
            self.assertTrue(parsed.ok, parsed.issues)
            record = parsed.records[0]
            self.assertEqual((record.job, record.branch, record.claimed_at, record.turns),
                             (row[0], row[3], row[4], row[6]))

    def test_diagnostics_use_original_line_and_existing_categories(self):
        bad = ACTIVE.copy(); bad[2] = 'not-a-WO'
        result = self.reader.parse_claims('# Intro\n\n' + document([ACTIVE, bad]))
        self.assertTrue(any(i.code == 'format' and i.line == 6 for i in result.issues), result.issues)
        duplicate = ACTIVE.copy(); duplicate[3] += '-another'
        result = self.reader.parse_claims(document([ACTIVE, duplicate]))
        self.assertTrue(any(i.code == 'duplicate-owner' and i.line == 4 for i in result.issues), result.issues)
        reused = ACTIVE.copy(); reused[2] = 'WO-H173'
        result = self.reader.parse_claims(document([ACTIVE, reused]))
        self.assertTrue(any(i.code == 'branch-reused' and i.line == 4 for i in result.issues), result.issues)

    def test_returned_then_reclaimed_is_not_duplicate_owner(self):
        returned = ACTIVE.copy(); returned[3] += '-old'; returned[5] = '반납'; returned[6] = '리드 codex/gpt-6.1-sol 1 · 생략: 반납'
        for style in ('plain', 'no-tail', 'spaces', 'emphasis'):
            parsed = self.reader.parse_claims(document([returned, ACTIVE], style))
            self.assertTrue(parsed.ok, parsed.issues)

    def test_no_hidden_changes_to_identity_or_source(self):
        value = document([ACTIVE, MERGED])
        with tempfile.TemporaryDirectory(prefix='ar1-read-') as tmp:
            path = Path(tmp) / 'claims.md'; path.write_text(value, encoding='utf-8')
            before = path.read_bytes()
            self.assertEqual(semantic(self.reader.read_claims(path)), semantic(self.reader.parse_claims(value)))
            self.assertEqual(path.read_bytes(), before)

    def test_actual_ledger_without_hardcoded_row_count(self):
        path = ROOT / 'dev/LANE-CLAIMS.md'
        if not path.is_file():
            self.skipTest('development ledger unavailable')
        before = path.read_bytes()
        parsed = self.reader.read_claims(path)
        self.assertTrue(parsed.ok, parsed.issues)
        self.assertTrue(parsed.records)
        legacy = importlib.import_module('scripts.lane').parse_claims(path)
        self.assertEqual(len(parsed.records), len(legacy))
        self.assertEqual({r.branch for r in parsed.records}, set(legacy))
        self.assertEqual(path.read_bytes(), before)

    def test_turn_syntax_smoke(self):
        self.assertIsNone(self.reader.validate_turn_syntax('리드 codex/gpt-6.2-sol 2 · 생략: 패스트트랙'))
        for bad in ('', '리드  codex/x 1', '임의 codex/x 1', '리드 codex/x 0'):
            self.assertIsNotNone(self.reader.validate_turn_syntax(bad), bad)

    def test_unavailable_reader_is_not_an_empty_ledger(self):
        lane = importlib.import_module('scripts.lane')
        queue = importlib.import_module('scripts.lane_queue')
        with tempfile.TemporaryDirectory(prefix='ar3-reader-missing-') as tmp:
            claims = Path(tmp) / 'claims.md'
            claims.write_text(document([ACTIVE]), encoding='utf-8')
            with mock.patch.object(lane, 'claims_reader', None):
                with self.assertRaisesRegex(RuntimeError, 'claims_reader'):
                    lane.parse_claims(claims)
                for command in (lane.cmd_start, lane.cmd_next, lane.cmd_pick, lane.cmd_check_name):
                    with redirect_stderr(io.StringIO()) as err:
                        self.assertEqual(command(argparse.Namespace()), 1)
                    self.assertIn('claims_reader', err.getvalue())
            with mock.patch.object(queue, 'claims_reader', None):
                for consumer in (queue.claimed_ids, queue.merged_ids):
                    with self.assertRaisesRegex(RuntimeError, 'claims_reader'):
                        consumer(document([ACTIVE]))


if __name__ == '__main__':
    unittest.main()
