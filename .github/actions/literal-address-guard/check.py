#!/usr/bin/env python3
"""Reject newly added inventory-owned IP literals; never execute caller code.

Policy is generated from the owning repository's current checkout, not a copied
address list. Source digests and revision are checked before any diff is scanned.
Only exact scalar spans in that same repository may be authorized.
"""
import argparse
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import subprocess
import sys

# A token cannot be a substring of a dotted number, hostname or identifier.
# Ports and brackets are delimiters. IPv6 zone identifiers are ignored for
# matching, not for the reported span. IPv4-mapped IPv6 is also checked as IPv4.
URL_AUTHORITY = re.compile(r"//[^\s/?#]*$")
V4 = re.compile(r"(?<![\w.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?!\w|\.[\w.])")
V6 = re.compile(r"(?<![\w.:])(?=[0-9a-fA-F:.]*:)[0-9a-fA-F:.]+(?:%[\w.-]+)?(?:/[0-9]{1,3})?(?![\w:%/]|\.[\w.])")


def git(root, *args):
    return subprocess.check_output(["git", "--literal-pathspecs", "-C", str(root), *args])


def revision(root, ref):
    return git(root, "rev-parse", "--verify", ref + "^{commit}").decode().strip()


def literals(text):
    """Yield canonical networks and exact source character spans."""
    occupied = []
    for pattern in (V6, V4):
        for match in pattern.finditer(text):
            if any(match.start() < end and match.end() > start for start, end in occupied):
                continue
            raw = match.group()
            start, end = match.span()
            if pattern is V6:
                # A sentence-ending period is punctuation, not part of IPv6.
                raw = raw.rstrip(".")
                end = start + len(raw)
            if pattern is V4 and not URL_AUTHORITY.search(text[:start]):
                # A slash is also an ordinary URL delimiter. Only extend a
                # standalone host token into a complete CIDR, never a URL path
                # (including userinfo and numeric paths such as https://user@host/24).
                suffix = re.match(r"/[0-9]{1,2}(?![\w./])", text[end:])
                if suffix:
                    raw += suffix.group()
                    end += len(suffix.group())
            try:
                value = ipaddress.ip_network(re.sub(r"%[^/]+", "", raw), strict=False)
            except ValueError:
                continue
            occupied.append((start, end))
            yield value, start, end
            if value.version == 6 and value.prefixlen == 128 and value.network_address.ipv4_mapped:
                yield ipaddress.ip_network(value.network_address.ipv4_mapped), start, end


def read_blobs(root, specs):
    """Read Git blobs in a single cat-file --batch invocation; fail closed on missing/non-blob."""
    ordered = list(dict.fromkeys(specs))
    if not ordered:
        return {}
    payload = "".join(f"{spec}\n" for spec in ordered).encode("utf-8")
    proc = subprocess.run(
        ["git", "--literal-pathspecs", "-C", str(root), "cat-file", "--batch"],
        input=payload, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
    )
    out = proc.stdout
    pos = 0
    blobs = {}
    for spec in ordered:
        nl = out.find(b"\n", pos)
        if nl < 0:
            raise ValueError("truncated git cat-file --batch response for: " + spec)
        header = out[pos:nl].split(b" ")
        pos = nl + 1
        if len(header) != 3 or header[1] != b"blob" or not header[2].isdigit():
            raise ValueError("git object unavailable or not a blob: " + spec)
        size = int(header[2])
        end = pos + size
        if end >= len(out) or out[end:end + 1] != b"\n":
            raise ValueError("truncated git blob payload for: " + spec)
        blobs[spec] = out[pos:end]
        pos = end + 1
    if pos != len(out):
        raise ValueError("unexpected trailing bytes in git cat-file --batch response")
    return blobs


def load_policy(path, source_root):
    policy = json.loads(Path(path).read_text())
    if policy.get("version") != 1:
        raise ValueError("unsupported address inventory version")
    if policy.get("sourceHead") != revision(source_root, "HEAD"):
        raise ValueError("address inventory is stale: source HEAD changed; regenerate it")
    sources = policy.get("sources", [])
    if not sources or not any(s["revision"] == policy["sourceHead"] for s in sources):
        raise ValueError("address inventory has no current source receipts")
    specs = [s["revision"] + ":" + s["path"] for s in sources]
    batched = (
        read_blobs(source_root, specs)
        if len(sources) > 1 and all("\n" not in s and "\r" not in s for s in specs)
        else None
    )
    for source, spec in zip(sources, specs):
        actual = batched[spec] if batched is not None else git(source_root, "show", spec)
        if hashlib.sha256(actual).hexdigest() != source["sha256"]:
            raise ValueError("address inventory source digest mismatch: " + source["path"])
    networks = [ipaddress.ip_network(n["cidr"], strict=True) for n in policy["networks"]]
    if not networks:
        raise ValueError("empty address inventory")
    for permit in policy["permits"]:
        if not permit["reason"] or permit["start"] < 0 or permit["end"] <= permit["start"]:
            raise ValueError("invalid exact scalar authorization")
    return policy, networks


