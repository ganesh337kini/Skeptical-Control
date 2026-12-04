"""Bounded, reversible fault injection for uploaded Docker environments.

Uses Docker primitives (pause, CPU throttling, network disconnect) because
Toxiproxy only intercepts traffic explicitly routed through it — uploaded
services call each other directly on their compose network.
"""
import asyncio
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.services.orchestrator import DockerOrchestrator
from src.services.inventory import ServiceInventory


class FaultInjectionError(RuntimeError):
    pass


# fault_type -> mechanism description shown to the operator
FAULT_MECHANISMS = {
    "timeout": "docker pause (container frozen; requests time out)",
    "latency": "docker update --cpus (CPU throttling approximates added latency under load)",
    "reset_peer": "docker network disconnect/connect (breaks all connectivity for the duration)",
    "bandwidth": "docker update --cpus (hard CPU throttle as bandwidth/throughput pressure approximation)",
}


class DockerFaultController:
    def __init__(self, orchestrator: DockerOrchestrator, inventory: ServiceInventory):
        self.orchestrator = orchestrator
        self.inventory = inventory
        self._active: Dict[str, Dict[str, Any]] = {}  # fault_id -> record
        self._restore_tasks: Dict[str, asyncio.Task] = {}
        self._state_path = Path(orchestrator.workspace_dir) / '.docker_faults.json'
        self._load_and_restore_orphans()

    # ------------------------------------------------------------------
    # Persistence / orphan reconciliation
    # ------------------------------------------------------------------

    def _persist(self) -> None:
        try:
            self._state_path.write_text(json.dumps(list(self._active.values()), indent=2))
        except Exception:
            pass

    def _load_and_restore_orphans(self) -> None:
        """Fault records survive engine restarts; docker-side effects do not
        get auto-cleaned unless we restore them here."""
        try:
            records = json.loads(self._state_path.read_text()) if self._state_path.exists() else []
        except Exception:
            return
        for record in records:
            if record.get("status") != "active":
                continue
            self._active[record["id"]] = record
            errors = self._restore_docker_state(record)
            record["status"] = "cleaned" if not errors else "cleanup_failed"
            record["cleaned_at"] = datetime.now(timezone.utc).isoformat()
            if errors:
                record["cleanup_error"] = "; ".join(errors)
        self._persist()

    # ------------------------------------------------------------------
    # Resolution
    # ------------------------------------------------------------------

    def _compose_project(self, project_id: str) -> str:
        inv = self.inventory.get_inventory(project_id, include_stats=False)
        env = inv.get("environment") or {}
        if not env.get("compose_project"):
            raise FaultInjectionError("No environment found for this project")
        return env["compose_project"]

    def _service_container(self, project_id: str, service: str) -> Dict[str, Any]:
        inv = self.inventory.get_inventory(project_id, include_stats=False)
        for svc in inv["services"]:
            if svc["name"] == service and svc.get("container"):
                return svc["container"]
        raise FaultInjectionError(f"Service '{service}' has no running container")

    def _isolated_network(self, project_id: str, compose_project: str) -> str:
        # The orchestrator names the managed network f"{compose_project}-isolated"
        return f"{compose_project}-isolated"

    def _docker(self, args, timeout=30) -> subprocess.CompletedProcess:
        return subprocess.run(["docker"] + args, capture_output=True, text=True, timeout=timeout)

    def _original_cpus(self, container_id: str) -> str:
        try:
            result = self._docker(["inspect", "-f", "{{.HostConfig.NanoCpus}}", container_id])
            nano = result.stdout.strip()
            if nano and nano != "0":
                return str(max(0.01, int(nano) / 1e9))
        except Exception:
            pass
        return "2"

    # ------------------------------------------------------------------
    # Apply / remove
    # ------------------------------------------------------------------

    async def apply(self, project_id: str, target_service: str, fault_type: str,
                    intensity: int, duration_seconds: int) -> Dict[str, Any]:
        if fault_type not in FAULT_MECHANISMS:
            raise FaultInjectionError(f"Unsupported fault type '{fault_type}'")
        if duration_seconds <= 0 or duration_seconds > 3600:
            raise FaultInjectionError("duration_seconds must be between 1 and 3600")

        compose_project = self._compose_project(project_id)
        container = self._service_container(project_id, target_service)
        cid = container["id"]
        started = datetime.now(timezone.utc)

        original_cpus = None
        if fault_type == "timeout":
            result = self._docker(["pause", cid])
            mechanism = "pause"
        elif fault_type in ("latency", "bandwidth"):
            # Capture the pre-fault CPU limit BEFORE throttling — inspecting
            # after `docker update` would return the throttled value.
            original_cpus = self._original_cpus(cid)
            # intensity (ms) → CPU quota. latency: mild throttle; bandwidth: hard.
            cpus = "0.1" if fault_type == "bandwidth" else str(
                max(0.1, min(2.0, 2.0 - min(intensity, 1900) / 1000.0))
            )
            result = self._docker(["update", "--cpus", cpus, cid])
            mechanism = f"cpus={cpus}"
        elif fault_type == "reset_peer":
            net = self._isolated_network(project_id, compose_project)
            result = self._docker(["network", "disconnect", net, cid])
            mechanism = f"disconnect:{net}"
        else:  # pragma: no cover
            raise FaultInjectionError(fault_type)

        if result.returncode != 0:
            raise FaultInjectionError(
                f"Failed to apply {fault_type} to '{target_service}': "
                f"{(result.stderr or result.stdout).strip()[:300]}"
            )

        import uuid
        fault_id = f"df-{uuid.uuid4().hex[:10]}"
        record = {
            "id": fault_id,
            "project_id": project_id,
            "compose_project": compose_project,
            "target_service": target_service,
            "container_id": cid,
            "container_name": container.get("name"),
            "fault_type": fault_type,
            "mechanism": FAULT_MECHANISMS[fault_type],
            "applied_mechanism": mechanism,
            "original_cpus": original_cpus,
            "intensity": intensity,
            "duration_seconds": duration_seconds,
            "status": "active",
            "start_time": started.isoformat(),
            "end_time": (started.timestamp() + duration_seconds),
            "ground_truth": "injected",
        }
        self._active[fault_id] = record
        self._persist()

        async def auto_cleanup():
            await asyncio.sleep(duration_seconds)
            try:
                await self.remove(project_id, fault_id)
            except Exception:
                pass

        self._restore_tasks[fault_id] = asyncio.create_task(auto_cleanup())
        return record

    def _restore_docker_state(self, record: Dict[str, Any]) -> List[str]:
        """Reverse the docker-side effect of a fault record. Returns errors."""
        cid = record["container_id"]
        ft = record["fault_type"]
        errors = []

        if ft == "timeout":
            r = self._docker(["unpause", cid])
            if r.returncode != 0:
                errors.append(r.stderr.strip()[:200])
        elif ft in ("latency", "bandwidth"):
            orig = record.get("original_cpus") or self._original_cpus(cid)
            r = self._docker(["update", "--cpus", orig, cid])
            if r.returncode != 0:
                errors.append(r.stderr.strip()[:200])
        elif ft == "reset_peer":
            net = self._isolated_network(record["project_id"], record["compose_project"])
            # Reconnect with the compose DNS aliases restored — a plain
            # `network connect` leaves Aliases empty and service names
            # stop resolving.
            aliases = [a for a in (record.get("target_service"), record.get("container_name")) if a]
            connect_args = ["network", "connect"]
            for alias in aliases:
                connect_args += ["--alias", alias]
            connect_args += [net, cid]
            r = self._docker(connect_args)
            if r.returncode != 0 and "already exists" not in (r.stderr or ""):
                errors.append(r.stderr.strip()[:200])
        return errors

    async def remove(self, project_id: str, fault_id: str) -> Dict[str, Any]:
        record = self._active.get(fault_id)
        if not record:
            raise FaultInjectionError(f"Unknown or already-cleaned fault '{fault_id}'")
        errors = self._restore_docker_state(record)

        task = self._restore_tasks.pop(fault_id, None)
        if task:
            task.cancel()
        record["status"] = "cleaned" if not errors else "cleanup_failed"
        record["cleaned_at"] = datetime.now(timezone.utc).isoformat()
        self._persist()
        if errors:
            record["cleanup_error"] = "; ".join(errors)
            raise FaultInjectionError("Cleanup failed: " + "; ".join(errors))
        return record

    def list_active(self, project_id: Optional[str] = None) -> list:
        return [
            f for f in self._active.values()
            if project_id is None or f["project_id"] == project_id
        ]
