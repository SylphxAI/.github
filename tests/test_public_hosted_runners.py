"""Hosted CI requires a public repository; self-hosted CI works in either visibility."""
from pathlib import Path
import sys
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from merge_lane import expression, runner_evaluations, merge_lane_findings

WORKFLOWS = {p.name: p.read_text() for p in (ROOT / '.github/workflows').glob('*.yml')}


class PublicHostedRunners(unittest.TestCase):
    def assert_public_runner_route(self, route):
        self.assertEqual(route.errors, ())
        expected = 'ubuntu-latest'
        # Maintenance jobs with an explicit self-hosted-only requirement.
        if (route.file, route.job) == ('actions-cache-prune.yml', 'prune'):
            expected = 'sylphx-linux-standard'
        if (route.file, route.job) in {('repository-baseline.yml', 'reconcile'),
                                      ('circuit-breaker-audit.yml', 'audit')}:
            expected = 'sylphx-linux-control'
        self.assertEqual(route.values, {expected})

    def test_all_reachable_own_jobs_are_hosted_only_when_public(self):
        public = runner_evaluations(WORKFLOWS, private=False)
        self.assertTrue(public)
        self.assertTrue({'pull_request', 'merge_group', 'push', 'workflow_dispatch'} <=
                        {e.event for e in public})
        for route in public:
            with self.subTest(file=route.file, job=route.job, event=route.event):
                self.assert_public_runner_route(route)
        private = runner_evaluations(WORKFLOWS, private=True)
        self.assertTrue(private)
        for route in private:
            with self.subTest(file=route.file, job=route.job, event=route.event):
                self.assertEqual(route.errors, ())
                self.assertTrue(route.values)
                self.assertTrue(all(label.startswith('sylphx-linux-') for label in route.values))
        self.assertEqual(merge_lane_findings(WORKFLOWS, private=False, org='SylphxAI',
                                            check_all_events=True), [])

    def test_private_lightweight_guards_use_control_even_without_visibility_payload(self):
        guards = {'stack', 'project-control', 'template-plan', 'template-verdict', 'ci-ok'}
        workflow = 'project-control.yml'
        for payload in (True, False):
            routes = [route for route in runner_evaluations({workflow: WORKFLOWS[workflow]}, private=True,
                                                           repository_present=payload, org='SylphxAI')
                      if route.job in guards]
            self.assertEqual({route.job for route in routes if route.event == 'merge_group'}, guards)
            for route in routes:
                with self.subTest(payload=payload, job=route.job, event=route.event):
                    self.assertEqual(route.errors, ())
                    expected = 'sylphx-linux-control-merge' if route.event == 'merge_group' else 'sylphx-linux-control'
                    possible = {expected}
                    if route.event in ('push', 'workflow_dispatch'):
                        possible.add('sylphx-linux-control-merge')
                    self.assertEqual(route.values, possible)

    def test_reusable_control_selectors_respect_caller_context_and_input(self):
        control = 'sylphx-linux-control'
        merge = 'sylphx-linux-control-merge'
        hosted = 'ubuntu-latest'
        for workflow, job, requests, public_hosted in (
                ('live-surface-oracle', 'oracle', ('',), True),
                ('shared-baseline-check', 'baseline', ('',), True),
                ('circuit-breaker-audit', 'audit', ('',), False),
                ('app-fast-ci', 'plan', (control, hosted), False),
                ('changes', 'changes', (control, merge, hosted), False),
                ('image-lane', 'preflight', (control, hosted), False),
                ('image-lane', 'publish', (control, merge), False),
                ('image-lane', 'pull-probe', (control, merge), False),
                ('image-attest-lane', 'attest', (control,), False)):
            selector = yaml.safe_load(WORKFLOWS[workflow + '.yml'])['jobs'][job]['runs-on']
            for owner, event, visibility, label in (
                    ('SylphxAI', 'merge_group', 'private', merge),
                    ('Cubeage', 'merge_group', 'internal', merge),
                    ('EpiowAI', 'merge_group', None, merge),
                    ('OzyrixLtd', 'merge_group', '', merge),
                    ('Unknown', 'merge_group', 'private', control),
                    ('Cubeage', 'merge_group', 'public', control),
                    ('SylphxAI', 'pull_request', 'private', control),
                    ('SylphxAI', 'workflow_dispatch', 'private', merge),
                    ('Cubeage', 'push', 'private', merge)):
                for requested in requests:
                    with self.subTest(job=job, owner=owner, event=event, visibility=visibility, requested=requested):
                        context = {'github.event.repository.visibility': {visibility},
                                   'github.event_name': {event}, 'github.repository_owner': {owner},
                                   'github.ref': {'refs/heads/main'}, 'github.ref_protected': {True},
                                   'inputs.runner': {requested}, 'inputs.runner-class': {requested}}
                        opt_in = workflow in ('app-fast-ci', 'changes') and requested == hosted
                        expected = hosted if visibility == 'public' and (public_hosted or opt_in) else label
                        self.assertEqual(expression(selector, context), {expected})

    def test_public_policy_rejects_an_unconditional_self_hosted_consumer(self):
        workflow = yaml.load(WORKFLOWS['project-control.yml'], Loader=yaml.BaseLoader)
        workflow['jobs']['ci-range-consumer']['runs-on'] = 'sylphx-linux-standard'
        mutated = {**WORKFLOWS, 'project-control.yml': yaml.safe_dump(workflow)}
        routes = [route for route in runner_evaluations(mutated, private=False)
                  if (route.file, route.job) == ('project-control.yml', 'ci-range-consumer')]
        self.assertTrue(routes)
        for route in routes:
            with self.subTest(event=route.event):
                self.assertEqual(route.errors, ())
                self.assertEqual(route.values, {'sylphx-linux-standard'})
                with self.assertRaises(AssertionError):
                    self.assert_public_runner_route(route)

    def test_ci_range_consumer_uses_hosted_only_with_affirmative_public_visibility(self):
        for private, payload in ((False, True), (True, True), (True, False)):
            routes = [route for route in runner_evaluations(WORKFLOWS, private=private,
                                                           repository_present=payload)
                      if route.file == 'project-control.yml' and route.job == 'ci-range-consumer']
            self.assertEqual({route.event for route in routes},
                             {'pull_request', 'merge_group', 'push', 'workflow_dispatch'})
            for route in routes:
                with self.subTest(private=private, payload=payload, event=route.event):
                    self.assertEqual(route.errors, ())
                    expected = ('ubuntu-latest' if not private else 'sylphx-linux-standard')
                    possible = {expected}
                    if route.event in ('push', 'workflow_dispatch'):
                        possible.add('sylphx-linux-control-merge')
                    self.assertEqual(route.values, possible)

    def test_cache_retention_always_uses_self_hosted_lane(self):
        workflow = 'actions-cache-prune.yml'
        for private in (False, True):
            routes = [route for route in runner_evaluations(WORKFLOWS, private=private, org='SylphxAI')
                      if route.file == workflow and route.job == 'prune']
            self.assertEqual({route.event for route in routes}, {'schedule', 'workflow_dispatch'})
            for route in routes:
                with self.subTest(private=private, event=route.event):
                    self.assertEqual(route.errors, ())
                    self.assertEqual(route.values, {'sylphx-linux-standard'})

    def test_rust_call_without_override_preserves_canonical_size_on_every_event(self):
        # R8: merge_group must keep the requested size without a retired alias.
        for private in (False, True):
            for size in ('small', 'standard', 'large', 'large-main', 'xlarge', '2xlarge'):
                for event in ('pull_request', 'merge_group', 'workflow_dispatch', 'push'):
                    caller = f'''on: {event}
jobs:
  rust:
    uses: ./.github/workflows/rust-ci.yml
    with:
      runner-class: {size}
'''
                    route, = runner_evaluations({'caller.yml': caller,
                                                 'rust-ci.yml': WORKFLOWS['rust-ci.yml']}, private=private)
                    self.assertEqual(route.event, event)
                    self.assertEqual(route.errors, ())
                    self.assertEqual(route.values, {f'sylphx-linux-{size}'})

    def test_private_call_cannot_select_hosted_even_with_override(self):
        for private in (False, True):
            for override in ('ubuntu-latest', 'ubuntu-24.04-16core', 'macos-latest', 'sylphx-linux-xlarge', ''):
                caller = f'''on: [pull_request, merge_group]
jobs:
  rust:
    uses: ./.github/workflows/rust-ci.yml
    with:
      runs-on: '{override}'
'''
                routes = runner_evaluations({'caller.yml': caller,
                                             'rust-ci.yml': WORKFLOWS['rust-ci.yml']}, private=private)
                for route in routes:
                    expected = 'ubuntu-latest' if not private and override == 'ubuntu-latest' else 'sylphx-linux-standard'
                    self.assertEqual(route.errors, ())
                    possible = {expected}
                    if route.event in ('push', 'workflow_dispatch'):
                        possible.add('sylphx-linux-control-merge')
                    self.assertEqual(route.values, possible)


if __name__ == '__main__':
    unittest.main()
