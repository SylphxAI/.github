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

    def findings(self, *, visibility=''):
        current = self.commit()
        head, base = (sc.Tree(str(self.repo), ref) for ref in (current, self.base))
        self.addCleanup(head.close)
        self.addCleanup(base.close)
        changed = sc.added_lines(str(self.repo), self.base, current, 'Cubeage/game')
        return {(finding['rule'], finding['path']) for finding in R.findings(
            head, base, changed, sc.regular_paths, sc.skipped,
            repository='Cubeage/game', visibility=visibility)}

    def test_private_workflow_set_includes_unchanged_reusable_and_detects_deletion(self):
        self.write(SHARED, "on: workflow_call\njobs:\n  test:\n    runs-on: ${{ github.event_name == 'merge_group' && 'sylphx-linux-merge' || 'sylphx-linux-standard' }}\n")
        self.base = self.commit()
        self.write(WORKFLOW, 'on: push\njobs:\n  test:\n    uses: ./.github/workflows/jobs.yml\n')
        self.assertEqual(self.findings(visibility='private'), set())
        self.base = self.commit()
        (self.repo / SHARED).unlink()
        self.assertEqual(self.findings(visibility='private'), {('private-runner-spend', '.github/workflows')})

    def test_unrelated_change_does_not_invoke_spend_policy(self):
        from unittest.mock import patch
        self.write(WORKFLOW, 'on: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n')
        self.base = self.commit()
        self.write('in/de/index', 'new entry')
        with patch.object(R, '_load_sibling', side_effect=AssertionError('unexpected spend scan')):
            self.assertEqual(self.findings(visibility='private'), set())

    def test_runner_policy_rejects_ambiguous_yaml_and_symlinks(self):
        self.write(WORKFLOW, 'on: push\njobs: {}\nJobs: {}\n')
        self.base = self.commit()
        self.write(WORKFLOW, 'on: pull_request\njobs: {}\nJobs: {}\n')
        self.assertEqual(self.findings(visibility='private'), {('private-runner-spend', '.github/workflows')})
        path = self.repo / WORKFLOW
        path.unlink()
        path.symlink_to('../../outside')
        self.assertEqual(self.findings(visibility='private'), {('private-runner-spend', WORKFLOW)})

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
        self.assertEqual(self.findings(visibility='public'), {(R.PR_RUNNER, SHARED)})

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
        self.assertEqual(self.findings(visibility='public'), set())

    def test_inherited_runner_and_concurrency_untouched_or_downgraded(self):
        release_wf = '.github/workflows/release.yaml'
        workflow = 'on: [push, pull_request]\nconcurrency: {group: trunk, cancel-in-progress: true}\njobs:\n  gate:\n    runs-on: sylphx-linux-xlarge\n'
        self.write(release_wf, workflow)
        self.base = self.commit()
        self.write(release_wf, workflow + '    steps: []\n')
        self.assertEqual(self.findings(), set())
        self.write(release_wf, workflow.replace('xlarge', 'large').replace('true', 'false'))
        self.assertEqual(self.findings(), set())
        (self.repo / release_wf).unlink()
        self.assertEqual(self.findings(), set())

    def test_new_concurrency_on_main_and_event_scoped_exemptions(self):
        release_wf = '.github/workflows/release.yaml'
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
                self.write(release_wf, f'on: {trigger}\njobs:\n  test:\n    runs-on: ubuntu-latest\n'
                           f'    concurrency:\n      group: trunk\n      cancel-in-progress: {value}\n')
                self.assertEqual(self.findings(visibility='public'), {(R.TRUNK_CANCEL, release_wf)} if blocked else set())
        (self.repo / release_wf).unlink()
        # Outside the Epiow profile this ratchet checks shipping lanes; workflow-lint guards Verify.
        self.write(WORKFLOW, (
            'on:\n  push:\n    branches: [main]\n'
            'concurrency:\n  group: verify-${{ github.ref }}\n  cancel-in-progress: true\n'
            'jobs:\n  test:\n    runs-on: ubuntu-latest\n'
        ))
        self.assertEqual(self.findings(visibility='public'), set())

    def test_mega_crate_file_count_growth_is_no_longer_blocked(self):
        self.write('Cargo.toml', '[workspace]\nmembers = ["engine"]\n')
        self.write('engine/Cargo.toml', '[package]\nname = "crate"\n')
        for n in range(250):
            self.write(f'engine/src/{n}.rs', '')
        self.base = self.commit()
        self.write('engine/src/new.rs', '')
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
        categories = {
            R.PR_RUNNER, R.TRUNK_CANCEL, R.TEST_BINARY_BLOAT, R.ORPHAN_WORKSPACE,
            R.MIGRATION_NAME, R.HARDCODED_MERGE_RUNNER, R.PR_LABEL_RUNNER_ROUTING,
            R.PUBLIC_ONLY_JOB_GATE, R.SYLPHX_MIGRATE_LINT_PARITY,
            R.DUAL_MIGRATION_DIRS, R.UNBOUNDED_DUAL_TRACK,
        }
        records = {rule + ' some/path' for rule in categories}
        self.assertEqual(sc.tree_ratchet_records(records), records)

    def test_integration_test_binary_bloat_ratchet_and_grouped_harnesses(self):
        self.write('svc/Cargo.toml', '[package]\nname = "svc"\n')
        for n in range(10):
            self.write(f'svc/tests/t{n}.rs', 'fn t() {}\n')
        self.write('legacy/Cargo.toml', '[package]\nname = "legacy"\n')
        for n in range(14):
            self.write(f'legacy/tests/l{n}.rs', 'fn t() {}\n')
        self.base = self.commit()
        # Staying at <=10 binaries or adding submodule helpers under tests/group/ passes
        self.write('svc/tests/common/mod.rs', 'pub fn helper() {}\n')
        self.write('svc/tests/common/fixtures.rs', 'pub fn fx() {}\n')
        self.assertEqual(self.findings(), set())
        # Adding an 11th top-level integration test binary fails
        self.write('svc/tests/t10.rs', 'fn t() {}\n')
        self.assertEqual(self.findings(), {(R.TEST_BINARY_BLOAT, 'svc/Cargo.toml')})
        (self.repo / 'svc/tests/t10.rs').unlink()
        # Adding a tests/<dir>/main.rs binary also counts and fails at 11
        self.write('svc/tests/extra/main.rs', 'fn t() {}\n')
        self.assertEqual(self.findings(), {(R.TEST_BINARY_BLOAT, 'svc/Cargo.toml')})
        (self.repo / 'svc/tests/extra/main.rs').unlink()
        # Existing bloated crate (>10) fails on growth, passes when consolidating into grouped harness
        self.write('legacy/tests/l14.rs', 'fn t() {}\n')
        self.assertEqual(self.findings(), {(R.TEST_BINARY_BLOAT, 'legacy/Cargo.toml')})

    def test_orphan_cargo_workspace_catches_nested_workspaces_and_unlisted_or_excluded_crates(self):
        self.write('Cargo.toml', '[workspace]\nmembers = ["crates/*"]\nexclude = ["legacy-excluded"]\n')
        self.write('crates/core/Cargo.toml', '[package]\nname = "core"\n')
        self.write('legacy-excluded/Cargo.toml', '[package]\nname = "legacy-excluded"\n')
        self.write('services/ai/Cargo.toml', '[workspace]\nmembers = ["crates/*"]\n')
        self.write('services/ai/crates/ai-core/Cargo.toml', '[package]\nname = "ai-core"\n')
        self.base = self.commit()
        # Registered root workspace member passes
        self.write('crates/net/Cargo.toml', '[package]\nname = "net"\n')
        # New crate inside pre-existing nested sub-workspace passes
        self.write('services/ai/crates/ai-wire/Cargo.toml', '[package]\nname = "ai-wire"\n')
        self.assertEqual(self.findings(), set())
        # Hidden crate nested inside src/ outside root workspace fails (sylphx-forge pattern)
        self.write('crates/core/src/tree/Cargo.toml', '[package]\nname = "hidden-tree"\n')
        self.assertEqual(self.findings(), {(R.ORPHAN_WORKSPACE, 'crates/core/src/tree/Cargo.toml')})
        (self.repo / 'crates/core/src/tree/Cargo.toml').unlink()
        # Newly added excluded crate fails (keel excluded-packages pattern)
        self.write('Cargo.toml', '[workspace]\nmembers = ["crates/*"]\nexclude = ["legacy-excluded", "packages/hidden"]\n')
        self.write('packages/hidden/Cargo.toml', '[package]\nname = "hidden"\n')
        self.assertEqual(self.findings(), {(R.ORPHAN_WORKSPACE, 'packages/hidden/Cargo.toml')})
        (self.repo / 'packages/hidden/Cargo.toml').unlink()
        self.write('Cargo.toml', '[workspace]\nmembers = ["crates/*"]\nexclude = ["legacy-excluded"]\n')
        # Brand-new nested [workspace] fails
        self.write('tools/rogue/Cargo.toml', '[workspace]\nmembers = ["sub"]\n')
        self.write('tools/rogue/sub/Cargo.toml', '[package]\nname = "sub"\n')
        self.assertEqual(self.findings(), {(R.ORPHAN_WORKSPACE, 'tools/rogue/Cargo.toml')})
        # Test fixture Cargo.toml stays exempt
        (self.repo / 'tools/rogue/Cargo.toml').unlink()
        (self.repo / 'tools/rogue/sub/Cargo.toml').unlink()
        self.write('crates/core/tests/fixtures/sample/Cargo.toml', '[package]\nname = "fixture"\n')
        self.assertEqual(self.findings(), set())

    def test_hardcoded_merge_runner_and_pr_label_routing_ratchets(self):
        legacy_merge_only = (
            'on: [pull_request, merge_group]\n'
            'jobs:\n'
            '  existing:\n'
            "    runs-on: ${{ github.event_name == 'merge_group' && 'sylphx-linux-standard-merge' || 'sylphx-linux-standard' }}\n"
        )
        self.write(WORKFLOW, legacy_merge_only)
        self.base = self.commit()
        # Untouched pre-existing hardcoded -merge (without PR labels) remains forward-ratcheted
        self.write(WORKFLOW, legacy_merge_only + '    steps: []\n')
        # No new hardcoded-runner debt, but a retired alias no longer proves private spend.
        self.assertEqual(self.findings(), {('private-runner-spend', '.github/workflows')})
        self.assertEqual(self.findings(visibility='public'), set())
        # Rule #45 (no-pr-label-runner-routing) is zero-exemption hard-fail: even pre-existing
        # untouched PR-label routing on base fails unconditionally on any PR or trunk audit.
        legacy_pr_label = (
            'on: [pull_request, merge_group]\n'
            'jobs:\n'
            '  existing:\n'
            "    runs-on: ${{ (github.event_name == 'merge_group' || contains(github.event.pull_request.labels.*.name, 'ci:priority')) && 'sylphx-linux-standard-merge' || 'sylphx-linux-standard' }}\n"
        )
        self.write(WORKFLOW, legacy_pr_label)
        self.base = self.commit()
        self.write('README.md', 'unrelated change\n')
        self.assertEqual(self.findings(), {(R.PR_LABEL_RUNNER_ROUTING, WORKFLOW)})
        # Base-less full-tree audit also hard-fails Rule #45 and enforces the org-control workflow allowlist.
        head_tree = sc.Tree(str(self.repo), 'HEAD')
        self.addCleanup(head_tree.close)
        self.assertEqual(
            {(f['rule'], f['path']) for f in R.full_tree_findings(head_tree, sc.regular_paths, repository='SylphxAI/.github')},
            {(R.PR_LABEL_RUNNER_ROUTING, WORKFLOW), ('ci-standard-no-adhoc-workflow', WORKFLOW)},
        )
        # Migrating to centralized runner-select@main passes cleanly (non-runner PR label flags allowed)
        centralized = (
            'on: [pull_request, merge_group]\n'
            'jobs:\n'
            '  plan:\n'
            "    runs-on: ${{ github.event_name == 'merge_group' && 'sylphx-linux-merge' || 'sylphx-linux-small' }}\n"
            '    outputs:\n'
            '      runner-standard: ${{ steps.runners.outputs.standard }}\n'
            '    steps:\n'
            '      - id: runners\n'
            '        uses: SylphxAI/.github/.github/actions/runner-select@main\n'
            '  existing:\n'
            '    needs: plan\n'
            '    runs-on: ${{ needs.plan.outputs.runner-standard }}\n'
            '    env:\n'
            "      EMPTY_OK: ${{ contains(github.event.pull_request.labels.*.name, 'empty-ok') }}\n"
        )
        self.write(WORKFLOW, centralized)
        self.assertEqual(self.findings(), set())
        self.base = self.commit()
        # Adding a brand-new hardcoded -merge + PR-label job trips both ratchets at 0s
        self.write(WORKFLOW, centralized + (
            '  sneaky:\n'
            "    runs-on: ${{ contains(github.event.pull_request.labels.*.name, 'priority:p0') && 'sylphx-linux-standard-merge' || 'sylphx-linux-standard' }}\n"
        ))
        self.assertEqual(self.findings(), {
            ('private-runner-spend', '.github/workflows'),
            (R.HARDCODED_MERGE_RUNNER, WORKFLOW),
            (R.PR_LABEL_RUNNER_ROUTING, WORKFLOW),
        })
        # Even with the correct merge lane, PR-label runner routing alone is blocked (DM #1153)
        self.write(WORKFLOW, centralized + (
            '  label_router:\n'
            "    runs-on: ${{ github.event_name == 'merge_group' && 'sylphx-linux-merge' || contains(github.event.pull_request.labels.*.name, 'ci:priority') && 'sylphx-linux-large' || 'sylphx-linux-standard' }}\n"
        ))
        self.assertEqual(self.findings(), {(R.PR_LABEL_RUNNER_ROUTING, WORKFLOW)})
        # Indirect plan-job priority-label runner routing is also blocked
        self.write(WORKFLOW, centralized + (
            '  sneaky_plan:\n'
            "    runs-on: ${{ github.event_name == 'merge_group' && 'sylphx-linux-merge' || 'sylphx-linux-small' }}\n"
            '    steps:\n'
            "      - run: echo \"${{ contains(github.event.pull_request.labels.*.name, 'priority:p0') && 'sylphx-linux-large' || 'sylphx-linux-standard' }}\"\n"
        ))
        self.assertEqual(self.findings(), {(R.PR_LABEL_RUNNER_ROUTING, WORKFLOW)})
        # Selecting xlarge via runner-select on pull_request is still caught by no-pr-xlarge-gate
        self.write(WORKFLOW, (
            'on: [pull_request, merge_group]\n'
            'jobs:\n'
            '  plan:\n'
            "    runs-on: ${{ github.event_name == 'merge_group' && 'sylphx-linux-merge' || 'sylphx-linux-small' }}\n"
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

    def test_public_only_job_gate_in_private_repo_ratchet(self):
        safe = (
            'on: [push, pull_request]\n'
            'jobs:\n'
            '  dual:\n'
            "    if: (github.event.repository.visibility == 'public' || (github.event.repository.visibility == 'private' && (github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository)))\n"
            '    runs-on: sylphx-linux-small\n'
            '  priv_only:\n'
            "    if: github.event.repository.visibility == 'private'\n"
            '    runs-on: sylphx-linux-small\n'
        )
        self.write(WORKFLOW, safe)
        self.assertEqual(self.findings(visibility='private'), set())
        self.base = self.commit()
        # TryIt-style public-only job gate inside a private repo silently skips releases -> blocked
        trapped = safe + (
            '  ios_release:\n'
            "    if: github.ref == 'refs/heads/main' && github.event.repository.visibility == 'public'\n"
            '    runs-on: sylphx-linux-small\n'
        )
        self.write(WORKFLOW, trapped)
        self.assertEqual(self.findings(visibility='private'), {(R.PUBLIC_ONLY_JOB_GATE, WORKFLOW)})
        # On a genuinely public repository, the same gate is allowed
        self.assertEqual(self.findings(visibility='public'), set())
        # Negated private check (!= 'private') is also caught in private repos
        negated = safe + (
            '  not_private:\n'
            "    if: ${{ github.event.repository.visibility != 'private' }}\n"
            '    runs-on: sylphx-linux-small\n'
        )
        self.write(WORKFLOW, negated)
        self.assertEqual(self.findings(visibility='private'), {(R.PUBLIC_ONLY_JOB_GATE, WORKFLOW)})

    def test_sylphx_migrate_lint_ci_parity_ratchet(self):
        manifest = (
            'version = "1"\n'
            '[database.migrations]\n'
            'engine = "sylphx"\n'
            'dir = "db/sql"\n'
            'legacy_lint_baseline = "db/migrator/migrate-legacy-lint.json"\n'
        )
        ci_no_lint = (
            'on: [pull_request, merge_group]\n'
            'jobs:\n'
            '  test:\n'
            "    runs-on: ${{ github.event_name == 'merge_group' && 'sylphx-linux-merge' || 'sylphx-linux-small' }}\n"
            '    steps:\n'
            '      - run: echo ok\n'
        )
        ci_with_action = (
            'on: [pull_request, merge_group]\n'
            'jobs:\n'
            '  migrations:\n'
            "    runs-on: ${{ github.event_name == 'merge_group' && 'sylphx-linux-merge' || 'sylphx-linux-small' }}\n"
            '    steps:\n'
            '      - uses: SylphxAI/.github/.github/actions/sylphx-migrate-lint@main\n'
        )
        ci_with_cmd = (
            'on: [pull_request]\n'
            'jobs:\n'
            '  migrations:\n'
            '    runs-on: sylphx-linux-small\n'
            '    steps:\n'
            '      - run: sylphx migrate lint --dir db/sql\n'
        )
        # Seed repo without lint CI: zero-exemption hard-fail fires even on unrelated PRs & base-less full-tree scans
        self.write('sylphx.toml', manifest)
        self.write('db/sql/20261201000000_init.sql', 'SELECT 1;\n')
        self.write('db/migrator/migrate-legacy-lint.json', '{"findings":[]}\n')
        self.write(WORKFLOW, ci_no_lint)
        self.base = self.commit()

        self.write('README.md', 'unrelated docs\n')
        self.assertEqual(self.findings(), {(R.SYLPHX_MIGRATE_LINT_PARITY, 'sylphx.toml')})
        head_tree = sc.Tree(str(self.repo), 'HEAD')
        self.addCleanup(head_tree.close)
        self.assertEqual(
            {(f['rule'], f['path']) for f in R.full_tree_findings(head_tree, sc.regular_paths, repository='SylphxAI/app')},
            {(R.SYLPHX_MIGRATE_LINT_PARITY, 'sylphx.toml')},
        )

        # Adding a new SQL migration without pre-merge sylphx migrate lint also fails at 0s
        self.write('db/sql/20261206180000_add_col.sql', 'ALTER TABLE t ADD COLUMN x INT;\n')
        self.assertEqual(self.findings(), {(R.SYLPHX_MIGRATE_LINT_PARITY, 'sylphx.toml')})

        # Wiring reusable sylphx-migrate-lint@main action passes cleanly
        self.write(WORKFLOW, ci_with_action)
        self.assertEqual(self.findings(), set())
        self.base = self.commit()

        # Explicit CLI command on pull_request also passes cleanly
        self.write(WORKFLOW, ci_with_cmd)
        self.assertEqual(self.findings(), set())

        # Push-only workflow (not pull_request/merge_group) fails when stripping pre-merge parity
        self.write(WORKFLOW, ci_with_action.replace('[pull_request, merge_group]', '[push]'))
        self.assertEqual(self.findings(), {(R.SYLPHX_MIGRATE_LINT_PARITY, 'sylphx.toml')})

        # Local reusable workflow called from pull_request passes cleanly
        self.write(SHARED, ci_with_action.replace('[pull_request, merge_group]', 'workflow_call'))
        self.write(WORKFLOW, 'on: [pull_request]\njobs:\n  call:\n    uses: ./.github/workflows/jobs.yml\n')
        self.assertEqual(self.findings(), set())

        # Non-sylphx migration engine is not affected
        self.write('sylphx.toml', '[database.migrations]\nengine = "atlas"\ndir = "db/sql"\n')
        self.write(WORKFLOW, ci_no_lint)
        self.write('db/sql/20261206180100_atlas.sql', 'SELECT 1;\n')
        self.assertEqual(self.findings(), set())

    def test_no_dual_migration_dirs_blocks_competing_trees_same_scope(self):
        # Repo declares canonical [database.migrations] dir = "db/sql" (like SylphxAI/growth).
        self.write('sylphx.toml', '[database.migrations]\nengine = "atlas"\ndir = "db/sql"\n')
        self.write('db/sql/20261201000000_core.sql', 'SELECT 1;\n')
        self.write('services/money/migrations/20261201000000_init.sql', 'SELECT 1;\n')
        self.base = self.commit()

        # Adding another migration inside the declared canonical directory passes.
        self.write('db/sql/20261207080000_add_idx.sql', 'SELECT 1;\n')
        self.assertEqual(self.findings(), set())

        # Adding a SQL migration into a competing root directory (migrations/ alongside declared db/sql/) fails.
        self.write('migrations/20261207080100_dual.sql', 'SELECT 1;\n')
        self.assertEqual(self.findings(), {(R.DUAL_MIGRATION_DIRS, 'migrations/20261207080100_dual.sql')})

        # Independent service migration addition still passes when competing root file is removed.
        (self.repo / 'migrations/20261207080100_dual.sql').unlink()
        self.write('services/auth/migrations/20261207080200_role.sql', 'SELECT 1;\n')
        self.assertEqual(self.findings(), set())

        # Competing db/migrations alongside db/sql inside the same service fails even without sylphx.toml.
        self.write('services/auth/db/sql/20261207080300_a.sql', 'SELECT 1;\n')
        self.base = self.commit()
        self.write('services/auth/db/migrations/20261207080400_b.sql', 'SELECT 1;\n')
        self.assertEqual(
            self.findings(),
            {(R.DUAL_MIGRATION_DIRS, 'services/auth/db/migrations/20261207080400_b.sql')},
        )

    def test_no_unbounded_dual_track_requires_14d_bridge_or_clean_cut(self):
        self.write('crates/app/src/lib.rs', 'pub fn ok() {}\n')
        self.base = self.commit()

        # Ordinary non-legacy filenames and enforcement guards (e.g. delegated.rs, legacy-guard.ts) pass.
        self.write('crates/app/src/delegated.rs', 'pub fn delegated() {}\n')
        self.write('src/security/legacy-guard.ts', 'export const guard = true;\n')
        self.assertEqual(self.findings(), set())

        # Test files are exempt.
        self.write('crates/app/tests/legacy_compat.rs', 'fn t() {}\n')
        self.write('crates/app/src/legacy_helper_test.rs', 'fn t() {}\n')
        self.assertEqual(self.findings(), set())

        # Newly added production legacy/dual-track module without <=14d bridge header fails.
        self.write('crates/app/src/legacy_http.rs', 'pub fn old() {}\n')
        self.assertEqual(self.findings(), {(R.UNBOUNDED_DUAL_TRACK, 'crates/app/src/legacy_http.rs')})

        # Bridge exceeding 14 days (e.g. 30d) also fails.
        self.write('crates/app/src/legacy_http.rs', '// dual-track-bridge: 2026-12-07..2027-01-06\npub fn old() {}\n')
        self.assertEqual(self.findings(), {(R.UNBOUNDED_DUAL_TRACK, 'crates/app/src/legacy_http.rs')})

        # Bounded <=14d bridge passes cleanly.
        self.write('crates/app/src/legacy_http.rs', '// dual-track-bridge: 2026-12-07..2026-12-21\npub fn old() {}\n')
        self.assertEqual(self.findings(), set())
        self.base = self.commit()

        # Later editing the committed bridge to extend past 14 days fails.
        self.write('crates/app/src/legacy_http.rs', '// dual-track-bridge: 2026-12-07..2027-02-01\npub fn old() {}\n')
        self.assertEqual(self.findings(), {(R.UNBOUNDED_DUAL_TRACK, 'crates/app/src/legacy_http.rs')})
