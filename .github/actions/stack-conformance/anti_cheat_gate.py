"""Mechanical anti-cheat gate (F2/F4/F7) for added PR diff lines.

Enforces four fail-closed invariants on added lines (`base..head`) with zero
legacy breakage and zero false positives on comments, docstrings, or ordinary
`#[cfg(test)] mod tests` blocks:
  1. No net-new silent skips in TS/JS or Python tests (`F7`).
  2. No `exec(compile(...))` / `eval(compile(...))` / `ModuleType`+`exec`
     source-string packing theater in test files (`F2`).
  3. No `|| true`, `; true`, `exit 0`, or `--no-verify` bypasses inside
     `.github/workflows/ci.yml` Gate 2/3/4/5 commands (`F2/F7`).
  4. No net-new test-only auth/security/RLS/billing bypasses (`#[cfg(test)]`
     on executable code, `NODE_ENV === 'test'`, `TEST_MODE`, `BYPASS_AUTH`,
     `SKIP_AUTH`, `DISABLE_RLS`) inside production sensitive files (`F2/F4`).
"""
from __future__ import annotations

import ast
from pathlib import PurePosixPath
import re

RULE_SKIP = "anti-cheat-no-silent-skip"
RULE_PACKING = "anti-cheat-no-source-packing"
RULE_GATE_BYPASS = "anti-cheat-no-gate-bypass"
RULE_AUTH_BYPASS = "anti-cheat-no-auth-bypass"

_JS_EXTS = frozenset({".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"})
_SENSITIVE_EXTS = _JS_EXTS | frozenset({".rs", ".py", ".sql"})
_GATE_CMD_KEYS = frozenset({"formal-cmd", "contracts-cmd", "chaos-cmd", "e2e-cmd"})
_TEST_DIRS = frozenset({"test", "tests", "__tests__", "spec", "specs"})
_TEST_FILE_RE = re.compile(r"(?:^test_.*|_test\.py|\.(?:test|spec)\.(?:[cm]?[jt]sx?))$", re.I)
_SENSITIVE_PATH_RE = re.compile(
    r"(?:^|[/._-])(?:auth|authz|rbac|oauth|oidc|jwt|session|security|rls|tenant|"
    r"custody|kms|billing|payment|stripe|money|checkout|webhook|acl|guard|"
    r"middleware|policy)(?:$|[/._-])",
    re.I,
)

# 1. Silent skips (run on comment- & string-stripped code).
_JS_SKIP_RE = re.compile(
    r"(?:^|[^\w$.])(?:it|test|describe|suite|context)\s*\.\s*(?:skip|todo|fixme)\s*\("
    r"|(?:^|[^\w$])(?:xit|xdescribe|xtest)\s*\("
)
_PY_SKIP_RE = re.compile(
    r"^\s*@\s*(?:unittest\.|pytest\.mark\.)?skip(?:If|Unless|if)?\b"
    r"|\bpytest\.skip\s*\("
    r"|\.skipTest\s*\("
)

# 2. Source-string packing / exec-compile theater (Python test files).
_EXEC_COMPILE_PACKED_RE = re.compile(
    r"\b(?:exec|eval)\s*\(\s*compile\s*\(\s*"
    r"(?:[rubfRUBF]*['\"]|[A-Za-z_][\w.]*(?:b64decode|urlsafe_b64decode|b85decode|a85decode|repr|decompress)\s*\()"
)
_MODULE_TYPE_RE = re.compile(r"\b(?:types\.)?ModuleType\s*\(")
_EXEC_CALL_RE = re.compile(r"\bexec\s*\(")
_PACKED_EXEC_RE = re.compile(r"\bexec\s*\(.*\b(?:b64decode|urlsafe_b64decode|b85decode|a85decode|repr|decompress)\s*\(")
_PACKING_CALL_NAMES = frozenset({"b64decode", "urlsafe_b64decode", "b85decode", "a85decode", "repr", "decompress"})
_PASSTHROUGH_CALL_NAMES = frozenset({"dedent", "strip", "lstrip", "rstrip", "encode", "decode"})
_PY_SOURCE_RE = re.compile(r"\b(?:def|class|import|from)\s+[A-Za-z_]\w*")
_PACKING_MSG = "Packed source execution (`exec`/`eval` with packed/literal `compile`, `repr`, `b64decode`, or `decompress`) is forbidden in tests (F2)."

