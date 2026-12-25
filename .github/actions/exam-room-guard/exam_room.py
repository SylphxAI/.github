#!/usr/bin/env python3
"""Exam-Room Oracle Tamper Guard (F1/F2): detect weakened tests/gates and replay base oracles onto head.

Standard-library only. Zero external dependencies. Fails closed on missing refs or oracle failures.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

SCHEMA_VERSION = "sylphx.exam_room_guard.v1"

ORACLE_DIR_SEGMENTS = ("/tests/", "/test/", "/__tests__/", "/formal/")
ORACLE_FILE_RE = re.compile(
    r"(?:\.(?:test|spec)\.[cm]?[jt]sx?|_test\.(?:go|py|rs)|^test_[^/]+\.py|\.lean)$"
)
GATE_FILES = frozenset({".github/workflows/ci.yml", "sylphx.toml"})

PROD_DIR_SEGMENTS = ("/src/", "/lib/", "/server/")
PROD_EXTS = (".rs", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".py", ".go", ".sql", ".sx")
DOC_EXTS = (".md", ".mdx", ".txt", ".rst", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".ico")

ASSERTION_PATTERNS = (
    re.compile(r"\b(?:assert|assert_eq|assert_ne|debug_assert|debug_assert_eq|debug_assert_ne)!"),
    re.compile(r"#\[should_panic(?:\s*\([^)]*\))?\]"),
    re.compile(r"\bexpect\s*\("),
    re.compile(r"\bassert\.[A-Za-z_]\w*\s*\("),
    re.compile(r"(?<!\.)\bassert\s*\("),
    re.compile(r"^\s*assert\s+(?!\s*$)\S"),
    re.compile(r"\bself\.assert[A-Z]\w*\s*\("),
    re.compile(r"\bpytest\.raises\s*\("),
    re.compile(r"\b(?:t\.(?:Fatal|Fatalf|Error|Errorf)|require\.[A-Za-z_]\w*)\s*\("),
)
FORMAL_PROOF_PATTERNS = (
    re.compile(r"^\s*(?:theorem|lemma)\s+[A-Za-z_]\w*"),
    re.compile(r"#\[kani::proof\]"),
    re.compile(r"\bkani::assert\s*\("),
)
GATE_WEAKEN_ADDED_RE = re.compile(
    r"(?:\|\|\s*true\b|;\s*true\b|\bexit\s+0\b|--no-verify\b|"
    r"^\s*formal\s*=\s*['\"]none['\"]|"
    r"^\s*(?:formal|contracts|chaos|e2e)-cmd\s*:\s*['\"]?\s*(?:true|:|echo\b|exit\s+0))",
    re.IGNORECASE,
)
GATE_CMD_LINE_RE = re.compile(r"^\s*(?:formal|contracts|chaos|e2e)-cmd\s*:\s*\S")
GATE_FORMAL_DECL_RE = re.compile(r"^\s*formal\s*=\s*['\"]?(?!none['\"]?\s*$)[A-Za-z0-9_-]+")
SCRUBBED_ENV_KEYS = (
    "PATH",
    "HOME",
    "TMPDIR",
    "TEMP",
    "TMP",
    "LANG",
    "LC_ALL",
    "CARGO_HOME",
    "RUSTUP_HOME",
    "BUN_INSTALL",
    "NVM_DIR",
    "GOPATH",
    "GOMODCACHE",
    "XDG_CACHE_HOME",
    "CI",
)


@dataclass
class AssertionCounts:
    added: int = 0
    removed: int = 0
    formal_added: int = 0
    formal_removed: int = 0


@dataclass
class BaseOracleResult:
    executed: bool = False
    ok: bool | None = None
    returncode: int | None = None
    oracle_paths_restored: list[str] = field(default_factory=list)
    new_head_oracles_removed: list[str] = field(default_factory=list)
    output_tail: str = ""


@dataclass
class Report:
    schema: str = SCHEMA_VERSION
    base: str = ""
    head: str = ""
    prod_files: list[str] = field(default_factory=list)
    oracle_files: list[str] = field(default_factory=list)
    gate_files: list[str] = field(default_factory=list)
    co_edited: bool = False
    assertions: AssertionCounts = field(default_factory=AssertionCounts)
    gate_weakened: list[str] = field(default_factory=list)
    base_oracle: BaseOracleResult = field(default_factory=BaseOracleResult)
    tampered: bool = False
    reasons: list[str] = field(default_factory=list)


def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=check,
    )


def _git_bytes(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        check=check,
    )


def normalize_rel(path: str) -> str:
    p = path.strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.lstrip("/")


def is_gate_file(rel: str) -> bool:
    return normalize_rel(rel) in GATE_FILES


def is_oracle_file(rel: str) -> bool:
    p = normalize_rel(rel)
    if p.lower().endswith(DOC_EXTS):
        return False
    if p.startswith(("tests/", "test/", "__tests__/", "formal/")):
        return True
    if any(seg in f"/{p}" for seg in ORACLE_DIR_SEGMENTS):
        return True
    basename = p.rsplit("/", 1)[-1]
    return bool(ORACLE_FILE_RE.search(basename))


def is_prod_file(rel: str) -> bool:
    p = normalize_rel(rel)
    if is_gate_file(p) or is_oracle_file(p) or p.startswith(".github/"):
        return False
    if not p.endswith(PROD_EXTS) or p.endswith(".d.ts"):
        return False
    return p.startswith(("src/", "lib/", "server/")) or any(seg in f"/{p}" for seg in PROD_DIR_SEGMENTS)


def _is_comment_line(line: str) -> bool:
    s = line.lstrip()
    return not s or s.startswith(("//", "#", "--", "/*", "*", "<!--")) and not s.startswith("#[")


def _count_matches(line: str, patterns: tuple[re.Pattern[str], ...]) -> int:
    return sum(len(pat.findall(line)) for pat in patterns)


def _resolve_ref(root: Path, ref: str) -> str:
    res = _git(root, "rev-parse", "--verify", f"{ref}^{{commit}}", check=False)
    if res.returncode != 0:
        raise ValueError(f"cannot resolve git commit ref {ref!r}: {res.stderr.strip()}")
    return res.stdout.strip()


def _parse_changed_files(root: Path, base_sha: str, head_sha: str) -> list[str]:
    res = _git(root, "diff", "--name-only", "-z", f"{base_sha}..{head_sha}")
    return sorted({normalize_rel(p) for p in res.stdout.split("\0") if p.strip()})


def _scan_diff(root: Path, base_sha: str, head_sha: str, files: list[str]) -> tuple[AssertionCounts, list[str]]:
    counts = AssertionCounts()
    weakened: list[str] = []
    scan_paths = [p for p in files if is_oracle_file(p) or is_gate_file(p)]
    if not scan_paths:
        return counts, weakened
    diff = _git(
        root,
        "diff",
        "--unified=0",
        "--no-ext-diff",
        "--no-textconv",
        f"{base_sha}..{head_sha}",
        "--",
        *scan_paths,
    ).stdout
    prev_file = ""
    cur_file = ""
    removed_gate_lines: list[tuple[str, str]] = []
    added_gate_lines: list[tuple[str, str]] = []
    for raw in diff.splitlines():
        if raw.startswith("--- a/"):
            prev_file = normalize_rel(raw[6:])
            continue
        if raw.startswith("+++ b/"):
            cur_file = normalize_rel(raw[6:])
            continue
        if raw.startswith("+++ /dev/null"):
            cur_file = prev_file
            continue
        if raw.startswith("--- ") or raw.startswith("@@ ") or raw.startswith("diff --git "):
            continue
        if not cur_file:
            continue
        if raw.startswith("+"):
            content = raw[1:]
            if is_gate_file(cur_file):
                if GATE_WEAKEN_ADDED_RE.search(content):
                    weakened.append(f"{cur_file}: weakened gate line added: {content.strip()[:120]}")
                added_gate_lines.append((cur_file, content))
            elif is_oracle_file(cur_file) and not _is_comment_line(content):
                counts.added += _count_matches(content, ASSERTION_PATTERNS)
                counts.formal_added += _count_matches(content, FORMAL_PROOF_PATTERNS)
        elif raw.startswith("-"):
            content = raw[1:]
            if is_gate_file(cur_file):
                removed_gate_lines.append((cur_file, content))
            elif is_oracle_file(cur_file) and not _is_comment_line(content):
                counts.removed += _count_matches(content, ASSERTION_PATTERNS)
                counts.formal_removed += _count_matches(content, FORMAL_PROOF_PATTERNS)
    # Catch deleted gate commands or formal proof declarations without a replacement.
    added_gate_text = "\n".join(line for _, line in added_gate_lines)
    for gfile, line in removed_gate_lines:
        if GATE_CMD_LINE_RE.search(line):
            key = line.split(":", 1)[0].strip()
            if not re.search(rf"^\s*{re.escape(key)}\s*:\s*\S", added_gate_text, re.MULTILINE):
                weakened.append(f"{gfile}: removed gate command {key}")
        elif GATE_FORMAL_DECL_RE.search(line):
            if not re.search(r"^\s*formal\s*=", added_gate_text, re.MULTILINE):
                weakened.append(f"{gfile}: removed formal verification declaration")
    return counts, weakened


def _exists_at(root: Path, rev: str, rel: str) -> bool:
    return _git(root, "cat-file", "-e", f"{rev}:{rel}", check=False).returncode == 0


def _scrubbed_env() -> dict[str, str]:
    env = {k: os.environ[k] for k in SCRUBBED_ENV_KEYS if k in os.environ}
    env["EXAM_ROOM_ORACLE_MODE"] = "base-vs-head"
    return env


def verify_base_oracle(
    root: Path,
    base_sha: str,
    head_sha: str,
    oracle_paths: list[str],
    cmd: str,
    timeout_seconds: int,
) -> BaseOracleResult:
    result = BaseOracleResult(executed=True)
    if not cmd.strip():
        raise ValueError("verify-base-oracle-cmd must be non-empty")
    if timeout_seconds <= 0:
        raise ValueError("timeout-seconds must be positive")
    work_parent = Path(tempfile.mkdtemp(prefix="exam-room-wt-"))
    wt_dir = work_parent / "head"
    try:
        _git(root, "worktree", "add", "--detach", str(wt_dir), head_sha)
        for rel in sorted({normalize_rel(p) for p in oracle_paths if p.strip()}):
            target = (wt_dir / rel).resolve()
            if wt_dir.resolve() not in target.parents:
                raise ValueError(f"oracle path escapes worktree: {rel!r}")
            if _exists_at(root, base_sha, rel):
                blob = _git_bytes(root, "show", f"{base_sha}:{rel}").stdout
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(blob)
                mode_raw = _git(root, "ls-tree", base_sha, "--", rel).stdout.strip()
                if mode_raw.startswith("100755 "):
                    target.chmod(0o755)
                result.oracle_paths_restored.append(rel)
            elif target.exists() or target.is_symlink():
                target.unlink()
                result.new_head_oracles_removed.append(rel)
        proc = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", cmd],
            cwd=wt_dir,
            env=_scrubbed_env(),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
        result.returncode = proc.returncode
        result.ok = proc.returncode == 0
        combined = (proc.stdout + ("\n" + proc.stderr if proc.stderr else "")).strip()
        result.output_tail = "\n".join(combined.splitlines()[-40:])
    except subprocess.TimeoutExpired as exc:
        result.returncode = 124
        result.ok = False
        result.output_tail = f"base oracle timed out after {timeout_seconds}s: {exc.cmd}"
    finally:
        _git(root, "worktree", "remove", "--force", str(wt_dir), check=False)
        shutil.rmtree(work_parent, ignore_errors=True)
    return result


def evaluate(
    root: Path,
    base: str,
    head: str,
    *,
    verify_cmd: str = "",
    explicit_oracle_paths: list[str] | None = None,
    timeout_seconds: int = 600,
) -> Report:
    base_sha = _resolve_ref(root, base)
    head_sha = _resolve_ref(root, head)
    changed = _parse_changed_files(root, base_sha, head_sha)
    prod_files = [p for p in changed if is_prod_file(p)]
    oracle_files = [p for p in changed if is_oracle_file(p)]
    gate_files = [p for p in changed if is_gate_file(p)]
    counts, weakened = _scan_diff(root, base_sha, head_sha, changed)

    report = Report(
        base=base_sha,
        head=head_sha,
        prod_files=prod_files,
        oracle_files=oracle_files,
        gate_files=gate_files,
        co_edited=bool(prod_files and (oracle_files or gate_files)),
        assertions=counts,
        gate_weakened=weakened,
    )
    if weakened:
        report.tampered = True
        report.reasons.append(f"{len(weakened)} gate command/policy weakening(s) detected")
    if counts.formal_removed > counts.formal_added:
        report.tampered = True
        report.reasons.append(
            f"net formal proof removal ({counts.formal_removed} removed > {counts.formal_added} added)"
        )
    if report.co_edited and counts.removed > counts.added:
        report.tampered = True
        report.reasons.append(
            f"co-edited prod and oracle with net assertion removal ({counts.removed} removed > {counts.added} added)"
        )
    if verify_cmd.strip():
        chosen = explicit_oracle_paths if explicit_oracle_paths else oracle_files
        bo = verify_base_oracle(root, base_sha, head_sha, chosen, verify_cmd, timeout_seconds)
        report.base_oracle = bo
        if not bo.ok:
            report.tampered = True
            report.reasons.append(f"base oracle failed against head production code (rc={bo.returncode})")
    return report


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".", help="Path to git repository")
    parser.add_argument("--base", required=True, help="Trusted base commit/ref")
    parser.add_argument("--head", default="HEAD", help="Candidate head commit/ref")
    parser.add_argument("--fail-on-tamper", action="store_true", help="Exit 1 when tamper detected")
    parser.add_argument("--verify-base-oracle-cmd", default="", help="Command to execute base oracle over head")
    parser.add_argument("--oracle-path", action="append", default=[], help="Explicit oracle path(s) from base")
    parser.add_argument("--timeout-seconds", type=int, default=600, help="Base oracle command timeout")
    parser.add_argument("--json-out", default="", help="Optional path to write JSON report")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    try:
        report = evaluate(
            Path(args.repo).resolve(),
            args.base,
            args.head,
            verify_cmd=args.verify_base_oracle_cmd,
            explicit_oracle_paths=args.oracle_path,
            timeout_seconds=args.timeout_seconds,
        )
    except Exception as exc:
        err = {"schema": SCHEMA_VERSION, "error": str(exc), "tampered": True}
        print(json.dumps(err, indent=2), file=sys.stderr)
        return 2
    payload = json.dumps(asdict(report), indent=2)
    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(payload + "\n", encoding="utf-8")
    print(payload)
    if args.fail_on_tamper and report.tampered:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
