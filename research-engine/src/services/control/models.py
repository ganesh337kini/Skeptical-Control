from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator


class ActionType(str, Enum):
    TRAFFIC_SHEDDING = "traffic_shedding"
    RETRY_CONTROL = "retry_control"
    CONCURRENCY_CONTROL = "concurrency_control"


class ControllerDecision(str, Enum):
    KEEP = "KEEP"
    INCREASE_CAUTIOUSLY = "INCREASE_CAUTIOUSLY"
    ROLLBACK = "ROLLBACK"
    TEST_NEXT_HYPOTHESIS = "TEST_NEXT_HYPOTHESIS"
    GATHER_MORE_EVIDENCE = "GATHER_MORE_EVIDENCE"
    ABSTAIN = "ABSTAIN"


class SafetyConstraints(BaseModel):
    """Hard limits enforced by the execution layer (not only displayed in the UI)."""

    max_intervention_pct: float = Field(default=30.0, ge=1.0, le=50.0)
    max_experiment_duration_seconds: int = Field(default=120, ge=5, le=600)
    max_critical_failure_rate: float = Field(default=0.02, ge=0.0, le=0.5)
    max_resource_utilization: float = Field(default=0.85, ge=0.1, le=0.99)
    max_rejected_fraction: float = Field(default=0.35, ge=0.0, le=1.0)
    max_collateral_impact: float = Field(default=0.45, ge=0.0, le=1.0)
    isolated_only: bool = Field(default=True)


class ExperimentMetrics(BaseModel):
    """Metrics from one real workload run.

    ``workload_rps`` is the *offered* rate from the workload configuration, not a
    post-hoc completion rate. This lets the evaluator distinguish "the same load
    produced a different outcome" from "we sent a different experiment".
    """

    goodput_rps: float = Field(default=0.0, ge=0.0)
    critical_request_success_rate: float = Field(default=1.0, ge=0.0, le=1.0)
    p95_latency_ms: float = Field(default=0.0, ge=0.0)
    p99_latency_ms: float = Field(default=0.0, ge=0.0)
    error_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    recovery_time_seconds: float = Field(default=0.0, ge=0.0)
    downstream_health: Dict[str, float] = Field(default_factory=dict)
    rejected_requests: int = Field(default=0, ge=0)
    cpu_utilization: float = Field(default=0.0, ge=0.0, le=1.0)
    memory_utilization: float = Field(default=0.0, ge=0.0, le=1.0)
    workload_rps: float = Field(default=0.0, ge=0.0)
    duration_seconds: float = Field(default=30.0, ge=0.0)

    # Raw evidence counts (persisted so a reviewer can recompute the rates).
    request_count: int = Field(default=0, ge=0)
    success_count: int = Field(default=0, ge=0)
    critical_request_count: int = Field(default=0, ge=0)
    critical_success_count: int = Field(default=0, ge=0)
    shed_requests: int = Field(default=0, ge=0)
    concurrency_rejected_requests: int = Field(default=0, ge=0)
    downstream_calls: int = Field(default=0, ge=0)
    retried_requests: int = Field(default=0, ge=0)
    injected_fault_requests: int = Field(default=0, ge=0)
    observed_at: Optional[str] = None
    source: str = Field(default="real-testbed-workload")

    @field_validator("critical_request_success_rate", "error_rate", "cpu_utilization", "memory_utilization")
    @classmethod
    def _bounded_ratio(cls, value: float) -> float:
        if value != value:  # NaN
            raise ValueError("ratio metric cannot be NaN")
        return max(0.0, min(1.0, float(value)))


class MitigationAction(BaseModel):
    action_type: ActionType
    target_service: str
    parameters: Dict[str, Any] = Field(default_factory=dict)
    expected_effect: Dict[str, Any] = Field(default_factory=dict)


class HypothesisState(BaseModel):
    service: str
    evidence: List[Dict[str, Any]] = Field(default_factory=list)
    initial_score: float = Field(default=0.0, ge=0.0, le=1.0)
    uncertainty: float = Field(default=0.5, ge=0.0, le=1.0)
    alpha: float = Field(default=2.0, gt=0.0)
    beta: float = Field(default=2.0, gt=0.0)
    updated_belief: float = Field(default=0.5, ge=0.0, le=1.0)
    belief_ci_low: float = Field(default=0.0, ge=0.0, le=1.0)
    belief_ci_high: float = Field(default=1.0, ge=0.0, le=1.0)
    prior_intervention_history: List[Dict[str, Any]] = Field(default_factory=list)
    observed_outcomes: List[Dict[str, Any]] = Field(default_factory=list)
    belief_history: List[Dict[str, Any]] = Field(default_factory=list)
    status: str = Field(default="untested")  # untested | testing | supported | refuted | abstained
    ranking_score: float = Field(default=0.0, ge=0.0, le=1.0)
    prior_mean: float = Field(default=0.5, ge=0.0, le=1.0)
    service_priority: float = Field(default=0.5, ge=0.0, le=1.0)

    def to_public_dict(self) -> Dict[str, Any]:
        payload = self.model_dump()
        payload["score_semantics"] = (
            "initial_score/ranking_score are relative RCA ranking weights, not calibrated "
            "probabilities; updated_belief is the Beta posterior mean of intervention success."
        )
        return payload
