# Phase 3 API — Control Runs and Persistence

## 1. Authentication

Browser and client calls to `/api/research/experiments/...` and `/api/control-runs`
require a JWT bearer token from `/api/auth/signup` or `/api/auth/login`. The backend
forwards `x-user-id` to the research engine so a persisted run is associated with the
authenticated user. Internal persistence writes use a separate shared token
(`INTERNAL_CONTROL_TOKEN`) and are not public endpoints.

## 2. Research engine control endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/api/experiments/{experiment_id}/control/run` | Execute a real isolated control experiment |
| GET | `/api/experiments/{experiment_id}/control` | Read last control result, state, safety events, audit log |
| POST | `/api/experiments/{experiment_id}/control/rollback` | Restore all testbed configs and mark `ROLLBACK` |
| POST | `/api/experiments/{experiment_id}/control/emergency-stop` | Cancel, restore, and mark `ABSTAIN` |
| POST | `/api/experiments/{experiment_id}/control/emergency-stop/clear` | Clear the global emergency stop flag |
| POST | `/api/experiments/{experiment_id}/control/replay` | Re-execute saved real fault/workload configuration |

### Run request

No synthetic metrics or hard-coded suspects are accepted. The default path runs Phase 2
RCA on the pre-intervention telemetry.

```json
{
  "fault": {
    "target_service": "backend",
    "mode": "slow",
    "latency_ms": 650,
    "error_rate": 0.0,
    "capacity": 1000,
    "jitter_ms": 0
  },
  "workload": {
    "target_rps": 20.0,
    "duration_seconds": 5.0,
    "concurrency": 20,
    "critical_fraction": 0.3,
    "request_timeout_seconds": 4.0,
    "seed": 11
  },
  "available_actions": [
    "traffic_shedding",
    "retry_control",
    "concurrency_control"
  ],
  "environment_mode": "isolated",
  "max_iterations": 3
}
```

Optional fields: `safety_constraints`, `rca_suspects`, `service_priorities`. Supplying
explicit suspects is for controlled evaluation only; it does not bypass real RCA unless
the caller intentionally overrides it.

### Run response (selected fields)

```json
{
  "experiment_id": "...",
  "control": {
    "status": "completed",
    "iterations": 3,
    "steps": [],
    "final_decision": "ABSTAIN",
    "final_reasoning": "...",
    "rca": {},
    "service_priorities": {},
    "pre_workload": {},
    "updated_belief_state": [],
    "safety_events": [],
    "audit_log": [],
    "cleanup": {"verified": true},
    "persistence": {
      "enabled": true,
      "id": "bcae828f-f740-4efe-b79b-8b8d1ab516bc",
      "persisted": true,
      "steps": 3,
      "beliefs": 2,
      "safety_events": 3
    },
    "score_semantics": "RCA scores are relative ranking weights, not calibrated probabilities."
  }
}
```

### Status codes

| Code | Meaning |
| --- | --- |
| 404 | Experiment not found |
| 409 | A control run is already in progress for this experiment |
| 400 | Replay requested without a saved control configuration |
| 503 | Real testbed execution or rollback failed |
| 500 | Unexpected control failure |

## 3. Persistence endpoints

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| POST | `/internal/control-runs` | `Authorization: Bearer $INTERNAL_CONTROL_TOKEN` | Upsert a completed run and its child rows |
| GET | `/api/control-runs` | JWT | List the caller's last 50 runs |
| GET | `/api/control-runs/:id` | JWT | Read one run with steps, beliefs, metrics, safety events |

The internal write is transactional: the run upsert deletes and reinserts child rows, then
commits all of them together. `belief_history` and `observed_outcomes` are JSON-encoded
before insertion into `jsonb` columns.

When `CONTROL_PERSISTENCE_URL` is unset, the research engine returns
`persistence: {"enabled": false}` and the run still completes normally. When persistence
is enabled but the backend rejects the write, the error is included in the response and a
safety event is recorded.

## 4. Frontend route

`frontend/src/pages/SkepticalControlPage.tsx` is mounted at `/control`. It submits the
real fault/workload/action form, renders only API-returned RCA, beliefs, metrics, and
timeline, and exposes rollback, emergency stop, and replay controls. No hard-coded
suspects, priorities, or metrics remain in the page.

## 5. Configuration references

See [PHASE3_ARCHITECTURE.md](./PHASE3_ARCHITECTURE.md) for environment variables. The
Express JSON body limit is `2mb` to accommodate full evidence payloads. The testbed APIs
require the same optional `CONTROL_TESTBED_TOKEN` on both the research adapter and the
isolated services.
