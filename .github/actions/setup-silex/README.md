# setup-silex

Provides a verified `silexc` executable (and optional zero-Rust `stage2.elf`) on `PATH`, exports `SILEXC` (plus `SILEX_STAGE2` when present), and supports all three org distribution modes through one interface.

## CI usage (pick one)

### 1. Pre-baked runner compiler (default, zero secrets)
```yaml
- uses: SylphxAI/.github/.github/actions/setup-silex@main
```
Pin digest and exact version when required:
```yaml
- uses: SylphxAI/.github/.github/actions/setup-silex@main
  with:
    sha256: <64-hex>
    version: silexc <version>
```

### 2. Pinned GitHub Release asset (zero extra org secrets for same-repo assets)
Accepts a raw `silexc` binary or a deterministic tarball from `SylphxAI/silex/scripts/package-silexc-ci.sh` (`bin/silexc`, optional `bin/stage2.elf`, `SHA256SUMS`).
```yaml
- uses: SylphxAI/.github/.github/actions/setup-silex@main
  with:
    repository: SylphxAI/craton
    tag: ct-toolchain-4aca8c96
    asset-id: 938789661
    filename: silexc
    sha256: 061fee59f177f03398043cf7201df159832f81515a50b224ee12d4909298f6f2
```

### 3. Pinned `SylphxAI/silex` source build (replaces per-repo `prepare-silex` copies)
Private same-repo builds only; refuses public repos and fork PRs. Revokes the single-repo installation token (`DELETE /installation/token == 204`) before extracting or compiling, checks the uncompressed Git archive SHA-256, and exports `SILEX_INPUT` (`source.tar.gz`).
```yaml
- uses: SylphxAI/.github/.github/actions/setup-silex@main
  with:
    pin-file: crates/data-silex/compiler.pin
    app-id: ${{ vars.SYLPHX_BUILDER_APP_ID }}
    private-key: ${{ secrets.SYLPHX_BUILDER_PRIVATE_KEY }}
```

## Hosting `Dockerfile` pattern

- **Pure-`.sx` services (zero Hosting secrets, zero Rust, zero libc):** commit the reproducible `9–19 KiB` pure-`.sx` ELF + verify script, build static assets in a build stage if needed, and ship:
  ```dockerfile
  FROM scratch
  COPY server/<service>-sx /<service>
  USER 65532:65532
  ENTRYPOINT ["/<service>"]
  ```
- **Source-built engines needing private compiler input:** consume `$SILEX_INPUT` emitted by `setup-silex` via BuildKit `--mount=type=secret,id=silex-input,required=true` (or `--build-context silex-input=...`) instead of baking credentials or tokens into image layers.
