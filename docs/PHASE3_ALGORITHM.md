# Phase 3 Algorithm — Conservative Beliefs and Skeptical Decisions

## 1. Framing

The controller treats RCA as a set of competing hypotheses, not as a verdict. For each
selected hypothesis it performs one bounded, reversible intervention, observes a real
outcome under a comparable workload, updates a belief only from valid evidence, and then
chooses one of six decisions:

`KEEP`, `INCREASE_CAUTIOUSLY`, `ROLLBACK`, `TEST_NEXT_HYPOTHESIS`,
`GATHER_MORE_EVIDENCE`, `ABSTAIN`.

## 2. Inputs

- `rca_suspects`: ranked services with `hypothesis_score` and `uncertainty` from Phase 2 RCA.
- `service_priorities`: independent business/impact ranking from Phase 2 service priority.
- `safety_constraints`: hard limits (see [PHASE3_SAFETY.md](./PHASE3_SAFETY.md)).
- `pre_metrics` / `post_metrics`: real values from `HttpWorkloadRunner`.

Ground-truth fault records are never used as prediction inputs.

## 3. Belief initialization

Raw RCA scores are relative ranking weights, **not calibrated probabilities**. Each
hypothesis receives a weakly informative Beta prior with effective sample size
`N0 = 4.0`:

```text
mu0   = clip(0.15 + 0.55 * rca_score * (1 - 0.5 * rca_uncertainty), 0.10, 0.70)
alpha0 = N0 * mu0
beta0  = N0 * (1 - mu0)
```

Even a top-ranked suspect with `rca_score = 1.0` starts with mean at most `0.70` and a
wide credible interval. The initial `belief_history` entry explicitly records that the
RCA score is a ranking weight.

## 4. Candidate selection

Eligible hypotheses are those not `refuted`, `abstained`, or excluded by the loop.
The next candidate maximizes:

```text
score(h) = updated_belief(h) + 0.35 * uncertainty(h) + 0.25 * service_priority(h)
```

Ties break toward the hypothesis with fewer prior interventions, then by service name.
This is an optimistic-but-capped UCB rule: uncertain hypotheses get explored, but never
without a safety-bounded experiment.

## 5. Intervention selection

In order of preference, if permitted by `available_actions`:

| Action | Parameters | Expected check |
| --- | --- | --- |
| `traffic_shedding` | 10% step, capped by `max_intervention_pct`, `target_priority=low`, `preserve_critical=true`, 60 s expiry | Does relieving low-priority load help without harming critical requests? |
| `retry_control` | `max_retries=1`, `backoff_ms=200`, `jitter_ms=50`, `prevent_amplification=true` | Is retry amplification the bottleneck? |
| `concurrency_control` | `max_concurrent_requests=40`, `queue_limit=20`, `preserve_critical_capacity=true` | Is unbounded concurrency causing queue collapse? |

## 6. Workload comparability

The offered load, not achieved goodput, is compared:

```text
workload_diff_ratio = |rps_post - rps_pre| / max(rps_pre, rps_post, 1)
comparable = rps_pre > 0 and rps_post > 0 and ratio <= 0.25
```

Non-comparable measurements produce an `inconclusive` verdict and are not used to confirm
a hypothesis.

## 7. Evaluation and effectiveness

`ExperimentEvaluator` starts at a neutral `0.50` and adjusts for:

- goodput delta, with an allowance for declared low-priority shedding;
- critical request success delta (strongest positive/negative weight);
- error rate delta;
- p95/p99 latency delta, **only** when not a latency-only artifact;
- downstream health delta;
- excess rejected requests and collateral impact;
- intervention cost and duration.

A latency-only artifact is flagged when p95 improves by at least 10% while goodput,
errors, critical success, or downstream health worsen. It is penalized, never treated as
root-cause confirmation.

Verdicts:

