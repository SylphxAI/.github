#!/usr/bin/env python3
"""Copy the exact Linux/amd64 child from a verified private OCI index."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

INDEX_TYPES = {
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
}
MANIFEST_TYPES = {
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
}
DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
REVISION = re.compile(r"[0-9a-f]{40}\Z")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify_json(raw, digest):
    require("sha256:" + hashlib.sha256(raw).hexdigest() == digest, "OCI object digest mismatch")
    return json.loads(raw)


def blob_json(layout, digest):
    require(isinstance(digest, str) and DIGEST.fullmatch(digest), "invalid OCI descriptor digest")
    return verify_json((layout / "blobs/sha256" / digest[7:]).read_bytes(), digest)


def copy_and_verify(image, index, digest, revision, auth_file, layout):
    require(REVISION.fullmatch(revision), "expected a full OCI revision")
    source = verify_json(index.read_bytes(), digest)
    require(source.get("schemaVersion") == 2 and source.get("mediaType") in INDEX_TYPES,
            "expected an OCI index")
    candidates = [m for m in source["manifests"]
                  if m.get("platform", {}).get("os") == "linux"
                  and m.get("platform", {}).get("architecture") == "amd64"]
    require(len(candidates) == 1, "expected exactly one Linux/amd64 child")
    child = candidates[0]
    child_digest = child["digest"]
    require(child["mediaType"] in MANIFEST_TYPES and DIGEST.fullmatch(child_digest),
            "invalid Linux/amd64 child descriptor")
    require(not layout.exists(), "OCI probe layout must be new")
    subprocess.run(["skopeo", "copy", "--quiet", "--preserve-digests", "--src-authfile", str(auth_file),
                    f"docker://{image}@{child_digest}", f"oci:{layout}"], check=True, timeout=240,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    copied = json.loads((layout / "index.json").read_bytes())
    require(copied.get("schemaVersion") == 2 and [m["digest"] for m in copied["manifests"]] == [child_digest],
            "local layout did not preserve the exact child")
    manifest = blob_json(layout, child_digest)
    require(manifest.get("schemaVersion") == 2 and manifest.get("mediaType") in MANIFEST_TYPES,
            "expected an OCI image manifest")
    config_digest = manifest["config"]["digest"]
    config = blob_json(layout, config_digest)
    require(config.get("os") == "linux" and config.get("architecture") == "amd64"
            and config["config"]["Labels"].get("org.opencontainers.image.revision") == revision,
            "local image did not match Linux/amd64 and the expected revision")
    return child_digest, config_digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("image", "digest", "revision"):
        parser.add_argument(f"--{key}", required=True)
    for key in ("index", "auth-file", "layout"):
        parser.add_argument(f"--{key}", required=True, type=Path)
    args = parser.parse_args()
    try:
        child, config = copy_and_verify(args.image, args.index, args.digest, args.revision, args.auth_file, args.layout)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        print("exact Linux/amd64 pull refused: copy, manifest, config or revision verification failed", file=sys.stderr)
        return 1
    print(f"amd64_pull_ok index={args.digest} amd64={child} config={config} revision={args.revision}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
