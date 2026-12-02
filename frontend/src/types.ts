// API types mirroring the FastAPI schemas

export interface ProjectMeta {
  project_id: string;
  name: string;
  description: string;
  created_at: number;
  updated_at: number;
  nodes: number;
  edges: number;
  objective?: string;
  milestones?: Milestone[];
  shared_with?: string[];
  report_policy?: ReportPolicy;
}

export type ReportPolicy = "provisional" | "verified_only" | "review_complete";

export interface Milestone {
  id: string;
  title: string;
  due?: string | null;
  status: "open" | "done" | "dropped";
  created_at: number;
  updated_at: number;
}

export interface ActivityEntry {
  id: string;
  project_id: string;
  kind: string;
  actor: string;
  at: number;
  data: Record<string, unknown>;
}

export type CoordinatorSelector = "laya" | "rules";

export interface CoordinatorCandidate {
  key: string;
  action: string;
  kind: "auto" | "human" | "done";
  tool: string | null;
  rationale: string;
  view: string | null;
  meta?: Record<string, unknown>;
}

export interface CoordinatorSelection {
  selector: string;
  fallback_reason: string | null;
  confidence: number | null;
  stop: boolean;
  chosen: string;
  candidates: string[];
}

export interface CoordinatorBlocked {
  action: string;
  status: "blocked";
  reason: string;
  message: string;
  pending_review?: number;
  policy?: ReportPolicy;
}

export interface CoordinatorReport {
  policy: ReportPolicy;
  sources?: number;
  claims?: number;
  accepted?: number;
  provisional?: number;
  relevant_unreviewed?: number;
  excluded_unreviewed?: number;
  eligibility: { eligible: boolean; reason: string; message: string; pending_review?: number };
}

export interface CoordinatorPreview {
  project_id: string;
  selector: CoordinatorSelector;
  computed_at?: number;
  next: CoordinatorCandidate;
  checkpoint?: CheckpointMode | null;
  selection: CoordinatorSelection;
  candidates: CoordinatorCandidate[];
  blocked?: CoordinatorBlocked[];
  report?: CoordinatorReport;
  snapshot: Record<string, unknown>;
}

export interface CoordinatorBudgets {
  max_steps: number;
  max_minutes: number;
  max_research_runs: number;
}

export interface CoordinatorUsage {
  steps: number;
  max_steps: number;
  research_runs: number;
  max_research_runs: number;
  elapsed_minutes: number;
  waiting_minutes?: number;
  max_minutes: number;
}

export interface CoordinatorStep {
  n: number;
  key: string;
  action: string;
  tool: string | null;
  args: Record<string, unknown>;
  rationale: string;
  selection: CoordinatorSelection;
  blocked?: CoordinatorBlocked[];
  status: "completed" | "failed";
  error: string | null;
  result: Record<string, unknown> | null;
  started_at: number;
  duration_ms: number;
  digest_before: string;
  digest_after: string;
  claims_added?: number;
  meta?: Record<string, unknown>;
  approved_by?: "researcher";
}

export type CoordinatorResponse = "approve" | "edit" | "reject" | "choose" | "continue" | "stop";

export interface CoordinatorProposal {
  proposal_id: string;
  kind: "action" | "human";
  key: string;
  action: string;
  tool: string | null;
  rationale: string;
  view: string | null;
  meta: Record<string, unknown>;
  args: Record<string, unknown>;
  editable: string[];
  alternatives: CoordinatorCandidate[];
  blocked: CoordinatorBlocked[];
  checkpoint: CheckpointMode | null;
  responses: CoordinatorResponse[];
  created_at: number;
}

export interface ResearcherDecision {
  at: number;
  proposal_id: string;
  key: string;
  action: string;
  decision: CoordinatorResponse;
  reason?: string;
  args?: Record<string, unknown>;
  alternative_key?: string;
}

export interface ResearcherInput {
  at: number;
  type: "guidance" | "hypothesis" | "note";
  kind?: string;
  text?: string;
}

