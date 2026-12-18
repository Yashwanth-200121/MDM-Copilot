// The signed-in app: a work surface with the Copilot beside it, instead of a chat app with panels around it.
//   Top bar     Welspun logo, app name, Workspace / Ask Copilot switch, role scope, user menu
//   Workspace   worklist (left) · the selected batch's page (centre) · Copilot pane (right)
//   Ask Copilot the full-screen chat with history (the same conversation the pane was showing)
//   Review      MDM team only: rated answers waiting for approval (Review.tsx)
//   SOP library MDM team only: add / update / remove SOP documents and their sources while the app runs (Library.tsx)
// Batch data comes from /api/batches and /api/batches/{id}: the same role-scoped data the chat tools use, no LLM.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, Bell, BookOpen, Check, Library, CheckCircle2, ChevronDown, ClipboardCheck, Clock3, FileText, FileWarning, LayoutGrid, MessagesSquare,
  RefreshCw, Search, ShieldAlert, ShieldCheck, Sparkles, Undo2, X } from "lucide-react";
import { backend } from "./lib/api";
import type { User } from "./lib/api";
import { AppContext } from "./lib/context";
import type { Ctx } from "./ContextRail";
import { Chat, type Dock } from "./Chat";
import { UserMenu } from "./UserMenu";
import { ThemeMenu } from "./ThemeMenu";
import { Passage } from "./Passage";
import { ReviewPage } from "./Review";
import { LibraryPage } from "./Library";

type Any = Record<string, any>;
type Row = { cr_id: string; type: string; vendor: string; status: string; with: string | null; step: string | null;
  pending_working_days: number | null; sla: { status: string; label: string; text: string; pct?: number } | null;
  requester: string; created: string };
type Page = { cr_id: string; lead: string; timeline: Any; missing: Any; context: Ctx };

const SCOPE: Record<User["role"], string> = {
  requester: "Requester view · your batches", approver: "Approver view · routed to you", mdm_team: "MDM team view · your batches",
};
// Two lists for every role, both only the batches this person is part of (the backend applies the role scope).
const TABS = [{ key: "all", label: "All" }, { key: "pending_with_me", label: "Pending with me" }] as const;
type TabKey = (typeof TABS)[number]["key"];
const STATUSES = [
  { key: "any", label: "All statuses", tone: "brand" }, { key: "on_track", label: "On track", tone: "green" },
  { key: "at_risk", label: "At risk", tone: "amber" }, { key: "breached", label: "Breached", tone: "red" },
  { key: "sent_back", label: "Sent back", tone: "violet" }, { key: "closed", label: "Closed", tone: "grey" },
];
const RANK: Record<string, number> = { breached: 0, at_risk: 1, sent_back: 2, on_track: 3, closed: 5 };
const rowKey = (r: Row) => (r.status === "sent_back" ? "sent_back" : r.status === "in_approval"
  ? (r.sla?.status === "breached" || r.sla?.status === "at_risk" ? r.sla.status : "on_track") : "closed");
const tone = (k: string) => (k === "breached" ? "red" : k === "at_risk" ? "amber" : k === "sent_back" ? "violet" : k === "on_track" ? "green" : "grey");
const STATUS: Record<string, string> = { in_approval: "In approval", sent_back: "Sent back", draft: "Draft", closed: "Closed", rejected: "Rejected", withdrawn: "Withdrawn" };
const short = (id: string) => id.replace(/^BATCH-\d{4}-/, "#");

function bold(s: string) {                       // the lead sentence uses **bold** and *italics* only
  return s.split(/(\*\*[^*]+\*\*|\*[^*]+\*)/g).map((p, i) =>
    p.startsWith("**") ? <b key={i}>{p.slice(2, -2)}</b> : p.startsWith("*") ? <i key={i}>{p.slice(1, -1)}</i> : p);
}

