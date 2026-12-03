from datetime import datetime, timezone
from typing import Any, Dict, Optional

from src.services.control.models import ExperimentMetrics


class ExperimentEvaluator:
    """Evaluates pre- vs post-intervention metrics under comparable workload conditions.

    The evaluator is deliberately skeptical:
    - it refuses to call a workload comparable when the offered load changed materially;
    - it treats lower latency with lower goodput / higher errors as an artifact, not proof;
    - it separates a real critical-traffic regression from a low-priority shedding budget.
    """

    WORKLOAD_TOLERANCE_RATIO = 0.25

    @staticmethod
    def _utcnow() -> str:
        return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    def evaluate(
        self,
        pre: ExperimentMetrics,
        post: ExperimentMetrics,
        intervention_cost: float = 0.0,
        allowed_shed_fraction: float = 0.0,
    ) -> Dict[str, Any]:
        # 1. Workload comparability check (offered load, not achieved goodput)
        base_rps = max(pre.workload_rps, post.workload_rps, 1.0)
        workload_diff_ratio = abs(post.workload_rps - pre.workload_rps) / base_rps
        workload_comparable = (
            pre.workload_rps > 0.0
            and post.workload_rps > 0.0
            and workload_diff_ratio <= self.WORKLOAD_TOLERANCE_RATIO
        )

        # 2. Core metric deltas
        goodput_base = max(pre.goodput_rps, 1e-6)
        goodput_delta_pct = (
            ((post.goodput_rps - pre.goodput_rps) / goodput_base) * 100.0
            if pre.goodput_rps > 0
            else 0.0
        )
        critical_success_delta = post.critical_request_success_rate - pre.critical_request_success_rate

        p95_base = max(pre.p95_latency_ms, 1e-6)
        p95_delta_pct = (
            ((post.p95_latency_ms - pre.p95_latency_ms) / p95_base) * 100.0
            if pre.p95_latency_ms > 0
            else 0.0
        )
        p99_base = max(pre.p99_latency_ms, 1e-6)
        p99_delta_pct = (
            ((post.p99_latency_ms - pre.p99_latency_ms) / p99_base) * 100.0
            if pre.p99_latency_ms > 0
            else 0.0
        )
        error_rate_delta = post.error_rate - pre.error_rate
        rejected_delta = post.rejected_requests - pre.rejected_requests
        rejected_fraction = (
            post.rejected_requests / post.request_count if post.request_count > 0 else 0.0
        )

        pre_downstream = (
            sum(pre.downstream_health.values()) / len(pre.downstream_health)
            if pre.downstream_health
            else 1.0
        )
        post_downstream = (
            sum(post.downstream_health.values()) / len(post.downstream_health)
            if post.downstream_health
            else pre_downstream
        )
        downstream_health_delta = post_downstream - pre_downstream

        shed_budget = max(0.0, min(1.0, allowed_shed_fraction))
        rejected_excess = max(0.0, rejected_fraction - (shed_budget + 0.05))

        # 3. Collateral impact (0 = none, 1 = severe)
        collateral = 0.0
        if critical_success_delta < -0.005:
            collateral += min(0.55, abs(critical_success_delta) * 8.0)
        if downstream_health_delta < -0.03:
            collateral += min(0.25, abs(downstream_health_delta) * 2.0)
        if goodput_delta_pct < -max(10.0, shed_budget * 100.0):
            collateral += min(0.25, abs(goodput_delta_pct) / 200.0)
        if error_rate_delta > 0.01:
            collateral += min(0.25, error_rate_delta * 2.0)
        if rejected_excess > 0.0:
            collateral += min(0.25, rejected_excess * 2.0)
        collateral = round(min(1.0, collateral), 4)

        # 4. Latency-only artifact:
        # Improved latency does NOT prove root cause if goodput collapsed, critical requests failed,
        # downstream health dropped, or error rate worsened.
        latency_improved = p95_delta_pct <= -10.0
        goodput_or_errors_worsened = (
            goodput_delta_pct < -max(8.0, shed_budget * 100.0)
            or error_rate_delta > 0.01
            or critical_success_delta < -0.01
            or downstream_health_delta < -0.03
        )
        latency_only_artifact = bool(latency_improved and goodput_or_errors_worsened)

        # 5. Effectiveness score in [0, 1]. 0.50 is neutral.
        score = 0.50
        # Goodput: allow the declared low-priority shedding budget, then penalise.
        if goodput_delta_pct >= 0:
            score += min(0.20, goodput_delta_pct / 100.0)
        else:
            excess_goodput_loss = max(0.0, abs(goodput_delta_pct) - shed_budget * 100.0)
            score -= min(0.30, excess_goodput_loss / 200.0)
        # Critical success preservation/improvement receives the strongest weight.
        if critical_success_delta >= 0:
            score += min(0.18, critical_success_delta * 2.0)
        else:
            score += max(-0.45, critical_success_delta * 8.0)
        # Error rate reduction
        score += max(-0.25, min(0.20, -error_rate_delta * 2.5))
        # Latency improvement, only if not a latency-only artifact
        if not latency_only_artifact:
            score += max(-0.08, min(0.10, -p95_delta_pct / 250.0))
        else:
            score -= 0.25
        # Downstream health
        score += max(-0.15, min(0.10, downstream_health_delta * 0.5))
        # Rejected-request excess and collateral
        score -= rejected_excess * 0.5
        score -= collateral * 0.35
        # Explicit cost (duration / intervention footprint)
        score -= min(0.05, max(0.0, intervention_cost) * 0.05)
        effectiveness_score = round(max(0.0, min(1.0, score)), 4)

        critical_preserved = post.critical_request_success_rate >= max(
            0.95, pre.critical_request_success_rate - 0.02
        )

        if not workload_comparable:
            verdict = "inconclusive"
        elif latency_only_artifact:
            verdict = "artifact"
        elif (
            collateral >= 0.30
            or critical_success_delta < -0.02
            or effectiveness_score < 0.30
        ):
            verdict = "harmful"
        elif effectiveness_score >= 0.58 and critical_preserved:
            verdict = "effective"
        elif effectiveness_score < 0.45:
            verdict = "ineffective"
        else:
            verdict = "inconclusive"

        return {
            "evaluated_at": self._utcnow(),
            "workload_comparable": workload_comparable,
            "workload_diff_ratio": round(workload_diff_ratio, 4),
            "offered_rps_pre": pre.workload_rps,
            "offered_rps_post": post.workload_rps,
            "goodput_delta_pct": round(goodput_delta_pct, 2),
            "critical_success_delta": round(critical_success_delta, 4),
            "critical_preserved": critical_preserved,
            "p95_latency_delta_pct": round(p95_delta_pct, 2),
            "p99_latency_delta_pct": round(p99_delta_pct, 2),
            "error_rate_delta": round(error_rate_delta, 4),
            "recovery_time_seconds": round(post.recovery_time_seconds, 2),
            "downstream_health_delta": round(downstream_health_delta, 4),
            "rejected_requests_delta": rejected_delta,
            "rejected_fraction": round(rejected_fraction, 4),
            "allowed_shed_fraction": round(shed_budget, 4),
            "rejected_excess": round(rejected_excess, 4),
            "collateral_impact": collateral,
            "intervention_duration_seconds": round(post.duration_seconds, 2),
            "intervention_cost": round(intervention_cost, 4),
            "latency_only_artifact": latency_only_artifact,
            "effectiveness_score": effectiveness_score,
            "verdict": verdict,
            "method": "goodput + critical success + error + p95/p99 + downstream + rejected + collateral",
            "root_cause_conclusion": (
                "not_established"
                if latency_only_artifact or verdict != "effective"
                else "intervention_effective_not_proof_of_root_cause"
            ),
        }
