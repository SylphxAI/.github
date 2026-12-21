"""Fail-closed CLI binary download, cache, and integrity verification helpers."""

from __future__ import annotations

import base64
import errno
import hashlib
import hmac
import io
import ipaddress
import json
import os
from pathlib import Path
import platform
import re
import stat
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

SEMVER_PATTERN = r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9]+(?:\.[A-Za-z0-9]+)*)?"
SEMVER_RE = re.compile(rf"\A{SEMVER_PATTERN}\Z")
VALID_CLI_SOURCES: tuple[str, ...] = ("npm", "github-release")
SHA256_SUM_LINE_RE = re.compile(r"^\s*([0-9a-fA-F]{64})\s+\*?(\S+)\s*$")
DEFAULT_REGISTRY = "https://registry.npmjs.org"
DEFAULT_GITHUB_RELEASES = "https://github.com/SylphxAI/sylphx-clients/releases/download"
GITHUB_RELEASES_ALLOWED_PATH_PREFIX = "/SylphxAI/sylphx-clients/releases/download"
LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
MAX_ARTIFACT_BYTES = 256 * 1024 * 1024
PLATFORM_PACKAGES: dict[tuple[str, str], str] = {
    ("linux", "x86_64"): "cli-linux-x64",
    ("linux", "amd64"): "cli-linux-x64",
    ("linux", "aarch64"): "cli-linux-arm64",
    ("linux", "arm64"): "cli-linux-arm64",
    ("darwin", "arm64"): "cli-darwin-arm64",
    ("darwin", "aarch64"): "cli-darwin-arm64",
    ("darwin", "x86_64"): "cli-darwin-x64",
}


def detect_platform_package(
    system_name: str | None = None,
    machine_name: str | None = None,
) -> str:
    sys_key = (system_name or platform.system()).strip().lower()
    arch_key = (machine_name or platform.machine()).strip().lower()
    pkg = PLATFORM_PACKAGES.get((sys_key, arch_key))
    if not pkg:
        raise RuntimeError(f"Unsupported runner platform for native sylphx CLI binary: {sys_key}/{arch_key}")
    return pkg


def _sanitize_url(url: str) -> str:
    s = urllib.parse.urlsplit(url)
    host = s.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{s.port}" if s.port is not None else host
    return urllib.parse.urlunsplit((s.scheme, netloc, s.path, "", ""))


def _validate_url(
    url: str,
    *,
    label: str,
    allow_loopback: bool,
    forbid_query: bool = False,
    allowed_remote_hosts: tuple[str, ...] | None = None,
    required_remote_path: str | None = None,
) -> tuple[str, bool]:
    raw = url.strip()
    if "#" in raw or (forbid_query and "?" in raw):
        raise ValueError(f"{label} must not contain query or fragment components.")
    s = urllib.parse.urlsplit(raw)
    port = s.port
    if s.username is not None or s.password is not None:
        raise ValueError(f"{label} must not contain credentials/userinfo.")
    if s.fragment or (forbid_query and s.query):
        raise ValueError(f"{label} must not contain query or fragment components.")
    if not s.hostname:
        raise ValueError(f"{label} is missing a hostname.")
    host = s.hostname.lower()
    if "%" in host:
        raise ValueError(f"{label} refused scoped IP literal {host!r}.")
    parsed_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        parsed_ip = ipaddress.ip_address(host)
    except ValueError:
        parsed_ip = None
    if isinstance(parsed_ip, ipaddress.IPv6Address) and parsed_ip.ipv4_mapped is not None:
        parsed_ip = parsed_ip.ipv4_mapped
    is_loopback = host.rstrip(".") in LOOPBACK_HOSTS or (parsed_ip is not None and parsed_ip.is_loopback)
    if is_loopback:
        if not allow_loopback or s.scheme not in ("http", "https"):
            raise ValueError(f"{label} refused loopback URL ({s.scheme!r}) for {host!r}.")
        return raw.rstrip("/") if forbid_query else raw, True
    if parsed_ip is not None and (parsed_ip.is_link_local or parsed_ip.is_unspecified):
        raise ValueError(f"{label} refused non-routable IP host {host!r}.")
    if s.scheme != "https":
        raise ValueError(f"{label} must use https for non-loopback hosts, got {s.scheme!r}.")
    if allowed_remote_hosts is not None:
        if host not in allowed_remote_hosts:
            raise ValueError(
                f"{label} host {host!r} is not allowlisted (expected {', '.join(allowed_remote_hosts)})."
            )
        if port not in (None, 443):
            raise ValueError(f"{label} port {port!r} is not allowed on {host!r}.")
    if required_remote_path is not None and s.path.rstrip("/") != required_remote_path:
        raise ValueError(f"{label} path {s.path!r} must match {required_remote_path!r}.")
    return raw.rstrip("/") if forbid_query else raw, False


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, *, allow_loopback: bool = False):
        super().__init__()
        self._allow_loopback = allow_loopback

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urljoin(req.full_url, newurl)
        validated, _ = _validate_url(target, label="redirect URL", allow_loopback=self._allow_loopback)
        return super().redirect_request(req, fp, code, msg, headers, validated)


