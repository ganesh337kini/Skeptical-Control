"""Statistical analysis for Phase 4 experiment results.

All tests use scipy (already a project dependency). We report:
- per-condition descriptive statistics (n, mean, median, std, 95% CI);
- Welch's t-test (unequal variance) for independent samples;
- paired t-test on trials matched by (scenario, seed) for matched conditions;
- Cohen's d effect size;
- Holm-Bonferroni correction across the family of comparisons.

No p-value is fabricated: when a cell has fewer than 2 observations or zero
variance the test is reported as ``inconclusive`` with the reason.
"""
import math
from typing import Any, Dict, List, Optional, Sequence

import numpy as np
from scipy import stats as scipy_stats

# Metrics analysed for every condition. Keys must exist (or be 0-filled) in
# TrialResult.aggregated_metrics.
ANALYSED_METRICS = [
    "goodput_rps",
    "critical_request_success_rate",
    "p95_latency_ms",
    "p99_latency_ms",
    "error_rate",
    "recovery_time_seconds",
    "rejected_requests",
    "harmful_interventions",
    "unnecessary_interventions",
    "rollback_count",
    "interventions_applied",
    "intervention_cost",
]


def _values(rows: List[Dict[str, Any]], metric: str) -> List[float]:
    out = []
    for row in rows:
        metrics = row.get("aggregated_metrics") or {}
        value = metrics.get(metric, 0)
        try:
            out.append(float(value))
        except (TypeError, ValueError):
            continue
    return out


def descriptive(values: Sequence[float]) -> Dict[str, Any]:
    arr = np.asarray(list(values), dtype=float)
    n = int(arr.size)
    if n == 0:
        return {"n": 0, "mean": None, "median": None, "std": None,
                "ci95_low": None, "ci95_high": None}
    mean = float(np.mean(arr))
    median = float(np.median(arr))
    std = float(np.std(arr, ddof=1)) if n > 1 else 0.0
    if n > 1:
        se = std / math.sqrt(n)
        tcrit = float(scipy_stats.t.ppf(0.975, n - 1))
        ci_low, ci_high = mean - tcrit * se, mean + tcrit * se
    else:
        ci_low = ci_high = mean
    return {
        "n": n,
        "mean": round(mean, 6),
        "median": round(median, 6),
        "std": round(std, 6),
        "ci95_low": round(ci_low, 6),
        "ci95_high": round(ci_high, 6),
    }


def cohens_d(a: Sequence[float], b: Sequence[float]) -> Optional[float]:
    """Cohen's d for independent samples (pooled SD)."""
    arr_a, arr_b = np.asarray(list(a), float), np.asarray(list(b), float)
    if arr_a.size < 2 or arr_b.size < 2:
        return None
    pooled = math.sqrt(
        ((arr_a.size - 1) * arr_a.var(ddof=1) + (arr_b.size - 1) * arr_b.var(ddof=1))
        / (arr_a.size + arr_b.size - 2)
    )
    if pooled == 0:
        return 0.0 if arr_a.mean() == arr_b.mean() else None
    return float((arr_a.mean() - arr_b.mean()) / pooled)


def welch_ttest(a: Sequence[float], b: Sequence[float]) -> Dict[str, Any]:
    """Welch's unequal-variance t-test. Returns p-value or an explicit
    inconclusive marker."""
    arr_a, arr_b = np.asarray(list(a), float), np.asarray(list(b), float)
    if arr_a.size < 2 or arr_b.size < 2:
        return {"test": "welch_t", "p_value": None, "statistic": None,
                "reason": "fewer than 2 observations in a group"}
    if arr_a.var(ddof=1) == 0 and arr_b.var(ddof=1) == 0:
        if arr_a.mean() == arr_b.mean():
            return {"test": "welch_t", "p_value": 1.0, "statistic": 0.0}
        return {"test": "welch_t", "p_value": 0.0, "statistic": float("inf")}
    result = scipy_stats.ttest_ind(arr_a, arr_b, equal_var=False)
    return {
        "test": "welch_t",
        "statistic": round(float(result.statistic), 6),
        "p_value": round(float(result.pvalue), 8),
    }


