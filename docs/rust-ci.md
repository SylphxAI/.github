# Rust CI on the shared compile cache

[`rust-ci.yml`](../.github/workflows/rust-ci.yml) is the standard Rust gate:
`cargo fmt --check`, `cargo clippy` and `cargo test` on one self-hosted runner by default,
with every rustc call served from the organization's compile cache through
[`actions/rust-sccache`](../.github/actions/rust-sccache/action.yml). The
decision and its reasons are
[ADR 0004](adr/0004-fleet-rust-compile-cache.md).

The test lane runs through [`ci-test`](ci-test.md): a successful Cargo command
must produce complete libtest summaries with at least one executed test.
An all-ignored, filtered-empty or discovery-only invocation fails. Native
Cargo failures pass through unchanged. For an intentional empty invocation,
set `test-exceptions` to an exact declaration file relative to `workspace`;
the shard identifier is `rust:<workspace>` and the command begins with
`["cargo", "test", ...]`, including the selected lock/features/test arguments.

## Adopt

1. Copy [`workflow-templates/rust-ci.yml`](../workflow-templates/rust-ci.yml)
   to `.github/workflows/ci.yml`, or merge its `rust` job into the gate you
   have. Replace `@main` with the commit of this repository you adopt.
2. Keep all three triggers. The `push` to main is what warms the cache that
   pull requests and the merge queue read.
3. Nothing else is needed for the compile cache: the starter's `rust` job
   grants `id-token: write`, and the job exchanges its GitHub OIDC identity
   for a short-lived BuildCache token (see below).
4. Make `ci-ok` the required check.

A caller that moves its pin of `rust-ci.yml` (or `rust-check.yml`) to a commit
that requests `id-token: write` must grant it on the calling job as well: a
reusable workflow cannot hold more permission than its caller gives it, and
GitHub refuses to start the run otherwise.

A repository whose gate has bespoke jobs (device lanes, release builds,
generated code) keeps its own jobs and uses the same cache directly: the
`rust-sccache` step with `key-prefix: rustc`, after the toolchain and before
the first cargo command, on every Rust job, with a `push: branches: [main]`
run of those jobs. Add
[`rust-fast-linker`](../.github/actions/rust-fast-linker/action.yml) alongside
it to wire the SHA-256-verified `wild -> mold -> ld.lld -> cc` wrapper
(`CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER`, keeping `RUSTFLAGS` clean and
reusing `/usr/local/bin/cc-fast-linker` or `$CARGO_HOME/bin/cc-fast-linker` so
`sccache` `.rlib` keys stay warm — changing `-C linker=<path>` drops Rust hit
rate from `99-100%` to `0%`; static `x86_64-unknown-linux-musl` bypasses
`wild`). Copy [`templates/cargo-config-fast.toml`](../templates/cargo-config-fast.toml)
into `.cargo/config.toml` for sparse index, CLI git fetch, and
`[profile.dev.package."*"] opt-level = 0`. Add `permissions: id-token: write`
(with `contents: read`) to each job that uses `rust-sccache`, or to the
workflow. If the job has no OIDC identity, it compiles without a cache.

## Free hosted runners for public repositories

`runs-on: ubuntu-latest` opts a public caller into GitHub's free standard
hosted capacity. Private repositories ignore this override, and no other
hosted label is accepted. This repository's own consumer passes:

```yaml
with:
  runs-on: ${{ github.event.repository.visibility == 'public' && 'ubuntu-latest' || 'sylphx-linux-standard' }}
```

Omit `runs-on` to keep the existing `runner-class` selection, including its
same-size `-merge` lane on merge groups. The input defaults to empty rather
than a fixed label so both existing sizes and merge lanes stay unchanged.
The guard requires `github.event.repository.visibility == 'public'` in the
caller's context. Missing or unknown visibility stays self-hosted; an input
cannot declare a caller public. It never reads a pull request fork or
`workflow_run.head_repository`. See the [runner spend contract](runner-spend.md)
for the GitHub source and enforced selector forms.

## The compile cache backend

