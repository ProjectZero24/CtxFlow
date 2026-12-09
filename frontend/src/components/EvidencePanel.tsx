import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { useAppState, useDispatch } from "../store/AppContext";
import type { ClaimDetail, ClaimList, PriorityTier, ReviewStatus } from "../types";
import "../data.css";

const PAGE = 50;
const REVIEW_TONE: Record<ReviewStatus, string> = { accepted: "ok", rejected: "error", unreviewed: "partial" };
const PRIORITY_TONE: Record<PriorityTier, string> = { high: "error", medium: "partial", low: "unavailable" };
const REASON_LABEL: Record<string, string> = {
  conflict: "conflicts with another claim",
  review_conflict: "merged duplicates had different review decisions",
  cited_in_report: "cited in a report",
  missing_provenance: "no source",
  multi_source: "reported by several sources",
  possible_duplicate: "possible duplicate",
  relevant_to_objective: "relevant to the objective",
  framing_sentence: "framing sentence",
};

export function EvidencePanel({ sourceFilter, onClearSource }: { sourceFilter: string; onClearSource: () => void }) {
  const { currentProjectId: projectId } = useAppState();
  const dispatch = useDispatch();
  const [review, setReview] = useState<ReviewStatus | "">("");
  const [priority, setPriority] = useState<PriorityTier | "">("");
  const [sort, setSort] = useState<"priority" | "timestamp">("priority");
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);
  const [list, setList] = useState<ClaimList | null>(null);
  const [selected, setSelected] = useState<ClaimDetail | null>(null);
  const [checked, setChecked] = useState<Set<string>>(new Set());
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    try {
      setList(await api.claims.list(projectId, { review, priority, sort, q: query, source_id: sourceFilter, offset, limit: PAGE }));
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load claims.");
    }
  }, [projectId, review, priority, sort, query, sourceFilter, offset]);

  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => { setSelected(null); setOffset(0); setChecked(new Set()); }, [projectId, review, priority, sort, query, sourceFilter]);

  const open = async (claimId: string) => {
    try {
      const detail = await api.claims.get(projectId, claimId);
      setSelected(detail);
      setNote(detail.review_note ?? "");
      dispatch({ type: "SET_SELECTION", payload: { kind: "claim", id: claimId } });
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not open claim.");
    }
  };

  const decide = async (decision: ReviewStatus) => {
    if (!selected) return;
    setBusy(true);
    try {
      setSelected(await api.claims.review(projectId, selected.claim_id, decision, note));
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Review failed.");
    } finally {
      setBusy(false);
    }
  };

  const decideBatch = async (decision: ReviewStatus, opts: { claim_ids?: string[]; source_id?: string }) => {
    setBusy(true);
    try {
      const result = await api.claims.reviewBatch(projectId, decision, { ...opts, note });
      const failed = Object.keys(result.errors).length;
      setError(failed ? `${failed} claim(s) could not be updated.` : "");
      setChecked(new Set());
      await refresh();
      if (selected) setSelected(await api.claims.get(projectId, selected.claim_id));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Batch review failed.");
    } finally {
      setBusy(false);
    }
  };

  const toggle = (claimId: string) =>
    setChecked((prev) => {
      const next = new Set(prev);
      if (next.has(claimId)) next.delete(claimId);
      else next.add(claimId);
      return next;
    });

  const counts = list?.review_counts;
  const priorities = list?.priority_counts;
  const total = list?.total ?? 0;
  const selectedPriority = selected?.review_priority;

  return (
    <section className="data-panel" aria-label="Evidence review">
      <div className="data-column" style={{ flexBasis: 420 }}>
        <div className="data-card">
          <div className="data-row" style={{ justifyContent: "space-between" }}>
            <div className="data-card-title">Claims</div>
            <label className="data-check">
              Sort
              <select value={sort} onChange={(e) => setSort(e.target.value as "priority" | "timestamp")} aria-label="Sort claims">
                <option value="priority">review priority</option>
                <option value="timestamp">oldest first</option>
              </select>
            </label>
          </div>
          {counts && (
            <div className="data-row">
              {(Object.keys(REVIEW_TONE) as ReviewStatus[]).map((k) => (
                <button key={k} className={`status-pill status-${REVIEW_TONE[k]}`} style={{ cursor: "pointer", opacity: review && review !== k ? 0.5 : 1 }}
                  onClick={() => setReview(review === k ? "" : k)}>{k} {counts[k] ?? 0}</button>
              ))}
            </div>
          )}
          {priorities && (
            <div className="data-row" aria-label="Review priority">
              <span className="data-muted">To review:</span>
              {(Object.keys(PRIORITY_TONE) as PriorityTier[]).map((k) => (
                <button key={k} className={`status-pill status-${PRIORITY_TONE[k]}`} style={{ cursor: "pointer", opacity: priority && priority !== k ? 0.5 : 1 }}
                  onClick={() => setPriority(priority === k ? "" : k)}>{k} {priorities[k] ?? 0}</button>
              ))}
            </div>
          )}
          <input placeholder="Filter text" value={query} onChange={(e) => setQuery(e.target.value)} />
          {sourceFilter && (
            <div className="data-row">
              <span className="data-muted">Source: <span className="mono">{sourceFilter}</span></span>
              <button className="btn btn-sm" onClick={onClearSource}>Clear</button>
              <button className="btn btn-sm" disabled={busy} title="Accept every unreviewed claim from this source"
                onClick={() => void decideBatch("accepted", { source_id: sourceFilter })}>Accept all unreviewed</button>
            </div>
          )}
          {checked.size > 0 && (
            <div className="data-row" role="toolbar" aria-label="Batch review">
              <span className="data-muted">{checked.size} selected</span>
              <button className="btn btn-primary btn-sm" disabled={busy} onClick={() => void decideBatch("accepted", { claim_ids: [...checked] })}>Accept</button>
              <button className="btn btn-sm" disabled={busy} onClick={() => void decideBatch("rejected", { claim_ids: [...checked] })}>Reject</button>
              <button className="btn btn-sm" disabled={busy} onClick={() => setChecked(new Set())}>Clear</button>
            </div>
          )}
          {!total && <p className="data-muted">No claims match.</p>}
          <ul className="data-list">
            {list?.claims.map((c) => {
              const tier = c.review_priority?.tier;
              return (
                <li key={c.claim_id} className="data-row" style={{ alignItems: "flex-start", flexWrap: "nowrap" }}>
                  <input type="checkbox" aria-label="Select for batch review" checked={checked.has(c.claim_id)} onChange={() => toggle(c.claim_id)} />
                  <button className={`data-item ${selected?.claim_id === c.claim_id ? "active" : ""}`} onClick={() => open(c.claim_id)}>
                    <span>{c.text.length > 140 ? `${c.text.slice(0, 140)}…` : c.text}</span>
                    <span className="data-row" style={{ gap: 4 }}>
                      {tier && tier !== "none" && <span className={`status-pill status-${PRIORITY_TONE[tier]}`}>{tier}</span>}
                      {(c.source_count ?? 0) > 1 && <span className="status-pill status-ok" title="Distinct sources">{c.source_count} sources</span>}
                      {c.resolution === "possible_duplicate" && <span className="status-pill status-partial">possible duplicate</span>}
                      <span className={`status-pill status-${REVIEW_TONE[c.review_status]}`}>{c.review_status}</span>
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
          {total > PAGE && (
            <div className="data-row">
              <button className="btn btn-sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Prev</button>
              <span className="data-muted">{offset + 1}–{Math.min(offset + PAGE, total)} of {total}</span>
              <button className="btn btn-sm" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)}>Next</button>
            </div>
          )}
        </div>
      </div>

      <div className="data-column wide">
        {error && <div className="data-error" role="alert">{error}</div>}
        {!selected && <p className="data-muted">Select a claim to review its provenance. Claims are sorted by review priority; tick several to accept or reject them together. Rejected claims are never used as evidence or cited.</p>}
        {selected && (
          <>
            <div className="data-card">
              <div className="data-row" style={{ justifyContent: "space-between" }}>
                <div className="data-card-title">Claim</div>
                <span className={`status-pill status-${REVIEW_TONE[selected.review_status]}`}>{selected.review_status}</span>
              </div>
              <p style={{ margin: 0 }}>{selected.text}</p>
              {selectedPriority && selectedPriority.tier !== "none" && (
                <div className="data-row">
                  <span className={`status-pill status-${PRIORITY_TONE[selectedPriority.tier as PriorityTier]}`}>{selectedPriority.tier} priority</span>
                  <span className="data-muted">{selectedPriority.reasons.map((r) => REASON_LABEL[r] ?? r).join(" · ") || "routine"}</span>
                </div>
              )}
              {!!selected.review_conflict?.length && (
                <div className="data-warning" role="status">
                  Merged duplicates had different decisions ({selected.review_conflict.join(", ")}); review this claim again.
                </div>
              )}
              {selected.possible_duplicate_of && (
                <div className="data-row">
                  <span className="data-muted">Possible duplicate of</span>
                  <button className="btn btn-sm" onClick={() => open(selected.possible_duplicate_of!)}>
                    <span className="mono">{selected.possible_duplicate_of}</span>
                  </button>
                </div>
              )}
              <dl className="data-values">
                <div><dt>source</dt><dd>{selected.source_title || "—"}</dd></div>
                <div><dt>sources</dt><dd>{selected.source_count ?? selected.source_ids.length}</dd></div>
                <div><dt>extractions</dt><dd>{selected.extraction_count ?? 1}</dd></div>
                <div><dt>origin</dt><dd>{selected.origin}</dd></div>
                <div><dt>method</dt><dd>{selected.extraction_method ?? "—"}</dd></div>
                <div><dt>extractor</dt><dd>{selected.extractor_version ?? "—"}</dd></div>
                <div><dt>page</dt><dd>{selected.page ?? "—"}</dd></div>
                <div><dt>section</dt><dd>{selected.section ?? "—"}</dd></div>
                <div><dt>status</dt><dd>{selected.status}</dd></div>
                <div><dt>id</dt><dd>{selected.claim_id}</dd></div>
              </dl>
              {selected.source?.doi && <div className="data-muted">DOI: {selected.source.doi}</div>}
            </div>

            <div className="data-card">
              <div className="data-card-title">Review</div>
              <textarea rows={2} placeholder="Note (optional)" value={note} onChange={(e) => setNote(e.target.value)} />
              <div className="data-row">
                <button className="btn btn-primary btn-sm" disabled={busy} onClick={() => decide("accepted")}>Accept</button>
                <button className="btn btn-sm" disabled={busy} onClick={() => decide("rejected")}>Reject</button>
                <button className="btn btn-sm" disabled={busy || selected.review_status === "unreviewed"} onClick={() => decide("unreviewed")}>Reset</button>
              </div>
              {selected.review_history.map((h, i) => (
                <div key={i} className="data-muted">
                  {new Date(h.at * 1000).toLocaleString()} · {h.actor ?? "user"}: {h.from} → {h.to}{h.note ? ` — ${h.note}` : ""}
                </div>
              ))}
            </div>

            {(selected.contradictions.length > 0 || selected.supersessions.length > 0) && (
              <div className="data-card">
                <div className="data-card-title">Related claims</div>
                {[...selected.contradictions, ...selected.supersessions].map((r) => (
                  <button key={`${r.relation}:${r.direction}:${r.node_id}`} className="data-item" onClick={() => open(r.node_id)}>
                    <span>{r.text}</span>
                    <span className="status-pill status-partial">{r.direction === "out" ? r.relation : `${r.relation} (by)`}</span>
                  </button>
                ))}
              </div>
            )}
          </>
        )}
      </div>
    </section>
  );
}
