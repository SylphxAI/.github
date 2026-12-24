#!/usr/bin/env python3
"""Tests for the keel-repin action: pin discovery, rewrite, the build check and the pull request."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
import urllib.error
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
ACTION = ROOT / ".github" / "actions" / "keel-repin"
SPEC = importlib.util.spec_from_file_location("keel_repin", ACTION / "keel_repin.py")
keel_repin = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(keel_repin)

OLD = "a" * 40
NEW_TAG = "keel-verified-2026-10-03-1"
OLD_TAG = "keel-weekly-2026-09-28"
PUBLICATIONS = {}


def fixture_publication(tag, sha):
    version, status, _ = PUBLICATIONS.get(sha, ("0.3.1234", 0, "exit 0\n"))
    if status:
        raise keel_repin.Refused("public publication is not ready")
    return version


class PublicReleaseFixture(unittest.TestCase):
    """Keep old queue/ownership scenarios offline; install a process-level CLI stand-in."""
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(keel_repin, "published_release", side_effect=fixture_publication).start()
        original_run = keel_repin.run

        def run(command, **kwargs):
            if command[:3] == ["cargo", "install", "sylphx-keel-cli"]:
                version = command[command.index("--version") + 1].removeprefix("=")
                self.assertIn("--locked", command)
                install = pathlib.Path(command[command.index("--root") + 1]) / "bin/keel"
                install.parent.mkdir(parents=True)
                body = next((body for ver, _, body in reversed(list(PUBLICATIONS.values())) if ver == version), "exit 0\n")
                install.write_text('#!/bin/sh\nset -eu\n'
                    f'if [ "$*" = "--version" ]; then echo "keel {version}"; exit 0; fi\n'
                    f'test "$*" = "migrate --registry {version}" || test "$*" = "migrate --check --registry {version}"\n'
                    + body)
                install.chmod(0o755)
                return subprocess.CompletedProcess(command, 0, "", "")
            return original_run(command, **kwargs)
        mock.patch.object(keel_repin, "run", side_effect=run).start()


def git(cwd, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, text=True, capture_output=True).stdout.strip()


def make_keel_remote(base: pathlib.Path, cli: str = "exit 0\n", *,
                     version: str = "0.3.1234", version_status: int = 0) -> tuple[str, str]:
    """A tagged Keel repository with a stand-in release installer and CLI."""
    work = base / "keel-work"
    work.mkdir()
    git(work, "init", "-q", "-b", "main")
    (work / "f").write_text("keel")
    (work / "scripts").mkdir()
    (work / "tools").mkdir()
    (work / "tools/release.py").write_text(
        'import sys\n'
        'assert sys.argv[1:] == ["--version-only"]\n'
        f'print({version!r})\n'
        f'sys.exit({version_status})\n')
    (work / "scripts/install_cli.sh").write_text(
        '#!/bin/sh\nset -eu\n'
        'test "$#" -eq 2\n'
        f'test "$1" = "{version}"\n'
        'mkdir -p "$2/bin"\n'
        'cat > "$2/bin/keel" <<\'CLI\'\n'
        '#!/bin/sh\nset -eu\n'
        'test "$*" = "migrate --check"\n' + cli +
        'CLI\nchmod +x "$2/bin/keel"\n')
    git(work, "add", ".")
    git(work, "commit", "-q", "-m", "keel")
    sha = git(work, "rev-parse", "HEAD")
    PUBLICATIONS.pop(sha, None)
    PUBLICATIONS[sha] = (version, version_status, cli)
    git(work, "tag", "-a", NEW_TAG, "-m", "tag")
    bare = base / "keel.git"
    git(base, "clone", "-q", "--bare", str(work), str(bare))
    return str(bare), sha


def make_title(base: pathlib.Path, files: dict[str, str]) -> pathlib.Path:
    repo = base / "title"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    for name, text in files.items():
        p = repo / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    # An origin with no branches, so the branch-exists check has something to ask.
    origin = base / "origin.git"
    git(base, "init", "-q", "--bare", str(origin))
    git(repo, "remote", "add", "origin", str(origin))
    return repo


TITLE = {
    "Cargo.toml": (
        "[dependencies]\n"
        f'# Keel tag: {OLD_TAG}\n'
        f'keel-net = {{ git = "https://github.com/SylphxAI/keel", rev = "{OLD}" }}\n'
        f'keel-ui = {{ git = "https://github.com/SylphxAI/keel.git", rev = "{OLD}", features = ["x"] }}\n'
        'serde = { git = "https://github.com/other/serde", rev = "' + "c" * 40 + '" }\n'
        'keel-pinned = { git = "https://github.com/SylphxAI/keel-website", rev = "' + "d" * 40 + '" }\n'
    ),
    "deps/keel.rev": OLD + "\n",
    "Dockerfile": f"# built at keel {OLD[:7]}\nRUN echo {OLD}\n",
    ".cargo/config.toml": f'rev = "{OLD}"\n',
    "vendor/x/Cargo.toml": f'keel-net = {{ git = "https://github.com/SylphxAI/keel", rev = "{OLD}" }}\n',
    "CHANGELOG.md": f"moved from {OLD}\n",
    "src/lib.rs": "fn main() {}\n",
}


class PinsTest(unittest.TestCase):
    def test_tag_order_and_shape(self):
        self.assertLess(keel_repin.tag_key(OLD_TAG), keel_repin.tag_key(NEW_TAG))
        self.assertLess(keel_repin.tag_key("keel-verified-2026-10-03-1"), keel_repin.tag_key("keel-verified-2026-10-03-2"))
        self.assertLess(keel_repin.tag_key("keel-weekly-2026-10-03"), keel_repin.tag_key("keel-verified-2026-10-03-1"))
        self.assertIsNone(keel_repin.tag_key("v1.2.3"))
        self.assertIsNone(keel_repin.tag_key("keel-verified-latest"))

    def test_resolve_peels_annotated_tag(self):
        with tempfile.TemporaryDirectory() as d:
            remote, sha = make_keel_remote(pathlib.Path(d))
            self.assertEqual(keel_repin.resolve_tag(NEW_TAG, remote), sha)
            with self.assertRaises(keel_repin.Refused):
                keel_repin.resolve_tag("keel-verified-2020-01-01-1", remote)
            with self.assertRaises(keel_repin.Refused):
                keel_repin.resolve_tag("main", remote)

    def test_latest_picks_the_newest_verified_tag(self):
        with tempfile.TemporaryDirectory() as d:
            remote, sha = make_keel_remote(pathlib.Path(d))
            work = pathlib.Path(d) / "keel-work"
            git(work, "tag", "keel-verified-2026-09-30-2")
            git(work, "tag", "keel-verified-2026-10-03-10")
            git(work, "tag", "keel-weekly-2026-10-05")
            git(work, "push", "-q", remote, "--tags")
            self.assertEqual(keel_repin.newest_verified_tag(remote), "keel-verified-2026-10-03-10")

    def test_find_and_rewrite(self):
        with tempfile.TemporaryDirectory() as d:
            repo = make_title(pathlib.Path(d), TITLE)
            self.assertEqual(keel_repin.find_pins(repo), [OLD])  # not the other repos, not vendor/
            new = "b" * 40
            changed = keel_repin.rewrite(repo, [OLD], new, NEW_TAG)
            self.assertEqual(sorted(changed), ["Cargo.toml", "deps/keel.rev"])
            cargo = (repo / "Cargo.toml").read_text()
            self.assertEqual(cargo.count(new), 2)
            self.assertIn(f"# Keel tag: {NEW_TAG}", cargo)
            self.assertIn("c" * 40, cargo)  # other dependencies untouched
            self.assertIn("d" * 40, cargo)  # keel-website is not Keel
            self.assertEqual((repo / "deps/keel.rev").read_text(), new + "\n")
            self.assertEqual((repo / "Dockerfile").read_text(), TITLE["Dockerfile"])
            self.assertEqual((repo / ".cargo/config.toml").read_text(), TITLE[".cargo/config.toml"])
            self.assertIn(OLD, (repo / "vendor/x/Cargo.toml").read_text())  # vendor/ is the hook's
            self.assertIn(OLD, (repo / "CHANGELOG.md").read_text())

    def test_rewrite_preserves_full_and_short_shas_outside_declared_pins(self):
        with tempfile.TemporaryDirectory() as directory:
            receipt = f'{{"VERSION.keel":"{OLD}","short":"{OLD[:7]}"}}\r\n'
            historical = {
                "docs/parity/example/2026-10-31/receipt.json": receipt,
                "docs/evidence/2026-10-31/Cargo.toml": TITLE["Cargo.toml"],
                "receipts/2026-10-31/KEEL_PIN": OLD + "\n",
                "docs/quality/2026-10-31-receipt.json": receipt,
            }
            files = {**TITLE, **historical, "KEEL_PIN": OLD + "\n", "deps/keel.version": "0.1.1\n",
                     "src/provenance.rs": f'const RECORDED: &str = "{OLD}";\n'}
            root = make_title(pathlib.Path(directory), files)
            before = {name: (root / name).read_bytes() for name in files}
            changed = keel_repin.rewrite(root, [OLD], "b" * 40, NEW_TAG, version="0.3.1234")
            self.assertEqual(set(changed), {"Cargo.toml", "deps/keel.rev", "deps/keel.version", "KEEL_PIN"})
            for name in set(files) - set(changed):
                self.assertEqual((root / name).read_bytes(), before[name], name)
            self.assertEqual((root / "deps/keel.version").read_text(), "0.3.1234\n")
            self.assertEqual(keel_repin.find_pins(root), ["b" * 40])
            self.assertEqual(keel_repin.rewrite(root, [OLD], "b" * 40, NEW_TAG, version="0.3.1234"), [])

    def test_tag_pin_moves(self):
        with tempfile.TemporaryDirectory() as d:
            repo = make_title(pathlib.Path(d), {
                "Cargo.toml": f'keel-net = {{ git = "https://github.com/SylphxAI/keel", tag = "{OLD_TAG}" }}\n'})
            self.assertEqual(keel_repin.find_pins(repo), [])
            self.assertTrue(keel_repin.has_tag_pins(repo))
            keel_repin.rewrite(repo, [], "b" * 40, NEW_TAG)
            self.assertIn(f'tag = "{NEW_TAG}"', (repo / "Cargo.toml").read_text())

    def test_lock_packages(self):
        lock = (
            '[[package]]\nname = "keel-net"\nsource = "git+https://github.com/SylphxAI/keel?rev=%s#%s"\n\n'
            '[[package]]\nname = "serde"\nsource = "registry+https://github.com/rust-lang/crates.io-index"\n' % (OLD, OLD)
        )
        self.assertEqual(keel_repin.lock_packages(lock), ["keel-net"])

    def test_a_name_locked_at_two_keel_commits_gets_its_full_package_id(self):
        # The title pins one Keel commit and a dependency (a title kit) pins another, so the lock
        # holds keel-ai twice and `cargo update -p keel-ai` is ambiguous.
        kit = "e" * 40
        src = 'source = "git+https://github.com/SylphxAI/keel?rev=%s#%s"\n'
        lock = (
            '[[package]]\nname = "keel-ai"\nversion = "0.1.0"\n' + src % (kit, kit) + "\n"
            '[[package]]\nname = "keel-ai"\nversion = "0.1.0"\n' + src % (OLD, OLD) + "\n"
            '[[package]]\nname = "keel-net"\nversion = "0.2.0"\n' + src % (OLD, OLD) + "\n"
            '[[package]]\nname = "serde"\nversion = "1.0.0"\nsource = "registry+https://github.com/rust-lang/crates.io-index"\n'
        )
        self.assertEqual(keel_repin.lock_update_specs(lock, [OLD]),
                         [f"git+https://github.com/SylphxAI/keel?rev={OLD}#keel-ai@0.1.0", "keel-net"])
        # No moved commit among them: every entry of the ambiguous name is named exactly.
        self.assertEqual(keel_repin.lock_update_specs(lock, []), [
            f"git+https://github.com/SylphxAI/keel?rev={kit}#keel-ai@0.1.0",
            f"git+https://github.com/SylphxAI/keel?rev={OLD}#keel-ai@0.1.0", "keel-net"])

    @unittest.skipUnless(shutil.which("cargo") and shutil.which("git"), "needs cargo")
    def test_the_full_package_id_is_one_cargo_accepts(self):
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            revs = {}
            for lib in ("kit-keel", "title-keel"):
                w = base / lib
                (w / "src").mkdir(parents=True)
                (w / "Cargo.toml").write_text('[package]\nname = "keel-ai"\nversion = "0.1.0"\nedition = "2021"\n')
                (w / "src" / "lib.rs").write_text("")
                git(w, "init", "-q", "-b", "main")
                git(w, "add", "-A")
                git(w, "commit", "-q", "-m", "one")
                revs[lib] = [git(w, "rev-parse", "HEAD")]
                (w / "src" / "lib.rs").write_text("// two\n")
                git(w, "commit", "-q", "-am", "two")
                revs[lib].append(git(w, "rev-parse", "HEAD"))
            def manifest(name, deps):
                (base / name / "src").mkdir(parents=True, exist_ok=True)
                (base / name / "src" / "lib.rs").write_text("")
                (base / name / "Cargo.toml").write_text(
                    f'[package]\nname = "{name}"\nversion = "0.1.0"\nedition = "2021"\n[dependencies]\n' + deps)
            manifest("kit", f'keel-ai = {{ git = "file://{base}/kit-keel", rev = "{revs["kit-keel"][0]}" }}\n')
            manifest("app", f'keel-ai = {{ git = "file://{base}/title-keel", rev = "{revs["title-keel"][0]}" }}\n'
                            'kit = { path = "../kit" }\n')
            env = {**os.environ, "CARGO_HOME": str(base / "cargo-home"), "CARGO_NET_OFFLINE": "false"}
            app = base / "app"
            subprocess.run(["cargo", "generate-lockfile", "-q"], cwd=app, env=env, check=True, capture_output=True)
            lock = (app / "Cargo.lock").read_text()
            # lock_entries keys on the Keel URL; stand the local remotes in for it.
            shown = lock.replace(f"file://{base}/title-keel", "https://github.com/SylphxAI/keel")
            self.assertEqual(len([e for e in keel_repin.lock_entries(shown) if e[0] == "keel-ai"]), 1)
            old, new = revs["title-keel"]
            (app / "Cargo.toml").write_text((app / "Cargo.toml").read_text().replace(old, new))
            specs = [f"git+file://{base}/title-keel?rev={old}#keel-ai@0.1.0"]
            p = subprocess.run(["cargo", "update", "-p", "keel-ai"], cwd=app, env=env, capture_output=True, text=True)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("ambiguous", p.stderr)
            subprocess.run(["cargo", "update", *sum((["-p", x] for x in specs), [])], cwd=app, env=env, check=True,
                           capture_output=True)
            lock = (app / "Cargo.lock").read_text()
            self.assertIn(f"title-keel?rev={new}", lock)
            self.assertIn(f"kit-keel?rev={revs['kit-keel'][0]}", lock)  # the kit's own Keel commit is left as it is


class RunTest(PublicReleaseFixture):
    def run_cmd(self, repo, remote, check, extra=()):
        report = repo.parent / "report.json"
        rc = keel_repin.main(["run", "--root", str(repo), "--tag", NEW_TAG, "--remote", remote,
                              "--check-command", check, "--report", str(report), *extra])
        return rc, json.loads(report.read_text())

    def test_ok_and_failed_check(self):
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            remote, sha = make_keel_remote(base)
            repo = make_title(base, TITLE)
            rc, rep = self.run_cmd(repo, remote, "echo fine")
            self.assertEqual((rc, rep["status"], rep["sha"]), (0, "ok", sha))
            self.assertEqual(rep["old"], [OLD])
            self.assertIn("Cargo.toml", rep["changed"])
            git(repo, "checkout", "-q", "--", ".")
            rc, rep = self.run_cmd(repo, remote, "echo 'error[E0432]: unresolved import SavePort' >&2; exit 101")
            self.assertEqual((rc, rep["status"], rep["stage"]), (0, "failed", "check"))
            self.assertIn("SavePort", rep["log"])
            self.assertIn("Cargo.toml", rep["changed"])  # the pin still moves; the break is the content of the draft

    def test_the_target_release_version_installs_into_the_cargo_root(self):
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            remote, _ = make_keel_remote(base, 'touch migrated.rs\n', version="0.7.9876")
            repo = make_title(base, TITLE)
            rc, rep = self.run_cmd(repo, remote, "touch build-checked")
            self.assertEqual((rc, rep["status"], rep["stage"]), (0, "ok", ""), rep["log"])
            self.assertTrue((repo / "migrated.rs").exists())
            self.assertTrue((repo / "build-checked").exists())
            self.assertIn("0.7.9876", rep["log"])

    def test_public_adoption_preserves_dated_receipts_and_migrates_active_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            base = pathlib.Path(directory)
            version = "0.3.1234"
            cli = ("test ! -e docs/parity\n"
                   "test ! -e evidence\n"
                   "test ! -e receipts\n"
                   "test -f src/receipt-parser.rs\n"
                   "python3 - <<'MIGRATE'\n"
                   "from pathlib import Path\n"
                   "p = Path('Cargo.toml')\n"
                   "p.write_text(p.read_text().replace('=0.1.1', '=0.3.1234'))\n"
                   "p = Path('src/lib.rs')\n"
                   "p.write_text(p.read_text().replace('old_api', 'current_api'))\n"
                   "Path('src/generated.rs').write_text('// generated intent\\n')\n"
                   "MIGRATE\n")
            remote, sha = make_keel_remote(base, cli, version=version)
            manifest = '[dependencies]\nkeel={package="sylphx-keel-engine",version="=0.1.1",default-features=false}\n'
            receipts = {
                "docs/parity/example/2026-10-31/receipt.json": json.dumps({"VERSION.keel": OLD}) + "\r\n",
                "evidence/2026-10-31/Cargo.toml": manifest,
                "receipts/2026-10-31/source.rs": "use old_api;\n",
                "evidence/2026-10-31/Dockerfile": "FROM rust\nRUN keel pack --profile web\n",
            }
            root = make_title(base, {**receipts, "Cargo.toml": manifest, "Cargo.lock": "version = 4\n",
                                    "deps/keel.rev": OLD + "\n", "KEEL_PIN": OLD + "\n",
                                    "deps/keel.version": "0.1.1\n", "src/lib.rs": "use old_api;\n",
                                    "Dockerfile": "FROM rust AS pack\nRUN keel pack --profile web\n",
                                    "src/receipt-parser.rs": "use old_api;\n"})
            before = {name: (root / name).read_bytes() for name in receipts}
            original = keel_repin.run
            def resolve(command, **kwargs):
                if command[:2] == ["cargo", "metadata"]:
                    (root / "Cargo.lock").write_text('version=4\n[[package]]\nname="sylphx-keel-engine"\n'
                        'version="0.3.1234"\nsource="registry+https://github.com/rust-lang/crates.io-index"\n')
                    return subprocess.CompletedProcess(command, 0, "", "")
                return original(command, **kwargs)
            with mock.patch.object(keel_repin, "run", side_effect=resolve):
                _, report = self.run_cmd(root, remote, "true")
            self.assertEqual(report["status"], "ok", report["log"])
            self.assertEqual(keel_repin.registry_versions(root), [version])
            self.assertEqual((root / "deps/keel.version").read_text().strip(), version)
            self.assertEqual((root / "deps/keel.rev").read_text().strip(), sha)
            self.assertEqual((root / "KEEL_PIN").read_text().strip(), sha)
            self.assertIn('version="0.3.1234"', (root / "Cargo.lock").read_text())
            self.assertEqual((root / "src/lib.rs").read_text(), "use current_api;\n")
            self.assertEqual((root / "src/receipt-parser.rs").read_text(), "use old_api;\n")
            self.assertTrue((root / "src/generated.rs").exists())
            self.assertIn("ARG SYLPHX_GIT_COMMIT_SHA", (root / "Dockerfile").read_text())
            for name, content in before.items():
                self.assertEqual((root / name).read_bytes(), content, name)
            self.assertFalse(set(receipts).intersection(report["changed"]))

    def test_failed_migration_does_not_copy_partial_source_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            base = pathlib.Path(directory)
            remote, _ = make_keel_remote(base, 'echo partial > src/lib.rs\nexit 1\n')
            root = make_title(base, TITLE)
            before = (root / "src/lib.rs").read_bytes()
            _, report = self.run_cmd(root, remote, "true")
            self.assertEqual((report["status"], report["stage"]), ("failed", "migrate"))
            self.assertEqual((root / "src/lib.rs").read_bytes(), before)

    def test_release_version_failure_stops_before_install_or_build(self):
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            remote, _ = make_keel_remote(base, 'touch migrated.rs\n', version_status=41)
            repo = make_title(base, TITLE)
            rc, rep = self.run_cmd(repo, remote, "touch build-checked")
            self.assertEqual((rc, rep["status"], rep["stage"]), (0, "failed", "migrate"))
            self.assertIn("publication is not ready", rep["log"])
            self.assertFalse((repo / "migrated.rs").exists())
            self.assertFalse((repo / "build-checked").exists())
            self.assertNotIn("$ bash", rep["log"])

    def test_android_signing_migration_failure_stops_the_repin_preflight(self):
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            remote, _ = make_keel_remote(base, (
                'test -f app/keel.toml\n'
                'echo "Android signing identity migration (#5144): add [mobile.android.signing] key_alias"\n'
                'exit 1\n'))
            config = '[mobile.android]\npackage = "com.example.game"\n'
            repo = make_title(base, {**TITLE, "app/keel.toml": config})
            rc, rep = self.run_cmd(repo, remote, "touch build-checked", ["--check-dir", "app"])
            self.assertEqual((rc, rep["status"], rep["stage"]), (0, "failed", "migrate"))
            self.assertIn("#5144", rep["log"])
            self.assertIn("[mobile.android.signing]", rep["log"])
            self.assertFalse((repo / "app/build-checked").exists())
            self.assertEqual((repo / "app/keel.toml").read_text(), config)
            _, body = keel_repin.pr_text(rep)
            self.assertIn("Draft: the migration check fails", body)
            self.assertIn("#5144", body)

    def test_an_empty_build_check_does_not_skip_migrations(self):
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            remote, _ = make_keel_remote(base, 'echo "migration still needed"\nexit 1\n')
            repo = make_title(base, TITLE)
            rc, rep = self.run_cmd(repo, remote, "")
            self.assertEqual((rc, rep["status"], rep["stage"]), (0, "failed", "migrate"))
            self.assertIn("migration still needed", rep["log"])

    def test_already_pinned_and_branch_exists_and_no_pin(self):
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            remote, sha = make_keel_remote(base)
            pinned = make_title(base, {"deps/keel.rev": sha + "\n", "Cargo.toml": 'keel = { package = "sylphx-keel-engine", version = "=0.3.1234", default-features = false }\n'})
            rc, rep = self.run_cmd(pinned, remote, "true")
            self.assertEqual((rc, rep["status"]), (0, "unchanged"))
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            remote, _ = make_keel_remote(base)
            repo = make_title(base, TITLE)
            git(repo, "push", "-q", "origin", f"HEAD:refs/heads/{keel_repin.BRANCH_PREFIX}{NEW_TAG}")
            rc, rep = self.run_cmd(repo, remote, "true")
            self.assertEqual((rc, rep["status"]), (0, "branch-exists"))
            self.assertIn(OLD, (repo / "deps/keel.rev").read_text())  # untouched
            rc, rep = self.run_cmd(repo, remote, "true", ["--ignore-branch"])
            self.assertEqual(rep["status"], "ok")
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            remote, _ = make_keel_remote(base)
            repo = make_title(base, {"src/lib.rs": "fn main() {}\n"})
            report = base / "r.json"
            self.assertEqual(keel_repin.main(["run", "--root", str(repo), "--tag", NEW_TAG, "--remote", remote,
                                              "--report", str(report)]), 1)

    def test_stale_version_file_is_repaired_when_facade_and_source_already_match(self):
        with tempfile.TemporaryDirectory() as directory:
            base = pathlib.Path(directory)
            remote, sha = make_keel_remote(base)
            root = make_title(base, {"deps/keel.rev": sha + "\n", "deps/keel.version": "0.1.1\n",
                "Cargo.toml": 'keel={package="sylphx-keel-engine",version="=0.3.1234",default-features=false}\n'})
            _, report = self.run_cmd(root, remote, "true")
            self.assertEqual(report["status"], "ok", report["log"])
            self.assertEqual(report["changed"], ["deps/keel.version"])
            self.assertEqual((root / "deps/keel.version").read_text(), "0.3.1234\n")

    def test_title_hook_replaces_the_rewrite(self):
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            remote, sha = make_keel_remote(base)
            files = dict(TITLE)
            files["tools/repin_keel.sh"] = '#!/usr/bin/env bash\necho "$1" > hook-ran.txt\n'
            repo = make_title(base, files)
            rc, rep = self.run_cmd(repo, remote, "true")
            self.assertEqual((rc, rep["status"]), (0, "ok"))
            self.assertEqual((repo / "hook-ran.txt").read_text().strip(), NEW_TAG)
            self.assertIn(sha, (repo / "deps/keel.rev").read_text())  # provenance follows the registry migration
            self.assertIn("hook-ran.txt", rep["changed"])

    def test_build_output_that_git_does_not_ignore_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            remote, _ = make_keel_remote(base)
            repo = make_title(base, TITLE)
            report = base / "r.json"
            rc = keel_repin.main(["run", "--root", str(repo), "--tag", NEW_TAG, "--remote", remote,
                                  "--check-command", "mkdir -p target && echo x > target/o", "--report", str(report)])
            self.assertEqual(rc, 1)


class RegistryContractTest(unittest.TestCase):
    def test_legacy_git_facade_is_migratable_rather_than_a_registry_version(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_title(pathlib.Path(directory), {"Cargo.toml": '[dependencies]\nkeel={package="sylphx-keel-engine",git="https://github.com/SylphxAI/keel",rev="' + OLD + '"}\n'})
            self.assertEqual(keel_repin.registry_versions(root), [])
            self.assertEqual(keel_repin.find_pins(root), [OLD])

    def test_channel_must_bind_the_tag_to_its_actual_source_and_public_packages(self):
        entry = {"tag": NEW_TAG, "commit": OLD, "version": "0.1.5930"}
        for change, yanked, succeeds in (({}, False, True), ({"commit": "b" * 40}, False, False),
                                          ({"tag": OLD_TAG}, False, False), ({}, True, False)):
            def command(args, **kwargs):
                self.assertEqual(args[1:4], ["release", "download", NEW_TAG])
                directory = pathlib.Path(args[args.index("--dir") + 1])
                (directory / "channel.json").write_text(json.dumps({"releases": [{**entry, **change}]}))
                return subprocess.CompletedProcess(args, 0, "", "")
            def package(request, **kwargs):
                name, version = request.full_url.split("/")[-2:]
                return io.BytesIO(json.dumps({"version": {"crate": name, "num": version, "yanked": yanked}}).encode())
            with self.subTest(change=change, yanked=yanked), mock.patch.object(keel_repin, "run", side_effect=command), \
                    mock.patch.object(keel_repin.urllib.request, "urlopen", side_effect=package) as fetch:
                if succeeds:
                    self.assertEqual(keel_repin.published_release(NEW_TAG, OLD), "0.1.5930")
                    self.assertEqual(fetch.call_count, 2)
                else:
                    with self.assertRaises(keel_repin.Refused):
                        keel_repin.published_release(NEW_TAG, OLD)
                    if change:
                        fetch.assert_not_called()

    def test_missing_publication_does_not_install_or_rewrite(self):
        with tempfile.TemporaryDirectory() as directory:
            base = pathlib.Path(directory)
            remote, _ = make_keel_remote(base)
            root = make_title(base, TITLE)
            before = {name: (root / name).read_bytes() for name in TITLE}
            report = base / "report.json"
            with mock.patch.object(keel_repin, "published_release", side_effect=keel_repin.Refused("channel absent")), \
                    mock.patch.object(keel_repin, "check_migrations") as install:
                rc = keel_repin.main(["run", "--root", str(root), "--tag", NEW_TAG, "--remote", remote,
                                      "--report", str(report), "--check-command", "touch built"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(report.read_text())["status"], "failed")
            install.assert_not_called()
            self.assertEqual(before, {name: (root / name).read_bytes() for name in TITLE})
            self.assertFalse((root / "built").exists())

    def test_registry_only_consumer_poll_needs_no_git_source_pin(self):
        with tempfile.TemporaryDirectory() as directory:
            base = pathlib.Path(directory)
            remote, _ = make_keel_remote(base)
            root = make_title(base, {"Cargo.toml": '[dependencies]\nkeel = { package="sylphx-keel-engine", version="=0.1.5930", default-features=false }\n'})
            output = base / "outputs"
            gh = fake_gh(base, {"pr list": "0"})
            with mock.patch.dict(os.environ, {"KEEL_REPIN_GH": str(gh), "GITHUB_OUTPUT": str(output)}), \
                    mock.patch.object(keel_repin, "published_release", return_value="0.1.5931"):
                self.assertEqual(keel_repin.main(["poll", "--root", str(root), "--remote", remote]), 0)
            self.assertIn("needed=true", output.read_text())
            self.assertNotIn("compare/", (base / "gh-calls.txt").read_text() if (base / "gh-calls.txt").exists() else "")

    def test_matching_root_version_does_not_hide_an_older_child_facade(self):
        with tempfile.TemporaryDirectory() as directory:
            base = pathlib.Path(directory)
            remote, _ = make_keel_remote(base)
            manifest = '[dependencies]\nkeel={package="sylphx-keel-engine",version="=%s",default-features=false}\n'
            root = make_title(base, {"Cargo.toml": manifest % "0.1.5931", "child/Cargo.toml": manifest % "0.1.5930"})
            output = base / "outputs"
            gh = fake_gh(base, {"pr list": "0"})
            with mock.patch.dict(os.environ, {"KEEL_REPIN_GH": str(gh), "GITHUB_OUTPUT": str(output)}), \
                    mock.patch.object(keel_repin, "published_release", return_value="0.1.5931"):
                self.assertEqual(keel_repin.main(["poll", "--root", str(root), "--remote", remote]), 0)
            self.assertIn("needed=true", output.read_text())

    def test_mixed_transitive_lock_is_refused_after_resolution(self):
        for package in ('name="sylphx-keel-ui"\nversion="0.1.5929"\nsource="registry+https://github.com/rust-lang/crates.io-index"',
                        'name="keel-ui"\nversion="0.1.0"\nsource="git+https://github.com/SylphxAI/keel?rev=' + OLD + '#' + OLD + '"'):
            with self.subTest(package=package), tempfile.TemporaryDirectory() as directory:
                root = make_title(pathlib.Path(directory), {"Cargo.toml": "[package]\n", "Cargo.lock": "[[package]]\n" + package + "\n"})
                original = keel_repin.run
                def resolve(command, **kwargs):
                    if command[:2] == ["cargo", "metadata"]:
                        return subprocess.CompletedProcess(command, 0, "", "")
                    return original(command, **kwargs)
                with mock.patch.object(keel_repin, "run", side_effect=resolve):
                    self.assertEqual(keel_repin.refresh_registry_locks(root, "0.1.5930", []), "lock")

    def test_source_argument_is_local_to_each_real_pack_stage_and_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_title(pathlib.Path(directory), {
                "Dockerfile.web": 'ARG SYLPHX_GIT_COMMIT_SHA\nFROM rust AS first\n# keel pack does not select this stage\nRUN cargo build\nFROM rust AS pack\nRUN bash scripts/web.sh /out\nFROM rust AS second\nRUN keel pack --profile web\nFROM nginx\nCOPY --from=pack /out /srv\n',
                "scripts/web.sh": '#!/bin/sh\nbash scripts/pack.sh "$@"\n',
                "scripts/pack.sh": '#!/bin/sh\nkeel pack --profile web "$@"\n',
                "server/Dockerfile": 'FROM rust AS build\nRUN cargo build --bin server\n',
                "Dockerfile.ready": 'FROM rust AS build\nARG SYLPHX_GIT_COMMIT_SHA\nRUN keel pack --profile web\n',
            })
            self.assertEqual(keel_repin.ensure_pack_source_args(root), ["Dockerfile.web"])
            docker = (root / "Dockerfile.web").read_text()
            self.assertIn('FROM rust AS pack\nARG SYLPHX_GIT_COMMIT_SHA\n', docker)
            self.assertIn('FROM rust AS second\nARG SYLPHX_GIT_COMMIT_SHA\n', docker)
            self.assertNotIn('FROM nginx\nARG', docker)
            self.assertNotIn('FROM rust AS first\nARG', docker)
            self.assertEqual(keel_repin.ensure_pack_source_args(root), [])


class PullRequestTest(unittest.TestCase):
    def report(self, status="ok", stage=""):
        return {"tag": NEW_TAG, "sha": "b" * 40, "branch": keel_repin.BRANCH_PREFIX + NEW_TAG, "status": status,
                "stage": stage, "changed": ["Cargo.toml", "deps/keel.rev"], "old": [OLD],
                "log": "line\n" * 100 + "error[E0432]: unresolved import `SavePort` ```"}

    def test_text(self):
        title, body = keel_repin.pr_text(self.report())
        self.assertEqual(title, f"chore(keel): repin Keel to {NEW_TAG} ({'b' * 9})")
        self.assertIn("build check passed", body)
        self.assertIn("workflow_dispatch", body)  # CI is started on the branch
        title, body = keel_repin.pr_text({**self.report("failed", "check"), "manual": [".github/workflows/ci.yml"]})
        self.assertIn("Draft: the build check fails", body)
        self.assertIn("SavePort", body)
        self.assertEqual(body.count("```"), 2)  # the log cannot close its own fence
        self.assertIn("CI was not started by the bot", body)
        self.assertIn("`.github/workflows/ci.yml`", body)  # a workflow file the token cannot edit is named, not edited

    def test_a_private_repository_the_build_could_not_read_is_named(self):
        log = ("\x1b[1m\x1b[92m    Updating\x1b[0m git repository `https://github.com/Cubeage/warden-keel`\n"
               "fatal: could not read Username for 'https://github.com': terminal prompts disabled\n"
               "\x1b[1m\x1b[33mwarning\x1b[0m: spurious network error (3 tries remaining): process didn't exit successfully: "
               "`git fetch --no-tags --force --update-head-ok 'https://github.com/Cubeage/warden-keel' '+65b2:refs/commit/65b2'` (exit status: 128)\n")
        _, body = keel_repin.pr_text({**self.report("failed", "lock"), "log": log})
        self.assertIn("could not read `Cubeage/warden-keel`", body)
        self.assertIn("extra-read-repos", body)
        self.assertNotIn("\x1b", body)  # cargo's colour codes are stripped from the quoted output
        _, body = keel_repin.pr_text(self.report("failed", "check"))
        self.assertNotIn("could not read", body)

    def fake_gh(self, base: pathlib.Path) -> pathlib.Path:
        calls = base / "gh-calls.txt"
        gh = base / "gh"
        gh.write_text(
            "#!/usr/bin/env bash\n"
            f'printf \'%s\\n\' "$*" >> {calls}\n'
            'case "$1 $2" in\n'
            '  "label list") printf "owner:thing\\nbug\\n" ;;\n'
            '  "pr list") printf "7 chore/keel-repin-keel-verified-2026-10-01-1\\n8 chore/keel-repin-keel-verified-2026-10-04-1\\n9 feature/x\\n" ;;\n'
            '  "pr create") echo https://example.invalid/pull/10 ;;\n'
            "esac\n"
        )
        gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
        return gh

    def write_report(self, base, **kw):
        path = base / "report.json"
        path.write_text(json.dumps(self.report(**kw)))
        return path

    def test_dry_run_prints_and_pushes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            repo = make_title(base, TITLE)
            gh = self.fake_gh(base)
            with mock.patch.dict(os.environ, {"KEEL_REPIN_GH": str(gh)}), mock.patch("builtins.print") as out:
                rc = keel_repin.main(["pr", "--root", str(repo), "--report", str(self.write_report(base, status="failed", stage="check")), "--dry-run"])
            text = "\n".join(str(c.args[0]) for c in out.call_args_list)
            self.assertEqual(rc, 0)
            self.assertIn("DRY RUN", text)
            self.assertIn("draft: True", text)
            self.assertIn("label: owner:thing", text)
            self.assertEqual(git(base / "origin.git", "branch", "--list"), "")
            self.assertNotIn("pr create", (base / "gh-calls.txt").read_text())

    def test_opens_draft_pr_and_closes_only_older_ones(self):
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            repo = make_title(base, TITLE)
            (repo / "deps/keel.rev").write_text("b" * 40 + "\n")
            gh = self.fake_gh(base)
            env = {"KEEL_REPIN_GH": str(gh), "GH_TOKEN": "tok", }
            with mock.patch.dict(os.environ, env):
                rc = keel_repin.main(["pr", "--root", str(repo), "--base", "main",
                                      "--report", str(self.write_report(base, status="failed", stage="check"))])
            self.assertEqual(rc, 0)
            calls = (base / "gh-calls.txt").read_text()
            self.assertIn("pr create", calls)
            self.assertIn("--draft", calls)  # the body spans lines, so read the whole record
            self.assertIn("--label owner:thing", calls)
            self.assertIn("pr close 7 --delete-branch", calls)
            self.assertNotIn("pr close 8", calls)  # a newer tag's pull request is never closed
            self.assertNotIn("pr close 9", calls)
            self.assertNotRegex(calls, r"(?m)^pr merge")
            self.assertIn(keel_repin.BRANCH_PREFIX + NEW_TAG, git(base / "origin.git", "branch", "--list"))


def fake_gh(base: pathlib.Path, answers: dict[str, str]) -> pathlib.Path:
    """A gh that records its arguments and answers by its first two words."""
    gh = base / "gh"
    cases = "".join(f'  "{k}") printf "%s" {json.dumps(v)} ;;\n' for k, v in answers.items())
    gh.write_text(f'#!/usr/bin/env bash\nprintf \'%s\\n\' "$*" >> {base}/gh-calls.txt\ncase "$1 $2" in\n{cases}esac\n')
    gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
    return gh


class PollTest(PublicReleaseFixture):
    def poll(self, repo, remote, answers, extra_env=None):
        gh = fake_gh(repo.parent, answers)
        out = repo.parent / "out.txt"
        env = {"KEEL_REPIN_GH": str(gh), "GITHUB_OUTPUT": str(out), "KEEL_API_TOKEN": "t"}
        with mock.patch.dict(os.environ, {**env, **(extra_env or {})}):
            rc = keel_repin.main(["poll", "--root", str(repo), "--tag", "latest", "--remote", remote])
        return rc, dict(l.split("=", 1) for l in out.read_text().splitlines()) if out.exists() else {}

    def test_needed_when_the_tag_is_ahead(self):
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            remote, sha = make_keel_remote(base)
            repo = make_title(base, TITLE)
            rc, out = self.poll(repo, remote, {"api repos/SylphxAI/keel/compare/aaaa": "x", "pr list": "0", "api repos/SylphxAI/keel/compare/" + OLD + "..." + sha: "ahead"})
            self.assertEqual((rc, out["needed"], out["tag"]), (0, "true", NEW_TAG))

    def test_not_needed_when_pinned_behind_or_a_pull_request_exists(self):
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            remote, sha = make_keel_remote(base)
            pinned = make_title(base, {"deps/keel.rev": sha + "\n", "Cargo.toml": 'keel = { package = "sylphx-keel-engine", version = "=0.3.1234", default-features = false }\n'})
            self.assertEqual(self.poll(pinned, remote, {})[1]["needed"], "false")
        for answer, expect in (("behind", "not ahead"),):
            with tempfile.TemporaryDirectory() as d:
                base = pathlib.Path(d)
                remote, sha = make_keel_remote(base)
                repo = make_title(base, TITLE)
                rc, out = self.poll(repo, remote, {"api repos/SylphxAI/keel/compare/" + OLD + "..." + sha: answer, "pr list": "0"})
                self.assertEqual(out["needed"], "false")
                self.assertIn(expect, out["reason"])
        for states in ("OPEN", "MERGED", "CLOSED OPEN"):  # an open or merged pull request for the tag stops the poll
            with tempfile.TemporaryDirectory() as d:
                base = pathlib.Path(d)
                remote, sha = make_keel_remote(base)
                repo = make_title(base, TITLE)
                rc, out = self.poll(repo, remote, {"pr list": states})
                self.assertEqual((out["needed"], "exists" in out["reason"]), ("false", True), states)

    def test_a_closed_pull_request_stops_the_poll_only_while_its_branch_exists(self):
        """Closing a repin pull request and keeping its branch stops that tag; deleting the branch too rebuilds it."""
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            remote, sha = make_keel_remote(base)
            repo = make_title(base, TITLE)
            answers = {"pr list": "CLOSED", "api repos/SylphxAI/keel/compare/" + OLD + "..." + sha: "ahead"}
            rc, out = self.poll(repo, remote, answers)
            self.assertEqual((rc, out["needed"]), (0, "true"))
            git(repo, "push", "-q", "origin", "HEAD:refs/heads/" + keel_repin.BRANCH_PREFIX + NEW_TAG)
            (base / "out.txt").unlink()
            rc, out = self.poll(repo, remote, answers)
            self.assertEqual((out["needed"], "exists" in out["reason"]), ("false", True))

    def diverged_remote(self, base, pin_commit_file):
        """A Keel stand-in where the tag holds a backport's patch as a new commit (same change, other id) and the pin sits on a backport branch."""
        work = base / "keel-work"
        work.mkdir()
        git(work, "init", "-q", "-b", "main")
        (work / "f").write_text("keel\n")
        git(work, "add", "f")
        git(work, "commit", "-q", "-m", "base")
        git(work, "checkout", "-q", "-b", "backport/x")
        (work / pin_commit_file).write_text("patch\n")
        git(work, "add", pin_commit_file)
        git(work, "commit", "-q", "-m", "backport")
        pin = git(work, "rev-parse", "HEAD")
        git(work, "checkout", "-q", "main")
        (work / "other").write_text("main moved\n")
        git(work, "add", "other")
        git(work, "commit", "-q", "-m", "main moves")
        if pin_commit_file == "p":  # the same change lands on main as a different commit
            (work / "p").write_text("patch\n")
            git(work, "add", "p")
            git(work, "commit", "-q", "-m", "patch on main")
        git(work, "tag", "-a", NEW_TAG, "-m", "tag")
        bare = base / "keel.git"
        git(base, "clone", "-q", "--bare", str(work), str(bare))
        return str(bare), git(work, "rev-parse", "HEAD"), pin

    def diverged_title(self, base, pin):
        return make_title(base, {"deps/keel.rev": pin + "\n", "Cargo.toml": f'k = {{ git = "https://github.com/SylphxAI/keel", rev = "{pin}" }}\n'})

    def test_a_pin_whose_commits_are_all_on_the_tag_is_repinned(self):
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            remote, sha, pin = self.diverged_remote(base, "p")
            repo = self.diverged_title(base, pin)
            rc, out = self.poll(repo, remote, {"pr list": "0", "api repos/SylphxAI/keel/compare/" + pin + "..." + sha: "diverged"})
            self.assertEqual((rc, out["needed"]), (0, "true"))

    def test_a_pin_with_a_commit_the_tag_lacks_fails_the_poll(self):
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            remote, sha, pin = self.diverged_remote(base, "q")
            repo = self.diverged_title(base, pin)
            rc, out = self.poll(repo, remote, {"pr list": "0", "api repos/SylphxAI/keel/compare/" + pin + "..." + sha: "diverged"})
            self.assertEqual(rc, 1)
            self.assertNotIn("needed", out)

    def test_a_failed_compare_is_an_error_not_a_silent_skip(self):
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            remote, _ = make_keel_remote(base)
            repo = make_title(base, TITLE)
            gh = base / "gh"
            gh.write_text('#!/usr/bin/env bash\n[ "$1" = pr ] && { echo 0; exit 0; }\necho "HTTP 404" >&2; exit 1\n')
            gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
            with mock.patch.dict(os.environ, {"KEEL_REPIN_GH": str(gh)}):
                rc = keel_repin.main(["poll", "--root", str(repo), "--remote", remote])
            self.assertEqual(rc, 1)


