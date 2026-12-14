// Cost of the last answer (₹, tokens, time) with the whole chat's total; hover for the breakdown.
import { Coins, IndianRupee, Timer } from "lucide-react";

export type Usage = {
  turn?: {
    chat_model?: string; prompt_tokens?: number; cached_tokens?: number; completion_tokens?: number; embed_tokens?: number;
    model_calls?: number; total_tokens?: number; cost_inr?: number; cost_usd?: number; first_token_ms?: number | null; total_ms?: number;
  } | null;
  session?: { turns?: number; total_tokens?: number; cost_inr?: number; cost_usd?: number } | null;
};

const inr = (v?: number) => (v == null ? "₹0.00" : v < 0.01 && v > 0 ? `₹${v.toFixed(4)}` : `₹${v.toFixed(2)}`);
const num = (v?: number) => (v ?? 0).toLocaleString("en-IN");
const secs = (ms?: number | null) => (ms == null ? "–" : ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`);

export function CostPill({ usage, running }: { usage?: Usage; running: boolean }) {
  const t = usage?.turn;
  const s = usage?.session;
  if (!t) return <span className="cost-pill muted" title="Cost appears after the first answer">₹ –</span>;
  const tip = [
    `This answer: ${inr(t.cost_inr)} ($${(t.cost_usd ?? 0).toFixed(6)})`,
    t.model_calls ? `Model: ${t.chat_model} · ${t.model_calls} call${t.model_calls === 1 ? "" : "s"}` : "No language-model call (answered from the data)",
    `Tokens: ${num(t.prompt_tokens)} in (${num(t.cached_tokens)} cached) · ${num(t.completion_tokens)} out · ${num(t.embed_tokens)} embedding`,
    `Time: first words ${secs(t.first_token_ms)} · total ${secs(t.total_ms)}`,
    s ? `This chat: ${inr(s.cost_inr)} over ${s.turns} question${s.turns === 1 ? "" : "s"} · ${num(s.total_tokens)} tokens` : "",
  ].filter(Boolean).join("\n");
  return (
    <span className={`cost-pill ${running ? "dim" : ""}`} title={tip}>
      <span><IndianRupee size={12} /> {inr(t.cost_inr).slice(1)}</span>
      <span><Coins size={12} /> {num(t.total_tokens)}</span>
      <span><Timer size={12} /> {secs(t.total_ms)}</span>
      {s && <span className="cost-session">chat {inr(s.cost_inr)}</span>}
    </span>
  );
}
