"""Executable counterexamples for the one shared R8 implementation."""
from pathlib import Path
import sys
import yaml
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from merge_lane import expression, merge_lane_findings, merge_lane_misses, runner_evaluations

P = 'sylphx-linux-standard'
M = 'sylphx-linux-merge'
SELECTOR = "${{ github.event_name == 'merge_group' && '" + M + "' || '" + P + "' }}"


def workflow(runner=P, condition='', trigger='[pull_request, merge_group]'):
    return f'on: {trigger}\njobs:\n  build:\n    runs-on: "{runner}"\n' + (f'    if: {condition}\n' if condition else '')


class MergeLane(unittest.TestCase):
    def test_image_jobs_reserve_merge_pool_for_nonpublic_merge_groups(self):
        jobs = yaml.safe_load((ROOT / ".github/workflows/image-lane.yml").read_text())["jobs"]
        for requested, build in (
                ("sylphx-linux-standard-merge", "sylphx-linux-standard"),
                ("sylphx-linux-xlarge-merge", "sylphx-linux-standard"),
                ("sylphx-linux-merge", "sylphx-linux-standard"),
                ("sylphx-linux-small", "sylphx-linux-small"),
                ("sylphx-linux-control", "sylphx-linux-small"),
                ("sylphx-linux-standard", "sylphx-linux-standard"),
                ("sylphx-linux-large", "sylphx-linux-large"),
                ("sylphx-linux-large-main", "sylphx-linux-large"),
                ("sylphx-linux-xlarge", "sylphx-linux-xlarge"),
                ("sylphx-linux-2xlarge", "sylphx-linux-xlarge"),
                ("ubuntu-latest", "sylphx-linux-standard")):
            for event, visibility, merge in (("push", "private", False),
                                             ("merge_group", "public", False),
                                             ("merge_group", "private", True),
                                             ("merge_group", "internal", True),
                                             ("merge_group", None, True)):
                with self.subTest(requested=requested, event=event, visibility=visibility):
                    values = {"inputs.runner-class": {requested}, "github.event_name": {event},
                              "github.event.repository.visibility": {visibility}}
                    for job, ordinary in (("preflight", "sylphx-linux-small"),
                                          ("publish", build), ("pull-probe", build)):
                        self.assertEqual(expression(jobs[job]["runs-on"], values),
                                         {"sylphx-linux-merge" if merge else ordinary}, job)

    def test_all_shared_sizes_and_yaml_forms(self):
        for size in ('small', 'standard', 'large', 'xlarge'):
            pool = 'sylphx-linux-' + size
            for text in (workflow(pool, trigger='merge_group'), f"'on': [merge_group]\n'jobs': {{b: {{'runs-on': {pool}}}}}",
                         f'on: merge_group\njobs:\n  b:\n    runs-on: [self-hosted, {pool}]\n',
                         f'on: merge_group\njobs:\n  b:\n    runs-on: {{group: owned, labels: {pool}}}\n'):
                with self.subTest(size=size, text=text):
                    self.assertEqual(len(merge_lane_misses(text)), 1)
                    self.assertEqual(merge_lane_misses(text.replace(pool, M)), [])

    def test_canonical_selection_and_public_fallback(self):
        self.assertEqual(merge_lane_misses(workflow(SELECTOR)), [])
        value = "${{ github.event.repository.private && 'sylphx-linux-standard' || 'ubuntu-latest' }}"
        self.assertEqual(merge_lane_misses(workflow(value), private=False), [])
        self.assertEqual(merge_lane_misses(workflow(value), private=True), ['build'])
        # Public callers can opt into an ordinary self-hosted size, never the private queue.
        self.assertEqual(merge_lane_misses(workflow(P), private=False), [])
        self.assertEqual(merge_lane_misses(workflow(SELECTOR), private=False), ['build'])
        guarded = "${{ github.event.repository.visibility == 'public' && 'ubuntu-latest' || " + SELECTOR[4:]
        for private in (True, False, None):
            self.assertEqual(merge_lane_misses(workflow(guarded), private=private), [])

    def test_comments_wrong_event_size_and_unknown_fallback_do_not_excuse(self):
        self.assertEqual(merge_lane_misses(workflow(P) + '# ' + M), ['build'])
        for value in (SELECTOR.replace('merge_group', 'pull_request'),
                      SELECTOR.replace(M, 'sylphx-linux-xlarge-merge'),
                      "${{ needs.plan.outputs.runner || 'sylphx-linux-standard' }}"):
            with self.subTest(value=value):
                self.assertEqual(merge_lane_misses(workflow(value)), ['build'])

    def test_job_conditions_not_step_conditions(self):
        for condition in ("github.event_name != 'merge_group'", "github.event_name == 'pull_request'",
                          "always() && github.event_name == 'push'", "(github.event_name == 'push' || github.event_name == 'pull_request')"):
            self.assertEqual(merge_lane_misses(workflow(condition=condition)), [])
        for condition in ("github.event_name == 'pull_request' || true", "needs.plan.outputs.run == 'true'",
                          "contains(github.event_name, 'merge_group')"):
            self.assertEqual(merge_lane_misses(workflow(condition=condition)), ['build'])
        self.assertEqual(merge_lane_misses(workflow() + "    steps:\n      - if: github.event_name == 'pull_request'\n        run: echo pr\n"), ['build'])

    def test_local_reuse_propagates_context_and_ancestor_conditions(self):
        caller = "on: [merge_group]\njobs:\n  call:\n    uses: ./.github/workflows/reuse.yml\n"
        reuse = workflow(trigger='[workflow_call]')
        files = {'ci.yml': caller, 'reuse.yml': reuse}
        findings = merge_lane_findings(files)
        self.assertEqual([(f.file, f.job) for f in findings], [('reuse.yml', 'build')])
        files['ci.yml'] += "    if: github.event_name != 'merge_group'\n"
        self.assertEqual(merge_lane_findings(files), [])
        # A reusable workflow by itself is not merge reachable.
        self.assertEqual(merge_lane_misses(reuse), [])

    def test_inputs_defaults_overrides_and_nested_calls(self):
        caller = "on: [merge_group]\njobs:\n  call:\n    uses: ./.github/workflows/reuse.yml\n"
        reuse = "on:\n  workflow_call:\n    inputs:\n      runner:\n        type: string\n        default: sylphx-linux-standard\njobs:\n  b:\n    runs-on: ${{ inputs.runner }}\n"
        files = {'ci.yml': caller, 'reuse.yml': reuse}
        self.assertEqual(len(merge_lane_findings(files)), 1)
        files['ci.yml'] += f'    with:\n      runner: {M}\n'
        self.assertEqual(merge_lane_findings(files), [])
        files['ci.yml'] = caller + f'    with:\n      runner: "{SELECTOR}"\n'
        self.assertEqual(merge_lane_findings(files), [])
        files['reuse.yml'] = reuse.replace('    runs-on: ${{ inputs.runner }}',
            '    uses: ./.github/workflows/nested.yml\n    with:\n      runner: ${{ inputs.runner }}')
        files['nested.yml'] = reuse
        self.assertEqual(merge_lane_findings(files), [])
        # Circular calls terminate without inventing runnable jobs.
        files['nested.yml'] = files['reuse.yml']
        self.assertEqual(merge_lane_findings(files), [])

    def test_matrix_values_resolve_instead_of_blanket_skip(self):
        text = workflow('${{ matrix.runner }}', trigger='merge_group') + f'    strategy:\n      matrix:\n        runner: [{P}, ubuntu-latest]\n'
        self.assertEqual(merge_lane_misses(text), ['build'])
        self.assertEqual(merge_lane_misses(text.replace(P, M)), [])
        text = workflow('${{ matrix.profile.runner }}') + f'    strategy:\n      matrix:\n        include:\n          - profile:\n              runner: {P}\n'
        self.assertEqual(merge_lane_misses(text), ['build'])

    def test_single_queue_and_four_ordinary_sizes_for_every_owner(self):
        for org in (None, 'new-owner'):
            for event in ('merge_group', 'pull_request', 'push', 'schedule', 'release', 'workflow_dispatch'):
                for label in ('small', 'standard', 'large', 'xlarge', 'merge', 'control', 'io', 'large-main',
                              '2xlarge', 'small-merge', 'standard-merge', 'large-merge', 'xlarge-merge',
                              '2xlarge-merge', 'custom', 'CONTROL'):
                    with self.subTest(org=org, event=event, label=label):
                        text = workflow('sylphx-linux-' + label, trigger=event)
                        valid = ('merge',) if event == 'merge_group' else ('small', 'standard', 'large', 'xlarge')
                        expected = [] if label in valid else ['build']
                        self.assertEqual(merge_lane_misses(text, org=org, private=True), expected)
                        lint = merge_lane_findings({'ci.yml': text}, private=True, org=org,
                                                   check_all_events=True, canonical=True)
                        self.assertEqual([finding.job for finding in lint], expected)

    def test_github_loose_equality_and_numeric_scalars(self):
        for condition in ("${{ '0' == false }}", "${{ '' == null }}", "${{ '1' == true }}",
                          "${{ 'FOO' == 'foo' }}", "${{ '1e2' == 100 }}"):
            self.assertEqual(merge_lane_misses(workflow(condition=condition)), ['build'])
        for condition in ("${{ 'word' == false }}", "${{ 'true' == true }}", "${{ '2' == true }}"):
            self.assertEqual(merge_lane_misses(workflow(condition=condition)), [])
        self.assertEqual(merge_lane_misses(workflow(condition='matrix.count == 0') +
            '    strategy:\n      matrix:\n        count: [0]\n'), ['build'])
        files = {'ci.yml': 'on: merge_group\njobs:\n  call:\n    uses: ./.github/workflows/reuse.yml\n',
                 'reuse.yml': 'on:\n  workflow_call:\n    inputs:\n      count:\n        type: number\n        default: 0\n' +
                    workflow(condition='inputs.count == 0').split('jobs:', 1)[1].join(['jobs:', ''])}
        self.assertEqual(len(merge_lane_findings(files)), 1)

    def test_known_format_and_json_matrix_are_not_opaque(self):
        self.assertEqual(merge_lane_misses(workflow("${{ format('sylphx-linux-{0}', 'standard') }}")), ['build'])
        self.assertEqual(merge_lane_misses(workflow("${{ format('sylphx-linux-{0}', 'merge') }}", trigger='merge_group')), [])
        text = workflow('${{ matrix.runner }}', trigger='merge_group') + '    strategy:\n      matrix: ${{ fromJSON(\'{"runner":["sylphx-linux-standard"]}\') }}\n'
        self.assertEqual(merge_lane_misses(text), ['build'])
        self.assertEqual(merge_lane_misses(text.replace('standard', 'merge')), [])
        text = workflow('${{ matrix.runner }}', trigger='merge_group') + '    strategy:\n      matrix: ${{ fromJSON(inputs.matrix) }}\n'
        caller = 'on: merge_group\njobs:\n  call:\n    uses: ./.github/workflows/reuse.yml\n    with:\n      matrix: \'{"runner":["sylphx-linux-standard"]}\'\n'
        text = text.replace('on: merge_group', 'on: workflow_call')
        self.assertEqual(len(merge_lane_findings({'ci.yml': caller, 'reuse.yml': text})), 1)

    def test_preserves_device_lanes_and_hosted_fallbacks(self):
        for runner in ('ubuntu-latest', 'sylphx-flint-private-proof'):
            self.assertEqual(merge_lane_misses(workflow(runner)), [])
        self.assertEqual(merge_lane_misses(workflow(trigger='[pull_request]')), [])

    def test_priority_labels_cannot_promote_an_ordinary_event(self):
        selector = "${{ (github.event_name == 'merge_group' || contains(github.event.pull_request.labels.*.name, 'ci:priority') || contains(github.event.pull_request.labels.*.name, 'priority:revenue') || contains(github.event.pull_request.labels.*.name, 'priority:p0')) && 'sylphx-linux-merge' || 'sylphx-linux-standard' }}"
        text = workflow(selector, trigger='[pull_request, merge_group, workflow_run, push, workflow_dispatch]')
        evaluated = {e.event: e.values for e in runner_evaluations({'ci.yml': text})}
        self.assertEqual(evaluated['merge_group'], {M})
        self.assertEqual(evaluated['pull_request'], {P, M})
        for event in ('workflow_run', 'push', 'workflow_dispatch'):
            self.assertEqual(evaluated[event], {P})
        self.assertEqual(merge_lane_misses(text), ['build'])
        self.assertEqual(merge_lane_misses(workflow(P, trigger='merge_group')), ['build'])

    def test_unknown_context_explores_both_label_outcomes(self):
        selector = "${{ contains(github.event.merge_group.labels.*.name, 'priority') && 'sylphx-linux-standard' || 'sylphx-linux-merge' }}"
        self.assertEqual(merge_lane_misses(workflow(selector)), ['build'])
        selector = "${{ inputs.priority && 'sylphx-linux-standard' || 'sylphx-linux-merge' }}"
        self.assertEqual(merge_lane_misses(workflow(selector)), ['build'])

    def test_unknown_or_unsupported_selector_fails_closed_with_reason(self):
        for selector, reason in (("${{ inputs.runner }}", 'inputs.runner'),
                                 ("${{ mystery('pool') }}", 'mystery'),
                                 ("${{ github.event_name > 1 }}", '>')):
            found = merge_lane_findings({'ci.yml': workflow(selector)}, check_all_events=True)
            self.assertEqual(len(found), 2)
            self.assertTrue(all('cannot be evaluated' in f.problem and reason in f.problem for f in found))

    def test_github_value_semantics_and_precedence(self):
        for value, expected in (("'' && 'x'", {''}), ("0 && 'x'", {0}),
                                ("null && 'x'", {None}), ("false || 'x'", {'x'}),
                                ("!false && ('A' == 'a')", {True}),
                                ("'it''s'", {"it's"}), ("'1e2' == 1e2", {True})):
            self.assertEqual(expression('${{ ' + value + ' }}', {}), expected)
        self.assertEqual(expression("${{ false && inputs.unknown || 'ok' }}", {}), {'ok'})

    def planner(self, output='standard', override=''):
        return (
            'on: [pull_request, merge_group, push, schedule]\n'
            'jobs:\n'
            '  plan:\n'
            "    runs-on: ${{ github.event.repository.visibility == 'public' && 'ubuntu-latest' || "
            "github.event_name == 'merge_group' && 'sylphx-linux-merge' || 'sylphx-linux-small' }}\n"
            '    outputs:\n'
            '      runner: ${{ steps.runners.outputs.' + output + ' }}\n'
            '    steps:\n'
            '      - id: runners\n'
            '        uses: SylphxAI/.github/.github/actions/runner-select@main\n' + override +
            '  build:\n'
            '    needs: plan\n'
            '    runs-on: ${{ needs.plan.outputs.runner }}\n'
        )

    def test_central_runner_select_resolves_each_size_by_event_and_visibility(self):
        for size in ('small', 'standard', 'large', 'xlarge'):
            files = {'ci.yml': self.planner(size)}
            for private, present in ((True, True), (False, True), (True, False), (False, False)):
                routes = runner_evaluations(files, private=private, repository_present=present)
                self.assertEqual(merge_lane_findings({}, evaluations=routes, check_all_events=True), [])
                by_event = {e.event: e.values for e in routes if e.job == 'build'}
                self.assertEqual(set(by_event), {'pull_request', 'merge_group', 'push', 'schedule'})
                for event, labels in by_event.items():
                    expected = 'ubuntu-latest' if not private and present else (
                        M if event == 'merge_group' else 'sylphx-linux-' + size)
                    self.assertEqual(labels, {expected})

    def test_planner_overrides_and_retired_outputs_do_not_prove_a_route(self):
        for key in ('event-name', 'repository-visibility', 'repository-owner', 'ref', 'ref-protected'):
            text = self.planner(override='        with:\n          ' + key + ': ${{ inputs.override }}\n')
            self.assertEqual(merge_lane_misses(text), ['build'])
        for name in ('control', 'priority', 'runner-2xlarge', 'runners'):
            self.assertEqual(merge_lane_misses(self.planner(name)), ['build'])
        forward = self.planner(override='        with:\n          event-name: ${{ github.event_name }}\n')
        self.assertEqual(merge_lane_misses(forward), [])


if __name__ == '__main__':
    unittest.main()
