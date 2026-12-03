# Phase 5 Test Report

## Unit and build results

| Area | Result |
|---|---|
| Backend build | PASS |
| Backend tests | 8 passed |
| Frontend build | PASS |
| Frontend tests | 7 passed |
| Research-engine tests | 57 passed, 2 skipped |

The two research-engine skips are Docker-dependent control-testbed tests that require the isolated runtime testbed.

## Real Docker verification

| Check | Result |
|---|---|
| Docker daemon | PASS |
| Backend health | PASS |
| Frontend HTTP response | PASS |
| Research-engine health | PASS |
| Database migrations | PASS |
| Sample ZIP upload | PASS |
| Sample project start | PASS |
| Two-container visibility | PASS |
| Container logs | PASS |
| Environment stop | PASS |
| Container/network cleanup | PASS |
| Invalid ZIP failure | PASS |

## Remaining not verified

- Browser automation and visual navigation
- All three named external sample ZIP sets
- Real fault injection and Toxiproxy cleanup
- Real RCA with live uploaded testbed telemetry
- Real mitigation and rollback end to end
- Historical 585-trial row import and 585-row persistence verification
- CSV/JSON export round-trip for persisted research records
