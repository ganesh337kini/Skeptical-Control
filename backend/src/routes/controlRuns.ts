import { Router, Request, Response } from 'express';
import crypto from 'crypto';
import pool from '../config/database';
import { authenticate, AuthRequest } from '../middleware/auth';

const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

function internalAuthorization(req: Request): { ok: boolean; error?: string } {
  const expected = process.env.INTERNAL_CONTROL_TOKEN || '';
  if (!expected) {
    return { ok: false, error: 'INTERNAL_CONTROL_TOKEN is not configured' };
  }
  const header = req.headers.authorization || '';
  const provided = header.startsWith('Bearer ') ? header.slice(7) : '';
  const expectedBuffer = Buffer.from(expected);
  const providedBuffer = Buffer.from(provided);
  if (
    expectedBuffer.length !== providedBuffer.length ||
    !crypto.timingSafeEqual(expectedBuffer, providedBuffer)
  ) {
    return { ok: false, error: 'invalid internal control token' };
  }
  return { ok: true };
}

function numeric(value: unknown, fallback = 0): number {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function isoOrNull(value: unknown): string | null {
  if (typeof value !== 'string' || !value) return null;
  const parsed = Date.parse(value);
  return Number.isNaN(parsed) ? null : new Date(parsed).toISOString();
}

export const internalControlRunsRouter = Router();

internalControlRunsRouter.post('/control-runs', async (req: Request, res: Response, next) => {
  const auth = internalAuthorization(req);
  if (!auth.ok) {
    res.status(auth.error?.includes('not configured') ? 503 : 401).json({ error: auth.error });
    return;
  }

  const payload = req.body || {};
  if (!payload.experiment_id || !payload.result) {
    res.status(400).json({ error: 'experiment_id and result are required' });
    return;
  }

  const client = await pool.connect();
  try {
    await client.query('BEGIN');
    const userId =
      typeof payload.user_id === 'string' && UUID_PATTERN.test(payload.user_id)
        ? payload.user_id
        : null;
    const runValues = [
      String(payload.experiment_id),
      payload.experiment_name || null,
      userId,
      payload.environment_mode || 'isolated',
      payload.status || 'completed',
      payload.final_decision || null,
      payload.selected_service || null,
      payload.selected_mitigation || null,
      payload.run_payload || {},
      payload.result,
      isoOrNull(payload.started_at),
      isoOrNull(payload.completed_at) || new Date().toISOString()
    ];

    const runResult = await client.query(
      `INSERT INTO control_runs (
         experiment_id, experiment_name, user_id, environment_mode, status,
         final_decision, selected_service, selected_mitigation, run_payload,
         result, started_at, completed_at
       ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)
       ON CONFLICT (experiment_id) DO UPDATE SET
         experiment_name = EXCLUDED.experiment_name,
         user_id = COALESCE(EXCLUDED.user_id, control_runs.user_id),
         environment_mode = EXCLUDED.environment_mode,
         status = EXCLUDED.status,
         final_decision = EXCLUDED.final_decision,
         selected_service = EXCLUDED.selected_service,
         selected_mitigation = EXCLUDED.selected_mitigation,
         run_payload = EXCLUDED.run_payload,
         result = EXCLUDED.result,
         started_at = EXCLUDED.started_at,
         completed_at = EXCLUDED.completed_at,
         updated_at = now()
       RETURNING id`,
      runValues
    );
    const runId = runResult.rows[0].id as string;

    await client.query('DELETE FROM control_run_steps WHERE run_id = $1', [runId]);
    await client.query('DELETE FROM control_run_beliefs WHERE run_id = $1', [runId]);
    await client.query('DELETE FROM control_run_metrics WHERE run_id = $1', [runId]);
    await client.query('DELETE FROM control_run_safety_events WHERE run_id = $1', [runId]);

    const steps = Array.isArray(payload.steps) ? payload.steps : [];
    for (let index = 0; index < steps.length; index += 1) {
      const step = steps[index] || {};
      const selected = step.selected_hypothesis || {};
      await client.query(
        `INSERT INTO control_run_steps
           (run_id, step_index, decision, hypothesis_service, mitigation, result)
         VALUES ($1,$2,$3,$4,$5,$6)`,
        [
          runId,
          index,
          step.decision || 'UNKNOWN',
          selected.service || null,
          step.selected_mitigation || null,
          step
        ]
      );

      const observed = step.observed_outcome || {};
      for (const phase of ['pre_metrics', 'post_metrics']) {
        if (observed[phase]) {
          await client.query(
            `INSERT INTO control_run_metrics
               (run_id, step_index, phase, source, metrics, captured_at)
             VALUES ($1,$2,$3,$4,$5,$6)`,
            [
              runId,
              index,
              phase === 'pre_metrics' ? 'pre' : 'post',
              observed[phase].source || 'real-testbed-workload',
              observed[phase],
              isoOrNull(observed[phase].observed_at)
            ]
          );
        }
      }
    }

    if (payload.result.pre_workload?.metrics) {
      const pre = payload.result.pre_workload;
      await client.query(
        `INSERT INTO control_run_metrics
           (run_id, step_index, phase, source, metrics, captured_at)
         VALUES ($1,$2,$3,$4,$5,$6)`,
        [
          runId,
          null,
          'baseline',
          pre.metrics.source || 'real-testbed-workload',
          pre.metrics,
          isoOrNull(pre.completed_at)
        ]
      );
    }

    const beliefs = Array.isArray(payload.beliefs) ? payload.beliefs : [];
    for (const belief of beliefs) {
      await client.query(
        `INSERT INTO control_run_beliefs
           (run_id, service, alpha, beta, mean, ci_low, ci_high, status,
            belief_history, observed_outcomes)
         VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)`,
        [
          runId,
          belief.service,
          numeric(belief.alpha, 1),
          numeric(belief.beta, 1),
          numeric(belief.updated_belief),
          numeric(belief.belief_ci_low),
          numeric(belief.belief_ci_high, 1),
          belief.status || 'untested',
          JSON.stringify(belief.belief_history || []),
          JSON.stringify(belief.observed_outcomes || [])
        ]
      );
    }

    const safetyEvents = Array.isArray(payload.safety_events) ? payload.safety_events : [];
    for (const event of safetyEvents) {
      await client.query(
        `INSERT INTO control_run_safety_events (run_id, at, kind, reason, details)
         VALUES ($1,$2,$3,$4,$5)`,
        [
          runId,
          isoOrNull(event.at),
          event.kind || event.event || 'unknown',
          event.reason || null,
          event.details || {}
        ]
      );
    }

    await client.query('COMMIT');
    res.status(200).json({
      id: runId,
      experiment_id: payload.experiment_id,
      status: payload.status || 'completed',
      persisted: true,
      steps: steps.length,
      beliefs: beliefs.length,
      safety_events: safetyEvents.length
    });
  } catch (error) {
    await client.query('ROLLBACK').catch(() => undefined);
    next(error);
  } finally {
    client.release();
  }
});

export const controlRunsRouter = Router();
controlRunsRouter.use(authenticate);

controlRunsRouter.get('/', async (req: AuthRequest, res: Response, next) => {
  try {
    const result = await pool.query(
      `SELECT id, experiment_id, experiment_name, environment_mode, status,
              final_decision, selected_service, selected_mitigation,
              started_at, completed_at, created_at
       FROM control_runs
       WHERE user_id = $1
       ORDER BY created_at DESC
       LIMIT 50`,
      [req.userId]
    );
    res.json({ runs: result.rows });
  } catch (error) {
    next(error);
  }
});

controlRunsRouter.get('/:id', async (req: AuthRequest, res: Response, next) => {
  try {
    if (!UUID_PATTERN.test(req.params.id)) {
      res.status(400).json({ error: 'Invalid control run id' });
      return;
    }
    const run = await pool.query(
      `SELECT * FROM control_runs WHERE id = $1 AND user_id = $2`,
      [req.params.id, req.userId]
    );
    if (run.rows.length === 0) {
      res.status(404).json({ error: 'Control run not found' });
      return;
    }
    const runId = run.rows[0].id;
    const [steps, beliefs, metrics, safetyEvents] = await Promise.all([
      pool.query(
        'SELECT * FROM control_run_steps WHERE run_id = $1 ORDER BY step_index',
        [runId]
      ),
      pool.query(
        'SELECT * FROM control_run_beliefs WHERE run_id = $1 ORDER BY service',
        [runId]
      ),
      pool.query(
        `SELECT * FROM control_run_metrics
         WHERE run_id = $1 ORDER BY step_index NULLS FIRST, phase`,
        [runId]
      ),
      pool.query(
        'SELECT * FROM control_run_safety_events WHERE run_id = $1 ORDER BY at',
        [runId]
      )
    ]);
    res.json({
      run: run.rows[0],
      steps: steps.rows,
      beliefs: beliefs.rows,
      metrics: metrics.rows,
      safety_events: safetyEvents.rows
    });
  } catch (error) {
    next(error);
  }
});

export default controlRunsRouter;