class DispatchTest(unittest.TestCase):
    def test_dispatch_in_order_and_wait_for_the_run(self):
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            head = "c" * 40
            report = base / "r.json"
            report.write_text(json.dumps({"status": "ok", "branch": "chore/keel-repin-x", "head_sha": head}))
            gh = fake_gh(base, {"run list": f"{head} 123\n"})
            with mock.patch.dict(os.environ, {"KEEL_REPIN_GH": str(gh)}):
                rc = keel_repin.main(["dispatch", "--report", str(report), "--workflows", "ci.yml ci-ok.yml", "--interval", "0"])
            self.assertEqual(rc, 0)
            calls = (base / "gh-calls.txt").read_text().splitlines()
            runs = [c for c in calls if c.startswith("workflow run")]
            self.assertEqual(runs, ["workflow run ci.yml --ref chore/keel-repin-x", "workflow run ci-ok.yml --ref chore/keel-repin-x"])
            self.assertLess(calls.index(runs[0]), calls.index(next(c for c in calls if c.startswith("run list"))))

    def test_no_run_for_the_head_fails_and_a_draft_starts_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            report = base / "r.json"
            report.write_text(json.dumps({"status": "ok", "branch": "b", "head_sha": "c" * 40}))
            gh = fake_gh(base, {"run list": "dddddddddddddddddddddddddddddddddddddddd 1\n"})
            with mock.patch.dict(os.environ, {"KEEL_REPIN_GH": str(gh)}):
                rc = keel_repin.main(["dispatch", "--report", str(report), "--wait-seconds", "0", "--interval", "0"])
            self.assertEqual(rc, 1)
            report.write_text(json.dumps({"status": "failed", "branch": "b", "head_sha": "c" * 40}))
            (base / "gh-calls.txt").unlink()
            with mock.patch.dict(os.environ, {"KEEL_REPIN_GH": str(gh)}):
                self.assertEqual(keel_repin.main(["dispatch", "--report", str(report)]), 0)
            self.assertFalse((base / "gh-calls.txt").exists())


