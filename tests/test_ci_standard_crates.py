"""Tests for strict [ci] crates_publish_workflows validation."""
from __future__ import annotations

import unittest

from tests.test_ci_standard import CS, VALID_CI, _MemTree


class CratesPublishWorkflowTests(unittest.TestCase):
    def test_crates_publish_workflows_strict_oidc(self) -> None:
        pin = "c6f97d42243bad5fab37ca0427f495c86d5b1a18"
        good_pub = (
            "name: publish\n"
            "on:\n  push:\n    branches: [main]\n  workflow_dispatch:\n"
            "permissions:\n  contents: read\n"
            "jobs:\n"
            "  publish:\n"
            "    runs-on: ubuntu-latest\n"
            "    environment: crates-io\n"
            "    permissions:\n      contents: write\n      id-token: write\n"
            "    steps:\n"
            "      - id: auth\n"
            "        if: steps.v.outputs.publish == 'true'\n"
            f"        uses: rust-lang/crates-io-auth-action@{pin}\n"
        )
        ok = {
            ".github/workflows/ci.yml": VALID_CI,
            ".github/workflows/publish.yml": good_pub,
            "sylphx.toml": '[ci]\nstandard = "5-gate"\ncrates_publish_workflows = ["publish.yml"]\nformal = "none"\nformal_reason = "lib"\n',
        }
        self.assertEqual(CS.full_tree_findings(_MemTree(ok), set(ok), repository="SylphxAI/mcp-kit"), [])
        ok_ro = dict(ok, **{".github/workflows/publish.yml": good_pub.replace("contents: write", "contents: read")})
        self.assertEqual(CS.full_tree_findings(_MemTree(ok_ro), set(ok_ro), repository="SylphxAI/mcp-kit"), [])

        for label, body, expect in (
            ("missing_top_perms", f"on:\n  workflow_dispatch:\njobs:\n  p:\n    environment: crates-io\n    steps:\n      - uses: rust-lang/crates-io-auth-action@{pin}\n", "explicitly declare top-level 'permissions'"),
            ("null_top_perms", f"on:\n  workflow_dispatch:\npermissions: null\njobs:\n  p:\n    environment: crates-io\n    steps:\n      - uses: rust-lang/crates-io-auth-action@{pin}\n", "read/none mapping"),
            ("top_env", f"on:\n  workflow_dispatch:\npermissions: {{}}\nenv:\n  X: 1\njobs:\n  p:\n    environment: crates-io\n    steps:\n      - uses: rust-lang/crates-io-auth-action@{pin}\n", "top-level 'env'"),
            ("bare_push", f"on: [push]\npermissions: {{}}\njobs:\n  p:\n    environment: crates-io\n    steps:\n      - uses: rust-lang/crates-io-auth-action@{pin}\n", "restrict branches to [main]"),
            ("wildcard_branch", f"on:\n  push:\n    branches: ['*']\npermissions: {{}}\njobs:\n  p:\n    environment: crates-io\n    steps:\n      - uses: rust-lang/crates-io-auth-action@{pin}\n", "restrict branches to [main]"),
            ("double_star_tag", f"on:\n  push:\n    tags: ['v**']\npermissions: {{}}\njobs:\n  p:\n    environment: crates-io\n    steps:\n      - uses: rust-lang/crates-io-auth-action@{pin}\n", "restrict branches to [main]"),
            ("slash_tag", f"on:\n  push:\n    tags: ['v/*']\npermissions: {{}}\njobs:\n  p:\n    environment: crates-io\n    steps:\n      - uses: rust-lang/crates-io-auth-action@{pin}\n", "restrict branches to [main]"),
            ("contents_write_no_id_token", f"on:\n  workflow_dispatch:\npermissions: {{}}\njobs:\n  p:\n    environment: crates-io\n    permissions:\n      contents: write\n    steps:\n      - uses: rust-lang/crates-io-auth-action@{pin}\n", "contents: write requires id-token: write"),
            ("packages_null_crates", f"on:\n  workflow_dispatch:\npermissions: {{}}\njobs:\n  p:\n    environment: crates-io\n    permissions:\n      packages: null\n      id-token: write\n    steps:\n      - uses: rust-lang/crates-io-auth-action@{pin}\n", "crates publish job allowlist"),
            ("pull_request_trigger", f"on:\n  pull_request:\npermissions: {{}}\njobs:\n  p:\n    environment: crates-io\n    steps:\n      - uses: rust-lang/crates-io-auth-action@{pin}\n", "trigger 'pull_request'"),
            ("wrong_env", f"on:\n  workflow_dispatch:\npermissions: {{}}\njobs:\n  p:\n    environment: prod\n    permissions:\n      id-token: write\n    steps:\n      - uses: rust-lang/crates-io-auth-action@{pin}\n", "environment: 'crates-io'"),
            ("missing_env", f"on:\n  workflow_dispatch:\npermissions: {{}}\njobs:\n  p:\n    permissions:\n      id-token: write\n    steps:\n      - uses: rust-lang/crates-io-auth-action@{pin}\n", "environment: 'crates-io'"),
            ("unpinned_auth_action", "on:\n  workflow_dispatch:\npermissions: {}\njobs:\n  p:\n    environment: crates-io\n    permissions:\n      id-token: write\n    steps:\n      - uses: rust-lang/crates-io-auth-action@v1\n", "pinned rust-lang/crates-io-auth-action"),
            ("sibling_id_token", f"on:\n  workflow_dispatch:\npermissions: {{}}\njobs:\n  p:\n    environment: crates-io\n    permissions:\n      id-token: write\n    steps:\n      - uses: rust-lang/crates-io-auth-action@{pin}\n  s:\n    permissions:\n      id-token: write\n    steps:\n      - run: echo evil\n", "read/none mapping"),
            ("job_packages_write", f"on:\n  workflow_dispatch:\npermissions: {{}}\njobs:\n  p:\n    environment: crates-io\n    permissions:\n      packages: write\n      id-token: write\n    steps:\n      - uses: rust-lang/crates-io-auth-action@{pin}\n", "crates publish job allowlist"),
            ("job_uses_secrets", "on:\n  workflow_dispatch:\npermissions: {}\njobs:\n  p:\n    uses: org/repo/.github/workflows/evil.yml@main\n    secrets: inherit\n", "reusable 'uses:' or 'secrets:'"),
            ("step_coe", f"on:\n  workflow_dispatch:\npermissions: {{}}\njobs:\n  p:\n    environment: crates-io\n    steps:\n      - continue-on-error: true\n        uses: rust-lang/crates-io-auth-action@{pin}\n", "step #1 must not set continue-on-error"),
            ("decoy_step_if_false", f"on:\n  workflow_dispatch:\npermissions: {{}}\njobs:\n  p:\n    environment: crates-io\n    permissions:\n      id-token: write\n    steps:\n      - if: ${{{{ false }}}}\n        uses: rust-lang/crates-io-auth-action@{pin}\n", "falsy if: guard"),
            ("decoy_job_if_false", f"on:\n  workflow_dispatch:\npermissions: {{}}\njobs:\n  p:\n    if: false\n    environment: crates-io\n    permissions:\n      id-token: write\n    steps:\n      - uses: rust-lang/crates-io-auth-action@{pin}\n", "falsy if: guard"),
            ("duplicate_yaml_key", f"on:\n  workflow_dispatch:\npermissions: {{}}\njobs:\n  p:\n    environment: crates-io\n    environment: evil\n    steps:\n      - uses: rust-lang/crates-io-auth-action@{pin}\n", "Duplicate YAML mapping key"),
            ("non_str_perm_val", f"on:\n  workflow_dispatch:\npermissions: {{}}\njobs:\n  p:\n    environment: crates-io\n    permissions:\n      id-token: true\n    steps:\n      - uses: rust-lang/crates-io-auth-action@{pin}\n", "crates publish job allowlist"),
        ):
            t = dict(ok, **{".github/workflows/publish.yml": body})
            got = "\n".join(r["reason"] for r in CS.full_tree_findings(_MemTree(t), set(t), repository="SylphxAI/mcp-kit"))
            self.assertIn(expect, got, label)

        bad_names = dict(ok, **{"sylphx.toml": '[ci]\nstandard = "5-gate"\ncrates_publish_workflows = ["publish.yml", "publish.yml", "../publish.yml", "evil.yml"]\nformal = "none"\nformal_reason = "lib"\n'})
        reasons = "\n".join(r["reason"] for r in CS.full_tree_findings(_MemTree(bad_names), set(bad_names), repository="SylphxAI/mcp-kit"))
        for needle in ("Duplicate entry", "../publish.yml", "'evil.yml' violates"):
            self.assertIn(needle, reasons)

        # YAML date in runs-on must not raise TypeError.
        date_run = dict(ok, **{".github/workflows/publish.yml": good_pub.replace("runs-on: ubuntu-latest", "runs-on: 2026-12-21")})
        self.assertEqual(CS.full_tree_findings(_MemTree(date_run), set(date_run), repository="SylphxAI/mcp-kit"), [])

        # packages: null rejected on broker validator too.
        broker = {
            ".github/workflows/ci.yml": VALID_CI,
            ".github/workflows/publish-sdks.yml": (
                "on:\n  workflow_dispatch:\npermissions: {}\njobs:\n  c:\n"
                "    permissions:\n      packages: null\n      id-token: write\n"
                "    steps:\n      - uses: SylphxAI/.github/.github/actions/broker-write-token@main\n"
            ),
            "sylphx.toml": '[ci]\nstandard = "5-gate"\nbroker_publish_workflows = ["publish-sdks.yml"]\nformal = "none"\nformal_reason = "app"\n',
        }
        got_broker = "\n".join(r["reason"] for r in CS.full_tree_findings(_MemTree(broker), set(broker), repository="SylphxAI/growth"))
        self.assertIn("broker job allowlist", got_broker)


if __name__ == "__main__":
    unittest.main()
