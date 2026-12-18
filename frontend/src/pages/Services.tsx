import { useSearchParams } from "react-router-dom";
import { DependencyGraph } from "../components/DependencyGraph";
import { TimeSeriesChart } from "../components/charts";
import { Badge, Button, ErrorState, LoadingState, PageHeader, Panel, StatusPill, Table, td } from "../components/ui";
import { fmtMetric, metricLabel } from "../format";
import { useApi } from "../hooks/useApi";
import type { GraphPayload, MetricsSummary, ServiceItem, ServiceSeries } from "../types/api";

const RANGES = [15, 30, 60, 180];
const CHART_GROUPS: Array<{ title: string; metrics: string[]; unitMetric: string }> = [
  { title: "Latency", metrics: ["latency_p50", "latency_p95", "latency_p99"], unitMetric: "latency_p95" },
  { title: "Request rate", metrics: ["request_rate"], unitMetric: "request_rate" },
  { title: "Error rate", metrics: ["error_rate"], unitMetric: "error_rate" },
  { title: "Memory (RSS)", metrics: ["memory_rss"], unitMetric: "memory_rss" },
  { title: "DB pool utilisation", metrics: ["db_pool_utilization"], unitMetric: "db_pool_utilization" },
  { title: "DB connection wait p95", metrics: ["db_pool_wait_p95"], unitMetric: "db_pool_wait_p95" },
  { title: "Queue backlog", metrics: ["queue_backlog", "queue_pending"], unitMetric: "queue_backlog" },
  { title: "Oldest unprocessed message", metrics: ["queue_oldest_age"], unitMetric: "queue_oldest_age" },
  { title: "Worker processing p95", metrics: ["worker_processing_p95"], unitMetric: "worker_processing_p95" },
];

export function Services() {
  const [params, setParams] = useSearchParams();
  const selected = params.get("service") ?? "order-service";
  const minutes = Number(params.get("minutes") ?? 30);
  const services = useApi<{ items: ServiceItem[] }>("/services", 10000);
  const graph = useApi<GraphPayload>("/services/dependencies");
  const summary = useApi<MetricsSummary>("/metrics/summary", 10000);
  const series = useApi<ServiceSeries>(`/metrics/services/${selected}?minutes=${minutes}`, 15000);

  const health = Object.fromEntries((services.data?.items ?? []).map((s) => [s.id, s.health]));
  const set = (k: string, v: string) => setParams((p) => {
    p.set(k, v);
    return p;
  });

  return (
    <div className="space-y-5">
      <PageHeader title="Services" subtitle="Health, RED metrics and the real call graph of the synthetic shop" />
      <Panel title="Service inventory" bodyClassName="p-0">
        {services.error && <div className="p-4"><ErrorState error={services.error} onRetry={services.reload} /></div>}
        {services.loading && !services.data && <div className="px-4"><LoadingState /></div>}
        {services.data && (
          <Table head={["Service", "Health", "Version", "Rate", "Errors", "p95", "Memory", "Depends on"]}>
            {services.data.items.map((s) => {
              const m = summary.data?.services[s.id];
              return (
                <tr key={s.id} onClick={() => set("service", s.id)} className={`cursor-pointer hover:bg-surface-2 ${s.id === selected ? "bg-surface-2" : ""}`}>
                  <td className={td}>
                    <div className="font-medium">{s.display_name}</div>
                    <div className="text-[11px] text-ink-3">{s.kind}</div>
                  </td>
                  <td className={td}>
                    <StatusPill status={s.health?.status ?? "unreachable"} />
                    {s.health?.consumer && <div className="text-[11px] text-ink-3">consumer: {s.health.consumer.state}</div>}
                  </td>
                  <td className={`${td} font-mono text-[12px]`}>{s.health?.version ?? "—"}</td>
                  <td className={`${td} tabular`}>{fmtMetric("request_rate", m?.request_rate)}</td>
                  <td className={`${td} tabular`}>{fmtMetric("error_rate", m?.error_rate)}</td>
                  <td className={`${td} tabular`}>{fmtMetric("latency_p95", m?.latency_p95)}</td>
                  <td className={`${td} tabular`}>{fmtMetric("memory_rss", m?.memory_rss)}</td>
                  <td className={td}>
                    <div className="flex flex-wrap gap-1">{s.depends_on.map((d) => <Badge key={d}>{d}</Badge>)}</div>
                  </td>
                </tr>
              );
            })}
          </Table>
        )}
        {summary.error && <div className="p-4 pt-0"><ErrorState error={summary.error} /></div>}
      </Panel>

      <Panel title="Dependency graph" actions={<span className="text-[11px] text-ink-3">dashed = asynchronous (Redis Stream)</span>}>
        {graph.error && <ErrorState error={graph.error} />}
        {graph.data && <DependencyGraph graph={graph.data} health={health} highlight={selected} />}
      </Panel>

      <Panel
        title={`Metrics · ${selected}`}
        actions={
          <div className="flex gap-1">
            {RANGES.map((r) => (
              <Button key={r} variant={r === minutes ? "primary" : "ghost"} onClick={() => set("minutes", String(r))}>
                {r < 60 ? `${r}m` : `${r / 60}h`}
              </Button>
            ))}
          </div>
        }
      >
        {series.error && <ErrorState error={series.error} onRetry={series.reload} />}
        {series.loading && !series.data && <LoadingState />}
        {series.data && (
          <div className="grid gap-4 lg:grid-cols-2">
            {CHART_GROUPS.filter((g) => g.metrics.some((m) => series.data!.series[m])).map((g) => (
              <div key={g.title} className="rounded border border-line p-3">
                <div className="mb-2 text-[12px] font-medium text-ink-2">{g.title}</div>
                <TimeSeriesChart
                  metric={g.unitMetric}
                  series={g.metrics.filter((m) => series.data!.series[m]).map((m) => ({ name: metricLabel(m), points: series.data!.series[m].points }))}
                />
              </div>
            ))}
          </div>
        )}
      </Panel>
    </div>
  );
}
