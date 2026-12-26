"""Differential check: one policy for the CI gate and private fleet report."""

import unittest

import test_stack_conformance as stack
from scripts import third_party_fleet as fleet


class DependencyRatchet(unittest.TestCase):
    setUp = stack.GitTest.setUp
    tearDown = stack.GitTest.tearDown
    git = stack.GitTest.git
    commit = stack.GitTest.commit
    check = stack.GitTest.check

    def test_git_ledger_and_gate_agree_on_reintroduction_swap_and_deletion(self):
        repo = 'Cubeage/sample'
        old = self.commit({
            'Cargo.toml': '[workspace.dependencies]\ncodec={package="hex",version="1"}\n',
            'lib/Cargo.toml': '[dependencies]\ncodec.workspace=true\n',
            'go.mod': 'require (\n example.org/sdk v1.0.0 // indirect\n)\n',
            'web/package.json': '{"devDependencies":{"log":"npm:pino@9"}}',
            'pyproject.toml': '[project]\ndependencies=["a_pkg[api]>=1"]\n',
            'cli/requirements.txt': 'a-pkg==1 \\\n --hash=sha256:0123\n',
        })
        reduced = self.commit({
            'Cargo.toml': '[workspace.dependencies]\ncodec={registry="sylphx-private",version="1"}\n',
            'web/package.json': '{"dependencies":{"@cubeage/local":"workspace:*"}}',
            'go.mod': 'require github.com/EpiowAI/sample v1.0.0\n',
            'cli/requirements.txt': '',
        })
        swapped = self.commit({'pyproject.toml': '[project]\ndependencies=["other"]\n'})
        a, b, c = ({repo: fleet.snapshot(self.repo, rev)} for rev in (old, reduced, swapped))
        self.assertEqual(a[repo]['declarations'], {'rust:hex': 1, 'npm:pino': 1, 'go:example.org/sdk': 1,
                                                   'python:a-pkg': 2})
        self.assertEqual(fleet.summary(a)['tier_a_total'], 2)
        for before, after in ((a, b), (b, a), (b, c), (c, a)):
            delta = fleet.compare(before, after)['changes'][repo]
            rc, output = self.check(delta['from_sha'], delta['to_sha'], repo)
            self.assertEqual(rc, int(before != a), output)
            self.assertIn('third-party repo/package edges:', output)
            self.assertEqual(output.count('::error::third-party '), len(delta['added']), output)
        invalid = self.commit({'web/package.json': '{'})
        self.assertIn('cannot audit', self.check(swapped, invalid, 'EpiowAI/sample')[1])
