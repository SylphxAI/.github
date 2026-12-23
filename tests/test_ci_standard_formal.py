"""Tests for the two-stage formal = lean4 Cedar differential bridge standard."""
from __future__ import annotations

import unittest

from tests.test_ci_standard import CS, VALID_CI, _MemTree


def _lean_tree(toml_extra: str = "", extra_files: dict[str, str] | None = None) -> dict[str, str]:
    files = {
        ".github/workflows/ci.yml": VALID_CI,
        "sylphx.toml": f'[ci]\nstandard = "5-gate"\nformal = "lean4"\n{toml_extra}',
        "formal/kernel/lean-toolchain": "leanprover/lean4:v4.37.1\n",
        "formal/kernel/Spec.lean": "theorem ok : True := trivial\n",
        "formal/kernel/Main.lean": "def main : IO Unit := pure ()\n",
        "formal/other/Main.lean": "def main : IO Unit := pure ()\n",
        "crates/engine/tests/diff_oracle.rs": "#[test]\nfn oracle_matches() {}\n",
    }
    if extra_files:
        files.update(extra_files)
    return files


class FormalDifferentialStandardTests(unittest.TestCase):
    def test_policy_encodes_two_stage_lean4_and_test_pruning_rule(self) -> None:
        policy = CS.load_policy()
        self.assertEqual(policy["schema_version"], 1)
        fp = policy["gates"]["formal-proofs"]
        self.assertEqual(fp["allowed_axioms"], ["propext", "Classical.choice", "Quot.sound"])
        self.assertEqual(fp["max_sorry"], 0)

        stage_a = fp["stages"]["stage_a_proof"]
        self.assertEqual(stage_a["verify_scripts"], ["formal/verify.sh", "formal/*/verify.sh"])
        self.assertEqual(stage_a["allowed_axioms"], fp["allowed_axioms"])
        self.assertIn("reject_formal_and_dot_lake_symlinks_before_skip", stage_a["verify_sh_hardening"])
        for item in ("reject_string_interpolation_during_lexing_before_string_stripping",
                     "ban_init_io_dbg_trace_opaque_and_meta_keywords_in_spec_modules",
                     "io_allowed_only_in_stage_b_oracle_main_entrypoint"):
            self.assertIn(item, stage_a["verify_sh_hardening"])
        self.assertIn("exact_1_to_1_unique_print_axioms_match", stage_a["verify_sh_hardening"])

        stage_b = fp["stages"]["stage_b_differential_oracle"]
        self.assertGreaterEqual(stage_b["min_seeded_cases"], 10000)
        self.assertTrue(stage_b["mutation_kill_required"])
        self.assertEqual(stage_b["cargo_feature_gate"], 'required-features = ["lean-oracle"]')
        self.assertTrue(stage_b["fail_closed_if_oracle_missing"])
        self.assertFalse(stage_b["allow_silent_skip_when_oracle_missing"])
        self.assertTrue(stage_b["invoked_from_verify_sh"])
        self.assertTrue(stage_b["verify_sh_builds_oracle_before_harness"])
        self.assertEqual(stage_b["manifest_fields"], ["formal_oracle", "formal_differential_test"])

        stage_c = fp["stages"]["stage_c_whitebox_rust"]
        self.assertEqual(stage_c["primary_tool"], "kani")
        self.assertEqual(stage_c["proof_attribute"], "#[kani::proof]")
        self.assertEqual(stage_c["required_crate_domains"], ["money", "auth", "custody", "core_state_machines"])
        self.assertTrue(stage_c["fail_closed_if_tool_missing"])
        self.assertFalse(stage_c["allow_silent_skip"])
        self.assertTrue(stage_c["mutation_kill_required"])
        self.assertEqual(stage_c["extraction_track"]["tools"], ["charon", "aeneas"])
        self.assertEqual(stage_c["manifest_fields"], ["formal_kani"])

        pruning = fp["test_pruning_rule"]
        self.assertTrue(pruning["prune_redundant_combinatorial_unit_tests_when_oracle_covered"])
        self.assertEqual(pruning["keep_readable_examples_range"], [3, 5])
        for kind in ("real_postgres", "k8s_or_cluster", "dst_chaos", "black_box_e2e"):
            self.assertIn(kind, pruning["keep_all_boundary_tests"])

    def test_backward_compatible_without_bridge_fields(self) -> None:
        lean_only = _lean_tree()
        self.assertEqual(CS.full_tree_findings(_MemTree(lean_only), set(lean_only), repository="SylphxAI/anyagents"), [])
        none_ok = {
            ".github/workflows/ci.yml": VALID_CI,
            "sylphx.toml": '[ci]\nstandard = "5-gate"\nformal = "none"\nformal_reason = "docs only"\n',
        }
        self.assertEqual(CS.full_tree_findings(_MemTree(none_ok), set(none_ok), repository="SylphxAI/infra"), [])

    def test_valid_stage_b_bridge_passes_enforce_and_staged(self) -> None:
        bridge = (
            'formal_oracle = "formal/kernel/Main.lean"\n'
            'formal_differential_test = "crates/engine/tests/diff_oracle.rs"\n'
        )
        tree = _lean_tree(bridge)
        self.assertEqual(CS.full_tree_findings(_MemTree(tree), set(tree), repository="SylphxAI/anyagents"), [])
        staged_rows = CS._evaluate(
            _MemTree(tree), None, set(tree), set(), set(),
            repository="SylphxAI/anyagents", mode_override="staged",
        )
        self.assertEqual(staged_rows, [])

    def test_stage_b_bridge_negative_matrix_fails_closed(self) -> None:
        cases = [
            ("only_oracle", 'formal_oracle = "formal/kernel/Main.lean"\n', "both [ci] formal_oracle and formal_differential_test"),
            ("only_diff", 'formal_differential_test = "crates/engine/tests/diff_oracle.rs"\n', "both [ci] formal_oracle and formal_differential_test"),
            ("formal_none_with_bridge", 'formal_oracle = "formal/kernel/Main.lean"\nformal_differential_test = "crates/engine/tests/diff_oracle.rs"\n', "when [ci] formal = \"none\""),
            ("oracle_non_str", 'formal_oracle = true\nformal_differential_test = "crates/engine/tests/diff_oracle.rs"\n', "non-empty repo-relative path"),
            ("oracle_leading_slash", 'formal_oracle = "/formal/kernel/Main.lean"\nformal_differential_test = "crates/engine/tests/diff_oracle.rs"\n', "non-empty repo-relative path"),
            ("oracle_padded", 'formal_oracle = " formal/kernel/Main.lean "\nformal_differential_test = "crates/engine/tests/diff_oracle.rs"\n', "non-empty repo-relative path"),
            ("oracle_backslash", 'formal_oracle = "formal\\\\kernel\\\\Main.lean"\nformal_differential_test = "crates/engine/tests/diff_oracle.rs"\n', "non-empty repo-relative path"),
            ("oracle_traversal", 'formal_oracle = "formal/../formal/kernel/Main.lean"\nformal_differential_test = "crates/engine/tests/diff_oracle.rs"\n', "normalized without '.' or '..'"),
            ("oracle_double_slash", 'formal_oracle = "formal//kernel/Main.lean"\nformal_differential_test = "crates/engine/tests/diff_oracle.rs"\n', "normalized without '.' or '..'"),
            ("oracle_outside_formal", 'formal_oracle = "crates/engine/tests/diff_oracle.rs"\nformal_differential_test = "crates/engine/tests/diff_oracle.rs"\n', "must live under formal/"),
            ("oracle_inside_lake", 'formal_oracle = "formal/kernel/.lake/Main.lean"\nformal_differential_test = "crates/engine/tests/diff_oracle.rs"\n', "excluding .lake/"),
            ("oracle_dot", 'formal_oracle = "."\nformal_differential_test = "crates/engine/tests/diff_oracle.rs"\n', "normalized without '.' or '..'"),
            ("diff_dot", 'formal_oracle = "formal/kernel/Main.lean"\nformal_differential_test = "."\n', "normalized without '.' or '..'"),
            ("oracle_leading_dot_slash", 'formal_oracle = "./formal/kernel/Main.lean"\nformal_differential_test = "crates/engine/tests/diff_oracle.rs"\n', "normalized without '.' or '..'"),
            ("oracle_outside_suite", 'formal_oracle = "formal/other/Main.lean"\nformal_differential_test = "crates/engine/tests/diff_oracle.rs"\n', "inside a formal suite with its own lean-toolchain"),
            ("diff_inside_formal", 'formal_oracle = "formal/kernel/Main.lean"\nformal_differential_test = "formal/kernel/Spec.lean"\n', "outside formal/"),
            ("missing_oracle_file", 'formal_oracle = "formal/kernel/Missing.lean"\nformal_differential_test = "crates/engine/tests/diff_oracle.rs"\n', "does not exist"),
            ("missing_diff_file", 'formal_oracle = "formal/kernel/Main.lean"\nformal_differential_test = "crates/engine/tests/missing.rs"\n', "does not exist"),
        ]
        for label, extra, needle in cases:
            if label == "formal_none_with_bridge":
                files = {
                    ".github/workflows/ci.yml": VALID_CI,
                    "sylphx.toml": f'[ci]\nstandard = "5-gate"\nformal = "none"\nformal_reason = "x"\n{extra}',
                }
                repo = "SylphxAI/infra"
            else:
                files = _lean_tree(extra)
                repo = "SylphxAI/anyagents"
            rows = CS.full_tree_findings(_MemTree(files), set(files), repository=repo)
            reasons = "\n".join(r["reason"] for r in rows)
            self.assertTrue(any(r["rule"] == CS.RULE_FORMAL and needle in r["reason"] for r in rows), (label, reasons))

        # Staged repo opting into broken bridge must also fail closed.
        bad_staged = _lean_tree('formal_oracle = "formal/kernel/Main.lean"\n')
        bad_staged.pop("formal/kernel/lean-toolchain")
        rows = CS._evaluate(
            _MemTree(bad_staged), None, set(bad_staged), set(), set(),
            repository="SylphxAI/anyagents", mode_override="staged",
        )
        joined = "\n".join(r["reason"] for r in rows)
        self.assertIn("both [ci] formal_oracle and formal_differential_test", joined)
        self.assertIn("lean-toolchain", joined)

    def test_stage_c_kani_opt_in_and_negative_matrix(self) -> None:
        kani_file = "crates/engine/src/kani_proofs.rs"
        tree = _lean_tree(f'formal_kani = "{kani_file}"\n', {kani_file: "#[kani::proof]\nfn p() {}\n"})
        self.assertEqual(CS.full_tree_findings(_MemTree(tree), set(tree), repository="SylphxAI/anyagents"), [])
        self.assertEqual(CS._evaluate(_MemTree(tree), None, set(tree), set(), set(), repository="SylphxAI/anyagents", mode_override="staged"), [])

        cases = [
            ("kani_none", f'formal_kani = "{kani_file}"\n', 'when [ci] formal = "none"'),
            ("kani_non_str", "formal_kani = 123\n", "non-empty repo-relative path"),
            ("kani_dot", 'formal_kani = "."\n', "normalized without '.' or '..'"),
            ("kani_traversal", f'formal_kani = "crates/../{kani_file}"\n', "normalized without '.' or '..'"),
            ("kani_leading_slash", f'formal_kani = "/{kani_file}"\n', "non-empty repo-relative path"),
            ("kani_inside_formal", 'formal_kani = "formal/kernel/Spec.lean"\n', "Rust .rs harness outside formal/"),
            ("kani_not_rs", 'formal_kani = "sylphx.toml"\n', "Rust .rs harness outside formal/"),
            ("kani_missing", 'formal_kani = "crates/engine/src/missing_kani.rs"\n', "does not exist"),
        ]
        for label, extra, needle in cases:
            if label == "kani_none":
                files = {".github/workflows/ci.yml": VALID_CI, "sylphx.toml": f'[ci]\nstandard = "5-gate"\nformal = "none"\nformal_reason = "x"\n{extra}'}
                repo = "SylphxAI/infra"
            else:
                files = _lean_tree(extra, {kani_file: "#[kani::proof]\nfn p() {}\n"})
                repo = "SylphxAI/anyagents"
            rows = CS.full_tree_findings(_MemTree(files), set(files), repository=repo)
            self.assertTrue(any(r["rule"] == CS.RULE_FORMAL and needle in r["reason"] for r in rows), (label, rows))

        # Staged opt-in with broken formal_kani must fail closed.
        bad_staged = _lean_tree('formal_kani = "crates/engine/src/missing_kani.rs"\n')
        rows = CS._evaluate(_MemTree(bad_staged), None, set(bad_staged), set(), set(), repository="SylphxAI/anyagents", mode_override="staged")
        self.assertTrue(any(r["rule"] == CS.RULE_FORMAL and "does not exist" in r["reason"] for r in rows), rows)


