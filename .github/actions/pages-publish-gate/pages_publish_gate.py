#!/usr/bin/env python3
"""Non-regress gate for a web preview deploy (the pages-publish-gate action).

Publish a commit only when it is ahead of the commit the preview serves.

  served sha missing, 404/410, or not a sha   publish  (nothing to protect)
  ahead                                       publish
  identical, behind                          skip
  diverged                                   check for equivalent Git trees
  no tree match, read or compare failed      fail closed (exit 1)

The token is read from GATE_TOKEN, never from an argument. Invalid invocation exits 2.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

SHA = re.compile(r"^[0-9a-f]{7,40}$")
FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
API = "https://api.github.com"
TIMEOUT = 30
SERVED_MAX_BYTES = 1 << 20
COMPARE_MAX_BYTES = 64 << 20
COMPARE_BACKOFF = (0, 1, 2)  # Initial attempt, then two bounded retries.
COMPARE_STATUSES = ("ahead", "identical", "behind", "diverged")
# Cloudflare Pages (*.pages.dev) answers urllib's default "Python-urllib/3.x" with HTTP 403.
USER_AGENT = "sylphx-pages-publish-gate/1 (+https://github.com/SylphxAI/.github)"


class ReadError(Exception):
    """A request failed in a way that says nothing about what is served."""


class ResponseTooLarge(ReadError):
    """The response exceeded its request-specific read limit."""


def http_get(
    url: str, headers: dict[str, str] | None = None, *, max_bytes: int = SERVED_MAX_BYTES
) -> tuple[int, str]:
    """(status, body). An HTTP error status is returned; a network failure raises ReadError."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310 - https URLs from the caller
            body = resp.read(max_bytes + 1)
            if len(body) > max_bytes:
                raise ResponseTooLarge(f"response exceeds {max_bytes:,}-byte limit")
            return resp.status, body.decode("utf-8", "replace")
    except urllib.error.HTTPError as err:
        return err.code, ""
    except (OSError, ValueError, http.client.HTTPException) as err:
        raise ReadError(str(err)) from err


def served_from_body(body: str, key: str) -> str:
    """The served commit named by a JSON object's key or by a plain-text body; "" when there is none."""
    text = body.strip()
    value = text
    if text.startswith("{"):
        try:
            data = json.loads(text)
            value = str(data.get(key, "")) if isinstance(data, dict) else ""
        except ValueError:
            value = ""
    value = value.strip().lower()
    return value if SHA.match(value) else ""


def decide(run_sha: str, served: str, compare, resolve_divergence=None) -> tuple[bool, str]:
    """(publish, reason). `compare(served, run_sha)` returns the compare API status or raises ReadError."""
    if not served:
        return True, "nothing served"
    status = compare(served, run_sha)
    if status == "ahead":
        return True, f"ahead of {served}"
    if status in ("identical", "behind"):
        return False, f"{status}: the preview serves {served}"
    if status == "diverged":
        if resolve_divergence is not None:
            return resolve_divergence(served, run_sha)
        raise ReadError("the commits diverged; the run is not ahead of the served commit")
    raise ReadError("compare did not establish ancestry")


def commit_tree(record: dict) -> tuple[str, str]:
    """Only complete object IDs can establish tree equivalence."""
    try:
        sha = record["sha"]
        tree = record["commit"]["tree"]["sha"]
        if FULL_SHA.fullmatch(sha) and FULL_SHA.fullmatch(tree):
            return sha, tree
    except (KeyError, TypeError) as err:
        raise ReadError("missing or invalid commit or tree SHA") from err
    raise ReadError("missing or invalid commit or tree SHA")


