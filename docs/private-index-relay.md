# Local private Cargo builds

Use scripts/private_index_relay.py with Python 3, Git and Cargo in a trusted,
single-user sandbox. Run from the consumer directory. Supply the short-lived
Vault proxy URL on stdin, not a token or a URL in a repository file. For a
nodes.exec Bash command with the handle passed as argument 1, use:

    printf '%s\n' "$1" | python3 /path/to/.github/scripts/private_index_relay.py -- build --locked

Everything after -- is a Cargo argument. For repeated runs, use an existing
trusted, clean checkout of SylphxAI/cargo-index at a known commit instead:

    python3 /path/to/.github/scripts/private_index_relay.py --snapshot /path/to/cargo-index -- test --locked

The default takes one fresh, shallow main snapshot over Vault Git (not Raw),
prints its revision, and removes it on exit. Allow about 1 GiB of scratch.
Only sparse rows and matching SHA-256 verified archives are served; no Git
metadata or general file access. The listener binds an ephemeral port on
127.0.0.1 for the Cargo command only. Other processes on the same host could
read it; do not use on a shared host. Cargo keeps its usual private package
cache. Source replacement preserves the original lockfile registry identity.
The relay never needs the underlying token. Do not enable tracing or shell
xtrace, log the proxy, expose it to build scripts, or use this as a CI grant.
A checksum proves consistency with the trusted snapshot, not author identity.
