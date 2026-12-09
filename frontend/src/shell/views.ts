import type { LucideIcon } from "lucide-react";
import {
  Archive,
  BookOpen,
  FileText,
  History,
  LayoutDashboard,
  Library,
  Lightbulb,
  ListChecks,
  MessageSquare,
  Network,
  Table,
  Telescope,
  Workflow,
} from "lucide-react";

export type View =
  | "overview" | "coordinator" | "hypotheses" | "sources" | "reader" | "gaps" | "evidence" | "graph"
  | "memory" | "chat" | "data" | "reports" | "activity";

export interface ViewDef {
  id: View;
  label: string;
  hint: string;
  icon: LucideIcon;
}

export const VIEWS: ViewDef[] = [
  { id: "overview", label: "Overview", hint: "Objective, milestones, health and sharing", icon: LayoutDashboard },
  { id: "coordinator", label: "Coordinator", hint: "Plan and run the next research steps with you", icon: Workflow },
  { id: "hypotheses", label: "Hypotheses", hint: "Your hypotheses, guidance, information and checkpoints", icon: Lightbulb },
  { id: "activity", label: "Activity", hint: "Decisions, experiments and changes over time", icon: History },
  { id: "sources", label: "Sources", hint: "Documents, DOIs and the bibliography", icon: Library },
  { id: "reader", label: "Reader", hint: "Read a paper with its claims highlighted and gaps marked", icon: BookOpen },
  { id: "gaps", label: "Gaps", hint: "Research gaps: conflicts, stated limitations, uncovered questions", icon: Telescope },
  { id: "evidence", label: "Evidence", hint: "Review extracted claims and their provenance", icon: ListChecks },
  { id: "graph", label: "Graph", hint: "Explore project knowledge", icon: Network },
  { id: "memory", label: "Memory", hint: "Durable memory by tier", icon: Archive },
  { id: "data", label: "Data", hint: "Versioned datasets, analyses and charts", icon: Table },
  { id: "reports", label: "Reports", hint: "Cited, reproducible reports", icon: FileText },
  { id: "chat", label: "Ask", hint: "Ask questions grounded in project evidence", icon: MessageSquare },
];

export const VIEW_BY_ID = Object.fromEntries(VIEWS.map((v) => [v.id, v])) as Record<View, ViewDef>;

export const VIEW_GROUPS: { label: string; views: View[] }[] = [
  { label: "Project", views: ["overview", "coordinator", "hypotheses", "activity"] },
  { label: "Literature", views: ["sources", "reader", "gaps"] },
  { label: "Knowledge", views: ["evidence", "graph", "memory"] },
  { label: "Data", views: ["data"] },
  { label: "Documents", views: ["reports"] },
  { label: "Ask", views: ["chat"] },
];

export function isView(value: string): value is View {
  return value in VIEW_BY_ID;
}
