import { useMemo } from "react";
import { ReactFlow, Handle, Position, MarkerType, type Edge, type Node, type NodeProps } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import type { Task } from "../api";

const AGENT_LABEL: Record<string, string> = {
  intake: "Intake",
  shortage_intel: "Shortage intel",
  evidence: "Evidence",
  safety: "Safety",
  verifier: "Verifier",
  supply: "Supply",
  comms: "Comms",
  human: "Pharmacist",
  dispatch: "Dispatch",
};

type PData = { task: Task; changed: boolean; gateOpen: boolean };

function PlanNode({ data }: NodeProps<Node<PData>>) {
  const t = data.task;
  const cls = ["pnode", t.status, t.agent === "human" ? "human" : "", data.changed ? "changed" : "", data.gateOpen ? "gate-open" : ""].join(" ");
  return (
    <div className={cls} title={t.note || t.result || ""}>
      <Handle type="target" position={Position.Left} />
      <div className="pt">{t.title}</div>
      <div className="pa">
        <span>{AGENT_LABEL[t.agent] || t.agent}</span>
        <span>{t.status === "running" ? (t.agent === "human" ? "waiting" : "running") : t.status}</span>
      </div>
      <Handle type="source" position={Position.Right} />
    </div>
  );
}

const nodeTypes = { p: PlanNode };

export function PlanGraph({ plan, changed, gateTask }: { plan: Task[]; changed: string[]; gateTask?: string }) {
  const { nodes, edges } = useMemo(() => {
    const depth: Record<string, number> = {};
    const byId = Object.fromEntries(plan.map((t) => [t.id, t]));
    const d = (id: string, seen = new Set<string>()): number => {
      if (depth[id] !== undefined) return depth[id];
      if (seen.has(id)) return 0;
      seen.add(id);
      const deps = (byId[id]?.depends_on || []).filter((x) => byId[x]);
      depth[id] = deps.length ? Math.max(...deps.map((x) => d(x, seen))) + 1 : 0;
      return depth[id];
    };
    plan.forEach((t) => d(t.id));
    const lanes: Record<number, number> = {};
    const maxDepth = Math.max(0, ...Object.values(depth));
    const perRow = maxDepth >= 8 ? Math.ceil((maxDepth + 1) / 2) : maxDepth + 1;
    const lanesPerRow = Math.max(1, ...Object.values(depth).map((d) => plan.filter((t) => depth[t.id] === d).length));
    const nodes: Node<PData>[] = plan.map((t) => {
      const d = depth[t.id];
      const lane = (lanes[d] = (lanes[d] ?? -1) + 1);
      const row = Math.floor(d / perRow);
      const col = d % perRow;
      return {
        id: t.id,
        type: "p",
        position: { x: col * 176, y: 30 + row * (lanesPerRow * 62 + 18) + lane * 62 },
        data: { task: t, changed: changed.includes(t.id), gateOpen: gateTask === t.id },
        draggable: false,
        selectable: false,
      };
    });
    const edges: Edge[] = plan.flatMap((t) =>
      t.depends_on
        .filter((x) => byId[x])
        .map((dep) => ({
          id: `${dep}-${t.id}`,
          source: dep,
          target: t.id,
          animated: t.status === "running",
          type: "smoothstep",
          markerEnd: { type: MarkerType.ArrowClosed, width: 14, height: 14 },
          style: { strokeWidth: 1.4 },
        })),
    );
    return { nodes, edges };
  }, [plan, changed, gateTask]);

  return (
    <div className="plan-band">
      <div className="plan-label">Task plan</div>
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        fitView
        fitViewOptions={{ padding: 0.08, maxZoom: 1 }}
        minZoom={0.35}
        maxZoom={1.4}
        nodesConnectable={false}
        proOptions={{ hideAttribution: true }}
        panOnScroll
      />
    </div>
  );
}
