"""Deep lexical scanners for the Universal 5-Gate Proof-Grade CI Standard.

Reuses migration_guard's PostgreSQL lexer for SQL role/grant graphs, uses a
nested-comment/raw-string-aware Rust attribute scanner for #[ignore], and uses
a string-interpolation/prime-aware Lean 4 lexer for proof-cheat detection.
"""
from __future__ import annotations

from collections import defaultdict
import importlib.util
from pathlib import Path, PurePosixPath
import re

_MIGRATION_GUARD_PATH = Path(__file__).resolve().parents[1] / "migration-guard/migration_guard.py"
_mg_spec = importlib.util.spec_from_file_location("ci_std_migration_guard", _MIGRATION_GUARD_PATH)
_MG = importlib.util.module_from_spec(_mg_spec)
_mg_spec.loader.exec_module(_MG)
_ANTI_CHEAT_PATH = Path(__file__).resolve().parent / "anti_cheat_gate.py"
_ac_spec = importlib.util.spec_from_file_location("ci_std_anti_cheat_gate", _ANTI_CHEAT_PATH)
_ACG = importlib.util.module_from_spec(_ac_spec)
_ac_spec.loader.exec_module(_ACG)

RULE_LEAN = "ci-standard-lean-no-sorry-or-axiom"
RULE_RLS_ROLE = "ci-standard-no-combined-rls-role"
RULE_IGNORE = "ci-standard-no-unregistered-ignore"

_ROLE_PRIV_KEYWORDS = frozenset({"superuser", "bypassrls"})
_SEPARATE_ROLE_RE = re.compile(r"_(?:app|xt|migrator)$", re.I)
_URL_SCHEME_RE = re.compile(r"\b([A-Za-z0-9_]*URL)\s*[:=]\s*['\"]?postgres(?:ql)?://([A-Za-z0-9_.-]+)[:@]", re.I)
_SUPERUSER_LOGINS = frozenset({"postgres", "fixture", "admin", "root"})
_SQL_SNIPPET_RE = re.compile(r"(?is)\b(?:CREATE|ALTER)\s+ROLE\b[^;\"']*(?:;|$|[\"\'])|\bGRANT\b[^;\"']*\bTO\b[^;\"']*(?:;|$|[\"\'])")
_SHELL_VAR_QUOTE_RE = re.compile(r'\\"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?\\"|\\"([A-Za-z_][A-Za-z0-9_]*)\\"|"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?"')
_SQL_PASSWORD_LITERAL_RE = re.compile(r"(?i)\bPASSWORD\s+'[^']*'")
_RUST_IGNORE_RE = re.compile(r"(?<![A-Za-z0-9_])ignore(?![A-Za-z0-9_])")
_RUST_FN_RE = re.compile(r"\bfn\s+([A-Za-z_][A-Za-z0-9_]*)\s*[<(]")
_LEAN_BAD_RE = re.compile(
    r"\b(?:sorry|admit|axiom|unsafe|implemented_by|extern|partial|native_decide|sorryAx|"
    r"Lean\.ofReduceBool|Lean\.trustCompiler|elab|elab_rules|macro|macro_rules|"
    r"syntax|run_cmd|run_meta|run_elab|initialize|builtin_initialize|logInfo|logWarning|opaque)\b"
    r"|\bset_option\b(?!\s+autoImplicit\s+false\b)|@\[\s*csimp\b|#eval\b|\b(?:import|open)\s+Lean\b"
)
_AXIOM_LINE_RE = re.compile(r"^'([^']+)'\s+(depends on axioms:\s*\[([^\]]*)\]|does not depend on any axioms)\s*$")
_CONFIG_URL_EXTS = frozenset({".sh", ".sql", ".rs", ".py", ".ts", ".tsx", ".js", ".mjs", ".cjs", ".toml", ".yml", ".yaml"})


def _row(path: str, rule: str, reason: str, line: int = 1) -> dict:
    return {"path": path, "line": line, "rule": rule, "reason": reason}


def _is_ident_char(ch: str) -> bool:
    return ch.isalnum() or ch in ("_", "'")


