# CI template: fast paths for every repository

The org sweep found the same waste across most repositories: superseded runs
that keep running, docs-only pull requests that run the whole suite, no
dependency cache, heavy jobs that start before the cheap checks pass, and large
runners on light jobs. This page is the recipe; the starter is
[`workflow-templates/ci-fast-path.yml`](../workflow-templates/ci-fast-path.yml).

## Pieces

| Piece | Use |
| --- | --- |
| [`workflows/changes.yml`](../.github/workflows/changes.yml) | Reusable path filter. Outputs `code`, `docs`, `workflows`, and `migrations`. Gate heavy jobs on `needs.changes.outputs.code == 'true'`. A merge group is diffed (base to head commit) like its pull request; pushes, and any diff that cannot be computed, report everything changed. Override the `code` input (a JSON array of globs) when the repository's code is narrower. |
| [`workflows/shared-baseline-check.yml`](shared-baseline-check.md) | Public-source hygiene and phased migration drops. Pass the `migrations` output to skip the job in private repositories with no changed migration SQL. |
| [`actions/cache-toolchain`](../.github/actions/cache-toolchain/action.yml) | Cache preset keyed per toolchain, OS, arch and lockfile: `cargo` (registry), `bun`, `npm`, `pnpm`, `gradle`, `unity` (Library). |
| [`actions/rust-sccache`](../.github/actions/rust-sccache/action.yml) | Compiled Rust output cache. Use it with `cache-toolchain` `cargo`. |
| [`actions/needs-pass`](../.github/actions/needs-pass/action.yml) | The `ci-ok` verdict: skipped passes, failed or cancelled fails. |
| `docker/build-push-action` with `cache-from/to: type=gha` | Image builds. |

