#!/usr/bin/env python3
"""run-store: a job hands a file or directory to another job of the same run
through the BuildCache gateway's Turbo door, never GitHub artifact storage.
Every test uses fake values and one local server on 127.0.0.1 that plays the
GitHub OIDC issuer and the gateway."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import pathlib
import random
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / ".github" / "actions" / "run-store" / "run-store.sh"

OIDC_JWT = "fake-oidc-jwt.aaa.bbb"
OIDC_REQUEST_TOKEN = "fake-oidc-request-token"
MINTED = "fake-minted.run.token"
ACCESS_KEY = "fake-caller-access-key"
SECRETS = (OIDC_JWT, OIDC_REQUEST_TOKEN, MINTED, ACCESS_KEY)


def bundle(members: list[tuple[tarfile.TarInfo, bytes | None]]) -> bytes:
    """A gzip tar bundle, as run-store put stores it, from explicit members so a
    test can name one a put would never produce (traversal, link, special)."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for member, data in members:
            tar.addfile(member, io.BytesIO(data) if data is not None else None)
    return gzip.compress(raw.getvalue())


def regular(name: str, data: bytes) -> tuple[tarfile.TarInfo, bytes]:
    member = tarfile.TarInfo(name)
    member.size = len(data)
    member.mode = 0o644
    return member, data


def special(name: str, kind: bytes, linkname: str = "") -> tuple[tarfile.TarInfo, None]:
    member = tarfile.TarInfo(name)
    member.type = kind
    member.linkname = linkname
    member.mode = 0o755 if kind == tarfile.DIRTYPE else 0o644
    return member, None


class ValidateArchiveTest(unittest.TestCase):
    def validate(self, blob: bytes) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as work:
            archive = pathlib.Path(work) / "bundle.tgz"
            archive.write_bytes(blob)
            return subprocess.run(
                [sys.executable, str(SCRIPT.with_name("validate_archive.py")), str(archive), str(archive.parent / "out")],
                capture_output=True,
                text=True,
                check=False,
            )

    def test_accepts_directory_archive_from_put(self) -> None:
        with tempfile.TemporaryDirectory() as work:
            nested = pathlib.Path(work) / "a" / "b"
            nested.mkdir(parents=True)
            (nested / "file.txt").write_text("fixture")
            raw = subprocess.check_output(["tar", "-C", work, "-cf", "-", "."])
        result = self.validate(gzip.compress(raw))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")

    def test_rejects_duplicate_file_destinations(self) -> None:
        for first, second in [("foo", "foo"), ("foo", "./foo"), ("a/b", "a//./b")]:
            with self.subTest(first=first, second=second):
                result = self.validate(bundle([regular(first, b"one"), regular(second, b"two")]))
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(f"duplicate destination {first!r}", result.stderr)

    def test_rejects_duplicate_directory_destinations(self) -> None:
        for first, second, normalized in [("./x/", "x", "x"), ("./", ".", ".")]:
            with self.subTest(first=first, second=second):
                result = self.validate(bundle([special(first, tarfile.DIRTYPE), special(second, tarfile.DIRTYPE)]))
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(f"duplicate destination {normalized!r}", result.stderr)

    def test_rejects_file_directory_collisions_in_both_orders(self) -> None:
        members = [special("x/", tarfile.DIRTYPE), regular("./x", b"fixture")]
        for ordered in (members, members[::-1]):
            with self.subTest(first=ordered[0][0].name):
                result = self.validate(bundle(ordered))
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("duplicate destination 'x'", result.stderr)


