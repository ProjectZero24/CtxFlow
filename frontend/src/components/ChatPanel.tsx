import React, { useEffect, useRef, useState } from "react";
import { ArrowUp, Plus, Square } from "lucide-react";
import { useAppState, useDispatch } from "../store/AppContext";
import { WORKFLOW_STAGES } from "../types";
import type { ActivityItem, AgentProgress, ChatMessage, ContextUsage, RouteInfo, StageStatus } from "../types";
import { useWorkflow } from "../hooks/useWorkflow";
import { newConversationSessionId } from "../session";

// ─── Workflow steps ───────────────────────────────────────────────────────────

const STAGE_LABELS: Record<string, string> = {
  plan: "Understand", retrieve: "Search", read: "Read sources",
  memory: "Recall", pack: "Select evidence", synthesize: "Write",
  verify: "Check citations", persist: "Save",
};

/** Only the steps this turn actually used; skipped work is not shown as pending. */
function StageBar() {
  const state = useAppState();
  const used = WORKFLOW_STAGES.filter((stage) => state.stageState[stage]);
  if (!state.busy && used.length === 0) return null;

  return (
    <div className="stage-bar">
      <div className="stage-pills">
        {used.map((stage) => {
          const st = state.stageState[stage] as StageStatus;
          return (
            <div key={stage} className={`stage-pill stage-${st}`} title={`${STAGE_LABELS[stage]}: ${st}`}>
              <span className="stage-dot" />
              {STAGE_LABELS[stage]}
            </div>
          );
        })}
      </div>
      {state.busy && <span className="stage-elapsed">{(state.elapsedMs / 1000).toFixed(1)}s</span>}
    </div>
  );
}

// ─── Research subtasks ────────────────────────────────────────────────────────

function TaskList() {
  const state = useAppState();
  if (state.tasks.length === 0) return null;

  return (
    <div className="task-list" role="list" aria-label="Research subtasks">
      {state.tasks.map((task) => (
        <div key={task.task_id} className={`task-row task-${task.status}`} role="listitem">
          <span className="task-status">{task.status}</span>
          <span className="task-query" title={task.purpose || task.query}>{task.query}</span>
          <span className="task-providers">
            {task.providers.map((p, i) => (
              <span
                key={`${p.provider}-${i}`}
                className={`task-provider provider-${p.status}`}
                title={p.error || `${p.provider}: ${p.status}`}
              >
                {p.provider}
                {typeof p.result_count === "number" ? ` ${p.result_count}` : ""}
              </span>
            ))}
            {task.status === "skipped" && task.reason && (
              <span className="task-provider provider-skipped">{task.reason}</span>
            )}
          </span>
        </div>
      ))}
    </div>
  );
}

const ACCESS_LABELS: Record<string, string> = {
  abstract_only: "abstract only",
  full_text: "full text",
  unavailable: "unavailable",
  failed: "fetch failed",
};

function safeHref(url: string): string | undefined {
  return /^https?:\/\//i.test(url) ? url : undefined;
}

function SourceList({ sources }: { sources: NonNullable<ChatMessage["sources"]> }) {
  if (sources.length === 0) return null;
  return (
    <ul className="source-list" aria-label="Sources">
      {sources.map((s) => (
        <li key={s.source_id} className="source-item">
          <span className={`access-badge access-${s.access_status}`}>
            {ACCESS_LABELS[s.access_status] ?? s.access_status}
          </span>
          {safeHref(s.url) ? (
            <a href={safeHref(s.url)} target="_blank" rel="noopener noreferrer">
              {s.title || s.url}
            </a>
          ) : (
            <span>{s.title || s.source_id}</span>
          )}
          <span className="source-provider">{s.provider}</span>
        </li>
      ))}
    </ul>
  );
}

// ─── Individual message ───────────────────────────────────────────────────────

function CitationChip({ nodeId, onTrace, hint }: { nodeId: string; onTrace: (id: string) => void; hint?: string }) {
  return (
    <button className="citation-chip" onClick={() => onTrace(nodeId)} title={hint ? `${nodeId}\n${hint}` : nodeId}>
      {nodeId.slice(0, 10)}…
    </button>
  );
}

function VerdictBadge({ verdict }: { verdict: string }) {
  const labels: Record<string, string> = {
    VERIFIED: "Verified",
    WARNINGS_FOUND: "Warnings found",
    INSUFFICIENT_EVIDENCE: "Insufficient evidence",
    CONVERSATIONAL: "From the conversation",
  };
  return (
    <span className={`verdict-badge verdict-${verdict}`}>
      {labels[verdict] ?? verdict.replace(/_/g, " ")}
    </span>
  );
}

