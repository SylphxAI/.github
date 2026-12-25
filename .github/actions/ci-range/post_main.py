#!/usr/bin/env python3
"""Authenticated post-main proof selection, shared by CI range and red-main.

The workflow-run conclusion is not proof: optional publication can fail after
verified passed. Likewise a newer recording/dispatch/merge_group check cannot
mask a full post-main failure. Unknown or incomplete reads are never green.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from email.parser import Parser
from email.utils import parsedate_to_datetime
from itertools import islice
import json
import os
import re
import selectors
import struct
import subprocess
import sys
import tempfile
import time
import zipfile
import zlib
from urllib.parse import urlencode

ACTIONS_APP_ID = 15368
# Opt-in required-job marker (after required work; plain cancellation is not failure). Keep anchor name byte-identical.
FAIL_FAST_STEP = "Cancel failed current run"
PAGE_SIZE = 100
PAGE_LIMIT = 5
# Jobs include step details; large responses can time out upstream with a 502.
JOB_PAGE_SIZE = 30
JOB_PAGE_LIMIT = (PAGE_LIMIT * PAGE_SIZE + JOB_PAGE_SIZE - 1) // JOB_PAGE_SIZE
RUN_PAGE_LIMIT = 50  # 5,000 retained runs of one workflow.
WALK_LIMIT = 200
REMOTE_WALK_LIMIT = 350  # Red-main can lag hundreds of direct pushes.


API_BACKOFF = (1, 2, 4)  # Four attempts, including the initial request.
API_RETRYABLE = {429, 502, 503, 504}
API_MAX_RETRY_AFTER = 10
# gh reports transport failures on stderr without an HTTP response.
API_TRANSIENT_TRANSPORT = re.compile(
    r"(?:i/o timeout|TLS handshake timeout|context deadline exceeded|"
    r"connection reset by peer|connection refused|unexpected EOF|"
    r"temporary failure in name resolution|server misbehaving|EOF)\s*$", re.I)


def retry_delay(headers, backoff):
    value = Parser().parsestr(headers, headersonly=True).get("Retry-After")
    if value is None:
        return backoff
    try:
        if re.fullmatch(r"[0-9]+", value.strip()):
            minimum = int(value)
        else:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                return None
            minimum = max(0, date.timestamp() - time.time())
    except (ValueError, TypeError, OverflowError, OSError):
        return None
    # Do not retry sooner than instructed, or block the proof indefinitely.
    return max(backoff, minimum) if minimum <= API_MAX_RETRY_AFTER else None


def api(path):
    env = dict(os.environ)
    env["GH_TOKEN"] = env.get("ACTIONS_TOKEN") or env.get("TOKEN") or env.get("GH_TOKEN", "")
    for attempt in range(len(API_BACKOFF) + 1):
        headers = ""
        try:
            result = subprocess.run(["gh", "api", path, "--include"], env=env,
                                    capture_output=True, text=True, timeout=35)
        except subprocess.TimeoutExpired:
            reason, retryable = "timeout", True
        else:
            response, separator, body = result.stdout.partition("\n\n")
            status_line, _, headers = response.partition("\n")
            match = re.fullmatch(r"HTTP/\d(?:\.\d+)? ([1-5][0-9]{2})(?: .*)?", status_line)
            status = int(match[1]) if match else None
            if result.returncode == 0 and status == 200 and separator:
                return json.loads(body)
            if status is not None:
                reason, retryable = f"HTTP {status}", status in API_RETRYABLE
            else:
                reason = "transport or response framing error"
                retryable = (result.returncode != 0 and not result.stdout
                             and API_TRANSIENT_TRANSPORT.search(result.stderr) is not None)
        if retryable and attempt < len(API_BACKOFF):
            delay = retry_delay(headers, API_BACKOFF[attempt])
            if delay is not None:
                time.sleep(delay)
                continue
        # Never log provider bodies, stderr, headers or credentials.
        raise ValueError(f"GitHub proof read failed ({reason})")


# Limits apply while receiving bytes, before ZIP expansion. The archive is
# staged on disk; only selected failed-step members enter diagnostic memory.
LOG_ARCHIVE_LIMIT = 32 * 1024 * 1024
LOG_MEMBER_LIMIT = 4 * 1024 * 1024
LOG_SELECTED_LIMIT = 8 * 1024 * 1024
LOG_MEMBER_COUNT = 10000
LOG_TIMEOUT = 35


@contextmanager
def attempt_logs(repo, run):
    """Bounded provider ZIP for the authenticated attempt, never a whole-body CLI."""
    env = dict(os.environ)
    env["GH_TOKEN"] = env.get("ACTIONS_TOKEN") or env.get("TOKEN") or env.get("GH_TOKEN", "")
    path = f"repos/{repo}/actions/runs/{run['id']}/attempts/{run['run_attempt']}/logs"
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(["gh", "api", "--allow-escape-sequences", path],
                                   env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        deadline, size = time.monotonic() + LOG_TIMEOUT, 0
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        raise ValueError("failed-step log download timed out")
                    chunk = os.read(process.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > LOG_ARCHIVE_LIMIT:
                        raise ValueError("failed-step log archive exceeds byte limit")
                    output.write(chunk)
            if process.wait(timeout=max(0.01, deadline - time.monotonic())) != 0:
                raise ValueError("failed-step log archive unavailable")
            # Check the classic ZIP directory count before ZipFile allocates
            # one object per entry. ZIP64/multipart logs are outside our bounds.
            output.seek(max(0, size - 65557))
            tail = output.read(65557)
            end = tail.rfind(b"PK\x05\x06")
            if end < 0 or len(tail) - end < 22:
                raise ValueError("failed-step log archive directory unavailable")
            disk, directory_disk, on_disk, count, directory_size, offset, comment = struct.unpack(
                "<4H2LH", tail[end + 4:end + 22])
            if (disk or directory_disk or on_disk != count or count >= 65535
                    or count > LOG_MEMBER_COUNT or len(tail) - end != 22 + comment
                    or offset + directory_size != size - len(tail) + end):
                raise ValueError("failed-step log archive exceeds member limit or invalid directory")
            # ZipFile walks directory bytes, not the EOCD count. Count the
            # actual fixed headers before it can allocate any ZipInfo objects.
            output.seek(offset)
            actual = 0
            while output.tell() < offset + directory_size:
                header = output.read(46)
                if len(header) != 46 or header[:4] != b"PK\x01\x02":
                    raise ValueError("failed-step log archive invalid directory")
                name, extra, note, start_disk = struct.unpack("<4H", header[28:36])
                actual += 1
                following = output.tell() + name + extra + note
                if (actual > count or actual > LOG_MEMBER_COUNT or start_disk
                        or following > offset + directory_size):
                    raise ValueError("failed-step log archive exceeds member limit or invalid directory")
                output.seek(following)
            if actual != count:
                raise ValueError("failed-step log archive member count inconsistent")
            output.seek(0)
            with zipfile.ZipFile(output) as archive:
                if len(archive.infolist()) > LOG_MEMBER_COUNT:
                    raise ValueError("failed-step log archive exceeds member limit")
                yield archive
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            process.stdout.close()


def log_job_name(name):
    # Provider convention also used by gh v2.99.0 logs.go: remove / and :,
    # truncate at 90 UTF-16 units, trim. Collisions are refused, never guessed.
    name = name.replace("/", "").replace(":", "")
    return name.encode("utf-16-le")[:180].decode("utf-16-le", errors="replace").strip()


def bounded_log_member(archive, entry):
    """Decode selected STORE/DEFLATE bytes without trusting declared expansion.

    ZipExtFile truncates output to the advertised file_size, and non-DEFLATE
    codecs can allocate the full expansion before doing so. Use its local-header
    validation, but decode the raw member with a bounded zlib output buffer.
    """
    if entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise ValueError("failed-step log compression unsupported")
    with archive.open(entry):  # validates local name, encryption and overlap
        pass
    source = archive.fp
    source.seek(entry.header_offset)
    header = source.read(30)
    if len(header) != 30 or header[:4] != b"PK\x03\x04":
        raise ValueError("failed-step log local header unavailable")
    flags, method = struct.unpack("<2H", header[6:10])
    if flags != entry.flag_bits or method != entry.compress_type:
        raise ValueError("failed-step log local header inconsistent")
    name, extra = struct.unpack("<2H", header[26:30])
    source.seek(name + extra, 1)
    decoder = zlib.decompressobj(-15) if method == zipfile.ZIP_DEFLATED else None
    remaining, data = entry.compress_size, bytearray()
    while remaining:
        chunk = source.read(min(65536, remaining))
        if not chunk:
            raise ValueError("failed-step log compressed member incomplete")
        remaining -= len(chunk)
        part = decoder.decompress(chunk, LOG_MEMBER_LIMIT + 1 - len(data)) if decoder else chunk
        data.extend(part)
        if len(data) > LOG_MEMBER_LIMIT or (decoder and decoder.unconsumed_tail):
            raise ValueError("failed-step log expansion exceeds byte limit")
        if decoder and decoder.unused_data:
            raise ValueError("failed-step log compressed member has trailing data")
    if decoder and not decoder.eof:
        raise ValueError("failed-step log compressed member incomplete")
    if len(data) != entry.file_size:
        raise ValueError("failed-step log member size inconsistent")
    if zlib.crc32(data) != entry.CRC:
        raise zipfile.BadZipFile("failed-step log member CRC mismatch")
    return bytes(data)


def original_failure_notes(archive, roots, jobs):
    """Read only unique pre-hook failed step files, retaining provider errors.

    Group headings contain shell commands, not reviewed step names, and REST
    timestamps have only second precision. Neither can safely split raw logs.
    """
    selected = []
    notes = {job["id"]: [] for job in roots}
    for job in roots:
        directory = log_job_name(job["name"])
        if not directory or sum(log_job_name(j["name"]) == directory for j in jobs) != 1:
            raise ValueError("failed-step log job directory ambiguous")
        steps = job["steps"]
        numbers = [step.get("number") for step in steps]
        if (not all(positive_id(number) for number in numbers)
                or numbers != sorted(set(numbers))):
            raise ValueError("failed-step log step numbers unavailable or ambiguous")
        hook = next(i for i, step in enumerate(steps) if step.get("name") == FAIL_FAST_STEP)
        for step in steps[:hook + 1]:
            is_failure = step.get("status") == "completed" and step.get("conclusion") == "failure"
            if not is_failure and step.get("name") != FAIL_FAST_STEP:
                continue
            pattern = rf"{re.escape(directory)}/{step['number']}_.*\.txt"
            matches = [entry for entry in archive.infolist() if re.fullmatch(pattern, entry.filename)]
            if len(matches) != 1 or matches[0].is_dir():
                raise ValueError("failed-step log member unavailable or ambiguous")
            selected.append((job["id"], is_failure, matches[0]))
    if (any(entry.file_size > LOG_MEMBER_LIMIT for _, _, entry in selected)
            or sum(entry.file_size for _, _, entry in selected) > LOG_SELECTED_LIMIT):
        raise ValueError("failed-step log expansion exceeds byte limit")
    for identity, is_failure, entry in selected:
        data = bounded_log_member(archive, entry)
        text = data.decode("utf-8-sig")  # strict; complete decode also checks the ZIP CRC
        if is_failure:
            errors = re.findall(r"^\d{4}-\d\d-\d\dT[^\s]+Z ##\[error\](.*)$", text, re.M)
            if not errors:
                raise ValueError("failed-step original error annotations unavailable")
            notes[identity].extend(dict(annotation_level="failure", message=message) for message in errors)
    return notes


def workflow_path(workflow):
    return workflow if workflow.startswith(".github/workflows/") else f".github/workflows/{workflow}"
def positive_id(value):
    return type(value) is int and value > 0
def valid_sha(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{40}", value) is not None


def producer_origin(run, repo, branch, workflow, sha=None):
    """Only complete, valid producer evidence can establish ineligibility."""
    if not isinstance(run, dict):
        return "unknown"
    for field in ("id", "workflow_id", "check_suite_id", "run_attempt"):
        if not positive_id(run.get(field)):
            return "unknown"
    for field in ("repository", "head_repository"):
        identity = run.get(field)
        if (not isinstance(identity, dict) or not positive_id(identity.get("id"))
                or not isinstance(identity.get("full_name"), str)
                or re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", identity["full_name"]) is None):
            return "unknown"
    event, tracked, path = run.get("event"), run.get("head_branch"), run.get("path")
    if (not isinstance(event, str) or re.fullmatch(r"[a-z][a-z0-9_]*", event) is None
            or not isinstance(tracked, str) or not tracked.strip()
            or not isinstance(path, str) or re.fullmatch(r"\.github/workflows/[^/]+\.ya?ml", path) is None
            or not valid_sha(run.get("head_sha"))):
        return "unknown"
    eligible = (
        event == "push" and tracked == branch and path == workflow_path(workflow)
        and run["repository"]["full_name"] == repo and run["head_repository"]["full_name"] == repo
        and run["repository"]["id"] == run["head_repository"]["id"]
        and (sha is None or run["head_sha"] == sha)
    )
    return "eligible" if eligible else "ineligible"


def full_push(run, repo, branch, workflow, sha=None):
    return producer_origin(run, repo, branch, workflow, sha) == "eligible"


def paged(path, key, reader=None, limit=None):
    """Require complete counted coverage; adapters may supply a counted reader."""
    reader = api if reader is None else reader
    page_size = JOB_PAGE_SIZE if key == "jobs" else PAGE_SIZE
    if limit is None:
        limit = JOB_PAGE_LIMIT if key == "jobs" else PAGE_LIMIT
    rows = []
    total = None
    identities = set()
    for page in range(1, limit + 1):
        body = reader(f"{path}{'&' if '?' in path else '?'}per_page={page_size}&page={page}")
        count = body.get("total_count") if isinstance(body, dict) else None
        batch = body.get(key) if isinstance(body, dict) else None
        if type(count) is not int or count < 0 or not isinstance(batch, list):
            raise ValueError(f"{key} history envelope unavailable")
        if total is None:
            total = count
        if count != total or len(batch) != min(page_size, max(0, total - len(rows))):
            raise ValueError(f"{key} history count/page inconsistent")
        for row in batch:
            if not isinstance(row, dict) or not positive_id(row.get("id")) or row["id"] in identities:
                raise ValueError(f"{key} history identity unavailable or repeated")
            identities.add(row["id"])
        rows.extend(batch)
        if len(rows) == total:
            return rows
    raise ValueError(f"{key} pagination exhausted")


def linked_check_id(job, repo):
    """Extract the check identity from a strict provider URL, never the job id."""
    url = job.get("check_run_url")
    if not isinstance(url, str):
        return None
    match = re.fullmatch(
        rf"https://api\.github\.com/repos/{re.escape(repo)}/check-runs/([1-9][0-9]*)", url,
    )
    return int(match[1]) if match else None


def failure_before_cancel(job):
    """The successful opt-in hook and an earlier failure, never the hook itself.

    GitHub force-cancel changes a failing job's conclusion to cancelled, but
    preserves the earlier step's failure (cloud run 42287638550, 2026-11-06).
    The fixed hook name declares required work in the reviewed main workflow.
    """
    if job.get("status") != "completed" or job.get("conclusion") != "cancelled":
        return False
    steps = job.get("steps")
    if not isinstance(steps, list) or not all(isinstance(step, dict) for step in steps):
        return False
    hooks = [i for i, step in enumerate(steps) if step.get("name") == FAIL_FAST_STEP]
    if len(hooks) != 1:
        return False
    index = hooks[0]
    if steps[index].get("status") != "completed" or steps[index].get("conclusion") != "success":
        return False
    return any(step.get("status") == "completed" and step.get("conclusion") == "failure"
               for step in steps[:index])


def authenticated_job(run, job, repo):
    """Bind a jobs-API row to this attempt's GitHub Actions check producer."""
    if not isinstance(run, dict) or not isinstance(job, dict):
        return False
    if not all(positive_id(run.get(field)) for field in ("id", "run_attempt", "check_suite_id")):
        return False
    name = job.get("name")
    check_id = linked_check_id(job, repo)
    if (not isinstance(name, str) or not name.strip()
            or not all(positive_id(job.get(field)) for field in ("id", "run_id", "run_attempt"))
            or check_id is None
            or job.get("run_id") != run["id"] or job.get("run_attempt") != run.get("run_attempt")
            or not positive_id(run.get("run_attempt")) or job.get("head_sha") != run["head_sha"]):
        return False
    check = api(f"repos/{repo}/check-runs/{check_id}")
    if not isinstance(check, dict):
        return False
    app, suite = check.get("app"), check.get("check_suite")
    if (not isinstance(app, dict) or not isinstance(suite, dict)
            or not positive_id(check.get("id")) or not positive_id(app.get("id"))
            or not positive_id(suite.get("id"))):
        return False
    return (check["id"] == check_id and app["id"] == ACTIONS_APP_ID
            and app.get("slug") == "github-actions"
            and check.get("head_sha") == run["head_sha"] and check.get("name") == name
            and suite["id"] == run["check_suite_id"]
            and check.get("details_url") == f"https://github.com/{repo}/actions/runs/{run['id']}/job/{job['id']}"
            and check.get("status") == job.get("status")
            and check.get("conclusion") == job.get("conclusion"))


