"""Injected RCA ranking corruption for controlled reliability experiments.

Corruption model
----------------
``corruption_level`` c in [0, 1] is the per-trial probability that the RCA
ranking signal is corrupted. When triggered, the ``(hypothesis_score,
uncertainty)`` pairs are reassigned among the suspects (for two services the
scores are swapped; for larger rankings the top signal is displaced to a
random non-top position and the rest are shuffled), then the ranking is
recomputed from the corrupted scores. Evidence stays attached to its service —
only the confidence the controller is told about is corrupted.

This matters because the controller consumes ``hypothesis_score`` (it sets
the conservative Beta prior mean) and ``direct_rca`` consumes the top-ranked
suspect; reordering the list alone would change nothing.

This is *injected* corruption — an experimental knob — and is deliberately
distinct from *measured* RCA accuracy, which the runner computes separately by
comparing the (possibly corrupted) ranking's top suspect against the
ground-truth fault target. Ground truth never influences the corruption.

Determinism: the trigger and permutation are driven by
``random.Random(f"{seed}:{level}:{trial_index}")`` so every trial is
reproducible from its recorded seed.
"""
import random
from typing import Any, Dict, List, Tuple


def _ranking_key(suspect: Dict[str, Any]) -> Tuple[float, int, str]:
    """Order suspects exactly as ExplainableRCA does: score desc, evidence
    count desc, service name asc."""
    return (
        -float(suspect.get("hypothesis_score", 0.0) or 0.0),
        -len(suspect.get("evidence", []) or []),
        str(suspect.get("service", "")),
    )


def _with_ranks(suspects: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    ordered = sorted((dict(s) for s in suspects), key=_ranking_key)
    for index, item in enumerate(ordered, 1):
        item["rank"] = index
    return ordered


def corrupt_ranking(
    suspects: List[Dict[str, Any]],
    level: float,
    seed: int,
    trial_index: int = 0,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Return (possibly corrupted ranking, corruption record).

    The record always states whether corruption was applied, the original and
    resulting top suspect, and whether the top-1 hypothesis was preserved —
    enough for the evaluation layer to separate injected corruption from
    measured RCA accuracy.
    """
    ordered = _with_ranks(suspects)
    record: Dict[str, Any] = {
        "method": "bernoulli_score_reassignment",
        "level": float(level),
        "seed": int(seed),
        "trial_index": int(trial_index),
        "applied": False,
        "signal_permutation": None,
        "original_top": ordered[0]["service"] if ordered else None,
        "corrupted_top": ordered[0]["service"] if ordered else None,
        "top1_preserved": True,
    }

    if not ordered or level <= 0.0 or len(ordered) < 2:
        return ordered, record

    rng = random.Random(f"{seed}:{level}:{trial_index}")
    if rng.random() >= float(level):
        return ordered, record

    # Corruption triggered: reassign (score, uncertainty) signals so that the
    # service the RCA ranked first no longer holds the top signal.
    signals = [
        (float(s.get("hypothesis_score", 0.0) or 0.0),
         float(s.get("uncertainty", 0.5) or 0.5))
        for s in ordered
    ]
    if len(signals) == 2:
        signals = [signals[1], signals[0]]
    else:
        top_signal = signals.pop(0)
        rng.shuffle(signals)
        insert_at = rng.randint(1, len(signals))
        signals.insert(insert_at, top_signal)

    corrupted = []
    for suspect, (score, uncertainty) in zip(ordered, signals):
        item = dict(suspect)
        item["hypothesis_score"] = round(score, 4)
        item["uncertainty"] = round(uncertainty, 4)
        corrupted.append(item)

    result = _with_ranks(corrupted)
    result_by_service = {item["service"]: item for item in result}
    record.update(
        {
            "applied": True,
            "signal_permutation": {
                suspect["service"]: {
                    "score_from": suspect.get("hypothesis_score"),
                    "score_to": (result_by_service.get(suspect["service"]) or {}).get(
                        "hypothesis_score"
                    ),
                }
                for suspect in ordered
            },
            "corrupted_top": result[0]["service"],
            "top1_preserved": result[0]["service"] == record["original_top"],
        }
    )
    return result, record
