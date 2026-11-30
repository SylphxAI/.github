# Contribution metadata

Both `ci-ok` and `needs-pass` run the shared contribution check before returning
a pre-merge verdict. Repositories with another required verdict can invoke
`.github/actions/contribution-policy` directly from that job. Pin the shared
repository via `@main`, or a released full commit SHA followed by `# main`.

The single configuration is [policy/contribution-policy.json](../policy/contribution-policy.json).
Author and committer names and email addresses must match one configured pair
and its permitted role exactly. GitHub's verified identity is committer-only.
Bot exceptions are individual identities, never an email domain or a
name suffix. The approved pairs were read from actual Renovate, application,
and GitHub merge commits. Ordinary identity checks do not establish who
operated an account; GitHub-generated exceptions also require server-verified
signature provenance.

GitHub can use Kyle's account email (`shtse8@gmail.com`) when it creates queue
squashes, branch-update merges, and web edits. The `github_generated` policy
permits Kyle's default or account email only with `GitHub <noreply@github.com>`
as committer and a verified GitHub signature. The checker reads the immutable
commit's REST metadata, matches its SHA and identities, and compares the fetched
Git object's signing payload byte for byte with the verified payload. Only the
embedded `gpgsig` header is excluded; message bytes, tree, parents, timestamps,
and other headers must match exactly. REST's display message can omit a final
newline and is not the signature authority. The `web-flow` committer account
and a valid signature are still required. An unsigned look-alike fails even with Kyle's default
email. Kyle's pushed commits continue to use `Kyle Tse <hi@kylet.se>`; Gmail
with an ordinary committer fails. The exception never waives commit-message or
PR-text checks, and merge-group membership must still resolve completely.

A merge-queue squash commit is authored by the account that opened the pull
request, not by the branch's commit authors. Any account may open a pull request.
The desk and automation Apps (`renovate[bot]`, `sylphx-ai[bot]`,
`sylphx-builder[bot]`, `sylphx-desk-studio[bot]`, `sylphx-desk-services[bot]`
and `github-actions[bot]`) are `github_generated` authors identified by their
numeric noreply email. Their queue squash passes under the same verified
GitHub signature rule as Kyle's account email; an unsigned or look-alike bot
commit still fails.

The red-main handler writes the builder App ID (not the bot account ID) in its
unsigned Git author and committer email. That separate alias is admitted only
on same-repository `auto-revert/` pull requests targeting the default branch,
opened by the exact builder bot account. GitHub's repository activity must show
that account created the ref at the exact checked head. Each introduced commit
must be a single-parent inverse of a commit already on the named red trunk
revision. The checker independently replays each inverse and compares the
resulting tree; a copied title, trailer, label, or Git identity is not proof.
This uses the existing `contents: read` and `pull-requests: read` access and
works independently of mutable PR text checks. The builder's existing normal
commit and signed queue-squash identities are unchanged.

The check rejects attribution trailers, tool coauthors, and the configured
coordination identifiers in commit messages and PR titles and bodies. Ordinary
discussion of a product, model, generator, or command is allowed. Findings name
the rule and location without repeating the rejected text.

Commit metadata comes from immutable Git objects rather than the PR commits
API, whose results stop at 250 commits. Only commits introduced by the change
are checked. A merge group resolves synthetic commits through the paginated
merge queue, binding each to its original PR head. Earlier merged entries are
resolved through their introducing PR. Every range commit must be covered.
The check reads the original commits and current metadata of those PRs. A manual dispatch on an
open PR head runs the same policy. Post-merge push events do not recheck old
history. Missing permissions, missing PR metadata, unreadable Git objects, and
metadata changing during a read fail the check.

A REST metadata GET that receives HTTP 503, a socket timeout, or a connection
reset can make at most three total attempts with unchanged request identity
and credentials. The two waits use one- and two-second backoff plus up to one
second of jitter; each attempt retains the 30-second socket timeout. A `Retry-After` delay or HTTP-date is honored as a minimum wait. An invalid
value or a wait above 30 seconds fails closed instead of retrying early. The
reader closes each failed response before waiting and reports only the status
or fixed error category and the attempt, never the body, URL, credentials, or
header values.
Exhausted acquisition still exits 2; successful acquisition still runs every
metadata, identity and provenance check. Other HTTP statuses, rate-limit
indicators, other I/O errors, malformed responses, and GraphQL POST reads are
not retried. Non-status failures report the request method and a fixed error
category, not raw exception text. This bounded read recovery never reruns
tests, jobs or workflows or replaces their evidence.