_HTTP_OPENERS = {
    False: urllib.request.build_opener(_SafeRedirectHandler(allow_loopback=False)),
    True: urllib.request.build_opener(_SafeRedirectHandler(allow_loopback=True)),
}


def _http_get_bytes(
    url: str,
    *,
    allow_loopback: bool,
    timeout: float = 60.0,
    attempts: int = 3,
) -> bytes:
    validated, _ = _validate_url(url, label="fetch URL", allow_loopback=allow_loopback)
    safe_url = _sanitize_url(validated)
    opener = _HTTP_OPENERS[allow_loopback]
    last_err: Exception | None = None
    for attempt in range(1, attempts + 1):
        req = urllib.request.Request(validated, headers={"User-Agent": "sylphx-migrate-lint/1.0"})
        try:
            with opener.open(req, timeout=timeout) as resp:
                data = resp.read(MAX_ARTIFACT_BYTES + 1)
            if len(data) > MAX_ARTIFACT_BYTES:
                raise RuntimeError(f"Artifact from {safe_url} exceeded {MAX_ARTIFACT_BYTES} byte limit.")
            return data
        except ValueError:
            raise
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
            last_err = exc
            if isinstance(exc, urllib.error.HTTPError):
                exc.close()
                if 400 <= exc.code < 500 and exc.code != 429:
                    break
            if attempt < attempts:
                time.sleep(attempt * 2)
    raise RuntimeError(f"Failed to fetch {safe_url}: {last_err}")


def _verify_sha512_integrity(
    payload: bytes,
    *,
    expected_sha512_hex: str | None = None,
    expected_sri: str | None = None,
) -> None:
    digest_bytes = hashlib.sha512(payload).digest()
    if expected_sha512_hex:
        actual_hex = digest_bytes.hex()
        expected_hex = expected_sha512_hex.lower()
        if not hmac.compare_digest(actual_hex, expected_hex):
            raise RuntimeError(
                f"SHA-512 mismatch against cli.sha512: expected {expected_hex[:16]}..., "
                f"got {actual_hex[:16]}..."
            )
    if expected_sri:
        if not expected_sri.startswith("sha512-"):
            raise RuntimeError(f"Unsupported npm dist.integrity algorithm: {expected_sri[:24]!r}")
        expected_b64 = expected_sri.removeprefix("sha512-").strip()
        if not expected_b64:
            raise RuntimeError("Empty sha512 SRI digest in registry metadata.")
        actual_b64 = base64.b64encode(digest_bytes).decode("ascii")
        if not hmac.compare_digest(actual_b64, expected_b64):
            raise RuntimeError(
                f"SHA-512 SRI mismatch against registry metadata: expected {expected_b64[:16]}..., "
                f"got {actual_b64[:16]}..."
            )
    if not expected_sha512_hex and not expected_sri:
        raise RuntimeError("Refusing to use unverified CLI artifact without SHA-512 integrity check.")


_verify_tarball_integrity = _verify_sha512_integrity