| Verdict | Condition (summary) |
| --- | --- |
| `inconclusive` | workload not comparable, or score in `[0.45, 0.58)` without critical preservation |
| `artifact` | latency-only artifact detected |
| `harmful` | collateral >= 0.30, critical success dropped > 2 pp, or score < 0.30 |
| `ineffective` | score < 0.45 |
| `effective` | score >= 0.58 and critical traffic preserved |

## 8. Belief update

For valid, comparable, safe, non-artifact evidence:

```text
alpha' = alpha + w * y
beta'  = beta + w * (1 - y)
mu'    = alpha' / (alpha' + beta')
```

`y` is the effectiveness score clipped to `[0, 1]`; `w = 1.5` when comparable and `0.1`
otherwise. Unsafe or non-comparable outcomes use `y = 0.05` and the update is recorded as
`update_refused` rather than folded into the posterior as proof. Each hypothesis keeps
`alpha`, `beta`, mean, credible interval, status, intervention history, and outcome history.

Status rules:

- `refuted` when `y < 0.30`, at least one outcome exists, and mean < 0.48;
- `supported` when `y >= 0.55` and mean >= 0.55;
- `testing` otherwise.

## 9. Decision policy

| Condition | Decision | Rollback |
| --- | --- | --- |
| Post safety violation | `ROLLBACK` | yes |
| Latency-only artifact, another viable hypothesis | `TEST_NEXT_HYPOTHESIS` | yes |
| Latency-only artifact, no alternative | `ROLLBACK` | yes |
| Harmful, another viable hypothesis | `TEST_NEXT_HYPOTHESIS` | yes |
| Harmful, no alternative | `ROLLBACK` / `ABSTAIN` if exhausted | yes |
| Ineffective, another viable hypothesis | `TEST_NEXT_HYPOTHESIS` | yes |
| Ineffective, repeated on same hypothesis | `ABSTAIN` | yes |
| Ineffective, first comparable trial | `GATHER_MORE_EVIDENCE` | yes |
| Inconclusive, first trial | `GATHER_MORE_EVIDENCE` | yes |
| Inconclusive after repeated trials | `TEST_NEXT_HYPOTHESIS` or `ABSTAIN` | yes |
| Effective, shedding below cap and belief < 0.78 | `INCREASE_CAUTIOUSLY` | no |
| Effective, otherwise | `KEEP` | no |

An ineffective result is never escalated to `INCREASE_CAUTIOUSLY`.

Loop termination: if `TEST_NEXT_HYPOTHESIS` leaves no untested viable hypothesis, the step
is converted to `ABSTAIN`. If a final `ROLLBACK` leaves no viable hypothesis, the decision
is also converted to `ABSTAIN` with an appended reason. No intervention is retained when
the controller abstains.

## 10. Worked example from the final evidence

Fault: backend slow 650 ms. Workload: 20 rps, 5 s, 20 concurrent, 30% critical.

- RCA ranked `gateway` 0.22 and `backend` 0.218, both with uncertainty 0.78.
- Step 1: 10% shedding on gateway was harmful (effectiveness 0.2716, collateral 0.14,
  error rate +0.07). Decision `TEST_NEXT_HYPOTHESIS`; rolled back and readback verified.
- Step 2: 10% shedding on backend was ineffective (effectiveness 0.3167, goodput -3.93%).
  Decision `GATHER_MORE_EVIDENCE`; rolled back rather than escalating.
- Step 3: a further backend trial was harmful (effectiveness 0.2758, collateral 0.20).
  With no viable hypothesis remaining, the step became `ABSTAIN`.
- Final beliefs: gateway 0.2368 (`refuted`), backend 0.2545 (`refuted`).

The run did not claim to identify the root cause. It demonstrated that the controller
refused ineffective/harmful mitigations, restored every change, and abstained.

## 11. Replay semantics

Replay reuses the saved real fault and workload configuration. It is explicitly marked
`deterministic_claim: false` and returns `same_final_decision`, not byte-identical replay.
Network timing and stochastic shedding mean outcomes and decisions may legitimately differ.
