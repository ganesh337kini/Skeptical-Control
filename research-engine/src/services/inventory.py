"""Authoritative service inventory for uploaded projects.

Merges the parsed Docker Compose definition (declared architecture) with
live Docker container state (observed runtime) for a project workspace.
"""
import json
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from src.services.orchestrator import DockerOrchestrator, find_compose_files
from src.services.inspector import ProjectInspector


def _parse_ports(ports: Any) -> List[Dict[str, Any]]:
    out = []
    if isinstance(ports, str):
        ports = [ports]
    for p in ports or []:
        if isinstance(p, dict):
            out.append({"published": p.get("published"), "target": p.get("target")})
        elif isinstance(p, str):
            parts = p.split(":")
            out.append({
                "published": parts[0] if len(parts) >= 2 else None,
                "target": parts[-1] if parts else p,
            })
    return out


def _depends_on_map(depends_on: Any) -> List[str]:
    if isinstance(depends_on, dict):
        return list(depends_on.keys())
    if isinstance(depends_on, str):
        return [depends_on]
    if isinstance(depends_on, list):
        return [d if isinstance(d, str) else list(d.keys())[0] for d in depends_on]
    return []


def _env_port(environment: Any) -> Optional[int]:
    """Best-effort service port from environment variables."""
    env = environment or {}
    if isinstance(env, list):
        env = dict(item.split("=", 1) for item in env if "=" in item)
    for key in ("PORT", "SERVICE_PORT", "APP_PORT"):
        val = env.get(key)
        if val and str(val).isdigit():
            return int(val)
    return None


