import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { useAppState } from "../store/AppContext";
import { toast } from "./Sidebar";
import type {
  CheckpointMode, CheckpointPolicy, EvidenceLink, Guidance, GuidanceKind, Hypothesis, HypothesisStatus,
  NoteKind, ResearcherNote,
} from "../types";
import "../data.css";

const STATUS_TONE: Record<HypothesisStatus, string> = {
  open: "partial", supported: "ok", refuted: "error", inconclusive: "partial", parked: "unavailable",
};
const VERDICT_TONE: Record<string, string> = {
  supported: "ok", refuted: "error", inconclusive: "partial", insufficient_evidence: "unavailable",
  undetermined: "unavailable",
};
const GUIDANCE_LABEL: Record<GuidanceKind, string> = {
  focus: "Focus — added to research queries",
  exclude: "Exclude — de-emphasised in answers",
  instruction: "Instruction — followed when answering",
};
const NOTE_LABEL: Record<NoteKind, string> = {
  note: "Note", prior_result: "Prior result", constraint: "Constraint", known_fact: "Known fact",
  data_description: "Data description",
};
const CHECKPOINT_LABEL: Record<string, string> = {
  research_run: "Research runs (incl. hypothesis searches)",
  test_hypothesis: "Statistical tests of hypotheses",
  assess_hypothesis: "Weighing evidence for hypotheses",
  analyze_dataset: "Dataset analyses",
  create_chart: "Charts",
  draft_report: "Drafting a report",
  rebuild_report: "Rebuilding a stale report",
};
const MODE_LABEL: Record<CheckpointMode, string> = {
  ask: "Ask me every time", ask_first_time: "Ask once per session", auto: "Run automatically",
};

function errorMessage(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback;
}

function EvidenceList({ title, items }: { title: string; items: EvidenceLink[] }) {
  if (!items.length) return null;
  return (
    <>
      <div className="data-caption">{title} ({items.length})</div>
      <ul className="data-list">
        {items.map((e) => (
          <li key={e.node_id} className="data-muted">
            <span className="mono">{e.node_id}</span> — {e.note}
          </li>
        ))}
      </ul>
    </>
  );
}

