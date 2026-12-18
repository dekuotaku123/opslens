import { CheckCircle2, CircleHelp, Copy } from "lucide-react";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { TimeSeriesChart } from "../components/charts";
import { EvidenceDrawer, SourceBadge } from "../components/EvidenceDrawer";
import { useToast } from "../components/Toast";
import {
  Badge,
  EmptyState,
  ErrorState,
  LoadingState,
  Mono,
  PageHeader,
  Panel,
  StatusPill,
  Table,
  VerificationBadge,
  td,
} from "../components/ui";
import { fmtDateTime, fmtDuration, fmtMetric, fmtTime, humanize, metricLabel } from "../format";
import { useApi } from "../hooks/useApi";
import type { EvidenceBrief, Report } from "../types/api";

function EvidenceList({ items, onOpen, empty }: { items: EvidenceBrief[]; onOpen: (id: string) => void; empty: string }) {
  if (!items.length) return <div className="text-ink-3">{empty}</div>;
  return (
    <ul className="space-y-2">
      {items.map((e) => (
        <li key={e.evidence_id}>
          <button onClick={() => onOpen(e.evidence_id)} className="w-full rounded border border-line px-3 py-2 text-left hover:bg-surface-2">
            <div className="flex flex-wrap items-center gap-2">
              <Mono className="text-accent">{e.evidence_id}</Mono>
              <SourceBadge source={e.source_type} />
              {e.service && <span className="text-[11px] text-ink-3">{e.service}</span>}
            </div>
            <div className="mt-1 text-[12px] text-ink-2">{e.summary}</div>
          </button>
        </li>
      ))}
    </ul>
  );
}

function Bullets({ items, empty = "None" }: { items: string[]; empty?: string }) {
  if (!items.length) return <div className="text-ink-3">{empty}</div>;
  return <ul className="list-disc space-y-1 pl-5 text-ink-1">{items.map((x, i) => <li key={i}>{x}</li>)}</ul>;
}