def strip_lean_comments_and_strings(text: str) -> str:
    """Lex Lean 4 keeping interpolated `{...}` expressions scannable and comments as spaces."""
    out: list[str] = []
    i, n = 0, len(text)
    block_depth = 0
    interp_stack: list[int] = []  # brace depth for active interpolated string
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if block_depth:
            if ch == "/" and nxt == "-":
                block_depth += 1; out.append("  "); i += 2
            elif ch == "-" and nxt == "/":
                block_depth -= 1; out.append("  "); i += 2
            else:
                out.append("\n" if ch == "\n" else " "); i += 1
        elif ch == "-" and nxt == "-":
            while i < n and text[i] != "\n":
                out.append(" "); i += 1
        elif ch == "/" and nxt == "-":
            block_depth = 1; out.append("  "); i += 2
        elif ch == "s" and nxt == "!" and i + 2 < n and text[i + 2] == '"':
            out.append("   "); i += 3; i = _consume_lean_string(text, i, out, interpolated=True, interp_stack=interp_stack)
        elif ch in ("m", "f") and nxt == "!" and i + 2 < n and text[i + 2] == '"':
            out.append("   "); i += 3; i = _consume_lean_string(text, i, out, interpolated=True, interp_stack=interp_stack)
        elif ch == '"':
            out.append(" "); i += 1; i = _consume_lean_string(text, i, out, interpolated=False, interp_stack=interp_stack)
        elif ch == "{":
            if interp_stack:
                interp_stack[-1] += 1
            out.append(ch); i += 1
        elif ch == "}" and interp_stack:
            interp_stack[-1] -= 1
            out.append(" "); i += 1
            if interp_stack[-1] == 0:
                interp_stack.pop()
                i = _consume_lean_string(text, i, out, interpolated=True, interp_stack=interp_stack)
        elif ch == "'" and (i == 0 or not _is_ident_char(text[i - 1])):
            if i + 1 < n and text[i + 1] == "\\" and i + 3 < n and text[i + 3] == "'":
                out.append("    "); i += 4
            elif i + 2 < n and text[i + 2] == "'":
                out.append("   "); i += 3
            else:
                out.append(ch); i += 1
        else:
            out.append(ch); i += 1
    return "".join(out)


def _consume_lean_string(text: str, i: int, out: list[str], *, interpolated: bool, interp_stack: list[int]) -> int:
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            out.append("\n" if text[i + 1] == "\n" else "  "); i += 2
        elif interpolated and ch == "{":
            out.append(" "); interp_stack.append(1); return i + 1
        elif ch == '"':
            out.append(" "); return i + 1
        else:
            out.append("\n" if ch == "\n" else " "); i += 1
    return i


def scan_lean(path: str, text: str, added_lines: set[int] | None) -> list[dict]:
    cleaned = strip_lean_comments_and_strings(text)
    hits: list[dict] = []
    for lineno, line in enumerate(cleaned.splitlines(), 1):
        if added_lines is not None and lineno not in added_lines:
            continue
        for m in _LEAN_BAD_RE.finditer(line):
            hits.append(_row(path, RULE_LEAN, f"Disallowed Lean 4 proof token '{m.group(0)}' (0 sorry, standard axioms only).", lineno))
    return hits


def audit_lean_axioms(text: str, declared_theorems: set[str], allowed: frozenset[str]) -> list[str]:
    if not declared_theorems:
        return ["non-empty --theorems list is required for Lean axiom auditing"]
    errors, seen = [], set()
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or ("depends on" not in line and "does not depend" not in line):
            continue
        m = _AXIOM_LINE_RE.match(line)
        if not m:
            errors.append(f"line {lineno}: unparseable axiom report: {line}"); continue
        thm, raw_axioms = m.group(1), m.group(3)
        if thm in seen:
            errors.append(f"line {lineno}: duplicate axiom report for theorem '{thm}'")
        seen.add(thm)
        if raw_axioms is not None:
            bad = sorted({t.strip() for t in raw_axioms.split(",") if t.strip()} - allowed)
            if bad:
                errors.append(f"theorem '{thm}' uses disallowed axioms: {', '.join(bad)}")
    if missing := sorted(declared_theorems - seen):
        errors.append(f"missing axiom audit for declared theorem(s): {', '.join(missing)}")
    if extra := sorted(seen - declared_theorems):
        errors.append(f"unexpected axiom audit entries: {', '.join(extra)}")
    return errors


