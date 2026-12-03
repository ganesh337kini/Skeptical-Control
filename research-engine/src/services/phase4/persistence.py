"""Persistence for Phase 4 trials and batches.

Results are written to PostgreSQL through the backend's ``/api/research-db``
routes (the backend owns the schema and credentials). Calls use the
``x-internal-research-engine`` header, the same trust boundary used by
``ControlPersistence``. When ``EXPERIMENT_DB_URL``/``BACKEND_URL`` is unset the
persistence layer is disabled and callers receive ``enabled: false`` — useful
for unit tests and offline runs; trial records are still returned to the
caller and kept in the batch registry.
"""
import os
from typing import Any, Dict, Optional

import httpx


class ExperimentPersistenceError(RuntimeError):
    pass


class ExperimentPersistence:
    def __init__(
        self,
        base_url: Optional[str] = None,
        timeout_seconds: float = 15.0,
    ):
        explicit = os.getenv("EXPERIMENT_DB_URL", "").strip()
        backend = os.getenv("BACKEND_URL", "").strip().rstrip("/")
        self.base_url = (
            base_url
            or explicit
            or (f"{backend}/api/research-db" if backend else "")
        ).rstrip("/")
        self.timeout_seconds = timeout_seconds

    @property
    def enabled(self) -> bool:
        return bool(self.base_url)

    def _post(self, path: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        if not self.enabled:
            return {"enabled": False, "reason": "experiment DB URL not configured"}
        try:
            with httpx.Client(timeout=self.timeout_seconds, trust_env=False) as client:
                response = client.post(
                    f"{self.base_url}{path}",
                    json=payload,
                    headers={"x-internal-research-engine": "true"},
                )
            if response.status_code >= 400:
                raise ExperimentPersistenceError(
                    f"Backend returned {response.status_code}: {response.text[:500]}"
                )
            body = response.json() if response.content else {}
            return {"enabled": True, **body}
        except httpx.HTTPError as exc:
            raise ExperimentPersistenceError(f"Failed to persist {path}: {exc}") from exc

    def persist_trial(self, trial: Dict[str, Any]) -> Dict[str, Any]:
        """Map a TrialResult dump onto the research_experiments schema."""
        aggregated = trial.get("aggregated_metrics") or {}
        final = trial.get("final_outcome") or {}
        payload = {
            "id": trial["trial_id"],
            "project_id": "testbed",
            "application_version": "phase4",
            "scenario": trial.get("scenario"),
            "algorithm": trial.get("approach"),
            "fault_type": (trial.get("fault_config") or {}).get("mode", "none"),
            "target_service": (trial.get("ground_truth") or {}).get("target_service"),
            "corruption_level": float(trial.get("corruption_level", 0.0)),
            "random_seed": int(trial.get("seed", 0)),
            "status": trial.get("status", "completed"),
            "fault_config": trial.get("fault_config") or {},
            "workload_config": trial.get("workload_config") or {},
            "controller_config": trial.get("approach_config") or {},
            "rca_ranking": trial.get("rca_ranking") or [],
            "corrupted_ranking": trial.get("corrupted_ranking") or [],
            "corruption_config": trial.get("corruption_config") or {},
            "raw_metrics": {
                "windows": trial.get("windows") or [],
                "status_counts": {
                    w.get("phase"): w.get("status_counts")
                    for w in (trial.get("windows") or [])
                },
            },
            "aggregated_metrics": aggregated,
            "intervention_history": trial.get("intervention_history") or [],
            "belief_history": trial.get("belief_history") or [],
            "safety_events": trial.get("safety_events") or [],
            "final_outcome": {
                **final,
                "decisions": trial.get("decisions") or [],
                "final_decision": final.get("final_decision"),
                "error": trial.get("error"),
            },
            "batch_id": trial.get("batch_id"),
        }
        return self._post("/experiments", payload)

    def persist_batch(self, batch: Dict[str, Any]) -> Dict[str, Any]:
        payload = {
            "id": batch["batch_id"],
            "name": batch.get("name") or batch["batch_id"],
            "status": batch.get("status", "completed"),
            "config": {
                "spec": batch.get("spec") or {},
                "progress": batch.get("progress") or {},
            },
            "summary": {
                "n_trials": batch.get("n_trials", 0),
                "n_completed": batch.get("n_completed", 0),
                "n_failed": batch.get("n_failed", 0),
            },
            "statistical_analysis": batch.get("analysis") or {},
        }
        return self._post("/batches", payload)

    def list_trials(self, batch_id: Optional[str] = None) -> Dict[str, Any]:
        """Read persisted trials back (internal header bypasses user auth)."""
        if not self.enabled:
            return {"enabled": False, "experiments": []}
        params = f"?batch_id={batch_id}" if batch_id else ""
        try:
            with httpx.Client(timeout=self.timeout_seconds, trust_env=False) as client:
                response = client.get(
                    f"{self.base_url}/experiments{params}",
                    headers={"x-internal-research-engine": "true"},
                )
            response.raise_for_status()
            return {"enabled": True, **response.json()}
        except httpx.HTTPError as exc:
            raise ExperimentPersistenceError(f"Failed to list trials: {exc}") from exc

    def list_batches(self) -> Dict[str, Any]:
        if not self.enabled:
            return {"enabled": False, "batches": []}
        try:
            with httpx.Client(timeout=self.timeout_seconds, trust_env=False) as client:
                response = client.get(
                    f"{self.base_url}/batches",
                    headers={"x-internal-research-engine": "true"},
                )
            response.raise_for_status()
            return {"enabled": True, **response.json()}
        except httpx.HTTPError as exc:
            raise ExperimentPersistenceError(f"Failed to list batches: {exc}") from exc
