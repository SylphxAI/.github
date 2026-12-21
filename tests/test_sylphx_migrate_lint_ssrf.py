"""SSRF, DNS-pinning, and redirect-host allowlist unit tests for sylphx-migrate-lint."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest import mock
import urllib.request
from urllib.parse import urlunsplit

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from test_sylphx_migrate_lint import _RegistryServer, _make_cli_tarball, runner


def _fake_addrinfo(ip: str, port: int = 443) -> tuple:
    if ":" in ip:
        return (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, port, 0, 0))
    return (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, port))


class SylphxMigrateLintSsrfTest(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)

    def test_blocks_private_cgnat_ula_sitelocal_unicode_and_internal_dns(self):
        fetch_mod = runner._cli_fetch
        blocked_targets = (
            # RFC 1918 private IPv4 & IPv4-mapped IPv6
            "https://10.0.0.1/secret",
            "https://10.255.255.254/secret",
            "https://172.16.0.1/secret",
            "https://172.31.255.254/secret",
            "https://192.168.0.1/secret",
            "https://192.168.1.100/secret",
            "https://10.0.0.1./secret",
            "https://[::ffff:10.0.0.1]/secret",
            "https://[::ffff:172.16.0.1]/secret",
            "https://[::ffff:192.168.1.1]/secret",
            # CGNAT (RFC 6598 100.64.0.0/10)
            "https://100.64.0.1/secret",
            "https://100.100.100.200/secret",
            "https://100.127.255.254/secret",
            "https://[::ffff:100.64.0.1]/secret",
            # IPv6 ULA, deprecated site-local (fec0::/10), link-local, multicast, NAT64, 6to4, Teredo, unspecified
            "https://[fc00::1]/secret",
            "https://[fd12:3456:789a::1]/secret",
            "https://[fec0::1]/secret",
            "https://[fe80::1]/secret",
            "https://[fe80::1%25eth0]/secret",
            "https://[ff02::1]/secret",
            "https://[::]/secret",
            "https://[64:ff9b::10.0.0.1]/secret",
            "https://[2002:0a00:0001::1]/secret",
            "https://[2001:0::1]/secret",
            # Multicast, reserved, documentation, benchmarking, trailing dot, non-canonical IPv4
            "https://224.0.0.1/secret",
            "https://240.0.0.1/secret",
            "https://255.255.255.255/secret",
            "https://192.0.2.1/secret",
            "https://198.18.0.1/secret",
            "https://1.1.1.1./secret",
            "https://012.0.0.1/secret",
            "https://0x7f000001/secret",
            "https://2130706433/secret",
            "https://10.1/secret",
            "https://127.1/secret",
            "https://169.254.43518/secret",
            # Non-ASCII / fullwidth / IDNA Unicode dot smuggling
            "https://10.0.0.\uff11/secret",
            "https://127.0.0.\uff11/secret",
            "https://api.default.svc\u3002/secret",
            "https://metadata.google.internal\uff0e/secret",
            # Internal cluster / local DNS suffixes & single-label hosts
            "https://api.default.svc/secret",
            "https://api.default.svc./secret",
            "https://pg-sylphx-platform-rw.pg-sylphx-platform.svc.cluster.local/secret",
            "https://pg-sylphx-platform-rw.pg-sylphx-platform.svc.cluster.local./secret",
            "https://cluster.local/secret",
            "https://metadata.google.internal/computeMetadata/v1/",
            "https://api.sylphx.internal/v1",
            "https://host.docker.internal/v1",
            "https://printer.local/admin",
            "https://evil.localhost/secret",
            "https://router.home.arpa/config",
            "https://home.arpa/config",
            "https://kubernetes/api",
            "https://metadata/latest",
            # Control characters
            "https://github.com/SylphxAI/sylphx-clients/releases/download\r\n",
            "https://github.com/SylphxAI/sylphx-clients/releases/download\tfoo",
        )
        handler = fetch_mod._SafeRedirectHandler(allow_loopback=False)
        req = urllib.request.Request("https://registry.npmjs.org/@sylphx/cli-linux-x64/0.29.95")
        for target in blocked_targets:
            with self.subTest(target=target):
                with self.assertRaises(ValueError):
                    fetch_mod._validate_url(target, label="fetch URL", allow_loopback=False)
                fake_fp = mock.MagicMock()
                with self.assertRaises(ValueError):
                    handler.redirect_request(req, fake_fp, 302, "Found", {}, target)
                fake_fp.close.assert_called_once()

        # Public domains containing internal tokens as non-suffix labels remain allowed
        for allowed in (
            "https://api.internal.example.com/pkg.tgz",
            "https://cluster.local.example.com/pkg.tgz",
            "https://registry.npmjs.org/@sylphx/cli-linux-x64/-/cli-linux-x64-0.29.95.tgz",
            "https://1.1.1.1/pkg.tgz",
            "https://[2606:50c0:8000::154]/pkg.tgz",
        ):
            with self.subTest(allowed=allowed):
                validated, is_loop = fetch_mod._validate_url(allowed, label="fetch URL", allow_loopback=False)
                self.assertEqual(validated, allowed)
                self.assertFalse(is_loop)

    def test_connect_time_dns_validation_blocks_rebinding_mixed_and_ambient_proxy(self):
        guard = runner._cli_fetch._http_guard
        forbidden_dns_cases = (
            ("rfc1918", [_fake_addrinfo("10.0.0.1")]),
            ("cgnat", [_fake_addrinfo("100.64.0.1")]),
            ("benchmark", [_fake_addrinfo("198.18.0.1")]),
            ("link-local", [_fake_addrinfo("169.254.169.254")]),
            ("loopback", [_fake_addrinfo("127.0.0.1")]),
            ("ula", [_fake_addrinfo("fc00::1")]),
            ("site-local", [_fake_addrinfo("fec0::1")]),
            ("ipv4-mapped-private", [_fake_addrinfo("::ffff:10.0.0.1")]),
            ("ipv4-mapped-loopback", [_fake_addrinfo("::ffff:127.0.0.1")]),
            ("scoped-ipv6", [_fake_addrinfo("fe80::1%eth0")]),
            ("mixed-public-and-private", [_fake_addrinfo("1.1.1.1"), _fake_addrinfo("10.0.0.1")]),
            ("mixed-public-and-loopback", [_fake_addrinfo("1.1.1.1"), _fake_addrinfo("127.0.0.1")]),
        )
        for label, infos in forbidden_dns_cases:
            with self.subTest(label=label):
                with (
                    mock.patch.object(socket, "getaddrinfo", return_value=infos) as mock_gai,
                    mock.patch.object(socket, "socket") as mock_sock,
                    mock.patch.dict(os.environ, {"HTTPS_PROXY": "http://127.0.0.1:9999", "HTTP_PROXY": "http://127.0.0.1:9999"}),
                ):
                    with self.assertRaisesRegex(ValueError, "resolved IP refused"):
                        guard._http_get_bytes(
                            "https://10.0.0.1.nip.io/pkg.tgz",
                            allow_loopback=False,
                            attempts=3,
                        )
                    # Resolves once, fails closed with 0 retries and 0 socket dials
                    self.assertEqual(mock_gai.call_count, 1)
                    mock_sock.assert_not_called()

        # Cleartext HTTP handler refuses non-loopback resolved IP even when allow_loopback=True
        with (
            mock.patch.object(socket, "getaddrinfo", return_value=[_fake_addrinfo("1.1.1.1", 80)]),
            mock.patch.object(socket, "socket") as mock_sock,
        ):
            with self.assertRaisesRegex(ValueError, "non-loopback HTTP"):
                guard._http_get_bytes("http://localhost/pkg.tgz", allow_loopback=True, attempts=2)
            mock_sock.assert_not_called()

        # Direct HTTPHandler refuses cleartext HTTP completely when allow_loopback=False
        with self.assertRaisesRegex(ValueError, "HTTP connections are refused"):
            guard._SafeHTTPHandler(allow_loopback=False).http_open(
                urllib.request.Request("http://127.0.0.1:8080/pkg.tgz")
            )

        # Valid public DNS answer resolves once and connects directly to the pinned sockaddr
        fake_sock = mock.MagicMock()
        with (
            mock.patch.object(socket, "getaddrinfo", return_value=[_fake_addrinfo("140.82.121.4")]) as mock_gai,
            mock.patch.object(socket, "socket", return_value=fake_sock),
        ):
            sock = guard._create_validated_connection(("github.com", 443), 10.0, None, allow_loopback=False)
            self.assertIs(sock, fake_sock)
            self.assertEqual(mock_gai.call_count, 1)
            fake_sock.connect.assert_called_once_with(("140.82.121.4", 443))

    def test_npm_registry_url_and_dist_tarball_reject_private_and_internal_targets(self):
        _, _, sri = _make_cli_tarball(b"#!/bin/sh\nexit 0\n")
        for bad_reg in (
            "https://10.0.0.1",
            "https://100.64.0.1",
            "https://[fc00::1]",
            "https://api.default.svc.cluster.local",
            "https://metadata.google.internal",
        ):
            with self.subTest(bad_reg=bad_reg):
                with self.assertRaises(ValueError):
                    runner.ensure_sylphx_bin(
                        "0.29.95",
                        registry_url=bad_reg,
                        cache_root=self.root / "bad-reg",
                        system_name="Linux",
                        machine_name="x86_64",
                    )

        for label, bad_tarball in (
            ("rfc1918", "https://10.0.0.1/pkg.tgz"),
            ("cgnat", "https://100.64.0.1/pkg.tgz"),
            ("ula", "https://[fc00::1]/pkg.tgz"),
            ("cluster-dns", "https://api.default.svc.cluster.local/pkg.tgz"),
        ):
            with self.subTest(bad_tarball=label):
                reg = _RegistryServer({
                    "/@sylphx/cli-linux-x64/0.29.95": (
                        200,
                        json.dumps({
                            "version": "0.29.95",
                            "dist": {"tarball": bad_tarball, "integrity": sri},
                        }).encode("utf-8"),
                    ),
                })
                self.addCleanup(reg.close)
                with self.assertRaises(ValueError):
                    runner.ensure_sylphx_bin(
                        "0.29.95",
                        registry_url=reg.url,
                        cache_root=self.root / f"bad-tarball-{label}",
                        system_name="Linux",
                        machine_name="x86_64",
                    )

    def test_github_release_redirect_host_allowlist_enforcement(self):
        fetch_mod = runner._cli_fetch
        pinned_handler = fetch_mod._SafeRedirectHandler(
            allow_loopback=False,
            allowed_remote_hosts=fetch_mod.GITHUB_RELEASE_ALLOWED_REDIRECT_HOSTS,
        )
        origin_req = urllib.request.Request(
            "https://github.com/SylphxAI/sylphx-clients/releases/download/v0.29.131/sylphx-cli-linux-x64"
        )
        for ok_target in (
            "https://github.com/SylphxAI/sylphx-clients/releases/download/v0.29.131/sylphx-cli-linux-x64",
            "https://objects.githubusercontent.com/github-production-release-asset-2e65be/123?X-Amz-Signature=ok",
            "https://release-assets.githubusercontent.com/github-production-release-asset/1385625640/id?sp=r&jwt=tok",
            "HTTPS://RELEASE-ASSETS.GITHUBUSERCONTENT.COM:443/asset?sp=r",
        ):
            with self.subTest(ok_target=ok_target):
                redirected = pinned_handler.redirect_request(origin_req, None, 302, "Found", {}, ok_target)
                self.assertEqual(redirected.full_url.lower(), ok_target.lower())

        userinfo_host = "@".join((":".join(("acct", "tok")), "release-assets.githubusercontent.com"))
        for bad_target in (
            "https://raw.githubusercontent.com/attacker/repo/main/bin",
            "https://user-images.githubusercontent.com/attacker/bin",
            "https://evilgithub.com/SylphxAI/sylphx-clients/releases/download/v0.29.131/sylphx-cli-linux-x64",
            "https://github.com.evil.com/SylphxAI/sylphx-clients/releases/download/v0.29.131/sylphx-cli-linux-x64",
            "https://evil-release-assets.githubusercontent.com/asset",
            urlunsplit(("https", userinfo_host, "/asset", "", "")),
            "https://evil.example.com/sylphx-cli-linux-x64",
            "//evil.example.com/sylphx-cli-linux-x64",
            "https://github.com./SylphxAI/sylphx-clients/releases/download/v0.29.131/sylphx-cli-linux-x64",
            "https://release-assets.githubusercontent.com:8443/asset",
            "http://release-assets.githubusercontent.com/asset",
            "https://release-assets.githubusercontent.com/asset#frag",
            "https://10.0.0.1/internal",
            "https://100.64.0.1/internal",
            "https://[fc00::1]/internal",
            "https://api.default.svc.cluster.local/internal",
        ):
            with self.subTest(bad_target=bad_target):
                with self.assertRaises(ValueError):
                    pinned_handler.redirect_request(origin_req, None, 302, "Found", {}, bad_target)

        # End-to-end loopback GitHub Release server redirect enforcement (0 retries on refusal)
        fake_bin = b"#!/bin/sh\necho '{\"diagnostics\":[]}'\nexit 0\n"
        sha512_hex = hashlib.sha512(fake_bin).hexdigest()
        ok_srv = _RegistryServer({
            "/v0.29.131/sylphx-cli-linux-x64": (302, b"", {"Location": "/cdn/sylphx-cli-linux-x64"}),
            "/cdn/sylphx-cli-linux-x64": (200, fake_bin),
        })
        self.addCleanup(ok_srv.close)
        bin_path = runner.ensure_sylphx_bin(
            "0.29.131",
            pinned_linux_x64_sha512=sha512_hex,
            cli_source="github-release",
            github_releases_url=ok_srv.url,
            cache_root=self.root / "gh-redir-ok",
            system_name="Linux",
            machine_name="x86_64",
        )
        self.assertTrue(Path(bin_path).is_file())

        for label, location, pattern in (
            ("unlisted-host", "https://evil.example.com/sylphx-cli-linux-x64", "not allowlisted"),
            ("raw-gh", "https://raw.githubusercontent.com/attacker/repo/main/bin", "not allowlisted"),
            ("rfc1918", "https://10.0.0.1/internal", "non-public IP"),
            ("cgnat", "https://100.64.0.1/internal", "non-public IP"),
            ("cluster-dns", "https://api.default.svc.cluster.local/internal", "internal hostname"),
        ):
            with self.subTest(label=label):
                bad_srv = _RegistryServer({
                    "/v0.29.131/sylphx-cli-linux-x64": (302, b"", {"Location": location}),
                })
                self.addCleanup(bad_srv.close)
                with self.assertRaisesRegex(ValueError, pattern):
                    runner.ensure_sylphx_bin(
                        "0.29.131",
                        pinned_linux_x64_sha512=sha512_hex,
                        cli_source="github-release",
                        github_releases_url=bad_srv.url,
                        cache_root=self.root / f"gh-redir-{label}",
                        system_name="Linux",
                        machine_name="x86_64",
                    )
                self.assertEqual(len(bad_srv.requests), 1)

        # SHA256SUMS redirect to an unlisted host also fails closed with 0 retries
        sums_srv = _RegistryServer({
            "/v0.29.131/SHA256SUMS": (302, b"", {"Location": "https://evil.example.com/SHA256SUMS"}),
        })
        self.addCleanup(sums_srv.close)
        with self.assertRaisesRegex(ValueError, "not allowlisted"):
            runner.ensure_sylphx_bin(
                "0.29.131",
                cli_source="github-release",
                github_releases_url=sums_srv.url,
                cache_root=self.root / "gh-redir-sums",
                system_name="Linux",
                machine_name="aarch64",
            )
        self.assertEqual(len(sums_srv.requests), 1)


if __name__ == "__main__":
    unittest.main()
