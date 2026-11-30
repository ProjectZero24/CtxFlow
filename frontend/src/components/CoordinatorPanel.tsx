import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { useAppState } from "../store/AppContext";
import { toast } from "./Sidebar";
import type {
  CoordinatorBlocked, CoordinatorPreview, CoordinatorReport, CoordinatorSelector, CoordinatorSession,
  CoordinatorStep, ReportPolicy,
} from "../types";
import "../data.css";

const POLL_MS = 2000;
const TONE: Record<string, string> = {
  running: "partial", done: "ok", waiting_human: "partial", no_progress: "partial",
  budget_exhausted: "partial", stopped: "unavailable", failed: "error", interrupted: "error",
  completed: "ok",
};
const VIEW_LABEL: Record<string, string> = { overview: "Open Overview", evidence: "Open Evidence" };
const POLICY_LABEL: Record<ReportPolicy, string> = {
  provisional: "Provisional — use unreviewed claims, flagged",
  verified_only: "Verified only — accepted claims",
  review_complete: "Review complete — review every relevant claim first",
};

function errorMessage(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback;
}

function reportSummary(report: CoordinatorReport | undefined): string {
  if (!report) return "";
  const parts = [`${report.claims ?? 0} claim(s) from ${report.sources ?? 0} source(s)`];
  if (report.provisional) parts.push(`${report.provisional} pending verification`);
  if (report.excluded_unreviewed) parts.push(`${report.excluded_unreviewed} unreviewed left out`);
  return `A report now would use ${parts.join(", ")}.`;
}

function BlockedList({ blocked }: { blocked: CoordinatorBlocked[] }) {
  if (!blocked.length) return null;
  return (
    <>
      <div className="data-caption">Blocked actions</div>
      <ul className="data-list">
        {blocked.map((b) => (
          <li key={`${b.action}:${b.reason}`} className="data-muted">
            <span className="mono">{b.action.replace(/_/g, " ")}</span>{" "}
            <span className="status-pill status-unavailable">{b.reason.replace(/_/g, " ")}</span> — {b.message}
          </li>
        ))}
      </ul>
    </>
  );
}

function stepResult(step: CoordinatorStep): string {
  if (step.error) return step.error;
  if (!step.result) return "";
  return Object.entries(step.result)
    .filter(([, v]) => v !== null && v !== undefined && v !== "" && typeof v !== "object")
    .map(([k, v]) => `${k}: ${v}`)
    .join(" · ");
}

function selectionText(step: CoordinatorStep): string {
  const s = step.selection;
  const conf = s.confidence !== null ? ` ${Math.round(s.confidence * 100)}%` : "";
  return s.fallback_reason ? `${s.selector} (${s.fallback_reason})` : `${s.selector}${conf}`;
}

