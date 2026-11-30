import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { useAppState } from "../store/AppContext";
import type { GapKind, ResearchGaps } from "../types";
import "../data.css";
import "../reader.css";

const KIND_LABELS: Record<GapKind, string> = {
  conflict: "Conflicting evidence",
  author_stated: "Stated by authors",
  objective_coverage: "Objective coverage",
  uncorroborated: "Single-source claims",
  untested_hypothesis: "Untested hypotheses",
  shallow_evidence: "Shallow evidence",
};

export function GapsPanel({ onOpenSource }: { onOpenSource: (sourceId: string, claimId?: string) => void }) {
  const { currentProjectId: projectId } = useAppState();
  const [data, setData] = useState<ResearchGaps | null>(null);
  const [kind, setKind] = useState<GapKind | "">("");
  const [severity, setSeverity] = useState("");
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    try {
      setData(await api.gaps.list(projectId));
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load research gaps.");
    }
  }, [projectId]);

  useEffect(() => { void refresh(); }, [refresh]);

  const gaps = (data?.gaps ?? []).filter((g) => (!kind || g.kind === kind) && (!severity || g.severity === severity));

  return (
    <section className="data-panel adaptive-panel" aria-label="Research gaps">
      <div className="data-column">
        <div className="data-card">
          <div className="data-row" style={{ justifyContent: "space-between" }}>
            <div className="data-card-title">Research gaps</div>
            <button className="btn btn-sm" onClick={refresh}>Refresh</button>
          </div>
          <div className="data-muted">
            {data?.objective ? <>Measured against the objective “{data.objective}”.</> : "Set a project objective to also see which parts of it lack evidence."}
          </div>
          {data && (
            <div className="data-row">
              {(["high", "medium", "low"] as const).map((s) => (
                <button key={s} className={`btn btn-sm sev-chip sev-${s}${severity === s ? " active" : ""}`}
                  onClick={() => setSeverity(severity === s ? "" : s)}>
                  {s} {data.severity_counts[s]}
                </button>
              ))}
            </div>
          )}
        </div>
        {data && (
          <div className="data-card">
            <div className="data-card-title">By kind</div>
            <ul className="data-list">
              <li><button className={`data-item${kind === "" ? " active" : ""}`} onClick={() => setKind("")}><span>All</span><span>{data.total}</span></button></li>
              {(Object.keys(KIND_LABELS) as GapKind[]).map((k) => (
                <li key={k}>
                  <button className={`data-item${kind === k ? " active" : ""}`} disabled={!data.counts[k]} onClick={() => setKind(k)}>
                    <span>{KIND_LABELS[k]}</span><span className="data-muted">{data.counts[k]}</span>
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>

      <div className="data-column wide">
        {error && <div className="data-error" role="alert">{error}</div>}
        {data && !gaps.length && (
          <div className="data-card"><p className="data-muted">No gaps of this kind. Add sources or set an objective to find more.</p></div>
        )}
        {gaps.map((gap) => (
          <article key={gap.gap_id} className={`data-card gap-card sev-${gap.severity}`}>
            <div className="data-row" style={{ justifyContent: "space-between" }}>
              <strong>{gap.title}</strong>
              <span className="data-row">
                <span className="status-pill">{KIND_LABELS[gap.kind]}</span>
                <span className={`sev-chip sev-${gap.severity}`}>{gap.severity}</span>
              </span>
            </div>
            <div>{gap.detail}</div>
            {gap.evidence.length > 0 && gap.kind !== "author_stated" && (
              <ul className="gap-evidence">
                {gap.evidence.map((e, i) => (
                  <li key={i}>
                    “{e.text}”
                    {e.source_id && (
                      <button className="link-button" onClick={() => onOpenSource(e.source_id!, e.claim_id ?? undefined)}>
                        {e.source_title || "source"}
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            )}
            {gap.kind === "author_stated" && gap.evidence[0]?.source_id && (
              <div className="data-muted">
                In{" "}
                <button className="link-button" onClick={() => onOpenSource(gap.evidence[0].source_id!, gap.evidence[0].claim_id ?? undefined)}>
                  {gap.evidence[0].source_title || "source"}
                </button>
              </div>
            )}
            {gap.kind === "shallow_evidence" && gap.source_ids.length > 0 && (
              <div className="data-muted">{gap.source_ids.length} source(s) to upload in full.</div>
            )}
            <div className="gap-suggestion">Next step: {gap.suggestion}</div>
          </article>
        ))}
      </div>
    </section>
  );
}
