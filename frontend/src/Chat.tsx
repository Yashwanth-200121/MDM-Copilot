import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import type { ComponentProps, MutableRefObject } from "react";
import type React from "react";
import {
  CopilotChat, CopilotChatInput, useAgent, UseAgentUpdate, useCopilotKit, useRenderTool,
} from "@copilotkit/react-core/v2";
import { History, Loader2, Maximize2, MessageSquarePlus, Mic, Minimize2, PanelLeft, PanelRight, PanelRightOpen, ShieldCheck, Sparkles, Square, WandSparkles, X } from "lucide-react";
import { VoiceSession } from "./lib/voice";
import { SOP_CHIPS, Welcome } from "./Welcome";
import { ContextRail, type Focus } from "./ContextRail";
import { AGENT_ID, backend, safeParse } from "./lib/api";
import type { User } from "./lib/api";
import { AppContext } from "./lib/context";
import { Block } from "./blocks/Blocks";
import { Sidebar } from "./Sidebar";
import type { ThreadItem } from "./Sidebar";
import { CostPill } from "./CostPill";
import type { Usage } from "./CostPill";
import { assistantRehypePlugins } from "./lib/markdown";
import { Passage } from "./Passage";

// Bring the newest message into view. CopilotKit only follows new messages when the list is already scrolled to the
// bottom, so a question sent from a card button (Send reminder, a table row) would otherwise land out of sight.
function scrollChatToBottom() {
  requestAnimationFrame(() => {
    let el = document.querySelector<HTMLElement>('.chat-inner [data-testid="copilot-message-list"]');
    while (el && !(el.scrollHeight > el.clientHeight && /auto|scroll/.test(getComputedStyle(el).overflowY))) el = el.parentElement;
    el?.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
  });
}

// Thumbs up / down on an answer: saved with the chat (POST /api/threads/{id}/feedback). A module-level ref keeps
// MESSAGE_VIEW's identity stable while the handler still sees the current chat.
const feedbackRef: { current: (messageId: string, value: "up" | "down") => void } = { current: () => {} };

// Module-level so the slot props keep one identity across renders (CopilotKit memoizes slots shallowly).
// Two copies, swapped when a run starts or ends: CopilotKit hides the copy / thumbs toolbar on the newest message
// while the run is going, and its memo only redraws the LAST message when the run ends. The answer text is no longer
// last (the confidence card follows it), so without a new slot identity its toolbar would never appear.
const assistantSlot = () => ({
  markdownRenderer: { rehypePlugins: assistantRehypePlugins },
  onThumbsUp: (m: { id: string }) => feedbackRef.current(m.id, "up"),
  onThumbsDown: (m: { id: string }) => feedbackRef.current(m.id, "down"),
});
const MESSAGE_VIEW_RUNNING = { assistantMessage: assistantSlot() };
const MESSAGE_VIEW = { assistantMessage: assistantSlot() };

const SCOPE_NOTE: Record<User["role"], string> = {
  requester: "Requester view · your batches only",
  approver: "Approver view · batches routed to you",
  mdm_team: "MDM team view · all batches",
};

type ToolProps = { name: string; status: string; result?: string };
type Suggestion = { title: string; message: string };
type ChatState = { followups?: { question?: string; items?: Suggestion[] }; usage?: Usage };

const newThreadId = () =>
  typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `t_${Date.now()}_${Math.random().toString(36).slice(2)}`;

// Suggestion chips sit directly above the message box (inside the chat's pinned input area), not in the message list,
// so they stay in view while scrolling. The chat measures that area, so the messages never slide under the chips.
const ChipsContext = createContext<{ items: Suggestion[]; onPick: (text: string) => void }>({ items: [], onPick: () => {} });

// ---- voice input: the mic button at the left of the message box (lib/voice.ts). Click to talk, click again to stop;
// the words appear in the box as they are recognised and stay there to be checked, then sent with the send button.
// Escape while listening discards what was said.
const VoiceInputContext = createContext<{ value: string; onChange?: (value: string) => void }>({ value: "" });