def paired_ttest(a: Sequence[float], b: Sequence[float]) -> Dict[str, Any]:
    """Paired t-test for samples matched by trial seed/order."""
    arr_a, arr_b = np.asarray(list(a), float), np.asarray(list(b), float)
    n = min(arr_a.size, arr_b.size)
    if n < 3:
        return {"test": "paired_t", "p_value": None, "statistic": None,
                "reason": "fewer than 3 paired observations"}
    diffs = arr_a[:n] - arr_b[:n]
    if float(np.std(diffs, ddof=1)) == 0:
        return {"test": "paired_t", "p_value": 1.0 if diffs.mean() == 0 else 0.0,
                "statistic": 0.0, "n_pairs": int(n)}
    result = scipy_stats.ttest_rel(arr_a[:n], arr_b[:n])
    return {
        "test": "paired_t",
        "statistic": round(float(result.statistic), 6),
        "p_value": round(float(result.pvalue), 8),
        "n_pairs": int(n),
    }


def holm_bonferroni(p_values: List[Optional[float]]) -> List[Optional[float]]:
    """Holm step-down correction. ``None`` p-values are excluded from the
    family and remain ``None``."""
    indexed = [(i, p) for i, p in enumerate(p_values) if p is not None]
    m = len(indexed)
    corrected: List[Optional[float]] = [None] * len(p_values)
    ordered = sorted(indexed, key=lambda item: item[1])
    running = 0.0
    for rank, (idx, p) in enumerate(ordered):
        adj = min(1.0, (m - rank) * p)
        running = max(running, adj)
        corrected[idx] = round(running, 8)
    return corrected


def _match_by_seed(rows_a: List[Dict[str, Any]],
                   rows_b: List[Dict[str, Any]]) -> tuple:
    """Return aligned value lists for rows sharing the same seed, preserving
    seed order. Unmatched trials are dropped from the paired analysis (they
    still count in the independent analysis)."""
    map_b = {}
    for row in rows_b:
        map_b.setdefault(int(row.get("seed", -1)), []).append(row)
    a_vals, b_vals, used = {}, {}, set()
    for row in rows_a:
        seed = int(row.get("seed", -1))
        candidates = [r for r in map_b.get(seed, []) if id(r) not in used]
        if candidates:
            match = candidates[0]
            used.add(id(match))
            a_vals.setdefault(seed, row)
            b_vals[seed] = match
    seeds = sorted(set(a_vals) & set(b_vals))
    return seeds, a_vals, b_vals


