#!/usr/bin/env python3
"""Tests for the stack-conformance ratchet."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "stack_conformance", ROOT / ".github" / "actions" / "stack-conformance" / "stack_conformance.py")
sc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sc)

class GitTest(unittest.TestCase):
    """check and all against a real repository with a base and a head commit."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.tmp.name
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo, *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, files):
        for path, text in files.items():
            p = pathlib.Path(self.repo, path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c")
        return self.git("rev-parse", "HEAD")

    def check(self, base, head, repository=""):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = sc.main(["check", "--repo", self.repo, "--base", base, "--head", head,
                          "--repository", repository, "--shared-source", str(ROOT), "--report", str(pathlib.Path(self.repo) / ".git" / "report.json")])
        return rc, out.getvalue()

    def test_storage_key_ratchet(self):
        path = "deploy/Config"
        base = self.commit({path: "CELLD_S3_ACCESS_KEY_ID\n"})
        clean = self.commit({path: "AWS_WEB_IDENTITY_TOKEN_FILE\n"})
        head = self.commit({
            path: "\x00CELLD_S3_ACCESS_KEY_ID\n",
            "deploy/block.env": "FABRIC_S3_SECRET_ACCESS_KEY\n",
            "deploy/lfs.yaml": "VCS_LFS_S3_ACCESS_KEY_ID\n",
            "deploy/backend.rs": "VCS_S3_SECRET_KEY\n",
            "deploy/job": "AWS_SECRET_ACCESS_KEY=redaction_marker\n",
            "deploy/file": "VCS_S3_CREDENTIALS_FILE\n",
            "deploy/voter": "FABRICD_S3_CREDENTIALS_FILE\n",
            "deploy/platform": "SYLPHX_API_KEY\n",
            "deploy/delegate": 'secret = "ACCESS_DELEGATE_KEY"\n',
            "deploy/money": "MONEY_SECRET_KEY\n",
            "deploy/billing": "SYLPHX_MONEY_API_KEY\n",
            "deploy/godsmith": "GODSMITH_AI_KEY\n",
            "deploy/lootling": "LOOTLING_AI_KEY\n",
            "deploy/profiles": "SPIRON_PROFILES_KEY\n",
            "deploy/registry": "registry.storage.s3.accesskey\n",
        })
        for name in ("infra", "sylphx-os", "sylphx-cell", "sylphx-fabric", "sylphx-vcs", "sylphx-data"):
            repo = "SylphxAI/" + name
            self.assertEqual([], sc.storage_keys.storage_errors(sc.Tree(self.repo, base), sc.Tree(self.repo, clean), repo))
            errors = sc.storage_keys.storage_errors(sc.Tree(self.repo, clean), sc.Tree(self.repo, head), repo)
            self.assertEqual(15, len(errors))
            self.assertNotIn("redaction_marker", str(errors))
        self.assertEqual([], sc.storage_keys.storage_errors(sc.Tree(self.repo, clean), sc.Tree(self.repo, head), "other/infra"))
        rc, output = self.check(clean, head, "SylphxAI/infra")
        self.assertEqual(1, rc)
        self.assertIn("new static-storage-key", output)
        self.assertNotIn("redaction_marker", output)

    def test_partial_clone(self):
        base = self.commit({"deploy/Config": "old\n"})
        head = self.commit({"deploy/Config": "CELLD_S3_ACCESS_KEY_ID\n"})
        self.git("config", "uploadpack.allowFilter", "true")
        with tempfile.TemporaryDirectory() as clone:
            self.git("clone", "--no-checkout", "--filter=blob:none", pathlib.Path(self.repo).as_uri(), clone)
            self.repo = clone
            self.assertTrue(sc.missing_git_objects(clone, base))
            rc, output = self.check(base, head, "SylphxAI/sylphx-cell")
            self.assertEqual(1, rc)
            self.assertIn("new static-storage-key", output)
            self.assertFalse(sc.missing_git_objects(clone, base))

    def test_profile_requires_storage_module(self):
        path = sc.adoption.PREFIX + "storage_keys.py"
        with sc.Tree(str(ROOT), "HEAD") as tree:
            profile = sc.adoption.source_profile(tree)
            self.assertIn(path, profile["sources"])
            read = tree.read
            from unittest.mock import patch
            with patch.object(tree, "read", lambda p: None if p == path else read(p)):
                with self.assertRaisesRegex(ValueError, "storage_keys checker dependency missing"):
                    sc.adoption.source_profile(tree)
