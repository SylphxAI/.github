# Stack conformance

The economy cache rule concerns player balances, grants, rewards, purchases and
entitlements. Infrastructure caches, credential permissions and queue leases do
not become player economy authority because a function contains `claim` or
`grant`. Reviewed repository domains live in the checker's immutable
`cache-economy-profiles.json`: Spiron has no player economy; Sylphx is checked in
Money and entitlement paths. Other rules still scan those repositories. The
domain policy is included in the checker source fingerprint, and existing cache
approval and shrinking-baseline checks still apply inside the economy domain.

`.github/actions/stack-conformance` fails a change that adds a departure from
the default stack defined in Org OS:
`org:standards/universal-application-engineering-standard` and
`org:rulings/de-glue-clean-cut-mandate`. The default is Rust backend services,
PostgreSQL service state, SolidJS web apps, and first-party schema migrations
with `sylphx migrate`. A repository lists its existing departures in
`.github/stack-departures.txt`, which may only shrink after rule adoption.
This is a ratchet in the style of Betterer, scoped like a Backstage Tech
Insights check: existing debt is recorded once, and new debt fails at the pull
request instead of being found by a later audit.

Content scans read regular files from the committed Git tree, never symlink
payloads or checkout contents. An ordinary TOML alias may point directly to a
tracked TOML file in the same checked source scope; only the target is scanned.
Policy inputs (for example workflows, baselines, `Cargo.toml`, and
`sylphx.toml`) must be regular files. Links outside the repository, dangling
links, chains, directory targets, and links that would hide a checked input are
refused. Git modes and object IDs still participate in source-bound checks.

## Passwordless auth surface

The optimistic gate runs `auth-surface: diff` in the required `stack` job on
pull requests and merge groups. It rejects new standalone auth routes, literal
password fields, and recognized public-web SMS sign-in calls without requiring
cleanup of unchanged legacy code. Missing base history cannot turn the gate
green. Existing callers are unchanged: upgrading the shared SHA alone leaves
the new stack input off.

AUTH-R2 still rejects account passwords and ambiguous masked inputs. Keep
third-party integration credentials masked with `type="password"`: outside
recognized auth paths and components, the same opening tag must have a literal
`label` or `aria-label` and a matching `id`, `name`, or simple value binding
(e.g. `label="Bot token" value={props.botToken}`). Recognized kinds are API
key, bot token, signing secret, webhook secret, provider token, client secret,
and access token. Client secrets and access tokens also require explicit
integration or provider context. Account/password signals, autocomplete other
than absent or literal `off`, and ambiguous attributes (such as spreads or
dynamic labels) prevent the exception. These fields need no baseline entry.

For web products, switch to `full` to audit the entire committed tree. For a
clean repository, omit `auth-baseline`. For an existing product, run these
commands from its checkout with `SHARED_CHECKOUT` pointing to the adopted
`SylphxAI/.github` revision. Generate records from the target branch's existing
commit, not from the PR head:

```sh
BASE_SHA=$(git rev-parse origin/main)
mkdir -p .github
python3 "$SHARED_CHECKOUT/.github/actions/auth-surface-guard/check.py" \
  --mode full --head "$BASE_SHA" --print-baseline > .github/auth-departures.txt
```

Inspect the records. Commit the baseline and workflow change in the same PR.
Update the existing required stack step rather than duplicating the auth check
in lint. Pin a published `SylphxAI/.github` main commit containing the feature:

```yaml
- uses: SylphxAI/.github/.github/actions/stack-conformance@main
  with:
    auth-surface: full
    auth-baseline: .github/auth-departures.txt
```

The separate auth departures file uses the stack ratchet's escaped path,
content digest, and occurrence convention. First adoption admits only findings
that already exist at the event base. Afterward the baseline may only shrink.
Fixed findings emit a notice for the stale record; cleanup can land separately. The rule adoption helper still handles other categories in
`stack-departures.txt`; it does not seed the caller's opt-in auth baseline.
No organization-specific allowlist is needed. As elsewhere in stack
conformance, only confirmed delivered customer repositories are skipped.

If unrelated stack checks block first-time adoption, use the
[standalone auth-surface-guard action](../.github/actions/auth-surface-guard/README.md)
as a required check on pull requests and merge groups. Its default strict diff
mode requires the event base commit (or an explicitly supplied base) to be
available in the checkout. Full mode can audit a single commit on push,
manual, or scheduled runs without a base. Supply a base when a strict audit
needs to prove that an auth departure is inherited. See the action README
for event defaults, recognizer scope, and the continuity exception.

## What counts as a departure

One line per departure, the same format in the baseline and in the output:

| Line | Found when |
| --- | --- |
| `migrations <sylphx.toml> <engine>` | a `sylphx.toml` sets `[database.migrations] engine` to a non-empty string other than `sylphx` (case-insensitive) |
| `migration-config <path> <engine>` | a tracked config is named `atlas.hcl` (engine `atlas`) or matches `drizzle.config.*` (engine `drizzle`) |
| `migration-package <package.json> <package>` | `drizzle-orm` or `drizzle-kit` is in `dependencies`, `optionalDependencies`, or `devDependencies` |
| `sqlite-runtime <Cargo.toml> rusqlite` | a Cargo package declares `rusqlite` in its normal or target-specific runtime dependencies, including renamed and workspace-inherited dependencies |
| `web-runtime <package.json> <package>` | An in-scope package declares `next` or `react` in `dependencies` or `optionalDependencies` (including npm aliases) |
| `ts-server <package.json> <package>` | a package's runtime `dependencies` include a TypeScript server framework (`hono`, `express`, `fastify`, `elysia`, `koa`, `@trpc/server`, `@nestjs/core`, `@hapi/hapi`, `h3`) |
| `bun-node-service <Dockerfile>` | a `dockerfile` named in `sylphx.toml` ends on a Bun or Node image, its command starts Bun or Node (or a shell script), and neither its nearest package nor a package its command names is a web app (`next`, `astro`, `vite`, `@sveltejs/kit`, `@solidjs/start`, `solid-js`, `vinxi`, ...) |
| `solar2d <build.settings>` | a retired Solar2D / Corona game project (`build.settings` defining a `settings = { ... }` table with a sibling `main.lua`) |

SolidStart apps served by Nitro and static sites are not `bun-node-service`
departures. Legacy React and Next.js apps are still classified as web apps, so
their runtime dependencies are reported as `web-runtime`, not as Bun/Node
backend services. Non-shipping comparison packages under a `bench`, `benches`, or
`benchmarks` directory segment are exempt from `web-runtime` only. A `web`,
`apps`, or `packages` segment before the benchmark segment keeps the package in
scope, as does a sibling `sylphx.toml` or a Dockerfile or launch path that the
manifest associates with the package. Root manifests and all paths outside
benchmark scopes remain in scope. TypeScript server, SQLite and migration
checks are unchanged. The dependency checks use declarations, not transitive
lockfile contents. Cargo dev/build dependencies and unused
workspace dependency declarations do not count as runtime; inherited runtime
use in CLI/local tool packages is tracked in the baseline, not exempt by name.
For container commands that
name a script under a generated directory, such as
`apps/web/.output/server/index.mjs`, the closest tracked package owns the
script. An inner package does not inherit a web dependency from its parent.
The stack departure scan skips
paths under `node_modules`, `vendor`, `target`, `dist`, `build`, `.next`,
`.output`, and `.vinxi`.

## Source-bound staged retirement

`solar2d` remains a retirement finding, not an active-engine classification.
A checker bump may stage independently observed existing inputs while a faithful
replacement is unfinished; it does not prove replacement parity or authorize a
live cutover. New staged records have this form:

```text
# stack-rule-adopted-v1 legacy/solar2d
solar2d <build.settings> <sha256>
```

The adoption helper independently scans base and candidate Git trees. It may
introduce this category only when every immutable, profile-verified old checker
predates Solar2D detection (or on initial checker onboarding). It reads historical
source as data; an old checker that already detected Solar2D cannot reset the
rule by adopting the new category name. Existing capability profile identities
stay unchanged. Missing or mismatched historical source fails closed.

The digest binds **every tracked entry below the project directory**, with its
relative path, Git mode and object identity. Binary assets, symlinks and gitlinks
are included, not only `build.settings` and `main.lua`. The ratchet file itself is
excluded to avoid self-reference; there are no caller-defined exclusions.
A root-level project consequently binds the rest of its repository too: this is
a conservative source boundary, not guessed Lua/asset coverage. Changes outside
a nested project remain possible, including source routing and modern-engine
work elsewhere in the monorepo.

