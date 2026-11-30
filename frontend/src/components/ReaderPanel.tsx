import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";
import { api } from "../api";
import { useAppState, useDispatch } from "../store/AppContext";
import { toast } from "./Sidebar";
import type { CueKind, HighlightKind, PaperClaim, PaperView, ReviewStatus, SourceRecord } from "../types";
import "../data.css";
import "../reader.css";

const HIGHLIGHT_LABELS: Record<HighlightKind, string> = {
  contested: "Contested",
  stated_gap: "Stated gap",
  corroborated: "Corroborated",
  single_source: "Single source",
  rejected: "Rejected",
};
const CUE_LABELS: Record<CueKind, string> = {
  limitation: "Limitation",
  open_question: "Open question",
  future_work: "Future work",
};
const KIND_ORDER: HighlightKind[] = ["contested", "stated_gap", "corroborated", "single_source", "rejected"];

interface Segment {
  start: number;
  end: number;
  claims: string[];
  cue: CueKind | null;
}

/** Split the text at every highlight, cue and section boundary. */
function segments(view: PaperView): Segment[] {
  const marks = new Set<number>([0, view.text.length]);
  view.highlights.forEach((h) => { marks.add(h.start); marks.add(h.end); });
  view.cues.forEach((c) => { marks.add(c.start); marks.add(c.end); });
  view.sections.forEach((s) => marks.add(s.start));
  const points = [...marks].filter((p) => p >= 0 && p <= view.text.length).sort((a, b) => a - b);
  const out: Segment[] = [];
  for (let i = 0; i < points.length - 1; i++) {
    const start = points[i];
    const end = points[i + 1];
    if (end <= start) continue;
    out.push({
      start,
      end,
      claims: view.highlights.filter((h) => h.start <= start && h.end >= end).map((h) => h.claim_id),
      cue: view.cues.find((c) => c.start <= start && c.end >= end)?.kind ?? null,
    });
  }
  return out;
}

