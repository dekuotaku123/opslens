import { useState } from "react";
import { Link } from "react-router-dom";
import { api, errorMessage } from "../api/client";
import { useToast } from "../components/Toast";
import { Badge, Button, ErrorState, JsonView, LoadingState, PageHeader, Panel, StatusPill, cx } from "../components/ui";
import { fmtRelative, humanize } from "../format";
import { useApi } from "../hooks/useApi";
import type { Scenario, ScenarioStatus } from "../types/api";

interface Check {
  description: string;
  passed: boolean;
  observed?: Record<string, unknown>;
  error?: string;
}

function Checks({ title, checks }: { title: string; checks?: Check[] }) {
  if (!checks?.length) return null;
  return (
    <div>
      <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-ink-3">{title}</div>
      <ul className="space-y-1">
        {checks.map((c, i) => (
          <li key={i} className="flex items-start gap-2 text-[12px]">
            <StatusPill status={c.passed ? "pass" : "failed"} label={c.passed ? "pass" : "fail"} />
            <span>
              {c.description}
              {c.observed && <span className="ml-1 font-mono text-[11px] text-ink-3">{JSON.stringify(c.observed)}</span>}
              {c.error && <span className="ml-1 text-crit">{c.error}</span>}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function ScenarioCard({ scenario, enabled }: { scenario: Scenario; enabled: boolean }) {
  const toast = useToast();
  const status = useApi<ScenarioStatus>(`/scenarios/${scenario.id}/status`, 3000);
  const [busy, setBusy] = useState<string>();
  const run = status.data?.latest_run;
  const obs = (run?.observations ?? {}) as Record<string, unknown>;
  const running = run?.status === "running";
  const activeFaults = Object.entries(status.data?.active_faults ?? {}).filter(([, f]) => f && Object.keys(f).length && !("error" in f));

  const act = async (action: "start" | "stop" | "reset" | "run") => {
    setBusy(action);
    try {
      await api.post(`/scenarios/${scenario.id}/${action}`, {});
      toast("success", `${scenario.name}: ${action} accepted`);
      status.reload();
    } catch (e) {
      toast("error", errorMessage(e));
    } finally {
      setBusy(undefined);
    }
  };

  return (
    <Panel
      title={scenario.name}
      actions={
        <>
          {scenario.simulated_label && <Badge tone="warn">{scenario.simulated_label}</Badge>}
          {scenario.records_deployment && <Badge>records deployment</Badge>}
        </>
      }
    >
      <p className="text-ink-2">{scenario.description}</p>
      <div className="mt-3 grid gap-3 text-[12px] md:grid-cols-2">
        <div>
          <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-ink-3">Fault</div>
          {scenario.faults.map((f, i) => (
            <div key={i} className="font-mono text-[11.5px] text-ink-2">{f.service} · {f.fault} {JSON.stringify(f.params)}</div>
          ))}
          <div className="mt-1 text-ink-3">Traffic {scenario.traffic.rps} rps · incident on {scenario.incident_template.affected_service}</div>
        </div>
        <div>
          <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-ink-3">Expected observations</div>
          <ul className="list-disc pl-4 text-ink-2">{scenario.expected_observations.map((o, i) => <li key={i}>{o.description}</li>)}</ul>
        </div>
      </div>

      <div className="mt-4 flex flex-wrap gap-2">
        <Button variant="primary" disabled={!enabled || running} busy={busy === "run"} onClick={() => act("run")} title="Baseline traffic → fault → telemetry checks → incident → investigation → stop → recovery checks">
          Run complete demo
        </Button>
        <Button disabled={!enabled || running} busy={busy === "start"} onClick={() => act("start")}>Start fault</Button>
        <Button disabled={!enabled || !running || run?.run_type !== "manual"} busy={busy === "stop"} onClick={() => act("stop")}>Stop</Button>
        <Button variant="danger" disabled={!enabled} busy={busy === "reset"} onClick={() => act("reset")}>Reset</Button>
      </div>

      <div className="mt-4 space-y-3 border-t border-line pt-3">
        {status.error && <ErrorState error={status.error} />}
        {!run ? (
          <div className="text-ink-3">Never run.</div>
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-3 text-[12px]">
              <StatusPill status={run.status === "completed" ? "pass" : run.status} label={run.status} />
              <span className="text-ink-2">{run.run_type === "full_demo" ? "complete demo" : "manual"}</span>
              {run.phase && <Badge tone={running ? "info" : "muted"}>{humanize(run.phase)}</Badge>}
              <span className="text-ink-3">started {fmtRelative(run.started_at)}</span>
              {run.incident_id && (
                <>
                  <Link className="text-accent" to={`/incidents/${run.incident_id}/investigation`}>investigation</Link>
                  <Link className="text-accent" to={`/incidents/${run.incident_id}/report`}>report</Link>
                </>
              )}
            </div>
            {activeFaults.length > 0 && (
              <div className="text-[12px] text-warn">Active faults: {activeFaults.map(([svc, f]) => `${svc}: ${Object.keys(f).join(", ")}`).join("; ")}</div>
            )}
            {run.error && <div className="text-[12px] text-crit">{run.error}</div>}
            <Checks title="Telemetry verification" checks={obs.telemetry_checks as Check[] | undefined} />
            {obs.investigation !== undefined && (
              <div className="text-[12px]">
                <span className="text-ink-3">Agent result: </span>
                <span className="font-mono">{JSON.stringify(obs.investigation)}</span>
              </div>
            )}
            <Checks title="Recovery verification" checks={obs.recovery_checks as Check[] | undefined} />
            <details className="text-[12px]">
              <summary className="cursor-pointer text-ink-3">Raw observations</summary>
              <JsonView value={obs} />
            </details>
          </>
        )}
      </div>
    </Panel>
  );
}

export function Scenarios() {
  const list = useApi<{ fault_injection_enabled: boolean; items: Scenario[] }>("/scenarios");
  const toast = useToast();
  return (
    <div className="space-y-5">
      <PageHeader
        title="Demo scenarios"
        subtitle="Bounded, self-expiring faults injected through the services' development-only admin APIs"
        actions={
          <Button
            variant="danger"
            disabled={!list.data?.fault_injection_enabled}
            onClick={async () => {
              try {
                await api.post("/scenarios/payment-latency/reset");
                toast("success", "All faults cleared on every service");
              } catch (e) {
                toast("error", errorMessage(e));
              }
            }}
          >
            Clear all faults
          </Button>
        }
      />
      {list.loading && !list.data && <LoadingState />}
      {list.error && <ErrorState error={list.error} onRetry={list.reload} />}
      {list.data && !list.data.fault_injection_enabled && (
        <div className={cx("rounded border border-warn/40 bg-warn/5 px-3 py-2 text-warn")}>
          Fault injection is disabled. Set ENVIRONMENT=development, FAULT_INJECTION_ENABLED=true and FAULT_ADMIN_TOKEN in .env (backend and services), then restart.
        </div>
      )}
      <div className="grid gap-5 2xl:grid-cols-2">
        {list.data?.items.map((s) => <ScenarioCard key={s.id} scenario={s} enabled={list.data!.fault_injection_enabled} />)}
      </div>
    </div>
  );
}
