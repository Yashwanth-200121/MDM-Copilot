// UI blocks (ARCHITECTURE.md §9). All text is rendered as React text nodes — never as HTML.
import { useLayoutEffect, useRef, useState } from "react";
import { AlertTriangle, BadgeCheck, BookOpen, Database, Check, CheckCircle2, Circle, CircleSlash, ClipboardCheck, Clock, FileText, Info, Send, ShieldAlert, Undo2, X, XCircle } from "lucide-react";
import { backend } from "../lib/api";
import { useApp } from "../lib/context";

/* eslint-disable @typescript-eslint/no-explicit-any */
type Any = Record<string, any>;

const fmt = (iso?: string | null) =>
  iso ? new Date(iso).toLocaleString("en-IN", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }) : "";
const fmtDate = (iso?: string | null) => (iso ? new Date(iso).toLocaleDateString("en-IN", { day: "2-digit", month: "short" }) : "");

export function Block({ ui }: { ui: Any }) {
  switch (ui?.type) {
    case "status_timeline": return <StatusTimeline b={ui} />;
    case "cr_list": return <CrList b={ui} />;
    case "sources": return <Sources b={ui} />;
    case "approval_chain": return <ApprovalChain b={ui} />;
    case "doc_checklist": return <DocChecklist b={ui} />;
    case "missing_items": return <MissingItems b={ui} />;
    case "batch_fields": return <BatchFields b={ui} />;
    case "action_preview": return <ActionPreview b={ui} />;
    case "action_result": return <ActionResult b={ui} />;
    case "choice": return <Choice b={ui} />;
    case "no_answer": return <NoAnswer b={ui} />;
    case "verify_badge": return <VerifyBadge b={ui} />;
    case "confidence": return <ConfidenceBadge b={ui} />;
    default: return null;
  }
}

function Card({ icon, title, sub, children, tone }: { icon?: React.ReactNode; title: React.ReactNode; sub?: React.ReactNode; children?: React.ReactNode; tone?: string }) {
  return (
    <div className={`card ${tone || ""}`}>
      <div className="card-head">
        {icon}
        <div>
          <div className="card-title">{title}</div>
          {sub && <div className="card-sub">{sub}</div>}
        </div>
      </div>
      {children}
    </div>
  );
}

/* ---------------------------------------------------------------- status timeline */
const STATE_ICON: Record<string, React.ReactNode> = {
  done: <CheckCircle2 size={18} />, current: <Clock size={18} />, upcoming: <Circle size={18} />,
  sent_back: <Undo2 size={18} />, rejected: <XCircle size={18} />, skipped: <Circle size={18} />, withdrawn: <X size={18} />,
};
const STATUS_TONE: Record<string, string> = { in_approval: "amber", submitted: "amber", sent_back: "red", rejected: "red", closed: "green", draft: "grey", withdrawn: "grey" };
const STATUS_SHORT: Record<string, string> = { in_approval: "in progress", sent_back: "sent back", closed: "batch closed" };
// SLA clocks (SOP-MDM-011 Table 6-2): colours as in the MDM tool's worklist.
const SLA_TONE: Record<string, string> = { breached: "red", missed: "red", at_risk: "amber", on_track: "green", met: "green", paused: "grey" };

function SlaBadge({ sla }: { sla: Any }) {
  if (!sla) return null;
  const parts = [sla.step && `step: ${sla.step.text}`, sla.overall && `overall: ${sla.overall.text}`].filter(Boolean).join(" · ");
  return (
    <div className={`sla-badge ${SLA_TONE[sla.status] || ""}`}
      title="SLA time counts working hours only (09:30–18:30 IST, Mon–Fri). 1 wd = 1 working day = 9 h.">

      {sla.status === "breached" || sla.status === "missed" ? <AlertTriangle size={14} /> : <Clock size={14} />}
      <strong>{sla.label}</strong>{sla.urgent ? " · urgent" : ""}{parts ? ` — ${parts}` : ""}
    </div>
  );
}

// Why Remind / Escalate are disabled: one line per distinct reason ("pending with you" applies to both buttons).
function disabledReasons(actions: Any[]): [string, string][] {
  const off = actions.filter((a) => !a.enabled && a.reason);
  const groups = new Map<string, string[]>();
  for (const a of off) groups.set(a.reason, [...(groups.get(a.reason) || []), a.kind === "remind" ? "Reminder" : "Escalation"]);
  return [...groups].map(([reason, labels]) => [labels.length > 1 ? "" : labels[0], reason]);
}

