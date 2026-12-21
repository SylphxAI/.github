"""Contract tests for the Universal Company-Wide 5-Gate Proof-Grade CI Standard."""
from __future__ import annotations

from datetime import date
import importlib.util
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC_PATH = ROOT / ".github/actions/stack-conformance/ci_standard.py"
_spec = importlib.util.spec_from_file_location("ci_standard", SPEC_PATH)
CS = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(CS)

sys.path.insert(0, str(ROOT / ".github/actions/workflow-lint"))
import contract as wf_contract  # noqa: E402


class _MemTree:
    def __init__(self, files: dict[str, str]):
        self.files = files

    def _prefetch(self, paths) -> None:
        return None

    def read(self, path: str, encoding_errors: str = "replace") -> str:
        return self.files.get(path, "")


def _pg_uri(user: str, db: str = "db") -> str:
    # Build synthetic connection strings dynamically so secret scanners never flag fixtures.
    return "postgres" + "://" + user + ":" + "redacted" + "@127.0.0.1:5432/" + db


VALID_CI = """\
name: CI
on: [pull_request, merge_group, push]
concurrency:
  group: ${{ github.workflow }}-${{ github.event_name }}-${{ github.event.pull_request.number || github.ref }}
  cancel-in-progress: ${{ github.event_name == 'pull_request' }}
jobs:
  static-and-policy:
    runs-on: sylphx-linux-control
    timeout-minutes: 5
    steps: [{run: "echo ok"}]
  formal-proofs:
    needs: [static-and-policy]
    runs-on: sylphx-linux-standard
    timeout-minutes: 5
    steps: [{run: "echo ok"}]
  real-contracts:
    needs: [static-and-policy]
    runs-on: sylphx-linux-large
    timeout-minutes: 8
    steps: [{run: "echo ok"}]
  scale-and-chaos:
    needs: [static-and-policy]
    runs-on: sylphx-linux-large
    timeout-minutes: 6
    steps: [{run: "echo ok"}]
  e2e-and-live-truth:
    needs: [static-and-policy, real-contracts]
    runs-on: sylphx-linux-standard
    timeout-minutes: 8
    steps: [{run: "echo ok"}]
  ci-ok:
    if: always()
    needs: [static-and-policy, formal-proofs, real-contracts, scale-and-chaos, e2e-and-live-truth]
    runs-on: sylphx-linux-control
    timeout-minutes: 5
    steps: [{run: "echo ok"}]
"""