class Fake:
    """The OIDC issuer (GET /oidc), the token exchange (POST /v1/tokens/github)
    and the Turbo door (/v8/artifacts/<key>) over an in-memory store."""

    def __init__(self) -> None:
        self.store: dict[str, bytes] = {}
        self.requests: list[tuple[str, str, str | None]] = []
        self.full_body = b'{"error":{}}'
        self.put_mode = "ok"  # ok | dropped | full | too_large
        self.put_statuses: dict[str, int] = {}
        self.failure_headers: dict[str, str] = {}
        self.failed_part: str | None = None
        self.protected = False
        self.put_sizes: list[int] = []
        self.put_commit_delays: dict[str, float] = {}
        self.continued_put_sizes: list[int] = []
        self.retention: dict[str, tuple[int, int]] = {}
        self.omit_retention = False
        self.checksum_override: str | None = None
        self.part_retention_seconds: int | None = None
        self.token_requests: list[dict] = []
        self.read_misses = 0  # answer this many GETs 404 before serving
        self.head_statuses: list[int] = []
        self.oidc_replies = []
        self.mint_replies = []
        self.get_replies = []
        self.part_get_replies = []
        self.lose_put_reply = False
        self.committed_puts = 0
        self.minted = MINTED  # the run token the exchange answers with
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                pass

            def _reply(self, code: int, body: bytes = b"", headers: dict[str, str] | None = None,
                       *, paced: bool = False) -> None:
                self.send_response(code)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                try:
                    self.end_headers()
                    if self.command == "HEAD":
                        return
                    if paced:
                        for offset in range(0, len(body), 512):
                            if offset:
                                time.sleep(0.15)
                            self.wfile.write(body[offset:offset + 512])
                    else:
                        self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _fault(self, replies) -> bool:
                if not replies:
                    return False
                reply = replies.pop(0)
                headers = None
                if isinstance(reply, tuple):
                    reply, headers = reply
                if reply == "timeout":
                    time.sleep(1.2)
                else:
                    self._reply(reply, b"private response body: " + OIDC_REQUEST_TOKEN.encode(), headers)
                return True

            def _key(self) -> str:
                if self.path.startswith("/v1/retained/"):
                    return "retained:" + self.path.split("/v1/retained/", 1)[1].split("?", 1)[0]
                return self.path.split("/v8/artifacts/", 1)[1].split("?", 1)[0]

            def do_GET(self) -> None:
                owner.requests.append(("GET", self.path, self.headers.get("Authorization")))
                if self.path.startswith("/oidc"):
                    assert "audience=sylphx-build-cache" in self.path
                    if self._fault(owner.oidc_replies):
                        return
                    self._reply(200, json.dumps({"value": OIDC_JWT}).encode())
                    return
                if self.headers.get("Authorization") != f"Bearer {MINTED}":
                    self._reply(401)
                    return
                key = self._key()
                if self._fault(owner.get_replies):
                    return
                fault = owner.part_get_replies.pop(0) if key.endswith(".part-0") and owner.part_get_replies else None
                if fault == "no-response":
                    time.sleep(10)
                    return
                if fault == "stalled":
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(owner.store[key])))
                    self.end_headers()
                    self.wfile.write(owner.store[key][:128])
                    time.sleep(10)
                    return
                if isinstance(fault, int):
                    self._reply(fault)
                    return
                if owner.read_misses > 0:
                    owner.read_misses -= 1
                    self._reply(404)
                elif key in owner.store:
                    digest = owner.checksum_override or hashlib.sha256(owner.store[key]).hexdigest()
                    headers = {"x-build-cache-sha256": digest}
                    if key in owner.retention and not owner.omit_retention:
                        days, until = owner.retention[key]
                        headers.update({"x-build-cache-retention-days": str(days), "x-build-cache-retain-until": str(until)})
                    self._reply(200, owner.store[key], headers, paced=fault == "paced")
                else:
                    self._reply(404)

            def do_HEAD(self) -> None:
                owner.requests.append(("HEAD", self.path, self.headers.get("Authorization")))
                headers = {"x-build-cache-scope": "protected" if owner.protected else "dev"}
                if self._key() in owner.retention and not owner.omit_retention:
                    days, until = owner.retention[self._key()]
                    headers.update({"x-build-cache-retention-days": str(days), "x-build-cache-retain-until": str(until)})
                self._reply(owner.head_statuses.pop(0) if owner.head_statuses else 200 if self._key() in owner.store else 404, headers=headers)

            def do_POST(self) -> None:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n))
                owner.token_requests.append(body)
                owner.requests.append(("POST", self.path, self.headers.get("Authorization")))
                if self.path == "/v1/tokens":
                    assert self.headers.get("Authorization") == f"Bearer {ACCESS_KEY}"
                    assert body["cache"] == "ci" and body["access"] == "read"
                else:
                    assert self.headers.get("Authorization") == f"Bearer {OIDC_JWT}"
                if self._fault(owner.mint_replies):
                    return
                base = f"http://127.0.0.1:{owner.port}"
                self._reply(
                    200,
                    json.dumps(
                        {
                            "token": owner.minted,
                            "env": {"TURBO_API": base, "TURBO_TOKEN": owner.minted, "TURBO_TEAM": "ci"},
                        }
                    ).encode(),
                )

            def do_PUT(self) -> None:
                owner.requests.append(("PUT", self.path, self.headers.get("Authorization")))
                key = self._key()
                delay = next((seconds for suffix, seconds in owner.put_commit_delays.items() if key.endswith(suffix)), 0)
                expects_continue = delay and self.headers.get("Expect") == "100-continue"
                if expects_continue:
                    # Opt in only for this request; the other fixtures use HTTP/1.0.
                    self.protocol_version = "HTTP/1.1"
                    self.send_response_only(100)
                    self.end_headers()
                n = int(self.headers["Content-Length"])
                body = self.rfile.read(n)
                owner.put_sizes.append(n)
                if expects_continue:
                    owner.continued_put_sizes.append(len(body))
                if delay:
                    time.sleep(delay)
                if key in owner.put_statuses:
                    self._reply(owner.put_statuses[key])
                    return
                if owner.failed_part and key.endswith(owner.failed_part):
                    self._reply(413, b"body rejected", owner.failure_headers)
                    return
                if (owner.protected or key.startswith("retained:")) and key in owner.store:
                    self._reply(409)
                    return
                if owner.put_mode == "dropped":
                    self._reply(202, b'{"urls":[]}', {"x-build-cache": "dropped"})
                elif owner.put_mode == "full":
                    self._reply(507, owner.full_body, owner.failure_headers)
                elif owner.put_mode == "too_large":
                    self._reply(413, b"private response body: " + MINTED.encode(), owner.failure_headers)
                else:
                    ceiling = self.headers.get("x-build-cache-retention-not-after")
                    days = int(self.headers.get("x-build-cache-retention-days") or 0)
                    if ceiling and int(time.time()) + days * 86400 > int(ceiling):
                        self._reply(400)
                        return
                    owner.store[key] = body
                    owner.committed_puts += 1
                    if owner.lose_put_reply:
                        owner.lose_put_reply = False
                        self.close_connection = True
                        self.connection.shutdown(socket.SHUT_RDWR)
                        self.connection.close()
                        return
                    if self.headers.get("x-build-cache-retention-days"):
                        days = int(self.headers["x-build-cache-retention-days"])
                        seconds = (owner.part_retention_seconds if ".parts-" in key
                                   and owner.part_retention_seconds is not None else days * 86400)
                        owner.retention[key] = (days, int(time.time()) + seconds)
                    self._reply(202, b'{"urls":[]}')

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class RunStoreFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = Fake()
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)

    def tearDown(self) -> None:
        self.fake.close()
        self.tmp.cleanup()

    def run_store(self, mode: str, name: str, path: pathlib.Path, **extra: str) -> tuple[int, str, dict[str, str]]:
        output = self.dir / f"out-{len(self.fake.requests)}-{mode}"
        output.write_text("")
        env = {
            "PATH": os.environ["PATH"],
            # setup-python's shared-library build needs its loader path on
            # self-hosted runners too; keep the fixture's credentials isolated.
            "LD_LIBRARY_PATH": os.environ.get("LD_LIBRARY_PATH", ""),
            "MODE": mode,
            "NAME": name,
            "STORE_PATH": str(path),
            "STORE_RUN_ID": "4242",
            "REPO_ID": "77",
            "REQUIRED": "true",
            "BUILD_CACHE_URL": f"http://127.0.0.1:{self.fake.port}",
            "BUILD_CACHE_NETWORK": "public",
            "ACTIONS_ID_TOKEN_REQUEST_URL": f"http://127.0.0.1:{self.fake.port}/oidc?x=1",
            "ACTIONS_ID_TOKEN_REQUEST_TOKEN": OIDC_REQUEST_TOKEN,
            "GITHUB_OUTPUT": str(output),
            "RUNNER_TEMP": str(self.dir),
            "RUN_STORE_RETRY_DELAY": "0",
        }
        env.update(extra)
        trace = extra.get("RUN_STORE_TEST_TRACE")
        if trace:
            wrapper_dir = self.dir / "python-wrapper"
            wrapper_dir.mkdir(exist_ok=True)
            wrapper = wrapper_dir / "python3"
            wrapper.write_text(
                f"#!{sys.executable}\n"
                "import os, sys\n"
                "if len(sys.argv) > 1 and sys.argv[1].endswith('/curl_retry.py'):\n"
                "    try:\n"
                "        label = sys.argv[sys.argv.index('--label') + 1]\n"
                "        maximum = sys.argv[sys.argv.index('--max-time') + 1]\n"
                "        budget = sys.argv[sys.argv.index('--budget') + 1]\n"
                "        speed = ':'.join(sys.argv[sys.argv.index(opt) + 1] for opt in ('--speed-time', '--speed-limit')) if '--speed-time' in sys.argv else '-'\n"
                "        connect = ':' + sys.argv[sys.argv.index('--connect-timeout') + 1] if '--connect-timeout' in sys.argv else ''\n"
                "    except (ValueError, IndexError):\n"
                "        pass\n"
                "    else:\n"
                "        with open(os.environ['RUN_STORE_TEST_TRACE'], 'a') as output:\n"
                "            output.write(f'{label}:{maximum}:{budget}:{speed}{connect}\\n')\n"
                "os.execv(sys.executable, [sys.executable, *sys.argv[1:]])\n"
            )
            wrapper.chmod(0o755)
            env["PATH"] = f"{wrapper_dir}:{env['PATH']}"
        p = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
        log = p.stdout + p.stderr
        for secret in SECRETS:
            # Only the mask commands may carry a secret.
            for line in log.splitlines():
                if secret in line:
                    self.assertTrue(line.startswith("::add-mask::"), line)
        outputs = dict(line.split("=", 1) for line in output.read_text().splitlines() if "=" in line)
        return p.returncode, log, outputs


