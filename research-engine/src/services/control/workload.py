import math
import random
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx
from pydantic import BaseModel, Field

from src.services.control.models import ExperimentMetrics
from src.services.control.testbed_client import ControlTestbedClient, TestbedError


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class WorkloadSettings(BaseModel):
    """Repeatable offered workload for a real pre/post comparison."""

    target_rps: float = Field(default=30.0, ge=1.0, le=500.0)
    duration_seconds: float = Field(default=8.0, ge=2.0, le=120.0)
    concurrency: int = Field(default=20, ge=1, le=200)
    critical_fraction: float = Field(default=0.25, ge=0.0, le=1.0)
    request_timeout_seconds: float = Field(default=3.0, ge=0.5, le=30.0)
    endpoint: str = Field(default="/api/checkout")
    profile: str = Field(default="steady")
    seed: int = Field(default=42, ge=0)

    def total_requests(self) -> int:
        return max(1, int(round(self.target_rps * self.duration_seconds)))


def _percentile(values: List[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, math.ceil((p / 100.0) * len(ordered)) - 1))
    return round(ordered[index], 2)


def _counter_delta(after: Dict[str, Any], before: Dict[str, Any], key: str) -> int:
    return int(after.get(key, 0)) - int(before.get(key, 0))


def _delta_counters(after: Dict[str, Any], before: Dict[str, Any]) -> Dict[str, int]:
    keys = set(before) | set(after)
    return {key: _counter_delta(after, before, key) for key in sorted(keys)}


