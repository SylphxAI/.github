#!/usr/bin/env python3
"""Tests for the web-smoke action: Keel revision choice, the runner guard, the run with a stand-in Keel scripts/ directory."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import textwrap
import unittest
from urllib.parse import urlunsplit
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
ACTION = ROOT / ".github" / "actions" / "web-smoke"
SPEC = importlib.util.spec_from_file_location("web_smoke", ACTION / "web_smoke.py")
web_smoke = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(web_smoke)

class StarterTemplateTests(unittest.TestCase):
    def test_caller_credentials_and_no_implicit_offline_exceptions(self):
        import yaml
        template = ROOT / "workflow-templates" / "web-smoke.yml"
        workflow = yaml.safe_load(template.read_text())
        step = next(step for step in workflow["jobs"]["web-smoke"]["steps"]
                    if "/web-smoke@" in step.get("uses", ""))
        self.assertEqual(step["with"]["reader-app-id"], "${{ secrets.KEEL_READER_APP_ID }}")
        self.assertEqual(step["with"]["reader-app-key"], "${{ secrets.KEEL_READER_APP_KEY }}")
        self.assertEqual(step["with"]["offline-dependencies"], "")


SHA = "a" * 40

# Keel's static host, reduced to what the action needs: serve DIR on PORT.
STATIC_HOST = textwrap.dedent("""
    import argparse, functools, http.server
    p = argparse.ArgumentParser()
    p.add_argument("--dir"); p.add_argument("--base", default="/"); p.add_argument("port", type=int)
    a = p.parse_args()
    class Handler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.path.startswith(a.base):
                self.send_error(404)
                return
            self.path = "/" + self.path[len(a.base):]
            super().do_GET()
    handler = functools.partial(Handler, directory=a.dir)
    http.server.ThreadingHTTPServer(("127.0.0.1", a.port), handler).serve_forever()
""")

# browser_smoke.py reduced to its command line: it records how it was called and exits as the
# pack says (a pack whose index.html holds "BLACK" is a black boot: both modes fail on it). A line
# "CONSOLE: <text>" in the page is a line the browser logged; the live mode judges them with Keel's own
# console_problems (copied from scripts/browser_smoke.py, including --ignore-console) and, like Keel's
# check, fails on any problem.
BROWSER_SMOKE = textwrap.dedent("""
    import sys, urllib.request, os
    argv = sys.argv[1:]
    if "--help" in argv:
        print("usage: browser_smoke.py ... " + os.environ.get("STUB_FLAGS", "--slow-3g-splash --live"))
        sys.exit(0)
    import re
    def console_problems(lines, ignore=()):
        problems = []
        for line in lines:
            if any(re.search(p, line) for p in ignore):
                continue
            if "panicked at" in line or "RuntimeError: unreachable" in line:
                kind = "panic"
            elif "blocked by CORS policy" in line or "net::ERR_FAILED" in line:
                kind = "CORS-blocked or failed request"
            else:
                kind = "console error"
            problems.append("%s: %s" % (kind, line[:400]))
        return problems
    mode = "slow-3g-splash" if "--slow-3g-splash" in argv else "live"
    open(os.environ["STUB_LOG"], "a").write(mode + " " + " ".join(argv) + "\\n")
    body = urllib.request.urlopen(argv[-1]).read().decode()
    if "BLACK" in body:
        print("FAIL: nothing painted on Slow 3G within 10 s" if mode == "slow-3g-splash" else "FAIL: no ready frame within 10 s")
        sys.exit(1)
    if mode == "live":
        if "DELAYED" in body and float(argv[argv.index("--budget-s") + 1]) < 20:
            print("FAIL: no ready frame within 10 s")
            sys.exit(1)
        ignore = [argv[i + 1] for i, a in enumerate(argv) if a == "--ignore-console"]
        logged = [l[len("CONSOLE: "):] for l in body.splitlines() if l.startswith("CONSOLE: ")]
        found = console_problems(logged, ignore)
        if found:
            print("FAIL: " + found[0])
            sys.exit(1)
    print("%s ok" % mode)
