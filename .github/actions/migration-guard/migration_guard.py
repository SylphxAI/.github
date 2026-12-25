#!/usr/bin/env python3
"""Expand/contract SQL guard, extracted from the shared product migration check.

Read Git objects rather than working-tree files. Merged migrations are immutable
except for byte-identical directory moves; new contracting SQL needs a real line
comment `-- contract: <released expand>`.
The shared drop-phase check may replay SQLite SQL in a disposable memory database.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import subprocess
import sys
from typing import Callable, NamedTuple


_source_spec = importlib.util.spec_from_file_location(
    "source_provenance", Path(__file__).resolve().parents[3] / "scripts/source_provenance.py")
source_provenance = importlib.util.module_from_spec(_source_spec)
_source_spec.loader.exec_module(source_provenance)


class Token(NamedTuple):
    value: str
    kind: str
    line: int
    raw: str = ""
    offset: int = -1


class ContractMarker(NamedTuple):
    reference: str
    next_token: int


class SqlError(ValueError):
    pass


WORD = re.compile(r"[\w$]+")
VARIABLE = re.compile(r"[\w.$]+")
DOLLAR = re.compile(r"\$(?:[A-Za-z_][\w]*)?\$")


def quoted_end(sql: str, start: int, dialect: str, line: int) -> int:
    quote, i = sql[start], start + 1
    escaped = quote != "`" and (dialect == "mysql" or (
        dialect == "postgres" and quote == "'" and start > 0 and sql[start - 1].upper() == "E"))
    while i < len(sql):
        if sql[i] == quote:
            if i + 1 < len(sql) and sql[i + 1] == quote:
                i += 2
                continue
            return i + 1
        i += 2 if escaped and sql[i] == "\\" else 1
    raise SqlError(f"line {line}: unterminated quoted token")


def lex(sql: str, dialect: str, *, phased_drop: bool = False) -> tuple[list[Token], list[ContractMarker]]:
    """Keep identifiers/literals distinct from keywords; comments cannot hide SQL.

    PostgreSQL supports nested block comments and dollar strings; MySQL supports
    backticks, backslash escapes and executable version comments. SQLite uses
    bracket-quoted identifiers without escapes. Inspectable routine bodies are
    scanned recursively; opaque dynamic SQL is refused.
    """
    tokens, markers = [], []
    i, line = 0, 1
    delimiter, client_start = ";", 0
    while i < len(sql):
        ch = sql[i]
        if ch.isspace() or (dialect == "sqlite" and ch == "\ufeff"):
            line += ch == "\n"
            i += 1
        elif (dialect == "mysql" and re.match(r"DELIMITER\b", sql[i:], re.I)
              and not sql[sql.rfind("\n", 0, i) + 1:i].strip()):
            end = sql.find("\n", i)
            end = len(sql) if end < 0 else end
            directive = sql[i:end].split()
            if (len(directive) != 2 or not re.fullmatch(r"[!$%&*+,./:;<=>?^|~-]+", directive[1])
                    or any(part in directive[1] for part in ("--", "/*", "*/"))):
                raise SqlError(f"line {line}: malformed or unsupported DELIMITER directive")
            if client_start != len(tokens):
                raise SqlError(f"line {line}: DELIMITER changes an unfinished statement")
            # A client directive cannot close an unfinished compound definition.
            sql_statements(tokens, dialect)
            delimiter = directive[1]
            i = end
        elif dialect == "mysql" and delimiter != ";" and sql.startswith(delimiter, i):
            # Keep ordinary semicolons inside routines; only this client boundary
            # must prove the entire envelope is balanced before the next SQL.
            sql_statements(tokens[client_start:], dialect)
            tokens.append(Token(";", "symbol", line, delimiter, i))
            i += len(delimiter)
            client_start = len(tokens)
        elif (sql.startswith("--", i) and (dialect != "mysql" or i + 2 == len(sql) or sql[i + 2].isspace())) or (dialect == "mysql" and ch == "#"):
            end = sql.find("\n", i)
            end = len(sql) if end < 0 else end
            comment = sql[i:end].removesuffix("\r")
            # A marker is a comment on its own line, never text inside a string.
            prefix = sql[sql.rfind("\n", 0, i) + 1:i]
            match = re.fullmatch(r"--[ \t]*contract:[ \t]*(\S.*?)[ \t]*", comment, re.I)
            if phased_drop and not match:
                match = re.fullmatch(r"--[ \t]*expand-contract:[ \t]*drop-phase[ \t]+(\S.*?)[ \t]*", comment, re.I)
            if not prefix.strip() and match and re.search(r"\w", match[1]):
                markers.append(ContractMarker(match[1], len(tokens)))
            i = end
        elif sql.startswith("/*", i):
            start, depth = i, 1
            executable = dialect == "mysql" and sql.startswith(("/*!", "/*M!"), i)
            i += 2
            while i < len(sql) and depth:
                if dialect == "postgres" and sql.startswith("/*", i):
                    depth += 1
                    i += 2
                elif sql.startswith("*/", i):
                    depth -= 1
                    i += 2
                else:
                    i += 1
            if depth:
                raise SqlError(f"line {line}: unterminated block comment")
            if executable:
                body = re.sub(r"^(?:!|M!)\d*\s*", "", sql[start + 2:i - 2])
                inner, _ = lex(body, dialect)
                tokens.extend(Token(t.value, t.kind, line + t.line - 1, t.raw) for t in inner)
            line += sql[start:i].count("\n")
        elif dialect == "mysql" and ch == "@":
            start = i
            i += 2 if sql.startswith("@@", i) else 1
            if i < len(sql) and sql[i] in "'\"`":
                i = quoted_end(sql, i, dialect, line)
            else:
                variable = VARIABLE.match(sql, i)
                if not variable:
                    raise SqlError(f"line {line}: cannot inspect MySQL variable")
                end = i + len(variable[0])
                boundary = sql.find(delimiter, i) if delimiter != ";" else -1
                i = boundary if i <= boundary < end else end
            tokens.append(Token(sql[start:i], "literal", line, sql[start:i], start))
            line += sql[start:i].count("\n")
        elif dialect == "sqlite" and ch == "[":
            end = sql.find("]", i + 1)
            if end < 0:
                raise SqlError(f"line {line}: unterminated bracket-quoted identifier")
            tokens.append(Token(sql[i + 1:end], "identifier", line, sql[i:end + 1], i))
            line += sql[i:end + 1].count("\n")
            i = end + 1
        elif ch in "'\"`" or (dialect == "postgres" and ch == "$" and DOLLAR.match(sql, i)):
            start, start_line = i, line
            dollar = DOLLAR.match(sql, i) if ch == "$" else None
            if dollar:
                delim = dollar[0]
                end = sql.find(delim, i + len(delim))
                if end < 0:
                    raise SqlError(f"line {line}: unterminated dollar string")
                i = end + len(delim)
                kind, value = "literal", "<literal>"
            else:
                i = quoted_end(sql, start, dialect, line)
                kind = "literal" if ch == "'" or (dialect == "mysql" and ch == '"') else "identifier"
                value = sql[start + 1:i - 1].replace(ch + ch, ch) if kind == "identifier" else "<literal>"
            tokens.append(Token(value, kind, start_line, sql[start:i], start))
            line += sql[start:i].count("\n")
        else:
            match = WORD.match(sql, i)
            value = match[0] if match else ch
            if dialect == "mysql" and delimiter != ";":
                boundary = sql.find(delimiter, i)
                if i < boundary < i + len(value):
                    value = sql[i:boundary]  # e.g. END$$ is not one identifier
            tokens.append(Token(value.upper(), "word" if match else "symbol", line, value, i))
            i += len(value)
            if dialect == "mysql" and delimiter == ";" and value == ";":
                client_start = len(tokens)
    if dialect == "mysql" and delimiter != ";":
        raise SqlError("unbalanced DELIMITER: restore ';' after complete statements")
    return tokens, markers


def kw(token: Token, value: str) -> bool:
    return token.kind == "word" and token.value == value


def starts(tokens: list[Token], *words: str) -> bool:
    return len(tokens) >= len(words) and all(kw(t, w) for t, w in zip(tokens, words))


def has(tokens: list[Token], *words: str) -> bool:
    return any(starts(tokens[i:], *words) for i in range(len(tokens)))


def split(tokens: list[Token], separator: str) -> list[list[Token]]:
    parts, start, depth = [], 0, 0
    for i, token in enumerate(tokens):
        if token.kind == "symbol":
            depth += (token.value == "(") - (token.value == ")")
            if depth < 0:
                raise SqlError(f"line {token.line}: unmatched closing parenthesis")
            if token.value == separator and depth == 0:
                parts.append(tokens[start:i])
                start = i + 1
    if depth:
        raise SqlError("unclosed parenthesis")
    parts.append(tokens[start:])
    return [part for part in parts if part]


def sql_statements(tokens: list[Token], dialect: str) -> list[list[Token]]:
    """Split top-level SQL, retaining opaque inline routine envelopes.

    PostgreSQL SQL bodies use BEGIN ATOMIC, not PL/pgSQL block grammar.
    MySQL blocks may nest (including in handlers). BEGIN is non-reserved
    in both dialects: a SELECT column named BEGIN is never a block opener.
    Unsupported or incomplete envelopes fail closed, even with a marker.
    """
    parts, start, depth, substart = [], 0, 0, 0
    blocks: list[str] = []
    expression_verbs = {"SELECT", "RETURN", "SET", "CALL", "DO", "INSERT", "UPDATE", "DELETE"}
    closing = False
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if closing and not (token.kind == "symbol" and token.value == ";"):
            # Only a MySQL end label may follow the outer END before ';'.
            if dialect == "mysql" and i and kw(tokens[i - 1], "END") and token.kind in {"word", "identifier"}:
                i += 1
                continue
            raise SqlError(f"line {token.line}: ambiguous inline routine boundary")
        if token.kind == "symbol":
            depth += (token.value == "(") - (token.value == ")")
            if depth < 0:
                raise SqlError(f"line {token.line}: unmatched closing parenthesis")
            if token.value == ";" and depth == 0:
                if not blocks:
                    if i > start:
                        parts.append(tokens[start:i])
                    start = i + 1
                    closing = False
                substart = i + 1
        elif not blocks:
            if depth == 0 and kw(token, "BEGIN") and not (i + 1 < len(tokens) and tokens[i + 1].value == ":"):
                header = procedural_statement(tokens[start:i])
                atomic = dialect == "postgres" and i + 1 < len(tokens) and kw(tokens[i + 1], "ATOMIC")
                opener = inline_body_header(header, dialect) and (dialect == "mysql" or atomic)
                if atomic and routine_kind(header) in {"FUNCTION", "PROCEDURE"} and not opener:
                    raise SqlError(f"line {token.line}: unsupported inline routine header")
                if opener:
                    blocks.append("BEGIN")
                    substart = i + (2 if dialect == "postgres" else 1)
        elif kw(token, "CASE"):
            prefix = tokens[substart:i]
            # CASE conditions can contain nonreserved BEGIN/END operands.
            # Refuse unmodeled control expressions before either operand can
            # corrupt the block stack, not after looking at its current top.
            control = prefix and prefix[0].kind == "word" and prefix[0].value in {
                "IF", "ELSEIF", "WHILE", "UNTIL", "FOR", "REPEAT", "CASE"}
            expression = any(t.kind == "word" and t.value in expression_verbs for t in top_level(prefix))
            body_boundary = prefix and prefix[-1].kind == "word" and prefix[-1].value in {"THEN", "ELSE", "DO"}
            if dialect == "mysql" and control and not expression and not body_boundary:
                raise SqlError(f"line {token.line}: unsupported CASE expression in inline routine control")
            blocks.append("CASE")
        elif kw(token, "BEGIN") and depth == 0 and not (i + 1 < len(tokens) and tokens[i + 1].value == ":"):
            prefix = tokens[substart:i]
            label = len(prefix) == 2 and prefix[0].kind in {"word", "identifier"} and prefix[1].value == ":"
            expression = any(t.kind == "word" and t.value in expression_verbs for t in top_level(prefix))
            control = not expression and prefix and prefix[0].kind == "word" and prefix[0].value in {
                "IF", "ELSEIF", "ELSE", "WHILE", "LOOP", "REPEAT", "FOR", "CASE"}
            after_control = control and prefix[-1].kind == "word" and prefix[-1].value in {
                "THEN", "ELSE", "DO", "LOOP", "REPEAT"}
            handler = mysql_handler_header(prefix)
            if dialect == "mysql" and (not prefix or label or after_control or handler):
                blocks.append("BEGIN")
                substart = i + 1
            elif dialect == "postgres" and i + 1 < len(tokens) and kw(tokens[i + 1], "ATOMIC"):
                header = procedural_statement(tokens[substart:i])
                if inline_body_header(header, dialect):
                    blocks.append("BEGIN")
                    substart = i + 2
                elif routine_kind(header) in {"FUNCTION", "PROCEDURE"}:
                    raise SqlError(f"line {token.line}: unsupported nested inline routine header")
        elif kw(token, "END") and (blocks[-1] == "CASE" or i == substart):
            following = tokens[i + 1] if i + 1 < len(tokens) else None
            if following and following.kind == "word" and following.value in {"IF", "LOOP", "WHILE", "REPEAT"}:
                if dialect != "mysql":
                    raise SqlError(f"line {token.line}: unsupported inline SQL control boundary")
                i += 1
            else:
                if depth and blocks[-1] != "CASE":
                    raise SqlError(f"line {token.line}: ambiguous inline routine END")
                block = blocks.pop()
                if following and kw(following, "CASE"):
                    if block != "CASE":
                        raise SqlError(f"line {token.line}: unmatched END CASE")
                    i += 1
                if not blocks:
                    closing = True
        i += 1
    if depth or blocks:
        raise SqlError("unclosed parenthesis or inline routine block")
    if start < len(tokens):
        parts.append(tokens[start:])
    return parts


def mysql_handler_header(prefix: list[Token]) -> bool:
    """A compound handler starts immediately after its complete condition list."""
    if (len(prefix) < 5 or not starts(prefix, "DECLARE")
            or prefix[1].value not in {"CONTINUE", "EXIT", "UNDO"}
            or not starts(prefix[2:], "HANDLER", "FOR")):
        return False
    at = 4
    while at < len(prefix):
        if starts(prefix[at:], "SQLSTATE"):
            at += 1
            if starts(prefix[at:], "VALUE"):
                at += 1
            if at >= len(prefix) or prefix[at].kind != "literal":
                return False
            at += 1
        elif starts(prefix[at:], "NOT", "FOUND"):
            at += 2
        elif prefix[at].kind in {"word", "identifier"}:
            at += 1  # numeric error code, named condition, or condition class
        else:
            return False
        if at == len(prefix):
            return True
        if prefix[at].value != ",":
            return False  # a handler statement has already started
        at += 1
    return False


def inline_body_header(prefix: list[Token], dialect: str) -> bool:
    """Prove BEGIN follows a definition header, not a name or SQL expression."""
    kind = routine_kind(prefix)
    if not kind or kind == "DO":
        return False
    at = next(i for i, t in enumerate(prefix) if kw(t, kind))
    object_name, at = name(prefix, at + 1)
    if not object_name:
        return False
    if kind in {"FUNCTION", "PROCEDURE"}:
        if at >= len(prefix) or prefix[at].value != "(":
            return False
        _, at = group(prefix, at)
    elif kind == "TRIGGER":
        if dialect != "mysql":
            return False
        body = mysql_trigger(prefix)
        return body == [] or (body is not None and len(body) == 2
                              and body[0].kind in {"word", "identifier"} and body[1].value == ":")
    elif kind == "EVENT":
        if dialect != "mysql":
            return False
        do = next((i for i in range(at, len(prefix)) if kw(prefix[i], "DO")), None)
        if do is None:
            return False
        at = do + 1
    # Header attributes are not executable body statements. Reject a BEGIN
    # identifier used by a single-statement body (SELECT begin, RETURN begin).
    body_verbs = {
        "SELECT", "RETURN", "CALL", "DO", "INSERT", "UPDATE", "DELETE", "REPLACE",
        "WITH", "ALTER", "CREATE", "DROP", "TRUNCATE", "GRANT", "REVOKE",
        "IF", "CASE", "LOOP", "WHILE", "REPEAT"}
    # PostgreSQL SET is a routine-local configuration attribute, not a body.
    # MySQL SET instead begins a single-statement executable routine body.
    if dialect != "postgres":
        body_verbs.add("SET")
    return not any(t.kind == "word" and t.value in body_verbs for t in top_level(prefix[at:]))


def inline_routine(stmt: list[Token], dialect: str) -> bool:
    if routine_kind(stmt) is None:
        return False
    flat = top_level(stmt)
    return any(kw(t, "BEGIN") and (dialect == "mysql" or starts(flat[i:], "BEGIN", "ATOMIC"))
               for i, t in enumerate(flat))


def executed_mode_change(stmt: list[Token], dialect: str, nesting: int = 0) -> bool:
    if lexical_mode_change(procedural_statement(stmt)):
        return True
    stmt = procedural_statement(stmt)
    if dialect != "postgres" or not starts(stmt, "DO"):
        return False
    # An explicit contract may authorize another language, but its strings are
    # not SQL syntax. Leave it opaque rather than inventing SQL lexical errors.
    language = "PLPGSQL"
    flat = top_level(stmt)
    for i, token in enumerate(flat[:-1]):
        if kw(token, "LANGUAGE"):
            value = flat[i + 1]
            language = value.value.upper() if value.kind in {"word", "identifier"} else value.raw[1:-1].upper()
    if language not in {"SQL", "PLPGSQL"}:
        return False
    if nesting > 64:
        raise SqlError("executed SQL nesting is too deep to inspect")
    # Only DO executes quoted bodies now. CREATE routines do not. Recursively
    # inspect DO bodies; comments/value strings cannot manufacture mode changes.
    for token in stmt:
        source = unquote_postgres_literal(token)
        if source is not None:
            inner, _ = lex(source, dialect)
            if any(executed_mode_change(part, dialect, nesting + 1) for part in sql_statements(inner, dialect)):
                return True
    return False


def lexical_mode_change(stmt: list[Token]) -> bool:
    return starts(stmt, "SET") and any(
        (t.kind in {"word", "identifier"} and t.value.upper() in {"SQL_MODE", "STANDARD_CONFORMING_STRINGS"})
        or (t.value.startswith("@@") and re.search(r"\bsql_mode\b", t.value, re.I))
        for t in stmt)


def top_level(tokens: list[Token]) -> list[Token]:
    depth, out = 0, []
    for token in tokens:
        if token.kind == "symbol" and token.value == "(":
            depth += 1
        elif token.kind == "symbol" and token.value == ")":
            depth -= 1
        elif depth == 0:
            out.append(token)
    return out


def name(tokens: list[Token], at: int) -> tuple[str, int]:
    parts = []
    while at < len(tokens) and tokens[at].kind in {"word", "identifier"}:
        parts.append(tokens[at].value if tokens[at].kind == "identifier" else tokens[at].value.lower())
        at += 1
        if at >= len(tokens) or tokens[at].value != ".":
            break
        at += 1
    return ".".join(parts), at


def violations(sql: str, dialect: str) -> list[tuple[int, str]]:
    tokens, _ = lex(sql, dialect)
    return token_violations(tokens, dialect)


def foreign_delete_actions(tokens: list[Token]) -> list[tuple[int, str]]:
    actions = []
    for i, token in enumerate(tokens):
        tail = tokens[i:]
        if starts(tail, "ON", "DELETE", "CASCADE"):
            actions.append((token.line, "CASCADE"))
        elif starts(tail, "ON", "DELETE", "SET", "NULL"):
            actions.append((token.line, "SET NULL"))
        elif starts(tail, "ON", "DELETE", "SET", "DEFAULT"):
            actions.append((token.line, "SET DEFAULT"))
    return actions


def create_table_definition(stmt: list[Token], dialect: str) -> tuple[str, list[Token]] | None:
    """Identify an explicit CREATE TABLE body, never an ALTER or query body.

    Compare short names conservatively across schemas/search paths and MySQL
    case-folding settings. Ambiguous historical identity must not grant an exemption.
    """
    # Conditional creation can retain an existing relation. Only unconditional,
    # ordinary table creation proves this statement introduces the child table.
    if not starts(stmt, "CREATE", "TABLE") or starts(stmt[2:], "IF", "NOT", "EXISTS"):
        return None
    at = 2
    table, at = snapshot_name(stmt, at, dialect)
    if at >= len(stmt) or stmt[at].value != "(":
        return None
    body, _ = group(stmt, at)
    return table[-1].casefold(), body


def declared_table_tokens(tokens: list[Token], dialect: str, nesting: int = 0) -> set[str]:
    """Conservatively reserve historical CREATE and table-rename destinations.

    Routine bodies and literal EXECUTE SQL may contain declarations too. They
    can remove eligibility, never grant it; comments and ordinary value strings
    stay inert. Uninspectable/overdeep SQL fails closed via SqlError.
    """
    if nesting > 64:
        raise SqlError("historical declaration nesting is too deep to inspect")
    tables = set()
    for i, token in enumerate(tokens):
        at = table_start(tokens[i:i + 3])
        if at is not None:
            stmt = tokens[i:]
            if starts(stmt[at:], "IF", "NOT", "EXISTS"):
                at += 3
            table, _ = snapshot_name(stmt, at, dialect)
            tables.add(table[-1].casefold())
        if starts(tokens[i:i + 2], "RENAME", "TABLE"):
            stmt, at = tokens[i:], 2
            while at < len(stmt):
                _, at = snapshot_name(stmt, at, dialect)
                if at >= len(stmt) or not kw(stmt[at], "TO"):
                    break
                target, at = snapshot_name(stmt, at + 1, dialect)
                tables.add(target[-1].casefold())
                if at >= len(stmt) or stmt[at].value != ",":
                    break
                at += 1
        elif (starts(tokens[i:i + 2], "ALTER", "TABLE")
              or starts(tokens[i:i + 3], "ALTER", "FOREIGN", "TABLE")):
            # Stop at this statement's boundary; column/index renames never
            # establish a table destination.
            for j in range(i + 2, len(tokens)):
                if tokens[j].value == ";":
                    break
                if not kw(tokens[j], "RENAME"):
                    continue
                stmt, at = tokens[j:], 1
                if starts(stmt[at:], "TO") or starts(stmt[at:], "AS"):
                    at += 1
                elif dialect != "mysql" or any(starts(stmt[at:], w) for w in ("COLUMN", "INDEX", "KEY")):
                    continue
                target, _ = snapshot_name(stmt, at, dialect)
                tables.add(target[-1].casefold())
        # Only SQL bodies/EXECUTE text are declarations, never a column default
        # or SELECT value which happens to contain SQL-looking text.
        body_at = i - 1 if i and kw(tokens[i - 1], "E") else i
        sql_literal = body_at and any(kw(tokens[body_at - 1], w) for w in ("DO", "AS", "EXECUTE"))
        sql_literal = sql_literal or body_at >= 3 and starts(tokens[body_at - 3:body_at - 1], "DO", "LANGUAGE")
        if token.kind == "literal" and sql_literal:
            source = unquote_postgres_literal(token)
            if source:
                inner, _ = lex(source, dialect)
                tables.update(declared_table_tokens(inner, dialect, nesting + 1))
    return tables


def declared_tables(sql: str, dialect: str) -> set[str]:
    tokens, _ = lex(sql, dialect)
    return declared_table_tokens(tokens, dialect)


def procedural_statement(stmt: list[Token]) -> list[Token]:
    """Expose SQL after a procedural control prefix without interpreting values."""
    if starts(stmt, "CREATE") or starts(stmt, "DO"):
        return stmt
    depth = 0
    commands = {"ALTER", "CREATE", "SET", "DO", "CALL", "EXECUTE", "PREPARE", "DELIMITER", "GRANT", "REVOKE"}
    boundaries = {"BEGIN", "ATOMIC", "THEN", "ELSE", "LOOP"}
    for i, token in enumerate(stmt):
        if depth == 0 and token.kind == "word" and token.value in commands:
            after_control = i and stmt[i - 1].kind == "word" and stmt[i - 1].value in boundaries
            query_execution = kw(token, "EXECUTE") and i and any(kw(stmt[i - 1], w) for w in ("QUERY", "IN", "FOR"))
            if after_control or query_execution:
                return stmt[i:]
        if token.kind == "symbol":
            depth += (token.value == "(") - (token.value == ")")
    return stmt


def routine_kind(stmt: list[Token]) -> str | None:
    if starts(stmt, "DO"):
        return "DO"
    if starts(stmt, "CREATE"):
        for token in stmt[1:]:
            if token.kind != "word":
                continue
            if token.value in {"TABLE", "VIEW", "INDEX", "SCHEMA", "DATABASE", "SEQUENCE", "TYPE", "DOMAIN", "EXTENSION", "POLICY"}:
                break
            if token.value in {"FUNCTION", "PROCEDURE", "TRIGGER", "EVENT"}:
                return token.value
    return None


def routine_violations(stmt: list[Token], dialect: str, kind: str, nesting: int, *,
                       all_table_drops: bool = False) -> list[tuple[int, str]]:
    opaque = [(stmt[0].line, "opaque procedural body requires a contract reference")]
    if kind == "TRIGGER":
        if dialect == "postgres":
            return [] if postgres_trigger(stmt) is not None else opaque
        body = mysql_trigger(stmt)
        if not body:
            return opaque
        root = body[2:] if len(body) > 2 and body[1].value == ":" else body
        if not root or root[0].kind != "word" or root[0].value not in {
                "BEGIN", "SIGNAL", "RESIGNAL", "SET", "SELECT", "IF", "CASE", "LOOP", "WHILE", "REPEAT",
                "INSERT", "UPDATE", "DELETE", "REPLACE", "WITH", "ALTER", "CREATE", "DROP", "TRUNCATE",
                "CALL", "PREPARE", "EXECUTE", "GRANT", "REVOKE"}:
            return opaque
        # A reserved word after NEW./OLD. is a field identifier, not a verb.
        body = [t._replace(kind="identifier")
                if i >= 2 and body[i - 1].value == "."
                and any(kw(body[i - 2], row) for row in ("NEW", "OLD"))
                and t.kind == "word" else t for i, t in enumerate(body)]
        findings = token_violations(body, dialect, nesting + 1, all_table_drops=all_table_drops)
        # Dynamic execution is opaque even in handlers or loop/control prefixes
        # not modeled by the generic procedural-statement recognizer.
        findings.extend((t.line, "procedural or dynamic SQL requires a contract reference")
                        for t in body if t.kind == "word" and t.value in {"PREPARE", "EXECUTE", "CALL"})
        return findings
    if kind == "EVENT" or dialect != "postgres":
        return opaque
    if inline_routine(stmt, dialect):
        return opaque
    flat = top_level(stmt)
    language = "PLPGSQL" if kind == "DO" else None
    for i, token in enumerate(flat[:-1]):
        if kw(token, "LANGUAGE"):
            value = flat[i + 1]
            language = value.value.upper() if value.kind in {"word", "identifier"} else value.raw[1:-1].upper()
    if language not in {"SQL", "PLPGSQL"}:
        return opaque
    if kind == "DO":
        at = 3 if starts(flat[1:], "LANGUAGE") else 1
        body = flat[at] if at < len(flat) and flat[at].kind == "literal" else None
    else:
        body = next((flat[i + 1] for i, t in enumerate(flat[:-1]) if kw(t, "AS") and flat[i + 1].kind == "literal"), None)
    if body is not None:
        delimiter = DOLLAR.match(body.raw)
        if delimiter:
            source = body.raw[len(delimiter[0]):-len(delimiter[0])]
        elif body.raw.startswith("'"):
            source = body.raw[1:-1].replace("''", "'")
        else:
            return opaque
        inner, _ = lex(source, dialect)
        inner = [Token(t.value, t.kind, body.line + t.line - 1, t.raw, t.offset) for t in inner]
        # Bare format can resolve to a user overload even with the default
        # search path. A routine-local catalog-only path removes that ambiguity.
        catalog_format = kind != "DO" and catalog_only_search_path(flat)
        if any(t.kind in {"word", "identifier"} and t.value.lower() in {
                "search_path", "set_config", "reset", "discard", "do"} for t in inner):
            catalog_format = False
        for i in range(len(inner)):
            function, end = qualified_name(inner, i)
            if function and function[0] != "pg_catalog" and end < len(inner) and inner[end].value == "(":
                # A user function can alter the caller's path. Do not infer
                # its effects from a secured caller's routine header.
                catalog_format = False
        finite_executes = (
            finite_query_executes(inner, dialect, catalog_format, nesting + 1)
            | check_widening_executes(inner, dialect)
        )
        return token_violations(inner, dialect, nesting + 1, catalog_format, finite_executes,
                                all_table_drops=all_table_drops)
    return opaque


def unquote_postgres_literal(token: Token) -> str | None:
    if token.kind != "literal":
        return None
    raw = token.raw
    dollar = DOLLAR.match(raw)
    if dollar:
        return raw[len(dollar[0]):-len(dollar[0])]
    if raw.startswith("'"):
        return raw[1:-1].replace("''", "'")
    return None


def strip_control_prefix(stmt: list[Token]) -> list[Token]:
    at = 0
    while at < len(stmt) and stmt[at].kind == "word" and stmt[at].value in {"BEGIN", "LOOP", "THEN", "ELSE"}:
        at += 1
    return stmt[at:]


POSITIVE_TIMEOUT = re.compile(
    r"\s*[1-9]\d*\s*(?:us|ms|s|sec|secs|second|seconds|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days)?\s*$",
    re.I,
)


def timeout_setting(stmt: list[Token]) -> tuple[str, bool] | None:
    """Return (setting_name, is_positive_bound) for SET/RESET/DISCARD/set_config timeout statements."""
    if starts(stmt, "DISCARD", "ALL") or starts(stmt, "RESET", "ALL"):
        return ("*", False)
    if starts(stmt, "RESET") and len(stmt) == 2 and stmt[1].kind in {"word", "identifier"}:
        key = stmt[1].value.lower()
        if key in {"lock_timeout", "statement_timeout"}:
            return (key, False)
        return None
    if (starts(stmt, "SELECT") or starts(stmt, "PERFORM")) and len(stmt) == 9:
        if (stmt[1].kind in {"word", "identifier"} and stmt[1].value.lower() == "set_config"
                and stmt[2].value == "(" and stmt[4].value == "," and stmt[6].value == "," and stmt[8].value == ")"):
            key = unquote_postgres_literal(stmt[3])
            if key and key.lower() in {"lock_timeout", "statement_timeout"}:
                text = unquote_postgres_literal(stmt[5])
                return (key.lower(), bool(text and POSITIVE_TIMEOUT.match(text)))
        return None
    if not starts(stmt, "SET"):
        return None
    at = 2 if len(stmt) > 1 and stmt[1].kind == "word" and stmt[1].value in {"SESSION", "LOCAL"} else 1
    if at >= len(stmt) or stmt[at].kind not in {"word", "identifier"}:
        return None
    key = stmt[at].value.lower()
    if key not in {"lock_timeout", "statement_timeout"}:
        return None
    tail = stmt[at + 1:]
    if len(tail) != 2 or not (tail[0].value == "=" or kw(tail[0], "TO")):
        return (key, False)
    val = tail[1]
    if val.kind == "literal":
        text = unquote_postgres_literal(val)
        return (key, bool(text and POSITIVE_TIMEOUT.match(text)))
    if val.kind == "word":
        return (key, bool(re.fullmatch(r"[1-9]\d*", val.raw or val.value)))
    return (key, False)


def normalize_index_target(index_name: str, table_name: str = "") -> tuple[str, str] | None:
    if not index_name or index_name.count(".") > 1 or table_name.count(".") > 1:
        return None
    if "." in index_name:
        schema, short = index_name.split(".", 1)
        if "." in table_name and table_name.split(".", 1)[0] != schema:
            return None
        return (schema, short)
    if "." in table_name:
        schema, _ = table_name.split(".", 1)
        return (schema, index_name)
    return ("public", index_name)


def concurrent_index_target(stmt: list[Token]) -> tuple[str, tuple[str, str] | None, bool] | None:
    """Return (kind, (schema, index_name), conditional) for concurrent index DDL."""
    if starts(stmt, "DROP", "INDEX", "CONCURRENTLY"):
        if not starts(stmt[3:], "IF", "EXISTS"):
            return ("DROP", None, False)
        idx, at = name(stmt, 5)
        if not idx or (at < len(stmt) and not (at + 1 == len(stmt) and kw(stmt[at], "RESTRICT"))):
            return ("DROP", None, True)
        return ("DROP", normalize_index_target(idx), True)
    at = 3 if starts(stmt, "CREATE", "UNIQUE", "INDEX", "CONCURRENTLY") else 2 if starts(stmt, "CREATE", "INDEX", "CONCURRENTLY") else None
    if at is None:
        return None
    at += 1
    conditional = starts(stmt[at:], "IF", "NOT", "EXISTS")
    if conditional:
        at += 3
    idx, at = name(stmt, at)
    if not idx or not starts(stmt[at:], "ON"):
        return ("CREATE", None, conditional)
    at += 1
    if at < len(stmt) and kw(stmt[at], "ONLY"):
        at += 1
    tbl, _ = name(stmt, at)
    if not tbl:
        return ("CREATE", None, conditional)
    return ("CREATE", normalize_index_target(idx, tbl), conditional)


def check_widening_executes(inner: list[Token], dialect: str) -> set[int]:
    """Recognize catalog-backed CHECK (col = ANY (ARRAY[%s])) NOT VALID widenings."""
    if dialect != "postgres":
        return set()
    if any(t.kind in {"word", "identifier"} and t.value.lower() in {"search_path", "reset", "discard", "do"} for t in inner):
        return set()
    for i, token in enumerate(inner):
        if token.kind in {"word", "identifier"} and token.value.lower() == "set_config":
            if i + 2 >= len(inner) or inner[i + 1].value != "(" or unquote_postgres_literal(inner[i + 2]) != "lock_timeout":
                return set()
        function, end = qualified_name(inner, i)
        if function and function[0] != "pg_catalog" and end < len(inner) and inner[end].value == "(":
            return set()
    statements = split(inner, ";")
    declared_text: set[str] = set()
    declared_text_array: set[str] = set()
    in_declare = False
    for stmt in statements:
        decl = stmt
        if starts(decl, "DECLARE"):
            in_declare = True
            decl = decl[1:]
        if not in_declare:
            break
        if any(kw(t, "BEGIN") for t in decl):
            break
        if len(decl) == 2 and decl[0].kind == "word" and kw(decl[1], "TEXT"):
            declared_text.add(decl[0].value)
        elif len(decl) == 4 and decl[0].kind == "word" and kw(decl[1], "TEXT") and [t.value for t in decl[2:]] == ["[", "]"]:
            declared_text_array.add(decl[0].value)
    colon_assigned = {
        inner[i].value
        for i in range(len(inner) - 2)
        if inner[i].kind == "word" and [t.value for t in inner[i + 1:i + 3]] == [":", "="]
    }
    for_vars = {
        inner[i + 1].value
        for i in range(len(inner) - 1)
        if kw(inner[i], "FOR") and inner[i + 1].kind == "word"
    }
    into_counts = Counter(
        inner[i + 1].value
        for i in range(len(inner) - 1)
        if kw(inner[i], "INTO") and inner[i + 1].kind == "word"
    )
    single_text = {v for v in declared_text - colon_assigned - for_vars if into_counts[v] == 1}
    single_array = {v for v in declared_text_array - colon_assigned - for_vars if into_counts[v] == 1}
    catalog_defs: dict[str, tuple[str, str]] = {}
    kind_arrays: dict[str, tuple[str, str]] = {}
    kind_lists: dict[str, tuple[str, str]] = {}
    for stmt in statements:
        cs = strip_control_prefix(stmt)
        if (len(cs) == 20 and starts(cs, "SELECT", "PG_GET_CONSTRAINTDEF")
                and [t.value for t in cs[2:6]] == ["(", "OID", ")", "INTO"]
                and cs[6].value in single_text
                and [t.value for t in cs[7:12]] == ["FROM", "PG_CONSTRAINT", "WHERE", "CONNAME", "="]
                and [t.value for t in cs[13:16]] == ["AND", "CONRELID", "="]
                and [t.value for t in cs[17:20]] == [":", ":", "REGCLASS"]):
            conname = unquote_postgres_literal(cs[12])
            conrel = unquote_postgres_literal(cs[16])
            if conname and conrel:
                try:
                    rel_tokens, _ = lex(conrel, dialect)
                    rel_name, rel_end = name(rel_tokens, 0)
                except SqlError:
                    continue
                if rel_name and rel_end == len(rel_tokens):
                    catalog_defs[cs[6].value] = (rel_name, conname.lower())
        elif (len(cs) == 28 and starts(cs, "SELECT", "ARRAY_AGG")
              and [t.value for t in cs[2:16]] == ["(", "DISTINCT", "M", "[", "1", "]", "ORDER", "BY", "M", "[", "1", "]", ")", "INTO"]
              and cs[16].value in single_array
              and [t.value for t in cs[17:20]] == ["FROM", "REGEXP_MATCHES", "("]
              and cs[20].value in catalog_defs
              and cs[21].value == "," and cs[22].kind == "literal"
              and cs[23].value == "," and cs[24].kind == "literal"
              and [t.value for t in cs[25:28]] == [")", "AS", "M"]):
            kind_arrays[cs[16].value] = catalog_defs[cs[20].value]
        elif starts(cs, "SELECT", "STRING_AGG") and len(cs) >= 25:
            if [t.value for t in cs[2:5]] != ["(", "QUOTE_LITERAL", "("] or cs[5].kind != "word":
                continue
            alias = cs[5].value
            if [t.value for t in cs[6:8]] != [")", ","]:
                continue
            sep = unquote_postgres_literal(cs[8])
            if sep is None or sep.strip() != ",":
                continue
            at = 9
            if [t.value for t in cs[at:at + 3]] == ["ORDER", "BY", alias]:
                at += 3
            if [t.value for t in cs[at:at + 2]] != [")", "INTO"] or at + 2 >= len(cs):
                continue
            list_var = cs[at + 2].value
            if list_var not in single_text:
                continue
            tail = cs[at + 3:]
            if (len(tail) < 11 or [t.value for t in tail[:3]] != ["FROM", "UNNEST", "("]
                    or tail[3].value not in kind_arrays
                    or [t.value for t in tail[4:8]] != ["|", "|", "ARRAY", "["]
                    or [t.value for t in tail[-4:]] != ["]", ")", "AS", alias]
                    or len({alias, list_var, tail[3].value}) != 3):
                continue
            items = split(tail[8:-4], ",")
            if items and all(len(p) == 1 and bool(unquote_postgres_literal(p[0])) for p in items):
                kind_lists[list_var] = kind_arrays[tail[3].value]
    accepted: set[int] = set()
    preceding_drop: tuple[str, str] | None = None
    for stmt in statements:
        cs = procedural_statement(stmt)
        if starts(cs, "ALTER", "TABLE"):
            tbl, at = name(cs, 2)
            if tbl and len(cs) == at + 3 and starts(cs[at:], "DROP", "CONSTRAINT"):
                cname, cend = name(cs, at + 2)
                if cname and cend == len(cs):
                    preceding_drop = (tbl, cname)
                    continue
        at = 4 if (starts(cs, "EXECUTE", "PG_CATALOG") and len(cs) > 3 and cs[2].value == "." and kw(cs[3], "FORMAT")) else 2
        if (starts(cs, "EXECUTE", "FORMAT") or at == 4) and len(cs) >= at + 5 and cs[at].value == "(" and cs[-1].value == ")":
            args = split(cs[at + 1:-1], ",")
            if (len(args) == 2 and len(args[1]) == 1 and args[1][0].kind == "word"
                    and args[1][0].value in kind_lists and args[0]):
                expected_table, expected_constraint = kind_lists[args[1][0].value]
                parts: list[str] = []
                valid_literals = True
                for idx, tok in enumerate(args[0]):
                    val = unquote_postgres_literal(tok)
                    if val is None or (len(args[0]) > 1 and not tok.raw.startswith("'")):
                        valid_literals = False
                        break
                    if idx > 0 and tok.line <= args[0][idx - 1].line:
                        valid_literals = False
                        break
                    parts.append(val)
                if valid_literals:
                    template = "".join(parts)
                    if template.count("%s") == 1 and "%" not in template.replace("%s", ""):
                        try:
                            cmd, _ = lex(template.replace("%s", "'__guard_check_element__'"), dialect)
                            cmd_stmts = split(cmd, ";")
                        except SqlError:
                            cmd_stmts = []
                        if len(cmd_stmts) == 1 and starts(cmd_stmts[0], "ALTER", "TABLE"):
                            tbl, pos = name(cmd_stmts[0], 2)
                            clauses = split(cmd_stmts[0][pos:], ",")
                            add_clause = None
                            if len(clauses) == 2 and len(clauses[0]) == 3 and starts(clauses[0], "DROP", "CONSTRAINT"):
                                drop_name, _ = name(clauses[0], 2)
                                if drop_name == expected_constraint:
                                    add_clause = clauses[1]
                            elif len(clauses) == 1 and preceding_drop == (expected_table, expected_constraint):
                                add_clause = clauses[0]
                            if tbl == expected_table and add_clause and len(add_clause) >= 15 and starts(add_clause, "ADD", "CONSTRAINT"):
                                cname, cpos = name(add_clause, 2)
                                rest = add_clause[cpos:]
                                if (cname == expected_constraint and len(rest) == 14
                                        and kw(rest[0], "CHECK") and rest[1].value == "("
                                        and rest[2].kind in {"word", "identifier"}
                                        and [t.value for t in rest[3:8]] == ["=", "ANY", "(", "ARRAY", "["]
                                        and rest[8].kind == "literal"
                                        and [t.value for t in rest[9:14]] == ["]", ")", ")", "NOT", "VALID"]):
                                    accepted.add(id(cs[0]))
        preceding_drop = None
    return accepted


def catalog_only_search_path(header: list[Token]) -> bool:
    settings = [i for i, t in enumerate(header[:-1]) if kw(t, "SET")
                and header[i + 1].value.lower() == "search_path"]
    if len(settings) != 1:
        return False
    tail = header[settings[0] + 2:]
    if not tail or not (tail[0].value == "=" or kw(tail[0], "TO")):
        return False
    at, schemas = 1, []
    while at < len(tail):
        token = tail[at]
        if token.kind not in {"word", "identifier"}:
            return False
        schemas.append(token.value if token.kind == "identifier" else token.value.lower())
        at += 1
        if at >= len(tail) or tail[at].value != ",":
            break
        at += 1
    options = {"AS", "LANGUAGE", "SET", "TRANSFORM", "WINDOW", "IMMUTABLE", "STABLE",
               "VOLATILE", "LEAKPROOF", "NOT", "CALLED", "RETURNS", "STRICT", "SECURITY",
               "PARALLEL", "COST", "ROWS", "SUPPORT"}
    return (schemas in [["pg_catalog"], ["pg_catalog", "pg_temp"]]
            and (at == len(tail) or tail[at].kind == "word" and tail[at].value in options))


def qualified_name(tokens: list[Token], at: int) -> tuple[tuple[str, str] | None, int]:
    """Keep schema/name boundaries distinct from dots in quoted identifiers."""
    if (at + 2 >= len(tokens) or tokens[at].kind not in {"word", "identifier"}
            or tokens[at + 1].value != "." or tokens[at + 2].kind not in {"word", "identifier"}
            or at + 3 < len(tokens) and tokens[at + 3].value == "."):
        return None, at
    parts = tuple(t.value if t.kind == "identifier" else t.value.lower() for t in (tokens[at], tokens[at + 2]))
    return parts, at + 3


def mysql_trigger(stmt: list[Token]) -> list[Token] | None:
    """Return only the body after a complete MySQL trigger header.

    MySQL 8.4 grammar (read 2026-11-07):
    https://dev.mysql.com/doc/refman/8.4/en/create-trigger.html
    Event UPDATE/DELETE names are not executable mutations.
    """
    at = 0

    def take(*words: str) -> bool:
        nonlocal at
        if starts(stmt[at:], *words):
            at += len(words)
            return True
        return False

    def identifier(qualified: bool = False) -> bool:
        nonlocal at
        for component in range(2 if qualified else 1):
            if at >= len(stmt):
                return False
            token = stmt[at]
            if not (token.kind == "identifier" and token.value and token.raw.startswith("`")
                    or token.kind == "word" and re.fullmatch(r"[^\W\d][\w$]*", token.value)):
                return False
            at += 1
            if component == 0 and qualified and at < len(stmt) and stmt[at].value == ".":
                at += 1
            else:
                return True
        return True

    if not take("CREATE"):
        return None
    if take("DEFINER"):
        if at >= len(stmt) or stmt[at].value != "=":
            return None
        at += 1
        if take("CURRENT_USER"):
            if at + 1 < len(stmt) and [t.value for t in stmt[at:at + 2]] == ["(", ")"]:
                at += 2
        elif (at + 1 < len(stmt) and stmt[at].kind in {"word", "identifier", "literal"}
              and stmt[at + 1].kind == "literal" and stmt[at + 1].raw.startswith("@")):
            at += 2
        else:
            return None
    if not take("TRIGGER"):
        return None
    take("IF", "NOT", "EXISTS")
    if not identifier(qualified=True) or not (take("BEFORE") or take("AFTER")):
        return None
    if not (take("INSERT") or take("UPDATE") or take("DELETE")) or not take("ON"):
        return None
    if not identifier(qualified=True) or not take("FOR", "EACH", "ROW"):
        return None
    if (take("FOLLOWS") or take("PRECEDES")) and not identifier():
        return None
    return stmt[at:]


def postgres_trigger(stmt: list[Token]) -> list[Token] | None:
    """Return WHEN tokens for valid callback-reference DDL, not an inline procedural body.

    PostgreSQL 18 CREATE TRIGGER grammar (read 2026-11-02):
    https://www.postgresql.org/docs/18/sql-createtrigger.html
    This validates syntax, not catalog identity or the callback's runtime effects.
    Actual CREATE FUNCTION bodies are inspected independently by the caller.
    """
    at = 0

    def take(*words: str) -> bool:
        nonlocal at
        if starts(stmt[at:], *words):
            at += len(words)
            return True
        return False

    def identifier(qualified: bool = False) -> bool:
        nonlocal at
        def simple() -> bool:
            nonlocal at
            if at >= len(stmt):
                return False
            token = stmt[at]
            if not (token.kind == "identifier" and token.value and token.raw.startswith('"')
                    or token.kind == "word" and re.fullmatch(r"[^\W\d][\w$]*", token.value)):
                return False
            at += 1
            return True
        if not simple():
            return False
        if qualified and at < len(stmt) and stmt[at].kind == "symbol" and stmt[at].value == ".":
            at += 1
            return simple()
        return True

    def group() -> list[Token] | None:
        nonlocal at
        if at >= len(stmt) or stmt[at].kind != "symbol" or stmt[at].value != "(":
            return None
        start, depth = at + 1, 1
        at += 1
        while at < len(stmt):
            token = stmt[at]
            if token.kind == "symbol":
                depth += (token.value == "(") - (token.value == ")")
            at += 1
            if depth == 0:
                return stmt[start:at - 1]
        return None

    if not take("CREATE"):
        return None
    replace = take("OR", "REPLACE")
    constraint = take("CONSTRAINT")
    if constraint and replace or not take("TRIGGER") or not identifier():
        return None
    timing = "BEFORE" if take("BEFORE") else "AFTER" if take("AFTER") else "INSTEAD" if take("INSTEAD", "OF") else None
    if timing is None or constraint and timing != "AFTER":
        return None
    events: set[str] = set()
    columns = False
    while True:
        event = next((word for word in ("INSERT", "UPDATE", "DELETE", "TRUNCATE") if take(word)), None)
        if event is None or event in events:
            return None
        events.add(event)
        if event == "UPDATE" and take("OF"):
            columns = True
            if not identifier():
                return None
            while at < len(stmt) and stmt[at].kind == "symbol" and stmt[at].value == ",":
                at += 1
                if not identifier():
                    return None
        if not take("OR"):
            break
    if not take("ON") or not identifier(qualified=True):
        return None
    if constraint:
        if take("FROM") and not identifier(qualified=True):
            return None
        # PostgreSQL permits either order and repeated identical attributes.
        attributes: set[str] = set()
        while True:
            attribute = next((label for words, label in [
                (("NOT", "DEFERRABLE"), "NOT DEFERRABLE"), (("DEFERRABLE",), "DEFERRABLE"),
                (("INITIALLY", "IMMEDIATE"), "IMMEDIATE"), (("INITIALLY", "DEFERRED"), "DEFERRED")
            ] if take(*words)), None)
            if attribute is None:
                break
            attributes.add(attribute)
        if (attributes >= {"NOT DEFERRABLE", "DEFERRABLE"}
                or attributes >= {"IMMEDIATE", "DEFERRED"}
                or attributes >= {"NOT DEFERRABLE", "DEFERRED"}):
            return None
    if take("REFERENCING"):
        if constraint or timing != "AFTER" or columns or len(events) != 1:
            return None
        relations: set[str] = set()
        while True:
            relation = "OLD" if take("OLD") else "NEW" if take("NEW") else None
            if relation is None:
                break
            if (relation in relations or not take("TABLE")
                    or relation == "OLD" and not events & {"UPDATE", "DELETE"}
                    or relation == "NEW" and not events & {"UPDATE", "INSERT"}):
                return None
            relations.add(relation)
            take("AS")
            if not identifier():
                return None
        if not relations:
            return None
    row = False
    if take("FOR"):
        each = take("EACH")
        row = take("ROW")
        if not row and not take("STATEMENT") or constraint and not each:
            return None
    if (constraint or timing == "INSTEAD") and not row or "TRUNCATE" in events and row:
        return None
    if timing == "INSTEAD" and (columns or "TRUNCATE" in events):
        return None
    condition: list[Token] = []
    if take("WHEN"):
        condition = group()
        if not condition or timing == "INSTEAD" or any(kw(t, "SELECT") for t in condition):
            return None
    if not take("EXECUTE") or not (take("FUNCTION") or take("PROCEDURE")) or not identifier(qualified=True):
        return None
    args = group()
    if args is None or at != len(stmt):
        return None
    # Trigger arguments are string/numeric constants or names, never expressions
    # or normal function parameters. Keep empty/trailing comma slots invalid.
    parts = split(args, ",")
    comma = lambda t: t.kind == "symbol" and t.value == ","
    if args and (comma(args[0]) or comma(args[-1])
                 or any(comma(a) and comma(b) for a, b in zip(args, args[1:]))):
        return None

    def adjacent(left: Token, right: Token) -> bool:
        return left.offset >= 0 and left.offset + len(left.raw) == right.offset

    def constant(part: list[Token]) -> bool:
        if len(part) == 1:
            token = part[0]
            if (token.kind == "identifier" and token.raw.startswith('"')
                    or token.kind == "word" and re.fullmatch(r"[^\W\d][\w$]*", token.value)
                    or token.kind == "literal"):
                return True
        # E/U& string prefixes and newline-concatenated string constants are
        # still one Sconst. Prefixes and numeric pieces must be contiguous;
        # reconstructing after whitespace removal would accept expressions.
        strings = part
        if len(part) >= 2 and kw(part[0], "E") and adjacent(part[0], part[1]):
            strings = part[1:]
        elif (len(part) >= 3 and kw(part[0], "U") and part[1].kind == "symbol"
              and part[1].value == "&" and adjacent(part[0], part[1]) and adjacent(part[1], part[2])):
            strings = part[2:]
        if (strings and all(t.kind == "literal" and t.raw.startswith("'") for t in strings)
                and all(b.line > a.line + a.raw.count("\n") for a, b in zip(strings, strings[1:]))):
            return True
        digits = r"[0-9](?:_?[0-9])*"
        decimal = rf"(?:{digits}(?:\.(?:{digits})?)?|\.{digits})(?:[eE][+-]?{digits})?"
        based = r"0(?:[xX](?:_?[0-9a-fA-F])+|[oO](?:_?[0-7])+|[bB](?:_?[01])+)"
        return bool(all(adjacent(a, b) for a, b in zip(part, part[1:]))
                    and re.fullmatch(rf"(?:{decimal}|{based})", "".join(t.raw for t in part)))

    return condition if all(constant(part) for part in parts) else None


def constant_acl_execute(stmt: list[Token], dialect: str, catalog_format: bool = False) -> bool:
    """Inspect fixed ACL commands whose only substitution is a quoted role."""
    at = 4 if (starts(stmt, "EXECUTE", "PG_CATALOG") and len(stmt) > 3
               and stmt[2].value == "." and kw(stmt[3], "FORMAT")) else 2
    if (dialect != "postgres" or at == 2 and not (catalog_format and starts(stmt, "EXECUTE", "FORMAT"))
            or len(stmt) < at + 5 or stmt[at].value != "(" or stmt[-1].value != ")"):
        return False
    args = split(stmt[at + 1:-1], ",")
    if len(args) != 2 or len(args[0]) != 1 or args[0][0].kind != "literal":
        return False
    role, end = name(args[1], 0)
    if not role or end != len(args[1]):
        return False
    raw = args[0][0].raw
    dollar = DOLLAR.match(raw)
    if dollar:
        template = raw[len(dollar[0]):-len(dollar[0])]
    elif raw.startswith("'"):
        template = raw[1:-1].replace("''", "'")
    else:
        return False
    if template.count("%I") != 1 or "%" in template.replace("%I", ""):
        return False
    prefix, suffix = template.split("%I")
    if not re.fullmatch(r"\s*;?\s*", suffix):
        return False
    # Parse the prefix separately: a literal identifier can never impersonate
    # the placeholder, and %I cannot choose a schema or function target.
    try:
        command, _ = lex(prefix, dialect)
        quoted, _ = lex(prefix + '""', dialect)
    except SqlError:
        return False
    # Quoting the substituted role must add exactly one complete identifier.
    # An open line comment could otherwise swallow its opening quote and let
    # a newline inside the role change how the resulting command is parsed.
    if (len(quoted) != len(command) + 1 or quoted[:-1] != command
            or quoted[-1].kind != "identifier" or quoted[-1].raw != '""'):
        return False
    command.append(Token("%I", "role_placeholder", stmt[0].line))
    if len(command) < 7:
        return False
    grant, revoke = starts(command, "GRANT"), starts(command, "REVOKE")
    if not (grant or revoke) or not kw(command[-2], "TO" if grant else "FROM"):
        return False
    if starts(command[1:], "USAGE", "ON", "SCHEMA"):
        return len(command) == 7 and command[4].kind in {"word", "identifier"}
    if not starts(command[1:], "EXECUTE", "ON", "FUNCTION"):
        return False
    function, at = qualified_name(command, 4)
    signature = command[at:-2]
    depth = 0
    for i, token in enumerate(signature):
        if token.kind == "symbol":
            depth += (token.value == "(") - (token.value == ")")
        if depth <= 0 and i != len(signature) - 1:
            return False
    return bool(function and len(signature) >= 2 and signature[0].value == "("
                and signature[-1].value == ")" and depth == 0 and all(
                    t.kind in {"word", "identifier"} or t.value in {"(", ")", ",", ".", "[", "]"}
                    for t in signature))


def finite_read_query(sql: str, dialect: str, nesting: int, *, predicate: bool = False) -> bool:
    """One syntactically read-only query, with a small builtin call vocabulary.

    This is not a planner: relation definitions and column/operator types remain
    the database's responsibility, just as they do for static report queries.
    """
    tokens, _ = lex(sql, dialect)
    statements = split(tokens, ";")
    if len(statements) != 1 or not any(starts(tokens, w) for w in ("SELECT", "WITH")):
        return False
    forbidden = {"INSERT", "UPDATE", "DELETE", "MERGE", "INTO", "RETURNING", "CALL",
                 "EXECUTE", "COPY", "CREATE", "ALTER", "DROP", "TRUNCATE", "GRANT",
                 "REVOKE", "SELECTINTO", "LOCK", "FOR"}
    if any(t.kind == "word" and t.value in forbidden for t in tokens):
        return False
    calls = {"isfinite", "to_regclass"} if predicate else {"min", "max", "count", "sum", "avg", "bool_and", "bool_or", "coalesce",
             "nullif", "greatest", "least", "split_part", "to_timestamp", "extract"}
    types = {"text", "date", "timestamp", "timestamptz", "bigint", "integer", "int", "int4",
             "int8", "smallint", "boolean", "bool", "numeric", "decimal", "real", "float8"}
    for i in range(len(tokens) - 2):
        if [t.value for t in tokens[i:i + 2]] == [":", ":"]:
            target, _ = name(tokens, i + 2)
            if target.removeprefix("pg_catalog.") not in types:
                return False
    # Typed literals can invoke a user type's input function without ().
    literal_prefixes = {"SELECT", "WHEN", "THEN", "ELSE", "ZONE", "LIKE", "ILIKE",
                        "ESCAPE", "FROM", "BETWEEN", "AND", "OR", "IS"}
    for i, token in enumerate(tokens):
        if token.kind != "literal" or not i or tokens[i - 1].kind not in {"word", "identifier"}:
            continue
        before = tokens[i - 1]
        if before.kind == "word" and before.value in literal_prefixes:
            continue
        typed = before.value if before.kind == "identifier" else before.value.lower()
        if typed not in types:
            return False
        if i > 1 and tokens[i - 2].value == ".":
            qualified, _ = qualified_name(tokens, i - 3)
            if qualified != ("pg_catalog", typed):
                return False
    cte_columns: set[int] = set()
    if starts(tokens, "WITH"):
        at = 1
        while at < len(tokens):
            if tokens[at].kind not in {"word", "identifier"}:
                return False
            cte = at
            at += 1
            if at < len(tokens) and tokens[at].value == "(":
                columns, at = group(tokens, at)
                if any(len(part) != 1 or part[0].kind not in {"word", "identifier"}
                       for part in split(columns, ",")):
                    return False
                cte_columns.add(cte)
            if not starts(tokens[at:], "AS"):
                return False
            _, at = group(tokens, at + 1)
            if at >= len(tokens) or tokens[at].value != ",":
                break
            at += 1
        if not starts(tokens[at:], "SELECT"):
            return False
    syntax = {"AS", "IN", "EXISTS", "FILTER", "OVER", "ON", "LATERAL", "FROM"}
    for i, token in enumerate(tokens[:-1]):
        if tokens[i + 1].value != "(" or token.kind not in {"word", "identifier"}:
            continue
        qualified_call = i and tokens[i - 1].value == "."
        if i in cte_columns or token.kind == "word" and token.value in syntax and not qualified_call:
            continue
        function = token.value if token.kind == "identifier" else token.value.lower()
        if function not in calls:
            return False
        if i and tokens[i - 1].value == ".":
            qualified, _ = qualified_name(tokens, i - 2)
            if qualified != ("pg_catalog", function):
                return False
    return not token_violations(tokens, dialect, nesting)


def finite_query_executes(tokens: list[Token], dialect: str, catalog_format: bool,
                          nesting: int) -> set[int]:
    """Recognize a complete, bounded, local text-construction program.

    Unsupported syntax invalidates the whole proof. Every IF arm is explored;
    no condition is assumed true, and an uninitialized reaching value fails.
    Only one assignment per local per path is supported (a literal declaration
    default may precede it). Loops, handlers, nested blocks and SQL assignments
    cannot silently mutate a credited query. Bounds fail closed.
    """
    if dialect != "postgres" or not catalog_format:
        return set()
    limit, size_limit = 64, 1_000_000
    at = 0
    initial: dict[str, str | None] = {}

    def fail():
        raise ValueError("not a finite literal query program")

    def expression(parts, values):
        result, pos = "", 0
        while pos < len(parts):
            token = parts[pos]
            if token.kind == "literal":
                raw = token.raw
                dollar = DOLLAR.match(raw)
                value = raw[len(dollar[0]):-len(dollar[0])] if dollar else raw[1:-1].replace("''", "'") if raw.startswith("'") else None
            elif token.kind == "word":
                value = values.get(token.value)
            else:
                value = None
            if value is None:
                fail()
            result += value
            if len(result) > size_limit:
                fail()
            pos += 1
            if pos < len(parts):
                if [t.value for t in parts[pos:pos + 2]] != ["|", "|"]:
                    fail()
                pos += 2
                if pos == len(parts):
                    fail()
        if not parts:
            fail()
        return result

    def through(word):
        nonlocal at
        start, depth = at, 0
        while at < len(tokens):
            token = tokens[at]
            if depth == 0 and (token.value == word if word == ";" else kw(token, word)):
                parts = tokens[start:at]
                at += 1
                return parts
            if token.kind == "symbol":
                depth += (token.value == "(") - (token.value == ")")
            at += 1
        fail()

    def sequence(depth=0):
        nonlocal at
        if depth > 32:
            fail()
        nodes = []
        while at < len(tokens) and not any(kw(tokens[at], w) for w in ("END", "ELSE", "ELSIF")):
            if kw(tokens[at], "IF"):
                branches = []
                while kw(tokens[at], "IF") or kw(tokens[at], "ELSIF"):
                    at += 1
                    condition = through("THEN")
                    if not condition or any(t.kind == "word" and t.value in {
                            "CASE", "LOOP", "EXECUTE", "SELECT", "INTO", "UPDATE", "DELETE", "INSERT"} for t in condition):
                        fail()
                    if not finite_read_query("SELECT " + " ".join(t.raw for t in condition),
                                             dialect, nesting, predicate=True):
                        fail()
                    branches.append(sequence(depth + 1))
                    if at >= len(tokens):
                        fail()
                otherwise = []
                if kw(tokens[at], "ELSE"):
                    at += 1
                    otherwise = sequence(depth + 1)
                if not starts(tokens[at:], "END", "IF") or at + 2 >= len(tokens) or tokens[at + 2].value != ";":
                    fail()
                at += 3
                nodes.append(("if", branches + [otherwise]))
            else:
                nodes.append(("statement", through(";")))
        return nodes

    accepted: set[int] = set()
    generated: set[str] = set()

    def evaluate(nodes, states):
        for kind, node in nodes:
            if kind == "if":
                states = [state for branch in node for state in evaluate(branch, [(dict(v), set(w)) for v, w in states])]
            else:
                part = node
                if not part:
                    fail()
                if len(part) >= 4 and part[0].kind == "word" and [t.value for t in part[1:3]] == [":", "="]:
                    key = part[0].value
                    for values, written in states:
                        if key not in values or key in written:
                            fail()
                        values[key] = expression(part[3:], values)
                        written.add(key)
                elif starts(part, "RETURN", "QUERY", "EXECUTE"):
                    if (len(part) < 4 or part[3].kind != "word" or part[3].value not in initial):
                        fail()
                    if len(part) > 4:
                        if not kw(part[4], "USING") or len(part) < 6:
                            fail()
                        args = split(part[5:], ",")
                        if any(len(arg) != 1 or arg[0].kind != "word" for arg in args):
                            fail()
                    for values, _ in states:
                        query = values[part[3].value]
                        if query is None:
                            fail()
                        generated.add(query)
                        if len(generated) > limit or sum(map(len, generated)) > size_limit:
                            fail()
                        if not finite_read_query(query, dialect, nesting):
                            fail()
                    # An unreachable statement is still checked by the normal
                    # scanner; only credit an EXECUTE with a reaching state.
                    if states:
                        accepted.add(id(part[2]))
                elif len(part) == 1 and kw(part[0], "RETURN"):
                    states = []
                elif starts(part, "RAISE", "EXCEPTION") and len(part) == 3 and part[2].kind == "literal":
                    states = []
                elif len(part) == 1 and kw(part[0], "NULL"):
                    pass
                else:
                    fail()
            if len(states) > limit:
                fail()
        return states

    try:
        if at < len(tokens) and kw(tokens[at], "DECLARE"):
            at += 1
            while at < len(tokens) and not kw(tokens[at], "BEGIN"):
                declaration = through(";")
                if len(declaration) < 2 or declaration[0].kind != "word" or not kw(declaration[1], "TEXT"):
                    fail()
                key = declaration[0].value
                if key in initial:
                    fail()
                initial[key] = None
                if len(declaration) > 2:
                    if [t.value for t in declaration[2:4]] != [":", "="] or len(declaration) != 5 or declaration[4].kind != "literal":
                        fail()
                    initial[key] = expression(declaration[4:], {})
        if at >= len(tokens) or not kw(tokens[at], "BEGIN"):
            fail()
        at += 1
        nodes = sequence()
        if not starts(tokens[at:], "END") or any(t.value != ";" for t in tokens[at + 1:]):
            fail()
        evaluate(nodes, [(initial.copy(), set())])
        return accepted
    except (ValueError, IndexError, RecursionError):
        return set()


def conflict_update(stmt: list[Token], at: int) -> bool:
    """DO UPDATE is an upsert only after an INSERT's ON CONFLICT target.

    A procedural WHILE ... DO UPDATE instead executes a real UPDATE. Keep
    nested queries out of the clause search and require its target grammar.
    """
    if not at or not kw(stmt[at - 1], "DO") or not starts(stmt[at:], "UPDATE", "SET"):
        return False
    # A CTE/subquery owns its own INSERT and conflict clause. Search at the
    # UPDATE's enclosing parenthesis depth, not the outer statement's depth.
    scopes = []
    for i, token in enumerate(stmt[:at]):
        if token.kind == "symbol" and token.value == "(":
            scopes.append(i + 1)
        elif token.kind == "symbol" and token.value == ")":
            scopes.pop()
    if scopes:
        stmt, at = stmt[scopes[-1]:], at - scopes[-1]
    flat = top_level(stmt[:at - 1])
    on = next((i for i in range(len(flat) - 1, -1, -1) if starts(flat[i:], "ON", "CONFLICT")), None)
    if on is None or not any(kw(t, "INSERT") for t in flat[:on]):
        return False
    target_at = next(i for i, t in enumerate(stmt) if t is flat[on]) + 2
    if target_at < at - 1 and stmt[target_at].value == "(":
        target, end = group(stmt, target_at)
        if not target:
            return False
    elif starts(stmt[target_at:], "ON", "CONSTRAINT"):
        constraint, end = name(stmt, target_at + 2)
        if not constraint:
            return False
    else:
        return False
    predicate = stmt[end:at - 1]
    if not predicate:
        return True
    if not starts(predicate, "WHERE") or len(predicate) < 2:
        return False
    # CASE is an expression here, not a procedural control boundary. Parentheses
    # are already excluded by top_level; track nested unparenthesized CASEs too.
    cases = 0
    for token in top_level(predicate[1:]):
        if kw(token, "CASE"):
            cases += 1
        elif kw(token, "END") and cases:
            cases -= 1
        elif not cases and token.kind == "word" and token.value in {
                "BEGIN", "THEN", "ELSE", "LOOP", "WHILE", "REPEAT", "DO",
                "INSERT", "UPDATE", "DELETE", "SELECT"}:
            return False
    return cases == 0


def token_violations(tokens: list[Token], dialect: str, nesting: int = 0,
                     catalog_format: bool = False, finite_executes: set[int] | None = None,
                     historical_tables: set[str] | None = None,
                     marked_tokens: set[int] | None = None, *,
                     all_table_drops: bool = False,
                     proven_type_changes: frozenset[int] | set[int] = frozenset(),
                     verified_drops: frozenset[int] | set[int] = frozenset()) -> list[tuple[int, str]]:
    if nesting > 64:
        raise SqlError("procedural body nesting is too deep to inspect")
    findings: list[tuple[int, str]] = []
    defaults: set[tuple[str, str]] = set()
    created: set[str] = set()
    timeouts: set[str] = set()
    dropped_concurrent_indexes: set[tuple[str, str]] = set()
    statements = sql_statements(tokens, dialect)
    # A drop/recreate file never earns the fresh-table exemption. Keep the
    # independent DROP finding too. Procedural bodies cannot establish freshness.
    fresh_ddl = not nesting and not any(kw(t, "DROP") for t in tokens)
    prior_tables = set(historical_tables or ())
    uncertain_flow = nesting and any(t.kind == "word" and t.value in {"IF", "CASE", "LOOP", "EXCEPTION", "HANDLER", "ROLLBACK", "DO"} for t in tokens)
    for statement_index, stmt in enumerate(statements):
        # Analyze marked SQL normally so state and lexical errors remain real;
        # discard only this statement's policy findings, never its siblings'.
        out = [] if id(stmt[0]) in (marked_tokens or set()) else findings
        if uncertain_flow:
            # A conditional/loop may not run, and an exception handler can
            # continue after failed DDL. Credit facts only within one SQL
            # statement, where its clauses execute together.
            defaults.clear()
            created.clear()
            timeouts.clear()
            dropped_concurrent_indexes.clear()
        control_stmt = procedural_statement(stmt)
        trigger_condition = (postgres_trigger(control_stmt)
                             if dialect == "postgres" and routine_kind(control_stmt) == "TRIGGER" else None)
        # Valid trigger DDL contains event names and constant callback arguments,
        # not mutations. Only its WHEN expression needs the generic SQL scan.
        mysql_body = (mysql_trigger(control_stmt)
                      if dialect == "mysql" and routine_kind(control_stmt) == "TRIGGER" else None)
        # MySQL executes an inline body, inspected recursively in its own scope.
        scan_stmt = [] if mysql_body is not None else trigger_condition if trigger_condition is not None else stmt
        if starts(control_stmt, "ALTER") and has(control_stmt, "SET", "SCHEMA"):
            dropped_concurrent_indexes.clear()
        if dialect == "postgres":
            if (any(t.kind in {"word", "identifier"} and t.value.lower() == "search_path" for t in control_stmt)
                    or has(control_stmt, "RESET", "ALL")):
                dropped_concurrent_indexes.clear()
            timeout = timeout_setting(control_stmt)
            if timeout:
                param, valid = timeout
                if param == "*":
                    timeouts.clear()
                elif valid:
                    timeouts.add(param)
                else:
                    timeouts.discard(param)
            concurrent = concurrent_index_target(control_stmt)
            if concurrent:
                kind, target, conditional = concurrent
                if not {"lock_timeout", "statement_timeout"} <= timeouts:
                    out.append((control_stmt[0].line, f"{kind} INDEX CONCURRENTLY requires preceding non-zero lock_timeout and statement_timeout"))
                if kind == "DROP":
                    if target is not None:
                        dropped_concurrent_indexes.add(target)
                else:
                    if conditional:
                        out.append((
                            control_stmt[0].line,
                            "CREATE INDEX CONCURRENTLY IF NOT EXISTS skips an invalid index shell left by a timed-out build; "
                            "use DROP INDEX CONCURRENTLY IF EXISTS before unconditional CREATE INDEX CONCURRENTLY",
                        ))
                    if target is None or target not in dropped_concurrent_indexes:
                        out.append((
                            control_stmt[0].line,
                            "CREATE INDEX CONCURRENTLY requires a preceding DROP INDEX CONCURRENTLY IF EXISTS for the same index",
                        ))
                    elif target is not None:
                        dropped_concurrent_indexes.discard(target)
            elif trigger_condition is None and has(control_stmt, "CONCURRENTLY"):
                if not {"lock_timeout", "statement_timeout"} <= timeouts:
                    out.append((control_stmt[0].line, "CONCURRENTLY DDL requires preceding non-zero lock_timeout and statement_timeout"))
                if starts(control_stmt, "CREATE") and has(control_stmt, "INDEX"):
                    out.append((
                        control_stmt[0].line,
                        "CREATE INDEX CONCURRENTLY requires a preceding DROP INDEX CONCURRENTLY IF EXISTS for the same index",
                    ))
        definition = create_table_definition(stmt, dialect) if fresh_ddl else None
        fresh_body = definition[1] if definition and definition[0] not in prior_tables else []
        allowed_tokens = {id(t) for t in fresh_body}
        statement = " ".join(t.raw or t.value for t in stmt)
        out.extend((line, f"ON DELETE {action} changes child data; statement: {statement}")
                   for i, token in enumerate(scan_stmt)
                   for line, action in foreign_delete_actions(scan_stmt[i:i + 4])
                   if not (action == "CASCADE" and id(token) in allowed_tokens)
                   and kw(token, "ON"))
        if fresh_ddl:
            prior_tables.update(declared_table_tokens(stmt, dialect))
        if (not nesting and statement_index + 1 < len(statements)
                and executed_mode_change(control_stmt, dialect)):
            raise SqlError("SQL lexical mode change must be the final statement; use a separate migration")
        if lexical_mode_change(control_stmt):
            out.append((stmt[0].line, "SQL lexical mode change requires a contract reference"))
        non_dml_on = starts(control_stmt, "GRANT") or starts(control_stmt, "REVOKE")
        grant_start = len(scan_stmt) - len(control_stmt) if non_dml_on and trigger_condition is None else 0
        on_index = next((j for j in range(grant_start, len(scan_stmt)) if kw(scan_stmt[j], "ON")), len(scan_stmt)) if non_dml_on else 0
        for i, token in enumerate(scan_stmt):
            # GRANT/REVOKE privilege names are not executable SQL verbs. Keep
            # procedural prefixes and every following statement inspected.
            if non_dml_on and grant_start <= i < on_index:
                continue
            tail = scan_stmt[i:]
            if (id(token) not in verified_drops
                    and any(starts(tail, "DROP", obj) for obj in ("TABLE", "COLUMN", "SCHEMA", "DATABASE"))):
                out.append((token.line, "DROP " + tail[1].value))
            if starts(tail, "DROP", "TEMPORARY", "TABLE"):
                out.append((token.line, "DROP TEMPORARY TABLE"))
            if any(starts(tail, "DROP", obj) for obj in ("OWNED", "TYPE", "DOMAIN")):
                out.append((token.line, "DROP " + tail[1].value))
            if (kw(token, "TRUNCATE") and not (i + 1 < len(scan_stmt) and scan_stmt[i + 1].value == "(")):
                out.append((token.line, "TRUNCATE"))
            if kw(token, "RENAME"):
                out.append((token.line, "RENAME"))
            # PostgreSQL DELETE statements always have FROM, even in CTEs
            # and procedural bodies. FOR DELETE in RLS DDL only names an event.
            # Keep MERGE's THEN DELETE action guarded, and do not require FROM
            # in MySQL, whose multi-table syntax can put the targets first.
            delete = kw(token, "DELETE") and (
                dialect != "postgres" or starts(tail, "DELETE", "FROM")
                or (i and kw(scan_stmt[i - 1], "THEN") and has(scan_stmt[:i - 1], "MERGE", "INTO")))
            # Each mutation needs its own top-level WHERE. A WHERE in a nested
            # SELECT, quoted string, or a second statement does not qualify.
            if (delete or kw(token, "UPDATE")) and not (i and kw(scan_stmt[i - 1], "ON")):
                # Stop at the enclosing CTE/subquery boundary as well as the
                # statement end. A later CTE's WHERE cannot qualify this one.
                suffix, depth = [], 0
                for following in tail:
                    if following.kind == "symbol" and following.value == ")":
                        depth -= 1
                        if depth < 0:
                            break
                    if depth == 0:
                        suffix.append(following)
                    if following.kind == "symbol" and following.value == "(":
                        depth += 1
                lock_or_upsert = kw(token, "UPDATE") and i and (
                    any(kw(scan_stmt[i - 1], w) for w in ("FOR", "KEY", "ON"))
                    or conflict_update(scan_stmt, i))
                if not lock_or_upsert and not has(suffix, "WHERE"):
                    out.append((token.line, token.value + " without WHERE"))
        stmt = control_stmt
        if dialect == "postgres" and any(starts(stmt, "ALTER", kind) for kind in ("FUNCTION", "PROCEDURE", "ROUTINE")):
            function_name, _ = name(stmt, 2)
            if function_name.split(".")[-1] == "format":
                out.append((stmt[0].line, "formatter redefinition requires a contract reference"))
            if (any(t.kind in {"word", "identifier"} and t.value.lower() == "search_path" for t in stmt)
                    or has(stmt, "RESET", "ALL")):
                out.append((stmt[0].line, "routine search path change requires a contract reference"))
        routine = routine_kind(stmt)
        if routine:
            if routine == "FUNCTION":
                at = 4 if starts(stmt, "CREATE", "OR", "REPLACE", "FUNCTION") else 2
                function_name, _ = name(stmt, at)
                if function_name.split(".")[-1] == "format":
                    out.append((stmt[0].line, "formatter redefinition requires a contract reference"))
            out.extend(routine_violations(stmt, dialect, routine, nesting, all_table_drops=all_table_drops))
            if routine == "DO":
                # Executed bodies can remove defaults established outside,
                # but their local facts never authorize enclosing statements.
                defaults.clear()
                timeouts.clear()
                dropped_concurrent_indexes.clear()
        if (starts(stmt, "CALL") or starts(stmt, "EXECUTE") and id(stmt[0]) not in (finite_executes or set())
                and not constant_acl_execute(stmt, dialect, catalog_format)
                or starts(stmt, "PREPARE") or starts(stmt, "DELIMITER")):
            out.append((stmt[0].line, "procedural or dynamic SQL requires a contract reference"))
        if starts(stmt, "CREATE", "TABLE"):
            conditional = starts(stmt[2:], "IF", "NOT", "EXISTS")
            at = 5 if conditional else 2
            table, _ = name(stmt, at)
            # IF NOT EXISTS may leave a live table in place, so subsequent
            # required-column additions still need a default.
            if not conditional:
                created.add(table)
        table_at = 2 if starts(stmt, "ALTER", "TABLE") else 3 if starts(stmt, "ALTER", "FOREIGN", "TABLE") else None
        if table_at is None:
            continue
        if dialect == "sqlite":
            # SQLite also accepts legacy single-quoted table names and makes
            # COLUMN optional. ONLY is not a modifier here; it can be a name.
            at = table_at + 1
            if at < len(stmt) and stmt[at].kind == "symbol" and stmt[at].value == ".":
                at += 2
            if starts(stmt[at:], "DROP"):
                out.append((stmt[at].line, "DROP COLUMN"))
            continue
        at = table_at + 2 if starts(stmt[table_at:], "IF", "EXISTS") else table_at
        if at < len(stmt) and kw(stmt[at], "ONLY"):
            at += 1
        table, at = name(stmt, at)
        if dialect == "postgres" and at < len(stmt) and stmt[at].kind == "symbol" and stmt[at].value == "*":
            at += 1
        clauses = []
        for clause in split(stmt[at:], ","):
            pos = 2 if starts(clause, "ADD", "COLUMN") else 1
            if starts(clause, "ADD") and len(clause) > pos and clause[pos].value == "(" and clause[-1].value == ")":
                # MySQL also accepts ADD (a int, b int NOT NULL).
                clauses.extend([[clause[0], *part] for part in split(clause[pos + 1:-1], ",")])
            else:
                clauses.append(clause)
        for clause in clauses:
            flat = top_level(clause)
            if not flat:
                continue
            first = flat[0]
            safe_drops = ("CONSTRAINT",) if dialect == "postgres" else ("CONSTRAINT", "INDEX", "KEY", "PRIMARY", "FOREIGN", "CHECK")
            if kw(first, "DROP"):
                if not any(starts(flat[1:], safe) for safe in safe_drops):
                    out.append((first.line, "DROP COLUMN"))
                elif all_table_drops and id(first) not in verified_drops:
                    out.append((first.line, "ALTER TABLE DROP"))
            if starts(flat, "DISCARD", "TABLESPACE") or starts(flat, "CONVERT", "TO", "CHARACTER", "SET"):
                out.append((first.line, "table data discard or character set conversion"))
            if kw(first, "MODIFY") or kw(first, "CHANGE"):
                # Without the previous type no widening can be proved. This
                # also covers MySQL CHANGE's implicit column rename.
                out.append((first.line, "column type change or rename"))
            if kw(first, "ALTER"):
                at = 2 if starts(flat[1:], "COLUMN") else 1
                column, at = name(flat, at)
                rest = flat[at:]
                key = table, column
                if id(first) not in proven_type_changes and (starts(rest, "TYPE") or starts(rest, "SET", "DATA", "TYPE")):
                    out.append((first.line, "column type change (narrowing cannot be excluded)"))
                if starts(rest, "SET", "DEFAULT"):
                    defaults.add(key)
                if starts(rest, "DROP", "DEFAULT"):
                    defaults.discard(key)
                if starts(rest, "SET", "NOT", "NULL") and table not in created and key not in defaults:
                    out.append((first.line, "SET NOT NULL without a DEFAULT"))
            if kw(first, "ADD"):
                at = 2 if starts(flat[1:], "COLUMN") else 1
                if starts(flat[at:], "IF", "NOT", "EXISTS"):
                    at += 3
                if at < len(flat) and any(kw(flat[at], value) for value in ("CONSTRAINT", "PRIMARY", "UNIQUE", "FOREIGN", "CHECK", "EXCLUDE", "INDEX", "KEY", "VALUE")):
                    continue
                column, at = name(flat, at)
                rest = flat[at:]
                default = any(has(rest, key) for key in ("DEFAULT", "GENERATED", "IDENTITY", "SERIAL", "BIGSERIAL", "SMALLSERIAL", "AUTO_INCREMENT"))
                if default:
                    defaults.add((table, column))
                if table not in created and has(rest, "NOT", "NULL") and not default:
                    out.append((first.line, "ADD COLUMN NOT NULL without a DEFAULT"))
    return sorted(set(findings))


CONCURRENT_INDEX_MARKER = "-- migration:concurrent-index-v1 "
CONCURRENT_INDEX_RUNTIME = "atlas-qualified-v1"
DATA_MIGRATE_CONCURRENT_INDEX_RUNTIME = "data-migrate-v1"
SUPPORTED_CONCURRENT_INDEX_RUNTIMES = frozenset({
    CONCURRENT_INDEX_RUNTIME,
    DATA_MIGRATE_CONCURRENT_INDEX_RUNTIME,
})
INDEX_FORBIDDEN_WORDS = {
    "SELECT", "FROM", "WHERE", "INSERT", "UPDATE", "DELETE", "MERGE", "INTO", "RETURNING",
    "CALL", "EXECUTE", "COPY", "CREATE", "ALTER", "DROP", "TRUNCATE", "GRANT", "REVOKE",
    "SET", "RESET", "DISCARD", "DO", "BEGIN", "COMMIT", "ROLLBACK", "WITH", "UNION",
    "INTERSECT", "EXCEPT", "FOR", "LOCK", "TABLE", "INDEX", "CONCURRENTLY", "USING",
    "ON", "JOIN", "EXISTS",
}
INDEX_SQL_KEYWORDS = {
    "AND", "OR", "IN", "IS", "NOT", "NULL", "TRUE", "FALSE", "BETWEEN", "LIKE", "ILIKE",
    "SIMILAR", "TO", "ESCAPE", "CASE", "WHEN", "THEN", "ELSE", "END", "CAST", "AS",
    "ASC", "DESC", "NULLS", "FIRST", "LAST", "COLLATE", "ANY", "SOME", "ALL", "ARRAY",
}
INDEX_IMMUTABLE_FUNCTIONS = {
    "lower", "upper", "btrim", "trim", "ltrim", "rtrim", "coalesce", "nullif",
    "greatest", "least", "split_part", "length", "char_length", "octet_length",
    "substr", "substring", "replace", "md5", "abs", "floor", "ceil", "ceiling",
    "round", "trunc", "date_trunc", "extract",
}


def valid_index_scalar_tokens(tokens: list[Token], *, allow_boolean: bool) -> list[Token]:
    if not tokens:
        raise ValueError("empty SQL expression in concurrent index")
    stack: list[str] = []
    for token in tokens:
        if token.kind == "symbol":
            if token.value in {"(", "["}:
                stack.append(")" if token.value == "(" else "]")
            elif token.value in {")", "]"}:
                if not stack or stack.pop() != token.value:
                    raise ValueError("unbalanced parentheses in concurrent index expression")
            elif token.value == ";":
                raise ValueError("unexpected semicolon in concurrent index expression")
        elif token.kind == "word":
            if token.value in INDEX_FORBIDDEN_WORDS:
                raise ValueError("unsupported keyword in concurrent index expression")
            raw = token.raw or token.value
            if (token.value not in INDEX_SQL_KEYWORDS
                    and not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw)
                    and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", raw)):
                raise ValueError(f"unsupported word token in concurrent index expression: {raw}")
    if stack:
        raise ValueError("unclosed parentheses in concurrent index expression")
    for i, token in enumerate(tokens[:-1]):
        if tokens[i + 1].value != "(" or token.kind not in {"word", "identifier"}:
            continue
        if token.kind == "word" and token.value in {"AND", "OR", "NOT", "IN", "ANY", "SOME", "ALL", "CAST", "WHEN", "THEN", "ELSE", "BETWEEN"}:
            if token.value in {"AND", "OR", "NOT", "IN", "BETWEEN"} and not allow_boolean:
                raise ValueError("boolean IN predicate is not valid in an index key expression")
            continue
        fn = token.value if token.kind == "identifier" else token.value.lower()
        if fn not in INDEX_IMMUTABLE_FUNCTIONS:
            raise ValueError(f"unsupported function in concurrent index expression: {fn}")
        if i and tokens[i - 1].value == ".":
            qualified, _ = qualified_name(tokens, i - 2)
            if qualified != ("pg_catalog", fn):
                raise ValueError("schema-qualified function in concurrent index expression must use pg_catalog")
    if not allow_boolean:
        flat = top_level(tokens)
        if any(t.value == "," for t in flat):
            raise ValueError("index key expression must be a single scalar expression")
        if any(t.kind == "word" and t.value in {"AND", "OR", "IS", "IN", "ASC", "DESC", "NULLS", "FIRST", "LAST"} for t in flat):
            raise ValueError("index key expression cannot contain top-level predicate or sort modifiers")
    return tokens


def parse_index_scalar_sql(fragment: str, *, allow_boolean: bool) -> list[Token]:
    if (not isinstance(fragment, str) or not fragment.strip()
            or "--" in fragment or "/*" in fragment or ";" in fragment):
        raise ValueError("invalid SQL expression in concurrent index declaration")
    tokens, markers = lex(fragment, "postgres")
    if markers:
        raise ValueError("comments and markers are not allowed in concurrent index declaration expressions")
    return valid_index_scalar_tokens(tokens, allow_boolean=allow_boolean)


def canon_ident_name(name: str) -> tuple[str, str]:
    if (re.fullmatch(r"[a-z_][a-z0-9_$]*", name)
            and name.upper() not in INDEX_SQL_KEYWORDS
            and name.upper() not in INDEX_FORBIDDEN_WORDS):
        return ("id", name)
    return ("quoted_id", name)


def canon_index_tokens(tokens: list[Token]) -> tuple[tuple[str, str], ...]:
    out: list[tuple[str, str]] = []
    for token in tokens:
        if token.kind == "literal":
            val = unquote_postgres_literal(token)
            out.append(("literal", val if val is not None else token.raw))
        elif token.kind == "symbol":
            out.append(("symbol", token.value))
        elif token.kind == "word" and token.value in INDEX_SQL_KEYWORDS:
            out.append(("kw", token.value))
        elif token.kind == "identifier":
            out.append(canon_ident_name(token.value))
        else:
            raw = token.raw or token.value
            if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw):
                out.append(("num", raw.lower()))
            elif re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", raw) and token.value not in INDEX_FORBIDDEN_WORDS:
                out.append(("id", raw.lower()))
            else:
                out.append(("word", raw.lower()))
    return tuple(out)


def matches_declared_ident(token: Token, expected: str) -> bool:
    if token.kind == "identifier":
        return token.value == expected
    if token.kind == "word":
        return (token.raw or token.value) == expected and token.value.lower() == expected
    return False


def concurrent_index_violations(sql: str, tokens: list[Token], dialect: str,
                                runtime: str) -> list[tuple[int, str]]:
    """A declaration generates the entire supported statement, not an exemption.

    Earlier SET/DROP statements do not survive Atlas partial resume. A caller
    adopts this contract only with a runner that bounds every new connection,
    qualifies the exact interrupted CREATE, and validates the resulting index.
    """
    if dialect != "postgres":
        return []
    creates = [t.line for i, t in enumerate(tokens) if starts(tokens[i:], "CREATE", "INDEX", "CONCURRENTLY")
               or starts(tokens[i:], "CREATE", "UNIQUE", "INDEX", "CONCURRENTLY")]
    header, body = [], []
    for line in sql.splitlines():
        if not body and (not line.strip() or line.lstrip().startswith("--")):
            header.append(line.strip())
        else:
            body.append(line)
    declarations = [line[len(CONCURRENT_INDEX_MARKER):] for line in header
                    if line.startswith(CONCURRENT_INDEX_MARKER)]
    if not creates and not declarations:
        return []
    line = creates[0] if creates else 1

    def fail(reason):
        return [(line, "concurrent index: " + reason)]

    if runtime not in SUPPORTED_CONCURRENT_INDEX_RUNTIMES:
        return fail("requires explicit adoption of the data-migrate-v1 or atlas-qualified-v1 runtime contract")
    if runtime == CONCURRENT_INDEX_RUNTIME:
        if not sql.startswith("-- atlas:txmode none\n\n"):
            return fail("atlas:txmode none must be the first line, separated from content by a blank line")
        if (len(declarations) != 1 or header.count("-- atlas:txmode none") != 1
                or any(line.startswith("-- atlas:") and line != "-- atlas:txmode none" for line in header)):
            return fail("requires one versioned declaration and -- atlas:txmode none")
    else:
        if len(declarations) != 1:
            return fail("requires one versioned declaration")
    try:
        def unique_fields(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate declaration field")
                result[key] = value
            return result

        declaration = json.loads(declarations[0], object_pairs_hook=unique_fields)
        required = {"schema", "table", "index", "columns", "lock_timeout_ms", "statement_timeout_ms"}
        if (not isinstance(declaration, dict) or not required <= declaration.keys()
                or declaration.keys() - required - {"where_null", "where"}
                or ("where_null" in declaration and "where" in declaration)):
            raise ValueError("unsupported declaration fields")

        def quote(value):
            if (not isinstance(value, str) or not value or len(value.encode("utf-8")) > 63
                    or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)):
                raise ValueError("identifiers must contain 1–63 UTF-8 bytes and no control characters")
            return '"' + value.replace('"', '""') + '"'

        lock, statement = declaration["lock_timeout_ms"], declaration["statement_timeout_ms"]
        if not (type(lock) is int and type(statement) is int and 0 < lock <= 3000
                and lock < statement <= 240000):
            raise ValueError("integer bounds require 0 < lock_timeout_ms <= 3000 and lock_timeout_ms < statement_timeout_ms <= 240000")
        columns = declaration["columns"]
        if not isinstance(columns, list) or not columns:
            raise ValueError("one or more plain index columns are required")
        quote(declaration["index"])
        quote(declaration["schema"])
        quote(declaration["table"])
        body_sql = "\n".join(body).strip()
        if "where" not in declaration and all(isinstance(col, str) for col in columns):
            if not any("(" in col for col in columns):
                expected = (f'CREATE INDEX CONCURRENTLY {quote(declaration["index"])} '
                            f'ON {quote(declaration["schema"])}.{quote(declaration["table"])} '
                            f'USING btree ({", ".join(quote(column) for column in columns)})')
                if declaration.get("where_null") is not None:
                    expected += f' WHERE {quote(declaration["where_null"])} IS NULL'
                expected += ";"
                if body_sql != expected:
                    raise ValueError("SQL must be the exact declared single nonunique concurrent CREATE; no IF NOT EXISTS, SET, DROP, expression or extra statement")
                return []
            try:
                expected = (f'CREATE INDEX CONCURRENTLY {quote(declaration["index"])} '
                            f'ON {quote(declaration["schema"])}.{quote(declaration["table"])} '
                            f'USING btree ({", ".join(quote(column) for column in columns)})')
                if declaration.get("where_null") is not None:
                    expected += f' WHERE {quote(declaration["where_null"])} IS NULL'
                expected += ";"
            except ValueError:
                expected = None
            if expected is not None and body_sql == expected:
                return []

        if "where" in declaration:
            where_tokens = parse_index_scalar_sql(declaration["where"], allow_boolean=True)
            expected_where: tuple[tuple[str, str], ...] | None = canon_index_tokens(where_tokens)
        elif declaration.get("where_null") is not None:
            wn = declaration["where_null"]
            quote(wn)
            expected_where = (canon_ident_name(wn), ("kw", "IS"), ("kw", "NULL"))
        else:
            expected_where = None

        if not body_sql.endswith(";") or "--" in body_sql or "/*" in body_sql:
            raise ValueError("SQL must be a single comment-free CREATE INDEX CONCURRENTLY statement")
        body_tokens, body_markers = lex(body_sql, "postgres")
        stmts = split(body_tokens, ";")
        if (body_markers or not body_tokens or body_tokens[-1].value != ";"
                or len(stmts) != 1 or sum(1 for t in top_level(body_tokens) if t.value == ";") != 1):
            raise ValueError("SQL must be the exact declared single nonunique concurrent CREATE")
        stmt = stmts[0]
        if (len(stmt) < 9 or not starts(stmt, "CREATE", "INDEX", "CONCURRENTLY")
                or starts(stmt[3:], "IF", "NOT", "EXISTS")
                or not matches_declared_ident(stmt[3], declaration["index"])
                or not kw(stmt[4], "ON")
                or not matches_declared_ident(stmt[5], declaration["schema"])
                or stmt[6].value != "."
                or not matches_declared_ident(stmt[7], declaration["table"])):
            raise ValueError("SQL must match declared index, schema, and table on a single nonunique concurrent CREATE")
        at = 8
        if starts(stmt[at:], "USING"):
            if not starts(stmt[at:], "USING", "BTREE") or (stmt[at + 1].raw or stmt[at + 1].value).lower() != "btree":
                raise ValueError("concurrent index USING clause must be btree")
            at += 2
        if at >= len(stmt) or stmt[at].value != "(":
            raise ValueError("concurrent index requires parenthesized key list")
        key_group, at = group(stmt, at)
        actual_parts = split(key_group, ",")
        top_level_commas = sum(1 for t in top_level(key_group) if t.value == ",")
        if len(actual_parts) != len(columns) or top_level_commas != len(columns) - 1:
            raise ValueError("concurrent index key count does not match declaration")
        for actual_part, col in zip(actual_parts, columns):
            if isinstance(col, dict):
                if set(col.keys()) != {"expr"} or not isinstance(col["expr"], str):
                    raise ValueError("expression column entry must be {\"expr\": \"...\"}")
                expr_tokens = parse_index_scalar_sql(col["expr"], allow_boolean=False)
                if not any(t.value == "(" for t in expr_tokens):
                    raise ValueError("expression column entry must contain a function or parenthesized expression")
                valid_index_scalar_tokens(actual_part, allow_boolean=False)
                if canon_index_tokens(actual_part) != canon_index_tokens(expr_tokens):
                    raise ValueError("concurrent index key expression does not match declaration")
            elif isinstance(col, str):
                if len(actual_part) == 1 and matches_declared_ident(actual_part[0], col):
                    quote(col)
                elif "(" in col:
                    expr_tokens = parse_index_scalar_sql(col, allow_boolean=False)
                    valid_index_scalar_tokens(actual_part, allow_boolean=False)
                    if canon_index_tokens(actual_part) != canon_index_tokens(expr_tokens):
                        raise ValueError("concurrent index key expression does not match declaration")
                else:
                    quote(col)
                    raise ValueError("concurrent index key column does not match declaration")
            else:
                raise ValueError("index columns must be identifier strings or {\"expr\": ...} objects")
        if expected_where is None:
            if at != len(stmt):
                raise ValueError("unexpected trailing clause in concurrent index statement")
        else:
            if not starts(stmt[at:], "WHERE"):
                raise ValueError("missing declared WHERE predicate in concurrent index statement")
            actual_where = stmt[at + 1:]
            valid_index_scalar_tokens(actual_where, allow_boolean=True)
            if canon_index_tokens(actual_where) != expected_where:
                raise ValueError("concurrent index WHERE predicate does not match declaration")
    except (ValueError, TypeError, KeyError, UnicodeError) as exc:
        return fail(str(exc))
    return []




def is_zero_lock_timeout(stmt: list[Token]) -> bool:
    """Return True if stmt is SET [SESSION] lock_timeout = 0 / '0s' / '0ms'."""
    if not starts(stmt, "SET"):
        return False
    at = 2 if len(stmt) > 1 and stmt[1].kind == "word" and stmt[1].value == "SESSION" else 1
    if at >= len(stmt) or stmt[at].kind not in {"word", "identifier"} or stmt[at].value.lower() != "lock_timeout":
        return False
    tail = stmt[at + 1:]
    if len(tail) != 2 or not (tail[0].value == "=" or kw(tail[0], "TO")):
        return False
    val = tail[1]
    if val.kind == "word":
        return (val.raw or val.value) == "0"
    if val.kind == "literal":
        text = unquote_postgres_literal(val)
        return bool(text is not None and re.fullmatch(r"\s*0+(?:\.0+)?\s*(?:us|ms|s|min|h|d)?\s*", text, re.I))
    return False


def asserts_index_valid(later_sql: str, index_name: str) -> bool:
    """Return True if later_sql asserts pg_index.indisvalid for index_name and raises on failure."""
    stripped = re.sub(r"/\*[\s\S]*?\*/", " ", later_sql)
    stripped = re.sub(r"--[^\n]*", " ", stripped)
    if not (re.search(r"\bpg_index\b", stripped, re.I)
            and re.search(r"\bindisvalid\b", stripped, re.I)
            and re.search(r"\braise\s+exception\b", stripped, re.I)):
        return False
    pattern = rf"(?<![\w$]){re.escape(index_name)}(?![\w$])"
    return bool(re.search(pattern, stripped, re.I))


def paired_concurrent_index_valid(sql: str, tokens: list[Token], dialect: str,
                                  later_bodies: tuple[str, ...] | list[str] = ()) -> bool:
    """Return True if sql is a resume-safe concurrent index file paired with a later validity check."""
    if dialect != "postgres" or not later_bodies:
        return False
    if not re.search(r"^\s*--\s*(?:atlas|data-migrate):txmode\s+none\b", sql, re.I | re.M):
        return False
    lock_zero = False
    stmt_positive = False
    created_indexes: list[str] = []
    for stmt in split(tokens, ";"):
        if not stmt:
            continue
        if is_zero_lock_timeout(stmt):
            lock_zero = True
            continue
        timeout = timeout_setting(stmt)
        if timeout is not None:
            param, valid = timeout
            if param == "*":
                lock_zero = False
                stmt_positive = False
            elif param == "lock_timeout":
                lock_zero = False
            elif param == "statement_timeout":
                stmt_positive = valid
            continue
        if starts(stmt, "COMMENT", "ON", "INDEX"):
            continue
        concurrent = concurrent_index_target(stmt)
        if concurrent is not None:
            kind, target, conditional = concurrent
            if kind == "CREATE" and conditional and target is not None and lock_zero and stmt_positive:
                created_indexes.append(target[1])
                continue
        return False
    if not created_indexes:
        return False
    return all(any(asserts_index_valid(body, idx) for body in later_bodies) for idx in created_indexes)


def check_sql(sql: str, dialect: str, concurrent_index_runtime: str = "",
              later_bodies: tuple[str, ...] | list[str] = (), *,
              historical_tables: set[str] | None = None,
              type_history: ColumnTypeHistory | None = None) -> list[tuple[int, str]]:
    tokens, markers = lex(sql, dialect)
    if (concurrent_index_runtime != CONCURRENT_INDEX_RUNTIME
            and paired_concurrent_index_valid(sql, tokens, dialect, later_bodies)):
        return []
    # Lexical failures remain errors even when a marker is present.
    marked_tokens = {id(tokens[m.next_token]) for m in markers if m.next_token < len(tokens)}
    proven = set()
    if dialect == "postgres" and has_alter_type(tokens):
        facts = type_history if type_history is not None else ColumnTypeHistory()
        proven = facts.replay(sql_statements(tokens, dialect), dialect)
    errors = token_violations(tokens, dialect, historical_tables=historical_tables,
                              marked_tokens=marked_tokens, proven_type_changes=proven)
    # A released-expand reference does not prove resumability or effective
    # connection bounds. Operational findings are never marker exemptions.
    operational = concurrent_index_violations(sql, tokens, dialect, concurrent_index_runtime)
    if not operational and dialect == "postgres" and any(
            starts(tokens[i:], "CREATE", "INDEX", "CONCURRENTLY")
            or starts(tokens[i:], "CREATE", "UNIQUE", "INDEX", "CONCURRENTLY")
            for i in range(len(tokens))):
        # A valid declaration proves the entire file is exactly one supported
        # CREATE with runtime-owned cleanup and startup bounds. The legacy
        # SET/DROP heuristic contradicts that contract and must not re-admit
        # unconditional cleanup or connection-local SET statements.
        return []
    return operational + errors


class Column(NamedTuple):
    sql_type: TypeSignature
    required: bool
    default: bool
    line: int


class Table(NamedTuple):
    columns: dict[str, Column]
    options: tuple[tuple[str, str], ...]
    foreign_actions: dict[tuple, int]
    line: int


DROP_FINDINGS = {"DROP TABLE", "DROP TEMPORARY TABLE", "DROP COLUMN", "ALTER TABLE DROP",
                 "opaque procedural body requires a contract reference",
                 "procedural or dynamic SQL requires a contract reference"}


def proof_name(token: Token, dialect: str) -> str:
    """Limit the proof grammar to unambiguous, non-truncating identifiers."""
    raw = token.raw
    if token.kind == "word" and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,62}", raw):
        return raw.lower()
    if token.kind == "identifier" and raw.startswith('"') and re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]{0,62}', token.value):
        return token.value if dialect == "postgres" else token.value.lower()
    raise SqlError("unsupported identifier in expand proof")


def proof_literal(token: Token) -> str | None:
    if token.kind == "literal" and re.fullmatch(r"'[A-Za-z0-9_.-]+'", token.raw):
        return token.raw[1:-1]
    return None


def equality_pin(expr: list[Token], dialect: str) -> tuple[str, str] | None:
    if len(expr) == 3 and expr[1].kind == "symbol" and expr[1].value == "=":
        value = proof_literal(expr[2])
        if value is not None:
            return proof_name(expr[0], dialect), value
    return None


def admits_pin(expr: list[Token], pin: tuple[str, str], dialect: str) -> bool:
    column, literal = pin
    if equality_pin(expr, dialect) == pin:
        return True
    # TEXT equality to a nonempty ASCII literal implies nonempty TEXT. pg_catalog
    # is PostgreSQL's implicit first lookup for length under default settings.
    at = 2 if dialect == "postgres" and starts(expr, "PG_CATALOG") and len(expr) > 2 and expr[1].value == "." else 0
    if (len(expr) == at + 6 and kw(expr[at], "LENGTH")
            and all(expr[at + i].kind == "symbol" and expr[at + i].value == symbol
                    for i, symbol in ((1, "("), (3, ")"), (4, ">"))) and kw(expr[-1], "0")):
        return proof_name(expr[at + 2], dialect) == column
    if len(expr) >= 4 and kw(expr[1], "IN") and proof_name(expr[0], dialect) == column:
        body, end = group(expr, 2)
        parts = split(body, ",")
        if len(body) != 2 * len(parts) - 1 or any(len(part) != 1 for part in parts):
            return False
        values = [proof_literal(part[0]) for part in parts]
        return end == len(expr) and None not in values and literal in values
    return False


def pg_alter(stmt: list[Token]) -> tuple[tuple[str, str], list[list[Token]]] | None:
    if not starts(stmt, "ALTER", "TABLE"):
        return None
    if len(stmt) < 6 or stmt[3].kind != "symbol" or stmt[3].value != ".":
        return None
    return (proof_name(stmt[2], "postgres"), proof_name(stmt[4], "postgres")), split(stmt[5:], ",")


def pg_named_check(clause: list[Token]):
    if not (len(clause) > 4 and starts(clause, "ADD", "CONSTRAINT") and kw(clause[3], "CHECK")):
        return None
    body, end = group(clause, 4)
    tail = clause[end:]
    if tail and not (len(tail) == 2 and starts(tail, "NOT", "VALID")):
        raise SqlError("unsupported CHECK declaration in expand proof")
    return proof_name(clause[2], "postgres"), body, bool(tail)


def pg_pin_reference(clause: list[Token], column: str) -> bool:
    # Allow only the companion FK on the same finite pin, not arbitrary
    # new key checks hidden inside the replacement ALTER.
    if not (len(clause) == 18 and starts(clause, "ADD", "CONSTRAINT")
            and starts(clause[3:], "FOREIGN", "KEY") and kw(clause[8], "REFERENCES")
            and starts(clause[15:], "ON", "DELETE", "RESTRICT")
            and all(clause[i].kind == "symbol" and clause[i].value == symbol
                    for i, symbol in ((5, "("), (7, ")"), (10, "."), (12, "("), (14, ")")))):
        return False
    for i in (2, 9, 11, 13):
        proof_name(clause[i], "postgres")
    return proof_name(clause[6], "postgres") == column


def pg_check_expands(previous: list[str], candidate: list[list[Token]]) -> set[int]:
    """Prove a finite TEXT pin, then recognize replacements on the same ALTER.

    A NOT VALID pin alone says nothing about existing rows. Accept it only
    immediately after a fresh column was populated with that exact default.
    Track identity by qualified table and constraint, never by suffix or line.
    """
    pins = {}
    fresh = None
    allowed = {}
    prior = [stmt for body in previous for stmt in sql_statements(lex(body, "postgres")[0], "postgres")]
    candidate_ids = {id(stmt) for stmt in candidate}
    for stmt in [*prior, *candidate]:
        is_candidate = id(stmt) in candidate_ids
        # Unknown schema control can replace a constraint or change expression
        # resolution. Even committed SQL is not an authority after such a change.
        if (any(starts(stmt, *w) for w in (("DO",), ("CALL",), ("EXECUTE",), ("SET",), ("RESET",),
                                         ("DISCARD",), ("ROLLBACK",), ("ABORT",), ("SAVEPOINT",), ("RELEASE",),
                                         ("START", "TRANSACTION"), ("BEGIN",), ("COMMIT",), ("END",),
                                         ("DROP", "SCHEMA"), ("ALTER", "SCHEMA"), ("DROP", "TABLE"),
                                         ("ALTER", "FOREIGN", "TABLE"), ("CREATE", "CAST"),
                                         ("CREATE", "OPERATOR"), ("CREATE", "DOMAIN")))
                or any(t.kind in {"word", "identifier"} and t.value.lower() in {
                    "search_path", "set_config", "standard_conforming_strings", "event", "inherit", "inherits", "partition"
                } for t in stmt)
                or (routine_kind(stmt) == "FUNCTION" and any(t.value.lower() == "length" for t in stmt[:8]))):
            pins.clear()
            fresh = None
            if is_candidate:
                return set()
            continue
        alter = pg_alter(stmt)
        if alter is None:
            if starts(stmt, "ALTER", "TABLE"):
                # The unqualified name could resolve to a tracked table.
                pins.clear()
                if is_candidate:
                    return set()
            fresh = None
            continue
        table, clauses = alter
        if not clauses:
            pins.clear()
        checks = [pg_named_check(clause) for clause in clauses]
        drops = []
        for clause in clauses:
            if starts(clause, "DROP", "CONSTRAINT"):
                at = 4 if starts(clause[2:], "IF", "EXISTS") else 2
                if len(clause) > at:
                    constraint = proof_name(clause[at], "postgres")
                    pin = pins.get((table, constraint))
                    if len(clause) == at + 1 or (len(clause) == at + 2 and kw(clause[-1], "RESTRICT")):
                        drops.append((clause, constraint, pin))
        if is_candidate and len(drops) == 1 and drops[0][2] is not None:
            clause, _, pin = drops[0]
            replacements = [check for check in checks if check]
            if (replacements and any(not check[2] and admits_pin(check[1], pin, "postgres") for check in replacements)
                    and all(admits_pin(check[1], pin, "postgres") for check in replacements)
                    and all(other is clause or check is not None or pg_pin_reference(other, pin[0])
                            for other, check in zip(clauses, checks))):
                allowed[table] = id(clause[0])
        elif is_candidate and table in allowed and any(
                has(clause, "CHECK") or starts(clause, "VALIDATE") or starts(clause, "ALTER")
                for clause in clauses):
            # A later check or column mutation invalidates the obligation proved
            # for the replacement. Prove the whole replacement in one ALTER.
            del allowed[table]
        # No unsupported mutation may leave a stale fact about this table.
        if not all(check is not None or starts(clause, "ADD", "COLUMN")
                   for clause, check in zip(clauses, checks)):
            pins = {key: pin for key, pin in pins.items() if key[0] != table}
        if len(clauses) == 1 and checks[0]:
            constraint, expr, _ = checks[0]
            pin = equality_pin(expr, "postgres")
            key = table, constraint
            if pin is not None and fresh == (table, *pin) and key not in pins:
                pins[key] = pin
            else:
                pins.pop(key, None)
        fresh = None
        if len(clauses) == 1:
            col = clauses[0]
            if (len(col) == 8 and starts(col, "ADD", "COLUMN") and starts(col[3:], "TEXT", "NOT", "NULL", "DEFAULT")
                    and (literal := proof_literal(col[-1])) is not None):
                fresh = table, proof_name(col[2], "postgres"), literal
    return set(allowed.values())


class FiniteCheck(NamedTuple):
    column: str
    values: frozenset[str | int]


def finite_check(expr: list[Token], dialect: str) -> FiniteCheck | None:
    """Parse exactly identifier IN (homogeneous literals), with no trailing expression."""
    if len(expr) < 4 or not kw(expr[1], "IN") or expr[2][:2] != ("(", "symbol"):
        return None
    column = proof_name(expr[0], dialect)
    body, end = group(expr, 2)
    parts = split(body, ",")
    if end != len(expr) or not parts or len(body) != sum(map(len, parts)) + len(parts) - 1:
        return None
    values: set[str | int] = set()
    for part in parts:
        if (len(part) == 1 and part[0].kind == "literal"
                and re.fullmatch(r"'(?:[^'\\\x00]|'')*'", part[0].raw)):
            values.add(part[0].raw[1:-1].replace("''", "'"))
            continue
        if not (len(part) == 1 or len(part) == 2 and part[0][:2] in {("+", "symbol"), ("-", "symbol")}):
            return None
        digits = part[-1]
        # No promotion of the IN list to a different common type.
        if digits.kind != "word" or not re.fullmatch(r"[0-9]{1,10}", digits.raw):
            return None
        value = int(digits.raw) * (-1 if part[0].value == "-" else 1)
        if not -(2**31) < value < 2**31:
            return None
        values.add(value)
    if len({type(value) for value in values}) != 1:
        return None
    return FiniteCheck(column, frozenset(values))


def pg_finite_relation(stmt: list[Token], at: int) -> tuple[tuple[str, ...], int]:
    parts, end = snapshot_name(stmt, at, "postgres")
    if len(parts) > 2:
        raise SqlError("unsupported relation in CHECK proof")
    return relation_key(tuple(proof_name(t, "postgres") for t in stmt[at:end:2]), "postgres"), end


def pg_finite_alter(stmt: list[Token]):
    if not starts(stmt, "ALTER", "TABLE"):
        return None
    at = 4 if starts(stmt[2:], "IF", "EXISTS") else 2
    table, end = pg_finite_relation(stmt, at + int(starts(stmt[at:], "ONLY")))
    return table, split(stmt[end:], ",")


def pg_finite_drop(clause: list[Token]) -> str | None:
    if starts(clause, "DROP", "CONSTRAINT"):
        at = 4 if starts(clause[2:], "IF", "EXISTS") else 2
        if len(clause) == at + 1 or len(clause) == at + 2 and kw(clause[-1], "RESTRICT"):
            return proof_name(clause[at], "postgres")
    return None


def pg_finite_add(definition: list[Token]):
    at = 2 if starts(definition, "CONSTRAINT") else 0
    if not starts(definition[at:], "CHECK"):
        return None
    if len(definition) <= at + 1 or definition[at + 1][:2] != ("(", "symbol"):
        raise SqlError("expected CHECK expression")
    body, end = group(definition, at + 1)
    return (proof_name(definition[1], "postgres") if at else None), body, definition[end:]


def pg_finite_barrier(stmt: list[Token]) -> bool:
    return (any(starts(stmt, *prefix) for prefix in (
        ("DO",), ("CALL",), ("EXECUTE",), ("PREPARE",), ("SET",), ("RESET",), ("DISCARD",),
        ("ROLLBACK",), ("ABORT",), ("SAVEPOINT",), ("RELEASE",),
        ("DROP", "SCHEMA"), ("ALTER", "SCHEMA"), ("ALTER", "FOREIGN", "TABLE"),
        ("CREATE", "EVENT", "TRIGGER"), ("ALTER", "EVENT", "TRIGGER"),
        ("CREATE", "EXTENSION"), ("ALTER", "EXTENSION"), ("DROP", "EXTENSION"),
        ("CREATE", "CAST"), ("DROP", "CAST"), ("CREATE", "OPERATOR"),
        ("DROP", "OPERATOR"), ("ALTER", "OPERATOR"), ("DROP", "OWNED"), ("IMPORT", "FOREIGN", "SCHEMA"),
    )) or starts(stmt, "SELECT") and has(top_level(stmt), "INTO")
        or any(t.kind in {"word", "identifier"} and t.value.lower() == "set_config" for t in stmt))


def pg_create_checks(definitions: list[list[Token]]):
    for definition in definitions:
        if table_constraint(definition, "postgres"):
            if check := pg_finite_add(definition):
                yield check
            continue
        flat = {id(t) for t in top_level(definition)}
        for i, token in enumerate(definition):
            if id(token) in flat and kw(token, "CHECK"):
                start = i - 2 if i >= 2 and kw(definition[i - 2], "CONSTRAINT") else i
                name, body, tail = pg_finite_add(definition[start:])
                options = tail if starts(tail, "NO", "INHERIT") or starts(tail, "NOT", "ENFORCED") else []
                yield name, body, options


def pg_multicolumn_check(expr: list[Token], columns: dict[str, list[Token]]) -> bool:
    """Prove that a simple two-column invariant gets table_check, not table_column_check."""
    if not expr or expr[0][:2] != ("(", "symbol"):
        return False
    left, at = group(expr, 0)
    if not (at + 1 < len(expr) and expr[at][:2] == ("=", "symbol")
            and expr[at + 1][:2] == ("(", "symbol") and (pin := equality_pin(left, "postgres"))):
        return False
    right, end = group(expr, at + 1)
    if end != len(expr) or not (len(right) == 3 and starts(right[1:], "IS", "NULL")
                               or len(right) == 4 and starts(right[1:], "IS", "NOT", "NULL")):
        return False
    refs = {pin[0]: left[0], proof_name(right[0], "postgres"): right[0]}
    # Match the declaration's quoting as well, so an unquoted SQL keyword
    # cannot be mistaken for a reference to a quoted column of the same name.
    return len(refs) == 2 and all(name in columns and tok.kind == columns[name][0].kind
                                  for name, tok in refs.items())


def pg_prior_finite_check(prior: list[list[Token]], table: tuple[str, ...],
                          name: str, check: FiniteCheck) -> FiniteCheck | None:
    """Replay the target relation's column type and enforced CHECK identity."""
    column = check.column
    generated = f"{table[-1]}_{column}_check"
    can_generate = name == generated and len(generated) < 63
    sql_type = None
    old = None

    for stmt in prior:
        if (starts(stmt, "ALTER", "INDEX") or starts(stmt, "ALTER", "DOMAIN")) and has(stmt, "RENAME"):
            can_generate = False
        # Constraint names generated by PostgreSQL are namespace-wide. An
        # explicit collision can consume the name even on a different table.
        named = any(n.kind in {"word", "identifier"}
                    and (n.value if n.kind == "identifier" else n.value.lower())[:63] == name for n in stmt)
        at = table_start(stmt)
        if at is not None:
            conditional = starts(stmt[at:], "IF", "NOT", "EXISTS")
            relation, end = pg_finite_relation(stmt, at + 3 * conditional)
            if has(stmt[end:], "INHERITS") or has(stmt[end:], "PARTITION", "OF"):
                return None
            if relation[-1] == table[-1] and (relation != table or not starts(stmt, "CREATE", "TABLE")):
                return None  # May shadow an unqualified target.
            if relation == table:
                if conditional and sql_type is not None:
                    continue  # Cannot overwrite an existing relation.
                if conditional or not starts(stmt, "CREATE", "TABLE") or sql_type is not None:
                    return None
                body, end = group(stmt, end)
                definitions = split(body, ",")
                if stmt[end:] or any(starts(d, "LIKE") for d in definitions):
                    return None
                columns = {proof_name(d[0], "postgres"): d for d in definitions
                           if not table_constraint(d, "postgres")}
                if column in columns:
                    sql_type = column_declared_type(columns[column], 1, "postgres")[2]
                checks = list(pg_create_checks(definitions))
                # A second anonymous CHECK mentioning this column could have
                # received the unsuffixed name. Do not infer a catalog suffix.
                anonymous = [c for c in checks if c[0] is None and not pg_multicolumn_check(c[1], columns) and any(
                    t.kind in {"word", "identifier"} and (t.value if t.kind == "identifier" else t.value.lower()) == column
                    for t in c[1])]
                matched = [c for c in checks if c[0] == name]
                if not matched and can_generate and not named and len(anonymous) == 1:
                    matched = anonymous
                old = finite_check(matched[0][1], "postgres") if len(matched) == 1 and not matched[0][2] else None
            elif relation[0] == table[0] and generated.startswith(relation[-1] + "_"):
                can_generate = False
        if starts(stmt, "DROP", "TABLE"):
            at = 4 if starts(stmt[2:], "IF", "EXISTS") else 2
            if any(pg_finite_relation(part, 0)[0] == table for part in split(stmt[at:], ",")):
                sql_type, old = None, None
        if alter := pg_finite_alter(stmt):
            relation, clauses = alter
            if any(any(starts(c, *prefix) for prefix in (("RENAME", "TO"), ("SET", "SCHEMA"),
                       ("INHERIT",), ("ATTACH", "PARTITION"))) for c in clauses):
                return None
            if relation == table:
                # PostgreSQL applies DROP before ADD, regardless of clause order.
                for clause in clauses:
                    if pg_finite_drop(clause) == name:
                        old = None
                for clause in clauses:
                    if pg_finite_drop(clause) is not None:
                        continue
                    added = pg_finite_add(clause[1:]) if starts(clause, "ADD") else None
                    if added:
                        if added[0] == name:
                            old = finite_check(added[1], "postgres") if not added[2] else None
                    elif starts(clause, "ADD", "COLUMN") and not starts(clause[2:], "IF", "NOT", "EXISTS"):
                        if proof_name(clause[2], "postgres") == column or named and has(clause, "CHECK"):
                            return None
                    elif starts(clause, "ADD", "CONSTRAINT") and not has(clause, "CHECK"):
                        continue
                    elif not ColumnTypeHistory.neutral_alter(clause) or starts(clause, "RENAME", "CONSTRAINT"):
                        return None
            elif any(starts(c, "RENAME", "CONSTRAINT") and proof_name(c[-1], "postgres") == name for c in clauses):
                can_generate = False
        if named:
            can_generate = False
    scalar = scalar_type(sql_type or (), "postgres")
    family = {"text", "varchar"} if isinstance(next(iter(check.values)), str) else {"integer"}
    return old if scalar and scalar.family in family and old and old.column == column else None


