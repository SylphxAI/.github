"""DEC-0220: direct credentials cannot re-enter a group project."""
import unittest
from test_platform_ratchets import APP, ENGINE
import test_platform_ratchets as fixtures


class FalKeyTest(unittest.TestCase):
    setUp = fixtures.PlatformGitTest.setUp
    tearDown = fixtures.PlatformGitTest.tearDown
    git = fixtures.PlatformGitTest.git
    commit = fixtures.PlatformGitTest.commit
    check = fixtures.PlatformGitTest.check
    scan = fixtures.PlatformGitTest.scan

    def test_direct_fal_key_regression(self):
        key = "FAL_" + "KEY"
        base = self.commit({"README.md": "Fixture\n"})
        bad = self.commit({
            "src/video.rs": f'let key = std::env::var("{key}")?;\n',
            "scripts/render.py": f'key = os.environ["{key}"]\n',
            "sylphx.toml": f'[env]\n{key} = "required"\n',
            "deploy/app.yaml": f'- name: {key}\n',
            "web/src/request.ts": 'const key = process.env.FAL_API' + '_KEY;\n',
        })
        for repo in (APP, ENGINE, "EpiowAI/epiow", "Cubeage/cubeage-platform", "OzyrixLtd/website"):
            with self.subTest(repo=repo):
                status, output, rows = self.scan(base, bad, repo)
                self.assertEqual(status, 1, output)
                self.assertEqual(sorted((p, n) for p, n, rule in rows if rule == "no-direct-fal-key"), [
                    ("deploy/app.yaml", 1), ("scripts/render.py", 1), ("src/video.rs", 1),
                    ("sylphx.toml", 2), ("web/src/request.ts", 1),
                ])
        clean = self.commit({"src/video.rs": 'let key = std::env::var("SYLPHX_API_KEY")?;\n'})
        status, output, rows = self.scan(bad, clean, APP)
        self.assertEqual(status, 0, output)
        self.assertEqual(rows, [])
