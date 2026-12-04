from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from contextlib import asynccontextmanager
import os
import asyncio
import threading
import uuid
from pathlib import Path
from typing import Optional

from src.services.inspector import ProjectInspector
from prometheus_client import make_asgi_app
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from src.services.orchestrator import DockerOrchestrator
from src.services.inventory import ServiceInventory
from src.services.telemetry import ProjectTelemetryCollector, TelemetryUnavailable
from src.services.docker_faults import DockerFaultController, FaultInjectionError
from src.services.experiment_store import ExperimentStore
from src.services.rca import ExplainableRCA
from src.services.service_priority import ServicePriority
from src.services.experimentation import WorkloadRunner, ToxiproxyController
from src.services.control import (
    ActionType,
    ControlPersistence,
    ControlPersistenceError,
    ControlTestbedClient,
    MitigationExecutionError,
    MitigationExecutor,
    RealControlExperiment,
    RealExperimentError,
    RealExperimentSettings,
    SafetyConstraints,
    SafetyEngine,
    TestbedFaultSettings,
    WorkloadSettings,
)
from src.services.phase4.models import (
    APPROACHES,
    SCENARIOS,
    Phase4BatchSpec,
    sanitize_json,
)
from src.services.phase4.persistence import ExperimentPersistence
from src.services.phase4.runner import (
    Phase4Runner,
    _effective_approach_spec,
    _is_unsafe_approach,
)
from datetime import datetime
from typing import Any, Dict, List


class InspectRequest(BaseModel):
    project_id: str
    upload_path: str


class StartEnvironmentRequest(BaseModel):
    project_id: str
    upload_path: str


class CreateExperimentRequest(BaseModel):
    project_id: str
    project_version: Optional[str] = None
    environment_id: Optional[str] = None
    name: str = "Untitled experiment"


class WorkloadRequest(BaseModel):
    users: int = 10
    spawn_rate: int = 10
    duration: str = "60s"
    duration_seconds: int = 60
    host: str = "http://web:80"
    endpoint_selection: list[str] = ["/"]
    profile: str = "baseline"
    locustfile: str = "/app/locust/locustfile.py"


class FaultRequest(BaseModel):
    target_service: str
    fault_type: str
    intensity: int
    duration_seconds: int = 60
    jitter_ms: int = 0


class RCARequest(BaseModel):
    metrics: dict = {}
    logs: list = []
    traces: list = []
    services: list = []
    dependencies: list = []


class PriorityRequest(BaseModel):
    affected_services: list
    business_criticality: dict = {}
    dependency_impact: dict = {}
    failure_severity: dict = {}
    urgency: dict = {}


class ControlRunRequest(BaseModel):
    """A real control experiment against the isolated testbed.

    There are deliberately no synthetic metric fields and no default suspect list:
    pre/post telemetry, RCA hypotheses and service priorities are produced by the run.
    """

    fault: TestbedFaultSettings = TestbedFaultSettings()
    workload: WorkloadSettings = WorkloadSettings(
        target_rps=24.0,
        duration_seconds=6.0,
        concurrency=24,
        critical_fraction=0.25,
        request_timeout_seconds=3.0,
        seed=42,
    )
    available_actions: List[ActionType] = [
        ActionType.TRAFFIC_SHEDDING,
        ActionType.RETRY_CONTROL,
        ActionType.CONCURRENCY_CONTROL,
    ]
    safety_constraints: Optional[SafetyConstraints] = None
    environment_mode: str = "isolated"
    max_iterations: int = 4
    # Optional explicit hypotheses for controlled evaluation. The default path
    # always runs Phase 2 RCA on the pre-intervention telemetry.
    rca_suspects: Optional[List[Dict[str, Any]]] = None
    service_priorities: Dict[str, float] = {}


class EmergencyStopRequest(BaseModel):
    reason: str = "Operator triggered emergency stop"

WORKSPACE_DIR = Path(os.getenv('WORKSPACE_DIR', '/app/workspaces'))
UPLOAD_DIR = Path(os.getenv('UPLOAD_DIR', '/app/uploads'))

# Create directories if they don't exist
WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

