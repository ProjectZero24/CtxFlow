import React, { useState } from "react";
import { BookOpen, ChevronRight } from "lucide-react";
import { useAppState, useDispatch } from "../store/AppContext";
import { api } from "../api";

interface Toast { id: number; message: string; kind: "good" | "bad" | "info" }

let toastId = 0;
const listeners: Array<(t: Toast) => void> = [];
export const toast = (message: string, kind: Toast["kind"] = "info") => {
  const t = { id: ++toastId, message, kind };
  listeners.forEach((fn) => fn(t));
};

export function ToastContainer() {
  const [toasts, setToasts] = useState<Toast[]>([]);
  React.useEffect(() => {
    const fn = (t: Toast) => {
      setToasts((prev) => [...prev, t]);
      setTimeout(() => setToasts((prev) => prev.filter((x) => x.id !== t.id)), 3500);
    };
    listeners.push(fn);
    return () => { const i = listeners.indexOf(fn); if (i > -1) listeners.splice(i, 1); };
  }, []);
  return (
    <div className="toast-container" role="status" aria-live="polite">
      {toasts.map((t) => (
        <div key={t.id} className={`toast-item toast-${t.kind}`}>{t.message}</div>
      ))}
    </div>
  );
}

export type MaterialKind = "paper" | "document" | "note";

export function AddMaterial({ focus, onDone }: { focus?: MaterialKind; onDone?: () => void }) {
  const state = useAppState();
  const dispatch = useDispatch();
  const [loading, setLoading] = useState(false);
  const refreshHealth = () => {
    api.health().then((h) => dispatch({ type: "SET_HEALTH", payload: h })).catch(() => {});
    onDone?.();
  };

  const seedDemo = async () => {
    setLoading(true);
    try {
      const r = await api.demo.seed(state.currentProjectId);
      toast(`Demo: ${r.papers_ingested} papers, ${r.claims_ingested} claims loaded`, "good");
      refreshHealth();
    } catch (e: unknown) {
      toast(e instanceof Error ? e.message : "Failed", "bad");
    } finally { setLoading(false); }
  };

  return (
    <div className="library-panel">
      <div className="quick-actions">
        <button className="action-card" onClick={seedDemo} disabled={loading}>
          <BookOpen aria-hidden />
          <div>
            <div className="action-title">{loading ? "Loading…" : "Load demo corpus"}</div>
            <div className="action-sub">Sample papers and claims for trying the workflow</div>
          </div>
        </button>
      </div>

      <div className="library-section-head"><span className="section-label">Paper</span></div>
      <PaperForm projectId={state.currentProjectId} defaultOpen={focus === "paper"} onSuccess={refreshHealth} />

      <div className="library-section-head"><span className="section-label">Document</span></div>
      <PdfUploadForm projectId={state.currentProjectId} defaultOpen={focus === "document"} onSuccess={refreshHealth} />

      <div className="library-section-head"><span className="section-label">Note</span></div>
      <NoteForm projectId={state.currentProjectId} defaultOpen={focus === "note"} onSuccess={() => onDone?.()} />
    </div>
  );
}

function Trigger({ open, onClick, children }: { open: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button className="collapsible-trigger" type="button" onClick={onClick} aria-expanded={open}>
      <ChevronRight aria-hidden />
      {children}
    </button>
  );
}

function PaperForm({ projectId, defaultOpen, onSuccess }: { projectId: string; defaultOpen: boolean; onSuccess: () => void }) {
  const [open, setOpen] = useState(defaultOpen);
  const [title, setTitle] = useState("");
  const [abstract, setAbstract] = useState("");
  const [authors, setAuthors] = useState("");
  const [loading, setLoading] = useState(false);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setLoading(true);
    try {
      const r = await api.papers.ingest({
        project_id: projectId, title, abstract,
        authors: authors.split(",").map((a) => a.trim()).filter(Boolean),
      });
      toast(`Ingested: ${r.claim_node_ids.length} claims`, "good");
      setTitle(""); setAbstract(""); setAuthors(""); setOpen(false);
      onSuccess();
    } catch (e: unknown) {
      toast(e instanceof Error ? e.message : "Failed", "bad");
    } finally { setLoading(false); }
  };

  return (
    <div className="collapsible">
      <Trigger open={open} onClick={() => setOpen(!open)}>Add manually</Trigger>
      {open && (
        <form className="ingest-form" onSubmit={submit}>
          <input placeholder="Title *" aria-label="Title" value={title} onChange={(e) => setTitle(e.target.value)} required />
          <input placeholder="Authors (comma separated)" aria-label="Authors" value={authors} onChange={(e) => setAuthors(e.target.value)} />
          <textarea placeholder="Abstract or key findings *" aria-label="Abstract" value={abstract} onChange={(e) => setAbstract(e.target.value)} rows={3} required />
          <button type="submit" className="btn btn-primary btn-sm" disabled={loading}>{loading ? "Ingesting…" : "Ingest paper"}</button>
        </form>
      )}
    </div>
  );
}

