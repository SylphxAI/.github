"""Exercise the shared policy as shipped, against committed product trees."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

GUARD = Path(__file__).resolve().parents[1] / '.github/actions/stack-conformance/portfolio_models.py'


class PortfolioModelsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.git('init', '-q')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.com')
        self.base = self.commit({'src/lib.rs': 'const OLD: &str = "gpt-4o";\n',
                                 'sylphx.toml': '[env.VISZY_PROVIDER_GUARD]\n'})

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.repo, text=True).strip()

    def commit(self, files):
        for path, contents in files.items():
            target = self.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(contents)
        self.git('add', '.')
        self.git('commit', '-qm', 'mutation')
        return self.git('rev-parse', 'HEAD')

    def check(self, status, *args):
        result = subprocess.run([sys.executable, '-P', str(GUARD), '--root', str(self.repo), *args],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return result.stdout

    def test_mutations(self):
        ids = ('meta/muse-ember-latest muse-spark-open meta/muse-wonder meta/muse-spark-1.3 '
               'gpt-4o gpt-4o-mini-transcribe openai/gpt-4.1-nano gpt-4.1 GPT-5.4 o3-mini '
               'gemini-2.0-flash google/gemini-2.5-pro google/gemini-nano-banana-latest '
               'claude-3-opus anthropic/claude-3-5-sonnet claude-haiku-4-5 claude-sonnet-latest '
               'openai/gpt-transcribe openai/gpt-live-transcribe gpt-realtime-latest whisper-1 '
               'deepseek/deepseek-v4.1-flash soniox/stt-rt-v5 fal-ai/flux/schnell '
               'fal-ai/bytedance/seedance/v1/pro elevenlabs/music-v1 eleven_multilingual_v2').split()
        files = {'src/models.ts': ''.join(f'call("{model}");\n' for model in ids),
                 'db/seed.sql': "SELECT 'gpt-4o';", 'sylphx.toml': '[env.GROWTH_KILL_SWITCH]',
                 'deploy/test-values.yaml': 'name: VISZY_PROVIDER_GUARD', '.env.example': 'AI_KILL_SWITCH=0',
                 'config/env.schema.json': '{"required":["APP_PROVIDER_GUARD"]}',
                 'src/lib.rs': 'fn env() { std::env::var("APP_KILL_SWITCH"); }',
                 'src/app.tsx': 'process.env.APP_PROVIDER_GUARD', 'Dockerfile': 'ENV APP_KILL_SWITCH=false',
                 'scripts/run.sh': 'export APP_PROVIDER_GUARD=1', 'deploy/job.yml': 'model: gemini-2.5-pro'}
        self.commit(files)
        output = self.check(1, '--base', self.base)
        for line, model in enumerate(ids, 1):
            self.assertIn(f'src/models.ts:{line}: vendor-model', output, model)
        for path in files.keys() - {'src/models.ts'}:
            rule = 'vendor-model' if path in ('db/seed.sql', 'deploy/job.yml') else 'storefront-switch'
            self.assertIn(f'{path}:1: {rule}', output)

    def test_negative_controls_and_retirement(self):
        self.commit({'src/lib.rs': '// claude-3-opus\nconst OLD: &str = "gpt-4o";\nfn ok() {}',
                     'sylphx.toml': '# APP_KILL_SWITCH\n[env.VISZY_PROVIDER_GUARD]\nfoo = 1'})
        self.check(0, '--base', self.base)
        self.assertIn('2 violations', self.check(1, '--full'))
        clean = self.commit({'src/lib.rs': '#[cfg(test)] mod cases { const ID: &str = "gpt-4o"; }\n',
                             'src/app.spec.ts': 'call("gpt-4o");', 'tests/data.yml': 'name: APP_KILL_SWITCH',
                             'fixtures/config.json': '["meta/muse-spark"]', 'test_unit.py': 'm = "gemini-2.5"',
                             'api.ts': 'slot("voice.transcribe"); workspace.kill_switch; // APP_KILL_SWITCH\n',
                             'sylphx.toml': 'tools = ["claude-code", "google/oauth", "meta/graph"]\n',
                             'main.py': 'model = capability("chat.default")  # gpt-4.1'})
        self.check(0, '--full')
        self.commit({'src/lib.rs': 'const OLD: &str = "gpt-4o";\n', 'sylphx.toml': '[env.VISZY_PROVIDER_GUARD]'})
        self.assertIn('2 violations', self.check(1, '--base', clean))

    def test_inherited_counts_cannot_fund_new_uses_or_swaps(self):
        self.commit({'src/lib.rs': 'fn f() { call("gpt-4o"); call("gpt-4o"); call("gpt-4.1"); }',
                     'another.rs': 'fn f() { call("gpt-4o"); }', 'sylphx.toml': '[env.NEW_PROVIDER_GUARD]'})
        (self.repo / 'src/lib.rs').write_text('')  # no worktree masking
        self.assertIn('4 violations', self.check(1, '--base', self.base))
        self.check(2, '--base', '')