def github_divergence(repository: str, token: str):
    def fetch(path: str):
        code, body = http_get(
            f"{API}/repos/{repository}/commits{path}",
            {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
            max_bytes=COMPARE_MAX_BYTES,
        )
        if code != 200:
            raise ReadError(f"commit lookup answered HTTP {code}")
        try:
            return json.loads(body)
        except ValueError as err:
            raise ReadError("commit lookup returned invalid JSON") from err

    def tree_at(ref: str) -> str:
        sha, tree = commit_tree(fetch(f"/{ref}"))
        if not sha.startswith(ref):  # Served metadata may abbreviate a commit.
            raise ReadError("commit lookup returned a different SHA")
        return tree

    def resolve(served: str, run_sha: str) -> tuple[bool, str]:
        served_tree = tree_at(served)
        if tree_at(run_sha) == served_tree:
            return False, f"diverged: already serving tree {served_tree}"

        # GitHub lists commits reachable from this immutable SHA, including the head.
        for page in range(1, 6):
            history = fetch(f"?sha={run_sha}&per_page=100&page={page}")
            if not isinstance(history, list) or len(history) > 100:
                raise ReadError("invalid commit history page")
            for record in history:
                sha, tree = commit_tree(record)
                if sha != run_sha and tree == served_tree:
                    return True, f"diverged: ancestor {sha} matches served tree {tree}"
            if len(history) < 100:
                break
        raise ReadError("the commits diverged; no matching ancestor tree found")

    return resolve


def github_compare(repository: str, token: str):
    def compare(served: str, run_sha: str) -> str:
        # GitHub includes changed-file patches only on the first page. The
        # ancestry status is on later pages too, without the large patch list.
        url = f"{API}/repos/{repository}/compare/{served}...{run_sha}?per_page=1&page=2"
        last_error = ""
        for delay in COMPARE_BACKOFF:
            if delay:
                time.sleep(delay)
            try:
                code, body = http_get(
                    url,
                    {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                    max_bytes=COMPARE_MAX_BYTES,
                )
            except ResponseTooLarge:
                # A deterministic overflow is not a transient JSON failure.
                raise
            except ReadError:
                last_error = "compare request failed in transport"
                continue
            if 500 <= code < 600:
                last_error = f"compare answered HTTP {code}"
                continue
            if code != 200:
                raise ReadError(f"compare answered HTTP {code}")
            try:
                data = json.loads(body)
            except ValueError:
                last_error = "compare answered a body that is not JSON"
                continue
            status = data.get("status") if isinstance(data, dict) else None
            if status in COMPARE_STATUSES:
                return status
            last_error = "compare returned JSON without a recognized ancestry status"
        raise ReadError(f"{last_error} after {len(COMPARE_BACKOFF)} attempts")

    return compare


def read_served(url: str, key: str) -> tuple[str, str]:
    """(served sha, problem). A 404/410 or a body with no sha is "nothing served"; anything else is a problem."""
    try:
        code, body = http_get(url)
    except ReadError as err:
        return "", f"cannot read {url} ({err})"
    if code in (404, 410):
        return "", ""
    if code != 200:
        return "", f"cannot read {url} (HTTP {code})"
    return served_from_body(body, key), ""


def emit(publish: bool, reason: str, served: str) -> None:
    print(f"publish={str(publish).lower()}: {reason}")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"publish={str(publish).lower()}\nreason={reason}\nserved-sha={served}\n")


def refuse(reason: str, served: str) -> int:
    reason = " ".join(reason.splitlines()) + "; not publishing blind"
    emit(False, reason, served)
    print(f"::error::{reason}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None, compare=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run-sha", required=True)
    ap.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", ""))
    ap.add_argument("--served-sha", default="")
    ap.add_argument("--served-sha-url", default="")
    ap.add_argument("--served-sha-key", default="git_sha")
    args = ap.parse_args(argv)

    run_sha = args.run_sha.strip().lower()
    if not FULL_SHA.match(run_sha):
        print(f"::error::run-sha must be a 40-hex commit, got '{args.run_sha[:60]}'", file=sys.stderr)
        return 2

    served = args.served_sha.strip().lower()
    if served and not SHA.match(served):
        served = ""
    problem = ""
    if not served and args.served_sha_url:
        served, problem = read_served(args.served_sha_url, args.served_sha_key or "git_sha")
    if problem:
        return refuse(problem, "")

    resolve_divergence = None
    if compare is None:
        if not args.repository:
            print("::error::repository is required", file=sys.stderr)
            return 2
        token = os.environ.get("GATE_TOKEN", "")
        compare = github_compare(args.repository, token)
        resolve_divergence = github_divergence(args.repository, token)
    try:
        publish, reason = decide(run_sha, served, compare, resolve_divergence)
    except ReadError as err:
        return refuse(f"could not compare {run_sha} with {served} ({err})", served)
    emit(publish, reason, served)
    return 0


if __name__ == "__main__":
    sys.exit(main())
