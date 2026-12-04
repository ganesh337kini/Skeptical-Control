import { useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Activity, AlertTriangle, Gauge, HeartPulse, RotateCcw, Zap } from 'lucide-react';
import { Area, AreaChart, CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import api from '../lib/api';
import {
  fetchProjects, fetchInventory, collectTelemetry, injectFault, cleanupFault, listFaults,
  type Project, type ProjectInventory, type TelemetryResult, type ProjectFault,
} from '../lib/projectServices';

async function research(path: string, method: 'get' | 'post' = 'get', body?: unknown) {
  const response = await api.request({ url: `/api/research${path}`, method, data: body });
  return response.data;
}

function PageHeader({ title, subtitle }: { title: string; subtitle: string }) {
  return <div className="mb-6"><h1 className="text-2xl font-bold text-text dark:text-text-darkPrimary">{title}</h1><p className="mt-1 text-sm text-text-darkTertiary dark:text-text-darkSecondary">{subtitle}</p></div>;
}

function ProjectPicker({ projects, value, onChange }: { projects: Project[]; value: string; onChange: (id: string) => void }) {
  if (!projects.length) return <div className="text-sm text-text-darkSecondary">No projects uploaded yet.</div>;
  return (
    <label className="block text-sm mb-4">
      <span className="text-text-darkSecondary">Project</span>
      <select
        className="mt-1 w-full max-w-md p-2 border border-border dark:border-border-dark rounded bg-surface dark:bg-surface-dark text-text dark:text-text-darkPrimary"
        value={value}
        onChange={e => onChange(e.target.value)}
      >
        {projects.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
      </select>
    </label>
  );
}

function useProjectSelection() {
  const { data: projectsData } = useQuery({ queryKey: ['projects'], queryFn: fetchProjects });
  const projects = projectsData?.projects || [];
  const [selected, setSelected] = useState<string>('');
  const projectId = selected || projects[0]?.id || '';
  return { projects, projectId, setProjectId: setSelected };
}

function useInventory(projectId: string) {
  return useQuery({
    queryKey: ['project-inventory', projectId],
    queryFn: () => fetchInventory(projectId),
    enabled: !!projectId,
    refetchInterval: 10000,
  });
}

function EnvNotice({ inventory, isLoading }: { inventory?: ProjectInventory; isLoading: boolean }) {
  if (isLoading) return <div className="text-sm text-text-darkSecondary">Loading service inventory…</div>;
  if (!inventory) return <div className="text-sm text-red-500">Could not load service inventory.</div>;
  if (!inventory.environment.running) {
    return (
      <div className="mb-4 p-3 rounded-lg border border-yellow-500/30 bg-yellow-500/10 text-sm text-yellow-600 dark:text-yellow-400">
        No running environment for this project. Start it from the project page to collect live telemetry.
      </div>
    );
  }
  return null;
}

// ---------------------------------------------------------------------------
// Live Monitoring
// ---------------------------------------------------------------------------

export function LiveMonitoringPage() {
  const { projects, projectId, setProjectId } = useProjectSelection();
  const { data: inventory, isLoading } = useInventory(projectId);
  const [telemetry, setTelemetry] = useState<TelemetryResult | null>(null);
  const [collecting, setCollecting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [duration, setDuration] = useState(20);
  const [wlEnabled, setWlEnabled] = useState(false);
  const [wlService, setWlService] = useState('');
  const [wlPath, setWlPath] = useState('/process?depth=0');
  const [wlRate, setWlRate] = useState(1);

  const runningSvcs = useMemo(() => (inventory?.services || []).filter(s => s.running), [inventory]);
  useEffect(() => {
    if (!wlService && runningSvcs.length) {
      const entry = runningSvcs.find(s => s.service_type === 'proxy') || runningSvcs[0];
      setWlService(entry.name);
    }
  }, [runningSvcs, wlService]);

  async function runCollect() {
    if (!projectId) return;
    setCollecting(true); setError(null);
    try {
      setTelemetry(await collectTelemetry(projectId, duration,
        wlEnabled && wlService && wlPath ? { service: wlService, path: wlPath, rate: wlRate } : null));
    } catch (e: any) {
      setError(e?.response?.data?.detail || e?.message || 'Telemetry collection failed');
      setTelemetry(null);
    } finally {
      setCollecting(false);
    }
  }

  // Chart series: bucket samples into ~2s windows of avg latency / error rate / rps.
  const chartData = useMemo(() => {
    if (!telemetry?.series?.length) return [];
    const buckets = new Map<number, { lat: number[]; err: number; n: number }>();
    for (const s of telemetry.series) {
      const t = Math.floor(new Date(s.timestamp).getTime() / 2000) * 2;
      const b = buckets.get(t) || { lat: [], err: 0, n: 0 };
      b.n += 1;
      if (s.success) b.lat.push(s.latency_ms); else b.err += 1;
      buckets.set(t, b);
    }
    return [...buckets.entries()].sort((a, b) => a[0] - b[0]).map(([t, b]) => ({
      t: new Date(t * 1000).toLocaleTimeString(),
      avg_latency: b.lat.length ? b.lat.reduce((a, c) => a + c, 0) / b.lat.length : 0,
      error_rate: b.n ? (b.err / b.n) * 100 : 0,
      rps: b.n / 2,
    }));
  }, [telemetry]);

  const summary = telemetry?.summary;

  return <div className="p-8">
    <PageHeader title="Live Monitoring" subtitle="Real HTTP probe telemetry from the running uploaded project" />
    <ProjectPicker projects={projects} value={projectId} onChange={setProjectId} />
    <EnvNotice inventory={inventory} isLoading={isLoading} />

    {inventory?.environment.running && (
      <div className="flex items-end gap-3 mb-6">
        <label className="text-sm">
          <span className="text-text-darkSecondary">Probe duration (s)</span>
          <input type="number" min={5} max={60} value={duration}
            onChange={e => setDuration(Number(e.target.value))}
            className="mt-1 w-24 p-2 border border-border dark:border-border-dark rounded bg-surface dark:bg-surface-dark" />
        </label>
        <button onClick={runCollect} disabled={collecting}
          className="flex items-center gap-2 px-4 py-2 rounded bg-accent-primary text-white disabled:opacity-50">
          <Activity className="w-4 h-4" />{collecting ? 'Collecting…' : 'Collect telemetry'}
        </button>
        {telemetry && <span className="text-xs text-text-darkTertiary">{telemetry.sample_count} probes · {telemetry.collected_at}</span>}
      </div>
    )}
    {inventory?.environment.running && (
      <div className="mb-6 p-4 rounded-xl border border-border dark:border-border-dark">
        <label className="flex items-center gap-2 text-sm mb-3">
          <input type="checkbox" checked={wlEnabled} onChange={e => setWlEnabled(e.target.checked)} />
          Workload probe (bounded requests to a real endpoint; enables per-service processing-time attribution)
        </label>
        {wlEnabled && (
          <div className="flex flex-wrap items-end gap-3">
            <label className="text-sm">Target
              <select className="mt-1 block p-2 border border-border dark:border-border-dark rounded bg-surface dark:bg-surface-dark"
                value={wlService} onChange={e => setWlService(e.target.value)}>
                {runningSvcs.map(s => <option key={s.name} value={s.name}>{s.name}</option>)}
              </select>
            </label>
            <label className="text-sm">Path
              <input className="mt-1 block w-56 p-2 border border-border dark:border-border-dark rounded bg-surface dark:bg-surface-dark"
                value={wlPath} onChange={e => setWlPath(e.target.value)} />
            </label>
            <label className="text-sm">Rate (req/s, max 5)
              <input type="number" min={0.1} max={5} step={0.1} className="mt-1 block w-20 p-2 border border-border dark:border-border-dark rounded bg-surface dark:bg-surface-dark"
                value={wlRate} onChange={e => setWlRate(Number(e.target.value))} />
            </label>
            <span className="text-xs text-text-darkTertiary">GET only · safe read paths · tree responses yield derived own-time per service</span>
          </div>
        )}
      </div>
    )}
    {error && <div className="mb-4 p-3 rounded-lg border border-red-500/30 bg-red-500/10 text-sm text-red-500">{error}</div>}

    {summary && (
      <>
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-4 mb-6">
          {[
            ['Request rate', `${summary.request_rate_rps} req/s`, Activity],
            ['Error rate', `${(summary.error_rate * 100).toFixed(1)}%`, AlertTriangle],
            ['Average latency', `${summary.avg_latency_ms ?? 'n/a'} ms`, Gauge],
            ['Availability', summary.availability != null ? `${(summary.availability * 100).toFixed(1)}%` : 'not captured', HeartPulse],
          ].map(([label, value, Icon]: any) => (
            <div key={label} className="p-4 rounded-xl border border-border dark:border-border-dark bg-surface dark:bg-surface-dark">
              <Icon className="w-5 h-5 text-accent-primary mb-2" />
              <div className="text-xs text-text-darkTertiary">{label}</div>
              <div className="text-xl font-bold text-text dark:text-text-darkPrimary">{value}</div>
            </div>
          ))}
        </div>
        <div className="grid lg:grid-cols-2 gap-4 mb-6">
          <div className="h-72 p-4 rounded-xl border border-border dark:border-border-dark">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={chartData}><CartesianGrid strokeDasharray="3 3" /><XAxis dataKey="t" /><YAxis /><Tooltip />
                <Area type="monotone" dataKey="avg_latency" stroke="#8b5cf6" fill="#8b5cf6" fillOpacity={0.25} name="avg latency ms" />
              </AreaChart>
            </ResponsiveContainer>
          </div>
          <div className="h-72 p-4 rounded-xl border border-border dark:border-border-dark">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={chartData}><CartesianGrid strokeDasharray="3 3" /><XAxis dataKey="t" /><YAxis /><Tooltip />
                <Line type="monotone" dataKey="rps" stroke="#22c55e" name="req/s" />
                <Line type="monotone" dataKey="error_rate" stroke="#ef4444" name="error %" />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </div>
        {telemetry.workload && (
          <div className="mb-6 p-4 rounded-xl border border-border dark:border-border-dark">
            <h3 className="font-semibold text-sm mb-1">Workload: {telemetry.workload.target_service} {telemetry.workload.path}</h3>
            <div className="text-xs text-text-darkTertiary mb-2">
              {telemetry.workload.requests} requests · {telemetry.workload.errors} errors ({(telemetry.workload.error_rate * 100).toFixed(1)}%) · e2e avg {telemetry.workload.e2e_avg_ms ?? '—'} ms · p95 e2e {telemetry.workload.p95_e2e_ms ?? '—'} ms · {telemetry.workload.trace_coverage}
            </div>
            <div className="text-[11px] text-text-darkTertiary">{telemetry.workload.latency_note}</div>
            <div className="overflow-x-auto mt-2">
              <table className="w-full text-xs">
                <thead><tr className="text-text-darkSecondary text-left">
                  <th className="py-1">Service</th><th className="text-right">Samples</th><th className="text-right">Avg own ms</th><th className="text-right">p95 own ms</th><th className="text-right">p95 total ms</th>
                </tr></thead>
                <tbody>
                  {Object.entries(telemetry.workload.by_service).map(([n, s]: [string, any]) => (
                    <tr key={n} className="border-t border-border dark:border-border-dark">
                      <td className="py-1">{n}</td><td className="text-right">{s.samples}</td>
                      <td className="text-right">{s.avg_own_ms}</td><td className="text-right">{s.p95_own_ms ?? '—'}</td><td className="text-right">{s.p95_total_ms ?? '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
        <div className="overflow-x-auto rounded-xl border border-border dark:border-border-dark">
          <table className="w-full text-sm">
            <thead className="bg-surface dark:bg-surface-dark text-text-darkSecondary">
              <tr><th className="text-left p-3">Service</th><th className="text-right p-3">Requests</th><th className="text-right p-3">Errors</th><th className="text-right p-3">Error %</th><th className="text-right p-3">App err %</th><th className="text-right p-3">Avg ms</th><th className="text-right p-3">p95 ms</th><th className="text-right p-3">Own p95 ms</th><th className="text-right p-3">Availability</th></tr>
            </thead>
            <tbody>
              {Object.entries(summary.by_service).map(([name, s]: [string, any]) => (
                <tr key={name} className="border-t border-border dark:border-border-dark">
                  <td className="p-3 font-medium">{name}</td>
                  <td className="p-3 text-right">{s.requests}</td>
                  <td className="p-3 text-right">{s.errors}</td>
                  <td className="p-3 text-right">{(s.error_rate * 100).toFixed(1)}%</td>
                  <td className="p-3 text-right">{s.app?.app_error_rate != null ? `${(s.app.app_error_rate * 100).toFixed(1)}%` : '—'}</td>
                  <td className="p-3 text-right">{s.avg_latency_ms ?? '—'}</td>
                  <td className="p-3 text-right">{s.p95_latency_ms ?? '—'}</td>
                  <td className="p-3 text-right">{telemetry.workload?.by_service?.[name]?.p95_own_ms ?? '—'}</td>
                  <td className="p-3 text-right">{s.availability != null ? `${(s.availability * 100).toFixed(1)}%` : '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </>
    )}
    {!telemetry && !collecting && !error && (
      <div className="text-sm text-text-darkSecondary">No telemetry collected yet. Run a probe to measure real request latency, errors and availability per service.</div>
    )}
  </div>;
}

// ---------------------------------------------------------------------------
// Fault Injection
// ---------------------------------------------------------------------------

const FAULT_TYPES = [
  { value: 'latency', label: 'Network latency (CPU-throttled approximation)' },
  { value: 'timeout', label: 'Service timeout (container pause)' },
  { value: 'reset_peer', label: 'Connection interruption (network disconnect)' },
  { value: 'bandwidth', label: 'Bandwidth pressure (hard CPU throttle)' },
];

export function FaultInjectionPage() {
  const { projects, projectId, setProjectId } = useProjectSelection();
  const { data: inventory, isLoading } = useInventory(projectId);
  const [target, setTarget] = useState('');
  const [type, setType] = useState('latency');
  const [intensity, setIntensity] = useState(500);
  const [duration, setDuration] = useState(60);
  const [faults, setFaults] = useState<ProjectFault[]>([]);
  const [symptoms, setSymptoms] = useState<TelemetryResult | null>(null);
  const [probingSymptoms, setProbingSymptoms] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);

  const runningServices = useMemo(
    () => (inventory?.services || []).filter(s => s.running),
    [inventory]
  );

  useEffect(() => {
    if (!target && runningServices.length) setTarget(runningServices[0].name);
  }, [runningServices, target]);

  useEffect(() => {
    if (!projectId) return;
    let cancelled = false;
    const poll = () => listFaults(projectId)
      .then(d => { if (!cancelled) setFaults(d.faults || []); })
      .catch(() => {});
    poll();
    const t = setInterval(poll, 5000);
    return () => { cancelled = true; clearInterval(t); };
  }, [projectId]);

  async function probeSymptoms() {
    if (!projectId) return;
    setProbingSymptoms(true);
    try { setSymptoms(await collectTelemetry(projectId, 8)); }
    catch { setSymptoms(null); }
    finally { setProbingSymptoms(false); }
  }

  async function inject() {
    if (!projectId || !target) return;
    setBusy(true); setMessage(null);
    try {
      const f = await injectFault(projectId, {
        target_service: target, fault_type: type, intensity, duration_seconds: duration,
      });
      setMessage({ kind: 'ok', text: `Fault ${f.id} active on ${f.target_service} via ${f.mechanism}` });
      // Give the fault a moment to take effect, then show real symptoms.
      setTimeout(() => probeSymptoms(), 3000);
    } catch (e: any) {
      setMessage({ kind: 'err', text: e?.response?.data?.detail || e?.message || 'Fault injection failed' });
    } finally {
      setBusy(false);
    }
  }

  async function cleanup(faultId: string) {
    if (!projectId) return;
    setBusy(true); setMessage(null);
    try {
      await cleanupFault(projectId, faultId);
      setMessage({ kind: 'ok', text: `Fault ${faultId} cleaned up` });
      probeSymptoms();
    } catch (e: any) {
      setMessage({ kind: 'err', text: e?.response?.data?.detail || e?.message || 'Cleanup failed' });
    } finally {
      setBusy(false);
    }
  }

  return <div className="p-8">
    <PageHeader title="Fault Injection" subtitle="Bounded, reversible faults applied to the selected uploaded service via Docker" />
    <ProjectPicker projects={projects} value={projectId} onChange={setProjectId} />
    <EnvNotice inventory={inventory} isLoading={isLoading} />

    {inventory?.environment.running && (
      <div className="grid md:grid-cols-2 gap-6">
        <div className="space-y-4 p-5 border border-border dark:border-border-dark rounded-xl">
          <label className="block text-sm">Target service
            <select className="mt-1 w-full p-2 border border-border dark:border-border-dark rounded bg-surface dark:bg-surface-dark"
              value={target} onChange={e => setTarget(e.target.value)}>
              {runningServices.map(s => <option key={s.name} value={s.name}>{s.name} ({s.service_type})</option>)}
            </select>
          </label>
          <label className="block text-sm">Fault type
            <select className="mt-1 w-full p-2 border border-border dark:border-border-dark rounded bg-surface dark:bg-surface-dark"
              value={type} onChange={e => setType(e.target.value)}>
              {FAULT_TYPES.map(f => <option key={f.value} value={f.value}>{f.label}</option>)}
            </select>
          </label>
          <label className="block text-sm">Intensity (ms / throttle)<input type="number" className="mt-1 w-full p-2 border border-border dark:border-border-dark rounded bg-surface dark:bg-surface-dark" value={intensity} onChange={e => setIntensity(Number(e.target.value))}/></label>
          <label className="block text-sm">Duration (seconds)<input type="number" className="mt-1 w-full p-2 border border-border dark:border-border-dark rounded bg-surface dark:bg-surface-dark" value={duration} onChange={e => setDuration(Number(e.target.value))}/></label>
          <button onClick={inject} disabled={busy || !target}
            className="flex items-center gap-2 px-4 py-2 rounded bg-accent-primary text-white disabled:opacity-50">
            <Zap className="w-4 h-4" />{busy ? 'Working…' : 'Inject controlled fault'}
          </button>
          {message && <div className={`text-sm ${message.kind === 'ok' ? 'text-green-600' : 'text-red-500'}`}>{message.text}</div>}
        </div>
        <div className="p-5 border border-border dark:border-border-dark rounded-xl">
          <h2 className="font-semibold mb-3">Fault records (ground truth)</h2>
          {faults.length === 0 && <div className="text-sm text-text-darkSecondary">No faults recorded for this project.</div>}
          <div className="space-y-3">
            {faults.map(f => (
              <div key={f.id} className="p-3 rounded border border-border dark:border-border-dark text-sm">
                <div className="flex justify-between">
                  <span className="font-medium">{f.target_service} / {f.fault_type}</span>
                  <span className={f.status === 'active' ? 'text-yellow-600' : f.status === 'cleaned' ? 'text-green-600' : 'text-red-500'}>{f.status}</span>
                </div>
                <div className="text-xs text-text-darkTertiary mt-1">{f.mechanism} · intensity {f.intensity} · {f.duration_seconds}s</div>
                <div className="text-xs text-text-darkTertiary">start {new Date(f.start_time).toLocaleTimeString()}{f.cleaned_at ? ` · cleaned ${new Date(f.cleaned_at).toLocaleTimeString()}` : ''}</div>
                {f.status === 'active' && (
                  <button onClick={() => cleanup(f.id)} disabled={busy}
                    className="mt-2 flex items-center gap-2 px-3 py-1.5 text-xs border border-border dark:border-border-dark rounded">
                    <RotateCcw className="w-3 h-3" />Clean up now
                  </button>
                )}
              </div>
            ))}
          </div>
        </div>
      </div>
    )}

    {inventory?.environment.running && (
      <div className="mt-6 p-5 border border-border dark:border-border-dark rounded-xl">
        <div className="flex items-center justify-between mb-3">
          <h2 className="font-semibold">Observed symptoms</h2>
          <button onClick={probeSymptoms} disabled={probingSymptoms}
            className="px-3 py-1.5 text-sm border border-border dark:border-border-dark rounded disabled:opacity-50">
            {probingSymptoms ? 'Probing…' : 'Probe now (8s)'}
          </button>
        </div>
        {!symptoms ? (
          <div className="text-sm text-text-darkSecondary">
            {probingSymptoms ? 'Collecting real probe metrics…' : 'No probe data yet — inject a fault or probe to see per-service errors, availability and latency.'}
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead><tr className="text-text-darkSecondary text-left">
                <th className="py-1">Service</th><th className="text-right">Requests</th><th className="text-right">Errors</th><th className="text-right">Error %</th><th className="text-right">p95 ms</th><th className="text-right">Availability</th>
              </tr></thead>
              <tbody>
                {Object.entries(symptoms.summary.by_service)
                  .filter(([, s]: [string, any]) => s.errors > 0 || (s.availability != null && s.availability < 1) || (s.p95_latency_ms ?? 0) > 500)
                  .map(([name, s]: [string, any]) => (
                    <tr key={name} className="border-t border-border dark:border-border-dark">
                      <td className="py-1 font-medium">{name}</td>
                      <td className="text-right">{s.requests}</td>
                      <td className="text-right text-red-600">{s.errors}</td>
                      <td className="text-right text-red-600">{(s.error_rate * 100).toFixed(1)}%</td>
                      <td className="text-right">{s.p95_latency_ms ?? '—'}</td>
                      <td className="text-right">{s.availability != null ? `${(s.availability * 100).toFixed(1)}%` : '—'}</td>
                    </tr>
                  ))}
              </tbody>
            </table>
            {Object.values(symptoms.summary.by_service).every((s: any) => s.errors === 0 && (s.availability == null || s.availability >= 1) && (s.p95_latency_ms ?? 0) <= 500) && (
              <div className="text-sm text-green-600 mt-2">No symptomatic services detected in the last probe window.</div>
            )}
          </div>
        )}
      </div>
    )}
  </div>;
}

// ---------------------------------------------------------------------------
// RCA Analysis
// ---------------------------------------------------------------------------

export function RCAAnalysisPage() {
  const { projects, projectId, setProjectId } = useProjectSelection();
  const { data: inventory, isLoading } = useInventory(projectId);
  const [telemetry, setTelemetry] = useState<TelemetryResult | null>(null);
  const [baseline, setBaseline] = useState<TelemetryResult | null>(null);
  const [result, setResult] = useState<any>(null);
  const [, setExperimentId] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [wlEnabled, setWlEnabled] = useState(false);
  const [wlService, setWlService] = useState('');
  const [wlPath, setWlPath] = useState('/process?depth=0');
  const [wlRate, setWlRate] = useState(1);

  const runningSvcs = useMemo(() => (inventory?.services || []).filter(s => s.running), [inventory]);
  useEffect(() => {
    if (!wlService && runningSvcs.length) {
      const entry = runningSvcs.find(s => s.service_type === 'proxy') || runningSvcs[0];
      setWlService(entry.name);
    }
  }, [runningSvcs, wlService]);

  async function recordBaseline() {
    if (!projectId) return;
    setBusy(true); setError(null);
    try {
      setBaseline(await collectTelemetry(projectId, 10));
      setResult(null);
    } catch (e: any) {
      setError(e?.response?.data?.detail || e?.message || 'Baseline collection failed');
    } finally {
      setBusy(false);
    }
  }

  async function run() {
    if (!projectId) return;
    setBusy(true); setError(null); setResult(null);
    try {
      // Collect fresh telemetry, then analyze only observed metrics — the
      // RCA engine never sees fault ground truth. Resource stats come from
      // docker stats via the inventory; a recorded baseline (if any) is
      // sent as comparative evidence.
      const tel = await collectTelemetry(projectId, 10,
        wlEnabled && wlService && wlPath ? { service: wlService, path: wlPath, rate: wlRate } : null);
      setTelemetry(tel);
      const inv = await fetchInventory(projectId);
      const wlBySvc = tel.workload?.by_service || {};
      const byService: Record<string, any> = {};
      for (const [name, s] of Object.entries(tel.summary.by_service)) {
        const entry: any = {
          error_rate: s.error_rate,
          p95_latency_ms: s.p95_latency_ms ?? 0,
          availability: s.availability ?? 1,
          dependency_failures: s.errors,
        };
        const w = wlBySvc[name] as any;
        if (w?.p95_own_ms != null) entry.processing_p95_ms = w.p95_own_ms;
        if (w?.avg_own_ms != null) entry.processing_avg_ms = w.avg_own_ms;
        const app = (s as any).app;
        if (app?.app_error_rate != null) entry.app_error_rate = app.app_error_rate;
        if (app?.requests_per_s != null) entry.app_requests_per_s = app.requests_per_s;
        if (app?.dependency_calls_per_s != null) entry.dependency_calls_per_s = app.dependency_calls_per_s;
        byService[name] = entry;
      }
      const resources: Record<string, any> = {};
      for (const s of inv.services) {
        if (s.stats) resources[s.name] = { cpu_percent: s.stats.cpu_percent, memory: s.stats.memory };
      }
      const metrics: any = { by_service: byService };
      if (baseline?.summary?.by_service) {
        metrics.baseline = { by_service: baseline.summary.by_service };
      }
      if (Object.keys(resources).length) metrics.resources = { by_service: resources };
      const services = inv.services.map(s => ({ name: s.name }));
      const dependencies = inv.dependencies
        .filter(d => d.type === 'depends_on')
        .map(d => ({ from: d.from, to: d.to }));

      const exp = await research('/experiments', 'post', {
        project_id: projectId,
        name: `RCA ${inv.services.length} services ${new Date().toISOString()}`,
      });
      setExperimentId(exp.id);
      const out = await research(`/experiments/${exp.id}/rca`, 'post', {
        metrics,
        services,
        dependencies,
        logs: [],
        traces: [],
      });
      setResult(out.rca);
    } catch (e: any) {
      setError(e?.response?.data?.detail || e?.message || 'RCA run failed');
    } finally {
      setBusy(false);
    }
  }

  return <div className="p-8">
    <PageHeader title="RCA Analysis" subtitle="Explainable hypotheses ranked over the project's discovered services" />
    <ProjectPicker projects={projects} value={projectId} onChange={setProjectId} />
    <EnvNotice inventory={inventory} isLoading={isLoading} />
    {inventory?.environment.running && (
      <div className="flex flex-wrap items-center gap-3 mb-4">
        <button onClick={run} disabled={busy}
          className="px-4 py-2 rounded bg-accent-primary text-white disabled:opacity-50">
          {busy ? 'Collecting telemetry & analyzing…' : 'Collect telemetry & run RCA'}
        </button>
        <button onClick={recordBaseline} disabled={busy}
          className="px-4 py-2 rounded border border-border dark:border-border-dark disabled:opacity-50">
          {baseline ? `Baseline recorded (${baseline.collected_at.slice(11, 19)}Z) — re-record` : 'Record healthy baseline first'}
        </button>
        {baseline && <button onClick={() => setBaseline(null)} className="text-xs text-text-darkSecondary underline">clear</button>}
      </div>
    )}
    {inventory?.environment.running && (
      <div className="mb-4 p-3 rounded-xl border border-border dark:border-border-dark">
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={wlEnabled} onChange={e => setWlEnabled(e.target.checked)} />
          Include workload probe (per-service own processing time + app /metrics counters)
        </label>
        {wlEnabled && (
          <div className="flex flex-wrap items-end gap-3 mt-2">
            <select className="p-2 border border-border dark:border-border-dark rounded bg-surface dark:bg-surface-dark text-sm"
              value={wlService} onChange={e => setWlService(e.target.value)}>
              {runningSvcs.map(s => <option key={s.name} value={s.name}>{s.name}</option>)}
            </select>
            <input className="w-52 p-2 border border-border dark:border-border-dark rounded bg-surface dark:bg-surface-dark text-sm"
              value={wlPath} onChange={e => setWlPath(e.target.value)} />
            <input type="number" min={0.1} max={5} step={0.1} className="w-20 p-2 border border-border dark:border-border-dark rounded bg-surface dark:bg-surface-dark text-sm"
              value={wlRate} onChange={e => setWlRate(Number(e.target.value))} />
          </div>
        )}
      </div>
    )}
    {error && <div className="mb-4 p-3 rounded-lg border border-red-500/30 bg-red-500/10 text-sm text-red-500">{error}</div>}
    {telemetry && !result && !busy && (
      <div className="mb-4 text-sm text-text-darkSecondary">
        Telemetry: {telemetry.sample_count} probes over {telemetry.duration_seconds}s — {telemetry.summary.by_service ? Object.keys(telemetry.summary.by_service).length : 0} services.
      </div>
    )}
    {result && (
      <div className="space-y-3">
        <div className="p-3 rounded border text-sm">
          Method: {result.method}. <strong>{result.score_disclaimer}</strong>
          <div className="mt-1 text-xs text-text-darkTertiary">
            {result.anomaly_detected
              ? 'Anomalous symptoms observed in the measurement window.'
              : 'No anomalous symptoms crossed evidence thresholds in this window — zero scores mean "no evidence", not "proven innocent".'}
            {result.insufficient_evidence && ' Insufficient telemetry: no per-service metrics were collected.'}
            {result.baseline_used && ' Comparative baseline evidence included.'}
            {result.multiple_faults_suspected && ` Multiple independent faults suspected: ${(result.co_suspects || []).join(', ')}.`}
            {result.distributed_tracing_available === false && ' No distributed traces supplied — trace evidence unavailable.'}
          </div>
        </div>
        {result.suspects.map((s: any) => {
          const obs = s.observed || {};
          const fmt = (v: any, suffix = '') => (v === null || v === undefined ? '—' : `${v}${suffix}`);
          return (
            <div key={s.service} className="p-5 rounded-xl border">
              <div className="flex justify-between items-start">
                <div>
                  <h2 className="font-semibold">#{s.rank} {s.service}</h2>
                  <div className="text-xs mt-0.5">
                    <span className={s.telemetry_status === 'missing' ? 'text-red-500' : 'text-text-darkTertiary'}>
                      {s.telemetry_status === 'missing' ? 'Insufficient telemetry' : 'Telemetry observed'}
                    </span>
                  </div>
                </div>
                <span className="text-sm">Hypothesis weight {s.hypothesis_score} · uncertainty {s.uncertainty}</span>
              </div>
              <div className="grid grid-cols-2 md:grid-cols-4 gap-2 mt-3 text-xs">
                <div className="p-2 rounded bg-surface dark:bg-surface-dark"><div className="text-text-darkTertiary">Requests / errors</div><div>{fmt(obs.requests)} / {fmt(obs.errors)}</div></div>
                <div className="p-2 rounded bg-surface dark:bg-surface-dark"><div className="text-text-darkTertiary">Error rate</div><div>{obs.error_rate != null ? `${(obs.error_rate * 100).toFixed(1)}%` : '—'}</div></div>
                <div className="p-2 rounded bg-surface dark:bg-surface-dark"><div className="text-text-darkTertiary">p95 latency</div><div>{fmt(obs.p95_latency_ms, ' ms')}</div></div>
                <div className="p-2 rounded bg-surface dark:bg-surface-dark"><div className="text-text-darkTertiary">Availability</div><div>{obs.availability != null ? `${(obs.availability * 100).toFixed(1)}%` : '—'}</div></div>
                {obs.processing_p95_ms != null && (
                  <div className="p-2 rounded bg-surface dark:bg-surface-dark"><div className="text-text-darkTertiary">Own p95 (derived)</div><div>{obs.processing_p95_ms} ms</div></div>
                )}
                {obs.app_metrics?.app_error_rate != null && (
                  <div className="p-2 rounded bg-surface dark:bg-surface-dark"><div className="text-text-darkTertiary">App err (/metrics)</div><div>{(obs.app_metrics.app_error_rate * 100).toFixed(1)}%</div></div>
                )}
                {(obs.cpu_percent || obs.memory) && (
                  <div className="p-2 rounded bg-surface dark:bg-surface-dark col-span-2"><div className="text-text-darkTertiary">Resources (docker stats)</div><div>CPU {fmt(obs.cpu_percent)} · Mem {fmt(obs.memory)}</div></div>
                )}
              </div>
              {s.evidence?.length > 0 && (
                <ul className="mt-3 text-sm list-disc ml-5">{s.evidence.map((e: any, i: number) => (
                  <li key={i}>
                    <span className="text-[10px] uppercase text-text-darkTertiary mr-1">{e.category === 'direct_observation' ? 'observed' : e.category === 'missing_telemetry' ? 'missing' : e.category || 'evidence'}</span>
                    {e.observation}
                  </li>
                ))}</ul>
              )}
              {s.telemetry_status === 'missing' && (
                <div className="mt-2 text-xs text-text-darkTertiary">Insufficient telemetry — this service was not probed in the measurement window, so it can be neither confirmed nor excluded.</div>
              )}
              <div className="mt-2 text-xs text-text-darkTertiary">
                Declared dependents (compose depends_on, not observed impact): {s.impacted_services?.join(', ') || 'none'}
                {s.declared_dependencies?.length ? ` · depends on: ${s.declared_dependencies.join(', ')}` : ''}
                {s.supporting_traces?.length ? ` · Traces: ${s.supporting_traces.join(', ')}` : ''}
              </div>
            </div>
          );
        })}
      </div>
    )}
  </div>;
}

// ---------------------------------------------------------------------------
// Service Health
// ---------------------------------------------------------------------------

export function ServiceHealthPage() {
  const { projects, projectId, setProjectId } = useProjectSelection();
  const { data: inventory, isLoading } = useInventory(projectId);
  const { data: faultsData } = useQuery({
    queryKey: ['project-faults', projectId],
    queryFn: () => listFaults(projectId!),
    enabled: !!projectId,
    refetchInterval: 10000,
  });
  const activeFaults = useMemo(
    () => (faultsData?.faults || []).filter(f => f.status === 'active'),
    [faultsData]
  );
  const [telemetry, setTelemetry] = useState<TelemetryResult | null>(null);
  const [probing, setProbing] = useState(false);

  async function probeAvailability() {
    if (!projectId) return;
    setProbing(true);
    try { setTelemetry(await collectTelemetry(projectId, 6)); }
    catch { setTelemetry(null); }
    finally { setProbing(false); }
  }

  useEffect(() => { setTelemetry(null); }, [projectId]);

  // Auto-probe while the environment is running so availability/errors
  // reflect live symptoms (including injected faults) without manual refresh.
  useEffect(() => {
    if (!projectId || !inventory?.environment.running) return;
    probeAvailability();
    const t = setInterval(probeAvailability, 15000);
    return () => clearInterval(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, inventory?.environment.running]);

  const services = inventory?.services || [];

  return <div className="p-8">
    <PageHeader title="Service Health" subtitle="Live container state, health checks and resource usage for every discovered service" />
    <ProjectPicker projects={projects} value={projectId} onChange={setProjectId} />
    <EnvNotice inventory={inventory} isLoading={isLoading} />

    {inventory?.environment.running && (
      <button onClick={probeAvailability} disabled={probing}
        className="mb-4 px-3 py-1.5 text-sm border border-border dark:border-border-dark rounded disabled:opacity-50">
        {probing ? 'Probing…' : 'Probe availability (6s)'}
      </button>
    )}

    {services.length > 0 ? (
      <div className="grid md:grid-cols-2 xl:grid-cols-3 gap-4">
        {services.map(s => {
          const avail = telemetry?.summary.by_service?.[s.name]?.availability;
          const fault = activeFaults.find(f => f.target_service === s.name);
          // Status reflects real symptoms, not just the container health flag:
          // a CPU-throttled or paused container still reports "healthy".
          const status = !inventory?.environment.running ? 'Stopped'
            : !s.running ? 'Stopped'
            : s.container?.health === 'unhealthy' ? 'Unhealthy'
            : fault ? `Faulted (${fault.fault_type})`
            : avail === 0 ? 'Unreachable'
            : avail != null && avail < 1 ? 'Degraded'
            : s.container?.health === 'healthy' || (!s.container?.has_healthcheck && s.container?.status === 'running') ? 'Healthy'
            : 'Unknown';
          const statusColor = status === 'Healthy' ? 'text-green-600'
            : status.startsWith('Faulted') ? 'text-orange-600'
            : status === 'Unhealthy' || status === 'Unreachable' ? 'text-red-600'
            : status === 'Degraded' ? 'text-yellow-600'
            : 'text-text-darkSecondary';
          return (
            <div key={s.name} className="p-5 rounded-xl border border-border dark:border-border-dark bg-surface dark:bg-surface-dark">
              <div className="flex justify-between items-start">
                <div>
                  <h2 className="font-semibold">{s.name}</h2>
                  <div className="text-xs text-text-darkTertiary">{s.service_type}{s.port ? ` · :${s.port}` : ''}</div>
                </div>
                <span className={statusColor}>{status}</span>
              </div>
              <div className="grid grid-cols-2 mt-4 text-sm gap-2">
                <span className="text-text-darkSecondary">Container</span><span>{s.container?.status || '—'}</span>
                <span className="text-text-darkSecondary">Health check</span><span>{s.container?.health || (s.healthcheck_declared ? 'n/a' : 'none')}</span>
                <span className="text-text-darkSecondary">CPU</span><span>{s.stats?.cpu_percent || '—'}</span>
                <span className="text-text-darkSecondary">Memory</span><span>{s.stats?.memory || '—'}</span>
                <span className="text-text-darkSecondary">Availability</span>
                <span>{avail != null ? `${(avail * 100).toFixed(1)}%` : '—'}</span>
                {fault && (
                  <>
                    <span className="text-text-darkSecondary">Active fault</span>
                    <span className="text-orange-600">{fault.fault_type} · {fault.intensity}% · ends {new Date(Number(fault.end_time) * 1000).toLocaleTimeString()}</span>
                  </>
                )}
              </div>
            </div>
          );
        })}
      </div>
    ) : (
      !isLoading && <div className="text-sm text-text-darkSecondary">No services discovered for this project.</div>
    )}
  </div>;
}

// ---------------------------------------------------------------------------
// Experiment Timeline (unchanged — backed by the experiment store)
// ---------------------------------------------------------------------------

export function ExperimentTimelinePage() {
  const [experiment, setExperiment] = useState<any>(null);
  useEffect(() => { research('/experiments').then(d => setExperiment(d.experiments?.[0])); }, []);
  return <div className="p-8"><PageHeader title="Experiment Timeline" subtitle="Workloads, faults, telemetry, RCA, and cleanup events"/><div className="border-l pl-5 space-y-5">{experiment?.timeline?.map((event: any, i: number) => <div key={i} className="relative"><div className="absolute -left-[29px] w-3 h-3 rounded-full bg-accent-primary mt-1"/><div className="text-xs text-text-darkSecondary">{event.at}</div><div className="font-medium">{event.event}</div></div>) || <div className="text-sm text-text-darkSecondary">Create an experiment to begin timeline recording.</div>}</div></div>;
}
