# Phase 4 — Experimental Results

> All numbers come from real testbed executions persisted in PostgreSQL
> (`research_experiments`, 585 trial rows across 9 batches). No result is
> fabricated; inconclusive and negative findings are reported as such.

## 1. Environment

- Isolated control testbed (`infrastructure/control-testbed/server.js`),
  gateway :18080, backend :18081; production services untouched.
- Controlled HTTP workload (`control/workload.py`), fixed offered load per
  batch, deterministic per-trial seeds recorded in every row.
- Persistence: PostgreSQL `research_experiments` / `research_batches`.

## 2. Bugs found and fixed during piloting (honest log)

| # | Bug | Impact | Fix |
|---|---|---|---|
| 1 | Fault parameters too weak (cap-4 overload with ~0 ms service time; 400 ms latency at 24 rps/24 concurrent) | No measurable degradation | Strengthened scenarios; verified by manual probes; v1 rows deleted |
| 2 | `corruption_level` column was `integer` | All c>0 trials failed to persist | Migration `20240101000010` → `double precision` |
| 3 | Non-finite floats broke JSON serialization | Batch GET 500s | `sanitize_json()` at persist + API boundaries |
| 4 | **Post-intervention windows never merged into trial records** | `aggregated_metrics.outcome` silently equalled the *faulted* window | Runner now appends post windows; 66 invalid rows deleted, all experiments re-run |
| 5 | `allow_unsafe_simulations` flag was never enforced | Unsafe ablations could run ungated | Enforcement added at API + runner; verified |

Bug 4 was caught only by inspecting per-window data — a reminder that
aggregate-only review would have published meaningless results.

## 3. Experiment inventory (all `completed`, 0 failed trials)

| Batch | Matrix | Trials |
|---|---|---|
| `p4e7f4f70a` primary-c0 | 6 scen × 6 app × c=0 × n=5 | 180 |
| `p4595ccceb` corruption-sweep | 4 scen × 4 app × c∈{.25,.5,.75} × n=4 | 192 |
| `p4dad414b7` ablation | 2 scen × 6 variants × c∈{0,.5} × n=3 | 72 |
| `p42056a99e` robustness-intensity | rps=36, 2 scen × 4 app × c∈{0,.5} × n=3 | 48 |
| `p4f5408fb7` robustness-severity | cap=2 / latency=1200ms, same | 48 |
| `p47130fcfe` robustness-budget15 | skeptical@15%, 2 scen × n=3 | 12 |
| `p44fb69e5e` robustness-budget50 | skeptical@50%, same | 12 |
| `p43077d9d5` robustness-critical50 | critical_fraction=0.5, 1 scen × 3 app × n=3 | 9 |
| `p439004c7a` probe-v2 | n=1 pilot (12 valid rows kept) | 12 |
| **Total** | | **585** |

Cross-batch analysis (`cross_analysis.py`): 573 trials, 106 cells,
124 statistical contrasts (per-batch analyses additionally persisted on each
`research_batches` row).

## 4. RQ1 — Performance vs RCA reliability

Corruption sweep covers c∈{0 (B1), .25, .5, .75} for {skeptical,
direct_rca, oracle, none} on {healthy, backend_latency,
concurrency_saturation, retry_amplification}. `service_timeout` and
`downstream_failure` are excluded: unrecoverable by the action space, so RCA
reliability cannot matter (verified — all approaches at floor).

**Skeptical Control degrades gracefully — no cliff.** Goodput by corruption
level (means):

| Scenario | c=0 | c=.25 | c=.5 | c=.75 |
|---|---|---|---|---|
| healthy | 22.37 | 22.45 | 21.81 | 21.82 |
| backend_latency | ~19.5* | 19.65 | 19.35 | 20.07 |
| concurrency_saturation | 17.72 | 17.70 | 17.56 | 17.58 |
| retry_amplification | 19.47 | 20.05 | 19.60 | 20.28 |

*backend_latency c=0 from B1 n=5; sweep levels n=4. Spread across levels is
within seed noise (±~0.5 rps); harmful-intervention counts rise modestly on
concurrency_saturation (1.6→2.0) while rollbacks stay ~2.

**Invariance controls hold**: `none` and `oracle` are flat across corruption
levels on every scenario (e.g., concurrency_saturation none gp 17.79/17.73/
17.76/17.65) — confirming corruption only reaches RCA consumers and the
harness is consistent.

**direct_rca** shows slightly more variance (concurrency_saturation p95
1248→1068→1060 across levels; retry_amplification gp 18.4→19.2→20.0→19.9) —
noisy, no clear monotone corruption response at n=4.

**Verdict RQ1**: supported — Skeptical Control's outcome metrics are
largely insensitive to RCA ranking corruption up to 75% on these scenarios,
consistent with belief/evaluator hedging rather than blind trust. Caveat:
the testbed RCA is binary (2 services); corruption swaps which service is
believed faulty. Richer topologies may stress it more.

## 5. RQ2 — Do hypothesis testing + rollback reduce harm?

Evidence (all corruption=0 unless noted):

- **healthy**: every intervening approach loses goodput vs `none` (24.11).
  static_shed 20.30 (1 unnecessary intervention), adaptive_shed 18.51
  (3.0 unnec, 2.8 harmful — keeps adjusting on a healthy system),
  direct_rca 21.38, **skeptical 22.37 with 2.0 rollbacks/trial** — it
  intervenes, detects harm, and reverts, ending closer to baseline than any
  non-rollback method.