class ServiceInventory:
    def __init__(self, workspace_dir: Path, orchestrator: DockerOrchestrator):
        self.workspace_dir = Path(workspace_dir)
        self.orchestrator = orchestrator
        self.inspector = ProjectInspector(
            Path(os.getenv("UPLOAD_DIR", "/app/uploads")), self.workspace_dir
        )

    # ------------------------------------------------------------------
    # Compose-level discovery
    # ------------------------------------------------------------------

    def _compose_path(self, project_id: str) -> Optional[Path]:
        workspace = self.workspace_dir / project_id
        if not workspace.exists():
            return None
        matches = find_compose_files(workspace)
        # Ignore orchestrator-generated files (dot-prefixed)
        matches = [m for m in matches if not m.name.startswith('.')]
        return matches[0] if matches else None

    def _declared_services(self, project_id: str) -> tuple[List[Dict[str, Any]], List[Dict[str, str]]]:
        compose_path = self._compose_path(project_id)
        if not compose_path:
            return [], []
        try:
            data = yaml.safe_load(compose_path.read_text()) or {}
        except Exception:
            return [], []
        services = data.get("services") or {}
        names = set(services.keys())

        declared = []
        dependencies: List[Dict[str, str]] = []
        for name, cfg in services.items():
            if not isinstance(cfg, dict):
                cfg = {}
            env = cfg.get("environment") or {}
            if isinstance(env, list):
                env = dict(i.split("=", 1) for i in env if "=" in i)

            ports = _parse_ports(cfg.get("ports"))
            expose = cfg.get("expose") or []
            if isinstance(expose, (int, str)):
                expose = [expose]
            port = _env_port(env) or (
                int(ports[0]["target"]) if ports and str(ports[0].get("target", "")).isdigit() else None
            ) or (int(expose[0]) if expose and str(expose[0]).isdigit() else None)

            svc = {
                "name": name,
                "service_type": self.inspector._determine_service_type(cfg),
                "image": cfg.get("image"),
                "has_build": bool(cfg.get("build")),
                "container_name": cfg.get("container_name"),
                "port": port,
                "ports": ports,
                "expose": [str(e) for e in expose],
                "environment": {k: str(v) for k, v in env.items()} if isinstance(env, dict) else {},
                "networks_declared": (
                    list(cfg.get("networks").keys()) if isinstance(cfg.get("networks"), dict)
                    else list(cfg.get("networks") or [])
                ),
                "healthcheck_declared": bool(cfg.get("healthcheck")),
                "declared_dependencies": _depends_on_map(cfg.get("depends_on")),
            }
            declared.append(svc)

            for dep in svc["declared_dependencies"]:
                if dep in names:
                    dependencies.append({"from": name, "to": dep, "type": "depends_on"})

            # Environment-variable URL references to sibling services are
            # declared wiring, distinct from observed runtime traffic.
            for key, val in (svc["environment"] or {}).items():
                if not (key.endswith("_URL") or key.endswith("_HOST") or key.endswith("_URI")):
                    continue
                for other in names:
                    if other != name and other in str(val):
                        dependencies.append({"from": name, "to": other, "type": "env_reference"})
        return declared, dependencies

    # ------------------------------------------------------------------
    # Live container merge
    # ------------------------------------------------------------------

    def _live_environment(self, project_id: str) -> Optional[str]:
        """Return the compose project name for this project's running env."""
        ws = str(self.workspace_dir / project_id)
        for project, info in self.orchestrator._registry.items():
            if info.get("workspace_path") == ws:
                return project
        return None

    def _docker_stats(self) -> Dict[str, Dict[str, str]]:
        """container name -> {cpu, memory} via `docker stats --no-stream`."""
        try:
            result = subprocess.run(
                ["docker", "stats", "--no-stream", "--format", "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}"],
                capture_output=True, text=True, timeout=20,
            )
            stats = {}
            for line in result.stdout.splitlines():
                parts = line.split("|")
                if len(parts) >= 3:
                    stats[parts[0]] = {"cpu_percent": parts[1].strip(), "memory": parts[2].strip()}
            return stats
        except Exception:
            return {}

    def _live_containers(self, compose_project: str) -> Dict[str, Dict[str, Any]]:
        """compose service name -> live container state."""
        out: Dict[str, Dict[str, Any]] = {}
        for info in self.orchestrator._project_containers(compose_project):
            svc = info.get("service") or ""
            if svc:
                out[svc] = info
        return out

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get_inventory(self, project_id: str, include_stats: bool = True) -> Dict[str, Any]:
        declared, dependencies = self._declared_services(project_id)
        compose_project = self._live_environment(project_id)
        live = self._live_containers(compose_project) if compose_project else {}
        stats = self._docker_stats() if include_stats else {}

        services = []
        for svc in declared:
            entry = dict(svc)
            container = live.get(svc["name"])
            if container:
                entry["container"] = {
                    "id": container["id"],
                    "name": container["name"],
                    "status": container["state"],
                    "health": container.get("health"),
                    "has_healthcheck": container.get("has_healthcheck", False),
                    "started_at": container.get("started_at"),
                }
                st = stats.get(container["name"]) or stats.get(container["id"][:12])
                if st:
                    entry["stats"] = st
                entry["running"] = container["state"] == "running"
            else:
                entry["container"] = None
                entry["running"] = False
            services.append(entry)

        # Containers present in Docker but missing from compose (shouldn't
        # happen, but report rather than hide them).
        declared_names = {s["name"] for s in declared}
        for svc_name, container in live.items():
            if svc_name not in declared_names:
                services.append({
                    "name": svc_name,
                    "service_type": "application",
                    "running": container["state"] == "running",
                    "container": {
                        "id": container["id"], "name": container["name"],
                        "status": container["state"], "health": container.get("health"),
                    },
                    "undeclared": True,
                })

        return {
            "project_id": project_id,
            "environment": {
                "compose_project": compose_project,
                "running": compose_project is not None,
            },
            "service_count": len(services),
            "services": services,
            "dependencies": dependencies,
            "dependency_note": (
                "Edges marked depends_on come from compose depends_on declarations; "
                "env_reference edges come from *_URL/*_HOST environment variables. "
                "Neither represents observed runtime traffic."
            ),
        }
