"""Per-crate proof tests using Git worktrees and real offline Cargo metadata."""

import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch


ACTION = Path(__file__).resolve().parents[1] / '.github/actions/crate-input-hash-cache'
SPEC = importlib.util.spec_from_file_location('crate_plan', ACTION / 'plan.py')
planner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(planner)


class PlanUnitTest(unittest.TestCase):
    def test_hash_canonicalization(self):
        self.assertEqual(planner.canonical({'z': ['é'], 'a': 1}), r'{"a":1,"z":["\u00e9"]}')
        self.assertEqual(planner.digest({}),
                         '44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a')

    def test_lock_graph_external_identity_checksum_and_ambiguity(self):
        registry = 'registry+https://github.com/rust-lang/crates.io-index'
        lock = {'version': 4, 'package': [
            {'name': 'a', 'version': '1', 'dependencies': ['b 2']},
            {'name': 'b', 'version': '1', 'source': registry, 'checksum': '1'*64},
            {'name': 'b', 'version': '2', 'source': registry, 'checksum': '2'*64},
        ]}
        rows, edges = planner.lock_graph(lock)
        self.assertEqual(edges['a', '1', ''], [('b', '2', registry)])
        self.assertEqual(rows['b', '2', registry]['checksum'], '2'*64)
        lock['package'][0]['dependencies'] = ['b']
        with self.assertRaisesRegex(planner.Unsafe, 'ambiguous-lock-dependency'):
            planner.lock_graph(lock)
        lock['package'][2].pop('checksum')
        with self.assertRaisesRegex(planner.Unsafe, 'missing-registry-checksum'):
            planner.lock_graph(lock)

    def test_disabled_never_reads_checkout_or_index(self):
        with patch.object(planner, 'compute', side_effect=AssertionError):
            self.assertEqual(planner.plan(None, '', 'bad', False)['run-all'], 'true')

    def test_budget_falls_back(self):
        with patch.object(planner.time, 'monotonic', side_effect=[0, 3]):
            self.assertEqual(planner.plan(Path.cwd(), 'context', '')['reason'], 'budget-exhausted')

    def test_tool_error_falls_back(self):
        for failure in (subprocess.CalledProcessError(101, 'cargo'),
                        subprocess.TimeoutExpired('cargo', .01), json.JSONDecodeError('bad', 'x', 0)):
            with self.subTest(failure=failure), patch.object(planner, 'compute', side_effect=failure):
                out = planner.plan(Path.cwd(), 'context', '')
                self.assertEqual(out['run-all'], 'true')
                self.assertEqual(out['skip-crates'], [])
                self.assertEqual(out['candidate-index'], {})