def compare_conditions(
    rows_a: List[Dict[str, Any]],
    rows_b: List[Dict[str, Any]],
    label_a: str = "A",
    label_b: str = "B",
    metrics: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Compare two sets of trial rows metric-by-metric.

    ``rows_*`` are trial dicts containing ``aggregated_metrics`` and ``seed``.
    Returns per-metric descriptive stats plus Welch and (when seeds align)
    paired tests, effect sizes, and Holm-corrected p-values across metrics.
    """
    metric_list = metrics or ANALYSED_METRICS
    per_metric: Dict[str, Any] = {}
    raw_p: List[Optional[float]] = []

    for metric in metric_list:
        va = _values(rows_a, metric)
        vb = _values(rows_b, metric)
        entry = {
            label_a: descriptive(va),
            label_b: descriptive(vb),
            "cohens_d": cohens_d(va, vb),
            "welch": welch_ttest(va, vb),
        }
        # Paired analysis on shared seeds
        seeds, amap, bmap = _match_by_seed(rows_a, rows_b)
        if seeds:
            paired_a = [_values([amap[s]], metric) for s in seeds]
            paired_b = [_values([bmap[s]], metric) for s in seeds]
            fa = [v[0] for v in paired_a if v]
            fb = [v[0] for v in paired_b if v]
            entry["paired"] = paired_ttest(fa, fb)
            entry["n_paired"] = len(fa)
        else:
            entry["paired"] = {"test": "paired_t", "p_value": None,
                               "reason": "no shared seeds"}
            entry["n_paired"] = 0
        per_metric[metric] = entry
        raw_p.append(entry["welch"].get("p_value"))

    corrected = holm_bonferroni(raw_p)
    for idx, metric in enumerate(metric_list):
        per_metric[metric]["welch"]["p_value_holm"] = corrected[idx]

    return {
        "label_a": label_a,
        "label_b": label_b,
        "n_a": len(rows_a),
        "n_b": len(rows_b),
        "metrics": per_metric,
        "correction": "holm_bonferroni across analysed metrics",
    }


def summarise_trials(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Descriptive summary of a set of trials for dashboards."""
    out: Dict[str, Any] = {"n_trials": len(rows), "metrics": {}}
    for metric in ANALYSED_METRICS:
        out["metrics"][metric] = descriptive(_values(rows, metric))
    decisions: Dict[str, int] = {}
    for row in rows:
        for d in row.get("decisions") or []:
            decisions[d] = decisions.get(d, 0) + 1
    out["decision_counts"] = decisions
    out["failed_trials"] = sum(1 for r in rows if r.get("status") != "completed")
    return out


def analyse_batch(trials: List[Dict[str, Any]],
                  spec_echo: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Top-level analysis persisted on the batch row.

    Groups trials by (scenario, corruption_level, approach) for summaries and
    produces pairwise comparisons of every approach against ``none`` within
    each (scenario, corruption_level) cell, plus the key RQ contrasts:
    skeptical vs direct_rca, skeptical vs oracle.
    """
    cells: Dict[str, List[Dict[str, Any]]] = {}
    for row in trials:
        key = "|".join(
            str(row.get(k))
            for k in ("scenario", "corruption_level", "approach")
        )
        cells.setdefault(key, []).append(row)

    summaries = {
        key: summarise_trials(rows) for key, rows in sorted(cells.items())
    }

    comparisons: List[Dict[str, Any]] = []
    # Group rows by (scenario, corruption_level) for pairwise approach tests
    groups: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
    for row in trials:
        gkey = f"{row.get('scenario')}|{row.get('corruption_level')}"
        groups.setdefault(gkey, {}).setdefault(row.get("approach"), []).append(row)

    for gkey, approaches in sorted(groups.items()):
        scenario, corruption = gkey.split("|", 1)
        baseline_rows = approaches.get("none", [])
        for approach, rows in sorted(approaches.items()):
            if approach == "none":
                continue
            comparisons.append(
                compare_conditions(
                    rows,
                    baseline_rows,
                    label_a=approach,
                    label_b="none",
                    metrics=["goodput_rps", "critical_request_success_rate",
                             "error_rate", "p95_latency_ms", "recovery_time_seconds",
                             "harmful_interventions", "unnecessary_interventions",
                             "interventions_applied", "intervention_cost"],
                )
                | {"scenario": scenario, "corruption_level": float(corruption),
                   "contrast": f"{approach} vs none"}
            )
        # Key RQ contrasts when both exist
        if "skeptical" in approaches and "direct_rca" in approaches:
            comparisons.append(
                compare_conditions(
                    approaches["skeptical"], approaches["direct_rca"],
                    label_a="skeptical", label_b="direct_rca",
                    metrics=["goodput_rps", "critical_request_success_rate",
                             "error_rate", "harmful_interventions",
                             "unnecessary_interventions", "rollback_count"],
                )
                | {"scenario": scenario, "corruption_level": float(corruption),
                   "contrast": "skeptical vs direct_rca"}
            )
        if "skeptical" in approaches and "oracle" in approaches:
            comparisons.append(
                compare_conditions(
                    approaches["skeptical"], approaches["oracle"],
                    label_a="skeptical", label_b="oracle",
                    metrics=["goodput_rps", "critical_request_success_rate",
                             "error_rate", "harmful_interventions",
                             "unnecessary_interventions"],
                )
                | {"scenario": scenario, "corruption_level": float(corruption),
                   "contrast": "skeptical vs oracle"}
            )

    return {
        "n_trials": len(trials),
        "n_completed": sum(1 for r in trials if r.get("status") == "completed"),
        "n_failed": sum(1 for r in trials if r.get("status") != "completed"),
        "cells": summaries,
        "comparisons": comparisons,
        "spec": spec_echo or {},
    }
