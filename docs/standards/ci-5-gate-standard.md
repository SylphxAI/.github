# Universal Company-Wide 5-Gate Proof-Grade CI Standard (`sylphx-ci-5-gate-v1`)

Machine-readable contract: [`policy/ci-5-gate-standard.json`](../../policy/ci-5-gate-standard.json)
Reusable entrypoint: [`.github/workflows/standard-ci.yml`](../../.github/workflows/standard-ci.yml)
Starter caller: [`workflow-templates/standard-ci.yml`](../../workflow-templates/standard-ci.yml)
Conformance checker: [`.github/actions/stack-conformance/ci_standard.py`](../../.github/actions/stack-conformance/ci_standard.py)

Every repository converges onto **ONE** fast, uncheatable CI standard and deletes ad-hoc, mock-only, and redundant workflows outside the standard. This document unifies [`docs/ci-ok.md`](../ci-ok.md), [`docs/app-fast-ci.md`](../app-fast-ci.md), [`docs/rust-ci.md`](../rust-ci.md), [`docs/migration-guard.md`](../migration-guard.md), [`docs/build-once-ci-policy.md`](../build-once-ci-policy.md), and [`docs/stack-conformance.md`](../stack-conformance.md) without introducing a parallel track.

## Three Orthogonal Enforcement Planes (Anti-Theater Law)

A static script cannot tell whether a test asserts meaningful behavior or whether a formal theorem is circular. To avoid replacing old CI bloat with new CI theater, this standard separates enforcement into three explicit planes:

1. **Plane 1 — Mechanical Enforcement (Zero-LLM, physically uncheatable invariants)**
   - Single reusable entrypoint (`uses: SylphxAI/.github/.github/workflows/standard-ci.yml@main`) and strict workflow-file allowlist (eliminates ad-hoc workflow sprawl physically). Note: GitHub Enterprise `workflow-lint` requires `@main` for first-party `SylphxAI/.github` references and 40-hex commit SHAs for third-party actions.
   - Shared CI harness (`.github/actions/rust-ci/postgres.sh` with `RLS_STRICT_ROLES=1`) provisions strictly separated `NOINHERIT NOSUPERUSER NOBYPASSRLS` roles (`fixture_app`, `fixture_xt`, `fixture_migrator` — giving schema `CREATE` strictly to `fixture_migrator` and `USAGE` only to `fixture_app`/`fixture_xt`) and **withholds superuser credentials from `$GITHUB_ENV`**. Repository tests never receive superuser or combined `app + xt` roles.
   - Hard ban on unregistered `#[ignore]` tests and zero-assertion empty test targets (enforced via `ci-test`).
   - Lean 4 compiler (`lake build`) plus exact unique theorem-set `#print axioms` audit (`{propext, Classical.choice, Quot.sound}` only) and lexer-backed ban on `sorry`, `admit`, `axiom`, `unsafe`, `implemented_by`, `extern`, and `partial def`.
   - Physical runtime latency and lock budgets (`no_heavy_cpu_in_open_pg_write_tx`, `no_multi_table_access_exclusive_lock`).
2. **Plane 2 — Semantic Enforcement (`Builder != Judge`, Zero-Context Frontier LLM Red-Team Gate)**
   - Static scripts **cannot** detect hollow mocks, circular proofs, or business-logic flaws. (For example, Lean 4 compiled 29 theorems with `0 sorry` on `SylphxAI/anyagents#1825`, while an independent zero-context blind red-team review caught circular Theorem 3D.)
   - PRs remain **`--draft`** until an independent zero-context adversarial LLM Red-Team review (`Builder != Judge`) returns **`PASS`**. Semantic review is recorded separately from mechanical `ci-ok`; a green script never substitutes for semantic soundness.
3. **Plane 3 — Post-Deploy Physical Truth**
   - Real built-artifact black-box E2E followed by a post-deploy **1-SQL Live Production Invariant Probe** (`violating_rows == 0`).

## The 5 Canonical Gates

| Gate | Job ID | Target Budget | Runner | Required Contract |
| --- | --- | --- | --- | --- |
| 1 | `static-and-policy` | `<=60s` (1 job) | `sylphx-linux-control` | Compile/typecheck, `fmt`, strict lint (`clippy -D warnings` / `biome`), module/hexagonal dependency boundaries, expand-contract SQL safety, zero secrets, **and CI Standard Conformance Check** (strict workflow allowlist + 5-Gate structure). Gates all heavy builds. |
| 2 | `formal-proofs` | `<=60s` | `sylphx-linux-standard` | Three-stage `formal = "lean4"`: **Stage A** machine-checked Lean 4 proofs (`formal/*/verify.sh`, `0 sorry`, standard axioms only `{propext, Classical.choice, Quot.sound}`) + **Stage B** AWS Cedar-style compiled Lean 4 differential oracle against real production Rust/TS (`10,000+` seeded transitions + mutation-kill) + **Stage C** white-box real-Rust symbolic verification (**AWS Kani** `#[kani::proof]` for money/auth/custody/core state-machine crates + **Charon + Aeneas** Rust-to-Lean-4 extraction track). Core repos mandatory; non-core repos opt out via `[ci] formal = "none"` + non-empty `formal_reason`. |
| 3 | `real-contracts` | `<=5m` | `sylphx-linux-large-main` (`main`) / `sylphx-linux-large` (PR/MQ) | Real PostgreSQL 18 with strictly separate `NOSUPERUSER NOBYPASSRLS` roles (`*_app`, `*_xt`, `*_migrator`). **Hard ban on `IN ROLE *_app, *_xt` combined roles and superuser RLS tests.** Zero unregistered `#[ignore]` tests. Mandatory adversarial negative matrix: cross-tenant, expired/forged future tokens, revoked grants, replay. |
| 4 | `scale-and-chaos` | `<=4m` | `sylphx-linux-large-main` (`main`) / `sylphx-linux-large` (PR/MQ) | Deterministic Simulation / Fault-Injection Testing (random kills, dropped events, clock skew, 409 lock contention -> `0` invariant violations) + production-scale CPU/latency/lock budgets (zero heavy CPU inside open PG `write_tx`, zero multi-table `ACCESS EXCLUSIVE` locks). |
| 5 | `e2e-and-live-truth` | `<=5m` / post-deploy | `sylphx-linux-standard` | Real built-artifact black-box E2E + post-deploy 1-SQL Live Production Invariant Probe (`violating_rows == 0`). |

