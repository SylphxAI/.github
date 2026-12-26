#!/usr/bin/env python3
"""Resolve, verify, and stage silexc (and optional stage2.elf) for setup-silex."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

SHARED_DIR = Path(__file__).resolve().parents[1] / '_shared'
if str(SHARED_DIR) not in sys.path:
    sys.path.insert(0, str(SHARED_DIR))

import release_download  # noqa: E402
import verified_binary  # noqa: E402

_HEX40 = re.compile(r'[0-9a-f]{40}')
_HEX64 = re.compile(r'[0-9a-f]{64}')
_REPO = re.compile(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+')
_TAG = re.compile(r'[A-Za-z0-9_./+-]+')
_FILENAME = re.compile(r'[A-Za-z0-9_.+-]+')
_TAR_ALLOWED = {'bin/silexc', 'bin/stage2.elf', 'SHA256SUMS'}


class SetupError(Exception):
    """Fail-closed diagnostic without leaking credentials or raw responses."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _write_kv(path: str, items: dict[str, str]) -> None:
    if not path:
        return
    with open(path, 'a', encoding='utf-8') as handle:
        for key, value in items.items():
            if '\n' in value or '\r' in value:
                raise SetupError(f'newline rejected in output {key}')
            handle.write(f'{key}={value}\n')


def _read_pin_file(pin_file: str, base_dir: Path) -> tuple[str, str]:
    root = base_dir.resolve()
    target = (root / pin_file).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise SetupError('pin-file must be an existing file inside workspace')
    parts = target.read_text(encoding='utf-8').split()
    if len(parts) != 2 or not _HEX40.fullmatch(parts[0]) or not _HEX64.fullmatch(parts[1]):
        raise SetupError('pin-file must contain "<40-hex-commit> <64-hex-tar-sha256>"')
    return parts[0], parts[1]


def validate_inputs(env: dict[str, str], *, workspace: Path | None = None) -> dict[str, str]:
    raw_mode = env.get('INPUT_MODE', 'auto').strip() or 'auto'
    if raw_mode not in ('auto', 'runner', 'asset', 'source'):
        raise SetupError(f'invalid mode: {raw_mode}')
    asset_id = env.get('INPUT_ASSET_ID', '').strip()
    commit = env.get('INPUT_COMMIT', '').strip()
    tar_sha = env.get('INPUT_TAR_SHA256', '').strip()
    pin_file = env.get('INPUT_PIN_FILE', '').strip()
    sha256 = env.get('INPUT_SHA256', '').strip()
    version = env.get('INPUT_VERSION', '').strip()
    app_id = env.get('INPUT_APP_ID', '').strip()
    has_key = env.get('HAS_PRIVATE_KEY') == 'true'
    has_token = env.get('HAS_TOKEN') == 'true'
    req_stage2 = env.get('INPUT_REQUIRE_STAGE2', 'false').strip() or 'false'
    if req_stage2 not in ('true', 'false'):
        raise SetupError('require-stage2 must be true or false')

    has_asset = bool(asset_id)
    has_source = bool(commit or tar_sha or pin_file)
    if has_asset and has_source:
        raise SetupError('cannot combine asset-id with source commit/tar-sha256/pin-file')

    mode = raw_mode
    if mode == 'auto':
        mode = 'source' if has_source else ('asset' if has_asset else 'runner')

    if sha256 and not _HEX64.fullmatch(sha256):
        raise SetupError('sha256 must be 64 lowercase hex characters')

    repository = env.get('INPUT_REPOSITORY', '').strip() or env.get('GITHUB_REPOSITORY', '').strip()
    mint_app = 'false'
    out_commit = ''
    out_tar_sha = ''

    if mode == 'runner':
        if has_asset or has_source:
            raise SetupError('runner mode does not accept asset-id or source pin inputs')
        if sha256 and not version:
            raise SetupError('runner mode with sha256 requires version for verified_binary check')
    elif mode == 'asset':
        if has_source:
            raise SetupError('asset mode does not accept source pin inputs')
        if not asset_id.isdigit() or int(asset_id) <= 0:
            raise SetupError('asset mode requires positive numeric asset-id')
        if not _HEX64.fullmatch(sha256):
            raise SetupError('asset mode requires 64-hex sha256')
        if not _REPO.fullmatch(repository):
            raise SetupError('asset mode requires valid repository (OWNER/REPO)')
        tag = env.get('INPUT_TAG', '').strip()
        if not _TAG.fullmatch(tag) or '..' in tag or tag.startswith('/') or tag.endswith('/'):
            raise SetupError('asset mode requires valid release tag')
        filename = env.get('INPUT_FILENAME', '').strip()
        if not _FILENAME.fullmatch(filename):
            raise SetupError('asset mode requires valid filename')
    else:
        if has_asset:
            raise SetupError('source mode does not accept asset-id')
        if env.get('PRIVATE_REPO') != 'true':
            raise SetupError('source mode requires a private repository')
        event = env.get('GITHUB_EVENT_NAME', '')
        if event == 'pull_request' and env.get('PR_HEAD_REPO') != env.get('GITHUB_REPOSITORY'):
            raise SetupError('source mode refuses pull requests from forks')
        if pin_file:
            if commit or tar_sha:
                raise SetupError('pass either pin-file or commit/tar-sha256, not both')
            base = workspace or Path(env.get('GITHUB_WORKSPACE') or Path.cwd())
            out_commit, out_tar_sha = _read_pin_file(pin_file, base)
        else:
            if not _HEX40.fullmatch(commit) or not _HEX64.fullmatch(tar_sha):
                raise SetupError('source mode requires 40-hex commit and 64-hex tar-sha256')
            out_commit, out_tar_sha = commit, tar_sha
        if bool(app_id) != has_key:
            raise SetupError('app-id and private-key must be provided together')
        if app_id:
            if not app_id.isdigit():
                raise SetupError('app-id must be numeric')
            mint_app = 'true'
        elif not has_token:
            raise SetupError('source mode requires app-id + private-key or token')

    work_parent = Path(env.get('RUNNER_TEMP') or tempfile.gettempdir())
    work_dir = Path(tempfile.mkdtemp(prefix='setup-silex-', dir=work_parent))
    return {
        'mode': mode,
        'commit': out_commit,
        'tar-sha256': out_tar_sha,
        'mint-app': mint_app,
        'repository': repository,
        'work': str(work_dir),
    }


