import { AlertTriangle, Inbox, Loader2, X } from "lucide-react";
import type { ButtonHTMLAttributes, ReactNode } from "react";
import { errorMessage } from "../api/client";
import type { Verification } from "../types/api";

export function cx(...parts: Array<string | false | null | undefined>) {
  return parts.filter(Boolean).join(" ");
}

export function Panel({
  title,
  actions,
  children,
  className,
  bodyClassName,
}: {
  title?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
  bodyClassName?: string;
}) {
  return (
    <section className={cx("rounded-md border border-line bg-surface-1", className)}>
      {(title || actions) && (
        <header className="flex items-center justify-between gap-3 border-b border-line px-4 py-2.5">
          <h2 className="text-[12px] font-semibold uppercase tracking-wide text-ink-2">{title}</h2>
          <div className="flex items-center gap-2">{actions}</div>
        </header>
      )}
      <div className={cx("p-4", bodyClassName)}>{children}</div>
    </section>
  );
}

export function PageHeader({ title, subtitle, actions }: { title: string; subtitle?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="text-lg font-semibold text-ink-1">{title}</h1>
        {subtitle && <p className="mt-0.5 text-ink-3">{subtitle}</p>}
      </div>
      {actions && <div className="flex items-center gap-2">{actions}</div>}
    </div>
  );
}

type Tone = "ok" | "warn" | "crit" | "info" | "muted";
const toneText: Record<Tone, string> = {
  ok: "text-ok",
  warn: "text-warn",
  crit: "text-crit",
  info: "text-info",
  muted: "text-ink-3",
};
const toneBg: Record<Tone, string> = {
  ok: "bg-ok/12 text-ok border-ok/30",
  warn: "bg-warn/12 text-warn border-warn/30",
  crit: "bg-crit/12 text-crit border-crit/30",
  info: "bg-info/12 text-info border-info/30",
  muted: "bg-surface-3 text-ink-2 border-line",
};
const dotBg: Record<Tone, string> = { ok: "bg-ok", warn: "bg-warn", crit: "bg-crit", info: "bg-info", muted: "bg-ink-3" };

export function statusTone(status: string | null | undefined): Tone {
  switch (status) {
    case "ok":
    case "completed":
    case "verified":
    case "up":
    case "consuming":
    case "pass":
      return "ok";
    case "degraded":
    case "running":
    case "investigating":
    case "pending":
    case "candidate":
    case "paused":
    case "partial":
    case "skipped":
      return "warn";
    case "down":
    case "failed":
    case "unreachable":
    case "rejected":
    case "unavailable":
      return "crit";
    case "open":
    case "info":
      return "info";
    default:
      return "muted";
  }
}

export function Badge({ children, tone = "muted", title }: { children: ReactNode; tone?: Tone; title?: string }) {
  return (
    <span
      title={title}
      className={cx("inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[11px] font-medium", toneBg[tone])}
    >
      {children}
    </span>
  );
}

export function StatusPill({ status, label }: { status: string | null | undefined; label?: string }) {
  const tone = statusTone(status);
  return (
    <span className={cx("inline-flex items-center gap-1.5 text-[12px]", toneText[tone])}>
      <span className={cx("h-2 w-2 rounded-full", dotBg[tone])} />
      {label ?? status ?? "unknown"}
    </span>
  );
}

const verificationTone: Record<Verification, Tone> = { HIGH: "ok", MEDIUM: "info", LOW: "warn", UNVERIFIED: "muted" };
export function VerificationBadge({ level }: { level: Verification }) {
  return (
    <Badge tone={verificationTone[level]} title="Deterministic verification category (not a probability)">
      {level}
    </Badge>
  );
}

export function SeverityBadge({ severity }: { severity: string }) {
  const tone: Tone = severity === "critical" ? "crit" : severity === "high" ? "warn" : severity === "medium" ? "info" : "muted";
  return <Badge tone={tone}>{severity}</Badge>;
}

export function Stat({
  label,
  value,
  hint,
  tone,
}: {
  label: string;
  value: ReactNode;
  hint?: ReactNode;
  tone?: Tone;
}) {
  return (
    <div className="rounded-md border border-line bg-surface-1 px-4 py-3">
      <div className="text-[11px] font-medium uppercase tracking-wide text-ink-3">{label}</div>
      <div className={cx("tabular mt-1 text-xl font-semibold", tone ? toneText[tone] : "text-ink-1")}>{value}</div>
      {hint && <div className="mt-0.5 text-[11px] text-ink-3">{hint}</div>}
    </div>
  );
}

