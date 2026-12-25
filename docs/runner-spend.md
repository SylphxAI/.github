# Runner spend contract

GitHub spend stays US$0. Standard `ubuntu-latest` is allowed only when the
executing repository is affirmatively public. Reusable workflows execute and
bill in their **caller's** context, not this public library's context.

For a job that uses hosted capacity for all public callers:

```yaml
runs-on: ${{ github.event.repository.visibility == 'public' && 'ubuntu-latest' || github.event_name == 'merge_group' && 'sylphx-linux-merge' || 'sylphx-linux-standard' }}
```

For opt-in hosting (as in `rust-ci.yml`), additionally require
`inputs.runs-on == 'ubuntu-latest'` in the public branch. If any public caller
can stay self-hosted, guard the merge branch explicitly:

```yaml
runs-on: ${{ github.event_name == 'merge_group' && github.event.repository.visibility != 'public' && 'sylphx-linux-merge' || 'sylphx-linux-standard' }}
```

Missing, private, internal or unknown visibility stays self-hosted. Only those
callers use the dedicated xlarge merge pool, and only on `merge_group`.
Do not use `!repository.private` or `repository.private == false`: a missing
property is null, and Actions' truthiness/loose equality can admit it.

## Required library check

`tests/test_reusable_runner_spend.py` runs in the required Project control
unit-test job. It checks **every** `workflow_call` workflow, including workflows
with no local caller, and every action metadata file. Its scanner,
`scripts/reusable_runner_spend.py`, requires Linux selectors in this order:

1. Optional `ubuntu-latest` branch guarded by public visibility as above.
2. The nonpublic `merge_group` branch returning `sylphx-linux-merge`.
3. An ordinary literal `sylphx-linux-small`, `sylphx-linux-standard`,
   `sylphx-linux-large` or `sylphx-linux-xlarge` fallback. Exact input
   comparisons may select among those fixed sizes. Neither a prefix check
   nor `format()` may construct a runner label.

Literal capability lists containing `self-hosted` without Linux pool labels
are also accepted for devices.

Unrecognized expressions fail closed, rather than being declared safe after
sampling a few inputs. Nested workflows must resolve to this inspected library;
an uninspected remote workflow is refused. Actions inherit the job's runner and
may not declare `runs-on`.

The named Rust tests cover private, public and missing-repository payloads on
`pull_request`, `push`, `merge_group`, `workflow_dispatch` and `schedule`, with
and without the hosted override. Omitting the override retains self-hosted
routing, including the dedicated nonpublic merge pool.

## Caller compatibility census (historical)

Read 2026-11-06 UTC using org-wide GitHub code search across SylphxAI and
Cubeage, then fetching each matched default-branch workflow through the API:

| Reusable workflow | Matched calling workflow files | Actual runner choices |
| --- | ---: | --- |
| `image-lane.yml` | 14 (16 calling jobs) | Default `sylphx-linux-standard`; explicit `sylphx-linux-standard-merge`, `sylphx-linux-large-merge` |
| `changes.yml` | 7 | `sylphx-linux-standard`, `sylphx-linux-standard-merge` |
| `rust-ci.yml` | 2 | This public repository opts into `ubuntu-latest`; the private caller omits the new input |

These are historical inputs, not current labels. Select ordinary sizes and
let the workflow route merge groups. No private caller in this census used Rust's hosted
override. Code search covers indexed default branches, not unpublished branches
or external organizations; the fail-closed selector protects those callers too.

## Primary sources

Read 2026-11-06 UTC:

