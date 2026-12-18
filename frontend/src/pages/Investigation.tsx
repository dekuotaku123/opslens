import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { EvidenceDrawer, SourceBadge } from "../components/EvidenceDrawer";
import {
  Badge,
  EmptyState,
  ErrorState,
  LoadingState,
  Mono,
  PageHeader,
  Panel,
  SeverityBadge,
  StatusPill,
  Table,
  Tip,
  VerificationBadge,
  cx,
} from "../components/ui";
import { fmtDateTime, fmtTime, humanize } from "../format";
import { useApi, useInvestigationStream } from "../hooks/useApi";
import type { Evidence, Hypothesis, Incident, InvestigationDetail, InvestigationEvent, Page } from "../types/api";
import { InvestigateButton } from "./Incidents";

const STAGES = [
  "validate_incident",
  "collect_initial_context",
  "plan_investigation",
  "validate_planned_tools",
  "execute_diagnostic_tools",
  "collect_evidence",
  "analyze_evidence",
  "generate_hypotheses",
  "verify_hypotheses",
  "generate_next_plan",
  "generate_report",
  "validate_report_evidence",
  "complete",
];

function Meter({ label, used, max }: { label: string; used: number; max: number }) {
  return (
    <div>
      <div className="flex justify-between text-[11px] text-ink-3">
        <span>{label}</span>
        <span className="tabular">{used} / {max}</span>
      </div>
      <div className="mt-1 h-1.5 rounded bg-surface-3">
        <div className="h-1.5 rounded bg-accent" style={{ width: `${Math.min(100, (used / Math.max(max, 1)) * 100)}%` }} />
      </div>
    </div>
  );
}

function HypothesisCard({ h, onEvidence }: { h: Hypothesis; onEvidence: (id: string) => void }) {
  return (
    <div className={cx("rounded border p-3", h.status === "verified" ? "border-ok/40" : h.status === "rejected" ? "border-crit/30 opacity-80" : "border-line")}>
      <div className="flex flex-wrap items-center gap-2">
        <VerificationBadge level={h.verification} />
        <StatusPill status={h.status} />
        <Tip text={h.origin === "llm" ? "Proposed by the local model; verified deterministically" : "Derived from evidence signals by fixed rules"}>
          <Badge>{h.origin === "llm" ? "model-proposed" : "rule-derived"}</Badge>
        </Tip>
        <span className="text-[11px] text-ink-3">round {h.round}</span>
      </div>
      <div className="mt-1.5 font-medium">{h.description}</div>
      <div className="text-[11px] text-ink-3">{humanize(h.category)} · {h.service_name}</div>
      <p className="mt-1.5 text-[12px] text-ink-2">{h.explanation}</p>
      <div className="mt-2 flex flex-wrap gap-1">
        {h.supporting_evidence_ids.map((id) => (
          <button key={id} onClick={() => onEvidence(id)} className="rounded bg-ok/10 px-1.5 py-0.5 font-mono text-[11px] text-ok hover:bg-ok/20">+{id}</button>
        ))}
        {h.contradicting_evidence_ids.map((id) => (
          <button key={id} onClick={() => onEvidence(id)} className="rounded bg-crit/10 px-1.5 py-0.5 font-mono text-[11px] text-crit hover:bg-crit/20">−{id}</button>
        ))}
      </div>
      {h.missing_evidence.length > 0 && h.status !== "rejected" && (
        <div className="mt-2 text-[11px] text-ink-3">Missing: {h.missing_evidence.slice(0, 3).join("; ")}</div>
      )}
    </div>
  );
}

