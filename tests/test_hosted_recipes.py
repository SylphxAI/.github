"""Exercise the shared hosted recipe ratchet against committed trees."""
import json
import pathlib
import unittest

import test_stack_conformance as suite

sc = suite.sc


class HostedRecipesTest(unittest.TestCase):
    setUp = suite.GitTest.setUp
    tearDown = suite.GitTest.tearDown
    git = suite.GitTest.git
    commit = suite.GitTest.commit
    check = suite.GitTest.check

    def test_hosted_dockerfile_inventory_ratchets_committed_paths(self):
        repo = "SylphxAI/sylphx"
        base = self.commit({"sylphx.toml": "[build]\n", "native/Dockerfile": "FROM scratch\n"})
        edit = self.commit({"native/Dockerfile": "FROM scratch\n# native\n", "Dockerfile.dockerignore": "out"})
        rc, output = self.check(base, edit, repo)
        self.assertEqual(rc, 0, output)
        report = json.loads((pathlib.Path(self.repo) / ".git/report.json").read_text())
        self.assertEqual(report["hosted_dockerfiles"], [{"manifest": None, "path": "native/Dockerfile"}])
        self.git("rm", "native/Dockerfile")
        clean = self.commit({})
        rc, output = self.check(edit, clean, repo)
        self.assertEqual(rc, 0, output)
        paths = ("native/Dockerfile", "fixtures/api.Dockerfile", "app/dockerFILE.intake", "Dockerfile")
        head = self.commit({**{p: "FROM scratch\n" for p in paths}, sc.BASELINE: "hosted-dockerfile Dockerfile\n"})
        rc, output = self.check(clean, head, repo)
        self.assertEqual(rc, 1, output)
        for path in paths:
            self.assertIn(f"new hosted-dockerfile {path!r}", output)
        self.assertIn("hosted-dockerfile baseline record cannot be added", output)

    def test_hosted_dockerfile_scope_and_custom_recipe(self):
        base = self.commit({"README.md": "test\n"})
        head = self.commit({"web/sylphx.toml": '[build]\ndockerfile = "./recipe"\n',
                            "web/recipe": "FROM scratch\n"})
        rc, output = self.check(base, head, "EpiowAI/sample")
        self.assertEqual(rc, 1, output)
        self.assertIn("new hosted-dockerfile 'recipe' via 'web/sylphx.toml'", output)
        rc, output = self.check(base, head, "Other/sample")
        self.assertEqual(rc, 0, output)
        self.git("rm", "web/sylphx.toml")
        renamed = self.commit({"web/Dockerfile": "FROM scratch\n"})
        self.assertIn("new hosted-dockerfile", self.check(head, renamed, "Cubeage/sample")[1])
        self.assertNotIn("new hosted-dockerfile", self.check(base, renamed, "Cubeage/sample")[1])
