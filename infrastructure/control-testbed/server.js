'use strict';

/*
 * Skeptical Control — isolated mitigation testbed.
 *
 * Two containers share this program:
 *   ROLE=gateway   entry point, proxies /api/checkout to the downstream service
 *   ROLE=backend   downstream workload service
 *
 * The program uses only the Node.js standard library so it can be built
 * offline. It exposes:
 *   /health                     liveness (never controlled / never shed)
 *   /api/checkout (gateway)     real request path
 *   /api/work (backend)         real downstream request path
 *   /__control/config           GET / PUT runtime configuration
 *   /__control/reset            POST restore defaults
 *   /__control/fault            GET / POST real fault injection
 *   /__control/metrics          live counters + latency samples + resources
 *   /__control/history          config/fault application audit
 *
 * Runtime mitigations are enforced here, in the isolated application, not in
 * Prometheus or the dashboard.
 */

const http = require('http');
const os = require('os');
const { URL } = require('url');

const ROLE = (process.env.ROLE || 'gateway').toLowerCase();
const PORT = Number(process.env.PORT || 8080);
const SERVICE_NAME = process.env.SERVICE_NAME || ROLE;
const ENVIRONMENT_MODE = (process.env.ENVIRONMENT_MODE || 'isolated').toLowerCase();
const BACKEND_URL = process.env.BACKEND_URL || 'http://backend:8080';
const CONTROL_TOKEN = process.env.CONTROL_TOKEN || '';
const DOWNSTREAM_TIMEOUT_MS = Number(process.env.DOWNSTREAM_TIMEOUT_MS || 2500);
const MEMORY_LIMIT_BYTES = Number(process.env.MEMORY_LIMIT_BYTES || 512 * 1024 * 1024);
const CONCURRENCY_QUEUE_TIMEOUT_MS = Number(process.env.CONCURRENCY_QUEUE_TIMEOUT_MS || 2500);

if (ROLE !== 'gateway' && ROLE !== 'backend') {
  throw new Error(`Unsupported ROLE=${ROLE}`);
}

const DEFAULT_CONFIG = Object.freeze({
  traffic_shedding: {
    enabled: false,
    shed_percentage: 0,
    target_priority: 'low',
    preserve_critical: true,
    expires_at: null,
  },
  retry_control: {
    enabled: false,
    max_retries: 3,
    backoff_ms: 50,
    jitter_ms: 10,
  },
  concurrency_control: {
    enabled: false,
    max_concurrent_requests: 200,
    queue_limit: 100,
    preserve_critical_capacity: true,
  },
});

const DEFAULT_FAULT = Object.freeze({
  mode: 'none',
  latency_ms: 0,
  error_rate: 0,
  capacity: 1000,
  jitter_ms: 0,
});

function deepCopy(value) {
  return JSON.parse(JSON.stringify(value));
}

function nowIso() {
  return new Date().toISOString();
}

function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

