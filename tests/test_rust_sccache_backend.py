#!/usr/bin/env python3
"""Prove the OIDC-only BuildCache path and cold fallback with local fixtures."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ACTION = pathlib.Path(__file__).resolve().parents[1] / ".github" / "actions" / "rust-sccache"
BACKEND = ACTION / "backend.sh"
START = ACTION / "start.sh"

OIDC_JWT = "fake-oidc-jwt.aaa.bbb"
OIDC_REQUEST_TOKEN = "fake-oidc-request-token"
MINTED = "fake-minted.run.token"
SECRETS = (OIDC_JWT, OIDC_REQUEST_TOKEN, MINTED)

# Leftover runner settings must not select another backend.
LEGACY_ENV = {
    "S3_ACCESS_KEY": "retired-static-key",
    "S3_SECRET_KEY": "retired-static-secret",
    "S3_ENDPOINT": "http://127.0.0.1:1",
    "SCCACHE_BUCKET": "retired-bucket",
    "SCCACHE_GHA_ENABLED": "true",
}
FIELDS = [
    "backend",
    "SCCACHE_BUCKET",
    "SCCACHE_ENDPOINT",
    "SCCACHE_S3_KEY_PREFIX",
    "AWS_ACCESS_KEY_ID",
    "AWS_SESSION_TOKEN",
    "SCCACHE_GHA_ENABLED",
    "SCCACHE_WEBDAV_ENDPOINT",
    "SCCACHE_WEBDAV_TOKEN",
    "SCCACHE_WEBDAV_KEY_PREFIX",
    "SCCACHE_IGNORE_SERVER_IO_ERROR",
]


class Fake:
    """A local OIDC issuer and BuildCache gateway on one port."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.mode = "ok"
        self.oidc_replies = []
        self.mint_replies = []
        self.endpoint = "http://127.0.0.1:9/webdav"
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                pass

            def _reply(self, code: int, body: str) -> None:
                data = body.encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except OSError:  # the client gave up (the timeout cases)
                    pass

            def _record(self) -> bytes:
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                owner.requests.append(
                    {
                        "method": self.command,
                        "path": self.path,
                        "auth": self.headers.get("Authorization"),
                        "ctype": self.headers.get("Content-Type"),
                        "body": body.decode(),
                    }
                )
                return body

            def do_GET(self) -> None:  # the OIDC issuer
                self._record()
                if owner.oidc_replies:
                    self._reply(owner.oidc_replies.pop(0), '{"message":"leaky-body"}')
                    return
                if owner.mode == "oidc-401":
                    self._reply(401, '{"message":"nope"}')
                else:
                    self._reply(200, json.dumps({"value": OIDC_JWT}))

            def do_POST(self) -> None:  # the gateway
                self._record()
                m = owner.mode
                if owner.mint_replies:
                    self._reply(owner.mint_replies.pop(0), '{"message":"leaky-body"}')
                    return
                if m == "ok":
                    self._reply(
                        200,
                        json.dumps(
                            {
                                "token": MINTED,
                                "env": {
                                    "SCCACHE_WEBDAV_ENDPOINT": owner.endpoint,
                                    "SCCACHE_WEBDAV_TOKEN": MINTED,
                                    "SCCACHE_IGNORE_SERVER_IO_ERROR": "1",
                                    "TURBO_TOKEN": MINTED,
                                },
                            }
                        ),
                    )
                elif m == "404":
                    self._reply(404, '{"code":"NOT_FOUND","message":"leaky-body-' + MINTED + '"}')
                elif m == "503":
                    self._reply(503, '{"code":"UNAVAILABLE","message":"leaky-body-' + MINTED + '"}')
                elif m == "bad-json":
                    self._reply(200, "<html>leaky-body-" + MINTED + "</html>")
                elif m == "no-token":
                    self._reply(200, '{"env":{"SCCACHE_WEBDAV_ENDPOINT":"' + owner.endpoint + '"}}')
                elif m == "timeout":
                    time.sleep(3)
                    self._reply(200, "{}")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def oidc_env(self) -> dict[str, str]:
        return {
            "ACTIONS_ID_TOKEN_REQUEST_URL": f"{self.base}/oidc?api-version=2.0",
            "ACTIONS_ID_TOKEN_REQUEST_TOKEN": OIDC_REQUEST_TOKEN,
            "BUILD_CACHE_URL": self.base,
            "BUILD_CACHE_MAX_TIME": "1",
        }

    def gateway_calls(self) -> list[dict]:
        return [r for r in self.requests if r["method"] == "POST"]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def base_env() -> dict[str, str]:
    return {
        "PATH": os.environ["PATH"],
        "KEY_PREFIX": "org-a/repo-a",
        "BUILD_CACHE_RETRY_DELAY": "0",
    }


