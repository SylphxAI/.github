# App Fast CI (`app-fast-ci.yml@main`)

`SylphxAI/.github/.github/workflows/app-fast-ci.yml@main` collapses repeated
application CI control-plane boilerplate into a single control job
(`<15s` runner start, zero contention with `sylphx-linux-standard` build runners):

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

Caller repositories keep full ownership of their affected build/test lanes on
`sylphx-linux-standard` (never heavy default `large`/`xlarge` pools unless
measured) and finish with `ci-ok@main` on a control runner. The plan follows
[control routing](../.github/actions/runner-select/README.md#labels-and-priority)
for nonpublic callers. Public callers must pass `runner: ubuntu-latest` for a
hosted plan; otherwise the plan uses `sylphx-linux-control`.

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
    runs-on: ${{ github.event_name == 'merge_group' && 'sylphx-linux-standard-merge' || 'sylphx-linux-standard' }}
    timeout-minutes: 15
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
      - run: bun test

  ci-ok:
    if: always()
    needs: [plan, web]
    runs-on: >-
      ${{ github.event.repository.visibility == 'public' && 'ubuntu-latest' ||
          (github.event_name == 'merge_group' || ((github.event_name == 'push' || github.event_name == 'workflow_dispatch') && github.ref == 'refs/heads/main' && github.ref_protected)) &&
          (github.repository_owner == 'SylphxAI' || github.repository_owner == 'Cubeage' || github.repository_owner == 'EpiowAI' || github.repository_owner == 'OzyrixLtd') &&
          'sylphx-linux-control-merge' || 'sylphx-linux-control' }}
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
  steps must use control routing instead of `sylphx-linux-standard` /
  `large` / `xlarge`.
- **No ungated `docker build` in pre-merge workflows:** `docker build` /
  `docker buildx build` / `docker/build-push-action` in `pull_request` or
  `merge_group` workflows must be path-gated (workflow `paths:`, job `if:`, or
  step `if:`).