def _strip_sql_role_name(tok) -> str:
    return tok.value.strip('"').lower()


def _extract_sql_role_statements(path: str, text: str) -> str:
    suffix = PurePosixPath(path).suffix.lower()
    if suffix == ".sql":
        return text
    # Strip comment lines and unescape shell-quoted SQL while preserving exact line numbers.
    kept: list[str] = []
    for raw in text.splitlines():
        s = raw.lstrip()
        is_cmt = (suffix in {".sh", ".py"} and s.startswith("#")) or (
            suffix in {".rs", ".ts", ".tsx", ".js", ".mjs", ".cjs"} and s.startswith(("//", "/*", "*"))
        )
        kept.append("" if is_cmt else _SQL_PASSWORD_LITERAL_RE.sub(" ", _SHELL_VAR_QUOTE_RE.sub(lambda m: m.group(1) or m.group(2) or m.group(3), raw)).replace('\\"', '"').replace("\\'", "'"))
    joined = "\n".join(kept)
    out = ["\n" if ch == "\n" else " " for ch in joined]
    for m in _SQL_SNIPPET_RE.finditer(joined):
        s_idx, e_idx = m.start(), m.end()
        frag = m.group(0).rstrip("\"'")
        for offset, ch in enumerate(frag):
            out[s_idx + offset] = ch
        if not frag.rstrip().endswith(";"):
            pos = s_idx + len(frag)
            if pos < len(out) and out[pos] != "\n":
                out[pos] = ";"
            elif pos > s_idx and out[pos - 1] == " ":
                out[pos - 1] = ";"
            elif pos > s_idx:
                out[pos - 1] = out[pos - 1] + ";"
    return "".join(out)


def _check_role_graph(path: str, edges: dict[str, set[str]], edge_lines: dict[tuple[str, str], set[int]],
                      added_lines: set[int] | None) -> list[dict]:
    hits: list[dict] = []
    for member in sorted(edges):
        visited, stack, seen_edges = set(), [(member, r) for r in edges[member]], set()
        contrib_lines: set[int] = set()
        while stack:
            src, dst = stack.pop()
            if (src, dst) in seen_edges:
                continue
            seen_edges.add((src, dst))
            contrib_lines.update(edge_lines.get((src, dst), ()))
            if dst in visited:
                continue
            visited.add(dst)
            for nxt in edges.get(dst, ()):
                stack.append((dst, nxt))
        if added_lines is not None and not (contrib_lines & added_lines):
            continue
        lineno = max(contrib_lines & added_lines) if (added_lines is not None and contrib_lines & added_lines) else max(contrib_lines or {1})
        app_roles = sorted(r for r in visited if r.endswith("_app"))
        xt_roles = sorted(r for r in visited if r.endswith("_xt"))
        mig_roles = sorted(r for r in visited if r.endswith("_migrator"))
        if app_roles and xt_roles:
            hits.append(_row(path, RULE_RLS_ROLE, f"Role '{member}' inherits combined RLS roles ({', '.join(app_roles + xt_roles)}); keep *_app, *_xt, and *_migrator strictly separate.", lineno))
        elif mig_roles and (app_roles or xt_roles):
            hits.append(_row(path, RULE_RLS_ROLE, f"Role '{member}' mixes migrator and runtime RLS roles ({', '.join(mig_roles + app_roles + xt_roles)}).", lineno))
    return hits


