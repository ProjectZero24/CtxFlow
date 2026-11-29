import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { useAppState, useDispatch } from "../store/AppContext";
import { toast } from "./Sidebar";
import type { CrossSearchResult, ProjectOverview } from "../types";
import "../data.css";

const fmtTime = (at: number) => new Date(at * 1000).toLocaleString();

export function OverviewPanel() {
  const { currentProjectId: projectId, projects } = useAppState();
  const dispatch = useDispatch();
  const [overview, setOverview] = useState<ProjectOverview | null>(null);
  const [objective, setObjective] = useState("");
  const [milestone, setMilestone] = useState({ title: "", due: "" });
  const [decision, setDecision] = useState({ title: "", rationale: "" });
  const [query, setQuery] = useState("");
  const [cross, setCross] = useState<CrossSearchResult | null>(null);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    try {
      const data = await api.projects.overview(projectId);
      setOverview(data);
      setObjective(data.project.objective ?? "");
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load overview.");
    }
  }, [projectId]);

  useEffect(() => { void refresh(); setCross(null); }, [refresh]);

  const run = async (fn: () => Promise<unknown>, done?: string) => {
    try {
      await fn();
      if (done) toast(done, "good");
      await refresh();
    } catch (e) {
      toast(e instanceof Error ? e.message : "Request failed", "bad");
    }
  };

  const importArchive = async (file: File) => {
    const form = new FormData();
    form.append("file", file);
    try {
      const result = await api.projects.importArchive(form);
      dispatch({ type: "SET_PROJECTS", payload: await api.projects.list() });
      toast(`Imported ${result.project_id}: ${result.files} files, ${result.runs} runs`, "good");
    } catch (e) {
      toast(e instanceof Error ? e.message : "Import failed", "bad");
    }
  };

  if (!overview) {
    return <section className="data-panel">{error ? <div className="data-error" role="alert">{error}</div> : <p className="data-muted">Loading…</p>}</section>;
  }
  const meta = overview.project;
  const shared = new Set(meta.shared_with ?? []);
  const others = projects.filter((p) => p.project_id !== projectId);

  return (
    <section className="data-panel" aria-label="Project overview">
      <div className="data-column">
        <div className="data-card">
          <div className="data-card-title">{meta.name}</div>
          <label className="data-muted" htmlFor="objective">Research objective</label>
          <textarea id="objective" rows={3} value={objective} onChange={(e) => setObjective(e.target.value)} />
          <button className="btn btn-primary btn-sm" disabled={objective === (meta.objective ?? "")}
            onClick={() => run(() => api.projects.update(projectId, { objective }), "Objective saved")}>Save objective</button>
        </div>

        <div className="data-card">
          <div className="data-card-title">Milestones</div>
          {!meta.milestones?.length && <p className="data-muted">No milestones yet.</p>}
          {meta.milestones?.map((m) => (
            <label key={m.id} className="data-check">
              <input type="checkbox" checked={m.status === "done"}
                onChange={() => run(() => api.projects.updateMilestone(projectId, m.id, { status: m.status === "done" ? "open" : "done" }))} />
              <span style={{ textDecoration: m.status === "done" ? "line-through" : undefined }}>{m.title}</span>
              {m.due && <span className="data-muted">due {m.due}</span>}
            </label>
          ))}
          <input placeholder="New milestone" value={milestone.title} onChange={(e) => setMilestone({ ...milestone, title: e.target.value })} />
          <input type="date" value={milestone.due} onChange={(e) => setMilestone({ ...milestone, due: e.target.value })} />
          <button className="btn btn-sm" disabled={!milestone.title.trim()} onClick={() => run(async () => {
            await api.projects.addMilestone(projectId, { title: milestone.title, due: milestone.due || null });
            setMilestone({ title: "", due: "" });
          })}>Add milestone</button>
        </div>

        <div className="data-card">
          <div className="data-card-title">Record decision</div>
          <input placeholder="Decision" value={decision.title} onChange={(e) => setDecision({ ...decision, title: e.target.value })} />
          <textarea rows={2} placeholder="Rationale" value={decision.rationale} onChange={(e) => setDecision({ ...decision, rationale: e.target.value })} />
          <button className="btn btn-sm" disabled={!decision.title.trim()} onClick={() => run(async () => {
            await api.projects.decision(projectId, decision);
            setDecision({ title: "", rationale: "" });
          }, "Decision recorded")}>Record</button>
        </div>

        <div className="data-card">
          <div className="data-card-title">Sharing (read-only, default deny)</div>
          {!others.length && <p className="data-muted">No other projects.</p>}
          {others.map((p) => (
            <label key={p.project_id} className="data-check">
              <input type="checkbox" checked={shared.has(p.project_id)} onChange={() => {
                const next = new Set(shared);
                if (next.has(p.project_id)) next.delete(p.project_id); else next.add(p.project_id);
                void run(() => api.projects.sharing(projectId, [...next]), "Sharing updated");
              }} />
              Let <strong>{p.name}</strong> search this project
            </label>
          ))}
        </div>

        <div className="data-card">
          <div className="data-card-title">Export / import</div>
          <a className="btn btn-sm" href={api.projects.exportUrl(projectId)} download>Export project (.zip)</a>
          <label className="data-muted" htmlFor="import-archive">Restore an exported project (new project id only)</label>
          <input id="import-archive" type="file" accept=".zip,application/zip" onChange={(e) => {
            const file = e.target.files?.[0];
            if (file) void importArchive(file);
            e.target.value = "";
          }} />
        </div>
      </div>

      <div className="data-column wide">
        {error && <div className="data-error" role="alert">{error}</div>}
        {overview.notices.map((n, i) => (
          <div key={i} className={n.level === "warning" ? "data-warning" : "data-muted"}>{n.message}</div>
        ))}

        <div className="data-card">
          <div className="data-card-title">Workspace</div>
          <dl className="data-values">
            {Object.entries(overview.counts).map(([k, v]) => (<div key={k}><dt>{k}</dt><dd>{v}</dd></div>))}
            {Object.entries(overview.claims_by_review).map(([k, v]) => (<div key={k}><dt>claims {k}</dt><dd>{v}</dd></div>))}
            <div><dt>milestones open</dt><dd>{overview.milestones.open}</dd></div>
            <div><dt>next due</dt><dd>{overview.milestones.next ? `${overview.milestones.next.title} (${overview.milestones.next.due})` : "—"}</dd></div>
          </dl>
        </div>

        {!!overview.stale_artifacts.length && (
          <div className="data-card">
            <div className="data-card-title">Stale artifacts</div>
            {overview.stale_artifacts.map((a) => (
              <div key={a.artifact_id} className="data-warning">
                <strong>{a.title}</strong><span>{a.reasons.join(" ")}</span>
              </div>
            ))}
          </div>
        )}

        <div className="data-card">
          <div className="data-card-title">Recent runs</div>
          {!overview.recent_runs.length && <p className="data-muted">No runs yet.</p>}
          <ul className="data-list">
            {overview.recent_runs.map((r) => (
              <li key={r.run_id} className="data-row">
                <span className={`status-pill status-${r.status === "completed" ? "ok" : r.status === "failed" ? "error" : "partial"}`}>{r.status}</span>
                {r.model_status && <span className="data-muted">model: {r.model_status}</span>}
                <span>{r.query}</span>
              </li>
            ))}
          </ul>
        </div>

        <div className="data-card">
          <div className="data-card-title">Search shared projects</div>
          <form className="data-row" onSubmit={async (e) => {
            e.preventDefault();
            try { setCross(await api.projects.crossSearch(projectId, query)); }
            catch (err) { toast(err instanceof Error ? err.message : "Search failed", "bad"); }
          }}>
            <input style={{ flex: 1 }} placeholder="Query across this and shared projects" value={query} onChange={(e) => setQuery(e.target.value)} />
            <button className="btn btn-sm" disabled={!query.trim()}>Search</button>
          </form>
          {cross && <p className="data-muted">Searched: {cross.projects_searched.join(", ")}</p>}
          <ul className="data-list">
            {cross?.results.map((r) => (
              <li key={`${r.project_id}:${r.node_id}`} className="data-row">
                <span className={`status-pill ${r.shared ? "status-partial" : "status-ok"}`}>{r.project_name}</span>
                <span className="data-muted">{r.node_type}</span>
                <span>{r.text}</span>
              </li>
            ))}
          </ul>
        </div>

        <div className="data-card">
          <div className="data-card-title">Recent activity</div>
          <ul className="data-list">
            {overview.recent_activity.map((a) => (
              <li key={a.id} className="data-row">
                <span className="data-muted">{fmtTime(a.at)}</span>
                <span className="mono">{a.kind}</span>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </section>
  );
}