At first staging and on later changes, candidate inputs must be an
identical-value subset of base inputs. New projects, new files, changed bytes,
renames and mode changes fail, even if a caller recomputes the digest. Deletions
may update a binding; deleting every bound input makes the record advisory. Keep the adoption
marker so it cannot reopen staging. `adoption.py adopt` also refreshes existing
bindings after deletion-only changes. Findings remain in `legacy_departures` in
the report while any bound input remains, even after deleting `build.settings`
or `main.lua`. Removing only a detector anchor cannot drop the binding or permit
changes to retained source. This is not proof that a live product
has been safely retired; its owner still verifies users and callers.

Historical path-only Solar2D records retain their existing shrinking ratchet;
new path-only records cannot replace source-bound adoption. Model, tenant-read,
architecture, SQL and other guards are unchanged and cannot be waived by this
record. An exact source relocation carries a committed binding through its
prefix-rooted view; it does not create permission to seed a new binding.

## Zero-Config Hosting

In group product repositories and those with a `sylphx.toml` at base or head,
the check rejects new Dockerfile paths (including `Dockerfile.*` and
`*.Dockerfile`, excluding `.dockerignore`) and new custom recipe references in
Hosting manifests. Renaming or reintroducing a removed path counts as new.
`hosted_dockerfiles` in the check report inventories the head even without a
base. Existing paths may be edited or retired; local baselines cannot grant
exceptions. Delivered customer repositories remain outside this check.

Use Hosting runtime detection for standard web and API services. Retire a
recipe and its references together only after verifying the replacement live.
For a genuinely new native or OS image, propose the narrow exception and its
runtime requirement in shared policy, not an app-local opt-out.

## Repository-local agent instructions

The required stack check rejects new tracked `AGENTS.md` and `CLAUDE.md` paths,
regardless of filename case or directory depth. A rename to a path absent at
the base counts as new. Put durable instructions in Workspace instructions or
Org/Domain knowledge so they're available without loading a repository.

An existing path is advisory: edits and deletions remain allowed. Test data
under an exact `fixtures`, `__fixtures__`, or `testdata` directory segment is exempt.
Without a base, the check reports matching paths as notices; `scan` lists them as
comments. Do not add `shadow-instruction-file` records to the stack baseline.

## Retired API hosts, FORCE RLS, and wholesale routes

These rules compare committed Git trees, not a local baseline file. Existing
debt can be edited in place or removed, but a new occurrence in a file (including
a rename destination) is a regression. With no Git base these rules do not block.

- **Retired split hosts:** Replace retired hostnames with `api.sylphx.com`,
  `registry.sylphx.com`, or `sylphx.ai` as directed by the finding. The live
  identity discovery hostname is not on the retired list. The product source
  rule below owns the six HQ #587 split API hosts in executable files.
- **FORCE RLS:** In `migrations/` and `drizzle/` SQL, pair `ENABLE ROW LEVEL
  SECURITY` with `FORCE ROW LEVEL SECURITY` on the same table. `FORCE` may be in
  a separate migration; removing the last matching `FORCE` is also a regression.
  The check recognizes direct PostgreSQL ALTER statements; it does not execute
  dynamic SQL or infer the active search path. Qualify non-public schemas.
- **Wholesale:** Outside `SylphxAI/sylphx`, use native Sylphx Money Partner-Resold
  wholesale, not a new `/partner-api/v1` handler or router mount. The check
  recognizes literal registration sites, not client calls or computed routes.

Test/fixture paths, Markdown, docs directories, and the checker itself are out
of scope. The retired-host rule also exempts the dedicated audit scripts and
the stack baseline. None of these rules can be waived by adding baseline records.

## New deployment, web and platform regressions

With a Git base, the checker refuses these new lines/blocks; it does not
require cleaning up inherited manifests or seed a baseline for these checks.
Results identify the rule, file and line in the annotations and under
`new_line_ratchets` in the JSON report.