function ModelStatusBadge({ status }: { status: string }) {
  const labels: Record<string, string> = {
    ok: "Model synthesis",
    disabled: "Extractive answer (no model configured)",
    skipped: "Extractive answer (no evidence for model)",
    error: "Model failed — extractive fallback",
    invalid_output: "Model output rejected — extractive fallback",
  };
  const tone = status === "ok" ? "ok" : status === "error" || status === "invalid_output" ? "error" : "partial";
  return (
    <span className={`status-pill status-${tone}`} title={`model_status: ${status}`}>
      {labels[status] ?? status}
    </span>
  );
}

function ThinkingBubble() {
  return (
    <div className="thinking-bubble">
      <span /><span /><span />
    </div>
  );
}

function renderInline(text: string, onTrace: (id: string) => void): React.ReactNode[] {
  const parts: React.ReactNode[] = [];
  const pattern = /\[Node:([^\]]+)\]|`([^`]+)`|\*\*(.+?)\*\*|__(.+?)__|~~(.+?)~~|\[([^\]]+)\]\((https?:\/\/[^\s)]+)(?:\s+"([^"]*)")?\)|\*([^*\n]+)\*/g;
  let last = 0;
  let m: RegExpExecArray | null;
  let key = 0;

  while ((m = pattern.exec(text)) !== null) {
    if (m.index > last) parts.push(<React.Fragment key={key++}>{text.slice(last, m.index)}</React.Fragment>);
    if (m[1]) {
      parts.push(<CitationChip key={key++} nodeId={m[1]} onTrace={onTrace} />);
    } else if (m[2]) {
      parts.push(<code key={key++} className="inline-code">{m[2]}</code>);
    } else if (m[3]) {
      parts.push(<strong key={key++}>{m[3]}</strong>);
    } else if (m[4]) {
      parts.push(<strong key={key++}>{m[4]}</strong>);
    } else if (m[5]) {
      parts.push(<del key={key++}>{m[5]}</del>);
    } else if (m[6] && safeHref(m[7])) {
      parts.push(
        <a key={key++} href={safeHref(m[7])} title={m[8]} target="_blank" rel="noopener noreferrer">
          {m[6]}
        </a>
      );
    } else if (m[9]) {
      parts.push(<em key={key++}>{m[9]}</em>);
    }
    last = m.index + m[0].length;
  }
  if (last < text.length) parts.push(<React.Fragment key={key++}>{text.slice(last)}</React.Fragment>);
  return parts;
}

function splitTableRow(line: string): string[] {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((cell) => cell.trim());
}

function isBlockStart(lines: string[], index: number): boolean {
  const line = lines[index];
  return (
    /^\s*```/.test(line) ||
    /^\s*#{1,6}\s+/.test(line) ||
    /^\s*>/.test(line) ||
    /^\s*[-*+]\s+/.test(line) ||
    /^\s*\d+[.)]\s+/.test(line) ||
    /^\s*(?:-{3,}|_{3,}|\*{3,})\s*$/.test(line) ||
    (line.includes("|") && /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[index + 1] ?? ""))
  );
}

