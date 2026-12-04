import os
import subprocess
import json
import yaml
from pathlib import Path
from typing import Dict, List, Optional, Any
from datetime import datetime, timezone
import uuid


COMPOSE_FILE_NAMES = [
    'docker-compose.yml',
    'docker-compose.yaml',
    'compose.yml',
    'compose.yaml',
]

FORBIDDEN_PID_IPC = {'host'}
DANGEROUS_CAPABILITIES = {'ALL', 'SYS_ADMIN', 'SYS_PTRACE', 'NET_ADMIN', 'DAC_READ_SEARCH'}
HOST_PATH_PREFIXES = ('/etc/', '/root/', '/home/', '/Users/', '/var/run/', '/var/lib/docker')


def find_compose_files(root: Path, max_depth: int = 5) -> List[Path]:
    """Recursively find compose files, shallowest first."""
    matches: List[Path] = []
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith('.') and d != 'node_modules']
        depth = len(Path(dirpath).relative_to(root).parts)
        if depth > max_depth:
            dirnames[:] = []
            continue
        for name in COMPOSE_FILE_NAMES:
            candidate = Path(dirpath) / name
            if candidate.name in filenames or candidate.exists():
                matches.append(candidate)
                break
    matches.sort(key=lambda p: (len(p.relative_to(root).parts), str(p)))
    return matches


def _volume_source(volume: Any) -> Optional[str]:
    """Extract the host-side source of a compose volume entry."""
    if isinstance(volume, str):
        # "host_path:container[:mode]" — named volumes have no path-like source
        parts = volume.split(':')
        if len(parts) >= 2 and parts[0].startswith(('/', '.', '~')):
            return parts[0]
        return None
    if isinstance(volume, dict):
        src = volume.get('source') or volume.get('src') or ''
        if isinstance(src, str) and src.startswith(('/', '.', '~')):
            return src
    return None


class ComposeSecurityError(ValueError):
    pass


