"""Required CI refuses hosted reusable routes without affirmative visibility."""
import itertools
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from merge_lane import expression, runner_evaluations
from reusable_runner_spend import findings, library_findings, safe_selector

WORKFLOWS = {p.name: p.read_text() for p in (ROOT / '.github/workflows').glob('*.yml')}
EVENTS = ('pull_request', 'push', 'merge_group', 'workflow_dispatch', 'schedule')
OLD_RUST = "${{ format('sylphx-linux-{0}{1}', inputs.runner-class == 'xlarge' && 'xlarge' || 'standard', github.event_name == 'merge_group' && '-merge' || '') }}"


def rust_routes(event, *, private, override=None, size='standard', repository_present=True):
    caller = f'''on: {event}
jobs:
  rust:
    uses: ./.github/workflows/rust-ci.yml
    with:
      runner-class: {size}
'''
    if override is not None:
        caller += f'      runs-on: {override!r}\n'
    route, = runner_evaluations({'caller.yml': caller, 'rust-ci.yml': WORKFLOWS['rust-ci.yml']},
                                private=private, repository_present=repository_present)
    if route.errors:
        raise AssertionError(route.errors)
    return route.values


class ReusableRunnerSpend(unittest.TestCase):
    def test_standard_ci_merge_routing_preserves_size_visibility_and_main(self):
        import yaml
        jobs = yaml.load(WORKFLOWS['standard-ci.yml'], Loader=yaml.BaseLoader)['jobs']
        orgs = json.loads((ROOT / 'policy/merge-runner-labels.json').read_text())['orgs']
        pools = json.loads((ROOT / 'policy/ci-5-gate-standard.json').read_text())['runner_routing']
        cases = itertools.product((*orgs, 'unknown'), ('private', 'internal', 'public', None),
                                  (*EVENTS, 'push-topic'), ('', *pools['allowed_heavy_pools']),
                                  pools['allowed_e2e_pools'])
        for owner, visibility, event, heavy, e2e in cases:
            context = {
                'github.repository_owner': {owner}, 'github.event.repository.visibility': {visibility},
                'github.event_name': {'push' if event == 'push-topic' else event},
                'github.ref': {'refs/heads/topic' if event == 'push-topic' else 'refs/heads/main'},
                'github.ref_protected': {True},
                'inputs.heavy-pool': {heavy}, 'inputs.e2e-pool': {e2e},
            }
            heavy_label = ('sylphx-linux-standard' if heavy == 'sylphx-linux-standard' else
                           'sylphx-linux-large-main' if event == 'push' else 'sylphx-linux-large')
            labels = {'static-and-policy': pools['control'], 'gates-ok': pools['control'],
                      'formal-proofs': 'sylphx-linux-standard', 'e2e-and-live-truth': e2e,
                      'real-contracts': heavy_label, 'scale-and-chaos': heavy_label}
            for name, label in labels.items():
                if visibility == 'public':
                    label = 'ubuntu-latest'
                elif (event == 'merge_group' or (event in ('push', 'workflow_dispatch') and label == pools['control'])) and label + '-merge' in orgs.get(owner, []):
                    label += '-merge'
                self.assertEqual(expression(jobs[name]['runs-on'], context), {label}, (name, context))

    def test_entire_reusable_library_and_all_actions_match_spend_contract(self):
        # unittest discovery in Project control makes this a required CI check.
        self.assertEqual(library_findings(ROOT), [])

    def test_private_caller_passing_literal_ubuntu_latest_stays_self_hosted(self):
        for event in EVENTS:
            for present in (False, True):
                with self.subTest(event=event, repository_present=present):
                    self.assertEqual(rust_routes(event, private=True, override='ubuntu-latest',
                                                 repository_present=present), {'sylphx-linux-standard'})

    def test_public_caller_with_hosted_override_gets_ubuntu_latest(self):
        for event in EVENTS:
            with self.subTest(event=event):
                self.assertEqual(rust_routes(event, private=False, override='ubuntu-latest'), {'ubuntu-latest'})

    def test_missing_repository_never_proves_public_even_for_public_caller(self):
        for event in EVENTS:
            with self.subTest(event=event):
                result = rust_routes(event, private=False, override='ubuntu-latest', repository_present=False)
                self.assertTrue(all(label.startswith('sylphx-linux-') for label in result))

    def test_no_input_preserves_canonical_size_labels(self):
        for private in (True, False):
            for event in EVENTS:
                for size in ('small', 'standard', 'large', 'large-main', 'xlarge', '2xlarge'):
                    for present in (True, False):
                        with self.subTest(private=private, event=event, size=size, present=present):
                            self.assertEqual(rust_routes(event, private=private, size=size,
                                                         repository_present=present), {f'sylphx-linux-{size}'})

    def test_unknown_visibility_and_inputs_cannot_declare_public(self):
        import yaml
        selector = yaml.load(WORKFLOWS['rust-ci.yml'], Loader=yaml.BaseLoader)['jobs']['rust']['runs-on']
        for visibility in (None, '', 'private', 'internal', 'unknown'):
            for override in ('ubuntu-latest', 'public', 'macos-latest', 'windows-latest', ''):
                for event in EVENTS:
                    result = expression(selector, {'github.event.repository.visibility': {visibility},
                                        'inputs.runs-on': {override}, 'inputs.runner-class': {'standard'},
                                        'github.event_name': {event}})
                    self.assertTrue(all(label.startswith('sylphx-linux-') for label in result))

    def test_existing_self_hosted_input_families_are_preserved_and_hosted_is_ignored(self):
        import yaml
        for name, key, fallback in (('image-lane.yml', 'runner-class', 'sylphx-linux-standard'),
                                    ('changes.yml', 'runner', 'sylphx-linux-control')):
            document = yaml.load(WORKFLOWS[name], Loader=yaml.BaseLoader)
            for job_id, job in document['jobs'].items():
                if 'runs-on' not in job:
                    continue
                for value in ('sylphx-linux-standard', 'sylphx-linux-standard-merge',
                              'sylphx-linux-large-merge', 'sylphx-linux-xlarge',
                              'ubuntu-latest', 'macos-latest', 'ubuntu-24.04-16core', ''):
                    result = expression(job['runs-on'], {
                        'github.event_name': {'pull_request'}, 'github.repository_owner': {'SylphxAI'},
                        'inputs.' + key: {value}, 'github.event.repository.visibility': {None},
                    })
                    expected = value if value.startswith('sylphx-linux-') else fallback
                    if name == 'image-lane.yml' and job_id == 'preflight':
                        expected = 'sylphx-linux-control'
                    self.assertEqual(result, {expected})

    def test_changes_hosted_opt_in_requires_affirmatively_public_caller(self):
        import yaml
        selector = yaml.load(WORKFLOWS['changes.yml'], Loader=yaml.BaseLoader)['jobs']['changes']['runs-on']
        for visibility in ('public', 'private', 'internal', 'unknown', None):
            for label in ('ubuntu-latest', 'ubuntu-24.04-16core', 'macos-latest', 'sylphx-linux-standard', ''):
                with self.subTest(visibility=visibility, label=label):
                    expected = 'sylphx-linux-control'
                    if label == 'ubuntu-latest' and visibility == 'public':
                        expected = label
                    elif label == 'sylphx-linux-standard':
                        expected = label
                    self.assertEqual(expression(selector, {
                        'github.event.repository.visibility': {visibility},
                        'github.event_name': {'pull_request'}, 'github.repository_owner': {'SylphxAI'},
                        'inputs.runner': {label},
                    }), {expected})

    def test_changes_default_uses_control_on_every_caller_event(self):
        caller = f"""on: [{', '.join(EVENTS)}]
jobs:
  router:
    uses: ./.github/workflows/changes.yml
"""
        for private in (True, False):
            routes = runner_evaluations({'caller.yml': caller, 'changes.yml': WORKFLOWS['changes.yml']},
                                        private=private)
            self.assertEqual({route.event for route in routes}, set(EVENTS))
            for route in routes:
                self.assertEqual(route.errors, ())
                self.assertEqual(route.values, {'sylphx-linux-control'})

    def test_shared_baseline_routes_each_caller_event_by_repository_visibility(self):
        caller = f"""on: [{', '.join(EVENTS)}]
jobs:
  baseline:
    uses: ./.github/workflows/shared-baseline-check.yml
"""
        workflows = {'caller.yml': caller, 'shared-baseline-check.yml': WORKFLOWS['shared-baseline-check.yml']}
        for private, repository_present, label in (
            (False, True, 'ubuntu-latest'),
            (True, True, 'sylphx-linux-control'),
            (False, False, 'sylphx-linux-control'),
        ):
            with self.subTest(private=private, repository_present=repository_present):
                routes = runner_evaluations(workflows, private=private, repository_present=repository_present)
                self.assertEqual({route.event for route in routes}, set(EVENTS))
                for route in routes:
                    self.assertEqual(route.errors, ())
                    self.assertEqual(route.values, {label})

    def test_all_reusable_visibility_routes_fail_closed_when_payload_is_absent(self):
        import yaml
        for name in ('rust-ci.yml', 'publish-npm.yml'):
            document = yaml.load(WORKFLOWS[name], Loader=yaml.BaseLoader)
            for job in document['jobs'].values():
                if 'runs-on' not in job:
                    continue
                result = expression(job['runs-on'], {'github.event.repository.visibility': {None},
                                    'inputs.runs-on': {'ubuntu-latest'}, 'inputs.runner-class': {'standard'},
                                    'github.event_name': {'schedule'}})
                self.assertEqual(result, {'sylphx-linux-standard'})

    def test_guard_rejects_hosted_unknown_and_null_truthiness_selectors(self):
        bad = [
            'ubuntu-latest', 'windows-latest', 'macos-latest', 'ubuntu-24.04-16core',
            "${{ inputs.runner }}", "${{ matrix.runner }}", "${{ fromJSON(inputs.runner) }}",
            "${{ !github.event.repository.private && 'ubuntu-latest' || 'sylphx-linux-standard' }}",
            "${{ github.event.repository.private == false && 'ubuntu-latest' || 'sylphx-linux-standard' }}",
            "${{ github.event.repository.private && 'sylphx-linux-standard' || 'ubuntu-latest' }}",
            "${{ inputs.visibility == 'public' && 'ubuntu-latest' || 'sylphx-linux-standard' }}",
            "${{ github.event.repository.visibility == 'public' && inputs.runner || 'sylphx-linux-standard' }}",
            "${{ format('sylphx-linux-standard') || 'ubuntu-latest' }}",
            "${{ format('sylphx-linux-standard') && 'ubuntu-latest' }}",
            "${{ format('sylphx-linux-standard' && 'ubuntu-latest') }}",
            "${{ startsWith(inputs.runner, 'sylphx-linux-') && inputs.other || 'sylphx-linux-standard' }}",
            "${{ (inputs.flag) && 'ubuntu-latest' || ('sylphx-linux-standard') }}",
            "${{ (inputs.flag) && 'sylphx-linux-control' || (inputs.runner) }}",
            "${{ (inputs.flag) && 'sylphx-linux-control' || ('sylphx-linux-standard') || 'ubuntu-latest' }}",
            ['ubuntu-latest'], {'labels': 'ubuntu-latest'},
        ]
        for selector in bad:
            with self.subTest(selector=selector):
                self.assertFalse(safe_selector(selector))

    def test_guard_accepts_only_constructively_safe_selector_forms(self):
        good = [
            'sylphx-linux-standard', ['self-hosted', 'macos', 'sylphx', 'standard'], OLD_RUST,
            "${{ startsWith(inputs.runner, 'sylphx-linux-') && inputs.runner || 'sylphx-linux-standard' }}",
            "${{ github.event.repository.visibility == 'public' && 'ubuntu-latest' || 'sylphx-linux-standard' }}",
            "${{ github.event.repository.visibility == 'public' && inputs.runs-on == 'ubuntu-latest' && 'ubuntu-latest' || 'sylphx-linux-standard' }}",
        ]
        for selector in good:
            with self.subTest(selector=selector):
                self.assertTrue(safe_selector(selector))

    def test_guard_covers_mapping_list_and_scalar_workflow_call_triggers(self):
        for trigger in ('\n  workflow_call:', '[workflow_call]', 'workflow_call'):
            source = f'on: {trigger}\njobs:\n  unsafe:\n    runs-on: ubuntu-latest\n'
            self.assertEqual(len(findings({'unsafe.yml': source}, {})), 1)
        self.assertEqual(findings({'own.yml': 'on: push\njobs:\n  own:\n    runs-on: ubuntu-latest\n'}, {}), [])

    def test_unknown_nested_reusable_workflow_cannot_hide_runner_selection(self):
        caller = 'on: workflow_call\njobs:\n  nested:\n    uses: other/repo/.github/workflows/ci.yml@main\n'
        self.assertEqual(len(findings({'caller.yml': caller}, {})), 1)
        local = caller.replace('other/repo/.github/workflows/ci.yml@main', './.github/workflows/ci.yml')
        callee = 'on: workflow_call\njobs:\n  job:\n    runs-on: sylphx-linux-standard\n'
        self.assertEqual(findings({'caller.yml': local, 'ci.yml': callee}, {}), [])
        self.assertEqual(len(findings({'caller.yml': local, 'ci.yml': callee.replace('sylphx-linux-standard', 'ubuntu-latest')}, {})), 1)

    def test_composites_inherit_runner_and_cannot_hide_a_runs_on_declaration(self):
        good = 'runs:\n  using: composite\n  steps:\n    - run: echo ok\n      shell: bash\n'
        bad = good + 'jobs:\n  hidden:\n    runs-on: ubuntu-latest\n'
        self.assertEqual(findings({}, {'good/action.yml': good}), [])
        self.assertEqual(len(findings({}, {'bad/action.yml': bad})), 1)


if __name__ == '__main__':
    unittest.main()
