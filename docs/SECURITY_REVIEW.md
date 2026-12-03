# Phase 5 Security Review

## Scope

Review of ZIP extraction, Docker Compose startup, container isolation, environment cleanup, JWT authorization, project ownership, and failure/error handling.

## Findings and fixes

- Project ownership remains enforced by the backend before start, status, stop, and logs.
- Docker Compose startup is scoped by the generated project label.
- Cleanup stops/removes only containers discovered by the environment project label and removes matching networks and volumes.
- Uploaded compose files are rejected when privileged mode, host networking/PID/IPC, dangerous capabilities, device mappings, Docker socket mounts, absolute host paths, escaping bind mounts, or escaping build contexts are detected.
- ZIP extraction rejects absolute paths and `..` path components and enforces upload/extracted size limits.
- The uploaded containers do not receive the research-engine Docker socket.
- Resource limits continue to apply CPU, memory, and environment time limits.

## Remaining security work

- Image allowlisting/scanning is not implemented.
- Explicit egress filtering is not implemented.
- API rate limiting is not implemented.
- Docker socket access by the research engine remains a host-trust boundary.
- Production secret defaults must be replaced before deployment.
