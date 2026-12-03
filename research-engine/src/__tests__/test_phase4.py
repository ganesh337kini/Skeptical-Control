"""Unit tests for the Phase 4 evaluation harness.

These tests never touch the testbed: corruption determinism, statistics,
spec validation, cell pairing, and aggregation helpers are exercised with
synthetic inputs. Live-trial behaviour is covered by the pilot/batch runs.
"""
import pytest

from src.services.phase4.models import (
    APPROACHES,
    SCENARIOS,
    Phase4BatchSpec,
)
from src.services.phase4.rca_corruption import corrupt_ranking
from src.services.phase4.stats import (
    analyse_batch,
    cohens_d,
    compare_conditions,
    descriptive,
    holm_bonferroni,
    paired_ttest,
    welch_ttest,
)
from src.services.phase4.runner import (
    Phase4Runner,
    _collateral_impact,
    _priorities_for,
    _scenario_with_overrides,
    _workload_for,
)
from src.services.phase4.models import TrialWindowMetrics


def _suspects():
    return [
        {"service": "backend", "hypothesis_score": 0.8, "uncertainty": 0.3,
         "evidence": [{"type": "metric"}, {"type": "log"}], "rank": 1},
        {"service": "gateway", "hypothesis_score": 0.4, "uncertainty": 0.5,
         "evidence": [{"type": "metric"}], "rank": 2},
    ]


# ---------------------------------------------------------------- corruption

def test_corruption_zero_is_identity():
    out, rec = corrupt_ranking(_suspects(), 0.0, seed=1, trial_index=0)
    assert rec["applied"] is False
    assert [s["service"] for s in out] == ["backend", "gateway"]
    assert rec["original_top"] == "backend"


def test_corruption_full_always_swaps_two_service_ranking():
    for ti in range(10):
        out, rec = corrupt_ranking(_suspects(), 1.0, seed=99, trial_index=ti)
        assert rec["applied"] is True
        assert rec["corrupted_top"] == "gateway"
        assert rec["top1_preserved"] is False
        # Scores moved with the corruption: gateway now holds top score.
        assert out[0]["service"] == "gateway"
        assert out[0]["hypothesis_score"] == pytest.approx(0.8)
        assert out[1]["service"] == "backend"
        assert out[1]["hypothesis_score"] == pytest.approx(0.4)


def test_corruption_deterministic_per_seed():
    _, r1 = corrupt_ranking(_suspects(), 0.5, seed=5, trial_index=3)
    _, r2 = corrupt_ranking(_suspects(), 0.5, seed=5, trial_index=3)
    assert r1 == r2
    _, r3 = corrupt_ranking(_suspects(), 0.5, seed=6, trial_index=3)
    # Same level+index but different seed may differ; record fields must match
    # structurally regardless.
    assert set(r1) == set(r3)


def test_corruption_partial_levels_are_bounded():
    applied = 0
    trials = 200
    for ti in range(trials):
        _, rec = corrupt_ranking(_suspects(), 0.25, seed=11, trial_index=ti)
        applied += int(rec["applied"])
    # Binomial(200, 0.25): expect ~50; allow a wide honest band.
    assert 20 <= applied <= 80


# -------------------------------------------------------------------- stats

def test_descriptive_stats():
    d = descriptive([1.0, 2.0, 3.0, 4.0])
    assert d["n"] == 4
    assert d["mean"] == pytest.approx(2.5)
    assert d["median"] == pytest.approx(2.5)
    assert d["ci95_low"] < d["mean"] < d["ci95_high"]
    assert descriptive([])["n"] == 0


def test_welch_and_paired():
    a = [1, 2, 3, 4, 5]
    b = [2, 3, 4, 5, 6]
    w = welch_ttest(a, b)
    assert w["test"] == "welch_t"
    assert w["p_value"] is not None
    p = paired_ttest(a, b)
    assert p["test"] == "paired_t"
    assert p["n_pairs"] == 5
    # Identical samples -> p = 1
    assert welch_ttest(a, a)["p_value"] == pytest.approx(1.0)


def test_cohens_d_direction():
    d = cohens_d([10, 11, 12], [1, 2, 3])
    assert d is not None and d > 0


def test_holm_correction_monotone():
    corrected = holm_bonferroni([0.01, 0.04, 0.5, None])
    assert corrected[3] is None
    assert corrected[0] <= corrected[1] <= corrected[2]
    assert corrected[0] == pytest.approx(0.03)  # smallest * 4