export function ReaderPanel({
  sourceId,
  focusClaimId,
  onSelectSource,
}: {
  sourceId: string;
  focusClaimId: string;
  onSelectSource: (sourceId: string) => void;
}) {
  const { currentProjectId: projectId } = useAppState();
  const dispatch = useDispatch();
  const [sources, setSources] = useState<SourceRecord[]>([]);
  const [view, setView] = useState<PaperView | null>(null);
  const [selected, setSelected] = useState("");
  const [hidden, setHidden] = useState<Set<string>>(new Set());
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const textRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    api.sources.list(projectId).then(setSources).catch(() => setSources([]));
  }, [projectId]);

  const load = useCallback(async () => {
    if (!sourceId) { setView(null); return; }
    setLoading(true);
    try {
      setView(await api.papers.view(projectId, sourceId));
      setError("");
    } catch (e) {
      setView(null);
      setError(e instanceof Error ? e.message : "Could not load the paper.");
    } finally {
      setLoading(false);
    }
  }, [projectId, sourceId]);

  useEffect(() => { void load(); }, [load]);
  useEffect(() => { setSelected(focusClaimId); }, [focusClaimId, sourceId]);

  const claimsById = useMemo(
    () => Object.fromEntries((view?.claims ?? []).map((c) => [c.claim_id, c])) as Record<string, PaperClaim>,
    [view],
  );
  const parts = useMemo(() => (view?.text_available ? segments(view) : []), [view]);
  const sectionAt = useMemo(() => new Set((view?.sections ?? []).map((s) => s.start)), [view]);

  const scrollTo = useCallback((claimId: string) => {
    textRef.current?.querySelector(`[data-claims~="${CSS.escape(claimId)}"]`)?.scrollIntoView({ block: "center", behavior: "smooth" });
  }, []);

  useEffect(() => { if (focusClaimId) scrollTo(focusClaimId); }, [focusClaimId, parts, scrollTo]);

  const select = (claimId: string, scroll = false) => {
    setSelected(claimId);
    dispatch({ type: "SET_SELECTION", payload: { kind: "claim", id: claimId } });
    if (scroll) scrollTo(claimId);
  };

  const review = async (claimId: string, decision: ReviewStatus) => {
    try {
      await api.claims.review(projectId, claimId, decision);
      toast(`Claim ${decision}`, "good");
      await load();
    } catch (e) {
      toast(e instanceof Error ? e.message : "Review failed", "bad");
    }
  };

  const toggle = (key: string) => setHidden((prev) => {
    const next = new Set(prev);
    if (next.has(key)) next.delete(key); else next.add(key);
    return next;
  });

  const renderSegment = (seg: Segment): ReactNode => {
    const text = view!.text.slice(seg.start, seg.end);
    const visible = seg.claims.map((id) => claimsById[id]).filter((c) => c && !hidden.has(c.highlight));
    const anchor = sectionAt.has(seg.start) ? `reader-sec-${seg.start}` : undefined;
    if (visible.length) {
      const top = [...visible].sort((a, b) => KIND_ORDER.indexOf(a.highlight) - KIND_ORDER.indexOf(b.highlight))[0];
      const isSelected = seg.claims.includes(selected);
      return (
        <mark
          key={seg.start}
          id={anchor}
          data-claims={seg.claims.join(" ")}
          className={`hl hl-${top.highlight} review-${top.review_status}${isSelected ? " hl-selected" : ""}`}
          title={`${HIGHLIGHT_LABELS[top.highlight]} · ${top.review_status}${visible.length > 1 ? ` · ${visible.length} claims` : ""}`}
          onClick={() => select(top.claim_id)}
        >
          {text}
        </mark>
      );
    }
    if (seg.cue && !hidden.has("cues")) {
      return <span key={seg.start} id={anchor} className="cue" title={`Author-stated ${CUE_LABELS[seg.cue].toLowerCase()}`}>{text}</span>;
    }
    return <span key={seg.start} id={anchor}>{text}</span>;
  };

  const selectedClaim = selected ? claimsById[selected] : undefined;
  const unlocated = (view?.claims ?? []).filter((c) => !c.location);

  return (
    <section className="data-panel adaptive-panel reader-panel" aria-label="Paper reader">
      <div className="data-column">
        <div className="data-card">
          <div className="data-card-title">Paper</div>
          <select value={sourceId} onChange={(e) => onSelectSource(e.target.value)} aria-label="Paper to read">
            <option value="">Choose a source…</option>
            {sources.map((s) => (
              <option key={s.source_id} value={s.source_id}>{s.title || s.source_id} ({s.claim_count})</option>
            ))}
          </select>
          {view && (
            <div className="data-muted">
              {view.stats.located}/{view.stats.claims} claims placed
              {view.stats.approximate ? ` (${view.stats.approximate} approximate)` : ""} · text: {view.text_kind ?? "none"}
              {view.truncated ? " (truncated)" : ""}
            </div>
          )}
        </div>

        {view && (
          <div className="data-card">
            <div className="data-card-title">Highlights</div>
            {KIND_ORDER.map((kind) => (
              <label key={kind} className="reader-legend">
                <input type="checkbox" checked={!hidden.has(kind)} onChange={() => toggle(kind)} />
                <span className={`hl hl-${kind}`}>{HIGHLIGHT_LABELS[kind]}</span>
                <span className="data-muted">{view.stats[kind] ?? 0}</span>
              </label>
            ))}
            <label className="reader-legend">
              <input type="checkbox" checked={!hidden.has("cues")} onChange={() => toggle("cues")} />
              <span className="cue">Stated gap (not a claim)</span>
              <span className="data-muted">{view.cues.length}</span>
            </label>
            <div className="data-muted">Solid underline: accepted · dashed: unreviewed.</div>
          </div>
        )}

        {view && view.sections.length > 1 && (
          <div className="data-card">
            <div className="data-card-title">Sections</div>
            <ul className="data-list">
              {view.sections.map((s) => (
                <li key={s.start}>
                  <button className="data-item" onClick={() => textRef.current?.querySelector(`#reader-sec-${s.start}`)?.scrollIntoView({ behavior: "smooth" })}>
                    <span>{s.title || "Untitled"}</span>{s.page ? <span className="data-muted">p. {s.page}</span> : null}
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>

      <div className="data-column wide">
        {error && <div className="data-error" role="alert">{error}</div>}
        {!sourceId && <div className="data-card"><p className="data-muted">Choose a source to read it with its claims highlighted.</p></div>}
        {loading && !view && <div className="data-card"><p className="data-muted">Loading…</p></div>}
        {view && (
          <div className="data-card reader-doc">
            <div>
              <h2 className="reader-title">{view.source.title}</h2>
              <div className="data-muted">
                {[view.source.authors.slice(0, 4).join(", "), view.source.year, view.source.doi && `doi:${view.source.doi}`,
                  view.source.arxiv_id && `arXiv:${view.source.arxiv_id}`].filter(Boolean).join(" · ")}
                {view.source.url && <> · <a href={view.source.url} target="_blank" rel="noreferrer">open source</a></>}
              </div>
            </div>
            {view.text_available ? (
              <div className="reader-text" ref={textRef}>{parts.map(renderSegment)}</div>
            ) : (
              <p className="data-muted">
                No text is stored for this source (only metadata was ingested). Its claims are listed on the right.
              </p>
            )}
          </div>
        )}
      </div>

      {view && (
        <div className="data-column">
          {selectedClaim && (
            <div className="data-card">
              <div className="data-row" style={{ justifyContent: "space-between" }}>
                <span className={`hl hl-${selectedClaim.highlight}`}>{HIGHLIGHT_LABELS[selectedClaim.highlight]}</span>
                <span className="status-pill">{selectedClaim.review_status}</span>
              </div>
              <div>{selectedClaim.text}</div>
              <div className="data-muted">
                {selectedClaim.source_count ?? 1} source(s) · {selectedClaim.relations.supports} supporting ·{" "}
                {selectedClaim.relations.contradicts} conflicting
                {selectedClaim.gap_cue ? ` · ${CUE_LABELS[selectedClaim.gap_cue]}` : ""}
                {selectedClaim.location?.match === "approximate" ? " · placed approximately" : ""}
              </div>
              <div className="data-row">
                <button className="btn btn-sm" onClick={() => review(selectedClaim.claim_id, "accepted")}>Accept</button>
                <button className="btn btn-sm" onClick={() => review(selectedClaim.claim_id, "rejected")}>Reject</button>
                {selectedClaim.review_status !== "unreviewed" && (
                  <button className="btn btn-sm" onClick={() => review(selectedClaim.claim_id, "unreviewed")}>Reset</button>
                )}
              </div>
            </div>
          )}

          <div className="data-card">
            <div className="data-card-title">Gaps in this paper ({view.gaps.length})</div>
            {!view.gaps.length && <p className="data-muted">No gaps detected for this source.</p>}
            {view.gaps.map((gap) => (
              <button key={gap.gap_id} className={`gap-item sev-${gap.severity}`}
                onClick={() => { const id = gap.claim_ids.find((c) => claimsById[c]); if (id) select(id, true); }}>
                <strong>{gap.title}</strong>
                <span>{gap.detail}</span>
              </button>
            ))}
          </div>

          {!!unlocated.length && (
            <div className="data-card">
              <div className="data-card-title">{view.text_available ? `Not found in text (${unlocated.length})` : `Claims (${unlocated.length})`}</div>
              {unlocated.map((c) => (
                <button key={c.claim_id} className={`gap-item claim-${c.highlight}`} onClick={() => select(c.claim_id)}>
                  <span className={`hl hl-${c.highlight}`}>{HIGHLIGHT_LABELS[c.highlight]}</span>
                  <span>{c.text}</span>
                </button>
              ))}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