class DockerOrchestrator:
    def __init__(self, workspace_dir: Path):
        self.workspace_dir = Path(workspace_dir)
        self.workspace_dir.mkdir(parents=True, exist_ok=True)
        self.cpu_limit = os.getenv('DOCKER_CPU_LIMIT', '2')
        self.memory_limit = os.getenv('DOCKER_MEMORY_LIMIT', '2g')
        self.time_limit = int(os.getenv('DOCKER_TIME_LIMIT', '300'))  # 5 minutes
        self.startup_timeout = int(os.getenv('DOCKER_STARTUP_TIMEOUT', '180'))
        self._registry_path = self.workspace_dir / '.environment_registry.json'
        self._registry: Dict[str, Dict[str, Any]] = self._load_registry()

    # ------------------------------------------------------------------
    # Subprocess helpers (Docker CLI — the daemon socket is mounted)
    # ------------------------------------------------------------------

    def _compose_cmd(self) -> List[str]:
        """Prefer Compose v2 plugin, fall back to the docker-compose shim."""
        try:
            result = subprocess.run(
                ['docker', 'compose', 'version'],
                capture_output=True, text=True, timeout=15
            )
            if result.returncode == 0:
                return ['docker', 'compose']
        except Exception:
            pass
        return ['docker-compose']

    def _run_compose(self, args: List[str], cwd: Path, timeout: int = 120) -> subprocess.CompletedProcess:
        cmd = self._compose_cmd() + args
        return subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, timeout=timeout)

    def _run_docker(self, args: List[str], timeout: int = 60) -> subprocess.CompletedProcess:
        return subprocess.run(
            ['docker'] + args, capture_output=True, text=True, timeout=timeout
        )

    def _docker_available(self) -> bool:
        try:
            return self._run_docker(['info', '--format', '{{.ServerVersion}}'], timeout=10).returncode == 0
        except Exception:
            return False

    # ------------------------------------------------------------------
    # Environment registry (survives restarts; labels are the fallback)
    # ------------------------------------------------------------------

    def _load_registry(self) -> Dict[str, Dict[str, Any]]:
        try:
            if self._registry_path.exists():
                return json.loads(self._registry_path.read_text())
        except Exception:
            pass
        return {}

    def _save_registry(self) -> None:
        try:
            self._registry_path.write_text(json.dumps(self._registry, indent=2))
        except Exception:
            pass

    def _register(self, project: str, info: Dict[str, Any]) -> None:
        self._registry[project] = info
        self._save_registry()

    def _unregister(self, project: str) -> None:
        self._registry.pop(project, None)
        self._save_registry()

    # ------------------------------------------------------------------
    # Compose file handling
    # ------------------------------------------------------------------

    def _find_compose_file(self, workspace_path: Path) -> Optional[Path]:
        matches = find_compose_files(workspace_path)
        return matches[0] if matches else None

    def _sanitize_compose(self, compose_data: Dict[str, Any]) -> List[str]:
        """Return a list of security violations in an untrusted compose file."""
        violations: List[str] = []
        services = compose_data.get('services') or {}
        if not isinstance(services, dict) or not services:
            violations.append('compose file defines no services')
            return violations

        for name, cfg in services.items():
            if not isinstance(cfg, dict):
                continue
            label = f'service "{name}"'

            if cfg.get('privileged') is True:
                violations.append(f'{label}: privileged mode is not allowed')

            if cfg.get('network_mode'):
                violations.append(
                    f'{label}: network_mode "{cfg.get("network_mode")}" is not allowed '
                    '(uploaded projects must use the managed isolated network)'
                )

            for key in ('pid', 'ipc'):
                if cfg.get(key) in FORBIDDEN_PID_IPC:
                    violations.append(f'{label}: {key}: host is not allowed')

            caps = cfg.get('cap_add') or []
            if isinstance(caps, str):
                caps = [caps]
            for cap in caps:
                if str(cap).upper() in DANGEROUS_CAPABILITIES:
                    violations.append(f'{label}: capability "{cap}" is not allowed')

            devices = cfg.get('devices') or []
            if isinstance(devices, str):
                devices = [devices]
            for dev in devices:
                violations.append(f'{label}: device mapping "{dev}" is not allowed')

            for volume in (cfg.get('volumes') or []):
                src = _volume_source(volume)
                if src is None:
                    continue
                if 'docker.sock' in src:
                    violations.append(f'{label}: Docker socket mount "{src}" is not allowed')
                elif src.startswith(('/', '~')):
                    violations.append(f'{label}: absolute host path mount "{src}" is not allowed')
                elif '..' in Path(src).parts:
                    violations.append(f'{label}: host path mount "{src}" escapes the project')
                elif any(src.startswith(p) or src == p.rstrip('/') for p in HOST_PATH_PREFIXES):
                    violations.append(f'{label}: host path mount "{src}" is not allowed')

            # Builds must stay inside the project directory.
            build = cfg.get('build')
            if isinstance(build, dict):
                ctx = build.get('context', '.')
                if isinstance(ctx, str) and (ctx.startswith('/') or '..' in Path(ctx).parts):
                    violations.append(f'{label}: build context "{ctx}" escapes the project')
        return violations

    def _apply_resource_limits(self, compose_file: Path, project_name: str) -> Path:
        """
        Apply resource limits, security labels and the internal isolated
        network to a copy of the compose file. Original file is untouched.
        """
        with open(compose_file, 'r') as f:
            compose_data = yaml.safe_load(f)

        if not isinstance(compose_data, dict) or 'services' not in compose_data:
            raise ValueError('Invalid docker-compose file: missing "services"')

        started_at = datetime.now(timezone.utc).isoformat()
        for service_config in compose_data['services'].values():
            if not isinstance(service_config, dict):
                continue
            deploy = service_config.setdefault('deploy', {})
            resources = deploy.setdefault('resources', {})
            limits = resources.setdefault('limits', {})
            limits['cpus'] = str(self.cpu_limit)
            limits['memory'] = self.memory_limit
            # compose-spec keys honored by `docker compose up` (non-swarm)
            service_config['mem_limit'] = self.memory_limit
            try:
                service_config['cpus'] = float(self.cpu_limit)
            except (TypeError, ValueError):
                pass

            # Labels let us discover containers and enforce the time limit
            # even if the in-memory registry is lost.
            labels = service_config.get('labels')
            new_labels = {
                'skeptical.environment.project': project_name,
                'skeptical.environment.managed': 'true',
                'skeptical.environment.started_at': started_at,
            }
            if isinstance(labels, dict):
                labels.update(new_labels)
            elif isinstance(labels, list):
                existing = {str(l).split('=', 1)[0] for l in labels}
                for k, v in new_labels.items():
                    if k not in existing:
                        labels.append(f'{k}={v}')
            else:
                service_config['labels'] = new_labels

            # Uploaded compose files may pin container_name, which collides
            # across projects and bypasses project-scoped naming — drop it so
            # Compose generates unique <project>-<service>-<n> names.
            if 'container_name' in service_config:
                service_config.pop('container_name')

            # Move the service exclusively onto the isolated internal network
            # so uploaded projects get no outbound/inbound host connectivity.
            service_config['networks'] = ['skeptical-isolated']

        compose_data.setdefault('networks', {})['skeptical-isolated'] = {
            'name': f'{project_name}-isolated',
            'internal': True,
        }

        modified_file = compose_file.parent / f'.skeptical-compose-{project_name}.yml'
        with open(modified_file, 'w') as f:
            yaml.dump(compose_data, f, default_flow_style=False)
        return modified_file

    # ------------------------------------------------------------------
    # Container discovery via Docker labels + CLI inspect
    # ------------------------------------------------------------------

    def _project_container_ids(self, compose_project: str) -> List[str]:
        try:
            result = self._run_docker(
                ['ps', '-aq', '--filter', f'label=com.docker.compose.project={compose_project}'],
                timeout=30,
            )
            if result.returncode != 0:
                return []
            return [line.strip() for line in result.stdout.splitlines() if line.strip()]
        except Exception:
            return []

    def _inspect_containers(self, container_ids: List[str]) -> List[Dict[str, Any]]:
        if not container_ids:
            return []
        try:
            result = self._run_docker(['inspect'] + container_ids, timeout=30)
            if result.returncode != 0:
                return []
            data = json.loads(result.stdout)
        except Exception:
            return []
        infos = []
        for c in data if isinstance(data, list) else [data]:
            state = c.get('State') or {}
            config = c.get('Config') or {}
            labels = config.get('Labels') or {}
            infos.append({
                'id': c.get('Id', ''),
                'name': (c.get('Name') or '').lstrip('/'),
                'service': labels.get('com.docker.compose.service', ''),
                'status': state.get('Status', 'unknown'),
                'state': state.get('Status', 'unknown'),
                'health': (state.get('Health') or {}).get('Status'),
                'has_healthcheck': bool(state.get('Health')),
                'started_at': labels.get('skeptical.environment.started_at'),
            })
        return infos

    def _project_containers(self, compose_project: str) -> List[Dict[str, Any]]:
        return self._inspect_containers(self._project_container_ids(compose_project))

    def _tail_logs(self, container_id: str, lines: int = 30) -> str:
        try:
            result = self._run_docker(['logs', '--tail', str(lines), container_id], timeout=20)
            out = (result.stdout or '') + (result.stderr or '')
            return out.strip()[-1500:] or '(no logs)'
        except Exception as e:
            return f'(could not fetch logs: {e})'

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def start_environment(self, project_id: str, upload_path: str) -> Dict[str, Any]:
        """
        Start a Docker environment for an already-extracted project workspace.
        """
        workspace_path = self.workspace_dir / project_id
        if not workspace_path.exists():
            raise ValueError(f"Workspace not found: {workspace_path}")

        compose_project = f"skeptical-{project_id[:8]}-{uuid.uuid4().hex[:8]}"

        if not self._docker_available():
            self._cleanup_compose_project(compose_project)
            raise RuntimeError("Docker daemon is not reachable")

        compose_file = self._find_compose_file(workspace_path)
        if not compose_file:
            raise ValueError(
                'No supported Docker Compose file found '
                '(docker-compose.yml/.yaml or compose.yml/.yaml)'
            )

        try:
            with open(compose_file, 'r') as f:
                compose_data = yaml.safe_load(f)
        except Exception as e:
            raise ValueError(f'Could not parse {compose_file.name}: {e}')

        violations = self._sanitize_compose(compose_data or {})
        if violations:
            raise ComposeSecurityError(
                'Compose file rejected by security policy: ' + '; '.join(violations)
            )

        expected_services = list((compose_data.get('services') or {}).keys())

        modified_compose = self._apply_resource_limits(compose_file, compose_project)
        compose_dir = compose_file.parent

        try:
            result = self._run_compose(
                ['-f', str(modified_compose), '-p', compose_project, 'up', '-d'],
                cwd=compose_dir,
                timeout=self.time_limit,
            )
            if result.returncode != 0:
                detail = (result.stderr or result.stdout or '').strip()[-2000:]
                raise RuntimeError(f"docker compose up failed (exit {result.returncode}): {detail}")

            containers = self._wait_for_containers(compose_project, expected_services)
            container_ids = {c['service']: c['id'] for c in containers if c.get('service')}

            # Attach this engine to the project's isolated network so service
            # discovery, health probes, telemetry and faults can reach the
            # containers by their compose service names.
            monitoring_attached = self._attach_monitoring_network(compose_project)

            info = {
                'workspace_path': str(workspace_path),
                'compose_file': str(compose_file),
                'started_at': datetime.now(timezone.utc).isoformat(),
                'container_ids': container_ids,
                'monitoring_network': f'{compose_project}-isolated' if monitoring_attached else None,
            }
            self._register(compose_project, info)

            return {
                "environment_id": compose_project,
                "workspace_path": str(workspace_path),
                "docker_compose_project": compose_project,
                "container_ids": container_ids,
                "containers": containers,
                "resource_limits": {
                    "cpu": self.cpu_limit,
                    "memory": self.memory_limit,
                    "time_limit": self.time_limit
                },
                "monitoring_attached": monitoring_attached,
                "status": "running"
            }

        except subprocess.TimeoutExpired:
            self._cleanup_compose_project(compose_project)
            raise RuntimeError(f"Environment start timed out after {self.time_limit} seconds")
        except Exception as e:
            self._cleanup_compose_project(compose_project)
            if isinstance(e, (ValueError, ComposeSecurityError)):
                raise
            raise RuntimeError(f"Failed to start environment: {e}")

    def _wait_for_containers(self, compose_project: str, expected_services: List[str],
                             timeout: Optional[int] = None) -> List[Dict[str, Any]]:
        """Poll until every expected service has a running (and healthy, if the
        image declares a healthcheck) container, or fail with container logs."""
        import time
        timeout = timeout or self.startup_timeout
        deadline = time.time() + timeout
        last_infos: List[Dict[str, Any]] = []

        while time.time() < deadline:
            infos = self._project_containers(compose_project)
            last_infos = infos

            by_service = {i['service']: i for i in infos if i.get('service')}
            all_good = True
            for svc in expected_services:
                info = by_service.get(svc)
                if info is None or info['state'] != 'running':
                    all_good = False
                    break
                if info.get('health') == 'unhealthy':
                    all_good = False
                    break
            if all_good:
                # Give healthchecks a grace window to report healthy.
                pending_health = [
                    i for i in infos
                    if i.get('health') in (None, 'starting') and i.get('has_healthcheck')
                ]
                if not pending_health:
                    return infos

            # Fail fast if any expected container already exited.
            for svc in expected_services:
                info = by_service.get(svc)
                if info and info['state'] in ('exited', 'dead'):
                    logs = self._tail_logs(info['id'])
                    raise RuntimeError(
                        f"Container for service '{svc}' exited during startup. "
                        f"Logs: {logs}"
                    )

            time.sleep(2)

        # Final check after deadline — accept running containers whose
        # healthcheck simply never reported, but fail on exited/missing/unhealthy.
        by_service = {i['service']: i for i in last_infos if i.get('service')}
        problems = []
        for svc in expected_services:
            info = by_service.get(svc)
            if info is None:
                problems.append(f"no container for service '{svc}'")
            elif info['state'] != 'running':
                problems.append(f"service '{svc}' state={info['state']}")
            elif info.get('health') == 'unhealthy':
                logs = self._tail_logs(info['id'])
                problems.append(f"service '{svc}' health=unhealthy. Logs: {logs}")
        if problems:
            raise RuntimeError(
                f"Timed out waiting for containers to become healthy: {'; '.join(problems)}"
            )
        return last_infos

    def _started_at_for(self, compose_project: str) -> Optional[datetime]:
        info = self._registry.get(compose_project) or {}
        raw = info.get('started_at')
        if not raw:
            for c in self._project_containers(compose_project):
                if c.get('started_at'):
                    raw = c['started_at']
                    break
        if not raw:
            return None
        try:
            return datetime.fromisoformat(raw)
        except Exception:
            return None

    async def get_status(self, environment_id: str) -> Dict[str, Any]:
        """Live status of an environment; auto-stops it when the time limit hits."""
        try:
            if not self._docker_available():
                return {
                    "environment_id": environment_id,
                    "status": "error",
                    "error": "Docker daemon is not reachable",
                    "containers": [],
                }

            started_at = self._started_at_for(environment_id)
            if started_at is not None:
                elapsed = (datetime.now(timezone.utc) - started_at).total_seconds()
                if elapsed > self.time_limit:
                    await self.stop_environment(environment_id)
                    return {
                        "environment_id": environment_id,
                        "status": "stopped",
                        "reason": "time_limit_exceeded",
                        "containers": [],
                    }

            containers = self._project_containers(environment_id)

            running = [c for c in containers if c['state'] == 'running']
            if not containers:
                status = "stopped"
            elif any(c['state'] in ('exited', 'dead') for c in containers):
                status = "failed"
                failed = next(c for c in containers if c['state'] in ('exited', 'dead'))
                logs = self._tail_logs(failed['id'])
                reason = f"Container for service '{failed['service'] or failed['name']}' is {failed['state']}. Logs: {logs}"
            elif any(c.get('health') == 'unhealthy' for c in containers):
                status = "failed"
                unhealthy = next(c for c in containers if c.get('health') == 'unhealthy')
                logs = self._tail_logs(unhealthy['id'])
                reason = f"Container for service '{unhealthy['service'] or unhealthy['name']}' is unhealthy. Logs: {logs}"
            elif len(running) == len(containers):
                status = "running"
            elif running:
                status = "degraded"
            else:
                status = "stopped"

            result = {
                "environment_id": environment_id,
                "status": status,
                "containers": containers,
            }
            if status == "failed":
                result["reason"] = reason
                result["error"] = reason
            return result

        except Exception as e:
            return {
                "environment_id": environment_id,
                "status": "error",
                "error": str(e),
                "containers": [],
            }

    async def stop_environment(self, environment_id: str) -> Dict[str, Any]:
        """
        Stop and remove only the containers/networks/volumes that belong to
        this compose project (identified by Docker labels).
        """
        errors: List[str] = []

        for info in self._project_containers(environment_id):
            cid = info['id']
            for args in (['stop', '-t', '15', cid], ['rm', '-f', '-v', cid]):
                try:
                    result = self._run_docker(args, timeout=60)
                    if result.returncode != 0:
                        errors.append(f"{' '.join(args[:1])} {info['name']}: {(result.stderr or '').strip()[:200]}")
                except Exception as e:
                    errors.append(f"{' '.join(args[:1])} {info['name']}: {e}")

        # Remove project networks and volumes created by compose.
        for resource, rm_args in (('network', ['network', 'rm']), ('volume', ['volume', 'rm'])):
            try:
                ls = self._run_docker(
                    [resource, 'ls', '-q', '--filter', f'label=com.docker.compose.project={environment_id}'],
                    timeout=30,
                )
                for item_id in [l.strip() for l in ls.stdout.splitlines() if l.strip()]:
                    try:
                        result = self._run_docker(rm_args + [item_id], timeout=30)
                        if result.returncode != 0:
                            errors.append(f"{resource} rm {item_id}: {(result.stderr or '').strip()[:200]}")
                    except Exception as e:
                        errors.append(f"{resource} rm {item_id}: {e}")
            except Exception as e:
                errors.append(f"list {resource}s: {e}")

        self._detach_monitoring_network(environment_id)
        self._unregister(environment_id)

        if errors:
            raise RuntimeError("Partial cleanup: " + "; ".join(errors))
        return {"environment_id": environment_id, "status": "stopped"}

    async def get_logs(self, environment_id: str, service_name: Optional[str] = None) -> Dict[str, Any]:
        """Get logs from an environment's containers."""
        try:
            logs: Dict[str, str] = {}
            for info in self._project_containers(environment_id):
                svc = info.get('service') or info['name']
                if service_name and svc != service_name:
                    continue
                result = self._run_docker(['logs', '--tail', '200', '--timestamps', info['id']], timeout=30)
                out = (result.stdout or '') + (result.stderr or '')
                logs[svc] = out if out.strip() else '(no logs)'

            return {"environment_id": environment_id, "logs": logs}

        except Exception as e:
            raise RuntimeError(f"Failed to get logs: {str(e)}")

    # ------------------------------------------------------------------
    # Monitoring network attachment
    # ------------------------------------------------------------------

    @property
    def _engine_container(self) -> str:
        return os.getenv('RESEARCH_ENGINE_CONTAINER', 'skeptical-control-research-engine')

    def _attach_monitoring_network(self, compose_project: str) -> bool:
        """Connect the research-engine container to the project's isolated
        network so it can probe services by compose DNS name."""
        network = f'{compose_project}-isolated'
        try:
            result = self._run_docker(
                ['network', 'connect', network, self._engine_container], timeout=20)
            # Already connected is fine.
            return result.returncode == 0 or 'already exists' in (result.stderr or '')
        except Exception:
            return False

    def _detach_monitoring_network(self, compose_project: str) -> None:
        network = f'{compose_project}-isolated'
        try:
            self._run_docker(
                ['network', 'disconnect', '-f', network, self._engine_container], timeout=20)
        except Exception:
            pass

    def _cleanup_compose_project(self, compose_project: str) -> None:
        """Best-effort removal of a partially-created environment."""
        self._detach_monitoring_network(compose_project)
        try:
            for info in self._project_containers(compose_project):
                for args in (['stop', '-t', '15', info['id']], ['rm', '-f', '-v', info['id']]):
                    try:
                        self._run_docker(args, timeout=30)
                    except Exception:
                        pass

            for resource, rm_args in (('network', ['network', 'rm']), ('volume', ['volume', 'rm'])):
                ls = self._run_docker(
                    [resource, 'ls', '-q', '--filter', f'label=com.docker.compose.project={compose_project}'],
                    timeout=30,
                )
                if ls.returncode == 0:
                    for item_id in [line.strip() for line in ls.stdout.splitlines() if line.strip()]:
                        try:
                            self._run_docker(rm_args + [item_id], timeout=30)
                        except Exception:
                            pass
            self._unregister(compose_project)
        except Exception:
            pass
