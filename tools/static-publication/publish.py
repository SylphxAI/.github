#!/usr/bin/env python3
"""Publish an already-proven static release on a mounted filesystem.

The authenticated deployment adapter supplies the expected package/proof hashes.
This mechanism neither grants workload authority nor accepts a caller's bare
`passed` flag as proof. Product manifests and load semantics stay with callers.
"""

from contextlib import nullcontext
from pathlib import Path
import base64
import json
import re
import sys

_MODULE_DIR = str(Path(__file__).resolve().parent)
if _MODULE_DIR not in sys.path:
    sys.path.insert(0, _MODULE_DIR)

from publish_storage import (  # noqa: E402
    Refused,
    Storage,
    _NoRedirect,
    canonical,
    digest,
    durable_write,
    install_directory,
    public_directories,
    relative,
    sync_dir,
    transaction,
    validate_package,
    within,
)

def publish(package, root, state_root, expected_package_sha, required_proofs, verify_candidate, verify_serving,
            checkpoint=lambda _: None, verify_rollback=None):
    """Callbacks raise on failed HTTP/load proof. Retrying reconciles journal + pointer.

    Filesystem publication requires a durable state root outside the served
    files. Storage publication uses private bucket receipts and no state root.
    A failure after pointer activation restores only that exact pointer. A newer
    publication wins; this attempt cannot roll it back.
    """
    package = Path(package).resolve()
    release, pointer_bytes = validate_package(package, expected_package_sha, required_proofs)
    if isinstance(root, Storage):
        prepare = lambda: root.install(package, release)
    else:
        root = Path(root).resolve()
        prepare = lambda: install_directory(package, root, release)
    return _publish_pointer(root, state_root, release, pointer_bytes, expected_package_sha,
                            verify_candidate, verify_serving, checkpoint, verify_rollback, prepare=prepare)

def publish_pointer(root, state_root, change, expected_change_sha, pointer_bytes, verify_candidate,
                    verify_serving, *, verify_rollback, verify_local, checkpoint=lambda _: None):
    """Apply a pointer-only change admitted by the authenticated deployment adapter.

    ``change`` identifies the target, parent, replacement and source. The adapter
    must admit its policy before calling. No artifact directory is read or written.
    ``verify_local`` runs inside the pointer lock immediately before replacement
    and acceptance; use it only for fast local preconditions, not network reads.
    """
    if (set(change) - {"protectedPointers", "parentVersion"} != {"targetPointer", "parentPointerSha256", "pointerSha256", "source"}
            or not re.fullmatch(r"[a-f0-9]{64}", change["parentPointerSha256"])
            or digest(canonical(change)) != expected_change_sha
            or digest(pointer_bytes) != change["pointerSha256"]):
        raise Refused("Pointer-only change differs from its sealed identity")
    return _publish_pointer(root, state_root, change, pointer_bytes, expected_change_sha,
                            verify_candidate, verify_serving, checkpoint, verify_rollback,
                            verify_local=verify_local)

class _BucketJournal:
    """Version-fenced private receipt and exact parent bytes in one object."""

    def __init__(self, storage, name, package):
        self.storage = storage
        self.key = storage._key(".publication/" + digest(name.encode()) + "/" + package + ".json")
        self.version = "0"

    def load(self, initial=False):
        result = self.storage._read(self.key)
        if result is None:
            if self.version != "0":
                raise Refused("Private publication journal disappeared")
            return None
        data, record = result
        if record.get("visibility") != "private":
            raise Refused("Publication journal must stay private")
        version = record["version"]
        if not initial and version != self.version:
            raise Refused("Another runner advanced this attempt; resume from its receipt")
        self.version = version
        return json.loads(data)

    def save(self, journal):
        data = canonical(journal)
        effect = digest(canonical([self.key, self.version, digest(data)]))
        record = self.storage._write(self.key, data, self.version, effect)
        if record.get("visibility") != "private":
            raise Refused("Publication journal must stay private")
        self.version = record["version"]

_TERMINAL = frozenset({"ACCEPTED", "ROLLED_BACK", "SUPERSEDED", "REFUSED"})

