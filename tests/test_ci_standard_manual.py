"""Repository-bound manual workflow contracts."""
import hashlib
import unittest

from test_ci_standard import CS, _MemTree


class ManualWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.policy = CS.load_policy()

    def check(self, name, text, *, declared=True, repo=None, pin=True):
        cls = "art-generation" if name == "store-art.yml" else "store-delivery"
        cfg = {"classes": [cls]} if declared else {}
        rules = self.policy["manual_workflow_pins"][cls]
        if pin:
            rules["sha256"][name] = hashlib.sha256(text.encode()).hexdigest()
        files = {".github/workflows/" + name: text}
        return CS._AL.check_manual_classes(_MemTree(files), files, cfg, self.policy, repo or rules["repository"])

    art = """on: {workflow_dispatch: {}}
permissions: {contents: read}
jobs:
  generate:
    runs-on: sylphx-linux-standard
    steps:
      - run: echo ok
"""
    ios = art.replace("    runs-on:", """    if: github.ref == 'refs/heads/main' && github.ref_protected
    environment: app-store-connect
    runs-on:""")
    play = ios.replace("environment: app-store-connect", """permissions: {contents: read, id-token: write}
    environment: google-play""")

    def test_scoped_opt_in(self):
        for name, text in [("store-art.yml", self.art), ("release-ios.yml", self.ios), ("play-track.yml", self.play)]:
            with self.subTest(name=name):
                self.assertFalse(self.check(name, text))
                self.assertTrue(self.check(name, text, declared=False))
                self.assertTrue(self.check(name, text, repo="Cubeage/other"))
                self.assertTrue(self.check(name, text.replace("echo ok", "echo drift"), pin=False))

    def test_even_pinned_unsafe_shapes_fail(self):
        for name, text in [("store-art.yml", self.art), ("release-ios.yml", self.ios), ("play-track.yml", self.play)]:
            for old, new in [
                ("workflow_dispatch", "pull_request"), ("workflow_dispatch", "push: {}, workflow_dispatch"),
                ("workflow_dispatch", "workflow_call"), ("contents: read", "contents: write"),
                ("steps:", "continue-on-error: true\n    steps:"),
                ("run: echo ok", "run: echo ok\n        continue-on-error: true"),
                ("steps:", "permissions: write-all\n    steps:"),
                ("jobs:", "on: push\njobs:"), ("jobs:", "jobs: &anchor"),
            ]:
                with self.subTest(name=name, mutation=new):
                    self.assertTrue(self.check(name, text.replace(old, new)))

    def test_environment_and_ref_are_mandatory(self):
        self.assertTrue(self.check("release-ios.yml", self.art))
        self.assertTrue(self.check("release-ios.yml", self.ios.replace("main", "dev")))
        self.assertTrue(self.check("play-track.yml", self.play.replace("google-play", "test")))
        self.assertTrue(self.check("play-track.yml", self.play.replace("id-token", "packages")))

    def test_formal_does_not_promote_rollout(self):
        for repo in ("tycoon-engine", "hk-mahjong-tycoon", "cubeage-kit", "cubeage-platform", "fun-big2-keel"):
            mode, _, required, *_ = CS._resolve_mode_and_allowlist("Cubeage/" + repo, {}, self.policy, None)
            self.assertTrue(required)
            self.assertNotEqual(mode, "enforce")