def _ensure_private_dir(path: Path) -> Path:
    uid = os.getuid()
    path.mkdir(mode=0o700, exist_ok=True)
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise RuntimeError(f"Refusing symlink or non-directory cache path: {path}") from exc
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISDIR(st.st_mode):
            raise RuntimeError(f"Unsafe cache path (not a directory): {path}")
        if st.st_uid != uid:
            raise RuntimeError(f"Unsafe cache ownership on {path}: uid={st.st_uid}, expected {uid}")
        if (st.st_mode & 0o077) != 0:
            os.fchmod(fd, 0o700)
            st = os.fstat(fd)
            if (st.st_mode & 0o077) != 0:
                raise RuntimeError(f"Unsafe cache permissions on {path}: mode={oct(st.st_mode)}")
    finally:
        os.close(fd)
    return path


def _resolve_cache_base(cache_root: Path | None) -> Path:
    uid = os.getuid()
    if cache_root is not None:
        cache_root.mkdir(parents=True, exist_ok=True)
        return _ensure_private_dir(cache_root / f"sylphx-migrate-lint-{uid}")
    runner_temp = os.environ.get("RUNNER_TEMP", "").strip()
    if runner_temp:
        rt = Path(runner_temp)
        if rt.is_symlink():
            raise RuntimeError(f"Refusing symlink RUNNER_TEMP: {rt}")
        rt.mkdir(parents=True, exist_ok=True)
        return _ensure_private_dir(rt / f"sylphx-migrate-lint-{uid}")
    return _ensure_private_dir(Path(tempfile.gettempdir()) / f"sylphx-migrate-lint-{uid}")


def _read_verified_cached_file(path: Path, *, require_exec: bool) -> bytes | None:
    if not path.parent.exists():
        return None
    _ensure_private_dir(path.parent)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise RuntimeError(f"Refusing symlink in CLI cache path: {path}") from exc
        raise
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise RuntimeError(f"Refusing non-regular file in CLI cache path: {path}")
        if st.st_uid != os.getuid():
            raise RuntimeError(f"Refusing cached CLI owned by uid {st.st_uid}: {path}")
        if (st.st_mode & 0o022) != 0:
            raise RuntimeError(f"Refusing group/world-writable cached CLI: {path}")
        if require_exec and (st.st_mode & 0o100) == 0:
            return None
        data = fh.read(MAX_ARTIFACT_BYTES + 1)
    if len(data) > MAX_ARTIFACT_BYTES:
        raise RuntimeError(f"Cached CLI artifact exceeded {MAX_ARTIFACT_BYTES} byte limit: {path}")
    return data


