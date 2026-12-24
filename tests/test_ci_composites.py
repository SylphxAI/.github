"""Shared red-main entrypoint, authority and pinned workflow contract."""
from pathlib import Path
import subprocess
import tempfile
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[1]

WORKFLOW = yaml.safe_load((ROOT / '.github/workflows/red-main.yml').read_text())
ACTION = yaml.safe_load((ROOT / '.github/actions/red-main/action.yml').read_text())
STEPS = ACTION['runs']['steps']
BY_ID = {s['id']: s for s in STEPS if 'id' in s}


class CompositeTests(unittest.TestCase):
    def test_only_the_resolved_callee_revision_can_supply_code(self):
        for job in WORKFLOW['jobs'].values():
            guard, checkout, invoke = job['steps']
            sha = '${{ job.workflow_sha }}'
            self.assertEqual(guard['env'], {'WORKFLOW_SHA': sha})
            for ref, accepted in [('', False), ('main', False), ('a' * 40, True)]:
                result = subprocess.run(['bash', '-c', guard['run']], env={'WORKFLOW_SHA': ref})
                self.assertEqual(result.returncode == 0, accepted)
            self.assertRegex(checkout['uses'], r'^actions/checkout@[a-f0-9]{40}$')
            source = checkout['with']
            self.assertEqual(source['repository'], 'SylphxAI/.github')
            self.assertEqual(source['ref'], sha)
            self.assertIs(source['persist-credentials'], False)
            self.assertEqual(source['path'], '.red-main-source')
            self.assertEqual(set(source['sparse-checkout'].splitlines()), {
                '.github/actions/' + name for name in ('red-main', 'ci-range', 'run-store',
                                                      'broker-write-token', '_shared')
            } | {'.github/red_main'})
            self.assertEqual(invoke['uses'], './.red-main-source/.github/actions/red-main')
            self.assertNotIn('if', invoke)

    def test_workflow_authority_is_fixed_and_forwards_the_public_contract(self):
        declared = WORKFLOW[True]['workflow_call']['inputs']
        self.assertNotIn('authority', declared)
        lifecycle = {'repository', 'head-sha', 'run-id', 'run-attempt', 'result'}
        common = {'mode', 'trunk', 'verify-workflow', 'verify-check-name'}
        for name, job in WORKFLOW['jobs'].items():
            inputs = job['steps'][-1]['with']
            self.assertEqual(inputs['authority'], 'workflow')
            self.assertEqual(inputs['app-id'], '${{ inputs.app-id || vars.SYLPHX_BUILDER_APP_ID }}')
            self.assertEqual(inputs['app-private-key'],
                             '${{ secrets.app-private-key || secrets.SYLPHX_BUILDER_PRIVATE_KEY }}')
            forwarded = (common | lifecycle if name == 'lifecycle' else
                         set(declared) - lifecycle - {'app-id', 'environment'})
            self.assertEqual(set(inputs), forwarded | {'authority', 'app-id', 'app-private-key'})
            self.assertLessEqual(set(inputs), set(ACTION['inputs']))
            for field in forwarded:
                self.assertEqual(inputs[field], '${{ inputs.' + field + ' }}')
        for step in STEPS[1:]:
            mode = 'lifecycle' if step.get('id', '').startswith('lifecycle-') or step['name'] in (
                'Reconcile owned identity alert', 'Require explicit App credentials') else 'repair'
            self.assertTrue(step['if'].startswith(f"inputs.mode == '{mode}'"), step['name'])
        self.assertIn("inputs.authority == 'workflow'", BY_ID['lifecycle-app']['if'])
        self.assertIn("inputs.authority == 'broker'", BY_ID['lifecycle-broker']['if'])
        self.assertIn("inputs.simulate-mint-failure == 'true'", BY_ID['probe']['env']['SIMULATE'])

    def test_direct_call_requires_explicit_broker_authority(self):
        self.assertEqual(ACTION['inputs']['authority']['default'], 'broker')
        args = dict(MODE='repair', AUTHORITY='broker', POLICY='test', CI_NAME='ci', APP_SLUG='app',
                    TARGET_REPOSITORY='a/b', GITHUB_REPOSITORY='a/b')
        for missing in ('', 'POLICY', 'CI_NAME', 'APP_SLUG', 'AUTHORITY', 'TARGET_REPOSITORY'):
            env = {**args, missing: ''} if missing else args
            result = subprocess.run(['bash', '-c', STEPS[0]['run']], env=env, capture_output=True)
            self.assertEqual(result.returncode == 0, not missing, missing)
        self.assertEqual(BY_ID['key']['env']['APP_KEY'],
                         "${{ inputs.authority == 'workflow' && inputs.app-private-key || '' }}")
        self.assertEqual(BY_ID['broker-token']['continue-on-error'], "${{ inputs.authority == 'workflow' }}")
        self.assertNotIn('continue-on-error', BY_ID['broker-token-act'])
        self.assertEqual(BY_ID['broker-token']['env'], BY_ID['broker-token-act']['env'])
        self.assertIn("inputs.authority == 'workflow' && '{}'", BY_ID['broker-token']['env']['PERMISSIONS'])

    def test_workflow_credential_priority_and_notify_only_fallback(self):
        for app, policy, path, mode in [('fixture', 'policy', 'app', 'revert'),
                                         ('', 'policy', 'broker', 'revert'),
                                         ('', '', 'token', 'notify')]:
            with self.subTest(path=path), tempfile.TemporaryDirectory() as work:
                output = Path(work) / 'outputs'
                bundle = ROOT / '.github/actions/red-main'
                env = dict(RUNNER_TEMP=work, GITHUB_OUTPUT=str(output), REPO='a/b',
                           APP_KEY=app, BROKER_POLICY=policy, DECLARED_MODE='revert')
                helpers = BY_ID['helpers']
                for name, value in helpers['env'].items():
                    env[name] = value.replace('${{ github.action_path }}', str(bundle))
                for step in (helpers, BY_ID['key']):
                    subprocess.run(['bash', '-c', step['run']], cwd=work, env=env,
                                   capture_output=True, check=True)
                outputs = dict(line.split('=', 1) for line in output.read_text().splitlines())
                self.assertEqual(outputs['path'], path)
                self.assertEqual(outputs['mode'], mode)
                self.assertEqual(outputs['write'], 'no' if path == 'token' else 'yes')

    def test_direct_broker_writes_require_refresh_after_trace(self):
        ids = list(BY_ID)
        self.assertLess(ids.index('trace'), ids.index('broker-token-act'))
        self.assertLess(ids.index('broker-token-act'), ids.index('revert'))
        revert = BY_ID['revert']
        self.assertIn("steps.broker-token-act.outcome == 'success'", revert['if'])
        self.assertIn("steps.broker-token-act.outputs.token != ''", revert['if'])
        self.assertIn('steps.broker-token-act.outputs.issuer', revert['env']['BROKER_ISSUER'])
        self.assertIn('steps.broker-token-act.outputs.app-slug', revert['env']['APP_SLUG'])
        record = next(s for s in STEPS if s['name'] == 'Record what the handler did')
        for step in (revert, record):
            token = step['env']['GH_TOKEN']
            self.assertTrue(token.startswith('${{ steps.app-token-act.outputs.token || '
                                             'steps.broker-token-act.outputs.token || '
                                             "(inputs.authority == 'workflow' && "))
            self.assertTrue(token.endswith(") || '' }}"))
        self.assertIn('no fresh Broker token; API writes refused', record['run'])

    def test_all_shell_programs_parse_and_composite_schema_omits_job_fields(self):
        for step in STEPS:
            self.assertNotIn('timeout-minutes', step)
            self.assertNotIn('secrets.', str(step))
            self.assertNotIn('job.workflow_sha', str(step))
            if 'run' in step:
                self.assertIn('bash', step['shell'])
                check = subprocess.run(['bash', '-n'], input=step['run'], text=True, capture_output=True)
                self.assertEqual(check.returncode, 0, step['name'] + check.stderr)
            else:
                self.assertRegex(step['uses'], r'^actions/create-github-app-token@[a-f0-9]{40}$')

    def test_top_level_projection_passes_actionlint_when_available(self):
        import shutil
        if not shutil.which('actionlint'):
            self.skipTest('actionlint not installed')
        inputs = {key: {'type': 'string', **{k: v for k, v in value.items() if k in ('default', 'required')}}
                  for key, value in ACTION['inputs'].items()}
        wrapper = {'name': 'adapter schema probe', 'on': {'workflow_call': {'inputs': inputs}},
                   'jobs': {'probe': {'runs-on': 'self-hosted', 'steps': STEPS}}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'workflow.yml'
            path.write_text(yaml.safe_dump(wrapper, sort_keys=False))
            result = subprocess.run(['actionlint', '-shellcheck=', '-pyflakes=', str(path)],
                                    text=True, capture_output=True, cwd=ROOT)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
