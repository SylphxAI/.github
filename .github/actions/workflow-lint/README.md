# Workflow lint

The action runs checksum-pinned actionlint 1.7.12, the pre-merge performance
rule, and a workflow contract check. Actionlint resolves `needs` and `steps`
references and rejects malformed workflows; contract mode never disables it
when the default full lint is selected.

The performance rule permits `lhci collect`, which records reports without
asserting budgets. Before merge, `lhci assert --config=path.json` is allowed
only when the repository-local JSON declares score thresholds exclusively for
accessibility, best-practices and SEO. JavaScript configs, timing categories,
metrics, presets, budget files and extra CLI overrides remain refused. An
explicit step condition excluding `pull_request`, `pull_request_target` and
`merge_group` with `&&` permits that step's post-merge Lighthouse assertion;
it exempts neither its job nor another step. Dependency audit policy is unchanged.

```yaml
- uses: SylphxAI/.github/.github/actions/workflow-lint@main
  with:
    contract-mode: enforce
```

The default `rules: all` runs full lint. To check only bounded artifact retention and
diagnostic uploads (without actionlint or the other contract rules), use
`rules: artifact-retention`. Existing findings are not exemptions to the selected
rule. Invalid or empty `rules` values fail closed. For an offline scoped check:

```sh
WORKFLOW_LINT_RULES=artifact-retention python3 path/to/workflow-lint/contract.py
```

For SylphxAI, Cubeage, EpiowAI and OzyrixLtd, full lint also publishes the
[nine skill triggers](../../../docs/standards/agent-native-standards.md)
from the action's own registry in the job summary. Even in report-only mode,
tracked `JiTTests/` scratch directories fail the 90/10 test-lifetime check.
Use an untracked scratch directory for spec-derived catching tests. Delivered
customer repositories remain exempt. No consumer policy file is needed.

With full lint selected, the contract scans `.github/workflows/*.yml` and `*.yaml` in the checkout:

- Workflow and job concurrency groups (including shorthand) must not use
  `github.run_id`, `github.run_attempt`, `github.run_number` or `github.sha`, even in
  report-only mode. Group by workflow and ref or PR number instead so a new
  commit can supersede an earlier run. For independent runs (e.g. distribution),
  the following exact pair also works, optionally prefixed on `group` with a
  literal namespace and reusable `inputs` fields. Only PRs share a key:
  `cancel-in-progress: false` alone cannot protect a second pending release.

  ```yaml
  concurrency:
    group: ${{ github.event_name == 'pull_request' && format('{0}-pr-{1}', github.workflow, github.event.pull_request.number) || format('{0}-run-{1}', github.workflow, github.run_id) }}
    cancel-in-progress: ${{ github.event_name == 'pull_request' }}
  ```

- Every executable job declares `timeout-minutes`. A reusable-workflow call
  job cannot have this field under GitHub's schema; check the called workflow's
  executable jobs instead.
- Jobs on the transitive `needs` graph of `ci-ok`, a job named `ci-ok`, or a
  job using the shared `needs-pass`/`ci-ok` action cannot set `continue-on-error`
  except to literal `false`, at job or step level, or run `|| true`. The only
  step exception is a 3-day artifact upload that runs exclusively on `failure()`:
  ignoring an error in that upload cannot mask the failure that triggered it.
- Without an explicit aggregate graph, the legacy failure-masking check still
  treats every job as required.
- New remote `uses:` references to enterprise `.github` actions and reusable
  workflows (except the two Money actions below) must use `@main`, including in local composite actions under
  `.github/actions`. Full lint rejects new, changed or duplicated SHA pins
  even in report-only mode. An existing SHA pin can remain only if the same
  reference already occurs in the same file and job at the event base; without
  a readable base, no SHA pins are grandfathered. This does not change checkout
  provenance or the requirement to SHA-pin third-party actions.

- `SylphxAI/.github/.github/actions/money-catalogue-apply` and its sibling
  `money-access-verify` require a lowercase 40-hex SHA, including in composites.
  Neither `@main` nor a grandfathered mutable ref satisfies the Money contract.

