# SylphxAI GitHub Organization Configuration

This repository owns organization-level GitHub configuration: community health
files, the organization profile, issue and pull-request templates, brand
references, repository templates, reusable workflows, and shared GitHub
Actions.

## Boundary

It owns reusable GitHub surfaces that serve more than one repository. Product
code, repository-specific policy, runtime state, delivery evidence and task records stay with their owning systems.

Public surfaces:

- `profile/README.md` and `.github/*` community health files
- `.github/workflows/release.yml`
- `.github/workflows/rust-check.yml` ([docs/rust-check.md](docs/rust-check.md))
- `.github/workflows/publish-npm.yml`
- `.github/workflows/red-main.yml`
- `.github/workflows/circuit-breaker-audit.yml` ([docs/public-repo-consumers.md](docs/public-repo-consumers.md))
- `.github/actions/*`
  ([docs/stack-conformance.md](docs/stack-conformance.md) for `stack-conformance`)
- `workflow-templates/` (starter workflows)
- `templates/`, `brand/`, and `COMPANY.md`

Live standards and instructions are in Spiron (`org:standards/*` and workspace skills).

## Delivery

Changes merged to `main` are consumed directly by GitHub. There is no separate
runtime deploy. `.github/workflows/project-control.yml` validates the shared
Changesets publisher; reusable workflow or action changes also require a
successful consumer invocation.

Repository ingestion stays outside this repository's delivery checks.

Platform repository renaming and shared-policy compatibility are documented in
[docs/platform-repository-rename.md](docs/platform-repository-rename.md).
