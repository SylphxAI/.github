"""Source trust for ordinary GitHub Actions and reusable workflow calls."""
from __future__ import annotations

import re

ENTERPRISE_SOURCES = frozenset({'sylphxai/.github', 'cubeage/.github', 'epiowai/.github', 'ozyrixltd/.github'})
FULL_SHA = re.compile(r'[0-9a-fA-F]{40}')
USES = re.compile(r"^\s*-?\s*uses\s*:\s*(?P<value>'[^']*'|\"[^\"]*\"|[^\s'\"]+)(?:\s+#(?P<version>.*))?\s*$")
GITHUB_REF = re.compile(r"(?P<repo>[\w.-]+/[\w.-]+)(?:/(?P<path>[^@\s]+))?(?:@(?P<ref>.*))?")


def enterprise_main(repository, ref):
    return ref == 'main' and repository.lower() in ENTERPRISE_SOURCES


def valid_ref(target):
    ref = GITHUB_REF.fullmatch(target)
    return ref is not None and (FULL_SHA.fullmatch(ref['ref'] or '') is not None
                                or enterprise_main(ref['repo'], ref['ref']))


def github_refs(text):
    """Yield line, repository, target path, ref and comment for repository uses."""
    for number, line in enumerate(text.splitlines(), 1):
        match = USES.match(line)
        if not match:
            continue
        value = match['value'].strip("'\"")
        if value.startswith(('./', '$/', 'docker://')):
            continue
        ref = GITHUB_REF.fullmatch(value)
        if ref:
            yield number, ref['repo'], ref['path'] or '', ref['ref'] or '', (match['version'] or '').strip()


def format_errors(files, *, enterprise_only=False):
    for path, text in sorted(files.items()):
        for line, repo, _, ref, _ in github_refs(text or ''):
            trusted = repo.lower() in ENTERPRISE_SOURCES
            if (trusted or not enterprise_only) and not (FULL_SHA.fullmatch(ref) or enterprise_main(repo, ref)):
                yield path, line, repo, ref, (
                    'enterprise .github references must use a full commit SHA or @main' if trusted
                    else 'third-party or non-shared references must use a full commit SHA')
