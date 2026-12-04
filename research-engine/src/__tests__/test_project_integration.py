"""Tests for uploaded-project service inventory, telemetry and docker faults.

Docker/HTTP are faked — these verify discovery, merge, aggregation and
fault lifecycle logic, not Docker itself.
"""
import asyncio
import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from src.services.inventory import (
    ServiceInventory,
    _parse_ports,
    _depends_on_map,
    _env_port,
)
from src.services.telemetry import ProjectTelemetryCollector, TelemetryUnavailable
from src.services.docker_faults import DockerFaultController, FaultInjectionError
from src.services.orchestrator import DockerOrchestrator


COMPOSE = """
services:
  api-gateway:
    image: gw:latest
    ports: ["3000:3000"]
    environment:
      USERS_URL: http://users-service:3002
      CATALOG_HOST: catalog-service
    depends_on:
      - users-service
      - catalog-service
  users-service:
    image: users:latest
    ports: ["3002:3002"]
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:3002/health"]
  catalog-service:
    build: ./catalog
    ports:
      - target: 3003
        published: 3003
"""


def _write_project(tmp_path: Path, compose_text: str = COMPOSE, nested=True):
    root = tmp_path / "proj-1"
    sub = root / "App" if nested else root
    sub.mkdir(parents=True)
    (sub / "docker-compose.yml").write_text(compose_text)
    return root


def _orchestrator(tmp_path):
    return DockerOrchestrator(tmp_path)


# ---------------------------------------------------------------------------
# inventory helpers
# ---------------------------------------------------------------------------

def test_parse_ports_string_and_dict():
    assert _parse_ports("8080:80") == [{"published": "8080", "target": "80"}]
    assert _parse_ports([{"target": 3003, "published": "3003"}]) == [
        {"published": "3003", "target": 3003}
    ]
    assert _parse_ports(None) == []


def test_depends_on_map_formats():
    assert _depends_on_map({"a": {}, "b": {}}) == ["a", "b"]
    assert _depends_on_map("a") == ["a"]
    assert _depends_on_map(["a", {"b": {}}]) == ["a", "b"]
    assert _depends_on_map(None) == []


def test_env_port():
    assert _env_port({"PORT": "4000"}) == 4000
    assert _env_port(["PORT=5000"]) == 5000
    assert _env_port({}) is None


# ---------------------------------------------------------------------------
# ServiceInventory discovery
# ---------------------------------------------------------------------------

def test_inventory_discovers_nested_compose_services(tmp_path):
    root = _write_project(tmp_path)
    orch = _orchestrator(tmp_path)
    inv = ServiceInventory(root.parent, orch)
    # workspace_dir layout: workspace_dir/project_id -> point directly
    inv = ServiceInventory(tmp_path, orch)  # project dir is tmp_path/proj-1
    data = inv.get_inventory("proj-1", include_stats=False)

    names = {s["name"] for s in data["services"]}
    assert names == {"api-gateway", "users-service", "catalog-service"}
    assert data["service_count"] == 3
    assert data["environment"]["running"] is False

    gw = next(s for s in data["services"] if s["name"] == "api-gateway")
    assert gw["port"] == 3000
    assert set(gw["declared_dependencies"]) == {"users-service", "catalog-service"}
    assert gw["service_type"] in ("proxy", "application")

    cat = next(s for s in data["services"] if s["name"] == "catalog-service")
    assert cat["has_build"] is True
    assert cat["port"] == 3003

    types = {d["type"] for d in data["dependencies"]}
    assert "depends_on" in types
    assert "env_reference" in types
    dep_pairs = {(d["from"], d["to"]) for d in data["dependencies"]}
    assert ("api-gateway", "users-service") in dep_pairs
    assert ("api-gateway", "catalog-service") in dep_pairs


def test_inventory_merges_live_container_state(tmp_path):
    root = _write_project(tmp_path)
    orch = _orchestrator(tmp_path)
    orch._registry["proj-compose"] = {"workspace_path": str(tmp_path / "proj-1")}

    cid = "abc123"
    payload = {
        "Id": cid,
        "Name": "/proj-compose-users-service-1",
        "State": {"Status": "running", "Health": {"Status": "healthy"}},
        "Config": {"Labels": {
            "com.docker.compose.project": "proj-compose",
            "com.docker.compose.service": "users-service",
        }},
    }
    fake_ps = subprocess.CompletedProcess(["docker"], 0, cid + "\n", "")
    fake_inspect = subprocess.CompletedProcess(["docker"], 0, json.dumps([payload]), "")

    with patch.object(orch, "_run_docker", side_effect=lambda a, timeout=60: (
        fake_ps if a[0] == "ps" else fake_inspect
    )):
        inv = ServiceInventory(tmp_path, orch)
        data = inv.get_inventory("proj-1", include_stats=False)

    assert data["environment"]["running"] is True
    assert data["environment"]["compose_project"] == "proj-compose"
    users = next(s for s in data["services"] if s["name"] == "users-service")
    assert users["running"] is True
    assert users["container"]["health"] == "healthy"
    assert users["container"]["status"] == "running"
    gw = next(s for s in data["services"] if s["name"] == "api-gateway")
    assert gw["running"] is False  # declared but no container


