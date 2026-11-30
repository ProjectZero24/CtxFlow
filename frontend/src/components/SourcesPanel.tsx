import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { api } from "../api";
import { useAppState } from "../store/AppContext";
import { toast } from "./Sidebar";
import type { IngestorInfo, PaperIngestResult, SourceRecord } from "../types";
import "../data.css";

export function SourcesPanel({ onShowClaims, onRead }: { onShowClaims: (sourceId: string) => void; onRead: (sourceId: string) => void }) {
  const { currentProjectId: projectId } = useAppState();
  const [sources, setSources] = useState<SourceRecord[]>([]);
  const [ingestors, setIngestors] = useState<IngestorInfo[]>([]);
  const [doi, setDoi] = useState("");
  const [busy, setBusy] = useState(false);
  const [last, setLast] = useState<PaperIngestResult | null>(null);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    try {
      setSources(await api.sources.list(projectId));
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load sources.");
    }
  }, [projectId]);

  useEffect(() => { void refresh(); setLast(null); }, [refresh]);
  useEffect(() => { api.papers.ingestors().then(setIngestors).catch(() => setIngestors([])); }, []);

  const report = (result: PaperIngestResult) => {
    setLast(result);
    toast(result.status === "duplicate" ? "Already in this project" : result.message, result.status === "duplicate" ? "info" : "good");
  };

  const upload = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = e.currentTarget;
    const data = new FormData(form);
    data.set("project_id", projectId);
    setBusy(true);
    try {
      report(await api.papers.uploadForm(data));
      form.reset();
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Upload failed.");
    } finally {
      setBusy(false);
    }
  };

  const resolveDoi = async () => {
    setBusy(true);
    try {
      const result = await api.papers.resolveDoi(projectId, doi.trim());
      if (result.ingested) report(result.ingested);
      setDoi("");
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "DOI lookup failed.");
    } finally {
      setBusy(false);
    }
  };

  const accept = ingestors.filter((i) => i.available).flatMap((i) => i.extensions).join(",");

  return (
    <section className="data-panel" aria-label="Sources">
      <div className="data-column">
        <form className="data-card" onSubmit={upload}>
          <div className="data-card-title">Upload document</div>
          <input type="file" name="file" accept={accept || undefined} required />
          <input name="title" placeholder="Title (optional)" />
          <button className="btn btn-primary btn-sm" disabled={busy}>{busy ? "Ingesting…" : "Ingest"}</button>
          <div className="data-muted">
            {ingestors.map((i) => (
              <span key={i.parser} className={`status-pill ${i.available ? "status-ok" : "status-unavailable"}`} style={{ marginRight: 4 }}
                title={i.available ? `${i.parser} ${i.version}` : "Not installed"}>
                {i.extensions.join(" ")}
              </span>
            ))}
          </div>
        </form>

        <div className="data-card">
          <div className="data-card-title">Add by DOI (Crossref)</div>
          <input placeholder="10.xxxx/…" value={doi} onChange={(e) => setDoi(e.target.value)} />
          <button className="btn btn-sm" disabled={busy || !doi.trim()} onClick={resolveDoi}>Resolve & ingest</button>
        </div>

        {last && (
          <div className="data-card">
            <div className="data-card-title">Last ingest</div>
            <span className={`status-pill status-${last.status === "ok" ? "ok" : "partial"}`}>{last.status ?? "ok"}</span>
            <div className="data-muted">{last.parser ? `${last.parser} · ` : ""}{last.claim_node_ids.length} claims</div>
            {last.duplicate_of && <div className="data-muted">Duplicate of {last.duplicate_of}</div>}
            {last.warnings?.map((w, i) => <div key={i} className="data-warning">{w}</div>)}
          </div>
        )}
      </div>

      <div className="data-column wide">
        {error && <div className="data-error" role="alert">{error}<button className="btn btn-sm" onClick={() => setError("")}>Dismiss</button></div>}
        <div className="data-card">
          <div className="data-row" style={{ justifyContent: "space-between" }}>
            <div className="data-card-title">Sources ({sources.length})</div>
            <a className="btn btn-sm" href={api.sources.bibtexUrl(projectId)} download="refs.bib">BibTeX</a>
          </div>
          {!sources.length && <p className="data-muted">No sources yet. Upload a document, add a DOI, or load the demo corpus.</p>}
          <div className="data-table-wrap">
            <table className="data-table">
              <thead>
                <tr><th>Title</th><th>Year</th><th>Identifier</th><th>Provider</th><th>Access</th><th>Claims</th><th>Status</th><th></th></tr>
              </thead>
              <tbody>
                {sources.map((s) => (
                  <tr key={s.source_id}>
                    <td title={s.citation_key}>{s.title || s.source_id}</td>
                    <td>{s.year ?? "—"}</td>
                    <td className="mono">{s.doi ? `doi:${s.doi}` : s.arxiv_id ? `arXiv:${s.arxiv_id}` : "—"}</td>
                    <td>{s.provider ?? "—"}</td>
                    <td>{s.access_level ?? "—"}</td>
                    <td>
                      <button className="btn btn-sm" disabled={!s.claim_count} onClick={() => onShowClaims(s.source_id)}>{s.claim_count}</button>
                    </td>
                    <td><span className="status-pill">{s.status}</span></td>
                    <td><button className="btn btn-sm" onClick={() => onRead(s.source_id)} title="Read with claims highlighted">Read</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </section>
  );
}
