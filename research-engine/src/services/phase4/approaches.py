"""The six compared approaches plus ablation variants.

Every approach receives the same inputs a real controller could observe:
pre-intervention workload metrics, the (possibly corrupted) RCA ranking, and
the testbed control API. Only ``oracle`` additionally receives the ground-truth
fault target — it is an evaluation-layer upper bound and is never used to
produce any other approach's decisions.

Each approach returns an ``ApproachOutcome`` describing every post-intervention
workload window it ran, the interventions it applied, and decision records.
"""
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from src.services.control.belief import BeliefManager
from src.services.control.controller import SkepticalController
from src.services.control.evaluator import ExperimentEvaluator
from src.services.control.mitigation_executor import MitigationExecutionError
from src.services.control.models import (
    ActionType,
    ControllerDecision,
    ExperimentMetrics,
    HypothesisState,
    MitigationAction,
    SafetyConstraints,
)
from src.services.control.safety import SafetyEngine
from src.services.control.workload import HttpWorkloadRunner, WorkloadSettings


@dataclass
class ApproachContext:
    """Everything an approach may use. ``ground_truth`` is populated ONLY for
    the oracle approach by the runner; all other approaches see ``None``."""

    trial_id: str
    client: Any
    runner: HttpWorkloadRunner
    executor: Any
    safety: SafetyEngine
    evaluator: ExperimentEvaluator
    workload: WorkloadSettings
    fault_target: Optional[str]  # oracle only; None for all other approaches
    ground_truth: Optional[Dict[str, Any]]  # oracle only
    rca_suspects: List[Dict[str, Any]]  # ranking the approach may use
    service_priorities: Dict[str, float]
    constraints: SafetyConstraints
    # populated by the runner before dispatch
    pre_metrics: Optional[ExperimentMetrics] = None
    fault_active: bool = True


@dataclass
class ApproachOutcome:
    post_windows: List[Dict[str, Any]] = field(default_factory=list)
    intervention_history: List[Dict[str, Any]] = field(default_factory=list)
    decisions: List[str] = field(default_factory=list)
    belief_history: List[Dict[str, Any]] = field(default_factory=list)
    safety_events: List[Dict[str, Any]] = field(default_factory=list)
    audit_log: List[Dict[str, Any]] = field(default_factory=list)
    rollback_count: int = 0
    rollback_success_count: int = 0
    harmful_interventions: int = 0
    interventions_applied: int = 0
    intervention_duration_seconds: float = 0.0
    intervention_cost: float = 0.0
    notes: List[str] = field(default_factory=list)
    controller_result: Optional[Dict[str, Any]] = None
    unsafe_simulation: bool = False

    def record_window(self, result: Dict[str, Any]) -> None:
        self.post_windows.append(result)
        self.intervention_duration_seconds += float(
            (result.get("metrics") or {}).get("duration_seconds", 0.0) or 0.0
        )


def _shed_action(service: str, pct: float, expiry: int = 120) -> MitigationAction:
    return MitigationAction(
        action_type=ActionType.TRAFFIC_SHEDDING,
        target_service=service,
        parameters={
            "shed_percentage": float(pct),
            "target_priority": "low",
            "preserve_critical": True,
            "expiry_seconds": expiry,
        },
        expected_effect={"note": f"Fixed {pct}% low-priority shedding probe"},
    )


def _window_score(metrics: Dict[str, Any], target_rps: float) -> float:
    """Shared objective for adaptive shedding: reward goodput and critical
    success, penalise rejected traffic. Documented in PHASE4_METRICS.md."""
    goodput = float(metrics.get("goodput_rps", 0.0) or 0.0)
    crit = float(metrics.get("critical_request_success_rate", 1.0) or 0.0)
    req = max(1, int(metrics.get("request_count", 0) or 0))
    rejected_frac = int(metrics.get("rejected_requests", 0) or 0) / req
    return goodput + 10.0 * crit - 0.5 * rejected_frac * target_rps