""")


def make_keel(base: pathlib.Path) -> pathlib.Path:
    scripts = base / "keel" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "static_host.py").write_text(STATIC_HOST)
    (scripts / "browser_smoke.py").write_text(BROWSER_SMOKE)
    return base / "keel"


def make_pack(base: pathlib.Path, body: str) -> pathlib.Path:
    pack = base / "dist"
    pack.mkdir(exist_ok=True)
    (pack / "index.html").write_text(body)
    return pack


class Options:
    def __init__(self, **kw):
        self.__dict__.update(dict(tap="", viewport="390x844,touch", budget_s=10.0, splash_budget_ms=1000.0,
                                  slow_3g_splash=True, ignore_console=[], offline_endpoint="", offline_dependency=list(web_smoke.DEFAULT_OFFLINE),
                                  report="", timeout_s=60, ref=SHA, chrome="/chrome",
                                  max_served_ratio=1.03, require_precompressed=False))
        self.__dict__.update(kw)


class ResolveRef(unittest.TestCase):
    def test_input_wins_over_the_pin_file(self):
        with tempfile.TemporaryDirectory() as d:
            pin = pathlib.Path(d, "KEEL_PIN")
            pin.write_text("b" * 40 + "\n")
            self.assertEqual(web_smoke.resolve_ref(SHA, str(pin)), SHA)

    def test_pin_file_is_the_default(self):
        with tempfile.TemporaryDirectory() as d:
            pin = pathlib.Path(d, "KEEL_PIN")
            pin.write_text(" " + SHA + "\n")
            self.assertEqual(web_smoke.resolve_ref("", str(pin)), SHA)

    def test_nothing_to_go_on_is_refused(self):
        with self.assertRaises(web_smoke.Refused):
            web_smoke.resolve_ref("", "/nonexistent/KEEL_PIN")
        with tempfile.TemporaryDirectory() as d:
            pin = pathlib.Path(d, "KEEL_PIN")
            pin.write_text("\n")
            with self.assertRaises(web_smoke.Refused):
                web_smoke.resolve_ref("", str(pin))

    def test_unsafe_refs_are_refused(self):
        for bad in ("--upload-pack=x", "a b", "../x", "x;rm", "$(id)"):
            with self.assertRaises(web_smoke.Refused, msg=bad):
                web_smoke.resolve_ref(bad, "KEEL_PIN")


class RunnerGuard(unittest.TestCase):
    def test_github_hosted_is_refused(self):
        with mock.patch.dict(os.environ, {"RUNNER_ENVIRONMENT": "github-hosted"}):
            with self.assertRaises(web_smoke.Refused) as e:
                web_smoke.refuse_hosted()
            self.assertIn("own runners only", str(e.exception))

    def test_self_hosted_and_local_pass(self):
        with mock.patch.dict(os.environ, {"RUNNER_ENVIRONMENT": "self-hosted"}):
            web_smoke.refuse_hosted()
        env = {k: v for k, v in os.environ.items() if k != "RUNNER_ENVIRONMENT"}
        with mock.patch.dict(os.environ, env, clear=True):
            web_smoke.refuse_hosted()

    def test_every_entry_point_checks_the_runner(self):
        with mock.patch.dict(os.environ, {"RUNNER_ENVIRONMENT": "github-hosted"}):
            for argv in (["keel", "--ref", SHA, "--dest", "/tmp/x"],
                         ["chrome", "--version", "1.2.3.4", "--dest", "/tmp/x"],
                         ["run", "--keel", "/k", "--pack", "/p", "--chrome", "/c"]):
                with redirect_stderr(io.StringIO()):
                    self.assertEqual(web_smoke.main(argv), 1, argv)


class Commands(unittest.TestCase):
    def test_first_load_report_is_captured_before_a_touch_loads_more_assets(self):
        cmds = dict(web_smoke.smoke_commands("/k", "/c", "http://h/index.html", Options(
            tap="begin", report="/boot.json", first_load_baseline="/baseline.json",
            allow_host=["api.example.com"])))
        self.assertNotIn("--tap", cmds["boot"])
        self.assertIn("--tap", cmds["touch"])
        self.assertIn("/boot.json", cmds["boot"])
        self.assertIn("/boot.json.touch.json", cmds["touch"])
        self.assertIn("api.example.com", cmds["boot"])

    def test_offline_endpoint_is_local_to_live_checks_without_granting_access(self):
        url = "https://api.example.com/auth/Guest"
        opts = Options(offline_endpoint=url, offline_dependency=[], tap="begin", first_load_baseline="baseline.json")
        cmds = dict(web_smoke.smoke_commands("/k", "/c", "http://h/index.html", opts))
        flag = "--offline-endpoint=" + url
        self.assertNotIn(flag, cmds["slow-3g-splash"])
        for live in (cmds["boot"], cmds["touch"]):
            self.assertIn(flag, live)
            self.assertNotIn("--allow-host", live)
            self.assertNotIn("--ignore-console", live)

    def test_both_checks_with_the_options(self):
        cmds = dict(web_smoke.smoke_commands("/k", "/c", "http://h/index.html",
                                             Options(tap="begin", report="/r.json")))
        slow, live = cmds["slow-3g-splash"], cmds["boot"]
        self.assertIn("--slow-3g-splash", slow)
        self.assertEqual(slow[slow.index("--splash-budget-ms") + 1], "1000.0")
        self.assertFalse(any(arg.startswith("--offline-endpoint") for arg in live))
        self.assertIn("--live", live)
        self.assertEqual(live[live.index("--tap") + 1], "begin")
        # Nothing is ignored by default but the network or CORS failure of the known offline dependency.
        ignored = [live[i + 1] for i, a in enumerate(live) if a == "--ignore-console"]
        self.assertEqual(len(ignored), 1)
        self.assertIn(r"api\.cubeage\.com/cubeage\.v1\.AuthService/", ignored[0])
        self.assertEqual(live[live.index("--viewport") + 1], "390x844,touch")
        self.assertEqual(live[-1], "http://h/index.html")

    def test_slow_3g_can_be_switched_off(self):
        names = [n for n, _ in web_smoke.smoke_commands("/k", "/c", "u", Options(slow_3g_splash=False))]
        self.assertEqual(names, ["boot"])


class ReadyFrameBudget(unittest.TestCase):
    def test_only_premerge_events_have_a_functional_ceiling(self):
        for event in ("pull_request", "merge_group"):
            self.assertEqual(web_smoke.ready_frame_budget(10, event), 60, event)
        for event in ("push", "workflow_dispatch", "schedule", "workflow_call", "pull_request_target", ""):
            self.assertEqual(web_smoke.ready_frame_budget(10, event), 10, event)

    def test_explicit_larger_budgets_are_not_shortened(self):
        self.assertEqual(web_smoke.ready_frame_budget(90, "pull_request"), 90)
        self.assertEqual(web_smoke.ready_frame_budget(15, "push"), 15)

    def test_slow_3g_budget_and_other_checks_do_not_change(self):
        with mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "merge_group"}):
            commands = dict(web_smoke.smoke_commands("/k", "/c", "u", Options(
                tap="begin", report="/r", first_load_baseline="/baseline")))
        for name, budget in (("slow-3g-splash", "10.0"), ("boot", "60.0"), ("touch", "60.0")):
            command = commands[name]
            self.assertEqual(command[command.index("--budget-s") + 1], budget)
        self.assertIn("--ignore-console", commands["boot"])
        self.assertIn("--report", commands["boot"])
        self.assertIn("--tap", commands["touch"])


class OfflineIgnores(unittest.TestCase):
    def test_an_empty_list_ignores_nothing(self):
        self.assertEqual(web_smoke.offline_ignores([]), [])
        self.assertEqual(web_smoke.offline_ignores(["", "  "]), [])

    def test_a_bad_pattern_is_an_error_not_a_pass(self):
        with self.assertRaises(Exception):
            web_smoke.offline_ignores(["("])


class Fetch(unittest.TestCase):
    def _make_remote_keel(self, root: pathlib.Path) -> tuple[pathlib.Path, str, str]:
        remote = root / "keel-remote"
        remote.mkdir()
        git_env = {**os.environ, "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
                   "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid"}

        def git(*args: str) -> str:
            return subprocess.check_output(["git", *args], cwd=remote, env=git_env, text=True).strip()

        git("init", "-q", "-b", "main")
        git("config", "uploadpack.allowFilter", "true")
        git("config", "uploadpack.allowAnySHA1InWant", "true")

        (remote / "scripts").mkdir()
        (remote / "scripts" / "browser_smoke.py").write_text('print("legacy-smoke-ok")\n')
        (remote / "crates" / "keel-core").mkdir(parents=True)
        (remote / "crates" / "keel-core" / "lib.rs").write_text("// unrelated crate\n")
        git("add", ".")
        git("commit", "-qm", "older keel layout")
        old_sha = git("rev-parse", "HEAD")

        (remote / "scripts" / "browser_tools").mkdir()
        (remote / "scripts" / "browser_tools" / "__init__.py").write_text(textwrap.dedent("""
            from pathlib import Path
            __path__.append(str(Path(__file__).resolve().parents[2] / "crates/keel-cli/browser_smoke"))
        """).lstrip())
        (remote / "scripts" / "browser_smoke.py").write_text(
            "from browser_tools.browser_smoke import main\nif __name__ == '__main__':\n    main()\n")
        (remote / "crates" / "keel-cli" / "browser_smoke").mkdir(parents=True)
        (remote / "crates" / "keel-cli" / "browser_smoke" / "browser_smoke.py").write_text(
            'def main():\n    print("cli-browser-smoke-ok")\n')
        git("add", ".")
        git("commit", "-qm", "0.1.7347+ keel layout")
        new_sha = git("rev-parse", "HEAD")
        return remote, old_sha, new_sha

    def test_no_token_is_refused(self):
        with mock.patch.dict(os.environ, {"KEEL_TOKEN": ""}):
            with self.assertRaises(web_smoke.Refused):
                web_smoke.fetch_keel_scripts(SHA, tempfile.mkdtemp())

    def test_token_goes_through_the_environment_and_is_scrubbed_from_errors(self):
        seen = []
        token = "SECRET"

        def fake_run(cmd, **kw):
            seen.append((cmd, kw.get("env", {})))
            url = urlunsplit(("https", f"x-access-token:{token}@github.com", "/x", "", ""))
            return mock.Mock(returncode=1, stdout="", stderr=f"fatal: bad {url}")

        with mock.patch.dict(os.environ, {"KEEL_TOKEN": token}), mock.patch.object(web_smoke, "run", fake_run):
            with tempfile.TemporaryDirectory() as d:
                with self.assertRaises(web_smoke.Refused) as e:
                    web_smoke.fetch_keel_scripts(SHA, d)
        self.assertNotIn("SECRET", str(e.exception))
        self.assertTrue(all("SECRET" not in " ".join(cmd) for cmd, _ in seen))
        self.assertIn("SECRET", seen[0][1]["GIT_CONFIG_KEY_0"])

    def test_checkout_includes_cli_browser_smoke_when_present_and_omits_when_absent(self):
        for present, expected_paths in (
            (True, ["scripts", "crates/keel-cli/browser_smoke"]),
            (False, ["scripts"]),
        ):
            with self.subTest(present=present):
                seen = []

                def fake_run(cmd, **kw):
                    seen.append(cmd)
                    if cmd[:2] == ["git", "ls-tree"]:
                        out = f"040000 tree {'1' * 40}\tcrates/keel-cli/browser_smoke\n" if present else ""
                        return mock.Mock(returncode=0, stdout=out, stderr="")
                    if cmd[:2] == ["git", "rev-parse"]:
                        return mock.Mock(returncode=0, stdout=SHA + "\n", stderr="")
                    return mock.Mock(returncode=0, stdout="", stderr="")

                with mock.patch.dict(os.environ, {"KEEL_TOKEN": "TOKEN"}), \
                        mock.patch.object(web_smoke, "run", fake_run), \
                        tempfile.TemporaryDirectory() as d, redirect_stdout(io.StringIO()) as out:
                    web_smoke.fetch_keel_scripts(SHA, d)

                checkout = [cmd for cmd in seen if cmd[:2] == ["git", "checkout"]]
                self.assertEqual(checkout, [["git", "checkout", "-q", "FETCH_HEAD", "--", *expected_paths]])
                self.assertIn(SHA, out.getvalue())

    def test_ls_tree_failure_is_refused_and_scrubs_token(self):
        token = "SECRET_LS_TREE"

        def fake_run(cmd, **kw):
            if cmd[:2] == ["git", "ls-tree"]:
                return mock.Mock(returncode=128, stdout="", stderr=f"fatal: bad {token}")
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch.dict(os.environ, {"KEEL_TOKEN": token}), \
                mock.patch.object(web_smoke, "run", fake_run), \
                tempfile.TemporaryDirectory() as d:
            with self.assertRaises(web_smoke.Refused) as e:
                web_smoke.fetch_keel_scripts(SHA, d)
        self.assertIn("git ls-tree -d", str(e.exception))
        self.assertNotIn(token, str(e.exception))

    def test_partial_clone_checks_out_both_new_and_legacy_keel_layouts(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            remote, old_sha, new_sha = self._make_remote_keel(root)
            remote_uri = remote.as_uri()

            with mock.patch.dict(os.environ, {"KEEL_TOKEN": "TOKEN"}):
                new_dest = root / "dest-new"
                with redirect_stdout(io.StringIO()) as new_out:
                    web_smoke.fetch_keel_scripts(new_sha, str(new_dest), remote=remote_uri)
                self.assertIn(new_sha, new_out.getvalue())
                self.assertTrue((new_dest / "scripts" / "browser_smoke.py").is_file())
                self.assertTrue((new_dest / "crates" / "keel-cli" / "browser_smoke" / "browser_smoke.py").is_file())
                self.assertFalse((new_dest / "crates" / "keel-core").exists())
                ran_new = subprocess.check_output([sys.executable, str(new_dest / "scripts" / "browser_smoke.py")], text=True)
                self.assertEqual(ran_new.strip(), "cli-browser-smoke-ok")

                old_dest = root / "dest-old"
                with redirect_stdout(io.StringIO()) as old_out:
                    web_smoke.fetch_keel_scripts(old_sha, str(old_dest), remote=remote_uri)
                self.assertIn(old_sha, old_out.getvalue())
                self.assertTrue((old_dest / "scripts" / "browser_smoke.py").is_file())
                self.assertFalse((old_dest / "crates" / "keel-cli" / "browser_smoke").exists())
                self.assertFalse((old_dest / "crates" / "keel-core").exists())
                ran_old = subprocess.check_output([sys.executable, str(old_dest / "scripts" / "browser_smoke.py")], text=True)
                self.assertEqual(ran_old.strip(), "legacy-smoke-ok")


class HostStartup(unittest.TestCase):
    def test_startup_error_includes_stderr(self):
        with tempfile.TemporaryDirectory() as d:
            keel = make_keel(pathlib.Path(d))
            (keel / "scripts" / "static_host.py").write_text(
                'import sys\nsys.exit("unsupported host option")\n')
            with self.assertRaises(web_smoke.Refused) as error:
                web_smoke.start_host(str(keel), d, web_smoke.free_port())
            self.assertIn("unsupported host option", str(error.exception))


class RunAgainstAStandIn(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = pathlib.Path(self.tmp.name)
        self.keel = make_keel(self.base)
        self.log = self.base / "calls.log"
        self.env = mock.patch.dict(os.environ, {"STUB_LOG": str(self.log), "STUB_FLAGS": "--slow-3g-splash --live",
                                                "GITHUB_STEP_SUMMARY": str(self.base / "summary.md")})
        self.env.start()
        os.environ.pop("RUNNER_ENVIRONMENT", None)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def run_it(self, body, **kw):
        pack = make_pack(self.base, body)
        out = io.StringIO()
        with redirect_stdout(out):
            rc = web_smoke.cmd_run(Options(keel=str(self.keel), pack=str(pack), **kw))
        return rc, out.getvalue()

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_a_title_that_boots_passes_and_both_checks_ran(self):
        rc, out = self.run_it("<html>splash</html>")
        self.assertEqual(rc, 0, out)
        modes = [c.split()[0] for c in self.calls()]
        self.assertEqual(modes, ["slow-3g-splash", "live"])
        summary = (self.base / "summary.md").read_text()
        self.assertIn("| slow-3g-splash | pass |", summary)
        self.assertIn("| boot | pass |", summary)

    def test_pack_base_is_used_by_host_and_both_browsers(self):
        rc, out = self.run_it('<html><head><base href="/mygame/"></head>splash</html>')
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.calls()), 2)
        for call in self.calls():
            self.assertTrue(call.endswith("/mygame/index.html"), call)
        self.assertIn("/mygame/index.html", (self.base / "summary.md").read_text())

    def test_a_black_boot_fails_and_says_which_check(self):
        rc, out = self.run_it("<html>BLACK</html>")
        self.assertEqual(rc, 1)
        self.assertEqual([c.split()[0] for c in self.calls()], ["slow-3g-splash", "live"])  # no short circuit
        summary = (self.base / "summary.md").read_text()
        self.assertIn("| slow-3g-splash | FAIL |", summary)
        self.assertIn("| boot | FAIL |", summary)
        self.assertIn("FAIL: nothing painted on Slow 3G", summary)
        self.assertIn("::error title=web-smoke slow-3g-splash::", out)

    def test_delayed_boot_is_functional_premerge_but_fails_exact_postmerge_budget(self):
        for event, expected in (("pull_request", 0), ("merge_group", 0), ("push", 1), ("workflow_dispatch", 1)):
            with mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": event}):
                rc, out = self.run_it("<html>DELAYED</html>", slow_3g_splash=False)
            self.assertEqual(rc, expected, (event, out))

    def test_premerge_still_rejects_blank_frames_and_panics(self):
        for body in ("<html>BLACK</html>", "CONSOLE: panicked at game.rs:1"):
            with mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "merge_group"}):
                rc, out = self.run_it(body, slow_3g_splash=False)
            self.assertEqual(rc, 1, out)

    def test_the_server_is_stopped_afterwards(self):
        started = []
        real = web_smoke.start_host

        def spy(*a, **k):
            proc = real(*a, **k)
            started.append(proc)
            return proc

        with mock.patch.object(web_smoke, "start_host", spy):
            self.run_it("<html>ok</html>")
        self.assertIsNotNone(started[0].poll())

    def test_a_directory_without_a_page_is_refused(self):
        (self.base / "dist").mkdir()
        with self.assertRaises(web_smoke.Refused) as e:
            web_smoke.cmd_run(Options(keel=str(self.keel), pack=str(self.base / "dist")))
        self.assertIn("index.html", str(e.exception))

    def test_keel_scripts_older_than_the_standard_are_refused_not_skipped(self):
        os.environ["STUB_FLAGS"] = "--live"
        with self.assertRaises(web_smoke.Refused) as e:
            self.run_it("<html>ok</html>")
        self.assertIn("--slow-3g-splash", str(e.exception))
        self.assertEqual(self.calls(), [])

    def test_slow_3g_off_runs_only_the_boot_check(self):
        os.environ["STUB_FLAGS"] = "--live"
        rc, _ = self.run_it("<html>ok</html>", slow_3g_splash=False)
        self.assertEqual(rc, 0)
        self.assertEqual([c.split()[0] for c in self.calls()], ["live"])

    def test_a_hung_check_fails_instead_of_hanging(self):
        (self.keel / "scripts" / "browser_smoke.py").write_text(
            "import sys, time\nif '--help' in sys.argv:\n    print('--slow-3g-splash'); sys.exit(0)\ntime.sleep(30)\n")
        rc, out = self.run_it("<html>ok</html>", timeout_s=1)
        self.assertEqual(rc, 1)
        self.assertIn("did not finish", out)


try:
    import brotli
except ImportError:  # the check installs it on a runner; the tests need it here
    brotli = None


def wasm_bytes() -> bytes:
    """Compressible but not trivial, so q11 and a lower quality differ clearly."""
    import random
    rnd = random.Random(7)
    words = [bytes(rnd.randrange(256) for _ in range(rnd.randrange(3, 12))) for _ in range(400)]
    return b"\0asm" + b"".join(rnd.choice(words) for _ in range(40000))


@unittest.skipIf(brotli is None, "needs the brotli module")
class ServedQ11(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pack = pathlib.Path(self.tmp.name)
        self.wasm = wasm_bytes()
        (self.pack / "title_bg.wasm").write_bytes(self.wasm)

    def tearDown(self):
        self.tmp.cleanup()

    def precompress(self, quality):
        (self.pack / "title_bg.wasm.br").write_bytes(brotli.compress(self.wasm, quality=quality, lgwin=24))

    def test_a_q11_copy_passes(self):
        self.precompress(11)
        ok, out = web_smoke.served_q11(self.pack, 1.03, True)
        self.assertTrue(ok, out)
        self.assertIn("served/q11 1.000", out)

    def test_a_weaker_copy_fails_over_the_bound(self):
        self.precompress(4)
        ok, out = web_smoke.served_q11(self.pack, 1.03, False)
        self.assertFalse(ok)
        self.assertIn("FAIL title_bg.wasm: served/q11", out)

    def test_a_copy_that_does_not_decode_to_the_module_fails(self):
        (self.pack / "title_bg.wasm.br").write_bytes(brotli.compress(b"something else", quality=11))
        ok, out = web_smoke.served_q11(self.pack, 1.03, False)
        self.assertFalse(ok)
        self.assertIn("does not decode", out)

    def test_no_copy_is_a_note_unless_precompressed_is_required(self):
        ok, out = web_smoke.served_q11(self.pack, 1.03, False)
        self.assertTrue(ok)
        self.assertIn("note title_bg.wasm", out)
        ok, out = web_smoke.served_q11(self.pack, 1.03, True)
        self.assertFalse(ok)
        self.assertIn("compresses it on the fly", out)

    def test_assets_and_a_pack_without_wasm_are_left_alone(self):
        (self.pack / "title_bg.wasm").unlink()
        (self.pack / "assets").mkdir()
        (self.pack / "assets" / "model.wasm").write_bytes(self.wasm)
        ok, out = web_smoke.served_q11(self.pack, 1.03, True)
        self.assertTrue(ok)
        self.assertIn("no wasm module", out)


@unittest.skipIf(brotli is None, "needs the brotli module")
class ServedQ11InTheRun(RunAgainstAStandIn):
    def run_with(self, quality, **kw):
        pack = make_pack(self.base, "<html>splash</html>")
        wasm = wasm_bytes()
        (pack / "title_bg.wasm").write_bytes(wasm)
        if quality:
            (pack / "title_bg.wasm.br").write_bytes(brotli.compress(wasm, quality=quality, lgwin=24))
        out = io.StringIO()
        with redirect_stdout(out):
            rc = web_smoke.cmd_run(Options(keel=str(self.keel), pack=str(pack), **kw))
        return rc, out.getvalue()

    def test_a_precompressed_q11_title_passes_and_the_row_is_in_the_summary(self):
        rc, out = self.run_with(11, require_precompressed=True)
        self.assertEqual(rc, 0, out)
        self.assertIn("| served-q11 | pass |", (self.base / "summary.md").read_text())

    def test_an_on_the_fly_title_fails_when_precompressed_is_required(self):
        rc, out = self.run_with(None, require_precompressed=True)
        self.assertEqual(rc, 1)
        self.assertIn("::error title=web-smoke served-q11::", out)
        self.assertEqual([c.split()[0] for c in self.calls()], ["slow-3g-splash", "live"])  # the browser checks still ran

    def test_the_default_does_not_fail_a_pack_with_no_copy(self):
        rc, out = self.run_with(None)
        self.assertEqual(rc, 0, out)


GUEST = "https://api.cubeage.com/cubeage.v1.AuthService/Guest"
# What headless Chrome logs when the page's fetch to the Cubeage API is refused for its 127.0.0.1 origin.
CORS_LINES = (
    "CONSOLE: Access to fetch at '%s' from origin 'http://127.0.0.1:41529' has been blocked by CORS policy: "
    "No 'Access-Control-Allow-Origin' header is present on the requested resource.\n"
    "CONSOLE: %s - Failed to load resource: net::ERR_FAILED\n" % (GUEST, GUEST))


class OfflineDependencyInTheRun(RunAgainstAStandIn):
    """A title whose boot signs in as a guest against an API that refuses the smoke's origin."""

    def test_a_good_boot_with_the_cors_blocked_sign_in_passes(self):
        rc, out = self.run_it("<html>splash\n" + CORS_LINES + "</html>")
        self.assertEqual(rc, 0, out)
        self.assertIn("offline dependencies", out)
        self.assertIn("AuthService", (self.base / "summary.md").read_text())

    def test_a_black_boot_with_the_cors_blocked_sign_in_still_fails(self):
        rc, out = self.run_it("<html>BLACK\n" + CORS_LINES + "</html>")
        self.assertEqual(rc, 1, out)
        self.assertIn("| boot | FAIL |", (self.base / "summary.md").read_text())

    def test_another_endpoint_failing_still_fails(self):
        other = "https://api.cubeage.com/cubeage.v1.LeaderboardService/Top"
        rc, out = self.run_it("<html>splash\nCONSOLE: %s - Failed to load resource: net::ERR_FAILED\n</html>" % other)
        self.assertEqual(rc, 1, out)
        self.assertIn("CORS-blocked or failed request: " + other, out)

    def test_the_sign_in_answering_with_an_error_still_fails(self):
        line = "CONSOLE: %s - Failed to load resource: the server responded with a status of 500 ()\n" % GUEST
        rc, out = self.run_it("<html>splash\n" + line + "</html>")
        self.assertEqual(rc, 1, out)

    def test_a_panic_still_fails_beside_the_sign_in(self):
        rc, out = self.run_it("<html>splash\n" + CORS_LINES + "CONSOLE: panicked at src/boot.rs:1\n</html>")
        self.assertEqual(rc, 1, out)
        self.assertIn("panic", out)

    def test_a_title_can_remove_the_default(self):
        rc, out = self.run_it("<html>splash\n" + CORS_LINES + "</html>", offline_dependency=[""])
        self.assertEqual(rc, 1, out)

    def test_a_title_can_add_its_own(self):
        other = "https://api.example.test/v1/Profile"
        page = "<html>splash\n%sCONSOLE: %s - Failed to load resource: net::ERR_FAILED\n</html>" % (CORS_LINES, other)
        rc, out = self.run_it(page)
        self.assertEqual(rc, 1, out)
        rc, out = self.run_it(page, offline_dependency=[*web_smoke.DEFAULT_OFFLINE, r"api\.example\.test/v1/Profile"])
        self.assertEqual(rc, 0, out)


