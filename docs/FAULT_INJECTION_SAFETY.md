# Fault Injection Safety

`DockerFaultController`
(`research-engine/src/services/docker_faults.py`) applies bounded,
reversible faults to containers of a specific uploaded project.

## Mechanisms

| fault_type | Mechanism | Restore |
|---|---|---|
| `timeout` | `docker pause <cid>` | `docker unpause` |
| `latency` | `docker update --cpus <computed>` (original NanoCpus captured **before** throttling) | restore original cpus |
| `bandwidth` | hard `--cpus 0.1` throttle | restore original cpus |
| `reset_peer` | `docker network disconnect <project>-isolated <cid>` | reconnect **with compose DNS aliases restored** |

`latency`/`bandwidth` are CPU-throttle approximations — labeled as such in
the UI; they are not true network shaping.

## Safety properties

- Target resolved from the service inventory to a **container ID** — never
  a bare service name (avoids cross-project ambiguity).
- Duration enforced 1–3600 s with an auto-cleanup task; manual cleanup via
  `POST /api/projects/{id}/faults/{fid}/cleanup`.
- Full audit record per fault: id, project, compose project, container,
  mechanism, original cpus, intensity, start/end, status, cleanup errors.
- Fault records persist to `.docker_faults.json`; on engine restart,
  still-active records are reconciled (unpause / restore cpus / reconnect)
  so docker-side effects cannot be orphaned.
- Scope: faults touch only containers of the target project's compose
  project on its own `-isolated` network. Other projects and host
  resources are unaffected.
- Environment stop (`compose down`) removes all containers regardless.

## Known limits

- Memory-pressure faults are not implemented (no safe cgroup memory
  throttle primitive via CLI); `bandwidth` is CPU-based approximation.
- Overlapping faults on the same container: cleanup restores the cpus
  captured at *that* fault's apply time — avoid stacking latency faults on
  one service.
- A fault applied in the narrow window between docker mutation and state
  persistence could orphan on crash (mitigated by startup reconciliation).