def _is_harmful(evaluator: ExperimentEvaluator, pre: ExperimentMetrics,
                post: ExperimentMetrics) -> bool:
    """An intervention window is harmful when the evaluator — the same
    skeptical yardstick used by the controller — calls it harmful or a
    latency-only artifact."""
    shed_frac = (
        float(post.rejected_requests) / post.request_count
        if post.request_count else 0.0
    )
    evaluation = evaluator.evaluate(pre, post, allowed_shed_fraction=shed_frac)
    return evaluation["verdict"] in {"harmful", "artifact"}


# ---------------------------------------------------------------------------
# Approach implementations
# ---------------------------------------------------------------------------

def run_none(ctx: ApproachContext, spec: Any) -> ApproachOutcome:
    """No mitigation: one additional workload window under the unchanged
    (faulted or healthy) system."""
    out = ApproachOutcome()
    out.record_window(ctx.runner.run("post"))
    out.notes.append("No mitigation applied; post window measures unmitigated behaviour.")
    return out


def run_static_shed(ctx: ApproachContext, spec: Any) -> ApproachOutcome:
    """Fixed traffic shedding on the gateway entry point, independent of any
    diagnosis. Applied once, kept for the measurement window."""
    out = ApproachOutcome()
    pct = float(getattr(spec, "static_shed_pct", 25.0))
    action = _shed_action("gateway", pct)
    try:
        ctx.executor.apply(action, environment_id=ctx.trial_id)
        out.interventions_applied += 1
        out.intervention_history.append(
            {"type": "apply", "action": action.model_dump(), "static": True}
        )
    except MitigationExecutionError as exc:
        out.notes.append(f"Static shed apply failed: {exc}")
        out.record_window(ctx.runner.run("post"))
        return out
    out.record_window(ctx.runner.run("post"))
    out.notes.append(f"Static {pct}% low-priority shedding on gateway for one window.")
    return out


def run_adaptive_shed(ctx: ApproachContext, spec: Any) -> ApproachOutcome:
    """AIMD-style adaptive shedding on the gateway. Adjusts shed percentage
    between bounds using only observed window metrics; keeps the best-scoring
    configuration measured during the run."""
    cfg = dict(getattr(spec, "adaptive_shed", {}) or {})
    pct = float(cfg.get("start_pct", 10.0))
    min_pct = float(cfg.get("min_pct", 5.0))
    max_pct = float(cfg.get("max_pct", 40.0))
    step = float(cfg.get("step_pct", 10.0))
    max_steps = int(cfg.get("max_steps", 3))
    target_rps = float(ctx.workload.target_rps)

    out = ApproachOutcome()
    best: Optional[tuple] = None  # (score, pct, window_index)
    prev_error = None

    for step_i in range(max_steps):
        pct = max(min_pct, min(max_pct, pct))
        action = _shed_action("gateway", pct)
        try:
            ctx.executor.apply(action, environment_id=ctx.trial_id)
        except MitigationExecutionError as exc:
            out.notes.append(f"Adaptive shed apply failed at {pct}%: {exc}")
            break
        out.interventions_applied += 1
        out.intervention_history.append(
            {"type": "apply", "step": step_i, "shed_percentage": pct,
             "action": action.model_dump(), "adaptive": True}
        )
        window = ctx.runner.run("post")
        out.record_window(window)
        metrics = window.get("metrics") or {}
        score = _window_score(metrics, target_rps)
        if best is None or score > best[0]:
            best = (score, pct, len(out.post_windows) - 1)

        crit = float(metrics.get("critical_request_success_rate", 1.0) or 0.0)
        error_rate = float(metrics.get("error_rate", 0.0) or 0.0)
        req = max(1, int(metrics.get("request_count", 0) or 0))
        rejected_frac = int(metrics.get("rejected_requests", 0) or 0) / req
        prev_error = error_rate

        # Back off when critical traffic is harmed or rejection is excessive;
        # push harder while the fault still produces errors; stop when calm.
        if crit < 0.97 or rejected_frac > 0.30:
            pct -= step
        elif error_rate > 0.05:
            pct += step
        else:
            break
        if abs(pct - min(max_pct, max(min_pct, pct))) > 1e-9:
            continue

    if best is not None and best[2] != len(out.post_windows) - 1:
        # Re-apply the best measured configuration (config-only, no extra
        # measurement window; the reported outcome is the best measured window).
        _, best_pct, _ = best
        try:
            ctx.executor.apply(_shed_action("gateway", best_pct),
                               environment_id=ctx.trial_id)
            out.intervention_history.append(
                {"type": "reapply_best", "shed_percentage": best_pct}
            )
        except MitigationExecutionError:
            pass
        out.notes.append(
            f"Adaptive shedding kept best measured config {best_pct}%; "
            "outcome metrics are from that measured window."
        )
    else:
        out.notes.append("Adaptive shedding outcome is the final measured window.")
    return out


