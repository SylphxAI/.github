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
| 2 | `formal-proofs` | `<=60s` | `sylphx-linux-standard` | Machine-checked Lean 4 specs (`lake build`, `0 sorry`, standard axioms only `{propext, Classical.choice, Quot.sound}`) for Crown-Jewel state machines. Core repos are mandatory; non-core repos opt out explicitly via `sylphx.toml` `[ci] formal = "none"` + non-empty `formal_reason`. |
| 3 | `real-contracts` | `<=5m` | `sylphx-linux-large-main` (`main`) / `sylphx-linux-large` (PR/MQ) | Real PostgreSQL 18 with strictly separate `NOSUPERUSER NOBYPASSRLS` roles (`*_app`, `*_xt`, `*_migrator`). **Hard ban on `IN ROLE *_app, *_xt` combined roles and superuser RLS tests.** Zero unregistered `#[ignore]` tests. Mandatory adversarial negative matrix: cross-tenant, expired/forged future tokens, revoked grants, replay. |
| 4 | `scale-and-chaos` | `<=4m` | `sylphx-linux-large-main` (`main`) / `sylphx-linux-large` (PR/MQ) | Deterministic Simulation / Fault-Injection Testing (random kills, dropped events, clock skew, 409 lock contention -> `0` invariant violations) + production-scale CPU/latency/lock budgets (zero heavy CPU inside open PG `write_tx`, zero multi-table `ACCESS EXCLUSIVE` locks). |
| 5 | `e2e-and-live-truth` | `<=5m` / post-deploy | `sylphx-linux-standard` | Real built-artifact black-box E2E + post-deploy 1-SQL Live Production Invariant Probe (`violating_rows == 0`). |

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
  - `pages`: `pages-publish.yml`
  - `npm`: `publish-npm.yml`
  - `keel_consumer`: `keel-pin-check.yml`, `keel-repin.yml`
- Distinct OIDC image-publisher workflows (declared explicitly in `sylphx.toml` `[ci] image_publish_workflows = [...]` so separate image identities preserve cryptographic OIDC `workflow`/`job_workflow_ref` uniqueness):
  - Allowed filename patterns: `*-image.yml`, `vcs-bench-tools.yml`, `docker-publish.yml`
  - Must trigger only on `push`, `workflow_dispatch`, or `release` (no `pull_request` / `merge_group` / `schedule`)
  - Must invoke `SylphxAI/.github/.github/workflows/image-lane.yml@main` (or an exact 40-hex commit SHA); optional `if:` guards may contain only conjunctions of protected-main predicates (`github.ref == 'refs/heads/main'`, `github.ref_protected`, `github.event.repository.private`, `github.event_name == 'push'|'workflow_dispatch'|'release'`, `github.repository_id == '<digits>'`).
  - Only dependent Sigstore attestation jobs (strictly `permissions` subset of `{attestations: write, id-token: write, contents: read}` containing `attestations: write`, no `env`/`container`/`services`/`if`/`continue-on-error`, and **every** step strictly `actions/attest@<40-hex>` with zero `run:` steps) are permitted alongside image-lane jobs. Duplicate YAML keys, anchors, aliases, merge keys, and top-level `env`/`defaults`/write permissions fail closed.
- Distinct broker-pinned SDK publisher workflows (declared explicitly in `sylphx.toml` `[ci] broker_publish_workflows = ["publish-sdks.yml"]` to preserve Access/Spiron trust-policy workflow pins):
  - Strictly manual `workflow_dispatch`-only triggers (no `push`, `pull_request`, `merge_group`, or `schedule`)
  - Explicit top-level `permissions` (`{}` or read/none mapping; never omitted, `null`, or `write-all`), zero top-level `env`/`defaults`, strict YAML loader, no reusable `uses:`/`secrets:` jobs, zero job/step `continue-on-error`, zero retired `-merge` aliases
  - Job-level `permissions` strictly scoped: broker jobs (`broker-write-token@main`) allow `{contents: read, actions: read, id-token: write}`; GitHub Packages npm sibling jobs (`actions/setup-node@<40-hex>` with `registry-url: https://npm.pkg.github.com`) allow `{contents: read, actions: read, packages: write}`; all other jobs strictly `read`/`none`
  - Must invoke `SylphxAI/.github/.github/actions/broker-write-token@main` in at least one active (non-falsy `if:`) job step.
- Distinct crates.io OIDC trusted-publisher workflows (declared explicitly in `sylphx.toml` `[ci] crates_publish_workflows = ["publish.yml"]` to preserve crates.io trusted-publisher filename bindings):
  - Allowed triggers: `push` (strictly `branches: [main]` and/or `tags: [v*]`, no bare/wildcard push) and `workflow_dispatch`
  - Explicit top-level `permissions` (`{}` or read/none mapping; never omitted, `null`, or `write-all`), zero top-level `env`/`defaults`, strict YAML loader, no reusable `uses:`/`secrets:` jobs, zero job/step `continue-on-error`, zero retired `-merge` aliases
  - Job-level `permissions` strictly scoped: `id-token: write` and optional `contents: write` (or `contents: read`) are allowed **only** on jobs bound to `environment: crates-io` invoking an active pinned `rust-lang/crates-io-auth-action@<40-hex>` step with non-falsy `if:`; all other jobs strictly `read`/`none`.
- `SylphxAI/.github` (`org_control_workflows`, top-level immutable policy key — cannot be requested via `[ci] classes`): exact 18 org-control workflows listed in `policy/ci-5-gate-standard.json`.

Any workflow file or stray script (`.py`, `README.md`, etc.) outside the approved allowlist fails closed under `enforce` mode, and any **newly added** non-standard file fails closed immediately even under `staged` mode.

## Repository Manifest (`sylphx.toml`) & `#[ignore]` Registry

```toml
[ci]
standard = "5-gate"
classes = ["release"]        # optional: release, pages, npm, keel_consumer
image_publish_workflows = ["vcs-bench-tools.yml"] # optional: distinct OIDC image-lane publishers
broker_publish_workflows = ["publish-sdks.yml"]   # optional: distinct broker-pinned SDK publishers
crates_publish_workflows = ["publish.yml"]        # optional: crates.io OIDC trusted publishers
formal = "lean4"             # or "none" (non-core repos only)
formal_reason = "..."        # required when formal = "none"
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

*Note*: `SylphxAI/.github` is governed as `org_control` (18 approved control workflows incl. `standard-ci.yml`). Wave-2 follow-up repos: `SylphxAI/growth` (5), `SylphxAI/partners` (3), `SylphxAI/suite` (7), `SylphxAI/solid-web` (2).
