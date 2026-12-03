"""Cross-batch Phase 4 analysis.

The full evaluation spans several batch IDs (primary, corruption sweep,
ablation, robustness). This script merges persisted trial rows across batch
IDs, normalises them to the shape ``stats.analyse_batch`` expects, and runs
the same statistical pipeline used for per-batch analysis — so RQ1–RQ4
contrasts are computed over the complete experiment, not per batch.

Usage (inside the research-engine container or any env with BACKEND_URL):

    python src/services/phase4/cross_analysis.py \
        --batch p4e7f4f70a --batch p4xxxxxxx [--json out.json]

Trial rows are read through ``/api/research-db/experiments`` (the same
persistence path the runner uses). Only ``status=completed`` trials are
analysed; failed/cancelled trials are counted and reported, never dropped
silently.
"""
import argparse
import json
import sys
from typing import Any, Dict, List

from src.services.phase4.persistence import ExperimentPersistence
from src.services.phase4.stats import analyse_batch


def _normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    """Map a persisted research_experiments row onto the trial-dict shape the
    stats module consumes."""
    out = dict(row)
    out["approach"] = row.get("approach") or row.get("algorithm")
    out["seed"] = row.get("seed", row.get("random_seed"))
    out["corruption_level"] = float(row.get("corruption_level", 0.0) or 0.0)
    return out


def load_trials(batch_ids: List[str]) -> List[Dict[str, Any]]:
    persistence = ExperimentPersistence()
    if not persistence.enabled:
        raise SystemExit("Experiment persistence is not configured (BACKEND_URL unset)")
    trials: List[Dict[str, Any]] = []
    for batch_id in batch_ids:
        data = persistence.list_trials(batch_id=batch_id)
        rows = data.get("experiments", []) if isinstance(data, dict) else []
        for row in rows:
            row = _normalise(row)
            row["source_batch_id"] = batch_id
            trials.append(row)
    return trials


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", action="append", required=True,
                        help="Batch ID to include (repeatable)")
    parser.add_argument("--include-noncompleted", action="store_true",
                        help="Include failed/cancelled trials in the analysis")
    parser.add_argument("--json", dest="json_out", default=None,
                        help="Write the full analysis JSON to this path")
    args = parser.parse_args()

    trials = load_trials(args.batch)
    n_total = len(trials)
    if not args.include_noncompleted:
        trials = [t for t in trials if t.get("status") == "completed"]
    analysis = analyse_batch(
        trials,
        spec_echo={"batches": args.batch, "source": "cross-batch merge"},
    )
    analysis["coverage"] = {
        "batch_ids": args.batch,
        "rows_loaded": n_total,
        "rows_analysed": len(trials),
        "rows_excluded_noncompleted": n_total - len(trials),
    }
    text = json.dumps(analysis, indent=2, default=str)
    if args.json_out:
        with open(args.json_out, "w") as fh:
            fh.write(text)
    # Compact console summary: per-cell n + key metrics
    print(f"batches={args.batch} rows={len(trials)}/{n_total}")
    for key, cell in sorted((analysis.get("cells") or {}).items()):
        mets = cell.get("metrics") or {}
        gp = mets.get("goodput_rps") or {}
        harm = mets.get("harmful_interventions") or {}
        print(
            f"{key}: n={cell.get('n')} "
            f"gp={gp.get('mean')}±{gp.get('std')} "
            f"harmful={harm.get('mean')}"
        )
    print(f"comparisons={len(analysis.get('comparisons') or [])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