def _guided_shed(ctx: ApproachContext, service: str, pct: float,
                 tag: str) -> ApproachOutcome:
    """Shared single-intervention logic for direct_rca and oracle: apply one
    bounded low-priority shed to the chosen service, measure once, keep."""
    out = ApproachOutcome()
    if service is None:
        out.notes.append(f"{tag}: no target service; ran unmitigated window.")
        out.record_window(ctx.runner.run("post"))
        return out
    action = _shed_action(service, pct)
    try:
        ctx.executor.apply(action, environment_id=ctx.trial_id)
        out.interventions_applied += 1
        out.intervention_history.append(
            {"type": "apply", "tag": tag, "target_service": service,
             "action": action.model_dump()}
        )
    except MitigationExecutionError as exc:
        out.notes.append(f"{tag} apply failed on {service}: {exc}")
        out.record_window(ctx.runner.run("post"))
        return out
    out.record_window(ctx.runner.run("post"))
    return out


def run_direct_rca(ctx: ApproachContext, spec: Any) -> ApproachOutcome:
    """Direct RCA-guided mitigation: shed low-priority traffic on the top RCA
    suspect once. No belief updates, no hypothesis switching, no rollback."""
    suspects = ctx.rca_suspects
    top = suspects[0]["service"] if suspects else None
    pct = float(getattr(spec, "guided_shed_pct", 15.0))
    out = _guided_shed(ctx, top, pct, "direct_rca")
    out.notes.append(
        f"Direct RCA mitigation targeted top suspect {top!r} at {pct}% shed; "
        "no belief learning or rollback."
    )
    return out


def run_oracle(ctx: ApproachContext, spec: Any) -> ApproachOutcome:
    """Oracle-guided upper bound: the evaluation layer reveals the true fault
    target and the same bounded shed is applied there. This approach is never
    available to the real controller."""
    target = ctx.fault_target if ctx.ground_truth else None
    pct = float(getattr(spec, "guided_shed_pct", 15.0))
    out = _guided_shed(ctx, target, pct, "oracle")
    out.notes.append(
        f"Oracle mitigation targeted ground-truth service {target!r} at {pct}% "
        "shed (evaluation-layer reference only)."
    )
    return out


