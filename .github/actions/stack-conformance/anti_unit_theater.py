"""Anti-traditional-unit-test-theater gate (90/10 Law, diff/net-new mode).

Enforces three deterministic mechanical ratchets on pull-request diffs
(`base..head`) without breaking inherited legacy suites:

1. `anti-unit-theater-no-new-mock-test` (F6): blocks net-new mock-heavy test
   files outside explicit RFC/vendor wire-replay contract paths unless the PR
   deletes at least as many legacy mock test files.
2. `anti-unit-theater-90-10-ratchet`: blocks net-new files under `tests/unit/`
   or `*.unit.test.*` and net-new snapshot-mirror assertions unless offset by
   same-PR deletions.
3. `anti-unit-theater-trivial-gate-cmd` (F7): blocks added or modified
   `contracts-cmd`, `chaos-cmd`, or `e2e-cmd` inputs in `.github/workflows/ci.yml`
   whose body reduces to a no-op (`echo`, `printf`, `true`, `:`, `exit 0`).
"""
from __future__ import annotations

import io
import posixpath
import re
import shlex
import tokenize

try:
    import yaml
except ModuleNotFoundError:  # Fallback parser handles flat/block workflow inputs.
    yaml = None

RULE_MOCK_TEST = "anti-unit-theater-no-new-mock-test"
RULE_UNIT_BLOAT = "anti-unit-theater-90-10-ratchet"
RULE_TRIVIAL_GATE = "anti-unit-theater-trivial-gate-cmd"