def test_inventory_no_compose_returns_empty(tmp_path):
    (tmp_path / "proj-1").mkdir()
    inv = ServiceInventory(tmp_path, _orchestrator(tmp_path))
    data = inv.get_inventory("proj-1", include_stats=False)
    assert data["services"] == []
    assert data["service_count"] == 0
    assert data["dependencies"] == []


# ---------------------------------------------------------------------------
# TelemetryCollector aggregation
# ---------------------------------------------------------------------------

def _collector_with_inventory(tmp_path):
    orch = _orchestrator(tmp_path)
    inv = ServiceInventory(tmp_path, orch)
    return ProjectTelemetryCollector(inv)


def test_probe_targets_requires_running_env(tmp_path):
    _write_project(tmp_path)
    coll = _collector_with_inventory(tmp_path)
    with pytest.raises(TelemetryUnavailable):
        coll._probe_targets("proj-1")


def test_probe_targets_use_unique_container_names_not_service_names(tmp_path):
    """Regression: bare compose service names collide across simultaneously
    running projects on the engine's shared docker DNS. Probes must target
    the globally-unique container name, and services without a container
    must not be probed at all (a bare-name fallback could hit another
    project's container and fabricate telemetry)."""
    _write_project(tmp_path)
    coll = _collector_with_inventory(tmp_path)

    fake_inv = {
        "environment": {"running": True},
        "services": [
            {"name": "auth-service", "service_type": "application", "port": 3000,
             "container": {"name": "proj-auth-service-1", "status": "running"}},
            {"name": "ghost-service", "service_type": "application", "port": 3000,
             "container": None},
            {"name": "noport", "service_type": "application", "port": None,
             "container": {"name": "proj-noport-1", "status": "running"}},
        ],
    }
    coll.inventory.get_inventory = lambda *a, **k: fake_inv
    targets = coll._probe_targets("proj-1")
    assert len(targets) == 1
    assert targets[0]["service"] == "auth-service"
    assert "proj-auth-service-1:3000" in targets[0]["url"]
    assert "auth-service:3000" not in targets[0]["url"]


def test_summarize_aggregates_real_samples():
    samples = []
    for i in range(10):
        samples.append({
            "service": "api", "timestamp": "t", "latency_ms": 10 + i,
            "success": True, "status_code": 200, "error": None,
        })
    for i in range(5):
        samples.append({
            "service": "api", "timestamp": "t", "latency_ms": 50,
            "success": False, "status_code": 500, "error": "HTTPError",
        })
    samples += [
        {"service": "db", "timestamp": "t", "latency_ms": 5, "success": True,
         "status_code": 200, "error": None},
    ]
    coll = ProjectTelemetryCollector(None)
    out = coll._summarize(samples, window_seconds=10)

    assert out["total_requests"] == 16
    assert out["request_rate_rps"] == 1.6
    assert out["error_rate"] == round(5 / 16, 4)
    api = out["by_service"]["api"]
    assert api["requests"] == 15
    assert api["errors"] == 5
    assert api["error_rate"] == round(5 / 15, 4)
    assert api["p95_latency_ms"] is not None
    assert api["availability"] == round(1 - 5 / 15, 4)
    assert "db" in out["by_service"]


def test_percentile_and_downsample():
    coll = ProjectTelemetryCollector(None)
    assert coll._percentile([], 95) is None
    assert coll._percentile([1, 2, 3, 4, 5], 50) == 3
    big = [{"service": "s", "latency_ms": i, "success": True} for i in range(1000)]
    assert len(coll._downsample(big, max_points=50)) == 50


# ---------------------------------------------------------------------------
# DockerFaultController
# ---------------------------------------------------------------------------

def _fault_fixture(tmp_path):
    _write_project(tmp_path)
    orch = _orchestrator(tmp_path)
    orch._registry["proj-compose"] = {"workspace_path": str(tmp_path / "proj-1")}
    inv = ServiceInventory(tmp_path, orch)
    ctl = DockerFaultController(orch, inv)

    # fake live container for users-service
    cid = "deadbeef"
    payload = {
        "Id": cid,
        "Name": "/proj-compose-users-service-1",
        "State": {"Status": "running"},
        "Config": {"Labels": {
            "com.docker.compose.project": "proj-compose",
            "com.docker.compose.service": "users-service",
        }},
    }
    fake_ps = subprocess.CompletedProcess(["docker"], 0, cid + "\n", "")
    fake_inspect = subprocess.CompletedProcess(["docker"], 0, json.dumps([payload]), "")
    return ctl, orch, fake_ps, fake_inspect


