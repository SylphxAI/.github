#!/usr/bin/env python3
"""Tests for the ci-range action (range and lane selection) and the needs-pass verdict."""

from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]


def load(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ci_range = load("ci_range", ROOT / ".github" / "actions" / "ci-range" / "ci_range.py")
needs_pass = load("needs_pass", ROOT / ".github" / "actions" / "needs-pass" / "needs_pass.py")

LANES = ci_range.parse_lanes("""
lint:
test: src/* tests/*   # comment
e2e: web/*
""")


class ParseLanesTest(unittest.TestCase):
    def test_parses_names_and_patterns(self) -> None:
        self.assertEqual(LANES, {"lint": [], "test": ["src/*", "tests/*"], "e2e": ["web/*"]})

    def test_empty_lanes_support_base_only_callers(self) -> None:
        for text in ("", " \n\t", "# only a comment"):
            with self.subTest(text=text):
                self.assertEqual(ci_range.parse_lanes(text), {})

    def test_rejects_bad_or_duplicate_names(self) -> None:
        for text in ("bad name: x", "a:\na:", ": src/*"):
            with self.assertRaises(ValueError, msg=text):
                ci_range.parse_lanes(text)


class SelectTest(unittest.TestCase):
    def test_no_base_runs_everything(self) -> None:
        self.assertEqual(ci_range.select(LANES, None), {"lint": True, "test": True, "e2e": True})

    def test_patterns_cross_directories(self) -> None:
        self.assertEqual(ci_range.select(LANES, ["src/deep/a.rs"]), {"lint": True, "test": True, "e2e": False})
        self.assertEqual(ci_range.select(LANES, ["README.md"]), {"lint": True, "test": False, "e2e": False})

    def test_workflow_change_runs_everything(self) -> None:
        self.assertTrue(all(ci_range.select(LANES, [".github/workflows/ci.yml"]).values()))

    def test_explicit_default_matches_omitted(self) -> None:
        for changed in (None, [], [".github/workflows/other.yml"],
                        [".github/actions/build/action.yml"], [".github/README.md"],
                        [".githubish/file"], ["src/lib.rs"], ["README.md"]):
            with self.subTest(changed=changed):
                self.assertEqual(ci_range.select(LANES, changed),
                                 ci_range.select(LANES, changed, global_patterns=".github/*"))

    def test_full_global_pattern_runs_all_for_any_changed_file(self) -> None:
        for path in ("README.md", "src/deep/lib.rs", ".github/workflows/other.yml"):
            self.assertTrue(all(ci_range.select(LANES, [path], global_patterns="*").values()))
        self.assertEqual(ci_range.select(LANES, [], global_patterns="*"),
                         {"lint": True, "test": False, "e2e": False})

    def test_narrow_global_patterns_select_only_build_owners(self) -> None:
        patterns = ".github/workflows/build.yml\n .github/actions/build/*\t Cargo.lock"
        for path in (".github/workflows/build.yml", ".github/actions/build/deep/run.py", "Cargo.lock"):
            with self.subTest(path=path):
                self.assertTrue(all(ci_range.select(LANES, [path], global_patterns=patterns).values()))
        for path in (".github/workflows/other.yml", ".github/actions/unrelated/action.yml", "README.md"):
            with self.subTest(path=path):
                self.assertEqual(ci_range.select(LANES, [path], global_patterns=patterns),
                                 {"lint": True, "test": False, "e2e": False})
        self.assertEqual(ci_range.select(LANES, ["src/lib.rs"], global_patterns=patterns),
                         {"lint": True, "test": True, "e2e": False})

    def test_empty_global_patterns_preserve_lane_matching(self) -> None:
        lanes = {"workflow": [".github/workflows/*"], "source": ["src/*"]}
        for patterns in ("", " \n\t", "# comment only\n"):
            self.assertEqual(ci_range.select(lanes, [".github/workflows/other.yml"], global_patterns=patterns),
                             {"workflow": True, "source": False})

    def test_global_exclusions_distinguish_workflows_from_shared_actions_and_toolchains(self) -> None:
        lanes = ci_range.parse_lanes("""
        workflows: .github/workflows/*
        rust: Cargo.toml Cargo.lock rust-toolchain* crates/*
        migrations: db/migrations/*
        """)
        patterns = """
        .github/*               # shared actions and unclassified .github paths stay global
        !.github/workflows/*    # workflow-only edits stay in the workflows lane
        !.github/*.md
        !.github/ISSUE_TEMPLATE/*
        !.github/CODEOWNERS
        """
        for workflow_only in ([".github/workflows/ci.yml"],
                              [".github/workflows/release.yml"],
                              [".github/workflows/ci.yml", ".github/CODEOWNERS"]):
            with self.subTest(workflow_only=workflow_only):
                self.assertEqual(ci_range.select(lanes, workflow_only, global_patterns=patterns),
                                 {"workflows": True, "rust": False, "migrations": False})
        for metadata_only in ([".github/CODEOWNERS"], [".github/SECURITY.md"],
                              [".github/ISSUE_TEMPLATE/bug_report.md"]):
            with self.subTest(metadata_only=metadata_only):
                self.assertEqual(ci_range.select(lanes, metadata_only, global_patterns=patterns),
                                 {"workflows": False, "rust": False, "migrations": False})
        for global_hit in ([".github/actions/setup/action.yml"],
                           [".github/workflows/ci.yml", ".github/actions/setup/action.yml"],
                           [".github/scripts/new-helper.py"]):
            with self.subTest(global_hit=global_hit):
                self.assertEqual(ci_range.select(lanes, global_hit, global_patterns=patterns),
                                 {"workflows": True, "rust": True, "migrations": True})
        self.assertEqual(
            ci_range.select(lanes, [".github/workflows/ci.yml", "rust-toolchain.toml"], global_patterns=patterns),
            {"workflows": True, "rust": True, "migrations": False},
        )

    def test_ordered_global_reinclusion_and_character_classes(self) -> None:
        lanes = {"workflows": [".github/workflows/*"], "rust": ["crates/*"]}
        patterns = ".github/* !.github/workflows/* .github/workflows/ci.yml"
        self.assertEqual(ci_range.select(lanes, [".github/workflows/release.yml"], global_patterns=patterns),
                         {"workflows": True, "rust": False})
        self.assertEqual(ci_range.select(lanes, [".github/workflows/ci.yml"], global_patterns=patterns),
                         {"workflows": True, "rust": True})
        self.assertEqual(ci_range.select(lanes, [".github/actions/build/action.yml"], global_patterns=patterns),
                         {"workflows": True, "rust": True})
        self.assertEqual(ci_range.select({"a": ["src/*"]}, ["!literal"], global_patterns="[!x]literal"),
                         {"a": True})

    def test_invalid_global_exclusions_fail_closed(self) -> None:
        for bad in ("!", ".github/* !", "!.github/workflows/*", "!.github/workflows/* .github/*"):
            for changed in ([".github/workflows/ci.yml"], None):
                with self.subTest(bad=bad, changed=changed):
                    with self.assertRaises(ValueError):
                        ci_range.select(LANES, changed, global_patterns=bad)

    def test_global_configuration_cannot_hide_an_unknown_range(self) -> None:
        for patterns in ("", ".github/actions/build/*"):
            self.assertTrue(all(ci_range.select(LANES, None, global_patterns=patterns).values()))
            self.assertEqual(ci_range.select({}, None, global_patterns=patterns), {})

    def test_only_still_overrides_global_configuration(self) -> None:
        self.assertEqual(ci_range.select(LANES, [".github/actions/build/action.yml"], "e2e",
                                         global_patterns=".github/actions/build/*"),
                         {"lint": False, "test": False, "e2e": True})
        self.assertEqual(ci_range.select(LANES, ["README.md"], "test", global_patterns=""),
                         {"lint": False, "test": True, "e2e": False})

    def test_star_always_runs(self) -> None:
        self.assertEqual(ci_range.select({"a": ["*"], "b": ["x/*"]}, []), {"a": True, "b": False})

    def test_only_narrows_by_job_name(self) -> None:
        run = ci_range.select(LANES, None, "verify / test (linux),verified")
        self.assertEqual(run, {"lint": False, "test": True, "e2e": False})

    def test_only_runs_a_named_lane_outside_the_range(self) -> None:
        # A dispatch naming lanes on an already verified head (empty range)
        # runs those lanes and nothing else.
        self.assertEqual(ci_range.select(LANES, [], "lint,e2e"), {"lint": True, "test": False, "e2e": True})
        self.assertEqual(ci_range.select(LANES, ["README.md"], "e2e")["e2e"], True)

    def test_only_drops_a_selected_lane_it_does_not_name(self) -> None:
        self.assertEqual(ci_range.select(LANES, ["src/a.rs", "web/b.ts"], "e2e"), {"lint": False, "test": False, "e2e": True})

    def test_only_with_no_known_lane_runs_the_selection(self) -> None:
        self.assertEqual(ci_range.select(LANES, None, "verified,plan"), {"lint": True, "test": True, "e2e": True})


class BaseTest(unittest.TestCase):
    def test_pr_code_dispatch_selects_the_dispatched_base(self) -> None:
        payload = {'inputs': {'code-merge': 'c' * 40, 'code-base': 'b' * 40}}
        self.assertEqual(ci_range.base_for('workflow_dispatch', payload, 'o/r', 'ci.yml', 'main'), 'b' * 40)
        payload['inputs']['code-base'] = 'missing'
        with self.assertRaises(ValueError):
            ci_range.base_for('workflow_dispatch', payload, 'o/r', 'ci.yml', 'main')

    def test_pull_request_and_merge_group(self) -> None:
        self.assertEqual(ci_range.base_for("pull_request", {"pull_request": {"base": {"sha": "a1"}}}, "o/r", "ci.yml", "main"), "a1")
        self.assertEqual(ci_range.base_for("merge_group", {"merge_group": {"base_sha": "b2"}}, "o/r", "ci.yml", "main"), "b2")

    def test_schedule_has_no_base(self) -> None:
        self.assertEqual(ci_range.base_for("schedule", {}, "o/r", "verify.yml", "main"), "")


# `gh api` for a push: only the commit in GH_VERIFIED has a verified run, and the
# list answers exact commit reads alone, so nothing can lean on complete history.
FAKE_GH = r"""#!/usr/bin/env python3
import json, os, re, sys
path = sys.argv[2]
verified = os.environ["GH_VERIFIED"]
if verified == "unavailable":
    print("HTTP/2.0 502 Bad Gateway\nRetry-After: 0\n")
    sys.exit(1)
identity = dict(id=7, full_name="o/r")
run = dict(id=5, workflow_id=6, check_suite_id=8, run_attempt=1, repository=identity, head_repository=identity,
           event="push", head_branch="main", path=".github/workflows/ci.yml", head_sha=verified)
job = dict(id=9, run_id=5, run_attempt=1, head_sha=verified, name="verified", status="completed", conclusion="success",
           check_run_url="https://api.github.com/repos/o/r/check-runs/77")
if "/check-runs?" in path:
    sha = path.split("/commits/", 1)[1].split("/", 1)[0]
    checks = [dict(id=77, app=dict(id=15368, slug="github-actions"), head_sha=sha,
                   name="verified", status="completed", conclusion="success")] if sha == verified else []
    body = dict(total_count=len(checks), check_runs=checks)
elif "/jobs?" in path:
    body = dict(total_count=1, jobs=[job])
elif "/check-runs/" in path:
    body = dict(id=77, app=dict(id=15368, slug="github-actions"), head_sha=verified, name="verified",
                check_suite=dict(id=8), details_url="https://github.com/o/r/actions/runs/5/job/9",
                status="completed", conclusion="success")
else:
    sha = re.search(r"head_sha=([0-9a-f]{40})", path)[1]
    rows = [run] if sha == verified else []
    body = dict(total_count=len(rows), workflow_runs=rows)
print("HTTP/2.0 200 OK\n")
print(json.dumps(body))
"""


class LaneExclusionsTest(unittest.TestCase):
    def test_exclusions_are_lane_local_and_order_independent(self):
        for patterns in (("*", "!crates/*", "!Cargo.toml", "!Cargo.lock"),
                         ("!Cargo.lock", "!crates/*", "*", "!Cargo.toml")):
            lanes = {"web": list(patterns), "rust": ["crates/*", "Cargo.toml", "Cargo.lock"]}
            self.assertEqual(ci_range.select(lanes, ["Cargo.lock"]), {"web": False, "rust": True})
            self.assertEqual(ci_range.select(lanes, ["crates/a/src/lib.rs", "src/app.ts"]),
                             {"web": True, "rust": True})
            self.assertEqual(ci_range.select(lanes, ["Cargo.lock"], "web"), {"web": True, "rust": False})
            self.assertTrue(all(ci_range.select(lanes, None).values()))
            self.assertTrue(all(ci_range.select(lanes, [".github/workflows/ci.yml"]).values()))

    def test_exclusions_require_a_remaining_path(self):
        lanes = {"a": ["*", "!docs/*"], "b": ["!docs/*"], "c": ["src/*", "!src/private/*"],
                 "always": ["*"], "empty": []}
        self.assertEqual(ci_range.select(lanes, []),
                         {"a": False, "b": False, "c": False, "always": True, "empty": True})
        self.assertEqual(ci_range.select(lanes, ["docs/a.md"]),
                         {"a": False, "b": False, "c": False, "always": True, "empty": True})
        self.assertEqual(ci_range.select(lanes, ["src/private/key"]),
                         {"a": True, "b": True, "c": False, "always": True, "empty": True})
        self.assertEqual(ci_range.select({"a": ["[!x]literal"]}, ["!literal"]), {"a": True})
        self.assertEqual(ci_range.select({"a": ["*", "!.github/*"]}, [".github/a"],
                                         global_patterns=""), {"a": False})


class MainTest(unittest.TestCase):
    """End to end on a real repository, with a fake forge where a push needs one."""

    def run_in_repo(self, event: str, payload_for, verified=None, lanes="lint:\ntest: src/*\ne2e: web/*",
                    global_patterns=None, changes=("src/lib.rs",)) -> dict[str, str]:
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as tools:
            git = lambda *a: subprocess.run(["git", "-C", tmp, *a], check=True, capture_output=True, text=True).stdout.strip()
            git("init", "-q", "-b", "main")
            git("config", "user.email", "t@example.com")
            git("config", "user.name", "t")
            pathlib.Path(tmp, "README.md").write_text("x")
            git("add", "-A")
            git("commit", "-q", "-m", "base")
            base = git("rev-parse", "HEAD")
            for change in changes:
                path = pathlib.Path(tmp, change)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("y")
            git("add", "-A")
            git("commit", "-q", "-m", "change")
            event_path = pathlib.Path(tmp, "..", f"event-{os.getpid()}.json").resolve()
            event_path.write_text(json.dumps(payload_for(base)))
            out = pathlib.Path(tmp, "..", f"out-{os.getpid()}").resolve()
            env = dict(os.environ, LANES=lanes, GITHUB_EVENT_NAME=event,
                       GITHUB_EVENT_PATH=str(event_path), GITHUB_OUTPUT=str(out), GITHUB_REPOSITORY="o/r",
                       GITHUB_WORKFLOW_REF="o/r/.github/workflows/ci.yml@refs/heads/main", TOKEN="x")
            env.pop("GITHUB_STEP_SUMMARY", None)
            env.pop("GLOBAL_PATTERNS", None)
            if global_patterns is not None:
                env["GLOBAL_PATTERNS"] = global_patterns
            if verified is not None:
                gh = pathlib.Path(tools, "gh")
                gh.write_text(FAKE_GH)
                gh.chmod(0o755)
                env["GH_VERIFIED"] = base if verified == "base" else verified
                env["PATH"] = f"{tools}{os.pathsep}{env['PATH']}"
            try:
                done = subprocess.run(["python3", str(ROOT / ".github/actions/ci-range/ci_range.py")], cwd=tmp, env=env,
                                      check=True, capture_output=True, text=True)
                self.log = done.stdout
                return dict(line.split("=", 1) for line in out.read_text().splitlines()), base
            finally:
                event_path.unlink(missing_ok=True)
                out.unlink(missing_ok=True)

    def test_non_ascii_sql_filename_still_selects_migration_guard(self) -> None:
        out, _ = self.run_in_repo(
            "pull_request", lambda base: {"pull_request": {"base": {"sha": base}}},
            lanes="migration-guard: *.[sS][qQ][lL]", changes=("migrations/0001_商店.sql",),
        )
        self.assertEqual(json.loads(out["run"]), {"migration-guard": True})

    def test_lane_exclusions_through_entrypoint(self) -> None:
        lanes = "web: * !crates/* !Cargo.toml !Cargo.lock\nrust: crates/* Cargo.toml Cargo.lock"
        for changes, expected in (
            (("crates/a/src/lib.rs", "Cargo.toml", "Cargo.lock"), {"web": False, "rust": True}),
            (("crates/a/src/lib.rs", "src/main.ts"), {"web": True, "rust": True}),
            (("src/main.ts",), {"web": True, "rust": False}),
            ((".github/workflows/ci.yml", "Cargo.lock"), {"web": True, "rust": True}),
        ):
            with self.subTest(changes=changes):
                outputs, _ = self.run_in_repo("merge_group", lambda b: {"merge_group": {"base_sha": b}},
                                              lanes=lanes, changes=changes)
                self.assertEqual(json.loads(outputs["run"]), expected)
                self.assertEqual(outputs["execute"], outputs["run"])
        outputs, _ = self.run_in_repo("push", lambda b: {}, verified="unavailable", lanes=lanes,
                                      changes=("Cargo.lock",))
        self.assertTrue(all(json.loads(outputs["run"]).values()))

    def test_base_only_push_preserves_range_outputs(self) -> None:
        outputs, base = self.run_in_repo("push", lambda b: {}, verified="base", lanes="")
        self.assertEqual(outputs, {"base": base, "run": "{}", "changed": "1",
                                   "execute": "{}", "reused": "{}", "reuse-proof": "{}"})

    def test_base_only_without_verified_ancestor_keeps_range_unknown(self) -> None:
        outputs, _ = self.run_in_repo("push", lambda b: {}, verified="0" * 40, lanes="")
        self.assertEqual(outputs, {"base": "", "run": "{}", "changed": "",
                                   "execute": "{}", "reused": "{}", "reuse-proof": "{}"})

    def test_base_only_merge_group_preserves_range_outputs(self) -> None:
        outputs, base = self.run_in_repo("merge_group", lambda b: {"merge_group": {"base_sha": b}}, lanes="")
        self.assertEqual(outputs, {"base": base, "run": "{}", "changed": "1",
                                   "execute": "{}", "reused": "{}", "reuse-proof": "{}"})

    def test_merge_group_selects_by_the_diff(self) -> None:
        outputs, base = self.run_in_repo("merge_group", lambda b: {"merge_group": {"base_sha": b}})
        self.assertEqual(outputs["base"], base)
        self.assertEqual(json.loads(outputs["run"]), {"lint": True, "test": True, "e2e": False})
        self.assertEqual(outputs["changed"], "1")

    def test_composite_global_input_contract(self) -> None:
        import yaml
        action = yaml.safe_load((ROOT / ".github/actions/ci-range/action.yml").read_text())
        self.assertEqual(action["inputs"]["global-patterns"]["default"], ".github/*")
        self.assertEqual(action["runs"]["steps"][0]["env"]["GLOBAL_PATTERNS"], "${{ inputs.global-patterns }}")

    def test_default_global_fanout_in_a_consumer(self) -> None:
        for patterns in (None, ".github/*"):
            outputs, _ = self.run_in_repo("merge_group", lambda b: {"merge_group": {"base_sha": b}},
                                          global_patterns=patterns, changes=(".github/workflows/other.yml",))
            self.assertTrue(all(json.loads(outputs["run"]).values()))

    def test_narrow_global_patterns_in_pr_and_merge_group_consumers(self) -> None:
        for event, payload in (("pull_request", lambda b: {"pull_request": {"base": {"sha": b}}}),
                               ("merge_group", lambda b: {"merge_group": {"base_sha": b}})):
            for path, all_lanes in ((".github/actions/build/deep/run.py", True),
                                    (".github/workflows/other.yml", False)):
                with self.subTest(event=event, path=path):
                    outputs, base = self.run_in_repo(event, payload, global_patterns=".github/actions/build/*",
                                                      changes=(path,))
                    self.assertEqual(outputs["base"], base)
                    self.assertEqual(outputs["changed"], "1")
                    self.assertEqual(json.loads(outputs["run"]),
                                     {"lint": True, "test": all_lanes, "e2e": all_lanes})

    def test_empty_global_patterns_in_a_consumer(self) -> None:
        outputs, _ = self.run_in_repo("merge_group", lambda b: {"merge_group": {"base_sha": b}},
                                      global_patterns="", changes=(".github/workflows/other.yml",))
        self.assertEqual(json.loads(outputs["run"]), {"lint": True, "test": False, "e2e": False})

    def test_excluded_workflows_vs_shared_actions_across_events_in_a_consumer(self) -> None:
        lanes = "workflows: .github/workflows/*\nrust: Cargo.toml rust-toolchain* crates/*\ndb: db/*"
        patterns = ".github/* !.github/workflows/*"
        events = (
            ("pull_request", lambda b: {"pull_request": {"base": {"sha": b}}}, None),
            ("merge_group", lambda b: {"merge_group": {"base_sha": b}}, None),
            ("push", lambda b: {}, "base"),
        )
        cases = (
            ((".github/workflows/ci.yml",), {"workflows": True, "rust": False, "db": False}),
            ((".github/workflows/ci.yml", "rust-toolchain.toml"), {"workflows": True, "rust": True, "db": False}),
            ((".github/workflows/ci.yml", ".github/actions/setup/action.yml"), {"workflows": True, "rust": True, "db": True}),
            ((".github/unknown/config.json",), {"workflows": True, "rust": True, "db": True}),
        )
        for event, payload, verified in events:
            for changes, expected in cases:
                with self.subTest(event=event, changes=changes):
                    outputs, base = self.run_in_repo(event, payload, verified=verified, lanes=lanes,
                                                      global_patterns=patterns, changes=changes)
                    self.assertEqual(outputs["base"], base)
                    self.assertEqual(json.loads(outputs["run"]), expected)

    def test_invalid_global_patterns_fail_before_writing_outputs(self) -> None:
        for bad in ("!", "!.github/workflows/*", ".github/* !"):
            with self.subTest(bad=bad), tempfile.TemporaryDirectory() as tmp:
                output = pathlib.Path(tmp, "output")
                env = dict(LANES="test: src/*", GITHUB_EVENT_NAME="pull_request",
                           GITHUB_REPOSITORY="o/r", GITHUB_OUTPUT=str(output), GLOBAL_PATTERNS=bad)
                with mock.patch.dict(os.environ, env, clear=True):
                    with self.assertRaises(ValueError):
                        ci_range.main()
                self.assertFalse(output.exists())

    def test_global_configuration_keeps_unavailable_base_fail_closed(self) -> None:
        for patterns in ("", ".github/actions/build/*"):
            for verified in ("0" * 40, "unavailable"):
                with self.subTest(patterns=patterns, verified=verified):
                    outputs, _ = self.run_in_repo("push", lambda b: {}, verified=verified,
                                                  global_patterns=patterns)
                    self.assertEqual((outputs["base"], outputs["changed"]), ("", ""))
                    self.assertTrue(all(json.loads(outputs["run"]).values()))

    def test_global_configuration_keeps_unreachable_pr_and_group_base_safe(self) -> None:
        for event, payload in (("pull_request", {"pull_request": {"base": {"sha": "0" * 40}}}),
                               ("merge_group", {"merge_group": {"base_sha": "0" * 40}})):
            for patterns in ("", ".github/actions/build/*"):
                with self.subTest(event=event, patterns=patterns):
                    outputs, _ = self.run_in_repo(event, lambda b: payload, global_patterns=patterns)
                    self.assertEqual((outputs["base"], outputs["changed"]), ("", ""))
                    self.assertTrue(all(json.loads(outputs["run"]).values()))
                    self.assertIn("is not reachable; every lane runs", self.log)

    def test_diff_error_cannot_emit_an_empty_selection(self) -> None:
        def git(command, *args, **kwargs):
            if command == "diff":
                raise RuntimeError("git diff failed")
            return "commit"

        for patterns in ("", ".github/actions/build/*"):
            with self.subTest(patterns=patterns), tempfile.TemporaryDirectory() as tmp:
                output = pathlib.Path(tmp, "output")
                env = dict(LANES="test: src/*", GITHUB_EVENT_NAME="pull_request",
                           GITHUB_REPOSITORY="o/r", GITHUB_OUTPUT=str(output), GLOBAL_PATTERNS=patterns)
                with mock.patch.dict(os.environ, env, clear=True), \
                     mock.patch.object(ci_range, "base_for", return_value="b" * 40), \
                     mock.patch.object(ci_range, "git", side_effect=git):
                    with self.assertRaisesRegex(RuntimeError, "git diff failed"):
                        ci_range.main()
                self.assertFalse(output.exists())

    def test_schedule_runs_everything(self) -> None:
        outputs, _ = self.run_in_repo("schedule", lambda b: {})
        self.assertEqual((outputs["base"], outputs["changed"]), ("", ""))
        self.assertTrue(all(json.loads(outputs["run"]).values()))

    def test_push_selects_from_the_last_verified_commit(self) -> None:
        outputs, base = self.run_in_repo("push", lambda b: {}, verified="base")
        self.assertEqual(outputs["base"], base)
        self.assertEqual(outputs["changed"], "1")
        self.assertEqual(json.loads(outputs["run"]), {"lint": True, "test": True, "e2e": False})

    def test_push_with_no_verified_ancestor_runs_every_lane(self) -> None:
        outputs, _ = self.run_in_repo("push", lambda b: {}, verified="0" * 40)
        self.assertEqual((outputs["base"], outputs["changed"]), ("", ""))
        self.assertTrue(all(json.loads(outputs["run"]).values()))

    def test_push_with_an_unreadable_forge_runs_every_lane(self) -> None:
        outputs, _ = self.run_in_repo("push", lambda b: {}, verified="unavailable")
        self.assertEqual((outputs["base"], outputs["changed"]), ("", ""))
        self.assertTrue(all(json.loads(outputs["run"]).values()))
        self.assertIn("::warning::authenticated post-main base unavailable", self.log)


class NeedsPassTest(unittest.TestCase):
    def test_pr_time_job_skipped_fails_outside_merge_group(self) -> None:
        needs = {"plan": {"result": "success"}, "suite": {"result": "skipped"}}
        for event in ("pull_request", "workflow_dispatch", "push", ""):
            self.assertEqual(needs_pass.verdict(needs, {"plan"}, set(), event, {"suite"}),
                             ["suite: skipped (must succeed)"], event)

    def test_pr_time_job_skipped_passes_in_merge_group(self) -> None:
        needs = {"plan": {"result": "success"}, "suite": {"result": "skipped"}}
        self.assertEqual(needs_pass.verdict(needs, {"plan"}, set(), "merge_group", {"suite"}), [])

    def test_pr_time_job_success_and_failure(self) -> None:
        ok = {"plan": {"result": "success"}, "suite": {"result": "success"}}
        self.assertEqual(needs_pass.verdict(ok, {"plan"}, set(), "workflow_dispatch", {"suite"}), [])
        bad = {"plan": {"result": "success"}, "suite": {"result": "failure"}}
        self.assertTrue(needs_pass.verdict(bad, {"plan"}, set(), "merge_group", {"suite"}))

    def test_success_and_skipped_pass(self) -> None:
        needs = {"plan": {"result": "success"}, "a": {"result": "skipped"}, "b": {"result": "success"}}
        self.assertEqual(needs_pass.verdict(needs, {"plan"}, set()), [])

    def test_failure_and_no_result_fail(self) -> None:
        for bad in ("failure", "timed_out", "action_required", "startup_failure", ""):
            self.assertTrue(needs_pass.verdict({"a": {"result": bad}}, set(), set()), bad)

    def test_cancelled_lane_fails(self) -> None:
        # A cancelled lane never tested the head, so it fails the verdict; the
        # label tells it apart from a real failure.
        needs = {"plan": {"result": "success"}, "work": {"result": "cancelled"},
                 "rest": {"result": "cancelled"}}
        self.assertEqual(needs_pass.verdict(needs, {"plan"}, set(), "pull_request"),
                         ["rest: CANCELLED (superseded push)", "work: CANCELLED (superseded push)"])
        needs["rest"] = {"result": "failure"}
        self.assertEqual(needs_pass.verdict(needs, {"plan"}, set(), "pull_request"),
                         ["rest: failure", "work: CANCELLED (superseded push)"])

    def test_every_lane_cancelled_fails(self) -> None:
        # The false green this closes: a run superseded one second after it
        # started posted ci-ok success for a head it never tested.
        needs = {"plan": {"result": "cancelled"}, "suite": {"result": "cancelled"}}
        self.assertEqual(needs_pass.verdict(needs, set(), set(), "pull_request"),
                         ["plan: CANCELLED (superseded push)", "suite: CANCELLED (superseded push)"])

    def test_cancelled_lane_fails_even_when_advisory(self) -> None:
        self.assertEqual(needs_pass.verdict({"evals": {"result": "cancelled"}}, set(), {"evals"}, "push"),
                         ["evals: CANCELLED (stopped run)"])

    def test_cancelled_required_lane_fails(self) -> None:
        needs = {"plan": {"result": "success"}, "suite": {"result": "cancelled"}}
        self.assertEqual(needs_pass.verdict(needs, {"plan"}, set(), "pull_request", {"suite"}),
                         ["suite: CANCELLED (superseded push)"])
        self.assertEqual(needs_pass.verdict(needs, {"plan", "suite"}, set(), "merge_group"),
                         ["suite: CANCELLED (stopped run)"])

    def test_cancelled_lane_names_its_reason_class(self) -> None:
        # The reason class must be readable without the log: a pull_request run
        # cancelled by concurrency is a superseded push; anywhere else it was stopped.
        self.assertEqual(needs_pass.cancel_class("work", "pull_request"),
                         "work: CANCELLED (superseded push)")
        for event in ("push", "merge_group", "workflow_dispatch", ""):
            self.assertEqual(needs_pass.cancel_class("work", event),
                             "work: CANCELLED (stopped run)", event)

    def test_cancelled_lanes_reported_and_the_run_exits_one(self) -> None:
        env = dict(os.environ, NEEDS=json.dumps(
            {"plan": {"result": "success"}, "work": {"result": "cancelled"},
             "rest": {"result": "cancelled"}}), REQUIRED="plan", EVENT_NAME="pull_request")
        proc = subprocess.run([sys.executable, str(needs_pass.__file__)],
                              env=env, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("::error::rest: CANCELLED (superseded push)", proc.stdout)
        # a genuinely failed lane still exits 1
        env["NEEDS"] = json.dumps({"plan": {"result": "success"}, "work": {"result": "failure"}})
        proc = subprocess.run([sys.executable, str(needs_pass.__file__)],
                              env=env, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("::error::work: failure", proc.stdout)

    def test_required_must_succeed(self) -> None:
        self.assertEqual(needs_pass.verdict({"plan": {"result": "skipped"}}, {"plan"}, set()),
                         ["plan: skipped (must succeed)"])
        self.assertEqual(needs_pass.verdict({}, {"plan"}, set()), ["plan: required but not in needs"])

    def test_advisory_never_fails(self) -> None:
        self.assertEqual(needs_pass.verdict({"quarantine": {"result": "failure"}}, set(), {"quarantine"}), [])

    def test_verdict_templates_skip_cancelled_workflows_not_failed_dependencies(self) -> None:
        import yaml
        for name, job in (("ci-fast-path.yml", "ci-ok"),
                          ("optimistic-gate.yml", "ci-ok"),
                          ("optimistic-verify.yml", "verified"),
                          ("rust-ci.yml", "ci-ok")):
            with self.subTest(template=name):
                workflow = yaml.safe_load((ROOT / "workflow-templates" / name).read_text())
                gate = workflow["jobs"][job]
                self.assertEqual(gate["if"], "always() && !cancelled()")
                self.assertTrue(gate["needs"])
                self.assertIn("needs-pass@", gate["steps"][0]["uses"])
        # The lifecycle guard never weakens the aggregate's failure semantics.
        self.assertTrue(needs_pass.verdict({"test": {"result": "failure"}}, {"test"}, set()))
        # A cancelled dependency fails too: it never tested the head.
        self.assertEqual(needs_pass.verdict({"test": {"result": "cancelled"}}, {"test"}, set()),
                         ["test: CANCELLED (stopped run)"])


class ActionManifestExpressionTest(unittest.TestCase):
    """The runner evaluates `${{ }}` anywhere in a composite action.yml, even in
    an input's description, and a context the action cannot see (needs) fails
    the step before it starts. Expressions belong only in defaults and steps."""

    def test_no_expression_in_any_description(self) -> None:
        import yaml
        for manifest in (ROOT / ".github" / "actions").glob("*/action.yml"):
            data = yaml.safe_load(manifest.read_text())
            texts = [data.get("description", "")]
            for section in ("inputs", "outputs"):
                texts += [(v or {}).get("description", "") for v in (data.get(section) or {}).values()]
            for text in texts:
                self.assertNotIn("${{", text or "", manifest)


class WorkflowLintArgumentsTest(unittest.TestCase):
    """workflow-lint passes each input line as one argument: an -ignore pattern
    with spaces and quotes reaches actionlint intact (cubeage-platform#857)."""

    def test_patterns_and_args_are_never_word_split(self) -> None:
        import yaml
        action = yaml.safe_load((ROOT / ".github" / "actions" / "workflow-lint" / "action.yml").read_text())
        step = next(step for step in action["runs"]["steps"] if "VERSION" in step.get("env", {}))
        with tempfile.TemporaryDirectory() as tmp:
            fake = pathlib.Path(tmp, "actionlint")
            fake.write_text('#!/usr/bin/env bash\n'
                            'if [ "${1:-}" = -version ]; then echo "$VERSION"; exit 0; fi\n'
                            'for a in "$@"; do printf "%s\\n" "$a"; done > "$OUT"\n')
            fake.chmod(0o755)
            # A warm archive must work with the upstream completely unavailable.
            import hashlib
            import tarfile
            archive_dir = pathlib.Path(tmp, "pinned-tools", "actionlint-" + step["env"]["SHA256"])
            archive_dir.mkdir(parents=True)
            archive = archive_dir / "a.tgz"
            with tarfile.open(archive, "w:gz") as tar:
                tar.add(fake, arcname="actionlint")
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            curl = pathlib.Path(tmp, "curl")
            curl.write_text("#!/bin/sh\nexit 99\n")
            curl.chmod(0o755)
            out = pathlib.Path(tmp, "argv")
            env = dict(os.environ, PATH=f"{tmp}:{os.environ['PATH']}", RUNNER_TEMP=tmp, OUT=str(out),
                       VERSION=step["env"]["VERSION"], SHA256=digest,
                       IGNORE='label ".+" is unknown\n\nproperty "x y" is not defined\n',
                       ARGS="-config-file\n.github/actionlint.yaml\n")
            subprocess.run(["bash", "-c", step["run"]], env=env, check=True)
            self.assertEqual(out.read_text().splitlines(), [
                "-shellcheck=", "-pyflakes=",
                "-ignore", 'label ".+" is unknown',
                "-ignore", 'property "x y" is not defined',
                "-config-file", ".github/actionlint.yaml"])
            # A poisoned restore is refused before executing the cached binary.
            archive.write_bytes(b"corrupted archive")
            out.unlink()
            result = subprocess.run(["bash", "-c", step["run"]], env=env, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(out.exists())



class StarterWorkflowTest(unittest.TestCase):
    def test_starters_parse_and_reference_existing_actions(self) -> None:
        import yaml
        for path in (ROOT / "workflow-templates").glob("*.yml"):
            text = path.read_text()
            self.assertIsInstance(yaml.safe_load(text), dict, path)
            self.assertTrue((path.with_suffix(".properties.json")).exists(), path)
            for line in text.splitlines():
                if "uses: SylphxAI/.github/.github/actions/" in line:
                    name = line.split("/actions/", 1)[1].split("@", 1)[0]
                    self.assertTrue((ROOT / ".github" / "actions" / name / "action.yml").exists(), line)

    def test_verify_starter_aggregate_is_named_verified(self) -> None:
        import yaml
        verify = yaml.safe_load((ROOT / "workflow-templates" / "optimistic-verify.yml").read_text())
        self.assertEqual(verify["jobs"]["verified"]["name"], "verified")
        gate = yaml.safe_load((ROOT / "workflow-templates" / "optimistic-gate.yml").read_text())
        self.assertIn("ci-ok", gate["jobs"])
        # A bot-opened pull request gets its ci-ok from a dispatched run.
        self.assertIn("workflow_dispatch", gate[True])
        self.assertEqual(gate["jobs"]["suite"]["if"], "needs.plan.outputs.pr-reused != 'true'")
        verdict = gate["jobs"]["ci-ok"]["steps"][0]["with"]["required"]
        self.assertIn("pr-reused == 'true' && 'plan,stack' || 'plan,stack,suite'", verdict)

    def test_verify_starter_has_no_automatic_trunk_run_and_never_cancels(self) -> None:
        import yaml
        for name in ("optimistic-verify.yml", "optimistic-gate.yml", "ci-fast-path.yml"):
            with self.subTest(name=name):
                workflow = yaml.safe_load((ROOT / "workflow-templates" / name).read_text())
                self.assertNotIn("push", workflow[True])
        verify = yaml.safe_load((ROOT / "workflow-templates" / "optimistic-verify.yml").read_text())
        self.assertFalse(verify["concurrency"]["cancel-in-progress"])
        self.assertEqual(set(verify[True]), {"workflow_call", "workflow_dispatch"})

    def test_starter_lanes_follow_sql_and_console_diffs(self) -> None:
        import yaml
        for name in ("optimistic-verify.yml", "optimistic-gate.yml", "ci-fast-path.yml"):
            with self.subTest(name=name):
                workflow = yaml.safe_load((ROOT / "workflow-templates" / name).read_text())
                step = next(step for step in workflow["jobs"]["plan"]["steps"] if step.get("id") == "range")
                lanes = ci_range.parse_lanes(step["with"]["lanes"])
                def selected(paths):
                    return ci_range.select(lanes, paths, global_patterns=step["with"]["global-patterns"])
                lane = "migration-guard" if "migration-guard" in lanes else "e2e"
                self.assertFalse(selected(["src/backend.rs"])[lane])
                self.assertFalse(selected([".github/actions/something/action.yml"])[lane])
                self.assertTrue(selected(None)[lane])
                if lane == "migration-guard":
                    self.assertTrue(selected(["atlas/migrations/0001.SQL"])[lane])
                    self.assertTrue(selected(["atlas/migrations/atlas.sum"])[lane])
                    self.assertIn(lane, workflow["jobs"]["ci-ok"]["needs"])
                browser = next((lane for lane in ("console", "e2e") if lane in lanes), None)
                if browser:
                    self.assertFalse(selected(["src/backend.rs"])[browser])
                    self.assertTrue(selected(["apps/console/src/page.tsx"])[browser])
                    self.assertTrue(selected(["playwright.config.ts"])[browser])

    def test_verify_starter_hand_over_keeps_a_bounded_size(self) -> None:
        # docs/optimistic-merge.md: a heavy hand-over between jobs of a run
        # uses `run-store` (the org's BuildCache), never GitHub artifact
        # storage, which is a metered organization quota ("Artifact storage
        # quota has been hit", fb#4348). A raw platform bundle left in the
        # starter is copied into a caller and uploaded there.
        import yaml
        text = (ROOT / "workflow-templates" / "optimistic-verify.yml").read_text()
        raw = sum(path.stat().st_size for path in (ROOT / "workflow-templates").glob("*.bundle"))
        self.assertLess(raw, 4 * 1024, "a raw bundle in workflow-templates")
        verify = yaml.safe_load(text)
        for job_name, job in (verify.get("jobs") or {}).items():
            for step in job.get("steps") or []:
                if "path" in (step.get("with") or {}):
                    self.assertNotIn("*", str(step["with"]["path"]), f"{job_name} {step.get('name')}")
        guide = (ROOT / "docs" / "optimistic-merge.md").read_text()
        self.assertIn("never `upload-artifact`", guide)
        self.assertIn("complete set of steps", " ".join(guide.split()))

    def test_starter_diagnostics_use_optional_run_store_not_github_artifacts(self) -> None:
        # Starters must not copy GitHub's metered artifact dependency into a
        # caller. Optional JUnit diagnostics use the run-store discovery
        # contract and must never turn a passing test job red.
        import yaml
        seen = 0
        for path in (ROOT / "workflow-templates").glob("*.yml"):
            workflow = yaml.safe_load(path.read_text())
            for job_name, job in (workflow.get("jobs") or {}).items():
                for step in job.get("steps") or []:
                    uses = str(step.get("uses", ""))
                    where = f"{path.name} {job_name} {step.get('with', {}).get('name')}"
                    self.assertFalse(uses.startswith(("actions/upload-artifact@", "actions/download-artifact@")), where)
                    inputs = step.get("with") or {}
                    if "/actions/run-store@" not in uses or not str(inputs.get("name", "")).startswith("junit-"):
                        continue
                    seen += 1
                    self.assertEqual(inputs.get("mode"), "put", where)
                    self.assertEqual(step.get("name"), f"run-store put {inputs['name']}", where)
                    self.assertEqual(step.get("if"), "always()", where)
                    self.assertIs(step.get("continue-on-error"), True, where)
                    self.assertEqual(inputs.get("required"), "false", where)
                    permissions = job.get("permissions", workflow.get("permissions", {}))
                    self.assertEqual(permissions.get("id-token"), "write", where)
        self.assertGreater(seen, 0)


class RedMainOnlyOnFailureTest(unittest.TestCase):
    """A cancelled, superseded or timed-out run is never a red trunk: only a
    completed `failure` of the verify workflow on the trunk wakes the handler."""

    def test_caller_fires_only_on_a_failed_trunk_run(self) -> None:
        import yaml
        caller = yaml.safe_load((ROOT / "workflow-templates" / "red-main.yml").read_text())
        self.assertEqual(set(caller[True]), {"workflow_run", "workflow_dispatch"})
        self.assertEqual(set(caller["jobs"]), {"red-main"})
        self.assertNotIn("runs-on", caller["jobs"]["red-main"])
        condition = " ".join(caller["jobs"]["red-main"]["if"].split())
        self.assertIn("github.event.workflow_run.event == 'push'", condition)
        self.assertIn("github.event.workflow_run.conclusion == 'failure'", condition)
        self.assertIn("github.event.workflow_run.head_branch == github.event.repository.default_branch", condition)
        self.assertEqual(caller[True]["workflow_run"]["workflows"], ["Verify"])  # yaml reads `on` as True

    def test_handler_quiets_only_authenticated_success_or_ineligible_producer(self) -> None:
        handler = (ROOT / ".github" / "workflows" / "red-main.yml").read_text()
        self.assertIn('case "$proof" in', handler)
        self.assertIn('failure|timed_out|action_required|startup_failure)', handler)
        self.assertIn('success|ineligible) quiet "the authenticated post-main proof', handler)
        self.assertIn('proof=$(read_proof run', handler)
        # Manual event selection cannot take a diagnostic or merge-group run;
        # whole-workflow failure is not proof (optional publishing may fail).
        self.assertIn("runs?event=push&branch=$TRUNK", handler)
        self.assertNotIn("runs?branch=main&status=failure", handler)


if __name__ == "__main__":
    unittest.main()
