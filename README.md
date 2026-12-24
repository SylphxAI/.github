# SylphxAI/.github

Shared GitHub configuration for the SylphxAI organization: the
[organization profile](profile/README.md), default community health files
(code of conduct, contributing guide, security policy, issue and pull request
templates), and reusable GitHub Actions.

## Shared actions

Use one from another repository with
`uses: SylphxAI/.github/.github/actions/<name>@<full-commit-SHA> # main`.

| Action | What it does |
| --- | --- |
| [brand](.github/actions/brand/README.md) | Builds brand assets or checks provenance hashes and surface copies, with caller-owned masters and data |
| [ci-policy](docs/ci-policy.md) | Short contribution metadata and added-commit secret checks, without a CI aggregate verdict or polling |
| [ci-ok](.github/actions/ci-ok/action.yml) | Requires named job dependencies to succeed, with contribution metadata and added-commit secret checks; [caller migration](docs/ci-ok.md) |
| [ci-ok-polling](.github/actions/ci-ok-polling/README.md) | Legacy cross-workflow verdict that fails immediately on concluded failures; prefer explicit job dependencies |
| [native-bridge-check](docs/native-bridge-check.md) | Checks Lua and Unity Android dispatch names against the exact pinned SDK release artifact |
| [contribution-policy](docs/contribution-policy.md) | Checks commit identities and public pull request metadata in a separate workflow or explicit policy job |
| [migration-guard](docs/migration-guard.md) | Refuses destructive PostgreSQL/MySQL migrations, edits to merged SQL migrations, and unsafe changes to schema snapshots |
| [setup-ci-test](docs/ci-test.md) | Installs `ci-test`, which requires fresh evidence of executed libtest, JUnit or Vitest tests and preserves runner failures |
| [main-red-gate](.github/actions/main-red-gate/action.yml) | Stop the line: while the trunk's newest conclusive Verify run is red and its way back is in motion, a merge group is admitted only for a revert, a live-outage fix or a pull request labelled `main-red-fix`; a red trunk with nothing in motion admits with a warning |
| [needs-pass](.github/actions/needs-pass/action.yml) | The aggregate verdict of a workflow, including [added-commit secret scanning](docs/secret-scan.md) on PRs and merge groups. A skipped job never counts as passing a required check outside `merge_group`: list PR-time jobs in `required-unless-merge-group` so a `workflow_dispatch` run cannot post a green check over a red one |
| [merge-lane](docs/merge-lane.md) | Workflow-lint and fleet-audit rule for same-size merge pools and local reusable call graphs |
| [workflow-lint](.github/actions/workflow-lint/README.md) | Actionlint syntax/reference checks, pre-merge performance rules, and job timeout/required-path failure contracts (report-only inventory or enforce) |
| [expected-checks](.github/actions/workflow-lint/README.md#resolved-expected-check-declaration) | Verifies canonical, evaluated-SHA expected-check JSON through a SHA-pinned organization-required workflow |
| [extension-store-gate](docs/extension-store-gate.md) | Checks browser extension ZIP size, manifest permissions, and bundle contents before store submission |
| [secret-scan](.github/actions/secret-scan/action.yml) | Runs gitleaks over added commits; reports locations without values and accepts exact reasoned exceptions |
| [literal-address-guard](.github/actions/literal-address-guard/README.md) | Rejects newly added infrastructure-owned IP literals from a freshly generated inventory, with exact declaration-scalar authorizations |
| [plain-language](.github/actions/plain-language/action.yml) | Warns about coined terms on the lines a pull request adds |
| [identifiers](.github/actions/identifiers/action.yml) | Fails when a change adds an id generator, or a text or serial primary key, that is not a UUIDv7 |
| [chat-senders](.github/actions/chat-senders/README.md) | Fails when a change adds a direct Telegram, Slack or Discord chat-API host outside the action's allow-list; products send chat through Notify |
| [stack-conformance](docs/stack-conformance.md) | Rejects new backend stack and migration-engine departures; reports fixed baseline entries as notices |
| [zh-hant](.github/actions/zh-hant/action.yml) | Fails when a change adds a Simplified-only character to Traditional Chinese text |
| [Broker CI actions](docs/broker-ci-actions.md) | One-repository Broker exchange and top-level-identity red-main adapter |
| [git-app-credentials](.github/actions/git-app-credentials/action.yml) | Creates a job-scoped GitHub App token for private git and cargo fetches |
| [cache-toolchain](.github/actions/cache-toolchain/action.yml) | Dependency cache keyed per toolchain (cargo, bun, npm, pnpm, gradle, unity) |
| [run-store](docs/run-store.md) | Hands a file or directory between the jobs of a run through the BuildCache gateway, keyed by run id; CI never depends on GitHub artifact storage |
| [setup-keel-tools](docs/setup-keel-tools.md) | The keel CLI at the title's `KEEL_PIN` and the wasm-bindgen CLI at its `Cargo.lock` version, cached per pin so a warm run takes seconds |
| [setup-sylphx-cli](.github/actions/setup-sylphx-cli/action.yml) | Installs a pinned `@sylphx/cli` |
| [setup-changesets-publisher](.github/actions/setup-changesets-publisher/action.yml) | Installs the Changesets publish command used by release workflows |

Reusable workflows are in [.github/workflows](.github/workflows); the CI fast-path recipe (`changes.yml`, `cache-toolchain`, `ci-fast-path` starter) is [docs/ci-template.md](docs/ci-template.md).

The image lane accepts `source-sha` for post-verification dispatches. Pass the
verified commit both as `source-sha` and `tag`; checkout and build evidence bind
that commit even when the dispatch runs after `main` advances. An omitted
`source-sha` keeps the triggering commit as the source.

The image lane's promotion digest is the authenticated `Docker-Content-Digest`
from a manifest HEAD using the OCI/Docker index and manifest types accepted by
the runtime. It then reads that exact digest and verifies its bytes before
comparing the published content with the local OCI layout. A separately
negotiated `skopeo --raw` response is not a promotion identity: an index and its
child manifest can expose the same image content but have different digests.
Missing headers, an unreadable digest, or inconsistent identity/content fail
publication readback; the scoped publisher credential never appears in logs.

The same credential helper supports declared read-only CI consumers with
`--identity github-oidc --actions pull`; see
[registry pull credentials](docs/registry-pull-auth.md). The default remains
the existing publisher's `pull,push` request.

## 3-Patch Circuit Breaker

The [weekly audit](.github/workflows/circuit-breaker-audit.yml) reports policy and CI
paths touched by more than two commits in 14 days. A trip calls for a root-boundary
refactor, not another patch. The summary also shows what share of commits touched
at least one matched path. A commit touching multiple policy files counts once
in that share. This is a commit metric, not a count of pull requests.

The default operation is `audit`, including calls from other workflows regardless
of their schedule. Select `prune` for [cache retention](docs/actions-cache-retention.md)
or `oracle` for [live checks](docs/live-surface-oracle.md). Direct dispatches can
also select `baseline` for a [settings dry run](docs/repository-settings.md) or
`consumers` for the [public repository sweep](docs/public-repo-consumers.md).

Call the workflow from a scheduled workflow or a CI job:

```yaml
jobs:
  policy-churn:
    uses: SylphxAI/.github/.github/workflows/circuit-breaker-audit.yml@main
```

Defaults are report-only. Set `max-policy-share: '5.0'` to report breaches without
failing the run. Use `with: {fail-on-trip: true, max-policy-share: '5.0'}`
to fail if any path exceeds its touch limit or the repository exceeds 5% policy
commits. The share limit compares the unrounded percentage; equality passes.
Use `days`, `max-touches`, or newline-separated `extra-globs` to adjust the scan.
In an existing job, the [composite action](.github/actions/circuit-breaker-audit/action.yml)
takes the same inputs after a checkout with `fetch-depth: 0`.

Audit complete local worktrees (their current HEADs) with
`python3 scripts/circuit_breaker_audit.py . /path/to/another/repo`.
JSON goes to stdout and Markdown to stderr unless redirected with `--markdown`.
To publish the policy share from CI, see [publishing to project targets](docs/circuit-breaker-audit.md).

## Repository settings

Eligible repositories allow auto-merge, delete merged PR heads, and do not require
approvals on their default branch. See [repository settings](docs/repository-settings.md)
and [the reconciler](scripts/reconcile_repo_baseline.py).

Shared branch integrity is inherited from Enterprise. The property-scoped `ci-ok`
rule remains organization-level because the Enterprise API refused the candidate.
Current scope, source payloads and the migration constraint are in
[Enterprise repository rules](docs/enterprise-rulesets.md). Merge queues remain
repository-level policy.

Under the [fleet delivery policy](docs/build-once-ci-policy.md), every change
here goes through a PR and the squash merge queue. Project control reports
`ci-ok` on both `pull_request` and `merge_group`, then verifies the landed
revision on `push` to `main`. PR metadata runs separately.
Check active branch rules for enforced gates.
