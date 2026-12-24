"""Exercise production policy, including private callers via their run-body commitments."""
import hashlib
import subprocess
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
                self.assertIsNone(OPS.delivery_shape(text, repo, name))
                if repo == 'SylphxAI/craton':
                    self.assertTrue(OPS.delivery_shape(text, 'SylphxAI/other', name))
                    self.assertTrue(OPS.delivery_shape(text, repo, 'other.yml'))
                    for field in ('!inputs.dry-run', 'cargo-index-craton-publish', 'pull_requests'):
                        self.assertTrue(OPS.delivery_shape(text.replace(field, 'other'), repo, name))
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
                    self.assertTrue(OPS.delivery_shape(yaml.safe_dump(mutation), repo, name))
                    self.assertTrue(self.findings(repo, name, yaml.safe_dump(mutation)))
                self.assertTrue(self.findings('SylphxAI/unrelated', name, text))
        self.assertEqual(policy['delivery_profiles'], found)

    def findings(self, repo, name, text):
        classes = [k for k, v in CS.load_policy()['optional_class_workflows'].items() if name in v]
        self.assertEqual(len(classes), 1)
        files = {'.github/workflows/ci.yml': VALID_CI, '.github/workflows/' + name: text,
                 'sylphx.toml': '[ci]\nstandard="5-gate"\nformal="none"\nformal_reason="fixture"\nclasses=' + json.dumps(classes) + '\n'}
        return CS.full_tree_findings(_MemTree(files), set(files), repository=repo)

    def test_mcp_release_scope_and_rollout(self):
        path = '.github/workflows/release.yml'
        extra = '.github/workflows/unreviewed.yml'
        for project in ('mcp-kit', 'anymd'):
            fixture = json.loads((ROOT / f'{project}-release.json').read_text())
            repo, doc = fixture['repository'], fixture['workflow']
            expected = CS.load_policy()['delivery_profiles']['release.yml'][repo]
            # Same profile graph with committed script hashes, not the approved source.
            for job in doc['jobs'].values():
                for step in job.get('steps', []):
                    if 'run' in step:
                        step['run'] = step['run']['sha256']
            text = yaml.safe_dump(doc)
            self.assertEqual(OPS.profile_digest(text), expected)
            self.assertIsNone(OPS.delivery_shape(text, repo, 'release.yml'))
            self.assertTrue(OPS.delivery_shape(text, repo, 'other.yml'))
            self.assertTrue(OPS.delivery_shape(text, 'SylphxAI/unrelated', 'release.yml'))
            self.assertIn('source differs', OPS.delivery_contract(text, expected, repo, 'release.yml'))
            if project == 'mcp-kit':
                doc['jobs']['publish']['secrets'] = 'inherit'
            else:
                doc['jobs']['release']['with']['kit-ref'] = 'main'
            self.assertTrue(OPS.delivery_shape(yaml.safe_dump(doc), repo, 'release.yml'))

            # No standard opt-in: removal cannot disable the release contract.
            files = {path: text, '.github/workflows/ci.yml': VALID_CI,
                     'sylphx.toml': '[ci]\nclasses = ["release"]\nformal = "none"\nformal_reason = "fixture"\n'}
            for change, target, reason in (
                ({path: text + '# edit\n'}, path, 'source differs'),
                ({'sylphx.toml': '[ci]\n'}, path, 'declared together'),
                ({extra: text}, extra, 'allowlist'),
            ):
                with self.subTest(repo=repo, reason=reason):
                    head = {**files, **change}
                    rows = CS.findings(_MemTree(head), _MemTree(files), set(head), set(files), set(change), repository=repo)
                    self.assertTrue(any(r['path'] == target and reason in r['reason'] for r in rows), rows)

    def test_vcs_release_trust(self):
        fixture = json.loads((ROOT / 'vcs-release.json').read_text())
        doc = fixture['workflow']
        expected = CS.load_policy()['delivery_profiles']['release.yml']['SylphxAI/sylphx-vcs']
        jobs = doc['jobs']
        self.assertEqual(set(jobs), {'craton', 'build', 'qualify-verifier', 'qualify-self-ci', 'competitor-arena',
                                     'shadow-oci', 'validate-release', 'shadow-result'})
        inputs = doc['on']['workflow_dispatch']['inputs']
        self.assertEqual(set(inputs), {'mode', 'runner_label', 'expected_sha', 'release_authorized'})
        self.assertIn('shadow-oci', inputs['mode']['options'])
        self.assertIs(inputs['release_authorized']['default'], False)
        validation, verdict = jobs['validate-release'], jobs['shadow-result']
        self.assertEqual(jobs['craton']['needs'], 'validate-release')
        self.assertEqual(jobs['build']['needs'], 'craton')
        self.assertNotIn('inputs.', validation['if'])
        gate = validation['steps'][0]
        self.assertNotIn('if', gate)
        for ref, accepted in [('refs/heads/main', True), ('refs/heads/Main', False)]:
            result = subprocess.run(['bash', '-e', '-c', gate['run']], capture_output=True, env={
                'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_REF': ref, 'MODE': 'binaries',
            })
            self.assertEqual(result.returncode == 0, accepted)
        self.assertEqual(verdict['needs'], 'shadow-oci')
        self.assertIn("inputs.mode == 'shadow-oci' && !cancelled()", verdict['if'])
        for gate in (validation, verdict):
            self.assertEqual(gate['permissions'], {})
            self.assertEqual(len(gate['steps']), 1)
            self.assertNotIn('uses', gate['steps'][0])
            self.assertNotIn('secrets.', json.dumps(gate))
            self.assertNotIn('github.token', json.dumps(gate))
        shadow = jobs['shadow-oci']
        self.assertEqual(shadow['needs'], 'build')
        self.assertIn("needs.build.result == 'success'", shadow['if'])
        self.assertNotIn('push', shadow['if'])
        self.assertEqual(shadow['permissions'], {'contents': 'read', 'pull-requests': 'read', 'checks': 'read',
                                                  'actions': 'read', 'attestations': 'write', 'id-token': 'write'})
        for key in ('craton', 'build', 'shadow-oci'):
            for guard in ("inputs.mode == 'shadow-oci'", "github.repository_id == '1473073602'",
                          "github.event.repository.visibility == 'private'", "github.run_attempt == '1'",
                          'inputs.release_authorized', 'inputs.expected_sha == github.sha'):
                self.assertIn(guard, jobs[key]['if'])
        prepare = shadow['steps'][1]['env']
        self.assertEqual(prepare['EXPECTED_SHA'], '${{ inputs.expected_sha }}')
        for output in ('archive_sha256', 'artifact_id', 'artifact_digest'):
            self.assertIn(output, jobs['build']['outputs'])
            self.assertEqual(prepare[output.upper()], '${{ needs.build.outputs.' + output + ' }}')
        for key, job in jobs.items():
            self.assertTrue(job['if'].startswith('github.ref_protected && '))
            self.assertIn("github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main'", job['if'])
            if key not in ('craton', 'shadow-oci', 'validate-release', 'shadow-result'):
                self.assertEqual(job['permissions'], {'contents': 'read'})
            for step in job.get('steps', []):
                if 'run' in step:
                    body = step['run']
                    step['run'] = (body.get('output', body['sha256']) if isinstance(body, dict)
                                   else hashlib.sha256(body.encode()).hexdigest())
        self.assertEqual(OPS.profile_digest(yaml.safe_dump(doc)), expected)
        # Even shape-valid edits must invalidate the reviewed commitment.
        for obj, field, replacement in (
            (validation, 'permissions', {'id-token': 'write'}),
            (validation['steps'][0], 'run', '0' * 64),
            (jobs['craton'], 'needs', []),
            (verdict, 'if', verdict['if'].replace('!cancelled()', 'success()')),
            (prepare, 'ARTIFACT_ID', '${{ inputs.release_run }}'),
            (shadow, 'needs', 'craton'),
            (shadow, 'if', shadow['if'].replace('inputs.release_authorized', 'true')),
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