def _write_atomic_file(data: bytes, dest_path: Path, *, mode: int) -> Path:
    _ensure_private_dir(dest_path.parent)
    if dest_path.is_symlink():
        raise RuntimeError(f"Refusing symlink in CLI cache path: {dest_path}")
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=str(dest_path.parent), delete=False) as tmp:
            tmp_path = Path(tmp.name)
            os.fchmod(tmp.fileno(), mode)
            tmp.write(data)
        os.replace(tmp_path, dest_path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError as cleanup_err:
                print(
                    f"sylphx-migrate-lint: failed to remove temp file {tmp_path}: {cleanup_err}",
                    file=sys.stderr,
                )
    return dest_path


def _read_tarball_binary(tarball_bytes: bytes) -> bytes:
    with tarfile.open(fileobj=io.BytesIO(tarball_bytes), mode="r:gz") as archive:
        member = None
        for candidate in archive.getmembers():
            norm = candidate.name.removeprefix("./")
            if norm == "package/bin/sylphx" and candidate.isfile():
                member = candidate
                break
        if member is None:
            raise RuntimeError("CLI tarball did not contain expected file 'package/bin/sylphx'.")
        src = archive.extractfile(member)
        if src is None:
            raise RuntimeError("Unable to read 'package/bin/sylphx' from tarball.")
        binary_bytes = src.read(MAX_ARTIFACT_BYTES + 1)
    if len(binary_bytes) > MAX_ARTIFACT_BYTES:
        raise RuntimeError(f"Extracted CLI binary exceeded {MAX_ARTIFACT_BYTES} byte limit.")
    return binary_bytes


def _lookup_sha256sum(sha256sums_text: str, asset_name: str) -> str:
    found: str | None = None
    for line in sha256sums_text.splitlines():
        m = SHA256_SUM_LINE_RE.match(line)
        if not m:
            continue
        if m.group(2).removeprefix("./") != asset_name:
            continue
        digest = m.group(1).lower()
        if found is not None and not hmac.compare_digest(found, digest):
            raise RuntimeError(f"Conflicting SHA256SUMS entries for {asset_name!r}.")
        found = digest
    if found is None:
        raise RuntimeError(f"Release SHA256SUMS did not list {asset_name!r}.")
    return found


def _verify_sha256(payload: bytes, expected_sha256_hex: str) -> None:
    actual_hex = hashlib.sha256(payload).hexdigest()
    expected_hex = expected_sha256_hex.lower()
    if not hmac.compare_digest(actual_hex, expected_hex):
        raise RuntimeError(
            f"SHA-256 mismatch against release SHA256SUMS: expected {expected_hex[:16]}..., "
            f"got {actual_hex[:16]}..."
        )


def _cache_fingerprint(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


def ensure_sylphx_bin(
    cli_version: str,
    *,
    explicit_bin: str = "",
    pinned_linux_x64_sha512: str | None = None,
    cli_source: str = "npm",
    registry_url: str = DEFAULT_REGISTRY,
    github_releases_url: str = DEFAULT_GITHUB_RELEASES,
    cache_root: Path | None = None,
    system_name: str | None = None,
    machine_name: str | None = None,
) -> str:
    if explicit_bin.strip():
        return explicit_bin.strip()
    if cli_source not in VALID_CLI_SOURCES:
        raise ValueError(
            f"Unsupported cli_source {cli_source!r}; expected one of {', '.join(VALID_CLI_SOURCES)}."
        )

    pkg_suffix = detect_platform_package(system_name=system_name, machine_name=machine_name)
    use_pinned_sha = pinned_linux_x64_sha512 if (pkg_suffix == "cli-linux-x64" and cli_version != "latest") else None
    base_tmp = _resolve_cache_base(cache_root)

    if cli_source == "github-release":
        if not SEMVER_RE.match(cli_version):
            raise ValueError(
                f"GitHub Release CLI source requires an explicit semver version, got {cli_version!r}."
            )
        gh_base, gh_is_loopback = _validate_url(
            github_releases_url,
            label="github_releases_url",
            allow_loopback=True,
            forbid_query=True,
            allowed_remote_hosts=("github.com",),
            required_remote_path=GITHUB_RELEASES_ALLOWED_PATH_PREFIX,
        )
        asset_name = f"sylphx-{pkg_suffix}"
        rel_base = f"{gh_base}/v{cli_version}"
        key_fp = _cache_fingerprint("github-release", gh_base, pkg_suffix, cli_version, use_pinned_sha or "")
        dest_path = base_tmp / f"bin-{pkg_suffix}-gh-{cli_version}-{key_fp}" / "sylphx"
        if use_pinned_sha:
            cached = _read_verified_cached_file(dest_path, require_exec=True)
            if cached is not None:
                _verify_sha512_integrity(cached, expected_sha512_hex=use_pinned_sha)
                return str(dest_path)
            binary_bytes = _http_get_bytes(f"{rel_base}/{asset_name}", allow_loopback=gh_is_loopback)
            _verify_sha512_integrity(binary_bytes, expected_sha512_hex=use_pinned_sha)
        else:
            sums_text = _http_get_bytes(
                f"{rel_base}/SHA256SUMS", allow_loopback=gh_is_loopback
            ).decode("utf-8", errors="replace")
            expected_sha256 = _lookup_sha256sum(sums_text, asset_name)
            cached = _read_verified_cached_file(dest_path, require_exec=True)
            if cached is not None:
                _verify_sha256(cached, expected_sha256)
                return str(dest_path)
            binary_bytes = _http_get_bytes(f"{rel_base}/{asset_name}", allow_loopback=gh_is_loopback)
            _verify_sha256(binary_bytes, expected_sha256)
        _write_atomic_file(binary_bytes, dest_path, mode=0o700)
        return str(dest_path)

    if cli_version != "latest" and not SEMVER_RE.match(cli_version):
        raise ValueError(f"Invalid CLI version {cli_version!r}; expected 'latest' or semver.")
    reg, reg_is_loopback = _validate_url(
        registry_url, label="registry_url", allow_loopback=True, forbid_query=True
    )
    resolved_version = cli_version
    tarball_url: str
    sri_integrity: str | None = None

    if use_pinned_sha:
        tarball_url = f"{reg}/@sylphx/{pkg_suffix}/-/{pkg_suffix}-{cli_version}.tgz"
    else:
        meta_url = f"{reg}/@sylphx/{pkg_suffix}/{cli_version}"
        meta = json.loads(_http_get_bytes(meta_url, allow_loopback=reg_is_loopback).decode("utf-8"))
        if not isinstance(meta, dict):
            raise RuntimeError(f"Registry metadata at {_sanitize_url(meta_url)} was not a JSON object.")
        resolved_version = str(meta.get("version") or cli_version).strip()
        if not SEMVER_RE.match(resolved_version):
            raise RuntimeError(f"Registry metadata returned invalid version {resolved_version!r}.")
        if cli_version != "latest" and resolved_version != cli_version:
            raise RuntimeError(
                f"Registry metadata version mismatch: requested {cli_version!r}, got {resolved_version!r}."
            )
        dist = meta.get("dist")
        if not isinstance(dist, dict) or not isinstance(dist.get("tarball"), str):
            raise RuntimeError(f"Registry metadata at {_sanitize_url(meta_url)} lacked dist.tarball.")
        tarball_url = dist["tarball"]
        integrity = dist.get("integrity")
        sri_integrity = str(integrity).strip() if isinstance(integrity, str) and integrity.strip() else None

    if not use_pinned_sha and not (
        sri_integrity is not None
        and sri_integrity.startswith("sha512-")
        and bool(sri_integrity.removeprefix("sha512-").strip())
    ):
        raise RuntimeError("Refusing npm CLI without pinned cli.sha512 or sha512 dist.integrity.")

    key_fp = _cache_fingerprint("npm", reg, pkg_suffix, resolved_version, use_pinned_sha or "", sri_integrity or "")
    entry_dir = base_tmp / f"bin-{pkg_suffix}-{resolved_version}-{key_fp}"
    dest_path = entry_dir / "sylphx"
    tarball_path = entry_dir / "tarball.tgz"

    cached_bin = _read_verified_cached_file(dest_path, require_exec=True)
    cached_tgz = _read_verified_cached_file(tarball_path, require_exec=False)
    if cached_bin is not None or cached_tgz is not None:
        if cached_tgz is None:
            raise RuntimeError(f"Cached npm CLI missing verified tarball archive: {dest_path}")
        _verify_sha512_integrity(cached_tgz, expected_sha512_hex=use_pinned_sha, expected_sri=sri_integrity)
        expected_bin = _read_tarball_binary(cached_tgz)
        if cached_bin is not None:
            if not hmac.compare_digest(
                hashlib.sha256(cached_bin).digest(), hashlib.sha256(expected_bin).digest()
            ):
                raise RuntimeError(f"Cached npm CLI binary failed integrity check against tarball: {dest_path}")
            return str(dest_path)
        _write_atomic_file(expected_bin, dest_path, mode=0o700)
        return str(dest_path)

    tarball_bytes = _http_get_bytes(tarball_url, allow_loopback=reg_is_loopback)
    _verify_sha512_integrity(tarball_bytes, expected_sha512_hex=use_pinned_sha, expected_sri=sri_integrity)
    binary_bytes = _read_tarball_binary(tarball_bytes)
    _write_atomic_file(tarball_bytes, tarball_path, mode=0o600)
    _write_atomic_file(binary_bytes, dest_path, mode=0o700)
    return str(dest_path)