def checked_verdict(run, repo, branch, workflow, name="verified"):
    """Authenticate the aggregate. A pre-cancellation failure can only prove failure."""
    origin = producer_origin(run, repo, branch, workflow)
    if origin != "eligible":
        return origin
    jobs = paged(f"repos/{repo}/actions/runs/{run['id']}/jobs?filter=latest", "jobs")
    aggregates = [job for job in jobs if job.get("name") == name]
    verdict = "unknown"
    if len(aggregates) > 1:
        return "unknown"
    if len(aggregates) == 1:
        job = aggregates[0]
        if not authenticated_job(run, job, repo):
            return "unknown"
        verdict = (job.get("conclusion") or "unknown") if job.get("status") == "completed" else "pending"
        # Optional work may be cancelled after verified succeeded. Preserve that
        # authenticated aggregate and every existing non-cancellation verdict.
        if verdict not in ("cancelled", "skipped", "pending"):
            return verdict
    if run.get("status") == "completed" and run.get("conclusion") == "cancelled":
        marked = [job for job in jobs if failure_before_cancel(job)]
        if marked:
            return "failure" if all(authenticated_job(run, job, repo) for job in marked) else "unknown"
        return "cancelled"
    return verdict


def branch_history(repo, branch, workflow, reader=None):
    """Read all retained runs, then filter. GitHub truncates filtered lists at 1,000
    despite a larger total_count. Preserve unplaceable rows for origin checks."""
    rows = paged(f"repos/{repo}/actions/workflows/{workflow.rsplit('/', 1)[-1]}/runs",
                 "workflow_runs", reader, RUN_PAGE_LIMIT)
    return [row for row in rows if not (
        isinstance(row, dict) and isinstance(row.get("event"), str) and isinstance(row.get("head_branch"), str)
        and (row["event"] != "push" or row["head_branch"] != branch))]