def scan_rls_and_urls(path: str, text: str, added_lines: set[int] | None, *, exempt_fixture_bootstrap: bool = False) -> list[dict]:
    hits: list[dict] = _ACG.scan_file(path, text, added_lines) if added_lines is not None else []
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in _CONFIG_URL_EXTS and not exempt_fixture_bootstrap:
        for lineno, raw in enumerate(text.splitlines(), 1):
            if added_lines is not None and lineno not in added_lines:
                continue
            s = raw.lstrip()
            if (suffix in {".sh", ".py", ".toml", ".yml", ".yaml"} and s.startswith("#")) or (suffix == ".sql" and s.startswith("--")) or s.startswith(("//", "/*", "*")):
                continue
            for m in _URL_SCHEME_RE.finditer(raw):
                var, user = m.group(1).upper(), m.group(2).lower()
                if user in _SUPERUSER_LOGINS and not any(k in var for k in ("SUPER", "ADMIN", "BOOTSTRAP")):
                    hits.append(_row(path, RULE_RLS_ROLE, f"{var} uses privileged login '{user}'; bind contract/runtime tests strictly to NOSUPERUSER NOBYPASSRLS *_app/*_xt/*_migrator logins.", lineno))
    if suffix not in {".sql", ".sh", ".rs", ".py", ".ts", ".tsx", ".js", ".mjs", ".cjs"}:
        return hits
    sql = _extract_sql_role_statements(path, text)
    if not sql.strip():
        return hits
    try:
        tokens, _ = _MG.lex(sql, "postgres")
        stmts = _MG.sql_statements(tokens, "postgres")
    except Exception:
        return hits
    edges: dict[str, set[str]] = defaultdict(set)
    edge_lines: dict[tuple[str, str], set[int]] = defaultdict(set)
    for stmt in stmts:
        if not stmt:
            continue
        first = stmt[0].value.lower()
        if first in {"create", "alter"} and len(stmt) >= 3 and stmt[1].value.lower() == "role":
            role_name = _strip_sql_role_name(stmt[2])
            if _SEPARATE_ROLE_RE.search(role_name):
                for tok in stmt[3:]:
                    if tok.kind == "word" and tok.value.lower() in _ROLE_PRIV_KEYWORDS:
                        if added_lines is None or tok.line in added_lines:
                            hits.append(_row(path, RULE_RLS_ROLE, f"Role '{role_name}' must stay NOSUPERUSER NOBYPASSRLS (found {tok.value.upper()}).", tok.line))
            for idx in range(3, len(stmt) - 1):
                if stmt[idx].kind == "word" and stmt[idx].value.lower() == "in" and stmt[idx + 1].value.lower() == "role":
                    for target in stmt[idx + 2:]:
                        if target.value == ",":
                            continue
                        if target.kind == "word" and target.value.lower() in {"password", "login", "nologin", "nosuperuser", "nobypassrls", "superuser", "bypassrls", "noinherit", "inherit", "createdb", "nocreatedb", "createrole", "nocreaterole", "connection", "valid", "admin", "role"}:
                            break
                        if target.kind in {"word", "ident"}:
                            tname = _strip_sql_role_name(target)
                            edges[role_name].add(tname)
                            edge_lines[(role_name, tname)].add(target.line)
                    break
        elif first == "grant":
            to_idx = next((i for i, t in enumerate(stmt) if t.kind == "word" and t.value.lower() == "to"), None)
            if to_idx is None:
                continue
            # Object privilege grants (`GRANT SELECT ON tbl TO role`) are NOT role membership.
            if any(t.kind == "word" and t.value.lower() == "on" for t in stmt[1:to_idx]):
                continue
            granted = [_strip_sql_role_name(t) for t in stmt[1:to_idx] if t.kind in {"word", "ident"}]
            grantees: list[str] = []
            for t in stmt[to_idx + 1:]:
                if t.kind == "word" and t.value.lower() in {"with", "granted"}:
                    break
                if t.kind in {"word", "ident"}:
                    grantees.append(_strip_sql_role_name(t))
            for g in grantees:
                for r in granted:
                    edges[g].add(r)
                    edge_lines[(g, r)].add(stmt[to_idx].line)
    hits.extend(_check_role_graph(path, edges, edge_lines, added_lines))
    return hits