def choose(env: dict[str, str]) -> tuple[dict[str, str], str]:
    script = f'. "{BACKEND}"\n' + "".join(f'printf "%s=%s\\n" {f} "${{{f}:-}}"\n' for f in FIELDS)
    out = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        env={**base_env(), **env},
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    fields = dict(line.split("=", 1) for line in out.splitlines() if "=" in line and not line.startswith("::"))
    return fields, out


class RustSccacheBackend(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = Fake()
        self.addCleanup(self.fake.close)

    def assertNoSecrets(self, text: str) -> None:
        for s in SECRETS:
            self.assertNotIn(s, text.replace(f"::add-mask::{s}", ""))
        self.assertNotIn("leaky-body", text)

    # --- BuildCache first ---------------------------------------------------

    def test_oidc_and_mint_retry_independently_with_safe_diagnostics(self) -> None:
        self.fake.oidc_replies = [503, 429]
        self.fake.mint_replies = [503, 429]
        script = f'. "{BACKEND}"\nprintf "backend=%s\\n" "$backend"'
        result = subprocess.run(["bash", "-euo", "pipefail", "-c", script],
                                env={**base_env(), **self.fake.oidc_env()}, capture_output=True, text=True, check=True)
        self.assertIn("backend=buildcache", result.stdout)
        self.assertEqual(sum(r["method"] == "GET" for r in self.fake.requests), 3)
        self.assertEqual(len(self.fake.gateway_calls()), 3)
        self.assertEqual(result.stderr.count("stop=retry"), 4)
        self.assertNoSecrets(result.stdout + result.stderr)
        self.assertNotIn("api-version=", result.stderr)
        self.assertNotIn("/oidc", result.stderr)

    def test_buildcache_ignores_retired_backend_settings(self) -> None:
        got, out = choose({**self.fake.oidc_env(), **LEGACY_ENV})
        self.assertEqual(got["backend"], "buildcache")
        self.assertEqual(got["SCCACHE_WEBDAV_ENDPOINT"], self.fake.endpoint)
        self.assertEqual(got["SCCACHE_WEBDAV_TOKEN"], MINTED)
        self.assertEqual(got["SCCACHE_WEBDAV_KEY_PREFIX"], "org-a/repo-a")
        self.assertEqual(got["SCCACHE_IGNORE_SERVER_IO_ERROR"], "1")
        # No other backend's settings ride along.
        self.assertEqual(got["SCCACHE_BUCKET"], "")
        self.assertEqual(got["AWS_ACCESS_KEY_ID"], "")
        self.assertEqual(got["SCCACHE_GHA_ENABLED"], "")
        self.assertNoSecrets(out.split("backend=")[0])

    def test_exchange_follows_the_contract(self) -> None:
        choose(self.fake.oidc_env())
        oidc = next(r for r in self.fake.requests if r["method"] == "GET")
        self.assertEqual(oidc["auth"], f"Bearer {OIDC_REQUEST_TOKEN}")
        self.assertTrue(oidc["path"].startswith("/oidc?api-version=2.0&audience=sylphx-build-cache"), oidc["path"])
        (call,) = self.fake.gateway_calls()
        self.assertEqual(call["path"], "/v1/tokens/github")
        self.assertEqual(call["auth"], f"Bearer {OIDC_JWT}")
        self.assertEqual(call["ctype"], "application/json")
        self.assertEqual(json.loads(call["body"]), {"ttl_seconds": 22500, "network": "public"})

    def test_cluster_network_is_requested(self) -> None:
        choose({**self.fake.oidc_env(), "BUILD_CACHE_NETWORK": "cluster"})
        self.assertEqual(json.loads(self.fake.gateway_calls()[0]["body"])["network"], "cluster")

    def test_empty_action_inputs_inherit_runner_cluster_build_cache_env(self) -> None:
        choose({
            **self.fake.oidc_env(),
            "BUILD_CACHE_NETWORK": "cluster",
            "INPUT_BUILD_CACHE_URL": "",
            "INPUT_BUILD_CACHE_NETWORK": "",
        })
        self.assertEqual(json.loads(self.fake.gateway_calls()[0]["body"])["network"], "cluster")

    def test_explicit_action_input_overrides_runner_cluster_env_without_leaking_cluster(self) -> None:
        choose({
            **self.fake.oidc_env(),
            "BUILD_CACHE_URL": "http://127.0.0.1:1",
            "BUILD_CACHE_NETWORK": "cluster",
            "INPUT_BUILD_CACHE_URL": self.fake.base,
            "INPUT_BUILD_CACHE_NETWORK": "",
        })
        self.assertEqual(json.loads(self.fake.gateway_calls()[0]["body"])["network"], "public")

    def test_both_tokens_are_masked_before_any_other_output(self) -> None:
        _, out = choose(self.fake.oidc_env())
        lines = out.splitlines()
        for s in (OIDC_REQUEST_TOKEN, OIDC_JWT, MINTED):
            self.assertIn(f"::add-mask::{s}", lines)
        masks = [i for i, l in enumerate(lines) if l.startswith("::add-mask::")]
        others = [i for i, l in enumerate(lines) if not l.startswith("::add-mask::")]
        self.assertLess(max(masks), min(others))
        self.assertNoSecrets(out.split("backend=")[0])

    def test_nothing_is_written_to_github_env_or_output(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            files = {n: pathlib.Path(d, n) for n in ("env", "output", "summary")}
            for p in files.values():
                p.touch()
            choose(
                {
                    **self.fake.oidc_env(),
                    "GITHUB_ENV": str(files["env"]),
                    "GITHUB_OUTPUT": str(files["output"]),
                    "GITHUB_STEP_SUMMARY": str(files["summary"]),
                }
            )
            for p in files.values():
                self.assertEqual(p.read_text(), "", p.name)

    # --- fallbacks ---------------------------------------------------------

    def test_no_oidc_compiles_cold_even_with_legacy_settings(self) -> None:
        got, out = choose(LEGACY_ENV)
        self.assertEqual(got["backend"], "none")
        for field in FIELDS[1:]:
            self.assertEqual(got[field], "", field)
        self.assertIn("id-token", out)
        self.assertEqual(self.fake.requests, [])

    def test_only_the_request_url_is_not_enough(self) -> None:
        env = self.fake.oidc_env()
        del env["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]
        got, _ = choose({**env, **LEGACY_ENV})
        self.assertEqual(got["backend"], "none")
        self.assertEqual(self.fake.requests, [])

    def _falls_back(self, mode: str, reason: str) -> None:
        self.fake.mode = mode
        got, out = choose({**self.fake.oidc_env(), **LEGACY_ENV})
        self.assertEqual(got["backend"], "none", mode)
        self.assertEqual(got["SCCACHE_WEBDAV_TOKEN"], "", mode)
        self.assertEqual(got["SCCACHE_WEBDAV_ENDPOINT"], "", mode)
        warnings = [l for l in out.splitlines() if l.startswith("::warning::")]
        self.assertEqual(len(warnings), 1, (mode, warnings))
        self.assertIn(reason, warnings[0], mode)
        self.assertNoSecrets(out)

    def test_gateway_404_falls_back(self) -> None:
        self._falls_back("404", "HTTP 404")

    def test_gateway_503_falls_back(self) -> None:
        self._falls_back("503", "HTTP 503")

    def test_gateway_timeout_falls_back(self) -> None:
        self._falls_back("timeout", "curl exit 28")

    def test_gateway_invalid_json_falls_back(self) -> None:
        self._falls_back("bad-json", "invalid response")

    def test_gateway_reply_without_a_token_falls_back(self) -> None:
        self._falls_back("no-token", "invalid response")

    def test_oidc_refusal_falls_back_without_calling_the_gateway(self) -> None:
        self.fake.mode = "oidc-401"
        got, out = choose({**self.fake.oidc_env(), **LEGACY_ENV})
        self.assertEqual(got["backend"], "none")
        self.assertIn("HTTP 401", out)
        self.assertEqual(self.fake.gateway_calls(), [])
        self.assertNoSecrets(out)

    def test_unreachable_gateway_falls_back(self) -> None:
        env = {**self.fake.oidc_env(), "BUILD_CACHE_URL": "http://127.0.0.1:1"}
        got, out = choose({**env, **LEGACY_ENV})
        self.assertEqual(got["backend"], "none")
        self.assertIn("curl exit 7", out)
        self.assertNoSecrets(out)

    # --- hostile inputs ----------------------------------------------------

    def test_shell_metacharacters_in_inputs_are_refused_or_inert(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            marker = pathlib.Path(d, "pwned")
            for field, bad in (
                ("BUILD_CACHE_URL", f"{self.fake.base}/$(touch {marker})"),
                ("BUILD_CACHE_URL", f"{self.fake.base};touch {marker}"),
                ("BUILD_CACHE_URL", f"{self.fake.base}/`touch {marker}`"),
                ("BUILD_CACHE_URL", f"{self.fake.base}/x y"),
                ("BUILD_CACHE_URL", f"{self.fake.base}/\n::add-mask::x"),
                ("BUILD_CACHE_URL", f"file:///etc/passwd"),
                ("BUILD_CACHE_NETWORK", f"public;touch {marker}"),
                ("BUILD_CACHE_NETWORK", 'public","ttl_seconds":1'),
                ("BUILD_CACHE_NETWORK", ""),
            ):
                self.fake.requests.clear()
                got, out = choose({**self.fake.oidc_env(), **LEGACY_ENV, field: bad})
                self.assertEqual(got["backend"], "none", (field, bad))
                self.assertFalse(marker.exists(), (field, bad))
                self.assertEqual(self.fake.gateway_calls(), [], (field, bad))
                self.assertEqual(len([l for l in out.splitlines() if l.startswith("::warning::")]), 1, (field, bad))

    def test_key_prefix_is_inert(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            marker = pathlib.Path(d, "pwned")
            nasty = f"a$(touch {marker});`touch {marker}` b"
            got, _ = choose({**self.fake.oidc_env(), "KEY_PREFIX": nasty})
            self.assertEqual(got["backend"], "buildcache")
            self.assertEqual(got["SCCACHE_WEBDAV_KEY_PREFIX"], nasty)
            self.assertFalse(marker.exists())

    def test_the_gateway_cannot_inject_through_its_reply(self) -> None:
        self.fake.endpoint = "http://127.0.0.1:9/x\n::set-env name=A::b"
        got, out = choose({**self.fake.oidc_env(), **LEGACY_ENV})
        self.assertEqual(got["backend"], "none")
        self.assertNotIn("::set-env", out)

    def test_action_accepts_only_buildcache_inputs(self) -> None:
        import yaml
        action = yaml.safe_load((ACTION / "action.yml").read_text())
        self.assertEqual(set(action["inputs"]), {"key-prefix", "build-cache-url", "build-cache-network"})
        self.assertIn("buildcache|none", action["outputs"]["backend"]["description"])


class RustSccacheStart(unittest.TestCase):
    """Only a successful server start exports a compiler wrapper."""

    def setUp(self) -> None:
        self.fake = Fake()
        self.addCleanup(self.fake.close)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = pathlib.Path(self.tmp.name)
        self.bin = d / "bin"
        self.bin.mkdir()
        self.log = d / "sccache.log"
        sccache = self.bin / "sccache"
        sccache.write_text(
            "#!/bin/sh\n"
            'case "$1" in\n'
            "  --start-server)\n"
            '    [ -n "$SCCACHE_WEBDAV_ENDPOINT" ] && [ -n "$SCCACHE_WEBDAV_TOKEN" ] || exit 2\n'
            '    echo "start buildcache webdav_token=yes bucket=${SCCACHE_BUCKET:-} gha=${SCCACHE_GHA_ENABLED:-}" >> "$FAKE_LOG"\n'
            '    [ -z "$FAKE_FAIL" ] || exit 1\n'
            "    exit 0;;\n"
            '  --stop-server) echo stop >> "$FAKE_LOG"; exit 0;;\n'
            "esac\n"
        )
        sccache.chmod(0o755)
        self.out = {n: d / n for n in ("env", "output", "summary")}
        for p in self.out.values():
            p.touch()

    def start(self, env: dict[str, str], fail: str = "") -> subprocess.CompletedProcess:
        full = {
            **base_env(),
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "GITHUB_ACTION_PATH": str(ACTION),
            "GITHUB_ENV": str(self.out["env"]),
            "GITHUB_OUTPUT": str(self.out["output"]),
            "GITHUB_STEP_SUMMARY": str(self.out["summary"]),
            "FAKE_LOG": str(self.log),
            "FAKE_FAIL": fail,
            **env,
        }
        return subprocess.run(
            ["bash", "-euo", "pipefail", "-c", f'. "{START}"'], env=full, capture_output=True, text=True, check=True
        )

    def read(self, name: str) -> str:
        return self.out[name].read_text()

    def test_buildcache_runs_and_the_token_stays_in_the_server(self) -> None:
        res = self.start(self.fake.oidc_env())
        self.assertIn("backend=buildcache", self.read("output"))
        self.assertIn("webdav_token=yes", self.log.read_text())
        self.assertIn("RUSTC_WRAPPER=sccache", self.read("env"))
        for name in ("env", "output", "summary"):
            for s in SECRETS:
                self.assertNotIn(s, self.read(name), name)
        self.assertNotIn("WEBDAV", self.read("env"))
        self.assertIn("buildcache", self.read("summary"))
        for s in SECRETS:
            self.assertNotIn(s, res.stderr)
            self.assertNotIn(s, res.stdout.replace(f"::add-mask::{s}", ""))

    def test_server_start_failure_leaves_no_wrapper_and_stops_server(self) -> None:
        self.start({**self.fake.oidc_env(), **LEGACY_ENV}, fail="1")
        self.assertEqual(self.log.read_text(), "start buildcache webdav_token=yes bucket= gha=\nstop\n")
        self.assertEqual(self.read("output"), "backend=none\n")
        self.assertEqual(self.read("env"), "")

    def test_no_oidc_or_gateway_refusal_does_not_start_a_server(self) -> None:
        self.start(LEGACY_ENV)
        self.fake.mode = "404"
        self.start({**self.fake.oidc_env(), **LEGACY_ENV})
        self.assertFalse(self.log.exists())
        self.assertEqual(self.read("output"), "backend=none\n" * 2)
        self.assertEqual(self.read("env"), "")

    def test_action_never_exports_the_webdav_settings_to_the_job(self) -> None:
        for path in (ACTION / "action.yml", START):
            for line in path.read_text().splitlines():
                if "GITHUB_ENV" in line:
                    self.assertNotIn("WEBDAV", line, path.name)

if __name__ == "__main__":
    unittest.main()