def push_runs(repo, branch, workflow, sha=None):
    # No whole-run status filter: a failed optional publish is not a failed
    # verified proof, and a newer genuine failure must not be hidden.
    if sha:
        query = urlencode({"event": "push", "branch": branch, "head_sha": sha})
        rows = paged(f"repos/{repo}/actions/workflows/{workflow.rsplit('/', 1)[-1]}/runs?{query}",
                     "workflow_runs")
    else:
        rows = branch_history(repo, branch, workflow)
    candidates = []
    for row in rows:
        origin = producer_origin(row, repo, branch, workflow, sha)
        if origin == "ineligible":
            continue
        # Missing origin evidence must not erase the newest possible producer
        # and expose an older passing/failing run. Unorderable history is an
        # unavailable proof set, not an empty one.
        if (not isinstance(row, dict) or not positive_id(row.get("id"))
                or not positive_id(row.get("run_attempt")) or not valid_sha(row.get("head_sha"))
                or (sha is not None and row["head_sha"] != sha)):
            raise ValueError("workflow history identity unavailable")
        candidates.append(row)
    return candidates


def latest_run(rows, sha):
    candidates = [row for row in rows if row.get("head_sha") == sha]
    return max(candidates, key=lambda r: (r["id"], r.get("run_attempt", 0)), default=None)


