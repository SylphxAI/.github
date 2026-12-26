#!/usr/bin/env python3
"""Tests for Direct-Trunk fast auto-revert (.github/red_main/direct_revert.py & gate.py)."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

from tests.red_main_programs import PROGRAMS, ROOT

GATE_PATH = PROGRAMS / "gate.py"
DIRECT_REVERT_PATH = PROGRAMS / "direct_revert.py"
CONFIRM_PATH = PROGRAMS / "confirm.py"
AUTO_REVERT_PATH = PROGRAMS / "auto_revert.py"
WORKFLOW_PATH = ROOT / ".github/actions/red-main/action.yml"

SPEC = importlib.util.spec_from_file_location("direct_revert", DIRECT_REVERT_PATH)
DR = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(DR)


def run_gate(content: str, has_file: str = "yes") -> list[str]:
    with tempfile.TemporaryDirectory() as d:
        path = Path(d, "sylphx.toml")
        path.write_text(content, encoding="utf-8")
        out = subprocess.run(
            [sys.executable, str(GATE_PATH), str(path), has_file],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        return out.split("\t")


def git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    run_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Kyle Tse",
        "GIT_AUTHOR_EMAIL": "hi@kylet.se",
        "GIT_COMMITTER_NAME": "Kyle Tse",
        "GIT_COMMITTER_EMAIL": "hi@kylet.se",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
    }
    if env:
        run_env.update(env)
    return subprocess.check_output(["git", "-C", str(cwd), *args], env=run_env, text=True).strip()


def make_git_pair(root: Path, trunk: str = "main") -> tuple[Path, Path, dict[str, str]]:
    """Create a bare origin remote and working clone with a base + culprit commit."""
    remote = root / "origin.git"
    work = root / "work"
    remote.mkdir()
    work.mkdir()
    git(remote, "init", "--bare", "-qb", trunk)
    git(work, "init", "-qb", trunk)
    git(work, "remote", "add", "origin", str(remote))

    (work / "app.txt").write_text("v1\n", encoding="utf-8")
    git(work, "add", "app.txt")
    git(work, "commit", "-qm", "feat: initial baseline")
    base = git(work, "rev-parse", "HEAD")

    (work / "app.txt").write_text("v2-broken\n", encoding="utf-8")
    git(work, "add", "app.txt")
    git(
        work,
        "commit",
        "-qm",
        "feat: introduce deterministic bug\n\nSpiron-Agent: test-agent\nSpiron-Task: tsk_01test",
    )
    culprit = git(work, "rev-parse", "HEAD")
    git(work, "push", "-q", "origin", f"HEAD:refs/heads/{trunk}")

    # Clone a fresh working checkout like the red-main workflow does.
    checkout = root / "checkout"
    checkout.mkdir()
    git(checkout, "init", "-q")
    git(checkout, "remote", "add", "origin", str(remote))
    git(checkout, "fetch", "--quiet", "--depth=25", "origin", trunk)
    git(checkout, "checkout", "--quiet", "-B", trunk, "FETCH_HEAD")
    return remote, checkout, {"base": base, "culprit": culprit, "work": str(work)}


class DirectTrunkGateTest(unittest.TestCase):
    def test_direct_merge_defaults_to_direct_revert(self):
        row = run_gate('version = "1"\n[ci]\nmerge = "direct"\n')
        self.assertEqual(row[0], "act")
        self.assertEqual(row[1], "direct_revert")
        self.assertIn("merge=direct", row[5])

    def test_direct_merge_with_revert_resolves_to_direct_revert(self):
        row = run_gate('version = "1"\n[ci]\nmerge = "direct"\non_red = "revert"\n')
        self.assertEqual(row[0], "act")
        self.assertEqual(row[1], "direct_revert")

    def test_direct_merge_respects_notify_and_unarmed(self):
        self.assertEqual(
            run_gate('version = "1"\n[ci]\nmerge = "direct"\non_red = "notify"\n')[:2],
            ["act", "notify"],
        )
        self.assertEqual(
            run_gate('version = "1"\n[ci]\nmerge = "direct"\non_red = "revert_pr_unarmed"\n')[:2],
            ["act", "revert_pr_unarmed"],
        )

    def test_optimistic_merge_retains_pr_revert_and_allows_explicit_direct_revert(self):
        self.assertEqual(
            run_gate('version = "1"\n[ci]\nmerge = "optimistic"\non_red = "revert"\n')[:2],
            ["act", "revert"],
        )
        self.assertEqual(
            run_gate('version = "1"\n[ci]\nmerge = "optimistic"\non_red = "direct_revert"\n')[:2],
            ["act", "direct_revert"],
        )

    def test_enterprise_default_direct_trunk_without_manifest_or_ci_override(self):
        no_file = run_gate("", has_file="no")
        self.assertEqual(no_file[:2], ["act", "direct_revert"])
        self.assertIn("enterprise Direct-Trunk default", no_file[5])

        no_ci = run_gate('version = "1"\nname = "demo"\n')
        self.assertEqual(no_ci[:2], ["act", "direct_revert"])
        self.assertIn("enterprise Direct-Trunk default", no_ci[5])

        owner_only = run_gate('version = "1"\n[ci]\nred_main_owner = "owner:cubeage-live"\n')
        self.assertEqual(owner_only[:3], ["act", "direct_revert", "owner:cubeage-live"])

    def test_explicit_opt_out_and_corrupt_toml_fail_closed(self):
        for mode in ("off", "disabled", "manual"):
            with self.subTest(mode=mode):
                self.assertEqual(run_gate(f'version = "1"\n[ci]\nmerge = "{mode}"\n')[0], "off")
        self.assertEqual(run_gate('not = [valid toml\n')[0], "off")
        self.assertEqual(
            run_gate('version = "1"\n[ci]\nmerge = "direct"\non_red = "yolo"\n')[0], "error"
        )


class DirectRevertEngineTest(unittest.TestCase):
    def test_direct_auto_revert_lands_on_trunk_preserving_attribution_and_non_main_trunk(self):
        for trunk in ("main", "master"):
            with self.subTest(trunk=trunk), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                remote, checkout, info = make_git_pair(root, trunk=trunk)
                culprit = info["culprit"]
                attr_dir = root / "attr"
                attr_dir.mkdir()
                msg = git(checkout, "show", "-s", "--format=%B", culprit)
                parsed = subprocess.check_output(
                    [sys.executable, str(AUTO_REVERT_PATH)], input=msg, text=True
                )
                (attr_dir / f"attribution-{culprit}").write_text(parsed, encoding="utf-8")

                fresh_script = root / "fresh.py"
                fresh_script.write_text('print("current ok")\n', encoding="utf-8")

                old_env = os.environ.copy()
                try:
                    os.environ.update(
                        GIT_AUTHOR_NAME="sylphx-builder[bot]",
                        GIT_AUTHOR_EMAIL="123+sylphx-builder[bot]@users.noreply.github.com",
                        GIT_COMMITTER_NAME="sylphx-builder[bot]",
                        GIT_COMMITTER_EMAIL="123+sylphx-builder[bot]@users.noreply.github.com",
                        GIT_CONFIG_NOSYSTEM="1",
                        GIT_CONFIG_GLOBAL=os.devnull,
                    )
                    res = DR.direct_revert(
                        repo_dir=checkout,
                        trunk=trunk,
                        culprits=[culprit],
                        attribution_dir=attr_dir,
                        run_url="https://github.com/SylphxAI/sylphx/actions/runs/999",
                        deadline_seconds=120,
                        freshness_cmd=[sys.executable, str(fresh_script)],
                    )
                finally:
                    os.environ.clear()
                    os.environ.update(old_env)

                self.assertEqual(res["status"], "pushed", res)
                self.assertLess(res["elapsed_seconds"], 120.0)
                remote_head = git(remote, "rev-parse", f"refs/heads/{trunk}")
                self.assertEqual(res["revert_sha"], remote_head)
                self.assertEqual(git(remote, "show", f"{remote_head}:app.txt"), "v1")
                commit_msg = git(remote, "show", "-s", "--format=%B", remote_head)
                self.assertIn(f"This reverts commit {culprit}.", commit_msg)
                self.assertIn("Spiron-Agent: test-agent", commit_msg)
                self.assertIn("Spiron-Task: tsk_01test", commit_msg)
                self.assertIn(
                    "Auto-Revert-Run: https://github.com/SylphxAI/sylphx/actions/runs/999",
                    commit_msg,
                )

    def test_concurrent_trunk_advance_retries_and_fast_forwards_cleanly(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            remote, checkout, info = make_git_pair(root, trunk="main")
            work = Path(info["work"])
            culprit = info["culprit"]

            # Advance remote trunk with an unrelated commit AFTER checkout fetched,
            # forcing attempt 1's non-force push to hit non-fast-forward and retry.
            (work / "unrelated.txt").write_text("concurrent-advance\n", encoding="utf-8")
            git(work, "add", "unrelated.txt")
            git(work, "commit", "-qm", "chore: unrelated concurrent trunk commit")
            concurrent_sha = git(work, "rev-parse", "HEAD")

            # Land the unrelated commit onto remote first, then arm the pre-receive hook
            # so attempt 1 hits a simulated non-fast-forward race and attempt 2 succeeds.
            git(work, "push", "-q", "origin", "HEAD:refs/heads/tmp-race")
            git(remote, "update-ref", "refs/heads/main", concurrent_sha)

            marker = root / "raced"
            hook = remote / "hooks" / "pre-receive"
            hook.write_text(
                f"#!/bin/sh\n"
                f"if [ ! -f '{marker}' ]; then\n"
                f"  touch '{marker}'\n"
                f"  echo 'non-fast-forward simulated race' >&2\n"
                f"  exit 1\n"
                f"fi\n"
                f"exit 0\n",
                encoding="utf-8",
            )
            hook.chmod(hook.stat().st_mode | stat.S_IXUSR)

            old_env = os.environ.copy()
            try:
                os.environ.update(
                    GIT_AUTHOR_NAME="sylphx-builder[bot]",
                    GIT_AUTHOR_EMAIL="123+sylphx-builder[bot]@users.noreply.github.com",
                    GIT_COMMITTER_NAME="sylphx-builder[bot]",
                    GIT_COMMITTER_EMAIL="123+sylphx-builder[bot]@users.noreply.github.com",
                    GIT_CONFIG_NOSYSTEM="1",
                    GIT_CONFIG_GLOBAL=os.devnull,
                )
                res = DR.direct_revert(
                    repo_dir=checkout,
                    trunk="main",
                    culprits=[culprit],
                    deadline_seconds=120,
                    max_attempts=3,
                )
            finally:
                os.environ.clear()
                os.environ.update(old_env)

            self.assertEqual(res["status"], "pushed", res)
            self.assertEqual(res["attempts"], 2)
            remote_head = git(remote, "rev-parse", "refs/heads/main")
            self.assertEqual(git(remote, "rev-parse", f"{remote_head}^"), concurrent_sha)
            self.assertEqual(git(remote, "show", f"{remote_head}:app.txt"), "v1")
            self.assertEqual(git(remote, "show", f"{remote_head}:unrelated.txt"), "concurrent-advance")

    def test_already_reverted_culprit_is_idempotent_noop(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            remote, checkout, info = make_git_pair(root, trunk="main")
            work = Path(info["work"])
            culprit = info["culprit"]

            git(work, "revert", "--no-edit", culprit)
            git(work, "push", "-q", "origin", "HEAD:refs/heads/main")
            before = git(remote, "rev-parse", "refs/heads/main")

            res = DR.direct_revert(repo_dir=checkout, trunk="main", culprits=[culprit])
            self.assertEqual(res["status"], "already_reverted", res)
            self.assertEqual(git(remote, "rev-parse", "refs/heads/main"), before)

    def test_conflict_aborts_cleanly_without_pushing(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            remote, checkout, info = make_git_pair(root, trunk="main")
            work = Path(info["work"])
            culprit = info["culprit"]

            (work / "app.txt").write_text("v3-conflicting-edit\n", encoding="utf-8")
            git(work, "add", "app.txt")
            git(work, "commit", "-qm", "feat: edit same line after culprit")
            git(work, "push", "-q", "origin", "HEAD:refs/heads/main")
            before = git(remote, "rev-parse", "refs/heads/main")

            res = DR.direct_revert(repo_dir=checkout, trunk="main", culprits=[culprit])
            self.assertEqual(res["status"], "conflict", res)
            self.assertEqual(git(remote, "rev-parse", "refs/heads/main"), before)
            self.assertEqual(git(checkout, "status", "--porcelain"), "")

    def test_stale_or_unverified_freshness_aborts_before_push(self):
        for stdout, rc, expected in [
            ("stale bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\n", 0, "stale"),
            ("", 1, "unverified"),
        ]:
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                remote, checkout, info = make_git_pair(root, trunk="main")
                before = git(remote, "rev-parse", "refs/heads/main")
                probe = root / "probe.py"
                probe.write_text(f"import sys; sys.stdout.write({stdout!r}); sys.exit({rc})\n")
                old_env = os.environ.copy()
                try:
                    os.environ.update(
                        GIT_AUTHOR_NAME="sylphx-builder[bot]",
                        GIT_AUTHOR_EMAIL="123+sylphx-builder[bot]@users.noreply.github.com",
                        GIT_COMMITTER_NAME="sylphx-builder[bot]",
                        GIT_COMMITTER_EMAIL="123+sylphx-builder[bot]@users.noreply.github.com",
                        GIT_CONFIG_NOSYSTEM="1",
                        GIT_CONFIG_GLOBAL=os.devnull,
                    )
                    res = DR.direct_revert(
                        repo_dir=checkout,
                        trunk="main",
                        culprits=[info["culprit"]],
                        freshness_cmd=[sys.executable, str(probe)],
                    )
                finally:
                    os.environ.clear()
                    os.environ.update(old_env)
                self.assertEqual(res["status"], expected, res)
                self.assertEqual(git(remote, "rev-parse", "refs/heads/main"), before)

    def test_protected_branch_refusal_reports_push_refused_for_pr_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            remote, checkout, info = make_git_pair(root, trunk="main")
            before = git(remote, "rev-parse", "refs/heads/main")
            hook = remote / "hooks" / "pre-receive"
            hook.write_text(
                "#!/bin/sh\necho 'remote: error: GH006: Protected branch update failed' >&2\nexit 1\n",
                encoding="utf-8",
            )
            hook.chmod(hook.stat().st_mode | stat.S_IXUSR)

            old_env = os.environ.copy()
            try:
                os.environ.update(
                    GIT_AUTHOR_NAME="sylphx-builder[bot]",
                    GIT_AUTHOR_EMAIL="123+sylphx-builder[bot]@users.noreply.github.com",
                    GIT_COMMITTER_NAME="sylphx-builder[bot]",
                    GIT_COMMITTER_EMAIL="123+sylphx-builder[bot]@users.noreply.github.com",
                    GIT_CONFIG_NOSYSTEM="1",
                    GIT_CONFIG_GLOBAL=os.devnull,
                )
                res = DR.direct_revert(repo_dir=checkout, trunk="main", culprits=[info["culprit"]])
            finally:
                os.environ.clear()
                os.environ.update(old_env)

            self.assertEqual(res["status"], "push_refused", res)
            self.assertEqual(git(remote, "rev-parse", "refs/heads/main"), before)

    def test_flake_never_confirms_or_triggers_direct_revert(self):
        with tempfile.TemporaryDirectory() as d:
            prev = Path(d, "prev.tsv")
            cur = Path(d, "cur.tsv")
            confirmed = Path(d, "confirmed.tsv")
            # Flake 1: first failure after green run
            prev.write_text("", encoding="utf-8")
            cur.write_text("test\tpkg::flaky_a\trust\n", encoding="utf-8")
            confirmed.write_text("", encoding="utf-8")
            ans1 = subprocess.check_output(
                [sys.executable, str(CONFIRM_PATH), "success", str(prev), str(cur), str(confirmed)],
                text=True,
            ).strip()
            self.assertTrue(ans1.startswith("no "), ans1)
            self.assertEqual(confirmed.read_text(encoding="utf-8").strip(), "")

            # Flake 2: different failing test on consecutive run
            prev.write_text("test\tpkg::flaky_a\trust\n", encoding="utf-8")
            cur.write_text("test\tpkg::flaky_b\trust\n", encoding="utf-8")
            confirmed.write_text("", encoding="utf-8")
            ans2 = subprocess.check_output(
                [sys.executable, str(CONFIRM_PATH), "failure", str(prev), str(cur), str(confirmed)],
                text=True,
            ).strip()
            self.assertTrue(ans2.startswith("no "), ans2)
            self.assertEqual(confirmed.read_text(encoding="utf-8").strip(), "")

            # Confirmed deterministic regression: same unit fails twice -> confirms
            prev.write_text("test\tpkg::deterministic_bug\trust\n", encoding="utf-8")
            cur.write_text("test\tpkg::deterministic_bug\trust\n", encoding="utf-8")
            ans3 = subprocess.check_output(
                [sys.executable, str(CONFIRM_PATH), "failure", str(prev), str(cur), str(confirmed)],
                text=True,
            ).strip()
            self.assertTrue(ans3.startswith("yes "), ans3)
            self.assertIn("pkg::deterministic_bug", confirmed.read_text(encoding="utf-8"))

    def test_workflow_wires_direct_revert_behind_all_safety_gates(self):
        text = WORKFLOW_PATH.read_text(encoding="utf-8")
        self.assertIn("direct-revert-timeout-seconds:", text)
        self.assertIn("candidate-poll-seconds:", text)
        self.assertIn("direct_revert.py", text)
        self.assertNotIn("--force", DIRECT_REVERT_PATH.read_text(encoding="utf-8"))
        # Safety gate ordering inside Revert step: migration.py -> auto_revert.py -> direct_revert.py -> push_branch
        revert_start = text.index("      - name: Revert the culprit or report it\n")
        revert_end = text.index("      - name: Record what the handler did\n", revert_start)
        body = text[revert_start:revert_end]
        self.assertLess(body.index("migration.py"), body.index("auto_revert.py"))
        self.assertLess(body.index("auto_revert.py"), body.index("direct_revert.py"))
        self.assertLess(body.index("direct_revert.py"), body.index('push_branch "$branch"'))


if __name__ == "__main__":
    unittest.main()
