import { useCallback, useEffect, useState } from "react";
import { Group, Panel, Separator, useDefaultLayout, usePanelRef } from "react-resizable-panels";
import type { PanelImperativeHandle } from "react-resizable-panels";
import type { RefObject } from "react";
import { X } from "lucide-react";
import { useAppState } from "../store/AppContext";
import { TopBar, NewProjectDialog } from "../components/TopBar";
import { AddMaterial, ToastContainer } from "../components/Sidebar";
import type { MaterialKind } from "../components/Sidebar";
import { ChatPanel } from "../components/ChatPanel";
import { GraphPanel } from "../components/GraphPanel";
import { MemoryPanel } from "../components/MemoryPanel";
import { DataPanel } from "../components/DataPanel";
import { ReportsPanel } from "../components/ReportsPanel";
import { OverviewPanel } from "../components/OverviewPanel";
import { SourcesPanel } from "../components/SourcesPanel";
import { EvidencePanel } from "../components/EvidencePanel";
import { ReaderPanel } from "../components/ReaderPanel";
import { GapsPanel } from "../components/GapsPanel";
import { ActivityPanel } from "../components/ActivityPanel";
import { CoordinatorPanel } from "../components/CoordinatorPanel";
import { HypothesesPanel } from "../components/HypothesesPanel";
import { ProjectExplorer } from "./ProjectExplorer";
import { InspectorPanel } from "./InspectorPanel";
import { CommandPalette } from "./CommandPalette";
import { Modal } from "./Modal";
import { useWorkspaceTabs } from "./useWorkspaceTabs";
import { VIEWS, VIEW_BY_ID, isView } from "./views";
import type { View } from "./views";

// Graph, memory and chat stay mounted so their state survives tab switches.
const ALWAYS_MOUNTED: View[] = ["graph", "memory", "chat"];

function togglePanel(ref: RefObject<PanelImperativeHandle | null>) {
  const panel = ref.current;
  if (!panel) return;
  if (panel.isCollapsed()) panel.expand();
  else panel.collapse();
}