def _attempt(storage, name, package):
    if not isinstance(package, str) or not re.fullmatch(r"[a-f0-9]{64}", package):
        raise Refused("Publication journal requires an exact SHA-256 identity")
    if relative(name).parts[0] == ".publication":
        raise Refused("Publication state namespace is reserved")
    return _BucketJournal(storage, name, package)

def read_publication_journal(storage, target, attempt_sha256, *, parent_sha256,
                             pointer_sha256, require_accepted=True):
    """Authenticated readback for a later phase; never reads a public locator."""
    journal = _attempt(storage, target, attempt_sha256).load(initial=True)
    if (journal is None or journal.get("targetPointer") != target
            or journal.get("packageSha256") != attempt_sha256
            or journal.get("pointerSha256") != pointer_sha256
            or (require_accepted and (journal.get("state") != "ACCEPTED"
                                     or not journal.get("installedVersion")))):
        raise Refused("Missing exact publication receipt for this phase")
    parent = _journal_parent(journal)
    if digest(parent) != parent_sha256:
        raise Refused("Publication receipt captured another parent")
    return _public_receipt(journal), parent

def _journal_parent(journal):
    return base64.b64decode(journal["parentBytes"], validate=True)

def _public_receipt(journal):
    return {key: value for key, value in journal.items() if key != "parentBytes"}

def _claim_scope(storage, name, package, receipt):
    key = storage._key(".publication/fence-v1.json")
    claim = {"target": name, "attempt": package}
    held = storage._read(key)
    expected = "0"
    if held is not None:
        raw, record = held
        if record.get("visibility") != "private":
            raise Refused("Publication fence must stay private")
        owner = json.loads(raw)
        if owner == claim:
            receipt.load()
            return
        previous = _attempt(storage, owner["target"], owner["attempt"]).load(initial=True)
        if (previous is None or previous.get("targetPointer") != owner["target"]
                or previous.get("packageSha256") != owner["attempt"]
                or previous.get("state") not in _TERMINAL):
            raise Refused("Another publication owns this scope; resume its exact attempt first")
        expected = record["version"]
    current = receipt.load()
    if current is None or current.get("state") in _TERMINAL:
        raise Refused("Only an unfinished attempt may acquire the publication fence")
    value = canonical(claim)
    effect = digest(canonical([key, expected, digest(value)]))
    result = storage._write(key, value, expected, effect)
    if result.get("visibility") != "private":
        raise Refused("Publication fence must stay private")
    receipt.load()