inspector = ProjectInspector(UPLOAD_DIR, WORKSPACE_DIR)
orchestrator = DockerOrchestrator(WORKSPACE_DIR)
service_inventory = ServiceInventory(WORKSPACE_DIR, orchestrator)
telemetry_collector = ProjectTelemetryCollector(service_inventory)
docker_fault_controller = DockerFaultController(orchestrator, service_inventory)
experiment_store = ExperimentStore()
rca_engine = ExplainableRCA()
priority_engine = ServicePriority()
workload_runner = WorkloadRunner()
toxiproxy = ToxiproxyController()
control_testbed_client = ControlTestbedClient(
    gateway_url=os.getenv("CONTROL_TESTBED_URL", "http://localhost:18080"),
    backend_url=os.getenv("CONTROL_TESTBED_BACKEND_URL", "http://localhost:18081"),
    token=os.getenv("CONTROL_TESTBED_TOKEN", ""),
    timeout_seconds=float(os.getenv("CONTROL_TESTBED_TIMEOUT_SECONDS", "8")),
)
mitigation_executor = MitigationExecutor(client=control_testbed_client)
safety_engine = SafetyEngine()
real_control_experiment = RealControlExperiment(
    client=control_testbed_client,
    executor=mitigation_executor,
    rca_engine=rca_engine,
    priority_engine=priority_engine,
    safety=safety_engine,
)
control_persistence = ControlPersistence()
control_run_lock = threading.Lock()
control_runs_in_progress: set[str] = set()

# Phase 4 scientific evaluation. A single batch may run at a time because all
# trials share the one isolated testbed.
experiment_persistence = ExperimentPersistence()
phase4_runner = Phase4Runner(
    client=control_testbed_client,
    executor=mitigation_executor,
    safety=safety_engine,
    persistence=experiment_persistence,
)
phase4_lock = threading.Lock()
phase4_batches: Dict[str, Dict[str, Any]] = {}
phase4_cancel_events: Dict[str, threading.Event] = {}
phase4_active_batch: Optional[str] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    print("Research engine starting up...")
    yield
    # Shutdown
    print("Research engine shutting down...")


app = FastAPI(
    title="Skeptical Control Research Engine",
    description="Project inspection and Docker orchestration service",
    version="1.0.0",
    lifespan=lifespan
)

metrics_app = make_asgi_app()
app.mount("/metrics", metrics_app)
FastAPIInstrumentor.instrument_app(app)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health_check():
    return {"status": "ok", "service": "research-engine"}


@app.post("/api/projects/inspect")
async def inspect_project(request: InspectRequest):
    try:
        result = await inspector.inspect(request.project_id, request.upload_path)
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/environments/start")
async def start_environment(request: StartEnvironmentRequest):
    try:
        # Extract and validate the uploaded ZIP first — the orchestrator only
        # starts environments from an existing workspace.
        await inspector.inspect(request.project_id, request.upload_path)
        result = await orchestrator.start_environment(request.project_id, request.upload_path)
        return result
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/environments/{environment_id}/status")
async def get_environment_status(environment_id: str):
    try:
        status = await orchestrator.get_status(environment_id)
        return status
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/environments/{environment_id}/stop")
async def stop_environment(environment_id: str):
    try:
        result = await orchestrator.stop_environment(environment_id)
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/environments/{environment_id}/logs")
async def get_environment_logs(environment_id: str, service_name: Optional[str] = None):
    try:
        logs = await orchestrator.get_logs(environment_id, service_name)
        return logs
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ---------------------------------------------------------------------------
# Uploaded-project service inventory, telemetry and docker-level faults.
# These operate on the discovered compose services of a specific project.
# ---------------------------------------------------------------------------

@app.get("/api/projects/{project_id}/services")
async def get_project_services(project_id: str, include_stats: bool = True):
    try:
        return service_inventory.get_inventory(project_id, include_stats=include_stats)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/projects/{project_id}/telemetry")
