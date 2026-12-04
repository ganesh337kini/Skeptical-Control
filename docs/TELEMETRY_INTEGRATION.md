# Telemetry Integration

`ProjectTelemetryCollector`
(`research-engine/src/services/telemetry.py`) collects **real** measurements
for uploaded projects. There is no synthetic data path.

## What is collected

Per service, concurrent HTTP probes every ~1 s for the requested window
(default 20 s, UI allows 5–60 s):

- `GET http://<container-name>:<port>/health`, falling back to `/` on 404.
- Per sample: `service`, `timestamp`, `latency_ms`, `status_code`,
  `success`, `error` (exception type on failure).

Aggregated summary: `total_requests`, `request_rate_rps`, `error_rate`,
`avg/p95/p99_latency_ms`, `availability`, and the same per-service in
`by_service`. `series` is downsampled to ~120 points.

Resource metrics (CPU%, memory) come from `docker stats` via the inventory
(`GET /services?include_stats=true`) and are passed to RCA as display
context — they are **not** scored, because the probe workload is too light
for CPU% to be diagnostic.

## Endpoint

`GET /api/research/projects/{id}/telemetry?duration=N` → backend proxy →
research engine `GET /api/projects/{id}/telemetry`.

Errors: `TelemetryUnavailable` ("No running environment", "No probeable
services") surfaces as an HTTP error shown in the UI — never zeros.

## Coverage and limitations

- Only services with a **running container and a discovered port** are
  probed. Services without ports (workers, batch jobs) produce no request
  metrics — they appear as `telemetry_status: missing` in RCA.
- Probe traffic is lightweight health checking, not a realistic workload.
  CPU-throttle faults may produce no observable latency/error change —
  this is reported honestly (`anomaly_detected: false`) rather than
  fabricated.
- No Prometheus/OTel scraping is wired for uploaded projects; apps that
  expose `/metrics` are not yet consumed. `logs`/`traces` fields exist in
  the RCA contract for future instrumentation.
- Error classification is transport-level (connect error, timeout, HTTP
  status). A downstream failure propagated through a service's `/health`
  endpoint is attributed to that service's observed response — RCA does
  not claim it as an independent root cause without corroborating evidence.
