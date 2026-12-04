"""RCA evidence-model tests: per-service attribution, categories, multi-fault."""
import pytest

from src.services.rca import ExplainableRCA


def _svc(name, **kw):
    base = {"error_rate": 0.0, "p95_latency_ms": 10, "availability": 1.0,
            "dependency_failures": 0, "requests": 20, "errors": 0}
    base.update(kw)
    return base


def _analyze(by_service, services=None, deps=None, baseline=None, traces=None):
    payload = {
        "metrics": {"by_service": by_service},
        "services": [{"name": n} for n in (services or list(by_service))],
        "dependencies": deps or [],
    }
    if baseline is not None:
        payload["metrics"]["baseline"] = {"by_service": baseline}
    if traces:
        payload["traces"] = traces
    return ExplainableRCA().analyze(payload)


def test_identical_end_to_end_latency_does_not_equal_identical_scores():
    # Same e2e p95 for every service (nested /process tree) — but only the
    # throttled services show high own-processing time and app errors.
    by = {
        "api-gateway": _svc("api-gateway", p95_latency_ms=3368, processing_p95_ms=50,
                            app={"metrics_available": True, "app_error_rate": 0.0}),
        "inventory": _svc("inventory", p95_latency_ms=3372, processing_p95_ms=3200,
                          app={"metrics_available": True, "app_error_rate": 0.4}),
        "orders": _svc("orders", p95_latency_ms=3365, processing_p95_ms=12,
                       app={"metrics_available": True, "app_error_rate": 0.02}),
    }
    r = _analyze(by)
    inv = next(s for s in r["suspects"] if s["service"] == "inventory")
    gw = next(s for s in r["suspects"] if s["service"] == "api-gateway")
    od = next(s for s in r["suspects"] if s["service"] == "orders")
    assert inv["hypothesis_score"] > od["hypothesis_score"]
    assert gw["hypothesis_score"] != od["hypothesis_score"] or inv["hypothesis_score"] > 0
    # evidence must be explainable and categorized
    assert all(e.get("category") for e in inv["evidence"])
    assert any(e["category"] == "direct_observation" for e in inv["evidence"])


def test_processing_latency_is_used_as_direct_evidence():
    by = {
        "slow-svc": _svc("slow-svc", processing_p95_ms=900,
                         app={"metrics_available": True, "app_error_rate": 0.5}),
        "fast-svc": _svc("fast-svc", processing_p95_ms=8,
                         app={"metrics_available": True, "app_error_rate": 0.0}),
    }
    r = _analyze(by)
    slow = next(s for s in r["suspects"] if s["service"] == "slow-svc")
    assert any(e["type"] == "processing" for e in slow["evidence"])
    assert slow["observed"]["processing_p95_ms"] == 900


def test_app_metrics_error_rate_is_direct_evidence():
    by = {
        "svc": _svc("svc", app={"metrics_available": True, "app_error_rate": 0.6,
                                "requests_per_s": 4.0}),
    }
    r = _analyze(by)
    s = r["suspects"][0]
    assert any(e["type"] == "app_metric" for e in s["evidence"])
    assert s["observed"]["app_metrics"]["app_error_rate"] == 0.6


def test_missing_telemetry_is_explicit_not_zero_score_guess():
    by = {"observed-svc": _svc("observed-svc", error_rate=0.3)}
    r = _analyze(by, services=["observed-svc", "ghost-svc"])
    ghost = next(s for s in r["suspects"] if s["service"] == "ghost-svc")
    assert ghost["telemetry_status"] == "missing"
    assert ghost["uncertainty"] == 1.0
    assert any(e["category"] == "missing_telemetry" for e in ghost["evidence"])
    assert r["insufficient_evidence"] is False  # partial telemetry exists


def test_all_missing_telemetry_returns_insufficient_evidence():
    r = _analyze({}, services=["a", "b"])
    assert r["insufficient_evidence"] is True
    assert all(s["hypothesis_score"] == 0 for s in r["suspects"])


def test_two_independent_faults_flagged_as_co_suspects():
    by = {
        "fault-a": _svc("fault-a", error_rate=0.5, p95_latency_ms=500),
        "fault-b": _svc("fault-b", error_rate=0.4, p95_latency_ms=400),
        "healthy": _svc("healthy"),
    }
    r = _analyze(by)
    assert r["multiple_faults_suspected"] is True
    assert set(r["co_suspects"]) == {"fault-a", "fault-b"}
    assert r["top_suspect"] in {"fault-a", "fault-b"}


def test_dependency_inference_not_presented_as_observed():
    deps = [{"from": "web", "to": "db"}]
    by = {"db": _svc("db", error_rate=0.4, p95_latency_ms=300)}
    r = _analyze(by, services=["web", "db"], deps=deps)
    db = next(s for s in r["suspects"] if s["service"] == "db")
    assert db["impacted_services"] == ["web"]
    # impacted_services must not appear as evidence of propagation
    assert not any("web" in e.get("observation", "") and "propagat" in e.get("observation", "")
                   for e in db["evidence"])
    assert "declared dependents" in r["evidence_note"]


def test_baseline_delta_counts_as_evidence():
    by = {"svc": _svc("svc", p95_latency_ms=300, error_rate=0.05)}
    base = {"svc": _svc("svc", p95_latency_ms=20, error_rate=0.0)}
    r = _analyze(by, baseline=base)
    s = r["suspects"][0]
    assert r["baseline_used"] is True
    assert any(e["type"] == "baseline" for e in s["evidence"])


def test_no_traces_reported_honestly():
    r = _analyze({"svc": _svc("svc")})
    assert r["distributed_tracing_available"] is False
    r2 = _analyze({"svc": _svc("svc")}, traces=[{"trace_id": "t1", "duration_ms": 500}])
    assert r2["distributed_tracing_available"] is True


def test_ground_truth_never_used():
    r = _analyze({"svc": _svc("svc", error_rate=0.9)})
    assert r["ground_truth_used_for_prediction"] is False
