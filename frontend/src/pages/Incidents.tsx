import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, errorMessage } from "../api/client";
import { useToast } from "../components/Toast";
import { Button, EmptyState, ErrorState, LoadingState, PageHeader, Panel, SeverityBadge, StatusPill, Table, td } from "../components/ui";
import { fmtDateTime, fromLocalInput, toLocalInput } from "../format";
import { useApi } from "../hooks/useApi";
import type { BackendHealth, Incident, Investigation, Page } from "../types/api";

const SERVICES = ["order-service", "payment-service", "user-service", "payment-worker"];
const PAGE = 15;
const input = "w-full rounded border border-line bg-surface-0 px-2.5 py-1.5 text-ink-1 outline-none focus:border-accent";

export function InvestigateButton({ incident, onStarted }: { incident: Incident; onStarted?: () => void }) {
  const toast = useToast();
  const navigate = useNavigate();
  const health = useApi<BackendHealth>("/health");
  const [busy, setBusy] = useState(false);
  const [mode, setMode] = useState<"" | "live" | "deterministic_demo">("");
  const start = async () => {
    setBusy(true);
    try {
      await api.post<Investigation>(`/incidents/${incident.id}/investigate`, mode ? { mode } : {});
      toast("success", "Investigation started");
      onStarted?.();
      navigate(`/incidents/${incident.id}/investigation`);
    } catch (e) {
      toast("error", errorMessage(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="flex items-center gap-1.5">
      <select value={mode} onChange={(e) => setMode(e.target.value as typeof mode)} className="rounded border border-line bg-surface-0 px-1.5 py-1 text-[12px]" title="Agent mode (explicit; never switched silently)">
        <option value="">default ({health.data?.agent_mode ?? "…"})</option>
        <option value="live">live (local LLM)</option>
        <option value="deterministic_demo">deterministic demo</option>
      </select>
      <Button variant="primary" busy={busy} onClick={start} disabled={incident.status === "investigating"}>
        Investigate
      </Button>
    </div>
  );
}

export function Incidents() {
  const toast = useToast();
  const [offset, setOffset] = useState(0);
  const [status, setStatus] = useState("");
  const list = useApi<Page<Incident>>(`/incidents?limit=${PAGE}&offset=${offset}${status ? `&status=${status}` : ""}`, 8000);
  const now = new Date();
  const [form, setForm] = useState({
    title: "",
    description: "",
    affected_service: "order-service",
    severity: "high",
    start: toLocalInput(new Date(now.getTime() - 15 * 60000)),
    end: toLocalInput(now),
  });
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<unknown>();

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setFormError(undefined);
    try {
      await api.post<Incident>("/incidents", {
        title: form.title,
        description: form.description,
        affected_service: form.affected_service,
        severity: form.severity,
        start_time: fromLocalInput(form.start),
        end_time: fromLocalInput(form.end),
      });
      toast("success", "Incident created");
      setForm((f) => ({ ...f, title: "", description: "" }));
      list.reload();
    } catch (err) {
      setFormError(err);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-5">
      <PageHeader title="Incidents" subtitle="Report an incident, then let the agent investigate it" />
      <div className="grid gap-5 xl:grid-cols-[380px_1fr]">
        <Panel title="New incident">
          <form className="space-y-3" onSubmit={submit}>
            <label className="block">
              <span className="mb-1 block text-[12px] text-ink-2">Title</span>
              <input className={input} required minLength={3} maxLength={200} value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} placeholder="Checkout API p95 latency spike" />
            </label>
            <label className="block">
              <span className="mb-1 block text-[12px] text-ink-2">Description</span>
              <textarea className={`${input} h-24 resize-y`} required minLength={3} maxLength={4000} value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} placeholder="p95 increased from ~200 ms to 4,800 ms…" />
            </label>
            <div className="grid grid-cols-2 gap-3">
              <label className="block">
                <span className="mb-1 block text-[12px] text-ink-2">Affected service</span>
                <select className={input} value={form.affected_service} onChange={(e) => setForm({ ...form, affected_service: e.target.value })}>
                  {SERVICES.map((s) => <option key={s}>{s}</option>)}
                </select>
              </label>
              <label className="block">
                <span className="mb-1 block text-[12px] text-ink-2">Severity</span>
                <select className={input} value={form.severity} onChange={(e) => setForm({ ...form, severity: e.target.value })}>
                  {["critical", "high", "medium", "low"].map((s) => <option key={s}>{s}</option>)}
                </select>
              </label>
              <label className="block">
                <span className="mb-1 block text-[12px] text-ink-2">Start (local time)</span>
                <input type="datetime-local" className={input} required value={form.start} onChange={(e) => setForm({ ...form, start: e.target.value })} />
              </label>
              <label className="block">
                <span className="mb-1 block text-[12px] text-ink-2">End (optional)</span>
                <input type="datetime-local" className={input} value={form.end} onChange={(e) => setForm({ ...form, end: e.target.value })} />
              </label>
            </div>
            {formError !== undefined && <ErrorState error={formError} />}
            <Button variant="primary" type="submit" busy={saving} className="w-full">Create incident</Button>
          </form>
        </Panel>

        <Panel
          title="Incidents"
          bodyClassName="p-0"
          actions={
            <select value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }} className="rounded border border-line bg-surface-0 px-1.5 py-1 text-[12px]">
              <option value="">all statuses</option>
              {["open", "investigating", "completed", "failed"].map((s) => <option key={s}>{s}</option>)}
            </select>
          }
        >
          {list.error && <div className="p-4"><ErrorState error={list.error} onRetry={list.reload} /></div>}
          {list.loading && !list.data && <div className="px-4"><LoadingState /></div>}
          {list.data?.items.length === 0 && <EmptyState title="No incidents match" />}
          {!!list.data?.items.length && (
            <Table head={["Incident", "Service", "Severity", "Status", "Window", "Actions"]}>
              {list.data.items.map((i) => (
                <tr key={i.id}>
                  <td className={`${td} max-w-72`}>
                    <div className="font-medium">{i.title}</div>
                    <div className="truncate text-[11px] text-ink-3" title={i.description}>{i.description}</div>
                  </td>
                  <td className={td}>{i.affected_service}</td>
                  <td className={td}><SeverityBadge severity={i.severity} /></td>
                  <td className={td}><StatusPill status={i.status} /></td>
                  <td className={`${td} whitespace-nowrap text-[12px] text-ink-2`}>
                    {fmtDateTime(i.start_time)}
                    <div className="text-ink-3">→ {i.end_time ? fmtDateTime(i.end_time) : "ongoing"}</div>
                  </td>
                  <td className={td}>
                    <div className="flex flex-col items-start gap-1.5">
                      <InvestigateButton incident={i} onStarted={list.reload} />
                      <div className="flex gap-3 text-[12px]">
                        <Link className="text-accent" to={`/incidents/${i.id}/investigation`}>Workspace</Link>
                        {i.status === "completed" && <Link className="text-accent" to={`/incidents/${i.id}/report`}>Report</Link>}
                      </div>
                    </div>
                  </td>
                </tr>
              ))}
            </Table>
          )}
          {list.data && list.data.total > PAGE && (
            <div className="flex items-center justify-between border-t border-line px-4 py-2 text-[12px] text-ink-3">
              <span>
                {offset + 1}–{Math.min(offset + PAGE, list.data.total)} of {list.data.total}
              </span>
              <div className="flex gap-2">
                <Button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</Button>
                <Button disabled={offset + PAGE >= list.data.total} onClick={() => setOffset(offset + PAGE)}>Next</Button>
              </div>
            </div>
          )}
        </Panel>
      </div>
    </div>
  );
}
