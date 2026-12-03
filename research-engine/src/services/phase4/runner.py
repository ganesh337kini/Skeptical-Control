"""Phase 4 batch runner: expands a spec into trials and executes them
serially against the isolated testbed.

Trial structure (identical for every approach):

    verify isolated -> reset configs+metrics -> healthy baseline workload
    -> [inject + verify fault] -> faulted workload + RCA (+ optional
    corruption) -> approach-specific intervention + post windows
    -> clear fault -> restore configs -> verify -> recovery workload
    -> aggregate measured metrics -> persist

Ground truth (fault target/mode) is stored on the trial record for the
Evaluation layer only; it is passed to ``run_approach`` solely when the
approach kind is ``oracle``.
"""
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from src.services.control.evaluator import ExperimentEvaluator
from src.services.control.mitigation_executor import MitigationExecutor
from src.services.control.models import ExperimentMetrics, SafetyConstraints
from src.services.control.safety import SafetyEngine
from src.services.control.testbed_client import (
    ControlTestbedClient,
    TestbedError,
    TestbedUnavailable,
)
from src.services.control.workload import HttpWorkloadRunner
from src.services.phase4.approaches import (
    ApproachContext,
    ApproachOutcome,
    run_approach,
)
from src.services.phase4.models import (
    APPROACHES,
    SCENARIOS,
    ApproachSpec,
    Phase4BatchSpec,
    ScenarioSpec,
    TrialResult,
    TrialWindowMetrics,
    sanitize_json,
)
from src.services.phase4.rca_corruption import corrupt_ranking
from src.services.phase4.stats import analyse_batch
from src.services.rca import ExplainableRCA as RCAEngine
from src.services.service_priority import ServicePriority as PriorityEngine


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _scenario_with_overrides(
    spec: Phase4BatchSpec, name: str
) -> ScenarioSpec:
    base = SCENARIOS[name]
    fault_overrides = (spec.scenario_fault_overrides or {}).get(name) or {}
    if base.fault is not None and fault_overrides:
        fault = base.fault.model_copy(update=fault_overrides)
        return base.model_copy(update={"fault": fault})
    return base


def _workload_for(
    spec: Phase4BatchSpec, scenario: ScenarioSpec, seed: int
):
    from src.services.control.workload import WorkloadSettings

    data = spec.workload.model_dump()
    data["seed"] = int(seed)
    data["target_rps"] = float(data["target_rps"]) * float(
        scenario.workload_rps_scale
    )
    if scenario.critical_fraction is not None:
        data["critical_fraction"] = float(scenario.critical_fraction)
    overrides = (spec.scenario_workload_overrides or {}).get(scenario.name) or {}
    data.update(overrides)
    return WorkloadSettings(**data)


def _effective_approach_spec(spec: Phase4BatchSpec, approach_name: str) -> ApproachSpec:
    """Named approach plus this batch's ``approach_overrides`` merged on top."""
    approach_spec = APPROACHES[approach_name].model_copy(deep=True)
    approach_overrides = (spec.approach_overrides or {}).get(approach_name) or {}
    if not approach_overrides:
        return approach_spec
    data = approach_spec.model_dump(mode="python")
    for key, value in approach_overrides.items():
        if key == "safety_constraints" and isinstance(value, dict):
            merged = dict(data.get("safety_constraints") or {})
            merged.update(value)
            data["safety_constraints"] = merged
        else:
            data[key] = value
    return ApproachSpec(**data)


def _is_unsafe_approach(spec: ApproachSpec) -> bool:
    return spec.kind == "skeptical" and (
        not spec.use_rollback or not spec.use_safety_checks
    )