export interface CoordinatorSession {
  session_id: string;
  project_id: string;
  status:
    | "running" | "awaiting_researcher" | "done" | "waiting_human" | "stopped" | "failed" | "no_progress"
    | "budget_exhausted" | "interrupted";
  stop_reason: string | null;
  selector: CoordinatorSelector;
  autonomous?: boolean;
  budgets: CoordinatorBudgets;
  started_at: number;
  ended_at: number | null;
  steps: CoordinatorStep[];
  needs: { kind: string; message: string; view: string | null; blocked?: CoordinatorBlocked[] } | null;
  error: string | null;
  usage?: CoordinatorUsage;
  transitions?: { from: string; to: string; reason: string; at: number }[];
  decision?: (CoordinatorSelection & { blocked: CoordinatorBlocked[]; report: CoordinatorReport; at: number }) | null;
  proposal?: CoordinatorProposal | null;
  researcher_decisions?: ResearcherDecision[];
  researcher_inputs?: ResearcherInput[];
}

export type CheckpointMode = "ask" | "ask_first_time" | "auto";
export type HypothesisStatus = "open" | "supported" | "refuted" | "inconclusive" | "parked";
export type GuidanceKind = "focus" | "exclude" | "instruction";
export type NoteKind = "note" | "prior_result" | "constraint" | "known_fact" | "data_description";

export interface EvidenceLink {
  node_id: string;
  note: string;
}

export interface HypothesisAssessment {
  verdict: "supported" | "refuted" | "inconclusive" | "insufficient_evidence" | "undetermined";
  supports: EvidenceLink[];
  contradicts: EvidenceLink[];
  related: EvidenceLink[];
  method: "model" | "lexical";
  claims_seen: number;
  assessed_at: number;
  warnings: string[];
  note: string;
}

export interface Hypothesis {
  hypothesis_id: string;
  statement: string;
  rationale: string;
  status: HypothesisStatus;
  status_note?: string;
  priority: number;
  variables: string[];
  created_at: number;
  updated_at: number;
  investigations: { at: number; direction: string; query: string; run_id: string | null; claims_added: number; status: string }[];
  tests: { at: number; analysis_id: string | null; dataset_id: string; operation: string; columns: string[]; status: string }[];
  assessment: HypothesisAssessment | null;
  history: { at: number; actor: string; change: string; fields?: string[] }[];
}

export interface Guidance {
  guidance_id: string;
  kind: GuidanceKind;
  text: string;
  active: boolean;
  created_at: number;
  session_id?: string;
}

export interface CheckpointPolicy {
  policy: Record<string, CheckpointMode>;
  defaults: Record<string, CheckpointMode>;
  modes: CheckpointMode[];
}

export interface ResearcherNote {
  node_id: string;
  title: string;
  content: string;
  kind?: NoteKind;
  timestamp?: number;
}

export interface ProjectOverview {
  project: ProjectMeta;
  counts: Record<string, number>;
  claims_by_review: Record<ReviewStatus, number>;
  claims_by_status: Record<string, number>;
  milestones: { open: number; done: number; next: Milestone | null };
  stale_artifacts: { artifact_id: string; title: string; reasons: string[] }[];
  recent_runs: { run_id: string; query: string; status: string; model_status?: string; started_at: number }[];
  recent_activity: ActivityEntry[];
  notices: { level: "info" | "warning"; message: string }[];
}

export type ReviewStatus = "accepted" | "rejected" | "unreviewed";
export type PriorityTier = "high" | "medium" | "low";

export interface ReviewPriority {
  tier: PriorityTier | "none";
  score: number;
  reasons: string[];
}

export interface ClaimSummary {
  claim_id: string;
  text: string;
  node_type: string;
  status: string;
  origin: string;
  review_status: ReviewStatus;
  extraction_method?: string | null;
  extractor_version?: string | null;
  page?: number | null;
  section?: string | null;
  source_ids: string[];
  source_count?: number;
  source_title: string;
  reviewed_at?: number | null;
  timestamp: number;
  extraction_count?: number;
  resolution?: "created_new" | "matched_existing" | "possible_duplicate";
  possible_duplicate_of?: string | null;
  review_conflict?: string[];
  review_priority?: ReviewPriority;
}

export interface ClaimList {
  claims: ClaimSummary[];
  total: number;
  offset: number;
  limit: number;
  review_counts: Record<ReviewStatus, number>;
  priority_counts?: Record<PriorityTier, number>;
}

export interface ReviewQueue {
  items: (ClaimSummary & { duplicates: ClaimSummary[] })[];
  total: number;
  claims: number;
  priority_counts: Record<PriorityTier, number>;
}

export interface BatchReviewResult {
  decision: ReviewStatus;
  updated: string[];
  errors: Record<string, string>;
}

export interface GraphQualityIssue {
  code: string;
  severity: "error" | "warning" | "info";
  message: string;
  count: number;
  examples: string[];
}