class WorkflowFilesTest(PublicReleaseFixture):
    def test_workflow_files_are_named_not_edited(self):
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            remote, _ = make_keel_remote(base)
            files = {**TITLE, ".github/workflows/ci.yml": f"# keel {OLD[:8]}\non: push\n"}
            repo = make_title(base, files)
            report = base / "r.json"
            keel_repin.main(["run", "--root", str(repo), "--tag", NEW_TAG, "--remote", remote, "--check-command", "true", "--report", str(report)])
            rep = json.loads(report.read_text())
            self.assertEqual(rep["manual"], [".github/workflows/ci.yml"])
            self.assertNotIn(".github/workflows/ci.yml", rep["changed"])
            self.assertIn(OLD[:8], (repo / ".github/workflows/ci.yml").read_text())

    def test_a_hook_edit_of_a_workflow_file_is_reverted(self):
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            remote, _ = make_keel_remote(base)
            files = {**TITLE, ".github/workflows/ci.yml": "on: push\n",
                     "tools/repin_keel.sh": "#!/usr/bin/env bash\necho edited >> .github/workflows/ci.yml\necho x > moved.txt\n"}
            repo = make_title(base, files)
            report = base / "r.json"
            keel_repin.main(["run", "--root", str(repo), "--tag", NEW_TAG, "--remote", remote, "--check-command", "true", "--report", str(report)])
            self.assertIn("moved.txt", json.loads(report.read_text())["changed"])
            self.assertEqual((repo / ".github/workflows/ci.yml").read_text(), "on: push\n")


