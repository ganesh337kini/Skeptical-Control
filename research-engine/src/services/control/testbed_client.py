from copy import deepcopy
from typing import Any, Dict, List, Optional

import httpx


class TestbedError(RuntimeError):
    """The isolated testbed rejected a request or returned an invalid response."""

    def __init__(self, message: str, status_code: Optional[int] = None, body: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.body = body


class TestbedUnavailable(TestbedError):
    """The isolated testbed (or its control API) cannot be reached."""


class ControlTestbedClient:
    """HTTP adapter for the real isolated control testbed.

    This is the only component allowed to mutate the application runtime config.
    Prometheus/Grafana are measurement-only and are never used as an executor.
    """

    DEFAULT_SERVICES = ("gateway", "backend")

    def __init__(
        self,
        gateway_url: str,
        backend_url: str,
        token: Optional[str] = None,
        timeout_seconds: float = 8.0,
        services: Optional[List[str]] = None,
    ):
        self.gateway_url = gateway_url.rstrip("/")
        self.backend_url = backend_url.rstrip("/")
        self.token = token or ""
        self.timeout_seconds = timeout_seconds
        self.services = list(services or self.DEFAULT_SERVICES)
        self._urls = {
            "gateway": self.gateway_url,
            "backend": self.backend_url,
        }
        self._client = httpx.Client(
            timeout=httpx.Timeout(timeout_seconds, connect=min(3.0, timeout_seconds)),
            trust_env=False,
            follow_redirects=False,
        )

    # ------------------------------------------------------------------ helpers
    def service_url(self, service: str) -> str:
        if service not in self._urls:
            raise TestbedError(
                f"Unknown isolated service {service!r}; known services: {', '.join(sorted(self._urls))}"
            )
        return self._urls[service]

    def _headers(self) -> Dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.token:
            headers["x-control-token"] = self.token
        return headers

    def _request(
        self,
        service: str,
        method: str,
        path: str,
        json: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        url = f"{self.service_url(service)}{path}"
        try:
            response = self._client.request(method, url, json=json, headers=self._headers())
        except httpx.HTTPError as exc:
            raise TestbedUnavailable(
                f"Testbed service {service} is unavailable at {self.service_url(service)}: {exc}"
            ) from exc

        try:
            body: Any = response.json() if response.content else {}
        except ValueError:
            body = {"raw": response.text[:1000]}
        if response.status_code >= 400:
            raise TestbedError(
                f"Testbed {service} {method} {path} returned {response.status_code}",
                status_code=response.status_code,
                body=body,
            )
        return body

    # ------------------------------------------------------------------ contract
    def health(self, service: str = "gateway") -> Dict[str, Any]:
        return self._request(service, "GET", "/health")

    def available(self, service: str = "gateway") -> bool:
        try:
            payload = self.health(service)
            return payload.get("status") == "healthy"
        except TestbedError:
            return False

    def get_config(self, service: str) -> Dict[str, Any]:
        payload = self._request(service, "GET", "/__control/config")
        config = payload.get("config")
        if not isinstance(config, dict):
            raise TestbedError(f"Testbed {service} returned an invalid config payload", body=payload)
        return config

    def get_config_envelope(self, service: str) -> Dict[str, Any]:
        return self._request(service, "GET", "/__control/config")

    def put_config(self, service: str, config: Dict[str, Any]) -> Dict[str, Any]:
        return self._request(service, "PUT", "/__control/config", json={"config": config})

    def reset_config(self, service: str) -> Dict[str, Any]:
        return self._request(service, "POST", "/__control/reset", json={})

    def get_metrics(self, service: str) -> Dict[str, Any]:
        payload = self._request(service, "GET", "/__control/metrics")
        if not isinstance(payload.get("counters"), dict):
            raise TestbedError(f"Testbed {service} returned an invalid metrics payload", body=payload)
        return payload

    def reset_metrics(self, service: str) -> Dict[str, Any]:
        return self._request(service, "POST", "/__control/metrics/reset", json={})

    def get_history(self, service: str) -> List[Dict[str, Any]]:
        payload = self._request(service, "GET", "/__control/history")
        return list(payload.get("history", []))

    def get_fault(self, service: str) -> Dict[str, Any]:
        payload = self._request(service, "GET", "/__control/fault")
        return dict(payload.get("fault", {}))

    def set_fault(self, service: str, fault: Dict[str, Any]) -> Dict[str, Any]:
        return self._request(service, "POST", "/__control/fault", json={"fault": fault})

    def clear_fault(self, service: str) -> Dict[str, Any]:
        return self._request(service, "POST", "/__control/fault/reset", json={})

    def snapshot_configs(self, services: Optional[List[str]] = None) -> Dict[str, Dict[str, Any]]:
        return {
            service: deepcopy(self.get_config(service))
            for service in (services or self.services)
        }

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "ControlTestbedClient":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()
