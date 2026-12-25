"""WO-H124 R1 stage1: independent byte-digest oracles; temporary files only."""
from __future__ import annotations
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / 'harness'))
from role_state import compute_config_version

PRESET = 'fixture-lead'
FILES = {
    'roles': ('config/roles.toml', b'roles-protected-v1\n'),
    'agents': ('config/agents.toml', b'agents-protected-v1\n'),
    'preset': ('templates/roles/fixture-lead/preset.toml', b'preset-protected-v1\n'),
    'template:AGENTS.md': ('templates/roles/fixture-lead/AGENTS.md', b'agent-guide-v1\n'),
    'template:CLAUDE.md': ('templates/roles/fixture-lead/CLAUDE.md', b'claude-guide-v1\n'),
}

def digest(data):
    return hashlib.sha256(data).hexdigest()

class Cases(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='h124-role-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for _, (rel, data) in FILES.items():
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        self.upstream = self.root / 'harness/UPSTREAM'
        self.upstream.parent.mkdir(parents=True, exist_ok=True)
        self.upstream.write_bytes(b'version=v1\n')

    def expected(self, override=None):
        return {key: digest(override if key == 'agents' and override is not None else data)
                for key, (_, data) in FILES.items()}

    def snapshot(self):
        return {rel: (self.root / rel).read_bytes() for rel, _ in FILES.values()}

    def protected_view(self, override=None):
        # F03/F04 control the existing protected inputs; F01/F02 separately
        # assert the full dictionary and absence/irrelevance of upstream.
        values = compute_config_version(self.root, PRESET, override)
        return {key: value for key, value in values.items() if key != 'upstream'}

    def test_F01_exact_protected_dictionary(self):
        before = self.snapshot()
        self.assertEqual(compute_config_version(self.root, PRESET), self.expected())
        self.assertEqual(self.snapshot(), before)

    def test_F02_upstream_changes_are_irrelevant(self):
        baseline = compute_config_version(self.root, PRESET)
        before = self.snapshot()
        for data in (b'version=v2\n', b'\xef\xbb\xbfother metadata\r\n'):
            with self.subTest(upstream=data):
                self.upstream.write_bytes(data)
                self.assertEqual(compute_config_version(self.root, PRESET), baseline)
                self.assertEqual(self.snapshot(), before)
        self.upstream.unlink()
        self.assertEqual(compute_config_version(self.root, PRESET), baseline)
        self.upstream.mkdir()
        self.assertEqual(compute_config_version(self.root, PRESET), baseline)
        self.assertEqual(self.snapshot(), before)

    def test_F03_each_protected_input_still_matters(self):
        expected = self.expected()
        for key, (rel, data) in FILES.items():
            with self.subTest(protected=key):
                changed = data + b'changed\n'
                (self.root / rel).write_bytes(changed)
                wanted = dict(expected)
                wanted[key] = digest(changed)
                try:
                    self.assertEqual(self.protected_view(), wanted)
                finally:
                    (self.root / rel).write_bytes(data)

    def test_F04_override_priority_is_preserved(self):
        override = b'override-v1\n'
        wanted = self.expected(override)
        self.assertEqual(self.protected_view(override), wanted)
        agents = self.root / FILES['agents'][0]
        agents.write_bytes(b'disk-changed\n')
        self.assertEqual(self.protected_view(override), wanted)
        override2 = b'override-v2\n'
        self.assertEqual(self.protected_view(override2), self.expected(override2))
        self.assertEqual(self.protected_view(b''), self.expected(b''))

if __name__ == '__main__':
    unittest.main(verbosity=2)
