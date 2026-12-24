"""Required workflow paths must propagate failures and jobs must be bounded."""

import importlib.util
import pathlib
import json
import subprocess
import sys
import tempfile
import os
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "workflow_contract", ROOT / ".github/actions/workflow-lint/contract.py"
)
contract = importlib.util.module_from_spec(SPEC)
sys.path.insert(0, str(ROOT / ".github/actions/workflow-lint"))
SPEC.loader.exec_module(contract)


def workflow(build="", steps="      - run: pytest", extra=""):
    return (
        "on: pull_request\njobs:\n  build:\n    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 10\n" + build + "    steps:\n" + steps + "\n"
        "  ci-ok:\n    needs: [build]\n    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 1\n    steps:\n      - run: echo ok\n" + extra
    )


class EnterprisePinTest(unittest.TestCase):
    sha = "a" * 40

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.event = self.root / "event.json"
        self.git("init", "-q")
        self.git("config", "user.name", "Workflow fixture")
        self.git("config", "user.email", "fixture@example.com")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args], text=True).strip()

    def write(self, text, file=".github/workflows/ci.yml"):
        path = self.root / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self):
        self.git("add", ".github")
        self.git("commit", "-qm", "workflow fixture")
        return self.git("rev-parse", "HEAD")

    def scan(self, base="", event="pull_request"):
        self.event.write_text(json.dumps({"pull_request": {"base": {"sha": base}},
                                          "merge_group": {"base_sha": base}, "before": base}))
        with patch.dict(os.environ, {"GITHUB_EVENT_NAME": event, "GITHUB_EVENT_PATH": str(self.event)}, clear=True):
            return [f for f in contract.scan_dir(self.root) if f.problem.startswith("first-party")]

    def test_enterprise_main_and_third_party_sha_pass(self):
        self.write(workflow(steps=(f"      - uses: actions/checkout@{self.sha}\n" + "\n".join(
            f"      - uses: {org}/.github/.github/actions/lint@main"
            for org in ("SylphxAI", "Cubeage", "EpiowAI", "OzyrixLtd")))))
        self.assertEqual(self.scan(), [])

    def test_new_shared_pin_fails_in_workflow_call_step_and_composite(self):
        self.write(workflow())
        base = self.commit()
        self.write(workflow(steps=f'      - {{uses: "sYlPhXaI/.github/.github/actions/lint@{self.sha}"}}',
                            extra=f"  call:\n    uses: Cubeage/.github/.github/workflows/check.yml@{self.sha}\n"))
        self.write(f"runs:\n  using: composite\n  steps:\n    - uses: OzyrixLtd/.github/a@{self.sha}\n",
                   ".github/actions/setup/action.yaml")
        for event in ("pull_request", "merge_group", "push"):
            with self.subTest(event=event):
                found = self.scan(base, event)
                self.assertEqual(len(found), 3)
                self.assertTrue(all(f.problem == "first-party enterprise .github refs must use @main, not a 40-hex SHA pin"
                                    for f in found))
                self.assertEqual(contract.exit_code(found, "report-only"), 1)

    def test_legacy_pin_survives_unrelated_edits_but_not_repin_or_duplicate(self):
        step = f"      - uses: SylphxAI/.github/.github/actions/lint@{self.sha}"
        self.write(workflow(steps=step))
        base = self.commit()
        self.write(workflow(steps="      - run: echo ok\n" + step + " # review"))
        self.assertEqual(self.scan(base), [])
        self.assertEqual(len(self.scan()), 1, "no baseline is not an exemption")
        self.write(workflow(steps=step.replace(self.sha, "b" * 40)))
        self.assertEqual(len(self.scan(base)), 1)
        self.write(workflow(steps=step + "\n" + step))
        self.assertEqual(len(self.scan(base)), 1)
        self.write(workflow(steps=step.replace(self.sha, "main")))
        self.assertEqual(self.scan(base), [])
        clean = self.commit()
        self.write(workflow(steps=step))
        self.assertEqual(len(self.scan(clean)), 1, "a removed pin cannot be restored")

    def test_enterprise_non_main_tag_is_not_grandfathered(self):
        self.write(workflow(steps="      - uses: EpiowAI/.github/lint@v1"))
        self.assertEqual([f.problem for f in self.scan(self.commit())],
                         ["first-party enterprise .github refs must use @main"])

    def test_shallow_checkout_resolves_event_base_by_sha(self):
        step = f"      - uses: Cubeage/.github/lint@{self.sha}"
        self.write(workflow(steps=step))
        base = self.commit()
        self.write(workflow(steps=step + " # unchanged reference"))
        self.commit()
        shallow = self.root / "shallow"
        self.git("clone", "-q", "--depth", "1", self.root.as_uri(), str(shallow))
        self.root = shallow
        self.assertIsNone(contract.git_output(shallow, "cat-file", "-e", base))
        self.assertEqual(self.scan(base, "merge_group"), [])
        self.assertIsNotNone(contract.git_output(shallow, "cat-file", "-e", base))