FAKE_SETTLE_GH = r"""#!/usr/bin/env python3
import json, os, sys
d = os.environ["FAKE_DIR"]
sc = json.load(open(d + "/scenario.json"))
a = sys.argv[1:]
open(d + "/gh-calls.txt", "a").write(" ".join(a) + "\n")
if a[:2] == ["pr", "list"] and "merged" in a:
    if sc.get("merged"):
        print(json.dumps(sc["merged"]))
elif a[:2] == ["pr", "list"]:
    print("\n".join("\t".join(map(str, pr)) for pr in sc["prs"]))
elif a[:1] == ["api"] and "check-runs" in " ".join(a):
    print("\n".join("\t".join(map(str, r)) for r in sc["runs"]))
elif a[:1] == ["api"] and "pulls/" in " ".join(a) and "commits" in " ".join(a):
    print("\n".join("\t".join(map(str, c)) for c in sc.get("pr_commits", [])))
elif a[:1] == ["api"] and "pulls/" in " ".join(a) and "/files" in " ".join(a):
    print("\n".join(sc.get("pr_files", [])))
elif a[:1] == ["api"] and ("/contents/KEEL_PIN" in " ".join(a) or "/contents/deps/keel.rev" in " ".join(a)):
    if sc.get("base_keel_pin"):
        import base64
        print(base64.b64encode((sc["base_keel_pin"] + "\n").encode()).decode())
elif a[:1] == ["api"] and "/commits?path=" in " ".join(a):
    if sc.get("base_keel_pin_at"):
        print(sc["base_keel_pin_at"])
elif a[:1] == ["api"] and "/commits" in " ".join(a):
    print("\n".join(sc["emails"]))
elif a[:2] == ["pr", "view"] and "comments" in a:
    try:
        print(open(d + "/comments.txt").read())
    except FileNotFoundError:
        pass
elif a[:2] == ["pr", "view"] and "state" in a:
    print(sc.get("state", "OPEN"))
elif a[:2] == ["pr", "comment"]:
    open(d + "/comments.txt", "a").write(a[a.index("--body") + 1] + "\n")
elif a[:2] == ["pr", "close"]:
    open(d + "/closes.txt", "a").write(" ".join(a) + "\n")
elif a[:2] == ["pr", "merge"]:
    if "--auto" not in a and sc.get("merge") == "needs-auto":
        sys.stderr.write("the merge queue is on: use --auto\n"); sys.exit(1)
    if sc.get("merge") == "refuse":
        sys.stderr.write("Pull request is not mergeable: required status check\n"); sys.exit(1)
"""

