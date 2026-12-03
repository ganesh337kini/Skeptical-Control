from copy import deepcopy
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator

from src.services.control.controller import SkepticalController
from src.services.control.mitigation_executor import (
    MitigationExecutionError,
    MitigationExecutor,
)
from src.services.control.models import ActionType, ExperimentMetrics, SafetyConstraints
from src.services.control.safety import SafetyEngine
from src.services.control.testbed_client import (
    ControlTestbedClient,
    TestbedError,
    TestbedUnavailable,
)
from src.services.control.workload import HttpWorkloadRunner, WorkloadSettings
from src.services.rca import ExplainableRCA
from src.services.service_priority import ServicePriority


class RealExperimentError(RuntimeError):
    """The real experiment could not be completed safely."""

    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.details = details or {}


class TestbedFaultSettings(BaseModel):
    target_service: str = "backend"
    mode: str = "slow"
    latency_ms: int = Field(default=350, ge=0, le=30000)
    error_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    capacity: int = Field(default=1000, ge=1, le=2000)
    jitter_ms: int = Field(default=0, ge=0, le=5000)

    @field_validator("mode")
    @classmethod
    def _known_mode(cls, value: str) -> str:
        allowed = {"none", "slow", "error", "overload", "unavailable"}
        if value not in allowed:
            raise ValueError(f"fault mode must be one of {sorted(allowed)}")
        return value


class RealExperimentSettings(BaseModel):
    fault: TestbedFaultSettings = Field(default_factory=TestbedFaultSettings)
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
    available_actions: List[ActionType] = Field(
        default_factory=lambda: [
            ActionType.TRAFFIC_SHEDDING,
            ActionType.RETRY_CONTROL,
            ActionType.CONCURRENCY_CONTROL,
        ]
    )
    safety_constraints: Optional[SafetyConstraints] = None
    environment_mode: str = "isolated"
    max_iterations: int = Field(default=4, ge=1, le=8)
    rca_suspects: Optional[List[Dict[str, Any]]] = None
    service_priorities: Dict[str, float] = Field(default_factory=dict)