function VoiceButton() {
  const { value, onChange } = useContext(VoiceInputContext);
  const [phase, setPhase] = useState<"idle" | "starting" | "listening" | "finishing">("idle");
  const [level, setLevel] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const session = useRef<VoiceSession | null>(null);
  const before = useRef("");                       // what was already typed; the speech is added after it
  const btn = useRef<HTMLButtonElement>(null);
  const write = useCallback((spoken: string) => {
    const typed = before.current.replace(/\s+$/, "");
    onChange?.(typed && spoken ? `${typed} ${spoken}` : typed || spoken);
  }, [onChange]);
  const focusBox = () => btn.current?.closest(".copilotKitInput")?.querySelector("textarea")?.focus();

  useEffect(() => () => session.current?.cancel(), []);
  useEffect(() => {
    if (!error) return;
    const t = setTimeout(() => setError(null), 5000);
    return () => clearTimeout(t);
  }, [error]);
  useEffect(() => {
    if (phase !== "listening" && phase !== "starting") return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      session.current?.cancel();
      session.current = null;
      onChange?.(before.current);
      setPhase("idle");
      setLevel(0);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [phase, onChange]);

  if (!VoiceSession.supported()) return null;

  const start = async () => {
    setError(null);
    before.current = value;
    const s = new VoiceSession({ onText: write, onLevel: setLevel, onError: (m) => setError(m) });
    session.current = s;
    setPhase("starting");
    try {
      await s.start();
      if (session.current === s) setPhase("listening");
    } catch (e) {
      if (session.current === s) {
        session.current = null;
        setPhase("idle");
        setError((e as Error).message);
      }
    }
  };
  const stop = async () => {
    const s = session.current;
    if (!s) return;
    setPhase("finishing");
    setLevel(0);
    const text = await s.stop();
    if (session.current !== s) return;
    session.current = null;
    write(text);
    setPhase("idle");
    focusBox();
  };

  const busy = phase === "starting" || phase === "finishing";
  const label = phase === "idle" ? "Speak your question" : phase === "starting" ? "Starting the microphone…"
    : phase === "listening" ? "Listening — click to stop (Esc to discard)" : "Finishing…";
  return (
    <span className="voice">
      <button ref={btn} type="button" className={`voice-btn ${phase}`} onClick={phase === "idle" ? start : stop}
        disabled={phase === "finishing"} title={label} aria-label={label} aria-pressed={phase === "listening"}
        style={{ "--lvl": level.toFixed(2) } as React.CSSProperties}>
        {busy ? <Loader2 size={17} className="spin" /> : phase === "listening" ? <Square size={13} fill="currentColor" /> : <Mic size={18} />}
      </button>
      {error && <span className="voice-err" role="alert">{error}</span>}
    </span>
  );
}

function InputWithChips(props: ComponentProps<typeof CopilotChatInput>) {
  const { items, onPick } = useContext(ChipsContext);
  const voice = useMemo(() => ({ value: String(props.value ?? ""), onChange: props.onChange }), [props.value, props.onChange]);
  return (
    <div className="input-stack">
      {items.length > 0 && (
        <div className="chips" role="list" aria-label="Suggested next questions">
          <span className="chips-label" aria-hidden="true"><WandSparkles size={15} /></span>
          {items.map((s) => (
            <button key={s.message} type="button" role="listitem" className="chip" onClick={() => onPick(s.message)} title={s.message}>{s.title}</button>
          ))}
        </div>
      )}
      <VoiceInputContext.Provider value={voice}>
        <CopilotChatInput {...props} addMenuButton={VoiceButton as never} />
      </VoiceInputContext.Provider>
    </div>
  );
}

const WORKING: Record<string, string> = {
  sop_search: "Reading the SOPs", get_cr_status: "Looking up the batch in the MDM tool", check_missing_items: "Checking it against the SOP checklist",
  list_my_crs: "Pulling your batches", list_sla: "Checking SLA clocks", get_approval_chain: "Finding the approval rule",
  get_required_documents: "Finding the document list", answer_confidence: "Checking the evidence",
};

/** "typing" bubble while a tool runs: says what the copilot is doing instead of a grey box */
function Working({ text }: { text: string }) {
  return (
    <div className="working" role="status">
      <span className="typing"><i /><i /><i /></span>{text}…
    </div>
  );
}

function ToolCard({ name, status, result }: ToolProps) {
  if (status !== "complete") return <Working text={WORKING[name] ?? "Working on it"} />;
  const parsed = safeParse<{ ok?: boolean; ui?: Record<string, unknown> }>(result);
  if (!parsed?.ui) return null;
  return <Block ui={parsed.ui} />;
}

// What the Copilot pane offers before the first question: about the batch on screen, then the role's SOP questions.
const PANE_SOP: Record<User["role"], string[]> = {
  mdm_team: ["How is a new bank account verified?", "What are the send-back reason codes?"],
  approver: ["Can I delegate my approvals while on leave?", "When can a batch be escalated?"],
  requester: ["How many days do I have to resubmit a sent-back batch?", "Which documents does a new MSME vendor need?"],
};
// The batch page already shows status, gaps and the batch file, so the pane offers what the page can't: actions,
// and the SOP behind this kind of change.
function PaneIntro({ user, cr, type, onAsk }: { user: User; cr?: string; type?: string; onAsk: (t: string) => void }) {
  const short = cr?.replace(/^BATCH-\d{4}-/, "");
  const t = type?.replace(/^Vendor creation$/, "new vendor").toLowerCase();
  const qs = [
    ...(cr && user.role === "requester" ? [`Remind the approver of ${cr}`] : []),
    ...(t ? [`Who approves a ${t}?`, `What should the MDM Validator check for a ${t}?`, `Which documents does a ${t} need?`] : []),
    ...PANE_SOP[user.role].slice(0, t ? 1 : 2),
  ];
  return (
    <div className="pane-intro">
      <div className="pane-intro-head"><span className="msg-avatar" aria-hidden="true" />
        <div><b>Ask about {cr ? `batch ${short}` : "your batches"} or any SOP</b><span>Answers come with the SOP passage they are based on.</span></div>
      </div>
      <div className="pane-intro-qs">{qs.map((q) => <button key={q} type="button" onClick={() => onAsk(q)}>{q}</button>)}</div>
    </div>
  );
}

function guessWork(q: string): string {
  if (/\b(batch|cr)[\s-]*\d{3,}|\bBATCH-\d{4}-\d+/i.test(q)) return "Looking up the batch in the MDM tool";
  if (/\b(pending|queue|my (batches|requests)|open|breach|overdue|sla of)\b/i.test(q)) return "Pulling your batches";
  return "Reading the SOPs";
}

/** Pane mode: the chat sits beside a batch in the Workspace (no history sidebar, no context panel). */
export type PaneProps = {
  cr?: string;                                              // the batch on screen, for the suggested questions
  type?: string;                                            // its change type label, e.g. "Bank details change"
  askRef: MutableRefObject<((text: string) => void) | null>;  // the Workspace asks through this
  onExpand: () => void;                                     // open this conversation full screen
  onAnswered?: () => void;                                  // an answer finished (it may have sent a reminder)
  newRef?: MutableRefObject<(() => void) | null>;           // the Workspace starts a fresh conversation through this
  dock?: Dock;                                              // where the Copilot window sits (Workspace)
  onDock?: (d: Dock) => void;
};
export type Dock = "side" | "wide" | "max" | "min";

const ago = (iso: string) => {
  const m = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  return m < 1 ? "just now" : m < 60 ? `${m} min ago` : m < 1440 ? `${Math.round(m / 60)} h ago` : new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short" });
};

/** Past conversations, in a small menu (the pane has no sidebar). */
function HistoryMenu({ threads, activeId, onOpen, onOpenMenu }: {
  threads: ThreadItem[]; activeId: string; onOpen: (id: string) => void; onOpenMenu: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const ref = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent | KeyboardEvent) => {
      if (e instanceof KeyboardEvent ? e.key === "Escape" : !ref.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close); document.addEventListener("keydown", close);
    return () => { document.removeEventListener("mousedown", close); document.removeEventListener("keydown", close); };
  }, [open]);
  const list = threads.filter((t) => !q || (t.title || "").toLowerCase().includes(q.toLowerCase())).slice(0, 20);
  return (
    <span className="hm" ref={ref}>
      <button type="button" className={`icon ${open ? "on" : ""}`} title="History" aria-label="History" aria-expanded={open}
        onClick={() => { if (!open) onOpenMenu(); setOpen((o) => !o); }}><History size={16} /></button>
      {open && (
        <div className="hm-menu">
          <div className="hm-head">Recent conversations</div>
          {threads.length > 5 && <input className="hm-search" autoFocus value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search conversations" />}
          <ul>
            {list.length === 0 && <li className="hm-empty">No conversations yet.</li>}
            {list.map((t) => (
              <li key={t.thread_id}>
                <button type="button" className={t.thread_id === activeId ? "on" : ""} onClick={() => { onOpen(t.thread_id); setOpen(false); }}>
                  <span>{t.title || "Untitled conversation"}</span><small>{ago(t.updated_at)} · {t.turns} question{t.turns === 1 ? "" : "s"}</small>
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}
    </span>
  );
}

export function Chat({ user, onSignOut, pane, initialThreadId, onThread }: {
  user: User; onSignOut: () => void; pane?: PaneProps; initialThreadId?: string | null; onThread?: (id: string) => void;
}) {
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
    const r = await backend<{ items?: ThreadItem[] }>("/api/threads");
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
    if (wasRunning.current && !running) { refreshThreads(); pane?.onAnswered?.(); }
    wasRunning.current = running;
  }, [running, refreshThreads]);

  const openThread = useCallback(async (id: string) => {
    if (id === threadId || running) return;
    const r = await backend<{ messages?: unknown[]; state?: ChatState; usage?: Usage }>(`/api/threads/${encodeURIComponent(id)}`);
    if (r.status !== 200) { refreshThreads(); return; }
    pending.current = { id, messages: r.body.messages || [], state: { ...(r.body.state || {}), usage: r.body.usage } };
    setThreadId(id);
  }, [threadId, running, user.email, refreshThreads]);
  const newChat = useCallback(() => { if (!running) setThreadId(newThreadId()); }, [running]);
  // the Workspace pane and the full chat share one conversation: open the one the other view was showing
  const opened = useRef(false);
  useEffect(() => {
    if (opened.current) return;
    opened.current = true;
    if (initialThreadId) openThread(initialThreadId);
  }, [initialThreadId, openThread]);

  const renameThread = useCallback(async (id: string, title: string) => {
    await backend(`/api/threads/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify({ title }) });
    refreshThreads();
  }, [user.email, refreshThreads]);
  const deleteThread = useCallback(async (id: string) => {
    await backend(`/api/threads/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (id === threadId) setThreadId(newThreadId());
    refreshThreads();
  }, [user.email, threadId, refreshThreads]);

  // ---- chips above the message box: the role's SOP starters on a new chat, then 3 follow-ups after each answer --------------------------------------------------------
  const state = (agent.state || {}) as ChatState;
  const messageCount = agent.messages.length;
  // only a conversation with messages is saved, so only that one is handed to the other view
  useEffect(() => { if (messageCount > 0) onThread?.(threadId); }, [threadId, messageCount, onThread]);
  const items: Suggestion[] = useMemo(() => {
    if (running) return [];
    if (messageCount === 0) return pane ? [] : SOP_CHIPS[user.role];   // a new chat on the full page: SOP starters
    return (state.followups?.items || []).slice(0, 3);
  }, [messageCount, running, state.followups, pane, user.role]);
  const send = useCallback(
    async (text: string) => {
      agent.addMessage({ id: `u_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`, role: "user", content: text });
      scrollChatToBottom();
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
      const r = await backend<Record<string, any>>(`/api/sources/${encodeURIComponent(chunkId)}`);
      setSource(r.status === 200 ? r.body : { error: "Source not available." });
    },
    [user.email],
  );
  const ctx = useMemo(() => ({ user, send, openSource }), [user, send, openSource]);
  const [voted, setVoted] = useState<string | null>(null);
  feedbackRef.current = (messageId, value) => {
    backend(`/api/threads/${encodeURIComponent(threadId)}/feedback`, { method: "POST", body: JSON.stringify({ message_id: messageId, value }) });
    setVoted(value === "up" ? "Thanks, glad it helped." : "Thanks. This answer is flagged for the MDM team to review.");
    setTimeout(() => setVoted(null), 3500);
  };
  // a [S1] chip in an answer opens that source: the answer's own sources card says which passage S1 is
  const onCite = useCallback((e: React.MouseEvent) => {
    const chip = (e.target as HTMLElement).closest<HTMLElement>(".cite");
    if (!chip) return;
    let el: Element | null = chip.closest(".copilotKitAssistantMessage");
    for (let n = 0; el && n < 12 && !el.classList.contains("copilotKitUserMessage"); n++, el = el.previousElementSibling) {
      const map = el.querySelector<HTMLElement>("[data-cites]")?.dataset.cites;
      const chunk = map ? (JSON.parse(map) as Record<string, string>)[chip.dataset.cite ?? ""] : undefined;
      if (chunk) { openSource(chunk); return; }
    }
  }, [openSource]);
  // the batch this conversation is about: the newest status / checklist card, for the context panel
  const focus: Focus = useMemo(() => {
    const blocks: Record<string, any>[] = [];
    for (const m of agent.messages as { role: string; content?: unknown }[]) {
      if (m.role !== "tool") continue;
      const ui = safeParse<{ ui?: Record<string, any> }>(m.content)?.ui;
      if (ui && (ui.type === "status_timeline" || ui.type === "missing_items")) blocks.push(ui);
    }
    const last = blocks[blocks.length - 1];
    if (!last) return null;
    const same = blocks.filter((b) => b.cr_id === last.cr_id);
    return { timeline: [...same].reverse().find((b) => b.type === "status_timeline"),
             missing: [...same].reverse().find((b) => b.type === "missing_items") };
  }, [agent.messages, messageCount, running]);
  const [railOpen, setRailOpen] = useState(() => localStorage.getItem("mdm.rail") !== "off");
  const toggleRail = (on: boolean) => { setRailOpen(on); localStorage.setItem("mdm.rail", on ? "on" : "off"); };
  const [railPeek, setRailPeek] = useState(false);          // narrow screens: the panel slides over the chat
  const focusId: string | undefined = focus?.timeline?.cr_id ?? focus?.missing?.cr_id;
  if (pane) {
    pane.askRef.current = (t: string) => { if (!running) send(t); };
    if (pane.newRef) pane.newRef.current = () => { if (messageCount > 0) newChat(); };
  }
  const chips = useMemo(() => ({ items, onPick: (t: string) => { if (!running) send(t); } }), [items, running, send]);

  return (
    <AppContext.Provider value={ctx}>
      <main className={pane ? "main pane" : "main"}>
        {!pane && <Sidebar threads={threads} activeId={threadId} collapsed={collapsed} busy={running}
          onToggle={() => setCollapsed((c) => !c)} onNew={newChat} onOpen={openThread}
          onRename={renameThread} onDelete={deleteThread} user={user} onSignOut={onSignOut} />}
        <section className="chat">
          <div className="chat-col">
            <div className="chat-bar">
              <span className="chat-title">{pane ? <><Sparkles size={14} /> Copilot</> : threads.find((t) => t.thread_id === threadId)?.title || "New chat"}</span>
              {pane && (
                <span className="chat-bar-right pane-ctl">
                  <HistoryMenu threads={threads} activeId={threadId} onOpen={openThread} onOpenMenu={refreshThreads} />
                  <button type="button" className="icon" onClick={newChat} title="New chat" aria-label="New chat" disabled={running}><MessageSquarePlus size={16} /></button>
                  {pane.onDock && <>
                    <span className="dock-seg" role="group" aria-label="Copilot position">
                      <button type="button" className={pane.dock === "wide" ? "on" : ""} onClick={() => pane.onDock!("wide")} title="Wide: grow to the left" aria-label="Wide panel"><PanelLeft size={15} /></button>
                      <button type="button" className={pane.dock === "side" ? "on" : ""} onClick={() => pane.onDock!("side")} title="Side panel" aria-label="Side panel"><PanelRight size={15} /></button>
                      <button type="button" className={pane.dock === "max" ? "on" : ""} onClick={() => pane.onDock!("max")} title={pane.dock === "max" ? "Restore" : "Maximise"} aria-label="Maximise">
                        {pane.dock === "max" ? <Minimize2 size={15} /> : <Maximize2 size={15} />}</button>
                    </span>
                    <button type="button" className="icon" onClick={() => pane.onDock!("min")} title="Minimise" aria-label="Minimise"><X size={16} /></button>
                  </>}
                </span>
              )}
              {!pane && (
              <span className="chat-bar-right">
                <span className="scope-pill" title="Answers about batches only ever include what your role may see"><ShieldCheck size={13} />{SCOPE_NOTE[user.role]}</span>
                <CostPill usage={messageCount ? state.usage : undefined} running={running} />
                {messageCount > 0 && (
                  <button type="button" className="rail-peek-btn" onClick={() => setRailPeek((v) => !v)} title="Batch file, your queue and quick rules">
                    <PanelRightOpen size={14} /> {focusId ? <>Batch file <b>#{focusId.replace(/^BATCH-\d{4}-/, "")}</b></> : "Queue & rules"}
                  </button>
                )}
                {!railOpen && messageCount > 0 && <button type="button" className="icon rail-open" onClick={() => toggleRail(true)} title="Show the context panel"><PanelRightOpen size={16} /></button>}
              </span>
              )}
            </div>
            <div className="chat-stage" onClick={onCite}>
            {voted && <div className="toast" role="status">{voted}</div>}
            {messageCount === 0 && !running && (pane ? <PaneIntro user={user} cr={pane.cr} type={pane.type} onAsk={send} /> : <Welcome user={user} onAsk={send} />)}
            {running && agent.messages[agent.messages.length - 1]?.role === "user" && (
              <div className="thinking"><span className="msg-avatar" aria-hidden="true" /><Working text={guessWork(String(agent.messages[agent.messages.length - 1]?.content ?? ""))} /></div>
            )}
            <ChipsContext.Provider value={chips}>
            <CopilotChat
              agentId={AGENT_ID}
              threadId={threadId}
              className="chat-inner"
              messageView={(running ? MESSAGE_VIEW_RUNNING : MESSAGE_VIEW) as never}
              labels={{
                chatInputPlaceholder: "Ask about an SOP, or a batch (e.g. batch 3872)…",
                welcomeMessageText: `Hi ${user.name.split(" ")[0]} — ask me about vendor master SOPs or your batches.`,
              } as never}
              input={InputWithChips as never}
            />
            </ChipsContext.Provider>
            </div>
          </div>
        </section>
        {!pane && (railOpen || railPeek) && messageCount > 0 && (
          <ContextRail user={user} focus={focus} running={running} peek={railPeek}
            onAsk={(t) => { if (!running) { setRailPeek(false); send(t); } }}
            onClose={() => (railPeek ? setRailPeek(false) : toggleRail(false))} />
        )}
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