def sha_verdict(repo, branch, workflow, sha, name="verified"):
    run = latest_run(push_runs(repo, branch, workflow, sha), sha)
    return checked_verdict(run, repo, branch, workflow, name) if run else "unknown"


def local_ancestors(head):
    ancestors = subprocess.run(["git", "rev-list", "--first-parent", f"--max-count={WALK_LIMIT}",
                                f"{head}^"], capture_output=True, text=True, check=False)
    return [] if ancestors.returncode else ancestors.stdout.split()


def remote_ancestors(repo, sha):
    """Walk immutable first-parent links. List order may interleave merged branches."""
    page, seen = {}, set()
    for depth in range(REMOTE_WALK_LIMIT):
        if not valid_sha(sha):
            raise ValueError("invalid remote head")
        seen.add(sha)
        if sha not in page:
            # Keep short walks cheap. Resume at the missing link on a merge-heavy page.
            size = min(8 if depth == 0 else PAGE_SIZE, REMOTE_WALK_LIMIT - depth)
            rows = api(f"repos/{repo}/commits?sha={sha}&per_page={size}")
            if not isinstance(rows, list) or not 1 <= len(rows) <= size:
                raise ValueError("invalid remote commit page")
            page = {}
            for row in rows:
                key = row.get("sha") if isinstance(row, dict) else None
                if not valid_sha(key) or key in page:
                    raise ValueError("invalid or duplicate remote commit")
                page[key] = row.get("parents")
        parents = page.get(sha)
        if not isinstance(parents, list):
            raise ValueError("missing remote parent list")
        if not parents:
            return
        sha = parents[0].get("sha") if isinstance(parents[0], dict) else None
        if not valid_sha(sha) or sha in seen:
            raise ValueError("invalid or cyclic remote first parent")
        yield sha


