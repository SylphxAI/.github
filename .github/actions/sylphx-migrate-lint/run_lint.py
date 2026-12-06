#!/usr/bin/env python3
"""Pre-merge `sylphx migrate lint` runner driven directly from `sylphx.toml`.

Guarantees 1:1 parity between pre-merge CI and Release v2 deploy migrators with
zero Node.js / npm runner dependency (works directly on `sylphx-linux-control`
and `sylphx-linux-standard` in <1s):
- Reads `[database.migrations].dir` and `[database.migrations].legacy_lint_baseline` from `sylphx.toml`.
- Auto-detects the exact pinned `@sylphx/cli` version (and optional `cli.sha512`) from
  `[database.migrations.build].dockerfile` (or `db/migrator/Dockerfile` / `migrator/Dockerfile`).
- Downloads the native platform binary tarball (`@sylphx/cli-<os>-<arch>`) directly from
  the npm registry, verifies SHA-512 integrity fail-closed, extracts `package/bin/sylphx`,
  and executes `sylphx migrate lint --dir <dir> [--legacy-lint-baseline <baseline>]`.
"""

from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.error
import urllib.request

DOCKERFILE_CLI_VERSION_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"cli-linux-x64-([0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?)\.tgz"),
    re.compile(r"@sylphx/cli@([0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?)"),
)
FALLBACK_DOCKERFILES: tuple[str, ...] = (
    "db/migrator/Dockerfile",
    "migrator/Dockerfile",
)
SHA512_HEX_RE = re.compile(r"\b([0-9a-fA-F]{128})\b")
DEFAULT_REGISTRY = "https://registry.npmjs.org"
PLATFORM_PACKAGES: dict[tuple[str, str], str] = {
    ("linux", "x86_64"): "cli-linux-x64",
    ("linux", "amd64"): "cli-linux-x64",
    ("linux", "aarch64"): "cli-linux-arm64",
    ("linux", "arm64"): "cli-linux-arm64",
    ("darwin", "arm64"): "cli-darwin-arm64",
    ("darwin", "aarch64"): "cli-darwin-arm64",
    ("darwin", "x86_64"): "cli-darwin-x64",
}


@dataclass(frozen=True)
class LintPlan:
    workdir: Path
    migration_dir: Path
    legacy_lint_baseline: Path | None
    cli_version: str
    pinned_linux_x64_sha512: str | None = None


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


def detect_pinned_cli(workdir: Path, dockerfile_rel: str | None) -> tuple[str, str | None]:
    candidates: list[Path] = []
    if dockerfile_rel:
        candidates.append((workdir / dockerfile_rel).resolve())
    for fallback in FALLBACK_DOCKERFILES:
        p = (workdir / fallback).resolve()
        if p not in candidates:
            candidates.append(p)
    for path in candidates:
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for rx in DOCKERFILE_CLI_VERSION_RES:
            match = rx.search(text)
            if match:
                version = match.group(1)
                sha512_hex: str | None = None
                sha_file = path.parent / "cli.sha512"
                if sha_file.is_file():
                    m_sha = SHA512_HEX_RE.search(sha_file.read_text(encoding="utf-8", errors="replace"))
                    if m_sha:
                        sha512_hex = m_sha.group(1).lower()
                return version, sha512_hex
    return "latest", None


