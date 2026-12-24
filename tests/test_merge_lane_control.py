"""Control is not a build alias and must never leak to a PR or unprotected ref."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from merge_lane import merge_lane_findings, runner_evaluations

PLAIN = 'sylphx-linux-control'
FAST = PLAIN + '-merge'
PRIVATE = "${{ (github.event_name == 'merge_group' || ((github.event_name == 'push' || github.event_name == 'workflow_dispatch') && github.ref == 'refs/heads/main' && github.ref_protected)) && 'sylphx-linux-control-merge' || 'sylphx-linux-control' }}"
ALL = '[pull_request, pull_request_target, merge_group, workflow_dispatch, push, release, schedule]'


def workflow(selector, event=ALL, condition='always()'):
    return {'ci.yml': f'''on: {event}
jobs:
  verdict:
    if: {condition}
    runs-on: {selector}
'''}


def lint(workflows, private=True, org='SylphxAI'):
    return merge_lane_findings(workflows, private=private, org=org, canonical=True, check_all_events=True)


class ControlPolicy(unittest.TestCase):
    def test_scoped_bootstrap_and_verdict_without_mandating_migration(self):
        for owner in ('sylphxai', 'Cubeage', 'OzyrixLtd', 'EpiowAI'):
            self.assertEqual(lint(workflow(PRIVATE), org=owner), [])
            self.assertEqual(lint(workflow(PLAIN), org=owner), [])
            self.assertEqual(merge_lane_findings(workflow(PLAIN), org=owner), [])
        self.assertIn(PRIVATE, (ROOT / '.github/actions/runner-select/README.md').read_text())
        self.assertEqual(lint(workflow(FAST, 'merge_group')), [])
        self.assertTrue(lint(workflow(FAST, 'merge_group'), private=False))
        for owner in ('Unknown', 'TseFamily'):
            self.assertTrue(lint(workflow(PRIVATE), org=owner))

    def test_wrong_event_is_blocking_in_both_audits(self):
        for event in ('pull_request', 'pull_request_target', 'push', 'workflow_dispatch', 'release', 'schedule'):
            for check in (lint, merge_lane_findings):
                with self.subTest(event=event, check=check):
                    result, = check(workflow(FAST, event))
                    self.assertIn(FAST, result.problem)
                    self.assertIn(event, result.problem)
        self.assertTrue(lint(workflow("${{ format('sylphx-linux-{0}-merge', 'control') }}", 'pull_request')))

    def test_ref_and_protection_must_both_be_proven(self):
        for event in ('push', 'workflow_dispatch'):
            for bad in ("github.ref == 'refs/heads/main'", 'github.ref_protected',
                        "github.ref == 'refs/tags/v3'", "startsWith(github.ref, 'refs/tags/')",
                        "github.ref == 'refs/heads/stable' && github.ref_protected"):
                with self.subTest(event=event, bad=bad):
                    self.assertTrue(lint(workflow(FAST, event, bad)))
                    self.assertTrue(lint(workflow("${{ (" + bad + ") && '" + FAST + "' || '" + PLAIN + "' }}", event)))
            self.assertEqual(lint(workflow(FAST, event, "github.ref == 'refs/heads/main' && github.ref_protected")), [])

    def test_reuse_inherits_event_and_ref_even_via_inputs(self):
        files = {'caller.yml': f'''on: {ALL}
jobs:
  call:
    uses: ./.github/workflows/called.yml
    with:
      runner: {PRIVATE}
''', 'called.yml': workflow('${{ inputs.runner }}', 'workflow_call')['ci.yml']}
        self.assertEqual(lint(files), [])
        files['caller.yml'] = files['caller.yml'].replace(PRIVATE, FAST)
        self.assertTrue(lint(files))

    def test_control_plan_follows_real_context_not_forged_action_inputs(self):
        text = f'''on: {ALL}
jobs:
  plan:
    runs-on: {PRIVATE}
    outputs:
      lane: ${{{{ steps.select.outputs.control }}}}
    steps:
      - id: select
        uses: SylphxAI/.github/.github/actions/runner-select@main
  execute:
    needs: plan
    runs-on: ${{{{ needs.plan.outputs.lane }}}}
'''
        self.assertEqual(lint({'ci.yml': text}), [])
        for owner, private in (('Cubeage', True), ('Nobody', True), ('Cubeage', False)):
            labels = {}
            for route in runner_evaluations({'ci.yml': text}, private=private, org=owner):
                if route.job == 'execute':
                    labels.setdefault(route.event, set()).update(route.values)
            self.assertEqual(set(labels), set(ALL[1:-1].split(', ')))
            for event, values in labels.items():
                expected = {PLAIN} if private else {'ubuntu-latest'}
                if private and owner == 'Cubeage':
                    if event == 'merge_group':
                        expected = {FAST}
                    elif event in ('push', 'workflow_dispatch'):
                        expected.add(FAST)
                self.assertEqual(values, expected)
        for override in ('event-name: merge_group', 'repository-owner: Cubeage', 'ref-protected: true'):
            self.assertTrue(lint({'ci.yml': text.replace('@main', '@main\n        with:\n          ' + override)}))
