"""Permanent compatibility suite: generated fixtures for varied uploaded
application shapes (single service → 25 services, cycles, shared deps,
databases/caches, missing healthchecks, invalid deps, no telemetry).

These verify discovery, dependency extraction, inventory merge, probe
targeting, fault validation and RCA behavior — not Docker itself.
"""
import json
import subprocess
from pathlib import Path

import pytest
import yaml

from src.services.inventory import ServiceInventory
from src.services.telemetry import ProjectTelemetryCollector, TelemetryUnavailable
from src.services.docker_faults import DockerFaultController, FaultInjectionError
from src.services.rca import ExplainableRCA
from src.services.orchestrator import DockerOrchestrator


# ---------------------------------------------------------------------------
# Fixture generators
# ---------------------------------------------------------------------------

def svc_yaml(name, image=None, build=None, port=3000, deps=None, healthcheck=True,
             expose=True, env=None):
    cfg = {"restart": "unless-stopped"}
    if image:
        cfg["image"] = image
    if build:
        cfg["build"] = build
    if env:
        cfg["environment"] = env
    if expose:
        cfg["expose"] = [str(port)]
    if deps:
        cfg["depends_on"] = deps
    if healthcheck:
        cfg["healthcheck"] = {"test": ["CMD", "curl", "-f", f"http://localhost:{port}/health"]}
    return name, cfg


def write_project(tmp_path: Path, services: dict, project_id="compat-proj",
                  nested=True) -> Path:
    root = tmp_path / project_id
    sub = root / "App" if nested else root
    sub.mkdir(parents=True)
    (sub / "docker-compose.yml").write_text(yaml.safe_dump({"services": services}))
    return root


def make_inventory(tmp_path):
    return ServiceInventory(tmp_path, DockerOrchestrator(tmp_path))


def declared(tmp_path, project_id="compat-proj"):
    return make_inventory(tmp_path)._declared_services(project_id)


# A. Single-service application -------------------------------------------------

def test_compat_a_single_service(tmp_path):
    write_project(tmp_path, dict([svc_yaml("web", image="nginx:alpine")]))
    services, deps = declared(tmp_path)
    assert [s["name"] for s in services] == ["web"]
    assert services[0]["service_type"] == "proxy"
    assert deps == []


# B. Three-service chain ---------------------------------------------------------

def test_compat_b_three_service_chain(tmp_path):
    write_project(tmp_path, dict([
        svc_yaml("web", image="app", deps=["api"]),
        svc_yaml("api", image="app", deps=["db"]),
        svc_yaml("db", image="postgres:16"),
    ]))
    services, deps = declared(tmp_path)
    assert len(services) == 3
    pairs = {(d["from"], d["to"]) for d in deps}
    assert ("web", "api") in pairs and ("api", "db") in pairs
    db = next(s for s in services if s["name"] == "db")
    assert db["service_type"] == "database"


# C/D. Generated 15- and 25-service meshes ----------------------------------------

def _mesh(n, tmp_path):
    services = {}
    for i in range(n):
        name = f"svc-{i:02d}"
        deps = [f"svc-{(i + 7) % n}"] if i % 3 == 0 else None  # sparse ring deps
        services[name] = svc_yaml(name, image="app", deps=deps)[1]
    write_project(tmp_path, services)
    return services


def test_compat_c_fifteen_services(tmp_path):
    _mesh(15, tmp_path)
    services, deps = declared(tmp_path)
    assert len(services) == 15
    assert all(s["port"] == 3000 for s in services)
    assert len(deps) == len([d for d in deps if d["type"] == "depends_on"])


def test_compat_d_twentyfive_services(tmp_path):
    _mesh(25, tmp_path)
    services, deps = declared(tmp_path)
    assert len(services) == 25
    assert len({s["name"] for s in services}) == 25


# E. Dependency cycles ------------------------------------------------------------

def test_compat_e_dependency_cycle(tmp_path):
    write_project(tmp_path, dict([
        svc_yaml("a", image="app", deps=["b"]),
        svc_yaml("b", image="app", deps=["c"]),
        svc_yaml("c", image="app", deps=["a"]),
    ]))
    services, deps = declared(tmp_path)
    pairs = {(d["from"], d["to"]) for d in deps}
    assert ("a", "b") in pairs and ("b", "c") in pairs and ("c", "a") in pairs
    inv = make_inventory(tmp_path).get_inventory("compat-proj", include_stats=False)
    assert inv["service_count"] == 3  # cycle must not break discovery


# F. Shared dependencies (diamond) -------------------------------------------------

def test_compat_f_shared_dependencies(tmp_path):
    write_project(tmp_path, dict([
        svc_yaml("web", image="app", deps=["api1", "api2"]),
        svc_yaml("api1", image="app", deps=["db"]),
        svc_yaml("api2", image="app", deps=["db"]),
        svc_yaml("db", image="postgres:16"),
    ]))
    _, deps = declared(tmp_path)
    dependents_of_db = [d["from"] for d in deps if d["to"] == "db"]
    assert sorted(dependents_of_db) == ["api1", "api2"]


# G. Database and cache ------------------------------------------------------------