def pg_finite_check_expands(previous: list[str], candidate: list[list[Token]]) -> set[int]:
    """Prove the exact DROP and strict replacement in the same ALTER."""
    prior = [stmt for body in previous for stmt in sql_statements(lex(body, "postgres")[0], "postgres")]
    if any(pg_finite_barrier(stmt) for stmt in [*prior, *candidate]):
        return set()
    alters = [pg_finite_alter(stmt) for stmt in candidate]
    allowed = set()
    for i, alter in enumerate(alters):
        if not alter:
            continue
        table, clauses = alter
        name = pg_finite_drop(clauses[0]) if clauses else None
        if name is None:
            continue
        if len(clauses) != 2 or starts(candidate[i][2:], "ONLY") or starts(candidate[i][4:], "ONLY"):
            continue
        replacement = clauses[1]
        parsed = pg_finite_add(replacement[1:]) if starts(replacement, "ADD") else None
        if not parsed or parsed[2] or (check := finite_check(parsed[1], "postgres")) is None:
            continue
        # No sibling ALTER on this table can add a second predicate. A plain
        # nullable built-in column does not constrain existing rows.
        if any(other and other[0] == table and i != j and not all(
                starts(c, "ADD", "COLUMN") and len(c) >= 4 and nullable_expand_column(c[3:], "postgres")
                for c in other[1]) for j, other in enumerate(alters)):
            continue
        # A later opaque relation change can invalidate the same-table proof.
        if any(has(stmt, "INHERITS") or has(stmt, "PARTITION", "OF") or has(stmt, "ATTACH", "PARTITION")
               or has(stmt, "SET", "SCHEMA") or has(stmt, "RENAME", "TO")
               for stmt in candidate[i + 1:]):
            continue
        old = pg_prior_finite_check([*prior, *candidate[:i]], table, name, check)
        if old is not None and check.values > old.values:
            allowed.add(id(clauses[0][0]))
    return allowed