## Gate 2: Three-Stage `formal = "lean4"` Standard (Lean 4 + Cedar Oracle + Kani White-Box)

Standalone shadow-model Lean 4 proofs suffer from **Model-Code Drift**: a bug or refactor in production Rust or TypeScript will not fail a disconnected proof. Randomized differential fuzzing alone can also miss needle-in-a-haystack branches (such as `if a == 7777777`). To close both gaps without proof theater, `formal = "lean4"` is standardized into three stages:

### Stage A — Mathematical Proof (`formal/verify.sh` or `formal/*/verify.sh`)

- Toolchain: `leanprover/lean4:v4.37.1`, `Init`/`Std` only, `0 sorry`, and standard axioms only (`{propext, Classical.choice, Quot.sound}`).
- Install toolchains via atomic pinned downloads (`curl` to temp file + `sha256sum -c` + atomic `mv` / backup swap); avoid large (`~661 MB`) `actions/cache` uploads of Lean toolchains.
- Every `formal/verify.sh` / `formal/*/verify.sh` must enforce hardened integrity checks:
  1. Reject `formal` and `.lake` symlinks *before* skipping `.lake` during file discovery.
  2. Enforce an exact `lakefile.toml` allowlist and strict JSON parsing (reject symlinks and duplicate keys).
  3. Reject `s!"` / `m!"` / `f!"` string interpolation in spec/proof modules **during** lexing (before strings are stripped, so `{...}` can never smuggle code), emit a space when a block comment closes (no `unsafe/-x-/def` token gluing), then ban meta/IO escapes in spec/proof modules: `{Lean, IO, Lake}` imports, `Init`-exported `IO.*`, `dbg_trace`, `opaque`, `sorry`, `admit`, `axiom`, `unsafe`, `implemented_by`, `extern`, `partial`, `native_decide`, `sorryAx`, `#eval`, and metaprogramming keywords. The only `IO` exception is the Stage B oracle entrypoint (`Main.lean`, `def main : IO Unit`), which must not be imported by any spec/proof module.
  4. Require an exact 1-to-1 unique `#print axioms` match across all declared theorems/lemmas.

### Stage B — Code-Linked Differential Oracle (`lake build <oracle>`)

- Add a minimal executable Lean 4 CLI oracle (`lake build <oracle>`) that reads JSON/NDJSON state+event transitions on stdin and prints the proved Lean 4 next-state/decision on stdout.
- Run a real production differential test harness (`10,000+` deterministic seeded randomized transitions plus edge cases) executing the **actual production Rust or TypeScript functions** and asserting bit-for-bit output equivalence against the compiled Lean 4 oracle in CI.
- **Fail-closed execution contract (never silent-skip green)**:
  - For Rust crates, gate the differential test target via `required-features = ["lean-oracle"]` (defining `lean-oracle = []` under `[features]` — zero breakage on default `cargo test`, zero hidden `#[ignore]`).
  - Inside the differential test harness, **always fail closed (`panic!` / `.expect(...)`)** if the compiled Lean 4 oracle binary is missing (never silently `return;` green with `0` verified transitions).
  - Inside `verify.sh`, run `lake build <oracle>` first, then invoke the differential test harness directly (e.g., `cargo test --locked -p <crate> --features lean-oracle --test <harness>`) so every `verify.sh` run proves **both** Stage A theorems and Stage B production-code conformance atomically. Only an explicit `--lean-only` flag may skip the harness; unknown arguments exit non-zero.
