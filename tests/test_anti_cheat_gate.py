"""Adversarial positive & negative tests for anti_cheat_gate (F2/F4/F7)."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SC_DIR = ROOT / ".github/actions/stack-conformance"


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SC_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gate = _load("test_acg_mod", "anti_cheat_gate.py")
scanners = _load("test_sc_mod", "ci_standard_scanners.py")


class AntiCheatGateTest(unittest.TestCase):
    def test_blocks_silent_skips_in_js_ts_and_python_added_lines(self):
        cases = [
            ("tests/app.test.ts", "it.skip('broken', () => {})\n"),
            ("tests/app.spec.tsx", "test.todo('later')\n"),
            ("tests/app.test.js", "describe.skip('suite', () => {})\n"),
            ("tests/app.test.mjs", "test.fixme('flaky', () => {})\n"),
            ("tests/app.test.ts", "xit('old', () => {})\n"),
            ("tests/app.test.ts", "xdescribe('old', () => {})\n"),
            ("tests/test_api.py", "@unittest.skip('later')\ndef test_x(): pass\n"),
            ("tests/test_api.py", "@pytest.mark.skip(reason='later')\ndef test_x(): pass\n"),
            ("tests/test_api.py", "@pytest.mark.skipif(True, reason='later')\ndef test_x(): pass\n"),
            ("tests/test_api.py", "def test_x(self):\n    self.skipTest('nope')\n"),
            ("tests/test_api.py", "def test_x():\n    pytest.skip('nope')\n"),
        ]
        for path, code in cases:
            with self.subTest(path=path, code=code.strip()):
                added = set(range(1, len(code.splitlines()) + 1))
                hits = scanners.scan_rls_and_urls(path, code, added)
                self.assertTrue(any(h["rule"] == gate.RULE_SKIP for h in hits), hits)

    def test_allows_non_skip_calls_comments_strings_and_legacy_lines(self):
        js_clean = (
            "// test.skip('commented out')\n"
            "const msg = 'it.skip(should not match)';\n"
            "const page = items.skip(10).take(5);\n"
            "it.skip('pre-existing legacy skip on line 4', () => {});\n"
        )
        self.assertEqual(gate.scan_file("tests/app.test.ts", js_clean, {1, 2, 3}), [])
        py_clean = (
            "# @unittest.skip('comment')\n"
            "doc = '@pytest.mark.skip(reason=\"doc\")'\n"
            "@skip_validation\n"
            "def test_ok():\n"
            "    assert True\n"
        )
        self.assertEqual(gate.scan_file("tests/test_ok.py", py_clean, {1, 2, 3, 4, 5}), [])
        # Full-tree legacy mode (added_lines=None) never breaks pre-existing trees.
        self.assertEqual(gate.scan_file("tests/app.test.ts", "it.skip('legacy', () => {})\n", None), [])

    def test_blocks_source_packing_theater_in_tests_only(self):
        bad_single = "exec(compile(repr('assert True'), '<packed>', 'exec'))\n"
        bad_literal = "exec(\n    compile('assert True', '<packed>', 'exec')\n)\n"
        bad_tainted = "src = 'def f():\\n    return 1'\nexec(\n    compile(src, '<packed>', 'exec')\n)\n"
        bad_eval = "eval(compile('1 + 1', '<expr>', 'eval'))\n"
        bad_dedent = "import textwrap\nsrc = textwrap.dedent('def f(): pass')\nexec(compile(src, 'x.py', 'exec'))\n"
        bad_mod = "import types\nm = types.ModuleType('fake')\nexec('x=1', m.__dict__)\n"
        bad_b64 = "import base64\nexec(base64.b64decode('cGFzcw=='))\n"
        bad_zlib = "import zlib\nexec(compile(zlib.decompress(blob), '<z>', 'exec'))\n"
        bad_register = "_register('fake_mod.py', 'def f(): return 1')\n"
        bad_register_code = "_register('helper', 'import os\\ndef f(): return 1')\n"
        for code, added in [
            (bad_single, {1}),
            (bad_literal, {1, 2}),
            (bad_tainted, {2, 3}),
            (bad_eval, {1}),
            (bad_dedent, {3}),
            (bad_mod, {2}),
            (bad_b64, {2}),
            (bad_zlib, {2}),
            (bad_register, {1}),
            (bad_register_code, {1}),
        ]:
            with self.subTest(code=code):
                hits = gate.scan_file("tests/test_packed.py", code, added)
                self.assertTrue(any(h["rule"] == gate.RULE_PACKING for h in hits), hits)

    def test_allows_configmap_yaml_heredoc_ast_loaders_and_stub_module_type(self):
        # Legitimate K8s ConfigMap / Job args[0] / heredoc / AST mutation loaders (4-gate damper).
        configmap_loader = (
            "import yaml\n"
            "from pathlib import Path\n"
            "cm = yaml.safe_load(Path('configmap.yaml').read_text())\n"
            "script = cm['data']['refresher.py']\n"
            "ns = {}\n"
            "exec(compile(script, 'refresher.py', 'exec'), ns)\n"
        )
        job_args_loader = (
            "def load_job_script(job):\n"
            "    script = job['spec']['template']['spec']['containers'][0]['args'][0]\n"
            "    ns = {}\n"
            "    exec(compile(script, '<job>', 'exec'), ns)\n"
            "    return ns\n"
        )
        heredoc_loader = (
            "script = sh_text.split(\"<<'PY'\\n\", 1)[1].split('\\nPY\\n', 1)[0]\n"
            "ns = {}\n"
            "exec(compile(script, 'script.sh', 'exec'), ns)\n"
        )
        ast_loader = (
            "import ast\n"
            "tree = ast.parse(source_path.read_text())\n"
            "mod = ast.Module(body=[tree.body[0]], type_ignores=[])\n"
            "exec(compile(mod, str(source_path), 'exec'), ns)\n"
        )
        join_loader = (
            "def load_lines(lines):\n"
            "    script = '\\n'.join(lines)\n"
            "    exec(compile(script, 'cm.py', 'exec'), {})\n"
        )
        cross_scope_clean = (
            "def helper():\n"
            "    script = 'unused literal'\n"
            "    return script\n"
            "def load_cm(cm):\n"
            "    script = cm['data']['run.py']\n"
            "    exec(compile(script, 'run.py', 'exec'), {})\n"
        )
        param_shadow_clean = (
            "script = 'module-level literal'\n"
            "def load_dynamic(script):\n"
            "    exec(compile(script, 'dyn.py', 'exec'), {})\n"
        )
        register_benign = "_register('metric_name', 'counter')\n"
        stub = "import types\nm = types.ModuleType('stub')\nm.flag = True\n"
        for code in [configmap_loader, job_args_loader, heredoc_loader, ast_loader, join_loader, cross_scope_clean, param_shadow_clean, register_benign, stub]:
            with self.subTest(code=code):
                added = set(range(1, len(code.splitlines()) + 1))
                self.assertEqual(gate.scan_file("tests/test_loader.py", code, added), [])

    def test_blocks_gate_command_bypasses_in_ci_yml_only(self):
        ci_yml = (
            "jobs:\n"
            "  ci:\n"
            "    with:\n"
            "      contracts-cmd: bun test || true\n"
            "      chaos-cmd: |\n"
            "        cargo test --test chaos\n"
            "        exit 0\n"
            "      formal-cmd: lake build; true\n"
            "      e2e-cmd: git commit --no-verify\n"
            "      lint-cmd: eslint . || true\n"
            "      note-cmd: |\n"
            "        # bun test || true\n"
            "        bun test\n"
        )
        hits = gate.scan_file(".github/workflows/ci.yml", ci_yml, {4, 7, 8, 9, 10, 12, 13})
        lines = sorted(h["line"] for h in hits if h["rule"] == gate.RULE_GATE_BYPASS)
        self.assertEqual(lines, [4, 7, 8, 9], hits)
        # Non-ci workflow YAML untouched by gate bypass rule.
        self.assertEqual(gate.scan_file(".github/workflows/other.yml", ci_yml, {4, 7, 8, 9}), [])

    def test_blocks_test_only_auth_bypasses_in_sensitive_prod_files(self):
        rs_bad = "pub fn verify() -> bool {\n    #[cfg(test)]\n    return true;\n}\n"
        rs_any_bad = "#[cfg(any(test, debug_assertions))]\nfn bypass() {}\n"
        rs_mod_ok = "pub fn verify() -> bool { false }\n#[cfg(test)]\nmod tests {\n    #[test]\n    fn ok() {}\n}\n"
        ts_bad = "export function checkAuth() {\n  if (process.env.NODE_ENV === 'test') return true;\n}\n"
        py_bad = "def enforce_rls():\n    if os.getenv('DISABLE_RLS'):\n        return\n"
        flag_bad = "if (process.env.BYPASS_AUTH) return ok;\n"
        skip_bad = "if os.environ.get('SKIP_AUTH'):\n    return True\n"
        for path, code, added in [
            ("crates/auth/src/verify.rs", rs_bad, {2}),
            ("src/security/guard.rs", rs_any_bad, {1}),
            ("src/auth/login.ts", ts_bad, {2}),
            ("services/rls/policy.py", py_bad, {2}),
            ("src/billing/webhook.ts", flag_bad, {1}),
            ("src/tenant/middleware.py", skip_bad, {1}),
        ]:
            with self.subTest(path=path):
                hits = scanners.scan_rls_and_urls(path, code, added)
                self.assertTrue(any(h["rule"] == gate.RULE_AUTH_BYPASS for h in hits), hits)
        # Conventional `#[cfg(test)] mod tests` and test files and comments are allowed.
        self.assertEqual(gate.scan_file("crates/auth/src/verify.rs", rs_mod_ok, {2, 3}), [])
        self.assertEqual(gate.scan_file("tests/auth_helper.ts", ts_bad, {2}), [])
        self.assertEqual(gate.scan_file("src/auth/login.ts", "// process.env.BYPASS_AUTH\n", {1}), [])
        self.assertEqual(gate.scan_file("src/utils/format.ts", "const x = process.env.TEST_MODE;\n", {1}), [])


if __name__ == "__main__":
    unittest.main()