def _trial_rows(n, value, seed0=0, approach="skeptical", scenario="backend_latency",
                corruption=0.0):
    rows = []
    for i in range(n):
        rows.append({
            "seed": seed0 + i,
            "scenario": scenario,
            "approach": approach,
            "corruption_level": corruption,
            "status": "completed",
            "decisions": ["KEEP"],
            "aggregated_metrics": {
                "goodput_rps": value + i * 0.1,
                "critical_request_success_rate": 0.9 + i * 0.01,
                "p95_latency_ms": 100 + i,
                "p99_latency_ms": 200 + i,
                "error_rate": 0.1 - i * 0.001,
                "recovery_time_seconds": 5 + i,
                "rejected_requests": 3 + i,
                "harmful_interventions": 0,
                "unnecessary_interventions": 0,
                "rollback_count": 1,
                "interventions_applied": 2,
                "intervention_cost": 0.2,
            },
        })
    return rows


def test_compare_conditions_paired_and_welch():
    a = _trial_rows(6, 20.0, seed0=100)
    b = _trial_rows(6, 10.0, seed0=100)
    out = compare_conditions(a, b, label_a="skeptical", label_b="none",
                             metrics=["goodput_rps", "error_rate"])
    assert out["n_a"] == 6 and out["n_b"] == 6
    gp = out["metrics"]["goodput_rps"]
    assert gp["skeptical"]["mean"] > gp["none"]["mean"]
    assert gp["paired"]["p_value"] is not None
    assert gp["welch"]["p_value_holm"] is not None


def test_analyse_batch_groups_and_contrasts():
    trials = []
    for approach in ("none", "skeptical", "direct_rca", "oracle"):
        trials += _trial_rows(4, 15.0 if approach == "none" else 22.0,
                              seed0=7, approach=approach)
    analysis = analyse_batch(trials)
    assert analysis["n_trials"] == 16
    assert analysis["n_completed"] == 16
    contrasts = {c["contrast"] for c in analysis["comparisons"]}
    assert "skeptical vs none" in contrasts
    assert "skeptical vs direct_rca" in contrasts
    assert "skeptical vs oracle" in contrasts


# --------------------------------------------------------------------- spec

def test_spec_defaults_and_validation():
    spec = Phase4BatchSpec(name="t", scenarios=["healthy"],
                           approaches=["none", "oracle"], trials_per_cell=2)
    cells = list(_iter_cells_for_test(spec))
    # Every cell shares one seed across approaches (pairing).
    seeds_by_cell = {}
    for scenario, approach, corruption, ti, cell_seed in cells:
        seeds_by_cell.setdefault((scenario, corruption, ti), set()).add(cell_seed)
    assert all(len(v) == 1 for v in seeds_by_cell.values())
    assert len(cells) == 2 * 2 * 1  # 1 scenario x 2 approaches x 2 trials


def _iter_cells_for_test(spec):
    runner = Phase4Runner.__new__(Phase4Runner)
    return runner.iter_cells(spec)


def test_scenario_fault_overrides():
    spec = Phase4BatchSpec(
        name="sev", scenarios=["backend_latency"], approaches=["none"],
        trials_per_cell=1,
        scenario_fault_overrides={"backend_latency": {"latency_ms": 900}},
    )
    sc = _scenario_with_overrides(spec, "backend_latency")
    assert sc.fault.latency_ms == 900
    sc2 = _scenario_with_overrides(Phase4BatchSpec(name="x"), "backend_latency")
    assert sc2.fault.latency_ms == 800


def test_workload_for_seed_and_overrides():
    spec = Phase4BatchSpec(
        name="w", scenarios=["healthy"], approaches=["none"], trials_per_cell=1,
        scenario_workload_overrides={"healthy": {"target_rps": 10.0}},
    )
    sc = SCENARIOS["healthy"]
    wl = _workload_for(spec, sc, seed=123)
    assert wl.seed == 123
    assert wl.target_rps == pytest.approx(10.0)


def test_collateral_impact_helper():
    windows = [
        TrialWindowMetrics(
            phase="faulted",
            metrics={"goodput_rps": 10},
            counters_delta={"gateway": {"error_total": 5, "requests_total": 100}},
        ),
        TrialWindowMetrics(
            phase="post",
            metrics={"goodput_rps": 12},
            counters_delta={"gateway": {"error_total": 20, "requests_total": 100}},
        ),
    ]
    out = _collateral_impact("backend", windows)
    assert out["unaffected_service"] == "gateway"
    assert out["value"] == pytest.approx(0.15)


def test_all_scenarios_and_approaches_defined():
    for name in ("healthy", "backend_latency", "service_timeout",
                 "concurrency_saturation", "retry_amplification",
                 "downstream_failure"):
        assert name in SCENARIOS
    for name in ("none", "static_shed", "adaptive_shed", "direct_rca",
                 "skeptical", "oracle"):
        assert name in APPROACHES