_TEST_EXTS = frozenset({".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".py", ".rs"})
_JS_EXTS = frozenset({".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts"})
_EXCLUDED_DIRS = frozenset({".github", "docs", "fixtures", "__fixtures__", "testdata", "vendor", "node_modules"})
_TEST_DIRS = frozenset({"test", "tests", "__tests__", "spec"})
_CONTRACT_DIRS = frozenset({"contracts", "fixtures", "__fixtures__", "golden", "wire_replay", "wire-replay", "rfc"})
_TEST_FILE_RE = re.compile(r"(?:^test_|[._-](?:test|spec|tests)\.[^.]+$|^(?:test|tests)\.[^.]+$)", re.I)
_UNIT_FILE_RE = re.compile(r"(?:\.unit\.(?:test|spec)\.[cm]?[jt]sx?$|^test_.*\.unit\.py$|\.unit\.rs$)", re.I)
_CONTRACT_NAME_RE = re.compile(r"(?:^|[_/.-])(?:contract|contracts|conformance|rfc|golden|wire)[._-]", re.I)

_JS_MOCK_RE = re.compile(r"\b(?:vi|jest)\s*\.\s*mock\s*\(|\bmock\s*\.\s*module\s*\(|\bsinon\s*\.\s*(?:stub|mock)\s*\(")
_PY_MOCK_RE = re.compile(
    r"\bunittest\s*\.\s*mock\s*\.\s*patch\b"
    r"|\bfrom\s+unittest\.mock\s+import\b[^\n#]*\b(?:patch|MagicMock|AsyncMock)\b"
    r"|\b(?:MagicMock|AsyncMock)\s*\("
    r"|@\s*(?:mock\.)?patch(?:\.object)?\s*\("
)
_RS_MOCK_RE = re.compile(r"\bmockall\s*::\s*(?:automock|mock!)|\b#\[\s*(?:mockall\s*::\s*)?automock\b")

_JS_SNAPSHOT_RE = re.compile(r"\.\s*toMatch(?:Inline)?Snapshot\s*\(")
_PY_SNAPSHOT_RE = re.compile(r"\b(?:assert_match_snapshot|snapshot\.assert_match)\s*\(")
_RS_SNAPSHOT_RE = re.compile(r"\binsta\s*::\s*assert_(?:yaml_|json_|debug_|binary_)?snapshot!\s*\(")

_GATE_KEYS = ("contracts-cmd", "chaos-cmd", "e2e-cmd")
_TRIVIAL_COMMANDS = frozenset({"true", "/bin/true", "/usr/bin/true", ":", "echo", "printf", "pass", "noop"})
_SET_PREAMBLE_RE = re.compile(r"^set\s+-[A-Za-z-]+(?:\s+pipefail)?$")
_KEY_LINE_RE = re.compile(r"^(\s*)(contracts-cmd|chaos-cmd|e2e-cmd)\s*:\s*(.*)$")
_WORKFLOW_CI_PATH = ".github/workflows/ci.yml"


def _row(path: str, line: int, rule: str, reason: str) -> dict:
    return {"path": path, "line": line, "rule": rule, "reason": reason}


def is_test_file(path: str) -> bool:
    norm = path.lower().replace("\\", "/")
    parts = norm.split("/")
    *dirs, name = parts
    if _EXCLUDED_DIRS.intersection(dirs):
        return False
    suffix = posixpath.splitext(name)[1]
    if suffix not in _TEST_EXTS:
        return False
    if _TEST_FILE_RE.search(name):
        return True
    return bool(_TEST_DIRS.intersection(dirs)) and suffix != ".rs" or (
        suffix == ".rs" and "tests" in dirs
    )


def is_wire_replay_or_contract_path(path: str) -> bool:
    norm = path.lower().replace("\\", "/")
    parts = norm.split("/")
    *dirs, name = parts
    if _CONTRACT_DIRS.intersection(dirs):
        return True
    return bool(_CONTRACT_NAME_RE.search(name))


def is_unit_bloat_path(path: str) -> bool:
    if not is_test_file(path):
        return False
    norm = path.lower().replace("\\", "/")
    parts = norm.split("/")
    *dirs, name = parts
    if _UNIT_FILE_RE.search(name):
        return True
    return "unit" in dirs and bool(_TEST_DIRS.intersection(dirs))


def _strip_python_code(text: str) -> str:
    """Keep Python tokens and line structure, blanking string literals and comments."""
    lines = [list(line) for line in text.splitlines()]
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type not in (tokenize.STRING, tokenize.COMMENT):
                continue
            (sr, sc), (er, ec) = tok.start, tok.end
            for row in range(sr, er + 1):
                if row - 1 >= len(lines):
                    break
                cur = lines[row - 1]
                lo = sc if row == sr else 0
                hi = min(ec if row == er else len(cur), len(cur))
                for col in range(lo, hi):
                    cur[col] = " "
    except (tokenize.TokenError, IndentationError):
        return "\n".join(
            "" if line.lstrip().startswith("#") else line for line in text.splitlines()
        )
    return "\n".join("".join(line) for line in lines)


def _strip_c_style_comments_and_strings(text: str) -> str:
    """Blank //, /*...*/, and simple quoted literals while preserving newlines."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            while i < n and text[i] != "\n":
                out.append(" "); i += 1
        elif ch == "/" and nxt == "*":
            out.append("  "); i += 2
            while i < n:
                if text[i] == "*" and i + 1 < n and text[i + 1] == "/":
                    out.append("  "); i += 2; break
                out.append("\n" if text[i] == "\n" else " "); i += 1
        elif ch in ('"', "'", "`"):
            quote = ch
            out.append(" "); i += 1
            while i < n:
                if text[i] == "\\" and i + 1 < n:
                    out.append("\n" if text[i + 1] == "\n" else "  "); i += 2
                elif text[i] == quote:
                    out.append(" "); i += 1; break
                else:
                    out.append("\n" if text[i] == "\n" else " "); i += 1
        else:
            out.append(ch); i += 1
    return "".join(out)


def _code_view(suffix: str, text: str) -> str:
    if suffix == ".py":
        return _strip_python_code(text)
    if suffix in _JS_EXTS or suffix == ".rs":
        return _strip_c_style_comments_and_strings(text)
    return text


def _mock_pattern(suffix: str) -> re.Pattern[str] | None:
    if suffix in _JS_EXTS:
        return _JS_MOCK_RE
    if suffix == ".py":
        return _PY_MOCK_RE
    if suffix == ".rs":
        return _RS_MOCK_RE
    return None


def _snapshot_pattern(suffix: str) -> re.Pattern[str] | None:
    if suffix in _JS_EXTS:
        return _JS_SNAPSHOT_RE
    if suffix == ".py":
        return _PY_SNAPSHOT_RE
    if suffix == ".rs":
        return _RS_SNAPSHOT_RE
    return None


def _first_match(pattern: re.Pattern[str], suffix: str, text: str) -> int | None:
    for lineno, line in enumerate(_code_view(suffix, text).splitlines(), 1):
        if pattern.search(line):
            return lineno
    return None


def _count_matches(pattern: re.Pattern[str], suffix: str, text: str) -> int:
    return sum(len(pattern.findall(line)) for line in _code_view(suffix, text).splitlines())


def _is_trivial_shell_command(cmd: str) -> bool:
    """True when every non-comment, non-`set` statement is a no-op."""
    saw_real = False
    for raw_line in cmd.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or _SET_PREAMBLE_RE.match(line):
            continue
        # Strip trailing `# comment` outside quotes conservatively via shlex when possible.
        parts = re.split(r"(?:&&|\|\||;)", line)
        for part in parts:
            seg = part.strip()
            if not seg or seg.startswith("#") or _SET_PREAMBLE_RE.match(seg):
                continue
            try:
                tokens = shlex.split(seg, comments=True)
            except ValueError:
                return False
            if not tokens:
                continue
            head = tokens[0]
            if head in _TRIVIAL_COMMANDS:
                continue
            if head == "exit" and len(tokens) == 2 and tokens[1] == "0":
                continue
            saw_real = True
    return not saw_real


def _extract_gate_cmds(text: str) -> list[tuple[str, int, str]]:
    """Extract (key, line_no, command_text) for Gate 3/4/5 inputs in ci.yml."""
    lines = text.splitlines()
    found: list[tuple[str, int, str]] = []
    i = 0
    while i < len(lines):
        m = _KEY_LINE_RE.match(lines[i])
        if not m:
            i += 1
            continue
        indent = len(m.group(1))
        key, rest = m.group(2), m.group(3).strip()
        lineno = i + 1
        if rest and rest[0] in ("|", ">"):
            block: list[str] = []
            j = i + 1
            while j < len(lines):
                nxt = lines[j]
                if nxt.strip() == "":
                    block.append("")
                    j += 1
                    continue
                if len(nxt) - len(nxt.lstrip(" ")) <= indent:
                    break
                block.append(nxt)
                j += 1
            found.append((key, lineno, "\n".join(block)))
            i = j
            continue
        if len(rest) >= 2 and rest[0] == rest[-1] and rest[0] in ('"', "'"):
            value = rest[1:-1]
        else:
            value = rest
        found.append((key, lineno, value))
        i += 1
    if yaml is not None:
        try:
            doc = yaml.safe_load(text)
            if isinstance(doc, dict) and isinstance(doc.get("jobs"), dict):
                parsed: dict[str, list[str]] = {k: [] for k in _GATE_KEYS}
                for job in doc["jobs"].values():
                    if not isinstance(job, dict):
                        continue
                    with_map = job.get("with")
                    if isinstance(with_map, dict):
                        for k in _GATE_KEYS:
                            if isinstance(with_map.get(k), str):
                                parsed[k].append(with_map[k])
                    for step in job.get("steps") or ():
                        sw = step.get("with") if isinstance(step, dict) else None
                        if isinstance(sw, dict):
                            for k in _GATE_KEYS:
                                if isinstance(sw.get(k), str):
                                    parsed[k].append(sw[k])
                # Map line numbers from raw scan when keys match cleanly.
                line_map: dict[tuple[str, str], int] = {}
                for k, ln, val in found:
                    line_map.setdefault((k, val.strip()), ln)
                if any(parsed.values()):
                    result: list[tuple[str, int, str]] = []
                    for k in _GATE_KEYS:
                        for val in parsed[k]:
                            ln = line_map.get((k, val.strip())) or next(
                                (fln for fk, fln, _ in found if fk == k), 1
                            )
                            result.append((k, ln, val))
                    return result
        except yaml.YAMLError:
            pass
    return found


def findings(head, base, changed, regular_paths, skipped) -> list[dict]:
    """Return diff-scoped 90/10 anti-unit-test-theater violations."""
    if base is None or changed is None:
        return []
    before, after = base.entries(), head.entries()
    before_paths = set(regular_paths(before, before))
    after_paths = set(regular_paths(after, after))
    added_paths = sorted(p for p in after_paths - before_paths if not skipped(p))
    deleted_paths = sorted(p for p in before_paths - after_paths if not skipped(p))

    out: list[dict] = []

    # 1. Zero net-new mock-testing-mock test files outside wire-replay/contract paths.
    cand_add_mock = [p for p in added_paths if is_test_file(p) and not is_wire_replay_or_contract_path(p)]
    cand_del_mock = [p for p in deleted_paths if is_test_file(p) and not is_wire_replay_or_contract_path(p)]
    if cand_add_mock:
        head._prefetch(cand_add_mock)
        base._prefetch(cand_del_mock)
        deleted_mock_count = 0
        for p in cand_del_mock:
            pat = _mock_pattern(posixpath.splitext(p.lower())[1])
            if pat is not None and _first_match(pat, posixpath.splitext(p.lower())[1], base.read(p) or "") is not None:
                deleted_mock_count += 1
        added_mock_hits: list[tuple[str, int]] = []
        for p in cand_add_mock:
            suffix = posixpath.splitext(p.lower())[1]
            pat = _mock_pattern(suffix)
            if pat is None:
                continue
            line = _first_match(pat, suffix, head.read(p) or "")
            if line is not None:
                added_mock_hits.append((p, line))
        if len(added_mock_hits) > deleted_mock_count:
            excess = added_mock_hits[deleted_mock_count:]
            for p, line in excess:
                out.append(_row(
                    p,
                    line,
                    RULE_MOCK_TEST,
                    "Net-new mock-framework test file outside tests/contracts/ or fixtures/; "
                    "replace with zero-mock hermetic contracts, property/DST invariants, or "
                    "delete at least as many legacy mock test files in this PR.",
                ))

    # 2a. 90/10 ratchet on net-new tests/unit/ or *.unit.test.* files.
    added_unit = [p for p in added_paths if is_unit_bloat_path(p)]
    deleted_unit = [p for p in deleted_paths if is_unit_bloat_path(p)]
    if len(added_unit) > len(deleted_unit):
        for p in added_unit[len(deleted_unit):]:
            out.append(_row(
                p,
                1,
                RULE_UNIT_BLOAT,
                "Net-new unit-test bloat file (tests/unit/ or *.unit.test.*); "
                "use L1 formal/types, L2 property/mutation, L3 zero-mock contracts, "
                "L4 DST/differential, or L5 cold E2E (or delete legacy unit test files in this PR).",
            ))

    # 2b. 90/10 ratchet on net-new snapshot-mirror assertions.
    snap_changed = [
        p for p in sorted(changed)
        if p in after_paths and is_test_file(p) and not is_wire_replay_or_contract_path(p) and not skipped(p)
    ]
    snap_deleted_files = [
        p for p in deleted_paths if is_test_file(p) and not is_wire_replay_or_contract_path(p)
    ]
    if snap_changed:
        head._prefetch(snap_changed)
        base._prefetch([p for p in snap_changed if p in before_paths] + snap_deleted_files)
        snap_delta = 0
        for p in snap_deleted_files:
            suffix = posixpath.splitext(p.lower())[1]
            pat = _snapshot_pattern(suffix)
            if pat is not None:
                snap_delta -= _count_matches(pat, suffix, base.read(p) or "")
        added_snap_hits: list[tuple[str, int]] = []
        for p in snap_changed:
            if before.get(p) == after.get(p):
                continue
            suffix = posixpath.splitext(p.lower())[1]
            pat = _snapshot_pattern(suffix)
            if pat is None:
                continue
            old_count = _count_matches(pat, suffix, base.read(p) or "") if p in before_paths else 0
            new_text = head.read(p) or ""
            new_count = _count_matches(pat, suffix, new_text)
            if new_count > old_count:
                snap_delta += new_count - old_count
                lines = changed.get(p) or set()
                for lineno, line in enumerate(_code_view(suffix, new_text).splitlines(), 1):
                    if lineno in lines and pat.search(line):
                        added_snap_hits.append((p, lineno))
            else:
                snap_delta += new_count - old_count
        if snap_delta > 0:
            for p, lineno in added_snap_hits[:snap_delta]:
                out.append(_row(
                    p,
                    lineno,
                    RULE_UNIT_BLOAT,
                    "Net-new snapshot-mirror assertion; assert semantic invariants or "
                    "external RFC/wire contracts instead (or remove legacy snapshots in this PR).",
                ))

    # 3. Non-trivial Gate 3/4/5 commands in .github/workflows/ci.yml.
    if _WORKFLOW_CI_PATH in changed and _WORKFLOW_CI_PATH in after_paths:
        head._prefetch([_WORKFLOW_CI_PATH])
        if _WORKFLOW_CI_PATH in before_paths:
            base._prefetch([_WORKFLOW_CI_PATH])
        new_cmds = _extract_gate_cmds(head.read(_WORKFLOW_CI_PATH) or "")
        old_cmds = {
            (k, val.strip())
            for k, _, val in (_extract_gate_cmds(base.read(_WORKFLOW_CI_PATH) or "") if _WORKFLOW_CI_PATH in before_paths else ())
        }
        for key, lineno, val in new_cmds:
            if (key, val.strip()) in old_cmds:
                continue
            if _is_trivial_shell_command(val):
                out.append(_row(
                    _WORKFLOW_CI_PATH,
                    lineno,
                    RULE_TRIVIAL_GATE,
                    f"Gate input '{key}' reduces to a trivial no-op command; "
                    "wire a real executable contract, chaos, or cold E2E command.",
                ))

    return out