function numberOr(value, fallback) {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

const state = {
  config: deepCopy(DEFAULT_CONFIG),
  configRevision: 0,
  configAppliedAt: nowIso(),
  history: [],
  fault: deepCopy(DEFAULT_FAULT),
  metrics: {
    requests_total: 0,
    success_total: 0,
    error_total: 0,
    rejected_total: 0,
    critical_requests_total: 0,
    critical_success_total: 0,
    critical_error_total: 0,
    low_requests_total: 0,
    low_success_total: 0,
    shed_total: 0,
    concurrency_rejected_total: 0,
    queue_timeout_total: 0,
    retried_total: 0,
    downstream_calls_total: 0,
    downstream_success_total: 0,
    downstream_failure_total: 0,
  },
  latencySamples: [],
  inFlight: 0,
  concurrencyQueue: [],
  capacityActive: 0,
  capacityQueue: [],
  lastCpuUsage: process.cpuUsage(),
  lastCpuAt: process.hrtime.bigint(),
};

function recordEvent(event, details) {
  state.history.push({ at: nowIso(), event, details });
  if (state.history.length > 500) state.history.shift();
}

function validateConfig(input) {
  const errors = [];
  if (!input || typeof input !== 'object' || Array.isArray(input)) {
    return { errors: ['config must be an object'] };
  }
  const cfg = deepCopy(DEFAULT_CONFIG);
  for (const section of Object.keys(DEFAULT_CONFIG)) {
    if (input[section] === undefined) continue;
    if (!input[section] || typeof input[section] !== 'object') {
      errors.push(`${section} must be an object`);
      continue;
    }
    cfg[section] = { ...cfg[section], ...input[section] };
  }

  const shed = cfg.traffic_shedding;
  shed.enabled = Boolean(shed.enabled);
  shed.shed_percentage = clamp(numberOr(shed.shed_percentage, 0), 0, 100);
  shed.target_priority = shed.target_priority === 'critical' ? 'critical' : 'low';
  shed.preserve_critical = shed.preserve_critical !== false;
  if (shed.enabled && !shed.expires_at) {
    shed.expires_at = new Date(Date.now() + 60_000).toISOString();
  }
  if (shed.expires_at && Number.isNaN(Date.parse(shed.expires_at))) {
    errors.push('traffic_shedding.expires_at must be an ISO timestamp or null');
  }
  if (shed.enabled && shed.target_priority === 'critical' && shed.preserve_critical) {
    errors.push('traffic_shedding cannot target critical traffic while preserving critical traffic');
  }

  const retry = cfg.retry_control;
  retry.enabled = Boolean(retry.enabled);
  retry.max_retries = clamp(Math.trunc(numberOr(retry.max_retries, 3)), 0, 10);
  retry.backoff_ms = clamp(Math.trunc(numberOr(retry.backoff_ms, 50)), 0, 5000);
  retry.jitter_ms = clamp(Math.trunc(numberOr(retry.jitter_ms, 10)), 0, 1000);

  const conc = cfg.concurrency_control;
  conc.enabled = Boolean(conc.enabled);
  conc.max_concurrent_requests = clamp(Math.trunc(numberOr(conc.max_concurrent_requests, 200)), 1, 2000);
  conc.queue_limit = clamp(Math.trunc(numberOr(conc.queue_limit, 100)), 0, 2000);
  conc.preserve_critical_capacity = conc.preserve_critical_capacity !== false;

  return { config: cfg, errors };
}

function validateFault(input) {
  const errors = [];
  const fault = deepCopy(DEFAULT_FAULT);
  if (input && typeof input === 'object') {
    for (const key of Object.keys(DEFAULT_FAULT)) {
      if (input[key] !== undefined) fault[key] = input[key];
    }
  }
  fault.mode = String(fault.mode || 'none');
  if (!['none', 'slow', 'error', 'overload', 'unavailable'].includes(fault.mode)) {
    errors.push('fault.mode must be one of none, slow, error, overload, unavailable');
  }
  fault.latency_ms = clamp(Math.trunc(numberOr(fault.latency_ms, 0)), 0, 30_000);
  fault.error_rate = clamp(numberOr(fault.error_rate, 0), 0, 1);
  fault.capacity = clamp(Math.trunc(numberOr(fault.capacity, 1000)), 1, 2000);
  fault.jitter_ms = clamp(Math.trunc(numberOr(fault.jitter_ms, 0)), 0, 5000);
  if (fault.mode === 'slow' && fault.latency_ms === 0) fault.latency_ms = 250;
  if (fault.mode === 'error' && fault.error_rate === 0) fault.error_rate = 0.25;
  if (fault.mode === 'overload' && fault.capacity === 1000) fault.capacity = 4;
  if (fault.mode === 'unavailable') fault.error_rate = 1;
  return { fault, errors };
}

function expireTrafficShedding() {
  const shed = state.config.traffic_shedding;
  if (!shed.enabled || !shed.expires_at) return false;
  if (Date.parse(shed.expires_at) > Date.now()) return false;
  shed.enabled = false;
  shed.shed_percentage = 0;
  state.configRevision += 1;
  state.configAppliedAt = nowIso();
  recordEvent('traffic_shedding_expired', { expires_at: shed.expires_at, revision: state.configRevision });
  return true;
}

function shouldShed(priority) {
  const shed = state.config.traffic_shedding;
  if (!shed.enabled) return false;
  if (expireTrafficShedding()) return false;
  if (shed.preserve_critical && priority === 'critical') return false;
  if (shed.target_priority !== priority) return false;
  return Math.random() * 100 < shed.shed_percentage;
}

function concurrencyLimitFor(priority) {
  const conc = state.config.concurrency_control;
  if (!conc.enabled) return Infinity;
  if (conc.preserve_critical_capacity && priority !== 'critical') {
    const reserve = Math.max(1, Math.ceil(conc.max_concurrent_requests * 0.2));
    return Math.max(0, conc.max_concurrent_requests - reserve);
  }
  return conc.max_concurrent_requests;
}

function releaseConcurrency() {
  state.inFlight = Math.max(0, state.inFlight - 1);
  drainConcurrencyQueue();
}

function drainConcurrencyQueue() {
  if (!state.config.concurrency_control.enabled) {
    while (state.concurrencyQueue.length > 0) {
      const entry = state.concurrencyQueue.shift();
      if (!entry.settled) {
        entry.settled = true;
        clearTimeout(entry.timer);
        state.inFlight += 1;
        entry.resolve({ ok: true, release: releaseConcurrency });
      }
    }
    state.inFlight = 0;
    return;
  }
  for (let index = 0; index < state.concurrencyQueue.length; ) {
    const entry = state.concurrencyQueue[index];
    if (entry.settled) {
      state.concurrencyQueue.splice(index, 1);
      continue;
    }
    if (state.inFlight < concurrencyLimitFor(entry.priority)) {
      state.concurrencyQueue.splice(index, 1);
      entry.settled = true;
      clearTimeout(entry.timer);
      state.inFlight += 1;
      entry.resolve({ ok: true, release: releaseConcurrency });
      continue;
    }
    index += 1;
  }
}

function acquireConcurrency(priority) {
  const conc = state.config.concurrency_control;
  if (!conc.enabled) return Promise.resolve({ ok: true, release: () => {} });
  if (state.inFlight < concurrencyLimitFor(priority)) {
    state.inFlight += 1;
    return Promise.resolve({ ok: true, release: releaseConcurrency });
  }
  if (conc.queue_limit <= 0) {
    return Promise.resolve({ ok: false, reason: 'concurrency_limit' });
  }
  if (state.concurrencyQueue.length >= conc.queue_limit) {
    return Promise.resolve({ ok: false, reason: 'concurrency_queue_full' });
  }
  return new Promise((resolve) => {
    const entry = { priority, settled: false, timer: null, resolve };
    entry.timer = setTimeout(() => {
      if (entry.settled) return;
      entry.settled = true;
      const index = state.concurrencyQueue.indexOf(entry);
      if (index >= 0) state.concurrencyQueue.splice(index, 1);
      resolve({ ok: false, reason: 'concurrency_queue_timeout' });
    }, CONCURRENCY_QUEUE_TIMEOUT_MS);
    state.concurrencyQueue.push(entry);
  });
}

function acquireCapacity() {
  const fault = state.fault;
  if (state.capacityActive < fault.capacity) {
    state.capacityActive += 1;
    return Promise.resolve(releaseCapacity);
  }
  if (state.capacityQueue.length >= 5000) {
    return Promise.reject(new Error('capacity_queue_full'));
  }
  return new Promise((resolve) => {
    state.capacityQueue.push(() => {
      state.capacityActive += 1;
      resolve(releaseCapacity);
    });
  });
}

function releaseCapacity() {
  state.capacityActive = Math.max(0, state.capacityActive - 1);
  const fault = state.fault;
  while (state.capacityActive < fault.capacity && state.capacityQueue.length > 0) {
    const next = state.capacityQueue.shift();
    next();
  }
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function recordLatency(latencyMs) {
  state.latencySamples.push({ at: Date.now(), latency_ms: latencyMs });
  if (state.latencySamples.length > 10_000) state.latencySamples.shift();
}

function percentile(values, p) {
  if (values.length === 0) return 0;
  const sorted = [...values].sort((a, b) => a - b);
  const index = Math.min(sorted.length - 1, Math.max(0, Math.ceil((p / 100) * sorted.length) - 1));
  return sorted[index];
}

function metricsSnapshot() {
  const now = process.hrtime.bigint();
  const usage = process.cpuUsage();
  const elapsedMicros = Number(now - state.lastCpuAt) / 1000;
  const cpuDelta = (usage.user - state.lastCpuUsage.user) + (usage.system - state.lastCpuUsage.system);
  const cpu = elapsedMicros > 0 ? clamp(cpuDelta / elapsedMicros / Math.max(1, os.cpus().length), 0, 1) : 0;
  state.lastCpuUsage = usage;
  state.lastCpuAt = now;
  const rss = process.memoryUsage().rss;
  const latencies = state.latencySamples.map((sample) => sample.latency_ms);
  const downstreamTotal = state.metrics.downstream_calls_total;
  return {
    service: SERVICE_NAME,
    role: ROLE,
    environment_mode: ENVIRONMENT_MODE,
    captured_at: nowIso(),
    config_revision: state.configRevision,
    config: deepCopy(state.config),
    fault: deepCopy(state.fault),
    counters: deepCopy(state.metrics),
    resources: {
      cpu_utilization: Number(cpu.toFixed(4)),
      memory_utilization: Number(clamp(rss / MEMORY_LIMIT_BYTES, 0, 1).toFixed(4)),
      rss_bytes: rss,
    },
    runtime: {
      in_flight: state.inFlight,
      concurrency_queue_length: state.concurrencyQueue.length,
      capacity_active: state.capacityActive,
      capacity_queue_length: state.capacityQueue.length,
    },
    latency_ms: {
      count: latencies.length,
      p50: percentile(latencies, 50),
      p95: percentile(latencies, 95),
      p99: percentile(latencies, 99),
      max: latencies.length ? Math.max(...latencies) : 0,
    },
    downstream_health: {
      calls: downstreamTotal,
      success_ratio: downstreamTotal ? state.metrics.downstream_success_total / downstreamTotal : 1,
    },
  };
}

function priorityOf(req) {
  return String(req.headers['x-priority'] || 'low').toLowerCase() === 'critical' ? 'critical' : 'low';
}

function trackRequest(req, res, priority, startedAt) {
  res.once('finish', () => {
    const latency = Number(process.hrtime.bigint() - startedAt) / 1e6;
    recordLatency(latency);
    const m = state.metrics;
    m.requests_total += 1;
    if (priority === 'critical') m.critical_requests_total += 1;
    else m.low_requests_total += 1;
    const status = res.statusCode;
    if (status >= 200 && status < 400) {
      m.success_total += 1;
      if (priority === 'critical') m.critical_success_total += 1;
      else m.low_success_total += 1;
    } else if (status === 429 || status === 503) {
      m.rejected_total += 1;
      if (status === 429) m.shed_total += 1;
      else m.concurrency_rejected_total += 1;
      m.error_total += 1;
      if (priority === 'critical') m.critical_error_total += 1;
    } else {
      m.error_total += 1;
      if (priority === 'critical') m.critical_error_total += 1;
      if (status === 504) m.queue_timeout_total += 1;
    }
  });
}

function sendJson(res, status, body, extraHeaders = {}) {
  const payload = JSON.stringify(body);
  res.writeHead(status, {
    'content-type': 'application/json',
    'content-length': Buffer.byteLength(payload),
    'x-service': SERVICE_NAME,
    ...extraHeaders,
  });
  res.end(payload);
}

async function handleCheckout(req, res, priority) {
  const startedAt = process.hrtime.bigint();
  trackRequest(req, res, priority, startedAt);

  if (shouldShed(priority)) {
    return sendJson(res, 429, { service: SERVICE_NAME, error: 'shed', priority }, { 'retry-after': '1' });
  }

  const admission = await acquireConcurrency(priority);
  if (!admission.ok) {
    return sendJson(res, 503, { service: SERVICE_NAME, error: admission.reason, priority }, { 'retry-after': '1' });
  }

  try {
    const retryCfg = state.config.retry_control;
    const maxRetries = retryCfg.enabled ? retryCfg.max_retries : 3;
    const backoff = retryCfg.enabled ? retryCfg.backoff_ms : 50;
    const jitter = retryCfg.enabled ? retryCfg.jitter_ms : 10;
    let lastStatus = 504;
    let lastBody = { service: SERVICE_NAME, error: 'downstream_timeout' };

    for (let attempt = 0; attempt <= maxRetries; attempt += 1) {
      if (attempt > 0) {
        state.metrics.retried_total += 1;
        const wait = backoff + Math.floor(Math.random() * (jitter + 1));
        if (wait > 0) await sleep(wait);
      }
      state.metrics.downstream_calls_total += 1;
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), DOWNSTREAM_TIMEOUT_MS);
      try {
        const response = await fetch(`${BACKEND_URL}/api/work`, {
          method: 'GET',
          headers: {
            'x-priority': priority,
            'x-request-id': String(req.headers['x-request-id'] || `${Date.now()}-${Math.random()}`),
          },
          signal: controller.signal,
        });
        clearTimeout(timer);
        lastStatus = response.status;
        lastBody = await response.json().catch(() => ({ service: SERVICE_NAME, error: 'bad_downstream_body' }));
        if (response.ok) {
          state.metrics.downstream_success_total += 1;
          return sendJson(res, 200, { service: SERVICE_NAME, downstream: lastBody, attempts: attempt + 1 });
        }
        state.metrics.downstream_failure_total += 1;
        if (response.status < 500) break;
      } catch (error) {
        clearTimeout(timer);
        state.metrics.downstream_failure_total += 1;
        lastStatus = error.name === 'AbortError' ? 504 : 502;
        lastBody = { service: SERVICE_NAME, error: error.name === 'AbortError' ? 'downstream_timeout' : 'downstream_unavailable' };
      }
    }

    return sendJson(res, lastStatus, { ...lastBody, service: SERVICE_NAME, attempts: maxRetries + 1 });
  } finally {
    admission.release();
  }
}