class ContractTest(unittest.TestCase):
    def scan(self, text):
        return contract.scan_workflow("ci.yml", text)

    def test_canonical_sizes_pass_and_retired_aliases_warn_in_report_only_and_block_in_enforce(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            folder = root / '.github/workflows'
            folder.mkdir(parents=True)
            path = folder / 'ci.yml'
            fixture = ('# optimistic-merge: advisory — Runner-policy fixture.\n'
                       'on: {event}\njobs:\n  build:\n    timeout-minutes: 5\n'
                       '    runs-on: {label}\n')
            with patch.dict(os.environ, {'GITHUB_REPOSITORY': 'OzyrixLtd/website'}, clear=True):
                for event in ('merge_group', 'push', 'release', 'workflow_dispatch', 'pull_request'):
                    sizes = ('small', 'standard', 'large', 'xlarge')
                    for size in (*sizes, 'merge'):
                        with self.subTest(event=event, size=size):
                            label = f'sylphx-linux-{size}'
                            path.write_text(fixture.format(event=event, label=label))
                            found = contract.scan_dir(root)
                            if (event == 'merge_group') == (size == 'merge'):
                                self.assertEqual(found, [])
                            else:
                                self.assertEqual(len(found), 1)
                                self.assertIn('private merge_group', found[0].problem)
                                self.assertTrue(found[0].blocking)
                                self.assertEqual(contract.exit_code(found, 'report-only'), 1)
                    retired = ('control', '2xlarge', 'large-main', 'poller-merge',
                               *(size + '-merge' for size in (*sizes, '2xlarge')))
                    for alias in retired:
                        with self.subTest(event=event, alias=alias):
                            label = f'sylphx-linux-{alias}'
                            path.write_text(fixture.format(event=event, label=label))
                            found = contract.scan_dir(root)
                            self.assertEqual(len(found), 1)
                            self.assertFalse(found[0].blocking)
                            self.assertIn(f'{event} runs-on selects retired build runner aliases', found[0].problem)
                            self.assertIn(label, found[0].problem)
                            self.assertEqual(contract.exit_code(found, 'report-only'), 0)
                            self.assertEqual(contract.exit_code(found, 'enforce'), 1)

    def test_public_merge_group_cannot_select_private_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            path = root / '.github/workflows/ci.yml'
            path.parent.mkdir(parents=True)
            event = root / 'event.json'
            event.write_text(json.dumps({'repository': {'private': False}}))
            env = {'GITHUB_REPOSITORY': 'OzyrixLtd/website', 'GITHUB_EVENT_PATH': str(event)}
            with patch.dict(os.environ, env, clear=True):
                text = 'on: merge_group\njobs:\n  build:\n    timeout-minutes: 5\n    runs-on: ubuntu-latest\n'
                path.write_text(text)
                self.assertEqual(contract.scan_dir(root), [])
                path.write_text(text.replace('ubuntu-latest', 'sylphx-linux-merge'))
                found = contract.scan_dir(root)
                self.assertEqual(len(found), 1)
                self.assertTrue(found[0].blocking)
                self.assertIn('outside a private merge_group', found[0].problem)

    def test_retired_alias_main_emits_warning_in_report_only_and_error_in_enforce(self):
        findings = self.scan(workflow().replace('runs-on: ubuntu-latest', 'runs-on: sylphx-linux-standard-merge', 1))
        self.assertEqual(len(findings), 1)
        self.assertFalse(findings[0].blocking)
        for mode, expected_code, prefix in (('report-only', 0, '::warning '), ('enforce', 1, '::error ')):
            with self.subTest(mode=mode), \
                    patch.dict(contract.os.environ, {'CONTRACT_MODE': mode}, clear=True), \
                    patch.object(contract, 'delivered', return_value=False), \
                    patch.object(contract, 'scan_dir', return_value=findings), \
                    patch('builtins.print') as output:
                self.assertEqual(contract.main(), expected_code)
                self.assertTrue(output.call_args_list[0].args[0].startswith(prefix))
                self.assertIn('retired build runner aliases', output.call_args_list[0].args[0])

    def test_retired_alias_is_checked_on_reachable_paths_only(self):
        def fixture(selector):
            return f'on: merge_group\njobs:\n  build:\n    timeout-minutes: 5\n    runs-on: {selector}\n'

        self.assertEqual(self.scan(fixture("${{ github.event_name == 'push' && 'sylphx-linux-large-merge' || 'sylphx-linux-merge' }}")), [])
        found = self.scan(fixture("${{ format('sylphx-linux-{0}-merge', 'large') }}"))
        self.assertTrue(any('retired build runner aliases' in item.problem for item in found))
        for route in ('ubuntu-latest', 'sylphx-linux-merge'):
            with self.subTest(route=route):
                self.assertEqual(self.scan(fixture(route)), [])

    def test_hands_off_skips_before_reading_workflows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            folder = root / '.github/workflows'
            folder.mkdir(parents=True)
            (folder / 'invalid.yml').write_text('invalid: [')
            with patch.dict(os.environ, {'GITHUB_REPOSITORY': 'SylphxAI/bgca'}, clear=True):
                self.assertEqual(contract.scan_dir(root), [])

    def test_valid(self):
        self.assertEqual(self.scan(workflow()), [])

    def test_unknown_runner_blocks_even_report_only(self):
        found = self.scan(workflow().replace('runs-on: ubuntu-latest', 'runs-on: ${{ inputs.runner }}', 1))
        self.assertEqual(len(found), 1)
        self.assertIn('pull_request runs-on cannot be evaluated', found[0].problem)
        self.assertIn('inputs.runner', found[0].problem)
        self.assertEqual(contract.exit_code(found, 'report-only'), 1)

    def test_repository_workflows_have_no_manual_gates(self):
        # Existing timeout/failure-mask findings have a report-only rollout.
        self.assertEqual([f for f in contract.scan_dir(ROOT) if ": manual " in f.problem], [])

    def test_manual_approval_actions_are_forbidden(self):
        problem = "job build: manual approval gate is forbidden; deployments and checks must run automatically"
        for action in ("trstringer/manual-approval@v1", "org/manual-approval@" + "a" * 40,
                       "./.github/actions/manual-approval"):
            with self.subTest(action=action):
                found = self.scan(workflow(steps=f"      - uses: {action}"))
                self.assertEqual(found, [contract.Finding("ci.yml", 7, problem, blocking=True)])

    def test_manual_booking_in_job_and_step_conditions_and_run(self):
        problem = (
            "job build: manual maintenance-window booking (window:booked) is forbidden; "
            "use rolling updates or workload-scheduled automatic windows"
        )
        for marker in ("window:booked", "booked-maintenance-window", "maintenance-window"):
            condition = "contains(github.event.pull_request.labels.*.name, '" + marker + "')"
            cases = (
                (workflow(build=f"    if: {condition}\n"), 6),
                (workflow(steps=f"      - if: {condition}\n        run: deploy"), 7),
                (workflow(steps=f"      - run: |\n          test label = {marker}\n          deploy"), 7),
            )
            for text, line in cases:
                with self.subTest(marker=marker, text=text):
                    self.assertEqual(self.scan(text), [contract.Finding("ci.yml", line, problem, blocking=True)])

    def test_optional_jobs_cannot_require_manual_gates(self):
        extra = (
            "  deploy:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n"
            "    if: contains(github.event.pull_request.labels.*.name, 'window:booked')\n"
            "    steps:\n      - uses: trstringer/manual-approval@v1\n"
        )
        found = self.scan(workflow(extra=extra))
        self.assertEqual(len(found), 2)
        self.assertTrue(all(f.problem.startswith("job deploy:") for f in found))

    def test_reusable_workflow_calls_cannot_require_booking(self):
        found = self.scan(
            "jobs:\n  deploy:\n    uses: org/repo/.github/workflows/deploy.yml@main\n"
            "    if: contains(github.event.pull_request.labels.*.name, 'window:booked')\n"
        )
        self.assertEqual(len(found), 1)
        self.assertIn("manual maintenance-window booking", found[0].problem)

    def test_automatic_rollouts_and_unrelated_text_pass(self):
        self.assertEqual(self.scan(workflow(
            build="    name: Replace window:booked and manual-approval\n",
            steps=("      # Retire the window:booked gate and trstringer/manual-approval.\n"
                   "      - uses: org/automatic-deploy@v1\n"
                   "      - if: github.ref == 'refs/heads/main'\n"
                   "        run: |\n"
                   "          deploy --rolling\n"
                   "          schedule --from-workload --batch --announce --execute"),
        )), [])

    def test_missing_timeout(self):
        found = self.scan(workflow().replace("    timeout-minutes: 10\n", ""))
        self.assertEqual(len(found), 1)
        self.assertIn("timeout-minutes", found[0].problem)
        self.assertEqual(found[0].line, 4)

    def test_reusable_call_cannot_have_timeout(self):
        self.assertEqual(self.scan("jobs:\n  call:\n    uses: org/repo/.github/workflows/ci.yml@main\n"), [])

    def test_continue_on_error_in_required_job_and_step(self):
        for value in ("true", "${{ matrix.allow_failure }}"):
            for text in (workflow(build=f"    continue-on-error: {value}\n"),
                         workflow(steps=f"      - run: pytest\n        continue-on-error: {value}")):
                self.assertEqual(len(self.scan(text)), 1)
        self.assertEqual(self.scan(workflow(build="    continue-on-error: false\n")), [])

    def test_failure_mask_in_required_run(self):
        for command in ("pytest || true", "pytest ||true", "pytest || \\\n          true"):
            self.assertEqual(len(self.scan(workflow(steps=f"      - run: |\n          {command}"))), 1)

    def test_comments_and_quoted_text_are_not_commands(self):
        for command in ("echo 'pytest || true'", "echo '||' true", "pytest # || true"):
            self.assertEqual(self.scan(workflow(steps=f"      - run: |\n          {command}")), [])

    def test_transitive_needs_block_sequence_and_scalar(self):
        text = workflow().replace("needs: [build]", "needs:\n      - build")
        text = text.replace("    steps:\n      - run: pytest", "    needs: setup\n    steps:\n      - run: pytest")
        text += "  setup:\n    runs-on: ubuntu-latest\n    timeout-minutes: 1\n    steps:\n      - run: setup || true\n"
        self.assertEqual(len(self.scan(text)), 1)

    def test_optional_jobs_can_mask_failures_but_need_timeout(self):
        extra = "  report:\n    runs-on: ubuntu-latest\n    timeout-minutes: 1\n    continue-on-error: true\n    steps:\n      - run: report || true\n"
        self.assertEqual(self.scan(workflow(extra=extra)), [])
        self.assertEqual(len(self.scan(workflow(extra=extra.replace("    timeout-minutes: 1\n", "")))), 1)

    def test_without_aggregate_every_job_is_required(self):
        self.assertEqual(len(self.scan("jobs:\n  test:\n    timeout-minutes: 1\n    steps:\n      - run: pytest || true\n")), 1)

    def test_flow_style_jobs_are_parsed(self):
        self.assertEqual(len(self.scan("jobs: {test: {steps: [{run: 'pytest || true'}]}}")), 2)

    def test_shared_aggregates_and_api_aggregate(self):
        text = workflow(build="    continue-on-error: true\n").replace("  ci-ok:", "  verdict:")
        text = text.replace("      - run: echo ok", "      - uses: SylphxAI/.github/.github/actions/needs-pass@main")
        self.assertEqual(len(self.scan(text)), 1)
        # An API aggregate without local needs must not leave other jobs unchecked.
        self.assertEqual(len(self.scan(workflow(build="    continue-on-error: true\n").replace("    needs: [build]\n", ""))), 1)

    def test_cyclic_graph_terminates(self):
        text = workflow(build="    needs: ci-ok\n    continue-on-error: true\n")
        self.assertEqual(len(self.scan(text)), 1)

    def test_polling_aggregate_keeps_all_jobs_required_beside_local_verdict(self):
        text = workflow(extra=(
            "  report:\n    runs-on: ubuntu-latest\n    timeout-minutes: 1\n"
            "    steps:\n      - run: report || true\n"
            "  cross-workflow:\n    runs-on: ubuntu-latest\n    timeout-minutes: 1\n"
            "    steps:\n      - uses: SylphxAI/.github/.github/actions/ci-ok-polling@main\n"
        ))
        found = self.scan(text)
        self.assertEqual(len(found), 1)
        self.assertIn("job report: || true hides a required failure", found[0].problem)

    def test_confirmed_delivered_property_skips(self):
        with patch.dict(contract.os.environ, {"GITHUB_ACTIONS": "true"}, clear=True), \
                patch.object(contract, "delivered", return_value=True), \
                patch.object(contract, "scan_dir", side_effect=AssertionError("must skip")), \
                patch("builtins.print"):
            self.assertEqual(contract.main(), 0)

    def test_main_reports_then_enforces(self):
        findings = self.scan(workflow(build="    continue-on-error: true\n"))
        for mode, expected in (("report-only", 0), ("enforce", 1)):
            with patch.dict(contract.os.environ, {"CONTRACT_MODE": mode}, clear=True), \
                    patch.object(contract, "delivered", return_value=False), \
                    patch.object(contract, "scan_dir", return_value=findings), \
                    patch("builtins.print") as output:
                self.assertEqual(contract.main(), expected)
                self.assertIn("1 violation(s)", output.call_args.args[0])

    def test_modes(self):
        with self.assertRaises(ValueError):
            contract.exit_code([], "unknown")
        findings = self.scan(workflow(build="    continue-on-error: true\n"))
        self.assertEqual(contract.exit_code(findings, "report-only"), 0)
        self.assertEqual(contract.exit_code(findings, "enforce"), 1)
        self.assertEqual(contract.exit_code([], "enforce"), 0)

    def test_manual_gates_always_fail_and_emit_errors(self):
        for steps in ("      - uses: trstringer/manual-approval@v1",
                      "      - run: check window:booked"):
            # The same job also has a legacy finding: report-only keeps it a warning.
            findings = self.scan(workflow(build="    continue-on-error: true\n", steps=steps))
            for mode in ("report-only", "enforce"):
                with self.subTest(steps=steps, mode=mode), \
                        patch.dict(contract.os.environ, {"CONTRACT_MODE": mode}, clear=True), \
                        patch.object(contract, "delivered", return_value=False), \
                        patch.object(contract, "scan_dir", return_value=findings), \
                        patch("builtins.print") as output:
                    self.assertEqual(contract.main(), 1)
                    annotations = [c.args[0] for c in output.call_args_list[:-1]]
                    self.assertEqual(len(annotations), 2)
                    self.assertTrue(any(a.startswith("::error ") and ": manual " in a for a in annotations))
                    legacy = next(a for a in annotations if "continue-on-error" in a)
                    self.assertTrue(legacy.startswith("::warning " if mode == "report-only" else "::error "))


class AntiCiTheaterTest(unittest.TestCase):
    def scan(self, text):
        return contract.scan_workflow(".github/workflows/ci.yml", text)

    def test_sync_verify_call_flagged_in_pr_and_merge_group(self):
        text = (
            "on: [pull_request, merge_group]\n"
            "jobs:\n"
            "  verify:\n"
            "    uses: ./.github/workflows/verify.yml\n"
        )
        found = self.scan(text)
        self.assertEqual(len(found), 1)
        self.assertIn("synchronous call to verify.yml", found[0].problem)
        self.assertFalse(found[0].blocking)

    def test_sync_verify_call_allowed_on_push_only_or_post_merge_if(self):
        push_only = (
            "on:\n  push:\n    branches: [main]\n"
            "jobs:\n  verify:\n    uses: ./.github/workflows/verify.yml\n"
        )
        self.assertEqual(self.scan(push_only), [])
        gated = (
            "on: [pull_request, push]\n"
            "jobs:\n  verify:\n    if: github.event_name == 'push'\n"
            "    uses: ./.github/workflows/verify.yml\n"
        )
        self.assertEqual(self.scan(gated), [])

    def test_control_only_job_on_standard_runner_flagged(self):
        text = (
            "on: pull_request\n"
            "jobs:\n"
            "  stack:\n"
            "    runs-on: sylphx-linux-standard\n"
            "    timeout-minutes: 5\n"
            "    steps:\n"
            "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n"
            "      - uses: SylphxAI/.github/.github/actions/stack-conformance@main\n"
            "  ci-ok:\n"
            "    needs: [stack]\n"
            "    runs-on: sylphx-linux-standard\n"
            "    timeout-minutes: 5\n"
            "    steps:\n"
            "      - uses: SylphxAI/.github/.github/actions/ci-ok@main\n"
        )
        found = self.scan(text)
        self.assertEqual(len(found), 2)
        self.assertTrue(all("move to sylphx-linux-small" in f.problem for f in found))

    def test_control_job_on_small_runner_and_build_job_on_standard_pass(self):
        text = (
            "on: pull_request\n"
            "jobs:\n"
            "  stack:\n"
            "    runs-on: sylphx-linux-small\n"
            "    timeout-minutes: 5\n"
            "    steps:\n"
            "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n"
            "      - uses: SylphxAI/.github/.github/actions/stack-conformance@main\n"
            "  unit:\n"
            "    runs-on: sylphx-linux-standard\n"
            "    timeout-minutes: 10\n"
            "    steps:\n"
            "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n"
            "      - run: bun test\n"
            "  ci-ok:\n"
            "    needs: [stack, unit]\n"
            "    runs-on: sylphx-linux-small\n"
            "    timeout-minutes: 5\n"
            "    steps:\n"
            "      - uses: SylphxAI/.github/.github/actions/ci-ok@main\n"
        )
        self.assertEqual(self.scan(text), [])

    def test_ungated_docker_build_flagged_while_path_gated_passes(self):
        ungated = (
            "on: pull_request\n"
            "jobs:\n"
            "  img:\n"
            "    runs-on: sylphx-linux-large\n"
            "    timeout-minutes: 15\n"
            "    steps:\n"
            "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n"
            "      - run: docker build -t app .\n"
        )
        found = self.scan(ungated)
        self.assertEqual(len(found), 1)
        self.assertIn("ungated docker build", found[0].problem)

        gated_job = ungated.replace(
            "  img:\n",
            "  img:\n    if: fromJSON(needs.plan.outputs.run).api\n",
        )
        self.assertEqual(self.scan(gated_job), [])

        gated_paths = ungated.replace(
            "on: pull_request\n",
            "on:\n  pull_request:\n    paths: ['Dockerfile', 'crates/**']\n",
        )
        self.assertEqual(self.scan(gated_paths), [])

        action_ungated = ungated.replace(
            "run: docker build -t app .",
            "uses: docker/build-push-action@1111111111111111111111111111111111111111",
        )
        self.assertEqual(len(self.scan(action_ungated)), 1)


class EnterpriseDirectTrunkContractTest(unittest.TestCase):
    def test_trunk_verify_finishes_active_main_runs_and_allows_pr_cancellation(self):
        serial_verify = (
            "name: Verify\n"
            "on:\n  push:\n    branches: [main]\n"
            "concurrency:\n  group: verify-${{ github.ref }}\n  cancel-in-progress: false\n"
            "jobs:\n  test:\n    runs-on: sylphx-linux-standard\n    timeout-minutes: 10\n    steps:\n      - run: echo ok\n"
        )
        path = ".github/workflows/verify.yml"
        self.assertEqual(contract.scan_workflow(path, serial_verify), [])

        mixed = serial_verify.replace("on:\n", "on:\n  pull_request:\n")
        pr_only_cancel = "${{ github.event_name == 'pull_request' }}"
        for workflow in (serial_verify, mixed):
            self.assertEqual(contract.scan_workflow(path, workflow.replace("false", pr_only_cancel)), [])
        pr_only = serial_verify.replace("  push:\n    branches: [main]", "  pull_request:")
        self.assertEqual(contract.scan_workflow(path, pr_only.replace("false", "true")), [])

        for value in ("true", "${{ github.event_name == 'push' }}"):
            with self.subTest(value=value):
                found = contract.scan_workflow(path, serial_verify.replace("false", value))
                self.assertTrue(any("cancels active main verification" in f.problem for f in found), found)

        serial_release = serial_verify.replace("name: Verify", "name: Release")
        self.assertEqual(contract.scan_workflow(".github/workflows/release.yml", serial_release), [])

    def test_gha_cache_mode_max_flagged_while_registry_cache_and_probe_pass(self):
        bad_run = (
            "name: Verify\n"
            "on:\n  push:\n    branches: [main]\n"
            "jobs:\n  img:\n    runs-on: sylphx-linux-large\n    timeout-minutes: 20\n"
            "    steps:\n      - run: docker buildx build --cache-to type=gha,scope=app,mode=max .\n"
        )
        found = contract.scan_workflow(".github/workflows/verify.yml", bad_run)
        self.assertTrue(any("type=gha with mode=max" in f.problem for f in found), found)

        bad_action = (
            "name: CI\n"
            "on: push\n"
            "jobs:\n  img:\n    runs-on: sylphx-linux-large\n    timeout-minutes: 20\n"
            "    steps:\n      - uses: docker/build-push-action@1111111111111111111111111111111111111111\n"
            "        with:\n          cache-to: type=gha,scope=api,mode=max,ignore-error=true\n"
        )
        found_act = contract.scan_workflow(".github/workflows/ci.yml", bad_action)
        self.assertTrue(any("type=gha with mode=max" in f.problem for f in found_act), found_act)

        good_registry = bad_run.replace(
            "type=gha,scope=app,mode=max",
            "type=registry,ref=registry.sylphx.com/app/web:buildcache,mode=max,oci-mediatypes=true,image-manifest=true",
        )
        self.assertEqual(contract.scan_workflow(".github/workflows/verify.yml", good_registry), [])
        self.assertEqual(contract.scan_workflow(".github/workflows/actions-cache-door-readback.yml", bad_run), [])

    def test_legacy_optimistic_merge_in_sylphx_toml_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / ".github/workflows").mkdir(parents=True)
            (root / "sylphx.toml").write_text('version = "1"\n[ci]\nmerge = "optimistic"\non_red = "notify"\n')
            with patch.dict(os.environ, {}, clear=True):
                found = contract.scan_dir(root)
            self.assertTrue(any('merge = "optimistic" is retired' in f.problem for f in found), found)
            (root / "sylphx.toml").write_text('version = "1"\n[ci]\nmerge = "direct"\n')
            with patch.dict(os.environ, {}, clear=True):
                self.assertEqual(contract.scan_dir(root), [])


class NativeWorkflowTest(unittest.TestCase):
    def test_standalone_checks_need_no_ci_ok_dependency_or_advisory_comment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            folder = root / ".github/workflows"
            folder.mkdir(parents=True)
            (folder / "ci.yml").write_text(workflow().replace("on: pull_request", "on: [pull_request, merge_group]"))
            (folder / "migration-guard.yml").write_text(
                "on: [pull_request, merge_group]\n"
                "jobs: {migration-guard: {runs-on: ubuntu-latest, timeout-minutes: 5}}\n"
            )
            (folder / "web-smoke.yml").write_text(
                "on: pull_request\n"
                "concurrency: smoke-${{ github.ref }}\n"
                "jobs: {smoke: {runs-on: ubuntu-latest, timeout-minutes: 5}}\n"
            )
            with patch.dict(os.environ, {}, clear=True):
                self.assertEqual(contract.scan_dir(root), [])


if __name__ == "__main__":
    unittest.main()
