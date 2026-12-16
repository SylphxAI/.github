# Git over a sealed proxy

Use only in a trusted, isolated single-user sandbox. Supply the short-lived
proxy prefix on stdin, not in Git arguments, config, environment or remotes.
In a Bash invocation with the prefix supplied as $1 by the caller, disable
tracing and use the absolute path to this script:

    set +x
    relay=/path/to/.github/scripts/git_relay.py
    rg_git() { printf '%s' "$1" | python3 "$relay" "$2" "${@:3}"; }
    rg_git "$1" SylphxAI/craton clone --depth=1 URL craton
    cd craton
    rg_git "$1" SylphxAI/craton fetch URL main:refs/remotes/origin/main
    git rebase origin/main
    # Run repository checks here. Push only authorized commits.
    rg_git "$1" SylphxAI/craton push URL HEAD:refs/heads/main
    rg_git "$1" SylphxAI/craton ls-remote URL refs/heads/main

URL is a literal placeholder. Git sees only a canonical GitHub URL and a
per-process loopback rewrite. Use the wrapper again for every network operation.
No partial clones: lazy fetches would run outside the wrapper. The embedded
HTTP server dies with the wrapper, accepts one repository, enables receive-pack
only for push, and rejects redirects, arbitrary paths and upstream error bodies.
Local processes can use the listener while it exists. Only use trusted Git
configs and hooks. Smart HTTP request bodies are limited to 128 MiB; responses
stream. If a previous tool stored a capability, rotate it and scrub the old
checkout separately. Check with grep -rIl 'vlh_' .git (filenames only).

## When a pack stream is interrupted

Protocol v2 is negotiated when supported. The relay retries upload discovery
and upload-pack before sending headers for transport errors and 502/503/504;
it never replays a receive-pack or stitches two different pack streams.
A gateway can still end a 200 response early. Smart HTTP POST is not a
range-addressable file. For a fresh main checkout, use:

    rg_git "$1" Cubeage/fun-big2-keel clone --auto-snapshot URL work

Below 256 MiB reported repository size (GitHub KiB, not exact pack size)
this is an ordinary depth-one clone. Above it, the tool uses the Git Data
API. Force snapshot mode with the operation snapshot work instead.
Use a fresh private destination. A snapshot pins main once, checks the
complete recursive tree and each raw Git blob by object ID, rebuilds the
index, checks the root tree, and runs fsck before exposing the checkout.
Re-run the same command after interruption to reuse objects in the sibling
.snapshot-in-progress directory if main hasn't moved. Never reuse another
user's staging directory. A truncated API tree, API rate limit, unsupported
blob size or changed base can require a new attempt or another transport.
Submodules are gitlinks, not recursive checkouts. No partial clone or promisor.

**A snapshot is a synthetic local root with no remote, not a shallow clone.**
Do not use it for history-dependent checks, ordinary pushes or rebases. For
an authorized, verified main landing only, make exactly one local child
commit, leave a clean worktree, then from that directory run:

    rg_git "$1" Cubeage/fun-big2-keel snapshot-push

This creates Git objects through the API, compares the remote tree to the
local child tree, rechecks main, PATCHes without force and reads back main.
The server commit has a new SHA and server-selected authorship. If interrupted,
check main independently before retrying. Refresh in a new directory after a
landing or if main changed. The wrapper never changes repository protection.