def nullable_expand_column(body: list[Token], dialect: str) -> bool:
    """A new column starts NULL on old rows, including a simple nullable FK."""
    ref = next((i for i, t in enumerate(body) if kw(t, "REFERENCES")), len(body))
    if dialect == "sqlite":
        if ref != 1 or body[0].kind != "word" or not body[0].raw.isascii() or body[0].value not in {
            "TEXT", "INTEGER", "BIGINT", "BLOB", "REAL", "NUMERIC"
        }:
            return False
    elif not scalar_type(type_signature(body[:ref]), dialect):
        return False
    if ref == len(body):
        return True
    if ref + 3 >= len(body):
        return False
    _, at = snapshot_name(body, ref + 1, dialect)
    if at >= len(body) or body[at][:2] != ("(", "symbol"):
        return False
    cols, end = group(body, at)
    return (len(cols) == 1 and bool(proof_name(cols[0], dialect))
            and (end == len(body) or len(body) == end + 4 and starts(body[end:], "ON", "DELETE", "SET", "NULL")))


def sqlite_statements(sql: str) -> list[list[Token]]:
    # SQLite's own splitter keeps trigger bodies out of the top-level stream.
    tokens, _ = lex(sql, "sqlite")
    result, at, offset = [], 0, 0
    for i, token in enumerate(tokens):
        if token.kind == "symbol" and token.value == ";" and sqlite3.complete_statement(sql[offset:token.offset + 1]):
            if tokens[at:i]:
                result.append(tokens[at:i])
            at, offset = i + 1, token.offset + 1
    if at < len(tokens):
        raise SqlError("SQLite expand proof requires semicolon-terminated statements")
    return result


