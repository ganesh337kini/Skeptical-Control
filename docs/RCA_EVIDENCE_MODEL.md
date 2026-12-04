# RCA Evidence Model

`ExplainableRCA` (`research-engine/src/services/rca.py`) produces a transparent,
evidence-based hypothesis ranking. Scores are **relative hypothesis weights,
not calibrated probabilities**.

## Inputs

The RCA engine consumes only observed data — never fault ground truth:

- `metrics.by_service[name]`: `requests`, `errors`, `error_rate`,
  `avg_latency_ms`, `p95_latency_ms`, `p99_latency_ms`, `availability`,
  `dependency_failures`.
- `metrics.baseline.by_service[name]` (optional): pre-fault reference metrics.
- `metrics.resources.by_service[name]` (optional): `cpu_percent`, `memory`
  from `docker stats` — displayed as evidence context, not scored.
- `logs[]`, `traces[]`: optional application telemetry.
- `services[]`, `dependencies[]`: discovered registry entries
  (`{"from": dependent, "to": dependency}`).

## Evidence types

| Type | Trigger | Weight |
|---|---|---|
| `metric` (strong) | error_rate ≥ 5%, p95 ≥ 500 ms, availability < 99%, dependency_failures > 0 | up to 0.35 |
| `metric` (weak) | sub-threshold elevations (err ≥ 1%, p95 ≥ 200 ms, avail < 99.9%) | 0.05 |
| `baseline` | absolute value materially abnormal AND ≥1.5× latency / +2% errors / −1% availability vs baseline | 0.15 |
| `log` | error keywords in service logs | 0.15 |
| `trace` | trace duration ≥ 500 ms | 0.10 |
| `telemetry` | service declared but unprobed | 0.0 (marks `missing`) |

Baseline deltas are guarded by absolute materiality thresholds so uniform
machine drift cannot fabricate equal evidence on every service.

## Per-suspect output

- `hypothesis_score` (0–1 relative weight), `uncertainty`, `rank`
- `telemetry_status`: `observed` | `missing`
- `observed`: the raw metrics the score was computed from
- `evidence[]`: every contributing observation with its weight
- `impacted_services`: services that **depend on** the suspect (declared)
- `declared_dependencies`: what the suspect itself depends on
- `supporting_traces`

## Top-level flags

- `anomaly_detected` — any suspect scored > 0
- `insufficient_evidence` — no per-service telemetry at all
- `baseline_used` — comparative evidence was included

## Semantics

- `telemetry_status: missing` → uncertainty 1.0; the service can be neither
  confirmed nor excluded.
- Telemetry present, no anomaly → uncertainty 0.9.
- Zero scores with `anomaly_detected: false` mean "no evidence", not
  "proven innocent".
- Dependency edges are declared topology, **not** observed impact.
