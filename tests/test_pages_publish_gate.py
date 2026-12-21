#!/usr/bin/env python3
"""Tests for the pages-publish-gate action: the decision table, how the served commit is read, and the
action and its starter template (no network: http_get is replaced)."""

from __future__ import annotations

import contextlib
import http.client
import importlib.util
import io
import json
import os
import pathlib
import tempfile
import unittest
from unittest.mock import Mock, call, patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
ACTION = ROOT / ".github" / "actions" / "pages-publish-gate"
SPEC = importlib.util.spec_from_file_location("pages_publish_gate", ACTION / "pages_publish_gate.py")
ppg = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ppg)

SERVED = "a" * 40
RUN = "b" * 40


def compare_returning(status):
    def compare(served, run_sha):
        if isinstance(status, Exception):
            raise status
        return status

    return compare


class Decide(unittest.TestCase):
    def check(self, served, status, publish, word):
        got, reason = ppg.decide(RUN, served, compare_returning(status))
        self.assertEqual(got, publish, reason)
        self.assertIn(word, reason)

    def test_ahead_publishes(self):
        self.check(SERVED, "ahead", True, "ahead")

    def test_identical_and_behind_skip(self):
        for status in ("identical", "behind"):
            with self.subTest(status):
                self.check(SERVED, status, False, status)

    def test_nothing_served_publishes_without_comparing(self):
        self.check("", ppg.ReadError("must not be called"), True, "nothing served")

    def test_matching_sha_or_prefix_still_requires_verified_ancestry(self):
        compare = Mock(return_value="identical")
        for served in (RUN, RUN[:12]):
            with self.subTest(served):
                self.assertFalse(ppg.decide(RUN, served, compare)[0])
                compare.assert_called_with(served, RUN)

    def test_unverified_or_diverged_ancestry_raises(self):
        for status in (ppg.ReadError("HTTP 500"), "diverged", "", "weird"):
            with self.subTest(status=status), self.assertRaises(ppg.ReadError):
                ppg.decide(RUN, SERVED, compare_returning(status))


class ServedFromBody(unittest.TestCase):
    def test_json_key(self):
        self.assertEqual(ppg.served_from_body('{"name": "x", "git_sha": "%s"}' % SERVED, "git_sha"), SERVED)

    def test_other_key(self):
        self.assertEqual(ppg.served_from_body('{"commit": "%s"}' % SERVED, "commit"), SERVED)

    def test_plain_text_and_case(self):
        self.assertEqual(ppg.served_from_body(SERVED.upper() + "\n", "git_sha"), SERVED)

    def test_short_sha_is_kept(self):
        self.assertEqual(ppg.served_from_body('{"git_sha": "b9be7fb72e2b"}', "git_sha"), "b9be7fb72e2b")

    def test_not_a_sha_is_nothing_served(self):
        for body in ("", "Not found", "<html>", '{"name": "x"}', '{"git_sha": "unknown"}', "{not json", "[1]", "artifact of run 7"):
            with self.subTest(body):
                self.assertEqual(ppg.served_from_body(body, "git_sha"), "")