def _protected_pointers(root, release):
    guards = release.get("protectedPointers", {})
    if not isinstance(guards, dict) or (guards and not isinstance(root, Storage)):
        raise Refused("Protected pointers require a scoped Storage transaction")
    target = release["targetPointer"]
    directory = release.get("releaseDirectory")
    for name, sha in guards.items():
        if (name == target or relative(name).parts[0] == ".publication"
                or (directory is not None and name.startswith(directory + "/"))
                or not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{64}", sha)):
            raise Refused("Invalid protected pointer declaration")
    return guards

def _publish_pointer(root, state_root, release, pointer_bytes, key, verify_candidate, verify_serving,
                     checkpoint, verify_rollback, prepare=lambda: None, verify_local=lambda: None):
    if verify_rollback is None:
        raise Refused("Rollback readback callback is required before publication")
    name = release["targetPointer"]
    remote = isinstance(root, Storage)
    guards = _protected_pointers(root, release)
    expected_parent = release.get("parentVersion")
    if "parentVersion" in release and (not remote or not isinstance(expected_parent, str)
                                       or not re.fullmatch(r"[1-9][0-9]*", expected_parent)):
        raise Refused("A sealed parent version requires scoped Storage")
    if remote:
        for path in [name, release.get("releaseDirectory") or name]:
            if relative(path).parts[0] == ".publication":
                raise Refused("Publication state namespace is reserved")
        store_id = [root.bucket, root.prefix]
        receipt = _attempt(root, name, key)
        load = receipt.load
        store = receipt.save
        lock = nullcontext
        read = lambda: root.pointer(name)

        def parent(journal):
            return _journal_parent(journal)

        def capture(body):
            return {"parentBytes": base64.b64encode(body).decode()}


        def write(body, expected, operation, _journal):
            effect = digest(canonical([store_id, name, key, operation, expected]))
            return root.write_pointer(name, body, expected, effect)

        def metadata():
            return {}
    else:
        state_root, root = Path(state_root).resolve(), Path(root).resolve()
        if state_root.is_relative_to(root) or root.is_relative_to(state_root):
            raise Refused("Durable publication state must be outside the served root")
        target = within(root, name)
        read = lambda: (target.read_bytes(), None)

        def write(body, _expected, _operation, journal):
            durable_write(target, body, journal["pointerMode"], journal["pointerOwner"])
            return None

        def metadata():
            info = target.stat()
            return {"pointerMode": info.st_mode & 0o777, "pointerOwner": [info.st_uid, info.st_gid]}
        journal_path = state_root / "receipts" / (key + ".json")
        backup_path = state_root / "previous" / key
        lock = lambda: transaction(state_root, name)
        load = lambda initial=False: json.loads(journal_path.read_bytes()) if journal_path.exists() else None
        store = lambda journal: durable_write(journal_path, canonical(journal))
        parent = lambda _journal: backup_path.read_bytes()

        def capture(body):
            durable_write(backup_path, body)
            return {}

    def observe_guards():
        versions = {}
        for sibling, expected in guards.items():
            body, version = root.pointer(sibling)
            if digest(body) != expected:
                raise Refused("Protected pointer differs from the admitted digest")
            versions[sibling] = version
        return versions

    def verify_guards(journal):
        verify_local()
        if observe_guards() != journal.get("protectedVersions", {}):
            raise Refused("Protected pointer version changed during publication")

    def save(journal, state):
        journal["state"] = state
        store(journal)
        checkpoint(state)

    def confirm_rollback(journal):
        if verify_rollback is None:
            raise Refused("Rollback readback is required")
        previous = parent(journal)
        if digest(previous) != release["parentPointerSha256"]:
            raise Refused("Rollback bytes differ from captured parent")
        verify_rollback(release, previous)
        with lock():
            restored, version = read()
            if digest(restored) == release["parentPointerSha256"] and version == journal.get("rollbackVersion"):
                save(journal, "ROLLED_BACK")
            else:
                save(journal, "SUPERSEDED")

    with lock():
        journal = load(initial=True)
        current, version = read()
        if journal is not None:
            if (journal.get("targetPointer") != name or journal.get("packageSha256") != key
                    or journal.get("pointerSha256") != digest(pointer_bytes)):
                raise Refused("Journal does not identify this publication")
            if expected_parent is not None and journal.get("parentVersion") != expected_parent:
                raise Refused("Private receipt does not bind the sealed parent version")
            if journal["state"] in _TERMINAL - {"ACCEPTED"}:
                raise Refused("Publication is terminal: " + journal["state"])
            if remote and journal["state"] not in ("PREPARED", "ACCEPTED"):
                _claim_scope(root, name, key, receipt)
            if current == pointer_bytes:
                if version is not None and journal.get("installedVersion") != version:
                    if journal["state"] not in ("SWITCHING", "SWITCHED"):
                        raise Refused("Another version owns these pointer bytes")
                    # The idempotency receipt, not byte equality, proves this
                    # attempt owns the installed Storage object version.
                    version_of_write = write(pointer_bytes, journal.get("parentVersion"), "activate", journal)
                    if version_of_write != version:
                        raise Refused("Another version owns these pointer bytes")
                    journal["installedVersion"] = version
                    save(journal, "SWITCHED")
                pass  # SWITCHING/SWITCHED/ACCEPTED: reconcile by reading serving.
            elif digest(current) == release["parentPointerSha256"] and journal["state"] in ("ROLLING_BACK", "ROLLBACK_SWITCHED"):
                if journal["state"] == "ROLLING_BACK" and version is not None:
                    installed = journal["installedVersion"]
                    if write(current, installed, "rollback", journal) != version:
                        raise Refused("Another version owns the restored pointer")
                if journal["state"] == "ROLLBACK_SWITCHED" and version != journal.get("rollbackVersion"):
                    save(journal, "SUPERSEDED")
                    raise Refused("Another version owns the restored pointer")
                journal["rollbackVersion"] = version
                save(journal, "ROLLBACK_SWITCHED")
            elif digest(current) == release["parentPointerSha256"] and journal["state"] not in ("ACCEPTED", "SWITCHED"):
                pass
            else:
                save(journal, "SUPERSEDED")
                raise Refused("A newer publication owns the pointer")
        else:
            if digest(current) != release["parentPointerSha256"]:
                raise Refused("Stale publication parent")
            if expected_parent is not None and version != expected_parent:
                raise Refused("Current pointer is not the sealed parent version")
            if digest(current) == digest(pointer_bytes):
                raise Refused("No-op pointer cannot identify a new publication")
            journal = {"schemaVersion": 1, "packageSha256": key, "source": release["source"],
                       "pointerSha256": digest(pointer_bytes), "targetPointer": release["targetPointer"],
                       "releaseDirectory": release.get("releaseDirectory"),
                       "parentVersion": version, **metadata(), **capture(current)}
            if guards:
                journal["protectedVersions"] = observe_guards()
            save(journal, "PREPARED")
        if remote and journal["state"] == "PREPARED":
            _claim_scope(root, name, key, receipt)
        prepare()

    if journal["state"] == "ROLLING_BACK":
        with lock():
            current, version = read()
            if (current, version) != (pointer_bytes, journal.get("installedVersion")):
                raise Refused("Another version owns the pointer during rollback")
            previous = parent(journal)
            if digest(previous) != release["parentPointerSha256"]:
                raise Refused("Rollback bytes differ from captured parent")
            journal["rollbackVersion"] = write(previous, version, "rollback", journal)
            save(journal, "ROLLBACK_SWITCHED")

    if journal["state"] == "ROLLBACK_SWITCHED":
        confirm_rollback(journal)
        raise Refused("Prior attempt failed; rollback reconciled")

    # Never roll back a completed publication because a later retry cannot read
    # its public route. Recheck the public and origin identities without writing.
    if journal["state"] == "ACCEPTED":
        verify_serving(release)
        with lock():
            verify_guards(journal)
            if read() != (pointer_bytes, journal.get("installedVersion")):
                raise Refused("Accepted pointer changed during readback")
        return _public_receipt(journal)

    try:
        if remote and guards:
            verify_guards(journal)
        verify_candidate(release)
        with lock():
            current, version = read()
            verify_guards(journal)
            if digest(current) == release["parentPointerSha256"]:
                if version != journal.get("parentVersion"):
                    raise Refused("The exact parent version changed while the candidate was verified")
                save(journal, "SWITCHING")
                journal["installedVersion"] = write(pointer_bytes, version, "activate", journal)
                checkpoint("POINTER_REPLACED")
                save(journal, "SWITCHED")
            elif current != pointer_bytes or version != journal.get("installedVersion"):
                save(journal, "SUPERSEDED")
                raise Refused("Pointer changed while candidate was verified")
        verify_serving(release)
        with lock():
            verify_guards(journal)
            if read() != (pointer_bytes, journal.get("installedVersion")):
                save(journal, "SUPERSEDED")
                raise Refused("Pointer changed before serving acceptance")
            save(journal, "ACCEPTED")
        return _public_receipt(journal)
    except Exception:
        rolled_back = False
        with lock():
            current, version = read()
            if load()["state"] == "ACCEPTED":
                raise
            if isinstance(root, Storage) and journal["state"] == "SWITCHING" and "installedVersion" not in journal:
                # A cut socket does not establish whether the CAS committed.
                # Leave the attempt resumable; its effect receipt proves ownership.
                raise
            if current == pointer_bytes and version == journal.get("installedVersion"):
                previous = parent(journal)
                if digest(previous) != release["parentPointerSha256"]:
                    raise Refused("Rollback bytes differ from captured parent")
                save(journal, "ROLLING_BACK")
                journal["rollbackVersion"] = write(previous, version, "rollback", journal)
                save(journal, "ROLLBACK_SWITCHED")
                rolled_back = True
            elif digest(current) == release["parentPointerSha256"]:
                save(journal, "REFUSED")
            else:
                save(journal, "SUPERSEDED")
        if rolled_back:
            confirm_rollback(journal)
        raise
