"""Publish the exact push SHA using GitHub's server-side fast-forward check."""

import json
import os
import re
import sys
from urllib.error import HTTPError, URLError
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
            return error.code, {}


def advance(sha, request):
    for _ in range(3):
        status, current = request("GET", REF)
        if status == 200 and current["object"]["sha"] == sha:
            print(f"{REF} already points to {sha}.")
            return
        if status == 404:
            # POST only creates; a concurrent winner cannot be overwritten.
            status, _ = request("POST", "refs", {"ref": REF, "sha": sha})
        elif status == 200:
            # Unlike a plain Git push to a custom namespace, force:false asks
            # GitHub to enforce ancestry against the server's current ref.
            status, _ = request("PATCH", REF, {"sha": sha, "force": False})
        if status in (200, 201):
            print(f"Published {REF} at {sha}.")
            return
        if status in (401, 403, 404):
            print(f"::notice::{REF} was not published (GitHub HTTP {status}); "
                  "ensure the ci-ok job grants its GITHUB_TOKEN contents: write "
                  "and repository rules permit this ref. The CI verdict is unchanged.")
            return
        if status not in (409, 422):
            raise RuntimeError(f"GitHub HTTP {status} publishing {REF}")
        # Creation/update races and non-fast-forwards can both return 409/422.
        # Re-read so we can recover from races without ever forcing an update.
    print(f"::notice::{REF} was not published: GitHub rejected the fast-forward "
          f"or creation (HTTP {status}); a newer or divergent commit may already be published.")


def main():
    if os.environ.get("GITHUB_EVENT_NAME") != "push" or os.environ.get("GITHUB_REF") != "refs/heads/main":
        return
    sha = os.environ["GITHUB_SHA"]
    if not re.fullmatch(r"[0-9a-f]{40}", sha) or sha == "0" * 40:
        sys.exit("Expected a main push commit SHA")
    api = f'{os.environ["GITHUB_API_URL"]}/repos/{os.environ["GITHUB_REPOSITORY"]}/git'
    token = os.environ["GREEN_REF_TOKEN"]

    def request(method, path, body=None):
        return github_request(method, f"{api}/{path}", token, body)

    try:
        advance(sha, request)
    except (RuntimeError, URLError, TimeoutError, ValueError, KeyError) as error:
        # Publishing is optional; the verdict still represents CI results.
        print(f"::warning::Could not publish {REF} ({type(error).__name__}); "
              "the CI verdict is unchanged.")


if __name__ == "__main__":
    main()
