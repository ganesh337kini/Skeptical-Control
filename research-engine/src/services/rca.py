from typing import Any, Dict, List, Optional


class ExplainableRCA:
    """Transparent baseline: ranks observed symptoms and dependency propagation.

    This produces an evidence-based hypothesis ranking, not a calibrated probability.
    Ground-truth fault records are never used as prediction inputs.

    Evidence model:
      - Strong evidence: hard symptom thresholds (error rate, p95 latency,
        availability, dependency failures).
      - Weak evidence: sub-threshold elevations, clearly labeled as such.
      - Baseline evidence: optional comparative deltas when the caller supplies
        a pre-fault baseline in ``metrics.baseline.by_service``.
      - Missing telemetry is reported as ``telemetry_status: "missing"`` and is
        never treated as a healthy observation.
    """

    # Strong thresholds — a service crossing these has a real observed symptom.
    ERR_STRONG = 0.05
    P95_STRONG_MS = 500.0
    AVAIL_STRONG = 0.99

    # Weak bands — real observations below the strong threshold.
    ERR_WEAK = 0.01
    P95_WEAK_MS = 200.0
    AVAIL_WEAK = 0.999

    # Baseline deltas that count as comparative evidence.
    BASELINE_LATENCY_RATIO = 1.5
    BASELINE_ERR_DELTA = 0.02
    BASELINE_AVAIL_DROP = 0.01

    def _num(self, value: Any, default: float = 0.0) -> float:
        try:
            if value is None:
                return default
            return float(value)
        except (TypeError, ValueError):
            return default

    def _observed_block(self, values: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        if not values:
            return {}
        out = {
            "requests": int(self._num(values.get("requests"), 0)),
            "errors": int(self._num(values.get("errors"), 0)),
            "error_rate": values.get("error_rate"),
            "avg_latency_ms": values.get("avg_latency_ms"),
            "p95_latency_ms": values.get("p95_latency_ms"),
            "p99_latency_ms": values.get("p99_latency_ms"),
            "availability": values.get("availability"),
        }
        # Optional richer measurements when the caller supplies them.
        for key in ("processing_avg_ms", "processing_p95_ms", "app_error_rate",
                    "app_requests_per_s", "dependency_calls_per_s"):
            if values.get(key) is not None:
                out[key] = values.get(key)
        app = values.get("app")
        if isinstance(app, dict) and app.get("metrics_available"):
            out["app_metrics"] = {
                k: app[k] for k in (
                    "requests_per_s", "errors_per_s", "app_error_rate",
                    "dependency_calls_per_s", "requests_total", "errors_total",
                ) if k in app
            }
        return out

    def analyze(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        metrics = payload.get("metrics", {}) or {}
        logs = payload.get("logs", []) or []
        traces = payload.get("traces", []) or []
        services = payload.get("services", []) or []
        dependencies = payload.get("dependencies", []) or []

        by_service = metrics.get("by_service", {}) or {}
        baseline_block = metrics.get("baseline") or {}
        baseline_services = baseline_block.get("by_service", {}) or {}
        resources = (metrics.get("resources") or {}).get("by_service", {}) or {}
        baseline_used = bool(baseline_services)

        candidates = {
            s if isinstance(s, str) else s.get("name", "unknown"): 0.0
            for s in services
        }
        evidence: Dict[str, List[Dict[str, Any]]] = {name: [] for name in candidates}
        observed: Dict[str, Dict[str, Any]] = {}
        telemetry_status: Dict[str, str] = {}

        all_names = set(candidates) | set(by_service.keys())
        any_telemetry = bool(by_service)

        for name in all_names:
            evidence.setdefault(name, [])
            candidates.setdefault(name, 0.0)
            values = by_service.get(name)
            resource = resources.get(name) or {}
            obs = self._observed_block(values)
            if resource:
                obs["cpu_percent"] = resource.get("cpu_percent")
                obs["memory"] = resource.get("memory")
            observed[name] = obs

            if values is None:
                # Declared service with no probe data — report as missing,
                # never as healthy and never as anomalous.
                telemetry_status[name] = "missing"
                evidence[name].append({
                    "type": "telemetry",
                    "category": "missing_telemetry",
                    "observation": "No telemetry collected for this service in the measurement window",
                    "weight": 0.0,
                })
                candidates.setdefault(name, 0.0)
                continue

            telemetry_status[name] = "observed"
            score = 0.0
            error_rate = self._num(values.get("error_rate"))
            p95 = self._num(values.get("p95_latency_ms"))
            availability = self._num(values.get("availability"), 1.0)
            dependency_failures = self._num(values.get("dependency_failures"))
            app = values.get("app") or {}
            app_err = self._num(app.get("app_error_rate")) if app.get("metrics_available") else None
            proc_p95 = self._num(values.get("processing_p95_ms"))
            proc_avg = self._num(values.get("processing_avg_ms"))
            reqs = self._num(values.get("requests"))
            has_proc = values.get("processing_p95_ms") is not None
            # With per-service own-time attribution available, end-to-end
            # probe latency is mostly downstream wait — score it weakly and
            # let processing_p95 carry the latency signal instead.
            e2e_is_downstream = has_proc

            # --- strong evidence ---
            # Tiny samples make error_rate meaningless (1 error / 2 requests
            # is not a 50% fault signal) — require a minimum sample count.
            if error_rate >= self.ERR_STRONG and reqs >= 5:
                score += min(error_rate * 1.5, 0.35)
                evidence[name].append({"type": "metric", "category": "direct_observation", "observation": f"Error rate is {error_rate:.1%} over {int(reqs)} requests", "weight": 0.35})
            elif error_rate >= self.ERR_STRONG:
                score += 0.05
                evidence[name].append({"type": "metric", "category": "direct_observation", "observation": f"Error rate {error_rate:.1%} on only {int(reqs)} requests — insufficient sample", "weight": 0.05})
            if p95 >= self.P95_STRONG_MS and not e2e_is_downstream:
                score += min(p95 / 3000, 0.25)
                evidence[name].append({"type": "metric", "category": "direct_observation", "observation": f"p95 latency is {p95:.0f} ms", "weight": 0.25})
            if availability < self.AVAIL_STRONG:
                score += (self.AVAIL_STRONG - availability) * 2
                evidence[name].append({"type": "metric", "category": "direct_observation", "observation": f"Availability is {availability:.1%}", "weight": 0.20})
            if dependency_failures > 0:
                score += min(dependency_failures / 10, 0.20)
                evidence[name].append({"type": "metric", "category": "direct_observation", "observation": f"Observed {dependency_failures:.0f} dependency communication failures", "weight": 0.20})

            # Application-level counters (Prometheus /metrics scrape) — real
            # app errors, distinct from probe/transport failures.
            if app_err is not None and app_err >= self.ERR_STRONG:
                score += min(app_err * 1.5, 0.30)
                evidence[name].append({"type": "app_metric", "category": "direct_observation", "observation": f"Application error rate {app_err:.1%} (from /metrics counters)", "weight": 0.30})
            elif app_err is not None and app_err >= self.ERR_WEAK:
                score += 0.05
                evidence[name].append({"type": "app_metric", "category": "direct_observation", "observation": f"Elevated application error rate {app_err:.1%}", "weight": 0.05})

            # Derived own-processing latency (workload trace trees): excludes
            # downstream wait, so it localizes latency to the service itself.
            if proc_p95 >= self.P95_STRONG_MS:
                score += min(proc_p95 / 3000, 0.30)
                evidence[name].append({"type": "processing", "category": "direct_observation", "observation": f"Own processing p95 {proc_p95:.0f} ms (derived: excludes downstream wait)", "weight": 0.30})
            elif proc_p95 >= self.P95_WEAK_MS:
                score += 0.05
                evidence[name].append({"type": "processing", "category": "direct_observation", "observation": f"Elevated own processing p95 {proc_p95:.0f} ms", "weight": 0.05})
            elif e2e_is_downstream and p95 >= self.P95_STRONG_MS:
                # E2E probe latency is inflated by downstream faults; record
                # it as weak correlated evidence, not a strong signal.
                score += 0.05
                evidence[name].append({"type": "metric", "category": "correlated_symptom", "observation": f"E2E probe p95 {p95:.0f} ms (includes downstream wait — weak evidence)", "weight": 0.05})

            # --- weak (sub-threshold) evidence ---
            if self.ERR_WEAK <= error_rate < self.ERR_STRONG:
                score += 0.05
                evidence[name].append({"type": "metric", "category": "direct_observation", "observation": f"Elevated error rate {error_rate:.1%} (below strong threshold)", "weight": 0.05})
            if self.P95_WEAK_MS <= p95 < self.P95_STRONG_MS:
                score += 0.05
                evidence[name].append({"type": "metric", "category": "direct_observation", "observation": f"Elevated p95 latency {p95:.0f} ms (below strong threshold)", "weight": 0.05})
            if self.AVAIL_WEAK > availability >= self.AVAIL_STRONG:
                score += 0.05
                evidence[name].append({"type": "metric", "category": "direct_observation", "observation": f"Slightly reduced availability {availability:.1%}", "weight": 0.05})

            # --- baseline-relative evidence (only when a baseline was supplied).
            # Comparative deltas only count when the absolute value is itself
            # materially abnormal — otherwise systemic drift (e.g. machine
            # load) would fabricate evidence on every service equally.
            base = baseline_services.get(name)
            if base:
                base_p95 = self._num(base.get("p95_latency_ms"))
                base_err = self._num(base.get("error_rate"))
                base_avail = self._num(base.get("availability"), 1.0)
                if (not e2e_is_downstream and base_p95 > 0 and p95 >= self.P95_WEAK_MS
                        and p95 >= base_p95 * self.BASELINE_LATENCY_RATIO):
                    score += 0.15
                    evidence[name].append({"type": "baseline", "category": "direct_observation", "observation": f"p95 latency {p95:.0f} ms vs baseline {base_p95:.0f} ms ({p95 / base_p95:.1f}x)", "weight": 0.15})
                if error_rate >= self.ERR_WEAK and error_rate - base_err >= self.BASELINE_ERR_DELTA:
                    score += 0.15
                    evidence[name].append({"type": "baseline", "category": "direct_observation", "observation": f"Error rate rose from {base_err:.1%} to {error_rate:.1%}", "weight": 0.15})
                if availability < self.AVAIL_WEAK and base_avail - availability >= self.BASELINE_AVAIL_DROP:
                    score += 0.15
                    evidence[name].append({"type": "baseline", "category": "direct_observation", "observation": f"Availability dropped from {base_avail:.1%} to {availability:.1%}", "weight": 0.15})

            candidates[name] = candidates.get(name, 0.0) + score

        for log in logs:
            name = log.get("service")
            text = str(log.get("message", "")).lower()
            if name in candidates and any(token in text for token in ("timeout", "error", "failed", "unavailable", "connection refused")):
                candidates[name] += 0.15
                evidence[name].append({"type": "log", "category": "direct_observation", "observation": text[:500], "weight": 0.15})

        slow_traces = [t for t in traces if self._num(t.get("duration_ms")) >= 500]
        for trace in slow_traces:
            name = trace.get("service")
            if name in candidates:
                candidates[name] += 0.10
                evidence[name].append({"type": "trace", "category": "direct_observation", "observation": f"Slow trace {trace.get('trace_id', 'unknown')} ({self._num(trace.get('duration_ms')):.0f} ms)", "trace_id": trace.get("trace_id")})

        # Edges are {"from": dependent, "to": dependency}. A suspect's
        # impacted services are the services that depend ON it; its own
        # declared dependencies are reported separately.
        impacted: Dict[str, List[str]] = {}
        declared_deps: Dict[str, List[str]] = {}
        for dep in dependencies:
            dependent, dependency = dep.get("from"), dep.get("to")
            if dependent and dependency:
                impacted.setdefault(dependency, []).append(dependent)
                declared_deps.setdefault(dependent, []).append(dependency)

        ranked = []
        for name, raw in candidates.items():
            if telemetry_status.get(name) == "missing":
                uncertainty = 1.0
            elif raw <= 0:
                # Telemetry was collected and showed no anomaly — the
                # remaining uncertainty is about unobserved failure modes.
                uncertainty = 0.9
            else:
                uncertainty = round(max(0.20, 1 - min(raw, 0.95)), 2)
            ranked.append({
                "service": name,
                "rank": 0,
                "hypothesis_score": round(min(raw, 1.0), 3),
                "uncertainty": uncertainty,
                "telemetry_status": telemetry_status.get(name, "missing"),
                "observed": observed.get(name, {}),
                "evidence": evidence.get(name, []),
                "evidence_classes": sorted({e.get("category", "unclassified") for e in evidence.get(name, [])}),
                "contributing_symptoms": list(dict.fromkeys(e["observation"] for e in evidence.get(name, []))),
                "impacted_services": impacted.get(name, []),
                "declared_dependencies": declared_deps.get(name, []),
                "supporting_traces": [e.get("trace_id") for e in evidence.get(name, []) if e.get("trace_id")],
            })

        ranked.sort(key=lambda item: (-item["hypothesis_score"], -len(item["evidence"]), item["service"]))
        for index, item in enumerate(ranked, 1):
            item["rank"] = index

        top = ranked[0]["service"] if ranked else None
        alternatives = ranked[1:4]
        anomaly_detected = any(item["hypothesis_score"] > 0 for item in ranked)

        # Multiple-fault detection: suspects with independent strong direct
        # evidence are co-suspects, not a forced single root cause.
        # Co-suspects need evidence that cannot be pure downstream
        # propagation: app-level errors, own-processing latency, hard error
        # rate on a real sample, or availability loss. E2E probe latency and
        # baseline ratios are shared by the whole call tree and excluded.
        LOCALIZING_TYPES = {"app_metric", "processing"}
        strong_direct = [
            s for s in ranked
            if s["hypothesis_score"] >= 0.25
            and any(
                e.get("weight", 0) >= 0.20
                and (e.get("type") in LOCALIZING_TYPES
                     or (e.get("type") == "metric" and e.get("category") == "direct_observation"
                         and ("Error rate is" in e.get("observation", "")
                              or "Availability is" in e.get("observation", ""))))
                for e in s["evidence"])
        ]
        multiple_faults = len(strong_direct) >= 2
        return {
            "method": "transparent symptom-and-dependency baseline",
            "score_disclaimer": "Scores are relative hypothesis weights, not calibrated probabilities.",
            "anomaly_detected": anomaly_detected,
            "insufficient_evidence": not any_telemetry,
            "baseline_used": baseline_used,
            "measurement_window": metrics.get("window"),
            "multiple_faults_suspected": multiple_faults,
            "co_suspects": [s["service"] for s in strong_direct] if multiple_faults else [],
            "evidence_note": (
                "impacted_services are declared dependents (compose depends_on), "
                "not confirmed fault propagation. distributed_tracing_available "
                "reflects whether trace evidence was supplied."
            ),
            "distributed_tracing_available": bool(traces),
            "suspects": ranked,
            "top_suspect": top,
            "alternative_hypotheses": [{"service": a["service"], "reason": "Lower observed symptom evidence than the top-ranked suspect"} for a in alternatives],
            "ground_truth_used_for_prediction": False,
        }