def _probe_silexc(path: Path, expected_version: str = '') -> str:
    if not path.is_file():
        raise SetupError(f'missing silexc executable: {path}')
    res = subprocess.run([str(path), 'version'], capture_output=True, text=True, timeout=10, check=False)
    lines = res.stdout.splitlines()
    if res.returncode or not lines or not lines[0].startswith('silexc '):
        raise SetupError('silexc version probe failed')
    if expected_version and lines[0] != expected_version:
        raise SetupError(f'silexc version mismatch: expected {expected_version!r}, got {lines[0]!r}')
    return lines[0]


def _find_stage2(explicit: Path | None = None) -> Path | None:
    candidates = [explicit] if explicit is not None else []
    for name in ('silexc-stage2', 'stage2.elf'):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    candidates.append(Path('/usr/local/lib/silex/stage2.elf'))
    for cand in candidates:
        if cand is not None and cand.is_file() and os.access(cand, os.X_OK):
            return cand.resolve()
    return None


def install_runner(
    work: Path, *, sha256: str = '', version: str = '', require_stage2: bool = False
) -> tuple[Path, Path | None, str]:
    found = shutil.which('silexc')
    if not found:
        raise SetupError('silexc not found on PATH (pass asset-id or source pin inputs)')
    bin_dir = work / 'bin'
    bin_dir.mkdir(parents=True, exist_ok=True)
    if sha256:
        dest = bin_dir / 'silexc'
        if not verified_binary.copy_verified(
            Path(found), dest, sha256=sha256, version=version, version_args=('version',)
        ):
            raise SetupError('runner silexc failed sha256/version verification')
        resolved = dest
        ver = version
    else:
        resolved = Path(found).resolve()
        ver = _probe_silexc(resolved, version)
    stage2 = _find_stage2()
    if require_stage2 and stage2 is None:
        raise SetupError('stage2.elf not found on runner')
    return resolved, stage2, ver


