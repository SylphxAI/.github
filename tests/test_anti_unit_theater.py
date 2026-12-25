"""Contract tests for the 90/10 anti-unit-test-theater gate."""
from __future__ import annotations

import importlib.util
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
ACTION = ROOT / ".github" / "actions" / "stack-conformance"
if str(ACTION) not in sys.path:
    sys.path.insert(0, str(ACTION))

_SPEC = importlib.util.spec_from_file_location("anti_unit_theater", ACTION / "anti_unit_theater.py")
aut = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(aut)

_SC_SPEC = importlib.util.spec_from_file_location("stack_conformance_aut", ACTION / "stack_conformance.py")
sc = importlib.util.module_from_spec(_SC_SPEC)
_SC_SPEC.loader.exec_module(sc)


class _MemTree:
    def __init__(self, files: dict[str, str]):
        self._inner = sc.DictTree(files)

    def entries(self):
        return self._inner.entries()

    def read(self, path: str) -> str | None:
        return self._inner.read(path)

    def _prefetch(self, paths):
        return None


def _run(base_files: dict[str, str], head_files: dict[str, str], changed: dict[str, set[int]] | None = None):
    if changed is None:
        changed = {
            p: set(range(1, len(text.splitlines()) + 1))
            for p, text in head_files.items()
            if base_files.get(p) != text
        }
    return aut.findings(_MemTree(head_files), _MemTree(base_files), changed, sc.regular_paths, sc.skipped)


