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

BASE_WF = """name: CI
on:
  pull_request:
    types: [opened, synchronize]
permissions: {}
jobs:
  plan:
    runs-on: sylphx-linux-control
    steps:
      - run: echo plan
  prep:
    needs: plan
    runs-on: sylphx-linux-control
    steps:
      - run: echo prep
  static-and-policy:
    needs: [prep]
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
    def test_allows_unrelated_sibling_job_edit(self) -> None:
        new_wf = BASE_WF.replace("echo old", "echo new")
        self.assertTrue(WSG.guard_job_unchanged(BASE_WF, new_wf, "static-and-policy"))
        # Case-insensitive job lookup matches GitHub Actions OrdinalIgnoreCase.
        self.assertTrue(WSG.guard_job_unchanged(BASE_WF, new_wf, "Static-And-Policy"))

    def test_rejects_guard_job_and_needs_closure_edits(self) -> None:
        no_if = BASE_WF.replace("      - if: github.event_name == 'pull_request'\n        uses:", "      - uses:")
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, no_if, "static-and-policy"))
        diff_dir = BASE_WF.replace("migration-directories: migrations", "migration-directories: other")
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, diff_dir, "static-and-policy"))
        diff_dialect = BASE_WF.replace("dialect: postgres", "dialect: mysql")
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, diff_dialect, "static-and-policy"))
        diff_job_if = BASE_WF.replace("    needs: [prep]\n", "    needs: [prep]\n    if: false\n")
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, diff_job_if, "static-and-policy"))
        # Direct `needs:` sibling edit fails closed.
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, BASE_WF.replace("echo prep", "echo tampered"), "static-and-policy"))
        # Transitive `needs:` sibling edit fails closed.
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, BASE_WF.replace("echo plan", "echo tampered"), "static-and-policy"))
        # Missing target in `needs:` or cycle fails closed.
        missing_need = BASE_WF.replace("needs: [prep]", "needs: [missing]")
        self.assertFalse(WSG.guard_job_unchanged(missing_need, missing_need.replace("echo old", "echo new"), "static-and-policy"))
        cycle = BASE_WF.replace("echo plan", "echo plan").replace("  plan:\n", "  plan:\n    needs: prep\n")
        self.assertFalse(WSG.guard_job_unchanged(cycle, cycle.replace("echo old", "echo new"), "static-and-policy"))

    def test_rejects_all_top_level_and_case_variant_edits(self) -> None:
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, BASE_WF.replace("[opened, synchronize]", "[opened]"), "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, BASE_WF.replace("permissions: {}", "permissions:\n  contents: read"), "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, BASE_WF + "\nenv:\n  X: 1\n", "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, BASE_WF + "\nconcurrency: grp\n", "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, BASE_WF + "\ndefaults:\n  run:\n    shell: sh\n", "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, BASE_WF.replace("name: CI", "name: Other"), "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, BASE_WF + "\nDefaults:\n  run:\n    shell: sh\n", "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, BASE_WF + "\nEnv:\n  X: 1\n", "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, BASE_WF + "\nConcurrency: grp\n", "static-and-policy"))
        # Case-collision duplicate keys fail closed.
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, BASE_WF + "\n  Static-And-Policy:\n    runs-on: x\n", "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, BASE_WF.replace("permissions: {}", "permissions: {}\nPermissions: {}"), "static-and-policy"))

    def test_rejects_yaml_smuggling_scalar_style_flips_and_bad_blobs(self) -> None:
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, BASE_WF.replace("echo old", "&a echo old"), "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, BASE_WF.replace("echo old", "&a echo old").replace("echo prep", "*a"), "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, BASE_WF + "\n  extra:\n    <<: {a: b}\n", "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, BASE_WF + "\n  123:\n    runs-on: x\n", "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, BASE_WF + "\n---\nother: 1\n", "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, None, "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(None, BASE_WF, "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(b"bytes", BASE_WF, "static-and-policy"))
        # Plain vs quoted scalar flips fail closed.
        wf_null = BASE_WF.replace("permissions: {}", "permissions: null")
        self.assertFalse(WSG.guard_job_unchanged(wf_null, BASE_WF.replace("permissions: {}", 'permissions: "null"'), "static-and-policy"))
        wf_false = BASE_WF.replace("echo prep", "false")
        self.assertFalse(WSG.guard_job_unchanged(wf_false, BASE_WF.replace("echo prep", '"false"'), "static-and-policy"))
        wf_empty = BASE_WF.replace("permissions: {}", "permissions:")
        self.assertFalse(WSG.guard_job_unchanged(wf_empty, BASE_WF.replace("permissions: {}", 'permissions: ""'), "static-and-policy"))
        # Non-regular or deleted entries fail closed in allow_unchanged_guard_edit.
        fake_git = lambda _r, *_a: BASE_WF
        self.assertFalse(WSG.allow_unchanged_guard_edit(".", fake_git, ("100644", "a"), ("120000", "b"), "static-and-policy", {"100644", "100755"}))
        self.assertFalse(WSG.allow_unchanged_guard_edit(".", fake_git, ("100644", "a"), None, "static-and-policy", {"100644", "100755"}))
        self.assertFalse(WSG.allow_unchanged_guard_edit(".", fake_git, ("120000", "a"), ("100644", "b"), "static-and-policy", {"100644", "100755"}))

    def test_rejects_explicit_tags_jobs_case_name_spoof_and_sibling_perms(self) -> None:
        # 1. Explicit YAML tags rejected (scalar, mapping, sequence).
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, BASE_WF.replace("echo old", "!!str echo old"), "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, BASE_WF.replace("permissions: {}", "permissions: !!map {}"), "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, BASE_WF.replace("needs: [prep]", "needs: !!seq [prep]"), "static-and-policy"))
        # 2. jobs: -> Jobs: key casing change fails closed.
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, BASE_WF.replace("\njobs:\n", "\nJobs:\n", 1), "static-and-policy"))
        # 3. Sibling display name spoofing & dynamic ${{}} name rejected.
        spoof_id = BASE_WF.replace("    runs-on: sylphx-linux-standard\n", "    name: static-and-policy\n    runs-on: sylphx-linux-standard\n")
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, spoof_id, "static-and-policy"))
        spoof_ci = BASE_WF.replace("    runs-on: sylphx-linux-standard\n", "    Name: STATIC-AND-POLICY\n    runs-on: sylphx-linux-standard\n")
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, spoof_ci, "static-and-policy"))
        dyn_sib = BASE_WF.replace("    runs-on: sylphx-linux-standard\n", "    name: ${{ github.job }}\n    runs-on: sylphx-linux-standard\n")
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, dyn_sib, "static-and-policy"))
        named_guard = BASE_WF.replace("    needs: [prep]\n", "    name: Policy Gate\n    needs: [prep]\n")
        spoof_disp = named_guard.replace("    runs-on: sylphx-linux-standard\n", "    name: policy gate\n    runs-on: sylphx-linux-standard\n")
        self.assertFalse(WSG.guard_job_unchanged(named_guard, spoof_disp, "static-and-policy"))
        added_id_spoof = named_guard + "\n  policy gate:\n    runs-on: x\n"
        self.assertFalse(WSG.guard_job_unchanged(named_guard, added_id_spoof, "static-and-policy"))
        dyn_guard = BASE_WF.replace("    needs: [prep]\n", "    name: ${{ matrix.os }}\n    needs: [prep]\n")
        self.assertFalse(WSG.guard_job_unchanged(dyn_guard, dyn_guard.replace("    runs-on: sylphx-linux-standard\n", "    name: other\n    runs-on: sylphx-linux-standard\n"), "static-and-policy"))
        # (a) Dynamic guard name + nameless sibling ID edit/addition fails closed.
        self.assertFalse(WSG.guard_job_unchanged(dyn_guard, dyn_guard.replace("echo old", "echo new"), "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(dyn_guard, dyn_guard + "\n  extra:\n    runs-on: x\n", "static-and-policy"))
        # (b) Static "lint (postgres)" guard + nameless sibling strategy.matrix fails closed.
        lint_guard = BASE_WF.replace("    needs: [prep]\n", '    name: "lint (postgres)"\n    needs: [prep]\n')
        sib_matrix = lint_guard.replace("    runs-on: sylphx-linux-standard\n", "    strategy:\n      matrix:\n        x: [postgres]\n    runs-on: sylphx-linux-standard\n")
        self.assertFalse(WSG.guard_job_unchanged(lint_guard, sib_matrix, "static-and-policy"))
        # (c) Static "ci / policy" guard + nameless sibling job-level uses: fails closed.
        reusable_guard = BASE_WF.replace("    needs: [prep]\n", '    name: "ci / policy"\n    needs: [prep]\n')
        sib_uses = reusable_guard + "\n  ci:\n    uses: ./.github/workflows/sub.yml\n"
        self.assertFalse(WSG.guard_job_unchanged(reusable_guard, sib_uses, "static-and-policy"))
        # Trimmed display-name matching catches padded sibling names.
        padded_spoof = BASE_WF.replace("    runs-on: sylphx-linux-standard\n", '    name: " static-and-policy "\n    runs-on: sylphx-linux-standard\n')
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, padded_spoof, "static-and-policy"))
        # (a) Existing strategy.matrix sibling changing/removing name: against "lint (postgres)".
        mat_base = lint_guard.replace(
            "    runs-on: sylphx-linux-standard\n",
            "    name: other\n    strategy:\n      matrix:\n        x: [postgres]\n    runs-on: sylphx-linux-standard\n",
        )
        self.assertFalse(WSG.guard_job_unchanged(mat_base, mat_base.replace("    name: other\n", ""), "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(mat_base, mat_base.replace("echo old", "echo new"), "static-and-policy"))
        # (b) Existing job-level uses: sibling changing name:/with:/secrets:.
        uses_base = reusable_guard + "\n  ci:\n    name: other\n    uses: ./.github/workflows/sub.yml\n    with:\n      a: 1\n"
        self.assertFalse(WSG.guard_job_unchanged(uses_base, uses_base.replace("    name: other\n", ""), "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(uses_base, uses_base.replace("a: 1", "a: 2"), "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(uses_base, uses_base + "    secrets: inherit\n", "static-and-policy"))
        # (c) Deleting permissions-pinned sibling + adding renamed unpinned sibling when top-level permissions omitted.
        no_top_perm = BASE_WF.replace("permissions: {}\n", "")
        pinned_sib = no_top_perm.replace(
            "    runs-on: sylphx-linux-standard\n",
            "    permissions:\n      contents: read\n    runs-on: sylphx-linux-standard\n",
        )
        renamed_unpinned = no_top_perm.split("  formal-proofs:")[0] + "  formal-proofs-2:\n    runs-on: sylphx-linux-standard\n    steps:\n      - run: echo x\n"
        self.assertFalse(WSG.guard_job_unchanged(pinned_sib, renamed_unpinned, "static-and-policy"))
        # Adding an unpinned sibling when top-level permissions: contents: read is explicitly allowed.
        ro_top = BASE_WF.replace("permissions: {}", "permissions:\n  contents: read")
        self.assertTrue(WSG.guard_job_unchanged(ro_top, ro_top + "\n  extra:\n    runs-on: x\n", "static-and-policy"))
        # 4. Sibling permissions addition, modification, and removal fail closed.
        add_perm = BASE_WF.replace("    runs-on: sylphx-linux-standard\n", "    permissions:\n      contents: write\n    runs-on: sylphx-linux-standard\n")
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, add_perm, "static-and-policy"))
        base_perm = BASE_WF.replace("    runs-on: sylphx-linux-standard\n", "    permissions:\n      contents: read\n    runs-on: sylphx-linux-standard\n")
        mod_perm = base_perm.replace("contents: read", "contents: write")
        self.assertFalse(WSG.guard_job_unchanged(base_perm, mod_perm, "static-and-policy"))
        self.assertFalse(WSG.guard_job_unchanged(base_perm, BASE_WF.replace("echo old", "echo new"), "static-and-policy"))
        new_job_perm = BASE_WF + "\n  extra:\n    permissions:\n      id-token: write\n    runs-on: x\n"
        self.assertFalse(WSG.guard_job_unchanged(BASE_WF, new_job_perm, "static-and-policy"))

    def test_end_to_end_migration_guard_isolated_python(self) -> None:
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
                "PYTHONSAFEPATH": "1",
                "GITHUB_WORKSPACE": td,
                "GITHUB_WORKFLOW_REF": "SylphxAI/kalkas/.github/workflows/ci.yml@refs/pull/1/merge",
                "GITHUB_JOB": "static-and-policy",
                "MIGRATION_DIALECT": "postgres",
                "MIGRATION_DIRECTORIES": "migrations",
                "MIGRATION_BASE": base,
                "MIGRATION_HEAD": head,
            }
            r = subprocess.run([sys.executable, "-P", str(MG_DIR / "migration_guard.py")], env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            # Editing a transitive `needs:` sibling job fails closed.
            wf.write_text(BASE_WF.replace("echo plan", "echo tampered"))
            git("add", ".")
            git("commit", "-m", "bad-dep")
            env["MIGRATION_HEAD"] = git("rev-parse", "HEAD")
            r_dep = subprocess.run([sys.executable, "-P", str(MG_DIR / "migration_guard.py")], env=env, capture_output=True, text=True)
            self.assertEqual(r_dep.returncode, 1, r_dep.stdout + r_dep.stderr)
            self.assertIn("literal base migration-directories", r_dep.stdout + r_dep.stderr)
            # Editing the guard step itself fails closed.
            wf.write_text(BASE_WF.replace("      - if: github.event_name == 'pull_request'\n        uses:", "      - uses:"))
            git("add", ".")
            git("commit", "-m", "bad")
            env["MIGRATION_HEAD"] = git("rev-parse", "HEAD")
            r2 = subprocess.run([sys.executable, "-P", str(MG_DIR / "migration_guard.py")], env=env, capture_output=True, text=True)
            self.assertEqual(r2.returncode, 1, r2.stdout + r2.stderr)
            self.assertIn("literal base migration-directories", r2.stdout + r2.stderr)
            # (d) Isolated -P e2e rejection for sibling name spoof and permissions escalation.
            for bad_wf in (
                BASE_WF.replace("    runs-on: sylphx-linux-standard\n", "    name: static-and-policy\n    runs-on: sylphx-linux-standard\n"),
                BASE_WF.replace("    runs-on: sylphx-linux-standard\n", "    permissions:\n      contents: write\n    runs-on: sylphx-linux-standard\n"),
            ):
                wf.write_text(bad_wf)
                git("add", ".")
                git("commit", "-m", "bad-sib")
                env["MIGRATION_HEAD"] = git("rev-parse", "HEAD")
                rb = subprocess.run([sys.executable, "-P", str(MG_DIR / "migration_guard.py")], env=env, capture_output=True, text=True)
                self.assertEqual(rb.returncode, 1, rb.stdout + rb.stderr)
                self.assertIn("literal base migration-directories", rb.stdout + rb.stderr)