export function Button({
  variant = "secondary",
  busy,
  children,
  className,
  ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "secondary" | "danger" | "ghost"; busy?: boolean }) {
  const styles = {
    primary: "bg-accent text-surface-0 hover:bg-accent/90 border-accent",
    secondary: "bg-surface-2 text-ink-1 hover:bg-surface-3 border-line",
    danger: "bg-crit/10 text-crit hover:bg-crit/20 border-crit/40",
    ghost: "bg-transparent text-ink-2 hover:bg-surface-2 border-transparent",
  }[variant];
  return (
    <button
      {...rest}
      disabled={rest.disabled || busy}
      className={cx(
        "inline-flex items-center justify-center gap-1.5 rounded border px-2.5 py-1.5 text-[12px] font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50",
        styles,
        className,
      )}
    >
      {busy && <Loader2 size={13} className="animate-spin" />}
      {children}
    </button>
  );
}

export function LoadingState({ label = "Loading…" }: { label?: string }) {
  return (
    <div className="flex items-center gap-2 py-6 text-ink-3">
      <Loader2 size={14} className="animate-spin" /> {label}
    </div>
  );
}

export function ErrorState({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  return (
    <div className="flex items-start justify-between gap-3 rounded border border-crit/30 bg-crit/8 px-3 py-2.5 text-crit">
      <div className="flex items-start gap-2">
        <AlertTriangle size={15} className="mt-0.5 shrink-0" />
        <span>{errorMessage(error)}</span>
      </div>
      {onRetry && (
        <Button variant="ghost" onClick={onRetry}>
          Retry
        </Button>
      )}
    </div>
  );
}

export function EmptyState({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center gap-1 py-8 text-center text-ink-3">
      <Inbox size={20} />
      <div className="font-medium text-ink-2">{title}</div>
      {children && <div className="max-w-md text-[12px]">{children}</div>}
    </div>
  );
}

/** Lightweight tooltip (CSS only). */
export function Tip({ text, children }: { text: string; children: ReactNode }) {
  return (
    <span className="group relative inline-flex">
      {children}
      <span className="pointer-events-none absolute bottom-full left-1/2 z-30 mb-1.5 hidden w-max max-w-64 -translate-x-1/2 rounded border border-line bg-surface-3 px-2 py-1 text-[11px] font-normal normal-case tracking-normal text-ink-1 shadow-lg group-hover:block">
        {text}
      </span>
    </span>
  );
}

export function Mono({ children, className }: { children: ReactNode; className?: string }) {
  return <span className={cx("font-mono text-[12px]", className)}>{children}</span>;
}

export function Drawer({ open, title, onClose, children }: { open: boolean; title: ReactNode; onClose: () => void; children: ReactNode }) {
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-40 flex justify-end bg-black/50" onClick={onClose}>
      <aside
        className="h-full w-full max-w-2xl overflow-y-auto border-l border-line bg-surface-1 shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="sticky top-0 flex items-center justify-between border-b border-line bg-surface-1 px-4 py-3">
          <div className="font-semibold">{title}</div>
          <Button variant="ghost" onClick={onClose} aria-label="Close">
            <X size={15} />
          </Button>
        </header>
        <div className="p-4">{children}</div>
      </aside>
    </div>
  );
}

export function JsonView({ value }: { value: unknown }) {
  return (
    <pre className="max-h-96 overflow-auto rounded border border-line bg-surface-0 p-3 font-mono text-[11.5px] leading-relaxed text-ink-2">
      {JSON.stringify(value, null, 2)}
    </pre>
  );
}

export function Table({ head, children, dense }: { head: ReactNode[]; children: ReactNode; dense?: boolean }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-left">
        <thead>
          <tr className="border-b border-line text-[11px] uppercase tracking-wide text-ink-3">
            {head.map((h, i) => (
              <th key={i} className={cx("whitespace-nowrap font-medium", dense ? "px-2 py-1.5" : "px-3 py-2")}>
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="[&>tr]:border-b [&>tr]:border-line/60 [&>tr:last-child]:border-0 [&_td]:align-top">
          {children}
        </tbody>
      </table>
    </div>
  );
}

export const td = "px-3 py-2";
