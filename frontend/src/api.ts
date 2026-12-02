// API client — thin wrappers over fetch

import type {
  ActivityEntry,
  AnalysisResult,
  ArtifactRecord,
  ArtifactSummary,
  ChartRecord,
  ClaimDetail,
  ClaimList,
  CoordinatorBudgets,
  CoordinatorPreview,
  CoordinatorResponse,
  CoordinatorSelector,
  CoordinatorSession,
  CheckpointMode,
  CheckpointPolicy,
  Guidance,
  GuidanceKind,
  Hypothesis,
  NoteKind,
  ResearcherNote,
  CrossSearchResult,
  DatasetManifest,
  DatasetVersion,
  IngestorInfo,
  OperationInfo,
  PaperIngestResult,
  ProjectOverview,
  ReviewStatus,
  PriorityTier,
  ReviewQueue,
  BatchReviewResult,
  ReportPolicy,
  GraphQuality,
  PaperView,
  ResearchGaps,
  SourceRecord,
  Staleness,
  WorkstationCapabilities,
  HealthResponse,
  GraphData,
  GraphPage,
  GraphStats,
  MemoryPage,
  ProjectMeta,
  RunRecord,
  TraceResponse,
} from "./types";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, init);
  let body: unknown = null;
  try {
    body = await res.json();
  } catch {}
  if (!res.ok) {
    const raw =
      body && typeof body === "object" && "detail" in body
        ? (body as { detail: unknown }).detail
        : `${res.status} ${res.statusText}`;
    throw new Error(errorText(raw));
  }
  return body as T;
}

function errorText(detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (detail && typeof detail === "object" && !Array.isArray(detail)) {
    const d = detail as { message?: string; install?: string };
    if (d.message) return d.install ? `${d.message} (${d.install})` : d.message;
  }
  if (Array.isArray(detail)) {
    return detail.map((e) => (e && typeof e === "object" && "msg" in e ? String(e.msg) : String(e))).join("; ");
  }
  return JSON.stringify(detail);
}