function StatusTimeline({ b }: { b: Any }) {
  const { send } = useApp();
  const done = b.steps.filter((s: Any) => s.state === "done").length;
  const pct = b.steps.length ? Math.round((100 * done) / b.steps.length) : 0;
  return (
    <Card icon={<FileText size={18} />} title={<>{b.cr_id} · {b.title}</>}
      sub={<>{b.master ? `${b.master} · ` : ""}{b.vendor_type}{b.state_code ? ` · ${b.state_code}` : ""}{b.spend_band ? ` · ${b.spend_band}` : ""} · raised by {b.requester} on {fmtDate(b.created_at)}</>}>
      <div className={`pill ${STATUS_TONE[b.status] || ""}`}>
        {b.status_label}{b.since_working_days != null ? ` · ${b.since_working_days} working day${b.since_working_days === 1 ? "" : "s"}` : ""}
      </div>
      <div className="progress-row" title="Workflow steps completed">
        <div className="progress"><span className={b.status === "closed" ? "green" : ""} style={{ width: `${pct}%` }} /></div>
        <span>{done} of {b.steps.length} steps done</span>
      </div>
      <SlaBadge sla={b.sla} />
      <ol className="stepper">
        {b.steps.map((s: Any) => (
          <li key={s.step_no} className={`step ${s.state}`}>
            <span className="dot">{STATE_ICON[s.state] || <Circle size={18} />}</span>
            <div className="step-body">
              <div className="step-label">{s.label}</div>
              {s.who && <div className="step-who">{s.who}</div>}
              {s.acted_by && <div className="step-deleg">{s.acted_by}</div>}
              {s.at && <div className="step-at">{fmt(s.at)}</div>}
              {s.since && <div className="step-at">since {fmt(s.since)}</div>}
              {s.sla && <div className={`sla-chip ${SLA_TONE[s.sla.status] || ""}`} title={`SLA target ${s.sla.target_h} working hours`}>{s.sla.label} · {s.sla.text}</div>}
              {s.comment && s.state !== "done" && <div className="step-comment">{s.reason_code ? `${s.reason_code}: ` : ""}{s.comment}</div>}
            </div>
          </li>
        ))}
      </ol>
      {b.sent_back && (
        <div className="callout red">
          <Undo2 size={16} /> {b.status === "rejected" ? "Rejected" : "Sent back"} by {b.sent_back.by} on {fmtDate(b.sent_back.at)}
          {b.sent_back.reason_code ? ` (${b.sent_back.reason_code})` : ""}: {b.sent_back.comment}
        </div>
      )}
      {b.events?.length > 0 && (
        <div className="events">
          {b.events.map((e: Any, i: number) => (
            <span key={i} className="event">{e.kind} · {fmtDate(e.at)} · {e.by} → {e.to}</span>
          ))}
        </div>
      )}
      {b.actions?.length > 0 && (
        <div className="actions">
          {b.actions.map((a: Any) => (
            <button key={a.kind} className={a.kind === "escalate" ? "btn warn" : "btn"} disabled={!a.enabled} title={a.reason || ""}
              onClick={() => send(a.kind === "remind" ? `Remind the approver of ${b.cr_id}` : `Escalate ${b.cr_id}`)}>
              {a.kind === "remind" ? <><Send size={14} /> Send reminder</> : <><ShieldAlert size={14} /> Escalate{a.level ? ` (L${a.level})` : ""}</>}
            </button>
          ))}
          {disabledReasons(b.actions).map(([label, reason]) => (
            <div key={reason} className="muted small"><Info size={12} /> {label ? `${label}: ` : ""}{reason}</div>
          ))}
        </div>
      )}
      <div className="source-line">Route: {b.rule_ref}</div>
    </Card>
  );
}

/* ---------------------------------------------------------------- batch list */
// Filters a list by what the user has to act on. Counts come from the rows the card already holds (no new request).
const OPEN_STATES = ["in_approval", "sent_back"];
const LIST_FILTERS: { key: string; label: string; test: (r: Any) => boolean }[] = [
  { key: "all", label: "All", test: () => true },
  { key: "breached", label: "SLA breached", test: (r) => OPEN_STATES.includes(r.status) && r.sla?.status === "breached" },
  { key: "at_risk", label: "About to breach", test: (r) => OPEN_STATES.includes(r.status) && r.sla?.status === "at_risk" },
  { key: "in_approval", label: "In progress", test: (r) => r.status === "in_approval" },
  { key: "sent_back", label: "Sent back", test: (r) => r.status === "sent_back" },
  { key: "draft", label: "Drafts", test: (r) => r.status === "draft" },
  { key: "done", label: "Closed", test: (r) => ["closed", "rejected", "withdrawn"].includes(r.status) },
];
const SLA_RANK: Record<string, number> = { breached: 0, at_risk: 1, on_track: 2, paused: 3 };
const urgency = (r: Any) => (OPEN_STATES.includes(r.status) ? (SLA_RANK[r.sla?.status] ?? 4) * 1000 - (r.sla?.pct ?? 0) : 9000);

