import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "runner_select", ROOT / ".github/actions/runner-select/runner_select.py"
)
RS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RS)


class RunnerSelectTest(unittest.TestCase):
    def test_action(self):
        import subprocess
        import sys
        import yaml
        step, = yaml.safe_load(Path(RS.__file__).with_name('action.yml').read_text())['runs']['steps']
        self.assertEqual(step['env'], {'RUNNER_SELECT_EVENT': '${{ github.event_name }}',
                                       'RUNNER_SELECT_VISIBILITY': '${{ github.event.repository.visibility }}'})
        for event in ('merge_group', 'pull_request', 'pull_request_target', 'push', 'workflow_dispatch', 'release', 'schedule'):
            for visibility in ('public', 'private', 'internal', ''):
                with self.subTest(event=event, visibility=visibility), tempfile.NamedTemporaryFile() as output:
                    env = dict(os.environ, GITHUB_OUTPUT=output.name, RUNNER_SELECT_EVENT=event,
                               RUNNER_SELECT_VISIBILITY=visibility)
                    subprocess.run([sys.executable, RS.__file__], env=env, check=True)
                    values = dict(line.split('=', 1) for line in output.read().decode().splitlines())
                    self.assertEqual(json.loads(values.pop('runners')), values)
                    self.assertEqual(values, {size: 'ubuntu-latest' if visibility == 'public' else
                                              'sylphx-linux-merge' if event == 'merge_group' else
                                              'sylphx-linux-' + size
                                              for size in ('small', 'standard', 'large', 'xlarge')})
