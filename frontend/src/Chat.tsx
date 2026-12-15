import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import type { ComponentProps } from "react";
import {
  CopilotChat, CopilotChatInput, useAgent, UseAgentUpdate, useCopilotKit, useRenderTool,
} from "@copilotkit/react-core/v2";
import { X } from "lucide-react";
import { AGENT_ID, backend, safeParse } from "./lib/api";
import type { DevUser } from "./lib/api";
import { AppContext } from "./lib/context";
import { Block } from "./blocks/Blocks";
import { Sidebar } from "./Sidebar";
import type { ThreadItem } from "./Sidebar";
import { CostPill } from "./CostPill";
import type { Usage } from "./CostPill";
import { assistantRehypePlugins } from "./lib/markdown";
import { Passage } from "./Passage";

const STARTERS: Record<DevUser["role"], string[]> = {
  requester: ["What's pending?", "Where is batch 3872?", "Is anything missing in my draft?",
    "Who approves a bank details change for an MSME vendor above ₹50 lakh?", "Which documents does a new MSME vendor need?"],
  approver: ["What's pending with me?", "Can I delegate my approvals while on leave?", "Who approves a legal name change?"],
  mdm_team: ["Show my queue", "What are the rejection reason codes?", "How must an unmasked Aadhaar copy be handled?"],
};

// Module-level so the slot props keep one identity across renders (CopilotKit memoizes slots shallowly).
const MESSAGE_VIEW = { assistantMessage: { markdownRenderer: { rehypePlugins: assistantRehypePlugins } } };

type ToolProps = { name: string; status: string; result?: string };
type Suggestion = { title: string; message: string };
type ChatState = { followups?: { question?: string; items?: Suggestion[] }; usage?: Usage };

const newThreadId = () =>
  typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `t_${Date.now()}_${Math.random().toString(36).slice(2)}`;

// Suggestion chips sit directly above the message box (inside the chat's pinned input area), not in the message list,
// so they stay in view while scrolling. The chat measures that area, so the messages never slide under the chips.
const ChipsContext = createContext<{ items: Suggestion[]; onPick: (text: string) => void }>({ items: [], onPick: () => {} });

function InputWithChips(props: ComponentProps<typeof CopilotChatInput>) {
  const { items, onPick } = useContext(ChipsContext);
  return (
    <div className="input-stack">
      {items.length > 0 && (
        <div className="chips" role="list" aria-label="Suggested questions">
          {items.map((s) => (
            <button key={s.message} type="button" role="listitem" className="chip" onClick={() => onPick(s.message)}>{s.title}</button>
          ))}
        </div>
      )}
      <CopilotChatInput {...props} />
    </div>
  );
}

function ToolCard({ name, status, result }: ToolProps) {
  if (status !== "complete") return <div className="card skeleton">{name === "sop_search" ? "Searching the SOPs…" : "Working…"}</div>;
  const parsed = safeParse<{ ok?: boolean; ui?: Record<string, unknown> }>(result);
  if (!parsed?.ui) return null;
  return <Block ui={parsed.ui} />;
}

