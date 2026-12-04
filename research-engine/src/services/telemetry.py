"""Real telemetry collection for uploaded projects.

Three real measurement sources, no synthetic data:

1. HTTP probes of each service's health endpoint, addressed by the
   globally-unique container name (bare compose service names collide
   across co-running projects on the engine's Docker DNS).
2. Prometheus-format ``/metrics`` scraping when a service exposes it —
   per-window counter rates (requests, errors, dependency calls).
3. Optional bounded workload probes against a caller-configured endpoint.
   When the response is a nested trace tree (``{service, latencyMs,
   dependencies[]}`` shape), per-service *own* processing time is derived
   as ``latencyMs - sum(children.latencyMs)`` — children are awaited
   sequentially, so this subtracts downstream wait time without
   double-counting. Results are labeled derived, never presented as
   instrumented per-service latency.
"""
import asyncio
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import aiohttp


class TelemetryUnavailable(RuntimeError):
    pass


def parse_prometheus_text(text: str) -> Dict[str, float]:
    """Parse Prometheus text exposition into {metric_name: value}.

    Labels are dropped (each scrape is per-service, so the service label is
    redundant); only the last sample per metric name is kept.
    """
    out: Dict[str, float] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        # metric_name{labels} value [timestamp]  |  metric_name value
        try:
            if "{" in line:
                name = line.split("{", 1)[0].strip()
                rest = line.split("}", 1)[1].strip()
            else:
                parts = line.split(None, 1)
                if len(parts) < 2:
                    continue
                name, rest = parts[0], parts[1]
            value = float(rest.split()[0])
            out[name] = value
        except (ValueError, IndexError):
            continue
    return out


def _is_trace_node(obj: Any) -> bool:
    return (
        isinstance(obj, dict)
        and isinstance(obj.get("service"), str)
        and isinstance(obj.get("dependencies"), list)
        and any(
            k in obj for k in ("latencyMs", "latency_ms", "duration_ms", "durationMs")
        )
    )


def _node_latency_ms(node: Dict[str, Any]) -> float:
    for key in ("latencyMs", "latency_ms", "duration_ms", "durationMs"):
        v = node.get(key)
        if isinstance(v, (int, float)):
            return float(v)
    return 0.0


def walk_trace_tree(node: Dict[str, Any], acc: Optional[Dict[str, List[float]]] = None):
    """Yield (service, total_ms, own_ms) for every node in a trace tree.

    own_ms = total_ms - sum(direct children totals). Children are awaited
    sequentially by typical implementations, so child totals are additive
    downstream time. This is a derived estimate, labeled as such.
    """
    if acc is None:
        acc = {}
    children = [c for c in node.get("dependencies", []) if _is_trace_node(c)]
    total = _node_latency_ms(node)
    child_sum = sum(_node_latency_ms(c) for c in children)
    own = max(0.0, total - child_sum)
    svc = node["service"]
    acc.setdefault(svc, []).append((total, own))
    for c in children:
        walk_trace_tree(c, acc)
    return acc


