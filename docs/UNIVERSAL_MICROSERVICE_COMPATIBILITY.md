# Universal Microservice Compatibility Framework

How Skeptical Control handles arbitrary uploaded microservice projects.

## Pipeline

```
upload ZIP → extract (inspector) → compose discovery + sanitization
  → isolated network + compose up (orchestrator)
  → service inventory (declared ∪ live docker state)
  → topology / telemetry probes / faults / RCA — all keyed by
    discovered service identity, never hardcoded names
```

## Components

| Component | File | Role |
|---|---|---|
| Inspector | `src/services/inspector.py` | ZIP extraction, recursive compose discovery, service-type hints |
| Orchestrator | `src/services/orchestrator.py` | compose sanitization (security policy), resource limits, isolated `internal` network, health-gated startup, registry, scoped cleanup, time-limit enforcement |
| Inventory | `src/services/inventory.py` | authoritative service registry: declared + live merge, dependencies, stats |
| Telemetry | `src/services/telemetry.py` | real HTTP probes by unique container name; latency/error/availability series |
| Faults | `src/services/docker_faults.py` | bounded reversible docker-level faults with persisted audit + orphan reconciliation |
| RCA | `src/services/rca.py` | evidence-weighted hypothesis ranking over discovered services |
| Control | `src/services/control/` | Phase 3 Beta-Bernoulli/UCB/bounded-mitigation — unchanged, consumes real telemetry |
| Phase 4 | `src/services/phase4/` | experiment engine — unchanged |

## Key invariants

1. **One registry** — `ServiceInventory` is the single source of service
   identity for topology, monitoring, faults, RCA and health pages.
2. **Unique addressing** — probes and faults address containers by ID or
   globally-unique container name, never bare compose service names
   (they collide across co-running projects).
3. **Honest absence** — missing telemetry, missing healthchecks, missing
   dependencies and failed probes are reported as such, never as zeros or
   fabricated success.
4. **Isolation** — uploaded code runs only on a per-project `internal`
   network with resource limits; the engine joins it read-only for probes.
5. **Reversibility** — every fault records original state and restores it;
   records persist across engine restarts.

## Compatibility coverage

`src/__tests__/test_compatibility.py` generates fixtures for 12 shapes:
single/three/15/25 services, dependency cycles, shared dependencies,
database+cache, missing healthchecks, unhealthy/slow-starting services,
invalid dependency refs, and no-telemetry apps — verifying discovery,
dependency extraction, inventory merge, probe targeting, fault validation
and RCA behavior. See `SUPPORTED_APPLICATIONS.md` for the support matrix
and `TROUBLESHOOTING.md` for failure diagnostics.