def has_successful_check(repo, sha, name):
    """Read all matches because a later check can belong to a different attempt or workflow."""
    query = urlencode({"check_name": name, "app_id": ACTIONS_APP_ID, "filter": "all"})
    checks = paged(f"repos/{repo}/commits/{sha}/check-runs?{query}", "check_runs")
    return any(
        check.get("head_sha") == sha and check.get("name") == name
        and check.get("status") == "completed" and check.get("conclusion") == "success"
        and isinstance(app := check.get("app"), dict)
        and app.get("id") == ACTIONS_APP_ID and app.get("slug") == "github-actions"
        for check in checks
    )


def last_verified(repo, branch, workflow, head="HEAD", name="verified", remote=False):
    """Select the newest first-parent ancestor with an authenticated successful aggregate."""
    ancestors = iter(remote_ancestors(repo, head) if remote else local_ancestors(head))
    # First 3 serially (minimal short-range reads); remaining in parallel waves of 16.
    for _ in range(3):
        if (sha := next(ancestors, None)) is None:
            return ""
        if has_successful_check(repo, sha, name) and sha_verdict(repo, branch, workflow, sha, name) == "success":
            return sha
    with ThreadPoolExecutor(max_workers=16) as pool:
        while batch := list(islice(ancestors, 16)):
            futs = [pool.submit(has_successful_check, repo, s, name) for s in batch]
            for i, (sha, fut) in enumerate(zip(batch, futs)):
                if fut.result() and sha_verdict(repo, branch, workflow, sha, name) == "success":
                    for p in futs[i + 1:]: p.cancel()
                    return sha
    return ""


