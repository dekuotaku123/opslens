import { useState } from "react";
import { api, errorMessage } from "../api/client";
import { useToast } from "../components/Toast";
import { Badge, Button, ErrorState, LoadingState, PageHeader, Panel, StatusPill, Table, td } from "../components/ui";
import { fmtDateTime } from "../format";
import { useApi } from "../hooks/useApi";
import type { BackendHealth, DependencyCheck, LlmStatus } from "../types/api";

interface HealthCheckResult {
  overall: string;
  checks: Array<{ check: string; passed: boolean; detail?: unknown; error?: string; duration_ms: number }>;
}

const LABELS: Record<string, string> = {
  postgres: "PostgreSQL",
  redis: "Redis",
  prometheus: "Prometheus",
  loki: "Loki",
  tempo: "Tempo",
  otel_collector: "OpenTelemetry Collector",
  grafana: "Grafana (optional profile)",
  ollama: "Ollama",
};

export function Settings() {
  const toast = useToast();
  const backend = useApi<BackendHealth>("/health", 15000);
  const llm = useApi<LlmStatus>("/llm/status", 15000);
  const deps = useApi<{ checked_at: string; dependencies: Record<string, DependencyCheck> }>("/health/dependencies", 15000);
  const [check, setCheck] = useState<HealthCheckResult>();
  const [running, setRunning] = useState(false);

  const runCheck = async () => {
    setRunning(true);
    try {
      const result = await api.post<HealthCheckResult>("/llm/health-check");
      setCheck(result);
      toast(result.overall === "pass" ? "success" : "info", `LLM health check: ${result.overall}`);
    } catch (e) {
      toast("error", errorMessage(e));
    } finally {
      setRunning(false);
    }
  };

  return (
    <div className="space-y-5">
      <PageHeader title="System settings" subtitle="Connections and runtime mode (secrets are never displayed)" />
      <div className="grid gap-5 xl:grid-cols-2">
        <Panel title="Local LLM (Ollama)" actions={<Button busy={running} onClick={runCheck} disabled={!llm.data?.reachable}>Run model health check</Button>}>
          {llm.error && <ErrorState error={llm.error} />}
          {llm.loading && !llm.data && <LoadingState />}
          {llm.data && (
            <dl className="grid grid-cols-[150px_1fr] gap-y-2 text-[12.5px]">
              <dt className="text-ink-3">Connection</dt>
              <dd><StatusPill status={llm.data.reachable ? "ok" : "down"} label={llm.data.reachable ? `reachable (v${llm.data.version})` : "unreachable"} /></dd>
              <dt className="text-ink-3">Endpoint</dt>
              <dd className="font-mono text-[12px]">{llm.data.base_url}</dd>
              <dt className="text-ink-3">Configured model</dt>
              <dd className="font-mono text-[12px]">{llm.data.configured_model}</dd>
              <dt className="text-ink-3">Model installed</dt>
              <dd>{llm.data.model_installed ? <Badge tone="ok">yes</Badge> : <Badge tone="crit">no — run: ollama pull {llm.data.configured_model}</Badge>}</dd>
              <dt className="text-ink-3">Installed models</dt>
              <dd className="text-ink-2">{llm.data.installed_models.join(", ") || "—"}</dd>
              {llm.data.error && (<><dt className="text-ink-3">Error</dt><dd className="text-crit">{llm.data.error}</dd></>)}
            </dl>
          )}
          {check && (
            <div className="mt-4 border-t border-line pt-3">
              <div className="mb-2 flex items-center gap-2 text-[12px]"><span className="text-ink-3">Result</span><StatusPill status={check.overall} /></div>
              <ul className="space-y-1.5 text-[12px]">
                {check.checks.map((c) => (
                  <li key={c.check}>
                    <StatusPill status={c.passed ? "pass" : "failed"} label={c.check.replace(/_/g, " ")} />
                    <span className="ml-2 text-ink-3">{(c.duration_ms / 1000).toFixed(1)}s</span>
                    <div className="ml-4 font-mono text-[11px] text-ink-2">{c.error ?? JSON.stringify(c.detail)}</div>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </Panel>
        <Panel title="Runtime">
          {backend.error && <ErrorState error={backend.error} />}
          {backend.data && (
            <dl className="grid grid-cols-[150px_1fr] gap-y-2 text-[12.5px]">
              <dt className="text-ink-3">Backend</dt>
              <dd><StatusPill status="ok" label="healthy" /></dd>
              <dt className="text-ink-3">Agent mode</dt>
              <dd>
                {backend.data.agent_mode === "live" ? <Badge tone="info">live — local LLM participates</Badge> : <Badge tone="warn">deterministic demo — no LLM</Badge>}
                <div className="mt-1 text-[11px] text-ink-3">Set AGENT_MODE in .env. A per-investigation override is always explicit and recorded.</div>
              </dd>
              <dt className="text-ink-3">Environment</dt>
              <dd>{backend.data.environment}</dd>
              <dt className="text-ink-3">Fault injection</dt>
              <dd>{backend.data.fault_injection_enabled ? <Badge tone="warn">enabled (development)</Badge> : <Badge>disabled</Badge>}</dd>
            </dl>
          )}
        </Panel>
      </div>
      <Panel title="Dependencies" actions={deps.data && <span className="text-[11px] text-ink-3">checked {fmtDateTime(deps.data.checked_at)}</span>} bodyClassName="p-0">
        {deps.error && <div className="p-4"><ErrorState error={deps.error} onRetry={deps.reload} /></div>}
        {deps.loading && !deps.data && <div className="px-4"><LoadingState /></div>}
        {deps.data && (
          <Table head={["Component", "Status", "Latency", "Details"]}>
            {Object.entries(deps.data.dependencies).map(([name, d]) => (
              <tr key={name}>
                <td className={td}>{LABELS[name] ?? name}</td>
                <td className={td}><StatusPill status={d.status} /></td>
                <td className={`${td} tabular`}>{d.latency_ms !== undefined ? `${d.latency_ms} ms` : "—"}</td>
                <td className={`${td} text-[12px] text-ink-2`}>{d.error ?? d.url ?? (d.model ? `${d.model}${d.model_installed ? "" : " (not installed)"}` : "")}</td>
              </tr>
            ))}
          </Table>
        )}
      </Panel>
    </div>
  );
}
