"""Real Git histories with a local Actions API for ci-range entrypoint tests."""
import json
import os
import pathlib
import subprocess
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]

FAKE_GH = r"""#!/usr/bin/env python3
import json, os, re, sys
path = sys.argv[2]
with open(os.environ["GH_LOG"], "a") as log:
    print(path, file=log)
verified = os.environ["GH_VERIFIED"]
aggregate = os.environ.get("GH_AGGREGATE", "verified")
result = os.environ.get("GH_RESULT", "success")
if verified == "unavailable":
    print("HTTP/2.0 502 Bad Gateway\nRetry-After: 0\n")
    sys.exit(1)
identity = dict(id=7, full_name="o/r")
run = dict(id=5, workflow_id=6, check_suite_id=8, run_attempt=1, repository=identity, head_repository=identity,
           event="push", head_branch="main", path=".github/workflows/ci.yml", head_sha=verified)
job = dict(id=9, run_id=5, run_attempt=1, head_sha=verified, name=aggregate, status="completed", conclusion=result,
           check_run_url="https://api.github.com/repos/o/r/check-runs/77")
if "/check-runs?" in path:
    sha = path.split("/commits/", 1)[1].split("/", 1)[0]
    checks = [dict(id=77, app=dict(id=15368, slug="github-actions"), head_sha=sha,
                   name=aggregate, status="completed", conclusion=result)] if sha == verified else []
    body = dict(total_count=len(checks), check_runs=checks)
elif "/jobs?" in path:
    body = dict(total_count=1, jobs=[job])
elif "/check-runs/" in path:
    body = dict(id=77, app=dict(id=15368, slug="github-actions"), head_sha=verified, name=aggregate,
                check_suite=dict(id=int(os.environ.get("GH_SUITE", "8"))), details_url="https://github.com/o/r/actions/runs/5/job/9",
                status="completed", conclusion=result)
else:
    sha = re.search(r"head_sha=([0-9a-f]{40})", path)[1]
    rows = [run] if sha == verified else []
    body = dict(total_count=len(rows), workflow_runs=rows)
print("HTTP/2.0 200 OK\n")
print(json.dumps(body))
"""


class RangeFixture:
    def run_in_repo(self, event: str, payload_for, verified=None, lanes="lint:\ntest: src/*\ne2e: web/*",
                    global_patterns=None, changes=("src/lib.rs",), replaced_push=False,
                    ancestor=None, gap=0) -> tuple[dict[str, str], str]:
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as tools:
            git = lambda *a: subprocess.run(["git", "-C", tmp, *a], check=True, capture_output=True, text=True).stdout.strip()
            git("init", "-q", "-b", "main")
            git("config", "user.email", "t@example.com")
            git("config", "user.name", "t")
            pathlib.Path(tmp, "README.md").write_text("x")
            git("add", "-A")
            git("commit", "-q", "-m", "base")
            base = git("rev-parse", "HEAD")
            for change in changes:
                path = pathlib.Path(tmp, change)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("y")
            git("add", "-A")
            git("commit", "-q", "-m", "change")
            if replaced_push:
                pathlib.Path(tmp, "README.md").write_text("newest")
                git("commit", "-qam", "replace a pending push")
            if gap:
                tree = git("rev-parse", "HEAD^{tree}")
                tip = git("rev-parse", "HEAD")
                for _ in range(gap):
                    tip = git("commit-tree", tree, "-p", tip, "-m", "queued push")
                git("update-ref", "HEAD", tip)
            revisions = {"base": base, "head": git("rev-parse", "HEAD")}
            if ancestor == "side":
                git("switch", "-qc", "side", base)
                git("commit", "-qm", "side commit", "--allow-empty")
                revisions["side"] = git("rev-parse", "HEAD")
                git("switch", "-q", "main")
                git("merge", "-q", "--no-ff", "side", "-m", "merge")
            event_path = pathlib.Path(tmp, "..", f"event-{os.getpid()}.json").resolve()
            event_path.write_text(json.dumps(payload_for(base)))
            out = pathlib.Path(tmp, "..", f"out-{os.getpid()}").resolve()
            env = dict(os.environ, LANES=lanes, GITHUB_EVENT_NAME=event,
                       GITHUB_EVENT_PATH=str(event_path), GITHUB_OUTPUT=str(out), GITHUB_REPOSITORY="o/r",
                       GITHUB_WORKFLOW_REF="o/r/.github/workflows/ci.yml@refs/heads/main", TOKEN="x")
            log = pathlib.Path(tools, "api.log")
            env["GH_LOG"] = str(log)
            env["RANGE_ANCESTOR"] = revisions.get(ancestor, ancestor or "")
            env.pop("GITHUB_STEP_SUMMARY", None)
            env.pop("GLOBAL_PATTERNS", None)
            if global_patterns is not None:
                env["GLOBAL_PATTERNS"] = global_patterns
            if verified is not None:
                gh = pathlib.Path(tools, "gh")
                gh.write_text(FAKE_GH)
                gh.chmod(0o755)
                env["GH_VERIFIED"] = revisions.get(verified, verified)
                env["PATH"] = f"{tools}{os.pathsep}{env['PATH']}"
            try:
                done = subprocess.run(["python3", str(ROOT / ".github/actions/ci-range/ci_range.py")], cwd=tmp, env=env,
                                      check=True, capture_output=True, text=True)
                self.log = done.stdout
                self.reads = log.read_text().splitlines() if log.exists() else []
                return dict(line.split("=", 1) for line in out.read_text().splitlines()), base
            finally:
                event_path.unlink(missing_ok=True)
                out.unlink(missing_ok=True)
