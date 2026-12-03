# Phase 5 — Repository and Phase 4 Audit

**Audit date:** 2026-12-03

## Repository state

- Branch: `phase5`
- Working tree before audit: clean
- HEAD: `6b7fdc854d68061db4d3730b8f3c6258820fa5a5`
- HEAD subject: Merge pull request #3 from `ganesh337kini/feature/phase-3-skeptical-control`
- Remote: `origin https://github.com/ganesh337kini/Skeptical-Control.git`
- Local `phase5` and `main` both point to HEAD. `origin/main` is the same commit.
- Remote feature branch `origin/feature/phase-3-skeptical-control` is at commit `62bbaf1`.
- No local modifications or untracked files were present before the audit.

The repository contains Phase 1, Phase 2, and Phase 3 implementation and Phase 4 source code. No Phase 6 work or phase-changing Git action is indicated.

## Phase 4 evidence found

The following implementation and evidence artifacts were found:

- Phase 4 services under `research-engine/src/services/phase4/`
- Phase 4 API routes under `backend/src/routes/experiments.ts`
- Phase 4 migrations:
  - `20240101000006_create_experiments.ts`
  - `20240101000008_create_research_experiments_table.ts`
  - `20240101000010_widen_research_experiments_corruption_level.ts`
- Phase 4 tests in `research-engine/src/__tests__/test_phase4.py`
- Phase 4 reports under `docs/PHASE4_*.md`
- `batch-report.yaml`

The documentation reports 585 trial rows across nine batches. This is historical evidence and was not assumed to be valid or persistent.

## Database verification

Docker Desktop and the Docker engine are available. PostgreSQL is running in `skeptical-control-postgres`.

Database verification found:

- `research_experiments` table: missing
- `research_batches` table: missing
- No 585 persisted trial rows could be verified in the local database

Consequently, the previously documented 585-trial persistence state is **NOT VERIFIED** in the current local database. The Phase 4 source and reports remain preserved, but database evidence must be restored or reproduced before it can be accepted as current persistence evidence.

## Automated test baseline

At the start of Phase 5:

- Backend: 2 suites passed, 8 tests passed
- Frontend: 2 test files passed, 7 tests passed
- Research engine: 56 passed, 2 skipped, 1 failed
- Research-engine failure:
  - `test_inspect_no_compose_file`
  - The implementation now returns a newer, more descriptive message than the test's old regex

The Phase 4 Python tests passed in the initial baseline.

## Docker environment baseline

The first full Compose attempt exposed that port `3001` was already unavailable when backend container creation was attempted. Docker infrastructure containers were available, but backend and research-engine application containers were not started.

This port collision is one environmental blocker to verify, not yet enough to conclude it is the application startup root cause.

## Environment lifecycle findings

Preliminary code review identified the following verified or high-risk issues:

1. The backend creates a `starting` environment record and later marks it `running` immediately after the research-engine HTTP call returns.
2. The research engine verifies containers with `_wait_for_containers`, but its documented final timeout behavior can accept running containers without a passing health state.
3. Start failures are persisted by the backend as `failed`, but the frontend status reconciliation also has paths that can still render generic stopped state.
4. The engine re-extracts and rewrites the workspace during inspection and startup; compose discovery and extraction need explicit end-to-end verification.
5. The `_cleanup_compose_project()` best-effort routine unregisters resources but does not return a cleanup failure to the caller.
6. Compose discovery is recursive, shallowest-first, but ambiguous archives containing more than one compose file are not validated for an explicit project-root match.
7. The existing security checks reject privileged and host-path configurations, but build contexts and relative bind mounts require end-to-end verification.
8. Frontend status, container, and log presentation need browser verification after real startup works.

## Initial root-cause status

**NOT YET VERIFIED:** The reported environment-start failure is not yet proven to a single root cause. Docker daemon access is available, but a real backend/research-engine startup and ZIP-upload-to-container-start run are required.

Confirmed baseline blockers:

- Local Phase 4 database tables are absent
- One research-engine unit test has a stale error-message assertion
- The previously attempted full Compose startup encountered port `3001` binding conflict
- Application containers were not fully running, so no real Docker uploaded-project evidence exists

## Mandatory implementation gate

Implementation may proceed only as Phase 5 work that preserves existing Phase 1–4 code and evidence. Before claiming environment startup fixed, Phase 5 must demonstrate:

- Real Docker daemon communication
- Successful Compose build and start
- ZIP extraction and compose discovery
- Container count and running/healthy status
- Logs and stop/cleanup
- Persisted `failed` reason on every real failure

## Verified Phase 5 findings

### Verified root causes

1. **Fresh database startup was blocked at migration `20240101000006_create_experiments`**
   - The migration used `uuid_generate_v4()`, but the database did not provide that function.
   - The migration was corrected to use the existing PostgreSQL convention `gen_random_uuid()`.
   - After restart, migrations completed through Phase 3 and Phase 4, including `research_experiments`, `research_batches`, and `control_runs`.

2. **The initial full Compose attempt also encountered a transient/host port collision on port `3001`.**
   - The port became available after Docker Desktop and prior containers reached a stable state.
   - This was not the primary code defect; a real environment upload/start did not reproduce that collision after the stack was healthy.

3. **Environment failure propagation needed tightening**
   - Exited or unhealthy containers now map to `failed`, with the reason and tail logs.
   - Partial cleanup now removes scoped containers, networks, and volumes.
   - Backend status reconciliation now preserves failed reasons and container-lifecycle errors.

### Real Docker verification

The following was verified through the running application:

- Backend health: `200 OK`
- Frontend: `200 OK`
- Research engine: `200 OK`
- Authentication: signup/login succeeded
- Upload: `sample-microservices.zip` uploaded successfully
- Start: environment reached `running`
- Containers: `db` and `web` both reached Docker `running`
- Logs: logs were retrievable for both containers
- Stop: stop request returned `stopped`
- Cleanup: sample containers and scoped project network/volumes were removed
- Invalid ZIP: no-Compose archive returned a persisted `failed` environment with the exact Compose-file error

### Database verification after migration

The following tables now exist and are accessible:

- `research_experiments`: 0 rows before a new experiment
- `research_batches`: 0 rows before a new batch
- `control_runs`: 0 rows before a new control run

Therefore the source and database schema are now reproducible, but previously reported 585 historical trial rows were not restored. They remain a report claim, not locally verified evidence.

