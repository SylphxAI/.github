"""Literal HQ #510 frame-0 regressions, not a hydration or component census."""
from __future__ import annotations

import re
from collections import Counter

CONTRACT = "HQ #510"
RULE = "hq510-ssr-auth-theme-flash"
IDENT = r"[A-Za-z_$][\w$]*"
AUTH_STATE = re.compile(
    rf"\b(?:const|let)\s+\[\s*({IDENT})\s*,\s*({IDENT})\s*\]\s*=\s*"
    r"(createSignal|useState)\s*(?:<[^;()]+?>\s*)?\(\s*null\s*\)"
)
EFFECT = re.compile(
    rf"(?<![.\w$])(?P<hook>createEffect|useEffect)\s*\(\s*\(\s*\)\s*=>\s*"
    rf"(?P<brace>\{{\s*)?(?P<setter>{IDENT})\s*\(\s*props\s*\.\s*(?P<prop>user|session)\s*\)"
    r"(?(brace)\s*;?\s*\})(?=\s*[,\)])"
)
THEME = re.compile(
    r'(?<![\w$.])(?P<head>(?:(?:window|globalThis)\s*\.\s*)?localStorage\s*\.\s*getItem)'
    r'\s*\(\s*(["\x27\x60])(?P<key>theme|color-scheme|dark)\2\s*\)'
)
HEAD_SCRIPT = re.compile(r"<script\b[^>]*>.*?</script\s*>", re.I | re.S)
PROPS = re.compile(r"\(\s*props\b")
STATE_WORD = re.compile(r"(?:^|_)(?:user|session)(?:$|_)", re.I)
STMT = re.compile(r"(?m)(?:^|[;{}])\s*(?:export\s+)?(?:(?:const|let|var)\s+[^;{}=]+?=\s*)?\s*$")
THEN_WINDOW = re.compile(r"\btypeof\s+window\s*!==?\s*(['\"])undefined\1\s*(?:\?|&&)\s*$")
IF_WINDOW = re.compile(r"\bif\s*\(\s*typeof\s+window\s*!==?\s*(['\"])undefined\1\s*\)\s*\{\s*$")
# Direct if blocks are still synchronous render; callbacks are not.
IF_BLOCK = re.compile(r"\b(?:if|else\s+if)\s*\(")


def lines_in(added, text, start, end):
    first = text.count("\n", 0, start) + 1
    last = first + text.count("\n", start, end)
    return first, any(n in added for n in range(first, last + 1))


def depths(code, positions):
    """Innermost lexical delimiters at selected offsets; strings are masked."""
    stack = []
    start = 0
    for pos in sorted(positions):
        for match in re.finditer(r"[{}()\[\]]", code[start:pos]):
            c = match.group()
            if c in "{([":
                stack.append((c, start + match.start()))
            elif stack and stack[-1][0] == {"}": "{", ")": "(", "]": "["}[c]:
                stack.pop()
        yield pos, (stack[-1][1] if stack else -1)
        start = pos


def candidates(text, suffix, architecture):
    if "localStorage" not in text and not ("props" in text and ("createEffect" in text or "useEffect" in text)):
        return
    clean, code, _ = architecture.source_views(text, suffix)
    components = {start - 1: (name, header, start, finish)
                  for name, header, start, finish in architecture.named_bodies(clean, code, suffix, str.isidentifier)
                  if name[0].isupper()}
    states = list(AUTH_STATE.finditer(code))
    effects = list(EFFECT.finditer(code))
    themes = [m for m in THEME.finditer(clean) if code[m.start():m.end("head")] == m["head"]]
    scopes = dict(depths(code, {m.start() for m in (*states, *effects, *themes)}))
    auth = {}
    for match in states:
        scope = scopes[match.start()]
        if scope not in components:
            continue
        state, setter, hook = match.groups()
        words = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", state)
        if STATE_WORD.search(words):
            auth[scope, setter, hook] = match
    for match in effects:
        effect = match["hook"]
        scope = scopes[match.start()]
        state = auth.get((scope, match["setter"], {"createEffect": "createSignal", "useEffect": "useState"}[effect]))
        if not state:
            continue
        name, header, start, _ = components[scope]
        if PROPS.search(code, header, start):
            yield ("auth", name, state[1], match["setter"], match["prop"]), (state.span(), match.span())

    if not themes:
        return
    scripts = [m.span() for m in HEAD_SCRIPT.finditer(code)]
    if_blocks = set()
    for m in IF_BLOCK.finditer(code):
        end = architecture.matching_end(code, m.end(), "(", ")")
        brace = re.match(r"\s*\{", code[end:])
        if brace:
            if_blocks.add(end + brace.end() - 1)
    parents = dict(depths(code, if_blocks))
    for match in themes:
        start = match.start()
        if any(a <= start < b for a, b in scripts):
            continue
        scope = scopes[start]
        # Only the module, component render body, or its direct if/else-if
        # blocks. A client callback/function is never mistaken for render.
        outer = scope
        while outer in parents:
            outer = parents[outer]
        if outer != -1 and outer not in components:
            continue
        prefix = clean[scope + 1:start]
        condition = THEN_WINDOW.search(prefix)
        direct_prefix = prefix[:condition.start()] if condition else prefix
        if not STMT.search(direct_prefix):
            continue
        if outer == -1 and (condition or scope != -1 and IF_WINDOW.search(clean[:scope + 1])):
            continue
        yield ("theme", components[outer][0] if outer in components else "", match["key"]), (match.span(),)


def findings(text, previous, suffix, added, architecture):
    old = Counter(key for key, _ in candidates(previous, suffix, architecture))
    current = list(candidates(text, suffix, architecture))
    growth = Counter(key for key, _ in current) - old
    for key, spans in current:
        if not growth[key]:
            continue
        locations = [lines_in(added, text, start, end) for start, end in spans]
        if not all(new for _, new in locations):
            continue
        growth[key] -= 1
        why = ("Seed user/session state from SSR props instead of replaying them from a client effect."
               if key[0] == "auth" else "Use the SSR theme snapshot for render; read browser theme after hydration or in a head script.")
        yield locations[-1][0], RULE, f"{why} ({CONTRACT})"
