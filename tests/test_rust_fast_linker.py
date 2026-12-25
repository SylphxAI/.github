#!/usr/bin/env python3
"""Tests for cc-fast-linker (wild -> mold -> ld.lld -> cc), rust-fast-linker action,
and templates/cargo-config-fast.toml."""

from __future__ import annotations

import os
import pathlib
import stat
import subprocess
import tempfile
import unittest

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11 (macOS CommandLineTools)
    tomllib = None

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
WRAPPER = ROOT / ".github" / "actions" / "rust-ci" / "cc-fast-linker.sh"
ACTION = ROOT / ".github" / "actions" / "rust-fast-linker" / "action.yml"
TEMPLATE = ROOT / "templates" / "cargo-config-fast.toml"


def _make_exec(path: pathlib.Path, content: str) -> pathlib.Path:
    path.write_text(content)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class FastLinkerWrapperTest(unittest.TestCase):
    def _run_wrapper(
        self,
        args: list[str],
        *,
        with_wild: bool = True,
        with_mold: bool = True,
        with_lld: bool = True,
        extra_env: dict[str, str] | None = None,
    ) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            bindir = root / "bin"
            bindir.mkdir()
            cc = _make_exec(
                bindir / "fake-cc",
                "#!/bin/sh\nprintf '%s\\n' \"$@\"\n",
            )
            wild_dir = root / "wild-ld"
            if with_wild:
                wild_dir.mkdir()
                _make_exec(wild_dir / "ld", "#!/bin/sh\nexit 0\n")
            if with_mold:
                _make_exec(bindir / "mold", "#!/bin/sh\nexit 0\n")
            if with_lld:
                _make_exec(bindir / "ld.lld", "#!/bin/sh\nexit 0\n")
            env = {
                "PATH": f"{bindir}:/usr/bin:/bin",
                "CC_FAST_LINKER_CC": str(cc),
                "CC_FAST_LINKER_WILD_DIR": str(wild_dir) if with_wild else str(root / "missing"),
                "CARGO_HOME": str(root / "cargo-home"),
            }
            if extra_env:
                env.update(extra_env)
            proc = subprocess.run(
                ["sh", str(WRAPPER), *args],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            return [line for line in proc.stdout.splitlines() if line]

    def test_prefers_wild_and_strips_rustc_lld_pair(self) -> None:
        out = self._run_wrapper(
            ["-B/sysroot/lib/rustlib/x86_64/gcc-ld", "-fuse-ld=lld", "a.o", "-o", "app"]
        )
        self.assertTrue(out[0].startswith("-B") and out[0].endswith("/wild-ld"), out)
        self.assertEqual(out[1:-1], ["a.o", "-o", "app"])

    def test_prefers_wild_on_bare_link(self) -> None:
        out = self._run_wrapper(["a.o", "-o", "app"])
        self.assertTrue(out[0].startswith("-B") and out[0].endswith("/wild-ld"), out)
        self.assertEqual(out[1:-1], ["a.o", "-o", "app"])

    def test_bypasses_wild_for_static_musl_and_relocatable_links(self) -> None:
        for flag in ("-static", "-static-pie", "-r", "-Wl,-r", "-T", "--target=x86_64-unknown-linux-musl"):
            with self.subTest(flag=flag):
                out = self._run_wrapper([flag, "a.o", "-o", "app"])
                self.assertFalse(any(x.endswith("/wild-ld") for x in out), (flag, out))

    def test_bypasses_wild_for_explicit_caller_linker(self) -> None:
        for ld_flag in ("-fuse-ld=bfd", "-fuse-ld=gold", "-fuse-ld=mold"):
            with self.subTest(ld_flag=ld_flag):
                out = self._run_wrapper([ld_flag, "a.o", "-o", "app"])
                self.assertEqual(out, [ld_flag, "a.o", "-o", "app"])

    def test_falls_back_to_mold_then_lld_then_cc(self) -> None:
        mold_out = self._run_wrapper(
            ["-B/sysroot/gcc-ld", "-fuse-ld=lld", "a.o"],
            with_wild=False,
        )
        self.assertEqual(mold_out[-1], "-fuse-ld=mold")

        disabled_wild = self._run_wrapper(
            ["a.o"],
            with_wild=True,
            extra_env={"CC_FAST_LINKER_DISABLE_WILD": "1"},
        )
        self.assertEqual(disabled_wild[-1], "-fuse-ld=mold")

        lld_out = self._run_wrapper(["a.o"], with_wild=False, with_mold=False)
        self.assertEqual(lld_out, ["a.o", "-fuse-ld=lld"])

        cc_out = self._run_wrapper(["a.o"], with_wild=False, with_mold=False, with_lld=False)
        self.assertEqual(cc_out, ["a.o"])

    def test_bypasses_wild_when_cc_is_musl_wrapper(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            bindir = root / "bin"
            bindir.mkdir()
            musl_cc = _make_exec(bindir / "x86_64-linux-musl-gcc", "#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
            wild_dir = root / "wild-ld"
            wild_dir.mkdir()
            _make_exec(wild_dir / "ld", "#!/bin/sh\nexit 0\n")
            proc = subprocess.run(
                ["sh", str(WRAPPER), "a.o", "-o", "app"],
                env={
                    "PATH": f"{bindir}:/usr/bin:/bin",
                    "CC_FAST_LINKER_CC": str(musl_cc),
                    "CC_FAST_LINKER_WILD_DIR": str(wild_dir),
                    "CARGO_HOME": str(root / "cargo-home"),
                },
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertNotIn("wild-ld", proc.stdout)


class ActionAndTemplateTest(unittest.TestCase):
    def test_action_pins_checksums_and_asset_id(self) -> None:
        data = yaml.safe_load(ACTION.read_text())
        self.assertEqual(data["runs"]["using"], "composite")
        setup = next(s for s in data["runs"]["steps"] if s.get("id") == "setup")
        self.assertRegex(setup["env"]["ARCHIVE_SHA256"], r"^[0-9a-f]{64}$")
        self.assertRegex(setup["env"]["BINARY_SHA256"], r"^[0-9a-f]{64}$")
        self.assertRegex(setup["env"]["ASSET_ID"], r"^[0-9]+$")
        self.assertNotIn("RUSTFLAGS", setup["run"])
        self.assertIn("/usr/local/bin/cc-fast-linker", setup["run"])
        self.assertIn("cc-fast-linker.sh", setup["run"])
        self.assertNotIn("fast-linker/bin", setup["run"])

    def test_cargo_config_template_valid_and_safe(self) -> None:
        raw = TEMPLATE.read_text()
        if tomllib is not None:
            parsed = tomllib.loads(raw)
            self.assertEqual(parsed["registries"]["crates-io"]["protocol"], "sparse")
            self.assertEqual(parsed["profile"]["dev"]["package"]["*"]["opt-level"], 0)
            self.assertNotIn("build", parsed)
        else:
            self.assertIn('[registries.crates-io]\nprotocol = "sparse"', raw)
            self.assertIn('[profile.dev.package."*"]\nopt-level = 0', raw)
            self.assertNotRegex(raw, r"(?m)^\[build\]")
        self.assertNotIn("/Users/", raw)
        self.assertNotIn("/home/", raw)
        self.assertNotRegex(raw.lower(), r"(aws_secret|github_token|private_key|ghp_|password\s*=|token\s*=)")


if __name__ == "__main__":
    unittest.main()