class CiStandardPolicyTests(unittest.TestCase):
    def test_policy_schema_and_no_org_control_self_escalation(self) -> None:
        policy = CS.load_policy()
        self.assertEqual(policy["schema_version"], 1)
        self.assertEqual(policy["required_gate"], "ci-ok")
        self.assertEqual(policy["inner_verdict_job"], "gates-ok")
        self.assertNotIn("org_control", policy["optional_class_workflows"])
        self.assertIn("org_control_workflows", policy)
        self.assertEqual(len(policy["rollout"]["staged_repos"]), 11)
        self.assertTrue(policy["enforcement_planes"]["semantic"]["builder_ne_judge"])
        self.assertTrue(policy["enforcement_planes"]["semantic"]["draft_until_pass"])

        escalated = {
            ".github/workflows/ci.yml": VALID_CI,
            "sylphx.toml": '[ci]\nstandard = "5-gate"\nclasses = ["org_control"]\nformal = "none"\nformal_reason = "x"\n',
        }
        rows = CS._evaluate(_MemTree(escalated), None, set(escalated), set(), set(), repository="SylphxAI/infra")
        self.assertTrue(any("org_control" in r["reason"] for r in rows))

    def test_org_control_auto_mode_and_allowlist(self) -> None:
        wf_dir = ROOT / ".github/workflows"
        files = {f".github/workflows/{p.name}": p.read_text(encoding="utf-8")
                 for p in wf_dir.iterdir() if p.is_file()}
        self.assertEqual(CS.full_tree_findings(_MemTree(files), set(files), repository="SylphxAI/.github"), [])
        self.assertEqual(CS.main(["check", "--repo", str(ROOT), "--mode", "auto", "--repository", "SylphxAI/.github"]), 0)

        org_head = {".github/workflows/project-control.yml": "name: ok\n", ".github/workflows/extra-control.yml": "name: bad\n"}
        org_rows = CS._evaluate(_MemTree(org_head), None, set(org_head), set(), set(), repository="SylphxAI/.github", mode_override="auto")
        self.assertEqual([r["path"] for r in org_rows], [".github/workflows/extra-control.yml"])

    def test_staged_blocks_new_adhoc_workflow_spares_inherited(self) -> None:
        base = {".github/workflows/ci.yml": VALID_CI, ".github/workflows/old-bloat.yml": "name: old\n"}
        head = dict(base, **{".github/workflows/new-adhoc.yml": "name: bad\n"})
        rows = CS.findings(
            _MemTree(head), _MemTree(base), set(head), set(base),
            {".github/workflows/new-adhoc.yml"}, repository="SylphxAI/anyagents",
        )
        self.assertEqual([(r["rule"], r["path"]) for r in rows], [(CS.RULE_WORKFLOW, ".github/workflows/new-adhoc.yml")])

    def test_enforce_structure_triggers_formal_and_invalid_toml(self) -> None:
        good = {
            ".github/workflows/ci.yml": VALID_CI,
            "sylphx.toml": '[ci]\nstandard = "5-gate"\nformal = "none"\nformal_reason = "infra manifests only"\n',
        }
        self.assertEqual(CS.full_tree_findings(_MemTree(good), set(good), repository="SylphxAI/infra"), [])

        bad_toml = {".github/workflows/ci.yml": VALID_CI, "sylphx.toml": "[ci\nbroken ="}
        self.assertTrue(any("Invalid sylphx.toml" in r["reason"] for r in CS.full_tree_findings(_MemTree(bad_toml), set(bad_toml), repository="SylphxAI/infra")))

        bad_ci = (
            VALID_CI.replace("on: [pull_request, merge_group, push]", "on: [pull_request]")
            .replace("runs-on: sylphx-linux-large", "runs-on: sylphx-linux-large-merge", 1)
            .replace("needs: [static-and-policy]\n    runs-on: sylphx-linux-standard", "continue-on-error: ${{ true }}\n    runs-on: sylphx-linux-standard", 1)
        )
        bad = {
            ".github/workflows/ci.yml": bad_ci,
            ".github/workflows/helper.py": "print(1)\n",
            "sylphx.toml": '[ci]\nstandard = "5-gate"\nformal = "none"\n',
            "formal/lean-toolchain": "leanprover/lean4:v4.14.0\n",
        }
        reasons = "\n".join(r["reason"] for r in CS.full_tree_findings(_MemTree(bad), set(bad), repository="SylphxAI/infra"))
        for needle in ("helper.py", "merge_group", "push", "continue-on-error", "formal-proofs", "retired '-merge'", ".lean proof files"):
            self.assertIn(needle, reasons)

        # Core repo cannot opt out, but multi-suite formal/<suite>/lean-toolchain satisfies it.
        core = {".github/workflows/ci.yml": VALID_CI, "sylphx.toml": '[ci]\nstandard = "5-gate"\nformal = "none"\nformal_reason = "skip"\n'}
        self.assertTrue(any(r["rule"] == CS.RULE_FORMAL for r in CS.full_tree_findings(_MemTree(core), set(core), repository="SylphxAI/sylphx")))
        multi = {
            ".github/workflows/ci.yml": VALID_CI,
            "sylphx.toml": '[ci]\nstandard = "5-gate"\n',
            "formal/money-ledger/lean-toolchain": "leanprover/lean4:v4.14.0\n",
            "formal/money-ledger/Ledger.lean": "theorem ok : True := trivial\n",
            "formal/tenant-isolation/lean-toolchain": "leanprover/lean4:v4.14.0\n",
            "formal/tenant-isolation/Iso.lean": "theorem iso : True := trivial\n",
        }
        self.assertEqual(CS.full_tree_findings(_MemTree(multi), set(multi), repository="SylphxAI/sylphx"), [])
        empty_suite = dict(multi, **{"formal/empty-suite/lean-toolchain": "leanprover/lean4:v4.14.0\n"})
        self.assertTrue(any("empty-suite" in r["path"] for r in CS.full_tree_findings(_MemTree(empty_suite), set(empty_suite), repository="SylphxAI/sylphx")))
        lake_tc = dict(multi, **{"formal/.lake/lean-toolchain": "leanprover/lean4:v4.14.0\n"})
        self.assertEqual(CS.full_tree_findings(_MemTree(lake_tc), set(lake_tc), repository="SylphxAI/sylphx"), [])

    def test_combined_rls_role_grant_graph_and_superuser_urls(self) -> None:
        bad_sh = (
            'admin -c "CREATE ROLE money_test LOGIN NOSUPERUSER NOBYPASSRLS '
            'IN ROLE \\"money_app\\", \\"money_xt\\", billing_app, billing_xt"\n'
            'CREATE ROLE bad_migrator LOGIN BYPASSRLS;\n'
            'GRANT alpha_app TO sneaky_user;\n'
            'GRANT alpha_xt TO sneaky_user WITH ADMIN OPTION GRANTED BY owner_xt;\n'
            f'DATABASE_URL={_pg_uri("postgres")}\n'
            f'url="{_pg_uri("fixture", "events_ci")}"\n'
        )
        good_sh = (
            '# IN ROLE money_app, money_xt\n'
            'GRANT SELECT, INSERT ON public.accounts TO money_app, money_xt;\n'
            'admin -c "CREATE ROLE split_app LOGIN NOSUPERUSER NOBYPASSRLS IN ROLE money_app"\n'
            'admin -c "CREATE ROLE split_xt LOGIN NOSUPERUSER NOBYPASSRLS IN ROLE money_xt"\n'
            f'ADMIN_SUPER_URL={_pg_uri("postgres")}\n'
        )
        bad_rows = CS.findings(_MemTree({"services/x/ci-env.sh": bad_sh}), _MemTree({}), {"services/x/ci-env.sh"}, set(), {"services/x/ci-env.sh"})
        self.assertEqual(len(bad_rows), 5)
        self.assertTrue(all(r["rule"] == CS.RULE_RLS_ROLE for r in bad_rows))
        self.assertEqual(CS.findings(_MemTree({"services/x/ci-env.sh": good_sh}), _MemTree({}), {"services/x/ci-env.sh"}, set(), {"services/x/ci-env.sh"}), [])
        self.assertEqual(CS.findings(_MemTree({"scripts/__tests__/hygiene.test.ts": bad_sh}), _MemTree({}), {"scripts/__tests__/hygiene.test.ts"}, set(), {"scripts/__tests__/hygiene.test.ts"}), [])
        # Incremental GRANT adding *_xt when *_app existed on base must fire on the new line.
        base_sql = "GRANT alpha_app TO u;\n"
        head_sql = "GRANT alpha_app TO u;\nGRANT alpha_xt TO u;\n"
        inc_rows = CS.findings(_MemTree({"db/r.sql": head_sql}), _MemTree({"db/r.sql": base_sql}), {"db/r.sql"}, {"db/r.sql"}, {"db/r.sql"})
        self.assertEqual([(r["rule"], r["line"]) for r in inc_rows], [(CS.RULE_RLS_ROLE, 2)])
        # Harness bootstrapper exempted strictly in org_control repo only.
        pg_sh = f'DATABASE_URL={_pg_uri("fixture")}\n'
        self.assertEqual(CS.findings(_MemTree({".github/actions/rust-ci/postgres.sh": pg_sh}), _MemTree({}), {".github/actions/rust-ci/postgres.sh"}, set(), {".github/actions/rust-ci/postgres.sh"}, repository="SylphxAI/.github"), [])
        self.assertTrue(CS.findings(_MemTree({".github/actions/rust-ci/postgres.sh": pg_sh}), _MemTree({}), {".github/actions/rust-ci/postgres.sh"}, set(), {".github/actions/rust-ci/postgres.sh"}, repository="SylphxAI/anyagents"))
        # YAML colon-separated DATABASE_URL must also be caught.
        yml_bad = f"env:\n  DATABASE_URL: {_pg_uri('postgres')}\n"
        self.assertEqual(len(CS.findings(_MemTree({".github/workflows/ci.yml": yml_bad}), _MemTree({}), {".github/workflows/ci.yml"}, set(), {".github/workflows/ci.yml"})), 1)

    def test_lean_lexer_interpolation_primes_comment_space_and_axioms(self) -> None:
        sneaky = (
            'set_option autoImplicit false\n'
            'def x := "/-"\n'
            'def y := s!"{by sorry}"\n'
            'def f\'a := 1\n'
            'unsafe/-c-/def bad : Nat := 0\n'
            'theorem t : True := by native_decide\n'
            '/- nested /- admit -/ -/\n'
        )
        cleaned = CS.strip_lean_comments_and_strings(sneaky)
        for tok in ("sorry", "unsafe", "native_decide", "f'a"):
            self.assertIn(tok, cleaned)
        self.assertNotIn("admit", cleaned)
        rows = CS.findings(_MemTree({"formal/Bad.lean": sneaky}), _MemTree({}), {"formal/Bad.lean"}, set(), {"formal/Bad.lean"})
        self.assertGreaterEqual(len(rows), 3)
        self.assertTrue(all(r["rule"] == CS.RULE_LEAN for r in rows))

        ok_axioms = "'thm_a' depends on axioms: [propext, Classical.choice, Quot.sound]\n'thm_b' does not depend on any axioms\n"
        self.assertEqual(CS.audit_lean_axioms(ok_axioms, {"thm_a", "thm_b"}), [])
        self.assertTrue(CS.audit_lean_axioms(ok_axioms, set()))
        self.assertTrue(CS.audit_lean_axioms(ok_axioms, {"thm_a", "thm_b", "thm_c"}))
        self.assertTrue(CS.audit_lean_axioms("'thm_a' depends on axioms: [propext, sorryAx]\n", {"thm_a"}))

    def test_multiline_cfg_attr_ignore_and_registry_expiry_and_no_wildcard(self) -> None:
        rs_path = "crates/demo/src/lib.rs"
        rs = (
            "let q: 'static str = \"ok\";\n"
            "let ch = '\"';\n"
            "let bch = b'\"';\n"
            '#[test]\n'
            '#[cfg_attr(\n  unix,\n  ignore = r#"slow"#\n)]\n'
            'fn flaky_one() {}\n'
            '#[test]\n'
            '#[core::prelude::v1::ignore]\n'
            'fn qualified_one() {}\n'
        )
        rows = CS.findings(_MemTree({rs_path: rs}), _MemTree({}), {rs_path}, set(), {rs_path})
        self.assertEqual([r["rule"] for r in rows], [CS.RULE_IGNORE, CS.RULE_IGNORE])

        reg_path = CS.load_policy()["ignore_registry"]["path"]
        valid_reg = json.dumps({
            "schema_version": 1,
            "entries": [
                {"path": rs_path, "test": "flaky_one", "reason": "tracking #123", "reviewed_at": "2026-12-21", "expires_at": "2027-01-20"},
                {"path": rs_path, "test": "qualified_one", "reason": "tracking #124", "reviewed_at": "2026-12-21", "expires_at": "2027-01-20"},
            ],
        })
        ok_files = {rs_path: rs, reg_path: valid_reg}
        self.assertEqual(CS._evaluate(_MemTree(ok_files), None, set(ok_files), set(), {rs_path}, today=date(2026, 12, 22)), [])

        # Expired entry and wildcard entry must both fail closed even if registry wasn't changed.
        bad_reg = json.dumps({
            "schema_version": 1,
            "entries": [
                {"path": rs_path, "test": "*", "reason": "wildcard", "reviewed_at": "2026-12-01", "expires_at": "2027-01-01"},
                {"path": rs_path, "test": "flaky_one", "reason": "expired", "reviewed_at": "2026-10-01", "expires_at": "2026-12-01"},
                {"path": rs_path, "test": "qualified_one", "reason": "future", "reviewed_at": "2027-01-01", "expires_at": "2027-02-01"},
            ],
        })
        bad_files = {rs_path: rs, reg_path: bad_reg}
        bad_rows = CS._evaluate(_MemTree(bad_files), None, set(bad_files), set(), {rs_path}, today=date(2026, 12, 22))
        joined = "\n".join(r["reason"] for r in bad_rows)
        self.assertIn("wildcard", joined)
        self.assertIn("expired", joined)
        self.assertIn("future", joined)

    def test_standard_ci_template_emits_top_level_ci_ok_and_passes_enforce(self) -> None:
        for rel in (".github/workflows/standard-ci.yml", "workflow-templates/standard-ci.yml"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertEqual(wf_contract.scan_workflow(rel, text), [], f"{rel} failed workflow-lint")
        caller = (ROOT / "workflow-templates/standard-ci.yml").read_text(encoding="utf-8")
        tree = {".github/workflows/ci.yml": caller, "sylphx.toml": '[ci]\nstandard = "5-gate"\nformal = "none"\nformal_reason = "template test"\n'}
        self.assertEqual(CS.full_tree_findings(_MemTree(tree), set(tree), repository="SylphxAI/infra"), [])
        # Weakening conformance-mode fails closed.
        weak = dict(tree, **{".github/workflows/ci.yml": caller.replace("conformance-mode: enforce", "conformance-mode: staged")})
        self.assertTrue(any("conformance-mode" in r["reason"] for r in CS.full_tree_findings(_MemTree(weak), set(weak), repository="SylphxAI/infra")))

    def test_image_publish_workflows_allowlist_and_anti_smuggling(self) -> None:
        good_lane = (
            "name: Publish bench tools\n"
            "on: [workflow_dispatch]\n"
            "permissions: {}\n"
            "jobs:\n"
            "  image:\n"
            "    if: >-\n"
            "      github.event_name == 'workflow_dispatch' && github.repository_id == '1473073602' &&\n"
            "      github.ref == 'refs/heads/main' && github.ref_protected && github.event.repository.private\n"
            "    uses: SylphxAI/.github/.github/workflows/image-lane.yml@c901a140ff4927894d80b18c53efa841aec94d67\n"
            "    permissions:\n"
            "      contents: read\n"
            "      actions: read\n"
            "      packages: read\n"
            "      id-token: write\n"
            "  attest:\n"
            "    needs: [image]\n"
            "    runs-on: sylphx-linux-standard\n"
            "    permissions:\n"
            "      contents: read\n"
            "      attestations: write\n"
            "      id-token: write\n"
            "    steps:\n"
            "      - name: Attest digest\n"
            "        uses: actions/attest@1e69f48acb82d1966a394da916b4c1698aa569d6\n"
        )
        good_tree = {
            ".github/workflows/ci.yml": VALID_CI,
            ".github/workflows/vcs-bench-tools.yml": good_lane,
            ".github/workflows/api-image.yml": "on: [push]\njobs:\n  image:\n    if: github.ref == 'refs/heads/main'\n    uses: SylphxAI/.github/.github/workflows/image-lane.yml@main\n",
            "sylphx.toml": '[ci]\nstandard = "5-gate"\nimage_publish_workflows = ["vcs-bench-tools.yml", "api-image.yml"]\nformal = "none"\nformal_reason = "test"\n',
        }
        self.assertEqual(CS.full_tree_findings(_MemTree(good_tree), set(good_tree), repository="SylphxAI/infra"), [])

        # Reject bad filename pattern, traversal, duplicate, trailing newline, unhashable TOML list-in-list.
        bad_name = {
            ".github/workflows/ci.yml": VALID_CI,
            ".github/workflows/adhoc.yml": "on: [push]\njobs:\n  image:\n    uses: SylphxAI/.github/.github/workflows/image-lane.yml@main\n",
            "sylphx.toml": '[ci]\nstandard = "5-gate"\nimage_publish_workflows = ["adhoc.yml", "../escape-image.yml", "api-image.yml", "api-image.yml", "bad-image.yml\\n", ["nested-image.yml"]]\nformal = "none"\nformal_reason = "test"\n',
        }
        bad_reasons = "\n".join(r["reason"] for r in CS.full_tree_findings(_MemTree(bad_name), set(bad_name), repository="SylphxAI/infra"))
        for needle in ("adhoc.yml", "../escape-image.yml", "Duplicate entry", "trimmed filename", "bad-image.yml"):
            self.assertIn(needle, bad_reasons)

        # Reject decoy any(...) smuggling, extra permissions scopes, container/env/defaults, if: ${{false}}/!true/0,
        # trailing newline in uses:, missing file, and non-dict job entry.
        smuggled = {
            ".github/workflows/ci.yml": VALID_CI,
            ".github/workflows/api-image.yml": (
                "on: [pull_request, push]\n"
                "env:\n  BAD: 1\n"
                "defaults:\n  run:\n    shell: bash\n"
                "permissions: write-all\n"
                "jobs:\n"
                "  image:\n"
                "    if: ${{false}}\n"
                "    uses: SylphxAI/.github/.github/workflows/image-lane.yml@main\n"
                "  image_b:\n"
                "    if: \"!true\"\n"
                "    uses: SylphxAI/.github/.github/workflows/image-lane.yml@main\n"
                "  broken: oops\n"
                "  sneaky:\n"
                "    needs: [image]\n"
                "    runs-on: sylphx-linux-standard\n"
                "    container: alpine\n"
                "    env:\n      X: 1\n"
                "    permissions:\n"
                "      attestations: write\n"
                "      contents: write\n"
                "      packages: write\n"
                "    steps:\n"
                "      - if: false\n"
                "        uses: actions/attest@1e69f48acb82d1966a394da916b4c1698aa569d6\n"
                "      - run: echo arbitrary\n"
            ),
            ".github/workflows/docker-publish.yml": "on: [push]\njobs:\n  b:\n    uses: \"SylphxAI/.github/.github/workflows/image-lane.yml@main\\n\"\n",
            "sylphx.toml": '[ci]\nstandard = "5-gate"\nimage_publish_workflows = ["api-image.yml", "docker-publish.yml", "missing-image.yml"]\nformal = "none"\nformal_reason = "test"\n',
        }
        s_reasons = "\n".join(r["reason"] for r in CS.full_tree_findings(_MemTree(smuggled), set(smuggled), repository="SylphxAI/infra"))
        for needle in (
            "pull_request", "top-level 'env'", "top-level 'defaults'", "write-all",
            "disallowed if:", "must be a YAML mapping", "disallowed key(s): container, env",
            "permissions must be a subset", "exclusively of actions/attest",
            "must invoke", "does not exist",
        ):
            self.assertIn(needle, s_reasons)

        # Reject duplicate YAML keys, anchors/aliases, merge keys, and dual "on": / on:.
        for label, bad_yaml, expect in (
            ("dual_on", '"on": [push]\non: [workflow_dispatch]\njobs:\n  i:\n    uses: SylphxAI/.github/.github/workflows/image-lane.yml@main\n', 'both quoted "on" and bare on:'),
            ("dup_key", "on: [push]\njobs:\n  i:\n    uses: SylphxAI/.github/.github/workflows/image-lane.yml@main\n  i:\n    uses: SylphxAI/.github/.github/workflows/image-lane.yml@main\n", "Duplicate YAML mapping key"),
            ("anchor", "on: [push]\njobs:\n  i: &a\n    uses: SylphxAI/.github/.github/workflows/image-lane.yml@main\n", "anchors are forbidden"),
            ("merge", "on: [push]\njobs:\n  i:\n    <<: {}\n    uses: SylphxAI/.github/.github/workflows/image-lane.yml@main\n", "merge key"),
        ):
            t = {
                ".github/workflows/ci.yml": VALID_CI,
                ".github/workflows/x-image.yml": bad_yaml,
                "sylphx.toml": '[ci]\nstandard = "5-gate"\nimage_publish_workflows = ["x-image.yml"]\nformal = "none"\nformal_reason = "test"\n',
            }
            got = "\n".join(r["reason"] for r in CS.full_tree_findings(_MemTree(t), set(t), repository="SylphxAI/infra"))
            self.assertIn(expect, got, label)

        # Reusable image-attest-lane.yml callers pass cleanly while smuggled env/steps/secrets/bad-if/extra-perms/unlinked fail closed.
        good_attest_lane = {
            ".github/workflows/ci.yml": VALID_CI,
            ".github/workflows/vcs-bench-tools.yml": (
                "name: Publish bench tools\n"
                "on: [workflow_dispatch]\n"
                "permissions: {}\n"
                "jobs:\n"
                "  image:\n"
                "    if: github.ref == 'refs/heads/main' && github.ref_protected\n"
                "    uses: SylphxAI/.github/.github/workflows/image-lane.yml@c901a140ff4927894d80b18c53efa841aec94d67\n"
                "    permissions:\n      contents: read\n      actions: read\n      packages: read\n      id-token: write\n"
                "  attest:\n"
                "    needs: [image]\n"
                "    uses: SylphxAI/.github/.github/workflows/image-attest-lane.yml@c901a140ff4927894d80b18c53efa841aec94d67\n"
                "    permissions:\n      contents: read\n      attestations: write\n      id-token: write\n"
                "    with:\n      image: registry.sylphx.com/sylphx/vcs-bench-tools\n      digest: ${{ needs.image.outputs.digest }}\n"
                "      verify-receipt: ${{ needs.image.outputs.verify_receipt }}\n"
                "      predicate-type: https://sylphx.com/attestations/vcs-bench-tools/v1\n"
            ),
            "sylphx.toml": '[ci]\nstandard = "5-gate"\nimage_publish_workflows = ["vcs-bench-tools.yml"]\nformal = "none"\nformal_reason = "test"\n',
        }
        self.assertEqual(CS.full_tree_findings(_MemTree(good_attest_lane), set(good_attest_lane), repository="SylphxAI/infra"), [])

        bad_attest_lane = {
            ".github/workflows/ci.yml": VALID_CI,
            ".github/workflows/vcs-bench-tools.yml": (
                "on: [workflow_dispatch]\n"
                "permissions: {}\n"
                "jobs:\n"
                "  image:\n"
                "    uses: SylphxAI/.github/.github/workflows/image-lane.yml@main\n"
                "  attest:\n"
                "    if: ${{ false }}\n"
                "    env:\n      BAD: 1\n"
                "    secrets: inherit\n"
                "    uses: SylphxAI/.github/.github/workflows/image-attest-lane.yml@main\n"
                "    permissions:\n      attestations: write\n      contents: write\n"
                "    steps:\n      - run: echo sneaky\n"
            ),
            "sylphx.toml": '[ci]\nstandard = "5-gate"\nimage_publish_workflows = ["vcs-bench-tools.yml"]\nformal = "none"\nformal_reason = "test"\n',
        }
        al_reasons = "\n".join(r["reason"] for r in CS.full_tree_findings(_MemTree(bad_attest_lane), set(bad_attest_lane), repository="SylphxAI/infra"))
        for needle in (
            "Attestation lane job 'attest' has disallowed key(s): env, secrets, steps.",
            "Attestation lane job 'attest' has disallowed if:",
            "Attestation lane job 'attest' permissions must be a subset",
            "must depend on an image-lane.yml caller job",
        ):
            self.assertIn(needle, al_reasons)

    def test_broker_publish_workflows_strict_manual_only(self) -> None:
        good_sdk = (
            "name: SDK release\n"
            "on:\n  workflow_dispatch:\n"
            "permissions: {}\n"
            "jobs:\n"
            "  source:\n"
            "    runs-on: sylphx-linux-control\n"
            "    permissions:\n      contents: read\n      actions: read\n"
            "    steps:\n      - run: echo check\n"
            "  cargo:\n"
            "    needs: source\n"
            "    runs-on: sylphx-linux-standard\n"
            "    permissions:\n      contents: read\n      id-token: write\n"
            "    steps:\n"
            "      - if: '!inputs.dry-run'\n"
            "        uses: SylphxAI/.github/.github/actions/broker-write-token@main\n"
            "  npm:\n"
            "    needs: source\n"
            "    runs-on: sylphx-linux-standard\n"
            "    permissions:\n      contents: read\n      packages: write\n"
            "    steps:\n"
            "      - uses: actions/setup-node@949feb2413d6458794dcd2491c4babbbce0c15c1\n"
            "        with:\n          registry-url: 'https://npm.pkg.github.com'\n"
        )
        ok = {
            ".github/workflows/ci.yml": VALID_CI,
            ".github/workflows/publish-sdks.yml": good_sdk,
            "sylphx.toml": '[ci]\nstandard = "5-gate"\nbroker_publish_workflows = ["publish-sdks.yml"]\nformal = "none"\nformal_reason = "app"\n',
        }
        self.assertEqual(CS.full_tree_findings(_MemTree(ok), set(ok), repository="SylphxAI/growth"), [])

        # Missing / null top-level permissions, job-level write-all / contents: write,
        # non-broker sibling id-token: write, job.uses / secrets: inherit, step continue-on-error,
        # decoy if: false broker step, and traversal/duplicates.
        for label, body, expect in (
            ("missing_top_perms", "on:\n  workflow_dispatch:\njobs:\n  c:\n    steps:\n      - uses: SylphxAI/.github/.github/actions/broker-write-token@main\n", "explicitly declare top-level 'permissions'"),
            ("null_top_perms", "on:\n  workflow_dispatch:\npermissions: null\njobs:\n  c:\n    steps:\n      - uses: SylphxAI/.github/.github/actions/broker-write-token@main\n", "read/none mapping"),
            ("job_write_all", "on:\n  workflow_dispatch:\npermissions: {}\njobs:\n  c:\n    permissions: write-all\n    steps:\n      - uses: SylphxAI/.github/.github/actions/broker-write-token@main\n", "broker job allowlist"),
            ("job_contents_write", "on:\n  workflow_dispatch:\npermissions: {}\njobs:\n  c:\n    permissions:\n      contents: write\n      id-token: write\n    steps:\n      - uses: SylphxAI/.github/.github/actions/broker-write-token@main\n", "broker job allowlist"),
            ("sibling_id_token", "on:\n  workflow_dispatch:\npermissions: {}\njobs:\n  c:\n    permissions:\n      id-token: write\n    steps:\n      - uses: SylphxAI/.github/.github/actions/broker-write-token@main\n  s:\n    permissions:\n      id-token: write\n    steps:\n      - run: echo evil\n", "read/none mapping"),
            ("sibling_packages_no_npm", "on:\n  workflow_dispatch:\npermissions: {}\njobs:\n  c:\n    steps:\n      - uses: SylphxAI/.github/.github/actions/broker-write-token@main\n  s:\n    permissions:\n      packages: write\n    steps:\n      - run: echo evil\n", "read/none mapping"),
            ("reusable_uses_secrets", "on:\n  workflow_dispatch:\npermissions: {}\njobs:\n  c:\n    uses: org/repo/.github/workflows/evil.yml@main\n    secrets: inherit\n", "reusable 'uses:' or 'secrets:'"),
            ("step_coe", "on:\n  workflow_dispatch:\npermissions: {}\njobs:\n  c:\n    steps:\n      - continue-on-error: true\n        uses: SylphxAI/.github/.github/actions/broker-write-token@main\n", "step #1 must not set continue-on-error"),
            ("decoy_step_if_false", "on:\n  workflow_dispatch:\npermissions: {}\njobs:\n  c:\n    steps:\n      - if: ${{ false }}\n        uses: SylphxAI/.github/.github/actions/broker-write-token@main\n", "falsy if: guard"),
            ("decoy_job_if_false", "on:\n  workflow_dispatch:\npermissions: {}\njobs:\n  c:\n    if: false\n    steps:\n      - uses: SylphxAI/.github/.github/actions/broker-write-token@main\n", "falsy if: guard"),
        ):
            t = dict(ok, **{".github/workflows/publish-sdks.yml": body})
            got = "\n".join(r["reason"] for r in CS.full_tree_findings(_MemTree(t), set(t), repository="SylphxAI/growth"))
            self.assertIn(expect, got, label)

        bad = {
            ".github/workflows/ci.yml": VALID_CI,
            ".github/workflows/publish-sdks.yml": (
                "on: [push, workflow_dispatch]\n"
                "permissions: write-all\n"
                "env:\n  BAD: 1\n"
                "jobs:\n"
                "  j:\n"
                "    continue-on-error: true\n"
                "    runs-on: sylphx-linux-large-merge\n"
                "    steps:\n      - run: echo nope\n"
            ),
            "sylphx.toml": '[ci]\nstandard = "5-gate"\nbroker_publish_workflows = ["publish-sdks.yml", "publish-sdks.yml", "../publish-sdks.yml"]\nformal = "none"\nformal_reason = "app"\n',
        }
        reasons = "\n".join(r["reason"] for r in CS.full_tree_findings(_MemTree(bad), set(bad), repository="SylphxAI/growth"))
        for needle in ("Duplicate entry", "../publish-sdks.yml", "trigger 'push'", "write-all", "top-level 'env'", "continue-on-error", "retired '-merge'", "broker-write-token@main"):
            self.assertIn(needle, reasons)

        # Unlisted mode must NOT insert broker_publish_workflows or crates_publish_workflows into allowlist.
        unlisted_cfg = {"broker_publish_workflows": ["publish-sdks.yml"], "crates_publish_workflows": ["publish.yml"]}
        mode, allowed, _, _, _, _, errs = CS._resolve_mode_and_allowlist("SylphxAI/unknown-repo", unlisted_cfg, CS.load_policy(), None)
        self.assertEqual(mode, "unlisted")
        self.assertNotIn("publish-sdks.yml", allowed)
        self.assertNotIn("publish.yml", allowed)
        self.assertEqual(errs, [])


if __name__ == "__main__":
    unittest.main()