class RealControlExperiment:
    """Executes the control loop against the real isolated testbed.

    The sequence is: reset -> inject a real fault -> run a real pre-workload -> run RCA
    on that telemetry -> apply a bounded runtime mitigation -> run the same workload ->
    evaluate -> persist evidence -> restore the testbed. No metric in the result is
    synthesised from a response model.
    """

    def __init__(
        self,
        client: ControlTestbedClient,
        executor: Optional[MitigationExecutor] = None,
        rca_engine: Optional[ExplainableRCA] = None,
        priority_engine: Optional[ServicePriority] = None,
        safety: Optional[SafetyEngine] = None,
    ):
        self.client = client
        self.executor = executor or MitigationExecutor(client=client)
        self.rca_engine = rca_engine or ExplainableRCA()
        self.priority_engine = priority_engine or ServicePriority()
        self.safety = safety or SafetyEngine()
        self.runner = HttpWorkloadRunner(client)

    def _verify_isolated(self) -> Dict[str, Any]:
        services = {}
        for service in self.client.services:
            if not self.client.available(service):
                raise TestbedUnavailable(f"Isolated testbed service {service!r} is unavailable")
            health = self.client.health(service)
            mode = str(health.get("environment_mode", "")).lower()
            if mode != "isolated":
                raise TestbedUnavailable(
                    f"Refusing to run control experiment: {service} environment_mode={mode!r}, expected isolated"
                )
            services[service] = health
        return services

    def _reset_testbed(self) -> Dict[str, Any]:
        resets = {}
        for service in self.client.services:
            resets[service] = self.client.reset_config(service)
            # RCA must see this run's latency window, not samples accumulated by prior runs.
            self.client.reset_metrics(service)
        return resets

    def _priorities_for(
        self, rca_payload: Dict[str, Any], suspects: List[Dict[str, Any]]
    ) -> tuple[Dict[str, float], List[Dict[str, Any]]]:
        affected = [item["service"] for item in suspects]
        rankings = self.priority_engine.rank(
            {
                "affected_services": affected,
                "business_criticality": {
                    "gateway": 0.90,
                    "backend": 0.95,
                },
                "dependency_impact": {
                    "gateway": 0.75,
                    "backend": 0.65,
                },
                "failure_severity": {
                    item["service"]: float(item.get("hypothesis_score", 0.0)) for item in suspects
                },
                "urgency": {
                    item["service"]: float(item.get("hypothesis_score", 0.0)) for item in suspects
                },
            }
        )
        priorities = {
            item["service"]: float(item.get("priority_score", 0.5)) for item in rankings
        }
        return priorities, rankings

    def _cleanup(self, *, fault_target: str) -> Dict[str, Any]:
        cleanup: Dict[str, Any] = {"configs": [], "fault": None, "verified": False}
        errors: List[str] = []
        try:
            cleanup["configs"] = self.executor.rollback_all()
        except MitigationExecutionError as exc:
            errors.append(str(exc))
        for service in self.client.services:
            try:
                cleanup["fault"] = self.client.clear_fault(service)
            except TestbedError as exc:
                errors.append(f"fault reset failed for {service}: {exc}")
        try:
            snapshots = self.client.snapshot_configs()
            cleanup["verified_configs"] = snapshots
            cleanup["verified_faults"] = {
                service: self.client.get_fault(service) for service in self.client.services
            }
            cleanup["verified"] = all(
                not any(
                    bool(section.get("enabled"))
                    for section in config.values()
                    if isinstance(section, dict)
                )
                for config in snapshots.values()
            ) and all(
                fault.get("mode", "none") == "none"
                for fault in cleanup["verified_faults"].values()
            )
        except TestbedError as exc:
            errors.append(f"cleanup verification failed: {exc}")
        cleanup["errors"] = errors
        cleanup["fault_target"] = fault_target
        return cleanup

    def run(self, experiment_id: str, settings: RealExperimentSettings) -> Dict[str, Any]:
        services = self._verify_isolated()
        if settings.fault.target_service not in self.client.services:
            raise RealExperimentError(
                f"Fault target {settings.fault.target_service!r} is not a testbed service"
            )
        if settings.environment_mode.lower() in {"production", "prod", "live"}:
            raise RealExperimentError("Production execution is prohibited")
        if settings.environment_mode.lower() != "isolated":
            raise RealExperimentError(
                f"Real control experiments require environment_mode=isolated, got {settings.environment_mode!r}"
            )

        # Safety audit state is shared by the process; scope this run's evidence to
        # events produced after it started so one run cannot inherit another run's alerts.
        safety_offset = len(self.safety.safety_events)
        audit_offset = len(self.safety.audit_log)

        self.runner.settings_from(settings.workload)
        self._reset_testbed()
        fault_result = self.client.set_fault(
            settings.fault.target_service, settings.fault.model_dump()
        )
        fault_readback = self.client.get_fault(settings.fault.target_service)

        post_workloads: List[Dict[str, Any]] = []
        try:
            pre_workload = self.runner.run("pre")
            rca_result = self.rca_engine.analyze(pre_workload["rca_payload"])
            suspects = (
                deepcopy(settings.rca_suspects)
                if settings.rca_suspects
                else rca_result["suspects"]
            )
            if not suspects:
                raise RealExperimentError("RCA produced no testable hypotheses")

            if settings.service_priorities:
                priorities = dict(settings.service_priorities)
                priority_rankings = []
            else:
                priorities, priority_rankings = self._priorities_for(
                    pre_workload["rca_payload"], suspects
                )

            constraints = settings.safety_constraints or SafetyConstraints()
            controller = SkepticalController(executor=self.executor, safety=self.safety)

            def post_metrics(action, _hypothesis):
                result = self.runner.run("post")
                result["action"] = action.model_dump()
                post_workloads.append(result)
                return ExperimentMetrics(**result["metrics"])

            control_result = controller.run_loop(
                experiment_id=experiment_id,
                rca_suspects=suspects,
                pre_metrics=ExperimentMetrics(**pre_workload["metrics"]),
                post_metrics_fn=post_metrics,
                service_priorities=priorities,
                available_actions=settings.available_actions,
                constraints=constraints,
                environment_mode=settings.environment_mode,
                workload_details=settings.workload.model_dump(),
                max_iterations=settings.max_iterations,
            )
        except (TestbedError, MitigationExecutionError) as exc:
            cleanup = self._cleanup(fault_target=settings.fault.target_service)
            raise RealExperimentError(
                f"Real experiment failed: {exc}",
                {"cleanup": cleanup, "fault": fault_result},
            ) from exc
        except Exception:
            self._cleanup(fault_target=settings.fault.target_service)
            raise

        for step in control_result.get("steps", []):
            step["safety_events"] = step.get("safety_events", [])[safety_offset:]
            step["audit_log"] = step.get("audit_log", [])[audit_offset:]
        control_result["safety_events"] = control_result.get("safety_events", [])[safety_offset:]
        control_result["audit_log"] = control_result.get("audit_log", [])[audit_offset:]

        cleanup = self._cleanup(fault_target=settings.fault.target_service)
        control_result.update(
            {
                "status": "completed" if cleanup.get("verified") else "completed_cleanup_warning",
                "saved_config": settings.model_dump(mode="json"),
                "services": services,
                "fault": {
                    "requested": settings.fault.model_dump(),
                    "applied": fault_result,
                    "readback": fault_readback,
                },
                "workload": settings.workload.model_dump(),
                "pre_workload": pre_workload,
                "post_workloads": post_workloads,
                "rca": rca_result,
                "hypotheses_used": suspects,
                "service_priorities": priorities,
                "priority_rankings": priority_rankings,
                "cleanup": cleanup,
                "score_semantics": (
                    "RCA scores are relative ranking weights, not calibrated probabilities. "
                    "updated_belief is the Beta posterior mean of intervention success under "
                    "the measured, comparable workload."
                ),
            }
        )
        if not cleanup.get("verified"):
            control_result["cleanup_warning"] = (
                "Runtime restoration could not be fully verified; inspect cleanup.errors."
            )
        return control_result


__all__ = [
    "RealControlExperiment",
    "RealExperimentError",
    "RealExperimentSettings",
    "TestbedFaultSettings",
]
