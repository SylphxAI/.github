"""Unit tests for .github/actions/sylphx-migrate-lint/run_lint.py."""

from __future__ import annotations

import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import sys
import tarfile
import tempfile
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "sylphx_migrate_lint_run",
    ROOT / ".github/actions/sylphx-migrate-lint/run_lint.py",
)
runner = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = runner
SPEC.loader.exec_module(runner)


def _make_cli_tarball(script_body: bytes) -> tuple[bytes, str, str]:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("package/bin/sylphx")
        info.size = len(script_body)
        info.mode = 0o755
        tar.addfile(info, io.BytesIO(script_body))
    payload = buf.getvalue()
    digest = hashlib.sha512(payload).digest()
    return payload, digest.hex(), "sha512-" + base64.b64encode(digest).decode("ascii")


class _RegistryServer:
    def __init__(self, routes: dict[str, tuple[int, bytes, dict[str, str]] | tuple[int, bytes]]):
        self.routes = routes
        self.requests: list[str] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                owner.requests.append(self.path)
                entry = owner.routes.get(self.path, (404, b"not found"))
                if len(entry) == 3:
                    status, body, extra_headers = entry
                else:
                    status, body = entry
                    extra_headers = {}
                self.send_response(status)
                for k, v in extra_headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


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

    def test_resolves_manifest_dir_baseline_dockerfile_cli_version_and_sha512(self):
        fake_sha = "a" * 128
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
        self.write("db/migrator/cli.sha512", f"{fake_sha}  cli.tgz\n")

        plan = runner.resolve_plan(workdir=self.root)
        self.assertEqual(plan.migration_dir, (self.root / "db/sql").resolve())
        self.assertEqual(plan.legacy_lint_baseline, (self.root / "db/migrator/migrate-legacy-lint.json").resolve())
        self.assertEqual(plan.cli_version, "0.29.95")
        self.assertEqual(plan.pinned_linux_x64_sha512, fake_sha)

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

    def test_downloads_native_tarball_without_npm_verifies_sha512_and_runs(self):
        tarball, sha_hex, sri = _make_cli_tarball(b"#!/bin/sh\necho '{\"diagnostics\":[]}'\nexit 0\n")
        routes: dict[str, tuple[int, bytes]] = {
            "/@sylphx/cli-linux-x64/-/cli-linux-x64-0.29.95.tgz": (200, tarball),
        }
        reg = _RegistryServer(routes)
        self.addCleanup(reg.close)
        routes["/@sylphx/cli-linux-x64/latest"] = (
            200,
            json.dumps({
                "version": "0.29.100",
                "dist": {
                    "tarball": f"{reg.url}/@sylphx/cli-linux-x64/-/cli-linux-x64-0.29.95.tgz",
                    "integrity": sri,
                },
            }).encode("utf-8"),
        )

        cache_dir = self.root / "cache"
        # 1. Direct pinned cli.sha512 verification (zero metadata round-trip, zero npm)
        bin_pinned = runner.ensure_sylphx_bin(
            "0.29.95",
            pinned_linux_x64_sha512=sha_hex,
            registry_url=reg.url,
            cache_root=cache_dir,
            system_name="Linux",
            machine_name="x86_64",
        )
        self.assertTrue(Path(bin_pinned).is_file())

        # 1b. Warm cache hit requires zero additional HTTP fetches
        hits_before = len(reg.requests)
        bin_warm = runner.ensure_sylphx_bin(
            "0.29.95",
            pinned_linux_x64_sha512=sha_hex,
            registry_url=reg.url,
            cache_root=cache_dir,
            system_name="Linux",
            machine_name="x86_64",
        )
        self.assertEqual(bin_warm, bin_pinned)
        self.assertEqual(len(reg.requests), hits_before)

        # 2. Tampered cli.sha512 MUST fail closed even on the same cache_root
        with self.assertRaisesRegex(RuntimeError, "SHA-512 mismatch"):
            runner.ensure_sylphx_bin(
                "0.29.95",
                pinned_linux_x64_sha512="0" * 128,
                registry_url=reg.url,
                cache_root=cache_dir,
                system_name="Linux",
                machine_name="x86_64",
            )

        # 3. Registry metadata + SRI sha512 verification (latest / no cli.sha512)
        bin_latest = runner.ensure_sylphx_bin(
            "latest",
            registry_url=reg.url,
            cache_root=cache_dir,
            system_name="Linux",
            machine_name="x86_64",
        )
        self.assertTrue(Path(bin_latest).is_file())

        # 4. End-to-end main() using the mock registry without --sylphx-bin or npm
        self.write("sylphx.toml", '[database.migrations]\nengine = "sylphx"\ndir = "migrations"\n')
        self.write("migrations/20261206180000_clean.sql", "SELECT 1;\n")
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": str(self.root / "runner-tmp")}):
            rc = runner.main(["--workdir", str(self.root), "--registry-url", reg.url])
        self.assertEqual(rc, 0)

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

    def test_github_release_dockerfile_pin_verifies_sha512_and_sha256sums_and_runs(self):
        fake_bin = b"#!/bin/sh\necho '{\"diagnostics\":[]}'\nexit 0\n"
        sha512_hex = hashlib.sha512(fake_bin).hexdigest()
        sha256_hex = hashlib.sha256(fake_bin).hexdigest()
        self.write(
            "sylphx.toml",
            '[database.migrations]\n'
            'engine = "sylphx"\n'
            'dir = "migrations"\n'
            'legacy_lint_baseline = "migrator/legacy-lint.json"\n'
            '[database.migrations.build]\n'
            'dockerfile = "migrator/Dockerfile"\n',
        )
        self.write("migrations/20261206180000_clean.sql", "SELECT 1;\n")
        self.write("migrator/legacy-lint.json", "[]\n")
        self.write(
            "migrator/Dockerfile",
            "RUN curl -fsSL https://github.com/SylphxAI/sylphx-clients/releases/download/v0.29.131/sylphx-cli-linux-x64 -o sylphx\n",
        )
        self.write("migrator/cli.sha512", f"{sha512_hex}  sylphx\n")

        plan = runner.resolve_plan(workdir=self.root)
        self.assertEqual(plan.cli_version, "0.29.131")
        self.assertEqual(plan.cli_source, "github-release")
        self.assertEqual(plan.pinned_linux_x64_sha512, sha512_hex)

        all_assets = (
            "sylphx-cli-linux-x64",
            "sylphx-cli-linux-arm64",
            "sylphx-cli-darwin-x64",
            "sylphx-cli-darwin-arm64",
        )
        routes: dict[str, tuple[int, bytes]] = {
            f"/v0.29.131/{asset}": (200, fake_bin) for asset in all_assets
        }
        routes["/v0.29.131/SHA256SUMS"] = (
            200,
            "".join(
                f"{sha256_hex}  {'./' if i == 1 else ''}{asset}\n"
                for i, asset in enumerate(all_assets)
            ).encode("utf-8"),
        )
        gh_srv = _RegistryServer(routes)
        self.addCleanup(gh_srv.close)

        poisoned_npm = _RegistryServer({})
        self.addCleanup(poisoned_npm.close)

        shared_cache = self.root / "gh-cache"
        bin_x64 = runner.ensure_sylphx_bin(
            "0.29.131",
            pinned_linux_x64_sha512=sha512_hex,
            cli_source="github-release",
            github_releases_url=gh_srv.url,
            cache_root=shared_cache,
            system_name="Linux",
            machine_name="x86_64",
        )
        self.assertTrue(Path(bin_x64).is_file())

        # Non-x64 verifies fail-closed against release SHA256SUMS (including `./` prefix)
        bin_arm64 = runner.ensure_sylphx_bin(
            "0.29.131",
            pinned_linux_x64_sha512=sha512_hex,
            cli_source="github-release",
            github_releases_url=gh_srv.url,
            cache_root=shared_cache,
            system_name="Linux",
            machine_name="aarch64",
        )
        self.assertTrue(Path(bin_arm64).is_file())

        # End-to-end main() selects github-release across any host OS/arch and NEVER hits npm
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": str(self.root / "gh-runner-tmp")}):
            rc = runner.main([
                "--workdir", str(self.root),
                "--github-releases-url", gh_srv.url,
                "--registry-url", poisoned_npm.url,
            ])
        self.assertEqual(rc, 0)
        self.assertEqual(poisoned_npm.requests, [])


if __name__ == "__main__":
    unittest.main()
