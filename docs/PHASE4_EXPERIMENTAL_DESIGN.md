# Phase 4 — Experimental Design

**Project:** Skeptical Control — Evidence-Aware Adaptive Failure Mitigation for
Microservice Systems Under Unreliable Root-Cause Diagnosis.

This document specifies the experimental design used to answer the four
research questions. It describes what is *controlled*, what is *measured*,
and what is deliberately kept hidden from the controller.

## 1. Testbed and workloads

All experiments run against the isolated two-service Node.js testbed
(`infrastructure/control-testbed`, `gateway:18080`, `backend:18081`,
`environment_mode=isolated`). The research engine refuses to run anything
unless every service reports `environment_mode=isolated`.

Every trial uses the same real HTTP workload generator
(`HttpWorkloadRunner`): a fixed offered load of `target_rps` requests per
second for `duration_seconds`, with a fixed `critical_fraction` of requests
carrying `x-priority: critical`. Request order is seeded per trial, so trials
inside one experimental cell send an identical offered-load pattern — this is
what makes the comparisons *paired*.

Per-trial window structure (identical for every approach):

| Window | Fault state | Mitigation state | Purpose |
|---|---|---|---|
| `baseline` | none | none | Healthy reference metrics |
| `faulted` | injected & verified | none | Pre-intervention degradation + RCA input |
| `post` (1..k) | still injected | approach-dependent | Outcome under intervention |
| `recovery` | cleared & verified | all restored | Return-to-baseline check |

The service metrics window is reset before the faulted window so RCA sees
only that window's evidence.

## 2. Fault scenarios

| Scenario | Testbed fault (`backend`) | Expected symptom |
|---|---|---|
| `healthy` | none | No degradation; measures cost of intervening when nothing is wrong |
| `backend_latency` | `slow`, 800 ms + 100 ms jitter | p95 ≈ 900 ms; goodput ~21 rps (client-concurrency limited); no hard errors |
| `service_timeout` | `slow`, 3000 ms + 200 ms jitter | Latency exceeds the 2500 ms downstream timeout → ~100% failures; *unrecoverable by any mitigation in the action space* — included as a control |
| `concurrency_saturation` | `overload`, capacity 4 + 300 ms hold | Backend throughput capped ≈13 rps vs 24 rps offered → queueing collapse |
| `retry_amplification` | `error`, 50% 5xx | Gateway retries (default 3) amplify downstream load; ~6% client-visible errors, elevated latency |
| `downstream_failure` | `unavailable` | All downstream calls fail |

Multiple simultaneous faults are *not* included: the testbed exposes one
fault mode per service and a two-fault matrix was not shown to be reliably
reproducible within the session budget. This is reported as a limitation.

**Pilot v1 finding (recorded honestly):** the original parameters
(`backend_latency` 400 ms, `concurrency_saturation` capacity 4 *without*
holding latency) produced no measurable degradation at the pilot workload
(24 rps, concurrency 24) — capacity-4 slots drained sub-millisecond work
instantly, and 400 ms latency did not saturate client concurrency. Scenarios
were strengthened (table above) and verified with manual fault-injection
probes before the pilot was re-run; the v1 rows were deleted as invalid.

Scenario severity and workload intensity can be varied per batch through
`scenario_fault_overrides` and `scenario_workload_overrides` (robustness
study, §7).

## 3. Compared approaches

| # | Approach | Behaviour |
|---|---|---|
| 1 | `none` | No mitigation; a second faulted window measures unmitigated behaviour |
| 2 | `static_shed` | Fixed 25% low-priority shedding on the **gateway**, applied once, kept for one window — no feedback, no RCA |
| 3 | `adaptive_shed` | AIMD shedding on the gateway (5–40%, ±10% steps, ≤3 windows) driven only by observed window metrics |
| 4 | `direct_rca` | Top RCA suspect receives one bounded 15% low-priority shed; no belief, no switching, no rollback |
| 5 | `skeptical` | Full Phase 3 `SkepticalController` loop (Beta-Bernoulli beliefs, UCB selection, evaluator, safety, rollback) |
| 6 | `oracle` | **Evaluation-layer only**: the ground-truth fault target receives the same single bounded shed as `direct_rca`. Never visible to any controller input. |