HEAD = "e" * 40
BOT = keel_repin.BOT_EMAIL
TAG_BRANCH = keel_repin.BRANCH_PREFIX + NEW_TAG
NOW = 1_800_000_000


def check(name, status="completed", conclusion="success", app="github-actions", id=None, started_at=None):
    return [id or abs(hash(name + status + conclusion)) % 10_000, name, status,
            conclusion if status == "completed" else "", app, f"https://example.invalid/{name}", started_at]


class SettleTest(unittest.TestCase):
    def settle(self, scenario, extra=None, repeat=1, now_offset=600):
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            gh = base / "gh"
            gh.write_text(FAKE_SETTLE_GH)
            gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
            sc = {"prs": [[5, TAG_BRANCH, HEAD, "false", "2027-01-15T07:00:00Z"]], "emails": [BOT], "runs": [], **scenario}
            (base / "scenario.json").write_text(json.dumps(sc))
            created = keel_repin.calendar.timegm((2027, 1, 15, 7, 0, 0))
            env = {"KEEL_REPIN_GH": str(gh), "FAKE_DIR": str(base), "GITHUB_REPOSITORY": "o/title"}
            rcs = []
            with mock.patch.dict(os.environ, env), mock.patch("builtins.print"):
                for _ in range(repeat):
                    rcs.append(keel_repin.main(["settle", "--owner", "@o/team",
                                                "--now", str(created + now_offset), *(extra or [])]))
            calls = (base / "gh-calls.txt").read_text() if (base / "gh-calls.txt").exists() else ""
            comments = (base / "comments.txt").read_text() if (base / "comments.txt").exists() else ""
            closes = (base / "closes.txt").read_text() if (base / "closes.txt").exists() else ""
            return rcs, calls, comments, closes

    def merges(self, calls):
        return [c for c in calls.splitlines() if c.startswith("pr merge")]

    def test_green_on_the_exact_head_merges_pinned_to_that_head(self):
        rcs, calls, comments, _ = self.settle({"runs": [check("ci-ok"), check("web-smoke"), check("rust")]})
        self.assertEqual(rcs, [0])
        self.assertEqual(self.merges(calls), [f"pr merge 5 --squash --match-head-commit {HEAD}"])
        self.assertIn(f"commits/{HEAD}/check-runs", calls)  # judged on the head the merge is pinned to
        self.assertEqual(comments, "")

    def test_a_missing_or_unfinished_required_check_waits(self):
        for runs in ([check("ci-ok")], [check("web-smoke", "in_progress")], []):
            rcs, calls, comments, _ = self.settle({"runs": runs}, now_offset=60)
            self.assertEqual((self.merges(calls), comments), ([], ""), runs)

    def test_a_required_check_that_never_appeared_turns_red_only_when_it_was_never_there(self):
        # Nothing on the head at all: the required name has never appeared, so the pull request waits
        # while it is young and turns red only once it is older than max-wait-minutes.
        rcs, calls, comments, _ = self.settle({"runs": [check("ci-ok")]}, extra=["--max-wait-minutes", "5"])
        self.assertEqual(self.merges(calls), [])
        self.assertIn("still waiting after 10 minutes", comments)
        self.assertIn("`web-smoke` has not run", comments)

    def test_a_check_nobody_picked_up_waits_and_says_so(self):
        # A required check GitHub has queued or started but no runner has taken: the run has begun and
        # sat for more than a minute. That is the queue, not the change, and it is not red. A queued run
        # has no start stamp yet, so the older in-progress run is the one that sets the age.
        aged = check("ci-ok", "in_progress", started_at="2027-01-15T07:20:00Z")
        rcs, calls, comments, _ = self.settle({"runs": [check("ci-ok", "queued"), aged]}, now_offset=3600)
        self.assertEqual(self.merges(calls), [])
        self.assertNotIn("is not merged", comments)
        self.assertIn("waiting, not red", comments)
        self.assertIn("has not picked the job up", comments)
        self.assertNotIn("still waiting after", comments)  # a stall is never the red max-wait path

    def test_a_stalled_check_is_told_once_per_head_and_never_merges(self):
        runs = [check("ci-ok", "in_progress", started_at="2027-01-15T07:20:00Z")]
        rcs, calls, comments, _ = self.settle({"runs": runs}, now_offset=3600, repeat=3)
        self.assertEqual(self.merges(calls), [])
        self.assertEqual(comments.count(keel_repin.RED_MARKER), 1)  # one comment per head per kind
        self.assertIn(f"keel-repin-red:stalled-{HEAD}", comments)

    def test_a_skipped_required_check_has_verified_nothing(self):
        # GitHub reports a job its own `if:` skipped as `skipped`, and a skipped required check is absent,
        # so the pull request keeps waiting instead of passing the gate.
        runs = [check("ci-ok"), check("web-smoke", "completed", "skipped")]
        rcs, calls, comments, _ = self.settle({"runs": runs}, now_offset=60)
        self.assertEqual(self.merges(calls), [])
        self.assertEqual(comments, "")

    def test_the_newest_repin_closes_the_older_one_with_a_comment(self):
        older = "chore/keel-repin-keel-verified-2026-10-01-1"
        rcs, calls, comments, closes = self.settle(
            {"prs": [[5, TAG_BRANCH, HEAD, "false", "2027-01-15T07:00:00Z"],
                     [4, older, "f" * 40, "false", "2027-01-14T07:00:00Z"]],
             "runs": [check("ci-ok"), check("web-smoke")]})
        self.assertIn("pr close 4", closes)          # the older tag's repin is closed
        self.assertIn("#5", closes)                  # with a comment naming the newer one
        self.assertIn("keel-verified-2026-10-03-1", closes)
        self.assertEqual(closes.count("pr close"), 1)
        self.assertEqual(self.merges(calls), [f"pr merge 5 --squash --match-head-commit {HEAD}"])

    def test_the_newest_repin_settles_before_an_older_one_is_closed(self):
        # Both are open with green heads. The newest is judged first, so its merge can never be
        # cancelled by a re-read of the older pull request that replaces it.
        older = "chore/keel-repin-keel-verified-2026-10-01-1"
        rcs, calls, comments, closes = self.settle(
            {"prs": [[5, TAG_BRANCH, HEAD, "false", "2027-01-15T07:00:00Z"],
                     [4, older, "f" * 40, "false", "2027-01-14T07:00:00Z"]],
             "runs": [check("ci-ok"), check("web-smoke")]})
        merged = self.merges(calls)
        self.assertEqual(merged, [f"pr merge 5 --squash --match-head-commit {HEAD}"])
        self.assertIn("pr close 4", closes)

    def test_a_newer_repin_does_not_close_the_one_judged(self):
        newer = "chore/keel-repin-keel-verified-2026-10-07-1"
        rcs, calls, comments, closes = self.settle(
            {"prs": [[5, TAG_BRANCH, HEAD, "false", "2027-01-15T07:00:00Z"],
                     [6, newer, "f" * 40, "false", "2027-01-16T07:00:00Z"]],
             "runs": [check("ci-ok"), check("web-smoke")]})
        self.assertIn("pr close 5", closes)   # the older tag's repin yields to the newer one
        self.assertNotIn("pr close 6", closes)
        self.assertEqual(len(self.merges(calls)), 1)  # the newest tag's repin settles first

    def test_a_repin_prefix_branch_that_is_not_a_tag_does_not_stop_the_settle(self):
        # A hand-made branch under the repin prefix (a smoke-producer fix, say) has no tag to sort by.
        # It is skipped, so the genuine repin on the same title still settles.
        hand = "chore/keel-repin-smoke-checks-20261015"
        rcs, calls, comments, closes = self.settle(
            {"prs": [[182, hand, "f" * 40, "false", "2027-01-15T07:00:00Z"],
                     [5, TAG_BRANCH, HEAD, "false", "2027-01-15T07:00:00Z"]],
             "runs": [check("ci-ok"), check("web-smoke")]})
        self.assertEqual(rcs, [0])  # the None sort key no longer raises
        self.assertEqual(self.merges(calls), [f"pr merge 5 --squash --match-head-commit {HEAD}"])
        self.assertEqual(closes, "")  # the non-tag branch is neither settled nor closed

    def test_a_repin_prefix_branch_that_is_not_a_tag_alone_settles_nothing(self):
        hand = "chore/keel-repin-smoke-checks-20261015"
        rcs, calls, comments, closes = self.settle(
            {"prs": [[182, hand, "f" * 40, "false", "2027-01-15T07:00:00Z"]],
             "runs": [check("ci-ok"), check("web-smoke")]})
        self.assertEqual(rcs, [0])
        self.assertEqual(self.merges(calls), [])
        self.assertEqual(closes, "")

    def test_a_layer_repin_beside_a_non_repin_branch_still_settles(self):
        # A kit/engine layer branch is `chore/keel-repin-<layer>-<sha>`, a real repin with no tag key.
        # It must keep its row and order beside a non-repin branch, not be skipped with it.
        layer = "chore/keel-repin-engine-" + "a" * 40
        hand = "chore/keel-repin-smoke-checks-20261015"
        rcs, calls, comments, closes = self.settle(
            {"prs": [[160, layer, HEAD, "false", "2027-01-15T07:00:00Z"],
                     [182, hand, "f" * 40, "false", "2027-01-16T07:00:00Z"]],
             "runs": [check("ci-ok"), check("web-smoke")]})
        self.assertEqual(rcs, [0])
        self.assertEqual(self.merges(calls), [f"pr merge 160 --squash --match-head-commit {HEAD}"])

    def test_a_red_check_is_never_merged_and_the_owner_hears_once(self):
        runs = [check("ci-ok"), check("web-smoke", conclusion="failure")]
        rcs, calls, comments, _ = self.settle({"runs": runs}, repeat=1)
        self.assertEqual(self.merges(calls), [])
        self.assertIn("@o/team", comments)
        self.assertIn("`web-smoke` failure", comments)
        self.assertIn(f"keel-repin-red:red-{HEAD} ", comments)
        # The same condition seen again produces no second comment.
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            gh = base / "gh"
            gh.write_text(FAKE_SETTLE_GH)
            gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
            (base / "scenario.json").write_text(json.dumps({"prs": [[5, TAG_BRANCH, HEAD, "false", "2027-01-15T07:00:00Z"]], "emails": [BOT], "runs": runs}))
            env = {"KEEL_REPIN_GH": str(gh), "FAKE_DIR": str(base), "GITHUB_REPOSITORY": "o/title"}
            now = str(keel_repin.calendar.timegm((2027, 1, 15, 7, 10, 0)))
            with mock.patch.dict(os.environ, env), mock.patch("builtins.print"):
                for _ in range(3):
                    keel_repin.main(["settle", "--now", now])
            self.assertEqual((base / "comments.txt").read_text().count(keel_repin.RED_MARKER), 1)

    def test_any_failed_check_on_the_head_is_red_even_when_not_required(self):
        rcs, calls, comments, _ = self.settle({"runs": [check("ci-ok"), check("web-smoke"), check("lint", conclusion="failure")]})
        self.assertEqual((self.merges(calls), "`lint` failure" in comments), ([], True))

    def test_a_check_posted_by_another_app_does_not_count(self):
        rcs, calls, comments, _ = self.settle({"runs": [check("ci-ok"), check("web-smoke", app="some-other-app")]},
                                              now_offset=3600)
        self.assertEqual(self.merges(calls), [])
        self.assertNotIn("is not merged", comments)  # absent, so it waits rather than going red

    def test_the_newest_run_of_a_name_decides(self):
        runs = [check("ci-ok"), check("web-smoke", conclusion="failure", id=1), check("web-smoke", id=2)]
        self.assertEqual(len(self.merges(self.settle({"runs": runs})[1])), 1)
        runs = [check("ci-ok"), check("web-smoke", id=1), check("web-smoke", conclusion="failure", id=2)]
        self.assertEqual(self.merges(self.settle({"runs": runs})[1]), [])

    def test_a_failed_optional_check_is_red(self):
        # Any failed check on the head is red, required or not, and it is red whatever the clock says.
        rcs, calls, comments, _ = self.settle({"runs": [check("ci-ok"), check("web-smoke"), check("lint", conclusion="failure")]},
                                              now_offset=3600)
        self.assertEqual(self.merges(calls), [])
        self.assertIn("`lint` failure", comments)

    def test_only_the_bots_own_commits_are_merged(self):
        head = "e" * 40
        earlier = "d" * 40
        scenario = {"runs": [check("ci-ok"), check("web-smoke")],
                    "pr_commits": [[earlier, "chore: repin", BOT, BOT], [head, "chore: repin", "person@example.com", "person@example.com"]]}
        rcs, calls, comments, _ = self.settle(scenario)
        self.assertEqual(self.merges(calls), [])
        self.assertIn("is not merged", comments)
        self.assertIn("not the bot's own commit", comments)
        self.assertIn("@o/team", comments)

    def test_a_stranger_commit_is_named_with_its_head_and_told_once(self):
        head = "e" * 40
        earlier = "d" * 40
        scenario = {"runs": [check("ci-ok"), check("web-smoke")],
                    "pr_commits": [[earlier, "chore: repin", BOT, BOT], [head, "fix: keep the pinned rev", "person@example.com", "person@example.com"]]}
        rcs, calls, comments, _ = self.settle(scenario, repeat=3)
        self.assertEqual(self.merges(calls), [])
        self.assertEqual(comments.count(keel_repin.RED_MARKER), 1)
        self.assertIn(f"keel-repin-red:foreign-{head}", comments)
        self.assertIn(head[:9], comments)  # the reason names the head it judged
        self.assertIn("fix: keep the pinned rev", comments)

    def test_a_repin_branch_the_bot_owns_alone_still_merges(self):
        head = "e" * 40
        earlier = "d" * 40
        scenario = {"runs": [check("ci-ok"), check("web-smoke")],
                    "pr_commits": [[earlier, "chore: repin", BOT, BOT], [head, "chore: repin", BOT, BOT]]}
        rcs, calls, comments, _ = self.settle(scenario)
        self.assertEqual(self.merges(calls), [f"pr merge 5 --squash --match-head-commit {HEAD}"])
        self.assertEqual(comments, "")

    def test_a_draft_is_never_merged_and_told_once(self):
        draft = [[5, TAG_BRANCH, HEAD, "true", "2027-01-15T07:00:00Z"]]
        rcs, calls, comments, _ = self.settle({"prs": draft, "runs": [check("ci-ok"), check("web-smoke")]})
        self.assertEqual(self.merges(calls), [])
        self.assertIn("is a draft", comments)

    def test_other_pull_requests_are_not_listed_for_merge(self):
        other = [[6, "feature/x", HEAD, "false", "2027-01-15T07:00:00Z"]]
        # The branch filter is in the gh --jq expression; the fake answers its rows as given, so check the filter text.
        rcs, calls, comments, _ = self.settle({"prs": [], "runs": []})
        self.assertIn('startswith("chore/keel-repin-")', calls)

    def test_a_queue_repository_retries_with_auto_and_a_refusal_is_told(self):
        runs = [check("ci-ok"), check("web-smoke")]
        rcs, calls, comments, _ = self.settle({"runs": runs, "merge": "needs-auto"})
        self.assertEqual(len(self.merges(calls)), 2)
        self.assertTrue(self.merges(calls)[1].endswith("--auto"))
        rcs, calls, comments, _ = self.settle({"runs": runs, "merge": "refuse"})
        self.assertIn("the merge was refused", comments)

    def test_after_merge_workflows_start_only_when_the_merge_landed(self):
        runs = [check("ci-ok"), check("web-smoke")]
        rcs, calls, _, _ = self.settle({"runs": runs, "state": "MERGED"}, extra=["--after-merge", "pages.yml deploy.yml", "--base", "main"])
        self.assertIn("workflow run pages.yml --ref main", calls)
        self.assertIn("workflow run deploy.yml --ref main", calls)
        rcs, calls, _, _ = self.settle({"runs": runs, "state": "OPEN"}, extra=["--after-merge", "pages.yml"])
        self.assertNotIn("workflow run", calls)

    def test_dry_run_merges_nothing(self):
        rcs, calls, _, _ = self.settle({"runs": [check("ci-ok"), check("web-smoke")]}, extra=["--dry-run"])
        self.assertEqual(self.merges(calls), [])


