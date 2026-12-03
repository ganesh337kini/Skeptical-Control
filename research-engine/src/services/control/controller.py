from copy import deepcopy
from datetime import datetime
import inspect
from typing import Any, Awaitable, Callable, Dict, List, Optional, Union

from src.services.control.belief import BeliefManager
from src.services.control.evaluator import ExperimentEvaluator
from src.services.control.mitigation_executor import (
    MitigationExecutionError,
    MitigationExecutor,
)
from src.services.control.models import (
    ActionType,
    ControllerDecision,
    ExperimentMetrics,
    HypothesisState,
    MitigationAction,
    SafetyConstraints,
)
from src.services.control.safety import SafetyEngine
from src.services.control.testbed_client import TestbedError


class SkepticalController:
    """Uncertainty-aware controller that tests RCA hypotheses via bounded interventions."""

    SHED_STEP_PCT = 10.0

    def __init__(
        self,
        belief_manager: Optional[BeliefManager] = None,
        executor: Optional[MitigationExecutor] = None,
        safety: Optional[SafetyEngine] = None,
        evaluator: Optional[ExperimentEvaluator] = None,
    ):
        self.beliefs = belief_manager or BeliefManager()
        self.executor = executor or MitigationExecutor()
        self.safety = safety or SafetyEngine()
        self.evaluator = evaluator or ExperimentEvaluator()

    def _utcnow(self) -> str:
        return datetime.utcnow().isoformat() + "Z"

    def select_intervention(
        self,
        hypothesis: HypothesisState,
        available_actions: List[ActionType],
        constraints: SafetyConstraints,
        previous_shed_pct: Optional[float] = None,
    ) -> Optional[MitigationAction]:
        if not available_actions:
            return None

        # Start with controlled traffic shedding if permitted, else retry_control, else concurrency_control
        preferred_order = [
            ActionType.TRAFFIC_SHEDDING,
            ActionType.RETRY_CONTROL,
            ActionType.CONCURRENCY_CONTROL,
        ]
        chosen_type = next((a for a in preferred_order if a in available_actions), available_actions[0])

        if chosen_type == ActionType.TRAFFIC_SHEDDING:
            next_pct = (
                min(constraints.max_intervention_pct, previous_shed_pct + self.SHED_STEP_PCT)
                if previous_shed_pct is not None
                else min(constraints.max_intervention_pct, self.SHED_STEP_PCT)
            )
            return MitigationAction(
                action_type=ActionType.TRAFFIC_SHEDDING,
                target_service=hypothesis.service,
                parameters={
                    "shed_percentage": round(next_pct, 1),
                    "target_priority": "low",
                    "preserve_critical": True,
                    "expiry_seconds": min(60, constraints.max_experiment_duration_seconds),
                },
                expected_effect={
                    "p95_latency_change": "decrease by 15-35%",
                    "error_rate_change": "decrease",
                    "critical_request_success": "preserved >= 98%",
                    "hypothesis_check": f"If {hypothesis.service} is the bottleneck, bounded low-priority shedding should reduce saturation without harming critical requests.",
                },
            )

        if chosen_type == ActionType.RETRY_CONTROL:
            return MitigationAction(
                action_type=ActionType.RETRY_CONTROL,
                target_service=hypothesis.service,
                parameters={
                    "max_retries": 1,
                    "backoff_ms": 200,
                    "jitter_ms": 50,
                    "prevent_amplification": True,
                },
                expected_effect={
                    "error_rate_change": "decrease retry storm amplification",
                    "p95_latency_change": "stabilize tail latency",
                    "critical_request_success": "preserved >= 98%",
                    "hypothesis_check": f"If {hypothesis.service} is suffering from retry amplification, capping retries should relieve downstream load.",
                },
            )

        return MitigationAction(
            action_type=ActionType.CONCURRENCY_CONTROL,
            target_service=hypothesis.service,
            parameters={
                "max_concurrent_requests": 40,
                "queue_limit": 20,
                "preserve_critical_capacity": True,
            },
            expected_effect={
                "p99_latency_change": "bound queue growth",
                "goodput_change": "stabilize throughput",
                "critical_request_success": "preserved >= 98%",
                "hypothesis_check": f"If {hypothesis.service} is overloaded by unbounded concurrency, capping in-flight requests should prevent queue collapse.",
            },
        )

    def _decide(
        self,
        hypothesis: HypothesisState,
        action: MitigationAction,
        evaluation: Dict[str, Any],
        safety_ok: bool,
        safety_violations: List[str],
        all_hypotheses: List[HypothesisState],
        constraints: SafetyConstraints,
    ) -> tuple[ControllerDecision, str, bool]:
        """Return (decision, reasoning, should_rollback)."""
        if not safety_ok:
            return (
                ControllerDecision.ROLLBACK,
                f"Safety violation triggered automatic rollback: {'; '.join(safety_violations)}",
                True,
            )

        if evaluation["latency_only_artifact"]:
            other_candidates = [
                h for h in all_hypotheses
                if h.service != hypothesis.service and h.status not in ("refuted", "abstained")
            ]
            if other_candidates:
                return (
                    ControllerDecision.TEST_NEXT_HYPOTHESIS,
                    f"Latency improved on {hypothesis.service}, but goodput/errors worsened (latency-only artifact). Rolling back and testing next hypothesis.",
                    True,
                )
            return (
                ControllerDecision.ROLLBACK,
                f"Latency-only artifact detected on {hypothesis.service} with no healthier alternative; rolling back.",
                True,
            )

        if evaluation["verdict"] == "harmful":
            other_candidates = [
                h for h in all_hypotheses
                if h.service != hypothesis.service and h.status not in ("refuted", "abstained")
            ]
            if other_candidates:
                return (
                    ControllerDecision.TEST_NEXT_HYPOTHESIS,
                    f"Intervention on {hypothesis.service} was harmful or ineffective (effectiveness={evaluation['effectiveness_score']:.2f}). Rolling back and switching hypothesis.",
                    True,
                )
            return (
                ControllerDecision.ROLLBACK,
                f"Intervention on {hypothesis.service} was harmful (effectiveness={evaluation['effectiveness_score']:.2f}); rolling back.",
                True,
            )

        # An ineffective intervention must never be escalated. Retry another hypothesis,
        # or gather one more comparable trial before abstaining.
        if evaluation["verdict"] == "ineffective":
            other_candidates = [
                h for h in all_hypotheses
                if h.service != hypothesis.service and h.status not in ("refuted", "abstained")
            ]
            if other_candidates:
                return (
                    ControllerDecision.TEST_NEXT_HYPOTHESIS,
                    f"Intervention on {hypothesis.service} was ineffective (effectiveness={evaluation['effectiveness_score']:.2f}). Rolling back and testing the next hypothesis instead of escalating.",
                    True,
                )
            if len(hypothesis.prior_intervention_history) >= 2:
                return (
                    ControllerDecision.ABSTAIN,
                    f"Repeated interventions on {hypothesis.service} remained ineffective (effectiveness={evaluation['effectiveness_score']:.2f}); rolling back and abstaining.",
                    True,
                )
            return (
                ControllerDecision.GATHER_MORE_EVIDENCE,
                f"Intervention on {hypothesis.service} was ineffective (effectiveness={evaluation['effectiveness_score']:.2f}); rolling back rather than escalating, and gathering one more comparable trial.",
                True,
            )

        if not evaluation["workload_comparable"] or evaluation["verdict"] == "inconclusive":
            if len(hypothesis.prior_intervention_history) >= 2:
                other_candidates = [
                    h for h in all_hypotheses
                    if h.service != hypothesis.service and h.status not in ("refuted", "abstained")
                ]
                if other_candidates:
                    return (
                        ControllerDecision.TEST_NEXT_HYPOTHESIS,
                        f"Evidence for {hypothesis.service} remains inconclusive after repeated trials; rolling back and testing next suspect.",
                        True,
                    )
                return (
                    ControllerDecision.ABSTAIN,
                    f"Evidence remains inconclusive (workload_comparable={evaluation['workload_comparable']}, effectiveness={evaluation['effectiveness_score']:.2f}); abstaining rather than guessing.",
                    True,
                )
            return (
                ControllerDecision.GATHER_MORE_EVIDENCE,
                f"Measurements inconclusive or workload not comparable (diff={evaluation['workload_diff_ratio']:.1%}); rolling back and gathering more evidence.",
                True,
            )

        # Effective intervention! Decide between KEEP and INCREASE_CAUTIOUSLY.
        if action.action_type == ActionType.TRAFFIC_SHEDDING:
            current_pct = float(action.parameters.get("shed_percentage", 10.0))
            if current_pct < constraints.max_intervention_pct and hypothesis.updated_belief < 0.78:
                return (
                    ControllerDecision.INCREASE_CAUTIOUSLY,
                    f"Bounded {current_pct:.0f}% shedding on {hypothesis.service} improved system (effectiveness={evaluation['effectiveness_score']:.2f}, belief={hypothesis.updated_belief:.2f}); safe to increase cautiously.",
                    False,
                )

        return (
            ControllerDecision.KEEP,
            f"Intervention on {hypothesis.service} improved system metrics (effectiveness={evaluation['effectiveness_score']:.2f}, belief={hypothesis.updated_belief:.2f}) with all safety checks passing.",
            False,
        )

    def run_step(
        self,
        *,
        experiment_id: str,
        hypotheses: List[HypothesisState],
        pre_metrics: ExperimentMetrics,
        post_metrics_fn: Callable[[MitigationAction, HypothesisState], ExperimentMetrics],
        service_priorities: Optional[Dict[str, float]] = None,
        available_actions: Optional[List[ActionType]] = None,
        constraints: Optional[SafetyConstraints] = None,
        environment_mode: str = "isolated",
        workload_details: Optional[Dict[str, Any]] = None,
        exclude_services: Optional[List[str]] = None,
        previous_shed_pct: Optional[float] = None,
        flags: Optional[Dict[str, bool]] = None,
    ) -> Dict[str, Any]:
        cfg = constraints or self.safety.constraints
        fl = flags or {}
        use_safety = fl.get("use_safety_checks", True)
        use_rollback = fl.get("use_rollback", True)
        use_belief_updates = fl.get("use_belief_updates", True)
        unsafe_simulation = (not use_safety) or (not use_rollback)
        actions = available_actions or [
            ActionType.TRAFFIC_SHEDDING,
            ActionType.RETRY_CONTROL,
            ActionType.CONCURRENCY_CONTROL,
        ]
        initial_hypotheses = deepcopy([h.model_dump() for h in hypotheses])

        # Step 2: Select candidate hypothesis
        if fl.get("use_ucb_selection", True):
            candidate = self.beliefs.select_candidate(
                hypotheses,
                service_priorities=service_priorities,
                exclude_services=exclude_services,
            )
        else:
            # Ablation: trust the RCA ranking order directly instead of UCB.
            excluded = set(exclude_services or [])
            eligible = [
                h
                for h in hypotheses
                if h.service not in excluded and h.status not in ("refuted", "abstained")
            ]
            candidate = (
                max(
                    eligible,
                    key=lambda h: (
                        h.initial_score,
                        -len(h.prior_intervention_history),
                        h.service,
                    ),
                )
                if eligible
                else None
            )
        if candidate is None:
            for h in hypotheses:
                if h.status == "untested":
                    h.status = "abstained"
            return {
                "timestamp": self._utcnow(),
                "selected_hypothesis": None,
                "selected_mitigation": None,
                "intervention_parameters": None,
                "expected_outcome": None,
                "observed_outcome": None,
                "updated_belief_state": [h.model_dump() for h in hypotheses],
                "decision": ControllerDecision.ABSTAIN.value,
                "reasoning": "No viable or untested hypothesis remains; controller abstains.",
                "rollback_status": {"rolled_back": False, "reason": "No intervention applied"},
                "safety_events": list(self.safety.safety_events),
                "audit_log": list(self.safety.audit_log),
                "reproducibility": {
                    "initial_hypothesis_state": initial_hypotheses,
                    "workload_details": workload_details or {},
                    "final_decision": ControllerDecision.ABSTAIN.value,
                },
            }

        # Step 3 & 4: Select permitted intervention & predict expected effect
        action = self.select_intervention(
            candidate,
            actions,
            cfg,
            previous_shed_pct=previous_shed_pct,
        )
        if action is None:
            return {
                "timestamp": self._utcnow(),
                "selected_hypothesis": candidate.model_dump(),
                "selected_mitigation": None,
                "intervention_parameters": None,
                "expected_outcome": None,
                "observed_outcome": None,
                "updated_belief_state": [h.model_dump() for h in hypotheses],
                "decision": ControllerDecision.ABSTAIN.value,
                "reasoning": "No permitted mitigation actions available; controller abstains.",
                "rollback_status": {"rolled_back": False, "reason": "No permitted action"},
                "safety_events": list(self.safety.safety_events),
                "audit_log": list(self.safety.audit_log),
                "reproducibility": {
                    "initial_hypothesis_state": initial_hypotheses,
                    "workload_details": workload_details or {},
                    "final_decision": ControllerDecision.ABSTAIN.value,
                },
            }

        # Step 5 & 6: Pre-flight safety validation and apply intervention
        if use_safety:
            pre_ok, pre_violations = self.safety.validate_pre_intervention(
                action,
                experiment_id=experiment_id,
                environment_mode=environment_mode,
                constraints=cfg,
                known_services=getattr(self.executor, "known_services", None),
            )
        else:
            pre_ok, pre_violations = True, []
        if not pre_ok:
            return {
                "timestamp": self._utcnow(),
                "selected_hypothesis": candidate.model_dump(),
                "selected_mitigation": action.action_type.value,
                "intervention_parameters": action.parameters,
                "expected_outcome": action.expected_effect,
                "observed_outcome": None,
                "updated_belief_state": [h.model_dump() for h in hypotheses],
                "decision": ControllerDecision.ABSTAIN.value,
                "reasoning": f"Pre-intervention safety check blocked action: {'; '.join(pre_violations)}",
                "rollback_status": {"rolled_back": False, "reason": "Blocked before execution"},
                "safety_events": list(self.safety.safety_events),
                "audit_log": list(self.safety.audit_log),
                "reproducibility": {
                    "initial_hypothesis_state": initial_hypotheses,
                    "selected_action": action.model_dump(),
                    "workload_details": workload_details or {},
                    "safety_violations": pre_violations,
                    "final_decision": ControllerDecision.ABSTAIN.value,
                },
            }

        try:
            apply_record = self.executor.apply(action, environment_id=experiment_id)
        except MitigationExecutionError as exc:
            self.safety.record_executor_failure(
                experiment_id,
                f"Executor failed to apply {action.action_type.value} to {action.target_service}: {exc}",
                {"action": action.model_dump(), "executor_record": exc.record},
            )
            return {
                "timestamp": self._utcnow(),
                "selected_hypothesis": candidate.model_dump(),
                "selected_mitigation": action.action_type.value,
                "intervention_parameters": action.parameters,
                "expected_outcome": action.expected_effect,
                "observed_outcome": None,
                "updated_belief_state": [h.model_dump() for h in hypotheses],
                "decision": ControllerDecision.ROLLBACK.value,
                "reasoning": f"Executor failure before measurement: {exc}. Belief update refused and rollback attempted.",
                "rollback_status": {
                    "rolled_back": True,
                    "reason": "Executor failure; prior configuration restored",
                    "restored_config": (exc.record or {}).get("previous_config"),
                    "error": str(exc),
                },
                "safety_events": list(self.safety.safety_events),
                "audit_log": list(self.safety.audit_log),
                "reproducibility": {
                    "initial_hypothesis_state": initial_hypotheses,
                    "selected_action": action.model_dump(),
                    "executor_failure": str(exc),
                    "executor_record": exc.record,
                    "workload_details": workload_details or {},
                    "belief_update": {"refused": True, "reason": "executor failure"},
                    "final_decision": ControllerDecision.ROLLBACK.value,
                },
            }
        previous_config = apply_record.get("previous_config")

        # Step 7 & 8: Run comparable workload and collect post-intervention measurements
        try:
            post_metrics = post_metrics_fn(action, candidate)
        except (TestbedError, RuntimeError, ValueError) as exc:
            self.safety.record_executor_failure(
                experiment_id,
                f"Post-intervention workload/telemetry failed: {exc}",
                {"action": action.model_dump()},
            )
            restore_record: Optional[Dict[str, Any]] = None
            try:
                restore_record = self.executor.restore(action.target_service, previous_config)
                self.safety.record_rollback(
                    experiment_id,
                    "Measurement failure rollback completed",
                    {"target_service": action.target_service, "restore": restore_record},
                )
            except MitigationExecutionError as restore_exc:
                self.safety.record_executor_failure(
                    experiment_id,
                    f"Rollback after measurement failure also failed: {restore_exc}",
                    {"target_service": action.target_service, "executor_record": restore_exc.record},
                )
            return {
                "timestamp": self._utcnow(),
                "selected_hypothesis": candidate.model_dump(),
                "selected_mitigation": action.action_type.value,
                "intervention_parameters": action.parameters,
                "expected_outcome": action.expected_effect,
                "observed_outcome": {"executor": apply_record},
                "updated_belief_state": [h.model_dump() for h in hypotheses],
                "decision": ControllerDecision.ROLLBACK.value,
                "reasoning": f"Post-intervention measurement failed: {exc}. Rolled back and refused belief update.",
                "rollback_status": {
                    "rolled_back": restore_record is not None,
                    "reason": "Measurement failure",
                    "restored_config": (restore_record or {}).get("restored_config"),
                    "error": str(exc),
                },
                "safety_events": list(self.safety.safety_events),
                "audit_log": list(self.safety.audit_log),
                "reproducibility": {
                    "initial_hypothesis_state": initial_hypotheses,
                    "selected_action": action.model_dump(),
                    "config_before": previous_config,
                    "config_after": apply_record.get("applied_config"),
                    "executor_record": apply_record,
                    "workload_details": workload_details or {},
                    "belief_update": {"refused": True, "reason": "measurement failure"},
                    "final_decision": ControllerDecision.ROLLBACK.value,
                },
            }

        # Step 9: Evaluate effectiveness & collateral impact + safety check
        intervention_cost = (
            float(action.parameters.get("shed_percentage", 10.0)) / 100.0
            if action.action_type == ActionType.TRAFFIC_SHEDDING
            else 0.1
        )
        allowed_shed_fraction = (
            float(action.parameters.get("shed_percentage", 0.0)) / 100.0
            if action.action_type == ActionType.TRAFFIC_SHEDDING
            else 0.0
        )
        evaluation = self.evaluator.evaluate(
            pre_metrics,
            post_metrics,
            intervention_cost=intervention_cost,
            allowed_shed_fraction=allowed_shed_fraction,
        )
        if use_safety:
            post_ok, post_violations = self.safety.check_post_intervention(
                post_metrics,
                experiment_id=experiment_id,
                constraints=cfg,
                evaluation=evaluation,
            )
        else:
            post_ok, post_violations = True, []

        # Step 10: Update hypothesis belief, but only from valid comparable evidence.
        update_valid = (
            evaluation["workload_comparable"]
            and post_ok
            and not evaluation["latency_only_artifact"]
        )
        invalid_reason = None
        if not evaluation["workload_comparable"]:
            invalid_reason = "offered workload was not comparable"
        elif not post_ok:
            invalid_reason = "post-intervention safety violation"
        elif evaluation["latency_only_artifact"]:
            invalid_reason = "latency-only artifact"

        observed_effectiveness = 0.05 if not post_ok else evaluation["effectiveness_score"]
        intervention_record = {
            "at": apply_record["timestamp"],
            "action_type": action.action_type.value,
            "parameters": action.parameters,
            "config_before": previous_config,
            "config_after": apply_record.get("applied_config"),
            "readback_verified": apply_record.get("readback_verified"),
            "revision": apply_record.get("revision"),
        }
        outcome_record = {
            "effectiveness_score": evaluation["effectiveness_score"],
            "observed_effectiveness": observed_effectiveness,
            "verdict": evaluation["verdict"],
            "safety_ok": post_ok,
            "workload_comparable": evaluation["workload_comparable"],
            "latency_only_artifact": evaluation["latency_only_artifact"],
            "accepted": update_valid,
            "invalid_reason": invalid_reason,
        }
        if use_belief_updates:
            updated_candidate = self.beliefs.update_belief(
                candidate,
                effectiveness_score=observed_effectiveness,
                evidence_weight=1.5 if evaluation["workload_comparable"] else 0.1,
                intervention_record=intervention_record,
                outcome_record=outcome_record,
                step=len(candidate.prior_intervention_history) + 1,
                update_valid=update_valid,
                invalid_reason=invalid_reason,
            )
        else:
            # Ablation: freeze beliefs; record the outcome without learning.
            updated_candidate = candidate.model_copy(
                update={
                    "observed_outcomes": candidate.observed_outcomes + [outcome_record],
                    "prior_intervention_history": candidate.prior_intervention_history
                    + [intervention_record],
                }
            )
        updated_list = [
            updated_candidate if h.service == updated_candidate.service else h
            for h in hypotheses
        ]

        # Step 11: Choose decision
        decision, reasoning, should_rollback = self._decide(
            hypothesis=updated_candidate,
            action=action,
            evaluation=evaluation,
            safety_ok=post_ok,
            safety_violations=post_violations,
            all_hypotheses=updated_list,
            constraints=cfg,
        )

        rollback_status: Dict[str, Any] = {"rolled_back": False, "reason": None, "restored_config": None}
        if should_rollback and not use_rollback:
            rollback_status = {
                "rolled_back": False,
                "reason": reasoning,
                "skipped_by_ablation": True,
                "unsafe_simulation": True,
            }
        elif should_rollback:
            try:
                restore_rec = self.executor.restore(action.target_service, previous_config)
                self.safety.record_rollback(
                    experiment_id,
                    reasoning,
                    {
                        "target_service": action.target_service,
                        "restored_config": restore_rec["restored_config"],
                        "readback_verified": restore_rec.get("readback_verified"),
                    },
                )
                rollback_status = {
                    "rolled_back": True,
                    "reason": reasoning,
                    "restored_config": restore_rec["restored_config"],
                    "readback_verified": restore_rec.get("readback_verified"),
                }
            except MitigationExecutionError as exc:
                self.safety.record_executor_failure(
                    experiment_id,
                    f"Rollback failed after decision {decision.value}: {exc}",
                    {"target_service": action.target_service, "executor_record": exc.record},
                )
                rollback_status = {
                    "rolled_back": False,
                    "reason": reasoning,
                    "error": str(exc),
                }

        return {
            "timestamp": self._utcnow(),
            "selected_hypothesis": updated_candidate.model_dump(),
            "selected_mitigation": action.action_type.value,
            "intervention_parameters": action.parameters,
            "expected_outcome": action.expected_effect,
            "observed_outcome": {
                "pre_metrics": pre_metrics.model_dump(),
                "post_metrics": post_metrics.model_dump(),
                "evaluation": evaluation,
                "executor": apply_record,
            },
            "updated_belief_state": [h.model_dump() for h in updated_list],
            "decision": decision.value,
            "reasoning": reasoning,
            "rollback_status": rollback_status,
            "safety_events": list(self.safety.safety_events),
            "audit_log": list(self.safety.audit_log),
            "reproducibility": {
                "initial_hypothesis_state": initial_hypotheses,
                "selected_action": action.model_dump(),
                "config_before": previous_config,
                "config_after": apply_record.get("applied_config"),
                "readback_verified": apply_record.get("readback_verified"),
                "readback_mismatches": apply_record.get("readback_mismatches"),
                "executor_status": apply_record.get("status"),
                "executor_revision": apply_record.get("revision"),
                "restore_status": rollback_status,
                "workload_details": workload_details or {},
                "measurements": {
                    "pre": pre_metrics.model_dump(),
                    "post": post_metrics.model_dump(),
                    "evaluation": evaluation,
                },
                "safety_events": list(self.safety.safety_events),
                "belief_update": {
                    "service": updated_candidate.service,
                    "prior_belief": candidate.updated_belief,
                    "posterior_belief": updated_candidate.updated_belief,
                    "alpha": updated_candidate.alpha,
                    "beta": updated_candidate.beta,
                    "accepted": update_valid,
                    "invalid_reason": invalid_reason,
                },
                "final_decision": decision.value,
            },
            "unsafe_simulation": unsafe_simulation,
            "ablation_flags": dict(fl),
        }

    def run_loop(
        self,
        *,
        experiment_id: str,
        rca_suspects: List[Dict[str, Any]],
        pre_metrics: ExperimentMetrics,
        post_metrics_fn: Callable[[MitigationAction, HypothesisState], ExperimentMetrics],
        service_priorities: Optional[Dict[str, float]] = None,
        available_actions: Optional[List[ActionType]] = None,
        constraints: Optional[SafetyConstraints] = None,
        environment_mode: str = "isolated",
        workload_details: Optional[Dict[str, Any]] = None,
        max_iterations: int = 4,
        flags: Optional[Dict[str, bool]] = None,
    ) -> Dict[str, Any]:
        hypotheses = self.beliefs.initialize_hypotheses(rca_suspects)
        steps: List[Dict[str, Any]] = []
        excluded: List[str] = []
        previous_shed_pct: Optional[float] = None
        started_at = self._utcnow()

        for _ in range(max_iterations):
            step_result = self.run_step(
                experiment_id=experiment_id,
                hypotheses=hypotheses,
                pre_metrics=pre_metrics,
                post_metrics_fn=post_metrics_fn,
                service_priorities=service_priorities,
                available_actions=available_actions,
                constraints=constraints,
                environment_mode=environment_mode,
                workload_details=workload_details,
                exclude_services=excluded,
                previous_shed_pct=previous_shed_pct,
                flags=flags,
            )
            steps.append(step_result)
            hypotheses = [HypothesisState(**h) for h in step_result["updated_belief_state"]]
            decision = ControllerDecision(step_result["decision"])

            if decision == ControllerDecision.INCREASE_CAUTIOUSLY:
                params = step_result.get("intervention_parameters") or {}
                previous_shed_pct = float(params.get("shed_percentage", self.SHED_STEP_PCT))
                continue
            if decision == ControllerDecision.TEST_NEXT_HYPOTHESIS:
                sel = step_result.get("selected_hypothesis") or {}
                if sel.get("service"):
                    excluded.append(sel["service"])
                previous_shed_pct = None
                remaining = [
                    h
                    for h in hypotheses
                    if h.service not in excluded and h.status not in ("refuted", "abstained")
                ]
                if not remaining:
                    step_result["decision"] = ControllerDecision.ABSTAIN.value
                    step_result["reasoning"] = (
                        "All viable hypotheses have been tested and rolled back; "
                        "no intervention is retained. Abstaining rather than guessing."
                    )
                    decision = ControllerDecision.ABSTAIN
                    break
                continue
            if decision == ControllerDecision.GATHER_MORE_EVIDENCE:
                continue
            if decision == ControllerDecision.ROLLBACK:
                current_service = (step_result.get("selected_hypothesis") or {}).get("service")
                remaining = [
                    h
                    for h in hypotheses
                    if h.service != current_service
                    and h.service not in excluded
                    and h.status not in ("refuted", "abstained")
                ]
                if not remaining:
                    step_result["decision"] = ControllerDecision.ABSTAIN.value
                    step_result["reasoning"] = (
                        step_result.get("reasoning", "")
                        + " No viable hypotheses remain; abstaining rather than guessing."
                    ).strip()
                    decision = ControllerDecision.ABSTAIN
            # KEEP, ROLLBACK, or ABSTAIN terminates the loop
            break

        final_step = steps[-1]
        return {
            "experiment_id": experiment_id,
            "environment_mode": environment_mode,
            "started_at": started_at,
            "completed_at": self._utcnow(),
            "iterations": len(steps),
            "steps": steps,
            "final_decision": final_step["decision"],
            "final_reasoning": final_step["reasoning"],
            "selected_hypothesis": final_step["selected_hypothesis"],
            "selected_mitigation": final_step["selected_mitigation"],
            "intervention_parameters": final_step["intervention_parameters"],
            "rollback_status": final_step["rollback_status"],
            "updated_belief_state": final_step["updated_belief_state"],
            "safety_events": final_step["safety_events"],
            "audit_log": final_step["audit_log"],
            "ablation_flags": dict(flags or {}),
            "unsafe_simulation": any(
                bool(s.get("unsafe_simulation")) for s in steps
            ),
        }

    async def run_step_async(
        self,
        *,
        experiment_id: str,
        hypotheses: List[HypothesisState],
        pre_metrics: ExperimentMetrics,
        post_metrics_fn: Callable[[MitigationAction, HypothesisState], Union[ExperimentMetrics, Awaitable[ExperimentMetrics]]],
        service_priorities: Optional[Dict[str, float]] = None,
        available_actions: Optional[List[ActionType]] = None,
        constraints: Optional[SafetyConstraints] = None,
        environment_mode: str = "isolated",
        workload_details: Optional[Dict[str, Any]] = None,
        exclude_services: Optional[List[str]] = None,
        previous_shed_pct: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Async version of run_step for live HTTPX workload measurements."""
        cfg = constraints or self.safety.constraints
        actions = available_actions or [
            ActionType.TRAFFIC_SHEDDING,
            ActionType.RETRY_CONTROL,
            ActionType.CONCURRENCY_CONTROL,
        ]
        initial_hypotheses = deepcopy([h.model_dump() for h in hypotheses])

        candidate = self.beliefs.select_candidate(
            hypotheses,
            service_priorities=service_priorities,
            exclude_services=exclude_services,
        )
        if candidate is None:
            for h in hypotheses:
                if h.status == "untested":
                    h.status = "abstained"
            return {
                "timestamp": self._utcnow(),
                "selected_hypothesis": None,
                "selected_mitigation": None,
                "intervention_parameters": None,
                "expected_outcome": None,
                "observed_outcome": None,
                "updated_belief_state": [h.model_dump() for h in hypotheses],
                "decision": ControllerDecision.ABSTAIN.value,
                "reasoning": "No viable or untested hypothesis remains; controller abstains.",
                "rollback_status": {"rolled_back": False, "reason": "No intervention applied"},
                "safety_events": list(self.safety.safety_events),
                "audit_log": list(self.safety.audit_log),
                "reproducibility": {
                    "initial_hypothesis_state": initial_hypotheses,
                    "workload_details": workload_details or {},
                    "final_decision": ControllerDecision.ABSTAIN.value,
                },
            }

        action = self.select_intervention(candidate, actions, cfg, previous_shed_pct=previous_shed_pct)
        if action is None:
            return {
                "timestamp": self._utcnow(),
                "selected_hypothesis": candidate.model_dump(),
                "selected_mitigation": None,
                "intervention_parameters": None,
                "expected_outcome": None,
                "observed_outcome": None,
                "updated_belief_state": [h.model_dump() for h in hypotheses],
                "decision": ControllerDecision.ABSTAIN.value,
                "reasoning": "No permitted mitigation actions available; controller abstains.",
                "rollback_status": {"rolled_back": False, "reason": "No permitted action"},
                "safety_events": list(self.safety.safety_events),
                "audit_log": list(self.safety.audit_log),
                "reproducibility": {
                    "initial_hypothesis_state": initial_hypotheses,
                    "workload_details": workload_details or {},
                    "final_decision": ControllerDecision.ABSTAIN.value,
                },
            }

        pre_ok, pre_violations = self.safety.validate_pre_intervention(
            action, experiment_id=experiment_id, environment_mode=environment_mode, constraints=cfg
        )
        if not pre_ok:
            return {
                "timestamp": self._utcnow(),
                "selected_hypothesis": candidate.model_dump(),
                "selected_mitigation": action.action_type.value,
                "intervention_parameters": action.parameters,
                "expected_outcome": action.expected_effect,
                "observed_outcome": None,
                "updated_belief_state": [h.model_dump() for h in hypotheses],
                "decision": ControllerDecision.ABSTAIN.value,
                "reasoning": f"Pre-intervention safety check blocked action: {'; '.join(pre_violations)}",
                "rollback_status": {"rolled_back": False, "reason": "Blocked before execution"},
                "safety_events": list(self.safety.safety_events),
                "audit_log": list(self.safety.audit_log),
                "reproducibility": {
                    "initial_hypothesis_state": initial_hypotheses,
                    "selected_action": action.model_dump(),
                    "workload_details": workload_details or {},
                    "safety_violations": pre_violations,
                    "final_decision": ControllerDecision.ABSTAIN.value,
                },
            }

        apply_record = self.executor.apply(action, environment_id=experiment_id)
        previous_config = apply_record["previous_config"]

        maybe_post = post_metrics_fn(action, candidate)
        post_metrics = await maybe_post if inspect.isawaitable(maybe_post) else maybe_post

        intervention_cost = (
            float(action.parameters.get("shed_percentage", 10.0)) / 100.0
            if action.action_type == ActionType.TRAFFIC_SHEDDING
            else 0.1
        )
        evaluation = self.evaluator.evaluate(pre_metrics, post_metrics, intervention_cost=intervention_cost)
        post_ok, post_violations = self.safety.check_post_intervention(
            post_metrics, experiment_id=experiment_id, constraints=cfg
        )

        evidence_weight = 2.0 if evaluation["workload_comparable"] else 0.5
        updated_candidate = self.beliefs.update_belief(
            candidate,
            effectiveness_score=0.10 if not post_ok else evaluation["effectiveness_score"],
            evidence_weight=evidence_weight,
            intervention_record={
                "at": apply_record["timestamp"],
                "action_type": action.action_type.value,
                "parameters": action.parameters,
            },
            outcome_record={
                "effectiveness_score": evaluation["effectiveness_score"],
                "verdict": evaluation["verdict"],
                "safety_ok": post_ok,
                "latency_only_artifact": evaluation["latency_only_artifact"],
            },
        )
        updated_list = [
            updated_candidate if h.service == updated_candidate.service else h
            for h in hypotheses
        ]

        decision, reasoning, should_rollback = self._decide(
            hypothesis=updated_candidate,
            action=action,
            evaluation=evaluation,
            safety_ok=post_ok,
            safety_violations=post_violations,
            all_hypotheses=updated_list,
            constraints=cfg,
        )

        rollback_status: Dict[str, Any] = {"rolled_back": False, "reason": None, "restored_config": None}
        if should_rollback:
            restore_rec = self.executor.restore(action.target_service, previous_config)
            self.safety.log_action(
                "mitigation_rolled_back",
                {"experiment_id": experiment_id, "target_service": action.target_service, "reason": reasoning},
            )
            rollback_status = {
                "rolled_back": True,
                "reason": reasoning,
                "restored_config": restore_rec["restored_config"],
            }

        return {
            "timestamp": self._utcnow(),
            "selected_hypothesis": updated_candidate.model_dump(),
            "selected_mitigation": action.action_type.value,
            "intervention_parameters": action.parameters,
            "expected_outcome": action.expected_effect,
            "observed_outcome": {
                "pre_metrics": pre_metrics.model_dump(),
                "post_metrics": post_metrics.model_dump(),
                "evaluation": evaluation,
            },
            "updated_belief_state": [h.model_dump() for h in updated_list],
            "decision": decision.value,
            "reasoning": reasoning,
            "rollback_status": rollback_status,
            "safety_events": list(self.safety.safety_events),
            "audit_log": list(self.safety.audit_log),
            "reproducibility": {
                "initial_hypothesis_state": initial_hypotheses,
                "selected_action": action.model_dump(),
                "config_before": previous_config,
                "config_after": apply_record["applied_config"],
                "workload_details": workload_details or {},
                "measurements": {
                    "pre": pre_metrics.model_dump(),
                    "post": post_metrics.model_dump(),
                    "evaluation": evaluation,
                },
                "safety_events": list(self.safety.safety_events),
                "belief_update": {
                    "service": updated_candidate.service,
                    "prior_belief": candidate.updated_belief,
                    "posterior_belief": updated_candidate.updated_belief,
                    "alpha": updated_candidate.alpha,
                    "beta": updated_candidate.beta,
                },
                "final_decision": decision.value,
            },
        }

    async def run_loop_async(
        self,
        *,
        experiment_id: str,
        rca_suspects: List[Dict[str, Any]],
        pre_metrics: ExperimentMetrics,
        post_metrics_fn: Callable[[MitigationAction, HypothesisState], Union[ExperimentMetrics, Awaitable[ExperimentMetrics]]],
        service_priorities: Optional[Dict[str, float]] = None,
        available_actions: Optional[List[ActionType]] = None,
        constraints: Optional[SafetyConstraints] = None,
        environment_mode: str = "isolated",
        workload_details: Optional[Dict[str, Any]] = None,
        max_iterations: int = 4,
    ) -> Dict[str, Any]:
        hypotheses = self.beliefs.initialize_hypotheses(rca_suspects)
        steps: List[Dict[str, Any]] = []
        excluded: List[str] = []
        previous_shed_pct: Optional[float] = None

        for _ in range(max_iterations):
            step_result = await self.run_step_async(
                experiment_id=experiment_id,
                hypotheses=hypotheses,
                pre_metrics=pre_metrics,
                post_metrics_fn=post_metrics_fn,
                service_priorities=service_priorities,
                available_actions=available_actions,
                constraints=constraints,
                environment_mode=environment_mode,
                workload_details=workload_details,
                exclude_services=excluded,
                previous_shed_pct=previous_shed_pct,
            )
            steps.append(step_result)
            hypotheses = [HypothesisState(**h) for h in step_result["updated_belief_state"]]
            decision = ControllerDecision(step_result["decision"])

            if decision == ControllerDecision.INCREASE_CAUTIOUSLY:
                params = step_result.get("intervention_parameters") or {}
                previous_shed_pct = float(params.get("shed_percentage", self.SHED_STEP_PCT))
                continue
            if decision == ControllerDecision.TEST_NEXT_HYPOTHESIS:
                sel = step_result.get("selected_hypothesis") or {}
                if sel.get("service"):
                    excluded.append(sel["service"])
                previous_shed_pct = None
                remaining = [
                    h
                    for h in hypotheses
                    if h.service not in excluded and h.status not in ("refuted", "abstained")
                ]
                if not remaining:
                    step_result["decision"] = ControllerDecision.ABSTAIN.value
                    step_result["reasoning"] = (
                        "All viable hypotheses have been tested and rolled back; "
                        "no intervention is retained. Abstaining rather than guessing."
                    )
                    decision = ControllerDecision.ABSTAIN
                    break
                continue
            if decision == ControllerDecision.GATHER_MORE_EVIDENCE:
                continue
            if decision == ControllerDecision.ROLLBACK:
                current_service = (step_result.get("selected_hypothesis") or {}).get("service")
                remaining = [
                    h
                    for h in hypotheses
                    if h.service != current_service
                    and h.service not in excluded
                    and h.status not in ("refuted", "abstained")
                ]
                if not remaining:
                    step_result["decision"] = ControllerDecision.ABSTAIN.value
                    step_result["reasoning"] = (
                        step_result.get("reasoning", "")
                        + " No viable hypotheses remain; abstaining rather than guessing."
                    ).strip()
                    decision = ControllerDecision.ABSTAIN
            break

        final_step = steps[-1]
        return {
            "experiment_id": experiment_id,
            "iterations": len(steps),
            "steps": steps,
            "final_decision": final_step["decision"],
            "final_reasoning": final_step["reasoning"],
            "selected_hypothesis": final_step["selected_hypothesis"],
            "selected_mitigation": final_step["selected_mitigation"],
            "intervention_parameters": final_step["intervention_parameters"],
            "rollback_status": final_step["rollback_status"],
            "updated_belief_state": final_step["updated_belief_state"],
            "safety_events": final_step["safety_events"],
            "audit_log": final_step["audit_log"],
        }