def _parse_added_diff(diff_text):
    line = None
    for text in diff_text.split("\n"):
        text = text.removesuffix("\r")
        if text.startswith("@@"):
            line = int(re.search(r"\+(\d+)", text).group(1))
        elif line is not None and text.startswith("+"):
            yield line, text[1:]
            line += 1
        elif line is not None and text.startswith(" "):
            line += 1


def _batched_added_lines(root, base, head, paths):
    """Parse unified=0 diffs for unambiguous paths in chunked git invocations."""
    results = {path: [] for path in paths}
    for offset in range(0, len(paths), 256):
        chunk = paths[offset:offset + 256]
        by_header = {f"diff --git a/{path} b/{path}": path for path in chunk}
        diff = git(
            root, "-c", "core.quotePath=false", "-c", "diff.mnemonicPrefix=false",
            "-c", "diff.noprefix=false", "diff", "--no-ext-diff", "--no-textconv",
            "--text", "--no-renames", "--unified=0", base, head, "--", *chunk,
        ).decode("utf-8")
        current = None
        line = None
        for text in diff.split("\n"):
            text = text.removesuffix("\r")
            if text.startswith("diff --git "):
                current = by_header.get(text)
                if current is None:
                    raise ValueError("unexpected diff header: " + text)
                line = None
            elif current is not None and text.startswith("@@"):
                line = int(re.search(r"\+(\d+)", text).group(1))
            elif current is not None and line is not None and text.startswith("+"):
                results[current].append((line, text[1:]))
                line += 1
            elif current is not None and line is not None and text.startswith(" "):
                line += 1
    return results


def added_lines(root, base, head):
    """Read changed blobs in batch and parse line positions without path quoting."""
    raw = git(root, "diff", "--raw", "--no-renames", "--no-abbrev", "--diff-filter=AMT", "-z", base, head)
    if not raw:
        return
    parts = raw.split(b"\0")
    if parts and parts[-1] == b"":
        parts.pop()
    if len(parts) % 2:
        raise ValueError("malformed git diff --raw -z output")
    entries = []
    for meta, raw_path in zip(parts[0::2], parts[1::2], strict=True):
        fields = meta.split(b" ")
        if len(fields) != 5:
            raise ValueError("malformed git diff --raw metadata")
        path = raw_path.decode("utf-8")
        new_mode = fields[1]
        if new_mode == b"160000":
            raise ValueError("changed submodule cannot be scanned: " + path)
        entries.append((path, fields[3].decode("ascii")))
    blobs = read_blobs(root, [oid for _, oid in entries])
    text_paths = []
    for path, oid in entries:
        content = blobs[oid]
        # Binary content has no text literals; this guard does not inspect
        # compiled artifacts or encrypted content.
        if b"\0" in content:
            continue
        content.decode("utf-8")  # Fail closed on unreadable text.
        text_paths.append(path)
    if not text_paths:
        return
    batchable = [
        p for p in text_paths
        if not p.startswith("-") and " b/" not in p and not any(ch in p for ch in ("\n", "\r", "\t", '"', "\\"))
    ]
    batched = _batched_added_lines(root, base, head, batchable) if batchable else {}
    for path in text_paths:
        if path in batched:
            for line, text in batched[path]:
                yield path, line, text
        else:
            diff = git(root, "diff", "--no-ext-diff", "--no-textconv", "--text", "--no-renames", "--unified=0", base, head, "--", path).decode("utf-8")
            for line, text in _parse_added_diff(diff):
                yield path, line, text


def check(root, base, head, policy, networks, source_root):
    # An inventory owner's declarations do not authorize the same path in a
    # consumer repository, even when it happens to have the same filename.
    permits = policy["permits"] if Path(root).resolve() == Path(source_root).resolve() else []
    indexed = {}
    for p in permits:
        indexed.setdefault((p["path"], p["line"]), []).append(p)
    hits = []
    for path, line, text in added_lines(root, base, head):
        for candidate, start, end in literals(text):
            if not any(candidate.version == n.version and candidate.subnet_of(n) for n in networks):
                continue
            if any(p["text"] == text and p["start"] <= start and end <= p["end"]
                   for p in indexed.get((path, line), [])):
                continue
            finding = (path, line, start, text[start:end])
            if finding not in hits:
                hits.append(finding)
    return hits


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".")
    parser.add_argument("--inventory-root", default=".")
    parser.add_argument("--inventory", required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", default="HEAD")
    args = parser.parse_args()
    try:
        if not args.base.strip():
            raise ValueError("base revision is required; refusing to silently skip the guard")
        base, head = revision(args.root, args.base), revision(args.root, args.head)
        policy, networks = load_policy(args.inventory, args.inventory_root)
        if Path(args.root).resolve() == Path(args.inventory_root).resolve() and policy["sourceHead"] != head:
            raise ValueError("address inventory does not describe the checked head")
        hits = check(args.root, base, head, policy, networks, args.inventory_root)
        for path, line, _, value in hits:
            print(f"{path}:{line}: literal inventory-owned address {value}; use the routing/DNS contract")
        print(f"literal-address-guard: {len(networks)} inventory networks, {len(hits)} new literal(s); source {policy['sourceHead']}")
        return bool(hits)
    except (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError) as error:
        print(f"literal-address-guard: cannot verify: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
