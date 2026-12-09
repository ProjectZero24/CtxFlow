import { useState, useEffect } from "react";
import { useAppState } from "../store/AppContext";
import { api } from "../api";
import type { TraceResponse } from "../types";

type TraceTab = "supporting" | "superseded" | "contradictions" | "sources";

export function TraceView({ nodeId }: { nodeId: string }) {
  const state = useAppState();

  const [trace, setTrace] = useState<TraceResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [tab, setTab] = useState<TraceTab>("supporting");

  useEffect(() => {
    setLoading(true);
    setTrace(null);
    api.trace(nodeId, state.currentProjectId)
      .then(setTrace)
      .catch(() => setTrace(null))
      .finally(() => setLoading(false));
  }, [nodeId, state.currentProjectId]);

  const tabs: { id: TraceTab; label: string; count: number }[] = [
    { id: "supporting",     label: "Supporting",     count: trace?.provenance_chain.length ?? 0 },
    { id: "superseded",     label: "Superseded",     count: trace?.superseded_claims.length ?? 0 },
    { id: "contradictions", label: "Contradictions", count: trace?.contradictions.length ?? 0 },
    { id: "sources",        label: "Sources",        count: trace?.source_papers.length ?? 0 },
  ];

  return (
    <>
      <div className="trace-tabs" role="tablist" aria-label="Evidence trace">
        {tabs.map((t) => (
          <button
            key={t.id}
            role="tab"
            className={`trace-tab ${tab === t.id ? "active" : ""}`}
            aria-selected={tab === t.id}
            onClick={() => setTab(t.id)}
          >
            {t.label}
            {t.count > 0 && <span className="tab-count">{t.count}</span>}
          </button>
        ))}
      </div>

      <div className="trace-content" role="tabpanel">
        {loading && (
          <div className="trace-loading">
            <span className="spinner" aria-label="Loading trace" />
          </div>
        )}

        {!loading && tab === "supporting" && (
          <ul className="trace-list">
            {(trace?.provenance_chain ?? []).length === 0
              ? <li className="trace-empty-item">No supporting chain found</li>
              : trace!.provenance_chain.map((step, i) => (
                <li key={i} className="trace-item">
                  {step.edge_relation && <div className="trace-relation">{step.edge_relation}</div>}
                  <div className="trace-body">{step.content.slice(0, 280)}</div>
                  <div className="trace-type">{step.node_type} · {step.status}</div>
                </li>
              ))}
          </ul>
        )}

        {!loading && tab === "superseded" && (
          <ul className="trace-list">
            {(trace?.superseded_claims ?? []).length === 0
              ? <li className="trace-empty-item">No superseded claims</li>
              : trace!.superseded_claims.map((n) => (
                <li key={n.id} className="trace-item trace-superseded">
                  <div className="trace-body">{n.content.slice(0, 280)}</div>
                  <div className="trace-type">{n.node_type} · superseded</div>
                </li>
              ))}
          </ul>
        )}

        {!loading && tab === "contradictions" && (
          <ul className="trace-list">
            {(trace?.contradictions ?? []).length === 0
              ? <li className="trace-empty-item">No contradictions detected</li>
              : trace!.contradictions.map((c, i) => (
                <li key={i} className="trace-item trace-contradiction">
                  <div className="trace-relation">contradicts via {c.relation}</div>
                  <div className="trace-body">{c.content.slice(0, 280)}</div>
                </li>
              ))}
          </ul>
        )}

        {!loading && tab === "sources" && (
          <ul className="trace-list">
            {(trace?.source_papers ?? []).length === 0
              ? <li className="trace-empty-item">No source papers linked</li>
              : trace!.source_papers.map((n) => (
                <li key={n.id} className="trace-item">
                  <div className="trace-body font-medium">{(n.metadata?.title as string) || n.content.slice(0, 120)}</div>
                  {n.metadata?.year != null && <div className="trace-type">{`${n.metadata.year as string | number}`}</div>}
                </li>
              ))}
          </ul>
        )}
      </div>
    </>
  );
}