def _priorities_for(rca_payload, suspects):
    engine = PriorityEngine()
    affected = [item["service"] for item in suspects]
    rankings = engine.rank(
        {
            "affected_services": affected,
            "business_criticality": {"gateway": 0.90, "backend": 0.95},
            "dependency_impact": {"gateway": 0.75, "backend": 0.65},
            "failure_severity": {
                item["service"]: float(item.get("hypothesis_score", 0.0))
                for item in suspects
            },
            "urgency": {
                item["service"]: float(item.get("hypothesis_score", 0.0))
                for item in suspects
            },
        }
    )
    return {i["service"]: float(i.get("priority_score", 0.5)) for i in rankings}, rankings


def _window(trial_windows: List[TrialWindowMetrics], phase: str,
            result: Dict[str, Any]) -> TrialWindowMetrics:
    tw = TrialWindowMetrics(
        phase=phase,
        metrics=result.get("metrics") or {},
        status_counts=result.get("status_counts") or {},
        counters_delta=result.get("counters_delta") or {},
        started_at=result.get("started_at"),
        completed_at=result.get("completed_at"),
    )
    trial_windows.append(tw)
    return tw


def _rate(delta: Dict[str, int], num: str, den: str) -> Optional[float]:
    d = int(delta.get(den, 0) or 0)
    if d <= 0:
        return None
    return round(int(delta.get(num, 0) or 0) / d, 4)


def _collateral_impact(
    fault_target: Optional[str],
    windows: List[TrialWindowMetrics],
) -> Dict[str, Any]:
    """Collateral impact on the service that was NOT faulted.

    For each post window we compare the unaffected service's own server-side
    error rate (error_total / requests_total from its /__control/metrics
    counters) against the faulted window. This is a real measurement of how
    the intervention affected a service the diagnosis did not target.
    """
    if not fault_target or len(windows) < 2:
        return {"value": None, "detail": "no unaffected service or <2 windows"}
    unaffected = "gateway" if fault_target == "backend" else "backend"
    faulted = next((w for w in windows if w.phase == "faulted"), None) \
        or next((w for w in windows if w.phase == "baseline"), None)
    if faulted is None:
        return {"value": None, "detail": "no reference window"}

    def err_rate(window: TrialWindowMetrics) -> Optional[float]:
        delta = (window.counters_delta or {}).get(unaffected) or {}
        return _rate(delta, "error_total", "requests_total")

    base_rate = err_rate(faulted)
    impacts = []
    for w in windows:
        if w.phase not in {"post"}:
            continue
        rate = err_rate(w)
        if rate is None or base_rate is None:
            continue
        impacts.append(round(max(0.0, rate - base_rate), 4))
    value = max(impacts) if impacts else None
    return {
        "value": value,
        "unaffected_service": unaffected,
        "faulted_window_rate": base_rate,
        "detail": "max increase in unaffected-service error rate, post vs faulted",
    }


