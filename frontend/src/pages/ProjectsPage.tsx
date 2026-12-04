import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import EmptyState from '../components/EmptyState';
import LoadingSkeleton from '../components/LoadingSkeleton';
import StatusIndicator from '../components/StatusIndicator';
import { FolderOpen, Upload, Square } from 'lucide-react';
import api from '../lib/api';

const ACTIVE_ENV_STATUSES = new Set(['running', 'starting', 'stopping', 'degraded']);

export default function ProjectsPage() {
  const queryClient = useQueryClient();
  const { data: projects, isLoading } = useQuery({
    queryKey: ['projects'],
    queryFn: async () => {
      const response = await api.get('/api/projects');
      return response.data.projects;
    },
  });

  const stopMutation = useMutation({
    mutationFn: async (projectId: string) => {
      const response = await api.post(`/api/environments/${projectId}/stop`);
      return response.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['projects'] });
    },
  });

  return (
    <div className="p-8">
      <div className="flex items-center justify-between mb-8">
        <div>
          <h1 className="text-2xl font-bold text-text dark:text-text-darkPrimary mb-2">Projects</h1>
          <p className="text-text-darkSecondary dark:text-text-darkSecondary">Manage your microservices projects</p>
        </div>
        <Link
          to="/projects/upload"
          className="flex items-center gap-2 px-4 py-2 bg-accent-primary hover:bg-accent-primaryHover text-white rounded-lg font-medium transition-colors"
        >
          <Upload className="w-4 h-4" />
          Upload Project
        </Link>
      </div>
      {stopMutation.isError && (
        <div className="mb-4 p-3 rounded-lg bg-red-50 dark:bg-red-900/20 text-red-700 dark:text-red-300 text-sm">
          Failed to stop environment: {(stopMutation.error as any)?.response?.data?.error || 'unknown error'}
        </div>
      )}

      {isLoading ? (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6">
          {[1, 2, 3, 4, 5, 6].map((i) => (
            <LoadingSkeleton key={i} className="h-48" />
          ))}
        </div>
      ) : projects && projects.length > 0 ? (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6">
          {projects.map((project: any) => {
            const envActive = ACTIVE_ENV_STATUSES.has(project.environment_status);
            return (
              <div
                key={project.id}
                className="bg-surface dark:bg-surface-dark border border-border dark:border-border-dark rounded-xl p-6 hover:border-accent-primary transition-colors relative"
              >
                <Link to={`/projects/${project.id}`} className="block">
                  <div className="flex items-start justify-between mb-4">
                    <div className="p-2 bg-accent-primary/10 rounded-lg">
                      <FolderOpen className="w-5 h-5 text-accent-primary" />
                    </div>
                    <div className="flex items-center gap-2">
                      {project.environment_status && (
                        <StatusIndicator status={project.environment_status} />
                      )}
                      <StatusIndicator status={project.status || 'uploaded'} />
                    </div>
                  </div>
                  <h3 className="font-semibold text-text dark:text-text-darkPrimary mb-2">{project.name}</h3>
                  <p className="text-sm text-text-darkSecondary dark:text-text-darkSecondary mb-4 line-clamp-2">
                    {project.description || 'No description provided'}
                  </p>
                  <div className="text-xs text-text-darkTertiary">
                    Uploaded {new Date(project.created_at).toLocaleDateString()}
                  </div>
                </Link>
                {envActive && (
                  <button
                    onClick={() => {
                      if (window.confirm(`Stop the running environment for "${project.name}"? Its containers will be removed.`)) {
                        stopMutation.mutate(project.id);
                      }
                    }}
                    disabled={stopMutation.isPending}
                    className="mt-4 w-full flex items-center justify-center gap-2 px-3 py-2 rounded-lg bg-red-600 hover:bg-red-700 disabled:opacity-50 text-white text-sm font-medium transition-colors"
                  >
                    <Square className="w-4 h-4" />
                    {stopMutation.isPending ? 'Stopping...' : 'Stop Environment'}
                  </button>
                )}
                {project.environment_status === 'failed' && project.environment_last_error && (
                  <div className="mt-3 text-xs text-red-600 dark:text-red-400 line-clamp-2" title={project.environment_last_error}>
                    Last start failed: {project.environment_last_error}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      ) : (
        <EmptyState
          icon={FolderOpen}
          title="No projects yet"
          description="Upload your first microservices project to get started"
          action={{
            label: 'Upload Project',
            onClick: () => (window.location.href = '/projects/upload'),
          }}
        />
      )}
    </div>
  );
}