export function CoordinatorPanel({ onNavigate }: { onNavigate: (view: string) => void }) {
  const { currentProjectId: projectId } = useAppState();
  const [selector, setSelector] = useState<"" | CoordinatorSelector>("");
  const [preview, setPreview] = useState<CoordinatorPreview | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [budgets, setBudgets] = useState({ max_steps: 8, max_minutes: 30, max_research_runs: 2 });
  const [sessions, setSessions] = useState<CoordinatorSession[]>([]);
  const [current, setCurrent] = useState<CoordinatorSession | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const loadPreview = useCallback(async () => {
    setPreviewing(true);
    try {
      setPreview(await api.coordinator.next(projectId, selector || undefined));
      setError("");
    } catch (e) {
      setError(errorMessage(e, "Could not preview the next step."));
    } finally {
      setPreviewing(false);
    }
  }, [projectId, selector]);

  const loadSessions = useCallback(async () => {
    try {
      const list = await api.coordinator.list(projectId);
      setSessions(list);
      setCurrent((prev) => (prev && list.some((s) => s.session_id === prev.session_id) ? prev : list[0] ?? null));
    } catch (e) {
      setError(errorMessage(e, "Could not load coordinator sessions."));
    }
  }, [projectId]);

  useEffect(() => { setCurrent(null); void loadSessions(); }, [loadSessions]);
  useEffect(() => { void loadPreview(); }, [loadPreview]);

  const running = current?.status === "running";
  useEffect(() => {
    if (!current || !running) return;
    const timer = setInterval(async () => {
      try {
        const next = await api.coordinator.get(projectId, current.session_id);
        setCurrent(next);
        if (next.status !== "running") {
          void loadSessions();
          void loadPreview();
        }
      } catch (e) {
        setError(errorMessage(e, "Could not refresh the session."));
      }
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [projectId, current?.session_id, running, loadSessions, loadPreview]);

  const start = async () => {
    setBusy(true);
    try {
      const session = await api.coordinator.start(projectId, { ...budgets, selector: selector || undefined });
      setCurrent(session);
      setSessions((prev) => [session, ...prev]);
      toast("Coordinator started", "good");
    } catch (e) {
      toast(errorMessage(e, "Could not start the coordinator."), "bad");
    } finally {
      setBusy(false);
    }
  };

  const stop = async () => {
    if (!current) return;
    try {
      setCurrent(await api.coordinator.stop(projectId, current.session_id));
      toast("Stop requested; the current step will finish first", "info");
    } catch (e) {
      toast(errorMessage(e, "Could not stop the session."), "bad");
    }
  };

  const setPolicy = async (policy: ReportPolicy) => {
    try {
      await api.projects.update(projectId, { report_policy: policy });
      toast(`Report policy: ${policy.replace(/_/g, " ")}`, "good");
      void loadPreview();
    } catch (e) {
      toast(errorMessage(e, "Could not change the report policy."), "bad");
    }
  };

  const policy = preview?.report?.policy ?? "provisional";
  const usage = current?.usage;
  const sessionBlocked = current?.needs?.blocked ?? current?.decision?.blocked ?? [];

  const budgetInput = (key: keyof typeof budgets, label: string, min: number, max: number) => (
    <label className="data-check" style={{ justifyContent: "space-between" }}>
      {label}
      <input type="number" min={min} max={max} value={budgets[key]} style={{ width: 70 }}
        onChange={(e) => setBudgets((b) => ({ ...b, [key]: Math.min(max, Math.max(min, Number(e.target.value) || min)) }))} />
    </label>
  );

  return (
    <section className="data-panel" aria-label="Coordinator">
      <div className="data-column">
        <div className="data-card">
          <div className="data-row" style={{ justifyContent: "space-between" }}>
            <div className="data-card-title">If started now</div>
            <button className="btn btn-sm" onClick={() => void loadPreview()} disabled={previewing}>
              {previewing ? "Thinking…" : "Refresh"}
            </button>
          </div>
          {preview ? (
            <>
              <div className="data-row">
                <span className="mono">{preview.next.action.replace(/_/g, " ")}</span>
                <span className={`status-pill status-${preview.next.kind === "auto" ? "ok" : "partial"}`}>
                  {preview.next.kind === "auto" ? "runs automatically" : preview.next.kind === "human" ? "needs you" : "nothing to do"}
                </span>
              </div>
              <p className="data-muted" style={{ margin: 0 }}>{preview.next.rationale}</p>
              <p className="data-muted" style={{ margin: 0 }}>
                Chosen by {preview.selection.selector}
                {preview.selection.fallback_reason ? ` (fallback: ${preview.selection.fallback_reason})` : ""}
                {preview.selection.confidence !== null ? ` · ${Math.round(preview.selection.confidence * 100)}% confident` : ""}
                {preview.computed_at ? ` · as of ${new Date(preview.computed_at * 1000).toLocaleTimeString()}` : ""}
              </p>
              {preview.next.kind === "human" && preview.next.view && (
                <button className="btn btn-sm" onClick={() => onNavigate(preview.next.view!)}>
                  {VIEW_LABEL[preview.next.view] ?? "Open"}
                </button>
              )}
              {preview.candidates.length > 1 && (
                <>
                  <div className="data-caption">Can run now</div>
                  <ul className="data-list">
                    {preview.candidates.map((c) => (
                      <li key={c.key} className="data-muted" title={c.rationale}>
                        <span className="mono">{c.key}</span> · {c.kind}
                      </li>
                    ))}
                  </ul>
                </>
              )}
              <BlockedList blocked={preview.blocked ?? []} />
            </>
          ) : (
            !error && <p className="data-muted">{previewing ? "Reading project state…" : "No preview yet."}</p>
          )}
        </div>

        <div className="data-card">
          <div className="data-card-title">Report policy</div>
          <select value={policy} onChange={(e) => void setPolicy(e.target.value as ReportPolicy)} aria-label="Report policy">
            {(Object.keys(POLICY_LABEL) as ReportPolicy[]).map((p) => <option key={p} value={p}>{POLICY_LABEL[p]}</option>)}
          </select>
          {preview?.report && <p className="data-muted" style={{ margin: 0 }}>{reportSummary(preview.report)}</p>}
          <p className="data-muted" style={{ margin: 0 }}>
            Only claims relevant to the objective decide whether a report can be drafted; rejected claims are never used.
          </p>
        </div>

        <div className="data-card">
          <div className="data-card-title">Run automatically</div>
          <label className="data-check" style={{ justifyContent: "space-between" }}>
            Selector
            <select value={selector} onChange={(e) => setSelector(e.target.value as "" | CoordinatorSelector)} aria-label="Selector">
              <option value="">server default</option>
              <option value="laya">laya (rules fallback)</option>
              <option value="rules">rules only</option>
            </select>
          </label>
          {budgetInput("max_steps", "Max steps", 1, 25)}
          {budgetInput("max_minutes", "Max minutes", 1, 120)}
          {budgetInput("max_research_runs", "Max research runs", 0, 5)}
          <div className="data-row">
            <button className="btn btn-sm btn-primary" onClick={() => void start()} disabled={busy || running}>Start</button>
            {running && <button className="btn btn-sm" onClick={() => void stop()}>Stop</button>}
          </div>
          <p className="data-muted" style={{ margin: 0 }}>
            The coordinator runs research, analyses, charts and reports until it is done, needs you, or hits a budget.
          </p>
        </div>

        <div className="data-card">
          <div className="data-card-title">History</div>
          {!sessions.length && <p className="data-muted">No sessions yet.</p>}
          <ul className="data-list">
            {sessions.map((s) => (
              <li key={s.session_id}>
                <button className={`data-item ${current?.session_id === s.session_id ? "active" : ""}`}
                  onClick={() => void api.coordinator.get(projectId, s.session_id).then(setCurrent).catch((e) => setError(errorMessage(e, "Could not load the session.")))}>
                  <span>{new Date(s.started_at * 1000).toLocaleString()}</span>
                  <span className={`status-pill status-${TONE[s.status] ?? "partial"}`}>{s.status.replace(/_/g, " ")}</span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      </div>

      <div className="data-column wide">
        {error && <div className="data-error" role="alert">{error}</div>}
        <div className="data-card">
          {current ? (
            <>
              <div className="data-row" style={{ justifyContent: "space-between" }}>
                <div className="data-card-title">
                  Session <span className="mono">{current.session_id}</span>
                </div>
                <div className="data-row">
                  <span className={`status-pill status-${TONE[current.status] ?? "partial"}`}>{current.status.replace(/_/g, " ")}</span>
                  {current.stop_reason && <span className="data-muted">{current.stop_reason.replace(/_/g, " ")}</span>}
                </div>
              </div>
              <p className="data-muted" style={{ margin: 0 }}>
                {current.selector} selector ·{" "}
                {usage ? (
                  <>
                    {usage.steps}/{usage.max_steps} steps · {usage.elapsed_minutes.toFixed(1)}/{usage.max_minutes} min ·{" "}
                    {usage.research_runs}/{usage.max_research_runs} research runs used
                  </>
                ) : (
                  <>
                    {current.steps.length}/{current.budgets.max_steps} steps · {current.budgets.max_minutes} min ·{" "}
                    {current.budgets.max_research_runs} research runs
                  </>
                )}
              </p>
              {current.needs && (
                <div className="data-warning" role="status">
                  <span><strong>Blocker:</strong> {current.needs.message}</span>
                  {current.needs.view && (
                    <button className="btn btn-sm" onClick={() => onNavigate(current.needs!.view!)}>
                      {VIEW_LABEL[current.needs.view] ?? "Open"}
                    </button>
                  )}
                </div>
              )}
              {current.needs?.kind === "review_claims" && (
                <p className="data-muted" style={{ margin: 0 }}>
                  After review, start a new session: the coordinator will draft the report from the claims the
                  report policy allows and flag anything still unverified.
                </p>
              )}
              {!running && <BlockedList blocked={sessionBlocked} />}
              {current.error && <div className="data-error">{current.error}</div>}
              {!current.steps.length && <p className="data-muted">{running ? "Working on the first step…" : "No steps were run."}</p>}
              {!!current.steps.length && (
                <div className="data-table-wrap">
                  <table className="data-table">
                    <thead><tr><th>#</th><th>Action</th><th>Status</th><th>Selected by</th><th>Time</th><th>New claims</th><th>Result</th></tr></thead>
                    <tbody>
                      {current.steps.map((s) => (
                        <tr key={s.n} title={s.rationale}>
                          <td>{s.n}</td>
                          <td className="mono">{s.action}</td>
                          <td><span className={`status-pill status-${TONE[s.status] ?? "partial"}`}>{s.status}</span></td>
                          <td>{selectionText(s)}</td>
                          <td>{(s.duration_ms / 1000).toFixed(1)}s</td>
                          <td>{s.claims_added ?? "—"}</td>
                          <td style={{ whiteSpace: "normal" }}>{stepResult(s)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              {running && <p className="data-muted">Running… refreshing every {POLL_MS / 1000}s.</p>}
              {!!current.transitions?.length && (
                <p className="data-muted" style={{ margin: 0 }}>
                  {current.transitions.map((t) =>
                    `${t.from} → ${t.to} (${t.reason.replace(/_/g, " ")}) at ${new Date(t.at * 1000).toLocaleTimeString()}`
                  ).join("; ")}
                </p>
              )}
            </>
          ) : (
            <p className="data-muted">Start a session to let the coordinator advance this project.</p>
          )}
        </div>
      </div>
    </section>
  );
}