def sqlite_name_list(body: list[Token]) -> tuple[str, ...]:
    parts = split(body, ",")
    if not parts or any(len(p) != 1 for p in parts) or len(body) != len(parts) * 2 - 1:
        raise SqlError("SQLite copy must use explicit, unmodified column names")
    return tuple(proof_name(p[0], "sqlite") for p in parts)


def sqlite_copy_plan(statements: list[list[Token]]):
    """Admit only consecutive CREATE / identity COPY / DROP / same-name RENAME."""
    plans, additions, new_tables = {}, set(), set()
    i = 0
    while i < len(statements):
        stmt = statements[i]
        if starts(stmt, "CREATE", "TABLE") and len(stmt) > 3:
            tmp = proof_name(stmt[2], "sqlite")
            _, end = group(stmt, 3)
            if end != len(stmt):
                raise SqlError("SQLite rebuild requires explicit CREATE TABLE definitions")
            following = statements[i + 1:i + 4]
            if not following or not starts(following[0], "INSERT", "INTO"):
                new_tables.add(tmp)
                i += 1
                continue
            if len(following) != 3 or has(stmt, "ON", "CONFLICT") or has(stmt, "AUTOINCREMENT"):
                raise SqlError("unsupported SQLite replacement table options")
            copy, drop, rename = following
            if not (starts(copy, "INSERT", "INTO") and len(copy) > 3 and proof_name(copy[2], "sqlite") == tmp
                    and len(drop) == 3 and starts(drop, "DROP", "TABLE")
                    and len(rename) == 6 and starts(rename, "ALTER", "TABLE")
                    and starts(rename[3:], "RENAME", "TO") and proof_name(rename[2], "sqlite") == tmp):
                raise SqlError("SQLite table replacement must use the atomic copy/drop/rename sequence")
            table = proof_name(drop[2], "sqlite")
            if table in plans or tmp == table or proof_name(rename[-1], "sqlite") != table:
                raise SqlError("SQLite replacement must restore one original table name")
            cols, at = group(copy, 3)
            if (len(copy) <= at + 3 or not kw(copy[at], "SELECT") or not kw(copy[-2], "FROM")
                    or proof_name(copy[-1], "sqlite") != table):
                raise SqlError("SQLite replacement must copy all source rows")
            columns = sqlite_name_list(cols)
            if columns != sqlite_name_list(copy[at + 1:-2]):
                raise SqlError("SQLite replacement must copy columns without changes")
            plans[table] = tmp, columns
            i += 4
            continue
        if starts(stmt, "ALTER", "TABLE") and len(stmt) >= 7 and starts(stmt[3:], "ADD", "COLUMN"):
            table, col = (proof_name(stmt[k], "sqlite") for k in (2, 5))
            if not nullable_expand_column(stmt[6:], "sqlite"):
                raise SqlError("SQLite rebuild additions must be nullable simple columns")
            additions.add((table, col))
        elif not any(starts(stmt, *w) for w in (("CREATE", "INDEX"), ("CREATE", "UNIQUE", "INDEX"), ("CREATE", "TRIGGER"))):
            raise SqlError("unsupported statement in SQLite rebuild")
        i += 1
    return plans, additions, new_tables