PENDING_STATUSES = ("queued", "in_progress", "waiting", "pending", "requested")


def failed_jobs(repo, identity, branch="main", workflow="verify.yml", with_annotations=False):
    """Require complete, valid job evidence. Ignore pending jobs only if the run
    itself has completed, since non-lane jobs can outlive the verdict."""
    if not isinstance(identity, str) or re.fullmatch(r"[1-9][0-9]*", identity) is None:
        raise ValueError("invalid workflow run identity")
    jobs = paged(f"repos/{repo}/actions/runs/{identity}/jobs?filter=latest", "jobs")
    failed, pending, roots = [], [], []
    run = None
    for job in jobs:
        name = job.get("name")
        if (not isinstance(name, str) or not name.strip()
                or type(job.get("run_id")) is not int or job["run_id"] != int(identity)):
            raise ValueError("previous-run lane evidence unavailable or invalid")
        if job.get("status") in PENDING_STATUSES:
            pending.append(name)
            continue
        if (job.get("status") != "completed"
                or job.get("conclusion") not in
                ("success", "failure", "timed_out", "cancelled", "skipped", "neutral",
                 "action_required", "startup_failure", "stale")):
            raise ValueError("previous-run lane evidence unavailable or invalid")
        if failure_before_cancel(job):
            run = api(f"repos/{repo}/actions/runs/{identity}")
            if (not isinstance(run, dict) or run.get("id") != int(identity)
                    or run.get("status") != "completed" or run.get("conclusion") != "cancelled"
                    or producer_origin(run, repo, branch, workflow) != "eligible"
                    or not authenticated_job(run, job, repo)):
                raise ValueError("self-cancelled failure evidence unavailable or unauthenticated")
            # Normalize only this proven failing job; hook/cleanup never supply a failing unit.
            roots.append(job)
            index = next(i for i, step in enumerate(job["steps"]) if step.get("name") == FAIL_FAST_STEP)
            job = dict(job, conclusion="failure", steps=job["steps"][:index])
        if job["conclusion"] in ("failure", "timed_out"):
            # Only a joined name must survive comma joining; write ',' in failing lanes as ';'.
            if re.search(r"[\x00-\x1f\x7f]", name):
                raise ValueError(f"failed lane name has a control character: {name!r}")
            failed.append(job)
    if pending:
        run = api(f"repos/{repo}/actions/runs/{identity}")
        if (not isinstance(run, dict) or run.get("id") != int(identity)
                or run.get("status") != "completed"):
            raise ValueError("previous-run lane evidence incomplete: the run is still active")
    if with_annotations:
        failed = [dict(job) for job in failed]
        recovered = {}
        if roots:
            with attempt_logs(repo, run) as archive:
                recovered = original_failure_notes(archive, roots, jobs)
        for job in failed:
            if job["id"] in recovered:
                job["annotations"] = recovered[job["id"]]
            else:
                check_id = linked_check_id(job, repo)
                if check_id is None:
                    raise ValueError("previous-run lane evidence unavailable or invalid")
                job["annotations"] = check_annotations(repo, check_id)
    return failed