def resolve_plan(
    *,
    workdir: Path,
    manifest_rel: str = "sylphx.toml",
    dir_override: str = "",
    baseline_override: str = "",
    cli_version_override: str = "",
) -> LintPlan:
    root = workdir.resolve()
    manifest_path = (root / manifest_rel).resolve()
    mig_section: dict[str, object] = {}
    if manifest_path.is_file():
        data = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
        db = data.get("database")
        if isinstance(db, dict) and isinstance(db.get("migrations"), dict):
            mig_section = db["migrations"]
    elif not dir_override.strip():
        raise ValueError(f"Manifest not found at {manifest_path} and no --dir override was supplied.")

    engine = str(mig_section.get("engine", "")).strip().lower()
    if manifest_path.is_file() and not dir_override.strip() and engine != "sylphx":
        raise ValueError(
            f"{manifest_rel} declares [database.migrations] engine={engine!r}; "
            "sylphx-migrate-lint requires engine = 'sylphx' (or explicit dir input)."
        )

    mig_dir_rel = dir_override.strip() or str(mig_section.get("dir", "")).strip()
    if not mig_dir_rel:
        raise ValueError(f"{manifest_rel} is missing [database.migrations].dir.")
    mig_dir = (root / mig_dir_rel).resolve()
    if not mig_dir.is_dir():
        raise ValueError(f"Migration directory does not exist: {mig_dir}")

    baseline_rel = baseline_override.strip() or str(mig_section.get("legacy_lint_baseline", "")).strip()
    baseline_path: Path | None = None
    if baseline_rel:
        baseline_path = (root / baseline_rel).resolve()
        if not baseline_path.is_file():
            raise ValueError(f"Legacy lint baseline file does not exist: {baseline_path}")

    build_section = mig_section.get("build")
    dockerfile_rel = str(build_section.get("dockerfile", "")).strip() if isinstance(build_section, dict) else ""
    detected_version, detected_sha512 = detect_pinned_cli(root, dockerfile_rel or None)
    if cli_version_override.strip():
        cli_version = cli_version_override.strip()
        pinned_sha512 = detected_sha512 if cli_version == detected_version else None
    else:
        cli_version = detected_version
        pinned_sha512 = detected_sha512

    return LintPlan(
        workdir=root,
        migration_dir=mig_dir,
        legacy_lint_baseline=baseline_path,
        cli_version=cli_version,
        pinned_linux_x64_sha512=pinned_sha512,
    )


def build_lint_command(sylphx_bin: str, plan: LintPlan) -> list[str]:
    cmd = [sylphx_bin, "migrate", "lint", "--dir", str(plan.migration_dir)]
    if plan.legacy_lint_baseline is not None:
        cmd.extend(["--legacy-lint-baseline", str(plan.legacy_lint_baseline)])
    return cmd


