#!/usr/bin/env python3
"""The rust-check reusable workflow keeps caller inputs out of shell bodies."""

from __future__ import annotations

import pathlib
import subprocess
import re
import unittest

import yaml

WORKFLOW = pathlib.Path(__file__).resolve().parents[1] / ".github" / "workflows" / "rust-check.yml"


class RustCheckWorkflow(unittest.TestCase):
    def setUp(self) -> None:
        self.text = WORKFLOW.read_text()

    def test_remote_check_uses_the_shared_dev_debug_profile(self) -> None:
        spec = yaml.safe_load(self.text)
        self.assertEqual(spec["jobs"]["check"]["env"]["CARGO_PROFILE_DEV_DEBUG"], "line-tables-only")

    def test_inputs_are_not_spliced_into_run_bodies(self) -> None:
        for block in re.findall(r"run: \|\n((?:          .*\n|\n)+)", self.text):
            self.assertNotIn("${{", block)

    def test_runs_on_the_ready_pr_class(self) -> None:
        route = yaml.safe_load(self.text)["jobs"]["check"]["runs-on"]
        self.assertEqual(route, "${{ github.event_name == 'merge_group' && github.event.repository.visibility != 'public' "
                                "&& 'sylphx-linux-merge' || 'sylphx-linux-standard' }}")

    def test_emits_the_markers_the_cli_reads(self) -> None:
        for marker in ("@@sylphx-check-begin", "@@sylphx-check-end", "@@sylphx-check-exit="):
            self.assertIn(f'echo "{marker}', self.text)

    def test_reports_the_hit_rate_and_warns_when_writes_fail(self) -> None:
        stats = re.search(r"- name: sccache stats\n((?:        .*\n|\n)+)", self.text)
        self.assertIsNotNone(stats)
        body = stats.group(1)
        self.assertIn("always()", body)
        self.assertIn("GITHUB_STEP_SUMMARY", body)
        self.assertIn("Cache hits rate", body)
        self.assertIn("Cache write errors", body)
        self.assertIn("::warning", body)

    def test_optional_cache_uses_the_callee_revision_and_no_secrets(self) -> None:
        spec = yaml.safe_load(self.text)
        secrets = spec[True]["workflow_call"]["secrets"]
        self.assertEqual(set(secrets), {"GIT_DEPS_APP_ID", "GIT_DEPS_APP_KEY", "PRIVATE_CARGO_TOKEN", "PRIVATE_CARGO_TOKENS"})
        self.assertIs(secrets["PRIVATE_CARGO_TOKEN"]["required"], False)
        steps = {s.get("name"): s for s in spec["jobs"]["check"]["steps"]}
        source = steps["Checkout Rust cache action"]
        self.assertEqual(source["with"]["repository"], "${{ job.workflow_repository }}")
        self.assertEqual(source["with"]["ref"], "${{ job.workflow_sha }}")
        self.assertFalse(source["with"]["persist-credentials"])
        cache = steps["Compile cache (sccache)"]
        self.assertEqual(cache["uses"], f"./{source['with']['path']}/.github/actions/rust-sccache")
        self.assertNotIn("with", cache)
        for step in (source, cache):
            self.assertIs(step["continue-on-error"], True)
        self.assertEqual(cache["if"], "steps.sccache-source.outcome == 'success'")
        self.assertNotIn("continue-on-error", steps["cargo check"])
        self.assertNotIn("Swatinem", self.text)

    def test_toolchain_reuses_preinstalled_runner_and_wires_fast_linker(self) -> None:
        spec = yaml.safe_load(self.text)
        tc = next(s["run"] for s in spec["jobs"]["check"]["steps"] if s.get("name") == "Rust toolchain")
        self.assertIn("/opt/cargo/bin/rustup", tc)
        self.assertIn("CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER", tc)
        self.assertIn("CARGO_REGISTRIES_CRATES_IO_PROTOCOL=sparse", tc)

    def test_unpinned_workspace_falls_back_to_stable(self) -> None:
        self.assertIn("rustup default stable", self.text)

    def test_job_may_request_an_oidc_token_and_nothing_else_beyond_read(self) -> None:
        # BuildCache authenticates the job by its GitHub OIDC identity.
        spec = yaml.safe_load(self.text)
        self.assertEqual(spec["permissions"], {"contents": "read"})
        self.assertEqual(spec["jobs"]["check"]["permissions"], {"contents": "read", "id-token": "write"})
        self.assertNotRegex(self.text, r"(?m)^\s+(?!contents|id-token)[a-z-]+: write\s*$")

    def test_stats_only_run_with_buildcache(self) -> None:
        conditions = re.findall(r"^\s+if: (.*steps\.sccache\.outputs\.backend.*)$", self.text, re.M)
        self.assertEqual(conditions, ["always() && steps.sccache.outputs.backend == 'buildcache'"])

    def test_never_uses_the_platform_ci_sccache_key(self) -> None:
        job = "\n".join(
            line for line in self.text[self.text.index("jobs:"):].splitlines() if not line.strip().startswith("#")
        )
        self.assertNotIn("RGW_S3", job)
        self.assertNotIn("ci-sccache", job)
        self.assertNotIn("AWS_ACCESS_KEY_ID", job)

    def test_private_cargo_registry_is_opt_in_and_uses_shared_git_app_credentials_on_main(self) -> None:
        spec = yaml.safe_load(self.text)
        inputs = (spec.get("on") or spec[True])["workflow_call"]["inputs"]
        for name in ("registry", "registry-owner", "registry-repository"):
            self.assertEqual(inputs[name]["required"], False)
            self.assertEqual(inputs[name]["type"], "string")
            self.assertEqual(inputs[name]["default"], "")
        step = next(s for s in spec["jobs"]["check"]["steps"] if s.get("name") == "Private Cargo registry")
        self.assertEqual(step["if"], "inputs.registry != ''")
        self.assertEqual(
            step["uses"],
            "SylphxAI/.github/.github/actions/git-app-credentials@main",
        )
        self.assertEqual(
            step["with"],
            {
                "app-id": "${{ secrets.GIT_DEPS_APP_ID }}",
                "private-key": "${{ secrets.GIT_DEPS_APP_KEY }}",
                "registry": "${{ inputs.registry }}",
                "owner": "${{ inputs.registry-owner }}",
                "repositories": "${{ inputs.registry-repository }}",
            },
        )


