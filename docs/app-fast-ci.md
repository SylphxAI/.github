# App Fast CI (`app-fast-ci.yml@main`)

`SylphxAI/.github/.github/workflows/app-fast-ci.yml@main` collapses repeated
application CI control-plane boilerplate into a single job. It defaults to
`sylphx-linux-small`. Public callers can opt into `runner: ubuntu-latest`.
On nonpublic `merge_group` events, every job, including the plan and verdict,
runs on `sylphx-linux-merge`. The plan runs:

1. `tree-verified-check@main` — short-circuits identical-tree `merge_group`
   entries without duplicating checkout or tests.
2. `ci-range@main` — computes affected-only lane booleans (`outputs.run`) with
   `global-patterns: ''` by default so unrelated meta/workflow edits do not fan
   out across heavy lanes.
3. `stack-conformance@main` (automatically falling back to `push` event
   `before` or `HEAD~1` when `ci-range` has no `verify.yml` predecessor so
   callers without `verify.yml` need no extra `stack-push` job),
   `workflow-lint@main` (`contract-mode: enforce` by default),
   `identifiers@main`, and `chat-senders@main` — all executed inside the same
   single checkout.

Outside that merge pool, callers normally run affected builds and tests on
`sylphx-linux-standard` (never heavy default `large`/`xlarge` pools unless
measured) and finish with `ci-ok@main` on `sylphx-linux-small`.

## Minimal Caller Example

```yaml
name: CI

on:
  pull_request:
  merge_group:

permissions:
  contents: read
  pull-requests: read
  checks: read
  actions: read

jobs:
  plan:
    uses: SylphxAI/.github/.github/workflows/app-fast-ci.yml@main
    with:
      lanes: |
        web: apps/web/** packages/** package.json bun.lock
        api: crates/** Cargo.toml Cargo.lock

  web:
    needs: plan
    if: needs.plan.outputs.short-circuit != 'true' && fromJSON(needs.plan.outputs.run).web
    runs-on: ${{ github.event_name == 'merge_group' && github.event.repository.visibility != 'public' && 'sylphx-linux-merge' || 'sylphx-linux-standard' }}
    timeout-minutes: 15
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
      - run: bun test

  ci-ok:
    if: always()
    needs: [plan, web]
    runs-on: ${{ github.event_name == 'merge_group' && github.event.repository.visibility != 'public' && 'sylphx-linux-merge' || 'sylphx-linux-small' }}
    timeout-minutes: 5
    steps:
      - uses: SylphxAI/.github/.github/actions/ci-ok@main
        with:
          needs: ${{ toJSON(needs) }}
          required: plan
```

## Anti-CI-Theater Guardrails in `workflow-lint`

`workflow-lint@main` also enforces three deterministic anti-CI-theater checks
(`warning` under legacy `contract-mode: report-only`, `error` under
`contract-mode: enforce` including `app-fast-ci.yml@main`):

- **No synchronous `verify.yml` in pre-merge workflows:** `pull_request` and
  `merge_group` workflows must not synchronously call `./.github/workflows/verify.yml`;
  keep full-repo verification post-merge/async.
- **No control-only jobs on build runners:** jobs that only run lightweight
  control/policy/verdict actions (`checkout`, `tree-verified-check`, `ci-range`,
  `stack-conformance`, `workflow-lint`, `identifiers`, `chat-senders`, `ci-ok`,
  `needs-pass`, `secret-scan`, `ci-policy`, etc.) with no shell `run:` build
  steps use `sylphx-linux-small` rather than ordinary build pools. The
  nonpublic merge-group override still applies.
- **No ungated `docker build` in pre-merge workflows:** `docker build` /
  `docker buildx build` / `docker/build-push-action` in `pull_request` or
  `merge_group` workflows must be path-gated (workflow `paths:`, job `if:`, or
  step `if:`).
