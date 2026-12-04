import sys
import unittest
from unittest.mock import patch

from tests.red_main_programs import PROGRAMS

sys.path.insert(0, str(PROGRAMS))
try:
    import freshness
finally:
    sys.path.remove(str(PROGRAMS))

RED, HEALED, TIP = (digit * 40 for digit in 'abc')
REPO = 'example/product'
SCOPE = (REPO, 'main', 'verify.yml', 'verified')


class FreshnessTest(unittest.TestCase):
    def assessment(self, runs, jobs=None, *, end=TIP, authenticate=True):
        def api(path):
            if '/compare/' in path:
                return {'status': 'ahead', 'total_commits': 2, 'merge_base_commit': {'sha': RED},
                        'commits': [{'sha': HEALED, 'parents': [{'sha': RED}]},
                                    {'sha': TIP, 'parents': [{'sha': HEALED}]}]}
            if path.endswith('/actions/runs/42'):
                return {'id': 42, 'head_sha': RED}
            raise AssertionError(path)

        original = {'name': 'Product tests', 'status': 'completed', 'conclusion': 'failure'}
        by_sha = {sha: {'head_sha': sha, 'id': n} for n, sha in enumerate(runs, 71)}
        with patch.object(freshness, 'trunk_tip', side_effect=[TIP, end]), \
             patch.object(freshness.proof, 'api', side_effect=api), \
             patch.object(freshness.proof, 'push_runs', side_effect=lambda *a: [by_sha[a[-1]]] if a[-1] in runs else []), \
             patch.object(freshness.proof, 'producer_origin', return_value='eligible'), \
             patch.object(freshness.proof, 'checked_verdict', side_effect=lambda r, *a: runs[r['head_sha']]), \
             patch.object(freshness.proof, 'sha_verdict', return_value='failure'), \
             patch.object(freshness.proof, 'authenticated_job', return_value=authenticate), \
             patch.object(freshness, 'jobs', side_effect=lambda _, run: [original] if run['id'] == 42 else (jobs or {}).get(run['head_sha'], [])):
            return freshness.assess(*SCOPE, RED, '42', ('Product tests',))

    def test_intermediate_verified_pass_voids_original_revert_even_if_tip_red(self):
        self.assertEqual(self.assessment({HEALED: 'success', TIP: 'failure'}), ('stale', HEALED))

    def test_authenticated_traced_lane_can_heal_before_aggregate_success(self):
        jobs = {TIP: [{'name': 'Product tests', 'status': 'completed', 'conclusion': 'success'}]}
        self.assertEqual(self.assessment({TIP: 'failure'}, jobs), ('stale', TIP))
        self.assertEqual(self.assessment({TIP: 'failure'}, jobs, authenticate=False), ('unknown', TIP))

    def test_original_lane_still_red_and_no_recovery_allows_revert(self):
        jobs = {TIP: [{'name': 'Product tests', 'status': 'completed', 'conclusion': 'failure'}]}
        self.assertEqual(self.assessment({TIP: 'failure'}, jobs), ('current', TIP))

    def test_skipped_lane_and_moving_trunk_are_not_recovery(self):
        jobs = {TIP: [{'name': 'Product tests', 'status': 'completed', 'conclusion': 'skipped'}]}
        self.assertEqual(self.assessment({TIP: 'failure'}, jobs), ('unknown', TIP))
        self.assertEqual(self.assessment({TIP: 'success'}, end='d' * 40), ('unknown', TIP))

    def test_non_ancestor_never_authorizes_revert(self):
        with patch.object(freshness.proof, 'api', return_value={'status': 'diverged'}):
            with self.assertRaises(ValueError):
                freshness.descendants(REPO, RED, TIP)

    def revert(self):
        identity = {'id': 22, 'full_name': REPO}
        return {'number': 9, 'node_id': 'PR_9', 'state': 'open',
                'user': {'login': 'builder[bot]', 'type': 'Bot'},
                'base': {'ref': 'main', 'repo': identity},
                'head': {'ref': f'auto-revert/{RED[:9]}-101-1', 'repo': identity},
                'body': f'The verify workflow failed on `main` at `{RED}` in lane(s) `Product tests`.\n'
                        f'- verify run: https://github.com/{REPO}/actions/runs/42\n'}

    def test_owned_stale_revert_is_disarmed_dequeued_and_closed_in_order(self):
        calls = []
        states = iter([{'autoMergeRequest': {}, 'isInMergeQueue': True},
                       {'autoMergeRequest': None, 'isInMergeQueue': True},
                       {'autoMergeRequest': None, 'isInMergeQueue': False}])

        def forge(*args):
            calls.append(args[0])
            return ({'number': 9, 'state': 'closed', 'merged': False}
                    if args[:2] == ('--method', 'PATCH') else self.revert())

        def gql(query, *args):
            if 'disablePullRequestAutoMerge' in query:
                calls.append('disable')
                return {'disablePullRequestAutoMerge': {'pullRequest': {'number': 9}}}
            calls.append('dequeue')
            return {'dequeuePullRequest': {'mergeQueueEntry': {'id': 'MQ_9'}}}

        with patch.object(freshness, 'forge', side_effect=forge), \
             patch.object(freshness, 'queue_state', side_effect=lambda *a: next(states)), \
             patch.object(freshness, 'gql', side_effect=gql):
            freshness.retire(REPO, 'main', 'builder', 9, (RED, '42', ()), HEALED)
        self.assertEqual(calls, [f'repos/{REPO}/pulls/9', 'disable', 'dequeue', '--method', '--method'])

    def test_spoofed_revert_is_not_closed(self):
        pr = self.revert()
        pr['user'] = {'login': 'member', 'type': 'User'}
        with patch.object(freshness, 'forge', return_value=pr) as forge:
            with self.assertRaises(ValueError):
                freshness.retire(REPO, 'main', 'builder', 9, (RED, '42', ()), HEALED)
        forge.assert_called_once_with(f'repos/{REPO}/pulls/9')