class ProjectTelemetryCollector:
    """Collects per-service HTTP telemetry for a running uploaded project."""

    def __init__(self, inventory):
        self.inventory = inventory
        self._prev_metrics: Dict[str, Dict[str, float]] = {}
        self._prev_metrics_at: Optional[float] = None

    def _probe_targets(self, project_id: str) -> List[Dict[str, Any]]:
        inv = self.inventory.get_inventory(project_id, include_stats=False)
        if not inv["environment"]["running"]:
            raise TelemetryUnavailable("No running environment for this project")
        targets = []
        for svc in inv["services"]:
            if not svc.get("port"):
                continue
            container = svc.get("container") or {}
            cname = container.get("name")
            # Never fall back to the bare compose service name: it is only
            # unique per-project network, and the engine sits on every
            # project's isolated network at once — a bare name can resolve to
            # a DIFFERENT project's container and fabricate telemetry. With
            # no container there is no safe probe target.
            if not cname:
                continue
            host = cname
            targets.append({
                "service": svc["name"],
                "service_type": svc.get("service_type", "application"),
                "host": host,
                "port": svc["port"],
                "url": f"http://{host}:{svc['port']}/health",
                "fallback_url": f"http://{host}:{svc['port']}/",
                "metrics_url": f"http://{host}:{svc['port']}/metrics",
            })
        if not targets:
            raise TelemetryUnavailable("No probeable services discovered (no ports)")
        return targets

    async def _probe(self, session: aiohttp.ClientSession, target: Dict[str, Any]) -> Dict[str, Any]:
        started = time.monotonic()
        status_code = None
        ok = False
        error = None
        for url in (target["url"], target["fallback_url"]):
            try:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=5)) as resp:
                    status_code = resp.status
                    ok = 200 <= resp.status < 400
                    if ok or resp.status != 404:
                        break
            except Exception as exc:
                error = type(exc).__name__
                continue
        latency_ms = round((time.monotonic() - started) * 1000, 2)
        return {
            "service": target["service"],
            "service_type": target["service_type"],
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "latency_ms": latency_ms,
            "status_code": status_code,
            "success": ok,
            "error": error,
        }

    async def _scrape_metrics(self, session: aiohttp.ClientSession,
                              targets: List[Dict[str, Any]]) -> Dict[str, Dict[str, float]]:
        """One /metrics scrape per service; services without the endpoint
        are simply absent from the result."""
        async def one(t):
            try:
                async with session.get(t["metrics_url"],
                                       timeout=aiohttp.ClientTimeout(total=4)) as resp:
                    if resp.status != 200:
                        return t["service"], None
                    text = await resp.text()
                    if "text/plain" not in (resp.content_type or "") and not any(
                            l and not l.startswith("#") for l in text.splitlines()):
                        return t["service"], None
                    return t["service"], parse_prometheus_text(text)
            except Exception:
                return t["service"], None

        results = await asyncio.gather(*(one(t) for t in targets))
        return {name: metrics for name, metrics in results if metrics}

    @staticmethod
    def _app_rates(service: str, start: Dict[str, float], end: Dict[str, float],
                   elapsed: float) -> Optional[Dict[str, Any]]:
        """Counter deltas over the window → per-second rates + totals."""
        def counter(metrics, prefix):
            for k, v in metrics.items():
                if k.startswith(prefix) and k.endswith("_total"):
                    return v
            return None

        req0, req1 = counter(start, "demo_requests") or counter(start, "http_requests"), \
                     counter(end, "demo_requests") or counter(end, "http_requests")
        err0, err1 = counter(start, "demo_errors") or counter(start, "http_errors"), \
                     counter(end, "demo_errors") or counter(end, "http_errors")
        dep0, dep1 = counter(start, "demo_dependency_calls"), counter(end, "demo_dependency_calls")

        out: Dict[str, Any] = {"metrics_available": True}
        if req0 is not None and req1 is not None and elapsed > 0:
            delta_req = max(0.0, req1 - req0)
            out["requests_total"] = int(req1)
            out["requests_per_s"] = round(delta_req / elapsed, 3)
            if err0 is not None and err1 is not None:
                delta_err = max(0.0, err1 - err0)
                out["errors_total"] = int(err1)
                out["errors_per_s"] = round(delta_err / elapsed, 3)
                out["app_error_rate"] = round(delta_err / delta_req, 4) if delta_req else 0.0
        if dep0 is not None and dep1 is not None and elapsed > 0:
            out["dependency_calls_per_s"] = round(max(0.0, dep1 - dep0) / elapsed, 3)
        # Pass through any *_ms gauges (e.g. injected fault delay).
        for k, v in end.items():
            if k.endswith("_ms") and not k.endswith("_total"):
                out[k] = v
        return out

    async def _workload_probe(self, session: aiohttp.ClientSession,
                              target: Dict[str, Any], path: str) -> Dict[str, Any]:
        started = time.monotonic()
        url = f"http://{target['host']}:{target['port']}{path}"
        status = None
        tree = None
        error = None
        try:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=30)) as resp:
                status = resp.status
                if resp.status == 200:
                    try:
                        body = await resp.json()
                        if _is_trace_node(body):
                            tree = body
                    except Exception:
                        pass
        except Exception as exc:
            error = type(exc).__name__
        e2e_ms = round((time.monotonic() - started) * 1000, 2)
        return {"status": status, "e2e_ms": e2e_ms, "error": error, "tree": tree}

    @staticmethod
    def _percentile(values: List[float], pct: float) -> Optional[float]:
        if not values:
            return None
        values = sorted(values)
        idx = min(len(values) - 1, int(len(values) * pct / 100))
        return round(values[idx], 2)

    def _summarize(self, samples: List[Dict[str, Any]], window_seconds: float,
                   app_metrics: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
        by_service: Dict[str, List[Dict[str, Any]]] = {}
        for s in samples:
            by_service.setdefault(s["service"], []).append(s)

        services = {}
        total = len(samples)
        errors = sum(1 for s in samples if not s["success"])
        latencies = [s["latency_ms"] for s in samples if s["success"]]
        for name, rows in by_service.items():
            svc_lat = [r["latency_ms"] for r in rows if r["success"]]
            svc_err = sum(1 for r in rows if not r["success"])
            entry = {
                "requests": len(rows),
                "errors": svc_err,
                "error_rate": round(svc_err / len(rows), 4) if rows else 0,
                "avg_latency_ms": round(sum(svc_lat) / len(svc_lat), 2) if svc_lat else None,
                "p95_latency_ms": self._percentile(svc_lat, 95),
                "p99_latency_ms": self._percentile(svc_lat, 99),
                "availability": round(1 - svc_err / len(rows), 4) if rows else None,
            }
            app = (app_metrics or {}).get(name)
            if app:
                entry["app"] = app
            services[name] = entry

        duration = max(window_seconds, 0.001)
        return {
            "window_seconds": round(duration, 2),
            "total_requests": total,
            "request_rate_rps": round(total / duration, 2),
            "error_rate": round(errors / total, 4) if total else 0,
            "avg_latency_ms": round(sum(latencies) / len(latencies), 2) if latencies else None,
            "p95_latency_ms": self._percentile(latencies, 95),
            "p99_latency_ms": self._percentile(latencies, 99),
            "availability": round(1 - errors / total, 4) if total else None,
            "by_service": services,
        }

    async def collect(self, project_id: str, duration_seconds: int = 20,
                      interval_seconds: float = 1.0,
                      workload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Probe all services concurrently for `duration_seconds`.

        workload: optional {"service": <name>, "path": "/process?depth=0",
        "rate": 1.0} — bounded requests to that endpoint on that service;
        trace-tree responses yield derived per-service own processing times.
        """
        targets = self._probe_targets(project_id)
        samples: List[Dict[str, Any]] = []
        started = time.monotonic()
        deadline = started + duration_seconds

        async with aiohttp.ClientSession() as session:
            metrics_start = await self._scrape_metrics(session, targets)
            metrics_start_at = time.monotonic()

            wl_target = None
            wl_acc: Dict[str, Dict[str, List[float]]] = {}
            wl_e2e: List[float] = []
            wl_errors = 0
            wl_requests = 0
            wl_next = started
            if workload and workload.get("service") and workload.get("path"):
                wl_target = next((t for t in targets if t["service"] == workload["service"]), None)
                if wl_target is None:
                    workload = None

            while time.monotonic() < deadline:
                round_started = time.monotonic()
                jobs = [self._probe(session, t) for t in targets]
                if wl_target is not None and time.monotonic() >= wl_next:
                    jobs.append(self._workload_probe(session, wl_target, workload["path"]))
                    wl_next = time.monotonic() + max(0.5, 1.0 / max(0.1, float(workload.get("rate", 1.0))))
                results = await asyncio.gather(*jobs, return_exceptions=True)
                for r in results:
                    if not isinstance(r, dict):
                        continue
                    if r.get("tree") is not None or "e2e_ms" in r:
                        # workload result
                        wl_requests += 1
                        wl_e2e.append(r["e2e_ms"])
                        if r["status"] != 200 or r["error"]:
                            wl_errors += 1
                        if r.get("tree") is not None:
                            walk_trace_tree(r["tree"], wl_acc)
                        continue
                    samples.append(r)
                elapsed = time.monotonic() - round_started
                await asyncio.sleep(max(0.05, interval_seconds - elapsed))

            metrics_end = await self._scrape_metrics(session, targets)

        elapsed_total = time.monotonic() - started
        metrics_elapsed = max(0.001, time.monotonic() - metrics_start_at)

        app_metrics: Dict[str, Dict[str, Any]] = {}
        for name, end_metrics in metrics_end.items():
            start_metrics = metrics_start.get(name, {})
            rates = self._app_rates(name, start_metrics, end_metrics, metrics_elapsed)
            if rates:
                app_metrics[name] = rates

        # Per-service derived own-processing times from workload trees.
        workload_summary = None
        if wl_target is not None and wl_requests:
            per_service = {}
            for svc, pairs in wl_acc.items():
                totals = [p[0] for p in pairs]
                owns = [p[1] for p in pairs]
                per_service[svc] = {
                    "samples": len(pairs),
                    "avg_total_ms": round(sum(totals) / len(totals), 2),
                    "p95_total_ms": self._percentile(totals, 95),
                    "avg_own_ms": round(sum(owns) / len(owns), 2),
                    "p95_own_ms": self._percentile(owns, 95),
                    "p99_own_ms": self._percentile(owns, 99),
                }
            workload_summary = {
                "target_service": wl_target["service"],
                "path": workload["path"],
                "requests": wl_requests,
                "errors": wl_errors,
                "error_rate": round(wl_errors / wl_requests, 4),
                "e2e_avg_ms": round(sum(wl_e2e) / len(wl_e2e), 2) if wl_e2e else None,
                "p95_e2e_ms": self._percentile(wl_e2e, 95),
                "latency_note": "own_ms = node total minus direct children totals (derived, sequential-await assumption); total_ms includes downstream wait",
                "by_service": per_service,
                "trace_coverage": "full tree" if all(wl_acc.values()) else "partial",
            }

        series = self._downsample(samples)
        return {
            "project_id": project_id,
            "collected_at": datetime.now(timezone.utc).isoformat(),
            "duration_seconds": round(elapsed_total, 2),
            "sample_count": len(samples),
            "targets": [{"service": t["service"], "url": t["url"]} for t in targets],
            "summary": self._summarize(samples, elapsed_total, app_metrics),
            "workload": workload_summary,
            "series": series,
        }

    @staticmethod
    def _downsample(samples: List[Dict[str, Any]], max_points: int = 120) -> List[Dict[str, Any]]:
        if len(samples) <= max_points:
            return samples
        step = len(samples) / max_points
        return [samples[int(i * step)] for i in range(max_points)]