# 3. Gate-command bypasses in .github/workflows/ci.yml.
_GATE_KEY_RE = re.compile(r"^(\s*)(formal-cmd|contracts-cmd|chaos-cmd|e2e-cmd)\s*:\s*(.*)$")
_GATE_BYPASS_RE = re.compile(
    r"\|\|\s*true\b"
    r"|;\s*true\b"
    r"|(?:^|[;&|])\s*exit\s+0\b"
    r"|--no-verify\b"
)

# 4. Production auth/security/RLS/billing bypasses.
_CFG_TEST_RE = re.compile(r"#\s*\[\s*cfg\s*\(\s*(?:not\s*\(\s*test\s*\)|any\s*\([^)]*\btest\b[^)]*\)|test)\s*\)\s*\]")
_MOD_DECL_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?mod\s+")
_NODE_ENV_TEST_RE = re.compile(r"""\bNODE_ENV\s*===?\s*['"]test['"]""")
_BYPASS_FLAG_RE = re.compile(r"\b(?:TEST_MODE|BYPASS_AUTH|SKIP_AUTH|DISABLE_RLS)\b")


def _row(path: str, rule: str, reason: str, line: int) -> dict:
    return {"path": path, "line": line, "rule": rule, "reason": reason}


def _is_test_file(path: str) -> bool:
    p = PurePosixPath(path)
    return bool({part.lower() for part in p.parts[:-1]} & _TEST_DIRS) or bool(_TEST_FILE_RE.search(p.name))


def _is_sensitive_prod_file(path: str) -> bool:
    p = PurePosixPath(path)
    return p.suffix.lower() in _SENSITIVE_EXTS and not _is_test_file(path) and bool(_SENSITIVE_PATH_RE.search(path))


def _strip_comments_and_strings(text: str, *, style: str, keep_strings: bool = False) -> str:
    """Line-preserving lexer replacing comments (and optionally strings) with spaces."""
    out: list[str] = []
    i, n = 0, len(text)
    block = 0
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if block:
            if style == "rust" and ch == "/" and nxt == "*":
                block += 1; out.append("  "); i += 2
            elif ch == "*" and nxt == "/":
                block -= 1; out.append("  "); i += 2
            else:
                out.append("\n" if ch == "\n" else " "); i += 1
        elif style == "py" and ch == "#":
            while i < n and text[i] != "\n":
                out.append(" "); i += 1
        elif style in ("js", "rust") and ch == "/" and nxt == "/":
            while i < n and text[i] != "\n":
                out.append(" "); i += 1
        elif style in ("js", "rust") and ch == "/" and nxt == "*":
            block = 1; out.append("  "); i += 2
        elif style == "sql" and ch == "-" and nxt == "-":
            while i < n and text[i] != "\n":
                out.append(" "); i += 1
        elif style == "py" and text[i:i + 3] in ('"""', "'''"):
            quote = text[i:i + 3]
            end = text.find(quote, i + 3)
            stop = n if end == -1 else end + 3
            seg = text[i:stop]
            out.append(seg if keep_strings else "".join("\n" if c == "\n" else " " for c in seg))
            i = stop
        elif ch in ('"', "'") or (style == "js" and ch == "`"):
            quote = ch
            j = i + 1
            while j < n:
                if text[j] == "\\" and j + 1 < n:
                    j += 2
                elif text[j] == quote:
                    j += 1
                    break
                else:
                    j += 1
            seg = text[i:j]
            out.append(seg if keep_strings else "".join("\n" if c == "\n" else " " for c in seg))
            i = j
        else:
            out.append(ch); i += 1
    return "".join(out)


