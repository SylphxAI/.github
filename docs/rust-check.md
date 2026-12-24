# Remote cargo check (legacy immutable callers)

The dispatch workflow and starter are [retired](action-pin-drift-check.md#retired-apis).
Use [Rust CI](rust-ci.md) for new builds. The following describes the last
supported CLI contract for existing dispatch callers only.

`.github/workflows/rust-check.yml` was a reusable `cargo check` job: it
checks out a ref, installs the Rust toolchain the workspace pins (stable when it pins none), starts the
org's own sccache, runs `cargo check --locked` for the given packages
(optionally `--tests`), and prints cargo's output between `@@sylphx-check-begin` and
`@@sylphx-check-end`, then `@@sylphx-check-exit=<code>`.

It runs on `sylphx-linux-standard`, the class of a ready pull request; it does
not use the merge-gate class.

## Existing dispatch contract

The CLI dispatches `.github/workflows/sylphx-check.yml` in a caller repository:

    sylphx build check --repo ORG/REPO --ref my-branch -p my-crate [--tests]

The [`rust-sccache`](../.github/actions/rust-sccache/action.yml) action uses
BuildCache only. The job exchanges its GitHub OIDC identity for a short-lived
cache token and uses the `rustc` prefix inside the granted scope. When OIDC,
the gateway, or sccache is unavailable, the job compiles cold. A run on
BuildCache ends with `sccache --show-stats` in the summary, with a warning
if cache writes fail.

## Permissions the caller must grant

The reusable job requests `id-token: write` (with `contents: read`) so the
compile cache can use BuildCache. A reusable workflow cannot hold more
permission than its caller gives it, so a caller that moves its pin to a commit
with this requirement must grant `id-token: write` on the calling job (the
caller's `check` job, next to its `uses:`), or GitHub refuses to start the
workflow.

Inputs never reach a shell: they travel as environment variables and are
matched against a strict pattern first.

## Private git dependencies

A workspace that depends on private git repositories passes them as
`git-deps` (one `OWNER/REPO` per line) and its own reader App as
`GIT_DEPS_APP_ID` / `GIT_DEPS_APP_KEY`. For each owner the job mints a
read-only token for exactly those repositories and fetches through it; no
platform credential is involved. Without a toolchain file the check uses
stable; with `rust-toolchain(.toml)` it uses the pinned toolchain.

For a private Cargo registry, pass `registry`, `registry-owner` and
`registry-repository` with the same reader App secrets. The shared
`git-app-credentials` action scopes its Git header to that index repository and
its Cargo token to the named registry. It resets the index's inherited HTTP
header list before adding its single Authorization header, so a checkout that
persists its own credentials does not send duplicate headers. Other repositories'
headers and the caller's existing command-scoped Git settings remain intact.
Callers can still use `persist-credentials: false` to avoid storing the checkout
token in `.git/config`.

Git's [`http.extraHeader` contract](https://github.com/git/git/blob/0ffa3e35c7c82ab8d0de226149fb03b3f7674d05/Documentation/config/http.adoc)
(read 2026-11-06) defines an empty value as resetting the extra-header list.

## Private Keel / `sylphx-private` (sparse index)

In the caller's `jobs.check`, opt in as follows. Keep the existing dispatch
inputs and `run-name` so `sylphx build check` can follow the run.

```yaml
check:
  permissions:
    contents: read
    id-token: write
  uses: SylphxAI/.github/.github/workflows/rust-check.yml@3bbd7afab21f454b3646cc7f1d8b8e637e146273
  with:
    ref: ${{ inputs.ref }}
    packages: ${{ inputs.packages }}
    tests: ${{ inputs.tests }}
    workspace: ${{ inputs.workspace }}
    private-cargo: true
    private-cargo-trust-policy: ${{ vars.PRIVATE_CARGO_TRUST_POLICY }}
    private-cargo-ci-name: ${{ vars.PRIVATE_CARGO_CI_NAME }}
    private-cargo-access-org: ${{ vars.PRIVATE_CARGO_ACCESS_ORG }}
    private-cargo-setup-keel: true
```

Set `PRIVATE_CARGO_TRUST_POLICY` to the provisioned
`orgs/{org}/trust_policies/{policy}`. When using a tenant-managed Access policy,
set `PRIVATE_CARGO_ACCESS_ORG` to its canonical `org_…` ID and
`PRIVATE_CARGO_CI_NAME` to the declaration name. For static `[[ci]]`, omit the
Access org; the CI name defaults to the trust policy ID. The policy must
explicitly authorize the calling repository/workflow (including cross-org
callers) and grant contents-read on the index. `id-token: write` alone grants
no index access. Only use this workflow with trusted refs: Cargo executes
code from the checked-out tree, and the token is available to Cargo processes.

`private-cargo-repository` defaults to `SylphxAI/cargo-index`; set it to another
`OWNER/REPO` to serve the sparse index from that repository's `main` branch.
The resulting index URL must match the registry source in `Cargo.lock`. The
workflow authenticates the initial `config.json` probe and uses `cargo:token`
with a `Bearer` credential. For dependency resolution alone, omit
`private-cargo-setup-keel`. Enable it when the workspace needs tools: it reads
`KEEL_PIN` and `Cargo.lock` relative to `workspace`. Exact `x.y.z` pins install
from `sylphx-private`; a full 40-character commit builds that exact source
checkout. If the Keel source repo itself requires Git access, grant it separately
(e.g. `git-deps: SylphxAI/keel` with the reader App credentials). A sparse index
grant does not grant Git access to the Keel source repo.

Without a Broker policy, omit the three Broker inputs and explicitly pass
`secrets: { PRIVATE_CARGO_TOKEN: '${{ secrets.PRIVATE_CARGO_TOKEN }}' }` beside
`with:`. This must be a raw read-only GitHub token scoped to the index. A failed
Broker exchange never falls back to this secret. `registry` (the Git index
reader App mode) and `git-deps` can be used alongside sparse mode; give every
registry a distinct Cargo name.

### Multiple sparse registries in `rust-check.yml`

Pass `private-cargo-registries` as a JSON array, with names matching your Cargo
configuration and URLs matching the lockfile. Set `PRIVATE_CARGO_TOKENS` to a
JSON **secret**, such as `{"cubeage-private":"<raw contents-read token>"}`. Omit
the secret if all entries use Broker; omit `trust-policy` and the other Broker
fields for each entry with an explicit token. For Keel setup name the Keel
registry `sylphx-private`. You can instead keep the legacy `private-cargo: true`
inputs and list only the additional registries.

```yaml
jobs:
  check:
    permissions:
      contents: read
      id-token: write
    uses: SylphxAI/.github/.github/workflows/rust-check.yml@3bbd7afab21f454b3646cc7f1d8b8e637e146273
    with:
      private-cargo-setup-keel: true
      private-cargo-registries: >-
        [{"name":"sylphx-private","index":"sparse+https://raw.githubusercontent.com/SylphxAI/cargo-index/main/",
          "repository":"SylphxAI/cargo-index","trust-policy":${{ toJSON(vars.PRIVATE_CARGO_TRUST_POLICY) }},
          "ci-name":${{ toJSON(vars.PRIVATE_CARGO_CI_NAME) }},"access-org":${{ toJSON(vars.PRIVATE_CARGO_ACCESS_ORG) }}},
         {"name":"cubeage-private","index":"sparse+https://raw.githubusercontent.com/Cubeage/cargo-index/main/"}]
    secrets:
      PRIVATE_CARGO_TOKENS: ${{ secrets.PRIVATE_CARGO_TOKENS }}
```

### Custom workflows: `prime-private-cargo`

Use the action after checkout and before any Cargo command that accesses the
registry (including `setup-keel-tools`). Set `id-token: write` at job or
workflow scope if any entry uses Broker. This explicit-token example uses only
the one token scoped to the index:

```yaml
- uses: SylphxAI/.github/.github/actions/prime-private-cargo@main
  with:
    registries: >-
      [{"name":"sylphx-private","index":"sparse+https://raw.githubusercontent.com/SylphxAI/cargo-index/main/"}]
    tokens: ${{ format('{{"sylphx-private":{0}}}', toJSON(secrets.PRIVATE_CARGO_TOKEN)) }}
- uses: SylphxAI/.github/.github/actions/setup-keel-tools@main
  with:
    registry: sylphx-private
```

For Broker, use the same registry-definition JSON as in the multi-registry
example and omit `tokens` for Broker entries. The index must serve an HTTPS
`config.json` declaring `"auth-required": true` and an HTTPS `dl` endpoint.
Use trusted index and download endpoints: Cargo sends the registered read
credential when fetching both. The action masks credentials and exports the
index, token and per-registry credential provider to **subsequent steps in the
same job**. It seeds just `config.json`, not credentials, under
`${CARGO_HOME:-$HOME/.cargo}` using Cargo's current sparse-cache layout. Do not
share a Cargo cache that contains private packages with untrusted jobs.