LIVE_URL = "https://title.example.invalid"
PINNED = "c" * 40
MERGED_PR = {"number": 4, "headRefName": TAG_BRANCH, "mergedAt": "2027-01-15T05:00:00Z",
             "body": f"Moves the Keel pin to `{NEW_TAG}`, commit `{PINNED}`.\n"}


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def serving(body):
    """An urlopen stand-in for the live host: VERSION.json answers BODY (bytes), or the request fails."""
    def opener(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else req
        assert url == LIVE_URL + "/VERSION.json", url
        if isinstance(body, Exception):
            raise body
        return FakeResponse(body)
    return opener


class SettleLiveTest(unittest.TestCase):
    """A merged repin is settled only when the live VERSION.json keel field is the merged commit."""

    def settle(self, body, merged=MERGED_PR, repeat=1, grace="60", minutes_after_merge=120):
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            gh = base / "gh"
            gh.write_text(FAKE_SETTLE_GH)
            gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
            (base / "scenario.json").write_text(json.dumps({"prs": [], "emails": [BOT], "runs": [], "merged": merged}))
            env = {"KEEL_REPIN_GH": str(gh), "FAKE_DIR": str(base), "GITHUB_REPOSITORY": "o/title"}
            now = keel_repin.calendar.timegm((2027, 1, 15, 5, 0, 0)) + minutes_after_merge * 60
            ws = keel_repin.web_smoke()
            real = ws.live_keel
            ws.live_keel = lambda url: real(url, opener=serving(body))
            rcs = []
            with mock.patch.dict(os.environ, env), mock.patch("builtins.print"), \
                    mock.patch.object(keel_repin, "web_smoke", return_value=ws):
                for _ in range(repeat):
                    rcs.append(keel_repin.main(["settle", "--owner", "@o/team", "--now", str(now),
                                                "--live-url", LIVE_URL, "--live-grace-minutes", grace]))
            comments = (base / "comments.txt").read_text() if (base / "comments.txt").exists() else ""
            return rcs, comments

    def version(self, **fields):
        return json.dumps({"version": "1.0.0", "commit": "f" * 40, "built_at": "2027-01-15T05:10:00Z", **fields}).encode()

    def test_the_live_title_on_the_merged_commit_is_settled(self):
        rcs, comments = self.settle(self.version(keel=PINNED))
        self.assertEqual((rcs, comments), ([0], ""))

    def test_a_mismatching_keel_field_fails_and_the_owner_hears_once(self):
        rcs, comments = self.settle(self.version(keel="d" * 40), repeat=3)
        self.assertEqual(rcs, [1, 1, 1])
        self.assertEqual(comments.count(keel_repin.LIVE_MARKER), 1)
        self.assertIn("@o/team", comments)
        self.assertIn("runs Keel dddddddddddd, not the pinned cccccccccccc", comments)

    def test_a_missing_keel_field_fails(self):
        for body in (self.version(), self.version(keel="unknown"), b"<html>not json</html>",
                     urllib.error.URLError("connection refused")):
            rcs, comments = self.settle(body)
            self.assertEqual(rcs, [1], body)
            self.assertIn("does not say which Keel it runs", comments)

    def test_within_the_deploy_grace_a_mismatch_waits(self):
        rcs, comments = self.settle(self.version(keel="d" * 40), minutes_after_merge=10)
        self.assertEqual((rcs, comments), ([0], ""))

    def test_no_merged_repin_compares_nothing(self):
        rcs, comments = self.settle(self.version(), merged=None)
        self.assertEqual((rcs, comments), ([0], ""))

    def test_no_live_url_reads_no_merged_pull_request(self):
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            gh = base / "gh"
            gh.write_text(FAKE_SETTLE_GH)
            gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
            (base / "scenario.json").write_text(json.dumps({"prs": [], "emails": [BOT], "runs": [], "merged": MERGED_PR}))
            env = {"KEEL_REPIN_GH": str(gh), "FAKE_DIR": str(base), "GITHUB_REPOSITORY": "o/title"}
            with mock.patch.dict(os.environ, env), mock.patch("builtins.print"):
                self.assertEqual(keel_repin.main(["settle"]), 0)
            self.assertNotIn("merged", (base / "gh-calls.txt").read_text())

    def test_non_repin_merged_branch_does_not_block_settle_live(self):
        merged = [
            {"number": 9, "headRefName": "chore/keel-repin-smoke-checks-20261015", "mergedAt": "2027-01-16T05:00:00Z", "body": "smoke fix"},
            {"number": 8, "headRefName": "chore/keel-repin-kit-" + "a" * 40, "mergedAt": "2027-01-15T12:00:00Z",
             "body": "Moves the cubeage-kit pin to `kit-" + "a" * 40 + "`.\n"},
            MERGED_PR,
        ]
        rcs, comments = self.settle(self.version(keel=PINNED), merged=merged)
        self.assertEqual((rcs, comments), ([0], ""))

    def test_manual_base_pin_supersedes_stale_merged_repin(self):
        manual_pin = "b" * 40
        merged_with_files = {
            **MERGED_PR,
            "body": MERGED_PR["body"] + "\nFiles changed:\n- `KEEL_PIN`\n",
        }
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            gh = base / "gh"
            gh.write_text(FAKE_SETTLE_GH)
            gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
            (base / "scenario.json").write_text(json.dumps({
                "prs": [], "emails": [BOT], "runs": [], "merged": merged_with_files,
                "base_keel_pin": manual_pin, "base_keel_pin_at": "2027-01-15T07:50:00Z",
            }))
            env = {"KEEL_REPIN_GH": str(gh), "FAKE_DIR": str(base), "GITHUB_REPOSITORY": "o/title"}
            within_pr_grace = keel_repin.calendar.timegm((2027, 1, 15, 5, 10, 0))
            within_base_grace = keel_repin.calendar.timegm((2027, 1, 15, 8, 10, 0))
            after_grace = keel_repin.calendar.timegm((2027, 1, 15, 9, 0, 0))
            for live_sha, ts, expected in (
                (manual_pin, after_grace, 0),
                ("d" * 40, within_pr_grace, 0),
                ("d" * 40, within_base_grace, 0),
                ("d" * 40, after_grace, 1),
            ):
                ws = keel_repin.web_smoke()
                real = ws.live_keel
                ws.live_keel = lambda url, body=self.version(keel=live_sha): real(url, opener=serving(body))
                with mock.patch.dict(os.environ, env), mock.patch("builtins.print"), \
                        mock.patch.object(keel_repin, "web_smoke", return_value=ws):
                    rc = keel_repin.main(["settle", "--owner", "@o/team", "--now", str(ts), "--live-url", LIVE_URL])
                self.assertEqual(rc, expected)
            self.assertFalse((base / "comments.txt").exists())

    def test_unrelated_root_pin_never_supersedes_scoped_repin(self):
        scoped = {
            **MERGED_PR,
            "body": MERGED_PR["body"] + "\nFiles changed:\n- `remaster/deps/keel.rev`\n",
        }
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            gh = base / "gh"
            gh.write_text(FAKE_SETTLE_GH)
            gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
            (base / "scenario.json").write_text(json.dumps({
                "prs": [], "emails": [BOT], "runs": [], "merged": scoped,
                "base_keel_pin": "d" * 40, "base_keel_pin_at": "2027-01-15T07:50:00Z",
            }))
            env = {"KEEL_REPIN_GH": str(gh), "FAKE_DIR": str(base), "GITHUB_REPOSITORY": "o/title"}
            after_grace = keel_repin.calendar.timegm((2027, 1, 15, 9, 0, 0))
            ws = keel_repin.web_smoke()
            real = ws.live_keel
            ws.live_keel = lambda url: real(url, opener=serving(self.version(keel="d" * 40)))
            with mock.patch.dict(os.environ, env), mock.patch("builtins.print"), \
                    mock.patch.object(keel_repin, "web_smoke", return_value=ws):
                rc = keel_repin.main(["settle", "--owner", "@o/team", "--now", str(after_grace), "--live-url", LIVE_URL])
            self.assertEqual(rc, 1)
            self.assertNotIn("contents/KEEL_PIN", (base / "gh-calls.txt").read_text())
            self.assertIn(keel_repin.LIVE_MARKER, (base / "comments.txt").read_text())

    def test_truncated_pr_body_still_discovers_pin_via_pull_files(self):
        manual_pin = "b" * 40
        truncated_body = MERGED_PR["body"] + "\nFiles changed:\n" + "".join(f"- `crates/c{i:02d}.rs`\n" for i in range(60))
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            gh = base / "gh"
            gh.write_text(FAKE_SETTLE_GH)
            gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
            (base / "scenario.json").write_text(json.dumps({
                "prs": [], "emails": [BOT], "runs": [],
                "merged": {**MERGED_PR, "body": truncated_body},
                "pr_files": [*[f"crates/c{i:02d}.rs" for i in range(60)], "deps/keel.rev"],
                "base_keel_pin": manual_pin, "base_keel_pin_at": "2027-01-15T07:50:00Z",
            }))
            env = {"KEEL_REPIN_GH": str(gh), "FAKE_DIR": str(base), "GITHUB_REPOSITORY": "o/title"}
            after_grace = keel_repin.calendar.timegm((2027, 1, 15, 9, 0, 0))
            ws = keel_repin.web_smoke()
            real = ws.live_keel
            ws.live_keel = lambda url: real(url, opener=serving(self.version(keel=manual_pin)))
            with mock.patch.dict(os.environ, env), mock.patch("builtins.print"), \
                    mock.patch.object(keel_repin, "web_smoke", return_value=ws):
                rc = keel_repin.main(["settle", "--owner", "@o/team", "--now", str(after_grace), "--live-url", LIVE_URL])
            self.assertEqual(rc, 0)
            self.assertIn("contents/deps/keel.rev", (base / "gh-calls.txt").read_text())


class ActionContractTest(unittest.TestCase):
    def test_manifest_and_guards(self):
        import yaml
        action = yaml.safe_load((ACTION / "action.yml").read_text())
        self.assertEqual(action["runs"]["using"], "composite")
        text = (ACTION / "action.yml").read_text()
        self.assertNotRegex(text, r"(?m)^\s*runs-on:")  # a composite action takes its runner from the caller
        self.assertNotRegex(text, r"(ubuntu|windows|macos)-(latest|\d)")
        for need in ("mode", "tag", "reader-app-id", "reader-app-key", "dry-run", "check-command", "ci-workflows",
                     "required-checks", "owner", "max-wait-minutes", "after-merge-workflows", "live-url",
                     "live-grace-minutes"):
            self.assertIn(need, action["inputs"])
        for step in action["runs"]["steps"]:
            uses = step.get("uses", "")
            if uses:
                self.assertRegex(uses, r"@[0-9a-f]{40}", uses)  # actions pin by commit

    def test_no_approve_or_review_call_and_minimal_permissions(self):
        import yaml
        sources = [ACTION / "action.yml", ACTION / "keel_repin.py", ROOT / "workflow-templates" / "keel-repin.yml"]
        for path in sources:
            text = path.read_text()
            self.assertNotRegex(text, r"(?i)approv|review|/reviews|pr review", path.name)
        wf = yaml.safe_load((ROOT / "workflow-templates" / "keel-repin.yml").read_text())
        self.assertEqual(wf["permissions"], {})
        allowed = {"contents": {"read", "write"}, "pull-requests": {"read", "write"}, "actions": {"write"}, "checks": {"read"}}
        for name, job in wf["jobs"].items():
            for scope, level in job["permissions"].items():
                self.assertIn(level, allowed.get(scope, set()), f"{name}: {scope}: {level}")
        self.assertEqual(wf["jobs"]["poll"]["permissions"], {"contents": "read", "pull-requests": "read"})
        self.assertEqual(wf["jobs"]["repin"]["permissions"], {"contents": "write", "pull-requests": "write", "actions": "write"})
        self.assertEqual(wf["jobs"]["settle"]["permissions"], {"contents": "write", "pull-requests": "write", "checks": "read", "actions": "write"})

    def test_template_runs_only_on_keel_release_or_manual_dispatch(self):
        import yaml
        wf = yaml.safe_load((ROOT / "workflow-templates" / "keel-repin.yml").read_text())
        triggers = wf[True]
        self.assertEqual(set(triggers), {"repository_dispatch", "workflow_dispatch"})
        self.assertEqual(triggers["repository_dispatch"], {"types": ["keel-release"]})
        self.assertEqual(set(triggers["workflow_dispatch"]["inputs"]), {"tag", "dry_run"})

    def test_template_runs_on_our_runners_only(self):
        text = (ROOT / "workflow-templates" / "keel-repin.yml").read_text()
        labels = re.findall(r"(?m)^\s*runs-on:\s*(.+)$", text)
        control = "${{ (github.event_name == 'merge_group' || ((github.event_name == 'push' || github.event_name == 'workflow_dispatch') && github.ref == 'refs/heads/main' && github.ref_protected)) && 'sylphx-linux-control-merge' || 'sylphx-linux-control' }}"
        self.assertEqual(labels, [control, "sylphx-linux-standard", control])
        self.assertNotRegex(text, r"(ubuntu|windows|macos)-(latest|slim|\d)")

    def test_the_only_merge_is_pinned_to_the_judged_head(self):
        text = (ACTION / "keel_repin.py").read_text()
        calls = re.findall(r'"pr",\s*"(\w+)"', text)
        self.assertEqual(sorted(set(calls)), ["close", "comment", "create", "list", "merge", "view"])
        self.assertEqual(text.count('"merge"'), 1)
        self.assertIn('"--match-head-commit", sha', text)  # a push after the verdict voids the merge
        self.assertNotIn("update-branch", text)
        self.assertNotIn("--admin", text)  # no bypass merge

    def test_the_template_settles_on_the_aggregate_and_the_web_smoke(self):
        import yaml
        wf = yaml.safe_load((ROOT / "workflow-templates" / "keel-repin.yml").read_text())
        step = wf["jobs"]["settle"]["steps"][-1]
        self.assertEqual(step["with"]["mode"], "settle")
        self.assertEqual(step["with"]["required-checks"].split(), ["ci-ok", "pr-metadata", "web-smoke"])


if __name__ == "__main__":
    unittest.main()