- [Reusable workflow reference: GitHub context and hosted runners](https://docs.github.com/en/actions/reference/workflows-and-actions/reusing-workflow-configurations):
  the called workflow's `github` context is always the caller's, and hosted
  runner assignment/billing uses the caller's context.
- [Contexts reference](https://docs.github.com/en/actions/reference/workflows-and-actions/contexts):
  `github.event` is the full webhook payload and a missing property evaluates
  to an empty value. No payload presence is assumed by this guard.
- [Repository object](https://docs.github.com/en/rest/repos/repos#get-a-repository):
  the repository object's `visibility` field identifies a public repository.
- [Expressions](https://docs.github.com/en/actions/reference/workflows-and-actions/expressions#operators):
  loose equality converts null and false to numeric zero; affirmative string
  equality avoids that false-public result.

## Private consumer gate

With a base commit, `stack-conformance@main` also runs this policy when a
first-party repository adds, edits or deletes a workflow. Unless visibility
is explicitly `public`, it checks all proposed workflows from Git objects,
including local reusable targets absent from a sparse checkout. Unrelated
changes (including registry entries) and standalone audits with no base do
not run this spend check. The delivered-customer skip is unchanged.

`private-runner-spend.yml` is a ruleset workflow for private repositories,
not a workflow to copy into each caller. Pin the source revision in the rule.
It reads workflow blobs at the exact PR merge or queue commit with one
read-only GraphQL query. Unrelated Git links cannot break checkout. It
never runs a consumer script or uses the consumer's checkout as the verifier.
Public repos are outside the rule; the workflow also skips public events.

`scripts/private_runner_spend.py ROOT` inspects every workflow including
manual releases and local reusable workflows. Unknown selectors fail closed.
Use the [shared planner](../.github/actions/runner-select/README.md) or an
explicit event selector as above. Ordinary Linux labels are valid only outside
nonpublic merge groups; a device capability list requiring `self-hosted`
does not exempt a Linux pool label from this rule. A job
`if` alone is not proof. For JSON runner matrices, use static include rows.

Shared library calls at `@main` inherit the library checks above. Other calls
are limited to named shared workflows and reviewed immutable references. For
a new pin, review the target revision, nested calls and forwarded runner inputs
first. Add the SHA-256 of the entire `owner/repo/.github/workflows/file.yml@SHA`
string (no trailing newline) to `policy/runner-spend-pins.txt` so private
paths need not be published. Advance the rule's source pin after verification.
The rule protects integration; it does not stop jobs already dispatched on a
feature branch. Billing stops are a separate control.

## Private fleet audit

Use a trusted, clean checkout of this library's protected main on a private
operator machine (Python 3.11+, PyYAML, authenticated `gh` with an org admin
view of all repositories, contents and organization billing usage). Use the
operator context, not a repository-scoped GitHub App. Never run in public CI
or upload the private report, even on failure.

```sh
private=$(mktemp -d)
python3 /path/to/checkout/scripts/private_ci_fleet.py "$private/audit.json"
```

Only aggregate JSON goes to stdout. The destination must be new, outside this
checkout (created mode 0600). Keep the directory private and remove it after
review. The report binds each non-archived private default branch to its SHA.
Scope comes from the optimistic-merge organization policy, not code search or
an operator-supplied subset. Hands-off entries are counted but not inspected.
Pagination and total counts must agree with the active private connection,
REST public count and, where returned, REST owned-private count. Empty
fleet, unknown coverage, missing heads, unreadable content and
violations cannot pass. No consumer checkout, workflow execution or writes.

- `adoption`: workflow/job, direct or shared @main caller and observed change
  filter, verified-tree reuse, range or cache primitive. Counts are repositories
  per primitive, not runtime hits. No evidence is drift.
- `workflows`, `lines`, `jobs`, `extra`, `violations`: bloat beyond the 5-Gate
  workflow allowlist (including declared classes), declaration and canonical CI
  structure checks against the target state, even during staged rollout. This
  does not replace full code, formal proof or migration checks.
- `source_guard`: private runner-selector proof for every workflow plus a
  separate reusable library check. Unsafe includes unknown selectors. Static
  policy **cannot establish billed usage**.
- `metering`: GitHub organization billing usage, current UTC month to date as
  reported. Sum Actions Minutes and associated gross and net USD for currently
  active private names only; ignore storage and public/archived usage. Any
  minutes (even fully discounted) or charges are drift. Empty or unavailable
  data, unknown units or unattributable runner rows prevent a zero verdict.
  Totals are for `measured_repos` only. Billing can lag; visibility is measured
  at audit time, not reconstructed for historical runs.

`status` describes source conformance only; always check `metering` separately.
Exit 0 requires a complete fleet, every source passing, a clean shared library
and measured zero. Exit 1 means drift or incomplete evidence (including any
hands-off or uninspectable repo); inspect the private JSON for the affected
stage. Exit 2 means invocation or audit failure. To reproduce the checks, run
`python3 -m pytest -q tests/test_private_ci_fleet.py` in the checkout.
