"""The platform rename preserves exact policy scope, not just happy-path names."""
import json
import pathlib
import tempfile
import unittest

from test_chat_senders import run_check
from test_game_cache import BAD, GitFixture, a, sc

NAMES = ("SylphxAI/cloud", "SylphxAI/sylphx")
OTHERS = ("Example/sylphx", "SylphxAI/sylphx-other", "SylphxAI/other")


class PlatformRenameTests(unittest.TestCase):
    def test_chat_senders_keep_both_path_and_repository_scope(self):
        for repo in NAMES + OTHERS:
            for path in ("services/notify/src/send.rs",
                         "services/ai/src/telegram_operator_bot/send.rs", "services/other/send.rs"):
                with self.subTest(repo=repo, path=path):
                    result = run_check('const API: &str = "https://api.telegram.org";\n',
                                       path, repository=repo)
                    self.assertEqual(result.returncode == 0,
                                     repo in NAMES and not path.startswith("services/other/"), result.stdout)

    def test_model_catalog_source_and_exemptions_remain_exact(self):
        for repo in NAMES + OTHERS:
            with self.subTest(repo=repo):
                data = {"version": 1, "aliases": ["example/model-latest"],
                        "source": {"repository": repo, "commit": "a" * 40,
                                   "path": "catalog/aliases.json", "sha256": "b" * 64}}
                with tempfile.TemporaryDirectory() as directory:
                    path = pathlib.Path(directory) / "aliases.json"
                    path.write_text(json.dumps(data))
                    if repo in NAMES:
                        self.assertEqual(sc.model_pins.load_aliases(path), frozenset(data["aliases"]))
                    else:
                        with self.assertRaises(ValueError):
                            sc.model_pins.load_aliases(path)
                self.assertEqual(bool(sc.model_pins.exemption(repo, "services/ai/migrations/1.sql")),
                                 repo in NAMES)
                self.assertIsNone(sc.model_pins.exemption(repo, "services/other/src/model.rs"))
                self.assertEqual(bool(a.downstream_pattern(repo)), repo in NAMES)
                self.assertEqual(a.owns_provider(repo, "services/auth/src/provider.rs", "auth"), repo in NAMES)

    def test_cache_domain_scope_through_required_cli_before_and_after_rename(self):
        for repo, path, expected in ((repo, path, expected) for repo in NAMES for path, expected in
                (("src/credentials.rs", 0), ("services/money/src/shop.rs", 1))):
            with self.subTest(repo=repo, path=path), tempfile.TemporaryDirectory() as directory:
                fixture = GitFixture(directory)
                fixture.write({path: BAD["rs"]})
                fixture.commit()
                result, report = fixture.check(repository=repo)
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                self.assertEqual(any(row["rule"] == "cache-economy" for row in report["findings"]), bool(expected))
        for repo in OTHERS:
            self.assertTrue(a.cache_economy_applicability(repo, "src/credentials.rs"))


if __name__ == "__main__":
    unittest.main()