async def collect_project_telemetry(
    project_id: str,
    duration: int = 20,
    workload_service: Optional[str] = None,
    workload_path: Optional[str] = None,
    workload_rate: float = 1.0,
):
    duration = max(1, min(duration, 60))
    workload = None
    if workload_service and workload_path:
        # Bounded, caller-configured workload; rate capped to protect the env.
        workload = {
            "service": workload_service,
            "path": workload_path[:200],
            "rate": max(0.1, min(float(workload_rate), 5.0)),
        }
    try:
        return await telemetry_collector.collect(
            project_id, duration_seconds=duration, workload=workload
        )
    except TelemetryUnavailable as e:
        raise HTTPException(status_code=409, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/projects/{project_id}/faults", status_code=201)
async def inject_project_fault(project_id: str, request: FaultRequest):
    try:
        return await docker_fault_controller.apply(
            project_id,
            request.target_service,
            request.fault_type,
            request.intensity,
            request.duration_seconds,
        )
    except FaultInjectionError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/projects/{project_id}/faults")
async def list_project_faults(project_id: str):
    return {"faults": docker_fault_controller.list_active(project_id)}


@app.post("/api/projects/{project_id}/faults/{fault_id}/cleanup")
async def cleanup_project_fault(project_id: str, fault_id: str):
    try:
        return await docker_fault_controller.remove(project_id, fault_id)
    except FaultInjectionError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/experiments")
async def create_experiment(request: CreateExperimentRequest):
    return experiment_store.create(request.model_dump())


@app.get("/api/experiments")
async def list_experiments():
    return {"experiments": experiment_store.list()}


@app.get("/api/experiments/{experiment_id}")
async def get_experiment(experiment_id: str):
    experiment = experiment_store.get(experiment_id)
    if not experiment:
        raise HTTPException(status_code=404, detail="Experiment not found")
    return experiment


@app.post("/api/experiments/{experiment_id}/workloads")
async def start_workload(experiment_id: str, request: WorkloadRequest):
    experiment = experiment_store.get(experiment_id)
    if not experiment:
        raise HTTPException(status_code=404, detail="Experiment not found")

    result = await workload_runner.start(request.model_dump())

    def mutate(exp):
        exp["workloads"].append(result)
        exp["timeline"].append({"at": result["completed_at"], "event": "workload_completed", "details": result["config"]})
        exp["status"] = "running"
        return exp

    return experiment_store.update(experiment_id, mutate)


@app.post("/api/experiments/{experiment_id}/faults")
async def inject_fault(experiment_id: str, request: FaultRequest):
    experiment = experiment_store.get(experiment_id)
    if not experiment:
        raise HTTPException(status_code=404, detail="Experiment not found")

    from datetime import datetime, timedelta
    started = datetime.utcnow()
    ended = started + timedelta(seconds=request.duration_seconds)
    ground_truth = {
        "target_service": request.target_service,
        "fault_type": request.fault_type,
        "intensity": request.intensity,
        "duration_seconds": request.duration_seconds,
        "start_time": started.isoformat() + "Z",
        "end_time": ended.isoformat() + "Z",
        "ground_truth": "injected",
    }

    try:
        proxy_result = await toxiproxy.apply(request.model_dump() | {"ground_truth": ground_truth})
        status = "active"
        error = None
    except Exception as exc:
        proxy_result = None
        status = "failed"
        error = str(exc)

    async def auto_cleanup():
        await asyncio.sleep(request.duration_seconds)
        if status != "active":
            return
        try:
            await toxiproxy.remove(request.target_service, request.fault_type)

            def finish(exp):
                for fault in exp["faults"]:
                    if fault.get("start_time") == ground_truth["start_time"]:
                        fault["status"] = "cleaned"
                        fault["actual_end_time"] = datetime.utcnow().isoformat() + "Z"
                        fault["cleanup"] = {"source": "automatic_duration_cleanup"}
                exp["status"] = "reset"
                exp["timeline"].append({"at": datetime.utcnow().isoformat() + "Z", "event": "fault_auto_cleaned"})
                return exp

            experiment_store.update(experiment_id, finish)
        except Exception:
            pass

    if status == "active":
        asyncio.create_task(auto_cleanup())

    ground_truth["status"] = status
    ground_truth["toxiproxy_response"] = proxy_result
    ground_truth["error"] = error

    def mutate(exp):
        exp["faults"].append(ground_truth)
        exp["timeline"].append({"at": ground_truth["start_time"], "event": "fault_injected", "details": ground_truth})
        exp["status"] = "fault_active" if status == "active" else "fault_failed"
        return exp

    return experiment_store.update(experiment_id, mutate)


@app.post("/api/experiments/{experiment_id}/faults/{fault_index}/cleanup")
async def cleanup_fault(experiment_id: str, fault_index: int):
    experiment = experiment_store.get(experiment_id)
    if not experiment:
        raise HTTPException(status_code=404, detail="Experiment not found")
    if fault_index < 0 or fault_index >= len(experiment["faults"]):
        raise HTTPException(status_code=404, detail="Fault not found")

    fault = experiment["faults"][fault_index]
    cleanup = await toxiproxy.remove(fault["target_service"], fault["fault_type"])

    def mutate(exp):
        exp["faults"][fault_index]["status"] = "cleaned"
        exp["faults"][fault_index]["cleanup"] = cleanup
        exp["faults"][fault_index]["actual_end_time"] = datetime.utcnow().isoformat() + "Z"
        exp["timeline"].append({"at": datetime.utcnow().isoformat() + "Z", "event": "fault_cleaned", "details": cleanup})
        exp["status"] = "recovering"
        return exp

    return experiment_store.update(experiment_id, mutate)


@app.post("/api/experiments/{experiment_id}/telemetry")
async def record_telemetry(experiment_id: str, payload: dict):
    experiment = experiment_store.get(experiment_id)
    if not experiment:
        raise HTTPException(status_code=404, detail="Experiment not found")

    def mutate(exp):
        reference = payload.get("reference")
        exp["telemetry_references"].append(reference) if reference else None
        exp["telemetry"].append(payload)
        exp["timeline"].append({"at": payload.get("captured_at", datetime.utcnow().isoformat() + "Z"), "event": "telemetry_recorded"})
        return exp

    return experiment_store.update(experiment_id, mutate)


@app.post("/api/experiments/{experiment_id}/baseline")
async def record_baseline(experiment_id: str, payload: dict):
    experiment = experiment_store.get(experiment_id)
    if not experiment:
        raise HTTPException(status_code=404, detail="Experiment not found")

    def mutate(exp):
        exp["baseline"] = payload
        exp["timeline"].append({"at": payload.get("captured_at", datetime.utcnow().isoformat() + "Z"), "event": "baseline_recorded"})
        return exp

    return experiment_store.update(experiment_id, mutate)


@app.post("/api/experiments/{experiment_id}/logs")
async def record_execution_log(experiment_id: str, payload: dict):
    experiment = experiment_store.get(experiment_id)
    if not experiment:
        raise HTTPException(status_code=404, detail="Experiment not found")

    def mutate(exp):
        exp["logs"].append(payload)
        exp["timeline"].append({"at": payload.get("timestamp", datetime.utcnow().isoformat() + "Z"), "event": "execution_log", "details": payload})
        return exp

    return experiment_store.update(experiment_id, mutate)


@app.post("/api/experiments/{experiment_id}/rca")
async def run_rca(experiment_id: str, request: RCARequest):
    experiment = experiment_store.get(experiment_id)
    if not experiment:
        raise HTTPException(status_code=404, detail="Experiment not found")
    result = rca_engine.analyze(request.model_dump())

    def mutate(exp):
        exp["rca"] = result
        exp["timeline"].append({"at": datetime.utcnow().isoformat() + "Z", "event": "rca_completed", "details": {"top_suspect": result["top_suspect"]}})
        return exp

    return experiment_store.update(experiment_id, mutate)


@app.post("/api/experiments/{experiment_id}/priorities")
async def rank_priorities(experiment_id: str, request: PriorityRequest):
    experiment = experiment_store.get(experiment_id)
    if not experiment:
        raise HTTPException(status_code=404, detail="Experiment not found")
    result = priority_engine.rank(request.model_dump())

    def mutate(exp):
        exp["service_rankings"] = result
        exp["timeline"].append({"at": datetime.utcnow().isoformat() + "Z", "event": "service_priorities_completed"})
        return exp

    return experiment_store.update(experiment_id, mutate)


@app.post("/api/experiments/{experiment_id}/reset")
async def reset_experiment(experiment_id: str):
    experiment = experiment_store.get(experiment_id)
    if not experiment:
        raise HTTPException(status_code=404, detail="Experiment not found")

    cleanup = []
    for fault in experiment.get("faults", []):
        if fault.get("status") == "active":
            cleanup.append(await toxiproxy.remove(fault["target_service"], fault["fault_type"]))

    def mutate(exp):
        for fault in exp["faults"]:
            fault["status"] = "cleaned"
        exp["status"] = "reset"
        exp["timeline"].append({"at": datetime.utcnow().isoformat() + "Z", "event": "environment_reset", "details": {"cleanup": cleanup}})
        return exp

    return experiment_store.update(experiment_id, mutate)


@app.post("/api/experiments/{experiment_id}/control/run")
async def run_skeptical_control(
    experiment_id: str, body: ControlRunRequest, http_request: Request
):
    experiment = experiment_store.get(experiment_id)
    if not experiment:
        raise HTTPException(status_code=404, detail="Experiment not found")

    with control_run_lock:
        if experiment_id in control_runs_in_progress:
            raise HTTPException(
                status_code=409,
                detail="A control run is already in progress for this experiment.",
            )
        control_runs_in_progress.add(experiment_id)
        experiment = experiment_store.update(
            experiment_id,
            lambda exp: {
                **exp,
                "status": "control_running",
                "timeline": exp["timeline"]
                + [
                    {
                        "at": datetime.utcnow().isoformat() + "Z",
                        "event": "skeptical_control_started",
                        "details": {"environment_mode": body.environment_mode},
                    }
                ],
            },
        )

    user_id = http_request.headers.get("x-user-id") or None
    try:
        settings = RealExperimentSettings(**body.model_dump())
        result = await asyncio.to_thread(
            real_control_experiment.run, experiment_id, settings
        )
    except RealExperimentError as exc:
        control_runs_in_progress.discard(experiment_id)
        experiment_store.update(
            experiment_id,
            lambda exp: {
                **exp,
                "status": "control_failed",
                "timeline": exp["timeline"]
                + [
                    {
                        "at": datetime.utcnow().isoformat() + "Z",
                        "event": "skeptical_control_failed",
                        "details": {"error": str(exc), "evidence": exc.details},
                    }
                ],
            },
        )
        raise HTTPException(status_code=503, detail=f"Real testbed execution failed: {exc}")
    except Exception as exc:
        control_runs_in_progress.discard(experiment_id)
        experiment_store.update(
            experiment_id,
            lambda exp: {
                **exp,
                "status": "control_failed",
                "timeline": exp["timeline"]
                + [
                    {
                        "at": datetime.utcnow().isoformat() + "Z",
                        "event": "skeptical_control_failed",
                        "details": {"error": str(exc)},
                    }
                ],
            },
        )
        raise HTTPException(status_code=500, detail=f"Control run failed: {exc}")
    finally:
        control_runs_in_progress.discard(experiment_id)

    persistence: Dict[str, Any]
    try:
        persistence = await asyncio.to_thread(
            control_persistence.persist,
            result,
            experiment_id=experiment_id,
            experiment_name=experiment.get("name"),
            user_id=user_id,
        )
    except ControlPersistenceError as exc:
        persistence = {"enabled": True, "error": str(exc)}
        safety_engine.record_executor_failure(
            experiment_id,
            "Database persistence failed after a completed control run",
            {"error": str(exc)},
        )
    result["persistence"] = persistence

    def mutate(exp):
        exp["control"] = result
        exp["rca"] = result["rca"]
        exp["baseline"] = {
            "captured_at": result["pre_workload"]["completed_at"],
            "metrics": result["pre_workload"]["metrics"],
            "workload": result["workload"],
            "source": "real-testbed-workload",
        }
        exp["service_rankings"] = result.get("priority_rankings") or []
        exp["status"] = f"control_{result['final_decision'].lower()}"
        exp["timeline"].append(
            {
                "at": datetime.utcnow().isoformat() + "Z",
                "event": "skeptical_control_completed",
                "details": {
                    "final_decision": result["final_decision"],
                    "iterations": result["iterations"],
                    "selected_service": (result.get("selected_hypothesis") or {}).get(
                        "service"
                    ),
                    "persisted": bool(persistence.get("enabled"))
                    and not persistence.get("error"),
                    "persistence_id": persistence.get("id"),
                },
            }
        )
        return exp

    return experiment_store.update(experiment_id, mutate)


@app.get("/api/experiments/{experiment_id}/control")
async def get_skeptical_control(experiment_id: str):
    experiment = experiment_store.get(experiment_id)
    if not experiment:
        raise HTTPException(status_code=404, detail="Experiment not found")
    return {
        "experiment_id": experiment_id,
        "control": experiment.get("control"),
        "rca": experiment.get("rca"),
        "baseline": experiment.get("baseline"),
        "emergency_stop_active": safety_engine.emergency_stop_active,
        "run_in_progress": experiment_id in control_runs_in_progress,
        "safety_events": safety_engine.safety_events[-20:],
        "audit_log": safety_engine.audit_log[-30:],
    }


@app.post("/api/experiments/{experiment_id}/control/rollback")
async def rollback_skeptical_control(experiment_id: str):
    experiment = experiment_store.get(experiment_id)
    if not experiment:
        raise HTTPException(status_code=404, detail="Experiment not found")

    try:
        restored = await asyncio.to_thread(mitigation_executor.rollback_all)
    except MitigationExecutionError as exc:
        safety_engine.record_executor_failure(
            experiment_id, "Manual rollback failed", {"error": str(exc)}
        )
        raise HTTPException(status_code=503, detail=f"Rollback failed: {exc}")
    safety_engine.record_rollback(
        experiment_id,
        "Manual rollback triggered by operator",
        {"restored": restored},
    )

    def mutate(exp):
        if exp.get("control"):
            exp["control"]["rollback_status"] = {
                "rolled_back": True,
                "reason": "Manual rollback triggered by operator",
                "restored_config": restored,
                "readback_verified": all(
                    item.get("readback_verified", False) for item in restored
                ),
            }
            exp["control"]["final_decision"] = "ROLLBACK"
            exp["control"]["status"] = "rolled_back"
        exp["status"] = "control_rolled_back"
        exp["timeline"].append(
            {
                "at": datetime.utcnow().isoformat() + "Z",
                "event": "control_manual_rollback",
                "details": {"restored": len(restored)},
            }
        )
        return exp

    return experiment_store.update(experiment_id, mutate)


@app.post("/api/experiments/{experiment_id}/control/emergency-stop")
async def trigger_emergency_stop(experiment_id: str, request: EmergencyStopRequest):
    experiment = experiment_store.get(experiment_id)
    if not experiment:
        raise HTTPException(status_code=404, detail="Experiment not found")

    event = safety_engine.trigger_emergency_stop(request.reason)
    safety_engine.cancel_experiment(experiment_id, request.reason)
    try:
        restored = await asyncio.to_thread(mitigation_executor.rollback_all)
        rollback_error = None
    except MitigationExecutionError as exc:
        restored = []
        rollback_error = str(exc)
        safety_engine.record_executor_failure(
            experiment_id, "Emergency-stop rollback failed", {"error": rollback_error}
        )

    def mutate(exp):
        if exp.get("control"):
            exp["control"]["rollback_status"] = {
                "rolled_back": rollback_error is None,
                "reason": request.reason,
                "restored_config": restored,
                "error": rollback_error,
            }
            exp["control"]["final_decision"] = "ABSTAIN"
            exp["control"]["status"] = "emergency_stopped"
        exp["status"] = "emergency_stopped"
        exp["timeline"].append(
            {
                "at": event["at"],
                "event": "emergency_stop",
                "details": {"reason": request.reason, "rollback_error": rollback_error},
            }
        )
        return exp

    return experiment_store.update(experiment_id, mutate)


@app.post("/api/experiments/{experiment_id}/control/emergency-stop/clear")
async def clear_emergency_stop(experiment_id: str):
    experiment = experiment_store.get(experiment_id)
    if not experiment:
        raise HTTPException(status_code=404, detail="Experiment not found")
    event = safety_engine.clear_emergency_stop()
    return {"emergency_stop_active": safety_engine.emergency_stop_active, "event": event}


@app.post("/api/experiments/{experiment_id}/control/replay")
async def replay_skeptical_control(experiment_id: str, http_request: Request):
    experiment = experiment_store.get(experiment_id)
    if not experiment:
        raise HTTPException(status_code=404, detail="Experiment not found")
    control = experiment.get("control") or {}
    saved_config = control.get("saved_config")
    if not saved_config:
        raise HTTPException(status_code=400, detail="No saved control configuration to replay")

    replay_body = ControlRunRequest(**saved_config)
    updated = await run_skeptical_control(experiment_id, replay_body, http_request)
    replayed = updated.get("control") or {}
    return {
        "replayed": True,
        "original_decision": control.get("final_decision"),
        "replayed_decision": replayed.get("final_decision"),
        "same_final_decision": control.get("final_decision")
        == replayed.get("final_decision"),
        "deterministic_claim": False,
        "note": (
            "Replay re-executes the saved real workload and fault configuration. "
            "Network timing and stochastic shedding mean outcomes are not byte-identical; "
            "the decision may legitimately differ."
        ),
        "experiment": updated,
    }


# ---------------------------------------------------------------------------
# Phase 4 — scientific evaluation batches
# ---------------------------------------------------------------------------

def _phase4_public(batch: Dict[str, Any]) -> Dict[str, Any]:
    """Batch record safe for API responses (trials listed separately)."""
    return sanitize_json({k: v for k, v in batch.items() if k != "trials"})


@app.post("/api/phase4/batches", status_code=202)
async def start_phase4_batch(spec: Phase4BatchSpec):
    global phase4_active_batch
    with phase4_lock:
        if phase4_active_batch is not None:
            active = phase4_batches.get(phase4_active_batch) or {}
            raise HTTPException(
                status_code=409,
                detail=(
                    "A Phase 4 batch is already running "
                    f"({phase4_active_batch}, status={active.get('status')}). "
                    "Cancel it or wait for completion before starting another."
                ),
            )
        unknown_scenarios = [s for s in spec.scenarios if s not in SCENARIOS]
        unknown_approaches = [a for a in spec.approaches if a not in APPROACHES]
        if unknown_scenarios or unknown_approaches:
            raise HTTPException(
                status_code=400,
                detail={
                    "unknown_scenarios": unknown_scenarios,
                    "unknown_approaches": unknown_approaches,
                },
            )
        unsafe = [
            a for a in spec.approaches
            if _is_unsafe_approach(_effective_approach_spec(spec, a))
        ]
        if unsafe and not spec.allow_unsafe_simulations:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "unsafe ablation variants require "
                             "allow_unsafe_simulations=true",
                    "unsafe_approaches": unsafe,
                },
            )

        batch_id = f"p4{uuid.uuid4().hex[:8]}"
        cancel_event = threading.Event()
        phase4_batches[batch_id] = {
            "batch_id": batch_id,
            "name": spec.name,
            "status": "running",
            "spec": spec.model_dump(mode="json"),
            "progress": {"total": 0, "completed": 0, "failed": 0,
                         "cancelled": 0, "current": None},
            "started_at": datetime.utcnow().isoformat() + "Z",
        }
        phase4_cancel_events[batch_id] = cancel_event
        phase4_active_batch = batch_id

        def _run():
            global phase4_active_batch

            def _progress(batch):
                with phase4_lock:
                    stored = phase4_batches.get(batch_id) or {}
                    stored.update(
                        {
                            "status": batch.get("status", "running"),
                            "progress": batch.get("progress"),
                            "trials": batch.get("trials", []),
                            "n_trials": len(batch.get("trials", [])),
                        }
                    )
                    phase4_batches[batch_id] = stored

            try:
                batch = phase4_runner.run_batch(
                    spec,
                    batch_id=batch_id,
                    cancel_event=cancel_event,
                    progress_cb=_progress,
                )
            except Exception as exc:
                batch = {
                    "batch_id": batch_id,
                    "status": "failed",
                    "error": f"{type(exc).__name__}: {exc}",
                    "completed_at": datetime.utcnow().isoformat() + "Z",
                }
            with phase4_lock:
                phase4_batches[batch_id] = batch
                phase4_cancel_events.pop(batch_id, None)
                if phase4_active_batch == batch_id:
                    phase4_active_batch = None

        thread = threading.Thread(target=_run, daemon=True)
        thread.start()
        return {
            "status": "accepted",
            "batch_id": batch_id,
            "message": "Phase 4 batch started. Poll /api/phase4/batches for progress.",
        }


