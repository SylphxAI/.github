#!/usr/bin/env python3
"""Bounded curl requests with allowlisted, content-free failure diagnostics.

Bodies belong in caller-owned files. Secrets (including signed URLs) belong in
stdin config, not argv. Each replay uses identical config, body and destination;
callers remain responsible for the endpoint's idempotency contract.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
import ipaddress
import math
from pathlib import Path
import random
import re
import selectors
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

# 16 (CURLE_HTTP2) and 92 (CURLE_HTTP2_STREAM) can clear on a fresh attempt.
TRANSIENT = {6, 7, 16, 28, 35, 52, 56, 92}
HTTP_REDIRECTS = ("--location", "--max-redirs", "5", "--proto-redir", "=http,https")
FIELDS = ("time_namelookup", "time_connect", "time_appconnect",
          "time_starttransfer", "time_total", "remote_ip", "http_code")
WRITE_OUT = "\t".join("%{" + field + "}" for field in FIELDS)


@dataclass(frozen=True)
class Policy:
    attempts: int = 5
    budget: float = 120
    attempt_time: float = 30
    base_delay: float = 2
    require_retry_after: tuple[int, ...] = ()

    def __post_init__(self):
        if (not 1 <= self.attempts <= 20 or
                any(not 400 <= status <= 599 for status in self.require_retry_after) or
                any(not math.isfinite(n) or n <= 0 for n in (self.budget, self.attempt_time)) or
                not math.isfinite(self.base_delay) or self.base_delay < 0):
            raise ValueError("invalid network retry policy")


@dataclass(frozen=True)
class Result:
    code: str
    returncode: int
    rate_limited: bool = False

    @property
    def retryable(self):
        status = int(self.code)
        # A witnessed permanent refusal wins even if its body stalls. For
        # retryable statuses, still reject non-transient local/curl failures.
        if 400 <= status < 500 and status not in (408, 429) and not self.rate_limited:
            return False
        if self.returncode:
            return self.returncode in TRANSIENT
        return status in (0, 408, 429) or status >= 500 or self.rate_limited

    def require_success(self, label):
        if self.returncode or not self.code.startswith("2"):
            cause = f"curl exit {self.returncode}" if self.returncode else f"HTTP {self.code}"
            raise OSError(f"{label}: {cause}")  # Never include stderr, URL or body.


def metrics(raw):
    """Do not forward arbitrary curl output, even when malformed/truncated."""
    values = raw.decode("ascii", errors="replace").strip().split("\t")
    result = dict.fromkeys(FIELDS, "unavailable")
    result["http_code"] = "000"
    if len(values) != len(FIELDS):
        return result
    for field, value in zip(FIELDS[:5], values[:5]):
        if re.fullmatch(r"[0-9]{1,12}\.[0-9]{1,9}", value):
            result[field] = value
    try:
        if "%" not in values[5]:  # A zone identifier is not an IP address.
            result["remote_ip"] = str(ipaddress.ip_address(values[5]))
    except ValueError:
        pass
    if re.fullmatch(r"[0-9]{3}", values[6]):
        result["http_code"] = values[6]
    return result


def stream_curl(args, config, destination, max_bytes, timeout):
    """Bound stdout before disk writes, including chunked bodies on older curl."""
    deadline = time.monotonic() + timeout
    # The private, unnamed files hold input config and timing output only.
    with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as timing, open(destination, "wb") as body:
        source.write(config)
        source.seek(0)
        with subprocess.Popen(["curl", "-q", "-s", *args, "-o", "-", "-w", "%{stderr}" + WRITE_OUT],
                              stdin=source, stdout=subprocess.PIPE, stderr=timing) as process:
            received, forced_exit = 0, None
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0 or not selector.select(remaining):
                            forced_exit = 28
                            break
                        chunk = process.stdout.read1(1024 * 1024)
                        if not chunk:
                            break
                        received += len(chunk)
                        if received > max_bytes:
                            forced_exit = 63
                            break
                        body.write(chunk)
                if forced_exit is not None:
                    process.kill()
                try:
                    process.wait(timeout=max(0.001, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    forced_exit = 28
                    process.kill()
                    process.wait()
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
            timing.seek(0)
            return subprocess.CompletedProcess(args, forced_exit or process.returncode, timing.read(16384))


def final_headers(headers):
    # Curl includes preceding redirects and proxy CONNECT headers. Only the
    # final response can classify a 403 or Retry-After; never forward raw header values.
    if not headers.is_file():
        return BytesParser().parsebytes(b"")
    raw = headers.read_bytes().replace(b"\r\n", b"\n").rstrip(b"\n")
    if not raw:
        return BytesParser().parsebytes(b"")
    final = raw.rsplit(b"\n\n", 1)[-1].partition(b"\n")[2]
    return BytesParser().parsebytes(final)


def github_rate_limited(headers):
    parsed = final_headers(headers)
    return (parsed.get("X-RateLimit-Remaining", "").strip() == "0" or
            re.fullmatch(r"[0-9]+", parsed.get("Retry-After", "").strip()) is not None)


def retry_after_seconds(headers):
    value = final_headers(headers).get("Retry-After")
    if value is None:
        return None
    text = value.strip()
    if re.fullmatch(r"[0-9]{1,10}", text):
        return float(int(text))
    try:
        date = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if date is None or date.tzinfo is None:
        return None
    return max(0.0, date.timestamp() - time.time())


def dump_header_path(curl_args):
    target = None
    skip = False
    for index, arg in enumerate(curl_args):
        if skip:
            skip = False
            continue
        if arg in ("-D", "--dump-header") and index + 1 < len(curl_args):
            target = Path(curl_args[index + 1])
            skip = True
        elif arg.startswith("--dump-header="):
            target = Path(arg.split("=", 1)[1])
        elif arg.startswith("-D") and len(arg) > 2:
            target = Path(arg[2:])
    return target


def run(curl_args, *, config=b"", label, policy=Policy(), destination=None, max_bytes=None,
        response_headers=None):
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,47}", label):
        raise ValueError("invalid network diagnostic label")
    with ExitStack() as stack:
        if response_headers is not None:
            header_path = Path(response_headers)
            curl_args = [*curl_args, "--dump-header", str(header_path)]
        else:
            header_path = dump_header_path(curl_args)
            if header_path is None:
                header_dir = stack.enter_context(tempfile.TemporaryDirectory(prefix="network-headers-"))
                header_path = Path(header_dir) / "headers"
                curl_args = [*curl_args, "--dump-header", str(header_path)]
        deadline = time.monotonic() + policy.budget
        result = Result("000", 28)
        for attempt in range(1, policy.attempts + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            limit = min(policy.attempt_time, remaining)
            try:
                # -q must be first: ~/.curlrc must not enable verbose output,
                # extra retries or credential forwarding. Explicit bounds win over
                # caller arguments, and the subprocess deadline covers curl too.
                if max_bytes is not None:
                    process = stream_curl([*curl_args, "--max-time", str(limit)], config,
                                          destination, max_bytes, remaining)
                else:
                    process = subprocess.run(
                        ["curl", "-q", "-sS", *curl_args, "--max-time", str(limit),
                         "--write-out", WRITE_OUT], input=config, stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL, timeout=remaining)
                diagnostic = metrics(process.stdout)
                code = diagnostic["http_code"]
                rate_limited = code == "403" and response_headers is not None and github_rate_limited(header_path)
                result = Result(code, process.returncode, rate_limited)
            except subprocess.TimeoutExpired:
                diagnostic = metrics(b"")
                result = Result("000", 28)
            if result.returncode == 0 and result.code != "000" and int(result.code) < 400:
                return result
            remaining = deadline - time.monotonic()
            stop = ("permanent" if not result.retryable else "attempts-exhausted"
                    if attempt == policy.attempts else "budget-exhausted" if remaining <= 0 else "retry")
            retry_after = (retry_after_seconds(header_path)
                           if stop == "retry" and result.returncode == 0 and result.code != "000" else None)
            if stop == "retry" and int(result.code) in policy.require_retry_after and retry_after is None:
                stop = "missing-retry-after"
            minimum = retry_after if retry_after is not None else 0.0
            exp_delay = min(policy.base_delay * 2 ** (attempt - 1), max(policy.base_delay * 8, 20.0))
            delay = min(max(exp_delay, minimum) * random.uniform(1, 1.25),
                        max(0, remaining)) if stop == "retry" else 0
            if delay >= remaining and stop == "retry":
                stop, delay = "budget-exhausted", 0
            detail = " ".join(f"{field}={diagnostic[field]}" for field in FIELDS)
            print(f"::warning::network {label}: attempt={attempt}/{policy.attempts} "
                  f"curl_exit={result.returncode} {detail} stop={stop} retry_in={delay:.3f}s",
                  file=sys.stderr, flush=True)
            if stop != "retry":
                return result
            time.sleep(delay)
        return result


def quote(value):
    if any(c in value for c in "\r\n\0"):
        raise ValueError("invalid network config value")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def request(url, destination, *, label, headers=(), curl_args=(), policy=Policy(), max_bytes=None,
            response_headers=None):
    config = "url = " + quote(url) + "\n"
    config += "".join("header = " + quote(header) + "\n" for header in headers)
    output = ["-o", str(destination)] if max_bytes is None else []
    return run(["-K", "-", *output, *curl_args], config=config.encode(), label=label,
               policy=policy, destination=destination, max_bytes=max_bytes, response_headers=response_headers)


def read(url, *, label, headers=(), curl_args=(), policy=Policy()):
    with tempfile.TemporaryDirectory(prefix="network-read-") as work:
        path = Path(work) / "body"
        result = request(url, path, label=label, headers=headers, curl_args=curl_args, policy=policy)
        result.require_success(label)
        return path.read_bytes()


@contextmanager
def download(url, *, label, max_bytes, redirect, policy=Policy()):
    """Disk-buffered archive read; validate each redirect before contacting it."""
    deadline = time.monotonic() + policy.budget
    with tempfile.TemporaryDirectory(prefix="network-download-") as work:
        body, headers = Path(work) / "body", Path(work) / "headers"
        for _ in range(6):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OSError(f"{label}: network budget exhausted")
            result = request(url, body, label=label, max_bytes=max_bytes,
                             curl_args=("--max-filesize", str(max_bytes), "-D", str(headers)),
                             policy=Policy(policy.attempts, remaining, policy.attempt_time, policy.base_delay))
            if result.returncode == 63:
                raise ValueError("archive exceeds size limit")
            if result.code in ("301", "302", "303", "307", "308") and not result.returncode:
                # Only headers affect routing, never diagnostic output. Curl
                # may prefix an HTTPS proxy's CONNECT response; use the last block.
                blocks = headers.read_bytes().replace(b"\r\n", b"\n").strip().split(b"\n\n")
                parsed = BytesParser().parsebytes(blocks[-1].split(b"\n", 1)[-1])
                location = parsed.get("Location")
                if not location:
                    raise ValueError("archive redirect lacks a destination")
                target = urllib.parse.urljoin(url, location)
                redirected = redirect.redirect_request(urllib.request.Request(url), None,
                                                       int(result.code), "", parsed, target)
                if redirected is None:
                    raise ValueError("archive redirect refused")
                url = redirected.full_url
                continue
            result.require_success(label)
            with body.open("rb") as stream:
                yield stream
            return
        raise ValueError("too many archive redirects")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--label", required=True)
    parser.add_argument("--attempts", type=int, default=5)
    parser.add_argument("--budget", type=float, default=120)
    parser.add_argument("--max-time", type=float, default=30)
    parser.add_argument("--base-delay", type=float, default=2)
    parser.add_argument("--require-retry-after", action="append", type=int, default=[], metavar="STATUS")
    parser.add_argument("--fail-http", action="store_true")
    parser.add_argument("curl_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    curl_args = args.curl_args[1:] if args.curl_args[:1] == ["--"] else args.curl_args
    # All CLI consumers use -K - so a replay can reread the same private input.
    config = sys.stdin.buffer.read() if "-K" in curl_args else b""
    result = run(curl_args, config=config, label=args.label,
                 policy=Policy(attempts=args.attempts, budget=args.budget,
                               attempt_time=args.max_time, base_delay=args.base_delay,
                               require_retry_after=tuple(args.require_retry_after)))
    print(result.code)
    return result.returncode or (22 if args.fail_http and int(result.code) >= 400 else 0)


if __name__ == "__main__":
    sys.exit(main())
