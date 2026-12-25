# Agent-Native Engineering Standards (Organization Reference)

Canonical machine-readable contract: [`policy/agent-native-standards.json`](../../policy/agent-native-standards.json).
Validated by [`tests/test_agent_native_standards.py`](../../tests/test_agent_native_standards.py).

**DOC-4394 · 2026-12-25** — All nine skills apply across SylphxAI, Cubeage,
EpiowAI and OzyrixLtd. Before acting, match the registry triggers, including
simultaneous matches. TaskFlow workers call `load_skill(name)` for the full
instructions from `SylphxAI/taskflow:taskflow/skills_bundle.json`. Humans and
other agents use [AGENTS.md](../../AGENTS.md) and this standard. Link here;
never copy skill files into consumer repos. GitHub does not inject `AGENTS.md`
into other repositories: the shared CI entrypoint below carries the binding.

Keep the CI gate specification in
[`ci-5-gate-standard.md`](ci-5-gate-standard.md) (including the 90/10
verification ratchet), the delivery flow in
[`../build-once-ci-policy.md`](../build-once-ci-policy.md), and live probing in
[`../live-surface-oracle.md`](../live-surface-oracle.md).

## Task and decision routing

- **`agent-native-workflow`** — Define the observable outcome, not the method.
  Apply the risk envelope (safety > user trust > unit economics > speed),
  separate execution from custody and judgment, and supply three-rule worker self-proof against
  each criterion for independent verification. A PR alone is not delivery.
- **`first-principles-architecture`** — For rulings, ADR reviews and audits,
  falsify premises with live evidence against the ten orthogonal axioms. Use
  ≤500 LOC vertical slices, Axiom 8 ubiquitous names and a same-commit cut.
- **`day-1-concept`** — When patches, parallel systems or glue recur, derive
  the blank-slate design from current constraints and delete the superseded path.
- **`blind-review`** — For high-impact, hard-to-reverse changes (e.g. tenant
  isolation, custody, destructive schemas, public contracts, money, legal or
  mass communications), keep the PR draft for three independent zero-context,
  zero-tool lenses on the exact artifact (`Builder != Judge`). Separate
  blocking defects from speculative notes. Not a routine merge-path job.
- **`mental-models`** — Before high-leverage trade-offs or pushback, derive
  constraints from first principles, invert the decision, subtract unnecessary
  parts (Via Negativa), consider second-order incentives (Cobra Effect) and
  update beliefs on contrary evidence (Bayesian anti-sycophancy).

## 1. Execution Velocity (`agent-native-velocity`)

Apply before planning, decomposing, migrating, or optimizing multi-part work:

1. **Forward-Only**: partition independent work by disjoint write boundaries
   and fan out N-way in parallel. Do not turn parallel work
   into serial phases or keep superseded paths alive as indefinite fallbacks.
2. **Sole red line**: zero live data loss and real security/isolation. Verify
   deterministic migrations and parity first; forward-fix minor edge glitches
   directly rather than retaining parallel legacy tracks.
3. **Speculative tournament selection**: for high-variance bottlenecks, race
   multiple isolated candidates against a multi-axis fitness vector (speed,
   accuracy/craft, and simplicity) and keep only the winning implementation.
4. **Never wait passively on slow loops**: fix broken build, queue, or test
   loops in parallel while continuing to deliver.
5. **Same-Commit Clean Cut**: delete superseded code, flags, shims, control planes and obsolete
   tests in the same commit that lands their replacement.
6. **Physical deltas only**: report verified `before -> after` measurements,
   merged SHAs, and live probe outcomes.

## 2. Verification & Two-Speed CI (`agent-native-verification`)

See [`ci-5-gate-standard.md`](ci-5-gate-standard.md) for the org-level 90/10
Anti-Unit-Test-Bloat Law: replace roughly 90% of hand-picked edge cases and
mock scripts with invariants over input domains (L1–L4). Reserve roughly 10%
for the three irreducible buckets below. Never delete coverage to hit a quota.
Every repository applies the same 5-Layer Verification Pyramid by domain:

| Layer | Systems / DB / Compilers | Web / API / Mobile | AI Agents & Workflows |
| --- | --- | --- | --- |
| **L1. Formal & Contract** | Lean 4, Quint/TLA+, formal IR proofs, `#![forbid(unsafe_code)]` | Strict types (no `any`), bidirectional OpenAPI/tRPC/SQL contracts | Typed I/O schemas and bounded risk envelopes |
| **L2. Exhaustive & Mutation** | Kani/CBMC, Verus, translation validation, `proptest` | Auth/billing/state properties, mutation adequacy, ephemeral `JiTTests` | Adversarial prompt/injection suites, invariant graders |
| **L3. Deterministic Chaos** | Seed-replayable VOPR/DST (virtual clock/network/disk) | Ephemeral zero-mock containers with seeded DBs | Deterministic tool-sandbox replay and fault injection |
| **L4. Differential & Shadow** | Reference-engine differential fuzzing, metamorphic checks | Anonymized shadow-traffic replay and differential checks | Multi-model/baseline evals on unseen holdouts |
| **L5. Cold Real-World** | Bare-metal kernels, disks, TLS, reboots, real backups | Cold-browser E2E without cookies, 0%-traffic canaries | Cold stranger outside-in dogfooding |