def _scan_silent_skips(path: str, text: str, added_lines: set[int]) -> list[dict]:
    if not _is_test_file(path):
        return []
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in _JS_EXTS:
        cleaned = _strip_comments_and_strings(text, style="js")
        rx, label = _JS_SKIP_RE, "JS/TS silent skip"
    elif suffix == ".py":
        cleaned = _strip_comments_and_strings(text, style="py")
        rx, label = _PY_SKIP_RE, "Python silent skip"
    else:
        return []
    hits = []
    for lineno, line in enumerate(cleaned.splitlines(), 1):
        if lineno in added_lines and (m := rx.search(line)):
            hits.append(_row(path, RULE_SKIP, f"{label} '{m.group(0).strip()}' is forbidden on added lines (F7); run or delete the test.", lineno))
    return hits


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _is_string_literal(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
        return True
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        return _is_string_literal(node.left) and _is_string_literal(node.right)
    return False


def _expr_is_packed(node: ast.AST, tainted: set[str]) -> bool:
    if _is_string_literal(node):
        return True
    if isinstance(node, ast.Name):
        return node.id in tainted
    if isinstance(node, ast.Call):
        cname = _call_name(node.func)
        if cname in _PACKING_CALL_NAMES:
            return True
        if cname in _PASSTHROUGH_CALL_NAMES:
            args = list(node.args)
            if isinstance(node.func, ast.Attribute):
                args.append(node.func.value)
            return any(_expr_is_packed(arg, tainted) for arg in args)
        return False
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        return _expr_is_packed(node.left, tainted) and _expr_is_packed(node.right, tainted)
    return False


def _collect_tainted_names(scope_nodes: list[ast.AST]) -> set[str]:
    """Track simple assignments from literals or packing calls within one scope."""
    assigns: list[tuple[str, ast.AST]] = []
    for node in scope_nodes:
        if isinstance(node, ast.Assign) and node.value is not None:
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assigns.append((target.id, node.value))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            assigns.append((node.target.id, node.value))
    tainted: set[str] = set()
    changed = True
    while changed:
        changed = False
        for name, val in assigns:
            if name not in tainted and _expr_is_packed(val, tainted):
                tainted.add(name)
                changed = True
    return tainted


def _iter_scopes(node: ast.AST, parent_tainted: set[str] | None = None):
    """Yield (call_node, effective_tainted) respecting function/class boundaries."""
    body = getattr(node, "body", None)
    if not isinstance(body, list):
        return
    direct: list[ast.AST] = []
    stack = list(body)
    subscopes: list[ast.AST] = []
    while stack:
        cur = stack.pop()
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            subscopes.append(cur)
            continue
        direct.append(cur)
        for child in ast.iter_child_nodes(cur):
            stack.append(child)
    inherited = set(parent_tainted or ())
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        params = [
            *node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs,
            *([node.args.vararg] if node.args.vararg else []),
            *([node.args.kwarg] if node.args.kwarg else []),
        ]
        inherited -= {arg.arg for arg in params}
    tainted = inherited | _collect_tainted_names(direct)
    for cur in direct:
        if isinstance(cur, ast.Call):
            yield cur, tainted
    for sub in subscopes:
        yield from _iter_scopes(sub, tainted)


def _node_touches_added(node: ast.AST, added_lines: set[int]) -> bool:
    start = getattr(node, "lineno", 0)
    end = getattr(node, "end_lineno", start) or start
    return bool(start and any(l in added_lines for l in range(start, end + 1)))


def _is_register_source_packing(node: ast.Call, tainted: set[str]) -> bool:
    if _call_name(node.func) != "_register" or len(node.args) < 2:
        return False
    path_arg, src_arg = node.args[0], node.args[1]
    if not _expr_is_packed(src_arg, tainted):
        return False
    if isinstance(path_arg, ast.Constant) and isinstance(path_arg.value, str) and path_arg.value.endswith(".py"):
        return True
    if isinstance(src_arg, ast.Constant) and isinstance(src_arg.value, str) and _PY_SOURCE_RE.search(src_arg.value):
        return True
    return False


def _scan_source_packing(path: str, text: str, added_lines: set[int]) -> list[dict]:
    if not _is_test_file(path) or PurePosixPath(path).suffix.lower() != ".py":
        return []
    cleaned = _strip_comments_and_strings(text, style="py")
    lines = cleaned.splitlines()
    has_exec = any(_EXEC_CALL_RE.search(line) for line in lines)
    hits: list[dict] = []
    seen_lines: set[int] = set()
    try:
        tree = ast.parse(text)
    except SyntaxError:
        tree = None
    if tree is not None:
        for node, tainted in _iter_scopes(tree):
            if not _node_touches_added(node, added_lines):
                continue
            cname = _call_name(node.func)
            if cname in {"exec", "eval"} and node.args:
                arg0 = node.args[0]
                is_packed = False
                if isinstance(arg0, ast.Call) and _call_name(arg0.func) == "compile" and arg0.args:
                    is_packed = _expr_is_packed(arg0.args[0], tainted)
                elif isinstance(arg0, ast.Call) and _call_name(arg0.func) in _PACKING_CALL_NAMES:
                    is_packed = True
                if is_packed:
                    hits.append(_row(path, RULE_PACKING, _PACKING_MSG, node.lineno))
                    seen_lines.add(node.lineno)
            elif _is_register_source_packing(node, tainted):
                hits.append(_row(path, RULE_PACKING, "`_register(..., source_literal)` test source packing is forbidden in tests (F2).", node.lineno))
                seen_lines.add(node.lineno)
    else:
        for m in _EXEC_COMPILE_PACKED_RE.finditer(cleaned):
            start_line = cleaned.count("\n", 0, m.start()) + 1
            end_line = cleaned.count("\n", 0, m.end()) + 1
            if any(l in added_lines for l in range(start_line, end_line + 1)):
                hits.append(_row(path, RULE_PACKING, _PACKING_MSG, start_line))
                seen_lines.add(start_line)
    for lineno, line in enumerate(lines, 1):
        if lineno not in added_lines or lineno in seen_lines:
            continue
        if _PACKED_EXEC_RE.search(line):
            hits.append(_row(path, RULE_PACKING, _PACKING_MSG, lineno))
        elif has_exec and _MODULE_TYPE_RE.search(line):
            hits.append(_row(path, RULE_PACKING, "`ModuleType` paired with `exec()` source packing is forbidden in tests (F2); keep normal readable test modules.", lineno))
    return hits


def _strip_shell_comment(line: str) -> str:
    quote = ""
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            if ch == "\\" and quote == '"' and i + 1 < len(line):
                i += 2; continue
            if ch == quote:
                quote = ""
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1].isspace()):
            return line[:i]
        i += 1
    return line


