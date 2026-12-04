#!/usr/bin/env python3
"""Publish an already-proven static release on a mounted filesystem.

The authenticated deployment adapter supplies the expected package/proof hashes.
This mechanism neither grants workload authority nor accepts a caller's bare
`passed` flag as proof. Product manifests and load semantics stay with callers.
"""
from contextlib import contextmanager, nullcontext
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import tempfile
import re
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class Refused(ValueError):
    pass


def digest(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def relative(value):
    path = PurePosixPath(value)
    if not value or path.is_absolute() or any(part in ("", ".", "..") for part in value.split("/")) or "\\" in value:
        raise Refused("Unsafe relative path")
    return path


def within(root, name):
    parts = relative(name).parts
    path = root.joinpath(*parts)
    if any(parent.is_symlink() for parent in [path, *path.parents] if parent != root.parent):
        raise Refused("Symlink in publication path")
    if not path.resolve().is_relative_to(root.resolve()):
        raise Refused("Path escapes publication root")
    return path


def durable_write(path, data, mode=0o600, owner=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, filename = tempfile.mkstemp(prefix=".publication-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            if owner is not None:
                current = os.fstat(stream.fileno())
                if (current.st_uid, current.st_gid) != tuple(owner):
                    os.fchown(stream.fileno(), *owner)
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        os.replace(filename, path)
        sync_dir(path.parent)
    finally:
        if os.path.exists(filename):
            os.unlink(filename)


def sync_dir(path):
    descriptor = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def public_directories(path, root):
    """Give only newly created serving directories ordinary web read access."""
    missing = []
    while path != root:
        if not path.exists():
            missing.append(path)
        path = path.parent
    for directory in reversed(missing):
        try:
            directory.mkdir(mode=0o755)
        except FileExistsError:
            continue
        directory.chmod(0o755)  # A private executor umask must not hide assets.


@contextmanager
def transaction(state_root, pointer_name):
    # A short transaction on one publication pointer. This does not reserve any
    # repository or prevent independent source writers or independent targets.
    state_root.mkdir(parents=True, exist_ok=True)
    with (state_root / (digest(pointer_name.encode()) + ".transaction")).open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def validate_package(package, expected_package_sha, required_proofs):
    raw = (package / "release.json").read_bytes()
    if digest(raw) != expected_package_sha:
        raise Refused("Package identity mismatch")
    release = json.loads(raw)
    if release.get("schemaVersion") != 1:
        raise Refused("Unsupported package schema")
    source = release["source"]
    if (not isinstance(source, dict) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", source.get("repository", ""))
            or not re.fullmatch(r"[0-9a-f]{40}", source.get("sha", ""))
            or not re.fullmatch(r"[1-9][0-9]*", source.get("runId", ""))
            or type(source.get("runAttempt")) is not int or source["runAttempt"] < 1):
        raise Refused("Missing source identity")
    files = release["files"]
    if not files or len({item["path"] for item in files}) != len(files):
        raise Refused("Empty or ambiguous artifact population")
    names = {item["path"] for item in files}
    if any(any(other.startswith(name + "/") for other in names) for name in names):
        raise Refused("Artifact file/directory collision")
    for item in files:
        path = within(package / "files", item["path"])
        if not path.is_file() or path.stat().st_size != item["bytes"] or digest(path.read_bytes()) != item["sha256"]:
            raise Refused("Artifact bytes differ from package")
    subject = digest(canonical({"source": source, "files": files}))
    if subject != release["subjectSha256"]:
        raise Refused("Artifact subject mismatch")
    if not required_proofs:
        raise Refused("No required runtime proof configured")
    for kind, expected_sha in required_proofs.items():
        record = release["proofs"].get(kind)
        if record is None:
            raise Refused("Missing required load proof")
        proof_raw = within(package, record["path"]).read_bytes()
        if record["sha256"] != expected_sha or digest(proof_raw) != expected_sha:
            raise Refused("Load proof identity mismatch")
        proof = json.loads(proof_raw)
        if (proof.get("kind"), proof.get("verdict"), proof.get("subjectSha256"), proof.get("source")) != (kind, "pass", subject, source):
            raise Refused("Load proof refused or belongs to another artifact/source")
    pointer = within(package, release["pointerFile"]).read_bytes()
    if digest(pointer) != release["pointerSha256"]:
        raise Refused("Publication pointer bytes differ from package")
    relative(release["targetPointer"])
    relative(release["releaseDirectory"])
    if (release["targetPointer"] == release["releaseDirectory"]
            or release["targetPointer"].startswith(release["releaseDirectory"] + "/")
            or release["releaseDirectory"].startswith(release["targetPointer"] + "/")):
        raise Refused("Mutable pointer overlaps immutable release")
    return release, pointer


def install_directory(package, root, release):
    destination = within(root, release["releaseDirectory"])
    if destination.exists():
        actual = {str(path.relative_to(destination)) for path in destination.rglob("*") if path.is_file()}
        expected = {item["path"] for item in release["files"]}
        if actual != expected:
            raise Refused("Existing immutable directory population differs")
        for item in release["files"]:
            path = within(destination, item["path"])
            if path.stat().st_size != item["bytes"] or digest(path.read_bytes()) != item["sha256"]:
                raise Refused("Existing immutable release differs; never overwrite")
        return destination
    public_directories(destination.parent, root)
    temporary = Path(tempfile.mkdtemp(prefix=".static-release-", dir=destination.parent))
    try:
        for item in release["files"]:
            source = within(package / "files", item["path"])
            target = within(temporary, item["path"])
            public_directories(target.parent, temporary)
            durable_write(target, source.read_bytes(), mode=0o644)
        temporary.chmod(0o755)
        # The pointer transaction serializes attempts on this same target, so
        # the directory rename can never replace another accepted release.
        os.rename(temporary, destination)
        sync_dir(destination.parent)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return destination



class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Storage:
    """One scoped Data API bucket. Credentials never visit the public CDN."""

    def __init__(self, origin, bucket, api_key, prefix=""):
        url = urlsplit(origin)
        if (url.scheme != "https" or not url.hostname or url.username is not None
                or url.path not in ("", "/") or url.query or url.fragment):
            raise Refused("Storage requires a bare HTTPS API origin")
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", bucket) or not api_key:
            raise Refused("Storage bucket and scoped API key are required")
        self.origin = origin.rstrip("/")
        self.bucket = bucket
        self._api_key = api_key
        self.prefix = str(relative(prefix)) + "/" if prefix else ""
        self.opener = build_opener(_NoRedirect())

    def _call(self, method, path, body=None, effect=None, missing=False):
        # Distinguish an immutable replay from a new edit. Read receipts must
        # not pin a previously observed version, so reads use a fresh effect.
        headers = {"authorization": "Bearer " + self._api_key, "content-type": "application/json",
                   "sylphx-effect-id": effect or os.urandom(16).hex()}
        request = Request(self.origin + path, data=canonical(body) if body is not None else None,
                          headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=60) as response:
                return json.load(response)
        except HTTPError as error:
            if error.code == 404 and missing:
                return None
            raise Refused(f"Storage {method} returned HTTP {error.code}") from None

    def _key(self, name):
        return self.prefix + str(relative(name))

    def _path(self, key):
        return "/v1/objects/" + quote(self.bucket, safe="") + "/" + quote(key, safe="/")

    def _read(self, key):
        data = self._call("GET", self._path(key), missing=True)
        if data is None:
            return None
        record = data["object"]
        body = base64.b64decode(data.get("body", ""), validate=True)
        self._verify(record, key, len(body), digest(body))
        return body, record

    def _verify(self, record, key, size, sha):
        if (record.get("bucketId") != self.bucket or record.get("key") != key
                or record.get("sha256") != "sha256:" + sha or int(record["size"]) != size
                or int(record["version"]) <= 0):
            raise Refused("Storage receipt differs from the exact object")

    def pointer(self, name):
        current = self._read(self._key(name))
        if current is None or current[1].get("visibility") != "public":
            raise Refused("The exact public parent pointer must already exist")
        body, record = current
        return body, record["version"]

    def _write(self, key, body, expected, effect):
        result = self._call("PUT", self._path(key), {
            "body": base64.b64encode(body).decode(), "content_type": "application/json",
            "expected_version": str(expected),
        }, effect=effect)["object"]
        self._verify(result, key, len(body), digest(body))
        return result

    def write_pointer(self, name, body, expected, effect):
        record = self._write(self._key(name), body, expected, effect)
        if record.get("visibility") != "public":
            raise Refused("Storage pointer did not retain public visibility")
        return record["version"]

    def install(self, package, release):
        directory = release["releaseDirectory"]
        for item in release["files"]:
            key = self._key(directory + "/" + item["path"])
            source = within(package / "files", item["path"])
            # Operation IDs also bind the bucket, complete key and data digest.
            effect = digest(canonical([self.bucket, key, item["sha256"]]))
            existing = self._read(key)
            if existing is None:
                media_type = "application/octet-stream"
                if item["bytes"] <= 16 << 20:
                    body = source.read_bytes()
                    if len(body) != item["bytes"] or digest(body) != item["sha256"]:
                        raise Refused("Artifact changed during publication")
                    record = self._call("PUT", self._path(key), {
                        "body": base64.b64encode(body).decode(), "content_type": media_type,
                        "expected_version": "0",
                    }, effect=digest((effect + "-put").encode()))["object"]
                else:
                    record = self._multipart(key, source, item, media_type, effect)
            else:
                record = existing[1]
            self._verify(record, key, item["bytes"], item["sha256"])
            if record.get("visibility") != "public":
                result = self._call("POST", "/v1/object-visibilities", {
                    "bucket_id": self.bucket, "key": key, "visibility": "public",
                    "expected_version": str(record["version"]),
                }, effect=digest(canonical([effect, "publish", record["version"]])))["object"]
                self._verify(result, key, item["bytes"], item["sha256"])
                if result.get("visibility") != "public":
                    raise Refused("Asset visibility was not acknowledged")

    def _multipart(self, key, source, item, media_type, effect):
        upload = self._call("POST", "/v1/multipart", {
            "bucket_id": self.bucket, "key": key, "content_type": media_type,
        }, effect=digest((effect + "-begin").encode()))["upload"]
        if upload.get("bucketId") != self.bucket or upload.get("key") != key:
            raise Refused("Multipart receipt names another object")
        path = "/v1/multipart/" + quote(upload["uploadId"], safe="")
        parts = []
        actual = hashlib.sha256()
        size = 0
        with source.open("rb") as stream:
            while chunk := stream.read(16 << 20):
                part = len(parts) + 1
                actual.update(chunk)
                size += len(chunk)
                part_hash = digest(chunk)
                receipt = self._call("PUT", f"{path}/parts/{part}", {
                    "body": base64.b64encode(chunk).decode(),
                }, effect=digest(canonical([effect, upload["uploadId"], part, part_hash])))["part"]
                if (receipt.get("uploadId") != upload["uploadId"] or receipt.get("partNumber") != part
                        or receipt.get("sha256") != "sha256:" + part_hash or int(receipt["size"]) != len(chunk)):
                    raise Refused("Multipart receipt differs from the exact part")
                parts.append(part)
        if size != item["bytes"] or actual.hexdigest() != item["sha256"]:
            raise Refused("Artifact changed during publication")
        return self._call("POST", path + ":complete", {
            "part_numbers": parts, "expected_version": "0",
        }, effect=digest((effect + "-complete").encode()))["object"]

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



# A terminal receipt permits the next writer. An unresolved transaction is
# recovered by its original operation, not by a time-based lock steal: the
# previous runner may have submitted a CAS whose response was lost.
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