class Main(unittest.TestCase):
    def run_main(self, argv, http, compare=None):
        """Runs main() with a stand-in transport and returns code, log and output."""
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "out"
            out.touch()
            log = io.StringIO()
            with (
                patch.object(ppg, "http_get", http),
                patch.dict(os.environ, GITHUB_OUTPUT=str(out)),
                contextlib.redirect_stdout(log),
                contextlib.redirect_stderr(log),
            ):
                code = ppg.main(argv, compare=compare)
            return code, log.getvalue(), out.read_text()

    URL = "https://site.example/product.meta.json"

    def argv(self, **extra):
        base = ["--run-sha", RUN, "--repository", "o/r", "--served-sha-url", self.URL]
        for k, v in extra.items():
            base += [f"--{k.replace('_', '-')}", v]
        return base

    def test_ahead_of_the_served_json_publishes_and_writes_outputs(self):
        http = lambda url, headers=None: (200, '{"git_sha": "%s"}' % SERVED)
        code, stdout, out = self.run_main(self.argv(), http, compare_returning("ahead"))
        self.assertEqual(code, 0)
        self.assertIn("publish=true\n", out)
        self.assertIn(f"served-sha={SERVED}\n", out)
        self.assertNotIn("::warning::", stdout)

    def test_behind_skips_without_a_warning(self):
        http = lambda url, headers=None: (200, SERVED)
        code, stdout, out = self.run_main(self.argv(), http, compare_returning("behind"))
        self.assertEqual(code, 0)
        self.assertIn("publish=false\n", out)
        self.assertNotIn("::warning::", stdout)

    def test_404_means_nothing_served(self):
        http = lambda url, headers=None: (404, "")
        code, _, out = self.run_main(self.argv(), http, compare_returning(ppg.ReadError("unused")))
        self.assertEqual(code, 0)
        self.assertIn("publish=true\n", out)
        self.assertIn("reason=nothing served\n", out)

    def test_a_site_that_answers_200_without_a_sha_means_nothing_served(self):
        http = lambda url, headers=None: (200, "<html>app</html>")
        _, _, out = self.run_main(self.argv(), http, compare_returning(ppg.ReadError("unused")))
        self.assertIn("publish=true\n", out)

    def test_unreadable_served_commit_fails_closed(self):
        for effect in ((503, ""), ppg.ReadError("connection refused")):
            with self.subTest(effect=effect):
                compare = Mock()
                code, log, out = self.run_main(self.argv(), Mock(side_effect=[effect]), compare)
                self.assertEqual(code, 1)
                self.assertIn("publish=false\n", out)
                self.assertIn("::error::", log)
                compare.assert_not_called()

    def run_compare(self, *responses):
        http = Mock(side_effect=responses)
        with patch.object(ppg.time, "sleep") as sleep:
            code, log, out = self.run_main(self.argv(served_sha=SERVED), http)
        for request in http.call_args_list:
            self.assertEqual(
                request.args[0], f"{ppg.API}/repos/o/r/compare/{SERVED}...{RUN}?per_page=1&page=2"
            )
        return code, log, out, http.call_count, sleep.call_args_list

    def test_transient_compare_failures_retry_and_publish(self):
        code, log, out, attempts, delays = self.run_compare(
            (200, "<html>temporary upstream error</html>"), (503, ""), (200, '{"status":"ahead"}')
        )
        self.assertEqual((code, attempts, delays), (0, 3, [call(1), call(2)]))
        self.assertIn("publish=true\n", out)
        self.assertNotIn("::error::", log)

    def test_transport_timeout_then_verified_ancestry(self):
        code, _, out, attempts, delays = self.run_compare(
            ppg.ReadError("socket timed out"), (200, '{"status":"ahead"}')
        )
        self.assertEqual((code, attempts, delays), (0, 2, [call(1)]))
        self.assertIn("publish=true\n", out)

    def test_exhausted_compare_failures_are_red_not_successful_skips(self):
        for effect in ((200, "<html>not JSON</html>"), (502, ""), ppg.ReadError("timed out"),
                       ppg.ReadError("connection reset"), (200, "[]"), (200, '{"status":"unknown"}')):
            with self.subTest(effect=effect):
                code, log, out, attempts, delays = self.run_compare(effect, effect, effect)
                self.assertEqual((code, attempts, delays), (1, 3, [call(1), call(2)]))
                self.assertIn("::error::", log)
                self.assertIn("after 3 attempts", log)
                self.assertIn("publish=false\n", out)

    TREE = "c" * 40
    OTHER = "d" * 40
    ANCESTOR = "e" * 40

    @staticmethod
    def commit(sha, tree):
        return {"sha": sha, "commit": {"tree": {"sha": tree}}}

    def divergence(self, *records):
        responses = [(200, '{"status":"diverged"}')]
        for record in records:
            responses.append(record if isinstance(record, (tuple, Exception)) else (200, json.dumps(record)))
        http = Mock(side_effect=responses)
        result = self.run_main(self.argv(served_sha=SERVED[:8]), http)
        base = f"{ppg.API}/repos/o/r/commits"
        paths = [f"/{SERVED[:8]}", f"/{RUN}"]
        paths.extend(f"?sha={RUN}&per_page=100&page={page}" for page in range(1, 6))
        self.assertEqual([c.args[0] for c in http.call_args_list[1:]],
                         [base + path for path in paths[:len(records)]])
        return result

    def test_diverged_unrelated_trees_fail_closed(self):
        head = self.commit(RUN, self.OTHER)
        code, log, out = self.divergence(self.commit(SERVED, self.TREE), head,
                                         [head, self.commit(self.ANCESTOR, self.OTHER)])
        self.assertEqual(code, 1)
        self.assertIn("::error::", log)
        self.assertIn("publish=false", out)

    def test_diverged_failed_or_invalid_lookup_fails_closed(self):
        served = self.commit(SERVED, self.TREE)
        head = self.commit(RUN, self.OTHER)
        for records in [((404, ""),), (ppg.ReadError("timeout"),), ({},),
                        (self.commit(SERVED, "abc1234"),), (self.commit(RUN, self.TREE),),
                        (served, (500, "")), (served, self.commit(RUN, None)),
                        (served, head, (403, "")), (served, head, (200, "not JSON")),
                        (served, head, {}), (served, head, [head, {}])]:
            with self.subTest(records=records):
                code, log, out = self.divergence(*records)
                self.assertEqual(code, 1)
                self.assertIn("::error::", log)
                self.assertIn("publish=false", out)

    def test_diverged_same_tree_skips_without_history(self):
        code, log, out = self.divergence(self.commit(SERVED, self.TREE), self.commit(RUN, self.TREE))
        self.assertEqual(code, 0)
        self.assertNotIn("::error::", log)
        self.assertIn("publish=false", out)

    def test_diverged_matching_ancestor_on_second_page_publishes(self):
        head = self.commit(RUN, self.OTHER)
        page = [head] + [self.commit(f"{i:040x}", self.OTHER) for i in range(1, 100)]
        code, log, out = self.divergence(self.commit(SERVED, self.TREE), head, page,
                                         [self.commit(self.ANCESTOR, self.TREE)])
        self.assertEqual(code, 0)
        self.assertIn(self.ANCESTOR, log)
        self.assertIn(self.TREE, log)
        self.assertIn("publish=true", out)

    def test_diverged_head_is_not_an_ancestor_and_search_is_bounded(self):
        head = self.commit(RUN, self.OTHER)
        page = [self.commit(RUN, self.TREE)] * 100
        code, _, out = self.divergence(self.commit(SERVED, self.TREE), head, *([page] * 5))
        self.assertEqual(code, 1)
        self.assertIn("publish=false", out)

    def test_verified_json_ancestry_decisions(self):
        for status, exit_code, publish in (("behind", 0, False), ("identical", 0, False),
                                           ("ahead", 0, True)):
            with self.subTest(status=status):
                code, log, out, attempts, delays = self.run_compare((200, '{"status":"%s"}' % status))
                self.assertEqual((code, attempts, delays), (exit_code, 1, []))
                self.assertIn(f"publish={str(publish).lower()}\n", out)
                self.assertEqual("::error::" in log, exit_code == 1)

    def test_nontransient_http_refusal_is_red_without_retry(self):
        code, log, out, attempts, delays = self.run_compare((404, ""))
        self.assertEqual((code, attempts, delays), (1, 1, []))
        self.assertIn("::error::", log)
        self.assertIn("HTTP 404", log)
        self.assertIn("publish=false\n", out)

    def test_served_sha_input_wins_over_the_url(self):
        def no_http(url, headers=None):
            raise AssertionError("the url must not be read")

        _, _, out = self.run_main(self.argv(served_sha=SERVED), no_http, compare_returning("ahead"))
        self.assertIn("publish=true\n", out)

    def test_compare_call_uses_the_token_and_the_two_commits(self):
        calls = []

        def http(url, headers=None, *, max_bytes):
            calls.append((url, headers, max_bytes))
            return 200, '{"status": "ahead"}'

        old = ppg.http_get
        ppg.http_get = http
        try:
            self.assertEqual(ppg.github_compare("o/r", "tok")(SERVED, RUN), "ahead")
            ppg.http_get = lambda url, headers=None, **kwargs: (404, "")
            with self.assertRaises(ppg.ReadError):
                ppg.github_compare("o/r", "tok")(SERVED, RUN)
        finally:
            ppg.http_get = old
        self.assertIn(f"/repos/o/r/compare/{SERVED}...{RUN}", calls[0][0])
        self.assertEqual(calls[0][2], 64 << 20)
        self.assertEqual(calls[0][1]["Authorization"], "Bearer tok")

    def test_a_malformed_run_sha_is_refused(self):
        code, _, _ = self.run_main(["--run-sha", "nothex", "--repository", "o/r"], lambda *a, **k: (200, ""))
        self.assertEqual(code, 2)