async function handleWork(req, res, priority) {
  const startedAt = process.hrtime.bigint();
  trackRequest(req, res, priority, startedAt);

  if (shouldShed(priority)) {
    return sendJson(res, 429, { service: SERVICE_NAME, error: 'shed', priority }, { 'retry-after': '1' });
  }

  const admission = await acquireConcurrency(priority);
  if (!admission.ok) {
    return sendJson(res, 503, { service: SERVICE_NAME, error: admission.reason, priority }, { 'retry-after': '1' });
  }

  let releaseSlot = null;
  try {
    releaseSlot = await acquireCapacity();
  } catch (error) {
    admission.release();
    return sendJson(res, 503, { service: SERVICE_NAME, error: error.message, priority });
  }

  try {
    const fault = state.fault;
    if (fault.mode === 'unavailable') {
      return sendJson(res, 503, { service: SERVICE_NAME, error: 'unavailable' });
    }
    const delay = fault.latency_ms + Math.floor(Math.random() * (fault.jitter_ms + 1));
    if (delay > 0) await sleep(delay);
    if (Math.random() < fault.error_rate) {
      return sendJson(res, 500, { service: SERVICE_NAME, error: 'injected_fault' });
    }
    return sendJson(res, 200, { service: SERVICE_NAME, ok: true, priority, processed_at: nowIso() });
  } finally {
    if (releaseSlot) releaseSlot();
    admission.release();
  }
}

