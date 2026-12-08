#!/usr/bin/env python3
"""Read readiness of one already-issued Access key; never mint or retry writes."""
import argparse
import json
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit


class ReadinessError(Exception):
    def __init__(self, message, *, status=None, code=""):
        super().__init__(message)
        # Structured HTTP metadata lets callers diagnose the step without
        # parsing or printing the provider's diagnostic text.
        self.status = status
        self.code = code


def issued_subject(issued):
    """A key's scope parent may be an environment; its principal is org-scoped."""
    key = issued.get("key", {})
    if not isinstance(key, dict) or not isinstance(key.get("status"), dict):
        raise ReadinessError("issued Access key lacks its stable subject")
    name = key.get("name")
    match = re.fullmatch(
        r"(orgs/[A-Za-z0-9_-]+)(?:/projects/[A-Za-z0-9_-]+(?:/envs/[A-Za-z0-9_-]+)?)?/api_keys/[A-Za-z0-9_-]+",
        name if isinstance(name, str) else "")
    principal = key["status"].get("principal")
    if (not match or not isinstance(principal, str)
            or not re.fullmatch(re.escape(match[1]) + r"/principals/prn_[A-Za-z0-9]+", principal)):
        raise ReadinessError("issued Access key has an invalid or foreign stable subject")
    return match[1], principal


READINESS_MARGIN_SECONDS = 180
PROPAGATION_CODES = ("key_not_yet_propagated", "NOT_YET_PROPAGATED")


# Only the idempotent whoami read is retried, never key issuance or Broker writes.
READ_BACKOFF_SECONDS = (0.25, 0.5, 1)
READ_TIMEOUT_SECONDS = 10
TRANSIENT_CURL_EXITS = frozenset({5, 6, 7, 16, 18, 28, 52, 55, 56, 92})
SAFE_MEDIA_TYPES = frozenset({b"application/json", b"application/problem+json",
                              b"text/html", b"text/plain", b"application/octet-stream"})


def wait_for_identity(read, token, active_after_ms, api_url):
    if type(active_after_ms) is not int or not 0 <= active_after_ms <= 60000:
        raise ReadinessError("invalid Access propagation interval")
    time.sleep(active_after_ms / 1000)
    endpoint = api_url.rstrip("/") + "/v1/whoami"
    deadline = time.monotonic() + READINESS_MARGIN_SECONDS
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        identity = read(endpoint, token, allow_propagation=True, timeout=remaining)
        if time.monotonic() >= deadline:
            break
        if identity.get("code") not in PROPAGATION_CODES:
            return identity
        time.sleep(min(2, max(0, deadline - time.monotonic())))
    raise ReadinessError(f"issued Access key did not become ready within {READINESS_MARGIN_SECONDS} seconds")


def read_identity(endpoint, token, *, allow_propagation, timeout):
    # Header travels on stdin, never argv, a token URL or a credential file.
    config = 'header = "Authorization: Bearer ' + token.replace('\\', '\\\\').replace('"', '\\"') + '"\n'
    deadline = time.monotonic() + timeout
    error = ReadinessError("Access readiness deadline exhausted (HTTP unavailable, content-type=unavailable, attempts=0)")
    for attempt in range(1, len(READ_BACKOFF_SECONDS) + 2):
        budget = min(READ_TIMEOUT_SECONDS, deadline - time.monotonic())
        if budget <= 0:
            break
        status, content_type, code = None, "unavailable", ""
        try:
            result = subprocess.run(["curl", "-sS", "--max-time", str(budget), "-K", "-",
                                     "--user-agent", "Sylphx-access-readiness/1", "--url", endpoint,
                                     "--write-out", "\n%{http_code}\n%{content_type}"], input=config.encode(),
                                    capture_output=True, timeout=budget)
        except subprocess.TimeoutExpired:
            reason, retryable = "read timed out", True
        else:
            # Classify status before decoding the body, even if curl failed.
            # Only emit fixed media-type labels, never provider body or stderr.
            fields = result.stdout.rsplit(b"\n", 2)
            if len(fields) == 3 and re.fullmatch(rb"[1-5][0-9]{2}", fields[1]):
                body, raw_status, media = fields
                status = int(raw_status)
                media = media.split(b";", 1)[0].strip().lower()
                content_type = media.decode("ascii") if media in SAFE_MEDIA_TYPES else ("other" if media else "missing")
            value = None
            if status in (200, 401) and not result.returncode:
                try:
                    value = json.loads(body)
                except (ValueError, RecursionError):
                    pass
            if status == 401 and allow_propagation and isinstance(value, dict) and value.get("code") in PROPAGATION_CODES:
                return value
            if status is not None and 400 <= status < 500:
                reason, retryable = "refused", False
                if isinstance(value, dict) and isinstance(value.get("code"), str):
                    code = value["code"]  # Callers must allowlist before displaying.
            elif status is not None and 500 <= status < 600:
                reason, retryable = "server error", True
            elif result.returncode:
                reason = f"transport failed (curl exit {result.returncode})"
                retryable = result.returncode in TRANSIENT_CURL_EXITS
            elif status == 200 and isinstance(value, dict):
                return value
            elif status in (200, None):
                reason, retryable = "returned an invalid response", True
            else:
                reason, retryable = "returned an unexpected status", False
        error = ReadinessError(
            f"Access readiness {reason} (HTTP {status or 'unavailable'}, "
            f"content-type={content_type}, attempts={attempt})", status=status, code=code)
        if not retryable or attempt > len(READ_BACKOFF_SECONDS):
            break
        delay = READ_BACKOFF_SECONDS[attempt - 1]
        if time.monotonic() + delay >= deadline:
            break
        time.sleep(delay)
    raise error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", required=True)
    args = parser.parse_args()
    url = urlsplit(args.api_url)
    if url.scheme != "https" or not url.netloc or url.query or url.fragment or url.username or url.password:
        raise ReadinessError("Access readiness requires the ordinary HTTPS API endpoint")
    issued = json.load(sys.stdin)
    token = issued.get("api_key")
    if not isinstance(token, str) or not token or any(c in token for c in "\r\n"):
        raise ReadinessError("issued Access key is absent or malformed")
    org, principal = issued_subject(issued)
    identity = wait_for_identity(read_identity, token, issued.get("active_after_ms"), args.api_url)
    if (identity.get("org") != org
            or principal != org + "/principals/" + identity.get("principal", "")):
        raise ReadinessError("ready identity differs from the issued key")
    print(json.dumps({"ready": True, "principal": identity.get("principal"), "org": identity.get("org")}))


def cli():
    try:
        main()
        return 0
    except ReadinessError as error:
        print("Access readiness failed: " + str(error) + "; no Broker request was sent", file=sys.stderr)
    except subprocess.TimeoutExpired:
        print("Access readiness failed: identity read timed out; no Broker request was sent", file=sys.stderr)
    except (KeyError, ValueError, TypeError):
        # Parser exceptions can quote input; never print the issued credential.
        print("Access readiness failed: malformed readiness input or identity; no Broker request was sent", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(cli())
