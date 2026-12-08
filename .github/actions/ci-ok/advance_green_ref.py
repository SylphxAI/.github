"""Publish the exact push SHA using GitHub's server-side fast-forward check."""

import json
import os
import re
import sys
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

REF = "refs/sylphx/green"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never forward the workflow token to another endpoint.


def github_request(method, url, token, body=None):
    request = Request(
        url,
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
        },
    )
    try:
        with build_opener(NoRedirect()).open(request, timeout=10) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        with error:
            try:
                payload = json.loads(error.read(8192))
            except (ValueError, OSError):
                payload = {}
            # Keep only useful GitHub fields. Redact before truncating, and
            # escape controls so the server cannot inject workflow commands.
            fields = {}
            if isinstance(payload, dict):
                for key in ("message", "documentation_url"):
                    value = payload.get(key)
                    if isinstance(value, str):
                        value = value.replace(token, "[redacted]") if token else value
                        fields[key] = value[:512] + ("…" if len(value) > 512 else "")
            return error.code, fields


def require_status(method, path, status, payload, expected):
    if status != expected:
        details = f": {json.dumps(payload)}" if status >= 300 and payload else ""
        raise RuntimeError(f"GitHub HTTP {status} from {method} {path}{details}")


def advance(sha, request):
    for _ in range(3):
        status, current = request("GET", f"git/{REF}")
        if status == 404:
            # POST only creates; a concurrent winner cannot be overwritten.
            method, path, body, expected = "POST", "git/refs", {"ref": REF, "sha": sha}, 201
        else:
            require_status("GET", f"git/{REF}", status, current, 200)
            if current["object"]["sha"] == sha:
                print(f"{REF} already points to {sha}.")
                return
            # Ask GitHub to enforce ancestry against the server's current ref.
            method, path, body, expected = "PATCH", f"git/{REF}", {"sha": sha, "force": False}, 200
        status, payload = request(method, path, body)
        if status == expected:
            print(f"Published {REF} at {sha}.")
            return
        if status not in (409, 422):
            require_status(method, path, status, payload, expected)
        # Creation/update races and non-fast-forwards can both return 409/422.
        # Re-read so we can recover from races without ever forcing an update.

    # A conflict is harmless only if the published commit already covers this SHA.
    read_status, current = request("GET", f"git/{REF}")
    if read_status == 200:
        published = current["object"]["sha"]
        if published == sha:
            print(f"{REF} already points to {sha}.")
            return
        compare_status, comparison = request("GET", f"compare/{sha}...{published}?per_page=1")
        if compare_status == 200 and comparison.get("status") == "ahead":
            print(f"{REF} already points to a newer commit ({published}).")
            return
    require_status(method, path, status, payload, expected)


def main():
    if os.environ.get("GITHUB_EVENT_NAME") != "push" or os.environ.get("GITHUB_REF") != "refs/heads/main":
        return
    sha = os.environ["GITHUB_SHA"]
    if not re.fullmatch(r"[0-9a-f]{40}", sha) or sha == "0" * 40:
        sys.exit("Expected a main push commit SHA")
    api = f'{os.environ["GITHUB_API_URL"]}/repos/{os.environ["GITHUB_REPOSITORY"]}'
    token = os.environ["GREEN_REF_TOKEN"]

    def request(method, path, body=None):
        return github_request(method, f"{api}/{path}", token, body)

    try:
        advance(sha, request)
    except RuntimeError as error:
        sys.exit(f"Could not publish {REF}: {error}")
    except (OSError, ValueError, KeyError) as error:
        sys.exit(f"Could not publish {REF} ({type(error).__name__})")


if __name__ == "__main__":
    main()
