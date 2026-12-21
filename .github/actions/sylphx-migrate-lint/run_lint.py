#!/usr/bin/env python3
"""Pre-merge `sylphx migrate lint` runner driven directly from `sylphx.toml`.

Guarantees 1:1 parity between pre-merge CI and Release v2 deploy migrators with
zero Node.js / npm runner dependency (works directly on `sylphx-linux-control`
and `sylphx-linux-standard` in <1s):
- Reads `[database.migrations].dir` and `[database.migrations].legacy_lint_baseline` from `sylphx.toml`.
- Auto-detects the exact pinned `@sylphx/cli` version (and optional `cli.sha512`) from
  `[database.migrations.build].dockerfile` (or `db/migrator/Dockerfile` / `migrator/Dockerfile`),
  supporting both npm native binary tarballs and GitHub Release native binaries.
- Downloads the native platform binary (from npm `@sylphx/cli-<os>-<arch>` or
  `SylphxAI/sylphx-clients` GitHub Releases), verifies SHA-512 / SHA-256 integrity fail-closed,
  and executes `sylphx migrate lint --dir <dir> [--legacy-lint-baseline <baseline>]`.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import sys
import tomllib


def _load_cli_fetch():
    mod_name = "sylphx_migrate_lint_cli_fetch"
    existing = sys.modules.get(mod_name)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(
        mod_name,
        Path(__file__).resolve().parent / "cli_fetch.py",
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("Unable to load sibling cli_fetch.py module.")
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(mod_name, None)
        raise
    return module


_cli_fetch = _load_cli_fetch()

DEFAULT_GITHUB_RELEASES = _cli_fetch.DEFAULT_GITHUB_RELEASES
DEFAULT_REGISTRY = _cli_fetch.DEFAULT_REGISTRY
PLATFORM_PACKAGES = _cli_fetch.PLATFORM_PACKAGES
SEMVER_PATTERN = _cli_fetch.SEMVER_PATTERN
SEMVER_RE = _cli_fetch.SEMVER_RE
VALID_CLI_SOURCES = _cli_fetch.VALID_CLI_SOURCES
_resolve_cache_base = _cli_fetch._resolve_cache_base
_verify_sha512_integrity = _cli_fetch._verify_sha512_integrity
_verify_tarball_integrity = _cli_fetch._verify_tarball_integrity
detect_platform_package = _cli_fetch.detect_platform_package
ensure_sylphx_bin = _cli_fetch.ensure_sylphx_bin

DOCKERFILE_CLI_VERSION_RES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "github-release",
        re.compile(
            rf"SylphxAI/sylphx-clients/releases/download/v(?P<version>{SEMVER_PATTERN})/"
            r"sylphx-cli-(?P<platform>linux-x64|linux-arm64|darwin-x64|darwin-arm64)"
            r"(?=$|[\s\"'\\])"
        ),
    ),
    (
        "npm",
        re.compile(
            r"cli-(?P<platform>linux-x64|linux-arm64|darwin-x64|darwin-arm64)-"
            rf"(?P<version>{SEMVER_PATTERN})\.tgz(?=$|[\s\"'\\])"
        ),
    ),
    (
        "npm",
        re.compile(rf"@sylphx/cli@(?P<version>{SEMVER_PATTERN})(?=$|[\s\"'\\])"),
    ),
)
FALLBACK_DOCKERFILES: tuple[str, ...] = (
    "db/migrator/Dockerfile",
    "migrator/Dockerfile",
)
SHA512_HEX_RE = re.compile(r"\b([0-9a-fA-F]{128})\b")


@dataclass(frozen=True)
class LintPlan:
    workdir: Path
    migration_dir: Path
    legacy_lint_baseline: Path | None
    cli_version: str
    pinned_linux_x64_sha512: str | None = None
    cli_source: str = "npm"


def _strip_dockerfile_comments(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def _read_cli_sha512(sha_file: Path) -> str:
    matches = SHA512_HEX_RE.findall(sha_file.read_text(encoding="utf-8", errors="replace"))
    unique = {m.lower() for m in matches}
    if len(unique) != 1:
        raise ValueError(f"Invalid or ambiguous SHA-512 checksum in {sha_file}.")
    return next(iter(unique))


def detect_pinned_cli_source(workdir: Path, dockerfile_rel: str | None) -> tuple[str, str | None, str]:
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
        text = _strip_dockerfile_comments(path.read_text(encoding="utf-8", errors="replace"))
        for source, rx in DOCKERFILE_CLI_VERSION_RES:
            match = rx.search(text)
            if match:
                version = match.group("version")
                matched_platform = match.groupdict().get("platform")
                sha512_hex: str | None = None
                sha_file = path.parent / "cli.sha512"
                if matched_platform == "linux-x64" and sha_file.is_file():
                    sha512_hex = _read_cli_sha512(sha_file)
                return version, sha512_hex, source
    return "latest", None, "npm"


def detect_pinned_cli(workdir: Path, dockerfile_rel: str | None) -> tuple[str, str | None]:
    version, sha512_hex, _ = detect_pinned_cli_source(workdir, dockerfile_rel)
    return version, sha512_hex


def resolve_plan(
    *,
    workdir: Path,
    manifest_rel: str = "sylphx.toml",
    dir_override: str = "",
    baseline_override: str = "",
    cli_version_override: str = "",
    cli_source_override: str = "",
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
    detected_version, detected_sha512, detected_source = detect_pinned_cli_source(root, dockerfile_rel or None)

    if cli_source_override.strip():
        cli_source = cli_source_override.strip()
        if cli_source not in VALID_CLI_SOURCES:
            raise ValueError(
                f"Unsupported cli_source {cli_source!r}; expected one of {', '.join(VALID_CLI_SOURCES)}."
            )
    else:
        cli_source = detected_source

    cli_version = cli_version_override.strip() or detected_version
    pinned_sha512 = (
        detected_sha512
        if (cli_version == detected_version and cli_source == detected_source)
        else None
    )

    return LintPlan(
        workdir=root,
        migration_dir=mig_dir,
        legacy_lint_baseline=baseline_path,
        cli_version=cli_version,
        pinned_linux_x64_sha512=pinned_sha512,
        cli_source=cli_source,
    )


def build_lint_command(sylphx_bin: str, plan: LintPlan) -> list[str]:
    cmd = [sylphx_bin, "migrate", "lint", "--dir", str(plan.migration_dir)]
    if plan.legacy_lint_baseline is not None:
        cmd.extend(["--legacy-lint-baseline", str(plan.legacy_lint_baseline)])
    return cmd


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run sylphx migrate lint matching sylphx.toml.")
    parser.add_argument("--workdir", default=os.environ.get("SYLPHX_MIGRATE_LINT_WORKDIR", "."))
    parser.add_argument("--manifest", default=os.environ.get("SYLPHX_MIGRATE_LINT_MANIFEST", "sylphx.toml"))
    parser.add_argument("--dir", dest="mig_dir", default=os.environ.get("SYLPHX_MIGRATE_LINT_DIR", ""))
    parser.add_argument("--legacy-lint-baseline", default=os.environ.get("SYLPHX_MIGRATE_LINT_BASELINE", ""))
    parser.add_argument("--cli-version", default=os.environ.get("SYLPHX_MIGRATE_LINT_CLI_VERSION", ""))
    parser.add_argument("--cli-source", default=os.environ.get("SYLPHX_MIGRATE_LINT_CLI_SOURCE", ""))
    parser.add_argument("--sylphx-bin", default="")
    parser.add_argument("--registry-url", default=DEFAULT_REGISTRY)
    parser.add_argument("--github-releases-url", default=DEFAULT_GITHUB_RELEASES)
    args = parser.parse_args(argv)

    try:
        plan = resolve_plan(
            workdir=Path(args.workdir),
            manifest_rel=args.manifest,
            dir_override=args.mig_dir,
            baseline_override=args.legacy_lint_baseline,
            cli_version_override=args.cli_version,
            cli_source_override=args.cli_source,
        )
        sylphx_bin = ensure_sylphx_bin(
            plan.cli_version,
            explicit_bin=args.sylphx_bin,
            pinned_linux_x64_sha512=plan.pinned_linux_x64_sha512,
            cli_source=plan.cli_source,
            registry_url=args.registry_url,
            github_releases_url=args.github_releases_url,
        )
    except Exception as exc:
        print(f"::error::sylphx-migrate-lint: {exc}", file=sys.stderr)
        return 2

    cmd = build_lint_command(sylphx_bin, plan)
    src_label = (
        f"github-release:v{plan.cli_version}"
        if plan.cli_source == "github-release"
        else f"@sylphx/cli@{plan.cli_version}"
    )
    print(f"sylphx-migrate-lint: cli={src_label} cmd={' '.join(cmd)}")
    proc = subprocess.run(cmd, cwd=str(plan.workdir))
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
