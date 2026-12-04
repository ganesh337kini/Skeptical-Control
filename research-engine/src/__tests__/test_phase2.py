import pytest

from src.services.rca import ExplainableRCA
from src.services.service_priority import ServicePriority


def test_rca_is_explainable_and_does_not_use_fault_ground_truth():
    payload = {
        "metrics": {"by_service": {
            "web": {"error_rate": 0.08, "p95_latency_ms": 820, "availability": 0.96, "dependency_failures": 12},
            "db": {"error_rate": 0.01, "p95_latency_ms": 180, "availability": 1.0, "dependency_failures": 0},
        }},
        "logs": [{"service": "web", "message": "upstream timeout"}],
        "traces": [{"service": "web", "trace_id": "trace-1", "duration_ms": 900}],
        "services": [{"name": "web"}, {"name": "db"}],
        "dependencies": [{"from": "web", "to": "db"}],
    }
    result = ExplainableRCA().analyze(payload)
    assert result["top_suspect"] == "web"
    assert result["ground_truth_used_for_prediction"] is False
    assert result["suspects"][0]["evidence"]
    assert "not calibrated probabilities" in result["score_disclaimer"]


def test_rca_reports_missing_telemetry_distinctly_from_healthy():
    result = ExplainableRCA().analyze({
        "metrics": {"by_service": {
            "web": {"error_rate": 0.0, "p95_latency_ms": 40, "availability": 1.0, "dependency_failures": 0},
        }},
        "services": [{"name": "web"}, {"name": "db"}],
        "dependencies": [],
    })
    by_name = {s["service"]: s for s in result["suspects"]}
    assert by_name["db"]["telemetry_status"] == "missing"
    assert by_name["db"]["uncertainty"] == 1.0
    assert by_name["db"]["hypothesis_score"] == 0
    assert by_name["web"]["telemetry_status"] == "observed"
    assert by_name["web"]["uncertainty"] == 0.9  # telemetry present, no anomaly
    assert result["anomaly_detected"] is False
    assert result["insufficient_evidence"] is False


def test_rca_empty_metrics_window_is_insufficient_evidence():
    result = ExplainableRCA().analyze({
        "metrics": {"by_service": {}},
        "services": [{"name": "web"}],
        "dependencies": [],
    })
    assert result["insufficient_evidence"] is True
    assert result["anomaly_detected"] is False
    assert result["suspects"][0]["telemetry_status"] == "missing"


def test_rca_metrics_for_undeclared_service_still_candidate():
    result = ExplainableRCA().analyze({
        "metrics": {"by_service": {
            "mystery": {"error_rate": 0.5, "p95_latency_ms": 900, "availability": 0.9, "dependency_failures": 3},
        }},
        "services": [{"name": "web"}],
        "dependencies": [],
    })
    names = [s["service"] for s in result["suspects"]]
    assert "mystery" in names
    assert result["top_suspect"] == "mystery"


def test_rca_weak_evidence_below_strong_threshold():
    result = ExplainableRCA().analyze({
        "metrics": {"by_service": {
            "web": {"error_rate": 0.02, "p95_latency_ms": 300, "availability": 0.995, "dependency_failures": 0},
        }},
        "services": [{"name": "web"}],
        "dependencies": [],
    })
    s = result["suspects"][0]
    assert 0 < s["hypothesis_score"] < 0.2
    assert any("below strong threshold" in e["observation"] for e in s["evidence"])
    assert result["anomaly_detected"] is True


def test_rca_baseline_relative_evidence():
    result = ExplainableRCA().analyze({
        "metrics": {
            "by_service": {
                "web": {"error_rate": 0.0, "p95_latency_ms": 900, "availability": 1.0, "dependency_failures": 0},
            },
            "baseline": {"by_service": {
                "web": {"error_rate": 0.0, "p95_latency_ms": 100, "availability": 1.0},
            }},
        },
        "services": [{"name": "web"}],
        "dependencies": [],
    })
    s = result["suspects"][0]
    assert result["baseline_used"] is True
    assert any(e["type"] == "baseline" and "9.0x" in e["observation"] for e in s["evidence"])


def test_rca_impacted_services_are_dependents_not_dependencies():
    result = ExplainableRCA().analyze({
        "metrics": {"by_service": {
            "db": {"error_rate": 0.2, "p95_latency_ms": 100, "availability": 0.9, "dependency_failures": 0},
        }},
        "services": [{"name": "web"}, {"name": "db"}],
        "dependencies": [{"from": "web", "to": "db"}],
    })
    by_name = {s["service"]: s for s in result["suspects"]}
    assert by_name["db"]["impacted_services"] == ["web"]
    assert by_name["web"]["declared_dependencies"] == ["db"]


def test_rca_observed_block_exposes_real_metrics():
    result = ExplainableRCA().analyze({
        "metrics": {
            "by_service": {
                "web": {"requests": 40, "errors": 4, "error_rate": 0.1, "p95_latency_ms": 700,
                        "p99_latency_ms": 900, "availability": 0.9, "avg_latency_ms": 120},
            },
            "resources": {"by_service": {"web": {"cpu_percent": "87.5%", "memory": "200MiB"}}},
        },
        "services": [{"name": "web"}],
        "dependencies": [],
    })
    obs = result["suspects"][0]["observed"]
    assert obs["requests"] == 40 and obs["errors"] == 4
    assert obs["p95_latency_ms"] == 700
    assert obs["cpu_percent"] == "87.5%"


def test_service_priority_is_separate_from_rca():
    result = ServicePriority().rank({
        "affected_services": ["db", "web"],
        "business_criticality": {"db": 0.9, "web": 0.7},
        "dependency_impact": {"db": 0.8, "web": 0.5},
        "failure_severity": {"db": 0.9, "web": 0.7},
        "urgency": {"db": 0.8, "web": 0.9},
    })
    assert result[0]["service"] == "db"
    assert result[0]["reasons"]
