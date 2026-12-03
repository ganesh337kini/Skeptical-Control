# Final System Architecture

## Components

- React/Vite frontend
- Express/TypeScript backend
- FastAPI/Python research engine
- PostgreSQL persistence
- Docker Compose orchestration
- Prometheus, Grafana, Toxiproxy, Locust, and OpenTelemetry infrastructure
- Isolated Node.js control testbed for Skeptical Control experiments

## Request flow

1. Frontend authenticates and calls the backend.
2. Backend validates ownership and persists lifecycle state.
3. Research engine extracts/inspects uploaded archives.
4. Docker Compose is run with managed isolated network and resource limits.
5. The engine waits for containers and health state.
6. Backend persists `running`, `failed`, `degraded`, or `stopped` status.
7. Frontend polls status and container/log endpoints.

## Isolation model

Each uploaded project receives a generated Compose project name and label. Cleanup uses those labels and does not intentionally remove resources from another project. Uploaded compose files cannot mount host paths or the Docker socket and cannot enable privileged or host network modes.
