import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("access_ready", ROOT/".github/actions/_shared/access_ready.py")
ready = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ready)
API = "https://api.example"


class AccessReadyTests(unittest.TestCase):
    def test_refusal_fails_fast_even_with_non_json_and_failed_transport(self):
        result = self.response(403, b"private-body", b"text/html; private-header", exit_code=18)
        with patch.object(ready.subprocess, "run", return_value=result) as run, \
                patch.object(ready.time, "sleep") as sleep, self.assertRaises(ready.ReadinessError) as caught:
            self.read()
        run.assert_called_once()
        sleep.assert_not_called()
        self.assertEqual(caught.exception.status, 403)
        self.assertEqual(str(caught.exception), "Access readiness refused (HTTP 403, content-type=text/html, attempts=1)")

    @staticmethod
    def response(status, body, media=b"application/json", exit_code=0):
        return subprocess.CompletedProcess([], exit_code, body + f"\n{status:03d}\n".encode() + media, b"private-stderr")

    def read(self, timeout=7):
        return ready.read_identity(API + "/v1/whoami", "same-issued-key", allow_propagation=True, timeout=timeout)

    def test_transient_failures_recover_with_backoff(self):
        responses = [self.response(502, b"<html>", b"text/html"),
                     self.response(200, b"\xff"),
                     subprocess.TimeoutExpired(["curl"], 1),
                     self.response(200, b'{"principal":"prn_test"}')]
        with patch.object(ready.subprocess, "run", side_effect=responses) as run, \
                patch.object(ready.time, "sleep") as sleep:
            self.assertEqual(self.read(), {"principal": "prn_test"})
        self.assertEqual(run.call_count, 4)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [0.25, 0.5, 1])

    def test_exhausted_transient_failures_report_only_safe_metadata(self):
        result = self.response(502, b"same-issued-key", b"private-header")
        with patch.object(ready.subprocess, "run", return_value=result) as run, \
                patch.object(ready.time, "sleep"), self.assertRaises(ready.ReadinessError) as caught:
            self.read()
        self.assertEqual(run.call_count, 4)
        self.assertEqual(str(caught.exception), "Access readiness server error (HTTP 502, content-type=other, attempts=4)")

    def test_transport_retries_only_within_remaining_budget(self):
        failure = self.response(0, b"", b"", exit_code=7)
        with patch.object(ready.subprocess, "run", return_value=failure) as run, \
                patch.object(ready.time, "monotonic", side_effect=[0, 0, 0.8]), \
                patch.object(ready.time, "sleep") as sleep, self.assertRaises(ready.ReadinessError) as caught:
            self.read(timeout=1)
        run.assert_called_once()
        sleep.assert_not_called()
        self.assertIn("attempts=1", str(caught.exception))

    def test_cli_reports_safe_reason_and_keeps_failure_exit(self):
        for error, expected in ((ready.ReadinessError("Access readiness refused with HTTP 401; response={\"code\": \"UNAUTHENTICATED\"}"), "HTTP 401"),
                                (ready.ReadinessError("ready identity differs from the issued key"), "ready identity differs"),
                                (subprocess.TimeoutExpired(["curl", "private-input"], 1), "identity read timed out"),
                                (ValueError("private-input"), "malformed readiness input or identity")):
            with self.subTest(error=type(error).__name__), patch.object(ready, "main", side_effect=error), \
                    contextlib.redirect_stderr(io.StringIO()) as output:
                self.assertEqual(ready.cli(), 1)
            self.assertIn(expected, output.getvalue())
            self.assertIn("no Broker request was sent", output.getvalue())
            self.assertNotIn("private-input", output.getvalue())

    def test_shipped_entrypoint_prints_refusal_without_credential_echo(self):
        issued = {"api_key": "same-issued-key", "active_after_ms": 0,
                  "key": {"name": "orgs/org_test/api_keys/test",
                          "status": {"principal": "orgs/org_test/principals/prn_test"}}}
        with tempfile.TemporaryDirectory() as directory:
            curl = Path(directory) / "curl"
            curl.write_text("#!" + sys.executable + "\nimport json, sys\n"
                            "sys.stdin.read()\n"
                            "print(json.dumps({'code':'PERMISSION_DENIED', 'detail':'refused same-issued-key', 'request_id':'req_test'}))\n"
                            "sys.stdout.write('403\\napplication/json')\n")
            curl.chmod(0o700)
            result = subprocess.run([sys.executable, str(ROOT / ".github/actions/_shared/access_ready.py"),
                                     "--api-url", API], input=json.dumps(issued), capture_output=True, text=True,
                                    env={**os.environ, "PATH": directory + os.pathsep + os.environ.get("PATH", "")}, timeout=5)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        for expected in ("HTTP 403", "content-type=application/json", "attempts=1", "no Broker request was sent"):
            self.assertIn(expected, result.stderr)
        self.assertNotIn("same-issued-key", result.stderr)

    def test_issued_subject_accepts_org_project_and_environment_key_parents(self):
        for parent in ("orgs/org_test", "orgs/org_test/projects/prj_test",
                       "orgs/org_test/projects/prj_test/envs/env_test"):
            with self.subTest(parent=parent):
                issued = {"key": {"name": parent + "/api_keys/key_test",
                                  "status": {"principal": "orgs/org_test/principals/prn_test"}}}
                self.assertEqual(ready.issued_subject(issued), ("orgs/org_test", "orgs/org_test/principals/prn_test"))

    def test_issued_subject_refuses_malformed_or_foreign_names_before_identity_read(self):
        for name, principal in (("orgs/org_test/projects/prj_test/envs/env_test/api_keys/key_test", "orgs/other/principals/prn_test"),
                                ("orgs/org_test/projects/prj_test/envs/env_test/api_keys/key_test", "prn_test"),
                                ("orgs/org_test/extra/api_keys/key_test", "orgs/org_test/principals/prn_test"),
                                ("orgs/org_test/projects/prj_test/envs/env_test/api_keys/key_test/trailing", "orgs/org_test/principals/prn_test"),
                                ("orgs/org_test/projects/prj_test/envs/env_test", "orgs/org_test/principals/prn_test"),
                                ("orgs/org_test/api_keys/key_test", None)):
            issued = {"api_key": "same-issued-key", "active_after_ms": 0,
                      "key": {"name": name, "status": {"principal": principal}}}
            with self.subTest(name=name, principal=principal), patch("sys.argv", ["access_ready.py", "--api-url", API]), \
                    patch("sys.stdin", io.StringIO(json.dumps(issued))), patch.object(ready, "wait_for_identity") as read:
                with self.assertRaises(ready.ReadinessError):
                    ready.main()
                read.assert_not_called()

    def test_advertised_delay_then_same_key_propagation_reads_with_walltime_bound(self):
        now = [0.0]
        def sleep(seconds):
            now[0] += seconds
        with patch.object(ready.time,"sleep",side_effect=sleep) as pause, \
             patch.object(ready.time,"monotonic",side_effect=lambda:now[0]):
            read = unittest.mock.Mock(side_effect=[{"code":"key_not_yet_propagated"},{"code":"NOT_YET_PROPAGATED"},{"principal":"prn_test"}])
            self.assertEqual(ready.wait_for_identity(read,"same-key",3000,API),{"principal":"prn_test"})
        self.assertEqual([call.args[0] for call in pause.call_args_list],[3,2,2])
        for call in read.call_args_list:
            self.assertEqual(call.args,(API+"/v1/whoami","same-key"))
            self.assertTrue(call.kwargs["allow_propagation"])
        self.assertEqual([call.kwargs["timeout"] for call in read.call_args_list],[180,178,176])
        now[0] = 0
        with patch.object(ready.time,"sleep",side_effect=sleep), \
             patch.object(ready.time,"monotonic",side_effect=lambda:now[0]), self.assertRaises(ready.ReadinessError):
            ready.wait_for_identity(lambda *args,**kw:{"code":"key_not_yet_propagated"},"same-key",0,API)
        self.assertEqual(now[0],180)

    def test_curl_read_uses_total_timeout_and_stdin_credential_without_logging(self):
        cases = ((200,{"principal":"prn_test"},True),
                 (401,{"code":"key_not_yet_propagated"},True),
                 (401,{"code":"NOT_YET_PROPAGATED"},True),
                 (401,{"code":"UNAUTHENTICATED"},False),
                 (403,{"code":"key_not_yet_propagated"},False),
                 (403,{"code":"NOT_YET_PROPAGATED"},False))
        for status,body,accepted in cases:
            with self.subTest(status=status,body=body):
                def curl(args,**kwargs):
                    self.assertNotIn("same-key"," ".join(args))
                    self.assertIn(b"same-key",kwargs["input"])
                    self.assertEqual(float(args[args.index("--max-time")+1]), kwargs["timeout"])
                    self.assertEqual(kwargs["timeout"],7)
                    return self.response(status, json.dumps(body).encode())
                with patch.object(ready.subprocess,"run",side_effect=curl), patch.object(ready.time,"monotonic",return_value=0):
                    if accepted:
                        self.assertEqual(ready.read_identity(API+"/v1/whoami","same-key",allow_propagation=True,timeout=7),body)
                    else:
                        with self.assertRaises(ready.ReadinessError):
                            ready.read_identity(API+"/v1/whoami","same-key",allow_propagation=True,timeout=7)

    def test_invalid_delay_and_network_refusal_do_not_retry(self):
        read = unittest.mock.Mock()
        with self.assertRaises(ready.ReadinessError):
            ready.wait_for_identity(read,"same-key",None,API)
        read.assert_not_called()
        read.side_effect = ready.ReadinessError("network")
        with patch.object(ready.time,"sleep"), self.assertRaises(ready.ReadinessError):
            ready.wait_for_identity(read,"same-key",0,API)
        self.assertEqual(read.call_count,1)

    def test_cli_wrapper_checks_issued_subject_and_never_outputs_the_key(self):
        issued = {"api_key":"same-issued-key","active_after_ms":0,
                  "key":{"name":"orgs/org_test/projects/prj_test/envs/env_test/api_keys/test", "status":{"principal":"orgs/org_test/principals/prn_test"}}}
        for identity, accepted in (({"org":"orgs/org_test","principal":"prn_test"},True),
                                   ({"org":"orgs/other","principal":"prn_test"},False),
                                   ({"org":"orgs/org_test","principal":"prn_other"},False)):
            with self.subTest(identity=identity), patch("sys.argv",["access_ready.py","--api-url",API]), \
                 patch("sys.stdin",io.StringIO(json.dumps(issued))), \
                 patch.object(ready,"wait_for_identity",return_value=identity), \
                 contextlib.redirect_stdout(io.StringIO()) as output:
                if accepted:
                    ready.main()
                    self.assertNotIn("same-issued-key",output.getvalue())
                    self.assertTrue(json.loads(output.getvalue())["ready"])
                else:
                    with self.assertRaises(ready.ReadinessError):
                        ready.main()


if __name__ == "__main__":
    unittest.main()