export interface GraphQuality {
  project_id: string;
  healthy: boolean;
  metrics: Record<string, number | string[] | Record<string, number>>;
  issues: GraphQualityIssue[];
}

export interface RelatedClaim {
  node_id: string;
  relation: string;
  direction: "in" | "out";
  text: string;
  status: string;
}

export interface ClaimDetail extends ClaimSummary {
  source?: SourceRecord | null;
  source_content_hash?: string | null;
  superseded_by?: string | null;
  contradictions: RelatedClaim[];
  supersessions: RelatedClaim[];
  review_note: string;
  reviewed_by?: string | null;
  review_history: { from: ReviewStatus; to: ReviewStatus; note?: string; actor?: string; at: number }[];
}

export interface SourceRecord {
  source_id: string;
  citation_key: string;
  title: string;
  authors: string[];
  year?: number | null;
  doi?: string | null;
  arxiv_id?: string | null;
  url?: string | null;
  venue?: string | null;
  status: string;
  access_level?: string;
  claim_count: number;
  provider?: string;
  version: number;
}

export type HighlightKind = "contested" | "stated_gap" | "corroborated" | "single_source" | "rejected";
export type CueKind = "limitation" | "open_question" | "future_work";

export interface ClaimLocation {
  start: number;
  end: number;
  match: "span" | "exact" | "normalized" | "approximate";
  score?: number;
}

export interface PaperClaim extends ClaimSummary {
  highlight: HighlightKind;
  gap_cue: CueKind | null;
  relations: { contradicts: number; supports: number; qualifies: number };
  location: ClaimLocation | null;
}

export interface PaperHighlight extends ClaimLocation {
  claim_id: string;
  kind: HighlightKind;
  review_status: ReviewStatus;
}

export interface GapCue {
  start: number;
  end: number;
  kind: CueKind;
  cue: string;
}

export type GapKind =
  | "conflict" | "author_stated" | "objective_coverage"
  | "uncorroborated" | "untested_hypothesis" | "shallow_evidence";

export interface ResearchGap {
  gap_id: string;
  kind: GapKind;
  severity: "high" | "medium" | "low";
  title: string;
  detail: string;
  claim_ids: string[];
  source_ids: string[];
  evidence: {
    claim_id: string | null;
    text: string;
    source_id: string | null;
    source_title: string;
    review_status?: ReviewStatus;
  }[];
  suggestion: string;
  cue_kind?: CueKind;
  term?: string;
}

export interface ResearchGaps {
  project_id: string;
  objective: string;
  gaps: ResearchGap[];
  total: number;
  counts: Record<GapKind, number>;
  severity_counts: Record<"high" | "medium" | "low", number>;
}

export interface PaperView {
  project_id: string;
  source: {
    source_id: string;
    title: string;
    authors: string[];
    year?: number | null;
    doi?: string | null;
    arxiv_id?: string | null;
    url?: string | null;
    access_status?: string | null;
  };
  text_available: boolean;
  text_kind: "abstract" | "excerpts" | "content" | "full_text" | null;
  text: string;
  truncated: boolean;
  sections: { title: string; page?: number | null; start: number; body_start: number; end: number }[];
  claims: PaperClaim[];
  highlights: PaperHighlight[];
  cues: GapCue[];
  gaps: ResearchGap[];
  stats: Record<string, number>;
}

export interface IngestorInfo {
  parser: string;
  version: string;
  media_type: string;
  extensions: string[];
  available: boolean;
}

export interface PaperIngestResult {
  paper_node_id: string;
  claim_node_ids: string[];
  message: string;
  status?: string;
  warnings?: string[];
  duplicate_of?: string | null;
  parser?: string | null;
  media_type?: string | null;
}

export interface CrossSearchResult {
  query: string;
  requester: string;
  projects_searched: string[];
  results: {
    project_id: string;
    project_name: string;
    shared: boolean;
    node_id: string;
    node_type: string;
    text: string;
    score: number;
    review_status?: ReviewStatus | null;
  }[];
  errors: { project_id: string; error: string }[];
}

export interface RunRecord {
  run_id: string;
  project_id: string;
  session_id?: string;
  query: string;
  status: string;
  stage?: string;
  intent?: string;
  answer: string;
  verdict: string;
  cited_nodes: string[];
  alerts: Alert[];
  validations: Record<string, unknown>[];
  context_usage: ContextUsage;
  external_search?: ExternalSearch;
  research_plan?: ResearchPlan;
  tasks?: TaskProgress[];
  sources?: SourceInfo[];
  citations?: Citation[];
  errors: string[];
  degraded: boolean;
  model_status?: string;
  route?: string;
  route_decision?: RouteInfo;
  thinking?: string;
  structured?: { follow_ups?: string[] } & Record<string, unknown>;
  subagent_findings?: SubagentFinding[];
  started_at: number;
  ended_at?: number;
  events?: WorkflowEvent[];
}