Standalone workflows need no special comments or links to a local ci-ok.
GitHub rulesets determine which checks are required for a merge.

`contract-mode: report-only` emits warnings and a count for legacy timeout
and failure-propagation findings. Enrolled declaration drift, manual approval/maintenance booking, `actions/upload-artifact` policy violations and
[R8 merge-lane routing](../../../docs/merge-lane.md) remain blocking in either
mode. R8 follows all workflows in the checkout and their local reusable calls,
including matrices, input defaults and job conditions, using the same core as
the fleet audit.
Runner selectors are evaluated separately for each declared triggering event;
local reusable workflows inherit the caller's event. PR labels and supplied
inputs remain unknown until bound, so every reachable pool is checked. A PR
label filter is absent on merge groups. Unsupported or unresolved runner
selectors fail closed with the construct or context named in the finding.
R8 applies only to merge groups; IO prerequisites apply whenever any event can
reach the IO pool. An unreachable IO literal does not allocate an IO runner.
It is the initial default so callers can inventory and repair violations before
switching their gate to `enforce`. The org-wide rollout must pin the new action,
repair the inventory, require its gate, and then change the shared default to
`enforce`; publishing this action alone does not complete that rollout.

Delivered customer repositories are excluded via the same `sylphx_delivery`
property check as the performance rule. In Actions, an unreadable property
skips the rule rather than changing a customer's workflow.

The runner needs Python 3 and pip. The action installs PyYAML 6.0.4 into a
runner-temporary directory; it does not modify the runner's system packages.
For an offline inventory after installing that dependency, run from the repo:

```sh
CONTRACT_MODE=report-only python3 path/to/workflow-lint/contract.py
```

