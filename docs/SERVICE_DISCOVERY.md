# Service Discovery

The authoritative registry is `ServiceInventory`
(`research-engine/src/services/inventory.py`), exposed at
`GET /api/projects/{id}/services` (via the `/api/research` backend proxy).

## Sources merged

1. **Compose definition** — found by recursive search
   (`docker-compose.yml/.yaml`, `compose.yml/.yaml`, depth ≤ 5, dot-prefixed
   orchestrator-generated files ignored). Per service: name, image/build,
   `container_name`, ports (`ports`/`expose`/`PORT`-style env),
   `depends_on` (map, list and short-string forms), `*_URL`/`*_HOST`/`*_URI`
   env references, declared networks, healthcheck presence.
2. **Live Docker state** — containers labelled
   `com.docker.compose.project=<compose_project>` for the project's running
   environment: container id/name, state, health, started_at, plus
   `docker stats --no-stream` CPU/memory.
3. **Undeclared containers** — containers present in Docker but absent from
   compose are appended with `undeclared: true` rather than hidden.

## Dependency semantics

- `depends_on` edges = **declared** compose dependencies (validated against
  declared service names; dangling references are dropped).
- `env_reference` edges = sibling service names found in `*_URL`/`*_HOST`/
  `*_URI` environment variables — declared wiring, not observed traffic.
- Neither edge type claims observed runtime communication.

## Service types

`proxy` (nginx/apache/caddy), `database` (postgres/mysql/mongodb/sqlite),
`cache` (redis), `message_queue` (rabbitmq/kafka), else `application`.
Detection is image-name based; `build:`-only services default to
`application`.

## Probe addressing (important)

Compose service names are unique only **per project network**. The research
engine is attached to every running project's isolated network
simultaneously, so bare names (e.g. `auth-service`) resolve to an arbitrary
project's container. Telemetry therefore probes by **container name**
(`skeptical-<project>-<service>-1`), which is globally unique, and skips
services with no container rather than risking cross-project telemetry.

## Registry fields per service

`name`, `service_type`, `image`, `has_build`, `port`, `ports`, `expose`,
`environment`, `networks_declared`, `healthcheck_declared`,
`declared_dependencies`, `running`, `container{id,name,status,health,
has_healthcheck,started_at}`, `stats{cpu_percent,memory}`.
