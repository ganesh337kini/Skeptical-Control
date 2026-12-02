import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from src.services.control.models import HypothesisState


class BeliefManager:
    """Manages hypothesis states and statistically justified Beta-Bernoulli belief updates.

    Uncalibrated RCA scores are treated only as weak prior ordering signals, never as
    calibrated probabilities. Each hypothesis begins with a conservative Beta(alpha_0, beta_0)
    prior with effective prior sample size N_0 = 4.0 and prior mean bounded to [0.10, 0.70].

    A belief update is only a statement about the observed intervention outcome under a
    comparable workload. It is not a posterior probability that the service is the root cause.
    """

    PRIOR_STRENGTH = 4.0
    EXPLORATION_C = 0.35
    PRIOR_MEAN_MIN = 0.10
    PRIOR_MEAN_MAX = 0.70

    @staticmethod
    def _utcnow() -> str:
        return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    @staticmethod
    def _beta_stats(alpha: float, beta: float) -> Dict[str, float]:
        total = alpha + beta
        mean = alpha / total
        variance = (alpha * beta) / ((total**2) * (total + 1.0))
        std = math.sqrt(max(0.0, variance))
        ci_low = max(0.0, round(mean - 1.96 * std, 4))
        ci_high = min(1.0, round(mean + 1.96 * std, 4))
        # Normalized uncertainty on [0, 1] scaled from Beta std (max std for Beta is 0.5)
        uncertainty = min(1.0, round(std * 2.5, 4))
        return {
            "mean": round(mean, 4),
            "std": round(std, 4),
            "ci_low": ci_low,
            "ci_high": ci_high,
            "uncertainty": uncertainty,
        }

    def initialize_hypotheses(
        self,
        suspects: List[Dict[str, Any]],
        service_priorities: Optional[Dict[str, float]] = None,
    ) -> List[HypothesisState]:
        hypotheses: List[HypothesisState] = []
        priorities = service_priorities or {}
        for suspect in suspects:
            service = str(suspect.get("service", "")).strip()
            if not service:
                continue
            raw_score = float(suspect.get("hypothesis_score", 0.0) or 0.0)
            raw_score = max(0.0, min(1.0, raw_score))
            rca_uncertainty = float(suspect.get("uncertainty", 0.5) or 0.5)
            rca_uncertainty = max(0.0, min(1.0, rca_uncertainty))

            # Conservative prior mean: never trust raw_score as a calibrated probability.
            prior_mean = 0.15 + 0.55 * raw_score * (1.0 - 0.5 * rca_uncertainty)
            prior_mean = max(self.PRIOR_MEAN_MIN, min(self.PRIOR_MEAN_MAX, prior_mean))
            alpha = round(self.PRIOR_STRENGTH * prior_mean, 4)
            beta = round(self.PRIOR_STRENGTH * (1.0 - prior_mean), 4)
            stats = self._beta_stats(alpha, beta)
            priority = float(priorities.get(service, 0.5) or 0.0)

            initial_history = {
                "at": self._utcnow(),
                "step": 0,
                "event": "initialized",
                "alpha": alpha,
                "beta": beta,
                "mean": stats["mean"],
                "uncertainty": stats["uncertainty"],
                "ci_low": stats["ci_low"],
                "ci_high": stats["ci_high"],
                "ranking_score": round(raw_score, 4),
                "note": "RCA score is a ranking weight, not a calibrated probability.",
            }

            hypotheses.append(
                HypothesisState(
                    service=service,
                    evidence=list(suspect.get("evidence", [])),
                    initial_score=round(raw_score, 4),
                    uncertainty=stats["uncertainty"],
                    alpha=alpha,
                    beta=beta,
                    updated_belief=stats["mean"],
                    belief_ci_low=stats["ci_low"],
                    belief_ci_high=stats["ci_high"],
                    status="untested",
                    ranking_score=round(raw_score, 4),
                    prior_mean=round(prior_mean, 4),
                    service_priority=max(0.0, min(1.0, priority)),
                    belief_history=[initial_history],
                )
            )
        return hypotheses

    def update_belief(
        self,
        hypothesis: HypothesisState,
        effectiveness_score: float,
        evidence_weight: float = 2.0,
        intervention_record: Optional[Dict[str, Any]] = None,
        outcome_record: Optional[Dict[str, Any]] = None,
        mark_refuted_below: float = 0.30,
        step: int = 1,
        update_valid: bool = True,
        invalid_reason: Optional[str] = None,
    ) -> HypothesisState:
        """Update Beta(alpha, beta) posterior from a bounded intervention outcome.

        Invalid updates (unsafe, non-comparable, executor failure) are refused rather than
        silently folded into the posterior. The refusal is recorded in the hypothesis history.
        """
        y = float(effectiveness_score)
        if y != y:
            raise ValueError("effectiveness_score must not be NaN")
        y = max(0.0, min(1.0, y))
        w = max(0.1, min(3.0, float(evidence_weight)))

        outcomes = list(hypothesis.observed_outcomes)
        if outcome_record is not None:
            outcomes.append(outcome_record)
        history = list(hypothesis.prior_intervention_history)
        if intervention_record is not None:
            history.append(intervention_record)
        belief_history = list(hypothesis.belief_history)

        if not update_valid:
            belief_history.append(
                {
                    "at": self._utcnow(),
                    "step": step,
                    "event": "update_refused",
                    "reason": invalid_reason or "unsupported evidence",
                    "alpha": hypothesis.alpha,
                    "beta": hypothesis.beta,
                    "mean": hypothesis.updated_belief,
                    "effectiveness_score": round(y, 4),
                    "evidence_weight": 0.0,
                }
            )
            return hypothesis.model_copy(
                update={
                    "prior_intervention_history": history,
                    "observed_outcomes": outcomes,
                    "belief_history": belief_history,
                }
            )

        new_alpha = round(hypothesis.alpha + w * y, 4)
        new_beta = round(hypothesis.beta + w * (1.0 - y), 4)
        stats = self._beta_stats(new_alpha, new_beta)

        status = hypothesis.status
        if y < mark_refuted_below and len(outcomes) >= 1 and stats["mean"] < 0.48:
            status = "refuted"
        elif y >= 0.55 and stats["mean"] >= 0.55:
            status = "supported"
        else:
            status = "testing"

        belief_history.append(
            {
                "at": self._utcnow(),
                "step": step,
                "event": "updated",
                "alpha": new_alpha,
                "beta": new_beta,
                "mean": stats["mean"],
                "uncertainty": stats["uncertainty"],
                "ci_low": stats["ci_low"],
                "ci_high": stats["ci_high"],
                "effectiveness_score": round(y, 4),
                "evidence_weight": round(w, 4),
                "verdict": (outcome_record or {}).get("verdict"),
            }
        )

        return hypothesis.model_copy(
            update={
                "alpha": new_alpha,
                "beta": new_beta,
                "updated_belief": stats["mean"],
                "uncertainty": stats["uncertainty"],
                "belief_ci_low": stats["ci_low"],
                "belief_ci_high": stats["ci_high"],
                "prior_intervention_history": history,
                "observed_outcomes": outcomes,
                "belief_history": belief_history,
                "status": status,
            }
        )

    def select_candidate(
        self,
        hypotheses: List[HypothesisState],
        service_priorities: Optional[Dict[str, float]] = None,
        exclude_services: Optional[List[str]] = None,
    ) -> Optional[HypothesisState]:
        """Select next hypothesis using UCB + independent service impact priority."""
        excluded = set(exclude_services or [])
        priorities = service_priorities or {}
        eligible = [
            h
            for h in hypotheses
            if h.service not in excluded and h.status not in ("refuted", "abstained")
        ]
        if not eligible:
            return None

        def ucb_key(h: HypothesisState) -> tuple:
            impact = float(priorities.get(h.service, h.service_priority or 0.5))
            # UCB: posterior mean + exploration bonus proportional to uncertainty + impact priority
            score = h.updated_belief + self.EXPLORATION_C * h.uncertainty + 0.25 * impact
            return (round(score, 6), -len(h.prior_intervention_history), h.service)

        return max(eligible, key=ucb_key)