class Phase4Runner:
    """Executes Phase 4 batches serially against the isolated testbed."""

    def __init__(
        self,
        client: Optional[ControlTestbedClient] = None,
        executor: Optional[MitigationExecutor] = None,
        rca_engine: Optional[RCAEngine] = None,
        safety: Optional[SafetyEngine] = None,
        evaluator: Optional[ExperimentEvaluator] = None,
        persistence: Any = None,
    ):
        self.client = client or ControlTestbedClient(
            gateway_url="http://localhost:18080",
            backend_url="http://localhost:18081",
        )
        self.executor = executor or MitigationExecutor(client=self.client)
        self.rca_engine = rca_engine or RCAEngine()
        self.safety = safety or SafetyEngine()
        self.evaluator = evaluator or ExperimentEvaluator()
        self.runner = HttpWorkloadRunner(self.client)
        if persistence is None:
            from src.services.phase4.persistence import ExperimentPersistence
            persistence = ExperimentPersistence()
        self.persistence = persistence

    # ------------------------------------------------------------- helpers
    def _verify_isolated(self) -> Dict[str, Any]:
        services = {}
        for service in self.client.services:
            if not self.client.available(service):
                raise TestbedUnavailable(
                    f"Isolated testbed service {service!r} is unavailable"
                )
            health = self.client.health(service)
            mode = str(health.get("environment_mode", "")).lower()
            if mode != "isolated":
                raise TestbedUnavailable(
                    f"Refusing Phase 4 run: {service} environment_mode={mode!r}"
                )
            services[service] = health
        return services

    def _reset_testbed(self) -> None:
        for service in self.client.services:
            self.client.reset_config(service)
            self.client.reset_metrics(service)

    def _clear_all_faults(self) -> None:
        for service in self.client.services:
            try:
                self.client.clear_fault(service)
            except TestbedError:
                pass

    def _cleanup(self) -> Dict[str, Any]:
        cleanup: Dict[str, Any] = {"configs": [], "faults": {}, "verified": False,
                                   "errors": []}
        try:
            cleanup["configs"] = self.executor.rollback_all()
        except Exception as exc:  # MitigationExecutionError or TestbedError
            cleanup["errors"].append(f"config restore failed: {exc}")
        self._clear_all_faults()
        try:
            snapshots = self.client.snapshot_configs()
            faults = {
                s: self.client.get_fault(s) for s in self.client.services
            }
            cleanup["verified_configs"] = snapshots
            cleanup["verified_faults"] = faults
            cleanup["verified"] = all(
                not any(
                    bool(section.get("enabled"))
                    for section in config.values()
                    if isinstance(section, dict)
                )
                for config in snapshots.values()
            ) and all(
                (f.get("mode") in (None, "none")) for f in faults.values()
            )
        except TestbedError as exc:
            cleanup["errors"].append(f"cleanup verification failed: {exc}")
        return cleanup

    # ------------------------------------------------------------- one trial
    def run_trial(
        self,
        *,
        batch_id: str,
        spec: Phase4BatchSpec,
        scenario_name: str,
        approach_name: str,
        corruption_level: float,
        trial_index: int,
        cell_seed: int,
        cancel_event: Optional[threading.Event] = None,
    ) -> TrialResult:
        started = _utcnow()
        t0 = time.monotonic()
        scenario = _scenario_with_overrides(spec, scenario_name)
        approach_spec = _effective_approach_spec(spec, approach_name)
        workload = _workload_for(spec, scenario, cell_seed + trial_index)
        trial_seed = cell_seed + trial_index
        short = uuid.uuid4().hex[:8]
        trial_id = f"{batch_id}-{short}"

        result = TrialResult(
            trial_id=trial_id,
            batch_id=batch_id,
            scenario=scenario_name,
            approach=approach_name,
            approach_kind=approach_spec.kind,
            corruption_level=float(corruption_level),
            seed=int(trial_seed),
            workload_config=workload.model_dump(),
            approach_config=approach_spec.model_dump(mode="json"),
            started_at=started,
        )

        windows: List[TrialWindowMetrics] = []
        fault_config: Optional[Dict[str, Any]] = None
        fault_target: Optional[str] = None
        rca_ranking: List[Dict[str, Any]] = []
        corrupted_ranking: List[Dict[str, Any]] = []
        corruption_config: Dict[str, Any] = {}
        rca_top1_correct: Optional[bool] = None
        outcome: Optional[ApproachOutcome] = None
        cleanup: Dict[str, Any] = {}
        ground_truth: Dict[str, Any] = {}

        def cancelled() -> bool:
            return bool(cancel_event and cancel_event.is_set())

        try:
            if cancelled():
                raise RuntimeError("Trial cancelled before start")
            self._verify_isolated()
            self.runner.settings_from(workload)
            self._reset_testbed()

            # 1. Healthy baseline window (always run — it is the reference for
            #    every comparison and detects unnecessary interventions).
            baseline = self.runner.run("baseline")
            _window(windows, "baseline", baseline)

            # Clean metric window for fault/RCA evidence.
            for service in self.client.services:
                self.client.reset_metrics(service)

            # 2. Fault injection + verification (skipped for healthy scenario).
            fault_readback: Dict[str, Any] = {}
            if scenario.fault is not None:
                fault_target = scenario.fault.target_service
                fault_payload = scenario.fault.model_dump()
                self.client.set_fault(fault_target, fault_payload)
                fault_readback = self.client.get_fault(fault_target)
                expected_mode = scenario.fault.mode
                actual_mode = fault_readback.get("mode", "none")
                if actual_mode != expected_mode:
                    raise RuntimeError(
                        f"Fault verification failed: requested mode={expected_mode}, "
                        f"readback mode={actual_mode}"
                    )
                fault_config = {
                    "requested": fault_payload,
                    "readback": fault_readback,
                }
                ground_truth = {
                    "target_service": fault_target,
                    "mode": expected_mode,
                    "fault_config": fault_config,
                }

            # 3. Faulted window + RCA (for healthy, the baseline window doubles
            #    as pre-intervention evidence — no second window is run).
            if scenario.fault is not None:
                pre_window = self.runner.run("faulted")
            else:
                pre_window = baseline
            _window(windows, "faulted", pre_window)

            rca_result = self.rca_engine.analyze(pre_window["rca_payload"])
            rca_ranking = rca_result.get("suspects") or []

            # 4. Injected ranking corruption (evaluation knob; never fed back
            #    into ground truth).
            suspects_used, corruption_config = corrupt_ranking(
                rca_ranking,
                corruption_level,
                seed=trial_seed,
                trial_index=trial_index,
            )
            corrupted_ranking = suspects_used

            # Measured RCA accuracy — computed HERE in the evaluation layer.
            raw_top = rca_ranking[0]["service"] if rca_ranking else None
            used_top = suspects_used[0]["service"] if suspects_used else None
            if fault_target:
                rca_top1_correct = raw_top == fault_target
            result.measured_rca_top1_accuracy_inputs = {
                "raw_top_suspect": raw_top,
                "used_top_suspect": used_top,
                "ground_truth_target": fault_target,
                "top1_correct_uncorrupted": rca_top1_correct,
                "top1_correct_after_corruption": (
                    used_top == fault_target if fault_target else None
                ),
            }

            if not suspects_used:
                raise RuntimeError("RCA produced no hypotheses")

            priorities, priority_rankings = _priorities_for(
                pre_window["rca_payload"], suspects_used
            )
            pre_metrics = ExperimentMetrics(**pre_window["metrics"])

            # 5. Approach dispatch. Ground truth is exposed ONLY to oracle.
            is_oracle = approach_spec.kind == "oracle"
            ctx = ApproachContext(
                trial_id=trial_id,
                client=self.client,
                runner=self.runner,
                executor=self.executor,
                safety=self.safety,
                evaluator=self.evaluator,
                workload=workload,
                fault_target=fault_target if is_oracle else None,
                ground_truth=ground_truth if is_oracle else None,
                rca_suspects=[dict(s) for s in suspects_used],
                service_priorities=priorities,
                constraints=approach_spec.safety_constraints or SafetyConstraints(),
                pre_metrics=pre_metrics,
                fault_active=scenario.fault is not None,
            )
            outcome = run_approach(ctx, approach_spec)
            for post in outcome.post_windows:
                _window(windows, "post", post)

            # 6. Clear fault + restore configs, verify, recovery window.
            self._clear_all_faults()
            cleanup = self._cleanup()
            if cancelled():
                result.status = "cancelled"
            else:
                recovery = self.runner.run("recovery")
                _window(windows, "recovery", recovery)
        except Exception as exc:
            # Best-effort cleanup so one failed trial cannot poison the next.
            try:
                cleanup = self._cleanup()
            except Exception:
                cleanup = {"verified": False, "errors": ["cleanup failed"]}
            result.status = "failed"
            result.error = f"{type(exc).__name__}: {exc}"
            result.completed_at = _utcnow()
            result.duration_seconds = round(time.monotonic() - t0, 2)
            result.cleanup = cleanup
            result.windows = windows
            result.rca_ranking = rca_ranking
            result.corrupted_ranking = corrupted_ranking
            result.corruption_config = corruption_config
            result.rca_top1_correct = rca_top1_correct
            result.ground_truth = ground_truth
            self._persist_quietly(result)
            return result

        # ------------------------------------------------- aggregation
        result.windows = windows
        result.rca_ranking = rca_ranking
        result.corrupted_ranking = corrupted_ranking
        result.corruption_config = corruption_config
        result.rca_top1_correct = rca_top1_correct
        result.ground_truth = ground_truth
        result.cleanup = cleanup
        result.status = "completed" if cleanup.get("verified") else "completed_cleanup_warning"
        if not cleanup.get("verified"):
            result.error = "cleanup verification incomplete: " + "; ".join(
                cleanup.get("errors") or []
            )

        by_phase = {w.phase: w for w in windows}
        baseline_m = by_phase.get("baseline")
        faulted_m = by_phase.get("faulted") or baseline_m
        post_windows = [w for w in windows if w.phase == "post"]
        outcome_m = post_windows[-1] if post_windows else faulted_m
        recovery_m = by_phase.get("recovery")

        def pick(w, key):
            return (w.metrics.get(key) if w else None)

        # Harmful / unnecessary intervention accounting
        harmful = 0
        misdirected = 0
        unnecessary = 0
        fault_svc = fault_target
        for i, w in enumerate(post_windows):
            pre_metrics = ExperimentMetrics(**faulted_m.metrics) if faulted_m else None
            post_metrics = ExperimentMetrics(**w.metrics)
            if pre_metrics is not None and w.phase == "post":
                shed_frac = (
                    post_metrics.rejected_requests / post_metrics.request_count
                    if post_metrics.request_count else 0.0
                )
                ev = self.evaluator.evaluate(
                    pre_metrics, post_metrics, allowed_shed_fraction=shed_frac
                )
                if ev["verdict"] in {"harmful", "artifact"}:
                    harmful += 1
        # Approach-reported harmful count takes precedence for skeptical
        # (it uses per-step evaluator verdicts on comparable windows).
        if outcome is not None and outcome.harmful_interventions:
            harmful = max(harmful, outcome.harmful_interventions)

        intervention_targets = []
        for rec in (outcome.intervention_history if outcome else []):
            action = rec.get("action") or {}
            if isinstance(action, dict):
                tgt = action.get("target_service") or rec.get("target_service")
            else:
                tgt = rec.get("target_service")
            if tgt:
                intervention_targets.append(tgt)
            elif rec.get("service"):
                intervention_targets.append(rec["service"])
        for tgt in intervention_targets:
            if scenario.fault is None:
                unnecessary += 1
            elif fault_svc and tgt != fault_svc:
                misdirected += 1

        # Recovery check vs baseline
        recovered = None
        if baseline_m and recovery_m:
            b = baseline_m.metrics
            r = recovery_m.metrics
            recovered = bool(
                float(r.get("goodput_rps", 0)) >= 0.9 * float(b.get("goodput_rps", 0))
                and float(r.get("critical_request_success_rate", 0))
                >= float(b.get("critical_request_success_rate", 1)) - 0.02
            )

        collateral = _collateral_impact(fault_svc, windows)

        def metric_bundle(w):
            if w is None:
                return {}
            m = w.metrics
            return {
                "goodput_rps": m.get("goodput_rps"),
                "critical_request_success_rate": m.get("critical_request_success_rate"),
                "p95_latency_ms": m.get("p95_latency_ms"),
                "p99_latency_ms": m.get("p99_latency_ms"),
                "error_rate": m.get("error_rate"),
                "recovery_time_seconds": m.get("recovery_time_seconds"),
                "rejected_requests": m.get("rejected_requests"),
                "shed_requests": m.get("shed_requests"),
                "request_count": m.get("request_count"),
            }

        aggregated = {
            "baseline": metric_bundle(baseline_m),
            "faulted": metric_bundle(faulted_m),
            "outcome": metric_bundle(outcome_m),
            "recovery": metric_bundle(recovery_m),
            "deltas": {
                "outcome_vs_faulted": {
                    "goodput_rps": round(
                        (pick(outcome_m, "goodput_rps") or 0)
                        - (pick(faulted_m, "goodput_rps") or 0), 4),
                    "critical_request_success_rate": round(
                        (pick(outcome_m, "critical_request_success_rate") or 0)
                        - (pick(faulted_m, "critical_request_success_rate") or 0), 4),
                    "error_rate": round(
                        (pick(outcome_m, "error_rate") or 0)
                        - (pick(faulted_m, "error_rate") or 0), 4),
                },
            },
            # Primary analysis metrics (outcome window under active fault)
            "goodput_rps": pick(outcome_m, "goodput_rps") or 0.0,
            "critical_request_success_rate": pick(outcome_m, "critical_request_success_rate") or 0.0,
            "p95_latency_ms": pick(outcome_m, "p95_latency_ms") or 0.0,
            "p99_latency_ms": pick(outcome_m, "p99_latency_ms") or 0.0,
            "error_rate": pick(outcome_m, "error_rate") or 0.0,
            "recovery_time_seconds": pick(recovery_m, "recovery_time_seconds") or 0.0,
            "rejected_requests": pick(outcome_m, "rejected_requests") or 0,
            "harmful_interventions": harmful,
            "unnecessary_interventions": unnecessary,
            "misdirected_interventions": misdirected,
            "collateral_impact": collateral.get("value"),
            "collateral_detail": collateral,
            "rollback_count": outcome.rollback_count if outcome else 0,
            "rollback_success_count": outcome.rollback_success_count if outcome else 0,
            "interventions_applied": outcome.interventions_applied if outcome else 0,
            "intervention_duration_seconds": round(
                outcome.intervention_duration_seconds, 2) if outcome else 0.0,
            "intervention_cost": round(outcome.intervention_cost, 4) if outcome else 0.0,
            "recovered_within_window": recovered,
            "n_post_windows": len(post_windows),
        }

        final_outcome = {
            "approach": approach_name,
            "approach_kind": approach_spec.kind,
            "notes": outcome.notes if outcome else [],
            "unsafe_simulation": bool(outcome and outcome.unsafe_simulation),
            "decisions": outcome.decisions if outcome else [],
            "final_decision": (
                (outcome.controller_result or {}).get("final_decision")
                if outcome and outcome.controller_result
                else None
            ),
            "kept_intervention": bool(post_windows),
        }

        result.intervention_history = (
            outcome.intervention_history if outcome else []
        )
        result.decisions = outcome.decisions if outcome else []
        result.belief_history = outcome.belief_history if outcome else []
        result.safety_events = outcome.safety_events if outcome else []
        result.audit_log = outcome.audit_log if outcome else []
        result.rollback_count = outcome.rollback_count if outcome else 0
        result.rollback_success_count = (
            outcome.rollback_success_count if outcome else 0
        )
        result.harmful_interventions = harmful
        result.unnecessary_interventions = unnecessary
        result.interventions_applied = (
            outcome.interventions_applied if outcome else 0
        )
        result.intervention_duration_seconds = (
            outcome.intervention_duration_seconds if outcome else 0.0
        )
        result.intervention_cost = outcome.intervention_cost if outcome else 0.0
        result.aggregated_metrics = aggregated
        result.final_outcome = final_outcome
        result.completed_at = _utcnow()
        result.duration_seconds = round(time.monotonic() - t0, 2)
        result.rca_top1_correct = rca_top1_correct

        self._persist_quietly(result)
        return result

    def _persist_quietly(self, result: TrialResult) -> None:
        try:
            record = self.persistence.persist_trial(
                sanitize_json(result.model_dump(mode="json"))
            )
            result.final_outcome["persistence"] = record
        except Exception as exc:
            result.final_outcome["persistence"] = {
                "enabled": True,
                "error": str(exc),
            }

    # ------------------------------------------------------------- batches
    def iter_cells(self, spec: Phase4BatchSpec):
        """Yield (scenario, approach, corruption_level, trial_index, cell_seed)
        tuples. cell_seed is shared by all approaches inside a
        (scenario, corruption_level) cell so trials are paired by seed."""
        pair_index = 0
        for scenario_name in spec.scenarios:
            for corruption in spec.corruption_levels:
                cell_seed = spec.base_seed + pair_index * 1000
                pair_index += 1
                for approach_name in spec.approaches:
                    for trial_index in range(spec.trials_per_cell):
                        yield (
                            scenario_name,
                            approach_name,
                            float(corruption),
                            trial_index,
                            cell_seed,
                        )

    def run_batch(
        self,
        spec: Phase4BatchSpec,
        *,
        batch_id: Optional[str] = None,
        cancel_event: Optional[threading.Event] = None,
        progress_cb: Optional[Any] = None,
    ) -> Dict[str, Any]:
        batch_id = batch_id or f"p4{uuid.uuid4().hex[:8]}"
        batch: Dict[str, Any] = {
            "batch_id": batch_id,
            "name": spec.name,
            "description": spec.description,
            "status": "running",
            "spec": spec.model_dump(mode="json"),
            "progress": {"total": 0, "completed": 0, "failed": 0,
                         "cancelled": 0, "current": None},
            "trials": [],
            "started_at": _utcnow(),
            "analysis": None,
        }
        unsafe = [
            name for name in spec.approaches
            if _is_unsafe_approach(_effective_approach_spec(spec, name))
        ]
        if unsafe and not spec.allow_unsafe_simulations:
            raise ValueError(
                "Approaches require allow_unsafe_simulations=true: "
                + ", ".join(unsafe)
            )
        cells = list(self.iter_cells(spec))
        batch["progress"]["total"] = len(cells)

        for scenario_name, approach_name, corruption, trial_index, cell_seed in cells:
            if cancel_event and cancel_event.is_set():
                batch["status"] = "cancelled"
                break
            batch["progress"]["current"] = (
                f"{scenario_name}/{approach_name}/c{int(corruption*100)}/t{trial_index}"
            )
            trial = self.run_trial(
                batch_id=batch_id,
                spec=spec,
                scenario_name=scenario_name,
                approach_name=approach_name,
                corruption_level=corruption,
                trial_index=trial_index,
                cell_seed=cell_seed,
                cancel_event=cancel_event,
            )
            batch["trials"].append(sanitize_json(trial.model_dump(mode="json")))
            if trial.status == "failed":
                batch["progress"]["failed"] += 1
            elif trial.status == "cancelled":
                batch["progress"]["cancelled"] += 1
            else:
                batch["progress"]["completed"] += 1
            if progress_cb:
                try:
                    progress_cb(batch)
                except Exception:
                    pass

        if batch["status"] == "running":
            batch["status"] = "completed"
        batch["completed_at"] = _utcnow()
        batch["n_trials"] = len(batch["trials"])
        batch["n_completed"] = sum(
            1 for t in batch["trials"] if t.get("status") == "completed"
        )
        batch["n_failed"] = sum(
            1 for t in batch["trials"] if t.get("status") == "failed"
        )
        try:
            batch["analysis"] = sanitize_json(
                analyse_batch(batch["trials"], spec_echo=spec.model_dump(mode="json"))
            )
        except Exception as exc:
            batch["analysis"] = {"error": f"analysis failed: {exc}"}
        try:
            record = self.persistence.persist_batch(sanitize_json(batch))
            batch["persistence"] = record
        except Exception as exc:
            batch["persistence"] = {"enabled": True, "error": str(exc)}
        return batch
