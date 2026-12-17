// Home screen of an empty chat: a calm, role-specific summary built from live data (GET /api/overview).
// Business goals behind each part (README §1):
//   stats strip  -> SLA compliance, approver throughput, fewer send-backs, at a glance
//   most urgent  -> what to do next, one click to open it
//   SOP chips    -> get the rules right before submitting or deciding
// Every click asks a question in the chat, so the answer comes with its card, sources and follow-ups.
// CopilotKit's own welcome screen is hidden whenever a threadId is passed (we always pass one, for saved chats).
import { useEffect, useState } from "react";
import { ChevronRight, RefreshCw } from "lucide-react";
import { backend } from "./lib/api";
import type { User } from "./lib/api";

type Tile = { key: string; label: string; value: number; unit?: string; sub: string; tone: string; ask: string };
type Item = { cr_id: string; vendor: string; type: string; reason: string; tone: string; actions: { label: string; ask: string }[] };
type Overview = { tiles: Tile[]; attention: Item[]; attention_total: number; as_of: string };

// Starter questions for a new chat: shown as small chips above the message box (short label, full question sent).
export const SOP_CHIPS: Record<User["role"], { title: string; message: string }[]> = {
  requester: [
    { title: "New MSME vendor documents", message: "Which documents does a new MSME vendor need?" },
    { title: "Bank change above ₹50 lakh", message: "Who approves a bank details change above ₹50 lakh?" },
    { title: "Submit without GST?", message: "Can I submit a new vendor without a GST certificate?" },
    { title: "Resubmit deadline", message: "How many days do I have to resubmit a sent-back batch?" },
  ],
  approver: [
    { title: "Delegate while on leave", message: "Can I delegate my approvals while on leave?" },
    { title: "Legal name change", message: "Who approves a legal name change?" },
    { title: "Rejection codes", message: "What are the rejection reason codes?" },
  ],
  mdm_team: [
    { title: "Unmasked Aadhaar", message: "How must an unmasked Aadhaar copy be handled?" },
    { title: "Verify a bank account", message: "How is a new bank account verified?" },
    { title: "Rejection codes", message: "What are the rejection reason codes?" },
  ],
};

function greeting(iso?: string) {
  const h = iso ? new Date(iso).getHours() : new Date().getHours();
  return h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
}

/** One sentence that says what matters most, from the same numbers as the stats. */
function headline(role: User["role"], t: Record<string, Tile>): string {
  const n = (k: string) => t[k]?.value ?? 0;
  const late = n("sla") ? `, ${n("sla")} past SLA` : "";
  if (role === "approver") return n("waiting") ? `${n("waiting")} batch${n("waiting") === 1 ? " is" : "es are"} waiting on you${late}.` : "Nothing is waiting on you.";
  if (role === "mdm_team") return `${n("queue")} batch${n("queue") === 1 ? "" : "es"} in the MDM queue${late}.`;
  const todo = n("sent_back") + n("drafts");
  return todo ? `${todo} batch${todo === 1 ? " needs" : "es need"} your fix before they can move on.` : `${n("in_progress")} batches in progress${late}.`;
}

export function Welcome({ user, onAsk }: { user: User; onAsk: (text: string) => void }) {
  const [data, setData] = useState<Overview | null>(null);
  const [state, setState] = useState<"loading" | "ok" | "error">("loading");
  const load = async () => {
    setState("loading");
    const r = await backend<Overview>("/api/overview");
    if (r.status === 200 && r.body.tiles) { setData(r.body); setState("ok"); } else setState("error");
  };
  useEffect(() => { load(); }, [user.email]);
  const tiles = Object.fromEntries((data?.tiles ?? []).map((t) => [t.key, t]));

  return (
    <div className="welcome">
      <div className="home">
        <header className="home-head">
          <h2>{greeting(data?.as_of)}, {user.name.split(" ")[0]}</h2>
          <p>
            {state === "ok" ? headline(user.role, tiles) : state === "error" ? "Your overview isn't available right now. You can still ask anything." : "Loading your batches…"}
            {state !== "loading" && (
              <button type="button" className="home-refresh" onClick={load} aria-label="Refresh" title="Refresh"><RefreshCw size={13} /></button>
            )}
          </p>
        </header>

        {state !== "error" && (
          <div className="stats">
            {(data?.tiles ?? [null, null, null, null]).map((t, i) => t ? (
              <button key={t.key} type="button" className={`stat ${t.tone} k-${t.key}`} onClick={() => onAsk(t.ask)} title={t.sub}>
                <span className="stat-value">{t.value}{t.unit && <small> {t.unit === "working days" ? "days" : t.unit}</small>}</span>
                <span className="stat-label">{t.label}</span>
              </button>
            ) : <div key={i} className="stat skeleton" />)}
          </div>
        )}

        {data && data.attention.length > 0 && (
          <section className="urgent">
            <h3>Most urgent{data.attention_total > data.attention.length ? <span> · {data.attention.length} of {data.attention_total}</span> : null}</h3>
            <ul>
              {data.attention.map((it) => {
                const [open, ...more] = it.actions;
                const tone = /^sent back/i.test(it.reason) ? "violet" : it.tone;   // same colours as the Workspace
                return (
                  <li key={it.cr_id} className="urgent-row" onClick={() => onAsk(open.ask)} role="button" tabIndex={0}
                    onKeyDown={(e) => { if (e.key === "Enter") onAsk(open.ask); }}>
                    <span className={`dot ${tone}`} aria-hidden="true" />
                    <span className="urgent-main">
                      <span className="urgent-vendor">{it.vendor}</span>
                      <span className="urgent-meta">{it.cr_id} · {it.type}</span>
                    </span>
                    <span className={`urgent-reason ${tone}`}>{it.reason.replace(/ · with .*/, "")}</span>
                    {more.map((a) => (
                      <button key={a.label} type="button" className="urgent-action"
                        onClick={(e) => { e.stopPropagation(); onAsk(a.ask); }}>{a.label}</button>
                    ))}
                    <ChevronRight size={16} className="urgent-chev" />
                  </li>
                );
              })}
            </ul>
          </section>
        )}
        {data && data.attention.length === 0 && <p className="home-clear">Nothing urgent right now.</p>}

      </div>
    </div>
  );
}
