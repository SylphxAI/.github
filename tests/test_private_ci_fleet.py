import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import private_ci_fleet as audit

SHA = 'a' * 40
TEMPLATE = (ROOT / 'workflow-templates/standard-ci.yml').read_text()


def page(name, total=2, more=False, archived=False):
    row = dict(nameWithOwner='org/' + name, visibility='PRIVATE', isArchived=archived,
               defaultBranchRef={'target': {'oid': SHA}})
    repos = dict(nodes=[row], totalCount=total, pageInfo=dict(hasNextPage=more, endCursor='next'))
    return {'data': {'organization': {'repositories': repos}}}


class Fleet(unittest.TestCase):
    def test_inventory(self):
        replies = [page('a', more=True), page('b', archived=True), {'owned_private_repos': 2}]
        with patch.object(audit, 'api', side_effect=replies) as api:
            rows, coverage = audit.inventory('org')
            self.assertIn('cursor=next', api.call_args_list[1].args)
        self.assertEqual({'org/a': SHA}, rows)
        self.assertEqual('complete', coverage['status'])

    def test_no_partial_success(self):
        for replies in ([page('a')], [page('a', more=True), page('A')], [TimeoutError()],
                        [page('a', 1), {}], [page('a', 1), {'owned_private_repos': 2}]):
            with patch.object(audit, 'api', side_effect=replies):
                self.assertNotEqual('complete', audit.inventory('org')[1]['status'])

    def scan(self, files, manifest=None):
        with patch.object(audit.spend, 'commit_workflows', return_value=files), \
             patch.object(audit, 'config', return_value=manifest):
            return audit.inspect(('org/example', SHA))[1]

    def test_template_and_drift(self):
        result = self.scan({'ci.yml': TEMPLATE})
        self.assertEqual('pass', result['status'])
        self.assertEqual(['ci-range', 'tree-verified-check'], [x[-1] for x in result['adoption']])
        drift = self.scan({'ci.yml': TEMPLATE, 'extra.yaml': 'on: push\njobs: {build: {runs-on: ubuntu-latest}}'})
        self.assertEqual('drift', drift['status'])
        self.assertEqual(['extra.yaml'], drift['extra'])
        self.assertEqual('unsafe', drift['source_guard'])
        self.assertEqual('drift', self.scan({'ci.yml': TEMPLATE}, 'invalid')['status'])

    def test_no_text_matches(self):
        text = f'on: push\njobs:\n  build:\n    runs-on: self-hosted\n    steps:\n      - run: echo {audit.BASE}actions/run-store@main'
        self.assertEqual([], self.scan({'ci.yml': text})['adoption'])
        self.assertEqual('run-store', self.scan({'ci.yml': text.replace('run: echo', 'uses:')})['adoption'][0][-1])

    def test_missing_and_invalid(self):
        self.assertEqual('drift', self.scan({})['status'])
        for text in ('jobs: [', 'jobs: {}', TEMPLATE + '\nJobs: {}', TEMPLATE.replace('standard-ci.yml', 'missing.yml')):
            self.assertEqual('uninspectable', self.scan({'ci.yml': text})['status'])
        with patch.object(audit.spend, 'commit_workflows') as fetch:
            self.assertEqual('uninspectable', audit.inspect(('org/example', None))[1]['status'])
            fetch.assert_not_called()