class LiveKeel(unittest.TestCase):
    """The live title's VERSION.json keel field: recorded, and with --expect-keel it must be the pinned commit."""

    HOST = "https://title.example.invalid"

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def opener(self, body):
        def fake(req, timeout=None):
            self.assertEqual(req.full_url, self.HOST + "/VERSION.json")
            if isinstance(body, Exception):
                raise body
            return self.Response(body)
        return fake

    def live(self, body):
        return web_smoke.live_keel(self.HOST, opener=self.opener(body))

    def version(self, **fields):
        return json.dumps({"version": "1.0.0", "commit": "f" * 40, "built_at": "2027-01-15T05:10:00Z", **fields}).encode()

    def test_url_forms(self):
        self.assertEqual(web_smoke.version_url("title.example.invalid"), "https://title.example.invalid/VERSION.json")
        self.assertEqual(web_smoke.version_url("https://h.invalid/"), "https://h.invalid/VERSION.json")
        self.assertEqual(web_smoke.version_url("https://h.invalid/VERSION.json"), "https://h.invalid/VERSION.json")

    def test_the_keel_field_is_recorded(self):
        self.assertEqual(self.live(self.version(keel=SHA.upper()))[0], SHA)

    def test_a_missing_or_unusable_field_is_none(self):
        for body in (self.version(), self.version(keel="unknown"), self.version(keel=SHA[:9]), b"[]", b"<html>",
                     urllib.error.URLError("refused")):
            keel, why = self.live(body)
            self.assertIsNone(keel, body)
            self.assertIn("VERSION.json", why)

    def test_the_verdict_fails_on_a_mismatching_or_missing_field(self):
        self.assertTrue(web_smoke.keel_verdict(SHA, "", SHA)[0])
        self.assertFalse(web_smoke.keel_verdict("b" * 40, "", SHA)[0])
        self.assertFalse(web_smoke.keel_verdict(None, "no keel field", SHA)[0])

    def run_live(self, body, expect):
        out = io.StringIO()
        real = web_smoke.live_keel
        with tempfile.TemporaryDirectory() as d, redirect_stdout(out), \
                mock.patch.dict(os.environ, {"GITHUB_OUTPUT": d + "/out", "GITHUB_STEP_SUMMARY": d + "/sum"}), \
                mock.patch.object(web_smoke, "live_keel", lambda url: real(url, opener=self.opener(body))):
            args = ["live", "--url", self.HOST] + (["--expect-keel", expect] if expect else [])
            rc = web_smoke.main(args)
            return rc, pathlib.Path(d + "/out").read_text(), out.getvalue()

    def test_live_records_and_only_fails_when_a_commit_is_expected(self):
        rc, outputs, _ = self.run_live(self.version(keel=SHA), "")
        self.assertEqual((rc, outputs), (0, "keel=%s\n" % SHA))
        rc, outputs, _ = self.run_live(self.version(), "")
        self.assertEqual((rc, outputs), (0, "keel=\n"))
        self.assertEqual(self.run_live(self.version(keel=SHA), SHA)[0], 0)
        rc, _, out = self.run_live(self.version(keel="b" * 40), SHA)
        self.assertEqual(rc, 1)
        self.assertIn("::error title=web-smoke live keel::", out)
        self.assertEqual(self.run_live(self.version(), SHA)[0], 1)


if __name__ == "__main__":
    unittest.main()
