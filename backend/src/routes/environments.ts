import { Router, Response } from 'express';
import { EnvironmentModel, CreateEnvironmentInput } from '../models/Environment';
import { authenticate, AuthRequest } from '../middleware/auth';
import { ProjectModel } from '../models/Project';
import axios from 'axios';

const router = Router();

const RESEARCH_ENGINE_URL = process.env.RESEARCH_ENGINE_URL || 'http://localhost:8000';
// Image builds for uploaded projects can take several minutes.
const START_TIMEOUT_MS = parseInt(process.env.ENVIRONMENT_START_TIMEOUT_MS || '420000', 10);

router.use(authenticate);

function engineErrorMessage(error: unknown): string {
  if (axios.isAxiosError(error)) {
    const detail = error.response?.data?.detail;
    if (typeof detail === 'string' && detail) return detail;
    if (error.response?.data?.error) return String(error.response.data.error);
    if (error.code === 'ECONNABORTED' || error.code === 'ECONNREFUSED') {
      return `Research engine unreachable: ${error.message}`;
    }
    return error.message;
  }
  return error instanceof Error ? error.message : String(error);
}

async function getOwnedProject(req: AuthRequest, res: Response) {
  const project = await ProjectModel.findById(req.params.projectId);
  if (!project) {
    res.status(404).json({ error: 'Project not found' });
    return null;
  }
  if (project.user_id !== req.userId) {
    res.status(403).json({ error: 'Access denied' });
    return null;
  }
  return project;
}

router.post('/:projectId/start', async (req: AuthRequest, res: Response, next) => {
  try {
    const project = await getOwnedProject(req, res);
    if (!project) return;

    const environments = await EnvironmentModel.findByProjectId(req.params.projectId);
    const latest = environments[0];
    if (latest && (latest.status === 'running' || latest.status === 'starting' || latest.status === 'stopping')) {
      res.status(409).json({ error: `Environment is already ${latest.status}`, environment: latest });
      return;
    }

    // Record the attempt up-front so the UI can show STARTING and failures
    // are persisted instead of silently disappearing.
    const input: CreateEnvironmentInput = { project_id: req.params.projectId };
    const environment = await EnvironmentModel.create(input);
    await EnvironmentModel.updateStatus(environment.id, 'starting');

    try {
      const response = await axios.post(
        `${RESEARCH_ENGINE_URL}/api/environments/start`,
        { project_id: req.params.projectId, upload_path: project.upload_path },
        { headers: { 'Content-Type': 'application/json' }, timeout: START_TIMEOUT_MS }
      );

      await EnvironmentModel.updateDetails(environment.id, {
        workspace_path: response.data.workspace_path,
        docker_compose_project: response.data.docker_compose_project,
        container_ids: response.data.container_ids || undefined,
        resource_limits: response.data.resource_limits || undefined,
      });
      const running = await EnvironmentModel.markRunning(environment.id);
      res.status(201).json({ environment: running });
    } catch (startError) {
      const message = engineErrorMessage(startError);
      const failed = await EnvironmentModel.updateStatus(environment.id, 'failed', message);
      res.status(502).json({ error: message, environment: failed });
    }
  } catch (error) {
    next(error);
  }
});

router.get('/:projectId/status', async (req: AuthRequest, res: Response, next) => {
  try {
    const project = await getOwnedProject(req, res);
    if (!project) return;

    const environments = await EnvironmentModel.findByProjectId(req.params.projectId);
    let latest = environments[0];

    if (!latest) {
      res.json({ status: 'not_created' });
      return;
    }

    // Get live status from research engine
    let liveStatus: any = null;
    try {
      const response = await axios.get(
        `${RESEARCH_ENGINE_URL}/api/environments/${latest.docker_compose_project || latest.id}/status`,
        { timeout: 10000 }
      );
      liveStatus = response.data;
    } catch {
      liveStatus = null;
    }

    // Reconcile: an env we believe is running whose containers are gone is
    // stopped; partially-up containers are degraded.
    if ((latest.status === 'running' || latest.status === 'degraded' || latest.status === 'starting') && liveStatus) {
      if (liveStatus.status === 'stopped') {
        latest = await EnvironmentModel.updateStatus(latest.id, 'stopped');
      } else if (liveStatus.status === 'failed' || liveStatus.status === 'error') {
        const reason = liveStatus.reason || liveStatus.error || 'Environment failed';
        latest = await EnvironmentModel.updateStatus(latest.id, 'failed', reason);
      } else if (liveStatus.status === 'degraded' && latest.status !== 'degraded') {
        latest = await EnvironmentModel.updateStatus(latest.id, 'degraded');
      } else if (liveStatus.status === 'running' && latest.status === 'degraded') {
        latest = await EnvironmentModel.updateStatus(latest.id, 'running');
      }
    }

    res.json({ environment: latest, liveStatus });
  } catch (error) {
    next(error);
  }
});

router.post('/:projectId/stop', async (req: AuthRequest, res: Response, next) => {
  try {
    const project = await getOwnedProject(req, res);
    if (!project) return;

    const environments = await EnvironmentModel.findByProjectId(req.params.projectId);
    const latest = environments[0];

    if (!latest) {
      res.status(404).json({ error: 'No environment found' });
      return;
    }

    if (latest.status === 'stopped' || latest.status === 'failed') {
      res.json({ environment: latest });
      return;
    }

    await EnvironmentModel.updateStatus(latest.id, 'stopping');

    // Ask the engine to remove this project's containers/networks/volumes.
    // The engine scopes cleanup by compose-project labels, so only resources
    // belonging to this environment are touched.
    let warning: string | null = null;
    try {
      await axios.post(
        `${RESEARCH_ENGINE_URL}/api/environments/${latest.docker_compose_project || latest.id}/stop`,
        {},
        { timeout: 90000 }
      );
    } catch (stopError) {
      warning = `Engine cleanup reported an issue: ${engineErrorMessage(stopError)}`;
    }

    const stopped = await EnvironmentModel.updateStatus(latest.id, 'stopped', warning);
    res.json({ environment: stopped, warning });
  } catch (error) {
    next(error);
  }
});

router.get('/:projectId/logs', async (req: AuthRequest, res: Response, next) => {
  try {
    const project = await getOwnedProject(req, res);
    if (!project) return;

    const environments = await EnvironmentModel.findByProjectId(req.params.projectId);
    const latest = environments[0];

    if (!latest) {
      res.status(404).json({ error: 'No environment found' });
      return;
    }

    const response = await axios.get(
      `${RESEARCH_ENGINE_URL}/api/environments/${latest.docker_compose_project || latest.id}/logs`,
      { timeout: 30000 }
    );
    res.json(response.data);
  } catch (error) {
    next(error);
  }
});

export default router;
