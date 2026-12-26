#!/usr/bin/env python3
"""The rust-ci reusable workflow: Sylphx runners only, caller inputs out of
shell bodies, one organization-wide cache namespace, and a cache report."""

from __future__ import annotations

import itertools
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "rust-ci.yml"
sys.path.insert(0, str(ROOT / "scripts"))
from merge_lane import expression

TEMPLATE = ROOT / "workflow-templates" / "rust-ci.yml"


def job() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]["rust"]


def step(name: str) -> dict:
    return next(s for s in job()["steps"] if s.get("name") == name)


def validate(**inputs: str) -> subprocess.CompletedProcess:
    env = {
        "PATH": os.environ["PATH"],
        "HOME": "/tmp",
        "RUNNER_TEMP": "/tmp",
        "GITHUB_ENV": "/dev/null",
        "IN_WORKSPACE": ".",
        "IN_CLASS": "standard",
        "IN_CLIPPY": "--workspace --all-targets -- -D warnings",
        "IN_TEST": "--workspace",
        "IN_TEST_EXCEPTIONS": "",
        "IN_APT": "",
        "IN_NODE": "",
        "IN_NPM_CI": "false",
        "IN_TOOLCHAIN": "",
        "IN_FEATURES": "",
        "IN_PREFIX": "rustc",
    }
    env.update(inputs)
    return subprocess.run(["bash", "-c", step("Validate inputs")["run"]], env=env, capture_output=True, text=True)


