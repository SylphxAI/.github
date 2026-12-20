"""The shared transport's real curl boundary and deterministic retry decisions."""
from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

SHARED = Path(__file__).resolve().parents[1] / ".github/actions/_shared"
sys.path.insert(0, str(SHARED))
import curl_retry as net

SECRET = "synthetic-bearer-secret"
QUERY = "signed-query-sentinel"
BODY = b"private-body-sentinel"


class Endpoint:
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []
        self.redirect_to = None
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                owner.requests.append((self.path, self.headers.get("Authorization")))
                reply = owner.replies.pop(0) if len(owner.replies) > 1 else owner.replies[0]
                headers = {}
                if isinstance(reply, tuple):
                    reply, headers = reply
                if reply == "timeout":
                    time.sleep(0.3)
                    reply = 200
                self.send_response(200 if reply == "unknown-length" else 403 if reply == "403-timeout" else reply)
                if reply == 302:
                    self.send_header("Location", owner.redirect_to)
                for key, value in headers.items():
                    self.send_header(key, value)
                if reply != "unknown-length":
                    self.send_header("Content-Length", str(len(BODY)))
                self.end_headers()
                if reply == "403-timeout":
                    time.sleep(0.3)
                try:
                    self.wfile.write(BODY)
                except OSError:
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/artifact?signature={QUERY}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class CurlRetryTest(unittest.TestCase):
    def fetch(self, replies, policy=None):
        endpoint = Endpoint(replies)
        self.addCleanup(endpoint.close)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / "body"
        log = io.StringIO()
        start = time.monotonic()
        with redirect_stderr(log):
            result = net.request(endpoint.url, path, label="test-read",
                                 headers=("Authorization: Bearer " + SECRET,),
                                 policy=policy or net.Policy(base_delay=0))
        return result, log.getvalue(), endpoint, path, time.monotonic() - start

    def assert_safe_diagnostic(self, log):
        for secret in (SECRET, QUERY, BODY.decode(), "Authorization", "http://", "https://"):
            self.assertNotIn(secret, log)
        for field in net.FIELDS:
            self.assertIn(field + "=", log)

    def test_two_real_timeouts_then_success_keep_private_config_and_replace_partial_output(self):
        result, log, endpoint, path, _ = self.fetch(
            ["timeout", "timeout", 200], net.Policy(budget=2, attempt_time=0.06, base_delay=0.005))
        self.assertEqual(result, net.Result("200", 0))
        self.assertEqual(len(endpoint.requests), 3)
        self.assertEqual(path.read_bytes(), BODY)
        self.assertTrue(all(auth == "Bearer " + SECRET and QUERY in path for path, auth in endpoint.requests))
        self.assertEqual(log.count("curl_exit=28"), 2)
        self.assertIn("remote_ip=127.0.0.1", log)
        self.assert_safe_diagnostic(log)

    def test_permanent_auth_and_missing_entries_are_not_retried(self):
        for code in (400, 401, 403, 404, 410, 422):
            with self.subTest(code=code):
                result, log, endpoint, _, _ = self.fetch([code, 200])
                self.assertEqual(result, net.Result(str(code), 0))
                self.assertEqual(len(endpoint.requests), 1)
                self.assertIn("stop=permanent", log)
                self.assert_safe_diagnostic(log)

    def test_permanent_status_wins_when_the_refusal_body_times_out(self):
        result, log, endpoint, _, _ = self.fetch(
            ["403-timeout", 200], net.Policy(budget=2, attempt_time=0.06, base_delay=0))
        self.assertEqual(result, net.Result("403", 28))
        self.assertEqual(len(endpoint.requests), 1)
        self.assertIn("stop=permanent", log)
        self.assert_safe_diagnostic(log)

    def test_rate_limits_and_server_errors_retry(self):
        result, log, endpoint, path, _ = self.fetch([429, 500, 503, 599, 200])
        self.assertEqual(result, net.Result("200", 0))
        self.assertEqual(len(endpoint.requests), 5)
        self.assertEqual(path.read_bytes(), BODY)
        self.assertEqual(log.count("stop=retry"), 4)
        self.assert_safe_diagnostic(log)

    def test_require_retry_after_affects_only_named_responses_and_opted_in_callers(self):
        default, _, endpoint, _, _ = self.fetch([507, 200])
        self.assertEqual(default, net.Result("200", 0))
        self.assertEqual(len(endpoint.requests), 2)
        policy = net.Policy(attempts=3, base_delay=0, require_retry_after=(507,))
        result, log, endpoint, _, _ = self.fetch([503, 507, 200], policy)
        self.assertEqual(result, net.Result("507", 0))
        self.assertEqual(len(endpoint.requests), 2)
        self.assertIn("stop=missing-retry-after", log)
        self.assert_safe_diagnostic(log)

    def test_deadline_exhaustion_bounds_the_final_inflight_request_and_logs_timings(self):
        result, log, endpoint, _, elapsed = self.fetch(
            ["timeout"], net.Policy(budget=0.12, attempt_time=10, base_delay=0))
        self.assertEqual(result.returncode, 28)
        self.assertEqual(len(endpoint.requests), 1)
        self.assertLess(elapsed, 1.0)
        self.assertIn("stop=budget-exhausted", log)
        self.assert_safe_diagnostic(log)

    def test_only_allowlisted_curl_exits_retry_and_config_is_not_in_argv(self):
        for code in (1, 5, 6, 7, 22, 28, 35, 52, 55, 56, 60, 63):
            with self.subTest(code=code):
                completed = subprocess.CompletedProcess([], code, b"0.001\t0.002\t0.000\t0.003\t0.004\t127.0.0.1\t000")
                with patch.object(net.subprocess, "run", return_value=completed) as run, redirect_stderr(io.StringIO()):
                    net.request("https://example.test/?signature=" + QUERY, "/unused", label="test-read",
                                headers=("Authorization: Bearer " + SECRET,), policy=net.Policy(base_delay=0))
                self.assertEqual(run.call_count, 5 if code in net.TRANSIENT else 1)
                for call in run.call_args_list:
                    args = call.args[0]
                    self.assertEqual(args[:2], ["curl", "-q"])
                    self.assertNotIn(SECRET, " ".join(args))
                    self.assertNotIn(QUERY, " ".join(args))
                    self.assertIn(SECRET.encode(), call.kwargs["input"])
                    self.assertIn(QUERY.encode(), call.kwargs["input"])

    def test_missing_http_status_with_zero_curl_exit_retries(self):
        missing = subprocess.CompletedProcess([], 0, b"")
        success = subprocess.CompletedProcess([], 0, b"0.0\t0.0\t0.0\t0.0\t0.0\t127.0.0.1\t200")
        with patch.object(net.subprocess, "run", side_effect=[missing, success]) as run, \
                redirect_stderr(io.StringIO()) as log:
            result = net.run(["-o", "/unused"], label="test-read", policy=net.Policy(base_delay=0))
        self.assertEqual(result, net.Result("200", 0))
        self.assertEqual(run.call_count, 2)
        self.assertIn("http_code=000 stop=retry", log.getvalue())

    def test_http2_errors_replay_the_same_upload_until_success(self):
        for failures in ((16,), (92,), (28, 92)):
            with self.subTest(failures=failures):
                replies = [subprocess.CompletedProcess([], code, b"") for code in failures]
                replies.append(subprocess.CompletedProcess([], 0,
                    b"0.001\t0.002\t0.000\t0.003\t0.004\t127.0.0.1\t202"))
                args = ["-K", "-", "-X", "PUT", "-T", "/unused"]
                config = b'url = "https://example.test/artifact"\n'
                with patch.object(net.subprocess, "run", side_effect=replies) as run, \
                        patch.object(net.time, "monotonic", return_value=0), \
                        patch.object(net.time, "sleep"), redirect_stderr(io.StringIO()) as log:
                    result = net.run(args, config=config, label="test-put", policy=net.Policy(base_delay=0))
                self.assertEqual(result, net.Result("202", 0))
                self.assertEqual(run.call_count, len(replies))
                self.assertEqual(log.getvalue().count("stop=retry"), len(failures))
                for attempt in run.call_args_list:
                    self.assertEqual(attempt, run.call_args_list[0])
                    self.assertEqual(attempt.kwargs["input"], config)

    def test_permanent_curl_failure_or_http_refusal_stops_on_first_attempt(self):
        for code, status in ((22, "400"), (92, "403"), (28, "404"), (56, "422"), (63, "618")):
            with self.subTest(code=code, status=status):
                completed = subprocess.CompletedProcess([], code,
                    f"0.001\t0.002\t0.000\t0.003\t0.004\t127.0.0.1\t{status}".encode())
                with patch.object(net.subprocess, "run", return_value=completed) as run, \
                        patch.object(net.time, "sleep") as sleep, redirect_stderr(io.StringIO()) as log:
                    result = net.run(["-o", "/unused"], label="test-read")
                self.assertEqual(result, net.Result(status, code))
                self.assertEqual(run.call_count, 1)
                sleep.assert_not_called()
                self.assertIn("stop=permanent", log.getvalue())

    def test_exponential_backoff_has_bounded_jitter_and_five_attempts(self):
        now = [0.0]
        sleeps = []

        def sleep(delay):
            sleeps.append(delay)
            now[0] += delay

        failure = subprocess.CompletedProcess([], 6, b"")
        with patch.object(net.time, "monotonic", side_effect=lambda: now[0]), \
                patch.object(net.time, "sleep", side_effect=sleep), \
                patch.object(net.random, "uniform", return_value=1.125), \
                patch.object(net.subprocess, "run", return_value=failure) as run, redirect_stderr(io.StringIO()) as log:
            result = net.run(["-o", "/unused"], label="test-read")
        self.assertEqual(result.returncode, 6)
        self.assertEqual(run.call_count, 5)
        self.assertEqual(sleeps, [2.25, 4.5, 9, 18])
        self.assertIn("stop=attempts-exhausted", log.getvalue())
        for call in run.call_args_list:
            self.assertLessEqual(call.kwargs["timeout"], 120)

    def test_backoff_never_sleeps_past_deadline(self):
        failure = subprocess.CompletedProcess([], 7, b"")
        with patch.object(net.subprocess, "run", return_value=failure) as run, \
                patch.object(net.time, "sleep") as sleep, redirect_stderr(io.StringIO()) as log:
            net.run(["-o", "/unused"], label="test-read", policy=net.Policy(budget=0.1))
        self.assertEqual(run.call_count, 1)
        sleep.assert_not_called()
        self.assertIn("stop=budget-exhausted", log.getvalue())

    def test_archive_transport_retries_real_timeouts_and_bounds_unknown_length_bytes(self):
        endpoint = Endpoint(["timeout", "timeout", 200])
        self.addCleanup(endpoint.close)
        with redirect_stderr(io.StringIO()) as log:
            with net.download(endpoint.url, label="test-archive", max_bytes=1024,
                              redirect=net.urllib.request.HTTPRedirectHandler(),
                              policy=net.Policy(budget=2, attempt_time=0.06, base_delay=0.005)) as body:
                self.assertEqual(body.read(), BODY)
        self.assertEqual(len(endpoint.requests), 3)
        self.assertEqual(log.getvalue().count("curl_exit=28"), 2)
        self.assert_safe_diagnostic(log.getvalue())
        endpoint.replies = ["unknown-length"]
        with tempfile.TemporaryDirectory() as work, redirect_stderr(io.StringIO()):
            path = Path(work) / "bounded"
            result = net.request(endpoint.url, path, label="test-archive", max_bytes=4,
                                 policy=net.Policy(base_delay=0))
            self.assertEqual(result.returncode, 63)
            self.assertLessEqual(path.stat().st_size, 4)
        self.assertEqual(len(endpoint.requests), 4)

    def test_archive_redirect_policy_runs_before_the_destination_is_contacted(self):
        origin, target = Endpoint([302]), Endpoint([200])
        self.addCleanup(origin.close)
        self.addCleanup(target.close)
        origin.redirect_to = target.url

        class Deny:
            def redirect_request(self, *args):
                raise ValueError("archive redirect refused")

        with self.assertRaisesRegex(ValueError, "redirect refused"):
            with net.download(origin.url, label="test-archive", max_bytes=1024, redirect=Deny()):
                self.fail("must not expose a refused archive")
        self.assertEqual(target.requests, [])
        with net.download(origin.url, label="test-archive", max_bytes=1024,
                          redirect=net.urllib.request.HTTPRedirectHandler()) as body:
            self.assertEqual(body.read(), BODY)
        self.assertEqual(len(origin.requests), 2)
        self.assertEqual(len(target.requests), 1)

    def test_malformed_metrics_cannot_become_a_log_channel(self):
        bad = (SECRET + "\t" + QUERY + "\t0.0\t0.0\t0.0\t" + BODY.decode() + "\t403").encode()
        with patch.object(net.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, bad)), \
                redirect_stderr(io.StringIO()) as log:
            result = net.run(["-o", "/unused"], label="test-read")
        self.assertEqual(result.code, "403")
        self.assert_safe_diagnostic(log.getvalue())
        zoned = b"0.0\t0.0\t0.0\t0.0\t0.0\t::1%" + SECRET.encode() + b"\t403"
        self.assertEqual(net.metrics(zoned)["remote_ip"], "unavailable")

    def test_retry_after_header_extends_backoff_for_503_via_dump_header_and_internal_capture(self):
        future = (datetime.now(timezone.utc) + timedelta(seconds=12)).strftime("%a, %d %b %Y %H:%M:%S GMT")
        for header_mode in ("internal", "caller-D"):
            with self.subTest(header_mode=header_mode), tempfile.TemporaryDirectory() as work:
                endpoint = Endpoint([(503, {"Retry-After": "15"}), (503, {"Retry-After": future}), 200])
                self.addCleanup(endpoint.close)
                sleeps = []
                header_file = Path(work) / "caller-headers"
                curl_args = ["-o", str(Path(work) / "body")]
                if header_mode == "caller-D":
                    curl_args = ["-D", str(header_file), *curl_args]
                with patch.object(net.time, "sleep", side_effect=sleeps.append), \
                        patch.object(net.random, "uniform", return_value=1.1), \
                        redirect_stderr(io.StringIO()) as log:
                    result = net.request(endpoint.url, Path(work) / "body", label="test-read",
                                         curl_args=curl_args[:2] if header_mode == "caller-D" else (),
                                         policy=net.Policy(budget=120, base_delay=2))
                self.assertEqual(result, net.Result("200", 0))
                self.assertEqual(len(endpoint.requests), 3)
                self.assertAlmostEqual(sleeps[0], 16.5, places=3)
                self.assertGreaterEqual(sleeps[1], 10.0)
                self.assertLessEqual(sleeps[1], 15.0)
                if header_mode == "caller-D":
                    self.assertIn(b"200 OK", header_file.read_bytes())
                self.assert_safe_diagnostic(log.getvalue())

    def test_retry_after_beyond_budget_stops_and_stale_headers_are_ignored_on_transport_error(self):
        with tempfile.TemporaryDirectory() as work:
            headers = Path(work) / "headers"
            headers.write_text("HTTP/1.1 503 Service Unavailable\r\nRetry-After: 90\r\n\r\n")
            endpoint = Endpoint([(503, {"Retry-After": "60"})])
            self.addCleanup(endpoint.close)
            with patch.object(net.time, "sleep") as sleep, redirect_stderr(io.StringIO()) as log:
                result = net.request(endpoint.url, Path(work) / "body", label="test-read",
                                     policy=net.Policy(budget=10, base_delay=2))
            self.assertEqual(result, net.Result("503", 0))
            self.assertEqual(len(endpoint.requests), 1)
            sleep.assert_not_called()
            self.assertIn("stop=budget-exhausted", log.getvalue())
            # A transport error must not inherit Retry-After from an earlier attempt.
            failure = subprocess.CompletedProcess([], 28, b"0.0\t0.0\t0.0\t0.0\t0.0\t127.0.0.1\t000")
            sleeps = []
            with patch.object(net.subprocess, "run", return_value=failure), \
                    patch.object(net.time, "sleep", side_effect=sleeps.append), \
                    patch.object(net.random, "uniform", return_value=1.0), \
                    redirect_stderr(io.StringIO()):
                net.run(["-D", str(headers), "-o", str(Path(work) / "out")], label="test-read",
                        policy=net.Policy(attempts=2, budget=60, base_delay=2))
            self.assertEqual(sleeps, [2.0])
            # Malformed or naive dates fall back cleanly without leaking header content.
            headers.write_text(f"HTTP/1.1 503 Service Unavailable\r\nRetry-After: {SECRET}\r\n\r\n")
            self.assertIsNone(net.retry_after_seconds(headers))
            headers.write_text("HTTP/1.1 503 Service Unavailable\r\nRetry-After: Wed, 21 Oct 2026 07:28:00\r\n\r\n")
            self.assertIsNone(net.retry_after_seconds(headers))

    def test_extended_attempt_budget_caps_exponential_backoff_and_rejects_above_20(self):
        with self.assertRaises(ValueError):
            net.Policy(attempts=21)
        now = [0.0]
        sleeps = []

        def sleep(delay):
            sleeps.append(delay)
            now[0] += delay

        failure = subprocess.CompletedProcess([], 0, b"0.0\t0.0\t0.0\t0.0\t0.0\t127.0.0.1\t503")
        with patch.object(net.time, "monotonic", side_effect=lambda: now[0]), \
                patch.object(net.time, "sleep", side_effect=sleep), \
                patch.object(net.random, "uniform", return_value=1.0), \
                patch.object(net.subprocess, "run", return_value=failure) as run, \
                redirect_stderr(io.StringIO()) as log:
            result = net.run(["-o", "/unused"], label="test-read", policy=net.Policy(attempts=7, budget=300))
        self.assertEqual(result, net.Result("503", 0))
        self.assertEqual(run.call_count, 7)
        self.assertEqual(sleeps, [2.0, 4.0, 8.0, 16.0, 20.0, 20.0])
        self.assertIn("attempt=7/7", log.getvalue())
        self.assertIn("stop=attempts-exhausted", log.getvalue())


if __name__ == "__main__":
    unittest.main()
