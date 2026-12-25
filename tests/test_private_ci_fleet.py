import contextlib
import io
import json
import sys
import tempfile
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
    return {'data': {'organization': {'viewerCanAdminister': True, 'active': {'totalCount': 1}, 'repositories': repos}}}


class Fleet(unittest.TestCase):
    def test_inventory(self):
        replies = [page('a', more=True), page('b', archived=True), {'owned_private_repos': 2, 'public_repos': 0}]
        with patch.object(audit, 'api', side_effect=replies) as api:
            rows, coverage, seen = audit.inventory('org')
            self.assertIn('cursor=next', api.call_args_list[1].args)
        self.assertEqual({'org/a': SHA}, rows)
        self.assertEqual({'org/a', 'org/b'}, seen)
        self.assertEqual('complete', coverage['status'])

    def test_no_partial_success(self):
        limited = page('a', 1)
        limited['data']['organization']['viewerCanAdminister'] = False
        for replies in ([limited, {'public_repos': 0}], [page('a')], [page('a', more=True), page('A')], [TimeoutError()],
                        [page('a', 1), {}], [page('a', 1), {'owned_private_repos': 2, 'public_repos': 0}]):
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

    def test_source_guard_distinguishes_queue_from_retired_or_ordinary_labels(self):
        for label in ('sylphx-linux-standard', 'sylphx-linux-small-merge', 'sylphx-linux-control'):
            with self.subTest(label=label):
                result = self.scan({'ci.yml': TEMPLATE.replace('sylphx-linux-merge', label)})
                self.assertEqual('unsafe', result['source_guard'])
                self.assertEqual('drift', result['status'])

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

    def test_hands_off(self):
        policy = dict(exemptions=[{'class': 'hands-off', 'repos': ['org/Example']}])
        with patch.object(audit, 'POLICY', policy), patch.object(audit.spend, 'commit_workflows') as fetch:
            self.assertEqual('hands-off', audit.inspect(('org/example', SHA))[1]['status'])
            fetch.assert_not_called()

    def test_billing(self):
        item = dict(date='2026-01-02', organizationName='org', repositoryName='Private', product='actions',
                    unitType='Minutes', quantity=5, grossAmount=0.03, netAmount=0)

        def measure(items):
            with patch.object(audit, 'api', return_value={'usageItems': items}):
                return audit.metering('org', ['org/private'], {'org/private', 'org/public'}, '2026-01')

        other = [dict(item, repositoryName='public'), dict(item, unitType='GigabyteHours')]
        self.assertEqual('0', measure(other)['org/private']['minutes'])
        self.assertEqual(dict(minutes='10', gross_usd='0.06', net_usd='0'),
                         measure(other + [item, item])['org/private'])
        for bad in ([], [dict(item, repositoryName='unknown')], [dict(item, quantity=-1)],
                    [dict(item, date='2026-02-01')], [dict(item, unitType='unknown')]):
            with self.assertRaises(ValueError):
                measure(bad)

    def test_private_cli(self):
        private = 'org/not-for-logs'
        usage = {private: dict(minutes='0', gross_usd='0', net_usd='0')}
        inventory = ({private: SHA}, dict(status='complete'), {private})
        with tempfile.TemporaryDirectory() as tmp, patch.object(audit.os, 'dup2'), \
             patch.object(audit, 'POLICY', dict(orgs=['org'], exemptions=[])), \
             patch.object(audit, 'inventory', return_value=inventory), \
             patch.object(audit.spend, 'commit_workflows', return_value={'ci.yml': TEMPLATE}) as read, \
             patch.object(audit, 'config', return_value=None), \
             patch.object(audit.library, 'library_findings', return_value=[]) as shared, \
             patch.object(audit, 'metering', return_value=usage) as meter:
            def run(label, code):
                path = Path(tmp) / label
                stdout = io.StringIO()
                with patch.object(sys, 'argv', ['audit', str(path)]), contextlib.redirect_stdout(stdout):
                    self.assertEqual(code, audit.main())
                self.assertNotIn(private, stdout.getvalue())
                self.assertNotIn(SHA, stdout.getvalue())
                self.assertEqual(0o600, path.stat().st_mode & 0o777)
                return path.read_text()

            clean = run('clean', 0)
            self.assertEqual(clean, run('repeat', 0))
            self.assertEqual(clean, run('clean', 2))  # never overwrite
            shared.return_value = ['unsafe']
            run('library', 1)
            shared.return_value = []
            inventory[1]['status'] = 'incomplete'
            run('partial', 1)
            inventory[1]['status'] = 'complete'
            usage[private]['minutes'] = '5'
            self.assertEqual('drift', json.loads(run('discounted', 1))['summary']['metering'])
            meter.side_effect = TimeoutError(private)
            self.assertEqual('unknown', json.loads(run('unknown', 1))['summary']['metering'])
            meter.side_effect = None
            usage[private]['minutes'] = '0'
            read.side_effect = PermissionError(private)
            self.assertEqual('workflow-read', json.loads(run('denied', 1))['repositories'][private]['stage'])
            inventory[0].clear()
            run('empty', 1)