def sqlite_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def sqlite_table_shape(sql: str):
    """Retain all column clauses, including COLLATE and conflict semantics.

    CHECK and REFERENCES are compared separately; uniqueness is read from
    SQLite's actual key metadata (including collation and expression keys).
    """
    tokens, _ = lex(sql, "sqlite")
    if not starts(tokens, "CREATE", "TABLE") or has(tokens, "ON", "CONFLICT"):
        raise SqlError("unsupported SQLite table definition")
    body, end = group(tokens, 3)
    columns, checks, primary = {}, Counter(), []
    for part in split(body, ","):
        if starts(part, "CONSTRAINT"):
            part = part[2:]
        if starts(part, "CHECK"):
            expr, at = group(part, 1)
            if at != len(part):
                raise SqlError("unsupported table CHECK declaration")
            checks[(None, signature(expr))] += 1
            continue
        if starts(part, "PRIMARY", "KEY"):
            primary.append(signature(part))
            continue
        if starts(part, "UNIQUE"):
            _, at = group(part, 1)
            if at != len(part):
                raise SqlError("unsupported table UNIQUE declaration")
            continue
        if starts(part, "FOREIGN", "KEY"):
            if has(part, "DEFERRABLE") or has(part, "MATCH"):
                raise SqlError("unmodeled foreign key options")
            continue
        name = proof_name(part[0], "sqlite")
        stable, at = [], 1
        while at < len(part):
            if kw(part[at], "CHECK"):
                expr, at = group(part, at + 1)
                checks[(name, signature(expr))] += 1
                continue
            if kw(part[at], "REFERENCES"):
                # Consume only the finite REFERENCES grammar; other clauses
                # (including a later CHECK/NOT NULL) still get compared.
                at += 2
                if at < len(part) and part[at].kind == "symbol" and part[at].value == "(":
                    _, at = group(part, at)
                while at < len(part) and starts(part[at:], "ON"):
                    if starts(part[at + 2:], "SET", "NULL") or starts(part[at + 2:], "SET", "DEFAULT") or starts(part[at + 2:], "NO", "ACTION"):
                        at += 4
                    else:
                        at += 3
                continue
            if kw(part[at], "CONSTRAINT") or kw(part[at], "DEFERRABLE") or kw(part[at], "MATCH"):
                raise SqlError("unmodeled column constraint options")
            if kw(part[at], "UNIQUE"):
                at += 1
                continue
            if part[at].kind == "symbol" and part[at].value == "(":
                _, stop = group(part, at)
                stable.extend(part[at:stop])
                at = stop
                continue
            stable.append(part[at])
            at += 1
        columns[name] = stable
    return columns, checks, primary, signature(tokens[end:])


