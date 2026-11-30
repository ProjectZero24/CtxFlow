import { useCallback } from "react";
import { useApp } from "../store/AppContext";
import type {
  ChatMessage,
  ResearchPlan,
  RouteInfo,
  TaskProgress,
  WorkflowEvent,
} from "../types";
import { WORKFLOW_STAGES } from "../types";
import { api } from "../api";
import { getConversationSessionId } from "../session";

let msgCounter = 0;
const uid = () => `msg-${Date.now()}-${++msgCounter}`;

// One turn streams at a time; Stop and the queue work from any component.
interface ActiveTurn {
  source: EventSource;
  finish: (data: Record<string, unknown> | null, stopped?: boolean) => void;
}
let activeTurn: ActiveTurn | null = null;
let elapsedTimer: ReturnType<typeof setInterval> | null = null;

const ACTIVITY_STATUSES = new Set([
  "started", "completed", "degraded", "skipped", "failed", "blocked", "cancelled",
]);

const safeJson = (s: string): Record<string, unknown> => {
  try { return JSON.parse(s) as Record<string, unknown>; } catch { return {}; }
};

export function useWorkflow() {
  const { state, dispatch } = useApp();

  const stopTimer = useCallback(() => {
    if (elapsedTimer) {
      clearInterval(elapsedTimer);
      elapsedTimer = null;
    }
  }, []);

  const startTimer = useCallback(() => {
    stopTimer();
    const started = Date.now();
    dispatch({ type: "SET_ELAPSED", payload: 0 });
    elapsedTimer = setInterval(() => {
      dispatch({ type: "SET_ELAPSED", payload: Date.now() - started });
    }, 200);
  }, [dispatch, stopTimer]);

  const run = useCallback(
    (query: string) => {
      if (state.busy || activeTurn) {
        dispatch({ type: "ENQUEUE", payload: query });
        return;
      }
      const projectId = state.currentProjectId;
      const sessionId = getConversationSessionId(projectId);

      dispatch({
        type: "ADD_MESSAGE",
        payload: { id: uid(), role: "user", content: query, timestamp: Date.now() },
      });
      const assistantId = uid();
      dispatch({
        type: "ADD_MESSAGE",
        payload: {
          id: assistantId,
          role: "assistant",
          content: "",
          streaming: true,
          activity: [],
          timestamp: Date.now(),
        },
      });
      dispatch({ type: "SET_BUSY", payload: true });
      dispatch({ type: "RESET_STAGES" });
      startTimer();

      // No token budget: the server sizes the prompt to the model's context window.
      const params = new URLSearchParams({ query, project_id: projectId, session_id: sessionId });
      const source = new EventSource(`/api/stream?${params}`);
      let streamed = "";
      let thinking = "";
      let finished = false;
      const activeStages = new Set<string>();

      const finish = (data: Record<string, unknown> | null, stopped = false) => {
        if (finished) return;
        finished = true;
        source.close();
        if (activeTurn?.source === source) activeTurn = null;
        stopTimer();

        const finalTasks = data?.tasks as TaskProgress[] | undefined;
        if (Array.isArray(finalTasks) && finalTasks.length) {
          dispatch({
            type: "SET_TASKS",
            payload: finalTasks.map((t) => ({
              ...t,
              providers: (t as unknown as { provider_results?: TaskProgress["providers"] }).provider_results ?? t.providers ?? [],
            })),
          });
        } else {
          dispatch({ type: "CLOSE_TASKS" });
        }
        for (const stage of activeStages) {
          dispatch({ type: "SET_STAGE", stage, status: data ? "done" : "failed" });
        }

        const rawFollowUps = (data?.structured as { follow_ups?: unknown } | undefined)?.follow_ups;
        const followUps: string[] = Array.isArray(rawFollowUps)
          ? rawFollowUps.filter((f): f is string => typeof f === "string")
          : [];
        const fallback = stopped
          ? "_Stopped before the answer was written._"
          : data
            ? "No answer: the project has no relevant evidence for this yet."
            : "The connection to the server was lost before the answer finished.";
        const patch: Partial<ChatMessage> = {
          role: "assistant",
          content: (data?.answer as string) || streamed || fallback,
          streaming: false,
          stopped,
          follow_ups: followUps,
          thinking: (data?.thinking as string) || thinking || undefined,
        };
        if (data) {
          Object.assign(patch, {
            cited_nodes: (data.cited_nodes as string[]) ?? [],
            alerts: (data.alerts as ChatMessage["alerts"]) ?? [],
            verdict: (data.verdict as string) || undefined,
            model_status: (data.model_status as string) || undefined,
            external_search: data.external_search as ChatMessage["external_search"],
            context_usage: data.context_usage as ChatMessage["context_usage"],
            sources: (data.sources as ChatMessage["sources"]) ?? [],
            citations: (data.citations as ChatMessage["citations"]) ?? [],
          });
          if (data.route_decision) patch.route = data.route_decision as RouteInfo;
          dispatch({ type: "SET_FOCUS_NODES", payload: (data.cited_nodes as string[]) ?? [] });
        }
        dispatch({ type: "UPDATE_MESSAGE", id: assistantId, patch });
        dispatch({ type: "SET_BUSY", payload: false });

        api.runs.list(projectId, sessionId)
          .then((runs) => dispatch({ type: "SET_RUNS", payload: runs }))
          .catch(() => {});
      };
      activeTurn = { source, finish };

      source.addEventListener("start", (e: MessageEvent) => {
        const d = safeJson(e.data);
        if (d.run_id) dispatch({ type: "SET_ACTIVE_RUN", payload: d.run_id as string });
        if (d.route) dispatch({ type: "UPDATE_MESSAGE", id: assistantId, patch: { route: d.route as RouteInfo } });
      });

      for (const stage of WORKFLOW_STAGES) {
        source.addEventListener(stage, (e: MessageEvent) => {
          const d = safeJson(e.data);
          const status = (d.status as string) || "active";
          const shown = status === "started" ? "active" : status === "completed" ? "done" : status;
          if (shown === "active") activeStages.add(stage);
          else activeStages.delete(stage);
          dispatch({ type: "SET_STAGE", stage, status: shown });
          if (typeof d.message === "string" && d.message && ACTIVITY_STATUSES.has(status)) {
            dispatch({
              type: "PUSH_ACTIVITY",
              id: assistantId,
              item: { stage, status, message: d.message, ts: Number(d.ts) || Date.now() / 1000 },
            });
          }
        });
      }

      // The validated plan arrives with the completed plan stage.
      source.addEventListener("plan", (e: MessageEvent) => {
        const d = safeJson(e.data);
        const plan = (d.data as { research_plan?: ResearchPlan } | undefined)?.research_plan;
        if (plan?.subtasks?.length) {
          dispatch({
            type: "SET_TASKS",
            payload: plan.subtasks.map((t) => ({
              task_id: t.task_id,
              query: t.query,
              purpose: t.purpose,
              status: "pending" as const,
              providers: [],
            })),
          });
        }
      });

      source.addEventListener("task", (e: MessageEvent) => {
        dispatch({ type: "TASK_EVENT", payload: safeJson(e.data) as unknown as WorkflowEvent });
      });

      source.addEventListener("agent", (e: MessageEvent) => {
        const d = safeJson(e.data);
        dispatch({
          type: "AGENT_EVENT",
          id: assistantId,
          agent: {
            task_id: String(d.task_id ?? ""),
            status: String(d.status ?? ""),
            message: String(d.message ?? ""),
          },
        });
      });

      source.addEventListener("answer_reset", () => {
        streamed = "";
        dispatch({ type: "UPDATE_MESSAGE", id: assistantId, patch: { content: "" } });
      });

      source.addEventListener("delta", (e: MessageEvent) => {
        const text = safeJson(e.data).text;
        if (typeof text !== "string" || !text) return;
        streamed += text;
        dispatch({ type: "APPEND_TEXT", id: assistantId, field: "content", text });
      });

      source.addEventListener("thinking", (e: MessageEvent) => {
        const text = safeJson(e.data).text;
        if (typeof text !== "string" || !text) return;
        thinking += text;
        dispatch({ type: "APPEND_TEXT", id: assistantId, field: "thinking", text });
      });

      source.addEventListener("done", (e: MessageEvent) => finish(safeJson(e.data)));
      source.onerror = () => finish(null);
    },
    [state.busy, state.currentProjectId, dispatch, startTimer, stopTimer]
  );

  // Closing the stream makes the server cancel the run.
  const stop = useCallback(() => activeTurn?.finish(null, true), []);

  return { run, stop, busy: state.busy, queued: state.queue };
}