def production_manifest_fixture(*, staged=False):
    files = _lean_tree('formal_oracle = "formal/kernel/Main.lean"\n'
                      'formal_differential_test = "crates/engine/tests/diff_oracle.rs"\n'
                      'formal_kani = "src/kani.rs"\n', {"src/kani.rs": ""})
    if staged:
        files.pop(".github/workflows/ci.yml")
        files["sylphx.toml"] = files["sylphx.toml"].replace('standard = "5-gate"', "")
    return files


class ProductionProofFloor(unittest.TestCase):
    def test_no_manifest_downgrade(self):
        fields = ['formal_oracle = "formal/kernel/Main.lean"',
                  'formal_differential_test = "crates/engine/tests/diff_oracle.rs"',
                  'formal_kani = "src/kani.rs"']
        tree = _lean_tree("\n".join(fields), {"src/kani.rs": ""})
        repos = CS.load_policy()["rollout"]["production_proof_repos"]
        self.assertEqual(len(set(repos)), 10)
        for repo in repos:
            for mode in ("enforce", "staged"):
                def check(files):
                    return CS._evaluate(_MemTree(files), None, set(files), set(), set(),
                                        repository=repo.lower(), mode_override=mode)
                with self.subTest(repository=repo, mode=mode):
                    self.assertEqual(check(tree), [])
                    for field in fields + ['formal = "lean4"']:
                        bad = dict(tree)
                        bad["sylphx.toml"] = bad["sylphx.toml"].replace(field, "")
                        self.assertTrue(check(bad))
                    for path in ("sylphx.toml", "src/kani.rs", "formal/kernel/Main.lean",
                                 "crates/engine/tests/diff_oracle.rs"):
                        self.assertTrue(check({k: v for k, v in tree.items() if k != path}))


if __name__ == "__main__":
    unittest.main()
