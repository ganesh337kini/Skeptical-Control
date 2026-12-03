"""Unit tests for the environment lifecycle orchestrator.

Docker CLI and compose subprocess calls are faked — these tests verify
orchestration logic (compose discovery, security policy, status mapping,
cleanup scoping), not Docker itself.
"""
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from src.services.orchestrator import (
    DockerOrchestrator,
    ComposeSecurityError,
    find_compose_files,
)


def _inspect_payload(cid, name, service, state='running', health=None, project='p'):
    return {
        'Id': cid,
        'Name': f'/{name}',
        'State': {
            'Status': state,
            'Health': {'Status': health} if health else None,
        },
        'Config': {'Labels': {
            'com.docker.compose.project': project,
            'com.docker.compose.service': service,
            'skeptical.environment.started_at': datetime.now(timezone.utc).isoformat(),
        }},
    }


class FakeDocker:
    """Stubs orchestrator._run_docker with canned container state."""

    def __init__(self, containers=None, networks=None, volumes=None, daemon_up=True):
        # containers: list of _inspect_payload dicts
        self.containers = containers or []
        self.networks = networks or []
        self.volumes = volumes or []
        self.daemon_up = daemon_up
        self.calls = []

    def __call__(self, args, timeout=60):
        self.calls.append(args)
        if not self.daemon_up:
            return subprocess.CompletedProcess(args, 1, '', 'Cannot connect to the Docker daemon')
        if args[:2] == ['info', '--format'] or args[0] == 'info':
            return subprocess.CompletedProcess(args, 0, '27.0.0', '')
        if args[0] == 'ps':
            return subprocess.CompletedProcess(
                args, 0, '\n'.join(c['Id'] for c in self.containers) + '\n', '')
        if args[0] == 'inspect':
            wanted = set(args[1:])
            data = [c for c in self.containers if c['Id'] in wanted]
            return subprocess.CompletedProcess(args, 0, json.dumps(data), '')
        if args[0] == 'logs':
            return subprocess.CompletedProcess(args, 0, 'fake logs\n', '')
        if args[0] in ('network', 'volume'):
            sub = args[1]
            items = self.networks if args[0] == 'network' else self.volumes
            if sub == 'ls':
                return subprocess.CompletedProcess(args, 0, '\n'.join(i['Id'] for i in items) + '\n', '')
            if sub == 'rm':
                for i in items:
                    if i['Id'] in args[2:]:
                        i['removed'] = True
                return subprocess.CompletedProcess(args, 0, '', '')
        if args[0] in ('stop', 'rm'):
            cid = args[-1]
            for c in self.containers:
                if c['Id'] == cid:
                    c['State']['Status'] = 'exited' if args[0] == 'stop' else 'removing'
                    c['removed'] = args[0] == 'rm'
            return subprocess.CompletedProcess(args, 0, cid + '\n', '')
        return subprocess.CompletedProcess(args, 0, '', '')


@pytest.fixture
def workspace(tmp_path):
    ws = tmp_path / 'workspaces'
    ws.mkdir(parents=True, exist_ok=True)
    return ws


@pytest.fixture
def orchestrator(workspace):
    orch = DockerOrchestrator(workspace)
    orch.startup_timeout = 1  # keep waits short in tests
    return orch


def make_project(ws: Path, project_id: str, compose: dict, subdir: str = '') -> Path:
    proj = ws / project_id
    target = proj / subdir if subdir else proj
    target.mkdir(parents=True, exist_ok=True)
    (target / 'docker-compose.yml').write_text(yaml.dump(compose))
    return proj


GOOD_COMPOSE = {
    'services': {
        'web': {'image': 'nginx:alpine', 'ports': ['8080:80']},
        'api': {'image': 'redis:alpine'},
    }
}


# ---------------------------------------------------------------------------
# Compose discovery
# ---------------------------------------------------------------------------

def test_find_compose_files_root(workspace):
    proj = make_project(workspace, 'p1', GOOD_COMPOSE)
    assert find_compose_files(proj) == [proj / 'docker-compose.yml']