function StatusMenu({ value, counts, onChange }: { value: string; counts: Record<string, number>; onChange: (k: string) => void }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent | KeyboardEvent) => {
      if (e instanceof KeyboardEvent ? e.key === "Escape" : !ref.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close); document.addEventListener("keydown", close);
    return () => { document.removeEventListener("mousedown", close); document.removeEventListener("keydown", close); };
  }, [open]);
  const cur = STATUSES.find((x) => x.key === value) ?? STATUSES[0];
  return (
    <div className="sm" ref={ref}>
      <button className={`sm-btn ${value !== "any" ? "set" : ""}`} onClick={() => setOpen((o) => !o)} aria-haspopup="listbox" aria-expanded={open}>
        <span className={`sm-dot ${cur.tone}`} />{value === "any" ? "Status" : cur.label}<em>{counts[value] ?? 0}</em><ChevronDown size={13} className={open ? "up" : ""} />
      </button>
      {open && (
        <ul className="sm-menu" role="listbox">
          {STATUSES.map((x) => (
            <li key={x.key}>
              <button role="option" aria-selected={value === x.key} className={value === x.key ? "on" : ""} disabled={x.key !== "any" && !counts[x.key]}
                onClick={() => { onChange(x.key); setOpen(false); }}>
                <span className={`sm-dot ${x.tone}`} />{x.label}<em>{counts[x.key] ?? 0}</em>{value === x.key && <Check size={13} />}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function Worklist({ user, selected, onSelect, reloadKey }: { user: User; selected: string | null; onSelect: (id: string, type?: string) => void; reloadKey: number }) {
  const [tab, setTab] = useState<TabKey>(() => (user.role === "requester" ? "all" : "pending_with_me"));
  const [lists, setLists] = useState<Record<TabKey, Row[] | null>>({ all: null, pending_with_me: null });
  const [status, setStatus] = useState("any");
  const [q, setQ] = useState("");
  const [spin, setSpin] = useState(false);
  const load = useCallback(() => {
    setSpin(true);
    Promise.all(TABS.map((t) => backend<{ rows: Row[] }>(`/api/batches?mode=${t.key}`)))
      .then(([a, p]) => setLists({ all: a.status === 200 ? a.body.rows : [], pending_with_me: p.status === 200 ? p.body.rows : [] }))
      .finally(() => setTimeout(() => setSpin(false), 300));
  }, []);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { if (reloadKey) load(); }, [reloadKey]);            // after an approve / a Copilot answer
  const rows = lists[tab];

  const counts = useMemo(() => {
    const c: Record<string, number> = { any: rows?.length ?? 0 };
    for (const r of rows ?? []) c[rowKey(r)] = (c[rowKey(r)] ?? 0) + 1;
    return c;
  }, [rows]);
  const shown = useMemo(() => {
    const t = q.trim().toLowerCase();
    return (rows ?? [])
      .filter((r) => status === "any" || rowKey(r) === status)
      .filter((r) => !t || `${r.cr_id} ${r.vendor} ${r.type} ${r.with ?? ""}`.toLowerCase().includes(t))
      .sort((a, b) => (RANK[rowKey(a)] ?? 9) - (RANK[rowKey(b)] ?? 9) || (b.sla?.pct ?? 0) - (a.sla?.pct ?? 0));
  }, [rows, status, q]);
  // open the most urgent batch when nothing is selected yet
  useEffect(() => { if (!selected && shown[0]) onSelect(shown[0].cr_id, shown[0].type); }, [selected, shown, onSelect]);
  const bar = STATUSES.slice(1).filter((x) => counts[x.key]);

  return (
    <aside className="wl">
      <div className="wl-tabs" role="tablist">
        {TABS.map((t) => (
          <button key={t.key} role="tab" aria-selected={tab === t.key} className={tab === t.key ? "on" : ""}
            onClick={() => { setTab(t.key); setStatus("any"); }}>
            {t.label}<em className={t.key === "pending_with_me" && lists.pending_with_me?.length ? "hot" : ""}>{lists[t.key]?.length ?? "·"}</em>
          </button>
        ))}
        <button className={`icon wl-refresh ${spin ? "busy" : ""}`} onClick={load} title="Refresh"><RefreshCw size={13} /></button>
      </div>
      <div className="wl-tools">
        <label className="wl-search"><Search size={14} />
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Vendor or batch" />
          {q && <button className="icon" onClick={() => setQ("")} aria-label="Clear"><X size={13} /></button>}
        </label>
        <StatusMenu value={status} counts={counts} onChange={setStatus} />
      </div>
      {rows && rows.length > 0 && (
        <div className="wl-mix" aria-label="Status mix">
          {bar.map((x) => (
            <button key={x.key} className={`${x.tone} ${status === x.key ? "on" : ""} ${status !== "any" && status !== x.key ? "dim" : ""}`}
              style={{ flexGrow: counts[x.key] }} title={`${x.label}: ${counts[x.key]}`} aria-label={`${x.label}: ${counts[x.key]}`}
              onClick={() => setStatus(status === x.key ? "any" : x.key)} />
          ))}
        </div>
      )}
      <ul className="wl-list" key={`${tab}-${status}`}>
        {rows === null && Array.from({ length: 6 }, (_, i) => <li key={i} className="wl-skel" />)}
        {rows !== null && shown.length === 0 && (
          <li className="wl-empty">
            <CheckCircle2 size={22} />
            <b>{tab === "pending_with_me" && status === "any" && !q ? "You're all caught up" : "Nothing here"}</b>
            <span>{q ? `No batch matches “${q}”.` : tab === "pending_with_me" ? "No batch is waiting on you right now." : "Try another status."}</span>
          </li>
        )}
        {shown.map((r, i) => {
          const k = rowKey(r);
          return (
            <li key={r.cr_id} style={{ animationDelay: `${Math.min(i, 12) * 18}ms` }}>
              <button className={selected === r.cr_id ? "on" : ""} onClick={() => onSelect(r.cr_id, r.type)}>
                <span className={`wl-dot ${tone(k)}`} />
                <span className="wl-main">
                  <b>{r.vendor}</b>
                  <span>{short(r.cr_id)} · {r.type}</span>
                </span>
                <span className={`wl-sla ${k === "closed" ? "grey" : tone(k)}`}>
                  {r.status === "sent_back" ? "Sent back" : r.status !== "in_approval" ? STATUS[r.status] ?? r.status
                    : r.sla ? r.sla.label.replace("SLA breached", "Breached").replace("About to breach", "At risk") : "On track"}
                  {r.sla && r.status === "in_approval" && <small>{r.sla.text}</small>}
                </span>
              </button>
            </li>
          );
        })}
      </ul>
    </aside>
  );
}

type Decide = { allowed: boolean; reason: string | null; codes: Record<string, string> };
type Plan = { step_label: string; next: { to: string; name?: string; step_label?: string; title?: string }; gaps: number;
  reason_code?: string; reason?: string; comment?: string };
const STEP_ICON: Record<string, string> = { done: "done", current: "current", sent_back: "back", rejected: "back" };
const fmtDay = (iso?: string | null) => (iso ? new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short" }) : "");

// Small horizontal progress: one dot per step, the current one ringed. Labels shortened to the role.
function Stepper({ steps }: { steps: Any[] }) {
  return (
    <ol className="stp">
      {steps.map((s, i) => (
        <li key={i} className={STEP_ICON[s.state] ?? "todo"} title={`${s.label}${s.who ? ` · ${s.who}` : ""}`}>
          <span className="stp-dot">{s.state === "done" ? <Check size={11} strokeWidth={3} /> : s.state === "sent_back" ? <Undo2 size={11} strokeWidth={3} /> : null}</span>
          <span className="stp-label">{s.step_no === 0 ? "Submitted" : String(s.label).replace(/^Approver\d?\s*\((.+)\)$/, "$1").replace(/\s*\(MDM\)$/, "")}</span>
        </li>
      ))}
    </ol>
  );
}

function DecisionDialog({ cid, kind, decide, missing, onClose, onDone }: {
  cid: string; kind: "approve" | "send_back"; decide: Decide; missing: Any; onClose: () => void; onDone: (text: string) => void;
}) {
  const firstGap = missing?.missing_docs?.[0]?.doc ?? missing?.problem_docs?.[0]?.doc;
  const [code, setCode] = useState(missing?.problem_docs?.length ? "R02" : missing?.missing_docs?.length ? "R01" : "");
  const [comment, setComment] = useState(kind === "send_back" && firstGap ? `Please attach: ${firstGap}.` : "");
  const [plan, setPlan] = useState<{ action_id: string; plan: Plan } | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const preview = useCallback(async () => {
    setBusy(true); setErr(null);
    const r = await backend<Any>(`/api/batches/${encodeURIComponent(cid)}/decision`, {
      method: "POST", body: JSON.stringify(kind === "approve" ? { decision: "approve", comment } : { decision: "send_back", reason_code: code, comment }),
    });
    setBusy(false);
    if (r.status === 200) setPlan(r.body as never); else setErr(r.body?.error ?? "Could not prepare this.");
  }, [cid, kind, code, comment]);
  const started = useRef(false);                                             // one preview per dialog, even in StrictMode
  useEffect(() => { if (kind === "approve" && !started.current) { started.current = true; preview(); } }, []);                 // approve: show where it goes straight away
  const confirm = async () => {
    if (!plan) return;
    setBusy(true);
    const r = await backend<Any>(`/api/actions/${plan.action_id}/confirm`, { method: "POST" });
    setBusy(false);
    if (r.status === 200) onDone(r.body?.ui?.text ?? "Done."); else setErr(r.body?.ui?.text ?? "Nothing changed.");
  };
  const cancel = () => { if (plan) backend(`/api/actions/${plan.action_id}/cancel`, { method: "POST" }); onClose(); };
  const nxt = plan?.plan.next;
  return (
    <div className="dlg-back" onClick={cancel}>
      <div className="dlg" role="dialog" aria-modal="true" onClick={(e) => e.stopPropagation()}>
        <h3>{kind === "approve" ? <><CheckCircle2 size={18} /> Approve this step?</> : <><Undo2 size={18} /> Send back to the requester</>}</h3>
        {kind === "send_back" && !plan && (
          <>
            <label className="dlg-field">Reason (SOP-MDM-011 Table 4-1)
              <select value={code} onChange={(e) => setCode(e.target.value)}>
                <option value="">Choose a reason…</option>
                {Object.entries(decide.codes).map(([c, t]) => <option key={c} value={c}>{c} · {t}</option>)}
              </select>
            </label>
            <label className="dlg-field">What should they fix?
              <textarea rows={3} maxLength={300} value={comment} onChange={(e) => setComment(e.target.value)} placeholder="Be specific: the document or field to correct" />
            </label>
          </>
        )}
        {plan && nxt && (
          <div className="dlg-plan">
            <div><span>Step</span><b>{plan.plan.step_label}</b></div>
            <div><span>Goes to</span><b>{nxt.to === "close" ? "Nobody: this is the last step, the batch closes" : nxt.to === "requester" ? `${nxt.name} (requester)` : `${nxt.name} · ${nxt.step_label}`}</b></div>
            {plan.plan.reason_code && <div><span>Reason</span><b>{plan.plan.reason_code} · {plan.plan.reason}</b></div>}
            {plan.plan.comment && <div><span>Comment</span><b>{plan.plan.comment}</b></div>}
          </div>
        )}
        {kind === "approve" && plan && plan.plan.gaps > 0 && (
          <p className="dlg-warn"><AlertTriangle size={14} /> {plan.plan.gaps} item{plan.plan.gaps > 1 ? "s are" : " is"} still missing against the SOP checklist. The MDM Validator will send it back unless it is fixed.</p>
        )}
        {err && <p className="dlg-err">{err}</p>}
        <div className="dlg-actions">
          <button onClick={cancel} disabled={busy}>Cancel</button>
          {kind === "send_back" && !plan
            ? <button className="danger" disabled={busy || !code || comment.trim().length < 5} onClick={preview}>Review</button>
            : <button className={kind === "approve" ? "primary" : "danger"} disabled={busy || !plan} onClick={confirm}>
                {kind === "approve" ? "Approve" : "Send back"}</button>}
        </div>
      </div>
    </div>
  );
}

function BatchPage({ cid, onAsk, onOpenCopilot, reloadKey, onChanged }: {
  cid: string; onAsk: (t: string) => void; onOpenCopilot: () => void; reloadKey: number; onChanged: (text: string) => void;
}) {
  const [page, setPage] = useState<(Page & { decide: Decide }) | null>(null);
  const [err, setErr] = useState(false);
  const [tab, setTab] = useState<"attention" | "docs" | "vendor" | "history">("attention");
  const [dialog, setDialog] = useState<"approve" | "send_back" | null>(null);
  const load = useCallback(() => backend<Page & { decide: Decide }>(`/api/batches/${encodeURIComponent(cid)}`)
    .then((r) => (r.status === 200 ? setPage(r.body) : setErr(true))), [cid]);
  useEffect(() => { setPage(null); setErr(false); setTab("attention"); load(); }, [load]);
  useEffect(() => { if (reloadKey) load(); }, [reloadKey]);
  if (err) return <div className="bp-empty">This batch isn't available to you.</div>;
  if (!page) return <div className="bp-empty"><RefreshCw size={18} className="spin" /></div>;

  const tl = page.timeline, mi = page.missing, ctx = page.context;
  const title = String(tl.title);
  const acts = (tl.actions ?? []) as Any[];
  const remind = acts.find((a) => a.kind === "remind" && a.enabled);
  const escalate = acts.find((a) => a.kind === "escalate" && a.enabled);
  const docs = [...ctx.documents, ...((mi?.missing_docs ?? []) as Any[]).map((d) => ({ name: String(d.doc), status: "missing" }))];
  const badDocs = docs.filter((d) => d.status !== "attached");
  const conflicts = ctx.related.filter((r) => r.open);
  const sb = (tl.steps as Any[]).find((s) => s.state === "sent_back" && s.comment);
  const sla = tl.sla;
  // the chip's time comes from the part (this step or whole batch) that sets the label, so "breached" never reads "8 h left"
  const slaText = sla ? (sla.step?.status === sla.status ? sla.step.text : sla.overall?.status === sla.status ? sla.overall.text : sla.step?.text ?? sla.overall?.text) : "";
  const slaTone = sla ? tone(sla.status === "at_risk" ? "at_risk" : sla.status === "breached" || sla.status === "missed" ? "breached" : sla.status === "on_track" || sla.status === "met" ? "on_track" : "") : "grey";
  // everything that needs a decision or a fix, in one list
  const attention: { icon: "doc" | "warn" | "back" | "clock"; text: string; sub?: string; ask?: string }[] = [
    ...(sb ? [{ icon: "back" as const, text: `Sent back by ${sb.who ?? "the validator"}${sb.reason_code ? ` (${sb.reason_code})` : ""}`, sub: sb.comment }] : []),
    ...badDocs.map((d) => ({ icon: "doc" as const, text: d.name, sub: d.status === "missing" ? "Not uploaded" : d.status === "expired" ? "Attached, but older than the SOP allows" : d.status })),
    ...((mi?.missing_fields ?? []) as Any[]).map((f) => ({ icon: "doc" as const, text: `${f.field} is empty`, sub: f.group })),
    ...conflicts.map((r) => ({ icon: "warn" as const, text: `Another open batch on this vendor: ${short(r.cr_id)} ${r.type}`, sub: `${STATUS[r.status] ?? r.status}${r.same_type ? " · same kind of change" : ""}`, ask: `Where is ${r.cr_id}?` })),
    ...(sla && (sla.status === "breached" || sla.status === "at_risk") ? [{ icon: "clock" as const, text: sla.label, sub: [sla.step?.text && `this step ${sla.step.text}`, sla.overall?.text && `whole batch ${sla.overall.text}`].filter(Boolean).join(" · ") }] : []),
  ];
  const ICON = { doc: <FileWarning size={15} />, warn: <AlertTriangle size={15} />, back: <Undo2 size={15} />, clock: <Clock3 size={15} /> };

  return (
    <div className="bp">
      <section className="bp-card">
        <div className="bp-top">
          <span className="bp-id">{short(cid)} · {title.split(" — ")[0]}</span>
          <span className={`bp-status ${tl.status}`}>{STATUS[tl.status] ?? tl.status}</span>
        </div>
        <h1>{title.split(" — ").slice(1).join(" — ") || title}</h1>
        <p className="bp-lead">{bold(page.lead.replace(/^\*\*BATCH-\d{4}-\d+\*\*\s*/, "This batch ").replace(/^BATCH-\d{4}-\d+\s*/, "This batch "))}</p>
        <Stepper steps={tl.steps} />
        <div className="bp-facts">
          {sla && <span className={`fact ${slaTone}`}><Clock3 size={13} /> {sla.label}{slaText ? ` · ${slaText}` : ""}</span>}
          <span className={`fact ${badDocs.length ? "amber" : "green"}`}><FileText size={13} /> {badDocs.length ? `${badDocs.length} document${badDocs.length > 1 ? "s" : ""} to fix` : "Documents complete"}</span>
          {conflicts.length > 0 && <span className="fact amber"><AlertTriangle size={13} /> {conflicts.length} other open batch{conflicts.length > 1 ? "es" : ""}</span>}
        </div>
        <div className="bp-actions">
          {page.decide?.allowed && <>
            <button className="approve" onClick={() => setDialog("approve")}><CheckCircle2 size={15} /> Approve</button>
            <button className="sendback" onClick={() => setDialog("send_back")}><Undo2 size={15} /> Send back</button>
          </>}
          {remind && <button onClick={() => onAsk(`Remind the approver of ${cid}`)}><Bell size={14} /> Send reminder</button>}
          {escalate && <button onClick={() => onAsk(`Escalate ${cid}`)}><ShieldAlert size={14} /> Escalate</button>}
          <button className="ghost" onClick={onOpenCopilot}><Sparkles size={14} /> Ask Copilot</button>
        </div>
      </section>

      <nav className="bp-tabs" role="tablist">
        {([["attention", `Needs attention`, attention.length], ["docs", "Documents", `${docs.length - badDocs.length}/${docs.length}`],
           ["vendor", "Vendor", null], ["history", "History", null]] as const).map(([k, label, n]) => (
          <button key={k} role="tab" aria-selected={tab === k} className={tab === k ? "on" : ""} onClick={() => setTab(k)}>
            {label}{n !== null && <em className={k === "attention" && n ? "hot" : ""}>{n}</em>}
          </button>
        ))}
      </nav>

      <section className="bp-card bp-body">
        {tab === "attention" && (
          <>
            {attention.length === 0
              ? <div className="bp-ok"><CheckCircle2 size={20} /> Nothing needs attention. Documents are complete and the batch is on time.</div>
              : <ul className="att">{attention.map((x, i) => (
                  <li key={i} className={x.icon}>
                    {ICON[x.icon]}
                    <div><b>{x.text}</b>{x.sub && <span>{x.sub}</span>}</div>
                    {x.ask && <button className="linkish" onClick={() => onAsk(x.ask!)}>Open</button>}
                  </li>))}
                </ul>}
            {ctx.rule?.notes && (
              <div className="sop-note">
                <BookOpen size={15} />
                <div><b>What the SOP asks you to check</b><span>{ctx.rule.notes}</span><small>{ctx.rule.source}</small></div>
              </div>
            )}
          </>
        )}
        {tab === "docs" && (
          <ul className="rail-docs big">
            {docs.map((d) => (
              <li key={d.name} className={d.status}>{d.status === "attached" ? <CheckCircle2 size={15} /> : <FileWarning size={15} />}
                <span>{d.name}</span><em>{d.status === "attached" ? "on file" : d.status === "missing" ? "not uploaded" : d.status}</em></li>
            ))}
          </ul>
        )}
        {tab === "vendor" && (
          <div className="bp-two">
            <div>
              <h4>Vendor record</h4>
              <dl className="rail-kv">{ctx.vendor.rows.map((r) => <div key={r.label}><dt>{r.label}</dt><dd>{r.value}</dd></div>)}</dl>
              <p className="rail-note">{ctx.vendor.source} · masked as per SOP-MDM-008</p>
            </div>
            <div>
              <h4>People</h4>
              <dl className="rail-kv">{ctx.people.map((x) => <div key={x.role}><dt>{x.role}</dt><dd>{x.name}{x.note ? <small>{x.note}</small> : null}</dd></div>)}</dl>
              {ctx.related.length > 0 && <>
                <h4>Other batches for this vendor</h4>
                <ul className="rail-related">{ctx.related.map((r) => (
                  <li key={r.cr_id}><button onClick={() => onAsk(`Where is ${r.cr_id}?`)}><span>{r.type}</span>
                    <em className={r.open ? "open" : ""}>{r.status.replace("_", " ")}</em><small>{short(r.cr_id)}</small></button></li>))}
                </ul>
              </>}
            </div>
          </div>
        )}
        {tab === "history" && (
          <ol className="hist">
            {(tl.steps as Any[]).map((s, i) => (
              <li key={i} className={s.state}>
                <span className="hist-dot" />
                <div>
                  <b>{s.label}</b>
                  <span>{[s.who, s.state === "current" ? `waiting since ${fmtDay(s.since)}` : s.at ? fmtDay(s.at) : s.state === "upcoming" ? "not reached yet" : ""].filter(Boolean).join(" · ")}</span>
                  {s.comment && <span className="hist-c">“{s.comment}”</span>}
                </div>
                {s.sla && <em className={tone(s.sla.status === "missed" || s.sla.status === "breached" ? "breached" : s.sla.status === "at_risk" ? "at_risk" : "on_track")}>{s.sla.label}</em>}
              </li>
            ))}
            {(tl.events as Any[]).map((e, i) => (
              <li key={`e${i}`} className="event"><span className="hist-dot" /><div><b>{e.kind[0].toUpperCase() + e.kind.slice(1)}</b><span>{fmtDay(e.at)} · {e.by} → {e.to}</span></div></li>
            ))}
          </ol>
        )}
      </section>

      {dialog && <DecisionDialog cid={cid} kind={dialog} decide={page.decide} missing={mi} onClose={() => setDialog(null)}
        onDone={(text) => { setDialog(null); load(); onChanged(text); }} />}
    </div>
  );
}

export function Shell({ user, onSignOut }: { user: User; onSignOut: () => void }) {
  type View = "work" | "chat" | "review" | "library";
  const reviewer = user.role === "mdm_team";
  const [view, setView] = useState<View>(() => {
    const v = localStorage.getItem("mdm.view");
    return v === "chat" ? "chat" : (v === "review" || v === "library") && reviewer ? v : "work";
  });
  const go = (v: View) => { setView(v); localStorage.setItem("mdm.view", v); };
  // answers waiting for review, shown on the tab (refreshed every minute and whenever the review page loads)
  const [toReview, setToReview] = useState(0);
  useEffect(() => {
    if (!reviewer) return;
    const poll = () => backend<{ pending?: number }>("/api/learning/counts").then((r) => { if (r.status === 200) setToReview(r.body.pending ?? 0); });
    poll();
    const t = setInterval(poll, 60_000);
    return () => clearInterval(t);
  }, [reviewer]);
  const [cid, setCid] = useState<string | null>(null);
  const [ctype, setCtype] = useState<string | undefined>();
  // a new batch gets a fresh Copilot conversation (the old one stays in Ask Copilot's history)
  const select = useCallback((id: string, type?: string) => { setCid(id); setCtype(type); newPaneChat.current?.(); }, []);
  // Copilot window: always on the right. "side" = the default side panel, "wide" = the
  // panel grows leftward over more of the screen, "max" = full workspace, "min" = only the "Ask MDM Copilot" button,
  // which brings the panel back. The Chat stays mounted in every state, so the conversation survives. The mode and
  // each mode's width (dragged with the handle) are remembered per user.
  const modeKey = `mdm.copilot.mode.${user.email}`;
  const DEFAULT_W = { side: 0.36, wide: 0.58 };
  const lastDock = useRef<"side" | "wide">(localStorage.getItem(modeKey) === "wide" ? "wide" : "side");
  const [dock, setDockState] = useState<Dock>(lastDock.current);
  const setDock = useCallback((d: Dock) => {
    if (d === "side" || d === "wide") { lastDock.current = d; localStorage.setItem(modeKey, d); }
    setDockState((cur) => (d === "max" && cur === "max" ? lastDock.current : d));   // maximise toggles back
  }, [modeKey]);
  const copilotOpen = dock !== "min";
  const setCopilotOpen = useCallback((open: boolean) => setDockState((cur) => (open ? (cur === "min" ? lastDock.current : cur) : "min")), []);
  const sized = dock === "wide" ? "wide" : "side";
  const widthKey = `mdm.copilot.width.${sized}.${user.email}`;
  const readW = (k: "side" | "wide") => {
    const v = parseFloat(localStorage.getItem(`mdm.copilot.width.${k}.${user.email}`) ?? "");
    return v > 0.15 && v < 0.85 ? v : DEFAULT_W[k];
  };
  const [widths, setWidths] = useState(() => ({ side: readW("side"), wide: readW("wide") }));
  const copW = widths[sized];
  const setCopW = (v: number) => setWidths((w) => ({ ...w, [sized]: v }));
  const wsRef = useRef<HTMLDivElement>(null);
  const [dragging, setDragging] = useState(false);
  const saveW = (v: number) => { setCopW(v); localStorage.setItem(widthKey, v.toFixed(3)); };
  const resetW = () => { setCopW(DEFAULT_W[sized]); localStorage.removeItem(widthKey); };
  const startDrag = (e: React.PointerEvent) => {
    const box = wsRef.current?.getBoundingClientRect();
    if (!box) return;
    e.preventDefault();
    (e.target as Element).setPointerCapture?.(e.pointerId);
    setDragging(true);
    let last = copW;
    const move = (ev: PointerEvent) => {
      last = Math.min(0.75, Math.max(0.2, (box.right - ev.clientX) / box.width));   // the CSS clamp keeps the page usable
      setCopW(last);
    };
    const up = () => {
      setDragging(false); saveW(last);
      window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up);
    };
    window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
  };
  const keyResize = (e: React.KeyboardEvent) => {                       // the handle also works from the keyboard
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") { e.preventDefault(); saveW(Math.min(0.75, Math.max(0.2, copW + (e.key === "ArrowLeft" ? 0.03 : -0.03)))); }
    if (e.key === "Home") resetW();
  };

  const [reloadKey, setReloadKey] = useState(0);
  const [source, setSource] = useState<Any | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const thread = useRef<string | null>(null);
  const askRef = useRef<((t: string) => void) | null>(null);
  const newPaneChat = useRef<(() => void) | null>(null);      // fresh conversation, so the batch's questions show

  const ask = useCallback((t: string) => { setCopilotOpen(true); askRef.current?.(t); }, [setCopilotOpen]);
  const openSource = useCallback(async (chunk: string) => {
    const r = await backend<Any>(`/api/sources/${encodeURIComponent(chunk)}`);
    setSource(r.status === 200 ? r.body : { error: "Source not available." });
  }, []);
  const ctx = useMemo(() => ({ user, send: ask, openSource }), [user, ask, openSource]);
  const onThread = useCallback((id: string) => { thread.current = id; }, []);

  return (
    <div className="shell">
      <header className="topbar2">
        <div className="tb-brand">
          <img src="/brand/welspun.svg" alt="Welspun" className="tb-logo" />
          <span className="tb-sep" />
          <span className="tb-app">MDM Copilot<small>Vendor master</small></span>
        </div>
        <nav className="tb-nav" role="tablist">
          <button role="tab" aria-selected={view === "work"} className={view === "work" ? "on" : ""} onClick={() => go("work")} title="Workspace" aria-label="Workspace"><LayoutGrid size={15} /> <span className="tb-label">Workspace</span></button>
          <button role="tab" aria-selected={view === "chat"} className={view === "chat" ? "on" : ""} onClick={() => go("chat")} title="Ask Copilot" aria-label="Ask Copilot"><MessagesSquare size={15} /> <span className="tb-label">Ask Copilot</span></button>
          {reviewer && (
            <button role="tab" aria-selected={view === "review"} className={view === "review" ? "on" : ""} onClick={() => go("review")}
              title="Rated answers waiting for the MDM team's review" aria-label="Review answers">
              <ClipboardCheck size={15} /> <span className="tb-label">Review answers</span>{toReview > 0 && <span className="tb-badge">{toReview}</span>}
            </button>
          )}
          {reviewer && (
            <button role="tab" aria-selected={view === "library"} className={view === "library" ? "on" : ""} onClick={() => go("library")}
              title="Add or update the SOP documents the Copilot answers from" aria-label="SOP library">
              <Library size={15} /> <span className="tb-label">SOP library</span>
            </button>
          )}
        </nav>
        <div className="tb-right">
          <span className="scope-pill" title="Everything here only includes what your role may see"><ShieldCheck size={13} />{SCOPE[user.role]}</span>
          <ThemeMenu />
          <UserMenu user={user} onSignOut={onSignOut} />
        </div>
      </header>

      {view === "library" ? (
        <div className="shell-body"><main className="ws-main rv-main"><LibraryPage /></main></div>
      ) : view === "review" ? (
        <div className="shell-body"><main className="ws-main rv-main"><ReviewPage onCount={setToReview} /></main></div>
      ) : view === "chat" ? (
        <div className="shell-body"><Chat user={user} onSignOut={onSignOut} initialThreadId={thread.current} onThread={onThread} /></div>
      ) : (
        <AppContext.Provider value={ctx}>
          <div ref={wsRef} className={`ws dock-${dock}${dragging ? " resizing" : ""}`} style={{ ["--cop-w" as string]: `${(copW * 100).toFixed(1)}%` }}>
            <Worklist user={user} selected={cid} onSelect={select} reloadKey={reloadKey} />
            <main className="ws-main">
              {cid ? <BatchPage key={cid} cid={cid} onAsk={ask} reloadKey={reloadKey} onOpenCopilot={() => setCopilotOpen(true)}
                onChanged={(t) => { setToast(t); setReloadKey((k) => k + 1); setTimeout(() => setToast(null), 4500); }} /> : <div className="bp-empty">Pick a batch from the list.</div>}
            </main>
            <section className="ws-copilot" aria-label="Copilot">
              {(dock === "side" || dock === "wide") && (
                <div className="cop-resize" role="separator" aria-orientation="vertical" aria-label="Resize the Copilot" tabIndex={0}
                  aria-valuenow={Math.round(copW * 100)} aria-valuemin={20} aria-valuemax={75}
                  title="Drag to resize · double-click to reset" onPointerDown={startDrag} onDoubleClick={resetW} onKeyDown={keyResize}>
                  <span className="cop-grip"><i /><i /><i /><i /><i /><i /></span>
                </div>
              )}
              <Chat user={user} onSignOut={onSignOut} initialThreadId={thread.current} onThread={onThread}
                pane={{ cr: cid ?? undefined, type: ctype, askRef, newRef: newPaneChat, onExpand: () => go("chat"), onAnswered: () => setReloadKey((k) => k + 1),
                  dock, onDock: setDock }} />
            </section>
            {toast && <div className="ws-toast" role="status"><CheckCircle2 size={16} /> {toast}</div>}
            {!copilotOpen && (
              <button className="ws-copilot-fab" onClick={() => setCopilotOpen(true)} title="Open the Copilot">
                <span className="fab-orb"><Sparkles size={16} /></span>Ask MDM Copilot
              </button>
            )}
            {source && (
              <aside className="drawer">
                <div className="drawer-head">
                  <div><div className="card-title">{source.doc_id} v{source.version} — {source.doc_title}</div>
                    <div className="card-sub">{source.section_number ? `§${source.section_number} ${source.section_title}` : ""}</div></div>
                  <button className="icon" onClick={() => setSource(null)} aria-label="Close"><X size={18} /></button>
                </div>
                {source.error ? <div className="muted">{source.error}</div> : <Passage content={source.content} />}
              </aside>
            )}
          </div>
        </AppContext.Provider>
      )}
    </div>
  );
}

