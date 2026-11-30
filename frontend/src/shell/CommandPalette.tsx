import { useState } from "react";
import { Command } from "cmdk";
import { FilePlus, FileUp, FolderOpen, FolderPlus, MessageSquare, Moon, NotebookPen, PanelLeft, PanelRight } from "lucide-react";
import { useAppState, useDispatch } from "../store/AppContext";
import { useWorkflow } from "../hooks/useWorkflow";
import { toggleTheme } from "./theme";
import { VIEWS } from "./views";
import type { View } from "./views";
import type { MaterialKind } from "../components/Sidebar";

interface PaletteProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onOpenView: (view: View) => void;
  onNewProject: () => void;
  onAddMaterial: (kind: MaterialKind) => void;
  onToggleExplorer: () => void;
  onToggleInspector: () => void;
}

export function CommandPalette(props: PaletteProps) {
  const { open, onOpenChange } = props;
  const state = useAppState();
  const dispatch = useDispatch();
  const { run, busy } = useWorkflow();
  const [search, setSearch] = useState("");

  const act = (fn: () => void) => () => {
    onOpenChange(false);
    setSearch("");
    fn();
  };

  const question = search.trim();

  return (
    <Command.Dialog
      open={open}
      onOpenChange={(next) => { onOpenChange(next); if (!next) setSearch(""); }}
      label="Command palette"
      overlayClassName="cmdk-overlay"
      contentClassName="cmdk-content"
    >
      <Command.Input value={search} onValueChange={setSearch} placeholder="Type a command, view or question…" />
      <Command.List>
        <Command.Empty>No matching commands.</Command.Empty>

        {question.length > 3 && (
          <Command.Group heading="Ask">
            <Command.Item
              value={`ask ${question}`}
              forceMount
              disabled={busy}
              onSelect={act(() => { props.onOpenView("chat"); run(question); })}
            >
              <MessageSquare aria-hidden />
              <span>Ask: {question}</span>
              <span className="cmdk-hint">{busy ? "research running" : "runs research"}</span>
            </Command.Item>
          </Command.Group>
        )}

        <Command.Group heading="Views">
          {VIEWS.map((v) => {
            const Icon = v.icon;
            return (
              <Command.Item key={v.id} value={`open ${v.label}`} keywords={[v.id, v.hint]} onSelect={act(() => props.onOpenView(v.id))}>
                <Icon aria-hidden />
                <span>{v.label}</span>
                <span className="cmdk-hint">{v.hint}</span>
              </Command.Item>
            );
          })}
        </Command.Group>

        <Command.Group heading="Add">
          <Command.Item value="add paper" keywords={["ingest", "abstract"]} onSelect={act(() => props.onAddMaterial("paper"))}>
            <FilePlus aria-hidden /><span>Add paper</span>
          </Command.Item>
          <Command.Item value="upload document" keywords={["pdf", "docx", "markdown"]} onSelect={act(() => props.onAddMaterial("document"))}>
            <FileUp aria-hidden /><span>Upload document</span>
          </Command.Item>
          <Command.Item value="add note" keywords={["observation", "hypothesis"]} onSelect={act(() => props.onAddMaterial("note"))}>
            <NotebookPen aria-hidden /><span>Add note</span>
          </Command.Item>
        </Command.Group>

        <Command.Group heading="Projects">
          <Command.Item value="new project" onSelect={act(props.onNewProject)}>
            <FolderPlus aria-hidden /><span>New project</span>
          </Command.Item>
          {state.projects
            .filter((p) => p.project_id !== state.currentProjectId)
            .map((p) => (
              <Command.Item
                key={p.project_id}
                value={`switch project ${p.project_id} ${p.name}`}
                onSelect={act(() => dispatch({ type: "SET_PROJECT", payload: p.project_id }))}
              >
                <FolderOpen aria-hidden /><span>Switch to {p.name || p.project_id}</span>
              </Command.Item>
            ))}
        </Command.Group>

        <Command.Group heading="Layout">
          <Command.Item value="toggle explorer" onSelect={act(props.onToggleExplorer)}>
            <PanelLeft aria-hidden /><span>Toggle explorer</span>
          </Command.Item>
          <Command.Item value="toggle inspector" onSelect={act(props.onToggleInspector)}>
            <PanelRight aria-hidden /><span>Toggle inspector</span>
          </Command.Item>
          <Command.Item value="toggle theme" keywords={["dark", "light"]} onSelect={act(toggleTheme)}>
            <Moon aria-hidden /><span>Toggle light / dark theme</span>
          </Command.Item>
        </Command.Group>
      </Command.List>
    </Command.Dialog>
  );
}