The `rust-sccache` action reports `buildcache` or `none` in the job summary
and its `backend` output. BuildCache is the only Rust compile cache backend.
The job exchanges its GitHub OIDC token (audience `sylphx-build-cache`) for a
short-lived run token. Empty `build-cache-url` and `build-cache-network`
inputs inherit `BUILD_CACHE_URL` and `BUILD_CACHE_NETWORK` from the runner, or
use `https://build-cache.sylphx.net` and `public` when unset.

The gateway assigns the scope. A main push, scheduled run, or merge queue run
writes protected entries. Other events write to a dev scope and can read
protected entries. The run token is masked and goes to the sccache server,
not to `$GITHUB_ENV`, the step output, or the summary.

If GitHub OIDC, BuildCache, or the server is unavailable, the job compiles
cold. When moving an existing pin, remove the old static credential mappings
from reusable workflow calls and any `s3-*` or backend-toggle inputs from
standalone action calls.

Add the [`rust-sccache-report`](../.github/actions/rust-sccache-report/action.yml)
step last, with `if: always()` and `backend: ${{ steps.<id>.outputs.backend }}`.
It prints the hit rate and warns without failing the job if expected writes
fail. Deliberate read-only operation is reported without that warning.

### Pause optional Rust compile-cache writes

Set the caller repository’s Actions variable `SYLPHX_RUST_SCCACHE_MODE` to
`READ_ONLY` for new jobs. An organization variable can cover selected repositories.
The shared `rust-ci.yml` and `rust-check.yml` already forward it. Direct callers
pass it on the `rust-sccache` and `rust-sccache-report` steps, for example

```yaml
- uses: SylphxAI/.github/.github/actions/rust-sccache@main
  id: sccache
  env:
    SYLPHX_RUST_SCCACHE_MODE: ${{ vars.SYLPHX_RUST_SCCACHE_MODE }}
```

The action sets WebDAV to read-only for the compiler cache and verifies the
running server’s mode before enabling the wrapper. A malformed nonempty value
warns and requests read-only. An unverified mode makes the job compile cold.
The startup note describes the initial mode only. The final report confirms
read-only operation only when the effective mode is `ReadOnly` and the server
reports zero successful writes. Locally refused writes can still appear on
cache misses. Missing, invalid or contradictory results produce a warning.
The report runs even after a failed compile when the cache started.

Run Store uploads, retained artifacts, source fetches and tool archives keep
their existing behavior. Pinned revisions need an update to pick up this
control. Already running compilers keep their startup mode. To resume normal
warming, remove the variable at the applicable scope and check a new run.
An empty or absent setting preserves the runner’s existing behavior.

## Inputs

Every input is optional. The contract the rollout repositories adopt:

| Input | Default | Use |
| --- | --- | --- |
| `key-prefix` | `rustc` | Cache namespace: one per organization. Leave it. It changes only to roll the whole namespace after a poisoned entry (`rustc-2`), as one change in the starter of every caller. Letters, digits, `.`, `_`, `-`, up to 64 |
| `toolchain` | empty | Toolchain to install (`stable`, `1.85.0`, `nightly-2026-09-01`). Empty uses the repository's `rust-toolchain.toml` (or `rust-toolchain`) found from the workspace upward, else `stable`. Prefer the pin file: the compiler version is part of every cache key, so an unpinned `stable` loses the cache every release |
| `features` | empty | Features for clippy and test: `all` is `--all-features`, a comma list is `--features a,b`. Empty is the crates' defaults. Use the same value on every event: a different feature set is a different compile and a cache miss |
| `fmt` | `true` | Lane: `cargo fmt --all -- --check` |
| `clippy-args` | `--workspace --all-targets -- -D warnings` | Lane: arguments after `cargo clippy --locked`; empty skips the lane |
| `test-args` | `--workspace` | Lane: arguments after `cargo test --locked`; empty skips the lane |
| `test-exceptions` | empty | Exact intentional-empty invocation declarations relative to `workspace` |
| `locked` | `true` | `--locked` on clippy and test (needs a committed `Cargo.lock`) |
| `workspace` | `.` | Cargo workspace directory, relative to the checkout |
| `runner-class` | `standard` | `standard` or `xlarge` (only after a measured need). A merge group runs on the class's `-merge` lane. No other label is reachable |
| `apt-packages` | empty | Debian packages the build needs |
| `node-version` | empty | Optional Node major/minor/patch (for example `22` or `22.14.0`). Empty leaves Node setup out of the job |
| `npm-ci` | `false` | Install locked npm dependencies in `workspace` before clippy/tests; requires `node-version`. Runs `npm ci --ignore-scripts --include=dev --no-audit --no-fund` |
| `git-deps` | empty | Private git dependencies, one `OWNER/REPO` per line, read through your own reader App; see [rust-check.md](rust-check.md) |
| `timeout-minutes` | `45` | Job timeout |

