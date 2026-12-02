import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import api from '../lib/api';
import SkepticalControlPage from '../pages/SkepticalControlPage';

vi.mock('../lib/api', () => {
  const request = vi.fn();
  return { default: { request } };
});

const requestMock = vi.mocked(api.request);

const realControl = {
  final_decision: 'ROLLBACK',
  final_reasoning: 'Traffic shedding reduced goodput under a comparable workload.',
  iterations: 1,
  selected_hypothesis: {
    service: 'backend',
    updated_belief: 0.184,
    belief_ci_low: 0,
    belief_ci_high: 0.4819,
  },
  selected_mitigation: 'traffic_shedding',
  intervention_parameters: { shed_percentage: 10 },
  updated_belief_state: [
    {
      service: 'backend',
      initial_score: 0,
      updated_belief: 0.184,
      belief_ci_low: 0,
      belief_ci_high: 0.4819,
      status: 'refuted',
    },
  ],
  rca: {
    suspects: [
      {
        service: 'backend',
        rank: 1,
        hypothesis_score: 0,
        uncertainty: 1,
      },
    ],
    alternative_hypotheses: [],
  },
  steps: [
    {
      timestamp: '2026-12-02T12:10:45Z',
      decision: 'ROLLBACK',
      reasoning: 'Critical traffic was preserved, but goodput dropped.',
      selected_hypothesis: { service: 'backend' },
      selected_mitigation: 'traffic_shedding',
      observed_outcome: {
        pre_metrics: {
          workload_rps: 20,
          goodput_rps: 18.84,
          critical_request_success_rate: 1,
          p95_latency_ms: 375.18,
          p99_latency_ms: 398.16,
          error_rate: 0,
          shed_requests: 0,
          rejected_requests: 0,
        },
        post_metrics: {
          workload_rps: 20,
          goodput_rps: 16.02,
          critical_request_success_rate: 1,
          p95_latency_ms: 360.01,
          p99_latency_ms: 383.19,
          error_rate: 0.15,
          shed_requests: 15,
          rejected_requests: 0,
        },
        evaluation: {
          verdict: 'harmful',
          effectiveness_score: 0.2746,
          goodput_delta_pct: -4.64,
          collateral_impact: 0.2,
          workload_comparable: true,
          latency_only_artifact: false,
          workload_diff_ratio: 0,
        },
      },
    },
  ],
  cleanup: { verified: true, errors: [], verified_faults: { backend: { mode: 'none' } } },
  persistence: { enabled: true, id: 'persisted-run-1' },
  fault: { requested: { target_service: 'backend', mode: 'slow' } },
  safety_events: [],
  rollback_status: { rolled_back: true, reason: 'Harmful intervention' },
};

function mockApi(control = realControl) {
  requestMock.mockImplementation(async (config: any) => {
    if (config.url === '/api/research/experiments' && config.method !== 'post') {
      return { data: { experiments: [{ id: 'exp-1', name: 'Real incident', status: 'control_rollback' }] } };
    }
    if (config.url === '/api/research/experiments/exp-1/control') {
      return { data: { control, rca: control.rca, emergency_stop_active: false } };
    }
    if (config.url === '/api/research/experiments' && config.method === 'post') {
      return { data: { id: 'exp-new', name: 'New incident', status: 'created' } };
    }
    if (config.url === '/api/research/experiments/exp-new/control/run') {
      return { data: { control, rca: control.rca } };
    }
    if (config.url === '/api/research/experiments/exp-new/control') {
      return { data: { control, rca: control.rca, emergency_stop_active: false } };
    }
    throw new Error(`Unexpected request: ${config.method || 'get'} ${config.url}`);
  });
}

describe('SkepticalControlPage', () => {
  beforeEach(() => {
    requestMock.mockReset();
  });

  it('renders only RCA and belief data returned by the API', async () => {
    mockApi();
    render(<SkepticalControlPage />);

    expect(await screen.findByText('Saved')).toBeInTheDocument();
    expect(screen.getByText('traffic_shedding')).toBeInTheDocument();
    expect(screen.getByText('Verified')).toBeInTheDocument();
    expect(screen.getAllByText(/backend/).length).toBeGreaterThan(0);
    expect(screen.queryByText('web')).not.toBeInTheDocument();
    expect(screen.queryByText('db')).not.toBeInTheDocument();
  });

  it('submits real fault, workload, and action settings without hard-coded suspects', async () => {
    mockApi();
    const user = userEvent.setup();
    render(<SkepticalControlPage />);

    await screen.findByText(/Run Control Loop/);
    await user.click(screen.getByRole('button', { name: /Run Control Loop/ }));

    await waitFor(() => {
      const runCall = requestMock.mock.calls.find(
        ([config]) => config.url === '/api/research/experiments/exp-1/control/run'
      );
      expect(runCall).toBeTruthy();
    });

    const runConfig = requestMock.mock.calls.find(
      ([config]) => config.url === '/api/research/experiments/exp-1/control/run'
    )?.[0] as any;

    expect(runConfig.data.fault.target_service).toBe('backend');
    expect(runConfig.data.fault.latency_ms).toBe(350);
    expect(runConfig.data.workload.target_rps).toBe(20);
    expect(runConfig.data.available_actions).toEqual([
      'traffic_shedding',
      'retry_control',
      'concurrency_control',
    ]);
    expect(runConfig.data.rca_suspects).toBeUndefined();
    expect(runConfig.data.service_priorities).toBeUndefined();
  });
});
