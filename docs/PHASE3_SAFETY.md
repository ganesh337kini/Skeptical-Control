# Phase 3 Safety — Boundaries, Rollback, and Audit

## 1. Principles

1. **Isolated only.** The controller cannot modify production systems.
2. **Bounded and reversible.** Every action has hard parameter limits and an expiry.
3. **Verified execution.** An apply or restore is accepted only after HTTP readback matches.
4. **Fail closed.** Measurement or executor failures trigger rollback and refuse belief updates.
5. **Scoped evidence.** Safety and audit events are offset per run so old alerts are not inherited.
6. **Explicit abstention.** Insufficient or contradictory evidence never becomes a guess.

## 2. Isolation boundary

`SafetyConstraints.isolated_only` defaults to `true`. Any `environment_mode` of
`production`, `prod`, or `live` is rejected. The target service must be one of the known
isolated testbed services. The testbed backend is not published to the host; only the
gateway is exposed on `localhost`. No Prometheus, Grafana, or production endpoint can
execute a mitigation.

## 3. Hard limits

| Constraint | Default | Allowed range |
| --- | --- | --- |
| `max_intervention_pct` | 30.0 | 1–50 |
| `max_experiment_duration_seconds` | 120 | 5–600 |
| `max_critical_failure_rate` | 0.02 | 0–0.5 |
| `max_resource_utilization` | 0.85 | 0.1–0.99 |
| `max_rejected_fraction` | 0.35 | 0–1 |
| `max_collateral_impact` | 0.45 | 0–1 |
| `isolated_only` | true | boolean |

### Pre-flight validation

| Action | Enforced bounds |
| --- | --- |
| Traffic shedding | `0 < shed_percentage <= max_intervention_pct`; expiry `0 < s <= max_experiment_duration_seconds`; `target_priority=low`; `preserve_critical=true` |
| Retry control | `0 <= max_retries <= 3`; `0 <= backoff_ms <= 2000`; `0 <= jitter_ms <= 1000`; `prevent_amplification=true` |
| Concurrency control | `1 <= max_concurrent_requests <= 1000`; `0 <= queue_limit <= 500`; `preserve_critical_capacity=true` |

Emergency stop and cancelled experiments also block pre-flight approval.

### Post-intervention validation

A post workload is unsafe if any of the following holds:

- critical request failure rate > `max_critical_failure_rate`;
- CPU or memory utilization > `max_resource_utilization`;
- duration > `max_experiment_duration_seconds`;
- rejected fraction > `max_rejected_fraction` for shedding actions;
- collateral impact > `max_collateral_impact`.

All trigger automatic rollback.

## 4. Readback verification

`MitigationExecutor.apply()` writes a new config through the testbed HTTP API, reads it
back, and compares the intended action section field by field. Any mismatch raises
`MitigationExecutionError` with a structured `record` containing the attempted config,
observed config, and mismatch details. `restore()` does the same against the previous
config (or defaults when no previous config was supplied).

In the verified real run, all three apply records and all three restore records reported
`readback_verified: true`.

## 5. Failure handling

- **Apply/readback failure:** recorded as `executor_failure`, no workload is run, and
  restoration is attempted from the recorded previous config.
- **Post-workload/telemetry failure:** recorded, config restored, belief update refused,
  decision `ROLLBACK`.
- **Rollback failure:** recorded as `executor_failure` with the executor record; the step
  reports `rolled_back: false` and an error rather than claiming success.
- **Persistence failure:** does not retroactively change a completed real run; it is
  recorded as an executor failure and surfaced as `persistence.enabled/error`.
- **Cleanup failure:** recorded in `cleanup.errors`; `cleanup.verified` is `false` when
  verification fails.

## 6. Emergency stop and cancellation

- `POST /api/experiments/:id/control/emergency-stop` sets global emergency stop, cancels
  the experiment, restores all testbed configs, records a safety event, and sets the
  control decision to `ABSTAIN`.
- `POST .../emergency-stop/clear` clears the global stop flag.
- `POST .../control/rollback` performs an operator-initiated rollback of all configs and
  sets the decision to `ROLLBACK`.
- `SafetyEngine.is_cancelled()` is checked by the controller before interventions.

## 7. Audit and safety events

`SafetyEngine` records:

- `pre_flight_approved`, `pre_flight_rejected`;
- `rollback_completed`, `executor_failure`;
- `emergency_stop`, `emergency_stop_cleared`, `experiment_cancelled`.

Both `audit_log` and `safety_events` are returned per step and per run. The real
orchestrator captures offsets before a run and slices the shared process-level lists, so a
new run reports only its own events. Final evidence recorded three `rollback_completed`
events and no inherited events.

## 8. Limitations

- Safety checks are only as good as the emitted telemetry; the testbed is a controlled
  surrogate, not a production-grade service mesh.
- A successful mitigation is not proof of root cause; evidence only supports or refutes
  the tested intervention hypothesis.
- Emergency stop uses a process-level flag; restarting the research engine clears it.
- Internal persistence uses a shared bearer token, not a per-run scoped credential.
- No production access is permitted in Phase 3.
