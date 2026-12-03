from copy import deepcopy
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from src.services.control.models import ActionType, MitigationAction
from src.services.control.testbed_client import ControlTestbedClient, TestbedError


class MitigationExecutionError(RuntimeError):
    """Raised when applying, verifying, or restoring a runtime mitigation fails.

    ``record`` carries the attempted configuration when one is available so the
    controller can roll back and audit the failure without guessing.
    """

    def __init__(self, message: str, record: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.record = record or {}


DEFAULT_SERVICE_CONFIG: Dict[str, Any] = {
    "traffic_shedding": {
        "enabled": False,
        "shed_percentage": 0.0,
        "target_priority": "low",
        "preserve_critical": True,
        "expires_at": None,
    },
    "retry_control": {
        "enabled": False,
        "max_retries": 3,
        "backoff_ms": 50,
        "jitter_ms": 15,
        "prevent_amplification": False,
    },
    "concurrency_control": {
        "enabled": False,
        "max_concurrent_requests": 200,
        "queue_limit": 100,
        "preserve_critical_capacity": True,
    },
}


class MitigationExecutor:
    """Applies bounded, reversible mitigations via ControlTestbedClient.

    Prometheus is strictly a measurement component and is never used here.
    When `client` is provided, every apply/restore issues real HTTP requests to the
    isolated testbed control API and reads back the configuration to verify enforcement.
    """

    def __init__(self, client: Optional[ControlTestbedClient] = None):
        self.client = client
        self._configs: Dict[str, Dict[str, Any]] = {}
        self._applied_history: List[Dict[str, Any]] = []

    def _utcnow(self) -> str:
        return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    def get_config(self, service: str) -> Dict[str, Any]:
        if self.client is not None:
            try:
                cfg = self.client.get_config(service)
                self._configs[service] = deepcopy(cfg)
                return deepcopy(cfg)
            except TestbedError as exc:
                raise MitigationExecutionError(f"Failed to read config for {service}: {exc}") from exc
        if service not in self._configs:
            self._configs[service] = deepcopy(DEFAULT_SERVICE_CONFIG)
        return deepcopy(self._configs[service])

    def _build_new_section(self, action: MitigationAction) -> Dict[str, Any]:
        params = dict(action.parameters)
        if action.action_type == ActionType.TRAFFIC_SHEDDING:
            expiry_seconds = int(params.get("expiry_seconds", 60))
            expires_at = (datetime.now(timezone.utc) + timedelta(seconds=expiry_seconds)).isoformat().replace("+00:00", "Z")
            return {
                "enabled": True,
                "shed_percentage": float(params.get("shed_percentage", 10.0)),
                "target_priority": params.get("target_priority", "low"),
                "preserve_critical": bool(params.get("preserve_critical", True)),
                "expiry_seconds": expiry_seconds,
                "expires_at": expires_at,
            }
        if action.action_type == ActionType.RETRY_CONTROL:
            return {
                "enabled": True,
                "max_retries": int(params.get("max_retries", 1)),
                "backoff_ms": int(params.get("backoff_ms", 200)),
                "jitter_ms": int(params.get("jitter_ms", 50)),
                "prevent_amplification": True,
            }
        if action.action_type == ActionType.CONCURRENCY_CONTROL:
            return {
                "enabled": True,
                "max_concurrent_requests": int(params.get("max_concurrent_requests", 40)),
                "queue_limit": int(params.get("queue_limit", 20)),
                "preserve_critical_capacity": bool(params.get("preserve_critical_capacity", True)),
            }
        raise MitigationExecutionError(f"Unsupported mitigation action: {action.action_type}")

    @staticmethod
    def _section_mismatches(expected: Dict[str, Any], actual: Dict[str, Any]) -> List[str]:
        mismatches = []
        for key, value in expected.items():
            if actual.get(key) != value:
                mismatches.append(
                    f"{key}: expected {value!r}, read back {actual.get(key)!r}"
                )
        return mismatches

    @classmethod
    def _config_mismatches(
        cls, expected: Dict[str, Any], actual: Dict[str, Any]
    ) -> List[str]:
        mismatches: List[str] = []
        for section, values in expected.items():
            if not isinstance(values, dict):
                continue
            actual_section = actual.get(section)
            if not isinstance(actual_section, dict):
                mismatches.append(f"{section}: missing from readback")
                continue
            mismatches.extend(
                f"{section}.{item}" for item in cls._section_mismatches(values, actual_section)
            )
        return mismatches

    def apply(self, action: MitigationAction, environment_id: str = "isolated-testbed") -> Dict[str, Any]:
        service = action.target_service
        previous_config = self.get_config(service)
        new_config = deepcopy(previous_config)
        expected_section = self._build_new_section(action)
        new_config[action.action_type.value] = expected_section

        readback_mismatches: List[str] = []
        if self.client is not None:
            try:
                self.client.put_config(service, new_config)
                verified_config = self.client.get_config(service)
            except TestbedError as exc:
                raise MitigationExecutionError(
                    f"Failed to apply {action.action_type.value} on {service}: {exc}",
                    record={
                        "timestamp": self._utcnow(),
                        "environment_id": environment_id,
                        "target_service": service,
                        "action_type": action.action_type.value,
                        "previous_config": previous_config,
                        "applied_config": new_config,
                        "status": "failed",
                    },
                ) from exc

            actual_section = verified_config.get(action.action_type.value) or {}
            readback_mismatches = self._section_mismatches(expected_section, actual_section)
            if readback_mismatches:
                raise MitigationExecutionError(
                    f"Applied {action.action_type.value} on {service} was not enforced as requested.",
                    record={
                        "timestamp": self._utcnow(),
                        "environment_id": environment_id,
                        "target_service": service,
                        "action_type": action.action_type.value,
                        "previous_config": previous_config,
                        "applied_config": verified_config,
                        "readback_verified": False,
                        "readback_mismatches": readback_mismatches,
                        "status": "failed_readback",
                    },
                )
            self._configs[service] = deepcopy(verified_config)
        else:
            self._configs[service] = deepcopy(new_config)
            verified_config = deepcopy(new_config)

        record = {
            "timestamp": self._utcnow(),
            "environment_id": environment_id,
            "target_service": service,
            "action_type": action.action_type.value,
            "previous_config": previous_config,
            "applied_config": verified_config,
            "executor": "control-testbed-http-api" if self.client is not None else "isolated-config-store",
            "readback_verified": not readback_mismatches,
            "readback_mismatches": readback_mismatches,
            "status": "applied",
        }
        self._applied_history.append(record)
        return record

    def restore(self, service: str, previous_config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        current_config = deepcopy(self._configs.get(service, DEFAULT_SERVICE_CONFIG))
        target_config = deepcopy(previous_config) if previous_config is not None else deepcopy(DEFAULT_SERVICE_CONFIG)

        readback_mismatches: List[str] = []
        if self.client is not None:
            try:
                if previous_config is None:
                    self.client.reset_config(service)
                else:
                    self.client.put_config(service, target_config)
                restored = self.client.get_config(service)
            except TestbedError as exc:
                raise MitigationExecutionError(
                    f"Failed to restore config for {service}: {exc}",
                    record={
                        "timestamp": self._utcnow(),
                        "target_service": service,
                        "previous_config": current_config,
                        "status": "failed",
                    },
                ) from exc

            if previous_config is not None:
                readback_mismatches = self._config_mismatches(target_config, restored)
                if readback_mismatches:
                    raise MitigationExecutionError(
                        f"Restore of {service} was not verified: {'; '.join(readback_mismatches)}",
                        record={
                            "timestamp": self._utcnow(),
                            "target_service": service,
                            "previous_config": current_config,
                            "restored_config": restored,
                            "readback_verified": False,
                            "readback_mismatches": readback_mismatches,
                            "status": "failed_readback",
                        },
                    )
            self._configs[service] = deepcopy(restored)
        else:
            self._configs[service] = deepcopy(target_config)
            restored = deepcopy(target_config)

        record = {
            "timestamp": self._utcnow(),
            "target_service": service,
            "previous_config": current_config,
            "restored_config": restored,
            "readback_verified": not readback_mismatches,
            "readback_mismatches": readback_mismatches,
            "status": "restored",
        }
        self._applied_history.append(record)
        return record

    def rollback_all(self) -> List[Dict[str, Any]]:
        services = list(self.client.services) if self.client is not None else list(self._configs.keys())
        restored = []
        for service in services:
            restored.append(self.restore(service, None))
        return restored

    def history(self) -> List[Dict[str, Any]]:
        return deepcopy(self._applied_history)