function controlAuthorized(req, res) {
  if (ENVIRONMENT_MODE !== 'isolated') {
    sendJson(res, 403, { error: 'control API disabled outside isolated environments', environment_mode: ENVIRONMENT_MODE });
    return false;
  }
  if (CONTROL_TOKEN && req.headers['x-control-token'] !== CONTROL_TOKEN) {
    sendJson(res, 401, { error: 'invalid control token' });
    return false;
  }
  return true;
}

async function readBody(req) {
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > 1024 * 1024) throw new Error('body too large');
    chunks.push(chunk);
  }
  if (chunks.length === 0) return {};
  return JSON.parse(Buffer.concat(chunks).toString('utf8'));
}

async function handleControl(req, res, pathname) {
  if (!controlAuthorized(req, res)) return;

  if (req.method === 'GET' && pathname === '/__control/config') {
    return sendJson(res, 200, {
      service: SERVICE_NAME,
      role: ROLE,
      environment_mode: ENVIRONMENT_MODE,
      config: deepCopy(state.config),
      defaults: deepCopy(DEFAULT_CONFIG),
      revision: state.configRevision,
      applied_at: state.configAppliedAt,
    });
  }

  if (req.method === 'PUT' && pathname === '/__control/config') {
    let body;
    try {
      body = await readBody(req);
    } catch (error) {
      return sendJson(res, 400, { error: error.message });
    }
    const { config, errors } = validateConfig(body.config && typeof body.config === 'object' ? body.config : body);
    if (errors.length > 0) return sendJson(res, 400, { error: 'invalid_config', details: errors });
    const previous = deepCopy(state.config);
    state.config = config;
    state.configRevision += 1;
    state.configAppliedAt = nowIso();
    recordEvent('config_applied', { previous, applied: deepCopy(config), revision: state.configRevision });
    return sendJson(res, 200, {
      service: SERVICE_NAME,
      status: 'applied',
      previous_config: previous,
      applied_config: deepCopy(config),
      revision: state.configRevision,
      applied_at: state.configAppliedAt,
    });
  }

  if (req.method === 'POST' && pathname === '/__control/reset') {
    const previous = deepCopy(state.config);
    state.config = deepCopy(DEFAULT_CONFIG);
    state.fault = deepCopy(DEFAULT_FAULT);
    state.configRevision += 1;
    state.configAppliedAt = nowIso();
    state.concurrencyQueue.forEach((entry) => {
      if (!entry.settled) {
        entry.settled = true;
        clearTimeout(entry.timer);
        entry.resolve({ ok: false, reason: 'config_reset' });
      }
    });
    state.concurrencyQueue = [];
    state.inFlight = 0;
    state.capacityActive = 0;
    state.capacityQueue = [];
    recordEvent('config_reset', { previous, revision: state.configRevision });
    return sendJson(res, 200, {
      service: SERVICE_NAME,
      status: 'restored',
      previous_config: previous,
      restored_config: deepCopy(state.config),
      fault: deepCopy(state.fault),
      revision: state.configRevision,
    });
  }

  if (req.method === 'GET' && pathname === '/__control/fault') {
    return sendJson(res, 200, { service: SERVICE_NAME, fault: deepCopy(state.fault) });
  }

  if (req.method === 'POST' && pathname === '/__control/fault') {
    let body;
    try {
      body = await readBody(req);
    } catch (error) {
      return sendJson(res, 400, { error: error.message });
    }
    const { fault, errors } = validateFault(body.fault && typeof body.fault === 'object' ? body.fault : body);
    if (errors.length > 0) return sendJson(res, 400, { error: 'invalid_fault', details: errors });
    const previous = deepCopy(state.fault);
    state.fault = fault;
    recordEvent('fault_injected', { previous, applied: deepCopy(fault) });
    return sendJson(res, 200, { service: SERVICE_NAME, status: 'injected', previous_fault: previous, fault: deepCopy(state.fault) });
  }

  if (req.method === 'POST' && pathname === '/__control/fault/reset') {
    const previous = deepCopy(state.fault);
    state.fault = deepCopy(DEFAULT_FAULT);
    state.capacityActive = 0;
    state.capacityQueue = [];
    recordEvent('fault_cleared', { previous });
    return sendJson(res, 200, { service: SERVICE_NAME, status: 'cleared', previous_fault: previous, fault: deepCopy(state.fault) });
  }

  if (req.method === 'POST' && pathname === '/__control/metrics/reset') {
    const previous = deepCopy(state.metrics);
    state.metrics = {
      requests_total: 0,
      success_total: 0,
      error_total: 0,
      rejected_total: 0,
      critical_requests_total: 0,
      critical_success_total: 0,
      critical_error_total: 0,
      low_requests_total: 0,
      low_success_total: 0,
      shed_total: 0,
      concurrency_rejected_total: 0,
      queue_timeout_total: 0,
      retried_total: 0,
      downstream_calls_total: 0,
      downstream_success_total: 0,
      downstream_failure_total: 0,
    };
    state.latencySamples = [];
    state.lastCpuUsage = process.cpuUsage();
    state.lastCpuAt = process.hrtime.bigint();
    recordEvent('metrics_reset', { previous_requests: previous.requests_total });
    return sendJson(res, 200, {
      service: SERVICE_NAME,
      status: 'reset',
      metrics: deepCopy(state.metrics),
      latency_samples: 0,
    });
  }

  if (req.method === 'GET' && pathname === '/__control/metrics') {
    return sendJson(res, 200, metricsSnapshot());
  }

  if (req.method === 'GET' && pathname === '/__control/history') {
    return sendJson(res, 200, { service: SERVICE_NAME, history: deepCopy(state.history) });
  }

  return sendJson(res, 404, { error: 'unknown control endpoint' });
}

