"""Exercise the shared revert identity against a local author-email rule."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / '.github/red_main/lib.sh'


class CommitIdentityTest(unittest.TestCase):
    def test_handler_wiring(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/red-main.yml').read_text())
        inputs = workflow[True]['workflow_call']['inputs']
        action = yaml.safe_load((ROOT / '.github/actions/red-main/action.yml').read_text())
        env = next(step['env'] for step in action['runs']['steps'] if step.get('id') == 'revert')
        for field in ('name', 'email'):
            key = 'commit-author-' + field
            self.assertFalse(inputs[key]['required'])
            self.assertEqual(inputs[key]['default'], '')
            self.assertEqual(env['RED_MAIN_AUTHOR_' + field.upper()], '${{ inputs.' + key + ' }}')

    def run_shell(self, script, **inputs):
        with tempfile.TemporaryDirectory() as work:
            return subprocess.run(
                ['bash', '-euo', 'pipefail', '-c', 'source "$1"; ' + script, 'test', str(LIB)],
                env=dict(PATH=os.environ['PATH'], HOME=work, RUNNER_TEMP=work,
                         REPO='local/fixture', APP_SLUG='fixture', APP_ID='42', **inputs),
                cwd=work, capture_output=True, text=True,
            )

    def test_revert_push(self):
        result = self.run_shell(r"""
git init -q --bare remote.git
git init -q work
cd work
git remote add origin ../remote.git
bot_identity
git_c commit -qm base --allow-empty
echo bad > change
git add change
git_c commit -qm culprit
git_c push -q origin HEAD:refs/heads/base
cat > ../remote.git/hooks/pre-receive <<'HOOK'
#!/bin/bash
set -euo pipefail
while read -r _ tip _; do
  for sha in $(git rev-list "$tip" --not --all); do
    if [[ $(git show -s --format=%ae "$sha") != hi@kylet.se ]]; then
      echo 'author email rejected' >&2
      exit 1
    fi
  done
done
HOOK
chmod +x ../remote.git/hooks/pre-receive
branch=auto-revert/fixture-1-1
git_c revert --no-edit HEAD
bot='fixture[bot] <42+fixture[bot]@users.noreply.github.com>'
test "$(git log -1 --format='%an <%ae>|%cn <%ce>')" = "$bot|$bot"
if push_branch "$branch" 2>reject.log; then exit 1; fi
grep -q 'author email rejected' reject.log
git reset --hard HEAD~1
RED_MAIN_AUTHOR_NAME='Kyle Tse' RED_MAIN_AUTHOR_EMAIL='hi@kylet.se' bot_identity
git_c revert --no-edit HEAD
push_branch "$branch"
git --git-dir=../remote.git log -1 --format='%an <%ae>|%cn <%ce>' "$branch"
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], 'Kyle Tse <hi@kylet.se>|Kyle Tse <hi@kylet.se>')

    def test_invalid_and_partial(self):
        for name, email in [('', 'a@example.org'), ('A', ''), (' ', 'a@example.org'),
                            ('A\nB', 'a@example.org'), ('A\x7f', 'a@example.org'),
                            ('A', 'a@example.org\n'), ('A', 'a\t@example.org'),
                            ('A', 'a..b@example.org'), ('A', 'a@-example.org'),
                            ('A', 'a@@example.org'), ('A', 'not-an-address')]:
            with self.subTest(name=name, email=email):
                result = self.run_shell('bot_identity', RED_MAIN_AUTHOR_NAME=name,
                                        RED_MAIN_AUTHOR_EMAIL=email)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('::error::', result.stderr)
