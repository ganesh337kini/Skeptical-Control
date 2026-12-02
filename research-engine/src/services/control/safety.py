from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from src.services.control.models import (
    ActionType,
    ExperimentMetrics,
    MitigationAction,
    SafetyConstraints,
)


class SafetyEngine:
    """Enforces safety boundaries, automatic rollback, audit logs, and emergency stop.

    The controller calls these checks *around* the real executor. The executor also validates
    parameters at the application boundary, so a compromised controller cannot bypass the
    application's own bounds.
    """

    def __init__(self, constraints: Optional[SafetyConstraints] = None):
        self.constraints = constraints or SafetyConstraints()
        self.emergency_stop_active: bool = False
        self.cancelled_experiments: set[str] = set()
        self.audit_log: List[Dict[str, Any]] = []
        self.safety_events: List[Dict[str, Any]] = []

    @staticmethod
    def _utcnow() -> str:
        return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    def log_action(self, event: str, details: Dict[str, Any]) -> Dict[str, Any]:
        entry = {"at": self._utcnow(), "event": event, "details": details}
        self.audit_log.append(entry)
        if len(self.audit_log) > 2000:
            self.audit_log = self.audit_log[-2000:]
        return entry

    def _record_safety_event(self, kind: str, reason: str, details: Dict[str, Any]) -> Dict[str, Any]:
        event = {"at": self._utcnow(), "kind": kind, "reason": reason, "details": details}
        self.safety_events.append(event)
        self.log_action(f"safety_{kind}", event)
        return event

    def trigger_emergency_stop(self, reason: str = "Operator triggered emergency stop") -> Dict[str, Any]:
        self.emergency_stop_active = True
        return self._record_safety_event("emergency_stop", reason, {"active": True})

    def clear_emergency_stop(self) -> Dict[str, Any]:
        self.emergency_stop_active = False
        return self._record_safety_event(
            "emergency_stop_cleared", "Emergency stop cleared", {"active": False}
        )

    def cancel_experiment(self, experiment_id: str, reason: str = "Cancelled by safety/operator") -> Dict[str, Any]:
        self.cancelled_experiments.add(experiment_id)
        return self._record_safety_event(
            "experiment_cancelled",
            reason,
            {"experiment_id": experiment_id},
        )

    def is_cancelled(self, experiment_id: str) -> bool:
        return experiment_id in self.cancelled_experiments

    def record_rollback(self, experiment_id: str, reason: str, details: Dict[str, Any]) -> Dict[str, Any]:
        return self._record_safety_event(
            "rollback_completed",
            reason,
            {"experiment_id": experiment_id, **details},
        )

    def record_executor_failure(
        self, experiment_id: str, reason: str, details: Dict[str, Any]
    ) -> Dict[str, Any]:
        return self._record_safety_event(
            "executor_failure",
            reason,
            {"experiment_id": experiment_id, **details},
        )

    def validate_pre_intervention(
        self,
        action: MitigationAction,
        experiment_id: str,
        environment_mode: str = "isolated",
        constraints: Optional[SafetyConstraints] = None,
        known_services: Optional[List[str]] = None,
    ) -> Tuple[bool, List[str]]:
        cfg = constraints or self.constraints
        violations: List[str] = []

        if self.emergency_stop_active:
            violations.append("Emergency stop is active; all interventions are blocked.")

        if experiment_id in self.cancelled_experiments:
            violations.append(f"Experiment {experiment_id} has been cancelled.")

        if cfg.isolated_only and environment_mode.lower() in ("production", "prod", "live"):
            violations.append("Controller is strictly prohibited from modifying production systems.")

        if not action.target_service or not action.target_service.strip():
            violations.append("target_service must not be empty.")

        if known_services is not None and action.target_service not in known_services:
            violations.append(
                f"target_service={action.target_service!r} is not a known isolated testbed service "
                f"({', '.join(sorted(known_services))})."
            )

        parameters = action.parameters or {}
        if action.action_type == ActionType.TRAFFIC_SHEDDING:
            try:
                pct = float(parameters.get("shed_percentage", 0.0))
            except (TypeError, ValueError):
                pct = -1.0
            if pct <= 0.0 or pct > cfg.max_intervention_pct:
                violations.append(
                    f"Shedding percentage {pct}% exceeds allowed range (0, {cfg.max_intervention_pct}%]."
                )
            try:
                expiry = int(parameters.get("expiry_seconds", 60))
            except (TypeError, ValueError):
                expiry = -1
            if expiry <= 0 or expiry > cfg.max_experiment_duration_seconds:
                violations.append(
                    f"Expiry {expiry}s exceeds max experiment duration "
                    f"{cfg.max_experiment_duration_seconds}s."
                )
            if not parameters.get("preserve_critical", True):
                violations.append("Traffic shedding must preserve critical requests.")
            if parameters.get("target_priority", "low") != "low":
                violations.append("Controller may only shed low-priority traffic.")
            if parameters.get("preserve_critical") and parameters.get("target_priority") == "critical":
                violations.append("Cannot target critical traffic while preserving critical traffic.")

        elif action.action_type == ActionType.RETRY_CONTROL:
            try:
                max_retries = int(parameters.get("max_retries", 1))
            except (TypeError, ValueError):
                max_retries = -1
            if max_retries < 0 or max_retries > 3:
                violations.append(f"max_retries={max_retries} outside safe bounds [0, 3].")
            try:
                backoff_ms = int(parameters.get("backoff_ms", 200))
            except (TypeError, ValueError):
                backoff_ms = -1
            if backoff_ms < 0 or backoff_ms > 2000:
                violations.append(f"backoff_ms={backoff_ms} outside safe bounds [0, 2000].")
            try:
                jitter_ms = int(parameters.get("jitter_ms", 50))
            except (TypeError, ValueError):
                jitter_ms = -1
            if jitter_ms < 0 or jitter_ms > 1000:
                violations.append(f"jitter_ms={jitter_ms} outside safe bounds [0, 1000].")
            if not parameters.get("prevent_amplification", True):
                violations.append("Retry control must prevent retry amplification.")

        elif action.action_type == ActionType.CONCURRENCY_CONTROL:
            try:
                limit = int(parameters.get("max_concurrent_requests", 10))
            except (TypeError, ValueError):
                limit = -1
            try:
                queue_limit = int(parameters.get("queue_limit", 20))
            except (TypeError, ValueError):
                queue_limit = -1
            if limit < 1 or limit > 1000:
                violations.append(f"max_concurrent_requests={limit} outside safe bounds [1, 1000].")
            if queue_limit < 0 or queue_limit > 500:
                violations.append(f"queue_limit={queue_limit} outside safe bounds [0, 500].")
            if not parameters.get("preserve_critical_capacity", True):
                violations.append("Concurrency control must preserve critical traffic capacity.")

        if violations:
            self._record_safety_event(
                "pre_flight_rejected",
                "; ".join(violations),
                {"experiment_id": experiment_id, "action": action.model_dump()},
            )
            return False, violations

        self.log_action(
            "pre_flight_approved",
            {
                "experiment_id": experiment_id,
                "target_service": action.target_service,
                "action_type": action.action_type.value,
                "parameters": action.parameters,
                "constraints": cfg.model_dump(),
            },
        )
        return True, []

    def check_post_intervention(
        self,
        post: ExperimentMetrics,
        experiment_id: str,
        constraints: Optional[SafetyConstraints] = None,
        evaluation: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, List[str]]:
        cfg = constraints or self.constraints
        violations: List[str] = []

        critical_failure_rate = 1.0 - post.critical_request_success_rate
        if critical_failure_rate > cfg.max_critical_failure_rate:
            violations.append(
                f"Critical request failure rate {critical_failure_rate:.2%} exceeds limit "
                f"{cfg.max_critical_failure_rate:.2%}."
            )

        if post.cpu_utilization > cfg.max_resource_utilization:
            violations.append(
                f"CPU utilization {post.cpu_utilization:.2%} exceeds limit "
                f"{cfg.max_resource_utilization:.2%}."
            )

        if post.memory_utilization > cfg.max_resource_utilization:
            violations.append(
                f"Memory utilization {post.memory_utilization:.2%} exceeds limit "
                f"{cfg.max_resource_utilization:.2%}."
            )

        if post.duration_seconds > cfg.max_experiment_duration_seconds:
            violations.append(
                f"Experiment duration {post.duration_seconds:.1f}s exceeds limit "
                f"{cfg.max_experiment_duration_seconds}s."
            )

        if post.request_count > 0:
            rejected_fraction = post.rejected_requests / post.request_count
            if rejected_fraction > cfg.max_rejected_fraction:
                violations.append(
                    f"Rejected request fraction {rejected_fraction:.2%} exceeds limit "
                    f"{cfg.max_rejected_fraction:.2%}."
                )

        if evaluation is not None:
            collateral = float(evaluation.get("collateral_impact", 0.0))
            if collateral > cfg.max_collateral_impact:
                violations.append(
                    f"Collateral impact {collateral:.2f} exceeds limit "
                    f"{cfg.max_collateral_impact:.2f}."
                )
            if evaluation.get("critical_preserved") is False and post.critical_request_count > 0:
                violations.append("Critical request success was not preserved.")

        if violations:
            self._record_safety_event(
                "auto_rollback_triggered",
                "; ".join(violations),
                {
                    "experiment_id": experiment_id,
                    "post_metrics": post.model_dump(),
                    "evaluation": evaluation,
                },
            )
            return False, violations

        self.log_action(
            "post_intervention_approved",
            {"experiment_id": experiment_id, "post_metrics": post.model_dump()},
        )
        return True, []