function SlaBar({ sla }: { sla: Any }) {
  const pct = Math.min(100, Math.max(0, sla.pct ?? 0));
  return (
    <div className={`sla-cell ${SLA_TONE[sla.status] || ""}`} title={`${sla.label}: ${sla.pct ?? "?"}% of the SLA time used`}>
      {sla.pct != null && <div className="sla-bar"><span style={{ width: `${pct}%` }} /></div>}
      <span>{sla.urgent ? "⚡ " : ""}{sla.text}</span>
    </div>
  );
}

function CrList({ b }: { b: Any }) {
  const { send } = useApp();
  const [filter, setFilter] = useState("all");
  const [byUrgency, setByUrgency] = useState(true);
  const rows: Any[] = b.rows || [];
  const filters = LIST_FILTERS.map((f) => ({ ...f, n: rows.filter(f.test).length })).filter((f) => f.key === "all" || f.n > 0);
  const active = LIST_FILTERS.find((f) => f.key === filter) || LIST_FILTERS[0];
  const shown = rows.filter(active.test);
  if (byUrgency) shown.sort((x, y) => urgency(x) - urgency(y));
  return (
    <Card icon={<FileText size={18} />} title={b.title} sub={rows.length ? "Click a row to open the batch" : undefined}>
      {rows.length === 0 ? <div className="muted">Nothing here.</div> : (<>
        {filters.length > 2 && (
          <div className="list-tools">
            <div className="filters" role="tablist" aria-label="Filter batches">
              {filters.map((f) => (
                <button key={f.key} type="button" role="tab" aria-selected={filter === f.key}
                  className={`filter ${filter === f.key ? "on" : ""} ${f.key}`} onClick={() => setFilter(f.key)}>
                  {f.label} <b>{f.n}</b>
                </button>
              ))}
            </div>
            <button type="button" className="sort-toggle" onClick={() => setByUrgency((v) => !v)}>
              {byUrgency ? "Most urgent first" : "As listed"}
            </button>
          </div>
        )}
        <div className="table-wrap">
          <table className="tbl">
            <thead><tr><th>Batch ID</th><th>Type</th><th>Vendor</th><th>Status</th><th>With</th><th>Working days</th><th>SLA</th></tr></thead>
            <tbody>
              {shown.map((r: Any) => (
                <tr key={r.cr_id} onClick={() => send(`Where is ${r.cr_id}?`)} className="clickable">
                  <td className="mono">{r.cr_id}</td><td>{r.type}</td><td>{r.vendor}</td>
                  <td><span className={`pill small ${STATUS_TONE[r.status] || ""}`}>{STATUS_SHORT[r.status] || r.status.replace("_", " ")}</span></td>
                  <td>{r.with ? `${r.step} — ${r.with}` : ""}</td>
                  <td>{r.pending_working_days ?? ""}</td>
                  <td className="nowrap">{r.sla && <SlaBar sla={r.sla} />}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </>)}
    </Card>
  );
}

/* ---------------------------------------------------------------- sources */
// The top few sources are what the answer mostly cites; the rest stay one click away so they don't push the answer down.
const SOURCES_SHOWN = 4;
function Sources({ b }: { b: Any }) {
  const { openSource } = useApp();
  const [all, setAll] = useState(false);
  if (!b.items?.length) return null;
  const items: Any[] = all ? b.items : b.items.slice(0, SOURCES_SHOWN);
  const hidden = b.items.length - SOURCES_SHOWN;
  return (
    <div className="sources">
      <span hidden data-cites={JSON.stringify(Object.fromEntries(b.items.map((s: Any) => [s.id, s.chunk_id])))} />
      <div className="sources-head"><BookOpen size={14} /> {b.items.length} source{b.items.length === 1 ? "" : "s"} · click one to read the passage</div>
      <div className="source-chips">
        {items.map((s: Any) => (
          <button key={s.id} className="src-chip" data-sid={s.id} data-chunk={s.chunk_id} onClick={() => openSource(s.chunk_id)} title={s.snippet}>
            <b>{s.id}</b> {s.doc_id} v{s.version}{s.section ? ` §${s.section.split(" ")[0]}` : ""}{s.table ? ` · ${s.table}` : ""}
            {s.status === "superseded" && <span className="tag">superseded</span>}
            {s.via && (s.via.startsWith("reviewed")
              ? <span className="tag reviewed" title="The MDM team confirmed this passage answers questions like this one">Reviewed</span>
              : <span className="tag">{s.via.startsWith("cross") ? "xref" : "KG"}</span>)}
          </button>
        ))}
        {hidden > 0 && (
          <button type="button" className="src-more" onClick={() => setAll((v) => !v)}>
            {all ? "Show fewer" : `+${hidden} more`}
          </button>
        )}
      </div>
    </div>
  );
}

/* ---------------------------------------------------------------- KG cards */
function ApprovalChain({ b }: { b: Any }) {
  // When every step has the same delegation rule, say it once instead of tagging each step.
  const steps: Any[] = b.steps || [];
  const uniform = steps.length > 0 && steps.every((s) => !!s.delegable === !!steps[0].delegable);
  return (
    <Card icon={<CheckCircle2 size={18} />} title={b.title} sub={`${b.source}${b.cite ? ` [${b.cite}]` : ""}`}>
      {!b.permitted ? <div className="callout red"><XCircle size={16} /> Not permitted for this vendor type.</div> : (<>
        <ol className="chain">
          <li className="chain-step first"><span>Creator submits</span></li>
          {steps.map((s: Any, i: number) => (
            <li key={i} className="chain-step">
              <span className="chain-no">{i + 1}</span>
              <span>{s.label}</span>
              {!uniform && <span className={`tag ${s.delegable ? "green" : "red"}`}>{s.delegable ? "delegable" : "not delegable"}</span>}
            </li>
          ))}
        </ol>
        {uniform && (
          <div className={`deleg-note ${steps[0].delegable ? "green" : "red"}`}>
            {steps[0].delegable ? <CheckCircle2 size={14} /> : <XCircle size={14} />}
            {steps[0].delegable ? "Every step can be delegated." : "No step in this chain can be delegated: each approver must act in person."}
          </div>
        )}
      </>)}
      {b.notes && <div className="muted small">{b.notes}</div>}
      {b.footnotes?.map((f: string, i: number) => <div key={i} className="footnote">{f}</div>)}
    </Card>
  );
}

const REQ_ORDER: Record<string, number> = { mandatory: 0, conditional: 1, optional: 2 };
function DocChecklist({ b }: { b: Any }) {
  const items = [...b.items].sort((x: Any, y: Any) => REQ_ORDER[x.requirement] - REQ_ORDER[y.requirement]);
  return (
    <Card icon={<FileText size={18} />} title={b.title} sub={`${b.source}${b.cite ? ` [${b.cite}]` : ""}`}>
      <ul className="checklist">
        {items.map((it: Any, i: number) => (
          <li key={i}>
            <span className={`req ${it.requirement}`}>{it.requirement}</span>
            <div>
              <div>{it.doc}</div>
              {it.footnotes?.map((f: string, j: number) => <div key={j} className="footnote">{f}</div>)}
            </div>
          </li>
        ))}
      </ul>
    </Card>
  );
}

/* ---------------------------------------------------------------- batch field values */
const FIELDS_NOTE: Record<string, string> = {
  create: "From the batch record in the MDM tool",
  change: "Current value in the vendor master → value asked for in this batch",
  master: "Current values in the vendor master — this batch doesn't change them",
  mixed: "Changed fields show current → new; the others are current vendor-master values",
};
function BatchFields({ b }: { b: Any }) {
  const many = b.groups.length > 1;
  return (
    <Card icon={<Database size={18} />} title={<>{b.cr_id} · {b.heading}</>}
      sub={<>{b.title} · <span className={`pill small ${STATUS_TONE[b.status] || ""}`}>{STATUS_SHORT[b.status] || b.status.replace("_", " ")}</span></>}>
      <div className={`field-groups ${many ? "multi" : ""}`}>
        {b.groups.map((g: Any) => (
          <section key={g.group} className="field-group">
            {many && <div className="subhead">{g.group}</div>}
            <dl className="field-list">
              {g.fields.map((f: Any) => (
                <div key={f.field} className="field-item">
                  <dt>{f.field}{f.master && b.kind === "mixed" ? <span className="field-tag">vendor master</span> : null}</dt>
                  <dd className={f.value ? "" : "muted"}>
                    {"old_value" in f && <><span className="field-old">{f.old_value ?? "blank"}</span><span className="field-arrow">→</span></>}
                    {f.value ?? (("old_value" in f) ? "blank" : "—")}
                  </dd>
                </div>
              ))}
            </dl>
          </section>
        ))}
      </div>
      <div className="source-line">{FIELDS_NOTE[b.kind] || FIELDS_NOTE.create} · bank account and PAN are masked</div>
    </Card>
  );
}

/* ---------------------------------------------------------------- missing-items check */
function MissingItems({ b }: { b: Any }) {
  const n = b.missing_docs.length + b.problem_docs.length + b.missing_fields.length;
  const attached = b.attached?.length || 0;
  const docGaps = b.missing_docs.length + b.problem_docs.length;
  const docPct = attached + docGaps ? Math.round((100 * attached) / (attached + docGaps)) : 100;
  return (
    <Card icon={<ClipboardCheck size={18} />} tone={n ? "warn" : ""}
      title={n ? `${b.cr_id} · ${n} item${n === 1 ? "" : "s"} missing` : `${b.cr_id} · nothing missing`}
      sub={`Checked against ${b.sources.join(", ")}`}>
      <div className="readiness">
        <div className="readiness-row">
          <span>Documents</span>
          <div className="progress"><span className={docGaps ? "amber" : "green"} style={{ width: `${docPct}%` }} /></div>
          <span className="nowrap">{attached} attached{docGaps ? ` · ${docGaps} to fix` : ""}</span>
        </div>
        <div className="readiness-row">
          <span>Fields</span>
          <span className={`pill small ${b.missing_fields.length ? "amber" : "green"}`}>
            {b.missing_fields.length ? `${b.missing_fields.length} mandatory field${b.missing_fields.length === 1 ? "" : "s"} empty` : "all mandatory fields filled"}
          </span>
        </div>
      </div>
      {n > 0 && (
        <div className="callout amber small">
          <AlertTriangle size={14} /> Incomplete batches are sent back at the Validator step. Fixing {n === 1 ? "this item" : `these ${n} items`} now saves a round trip.
        </div>
      )}
      {n === 0 && <div className="callout green"><CheckCircle2 size={16} /> All mandatory documents and fields are in, as per the SOP.</div>}
      {(b.missing_docs.length > 0 || b.problem_docs.length > 0) && <div className="subhead">Documents to upload</div>}
      <ul className="checklist">
        {b.missing_docs.map((d: Any, i: number) => (
          <li key={"d" + i}><span className="req mandatory">missing</span>
            <div><div>{d.doc}</div>{d.note && <div className="footnote">{d.note}</div>}<div className="footnote">{d.source}</div></div></li>
        ))}
        {b.problem_docs.map((d: Any, i: number) => (
          <li key={"p" + i}><span className="req mandatory">re-upload</span>
            <div><div>{d.doc}</div><div className="footnote">{d.problem} · {d.source}</div></div></li>
        ))}
      </ul>
      {b.missing_fields.length > 0 && <>
        <div className="subhead">Fields to fill in</div>
        <ul className="checklist">
          {b.missing_fields.map((f: Any, i: number) => (
            <li key={"f" + i}><span className="req mandatory">empty</span>
              <div><div>{f.field} <span className="muted">· {f.group}</span></div><div className="footnote">{f.source}</div></div></li>
          ))}
        </ul>
      </>}
      {b.to_check?.length > 0 && (
        <details className="to-check">
          <summary>{b.to_check.length} conditional item{b.to_check.length === 1 ? "" : "s"} to confirm yourself</summary>
          <ul className="checklist">
            {b.to_check.map((t: Any, i: number) => (
              <li key={"c" + i}><span className="req conditional">if applies</span>
                <div><div>{t.item}</div>{t.why && <div className="footnote">{t.why}</div>}</div></li>
            ))}
          </ul>
        </details>
      )}
      {b.attached?.length > 0 && <div className="source-line">Attached: {b.attached.join(" · ")}</div>}
    </Card>
  );
}

/* ---------------------------------------------------------------- actions */
function ActionPreview({ b }: { b: Any }) {
  const { user } = useApp();
  const [state, setState] = useState<"idle" | "busy" | "done">("idle");
  const [result, setResult] = useState<Any | null>(null);
  const act = async (what: "confirm" | "cancel") => {
    setState("busy");
    const r = await backend<Any>(`/api/actions/${encodeURIComponent(b.action_id)}/${what}`, { method: "POST", body: "{}" });
    setResult(r.body?.ui || { ok: false, text: r.body?.error || `Failed (${r.status})` });
    setState("done");
  };
  const title = b.kind === "remind" ? "Send reminder" : `Escalate (level ${b.level})`;
  return (
    <Card icon={b.kind === "remind" ? <Send size={18} /> : <ShieldAlert size={18} />} title={`${title} — ${b.cr_id}`} sub={`Rule: ${b.source}`} tone="preview">
      <div className="kv"><span>To</span><span>{b.to.join(", ")}</span></div>
      {b.cc?.length > 0 && <div className="kv"><span>Copy</span><span>{b.cc.join(", ")}</span></div>}
      <div className="kv"><span>Subject</span><span>{b.subject}</span></div>
      <pre className="message">{b.message}</pre>
      {state !== "done" ? (
        <div className="actions">
          <button className="btn primary" disabled={state === "busy"} onClick={() => act("confirm")}><Check size={14} /> Confirm and send</button>
          <button className="btn" disabled={state === "busy"} onClick={() => act("cancel")}><X size={14} /> Cancel</button>
          <span className="muted small">Expires {fmt(b.expires_at)}</span>
        </div>
      ) : result && <ActionResult b={result} />}
    </Card>
  );
}

function ActionResult({ b }: { b: Any }) {
  return <div className={`callout ${b.ok ? "green" : "grey"}`}>{b.ok ? <CheckCircle2 size={16} /> : <Info size={16} />} {b.text}</div>;
}

function Choice({ b }: { b: Any }) {
  const { send } = useApp();
  return (
    <Card icon={<Info size={18} />} title={b.question}>
      <div className="choices">
        {b.options.map((o: Any) => <button key={o.id} className="btn" onClick={() => send(o.message || o.label)}>{o.label}</button>)}
      </div>
    </Card>
  );
}

function NoAnswer({ b }: { b: Any }) {
  return (
    <div className="callout grey">
      <Info size={16} /> {b.text}
      {b.nearest?.length > 0 && <> Closest: {b.nearest.map((n: Any) => `${n.doc_id} ${n.section}`).join("; ")}</>}
    </div>
  );
}

function VerifyBadge({ b }: { b: Any }) {
  const why = [
    b.unknown_citations?.length ? `unknown citations ${b.unknown_citations.join(", ")}` : "",
    b.unsupported_numbers?.length ? `numbers not found in sources: ${b.unsupported_numbers.join(", ")}` : "",
    b.uncited ? "no citations" : "",
  ].filter(Boolean).join("; ");
  return <div className="callout amber small"><AlertTriangle size={14} /> Verify against the SOP before acting — {why}.</div>;
}

/* Confidence badge under every answer (decision #35): worked out from the evidence, not from the model's opinion.
   Click it to see why. */
const CONF_ICON: Record<string, JSX.Element> = {
  high: <BadgeCheck size={13} />, medium: <AlertTriangle size={13} />, none: <CircleSlash size={13} />,
};
function ConfidenceBadge({ b }: { b: Any }) {
  const level: string = ["high", "medium", "low", "none"].includes(b.level) ? b.level : "medium";
  const reasons: string[] = Array.isArray(b.reasons) ? b.reasons : [];
  const ref = useRef<HTMLDetailsElement>(null);
  // The badge is its own block after the answer, and styles.css hides the copy / thumbs bar of a block that has another
  // block after it. styles.css re-shows it for this case; this also does it directly, in case the CSS is cached.
  useLayoutEffect(() => {
    const prev = ref.current?.closest(".copilotKitAssistantMessage")?.previousElementSibling;
    const bar = prev?.querySelector<HTMLElement>('[data-testid="copilot-assistant-toolbar"]');
    if (bar) bar.style.display = "flex";
  });
  return (
    <details ref={ref} className={`confidence conf-${level}`} open={Boolean(b.open) || level === "medium"}>
      <summary title="Why this level? Click to see">
        {CONF_ICON[level]}<span>{String(b.label || "")}</span>
      </summary>
      {reasons.length ? <ul>{reasons.map((r, i) => <li key={i}>{r}</li>)}</ul> : null}
    </details>
  );
}
