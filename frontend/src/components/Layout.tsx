import { Activity, FlaskConical, LayoutDashboard, Network, Settings, Siren } from "lucide-react";
import { Link, NavLink, Outlet } from "react-router-dom";
import { useApi } from "../hooks/useApi";
import type { BackendHealth, LlmStatus } from "../types/api";
import { Badge, StatusPill, Tip, cx } from "./ui";

const NAV = [
  { to: "/overview", label: "Overview", icon: LayoutDashboard, end: true },
  { to: "/services", label: "Services", icon: Network },
  { to: "/incidents", label: "Incidents", icon: Siren },
  { to: "/scenarios", label: "Demo scenarios", icon: FlaskConical },
  { to: "/settings", label: "System settings", icon: Settings },
];

export function Layout() {
  const health = useApi<BackendHealth>("/health", 15000);
  const llm = useApi<LlmStatus>("/llm/status", 30000);
  const mode = health.data?.agent_mode;
  return (
    <div className="flex h-full">
      <aside className="hidden w-52 shrink-0 flex-col border-r border-line bg-surface-1 md:flex">
        <Link to="/" title="OpsLens home" className="flex items-center gap-2 border-b border-line px-4 py-3.5 hover:bg-surface-2">
          <Activity size={18} className="text-accent" />
          <span className="text-[15px] font-semibold tracking-tight">OpsLens</span>
        </Link>
        <nav className="flex flex-1 flex-col gap-0.5 p-2">
          {NAV.map(({ to, label, icon: Icon, end }) => (
            <NavLink
              key={to}
              to={to}
              end={end}
              className={({ isActive }) =>
                cx(
                  "flex items-center gap-2.5 rounded px-2.5 py-2 text-[13px]",
                  isActive ? "bg-surface-3 text-ink-1" : "text-ink-2 hover:bg-surface-2 hover:text-ink-1",
                )
              }
            >
              <Icon size={15} />
              {label}
            </NavLink>
          ))}
        </nav>
        <div className="border-t border-line p-3 text-[11px] text-ink-3">Read-only diagnostic agent. Recommendations require human review.</div>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-surface-1 px-5 py-2.5">
          <nav className="flex gap-3 md:hidden">
            {NAV.map(({ to, label, end }) => (
              <NavLink key={to} to={to} end={end} className={({ isActive }) => (isActive ? "text-ink-1" : "text-ink-3")}>
                {label.split(" ")[0]}
              </NavLink>
            ))}
          </nav>
          <div className="flex items-center gap-4">
            <StatusPill status={health.error ? "down" : health.data ? "ok" : "unknown"} label={health.error ? "backend unreachable" : "backend"} />
            {llm.data && (
              <Tip text={llm.data.error ?? `Ollama ${llm.data.version ?? ""} at ${llm.data.base_url}`}>
                <StatusPill
                  status={llm.data.reachable ? (llm.data.model_installed ? "ok" : "degraded") : "down"}
                  label={`ollama · ${llm.data.configured_model}`}
                />
              </Tip>
            )}
          </div>
          <div className="flex items-center gap-2">
            {mode === "live" && (
              <Tip text="Investigations use the local LLM for planning, hypotheses and report narrative.">
                <Badge tone="info">LIVE · local LLM</Badge>
              </Tip>
            )}
            {mode === "deterministic_demo" && (
              <Tip text="Deterministic rules replace the LLM. Telemetry, evidence and verification are still real.">
                <Badge tone="warn">DETERMINISTIC DEMO MODE · no LLM</Badge>
              </Tip>
            )}
            {health.data && <Badge>{health.data.environment}</Badge>}
          </div>
        </header>
        <main className="min-w-0 flex-1 overflow-y-auto p-5">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