@unittest.skipUnless(all(shutil.which(x) for x in ('git', 'cargo', 'rustc')), 'requires Git and Rust')
class PlanGitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.tmp / 'repo'
        self.repo.mkdir()
        self.index = self.tmp / 'green.json'
        self.context = 'repo/linux-x64/runner-v1/package-test-v1'
        self.cmd('git', 'init', '-q')
        self.cmd('git', 'config', 'user.email', 'fixture@example.com')
        self.cmd('git', 'config', 'user.name', 'Fixture')
        self.write('Cargo.toml', '[workspace]\nresolver = "2"\nmembers = ["a", "b", "c", "d"]\n')
        self.write('.github/workflows/test.yml', 'name: test\n')
        self.write('shared.txt', 'ambient\n')
        for name, deps in {'a': '[dev-dependencies]\nb={path="../b"}\n',
                           'b': '[build-dependencies]\nc={path="../c"}\n', 'c': '', 'd': ''}.items():
            self.write(f'{name}/Cargo.toml', f'[package]\nname="{name}"\nversion="1.0.0"\nedition="2021"\n{deps}')
            self.write(f'{name}/src/lib.rs', 'pub fn value() -> u32 { 1 }\n')
        self.cmd('cargo', 'generate-lockfile', '--offline')
        self.commit()
        first = self.plan()
        self.assertEqual(first['reason'], 'no-verified-index', first)
        self.assertEqual(first['test-crates'], list('abcd'))
        self.green = first['candidate-index']
        self.index.write_text(json.dumps(self.green))

    def cmd(self, *args):
        return subprocess.check_output(args, cwd=self.repo, stderr=subprocess.PIPE)

    def write(self, name, value):
        p = self.repo / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(value)

    def commit(self):
        self.cmd('git', 'add', '-A')
        self.cmd('git', 'commit', '-qm', 'fixture')

    def plan(self, context=None):
        return planner.plan(self.repo, context or self.context, str(self.index) if self.index.exists() else '')

    def assert_full(self, reason):
        out = self.plan()
        self.assertEqual((out['run-all'], out['reason'], out['skip-crates']), ('true', reason, []), out)

    def test_identical_cross_checkout_all_hit(self):
        self.cmd('git', 'clone', '-q', '.', str(self.tmp / 'clone'))
        self.repo = self.tmp / 'clone'
        out = self.plan()
        self.assertEqual((out['run-all'], out['test-crates'], out['skip-crates']), ('false', [], list('abcd')))
        self.assertEqual(out['candidate-index'], self.green)

    def test_transitive_dev_and_build_dependencies_and_dirty_checkout(self):
        self.write('c/src/lib.rs', 'pub fn value() -> u32 { 2 }\n')
        self.assert_full('dirty-checkout')
        self.commit()
        out = self.plan()
        self.assertEqual((out['run-all'], out['test-crates'], out['skip-crates']), ('false', list('abc'), ['d']))

    def test_lock_slice_and_deletion(self):
        self.write('d/Cargo.toml', '[package]\nname="d"\nversion="2.0.0"\nedition="2021"\n')
        self.cmd('cargo', 'generate-lockfile', '--offline')
        self.commit()
        self.assertEqual(self.plan()['test-crates'], ['d'])
        self.write('c/src/new.rs', '')
        self.commit()
        local, _ = planner.compute(self.repo, self.context, planner.Budget())
        (self.repo / 'c/src/new.rs').unlink()
        self.commit()
        self.assertEqual(self.plan()['test-crates'], ['d'])
        self.assertEqual(local, self.green['context-digest'])

    def test_root_workflow_and_context_changes_force_full_run(self):
        for path in ('shared.txt', '.github/workflows/test.yml', 'Cargo.toml', '.cargo/config.toml'):
            with self.subTest(path=path):
                self.write(path, '# changed\n' + ((self.repo / path).read_text() if (self.repo / path).exists() else ''))
                self.commit()
                self.assert_full('index-context-miss')
                self.cmd('git', 'reset', '--hard', 'HEAD^')
        self.assertEqual(self.plan('new runner')['reason'], 'index-context-miss')

    def test_bad_partial_and_cold_indexes(self):
        self.index.write_text('{')
        self.assert_full('input-unavailable')
        self.index.write_text(json.dumps(dict(self.green, crates={'a': '123'})))
        self.assert_full('invalid-index')
        self.index.write_text(json.dumps(dict(self.green, crates={'a': '0'*64})))
        self.assert_full('all-cache-miss')
        self.index.write_text(json.dumps(dict(self.green, crates={'a': self.green['crates']['a']})))
        self.assertEqual(self.plan()['test-crates'], list('bcd'))

    def test_invalid_frozen_metadata_and_symlink(self):
        self.write('a/Cargo.toml', 'invalid')
        self.commit()
        self.assert_full('input-unavailable')
        self.cmd('git', 'reset', '--hard', 'HEAD^')
        (self.repo / 'a/link').symlink_to('src/lib.rs')
        self.commit()
        self.assert_full('unsupported-git-entry')


if __name__ == '__main__':
    unittest.main()
