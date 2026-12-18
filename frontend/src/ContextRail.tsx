// Right-hand panel beside the chat. What the MDM team keeps looking up while they work, one glance away:
//   This batch  the batch file, i.e. what the chat answers never show: other open batches on the same vendor,
//               the SOP rule's notes, the vendor record, every document on file, who an escalation goes to
//   Queue       live numbers and the most urgent batches for this role (same data as the home screen)
//   Rules       the rules this role quotes most, each one click away as a cited answer
// Every button asks a question in the chat, so answers stay cited and role-scoped. No extra model calls.
import { useEffect, useState } from "react";
import { AlertTriangle, BookOpen, Building2, CheckCircle2, ChevronRight, Clock3, FileText, FileWarning, History, ListChecks,
  RefreshCw, ShieldAlert, Users, X } from "lucide-react";
import { backend } from "./lib/api";
import type { User } from "./lib/api";

type Any = Record<string, any>;
export type Focus = { timeline?: Any; missing?: Any } | null;
type Overview = { tiles: Any[]; attention: Any[]; attention_total: number; as_of: string };

const RULE_QUESTIONS: Record<User["role"], string[]> = {
  mdm_team: ["What are the send-back reason codes?", "How is a new bank account verified?", "How must an unmasked Aadhaar copy be handled?",
    "What is the SLA for each approval step?", "When can a batch be escalated?", "What are the duplicate check rules?"],
  approver: ["Can I delegate my approvals while on leave?", "What is the SLA for each approval step?", "What are the rejection reason codes?",
    "Who approves a bank details change above ₹50 lakh?", "When can a batch be escalated?"],
  requester: ["Which documents does a new MSME vendor need?", "How many days do I have to resubmit a sent-back batch?",
    "Can I submit a new vendor without a GST certificate?", "When can I escalate a pending batch?", "What is the end-to-end SLA for a batch?"],
};

const SLA_TONE: Record<string, string> = { breached: "red", missed: "red", at_risk: "amber", on_track: "green", met: "green", paused: "grey" };
const DOC_LABEL: Record<string, string> = { attached: "on file", expired: "expired", deleted_unmasked: "deleted (unmasked)", missing: "not uploaded" };
export type Ctx = {
  vendor: { source: string; rows: { label: string; value: string }[] };
  documents: { name: string; status: string }[];
  related: { cr_id: string; type: string; status: string; open: boolean; same_type: boolean }[];
  people: { role: string; name: string; note?: string | null }[];
  rule: { notes: string; delegation: string; not_delegable: string[]; footnotes: string[]; source: string } | null;
};