def test_find_compose_files_nested(workspace):
    proj = make_project(workspace, 'p2', GOOD_COMPOSE, subdir='Sample-Shop-Fixed')
    found = find_compose_files(proj)
    assert len(found) == 1
    assert 'Sample-Shop-Fixed' in str(found[0])


def test_find_compose_files_none(workspace):
    proj = workspace / 'p3'
    proj.mkdir(parents=True)
    assert find_compose_files(proj) == []


# ---------------------------------------------------------------------------
# Security policy
# ---------------------------------------------------------------------------

def test_sanitize_accepts_normal_compose(orchestrator):
    assert orchestrator._sanitize_compose(GOOD_COMPOSE) == []


def test_sanitize_rejects_privileged(orchestrator):
    bad = {'services': {'x': {'image': 'a', 'privileged': True}}}
    assert any('privileged' in v for v in orchestrator._sanitize_compose(bad))


def test_sanitize_rejects_host_network(orchestrator):
    bad = {'services': {'x': {'image': 'a', 'network_mode': 'host'}}}
    assert any('network_mode' in v for v in orchestrator._sanitize_compose(bad))


def test_sanitize_rejects_docker_sock(orchestrator):
    bad = {'services': {'x': {'image': 'a', 'volumes': ['/var/run/docker.sock:/var/run/docker.sock']}}}
    assert any('docker.sock' in v or 'host path' in v for v in orchestrator._sanitize_compose(bad))


def test_sanitize_rejects_absolute_host_path(orchestrator):
    bad = {'services': {'x': {'image': 'a', 'volumes': ['/etc/passwd:/etc/passwd']}}}
    assert orchestrator._sanitize_compose(bad) != []


def test_sanitize_allows_named_and_relative_volumes(orchestrator):
    good = {'services': {'x': {'image': 'a', 'volumes': ['data:/data', './local:/local']}}}
    assert orchestrator._sanitize_compose(good) == []


def test_sanitize_rejects_empty_services(orchestrator):
    assert orchestrator._sanitize_compose({'services': {}}) != []
    assert orchestrator._sanitize_compose({}) != []


def test_apply_resource_limits_injects_isolation(orchestrator, workspace):
    proj = make_project(workspace, 'p4', GOOD_COMPOSE)
    compose_file = orchestrator._find_compose_file(proj)
    modified = orchestrator._apply_resource_limits(compose_file, 'skeptical-test')
    data = yaml.safe_load(modified.read_text())
    for svc in data['services'].values():
        assert svc['networks'] == ['skeptical-isolated']
        assert svc['mem_limit'] == orchestrator.memory_limit
        labels = svc['labels']
        label_keys = labels if isinstance(labels, dict) else {l.split('=')[0] for l in labels}
        assert 'skeptical.environment.project' in (
            label_keys if isinstance(label_keys, dict) else label_keys)
    assert data['networks']['skeptical-isolated']['internal'] is True
    original = yaml.safe_load(compose_file.read_text())
    assert 'skeptical-isolated' not in str(original.get('networks', {}))


# ---------------------------------------------------------------------------
# start_environment
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_start_missing_workspace(orchestrator):
    with pytest.raises(ValueError, match='Workspace not found'):
        await orchestrator.start_environment('nope', '/tmp/x.zip')


@pytest.mark.asyncio
async def test_start_no_compose_file(orchestrator, workspace):
    proj = workspace / 'p5'
    proj.mkdir(parents=True)
    with pytest.raises(ValueError, match='No supported Docker Compose'):
        await orchestrator.start_environment('p5', '/tmp/x.zip')


@pytest.mark.asyncio
async def test_start_rejects_unsafe_compose(orchestrator, workspace):
    bad = {'services': {'x': {'image': 'a', 'privileged': True}}}
    make_project(workspace, 'p6', bad)
    with pytest.raises(ComposeSecurityError):
        await orchestrator.start_environment('p6', '/tmp/x.zip')