| Rule | Refusal |
| --- | --- |
| `ha-no-public-max-instances-one` | Adding `max_instances = 1` to a public `[[services]]` entry in `sylphx.toml`. |
| `ha-tier1-min-instances-floor` | Adding a floor below two on a service marked `# ha-tier: 1` or `# always-on: <reason>`, including lowering a previously marked floor of two or more. |
| `ha-no-unwaived-recreate` | Adding `spec.strategy.type: Recreate` to an `apps/v1` Deployment. |
| `strict-env-isolation-required` | Adding a service block to a v2 manifest without `env_isolation = "strict"`. Editing an existing service does not trigger it. |
| `k8s-job-ttl-required` | Adding a standalone `batch/v1` Job without `spec.ttlSecondsAfterFinished`. A CronJob or embedded template is not a standalone Job. |
| `hq510-ssr-auth-theme-flash` | Adding both a null-initialized user/session hook and an effect that copies SSR props into its setter, or adding a literal theme-storage read at module/render scope. A `typeof window` branch in render still diverges at hydration. |
| `next-force-static-cache-bound` | Adding or changing an App Router `route.ts`/`route.tsx` that exports `dynamic = 'force-static'` without an explicit response `Cache-Control` header or a literal `revalidate` below one year. |
| `client-ad-conversion-postback` | Adding a direct browser POST/beacon to the Meta Graph conversion events or TikTok Business Events endpoint in `web/src/` or `apps/*/src/`. Attribute from the authoritative backend instead. |
| `product-platform-bypass` | Adding a literal direct AI/media/email/storage provider URL or retired Data/Events/Identity/Money/Storage/Auth host in a cataloged product app or game. Route through `api.sylphx.com` instead. |
| `engine-product-policy` | Adding a first-party privilege identifier or a fixed downstream product slug in executable source under `crates/`, `services/`, `kernel/` or `packages/` in Sylphx, Keel or AnyAgents. Supply identity and grants from caller policy instead. |
| `craton-purity` | Enforces `SylphxAI/craton` Layer-0 frozen `1+9+1` crates, strict owner DAG with dependency-free Core, unconditional `#![no_std]` + zero `std::`, zero forbidden I/O/UI/engine deps, zero downstream product/JV/founder/engine names or patent IDs, and DM #20 closed-source proprietary invariants (`publish = false` on every crate, zero `MIT`/`Apache-2.0` licenses or `LICENSE-MIT`/`LICENSE-APACHE`, zero `cargo publish`/`crates.io` workflows, allowing `Sylphx`/`Sylphx Limited` ownership text). |
| `retired-host-entity-contamination` | Adding retired split API hostnames (`api.data.sylphx.com`, `api.events.sylphx.com`) or cross-entity contamination (`mark.sylphx.com`, `cname.sylphx.com`, `trading as Sylphx Money`) on newly added lines in production, app, config, or active doc source across all 4 GitHub organizations (`SylphxAI`, `EpiowAI`, `Cubeage`, `OzyrixLtd`). Exempts test fixtures, ratchet self-definitions, historical ADRs/changelogs/migrations, explicit negative assertions/denylists, and exact owning Sylphx platform surfaces (`SylphxAI/sylphx`, `SylphxAI/infra`, `SylphxAI/readme-mark`, `SylphxAI/.github/profile/README.md`). |
| `no-bespoke-observability-sdk` | Adding a third-party observability or analytics SDK dependency (`@sentry/*`, `sentry*`, `posthog*`, `@datadog/*`, `dd-trace`, `ddtrace`, `newrelic`, `bugsnag`, `logrocket`, `mixpanel`, `amplitude`, `@vercel/analytics`, `@vercel/speed-insights`) to `package.json`, `Cargo.toml`, or `pyproject.toml` in product app repositories across all 4 GitHub organizations (excluding shared engine/infra repos in `NON_APPS`). Diff-scoped against the base manifest so inherited dependencies do not break unrelated edits; inherit upstream Sylphx Observe, Keel, or Sylphx Signal instead. |
| `no-silent-error-swallow` | Adding silent error swallowing on newly added lines in production JS/TS, Python, or Rust source across all 4 GitHub organizations: uncommented empty `catch {}` / `catch (err) {}` / `catch (_) {}`, uncommented `.catch(() => {})` / `.catch(() => undefined)` / `.catch(() => void 0)`, uncommented Python `except ...: pass`, Rust `.json().await.unwrap_or(Value::Null)` (or `serde_json::Value::Null`), and Rust empty `RecvError::Lagged(_) => {}` / `continue` without logging, counting, or resyncing. Excludes tests, specs, fixtures, migrations, stories, generated files, inline Rust `#[cfg(test)]`/`#[test]`, and JS/TS or Python handlers carrying an explicit explanatory comment. |
| `k8s-cronjob-bounds-required` | Adding a standalone `batch/v1` `CronJob` (defining `spec.schedule`) without `spec.concurrencyPolicy` (`Forbid` or `Replace`), positive `spec.jobTemplate.spec.activeDeadlineSeconds`, and either `successfulJobsHistoryLimit` + `failedJobsHistoryLimit` or `ttlSecondsAfterFinished` (HQ #713, R&D Std 2 `A12`/`G12`). Skips Helm templates and kustomize patches without `spec.schedule`. |
| `product-standard-opt-out-ttl` | Adding or editing a `[gates]` / `[gates.runtime]` `"opt_out"` or `[opt_outs.<gate>]` block in `product-standard.toml` or `game-standard.toml` without a non-empty `reason` and explicit ISO `expires_at` (`1..=90` days after `reviewed_at`, or `1..=30` days for `autonomous_commercial_os` unless `not_applicable = true`; HQ #713/#965, DM #1085/#1089, R&D Std 1 §3). Also validates `[commercial]` (`growth_level` in `0..=2` and `holdout_pct_min >= 5` when `growth_level >= 1`) and catches deletion-only edits that remove `expires_at` or `reason`. |
| `no-silent-conflict-swallow` | Adding `INSERT INTO <ledger/entitlement/billing/outbox table> ... ON CONFLICT ... DO NOTHING` (without `RETURNING`) or `INSERT [OR] IGNORE INTO <sensitive table>` on newly added lines in production `.sql`, Rust, JS/TS, Python, or Go files across all 4 GitHub organizations (HQ #713, R&D Std 2 `A10`/`A11`). Allows explicit `RETURNING` conflict inspection, `conflict-swallow-safe: <reason>` waivers for content-addressed immutable dedup, non-financial tables, tests, fixtures, migrations, and inline Rust `#[cfg(test)]`. |
| `no-string-matched-retry-whitelist` | Matching raw OS/runtime/sandbox/transport diagnostic strings (`os error 17`, `EXEC_OUTCOME_UNKNOWN`, `sandbox turn lease ended`, `heartbeat timed out`, `connection reset`, `broken pipe`) inside recovery/retry predicates on newly added lines in production source across all 4 GitHub organizations (HQ #934, R&D Std 2 `A12`/`G14`). Enforce closed typed `FaultClass::{Transient, Terminal(TerminalRefusal)}` (`Default = Auto-Resume`); allows `retry-string-waiver: <reason>` waivers, comments, error constructors, tests, and inline `#[cfg(test)]`. |
| `no-public-saas-plumbing-leak` | Exposing internal recovery or execution plumbing on customer-facing `/v1/*` routes (`/wake`, `/unstick`, `/repair`, `/reconcile`, `/reset-session`, `:placeCellWake`, `/resume_pending`), public `.proto` RPCs, or public OpenAPI/Rust response fields (`needs_resume`, `sandbox_binding`, `sandbox_recycle`, `unsettled_outbound`, `last_failed_turn`) on newly added lines across all 4 GitHub organizations (HQ #939, R&D Std 2 `A14`/`G14`). Exempts `/v1/internal/*`, `/v1/admin/*`, `/v1/operator/*`, `/v1/sre/*`, internal/admin/sre/operator directories, tests, and explicit `public-plumbing-waiver: <reason>`. |
| `no-operational-state-in-migrations` | Adding operational business records, account/role grants, SKU/catalog/GTIN mutations, or ad-hoc state DML (`INSERT ... VALUES`, `INSERT ... SELECT` without `FROM`, `UPDATE`/`DELETE` via `jsonb_to_recordset`/`unnest(ARRAY[...])` or literal record-identity `WHERE`, unscoped `DELETE FROM`, `MERGE ... USING (VALUES ...)`) on newly added lines in SQL migration files (`migrations/`, `migrations_pg/`, `drizzle/`) across all 4 GitHub organizations (Epiow #945, `Schema ⊥ State`, `database-migration-standard v1.2`). Automatically strips `CREATE FUNCTION`/`PROCEDURE`/`TRIGGER`/`RULE` DDL bodies while still inspecting `DO $$ ... $$` blocks, permits pure schema-coupled structural backfills (`INSERT INTO ... SELECT ... FROM ...`, column/FK hygiene without record literals) and migration ledger tables, and supports auditable `-- migration-state-safe: <reason>` waivers for rare immutable lookup bootstrap seeds. |
| `no-product-workloads-in-infra` | Adding new product/vertical business workload files, `kustomization.yaml` entries, or Kubernetes/ArgoCD workload identity fields (`name`, `namespace`, `path`, `image`, `repoURL`, `app`) naming downstream products (`hkmt`, `cubeage`, `tycoon`, `b2hk`, `epiow`, `ozyrix`, `luzzy`, `viszy`, `pixzy`, `tachyn`, `nutri`, `tryit`, `karozy`, `vozzy`, `spiron`, `partners`, `sylphx-growth`, etc.) under `infra/{addons,always-on,cells,clusters,databases}/` or `apps/` in `SylphxAI/infra` (DM #1127). Forward-only so retirement/drain edits to existing legacy files are never blocked; preserves shared platform addons, personal `desk` workstation, and family `minecraft`; unwaivable via `stack-departures.txt`. |
| `no-dual-migration-dirs` | Adding a `.sql` migration file into a competing root migration directory (`migrations/`, `migrations_pg/`, `drizzle/`, `db/migrations/`, `db/sql/`, `prisma/migrations/`) that differs from `sylphx.toml` `[database.migrations].dir`, or adding `.sql` files into competing `db/sql/` and `db/migrations/` directories under the same `<scope>/db/` parent (HQ #965, R&D Std 2 `A16`/`G16`). Independent services in a monorepo (`services/a/migrations` vs `services/b/migrations`) remain separate; unwaivable via `stack-departures.txt`. |
| `no-unbounded-dual-track` | Adding a new production source module whose filename explicitly introduces a legacy/compatibility dual-track shim (`legacy.*`, `*_legacy.*`, `legacy_{adapter,bridge,compat,fallback,handler,http,kata,proxy,route,router,runtime,server,client,shim,store,v1}*`, `compat_shim*`, `dual_track*`, `dual_write*`) without a bounded `dual-track-bridge: YYYY-MM-DD..YYYY-MM-DD` header strictly `1..=14` days long, or extending an existing `dual-track-bridge:` window past 14 days (HQ #965, R&D Std 2 `A16`/`G16`). Excludes guards (`legacy-guard.ts`), tests, fixtures, examples, benches, docs, migrations, and `.github/`; unwaivable via `stack-departures.txt`. |

Use a reasoned `# ha-singleton-fenced:`, `# ha-tier1-downgrade-approved:`,
or `# ha-recreate-fenced:` comment on or immediately above the affected
line, respectively. C5 allows intentional floors of at least two on annotated
request-driven autoscalers (`ha-tier-1: "true"` or `always-on: "true"`),
or when the same manifest stream contains a PDB selecting the target's pods
in the same namespace. The marker does not exempt single-replica YAML floors.

The checks recognize literal service blocks, Kubernetes block mappings and
ordinary TSX/JSX declarations; they do not render Helm, resolve YAML aliases,
or infer hydration behavior through arbitrary helper calls. Test fixtures,
GitHub workflow YAML, and UI tests and stories are out of scope.

The web checks also cover deletion-only changes that drop cache controls or
server-only boundaries. The conversion check recognizes literal endpoint calls
(including Meta IDs interpolated in templates); it is not a bundler or a data-flow
analysis. Server-only modules, framework API handlers, ordinary browser pixels,
first-party telemetry, and plain URL references are not conversion postbacks.

## Public boundary (zero knowledge)

The same Git-base ratchet checks new literal occurrences, not inherited copy or
customer-visible output inferred from runtime behavior:

- **API/app source:** Keep internal migration and control-plane field names,
  statuses, and provider headers out of API/application contracts.
- **Customer docs:** Describe the public API and supported workflows in
  `web/content/docs/`, `apps/*/docs/`, `page.tsx`, and MDX, without retired
  routing disclaimers or internal scheduler state.
- **White-label surfaces:** In `EpiowAI`, `Cubeage`, and `OzyrixLtd`, public
  source, CSP and the org profile must use the customer-facing entity’s own
  domains and legal identity. Backend configuration is not public copy.
- **Public legal copy:** Use approved recipient categories rather than named
  infrastructure or AI-routing suppliers covered by this group policy. The
  rule only checks legal/privacy/terms pages and their public content files.

Tests, fixtures, CI, internal specs/ADRs/runbooks, guard code, and baseline files
are excluded. The comparison is per literal and path: no baseline entries are
needed; once removed, a literal cannot be reintroduced at that path. As with
the retired-host ratchet, a check without a Git base does not enforce these rules.

## Shared workflow references

The stack action checks SHA format from the caller's Git tree without a
GitHub API lookup. A `# main` comment is useful for Renovate but not required
by this action. It does not verify ancestry, targets, or nested pin graphs.
Use a published commit when updating a pin. The shared source repository
itself may keep its own `@main` references. Contribution metadata permission
errors are still enforced by the contribution policy at runtime.

## Portfolio capability slots (DEC-1252/1310)

Tachyn, Luzzy, AnyAgents, Vozzy, Viszy, Growth and Epiow Minutes use Gateway
capability slots resolved in the Control Plane, **not** the alias exception below.
The stack action checks the committed PR or merge-group tree against its event
base independently of caller range and baseline inputs. No new vendor model
literals (including Muse and `-latest`) or `*_PROVIDER_GUARD` / `*_KILL_SWITCH`
flags in product source, deployment config (`sylphx.toml`, env, Dockerfiles,
YAML), workflows or SQL. Tests and fixtures are excluded. The budget is the
previous count of each exact token at that path. Removing a use retires it;
adding a copy or changing provider cannot spend another token's budget.
This is a lexical check, not detection of computed or encoded names.

From the shared repository, audit any product Git checkout without a baseline:

```sh
python3 -P .github/actions/stack-conformance/portfolio_models.py --root /path/to/app --full --head HEAD
```

Exit 1 lists debt by path, line and rule. Use `--base <commit>` instead of
`--full` to reproduce the mandatory ratchet. Neither reads uncommitted changes.

## Model versions in product source

Product code uses the organization's runtime default (omit the model id), or a
Sylphx AI alias of the form `<provider>/<line>-latest`, such as
`deepseek/deepseek-flash-latest`. The catalog and runtime decide whether that
alias exists and which dated revision it resolves to. CI checks this naming
contract offline; a live catalog request cannot change a pull request's result.

The policy follows the platform repository’s
[model identity, naming and price binding ADR](https://github.com/SylphxAI/cloud/blob/2eeaf2605f12ec2aec98b837870eccff5f66c0b0/docs/adr/ADR-01M58DAMBRRTBRYRD3HSQQVD1S-model-identity-naming-and-price-binding.md),
including the dated-provider-locator amendment in
[cloud#15331](https://github.com/SylphxAI/cloud/pull/15331). The cited source
commit is `2eeaf2605f12ec2aec98b837870eccff5f66c0b0`. Sylphx owns alias movement;
an upstream floating name is not the authority for the resolved revision.

Both dated ids (`gpt-5.1-2025-11-13`, `claude-opus-4-5-20251101`) and undated
version ids (`deepseek/deepseek-v4.1-flash`, `gpt-5.1`, `claude-opus-4-5`)
fail. The diagnostic tells the author to omit the id or use a catalog alias.
Recognition covers literal model names in Rust, Python, Go, JS/TS, C/C++, C#,
Java, Kotlin, Swift, Dart, Vue/Svelte, shell,
JSON, TOML, YAML, SQL and Protobuf. Variables, method names, comments,
documentation, tests (including inline Rust tests), fixtures and dependencies
are excluded. Computed or encoded ids still require semantic review.

Catalog and routing source in Sylphx owns upstream locators. The reasoned,
repository-and-path exemptions are declared in `model_pins.py`; every entry
has an exemption test and a test that the same path in a product still fails.
Other Sylphx source is checked normally. No repository-wide exemption is given
to Sylphx.

Existing hits use the normal baseline file with a rule-specific adoption marker:

```text
# model-alias-ratchet-v1
model-pin src/client.ts gpt-5.1-2025-11-13 1
```

A record is one path, model id and occurrence number; paths use URL escaping
for spaces. Moving a line within a file preserves its record, while copying
the same id creates a new occurrence that fails. First adoption can record
only hits independently scanned at the base commit. Thereafter the marker
cannot be removed, and stale records emit notices. An existing record can
move with its file when Git proves an unambiguous, byte-identical move: the old
file and record must be removed, the destination must be a new path, and the
same rule, model ID and occurrence must be found at both revisions. This does
not admit copies, edits or more occurrences, and does not replace migration
history checks. Other changes may only remove records.
This category does not reseed or loosen existing stack or architecture debt.
`scan --repository ORG/REPO` prints these records with the other categories.
When checking without a base, the committed baseline is used, as for the
original stack rules. The action supplies the event base by default on pull
requests and merge groups.

For staged adoption, change the shared-action SHA and baseline in the same PR
using the [offline adoption helper](#adopting-new-rules-with-a-pin-bump);
older checkers do not understand model-pin records. Keep `# main` after the SHA
so Renovate can discover subsequent shared-action commits. A workflow planner
must run stack conformance for source/config changes, not only manifests.

An optional `model-aliases` action input (`--model-aliases FILE` in the CLI)
can tighten alias admission to an offline catalog declaration. The JSON shape
is `version: 1`, `aliases: ["provider/line-latest", ...]`, and
`source: {repository: "SylphxAI/sylphx", commit: "<40-hex>", path: "...",
sha256: "<64-hex>"}`. This mode requires exact declared membership as well as
the naming contract and fails closed on an unreadable or invalid file. Refresh
the declaration from the catalog with its immutable provenance; no hand-kept
vendor-name list is used to authorize aliases. Until such an export is
published, the default naming-contract check is sufficient and has no catalog
availability dependency.

## Branch history in repository automation

Automation creates a fresh branch, pushes normally, and opens a pull request
through the repository's normal merge queue. The required `stack` lane refuses
literal branch pushes using `--force`, `-f` (including combined short options),
`--force-with-lease`, `--force-if-includes`, `+` refspecs or `--mirror`, and
GitHub branch-ref PATCH calls with `force=true`. The red-main handler creates
candidate and revert branches with a run/attempt suffix; a rejected create or
push preserves the existing remote branch and stops that attempt.

The recognizer reads shell scripts and libraries, workflow/action `run` blocks
(including nested workflows and root `action.yml`), package scripts, and
literal process calls in executable scripts. Literal shell helpers that forward
arguments to Git are followed without sourcing repository code. Commands in
comments, documentation and data strings are not executed commands. Computed
executables, arguments and refspecs remain a semantic review responsibility;
a passing static check is not a semantic census.

Explicit tag-only pushes are outside this branch-history rule.
Product VCS library methods offered to users are outside repository-automation scope.
Archived and delivered customer repositories are outside rollout scope.

Inherited occurrences use the same caller baseline, with an independent marker:

```text
# force-push-ratchet-v1
# stack-rule-adopted-v1 force-push
force-push scripts/publish.sh <command-sha256> 1
```

Use the [adoption helper](#adopting-new-rules-with-a-pin-bump) in the same PR as
the checker pin bump. Only exact base-existing, head-surviving occurrences may
seed a newly introduced rule. Each record binds the URL-escaped path, literal
command digest and occurrence number. Commands and remote URLs are omitted
from diagnostics because they may contain credentials. Moving a line preserves
its identity; copying or changing the command creates new debt and fails.
After adoption, markers cannot be removed, records cannot grow, and stale
records emit notices. Neither this rule nor its baseline loosens another
stack category. `scan` prints records for inspection; its output alone does
not authorize adoption. A run without a base checks the committed ratchet
against itself. Unreadable automation inputs fail the check.

The [2026-10-30 audit snapshot](https://github.com/SylphxAI/.github/blob/b10ce9095def3b001c744f0b70ede8a26ff97dcb/policy/force-push-audit.json) records 12 sites
across 7 repositories, each with its observed default SHA and exact baseline
record: cloud (4), sylphx-clients (2), this shared repository (2), mcp-registry
(1), repomap (1), hk-mahjong-tycoon-sx (1), and mahjong-xgmj-java-sx (1).
The two mirror workflows retain their named owning repositories and are
baseline-only in this rollout. The shared red-main sites are repaired here;
other inherited records can only shrink through their owning repository's PRs.
This inventory is evidence, not an additional allowance file.

The paginated inventory covered 339 repositories: 190 archived, AnyAgents and
the delivered BGCA repository were excluded before source reads. All 147
eligible active snapshots were processed (7 empty). The bounded selector read
131,097 text files; 82 oversized or missing/truncated file reads across 25
repositories remain explicitly listed in the snapshot. None is under
`.github/`. Binary assets, dependency locks, vendored code and submodule
contents are not an absence claim. Snapshot findings do not assert that
moving default branches remain unchanged.

## Production database aggregate declarations

A production database declared by `sylphx.toml` needs a companion
`ops/tenant-read-functions.json`, relative to that manifest. The check recognizes
`[resources.database]`, resource-shaped `[database]`, and their
`[environments.production]` overlays. A preview-only resource or a
`[database.migrations]` table alone does not declare a production database.

The file is the existing database resource PATCH body:

```json
{
  "kind": "database",
  "deskReportFunctions": [
    {"name": "activity_summary", "args": "timestamp with time zone"}
  ]
}
```

The platform's [tenant reader declaration
contract](https://github.com/SylphxAI/sylphx/blob/main/docs/runbooks/shared-tenant-read-only.md#declaration)
requires one to 64 distinct exact signatures, lowercase names and plain argument
types. `args` defaults to an empty string. Unknown fields, duplicate JSON keys,
duplicate signatures and unreadable or malformed declarations fail explicitly.
The source contract was read on 2026-10-30 from
`crates/sylphx-apps-controller/src/managed_resource/shared_read_only.rs`.

Missing files produce `C2/tenant-read-functions` findings naming the exact path
and the supported `PATCH /v1/resources/{id}` declaration. They fail even on an
unrelated change unless explicitly adopted through the existing helper under
`architecture/C2/tenant-read-functions`. The baseline identifies each
manifest's production database, so unrelated manifest edits preserve its debt.
Missing or unsupported well-formed declarations, including old `functions`
signature lists, are coverage gaps. Existing gaps can be seeded only from the immutable base during adoption; the
set then only shrinks. Adding the file makes the old record advisory; reversing the fix fails even if
the record remains.
An architecture decision cannot waive this declaration requirement.

This offline check establishes source declaration shape only. It neither
applies the resource PATCH nor proves deployed functions, credentials or grants.
The scheduled owner catalog observation supplies that separate live verdict.
It does not infer databases provisioned outside the manifest or dynamically
generated manifests. Delivered customer repositories retain the action's
existing exclusion.

## Cache reads in economy handlers

The authority check (`C1/cache-economy`) flags a purchase, claim, grant, buy
or redeem function that reads a cache. It also recognizes the Java recharge
callback form. The contract is the game economy
rule in Org OS (`org:standards/game-standard`):
display caches never decide grants, and settlement honors the saved paid order
even when a display template expires.

| Language | Recognized source forms |
| --- | --- |
| Java | Named methods such as `buyLimitedTimeDiscountGiftsReq` and `rechargeCallBackReq`; `*TemplateCache.getCache().getTemplate(...)`, cache receivers and variables whose declared type contains `Cache` |
| TypeScript / JavaScript | Named functions, ordinary methods, assigned arrow functions and literal `post`/`put`/`patch` route callbacks; `offerCache.get(...)`, cache calls, cache fields and typed cache receivers |
| Rust | Named `fn` / `async fn`, including generic handlers; `offer_cache.get(...)`, `Cache::get(...)`, cache fields and receivers declared with a cache type |

Comments, strings, test bodies, invalidation-only calls, cache writes and
`fetch({cache: 'no-store'})` are excluded. Cache-key identifiers/builders and
simple cache-factory accessors are not cached-value reads. Assignment targets
are writes; equality comparisons and compound assignments still read values.
Typed permission-grant handlers and claims with a `CacheKey` parameter and
a typed `lease_*` parameter are excluded when their signature and body have no
economic terms or grant call. Economic names, types or operations keep those
handlers in scope. Recognition is structural; remaining ambiguous candidates
need classification, not a claim that an exploit exists. Rust JWKS reads tied
locally to a decoding key and its JWT verification call are not economy reads;
other cache reads in the same function remain checked. Indirect helpers,
renamed imports, computed routes and arbitrary data flow still need review.
Java is supported by this cache rule; it does not gain the other C1–C7 rules.
Legacy Java comment bytes are preserved when they are not UTF-8.

An allowed display read carries a reason and a named test on the read's line:

```text
const label = offerCache.get(id); // cache-display-only: response label only; test=tests/shop.test.ts#stale_price_reloads_authority
```

The test reference is a repository-relative path and a named Java `@Test`,
Rust `#[test]` / `#[tokio::test]`, or JS/TS `test` / `it` case with an executable
assertion. Inline Rust tests can be referenced in their source file. Missing
tests, comments posing as tests, empty reasons and deleted assertions do not
authorize the read. A central architecture decision cannot replace this
inline evidence. The test runner and review establish that the case changes
the authoritative row behind a stale cache and proves the granting transaction
re-reads it; the static check establishes the reference and assertion exist.
Deleting that test invalidates the exception even if its handler is unchanged.

Existing candidates use the same shrinking architecture baseline and offline
adoption helper below, with rule marker
`# stack-rule-adopted-v1 architecture/C1/cache-economy`. Seed only findings
present at the caller's base while moving its shared-action SHA. Duplicating a
read, including on the same line, creates another occurrence and fails; removing
a read makes its stale baseline record advisory. No repository-wide cache
allowance or separate baseline format is introduced.

First adoption of this rule also checks `cache-safe-reads.json` in the shared
action. Its reviewed display reads are bound to the repository, path, exact
expression hash and occurrence, with a reason. Unrelated lines may change;
changing or duplicating the read does not inherit its approval. Both the
offline adoption helper and the required check reject unapproved inherited
reads, including a pin-only bump that omits the adoption marker. Fix or delete
those reads before adopting. Existing CI on its current pin keeps its current
behavior. After adoption, the normal baseline may only shrink; this policy
does not permit growth, new reads or a repository-wide exception.

## Keel pack source identity

A Cargo workspace that depends on `keel`, a `keel-*` crate or `cubeage-kit`
is a game consumer. The shared engine/commerce owner workspaces themselves
are excluded by their package declarations, not by a product-name list.
The stack check requires the exact source commit for a Keel web pack:

| Line | Found when |
| --- | --- |
| `keel-pack-source <path>:<line> <stage>` | a Docker stage runs a web pack without importing `ARG SYLPHX_GIT_COMMIT_SHA` before its packing `RUN`; add that declaration after the stage's `FROM` |

The platform supplies the exact source commit as a Docker build argument. A
global declaration before `FROM` does not expose it inside a stage. A stage
may declare the argument itself or inherit it from a prior stage. The check
follows tracked wrapper scripts and literal pack argument arrays, and the
repin repair uses the same detector. Unrelated build/runtime stages, native
profiles and pack inspection commands need no web source argument. Script
generation and arbitrary computed commands remain outside static detection.

The pack source check cannot be waived in a game's departures baseline.

## The rule at a pull request

The check reads Git objects at the base and the head; it needs no second
checkout. An explicit `base` (for example, the `ci-range` output) always
takes precedence. With no explicit `base`, the action uses
`pull_request.base.sha` on `pull_request` and `pull_request_target`, and
`merge_group.base_sha` on `merge_group`. On other events, including `push` and
`workflow_dispatch`, the base stays empty and the stack check audits the full
head against its committed baseline.

For a shallow checkout, the stack checker fetches a missing base commit from
`origin` and fails if it is still unavailable. The optional `auth-surface`
check reuses that same base: `diff` compares the two revisions, and `full`
still audits the entire head and uses the base to validate inherited departures.

- Both commits are scanned with the same checker. A finding already present
  at the base is non-blocking and remains visible in notices or the JSON
  report, even if a new shared rule found it and no baseline records it.
- New findings fail, including copies, regressions in unchanged files caused
  by changes elsewhere, and returns of previously removed findings. Existing
  exception and trust-boundary checks are unchanged.
- Baseline records remain shrink-only after adoption. Fixing inherited debt
  does not require a baseline edit in the same PR. Without a base, the
  standalone check still audits the head against its committed baseline.
- Fixing a departure emits a stale-record or baseline-shrink notice. A stale
  record does not authorize restoring the departure after the fix lands.
- For the Atlas engine and the four new categories above, a base without a
  baseline does not allow a PR to add its own exceptions. The only seed
  permitted is the rule-scoped pin adoption below, which requires the exact
  finding to already be present at the base. Older stack categories can seed
  a first baseline from findings already present at the base.

## Adopting

1. Add the `stack` job with
   [`stack-conformance`](../.github/actions/stack-conformance/action.yml)
   to the repository's gate, pinned by commit, and add `stack` to `ci-ok`'s
   `needs`. Require `stack` to succeed through `needs-pass`; the lane runs
   for every change, including documentation-only changes.
2. Use [the adoption helper](#adopting-new-rules-with-a-pin-bump) to seed any
   inherited baseline from the default branch. A clean repository needs no
   baseline file. Use `python3 stack_conformance.py scan --rev BASE_SHA` to
   inspect the departures already present in a Git revision.

## The portfolio number

`stack_conformance.py all DIR...` scans each checkout at `HEAD` and prints one
line per repository (count and departures) and the share with no departure at
all. It runs on demand over fresh clones; there is no schedule. Fetch the Git
objects in bulk without materializing a working tree:

```sh
git clone --depth 1 --no-checkout <url> <dir>
```

The checker never lazily fetches individual source blobs. With a `blob:none`
partial clone, it inventories missing objects for each compared tree, then
fetches missing source, configuration and policy candidates together from the
configured promisor remote. This also covers historical base blobs that an
ordinary depth-one checkout never materialized. Sparse checkouts and renamed
remotes use the same path; unrelated binary assets may remain absent. The batch
candidate set includes every scanner's pre-read domain, including branch-command
checks of test/docs sources and all supported script suffixes. That scanner's
content-dependent automation filter stays after acquisition; excluding a path
from another scanner must not turn these reads into one network fetch per file.
The branch-command scanner and the prefetcher share the same path predicate.
A failed or timed-out bulk fetch fails the check and names the affected revision rather
than silently skipping its source. Complete clones retain their existing
missing-object behavior without additional Git processes.

The check prints each scanning phase, announces each bulk fetch, bounds that
fetch to 60 seconds, and reports Git-read progress at least every five seconds
while it walks blobs.

## Limits

A backend with no framework dependency and no Dockerfile named in
`sylphx.toml` (for example a server started by a build strategy other than
`dockerfile`) is not found. Widen the rules here, with a test, when one is
seen; every caller gains the rule on its next pin move.

## Architecture classes C1–C7

The action checks the seven structural regression classes below. For group
architecture policy, see `org:governance/agents-full` in Org OS Knowledge.

| Class | Supported seed | Clean control |
| --- | --- | --- |
| C1 | An explicit first-party or network-trust branch immediately returns authorization success | The branch uses the ordinary grant check; consumer names in comments and documentation |
| C2 | Direct provider constructors or provider-key reads in a product | An ordinary platform call; a provider adapter in the capability's owning platform |
| C3 | A shared engine imports downstream behavior, compiles a downstream identity, or bundles company Skills | Consumer-supplied generic configuration; isolated examples and test modules |
| C4 | Literal environment reads lack declarations; unconditional Python defaults conflict | One declared setting and override precedence |
| C5 | Unbounded read/sleep loops, state-polling intervals, request-driven idle floors or unnamed progress cron | Events, finite transport retries, UI animation/debounce, frame loops, named calendar obligations |
| C6 | Unexplained lint suppressions or executable routes declared retired by a completed migration | A specific suppression reason; a route whose migration remains incomplete |
| C7 | Failure-only CI verdicts or merge-only completion branches | Canceled dependencies fail the existing `needs-pass` verdict; completion carries environment evidence |

Run the same public entry point locally:

```sh
python3 stack_conformance.py check --base BASE --head HEAD \
  --repository ORG/REPO --report /tmp/stack-conformance-report.json
```

The JSON report gives repository, immutable source and checker commits, class,
file and line, reason, violated contract, exact source-file hash, decisions,
inherited findings, reviewed/excluded paths, unreadable input and known limits.
It contains no source excerpts or credential values. The action's `report`
output names this file in the runner's temporary directory. A finding marked
`inherited` remains open debt; an exception is reported as an exception, never
as fixed. A passing static check does not certify a semantic source audit.

Each changed file is examined with its surrounding control flow. Editing a
loop header therefore cannot hide an unchanged polling body. Changes to the
environment declaration or architecture decision/migration files recheck the
consumers. Relevant unreadable blobs, invalid Python, malformed configuration
and stale decisions fail explicitly. Other languages and unrecognized
constructs are reported limits, not a claim of zero violations.

The action requires Python 3.11 or newer. It supports Rust, Python,
JavaScript/TypeScript, Go, shell, TOML and ordinary YAML blocks. It excludes documentation, dependency/build output, test/fixture
paths and inline Rust `#[cfg(test)] mod` bodies. Generated production source is
checked, including `bundled_skills_generated.rs`. Protobuf, FlatBuffers, Buffa
and Connect compiler output with its generated header is
listed as excluded; authored schemas remain checked, and a generated filename
alone grants no exemption. Buffa and Connect require the exact line
`// @generated by buffa-codegen. DO NOT EDIT.`,
`// @generated by connectrpc-build. DO NOT EDIT.` or
`// @generated by connectrpc-codegen. DO NOT EDIT.` among the leading comment lines
within the first 512 characters, including when another generator prepends a
comment. Quoted markers, body comments and generic `@generated` markers grant
no exemption. These headers are emitted by
[Buffa v0.8.1](https://github.com/anthropics/buffa/blob/a7c47f1ff10a36183ba6b0f7dd6f1e9d36483be7/buffa-codegen/src/lib.rs#L2851)
(read 2026-11-03 at 00:21 UTC),
[connectrpc-build v0.8.0](https://github.com/connectrpc/connect-rust/blob/f9d57740478ad840b02699acc97ce990c9116f22/connectrpc-build/src/lib.rs#L664)
(read 2026-11-03 at 00:25 UTC) and
[connectrpc-codegen v0.8.0](https://github.com/connectrpc/connect-rust/blob/f9d57740478ad840b02699acc97ce990c9116f22/connectrpc-codegen/src/codegen.rs#L436)
(read 2026-11-03 at 00:26 UTC). Buf/ES TypeScript output from `@bufbuild/protoc-gen-es` and
`@connectrpc/protoc-gen-connect-es` (`@bufbuild/protoplugin` `makeFilePreamble`)
requires the paired consecutive leading comment lines
`// @generated by protoc-gen-es v<semver>` (or `protoc-gen-connect-es`, with
optional `with parameter "..."`) immediately followed by
`// @generated from file <path>.proto (...)` within the first 512 characters. The checker does not resolve arbitrary
macros, YAML templates/aliases, cross-module setting precedence or general
program behavior. C2 does not prove database ownership from arbitrary SQL, and
C6 does not establish that arbitrary code has no callers. Source review retains
those responsibilities.

### Existing debt uses the same baseline

Architecture records identify the exact violation span and occurrence:

```text
# architecture-ratchet-v2
# stack-rule-adopted-v1 architecture/C5/polling-loop
architecture C5 polling-loop src/jobs.rs VIOLATION_SPAN_SHA256 1
```

Only findings independently present at the base, for rules absent from every
old checker pin, can be adopted. After adoption each rule's recorded set may
only shrink; its marker remains even when the last record is removed. A stale
record emits a notice; it cannot authorize a reintroduced finding. Paths are URL encoded. The span hash survives
unrelated workflow pin edits and line movement; edited violation spans and
additional identical occurrences fail. The whole-file `source_sha256` remains
separate and still binds exception decisions to exact file evidence. Legacy
v1 architecture baselines fail closed and require an explicit reviewed
migration; the helper does not silently convert them. Existing runtime and
migration-engine ratchets and central ownership policies still apply.

### Adopting new rules with a pin bump

Use an immutable checkout of the newly published shared release. Its
`.github/actions/stack-conformance/adoption.py` helper reads local git objects,
never executes an old checker, and never accesses the network. It discovers
actual `stack-conformance` pins from the fresh caller base, including multiple
different old pins. Unrelated shared actions' pins do not determine checker
capabilities. Its bundled `checker-capabilities.json` stores reviewed source
hashes and enforced rule identities, with commit mappings for offline lookup.
An unlisted commit is recognized only when its immutable local source exactly
matches a reviewed profile. Missing source or an unreviewed profile refuses
adoption. A rule already enforced by any old checker cannot receive new
baseline records.

Stage the caller's full-SHA pin updates, each with `# main`, and any required
workflow fixes. Keep its baseline unchanged. Then use a staged tree OID so the
entire update can be published in one commit:

```sh
base=$(git rev-parse origin/main)
git add .github
candidate=$(git write-tree)
python "$shared/.github/actions/stack-conformance/adoption.py" adopt \
  --repo "$caller" --base "$base" --head "$candidate" \
  --shared-repo "$shared" --repository ORG/REPO \
  --output "$caller/.github/stack-departures.txt" \
  --evidence /tmp/adoption-evidence.json
git add .github/stack-departures.txt
git commit -m 'Update shared CI pins and adopt newly introduced rules'
python "$shared/.github/actions/stack-conformance/stack_conformance.py" check \
  --repo "$caller" --base "$base" --head HEAD --repository ORG/REPO
```

Run the git commands in the caller checkout. `$shared` may be an immutable
worktree whose local git object store contains the old pinned commits. The
helper verifies those old sources against the bundled registry and appends
only base-existing, head-surviving findings for newly introduced rules. The
original baseline bytes remain an exact prefix; existing records are never
reseeded. New head debt, duplicate baseline lines, modified candidate baseline
text, unreadable source, and unknown checker provenance refuse adoption.
The evidence JSON is a local review artifact containing immutable base/head
identities, old pins/source hashes, introduced rules and added records.

The Python API is
`plan_adoption(base_tree, head_tree, repository, *, shared_repo, today, baseline=...)`.
It returns `baseline_text`, `introduced_rules` and `evidence`, or raises
`ValueError`. It does not write either input tree. The CLI writes output only
after planning succeeds. A run without `--base` uses the committed baseline
as its ratchet, including architecture records.

Ordinary Renovate pin-only updates and shrinking baselines do not consult the
capability registry, so a later merged checker SHA need not be registered for
routine updates. Before shipping a new rule, refresh the reviewed profiles for
old checker sources that need adoption. Commits with identical reviewed source
do not need separate mappings when their local Git objects are available.
`adoption.py register --shared-repo PATH --rev SHA` emits a profile for review;
include its content and an optional commit mapping in the bundled registry.
The required CLI uses the same immutable fingerprint resolution: its explicit
`--shared-source` checkout when supplied, otherwise the public GitHub source
reader used for rule adoption evidence. It verifies complete trees and Git blob
identities and never executes historical code. Unavailable source refuses the
adoption request. Unknown profiles fail only an adoption request. Keep
rule identities stable; an intentional new rule gets a new identity and its
own adoption marker. No custom updater or broker is involved.

For an initial caller, the base has no checker pin and the staged candidate must
add an immutable checker caller. The same helper adopts only findings already
present in that exact base, with one marker per rule; it refuses new findings
and unapproved cache reads. Existing markers still prevent reseeding. The
required CLI validates this initial adoption through the same rule permissions.
When the base has no baseline file, the helper also seeds exact inherited stack
departures; a new departure in the candidate is refused.

### Legacy stack convergence

When raising an immutable stack-checker pin, use the same adoption helper to
record exact inherited Atlas, Drizzle, rusqlite, Next.js, and React findings.
The `# stack-rule-adopted-v1 legacy/stack-convergence` marker is one-time: the
pin must change and no old checker may already enforce this rule. The gate
independently confirms every new record in both Git trees. New findings cannot
be seeded, even when a PR also adds the first baseline or bumps the checker.
Clean callers need no entries; already-recorded findings do not require a
marker to stay valid.

### Project portability

`architecture/C1/project-portability` refuses new cluster-dependent destinations
in application and runtime source: literal or template `.svc`,
`.svc.cluster.local`, `.cluster.local` and `.sylphx.internal` hosts, single-label
HTTP service URLs, Kubernetes service-account mount paths, Kubernetes endpoint
environment reads and explicit in-cluster client constructors. A configurable
public URL passes; an optional private default is still recorded source debt.
Comments, ordinary fixture paths, inline Rust tests, bare refusal suffixes and
diagnostic examples are excluded. Native client languages and runtime shell
entrypoints use the same rule.

Rust exclusions use balanced lexical argument boundaries, not a prefix window
or an entire diagnostic call. Only a known diagnostic's literal message/format
argument is excluded (for example, argument 1 of `ensure!`/`assert!`); destinations
in its predicate or nested formatting I/O still fail. This follows the
[`anyhow::ensure!` 1.0.104 contract](https://docs.rs/anyhow/1.0.104/anyhow/macro.ensure.html)
(read 2026-11-03 at 17:26 UTC).

A complete literal equality/inequality operand or sole `starts_with`/`ends_with`
argument is comparison vocabulary, not a constructed destination. A private
simple Rust `const NAME: &str = "..."` is excluded only when it has at least one
use and every known code use is comparison-only. Exported/associated constants,
shadowing, aliases, returns, configuration, file reads, implicit format capture,
unknown macro/attribute expansion, external child modules and other unresolved
uses retain the finding; escaped literal spellings also prevent a closed-use
proof. Identifiers follow [Rust NFC/raw-identifier normalization](https://doc.rust-lang.org/reference/identifiers.html#normalization)
(read 2026-11-03 at 17:46 UTC); [Rust whitespace](https://doc.rust-lang.org/reference/whitespace.html)
separates tokens (read at 17:51 UTC). Only known expression macros and built-in
attributes can participate in the private-constant proof. These are
lexical proofs, not Rust type/name resolution or a whole-program use census.

A direct `std::env::var_os("KUBERNETES_SERVICE_HOST").is_some()`/`.is_none()` or
`std::env::var(...).is_ok()`/`.is_err()` only reports presence; it does not extract
an endpoint and is excluded. Reading, aliasing, mapping or unwrapping the value
still fails, including actual `var_os` value use. This preserves Rust's native
empty/non-Unicode handling rather than replacing the source expression
([`var_os` contract](https://doc.rust-lang.org/std/env/fn.var_os.html),
Rust 1.99.1, read 2026-11-03 at 17:14 UTC). Unknown or unbalanced context gains no
exclusion. None of these cases authorizes a private default, TLS change, caller
exception or baseline growth.

Deployment manifests may name infrastructure. The allowlist applies to YAML,
TOML, JSON and XML under deployment/infra/Helm/GitOps/CI directories, plus
`sylphx.toml` and `*.deployment.profile.toml`. Source code in those directories
is still checked. There is no blanket platform-repository exemption.

Use the existing rule-scoped `adoption.py adopt` pin-bump route above to record
only base-existing, head-surviving findings in `.github/stack-departures.txt`.
Inherited portability occurrences do not need baseline records in PR checks.
After adoption the records can only shrink; copying, editing or resurrecting a
removed occurrence fails. Architecture decisions
cannot exempt this rule. The capability profile binds the executable detector
module, preserving historical profile identities when that module is absent.

Rust literals follow the [Rust Reference token grammar](https://doc.rust-lang.org/reference/tokens.html)
(read 2026-11-03 at 14:40 UTC): lifetimes and labels are not single-quoted
strings; character escapes, raw `r`/`br`/`cr` delimiters and nested block
comments retain their source boundaries. SQL quotes and comment-looking text
inside a literal do not change an adjacent destination's identity. Unterminated
Rust strings or block comments refuse scanning rather than hiding source.

Earlier scanners could hash a span extending from a Rust lifetime through SQL
and several real destination literals. During a pin bump, the same offline
helper explicitly replaces an exact recorded legacy span with ordinary
six-field records for its actual constituents. It independently reproduces the
old recognition at the immutable base, identifies each contained corrected
path/span/occurrence there, and requires every member to survive unchanged at
the candidate. Raw `br`/`cr` tokens can instead wrap an old quoted-body finding;
that correction requires old literal evidence, not a spurious executable call
inside raw text. Occurrence renumbering is resolved from the exact old spans,
not from equal hash text alone. One old record can become several corrected
records only when every constituent is individually proven; no new destination
or occurrence is accepted. Overlapping records produce one output identity.
The receipt reports `portability_rekeys` with each old record, corrected records
and constituent count, plus `rekeyed_records` and `corrected_constituents`.

This is an identity correction, not another rule adoption: the rule marker
stays, old malformed records must be removed, and the required check derives
the same replacements independently from its actual base. There are no aliases,
group records or caller exceptions. A changed, copied, removed or genuinely
unrecorded constituent refuses automatic migration. Removing unrelated
unrecorded debt is allowed; it is never grandfathered by this correction.
An old uncorrected record cannot cover a surviving finding, and corrected records
subsequently obey the ordinary shrinking ratchet. The helper writes no baseline
or evidence on refusal.

A lexical repair can also expose a Rust destination the frozen regex detector
never recognized at all. During that transition, the helper may add the explicit
one-time marker
`# stack-rule-adopted-v1 architecture/C1/project-portability-rust-literals`.
This is coverage within the same rule, not a new finding identity. The old
immutable, registered detector source must match the reviewed pre-lexer SHA-256
in `adoption.py`; lexical-aware, mixed or unknown old sources cannot reopen it.
Historical capability profiles remain unchanged.

Only exact Rust findings independently present at the base and surviving at the
head qualify. The old detector must have recognized neither the literal nor an
equal source span anywhere in that file, even under a different occurrence
number. Previously recognized but unrecorded debt, diagnostic-context changes,
other languages, moved or changed literals and extra copies are not eligible.
The helper and required check use the same eligibility predicate; the required
check independently derives base and head evidence and requires the explicit
marker before allowing record growth. That marker cannot be removed or reused;
subsequent records only shrink. This coverage can combine with the exact rekey
operation above, but never weakens its constituent-preservation checks. An old
record whose bytes collide with a different current occurrence is not an
allowance for that different occurrence.

The existing required stack verdict carries this rule. A caller qualification
must include one actual failing private-destination change and a clean passing
change, and demonstrate that failure reaches its required aggregate. This
lexical check does not certify computed hosts, API publicness, key permissions,
or all Kubernetes aliases; these remain census and owning-writer review work.

### Recorded decisions

Head scans reject expired decisions without aborting source discovery or baseline
comparison. Each expired decision emits one `decision_errors` diagnostic with a
stable id derived from its repository and exact finding scope, covered path and
line, expiry date and authority link. It is a policy failure, not unreadable
source or a baselineable finding; expired decisions never exempt source findings.
A stale baseline record alone does not fail CI.

Historical base scans still validate every
record, but discard expired decisions from exemptions and retain the actual
findings. Removing an expired decision therefore preserves unchanged inherited
debt; it neither clears the base census nor exempts new violations. The required
check, offline adoption and relocated-source comparisons use this same base-only
behavior. Other malformed or unreadable base inputs keep their existing error
handling.

`.github/architecture-decisions.json` has `version: 1` and a `decisions` array.
Every entry names `repository`, `path`, `line`, `class`, `rule`, `source_sha256`,
`owner`, `reason`, `contract`, `expires`, `authority`, `evidence` and
`reconsideration`. The hash covers the exact file, so changed context cannot
silently inherit an old decision. Contracts can be Org OS `org:standards/<slug>` references or HTTPS links; authority and evidence are HTTPS
links; the reason must be specific. Wildcards, duplicate entries, expired
entries, wrong repositories and unmatched/stale records fail. A decision
explains why a static candidate is justified; it cannot authorize a backdoor,
unauthorized spend or loss of user data.

TOML `min_instances` and Knative `min-scale`/`minScale` above zero need such
a recorded always-on decision. TOML `[env.NAME]` and `[env] NAME = ...`
declare environment settings. HPA `minReplicas` and KEDA `minReplicaCount` above zero are checked
when `conformance.request-driven: "true"` or an HTTP trigger identifies the
workload as request-driven. Unclassified autoscalers remain a stated limit.
A CronJob that is the work itself names its contract in
`conformance.calendar-obligation: "https://...#daily-report"` (or its expiry or
safety-resync contract). A cron frequency alone is not a calendar obligation.
Finite transport retry is recognized from finite ranges or an attempts bound
with progress; a bare `allow` comment does not suppress polling.
Polling-loop recognition uses explicit infinite loop forms or a retry counter
that never advances. Trait implementations, collection iteration, finite
counted loops and conditional event loops are not inferred to be unbounded.
Self-rearming state-read timers without an exit are polling too; guarded timers
and animation callbacks are separate paired negatives.

A completed migration can declare `{"completed": true, "retired_routes":
["/old"]}` in `.github/architecture-migrations.json`. This is an explicit
migration contract, not a route-deletion instruction inferred from a match.

### Required CI and rollout evidence

The optimistic gate template runs `stack` for every change, including
configuration-only and documentation-only changes, and requires its successful
result through the existing `needs-pass` action. This repository uses that same
required chain. Adoption in another repository means moving its shared pin and
required workflow together. A merged action or template is not portfolio
rollout: each included repository still needs a seeded red run and a clean
green run at its actual required verdict. Delivered customer repositories stay
excluded. Refresh the repository population across all declared organizations,
including the declared product organizations, before rollout.

The former standalone proposal in PR #283 is consolidated here: its progress
polling rules and paired negatives are part of stack-conformance. This delivery
does not introduce a second `standards-lint` action or a second baseline.

### Pinned repository identities

C3 derives product identities from the dated architecture-map product rows,
resolved by numeric repository ID in `policy/architecture-repositories.json`;
the checker contains no hand-maintained product list. Engine, service and tool
repositories do not become downstream products merely because of their org. The dated paginated census
covers SylphxAI, Cubeage, EpiowAI and OzyrixLtd
(2026-11-30 snapshot). Personal and external client organizations are excluded
from the census. Numeric IDs retain identity across canonical names. Archived
rows do not seed import rules. The generator omits permanently retired
identities and records the omitted count separately from the fetched page sizes.
The policy declares which layers are shared, including Cubeage's platform,
kit and tycoon engine; Cubeage layers use their own title population.

Refresh from a complete metadata snapshot with
`scripts/build_architecture_catalog.py --snapshot SNAPSHOT.json --products PRODUCTS.json`.
Use `org:architecture/architecture-map` in Org OS Knowledge as the product
source for a refresh. The snapshot input records each organization's query,
page sizes, read time and repository count.
It rejects missing organizations, count mismatches and duplicate identities.
The generated file ships with the action's immutable pin. It is a bounded
identity vocabulary, not an assertion that every repository name is a product
or that every import has been semantically classified. New aliases appear on
the next catalog refresh; a name-only rule cannot infer an arbitrary renamed
crate or a downstream relationship hidden behind a generic interface.

C2 includes the witnessed provider-host forms (Stripe, Nexmo, Apple receipt
verification, Android Publisher, FCM, fal.ai and Replicate). An owning service
path permits its own capability's adapter; placing a Stripe call in the Auth
service does not turn it into a Money adapter. Provider literals in comments,
documentation and fixtures pass. These are regression candidates for migration,
not authorization to remove live-user continuity or the existing payment path.


## Source relocation provenance

A complete historical product checkout can move under a monorepo prefix without
becoming new application code or a newly applied database migration. The pinned
shared checker owns `policy/source-relocations.json`; a caller cannot declare its
own inherited root. Each reviewed record names the destination repository and
prefix, original repository, full commit and Git tree, and exact origin URL.
Review the origin commit/tree through primary GitHub evidence before adding a
record. This policy is not an archive approval or a declaration that the source
is safe, supported, deployable, ad-free, or complete across every historical ref.

On first introduction, the entire prefix must equal the registered origin tree,
including file modes. A content or mode change fails closed. The stack checker
then evaluates architecture decisions, environment declarations and the original
shrink-only departure baseline relative to that source root. Findings stay in the
combined report at their actual monorepo paths with provenance. Existing findings
remain inherited; new findings, removed decisions, baseline growth, and removed
ratchet markers still fail normally. Once landed, subsequent changes compare with
the normal base revision, not a perpetually frozen origin. No nested environment
settings or decisions leak into the maintained root or another imported root.

The migration guard uses that same verified first-import tree as the immutable
comparison baseline: byte-identical historical SQL is not a new migration.
Subsequent SQL edits/deletions remain forbidden, and new destructive migrations
still require the ordinary expand/contract proof. No SQL is changed or executed.
Model pins, forced branch updates and Keel pack source checks continue scanning the full checkout;
source relocation grants no exemption from those checks. The capability profile
hashes both the shared primitive and its policy, preserving release provenance.

### Exact generated-dependency projections

A historical source tree may include generated dependency copies that must not
become a second maintained source. A reviewed `generated_omissions` record in the
**shared checker release** may name an omitted subtree's immutable Git tree OID,
upstream repository/revision, and the path and SHA-256 of its generator/file
manifest. There is no caller-supplied exclusion or baseline waiver.

On the initial import, the checker reconstructs Git tree hashes in memory by
reinserting just those recorded OIDs into the maintained subtree. The result must
equal the independently observed **full original Git tree**; every other byte,
path, executable bit and symlink is exact. The manifest blob must also equal the
reviewed SHA-256. An omitted path already present, overlapping paths, an invalid
ancestor, or any mismatch fails closed. The checker does not download dependencies,
write Git objects, or run a generator. Caller CI separately materializes and tests
the pinned dependency using its ordinary read-only grants. Reports distinguish
`exact-origin-projection` from `exact-origin-tree` and `existing-base`.

This is the same visible inherited-source treatment as an exact whole-tree move:
new SQL/debt after import remains a regression, immutable SQL remains immutable,
and the full-repository hard guards still run. It is not permission to vend a
second engine or skip the imported product's executing build/deploy callers.

The initial FMJ projection records origin `2547c8dd53fa79512e92ced1bcf0729071ee992b`,
full tree `75bbdbf7453e9b94b6c2bdd258360c7f64492e82`, and only generated subtree
`server/vendor/tycoon-engine` (`85b8e009eaeeb85f159f827e033631cd2fae5b6a`).
The GitHub commit/tree API read on 2026-11-01 agrees with the retained full-history
objects. Its dependency manifest describes all 207 generated files from the
original `0010` layout at the *same* engine revision
`b73cd985b7dd06c39d57ea0e697878212f2b639d`; this change does not advance that engine.

## Disconnected Rust source

The same action runs the no-build [Rust source reachability check](rust-source-reachability.md).
It rejects under-crate files with no Cargo/module/include/trybuild consumer.
This is independent of the stack baseline: only exact reasoned exceptions
for real templates or preserved vendor inputs are accepted.
