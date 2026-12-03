import { useEffect, useState, type ReactNode } from 'react';
import {
  Activity,
  AlertOctagon,
  CheckCircle2,
  Database,
  GitBranch,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  Sliders,
} from 'lucide-react';
import api from '../lib/api';

async function research(path: string, method: 'get' | 'post' = 'get', body?: unknown) {
  const response = await api.request({ url: `/api/research${path}`, method, data: body });
  return response.data;
}

const DECISION_BADGE: Record<string, string> = {
  KEEP: 'bg-green-500/15 text-green-600 dark:text-green-400 border-green-500/30',
  INCREASE_CAUTIOUSLY: 'bg-blue-500/15 text-blue-600 dark:text-blue-400 border-blue-500/30',
  ROLLBACK: 'bg-red-500/15 text-red-600 dark:text-red-400 border-red-500/30',
  TEST_NEXT_HYPOTHESIS: 'bg-amber-500/15 text-amber-600 dark:text-amber-400 border-amber-500/30',
  GATHER_MORE_EVIDENCE: 'bg-purple-500/15 text-purple-600 dark:text-purple-400 border-purple-500/30',
  ABSTAIN: 'bg-gray-500/15 text-gray-600 dark:text-gray-300 border-gray-500/30',
};

const ACTION_OPTIONS = [
  { value: 'traffic_shedding', label: 'Traffic shedding' },
  { value: 'retry_control', label: 'Retry control' },
  { value: 'concurrency_control', label: 'Concurrency control' },
];

type Experiment = { id: string; name: string; status: string };

type NumericFieldProps = {
  label: string;
  value: number;
  onChange: (value: number) => void;
  min?: number;
  max?: number;
  step?: number;
  suffix?: string;
};

function NumericField({ label, value, onChange, min, max, step = 1, suffix }: NumericFieldProps) {
  return (
    <label className="block text-xs text-text-darkTertiary">
      <span>{label}</span>
      <div className="mt-1 flex items-center gap-2">
        <input
          type="number"
          value={value}
          min={min}
          max={max}
          step={step}
          onChange={(event) => onChange(Number(event.target.value))}
          className="w-full p-2 rounded border border-border dark:border-border-dark bg-background dark:bg-background-dark text-sm text-text dark:text-text-darkPrimary"
        />
        {suffix && <span className="shrink-0">{suffix}</span>}
      </div>
    </label>
  );
}

function Panel({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="p-4 rounded-xl border border-border dark:border-border-dark bg-surface dark:bg-surface-dark">
      <div className="text-xs font-semibold uppercase tracking-wide text-text-darkTertiary mb-3">
        {title}
      </div>
      {children}
    </div>
  );
}

function number(value: unknown, digits = 2): string {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed.toFixed(digits) : '—';
}

function percent(value: unknown, digits = 1): string {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? `${(parsed * 100).toFixed(digits)}%` : '—';
}

function MetricPair({ label, pre, post }: { label: string; pre: string; post: string }) {
  return (
    <div>
      <div className="text-xs text-text-darkTertiary">{label}</div>
      <div className="font-semibold text-text dark:text-text-darkPrimary">
        {pre} <span className="text-text-darkTertiary">→</span> {post}
      </div>
    </div>
  );
}

