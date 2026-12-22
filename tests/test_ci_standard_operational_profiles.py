"""Semantic and profile tests for operational workflow contracts."""
import json
import unittest

from test_ci_standard import CS


class OperationalProfiles(unittest.TestCase):
    def fixture(self, name):
        ops = CS._AL._IP.OPS
        policy = CS.load_policy()
        repo = next(iter(policy['operational_profiles'][name]))
        events = {'workflow_dispatch': None}
        jobs = {}
        doc = {'on': events, 'permissions': {}, 'jobs': jobs}
        ids = ['canary']
        if name == 'deploy.yml':
            ids = ['release']
            events['workflow_run'] = {'workflows': ['Desk CI'], 'branches': ['main'], 'types': ['completed']}
            events['workflow_dispatch'] = {'inputs': {'target': {'options': ['preview']}}}
        elif name in ops.MOBILE:
            app, lane, ids = ops.MOBILE[name]
            if name != 'mobile-release.yml':
                events['push'] = {'branches': ['main']}
        else:
            events['schedule'] = [{'cron': '37 5 * * *'}]
        for jid in sorted(ids):
            steps = [{'uses': 'actions/checkout@' + 'a' * 40, 'with': {'persist-credentials': False}}]
            job = {'if': ops.MAIN, 'permissions': {'contents': 'read'}, 'runs-on': 'sylphx-linux-standard', 'steps': steps}
            jobs[jid] = job
            if name == 'deploy.yml':
                job['if'] = ops.HOST_GUARD
                job['env'] = {'RELEASE_SHA': '$' + '{{ github.event.workflow_run.head_sha || github.sha }}'}
            if name in ops.MOBILE:
                job['permissions']['id-token'] = 'write'
                ref = ops.BROKER + 'main'
                if name == 'mobile-release.yml':
                    job['environment'] = 'release'
                    ref = policy['broker_publish_policy']['broker_by_filename'][name]
                if jid == 'android-kvm-smoke':
                    job['if'] += ' && inputs.run_kvm_emulator'
                if jid == 'ios-build':
                    job['if'] += " && github.event_name == 'workflow_dispatch' && inputs.build_ios == true"
                steps.append({'uses': ref, 'with': {
                    'access-org': 'org_test', 'repository': 'SylphxAI/cargo-index', 'read-only': 'true',
                    'permissions': '{"contents":"read"}', 'ci-name': f'cargo-index-{app}-{lane}',
                    'trust-policy': f'orgs/org_test/trust_policies/cargo-index-{app}-read',
                }})
            steps.append({'run': 'echo fixture'})
        policy['operational_profiles'][name][repo] = ops.profile_digest(json.dumps(doc))
        return policy, repo, doc

    def test_operational_profiles_and_adversarial_changes(self):
        ip = CS._AL._IP
        for name in sorted(ip.OPS.CLASSES | {'mobile-release.yml'}):
            policy, repo, doc = self.fixture(name)
            check = ip.check_broker_publish_workflow if name == 'mobile-release.yml' else ip.check_operational
            text = json.dumps(doc)
            with self.subTest(name=name):
                self.assertEqual(check(name, text, policy, repo), [])
                self.assertTrue(check(name, text, policy, 'other/repository'))
                for invalid in ['{}', 'jobs: &x {}', 'jobs: []', 'jobs: {}\njobs: {}', text + '\n---\n{}']:
                    self.assertTrue(check(name, invalid, policy, repo))
                for before, after in [('echo fixture', 'echo changed'), ('echo fixture', '$' + '{{ secrets.EXTRA }}'),
                                      ('actions/checkout@', 'other/action@'), ('"persist-credentials": false', '"persist-credentials": true')]:
                    self.assertTrue(check(name, text.replace(before, after), policy, repo))
                # Probe semantic rules independently, without relying on the profile digest.
                edits = [lambda d, j: d.update(permissions={'contents': 'read'}),
                         lambda d, j: d['on'].update(pull_request_target=None),
                         lambda d, j: d['jobs'].update(extra={}),
                         lambda d, j: j.update({'if': j['if'] + ' || true'}),
                         lambda d, j: j['permissions'].update(issues='write'),
                         lambda d, j: j.update(secrets='inherit'),
                         lambda d, j: j['steps'][0]['with'].update({'persist-credentials': True})]
                if name in ip.OPS.MOBILE:
                    edits.extend([lambda d, j: j['steps'].pop(1),
                                  lambda d, j: j['steps'][1].update(uses=ip.OPS.BROKER + 'b' * 40),
                                  lambda d, j: j['steps'][1]['with'].update({'read-only': 'false'}),
                                  lambda d, j: j['steps'][1]['with'].update(repository='other/index'),
                                  lambda d, j: j['steps'][1]['with'].update(permissions='{}'),
                                  lambda d, j: j['steps'][1]['with'].update({'ci-name': 'other'})])
                if name == 'mobile-release.yml':
                    edits.extend([lambda d, j: d['on'].update(push={}), lambda d, j: j.pop('environment'),
                                  lambda d, j: j['steps'][1].update(uses=ip.OPS.BROKER + 'main')])
                elif name == 'deploy.yml':
                    edits.extend([lambda d, j: j['env'].update(RELEASE_SHA='main'),
                                  lambda d, j: d['on']['workflow_run'].update(branches=['dev']),
                                  lambda d, j: d['on']['workflow_dispatch']['inputs']['target'].update(options=['production'])])
                elif name in ip.OPS.MOBILE:
                    edits.append(lambda d, j: d['on']['push'].update(branches=['dev']))
                else:
                    edits.extend([lambda d, j: d['on'].pop('schedule'), lambda d, j: j['permissions'].update({'id-token': 'write'})])
                for edit in edits:
                    mutated = json.loads(text)
                    edit(mutated, next(iter(mutated['jobs'].values())))
                    self.assertTrue(ip.OPS._contract(name, mutated, policy), edit.__code__.co_firstlineno)