def sqlite_unique_keys(db, table):
    for _, idx, unique, origin, partial in db.execute("SELECT * FROM pragma_index_list(?)", (table,)):
        if unique:
            key = tuple((col, desc, coll) for _, _, col, desc, coll, used in db.execute(
                "SELECT * FROM pragma_index_xinfo(?)", (idx,)) if used)
            yield idx, origin, partial, key


def sqlite_foreign_keys(db, table):
    keys = {}
    for ident, *part in db.execute("SELECT * FROM pragma_foreign_key_list(?)", (table,)):
        keys.setdefault(ident, []).append(tuple(part))
    return Counter(tuple(parts) for parts in keys.values())


def sqlite_replay(db, sql: str, *, rebuild: bool):
    db.execute("PRAGMA foreign_keys=" + ("OFF" if rebuild else "ON"))
    db.execute("BEGIN IMMEDIATE")

    def authorize(action, arg1, arg2, database, trigger):
        if (action in {sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH,
                       sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_SAVEPOINT}
                or action == sqlite3.SQLITE_FUNCTION and arg2 in {"load_extension", "readfile", "writefile"}
                or action == sqlite3.SQLITE_CREATE_VTABLE and arg2 != "fts5"):
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_PRAGMA and not (
                arg1 == "data_version" and arg2 is None or not rebuild and arg1 in {"quick_check", "integrity_check"}):
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    db.set_authorizer(authorize)
    try:
        # execute() never implicitly commits the transaction like executescript().
        tokens = sqlite_statements(sql)
        for stmt in tokens:
            first, last = stmt[0].offset, stmt[-1]
            db.execute(sql[first:last.offset + len(last.raw)])
    finally:
        db.set_authorizer(None)
    if (not db.in_transaction or db.execute("PRAGMA foreign_key_check").fetchone() is not None
            or db.execute("SELECT 1 FROM temp.sqlite_schema LIMIT 1").fetchone() is not None):
        raise SqlError("invalid SQLite migration transaction, foreign keys, or temporary schema")
    db.commit()


def sqlite_rebuild_expands(sql: str, previous: list[str], scanned: list[list[Token]]) -> set[int]:
    statements = sqlite_statements(sql)
    plans, additions, new_tables = sqlite_copy_plan(statements)
    if not plans or not previous:
        return set()
    db = sqlite3.connect(":memory:")
    try:
        db.enable_load_extension(False)
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 8_000_000)
        budget = iter(range(20_000))  # Bound total replay VM steps, not just each statement.
        db.set_progress_handler(lambda: next(budget, None) is None, 1000)
        for migration in previous:
            sqlite_replay(db, migration, rebuild=False)
        schema = {(kind, name): (table, ddl) for kind, name, table, ddl in db.execute(
            "SELECT type, name, tbl_name, sql FROM main.sqlite_schema WHERE sql IS NOT NULL")}
        originals = {name.casefold() for _, name in schema}
        checked_pins, before = {}, {}

        def attributes(table):
            return tuple(db.execute("SELECT name, type, [notnull], dflt_value, pk, hidden FROM pragma_table_xinfo(?)", (table,)))

        def rows(table, cols):
            return Counter(tuple((type(v), v) for v in row) for row in db.execute(
                "SELECT " + ",".join(map(sqlite_ident, cols)) + " FROM main." + sqlite_ident(table)))

        for table, (tmp, cols) in plans.items():
            if tmp in originals or ("table", table) not in schema:
                raise SqlError("ambiguous SQLite rebuild source or temporary name")
            originals.add(tmp)
            old_cols = attributes(table)
            meta = db.execute("SELECT type, wr, strict FROM pragma_table_list WHERE schema='main' AND name=?", (table,)).fetchone()
            if meta != ("table", 0, 0) or not old_cols or any(col[-1] for col in old_cols):
                raise SqlError("SQLite rebuild needs an ordinary rowid table with explicit columns")
            old_names = tuple(col[0] for col in old_cols)
            key = tuple(sqlite_unique_keys(db, table))
            alias_pk = any(col[1].upper() == "INTEGER" and col[4] == 1 for col in old_cols) and not any(k[1] == "pk" for k in key)
            # Accept INTEGER PRIMARY KEY's declared alias, otherwise require a
            # hidden rowid alias untouched by either CREATE definition.
            hidden = [col for col in cols if col not in old_names]
            if (len(cols) != len(set(cols)) or tuple(c for c in cols if c in old_names) != old_names
                    or (hidden != [] if alias_pk else len(hidden) != 1 or hidden[0] not in {"rowid", "_rowid_", "oid"})):
                raise SqlError("SQLite rebuild must preserve every column and row identity")
            before[table] = old_cols, key, sqlite_foreign_keys(db, table), rows(table, cols), hidden
            old_ddl = schema["table", table][1]
            if has(lex(old_ddl, "sqlite")[0], "AUTOINCREMENT"):
                raise SqlError("SQLite rebuild of AUTOINCREMENT is unsupported")
        sqlite_replay(db, sql, rebuild=True)
        current = {(kind, name): (table, ddl) for kind, name, table, ddl in db.execute(
            "SELECT type, name, tbl_name, sql FROM main.sqlite_schema WHERE sql IS NOT NULL")}
        for key, entry in schema.items():
            if key[0] != "table" and current.get(key) != entry:
                raise SqlError("SQLite rebuild changed an existing index, view or trigger")
        for table, (_, copy) in plans.items():
            old_attrs, old_keys, old_fks, old_rows, hidden = before[table]
            new_attrs = attributes(table)
            old_names = {col[0] for col in old_attrs}
            new_names = {col[0] for col in new_attrs}
            if (old_attrs != tuple(col for col in new_attrs if col[0] in old_names)
                    # A declared column of any case can shadow the hidden rowid
                    # and make the value comparison read the wrong column.
                    or set(hidden) & {name.lower() for name in new_names}
                    or old_rows != rows(table, copy)):
                raise SqlError("SQLite rebuild changed existing columns or row values")
            old, prior_checks, pk, opts = sqlite_table_shape(schema["table", table][1])
            new, new_checks, pk2, opts2 = sqlite_table_shape(current["table", table][1])
            added = new_names - old_names
            if any(not nullable_expand_column(new[name], "sqlite") for name in added):
                raise SqlError("SQLite rebuild additions must start NULL without a default")
            additions.update((table, name) for name in added)
            if pk != pk2 or opts != opts2 or any(signature(cols) != signature(new[name]) for name, cols in old.items()):
                raise SqlError("SQLite rebuild changed column or table semantics")
            pins = {}
            prior_tokens = lex(schema["table", table][1], "sqlite")[0]
            target_tokens = lex(current["table", table][1], "sqlite")[0]
            expressions = {}
            for tokens in (prior_tokens, target_tokens):
                for i, tok in enumerate(tokens[:-1]):
                    if kw(tok, "CHECK") and tokens[i + 1].kind == "symbol" and tokens[i + 1].value == "(":
                        expr, _ = group(tokens, i + 1)
                        expressions[signature(expr)] = expr
            for (column, expr) in prior_checks:
                pin = equality_pin(expressions[expr], "sqlite")
                if (pin and column == pin[0] and starts(old[column], "TEXT")
                        and [t.value for t in old[column][:4]] == ["TEXT", "NOT", "NULL", "DEFAULT"]
                        and len(old[column]) == 5 and proof_literal(old[column][-1]) == pin[1]):
                    pins[column] = pin
            removed_checks = prior_checks - new_checks
            added_checks = new_checks - prior_checks
            for key, count in list(removed_checks.items()):
                column, expr = key
                old_check = finite_check(expressions[expr], "sqlite")
                if not old_check or old_check.column not in old:
                    continue
                matches = []
                for new_key, new_count in added_checks.items():
                    new_column, new_expr = new_key
                    if new_column == column and new_count == count:
                        new_check = finite_check(expressions[new_expr], "sqlite")
                        if (new_check and new_check.column == old_check.column
                                and old_check.values < new_check.values):
                            matches.append(new_key)
                if len(matches) == 1:
                    del removed_checks[key]
                    del added_checks[matches[0]]
            for column, expr in added_checks:
                if column not in pins or not admits_pin(expressions[expr], pins[column], "sqlite"):
                    raise SqlError("SQLite rebuild cannot prove a new CHECK accepts old values")
            if any(column not in pins or equality_pin(expressions[expr], "sqlite") != pins[column]
                   for column, expr in removed_checks):
                raise SqlError("SQLite rebuild CHECK removal needs a strict widening or a defaulted TEXT pin")
            checked_pins[table] = pins
            new_fks = sqlite_foreign_keys(db, table)
            if old_fks - new_fks:
                raise SqlError("SQLite rebuild removed a foreign key")
            for fk in new_fks - old_fks:
                if len(fk) != 1:
                    raise SqlError("unsupported added composite foreign key")
                _, parent, col, key_col, update, delete, match = fk[0]
                if (col in added and key_col and update == "NO ACTION"
                        and delete in {"SET NULL", "RESTRICT", "NO ACTION"} and match == "NONE"):
                    continue  # The omitted nullable child column starts NULL on all copied rows.
                if (col not in pins or not key_col or update != "NO ACTION" or delete not in {"RESTRICT", "NO ACTION"}
                        or match != "NONE" or ("table", parent) not in schema
                        or db.execute(f"SELECT 1 FROM main.{sqlite_ident(parent)} WHERE {sqlite_ident(key_col)}=?", (pins[col][1],)).fetchone() is None):
                    raise SqlError("added SQLite foreign key is not backed by the old pin")
            auto = [key for _, origin, _, key in old_keys if origin in {"u", "pk"}]
            keys = tuple(sqlite_unique_keys(db, table))
            for _, origin, _, prior in old_keys:
                if origin != "u":
                    continue
                # Don't drop an unrelated key. An inline UNIQUE may stay
                # identical or be widened by the same proved pin columns.
                if not any(new_origin == "u" and set(prior) <= set(key)
                           and all(col in pins for col, _, _ in set(key) - set(prior))
                           for _, new_origin, _, key in keys):
                    raise SqlError("SQLite rebuild removed an existing unique key")
            for idx, origin, partial, key in keys:
                if origin == "pk" and key in auto or origin == "c" and ("index", idx) in schema:
                    continue
                if origin == "u" and any(all(part in key for part in prior) for prior in auto):
                    continue
                if (origin == "c" and all(col is not None for col, _, _ in key)
                        and any((table, col) in additions for col, _, _ in key)):
                    continue
                raise SqlError("SQLite rebuild adds unproved unique enforcement")
            if any(origin == "pk" and (idx, origin, partial, key) not in keys and not any(
                    new_origin == "pk" and new_key == key for _, new_origin, _, new_key in keys)
                   for idx, origin, partial, key in old_keys):
                raise SqlError("SQLite rebuild changed the primary key")
        for (kind, name), (table, ddl) in current.items():
            if (kind, name) in schema or kind == "table":
                continue
            if kind == "trigger" and not sqlite_pin_trigger(ddl, checked_pins.get(table, {})):
                raise SqlError("new SQLite trigger may change old writes")
            if kind == "index" and table not in plans and table not in new_tables:
                if any(idx == name and not (all(col is not None for col, _, _ in key)
                        and any((table, col) in additions for col, _, _ in key))
                        for idx, _, _, key in sqlite_unique_keys(db, table)):
                    raise SqlError("unproved unique index on existing SQLite columns")
        # Reference the exact token from the existing scanner, not a line
        # number that an unrelated statement could share.
        offsets = {stmt[0].offset for stmt in statements if starts(stmt, "DROP", "TABLE")}
        for stmt in statements:
            if starts(stmt, "CREATE", "TRIGGER"):
                name = proof_name(stmt[2], "sqlite")
                if ("trigger", name) not in current:
                    raise SqlError("SQLite rebuild must retain all declared triggers")
                offsets.add(stmt[0].offset)
        return {id(t) for stmt in scanned for t in stmt if t.offset in offsets}
    finally:
        db.close()


def sqlite_pin_trigger(ddl: str, pins: dict) -> bool:
    tokens, _ = lex(ddl, "sqlite")
    if not (len(tokens) == 28 and starts(tokens, "CREATE", "TRIGGER")
            and starts(tokens[3:], "BEFORE", "UPDATE", "OF") and starts(tokens[7:], "ON")
            and starts(tokens[9:], "WHEN", "NEW") and tokens[11].value == "."
            and starts(tokens[13:], "IS", "NOT", "OLD") and tokens[16].value == "."
            and starts(tokens[18:], "BEGIN", "SELECT", "RAISE") and tokens[21].value == "("
            and kw(tokens[22], "ABORT") and tokens[23].value == "," and tokens[24].kind == "literal"
            and [t.value for t in tokens[25:]] == [")", ";", "END"]):
        return False
    return proof_name(tokens[6], "sqlite") in pins and all(
        proof_name(tokens[i], "sqlite") == proof_name(tokens[6], "sqlite") for i in (12, 17))


def drop_phase_findings(before: str, after: str, dialect: str, *,
                        history: Callable[[], list[str]] | None = None) -> list[tuple[int, str]]:
    """Check new or changed destructive statements without re-gating historical SQL."""
    def statements(sql):
        tokens, markers = lex(sql, dialect, phased_drop=True)
        marked = {id(tokens[m.next_token]) for m in markers if m.next_token < len(tokens)}
        parsed = sql_statements(tokens, dialect)
        for stmt in parsed[:-1]:
            if executed_mode_change(stmt, dialect):
                raise SqlError("SQL lexical mode change must be the final statement")
        for stmt in parsed:
            yield stmt, id(stmt[0]) in marked

    historical = Counter((signature(stmt, exact_words=True), marked) for stmt, marked in statements(before))
    findings = []
    current = list(statements(after))
    proof = set()
    parsed = [stmt for stmt, _ in current]
    try:
        if not before and dialect == "postgres" and any(has(stmt, "DROP", "CONSTRAINT") for stmt in parsed):
            previous = history() if history else []
            proof = pg_check_expands(previous, parsed)
            proof |= pg_finite_check_expands(previous, parsed)
        if not before and dialect == "sqlite" and history and any(starts(stmt, "DROP", "TABLE") for stmt in parsed):
            proof = sqlite_rebuild_expands(after, history(), parsed)
    except (SqlError, sqlite3.Error, UnicodeError):
        # Proof is optional; incomplete evidence never suppresses a finding.
        pass
    for stmt, marked in current:
        key = signature(stmt, exact_words=True), marked
        if historical[key]:
            historical[key] -= 1
            continue
        if not marked:
            verified_trigger = dialect == "sqlite" and id(stmt[0]) in proof and starts(stmt, "CREATE", "TRIGGER")
            findings.extend((line, reason) for line, reason in token_violations(
                stmt, dialect, all_table_drops=True, verified_drops=proof) if reason in DROP_FINDINGS
                and not (verified_trigger and reason == "opaque procedural body requires a contract reference"
                         and line == stmt[0].line))
    return findings


def signature(tokens: list[Token], *, exact_words: bool = False) -> tuple[tuple[str, str], ...]:
    # Literal contents matter for enum definitions and changed data statements.
    # Preserve statement word spelling too: MySQL table names may be case-sensitive.
    return tuple((t.kind, t.raw if t.raw and (t.kind == "literal" or exact_words and t.kind == "word") else t.value) for t in tokens)


def snapshot_name(tokens: list[Token], at: int, dialect: str) -> tuple[tuple[str, ...], int]:
    parts = []
    while at < len(tokens) and tokens[at].kind in {"word", "identifier"}:
        token = tokens[at]
        parts.append(token.value if token.kind == "identifier" else (token.raw or token.value) if dialect == "mysql" else token.value.lower())
        at += 1
        if at >= len(tokens) or tokens[at].value != ".":
            break
        at += 1
    if not parts or at and tokens[at - 1].value == ".":
        raise SqlError("expected an explicit schema identifier")
    return tuple(parts), at


def table_start(stmt: list[Token]) -> int | None:
    if starts(stmt, "CREATE", "TABLE"):
        return 2
    if starts(stmt, "CREATE") and len(stmt) > 2 and any(kw(stmt[1], w) for w in ("TEMP", "TEMPORARY", "UNLOGGED", "FOREIGN")) and kw(stmt[2], "TABLE"):
        return 3
    return None


def group(tokens: list[Token], at: int) -> tuple[list[Token], int]:
    if at >= len(tokens) or tokens[at].value != "(":
        raise SqlError("schema snapshots require explicit CREATE TABLE column definitions")
    depth = 1
    for end in range(at + 1, len(tokens)):
        if tokens[end].kind == "symbol":
            depth += (tokens[end].value == "(") - (tokens[end].value == ")")
        if depth == 0:
            return tokens[at + 1:end], end + 1
    raise SqlError("unclosed schema definition")


def table_options(tokens: list[Token]) -> tuple[tuple[str, str], ...]:
    stable, at = [], 0
    while at < len(tokens):
        if any(kw(tokens[at], word) for word in ("AUTO_INCREMENT", "COMMENT")):
            at += 1
            if at < len(tokens) and tokens[at].value == "=":
                at += 1
            if at >= len(tokens):
                raise SqlError("missing table option value")
            at += 1
        else:
            stable.append(tokens[at])
            at += 1
    return signature(stable)


def snapshot_foreign_actions(definition: list[Token], dialect: str,
                             column: str | None = None) -> dict[tuple, int]:
    actions = foreign_delete_actions(definition)
    if not actions:
        return {}
    reference = next((i for i, t in enumerate(definition) if kw(t, "REFERENCES")), None)
    if reference is None:
        raise SqlError("foreign-key delete action has no explicit reference")
    target, at = snapshot_name(definition, reference + 1, dialect)
    def columns(parts):
        result = []
        for part in split(parts, ","):
            key, _ = snapshot_name(part, 0, dialect)
            if len(key) != 1:
                raise SqlError("foreign keys require explicit column names")
            result.append(key[0].casefold() if dialect == "mysql" else key[0])
        return tuple(result)
    referenced = ()
    if at < len(definition) and definition[at].value == "(":
        body, _ = group(definition, at)
        referenced = columns(body)
    if column is None:
        opening = next((i for i, t in enumerate(definition[:reference]) if t.value == "("), reference)
        body, _ = group(definition, opening)
        source = columns(body)
    else:
        source = (column,)
    return {(source, target, referenced, action): line for line, action in actions}


TypeSignature = tuple[tuple[str, str], ...]

# Match the entire scalar type, never just a prefix (array, domain, charset,
# unsigned, collation, etc. need their own proof). Typmods are SQL token values.
SCALAR_TYPE = re.compile(
    r"(SMALLINT|INT2|INTEGER|INT|INT4|BIGINT|INT8|NUMERIC|DECIMAL|REAL|FLOAT4|"
    r"DOUBLE PRECISION|FLOAT8|VARCHAR|CHARACTER VARYING|CHAR|CHARACTER|TEXT)"
    r"(?: \( ([0-9]{1,10})(?: , ([+-]? ?[0-9]{1,10}))? \))?"
)
INTEGER_DIGITS = {"SMALLINT": 5, "INT2": 5, "INTEGER": 10, "INT": 10, "INT4": 10,
                  "BIGINT": 19, "INT8": 19}


class ScalarType(NamedTuple):
    family: str
    width: int | None = None  # integral digits, float bits, or characters
    scale: int | None = None


def scalar_type(sql_type: TypeSignature, dialect: str) -> ScalarType | None:
    if dialect not in {"postgres", "mysql"} or any(kind not in {"word", "symbol"} for kind, _ in sql_type):
        return None
    text = " ".join(value for _, value in sql_type)
    if dialect == "postgres":
        text = text.removeprefix("PG_CATALOG . ")
    m = SCALAR_TYPE.fullmatch(text)
    if not m:
        return None
    base, size, scale = m.groups()
    width = int(size) if size is not None else None
    if width == 0:
        return None
    if base in {"NUMERIC", "DECIMAL"}:
        if width is None:
            # MySQL DECIMAL with no typmod is DECIMAL(10,0), not unbounded.
            return ScalarType("numeric") if dialect == "postgres" else ScalarType("numeric", 10, 0)
        frac = int(scale.replace(" ", "")) if scale is not None else 0
        if dialect == "mysql" and not (0 <= frac <= min(width, 30) and width <= 65):
            return None
        if dialect == "postgres" and not (-1000 <= frac <= 1000 and width <= 1000):
            return None
        return ScalarType("numeric", width - frac, frac)
    if scale is not None:
        return None
    if base in {"CHAR", "CHARACTER"}:
        return ScalarType("char", width if width is not None else 1)
    if base in {"VARCHAR", "CHARACTER VARYING"}:
        return ScalarType("varchar", width) if width is not None or dialect == "postgres" else None
    if width is not None:
        return None
    if base in INTEGER_DIGITS:
        return ScalarType("integer", INTEGER_DIGITS[base])
    if base == "TEXT":
        return ScalarType("text")
    if dialect == "mysql" and base == "REAL":
        return ScalarType("mysql_real")  # depends on REAL_AS_FLOAT
    return ScalarType("float", 32 if base in {"REAL", "FLOAT4"} else 64)