def _fault_docker(calls, fake_ps, fake_inspect):
    """Fake for DockerFaultController._docker — receives args without the
    leading 'docker' binary name."""
    def fake(args, timeout=30):
        calls.append(list(args))
        if args[0] == "ps":
            return fake_ps
        if args[0] == "inspect" and "NanoCpus" in args:
            return subprocess.CompletedProcess(args, 0, "2000000000\n", "")
        if args[0] == "inspect":
            return fake_inspect
        return subprocess.CompletedProcess(args, 0, "", "")
    return fake


@pytest.mark.asyncio
async def test_apply_pause_fault_and_cleanup(tmp_path):
    ctl, orch, fake_ps, fake_inspect = _fault_fixture(tmp_path)
    calls = []

    with patch.object(ctl, "_docker", side_effect=_fault_docker(calls, fake_ps, fake_inspect)):
        # live-container lookup goes through orchestrator._run_docker
        with patch.object(orch, "_run_docker", side_effect=lambda a, timeout=60: (
            fake_ps if a[0] == "ps" else fake_inspect
        )):
            record = await ctl.apply("proj-1", "users-service", "timeout", 0, 5)
        assert record["status"] == "active"
        assert record["fault_type"] == "timeout"
        assert any(c[0] == "pause" for c in calls)

        await ctl.remove("proj-1", record["id"])
        assert any(c[0] == "unpause" for c in calls)


@pytest.mark.asyncio
async def test_apply_reset_peer_restores_aliases(tmp_path):
    ctl, orch, fake_ps, fake_inspect = _fault_fixture(tmp_path)
    calls = []

    with patch.object(ctl, "_docker", side_effect=_fault_docker(calls, fake_ps, fake_inspect)), \
         patch.object(orch, "_run_docker", side_effect=lambda a, timeout=60: (
             fake_ps if a[0] == "ps" else fake_inspect
         )):
        record = await ctl.apply("proj-1", "users-service", "reset_peer", 0, 5)
        assert "disconnect" in record["applied_mechanism"]
        await ctl.remove("proj-1", record["id"])

    connect = [c for c in calls if c[0:2] == ["network", "connect"]]
    assert connect, "expected network connect on cleanup"
    args = connect[-1]
    assert "--alias" in args and "users-service" in args


@pytest.mark.asyncio
async def test_apply_rejects_unknown_service_and_bad_type(tmp_path):
    ctl, orch, fake_ps, fake_inspect = _fault_fixture(tmp_path)
    calls = []
    with patch.object(ctl, "_docker", side_effect=_fault_docker(calls, fake_ps, fake_inspect)), \
         patch.object(orch, "_run_docker", side_effect=lambda a, timeout=60: (
             fake_ps if a[0] == "ps" else fake_inspect
         )):
        with pytest.raises(FaultInjectionError):
            await ctl.apply("proj-1", "nope", "timeout", 0, 5)
    with pytest.raises(FaultInjectionError):
        await ctl.apply("proj-1", "users-service", "bogus", 0, 5)
    with pytest.raises(FaultInjectionError):
        await ctl.apply("proj-1", "users-service", "timeout", 0, 0)


@pytest.mark.asyncio
async def test_remove_unknown_fault_raises(tmp_path):
    ctl, *_ = _fault_fixture(tmp_path)
    with pytest.raises(FaultInjectionError):
        await ctl.remove("proj-1", "df-nonexistent")


def test_orphaned_faults_restored_on_controller_init(tmp_path):
    """Engine restart must not leave docker-side faults applied: records
    persisted in .docker_faults.json are reconciled at startup."""
    ctl, orch, fake_ps, fake_inspect = _fault_fixture(tmp_path)
    state = tmp_path / '.docker_faults.json'
    state.write_text(json.dumps([{
        "id": "df-orphan", "project_id": "proj-1", "compose_project": "proj-compose",
        "target_service": "users-service", "container_id": "deadbeef",
        "container_name": "proj-compose-users-service-1",
        "fault_type": "timeout", "status": "active",
    }]))
    calls = []
    with patch.object(DockerFaultController, "_docker",
                      side_effect=_fault_docker(calls, fake_ps, fake_inspect)):
        DockerFaultController(orch, ctl.inventory)
    assert any(c[0] == "unpause" for c in calls)
    saved = json.loads(state.read_text())
    assert saved[0]["status"] == "cleaned"


def test_list_active_filters_by_project(tmp_path):
    ctl, *_ = _fault_fixture(tmp_path)
    ctl._active["f1"] = {"id": "f1", "project_id": "proj-1", "status": "active"}
    ctl._active["f2"] = {"id": "f2", "project_id": "other", "status": "active"}
    assert [f["id"] for f in ctl.list_active("proj-1")] == ["f1"]
    assert len(ctl.list_active()) == 2
