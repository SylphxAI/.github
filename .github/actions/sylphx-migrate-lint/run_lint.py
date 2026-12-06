#!/usr/bin/env python3
"""Pre-merge `sylphx migrate lint` runner driven directly from `sylphx.toml`.

Guarantees 1:1 parity between pre-merge CI and Release v2 deploy migrators:
- Reads `[database.migrations].dir` and `[database.migrations].legacy_lint_baseline` from `sylphx.toml`.
- Auto-detects the exact pinned `@sylphx/cli` version from `[database.migrations.build].dockerfile`
  (or conventional `db/migrator/Dockerfile` / `migrator/Dockerfile`) unless overridden.
- Installs that exact `@sylphx/cli` version into an isolated temp prefix and executes
  `sylphx migrate lint --dir <dir> [--legacy-lint-baseline <baseline>]`.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib

DOCKERFILE_CLI_VERSION_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"cli-linux-x64-([0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?)\.tgz"),
    re.compile(r"@sylphx/cli@([0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?)"),
)
FALLBACK_DOCKERFILES: tuple[str, ...] = (
    "db/migrator/Dockerfile",
    "migrator/Dockerfile",
)


@dataclass(frozen=True)
class LintPlan:
    workdir: Path
    migration_dir: Path
    legacy_lint_baseline: Path | None
    cli_version: str


def detect_pinned_cli_version(workdir: Path, dockerfile_rel: str | None) -> str:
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
                return match.group(1)
    return "latest"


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
    cli_version = cli_version_override.strip() or detect_pinned_cli_version(root, dockerfile_rel or None)

    return LintPlan(
        workdir=root,
        migration_dir=mig_dir,
        legacy_lint_baseline=baseline_path,
        cli_version=cli_version,
    )


def build_lint_command(sylphx_bin: str, plan: LintPlan) -> list[str]:
    cmd = [sylphx_bin, "migrate", "lint", "--dir", str(plan.migration_dir)]
    if plan.legacy_lint_baseline is not None:
        cmd.extend(["--legacy-lint-baseline", str(plan.legacy_lint_baseline)])
    return cmd


def ensure_sylphx_bin(cli_version: str, *, explicit_bin: str = "") -> str:
    if explicit_bin.strip():
        return explicit_bin.strip()
    npm = shutil.which("npm")
    if not npm:
        existing = shutil.which("sylphx")
        if existing:
            return existing
        raise RuntimeError("Neither npm nor sylphx is installed on PATH.")

    safe_ver = re.sub(r"[^A-Za-z0-9._-]", "_", cli_version)
    base_tmp = Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir())
    prefix = base_tmp / f"sylphx-migrate-lint-cli-{safe_ver}"
    candidate = prefix / "node_modules" / ".bin" / "sylphx"
    if candidate.is_file():
        return str(candidate)

    prefix.mkdir(parents=True, exist_ok=True)
    pkg = f"@sylphx/cli@{cli_version}"
    last_err = ""
    for attempt in range(1, 4):
        proc = subprocess.run(
            [npm, "install", "--no-audit", "--no-fund", "--prefix", str(prefix), pkg],
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0 and candidate.is_file():
            return str(candidate)
        last_err = (proc.stderr or proc.stdout or f"rc={proc.returncode}").strip()
        if attempt < 3:
            time.sleep(attempt * 2)
    raise RuntimeError(f"Failed to install {pkg} into {prefix}: {last_err[:400]}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run sylphx migrate lint matching sylphx.toml.")
    parser.add_argument("--workdir", default=os.environ.get("SYLPHX_MIGRATE_LINT_WORKDIR", "."))
    parser.add_argument("--manifest", default=os.environ.get("SYLPHX_MIGRATE_LINT_MANIFEST", "sylphx.toml"))
    parser.add_argument("--dir", dest="mig_dir", default=os.environ.get("SYLPHX_MIGRATE_LINT_DIR", ""))
    parser.add_argument("--legacy-lint-baseline", default=os.environ.get("SYLPHX_MIGRATE_LINT_BASELINE", ""))
    parser.add_argument("--cli-version", default=os.environ.get("SYLPHX_MIGRATE_LINT_CLI_VERSION", ""))
    parser.add_argument("--sylphx-bin", default=os.environ.get("SYLPHX_MIGRATE_LINT_BIN", ""))
    args = parser.parse_args(argv)

    try:
        plan = resolve_plan(
            workdir=Path(args.workdir),
            manifest_rel=args.manifest,
            dir_override=args.mig_dir,
            baseline_override=args.legacy_lint_baseline,
            cli_version_override=args.cli_version,
        )
        sylphx_bin = ensure_sylphx_bin(plan.cli_version, explicit_bin=args.sylphx_bin)
    except Exception as exc:
        print(f"::error::sylphx-migrate-lint: {exc}", file=sys.stderr)
        return 2

    cmd = build_lint_command(sylphx_bin, plan)
    print(f"sylphx-migrate-lint: cli=@sylphx/cli@{plan.cli_version} cmd={' '.join(cmd)}")
    proc = subprocess.run(cmd, cwd=str(plan.workdir))
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