def is_provably_lossless_widening(before_type: TypeSignature | None,
                                  after_type: TypeSignature,
                                  dialect: str = "postgres") -> bool:
    """Does the destination preserve the entire source value domain?"""
    if not before_type or not after_type:
        return False
    if before_type == after_type:
        return True
    before, after = scalar_type(before_type, dialect), scalar_type(after_type, dialect)
    if before is None or after is None:
        return False
    if before == after:
        return True
    if after.family == "numeric" and before.family in {"numeric", "integer"}:
        if after.width is None:
            return True
        scale = before.scale if before.scale is not None else 0
        return (before.width is not None and before.width <= after.width
                and after.scale is not None and scale <= after.scale)
    if before.family == "mysql_real" and after == ScalarType("float", 64):
        return True
    if before.family == after.family and before.family in {"integer", "float"}:
        return before.width <= after.width
    if before.family in {"char", "varchar"}:
        if after.family == "text":
            return True
        if after.family == "varchar":
            return after.width is None or (before.width is not None and before.width <= after.width)
    return False


def column_declared_type(definition: list[Token], at: int, dialect: str):
    """Use the same type/column-attribute boundary for replay and snapshots."""
    depth, end = 0, len(definition)
    for i in range(at, len(definition)):
        token = definition[i]
        if depth == 0 and token.kind == "word" and token.value in {
                "NOT", "NULL", "DEFAULT", "PRIMARY", "UNIQUE", "REFERENCES", "CHECK",
                "CONSTRAINT", "GENERATED", "AUTO_INCREMENT", "COMMENT"}:
            end = i
            break
        if token.kind == "symbol":
            depth += (token.value == "(") - (token.value == ")")
    sql_type, rest = definition[at:end], definition[end:]
    options = []
    flat = top_level(rest)
    for i, token in enumerate(flat):
        # MySQL permits column options on either side of DEFAULT/COMMENT.
        if kw(token, "COLLATE") or dialect == "mysql" and (
                kw(token, "CHARSET") or starts(flat[i:], "CHARACTER", "SET")):
            _, option_end = snapshot_name(flat, i + (2 if kw(token, "CHARACTER") else 1), dialect)
            options.extend(flat[i:option_end])
    return sql_type, rest, type_signature(sql_type + options)


def type_signature(tokens: list[Token]) -> TypeSignature:
    # Keyword folding must not turn a Unicode custom type into a built-in.
    return tuple((t.kind, t.raw if t.kind == "word" and not t.raw.isascii() else value)
                 for t, (_, value) in zip(tokens, signature(tokens)))


def has_alter_type(tokens: list[Token]) -> bool:
    return any(kw(t, "TYPE") for t in tokens) and (
        has(tokens, "ALTER", "TABLE") or has(tokens, "ALTER", "FOREIGN", "TABLE"))


def alter_table(stmt: list[Token], dialect: str):
    at = 2 if starts(stmt, "ALTER", "TABLE") else 3 if starts(stmt, "ALTER", "FOREIGN", "TABLE") else None
    if at is None:
        return None
    if starts(stmt[at:], "IF", "EXISTS"):
        at += 2
    if dialect == "postgres" and starts(stmt[at:], "ONLY"):
        at += 1
    table, at = replay_name(stmt, at, dialect)
    if at < len(stmt) and stmt[at].kind == "symbol" and stmt[at].value == "*":
        at += 1
    return table, split(stmt[at:], ",")


def replay_name(tokens: list[Token], at: int, dialect: str):
    # PostgreSQL folds ASCII letters in unquoted identifiers and truncates at
    # 63 bytes. Never let a spelling the proof doesn't model alias another key.
    parts, end = snapshot_name(tokens, at, dialect)
    identifiers = tokens[at:end:2]
    if dialect == "postgres" and any(not token.value.isascii() or len(token.value) > 63
                                     or token.kind == "identifier" and not token.raw.startswith('"')
                                     for token in identifiers):
        raise SqlError("unsupported identifier in type history")
    return parts, end


def relation_key(table: tuple[str, ...], dialect: str) -> tuple[str, ...]:
    if dialect == "sqlite":
        table = tuple(part.lower() for part in table)
    if len(table) == 1 and dialect != "mysql":
        return ("public" if dialect == "postgres" else "main", *table)
    return table


def table_constraint(definition: list[Token], dialect: str) -> bool:
    return bool(definition) and definition[0].kind == "word" and definition[0].value in (
        {"CONSTRAINT", "PRIMARY", "UNIQUE", "FOREIGN", "CHECK", "EXCLUDE"}
        | ({"KEY", "INDEX", "FULLTEXT", "SPATIAL"} if dialect == "mysql" else set()))


class ColumnTypeHistory:
    """Replay explicit DDL facts; opaque or ambiguous DDL can only remove facts.

    This is schema-source analysis, not execution of historical SQL. A migration
    directory describes one database from its declared baseline. Never obtain a
    fact from inside a conditional/procedural body or from another directory.
    """
    def __init__(self):
        self.columns: dict[tuple[str, ...], dict[str, TypeSignature | None]] = {}
        self.complete: set[tuple[str, ...]] = set()
        self.absent: set[tuple[str, ...]] = set()
        self.incomplete = False
        self.uncertain_path = False

    def forget(self, table: tuple[str, ...] | None = None) -> None:
        if table is None:
            self.columns.clear()
            self.complete.clear()
            self.absent.clear()
            self.incomplete = True
        else:
            self.columns[table] = {}
            self.complete.discard(table)
            self.absent.discard(table)

    def replay(self, statements: list[list[Token]], dialect: str) -> set[int]:
        proven: set[int] = set()
        for stmt in statements:
            try:
                if self.namespace_barrier(stmt, dialect):
                    self.forget()
                    self.uncertain_path = True
                elif self.uncertain_path:
                    # A changed path can also shadow built-in type names.
                    continue
                elif starts(stmt, "DO") and dialect == "postgres":
                    self.replay_do(stmt, dialect)
                else:
                    proven.update(self.statement(stmt, dialect))
            except SqlError:
                # A valid but unmodeled history statement is not a narrowing
                # finding by itself, but cannot leave stale proof behind.
                self.forget()
        return proven

    @staticmethod
    def namespace_barrier(stmt: list[Token], dialect: str) -> bool:
        if dialect != "postgres":
            return starts(stmt, "USE") or starts(stmt, "ATTACH") or starts(stmt, "DETACH")
        if starts(stmt, "SET") or starts(stmt, "RESET") or starts(stmt, "DISCARD"):
            return bool({"search_path", "schema", "role", "authorization", "all"}
                        & {t.value.lower() for t in top_level(stmt)[1:] if t.kind in {"word", "identifier"}})
        for i, t in enumerate(stmt[:-2]):
            if t.kind in {"word", "identifier"} and t.value.lower() == "set_config" and stmt[i + 1].value == "(":
                setting = unquote_postgres_literal(stmt[i + 2])
                if setting is None or setting.lower() in {"search_path", "role", "session_authorization"}:
                    return True
        return False

    def replay_do(self, stmt: list[Token], dialect: str) -> None:
        # Do not trust procedural statements to run. Inspect for invalidation
        # only, including literal format templates with identifier placeholders.
        source = unquote_postgres_literal(stmt[1]) if len(stmt) == 2 else None
        if source is None:
            self.forget()
            self.uncertain_path = True
            return
        tokens, _ = lex(source, dialect)
        for part in split(tokens, ";"):
            if self.namespace_barrier(part, dialect) or any(
                    t.kind == "word" and t.value in {"SEARCH_PATH", "RESET", "DISCARD"} for t in part):
                self.forget()
                self.uncertain_path = True
                return
            for i, token in enumerate(part):
                if token.kind != "word":
                    continue
                if token.value in {"ALTER", "CREATE", "DROP"}:
                    self.invalidate_ddl(part[i:], dialect)
                elif token.value in {"EXECUTE", "CALL", "DO"} and not (starts(part[i:], "DO", "NOTHING") or starts(part[i:], "DO", "UPDATE")):
                    tail = part[i:]
                    source = unquote_postgres_literal(tail[1]) if len(tail) == 2 and kw(token, "EXECUTE") else None
                    if starts(tail, "EXECUTE", "FORMAT") and len(tail) > 5 and tail[2].value == "(":
                        args, end = group(tail, 2)
                        template = unquote_postgres_literal(args[0]) if args else None
                        # Only identifier substitutions, never executable SQL
                        # fragments. An identifier placeholder may name any table.
                        if template is not None and len(args) > 2 and args[1].value == "," and (
                                end == len(tail) or starts(tail[end:], "INTO")) and "%" not in template.replace("%I", ""):
                            source = template.replace("%I", '"__guard_unknown_relation__"')
                    if source is None:
                        self.forget()
                        self.uncertain_path = True
                        return
                    expanded, _ = lex(source, dialect)
                    for dynamic in sql_statements(expanded, dialect):
                        if self.namespace_barrier(dynamic, dialect) or not self.invalidate_ddl(dynamic, dialect):
                            self.forget()
                            self.uncertain_path = True
                            return

    @staticmethod
    def neutral_alter(clause: list[Token]) -> bool:
        return any(starts(clause, *prefix) for prefix in (
            ("ENABLE", "ROW", "LEVEL", "SECURITY"), ("DISABLE", "ROW", "LEVEL", "SECURITY"),
            ("FORCE", "ROW", "LEVEL", "SECURITY"), ("NO", "FORCE", "ROW", "LEVEL", "SECURITY"),
            ("VALIDATE", "CONSTRAINT"), ("RENAME", "CONSTRAINT"), ("OWNER", "TO")))

    def invalidate_ddl(self, stmt: list[Token], dialect: str) -> bool:
        """Forget the possible DDL targets of an executed procedural statement."""
        alter = alter_table(stmt, dialect)
        if alter:
            table, clauses = alter
            if not all(self.neutral_alter(c) for c in clauses):
                if any(any(starts(c, *prefix) for prefix in (
                        ("RENAME",), ("SET", "SCHEMA"), ("INHERIT",), ("ATTACH",))) for c in clauses) or (
                        "__guard_unknown_relation__" in table):
                    self.forget()
                else:
                    self.forget(relation_key(table, dialect))
            return True
        at = table_start(stmt)
        if at is not None or starts(stmt, "DROP", "TABLE") or starts(stmt, "DROP", "SCHEMA"):
            self.forget()
            return True
        return bool(stmt) and stmt[0].kind == "word" and stmt[0].value in {"SELECT", "UPDATE", "INSERT", "DELETE"} and not (
            starts(stmt, "SELECT") and has(stmt, "INTO"))

    def statement(self, stmt: list[Token], dialect: str) -> set[int]:
        proven: set[int] = set()
        if (starts(stmt, "CREATE", "TEMP") or starts(stmt, "CREATE", "TEMPORARY")
                or starts(stmt, "SELECT") and has(top_level(stmt), "INTO")):
            # A temporary relation can shadow a persistent table.
            self.forget()
            self.uncertain_path = True
            return proven
        create_at = table_start(stmt)
        if create_at is not None:
            conditional = starts(stmt[create_at:], "IF", "NOT", "EXISTS")
            table, end = replay_name(stmt, create_at + (3 if conditional else 0), dialect)
            table = relation_key(table, dialect)
            if has(stmt[end:], "INHERITS") or has(stmt[end:], "PARTITION", "OF"):
                self.forget()
                return proven
            if conditional and table not in self.absent and (self.incomplete or table in self.columns):
                return proven  # cannot replace the type of a pre-existing relation
            self.forget(table)
            if end < len(stmt) and stmt[end].kind == "symbol" and stmt[end].value == "(":
                body, _ = group(stmt, end)
                if any(starts(c, "LIKE") for c in split(body, ",")):
                    return proven
                columns = {}
                for definition in split(body, ","):
                    if not table_constraint(definition, dialect):
                        column, at = replay_name(definition, 0, dialect)
                        columns[column[-1]] = column_declared_type(definition, at, dialect)[2]
                self.columns[table] = columns
                self.complete.add(table)
            return proven
        if starts(stmt, "DROP", "TABLE"):
            at = 4 if starts(stmt[2:], "IF", "EXISTS") else 2
            for part in split(stmt[at:], ","):
                table, _ = replay_name(part, 0, dialect)
                key = relation_key(table, dialect)
                self.forget(key)
                self.absent.add(key)
            return proven
        if any(starts(stmt, *prefix) for prefix in (
                ("ALTER", "SCHEMA"), ("DROP", "SCHEMA"), ("IMPORT", "FOREIGN", "SCHEMA"),
                ("RENAME", "TABLE"), ("ROLLBACK",), ("ABORT",), ("CREATE", "CAST"),
                ("DROP", "CAST"), ("CREATE", "EVENT", "TRIGGER"), ("ALTER", "EXTENSION"),
                ("CALL",), ("EXECUTE",), ("PREPARE",))):
            self.forget()
            if any(starts(stmt, word) for word in ("CALL", "EXECUTE", "PREPARE")):
                self.uncertain_path = True
            return proven
        alter = alter_table(stmt, dialect)
        if not alter:
            return proven
        table, clauses = alter
        key = relation_key(table, dialect)
        table_at = 3 if starts(stmt, "ALTER", "FOREIGN", "TABLE") else 2
        if starts(stmt[table_at:], "IF", "EXISTS") and key not in self.complete:
            self.forget(key)  # the entire statement might be a no-op
            return proven
        if any(any(starts(c, *prefix) for prefix in (
                ("SET", "SCHEMA"), ("INHERIT",), ("ATTACH", "PARTITION"))) for c in clauses):
            self.forget()
            return proven
        columns = self.columns.setdefault(key, {})
        prior = columns.copy()  # clauses in one ALTER are not sequential SQL statements
        for clause in clauses:
            first = clause[0]
            if self.neutral_alter(clause):
                continue
            at = 2 if starts(clause[1:], "COLUMN") else 1
            if kw(first, "ADD"):
                conditional = starts(clause[at:], "IF", "NOT", "EXISTS")
                at += 3 if conditional else 0
                if table_constraint(clause[at:], dialect):
                    continue
                column, end = replay_name(clause, at, dialect)
                col = column[-1]
                if not conditional or key in self.complete and col not in columns:
                    columns[col] = column_declared_type(clause, end, dialect)[2]
            elif kw(first, "DROP"):
                if starts(clause[at:], "CONSTRAINT"):
                    continue
                at += 2 if starts(clause[at:], "IF", "EXISTS") else 0
                column, _ = replay_name(clause, at, dialect)
                columns.pop(column[-1], None)
            elif kw(first, "ALTER"):
                column, end = replay_name(clause, at, dialect)
                col = column[-1]
                rest = clause[end:]
                type_at = 1 if starts(rest, "TYPE") else 3 if starts(rest, "SET", "DATA", "TYPE") else None
                if type_at is not None:
                    previous = prior.get(col)
                    target = rest[type_at:]
                    using_at = next((i for i, t in enumerate(target) if kw(t, "USING")), len(target))
                    after = type_signature(target[:using_at])
                    # Replay only modeled built-ins (equal opaque signatures
                    # alone cannot prove the source and target resolve alike).
                    if (using_at == len(target) and scalar_type(previous or (), dialect) is not None
                            and is_provably_lossless_widening(previous, after, dialect)):
                        proven.add(id(first))
                    columns[col] = after
            elif starts(clause, "RENAME", "TO"):
                destination, _ = replay_name(clause, 2, dialect)
                new_key = (*key[:-1], destination[-1])
                if key in self.complete:
                    self.complete.add(new_key)
                self.columns[new_key] = self.columns.pop(key)
                self.absent.discard(new_key)
                self.complete.discard(key)
                self.absent.add(key)
            elif kw(first, "RENAME"):
                old, end = replay_name(clause, at, dialect)
                new, _ = replay_name(clause, end + 1, dialect)
                columns[new[-1]] = columns.pop(old[-1], None)
            elif kw(first, "MODIFY") or kw(first, "CHANGE"):
                self.forget(key)
                return set()
        return proven


def snapshot(sql: str, dialect: str) -> tuple[dict[tuple[str, ...], Table], list[list[Token]], set[str]]:
    tokens, markers = lex(sql, dialect)
    statements = split(tokens, ";")
    tables = {}
    for stmt in statements:
        if starts(stmt, "SET"):
            mysql_mode = any(t.value.upper() == "SQL_MODE" or t.value.startswith("@@") and re.search(r"\bsql_mode\b", t.value, re.I) for t in stmt)
            postgres_mode = any(t.value.upper() == "STANDARD_CONFORMING_STRINGS" for t in stmt)
            if (mysql_mode and any(t.kind == "literal" and any(mode in t.raw.upper() for mode in ("NO_BACKSLASH_ESCAPES", "ANSI_QUOTES")) for t in stmt)
                    or postgres_mode and any(t.kind == "word" and t.value in {"OFF", "FALSE", "0"} or t.kind == "literal" and t.raw.strip("'\"").lower() in {"off", "false", "0"} for t in stmt)):
                raise SqlError("schema snapshots require default SQL quote semantics")
        drop_at = 2 if starts(stmt, "DROP", "TABLE") else 3 if starts(stmt, "DROP", "TEMPORARY", "TABLE") else None
        if drop_at is not None:
            if starts(stmt[drop_at:], "IF", "EXISTS"):
                drop_at += 2
            for part in split(stmt[drop_at:], ","):
                dropped, _ = snapshot_name(part, 0, dialect)
                if dropped in tables:
                    raise SqlError(f"DROP TABLE follows the CREATE definition for {'.'.join(dropped)}")
        if starts(stmt, "ALTER", "TABLE") or starts(stmt, "ALTER", "FOREIGN", "TABLE"):
            raise SqlError("schema snapshots must declare table structure in CREATE TABLE rather than ALTER TABLE")
        at = table_start(stmt)
        if at is None:
            if starts(stmt, "CREATE") and any(kw(t, "TABLE") for t in stmt[:5]):
                raise SqlError("unsupported CREATE TABLE header in schema snapshot")
            continue
        prefix = stmt[1:at - 1]
        if starts(stmt[at:], "IF", "NOT", "EXISTS"):
            at += 3
        table, at = snapshot_name(stmt, at, dialect)
        if table in tables:
            raise SqlError(f"duplicate CREATE TABLE definition for {'.'.join(table)}")
        body, end = group(stmt, at)
        if has(stmt[end:], "SELECT"):
            raise SqlError("schema snapshots require explicit declarations rather than CREATE TABLE AS queries")
        if has(stmt[end:], "INHERITS"):
            raise SqlError("inherited schema columns require explicit definitions")
        columns, primary, foreign_actions = {}, [], {}
        for definition in split(body, ","):
            constraint = definition
            if starts(constraint, "CONSTRAINT"):
                if len(constraint) < 3 or constraint[1].kind not in {"word", "identifier"}:
                    raise SqlError("invalid named table constraint")
                constraint = constraint[2:]
            table_constraint = any(starts(constraint, *words) for words in (
                ("PRIMARY", "KEY"), ("FOREIGN", "KEY"), ("UNIQUE",), ("CHECK",), ("EXCLUDE",)))
            if dialect == "mysql" and any(starts(constraint, word) for word in ("KEY", "INDEX", "FULLTEXT", "SPATIAL")):
                table_constraint = True
            if table_constraint:
                foreign_actions.update(snapshot_foreign_actions(constraint, dialect))
                if starts(constraint, "PRIMARY", "KEY"):
                    opening = next((i for i, t in enumerate(constraint) if t.value == "("), len(constraint))
                    key_columns, _ = group(constraint, opening)
                    for part in split(key_columns, ","):
                        key, _ = snapshot_name(part, 0, dialect)
                        if len(key) != 1:
                            raise SqlError("unsupported qualified primary key column")
                        primary.append(key[0].casefold() if dialect == "mysql" else key[0])
                continue
            if starts(definition, "LIKE") or starts(definition, "CONSTRAINT"):
                raise SqlError("schema columns require explicit names and types")
            column, at = snapshot_name(definition, 0, dialect)
            if len(column) != 1:
                raise SqlError("unsupported qualified column name")
            column_name = column[0].casefold() if dialect == "mysql" else column[0]
            foreign_actions.update(snapshot_foreign_actions(definition, dialect, column_name))
            if column_name in columns:
                raise SqlError(f"duplicate column {column_name}")
            sql_type, rest, sql_type_signature = column_declared_type(definition, at, dialect)
            if not sql_type:
                raise SqlError(f"column {column_name} has no explicit type")
            flat = top_level(rest)
            generated = has(flat, "GENERATED") or has(flat, "AUTO_INCREMENT") or any(has(sql_type, t) for t in ("SERIAL", "BIGSERIAL", "SMALLSERIAL"))
            default_at = next((i for i, t in enumerate(rest) if kw(t, "DEFAULT")), None)
            default = generated or default_at is not None and default_at + 1 < len(rest) and not kw(rest[default_at + 1], "NULL")
            required = has(flat, "NOT", "NULL") or has(flat, "PRIMARY", "KEY") or generated and (has(flat, "IDENTITY") or has(flat, "AUTO_INCREMENT") or has(sql_type, "SERIAL") or has(sql_type, "BIGSERIAL") or has(sql_type, "SMALLSERIAL"))
            columns[column_name] = Column(sql_type_signature, required, default, definition[0].line)
        for column in primary:
            if column not in columns:
                raise SqlError(f"primary key references undeclared column {column}")
            columns[column] = columns[column]._replace(required=True)
        tables[table] = Table(columns, signature(prefix) + table_options(stmt[end:]), foreign_actions, stmt[0].line)
    return tables, statements, {marker.reference for marker in markers}


def check_schema(old_sql: str, new_sql: str, dialect: str) -> list[tuple[int, str]]:
    old, old_statements, old_markers = snapshot(old_sql, dialect)
    if old_sql == new_sql:
        return []
    new, new_statements, new_markers = snapshot(new_sql, dialect)
    # A reference left in a mutable snapshot must not permanently exempt it.
    if new_markers - old_markers:
        return []
    errors = []
    for table, current in new.items():
        previous_actions = old[table].foreign_actions if table in old else {}
        for action, line in current.foreign_actions.items():
            if action not in previous_actions:
                errors.append((line, f"foreign key on {'.'.join(table)} introduces ON DELETE {action[-1]}, which changes child data"))
    for table, previous in old.items():
        label = '.'.join(table)
        if table not in new:
            errors.append((previous.line, f"table {label} was removed or renamed"))
            continue
        current = new[table]
        if previous.options != current.options:
            errors.append((current.line, f"table {label} options changed (storage or collation safety cannot be proved)"))
        for column, before in previous.columns.items():
            after = current.columns.get(column)
            if after is None:
                errors.append((current.line, f"column {label}.{column} was removed or renamed"))
            elif not is_provably_lossless_widening(before.sql_type, after.sql_type, dialect):
                errors.append((after.line, f"column {label}.{column} type changed (narrowing cannot be excluded)"))
        for column, after in current.columns.items():
            before = previous.columns.get(column)
            if after.required and not after.default and (before is None or not before.required):
                errors.append((after.line, f"column {label}.{column} becomes NOT NULL without a DEFAULT"))
    # Include CREATE statements as anchors, so moving an old DROP past its
    # CREATE cannot make the destructive statement disappear in a multiset.
    changes = SequenceMatcher(a=[signature(s, exact_words=True) for s in old_statements],
                              b=[signature(s, exact_words=True) for s in new_statements], autojunk=False)
    inserted = []
    for tag, _, _, start, end in changes.get_opcodes():
        if tag in {"insert", "replace"}:
            for stmt in new_statements[start:end]:
                if table_start(stmt) is None:
                    inserted.extend([*stmt, Token(";", "symbol", stmt[-1].line)])
    errors.extend(token_violations(inserted, dialect))
    return sorted(set(errors))


_BLOB_READER = None


def _read_blob(root: Path, oid: str) -> bytes:
    global _BLOB_READER
    if _BLOB_READER is None:
        import importlib.util as iu; sp = iu.spec_from_file_location("migration_guard_blob_reader", Path(__file__).with_name("blob_reader.py")); _BLOB_READER = iu.module_from_spec(sp); sp.loader.exec_module(_BLOB_READER)
    return _BLOB_READER.read_bytes(root, oid)


def git(root: Path, *args: str) -> str:
    if len(args) == 3 and args[0] == "cat-file" and args[1] == "blob":
        return _read_blob(root, args[2]).decode("utf-8")
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=True).stdout.decode("utf-8")