function renderMarkdown(text: string, onTrace: (id: string) => void): React.ReactNode[] {
  const lines = text.replace(/\r\n?/g, "\n").split("\n");
  const blocks: React.ReactNode[] = [];
  let index = 0;

  while (index < lines.length) {
    const line = lines[index];
    if (!line.trim()) {
      index += 1;
      continue;
    }

    const fence = line.match(/^\s*```([^\s`]*)\s*$/);
    if (fence) {
      const code: string[] = [];
      index += 1;
      while (index < lines.length && !/^\s*```\s*$/.test(lines[index])) {
        code.push(lines[index++]);
      }
      if (index < lines.length) index += 1;
      blocks.push(
        <pre key={`code-${blocks.length}`}>
          <code className={fence[1] ? `language-${fence[1]}` : undefined}>{code.join("\n")}</code>
        </pre>
      );
      continue;
    }

    const heading = line.match(/^\s*(#{1,6})\s+(.+?)\s*#*\s*$/);
    if (heading) {
      const level = heading[1].length;
      const content = renderInline(heading[2], onTrace);
      const key = `heading-${blocks.length}`;
      const headings = [
        <h1 key={key}>{content}</h1>,
        <h2 key={key}>{content}</h2>,
        <h3 key={key}>{content}</h3>,
        <h4 key={key}>{content}</h4>,
        <h5 key={key}>{content}</h5>,
        <h6 key={key}>{content}</h6>,
      ];
      blocks.push(headings[level - 1]);
      index += 1;
      continue;
    }

    if (/^\s*(?:-{3,}|_{3,}|\*{3,})\s*$/.test(line)) {
      blocks.push(<hr key={`rule-${blocks.length}`} />);
      index += 1;
      continue;
    }

    if (/^\s*>/.test(line)) {
      const quote: string[] = [];
      while (index < lines.length && /^\s*>/.test(lines[index])) {
        quote.push(lines[index++].replace(/^\s*>\s?/, ""));
      }
      blocks.push(<blockquote key={`quote-${blocks.length}`}>{renderMarkdown(quote.join("\n"), onTrace)}</blockquote>);
      continue;
    }

    const unordered = line.match(/^\s*[-*+]\s+(.+)$/);
    const ordered = line.match(/^\s*\d+[.)]\s+(.+)$/);
    if (unordered || ordered) {
      const items: string[] = [];
      const isOrdered = Boolean(ordered);
      while (index < lines.length) {
        const item = lines[index].match(isOrdered ? /^\s*\d+[.)]\s+(.+)$/ : /^\s*[-*+]\s+(.+)$/);
        if (!item) break;
        items.push(item[1]);
        index += 1;
      }
      const children = items.map((item, itemIndex) => <li key={itemIndex}>{renderInline(item, onTrace)}</li>);
      blocks.push(isOrdered
        ? <ol key={`list-${blocks.length}`}>{children}</ol>
        : <ul key={`list-${blocks.length}`}>{children}</ul>);
      continue;
    }

    if (line.includes("|") && /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[index + 1] ?? "")) {
      const headers = splitTableRow(line);
      index += 2;
      const rows: string[][] = [];
      while (index < lines.length && lines[index].includes("|") && lines[index].trim()) {
        rows.push(splitTableRow(lines[index++]));
      }
      blocks.push(
        <div className="message-table-wrap" key={`table-${blocks.length}`}>
          <table>
            <thead><tr>{headers.map((cell, cellIndex) => <th key={cellIndex}>{renderInline(cell, onTrace)}</th>)}</tr></thead>
            <tbody>{rows.map((row, rowIndex) => (
              <tr key={rowIndex}>{headers.map((_, cellIndex) => (
                <td key={cellIndex}>{renderInline(row[cellIndex] ?? "", onTrace)}</td>
              ))}</tr>
            ))}</tbody>
          </table>
        </div>
      );
      continue;
    }

    const paragraph = [line.trim()];
    index += 1;
    while (index < lines.length && lines[index].trim() && !isBlockStart(lines, index)) {
      paragraph.push(lines[index++].trim());
    }
    blocks.push(<p key={`paragraph-${blocks.length}`}>{renderInline(paragraph.join(" "), onTrace)}</p>);
  }

  return blocks;
}


// ─── Turn details ─────────────────────────────────────────────────────────────

function RouteBadge({ route }: { route: RouteInfo }) {
  const detail = [route.reason, route.selector ? `chosen by ${route.selector}` : "", route.fallback_reason ? `fallback: ${route.fallback_reason}` : ""]
    .filter(Boolean)
    .join(" · ");
  return (
    <span className={`route-badge route-${route.route}`} title={detail}>
      {route.label || route.route.replace(/_/g, " ")}
    </span>
  );
}

function ThinkingDetails({ text, streaming }: { text: string; streaming: boolean }) {
  return (
    <details className="thinking-details">
      <summary>{streaming ? "Thinking…" : "Reasoning summary"}</summary>
      <div className="thinking-text">{text}</div>
    </details>
  );
}

const AGENT_LABELS: Record<string, string> = {
  started: "working", completed: "done", failed: "failed", skipped: "no evidence",
};

function AgentList({ agents }: { agents: AgentProgress[] }) {
  return (
    <ul className="agent-list" aria-label="Research subagents">
      {agents.map((agent) => (
        <li key={agent.task_id} className={`agent-row agent-${agent.status}`}>
          <span className="agent-status">{AGENT_LABELS[agent.status] ?? agent.status}</span>
          <span className="agent-message">{agent.message}</span>
        </li>
      ))}
    </ul>
  );
}

function ActivityTrail({ items }: { items: ActivityItem[] }) {
  return (
    <details className="activity-trail">
      <summary>How this answer was produced ({items.length} steps)</summary>
      <ol>
        {items.map((item, index) => (
          <li key={index} className={`activity-${item.status}`}>
            <span className="activity-stage">{STAGE_LABELS[item.stage] ?? item.stage}</span>
            <span>{item.message}</span>
          </li>
        ))}
      </ol>
    </details>
  );
}

function compactTokens(value: number): string {
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(value % 1_000_000 ? 1 : 0)}M`;
  if (value >= 1_000) return `${Math.round(value / 1_000)}k`;
  return String(value);
}

function ContextMeter({ usage }: { usage: ContextUsage }) {
  const used = usage.tokens_used ?? 0;
  const budget = usage.token_budget ?? 0;
  if (!used || !budget) return null;
  const allocation = Object.entries(usage.allocation ?? {})
    .filter(([, tokens]) => tokens > 0)
    .map(([section, tokens]) => `${section}: ${tokens.toLocaleString()}`)
    .join("\n");
  const tiers = Object.entries(usage.tiers ?? {}).map(([tier, count]) => `${count} ${tier}`).join(", ");
  return (
    <div className="context-mini" title={allocation ? `Budget by section\n${allocation}` : undefined}>
      <div className="context-mini-bar">
        <div className="context-mini-fill" style={{ width: `${Math.min(100, (used / budget) * 100)}%` }} />
      </div>
      <span>
        {used.toLocaleString()} of {budget.toLocaleString()} prompt tokens
        {usage.context_window ? ` · ${compactTokens(usage.context_window)} window` : ""}
        {usage.nodes_used !== undefined ? ` · ${usage.nodes_used} evidence item(s)` : ""}
        {tiers ? ` (${tiers})` : ""}
      </span>
    </div>
  );
}

// ─── Individual message ───────────────────────────────────────────────────────

function Message({ msg, onTrace, onFollowUp }: {
  msg: ChatMessage;
  onTrace: (id: string) => void;
  onFollowUp: (text: string) => void;
}) {
  if (msg.role === "user") {
    return (
      <div className="message message-user">
        <div className="message-avatar avatar-user">U</div>
        <div className="message-body"><div className="message-text message-user-text">{msg.content}</div></div>
      </div>
    );
  }

  const streaming = Boolean(msg.streaming);
  const activity = msg.activity ?? [];
  const latest = activity.length ? activity[activity.length - 1].message : msg.route?.label;

  return (
    <div className="message message-assistant">
      <div className="message-avatar avatar-ai">R</div>
      <div className="message-body">
        {(msg.route || msg.verdict || msg.model_status) && (
          <div className="message-meta">
            {msg.route && <RouteBadge route={msg.route} />}
            {!streaming && msg.verdict && <VerdictBadge verdict={msg.verdict} />}
            {!streaming && msg.model_status && msg.model_status !== "ok" && <ModelStatusBadge status={msg.model_status} />}
          </div>
        )}

        {msg.thinking && <ThinkingDetails text={msg.thinking} streaming={streaming && !msg.content} />}
        {msg.agents && msg.agents.length > 0 && <AgentList agents={msg.agents} />}

        {msg.content ? (
          <div className={`message-text${streaming ? " is-streaming" : ""}`}>
            {renderMarkdown(msg.content, onTrace)}
          </div>
        ) : streaming ? (
          <div className="message-pending">
            <ThinkingBubble />
            <span>{latest || "Working…"}</span>
          </div>
        ) : null}
        {streaming && msg.content && latest && <div className="message-activity-live">{latest}</div>}

        {!streaming && msg.cited_nodes && msg.cited_nodes.length > 0 && (
          <div className="citation-row">
            {msg.cited_nodes.slice(0, 12).map((nid) => {
              const c = msg.citations?.find((item) => item.node_id === nid);
              const hint = c ? [c.title, c.source_url, c.access_status].filter(Boolean).join(" · ") : undefined;
              return <CitationChip key={nid} nodeId={nid} onTrace={onTrace} hint={hint} />;
            })}
          </div>
        )}

        {!streaming && msg.sources && <SourceList sources={msg.sources} />}

        {!streaming && msg.alerts && msg.alerts.length > 0 && (
          <div className="alert-row">
            {msg.alerts.slice(0, 3).map((a, i) => (
              <div key={i} className={`alert-chip alert-${a.type}`}>{a.message || a.type}</div>
            ))}
          </div>
        )}

        {!streaming && msg.follow_ups && msg.follow_ups.length > 0 && (
          <div className="follow-up-row" aria-label="Suggested follow-ups">
            {msg.follow_ups.map((text) => (
              <button key={text} className="follow-up-chip" onClick={() => onFollowUp(text)}>{text}</button>
            ))}
          </div>
        )}

        {!streaming && msg.context_usage && <ContextMeter usage={msg.context_usage} />}
        {!streaming && activity.length > 0 && <ActivityTrail items={activity} />}
      </div>
    </div>
  );
}

// ─── Composer ────────────────────────────────────────────────────────────────

function Composer() {
  const { run, stop, busy, queued } = useWorkflow();
  const [text, setText] = useState("");
  const inputRef = useRef<HTMLTextAreaElement>(null);

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const q = text.trim();
    if (!q) return;
    setText("");
    if (inputRef.current) inputRef.current.style.height = "";
    run(q);
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submit(e as unknown as React.FormEvent); }
  };

  const onInput = (e: React.FormEvent<HTMLTextAreaElement>) => {
    const el = e.currentTarget;
    el.style.height = "";
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
  };

  return (
    <form className="composer" onSubmit={submit}>
      {queued.length > 0 && (
        <div className="composer-queue" aria-live="polite">
          {queued.length} message{queued.length === 1 ? "" : "s"} queued: sent when this answer finishes.
        </div>
      )}
      <textarea
        ref={inputRef}
        className="composer-input"
        placeholder={busy
          ? "Type a follow-up; it is sent when this answer finishes…"
          : "Ask a research question or follow up on the conversation… (Shift+Enter for newline)"}
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={onKeyDown}
        onInput={onInput}
        rows={2}
        aria-label="Message"
      />
      <div className="composer-actions">
        {busy && (
          <button type="button" className="btn composer-stop" onClick={stop} title="Stop this answer">
            <Square aria-hidden />
            <span>Stop</span>
          </button>
        )}
        <button type="submit" className="btn btn-primary composer-send" disabled={!text.trim()}>
          <ArrowUp aria-hidden />
          <span>{busy ? "Queue" : "Send"}</span>
        </button>
      </div>
    </form>
  );
}

