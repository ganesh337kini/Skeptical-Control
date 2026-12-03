import pytest
from copy import deepcopy
from fastapi.testclient import TestClient

from src.services.control import (
    ActionType,
    BeliefManager,
    ControllerDecision,
    ExperimentMetrics,
    MitigationAction,
    MitigationExecutionError,
    SafetyConstraints,
    SafetyEngine,
    SkepticalController,
)


class FakeExecutor:
    """Deterministic executor used only for controller unit tests.

    Production uses ``MitigationExecutor`` against the real testbed; this stub
    keeps decision-logic tests independent from Docker/network availability.
    """

    known_services = ["web", "db"]

    def __init__(self):
        self.configs = {
            service: {
                "traffic_shedding": {"enabled": False, "shed_percentage": 0.0},
                "retry_control": {"enabled": False},
                "concurrency_control": {"enabled": False},
            }
            for service in self.known_services
        }
        self.history = []

    def apply(self, action, environment_id="isolated-testbed"):
        previous = deepcopy(self.configs[action.target_service])
        applied = deepcopy(previous)
        applied[action.action_type.value] = {"enabled": True, **action.parameters}
        self.configs[action.target_service] = applied
        record = {
            "timestamp": "2026-12-02T00:00:00Z",
            "environment_id": environment_id,
            "target_service": action.target_service,
            "action_type": action.action_type.value,
            "previous_config": previous,
            "applied_config": deepcopy(applied),
            "readback_verified": True,
            "revision": len(self.history) + 1,
            "status": "applied",
        }
        self.history.append(record)
        return record

    def restore(self, service, previous_config=None):
        self.configs[service] = deepcopy(previous_config)
        return {
            "restored_config": deepcopy(previous_config),
            "readback_verified": True,
            "status": "restored",
        }

    def get_config(self, service):
        return deepcopy(self.configs[service])


def _sample_suspects():
    return [
        {
            "service": "web",
            "rank": 1,
            "hypothesis_score": 0.95,
            "uncertainty": 0.25,
            "evidence": [{"type": "metric", "observation": "Error rate is 8.0%"}],
        },
        {
            "service": "db",
            "rank": 2,
            "hypothesis_score": 0.35,
            "uncertainty": 0.65,
            "evidence": [{"type": "metric", "observation": "p95 latency is 540 ms"}],
        },
    ]


def _pre_metrics():
    return ExperimentMetrics(
        goodput_rps=80.0,
        critical_request_success_rate=0.99,
        p95_latency_ms=850.0,
        p99_latency_ms=1400.0,
        error_rate=0.08,
        recovery_time_seconds=0.0,
        downstream_health={"db": 0.92, "web": 0.78},
        rejected_requests=5,
        cpu_utilization=0.70,
        memory_utilization=0.65,
        workload_rps=100.0,
        duration_seconds=30.0,
    )


def test_belief_initialization_does_not_treat_rca_score_as_probability():
    bm = BeliefManager()
    hypotheses = bm.initialize_hypotheses(_sample_suspects())
    # Even with raw hypothesis_score=0.95, conservative Beta prior mean must stay <= 0.70
    assert hypotheses[0].initial_score == 0.95
    assert hypotheses[0].updated_belief <= 0.70
    assert hypotheses[0].belief_ci_low < hypotheses[0].updated_belief < hypotheses[0].belief_ci_high


def test_belief_update_increases_on_effective_and_decreases_on_ineffective():
    bm = BeliefManager()
    h = bm.initialize_hypotheses(_sample_suspects())[0]
    prior = h.updated_belief

    h_pos = bm.update_belief(h, effectiveness_score=0.85, evidence_weight=2.0)
    assert h_pos.updated_belief > prior
    assert h_pos.status == "supported"

    h_neg = bm.update_belief(
        h,
        effectiveness_score=0.10,
        evidence_weight=2.0,
        outcome_record={"effectiveness_score": 0.10},
    )
    assert h_neg.updated_belief < prior
    assert h_neg.status == "refuted"


