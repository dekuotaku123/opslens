import {
  Activity,
  ArrowRight,
  BrainCircuit,
  CheckCircle2,
  Cpu,
  FileSearch,
  FileText,
  FlaskConical,
  GitBranch,
  Lock,
  Network,
  Radar,
  ScanSearch,
  ShieldCheck,
  Siren,
  Sparkles,
  Workflow,
} from "lucide-react";
import { useEffect, useRef, useState, type CSSProperties, type MouseEvent, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../hooks/useApi";
import type { BackendHealth, LlmStatus, ServiceItem } from "../types/api";
import { cx } from "../components/ui";

/* ------------------------------------------------------------------ motion helpers */

function prefersReducedMotion() {
  return typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

/** Adds `is-visible` to every [data-reveal] element inside the root once it scrolls into view. */
function useReveal() {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const root = ref.current;
    if (!root) return;
    const items = root.querySelectorAll<HTMLElement>("[data-reveal]");
    if (prefersReducedMotion() || !("IntersectionObserver" in window)) {
      items.forEach((el) => el.classList.add("is-visible"));
      return;
    }
    const io = new IntersectionObserver(
      (entries) =>
        entries.forEach((e) => {
          if (e.isIntersecting) {
            e.target.classList.add("is-visible");
            io.unobserve(e.target);
          }
        }),
      { threshold: 0.15, rootMargin: "0px 0px -40px 0px" },
    );
    items.forEach((el) => io.observe(el));
    return () => io.disconnect();
  }, []);
  return ref;
}

function CountUp({ to, suffix = "", duration = 1400 }: { to: number; suffix?: string; duration?: number }) {
  const [value, setValue] = useState(prefersReducedMotion() ? to : 0);
  const ref = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    if (prefersReducedMotion()) return;
    const el = ref.current;
    if (!el) return;
    let frame = 0;
    const io = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) return;
      io.disconnect();
      const start = performance.now();
      const step = (now: number) => {
        const p = Math.min(1, (now - start) / duration);
        setValue(Math.round(to * (1 - Math.pow(1 - p, 3))));
        if (p < 1) frame = requestAnimationFrame(step);
      };
      frame = requestAnimationFrame(step);
    });
    io.observe(el);
    return () => {
      io.disconnect();
      cancelAnimationFrame(frame);
    };
  }, [to, duration]);
  return (
    <span ref={ref} className="tabular">
      {value}
      {suffix}
    </span>
  );
}

/** Card with a soft light that follows the pointer. */
function SpotlightCard({ children, className, style }: { children: ReactNode; className?: string; style?: CSSProperties }) {
  const onMove = (e: MouseEvent<HTMLDivElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    e.currentTarget.style.setProperty("--mx", `${e.clientX - r.left}px`);
    e.currentTarget.style.setProperty("--my", `${e.clientY - r.top}px`);
  };
  return (
    <div onMouseMove={onMove} className={cx("spotlight-card", className)} style={style}>
      {children}
    </div>
  );
}

/* ------------------------------------------------------------------ hero console */

type Line = { kind: "incident" | "plan" | "tool" | "hypo" | "verify"; label: string; text: ReactNode };

const CONSOLE: Line[] = [
  { kind: "incident", label: "incident", text: <>Checkout API p95 latency spike · <b>order-service</b></> },
  { kind: "plan", label: "plan", text: <>inspect_service_dependencies(<span className="text-series-2">order-service</span>)</> },
  { kind: "tool", label: "tool", text: <>query_metrics latency_p95 payment-service → <b className="text-crit">0.09 s → 2.21 s</b> (23×)</> },
  { kind: "tool", label: "tool", text: <>search_traces slow → <b>payment.provider.authorize</b> dominates 5/5 traces</> },
  { kind: "tool", label: "tool", text: <>get_deployment_history payment-service → no change in window</> },
  { kind: "hypo", label: "hypothesis", text: <>service_latency_regression @ <b>payment-service</b></> },
  { kind: "verify", label: "verified", text: <><b className="text-ok">HIGH</b> · 2 independent sources · 0 contradictions</> },
];

