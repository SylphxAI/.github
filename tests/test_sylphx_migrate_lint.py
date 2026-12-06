"""Unit tests for .github/actions/sylphx-migrate-lint/run_lint.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import stat
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "sylphx_migrate_lint_run",
    ROOT / ".github/actions/sylphx-migrate-lint/run_lint.py",
)
runner = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = runner
SPEC.loader.exec_module(runner)


class SylphxMigrateLintTest(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)

    def write(self, rel: str, content: str) -> Path:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def test_resolves_manifest_dir_baseline_and_dockerfile_cli_version(self):
        self.write(
            "sylphx.toml",
            '[database.migrations]\n'
            'engine = "sylphx"\n'
            'dir = "db/sql"\n'
            'legacy_lint_baseline = "db/migrator/migrate-legacy-lint.json"\n'
            '[database.migrations.build]\n'
            'dockerfile = "db/migrator/Dockerfile"\n',
        )
        self.write("db/sql/20261205180500_init.sql", "CREATE TABLE t (id INT);\n")
        self.write("db/migrator/migrate-legacy-lint.json", '{"findings": []}\n')
        self.write(
            "db/migrator/Dockerfile",
            "RUN curl https://registry.npmjs.org/@sylphx/cli-linux-x64/-/cli-linux-x64-0.29.95.tgz -o cli.tgz\n",
        )

        plan = runner.resolve_plan(workdir=self.root)
        self.assertEqual(plan.migration_dir, (self.root / "db/sql").resolve())
        self.assertEqual(plan.legacy_lint_baseline, (self.root / "db/migrator/migrate-legacy-lint.json").resolve())
        self.assertEqual(plan.cli_version, "0.29.95")

        cmd = runner.build_lint_command("/usr/local/bin/sylphx", plan)
        self.assertEqual(
            cmd,
            [
                "/usr/local/bin/sylphx",
                "migrate",
                "lint",
                "--dir",
                str((self.root / "db/sql").resolve()),
                "--legacy-lint-baseline",
                str((self.root / "db/migrator/migrate-legacy-lint.json").resolve()),
            ],
        )

    def test_refuses_non_sylphx_engine_and_missing_paths(self):
        self.write("sylphx.toml", '[database.migrations]\nengine = "atlas"\ndir = "migrations"\n')
        self.write("migrations/20261201000000_init.sql", "SELECT 1;\n")
        with self.assertRaisesRegex(ValueError, "requires engine = 'sylphx'"):
            runner.resolve_plan(workdir=self.root)

        self.write(
            "sylphx.toml",
            '[database.migrations]\nengine = "sylphx"\ndir = "db/sql"\nlegacy_lint_baseline = "missing.json"\n',
        )
        self.write("db/sql/20261201000000_init.sql", "SELECT 1;\n")
        with self.assertRaisesRegex(ValueError, "Legacy lint baseline file does not exist"):
            runner.resolve_plan(workdir=self.root)

    def test_main_propagates_pass_and_mig103_failure_exit_codes(self):
        self.write("sylphx.toml", '[database.migrations]\nengine = "sylphx"\ndir = "migrations"\n')
        self.write("migrations/20261206180000_clean.sql", "SELECT 1;\n")

        fake_ok = self.write("bin/sylphx-ok", "#!/bin/sh\necho '{\"diagnostics\":[]}'\nexit 0\n")
        fake_ok.chmod(fake_ok.stat().st_mode | stat.S_IXUSR)
        rc_ok = runner.main(["--workdir", str(self.root), "--sylphx-bin", str(fake_ok)])
        self.assertEqual(rc_ok, 0)

        fake_fail = self.write("bin/sylphx-fail", "#!/bin/sh\necho 'MIG103 missing NOT VALID' >&2\nexit 1\n")
        fake_fail.chmod(fake_fail.stat().st_mode | stat.S_IXUSR)
        rc_fail = runner.main(["--workdir", str(self.root), "--sylphx-bin", str(fake_fail)])
        self.assertEqual(rc_fail, 1)


if __name__ == "__main__":
    unittest.main()
