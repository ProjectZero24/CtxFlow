import { useEffect, useState } from "react";
import { X } from "lucide-react";
import { api } from "../api";
import { useAppState, useDispatch } from "../store/AppContext";
import { TraceView } from "../components/TracePanel";
import type { ClaimDetail } from "../types";

const REVIEW_TONE = { accepted: "ok", rejected: "error", unreviewed: "partial" } as const;

export function InspectorPanel() {
  const { selection } = useAppState();
  const dispatch = useDispatch();

  return (
    <aside className="shell-panel inspector" aria-label="Inspector">
      <div className="inspector-head">
        <div className="inspector-title">
          <div className="inspector-kind">{selection ? (selection.kind === "claim" ? "Claim" : "Node") : "Inspector"}</div>
          {selection && <code className="inspector-id">{selection.id}</code>}
        </div>
        {selection && (
          <button className="btn-icon" onClick={() => dispatch({ type: "SET_SELECTION", payload: null })} aria-label="Clear selection">
            <X aria-hidden />
          </button>
        )}
      </div>
      {!selection && <p className="inspector-empty">Select a citation, claim or graph node to see its provenance.</p>}
      {selection?.kind === "claim" && <ClaimSummary key={selection.id} claimId={selection.id} />}
      {selection && <TraceView key={selection.id} nodeId={selection.id} />}
    </aside>
  );
}

function ClaimSummary({ claimId }: { claimId: string }) {
  const { currentProjectId } = useAppState();
  const [claim, setClaim] = useState<ClaimDetail | null>(null);

  useEffect(() => {
    let active = true;
    api.claims.get(currentProjectId, claimId)
      .then((c) => { if (active) setClaim(c); })
      .catch(() => { if (active) setClaim(null); });
    return () => { active = false; };
  }, [claimId, currentProjectId]);

  if (!claim) return null;
  return (
    <div className="inspector-summary">
      <p>{claim.text}</p>
      <div className="trace-type">
        <span className={`status-pill status-${REVIEW_TONE[claim.review_status]}`}>{claim.review_status}</span>
        {" · "}{claim.source_title || "no source"}
        {claim.page != null && ` · p. ${claim.page}`}
        {claim.section && ` · ${claim.section}`}
      </div>
    </div>
  );
}