def test_action_selection_supports_all_three_mitigation_types():
    ctrl = SkepticalController()
    h = ctrl.beliefs.initialize_hypotheses(_sample_suspects())[0]
    cfg = SafetyConstraints(max_intervention_pct=30.0)

    shed = ctrl.select_intervention(h, [ActionType.TRAFFIC_SHEDDING], cfg)
    assert shed is not None and shed.action_type == ActionType.TRAFFIC_SHEDDING
    assert shed.parameters["shed_percentage"] == 10.0
    assert shed.parameters["preserve_critical"] is True

    retry = ctrl.select_intervention(h, [ActionType.RETRY_CONTROL], cfg)
    assert retry is not None and retry.action_type == ActionType.RETRY_CONTROL
    assert retry.parameters["prevent_amplification"] is True

    conc = ctrl.select_intervention(h, [ActionType.CONCURRENCY_CONTROL], cfg)
    assert conc is not None and conc.action_type == ActionType.CONCURRENCY_CONTROL
    assert conc.parameters["preserve_critical_capacity"] is True


def test_safety_blocks_production_and_excessive_intervention():
    safety = SafetyEngine(SafetyConstraints(max_intervention_pct=25.0))
    bad_pct = MitigationAction(
        action_type=ActionType.TRAFFIC_SHEDDING,
        target_service="web",
        parameters={"shed_percentage": 40.0, "preserve_critical": True, "expiry_seconds": 30},
    )
    ok, violations = safety.validate_pre_intervention(bad_pct, "exp-1", environment_mode="isolated")
    assert ok is False
    assert any("exceeds" in v for v in violations)

    valid_action = MitigationAction(
        action_type=ActionType.TRAFFIC_SHEDDING,
        target_service="web",
        parameters={"shed_percentage": 10.0, "preserve_critical": True, "expiry_seconds": 30},
    )
    ok_prod, prod_violations = safety.validate_pre_intervention(valid_action, "exp-1", environment_mode="production")
    assert ok_prod is False
    assert any("production" in v.lower() for v in prod_violations)


def test_unsafe_post_intervention_triggers_automatic_rollback_and_restores_config():
    executor = FakeExecutor()
    safety = SafetyEngine(SafetyConstraints(max_critical_failure_rate=0.02, max_resource_utilization=0.85))
    ctrl = SkepticalController(executor=executor, safety=safety)
    pre = _pre_metrics()

    def unsafe_post(_action, _hyp):
        return ExperimentMetrics(
            goodput_rps=75.0,
            critical_request_success_rate=0.90,  # 10% failure > 2% limit
            p95_latency_ms=700.0,
            p99_latency_ms=1200.0,
            error_rate=0.12,
            cpu_utilization=0.92,  # > 85% limit
            memory_utilization=0.70,
            workload_rps=100.0,
            duration_seconds=30.0,
        )

    result = ctrl.run_loop(
        experiment_id="exp-unsafe",
        rca_suspects=_sample_suspects(),
        pre_metrics=pre,
        post_metrics_fn=unsafe_post,
    )
    assert result["final_decision"] == ControllerDecision.ROLLBACK.value
    assert result["rollback_status"]["rolled_back"] is True
    # Config must be restored to disabled state
    assert executor.get_config("web")["traffic_shedding"]["enabled"] is False
    assert any(e["kind"] == "auto_rollback_triggered" for e in result["safety_events"])


def test_ineffective_result_rolls_back_instead_of_escalating_the_intervention():
    executor = FakeExecutor()
    ctrl = SkepticalController(executor=executor)
    pre = _pre_metrics()

    def ineffective_post(_action, _hyp):
        return ExperimentMetrics(
            goodput_rps=68.0,  # -15% goodput
            critical_request_success_rate=0.99,
            p95_latency_ms=820.0,
            p99_latency_ms=1350.0,
            error_rate=0.10,
            rejected_requests=5,
            cpu_utilization=0.70,
            memory_utilization=0.65,
            workload_rps=100.0,
            duration_seconds=30.0,
        )

    result = ctrl.run_loop(
        experiment_id="exp-ineffective",
        rca_suspects=_sample_suspects(),
        pre_metrics=pre,
        post_metrics_fn=ineffective_post,
        max_iterations=1,
    )
    step = result["steps"][0]
    assert step["observed_outcome"]["evaluation"]["verdict"] == "ineffective"
    assert step["decision"] != ControllerDecision.INCREASE_CAUTIOUSLY.value
    assert step["decision"] == ControllerDecision.TEST_NEXT_HYPOTHESIS.value
    assert step["rollback_status"]["rolled_back"] is True
    assert executor.get_config("web")["traffic_shedding"]["enabled"] is False


