# Runner spend contract

GitHub spend stays US$0. Standard `ubuntu-latest` is allowed only when the
executing repository is affirmatively public. Reusable workflows execute and
bill in their **caller's** context, not this public library's context.

Use this selector for a fixed hosted job:

```yaml
runs-on: ${{ github.event.repository.visibility == 'public' && 'ubuntu-latest' || 'sylphx-linux-standard' }}
```

Rust's optional `runs-on` input adds `inputs.runs-on == 'ubuntu-latest'` after
the visibility check. Inputs can choose an allowed label, never establish
visibility. Missing, private, internal or unknown visibility stays self-hosted.
Do not use `!repository.private` or `repository.private == false`: a missing
property is null, and Actions' truthiness/loose equality can admit it.

## Required library check

`tests/test_reusable_runner_spend.py` runs in the required Project control
unit-test job. It checks **every** `workflow_call` workflow, including workflows
with no local caller, and every action metadata file. Its scanner,
`scripts/reusable_runner_spend.py`, accepts only these constructive proofs:

- A literal `sylphx-linux-*` label, or a literal list containing `self-hosted`.
- A `format(...)` whose first argument is a literal starting with
  `sylphx-linux-`, before any interpolation.
- A runner input constrained by `startsWith(input, 'sylphx-linux-')`, returning
  that same input or a literal self-hosted fallback.
- The affirmative visibility expression above, optionally followed by an
  explicit `ubuntu-latest` input comparison, with a self-hosted fallback.

Unrecognized expressions fail closed, rather than being declared safe after
sampling a few inputs. Nested workflows must resolve to this inspected library;
an uninspected remote workflow is refused. Actions inherit the job's runner and
may not declare `runs-on`. No shared action was changed for this contract.

The named Rust tests cover private, public and missing-repository payloads on
`pull_request`, `push`, `merge_group`, `workflow_dispatch` and `schedule`, with
and without the hosted override. Omitted input preserves both existing sizes
and their same-size merge labels.

## Historical caller compatibility census

Read 2026-11-06 UTC using org-wide GitHub code search across SylphxAI and
Cubeage, then fetching each matched default-branch workflow through the API:

| Reusable workflow | Matched calling workflow files | Actual runner choices |
| --- | ---: | --- |
| `image-lane.yml` | 14 (16 calling jobs) | Default `sylphx-linux-standard`; explicit `sylphx-linux-standard-merge`, `sylphx-linux-large-merge` |
| `changes.yml` | 7 | `sylphx-linux-standard`, `sylphx-linux-standard-merge` |
| `rust-ci.yml` | 2 | This public repository opts into `ubuntu-latest`; the private caller omits the new input |

Thus the image/changes self-hosted-family constraint preserves every observed
caller value. No private caller in this indexed census passes Rust's hosted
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

[Private runner spend](https://github.com/SylphxAI/.github/blob/4584202dbe272fee3ff4e590164b72fd46461c78/.github/workflows/private-runner-spend.yml)
is an immutable ruleset workflow, not a workflow to copy into each caller.
Keep that protected source pin: the path is no longer published on `main`.
Do not retire the rule without independent proof of native enforcement.
It reads workflow blobs at the exact PR merge or queue commit with one
read-only GraphQL query. Unrelated Git links cannot break checkout. It
never runs a consumer script or uses the consumer's checkout as the verifier.
Public repos are outside the rule; the workflow also skips public events.

`scripts/private_runner_spend.py ROOT` inspects every workflow including
manual releases and local reusable workflows. Unknown selectors fail closed.
Use a literal self-hosted label, a label array requiring `self-hosted`, the
shared runner planner without a visibility override, or an expression whose
possible private and missing-visibility outcomes are all self-hosted. A job
`if` alone is not proof. For JSON runner matrices, use static include rows.

Active shared library calls at `@main` inherit the library checks above.
The five [retired workflows](action-pin-drift-check.md#retired-apis) have exact
reviewed entries for the last provider commit only in addition to prior reviews.
Their `@main` calls are refused. Other calls
are limited to named shared workflows and reviewed immutable references. For
a new pin, review the target revision, nested calls and forwarded runner inputs
first. Add the SHA-256 of the entire `owner/repo/.github/workflows/file.yml@SHA`
string (no trailing newline) to `policy/runner-spend-pins.txt` so private
paths need not be published. The deployed ruleset does not read this working copy's pin list.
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
