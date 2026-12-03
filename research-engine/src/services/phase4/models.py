"""Pydantic models for Phase 4 experiment specification and results."""
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from src.services.control.models import ActionType, SafetyConstraints
from src.services.control.real_experiment import TestbedFaultSettings
from src.services.control.workload import WorkloadSettings


# ---------------------------------------------------------------------------
# Approaches
# ---------------------------------------------------------------------------

class ApproachSpec(BaseModel):
    """One compared method. ``oracle`` is evaluation-only and never feeds the
    controller; it exists as an upper-bound reference."""

    name: str = Field(
        description="One of: none, static_shed, adaptive_shed, direct_rca, "
        "skeptical, oracle, or skeptical_<ablation> variants."
    )
    kind: str = Field(
        default="skeptical",
        description="Controller family: none | static | adaptive | direct | "
        "skeptical | oracle",
    )
    # Skeptical-only configuration
    available_actions: List[ActionType] = Field(
        default_factory=lambda: [
            ActionType.TRAFFIC_SHEDDING,
            ActionType.RETRY_CONTROL,
            ActionType.CONCURRENCY_CONTROL,
        ]
    )
    max_iterations: int = Field(default=4, ge=1, le=8)
    safety_constraints: Optional[SafetyConstraints] = None
    # Ablation flags (all default to the full controller). Only meaningful for
    # kind == "skeptical"; recorded for every approach for provenance.
    use_belief_updates: bool = True
    use_ucb_selection: bool = True
    use_rollback: bool = True
    use_service_priorities: bool = True
    use_safety_checks: bool = True
    # Static / adaptive shedding parameters
    static_shed_pct: float = Field(default=25.0, ge=1.0, le=50.0)
    adaptive_shed: Dict[str, Any] = Field(
        default_factory=lambda: {
            "start_pct": 10.0,
            "min_pct": 5.0,
            "max_pct": 40.0,
            "step_pct": 10.0,
            "max_steps": 3,
        }
    )
    # Direct-Oracle single intervention magnitude (percent low-priority shed)
    guided_shed_pct: float = Field(default=15.0, ge=1.0, le=50.0)


APPROACHES: Dict[str, ApproachSpec] = {
    "none": ApproachSpec(name="none", kind="none"),
    "static_shed": ApproachSpec(name="static_shed", kind="static", static_shed_pct=25.0),
    "adaptive_shed": ApproachSpec(name="adaptive_shed", kind="adaptive"),
    "direct_rca": ApproachSpec(name="direct_rca", kind="direct", guided_shed_pct=15.0),
    "skeptical": ApproachSpec(name="skeptical", kind="skeptical"),
    "oracle": ApproachSpec(name="oracle", kind="oracle", guided_shed_pct=15.0),
    # Ablation variants of the full controller (kind stays "skeptical").
    "skeptical_no_belief": ApproachSpec(
        name="skeptical_no_belief", kind="skeptical", use_belief_updates=False
    ),
    "skeptical_no_ucb": ApproachSpec(
        name="skeptical_no_ucb", kind="skeptical", use_ucb_selection=False
    ),
    "skeptical_no_rollback": ApproachSpec(
        name="skeptical_no_rollback", kind="skeptical", use_rollback=False
    ),
    "skeptical_no_priorities": ApproachSpec(
        name="skeptical_no_priorities", kind="skeptical", use_service_priorities=False
    ),
    "skeptical_no_safety": ApproachSpec(
        name="skeptical_no_safety", kind="skeptical", use_safety_checks=False
    ),
}


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------

class ScenarioSpec(BaseModel):
    """A reproducible fault scenario. ``fault`` is None for the healthy
    baseline. ``severity`` scales latency/capacity/error parameters so the same
    scenario can be run at multiple intensities for robustness studies."""

    name: str
    description: str = ""
    fault: Optional[TestbedFaultSettings] = None
    # Workload overrides relative to the batch default
    workload_rps_scale: float = Field(default=1.0, ge=0.5, le=2.0)
    critical_fraction: Optional[float] = None


SCENARIOS: Dict[str, ScenarioSpec] = {
    "healthy": ScenarioSpec(
        name="healthy",
        description="No injected fault; measures baseline behaviour and the cost "
        "of intervening when nothing is wrong.",
        fault=None,
    ),
    "backend_latency": ScenarioSpec(
        name="backend_latency",
        description="Backend responds slowly (latency fault) while remaining up. "
        "800ms at 24rps/24 concurrent exceeds client-side capacity, so goodput "
        "degrades measurably without hard failures.",
        fault=TestbedFaultSettings(
            target_service="backend", mode="slow",
            latency_ms=800, jitter_ms=100, error_rate=0.0, capacity=1000,
        ),
    ),
    "service_timeout": ScenarioSpec(
        name="service_timeout",
        description="Backend latency exceeds the downstream timeout budget, "
        "producing timeout failures at the gateway.",
        fault=TestbedFaultSettings(
            target_service="backend", mode="slow",
            latency_ms=3000, jitter_ms=200, error_rate=0.0, capacity=1000,
        ),
    ),
    "concurrency_saturation": ScenarioSpec(
        name="concurrency_saturation",
        description="Backend capacity slots are held ~300ms each with only 6 "
        "slots, capping throughput near 20rps against 24rps offered load — "
        "moderate saturation that bounded shedding can partially relieve.",
        fault=TestbedFaultSettings(
            target_service="backend", mode="overload",
            latency_ms=300, jitter_ms=50, error_rate=0.0, capacity=6,
        ),
    ),
    "retry_amplification": ScenarioSpec(
        name="retry_amplification",
        description="Backend returns intermittent 5xx errors; gateway retries "
        "amplify downstream load.",
        fault=TestbedFaultSettings(
            target_service="backend", mode="error",
            latency_ms=0, jitter_ms=0, error_rate=0.5, capacity=1000,
        ),
    ),
    "downstream_failure": ScenarioSpec(
        name="downstream_failure",
        description="Backend is unavailable; gateway calls fail downstream.",
        fault=TestbedFaultSettings(
            target_service="backend", mode="unavailable",
            latency_ms=0, jitter_ms=0, error_rate=1.0, capacity=1000,
        ),
    ),
}