// The batch file: what the chat answers never show. The chat card already has the route, SLA clocks and what to fix,
// so none of that is repeated here; only a one-line header says which batch is pinned.
function BatchTab({ focus, onAsk }: { focus: Focus; onAsk: (t: string) => void }) {
  const tl = focus?.timeline;
  const mi = focus?.missing;
  const cid: string | undefined = tl?.cr_id ?? mi?.cr_id;
  const [ctx, setCtx] = useState<Ctx | null>(null);
  useEffect(() => {
    setCtx(null);
    if (!cid) return;
    backend<Ctx>(`/api/batches/${encodeURIComponent(cid)}/context`).then((r) => { if (r.status === 200) setCtx(r.body); });
  }, [cid]);

  if (!cid) {
    return (
      <div className="rail-empty">
        <ListChecks size={22} />
        <p>Ask about a batch (for example <b>batch 3872</b>). Its file opens here: the vendor record, documents on file,
          other batches on the same vendor and the SOP rule behind it.</p>
      </div>
    );
  }
  const title = String(tl?.title ?? "");
  const sla = tl?.sla;
  const acts = (tl?.actions ?? []) as Any[];
  const remind = acts.find((a) => a.kind === "remind");
  const escalate = acts.find((a) => a.kind === "escalate");

  return (
    <div className="rail-batch">
      <div className="rail-batch-head">
        <div className="rail-id">{cid}</div>
        {tl ? <div className="rail-title">{title.split(" — ").slice(1).join(" — ") || title}</div> : null}
        <div className="rail-sub">
          {tl ? `${title.split(" — ")[0]} · ${tl.vendor_type} · ${tl.spend_band}` : "Checklist only. "}
          {!tl && <button type="button" className="linkish" onClick={() => onAsk(`Where is ${cid}?`)}>Load its status</button>}
        </div>
        {sla && <div className={`rail-sla ${SLA_TONE[sla.status] ?? "grey"}`}><Clock3 size={12} /> {sla.label}{sla.step?.text ? ` · step ${sla.step.text}` : ""}</div>}
      </div>

      {!ctx ? <div className="rail-empty"><RefreshCw size={16} className="spin" /></div> : (
        <BatchFile ctx={ctx} mi={mi} cid={cid} onAsk={onAsk} />
      )}

      <section className="rail-sec">
        <h4>Next</h4>
        <div className="rail-actions">
          {remind?.enabled && <button type="button" onClick={() => onAsk(`Remind the approver of ${cid}`)}>Send reminder</button>}
          {escalate?.enabled && <button type="button" onClick={() => onAsk(`Escalate ${cid}`)}><ShieldAlert size={13} /> Escalate</button>}
          {!mi && <button type="button" onClick={() => onAsk(`What's missing in ${cid}?`)}>What's missing?</button>}
          <button type="button" onClick={() => onAsk(`Where is ${cid}?`)}>Refresh status</button>
        </div>
      </section>
    </div>
  );
}


/** The batch file sections (no fetching): conflicts, SOP rule, vendor record, documents, people, vendor history.
 *  Used by the side panel and by the Workspace batch page. */
export function BatchFile({ ctx, mi, cid, onAsk }: { ctx: Ctx; mi?: Any; cid: string; onAsk: (t: string) => void }) {
  const conflicts = ctx.related.filter((r) => r.open);
  // uploaded files from the batch, plus the required ones never uploaded (known once the checklist has run)
  const docs = [...ctx.documents, ...((mi?.missing_docs ?? []) as Any[]).map((d) => ({ name: String(d.doc), status: "missing" }))];
  const badDocs = docs.filter((d) => d.status !== "attached").length;
  return (
    <>
      {conflicts.length > 0 && (
        <div className="rail-alert">
          <AlertTriangle size={14} />
          <div>
            <b>{conflicts.length === 1 ? "Another open batch" : `${conflicts.length} other open batches`} on this vendor</b>
            {conflicts.map((r) => (
              <button key={r.cr_id} type="button" className="linkish" onClick={() => onAsk(`Where is ${r.cr_id}?`)}>
                {r.cr_id.replace("BATCH-2026-", "#")} {r.type} ({r.status.replace("_", " ")}){r.same_type ? " · same change" : ""}
              </button>
            ))}
          </div>
        </div>
      )}

      {ctx.rule && (
        <section className="rail-sec rail-rule">
          <h4><BookOpen size={13} /> What the SOP says for this batch</h4>
          {ctx.rule.notes && <p>{ctx.rule.notes}</p>}
          <p className="rail-note">Delegation: {ctx.rule.delegation}</p>
          <div className="rail-cite">{ctx.rule.source}</div>
        </section>
      )}

      {ctx.vendor.rows.length > 0 && (
        <section className="rail-sec">
          <h4><Building2 size={13} /> Vendor record</h4>
          <dl className="rail-kv">
            {ctx.vendor.rows.map((r) => <div key={r.label}><dt>{r.label}</dt><dd>{r.value}</dd></div>)}
          </dl>
          <p className="rail-note">{ctx.vendor.source} · masked as per SOP-MDM-008</p>
        </section>
      )}

      {docs.length > 0 && (
        <section className="rail-sec">
          <h4><FileText size={13} /> Documents <em className={badDocs ? "" : "ok"}>{docs.length - badDocs}/{docs.length} OK</em></h4>
          <ul className="rail-docs">
            {docs.map((d) => (
              <li key={d.name} className={d.status}>
                {d.status === "attached" ? <CheckCircle2 size={13} /> : <FileWarning size={13} />}
                <span>{d.name}</span><em>{DOC_LABEL[d.status] ?? d.status}</em>
              </li>
            ))}
          </ul>
          {!mi && <p className="rail-note">Uploaded files only. <button type="button" className="linkish" onClick={() => onAsk(`What's missing in ${cid}?`)}>Check against the SOP</button></p>}
        </section>
      )}

      <section className="rail-sec">
        <h4><Users size={13} /> People</h4>
        <dl className="rail-kv">
          {ctx.people.map((x) => <div key={x.role}><dt>{x.role}</dt><dd>{x.name}{x.note ? <small>{x.note}</small> : null}</dd></div>)}
        </dl>
      </section>

      {ctx.related.length > 0 && (
        <section className="rail-sec">
          <h4><History size={13} /> Vendor history</h4>
          <ul className="rail-related">
            {ctx.related.map((r) => (
              <li key={r.cr_id}><button type="button" onClick={() => onAsk(`Where is ${r.cr_id}?`)}>
                <span>{r.type}</span><em className={r.open ? "open" : ""}>{r.status.replace("_", " ")}</em><small>{r.cr_id.replace("BATCH-2026-", "#")}</small>
              </button></li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}

function QueueTab({ user, data, onAsk, reload }: { user: User; data: Overview | null; onAsk: (t: string) => void; reload: () => void }) {
  if (!data) return <div className="rail-empty"><RefreshCw size={18} className="spin" /><p>Loading your queue…</p></div>;
  return (
    <div>
      <div className="rail-tiles">
        {data.tiles.map((t) => (
          <button key={t.key} type="button" className={`rail-tile ${t.tone} k-${t.key}`} onClick={() => onAsk(t.ask)} title={t.sub}>
            <b>{t.value}</b><span>{t.label}</span>
          </button>
        ))}
      </div>
      <div className="rail-list-head">
        <h4>{user.role === "mdm_team" ? "MDM queue, most urgent first" : user.role === "approver" ? "Your approval queue" : "Needs your attention"}</h4>
        <button type="button" className="icon" onClick={reload} title="Refresh"><RefreshCw size={13} /></button>
      </div>
      <ul className="rail-queue">
        {data.attention.map((a) => (
          <li key={a.cr_id}>
            <button type="button" onClick={() => onAsk(a.actions[0]?.ask ?? `Where is ${a.cr_id}?`)}>
              <span className={`dot ${a.tone}`} />
              <span className="rail-q-main"><b>{a.vendor}</b><span>{a.cr_id.replace("BATCH-2026-", "#")} · {a.type}</span></span>
              <span className={`rail-q-why ${a.tone}`}>{String(a.reason).replace(/ · with .*/, "").replace(/^SLA breached /, "")}</span>
              <ChevronRight size={14} />
            </button>
          </li>
        ))}
      </ul>
      {data.attention_total > data.attention.length && (
        <button type="button" className="rail-more" onClick={() => onAsk(data.tiles[0]?.ask)}>See all {data.attention_total}</button>
      )}
    </div>
  );
}

export function ContextRail({ user, focus, running, peek, onAsk, onClose }: {
  user: User; focus: Focus; running: boolean; peek?: boolean; onAsk: (t: string) => void; onClose: () => void;
}) {
  const [tab, setTab] = useState<"batch" | "queue" | "rules">(focus?.timeline ? "batch" : "queue");
  const [data, setData] = useState<Overview | null>(null);
  const load = () => backend<Overview>("/api/overview").then((r) => { if (r.status === 200 && r.body.tiles) setData(r.body); });
  useEffect(() => { if (!running) load(); }, [running, user.email]);          // fresh numbers after every answer
  useEffect(() => { if (focus?.timeline?.cr_id) setTab("batch"); }, [focus?.timeline?.cr_id]);

  return (
    <aside className={`rail${peek ? " peek" : ""}`} aria-label="Context">
      <div className="rail-tabs" role="tablist">
        <button role="tab" aria-selected={tab === "batch"} className={tab === "batch" ? "on" : ""} onClick={() => setTab("batch")}>
          This batch
        </button>
        <button role="tab" aria-selected={tab === "queue"} className={tab === "queue" ? "on" : ""} onClick={() => setTab("queue")}>
          Queue{data ? <em>{data.attention_total}</em> : null}
        </button>
        <button role="tab" aria-selected={tab === "rules"} className={tab === "rules" ? "on" : ""} onClick={() => setTab("rules")}>Rules</button>
        <button className="icon rail-close" onClick={onClose} title="Hide panel"><X size={15} /></button>
      </div>
      <div className="rail-body">
        {tab === "batch" && <BatchTab focus={focus} onAsk={onAsk} />}
        {tab === "queue" && <QueueTab user={user} data={data} onAsk={onAsk} reload={load} />}
        {tab === "rules" && (
          <div>
            <p className="rail-note">The rules you quote most. Each answer comes back cited to the SOP.</p>
            <ul className="rail-rules">
              {RULE_QUESTIONS[user.role].map((q) => (
                <li key={q}><button type="button" onClick={() => onAsk(q)}><BookOpen size={13} />{q}<ChevronRight size={14} /></button></li>
              ))}
            </ul>
            {user.role === "mdm_team" && (
              <p className="rail-note"><AlertTriangle size={12} /> Validator and Uploader of one batch must be different people (SOP-MDM-005 Table 5-1).</p>
            )}
          </div>
        )}
      </div>
    </aside>
  );
}
