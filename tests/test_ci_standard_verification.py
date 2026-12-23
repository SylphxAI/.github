"""Verification identities require both job-scoped authority and a reviewed workflow."""
import json
import unittest

from tests.test_ci_standard import CS, VALID_CI, _MemTree

OPS = CS._AL._IP.OPS


class Verification(unittest.TestCase):
    def test_verification_contracts(self):
        for name in OPS.VERIFICATION:
            events = {'push': {'branches': ['master']}, 'schedule': [], 'workflow_dispatch': None}
            keys = [
                'plan', 'extension-extended', 'large-library', 'web-container-full', 'verified', 'bench']
            jobs = {k: {'permissions': dict(OPS.READ), 'steps': [{'run': 'echo reviewed'}]} for k in keys}
            jobs['plan']['permissions'].update(actions='read', checks='read')
            doc = {'jobs': jobs, 'on': events, 'permissions': {}}
            policy = CS.load_policy()
            repo = 'SylphxAI/pixzy'
            text = json.dumps(doc)
            path = '.github/workflows/' + name
            cls = next(k for k, v in policy['optional_class_workflows'].items() if name in v)
            files = {path: text, '.github/workflows/ci.yml': VALID_CI,
                     'sylphx.toml': f'[ci]\nstandard="5-gate"\nclasses=["{cls}"]\n'}
            rows = CS.full_tree_findings(_MemTree(files), set(files), repository=repo)
            self.assertTrue(any(r['path'] == path and 'unreviewed' in r['reason'] for r in rows))
            policy['operational_profiles'][name] = {repo: OPS.profile_digest(text)}
            check = CS._AL._IP.check_operational
            self.assertFalse(check(path, text, policy, repo))
            self.assertTrue(check(path, text, policy, 'other/repository'))
            self.assertTrue(check(path, text.replace('echo reviewed', 'true'), policy, repo))
            events['pull_request_target'] = None
            self.assertTrue(OPS._contract(name, doc, policy))
            del events['pull_request_target']
            jobs[keys[0]]['permissions']['id-token'] = 'write'
            self.assertTrue(OPS._contract(name, doc, policy))
            del jobs[keys[0]]['permissions']['id-token']
            del jobs['verified']
            self.assertTrue(OPS._contract(name, doc, policy))