export default function SkepticalControlPage() {
  const [experiments, setExperiments] = useState<Experiment[]>([]);
  const [experimentId, setExperimentId] = useState('');
  const [controlData, setControlData] = useState<any>(null);
  const [rcaData, setRcaData] = useState<any>(null);
  const [emergencyStop, setEmergencyStop] = useState(false);
  const [selectedStepIdx, setSelectedStepIdx] = useState(0);
  const [actions, setActions] = useState<string[]>(ACTION_OPTIONS.map((item) => item.value));
  const [maxPct, setMaxPct] = useState(30);
  const [maxIterations, setMaxIterations] = useState(3);
  const [fault, setFault] = useState({
    target_service: 'backend',
    mode: 'slow',
    latency_ms: 350,
    error_rate: 0,
    capacity: 1000,
    jitter_ms: 0,
  });
  const [workload, setWorkload] = useState({
    target_rps: 20,
    duration_seconds: 5,
    concurrency: 20,
    critical_fraction: 0.3,
    request_timeout_seconds: 4,
    seed: 11,
  });
  const [loading, setLoading] = useState(false);
  const [replayMsg, setReplayMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function loadExperiments() {
    try {
      const data = await research('/experiments');
      const list: Experiment[] = data.experiments || [];
      setExperiments(list);
      if (list.length > 0 && !experimentId) {
        setExperimentId(list[0].id);
      }
    } catch {
      // The dashboard may load before the research engine is ready.
    }
  }

  async function loadControl(eid: string) {
    try {
      const data = await research(`/experiments/${eid}/control`);
      setControlData(data.control || null);
      setRcaData(data.rca || data.control?.rca || null);
      setEmergencyStop(Boolean(data.emergency_stop_active));
      const steps = data.control?.steps || [];
      if (steps.length > 0) setSelectedStepIdx(steps.length - 1);
    } catch (e: any) {
      setError(e?.response?.data?.detail || 'Failed to load control state');
    }
  }

  useEffect(() => {
    loadExperiments();
  }, []);

  useEffect(() => {
    if (experimentId) {
      loadControl(experimentId);
    } else {
      setControlData(null);
      setRcaData(null);
    }
  }, [experimentId]);

  function toggleAction(action: string) {
    setActions((current) =>
      current.includes(action) ? current.filter((item) => item !== action) : [...current, action]
    );
  }

  async function runController() {
    if (actions.length === 0) {
      setError('Select at least one permitted mitigation action.');
      return;
    }
    setLoading(true);
    setError(null);
    setReplayMsg(null);
    try {
      let eid = experimentId;
      if (!eid) {
        const created = await research('/experiments', 'post', {
          project_id: 'phase3-ui',
          name: `Skeptical Control Incident ${new Date().toISOString()}`,
        });
        eid = created.id;
        setExperimentId(eid);
      }
      const res = await research(`/experiments/${eid}/control/run`, 'post', {
        fault,
        workload,
        available_actions: actions,
        safety_constraints: {
          max_intervention_pct: maxPct,
          max_experiment_duration_seconds: 120,
          max_critical_failure_rate: 0.02,
          max_resource_utilization: 0.85,
          isolated_only: true,
        },
        environment_mode: 'isolated',
        max_iterations: maxIterations,
      });
      setControlData(res.control || null);
      setRcaData(res.rca || res.control?.rca || null);
      const steps = res.control?.steps || [];
      setSelectedStepIdx(Math.max(0, steps.length - 1));
      await loadExperiments();
    } catch (e: any) {
      setError(e?.response?.data?.detail || 'Controller execution failed');
    } finally {
      setLoading(false);
    }
  }

  async function triggerRollback() {
    if (!experimentId) return;
    setLoading(true);
    setError(null);
    try {
      const res = await research(`/experiments/${experimentId}/control/rollback`, 'post');
      setControlData(res.control || null);
    } catch (e: any) {
      setError(e?.response?.data?.detail || 'Rollback failed');
    } finally {
      setLoading(false);
    }
  }

  async function toggleEmergencyStop() {
    if (!experimentId) return;
    setLoading(true);
    setError(null);
    try {
      if (emergencyStop) {
        await research(`/experiments/${experimentId}/control/emergency-stop/clear`, 'post');
        setEmergencyStop(false);
      } else {
        const res = await research(`/experiments/${experimentId}/control/emergency-stop`, 'post', {
          reason: 'Operator triggered emergency stop from Skeptical Control UI',
        });
        setControlData(res.control || null);
        setEmergencyStop(true);
      }
    } catch (e: any) {
      setError(e?.response?.data?.detail || 'Emergency-stop request failed');
    } finally {
      setLoading(false);
    }
  }

  async function replayExperiment() {
    if (!experimentId) return;
    setLoading(true);
    setError(null);
    try {
      const res = await research(`/experiments/${experimentId}/control/replay`, 'post');
      setControlData(res.experiment?.control || null);
      setRcaData(res.experiment?.rca || res.experiment?.control?.rca || null);
      setReplayMsg(
        `Original decision: ${res.original_decision}. Replayed decision: ${res.replayed_decision}. ` +
          (res.same_final_decision ? 'Same decision this time. ' : 'Decision changed this time. ') +
          'Replay is not claimed to be byte-identical.'
      );
    } catch (e: any) {
      setError(e?.response?.data?.detail || 'Replay failed');
    } finally {
      setLoading(false);
    }
  }

  const steps: any[] = controlData?.steps || [];
  const activeStep = steps[selectedStepIdx] || steps[steps.length - 1] || null;
  const beliefs: any[] = controlData?.updated_belief_state || [];
  const suspects: any[] = rcaData?.suspects || controlData?.rca?.suspects || [];
  const alternatives: any[] = rcaData?.alternative_hypotheses || [];
  const rollback = controlData?.rollback_status;
  const cleanup = controlData?.cleanup;
  const persistence = controlData?.persistence;
  const pre = activeStep?.observed_outcome?.pre_metrics;
  const post = activeStep?.observed_outcome?.post_metrics;
  const evaluation = activeStep?.observed_outcome?.evaluation;

  return (
    <div className="p-8 space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-2xl font-bold text-text dark:text-text-darkPrimary">Skeptical Control</h1>
            <span className="px-2.5 py-0.5 text-xs font-medium rounded-full bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 border border-emerald-500/30">
              Isolated Testbed Only
            </span>
          </div>
          <p className="mt-1 text-sm text-text-darkTertiary dark:text-text-darkSecondary">
            Real pre/post workloads, evidence-ranked hypotheses, bounded reversible mitigations, and safety-gated belief updates
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            onClick={runController}
            disabled={loading || emergencyStop || actions.length === 0}
            className="flex items-center gap-2 px-4 py-2 rounded-lg bg-accent-primary text-white text-sm font-medium disabled:opacity-50"
          >
            <Play className="w-4 h-4" />
            {loading ? 'Running...' : 'Run Control Loop'}
          </button>
          <button
            onClick={triggerRollback}
            disabled={loading || !controlData}
            className="flex items-center gap-2 px-3 py-2 rounded-lg border border-border dark:border-border-dark text-sm font-medium disabled:opacity-50"
          >
            <RotateCcw className="w-4 h-4" />
            Rollback
          </button>
          <button
            onClick={replayExperiment}
            disabled={loading || !controlData}
            className="flex items-center gap-2 px-3 py-2 rounded-lg border border-border dark:border-border-dark text-sm font-medium disabled:opacity-50"
          >
            <RefreshCw className="w-4 h-4" />
            Replay
          </button>
          <button
            onClick={toggleEmergencyStop}
            disabled={loading || !experimentId}
            className={`flex items-center gap-2 px-3 py-2 rounded-lg text-sm font-medium ${
              emergencyStop ? 'bg-amber-600 text-white' : 'bg-red-600 text-white'
            } disabled:opacity-50`}
          >
            <AlertOctagon className="w-4 h-4" />
            {emergencyStop ? 'Clear Emergency Stop' : 'Emergency Stop'}
          </button>
        </div>
      </div>

      {error && (
        <div className="p-3 rounded-lg border border-red-500/40 bg-red-500/10 text-sm text-red-600 dark:text-red-400">
          {error}
        </div>
      )}

      {replayMsg && (
        <div className="p-3 rounded-lg border border-blue-500/40 bg-blue-500/10 text-sm text-blue-600 dark:text-blue-400">
          {replayMsg}
        </div>
      )}

      {emergencyStop && (
        <div className="p-4 rounded-xl border border-amber-500/40 bg-amber-500/10 flex items-start gap-3">
          <ShieldAlert className="w-5 h-5 text-amber-500 shrink-0 mt-0.5" />
          <div className="text-sm">
            <div className="font-semibold text-amber-600 dark:text-amber-400">Emergency Stop Active</div>
            <div className="text-text-darkSecondary mt-0.5">
              New control runs are blocked. Clear the stop only after checking restored configuration.
            </div>
          </div>
        </div>
      )}

      {rollback?.rolled_back && (
        <div className="p-4 rounded-xl border border-red-500/40 bg-red-500/10 flex items-start gap-3">
          <ShieldAlert className="w-5 h-5 text-red-500 shrink-0 mt-0.5" />
          <div className="text-sm">
            <div className="font-semibold text-red-600 dark:text-red-400">Rollback Executed</div>
            <div className="text-text-darkSecondary mt-0.5">{rollback.reason}</div>
          </div>
        </div>
      )}

      <div className="grid lg:grid-cols-3 gap-4">
        <Panel title="Experiment">
          <select
            aria-label="Active experiment"
            className="w-full p-2 rounded border border-border dark:border-border-dark bg-background dark:bg-background-dark text-sm"
            value={experimentId}
            onChange={(e) => setExperimentId(e.target.value)}
          >
            <option value="">Create a new incident on run</option>
            {experiments.map((exp) => (
              <option key={exp.id} value={exp.id}>
                {exp.name} ({exp.status})
              </option>
            ))}
          </select>

          <div className="mt-4 space-y-2">
            <div className="text-xs text-text-darkTertiary">Permitted actions</div>
            {ACTION_OPTIONS.map((action) => (
              <label key={action.value} className="flex items-center gap-2 text-sm text-text dark:text-text-darkPrimary">
                <input
                  type="checkbox"
                  checked={actions.includes(action.value)}
                  onChange={() => toggleAction(action.value)}
                />
                {action.label}
              </label>
            ))}
          </div>

          <div className="grid grid-cols-2 gap-3 mt-4">
            <NumericField label="Max intervention" value={maxPct} onChange={setMaxPct} min={1} max={50} suffix="%" />
            <NumericField label="Max iterations" value={maxIterations} onChange={setMaxIterations} min={1} max={8} />
          </div>
        </Panel>

        <Panel title="Real fault injection">
          <div className="grid grid-cols-2 gap-3">
            <label className="block text-xs text-text-darkTertiary">
              <span>Target service</span>
              <select
                className="mt-1 w-full p-2 rounded border border-border dark:border-border-dark bg-background dark:bg-background-dark text-sm"
                value={fault.target_service}
                onChange={(e) => setFault({ ...fault, target_service: e.target.value })}
              >
                <option value="backend">backend</option>
                <option value="gateway">gateway</option>
              </select>
            </label>
            <label className="block text-xs text-text-darkTertiary">
              <span>Mode</span>
              <select
                className="mt-1 w-full p-2 rounded border border-border dark:border-border-dark bg-background dark:bg-background-dark text-sm"
                value={fault.mode}
                onChange={(e) => setFault({ ...fault, mode: e.target.value })}
              >
                <option value="none">none</option>
                <option value="slow">slow</option>
                <option value="error">error</option>
                <option value="overload">overload</option>
                <option value="unavailable">unavailable</option>
              </select>
            </label>
            <NumericField label="Latency" value={fault.latency_ms} onChange={(v) => setFault({ ...fault, latency_ms: v })} min={0} max={30000} suffix="ms" />
            <NumericField label="Error rate" value={fault.error_rate} onChange={(v) => setFault({ ...fault, error_rate: v })} min={0} max={1} step={0.01} />
            <NumericField label="Capacity RPS" value={fault.capacity} onChange={(v) => setFault({ ...fault, capacity: v })} min={1} max={2000} suffix="rps" />
            <NumericField label="Jitter" value={fault.jitter_ms} onChange={(v) => setFault({ ...fault, jitter_ms: v })} min={0} max={5000} suffix="ms" />
          </div>
        </Panel>

        <Panel title="Comparable real workload">
          <div className="grid grid-cols-2 gap-3">
            <NumericField label="Target rate" value={workload.target_rps} onChange={(v) => setWorkload({ ...workload, target_rps: v })} min={1} step={1} suffix="rps" />
            <NumericField label="Duration" value={workload.duration_seconds} onChange={(v) => setWorkload({ ...workload, duration_seconds: v })} min={1} max={60} suffix="s" />
            <NumericField label="Concurrency" value={workload.concurrency} onChange={(v) => setWorkload({ ...workload, concurrency: v })} min={1} max={200} />
            <NumericField label="Critical fraction" value={workload.critical_fraction} onChange={(v) => setWorkload({ ...workload, critical_fraction: v })} min={0} max={1} step={0.05} />
            <NumericField label="Request timeout" value={workload.request_timeout_seconds} onChange={(v) => setWorkload({ ...workload, request_timeout_seconds: v })} min={0.5} max={30} step={0.5} suffix="s" />
            <NumericField label="Seed" value={workload.seed} onChange={(v) => setWorkload({ ...workload, seed: v })} min={0} />
          </div>
          <div className="mt-3 text-xs text-text-darkTertiary">
            Pre and post workloads use these exact settings. Offered-rate drift above 25% makes the result inconclusive.
          </div>
        </Panel>
      </div>

      {controlData && (
        <>
          <div className="grid md:grid-cols-2 xl:grid-cols-5 gap-4">
            <div className="p-4 rounded-xl border border-border dark:border-border-dark bg-surface dark:bg-surface-dark">
              <div className="text-xs text-text-darkTertiary flex items-center gap-1.5">
                <GitBranch className="w-3.5 h-3.5" /> Selected Suspect
              </div>
              <div className="mt-1 text-lg font-bold text-text dark:text-text-darkPrimary">
                {controlData.selected_hypothesis?.service || 'None'}
              </div>
              <div className="text-xs text-text-darkSecondary mt-0.5">
                Posterior: {number(controlData.selected_hypothesis?.updated_belief, 3)} · CI{' '}
                [{number(controlData.selected_hypothesis?.belief_ci_low, 3)},{' '}
                {number(controlData.selected_hypothesis?.belief_ci_high, 3)}]
              </div>
            </div>

            <div className="p-4 rounded-xl border border-border dark:border-border-dark bg-surface dark:bg-surface-dark">
              <div className="text-xs text-text-darkTertiary flex items-center gap-1.5">
                <Sliders className="w-3.5 h-3.5" /> Selected Intervention
              </div>
              <div className="mt-1 text-lg font-bold text-text dark:text-text-darkPrimary">
                {controlData.selected_mitigation || 'None'}
              </div>
              <div className="text-xs text-text-darkSecondary mt-0.5 truncate">
                {controlData.intervention_parameters
                  ? JSON.stringify(controlData.intervention_parameters)
                  : 'No parameters'}
              </div>
            </div>

            <div className="p-4 rounded-xl border border-border dark:border-border-dark bg-surface dark:bg-surface-dark">
              <div className="text-xs text-text-darkTertiary flex items-center gap-1.5">
                <Activity className="w-3.5 h-3.5" /> Experiment Progress
              </div>
              <div className="mt-1 text-lg font-bold text-text dark:text-text-darkPrimary">
                {controlData.iterations} iteration{controlData.iterations === 1 ? '' : 's'}
              </div>
              <div className="text-xs text-text-darkSecondary mt-0.5">
                Rollback: {rollback?.rolled_back ? 'Rolled back' : 'Not triggered'}
              </div>
            </div>

            <div className="p-4 rounded-xl border border-border dark:border-border-dark bg-surface dark:bg-surface-dark">
              <div className="text-xs text-text-darkTertiary flex items-center gap-1.5">
                <ShieldCheck className="w-3.5 h-3.5" /> Cleanup
              </div>
              <div className="mt-1 text-lg font-bold text-text dark:text-text-darkPrimary">
                {cleanup?.verified ? 'Verified' : 'Unverified'}
              </div>
              <div className="text-xs text-text-darkSecondary mt-0.5">
                Config + fault restored after run
              </div>
            </div>

            <div className="p-4 rounded-xl border border-border dark:border-border-dark bg-surface dark:bg-surface-dark">
              <div className="text-xs text-text-darkTertiary flex items-center gap-1.5">
                <Database className="w-3.5 h-3.5" /> Persistence
              </div>
              <div className="mt-1 text-lg font-bold text-text dark:text-text-darkPrimary">
                {persistence?.error ? 'Failed' : persistence?.enabled ? 'Saved' : 'Disabled'}
              </div>
              <div className="text-xs text-text-darkSecondary mt-0.5 truncate">
                {persistence?.id || persistence?.error || persistence?.reason || 'No persistence metadata'}
              </div>
            </div>
          </div>

          <div className="p-5 rounded-xl border border-border dark:border-border-dark bg-surface dark:bg-surface-dark">
            <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
              <h2 className="font-semibold text-text dark:text-text-darkPrimary">Final Decision</h2>
              <span
                className={`inline-block px-2.5 py-1 text-xs font-semibold rounded-md border ${
                  DECISION_BADGE[controlData.final_decision] || DECISION_BADGE.ABSTAIN
                }`}
              >
                {controlData.final_decision}
              </span>
            </div>
            <p className="text-sm text-text-darkSecondary">{controlData.final_reasoning}</p>
            <div className="mt-3 text-xs text-text-darkTertiary">
              Fault target: {controlData.fault?.requested?.target_service || '—'} · Mode:{' '}
              {controlData.fault?.requested?.mode || '—'} · Applied repeatedly:{' '}
              {controlData.fault?.applied?.status || 'not confirmed'}
            </div>
          </div>

          {activeStep && (
            <div className="p-5 rounded-xl border border-border dark:border-border-dark bg-surface dark:bg-surface-dark">
              <div className="flex items-center justify-between mb-2">
                <h2 className="font-semibold text-text dark:text-text-darkPrimary">
                  Controller Reasoning (Step {selectedStepIdx + 1})
                </h2>
                <span
                  className={`px-2 py-0.5 text-xs font-semibold rounded border ${
                    DECISION_BADGE[activeStep.decision] || DECISION_BADGE.ABSTAIN
                  }`}
                >
                  {activeStep.decision}
                </span>
              </div>
              <p className="text-sm text-text-darkSecondary">{activeStep.reasoning}</p>
            </div>
          )}

          <div className="grid lg:grid-cols-2 gap-4">
            <div className="p-5 rounded-xl border border-border dark:border-border-dark bg-surface dark:bg-surface-dark">
              <h2 className="font-semibold text-text dark:text-text-darkPrimary mb-3">
                RCA Hypotheses
              </h2>
              {suspects.length === 0 ? (
                <div className="text-sm text-text-darkSecondary">No RCA suspects returned.</div>
              ) : (
                <div className="space-y-3">
                  {suspects.map((suspect) => (
                    <div
                      key={suspect.service}
                      className="p-3 rounded-lg border border-border dark:border-border-dark bg-background dark:bg-background-dark"
                    >
                      <div className="flex items-center justify-between">
                        <span className="font-semibold text-text dark:text-text-darkPrimary">
                          #{suspect.rank || '—'} {suspect.service}
                        </span>
                        <span className="text-xs text-text-darkSecondary">
                          ranking weight {number(suspect.hypothesis_score, 3)}
                        </span>
                      </div>
                      <div className="mt-1 text-xs text-text-darkTertiary">
                        uncertainty {number(suspect.uncertainty, 3)}
                      </div>
                    </div>
                  ))}
                  {alternatives.length > 0 && (
                    <div className="text-xs text-text-darkSecondary">
                      Alternatives: {alternatives.map((item) => item.service || item).join(', ')}
                    </div>
                  )}
                </div>
              )}
            </div>

            <div className="p-5 rounded-xl border border-border dark:border-border-dark bg-surface dark:bg-surface-dark">
              <h2 className="font-semibold text-text dark:text-text-darkPrimary mb-3">
                Beta Belief State
              </h2>
              {beliefs.length === 0 ? (
                <div className="text-sm text-text-darkSecondary">No belief updates recorded.</div>
              ) : (
                <div className="space-y-3">
                  {beliefs.map((hypothesis) => (
                    <div
                      key={hypothesis.service}
                      className="p-3 rounded-lg border border-border dark:border-border-dark bg-background dark:bg-background-dark"
                    >
                      <div className="flex items-center justify-between">
                        <span className="font-semibold text-text dark:text-text-darkPrimary">
                          {hypothesis.service}
                        </span>
                        <span className="text-xs px-2 py-0.5 rounded bg-accent-primary/10 text-accent-primary">
                          {hypothesis.status}
                        </span>
                      </div>
                      <div className="grid grid-cols-3 gap-2 mt-2 text-xs text-text-darkSecondary">
                        <div>
                          <div className="text-text-darkTertiary">RCA (uncal.)</div>
                          <div>{number(hypothesis.initial_score, 3)}</div>
                        </div>
                        <div>
                          <div className="text-text-darkTertiary">Posterior</div>
                          <div>{number(hypothesis.updated_belief, 3)}</div>
                        </div>
                        <div>
                          <div className="text-text-darkTertiary">95% CI</div>
                          <div>
                            [{number(hypothesis.belief_ci_low, 3)}, {number(hypothesis.belief_ci_high, 3)}]
                          </div>
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>

          {pre && post && evaluation && (
            <div className="p-5 rounded-xl border border-border dark:border-border-dark bg-surface dark:bg-surface-dark">
              <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
                <h2 className="font-semibold text-text dark:text-text-darkPrimary">
                  Pre- vs Post-Intervention Metrics (Step {selectedStepIdx + 1})
                </h2>
                <span className="text-xs text-text-darkSecondary">
                  verdict: {evaluation.verdict} · effectiveness {number(evaluation.effectiveness_score, 3)}
                </span>
              </div>
              <div className="grid grid-cols-2 md:grid-cols-4 gap-4 text-sm">
                <MetricPair
                  label="Offered load"
                  pre={`${number(pre.workload_rps, 1)} rps`}
                  post={`${number(post.workload_rps, 1)} rps`}
                />
                <MetricPair
                  label="Goodput"
                  pre={`${number(pre.goodput_rps, 2)} rps`}
                  post={`${number(post.goodput_rps, 2)} rps`}
                />
                <MetricPair
                  label="Critical success"
                  pre={percent(pre.critical_request_success_rate)}
                  post={percent(post.critical_request_success_rate)}
                />
                <MetricPair
                  label="p95 / p99 latency"
                  pre={`${number(pre.p95_latency_ms, 1)} / ${number(pre.p99_latency_ms, 1)} ms`}
                  post={`${number(post.p95_latency_ms, 1)} / ${number(post.p99_latency_ms, 1)} ms`}
                />
                <MetricPair
                  label="Error rate"
                  pre={percent(pre.error_rate)}
                  post={percent(post.error_rate)}
                />
                <MetricPair
                  label="Shed / rejected"
                  pre={`${pre.shed_requests ?? 0} / ${pre.rejected_requests ?? 0}`}
                  post={`${post.shed_requests ?? 0} / ${post.rejected_requests ?? 0}`}
                />
                <MetricPair
                  label="Goodput delta"
                  pre="—"
                  post={`${number(evaluation.goodput_delta_pct, 2)}%`}
                />
                <MetricPair
                  label="Collateral"
                  pre="—"
                  post={number(evaluation.collateral_impact, 3)}
                />
              </div>
              <div className="mt-3 text-xs text-text-darkTertiary">
                workload comparable: {String(evaluation.workload_comparable)} · latency-only artifact:{' '}
                {String(evaluation.latency_only_artifact)} · offered-rate drift:{' '}
                {percent(evaluation.workload_diff_ratio, 1)}
              </div>
            </div>
          )}

          <div className="p-5 rounded-xl border border-border dark:border-border-dark bg-surface dark:bg-surface-dark">
            <h2 className="font-semibold text-text dark:text-text-darkPrimary mb-4">
              Decision Timeline
            </h2>
            {steps.length === 0 ? (
              <div className="text-sm text-text-darkSecondary">No steps recorded.</div>
            ) : (
              <div className="border-l border-border dark:border-border-dark pl-5 space-y-4">
                {steps.map((step, idx) => (
                  <button
                    key={`${step.timestamp || 'step'}-${idx}`}
                    onClick={() => setSelectedStepIdx(idx)}
                    className={`w-full text-left relative p-3 rounded-lg border transition-colors ${
                      idx === selectedStepIdx
                        ? 'border-accent-primary bg-accent-primary/5'
                        : 'border-border dark:border-border-dark hover:bg-background dark:hover:bg-background-dark'
                    }`}
                  >
                    <div className="absolute -left-[27px] top-4 w-3 h-3 rounded-full bg-accent-primary" />
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="font-medium text-sm text-text dark:text-text-darkPrimary flex items-center gap-2">
                        <CheckCircle2 className="w-4 h-4 text-accent-primary" />
                        Iteration {idx + 1}: {step.selected_hypothesis?.service || 'N/A'} —{' '}
                        {step.selected_mitigation || 'none'}
                      </div>
                      <span
                        className={`px-2 py-0.5 text-xs font-semibold rounded border ${
                          DECISION_BADGE[step.decision] || DECISION_BADGE.ABSTAIN
                        }`}
                      >
                        {step.decision}
                      </span>
                    </div>
                    <p className="mt-1 text-xs text-text-darkSecondary">{step.reasoning}</p>
                  </button>
                ))}
              </div>
            )}
          </div>

          <div className="grid lg:grid-cols-2 gap-4">
            <Panel title="Cleanup & Restoration">
              <div className="text-sm text-text-darkSecondary">
                Verified: {cleanup?.verified ? 'yes' : 'no'}
              </div>
              {cleanup?.errors?.length > 0 ? (
                <ul className="mt-2 space-y-1 text-xs text-red-600 dark:text-red-400">
                  {cleanup.errors.map((item: string) => (
                    <li key={item}>{item}</li>
                  ))}
                </ul>
              ) : (
                <div className="mt-1 text-xs text-text-darkTertiary">
                  Mitigation configuration and injected fault were read back after restoration.
                </div>
              )}
              <pre className="mt-3 max-h-40 overflow-auto rounded bg-background dark:bg-background-dark p-2 text-xs text-text-darkSecondary">
                {JSON.stringify(cleanup?.verified_faults || {}, null, 2)}
              </pre>
            </Panel>

            <Panel title="Safety Events">
              <div className="text-sm text-text-darkSecondary">
                {(controlData.safety_events || []).length} event(s) recorded during this run.
              </div>
              <pre className="mt-3 max-h-40 overflow-auto rounded bg-background dark:bg-background-dark p-2 text-xs text-text-darkSecondary">
                {JSON.stringify(controlData.safety_events || [], null, 2)}
              </pre>
            </Panel>
          </div>
        </>
      )}

      {!controlData && !loading && (
        <div className="p-8 rounded-xl border border-border dark:border-border-dark bg-surface dark:bg-surface-dark text-center">
          <ShieldCheck className="w-8 h-8 text-accent-primary mx-auto mb-3" />
          <div className="font-semibold text-text dark:text-text-darkPrimary">
            No control run selected
          </div>
          <div className="mt-1 text-sm text-text-darkSecondary">
            Choose an experiment or run the isolated testbed loop to collect real pre/post telemetry.
          </div>
        </div>
      )}
    </div>
  );
}
