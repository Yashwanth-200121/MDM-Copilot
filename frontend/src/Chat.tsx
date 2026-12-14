import { useCallback, useEffect, useMemo, useState } from "react";
import { CopilotChat, useAgent, useConfigureSuggestions, useCopilotKit, useRenderTool } from "@copilotkit/react-core/v2";
import { X } from "lucide-react";
import { AGENT_ID, backend, safeParse } from "./lib/api";
import type { DevUser } from "./lib/api";
import { AppContext } from "./lib/context";
import { Block } from "./blocks/Blocks";

const SUGGESTIONS: Record<DevUser["role"], string[]> = {
  requester: ["What's pending?", "Where is batch 3872?", "Is anything missing in my draft?", "Who approves a bank details change for an MSME vendor above ₹50 lakh?",
    "Which documents does a new MSME vendor need?", "Can I submit a new vendor without a GST certificate?"],
  approver: ["What's pending with me?", "Can I delegate my approvals while on leave?", "Who approves a legal name change?"],
  mdm_team: ["Show the MDM queue", "What are the rejection reason codes?", "How must an unmasked Aadhaar copy be handled?"],
};

type ToolProps = { name: string; status: string; result?: string };

function ToolCard({ name, status, result }: ToolProps) {
  if (status !== "complete") return <div className="card skeleton">{name === "sop_search" ? "Searching the SOPs…" : "Working…"}</div>;
  const parsed = safeParse<{ ok?: boolean; ui?: Record<string, unknown> }>(result);
  if (!parsed?.ui) return null;
  return <Block ui={parsed.ui} />;
}

export function Chat({ user }: { user: DevUser }) {
  const { agent } = useAgent({ agentId: AGENT_ID });
  const { copilotkit } = useCopilotKit();
  const [source, setSource] = useState<Record<string, any> | null>(null);

  useRenderTool({ name: "*", render: (p: ToolProps) => <ToolCard {...p} /> }, []);
  useConfigureSuggestions(
    { suggestions: SUGGESTIONS[user.role].map((q) => ({ title: q, message: q })), available: "before-first-message" } as never,
    [user.role],
  );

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
  useEffect(() => setSource(null), [user.email]);

  return (
    <AppContext.Provider value={ctx}>
      <main className="main">
        <section className="chat">
          <CopilotChat
            agentId={AGENT_ID}
            className="chat-inner"
            labels={{
              chatInputPlaceholder: "Ask about an SOP, or a batch (e.g. batch 3872)…",
              welcomeMessageText: `Hi ${user.name.split(" ")[0]} — ask me about vendor master SOPs or your change requests.`,
            } as never}
          />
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
            {source.error ? <div className="muted">{source.error}</div> : <pre className="passage">{source.content}</pre>}
            {source.file_name && <div className="source-line">File: {source.file_name}</div>}
          </aside>
        )}
      </main>
    </AppContext.Provider>
  );
}
