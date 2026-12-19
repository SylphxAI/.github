"""Exercise the composite's helper with disposable homes and synthetic credentials."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

from test_workflow_contract import contract

ACTION = Path(__file__).resolve().parents[1] / '.github/actions/setup-private-npm'
DEFAULTS = yaml.safe_load((ACTION / 'action.yml').read_text())['inputs']


class SetupPrivateNpmTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.config = self.home / '.npmrc'
        self.env = self.home / 'env'
        self.repo = self.home / 'checkout'
        self.repo.mkdir()
        self.tracked = self.repo / '.npmrc'
        self.tracked.write_text('save-exact=true\n')

    def invoke(self, scope=DEFAULTS['scope']['default'], url=DEFAULTS['registry-url']['default'],
               token='dummy-value', success=True, actions=False, home=None):
        env = dict(os.environ, HOME=str(home or self.home), GITHUB_ENV=str(self.env),
                   GITHUB_WORKSPACE=str(self.repo), GITHUB_ACTIONS=str(actions).lower(),
                   PRIVATE_NPM_SCOPE=scope, PRIVATE_NPM_REGISTRY=url, PRIVATE_NPM_TOKEN=token)
        result = subprocess.run([sys.executable, '-I', str(ACTION / 'setup.py')], env=env,
                                cwd=self.repo, capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        # Only the runner's mask command may contain the escaped value.
        self.assertEqual(result.stdout, '::add-mask::dummy%25value\n' if actions else '')
        if token.strip():
            self.assertNotIn(token, result.stderr)
        self.assertEqual(self.tracked.read_text(), 'save-exact=true\n')

    def test_defaults(self):
        self.assertEqual(DEFAULTS['token']['default'], '${{ github.token }}')
        self.invoke()
        self.assertEqual(self.config.read_text(), '@sylphxai:registry=https://npm.pkg.github.com\n'
                         '//npm.pkg.github.com/:_authToken=dummy-value\n')
        self.assertEqual(self.env.read_text(), f'NPM_CONFIG_USERCONFIG={self.config}\n')
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)

    def test_custom_path_and_runner_mask(self):
        self.invoke('@a.b-c_d', 'https://registry.example:444/team/npm/', 'dummy%value', actions=True)
        self.assertEqual(self.config.read_text(), '@a.b-c_d:registry=https://registry.example:444/team/npm/\n'
                         '//registry.example:444/team/npm/:_authToken=dummy%value\n')

    def test_replace_duplicates_and_preserve_unrelated_bytes(self):
        keep = b'# comment\r\n@other:registry=https://other.example\n//other.example/:_authToken=old'
        self.config.write_bytes(b' @sylphxai:registry =old\n@sylphxai:registry=other\n'
                                b'//npm.pkg.github.com/:_authToken=old\n' + keep)
        self.config.chmod(0o644)
        with self.config.open('rb') as previous:
            self.invoke()
            self.assertNotEqual(os.fstat(previous.fileno()).st_ino, self.config.stat().st_ino)
        first = self.config.read_bytes()
        self.invoke()
        self.assertEqual(first, self.config.read_bytes())
        self.assertTrue(first.startswith(keep + b'\n'))
        self.assertEqual(first.count(b'@sylphxai:registry'), 1)
        self.assertEqual(first.count(b'//npm.pkg.github.com/:_authToken'), 1)
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)

    def test_reject_invalid_before_write(self):
        for field, values in {
            'scope': ['', 'x', '@', '@-a', '@A', '@ok\n', '@x/y'],
            'url': ['http://example', 'https://', 'https://-host', 'https://a..b', 'https://a:70000',
                    'https://x#a', 'https://x?a', 'https://a b', 'https://x/\t', 'https://x\ny',
                    'https://user@host', 'https://x/../y', 'https://x/\x7f'],
            'token': ['', ' ', 'dummy\nvalue', 'dummy\r', 'dummy\tvalue', 'dummy\x7f', 'dummy\u2028'],
        }.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    self.invoke(**{field: value}, success=False)
        self.assertFalse(self.config.exists())
        self.assertFalse(self.env.exists())

    def test_refuse_workspace_and_symlink(self):
        self.invoke(home=self.repo, success=False)
        self.config.symlink_to(self.tracked)
        self.invoke(success=False)
        self.assertTrue(self.config.is_symlink())

    def test_packages_read_only_on_build_lane(self):
        caller = """on: pull_request
jobs:
  plan:
    uses: SylphxAI/.github/.github/workflows/app-fast-ci.yml@main
    with:
      lanes: 'web: apps/web/**'
  web:
    needs: plan
    runs-on: sylphx-linux-standard
    timeout-minutes: 10
    permissions: { contents: read, packages: read }
    steps:
      - uses: SylphxAI/.github/.github/actions/setup-private-npm@main
      - run: bun install --frozen-lockfile
"""
        self.assertEqual(contract.scan_workflow('ci.yml', caller), [])
        io = caller.replace('sylphx-linux-standard', 'sylphx-linux-io')
        findings = contract.scan_workflow('ci.yml', io)
        self.assertTrue(any(f.blocking and 'permission packages: read' in f.problem for f in findings))