const server = http.createServer(async (req, res) => {
  try {
    const url = new URL(req.url, `http://${req.headers.host || 'localhost'}`);
    const pathname = url.pathname;

    if (pathname === '/health') {
      return sendJson(res, 200, { service: SERVICE_NAME, role: ROLE, status: 'healthy', environment_mode: ENVIRONMENT_MODE, at: nowIso() });
    }

    if (pathname.startsWith('/__control/')) {
      return await handleControl(req, res, pathname);
    }

    if (req.method !== 'GET') {
      return sendJson(res, 405, { error: 'method not allowed' });
    }

    const priority = priorityOf(req);
    if (ROLE === 'gateway' && (pathname === '/api/checkout' || pathname === '/')) {
      expireTrafficShedding();
      return await handleCheckout(req, res, priority);
    }
    if (ROLE === 'backend' && (pathname === '/api/work' || pathname === '/')) {
      return await handleWork(req, res, priority);
    }

    return sendJson(res, 404, { service: SERVICE_NAME, error: 'not_found', path: pathname });
  } catch (error) {
    try {
      sendJson(res, 500, { error: 'internal_error', detail: String(error && error.message ? error.message : error) });
    } catch {
      // socket already closed
    }
  }
});

server.keepAliveTimeout = 5000;
server.headersTimeout = 10_000;
server.listen(PORT, '0.0.0.0', () => {
  console.log(`${SERVICE_NAME} (${ROLE}) listening on :${PORT} environment=${ENVIRONMENT_MODE}`);
});

for (const signal of ['SIGTERM', 'SIGINT']) {
  process.on(signal, () => {
    server.close(() => process.exit(0));
    setTimeout(() => process.exit(0), 2000).unref();
  });
}