# ---------------------------------------------------------------------------
# Batch specification
# ---------------------------------------------------------------------------

class Phase4BatchSpec(BaseModel):
    """Declarative experiment matrix. The runner expands it into trials; every
    trial records its full configuration and seed for reproducibility."""

    name: str = "phase4-batch"
    description: str = ""
    # Matrix axes
    scenarios: List[str] = Field(default_factory=lambda: list(SCENARIOS.keys()))
    approaches: List[str] = Field(
        default_factory=lambda: [
            "none", "static_shed", "adaptive_shed", "direct_rca", "skeptical", "oracle",
        ]
    )
    corruption_levels: List[float] = Field(default_factory=lambda: [0.0])
    trials_per_cell: int = Field(default=5, ge=1, le=50)
    # Reproducibility
    base_seed: int = Field(default=20261202, ge=0)
    # Workload applied to every trial (per-scenario overrides allowed)
    workload: WorkloadSettings = Field(
        default_factory=lambda: WorkloadSettings(
            target_rps=24.0,
            duration_seconds=6.0,
            concurrency=24,
            critical_fraction=0.25,
            request_timeout_seconds=3.0,
            seed=42,
        )
    )
    # Optional per-scenario workload overrides: {scenario_name: {field: value}}
    scenario_workload_overrides: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    # Optional per-scenario fault parameter overrides (severity robustness):
    # {scenario_name: {fault_field: value}}
    scenario_fault_overrides: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    # Optional per-approach config overrides (e.g. intervention budget
    # robustness): {approach_name: {ApproachSpec field: value}}. Merged onto a
    # deep copy of the named approach; recorded in approach_config.
    approach_overrides: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    environment_mode: str = "isolated"
    # Only honoured for kind == "skeptical"; persisted in every trial record.
    allow_unsafe_simulations: bool = False


# ---------------------------------------------------------------------------
# Trial results
# ---------------------------------------------------------------------------

class TrialWindowMetrics(BaseModel):
    """Metrics captured from one workload window of a trial."""

    phase: str  # baseline | faulted | post | recovery
    metrics: Dict[str, Any]
    status_counts: Dict[str, int] = Field(default_factory=dict)
    counters_delta: Dict[str, Dict[str, int]] = Field(default_factory=dict)
    started_at: Optional[str] = None
    completed_at: Optional[str] = None


class TrialResult(BaseModel):
    """One fully-executed trial. ``ground_truth`` is evaluation-layer only and
    is never passed to any controller input."""

    trial_id: str
    batch_id: str
    scenario: str
    approach: str
    approach_kind: str
    corruption_level: float
    seed: int
    status: str = "completed"  # completed | failed | cancelled
    error: Optional[str] = None
    # Configuration actually used
    fault_config: Optional[Dict[str, Any]] = None
    workload_config: Dict[str, Any] = Field(default_factory=dict)
    approach_config: Dict[str, Any] = Field(default_factory=dict)
    # RCA evidence
    rca_ranking: List[Dict[str, Any]] = Field(default_factory=list)
    corrupted_ranking: List[Dict[str, Any]] = Field(default_factory=list)
    corruption_config: Dict[str, Any] = Field(default_factory=dict)
    rca_top1_correct: Optional[bool] = None
    measured_rca_top1_accuracy_inputs: Dict[str, Any] = Field(default_factory=dict)
    # Windows
    windows: List[TrialWindowMetrics] = Field(default_factory=list)
    # Approach execution trace
    intervention_history: List[Dict[str, Any]] = Field(default_factory=list)
    decisions: List[str] = Field(default_factory=list)
    belief_history: List[Dict[str, Any]] = Field(default_factory=list)
    safety_events: List[Dict[str, Any]] = Field(default_factory=list)
    audit_log: List[Dict[str, Any]] = Field(default_factory=list)
    rollback_count: int = 0
    rollback_success_count: int = 0
    harmful_interventions: int = 0
    unnecessary_interventions: int = 0
    interventions_applied: int = 0
    intervention_duration_seconds: float = 0.0
    intervention_cost: float = 0.0
    # Aggregated outcome metrics (all measured, none synthesised)
    aggregated_metrics: Dict[str, Any] = Field(default_factory=dict)
    final_outcome: Dict[str, Any] = Field(default_factory=dict)
    ground_truth: Dict[str, Any] = Field(default_factory=dict)
    cleanup: Dict[str, Any] = Field(default_factory=dict)
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    duration_seconds: float = 0.0


# ---------------------------------------------------------------------------
# JSON sanitisation
# ---------------------------------------------------------------------------

def sanitize_json(value: Any) -> Any:
    """Recursively replace non-finite floats (NaN/±inf) with None so trial
    payloads stay valid JSON for Postgres jsonb, httpx, and FastAPI. Real
    measurements are preserved; only unrepresentable values are nulled."""
    import math

    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: sanitize_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize_json(v) for v in value]
    return value
