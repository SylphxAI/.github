"""Tests for unchanged-guard-job workflow edits when base migration-guard uses `if:`."""
from __future__ import annotations

import pathlib
import subprocess
import sys
import tempfile
import unittest

MG_DIR = pathlib.Path(__file__).resolve().parents[1] / ".github" / "actions" / "migration-guard"
sys.path.insert(0, str(MG_DIR))
import workflow_scope_guard as WSG  # noqa: E402
import yaml  # noqa: E402

BASE_WF = """name: CI
on:
  pull_request:
    types: [opened, synchronize]
permissions: {}
jobs:
  static-and-policy:
    runs-on: sylphx-linux-control
    steps:
      - uses: actions/checkout@abc
      - if: github.event_name == 'pull_request'
        uses: SylphxAI/.github/.github/actions/migration-guard@main
        with:
          dialect: postgres
          migration-directories: migrations
  formal-proofs:
    runs-on: sylphx-linux-standard
    steps:
      - run: echo old
"""


class WorkflowScopeGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.old_doc = yaml.load(BASE_WF, Loader=yaml.BaseLoader)

    def test_allows_unrelated_sibling_job_edit(self) -> None:
        new_wf = BASE_WF.replace("echo old", "echo new")
        self.assertTrue(WSG.guard_job_unchanged(self.old_doc, new_wf, "static-and-policy"))

    def test_rejects_guard_job_if_removal_or_dir_change(self) -> None:
        no_if = BASE_WF.replace("      - if: github.event_name == 'pull_request'\n        uses:", "      - uses:")
        self.assertFalse(WSG.guard_job_unchanged(self.old_doc, no_if, "static-and-policy"))
        diff_dir = BASE_WF.replace("migration-directories: migrations", "migration-directories: other")
        self.assertFalse(WSG.guard_job_unchanged(self.old_doc, diff_dir, "static-and-policy"))
        diff_job_if = BASE_WF.replace("runs-on: sylphx-linux-control", "if: false\n    runs-on: sylphx-linux-control")
        self.assertFalse(WSG.guard_job_unchanged(self.old_doc, diff_job_if, "static-and-policy"))

    def test_rejects_top_level_trigger_env_permissions_and_yaml_smuggling(self) -> None:
        self.assertFalse(WSG.guard_job_unchanged(self.old_doc, BASE_WF.replace("[opened, synchronize]", "[opened]"), "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(self.old_doc, BASE_WF.replace("permissions: {}", "permissions:\n  contents: read"), "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(self.old_doc, BASE_WF + "\nenv:\n  X: 1\n", "static-and-policy"))
        dup = BASE_WF + "\n  static-and-policy:\n    runs-on: x\n"
        self.assertFalse(WSG.guard_job_unchanged(self.old_doc, dup, "static-and-policy"))
        alias = BASE_WF.replace("echo old", "&a echo old")
        self.assertFalse(WSG.guard_job_unchanged(self.old_doc, alias, "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(self.old_doc, None, "static-and-policy"))

    def test_end_to_end_migration_guard_allows_sibling_job_edit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            def git(*args: str) -> str:
                return subprocess.run(["git", "-C", td, *args], check=True, capture_output=True, text=True).stdout.strip()
            git("init", "-b", "main")
            git("config", "user.name", "t")
            git("config", "user.email", "t@t")
            wf = root / ".github/workflows/ci.yml"
            wf.parent.mkdir(parents=True)
            (root / "migrations").mkdir()
            (root / "migrations/0001_init.sql").write_text("CREATE TABLE t (id int PRIMARY KEY);\n")
            wf.write_text(BASE_WF)
            git("add", ".")
            git("commit", "-m", "base")
            base = git("rev-parse", "HEAD")
            wf.write_text(BASE_WF.replace("echo old", "echo new"))
            git("add", ".")
            git("commit", "-m", "head")
            head = git("rev-parse", "HEAD")
            env = {
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "GITHUB_WORKSPACE": td,
                "GITHUB_WORKFLOW_REF": "SylphxAI/kalkas/.github/workflows/ci.yml@refs/pull/1/merge",
                "GITHUB_JOB": "static-and-policy",
                "MIGRATION_DIALECT": "postgres",
                "MIGRATION_DIRECTORIES": "migrations",
                "MIGRATION_BASE": base,
                "MIGRATION_HEAD": head,
            }
            r = subprocess.run([sys.executable, str(MG_DIR / "migration_guard.py")], env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            # Editing the guard step itself must still fail closed.
            wf.write_text(BASE_WF.replace("      - if: github.event_name == 'pull_request'\n        uses:", "      - uses:"))
            git("add", ".")
            git("commit", "-m", "bad")
            env["MIGRATION_HEAD"] = git("rev-parse", "HEAD")
            r2 = subprocess.run([sys.executable, str(MG_DIR / "migration_guard.py")], env=env, capture_output=True, text=True)
            self.assertEqual(r2.returncode, 1, r2.stdout + r2.stderr)
            self.assertIn("literal base migration-directories", r2.stdout + r2.stderr)