`ignore` and `args` configure actionlint only; the contract always scans the
checkout's workflows. Python tests are `python -m unittest discover -s tests
-p test_workflow_contract.py` from the shared action repository.


## Concurrency

Use native GitHub Actions concurrency for the workflow's needs. For mixed PR
and deployment workflows, scope cancellation to superseded PR runs and use
separate run groups for deployments that must finish. A shared group can evict
older pending runs even when cancel-in-progress is false. See [GitHub workflow
concurrency](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency).

## Resolved expected-check declaration

Repositories with independently triggered required checks enroll by committing
`.github/required-workflow-checks.json` and requiring the SHA-pinned
[organization verifier workflow](../../workflows/expected-checks.yml) in an
organization ruleset. **A verifier installed inside the evaluated repository
cannot establish trust:** the PR could replace it with a same-name no-op.
Do not install a consumer-local verifier workflow.

The [v2 schema](expected-checks.schema.json) is runtime data, not a second YAML
interpreter. Generate it from a checkout with:

```sh
python3 path/to/workflow-lint/expected_checks.py --write
```

The compiler resolves exact check names, triggering events and path filters from
that checkout. Enrolled drift blocks even in `report-only` mode. Repositories
without the file are not enrolled automatically. A declaration alone activates
neither a required workflow nor a verdict runtime.

Each record has `name`, `workflow`, `events`, `paths` and `paths_ignore`. Distinct
event filters produce separate records: a filtered PR run cannot make an
unconditional merge-group run optional. `paths: null` means always required;
ignore-only triggers normalize to `paths: ["**"]` plus the original
`paths_ignore`. The shared [glob vectors](../../../tests/fixtures/github-path-glob-vectors.json)
cover GitHub's documented grammar, including ordered exclusion/reinclusion;
Python `fnmatch` is not equivalent. Unsupported syntax is refused. Conditional
or matrix children need a direct, always-running aggregate that executes the
pinned shared `needs-pass`/`ci-ok` action over `toJSON(needs)`, without advisory
exemptions. The job guard must remain true after failure and cancellation;
`always() && success()`, `always() && !cancelled()`, or an `always()` string
literal cannot prove a boundary. Reusable `ci-ok` closures are pruned only across
these proven direct edges; a no-op aggregate or transitive pass-through is not
evidence of failure propagation. Required expression/matrix check names are refused; immutable
reusable calls expand to `caller / callee` names. A local call nested inside a
remote reusable stays in that remote repository at the same SHA. Literal non-matrix
producer names are checked before pruning covered jobs, including reusable
children and advisory workflows: a covered success cannot stand in for an
independent check with the same name. A matrix's unsuffixed base name is not a
literal emitted check identity and is not added to this census; required matrix
identities still need a proven static completion boundary.

Consumers match the complete changed-file set: PR base...head from fully
paginated PR files (GitHub's 3,000-file cap fails closed), or the whole merge
group's event `base_sha`...`head_sha`, never only the current PR's files. Unknown,
incomplete or empty diffs cannot prove irrelevance. Unrepresentable event
relevance is always required. A runtime reads JSON at the evaluated SHA and never
parses workflow YAML.

Completeness uses **two independent gates**. The verdict runtime requires a
present, schema-valid declaration at the evaluated SHA and evaluates its
resolved check identities. The organization ruleset separately requires the
pinned verifier workflow to succeed; GitHub enforces that workflow's identity
at enqueue/merge. A consumer-local same-name no-op cannot satisfy the rule.

Do not try to authenticate the organization verifier from ordinary REST check
metadata. The execution test on 2026-11-06 UTC showed that both required-source
and consumer-local runs report the target repository and local-relative
workflow path, with empty `referenced_workflows`. GitHub Actions app identity,
check name and `CheckRun.isRequired` do not prove which source executed. The
organization rule, not a guessed runtime provenance field, is the trust anchor.
A forged/incomplete declaration may mislead the runtime but cannot pass the
independent trusted verifier and cannot merge.

The org-required source checks out consumer and verifier separately. Verifier
code comes from `SylphxAI/.github` at `github.workflow_sha`, never from consumer
code. It checks consumer HEAD against PR head / merge-group SHA, reads workflow
YAML and declaration bytes from that **Git tree**, and compares canonical output
byte-for-byte. A dirty working tree cannot add, omit or shadow a check. Only
`.github/workflows/*.yml` and `*.yaml` are workflows; nested directories cannot
shadow a top-level file. Its reserved verifier record is always emitted;
consumer-local checks may not reuse the name. Missing or drifted declarations
refuse. A path-selected lint job is not the trusted completeness receipt.

**Boundary:** PR declarations bind the PR head. Ordinary PR Actions may use the
synthetic PR merge commit for local workflow source, so head-only verification
does not claim to describe base-branch changes introduced after divergence.
Mandatory merge-group verification over the actual merge-group tree is the
final merge-safety receipt. A PR that changes YAML and JSON consistently (for
example deleting a test job) is a CI-configuration change, not generator drift.
The verifier does not decide whether the requested test policy is appropriate.

The same execution test proved `github.workflow_sha` equals the organization
rule's pinned source SHA, while `github.sha` identifies the target PR merge.
Pin the org rule to source repository `SylphxAI/.github` (ID `1091169653`), path
`.github/workflows/expected-checks.yml`, and the published full source SHA.
Stage declarations before activating the rule. At coordinated cutoff enable
the source rule, runtime declaration consumption and the temporary poller's
verifier requirement together. Existing PR heads without the declaration need
a normal branch update; missing data never means an empty inventory.


## IO pool prerequisites

Jobs whose evaluated `runs-on` can select `sylphx-linux-io` (including expressions,
lists, label mappings and literal matrix choices) must meet these blocking rules even
in report-only mode. Publishing the checker does not activate this runner pool.

1. No inline `run:` steps.
2. Third-party remote actions use a full 40-hex commit SHA. Enterprise
   `.github` remote actions track `@main`, subject to the shrinking SHA-pin
   baseline described above. The checker does not fetch or recurse into them.
3. Local actions require an identifiable preceding checkout of `SylphxAI/.github`
   with an explicit 40-hex `ref`. The checkout path must provide the action;
   conditional, PR-head, dynamic-ref and unrelated checkouts do not qualify.
4. For `workflow_run`, the job condition or every io routing branch requires
   `github.event.workflow_run.head_repository.full_name == github.repository`.
   Mentioning the comparison in an unrelated OR branch does not qualify.
5. Job-level permissions explicitly include `contents: read`. Other permitted
   read scopes are `actions`, `pull-requests`, `checks` and `statuses`; write
   scopes are refused. Secrets are refused, including inherited workflow
   environment values and dynamic secret lookup.

Run `python -m unittest discover -s tests -p 'test_*contract.py'` for the workflow
contract and io prerequisite cases. The permission and expression semantics are
based on the [GitHub workflow syntax](https://docs.github.com/en/actions/writing-workflows/workflow-syntax-for-github-actions)
read on 2026-11-06 UTC. Expressions whose io safety cannot be established must
use the explicit job condition or a conjunction on each io branch.

## Artifact retention

GitHub Actions artifact storage is a metered organization quota (GB-hours per
billing cycle); once spent, every `actions/upload-artifact` in the organization
fails until usage drains. For multi-MB CI handoffs, use
`SylphxAI/.github/.github/actions/run-store` (`build-cache`/Ceph RGW, `$0`
GitHub storage; see [`docs/run-store.md`](../../../docs/run-store.md)) instead.

When a workflow (`.github/workflows/*.yml`, `*.yaml`) or local composite action
(`.github/actions/**/action.yml`, `action.yaml`) invokes
`actions/upload-artifact` or a sub-action such as `actions/upload-artifact/merge`,
every step must set an explicit literal integer `with.retention-days` from
`1` to `7`. Missing, zero, non-integer, expression-based, or ambiguous
values fail. The old release-proof header cannot raise the seven-day cap.

- **Diagnostics (logs, screenshots, reports):** use `if: failure()`,
  `retention-days: 3`, and `continue-on-error: true`. This skips uploads on
  success and keeps a storage error from obscuring the original failure.
  For CI workflows and local composite actions, the artifact rule rejects
  diagnostic `always()` uploads without literal `continue-on-error: true`.
  The full contract still disallows masking failures on required paths outside
  the narrowly defined failure-only upload.
- **Cross-job handoffs:** use `retention-days: 1`. The handoff exemption from the
  diagnostic check requires the same explicit literal artifact name in an
  `actions/download-artifact` step of a downstream job (via `needs`) in the
  same workflow run. Dynamic names, unnamed/wildcard downloads, other runs,
  and downloads in the same job do not establish a handoff. A composite
  action alone cannot prove a cross-job handoff.
- **Release binaries (IPA, AAB, APK):** use `retention-days: 3` to `7`.
  Workflows triggered only by `release`, `workflow_dispatch`, or
  `workflow_call` can keep a bounded `always()` deliverable or publication
  receipt. A workflow with any other trigger, or a local reusable workflow
  reached from such a workflow, still receives the CI diagnostic check.
  The standalone lint cannot resolve callers in other repositories.

The rule checks all workflow triggers and blocks in both `report-only` and
`enforce` modes. Confirmed delivered and explicitly hands-off/legacy repositories
retain their existing exemptions. An unreadable delivery property does not
skip the artifact rule.

### Consumer rollout

Callers using `@main` receive shared updates as they land. Except for those two Money actions, replace existing
enterprise SHA pins with `@main` instead of rotating them to another SHA.

1. Inventory workflows and local composite actions offline with
   `WORKFLOW_LINT_RULES=artifact-retention python3 path/to/workflow-lint/contract.py`.
2. Use [run-store](../../../docs/run-store.md) for large handoffs and apply the
   policy above to remaining uploads before advancing the pin.
3. Move the repository's `workflow-lint` reference to `@main` in the same PR (or add a
   rule-scoped `rules: artifact-retention` step in repositories not yet using
   full `workflow-lint`).

Tests are `python -m unittest discover -s tests -p test_artifact_retention.py`.
