# Phase 4 — Baseline and Approach Definitions

All approaches run the identical trial structure (baseline → fault →
faulted/RCA → intervention windows → recovery) with identical workload
settings and paired seeds. They differ **only** in what happens between the
faulted window and cleanup.

## 1. `none` — no mitigation

Runs one additional workload window with the system unchanged. This is the
reference for "what the fault does on its own" and for computing deltas.
It never intervenes, so `harmful_interventions`/`interventions_applied` are 0
by construction; its value is the denominator of every comparison.

## 2. `static_shed` — static traffic shedding

Applies `traffic_shedding {shed_percentage: 25, target_priority: low,
preserve_critical: true}` on the **gateway** service — the entry point —
once, immediately after the faulted window, and keeps it for exactly one
post window. No RCA input, no feedback, no rollback during the window.
Represents the classical "always shed some load" baseline.

## 3. `adaptive_shed` — adaptive traffic shedding

AIMD controller on the gateway, using only observed window metrics:

- start at 10%, bounds [5%, 40%], step ±10%, at most 3 post windows;
- after each window: if `critical_success < 0.97` **or** rejected fraction
  `> 0.30` → decrease shed by one step (back off); else if `error_rate >
  0.05` → increase shed by one step; else stop;
- the configuration with the best window score is kept:
  `score = goodput_rps + 10·critical_success_rate − 0.5·rejected_fraction·target_rps`;
- if the best window is not the last, the best config is re-applied
  (config-only) and the reported outcome metrics are those of the best
  *measured* window — noted in the trial record.

This represents a reactive but diagnosis-free baseline: it responds to
symptoms, never to a root-cause hypothesis.

## 4. `direct_rca` — direct RCA-guided mitigation

Takes the top suspect of the (possibly corrupted) RCA ranking and applies
one bounded mitigation — 15% low-priority shedding on that service — for one
post window. No belief updates, no hypothesis switching, no rollback, no
escalation. This is the "trust the RCA answer" baseline: it isolates the
value of *testing* hypotheses versus *believing* the top one.

## 5. `skeptical` — Skeptical Control (Phase 3)

The full controller: conservative Beta-Bernoulli beliefs over hypotheses,
UCB-style candidate selection with independent service priorities,
pre/post safety validation, bounded reversible mitigations
(`traffic_shedding`, `retry_control`, `concurrency_control`), evaluator
verdicts that refuse latency-only artifacts, automatic rollback, and
abstention when evidence is insufficient. Up to `max_iterations` (default 4)
post windows per trial.

## 6. `oracle` — oracle-guided upper bound

Evaluation-layer reference only. The runner reveals the ground-truth fault
target to this approach alone; it applies the same single 15% shed as
`direct_rca` but aimed at the *true* faulty service. It exists to bound how
much headroom perfect diagnosis would provide. It is never an input to any
other approach and is excluded from claims about deployable performance.

## Ablation variants (`kind = skeptical`)

| Variant | Disabled component | Interpretation |
|---|---|---|
| `skeptical_no_belief` | Beta belief updates | Outcomes recorded but posteriors frozen; selection relies on priors only |
| `skeptical_no_ucb` | UCB exploration bonus | Candidate = highest raw RCA score (pure ranking trust) |
| `skeptical_no_rollback` | Config restore after bad verdicts | Harmful configs may persist for the window (**unsafe simulation**) |
| `skeptical_no_priorities` | Independent service priority term | Uniform service priorities in UCB |
| `skeptical_no_safety` | Pre/post safety checks | Guardrails bypassed (**unsafe simulation**) |

Unsafe variants set `unsafe_simulation=true` on every trial and are only
accepted with `allow_unsafe_simulations=true`. They quantify what the
safety machinery and rollback contribute — they are never presented as
production-safe configurations.

## Fairness notes

- All approaches see the same faulted window and the same RCA ranking
  (including the same injected corruption).
- All post windows use the same offered load; the evaluator additionally
  verifies workload comparability before counting evidence.
- `oracle` gets strictly *more* information than any deployable approach —
  comparisons against it are upper bounds, not head-to-head claims.
- `static_shed`/`adaptive_shed` act on the gateway regardless of diagnosis;
  `direct_rca`/`skeptical`/`oracle` act on the diagnosed/true service. When
  the fault is on `backend`, a gateway shed and a backend shed have different
  mechanisms (client-facing vs downstream-call shedding) — this is intended:
  it measures whether *where* you intervene matters, not just how much.
