import { Plus } from "lucide-react";
import { useAppState } from "../store/AppContext";
import { RunHistory } from "../components/Sidebar";
import { VIEW_BY_ID, VIEW_GROUPS } from "./views";
import type { View } from "./views";

interface ExplorerProps {
  active: View;
  onOpen: (view: View) => void;
  onAdd: () => void;
}

export function ProjectExplorer({ active, onOpen, onAdd }: ExplorerProps) {
  const state = useAppState();
  const project = state.projects.find((p) => p.project_id === state.currentProjectId);

  return (
    <nav className="shell-panel explorer" aria-label="Project explorer">
      <div className="explorer-head">
        <span className="explorer-title" title={state.currentProjectId}>{project?.name || state.currentProjectId}</span>
        <button className="btn-icon" onClick={onAdd} aria-label="Add papers, documents or notes" title="Add material">
          <Plus aria-hidden />
        </button>
      </div>
      <div className="explorer-body">
        {VIEW_GROUPS.map((group) => (
          <div key={group.label} className="explorer-group">
            <div className="explorer-group-label">{group.label}</div>
            {group.views.map((id) => {
              const view = VIEW_BY_ID[id];
              const Icon = view.icon;
              return (
                <button
                  key={id}
                  className={`explorer-item ${active === id ? "active" : ""}`}
                  onClick={() => onOpen(id)}
                  title={view.hint}
                  aria-current={active === id ? "page" : undefined}
                >
                  <Icon aria-hidden />
                  <span>{view.label}</span>
                </button>
              );
            })}
          </div>
        ))}
        <div className="explorer-group">
          <div className="explorer-group-label">Recent runs</div>
          <RunHistory onOpen={() => onOpen("chat")} />
        </div>
      </div>
    </nav>
  );
}
