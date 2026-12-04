"""Exercise the composite action's cache paths with the runner's shell."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml


ACTION = Path(__file__).resolve().parents[1] / ".github/actions/cache-toolchain/action.yml"


def resolve(tmp_path, toolchain, cargo_home=None, extra_env=None):
    steps = yaml.safe_load(ACTION.read_text())["runs"]["steps"]
    spec = next(step for step in steps if step.get("id") == "spec")
    output = tmp_path / "step-output"
    env_file = tmp_path / "step-env"
    output.unlink(missing_ok=True)
    env_file.unlink(missing_ok=True)
    home = tmp_path / "home"
    env = dict(
        os.environ,
        HOME=str(home),
        GITHUB_OUTPUT=str(output),
        GITHUB_ENV=str(env_file),
        TOOLCHAIN=toolchain,
        WD="crates",
    )
    for key in ("CARGO_HOME", "BUN_INSTALL_CACHE_DIR", "BUN_INSTALL", "XDG_CACHE_HOME"):
        env.pop(key, None)
    if cargo_home is not None:
        env["CARGO_HOME"] = cargo_home
    if extra_env:
        env.update(extra_env)
    result = subprocess.run(["bash", "-c", spec["run"]], env=env, capture_output=True, text=True)
    return (
        result,
        output.read_text() if output.exists() else "",
        env_file.read_text() if env_file.exists() else "",
    )


class CacheToolchainTest(unittest.TestCase):
    def setUp(self):
        self.tmp_path = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_cargo_caches_only_dependency_paths_in_effective_home(self):
        for custom_home in (None, "", "scratch volume/cargo"):
            with self.subTest(custom_home=custom_home):
                cargo_home = str(self.tmp_path / custom_home) if custom_home else custom_home
                expected = Path(cargo_home) if cargo_home else self.tmp_path / "home/.cargo"
                result, output, _ = resolve(self.tmp_path, "cargo", cargo_home)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(output.splitlines(), [
                    "paths<<EOF",
                    str(expected / "registry/index"),
                    str(expected / "registry/cache"),
                    str(expected / "git/db"),
                    "EOF",
                    "hash<<EOF",
                    "crates/**/Cargo.lock",
                    "EOF",
                ])

    def test_cargo_rejects_paths_that_cannot_be_encoded_as_a_cache_path(self):
        for separator in ("\n", "\r"):
            with self.subTest(separator=separator):
                result, output, _ = resolve(self.tmp_path, "cargo", f"scratch{separator}other")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("CARGO_HOME must be a single line", result.stderr)
                self.assertEqual(output, "")

    def test_bun_resolves_effective_cache_dir_and_exports_env(self):
        home = self.tmp_path / "home"
        cases = [
            ("default_home", {}, str(home / ".bun/install/cache")),
            (
                "xdg_cache_home",
                {"XDG_CACHE_HOME": str(self.tmp_path / "xdg")},
                str(self.tmp_path / "xdg/.bun/install/cache"),
            ),
            (
                "bun_install_beats_xdg",
                {
                    "XDG_CACHE_HOME": str(self.tmp_path / "xdg"),
                    "BUN_INSTALL": str(self.tmp_path / "bun-home"),
                },
                str(self.tmp_path / "bun-home/install/cache"),
            ),
            (
                "explicit_cache_dir_beats_all",
                {
                    "XDG_CACHE_HOME": str(self.tmp_path / "xdg"),
                    "BUN_INSTALL": str(self.tmp_path / "bun-home"),
                    "BUN_INSTALL_CACHE_DIR": str(self.tmp_path / "explicit-cache"),
                },
                str(self.tmp_path / "explicit-cache"),
            ),
        ]
        bun_bin = shutil.which("bun")
        for label, extra_env, expected in cases:
            with self.subTest(case=label):
                result, output, env_out = resolve(self.tmp_path, "bun", extra_env=extra_env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(output.splitlines(), [
                    "paths<<EOF",
                    expected,
                    "EOF",
                    "hash<<EOF",
                    "crates/**/bun.lock*",
                    "EOF",
                ])
                self.assertEqual(env_out.splitlines(), [f"BUN_INSTALL_CACHE_DIR={expected}"])
                if bun_bin:
                    probe_env = dict(os.environ, HOME=str(home))
                    for key in ("BUN_INSTALL_CACHE_DIR", "BUN_INSTALL", "XDG_CACHE_HOME"):
                        probe_env.pop(key, None)
                    probe_env.update(extra_env)
                    actual = subprocess.check_output([bun_bin, "pm", "cache"], env=probe_env, text=True).strip()
                    self.assertEqual(actual, expected)

    def test_bun_rejects_multiline_cache_path(self):
        for separator in ("\n", "\r"):
            with self.subTest(separator=separator):
                result, output, env_out = resolve(
                    self.tmp_path,
                    "bun",
                    extra_env={"XDG_CACHE_HOME": f"/tmp/xdg{separator}evil"},
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Bun cache path must be a single line", result.stderr)
                self.assertEqual(output, "")
                self.assertEqual(env_out, "")

    def test_other_toolchains_ignore_cargo_home(self):
        result, output, _ = resolve(self.tmp_path, "bun", str(self.tmp_path / "scratch"))
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = str(self.tmp_path / "home/.bun/install/cache")
        self.assertEqual(output, f"paths<<EOF\n{expected}\nEOF\nhash<<EOF\ncrates/**/bun.lock*\nEOF\n")
        npm_result, npm_output, _ = resolve(self.tmp_path, "npm", str(self.tmp_path / "scratch"))
        self.assertEqual(npm_result.returncode, 0, npm_result.stderr)
        self.assertEqual(npm_output, "paths<<EOF\n~/.npm\nEOF\nhash<<EOF\ncrates/**/package-lock.json\nEOF\n")
