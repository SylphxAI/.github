# Verify a Silex library

```yaml
permissions:
  contents: read
  id-token: write
jobs:
  contracts:
    runs-on: sylphx-linux-standard
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        with:
          persist-credentials: false
      - uses: SylphxAI/.github/.github/actions/silex-verify@main
        id: proof
        with:
          module: src/charge.sx
```

The Linux x86-64 runner supplies `silexc`, `rust2silex` and `silex-verify`.
Pass one self-contained `.sx` file with `#[export_c]` functions and contracts.
The job checks proofs and translation validation on every build, links every
archive member, and does not execute caller code. For a build that needs the
outputs, use `SylphxAI/.github/.github/actions/silex-verify@main` after checkout
and consume `steps.<id>.outputs.directory` (`libmodule.a`, `.h`, `.rs`).

Cache access requires a job OIDC token. The gateway isolates tenants and write
scopes. `require-hit: true` is for the second job of a post-merge cache probe,
not a pre-merge gate. `benchmark: true` additionally translates a fixed Rust
fixture, proves it, links the generated Rust shim and checks all 65,536 inputs
against the Rust result. Timings are wall clock; an unchanged Cargo invocation
can skip compilation and does not do formal verification.
