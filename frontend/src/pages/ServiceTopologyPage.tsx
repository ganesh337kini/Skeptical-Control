import { useQuery } from '@tanstack/react-query';
import { useParams, Link } from 'react-router-dom';
import ReactFlow, {
  Node,
  Edge,
  Background,
  Controls,
  MiniMap,
  useNodesState,
  useEdgesState,
  BackgroundVariant,
  Handle,
  Position,
  NodeProps,
} from 'reactflow';
import 'reactflow/dist/style.css';
import { useEffect, useMemo } from 'react';
import { ArrowLeft, Database, Globe, Server, Cpu, Boxes } from 'lucide-react';
import api from '../lib/api';
import { fetchInventory, type ProjectInventory } from '../lib/projectServices';

const iconMap: Record<string, any> = {
  database: Database,
  application: Server,
  cache: Cpu,
  proxy: Globe,
  message_queue: Boxes,
};

const typeColors: Record<string, string> = {
  database: 'border-blue-500/50',
  cache: 'border-orange-500/50',
  proxy: 'border-green-500/50',
  application: 'border-accent-primary/50',
  message_queue: 'border-purple-500/50',
};

function CustomNode({ data }: NodeProps) {
  const Icon = iconMap[data.type as string] || Server;
  const border = typeColors[data.type as string] || typeColors.application;
  return (
    <div className={`px-4 py-2 bg-surface-dark border ${border} rounded-lg shadow-lg min-w-[160px]`}>
      <Handle type="target" position={Position.Left} />
      <div className="flex items-center gap-2">
        <Icon className="w-4 h-4 text-accent-primary shrink-0" />
        <div>
          <div className="text-sm font-medium text-text-darkPrimary">{data.label}</div>
          <div className="text-[10px] text-text-darkTertiary">
            {data.subtitle}
            {data.health ? ` · ${data.health}` : ''}
          </div>
        </div>
      </div>
      <Handle type="source" position={Position.Right} />
    </div>
  );
}

const nodeTypes = { custom: CustomNode };

// Layer services by longest dependency path so upstream deps sit left.
function layoutServices(inventory: ProjectInventory) {
  const names = inventory.services.map(s => s.name);
  const deps = inventory.dependencies.filter(d => d.type === 'depends_on');
  const depth = new Map<string, number>();
  const visit = (n: string, seen: Set<string>): number => {
    if (depth.has(n)) return depth.get(n)!;
    if (seen.has(n)) return 0;
    seen.add(n);
    const ups = deps.filter(d => d.to === n).map(d => d.from);
    const d = ups.length ? 1 + Math.max(...ups.map(u => visit(u, seen))) : 0;
    depth.set(n, d);
    return d;
  };
  names.forEach(n => visit(n, new Set()));

  const layers = new Map<number, string[]>();
  for (const n of names) {
    const d = depth.get(n) ?? 0;
    if (!layers.has(d)) layers.set(d, []);
    layers.get(d)!.push(n);
  }
  const byName = new Map(inventory.services.map(s => [s.name, s]));
  const positions = new Map<string, { x: number; y: number }>();
  const sortedLayers = [...layers.entries()].sort((a, b) => a[0] - b[0]);
  const maxCount = Math.max(...sortedLayers.map(([, v]) => v.length), 1);
  sortedLayers.forEach(([, layerNames], li) => {
    layerNames.forEach((name, i) => {
      positions.set(name, {
        x: li * 240,
        y: (i - (layerNames.length - 1) / 2) * 90 + (maxCount * 45),
      });
    });
  });
  return { positions, byName };
}