For private git dependencies, pass `GIT_DEPS_APP_ID` and `GIT_DEPS_APP_KEY`
with `git-deps`. BuildCache requires no workflow secrets.

Fixed by the workflow, because they are part of the cache key: the checkout
path, `CARGO_HOME` under the runner temp directory, `CARGO_INCREMENTAL=0`,
and `debug = "line-tables-only"` for the dev profile (`debug = 0` for tests).
The shared `rust-check.yml` uses the same dev setting. Repositories need no
local `[profile.dev]` debug override or debug-measurement script. Line tables
retain file/line backtraces without full variable/type debug information
([Cargo profiles](https://doc.rust-lang.org/cargo/reference/profiles.html#debug),
read 2026-10-26). Callers never set `SCCACHE_*`,
`AWS_*` or `RUSTC_WRAPPER`; the `rust-sccache` action owns them.

Arguments and features are checked against a strict character set before
use and never reach a shell as text; anything else fails the first step.

For a Rust test that invokes JavaScript, declare `node-version` and `npm-ci: true`
on the same Rust job. Keep `package.json` and `package-lock.json` in `workspace`;
missing or inconsistent files fail the job. Installation includes development
dependencies and disables dependency lifecycle scripts. It does not execute an
npm test script. Node package caching and registry authentication are not enabled
by this option. Pure Rust callers retain the defaults and install neither Node
nor npm dependencies. The [consumer fixture](../tests/fixtures/rust-node-consumer)
exercises a Rust test importing an installed npm package through Node.

## Reading the cache

Each run's summary has a "Rust compile cache" block: backend, compile
requests, hits, misses and the hit rate. A pull request that changes one
crate should hit on every crate it does not reach. Low hit rates usually mean
one of:

- the main run is missing, so nothing warms the cache;
- a step writes a different `RUSTFLAGS`, feature set or profile than main's run;
- the toolchain is `stable` without a pin and moved since main's last run;
- the crate's build script generates code from files outside the crate,
  which sccache cannot see (build such a job with `RUSTC_WRAPPER=` instead).

## What the cache does not do

It does not cache build-script execution, linking, or test runs; cargo still
links every binary and runs every test. Dependency downloads come from the
registry each run. The bound is the bucket's 14-day expiry and the
organization's object-store quota.

## Cache namespace

The `rust-sccache` action's `key-prefix` defaults to `rustc`, the one
namespace of ADR 0004, so a caller that does not set it cannot land in a
namespace of its own. A caller still states `key-prefix: rustc` until its pin
is at or after the commit that made it the default.

If compile-cache installation is unavailable, the job records a warning, clears any partial RUSTC_WRAPPER, and compiles cold. Formatting, Clippy, and tests still fail the job on errors; the cache is an optional accelerator, not a correctness gate.

## Pinned release download bounds

The shared release downloader accepts slash-separated release tags (for example,
release/v1.2.3) but refuses parent traversal, leading/trailing slashes and URL
control characters. Asset filenames remain single path components. Archives are
streamed with a 64 MiB ceiling before publication and must still match the pinned
SHA-256; oversized or corrupt responses are removed rather than reused. This
covers tool archives larger than the former 32 MiB ceiling without relaxing
integrity, authentication or the single wall-clock retry budget. The narrow
regression command is python3 -m unittest discover -s tests -p test_release_download.py.

### Verified pre-baked binaries

The actionlint, sccache and gitleaks installers may reuse their fixed
/usr/local/bin candidate only after copying it privately, verifying the exact
executable SHA-256 below, and checking the exact pinned version before publishing
that copy. Hash mismatch is detected before the candidate is ever executed.
Missing, unreadable, changed or wrong-version candidates fall back to the same
checksum-pinned release archive installation; PATH discovery is not trust.
Never replace a digest with a version-only check to recover an image mismatch.

These executable digests were extracted from the existing SHA-256-verified
release archives via the authenticated release asset API on 2026-11-08:

| Tool / Linux architecture | Exact version output (first line) | Executable SHA-256 |
| --- | --- | --- |
| actionlint / amd64 | 1.7.12 | c872d6db8c6bf83a8eaa704fc93999f027d55dffbc63b8a6abdccb47df5f4cd4 |
| sccache / amd64 | sccache 0.18.0 | 973cb15f6a986d84ca334bbed3bbe2eb8f1ee8fd81bf9e115b8539a293bf8d59 |
| gitleaks / amd64 | 8.30.1 | 88f91962aa2f93ac6ab281d553b9e125f5197bbbce38f9f2437f7299c32e5509 |
| gitleaks / arm64 | 8.30.1 | 00e91bbe655bd7c47753e8cfe61cb76ea1a5d7e7702fe161ee40102b46b3823b |

On a tool upgrade, verify the release archive against its pin first, derive the
executable digest from that archive's named executable member, then update both
identities together. The archive digest is not the executable digest. ARM64
bytes were verified from their pinned archive; version execution requires an
ARM64 runner. Offline regressions in test_workflow_lint_release.py and
test_release_download.py exercise all three consumer paths with both zero-network
reuse and independent digest/version mismatches that fetch the verified asset.

## Build once, run hash partitions

Leave partitions at zero for the original ci-test / cargo test gate.
With 1–64 partitions, nextest replaces that gate (test-args and
test-exceptions apply only to cargo test). Keep the caller's contents: read
and id-token: write permissions. For example, add to the existing call:

~~~yaml
with:
  partitions: 4
  packages: server worker
  nextest-profile: default
  filterset: 'not test(/manual_/)'
  runtime-bins: server worker
  postgres: true
  fixture: scripts/fixtures.sh
  extra-env: '{"APP_CONSOLE":"stub","NEXTEST_TEST_THREADS":"3"}'
  doctests: true
~~~

Use the Cargo workspace root. Package and binary names are space-separated;
empty packages selects the workspace. The producer compiles extra binaries
in the dev profile and publishes them beside the nextest archive in one
run-store bundle (8 GiB packed limit on both ends, 64 MiB parts, or 16 MiB with `retain-archive: true`).
Each shard checks out the same sources, restores target/debug binaries on
PATH, optionally starts a loopback-only server (DATABASE_URL), runs the
workspace-relative Bash fixture, then runs the archive without a Rust build.
Write additional fixture variables to GITHUB_ENV. An empty shard fails;
choose a count appropriate for the filtered suite. Doctests adds a separate
Cargo job with the same packages and features. Use only non-secret application
strings in extra-env, never production credentials.

For large test bundles where transfer dominates the suite, set `local-partitions: true`
with a positive partition count. The same producer uses nextest binary metadata
instead of uploading or extracting an archive. All hash partitions run concurrently,
share the checkout, target directory and one fixture invocation, and must each run
nonempty and pass. Use only for concurrency-safe suites: nextest test groups and
`NEXTEST_TEST_THREADS` limits apply **per partition**, not across processes. Size
the latter via `extra-env` accordingly. PostgreSQL isolation and retained archives
require the default distributed placement.

For a private repository, private-registries accepts the JSON registry array
from prime-private-cargo with Broker trust-policy and repository required
for every entry. Bind ci-name to the appropriate event and called workflow
in Access. Use an authenticated sparse GitHub Raw index whose download path is
under the same index root. Grant only to trusted code: Cargo reads repository
configuration during fetch. Fork PRs and unlocked fetches are rejected. The
build and docs jobs fetch with --locked, revoke registry grants and continue
offline before clippy or compilation. Registry credentials are never sent to
partitions. Set git-deps and its App secrets separately for private git URLs.