def _http_get_bytes(url: str, *, timeout: float = 60.0, attempts: int = 3) -> bytes:
    last_err: Exception | None = None
    for attempt in range(1, attempts + 1):
        req = urllib.request.Request(url, headers={"User-Agent": "sylphx-migrate-lint/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
            last_err = exc
            if isinstance(exc, urllib.error.HTTPError) and 400 <= exc.code < 500 and exc.code != 429:
                break
            if attempt < attempts:
                time.sleep(attempt * 2)
    raise RuntimeError(f"Failed to fetch {url}: {last_err}")


def _verify_tarball_integrity(
    payload: bytes,
    *,
    expected_sha512_hex: str | None = None,
    expected_sri: str | None = None,
) -> None:
    digest_bytes = hashlib.sha512(payload).digest()
    if expected_sha512_hex:
        actual_hex = digest_bytes.hex()
        if actual_hex != expected_sha512_hex.lower():
            raise RuntimeError(
                f"SHA-512 mismatch against cli.sha512: expected {expected_sha512_hex.lower()[:16]}..., "
                f"got {actual_hex[:16]}..."
            )
    if expected_sri:
        if not expected_sri.startswith("sha512-"):
            raise RuntimeError(f"Unsupported npm dist.integrity algorithm: {expected_sri[:24]!r}")
        expected_b64 = expected_sri.removeprefix("sha512-").strip()
        actual_b64 = base64.b64encode(digest_bytes).decode("ascii")
        if actual_b64 != expected_b64:
            raise RuntimeError(
                f"SHA-512 SRI mismatch against registry metadata: expected {expected_b64[:16]}..., "
                f"got {actual_b64[:16]}..."
            )
    if not expected_sha512_hex and not expected_sri:
        raise RuntimeError("Refusing to extract unverified CLI tarball without SHA-512 integrity check.")


def _extract_sylphx_binary(tarball_bytes: bytes, dest_path: Path) -> Path:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(tarball_bytes), mode="r:gz") as archive:
        member = None
        for candidate in archive.getmembers():
            norm = candidate.name.lstrip("./")
            if norm == "package/bin/sylphx" and candidate.isfile():
                member = candidate
                break
        if member is None:
            raise RuntimeError("CLI tarball did not contain expected file 'package/bin/sylphx'.")
        src = archive.extractfile(member)
        if src is None:
            raise RuntimeError("Unable to read 'package/bin/sylphx' from tarball.")
        binary_bytes = src.read()
    with tempfile.NamedTemporaryFile(dir=str(dest_path.parent), delete=False) as tmp:
        tmp.write(binary_bytes)
        tmp_path = Path(tmp.name)
    tmp_path.chmod(0o755)
    os.replace(tmp_path, dest_path)
    return dest_path


def ensure_sylphx_bin(
    cli_version: str,
    *,
    explicit_bin: str = "",
    pinned_linux_x64_sha512: str | None = None,
    registry_url: str = DEFAULT_REGISTRY,
    cache_root: Path | None = None,
    system_name: str | None = None,
    machine_name: str | None = None,
) -> str:
    if explicit_bin.strip():
        return explicit_bin.strip()

    pkg_suffix = detect_platform_package(system_name=system_name, machine_name=machine_name)
    reg = registry_url.rstrip("/")
    use_pinned_sha = pinned_linux_x64_sha512 if (pkg_suffix == "cli-linux-x64" and cli_version != "latest") else None

    resolved_version = cli_version
    tarball_url: str
    sri_integrity: str | None = None

    if use_pinned_sha:
        tarball_url = f"{reg}/@sylphx/{pkg_suffix}/-/{pkg_suffix}-{cli_version}.tgz"
    else:
        meta_url = f"{reg}/@sylphx/{pkg_suffix}/{cli_version}"
        meta = json.loads(_http_get_bytes(meta_url).decode("utf-8"))
        resolved_version = str(meta.get("version") or cli_version).strip()
        dist = meta.get("dist")
        if not isinstance(dist, dict) or not isinstance(dist.get("tarball"), str):
            raise RuntimeError(f"Registry metadata at {meta_url} lacked dist.tarball.")
        tarball_url = dist["tarball"]
        integrity = dist.get("integrity")
        sri_integrity = str(integrity).strip() if isinstance(integrity, str) and integrity.strip() else None

    safe_ver = re.sub(r"[^A-Za-z0-9._-]", "_", resolved_version)
    base_tmp = cache_root or Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir())
    dest_path = base_tmp / f"sylphx-migrate-lint-bin-{pkg_suffix}-{safe_ver}" / "sylphx"
    if dest_path.is_file() and os.access(dest_path, os.X_OK):
        return str(dest_path)

    tarball_bytes = _http_get_bytes(tarball_url)
    _verify_tarball_integrity(
        tarball_bytes,
        expected_sha512_hex=use_pinned_sha,
        expected_sri=sri_integrity,
    )
    _extract_sylphx_binary(tarball_bytes, dest_path)
    return str(dest_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run sylphx migrate lint matching sylphx.toml.")
    parser.add_argument("--workdir", default=os.environ.get("SYLPHX_MIGRATE_LINT_WORKDIR", "."))
    parser.add_argument("--manifest", default=os.environ.get("SYLPHX_MIGRATE_LINT_MANIFEST", "sylphx.toml"))
    parser.add_argument("--dir", dest="mig_dir", default=os.environ.get("SYLPHX_MIGRATE_LINT_DIR", ""))
    parser.add_argument("--legacy-lint-baseline", default=os.environ.get("SYLPHX_MIGRATE_LINT_BASELINE", ""))
    parser.add_argument("--cli-version", default=os.environ.get("SYLPHX_MIGRATE_LINT_CLI_VERSION", ""))
    parser.add_argument("--sylphx-bin", default="")
    parser.add_argument("--registry-url", default=DEFAULT_REGISTRY)
    args = parser.parse_args(argv)

    try:
        plan = resolve_plan(
            workdir=Path(args.workdir),
            manifest_rel=args.manifest,
            dir_override=args.mig_dir,
            baseline_override=args.legacy_lint_baseline,
            cli_version_override=args.cli_version,
        )
        sylphx_bin = ensure_sylphx_bin(
            plan.cli_version,
            explicit_bin=args.sylphx_bin,
            pinned_linux_x64_sha512=plan.pinned_linux_x64_sha512,
            registry_url=args.registry_url,
        )
    except Exception as exc:
        print(f"::error::sylphx-migrate-lint: {exc}", file=sys.stderr)
        return 2

    cmd = build_lint_command(sylphx_bin, plan)
    print(f"sylphx-migrate-lint: cli=@sylphx/cli@{plan.cli_version} cmd={' '.join(cmd)}")
    proc = subprocess.run(cmd, cwd=str(plan.workdir))
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