export function HypothesesPanel() {
  const { currentProjectId: projectId } = useAppState();
  const [hypotheses, setHypotheses] = useState<Hypothesis[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [guidance, setGuidance] = useState<Guidance[]>([]);
  const [notes, setNotes] = useState<ResearcherNote[]>([]);
  const [policy, setPolicy] = useState<CheckpointPolicy | null>(null);
  const [error, setError] = useState("");

  const [statement, setStatement] = useState("");
  const [rationale, setRationale] = useState("");
  const [priority, setPriority] = useState(3);
  const [variables, setVariables] = useState("");
  const [guidanceKind, setGuidanceKind] = useState<GuidanceKind>("focus");
  const [guidanceText, setGuidanceText] = useState("");
  const [noteKind, setNoteKind] = useState<NoteKind>("prior_result");
  const [noteText, setNoteText] = useState("");
  const [statusNote, setStatusNote] = useState("");

  const load = useCallback(async () => {
    try {
      const [h, g, n, p] = await Promise.all([
        api.collaboration.hypotheses(projectId),
        api.collaboration.guidance(projectId),
        api.notes.list(projectId),
        api.collaboration.checkpoints(projectId),
      ]);
      setHypotheses(h);
      setGuidance(g);
      setNotes(n);
      setPolicy(p);
      setSelectedId((prev) => (prev && h.some((x) => x.hypothesis_id === prev) ? prev : h[0]?.hypothesis_id ?? null));
      setError("");
    } catch (e) {
      setError(errorMessage(e, "Could not load researcher input."));
    }
  }, [projectId]);

  useEffect(() => { void load(); }, [load]);

  const selected = hypotheses.find((h) => h.hypothesis_id === selectedId) ?? null;

  const addHypothesis = async () => {
    if (!statement.trim()) return;
    try {
      const created = await api.collaboration.createHypothesis(projectId, {
        statement: statement.trim(), rationale: rationale.trim(), priority,
        variables: variables.split(",").map((v) => v.trim()).filter(Boolean),
      });
      setStatement(""); setRationale(""); setVariables(""); setPriority(3);
      setSelectedId(created.hypothesis_id);
      toast("Hypothesis added; the coordinator will investigate it", "good");
      void load();
    } catch (e) {
      toast(errorMessage(e, "Could not add the hypothesis."), "bad");
    }
  };

  const setStatus = async (status: HypothesisStatus) => {
    if (!selected) return;
    try {
      await api.collaboration.updateHypothesis(projectId, selected.hypothesis_id, {
        status, ...(statusNote.trim() ? { status_note: statusNote.trim() } : {}),
      });
      setStatusNote("");
      toast(`Marked ${status}`, "good");
      void load();
    } catch (e) {
      toast(errorMessage(e, "Could not update the hypothesis."), "bad");
    }
  };

  const setHypothesisPriority = async (value: number) => {
    if (!selected) return;
    try {
      await api.collaboration.updateHypothesis(projectId, selected.hypothesis_id, { priority: value });
      void load();
    } catch (e) {
      toast(errorMessage(e, "Could not update the priority."), "bad");
    }
  };

  const removeHypothesis = async () => {
    if (!selected || !window.confirm("Delete this hypothesis and its history?")) return;
    try {
      await api.collaboration.deleteHypothesis(projectId, selected.hypothesis_id);
      setSelectedId(null);
      void load();
    } catch (e) {
      toast(errorMessage(e, "Could not delete the hypothesis."), "bad");
    }
  };

  const addGuidance = async () => {
    if (!guidanceText.trim()) return;
    try {
      await api.collaboration.addGuidance(projectId, { kind: guidanceKind, text: guidanceText.trim() });
      setGuidanceText("");
      void load();
    } catch (e) {
      toast(errorMessage(e, "Could not add guidance."), "bad");
    }
  };

  const toggleGuidance = async (g: Guidance) => {
    try {
      await api.collaboration.updateGuidance(projectId, g.guidance_id, { active: !g.active });
      void load();
    } catch (e) {
      toast(errorMessage(e, "Could not update guidance."), "bad");
    }
  };

  const removeGuidance = async (g: Guidance) => {
    try {
      await api.collaboration.deleteGuidance(projectId, g.guidance_id);
      void load();
    } catch (e) {
      toast(errorMessage(e, "Could not delete guidance."), "bad");
    }
  };

  const addNote = async () => {
    if (!noteText.trim()) return;
    try {
      await api.notes.create({ project_id: projectId, content: noteText.trim(), kind: noteKind });
      setNoteText("");
      toast("Saved as researcher-provided information", "good");
      void load();
    } catch (e) {
      toast(errorMessage(e, "Could not save the information."), "bad");
    }
  };

  const changeCheckpoint = async (key: string, mode: CheckpointMode) => {
    try {
      setPolicy(await api.collaboration.setCheckpoints(projectId, { [key]: mode }));
    } catch (e) {
      toast(errorMessage(e, "Could not change the checkpoint."), "bad");
    }
  };

  return (
    <section className="data-panel" aria-label="Hypotheses and guidance">
      <div className="data-column">
        <div className="data-card">
          <div className="data-card-title">New hypothesis</div>
          <textarea rows={3} placeholder="e.g. Learned sparse retrieval beats BM25 on long documents"
            value={statement} onChange={(e) => setStatement(e.target.value)} aria-label="Hypothesis statement" />
          <textarea rows={2} placeholder="Why you think so (optional)" value={rationale}
            onChange={(e) => setRationale(e.target.value)} aria-label="Rationale" />
          <input placeholder="Dataset variables to test, comma-separated (optional)" value={variables}
            onChange={(e) => setVariables(e.target.value)} aria-label="Variables" />
          <label className="data-check" style={{ justifyContent: "space-between" }}>
            Priority
            <select value={priority} onChange={(e) => setPriority(Number(e.target.value))} aria-label="Priority">
              {[5, 4, 3, 2, 1].map((p) => <option key={p} value={p}>{p}{p === 5 ? " (highest)" : ""}</option>)}
            </select>
          </label>
          <button className="btn btn-sm btn-primary" onClick={() => void addHypothesis()} disabled={!statement.trim()}>
            Add hypothesis
          </button>
          <p className="data-muted" style={{ margin: 0 }}>
            The coordinator searches for supporting and challenging evidence, tests named variables against
            datasets, and proposes a verdict. Only you decide the status.
          </p>
        </div>

        <div className="data-card">
          <div className="data-card-title">Hypotheses</div>
          {!hypotheses.length && <p className="data-muted">No hypotheses yet.</p>}
          <ul className="data-list">
            {hypotheses.map((h) => (
              <li key={h.hypothesis_id}>
                <button className={`data-item ${selectedId === h.hypothesis_id ? "active" : ""}`}
                  onClick={() => setSelectedId(h.hypothesis_id)} title={h.statement}>
                  <span>p{h.priority} · {h.statement.length > 60 ? `${h.statement.slice(0, 60)}…` : h.statement}</span>
                  <span className={`status-pill status-${STATUS_TONE[h.status]}`}>{h.status}</span>
                </button>
              </li>
            ))}
          </ul>
        </div>

        <div className="data-card">
          <div className="data-card-title">Guidance</div>
          <select value={guidanceKind} onChange={(e) => setGuidanceKind(e.target.value as GuidanceKind)} aria-label="Guidance kind">
            {(Object.keys(GUIDANCE_LABEL) as GuidanceKind[]).map((k) => <option key={k} value={k}>{GUIDANCE_LABEL[k]}</option>)}
          </select>
          <div className="data-row">
            <input style={{ flex: 1 }} placeholder="e.g. clinical text" value={guidanceText}
              onChange={(e) => setGuidanceText(e.target.value)} aria-label="Guidance text"
              onKeyDown={(e) => { if (e.key === "Enter") void addGuidance(); }} />
            <button className="btn btn-sm" onClick={() => void addGuidance()} disabled={!guidanceText.trim()}>Add</button>
          </div>
          <ul className="data-list">
            {guidance.map((g) => (
              <li key={g.guidance_id} className="data-row" style={{ justifyContent: "space-between" }}>
                <span className={g.active ? "" : "data-muted"} style={{ textDecoration: g.active ? "none" : "line-through" }}>
                  <span className="status-pill status-partial">{g.kind}</span> {g.text}
                </span>
                <span className="data-row">
                  <button className="btn btn-sm" onClick={() => void toggleGuidance(g)}>{g.active ? "Pause" : "Resume"}</button>
                  <button className="btn btn-sm" onClick={() => void removeGuidance(g)} aria-label="Delete guidance">✕</button>
                </span>
              </li>
            ))}
          </ul>
        </div>

        <div className="data-card">
          <div className="data-card-title">Checkpoints</div>
          <p className="data-muted" style={{ margin: 0 }}>When should a collaborative coordinator session stop and ask you?</p>
          {policy && Object.entries(policy.policy).map(([key, mode]) => (
            <label key={key} className="data-check" style={{ justifyContent: "space-between" }}>
              {CHECKPOINT_LABEL[key] ?? key}
              <select value={mode} onChange={(e) => void changeCheckpoint(key, e.target.value as CheckpointMode)} aria-label={key}>
                {policy.modes.map((m) => <option key={m} value={m}>{MODE_LABEL[m]}</option>)}
              </select>
            </label>
          ))}
        </div>
      </div>

      <div className="data-column wide">
        {error && <div className="data-error" role="alert">{error}</div>}
        <div className="data-card">
          {selected ? (
            <>
              <div className="data-row" style={{ justifyContent: "space-between" }}>
                <div className="data-card-title">{selected.statement}</div>
                <span className={`status-pill status-${STATUS_TONE[selected.status]}`}>{selected.status}</span>
              </div>
              {selected.rationale && <p className="data-muted" style={{ margin: 0 }}>{selected.rationale}</p>}
              {selected.status_note && <p style={{ margin: 0 }}><strong>Your note:</strong> {selected.status_note}</p>}
              <div className="data-row">
                <label className="data-check">
                  Priority
                  <select value={selected.priority} onChange={(e) => void setHypothesisPriority(Number(e.target.value))}>
                    {[5, 4, 3, 2, 1].map((p) => <option key={p} value={p}>{p}</option>)}
                  </select>
                </label>
                {!!selected.variables.length && <span className="data-muted">Variables: {selected.variables.join(", ")}</span>}
              </div>

              <div className="data-caption">Proposed by the system</div>
              {selected.assessment ? (
                <>
                  <div className="data-row">
                    <span className={`status-pill status-${VERDICT_TONE[selected.assessment.verdict] ?? "partial"}`}>
                      {selected.assessment.verdict.replace(/_/g, " ")}
                    </span>
                    <span className="data-muted">
                      {selected.assessment.method === "model" ? "judged by the model" : "linked by keyword overlap (no model)"} ·
                      {" "}{new Date(selected.assessment.assessed_at * 1000).toLocaleString()}
                    </span>
                  </div>
                  {selected.assessment.warnings.map((w) => <div key={w} className="data-warning">{w}</div>)}
                  <EvidenceList title="Supports" items={selected.assessment.supports} />
                  <EvidenceList title="Challenges" items={selected.assessment.contradicts} />
                  <EvidenceList title="Related" items={selected.assessment.related} />
                </>
              ) : (
                <p className="data-muted" style={{ margin: 0 }}>Not assessed yet. Start a coordinator session to investigate it.</p>
              )}

              <div className="data-caption">Your verdict</div>
              <textarea rows={2} placeholder="Why (optional, kept with the decision)" value={statusNote}
                onChange={(e) => setStatusNote(e.target.value)} aria-label="Status note" />
              <div className="data-row">
                {(["supported", "refuted", "inconclusive", "parked", "open"] as HypothesisStatus[]).map((s) => (
                  <button key={s} className={`btn btn-sm ${selected.status === s ? "btn-primary" : ""}`}
                    onClick={() => void setStatus(s)} disabled={selected.status === s}>
                    {s === "open" ? "Reopen" : s[0].toUpperCase() + s.slice(1)}
                  </button>
                ))}
                <button className="btn btn-sm" onClick={() => void removeHypothesis()}>Delete</button>
              </div>

              {!!selected.investigations.length && (
                <>
                  <div className="data-caption">Investigations</div>
                  <ul className="data-list">
                    {selected.investigations.map((i) => (
                      <li key={`${i.at}-${i.direction}`} className="data-muted">
                        {i.direction === "support" ? "Supporting" : "Challenging"} search · {i.status} ·{" "}
                        {i.claims_added} new claim(s) · <span className="mono">{i.query}</span>
                      </li>
                    ))}
                  </ul>
                </>
              )}
              {!!selected.tests.length && (
                <>
                  <div className="data-caption">Tests</div>
                  <ul className="data-list">
                    {selected.tests.map((t) => (
                      <li key={`${t.at}-${t.dataset_id}`} className="data-muted">
                        {t.operation} on {t.dataset_id} ({t.columns.join(", ")}) · {t.status}
                        {t.analysis_id ? <> · <span className="mono">{t.analysis_id}</span></> : null}
                      </li>
                    ))}
                  </ul>
                </>
              )}
              <div className="data-caption">History</div>
              <ul className="data-list">
                {[...selected.history].reverse().map((h, i) => (
                  <li key={`${h.at}-${i}`} className="data-muted">
                    {new Date(h.at * 1000).toLocaleString()} · {h.actor} · {h.change}
                    {h.fields?.length ? ` (${h.fields.join(", ")})` : ""}
                  </li>
                ))}
              </ul>
            </>
          ) : (
            <p className="data-muted">Add a hypothesis to have the coordinator investigate it with you.</p>
          )}
        </div>

        <div className="data-card">
          <div className="data-card-title">Your information</div>
          <p className="data-muted" style={{ margin: 0 }}>
            Prior results, constraints and facts you know. Answers can use them and label them as yours, separate
            from literature evidence.
          </p>
          <select value={noteKind} onChange={(e) => setNoteKind(e.target.value as NoteKind)} aria-label="Information kind">
            {(Object.keys(NOTE_LABEL) as NoteKind[]).map((k) => <option key={k} value={k}>{NOTE_LABEL[k]}</option>)}
          </select>
          <textarea rows={3} placeholder="e.g. Our pilot on 200 discharge notes saw +4% recall@10 with SPLADE."
            value={noteText} onChange={(e) => setNoteText(e.target.value)} aria-label="Information text" />
          <button className="btn btn-sm" onClick={() => void addNote()} disabled={!noteText.trim()}>Save</button>
          <ul className="data-list">
            {notes.map((n) => (
              <li key={n.node_id} className="data-muted">
                <span className="status-pill status-partial">{NOTE_LABEL[n.kind ?? "note"] ?? n.kind}</span>{" "}
                {n.content.length > 200 ? `${n.content.slice(0, 200)}…` : n.content}
              </li>
            ))}
          </ul>
        </div>
      </div>
    </section>
  );
}
