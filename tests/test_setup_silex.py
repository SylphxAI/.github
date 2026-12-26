#!/usr/bin/env python3
"""Hermetic tests for .github/actions/setup-silex (no network, no GitHub secrets)."""
from __future__ import annotations

import hashlib
import importlib.util
import io
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
ACTION_DIR = ROOT / '.github' / 'actions' / 'setup-silex'
ACTION_YML = ACTION_DIR / 'action.yml'

SPEC = importlib.util.spec_from_file_location('setup_silex', ACTION_DIR / 'setup_silex.py')
mod = importlib.util.module_from_spec(SPEC)
sys.modules['setup_silex'] = mod
SPEC.loader.exec_module(mod)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_fake_silexc(path: Path, line: str = 'silexc 0.1.0 (x86_64-linux)') -> str:
    body = f'#!/bin/sh\nif [ "$1" = "version" ]; then echo "{line}"; exit 0; fi\nexit 2\n'.encode()
    path.write_bytes(body)
    path.chmod(0o755)
    return _sha256_bytes(body)


class SetupSilexTests(unittest.TestCase):
    def test_action_schema_and_pinned_app_token(self) -> None:
        text = ACTION_YML.read_text(encoding='utf-8')
        self.assertIn('actions/create-github-app-token@64ab729a6294000f5aa4a4bc0b73d1f32bc45510 # v3.3.0', text)
        self.assertNotIn('timeout-minutes:', text)
        self.assertNotIn('job.workflow_sha', text)
        for match in re.finditer(r'run: \|\n((?:        .*\n)+)', text):
            script = '\n'.join(line[8:] for line in match.group(1).splitlines())
            self.assertNotIn('secrets.', script)
            res = subprocess.run(['bash', '-n'], input=script, text=True, capture_output=True)
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_validate_modes_and_fail_closed_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            res = mod.validate_inputs({'RUNNER_TEMP': tmp, 'GITHUB_REPOSITORY': 'SylphxAI/demo'})
            self.assertEqual(res['mode'], 'runner')
            self.assertEqual(res['mint-app'], 'false')

            res = mod.validate_inputs({
                'RUNNER_TEMP': tmp, 'GITHUB_REPOSITORY': 'SylphxAI/craton',
                'INPUT_ASSET_ID': '938789661', 'INPUT_TAG': 'ct-toolchain-4aca8c96',
                'INPUT_FILENAME': 'silexc', 'INPUT_SHA256': 'a' * 64,
            })
            self.assertEqual(res['mode'], 'asset')
            self.assertEqual(res['repository'], 'SylphxAI/craton')

            pin = t / 'compiler.pin'
            pin.write_text(f"{'b' * 40} {'c' * 64}\n", encoding='utf-8')
            res = mod.validate_inputs({
                'RUNNER_TEMP': tmp, 'GITHUB_REPOSITORY': 'SylphxAI/sylphx-data',
                'PRIVATE_REPO': 'true', 'GITHUB_EVENT_NAME': 'pull_request',
                'PR_HEAD_REPO': 'SylphxAI/sylphx-data', 'INPUT_PIN_FILE': 'compiler.pin',
                'INPUT_APP_ID': '12345', 'HAS_PRIVATE_KEY': 'true',
            }, workspace=t)
            self.assertEqual(res['mode'], 'source')
            self.assertEqual(res['mint-app'], 'true')
            self.assertEqual(res['commit'], 'b' * 40)

            with self.assertRaises(mod.SetupError):
                mod.validate_inputs({'RUNNER_TEMP': tmp, 'INPUT_ASSET_ID': '1', 'INPUT_COMMIT': 'b' * 40})
            with self.assertRaises(mod.SetupError):
                mod.validate_inputs({
                    'RUNNER_TEMP': tmp, 'PRIVATE_REPO': 'false',
                    'INPUT_COMMIT': 'b' * 40, 'INPUT_TAR_SHA256': 'c' * 64, 'HAS_TOKEN': 'true',
                })
            with self.assertRaises(mod.SetupError):
                mod.validate_inputs({
                    'RUNNER_TEMP': tmp, 'PRIVATE_REPO': 'true', 'GITHUB_EVENT_NAME': 'pull_request',
                    'PR_HEAD_REPO': 'evil/fork', 'GITHUB_REPOSITORY': 'SylphxAI/demo',
                    'INPUT_COMMIT': 'b' * 40, 'INPUT_TAR_SHA256': 'c' * 64, 'HAS_TOKEN': 'true',
                })
            with self.assertRaises(mod.SetupError):
                mod.validate_inputs({'RUNNER_TEMP': tmp, 'INPUT_SHA256': 'd' * 64})

    def test_install_runner_verified_and_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            fake_bin = t / 'pathbin'
            fake_bin.mkdir()
            digest = _make_fake_silexc(fake_bin / 'silexc')
            work = t / 'work'
            work.mkdir()
            with mock.patch.dict(os.environ, {'PATH': f'{fake_bin}:{os.environ["PATH"]}'}):
                silexc, stage2, ver = mod.install_runner(
                    work, sha256=digest, version='silexc 0.1.0 (x86_64-linux)'
                )
                self.assertEqual(ver, 'silexc 0.1.0 (x86_64-linux)')
                self.assertTrue(silexc.is_file())
                self.assertIsNone(stage2)
                with self.assertRaises(mod.SetupError):
                    mod.install_runner(work, sha256='0' * 64, version='silexc 0.1.0 (x86_64-linux)')
                with self.assertRaises(mod.SetupError):
                    mod.install_runner(work, require_stage2=True)

    def test_extract_silexc_tar_valid_and_rejects_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            bin_bytes = b'#!/bin/sh\necho "silexc 0.2.0"\n'
            s2_bytes = b'\x7fELFstage2'
            sums = f'{_sha256_bytes(bin_bytes)}  bin/silexc\n{_sha256_bytes(s2_bytes)}  bin/stage2.elf\n'.encode()
            good = t / 'good.tar.gz'
            with tarfile.open(good, 'w:gz') as tf:
                for name, data in (('bin/silexc', bin_bytes), ('bin/stage2.elf', s2_bytes), ('SHA256SUMS', sums)):
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    tf.addfile(info, io.BytesIO(data))
            silexc, stage2 = mod.extract_silexc_tar(good, t / 'out1')
            self.assertEqual(silexc.read_bytes(), bin_bytes)
            self.assertIsNotNone(stage2)
            self.assertEqual(stage2.read_bytes(), s2_bytes)

            bad = t / 'bad.tar.gz'
            with tarfile.open(bad, 'w:gz') as tf:
                info = tarfile.TarInfo('../bin/silexc')
                info.size = 1
                tf.addfile(info, io.BytesIO(b'x'))
            with self.assertRaises(mod.SetupError):
                mod.extract_silexc_tar(bad, t / 'out2')

            sym = t / 'sym.tar.gz'
            with tarfile.open(sym, 'w:gz') as tf:
                info = tarfile.TarInfo('bin/silexc')
                info.type = tarfile.SYMTYPE
                info.linkname = '/bin/sh'
                tf.addfile(info)
            with self.assertRaises(mod.SetupError):
                mod.extract_silexc_tar(sym, t / 'out3')

    def test_fetch_source_verifies_sha_and_revokes_before_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            src = t / 'silex-src'
            (src / 'crates').mkdir(parents=True)
            (src / 'Cargo.toml').write_text('[workspace]\n', encoding='utf-8')
            (src / 'Cargo.lock').write_text('version = 4\n', encoding='utf-8')
            (src / 'crates' / 'x.txt').write_text('ok\n', encoding='utf-8')
            git_env = {
                **os.environ,
                'GIT_AUTHOR_NAME': 'T', 'GIT_AUTHOR_EMAIL': 't@example.com',
                'GIT_COMMITTER_NAME': 'T', 'GIT_COMMITTER_EMAIL': 't@example.com',
            }
            subprocess.run(['git', 'init', '-q', str(src)], env=git_env, check=True)
            subprocess.run(['git', '-C', str(src), 'add', '.'], env=git_env, check=True)
            subprocess.run(['git', '-C', str(src), 'commit', '-q', '-m', 'init'], env=git_env, check=True)
            commit = subprocess.check_output(['git', '-C', str(src), 'rev-parse', 'HEAD'], text=True).strip()
            raw_tar = subprocess.check_output(
                ['git', '-C', str(src), 'archive', commit, '--', 'crates', 'Cargo.lock', 'Cargo.toml']
            )
            tar_sha = _sha256_bytes(raw_tar)
            revoked: list[str] = []
            work = t / 'w1'
            work.mkdir()
            gz = mod.fetch_source(
                work, commit=commit, tar_sha256=tar_sha, token='tok-1',
                minted=True, remote_url=f'file://{src}', revoker=lambda tok: (revoked.append(tok) or True),
            )
            self.assertEqual(revoked, ['tok-1'])
            self.assertTrue(gz.is_file())
            self.assertFalse((work / 'fetch').exists())

            work2 = t / 'w2'
            work2.mkdir()
            with self.assertRaises(mod.SetupError):
                mod.fetch_source(
                    work2, commit=commit, tar_sha256='f' * 64, token='tok-2',
                    minted=True, remote_url=f'file://{src}', revoker=lambda tok: (revoked.append(tok) or True),
                )
            self.assertEqual(revoked, ['tok-1', 'tok-2'])
            self.assertFalse((work2 / 'source.tar.gz').exists())

            work3 = t / 'w3'
            work3.mkdir()
            with self.assertRaises(mod.SetupError):
                mod.fetch_source(
                    work3, commit=commit, tar_sha256=tar_sha, token='tok-3',
                    minted=True, remote_url=f'file://{src}', revoker=lambda _: False,
                )
            self.assertFalse((work3 / 'source.tar.gz').exists())


if __name__ == '__main__':
    unittest.main()