function PdfUploadForm({ projectId, defaultOpen, onSuccess }: { projectId: string; defaultOpen: boolean; onSuccess: () => void }) {
  const [open, setOpen] = useState(defaultOpen);
  const [title, setTitle] = useState("");
  const [loading, setLoading] = useState(false);

  const submit = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = e.currentTarget;
    setLoading(true);
    try {
      const data = new FormData(form);
      const result = await api.papers.uploadForm(data);
      toast(
        result.status === "duplicate"
          ? "Document already ingested in this project"
          : `Ingested ${result.parser ?? "document"}: ${result.claim_node_ids.length} claims`,
        result.status === "duplicate" ? "info" : "good"
      );
      form.reset();
      setTitle("");
      setOpen(false);
      onSuccess();
    } catch (e: unknown) {
      toast(e instanceof Error ? e.message : "PDF upload failed", "bad");
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="collapsible">
      <Trigger open={open} onClick={() => setOpen(!open)}>Choose document to upload</Trigger>
      {open && (
        <form className="ingest-form" onSubmit={submit}>
          <input type="hidden" name="project_id" value={projectId} />
          <label className="field-label" htmlFor="paper-pdf-file">PDF, Markdown, HTML, text or DOCX *</label>
          <input
            id="paper-pdf-file"
            name="file"
            type="file"
            accept=".pdf,.md,.markdown,.html,.htm,.txt,.docx"
            required
          />
          <label className="field-label" htmlFor="paper-pdf-title">Title (optional)</label>
          <input
            id="paper-pdf-title"
            name="title"
            placeholder="Use the document title if blank"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
          />
          <button type="submit" className="btn btn-primary btn-sm" disabled={loading}>
            {loading ? "Uploading…" : "Upload"}
          </button>
        </form>
      )}
    </div>
  );
}

function NoteForm({ projectId, defaultOpen, onSuccess }: { projectId: string; defaultOpen: boolean; onSuccess: () => void }) {
  const [open, setOpen] = useState(defaultOpen);
  const [title, setTitle] = useState("");
  const [content, setContent] = useState("");
  const [loading, setLoading] = useState(false);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setLoading(true);
    try {
      await api.notes.create({ project_id: projectId, title, content });
      toast("Note saved", "good");
      setTitle(""); setContent(""); setOpen(false);
      onSuccess();
    } catch (e: unknown) {
      toast(e instanceof Error ? e.message : "Failed", "bad");
    } finally { setLoading(false); }
  };

  return (
    <div className="collapsible">
      <Trigger open={open} onClick={() => setOpen(!open)}>Add note</Trigger>
      {open && (
        <form className="ingest-form" onSubmit={submit}>
          <input placeholder="Note title" aria-label="Note title" value={title} onChange={(e) => setTitle(e.target.value)} />
          <textarea placeholder="Observation, hypothesis… *" aria-label="Note" value={content} onChange={(e) => setContent(e.target.value)} rows={3} required />
          <button type="submit" className="btn btn-primary btn-sm" disabled={loading}>{loading ? "Saving…" : "Save note"}</button>
        </form>
      )}
    </div>
  );
}

export function RunHistory({ onOpen }: { onOpen: () => void }) {
  const state = useAppState();
  const dispatch = useDispatch();

  if (!state.runs.length) {
    return <p className="history-empty">No runs yet.</p>;
  }

  const showRun = (run: typeof state.runs[0]) => {
    // Replay the run in the chat
    dispatch({
      type: "ADD_MESSAGE",
      payload: { id: `user-replay-${run.run_id}`, role: "user", content: run.query, timestamp: run.started_at },
    });
    dispatch({
      type: "ADD_MESSAGE",
      payload: {
        id: `assistant-replay-${run.run_id}`,
        role: "assistant",
        content: run.answer,
        cited_nodes: run.cited_nodes,
        alerts: run.alerts,
        verdict: run.verdict,
        context_usage: run.context_usage,
        timestamp: run.ended_at ?? run.started_at,
      },
    });
    onOpen();
  };

  return (
    <ul className="run-list">
      {state.runs.slice(0, 12).map((run) => (
        <li key={run.run_id}>
          <button className="run-item" onClick={() => showRun(run)} title={run.query}>
            <div className="run-query">{run.query}</div>
            <div className="run-meta">
              {run.verdict && (
                <span className={`verdict-pill verdict-${run.verdict}`}>
                  {run.verdict.replace(/_/g, " ").toLowerCase()}
                </span>
              )}
              <span className="run-status">{run.status}</span>
            </div>
          </button>
        </li>
      ))}
    </ul>
  );
}