def extract_silexc_tar(archive: Path, bin_dir: Path) -> tuple[Path, Path | None]:
    bin_dir.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix='sx-tar-', dir=bin_dir.parent))
    try:
        seen: set[str] = set()
        with tarfile.open(archive, mode='r:gz') as tf:
            for member in tf.getmembers():
                if member.name.startswith('/') or '..' in member.name.split('/'):
                    raise SetupError(f'unsafe tar path rejected: {member.name}')
                name = member.name[2:] if member.name.startswith('./') else member.name
                name = name.rstrip('/')
                if member.isdir() and name in ('', 'bin'):
                    continue
                if not member.isfile() or member.issym() or member.islnk():
                    raise SetupError(f'unsafe tar entry rejected: {member.name}')
                if name not in _TAR_ALLOWED or name in seen:
                    raise SetupError(f'unexpected tar entry rejected: {member.name}')
                seen.add(name)
                out_path = stage / name
                out_path.parent.mkdir(parents=True, exist_ok=True)
                with tf.extractfile(member) as src, out_path.open('wb') as dst:  # type: ignore[union-attr]
                    shutil.copyfileobj(src, dst, length=1024 * 1024)
        if 'bin/silexc' not in seen:
            raise SetupError('archive missing bin/silexc')
        if 'SHA256SUMS' in seen:
            expected: dict[str, str] = {}
            for line in (stage / 'SHA256SUMS').read_text(encoding='utf-8').splitlines():
                parts = line.strip().split(None, 1)
                if len(parts) != 2 or not _HEX64.fullmatch(parts[0]):
                    raise SetupError('invalid SHA256SUMS line in archive')
                rel_key = parts[1].lstrip('*')
                if rel_key.startswith('/') or '..' in rel_key.split('/'):
                    raise SetupError('unsafe path in SHA256SUMS')
                expected[rel_key[2:] if rel_key.startswith('./') else rel_key] = parts[0]
            for rel in ('bin/silexc', 'bin/stage2.elf'):
                if rel in seen:
                    if rel not in expected or _sha256_file(stage / rel) != expected[rel]:
                        raise SetupError(f'archive checksum mismatch for {rel}')
        silexc_dest = bin_dir / 'silexc'
        os.replace(stage / 'bin/silexc', silexc_dest)
        silexc_dest.chmod(0o700)
        stage2_dest: Path | None = None
        if 'bin/stage2.elf' in seen:
            stage2_dest = bin_dir / 'stage2.elf'
            os.replace(stage / 'bin/stage2.elf', stage2_dest)
            stage2_dest.chmod(0o700)
        return silexc_dest, stage2_dest
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def install_asset(
    work: Path,
    *,
    repository: str,
    tag: str,
    filename: str,
    asset_id: int,
    sha256: str,
    token: str,
    version: str = '',
    require_stage2: bool = False,
) -> tuple[Path, Path | None, str]:
    dl_path = work / filename
    try:
        release_download.download(
            dl_path, repository=repository, tag=tag, filename=filename,
            asset_id=asset_id, sha256=sha256, token=token,
        )
    except release_download.ReleaseError as exc:
        raise SetupError(str(exc)) from exc
    bin_dir = work / 'bin'
    if filename.endswith(('.tar.gz', '.tgz')):
        silexc_path, stage2_path = extract_silexc_tar(dl_path, bin_dir)
    else:
        bin_dir.mkdir(parents=True, exist_ok=True)
        silexc_path = bin_dir / 'silexc'
        os.replace(dl_path, silexc_path)
        silexc_path.chmod(0o700)
        stage2_path = None
    ver = _probe_silexc(silexc_path, version)
    if require_stage2 and stage2_path is None:
        raise SetupError('stage2.elf missing from downloaded asset')
    return silexc_path, stage2_path, ver


def _revoke_token(token: str) -> bool:
    cfg = f'header = "Authorization: Bearer {token}"\n'
    res = subprocess.run(
        ['curl', '--disable', '--config', '-', '--silent', '--show-error', '--proto', '=https',
         '--max-time', '20', '--request', 'DELETE', '--output', '/dev/null',
         '--write-out', '%{http_code}', 'https://api.github.com/installation/token'],
        input=cfg, text=True, capture_output=True, check=False,
    )
    return res.returncode == 0 and res.stdout.strip() == '204'