// ─── Main chat panel ──────────────────────────────────────────────────────────

const EXAMPLES = [
  "What does the evidence in this project say about long-context retrieval?",
  "Write a literature review of graph-based retrieval-augmented generation",
  "Find recent papers on cache-aware context selection",
  "What should we do next on this project?",
];

export function ChatPanel() {
  const state = useAppState();
  const dispatch = useDispatch();
  const { run, busy } = useWorkflow();
  const endRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [state.messages]);

  // Send queued follow-ups one at a time once the current answer is done.
  useEffect(() => {
    if (busy || state.queue.length === 0) return;
    const next = state.queue[0];
    dispatch({ type: "DEQUEUE" });
    run(next);
  }, [busy, state.queue, dispatch, run]);

  const onTrace = (nodeId: string) => {
    dispatch({ type: "SET_SELECTION", payload: { kind: "node", id: nodeId } });
  };

  const newConversation = () => {
    newConversationSessionId(state.currentProjectId);
    dispatch({ type: "NEW_CONVERSATION" });
    dispatch({ type: "SET_RUNS", payload: [] });
  };

  return (
    <section className="chat-panel">
      <div className="chat-header">
        <StageBar />
        <button
          className="btn chat-new"
          onClick={newConversation}
          disabled={busy || state.messages.length === 0}
          title="Start a new conversation (earlier ones stay in run history)"
        >
          <Plus aria-hidden />
          <span>New conversation</span>
        </button>
      </div>
      <TaskList />

      <div className="messages" role="log" aria-live="polite" aria-label="Research conversation">
        {state.messages.length === 0 && (
          <div className="welcome">
            <h1>Ask the project</h1>
            <p>
              Ask questions, follow up on answers, or ask for a literature review. Answers cite the
              project's sources; select a citation to inspect its provenance.
            </p>
            <div className="welcome-examples">
              {EXAMPLES.map((q) => (
                <button key={q} className="example-chip" onClick={() => run(q)}>{q}</button>
              ))}
            </div>
          </div>
        )}

        {state.messages.map((msg) => (
          <Message key={msg.id} msg={msg} onTrace={onTrace} onFollowUp={run} />
        ))}
        <div ref={endRef} />
      </div>

      <div className="composer-wrap">
        <Composer />
      </div>
    </section>
  );
}