export function ReportPage() {
  const { incidentId } = useParams();
  const toast = useToast();
  const [inspect, setInspect] = useState<string | null>(null);
  const report = useApi<Report>(`/incidents/${incidentId}/report`);
  const r = report.data?.content;
  const verified = !!r?.root_cause && (r.verification_category === "HIGH" || r.verification_category === "MEDIUM");

  return (
    <div className="space-y-5">
      <PageHeader
        title={r?.title ?? "Incident report"}
        subtitle={r && `Generated ${fmtDateTime(report.data!.created_at)} · investigation took ${fmtDuration(r.investigation_duration_seconds)}`}
        actions={<Link className="rounded border border-line bg-surface-2 px-2.5 py-1.5 text-[12px]" to={`/incidents/${incidentId}/investigation`}>Investigation workspace</Link>}
      />
      {report.loading && !report.data && <LoadingState />}
      {report.error && (report.error as { status?: number }).status === 404 ? (
        <Panel><EmptyState title="No report yet">Reports are produced when an investigation completes.</EmptyState></Panel>
      ) : report.error && <ErrorState error={report.error} onRetry={report.reload} />}

      {r && (
        <>
          <section className={`rounded-md border p-5 ${verified ? "border-ok/40 bg-ok/5" : "border-warn/40 bg-warn/5"}`}>
            <div className="flex flex-wrap items-center gap-2">
              {verified ? <CheckCircle2 size={18} className="text-ok" /> : <CircleHelp size={18} className="text-warn" />}
              <span className="text-[12px] font-semibold uppercase tracking-wide text-ink-2">
                {r.root_cause ? (verified ? "Probable root cause (evidence-verified)" : "Unverified explanation") : "Root cause"}
              </span>
              <VerificationBadge level={r.verification_category} />
              <Badge tone={r.narrative_source === "llm" ? "info" : "warn"}>
                {r.narrative_source === "llm" ? `narrative: ${r.model}` : "narrative: deterministic template"}
              </Badge>
              <Badge>{r.agent_mode}</Badge>
            </div>
            {r.root_cause ? (
              <>
                <div className="mt-2 text-[15px] font-semibold">
                  {humanize(r.root_cause.category)} · {r.root_cause.service}
                </div>
                <p className="mt-1.5 max-w-4xl text-ink-1">{r.root_cause.summary}</p>
                <p className="mt-1.5 text-[12px] text-ink-3">Verification basis: {r.root_cause.explanation}</p>
              </>
            ) : (
              <p className="mt-2 text-[15px] font-semibold text-warn">{r.verdict}</p>
            )}
            <div className="mt-3 flex flex-wrap gap-4 text-[12px] text-ink-2">
              <span>Affected: {r.affected_services.join(", ")}</span>
              <span>Severity: {r.severity}</span>
              <span>Detected: {fmtDateTime(r.detection_time)}</span>
              <span>Window: {fmtDateTime(r.investigation_window.start)} → {fmtDateTime(r.investigation_window.end)}</span>
            </div>
          </section>

          <div className="grid gap-5 xl:grid-cols-2">
            <Panel title={`Supporting evidence (${r.supporting_evidence.length})`}>
              <EvidenceList items={r.supporting_evidence} onOpen={setInspect} empty="No supporting evidence" />
            </Panel>
            <Panel title={`Contradicting evidence (${r.contradicting_evidence.length})`}>
              <EvidenceList items={r.contradicting_evidence} onOpen={setInspect} empty="No contradicting evidence found" />
            </Panel>
          </div>

          {r.metrics.length > 0 && (
            <Panel title="Metrics (baseline vs incident)">
              <div className="grid gap-4 lg:grid-cols-2">
                {r.metrics.map((m) => (
                  <div key={m.evidence_id} className="rounded border border-line p-3">
                    <div className="mb-1 flex items-center justify-between text-[12px]">
                      <span className="font-medium text-ink-2">{m.service} · {metricLabel(m.metric)}</span>
                      <button onClick={() => setInspect(m.evidence_id)} className="font-mono text-[11px] text-accent">{m.evidence_id}</button>
                    </div>
                    <div className="mb-2 text-[11px] text-ink-3">
                      baseline {fmtMetric(m.metric, m.baseline_mean)} → incident {fmtMetric(m.metric, m.incident_mean)}
                    </div>
                    <TimeSeriesChart
                      metric={m.metric}
                      height={150}
                      series={[{ name: metricLabel(m.metric), points: m.values }]}
                      markers={[{ ts: new Date(r.investigation_window.start).getTime() / 1000, label: "incident start" }]}
                    />
                  </div>
                ))}
              </div>
            </Panel>
          )}

          <div className="grid gap-5 xl:grid-cols-2">
            <Panel title="Relevant log excerpts" bodyClassName="p-0">
              {r.log_excerpts.length === 0 ? <EmptyState title="No log excerpts" /> : (
                <Table head={["Time", "Event", "Message", ""]} dense>
                  {r.log_excerpts.map((l, i) => (
                    <tr key={i}>
                      <td className="tabular whitespace-nowrap px-2 py-1.5 text-ink-3">{fmtTime(l.timestamp)}</td>
                      <td className="px-2 py-1.5"><Mono>{l.event}</Mono></td>
                      <td className="px-2 py-1.5 text-[12px] text-ink-2">{l.message}</td>
                      <td className="px-2 py-1.5"><button onClick={() => setInspect(l.evidence_id)} className="font-mono text-[11px] text-accent">{l.evidence_id}</button></td>
                    </tr>
                  ))}
                </Table>
              )}
            </Panel>
            <Panel title="Trace identifiers & deployments">
              <div className="space-y-3">
                <div>
                  <div className="mb-1 text-[11px] uppercase tracking-wide text-ink-3">Traces analysed ({r.trace_ids.length})</div>
                  {r.trace_ids.length === 0 ? <div className="text-ink-3">None</div> : (
                    <ul className="space-y-1">
                      {r.trace_ids.map((t) => (
                        <li key={t} className="flex items-center gap-2">
                          <Mono className="text-ink-2">{t}</Mono>
                          <button title="Copy (search it in Grafana → Explore → Tempo)" onClick={() => { void navigator.clipboard.writeText(t); toast("info", "Trace ID copied"); }} className="text-ink-3 hover:text-ink-1">
                            <Copy size={12} />
                          </button>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
                <div>
                  <div className="mb-1 text-[11px] uppercase tracking-wide text-ink-3">Deployment correlations</div>
                  {r.deployment_correlations.length === 0 ? <div className="text-ink-3">No deployments found near the incident window</div> : (
                    <ul className="space-y-1.5">
                      {r.deployment_correlations.map((d) => (
                        <li key={d.evidence_id} className="text-[12px]">
                          <span className="text-ink-1">{d.summary}</span>
                          {d.within_correlation_window && <Badge tone="warn">within 30 min</Badge>}
                          <div className="text-[11px] text-ink-3">{d.note}</div>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              </div>
            </Panel>
          </div>

          <div className="grid gap-5 xl:grid-cols-3">
            <Panel title="Recommended remediation">
              <Bullets items={r.recommended_remediation} />
              <div className="mt-3 rounded border border-warn/30 bg-warn/5 px-2.5 py-1.5 text-[11px] text-warn">{r.remediation_note}</div>
            </Panel>
            <Panel title="Post-remediation verification"><Bullets items={r.post_remediation_verification} /></Panel>
            <Panel title="Remaining uncertainty"><Bullets items={r.remaining_uncertainty} /></Panel>
          </div>

          <Panel title={`Alternative hypotheses (${r.alternative_hypotheses.length})`} bodyClassName="p-0">
            {r.alternative_hypotheses.length === 0 ? <EmptyState title="No alternatives considered" /> : (
              <Table head={["Hypothesis", "Service", "Status", "Verification", "Basis"]}>
                {r.alternative_hypotheses.map((h, i) => (
                  <tr key={i}>
                    <td className={td}>{h.description}<div className="text-[11px] text-ink-3">{humanize(h.category)} · {h.origin}</div></td>
                    <td className={td}>{h.service}</td>
                    <td className={td}><StatusPill status={h.status} /></td>
                    <td className={td}><VerificationBadge level={h.verification} /></td>
                    <td className={`${td} text-[12px] text-ink-2`}>{h.explanation}</td>
                  </tr>
                ))}
              </Table>
            )}
          </Panel>

          <Panel title="Investigation timeline" bodyClassName="p-0">
            <ol className="max-h-96 divide-y divide-line/50 overflow-y-auto">
              {r.timeline.map((t, i) => (
                <li key={i} className="grid grid-cols-[72px_170px_90px_1fr] gap-3 px-4 py-1.5 text-[12px]">
                  <span className="tabular text-ink-3">{fmtTime(t.time)}</span>
                  <span className="text-ink-2">{humanize(t.node)}</span>
                  <StatusPill status={t.status} />
                  <span>{t.tool_name && <Mono className="mr-1.5 text-ink-3">{t.tool_name}</Mono>}{t.summary}</span>
                </li>
              ))}
            </ol>
          </Panel>

          <Panel title="Evidence references">
            <div className="flex flex-wrap gap-1.5">
              {r.evidence_references.map((id) => (
                <button key={id} onClick={() => setInspect(id)} className="rounded bg-surface-2 px-1.5 py-0.5 font-mono text-[11px] text-accent hover:bg-surface-3">{id}</button>
              ))}
            </div>
            {r.rejected_references.length > 0 && (
              <div className="mt-2 text-[12px] text-warn">Rejected (unknown) references removed during validation: {r.rejected_references.join(", ")}</div>
            )}
          </Panel>
        </>
      )}
      <EvidenceDrawer evidenceId={inspect} onClose={() => setInspect(null)} />
    </div>
  );
}
