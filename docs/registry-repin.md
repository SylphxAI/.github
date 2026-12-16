# Registry repin jobs

Run from a clean private consumer checkout on main. These are the two entry
points for the private successor to the tag/PR action. They do not register
or enable a workflow. Pin the shared scripts by commit and keep the index
checkout outside the consumer worktree.

1. With **read-only** credentials, check out SylphxAI/cargo-index main at
   depth one, persisting no credentials. Configure the consumer's ordinary
   Cargo read grants, including any secondary private registry. Run
   python3 /tools/registry.py /index craton (Keel) or replace craton with
   keel (direct engine clients). The resolver uses the newest stable matching
   provenance, requires matching non-yanked index rows and archive SHA-256s,
   exact same-train edges, and checks Cargo's resolved locks. Never publish
   these private archives or cache them across trust boundaries.
2. Revoke the read lease. Run python3 /tools/land.py --dry-run verify.yml:verified
   to inspect the diff without any write. For live runs remove --dry-run;
   GH_TOKEN requires contents:write and actions:write in this consumer only.
   Supply all required checks as workflow.yml:aggregate arguments. The consumer
   must support full workflow_dispatch on protected sylphx-repin/* branches.
   Each dispatch requests a run ID directly (GitHub REST Actions workflows,
   Create a workflow dispatch event, return_run_details). The exact SHA,
   branch, repository, workflow path, attempt, conclusion, job labels and
   required aggregate are checked. The push is a normal fast-forward from the
   unchanged main parent. Failed candidates remain inspectable. A new run
   must re-resolve against the current main. A workflow-token push does not
   trigger another push workflow: use independent scheduled release discovery.

Use a single non-cancelling concurrency group per consumer. Configure a job
timeout that covers queue delay and the full suite. This only handles exact
private Cargo edges; a missing migration, new registry permission or changed
API must be resolved at its source, never by ignoring a failed check.

## Main-only in-job verification

Consumers that test a local commit in the same main job instead of dispatching
another workflow should use the pinned `registry-repin` composite action, **not**
`land.py`. It uses the existing read-only Cargo grant and GitHub CLI to take a
private index snapshot outside the source tree. No Git credential is persisted.
The caller owns unconditional grant cleanup, validation of the changed paths,
consumer tests, checking the main SHA again, and any subsequent fast-forward.
The resolver has no repository write step. A no-op reports `changed=false`.
