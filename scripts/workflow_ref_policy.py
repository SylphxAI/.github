"""Source trust for ordinary GitHub Actions and reusable workflow calls."""
from __future__ import annotations

import re

ENTERPRISE_SOURCES = frozenset({'sylphxai/.github', 'cubeage/.github', 'epiowai/.github', 'ozyrixltd/.github'})
FULL_SHA = re.compile(r'[0-9a-fA-F]{40}')
USES = re.compile(r"^\s*-?\s*uses\s*:\s*(?P<value>'[^']*'|\"[^\"]*\"|[^\s'\"]+)(?:\s+#(?P<version>.*))?\s*$")
GITHUB_REF = re.compile(r"(?P<repo>[\w.-]+/[\w.-]+)(?:/(?P<path>[^@\s]+))?(?:@(?P<ref>.*))?")


# Existing callers can advance these exact paths to the last provider commit,
# never to a deleted target on main. Other owners and paths remain independent.
LAST_PROVIDER_SHA = "3bbd7afab21f454b3646cc7f1d8b8e637e146273"
RETIRED_PATHS = frozenset({
    ".github/actions/ci-ok-polling", ".github/actions/needs-pass",
    ".github/workflows/changes.yml", ".github/workflows/rust-check.yml",
    ".github/workflows/shared-baseline-check.yml", ".github/workflows/release.yml",
    ".github/workflows/image-attest-lane.yml", ".github/workflows/publish-npm.yml",
})


def retired(repository, path):
    return repository.lower() == 'sylphxai/.github' and path in RETIRED_PATHS


def enterprise_main(repository, ref, path):
    return ref == 'main' and repository.lower() in ENTERPRISE_SOURCES and not retired(repository, path)


def valid_ref(target):
    ref = GITHUB_REF.fullmatch(target)
    return ref is not None and (FULL_SHA.fullmatch(ref['ref'] or '') is not None
                                or enterprise_main(ref['repo'], ref['ref'], ref['path']))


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
        for line, repo, target, ref, _ in github_refs(text or ''):
            trusted = repo.lower() in ENTERPRISE_SOURCES
            if (trusted or not enterprise_only) and not (FULL_SHA.fullmatch(ref) or enterprise_main(repo, ref, target)):
                yield path, line, repo, ref, (
                    'retired references must use a full commit SHA; migrate off this API' if retired(repo, target) else
                    'enterprise .github references must use a full commit SHA or @main' if trusted
                    else 'third-party or non-shared references must use a full commit SHA')
