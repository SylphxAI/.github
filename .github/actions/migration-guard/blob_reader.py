"""Memoized persistent `git cat-file --batch` blob reader for migration-guard."""
from __future__ import annotations

import atexit
from pathlib import Path
import re
import subprocess

_OID_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_MAX_PROCS = 4
_MAX_CACHE = 8192
_PROCS: dict[str, subprocess.Popen[bytes]] = {}
_CACHE: dict[tuple[str, str], bytes] = {}


def _close_proc(key: str) -> None:
    proc = _PROCS.pop(key, None)
    if proc is None:
        return
    try:
        if proc.stdin is not None:
            proc.stdin.close()
    except OSError:  # Best-effort pipe close during teardown or broken-pipe recovery.
        pass
    try:
        if proc.stdout is not None:
            proc.stdout.close()
    except OSError:  # Best-effort pipe close during teardown or broken-pipe recovery.
        pass
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def _close_all() -> None:
    for key in list(_PROCS):
        _close_proc(key)


atexit.register(_close_all)


def read_bytes(root: Path, oid: str) -> bytes:
    """Return exact raw Git blob bytes for `oid`, caching immutable objects."""
    if not _OID_RE.fullmatch(oid):
        return subprocess.run(
            ["git", "-C", str(root), "cat-file", "blob", oid],
            capture_output=True,
            check=True,
        ).stdout
    key = str(root.resolve())
    ckey = (key, oid)
    cached = _CACHE.get(ckey)
    if cached is not None:
        return cached
    proc = _PROCS.get(key)
    if proc is None or proc.poll() is not None:
        _close_proc(key)
        while len(_PROCS) >= _MAX_PROCS:
            _close_proc(next(iter(_PROCS)))
        proc = subprocess.Popen(
            ["git", "-C", key, "cat-file", "--batch"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        _PROCS[key] = proc
    try:
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write((oid + "\n").encode("ascii"))
        proc.stdin.flush()
        header = proc.stdout.readline().decode("ascii", errors="strict").strip()
        parts = header.split()
        if len(parts) < 3 or parts[1] != "blob":
            raise subprocess.CalledProcessError(1, ["git", "cat-file", "blob", oid])
        size = int(parts[2])
        data = proc.stdout.read(size)
        newline = proc.stdout.read(1)
        if len(data) != size or newline != b"\n":
            raise RuntimeError(f"truncated cat-file --batch reply for {oid}")
    except subprocess.CalledProcessError:
        raise
    except Exception:
        _close_proc(key)
        raise
    if len(_CACHE) >= _MAX_CACHE:
        _CACHE.clear()
    _CACHE[ckey] = data
    return data
