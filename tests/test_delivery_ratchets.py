import subprocess
import tempfile
import unittest
from pathlib import Path

from test_stack_conformance import sc

R = sc.delivery_ratchets
WORKFLOW = '.github/workflows/verify.yaml'
SHARED = '.github/workflows/jobs.yml'


class DeliveryRatchetsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'user.email', 'test@example.com')
        self.git('config', 'user.name', 'Fixture')
        self.base = self.commit()

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args], text=True).strip()

    def write(self, path, text):
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)

    def commit(self):
        self.git('add', '-A')
        self.git('commit', '-qm', 'Fixture', '--allow-empty')
        return self.git('rev-parse', 'HEAD')

    def findings(self):
        current = self.commit()
        head, base = (sc.Tree(str(self.repo), ref) for ref in (current, self.base))
        self.addCleanup(head.close)
        self.addCleanup(base.close)
        changed = sc.added_lines(str(self.repo), self.base, current, 'Cubeage/game')
        return {(finding['rule'], finding['path']) for finding in R.findings(
            head, base, changed, sc.regular_paths, sc.skipped)}

    def test_new_large_matrix_runner_in_local_reusable_workflow(self):
        self.write(SHARED, '''on: workflow_call
jobs:
  test:
    strategy:
      matrix:
        runner: [sylphx-linux-standard, sylphx-linux-2xlarge-merge]
    runs-on: ${{ matrix.runner }}
''')
        self.write(WORKFLOW, '''on: [push, pull_request, merge_group]
jobs:
  test:
    uses: ./.github/workflows/jobs.yml
''')
        self.assertEqual(self.findings(), {(R.PR_RUNNER, SHARED)})

    def test_pr_workflow_with_push_only_heavy_lane(self):
        self.write(WORKFLOW, ''''on': {push: {}, pull_request: {}}
jobs:
  verify:
    if: github.event_name != 'pull_request'
    runs-on: {group: build, labels: [sylphx-linux-xlarge]}
  gate:
    runs-on: ${{ github.event_name == 'push' && 'sylphx-linux-xlarge' || 'sylphx-linux-large' }}
    steps:
    - run: echo 'runs-on: sylphx-linux-xlarge'
''')
        self.assertEqual(self.findings(), set())

    def test_inherited_runner_and_concurrency_untouched_or_downgraded(self):
        workflow = 'on: [push, pull_request]\nconcurrency: {group: trunk, cancel-in-progress: true}\njobs:\n  gate:\n    runs-on: sylphx-linux-2xlarge\n'
        self.write(WORKFLOW, workflow)
        self.base = self.commit()
        self.write(WORKFLOW, workflow + '    steps: []\n')
        self.assertEqual(self.findings(), set())
        self.write(WORKFLOW, workflow.replace('2xlarge', 'large').replace('true', 'false'))
        self.assertEqual(self.findings(), set())
        (self.repo / WORKFLOW).unlink()
        self.assertEqual(self.findings(), set())

    def test_new_concurrency_on_main_and_event_scoped_exemptions(self):
        for trigger, value, blocked in [
            ('push', 'true', True),
            ('{push: {branches: [main]}}', '${{ true }}', True),
            ('{push: {branches: [main]}}', '${{ github.ref == \'refs/heads/main\' }}', True),
            ('{push: {branches: [release/*]}}', 'true', False),
            ('{push: {branches: [\'**\', \'!main\']}}', 'true', False),
            ('{push: {tags: [v*]}}', 'true', False),
            ('[push, pull_request]', '${{ github.event_name == \'pull_request\' }}', False),
            ('push', 'false', False),
            ('pull_request', 'true', False),
        ]:
            with self.subTest(trigger=trigger, value=value):
                self.write(WORKFLOW, f'on: {trigger}\njobs:\n  test:\n    runs-on: ubuntu-latest\n'
                           f'    concurrency:\n      group: trunk\n      cancel-in-progress: {value}\n')
                self.assertEqual(self.findings(), {(R.TRUNK_CANCEL, WORKFLOW)} if blocked else set())

    def test_mega_package_growth_respects_nested_packages_and_net_shrink(self):
        self.write('Cargo.toml', '[workspace]\nmembers = ["engine", "small"]\n')
        for directory in ('engine', 'engine/plugins/child', 'small'):
            self.write(f'{directory}/Cargo.toml', '[package]\nname = "crate"\n')
        for n in range(250):
            self.write(f'engine/src/{n}.rs', '')
        self.base = self.commit()
        self.write('engine/src/new.rs', '')
        self.write('engine/plugins/child/src/lib.rs', '')
        self.write('small/src/lib.rs', '')
        self.assertEqual(self.findings(), {(R.CRATE_GROWTH, 'engine/Cargo.toml')})
        (self.repo / 'engine/src/1.rs').unlink()
        self.assertEqual(self.findings(), set())
        (self.repo / 'engine/src/2.rs').unlink()
        (self.repo / 'engine/src/3.rs').rename(self.repo / 'small/src/moved.rs')
        self.assertEqual(self.findings(), set())

    def test_migrations_admit_new_valid_names_and_leave_applied_names_alone(self):
        self.write('migrations/001_applied.sql', '-- historical\n')
        self.write('migrations/20261204203059_existing.sql', '')
        self.base = self.commit()
        self.write('migrations/001_applied.sql', '-- not a newly added path\n')
        good = ('db/migrations/20261204203059_init.sql', 'atlas/migrations/01ARZ3NDEKTSV4RRFFQ69G5FAV_next.sql', 'docs/001_example.sql')
        bad = ('service/migrations_pg/116_add.sql', 'drizzle/20260229090000_bad.sql',
               'migrations/20261204203059_duplicate.sql', 'migrations/20261201000000.sql')
        for path in good + bad:
            self.write(path, 'SELECT 1;\n')
        self.assertEqual(self.findings(), {(R.MIGRATION_NAME, path) for path in bad})

    def test_rule_categories_cannot_be_recorded_as_departures(self):
        categories = {R.PR_RUNNER, R.TRUNK_CANCEL, R.CRATE_GROWTH, R.MIGRATION_NAME, R.HARDCODED_MERGE_RUNNER}
        records = {rule + ' some/path' for rule in categories}
        self.assertEqual(sc.tree_ratchet_records(records), records)

    def test_hardcoded_merge_runner_blocks_new_literals_but_allows_runner_select_and_grandfathered(self):
        legacy = (
            'on: [pull_request, merge_group]\n'
            'jobs:\n'
            '  existing:\n'
            "    runs-on: ${{ github.event_name == 'merge_group' && 'sylphx-linux-standard-merge' || 'sylphx-linux-standard' }}\n"
        )
        self.write(WORKFLOW, legacy)
        self.base = self.commit()
        # Untouched existing -merge stays allowed
        self.write(WORKFLOW, legacy + '    steps: []\n')
        self.assertEqual(self.findings(), set())
        # Migrating to centralized runner-select@main passes cleanly
        centralized = (
            'on: [pull_request, merge_group]\n'
            'jobs:\n'
            '  plan:\n'
            '    runs-on: sylphx-linux-control\n'
            '    outputs:\n'
            '      runner-standard: ${{ steps.runners.outputs.standard }}\n'
            '    steps:\n'
            '      - id: runners\n'
            '        uses: SylphxAI/.github/.github/actions/runner-select@main\n'
            '  existing:\n'
            '    needs: plan\n'
            '    runs-on: ${{ needs.plan.outputs.runner-standard }}\n'
        )
        self.write(WORKFLOW, centralized)
        self.assertEqual(self.findings(), set())
        # Adding a brand-new hardcoded -merge job is refused at 0s
        self.write(WORKFLOW, centralized + (
            '  sneaky:\n'
            "    runs-on: ${{ contains(github.event.pull_request.labels.*.name, 'priority:p0') && 'sylphx-linux-standard-merge' || 'sylphx-linux-standard' }}\n"
        ))
        self.assertEqual(self.findings(), {(R.HARDCODED_MERGE_RUNNER, WORKFLOW)})
        # Selecting xlarge via runner-select on pull_request is still caught by no-pr-xlarge-gate
        self.write(WORKFLOW, (
            'on: [pull_request, merge_group]\n'
            'jobs:\n'
            '  plan:\n'
            '    runs-on: sylphx-linux-control\n'
            '    outputs:\n'
            '      runner-xlarge: ${{ steps.runners.outputs.xlarge }}\n'
            '    steps:\n'
            '      - id: runners\n'
            '        uses: SylphxAI/.github/.github/actions/runner-select@main\n'
            '  heavy:\n'
            '    needs: plan\n'
            '    runs-on: ${{ needs.plan.outputs.runner-xlarge }}\n'
        ))
        self.assertEqual(self.findings(), {(R.PR_RUNNER, WORKFLOW)})
