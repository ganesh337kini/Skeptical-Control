# Supported Applications

What Skeptical Control automatically supports for uploaded ZIP projects.

## Automatically supported

- **Any Docker Compose project** — `docker-compose.yml/.yaml` or
  `compose.yml/.yaml` anywhere inside the archive (nested top-level
  folders are discovered recursively).
- **Any number of services** — verified by generated fixtures from 1 to
  25 services (`src/__tests__/test_compatibility.py`).
- **Topology shapes** — chains, rings, meshes, diamonds/shared
  dependencies, dependency cycles (reported, not resolved), multi-level
  upstream/downstream dependencies.
- **Infrastructure services** — images matching postgres/mysql/mongodb/
  sqlite → `database`; redis → `cache`; nginx/apache/caddy → `proxy`;
  rabbitmq/kafka → `message_queue`.
- **Health checks** — compose `healthcheck` blocks are detected; docker
  health status is merged into the inventory. Services without health
  checks are reported honestly (`has_healthcheck: false`).
- **Ports** — `ports` (short and long syntax), `expose`, and
  `PORT`/`SERVICE_PORT`/`APP_PORT` environment variables.
- **Dependencies** — `depends_on` in map/list/string form; `*_URL`,
  `*_HOST`, `*_URI` env vars referencing sibling services.
- **Fault injection & telemetry** — any service with a running container
  and a port, addressed by unique container name.

## Requires application-specific work

- **Realistic workload generation** — only `/health` (then `/`) probes
  exist. Apps needing authenticated or stateful endpoints need a
  workload-profile configuration (planned interface: endpoint, method,
  payload, rate, concurrency, headers).
- **Application metrics** — Prometheus `/metrics`, OTel traces, structured
  logs are not scraped yet. The RCA contract accepts `logs`/`traces` but
  nothing populates them for uploaded projects.
- **Non-HTTP services** — gRPC, TCP-only, or message-queue workers without
  HTTP ports produce no request telemetry (Docker resource stats still
  available).
- **Build-less repos without compose** — correctly rejected with
  "No supported Docker Compose file found".

## Explicitly unsupported / restricted

- Privileged containers, `network_mode: host|none`, host PID/IPC,
  dangerous capabilities, docker.sock mounts, absolute/`..` host volume
  mounts — rejected at compose sanitization.
- Published-port ingress and runtime egress — blocked by the `internal`
  isolated network (documented policy).