function send<T>(path: string, method: string, body: unknown): Promise<T> {
  return request<T>(path, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

function post<T>(path: string, body: unknown): Promise<T> {
  return request<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export const api = {
  health: () => request<HealthResponse>("/health"),

  projects: {
    list: () =>
      request<{ projects: ProjectMeta[] }>("/api/projects").then(
        (d) => d.projects
      ),
    create: (data: { project_id: string; name?: string; description?: string }) =>
      post<ProjectMeta>("/api/projects", data),
    get: (project_id: string) => request<ProjectMeta>(`/api/projects/${q(project_id)}`, { cache: "no-store" }),
    update: (project_id: string, data: { name?: string; description?: string; objective?: string; report_policy?: ReportPolicy }) =>
      send<ProjectMeta>(`/api/projects/${q(project_id)}`, "PATCH", data),
    addMilestone: (project_id: string, data: { title: string; due?: string | null }) =>
      post<ProjectMeta>(`/api/projects/${q(project_id)}/milestones`, data),
    updateMilestone: (project_id: string, milestone_id: string, data: { title?: string; due?: string; status?: string }) =>
      send<ProjectMeta>(`/api/projects/${q(project_id)}/milestones/${q(milestone_id)}`, "PATCH", data),
    decision: (project_id: string, data: { title: string; rationale?: string; alternatives?: string[]; linked_ids?: string[] }) =>
      post<ActivityEntry>(`/api/projects/${q(project_id)}/decisions`, data),
    activity: (project_id: string, kind?: string, limit = 200, before?: number) =>
      request<{ entries: ActivityEntry[] }>(
        `/api/projects/${q(project_id)}/activity?limit=${limit}` + (kind ? `&kind=${q(kind)}` : "") +
          (before !== undefined ? `&before=${before}` : ""),
        { cache: "no-store" }
      ).then((d) => d.entries),
    overview: (project_id: string) =>
      request<ProjectOverview>(`/api/projects/${q(project_id)}/overview`, { cache: "no-store" }),
    sharing: (project_id: string, shared_with: string[]) =>
      send<ProjectMeta>(`/api/projects/${q(project_id)}/sharing`, "PUT", { shared_with }),
    crossSearch: (project_id: string, query: string, limit = 10) =>
      post<CrossSearchResult>(`/api/projects/${q(project_id)}/cross-search`, { query, limit }),
    exportUrl: (project_id: string) => `/api/projects/${q(project_id)}/export`,
    importArchive: (form: FormData) =>
      request<{ project_id: string; files: number; runs: number }>("/api/projects/import", { method: "POST", body: form }),
  },

  coordinator: {
    next: (project_id: string, selector?: CoordinatorSelector) =>
      request<CoordinatorPreview>(
        `/api/projects/${q(project_id)}/coordinator/next` + (selector ? `?selector=${selector}` : ""),
        { cache: "no-store" }
      ),
    start: (project_id: string, data: Partial<CoordinatorBudgets> & { selector?: CoordinatorSelector; autonomous?: boolean }) =>
      post<CoordinatorSession>(`/api/projects/${q(project_id)}/coordinator/sessions`, data),
    list: (project_id: string, limit = 20) =>
      request<{ sessions: CoordinatorSession[] }>(
        `/api/projects/${q(project_id)}/coordinator/sessions?limit=${limit}`,
        { cache: "no-store" }
      ).then((d) => d.sessions),
    get: (project_id: string, session_id: string) =>
      request<CoordinatorSession>(
        `/api/projects/${q(project_id)}/coordinator/sessions/${q(session_id)}`,
        { cache: "no-store" }
      ),
    stop: (project_id: string, session_id: string) =>
      post<CoordinatorSession>(`/api/projects/${q(project_id)}/coordinator/sessions/${q(session_id)}/stop`, {}),
    respond: (
      project_id: string,
      session_id: string,
      data: {
        decision: CoordinatorResponse;
        proposal_id?: string;
        args?: Record<string, unknown>;
        alternative_key?: string;
        reason?: string;
        guidance?: { kind: GuidanceKind; text: string };
      }
    ) => post<CoordinatorSession>(`/api/projects/${q(project_id)}/coordinator/sessions/${q(session_id)}/respond`, data),
    input: (
      project_id: string,
      session_id: string,
      data: { type: "guidance" | "hypothesis" | "note"; kind?: string; text: string; title?: string }
    ) =>
      post<{ saved: Record<string, unknown>; session: CoordinatorSession; applied_to_live_session: boolean }>(
        `/api/projects/${q(project_id)}/coordinator/sessions/${q(session_id)}/input`, data
      ),
  },

  collaboration: {
    hypotheses: (project_id: string) =>
      request<{ hypotheses: Hypothesis[] }>(`/api/projects/${q(project_id)}/hypotheses`, { cache: "no-store" })
        .then((d) => d.hypotheses),
    createHypothesis: (project_id: string, data: { statement: string; rationale?: string; priority?: number; variables?: string[] }) =>
      post<Hypothesis>(`/api/projects/${q(project_id)}/hypotheses`, data),
    updateHypothesis: (
      project_id: string,
      hypothesis_id: string,
      data: Partial<Pick<Hypothesis, "statement" | "rationale" | "priority" | "variables" | "status">> & { status_note?: string }
    ) => send<Hypothesis>(`/api/projects/${q(project_id)}/hypotheses/${q(hypothesis_id)}`, "PATCH", data),
    deleteHypothesis: (project_id: string, hypothesis_id: string) =>
      request<null>(`/api/projects/${q(project_id)}/hypotheses/${q(hypothesis_id)}`, { method: "DELETE" }),
    guidance: (project_id: string) =>
      request<{ guidance: Guidance[] }>(`/api/projects/${q(project_id)}/guidance`, { cache: "no-store" })
        .then((d) => d.guidance),
    addGuidance: (project_id: string, data: { kind: GuidanceKind; text: string }) =>
      post<Guidance>(`/api/projects/${q(project_id)}/guidance`, data),
    updateGuidance: (project_id: string, guidance_id: string, data: { active?: boolean; text?: string }) =>
      send<Guidance>(`/api/projects/${q(project_id)}/guidance/${q(guidance_id)}`, "PATCH", data),
    deleteGuidance: (project_id: string, guidance_id: string) =>
      request<null>(`/api/projects/${q(project_id)}/guidance/${q(guidance_id)}`, { method: "DELETE" }),
    checkpoints: (project_id: string) =>
      request<CheckpointPolicy>(`/api/projects/${q(project_id)}/checkpoints`, { cache: "no-store" }),
    setCheckpoints: (project_id: string, policy: Record<string, CheckpointMode>) =>
      send<CheckpointPolicy>(`/api/projects/${q(project_id)}/checkpoints`, "PUT", { policy }),
  },

  claims: {
    list: (
      project_id: string,
      opts: {
        review?: ReviewStatus | ""; source_id?: string; q?: string; offset?: number; limit?: number;
        priority?: PriorityTier | ""; sort?: "timestamp" | "priority";
      } = {}
    ) => {
      const qs = new URLSearchParams({ project_id, offset: String(opts.offset ?? 0), limit: String(opts.limit ?? 50) });
      if (opts.review) qs.set("review_status", opts.review);
      if (opts.source_id) qs.set("source_id", opts.source_id);
      if (opts.q) qs.set("q", opts.q);
      if (opts.priority) qs.set("priority", opts.priority);
      if (opts.sort) qs.set("sort", opts.sort);
      return request<ClaimList>(`/api/claims?${qs}`, { cache: "no-store" });
    },
    queue: (project_id: string, limit = 50) =>
      request<ReviewQueue>(`/api/claims/review-queue?project_id=${q(project_id)}&limit=${limit}`, { cache: "no-store" }),
    get: (project_id: string, claim_id: string) =>
      request<ClaimDetail>(`/api/claims/${q(claim_id)}?project_id=${q(project_id)}`, { cache: "no-store" }),
    review: (project_id: string, claim_id: string, decision: ReviewStatus, note = "") =>
      post<ClaimDetail>(`/api/claims/${q(claim_id)}/review`, { project_id, decision, note }),
    reviewBatch: (project_id: string, decision: ReviewStatus, opts: { claim_ids?: string[]; source_id?: string; note?: string }) =>
      post<BatchReviewResult>("/api/claims/review-batch", { project_id, decision, ...opts }),
  },

  sources: {
    list: (project_id: string) =>
      request<{ sources: SourceRecord[] }>(`/api/sources?project_id=${q(project_id)}`, { cache: "no-store" })
        .then((d) => d.sources),
    bibtexUrl: (project_id: string) => `/api/sources/bibtex?project_id=${q(project_id)}`,
  },

  runs: {
    list: (project_id?: string, session_id?: string, limit = 100) => {
      const qs = new URLSearchParams({ limit: String(limit) });
      if (project_id) qs.set("project_id", project_id);
      if (session_id) qs.set("session_id", session_id);
      return request<{ runs: RunRecord[] }>(`/api/runs?${qs}`).then(
        (d) => d.runs
      );
    },
    get: (run_id: string, project_id?: string) =>
      request<RunRecord>(
        `/api/runs/${q(run_id)}` + (project_id ? `?project_id=${q(project_id)}` : "")
      ),
  },

  papers: {
    ingest: (data: {
      project_id: string;
      title: string;
      abstract: string;
      authors?: string[];
      year?: number | null;
      doi?: string;
    }) => post<PaperIngestResult>("/api/papers/ingest", data),
    uploadForm: (form: FormData) =>
      request<PaperIngestResult>("/api/papers/upload", {
        method: "POST",
        body: form,
      }),
    resolveDoi: (project_id: string, doi: string, ingest = true) =>
      post<{ paper: Record<string, unknown>; ingested: PaperIngestResult | null }>(
        "/api/papers/resolve-doi", { project_id, doi, ingest }
      ),
    ingestors: () => request<{ ingestors: IngestorInfo[] }>("/api/papers/ingestors").then((d) => d.ingestors),
    view: (project_id: string, source_id: string) =>
      request<PaperView>(`/api/papers/${q(source_id)}/view?project_id=${q(project_id)}`, { cache: "no-store" }),
  },

  gaps: {
    list: (project_id: string, source_id?: string) => {
      const qs = new URLSearchParams({ project_id });
      if (source_id) qs.set("source_id", source_id);
      return request<ResearchGaps>(`/api/gaps?${qs}`, { cache: "no-store" });
    },
  },

  notes: {
    list: (project_id: string) =>
      request<{ notes: ResearcherNote[] }>(
        `/api/notes?project_id=${encodeURIComponent(project_id)}`,
        { cache: "no-store" }
      ).then((d) => d.notes),
    create: (data: { project_id: string; title?: string; content: string; kind?: NoteKind }) =>
      post<ResearcherNote>("/api/notes", data),
  },

  demo: {
    seed: (project_id: string) =>
      post<{ papers_ingested: number; claims_ingested: number; message: string }>(
        "/api/demo/seed",
        { project_id }
      ),
  },

  trace: (node_id: string, project_id: string) =>
    post<TraceResponse>(`/api/trace?project_id=${encodeURIComponent(project_id)}`, { node_id }),

  graph: {
    quality: (project_id: string) =>
      request<GraphQuality>(`/api/graph/quality?project_id=${encodeURIComponent(project_id)}`, { cache: "no-store" }),
    stats: (project_id: string) =>
      request<GraphStats>(
        `/api/graph/stats?project_id=${encodeURIComponent(project_id)}`,
        { cache: "no-store" }
      ),
    data: (project_id: string) =>
      request<GraphData>(
        `/api/graph/data?project_id=${encodeURIComponent(project_id)}`,
        { cache: "no-store" }
      ),
    page: (project_id: string, cursor: string | null, limit = GRAPH_PAGE_SIZE) =>
      request<GraphPage>(
        `/api/graph/page?project_id=${encodeURIComponent(project_id)}&limit=${limit}` +
          (cursor ? `&cursor=${encodeURIComponent(cursor)}` : ""),
        { cache: "no-store" }
      ),
  },
  memory: {
    page: (project_id: string, cursor: string | null, tier: string | null, limit = 50) =>
      request<MemoryPage>(
        `/api/memory/page?project_id=${encodeURIComponent(project_id)}&limit=${limit}` +
          (cursor ? `&cursor=${encodeURIComponent(cursor)}` : "") +
          (tier ? `&tier=${tier}` : ""),
        { cache: "no-store" }
      ),
  },

  workstation: {
    capabilities: () => request<WorkstationCapabilities>("/api/workstation/capabilities"),
    operations: () => request<{ operations: OperationInfo[] }>("/api/analytics/operations").then((d) => d.operations),
  },

  datasets: {
    list: (project_id: string) =>
      request<{ datasets: DatasetManifest[] }>(`/api/datasets?project_id=${q(project_id)}`, { cache: "no-store" })
        .then((d) => d.datasets),
    get: (project_id: string, dataset_id: string, version?: number) =>
      request<{ dataset: DatasetManifest; version: DatasetVersion }>(
        `/api/datasets/${q(dataset_id)}?project_id=${q(project_id)}` + (version ? `&version=${version}` : ""),
        { cache: "no-store" }
      ),
    upload: (form: FormData) => request<DatasetVersion>("/api/datasets/upload", { method: "POST", body: form }),
  },

  analyses: {
    run: (data: { project_id: string; dataset_id: string; operation: string; params: Record<string, unknown>; version?: number }) =>
      post<AnalysisResult>("/api/analyses", data),
    list: (project_id: string, dataset_id?: string) =>
      request<{ analyses: AnalysisResult[] }>(
        `/api/analyses?project_id=${q(project_id)}` + (dataset_id ? `&dataset_id=${q(dataset_id)}` : ""),
        { cache: "no-store" }
      ).then((d) => d.analyses),
  },

  charts: {
    create: (project_id: string, spec: Record<string, unknown>) =>
      post<ChartRecord>("/api/charts", { project_id, spec }),
    list: (project_id: string, dataset_id?: string) =>
      request<{ charts: ChartRecord[] }>(
        `/api/charts?project_id=${q(project_id)}` + (dataset_id ? `&dataset_id=${q(dataset_id)}` : ""),
        { cache: "no-store" }
      ).then((d) => d.charts),
    imageUrl: (project_id: string, chart_id: string, format: "png" | "svg" = "png") =>
      `/api/charts/${q(chart_id)}/image?project_id=${q(project_id)}&format=${format}`,
  },

  artifacts: {
    list: (project_id: string) =>
      request<{ artifacts: ArtifactSummary[] }>(`/api/artifacts?project_id=${q(project_id)}`, { cache: "no-store" })
        .then((d) => d.artifacts),
    get: (project_id: string, artifact_id: string) =>
      request<ArtifactRecord>(`/api/artifacts/${q(artifact_id)}?project_id=${q(project_id)}`, { cache: "no-store" }),
    compose: (data: {
      project_id: string; topic?: string; title?: string; template?: string;
      analysis_ids?: string[]; chart_ids?: string[]; use_model?: boolean;
    }) => post<ArtifactRecord>("/api/artifacts/compose", data),
    build: (project_id: string, artifact_id: string, refresh_inputs = false) =>
      post<ArtifactRecord>(`/api/artifacts/${q(artifact_id)}/build`, { project_id, refresh_inputs }),
    staleness: (project_id: string, artifact_id: string) =>
      request<Staleness>(`/api/artifacts/${q(artifact_id)}/staleness?project_id=${q(project_id)}`, { cache: "no-store" }),
    fileUrl: (project_id: string, artifact_id: string, fmt: string, download = false) =>
      `/api/artifacts/${q(artifact_id)}/files/${fmt}?project_id=${q(project_id)}` + (download ? "&download=true" : ""),
    text: async (project_id: string, artifact_id: string, fmt: string) => {
      const res = await fetch(api.artifacts.fileUrl(project_id, artifact_id, fmt), { cache: "no-store" });
      if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
      return res.text();
    },
  },
};

function q(value: string): string {
  return encodeURIComponent(value);
}

export const GRAPH_PAGE_SIZE = 500;