def run_skeptical(ctx: ApproachContext, spec: Any) -> ApproachOutcome:
    """Full (or ablated) Skeptical Control loop on the real testbed."""
    out = ApproachOutcome()
    controller = SkepticalController(executor=ctx.executor, safety=ctx.safety)
    constraints = ctx.constraints or SafetyConstraints()

    safety_offset = len(ctx.safety.safety_events)
    audit_offset = len(ctx.safety.audit_log)

    flags = {
        "use_belief_updates": bool(getattr(spec, "use_belief_updates", True)),
        "use_ucb_selection": bool(getattr(spec, "use_ucb_selection", True)),
        "use_rollback": bool(getattr(spec, "use_rollback", True)),
        "use_service_priorities": bool(getattr(spec, "use_service_priorities", True)),
        "use_safety_checks": bool(getattr(spec, "use_safety_checks", True)),
    }
    if not flags["use_safety_checks"]:
        out.unsafe_simulation = True
        out.notes.append(
            "UNSAFE SIMULATION: safety checks bypassed by ablation flag; "
            "results must not be interpreted as production-safe behaviour."
        )
    if not flags["use_rollback"]:
        out.unsafe_simulation = True
        out.notes.append(
            "UNSAFE SIMULATION: rollback disabled by ablation flag; harmful "
            "interventions may persist for the measurement window."
        )

    priorities = (
        dict(ctx.service_priorities)
        if flags["use_service_priorities"]
        else {}
    )

    def post_metrics_fn(action: MitigationAction, _hypothesis: HypothesisState):
        result = ctx.runner.run("post")
        result["action"] = action.model_dump()
        out.record_window(result)
        return ExperimentMetrics(**result["metrics"])

    control_result = controller.run_loop(
        experiment_id=ctx.trial_id,
        rca_suspects=[dict(s) for s in ctx.rca_suspects],
        pre_metrics=ctx.pre_metrics,
        post_metrics_fn=post_metrics_fn,
        service_priorities=priorities,
        available_actions=list(spec.available_actions),
        constraints=constraints,
        environment_mode="isolated",
        workload_details=ctx.workload.model_dump(),
        max_iterations=int(spec.max_iterations),
        flags=flags,
    )

    out.controller_result = control_result
    for step in control_result.get("steps", []):
        sel = step.get("selected_hypothesis") or {}
        out.intervention_history.append(
            {
                "type": "controller_step",
                "decision": step.get("decision"),
                "service": sel.get("service"),
                "action": step.get("selected_mitigation"),
                "parameters": step.get("intervention_parameters"),
                "rollback": step.get("rollback_status"),
                "belief_update": (step.get("reproducibility") or {}).get("belief_update"),
            }
        )
        out.decisions.append(str(step.get("decision")))
        rb = step.get("rollback_status") or {}
        if rb.get("rolled_back"):
            out.rollback_count += 1
            out.rollback_success_count += 1 if rb.get("readback_verified", True) else 0
        # Count harmful windows using the same evaluator verdicts
        observed = step.get("observed_outcome") or {}
        pre_m = observed.get("pre_metrics")
        post_m = observed.get("post_metrics")
        evaluation = observed.get("evaluation") or {}
        if evaluation.get("verdict") in {"harmful", "artifact"}:
            out.harmful_interventions += 1
        params = step.get("intervention_parameters") or {}
        if step.get("selected_mitigation") == ActionType.TRAFFIC_SHEDDING.value:
            out.intervention_cost += float(params.get("shed_percentage", 0.0)) / 100.0
        elif step.get("selected_mitigation"):
            out.intervention_cost += 0.1
        if step.get("selected_mitigation"):
            out.interventions_applied += 1

    # Belief history: final hypothesis states carry the full Beta history.
    for h in control_result.get("updated_belief_state") or []:
        out.belief_history.append(
            {
                "service": h.get("service"),
                "alpha": h.get("alpha"),
                "beta": h.get("beta"),
                "updated_belief": h.get("updated_belief"),
                "status": h.get("status"),
                "belief_history": h.get("belief_history"),
            }
        )

    out.safety_events = list(ctx.safety.safety_events)[safety_offset:]
    out.audit_log = list(ctx.safety.audit_log)[audit_offset:]
    out.notes.append(
        f"Skeptical control finished with decision "
        f"{control_result.get('final_decision')} after "
        f"{control_result.get('iterations')} iteration(s)."
    )
    return out


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------

_KIND_DISPATCH = {
    "none": run_none,
    "static": run_static_shed,
    "adaptive": run_adaptive_shed,
    "direct": run_direct_rca,
    "skeptical": run_skeptical,
    "oracle": run_oracle,
}


def run_approach(ctx: ApproachContext, spec: Any) -> ApproachOutcome:
    handler = _KIND_DISPATCH.get(spec.kind)
    if handler is None:
        raise ValueError(f"Unknown approach kind: {spec.kind!r}")
    if spec.kind == "oracle":
        # Oracle is the ONLY approach permitted to see ground truth.
        ctx.ground_truth = ctx.ground_truth or {"fault_target": ctx.fault_target}
    return handler(ctx, spec)
