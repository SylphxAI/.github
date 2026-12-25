# Shared-action pin provenance and drift

`SylphxAI/.github`, `Cubeage/.github`, `EpiowAI/.github`, and `OzyrixLtd/.github`
can publish reusable workflows and actions to callers on `@main`:

```yaml
- uses: SylphxAI/.github/.github/actions/ci-ok@main
```

Other remote actions and reusable workflows require a full 40-hex commit SHA.
For an active shared source already pinned to a SHA, use a merged main commit and add a `# main`
comment to let Renovate keep it current. References inside the shared source
itself don't require that comment. No other branch, tag, or short SHA is accepted.

The checker captures each referenced source's `main` once as an immutable anchor.
A full SHA must be reachable from that anchor; `@main` resolves to the anchor.
The exact workflow or action metadata and nested source dependencies are checked.
Unknown commits, missing files, or incomplete proof fail closed. The standalone
check and fleet drift audit also reject active API pins more than seven days
behind the main commit. Stack conformance checks syntax offline; it does not
claim that a SHA is reachable.

## Retired APIs

These `SylphxAI/.github` paths no longer exist on `main`. Their last supported
revision is `3bbd7afab21f454b3646cc7f1d8b8e637e146273`.

| Retired path | Migration |
| --- | --- |
| `.github/actions/needs-pass`, `.github/actions/ci-ok-polling` | [ci-ok](ci-ok.md) with explicit dependencies, nonempty required IDs and separate metadata checks. Keep external status proofs. |
| `.github/workflows/changes.yml` | [ci-range plan job](ci-template.md) with fail-closed lane selection. |
| `.github/workflows/shared-baseline-check.yml` | Retain [public-source and SQL checks](shared-baseline-check.md) plus `policy-ratchet`; do not drop checks when changing the plan. |
| `.github/workflows/rust-check.yml` | [Rust CI](rust-ci.md) for builds; it is not the legacy CLI dispatch protocol. |
| `.github/workflows/release.yml`, `.github/workflows/publish-npm.yml` | Retain [audited publishing](specs/release-workflow.md) in the release owner. The existing npm caller uses the immutable workflow. |
| `.github/workflows/image-attest-lane.yml` | Keep digest, source, receipt and predicate verification; use the [attestation job contract](standards/ci-5-gate-standard.md). |

Migrate rather than adding new callers. For a caller already pinned to an old
commit, keep the immutable reference or advance it in place to the last
supported revision above. **Remove `# main`** so Renovate cannot move it to
a missing target. The workflow lint baseline limits maintenance to existing
occurrences of the same API in the same file and job. The drift audit accepts
only that final revision beyond the age limit. Ancestry, exact target, nested
references and permission checks still apply. A pin freezes the referenced
file, not any nested `@main` calls it makes.

## Local use

```bash
python3 scripts/action_pin_drift_check.py check --dir CALLER --repository ORG/REPO
```

Add `--shared-source /path/to/shared-checkout` for offline review against a
complete, nonshallow `refs/remotes/origin/main` snapshot. Local `HEAD` is not a
substitute for that anchor.

```bash
python3 scripts/action_pin_drift_check.py audit --org ORG --public-only
python3 scripts/action_pin_drift_check.py watcher --org ORG --public-only
```

Pass each organization with `--org`. The audit skips archived and hands-off
repositories. It includes the shared source with the exception described above.
An unreadable repository or organization listing fails; an acquisition failure
cannot become a zero-repository pass. All GitHub operations are read-only.

## On-demand use

The scheduled action-pin-drift workflow is retired. Renovate already maintains
shared-action pins; a second periodic audit does not update them. The CLI remains
available for targeted investigation and for the source-proof reader used by
other tools. It uses the caller's existing read-only identity.

## Watch the watcher

The same script has a second audit, `watcher`, for a different silent failure:
`red-main` is the fleet's safety net for a red trunk, and it is a shared
`.github` workflow, so one mistake can disarm it everywhere at once.

The caller's guard is exactly:

```
github.event_name == 'workflow_dispatch'
|| (github.event.workflow_run.conclusion == 'failure' && github.event.workflow_run.head_branch == 'main')
```

so a run appears for a manual dispatch or for a `Verify` that concluded
`failure` on the trunk. But **a green conclusion is not a repair**: the
classification step can emit `verdict=infra`, or the handler can stop on an
already-in-hand revert, after which the repair steps are skipped and the run
still ends `success`. A run can also be recorded with conclusion `skipped`,
which is not a response at all.

`watcher --org ORG` therefore keys on the repair, not the conclusion. It fails a
repository whose trunk had a `Verify` run conclude `failure` with no `Red main`
run that reached its repair step (`Revert the culprit or report it`, which runs a
revert or the report path for a migration hold, a protected pull request or an
infra verdict) inside `RED_MAIN_WINDOW_MINUTES` (30) minutes of it. On
2026-10-14 `SylphxAI/keel` had three consecutive trunk `Verify` failures, and
every `Red main` run since either was `skipped` or ended green at classification
without a repair; the same shape was present on other repositories.

The window anchors on `run_started_at` (the moment the `Verify` run began, queue
waits excluded), so a merely queued or slow run does not read as unhandled. One
`actions/runs/<id>/jobs` read per candidate run is what proves the repair.

## Tests

`tests/test_action_pin_drift_check.py` covers full-SHA/comment rules, recent
feature commits, missing target files, both action metadata extensions, exact
workflow paths, cached proof, missing acquisition, drift age and public scope.

`tests/test_shared_pin_provenance_gate.py` exercises SHA format and token
compatibility through the stack action shell without remote pin reads.

The watcher tests distinguish a skipped or classification-only Red main run
from one that reached its repair step inside the response window.
