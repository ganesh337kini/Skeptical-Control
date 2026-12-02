# Phase 3 Testing — Verification and Evidence

## 1. Commands and results

All commands were run on 2026-12-02 from the repository root unless noted.

| Suite | Command | Result |
| --- | --- | --- |
| Research engine | `cd research-engine && .venv/bin/python -m pytest src/__tests__ -q` | **18 passed** |
| Backend | `cd backend && npm test -- --runInBand` | **2 suites, 8 tests passed** |
| Frontend | `cd frontend && npm test -- --run` | **2 files, 7 tests passed** |
| Backend build/type-check | `cd backend && npm run build` | passed (`tsc`) |
| Frontend build/type-check | `cd frontend && npm run build` | passed (`tsc && vite build`) |

The research API tests need the application dependencies in `requirements.txt`
(`prometheus-client`, `opentelemetry-instrumentation-fastapi`, SDK). With only the minimal
test environment, two API tests skip via `pytest.importorskip`. A test-session
`conftest.py` points `WORKSPACE_DIR` and `UPLOAD_DIR` at writable temporary directories so
`src/main.py` can be imported outside Docker.

## 2. Research-engine coverage

`research-engine/src/__tests__/test_phase3_control.py` covers:

- RCA score initialization does not become a calibrated probability;
- belief increases on effective and decreases on ineffective evidence;
- all three mitigation action types can be selected;
- production and excessive interventions are blocked;
- unsafe post metrics trigger automatic rollback and config restoration;
- latency-only artifacts do not prove root cause and switch hypothesis;
- inconclusive/non-comparable evidence gathers more data then abstains;
- ineffective results never escalate to `INCREASE_CAUTIOUSLY`;
- executor failures are recorded and rolled back without attribute errors;
- exhausted hypotheses terminate as `ABSTAIN`;
- API uses the real experiment adapter, replays without deterministic claims, and guards
  duplicate runs.

## 3. Backend and frontend coverage

- `backend/src/__tests__/controlRuns.test.ts`: internal token rejection, missing payload
  rejection, authenticated read requirement.
- `frontend/src/__tests__/skepticalControl.test.tsx`: renders only API-returned RCA/belief
  data; submits real fault, workload, and action settings without hard-coded suspects.
- `frontend/src/__tests__/components.test.tsx`: existing component smoke tests.

The frontend tests emit non-fatal React `act(...)` warnings after async state updates; all
assertions pass.

## 4. Real evidence run

Saved evidence:

- `docs/evidence/phase3-real-mitigation-run.json` — full real run (about 77 KB).
- `docs/evidence/phase3-api-persistence-run.json` — authenticated API + PostgreSQL
  verification (about 3.4 KB after removing redundant large `result`/`run_payload` copies).

Final run summary:

| Field | Value |
| --- | --- |
| Experiment | `eb0219dc-08e5-4c19-a627-2789aebf9856` |
| Persisted run | `bcae828f-f740-4efe-b79b-8b8d1ab516bc` |
| Fault | backend slow 650 ms, 0% errors |
| Workload | 20 rps, 5 s, concurrency 20, 30% critical, seed 11 |
| RCA | gateway 0.22 (uncertainty 0.78), backend 0.218 (uncertainty 0.78) |
| Pre p95 | 666.24 ms; goodput 17.79 rps; critical success 100% |
| Decisions | `TEST_NEXT_HYPOTHESIS`, `GATHER_MORE_EVIDENCE`, `ABSTAIN` |
| Final decision | `ABSTAIN` |
| Final beliefs | gateway 0.2368 `refuted`, backend 0.2545 `refuted` |
| Rollbacks | 3, each with `readback_verified: true` |
| Safety events | 3 `rollback_completed`, scoped to this run |
| Cleanup | verified |
| Persistence counts | 3 steps, 2 beliefs, 7 metrics, 3 safety events |
| Metric sources | all `real-testbed-workload` |

## 5. Reproduction

1. Start the core stack: `docker compose up -d --build` (or `docker-compose` if the v2
   plugin is unavailable).
2. Start the isolated testbed:
   `docker-compose -f infrastructure/docker-compose.control-testbed.yml up -d --build`.
3. Confirm `http://localhost:8000/health`, `http://localhost:18080/health`, and the
   internal backend health endpoint are healthy.
4. Restart the research engine after Python changes (bind mount does not reload imports).
5. Rebuild the backend before restarting it because `npm start` serves `dist`.
6. Create an authenticated experiment and POST the run request shown in
   [PHASE3_API.md](./PHASE3_API.md).
7. Clean up by running a final control run or calling the rollback endpoint; verify
   `cleanup.verified` and the testbed `/__control/config` defaults.

## 6. Known warnings and limitations

- `pytest-asyncio` warns that `asyncio_default_fixture_loop_scope` is unset.
- Starlette warns that `httpx` with `TestClient` is deprecated.
- Several `datetime.utcnow()` deprecation warnings remain in legacy code paths.
- Vite warns about a large bundle chunk; it does not affect correctness.
- Replay is stochastic by design; only `same_final_decision` is reported.
- The full artifact set is not byte-identical across runs because timestamps, IDs, and
  network timings differ.