export interface RouteInfo {
  route: string;
  label?: string;
  reason?: string;
  selector?: string;
  confidence?: number | null;
  fallback_reason?: string | null;
}

export interface ActivityItem {
  stage: string;
  status: string;
  message: string;
  ts: number;
}

export interface AgentProgress {
  task_id: string;
  status: string;
  message: string;
}

export interface SubagentFinding {
  task_id: string;
  query: string;
  status: string;
  findings: { statement: string; node_ids: string[] }[];
  gaps: string[];
}

export interface Alert {
  type: string;
  message: string;
  node_id?: string;
  superseded_by?: string;
}

export interface ContextUsage {
  nodes_retrieved?: number;
  nodes_used?: number;
  nodes_dropped?: number;
  tokens_used?: number;
  token_budget?: number;
  context_window?: number;
  allocation?: Record<string, number>;
  tiers?: Record<string, number>;
  selected_node_ids?: string[];
}

export interface ExternalSearch {
  status: string;
  provider?: string;
  errors?: Record<string, string>;
}

export interface WorkflowEvent {
  event?: string;
  kind?: string;
  task_id?: string;
  provider?: string;
  agent?: string;
  text?: string;
  run_id: string;
  stage: string;
  status: string;
  message: string;
  ts: number;
  data?: Record<string, unknown>;
}

export type TaskStatus =
  | "pending" | "running" | "completed" | "partial" | "failed" | "skipped";

export interface ProviderProgress {
  provider: string;
  status: string;
  result_count?: number;
  elapsed_ms?: number;
  error?: string;
}

export interface TaskProgress {
  task_id: string;
  query: string;
  purpose?: string;
  status: TaskStatus;
  providers: ProviderProgress[];
  result_count?: number;
  elapsed_ms?: number;
  reason?: string;
}

export interface ResearchPlan {
  primary_question: string;
  planner: string;
  subtasks: { task_id: string; query: string; purpose?: string; providers: string[] }[];
}

export type AccessStatus = "abstract_only" | "full_text" | "unavailable" | "failed";

export interface SourceInfo {
  source_id: string;
  provider: string;
  source_kind: "academic" | "web";
  title: string;
  url: string;
  access_status: AccessStatus;
  node_ids?: string[];
  task_ids?: string[];
}

export interface Citation {
  node_id: string;
  title?: string;
  source_url?: string;
  access_status?: string;
  provider?: string;
}

export interface HealthResponse {
  status: string;
  version: string;
  graph_nodes: number;
  graph_edges: number;
  persistence: string;
  model_enabled: boolean;
  model_provider?: string;
  model_id?: string;
}

export interface TraceResponse {
  answer_node_id: string;
  provenance_chain: TraceStep[];
  superseded_claims: GraphNode[];
  contradictions: Contradiction[];
  source_papers: GraphNode[];
}

export interface TraceStep {
  node_id: string;
  content: string;
  summary?: string;
  node_type: string;
  status: string;
  edge_relation?: string;
  edge_weight?: number;
}

export interface GraphNode {
  id: string;
  content: string;
  summary?: string;
  node_type: string;
  status: string;
  tags?: string[];
  superseded_by?: string;
  metadata?: Record<string, unknown>;
  timestamp?: number;
}

export interface GraphEdge {
  source_id: string;
  target_id: string;
  relation_type: string;
  weight: number;
  metadata?: Record<string, unknown>;
}

export interface GraphData {
  nodes: GraphNode[];
  edges: GraphEdge[];
}

export interface GraphPage extends GraphData {
  next_cursor: string | null;
  total_nodes: number;
  revision: number;
}

export interface MemoryItem {
  id: string;
  text: string;
  memory_type: string;
  tier: string;
  storage_tier: string;
  validity: string;
  importance: number;
  access_count: number;
  created_at: string;
  proposed_tier?: string | null;
  tier_reason?: string | null;
  tier_router?: string | null;
}

export interface MemoryPage {
  memories: MemoryItem[];
  edges: {
    src: string;
    dst: string;
    relation: string;
    weight: number;
    confidence: number;
    created_by: string;
  }[];
  next_cursor: string | null;
}