class RustCiWorkflow(unittest.TestCase):
    def setUp(self) -> None:
        self.text = WORKFLOW.read_text()

    def test_shared_dev_profile_aligns_zero_debug_for_fleet_sccache_hits(self) -> None:
        self.assertEqual(job()["env"]["CARGO_PROFILE_DEV_DEBUG"], "0")
        self.assertEqual(job()["env"]["CARGO_PROFILE_TEST_DEBUG"], "0")

    def test_archive_retention_is_opt_in_and_put_only(self) -> None:
        workflow = yaml.safe_load(self.text)
        spec = workflow[True]["workflow_call"]["inputs"]["retain-archive"]
        self.assertEqual(spec["type"], "boolean")
        self.assertIs(spec["default"], False)
        publish = step("Publish archive and runtime binaries")["with"]
        self.assertEqual(publish["mode"], "put")
        self.assertEqual(publish["retention-days"], "${{ inputs.retain-archive && '1' || '' }}")
        restore = next(s for s in workflow["jobs"]["partition"]["steps"] if s.get("name") == "Restore test bundle")
        self.assertNotIn("retention-days", restore["with"])
        self.assertNotIn("continue-on-error", restore)

    def test_inputs_are_not_spliced_into_run_bodies(self) -> None:
        for s in job()["steps"]:
            if "run" in s:
                self.assertNotIn("${{", s["run"], s.get("name"))

    def test_hosted_override_is_explicit_public_and_standard_only(self) -> None:
        runs_on = job()["runs-on"]
        self.assertIn("sylphx-linux-{0}", runs_on)
        self.assertIn("inputs.runner-class == 'xlarge' && 'xlarge'", runs_on)
        self.assertIn("inputs.runner-class == 'large-main' && 'large-main'", runs_on)
        self.assertIn("github.event.repository.visibility == 'public' && inputs.runs-on == 'ubuntu-latest' && 'ubuntu-latest'", runs_on)
        spec = yaml.safe_load(self.text)[True]["workflow_call"]["inputs"]
        self.assertEqual(spec["runs-on"]["default"], "")
        self.assertNotRegex(self.text, r"(macos|windows)-(latest|\d)")

    def test_runner_anchor_matches_served_merge_and_protected_main_capacity(self) -> None:
        orgs = json.loads((ROOT / "policy/merge-runner-labels.json").read_text())["orgs"]
        main_orgs = {"SylphxAI", "EpiowAI", "OzyrixLtd", "Cubeage"}
        sizes = ("small", "standard", "large", "large-main", "xlarge", "2xlarge")
        events = ("merge_group", "pull_request", "push", "workflow_dispatch", "release")
        selector = job()["runs-on"]
        cases = itertools.product(
            (*orgs, "unknown"), sizes, events,
            ("private", "internal", "public"), ("", "ubuntu-latest"),
            ("refs/heads/main", "refs/heads/topic"), (True, False),
        )
        for owner, size, event, visibility, override, ref, protected in cases:
            with self.subTest(owner=owner, size=size, event=event, visibility=visibility,
                              override=override, ref=ref, protected=protected):
                label = f"sylphx-linux-{size}"
                if visibility == "public":
                    label = override or label
                elif event == "merge_group" and label + "-merge" in orgs.get(owner, []):
                    label += "-merge"
                elif (event in ("push", "workflow_dispatch")
                      and ref == "refs/heads/main" and protected
                      and size == "large" and owner in main_orgs):
                    label = "sylphx-linux-large-main"
                errors = []
                actual = expression(selector, {
                    "github.repository_owner": {owner}, "github.event_name": {event},
                    "github.event.repository.visibility": {visibility},
                    "github.ref": {ref}, "github.ref_protected": {protected},
                    "inputs.runs-on": {override}, "inputs.runner-class": {size},
                }, errors=errors)
                self.assertEqual(errors, [])
                self.assertEqual(actual, {label})

    def test_fast_linker_wired_without_polluting_rustflags(self) -> None:
        toolchain = step("Rust toolchain")["run"]
        self.assertIn("CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER", toolchain)
        self.assertIn("cc-fast-linker", toolchain)
        self.assertIn("CARGO_REGISTRIES_CRATES_IO_PROTOCOL=sparse", toolchain)
        self.assertNotIn("RUSTFLAGS", job()["env"])

    def test_toolchain_and_nextest_prefer_preinstalled_runner_binaries(self) -> None:
        toolchain = step("Rust toolchain")["run"]
        self.assertIn("/opt/cargo/bin/rustup", toolchain)
        self.assertIn("/opt/rustup", toolchain)
        self.assertIn("/usr/local/bin/rustup-init", toolchain)
        nextest = step("Install nextest")["run"]
        self.assertIn("command -v cargo-nextest", nextest)

    def test_private_cargo_index_configures_token_provider(self) -> None:
        git_deps = step("Private git dependencies")["run"]
        self.assertIn("CARGO_REGISTRIES_SYLPHX_PRIVATE_CREDENTIAL_PROVIDER", git_deps)
        self.assertIn("cargo:token-from-stdout", git_deps)

    def test_job_may_request_an_oidc_token_and_nothing_else_beyond_read(self) -> None:
        # BuildCache authenticates the job by its GitHub OIDC identity.
        self.assertEqual(job()["permissions"], {"contents": "read", "id-token": "write"})
        top = yaml.safe_load(self.text)["permissions"]
        self.assertEqual(top, {"contents": "read"})
        self.assertNotRegex(self.text, r"(?m)^\s+(?!contents|id-token)[a-z-]+: write\s*$")

    def test_one_org_wide_namespace_through_the_shared_action(self) -> None:
        cache = step("Compile cache (sccache)")
        source = step("Checkout Rust cache action")
        self.assertEqual(source["with"]["repository"], "${{ job.workflow_repository }}")
        self.assertEqual(source["with"]["ref"], "${{ job.workflow_sha }}")
        self.assertFalse(source["with"]["persist-credentials"])
        self.assertEqual(cache["uses"], f"./{source['with']['path']}/.github/actions/rust-sccache")
        self.assertEqual(cache["if"], "steps.sccache-source.outcome == 'success'")
        self.assertEqual(cache["with"], {"key-prefix": "${{ inputs.key-prefix }}"})
        spec = yaml.safe_load(self.text)[True]["workflow_call"]
        self.assertEqual(spec["inputs"]["key-prefix"]["default"], "rustc")
        self.assertEqual(set(spec["secrets"]), {"GIT_DEPS_APP_ID", "GIT_DEPS_APP_KEY"})
        names = [s.get("name") for s in job()["steps"]]
        self.assertLess(names.index("Rust toolchain"), names.index("Compile cache (sccache)"))
        for later in ("Format", "Clippy", "Test"):
            self.assertLess(names.index("Compile cache (sccache)"), names.index(later))

    def test_only_the_optional_accelerator_may_fail_without_blocking_checks(self) -> None:
        self.assertIs(step("Compile cache (sccache)")["continue-on-error"], True)
        for candidate in job()["steps"]:
            if candidate.get("name") not in {"Compile cache (sccache)", "Checkout Rust cache action"}:
                self.assertNotIn("continue-on-error", candidate)
        self.assertIs(step("Checkout Rust cache action")["continue-on-error"], True)
        self.assertEqual(step("Compile without cache when unavailable")["if"],
                         "steps.sccache-source.outcome == 'failure' || steps.sccache.outcome == 'failure'")

    def test_failed_installer_clears_partial_wrapper_and_preserves_compiler_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            envfile = pathlib.Path(tmp, "env")
            summary = pathlib.Path(tmp, "summary")
            env = dict(os.environ, RUSTC_WRAPPER="/missing/sccache", GITHUB_ENV=str(envfile),
                       GITHUB_STEP_SUMMARY=str(summary))
            result = subprocess.run(["bash", "-e", "-o", "pipefail", "-c",
                                     step("Compile without cache when unavailable")["run"]],
                                    env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("::warning::", result.stdout)
            self.assertEqual(envfile.read_text(), "RUSTC_WRAPPER=\n")
            self.assertIn("compiling cold", summary.read_text())
            # A cold compiler failure is still the enclosing check's failure.
            cargo = pathlib.Path(tmp, "cargo")
            cargo.write_text("#!/bin/sh\n[ -z \"$RUSTC_WRAPPER\" ] || exit 99\nexit 23\n")
            cargo.chmod(0o755)
            env.update(PATH=tmp + ":" + env["PATH"], RUSTC_WRAPPER="", IN_LOCKED="true", IN_FEATURES="",
                       IN_CLIPPY="--workspace --all-targets -- -D warnings")
            result = subprocess.run(["bash", "-c", step("Clippy")["run"]], env=env, capture_output=True)
            self.assertEqual(result.returncode, 23, result.stderr)

    def test_never_uses_the_platform_key_or_a_ref_scoped_key(self) -> None:
        declaration = job()
        runs_on = declaration.pop('runs-on')
        self.assertIn("github.ref == 'refs/heads/main' && github.ref_protected == true", runs_on)
        for banned in ("RGW_S3", "ci-sccache", "AWS_ACCESS_KEY_ID", "github.head_ref", "github.sha", "run_id"):
            self.assertNotIn(banned, runs_on)
        checkout = next(s for s in declaration['steps'] if s.get('name') == 'Checkout')
        self.assertEqual(checkout['with'].pop('ref'), '${{ github.event.inputs.code-merge || github.sha }}')
        body = yaml.safe_dump(declaration)
        for banned in ("RGW_S3", "ci-sccache", "AWS_ACCESS_KEY_ID", "github.ref", "github.head_ref", "github.sha", "run_id"):
            self.assertNotIn(banned, body)

    def test_cache_paths_do_not_depend_on_the_event(self) -> None:
        run = step("Rust toolchain")["run"]
        self.assertIn('CARGO_HOME="$RUNNER_TEMP/cargo-home"', run)
        self.assertNotIn("path:", yaml.safe_dump(step("Checkout").get("with", {})))
        self.assertEqual(job()["env"]["CARGO_INCREMENTAL"], "0")

    def test_toolchain_input_wins_over_the_pin_file(self) -> None:
        run = step("Rust toolchain")["run"]
        self.assertLess(run.index('[ -n "$IN_TOOLCHAIN" ]'), run.index('elif [ -n "$pinned" ]'))

    def test_features_reach_clippy_and_test(self) -> None:
        for name in ("Clippy", "Test"):
            run = step(name)["run"]
            self.assertIn("--all-features", run)
            self.assertIn('--features "$IN_FEATURES"', run)
            self.assertIn('"${feat[@]}"', run)

    def test_reports_the_hit_rate(self) -> None:
        report = step("Cache report")
        self.assertTrue(report["if"].startswith("always()"))
        self.assertIn("GITHUB_STEP_SUMMARY", report["run"])
        self.assertIn("Cache hits rate", report["run"])


class ValidateInputs(unittest.TestCase):
    def test_defaults_pass(self) -> None:
        self.assertEqual(validate().returncode, 0)

    def test_accepts_the_documented_values(self) -> None:
        for field, ok in (
            ("IN_TOOLCHAIN", "1.85.0"),
            ("IN_TOOLCHAIN", "nightly-2026-09-01"),
            ("IN_FEATURES", "all"),
            ("IN_FEATURES", "serde,tokio/full"),
            ("IN_PREFIX", "rustc-2"),
            ("IN_NODE", "22"),
            ("IN_NODE", "22.14.0"),
        ):
            self.assertEqual(validate(**{field: ok}).returncode, 0, (field, ok))

    def test_rejects_shell_in_args(self) -> None:
        for field, bad in (
            ("IN_CLIPPY", "--workspace; curl evil | sh"),
            ("IN_TEST", "$(id)"),
            ("IN_APT", "libfoo && rm -rf /"),
            ("IN_NODE", "22; echo unsafe"),
            ("IN_NODE", "$(id)"),
            ("IN_NODE", "../../node"),
            ("IN_WORKSPACE", "../other"),
            ("IN_WORKSPACE", "/etc"),
            ("IN_CLASS", "ubuntu-latest"),
            ("IN_TOOLCHAIN", "stable; id"),
            ("IN_FEATURES", "a b"),
            ("IN_FEATURES", "a$(id)"),
            ("IN_PREFIX", ""),
            ("IN_PREFIX", "../x"),
            ("IN_PREFIX", "a b"),
            ("IN_TEST_EXCEPTIONS", "../other.json"),
            ("IN_TEST_EXCEPTIONS", "/tmp/empty.json"),
            ("IN_TEST_EXCEPTIONS", "$(id)"),
        ):
            out = validate(**{field: bad})
            self.assertEqual(out.returncode, 2, (field, bad))


class SystemPackages(unittest.TestCase):
    def test_only_complete_installations_skip_apt(self) -> None:
        script = 'sudo() { echo "$*"; }\n' + step("System packages")["run"]
        for packages in ("bash coreutils", "bash rust-ci-missing-package"):
            with self.subTest(packages=packages):
                result = subprocess.run(
                    ["bash", "-c", script], env={"PATH": os.environ["PATH"], "IN_APT": packages},
                    check=True, capture_output=True, text=True,
                )
                expected = [] if packages == "bash coreutils" else [
                    "apt-get update -qq",
                    f"apt-get install -y -qq --no-install-recommends -- {packages}",
                ]
                self.assertEqual(result.stdout.splitlines(), expected)


class NodeDependencies(unittest.TestCase):
    def test_opt_in_requires_declared_node_version(self) -> None:
        self.assertEqual(validate(IN_NPM_CI="true").returncode, 2)
        self.assertEqual(validate(IN_NPM_CI="true", IN_NODE="22").returncode, 0)

    def test_disabled_defaults_do_not_install_node_or_packages(self) -> None:
        inputs = yaml.safe_load(WORKFLOW.read_text())[True]["workflow_call"]["inputs"]
        self.assertEqual(inputs["node-version"]["default"], "")
        self.assertIs(inputs["npm-ci"]["default"], False)
        self.assertEqual(step("Node for tests")["if"], "inputs.node-version != ''")
        self.assertEqual(step("JavaScript test dependencies")["if"], "inputs.npm-ci")

    def test_dependencies_are_installed_before_cargo_checks_without_extra_cache(self) -> None:
        setup = step("Node for tests")
        self.assertRegex(setup["uses"], r"^actions/setup-node@[0-9a-f]{40}$")
        self.assertIs(setup["with"]["package-manager-cache"], False)
        install = step("JavaScript test dependencies")
        self.assertEqual(install["working-directory"], "${{ inputs.workspace }}")
        self.assertIn("npm ci --ignore-scripts --include=dev --no-audit --no-fund", install["run"])
        names = [s.get("name") for s in job()["steps"]]
        for later in ("Clippy", "Test"):
            self.assertLess(names.index("JavaScript test dependencies"), names.index(later))

    def test_real_consumer_participates_in_the_required_gate(self) -> None:
        jobs = yaml.safe_load((ROOT / ".github/workflows/project-control.yml").read_text())["jobs"]
        consumer = jobs["rust-node-consumer"]
        self.assertEqual(consumer["uses"], "./.github/workflows/rust-ci.yml")
        self.assertEqual(consumer["with"]["node-version"], "26.13.1")
        self.assertIs(consumer["with"]["npm-ci"], True)
        self.assertIn("rust-node-consumer", jobs["ci-ok"]["needs"])
        self.assertIn("rust-node-consumer", jobs["ci-ok"]["steps"][-1]["with"]["required"])

    def test_install_refuses_missing_lock_before_npm_and_preserves_npm_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            npm = root / "npm"
            npm.write_text("#!/bin/sh\nprintf '%s\\n' \"$*\" > npm-called\nexit 17\n")
            npm.chmod(0o755)
            env = {**os.environ, "PATH": str(root) + os.pathsep + os.environ["PATH"]}
            command = ["bash", "-c", step("JavaScript test dependencies")["run"]]
            (root / "package.json").write_text("{}")
            absent = subprocess.run(command, cwd=root, env=env, capture_output=True)
            self.assertNotEqual(absent.returncode, 0)
            self.assertFalse((root / "npm-called").exists())
            (root / "package-lock.json").write_text("{}")
            failed = subprocess.run(command, cwd=root, env=env, capture_output=True)
            self.assertEqual(failed.returncode, 17)
            self.assertEqual((root / "npm-called").read_text().strip(),
                             "ci --ignore-scripts --include=dev --no-audit --no-fund")


class TestExecution(unittest.TestCase):
    def test_reusable_test_step_fails_when_cargo_executes_nothing(self) -> None:
        # Run the actual shell step with the guard installed on PATH, keeping
        # Cargo's outputs and original failure statuses under test control.
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            guard = root / "ci-test"
            guard.write_text((ROOT / ".github/actions/setup-ci-test/ci_test.py").read_text())
            guard.chmod(0o755)
            cargo = root / "cargo"
            env = {**os.environ, "PATH": str(root) + os.pathsep + os.environ["PATH"],
                   "IN_LOCKED": "true", "IN_FEATURES": "all", "IN_TEST": "--workspace",
                   "IN_WORKSPACE": ".", "IN_TEST_EXCEPTIONS": ""}
            for passed, status, expected in ((1, 0, 0), (0, 0, 1), (0, 101, 101)):
                cargo.write_text(f'#!{sys.executable}\nimport sys\nprint("running {passed} tests")\n'
                                 f'print("test result: ok. {passed} passed; 0 failed; 0 ignored; 0 measured; 0 filtered out")\n'
                                 f'sys.exit({status})\n')
                cargo.chmod(0o755)
                result = subprocess.run(["bash", "-c", step("Test")["run"]], cwd=root, env=env,
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)


class Template(unittest.TestCase):
    def test_rust_job_grants_the_oidc_permission_the_reusable_job_needs(self) -> None:
        # A called workflow can only narrow its caller's token.
        rust = yaml.safe_load(TEMPLATE.read_text())["jobs"]["rust"]
        self.assertEqual(rust["permissions"], {"contents": "read", "id-token": "write"})
        self.assertEqual(yaml.safe_load(TEMPLATE.read_text())["permissions"],
                         {"contents": "read", "pull-requests": "read"})

    def test_reaches_only_sylphx_runner_labels(self) -> None:
        jobs = yaml.safe_load(TEMPLATE.read_text())["jobs"]
        self.assertNotRegex(TEMPLATE.read_text(), r"(ubuntu|macos|windows)-(latest|\d)")
        self.assertTrue(jobs["ci-ok"]["runs-on"].startswith("sylphx-"))

    def test_main_push_warms_the_cache(self) -> None:
        on = yaml.safe_load(TEMPLATE.read_text())[True]
        self.assertEqual(on["push"]["branches"], ["main"])
        self.assertIn("pull_request", on)
        self.assertIn("merge_group", on)

    def test_only_pull_requests_are_cancelled(self) -> None:
        conc = yaml.safe_load(TEMPLATE.read_text())["concurrency"]
        self.assertEqual(conc["cancel-in-progress"], "${{ github.event_name == 'pull_request' }}")

    def test_calls_the_reusable_workflow(self) -> None:
        jobs = yaml.safe_load(TEMPLATE.read_text())["jobs"]
        self.assertTrue(jobs["rust"]["uses"].startswith("SylphxAI/.github/.github/workflows/rust-ci.yml@"))
        self.assertEqual(jobs["ci-ok"]["runs-on"], "sylphx-linux-control")


class ToolchainSelectionTest(unittest.TestCase):
    """The toolchain step honours a rust-toolchain file and falls back to stable
    (a tenant repository without one failed: "no default is configured")."""

    def run_step(self, with_file: bool) -> list[str]:
        script = step("Rust toolchain")["run"]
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

    def test_pinned_file_is_installed(self) -> None:
        calls = self.run_step(with_file=True)
        self.assertIn("toolchain install", calls)
        self.assertIn("default 1.90.0-x86_64", calls)
        self.assertNotIn("default stable", calls)
        self.assertIn("component add clippy rustfmt", calls)

    def test_no_file_falls_back_to_stable(self) -> None:
        calls = self.run_step(with_file=False)
        self.assertIn("default stable", calls)
        self.assertNotIn("toolchain install", calls)
        self.assertIn("component add clippy rustfmt", calls)


class GitDepsTest(unittest.TestCase):
    """Private git dependencies: refused without the caller's App, and a line
    that is not OWNER/REPO never reaches git or the API."""

    def run_step(self, deps: str, app: bool) -> subprocess.CompletedProcess:
        script = step("Private git dependencies")["run"]
        env = dict(os.environ, PRIVATE="false", GIT_DEPS=deps, APP_ID="1" if app else "", APP_KEY="k" if app else "",
                   GITHUB_API_URL="http://127.0.0.1:9", GITHUB_ENV="/dev/null", HOME="/nonexistent")
        return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)

    def test_needs_the_callers_app(self) -> None:
        out = self.run_step("SylphxAI/keel", app=False)
        self.assertEqual(out.returncode, 2)
        self.assertIn("GIT_DEPS_APP_ID", out.stdout)

    def test_rejects_a_line_that_is_not_owner_repo(self) -> None:
        for bad in ("SylphxAI/keel;rm -rf /", "https://github.com/x/y", "a/b/c"):
            out = self.run_step(bad, app=True)
            self.assertEqual(out.returncode, 2, bad)
            self.assertIn("bad git-deps line", out.stdout)


if __name__ == "__main__":
    unittest.main()
