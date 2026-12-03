# Phase 4 — Statistical Analysis

Implementation: `research-engine/src/services/phase4/stats.py` (scipy 1.13,
numpy — already project dependencies). Analysis runs automatically at the end
of every batch and is persisted on the `research_batches.statistical_analysis`
JSONB column.

## 1. What is reported

For every metric in `ANALYSED_METRICS` (goodput, critical success, p95/p99,
error rate, recovery time, rejected requests, harmful/unnecessary
interventions, rollbacks, interventions applied, intervention cost):

- `n` — sample count (failed/cancelled trials are excluded from metric
  vectors but counted in `n_failed`);
- `mean`, `median`, `std` (sample SD, ddof=1);
- `ci95_low`, `ci95_high` — mean ± t(0.975, n−1)·SE.

## 2. Comparisons

`compare_conditions` produces, per metric, for each contrast
(approach vs `none`, `skeptical` vs `direct_rca`, `skeptical` vs `oracle`
within each scenario × corruption cell):

- Welch's unequal-variance t-test (`scipy.stats.ttest_ind,
  equal_var=False`) — appropriate because approaches plausibly have unequal
  variances;
- paired t-test (`ttest_rel`) on trials matched by `seed` — valid because all
  approaches in a cell share `trial_seed` and therefore the same offered-load
  pattern;
- Cohen's d (pooled SD) as the effect size;
- Holm–Bonferroni step-down correction applied across the family of metrics
  within each contrast (`p_value_holm`).

## 3. Honesty rules implemented

- Fewer than 2 observations → `p_value: null` with an explicit `reason`;
  the cell still appears with its descriptive stats.
- Zero variance in both groups → p = 1.0 if means equal, else reported
  degenerate (documented, not hidden).
- Failed trials are included in `n_failed` and excluded only from metric
  vectors — never silently dropped.
- `inconclusive` verdicts exist in the evaluator and propagate to belief
  refusal; they are reported, not re-labelled.
- No result is cherry-picked: `analyse_batch` iterates **all** cells and
  **all** contrasts deterministically.

## 4. Interpretation guidance (used in PHASE4_RESULTS.md)

- Primary claims require `p_value_holm < 0.05` **and** a meaningful effect
  size (|d| ≥ 0.5 reported as moderate, ≥ 0.8 as large).
- Goodput, critical success, error rate, harmful/unnecessary interventions
  and rollback counts are co-primary; a win on latency alone is not claimed.
- Where n is small (pilot-scale), results are labelled exploratory.
- The `oracle` comparison is an upper bound only.