class RunStoreTest(RunStoreFixture):
    def test_oidc_deadline_does_not_change_mint_or_transfer_deadlines(self) -> None:
        source = self.dir / "upload.txt"
        source.write_text("payload")
        for index, (overrides, oidc, mint, transfer, head, control_budget, put_budget, get_budget, stall) in enumerate((
            ({}, "30", "10", "60", "30", "120", "120", "120", "15"),
            ({"RUN_STORE_OIDC_MAX_TIME": "45"}, "45", "10", "60", "30", "120", "120", "120", "15"),
            ({"BUILD_CACHE_NETWORK": "cluster"}, "30", "10", "60", "30", "120", "120", "120", "15"),
            ({"BUILD_CACHE_MAX_TIME": "7", "RUN_STORE_REQUEST_MAX_TIME": "17",
              "RUN_STORE_REQUEST_BUDGET": "42", "RUN_STORE_STALL_TIME": "3"},
             "30", "7", "17", "17", "42", "42", "42", "3"),
        )):
            with self.subTest(overrides=overrides):
                trace = self.dir / f"trace-{index}"
                name = f"separate-deadlines-{index}"
                rc, log, _ = self.run_store("put", name, source, RUN_STORE_TEST_TRACE=str(trace), **overrides)
                self.assertEqual(rc, 0, log)
                control = [f"run-store-oidc:{oidc}:{control_budget}:-", f"run-store-mint:{mint}:{control_budget}:-"]
                put = [f"run-store-put:{transfer}:{put_budget}:-:5", f"run-store-head:{head}:{control_budget}:-:5"]
                self.assertEqual(trace.read_text().splitlines(), control + put)
                trace.write_text("")
                rc, log, out = self.run_store(
                    "get", name, self.dir / f"download-{index}", RUN_STORE_TEST_TRACE=str(trace), **overrides
                )
                self.assertEqual(rc, 0, log)
                self.assertEqual(out["found"], "true")
                get = f"run-store-get:{transfer}:{get_budget}:{stall}:1024:5"
                self.assertEqual(trace.read_text().splitlines(), control + [get, get])

    def test_invalid_oidc_deadlines_fall_back_to_thirty_seconds(self) -> None:
        source = self.dir / "upload.txt"
        source.write_text("payload")
        for index, invalid in enumerate(("0", "abc", "-5", "000", "1000", "1.5")):
            with self.subTest(invalid=invalid):
                trace = self.dir / f"invalid-{index}"
                rc, log, _ = self.run_store(
                    "put",
                    f"invalid-{index}",
                    source,
                    RUN_STORE_OIDC_MAX_TIME=invalid,
                    RUN_STORE_TEST_TRACE=str(trace),
                )
                self.assertEqual(rc, 0, log)
                self.assertEqual(trace.read_text().splitlines()[0], "run-store-oidc:30:120:-")

    def test_oidc_timeouts_twice_then_succeeds_without_reminting(self) -> None:
        self.fake.oidc_replies = ["timeout", "timeout"]
        source = self.dir / "upload.txt"
        source.write_text("payload")
        rc, log, _ = self.run_store("put", "retry-oidc", source, RUN_STORE_OIDC_MAX_TIME="1")
        self.assertEqual(rc, 0, log)
        self.assertEqual(sum(path.startswith("/oidc") for _, path, _ in self.fake.requests), 3)
        self.assertEqual(sum(method == "POST" for method, _, _ in self.fake.requests), 1)
        self.assertEqual(log.count("curl_exit=28"), 2)
        for field in ("time_namelookup", "time_connect", "time_appconnect", "time_starttransfer", "time_total", "remote_ip", "http_code"):
            self.assertIn(field + "=", log)
        self.assertNotIn("/oidc", log)
        self.assertNotIn("?x=1", log)

    def test_mint_retries_without_requesting_another_oidc_token(self) -> None:
        self.fake.mint_replies = [503, 429]
        source = self.dir / "upload.txt"
        source.write_text("payload")
        rc, log, _ = self.run_store("put", "retry-mint", source)
        self.assertEqual(rc, 0, log)
        self.assertEqual(sum(path.startswith("/oidc") for _, path, _ in self.fake.requests), 1)
        self.assertEqual(sum(method == "POST" for method, _, _ in self.fake.requests), 3)
        self.assertNotIn("private response body", log)

    def test_oidc_403_is_not_retried_or_exchanged(self) -> None:
        self.fake.oidc_replies = [403]
        rc, log, _ = self.run_store("get", "forbidden", self.dir / "dest")
        self.assertEqual(rc, 1, log)
        self.assertEqual(len(self.fake.requests), 1)
        self.assertIn("http_code=403", log)
        self.assertIn("stop=permanent", log)
        self.assertNotIn("private response body", log)
        self.assertNotIn("?x=1", log)

    def test_oidc_budget_exhaustion_fails_with_safe_diagnostics(self) -> None:
        self.fake.oidc_replies = ["timeout"]
        start = time.monotonic()
        rc, log, _ = self.run_store("get", "budget", self.dir / "dest", RUN_STORE_REQUEST_BUDGET="0.15")
        self.assertEqual(rc, 1, log)
        self.assertLess(time.monotonic() - start, 3)
        self.assertEqual(len(self.fake.requests), 1)
        self.assertIn("stop=budget-exhausted", log)
        self.assertIn("curl exit 28", log)
        self.assertIn("time_total=", log)
        self.assertNotIn("/oidc", log)
        self.assertNotIn("?x=1", log)

    def test_lost_immutable_put_acknowledgement_keeps_one_committed_entry(self) -> None:
        self.fake.protected = True
        self.fake.lose_put_reply = True
        source = self.dir / "upload.txt"
        source.write_text("first immutable payload")
        rc, log, _ = self.run_store("put", "uncertain", source)
        self.assertEqual(rc, 0, log)
        self.assertEqual(sum(method == "PUT" for method, _, _ in self.fake.requests), 2)
        self.assertEqual(self.fake.committed_puts, 1)
        self.assertIn("curl_exit=52", log)
        self.assertIn("an entry already exists; it is kept", log)
        members = tarfile.open(fileobj=io.BytesIO(next(iter(self.fake.store.values()))), mode="r:gz")
        with members:
            self.assertEqual(members.extractfile(source.name).read(), source.read_bytes())

    def test_refused_upload_records_bytes_and_only_safe_response_id(self) -> None:
        src = self.dir / "upload.bin"
        src.write_bytes(os.urandom(512))
        self.fake.put_mode = "too_large"
        self.fake.failure_headers = {"cf-ray": "a5275677b84d2bcd-FRA"}
        rc, log, out = self.run_store("put", "upload", src)
        self.assertNotEqual(rc, 0)
        self.assertIn("packed_bytes=" + out["bytes"], log)
        self.assertIn("HTTP 413", log)
        self.assertIn("response_id=cf-ray:a5275677b84d2bcd-FRA", log)
        self.assertNotIn("private response body", log)
        self.assertEqual(sum(method == "PUT" for method, _, _ in self.fake.requests), 1)

    def test_bad_retained_readback_prevents_root_commit(self) -> None:
        src = self.dir / "data.bin"
        src.write_bytes(os.urandom(4096))
        self.fake.checksum_override = "0" * 64
        rc, log, out = self.run_store("put", "bad", src, RETENTION_DAYS="1", RUN_STORE_PART_BYTES="1024")
        self.assertNotEqual(rc, 0, log)
        self.assertIn("retained readback failed SHA256", log)
        self.assertNotIn("retained:run-store.v1.77.4242.bad", self.fake.store)
        self.assertNotIn("retained_until", out)

    def test_retained_parts_and_root_read_back_the_complete_lifetime(self) -> None:
        src = self.dir / "parts.bin"
        src.write_bytes(os.urandom(4096))
        rc, log, out = self.run_store("put", "retained", src, RETENTION_DAYS="30", RUN_STORE_PART_BYTES="1024")
        self.assertEqual(rc, 0, log)
        self.assertIn("SHA256 and bytes verified", log)
        root = "retained:run-store.v1.77.4242.retained"
        self.assertEqual(self.fake.retention[root][0], 30)
        self.assertEqual(int(out["retained_until"]), self.fake.retention[root][1])
        parts = [k for k in self.fake.retention if k.startswith(root + ".parts-")]
        self.assertGreater(len(parts), 1)
        for part in parts:
            self.assertEqual(self.fake.retention[part][0], 31)
            self.assertGreaterEqual(self.fake.retention[part][1], self.fake.retention[root][1])
        dest = self.dir / "retained-out"
        rc, log, out = self.run_store("get", "retained", dest, RUN_STORE_PART_BYTES="1024")
        self.assertEqual(rc, 0, log)
        self.assertEqual((dest / src.name).read_bytes(), src.read_bytes())

    def test_retained_retry_checks_all_pieces_and_rejects_a_short_component(self) -> None:
        src = self.dir / "parts.bin"
        src.write_bytes(os.urandom(4096))
        args = {"RETENTION_DAYS": "30", "RUN_STORE_PART_BYTES": "1024"}
        rc, log, _ = self.run_store("put", "retry", src, **args)
        self.assertEqual(rc, 0, log)
        root = "retained:run-store.v1.77.4242.retry"
        part = next(k for k in self.fake.retention if k.startswith(root + ".parts-"))
        self.fake.retention[part] = (31, int(time.time()) + 120)
        self.fake.requests.clear()
        for _ in range(2):
            rc, log, _ = self.run_store("put", "retry", src, **args)
            self.assertNotEqual(rc, 0, log)
            self.assertIn("outlives a part", log)
        self.assertTrue(any(method == "GET" and ".parts-" in path for method, path, _ in self.fake.requests))

    def test_interrupted_retained_upload_uses_a_fresh_piece_generation(self) -> None:
        src = self.dir / "parts.bin"
        src.write_bytes(os.urandom(4096))
        args = {"RETENTION_DAYS": "30", "RUN_STORE_PART_BYTES": "1024"}
        self.fake.failed_part = ".part-1"
        rc, log, _ = self.run_store("put", "interrupted", src, **args)
        self.assertNotEqual(rc, 0, log)
        root = "retained:run-store.v1.77.4242.interrupted"
        self.assertNotIn(root, self.fake.store)
        old_parts = list(self.fake.retention)
        for part in old_parts:
            self.fake.retention[part] = (31, int(time.time()) + 120)
        self.fake.failed_part = None
        rc, log, _ = self.run_store("put", "interrupted", src, **args)
        self.assertEqual(rc, 0, log)
        generation = json.loads(self.fake.store[root].split(b"\n", 1)[1])["generation"]
        self.assertTrue(all(generation not in part for part in old_parts))

    def test_retained_retry_and_root_race_keep_original_bytes_and_deadline(self) -> None:
        src = self.dir / "parts.bin"
        src.write_bytes(os.urandom(4096))
        args = {"RETENTION_DAYS": "08", "RUN_STORE_PART_BYTES": "1024"}
        rc, log, initial = self.run_store("put", "repeat", src, **args)
        self.assertEqual(rc, 0, log)
        original = dict(self.fake.store)
        src.write_bytes(os.urandom(4096))
        for raced in (False, True):
            self.fake.requests.clear()
            self.fake.head_statuses = [404] if raced else []
            rc, log, out = self.run_store("put", "repeat", src, **args)
            self.assertEqual(rc, 0, log)
            self.assertEqual(out["retained_until"], initial["retained_until"])
            root = "retained:run-store.v1.77.4242.repeat"
            self.assertEqual(self.fake.store[root], original[root])
            self.assertEqual(self.fake.retention[root][0], 8)
            self.assertTrue(any(method == "GET" and ".parts-" in path
                                for method, path, _ in self.fake.requests))
            if not raced:
                self.assertEqual(self.fake.store, original)
                self.assertFalse(any(method == "PUT" for method, _, _ in self.fake.requests))

    def test_retained_retry_refuses_missing_or_corrupt_pieces(self) -> None:
        src = self.dir / "parts.bin"
        src.write_bytes(os.urandom(4096))
        args = {"RETENTION_DAYS": "1", "RUN_STORE_PART_BYTES": "1024"}
        rc, log, _ = self.run_store("put", "retry-corrupt", src, **args)
        self.assertEqual(rc, 0, log)
        part = next(k for k in self.fake.store if ".parts-" in k)
        original = self.fake.store.pop(part)
        rc, log, _ = self.run_store("put", "retry-corrupt", src, **args)
        self.assertNotEqual(rc, 0, log)
        self.assertIn("is missing (HTTP 404)", log)
        self.fake.store[part] = b"x" * len(original)
        rc, log, _ = self.run_store("put", "retry-corrupt", src, **args)
        self.assertNotEqual(rc, 0, log)
        self.assertIn("incomplete or corrupt parts bundle", log)

    def test_short_piece_lifetime_refuses_root_publication(self) -> None:
        src = self.dir / "parts.bin"
        src.write_bytes(os.urandom(4096))
        self.fake.part_retention_seconds = 120
        rc, log, _ = self.run_store("put", "short", src, RETENTION_DAYS="30", RUN_STORE_PART_BYTES="1024")
        self.assertNotEqual(rc, 0, log)
        self.assertIn("HTTP 400", log)
        self.assertNotIn("retained:run-store.v1.77.4242.short", self.fake.store)

    def test_retained_miss_uses_each_namespace_once(self) -> None:
        self.fake.read_misses = 2
        rc, log, out = self.run_store("get", "missing", self.dir / "dest")
        self.assertEqual(rc, 1, log)
        self.assertIn("no entry", log)
        self.assertEqual(out["found"], "false")
        reads = [path for method, path, _ in self.fake.requests if method == "GET" and not path.startswith("/oidc")]
        self.assertEqual(len(reads), 2)
        self.assertTrue(reads[0].startswith("/v1/retained/"))
        self.assertTrue(reads[1].startswith("/v8/artifacts/"))

    def test_retention_requires_a_server_receipt_and_rejects_invalid_inputs(self) -> None:
        src = self.dir / "archive.zip"
        src.write_bytes(b"fixture")
        for days in ["0", "31", "-1", "7days"]:
            rc, log, _ = self.run_store("put", "invalid", src, RETENTION_DAYS=days)
            self.assertNotEqual(rc, 0)
            self.assertFalse(self.fake.requests)
        self.fake.omit_retention = True
        rc, log, _ = self.run_store("put", "unsupported", src, RETENTION_DAYS="30")
        self.assertNotEqual(rc, 0)
        self.assertIn("did not confirm retention-days=30", log)

    def test_manual_retrieval_uses_only_the_callers_read_grant(self) -> None:
        src = self.dir / "archive.zip"
        src.write_bytes(b"fixture")
        rc, log, _ = self.run_store("put", "manual", src, RETENTION_DAYS="30")
        self.assertEqual(rc, 0, log)
        self.fake.requests.clear()
        dest = self.dir / "manual-out"
        rc, log, _ = self.run_store("get", "manual", dest, RUN_STORE_MANUAL="true", SYLPHX_API_KEY=ACCESS_KEY)
        self.assertEqual(rc, 0, log)
        self.assertEqual((dest / src.name).read_bytes(), b"fixture")
        self.assertEqual(self.fake.token_requests[-1]["access"], "read")
        self.assertFalse(any("oidc" in path for _, path, _ in self.fake.requests))
        self.assertNotIn("::add-mask::", log)
        for secret in SECRETS:
            self.assertNotIn(secret, log)

    def test_integrity_failure_and_existing_links_leave_destination_untouched(self) -> None:
        src = self.dir / "archive.zip"
        src.write_bytes(b"fixture")
        rc, log, _ = self.run_store("put", "safe", src, RETENTION_DAYS="30")
        self.assertEqual(rc, 0, log)
        self.fake.checksum_override = "0" * 64
        dest = self.dir / "not-adopted"
        rc, log, _ = self.run_store("get", "safe", dest)
        self.assertNotEqual(rc, 0)
        self.assertFalse(dest.exists())
        self.fake.checksum_override = None
        dest.mkdir()
        outside = self.dir / "outside"
        outside.write_bytes(b"keep")
        (dest / src.name).symlink_to(outside)
        rc, log, _ = self.run_store("get", "safe", dest)
        self.assertNotEqual(rc, 0)
        self.assertEqual(outside.read_bytes(), b"keep")

    def test_destination_ancestor_symlink_is_refused_before_creating_files(self) -> None:
        self.stage_bundle("ancestor", bundle([regular("inner.txt", b"fixture")]))
        outside = self.dir / "outside-directory"
        outside.mkdir()
        link = self.dir / "link"
        link.symlink_to(outside, target_is_directory=True)
        rc, log, out = self.run_store("get", "ancestor", link / "nested")
        self.assertNotEqual(rc, 0, log)
        self.assertEqual(out["found"], "false")
        self.assertFalse((outside / "nested").exists())

    def test_response_diagnostics_refuse_arbitrary_header_content(self) -> None:
        src = self.dir / "upload.bin"
        src.write_bytes(b"fixture")
        self.fake.put_mode = "too_large"
        self.fake.failure_headers = {"x-request-id": MINTED, "cf-ray": "Bearer " + MINTED}
        rc, log, _ = self.run_store("put", "upload", src)
        self.assertNotEqual(rc, 0)
        self.assertIn("response_id=unavailable", log)
        self.assertNotIn("private response body", log)

    def test_parts_manifest_last_roundtrip_below_each_request_limit(self) -> None:
        src = self.dir / "parts.bin"
        src.write_bytes(os.urandom(4096))
        rc, log, _ = self.run_store("put", "parts", src, RUN_STORE_PART_BYTES="1024")
        self.assertEqual(rc, 0, log)
        key = "run-store.v1.77.4242.parts"
        self.assertTrue(self.fake.store[key].startswith(b"ci-run-store-parts-v2\n"))
        self.assertTrue(all(size <= 1024 for size in self.fake.put_sizes))
        puts = [path for method, path, _ in self.fake.requests if method == "PUT"]
        self.assertEqual(puts[-1], "/v8/artifacts/" + key)
        dest = self.dir / "parts-out"
        rc, log, out = self.run_store("get", "parts", dest, RUN_STORE_PART_BYTES="1024")
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["found"], "true")
        self.assertEqual((dest / src.name).read_bytes(), src.read_bytes())

    def test_large_repeats_replace_dev_and_preserve_protected_root(self) -> None:
        src = self.dir / "parts.bin"
        src.write_bytes(os.urandom(4096))
        rc, log, _ = self.run_store("put", "parts", src, RUN_STORE_PART_BYTES="1024")
        self.assertEqual(rc, 0, log)
        src.write_bytes(os.urandom(4096))
        rc, log, _ = self.run_store("put", "parts", src, RUN_STORE_PART_BYTES="1024")
        self.assertEqual(rc, 0, log)
        dest = self.dir / "dev-repeat-out"
        rc, log, _ = self.run_store("get", "parts", dest, RUN_STORE_PART_BYTES="1024")
        self.assertEqual(rc, 0, log)
        self.assertEqual((dest / src.name).read_bytes(), src.read_bytes())
        self.fake.protected = True
        retained = dict(self.fake.store)
        puts = len(self.fake.put_sizes)
        src.write_bytes(os.urandom(4096))
        rc, log, _ = self.run_store("put", "parts", src, RUN_STORE_PART_BYTES="1024")
        self.assertEqual(rc, 0, log)
        self.assertEqual(self.fake.store, retained)
        self.assertEqual(len(self.fake.put_sizes), puts)

    def test_missing_or_corrupt_part_never_unpacks(self) -> None:
        src = self.dir / "parts.bin"
        src.write_bytes(os.urandom(4096))
        rc, log, _ = self.run_store("put", "parts", src, RUN_STORE_PART_BYTES="1024")
        self.assertEqual(rc, 0, log)
        key = next(k for k in self.fake.store if k.endswith(".part-1"))
        original = self.fake.store.pop(key)
        dest = self.dir / "missing-out"
        rc, log, out = self.run_store("get", "parts", dest, RUN_STORE_PART_BYTES="1024")
        self.assertNotEqual(rc, 0)
        self.assertEqual(out["found"], "false")
        self.assertEqual(out["unavailable"], "false")
        self.assertIn("bundle part 1 is missing (HTTP 404)", log)
        self.assertFalse(dest.exists())
        self.fake.store[key] = b"x" * len(original)
        dest = self.dir / "corrupt-out"
        rc, log, out = self.run_store("get", "parts", dest, RUN_STORE_PART_BYTES="1024")
        self.assertNotEqual(rc, 0)
        self.assertIn("corrupt parts bundle", log)
        self.assertFalse(dest.exists())

    def test_progressing_part_outlives_the_stall_window(self) -> None:
        src = self.dir / "paced.bin"
        src.write_bytes(os.urandom(8192))
        args = {"RUN_STORE_PART_BYTES": "4096"}
        rc, log, _ = self.run_store("put", "paced", src, **args)
        self.assertEqual(rc, 0, log)
        self.fake.part_get_replies = ["paced"]
        dest = self.dir / "paced-out"
        rc, log, out = self.run_store("get", "paced", dest, RUN_STORE_STALL_TIME="1", **args)
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["found"], "true")
        self.assertEqual((dest / src.name).read_bytes(), src.read_bytes())
        self.assertNotIn("curl_exit=28", log)

    def test_stalled_part_is_retried_without_adopting_partial_bytes(self) -> None:
        src = self.dir / "retried.bin"
        src.write_bytes(os.urandom(4096))
        args = {"RUN_STORE_PART_BYTES": "1024"}
        rc, log, _ = self.run_store("put", "retried", src, **args)
        self.assertEqual(rc, 0, log)
        self.fake.part_get_replies = ["stalled"]
        dest = self.dir / "retry-out"
        rc, log, out = self.run_store("get", "retried", dest, RUN_STORE_STALL_TIME="1", RUN_STORE_RETRY_DELAY="0.1", **args)
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["found"], "true")
        self.assertEqual((dest / src.name).read_bytes(), src.read_bytes())
        self.assertIn("curl_exit=28", log)
        self.assertIn("http_code=200 stop=retry", log)
        self.assertRegex(log, r"retry_in=0\.(10[0-9]|11[0-9]|12[0-5])s")

    def test_unavailable_part_is_not_missing(self) -> None:
        src = self.dir / "unavailable.bin"
        src.write_bytes(os.urandom(4096))
        args = {"RUN_STORE_PART_BYTES": "1024"}
        rc, log, _ = self.run_store("put", "unavailable", src, **args)
        self.assertEqual(rc, 0, log)
        for fault, required, status in (("no-response", "true", 1), ("stalled", "false", 0), (503, "true", 1)):
            with self.subTest(fault=fault, required=required):
                self.fake.part_get_replies = [fault] * 5
                dest = self.dir / f"unavailable-{fault}"
                rc, log, out = self.run_store(
                    "get", "unavailable", dest, REQUIRED=required, RUN_STORE_STALL_TIME="1",
                    RUN_STORE_REQUEST_ATTEMPTS="5", **args
                )
                self.assertEqual(rc, status, log)
                self.assertEqual(out["found"], "false")
                self.assertEqual(out["unavailable"], "true")
                self.assertIn("store unavailable (reading bundle part 0", log)
                self.assertNotIn("is missing", log)
                self.assertFalse(dest.exists())

    def test_failed_part_never_commits_root_manifest(self) -> None:
        src = self.dir / "parts.bin"
        src.write_bytes(os.urandom(4096))
        self.fake.failed_part = ".part-1"
        rc, log, _ = self.run_store("put", "parts", src, RUN_STORE_PART_BYTES="1024")
        self.assertNotEqual(rc, 0)
        self.assertNotIn("run-store.v1.77.4242.parts", self.fake.store)
        self.assertIn("request_bytes=1024", log)

    def test_new_attempt_publishes_after_interrupted_immutable_upload(self) -> None:
        src = self.dir / "index.html"
        src.write_bytes(random.Random(1).randbytes(4096))
        self.fake.protected = True
        self.fake.failed_part = ".part-1"
        key = "run-store.v1.77.4242.site-dist"
        args = {"RUN_STORE_PART_BYTES": "1024", "REQUIRED": "false"}
        rc, log, _ = self.run_store("put", "site-dist", src, GITHUB_RUN_ATTEMPT="1", **args)
        self.assertEqual(rc, 1, log)
        self.assertNotIn(key, self.fake.store)
        self.assertEqual(len(self.fake.store), 1)
        orphan_key, orphan_bytes = next(iter(self.fake.store.items()))
        self.assertRegex(orphan_key, r"\.parts-[0-9a-f]{32}\.part-0$")

        self.fake.failed_part = None
        payload = random.Random(2).randbytes(4096)
        src.write_bytes(payload)
        self.fake.requests.clear()
        rc, log, out = self.run_store("put", "site-dist", src, GITHUB_RUN_ATTEMPT="2", **args)
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["key"], key)
        generation = json.loads(self.fake.store[key].split(b"\n", 1)[1])["generation"]
        new_part = f"{key}.parts-{generation}.part-0"
        self.assertNotEqual(new_part, orphan_key)
        self.assertEqual(self.fake.store[orphan_key], orphan_bytes)
        puts = [path for method, path, _ in self.fake.requests if method == "PUT"]
        self.assertIn(f"/v8/artifacts/{new_part}", puts)
        self.assertEqual(puts[-1], f"/v8/artifacts/{key}")

        dest = self.dir / "published"
        rc, log, out = self.run_store("get", "site-dist", dest, GITHUB_RUN_ATTEMPT="9", **args)
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["found"], "true")
        self.assertEqual((dest / src.name).read_bytes(), payload)

    def test_identical_orphan_part_replays_but_differing_part_fails(self) -> None:
        src = self.dir / "parts.bin"
        src.write_bytes(random.Random(3).randbytes(4096))
        self.fake.protected = True
        root = "run-store.v1.77.4242.parts"
        args = {"RUN_STORE_PART_BYTES": "1024", "REQUIRED": "false"}
        self.fake.failed_part = ".part-1"
        rc, log, _ = self.run_store("put", "parts", src, **args)
        self.assertEqual(rc, 1, log)
        key, original = next(iter(self.fake.store.items()))
        self.fake.store[key] = b"incorrect part"
        self.fake.failed_part = None
        rc, log, _ = self.run_store("put", "parts", src, **args)
        self.assertEqual(rc, 1, log)
        self.assertIn("HTTP 409: the immutable part differs", log)
        self.assertNotIn(root, self.fake.store)
        self.fake.store[key] = original
        rc, log, _ = self.run_store("put", "parts", src, **args)
        self.assertEqual(rc, 0, log)
        self.assertIn(root, self.fake.store)

    def test_manifest_commit_failure_is_never_success(self) -> None:
        src = self.dir / "parts.bin"
        src.write_bytes(random.Random(4).randbytes(4096))
        for status in (409, 413, 503):
            with self.subTest(status=status):
                name = f"commit-{status}"
                key = f"run-store.v1.77.4242.{name}"
                self.fake.put_statuses[key] = status
                rc, log, out = self.run_store("put", name, src, RUN_STORE_PART_BYTES="1024", REQUIRED="false")
                self.assertEqual(rc, 1, log)
                self.assertIn(f"HTTP {status}", log)
                self.assertEqual(out["unavailable"], str(status == 503).lower())
                self.assertNotIn(key, self.fake.store)
                self.assertTrue(any(k.startswith(key + ".parts-") for k in self.fake.store))

    def test_manifest_race_requires_the_existing_graph_to_be_readable(self) -> None:
        src = self.dir / "parts.bin"
        src.write_bytes(random.Random(5).randbytes(4096))
        self.fake.protected = True
        root = "run-store.v1.77.4242.race"
        args = {"RUN_STORE_PART_BYTES": "1024", "REQUIRED": "false"}
        rc, log, _ = self.run_store("put", "race", src, **args)
        self.assertEqual(rc, 0, log)
        committed = dict(self.fake.store)
        # Miss the early HEAD to simulate a root committed by another producer.
        self.fake.head_statuses = [404]
        rc, log, _ = self.run_store("put", "race", src, **args)
        self.assertEqual(rc, 0, log)
        self.assertIn("an entry already exists; it is kept", log)
        self.assertEqual(self.fake.store, committed)
        del self.fake.store[next(k for k in committed if k.endswith(".part-0"))]
        # Neither an existing HEAD nor a raced PUT 409 proves the graph is valid.
        for raced in (False, True):
            with self.subTest(raced=raced):
                self.fake.head_statuses = [404] if raced else []
                rc, log, _ = self.run_store("put", "race", src, GITHUB_RUN_ATTEMPT="2", **args)
                self.assertEqual(rc, 1, log)
                self.assertIn("bundle part 0 is missing (HTTP 404)", log)
                self.assertEqual(self.fake.store[root], committed[root])

    def test_manifest_bounds_refuse_unbounded_part_fetches(self) -> None:
        key = "run-store.v1.77.4242.invalid"
        self.fake.store[key] = b"ci-run-store-parts-v1\n" + json.dumps({
            "parts": 10001, "size": 1, "sha256": "0" * 64}).encode()
        rc, log, _ = self.run_store("get", "invalid", self.dir / "dest")
        self.assertNotEqual(rc, 0)
        self.assertIn("invalid parts manifest", log)
        self.assertFalse(any(".part-" in path for _, path, _ in self.fake.requests))

    def test_existing_cloud_parts_wire_format_is_readable(self) -> None:
        key = "run-store.v1.77.4242.cloud"
        data = bundle([regular("fixture.txt", b"existing client bytes")])
        self.fake.store[key] = b"ci-run-store-parts-v1\n" + json.dumps({
            "parts": 2, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}).encode() + b"\n"
        self.fake.store[key + ".part-0"] = data[:50]
        self.fake.store[key + ".part-1"] = data[50:]
        dest = self.dir / "cloud-out"
        rc, log, _ = self.run_store("get", "cloud", dest)
        self.assertEqual(rc, 0, log)
        self.assertEqual((dest / "fixture.txt").read_bytes(), b"existing client bytes")

    def test_directory_round_trip(self) -> None:
        src = self.dir / "venue"
        (src / "sub").mkdir(parents=True)
        (src / "room.glb").write_bytes(os.urandom(4096))
        (src / "sub" / "lightmap.ktx2").write_text("lm")
        rc, log, out = self.run_store("put", "venue-assets", src)
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["key"], "run-store.v1.77.4242.venue-assets")
        self.assertIn("run-store.v1.77.4242.venue-assets", self.fake.store)
        self.assertIn(("HEAD", "/v8/artifacts/run-store.v1.77.4242.venue-assets", f"Bearer {MINTED}"), self.fake.requests)

        dest = self.dir / "dest"
        rc, log, out = self.run_store("get", "venue-assets", dest)
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["found"], "true")
        self.assertEqual((dest / "room.glb").read_bytes(), (src / "room.glb").read_bytes())
        self.assertEqual((dest / "sub" / "lightmap.ktx2").read_text(), "lm")

    def test_file_lands_under_its_name(self) -> None:
        src = self.dir / "app.apk"
        src.write_bytes(b"apk")
        self.assertEqual(self.run_store("put", "apk", src)[0], 0)
        dest = self.dir / "dl"
        rc, log, _ = self.run_store("get", "apk", dest)
        self.assertEqual(rc, 0, log)
        self.assertEqual((dest / "app.apk").read_bytes(), b"apk")

    def test_get_from_another_run(self) -> None:
        src = self.dir / "web"
        src.mkdir()
        (src / "index.html").write_text("hi")
        self.assertEqual(self.run_store("put", "web-dist", src, STORE_RUN_ID="99")[0], 0)
        rc, log, out = self.run_store("get", "web-dist", self.dir / "d", STORE_RUN_ID="99")
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["key"], "run-store.v1.77.99.web-dist")

    def test_required_miss_fails(self) -> None:
        rc, log, out = self.run_store("get", "nothing", self.dir / "d")
        self.assertEqual(rc, 1)
        self.assertIn("::error::run-store get nothing: no entry run-store.v1.77.4242.nothing", log)
        self.assertEqual(out["found"], "false")

    def test_optional_miss_reports_not_found(self) -> None:
        rc, log, out = self.run_store("get", "nothing", self.dir / "d", REQUIRED="false")
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["found"], "false")
        self.assertIn("::warning::", log)

    def test_transient_server_errors_are_retried(self) -> None:
        src = self.dir / "f.txt"
        src.write_text("x")
        self.assertEqual(self.run_store("put", "f", src)[0], 0)
        self.fake.get_replies = [503, 429]
        rc, log, out = self.run_store("get", "f", self.dir / "d")
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["found"], "true")
        self.assertIn("http_code=503", log)
        self.assertIn("http_code=429", log)

    def test_get_503_retry_after_extends_sleep_through_cli_headers(self) -> None:
        src = self.dir / "f.txt"
        src.write_text("payload")
        self.assertEqual(self.run_store("put", "ra", src)[0], 0)
        self.fake.get_replies = [(503, {"Retry-After": "1"})]
        rc, log, out = self.run_store("get", "ra", self.dir / "d")
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["found"], "true")
        self.assertRegex(log, r"http_code=503 stop=retry retry_in=1\.[0-2][0-9]{2}s")

    def test_public_get_survives_more_than_five_breaker_503s(self) -> None:
        src = self.dir / "f.txt"
        src.write_text("payload")
        self.assertEqual(self.run_store("put", "many-503", src)[0], 0)
        self.fake.get_replies = [503] * 7
        rc, log, out = self.run_store("get", "many-503", self.dir / "d", RUN_STORE_RETRY_DELAY="0.01")
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["found"], "true")
        self.assertIn("attempt=7/15", log)
        delays = [float(line.split("retry_in=")[1][:-1]) for line in log.splitlines() if "stop=retry " in line]
        self.assertEqual(len(delays), 7, log)
        for attempt, delay in enumerate(delays):
            base = 0.01 * 2 ** attempt
            self.assertTrue(base <= delay <= base * 1.25, log)

    def test_put_part_survives_silent_commit_after_continue(self) -> None:
        # A part over 1 MiB makes system curl send Expect: 100-continue.
        part_bytes = 2 * 1024 * 1024
        src = self.dir / "payload.bin"
        payload = os.urandom(part_bytes + 4096)
        src.write_bytes(payload)
        key = "run-store.v1.77.4242.slow-commit"
        # Leave room for curl to average the upload burst before detecting low speed.
        self.fake.put_commit_delays[".part-0"] = 12
        args = {"RUN_STORE_PART_BYTES": str(part_bytes), "RUN_STORE_STALL_TIME": "2"}
        rc, log, out = self.run_store(
            "put", "slow-commit", src, RUN_STORE_REQUEST_MAX_TIME="20", RUN_STORE_REQUEST_BUDGET="20", **args
        )
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["unavailable"], "false")
        self.assertNotIn("curl_exit=28", log)
        self.assertEqual(self.fake.continued_put_sizes, [part_bytes])
        part_requests = [(method, path) for method, path, _ in self.fake.requests if path.endswith(".part-0")]
        part_path = part_requests[0][1]
        self.assertTrue(part_path.startswith(f"/v8/artifacts/{key}.parts-"))
        self.assertEqual(part_requests, [("PUT", part_path), ("HEAD", part_path)])

        dest = self.dir / "readback"
        rc, log, out = self.run_store("get", "slow-commit", dest, **args)
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["found"], "true")
        self.assertEqual((dest / src.name).read_bytes(), payload)

    def test_put_part_without_final_response_exhausts_retry_budget(self) -> None:
        part_bytes = 2 * 1024 * 1024
        src = self.dir / "payload.bin"
        src.write_bytes(os.urandom(part_bytes + 4096))
        key = "run-store.v1.77.4242.no-commit-ack"
        self.fake.put_commit_delays[".part-0"] = 12
        start = time.monotonic()
        rc, log, out = self.run_store(
            "put", "no-commit-ack", src, RUN_STORE_PART_BYTES=str(part_bytes),
            RUN_STORE_REQUEST_MAX_TIME="1", RUN_STORE_REQUEST_BUDGET="2.5"
        )
        self.assertEqual(rc, 1, log)
        self.assertLess(time.monotonic() - start, 8, log)
        self.assertEqual(out["unavailable"], "true")
        self.assertIn("store unavailable", log)
        self.assertIn("curl exit 28", log)
        self.assertRegex(log, r"network run-store-put: attempt=1/15 curl_exit=28 .*http_code=100 stop=retry")
        self.assertRegex(log, r"network run-store-put: .*curl_exit=28 .*stop=budget-exhausted")
        self.assertGreaterEqual(self.fake.continued_put_sizes.count(part_bytes), 2)
        puts = {path for method, path, _ in self.fake.requests if method == "PUT"}
        self.assertEqual(len(puts), 1)
        self.assertRegex(puts.pop(), rf"^/v8/artifacts/{key}\.parts-[0-9a-f]{{32}}\.part-0$")
        self.assertNotIn(key, self.fake.store)

    def test_accepted_put_survives_transient_head_503_without_resending_upload(self) -> None:
        src = self.dir / "f.txt"
        src.write_text("x")
        self.fake.head_statuses = [503, 200]
        rc, log, _ = self.run_store("put", "f", src)
        self.assertEqual(rc, 0, log)
        self.assertEqual(sum(r[0] == "PUT" for r in self.fake.requests), 1)
        self.assertEqual(sum(r[0] == "HEAD" for r in self.fake.requests), 2)

    def test_persistent_head_503_fails_after_bounded_reads(self) -> None:
        src = self.dir / "f.txt"
        src.write_text("x")
        self.fake.head_statuses = [503] * 5
        rc, log, out = self.run_store("put", "f", src)
        self.assertEqual(rc, 1, log)
        self.assertIn("store unavailable", log)
        self.assertEqual(out["unavailable"], "true")
        self.assertEqual(sum(r[0] == "PUT" for r in self.fake.requests), 1)
        self.assertEqual(sum(r[0] == "HEAD" for r in self.fake.requests), 5)

    def test_head_auth_failure_is_not_retried(self) -> None:
        src = self.dir / "f.txt"
        src.write_text("x")
        self.fake.head_statuses = [403, 200]
        rc, log, _ = self.run_store("put", "f", src)
        self.assertEqual(rc, 1, log)
        self.assertIn("HTTP 403", log)
        self.assertEqual(sum(r[0] == "PUT" for r in self.fake.requests), 1)
        self.assertEqual(sum(r[0] == "HEAD" for r in self.fake.requests), 1)

    def test_dropped_write_fails_the_put(self) -> None:
        src = self.dir / "f.txt"
        src.write_text("x")
        self.fake.put_mode = "dropped"
        rc, log, _ = self.run_store("put", "f", src)
        self.assertEqual(rc, 1)
        self.assertIn("dropped the write", log)
        self.assertEqual(sum(1 for r in self.fake.requests if r[0] == "PUT"), 1)

    def test_protected_rerun_keeps_the_first_entry(self) -> None:
        src = self.dir / "f.txt"
        src.write_text("x")
        self.fake.protected = True
        key = "run-store.v1.77.4242.f"
        self.fake.store[key] = bundle([regular(src.name, b"first bytes")])
        original = self.fake.store[key]
        rc, log, _ = self.run_store("put", "f", src)
        self.assertEqual(rc, 0, log)
        self.assertIn("an entry already exists; it is kept", log)
        self.assertEqual(self.fake.store[key], original)
        self.fake.store[key] = b"not a valid bundle"
        rc, log, _ = self.run_store("put", "f", src, REQUIRED="false")
        self.assertEqual(rc, 1, log)
        self.assertIn("corrupt gzip archive", log)

    def test_no_oidc_fails_without_retry(self) -> None:
        src = self.dir / "f.txt"
        src.write_text("x")
        rc, log, _ = self.run_store("put", "f", src, ACTIONS_ID_TOKEN_REQUEST_URL="")
        self.assertEqual(rc, 1)
        self.assertIn("id-token: write", log)
        self.assertEqual(self.fake.requests, [])

    def test_oversize_bundle_is_refused_before_upload(self) -> None:
        src = self.dir / "big.bin"
        src.write_bytes(os.urandom(8192))
        rc, log, _ = self.run_store("put", "big", src, RUN_STORE_MAX_BYTES="1000")
        self.assertEqual(rc, 1)
        self.assertIn("over the gateway's 1000", log)
        self.assertFalse(any(r[0] == "PUT" for r in self.fake.requests))

    def test_bad_name_is_refused(self) -> None:
        rc, log, _ = self.run_store("put", "a/b", self.dir)
        self.assertEqual(rc, 1)
        self.assertIn("name must be", log)

    def test_minted_token_over_8192_is_refused(self) -> None:
        self.fake.minted = "t" * 8193
        src = self.dir / "f.txt"
        src.write_text("x")
        rc, log, _ = self.run_store("put", "f", src)
        self.assertEqual(rc, 1)
        self.assertIn("token exchange: invalid response", log)

    def stage_bundle(self, name: str, blob: bytes) -> None:
        self.fake.store[f"run-store.v1.77.4242.{name}"] = blob

    def test_path_traversal_is_refused_before_writing(self) -> None:
        self.stage_bundle("evil", bundle([regular("../escaped.txt", b"pwn"), regular("bad/r00t.txt", b"pwn")]))
        dest = self.dir / "d"
        rc, log, out = self.run_store("get", "evil", dest)
        self.assertEqual(rc, 1)
        self.assertIn("refusing to unpack run-store.v1.77.4242.evil: unsafe archive member", log)
        self.assertFalse((self.dir / "escaped.txt").exists())
        self.assertFalse(dest.exists())
        self.assertEqual(out["found"], "false")

    def test_symlink_member_is_refused_before_writing(self) -> None:
        self.stage_bundle(
            "link",
            bundle([special("evil", tarfile.SYMTYPE, "/etc"), regular("evil/pwned.txt", b"pwn")]),
        )
        dest = self.dir / "d"
        rc, log, _ = self.run_store("get", "link", dest)
        self.assertEqual(rc, 1)
        self.assertIn("unsafe archive member: symlink 'evil' -> '/etc'", log)
        self.assertFalse(dest.exists())

    def test_hardlink_member_is_refused_before_writing(self) -> None:
        self.stage_bundle(
            "hard",
            bundle([regular("target", b"safe"), special("hard", tarfile.LNKTYPE, "/etc/passwd")]),
        )
        rc, log, _ = self.run_store("get", "hard", self.dir / "d")
        self.assertEqual(rc, 1)
        self.assertIn("unsafe archive member: hardlink 'hard' -> '/etc/passwd'", log)

    def test_absolute_path_is_refused_before_writing(self) -> None:
        self.stage_bundle("abs", bundle([regular("/etc/evil", b"pwn")]))
        rc, log, _ = self.run_store("get", "abs", self.dir / "d")
        self.assertEqual(rc, 1)
        self.assertIn("unsafe archive member: absolute path '/etc/evil'", log)

    def test_special_file_is_refused_before_writing(self) -> None:
        self.stage_bundle("spec", bundle([special("pipe", tarfile.FIFOTYPE)]))
        rc, log, _ = self.run_store("get", "spec", self.dir / "d")
        self.assertEqual(rc, 1)
        self.assertIn("unsafe archive member: special file 'pipe'", log)

    def test_safe_junit_bundle_still_fetches(self) -> None:
        self.stage_bundle(
            "junit",
            bundle([special("results/", tarfile.DIRTYPE), regular("results/junit.xml", b"<testsuite/>")]),
        )
        dest = self.dir / "d"
        rc, log, out = self.run_store("get", "junit", dest)
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["found"], "true")
        self.assertEqual((dest / "results" / "junit.xml").read_bytes(), b"<testsuite/>")

    def test_empty_action_inputs_inherit_runner_cluster_build_cache_env(self) -> None:
        import yaml

        action = yaml.safe_load((SCRIPT.parent / "action.yml").read_text())
        self.assertEqual(action["inputs"]["build-cache-url"]["default"], "")
        self.assertEqual(action["inputs"]["build-cache-network"]["default"], "")
        step_env = action["runs"]["steps"][0]["env"]
        self.assertNotIn("BUILD_CACHE_URL", step_env)
        self.assertNotIn("BUILD_CACHE_NETWORK", step_env)
        self.assertEqual(step_env["INPUT_BUILD_CACHE_URL"], "${{ inputs.build-cache-url }}")
        self.assertEqual(step_env["INPUT_BUILD_CACHE_NETWORK"], "${{ inputs.build-cache-network }}")

        source = self.dir / "cluster.txt"
        source.write_text("cluster-lan")
        rc, log, _ = self.run_store(
            "put",
            "cluster",
            source,
            BUILD_CACHE_NETWORK="cluster",
            INPUT_BUILD_CACHE_URL="",
            INPUT_BUILD_CACHE_NETWORK="",
        )
        self.assertEqual(rc, 0, log)
        self.assertEqual(self.fake.token_requests[-1]["network"], "cluster")
        self.assertIn("::notice::run-store put cluster: build-cache network=cluster", log)
        self.assertNotIn("http://", log)

    def test_explicit_action_input_overrides_runner_cluster_env(self) -> None:
        source = self.dir / "override.txt"
        source.write_text("override-public")
        rc, log, _ = self.run_store(
            "put",
            "override",
            source,
            BUILD_CACHE_URL="http://127.0.0.1:1",
            BUILD_CACHE_NETWORK="cluster",
            INPUT_BUILD_CACHE_URL=f"http://127.0.0.1:{self.fake.port}",
            INPUT_BUILD_CACHE_NETWORK="",
        )
        self.assertEqual(rc, 0, log)
        self.assertEqual(self.fake.token_requests[-1]["network"], "public")
        self.assertIn("::notice::run-store put override: build-cache network=public", log)
        self.assertNotIn("http://", log)


if __name__ == "__main__":
    unittest.main()