- **Mutation-kill discipline**: verify uncheatability by mutating one guard or operator (`<` -> `<=` or dropping a boundary check) in the **real production code** and confirming the differential test fails immediately.
- **Optional manifest opt-in (`sylphx.toml`)**: repositories that wire a Stage-B bridge declare both keys together (`[ci] formal_oracle` under `formal/` excluding `/.lake/`, and `[ci] formal_differential_test` outside `formal/`); omitting both keys preserves full backward compatibility for existing `formal = "lean4"` and `formal = "none"` repositories.
- Plane 1 (`ci_standard.py`) validates manifest pairing, safe normalized repo-relative paths, non-`none` formal mode, that `formal_oracle` sits inside a suite with its own `lean-toolchain`, and file existence in the committed Git tree (it reads Git blobs and never follows symlinks; runtime symlink rejection is Stage A `verify.sh`'s job); Plane 2 (independent zero-context red-team review) checks that the oracle and harness are non-vacuous and kill real mutations.

### Stage C — White-Box Real-Rust Symbolic Verification (AWS Kani + Charon/Aeneas)

- **Why Stage C is required**: Stage-B random differential testing catches broad semantic drift, but cannot exhaustively trigger sparse point branches (e.g., `if amount == 7777777`). **AWS Kani** (`#[kani::proof]`) model-checks the **actual compiled Rust MIR** via SMT/CBMC over **all** reachable inputs within unwind bounds.
- **Required crate domains**: `money`, `auth`, `custody`, and core state-machine Rust crates.
- **What Kani must prove**: absence of hidden/divergent branches, panic-freedom (`unwrap`/`expect`/indexing), integer overflow/underflow freedom, and bounds safety on real production Rust entrypoints.
- **Fail-closed & mutation-kill discipline**: never silently skip Kani harnesses when `cargo-kani` is absent; verify uncheatability by injecting a hidden branch (e.g., `if a == 7777777`) or boundary flip and confirming Kani produces a counterexample and fails immediately.
- **Zero-duplication extraction track (`Charon + Aeneas`)**: for pure, zero-I/O Rust modules, prefer evaluating **Charon + Aeneas** extraction to translate real Rust directly into Lean 4 — eliminating manual spec translation and keeping one single source of truth.
- **Optional manifest opt-in (`sylphx.toml`)**: repositories declaring a Stage-C Kani harness set `[ci] formal_kani = "<path-to-harness.rs>"` (normalized repo-relative `.rs` path outside `formal/`, committed in the Git tree, forbidden when `[ci] formal = "none"`). Omitting `formal_kani` keeps full backward compatibility for existing repos.

### Test Pruning Rule (Zero Duplication)

Once a pure domain module is protected by a Stage-B Lean 4 Differential Oracle, agents **SHOULD prune redundant hand-written combinatorial logic unit tests** covering the same transition space:

- **Keep** `3–5` readable example tests that document intended domain behavior for human reviewers.
- **Keep ALL real-dependency boundary tests**: real PostgreSQL 18 3-role RLS/migration contracts, Kubernetes/cluster contracts, DST/chaos fault-injection tests, and built-artifact black-box E2E tests.
- **Prune** repetitive hand-enumerated branch/matrix unit tests that duplicate invariants already proved in Stage A and differentially fuzzed on `10,000+` seeded cases in Stage B.

## Single Required Gate, Speed Budgets & Runner Routing

- **Single required status check**: top-level `ci-ok` (`if: always()`, `needs: [gates]` in caller `ci.yml` via `SylphxAI/.github/.github/actions/ci-ok@main`), while `standard-ci.yml` publishes inner `gates-ok` over all 5 gate jobs. This guarantees branch rulesets and `tree-verified-check` always observe exact check name `ci-ok` (never nested `ci / ci-ok`).
- **End-to-end speed budgets**: `<=8m` p95 on PRs (`480s`), `<=10m` p95 on Merge Queue (`600s`).
- **Affected-only diffs**: `ci-range` scopes heavy lanes to changed packages/crates only.
- **Runner routing**:
  - Control/policy/verdict (`static-and-policy`, `ci-ok`): `sylphx-linux-control`
  - `push` to `main`: `sylphx-linux-large-main` (isolates trunk from PR contention)
  - `merge_group`: canonical `sylphx-linux-large` (retired `-merge` aliases forbidden)
  - Playwright / non-Rust / Gate 2 Lean checks: `sylphx-linux-standard`
  - `static-and-policy` gates every heavy build job (`needs: static-and-policy`).
- **Coalesced `push` concurrency**: stable workflow-and-ref concurrency group (`${{ github.workflow }}-${{ github.event_name }}-${{ github.event.pull_request.number || github.ref }}`) with `cancel-in-progress: ${{ github.event_name == 'pull_request' }}` so active trunk verification finishes while redundant queued pushes coalesce.

## Workflow Filename Allowlist

Standard consumer repositories may only contain:
- Universal: `ci.yml`, `red-main.yml`
- Optional declared classes (set in `policy/ci-5-gate-standard.json` or `sylphx.toml` `[ci] classes = [...]`):
  - `release`: `release.yml`
  - `post_merge_verify`: `verify.yml` and `parity_capture`: `parity-capture.yml` (separate reviewed Luzzy profiles only)
  - `pages`: `pages-publish.yml`
  - `npm`: `publish-npm.yml`
  - `keel_consumer`: `keel-pin-check.yml`, `keel-repin.yml`
- Distinct OIDC image-publisher workflows (declared explicitly in `sylphx.toml` `[ci] image_publish_workflows = [...]` so separate image identities preserve cryptographic OIDC `workflow`/`job_workflow_ref` uniqueness):
  - Allowed filename patterns: `*-image.yml`, `vcs-bench-tools.yml`, `docker-publish.yml`
  - Must trigger only on `push`, `workflow_dispatch`, or `release` (no `pull_request` / `merge_group` / `schedule`)
  - Must invoke `SylphxAI/.github/.github/workflows/image-lane.yml@main` (or an exact 40-hex commit SHA); optional `if:` guards may contain only conjunctions of protected-main predicates (`github.ref == 'refs/heads/main'`, `github.ref_protected`, `github.event.repository.private`, `github.event_name == 'push'|'workflow_dispatch'|'release'`, `github.repository_id == '<digits>'`).
  - Only dependent Sigstore attestation jobs (strictly `permissions` subset of `{attestations: write, id-token: write, contents: read}` containing `attestations: write`, no `env`/`container`/`services`/`continue-on-error`) are permitted alongside image-lane jobs — either inline steps consisting **exclusively** of `actions/attest@<40-hex>` (no `if:` or `run:`) or a caller of `SylphxAI/.github/.github/workflows/image-attest-lane.yml@main` (or pinned 40-hex SHA; no `steps:`/`secrets:`/`runs-on:`, optional protected-main `if:`). Duplicate YAML keys, anchors, aliases, merge keys, and top-level `env`/`defaults`/write permissions fail closed.
- Distinct broker-pinned SDK publisher workflows (declared explicitly in `sylphx.toml` `[ci] broker_publish_workflows = ["publish-sdks.yml"]` to preserve Access/Spiron trust-policy workflow pins):
  - Strictly manual `workflow_dispatch`-only triggers (no `push`, `pull_request`, `merge_group`, or `schedule`)
  - Explicit top-level `permissions` (`{}` or read/none mapping; never omitted, `null`, or `write-all`), zero top-level `env`/`defaults`, strict YAML loader, no reusable `uses:`/`secrets:` jobs, zero job/step `continue-on-error`, zero retired `-merge` aliases
  - Job-level `permissions` strictly scoped: broker jobs (`broker-write-token@main`) allow `{contents: read, actions: read, id-token: write}`; GitHub Packages npm sibling jobs (`actions/setup-node@<40-hex>` with `registry-url: https://npm.pkg.github.com`) allow `{contents: read, actions: read, packages: write}`; all other jobs strictly `read`/`none`
  - Must invoke `SylphxAI/.github/.github/actions/broker-write-token@main` in at least one active (non-falsy `if:`) job step.
- Distinct crates.io OIDC trusted-publisher workflows (declared explicitly in `sylphx.toml` `[ci] crates_publish_workflows = ["publish.yml"]` to preserve crates.io trusted-publisher filename bindings):
  - Allowed triggers: `push` (strictly `branches: [main]` and/or `tags: [v*]`, no bare/wildcard push) and `workflow_dispatch`
  - Explicit top-level `permissions` (`{}` or read/none mapping; never omitted, `null`, or `write-all`), zero top-level `env`/`defaults`, strict YAML loader, no reusable `uses:`/`secrets:` jobs, zero job/step `continue-on-error`, zero retired `-merge` aliases
  - Job-level `permissions` strictly scoped: `id-token: write` and optional `contents: write` (or `contents: read`) are allowed **only** on jobs bound to `environment: crates-io` invoking an active pinned `rust-lang/crates-io-auth-action@<40-hex>` step with non-falsy `if:`; all other jobs strictly `read`/`none`.
- Distinct Money catalogue OIDC workflows (declared explicitly in `sylphx.toml` `[ci] money_catalogue_workflows = ["money-catalogue.yml"]` to preserve `kernel/access/tenant-manifest.toml` workflow-path federation bindings):
  - Exact filename `money-catalogue.yml` (no wildcards or duplicates)
  - Allowed triggers: `push` (strictly `branches: [main]` or `[master]`, no bare/wildcard push), `pull_request` (only when every OIDC job explicitly guards `github.event_name != 'pull_request'`), and `workflow_dispatch`
  - Explicit top-level `permissions` strictly subset of `{contents: read, id-token: write}` (or read/none); zero top-level `env`/`defaults`, strict YAML 1.2 loader (unquoted lowercase `true`/`false` only, incl. explicit `!!bool` tags; no anchors/aliases/merge keys/duplicate keys), no reusable `uses:`/`secrets:` jobs, zero job/step `continue-on-error` (strictly `false`), zero retired `-merge` aliases, and required top-level `concurrency` (plus any job-level `concurrency`) with a static group base (`^[A-Za-z0-9._:/-]+$`) and `cancel-in-progress: false`
  - With `pull_request` or `workflow_dispatch.inputs.verify_only`, use **only** the workflow lock. Append exactly this suffix to the existing static apply group (shown for `money-catalogue`):

    ```yaml
    concurrency:
      group: money-catalogue${{ (github.event_name == 'pull_request' || (github.event_name == 'workflow_dispatch' && inputs.verify_only == true)) && '-read' || '' }}
      cancel-in-progress: false
    ```

    GitHub can replace a pending run even without cancellation. PRs and read-only dispatches must not displace a pending apply. Keep preview and production together; use a boolean `verify_only` defaulting to true, guard applies with `inputs.verify_only != true` and verification with dispatch and `inputs.verify_only == true`. Without either trigger/input retain a static group.
  - Every OIDC job (`id-token: write`) uses pure allowlists: job keys limited to `{name,if,needs,permissions,runs-on,timeout-minutes,concurrency,env,steps}`; `job.env` limited to policy `allowed_job_env_keys` (`ACCESS_NAME` validated on every OIDC job that sets it); step keys limited to `{name,id,uses,with,run,timeout-minutes,continue-on-error}` (no `step.env`/`step.if`/`working-directory`/`shell`); `step.uses` limited to 40-hex SHA-pinned `allowed_oidc_actions` with per-action `with:` allowlists (`actions/checkout` requires explicit `with.persist-credentials: false`); `step.run` limited strictly to `apply_script_pattern` or `verify_script_pattern` (never mixed in one job); `if:` guarded at top-level `&&` (no top-level `||`, no mixed `${{ ... }}`, never literal `false`) with `github.ref == 'refs/heads/main'|'master'`; cross-declaring `money-catalogue.yml` in other publish allowlists is forbidden.
  - A full 40-hex SHA pin on SylphxAI/.github/.github/actions/money-catalogue-apply or money-access-verify can replace the respective script. Offline test-only calls require read-only jobs and never count as apply. The shared verify matrix requires dispatch and protected-ref guards and must match both apply declarations.
- Opt in separately with [ci] money_access_refusal_workflows = ["money-access-refusal.yml"]. Only workflow_dispatch, a protected-ref-guarded verify job, EXPECT_REFUSAL: 'true', optional pinned checkout without persisted credentials and the pinned shared verify action are allowed. The preview and production rows must reverse two distinct environments in one project. When both workflows are declared, their prefixes, environments and other-repository declaration must match.
  - The trusted repository identity selects exact `EXPECTED_REF` and `EXPECTED_SCOPES` for both matrices (same value in both rows): `refs/heads/main` and `billing:read,billing:write,billing:licence_keys.approve` except `SylphxAI/repomap` requires only `billing:read,billing:write` and `SylphxAI/pixzy` requires `refs/heads/master`. Pixzy can retain the catalogue’s `verify-preview` and `verify-production` wallet checks with reciprocal literal bindings and `sylphx-linux-standard`. Its refusal workflow still requires the pinned shared action, not local code.
- Distinct remote `cargo check` caller workflows (declared explicitly in `sylphx.toml` `[ci] rust_check_workflows = ["sylphx-check.yml"]` per `docs/rust-check.md`, dispatched by `sylphx build check`):
  - Exact filename `sylphx-check.yml` (no wildcards, duplicates, or cross-declaration in other allowlists)
  - Strict YAML 1.2 loader; top-level keys limited to `{name,run-name,on,permissions,jobs}`; `run-name` static or `sylphx-check ${{ inputs.request }}`; `permissions` strictly `{contents: read}`; trigger strictly `workflow_dispatch` with allowlisted `string|boolean` inputs `{ref,packages,tests,workspace,request}`
  - Strictly one job `check` with keys limited to `{name,permissions,uses,with}` (no `steps`/`runs-on`/`env`/`secrets`), `permissions` containing `contents: read` within `{contents: read, id-token: write}`, `uses` strictly `SylphxAI/.github/.github/workflows/rust-check.yml@main` (or pinned 40-hex SHA), and each `with.<k>` strictly `${{ inputs.<k> }}` for `{ref,packages,tests,workspace}`.
- AMO metadata sync is disabled by default (empty list). Only `[ci] amo_metadata_workflows = ["amo-metadata.yml"]` opts in.
  - Manual dispatch only, with a required boolean `apply` defaulting to false. One main-only `sync` job, contents read only, static concurrency group, `sylphx-linux-standard` and a 1–5 minute timeout.
  - SHA-pinned checkout without persisted credentials and setup-node with an exact Node version and package-manager caching disabled. Run the AMO unit test, then offline preview, then apply only on explicit opt-in. Only that last step receives `AMO_JWT_ISSUER` and `AMO_JWT_SECRET`.
- Distinct post-deploy IndexNow submission callers (declared explicitly in `sylphx.toml` `[ci] indexnow_workflows = ["indexnow.yml"]`, delegating to shared `.github/workflows/indexnow.yml`):
  - Exact filename `indexnow.yml` (no wildcards, duplicates, or cross-declaration in other allowlists)
  - Strict YAML 1.2 loader; top-level keys limited to `{name,on,permissions,jobs}`; static `name`; `permissions` strictly `{contents: read}`; no workflow lock; triggers `check_run` (`types: [completed]`) and/or `workflow_dispatch` (strictly required string input `sha`)
  - Move the static `concurrency` group and `cancel-in-progress: false` under `jobs.submit` so unrelated checks cannot replace a queued submission. For `check_run`, filter before locking: require the check event, app ID `1299545` or slug `sylphx-ai`, `success`, and the Sylphx Production name prefix/marker as in the shared workflow (or a site-specific Production prefix). When dispatch is enabled use `github.ref == 'refs/heads/main' && (github.event_name == 'workflow_dispatch' || (<check conditions>))` (substitute `master` where applicable).
  - Strictly one job `submit` with keys limited to `{name,if,permissions,concurrency,uses,with}` (no `steps`/`runs-on`/`env`/`secrets`), static `name`, `permissions` strictly `{contents: read, checks: read}`, `uses` strictly `SylphxAI/.github/.github/workflows/indexnow.yml@main` (or pinned 40-hex SHA), `if:` guarded at top-level `&&` with `github.ref == 'refs/heads/main'|'master'` (and reusable workflow re-verifies `github.ref`, `app.id == 1299545`, `conclusion == 'success'`, `sylphx/deploy (.../Production · ...)`, and `^[0-9a-f]{40}$` on `sha`), and `with.sha` matching the enabled trigger(s).
- `SylphxAI/.github` (`org_control_workflows`, top-level immutable policy key — cannot be requested via `[ci] classes`): exact 20 org-control workflows listed in `policy/ci-5-gate-standard.json`.

Any workflow file or stray script (`.py`, `README.md`, etc.) outside the approved allowlist fails closed under `enforce` mode, and any **newly added** non-standard file fails closed immediately even under `staged` mode.

## Repository Manifest (`sylphx.toml`) & `#[ignore]` Registry

```toml
[ci]
standard = "5-gate"
classes = ["release"]        # optional: release, pages, npm, keel_consumer
image_publish_workflows = ["vcs-bench-tools.yml"] # optional: distinct OIDC image-lane publishers
broker_publish_workflows = ["publish-sdks.yml"]   # optional: distinct broker-pinned SDK publishers
crates_publish_workflows = ["publish.yml"]        # optional: crates.io OIDC trusted publishers
money_catalogue_workflows = ["money-catalogue.yml"] # optional: OIDC-pinned Money catalogue apply
rust_check_workflows = ["sylphx-check.yml"]       # optional: sylphx build check caller
indexnow_workflows = ["indexnow.yml"]             # optional: shared IndexNow caller
formal = "lean4"             # or "none" (non-core repos only)
formal_reason = "..."        # required when formal = "none"
# Optional Stage-B differential bridge (declare both together; omit if not yet bridged):
# formal_oracle = "formal/example-oracle/Main.lean"
# formal_differential_test = "crates/example/tests/differential_oracle.rs"
# Optional Stage-C white-box AWS Kani harness (outside formal/, .rs file):
# formal_kani = "crates/example/src/kani_proofs.rs"
```

Temporary `#[ignore]` tests are prohibited unless registered in `.github/ignored-tests.json` with a non-empty `reason`, ISO `reviewed_at`, and ISO `expires_at` (`1..=90` days):

```json
{
  "schema_version": 1,
  "entries": [
    {
      "path": "crates/example/src/foo.rs",
      "test": "test_name",
      "reason": "Tracking issue / concrete blocker",
      "reviewed_at": "2026-12-21",
      "expires_at": "2027-01-20"
    }
  ]
}
```

## Staged Rollout (Zero Day-1 Breakage)

- **Forward-only ratchets active immediately on all repos**: newly added `IN ROLE *_app, *_xt`, `*_app`/`*_xt` `SUPERUSER`/`BYPASSRLS`, `ci-env` superuser URLs, Lean `sorry`/`admit`/`axiom`/`unsafe`/`implemented_by`/`extern`, and unregistered `#[ignore]` tests fail closed immediately.
- **Wave-1 `staged` repos** (`policy/ci-5-gate-standard.json` `rollout.staged_repos`): inherited bloat workflows do not break active PRs on day 1, **but any newly added ad-hoc workflow outside the allowlist fails closed immediately**.
- **Flip to `enforce`**: as each repo converges and deletes its bloat workflows, add it to `rollout.enforced_repos` (or set `[ci] standard = "5-gate"` in `sylphx.toml`) in the same PR.

Audit any repository locally:

```sh
python3 .github/actions/stack-conformance/ci_standard.py check \
  --repo /path/to/repo --mode enforce --repository SylphxAI/<repo>
```

Audit Lean `#print axioms` output in Gate 2:

```sh
python3 .github/actions/stack-conformance/ci_standard.py check-lean-axioms \
  --theorems theorem_a theorem_b < axioms.out
```

`--theorems` is mandatory and non-empty so an empty audit output can never pass vacuously. In `standard-ci.yml`, `SylphxAI/.github` is sparse-checked out at `ref: ${{ job.workflow_sha }}` and moved out of `$GITHUB_WORKSPACE` into `$RUNNER_TEMP/sylphx-ci-standard`; `PyYAML==6.0.4` is installed into an isolated `$RUNNER_TEMP` directory and passed via `PYTHONPATH`. Gate 5 live probes default to `live-probe-post-merge-only: true` (restricted strictly to `push` on `refs/heads/main` and `workflow_dispatch`).

## Standard-Evolution Law

Never add ad-hoc per-repo CI. When a real verification gap is discovered, upgrade the shared standard (`docs/standards/ci-5-gate-standard.md`), schema (`policy/ci-5-gate-standard.json`), reusable workflow (`.github/workflows/standard-ci.yml`), and conformance checker (`ci_standard.py`) in `SylphxAI/.github` so every repository inherits the upgrade automatically.

## Wave-1 11-Repo Convergence Matrix (Live Audit `2026-12-21`)

| Repo | Classes | Formal Required | Workflows Observed | Non-Standard Entries to Retire / Fold | Known Cheated Fixtures / `#[ignore]` Debt |
| --- | --- | --- | ---: | --- | --- |
| `SylphxAI/sylphx` | `release` | Yes | 39 | 37 (`README.md`, 20+ `*-image.yml`, `verify.yml`, `actions-cache-door-readback.yml`, `ai-live-journeys.yml`, `celld-*`, `device-farm-canary.yml`, `flint-*`, `foundation-k8s-sync.yml`, `linux-2xlarge-runner-canary.yml`, `macos-*`, `migration-guard.yml`, `mirror-publish.yml`, `product-journeys.yml`, `quarantine-expiry.yml`, `regenerate*.yml`, `registry-versions.yml`, `release-clients.yml`, `s3-conformance.yml`, `sdk-msrv.yml`, `valkey-rotation.yml`, `wal-serve.yml`, `circuit-breaker-audit.yml`, `dependency-audit.yml`) | `IN ROLE *_app, *_xt` in `services/{money,observability,notify,agents}/ci-env.sh` + `kernel/{billing,ledger}/ci-env.sh`; `services/events/ci-env.sh:40` superuser URL; `workflow_engine_migrator BYPASSRLS`; 6 services still PG 17; **1,780 `#[ignore]`** (1,403 `crates/` + 377 `services/` incl. 98 `ai`, 18 `signal-analytics`). |
| `SylphxAI/anyagents` | `release` | Yes | 6 | 4 (`circuit-breaker-audit.yml`, `docker-publish.yml`, `harness-bump.yml`, `prod-canary.yml`) | **15 `#[ignore]`** across 14 files; `formal/spiron-liveness/` in review (`#1825`). |
| `SylphxAI/infra` | none | No | 26 | 24 (10 `*-image.yml`, `circuit-breaker-audit.yml`, `cnpg-barman-isolated-switchover.yml`, `fr1-issuer-worker.yml`, `full-suite.yml`, `hall-provision.yml`, `infra-scan.yml`, `infra-tests.yml`, `mirror-sylphx-data-digest.yml`, `numbered-schema-provision.yml`, `owned-guest-proof.yml`, `pr-verify.yml`, `ruleset-drift.yml`, `status-worker.yml`, `support-reader.yml`, `verify.yml`) | Consolidate image builds & verification onto shared standard / Hosting Build-Once. |
| `SylphxAI/keel` | `release` | Yes | 9 | 8 (`3d-parity.yml`, `green-ref.yml`, `macos-native.yml`, `private-continuous-release.yml`, `private-release.yml`, `registry-repin.yml`, `verify.yml` -> `ci.yml`, `windows-native.yml`) | Add `ci.yml` + `formal/` Lean 4 specs. |
| `SylphxAI/sylphx-cell` | `release` | Yes | 4 | 2 (`competitor-arena.yml`, `flint-kvm-live.yml`) | Add `formal/` Lean 4 specs. |
| `SylphxAI/sylphx-data` | `release` | Yes | 11 | 9 (`exact-tree.py`, `pg19-changes.py`, `test_exact_tree.py`, `test_pg19_changes.py` stray scripts in `.github/workflows/`, `green-ref.yml`, `oci-changes.yml`, `oltp-arena.yml`, `pg19-changes.yml`, `pg19-isolation.yml`) | Move `.py` scripts out of `.github/workflows/`; fix `composite_row_types:498`; add `formal/`. |
| `SylphxAI/sylphx-fabric` | `release` | Yes | 4 | 2 (`competitor-arena.yml`, `fabric-dst.yml` -> Gate 4) | Fold `fabric-dst.yml` into Gate 4; add `formal/`. |
| `SylphxAI/sylphx-os` | `release` | Yes | 3 | 1 (`competitor-arena.yml`) | Unblock `sylphx-linux-large-kvm` qualification; add `formal/`. |
| `SylphxAI/sylphx-vcs` | `release` | Yes | 8 | 6 (`bench.yml`, `competitor-arena.yml`, `qualify-cell-cow.yml`, `qualify-verifier.yml`, `vcs-bench-tools.yml`, `vcsd-shadow-oci.yml`) | Fold verifier/CoW proofs into Gates 3–5; add `formal/`. |
| `SylphxAI/craton` | `release` | Yes | 7 | 6 (`arena-verify.yml`, `arena.yml`, `package-crates.yml`, `scorecard.yml`, `verify-registry.yml`, `verify.yml` -> `ci.yml`) | Add `ci.yml` + `formal/` Lean 4 specs. |
| `SylphxAI/sylphx-forge` | `release` | No | 2 | 1 (`publish-oci.yml` -> `release.yml`) | Declare `[ci] formal = "none"` + reason (or add Lean 4). |

*Note*: `SylphxAI/.github` is governed as `org_control` (19 approved control workflows incl. `standard-ci.yml` and `image-attest-lane.yml`). Wave-2 follow-up repos: `SylphxAI/growth` (5), `SylphxAI/partners` (3), `SylphxAI/suite` (7), `SylphxAI/solid-web` (2).

## Consumer App Pure-Rust Stage A+B Targets (Audit `2026-12-21`)

Top zero-I/O pure-Rust module in each consumer app with a real Rust engine, ready for Stage A (Lean 4 proof) + Stage B (compiled differential oracle against real production Rust):

| Repo | Top Pure-Rust Target | LOC | Key Pure Entrypoints / Constants | Why Ideal & Prunable Tests After Stage B |
| --- | --- | ---: | --- | --- |
| `SylphxAI/kalkas` | `src/engine/scheduler.rs` | 858 | `Stage`, `StageStatus`, `is_due`, `retry_due`, `Retry`, `MAX_RETRIES_PER_DAY = 4`, `RETRY_AFTER_SECS`, `NOT_READY_MIN_SECS = 7_200`, `EARLY_SECS = 600` | Pure `i64`/`u32`/`Option<u8>` UTC-day cadence & retry-backoff state machine (zero floats, zero DB I/O outside `run_tick`). Prune combinatorial retry/reset tests among 11 inline tests -> keep 3–5 examples + `tests/engine_{postgres,ledger}.rs` & `tests/api_rest.rs`. *(Runner-up: `src/engine/promotion.rs`, 130 LOC.)* |
| `SylphxAI/tachyn` | `crates/tachyn-core/src/auto_learn.rs` | 959 | `Pool`, `Watch`, `Primer`, `Action`, `Seen`, `Ended`, `Step`, `WATCH_MS`, `SETTLE_MS`, `COMMIT_MS`, `PROMOTE_USES = 2`, `POOLED = 128`, `PRIMED = 256` | Clock-injected (`now_ms: u64`), zero-I/O, zero-float state machine guarding double-confirmation learning, mid-word settle deferral, eviction on correction, and bounded memory. Prune combinatorial transition tests among 13 inline tests -> keep 3–5 examples + `pipeline.rs` / `services/api/tests/*`. |
| `SylphxAI/pixzy` | `vault/crates/pixzy-vault-core/src/dedup/candidates.rs` | 131 | `link_perceptual`, 256-bit `pdq::Hash` (`[u32; 8]`) pigeonhole banding, burst-window two-pointer union-find (`root`/`unite`) | Zero-I/O, zero-float integer banding & union-find core. Stage A proves the pigeonhole recall theorem (Hamming distance `<= strict` guarantees band collision across `count = max(strict + 1, 8)` bands); Stage B fuzzes `link_perceptual` across 10,000+ hash/timestamp batches. Prune repetitive clustering matrix cases in `dedup/tests.rs` (6 tests) + inline test (1) -> keep 3–5 examples + E2E/recovery boundary tests. |
| `SylphxAI/tryit` | `crates/puzzled-core/src/capabilities/puzzle_play/domain/wordle_eval.rs` | 370 | `LetterStatus`, `evaluate_guess`, `is_winning_guess`, `is_perfect_game`, `format_score_display`, `compare_for_percentile`, `validate_and_score` | Zero-I/O, zero-float anti-cheat evaluator with duplicate-letter multiset conservation, claim validation, and percentile total-order invariants. Prune redundant combinatorial cases among 13 inline tests -> keep 3–5 examples + server/DB/E2E tests. *(Runner-up: `scoring.rs`, 314 LOC, 9 inline tests.)* |
| `SylphxAI/luzzy` | `crates/luzzy-core/src/coach/stream_gate.rs` | 339 | `Gated`, `StreamGate::new`, `push`, `finish` | Safety-critical, zero-I/O, zero-float streaming prefix automaton guaranteeing `crisis::SAFETY_SENTINEL` never leaks across arbitrary chunk splits and clean text passes through unchanged (`<=9` byte tail holdback). Prune chunk-split matrix tests among 11 inline tests -> keep 3–5 examples + `*_postgres.rs` boundary tests. *(Runner-up: `streak.rs`, 343 LOC, 15 inline tests.)* |

## Operational workflows are not extra CI gates

Opt in under `[ci].classes`. These are exact filenames, not suffix matches.
All require explicit `permissions: {}`, main-only jobs, pinned checkout without
persisted credentials, and job-local contents read. No PR trigger, reusable job,
YAML anchor, alias, merge key or duplicate key is accepted.

| Declaration | File | Bound operation |
| --- | --- | --- |
| hosting | deploy.yml | Successful same-repository Desk CI main push/dispatch, green head SHA; manual main preview only. Only the release step uses the hosting API secret. |
| mobile_ci | mobile.yml, mobile-build.yml | Main push or main dispatch, one read-only Cargo broker at main per job. Desk has no signing secrets. Core packaging uses scoped Android/iOS signing inputs; iOS build is explicit dispatch only. |
| live_canary | live-canary.yml | Scheduled/dispatch production probes and summary only. No issue writes, demo allocation, secrets or OIDC. |
| broker_publish_workflows = ["mobile-release.yml"] (not a class) | mobile-release.yml | Main dispatch, release environment, Android signing only; optional emulator smoke. The broker pin is filename-specific; publish-sdks.yml still requires main. |

Only mobile jobs add id-token write. The broker must request contents read only
for SylphxAI/cargo-index with the expected trust policy and lane. Separate
workflow-lint enterprise-ref rules still apply, including legacy-pin checks.
Do not add a second CI workflow for build checks, or put production config
changes into a test gate.

The central operational_profiles table binds each repository and filename to
the entire parsed workflow, including shell, action inputs, runners and secret
placement. Comments and mapping order are immaterial. A new or changed profile
requires central review of the consumer diff, including invoked scripts; never
accept a digest from the consumer manifest. Recompute with profile_digest(text)
in ci_standard_ops.py after strict YAML validation. Reviewers with consumer
access can reconstruct the initial profiles from Desk abbccd9, Minutes 268e4ce
and core 59dffad: move contents read to jobs, expand anchors, use main guards,
remove Desk PR execution and select the main Cargo lane and github.sha. Replace
the canary alert step and optional demo input/argument with summary-only probes. Keep Desk CI's name stable for hosting.

### Pixzy verification identities (T-178)

`SylphxAI/pixzy` only: append `vault_ci` and `extended_verification` to
`[ci].classes` alongside the three delivery classes. These two exact operational
profiles supplement, never replace, the shared gates. Do not grant the shared
caller OIDC. Keep the release and store recipes unchanged: the branch-update
scanner decodes YAML-quoted multiline commands before shell analysis.

To reproduce the reviewed profiles start with `vault.yml` and
`verify-extended.yml` at `9d2ed35db780eaed93930f2cdc89baa74687b8a7`.
For both, set workflow `permissions: {}`, add `permissions: {contents: read}`
to jobs lacking permissions, preserve all explicit job permissions, and set
`persist-credentials: false` on every checkout. Preserve scalar spellings,
including empty triggers, step order and run bodies. Then:

* `vault.yml`: expand `registry_env` explicitly at each use (no anchors).
  Use this exact `check.if` (one line):
  `${{ !cancelled() && (github.event_name != 'merge_group' || needs.changes.outputs.vault != 'false') && (github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository) }}`.
  Only this private workspace check gets OIDC. Preserve PR, merge-group and
  master lane selection, read-only Cargo index broker, native builds, tests
  and differential proof. The broker must independently enforce repository,
  workflow, event and lane trust; static review does not grant registry access.
* `verify-extended.yml`: no other changes. Keep master push, schedules and
  dispatch, benchmark SHA check, all three planned lanes and final verdict.
  Only the planner needs actions/checks read. No OIDC, publication or PR trigger.

Verify with `profile_digest` against `operational_profiles` as above. Changes
require central review, not an additional filename exemption.

### Enforced delivery callers (T-177, T-178, T-179)

Keep `standard = "5-gate"`, the canonical `ci.yml` and all proof declarations. Add
only the applicable `[ci].classes` entries. These are operational jobs, never
additional required checks. `policy/delivery/*.json` records the exact source
revision, filename, job graph, guards, permissions, action inputs and commands.
For private scripts the source step is zero-based; the input and transformed
body are SHA-256 commitments, not patterns. To produce the exact caller from a
consumer checkout, with `shared` pointing to the standard checkout:

```sh
profile=deploy-customer
spec="$shared/policy/delivery/$profile.json"
file=.github/workflows/$(jq -r .filename "$spec")
git show "$(jq -r .revision "$spec"):$file" >original.yml &&
python3 "$shared/.github/actions/stack-conformance/delivery.py" "$profile" original.yml >candidate.yml
```

Review before replacing the named caller. Select a `release.yml` recipe by repository, not filename. Changes need central profile review.
No alternate triggers, job names, additional steps, cross-run downloads or
credential persistence. Require protected default branches (master for Pixzy),
protected release tags restricted to approved producers, and environments
restricted to those sources. The validator checks workflow declarations, not
external repository or registry settings.

| Adoption reference | Classes | Contract |
| --- | --- | --- |
| bgca#132 | `customer_delivery` | `deploy-customer.yml`: main push to UAT or dispatch UAT, production or both. Build once at event SHA, attest and verify the same archive and checksum before each host, sequential production and TLS smoke. No host rebuild or arbitrary SHA. At the recorded revision `deploy.yml` is duplicate CI, not a deployment; keep platform packaging separate and fold its checks into the shared gates. |
| tryit#1036 | `mobile_ci`, `session_capture`, `post_merge_verify` | Protected main Verify, signed Android and TestFlight after read-only native iOS checks, read-only Cargo broker, `first-session-captures.yml` with run-specific output. |
| pixzy#556 | `release`, `browser_store`, `desktop_release` | Protected v-tag extension build and provenance; store-publish and bootstrap-amo consume verified ZIPs. Staged submission binds current SHA and content digest; promotion uses existing revision. Preserve cws-status, canary and vault-release. |
| luzzy#1013 | `post_merge_verify`, `parity_capture` | Render `verify` and `parity-capture` separately from `c15d1464152aef0c16cd5035e47ed56b8a739da8`. Keep `production_smoke`. |
| luzzy#1013 | `production_smoke` | Main push paths, schedule or dispatch, production-smoke receipt even on failure. |
| anymd#1259 | `scorecard` | Public main Scorecard OIDC attestation and SARIF upload only. |
| repomap#219 | `publisher_setup`, `release` | Public main `ensure-trusted-publishers.yml` manual bootstrap in separate environment. Crates publication requires enablement, package checks and crates-io OIDC. Pinned release kit; publish only same-run wheels in pypi. |

#### Consumer migration checks

- **Luzzy:** Render both files before opting in. The original callers are not
  approved. Each job requires protected main. Verify retains push, dispatch,
  nightly, lane selection, the `verified` verdict and red-main identity, not a
  second `ci-ok`. Only Rust and e2e get job-wide OIDC for `rust-sccache`;
  restrict external trust to BuildCache, not publishing. Parity is read-only
  and checks 64 public receipts. Provide Linux x64 runners with browser
  libraries preinstalled. Bun and protoc downloads are digest checked; no
  host package installation. Private fixture env commitments use `source_step`
  -1 for job scope, otherwise the original zero-based step. Separately change
  `start-scratch-postgres.sh:43` to export a non-owner runtime role without
  superuser or BYPASSRLS after admin setup and migrations.
- **anymd #1259:** No `release.yml` approval at
  `9d943db5ada501eba0b5e19a11623e0b9ecb2293`. The initial reusable publisher
  can dispatch off main with write and OIDC authority. Guard every job on
  protected public main, use `github.event.repository.visibility` rather than
  `github.repository_visibility`, and restrict signing and Winget submission
  credentials to protected environments. The trust job downloads existing
  release assets by version and then attests them. Do not certify those bytes
  as this run's build: consume same-run outputs or verify producer, protected
  tag, source SHA and asset digests against independently authenticated build
  evidence before signing or redistribution. Review the resulting caller and
  local artifact actions centrally; do not substitute another kit caller's
  digest. Fold extra CI jobs into the shared gates and migrate remaining
  nonstandard workflow files separately.

#### Tryit #1036 migration

At `2b819e16a04506a4862b84135e1ab1ec063d5b6f` retain both mobile files
as-is. Android uses Ubuntu 24.04 for public runs. The macOS `native-ci`
job tests the core and checks the iOS target without signing rights; `ios`
requires it before entering `mobile-release`.

Add `post_merge_verify` to `[ci].classes` and render `profile=tryit-verify`
using the command above. Prefer literal YAML blocks (`|`) for multiline
commands: keep generated shell readable. Neither
change alone admits Verify. The recipe expands
aliases, disables checkout credential persistence, moves permissions to jobs
and requires protected main, including dispatch. Only same-run store and
read-only Cargo broker jobs retain OIDC. Keep the audit schedule, lane plan,
database and served-build checks. `verified` remains asynchronous, not a
substitute for `ci-ok` or proof evidence.

Update `scripts/ci-contract-helpers.ts` to model `github.ref_protected` and
`github.ref`. In `scripts/ci-contract.test.ts` assert the guarded `always()`
for `verified` (leave `ci-ok` unchanged), test rejection off protected main,
and check parsed run bodies rather than YAML quoting for browser commands.
