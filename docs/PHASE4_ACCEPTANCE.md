# Phase 4 — Acceptance Report

## Readiness verification (Phase 3)

Verified before any Phase 4 experiment ran (`docs/PHASE4_READINESS_REPORT.md`):
real RCA service, Beta-Bernoulli beliefs, UCB selection, real isolated
testbed, HTTPX workload runner, executor with readback/restore, safety
engine, six decision types, Postgres persistence. Smoke control run
completed end-to-end with verified cleanup.

## Acceptance criteria status

| Criterion | Status | Evidence |
|---|---|---|
| Phase 3 readiness verified | PASS | PHASE4_READINESS_REPORT.md; smoke run |
| All six approaches evaluated | PASS | 585 trials; `none`, `static_shed`, `adaptive_shed`, `direct_rca`, `skeptical`, `oracle` all executed on real testbed |
| RCA corruption experiments completed | PASS | c∈{0,.25,.5,.75} on 4 RCA-relevant scenarios × {skeptical, direct_rca, oracle, none}; unrecoverable scenarios excluded with justification |
| Ground truth hidden from controller | PASS | `ground_truth` populated only for `kind=="oracle"`; `rca_top1_correct` computed post-run in eval layer |
| Multiple fault scenarios, repeated trials | PASS | 6 scenarios, n=3–5 paired-seed trials per cell |
| Metrics from actual testbed measurements | PASS | All metrics from testbed `/__control/metrics` counters + client-observed statuses; no mock metrics |
| Statistical analysis + ablation complete | PASS | 124 cross-batch + 174 per-batch contrasts; CIs, Welch/paired tests, Cohen's d, Holm correction; 5 ablations executed |
| Results persisted & reproducible | PASS | 585 rows in `research_experiments`, batch specs+seeds+rankings+windows in `research_batches`; seeds recorded per trial |
| Dashboard, exports, tests, docs work | PASS | Phase4ExperimentsPage + nav (tsc clean); CSV/JSON export verified (585 rows); 33 pytest tests pass; 8 docs written |
| Limitations & negative results reported | PASS | PHASE4_RESULTS.md §8–§12: floor scenarios, oracle limitation, metric caveats, ablation nulls |

## Known limitations

- Single-machine isolated testbed; results do not transfer to production
  scale. Documented, not hidden.
- `oracle` is an evaluation-layer reference for *one bounded intervention*
  with perfect targeting — not a bound over all policies.
- Action space lacks heal/restart/circuit-break actions; availability and
  hard-timeout faults are unrecoverable by construction.
- Unsafe ablation variants bypass safety checks by design; gated behind
  `allow_unsafe_simulations` (enforced at API + runner) and labelled
  `unsafe_simulation=true` in every record.
- Corruption is injected ranking-signal reassignment on a 2-service
  topology — robustness to wrong RCA *input*, not a calibrated RCA error
  model; richer topologies may stress it more.
- `harmful_interventions` semantics differ between window-level
  (non-skeptical) and per-step (skeptical) evaluation — approximate
  cross-approach comparisons only.
- n=3–5 per cell; small for subtle effects (several ablation nulls may be
  underpowered).
- Multiple simultaneous faults not tested (testbed exposes one fault per
  service; reproducibility not demonstrated).

## Phase 4 bugs found and fixed during execution

1. Weak initial fault parameters → scenarios strengthened, v1 data deleted.
2. `corruption_level` integer column → migration to `double precision`.
3. NaN/inf payloads broke JSON → `sanitize_json()` at boundaries.
4. Post-intervention windows missing from trial records → runner fix; 66
   invalid rows deleted; all experiments re-executed.
5. `allow_unsafe_simulations` unenforced → enforcement added + verified.
