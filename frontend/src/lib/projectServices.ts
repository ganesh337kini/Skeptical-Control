import api from './api';

export interface ProjectService {
  name: string;
  service_type: string;
  image?: string | null;
  has_build?: boolean;
  port?: number | null;
  ports?: { published?: string | null; target?: string | null }[];
  declared_dependencies?: string[];
  healthcheck_declared?: boolean;
  running?: boolean;
  undeclared?: boolean;
  container?: {
    id: string;
    name: string;
    status: string;
    health?: string | null;
    has_healthcheck?: boolean;
    started_at?: string | null;
  } | null;
  stats?: { cpu_percent?: string; memory?: string };
}

export interface ProjectDependency {
  from: string;
  to: string;
  type: 'depends_on' | 'env_reference' | string;
}

export interface ProjectInventory {
  project_id: string;
  environment: { compose_project?: string | null; running: boolean };
  service_count: number;
  services: ProjectService[];
  dependencies: ProjectDependency[];
  dependency_note?: string;
}

export interface TelemetrySample {
  service: string;
  service_type?: string;
  timestamp: string;
  latency_ms: number;
  status_code?: number | null;
  success: boolean;
  error?: string | null;
}

export interface TelemetrySummary {
  window_seconds: number;
  total_requests: number;
  request_rate_rps: number;
  error_rate: number;
  avg_latency_ms?: number | null;
  p95_latency_ms?: number | null;
  p99_latency_ms?: number | null;
  availability?: number | null;
  by_service: Record<string, {
    requests: number; errors: number; error_rate: number;
    avg_latency_ms?: number | null; p95_latency_ms?: number | null; p99_latency_ms?: number | null;
    availability?: number | null;
  }>;
}

export interface WorkloadServiceStats {
  samples: number;
  avg_total_ms: number;
  p95_total_ms?: number | null;
  avg_own_ms: number;
  p95_own_ms?: number | null;
  p99_own_ms?: number | null;
}

export interface WorkloadSummary {
  target_service: string;
  path: string;
  requests: number;
  errors: number;
  error_rate: number;
  e2e_avg_ms?: number | null;
  p95_e2e_ms?: number | null;
  latency_note: string;
  by_service: Record<string, WorkloadServiceStats>;
  trace_coverage: string;
}

export interface TelemetryResult {
  project_id: string;
  collected_at: string;
  duration_seconds: number;
  sample_count: number;
  targets: { service: string; url: string }[];
  summary: TelemetrySummary;
  workload?: WorkloadSummary | null;
  series: TelemetrySample[];
}

export interface WorkloadConfig {
  service: string;
  path: string;
  rate?: number;
}

export interface ProjectFault {
  id: string;
  target_service: string;
  container_name?: string;
  fault_type: string;
  mechanism: string;
  applied_mechanism?: string;
  intensity: number;
  duration_seconds: number;
  status: string;
  start_time: string;
  end_time?: number | string;
  cleaned_at?: string;
  cleanup_error?: string;
}

export interface Project {
  id: string;
  name: string;
  status?: string;
}

async function researchGet<T>(path: string): Promise<T> {
  const response = await api.get(`/api/research${path}`);
  return response.data as T;
}

async function researchSend<T>(method: 'get' | 'post', path: string, body?: unknown): Promise<T> {
  const response = await api.request({ url: `/api/research${path}`, method, data: body });
  return response.data as T;
}

export function fetchProjects(): Promise<{ projects: Project[] }> {
  return api.get('/api/projects').then(r => r.data);
}

export function fetchInventory(projectId: string): Promise<ProjectInventory> {
  return researchGet(`/projects/${projectId}/services`);
}

export function collectTelemetry(
  projectId: string,
  durationSeconds = 20,
  workload?: WorkloadConfig | null
): Promise<TelemetryResult> {
  const params = new URLSearchParams({ duration: String(durationSeconds) });
  if (workload?.service && workload?.path) {
    params.set('workload_service', workload.service);
    params.set('workload_path', workload.path);
    params.set('workload_rate', String(workload.rate ?? 1));
  }
  return researchGet(`/projects/${projectId}/telemetry?${params.toString()}`);
}

export function injectFault(
  projectId: string,
  fault: { target_service: string; fault_type: string; intensity: number; duration_seconds: number }
): Promise<ProjectFault> {
  return researchSend('post', `/projects/${projectId}/faults`, fault);
}

export function cleanupFault(projectId: string, faultId: string): Promise<ProjectFault> {
  return researchSend('post', `/projects/${projectId}/faults/${faultId}/cleanup`);
}

export function listFaults(projectId: string): Promise<{ faults: ProjectFault[] }> {
  return researchGet(`/projects/${projectId}/faults`);
}
