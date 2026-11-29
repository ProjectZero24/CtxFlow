import { useState } from "react";
import { AppProvider } from "./store/AppContext";
import { TopBar } from "./components/TopBar";
import { Sidebar } from "./components/Sidebar";
import { ChatPanel } from "./components/ChatPanel";
import { GraphPanel } from "./components/GraphPanel";
import { MemoryPanel } from "./components/MemoryPanel";
import { TracePanel } from "./components/TracePanel";
import { DataPanel } from "./components/DataPanel";
import { ReportsPanel } from "./components/ReportsPanel";
import { OverviewPanel } from "./components/OverviewPanel";
import { SourcesPanel } from "./components/SourcesPanel";
import { EvidencePanel } from "./components/EvidencePanel";
import { ActivityPanel } from "./components/ActivityPanel";
import { ToastContainer } from "./components/Sidebar";
import { useInit } from "./hooks/useInit";

type View = "overview" | "sources" | "evidence" | "graph" | "memory" | "chat" | "data" | "reports" | "activity";

const VIEWS: { id: View; label: string; hint: string }[] = [
  { id: "overview", label: "Overview", hint: "Objective, milestones, health and sharing" },
  { id: "sources", label: "Sources", hint: "Upload documents, resolve DOIs, manage the bibliography" },
  { id: "evidence", label: "Evidence", hint: "Review extracted claims and their provenance" },
  { id: "graph", label: "Graph", hint: "Explore project knowledge" },
  { id: "memory", label: "Memory", hint: "Browse durable memory by tier" },
  { id: "chat", label: "Research chat", hint: "Ask questions and inspect evidence" },
  { id: "data", label: "Data", hint: "Versioned datasets, fixed analyses and charts" },
  { id: "reports", label: "Reports", hint: "Cited, reproducible reports" },
  { id: "activity", label: "Activity", hint: "Decisions, experiments and changes over time" },
];

// Graph, memory and chat stay mounted so their state survives tab switches.
const ALWAYS_MOUNTED: View[] = ["graph", "memory", "chat"];

function Inner() {
  useInit();
  const [activeView, setActiveView] = useState<View>("overview");
  const [sourceFilter, setSourceFilter] = useState("");

  const render = (view: View) => {
    switch (view) {
      case "overview": return <OverviewPanel />;
      case "sources": return <SourcesPanel onShowClaims={(id) => { setSourceFilter(id); setActiveView("evidence"); }} />;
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
    <>
      <TopBar />
      <div className="workspace">
        <Sidebar />
        <main className="main-workspace">
          <nav className="main-tabs" role="tablist" aria-label="Workspace view">
            {VIEWS.map((v) => (
              <button
                key={v.id}
                id={`${v.id}-view-tab`}
                className={`main-tab ${activeView === v.id ? "active" : ""}`}
                role="tab"
                aria-selected={activeView === v.id}
                aria-controls={`${v.id}-view-panel`}
                onClick={() => setActiveView(v.id)}
              >
                {v.label}
              </button>
            ))}
            <span className="main-tab-hint">{VIEWS.find((v) => v.id === activeView)?.hint}</span>
          </nav>
          <div className="main-view-stack">
            {VIEWS.map((v) => (
              <div
                key={v.id}
                id={`${v.id}-view-panel`}
                className="main-view-slot"
                role="tabpanel"
                aria-labelledby={`${v.id}-view-tab`}
                hidden={activeView !== v.id}
              >
                {(ALWAYS_MOUNTED.includes(v.id) || activeView === v.id) && render(v.id)}
              </div>
            ))}
          </div>
        </main>
        <TracePanel />
      </div>
      <ToastContainer />
    </>
  );
}

export default function App() {
  return (
    <AppProvider>
      <Inner />
    </AppProvider>
  );
}
