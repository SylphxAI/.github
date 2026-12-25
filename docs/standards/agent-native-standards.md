# Agent-Native Engineering Standards (Organization Reference)

Canonical machine-readable contract: [`policy/agent-native-standards.json`](../../policy/agent-native-standards.json).
Validated by [`tests/test_agent_native_standards.py`](../../tests/test_agent_native_standards.py).

This document aligns the four core agent-native skills across every repository
without duplicating the CI gate specification in
[`ci-5-gate-standard.md`](ci-5-gate-standard.md) (including the 90/10
verification ratchet), the delivery flow in
[`../build-once-ci-policy.md`](../build-once-ci-policy.md), or live probing in
[`../live-surface-oracle.md`](../live-surface-oracle.md).

## 1. Execution Velocity (`agent-native-velocity`)

Apply before planning, decomposing, migrating, or optimizing multi-part work:

1. **No artificial serialization or retreat**: partition independent work by
   disjoint write boundaries and fan out in parallel. Do not turn parallel work
   into serial phases or keep superseded paths alive as indefinite fallbacks.
2. **Sole red line**: zero live data loss and real security/isolation. Verify
   deterministic migrations and parity first; forward-fix minor edge glitches
   directly rather than retaining parallel legacy tracks.
3. **Speculative tournament selection**: for high-variance bottlenecks, race
   multiple isolated candidates against a multi-axis fitness vector (speed,
   accuracy/craft, and simplicity) and keep only the winning implementation.
4. **Never wait passively on slow loops**: fix broken build, queue, or test
   loops in parallel while continuing to deliver.
5. **Same-commit removal**: delete superseded code, flags, shims, and obsolete
   tests in the same commit that lands their replacement.
6. **Physical deltas only**: report verified `before -> after` measurements,
   merged SHAs, and live probe outcomes.

## 2. Verification & Two-Speed CI (`agent-native-verification`)

See [`ci-5-gate-standard.md`](ci-5-gate-standard.md) for the org-level 90/10
ratchet. Every repository applies the same five layers by domain:

| Layer | Systems / DB / Compilers | Web / API / Mobile | AI Agents & Workflows |
| --- | --- | --- | --- |
| **L1. Formal & Contract** | Lean 4, Quint/TLA+, formal IR proofs, `#![forbid(unsafe_code)]` | Strict types (no `any`), bidirectional OpenAPI/tRPC/SQL contracts | Typed I/O schemas and bounded risk envelopes |
| **L2. Exhaustive & Mutation** | Kani/CBMC, Verus, translation validation, `proptest` | Auth/billing/state properties, mutation adequacy, ephemeral `JiTTests` | Adversarial prompt/injection suites, invariant graders |
| **L3. Deterministic Chaos** | Seed-replayable DST (virtual clock/network/disk) | Ephemeral zero-mock containers with seeded DBs | Deterministic tool-sandbox replay and fault injection |
| **L4. Differential & Shadow** | Reference-engine differential fuzzing, metamorphic checks | Anonymized shadow-traffic replay and differential checks | Multi-model/baseline evals on unseen holdouts |
| **L5. Cold Real-World** | Bare-metal kernels, disks, TLS, reboots, real backups | Cold-browser E2E without cookies, 0%-traffic canaries | Cold stranger outside-in dogfooding |

- **Primary trust metrics**: mutation score adequacy and independent oracle pass
  rate (not line coverage).
- **Three permanent test buckets**: external conformance/RFC golden vectors,
  fail-closed security/custody/incident locks, and core end-to-end business
  journeys. Use ephemeral `JiTTests` for risky diffs and discard them after merge.
- **Two-speed CI**:
  - *Fast merge path (`<3 min`)*: deterministic mechanical checks, build-once
    CAS caching, PR `cancel-in-progress`, fail-closed steps (no silent skips),
    and zero blocking LLM opinion reviewers.
  - *Async deep-verification fleet*: non-blocking DST/chaos, fuzzing, mutation
    sweeps, shadow-traffic diffs, and cold-browser probes routing minimal
    deterministic reproducers to fix tasks.
- **Exam-room rules**: decoupled oracle creation, zero mock-testing-mock, and
  fail-closed verification.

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

Before building any new product, engine, workflow, or major feature:

1. **Live 6-channel scan** (zero stale memory, zero fabricated citations):
   commercial leaders, open-source state of the art, last 24 months of academic
   papers, global public patents, adjacent-industry cross-pollination, and
   incumbent user pain.
2. **Deconstruct each leader**: state its core breakthrough and its structural
   ceiling.
3. **Synthesize in three parts**: absorb the irreducible ~20% essence, subtract
   the ~80% legacy drag, and transcend with a simpler integrated design.
4. **Lock 1–3 irreversible spine primitives** while keeping the rest modular.
5. **Ship a working vertical slice** and benchmark head-to-head, reporting both
   verified wins and remaining gaps accurately.
