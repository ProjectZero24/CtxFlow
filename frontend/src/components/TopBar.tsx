import React, { useEffect, useState } from "react";
import { Moon, PanelLeft, PanelRight, Plus, Search, Sun } from "lucide-react";
import { useAppState, useDispatch } from "../store/AppContext";
import { api } from "../api";
import { Modal } from "../shell/Modal";
import { currentTheme, toggleTheme } from "../shell/theme";
import type { Theme } from "../shell/theme";

interface TopBarProps {
  onSearch: () => void;
  onNewProject: () => void;
  onToggleExplorer: () => void;
  onToggleInspector: () => void;
}

export function TopBar({ onSearch, onNewProject, onToggleExplorer, onToggleInspector }: TopBarProps) {
  const state = useAppState();
  const dispatch = useDispatch();
  const h = state.health;
  const online = h?.status === "ok";
  const theme = useTheme();
  const isMac = navigator.platform.toLowerCase().includes("mac");

  return (
    <header className="topbar">
      <button className="btn-icon" onClick={onToggleExplorer} aria-label="Toggle project explorer" title="Toggle explorer">
        <PanelLeft aria-hidden />
      </button>
      <span className="brand">ResearchOS</span>
      <span className="topbar-sep" aria-hidden />

      <div className="project-selector">
        <label className="sr-only" htmlFor="project-select">Project</label>
        <select
          id="project-select"
          value={state.currentProjectId}
          onChange={(e) => dispatch({ type: "SET_PROJECT", payload: e.target.value })}
        >
          {state.projects.map((p) => (
            <option key={p.project_id} value={p.project_id}>{p.name || p.project_id}</option>
          ))}
          {state.projects.length === 0 && <option value="default">default</option>}
        </select>
        <button className="btn-icon" onClick={onNewProject} title="New project" aria-label="Create new project">
          <Plus aria-hidden />
        </button>
      </div>

      <button className="search-trigger" onClick={onSearch} aria-label="Open command palette">
        <Search aria-hidden />
        <span>Search or run a command</span>
        <kbd>{isMac ? "⌘K" : "Ctrl K"}</kbd>
      </button>

      <div className="topbar-right">
        {state.busy && (
          <span className="task-indicator" role="status">
            <span className="spinner" aria-hidden />
            Research running · {(state.elapsedMs / 1000).toFixed(0)}s
          </span>
        )}
        <span className="graph-stats">
          <span><strong>{state.graphStats?.total_nodes ?? h?.graph_nodes ?? 0}</strong> nodes</span>
          <span><strong>{state.graphStats?.total_edges ?? h?.graph_edges ?? 0}</strong> edges</span>
        </span>
        {h?.model_enabled && (
          <span className="model-badge" title={`${h.model_provider ?? ""} · ${h.model_id ?? ""}`}>
            {h.model_id ?? h.model_provider}
          </span>
        )}
        <span className="conn-status" title={online ? `Server v${h!.version}` : "Server unreachable"}>
          <span className={`status-dot ${online ? "ok" : "bad"}`} />
          {online ? "Local" : "Offline"}
        </span>
        <button
          className="btn-icon"
          onClick={toggleTheme}
          aria-label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
          title="Toggle theme"
        >
          {theme === "dark" ? <Sun aria-hidden /> : <Moon aria-hidden />}
        </button>
        <button className="btn-icon" onClick={onToggleInspector} aria-label="Toggle inspector" title="Toggle inspector">
          <PanelRight aria-hidden />
        </button>
      </div>
    </header>
  );
}

function useTheme(): Theme {
  const [theme, setTheme] = useState<Theme>(currentTheme);
  useEffect(() => {
    const onTheme = () => setTheme(currentTheme());
    window.addEventListener("researchos:theme", onTheme);
    return () => window.removeEventListener("researchos:theme", onTheme);
  }, []);
  return theme;
}

export function NewProjectDialog({ onClose }: { onClose: () => void }) {
  const dispatch = useDispatch();
  const [id, setId] = useState("");
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    setLoading(true);
    try {
      const p = await api.projects.create({ project_id: id.trim(), name: name.trim() });
      dispatch({ type: "ADD_PROJECT", payload: p });
      dispatch({ type: "SET_PROJECT", payload: p.project_id });
      onClose();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed");
    } finally {
      setLoading(false);
    }
  };

  return (
    <Modal title="New project" onClose={onClose}>
      <form className="dialog-form" onSubmit={submit}>
        <label className="field-label" htmlFor="new-project-id">Project ID <span className="required">*</span></label>
        <input id="new-project-id" value={id} onChange={(e) => setId(e.target.value)} placeholder="e.g. graphrag-study" required pattern="[A-Za-z0-9._-]{1,64}" autoFocus />
        <label className="field-label" htmlFor="new-project-name">Display name</label>
        <input id="new-project-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="GraphRAG Research" />
        {error && <p className="error-text">{error}</p>}
        <div className="dialog-actions">
          <button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary" disabled={loading}>{loading ? "Creating…" : "Create"}</button>
        </div>
      </form>
    </Modal>
  );
}
