# Broker-backed CI actions

These source adapters are not evidence that a CI principal, TrustPolicy,
Connection or registry publisher has been deployed or approved. Keep caller
activation separate from source publication. No live exchange or publisher run
was executed to validate this change.

## Signed caller identity

When invoked directly, the `red-main` **action** runs inside the caller's top-level
job. It does not introduce a reusable workflow identity. Declare the actual
signed workflow and job demand; do not copy a previous reusable workflow grant
or replace `job_workflow_ref` with `workflow_ref` as though they meant the same
thing. The `red-main.yml` reusable workflow keeps its own signed identity,
public inputs, environment, concurrency and caller-token permissions.

GitHub primary sources read on 2026-11-03 at 18:00:09 UTC:
[OIDC with reusable workflows](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-with-reusable-workflows)
and [action metadata](https://docs.github.com/en/actions/reference/workflows-and-actions/metadata-syntax).
Composite steps cannot own job permissions, environments, timeouts or job
concurrency. Those belong to the top-level caller.

## One repository per exchange

`broker-write-token` retains `trust-policy`, `ci-name`, `repository`, `api-url`
and `soft-fail`. Optional `permissions` is a JSON permission map. Setting
`read-only: 'true'` requires explicit nonempty read permissions and selects
`ExchangeReadToken`, not an ordinary exchange followed by a client-side check.
There is no write-exchange fallback. Every call requests exactly one full
`owner/name` repository.

Optional `access-org` takes the canonical org ID that owns a tenant-managed
`github_federation` policy named by `ci-name`. When it is set, Access issuance
sends `{org, name, token}` and selects only that database policy. The issued key
must belong to the same org, or no Broker exchange is sent. When it is empty or
whitespace, issuance sends the unchanged `{name, token}` body for the static
`[[ci]]` declaration. A refused federated issuance never retries the static
namespace. `red-main` forwards the same `access-org` input to each of its Broker
exchanges.

The action reads the runner's OIDC URL/token directly, requests audience
`sylphx-access`, issues one Access key, waits for its native propagation
interval, then checks Whoami against the key's issued stable subject. Only the
typed HTTP 401 `key_not_yet_propagated` or `NOT_YET_PROPAGATED` response
can repeat, during readiness reads or the Broker exchange, at two-second
intervals within a 180-second deadline for each stage. Other 401 responses fail
immediately; Access issuance is never retried. No opt-in input is required.
Broker response bodies are not echoed; readiness refusals expose only bounded,
credential-redacted public error fields. The red-main workflow callers allow
10 minutes: 60 seconds native delay + two 180-second stages + two 65-second
OIDC/issuance calls + six seconds exchange overrun = 556 seconds, leaving
44 seconds for startup and output handling.

Outputs include `token`, `issuer`, `connection`, `expire-time`,
`token-exchange`, `permissions`, `repositories`, `app-slug` and `failure`. Returned repository,
permissions, resource parents and expiry are checked before exposing a token.
With explicit requested permissions, the returned set must match exactly except
for GitHub's implicit `metadata: read` when metadata was not requested. Any other
extra permission, changed level or missing requested permission refuses the
credential. An explicitly requested metadata level remains exact. This applies
to both exchange RPCs; selecting ordinary `ExchangeToken` does not enlarge an
explicit read-only request.
`expected-issuer` and `expected-connection` optionally pin the exact caller's
resources. There is no company-global issuer, Connection or bot-slug default.
When a bot identity is needed, pass `app-slug`; its public App id must equal the
Broker issuer. The action persists no provider token file or credential URL.

## Red main

`red-main` supports `mode: repair` and `mode: lifecycle`, retaining the
candidate, protection, verify-workflow and lifecycle-event inputs. It requires
`broker-trust-policy`, `broker-ci-name`, `broker-app-slug`; optional
`access-org`, endpoint and resource pins are forwarded. It only acts on its own caller repository.

The caller owns the self-hosted job, environment and repository concurrency;
use a 120-minute repair bound and grant `contents: read`, `actions: write`,
`issues: write`, `checks: read` and `id-token: write` to the workflow token.
Actions dispatch/read and a failed-mint notice use that separate workflow
authority. Source/issue/PR writes never fall back to it.

Repair still reads committed `sylphx.toml` before acting. It preserves the
classification, counted proof, confirmation, trace and migration protections.
Lifecycle requests only issues write plus metadata read. Repair requests
contents/issues/pull_requests/workflows write plus metadata read. A new Broker
token is issued after the potentially hour-long trace; failure prevents all
post-trace writes, without falling back to the old token. The bot identity is
derived from that freshly verified issuer/slug, not global App variables.

## Reusable workflow compatibility

The reusable workflow checks out only `SylphxAI/.github` at `job.workflow_sha`
and runs the action and its helpers from that checkout. A missing commit fails
closed. `@main` resolves once per run; a SHA pin stays on its own revision.
Older pinned workflows need no caller changes. Never use a caller checkout,
`github.sha`, `github.workflow_sha` or a floating nested action for this job.

The wrapper fixes `authority: workflow` (not a `workflow_call` input). Lifecycle
requires the App key and requests issues write only. Repair prefers a passed
or environment App key, otherwise uses a configured Broker policy (optional
CI name, inherited permissions), otherwise notifies with the workflow token.
Direct action callers default to `authority: broker` and must supply all three
Broker identity fields; missing credentials do not select a fallback.

Maintain the handler in `.github/actions/red-main/action.yml`. The wrapper
only owns jobs and input forwarding. Composite tests check pinning, credential
selection, post-trace refresh and shell syntax; fake-wire tests exercise the
Broker exchange. These are source tests, not deployed acceptance.