class HttpWorkloadRunner:
    """Issues a fixed, repeatable critical/low-priority workload against the testbed gateway.

    The runner never invents metrics: every rate below is computed from real HTTP outcomes and
    from counters exported by the testbed application itself.
    """

    def __init__(self, client: ControlTestbedClient):
        self.client = client

    def _request_once(
        self,
        http: httpx.Client,
        priority: str,
        endpoint: str,
        started_wall: float,
        sequence: int,
    ) -> Dict[str, Any]:
        started = time.monotonic()
        status = 0
        error: Optional[str] = None
        try:
            response = http.get(
                endpoint,
                headers={
                    "x-priority": priority,
                    "x-request-id": f"phase3-{sequence}",
                },
            )
            status = response.status_code
        except httpx.HTTPError as exc:
            error = type(exc).__name__
        completed = time.monotonic()
        return {
            "priority": priority,
            "status": status,
            "latency_ms": (completed - started) * 1000.0,
            "started_offset_seconds": started - started_wall,
            "completed_offset_seconds": completed - started_wall,
            "error": error,
        }

    def _failure_logs(self, service: str, status_counts: Dict[str, int]) -> List[Dict[str, Any]]:
        logs: List[Dict[str, Any]] = []
        for status_key, count in sorted(status_counts.items()):
            if status_key.startswith("200") or count <= 0:
                continue
            if status_key.startswith("429"):
                message = f"{count} low-priority requests were shed by traffic control (HTTP 429)"
            elif status_key.startswith("503"):
                message = f"{count} requests were rejected by concurrency admission (HTTP 503)"
            elif status_key.startswith("500"):
                message = f"{count} requests failed with a downstream injected error (HTTP 500)"
            elif status_key.startswith("502") or status_key.startswith("504"):
                message = f"{count} requests failed because the downstream timed out or was unavailable"
            else:
                message = f"{count} requests failed with status {status_key}"
            logs.append({"service": service, "level": "error", "message": message})
        return logs

    def run(self, phase: str = "pre") -> Dict[str, Any]:
        settings: WorkloadSettings = self.settings
        gateway = self.client.get_metrics("gateway")
        backend = self.client.get_metrics("backend")
        started_at = utcnow()
        wall_start = time.monotonic()

        rng = random.Random(settings.seed)
        priorities = [
            "critical" if rng.random() < settings.critical_fraction else "low"
            for _ in range(settings.total_requests())
        ]

        results: List[Dict[str, Any]] = []
        interval = 1.0 / settings.target_rps
        limits = httpx.Limits(
            max_connections=max(10, settings.concurrency + 10),
            max_keepalive_connections=max(10, settings.concurrency + 10),
        )
        with httpx.Client(
            base_url=self.client.gateway_url,
            timeout=httpx.Timeout(settings.request_timeout_seconds, connect=2.0),
            limits=limits,
            trust_env=False,
        ) as http:
            with ThreadPoolExecutor(max_workers=settings.concurrency) as pool:
                futures = []
                for index, priority in enumerate(priorities):
                    scheduled = wall_start + index * interval
                    delay = scheduled - time.monotonic()
                    if delay > 0:
                        time.sleep(delay)
                    futures.append(
                        pool.submit(
                            self._request_once,
                            http,
                            priority,
                            settings.endpoint,
                            wall_start,
                            index,
                        )
                    )
                for future in as_completed(futures):
                    results.append(future.result())

        wall_end = time.monotonic()
        gateway_after = self.client.get_metrics("gateway")
        backend_after = self.client.get_metrics("backend")
        completed_at = utcnow()

        results.sort(key=lambda item: item["started_offset_seconds"])
        total = len(results)
        successes = [r for r in results if 200 <= r["status"] < 400]
        critical = [r for r in results if r["priority"] == "critical"]
        critical_success = [r for r in critical if 200 <= r["status"] < 400]
        shed = [r for r in results if r["status"] == 429]
        concurrency_rejected = [r for r in results if r["status"] == 503]
        injected = [r for r in results if r["status"] == 500]
        status_counts: Dict[str, int] = {}
        for result in results:
            key = str(result["status"]) if result["status"] else (result["error"] or "transport_error")
            status_counts[key] = status_counts.get(key, 0) + 1

        # Recovery time: first point at which 10 consecutive requests succeed. This is measured
        # from the real request timeline, not assumed.
        recovery_time = round(wall_end - wall_start, 2)
        streak = 0
        for result in results:
            if 200 <= result["status"] < 400:
                streak += 1
                if streak >= 10:
                    recovery_time = round(result["completed_offset_seconds"], 2)
                    break
            else:
                streak = 0

        gateway_delta = _delta_counters(gateway_after.get("counters", {}), gateway.get("counters", {}))
        backend_delta = _delta_counters(backend_after.get("counters", {}), backend.get("counters", {}))
        elapsed = max(0.001, wall_end - wall_start)

        gateway_requests = max(1, gateway_delta.get("requests_total", total))
        backend_requests = max(1, backend_delta.get("requests_total", 0))
        gateway_downstream_calls = max(0, gateway_delta.get("downstream_calls_total", 0))
        gateway_downstream_ok = max(0, gateway_delta.get("downstream_success_total", 0))

        downstream_health = {
            "backend": round(
                min(1.0, backend_delta.get("success_total", 0) / backend_requests), 4
            ),
            "gateway_downstream": round(
                min(1.0, gateway_downstream_ok / gateway_downstream_calls), 4
            )
            if gateway_downstream_calls
            else 1.0,
        }
        cpu_utilization = max(
            float(gateway_after.get("resources", {}).get("cpu_utilization", 0.0)),
            float(backend_after.get("resources", {}).get("cpu_utilization", 0.0)),
        )
        memory_utilization = max(
            float(gateway_after.get("resources", {}).get("memory_utilization", 0.0)),
            float(backend_after.get("resources", {}).get("memory_utilization", 0.0)),
        )

        metrics = ExperimentMetrics(
            goodput_rps=round(len(successes) / elapsed, 2),
            critical_request_success_rate=round(len(critical_success) / max(1, len(critical)), 4),
            p95_latency_ms=_percentile([r["latency_ms"] for r in successes], 95),
            p99_latency_ms=_percentile([r["latency_ms"] for r in successes], 99),
            error_rate=round((total - len(successes)) / max(1, total), 4),
            recovery_time_seconds=recovery_time,
            downstream_health=downstream_health,
            rejected_requests=len(shed) + len(concurrency_rejected),
            cpu_utilization=round(max(0.0, min(1.0, cpu_utilization)), 4),
            memory_utilization=round(max(0.0, min(1.0, memory_utilization)), 4),
            workload_rps=settings.target_rps,
            duration_seconds=round(elapsed, 2),
            request_count=total,
            success_count=len(successes),
            critical_request_count=len(critical),
            critical_success_count=len(critical_success),
            shed_requests=len(shed),
            concurrency_rejected_requests=len(concurrency_rejected),
            downstream_calls=gateway_delta.get("downstream_calls_total", 0),
            retried_requests=gateway_delta.get("retried_total", 0),
            injected_fault_requests=len(injected),
            observed_at=completed_at,
            source="real-testbed-workload",
        )

        status_by_service = {
            "gateway": status_counts,
            "backend": {
                str(key): value
                for key, value in {
                    "requests": backend_delta.get("requests_total", 0),
                    "errors": backend_delta.get("error_total", 0),
                }.items()
            },
        }

        return {
            "phase": phase,
            "started_at": started_at,
            "completed_at": completed_at,
            "settings": settings.model_dump(),
            "metrics": metrics.model_dump(),
            "status_counts": status_counts,
            "counters_delta": {
                "gateway": gateway_delta,
                "backend": backend_delta,
            },
            "snapshots": {
                "gateway_before": gateway,
                "gateway_after": gateway_after,
                "backend_before": backend,
                "backend_after": backend_after,
            },
            "rca_payload": self.build_rca_payload(
                gateway_after, backend_after, gateway_delta, backend_delta, status_counts
            ),
            "status_by_service": status_by_service,
        }

    def build_rca_payload(
        self,
        gateway: Dict[str, Any],
        backend: Dict[str, Any],
        gateway_delta: Dict[str, int],
        backend_delta: Dict[str, int],
        status_counts: Dict[str, int],
    ) -> Dict[str, Any]:
        def service_metrics(snapshot: Dict[str, Any], delta: Dict[str, int]) -> Dict[str, Any]:
            requests = max(1, delta.get("requests_total", 0))
            successes = max(0, delta.get("success_total", 0))
            errors = max(0, delta.get("error_total", 0))
            latency = snapshot.get("latency_ms", {})
            return {
                "error_rate": round(errors / requests, 4),
                "p95_latency_ms": float(latency.get("p95", 0.0)),
                "availability": round(successes / requests, 4),
                "dependency_failures": float(delta.get("downstream_failure_total", 0)),
            }

        logs: List[Dict[str, Any]] = []
        logs.extend(self._failure_logs("gateway", status_counts))
        backend_failures = backend_delta.get("error_total", 0)
        if backend_failures > 0:
            logs.append(
                {
                    "service": "backend",
                    "level": "error",
                    "message": f"{backend_failures} downstream requests failed or timed out",
                }
            )

        return {
            "metrics": {
                "by_service": {
                    "gateway": service_metrics(gateway, gateway_delta),
                    "backend": service_metrics(backend, backend_delta),
                }
            },
            "logs": logs,
            "traces": [],
            "services": ["gateway", "backend"],
            "dependencies": [{"from": "gateway", "to": "backend"}],
        }

    def settings_from(self, settings: WorkloadSettings) -> "HttpWorkloadRunner":
        self.settings = settings
        return self