- **Primary trust metrics**: mutation score adequacy and independent oracle pass
  rate (not line coverage).
- **Three permanent test buckets**: external conformance/RFC golden vectors,
  fail-closed security/custody/incident locks, and core end-to-end business
  journeys. Generate ephemeral `JiTTests` from the spec independently of the
  implementation. Pass on base, catch unintended regressions, kill a
  representative mutant and discard the scratch cases after merge.
  Keep them outside version control. Promote only a minimal regression lock.
- **Two-speed CI**:
  - *Fast merge path (`<3m`, strictly under 180 seconds)*: deterministic mechanical checks, build-once
    CAS caching, PR `cancel-in-progress`, fail-closed steps (zero skipped required checks),
    and zero blocking LLM opinion reviewers.
  - *Async deep-verification fleet*: non-blocking DST/chaos, fuzzing, mutation
    sweeps, shadow-traffic diffs, and cold-browser probes routing minimal
    deterministic reproducers to fix tasks.
- **Exam-room rules**: decoupled oracle creation, zero mock-testing-mock, and
  fail-closed verification.

### Reusable workflow enforcement

- Full [workflow-lint](../../.github/actions/workflow-lint/README.md) reads
  the action's own registry, publishes its routes and refuses tracked
  `JiTTests/` scratch directories, even in report-only mode. The narrow
  artifact-retention mode is not full lint. This enforces test lifetime, not
  a file-count ratio. Review the replacement invariant and mutation evidence.
- [standard-ci](../../.github/workflows/standard-ci.yml) uses verified-tree
  `ci-ok` reuse; on a miss, run policy checks then fan out proofs, contracts
  and bounded chaos in parallel. Keep required deterministic checks on-path;
  run deep sweeps asynchronously. Measure the fast critical path separately
  from queue delay and the full-run p95 budgets. Never convert the target into
  a flaky timing assertion, a timeout or permission to skip work.
- [Caller template](../../workflow-templates/standard-ci.yml): only cancel
  superseded PR runs. Both verdicts require every declared dependency to
  succeed via [ci-ok](../ci-ok.md); absent, cancelled or skipped is not green.
- For clean cuts use [policy-ratchet](../../.github/actions/policy-ratchet/action.yml)
  with base and head available. Ban retired imports/routes with the dual-path
  banlist; `clean-cut:` and `refactor(clean-cut):` require net deletion.
  Check actual removal in the diff: line counts alone cannot prove parity.

## 3. Immune System & Failure Registry (`agent-native-immune-system`)

- **Five sacred public surface budgets** (keep internal iteration fast; bound
  only public surfaces where glue accumulates):
  1. Environment variables
  2. Public API routes and MCP tools
  3. Public config and SDK contracts
  4. Core database entities
  5. Cross-layer dependency DAG
- **Ten adversarial lenses**: exam-room integrity; real-binary reachability;
  negative security and data custody; Pareto benchmark accuracy; real
  wire-contract parity; CI signal-to-compute ratio; live receipt verification;
  cold-browser click-path truth; live runtime env and platform symmetry; cold
  stranger outside-in dogfooding.
- **Failure-mode registry**: `F1–F12` (fixture memorization, defeat flags, dead
  code islands, custody theater, single-metric gaming, mock-testing-mock,
  silent skips, fabricated receipts, CI queue contention/theater, coupled
  deploys/hollow `/readyz`, busywork Goodharting/stale SSOT, premise-anchored
  runtime blindness) and `P1–P5` (merge-queue collapse, SaaS rate ceilings,
  entropy bloat, prompt drift, local-optimum anchoring). Exact identifiers and
  sanctioned fail-safe step allowlist live in
  [`policy/agent-native-standards.json`](../../policy/agent-native-standards.json).
- **Owner-catch `1 -> N` protocol**: audit the miss, sweep all sibling repos
  for the same failure class, and sink the cure to the lowest physical layer.
- **Four-gate anti-overcorrection damper**: zero deadlock, signal-to-cost,
  replace-not-add, and blast-radius calibration.
- **Two-axis counter-metrics `(X, Y)`**: pair ungameable offense denominators
  `X` with opposing integrity guardrails `Y`; zero credit for `X` when `Y` fails.

## 4. Frontier Transcendence (`frontier-transcendence`)

Before building products, UX, engines, workflows, pricing or growth loops:

1. **Live 6-channel scan** (zero stale memory, zero fabricated citations):
   commercial leaders, open-source state of the art, last 24 months of academic
   papers, global public patents, adjacent-industry cross-pollination, and
   incumbent user pain.
2. **Deconstruct each leader**: state its core breakthrough and its structural
   ceiling.
3. **Synthesize in three parts**: absorb the irreducible ~20% essence, subtract
   the ~80% legacy drag, and transcend with a simpler integrated design (`X*`).
4. **Lock 1–3 irreversible spine primitives** while keeping the rest modular.
5. **Ship a working vertical slice** and benchmark head-to-head against the global leader, reporting both
   verified wins and remaining gaps accurately.
