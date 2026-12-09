import { useCallback, useEffect, useState } from "react";
import { isView } from "./views";
import type { View } from "./views";

interface TabState {
  open: View[];
  active: View;
}

const PINNED: View = "overview";
const key = (projectId: string) => `researchos.tabs.${projectId}`;

function load(projectId: string): TabState {
  try {
    const saved = JSON.parse(localStorage.getItem(key(projectId)) ?? "null");
    const open = Array.isArray(saved?.open) ? saved.open.filter(isView) : [];
    if (!open.includes(PINNED)) open.unshift(PINNED);
    const active = isView(saved?.active) && open.includes(saved.active) ? saved.active : PINNED;
    return { open, active };
  } catch {
    return { open: [PINNED], active: PINNED };
  }
}

export function useWorkspaceTabs(projectId: string) {
  const [state, setState] = useState(() => ({ projectId, tabs: load(projectId) }));
  // Swap in the saved tabs during render so a project switch never shows stale tabs.
  const current = state.projectId === projectId ? state : { projectId, tabs: load(projectId) };
  if (current !== state) setState(current);

  useEffect(() => {
    localStorage.setItem(key(state.projectId), JSON.stringify(state.tabs));
  }, [state]);

  const openTab = useCallback((view: View) => {
    setState((s) => ({
      ...s,
      tabs: { open: s.tabs.open.includes(view) ? s.tabs.open : [...s.tabs.open, view], active: view },
    }));
  }, []);

  const closeTab = useCallback((view: View) => {
    if (view === PINNED) return;
    setState((s) => {
      const index = s.tabs.open.indexOf(view);
      const open = s.tabs.open.filter((v) => v !== view);
      const active = s.tabs.active === view ? open[Math.max(0, index - 1)] : s.tabs.active;
      return { ...s, tabs: { open, active } };
    });
  }, []);

  return { open: current.tabs.open, active: current.tabs.active, openTab, closeTab, pinned: PINNED };
}
