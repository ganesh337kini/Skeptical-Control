# Phase 3 Architecture — Skeptical Control and Automated Mitigation

**Status:** Implemented and verified against an isolated real testbed on 2026-12-02.

## 1. Purpose

Phase 3 turns a Phase 2 root-cause hypothesis into a falsifiable experiment. It never
reports an RCA score as a probability and never trusts a simulated mitigation result.
Every intervention is applied to a real, isolated service, read back, measured under a
repeatable workload, and rolled back unless the evidence supports keeping it.

## 2. Runtime topology

```text
Frontend (/control)
    |
    | JWT
    v
Backend (Express, :3001)
    |  /api/research/experiments/:id/control/*
    |  /api/control-runs, /internal/control-runs
    v
Research engine (FastAPI, :8000)
    |  RealControlExperiment
    |  SkepticalController + BeliefManager + ExperimentEvaluator + SafetyEngine
    |  MitigationExecutor (HTTP)
    v
Isolated control testbed (Node.js, no third-party deps)
    |  gateway :18080  ->  backend :18081 (internal only)
    |  /__control/config, /__control/fault, /__control/metrics, /__control/metrics/reset
```

The testbed is a separate Docker Compose project
(`infrastructure/docker-compose.control-testbed.yml`). It is not the production stack and
is not reachable from the public Internet. The backend is published only on the internal
`control_testbed` network; the gateway is bound to `localhost:18080`.

## 3. Component map

| Layer | Files | Responsibility |
| --- | --- | --- |
| Decision engine | `research-engine/src/services/control/controller.py` | 11-step loop, six decisions, rollback policy, loop termination |
| Beliefs | `research-engine/src/services/control/belief.py` | Conservative Beta-Bernoulli priors, UCB selection, refused updates |
| Evaluation | `research-engine/src/services/control/evaluator.py` | Workload comparability, collateral impact, latency-only artifact detection |
| Safety | `research-engine/src/services/control/safety.py` | Pre/post checks, audit, cancellation, emergency stop |
| Execution | `research-engine/src/services/control/mitigation_executor.py` | Real HTTP apply, readback verification, restore, failure records |
| Testbed adapter | `research-engine/src/services/control/testbed_client.py` | Config/fault/metrics/reset calls to the isolated services |
| Workload | `research-engine/src/services/control/workload.py` | Real HTTP traffic, goodput, critical success, p95/p99, error and health metrics |
| Orchestration | `research-engine/src/services/control/real_experiment.py` | Reset, fault, pre-workload, RCA, control loop, cleanup, per-run audit scoping |
| API | `research-engine/src/main.py` | Control run/state/rollback/emergency-stop/replay endpoints and persistence hook |
| Persistence | `backend/src/routes/controlRuns.ts`, `backend/src/migrations/20240101000009_create_phase3_control_tables.ts` | Internal write API, authenticated read API, five relational tables |
| Frontend | `frontend/src/pages/SkepticalControlPage.tsx` | Real form inputs, real RCA/belief/metric rendering, rollback/replay/stop controls |
| Testbed runtime | `infrastructure/control-testbed/server.js` | Real enforcement of shedding, retry caps, concurrency limits, fault injection, telemetry |

Prometheus and Grafana are measurement/visualization components only. No mitigation is
executed through them.

## 4. Real experiment lifecycle

For each run the orchestrator performs:

1. **Validate** the request and acquire a per-experiment lock (409 on duplicate runs).
2. **Reset configuration and metrics** on both testbed services. Metrics reset is required
   so RCA sees only this run's latency window, not samples accumulated by earlier runs.
3. **Inject the requested fault** (e.g. 650 ms backend slowness) and verify it was applied.
4. **Run a baseline workload** and compute real `ExperimentMetrics` from HTTP responses.
5. **Run Phase 2 RCA** on those telemetry values; ranked suspects become hypotheses.
6. **Compute independent service priorities** from service metadata.
7. **Execute the controller loop**: select hypothesis, apply a bounded mitigation, read it
   back, run a comparable workload, collect post metrics, evaluate, update belief, decide.
8. **Roll back** each intervention that is harmful, ineffective, artifact-driven, unsafe,
   or inconclusive; verify restored config by readback.
9. **Scope safety/audit evidence** to the current run using event offsets so a run cannot
   inherit earlier runs' events.
10. **Clean up** fault and configuration, verify cleanup, persist, and update the experiment.

## 5. Persistence

The research engine does not connect to PostgreSQL directly. It posts a completed result
to the backend's internal endpoint using `INTERNAL_CONTROL_TOKEN`. The backend writes a
`control_runs` row plus steps, beliefs, metrics, and safety events in one transaction and
returns the generated run ID. Authenticated users read their runs through
`GET /api/control-runs` and `GET /api/control-runs/:id`.

Verified run in the final evidence:

- Experiment: `eb0219dc-08e5-4c19-a627-2789aebf9856`
- Persisted control run: `bcae828f-f740-4efe-b79b-8b8d1ab516bc`
- Rows: 3 steps, 2 beliefs, 7 metrics, 3 safety events
- Cleanup verified: `true`
- Final decision: `ABSTAIN`

## 6. Configuration

| Variable | Used by | Purpose |
| --- | --- | --- |
| `CONTROL_TESTBED_URL` | research engine | Gateway URL for config/fault/metrics APIs |
| `CONTROL_TESTBED_BACKEND_URL` | research engine | Backend URL on the internal testbed network |
| `CONTROL_TESTBED_TOKEN` | both | Optional shared token for testbed control endpoints |
| `CONTROL_PERSISTENCE_URL` | research engine | Backend internal persistence URL |
| `CONTROL_PERSISTENCE_TOKEN` / `INTERNAL_CONTROL_TOKEN` | both | Shared secret for internal persistence writes |
| `EXPERIMENT_STORE_DIR` | research engine | JSON experiment store directory |

## 7. Scope and non-goals

- The testbed is a controlled Node.js service pair, not the full Phase 2 microservice stack.
- The controller never touches production (`isolated_only` defaults to `true`).
- RCA scores remain weak ordering signals; posterior means describe intervention success
  under a comparable workload, not the probability that a service is the root cause.
- Replay re-executes a real workload; it does not claim byte-identical determinism.
- Phase 4 autonomous remediation is out of scope.

See [PHASE3_ALGORITHM.md](./PHASE3_ALGORITHM.md), [PHASE3_SAFETY.md](./PHASE3_SAFETY.md),
[PHASE3_API.md](./PHASE3_API.md), [PHASE3_TESTING.md](./PHASE3_TESTING.md), and
[PHASE3_ACCEPTANCE.md](./PHASE3_ACCEPTANCE.md).
