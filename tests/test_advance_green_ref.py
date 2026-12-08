import importlib.util
from io import BytesIO
import json
from pathlib import Path
import subprocess
from urllib.error import HTTPError

import pytest

spec = importlib.util.spec_from_file_location(
    "advance_green_ref",
    Path(__file__).resolve().parents[1] / ".github/actions/ci-ok/advance_green_ref.py",
)
emitter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(emitter)


@pytest.fixture
def repository(tmp_path):
    def git(*args, check=True):
        return subprocess.run(["git", *args], cwd=tmp_path, check=check,
                              capture_output=True, text=True)

    git("init", "-q")
    git("config", "user.name", "CI")
    git("config", "user.email", "ci@example.com")
    graph = []
    for i in range(3):
        git("commit", "-qm", str(i), "--allow-empty")
        graph.append(git("rev-parse", "HEAD").stdout.strip())

    def sha():
        result = git("rev-parse", "--verify", emitter.REF, check=False)
        return result.stdout.strip() if result.returncode == 0 else None

    def request(method, path, body=None):
        old = sha()
        if path.startswith("compare/"):
            base, head = path.split("/", 1)[1].split("?", 1)[0].split("...")
            ancestor = git("merge-base", "--is-ancestor", base, head, check=False).returncode == 0
            return 200, {"status": "ahead" if ancestor else "diverged"}
        if method == "GET":
            assert path == f"git/{emitter.REF}"
            return (200, {"object": {"sha": old}}) if old else (404, {})
        new = body["sha"]
        if method == "POST":
            assert path == "git/refs" and body["ref"] == emitter.REF
            result = git("update-ref", emitter.REF, new, "0" * 40, check=False)
            return (201 if result.returncode == 0 else 422), {}
        assert method == "PATCH" and path == f"git/{emitter.REF}" and body["force"] is False
        if not old or git("merge-base", "--is-ancestor", old, new, check=False).returncode:
            return 422, {}
        result = git("update-ref", emitter.REF, new, old, check=False)
        return (200 if result.returncode == 0 else 409), {}

    return graph, sha, request


def test_create_then_fast_forward(repository):
    (first, second, _), sha, request = repository
    emitter.advance(first, request)
    assert sha() == first
    emitter.advance(second, request)
    assert sha() == second


def test_older_run_cannot_move_ref_backward(repository):
    (first, second, _), sha, request = repository
    emitter.advance(second, request)
    emitter.advance(first, request)
    assert sha() == second


def test_forbidden_create_exits_nonzero_with_safe_github_details(monkeypatch, capsys):
    token = "fixture-token-never-log"
    doc = "https://docs.github.com/rest/git/refs#create-a-reference"
    responses = iter([
        ("GET", 404, {"message": "Not Found"}),
        ("POST", 403, {"message": f"Resource not accessible by integration {token}\n"
                                    "::warning::not a command " + "x" * 600,
                       "documentation_url": doc, "ignored": "not for logs"}),
    ])

    class Opener:
        def open(self, request, timeout):
            method, status, payload = next(responses)
            assert request.method == method
            raise HTTPError(request.full_url, status, "fixture", {},
                            BytesIO(json.dumps(payload).encode()))

    for key, value in {
        "GITHUB_EVENT_NAME": "push", "GITHUB_REF": "refs/heads/main", "GITHUB_SHA": "a" * 40,
        "GITHUB_API_URL": "https://api.github.com", "GITHUB_REPOSITORY": "example/repo",
        "GREEN_REF_TOKEN": token,
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(emitter, "build_opener", lambda handler: Opener())
    with pytest.raises(SystemExit) as exc:
        emitter.main()
    error = str(exc.value.code)  # sys.exit(string) prints this to stderr and exits 1.
    assert "GitHub HTTP 403 from POST git/refs" in error
    assert "Resource not accessible by integration [redacted]" in error
    assert doc in error
    assert token not in error and "not for logs" not in error
    assert "\n" not in error and r"\n::warning::" in error
    assert "x" * 513 not in error
    assert not capsys.readouterr().out


def test_persistent_rejection_without_a_newer_ref_fails(repository):
    (first, second, _), sha, request = repository
    emitter.advance(first, request)

    def rejected(method, path, body=None):
        if method == "PATCH":
            return 422, {"message": "Validation Failed"}
        return request(method, path, body)

    with pytest.raises(RuntimeError, match="HTTP 422.*Validation Failed"):
        emitter.advance(second, rejected)
    assert sha() == first


def test_retries_after_concurrent_creation(repository):
    (first, second, _), sha, request = repository

    def race(method, path, body=None):
        if method == "POST":
            assert request("POST", "git/refs", {"ref": emitter.REF, "sha": first})[0] == 201
        return request(method, path, body)

    emitter.advance(second, race)
    assert sha() == second


def test_concurrent_newer_update_wins(repository):
    (first, second, third), sha, request = repository
    emitter.advance(first, request)

    def race(method, path, body=None):
        if method == "PATCH" and sha() == first:
            emitter.advance(third, request)
        return request(method, path, body)

    emitter.advance(second, race)
    assert sha() == third


def test_same_sha_needs_no_write(repository):
    (first, _, _), _, request = repository
    emitter.advance(first, request)

    def get_only(method, path):
        assert method == "GET"
        return request(method, path)

    emitter.advance(first, get_only)