@pytest.mark.asyncio
async def test_start_compose_up_failure_cleans_up(orchestrator, workspace):
    make_project(workspace, 'p7', GOOD_COMPOSE)
    fake = FakeDocker()
    orchestrator._docker_client = None
    with patch.object(orchestrator, '_run_docker', fake), \
         patch.object(orchestrator, '_run_compose') as run_compose, \
         patch.object(orchestrator, '_cleanup_compose_project') as cleanup:
        run_compose.return_value = subprocess.CompletedProcess(
            args=[], returncode=1, stdout='', stderr='build failed: no such file')
        with pytest.raises(RuntimeError, match='docker compose up failed'):
            await orchestrator.start_environment('p7', '/tmp/x.zip')
        cleanup.assert_called_once()


@pytest.mark.asyncio
async def test_start_timeout_cleans_up(orchestrator, workspace):
    make_project(workspace, 'p8', GOOD_COMPOSE)
    fake = FakeDocker()
    with patch.object(orchestrator, '_run_docker', fake), \
         patch.object(orchestrator, '_run_compose') as run_compose, \
         patch.object(orchestrator, '_cleanup_compose_project') as cleanup:
        run_compose.side_effect = subprocess.TimeoutExpired(cmd='up', timeout=1)
        with pytest.raises(RuntimeError, match='timed out'):
            await orchestrator.start_environment('p8', '/tmp/x.zip')
        cleanup.assert_called_once()


@pytest.mark.asyncio
async def test_start_container_exits_fails(orchestrator, workspace):
    make_project(workspace, 'p9', GOOD_COMPOSE)
    containers = [
        _inspect_payload('c1', 'p9-web-1', 'web', state='exited'),
        _inspect_payload('c2', 'p9-api-1', 'api'),
    ]
    fake = FakeDocker(containers=containers)
    with patch.object(orchestrator, '_run_docker', fake), \
         patch.object(orchestrator, '_run_compose') as run_compose:
        run_compose.return_value = subprocess.CompletedProcess(args=[], returncode=0, stdout='', stderr='')
        with pytest.raises(RuntimeError, match='exited during startup'):
            await orchestrator.start_environment('p9', '/tmp/x.zip')


@pytest.mark.asyncio
async def test_start_success(orchestrator, workspace):
    make_project(workspace, 'p10', GOOD_COMPOSE)
    containers = [
        _inspect_payload('c1', 'p10-web-1', 'web'),
        _inspect_payload('c2', 'p10-api-1', 'api'),
    ]
    fake = FakeDocker(containers=containers)
    with patch.object(orchestrator, '_run_docker', fake), \
         patch.object(orchestrator, '_run_compose') as run_compose:
        run_compose.return_value = subprocess.CompletedProcess(args=[], returncode=0, stdout='', stderr='')
        result = await orchestrator.start_environment('p10', '/tmp/x.zip')
    assert result['status'] == 'running'
    assert set(result['container_ids']) == {'web', 'api'}
    assert result['docker_compose_project'].startswith('skeptical-p10-')
    reg = json.loads((workspace / '.environment_registry.json').read_text())
    assert result['docker_compose_project'] in reg


@pytest.mark.asyncio
async def test_start_waits_for_health(orchestrator, workspace):
    make_project(workspace, 'p12', GOOD_COMPOSE)
    containers = [
        _inspect_payload('c1', 'p12-web-1', 'web'),
        _inspect_payload('c2', 'p12-api-1', 'api', health='starting'),
    ]
    # give api a healthcheck so the wait loop must see 'healthy'
    containers[1]['State']['Health'] = {'Status': 'healthy'}
    fake = FakeDocker(containers=containers)
    with patch.object(orchestrator, '_run_docker', fake), \
         patch.object(orchestrator, '_run_compose') as run_compose:
        run_compose.return_value = subprocess.CompletedProcess(args=[], returncode=0, stdout='', stderr='')
        result = await orchestrator.start_environment('p12', '/tmp/x.zip')
    assert result['status'] == 'running'


