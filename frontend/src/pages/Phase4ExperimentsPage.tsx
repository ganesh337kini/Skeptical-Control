import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import {
  Beaker,
  Download,
  FlaskConical,
  Play,
  RefreshCw,
  Square,
  AlertTriangle,
} from 'lucide-react';
import api from '../lib/api';

const SCENARIO_OPTIONS = [
  'healthy',
  'backend_latency',
  'service_timeout',
  'concurrency_saturation',
  'retry_amplification',
  'downstream_failure',
];
const APPROACH_OPTIONS = [
  'none',
  'static_shed',
  'adaptive_shed',
  'direct_rca',
  'skeptical',
  'oracle',
];
const CORRUPTION_OPTIONS = [0, 0.25, 0.5, 0.75];
const ABLATION_OPTIONS = [
  'skeptical_no_belief',
  'skeptical_no_ucb',
  'skeptical_no_rollback',
  'skeptical_no_priorities',
  'skeptical_no_safety',
];

const METRICS = [
  { key: 'goodput_rps', label: 'Goodput (rps)', higherBetter: true },
  { key: 'critical_request_success_rate', label: 'Critical success', higherBetter: true },
  { key: 'error_rate', label: 'Error rate', higherBetter: false },
  { key: 'p95_latency_ms', label: 'p95 latency (ms)', higherBetter: false },
  { key: 'p99_latency_ms', label: 'p99 latency (ms)', higherBetter: false },
  { key: 'recovery_time_seconds', label: 'Recovery time (s)', higherBetter: false },
  { key: 'harmful_interventions', label: 'Harmful interventions', higherBetter: false },
  { key: 'unnecessary_interventions', label: 'Unnecessary interventions', higherBetter: false },
  { key: 'interventions_applied', label: 'Interventions applied', higherBetter: false },
  { key: 'intervention_cost', label: 'Intervention cost', higherBetter: false },
];

const APPROACH_COLORS: Record<string, string> = {
  none: '#6b7280',
  static_shed: '#f59e0b',
  adaptive_shed: '#f97316',
  direct_rca: '#8b5cf6',
  skeptical: '#22c55e',
  oracle: '#06b6d4',
};

async function research(path: string, method: 'get' | 'post' = 'get', body?: unknown) {
  const response = await api.request({ url: `/api/research${path}`, method, data: body });
  return response.data;
}

function toggle<T>(list: T[], value: T): T[] {
  return list.includes(value) ? list.filter((v) => v !== value) : [...list, value];
}

function Chip({ label, active, onClick, color }: { label: string; active: boolean; onClick: () => void; color?: string }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={`px-3 py-1 rounded-full text-xs font-medium border transition-colors ${
        active
          ? 'bg-accent-primary/15 text-accent-primary border-accent-primary/40'
          : 'border-border dark:border-border-dark text-text-darkTertiary hover:border-accent-primary/40'
      }`}
      style={active && color ? { borderColor: color, color } : undefined}
    >
      {label}
    </button>
  );
}