export default function ServiceTopologyPage() {
  const { id } = useParams<{ id: string }>();

  const { data: project, isLoading: projectLoading } = useQuery({
    queryKey: ['project', id],
    queryFn: async () => (await api.get(`/api/projects/${id}`)).data.project,
  });

  const { data: inventory, isLoading: invLoading, error } = useQuery({
    queryKey: ['project-inventory', id],
    queryFn: () => fetchInventory(id!),
    enabled: !!id,
    refetchInterval: 10000,
  });

  const [nodes, setNodes, onNodesChange] = useNodesState([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState([]);

  const layout = useMemo(() => (inventory ? layoutServices(inventory) : null), [inventory]);

  useEffect(() => {
    if (!inventory || !layout) return;
    const serviceNodes: Node[] = inventory.services.map(svc => {
      const pos = layout.positions.get(svc.name) || { x: 0, y: 0 };
      const c = svc.container;
      const subtitle = [
        svc.service_type,
        svc.port ? `:${svc.port}` : null,
        c ? (c.health || c.status) : 'not running',
      ].filter(Boolean).join(' · ');
      return {
        id: svc.name,
        type: 'custom',
        position: pos,
        data: {
          label: svc.name,
          type: svc.service_type,
          subtitle,
          health: c?.health || undefined,
        },
      };
    });

    const serviceEdges: Edge[] = inventory.dependencies.map((d, i) => ({
      id: `e-${d.from}-${d.to}-${d.type}-${i}`,
      source: d.from,
      target: d.to,
      animated: d.type === 'depends_on',
      style: d.type === 'env_reference'
        ? { stroke: '#71717a', strokeDasharray: '4 4' }
        : undefined,
      label: d.type === 'env_reference' ? 'env ref' : undefined,
      labelStyle: { fontSize: 10, fill: '#a1a1aa' },
    }));

    setNodes(serviceNodes);
    setEdges(serviceEdges);
  }, [inventory, layout, setNodes, setEdges]);

  if (projectLoading || invLoading) {
    return <div className="p-8"><div className="h-96 bg-surface-dark border border-border-dark rounded-xl animate-pulse" /></div>;
  }

  if (!project) {
    return <div className="p-8"><div className="text-center text-text-darkSecondary">Project not found</div></div>;
  }

  const envRunning = inventory?.environment.running;
  const hasDeps = (inventory?.dependencies.length ?? 0) > 0;

  return (
    <div className="p-8 h-screen flex flex-col">
      <div className="mb-4 flex items-center justify-between">
        <Link
          to={`/projects/${id}`}
          className="flex items-center gap-2 text-sm text-text-darkSecondary dark:text-text-darkSecondary hover:text-text dark:hover:text-text-darkPrimary"
        >
          <ArrowLeft className="w-4 h-4" />
          Back to Project
        </Link>
        <div>
          <h1 className="text-2xl font-bold text-text dark:text-text-darkPrimary">Service Topology</h1>
          <p className="text-xs text-text-darkTertiary">
            {inventory ? `${inventory.service_count} discovered services` : 'Loading…'}
            {envRunning ? ' · environment running' : ' · environment stopped'}
          </p>
        </div>
        <div className="w-32" />
      </div>

      {!hasDeps && inventory && (
        <div className="mb-3 text-sm text-text-darkSecondary">
          Dependency information unavailable — showing discovered services without edges.
        </div>
      )}
      {inventory?.dependency_note && hasDeps && (
        <div className="mb-3 text-xs text-text-darkTertiary">{inventory.dependency_note}</div>
      )}

      <div className="flex-1 bg-surface dark:bg-surface-dark border border-border dark:border-border-dark rounded-xl overflow-hidden">
        {nodes.length > 0 ? (
          <ReactFlow
            nodes={nodes}
            edges={edges}
            onNodesChange={onNodesChange}
            onEdgesChange={onEdgesChange}
            nodeTypes={nodeTypes}
            fitView
          >
            <Controls />
            <MiniMap />
            <Background variant={BackgroundVariant.Dots} color="#71717a" gap={16} />
          </ReactFlow>
        ) : (
          <div className="h-full flex items-center justify-center text-text-darkSecondary">
            {error ? 'Failed to load service inventory' : 'No services discovered — upload a project with a Docker Compose file.'}
          </div>
        )}
      </div>
    </div>
  );
}