This behavior follows [HTTP 503 and Retry-After semantics](https://www.rfc-editor.org/rfc/rfc9110.html#section-15.6.4)
(RFC 9110 §§15.6.4 and 10.2.3, read 2026-11-03 at 13:29:52 UTC). The attempt and wait limits are
local acquisition budgets, not a claim that a provider outage will recover in
that window. GitHub's [REST troubleshooting guidance](https://docs.github.com/en/rest/using-the-rest-api/troubleshooting-the-rest-api)
(read 2026-11-03 at 13:29:51 UTC) distinguishes rate limits from server/timeout
failures; this
reader never retries a quota or authorization refusal.

Callers grant `contents: read` and `pull-requests: read` to the verdict job
and every reusable workflow through which it runs. `pull-requests: write`
also supplies the read. Stack conformance follows the actual local and shared
workflow/action chain and checks workflow defaults, job overrides and reusable
caller ceilings. Missing read fails with `caller workflow lacks pull-requests: read`;
baseline adoption cannot seed or waive this admission error. Preserve other
required scopes, including producer writes and OIDC. The metadata reader uses
the same actionable message for a PR-access permission refusal, while rate limits
and other acquisition failures retain separate diagnostics. Install
[`pr-metadata.yml`](../workflow-templates/pr-metadata.yml) beside the code CI
workflow, pin its action to the adopted release, and require its `pr-metadata`
check separately after observing it on PR heads and merge groups. It handles
`opened`, `synchronize`, `reopened`, `edited`, and `ready_for_review`; its
separate concurrency group supersedes metadata checks only. Keep
`merge_group` enabled to recheck current PR text immediately before merge.
Path filters must not omit the metadata check. An optional job alone does not
enforce the policy. After requiring that producer, set
`separate-pr-metadata: 'true'` on every code verdict action, including nested
Verify jobs. The default remains `false` for existing callers. The opt-in
keeps immutable commit identities/messages and secret checks in code CI while
moving mutable PR text to its separate required producer. This lets a
title/body correction recover metadata without leaving successful code CI red.
The legacy cross-workflow `ci-ok` action also excludes `pr-metadata` from its
code verdict when opted in.

Code workflows accept only `opened`, `synchronize`, and `reopened` PR events.
Title/body edits and marking ready never start or cancel code CI, and metadata
workflows never publish `ci-ok`. A push runs the same affected tests for drafts
and ready PRs, so marking ready cannot reveal a suite that never ran. Retain
the code job dependencies and required-job settings: metadata success cannot
replace evidence for the exact head.

Keep code `workflow_dispatch` enabled. The metadata job dispatches it only for
`changes.base` retargeting, after checking the current PR head and branch ref;
title/body edits and readiness make no dispatch request. Retargeted fork PRs
fail metadata until a push or reopen supplies new code validation. The
metadata job needs `actions: write` for retargeting, plus its read permissions.
Retarget dispatches bind the PR number and base branch as well as the immutable
base/head/merge SHAs. The code verdict rechecks that target before accepting
evidence, and the added-commit secret gate scans the same base..head range.
A separate concurrency key for each base edit preserves its dispatch even when
a title/body edit arrives while it is pending or running.
Change its `pr-base-ci` workflow filename if the code file is not `ci.yml`.

Bot-created PRs dispatch both producers: list `pr-metadata.yml` before the code
workflow in the bot's `ci-workflows`, and add `pr-metadata` to its required
check list. Both metadata and code starters accept `workflow_dispatch`.

### Existing PR heads without the metadata workflow

An existing PR can retain a merge definition from before the companion was
installed. Editing that PR can start its old code workflow and still produce no
metadata check. Install and verify the companion before requiring it, and
refresh existing PR branches through their normal source owner when their
stored workflow definition predates the companion.

Use the supported branch-update operation with the exact current head, then
observe the resulting branch ref, PR head and native `pr-metadata` workflow.
An accepted asynchronous update is not a completed update; inspect the branch
and PR before sending another request. The new head receives ordinary code CI
and metadata validation, then enters the normal merge queue. No check is copied
from the previous head. A later title/body edit or readiness change uses the
installed metadata-only path and preserves that head's code evidence.

A generic Check Run created through the API is not a supported replacement for
this migration. On PR #360, an exact-head, PR-associated successful
`pr-metadata` Check Run from GitHub Actions remained expected in GitHub's merge
box despite the API marking it required and successful. The same publisher
worked on other PRs, so its API response does not establish merge eligibility.
The source-only backfill workflow and publisher have been removed. Keep both
required checks and their GitHub Actions identity (integration 15368); never
relax a gate or manufacture code evidence to recover a missing producer.

Before requiring a new release, run the checker over all merged PRs from the
last seven days across the complete active repository inventory. Keep the
fixed time window, pagination receipts, exact findings, and classification of
each refusal. Correct false positives before enforcement. Historical commit
findings are recorded separately and never exempt new commits. Delivered
customer repositories and other excluded repositories stay outside rollout.

Run the acceptance fixtures and acquisition tests with:

```sh
python3 -m unittest discover -s tests -p test_contribution_policy.py
```

An offline snapshot can use the same entry point as CI:

```sh
python3 .github/actions/contribution-policy/contribution_policy.py --input snapshot.json --report report.json
```

The snapshot has `pull_request` (`title`, `body`) and `commits` (REST commit
objects) fields. Exit status is 0 for clean metadata, 1 for findings, and 2 for
incomplete acquisition or invalid input. There is no caller-controlled waiver.