- **Ablation proof**: `skeptical_no_rollback` on healthy drops to gp
  19.8–20.2, err .16–.18 (vs full ~22, .08) — without rollback the harmful
  shed persists. On concurrency_saturation its error rate doubles
  (.137–.139 vs .049–.083).
- On fault scenarios skeptical's harmful counts are low (0.8–2.0) and it
  rolls back ~1–2×/trial when verdicts turn bad.

**Verdict RQ2**: supported with nuance — rollback is the dominant protective
component; belief/UCB/priorities/safety show no measurable difference at
n=3 (see §7). "Harm reduction" is relative: skeptical still causes ~2
unnecessary interventions on healthy systems; it does not eliminate them.

## 6. RQ3 — Trade-offs

| Scenario | Finding |
|---|---|
| concurrency_saturation | Only scenario where shedding helps — and it trades **rejected low-priority traffic for latency**: adaptive_shed p95 654ms (vs 1344) at err .222; skeptical stays conservative p95 ~1313, err .075 (lowest among interveners), gp ≈ none. Goodput is essentially unchanged for all (~17.2–17.8) because shed requests never become goodput. |
| backend_latency | Pure latency fault: **no approach improves p95** (~907–917 all); shedding only destroys goodput (static 14.61 vs none 21.08). |
| retry_amplification | **none wins outright** (gp 22.30, err .061); every shed-based approach reduces gp and raises measured error (429s count as errors). |
| service_timeout / downstream_failure | Floor 0.00 for all — see §8. |
| healthy | Intervention is pure cost; magnitude ranks adaptive > static/direct > skeptical. |

**Verdict RQ3**: the trade space is real and mostly unfavorable — mitigation
only pays on load-driven faults, where the win is latency/critical-preservation
at the price of rejected traffic. "Recovery" must be read as the metric
bundle, not goodput alone; rejected-request inflation is correctly penalized.

## 7. RQ4 — Ablation (n=3/cell, c∈{0,.5})

| Variant removed | Effect vs full skeptical |
|---|---|
| rollback | **Clear harm**: healthy gp 19.8–20.2 & err .16–.18; saturation err ~2×. Dominant component. |
| belief updates | ≈ full (gp 22.1–22.6 healthy; saturation within noise). No measurable effect at n=3. |
| UCB selection | ≈ full (within noise). |
| service priorities | ≈ full (within noise). |
| safety checks | ≈ full on these scenarios — safety violations require configs the bounded action space rarely proposes; unsafe sim showed no divergence here. |

**Verdict RQ4**: rollback carries the protective value; other components are
individually indistinguishable at this scale — an honest null result, not
evidence they are useless (they may matter at larger topology/longer runs).

## 8. Robustness

- **Intensity (rps 24→36)**: concurrency_saturation outcomes ~unchanged
  (cap-bound, not load-bound); backend_latency none gp rose 21.1→25.4
  (more offered load → more goodput until client-concurrency cap). No
  approach changed rank-order.
- **Severity**: cap=2 saturation → **total collapse for all approaches**
  (gp 0, err 1.0) — below the recoverable threshold nothing helps;
  backend_latency 1200ms → same ordering as 800ms, shedding still hurts.
- **Budget (15/30/50%)**: modest effect — budget50 slightly worse on
  healthy (gp 21.97 vs 22.41@15) and saturation err (.109 vs .081);
  budget15 ≈ budget30. Tighter budgets are marginally safer, not transformative.
- **Critical fraction (0.25→0.5)**: critical_request_success stays 1.000
  for all approaches (preserve_critical works); skeptical p95 1686 vs
  none 1341 at n=3 — within noise, inconclusive.

## 9. Structural limitations (why some scenarios floor at zero)

The evaluated action space is {traffic_shedding, retry_control,
concurrency_control} — admission/rejection controls only. There is **no
heal/restart/circuit-break action**, so `service_timeout` (latency >
downstream timeout) and `downstream_failure` (backend unavailable) are
unrecoverable by construction: shedding cannot make a timing-out or dead
backend respond, and retry_control cannot help when the first attempt
already exceeds the timeout. These scenarios serve as floor controls and
bound the method's claimed applicability. This is a property of the
implemented action space, not a bug.

## 10. Oracle baseline limitation

`oracle` applies the *same single bounded 15% low-priority shed* as
`direct_rca`, just targeted at the ground-truth service. It is therefore an
**upper bound on targeting accuracy for one reference intervention**, not a
bound over all possible policies — which is why oracle ≈ direct_rca
empirically. It must not be read as "the best achievable system".

## 11. Metric-semantics caveats

- `harmful_interventions` for non-skeptical approaches counts post-windows
  where the evaluator verdict is `harmful`/`artifact` vs the faulted
  reference — for `none` this is evaluator noise on unmitigated windows
  (observed 0–1 per trial on retry_amplification), not actual harm caused.
  For `skeptical` it is per-step verdicts. Cross-approach comparisons of
  this metric are approximate.
- Shed requests (HTTP 429) and concurrency rejections (503) count in
  `error_rate`/`rejected_requests` — intentional, so rejection cannot
  masquerade as recovery.
- `intervention_cost` is a coarse proxy (shed_pct/100 + 0.1/action), not
  wall-clock or resource cost.

## 12. Negative / inconclusive results (explicit)

- No approach improves goodput on any fault scenario at c=0.
- Ablation components other than rollback: no measurable effect (n=3,
  possibly underpowered).
- Corruption response of direct_rca: noisy, no clear monotone trend.
- Skeptical still causes ~2 unnecessary interventions on healthy systems.
- Multiple simultaneous faults: not tested (testbed limitation).
