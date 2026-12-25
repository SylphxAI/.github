"""Cohesive helper module: publish_storage."""

from pathlib import Path
from pathlib import PurePosixPath
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler
from urllib.request import Request
from urllib.request import build_opener
from contextlib import contextmanager
import base64
import fcntl
import hashlib
import json
import os
import re
import shutil
import tempfile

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