def directories(raw: str, *, allow_empty: bool = False) -> list[str]:
    paths = []
    for line in raw.splitlines():
        value = line.strip().rstrip("/")
        if not value:
            continue
        path = PurePosixPath(value)
        if path.is_absolute() or ".." in path.parts or any(ch in value for ch in "*?[]\\"):
            raise ValueError(f"SQL scope must be a repository-relative literal path: {value}")
        if str(path) not in paths:
            paths.append(str(path))
    if not paths and not allow_empty:
        raise ValueError("at least one migration directory is required")
    return paths


def tree_files(root: Path, ref: str) -> dict[str, tuple[str, str]]:
    files = {}
    for entry in git(root, "ls-tree", "-rz", ref).split("\0"):
        if not entry:
            continue
        metadata, path = entry.split("\t", 1)
        mode, kind, oid = metadata.split()
        files[path] = mode, oid
    return files


REGULAR_FILE_MODES = {"100644", "100755"}
SHARED_GUARD = "sylphxai/.github/.github/actions/migration-guard"


def workflow_scope(env: dict[str, str]) -> tuple[str, str] | None:
    ref = env.get("GITHUB_WORKFLOW_REF", "").partition("@")[0].split("/", 2)
    job = env.get("GITHUB_JOB")
    if len(ref) == 3 and re.fullmatch(r"\.github/workflows/[^/]+\.ya?ml", ref[2]) and job:
        return ref[2], job
    return None


def _literal_step_bool(value, default: bool = False) -> bool | None:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and "${{" not in value:
        lowered = value.strip().lower()
        if lowered in {"true", "false"}:
            return lowered == "true"
    return None


def base_workflow_directories(root: Path, old_tree: dict[str, tuple[str, str]],
                              new_tree: dict[str, tuple[str, str]],
                              workflow: tuple[str, str],
                              dialect: str = "",
                              dialect_from_suffix: bool = False) -> list[str] | None:
    path, job = workflow
    entry = old_tree.get(path)
    if entry is None:
        return None  # A new workflow cannot establish a historical scope.
    if entry[0] not in REGULAR_FILE_MODES:
        raise ValueError(f"{path}: base workflow must be a regular file")
    try:
        import yaml
    except ImportError as exc:
        raise ValueError("PyYAML is required to read the base migration workflow") from exc
    try:
        document = yaml.load(git(root, "cat-file", "blob", entry[1]), Loader=yaml.BaseLoader)
    except yaml.YAMLError as exc:
        raise ValueError(f"{path}: cannot read base migration workflow: {exc}") from exc
    jobs = document.get("jobs") if isinstance(document, dict) else None
    definition = jobs.get(job) if isinstance(jobs, dict) else None
    steps = definition.get("steps") if isinstance(definition, dict) else None
    guard_steps = [step for step in (steps if isinstance(steps, list) else [])
                   if isinstance(step, dict) and str(step.get("uses", "")).partition("@")[0].lower() == SHARED_GUARD]
    if not guard_steps:
        return None  # E.g. a reusable caller; don't infer a scope from other files.
    combined: list[str] = []
    valid = True
    for step in guard_steps:
        if step.get("if") is not None:
            valid = False
            break
        params = step.get("with", {})
        if not isinstance(params, dict):
            valid = False
            break
        value = params.get("migration-directories", "")
        if not isinstance(value, str) or "${{" in value:
            valid = False
            break
        raw_dialect = params.get("dialect", "")
        if not isinstance(raw_dialect, str) or "${{" in raw_dialect:
            valid = False
            break
        step_dialect = raw_dialect.strip().lower()
        step_suffix = _literal_step_bool(params.get("dialect-from-suffix"), default=False)
        if step_dialect not in {"postgres", "mysql"} or step_suffix is None:
            valid = False
            break
        if dialect and (step_dialect != dialect or step_suffix != dialect_from_suffix):
            continue
        for directory in directories(value, allow_empty=True):
            if directory not in combined:
                combined.append(directory)
    if valid: return combined
    if entry != new_tree.get(path):
        import importlib.util as _iu; _sp = _iu.spec_from_file_location("workflow_scope_guard", Path(__file__).with_name("workflow_scope_guard.py")); _wsg = _iu.module_from_spec(_sp) if _sp and _sp.loader else None; _sp.loader.exec_module(_wsg) if _wsg else None
        if not _wsg or not _wsg.allow_unchanged_guard_edit(root, git, entry, new_tree.get(path), job, REGULAR_FILE_MODES): raise ValueError(f"{path}: changing migration scope requires guard steps with literal base migration-directories")
    return None


def migration_relocations(root: Path, removed: dict[str, tuple[str, str]],
                          added: dict[str, tuple[str, str]]) -> dict[str, str]:
    """Pair only identical, equally numerous blobs with the same migration filename."""
    if not removed or not added:
        return {}
    shared_names = ({PurePosixPath(path).name for path in removed}
                    & {PurePosixPath(path).name for path in added})
    digests: dict[str, bytes] = {}

    def grouped(files):
        groups = defaultdict(list)
        for path, (mode, oid) in sorted(files.items()):
            name = PurePosixPath(path).name
            if name not in shared_names or mode not in REGULAR_FILE_MODES:
                continue
            if oid not in digests:
                digests[oid] = hashlib.sha256(_read_blob(root, oid)).digest()
            groups[name, mode, digests[oid]].append(path)
        return groups

    sources, destinations = grouped(removed), grouped(added)
    # A count mismatch is unproven; don't choose an arbitrary subset.
    return {source: dest for key, paths in sources.items()
            if len(paths) == len(destinations.get(key, ()))
            for source, dest in zip(paths, destinations[key])}


def version(path: str) -> int | None:
    match = re.match(r"(\d+)_", PurePosixPath(path).name)
    return int(match[1]) if match else None


def version_timestamp(path: str) -> datetime | None:
    match = re.match(r"(\d{14})_", PurePosixPath(path).name)
    if not match:
        return None
    try:
        return datetime.strptime(match[1], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


MIGRATION_CLOCK_STORES_PATH = "scripts/migrations/clock-stores.txt"
MIGRATION_CLOCK_OFFSET = timedelta(days=48)


def clock_store_parents(root: Path, tree: dict[str, tuple[str, str]]) -> set[str]:
    entry = tree.get(MIGRATION_CLOCK_STORES_PATH)
    if entry is None or entry[0] not in {"100644", "100755"}:
        return set()
    try:
        raw = git(root, "cat-file", "blob", entry[1])
    except subprocess.CalledProcessError:
        return set()
    stores: set[str] = set()
    for line in raw.splitlines():
        text = line.strip().rstrip("/")
        if text and not text.startswith("#"):
            stores.add(str(PurePosixPath(text)))
    return stores


def recorded_unapplied_withdrawal(root: Path, new_tree: dict[str, tuple[str, str]],
                                  path: str, old_blob: tuple[str, str],
                                  env: dict[str, str] | None = None) -> bool:
    if old_blob[0] not in {"100644", "100755"}:
        return False
    version_prefix = PurePosixPath(path).name.split("_", 1)[0]
    if not re.fullmatch(r"\d{4,14}", version_prefix):
        return False
    applied = {v for v in re.split(r"[\s,]+", (os.environ if env is None else env).get("ATLAS_APPLIED_VERSIONS", "")) if v}
    if version_prefix in applied:
        return False
    registry = new_tree.get("scripts/migrations/unapplied-withdrawals.json")
    if registry is None or registry[0] not in {"100644", "100755"}:
        return False
    try:
        entries = json.loads(git(root, "cat-file", "blob", registry[1]))
        if not isinstance(entries, list):
            return False
        matches = [e for e in entries if isinstance(e, dict) and e.get("path") == path]
        if len(matches) != 1:
            return False
        entry = matches[0]
        evidence = entry.get("evidence")
        if not isinstance(evidence, dict):
            return False
        pos_ctrl = evidence.get("positive_control_version")
        observed_at = evidence.get("observed_at")
        database = evidence.get("database")
        reason = evidence.get("reason")
        sha256 = entry.get("sha256")
        revision_rows = evidence.get("atlas_revision_rows")
        if (type(revision_rows) is not int
                or revision_rows not in (0, 1)
                or type(evidence.get("file_digest_rows")) is not int
                or evidence["file_digest_rows"] != 0
                or not isinstance(pos_ctrl, str)
                or not re.fullmatch(r"\d{14}", pos_ctrl)
                or pos_ctrl == version_prefix
                or not isinstance(observed_at, str)
                or not isinstance(database, str)
                or not database.strip()
                or not isinstance(reason, str)
                or not reason.strip()
                or not isinstance(sha256, str)
                or not re.fullmatch(r"[0-9a-f]{64}", sha256)):
            return False
        if revision_rows == 1:
            archive = entry.get("archive")
            receipt = evidence.get("receipt")
            receipt_sha256 = evidence.get("receipt_sha256")
            absent_objs = evidence.get("schema_objects_absent")
            if (type(evidence.get("atlas_applied_statements")) is not int
                    or evidence["atlas_applied_statements"] != 0
                    or type(evidence.get("atlas_total_statements")) is not int
                    or evidence["atlas_total_statements"] <= 0
                    or "atlas_partial_hashes" not in evidence
                    or evidence["atlas_partial_hashes"] is not None
                    or not isinstance(evidence.get("atlas_error"), str)
                    or not evidence["atlas_error"].strip()
                    or not isinstance(absent_objs, list)
                    or not absent_objs
                    or not all(isinstance(o, str) and o.strip() for o in absent_objs)
                    or not isinstance(archive, str)
                    or archive == path
                    or PurePosixPath(archive).name != PurePosixPath(path).name
                    or new_tree.get(archive) != old_blob
                    or not isinstance(receipt, str)
                    or not isinstance(receipt_sha256, str)
                    or not re.fullmatch(r"[0-9a-f]{64}", receipt_sha256)):
                return False
            receipt_blob = new_tree.get(receipt)
            if receipt_blob is None or receipt_blob[0] not in {"100644", "100755"}:
                return False
            if hashlib.sha256(_read_blob(root, receipt_blob[1])).hexdigest() != receipt_sha256:
                return False
        datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
        return hashlib.sha256(_read_blob(root, old_blob[1])).hexdigest() == sha256
    except (ValueError, UnicodeError, json.JSONDecodeError, subprocess.CalledProcessError):
        return False


def check_range(root: Path, base: str, head: str, dirs: list[str], dialect: str,
                schemas: list[str] | None = None, concurrent_index_runtime: str = "", *,
                repository: str = "", provenance_policy=source_provenance.POLICY,
                dialect_from_suffix: bool = False,
                workflow: tuple[str, str] | None = None) -> tuple[list[str], int]:
    # PRs can be behind main. Only their changes since the common ancestor
    # count; merge groups and pushes already have an ancestral base.
    ancestor = git(root, "merge-base", base, head).strip()
    old_tree, new_tree = tree_files(root, ancestor), tree_files(root, head)
    base_dirs = (
        base_workflow_directories(root, old_tree, new_tree, workflow,
                                  dialect=dialect, dialect_from_suffix=dialect_from_suffix)
        if workflow else dirs
    )

    def migrations(tree, scope):
        return {p: blob for p, blob in tree.items() if p.lower().endswith(".sql")
                and any(d == "." or p.startswith(d + "/") for d in scope)}

    new = migrations(new_tree, dirs)
    moves = migration_relocations(
        root,
        {p: blob for p, blob in migrations(old_tree, base_dirs or []).items() if p not in new_tree},
        {p: blob for p, blob in new.items() if p not in old_tree},
    )
    moved = {dest: new[dest] for dest in moves.values()}
    relocated = source_provenance.roots(root, ancestor, head, repository, provenance_policy)
    # Registered exact-origin trees are already historical source, not new SQL.
    imported = {p: blob for record in relocated if record["proof"] == "exact-origin-tree"
                for p, blob in new_tree.items() if p.startswith(record["prefix"] + "/")}
    old_tree.update(imported)

    def dialect_for(path):
        if dialect_from_suffix:
            for suffix, selected in ((".mysql.sql", "mysql"), (".postgresql.sql", "postgres")):
                if path.lower().endswith(suffix):
                    return selected
        return dialect
    historical_dirs = dirs if base_dirs is None else base_dirs
    old = {**migrations(old_tree, historical_dirs), **migrations(imported, dirs)}
    # Keep immutability for tracked SQL in either scope, but don't grandfather
    # previously unscoped head paths as historical SQL when adopting a directory.
    errors = []
    withdrawals = set()
    for path, blob in {**migrations(old_tree, dirs), **old}.items():
        if new_tree.get(path) != blob and path not in moves:
            if path not in new_tree and recorded_unapplied_withdrawal(root, new_tree, path, blob):
                withdrawals.add(path)
                continue
            errors.append(f"{path}: merged migration was modified, deleted or renamed; append a new migration instead")
    added = sorted(new.keys() - old.keys() - moved.keys())
    base_migrations = {**old, **moved}
    if ancestor != base:
        base_migrations.update(migrations(tree_files(root, base), [*dirs, *(base_dirs or [])]))

    # Preserve the version floor when a directory move brings its history along.
    def revision(path):
        return str(PurePosixPath(path).parent), version(path)

    historical_versions = Counter(revision(p) for p in base_migrations if version(p) is not None)
    for path in moved:
        if version(path) is not None and historical_versions[revision(path)] > 1:
            errors.append(f"{path}: relocated migration version must be unique in its destination directory")
    tops: dict[str, int] = {}
    top_timestamps: dict[str, datetime] = {}
    for path in base_migrations:
        v = version(path)
        parent = str(PurePosixPath(path).parent)
        if v is not None:
            tops[parent] = max(tops.get(parent, -1), v)
        ts = version_timestamp(path)
        if ts is not None and (parent not in top_timestamps or ts > top_timestamps[parent]):
            top_timestamps[parent] = ts
    now_utc = datetime.now(timezone.utc)
    clock_parents = clock_store_parents(root, new_tree)
    withdrawn_parents = {str(PurePosixPath(p).parent) for p in withdrawals}
    versions = Counter(revision(p) for p in added if version(p) is not None)
    tables_cache: dict[tuple[str, str], set[str]] = {}
    for path in added:
        file_dialect, (mode, oid) = dialect_for(path), new[path]
        if mode not in {"100644", "100755"}: errors.append(f"{path}: migration must be a regular SQL file"); continue
        v, parent = version(path), str(PurePosixPath(path).parent)
        if v is not None and (v <= tops.get(parent, -1) or versions[parent, v] > 1):
            errors.append(f"{path}: migration version must be unique and above {tops.get(parent, -1)} already on the base; rename it to a newer UTC timestamp (date -u +%Y%m%d%H%M%S) and regenerate the migration checksum file (for Atlas: atlas migrate hash)")
        ts = version_timestamp(path)
        if ts is not None:
            on_clock = parent in clock_parents or (parent in top_timestamps and top_timestamps[parent] > now_utc + timedelta(days=1))
            ref_ts = max(now_utc + MIGRATION_CLOCK_OFFSET if on_clock else now_utc, top_timestamps[parent]) if parent in top_timestamps else (now_utc + MIGRATION_CLOCK_OFFSET if on_clock else now_utc)
            allowance = timedelta(days=2) if parent in withdrawn_parents and parent in top_timestamps and top_timestamps[parent] > now_utc else timedelta(minutes=15)
            if ts > ref_ts + allowance: errors.append(f"{path}: migration timestamp {v} is in the future (more than 15 minutes ahead of UTC); use UTC (date -u +%Y%m%d%H%M%S)")
        try:
            sql = git(root, "cat-file", "blob", oid)
            later_bodies: list[str] = []
            if "CONCURRENTLY" in sql.upper():
                cur_name = PurePosixPath(path).name
                for other_path in sorted(new):
                    if (str(PurePosixPath(other_path).parent) == parent
                            and PurePosixPath(other_path).name > cur_name
                            and dialect_for(other_path) == file_dialect
                            and new[other_path][0] in {"100644", "100755"}):
                        later_bodies.append(git(root, "cat-file", "blob", new[other_path][1]))
            historical_tables: set[str] = set()
            # Include earlier files added in the same range, and base-side
            # history when the PR is behind main. Never trust working-tree SQL.
            history = {**base_migrations, **{p: b for p, b in new.items()
                       if p < path and p != path}}
            if any(action == "CASCADE" for _, action in foreign_delete_actions(lex(sql, file_dialect)[0])):
                for historical_path, historical_blob in history.items():
                    if dialect_for(historical_path) == file_dialect:
                        tkey = (historical_blob[1], file_dialect)
                        if tkey not in tables_cache:
                            tables_cache[tkey] = set(declared_tables(_read_blob(root, historical_blob[1]).decode("utf-8"), file_dialect))
                        historical_tables.update(tables_cache[tkey])
            type_history = None
            if file_dialect == "postgres" and has_alter_type(lex(sql, file_dialect)[0]):
                type_history = ColumnTypeHistory()
                # Use immutable blobs, never a PR edit to a historical SQL
                # file. Only earlier migrations in this database can be facts.
                chain = {p: blob for p, blob in ({p: new[p] for p in added} | base_migrations).items()
                         if p not in withdrawals and str(PurePosixPath(p).parent) == parent
                         and dialect_for(p) == file_dialect}
                paths = sorted(chain)
                numbered = [version(p) for p in paths if version(p) is not None]
                if len(numbered) == len(paths):
                    paths.sort(key=version)
                elif numbered != sorted(numbered):
                    # Numeric and filename order disagree in a mixed chain.
                    paths = [path]
                    type_history.forget()
                for historical_path in paths:
                    if historical_path == path:
                        break
                    historical_blob = chain[historical_path]
                    if historical_blob[0] not in {"100644", "100755"}:
                        type_history.forget()
                        continue
                    try:
                        body = git(root, "cat-file", "blob", historical_blob[1])
                        type_history.replay(sql_statements(lex(body, file_dialect)[0], file_dialect), file_dialect)
                    except (SqlError, UnicodeError):
                        type_history.forget()
                # The final check uses the same state machine on statements in
                # the candidate, so an earlier change can establish a new type.
            errors.extend(f"{path}:{line}: {reason}" for line, reason in check_sql(
                sql, file_dialect, concurrent_index_runtime, later_bodies=later_bodies,
                historical_tables=historical_tables, type_history=type_history))
        except (SqlError, UnicodeError) as exc:
            errors.append(f"{path}: cannot inspect SQL: {exc}")
    for path in schemas or []:
        before, after = old_tree.get(path), new_tree.get(path)
        if after is None:
            errors.append(f"{path}: configured schema file is missing or deleted")
            continue
        if any(blob and blob[0] not in {"100644", "100755"} for blob in (before, after)):
            errors.append(f"{path}: schema must be a regular SQL file")
            continue
        try:
            old_sql = git(root, "cat-file", "blob", before[1]) if before else ""
            new_sql = git(root, "cat-file", "blob", after[1])
            errors.extend(f"{path}:{line}: {reason}" for line, reason in check_schema(old_sql, new_sql, dialect))
        except (SqlError, UnicodeError) as exc:
            errors.append(f"{path}: cannot inspect schema: {exc}")
    return errors, len(added)


def event_range(env: dict[str, str]) -> tuple[str, str]:
    event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text()) if env.get("GITHUB_EVENT_PATH") else {}
    pr, group = event.get("pull_request", {}), event.get("merge_group", {})
    base = env.get("MIGRATION_BASE") or pr.get("base", {}).get("sha") or group.get("base_sha") or event.get("before", "")
    head = env.get("MIGRATION_HEAD") or pr.get("head", {}).get("sha") or group.get("head_sha") or env.get("GITHUB_SHA", "HEAD")
    if not base or not base.strip("0"):
        raise ValueError("no comparison base; supply base-ref and fetch its history (checkout fetch-depth: 0)")
    return base, head


def merge_group_target_base(root: Path, env: dict[str, str], base: str) -> str | None:
    if env.get("MIGRATION_BASE") or not env.get("GITHUB_EVENT_PATH"):
        return None
    event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text())
    base_ref = event.get("merge_group", {}).get("base_ref", "")
    if not isinstance(base_ref, str) or not base_ref.startswith("refs/heads/"):
        return None
    branch = base_ref.removeprefix("refs/heads/")
    for candidate in (f"refs/remotes/origin/{branch}", base_ref):
        proc = subprocess.run(["git", "-C", str(root), "rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}"],
                              capture_output=True, text=True)
        if proc.returncode == 0 and proc.stdout.strip() and proc.stdout.strip() != base:
            return proc.stdout.strip()
    return None


def merge_group_queue_parent(root: Path, env: dict[str, str], base: str, head: str) -> str | None:
    """The tree a merge-queue entry lands on: its head's first parent.

    Entries queued ahead are already in that parent but not in the group's
    base, so only this comparison sees a version below a migration that will
    merge first. Unreadable parent history fails closed.
    """
    if env.get("MIGRATION_BASE") or not env.get("GITHUB_EVENT_PATH"):
        return None
    event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text())
    if not isinstance(event.get("merge_group"), dict):
        return None
    proc = subprocess.run(["git", "-C", str(root), "rev-parse", "--verify", "--quiet", f"{head}^1^{{commit}}"],
                          capture_output=True, text=True)
    parent = proc.stdout.strip()
    if proc.returncode != 0 or not parent:
        raise ValueError(f"cannot read the merge group head's parent {head}^1; fetch full history (checkout fetch-depth: 0)")
    return None if parent == base else parent


def main(argv: list[str] | None = None, env: dict[str, str] | None = None) -> int:
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dialect", choices=("postgres", "mysql"), default=env.get("MIGRATION_DIALECT"))
    parser.add_argument("--base", default=env.get("MIGRATION_BASE", ""))
    parser.add_argument("--head", default=env.get("MIGRATION_HEAD", ""))
    parser.add_argument("--directory", action="append")
    parser.add_argument("--schema-file", action="append")
    parser.add_argument("--concurrent-index-runtime", choices=("", CONCURRENT_INDEX_RUNTIME),
                        default=env.get("MIGRATION_CONCURRENT_INDEX_RUNTIME", ""))
    parser.add_argument("--dialect-from-suffix", action=argparse.BooleanOptionalAction, default=None)
    args = parser.parse_args(argv)
    try:
        suffix_mode = env.get("MIGRATION_DIALECT_FROM_SUFFIX", "false").lower()
        if suffix_mode not in {"true", "false"}:
            raise ValueError("dialect-from-suffix must be true or false")
        dialect_from_suffix = args.dialect_from_suffix if args.dialect_from_suffix is not None else suffix_mode == "true"
        if args.dialect not in {"postgres", "mysql"}:
            raise ValueError("dialect must be postgres or mysql")
        dirs = directories("\n".join(args.directory) if args.directory else env.get("MIGRATION_DIRECTORIES", ""), allow_empty=True)
        schemas = directories("\n".join(args.schema_file) if args.schema_file else env.get("MIGRATION_SCHEMA_FILES", ""), allow_empty=True)
        if not dirs and not schemas:
            raise ValueError("at least one migration directory or schema file is required")
        base, head = event_range({**env, "MIGRATION_BASE": args.base, "MIGRATION_HEAD": args.head})
        root = Path(env.get("GITHUB_WORKSPACE", "."))
        workflow = workflow_scope(env)
        target_base = merge_group_target_base(root, {**env, "MIGRATION_BASE": args.base}, base)
        errors, count = check_range(root, base, head, dirs, args.dialect, schemas, args.concurrent_index_runtime,
                                    repository=env.get("GITHUB_REPOSITORY", ""), dialect_from_suffix=dialect_from_suffix,
                                    workflow=workflow)
        if target_base:
            target_errors, target_count = check_range(root, target_base, head, dirs, args.dialect, schemas,
                                                      args.concurrent_index_runtime,
                                                      repository=env.get("GITHUB_REPOSITORY", ""), dialect_from_suffix=dialect_from_suffix,
                                                      workflow=workflow)
            errors = list(dict.fromkeys([*target_errors, *errors]))
            count = max(count, target_count)
        queue_parent = merge_group_queue_parent(root, {**env, "MIGRATION_BASE": args.base}, base, head)
        if queue_parent:
            queue_errors, _ = check_range(root, queue_parent, head, dirs, args.dialect, schemas,
                                          args.concurrent_index_runtime,
                                          repository=env.get("GITHUB_REPOSITORY", ""), dialect_from_suffix=dialect_from_suffix,
                                          workflow=workflow)
            errors = list(dict.fromkeys([*queue_errors, *errors]))
        if errors:
            print("\n".join(errors))
            print("::error::Migration safety check failed:\n" + "\n".join(errors))
            return 1
        print(f"Migration safety check passed ({count} new SQL migration file(s), {len(schemas)} schema snapshot(s) inspected; merged migration contents unchanged).")
        return 0
    except (ValueError, OSError, UnicodeError, subprocess.CalledProcessError) as exc:
        print(f"::error::Migration safety check could not complete: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