def lane_of(job):
    return job["name"].replace(",", ";")


def failed_lanes(repo, identity, branch="main", workflow="verify.yml"):
    """Failing lanes of a completed run, comma-separated (see failed_jobs)."""
    return ",".join(lane_of(job) for job in failed_jobs(repo, identity, branch, workflow))


# Values that change from run to run inside an otherwise identical message: a
# timestamp, a runner or pod name's hash, a commit, a duration.
VOLATILE = [
    (re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?\b"), "<time>"),
    (re.compile(r"\b(?=[0-9a-f]*[0-9])(?=[0-9a-f]*[a-f])[0-9a-f]{8,}\b"), "<hex>"),
    (re.compile(r"\b\d+\.\d+\s*(?:ms|s|m|h|sec|seconds?|minutes?)?\b"), "<n>"),
]
FAILED_STEP = ("failure", "timed_out", "cancelled")
SIGNATURE_LIMIT = 300


def assertion(message):
    text = " ".join(str(message).split())
    for pattern, token in VOLATILE:
        text = pattern.sub(token, text)
    return text


def lane_signature(job, annotations):
    """What failed in a job: its conclusion, its failed steps, and its error lines.

    The failed steps come from the job (`steps[].conclusion`), the error lines
    from the job's own failure annotations (every `##[error]` line, including
    the runner's "Process completed with exit code N."). Two runs failed the
    same way only when all three match, so one job failing at two different
    steps, or at one step with two different errors, is two different units.
    """
    steps = job.get("steps")
    if not isinstance(steps, list) or not all(isinstance(step, dict) for step in steps):
        raise ValueError(f"failed job {job.get('name')!r} has no step list")
    failed = [" ".join(str(step.get("name") or "").split()) for step in steps
              if step.get("conclusion") in FAILED_STEP]
    errors = sorted({assertion(note["message"]) for note in annotations
                     if note.get("annotation_level") == "failure"})
    text = (f"{job['conclusion']} at {' + '.join(failed) or 'no failed step'}: "
            + (" | ".join(errors) or "no error line"))
    return re.sub(r"[\x00-\x1f\x7f]", " ", text)[:SIGNATURE_LIMIT]


def check_annotations(repo, check_id):
    """Every annotation of one check run; an incomplete read is an error."""
    notes = []
    for page in range(1, PAGE_LIMIT + 1):
        batch = api(f"repos/{repo}/check-runs/{check_id}/annotations?per_page=100&page={page}")
        if not isinstance(batch, list) or not all(
                isinstance(note, dict) and isinstance(note.get("message"), str)
                and isinstance(note.get("annotation_level"), str) for note in batch):
            raise ValueError("failed-job annotations unavailable or invalid")
        notes.extend(batch)
        if len(batch) < 100:
            return notes
    raise ValueError("failed-job annotations pagination exhausted")


def failed_units(repo, identity, branch="main", workflow="verify.yml"):
    """`lane<TAB>signature` per failing job of a completed run (see lane_signature).

    The check run is the one the job links to; its annotations are read through
    a locally built path. An unreadable job, link or annotation list is an
    error: the caller escalates, it never compares a partial signature.
    """
    rows = []
    for job in failed_jobs(repo, identity, branch, workflow, with_annotations=True):
        rows.append(f"{lane_of(job)}\t{lane_signature(job, job['annotations'])}")
    return "\n".join(rows)


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "check-id":
        check_id = linked_check_id(json.load(sys.stdin), sys.argv[2])
        if check_id is None:
            raise ValueError("invalid job check_run_url")
        print(check_id)
        return
    command, repo, branch, workflow, identity, *rest = sys.argv[1:]
    name = rest[0] if rest else "verified"
    if command == "history":
        # Complete history required; exhausted bounds fail closed.
        rows = branch_history(repo, branch, workflow)
        print(json.dumps({"total_count": len(rows), "workflow_runs": rows}))
    elif command == "failed-jobs":
        print(json.dumps(failed_jobs(repo, identity, branch, workflow)))
    elif command == "failed-evidence":
        jobs = failed_jobs(repo, identity, branch, workflow, with_annotations=True)
        print(json.dumps({"jobs": [dict(job, annotations=[note["message"] for note in job["annotations"]])
                                  for job in jobs]}))
    elif command == "failed-lanes":
        print(failed_lanes(repo, identity, branch, workflow))
    elif command == "failed-units":
        print(failed_units(repo, identity, branch, workflow))
    elif command == "base":
        print(last_verified(repo, branch, workflow, identity, name))
    elif command == "remote-base":
        print(last_verified(repo, branch, workflow, identity, name, remote=True))
    elif command == "sha":
        print(sha_verdict(repo, branch, workflow, identity, name))
    elif command == "run":
        run = api(f"repos/{repo}/actions/runs/{identity}")
        print(checked_verdict(run, repo, branch, workflow, name))
    else:
        raise ValueError("unknown proof selection command")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"post-main proof unavailable: {error}", file=sys.stderr)
        sys.exit(1)
