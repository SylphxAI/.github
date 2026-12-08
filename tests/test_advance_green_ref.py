import importlib.util
from pathlib import Path
import subprocess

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
        if method == "GET":
            assert path == emitter.REF
            return (200, {"object": {"sha": old}}) if old else (404, {})
        new = body["sha"]
        if method == "POST":
            assert path == "refs" and body["ref"] == emitter.REF
            result = git("update-ref", emitter.REF, new, "0" * 40, check=False)
            return (201 if result.returncode == 0 else 422), {}
        assert method == "PATCH" and path == emitter.REF and body["force"] is False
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


def test_read_only_token_is_a_notice(repository, capsys):
    (first, _, _), sha, request = repository

    def read_only(method, path, body=None):
        return request(method, path) if method == "GET" else (403, {})

    emitter.advance(first, read_only)
    assert sha() is None
    assert "::notice::" in (log := capsys.readouterr().out)
    assert "contents: write" in log


def test_retries_after_concurrent_creation(repository):
    (first, second, _), sha, request = repository

    def race(method, path, body=None):
        if method == "POST":
            assert request("POST", "refs", {"ref": emitter.REF, "sha": first})[0] == 201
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
