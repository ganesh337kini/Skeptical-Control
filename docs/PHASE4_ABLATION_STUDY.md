# Phase 4 — Ablation and Robustness Study

## 1. Component ablations (RQ4)

Each ablation removes exactly one Skeptical Control component while keeping
everything else identical (same scenarios, corruption levels, seeds, workload
windows, and safety-bounded executor):

| Variant | Component removed | Hypothesis tested |
|---|---|---|
| `skeptical_no_belief` | Beta-Bernoulli belief updates | Do outcome-driven beliefs improve hypothesis selection vs frozen priors? |
| `skeptical_no_ucb` | UCB exploration term | Does exploration beyond raw RCA ranking prevent over-committing to a wrong top suspect? |
| `skeptical_no_rollback` | Restore-on-bad-verdict | How much harm do un-rolled-back interventions cause? (**unsafe sim**) |
| `skeptical_no_priorities` | Independent service priority | Does prioritisation change which hypothesis is tested first? |
| `skeptical_no_safety` | Pre/post safety checks | What violations occur without guardrails? (**unsafe sim**) |

Mechanics (implemented as `flags` in `SkepticalController.run_step`):

- `use_belief_updates=false` → `BeliefManager.update_belief` is skipped;
  outcomes are appended to the record but α/β and `updated_belief` stay at
  their priors. Selection therefore cannot learn within the run.
- `use_ucb_selection=false` → candidate = eligible hypothesis with the
  highest raw `initial_score` (pure RCA-ranking trust, deterministic tie-break
  by fewest prior interventions then service name).
- `use_rollback=false` → when the decision logic says rollback, the executor
  restore is skipped and `rollback_status.skipped_by_ablation=true` is
  recorded; the harmful config persists for the remainder of that window.
  Trial-end cleanup still restores everything (hygiene, not controller
  behaviour).
- `use_service_priorities=false` → empty priority map; UCB impact term
  defaults to each hypothesis's neutral `service_priority` (0.5).
- `use_safety_checks=false` → `validate_pre_intervention` and
  `check_post_intervention` are bypassed (`post_ok=True`); the evaluator's
  verdict-driven decisions still run. Every step is marked
  `unsafe_simulation=true`.

Unsafe variants are only runnable with `allow_unsafe_simulations=true` and
are labelled in every persisted record. They quantify component value; they
are never claimed as production behaviour.

Ablations run on `backend_latency` and `service_timeout` (a mild and a
severe degradation) at corruption {0, 0.5} so both clean and corrupted RCA
inputs are covered.

## 2. Robustness sweeps

| Axis | Variation | Rationale |
|---|---|---|
| RCA corruption | 0 / 25 / 50 / 75% | RQ1 — graceful degradation vs cliff |
| Workload intensity | `target_rps` 24 vs 36 | Does the controller cope with heavier offered load? |
| Fault severity | `latency_ms` 400 vs 800 (backend_latency); capacity 4 vs 2 (concurrency_saturation) | Does performance hold as faults worsen? |
| Intervention budget | `max_intervention_pct` 30 vs 15 | Does the safety bound trade recovery for safety? |
| Critical fraction | 0.25 vs 0.5 | Does protecting critical traffic scale with its share? |

Each robustness cell uses the same paired-seed scheme and the same six (or
four, where RCA is irrelevant) approaches, with n chosen from the pilot.

## 3. What is *not* ablated and why

- The evaluator's metric weights — they are part of the method under test,
  not an independent component; changing them would define a different
  controller.
- The testbed itself — all approaches share it; there is nothing to ablate.
- `oracle` — it has no learnable components; it is a bound, not a method.

## 4. Executed results (batch `p4dad414b7`, n=3/cell, c∈{0,0.5})

| Variant | healthy gp | healthy err | saturation gp | saturation err | Interpretation |
|---|---|---|---|---|---|
| skeptical (full) | 22.11–22.17 | .081–.083 | 17.66–17.74 | .056–.076 | reference |
| no_belief | 22.10–22.55 | .065–.083 | 17.65–17.75 | .049–.081 | ≈ full — no measurable effect at n=3 |
| no_ucb | 21.97–22.21 | .079–.088 | 17.67–17.72 | .067–.072 | ≈ full |
| no_rollback | **19.83–20.23** | **.162–.178** | 17.51–17.62 | **.137–.139** | **clearly harmful — rollback is the dominant component** |
| no_priorities | 22.45–22.55 | .065–.069 | 17.63–17.75 | .083 | ≈ full |
| no_safety | 21.99–22.66 | .060–.088 | 17.74–17.83 | .053–.063 | ≈ full on these scenarios |

On `healthy`, removing rollback lets a bad shed persist for the whole
window (gp −2.3, err +2×); on `concurrency_saturation` it doubles the
measured error rate. The other four ablations are statistically
indistinguishable from the full controller at n=3 — reported as null
results, possibly underpowered rather than truly useless.
