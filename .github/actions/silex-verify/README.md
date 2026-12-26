# Verify a Silex library

```yaml
permissions:
  contents: read
  id-token: write
jobs:
  contracts:
    uses: SylphxAI/.github/.github/workflows/silex-verify.yml@41e5b6c26186084cdb68a6c5a74d2dd89b4a81de
    secrets:
      builder-private-key: ${{ secrets.SYLPHX_BUILDER_PRIVATE_KEY }}
    with:
      module: src/charge.sx
```

The immutable workflow above verifies the Linux x86-64 runner's `silexc` and `rust2silex`
checksums first. A private internal caller without the exact pair can supply
the builder key above and `vars.SYLPHX_BUILDER_APP_ID` to read only pinned
private release assets (no source build). Never pass this key on fork events.
The standalone action expects the two binaries already on PATH.
Pass one self-contained `.sx` file with `#[export_c]` functions and contracts.
The job checks proofs and translation validation on every build, links every
archive member, and does not execute caller code. For a build that needs the
outputs, use `SylphxAI/.github/.github/actions/silex-verify@main` after checkout
and consume `steps.<id>.outputs.directory` (`libmodule.a`, `.h`, `.rs`).

Cache access requires a job OIDC token. The gateway isolates tenants and write
scopes. `require-hit: true` is for the second job of a cache probe. `benchmark: true` additionally translates a fixed Rust
fixture, proves it, links the generated Rust shim and checks all 65,536 inputs
against the Rust result. Timings are wall clock; an unchanged Cargo invocation
can skip compilation and does not do formal verification.