@app.get("/api/phase4/batches")
async def list_phase4_batches():
    with phase4_lock:
        local = [_phase4_public(b) for b in phase4_batches.values()]
    persisted = {"batches": []}
    try:
        persisted = experiment_persistence.list_batches()
    except Exception:
        pass
    return {
        "active_batch": phase4_active_batch,
        "local_batches": sorted(local, key=lambda b: b.get("started_at", ""), reverse=True),
        "persisted_batches": persisted.get("batches", []),
        "persistence_enabled": experiment_persistence.enabled,
    }


@app.get("/api/phase4/batches/{batch_id}")
async def get_phase4_batch(batch_id: str, include_trials: bool = False):
    batch = phase4_batches.get(batch_id)
    if batch is not None:
        out = _phase4_public(batch)
        if include_trials:
            out["trials"] = sanitize_json(batch.get("trials", []))
        return out
    # Fall back to persisted summary + trials from PostgreSQL via backend.
    try:
        trials = experiment_persistence.list_trials(batch_id=batch_id)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Persistence unavailable: {exc}")
    rows = trials.get("experiments", []) if isinstance(trials, dict) else []
    if not rows:
        raise HTTPException(status_code=404, detail="Batch not found")
    return {
        "batch_id": batch_id,
        "status": "persisted",
        "source": "postgresql",
        "n_trials": len(rows),
        "trials": rows if include_trials else [
            {k: r.get(k) for k in (
                "id", "scenario", "algorithm", "corruption_level", "random_seed",
                "status", "aggregated_metrics", "final_outcome", "created_at",
            )}
            for r in rows
        ],
    }


