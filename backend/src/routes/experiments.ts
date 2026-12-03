import { Router, Request, Response, NextFunction } from 'express';
import pool from '../config/database';
import { authenticate } from '../middleware/auth';

const router = Router();

// Allow internal research-engine calls with shared header or authenticated users
router.use((req: Request, res: Response, next: NextFunction) => {
  if (req.headers['x-internal-research-engine'] === 'true') {
    next();
    return;
  }
  authenticate(req as any, res, next);
});

router.post('/experiments', async (req: Request, res: Response, next: NextFunction) => {
  try {
    const b = req.body;
    const query = `
      INSERT INTO research_experiments (
        id, project_id, application_version, scenario, algorithm, fault_type,
        target_service, corruption_level, random_seed, status,
        fault_config, workload_config, controller_config,
        rca_ranking, corrupted_ranking, corruption_config,
        raw_metrics, aggregated_metrics, intervention_history,
        belief_history, safety_events, final_outcome, batch_id
      ) VALUES (
        $1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20,$21,$22,$23
      )
      ON CONFLICT (id) DO UPDATE SET
        status = EXCLUDED.status,
        aggregated_metrics = EXCLUDED.aggregated_metrics,
        final_outcome = EXCLUDED.final_outcome,
        updated_at = NOW()
      RETURNING *
    `;
    const values = [
      b.id,
      b.project_id || 'testbed',
      b.application_version || '1.0.0',
      b.scenario,
      b.algorithm,
      b.fault_type || 'none',
      b.target_service || null,
      Number(b.corruption_level || 0),
      Number(b.random_seed || 42),
      b.status || 'completed',
      JSON.stringify(b.fault_config || {}),
      JSON.stringify(b.workload_config || {}),
      JSON.stringify(b.controller_config || {}),
      JSON.stringify(b.rca_ranking || []),
      JSON.stringify(b.corrupted_ranking || []),
      JSON.stringify(b.corruption_config || {}),
      JSON.stringify(b.raw_metrics || {}),
      JSON.stringify(b.aggregated_metrics || {}),
      JSON.stringify(b.intervention_history || []),
      JSON.stringify(b.belief_history || []),
      JSON.stringify(b.safety_events || []),
      JSON.stringify(b.final_outcome || {}),
      b.batch_id || null,
    ];
    const result = await pool.query(query, values);
    res.status(201).json(result.rows[0]);
  } catch (err) {
    next(err);
  }
});

router.get('/experiments', async (req: Request, res: Response, next: NextFunction) => {
  try {
    const conditions: string[] = [];
    const params: any[] = [];
    const { algorithm, scenario, fault_type, target_service, corruption_level, batch_id } = req.query;

    if (algorithm) { params.push(algorithm); conditions.push(`algorithm = $${params.length}`); }
    if (scenario) { params.push(scenario); conditions.push(`scenario = $${params.length}`); }
    if (fault_type) { params.push(fault_type); conditions.push(`fault_type = $${params.length}`); }
    if (target_service) { params.push(target_service); conditions.push(`target_service = $${params.length}`); }
    if (corruption_level !== undefined && corruption_level !== '') {
      params.push(Number(corruption_level));
      conditions.push(`corruption_level = $${params.length}`);
    }
    if (batch_id) { params.push(batch_id); conditions.push(`batch_id = $${params.length}`); }

    const where = conditions.length > 0 ? `WHERE ${conditions.join(' AND ')}` : '';
    const result = await pool.query(
      `SELECT * FROM research_experiments ${where} ORDER BY created_at DESC LIMIT 1000`,
      params
    );
    res.json({ experiments: result.rows, count: result.rows.length });
  } catch (err) {
    next(err);
  }
});

router.get('/experiments/:id', async (req: Request, res: Response, next: NextFunction) => {
  try {
    const result = await pool.query('SELECT * FROM research_experiments WHERE id = $1', [req.params.id]);
    if (result.rows.length === 0) {
      res.status(404).json({ error: 'Experiment not found' });
      return;
    }
    res.json(result.rows[0]);
  } catch (err) {
    next(err);
  }
});

router.get('/export/json', async (_req: Request, res: Response, next: NextFunction) => {
  try {
    const result = await pool.query('SELECT * FROM research_experiments ORDER BY created_at DESC');
    res.setHeader('Content-Disposition', 'attachment; filename="skeptical_control_experiments.json"');
    res.json({ exported_at: new Date().toISOString(), count: result.rows.length, experiments: result.rows });
  } catch (err) {
    next(err);
  }
});

router.get('/export/csv', async (_req: Request, res: Response, next: NextFunction) => {
  try {
    const result = await pool.query('SELECT * FROM research_experiments ORDER BY created_at DESC');
    const headers = [
      'id', 'scenario', 'algorithm', 'fault_type', 'target_service', 'corruption_level',
      'random_seed', 'status', 'goodput_rps', 'critical_success_rate', 'p95_latency_ms',
      'p99_latency_ms', 'error_rate', 'recovery_time_s', 'harmful_intervention',
      'rollback_triggered', 'interventions_count', 'rejected_requests', 'final_decision',
    ];
    const rows = result.rows.map((r: any) => {
      const m = r.aggregated_metrics || {};
      const o = r.final_outcome || {};
      return [
        r.id, r.scenario, r.algorithm, r.fault_type, r.target_service || '',
        r.corruption_level, r.random_seed, r.status,
        m.goodput_rps ?? '', m.critical_request_success_rate ?? '', m.p95_latency_ms ?? '',
        m.p99_latency_ms ?? '', m.error_rate ?? '', m.recovery_time_seconds ?? '',
        m.harmful_intervention ?? '', m.rollback_triggered ?? '',
        m.interventions_count ?? '', m.rejected_requests ?? '', o.final_decision ?? '',
      ].join(',');
    });
    const csv = [headers.join(','), ...rows].join('\n');
    res.setHeader('Content-Type', 'text/csv');
    res.setHeader('Content-Disposition', 'attachment; filename="skeptical_control_experiments.csv"');
    res.send(csv);
  } catch (err) {
    next(err);
  }
});

router.post('/batches', async (req: Request, res: Response, next: NextFunction) => {
  try {
    const b = req.body;
    const result = await pool.query(
      `INSERT INTO research_batches (id, name, status, config, summary, statistical_analysis)
       VALUES ($1,$2,$3,$4,$5,$6)
       ON CONFLICT (id) DO UPDATE SET
         status = EXCLUDED.status,
         summary = EXCLUDED.summary,
         statistical_analysis = EXCLUDED.statistical_analysis,
         updated_at = NOW()
       RETURNING *`,
      [
        b.id,
        b.name || 'Research Batch',
        b.status || 'completed',
        JSON.stringify(b.config || {}),
        JSON.stringify(b.summary || {}),
        JSON.stringify(b.statistical_analysis || {}),
      ]
    );
    res.status(201).json(result.rows[0]);
  } catch (err) {
    next(err);
  }
});

router.get('/batches', async (_req: Request, res: Response, next: NextFunction) => {
  try {
    const result = await pool.query('SELECT * FROM research_batches ORDER BY created_at DESC LIMIT 100');
    res.json({ batches: result.rows });
  } catch (err) {
    next(err);
  }
});

export default router;