def fetch_source(
    work: Path,
    *,
    commit: str,
    tar_sha256: str,
    token: str,
    minted: bool,
    remote_url: str = 'https://x-access-token@github.com/SylphxAI/silex.git',
    revoker=_revoke_token,
) -> Path:
    if not _HEX40.fullmatch(commit) or not _HEX64.fullmatch(tar_sha256):
        raise SetupError('invalid commit or tar-sha256')
    if not token:
        raise SetupError('missing fetch token for source mode')
    fetch_dir = work / 'fetch'
    fetch_dir.mkdir(parents=True, exist_ok=True)
    revoked = not minted
    ok = False
    try:
        askpass = fetch_dir / 'askpass'
        askpass.write_text('#!/bin/sh\nprintf "%s\\n" "$SILEX_FETCH_TOKEN"\n', encoding='utf-8')
        askpass.chmod(0o700)
        repo = fetch_dir / 'repo'
        git_env = {
            'PATH': os.environ.get('PATH', '/usr/bin:/bin'),
            'GIT_CONFIG_NOSYSTEM': '1',
            'GIT_CONFIG_GLOBAL': '/dev/null',
            'GIT_NO_REPLACE_OBJECTS': '1',
            'GIT_TERMINAL_PROMPT': '0',
            'GIT_ASKPASS': str(askpass),
            'SILEX_FETCH_TOKEN': token,
        }
        subprocess.run(['git', 'init', '--quiet', '--bare', str(repo)], env=git_env, check=True)
        res = subprocess.run(
            ['git', '-C', str(repo), '-c', 'credential.helper=', '-c', 'http.followRedirects=false',
             'fetch', '--quiet', '--no-tags', '--depth=1', remote_url, commit],
            env=git_env, capture_output=True, text=True, check=False,
        )
        if res.returncode != 0:
            raise SetupError('could not fetch pinned SylphxAI/silex commit')
        if minted:
            if not revoker(token):
                raise SetupError('failed to revoke Silex read token (expected HTTP 204)')
            revoked = True
        head = subprocess.check_output(
            ['git', '-C', str(repo), 'rev-parse', 'FETCH_HEAD'], env=git_env, text=True
        ).strip()
        if head != commit:
            raise SetupError('fetched commit does not match pin')
        raw_tar = fetch_dir / 'source.tar'
        with raw_tar.open('wb') as handle:
            subprocess.run(
                ['git', '-C', str(repo), 'archive', commit, '--', 'crates', 'Cargo.lock', 'Cargo.toml'],
                env=git_env, stdout=handle, check=True,
            )
        if _sha256_file(raw_tar) != tar_sha256:
            raise SetupError('silex source archive SHA-256 mismatch')
        out_gz = work / 'source.tar.gz'
        with raw_tar.open('rb') as src, out_gz.open('wb') as dst:
            subprocess.run(['gzip', '-9'], stdin=src, stdout=dst, check=True)
        ok = True
        return out_gz
    finally:
        if not revoked and not revoker(token):
            ok = False
            print('::error::Silex read token revocation failed during cleanup', file=sys.stderr)
        shutil.rmtree(fetch_dir, ignore_errors=True)
        if not ok:
            (work / 'source.tar.gz').unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='cmd', required=True)
    p_val = sub.add_parser('validate')
    p_val.add_argument('--output', required=True)
    p_ins = sub.add_parser('install')
    p_ins.add_argument('--output', required=True)
    p_ins.add_argument('--github-env', required=True)
    p_ins.add_argument('--github-path', required=True)
    args = parser.parse_args()
    try:
        if args.cmd == 'validate':
            _write_kv(args.output, validate_inputs(dict(os.environ)))
            return 0
        mode = os.environ['SETUP_MODE']
        work = Path(os.environ['SETUP_WORK'])
        req_s2 = os.environ.get('INPUT_REQUIRE_STAGE2') == 'true'
        if mode == 'source':
            gz = fetch_source(
                work,
                commit=os.environ['INPUT_COMMIT'],
                tar_sha256=os.environ['INPUT_TAR_SHA256'],
                token=os.environ.get('SILEX_FETCH_TOKEN', ''),
                minted=os.environ.get('MINTED_TOKEN') == 'true',
            )
            _write_kv(args.output, {'input-tar': str(gz), 'stage2': '', 'silexc': ''})
            _write_kv(args.github_env, {'SILEX_INPUT': str(gz)})
            return 0
        if mode == 'asset':
            silexc, stage2, ver = install_asset(
                work,
                repository=os.environ['INPUT_REPOSITORY'],
                tag=os.environ['INPUT_TAG'],
                filename=os.environ['INPUT_FILENAME'],
                asset_id=int(os.environ['INPUT_ASSET_ID']),
                sha256=os.environ['INPUT_SHA256'],
                token=os.environ.get('GITHUB_TOKEN', ''),
                version=os.environ.get('INPUT_VERSION', ''),
                require_stage2=req_s2,
            )
        else:
            silexc, stage2, ver = install_runner(
                work,
                sha256=os.environ.get('INPUT_SHA256', ''),
                version=os.environ.get('INPUT_VERSION', ''),
                require_stage2=req_s2,
            )
        print(f'{ver} ({_sha256_file(silexc)}  {silexc})', flush=True)
        env_out = {'SILEXC': str(silexc)}
        if stage2 is not None:
            env_out['SILEX_STAGE2'] = str(stage2)
        _write_kv(args.github_env, env_out)
        with open(args.github_path, 'a', encoding='utf-8') as handle:
            handle.write(f'{silexc.parent}\n')
        _write_kv(args.output, {'silexc': str(silexc), 'stage2': str(stage2) if stage2 else ''})
        return 0
    except (SetupError, subprocess.SubprocessError, tarfile.TarError, OSError) as exc:
        print(f'::error::setup-silex: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
