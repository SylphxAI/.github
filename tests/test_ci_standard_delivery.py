"""Exercise production policy, including private callers via their run-body commitments."""
import hashlib
import json
from pathlib import Path
import unittest

import yaml

from test_ci_standard import CS, VALID_CI, _MemTree

ROOT = Path(__file__).resolve().parents[1] / 'policy/delivery'
OPS = CS._AL._IP.OPS


class Delivery(unittest.TestCase):
    def test_consumers(self):
        policy = CS.load_policy()
        found = {}
        for path in sorted(ROOT.glob('*.json')):
            with self.subTest(path=path.name):
                fixture = json.loads(path.read_text())
                repo, name = fixture['repository'], fixture['filename']
                doc = fixture['workflow']
                self.assertRegex(fixture['revision'], r'^[0-9a-f]{40}$')
                private = False
                for job in doc['jobs'].values():
                    for item in [job, *job.get('steps', [])]:
                        env = item.get('env', {})
                        for key in OPS.COMMITTED_ENV.intersection(env):
                            private = True
                            env[key] = env[key]['sha256']
                    for step in job.get('steps', []):
                        body = step.get('run')
                        if isinstance(body, dict):
                            private = True
                            step['run'] = body.get('output', body['sha256'])
                        elif body:
                            step['run'] = hashlib.sha256(body.encode()).hexdigest()
                text = yaml.safe_dump(doc, sort_keys=False)
                found.setdefault(name, {})[repo] = OPS.profile_digest(text)
                self.assertIsNone(OPS.delivery_shape(text))
                if not private:
                    original = json.loads(path.read_text())['workflow']
                    self.assertFalse(self.findings(repo, name, yaml.safe_dump(original)))
                    self.assertTrue(self.findings('SylphxAI/unrelated', name, yaml.safe_dump(original)))
                    for job in original['jobs'].values():
                        for step in job.get('steps', []):
                            if '/run-store@' in step.get('uses', '') and step['with']['mode'] == 'get':
                                step['with']['run-id'] = '123'
                                self.assertTrue(self.findings(repo, name, yaml.safe_dump(original)))
                                del step['with']['run-id']
                        guard = job['if']
                        job['if'] = 'always()'
                        self.assertTrue(self.findings(repo, name, yaml.safe_dump(original)))
                        job['if'] = guard
                for mutation in (
                    dict(doc, permissions='write-all'), dict(doc, on={'pull_request_target': None}),
                    dict(doc, jobs={**doc['jobs'], 'ci-ok': {'run': 'true'}}),
                ):
                    self.assertTrue(OPS.delivery_shape(yaml.safe_dump(mutation)))
                    self.assertTrue(self.findings(repo, name, yaml.safe_dump(mutation)))
                self.assertTrue(self.findings('SylphxAI/unrelated', name, text))
        self.assertEqual(policy['delivery_profiles'], found)

    def findings(self, repo, name, text):
        classes = [k for k, v in CS.load_policy()['optional_class_workflows'].items() if name in v]
        self.assertEqual(len(classes), 1)
        files = {'.github/workflows/ci.yml': VALID_CI, '.github/workflows/' + name: text,
                 'sylphx.toml': '[ci]\nstandard="5-gate"\nformal="none"\nformal_reason="fixture"\nclasses=' + json.dumps(classes) + '\n'}
        return CS.full_tree_findings(_MemTree(files), set(files), repository=repo)

    def test_luzzy_authority(self):
        for profile in ('verify', 'parity-capture'):
            doc = json.loads((ROOT / (profile + '.json')).read_text())['workflow']
            jobs = doc['jobs']
            oidc = {k for k, j in jobs.items() if 'id-token' in j.get('permissions', {})}
            self.assertEqual(oidc, {'rust', 'e2e'} if profile == 'verify' else set())
            for k in oidc:
                self.assertEqual(jobs[k]['permissions'], {'contents': 'read', 'id-token': 'write'})
                self.assertIn('SylphxAI/.github/.github/actions/rust-sccache@main',
                              [step.get('uses') for step in jobs[k]['steps']])
            if profile == 'verify':
                self.assertEqual(set(doc['on']), {'push', 'schedule', 'workflow_dispatch'})
                self.assertEqual(set(jobs['verified']['needs']), set(jobs) - {'verified'})

    def test_fixture_commitments(self):
        import runpy
        render = runpy.run_path(str(Path(OPS.__file__).with_name("delivery.py")))["render"]
        for index in (-1, 0):
            def workflow(value):
                job = {'steps': [{}]}
                item = job if index == -1 else job['steps'][index]
                item['env'] = {'DATABASE_URL': value}
                return {'jobs': {'test': job}}

            committed = hashlib.sha256(b'fixture').hexdigest()
            spec = {'source_step': index, 'sha256': committed}
            profile = {'revision': 'test', 'workflow': workflow(spec)}
            with self.assertRaises(ValueError):
                render(profile, workflow('changed'))
            text = yaml.safe_dump(render(profile, workflow('fixture')))
            self.assertEqual(OPS.delivery_digest(text), OPS.profile_digest(yaml.safe_dump(workflow(committed))))
            self.assertNotEqual(OPS.delivery_digest(text), OPS.delivery_digest(text.replace('fixture', 'changed')))

    def test_same_release_substitution(self):
        import subprocess
        import tempfile

        for key in ('store-publish', 'bootstrap-amo'):
            jobs = json.loads((ROOT / (key + '.json')).read_text())['workflow']['jobs']
            script = next(step['run'] for job in jobs.values() for step in job['steps']
                          if 'for file in google-' in step.get('run', ''))
            self.assertIn('gh attestation verify SHA256SUMS', script.split('for file')[0])
            check = next(line for line in script.splitlines() if 'grep -Fx' in line)
            with tempfile.TemporaryDirectory() as tmp:
                file = Path(tmp) / 'google-photos-delete-tool-firefox.zip'
                file.write_bytes(b'production')
                (Path(tmp) / 'SHA256SUMS').write_bytes(subprocess.check_output(
                    ['sha256sum', file.name], cwd=tmp))
                for data, accepted in [(b'production', True), (b'test mode', False)]:
                    file.write_bytes(data)
                    result = subprocess.run(['bash', '-ec', 'file=$1; ' + check, 'check', file.name],
                                            cwd=tmp, capture_output=True)
                    self.assertEqual(result.returncode == 0, accepted)

    def test_tryit_release_prerequisite_and_verify_authority(self):
        def profile(name):
            return json.loads((ROOT / (name + '.json')).read_text())['workflow']

        mobile = profile('mobile')['jobs']
        self.assertEqual(mobile['ios']['needs'], 'native-ci')
        self.assertEqual(mobile['native-ci']['permissions'], {'contents': 'read'})
        self.assertNotIn('environment', mobile['native-ci'])
        self.assertEqual(mobile['ios']['environment'], 'mobile-release')
        verify = profile('tryit-verify')
        self.assertEqual(set(verify['on']), {'push', 'schedule', 'workflow_dispatch'})
        self.assertEqual(verify['on']['push'], {'branches': ['main']})
        self.assertEqual(verify['permissions'], {})
        jobs = verify['jobs']
        self.assertIn('always()', jobs['verified']['if'])
        self.assertEqual(set(jobs['verified']['needs']), set(jobs) - {'audit', 'verified'})
        for name, job in jobs.items():
            self.assertTrue(job['if'].startswith("github.ref_protected && github.ref == 'refs/heads/main'"))
            writes = {k for k, v in job['permissions'].items() if v != 'read'}
            actions = {step.get('uses', '').split('/')[-1] for step in job['steps']}
            oidc = actions & {'broker-write-token@main', 'run-store@main'}
            self.assertEqual(writes, {'id-token'} if oidc else set(), name)
            if oidc:
                self.assertEqual(job['permissions']['id-token'], 'write')
        self.assertTrue(OPS.delivery_shape(yaml.safe_dump(dict(verify, on={'pull_request': None}))))
        jobs['build']['steps'][0]['with']['persist-credentials'] = True
        self.assertIn('credential-free', OPS.delivery_shape(yaml.safe_dump(verify)))
