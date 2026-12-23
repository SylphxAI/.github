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

    def test_vcs_release_trust(self):
        fixture = json.loads((ROOT / 'vcs-release.json').read_text())
        doc = fixture['workflow']
        expected = CS.load_policy()['delivery_profiles']['release.yml']['SylphxAI/sylphx-vcs']
        jobs = doc['jobs']
        self.assertEqual(set(jobs), {'craton', 'build', 'qualify-verifier', 'qualify-self-ci', 'competitor-arena'})
        self.assertEqual(set(doc['on']['workflow_dispatch']['inputs']), {'mode', 'runner_label'})
        for key, job in jobs.items():
            self.assertTrue(job['if'].startswith('github.ref_protected && '))
            self.assertIn("github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main'", job['if'])
            if key != 'craton':
                self.assertEqual(job['permissions'], {'contents': 'read'})
            for step in job.get('steps', []):
                if 'run' in step:
                    step['run'] = step['run']['sha256']
        self.assertEqual(OPS.profile_digest(yaml.safe_dump(doc)), expected)
        # Even shape-valid edits must invalidate the reviewed commitment.
        for obj, field, replacement in (
            (jobs['craton'], 'uses', jobs['craton']['uses'].split('@')[0] + '@main'),
            (jobs['build'], 'if', jobs['build']['if'] + ' || always()'),
            (jobs['build']['steps'][3]['with'], 'run-id', '123'),
            (jobs['build']['steps'][4], 'run', '0' * 64),
        ):
            before = obj.copy()
            obj[field] = replacement
            self.assertNotEqual(OPS.profile_digest(yaml.safe_dump(doc)), expected)
            obj.clear()
            obj.update(before)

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
