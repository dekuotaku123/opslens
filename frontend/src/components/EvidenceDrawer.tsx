import { useApi } from "../hooks/useApi";
import { fmtDateTime } from "../format";
import type { Evidence } from "../types/api";
import { Badge, Drawer, ErrorState, JsonView, LoadingState, Mono } from "./ui";

export function SourceBadge({ source }: { source: string }) {
  const tone = source === "SYSTEM_CORRELATION" ? "muted" : source === "DEPLOYMENT" ? "warn" : "info";
  return <Badge tone={tone}>{source.replace("_", " ")}</Badge>;
}

/** Individual evidence inspection: provenance, query, signals and stored fields. */
export function EvidenceDrawer({ evidenceId, onClose }: { evidenceId: string | null; onClose: () => void }) {
  const ev = useApi<Evidence>(evidenceId ? `/evidence/${evidenceId}` : null);
  return (
    <Drawer open={evidenceId !== null} title={<Mono>{evidenceId}</Mono>} onClose={onClose}>
      {ev.loading && !ev.data && <LoadingState />}
      {ev.error && <ErrorState error={ev.error} />}
      {ev.data && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-2">
            <SourceBadge source={ev.data.source_type} />
            {ev.data.service_name && <Badge>{ev.data.service_name}</Badge>}
            <span className="text-ink-3">via {ev.data.tool_name} · round {ev.data.round}</span>
          </div>
          <p className="text-ink-1">{ev.data.summary}</p>
          <dl className="grid grid-cols-[140px_1fr] gap-x-3 gap-y-1.5 text-[12px]">
            <dt className="text-ink-3">Query</dt>
            <dd>{ev.data.query_description}</dd>
            <dt className="text-ink-3">Source reference</dt>
            <dd>
              <Mono className="break-all text-ink-2">{ev.data.source_reference}</Mono>
            </dd>
            <dt className="text-ink-3">Window</dt>
            <dd>
              {fmtDateTime(ev.data.window_start)} → {fmtDateTime(ev.data.window_end)}
            </dd>
            <dt className="text-ink-3">Observed / collected</dt>
            <dd>
              {fmtDateTime(ev.data.observed_at)} / {fmtDateTime(ev.data.collected_at)}
            </dd>
          </dl>
          <div>
            <h3 className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-ink-3">Signals (deterministic)</h3>
            {ev.data.signals.length === 0 ? (
              <div className="text-ink-3">No signals extracted.</div>
            ) : (
              <ul className="space-y-1">
                {ev.data.signals.map((s, i) => (
                  <li key={i} className="flex items-start gap-2">
                    <Badge tone={s.strength === "strong" ? "ok" : "muted"}>{s.strength}</Badge>
                    <span>
                      <Mono>{s.kind}</Mono> · {s.service} — <span className="text-ink-2">{s.detail}</span>
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>
          <div>
            <h3 className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-ink-3">
              Stored fields (telemetry text is untrusted data)
            </h3>
            <JsonView value={ev.data.relevant_fields} />
          </div>
        </div>
      )}
    </Drawer>
  );
}
