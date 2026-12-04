# Troubleshooting

## Environment shows "Failed" on Start

The Environment card shows `last_error` from the backend. Common causes:

- **"No supported Docker Compose file found"** — the ZIP has no
  `docker-compose.yml`/`compose.yml` (any depth). Add one or upload a
  Docker-ready archive.
- **Compose security rejection** — privileged mode, host networking,
  docker.sock mounts, etc. Remove them; isolation is intentional.
- **Build failure** — the compose `build:` context must contain a
  Dockerfile; check `docker compose` output captured in logs.
- **Startup timeout / unhealthy** — a service's healthcheck never passed
  within the startup window. Check per-service container logs in the
  Container Status panel or `docker logs <container>`.

## Containers show 0

- Engine↔daemon: the research-engine container needs `/var/run/docker.sock`
  (already mounted) and the `docker`/`docker compose` CLI.
- Stale `running` rows reconcile to `stopped` on the next status poll.

## Monitoring shows errors for some services only

Fixed root cause (kept for reference): compose service names collide
across simultaneously-running projects on the engine's Docker DNS. Probes
now use unique container names. If errors persist for a *single* project,
check that the service actually listens on the discovered port
(`docker exec <engine> wget -qO- http://<container-name>:<port>/health`).

## Telemetry shows "Insufficient telemetry" / missing services

- Service has no exposed port → cannot be HTTP-probed (workers, queues).
- Service container not running → no safe probe target; check environment
  status and container health first.
- Environment not running → start it; telemetry requires the isolated
  network attachment which happens at start.

## Fault injection fails

- "Service has no running container" — start the environment or pick a
  running service from the dropdown.
- "No environment found" — the project was never started in this engine
  process; restart clears in-memory fault records but persisted records
  are reconciled on boot.

## RCA shows all-zero scores

That is an honest result when no symptom crosses evidence thresholds —
see `RCA_EVIDENCE_MODEL.md`. Use **Record healthy baseline** before
injecting a fault, then run RCA during the fault window for comparative
evidence. CPU-throttle "latency" faults on trivial `/health` endpoints
may legitimately produce no observable change.

## Docker SDK errors (`http+docker`)

The research-engine image pins incompatible `docker`/`urllib3` versions;
all orchestration uses the Docker **CLI**. Do not reintroduce `docker.from_env()`.
