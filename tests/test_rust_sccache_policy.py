"""Offline contracts for the optional Rust compiler cache pressure control."""

from pathlib import Path
import os
import subprocess
import tempfile
import unittest

import yaml


GITHUB = Path(__file__).resolve().parents[1] / ".github"
ACTION = GITHUB / "actions" / "rust-sccache"
POLICY = "SYLPHX_RUST_SCCACHE_MODE"
MODE = "SCCACHE_WEBDAV_RW_MODE"


def run_policy(script, *, stdin="", **env):
    return subprocess.run(
        ["bash", "-euo", "pipefail", "-c", '. "$GITHUB_ACTION_PATH/webdav-policy.sh"\n' + script],
        env={"PATH": os.environ["PATH"], "GITHUB_ACTION_PATH": str(ACTION), **env},
        input=stdin, text=True, capture_output=True, check=False,
    )


class RustSccachePolicy(unittest.TestCase):
    def test_absent_or_empty_setting_preserves_native_mode(self):
        for setting in ({}, {POLICY: ""}):
            for inherited in ({}, {MODE: "READ_ONLY"}, {MODE: "READ_WRITE"}):
                with self.subTest(setting=setting, inherited=inherited):
                    result = run_policy(
                        'rust_sccache_apply_policy; printf "%s" "${SCCACHE_WEBDAV_RW_MODE-unset}"',
                        **setting, **inherited,
                    )
                    self.assertEqual(result.returncode, 0)
                    self.assertEqual(result.stdout, inherited.get(MODE, "unset"))

    def test_only_read_only_can_be_requested_and_diagnostics_are_constant(self):
        for requested in ("READ_ONLY", "READ_WRITE", "read_only", " ", "unexpected\nvalue"):
            with self.subTest(requested=requested):
                result = run_policy(
                    'rust_sccache_apply_policy; printenv SCCACHE_WEBDAV_RW_MODE',
                    **{MODE: "READ_WRITE", POLICY: requested},
                )
                self.assertEqual(result.returncode, 0)
                warning = "" if requested == "READ_ONLY" else (
                    "::warning::Invalid SYLPHX_RUST_SCCACHE_MODE. Using READ_ONLY.\n"
                )
                self.assertEqual(result.stdout, warning + "READ_ONLY\n")
                self.assertEqual(result.stderr, "")

    def test_only_an_unambiguous_read_only_server_can_enable_the_wrapper(self):
        ok = '{"effective_cache_mode":"ReadOnly"}'
        self.assertEqual(run_policy("rust_sccache_verify_read_only", stdin=ok).returncode, 0)
        for stats in ("", "invalid", "{}", "null", ok + "\n" + ok,
                      '{"effective_cache_mode":"ReadWrite"}', '{"effective_cache_mode":true}'):
            with self.subTest(stats=stats):
                result = run_policy("rust_sccache_verify_read_only", stdin=stats)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout + result.stderr, "")

    def test_end_report_distinguishes_refused_writes_from_successful_writes(self):
        read_only = '{"effective_cache_mode":"ReadOnly","stats":{"cache_writes":0}}'
        result = run_policy("rust_sccache_policy_note 17", stdin=read_only)
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("::warning::", result.stdout)
        self.assertIn("Zero successful writes", result.stdout)
        self.assertIn("17 refused write(s)", result.stdout)
        self.assertIn("This job does not warm the cache.", result.stdout)

    def test_end_report_never_certifies_missing_ambiguous_or_contradictory_evidence(self):
        read_only = '{"effective_cache_mode":"ReadOnly","stats":{"cache_writes":0}}'
        for stats in ("", "malformed", "null", "{}", read_only + read_only,
                      '{"effective_cache_mode":"ReadOnly"}',
                      '{"stats":{"cache_writes":0}}', read_only.replace("ReadOnly", "ReadWrite"),
                      *(read_only.replace(":0", ":" + n) for n in ("1", "-1", "0.5", "null", "false", '"0"'))):
            with self.subTest(stats=stats):
                result = run_policy("rust_sccache_policy_note 0", stdin=stats)
                self.assertEqual(result.returncode, 0)
                self.assertTrue(result.stdout.startswith("::warning::"))
                self.assertNotIn("This job does not warm", result.stdout)
                self.assertNotIn("Zero successful writes", result.stdout)
                self.assertEqual(result.stderr, "")

    def test_report_warns_when_sccache_is_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary = Path(tmp, "summary")
            result = run_policy("rust_sccache_report_policy </dev/null", GITHUB_STEP_SUMMARY=str(summary))
            self.assertEqual(result.returncode, 0)
            self.assertIn("::warning::sccache: statistics are missing or invalid", result.stdout)
            self.assertIn("Read-only policy unverified", summary.read_text())

    def test_doctest_report_requires_a_requested_policy_and_running_backend(self):
        workflow = yaml.safe_load((GITHUB / "workflows" / "rust-ci.yml").read_text())
        steps = workflow["jobs"]["doctests"]["steps"]
        report = steps[-1]
        self.assertEqual(report["if"], "always() && vars.SYLPHX_RUST_SCCACHE_MODE != '' && "
                         "steps.sccache.outputs.backend == 'buildcache'")
        self.assertEqual(report["env"]["BACKEND"], "${{ steps.sccache.outputs.backend }}")
        self.assertIn("/rust-sccache/cache-report.sh", report["run"])

    def test_cold_fallback_removes_inherited_wrapper_when_requested(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = {name: str(Path(tmp, name)) for name in
                     ("GITHUB_ENV", "GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY")}
            result = run_policy('. "$GITHUB_ACTION_PATH/start.sh"', RUSTC_WRAPPER="sccache",
                                **{POLICY: "READ_ONLY"}, **files)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(Path(files["GITHUB_ENV"]).read_text(), "RUSTC_WRAPPER=\n")
            self.assertEqual(Path(files["GITHUB_OUTPUT"]).read_text(), "backend=none\n")

    def test_only_cache_start_and_report_steps_receive_the_variable(self):
        for name, count in (("rust-ci", 4), ("rust-check", 2)):
            spec = yaml.safe_load((GITHUB / "workflows" / (name + ".yml")).read_text())
            self.assertNotIn(POLICY, spec.get("env", {}))
            found = []
            for job in spec["jobs"].values():
                self.assertNotIn(POLICY, job.get("env", {}))
                for step in job.get("steps", []):
                    value = step.get("env", {}).get(POLICY)
                    if value is None:
                        continue
                    self.assertEqual(value, "${{ vars.SYLPHX_RUST_SCCACHE_MODE }}")
                    if step.get("id") == "sccache":
                        self.assertTrue(step["uses"].endswith("/actions/rust-sccache"))
                    else:
                        self.assertIn("/actions/rust-sccache/cache-report.sh", step["run"])
                    found.append(step["name"])
            self.assertEqual(len(found), count)
