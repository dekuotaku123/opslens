export type Severity = "critical" | "high" | "medium" | "low";
export type IncidentStatus = "open" | "investigating" | "completed" | "failed";

export interface Page<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface Incident {
  id: string;
  title: string;
  description: string;
  affected_service: string;
  severity: Severity;
  status: IncidentStatus;
  start_time: string;
  end_time: string | null;
  created_at: string;
  updated_at: string;
}

export interface Investigation {
  id: string;
  incident_id: string;
  status: "pending" | "running" | "completed" | "failed";
  mode: "live" | "deterministic_demo";
  model_name: string | null;
  current_node: string | null;
  current_action: string | null;
  rounds_completed: number;
  tool_calls_used: number;
  error: string | null;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
}

export interface Hypothesis {
  category: string;
  service_name: string;
  description: string;
  origin: "rule" | "llm";
  status: "candidate" | "verified" | "rejected" | "unverified";
  verification: Verification;
  supporting_evidence_ids: string[];
  contradicting_evidence_ids: string[];
  missing_evidence: string[];
  explanation: string;
  round: number;
}

export type Verification = "HIGH" | "MEDIUM" | "LOW" | "UNVERIFIED";

export interface InvestigationDetail {
  investigation: Investigation;
  hypotheses: Hypothesis[];
  limits: { max_rounds: number; max_tool_calls: number; max_steps_per_round: number };
}

export interface InvestigationEvent {
  seq: number;
  node: string;
  event_type: string;
  status: "pending" | "running" | "completed" | "failed" | "skipped";
  summary: string;
  tool_name: string | null;
  arguments: Record<string, unknown> | null;
  duration_ms: number | null;
  evidence_ids: string[];
  error: string | null;
  round: number;
  created_at: string;
}

export interface Signal {
  kind: string;
  service: string;
  strength: "strong" | "weak";
  detail: string;
}

export interface Evidence {
  evidence_id: string;
  source_type: string;
  source_name: string;
  observed_at: string;
  collected_at: string;
  window_start: string | null;
  window_end: string | null;
  service_name: string | null;
  query_description: string;
  summary: string;
  relevant_fields: Record<string, unknown>;
  signals: Signal[];
  source_reference: string;
  tool_name: string;
  round: number;
}

export interface EvidenceBrief {
  evidence_id: string;
  source_type: string;
  service: string | null;
  summary: string;
  source_reference: string;
  observed_at: string;
}

export interface ReportContent {
  title: string;
  incident_description: string;
  severity: string;
  affected_services: string[];
  detection_time: string;
  investigation_window: { start: string; end: string };
  investigation_started_at: string;
  investigation_duration_seconds: number;
  root_cause: null | {
    category: string;
    service: string;
    summary: string;
    verification: Verification;
    explanation: string;
    origin: string;
  };
  verdict: string;
  verification_category: Verification;
  supporting_evidence: EvidenceBrief[];
  contradicting_evidence: EvidenceBrief[];
  alternative_hypotheses: Array<{
    category: string;
    service: string;
    description: string;
    status: string;
    verification: Verification;
    explanation: string;
    origin: string;
  }>;
  timeline: Array<{ time: string; node: string; status: string; summary: string; tool_name: string | null }>;
  deployment_correlations: Array<EvidenceBrief & { note: string; within_correlation_window: boolean }>;
  metrics: Array<{
    evidence_id: string;
    service: string;
    metric: string;
    unit: string;
    values: [number, number][];
    baseline_mean: number | null;
    incident_mean: number | null;
    summary: string;
  }>;
  log_excerpts: Array<{
    evidence_id: string;
    timestamp: string;
    event: string;
    level: string | null;
    message: string;
    trace_id: string | null;
    version: string | null;
  }>;
  trace_ids: string[];
  recommended_remediation: string[];
  remediation_note: string;
  post_remediation_verification: string[];
  remaining_uncertainty: string[];
  evidence_references: string[];
  narrative_source: "llm" | "deterministic";
  agent_mode: string;
  model: string | null;
  rejected_references: string[];
}

export interface Report {
  id: string;
  investigation_id: string;
  incident_id: string;
  created_at: string;
  verification: Verification;
  narrative_source: string;
  content: ReportContent;
}

export interface ServiceHealth {
  service: string;
  status: string;
  version?: string;
  response_ms?: number;
  checks?: Record<string, { status: string; latency_ms?: number; error?: string }>;
  consumer?: { state: string; processed: number };
  error?: string;
}

export interface ServiceItem {
  id: string;
  display_name: string;
  kind: string;
  description: string;
  depends_on: string[];
  metrics: string[];
  health: ServiceHealth | null;
}

export interface GraphPayload {
  entrypoint: string;
  nodes: Array<{ id: string; label: string; kind: string; description: string }>;
  edges: Array<{ source: string; target: string; protocol: string; operation: string; sync: boolean }>;
}

export type MetricValues = Partial<Record<string, number | null>> & { up?: boolean | null };

export interface MetricsSummary {
  generated_at: string;
  services: Record<string, MetricValues>;
  units: Record<string, string>;
}

export interface ServiceSeries {
  service: string;
  start: string;
  end: string;
  step_seconds: number;
  series: Record<string, { unit: string; points: [number, number][] }>;
}

export interface ScenarioRun {
  id: string;
  scenario_id: string;
  run_type: "manual" | "full_demo";
  status: string;
  phase: string | null;
  started_at: string;
  expires_at: string | null;
  stopped_at: string | null;
  incident_id: string | null;
  observations: Record<string, unknown>;
  error: string | null;
}

export interface Scenario {
  id: string;
  name: string;
  description: string;
  faults: Array<{ service: string; fault: string; params: Record<string, unknown> }>;
  incident_template: { title: string; description: string; affected_service: string; severity: string };
  expected_observations: Array<{ description: string; service: string; metric: string }>;
  test_procedure: string;
  traffic: { rps: number; concurrency: number };
  default_duration_s: number;
  simulated_label: string | null;
  records_deployment: boolean;
}

export interface ScenarioStatus {
  scenario: Scenario;
  latest_run: ScenarioRun | null;
  active_faults: Record<string, Record<string, unknown>>;
  fault_injection_enabled: boolean;
}

export interface LlmStatus {
  provider: string;
  base_url: string;
  configured_model: string;
  mode: string;
  reachable: boolean;
  version: string | null;
  model_installed: boolean;
  installed_models: string[];
  error: string | null;
}

export interface BackendHealth {
  status: string;
  environment: string;
  agent_mode: "live" | "deterministic_demo";
  fault_injection_enabled: boolean;
}

export interface DependencyCheck {
  status: string;
  latency_ms?: number;
  error?: string | null;
  url?: string;
  http_status?: number;
  model?: string;
  model_installed?: boolean;
  version?: string | null;
}
