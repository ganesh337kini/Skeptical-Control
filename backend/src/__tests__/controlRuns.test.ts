import request from 'supertest';
import express from 'express';
import controlRunsRouter, { internalControlRunsRouter } from '../routes/controlRuns';

const app = express();
app.use(express.json({ limit: '2mb' }));
app.use('/api/control-runs', controlRunsRouter);
app.use('/internal', internalControlRunsRouter);

describe('Control-run routes', () => {
  const previousToken = process.env.INTERNAL_CONTROL_TOKEN;

  beforeAll(() => {
    process.env.INTERNAL_CONTROL_TOKEN = 'test-internal-token';
  });

  afterAll(() => {
    process.env.INTERNAL_CONTROL_TOKEN = previousToken;
  });

  it('rejects internal persistence without the shared token', async () => {
    const response = await request(app)
      .post('/internal/control-runs')
      .send({ experiment_id: 'exp-1', result: {} });

    expect(response.status).toBe(401);
  });

  it('rejects an internal persistence payload missing required fields', async () => {
    const response = await request(app)
      .post('/internal/control-runs')
      .set('Authorization', 'Bearer test-internal-token')
      .send({ experiment_id: 'exp-1' });

    expect(response.status).toBe(400);
    expect(response.body.error).toMatch(/required/);
  });

  it('requires an authenticated user to read control-run history', async () => {
    const response = await request(app).get('/api/control-runs');

    expect(response.status).toBe(401);
  });
});
