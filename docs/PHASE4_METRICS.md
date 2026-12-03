# Phase 4 — Metrics and Their Definitions

Every number reported comes from real HTTP outcomes and the testbed's own
`/__control/metrics` counters. No metric is synthesised from a model or
assumed. Each trial stores all four workload windows (`baseline`, `faulted`,
`post`…, `recovery`) with raw status counts and per-service counter deltas,
so every aggregate can be recomputed.

## 1. Window-level metrics (per workload run)

Measured by `HttpWorkloadRunner` from real request outcomes:

| Metric | Definition |
|---|---|
| `goodput_rps` | successful (2xx/3xx) requests per second of wall time |
| `critical_request_success_rate` | successes / critical-priority requests |
| `p95_latency_ms`, `p99_latency_ms` | percentiles over **successful** request latencies |
| `error_rate` | non-2xx/3xx fraction of all requests (includes sheds and rejections) |
| `rejected_requests` | HTTP 429 (shed) + 503 (concurrency reject) count |
| `shed_requests` / `concurrency_rejected_requests` | split of rejections by mechanism |
| `recovery_time_seconds` | time to first streak of 10 consecutive successes (internal measure) |
| `downstream_health` | per-service success ratios from counter deltas |
| `cpu_utilization`, `memory_utilization` | from testbed `/__control/metrics` |
| `workload_rps`, `duration_seconds`, `request_count` | offered load and raw counts |

## 2. Trial-level aggregates (`aggregated_metrics`)

- `baseline`, `faulted`, `outcome`, `recovery` — the metric bundles above for
  each window phase (`outcome` = last post window).
- Primary analysis metrics are taken from the **outcome** window:
  `goodput_rps`, `critical_request_success_rate`, `p95/p99_latency_ms`,
  `error_rate`, `rejected_requests`.
- `recovery_time_seconds` and `recovered_within_window` come from the
  recovery window; `recovered_within_window` requires
  `goodput ≥ 90%` of baseline **and** critical success within 2 points of
  baseline.
- `deltas.outcome_vs_faulted` — goodput / critical-success / error-rate
  changes attributable to the intervention.

## 3. Intervention accounting

| Metric | Definition |
|---|---|
| `interventions_applied` | count of applied mitigation actions (controller steps or approach applies) |
| `harmful_interventions` | post windows whose `ExperimentEvaluator` verdict is `harmful` or `artifact` vs the faulted window — i.e. latency-only improvements, critical-traffic loss, or goodput collapse beyond the declared shed budget |
| `unnecessary_interventions` | interventions applied during the `healthy` scenario (nothing was wrong) |
| `misdirected_interventions` | interventions targeting a service other than the ground-truth fault target |
| `rollback_count` / `rollback_success_count` | controller-initiated restores and how many verified |
| `intervention_duration_seconds` | sum of post-window durations (time the system spent under intervention) |
| `intervention_cost` | Σ shed%/100 for shedding actions, 0.1 per other action type — a coarse, documented footprint proxy |
| `collateral_impact` | max increase in the **unaffected** service's own server-side error rate (`error_total/requests_total` from its counters) between faulted and post windows; `null` when there is no fault or insufficient windows |

## 4. RCA evidence per trial

- `rca_ranking` — raw suspects from `ExplainableRCA` on the faulted window.
- `corrupted_ranking` — suspects after injected corruption.
- `corruption_config` — `{method, level, seed, trial_index, applied,
  original_top, corrupted_top, top1_preserved}`.
- `measured_rca_top1_accuracy_inputs` — evaluation-layer comparison of raw
  and corrupted top suspects vs the ground-truth target.

## 5. Explicit non-metrics / caveats

- **Latency improvement alone is never success.** The evaluator refuses to
  count a window as effective when goodput collapses, errors rise, critical
  requests fail, or downstream health drops (`latency_only_artifact`).
- **Shedding is not recovery.** Rejected requests count in `error_rate` and
  `rejected_requests`; a controller that "recovers" by rejecting everything
  scores poorly on goodput and critical success.
- `p95/p99` are computed over successful requests only; combined with
  `error_rate` they cannot hide a high failure fraction.
- `intervention_cost` is a documented proxy, not a currency — it exists to
  penalise footprint in the evaluator and to compare approaches' aggressiveness.
- Recovery is measured after **both** fault removal and full config restore;
  it therefore reflects natural healing, not mitigation.