export function Chat({ user }: { user: DevUser }) {
  const { agent } = useAgent({
    agentId: AGENT_ID,
    updates: [UseAgentUpdate.OnStateChanged, UseAgentUpdate.OnRunStatusChanged, UseAgentUpdate.OnMessagesChanged],
  });
  const { copilotkit } = useCopilotKit();
  const [source, setSource] = useState<Record<string, any> | null>(null);
  const [threadId, setThreadId] = useState<string>(newThreadId);
  const [threads, setThreads] = useState<ThreadItem[]>([]);
  const [collapsed, setCollapsed] = useState(false);
  const pending = useRef<{ id: string; messages: unknown[]; state: ChatState } | null>(null);
  const pinned = useRef<string | null>(null);

  useRenderTool({ name: "*", render: (p: ToolProps) => <ToolCard {...p} /> }, []);

  // ---- saved chats -------------------------------------------------------------------------------------------
  const refreshThreads = useCallback(async () => {
    const r = await backend<{ items?: ThreadItem[] }>(user.email, "/api/threads");
    if (r.status === 200) setThreads(r.body.items || []);
  }, [user.email]);
  useEffect(() => { refreshThreads(); }, [refreshThreads]);

  // Keep the agent on the selected chat: a new chat starts empty, an opened one gets its saved messages and state.
  useEffect(() => {
    if (pinned.current === threadId && agent.threadId === threadId) return;
    pinned.current = threadId;
    agent.threadId = threadId;
    const p = pending.current?.id === threadId ? pending.current : null;
    pending.current = null;
    agent.setMessages((p?.messages ?? []) as Parameters<typeof agent.setMessages>[0]);
    agent.setState((p?.state ?? {}) as Parameters<typeof agent.setState>[0]);
    setSource(null);
  }, [agent, threadId]);

  const running = !!agent.isRunning;
  const wasRunning = useRef(false);
  useEffect(() => {                          // a finished answer: the chat is saved, so refresh the sidebar
    if (wasRunning.current && !running) refreshThreads();
    wasRunning.current = running;
  }, [running, refreshThreads]);

  const openThread = useCallback(async (id: string) => {
    if (id === threadId || running) return;
    const r = await backend<{ messages?: unknown[]; state?: ChatState; usage?: Usage }>(user.email, `/api/threads/${encodeURIComponent(id)}`);
    if (r.status !== 200) { refreshThreads(); return; }
    pending.current = { id, messages: r.body.messages || [], state: { ...(r.body.state || {}), usage: r.body.usage } };
    setThreadId(id);
  }, [threadId, running, user.email, refreshThreads]);
  const newChat = useCallback(() => { if (!running) setThreadId(newThreadId()); }, [running]);
  const renameThread = useCallback(async (id: string, title: string) => {
    await backend(user.email, `/api/threads/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify({ title }) });
    refreshThreads();
  }, [user.email, refreshThreads]);
  const deleteThread = useCallback(async (id: string) => {
    await backend(user.email, `/api/threads/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (id === threadId) setThreadId(newThreadId());
    refreshThreads();
  }, [user.email, threadId, refreshThreads]);

  // ---- follow-ups: 3 suggestions under the last answer; starters before the first message ----------------------
  const state = (agent.state || {}) as ChatState;
  const messageCount = agent.messages.length;
  const items: Suggestion[] = useMemo(() => {
    if (messageCount === 0) return STARTERS[user.role].map((q) => ({ title: q, message: q }));
    if (running) return [];
    return (state.followups?.items || []).slice(0, 3);
  }, [messageCount, running, state.followups, user.role]);
  const send = useCallback(
    async (text: string) => {
      agent.addMessage({ id: `u_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`, role: "user", content: text });
      try {
        await copilotkit.runAgent({ agent });
      } catch (e) {
        console.error("run failed", e);
      }
    },
    [agent, copilotkit],
  );
  const openSource = useCallback(
    async (chunkId: string) => {
      const r = await backend<Record<string, any>>(user.email, `/api/sources/${encodeURIComponent(chunkId)}`);
      setSource(r.status === 200 ? r.body : { error: "Source not available." });
    },
    [user.email],
  );
  const ctx = useMemo(() => ({ user, send, openSource }), [user, send, openSource]);
  const chips = useMemo(() => ({ items, onPick: (t: string) => { if (!running) send(t); } }), [items, running, send]);

  return (
    <AppContext.Provider value={ctx}>
      <main className="main">
        <Sidebar threads={threads} activeId={threadId} collapsed={collapsed} busy={running}
          onToggle={() => setCollapsed((c) => !c)} onNew={newChat} onOpen={openThread}
          onRename={renameThread} onDelete={deleteThread} />
        <section className="chat">
          <div className="chat-col">
            <div className="chat-bar">
              <span className="chat-title">{threads.find((t) => t.thread_id === threadId)?.title || "New chat"}</span>
              <CostPill usage={messageCount ? state.usage : undefined} running={running} />
            </div>
            <ChipsContext.Provider value={chips}>
            <CopilotChat
              agentId={AGENT_ID}
              threadId={threadId}
              className="chat-inner"
              messageView={MESSAGE_VIEW as never}
              labels={{
                chatInputPlaceholder: "Ask about an SOP, or a batch (e.g. batch 3872)…",
                welcomeMessageText: `Hi ${user.name.split(" ")[0]} — ask me about vendor master SOPs or your batches.`,
              } as never}
              input={InputWithChips as never}
            />
            </ChipsContext.Provider>
          </div>
        </section>
        {source && (
          <aside className="drawer">
            <div className="drawer-head">
              <div>
                <div className="card-title">{source.doc_id} v{source.version} — {source.doc_title}</div>
                <div className="card-sub">
                  {source.section_number ? `§${source.section_number} ${source.section_title}` : ""}
                  {source.table_number ? ` · Table ${source.table_number}` : ""}
                  {source.page_start ? ` · p. ${source.page_start}${source.page_end && source.page_end !== source.page_start ? `–${source.page_end}` : ""}` : ""}
                  {source.status === "superseded" ? " · SUPERSEDED" : ""}
                </div>
              </div>
              <button className="icon" onClick={() => setSource(null)} aria-label="Close"><X size={18} /></button>
            </div>
            {source.error ? <div className="muted">{source.error}</div> : <Passage content={source.content} />}
            {source.file_name && <div className="source-line">File: {source.file_name}</div>}
          </aside>
        )}
      </main>
    </AppContext.Provider>
  );
}
