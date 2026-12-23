"""Exercise the shared workflow's partition plan and grant lifetime."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
FLOW = yaml.safe_load((ROOT / '.github/workflows/rust-ci.yml').read_text())
SPEC = importlib.util.spec_from_file_location('rust_fetch', ROOT / '.github/actions/rust-ci/fetch.py')
fetcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fetcher)


def steps(job):
    return {s['name']: s for s in FLOW['jobs'][job]['steps']}


class Fanout(unittest.TestCase):
    def test_default_and_partition_boundary(self):
        self.assertEqual(FLOW[True]['workflow_call']['inputs']['partitions']['default'], 0)
        self.assertIn('inputs.partitions == 0', steps('rust')['Test']['if'])
        for job in ['rust', 'doctests']:
            order = list(steps(job))
            self.assertLess(order.index('Remove fetch-only Git configuration'),
                            order.index('Clippy' if job == 'rust' else 'Documentation tests'))
        shard = steps('partition')
        self.assertNotIn('Rust toolchain', shard)
        self.assertNotIn('Private git dependencies', shard)
        self.assertIn('always()', shard['Stop PostgreSQL']['if'])
        put = steps('rust')['Publish archive and runtime binaries']
        self.assertFalse(FLOW[True]['workflow_call']['inputs']['retain-test-bundle']['default'])
        self.assertEqual(put['with']['retention-days'], "${{ inputs.retain-test-bundle && '1' || '' }}")
        self.assertNotIn('retention-days', shard['Restore test bundle']['with'])
        self.assertEqual(put['env'], shard['Restore test bundle']['env'])
        self.assertGreater(int(put['env']['RUN_STORE_MAX_BYTES']), 2**30)
        self.assertIn('--archive-file', shard['Run partition without compiling']['run'])

    def test_plan_and_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'outputs'
            env = dict(os.environ, GITHUB_RUN_ATTEMPT='1', GITHUB_OUTPUT=str(path), GITHUB_ENV=str(path),
                       COUNT='3', PACKAGES='app cli', PROFILE='ci', BINS='app', FIXTURE='ci/setup.sh')

            def run(step, **changes):
                return subprocess.run(['bash', '-ec', steps('rust')[step]['run']],
                                      env={**env, **changes}, capture_output=True).returncode

            self.assertEqual(run('Plan partitions'), 0)
            self.assertIn('shards=[1,2,3]', path.read_text())
            for changes in [{'COUNT': '65'}, {'COUNT': '-1'}, {'COUNT': '1.5'},
                            {'BINS': '--help'}, {'FIXTURE': '../setup.sh'}]:
                self.assertNotEqual(run('Plan partitions', **changes), 0)
            for values in [{'GITHUB_PATH': 'x'}, {'APP_MODE': 'x\nBAD=y'}, {'NODE_OPTIONS': '-e'}]:
                self.assertNotEqual(run('Build and test environment', EXTRA=json.dumps(values)), 0)
            self.assertEqual(run('Build and test environment', EXTRA='{"APP_MODE":"test"}'), 0)
            self.assertIn('APP_MODE=test', path.read_text())

    def test_grant_revoked_even_when_download_or_fetch_fails(self):
        url = 'https://raw.githubusercontent.com/example/index/main/'
        env = {'REGISTRIES': json.dumps([{'name': 'demo', 'index': 'sparse+' + url,
                'repository': 'example/index', 'trust-policy': 'orgs/demo/trust_policies/read'}]),
               'CARGO_HOME': '/unused'}
        for download in ['https://other.invalid/', url + 'artifacts/{crate}']:
            with (patch.object(fetcher.prime, 'exchange', return_value={'token': 'fixture'}),
                  patch.object(fetcher.prime, 'mask'), patch.object(fetcher.prime, 'seed'),
                  patch.object(fetcher.prime, 'read_config', return_value=json.dumps({'dl': download})),
                  patch.object(fetcher, 'revoke') as revoke,
                  patch.object(subprocess, 'run', side_effect=RuntimeError) as cargo):
                with self.assertRaises((RuntimeError, fetcher.prime.SetupError)):
                    fetcher.fetch(env.copy())
                revoke.assert_called_once_with('fixture')
                self.assertEqual(cargo.called, download.startswith(url))
