"""Command construction for Keel web-smoke checks."""

import unittest

from test_web_smoke import Options, web_smoke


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