class HttpGet(unittest.TestCase):
    """*.pages.dev answers urllib's default 'Python-urllib/3.x' User-Agent with HTTP 403, so every read
    names the gate; a caller's headers are kept."""

    def capture(self, headers=None):
        seen = []

        class Resp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, n):
                return b"ok"

        def urlopen(req, timeout):
            seen.append(req)
            return Resp()

        old = ppg.urllib.request.urlopen
        ppg.urllib.request.urlopen = urlopen
        try:
            self.assertEqual(ppg.http_get("https://x.pages.dev/GIT_SHA.txt", headers), (200, "ok"))
        finally:
            ppg.urllib.request.urlopen = old
        return seen[0]

    def test_timeout_and_incomplete_body_are_transport_errors(self):
        for err in (TimeoutError("socket timed out"), http.client.IncompleteRead(b"partial")):
            with self.subTest(error=type(err)), patch.object(ppg.urllib.request, "urlopen", side_effect=err):
                with self.assertRaises(ppg.ReadError):
                    ppg.http_get("https://api.github.com/")

    def response(self, body):
        response = Mock(status=200)
        response.read.side_effect = lambda size: body[:size]
        context = Mock()
        context.__enter__ = Mock(return_value=response)
        context.__exit__ = Mock(return_value=False)
        return response, context

    def test_compare_parses_valid_json_larger_than_one_mib(self):
        body = json.dumps({"files": [{"patch": "x" * (1 << 20)}], "status": "ahead"}).encode()
        self.assertGreater(len(body), 1 << 20)
        response, context = self.response(body)
        with patch.object(ppg.urllib.request, "urlopen", return_value=context) as get:
            self.assertEqual(ppg.github_compare("o/r", "tok")(SERVED, RUN), "ahead")
        response.read.assert_called_once_with((64 << 20) + 1)
        self.assertTrue(get.call_args.args[0].full_url.endswith("?per_page=1&page=2"))

    def test_compare_overflow_is_explicit_and_fails_closed_without_retry(self):
        response, context = self.response(b'{"status":"ahead","padding":"' + b'x' * 64 + b'"}')
        main = Main()
        with (
            patch.object(ppg.urllib.request, "urlopen", return_value=context) as get,
            patch.object(ppg, "COMPARE_MAX_BYTES", 64),
            patch.object(ppg.time, "sleep") as sleep,
        ):
            code, log, out = main.run_main(main.argv(served_sha=SERVED), ppg.http_get)
        self.assertEqual(code, 1)
        self.assertIn("::error::", log)
        self.assertIn("exceeds 64-byte limit", log)
        self.assertIn("publish=false\n", out)
        get.assert_called_once()
        sleep.assert_not_called()
        response.read.assert_called_once_with(65)

    def test_served_metadata_keeps_the_one_mib_limit_with_explicit_overflow(self):
        limit = 1 << 20
        fitting = SERVED.encode().ljust(limit)
        for extra in (b"", b"x"):
            with self.subTest(extra=extra):
                resp, context = self.response(fitting + extra)
                with patch.object(ppg.urllib.request, "urlopen", return_value=context):
                    served, problem = ppg.read_served("https://x.pages.dev/GIT_SHA.txt", "git_sha")
                resp.read.assert_called_once_with(limit + 1)
                if extra:
                    self.assertEqual(served, "")
                    self.assertIn("exceeds 1,048,576-byte limit", problem)
                else:
                    self.assertEqual((served, problem), (SERVED, ""))

    def test_sends_an_explicit_user_agent(self):
        agent = self.capture().get_header("User-agent")
        self.assertTrue(agent)
        self.assertNotIn("Python-urllib", agent)

    def test_keeps_caller_headers(self):
        req = self.capture({"Authorization": "Bearer tok"})
        self.assertEqual(req.get_header("Authorization"), "Bearer tok")
        self.assertTrue(req.get_header("User-agent"))


class ActionAndTemplate(unittest.TestCase):
    def test_action_refuses_a_github_hosted_runner_and_keeps_the_token_out_of_arguments(self):
        text = (ACTION / "action.yml").read_text()
        self.assertIn("github-hosted", text)
        self.assertIn("GATE_TOKEN: ${{ inputs.token }}", text)
        self.assertNotIn("--token", text)

    def test_template_deploys_from_workflow_run_without_cancelling(self):
        text = (ROOT / "workflow-templates" / "pages-publish.yml").read_text()
        self.assertIn("workflow_run:", text)
        self.assertIn("cancel-in-progress: false", text)
        self.assertNotIn("cancel-in-progress: true", text)
        self.assertIn("uses: SylphxAI/.github/.github/actions/pages-publish-gate@", text)
        self.assertNotIn("ubuntu-latest", text)


if __name__ == "__main__":
    unittest.main()