export default function Phase4ExperimentsPage() {
  const [health, setHealth] = useState<any>(null);
  const [batches, setBatches] = useState<any[]>([]);
  const [persistedBatches, setPersistedBatches] = useState<any[]>([]);
  const [activeBatch, setActiveBatch] = useState<any>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // Batch spec form state
  const [scenarios, setScenarios] = useState<string[]>(['backend_latency', 'concurrency_saturation']);
  const [approaches, setApproaches] = useState<string[]>([...APPROACH_OPTIONS]);
  const [corruptions, setCorruptions] = useState<number[]>([0]);
  const [trialsPerCell, setTrialsPerCell] = useState(3);
  const [workloadRps, setWorkloadRps] = useState(24);
  const [workloadSeconds, setWorkloadSeconds] = useState(5);
  const [criticalFraction, setCriticalFraction] = useState(0.25);
  const [includeAblations, setIncludeAblations] = useState(false);

  const load = useCallback(async () => {
    try {
      const [h, b] = await Promise.all([
        research('/phase4/health'),
        research('/phase4/batches'),
      ]);
      setHealth(h);
      setBatches(b.local_batches || []);
      setPersistedBatches(b.persisted_batches || []);
      setActiveBatch(b.active_batch);
    } catch (e: any) {
      setError(e?.response?.data?.detail || e.message);
    }
  }, []);

  useEffect(() => {
    load();
    const timer = setInterval(load, 8000);
    return () => clearInterval(timer);
  }, [load]);

  const startBatch = async () => {
    setBusy(true);
    setError(null);
    try {
      const approachList = includeAblations
        ? [...approaches, ...ABLATION_OPTIONS]
        : approaches;
      await research('/phase4/batches', 'post', {
        name: `ui-batch-${new Date().toISOString().slice(0, 16)}`,
        scenarios,
        approaches: approachList,
        corruption_levels: corruptions,
        trials_per_cell: trialsPerCell,
        allow_unsafe_simulations: includeAblations,
        workload: {
          target_rps: workloadRps,
          duration_seconds: workloadSeconds,
          concurrency: 24,
          critical_fraction: criticalFraction,
          request_timeout_seconds: 3.0,
          seed: 42,
        },
      });
      await load();
    } catch (e: any) {
      setError(e?.response?.data?.detail || e.message);
    } finally {
      setBusy(false);
    }
  };

  const cancelBatch = async (batchId: string) => {
    try {
      await research(`/phase4/batches/${batchId}/cancel`, 'post');
      await load();
    } catch (e: any) {
      setError(e?.response?.data?.detail || e.message);
    }
  };

  const download = async (kind: 'csv' | 'json') => {
    try {
      const response = await api.get(`/api/research-db/export/${kind}`, {
        responseType: 'blob',
      });
      const url = URL.createObjectURL(response.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = `skeptical_control_experiments.${kind}`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (e: any) {
      setError(e?.message || 'Export failed');
    }
  };

  const selectedBatch = batches.find((b) => b.batch_id === activeBatch?.batch_id || b.batch_id === activeBatch) || batches[0];
  const [detail, setDetail] = useState<any>(null);
  useEffect(() => {
    if (!selectedBatch?.batch_id) return;
    research(`/phase4/batches/${selectedBatch.batch_id}?include_trials=true`)
      .then(setDetail)
      .catch(() => setDetail(null));
  }, [selectedBatch?.batch_id, batches]);

  const analysis = detail?.analysis;
  const trialRows = detail?.trials || [];

  // Chart data: mean outcome metrics per approach for the selected scenario/corruption
  const chartData = useMemo(() => {
    if (!analysis?.cells) return [];
    const rows: any[] = [];
    const scenario = scenarios[0] || 'backend_latency';
    for (const [key, summary] of Object.entries<any>(analysis.cells)) {
      const [sc, corr, approach] = key.split('|');
      if (sc !== scenario) continue;
      const m = summary.metrics || {};
      rows.push({
        approach,
        corruption: corr,
        goodput: m.goodput_rps?.mean ?? 0,
        critical: m.critical_request_success_rate?.mean ?? 0,
        error: m.error_rate?.mean ?? 0,
        harmful: m.harmful_interventions?.mean ?? 0,
        n: summary.n_trials,
      });
    }
    return rows;
  }, [analysis, scenarios]);

  const corruptionTrend = useMemo(() => {
    if (!analysis?.cells) return [];
    const byCorr: Record<string, any> = {};
    for (const [key, summary] of Object.entries<any>(analysis.cells)) {
      const [sc, corr, approach] = key.split('|');
      if (sc !== (scenarios[0] || 'backend_latency') || approach !== 'skeptical') continue;
      const m = summary.metrics || {};
      (byCorr[corr] ||= []).push({
        corruption: corr,
        goodput: m.goodput_rps?.mean ?? 0,
        critical: m.critical_request_success_rate?.mean ?? 0,
        error: m.error_rate?.mean ?? 0,
      });
    }
    return Object.values(byCorr).map((arr: any[]) => ({
      corruption: arr[0]?.corruption,
      ...arr[0],
    }));
  }, [analysis, scenarios]);

  return (
    <div className="p-6 space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold text-text dark:text-text-darkPrimary flex items-center gap-2">
            <FlaskConical className="w-6 h-6 text-accent-primary" />
            Phase 4 — Scientific Evaluation
          </h1>
          <p className="text-sm text-text-darkTertiary mt-1">
            Reproducible fault-scenario experiments comparing mitigation approaches under controlled RCA corruption.
          </p>
        </div>
        <div className="flex gap-2">
          <button
            onClick={() => download('csv')}
            className="flex items-center gap-2 px-3 py-2 text-sm rounded-lg border border-border dark:border-border-dark hover:bg-surface dark:hover:bg-surface-dark"
          >
            <Download className="w-4 h-4" /> Export CSV
          </button>
          <button
            onClick={() => download('json')}
            className="flex items-center gap-2 px-3 py-2 text-sm rounded-lg border border-border dark:border-border-dark hover:bg-surface dark:hover:bg-surface-dark"
          >
            <Download className="w-4 h-4" /> Export JSON
          </button>
          <button
            onClick={load}
            className="flex items-center gap-2 px-3 py-2 text-sm rounded-lg border border-border dark:border-border-dark hover:bg-surface dark:hover:bg-surface-dark"
          >
            <RefreshCw className="w-4 h-4" /> Refresh
          </button>
        </div>
      </div>

      {error && (
        <div className="flex items-center gap-2 p-3 rounded-lg bg-red-500/10 border border-red-500/30 text-red-600 dark:text-red-400 text-sm">
          <AlertTriangle className="w-4 h-4" /> {error}
        </div>
      )}

      {/* Health + running status */}
      <div className="grid md:grid-cols-3 gap-4">
        <div className="p-4 rounded-xl border border-border dark:border-border-dark bg-surface dark:bg-surface-dark">
          <div className="text-xs text-text-darkTertiary">Testbed</div>
          <div className={`text-lg font-semibold ${health?.ready ? 'text-green-500' : 'text-red-500'}`}>
            {health?.testbed || 'checking…'}
          </div>
        </div>
        <div className="p-4 rounded-xl border border-border dark:border-border-dark bg-surface dark:bg-surface-dark">
          <div className="text-xs text-text-darkTertiary">Persistence</div>
          <div className="text-lg font-semibold text-text dark:text-text-darkPrimary">
            {health?.persistence_enabled ? 'PostgreSQL' : 'disabled'}
          </div>
        </div>
        <div className="p-4 rounded-xl border border-border dark:border-border-dark bg-surface dark:bg-surface-dark">
          <div className="text-xs text-text-darkTertiary">Active batch</div>
          <div className="text-lg font-semibold text-text dark:text-text-darkPrimary">
            {health?.active_batch || 'none'}
          </div>
        </div>
      </div>

      {/* Batch composer */}
      <div className="p-5 rounded-xl border border-border dark:border-border-dark bg-surface dark:bg-surface-dark space-y-4">
        <h2 className="font-semibold text-text dark:text-text-darkPrimary flex items-center gap-2">
          <Beaker className="w-4 h-4" /> New experiment batch
        </h2>

        <div>
          <div className="text-xs text-text-darkTertiary mb-2">Scenarios</div>
          <div className="flex flex-wrap gap-2">
            {SCENARIO_OPTIONS.map((s) => (
              <Chip key={s} label={s} active={scenarios.includes(s)} onClick={() => setScenarios(toggle(scenarios, s))} />
            ))}
          </div>
        </div>

        <div>
          <div className="text-xs text-text-darkTertiary mb-2">Approaches</div>
          <div className="flex flex-wrap gap-2">
            {APPROACH_OPTIONS.map((a) => (
              <Chip
                key={a}
                label={a}
                active={approaches.includes(a)}
                color={APPROACH_COLORS[a]}
                onClick={() => setApproaches(toggle(approaches, a))}
              />
            ))}
          </div>
        </div>

        <div className="grid md:grid-cols-4 gap-4">
          <div>
            <div className="text-xs text-text-darkTertiary mb-2">RCA corruption</div>
            <div className="flex flex-wrap gap-2">
              {CORRUPTION_OPTIONS.map((c) => (
                <Chip key={c} label={`${Math.round(c * 100)}%`} active={corruptions.includes(c)} onClick={() => setCorruptions(toggle(corruptions, c))} />
              ))}
            </div>
          </div>
          <div>
            <label className="text-xs text-text-darkTertiary">Trials per cell</label>
            <input
              type="number" min={1} max={20} value={trialsPerCell}
              onChange={(e) => setTrialsPerCell(Number(e.target.value))}
              className="mt-1 w-full px-3 py-2 rounded-lg border border-border dark:border-border-dark bg-background dark:bg-background-dark text-sm"
            />
          </div>
          <div>
            <label className="text-xs text-text-darkTertiary">Offered load (rps)</label>
            <input
              type="number" min={5} max={100} value={workloadRps}
              onChange={(e) => setWorkloadRps(Number(e.target.value))}
              className="mt-1 w-full px-3 py-2 rounded-lg border border-border dark:border-border-dark bg-background dark:bg-background-dark text-sm"
            />
          </div>
          <div>
            <label className="text-xs text-text-darkTertiary">Window (s) / critical %</label>
            <div className="flex gap-2 mt-1">
              <input
                type="number" min={3} max={30} value={workloadSeconds}
                onChange={(e) => setWorkloadSeconds(Number(e.target.value))}
                className="w-1/2 px-3 py-2 rounded-lg border border-border dark:border-border-dark bg-background dark:bg-background-dark text-sm"
              />
              <input
                type="number" min={0} max={1} step={0.05} value={criticalFraction}
                onChange={(e) => setCriticalFraction(Number(e.target.value))}
                className="w-1/2 px-3 py-2 rounded-lg border border-border dark:border-border-dark bg-background dark:bg-background-dark text-sm"
              />
            </div>
          </div>
        </div>

        <label className="flex items-center gap-2 text-sm text-text-darkTertiary">
          <input
            type="checkbox"
            checked={includeAblations}
            onChange={(e) => setIncludeAblations(e.target.checked)}
            className="rounded"
          />
          Include controller ablations (no_belief, no_ucb, no_rollback, no_priorities, no_safety — unsafe variants flagged)
        </label>

        <div className="flex items-center gap-3">
          <button
            onClick={startBatch}
            disabled={busy || !health?.ready || scenarios.length === 0 || approaches.length === 0 || !!health?.active_batch}
            className="flex items-center gap-2 px-4 py-2 rounded-lg bg-accent-primary text-white text-sm font-medium disabled:opacity-50"
          >
            <Play className="w-4 h-4" /> Start batch
          </button>
          {health?.active_batch && (
            <button
              onClick={() => cancelBatch(health.active_batch)}
              className="flex items-center gap-2 px-4 py-2 rounded-lg border border-red-500/40 text-red-500 text-sm"
            >
              <Square className="w-4 h-4" /> Cancel active
            </button>
          )}
          <span className="text-xs text-text-darkTertiary">
            Estimated trials: {scenarios.length * approaches.length * (includeAblations ? 6 : 1) * corruptions.length * trialsPerCell}
          </span>
        </div>
      </div>

      {/* Batch list */}
      <div className="rounded-xl border border-border dark:border-border-dark overflow-hidden">
        <div className="px-4 py-3 border-b border-border dark:border-border-dark font-semibold text-sm text-text dark:text-text-darkPrimary">
          Batches
        </div>
        <div className="divide-y divide-border dark:divide-border-dark max-h-64 overflow-y-auto">
          {batches.length === 0 && persistedBatches.length === 0 && (
            <div className="p-4 text-sm text-text-darkTertiary">No batches yet.</div>
          )}
          {batches.map((b) => (
            <button
              key={b.batch_id}
              onClick={() => setActiveBatch(b.batch_id)}
              className={`w-full text-left px-4 py-3 text-sm hover:bg-surface dark:hover:bg-surface-dark ${selectedBatch?.batch_id === b.batch_id ? 'bg-accent-primary/5' : ''}`}
            >
              <div className="flex justify-between">
                <span className="font-medium text-text dark:text-text-darkPrimary">{b.name}</span>
                <span className="text-xs text-text-darkTertiary">{b.status}</span>
              </div>
              <div className="text-xs text-text-darkTertiary mt-1">
                {b.progress?.completed ?? 0}/{b.progress?.total ?? '?'} trials
                {b.progress?.current ? ` · running ${b.progress.current}` : ''}
                {b.progress?.failed ? ` · ${b.progress.failed} failed` : ''}
              </div>
            </button>
          ))}
          {persistedBatches.map((b) => (
            <div key={b.id} className="px-4 py-3 text-sm text-text-darkTertiary">
              <span className="font-medium text-text dark:text-text-darkPrimary">{b.name}</span>
              <span className="ml-2 text-xs">(persisted · {b.status})</span>
            </div>
          ))}
        </div>
      </div>

      {/* Results */}
      {detail && (
        <div className="space-y-6">
          <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
            {[
              ['Trials', detail.n_trials ?? trialRows.length],
              ['Completed', analysis?.n_completed ?? '—'],
              ['Failed', analysis?.n_failed ?? '—'],
              ['Cells', Object.keys(analysis?.cells || {}).length],
            ].map(([k, v]) => (
              <div key={k as string} className="p-4 rounded-xl border border-border dark:border-border-dark bg-surface dark:bg-surface-dark">
                <div className="text-xs text-text-darkTertiary">{k}</div>
                <div className="text-xl font-semibold text-text dark:text-text-darkPrimary">{v}</div>
              </div>
            ))}
          </div>

          {/* Comparison charts for first selected scenario */}
          {chartData.length > 0 && (
            <div className="grid lg:grid-cols-2 gap-4">
              <div className="p-4 rounded-xl border border-border dark:border-border-dark">
                <div className="text-sm font-medium mb-2 text-text dark:text-text-darkPrimary">
                  Goodput by approach ({scenarios[0]})
                </div>
                <div className="h-64">
                  <ResponsiveContainer width="100%" height="100%">
                    <BarChart data={chartData}>
                      <CartesianGrid strokeDasharray="3 3" />
                      <XAxis dataKey="approach" fontSize={11} />
                      <YAxis fontSize={11} />
                      <Tooltip />
                      <Bar dataKey="goodput" name="goodput rps">
                        {chartData.map((d, i) => (
                          <CellLike key={i} approach={d.approach} />
                        ))}
                      </Bar>
                    </BarChart>
                  </ResponsiveContainer>
                </div>
              </div>
              <div className="p-4 rounded-xl border border-border dark:border-border-dark">
                <div className="text-sm font-medium mb-2 text-text dark:text-text-darkPrimary">
                  Critical success & error rate by approach
                </div>
                <div className="h-64">
                  <ResponsiveContainer width="100%" height="100%">
                    <LineChart data={chartData}>
                      <CartesianGrid strokeDasharray="3 3" />
                      <XAxis dataKey="approach" fontSize={11} />
                      <YAxis fontSize={11} domain={[0, 1]} />
                      <Tooltip />
                      <Legend />
                      <Line type="monotone" dataKey="critical" name="critical success" stroke="#22c55e" />
                      <Line type="monotone" dataKey="error" name="error rate" stroke="#ef4444" />
                    </LineChart>
                  </ResponsiveContainer>
                </div>
              </div>
            </div>
          )}

          {corruptionTrend.length > 1 && (
            <div className="p-4 rounded-xl border border-border dark:border-border-dark">
              <div className="text-sm font-medium mb-2 text-text dark:text-text-darkPrimary">
                Skeptical Control vs RCA corruption ({scenarios[0]})
              </div>
              <div className="h-56">
                <ResponsiveContainer width="100%" height="100%">
                  <LineChart data={corruptionTrend}>
                    <CartesianGrid strokeDasharray="3 3" />
                    <XAxis dataKey="corruption" fontSize={11} />
                    <YAxis fontSize={11} yAxisId="left" />
                    <YAxis fontSize={11} yAxisId="right" orientation="right" domain={[0, 1]} />
                    <Tooltip />
                    <Legend />
                    <Line yAxisId="left" type="monotone" dataKey="goodput" name="goodput rps" stroke="#22c55e" />
                    <Line yAxisId="right" type="monotone" dataKey="critical" name="critical success" stroke="#3b82f6" />
                    <Line yAxisId="right" type="monotone" dataKey="error" name="error rate" stroke="#ef4444" />
                  </LineChart>
                </ResponsiveContainer>
              </div>
            </div>
          )}

          {/* Per-cell summary table */}
          {analysis?.cells && (
            <div className="rounded-xl border border-border dark:border-border-dark overflow-hidden">
              <div className="px-4 py-3 border-b border-border dark:border-border-dark font-semibold text-sm text-text dark:text-text-darkPrimary">
                Condition summaries (mean [95% CI])
              </div>
              <div className="overflow-x-auto">
                <table className="w-full text-xs">
                  <thead className="bg-surface dark:bg-surface-dark text-text-darkTertiary">
                    <tr>
                      <th className="text-left px-3 py-2">Scenario</th>
                      <th className="text-left px-3 py-2">Corruption</th>
                      <th className="text-left px-3 py-2">Approach</th>
                      <th className="text-right px-3 py-2">n</th>
                      {METRICS.map((m) => (
                        <th key={m.key} className="text-right px-3 py-2">{m.label}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border dark:divide-border-dark">
                    {Object.entries<any>(analysis.cells)
                      .sort(([a], [b]) => a.localeCompare(b))
                      .map(([key, summary]) => {
                        const [sc, corr, approach] = key.split('|');
                        return (
                          <tr key={key} className="hover:bg-surface/50 dark:hover:bg-surface-dark/50">
                            <td className="px-3 py-2">{sc}</td>
                            <td className="px-3 py-2">{Math.round(Number(corr) * 100)}%</td>
                            <td className="px-3 py-2 font-medium" style={{ color: APPROACH_COLORS[approach] || undefined }}>
                              {approach}
                            </td>
                            <td className="px-3 py-2 text-right">{summary.n_trials}</td>
                            {METRICS.map((m) => {
                              const d = summary.metrics?.[m.key];
                              return (
                                <td key={m.key} className="px-3 py-2 text-right font-mono">
                                  {d?.mean != null ? `${d.mean.toFixed(2)} [${d.ci95_low?.toFixed(2)}, ${d.ci95_high?.toFixed(2)}]` : '—'}
                                </td>
                              );
                            })}
                          </tr>
                        );
                      })}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* Statistical comparisons */}
          {analysis?.comparisons?.length > 0 && (
            <div className="rounded-xl border border-border dark:border-border-dark overflow-hidden">
              <div className="px-4 py-3 border-b border-border dark:border-border-dark font-semibold text-sm text-text dark:text-text-darkPrimary">
                Statistical comparisons (Holm-corrected)
              </div>
              <div className="overflow-x-auto max-h-96 overflow-y-auto">
                <table className="w-full text-xs">
                  <thead className="bg-surface dark:bg-surface-dark text-text-darkTertiary sticky top-0">
                    <tr>
                      <th className="text-left px-3 py-2">Scenario</th>
                      <th className="text-left px-3 py-2">Contrast</th>
                      <th className="text-left px-3 py-2">Metric</th>
                      <th className="text-right px-3 py-2">A mean</th>
                      <th className="text-right px-3 py-2">B mean</th>
                      <th className="text-right px-3 py-2">Cohen's d</th>
                      <th className="text-right px-3 py-2">p (Welch)</th>
                      <th className="text-right px-3 py-2">p (Holm)</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border dark:divide-border-dark">
                    {analysis.comparisons.flatMap((c: any) =>
                      Object.entries<any>(c.metrics || {}).map(([metric, m]: [string, any]) => (
                        <tr key={`${c.contrast}-${c.scenario}-${metric}`} className="hover:bg-surface/50">
                          <td className="px-3 py-2">{c.scenario}</td>
                          <td className="px-3 py-2">{c.contrast}</td>
                          <td className="px-3 py-2">{metric}</td>
                          <td className="px-3 py-2 text-right font-mono">{m[c.label_a]?.mean?.toFixed(3) ?? '—'}</td>
                          <td className="px-3 py-2 text-right font-mono">{m[c.label_b]?.mean?.toFixed(3) ?? '—'}</td>
                          <td className="px-3 py-2 text-right font-mono">{m.cohens_d?.toFixed(3) ?? '—'}</td>
                          <td className="px-3 py-2 text-right font-mono">{m.welch?.p_value?.toExponential(2) ?? '—'}</td>
                          <td className="px-3 py-2 text-right font-mono">{m.welch?.p_value_holm?.toExponential(2) ?? '—'}</td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* Trial log */}
          <div className="rounded-xl border border-border dark:border-border-dark overflow-hidden">
            <div className="px-4 py-3 border-b border-border dark:border-border-dark font-semibold text-sm text-text dark:text-text-darkPrimary">
              Trial log ({trialRows.length})
            </div>
            <div className="overflow-x-auto max-h-96 overflow-y-auto">
              <table className="w-full text-xs">
                <thead className="bg-surface dark:bg-surface-dark text-text-darkTertiary sticky top-0">
                  <tr>
                    <th className="text-left px-3 py-2">Trial</th>
                    <th className="text-left px-3 py-2">Scenario</th>
                    <th className="text-left px-3 py-2">Approach</th>
                    <th className="text-left px-3 py-2">Corruption</th>
                    <th className="text-left px-3 py-2">Seed</th>
                    <th className="text-left px-3 py-2">Status</th>
                    <th className="text-right px-3 py-2">Goodput</th>
                    <th className="text-right px-3 py-2">Crit success</th>
                    <th className="text-right px-3 py-2">Harmful</th>
                    <th className="text-right px-3 py-2">Rollbacks</th>
                    <th className="text-left px-3 py-2">Decisions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border dark:divide-border-dark">
                  {trialRows.slice(0, 200).map((t: any) => {
                    const am = t.aggregated_metrics || {};
                    const outcome = am.outcome || {};
                    return (
                      <tr key={t.id || t.trial_id} className="hover:bg-surface/50">
                        <td className="px-3 py-2 font-mono">{(t.id || t.trial_id || '').slice(0, 18)}</td>
                        <td className="px-3 py-2">{t.scenario}</td>
                        <td className="px-3 py-2" style={{ color: APPROACH_COLORS[t.algorithm] || undefined }}>{t.algorithm}</td>
                        <td className="px-3 py-2">{Math.round(Number(t.corruption_level) * 100)}%</td>
                        <td className="px-3 py-2 font-mono">{t.random_seed}</td>
                        <td className="px-3 py-2">{t.status}</td>
                        <td className="px-3 py-2 text-right font-mono">{outcome.goodput_rps?.toFixed(1) ?? '—'}</td>
                        <td className="px-3 py-2 text-right font-mono">{outcome.critical_request_success_rate?.toFixed(2) ?? '—'}</td>
                        <td className="px-3 py-2 text-right font-mono">{am.harmful_interventions ?? '—'}</td>
                        <td className="px-3 py-2 text-right font-mono">{am.rollback_count ?? '—'}</td>
                        <td className="px-3 py-2 text-text-darkTertiary">{(t.final_outcome?.decisions || []).join(', ') || '—'}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

// Helper to colour bars per approach (recharts Cell)
function CellLike({ approach }: { approach: string }) {
  return <Cell fill={APPROACH_COLORS[approach] || '#6b7280'} />;
}
