import { Background, Controls, MarkerType, ReactFlow, type Edge, type Node } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { useMemo } from "react";
import type { GraphPayload, ServiceHealth } from "../types/api";

const STATUS_COLOR: Record<string, string> = {
  ok: "var(--color-ok)",
  degraded: "var(--color-warn)",
  down: "var(--color-crit)",
  unreachable: "var(--color-crit)",
};

/** Layered layout: entrypoint left, then by call depth. Reflects the configured (real) edges. */
function layout(graph: GraphPayload): Record<string, { x: number; y: number }> {
  const depth: Record<string, number> = { [graph.entrypoint]: 0 };
  let changed = true;
  while (changed) {
    changed = false;
    for (const e of graph.edges) {
      if (depth[e.source] !== undefined && (depth[e.target] === undefined || depth[e.target] < depth[e.source] + 1)) {
        if ((depth[e.target] ?? -1) < depth[e.source] + 1 && depth[e.source] + 1 <= 4) {
          depth[e.target] = depth[e.source] + 1;
          changed = true;
        }
      }
    }
  }
  const columns: Record<number, string[]> = {};
  for (const n of graph.nodes) {
    const d = depth[n.id] ?? 0;
    (columns[d] ??= []).push(n.id);
  }
  const pos: Record<string, { x: number; y: number }> = {};
  for (const [d, ids] of Object.entries(columns)) {
    ids.forEach((id, i) => {
      pos[id] = { x: Number(d) * 230, y: i * 90 + (Number(d) === 0 ? 90 : 0) };
    });
  }
  return pos;
}

export function DependencyGraph({
  graph,
  health,
  height = 320,
  highlight,
}: {
  graph: GraphPayload;
  health?: Record<string, ServiceHealth | null | undefined>;
  height?: number;
  highlight?: string;
}) {
  const { nodes, edges } = useMemo(() => {
    const pos = layout(graph);
    const nodes: Node[] = graph.nodes.map((n) => {
      const status = n.kind === "datastore" ? undefined : health?.[n.id]?.status;
      const border = status ? (STATUS_COLOR[status] ?? "var(--color-line-strong)") : "var(--color-line-strong)";
      return {
        id: n.id,
        position: pos[n.id] ?? { x: 0, y: 0 },
        data: {
          label: (
            <div className="text-left">
              <div className="text-[12px] font-semibold text-ink-1">{n.label}</div>
              <div className="text-[10px] text-ink-3">{n.kind === "datastore" ? n.description : status ?? n.kind}</div>
            </div>
          ),
        },
        style: {
          background: n.id === highlight ? "var(--color-surface-3)" : "var(--color-surface-2)",
          border: `1px solid ${border}`,
          borderLeft: `3px solid ${border}`,
          borderRadius: 6,
          padding: "6px 10px",
          width: 170,
          color: "var(--color-ink-1)",
        },
        draggable: true,
        connectable: false,
      };
    });
    const edges: Edge[] = graph.edges.map((e) => ({
      id: `${e.source}->${e.target}`,
      source: e.source,
      target: e.target,
      label: e.protocol === "http" ? e.operation : e.protocol,
      animated: !e.sync,
      style: { stroke: e.sync ? "var(--color-line-strong)" : "var(--color-series-2)", strokeDasharray: e.sync ? undefined : "4 3" },
      labelStyle: { fill: "var(--color-ink-3)", fontSize: 9 },
      labelBgStyle: { fill: "var(--color-surface-1)" },
      markerEnd: { type: MarkerType.ArrowClosed, color: "var(--color-ink-3)", width: 14, height: 14 },
    }));
    return { nodes, edges };
  }, [graph, health, highlight]);

  return (
    <div style={{ height }} className="rounded border border-line bg-surface-0">
      <ReactFlow
        nodes={nodes}
        edges={edges}
        fitView
        fitViewOptions={{ padding: 0.15 }}
        proOptions={{ hideAttribution: true }}
        nodesConnectable={false}
        colorMode="dark"
      >
        <Background color="var(--color-line)" gap={20} />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  );
}