def test_compat_g_database_and_cache(tmp_path):
    write_project(tmp_path, dict([
        svc_yaml("app", image="app", deps=["pg", "redis"]),
        svc_yaml("pg", image="postgres:16"),
        svc_yaml("redis", image="redis:7"),
    ]))
    services, _ = declared(tmp_path)
    types = {s["name"]: s["service_type"] for s in services}
    assert types["pg"] == "database"
    assert types["redis"] == "cache"


# H. Missing health checks -----------------------------------------------------------

def test_compat_h_missing_healthchecks(tmp_path):
    write_project(tmp_path, dict([
        svc_yaml("a", image="app", healthcheck=False),
        svc_yaml("b", image="app", healthcheck=True),
    ]))
    services, _ = declared(tmp_path)
    hc = {s["name"]: s["healthcheck_declared"] for s in services}
    assert hc == {"a": False, "b": True}


# I. Unhealthy containers merge ------------------------------------------------------

def test_compat_i_unhealthy_container_state(tmp_path):
    write_project(tmp_path, dict([svc_yaml("web", image="app")]))
    orch = DockerOrchestrator(tmp_path)
    orch._registry["proj-compose"] = {"workspace_path": str(tmp_path / "compat-proj")}
    payload = {
        "Id": "c1", "Name": "/proj-compose-web-1",
        "State": {"Status": "running", "Health": {"Status": "unhealthy"}},
        "Config": {"Labels": {
            "com.docker.compose.project": "proj-compose",
            "com.docker.compose.service": "web"}},
    }
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(orch, "_run_docker", lambda a, timeout=60: subprocess.CompletedProcess(
            a, 0, "c1\n" if a[0] == "ps" else json.dumps([payload]), ""))
        inv = ServiceInventory(tmp_path, orch).get_inventory("compat-proj", include_stats=False)
    web = inv["services"][0]
    assert web["running"] is True
    assert web["container"]["health"] == "unhealthy"


# J. Slow-starting services are reported, not hidden ----------------------------------

def test_compat_j_slow_start_still_reported(tmp_path):
    write_project(tmp_path, dict([svc_yaml("slow", image="app")]))
    inv = make_inventory(tmp_path).get_inventory("compat-proj", include_stats=False)
    assert inv["environment"]["running"] is False
    assert inv["services"][0]["running"] is False
    assert inv["services"][0]["container"] is None


# K. Invalid dependency declarations ----------------------------------------------------

def test_compat_k_invalid_dependency_refs_filtered(tmp_path):
    write_project(tmp_path, dict([
        svc_yaml("a", image="app", deps=["ghost-service", "b"]),
        svc_yaml("b", image="app"),
    ]))
    _, deps = declared(tmp_path)
    pairs = {(d["from"], d["to"]) for d in deps}
    assert ("a", "ghost-service") not in pairs
    assert ("a", "b") in pairs


def test_compat_k_depends_on_env_var_form(tmp_path):
    write_project(tmp_path, dict([
        svc_yaml("a", image="app", deps={"b": {"condition": "service_healthy"}}),
        svc_yaml("b", image="app"),
    ]))
    _, deps = declared(tmp_path)
    assert ("a", "b") in {(d["from"], d["to"]) for d in deps}


# L. No application-level telemetry ------------------------------------------------------

def test_compat_l_no_ports_means_no_probe_targets(tmp_path):
    write_project(tmp_path, dict([
        svc_yaml("worker", image="app", expose=False),
    ]))
    coll = make_collector = ProjectTelemetryCollector(make_inventory(tmp_path))
    coll.inventory.get_inventory = lambda *a, **k: {
        "environment": {"running": True},
        "services": [{"name": "worker", "port": None,
                      "container": {"name": "proj-worker-1"}}],
    }
    with pytest.raises(TelemetryUnavailable):
        coll._probe_targets("compat-proj")


# Cross-cutting: RCA over discovered registry --------------------------------------------

def test_compat_rca_uses_discovered_names_only(tmp_path):
    write_project(tmp_path, dict([
        svc_yaml("svc-a", image="app", deps=["svc-b"]),
        svc_yaml("svc-b", image="postgres:16"),
    ]))
    services, deps = declared(tmp_path)
    result = ExplainableRCA().analyze({
        "metrics": {"by_service": {
            "svc-b": {"error_rate": 0.2, "p95_latency_ms": 50, "availability": 0.9,
                      "dependency_failures": 0, "requests": 10, "errors": 2},
        }},
        "services": [{"name": s["name"]} for s in services],
        "dependencies": deps,
    })
    assert result["top_suspect"] == "svc-b"
    db = next(s for s in result["suspects"] if s["service"] == "svc-b")
    assert db["impacted_services"] == ["svc-a"]
    a = next(s for s in result["suspects"] if s["service"] == "svc-a")
    assert a["telemetry_status"] == "missing"


@pytest.mark.asyncio
async def test_compat_fault_rejects_service_without_container(tmp_path):
    write_project(tmp_path, dict([svc_yaml("web", image="app")]))
    orch = DockerOrchestrator(tmp_path)
    ctl = DockerFaultController(orch, make_inventory(tmp_path))
    # no running environment -> compose_project missing
    with pytest.raises(FaultInjectionError):
        await ctl.apply("compat-proj", "web", "timeout", 0, 5)
