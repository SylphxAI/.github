# setup-keel-tools

`.github/actions/setup-keel-tools` puts the two tools a Keel title's web pack
needs on `PATH`:

- `keel`, installed from the exact registry version when `KEEL_PIN` is `x.y.z`,
  or built from source when it is a full commit. `keel pack` is
  the only packer, and the shell it writes must be the one the title was
  migrated against, so the CLI is never taken from another revision.
- `wasm-bindgen`, at the version the title's `Cargo.lock` pins for the
  `wasm-bindgen` crate; the CLI and the crate must match exactly.

Each tool has a separate cache under `$RUNNER_TEMP/keel-tools`, keyed by
runner OS and arch, the installer's hash and that tool's version (plus
`features` for Keel). Moving a Keel pin reuses a present/restored wasm-bindgen cache; changing the
wasm-bindgen version reuses Keel. Cache misses build the missing tools from source.
Each install carries a stamp written after success. Public/source Keel and
public wasm-bindgen caches are saved straight after installation. Private Keel
installs and their managed toolchain stay on the job runner; they are not saved
to Actions cache, which fork PRs can read from the base branch. The shared `bin` output exposes both tools and
their companion executables. A fully warm run logs `keel tools from cache`.

## Use

After checkout and the Rust toolchain (and `rust-sccache`, which speeds the
cold build):

```yaml
- uses: SylphxAI/.github/.github/actions/setup-keel-tools@<sha>
```

Inputs, all optional:

| Input | Default | Meaning |
| --- | --- | --- |
| `pin` | empty | Full source commit or exact `x.y.z`; empty reads `pin-file`. |
| `pin-file` | `KEEL_PIN` | File holding the full source commit or exact version. |
| `registry` | `auto` | `auto` selects crates.io through `0.1.7448` and `sylphx-private` above it. `sylphx-private` explicitly selects private for any version pin. |
| `wasm-bindgen` | `auto` | `auto` reads `cargo-lock`; `none` skips it; or an exact `x.y.z`. |
| `cargo-lock` | `Cargo.lock` | Lockfile read when `wasm-bindgen` is `auto`. |
| `keel-src` | empty | An existing Keel checkout at the pin to build from; empty clones SylphxAI/keel. |
| `features` | empty | Extra cargo features for the keel CLI; a title whose `keel.toml` encodes GPU textures needs `texture-encoder`. |
| `working-directory` | `.` | Directory holding `pin-file` and `cargo-lock`. |

Outputs: `bin` (the directory on `PATH`) and `cache-hit` (`true` when every
requested tool was restored from Actions cache; always `false` for private Keel).

A title that packs GPU textures sets `features: texture-encoder`, because
`cargo install` without it builds the keel CLI without that feature (a weight
one, `opt-level = 1` in Keel's workspace profile). Two shapes of the same pin
are two cache entries and two builds, so a title asks for the features all of
its pack jobs need rather than one shape per job.

This replaces each title's own copy: an inline `cargo install --path
.../crates/keel-cli` step, a local `.github/actions/keel-cli`, a separate
wasm-bindgen install step, or a `scripts/install-keel-tools.sh`. A title moves
by deleting its copy and calling this action at a pinned SHA.

## Registry versions

Write the exact engine version to `KEEL_PIN`. Versions through `0.1.7448`
install from crates.io; newer versions (including `0.1.7548`) install from
`sylphx-private`. A source SHA still builds from source. Registry installs run
`cargo install sylphx-keel-cli --version =<pin> --locked --registry <registry> --root ...`
and verify `keel --version` before stamping or exposing the binary. The shared
pin check separately verifies the manifest/lock registry, published packages
and source lineage.

For private versions, configure Cargo **before** calling this action:

```toml
# .cargo/config.toml under working-directory, or $CARGO_HOME/config.toml
[registries.sylphx-private]
index = "sparse+https://raw.githubusercontent.com/SylphxAI/cargo-index/main/"
credential-provider = "cargo:token"
```

Supply the job-scoped, contents-read credential for the index via
`CARGO_REGISTRIES_SYLPHX_PRIVATE_TOKEN` (use a `Bearer ` prefix with the
GitHub sparse index). Mint and mask it in the caller's authorized credential
step, not in this action. `working-directory`'s `.cargo/config` takes precedence
if both local filenames exist. Cargo also supports setting the index through
`CARGO_REGISTRIES_SYLPHX_PRIVATE_INDEX` and using a configured credential
provider. A missing or unreadable private registry fails the install; it never
tries crates.io for that version. Set `registry: sylphx-private` only if you
also want an older version resolved from private; it must exist there.

## Consumer proof and cache misses

The functional CI consumer moves only the Keel pin, restores only the known
wasm-bindgen fixture payload into an otherwise empty tools root, then requires
a second Keel build and no second wasm-bindgen build. It checks the exact
wasm-bindgen version, its companion executable and the Keel CLI. Offline tests execute those exact
workflow shell steps and confirm an extra wasm-bindgen build still fails.
They also execute the composite action's actual key shell across both pin
changes and verify each restore/save step uses the independent tool key/path.
The action's real cache restore/save steps still run; their external hit rate
is not a functional correctness assertion.

Queue run [41618406546](https://github.com/SylphxAI/.github/actions/runs/41618406546)
on 2026-11-03 saved a wasm-bindgen cache and immediately missed the same key,
failing the former service-hit-dependent assertion despite passing all 1,949
unit tests. It was not retried. The replacement uses a controlled restored
payload; the cause of the external miss is not established. The pinned
[actions/cache v4 contract](https://github.com/actions/cache/blob/0057852bfaa89a56745cba8c7296529d2fc39830/README.md#outputs)
(read 2026-11-03 10:35 UTC) defines a normal cache-miss outcome and recommends
installing missing dependencies. No cache service availability assumption
belongs in the tool-reuse regression.

## Managed release toolchain

After exposing the CLI and wasm-bindgen, the action runs `keel setup`. For
public versions and source pins it restores `~/.keel/tools` before setup,
then saves the tools immediately (before a title pack can
fail). This includes Binaryen's versioned `wasm-opt` and `wasm-split` install
and any Keel-managed wasm-bindgen prebuilt. It excludes home credentials,
locks, downloads and project data. A custom `KEEL_HOME` is respected.
The existing Rust toolchain action supplies rustup and the wasm target.

The cache is isolated by OS/architecture and keyed by the CLI and bindgen
pins; a restore prefix reuses unchanged tool versions across CLI upgrades.
`keel setup` checks the requested versions and provisions only missing tools,
checking the pinned Binaryen SHA-256 (or upstream wasm-bindgen/rustup-init
checksum) before extracting. A warm setup reports each tool as present and
makes no release request. Cold downloads retry transient failures with bounded
exponential backoff in Keel; checksum mismatch is never retried as a transfer.
The restore step logs `Keel release toolchain restored from cache` with its key.

Source CLI builds set `RUST_FONTCONFIG_DLOPEN=1` and
`FREETYPE2_NO_PKG_CONFIG=1`, so runners do not need fontconfig development
packages (Keel #6087).