export function InvestigationWorkspace() {
  const { incidentId } = useParams();
  const [inspect, setInspect] = useState<string | null>(null);
  const incident = useApi<Incident>(`/incidents/${incidentId}`, 10000);
  const detail = useApi<InvestigationDetail>(`/incidents/${incidentId}/investigation`, 3000);
  const active = detail.data?.investigation.status === "running" || detail.data?.investigation.status === "pending";
  const evidence = useApi<Page<Evidence>>(detail.data ? `/incidents/${incidentId}/evidence?limit=200` : null, active ? 3000 : undefined);
  const history = useApi<Page<InvestigationEvent>>(detail.data ? `/incidents/${incidentId}/events?limit=500` : null);
  const stream = useInvestigationStream(incidentId, !!detail.data && active);
  const invId = detail.data?.investigation.id;

  useEffect(() => {
    if (!active) {
      history.reload();
      evidence.reload();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, invId]);

  const events = useMemo(() => {
    const merged = new Map<number, InvestigationEvent>();
    for (const e of history.data?.items ?? []) merged.set(e.seq, e);
    for (const e of stream.events) merged.set(e.seq, e);
    return [...merged.values()].sort((a, b) => a.seq - b.seq);
  }, [history.data, stream.events]);

  const toolRuns = events.filter((e) => e.event_type === "tool_execution" && e.status !== "running");
  const rejected = events.filter((e) => e.event_type === "tool_rejected" || e.event_type === "llm_output_rejected");
  const visited = new Set(events.filter((e) => e.event_type === "node" && e.status === "completed").map((e) => e.node));
  const inv = stream.state ?? detail.data?.investigation;
  const hyps = detail.data?.hypotheses ?? [];
  const notFound = detail.error && "status" in detail.error && (detail.error as { status: number }).status === 404;

  return (
    <div className="space-y-5">
      <PageHeader
        title={incident.data?.title ?? "Investigation"}
        subtitle={incident.data && (
          <span className="flex flex-wrap items-center gap-2">
            <SeverityBadge severity={incident.data.severity} /> {incident.data.affected_service} · window {fmtDateTime(incident.data.start_time)} → {incident.data.end_time ? fmtDateTime(incident.data.end_time) : "now"}
          </span>
        )}
        actions={
          <>
            {incident.data && !active && <InvestigateButton incident={incident.data} onStarted={detail.reload} />}
            {inv?.status === "completed" && <Link className="rounded border border-line bg-surface-2 px-2.5 py-1.5 text-[12px]" to={`/incidents/${incidentId}/report`}>View report</Link>}
          </>
        }
      />
      {incident.error && <ErrorState error={incident.error} />}
      {notFound && <Panel><EmptyState title="No investigation yet">Start one with the Investigate button above.</EmptyState></Panel>}
      {detail.error && !notFound && <ErrorState error={detail.error} onRetry={detail.reload} />}
      {detail.loading && !detail.data && !detail.error && <LoadingState />}

      {inv && detail.data && (
        <>
          <div className="grid gap-3 lg:grid-cols-[1fr_320px]">
            <Panel title="Current stage">
              <div className="flex flex-wrap items-center gap-3">
                <StatusPill status={inv.status} />
                <Badge tone={inv.mode === "live" ? "info" : "warn"}>{inv.mode === "live" ? `LIVE · ${inv.model_name}` : "DETERMINISTIC DEMO · no LLM"}</Badge>
                {active && <span className={cx("text-[11px]", stream.connected ? "text-ok" : "text-ink-3")}>{stream.connected ? "● live stream" : "○ polling"}</span>}
              </div>
              <div className="mt-2 text-ink-1">{inv.current_action ?? "—"}</div>
              {inv.error && <div className="mt-2"><ErrorState error={new Error(inv.error)} /></div>}
              <ol className="mt-4 flex flex-wrap gap-1.5">
                {STAGES.map((s) => (
                  <li key={s} className={cx("rounded px-2 py-1 text-[11px]", inv.current_node === s && active ? "bg-accent text-surface-0" : visited.has(s) ? "bg-surface-3 text-ink-1" : "bg-surface-2 text-ink-3")}>
                    {humanize(s)}
                  </li>
                ))}
              </ol>
            </Panel>
            <Panel title="Budget (enforced)">
              <div className="space-y-3">
                <Meter label="Investigation rounds" used={inv.rounds_completed} max={detail.data.limits.max_rounds} />
                <Meter label="Diagnostic tool calls" used={inv.tool_calls_used} max={detail.data.limits.max_tool_calls} />
                <div className="text-[11px] text-ink-3">Started {fmtDateTime(inv.started_at)}{inv.completed_at && ` · finished ${fmtTime(inv.completed_at)}`}</div>
              </div>
            </Panel>
          </div>

          <Panel title={`Executed tools (${toolRuns.length})`} bodyClassName="p-0">
            {toolRuns.length === 0 ? <EmptyState title="No tool executions yet" /> : (
              <Table head={["Tool", "Arguments", "Round", "Status", "Duration", "Result", "Evidence"]} dense>
                {toolRuns.map((e) => (
                  <tr key={e.seq}>
                    <td className="px-2 py-1.5"><Mono>{e.tool_name}</Mono></td>
                    <td className="max-w-64 px-2 py-1.5"><Mono className="break-all text-ink-3">{JSON.stringify(e.arguments)}</Mono></td>
                    <td className="tabular px-2 py-1.5">{e.round}</td>
                    <td className="px-2 py-1.5"><StatusPill status={e.status} /></td>
                    <td className="tabular px-2 py-1.5">{e.duration_ms ?? "—"} ms</td>
                    <td className="max-w-96 px-2 py-1.5 text-[12px] text-ink-2">{e.error ?? e.summary}</td>
                    <td className="px-2 py-1.5">
                      <div className="flex flex-wrap gap-1">{e.evidence_ids.map((id) => (
                        <button key={id} onClick={() => setInspect(id)} className="font-mono text-[11px] text-accent hover:underline">{id}</button>
                      ))}</div>
                    </td>
                  </tr>
                ))}
              </Table>
            )}
            {rejected.length > 0 && (
              <div className="border-t border-line px-4 py-3">
                <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-warn">Rejected by validation ({rejected.length})</div>
                <ul className="space-y-0.5 text-[12px] text-ink-2">
                  {rejected.map((e) => <li key={e.seq}><Mono className="text-ink-3">{e.tool_name ?? e.node}</Mono> — {e.error ?? e.summary}</li>)}
                </ul>
              </div>
            )}
          </Panel>

          <div className="grid gap-5 xl:grid-cols-2">
            <Panel title={`Hypotheses (${hyps.length})`}>
              {hyps.length === 0 ? <EmptyState title="No hypotheses yet" /> : (
                <div className="space-y-4">
                  {(["verified", "candidate", "unverified", "rejected"] as const).map((group) => {
                    const items = hyps.filter((h) => h.status === group);
                    if (!items.length) return null;
                    return (
                      <div key={group}>
                        <div className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-ink-3">{group} ({items.length})</div>
                        <div className="space-y-2">{items.map((h) => <HypothesisCard key={h.category + h.service_name} h={h} onEvidence={setInspect} />)}</div>
                      </div>
                    );
                  })}
                </div>
              )}
            </Panel>
            <Panel title={`Evidence (${evidence.data?.total ?? 0})`} bodyClassName="p-0">
              {evidence.error && <div className="p-4"><ErrorState error={evidence.error} /></div>}
              {evidence.data?.items.length === 0 && <EmptyState title="No evidence collected yet" />}
              <ul className="divide-y divide-line/60">
                {evidence.data?.items.map((ev) => (
                  <li key={ev.evidence_id}>
                    <button onClick={() => setInspect(ev.evidence_id)} className="w-full px-4 py-2.5 text-left hover:bg-surface-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <Mono className="text-accent">{ev.evidence_id}</Mono>
                        <SourceBadge source={ev.source_type} />
                        {ev.service_name && <span className="text-[11px] text-ink-3">{ev.service_name}</span>}
                        {ev.signals.filter((s) => s.strength === "strong").map((s, i) => <Badge key={i} tone="ok">{s.kind}</Badge>)}
                      </div>
                      <div className="mt-1 text-[12px] text-ink-2">{ev.summary}</div>
                    </button>
                  </li>
                ))}
              </ul>
            </Panel>
          </div>

          <Panel title="Event timeline" bodyClassName="p-0">
            <ol className="max-h-[520px] divide-y divide-line/50 overflow-y-auto">
              {events.filter((e) => e.status !== "running" || e.seq === events[events.length - 1]?.seq).map((e) => (
                <li key={e.seq} className="grid grid-cols-[72px_170px_90px_1fr] gap-3 px-4 py-1.5 text-[12px]">
                  <span className="tabular text-ink-3">{fmtTime(e.created_at)}</span>
                  <span className="truncate text-ink-2">{humanize(e.node)}</span>
                  <StatusPill status={e.status} />
                  <span className="text-ink-1">
                    {e.tool_name && <Mono className="mr-1.5 text-ink-3">{e.tool_name}</Mono>}
                    {e.summary}
                    {e.duration_ms !== null && <span className="ml-1.5 text-ink-3">({e.duration_ms} ms)</span>}
                  </span>
                </li>
              ))}
            </ol>
          </Panel>
        </>
      )}
      <EvidenceDrawer evidenceId={inspect} onClose={() => setInspect(null)} />
    </div>
  );
}
