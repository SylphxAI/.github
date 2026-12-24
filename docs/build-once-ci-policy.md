# Agent-native Fast Trunk CI/CD (fleet policy)

Historical context: [ADR-01KYTNE0B96325DDAD28FD1341](https://github.com/SylphxAI/sylphx/blob/ceb0643e3c7dc0964bb524d416acd5267af899f9/docs/adr/ADR-01KYTNE0B96325DDAD28FD1341-agent-native-fast-trunk-cicd.md)
(retired in SylphxAI/sylphx#19592). D5 protected exact-SHA pushes; it did not
approve general trunk cancellation.

## GitHub admission (DEC-0019)

Internal and external changes use pull requests. Where GitHub supports a merge
queue, require it on the default branch: squash only, zero required approvals,
no bypass actors. Never push directly to the default branch.

1. Open a small PR. Routine changes need no additional review ceremony. For
   hard-to-reverse changes, resolve an independent review of the exact diff
   before marking the draft ready.
2. Wait for green `ci-ok` on the current PR head and satisfy any other required
   checks. Enqueue with GraphQL `enqueuePullRequest`, binding `expectedHeadOid`
   to the checked SHA. If the head changes, check the new revision first.
3. Require `ci-ok` on the merge group. The queue tests the combined tree
   against the current base and performs the squash. Verify the resulting
   commit on the default branch; enqueue success alone is not a merge.

Use one authoritative writer per repository. During a forge migration, confirm
the last accepted revision and fence the previous writer before admitting writes
on the new one. Mirror delivery must never start a second build.

## Authority

| Scope | Authority |
| --- | --- |
| Task, claim, acceptance criteria and progress | Spiron |
| Source history, exact revision and trunk admission | Authoritative forge |
| Source correctness | Repository CI |
| Production packaging | **Sylphx Platform only** |
| Deploy / health / rollback | Sylphx Platform |
| Production correctness | Live runtime evidence |

## Repository CI

**Do:** lint, typecheck, affected unit/integration (test-profile), schema/proto/migration, contracts, narrow security.

**Do not:** disposable production packaging (`next`/`bun` production app build, `cargo build --release` for ship binaries, validation `docker build` thrown away).

GitHub admission requires the `ci-ok` aggregate. A post-merge source verdict
such as `source-ci/pass` does not replace it.

## When CI runs

| Lane | Scope |
| --- | --- |
| Local / pre-commit | fast affected checks only (p95 &lt; 2 min) |
| Selected `main` revision | One source CI run and one Platform build in parallel |
| `pull_request` | Presubmit `ci-ok` for the PR head |
| `merge_group` | Required `ci-ok` for the queue candidate |
| Scheduled / postsubmit | full matrix, fuzz, deep security, perf, broad E2E — non-blocking |

## Concurrency

On GitHub, use one stable group per workflow and branch for push events.
Keep PRs and merge groups separate so only a superseded PR run is cancelled.

```yaml
on:
  push:
    branches: [main]
  pull_request:
    types: [opened, synchronize, reopened]
  merge_group:
concurrency:
  group: ${{ github.workflow }}-${{ github.event_name }}-${{ github.event.pull_request.number || github.ref }}
  cancel-in-progress: ${{ github.event_name == 'pull_request' }}
```

A push starts immediately when idle. Under load, let the active run finish and
keep a single [pending run](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency).
A new push replaces the pending run. Avoid a polling job or a per-commit group.
Compare the selected revision with the last authenticated successful ancestor.
Cover every intervening change, even if its own run never started. Without a
trustworthy baseline, run every lane. Reconcile against the current trunk tip
before promotion because workflow arrival order can differ from commit order.

**R3 exception: EpiowAI/epiow `.github/workflows/verify.yml` only.** Its
read-only post-merge `plan` uses `ci-range@main` from the last authenticated
successful `verified` push. Cancelled runs cannot advance that baseline. Keep
manual diagnostic runs separate and allow only pushes to preempt pushes:

```yaml
concurrency:
  group: verify-${{ github.event_name == 'push' && github.ref || format('dispatch-{0}', github.ref) }}
  cancel-in-progress: ${{ github.event_name == 'push' }}
```

[The reviewed fingerprint](../scripts/trunk_verify.py) binds the entire workflow
except the introductory comment. The build-once plan requires Clippy and
the Rust/PG18 graph for Rust changes, the same graph for catalog proofs,
and the shared Console build plus both browser jobs for accessibility. The
aggregate rejects skipped selected jobs or malformed lane selections.
For any other change restore `false` or
re-review cumulative coverage, commands and aggregate before updating the pin.
This does not apply to `ci.yml`, exact-SHA gates, releases, deploys or publishes;
only a successful check on the actual candidate can authorize release.

For a differential check, keep the immediate push comparison. A cumulative
comparison also catches changes from replaced pushes, but an endpoint diff
alone cannot see a change that was later undone. The [ci-range action](../.github/actions/ci-range/action.yml)
accepts a trusted workflow's exact aggregate job name via `range-aggregate`.
For a base-only push beyond its 200-commit walk, pass a full SHA via
`range-ancestor`. The action checks first-parent history and authenticates
that revision's push, job and linked check. A marker alone proves nothing.
An empty base means coverage is unknown. Run a full check or leave coverage
unconfirmed. Advance a cumulative checkpoint only after its own checks pass.

On a queued branch, submit a revert or repair through the same PR and queue
checks. The [red-main handler](../.github/workflows/red-main.yml) can attempt
a direct revert by default, but cannot override branch rules. If the write is
blocked, recovery remains outstanding until a repair lands and is verified.

## Platform

- One production build per SHA → OCI digest  
- Artifact smoke on that digest  
- Promote same digest across environments (build once, deploy many)  
- Require source and artifact evidence for that revision and digest before promotion.

## Agent occupancy

Record the immutable revision and a durable task reference before releasing
the worker. Reconcile CI, delivery and runtime evidence by revision and digest
on receipt. Deduplicate replayed events. A task requesting admission can close
on a verified trunk receipt. A production fix also requires a matching release
and evidence that the affected operation now succeeds. These are engineering
acceptance criteria. Other task types supply their own criteria.

## Template

The [CI starter](../workflow-templates/ci-fast-path.yml) covers PRs and merge
groups. For post-merge verification, see the
[push trigger in the Rust starter](../workflow-templates/rust-ci.yml).
Keep a single producer when adapting the [CI template](ci-template.md).

## Allowed exceptions

- **npm / CLI / native binary publish** workflows that are the ship path for that product.  
- **Unity / Firebase / non-Platform** ship pipelines.  
- **Monorepo test dist** builds required only to run tests (not production packaging).  