@pytest.mark.asyncio
async def test_start_docker_daemon_down(orchestrator, workspace):
    make_project(workspace, 'p11', GOOD_COMPOSE)
    fake = FakeDocker(daemon_up=False)
    with patch.object(orchestrator, '_run_docker', fake), \
         patch.object(orchestrator, '_run_compose') as run_compose, \
         patch.object(orchestrator, '_cleanup_compose_project') as cleanup:
        run_compose.return_value = subprocess.CompletedProcess(args=[], returncode=0, stdout='', stderr='')
        with pytest.raises(Exception):
            await orchestrator.start_environment('p11', '/tmp/x.zip')
        cleanup.assert_called_once()


# ---------------------------------------------------------------------------
# status / stop / expiry
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_get_status_daemon_down(orchestrator):
    orchestrator._run_docker = FakeDocker(daemon_up=False)
    with patch.object(orchestrator, '_run_docker', orchestrator._run_docker):
        result = await orchestrator.get_status('skeptical-nothing')
    assert result['status'] == 'error'
    assert 'daemon' in result['error'].lower()


@pytest.mark.asyncio
async def test_get_status_empty(orchestrator):
    fake = FakeDocker()
    with patch.object(orchestrator, '_run_docker', fake):
        result = await orchestrator.get_status('skeptical-nothing')
    assert result['status'] == 'stopped'
    assert result['containers'] == []


@pytest.mark.asyncio
async def test_get_status_running_and_degraded(orchestrator):
    containers = [
        _inspect_payload('c1', 'a-web-1', 'web'),
        _inspect_payload('c2', 'a-api-1', 'api', state='exited'),
    ]
    fake = FakeDocker(containers=containers)
    with patch.object(orchestrator, '_run_docker', fake):
        result = await orchestrator.get_status('proj')
    assert result['status'] == 'degraded'
    assert len(result['containers']) == 2


@pytest.mark.asyncio
async def test_time_limit_auto_stop(orchestrator, workspace):
    orchestrator.time_limit = 0  # everything is expired
    containers = [_inspect_payload('c1', 'a-web-1', 'web')]
    fake = FakeDocker(containers=containers)
    orchestrator._register('proj-old', {'started_at': '2000-01-01T00:00:00+00:00'})
    with patch.object(orchestrator, '_run_docker', fake):
        result = await orchestrator.get_status('proj-old')
    assert result['status'] == 'stopped'
    assert result.get('reason') == 'time_limit_exceeded'
    rm_calls = [c for c in fake.calls if c[0] == 'rm']
    assert rm_calls, 'expected container removal during auto-stop'


@pytest.mark.asyncio
async def test_stop_only_removes_project_containers(orchestrator):
    mine = _inspect_payload('c1', 'p-web-1', 'web', project='my-proj')
    other = _inspect_payload('c2', 'other-web-1', 'web', project='other-proj')

    class SelectiveDocker(FakeDocker):
        def __call__(self, args, timeout=60):
            if args[0] == 'ps':
                # emulate the label filter: only return matching project
                project = next((a.rsplit('=', 1)[-1] for a in args if a.startswith('label=com.docker.compose.project=')), '')
                matched = [c for c in self.containers
                           if c['Config']['Labels']['com.docker.compose.project'] == project]
                return subprocess.CompletedProcess(args, 0, '\n'.join(c['Id'] for c in matched) + '\n', '')
            return super().__call__(args, timeout)

    fake = SelectiveDocker(containers=[mine, other])
    with patch.object(orchestrator, '_run_docker', fake):
        result = await orchestrator.stop_environment('my-proj')
    assert result['status'] == 'stopped'
    assert mine.get('removed') or mine['State']['Status'] == 'exited'
    assert not other.get('removed')
    assert other['State']['Status'] == 'running'


@pytest.mark.asyncio
async def test_get_logs(orchestrator):
    containers = [_inspect_payload('c1', 'a-web-1', 'web')]
    fake = FakeDocker(containers=containers)
    with patch.object(orchestrator, '_run_docker', fake):
        result = await orchestrator.get_logs('proj')
    assert 'web' in result['logs']
    assert 'fake logs' in result['logs']['web']