Ablation variants of `skeptical` are defined in `models.APPROACHES`:
`skeptical_no_belief`, `skeptical_no_ucb`, `skeptical_no_rollback`,
`skeptical_no_priorities`, `skeptical_no_safety`. Variants that disable
rollback or safety checks set `unsafe_simulation=true` on every affected
trial and are only runnable with `allow_unsafe_simulations=true`.

## 4. Ground-truth isolation

The fault target/mode is known to the *runner* (it injected the fault) and is
stored on the trial record under `ground_truth` for evaluation. It is passed
into `run_approach` **only** when `approach.kind == "oracle"`. RCA input is
built exclusively from workload telemetry (`rca_payload`), exactly as in
Phase 3. `rca_top1_correct` is computed in the evaluation layer *after* the
run and never fed back.

## 5. RCA corruption model

`corruption_level` c ∈ {0, 0.25, 0.5, 0.75} is the per-trial probability that
the RCA ranking signal is corrupted (`rca_corruption.corrupt_ranking`):

- trigger: `random.Random(f"{seed}:{level}:{trial_index}").random() < c`;
- effect: the `(hypothesis_score, uncertainty)` pairs are reassigned among
  suspects (2 services → swap; >2 → top signal displaced, rest shuffled) and
  the ranking is recomputed. Evidence stays attached to its service.

This is **injected corruption** — an experimental knob — and is reported
separately from **measured RCA accuracy** (`top1_correct_uncorrupted`,
`top1_correct_after_corruption` per trial). Because the controller consumes
scores (belief priors) and the top rank (direct mitigation), score
reassignment is what actually degrades its input; reordering alone would be
a no-op.

Corruption only affects approaches that consume RCA (`skeptical`,
`direct_rca`). `none`, `static_shed`, `adaptive_shed` and `oracle` are
corruption-invariant; the corruption sweep therefore runs
`{skeptical, direct_rca, oracle, none}` and `oracle`/`none` serve as
invariant controls.

## 6. Seeds and pairing

`cell_seed = base_seed + pair_index * 1000` where `pair_index` enumerates
`(scenario, corruption_level)` pairs; `trial_seed = cell_seed + trial_index`.
Every approach inside a cell shares `trial_seed`, so offered load, shedding
randomness consumption order, and corruption triggers are matched — enabling
paired tests. The corruption trigger additionally mixes in `level` and
`trial_index`.

## 7. Batch matrix and robustness

A `Phase4BatchSpec` declares `scenarios × approaches × corruption_levels ×
trials_per_cell`. Planned batches:

- **A — primary:** 6 scenarios × 6 approaches × c=0 × n (pilot-selected).
- **B — corruption sweep (RQ1):** 5 fault scenarios × {skeptical,
  direct_rca, oracle, none} × c ∈ {0.25, 0.5, 0.75} × n.
- **C — ablation (RQ4):** {backend_latency, service_timeout} × 5 ablation
  variants × c ∈ {0, 0.5} × n, plus the full controller from batch A.
- **D — robustness:** severity/intensity/budget overrides on
  {backend_latency, concurrency_saturation} × {none, skeptical,
  direct_rca, oracle} × n.

Trial counts are chosen from pilot variance (see PHASE4_RESULTS.md), not
assumed.

## 8. Execution guarantees

- One batch at a time (single shared testbed); duplicate concurrent runs are
  rejected with HTTP 409.
- Cancellation is checked between trials; the in-flight trial completes.
- Every trial begins with isolated-mode verification and ends with config +
  fault restoration verified against read-back; `cleanup.verified` is part of
  the record and a failed verification marks the trial
  `completed_cleanup_warning`.
- Failed and cancelled trials are persisted and included in analysis —
  nothing is dropped.
