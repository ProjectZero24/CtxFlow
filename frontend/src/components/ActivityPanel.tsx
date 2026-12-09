import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { useAppState } from "../store/AppContext";
import type { ActivityEntry } from "../types";
import "../data.css";

const KINDS = [
  "", "decision", "analysis_run", "dataset_uploaded", "dataset_transformed", "chart_created",
  "artifact_created", "artifact_built", "paper_ingested", "document_ingested", "claim_reviewed",
  "run_completed", "project_updated", "milestone_added", "milestone_updated", "sharing_updated",
  "cross_search", "project_exported", "project_imported",
];
const PAGE = 100;

function summary(entry: ActivityEntry): string {
  const d = entry.data;
  const pick = (...keys: string[]) => keys.map((k) => d[k]).filter((v) => v !== undefined && v !== null && v !== "");
  switch (entry.kind) {
    case "decision": return `${d.title}${d.rationale ? ` — ${d.rationale}` : ""}`;
    case "analysis_run": {
      const dataset = d.dataset as { dataset_id?: string; version?: number } | undefined;
      return `${d.operation} on ${dataset?.dataset_id ?? "?"} v${dataset?.version ?? "?"} ${JSON.stringify(d.params ?? {})}`;
    }
    case "run_completed": return `${d.status} · model ${d.model_status ?? "?"} · ${d.query}`;
    case "claim_reviewed": return `${d.claim_id} → ${d.decision}${d.note ? ` — ${d.note}` : ""}`;
    default: return pick("title", "name", "filename", "artifact_id", "dataset_id", "chart_id", "query", "milestone_id").join(" · ") || JSON.stringify(d);
  }
}

export function ActivityPanel() {
  const { currentProjectId: projectId } = useAppState();
  const [kind, setKind] = useState("");
  const [entries, setEntries] = useState<ActivityEntry[]>([]);
  const [more, setMore] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(async (before?: number) => {
    try {
      const page = await api.projects.activity(projectId, kind || undefined, PAGE, before);
      setEntries((prev) => (before ? [...prev, ...page] : page));
      setMore(page.length === PAGE);
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load activity.");
    }
  }, [projectId, kind]);

  useEffect(() => { void load(); }, [load]);

  return (
    <section className="data-panel" aria-label="Activity">
      <div className="data-column wide">
        <div className="data-card">
          <div className="data-row" style={{ justifyContent: "space-between" }}>
            <div className="data-card-title">Activity & decision history</div>
            <select value={kind} onChange={(e) => setKind(e.target.value)} aria-label="Filter by kind">
              {KINDS.map((k) => <option key={k} value={k}>{k ? k.replace(/_/g, " ") : "all events"}</option>)}
            </select>
          </div>
          {error && <div className="data-error" role="alert">{error}</div>}
          {!entries.length && !error && <p className="data-muted">No activity yet.</p>}
          <div className="data-table-wrap">
            <table className="data-table">
              <thead><tr><th>When</th><th>Event</th><th>Actor</th><th>Detail</th></tr></thead>
              <tbody>
                {entries.map((e) => (
                  <tr key={e.id}>
                    <td>{new Date(e.at * 1000).toLocaleString()}</td>
                    <td className="mono">{e.kind}</td>
                    <td>{e.actor}</td>
                    <td style={{ whiteSpace: "normal" }}>{summary(e)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {more && <button className="btn btn-sm" onClick={() => load(entries.at(-1)?.at)}>Load older</button>}
        </div>
      </div>
    </section>
  );
}