Public repositories without a Sylphx runner can pass `runner: ubuntu-latest` to `changes.yml`.
The hosted runner is used only when the caller’s repository visibility is `public`.
Private, internal and unknown visibility stay self-hosted; the default follows
[control routing](../.github/actions/runner-select/README.md#labels-and-priority).

## Concurrency

Put this at the workflow level. A new push supersedes the pull request's run; a
merge-group or trunk run is never cancelled.

```yaml
concurrency:
  group: ${{ github.workflow }}-${{ (github.event.pull_request.number || github.event.inputs.code-pr) && format('pr-{0}', github.event.pull_request.number || github.event.inputs.code-pr) || format('{0}-{1}', github.event_name, github.ref) }}
  cancel-in-progress: ${{ github.event_name == 'pull_request' }}
```

Rule R9 of the conformance check
reports every pull-request workflow without it. Use `cancel-in-progress: false`
for deploy and release workflows so bursts cannot starve production.

## Triggers

The [fleet delivery policy](build-once-ci-policy.md) uses the same PR checks
for internal and external changes. On queued branches, wait for green `ci-ok`
on the PR head before enqueueing. The queue requires another `ci-ok` on the
combined tree before squash merge. The starter handles `pull_request` (opened,
synchronize, reopened), `merge_group` and explicit `workflow_dispatch`.
Keep one separate post-merge producer for the landed revision.
Do not add a duplicate `push: main` suite. Install the companion
[`pr-metadata.yml`](../workflow-templates/pr-metadata.yml). Keep `pr-metadata` separate from
`ci-ok` and preserve any existing metadata requirement. Its own concurrency group handles PR title/body
edits and `ready_for_review` without starting or cancelling code CI. It never
publishes `ci-ok`; the code workflow retains its exact-head dependencies.
Base-branch edits dispatch code explicitly after a head/ref check. The dispatch
carries the PR number, base branch, base and head SHAs, and immutable merge SHA.
Its verdict refuses a changed target base. Each base-edit metadata run has a
unique concurrency key so later text edits cannot discard that dispatch.
PR numbers isolate fork branches and trunk pushes; an explicit retarget dispatch
shares only its intended PR's code group. Bot PRs dispatch both metadata and
code workflows. The code verdict does not validate PR text.
Draft pushes run the same affected tests as ready PRs. A bare `push`
on every branch plus `pull_request` runs each commit twice. For docs, rely on
the `changes` job rather than trigger-level `paths-ignore`: a skipped required
workflow never reports, which blocks the merge; a skipped job does report.

## Gating

1. `changes` first (seconds, standard runner).
2. Cheap gate - format, lint, typecheck, unit tests - `needs: changes`.
3. Heavy jobs - release build, e2e, iOS, Android, matrices - `needs: [changes, gate]`, so a lint failure never pays for a build.
4. `ci-ok`: `if: always() && !cancelled()`, `needs:` every job above, then
   `needs-pass`. Require `ci-ok` on both PRs and merge groups.
   Dependency failures still
   produce a red verdict; cancellation of the workflow suppresses its stale
   verdict so the replacement run alone decides the current head. Skipped jobs
   (a docs-only change) count as success; failed/cancelled dependencies fail
   whenever the verdict runs. List `changes` as `required` so a broken filter
   never reads as green.

Every PR- or merge-group-triggered job belongs to the `ci-ok` transitive
`needs` graph. Run the shared [`workflow-lint`](../.github/actions/workflow-lint/README.md)
action in a gate dependency, as both code starters do. It rejects independent
test workflows that the verdict cannot await. Expose required work through
`workflow_call` and include the caller in the gate. Intentionally nonblocking
workflows use a header declaration with a written reason:

```yaml
# optimistic-merge: advisory — Nonblocking diagnostic report.
```

The metadata companion explicitly declares its separate code-verdict role;
repositories still require its independent check. A missing coverage declaration
fails even in legacy `contract-mode: report-only`; that setting only softens
older timeout and failure-masking findings. Repositories that retain independent
required checks can commit the [resolved v2 expected-check declaration](../.github/actions/workflow-lint/README.md#resolved-expected-check-declaration).
The lint compiles its names/events/filters from workflow source and blocks drift;
verdict runtimes read only that immutable data.

## Verify Once

1. Select behavior checks from the real PR or queue diff. Keep a stable
   `ci-ok` aggregate that requires the planner and waits for selected jobs;
   a proven path skip can pass, but a failing selected job cannot. Include
   SQL and migration integrity files in `migration-guard`; include the UI,
   shared UI packages, lockfiles and Playwright config in the console lane.
   If the diff is unavailable, run the lanes rather than silently skipping.
2. In high-contention repos, use `ci-range` in `mode: merge-group` to
   authenticate the successful native PR leaf and `ci-ok` on the exact
   `HEAD^{tree}`, with the same default-branch base. Never infer a match
   from a PR head SHA or a green check name. A moved base, another queued
   change, incomplete evidence, or a tree mismatch runs the affected suite.
   Use the same inputs/toolchain on both events for reusable checks.
3. Keep a single formal producer on `push: main`. Reuse exact inputs when
   the source policy permits. Never treat a PR, queue, nightly
   or manual check as authorization for a deployment that requires native
   trunk proof.
4. Where `module_size_scan.py` exists, freeze it at **≥1,500 lines**,
   production code only. Exclude all tests, fixtures and test-only modules;
   do not ratchet the threshold downward.

Optional nightly checks cover distinct behavior (for example an extended
browser matrix) rather than gating PRs against mutable external dependencies.

## Dependency advisory checks

Package-manager audits read a mutable registry and must not gate pull requests
or merge groups. Unlaunched products defer them to launch; launched products
use the existing update bot's advisory repairs and a separate scheduled
default-branch audit. See [dependency-audits.md](dependency-audits.md) for
ownership, adoption and the `workflow-lint` guard.

## Runners

- Light jobs (lint, docs, scripts): `sylphx-linux-standard`.
  Never `-xlarge` or `-2xlarge`.
- The fast-path starter runs `plan` and `ci-ok` on `sylphx-linux-control-merge`
  for `merge_group` and protected-main `workflow_dispatch`, otherwise
  `sylphx-linux-control`. It assumes a served organization and self-hosted
  runners. For other callers, use the [standard template's guarded expression](../workflow-templates/standard-ci.yml).
- Fast-path verdict jobs (`ci-ok`, `verified`, any `source-ci/pass` alias) use
  `if: always() && !cancelled()`. `always()` preserves failure reporting;
  `!cancelled()` prevents a
  superseded workflow from posting a stale red aggregate beside its replacement
  or holding the workflow's concurrency group while waiting for a verdict seat.
  Merge-group and trunk runs are never superseded by PR concurrency. Do not
  change needs-pass to treat cancelled dependencies as success.
- Merge-group runs use the `-merge` lane (`sylphx-linux-standard-merge`,
  `sylphx-linux-xlarge-merge`) so they never queue behind the pull-request
  backlog: `runs-on: ${{ github.event_name == 'merge_group' && '...-merge' || '...' }}`.
- xlarge only per job, after a measured need (a compile that is CPU-bound and
  more than 10 minutes on standard).
- Set `timeout-minutes` on every job.

## Cache keys

`cache-toolchain` keys are `<toolchain>-<os>-<arch>-<extra-key>-<hash of
lockfiles>` with a restore prefix, so a lockfile change restores the nearest
cache and saves a new one. Pass `extra-key` for a matrix leg. Unity's Library
cache is keyed by `Packages/manifest.json`, `packages-lock.json` and
`ProjectVersion.txt`.

## Third-party actions

Pin third-party actions by full commit SHA, with the version in a trailing comment.
Enterprise `.github` actions and workflows may use `@main` or a merged full
commit SHA (`# main` lets Renovate track it):

```yaml
- uses: SylphxAI/.github/.github/actions/stack-conformance@main
```

The existing Renovate grouped auto-merge configuration follows shared `main`
and keeps these pins current. Stack conformance rejects missing `# main`
comments offline, including in private callers. The shared source repository
is exempt from this check to avoid updating its own pins on every commit.
When a shared release introduces rules, update caller pins and adopt only
base-existing findings for those new rules in the same pull request. Use the
[offline adoption helper](stack-conformance.md#adopting-new-rules-with-a-pin-bump);
existing rule ratchets may only shrink. There is no separate pin updater.

## Resolved check completeness

Repositories adopting the resolved v2 declaration commit the generated JSON and
are enrolled in an organization ruleset requiring the
[trusted verifier workflow](../.github/workflows/expected-checks.yml) from
`SylphxAI/.github` at a full SHA. Do not copy the verifier into a consumer repo:
its PR could otherwise replace that check with a same-name no-op.

Generate canonical data with `expected_checks.py --write`. The trusted verifier
compares it with source from the exact evaluated Git tree, independently on PRs
and merge groups. The runnerless verdict requires present, schema-valid JSON at
the evaluated SHA. Independently, the org rule requires success from the pinned verifier
source; GitHub enforces its identity at enqueue/merge. Ordinary REST check
metadata cannot authenticate that source, so the runtime must not guess from
check names, Actions app identity or `referenced_workflows`. Final merge safety
uses the merge-group tree; PR-head declarations do not claim to cover later base changes.
Consistent workflow/JSON policy edits still require high-risk CI-config review.
See [the declaration contract](../.github/actions/workflow-lint/README.md#resolved-expected-check-declaration).
