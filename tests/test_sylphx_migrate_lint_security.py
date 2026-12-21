"""Security and fail-closed unit tests for sylphx-migrate-lint."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.request
from urllib.parse import urlunsplit

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from test_sylphx_migrate_lint import ROOT, _RegistryServer, _make_cli_tarball, runner


class SylphxMigrateLintSecurityTest(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)

    def write(self, rel: str, content: str) -> Path:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def test_github_release_cache_tamper_symlink_and_sha256sums_failures(self):
        fake_bin = b"#!/bin/sh\necho '{\"diagnostics\":[]}'\nexit 0\n"
        sha512_hex = hashlib.sha512(fake_bin).hexdigest()
        sha256_hex = hashlib.sha256(fake_bin).hexdigest()
        gh_srv = _RegistryServer({
            "/v0.29.131/sylphx-cli-linux-x64": (200, fake_bin),
            "/v0.29.131/sylphx-cli-linux-arm64": (200, fake_bin),
            "/v0.29.131/SHA256SUMS": (200, f"{sha256_hex}  sylphx-cli-linux-arm64\n".encode("utf-8")),
        })
        self.addCleanup(gh_srv.close)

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

        # Tampered cli.sha512 MUST fail closed even on the same shared_cache
        with self.assertRaisesRegex(RuntimeError, "SHA-512 mismatch"):
            runner.ensure_sylphx_bin(
                "0.29.131",
                pinned_linux_x64_sha512="f" * 128,
                cli_source="github-release",
                github_releases_url=gh_srv.url,
                cache_root=shared_cache,
                system_name="Linux",
                machine_name="x86_64",
            )

        # In-place tampered cached binary MUST fail closed via O_NOFOLLOW fd read
        Path(bin_x64).write_bytes(b"#!/bin/sh\necho pwned\n")
        with self.assertRaisesRegex(RuntimeError, "SHA-512 mismatch"):
            runner.ensure_sylphx_bin(
                "0.29.131",
                pinned_linux_x64_sha512=sha512_hex,
                cli_source="github-release",
                github_releases_url=gh_srv.url,
                cache_root=shared_cache,
                system_name="Linux",
                machine_name="x86_64",
            )

        # Group-writable cached binary MUST be rejected
        Path(bin_x64).write_bytes(fake_bin)
        Path(bin_x64).chmod(0o770)
        with self.assertRaisesRegex(RuntimeError, "group/world-writable"):
            runner.ensure_sylphx_bin(
                "0.29.131",
                pinned_linux_x64_sha512=sha512_hex,
                cli_source="github-release",
                github_releases_url=gh_srv.url,
                cache_root=shared_cache,
                system_name="Linux",
                machine_name="x86_64",
            )

        # Symlinked cached binary MUST be rejected
        Path(bin_x64).unlink()
        decoy = self.write("decoy", "#!/bin/sh\nexit 0\n")
        decoy.chmod(0o700)
        Path(bin_x64).symlink_to(decoy)
        with self.assertRaisesRegex(RuntimeError, "Refusing symlink"):
            runner.ensure_sylphx_bin(
                "0.29.131",
                pinned_linux_x64_sha512=sha512_hex,
                cli_source="github-release",
                github_releases_url=gh_srv.url,
                cache_root=shared_cache,
                system_name="Linux",
                machine_name="x86_64",
            )

        # Mismatched, missing, and conflicting SHA256SUMS entries fail closed
        for label, sums_body, pattern in (
            ("mismatch", f"{'0' * 64}  sylphx-cli-linux-arm64\n", "SHA-256 mismatch"),
            ("missing", f"{sha256_hex}  sylphx-cli-linux-x64\n", "did not list"),
            (
                "conflict",
                f"{sha256_hex}  sylphx-cli-linux-arm64\n{'0' * 64}  ./sylphx-cli-linux-arm64\n",
                "Conflicting SHA256SUMS",
            ),
        ):
            with self.subTest(label=label):
                srv = _RegistryServer({
                    "/v0.29.131/sylphx-cli-linux-arm64": (200, fake_bin),
                    "/v0.29.131/SHA256SUMS": (200, sums_body.encode("utf-8")),
                })
                self.addCleanup(srv.close)
                with self.assertRaisesRegex(RuntimeError, pattern):
                    runner.ensure_sylphx_bin(
                        "0.29.131",
                        cli_source="github-release",
                        github_releases_url=srv.url,
                        cache_root=self.root / f"gh-cache-{label}",
                        system_name="Linux",
                        machine_name="aarch64",
                    )

    def test_npm_warm_cache_tamper_and_missing_integrity_fail_closed(self):
        tarball, sha_hex, sri = _make_cli_tarball(b"#!/bin/sh\necho '{\"diagnostics\":[]}'\nexit 0\n")
        routes: dict[str, tuple[int, bytes]] = {
            "/@sylphx/cli-linux-x64/-/cli-linux-x64-0.29.95.tgz": (200, tarball),
        }
        reg = _RegistryServer(routes)
        self.addCleanup(reg.close)
        routes["/@sylphx/cli-linux-x64/0.29.95"] = (
            200,
            json.dumps({
                "version": "0.29.95",
                "dist": {
                    "tarball": f"{reg.url}/@sylphx/cli-linux-x64/-/cli-linux-x64-0.29.95.tgz",
                    "integrity": sri,
                },
            }).encode("utf-8"),
        )
        routes["/@sylphx/cli-linux-x64/0.29.96"] = (
            200,
            json.dumps({
                "version": "0.29.96",
                "dist": {
                    "tarball": f"{reg.url}/@sylphx/cli-linux-x64/-/cli-linux-x64-0.29.95.tgz",
                },
            }).encode("utf-8"),
        )
        routes["/@sylphx/cli-linux-x64/0.29.97"] = (
            200,
            json.dumps({
                "version": "0.29.95",
                "dist": {
                    "tarball": f"{reg.url}/@sylphx/cli-linux-x64/-/cli-linux-x64-0.29.95.tgz",
                    "integrity": sri,
                },
            }).encode("utf-8"),
        )

        # Missing dist.integrity fails closed BEFORE cache
        with self.assertRaisesRegex(RuntimeError, "without pinned cli.sha512 or sha512 dist.integrity"):
            runner.ensure_sylphx_bin(
                "0.29.96", registry_url=reg.url, cache_root=self.root / "npm-no-sri",
                system_name="Linux", machine_name="x86_64",
            )

        # Metadata version mismatch fails closed
        with self.assertRaisesRegex(RuntimeError, "version mismatch"):
            runner.ensure_sylphx_bin(
                "0.29.97", registry_url=reg.url, cache_root=self.root / "npm-ver-mismatch",
                system_name="Linux", machine_name="x86_64",
            )

        # Warm npm cache hit detects tampered cached binary, tampered tarball, AND missing tarball
        npm_cache = self.root / "npm-cache"
        bin_path = Path(runner.ensure_sylphx_bin(
            "0.29.95", pinned_linux_x64_sha512=sha_hex, registry_url=reg.url,
            cache_root=npm_cache, system_name="Linux", machine_name="x86_64",
        ))
        orig_bin = bin_path.read_bytes()
        bin_path.write_bytes(b"#!/bin/sh\necho tampered\n")
        with self.assertRaisesRegex(RuntimeError, "failed integrity check against tarball"):
            runner.ensure_sylphx_bin(
                "0.29.95", pinned_linux_x64_sha512=sha_hex, registry_url=reg.url,
                cache_root=npm_cache, system_name="Linux", machine_name="x86_64",
            )
        bin_path.write_bytes(orig_bin)
        tarball_path = bin_path.parent / "tarball.tgz"
        tarball_path.write_bytes(tarball_path.read_bytes() + b"corrupt")
        with self.assertRaisesRegex(RuntimeError, "SHA-512 mismatch"):
            runner.ensure_sylphx_bin(
                "0.29.95", pinned_linux_x64_sha512=sha_hex, registry_url=reg.url,
                cache_root=npm_cache, system_name="Linux", machine_name="x86_64",
            )
        tarball_path.unlink()
        with self.assertRaisesRegex(RuntimeError, "missing verified tarball"):
            runner.ensure_sylphx_bin(
                "0.29.95", pinned_linux_x64_sha512=sha_hex, registry_url=reg.url,
                cache_root=npm_cache, system_name="Linux", machine_name="x86_64",
            )

    def test_url_version_redirect_ssrf_and_dockerfile_edge_cases(self):
        with self.assertRaisesRegex(ValueError, "Unsupported cli_source"):
            runner.ensure_sylphx_bin("0.29.131", cli_source="bogus")

        for bad_ver in (
            "latest",
            "0.29.131\n",
            "0.29.131/../../../../attacker/repo/releases/download/v1.0.0",
            "0.29.131?foo=bar",
            "0.29.131#frag",
            "../0.29.131",
        ):
            with self.subTest(bad_ver=bad_ver):
                with self.assertRaisesRegex(ValueError, "semver"):
                    runner.ensure_sylphx_bin(
                        bad_ver, cli_source="github-release", github_releases_url="http://127.0.0.1:9",
                        cache_root=self.root / "bad-ver", system_name="Linux", machine_name="x86_64",
                    )

        userinfo_netloc = "@".join((":".join(("acct", "tok")), "github.com"))
        for bad_url in (
            "file:///etc/passwd",
            "http://github.com/SylphxAI/sylphx-clients/releases/download",
            urlunsplit(("https", userinfo_netloc, "/SylphxAI/sylphx-clients/releases/download", "", "")),
            "https://evil.example.com/SylphxAI/sylphx-clients/releases/download",
            "https://github.com/attacker/evil/releases/download",
            "https://github.com:8443/SylphxAI/sylphx-clients/releases/download",
            "https://github.com/SylphxAI/sylphx-clients/releases/download;evil=1",
            "https://github.com/SylphxAI/sylphx-clients/releases/download?x=1",
        ):
            with self.subTest(bad_url=bad_url):
                with self.assertRaises(ValueError):
                    runner.ensure_sylphx_bin(
                        "0.29.131", cli_source="github-release", github_releases_url=bad_url,
                        cache_root=self.root / "bad-url", system_name="Linux", machine_name="x86_64",
                    )

        # Remote HTTPS origin MUST NOT redirect to loopback/link-local/unspecified (http OR https) and MUST fail fast with 0 retries
        handler = runner._cli_fetch._SafeRedirectHandler(allow_loopback=False)
        remote_req = urllib.request.Request("https://github.com/SylphxAI/sylphx-clients/releases/download/v0.29.131/sylphx-cli-linux-x64")
        ssrf_targets = (
            "http://127.0.0.1:8080/internal",
            "https://127.0.0.1:8443/internal",
            "https://localhost/internal",
            "https://[::1]/internal",
            "https://127.0.0.2/internal",
            "https://[::ffff:127.0.0.1]/internal",
            "https://169.254.169.254/latest/meta-data/",
            "https://0.0.0.0/internal",
            "file:///etc/passwd",
        )
        for bad_target in ssrf_targets:
            with self.subTest(bad_target=bad_target):
                with self.assertRaises(ValueError):
                    handler.redirect_request(remote_req, None, 302, "Found", {}, bad_target)
                with self.assertRaises(ValueError):
                    runner._cli_fetch._validate_url(bad_target, label="fetch URL", allow_loopback=False)

        # Remote dist.tarball pointing to loopback/link-local HTTPS must fail closed via _http_get_bytes
        for bad_tarball in ssrf_targets[:7]:
            with self.subTest(bad_tarball=bad_tarball):
                with self.assertRaises(ValueError):
                    runner._cli_fetch._http_get_bytes(bad_tarball, allow_loopback=False)

        # Verify _http_get_bytes does NOT retry ValueError from _SafeRedirectHandler
        calls = 0
        def fake_open(_req, timeout=60.0):
            nonlocal calls
            calls += 1
            raise ValueError("redirect URL refused loopback")
        with mock.patch.object(runner._cli_fetch._HTTP_OPENERS[False], "open", side_effect=fake_open):
            with self.assertRaises(ValueError):
                runner._cli_fetch._http_get_bytes(
                    "https://github.com/SylphxAI/sylphx-clients/releases/download/v0.29.131/sylphx-cli-linux-x64",
                    allow_loopback=False,
                    attempts=3,
                )
        self.assertEqual(calls, 1)

        # Comment shadowing, suffix boundary, --cli-version override, non-x64 pin, malformed cli.sha512
        sha_ok = "b" * 128
        self.write(
            "sylphx.toml",
            '[database.migrations]\nengine = "sylphx"\ndir = "migrations"\n'
            '[database.migrations.build]\ndockerfile = "migrator/Dockerfile"\n',
        )
        self.write("migrations/20261206180000_clean.sql", "SELECT 1;\n")
        self.write(
            "migrator/Dockerfile",
            "# RUN curl https://github.com/SylphxAI/sylphx-clients/releases/download/v0.29.100/sylphx-cli-linux-x64 -o sylphx\n"
            "RUN echo https://github.com/SylphxAI/sylphx-clients/releases/download/v0.29.101/sylphx-cli-linux-x64.tar.gz\n"
            "RUN echo https://github.com/SylphxAI/sylphx-clients/releases/download/v0.29.102/sylphx-cli-linux-x64-musl\n"
            "RUN curl -fsSL https://github.com/SylphxAI/sylphx-clients/releases/download/v0.29.131/sylphx-cli-linux-x64 \\\n"
            "  -o sylphx\n",
        )
        self.write("migrator/cli.sha512", f"{sha_ok}  sylphx\n")

        plan_comment = runner.resolve_plan(workdir=self.root)
        self.assertEqual((plan_comment.cli_version, plan_comment.cli_source, plan_comment.pinned_linux_x64_sha512), ("0.29.131", "github-release", sha_ok))

        plan_override = runner.resolve_plan(workdir=self.root, cli_version_override="0.29.132")
        self.assertEqual((plan_override.cli_version, plan_override.cli_source, plan_override.pinned_linux_x64_sha512), ("0.29.132", "github-release", None))

        self.write("migrator/Dockerfile", "RUN curl -fsSL https://github.com/SylphxAI/sylphx-clients/releases/download/v0.29.131/sylphx-cli-linux-arm64 -o sylphx\n")
        self.assertIsNone(runner.resolve_plan(workdir=self.root).pinned_linux_x64_sha512)

        self.write("migrator/Dockerfile", "RUN curl -fsSL https://github.com/SylphxAI/sylphx-clients/releases/download/v0.29.131/sylphx-cli-linux-x64 -o sylphx\n")
        self.write("migrator/cli.sha512", "not-a-valid-sha512\n")
        with self.assertRaisesRegex(ValueError, "Invalid or ambiguous SHA-512"):
            runner.resolve_plan(workdir=self.root)

    def test_private_cache_roots_and_isolated_python_mode(self):
        fake_tmp = self.root / "fake-tmp"
        fake_tmp.mkdir()
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": ""}), mock.patch.object(
            tempfile, "gettempdir", return_value=str(fake_tmp)
        ):
            scoped = runner._resolve_cache_base(None)
            st = scoped.lstat()
            self.assertEqual(st.st_uid, os.getuid())
            self.assertEqual(stat.S_IMODE(st.st_mode), 0o700)
            scoped.rmdir()
            decoy_dir = self.root / "decoy-dir"
            decoy_dir.mkdir()
            scoped.symlink_to(decoy_dir)
            with self.assertRaisesRegex(RuntimeError, "Refusing symlink"):
                runner._resolve_cache_base(None)

        # RUNNER_TEMP symlink is rejected fail-closed
        rt_link = self.root / "rt-link"
        rt_target = self.root / "rt-target"
        rt_target.mkdir()
        rt_link.symlink_to(rt_target)
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": str(rt_link)}):
            with self.assertRaisesRegex(RuntimeError, "Refusing symlink RUNNER_TEMP"):
                runner._resolve_cache_base(None)

        # python3 -I isolated mode loads sibling cli_fetch.py cleanly
        self.write("sylphx.toml", '[database.migrations]\nengine = "sylphx"\ndir = "migrations"\n')
        self.write("migrations/20261206180000_clean.sql", "SELECT 1;\n")
        fake_bin = self.write("bin/sylphx", "#!/bin/sh\necho '{\"diagnostics\":[]}'\nexit 0\n")
        fake_bin.chmod(0o700)
        proc = subprocess.run(
            [sys.executable, "-I", str(ROOT / ".github/actions/sylphx-migrate-lint/run_lint.py"),
             "--workdir", str(self.root), "--sylphx-bin", str(fake_bin)],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
