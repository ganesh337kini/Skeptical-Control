# Isolated Control Testbed

This directory contains the real application used by the Phase 3 skeptical control
engine. It is deliberately separate from Prometheus, Grafana and the dashboard:
mitigations are enforced by the application that serves traffic.

## Services

| Service | Role | Exposed |
| --- | --- | --- |
| `gateway` | Entry point, critical/low-priority request handling, retries, traffic shedding, concurrency admission | Host `localhost:18080` (compose file only) |
| `backend` | Downstream work service, capacity/fault behaviour, its own mitigation controls | Internal Docker network only |

## Control API

All control endpoints are available on `/__control/*` and are disabled unless
`ENVIRONMENT_MODE=isolated`. If `CONTROL_TOKEN` is set, the `x-control-token`
header is required.

- `GET /__control/config` — current config, defaults, revision, applied time.
- `PUT /__control/config` — validate and apply a complete config. Returns the
  previous and applied configs; the caller must still read back.
- `POST /__control/reset` — restore defaults (config and fault).
- `GET|POST /__control/fault` — inspect/inject real latency, error, capacity or
  unavailable faults.
- `POST /__control/fault/reset` — clear the fault.
- `GET /__control/metrics` — counters, resources, in-flight/queue state and
  latency percentiles.
- `GET /__control/history` — config/fault application audit trail.

## What is enforced

- **Traffic shedding:** a bounded percentage of low-priority requests are
  rejected with HTTP 429. Critical requests are never shed while
  `preserve_critical=true`. Shedding expires automatically at `expires_at`.
- **Retry control:** gateway retry count, backoff and jitter are applied to real
  downstream retries. Retries are counted and exposed as
  `counters.retried_total`.
- **Concurrency control:** in-flight requests are bounded, excess requests wait
  in a bounded queue and time out with HTTP 503. A configurable reserve protects
  critical traffic.

## Quick start

```bash
docker compose -f infrastructure/docker-compose.control-testbed.yml up -d --build
curl http://localhost:18080/health
curl http://localhost:18080/__control/metrics
```

The research engine can target this host with `CONTROL_TESTBED_URL=http://localhost:18080`
or the Compose service name `http://control-testbed-gateway:8080`.