export type MemoryTierFilter = "all" | "hot" | "warm" | "cold";

export interface GraphStats {
  total_nodes: number;
  total_edges: number;
  revision: number;
  status_distribution: Record<string, number>;
  type_distribution: Record<string, number>;
}

export interface Contradiction {
  node_id: string;
  content: string;
  relation: string;
  confidence?: number;
  evidence?: string;
}

// ─── Message types for UI chat ───────────────────────────────────────────────

export type MessageRole = "user" | "assistant" | "thinking";

export interface ChatMessage {
  id: string;
  role: MessageRole;
  content: string;
  cited_nodes?: string[];
  alerts?: Alert[];
  verdict?: string;
  model_status?: string;
  external_search?: ExternalSearch;
  context_usage?: ContextUsage;
  sources?: SourceInfo[];
  citations?: Citation[];
  route?: RouteInfo;
  thinking?: string;
  activity?: ActivityItem[];
  agents?: AgentProgress[];
  follow_ups?: string[];
  streaming?: boolean;
  stopped?: boolean;
  timestamp: number;
}

export type StageStatus = "pending" | "active" | "done" | "failed" | "degraded" | "skipped" | "blocked";

export interface StageState {
  [stage: string]: StageStatus;
}

export const WORKFLOW_STAGES = [
  "plan", "retrieve", "read", "memory", "pack", "synthesize", "verify", "persist",
] as const;

export type WorkflowStage = typeof WORKFLOW_STAGES[number];

// ---------------------------------------------------------------------------
// Workstation: datasets, analyses, charts, artifacts
// ---------------------------------------------------------------------------

export interface DatasetColumn {
  name: string;
  dtype: "integer" | "number" | "boolean" | "datetime" | "string";
}

export interface DatasetVersion {
  dataset_id: string;
  project_id: string;
  name: string;
  version: number;
  content_hash: string;
  row_count: number;
  column_count: number;
  schema: DatasetColumn[];
  profile: {
    row_count: number;
    duplicate_rows: number;
    columns: Array<Record<string, unknown> & { name: string; dtype: string; missing: number; missing_pct: number }>;
  };
  warnings: string[];
  provenance: Record<string, unknown>;
  reused?: boolean;
}

export interface DatasetManifest {
  dataset_id: string;
  name: string;
  description: string;
  latest_version: number;
  versions: { version: number; content_hash: string; row_count: number; created_at: number }[];
  updated_at: number;
}

export interface AnalysisTable {
  name: string;
  columns: string[];
  rows: unknown[][];
}

export interface AnalysisResult {
  analysis_id: string;
  dataset: { dataset_id: string; version: number; content_hash: string };
  operation: string;
  params: Record<string, unknown>;
  values: Record<string, unknown>;
  tables: AnalysisTable[];
  warnings: string[];
  environment: Record<string, string>;
  created_at: number;
}

export interface OperationInfo {
  name: string;
  description: string;
  params_schema: Record<string, unknown>;
}

export interface ChartRecord {
  chart_id: string;
  spec: Record<string, unknown>;
  dataset: { dataset_id: string; version: number };
  analysis_id?: string | null;
  warnings: string[];
  created_at: number;
}

export interface ArtifactOutput {
  status: "ok" | "error" | "unavailable" | "skipped";
  file?: string;
  error?: string | null;
  log_excerpt?: string;
}

export interface ArtifactBuild {
  version: number;
  status: "ok" | "partial" | "error";
  errors: string[];
  warnings: string[];
  outputs: Record<string, ArtifactOutput>;
  refreshed: Record<string, string>;
  cited_sources: string[];
}

export interface ArtifactRecord {
  artifact_id: string;
  title: string;
  template: string;
  status: string;
  latest_version: number;
  builds: ArtifactBuild[];
  compose_warnings?: string[];
}

export interface ArtifactSummary {
  artifact_id: string;
  title: string;
  template: string;
  status: string;
  latest_version: number;
  updated_at: number;
  outputs: Record<string, string>;
}

export interface Staleness {
  artifact_id: string;
  stale: boolean;
  reasons: string[];
  version: number | null;
}

export interface WorkstationCapabilities {
  datasets: { formats: Record<string, boolean> };
  analytics: { operations: string[] };
  charts: { types: string[] };
  artifacts: { templates: string[]; formats: Record<string, boolean>; latex_engine: string | null };
  ocr: Record<string, boolean>;
  proof: { available: boolean };
}
