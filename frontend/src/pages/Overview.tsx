import { Link } from "react-router-dom";
import { useApi } from "../hooks/useApi";
import { fmtMetric, fmtRelative } from "../format";
import type { Incident, Investigation, MetricsSummary, Page, ServiceItem } from "../types/api";
import {
  EmptyState,
  ErrorState,
  LoadingState,
  PageHeader,
  Panel,
  SeverityBadge,
  Stat,
  StatusPill,
  Table,
  Badge,
  td,
} from "../components/ui";

const HTTP_SERVICES = ["order-service", "payment-service", "user-service"];

export function Overview() {
  const services = useApi<{ items: ServiceItem[] }>("/services", 10000);
  const metrics = useApi<MetricsSummary>("/metrics/summary", 10000);
  const incidents = useApi<Page<Incident>>("/incidents?limit=6", 10000);
  const investigations = useApi<Page<Investigation>>("/investigations?limit=6", 10000);

  const statuses = services.data?.items.map((s) => s.health?.status ?? "unreachable") ?? [];
  const overall = statuses.length === 0 ? undefined : statuses.every((s) => s === "ok") ? "ok" : statuses.some((s) => s === "down" || s === "unreachable") ? "down" : "degraded";
  const m = metrics.data?.services;
  const totalRate = m ? HTTP_SERVICES.reduce((acc, s) => acc + (m[s]?.request_rate ?? 0), 0) : undefined;
  const maxErr = m ? Math.max(...HTTP_SERVICES.map((s) => m[s]?.error_rate ?? 0)) : undefined;

  return (
    <div className="space-y-5">
      <PageHeader
        title="Overview"
        subtitle="Live values from Prometheus and service health endpoints"
        actions={<StatusPill status={overall} label={overall ? `system ${overall}` : "checking…"} />}
      />
      {metrics.error && <ErrorState error={metrics.error} onRetry={metrics.reload} />}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
        <Stat label="Checkout request rate" value={fmtMetric("request_rate", totalRate)} hint="sum of HTTP services" />
        <Stat label="Max 5xx error rate" value={fmtMetric("error_rate", maxErr)} tone={maxErr && maxErr > 0.05 ? "crit" : undefined} />
        <Stat label="Checkout p95" value={fmtMetric("latency_p95", m?.["order-service"]?.latency_p95)} hint="order-service" />
        <Stat label="DB pool utilisation" value={fmtMetric("db_pool_utilization", m?.["payment-service"]?.db_pool_utilization)} hint="payment-service, 1m peak" />
        <Stat label="Settlement backlog" value={fmtMetric("queue_backlog", m?.["payment-worker"]?.queue_backlog)} hint="payment-worker lag" />
      </div>

      <div className="grid gap-3 md:grid-cols-3">
        {services.loading && !services.data && <LoadingState />}
        {services.error && <ErrorState error={services.error} onRetry={services.reload} />}
        {HTTP_SERVICES.map((id) => {
          const svc = services.data?.items.find((s) => s.id === id);
          if (!svc) return null;
          const sm = m?.[id];
          return (
            <Link key={id} to={`/services?service=${id}`} className="rounded-md border border-line bg-surface-1 p-4 hover:border-line-strong">
              <div className="flex items-center justify-between">
                <span className="font-semibold">{svc.display_name}</span>
                <StatusPill status={svc.health?.status ?? "unreachable"} />
              </div>
              <div className="mt-1 text-[11px] text-ink-3">v{svc.health?.version ?? "?"} · {svc.description}</div>
              <dl className="tabular mt-3 grid grid-cols-3 gap-2 text-[12px]">
                <div>
                  <dt className="text-ink-3">rate</dt>
                  <dd>{fmtMetric("request_rate", sm?.request_rate)}</dd>
                </div>
                <div>
                  <dt className="text-ink-3">errors</dt>
                  <dd>{fmtMetric("error_rate", sm?.error_rate)}</dd>
                </div>
                <div>
                  <dt className="text-ink-3">p95</dt>
                  <dd>{fmtMetric("latency_p95", sm?.latency_p95)}</dd>
                </div>
              </dl>
            </Link>
          );
        })}
      </div>

      <div className="grid gap-5 xl:grid-cols-2">
        <Panel title="Recent incidents" actions={<Link className="text-[12px] text-accent" to="/incidents">All incidents</Link>} bodyClassName="p-0">
          {incidents.error && <div className="p-4"><ErrorState error={incidents.error} /></div>}
          {incidents.data?.items.length === 0 && <EmptyState title="No incidents yet">Create one or run a demo scenario.</EmptyState>}
          {!!incidents.data?.items.length && (
            <Table head={["Incident", "Service", "Severity", "Status", "Created"]}>
              {incidents.data.items.map((i) => (
                <tr key={i.id}>
                  <td className={td}>
                    <Link className="text-ink-1 hover:text-accent" to={`/incidents/${i.id}/investigation`}>
                      {i.title}
                    </Link>
                  </td>
                  <td className={td}>{i.affected_service}</td>
                  <td className={td}><SeverityBadge severity={i.severity} /></td>
                  <td className={td}><StatusPill status={i.status} /></td>
                  <td className={`${td} text-ink-3`}>{fmtRelative(i.created_at)}</td>
                </tr>
              ))}
            </Table>
          )}
        </Panel>
        <Panel title="Recent investigations" bodyClassName="p-0">
          {investigations.error && <div className="p-4"><ErrorState error={investigations.error} /></div>}
          {investigations.data?.items.length === 0 && <EmptyState title="No investigations yet" />}
          {!!investigations.data?.items.length && (
            <Table head={["Status", "Mode", "Rounds", "Tool calls", "Started", ""]}>
              {investigations.data.items.map((inv) => (
                <tr key={inv.id}>
                  <td className={td}><StatusPill status={inv.status} /></td>
                  <td className={td}>
                    <Badge tone={inv.mode === "live" ? "info" : "warn"}>{inv.mode === "live" ? `LLM · ${inv.model_name}` : "deterministic"}</Badge>
                  </td>
                  <td className={`${td} tabular`}>{inv.rounds_completed}</td>
                  <td className={`${td} tabular`}>{inv.tool_calls_used}</td>
                  <td className={`${td} text-ink-3`}>{fmtRelative(inv.started_at ?? inv.created_at)}</td>
                  <td className={td}>
                    <Link className="text-accent" to={`/incidents/${inv.incident_id}/investigation`}>Open</Link>
                  </td>
                </tr>
              ))}
            </Table>
          )}
        </Panel>
      </div>
    </div>
  );
}