def test_loop_abstains_when_no_untested_hypothesis_remains():
    ctrl = SkepticalController(executor=FakeExecutor())

    def post_fn(action, _hyp):
        if action.target_service == "web":
            return ExperimentMetrics(
                goodput_rps=68.0,
                critical_request_success_rate=0.99,
                p95_latency_ms=820.0,
                p99_latency_ms=1350.0,
                error_rate=0.10,
                rejected_requests=5,
                cpu_utilization=0.70,
                memory_utilization=0.65,
                workload_rps=100.0,
                duration_seconds=30.0,
            )
        return ExperimentMetrics(
            goodput_rps=50.0,
            critical_request_success_rate=0.98,
            p95_latency_ms=810.0,
            p99_latency_ms=1300.0,
            error_rate=0.12,
            rejected_requests=8,
            cpu_utilization=0.72,
            memory_utilization=0.66,
            workload_rps=100.0,
            duration_seconds=30.0,
        )

    result = ctrl.run_loop(
        experiment_id="exp-exhausted",
        rca_suspects=_sample_suspects(),
        pre_metrics=_pre_metrics(),
        post_metrics_fn=post_fn,
        max_iterations=4,
    )
    decisions = [step["decision"] for step in result["steps"]]
    assert ControllerDecision.TEST_NEXT_HYPOTHESIS.value in decisions
    assert result["final_decision"] == ControllerDecision.ABSTAIN.value
    assert "abstaining" in result["final_reasoning"]


def test_executor_failure_is_reported_and_rolled_back_without_attribute_error():
    class FailingExecutor(FakeExecutor):
        def apply(self, action, environment_id="isolated-testbed"):
            raise MitigationExecutionError(
                "simulated apply failure",
                record={"previous_config": self.configs[action.target_service]},
            )

    ctrl = SkepticalController(executor=FailingExecutor())
    result = ctrl.run_loop(
        experiment_id="exp-executor-failure",
        rca_suspects=_sample_suspects(),
        pre_metrics=_pre_metrics(),
        post_metrics_fn=lambda _action, _hyp: _pre_metrics(),
        max_iterations=1,
    )

    assert result["final_decision"] == ControllerDecision.ROLLBACK.value
    assert result["rollback_status"]["rolled_back"] is True
    assert any(event["kind"] == "executor_failure" for event in result["safety_events"])


def test_latency_only_artifact_does_not_prove_root_cause_and_switches_hypothesis():
    ctrl = SkepticalController(executor=FakeExecutor())
    pre = _pre_metrics()

    def post_fn(action, _hyp):
        if action.target_service == "web":
            # Latency dropped, but goodput collapsed and error rate rose -> latency-only artifact!
            return ExperimentMetrics(
                goodput_rps=50.0,
                critical_request_success_rate=0.99,
                p95_latency_ms=400.0,
                p99_latency_ms=700.0,
                error_rate=0.14,
                rejected_requests=45,
                cpu_utilization=0.60,
                memory_utilization=0.60,
                workload_rps=100.0,
                duration_seconds=30.0,
            )
        # Intervention on db actually heals the system
        return ExperimentMetrics(
            goodput_rps=96.0,
            critical_request_success_rate=0.995,
            p95_latency_ms=320.0,
            p99_latency_ms=520.0,
            error_rate=0.01,
            downstream_health={"db": 0.99, "web": 0.98},
            rejected_requests=2,
            cpu_utilization=0.52,
            memory_utilization=0.55,
            workload_rps=100.0,
            duration_seconds=30.0,
        )

    result = ctrl.run_loop(
        experiment_id="exp-switch",
        rca_suspects=_sample_suspects(),
        pre_metrics=pre,
        post_metrics_fn=post_fn,
        max_iterations=4,
    )
    decisions = [s["decision"] for s in result["steps"]]
    assert ControllerDecision.TEST_NEXT_HYPOTHESIS.value in decisions
    assert result["selected_hypothesis"]["service"] == "db"
    assert result["final_decision"] in (
        ControllerDecision.KEEP.value,
        ControllerDecision.INCREASE_CAUTIOUSLY.value,
    )


