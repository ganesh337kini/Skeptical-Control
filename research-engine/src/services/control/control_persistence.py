import os
from typing import Any, Dict, Optional

import httpx


class ControlPersistenceError(RuntimeError):
    """The authoritative control-run record could not be persisted."""


class ControlPersistence:
    """Persists completed control runs through the backend's PostgreSQL API.

    The research engine intentionally does not connect to PostgreSQL directly. The backend
    owns the schema and credentials; this adapter only calls its authenticated internal
    endpoint. Persistence is disabled when ``CONTROL_PERSISTENCE_URL`` is unset (useful for
    isolated unit tests), and the caller receives an explicit ``enabled: false`` marker.
    """

    def __init__(
        self,
        url: Optional[str] = None,
        token: Optional[str] = None,
        timeout_seconds: float = 10.0,
    ):
        self.url = url if url is not None else os.getenv("CONTROL_PERSISTENCE_URL", "")
        self.token = token if token is not None else os.getenv("CONTROL_PERSISTENCE_TOKEN", "")
        self.timeout_seconds = timeout_seconds

    @property
    def enabled(self) -> bool:
        return bool(self.url.strip())

    def persist(
        self,
        result: Dict[str, Any],
        *,
        experiment_id: str,
        experiment_name: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not self.enabled:
            return {"enabled": False, "reason": "CONTROL_PERSISTENCE_URL is not configured"}

        payload = {
            "experiment_id": experiment_id,
            "experiment_name": experiment_name,
            "user_id": user_id,
            "environment_mode": result.get("environment_mode"),
            "status": result.get("status", "completed"),
            "final_decision": result.get("final_decision"),
            "selected_service": (result.get("selected_hypothesis") or {}).get("service"),
            "selected_mitigation": result.get("selected_mitigation"),
            "run_payload": result.get("saved_config") or {},
            "result": result,
            "steps": result.get("steps") or [],
            "beliefs": result.get("updated_belief_state") or [],
            "safety_events": result.get("safety_events") or [],
            "audit_log": result.get("audit_log") or [],
            "started_at": result.get("started_at"),
            "completed_at": result.get("completed_at"),
        }
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        try:
            with httpx.Client(timeout=self.timeout_seconds, trust_env=False) as client:
                response = client.post(self.url, json=payload, headers=headers)
            response.raise_for_status()
            body = response.json() if response.content else {}
            return {"enabled": True, **body}
        except (httpx.HTTPError, ValueError) as exc:
            raise ControlPersistenceError(f"Failed to persist control run: {exc}") from exc