if __name__ == "__main__":
    unittest.main()


class ToolchainSelectionTest(unittest.TestCase):
    """The toolchain step honours a rust-toolchain file and falls back to stable
    (a tenant repository without one failed: "no default is configured")."""

    def run_step(self, with_file: bool, job_name: str = "check") -> list[str]:
        import os, subprocess, tempfile, yaml
        workflow = WORKFLOW if job_name == "check" else WORKFLOW.with_name("rust-ci.yml")
        job = yaml.safe_load(workflow.read_text())["jobs"][job_name]
        script = next(s["run"] for s in job["steps"] if s.get("name") == "Rust toolchain")
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp, "repo"); (root / "ws").mkdir(parents=True)
            if with_file:
                (root / "rust-toolchain.toml").write_text('[toolchain]\nchannel = "1.90.0"\n')
            fake = pathlib.Path(tmp, "bin"); fake.mkdir()
            log = pathlib.Path(tmp, "log")
            (fake / "curl").write_text("#!/bin/sh\nexit 99\n")
            (fake / "rustup").write_text(f'#!/bin/sh\necho "$*" >> {log}\n[ "$1 $2" = "show active-toolchain" ] && echo "1.90.0-x86_64 (overridden)"\nexit 0\n')
            (fake / "cargo").write_text("#!/bin/sh\necho cargo\n")
            for f in fake.iterdir(): f.chmod(0o755)
            env = dict(os.environ, PATH=f"{fake}:{os.environ['PATH']}", RUNNER_TEMP=tmp,
                       GITHUB_ENV=str(pathlib.Path(tmp, "env")), GITHUB_PATH=str(pathlib.Path(tmp, "path")),
                       GITHUB_WORKSPACE=str(root), IN_WORKSPACE="ws", IN_TOOLCHAIN="")
            subprocess.run(["bash", "-c", script], cwd=root, env=env, check=True, capture_output=True)
            return log.read_text().splitlines()

    def test_ci_reuses_rustup_on_toolchain_miss(self) -> None:
        calls = self.run_step(with_file=True, job_name="rust")
        self.assertIn("toolchain install", calls)
        self.assertIn("default 1.90.0-x86_64", calls)
        self.assertIn("component add clippy rustfmt", calls)

    def test_pinned_file_is_installed(self) -> None:
        calls = self.run_step(with_file=True)
        self.assertIn("toolchain install", calls)
        self.assertIn("default 1.90.0-x86_64", calls)
        self.assertNotIn("default stable", calls)

    def test_no_file_falls_back_to_stable(self) -> None:
        calls = self.run_step(with_file=False)
        self.assertIn("default stable", calls)
        self.assertNotIn("toolchain install", calls)
        self.assertIn("component add clippy", calls)


class GitDepsTest(unittest.TestCase):
    """Private git dependencies: refused without the caller's App, and a line
    that is not OWNER/REPO never reaches git or the API."""

    def run_step(self, deps: str, app: bool) -> subprocess.CompletedProcess:
        import os, yaml
        job = yaml.safe_load(WORKFLOW.read_text())["jobs"]["check"]
        step = next(s for s in job["steps"] if s.get("name") == "Private git dependencies")
        env = dict(os.environ, GIT_DEPS=deps, APP_ID="1" if app else "", APP_KEY="k" if app else "",
                   GITHUB_API_URL="http://127.0.0.1:9", GITHUB_ENV="/dev/null", HOME="/nonexistent")
        return subprocess.run(["bash", "-c", step["run"]], env=env, capture_output=True, text=True)

    def test_needs_the_callers_app(self) -> None:
        out = self.run_step("SylphxAI/keel", app=False)
        self.assertEqual(out.returncode, 2)
        self.assertIn("GIT_DEPS_APP_ID", out.stdout)

    def test_rejects_a_line_that_is_not_owner_repo(self) -> None:
        for bad in ("SylphxAI/keel;rm -rf /", "https://github.com/x/y", "a/b/c"):
            out = self.run_step(bad, app=True)
            self.assertEqual(out.returncode, 2, bad)
            self.assertIn("bad git-deps line", out.stdout)


TEMPLATE = WORKFLOW.parents[2] / "workflow-templates" / "rust-check.yml"

class StarterTemplate(unittest.TestCase):
    def setUp(self) -> None:
        self.spec = yaml.safe_load(TEMPLATE.read_text())

    def test_check_job_grants_the_oidc_permission_the_reusable_job_requests(self) -> None:
        self.assertEqual(self.spec["permissions"], {"contents": "read"})
        self.assertEqual(self.spec["jobs"]["check"]["permissions"], {"contents": "read", "id-token": "write"})

    def test_starter_requires_an_explicit_pin_and_no_cache_secrets(self) -> None:
        job = self.spec["jobs"]["check"]
        self.assertEqual(job["uses"], "SylphxAI/.github/.github/workflows/rust-check.yml@main")
        self.assertNotIn("secrets", job)