const KIND_STYLE: Record<Line["kind"], string> = {
  incident: "text-crit border-crit/40 bg-crit/10",
  plan: "text-accent border-accent/40 bg-accent/10",
  tool: "text-series-2 border-series-2/40 bg-series-2/10",
  hypo: "text-series-4 border-series-4/40 bg-series-4/10",
  verify: "text-ok border-ok/40 bg-ok/10",
};

/** Deterministic latency series: calm baseline, then the injected regression. */
function latencyPath(width: number, height: number) {
  const n = 48;
  const pts: Array<[number, number]> = [];
  for (let i = 0; i < n; i++) {
    const wobble = Math.sin(i * 1.7) * 0.025 + Math.cos(i * 0.9) * 0.02;
    const v = i < 26 ? 0.1 + wobble : i < 29 ? 0.1 + (i - 25) * 0.65 : 2.2 + wobble * 4;
    pts.push([(i / (n - 1)) * width, height - 6 - (v / 2.5) * (height - 14)]);
  }
  const line = pts.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
  return { line, area: `${line} L${width},${height} L0,${height} Z`, spikeX: pts[26][0] };
}

function HeroConsole() {
  const [shown, setShown] = useState(prefersReducedMotion() ? CONSOLE.length : 1);
  useEffect(() => {
    if (prefersReducedMotion()) return;
    const id = setInterval(() => setShown((s) => (s >= CONSOLE.length + 3 ? 1 : s + 1)), 1100);
    return () => clearInterval(id);
  }, []);
  const { line, area, spikeX } = latencyPath(320, 90);
  const visible = Math.min(shown, CONSOLE.length);
  const done = visible === CONSOLE.length;

  return (
    <div className="hero-console relative">
      <div className="absolute -inset-6 -z-10 rounded-[28px] bg-gradient-to-br from-accent/25 via-series-4/15 to-series-2/20 blur-3xl" />
      <div className="overflow-hidden rounded-2xl border border-line-strong/80 bg-surface-1/85 shadow-2xl shadow-black/50 backdrop-blur-xl">
        <div className="flex items-center gap-2 border-b border-line px-4 py-2.5">
          <span className="h-2.5 w-2.5 rounded-full bg-crit/70" />
          <span className="h-2.5 w-2.5 rounded-full bg-warn/70" />
          <span className="h-2.5 w-2.5 rounded-full bg-ok/70" />
          <span className="ml-3 font-mono text-[11px] text-ink-3">opslens · investigation workspace</span>
          <span className={cx("ml-auto flex items-center gap-1.5 font-mono text-[10px]", done ? "text-ok" : "text-info")}>
            <span className={cx("h-1.5 w-1.5 rounded-full", done ? "bg-ok" : "animate-pulse bg-info")} />
            {done ? "report ready" : "investigating"}
          </span>
        </div>

        <div className="border-b border-line px-4 pt-3 pb-2">
          <div className="mb-1 flex items-center justify-between font-mono text-[10px] text-ink-3">
            <span>checkout p95 latency</span>
            <span className="text-crit">fault injected ▲</span>
          </div>
          <svg viewBox="0 0 320 90" className="h-24 w-full" preserveAspectRatio="none" aria-hidden>
            <defs>
              <linearGradient id="lat-fill" x1="0" x2="0" y1="0" y2="1">
                <stop offset="0%" stopColor="var(--color-crit)" stopOpacity="0.35" />
                <stop offset="100%" stopColor="var(--color-crit)" stopOpacity="0" />
              </linearGradient>
              <linearGradient id="lat-stroke" x1="0" x2="1" y1="0" y2="0">
                <stop offset="0%" stopColor="var(--color-series-1)" />
                <stop offset="52%" stopColor="var(--color-series-1)" />
                <stop offset="60%" stopColor="var(--color-crit)" />
                <stop offset="100%" stopColor="var(--color-crit)" />
              </linearGradient>
            </defs>
            {[22, 45, 68].map((y) => (
              <line key={y} x1="0" x2="320" y1={y} y2={y} stroke="var(--color-line)" strokeDasharray="2 4" />
            ))}
            <line x1={spikeX} x2={spikeX} y1="0" y2="90" stroke="var(--color-crit)" strokeOpacity="0.5" strokeDasharray="3 3" />
            <path d={area} fill="url(#lat-fill)" className="chart-area" />
            <path d={line} fill="none" stroke="url(#lat-stroke)" strokeWidth="2" className="chart-line" pathLength={1} />
          </svg>
        </div>

        <ol className="space-y-1.5 px-4 py-3 font-mono text-[11.5px] leading-relaxed">
          {CONSOLE.slice(0, visible).map((l, i) => (
            <li key={i} className="console-line flex items-start gap-2">
              <span className={cx("mt-px shrink-0 rounded border px-1.5 text-[9.5px] uppercase tracking-wide", KIND_STYLE[l.kind])}>
                {l.label}
              </span>
              <span className="text-ink-2">{l.text}</span>
            </li>
          ))}
          {!done && (
            <li className="flex items-center gap-2 text-ink-3">
              <span className="caret" />
            </li>
          )}
        </ol>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ live status */

function LiveStrip() {
  const health = useApi<BackendHealth>("/health", 15000);
  const llm = useApi<LlmStatus>("/llm/status", 30000);
  const services = useApi<{ items: ServiceItem[] }>("/services", 30000);
  const items = services.data?.items ?? [];
  const healthy = items.filter((s) => s.health?.status === "ok").length;

  const chips: Array<{ ok: boolean | undefined; label: string }> = [
    { ok: health.error ? false : health.data ? true : undefined, label: health.error ? "backend offline" : "backend online" },
    {
      ok: llm.data ? llm.data.reachable && llm.data.model_installed : llm.error ? false : undefined,
      label: llm.data ? `${llm.data.configured_model} on Ollama` : "local model",
    },
    {
      ok: items.length ? healthy === items.length : services.error ? false : undefined,
      label: items.length ? `${healthy}/${items.length} services healthy` : "services",
    },
    {
      ok: health.data ? true : undefined,
      label: health.data?.agent_mode === "deterministic_demo" ? "deterministic demo mode" : "live agent mode",
    },
  ];
  return (
    <div className="flex flex-wrap gap-2">
      {chips.map((c) => (
        <span
          key={c.label}
          className="flex items-center gap-1.5 rounded-full border border-line bg-surface-1/70 px-3 py-1 text-[11.5px] text-ink-2 backdrop-blur"
        >
          <span
            className={cx(
              "h-1.5 w-1.5 rounded-full",
              c.ok === undefined ? "bg-ink-3" : c.ok ? "live-dot bg-ok" : "bg-crit",
            )}
          />
          {c.label}
        </span>
      ))}
    </div>
  );
}

/* ------------------------------------------------------------------ pipeline */

const STEPS = [
  { icon: Siren, title: "Detect", text: "An incident opens with the affected service and time window." },
  { icon: BrainCircuit, title: "Plan", text: "The local model picks the next allowlisted tool from what it already knows." },
  { icon: ScanSearch, title: "Collect", text: "Metrics, logs, traces, deploys and health become typed evidence." },
  { icon: Sparkles, title: "Hypothesize", text: "Candidate root causes, each tied to specific evidence IDs." },
  { icon: ShieldCheck, title: "Verify", text: "Deterministic code grades every claim. Invented evidence is rejected." },
  { icon: FileText, title: "Report", text: "An evidence-referenced report, ready for human review." },
];

function Pipeline() {
  return (
    <div className="relative">
      <div className="pipeline-track absolute top-7 right-[8%] left-[8%] hidden h-px lg:block">
        <span className="pipeline-pulse" />
      </div>
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-6">
        {STEPS.map(({ icon: Icon, title, text }, i) => (
          <div key={title} data-reveal className="reveal text-center" style={{ "--delay": `${i * 90}ms` } as CSSProperties}>
            <div className="step-node relative mx-auto mb-4 flex h-14 w-14 items-center justify-center rounded-2xl border border-line-strong bg-surface-2">
              <Icon size={22} className="text-accent" />
              <span className="absolute -top-2 -right-2 flex h-5 w-5 items-center justify-center rounded-full bg-surface-3 font-mono text-[10px] text-ink-2 ring-1 ring-line-strong">
                {i + 1}
              </span>
            </div>
            <h3 className="mb-1 text-[14px] font-semibold text-ink-1">{title}</h3>
            <p className="text-[12.5px] leading-relaxed text-ink-2/80">{text}</p>
          </div>
        ))}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ architecture */

type Node = { id: string; x: number; y: number; label: string; sub: string; tone: string };

const NODES: Node[] = [
  { id: "order", x: 70, y: 150, label: "order-service", sub: "checkout", tone: "var(--color-series-1)" },
  { id: "user", x: 250, y: 60, label: "user-service", sub: "lookups", tone: "var(--color-series-1)" },
  { id: "payment", x: 250, y: 240, label: "payment-service", sub: "authorise", tone: "var(--color-series-1)" },
  { id: "otel", x: 430, y: 40, label: "Telemetry pipeline", sub: "OTLP · /metrics scrape", tone: "var(--color-series-2)" },
  { id: "pg", x: 430, y: 170, label: "PostgreSQL", sub: "orders · payments", tone: "var(--color-series-3)" },
  { id: "redis", x: 430, y: 300, label: "Redis Stream", sub: "settlements", tone: "var(--color-series-3)" },
  { id: "worker", x: 610, y: 300, label: "payment-worker", sub: "consumer group", tone: "var(--color-series-1)" },
  { id: "prom", x: 610, y: 40, label: "Prometheus", sub: "metrics", tone: "var(--color-series-2)" },
  { id: "loki", x: 610, y: 110, label: "Loki", sub: "logs", tone: "var(--color-series-2)" },
  { id: "tempo", x: 610, y: 180, label: "Tempo", sub: "traces", tone: "var(--color-series-2)" },
  { id: "agent", x: 790, y: 110, label: "OpsLens agent", sub: "Qwen 3.5 4B · local", tone: "var(--color-series-4)" },
];

const EDGES: Array<[string, string, "req" | "tel" | "agent"]> = [
  ["order", "user", "req"],
  ["order", "payment", "req"],
  ["user", "pg", "req"],
  ["payment", "pg", "req"],
  ["payment", "redis", "req"],
  ["redis", "worker", "req"],
  ["user", "otel", "tel"],
  ["payment", "otel", "tel"],
  ["otel", "loki", "tel"],
  ["otel", "tempo", "tel"],
  ["otel", "prom", "tel"],
  ["prom", "agent", "agent"],
  ["loki", "agent", "agent"],
  ["tempo", "agent", "agent"],
];

function Architecture() {
  const byId = Object.fromEntries(NODES.map((n) => [n.id, n]));
  const W = 132;
  const H = 46;
  return (
    <svg viewBox="0 -10 870 360" className="h-auto w-full" role="img" aria-label="OpsLens architecture: microservices emit telemetry that the local agent investigates">
      <defs>
        <filter id="glow" x="-50%" y="-50%" width="200%" height="200%">
          <feGaussianBlur stdDeviation="6" result="b" />
          <feMerge>
            <feMergeNode in="b" />
            <feMergeNode in="SourceGraphic" />
          </feMerge>
        </filter>
      </defs>
      {EDGES.map(([a, b, kind]) => {
        const s = byId[a];
        const t = byId[b];
        const mx = (s.x + t.x) / 2;
        const d = `M${s.x},${s.y} C${mx},${s.y} ${mx},${t.y} ${t.x},${t.y}`;
        const color = kind === "req" ? "var(--color-series-1)" : kind === "tel" ? "var(--color-series-2)" : "var(--color-series-4)";
        return (
          <g key={`${a}-${b}`}>
            <path d={d} fill="none" stroke="var(--color-line-strong)" strokeWidth="1.2" />
            <path d={d} fill="none" stroke={color} strokeWidth="1.6" strokeOpacity="0.85" className={cx("flow", kind === "agent" && "flow-fast")} />
          </g>
        );
      })}
      {NODES.map((n) => (
        <g key={n.id} transform={`translate(${n.x - W / 2}, ${n.y - H / 2})`} className="arch-node">
          <rect
            width={W}
            height={H}
            rx="10"
            fill="var(--color-surface-2)"
            stroke={n.tone}
            strokeOpacity={n.id === "agent" ? 0.9 : 0.45}
            filter={n.id === "agent" ? "url(#glow)" : undefined}
          />
          <text x={W / 2} y="20" textAnchor="middle" fill="var(--color-ink-1)" fontSize="12" fontWeight="600">
            {n.label}
          </text>
          <text x={W / 2} y="35" textAnchor="middle" fill="var(--color-ink-3)" fontSize="10">
            {n.sub}
          </text>
        </g>
      ))}
    </svg>
  );
}

/* ------------------------------------------------------------------ features */

const FEATURES = [
  { icon: Cpu, title: "Fully local inference", text: "Qwen 3.5 4B runs in Ollama on your own GPU. No paid APIs, no cloud inference, no hosted monitoring." },
  { icon: Radar, title: "Real telemetry", text: "Prometheus metrics, Loki logs and Tempo traces, with context propagated through HTTP and Redis Streams." },
  { icon: Workflow, title: "Bounded agent loop", text: "A 13-node LangGraph with hard limits on rounds, tool calls, timeouts and result sizes." },
  { icon: Lock, title: "Seven allowlisted tools", text: "Read-only by design: templated PromQL, scoped log and trace search, and a least-privilege DB role." },
  { icon: ShieldCheck, title: "Injection resistant", text: "Raw telemetry text never reaches the model. It sees deterministic summaries fenced as untrusted data." },
  { icon: FlaskConical, title: "Five fault scenarios", text: "Latency, pool exhaustion, memory pressure, queue backlog and a bad deploy, each with recovery checks." },
];

const LEVELS = [
  { level: "HIGH", tone: "ok", text: "Independent primary sources agree, aligned in time, nothing contradicts." },
  { level: "MEDIUM", tone: "info", text: "Supported by evidence, but from fewer sources or with weaker alignment." },
  { level: "LOW", tone: "warn", text: "Plausible, thinly supported, or partly contradicted." },
  { level: "UNVERIFIED", tone: "muted", text: "No usable evidence. The model's confidence counts for nothing." },
] as const;

const LEVEL_STYLE = {
  ok: "border-ok/40 bg-ok/10 text-ok",
  info: "border-info/40 bg-info/10 text-info",
  warn: "border-warn/40 bg-warn/10 text-warn",
  muted: "border-line-strong bg-surface-3 text-ink-3",
};

/* ------------------------------------------------------------------ page */

function Section({ id, eyebrow, title, intro, children }: { id?: string; eyebrow: string; title: ReactNode; intro?: string; children: ReactNode }) {
  return (
    <section id={id} className="relative mx-auto max-w-6xl scroll-mt-20 px-6 py-24">
      <div data-reveal className="reveal mb-12 max-w-2xl">
        <div className="mb-3 font-mono text-[11px] tracking-[0.2em] text-accent uppercase">{eyebrow}</div>
        <h2 className="text-3xl font-semibold tracking-tight text-ink-1 md:text-4xl">{title}</h2>
        {intro && <p className="mt-4 text-[15px] leading-relaxed text-ink-2">{intro}</p>}
      </div>
      {children}
    </section>
  );
}

export function Home() {
  const root = useReveal();

  return (
    <div ref={root} className="landing relative h-full overflow-x-hidden overflow-y-auto text-[14px]">
      {/* backdrop */}
      <div className="pointer-events-none fixed inset-0 -z-0" aria-hidden>
        <div className="landing-grid absolute inset-0" />
        <div className="orb orb-a" />
        <div className="orb orb-b" />
        <div className="orb orb-c" />
      </div>

      {/* nav */}
      <header className="sticky top-0 z-30 border-b border-line/60 bg-surface-0/70 backdrop-blur-xl">
        <div className="mx-auto flex max-w-6xl items-center gap-6 px-6 py-3">
          <Link to="/" className="flex items-center gap-2">
            <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-gradient-to-br from-accent to-series-4 shadow-lg shadow-accent/30">
              <Activity size={15} className="text-surface-0" strokeWidth={2.5} />
            </span>
            <span className="text-[15px] font-semibold tracking-tight">OpsLens</span>
          </Link>
          <nav className="hidden gap-5 text-[13px] text-ink-3 md:flex">
            <a href="#how" className="transition-colors hover:text-ink-1">How it works</a>
            <a href="#architecture" className="transition-colors hover:text-ink-1">Architecture</a>
            <a href="#features" className="transition-colors hover:text-ink-1">Features</a>
            <a href="#verification" className="transition-colors hover:text-ink-1">Verification</a>
          </nav>
          <Link
            to="/overview"
            className="ml-auto flex items-center gap-1.5 rounded-lg border border-line-strong bg-surface-2 px-3.5 py-1.5 text-[13px] font-medium text-ink-1 transition hover:border-accent/60 hover:bg-surface-3"
          >
            Open workspace <ArrowRight size={14} />
          </Link>
        </div>
      </header>

      <main className="relative z-10">
        {/* hero */}
        <section className="mx-auto grid max-w-6xl items-center gap-14 px-6 pt-20 pb-24 lg:grid-cols-[1.05fr_1fr] lg:pt-28">
          <div>
            <div className="hero-in mb-6 inline-flex items-center gap-2 rounded-full border border-accent/30 bg-accent/10 px-3 py-1 text-[12px] text-accent" style={{ "--delay": "0ms" } as CSSProperties}>
              <Sparkles size={13} /> Agentic incident investigation · 100% local
            </div>
            <h1 className="hero-in text-[42px] leading-[1.05] font-semibold tracking-tight text-ink-1 md:text-[58px]" style={{ "--delay": "80ms" } as CSSProperties}>
              Find the root cause
              <br />
              <span className="gradient-text">before the war room fills up.</span>
            </h1>
            <p className="hero-in mt-6 max-w-xl text-[16px] leading-relaxed text-ink-2" style={{ "--delay": "160ms" } as CSSProperties}>
              OpsLens sends a tool-using AI agent through your metrics, logs, traces and deploy history. Then it checks
              every conclusion with deterministic code, so the report holds up when someone asks
              <em className="text-ink-1 not-italic"> "how do you know?"</em>
            </p>
            <div className="hero-in mt-8 flex flex-wrap gap-3" style={{ "--delay": "240ms" } as CSSProperties}>
              <Link
                to="/overview"
                className="cta-primary group flex items-center gap-2 rounded-xl px-5 py-3 text-[14px] font-semibold text-surface-0"
              >
                Launch workspace
                <ArrowRight size={16} className="transition-transform group-hover:translate-x-0.5" />
              </Link>
              <Link
                to="/scenarios"
                className="flex items-center gap-2 rounded-xl border border-line-strong bg-surface-1/70 px-5 py-3 text-[14px] font-medium text-ink-1 backdrop-blur transition hover:border-accent/50"
              >
                <FlaskConical size={16} className="text-accent" /> Run a live demo
              </Link>
            </div>
            <div className="hero-in mt-8" style={{ "--delay": "320ms" } as CSSProperties}>
              <LiveStrip />
            </div>
          </div>
          <div className="hero-in" style={{ "--delay": "200ms" } as CSSProperties}>
            <HeroConsole />
          </div>
        </section>

        {/* stats */}
        <section className="mx-auto max-w-6xl px-6">
          <div data-reveal className="reveal grid grid-cols-2 overflow-hidden rounded-2xl border border-line bg-surface-1/60 backdrop-blur md:grid-cols-4">
            {[
              { value: 7, suffix: "", label: "allowlisted read-only tools" },
              { value: 12, suffix: "", label: "max tool calls per investigation" },
              { value: 5, suffix: "", label: "recoverable fault scenarios" },
              { value: 0, suffix: "", label: "cloud API calls", fixed: "0" },
            ].map((s, i) => (
              <div key={s.label} className={cx("px-6 py-7", i > 0 && "md:border-l", i % 2 === 1 && "border-l", i >= 2 && "border-t md:border-t-0", "border-line")}>
                <div className="gradient-text text-4xl font-semibold tracking-tight">
                  {s.fixed ?? <CountUp to={s.value} suffix={s.suffix} />}
                </div>
                <div className="mt-1 text-[12.5px] text-ink-3">{s.label}</div>
              </div>
            ))}
          </div>
        </section>

        <Section
          id="how"
          eyebrow="How it works"
          title={<>An investigator, <span className="gradient-text">not a summariser.</span></>}
          intro="The agent decides what to look at next based on the evidence it already holds, within hard limits on rounds and tool calls."
        >
          <Pipeline />
        </Section>

        <Section
          id="architecture"
          eyebrow="Architecture"
          title="A real system to break and investigate."
          intro="Four instrumented microservices, PostgreSQL and a Redis Stream feed Prometheus, Loki and Tempo. The agent reads all three through templated, read-only queries."
        >
          <div data-reveal className="reveal rounded-2xl border border-line bg-surface-1/60 p-4 backdrop-blur md:p-8">
            <Architecture />
            <div className="mt-4 flex flex-wrap justify-center gap-5 text-[11.5px] text-ink-3">
              <span className="flex items-center gap-2"><span className="h-0.5 w-5 bg-series-1" /> service traffic</span>
              <span className="flex items-center gap-2"><span className="h-0.5 w-5 bg-series-2" /> OpenTelemetry signals</span>
              <span className="flex items-center gap-2"><span className="h-0.5 w-5 bg-series-4" /> agent queries</span>
            </div>
          </div>
        </Section>

        <Section
          id="features"
          eyebrow="Features"
          title="Built to be trusted, not just impressive."
        >
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {FEATURES.map(({ icon: Icon, title, text }, i) => (
              <div key={title} data-reveal className="reveal" style={{ "--delay": `${(i % 3) * 90}ms` } as CSSProperties}>
                <SpotlightCard className="h-full rounded-2xl border border-line bg-surface-1/70 p-6 backdrop-blur">
                  <div className="mb-4 flex h-10 w-10 items-center justify-center rounded-xl bg-gradient-to-br from-accent/20 to-series-4/20 ring-1 ring-accent/30">
                    <Icon size={19} className="text-accent" />
                  </div>
                  <h3 className="mb-2 text-[15px] font-semibold text-ink-1">{title}</h3>
                  <p className="text-[13px] leading-relaxed text-ink-2/85">{text}</p>
                </SpotlightCard>
              </div>
            ))}
          </div>
        </Section>

        <Section
          id="verification"
          eyebrow="Deterministic verification"
          title={<>The model proposes. <span className="gradient-text">Code decides.</span></>}
          intro="Each hypothesis is graded from independent primary sources, contradictions and time alignment. Persuasive wording can never upgrade a verdict, and references to evidence that doesn't exist are rejected."
        >
          <div className="grid items-start gap-8 lg:grid-cols-[1fr_1.1fr]">
            <div className="space-y-3">
              {LEVELS.map((l, i) => (
                <div
                  key={l.level}
                  data-reveal
                  className="reveal flex items-start gap-4 rounded-xl border border-line bg-surface-1/70 p-4 backdrop-blur"
                  style={{ "--delay": `${i * 90}ms` } as CSSProperties}
                >
                  <span className={cx("w-28 shrink-0 rounded-md border py-1 text-center font-mono text-[11px] font-semibold tracking-wide", LEVEL_STYLE[l.tone])}>
                    {l.level}
                  </span>
                  <p className="text-[13px] leading-relaxed text-ink-2">{l.text}</p>
                </div>
              ))}
            </div>
            <div data-reveal className="reveal" style={{ "--delay": "150ms" } as CSSProperties}>
              <div className="rounded-2xl border border-line bg-surface-1/80 p-6 backdrop-blur">
                <div className="mb-4 flex items-center gap-2 text-[12px] text-ink-3">
                  <FileSearch size={14} className="text-accent" /> Sample verdict from a live demo run
                </div>
                <div className="mb-5 flex flex-wrap items-center gap-2">
                  <span className="rounded-md border border-ok/40 bg-ok/10 px-2 py-0.5 font-mono text-[11px] font-semibold text-ok">HIGH</span>
                  <span className="font-mono text-[13px] text-ink-1">service_latency_regression</span>
                  <span className="text-ink-3">@</span>
                  <span className="font-mono text-[13px] text-series-2">payment-service</span>
                </div>
                <ul className="space-y-3 text-[13px]">
                  {[
                    { icon: CheckCircle2, cls: "text-ok", text: "Prometheus: payment-service p95 rose 23× (0.096 s → 2.21 s)" },
                    { icon: CheckCircle2, cls: "text-ok", text: "Tempo: payment.provider.authorize dominates every slow trace" },
                    { icon: GitBranch, cls: "text-ink-3", text: "Deployment hypothesis rejected: no release in the window" },
                    { icon: Network, cls: "text-ink-3", text: "Incident reported on order-service, traced upstream to its dependency" },
                  ].map(({ icon: Icon, cls, text }) => (
                    <li key={text} className="flex items-start gap-2.5 text-ink-2">
                      <Icon size={16} className={cx("mt-0.5 shrink-0", cls)} />
                      {text}
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          </div>
        </Section>

        {/* final CTA */}
        <section className="mx-auto max-w-6xl px-6 pb-24">
          <div data-reveal className="reveal cta-panel relative overflow-hidden rounded-3xl border border-line-strong px-8 py-16 text-center">
            <h2 className="mx-auto max-w-2xl text-3xl font-semibold tracking-tight text-ink-1 md:text-4xl">
              Break something. Watch it get diagnosed.
            </h2>
            <p className="mx-auto mt-4 max-w-xl text-[15px] text-ink-2">
              Inject a fault, follow the agent's reasoning live, and read the evidence-backed report, all on this machine.
            </p>
            <div className="mt-8 flex flex-wrap justify-center gap-3">
              <Link to="/overview" className="cta-primary group flex items-center gap-2 rounded-xl px-5 py-3 text-[14px] font-semibold text-surface-0">
                Launch workspace <ArrowRight size={16} className="transition-transform group-hover:translate-x-0.5" />
              </Link>
              <Link
                to="/scenarios"
                className="flex items-center gap-2 rounded-xl border border-line-strong bg-surface-1/70 px-5 py-3 text-[14px] font-medium text-ink-1 transition hover:border-accent/50"
              >
                Demo scenarios
              </Link>
            </div>
          </div>
        </section>

        <footer className="border-t border-line/60">
          <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-3 px-6 py-6 text-[12px] text-ink-3">
            <span className="flex items-center gap-2">
              <Activity size={14} className="text-accent" /> OpsLens · read-only diagnostic agent
            </span>
            <span>Recommendations require human review · MIT licensed</span>
          </div>
        </footer>
      </main>
    </div>
  );
}