@app.post("/api/phase4/batches/{batch_id}/cancel")
async def cancel_phase4_batch(batch_id: str):
    event = phase4_cancel_events.get(batch_id)
    if event is None:
        raise HTTPException(status_code=404, detail="No running batch with that id")
    event.set()
    return {"cancel_requested": True, "batch_id": batch_id,
            "note": "Cancellation takes effect between trials; the in-flight trial completes."}


@app.get("/api/phase4/trials")
async def list_phase4_trials(batch_id: Optional[str] = None,
                             scenario: Optional[str] = None,
                             algorithm: Optional[str] = None,
                             corruption_level: Optional[float] = None):
    try:
        data = experiment_persistence.list_trials(batch_id=batch_id)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Persistence unavailable: {exc}")
    rows = data.get("experiments", []) if isinstance(data, dict) else []
    if scenario:
        rows = [r for r in rows if r.get("scenario") == scenario]
    if algorithm:
        rows = [r for r in rows if r.get("algorithm") == algorithm]
    if corruption_level is not None:
        rows = [r for r in rows if float(r.get("corruption_level", -1)) == corruption_level]
    return {"count": len(rows), "trials": rows}


@app.get("/api/phase4/analysis")
async def get_phase4_analysis(batch_id: Optional[str] = None):
    if batch_id and batch_id in phase4_batches:
        return {"batch_id": batch_id, "analysis": phase4_batches[batch_id].get("analysis")}
    persisted = experiment_persistence.list_batches()
    batches = persisted.get("batches", []) if isinstance(persisted, dict) else []
    if batch_id:
        match = [b for b in batches if b.get("id") == batch_id]
        if not match:
            raise HTTPException(status_code=404, detail="Batch not found")
        return {"batch_id": batch_id, "analysis": match[0].get("statistical_analysis")}
    return {
        "batches": [
            {
                "id": b.get("id"),
                "name": b.get("name"),
                "status": b.get("status"),
                "has_analysis": bool(b.get("statistical_analysis")),
            }
            for b in batches
        ]
    }


@app.get("/api/phase4/health")
async def phase4_health():
    try:
        services = {}
        for service in control_testbed_client.services:
            services[service] = {
                "available": control_testbed_client.available(service),
                "environment_mode": (control_testbed_client.health(service) or {}).get(
                    "environment_mode"
                ),
            }
        testbed_ok = all(
            s["available"] and s["environment_mode"] == "isolated"
            for s in services.values()
        )
    except Exception as exc:
        return {"testbed": "unreachable", "error": str(exc), "ready": False}
    return {
        "testbed": "isolated" if testbed_ok else "not_ready",
        "services": services,
        "persistence_enabled": experiment_persistence.enabled,
        "active_batch": phase4_active_batch,
        "ready": testbed_ok,
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