def strip_rust_comments_and_strings(text: str) -> str:
    """Replace Rust comments and string literals (incl. raw r#\"...\"#) with spaces preserving lines."""
    out: list[str] = []
    i, n = 0, len(text)
    block = 0
    while i < n:
        ch, nxt = text[i], (text[i + 1] if i + 1 < n else "")
        if block:
            if ch == "/" and nxt == "*":
                block += 1; out.append("  "); i += 2
            elif ch == "*" and nxt == "/":
                block -= 1; out.append("  "); i += 2
            else:
                out.append("\n" if ch == "\n" else " "); i += 1
        elif ch == "/" and nxt == "/":
            while i < n and text[i] != "\n":
                out.append(" "); i += 1
        elif ch == "/" and nxt == "*":
            block = 1; out.append("  "); i += 2
        elif (ch == "r" or (ch == "b" and nxt == "r")) and (i == 0 or not text[i - 1].isalnum()):
            j = i + (2 if ch == "b" else 1)
            hashes = 0
            while j < n and text[j] == "#":
                hashes += 1; j += 1
            if j < n and text[j] == '"':
                close = '"' + ("#" * hashes)
                end = text.find(close, j + 1)
                stop = n if end == -1 else end + len(close)
                out.append("".join("\n" if c == "\n" else " " for c in text[i:stop])); i = stop
            else:
                out.append(ch); i += 1
        elif ((ch == "'" or (ch == "b" and nxt == "'")) and (i == 0 or not text[i - 1].isalnum())):
            # Consume Rust char/byte literals (`'x'`, `b'"'`, `'\n'`, `'\u{...}'`) without eating lifetimes (`'a`).
            q = i + (1 if ch == "b" else 0)
            end_q = -1
            if q + 2 < n and text[q + 1] != "\\" and text[q + 2] == "'":
                end_q = q + 3
            elif q + 3 < n and text[q + 1] == "\\":
                if text[q + 2] == "u" and q + 4 < n and text[q + 3] == "{":
                    close_b = text.find("}", q + 4)
                    if close_b != -1 and close_b + 1 < n and text[close_b + 1] == "'":
                        end_q = close_b + 2
                elif text[q + 2] == "x" and q + 5 < n and text[q + 5] == "'":
                    end_q = q + 6
                elif text[q + 3] == "'":
                    end_q = q + 4
            if end_q != -1:
                out.append(" " * (end_q - i)); i = end_q
            else:
                out.append(ch); i += 1
        elif ch == '"':
            out.append(" "); i += 1
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n:
                    out.append("\n" if text[i + 1] == "\n" else "  "); i += 2
                else:
                    out.append("\n" if text[i] == "\n" else " "); i += 1
            if i < n:
                out.append(" "); i += 1
        else:
            out.append(ch); i += 1
    return "".join(out)


def scan_rust_ignores(path: str, text: str, added_lines: set[int] | None,
                      ignore_reg: dict[tuple[str, str], dict], registry_path: str) -> list[dict]:
    cleaned = strip_rust_comments_and_strings(text)
    hits: list[dict] = []
    i, n = 0, len(cleaned)
    lineno = 1
    while i < n:
        if cleaned[i] == "\n":
            lineno += 1; i += 1; continue
        if cleaned[i] == "#" and i + 1 < n and cleaned[i + 1] == "[":
            start_line = lineno
            depth, j = 1, i + 2
            end_line = lineno
            while j < n and depth > 0:
                if cleaned[j] == "\n":
                    end_line += 1
                elif cleaned[j] == "[":
                    depth += 1
                elif cleaned[j] == "]":
                    depth -= 1
                j += 1
            body = cleaned[i + 2:j - 1]
            if (added_lines is None or any(l in added_lines for l in range(start_line, end_line + 1))) and _RUST_IGNORE_RE.search(body):
                m = _RUST_FN_RE.search(cleaned[j:j + 600])
                fn_name = m.group(1) if m else ""
                if (path, fn_name) not in ignore_reg:
                    label = f"{path}::{fn_name}" if fn_name else path
                    hits.append(_row(path, RULE_IGNORE, f"Unregistered #[ignore] test '{label}'; run it in CI, delete it, or register with TTL in {registry_path}.", start_line))
            lineno = end_line; i = j; continue
        i += 1
    return hits
