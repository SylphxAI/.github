# Agent-native Fast Trunk CI/CD (fleet policy)

**Canonical ADR (Platform):**  
[ADR-01KYTNE0B96325DDAD28FD1341 — Agent-native Fast Trunk CI/CD](https://github.com/SylphxAI/sylphx/blob/main/docs/adr/ADR-01KYTNE0B96325DDAD28FD1341-agent-native-fast-trunk-cicd.md)

Do not invent alternate ADR filenames (e.g. `ADR-01KYTNAGENTFASTTRUNK01`).

## Internal development

Internal agents submit small changes directly to trunk. Verify affected inputs
against the current base before submission. If another writer advanced trunk,
reapply the change to the new base and recheck affected inputs. Preserve branch
protections. Use deterministic evidence for routine internal admission without waiting
for a PR, human approval or a model review. External contributions keep their PR checks.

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

Aggregate source verdict: `source-ci/pass`.

## When CI runs

| Lane | Scope |
| --- | --- |
| Local / pre-commit | fast affected checks only (p95 &lt; 2 min) |
| Selected `main` revision | One source CI run and one Platform build in parallel |
| External PR | presubmit source feedback only |
| Scheduled / postsubmit | full matrix, fuzz, deep security, perf, broad E2E — non-blocking |

## Concurrency

On GitHub, use one stable group per workflow and branch for push events.
Keep PR feedback separate. This example applies to a source workflow with
push and pull request triggers.

```yaml
on:
  push:
    branches: [main]
  pull_request:
    types: [opened, synchronize, reopened]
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

For a differential check, keep the immediate push comparison. A cumulative
comparison also catches changes from replaced pushes, but an endpoint diff
alone cannot see a change that was later undone. The [ci-range action](../.github/actions/ci-range/action.yml)
accepts a trusted workflow's exact aggregate job name via `range-aggregate`.
For a base-only push beyond its 200-commit walk, pass a full SHA via
`range-ancestor`. The action checks first-parent history and authenticates
that revision's push, job and linked check. A marker alone proves nothing.
An empty base means coverage is unknown. Run a full check or leave coverage
unconfirmed. Advance a cumulative checkpoint only after its own checks pass.

Repositories calling [red-main](../.github/workflows/red-main.yml) inherit
`merge = "direct"` and `on_red = "revert"`. The handler checks that a confirmed
failure still applies before attempting a direct revert within its 120-second
default deadline. An unavailable write path leaves recovery outstanding.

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

The [PR starter](../workflow-templates/ci-fast-path.yml) covers presubmit
feedback. Internal direct pushes need a trunk producer, for example the
[push trigger in the Rust starter](../workflow-templates/rust-ci.yml).
Keep a single producer when adapting the [CI template](ci-template.md).

## Allowed exceptions

- **npm / CLI / native binary publish** workflows that are the ship path for that product.  
- **Unity / Firebase / non-Platform** ship pipelines.  
- **Monorepo test dist** builds required only to run tests (not production packaging).  
