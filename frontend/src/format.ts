const dtf = new Intl.DateTimeFormat(undefined, {
  year: "numeric",
  month: "short",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});
const tf = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" });

export const fmtDateTime = (iso: string | null | undefined) => (iso ? dtf.format(new Date(iso)) : "—");
export const fmtTime = (iso: string | number | null | undefined) =>
  iso === null || iso === undefined ? "—" : tf.format(typeof iso === "number" ? new Date(iso * 1000) : new Date(iso));

export function fmtRelative(iso: string | null | undefined): string {
  if (!iso) return "—";
  const s = Math.round((Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

export function fmtDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  if (seconds < 60) return `${seconds.toFixed(1)}s`;
  return `${Math.floor(seconds / 60)}m ${Math.round(seconds % 60)}s`;
}

export function fmtMetric(metric: string, value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  if (metric.includes("error_rate") || metric.includes("utilization")) return `${(value * 100).toFixed(1)}%`;
  if (metric.includes("memory")) return `${(value / 1048576).toFixed(0)} MB`;
  if (metric.includes("request_rate")) return `${value.toFixed(2)} req/s`;
  if (metric.includes("queue_backlog") || metric.includes("queue_pending")) return `${value.toFixed(0)} msgs`;
  if (metric.includes("age")) return `${value.toFixed(0)} s`;
  return value >= 1 ? `${value.toFixed(2)} s` : `${(value * 1000).toFixed(0)} ms`;
}

export const metricLabel = (m: string) =>
  ({
    request_rate: "Request rate",
    error_rate: "Error rate",
    latency_p50: "p50 latency",
    latency_p95: "p95 latency",
    latency_p99: "p99 latency",
    memory_rss: "Memory (RSS)",
    db_pool_utilization: "DB pool utilisation",
    db_pool_wait_p95: "DB connection wait p95",
    queue_backlog: "Queue backlog",
    queue_pending: "Pending messages",
    queue_oldest_age: "Oldest unprocessed age",
    worker_processing_p95: "Worker processing p95",
  })[m] ?? m;

export const humanize = (s: string) => s.replace(/_/g, " ");

/** <input type="datetime-local"> value (local time) <-> ISO UTC */
export function toLocalInput(d: Date): string {
  const off = d.getTimezoneOffset() * 60000;
  return new Date(d.getTime() - off).toISOString().slice(0, 16);
}
export const fromLocalInput = (v: string) => (v ? new Date(v).toISOString() : null);