def _scan_gate_bypasses(path: str, text: str, added_lines: set[int]) -> list[dict]:
    if path not in {".github/workflows/ci.yml", ".github/workflows/ci.yaml"}:
        return []
    hits = []
    block_indent: int | None = None
    active_key = ""
    for lineno, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        indent = len(raw) - len(raw.lstrip(" "))
        if block_indent is not None:
            if stripped and indent <= block_indent:
                block_indent = None
                active_key = ""
            else:
                if lineno in added_lines and stripped:
                    code = _strip_shell_comment(raw)
                    if m := _GATE_BYPASS_RE.search(code):
                        hits.append(_row(path, RULE_GATE_BYPASS, f"Gate command '{active_key}' bypass '{m.group(0).strip()}' is forbidden on added lines (F2/F7).", lineno))
                continue
        if m := _GATE_KEY_RE.match(raw):
            key, val = m.group(2), m.group(3).strip()
            if val in {"|", "|-", "|+", ">", ">-", ">+"}:
                block_indent = len(m.group(1))
                active_key = key
            elif lineno in added_lines:
                code = _strip_shell_comment(val)
                if bm := _GATE_BYPASS_RE.search(code):
                    hits.append(_row(path, RULE_GATE_BYPASS, f"Gate command '{key}' bypass '{bm.group(0).strip()}' is forbidden on added lines (F2/F7).", lineno))
    return hits


def _scan_auth_bypasses(path: str, text: str, added_lines: set[int]) -> list[dict]:
    if not _is_sensitive_prod_file(path):
        return []
    suffix = PurePosixPath(path).suffix.lower()
    style = "py" if suffix == ".py" else ("rust" if suffix == ".rs" else ("sql" if suffix == ".sql" else "js"))
    # Keep string literals for NODE_ENV === 'test' / env var name matching; comments stay stripped.
    cleaned = _strip_comments_and_strings(text, style=style, keep_strings=True)
    lines = cleaned.splitlines()
    hits = []
    for lineno, line in enumerate(lines, 1):
        if lineno not in added_lines:
            continue
        if suffix == ".rs" and _CFG_TEST_RE.search(line):
            # Allow conventional `#[cfg(test)] mod tests { ... }` modules at file scope.
            tail = line[_CFG_TEST_RE.search(line).end():]
            next_nonempty = tail if tail.strip() else next((l for l in lines[lineno:] if l.strip()), "")
            if not _MOD_DECL_RE.match(next_nonempty):
                hits.append(_row(path, RULE_AUTH_BYPASS, "`#[cfg(test)]` conditional bypass on executable code in sensitive production source is forbidden (F2/F4).", lineno))
        elif _NODE_ENV_TEST_RE.search(line):
            hits.append(_row(path, RULE_AUTH_BYPASS, "`NODE_ENV === 'test'` conditional branch in sensitive production source is forbidden (F2/F4).", lineno))
        elif m := _BYPASS_FLAG_RE.search(line):
            hits.append(_row(path, RULE_AUTH_BYPASS, f"Test/bypass flag '{m.group(0)}' in sensitive production source is forbidden (F2/F4).", lineno))
    return hits


def scan_file(path: str, text: str, added_lines: set[int] | None) -> list[dict]:
    """Run all mechanical anti-cheat checks on added diff lines (`base..head`)."""
    if not added_lines:
        return []
    return [
        *_scan_silent_skips(path, text, added_lines),
        *_scan_source_packing(path, text, added_lines),
        *_scan_gate_bypasses(path, text, added_lines),
        *_scan_auth_bypasses(path, text, added_lines),
    ]