def test_inconclusive_workload_gathers_more_evidence_then_abstains():
    ctrl = SkepticalController(executor=FakeExecutor())
    pre = _pre_metrics()

    def non_comparable_post(_action, _hyp):
        return ExperimentMetrics(
            goodput_rps=82.0,
            critical_request_success_rate=0.99,
            p95_latency_ms=800.0,
            p99_latency_ms=1300.0,
            error_rate=0.07,
            cpu_utilization=0.65,
            memory_utilization=0.60,
            workload_rps=25.0,  # Not comparable to pre.workload_rps=100.0
            duration_seconds=30.0,
        )

    result = ctrl.run_loop(
        experiment_id="exp-abstain",
        rca_suspects=[_sample_suspects()[0]],
        pre_metrics=pre,
        post_metrics_fn=non_comparable_post,
        max_iterations=4,
    )
    decisions = [s["decision"] for s in result["steps"]]
    assert ControllerDecision.GATHER_MORE_EVIDENCE.value in decisions
    assert result["final_decision"] == ControllerDecision.ABSTAIN.value


def test_api_control_run_uses_real_experiment_adapter_and_replay(tmp_path, monkeypatch):
    pytest.importorskip("prometheus_client")
    from src import main as main_module
    monkeypatch.setenv("EXPERIMENT_STORE_DIR", str(tmp_path))
    main_module.experiment_store.directory = tmp_path
    main_module.control_persistence.url = ""

    calls = []

    def fake_real_run(experiment_id, settings):
        calls.append((experiment_id, settings))
        metrics = _pre_metrics().model_dump()
        return {
            "experiment_id": experiment_id,
            "environment_mode": "isolated",
            "started_at": "2026-12-02T00:00:00Z",
            "completed_at": "2026-12-02T00:00:10Z",
            "iterations": 2,
            "steps": [],
            "final_decision": "KEEP",
            "final_reasoning": "Real testbed mitigation improved goodput under comparable load.",
            "selected_hypothesis": {"service": "backend", "updated_belief": 0.62},
            "selected_mitigation": "traffic_shedding",
            "intervention_parameters": {"shed_percentage": 10.0},
            "rollback_status": {"rolled_back": False},
            "updated_belief_state": [],
            "safety_events": [],
            "audit_log": [],
            "saved_config": settings.model_dump(mode="json"),
            "rca": {
                "suspects": [
                    {"service": "backend", "hypothesis_score": 0.6, "uncertainty": 0.4, "evidence": []}
                ],
                "top_suspect": "backend",
            },
            "pre_workload": {
                "completed_at": "2026-12-02T00:00:04Z",
                "metrics": metrics,
                "rca_payload": {},
            },
            "post_workloads": [],
            "workload": settings.workload.model_dump(),
            "hypotheses_used": [],
            "service_priorities": {"backend": 0.8},
            "priority_rankings": [],
            "cleanup": {"verified": True, "errors": []},
            "fault": {"requested": settings.fault.model_dump()},
            "status": "completed",
        }

    monkeypatch.setattr(main_module.real_control_experiment, "run", fake_real_run)
    client = TestClient(main_module.app)
    exp = client.post("/api/experiments", json={"project_id": "demo", "name": "Phase 3 test"}).json()
    eid = exp["id"]

    run_resp = client.post(
        f"/api/experiments/{eid}/control/run",
        json={
            "fault": {"target_service": "backend", "mode": "slow", "latency_ms": 250},
            "workload": {"target_rps": 10, "duration_seconds": 2, "concurrency": 5},
            "max_iterations": 2,
        },
    )
    assert run_resp.status_code == 200, run_resp.text
    data = run_resp.json()
    assert data["control"]["final_decision"] == "KEEP"
    assert data["control"]["pre_workload"]["metrics"]["workload_rps"] == 100.0
    assert calls and calls[0][1].fault.target_service == "backend"

    replay_resp = client.post(f"/api/experiments/{eid}/control/replay")
    assert replay_resp.status_code == 200, replay_resp.text
    replay = replay_resp.json()
    assert replay["deterministic_claim"] is False
    assert replay["same_final_decision"] is True


def test_api_control_run_duplicate_guard(tmp_path, monkeypatch):
    pytest.importorskip("prometheus_client")
    from src import main as main_module
    monkeypatch.setenv("EXPERIMENT_STORE_DIR", str(tmp_path))
    main_module.experiment_store.directory = tmp_path
    client = TestClient(main_module.app)
    exp = client.post("/api/experiments", json={"project_id": "demo", "name": "Duplicate guard"}).json()
    eid = exp["id"]

    main_module.control_runs_in_progress.add(eid)
    try:
        response = client.post(f"/api/experiments/{eid}/control/run", json={})
    finally:
        main_module.control_runs_in_progress.discard(eid)
    assert response.status_code == 409