class AntiUnitTheaterTests(unittest.TestCase):
    def test_blocks_net_new_mock_test_files_across_languages(self):
        cases = [
            ("apps/web/src/auth.test.ts", "vi.mock('./session', () => ({ ok: true }));\n"),
            ("apps/web/src/pay.test.ts", "jest.mock('./stripe');\n"),
            ("apps/web/src/api.test.ts", "mock.module('./db', () => ({}));\n"),
            ("apps/web/src/util.spec.js", "sinon.stub(client, 'fetch');\n"),
            ("services/py/tests/test_worker.py", "from unittest.mock import patch\n@patch('worker.call')\ndef test_x(m): pass\n"),
            ("services/py/tests/test_job.py", "import unittest.mock\ndef test_x(): unittest.mock.patch('a.b')\n"),
            ("services/py/tests/test_cfg.py", "def test_x():\n    x = MagicMock()\n"),
            ("crates/svc/tests/svc_tests.rs", "#[mockall::automock]\ntrait Store {}\n"),
            ("crates/svc/tests/other_test.rs", "mockall::mock! { pub Db {} }\n"),
        ]
        for path, body in cases:
            with self.subTest(path=path):
                hits = _run({}, {path: body})
                self.assertEqual([h["rule"] for h in hits], [aut.RULE_MOCK_TEST], hits)

    def test_allows_mock_replacement_rename_and_wire_contract_paths(self):
        # 1-for-1 replacement / rename
        hits = _run(
            {"apps/web/src/old.test.ts": "vi.mock('./a');\n"},
            {"apps/web/src/new.test.ts": "vi.mock('./b');\n"},
        )
        self.assertEqual(hits, [])
        # Consolidation (2 deleted -> 1 added)
        hits = _run(
            {"a.test.ts": "vi.mock('./a');\n", "b.test.ts": "jest.mock('./b');\n"},
            {"merged.test.ts": "vi.mock('./a');\n"},
        )
        self.assertEqual(hits, [])
        # Explicit RFC / vendor wire-replay contract paths
        for path in [
            "tests/contracts/stripe_webhook.test.ts",
            "services/api/tests/contracts/oauth.test.py",
            "fixtures/vendor_wire.test.ts",
            "apps/web/src/rfc_wire.test.ts",
        ]:
            with self.subTest(path=path):
                self.assertEqual(_run({}, {path: "vi.mock('./wire');\nfrom unittest.mock import MagicMock\n"}), [])

    def test_allows_comments_python_strings_and_real_l1_to_l5_tests(self):
        hits = _run({}, {
            "tests/test_meta.py": "MSG = \"unittest.mock.patch('x')\"\n# MagicMock()\ndef test_real():\n    assert 1 + 1 == 2\n",
            "crates/core/tests/vopr_chaos.rs": "// never use mockall::automock\n#[test]\nfn chaos_seed() {}\n",
            "apps/web/tests/e2e/checkout.spec.ts": "// avoid vi.mock() in E2E\nexport const ok = true;\n",
            "formal/Invariants.lean": "theorem safe : True := trivial\n",
            "crates/core/tests/pg18_contract.rs": "#[test]\nfn real_pg18_rls() {}\n",
        })
        self.assertEqual(hits, [])

    def test_unit_test_bloat_ratchet_and_same_pr_deletion(self):
        hits = _run({}, {"apps/web/tests/unit/calc.test.ts": "export const x = 1;\n"})
        self.assertEqual([h["rule"] for h in hits], [aut.RULE_UNIT_BLOAT])

        hits = _run({}, {"apps/web/src/calc.unit.test.ts": "export const x = 1;\n"})
        self.assertEqual([h["rule"] for h in hits], [aut.RULE_UNIT_BLOAT])

        # Replacing 1 legacy unit test file with 1 passes (net 0)
        hits = _run(
            {"apps/web/tests/unit/old.test.ts": "export const a = 1;\n"},
            {"apps/web/tests/unit/new.test.ts": "export const b = 2;\n"},
        )
        self.assertEqual(hits, [])

        # Existing inherited unit test edits do not fail
        hits = _run(
            {"apps/web/tests/unit/legacy.test.ts": "export const a = 1;\n"},
            {"apps/web/tests/unit/legacy.test.ts": "export const a = 2;\n"},
        )
        self.assertEqual(hits, [])

    def test_snapshot_mirror_ratchet_and_removal_offset(self):
        hits = _run(
            {"apps/web/src/view.test.ts": "expect(a).toBe(1);\n"},
            {"apps/web/src/view.test.ts": "expect(a).toBe(1);\nexpect(b).toMatchSnapshot();\n"},
            {"apps/web/src/view.test.ts": {2}},
        )
        self.assertEqual([h["rule"] for h in hits], [aut.RULE_UNIT_BLOAT])

        hits = _run(
            {"apps/web/src/view.test.ts": "expect(a).toMatchInlineSnapshot();\n"},
            {"apps/web/src/view.test.ts": "expect(a).toMatchInlineSnapshot();\nexpect(b).toMatchInlineSnapshot();\n"},
            {"apps/web/src/view.test.ts": {2}},
        )
        self.assertEqual([h["rule"] for h in hits], [aut.RULE_UNIT_BLOAT])

        # Removing 2 snapshots while adding 1 passes (net -1)
        hits = _run(
            {"apps/web/src/old.test.ts": "expect(a).toMatchSnapshot();\nexpect(b).toMatchSnapshot();\n"},
            {"apps/web/src/new.test.ts": "expect(c).toMatchSnapshot();\n"},
        )
        self.assertEqual(hits, [])

        # Inherited unchanged snapshot in same file passes
        hits = _run(
            {"apps/web/src/view.test.ts": "expect(a).toMatchSnapshot();\nexpect(b).toBe(1);\n"},
            {"apps/web/src/view.test.ts": "expect(a).toMatchSnapshot();\nexpect(b).toBe(2);\n"},
            {"apps/web/src/view.test.ts": {2}},
        )
        self.assertEqual(hits, [])

    def test_blocks_trivial_gate_commands_and_allows_real_ones(self):
        bad_ci = (
            "jobs:\n"
            "  ci:\n"
            "    uses: SylphxAI/.github/.github/workflows/standard-ci.yml@main\n"
            "    with:\n"
            "      contracts-cmd: \"echo ok\"\n"
            "      chaos-cmd: |\n"
            "        set -euo pipefail\n"
            "        echo 'TODO chaos'\n"
            "        exit 0\n"
            "      e2e-cmd: \":; true\"\n"
        )
        hits = _run({}, {".github/workflows/ci.yml": bad_ci})
        self.assertEqual([h["rule"] for h in hits], [aut.RULE_TRIVIAL_GATE] * 3, hits)

        good_ci = (
            "jobs:\n"
            "  ci:\n"
            "    uses: SylphxAI/.github/.github/workflows/standard-ci.yml@main\n"
            "    with:\n"
            "      contracts-cmd: \"echo running && cargo test --test pg18_contracts\"\n"
            "      chaos-cmd: \"cargo test --test vopr -- --nocapture\"\n"
            "      e2e-cmd: \"bun test tests/e2e/auth.spec.ts\"\n"
        )
        self.assertEqual(_run({}, {".github/workflows/ci.yml": good_ci}), [])

        # Unchanged pre-existing trivial gate on base does not break unrelated PRs
        self.assertEqual(_run({".github/workflows/ci.yml": bad_ci}, {".github/workflows/ci.yml": bad_ci}, {}), [])

    def test_end_to_end_stack_conformance_cli_blocks_new_mock_test(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = pathlib.Path(tmp)
            def git(*args):
                subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
            git("init", "-b", "main")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.com")
            (repo / "README.md").write_text("ok\n")
            git("add", ".")
            git("commit", "-m", "base")
            base = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()

            bad = repo / "apps" / "web" / "src" / "mocked.test.ts"
            bad.parent.mkdir(parents=True)
            bad.write_text("vi.mock('./db', () => ({}));\n")
            git("add", ".")
            git("commit", "-m", "head")
            head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()

            report = repo / "report.json"
            res = subprocess.run(
                [sys.executable, str(ACTION / "stack_conformance.py"), "check",
                 "--repo", str(repo), "--base", base, "--head", head,
                 "--repository", "SylphxAI/demo", "--report", str(report)],
                capture_output=True, text=True,
            )
            self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
            self.assertIn(aut.RULE_MOCK_TEST, res.stdout + res.stderr)


if __name__ == "__main__":
    unittest.main()