export function AppShell() {
  const state = useAppState();
  const tabs = useWorkspaceTabs(state.currentProjectId);
  const { openTab } = tabs;
  const [sourceFilter, setSourceFilter] = useState("");
  const [reader, setReader] = useState({ sourceId: "", claimId: "" });
  const openReader = useCallback((sourceId: string, claimId = "") => {
    setReader({ sourceId, claimId });
    openTab("reader");
  }, [openTab]);
  useEffect(() => { setReader({ sourceId: "", claimId: "" }); }, [state.currentProjectId]);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [newProjectOpen, setNewProjectOpen] = useState(false);
  const [addMaterial, setAddMaterial] = useState<MaterialKind | "any" | null>(null);
  const explorerRef = usePanelRef();
  const inspectorRef = usePanelRef();
  const layout = useDefaultLayout({ id: "researchos-shell", storage: localStorage });

  const toggleExplorer = useCallback(() => togglePanel(explorerRef), [explorerRef]);
  const toggleInspector = useCallback(() => togglePanel(inspectorRef), [inspectorRef]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteOpen((open) => !open);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => {
    if (state.selection && inspectorRef.current?.isCollapsed()) inspectorRef.current.expand();
  }, [state.selection, inspectorRef]);

  const render = (view: View) => {
    switch (view) {
      case "overview": return <OverviewPanel />;
      case "coordinator": return <CoordinatorPanel onNavigate={(v) => { if (isView(v)) openTab(v); }} />;
      case "hypotheses": return <HypothesesPanel />;
      case "sources": return <SourcesPanel onShowClaims={(id) => { setSourceFilter(id); openTab("evidence"); }} onRead={(id) => openReader(id)} />;
      case "reader": return <ReaderPanel sourceId={reader.sourceId} focusClaimId={reader.claimId} onSelectSource={(id) => openReader(id)} />;
      case "gaps": return <GapsPanel onOpenSource={openReader} />;
      case "evidence": return <EvidencePanel sourceFilter={sourceFilter} onClearSource={() => setSourceFilter("")} />;
      case "graph": return <GraphPanel />;
      case "memory": return <MemoryPanel />;
      case "chat": return <ChatPanel />;
      case "data": return <DataPanel />;
      case "reports": return <ReportsPanel />;
      case "activity": return <ActivityPanel />;
    }
  };

  return (
    <div className="app-shell">
      <TopBar
        onSearch={() => setPaletteOpen(true)}
        onNewProject={() => setNewProjectOpen(true)}
        onToggleExplorer={toggleExplorer}
        onToggleInspector={toggleInspector}
      />
      <Group
        id="researchos-shell"
        orientation="horizontal"
        className="shell-body"
        defaultLayout={layout.defaultLayout}
        onLayoutChanged={layout.onLayoutChanged}
      >
        <Panel id="explorer" panelRef={explorerRef} defaultSize="220px" minSize="170px" maxSize="360px" collapsible collapsedSize={0}>
          <ProjectExplorer active={tabs.active} onOpen={openTab} onAdd={() => setAddMaterial("any")} />
        </Panel>
        <Separator className="resize-handle" />
        <Panel id="workspace" minSize="30%">
          <main className="shell-panel workspace-main">
            <div className="workspace-tabs" role="tablist" aria-label="Open views">
              {tabs.open.map((id) => {
                const view = VIEW_BY_ID[id];
                const Icon = view.icon;
                const active = tabs.active === id;
                const pinned = id === tabs.pinned;
                return (
                  <div key={id} className={`workspace-tab ${active ? "active" : ""} ${pinned ? "pinned" : ""}`}>
                    <button
                      id={`${id}-view-tab`}
                      className="workspace-tab-label"
                      role="tab"
                      aria-selected={active}
                      aria-controls={`${id}-view-panel`}
                      title={view.hint}
                      onClick={() => openTab(id)}
                      onAuxClick={(e) => { if (e.button === 1) tabs.closeTab(id); }}
                    >
                      <Icon aria-hidden />
                      {view.label}
                    </button>
                    {!pinned && (
                      <button className="workspace-tab-close" onClick={() => tabs.closeTab(id)} aria-label={`Close ${view.label}`}>
                        <X aria-hidden />
                      </button>
                    )}
                  </div>
                );
              })}
            </div>
            <div className="main-view-stack">
              {VIEWS.map((v) => (
                <div
                  key={v.id}
                  id={`${v.id}-view-panel`}
                  className="main-view-slot"
                  role="tabpanel"
                  aria-labelledby={tabs.open.includes(v.id) ? `${v.id}-view-tab` : undefined}
                  hidden={tabs.active !== v.id}
                >
                  {(ALWAYS_MOUNTED.includes(v.id) || tabs.active === v.id) && render(v.id)}
                </div>
              ))}
            </div>
          </main>
        </Panel>
        <Separator className="resize-handle" />
        <Panel id="inspector" panelRef={inspectorRef} defaultSize="320px" minSize="240px" maxSize="560px" collapsible collapsedSize={0}>
          <InspectorPanel />
        </Panel>
      </Group>

      <CommandPalette
        open={paletteOpen}
        onOpenChange={setPaletteOpen}
        onOpenView={openTab}
        onNewProject={() => setNewProjectOpen(true)}
        onAddMaterial={setAddMaterial}
        onToggleExplorer={toggleExplorer}
        onToggleInspector={toggleInspector}
      />
      {newProjectOpen && <NewProjectDialog onClose={() => setNewProjectOpen(false)} />}
      {addMaterial && (
        <Modal title="Add to project" wide onClose={() => setAddMaterial(null)}>
          <AddMaterial focus={addMaterial === "any" ? undefined : addMaterial} />
        </Modal>
      )}
      <ToastContainer />
    </div>
  );
}
