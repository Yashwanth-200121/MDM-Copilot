// SOP library (MDM team only): add, update and remove the SOP documents the Copilot answers from, while it runs.
//   Documents  what is in the search index, where each came from, re-index / remove; upload a new file or version
//   Sources    connectors (upload, shared folder, SharePoint, Confluence, Azure Blob) and their sync
//   Activity   the work queue: each upload / sync / removal and the step it is at
// Every change is a job for the background worker (backend/app/sources): the page returns at once, the chat keeps
// answering, and the Copilot uses the new document within seconds of the job finishing, without a restart.
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { AlertTriangle, CheckCircle2, Clock3, CloudUpload, Database, FileText, FolderSync, Loader2, RefreshCw, RotateCw,
  Search, ShieldCheck, Trash2, UploadCloud, X, XCircle } from "lucide-react";
import { authHeaders, backend, loadSession, RUNTIME_BASE } from "./lib/api";

type Doc = {
  id: number | null; connector_id: string; connector_name: string; connector_kind: string; file_name: string;
  doc_key: string | null; doc_id: string | null; version: string | null; title: string | null; status: string | null;
  audience: string | null; verified: boolean | null; state: "queued" | "processing" | "live" | "failed"; warnings: string[];
  error?: string | null; chunks: number; added_by?: string | null; updated_at?: string;
};
type Job = {
  id: number; kind: "ingest" | "remove" | "sync"; state: "queued" | "running" | "done" | "failed"; step: string | null;
  result: Record<string, any> | null; error: string | null; requested_by: string | null; created_at: string;
  started_at: string | null; finished_at: string | null; connector_id: string | null; source_document_id: number | null;
  file_name: string | null; doc_key: string | null;
};
type Connector = {
  id: string; kind: string; name: string; label: string; summary: string; can_sync: boolean; proposed: boolean;
  problem: string | null; location: string; sync_minutes?: number | null; last_sync_at?: string | null;
  last_sync_result?: Record<string, number> | null; last_error?: string | null; live?: number; failed?: number;
};
type ConnectorType = { kind: string; label: string; summary: string; proposed: boolean; needs: string[] };
type IndexState = { version: number; chunks: number; embedded: number };

const STEPS = ["fetching", "reading", "checking", "chunking", "embedding", "indexing", "rules"];
const STEP_LABEL: Record<string, string> = {
  starting: "Starting", fetching: "Fetching the file", reading: "Reading the document", checking: "Checking against the answer key",
  chunking: "Splitting into passages", embedding: "Preparing meaning search", indexing: "Adding to the search index",
  rules: "Updating rules and keyword weights", removing: "Removing from the index", done: "Done",
};
const SOURCE_ICON: Record<string, ReactNode> = { upload: <UploadCloud size={14} />, folder: <FolderSync size={14} /> };
const when = (iso?: string | null) => (iso ? new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "");
const secs = (a?: string | null, b?: string | null) => (a && b ? Math.max(0, (new Date(b).getTime() - new Date(a).getTime()) / 1000) : null);
const size = (n: number) => (n < 1024 * 1024 ? `${Math.max(1, Math.round(n / 1024))} KB` : `${(n / 1024 / 1024).toFixed(1)} MB`);

export function LibraryPage() {
  const [tab, setTab] = useState<"docs" | "sources" | "activity">("docs");
  const [docs, setDocs] = useState<Doc[] | null>(null);
  const [index, setIndex] = useState<IndexState | null>(null);
  const [limits, setLimits] = useState<{ supported: string[]; max_mb: number }>({ supported: [".pdf", ".docx"], max_mb: 25 });
  const [jobs, setJobs] = useState<Job[]>([]);
  const [conns, setConns] = useState<{ connectors: Connector[]; types: ConnectorType[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [confirm, setConfirm] = useState<Doc | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const active = jobs.filter((j) => j.state === "queued" || j.state === "running");
  const wasActive = useRef(0);

  const loadDocs = useCallback(async () => {
    const r = await backend<{ documents?: Doc[]; index?: IndexState; supported?: string[]; max_mb?: number; detail?: string }>("/api/library/documents");
    if (r.status !== 200) { setError(r.body.detail || "Couldn't load the SOP library."); setDocs([]); return; }
    setError(null);
    setDocs(r.body.documents || []);
    setIndex(r.body.index || null);
    if (r.body.supported) setLimits({ supported: r.body.supported, max_mb: r.body.max_mb || 25 });
  }, []);
  const loadJobs = useCallback(async () => {
    const r = await backend<{ jobs?: Job[] }>("/api/library/jobs");
    if (r.status === 200) setJobs(r.body.jobs || []);
  }, []);
  const loadConns = useCallback(async () => {
    const r = await backend<{ connectors: Connector[]; types: ConnectorType[] }>("/api/library/connectors");
    if (r.status === 200) setConns(r.body);
  }, []);
  const reload = useCallback(() => Promise.all([loadDocs(), loadJobs(), loadConns()]), [loadDocs, loadJobs, loadConns]);
  useEffect(() => { reload(); }, [reload]);

  // while anything is queued or running: follow it every 2 s; when the last one finishes, refresh the lists once
  useEffect(() => {
    if (!active.length) {
      if (wasActive.current) { wasActive.current = 0; loadDocs(); loadConns(); }
      const t = setInterval(loadJobs, 20_000);
      return () => clearInterval(t);
    }
    wasActive.current = active.length;
    const t = setInterval(() => { loadJobs(); loadDocs(); }, 2000);
    return () => clearInterval(t);
  }, [active.length, loadJobs, loadDocs, loadConns]);

  const flash = (t: string) => { setToast(t); setTimeout(() => setToast(null), 4000); };
  const act = async (path: string, init: RequestInit, done: string) => {
    const r = await backend<{ detail?: string }>(path, init);
    if (r.status !== 200) { setError(r.body.detail || "That didn't work. Please try again."); return; }
    setError(null); flash(done); loadJobs(); loadDocs();
  };

  const shown = useMemo(() => {
    const t = q.trim().toLowerCase();
    return (docs || []).filter((d) => !t || `${d.doc_id} ${d.title} ${d.file_name} ${d.connector_name}`.toLowerCase().includes(t))
      .sort((a, b) => (a.state === "live" ? 1 : 0) - (b.state === "live" ? 1 : 0)
        || String(a.doc_id).localeCompare(String(b.doc_id)) || String(b.version).localeCompare(String(a.version), undefined, { numeric: true }));
  }, [docs, q]);
  const counts = { docs: (docs || []).filter((d) => d.state === "live").length, sources: conns?.connectors.length ?? 0, activity: active.length };

  return (
    <div className="rv lib">
      <div className="rv-head">
        <div>
          <h1>SOP library</h1>
          <p>Add or update the SOPs the Copilot answers from. Each file is indexed in the background and used in answers
            within seconds. Chat keeps working meanwhile, with no restart.</p>
        </div>
        <div className="rv-head-actions">
          <button type="button" className="rv-btn" onClick={reload} title="Refresh"><RefreshCw size={15} /></button>
        </div>
      </div>

      {index && (
        <div className="lib-strip">
          <span><Database size={14} /> <b>{counts.docs}</b> documents live</span>
          <span><FileText size={14} /> <b>{index.chunks}</b> passages{index.embedded < index.chunks && <em> · {index.chunks - index.embedded} keyword-only</em>}</span>
          <span title="Goes up by one whenever the index changes; the Copilot reloads within seconds"><RotateCw size={14} /> Index version <b>{index.version}</b></span>
          {active.length > 0 && <span className="busy"><Loader2 size={14} className="spin" /> {active.length} job{active.length > 1 ? "s" : ""} in progress</span>}
        </div>
      )}

      <nav className="rv-tabs" role="tablist">
        {([["docs", "Documents", counts.docs], ["sources", "Sources", counts.sources], ["activity", "Activity", counts.activity]] as const).map(([k, label, n]) => (
          <button key={k} role="tab" aria-selected={tab === k} className={tab === k ? "on" : ""} onClick={() => setTab(k)}>
            {label}<span className={`rv-count ${k === "activity" && n ? "hot" : ""}`}>{n}</span>
          </button>
        ))}
      </nav>
      {error && <div className="rv-error" role="alert">{error}</div>}

      {tab === "docs" && (
        <>
          <Uploader limits={limits} onQueued={(name) => { flash(`${name} is queued. Follow it below or in Activity.`); loadJobs(); loadDocs(); }} onError={setError} />
          {active.filter((j) => j.kind === "ingest" || j.kind === "remove").map((j) => <JobProgress key={j.id} job={j} />)}
          <div className="lib-tools">
            <label className="wl-search"><Search size={14} />
              <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Find a document" />
              {q && <button className="icon" onClick={() => setQ("")} aria-label="Clear"><X size={13} /></button>}
            </label>
          </div>
          {docs === null ? <div className="rv-empty">Loading…</div> : shown.length === 0 ? (
            <div className="rv-empty"><b>{q ? "No document matches" : "No documents yet"}</b><span>{q ? `Nothing matches “${q}”.` : "Add one above."}</span></div>
          ) : (
            <ul className="lib-list">
              {shown.map((d) => <DocRow key={`${d.id}-${d.doc_key}`} d={d}
                onReindex={() => d.id && act(`/api/library/documents/${d.id}/reindex`, { method: "POST" }, `Re-indexing ${d.doc_key}.`)}
                onRemove={() => setConfirm(d)} />)}
            </ul>
          )}
        </>
      )}

      {tab === "sources" && conns && <Sources data={conns} onSync={(c) => act(`/api/library/connectors/${c.id}/sync`, { method: "POST" }, `Syncing ${c.name}.`)} />}
      {tab === "activity" && <Activity jobs={jobs} />}

      {confirm && (
        <div className="dlg-back" onClick={() => setConfirm(null)}>
          <div className="dlg" role="dialog" aria-modal="true" onClick={(e) => e.stopPropagation()}>
            <h3><Trash2 size={18} /> Remove {confirm.doc_id} v{confirm.version}?</h3>
            <p className="lib-dlg-text">The Copilot stops using it within seconds. {confirm.status === "effective"
              ? "If an earlier version was replaced by this one, that version becomes the effective one again." : ""}
              {confirm.connector_kind === "upload" || confirm.connector_id === "cli" ? "" : ` It comes back on the next sync of ${confirm.connector_name} unless the file is removed there too.`}</p>
            <div className="dlg-actions">
              <button onClick={() => setConfirm(null)}>Cancel</button>
              <button className="danger" onClick={() => {
                const d = confirm; setConfirm(null);
                act(d.id ? `/api/library/documents/${d.id}` : `/api/library/index/${encodeURIComponent(d.doc_key || "")}/remove`,
                  { method: d.id ? "DELETE" : "POST" }, `Removing ${d.doc_key}.`);
              }}>Remove</button>
            </div>
          </div>
        </div>
      )}
      {toast && <div className="ws-toast" role="status"><CheckCircle2 size={16} /> {toast}</div>}
    </div>
  );
}

function Uploader({ limits, onQueued, onError }: { limits: { supported: string[]; max_mb: number }; onQueued: (name: string) => void; onError: (e: string | null) => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [over, setOver] = useState(false);
  const [busy, setBusy] = useState(false);
  const [f, setF] = useState({ doc_id: "", version: "", title: "", status: "effective", audience: "all" });
  const input = useRef<HTMLInputElement>(null);
  const pick = (fl: File | undefined | null) => {
    if (!fl) return;
    const ext = fl.name.slice(fl.name.lastIndexOf(".")).toLowerCase();
    if (!limits.supported.includes(ext)) { onError(`Choose a ${limits.supported.join(", ")} file.`); return; }
    if (fl.size > limits.max_mb * 1024 * 1024) { onError(`The file is larger than ${limits.max_mb} MB.`); return; }
    onError(null);
    setFile(fl);
    const m = fl.name.replace(/\.[^.]+$/, "").match(/^(.+?)[ _-]+v(\d+(?:\.\d+)*)$/i);         // SOP-MDM-013_v1.2.pdf
    setF((x) => ({ ...x, doc_id: m ? m[1].toUpperCase() : "", version: m ? m[2] : "", title: "" }));
  };
  const send = async () => {
    if (!file) return;
    setBusy(true);
    onError(null);
    const s = loadSession();
    const qs = new URLSearchParams(Object.entries(f).filter(([, v]) => v.trim()) as [string, string][]);
    try {
      const r = await fetch(`${RUNTIME_BASE}/api/backend/api/library/upload?${qs}`, {
        method: "POST", body: file,
        headers: { "content-type": "application/octet-stream", "x-file-name": encodeURIComponent(file.name), ...(s ? authHeaders(s.token) : {}) },
      });
      const body = await r.json().catch(() => ({}));
      if (!r.ok) { onError(body.detail || body.error || "The upload didn't go through."); return; }
      onQueued(file.name);
      setFile(null);
      setF({ doc_id: "", version: "", title: "", status: "effective", audience: "all" });
    } catch {
      onError("MDM Copilot is not reachable right now.");
    } finally {
      setBusy(false);
    }
  };

  if (!file) {
    return (
      <div className={`lib-drop ${over ? "over" : ""}`} role="button" tabIndex={0} onClick={() => input.current?.click()}
        onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && input.current?.click()}
        onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)}
        onDrop={(e) => { e.preventDefault(); setOver(false); pick(e.dataTransfer.files?.[0]); }}>
        <span className="lib-drop-icon"><CloudUpload size={22} /></span>
        <div><b>Add an SOP or a new version</b><span>Drop a file here or click to choose · {limits.supported.join(" ")} · up to {limits.max_mb} MB</span></div>
        <input ref={input} type="file" hidden accept={limits.supported.join(",")} onChange={(e) => { pick(e.target.files?.[0]); e.target.value = ""; }} />
      </div>
    );
  }
  return (
    <div className="lib-form">
      <div className="lib-form-file">
        <FileText size={18} /><div><b>{file.name}</b><span>{size(file.size)}</span></div>
        <button className="icon" onClick={() => setFile(null)} aria-label="Choose another file"><X size={16} /></button>
      </div>
      <p className="lib-hint">Leave a field empty to read it from the document. A newer version of an SOP that is already in the library replaces it; the older one is kept as superseded.</p>
      <div className="lib-grid">
        <label>Document ID<input value={f.doc_id} onChange={(e) => setF({ ...f, doc_id: e.target.value })} placeholder="e.g. SOP-MDM-013" maxLength={40} /></label>
        <label>Version<input value={f.version} onChange={(e) => setF({ ...f, version: e.target.value })} placeholder="e.g. 1.0" maxLength={12} /></label>
        <label className="wide">Title<input value={f.title} onChange={(e) => setF({ ...f, title: e.target.value })} placeholder="From the document" maxLength={200} /></label>
        <label>Status<select value={f.status} onChange={(e) => setF({ ...f, status: e.target.value })}>
          <option value="effective">Effective (in use)</option><option value="superseded">Superseded (history only)</option></select></label>
        <label>Who can see it<select value={f.audience} onChange={(e) => setF({ ...f, audience: e.target.value })}>
          <option value="all">Everyone</option><option value="mdm_team">MDM team only</option></select></label>
      </div>
      <div className="rv-actions">
        <button type="button" className="lib-primary" disabled={busy} onClick={send}>
          {busy ? <Loader2 size={15} className="spin" /> : <UploadCloud size={15} />} Add to library</button>
        <button type="button" className="rv-btn" disabled={busy} onClick={() => setFile(null)}>Cancel</button>
      </div>
    </div>
  );
}

function JobProgress({ job }: { job: Job }) {
  const at = job.kind === "remove" ? -1 : STEPS.indexOf(job.step || "");
  return (
    <div className="lib-job" role="status">
      <Loader2 size={16} className="spin" />
      <div>
        <b>{job.kind === "remove" ? `Removing ${job.doc_key ?? ""}` : job.file_name ?? "Document"}</b>
        <span>{job.state === "queued" ? "Waiting for the worker" : STEP_LABEL[job.step || ""] ?? job.step}…</span>
      </div>
      {job.kind === "ingest" && (
        <ol className="lib-steps" aria-label="Progress">
          {STEPS.map((s, i) => <li key={s} className={i < at ? "done" : i === at ? "now" : ""} title={STEP_LABEL[s]} />)}
        </ol>
      )}
    </div>
  );
}

function DocRow({ d, onReindex, onRemove }: { d: Doc; onReindex: () => void; onRemove: () => void }) {
  const [open, setOpen] = useState(false);
  const busy = d.state === "queued" || d.state === "processing";
  return (
    <li className={`lib-doc ${d.state}`}>
      <div className="lib-doc-main">
        <span className={`lib-doc-icon ${d.status === "superseded" ? "old" : ""}`}><FileText size={16} /></span>
        <div className="lib-doc-text">
          <b>{d.doc_id ? `${d.doc_id} v${d.version}` : d.file_name}<span>{d.title || (d.doc_id ? "" : "")}</span></b>
          <span className="rv-meta">
            {SOURCE_ICON[d.connector_kind] ?? <Database size={14} />} {d.connector_name}{d.file_name ? ` · ${d.file_name}` : ""}
            {d.state === "live" ? ` · ${d.chunks} passages` : ""}{d.updated_at ? ` · ${when(d.updated_at)}` : ""}
          </span>
        </div>
        <div className="lib-doc-tags">
          {d.state === "live" && <span className={`lib-pill ${d.status === "effective" ? "green" : "grey"}`}>{d.status === "effective" ? "Effective" : "Superseded"}</span>}
          {d.state === "failed" && <span className="lib-pill red"><XCircle size={12} /> Not indexed</span>}
          {busy && <span className="lib-pill brand"><Loader2 size={12} className="spin" /> {d.state === "queued" ? "Queued" : "Indexing"}</span>}
          {d.state === "live" && (d.verified
            ? <span className="lib-pill soft" title="Its tables matched the answer key exactly, so they also feed the approval and document rules"><ShieldCheck size={12} /> Checked</span>
            : <span className="lib-pill amber" title="No answer key: searchable and citable, but its tables do not feed the approval and document rules"><AlertTriangle size={12} /> Not checked</span>)}
          {d.audience === "mdm_team" && <span className="lib-pill soft">MDM team only</span>}
        </div>
        <div className="lib-doc-actions">
          {d.id !== null && <button type="button" className="icon" onClick={onReindex} disabled={busy} title="Index again"><RotateCw size={15} /></button>}
          <button type="button" className="icon danger" onClick={onRemove} disabled={busy || d.state !== "live"} title="Remove from the library"><Trash2 size={15} /></button>
        </div>
      </div>
      {d.state === "failed" && d.error && <div className="lib-doc-error"><XCircle size={14} /> {d.error}</div>}
      {d.warnings?.length > 0 && d.state === "live" && (
        <>
          <button type="button" className="rv-link lib-more" onClick={() => setOpen((v) => !v)}>{open ? "Hide notes" : `${d.warnings.length} note${d.warnings.length > 1 ? "s" : ""}`}</button>
          {open && <ul className="lib-notes">{d.warnings.map((w, i) => <li key={i}>{w}</li>)}</ul>}
        </>
      )}
    </li>
  );
}

function Sources({ data, onSync }: { data: { connectors: Connector[]; types: ConnectorType[] }; onSync: (c: Connector) => void }) {
  return (
    <>
      <ul className="lib-conns">
        {data.connectors.map((c) => (
          <li key={c.id} className="rv-card">
            <div className="lib-conn-top">
              <span className="lib-doc-icon">{SOURCE_ICON[c.kind] ?? <Database size={16} />}</span>
              <div className="lib-doc-text">
                <b>{c.name}<span>{c.label}</span></b>
                <span className="rv-meta">{c.location}</span>
              </div>
              <div className="lib-doc-tags">
                {c.problem ? <span className="lib-pill amber"><AlertTriangle size={12} /> Not ready</span> : <span className="lib-pill green"><CheckCircle2 size={12} /> Ready</span>}
                {c.proposed && <span className="lib-pill soft" title="Written against the vendor's API; not yet run against a live system">Proposed</span>}
              </div>
              {c.can_sync && <button type="button" className="rv-btn" disabled={!!c.problem} onClick={() => onSync(c)}><FolderSync size={15} /> Sync now</button>}
            </div>
            <p className="lib-conn-sum">{c.summary}</p>
            {c.problem && <div className="lib-doc-error amber"><AlertTriangle size={14} /> {c.problem}</div>}
            <div className="rv-meta lib-conn-meta">
              <span><b>{c.live ?? 0}</b> documents live</span>
              {!!c.failed && <span className="red">{c.failed} not indexed</span>}
              {c.can_sync && <span><Clock3 size={12} /> {c.last_sync_at ? `Last sync ${when(c.last_sync_at)}` : "Never synced"}{c.sync_minutes ? ` · every ${c.sync_minutes} min` : " · on demand"}</span>}
              {c.last_sync_result && <span>{c.last_sync_result.listed} found · {c.last_sync_result.queued} queued · {c.last_sync_result.removed} removed</span>}
              {c.last_error && <span className="red">{c.last_error}</span>}
            </div>
          </li>
        ))}
      </ul>
      {data.types.length > 0 && (
        <section className="lib-more-sources">
          <h3>More sources that can be connected</h3>
          <p className="rv-meta">Each one only lists and fetches documents; reading, checking and indexing are the same for every source.
            Add one with the <code>SOURCE_CONNECTORS</code> setting (secrets stay in environment variables).</p>
          <ul>
            {data.types.map((t) => (
              <li key={t.kind}>
                <b>{t.label}</b>{t.proposed && <span className="lib-pill soft">Proposed</span>}
                <span>{t.summary}</span>
                {t.needs.length > 0 && <code>{t.needs.join(", ")}</code>}
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}

function Activity({ jobs }: { jobs: Job[] }) {
  if (!jobs.length) return <div className="rv-empty"><b>Nothing yet</b><span>Uploads, syncs and removals show up here.</span></div>;
  return (
    <ul className="lib-acts">
      {jobs.map((j) => {
        const took = secs(j.started_at, j.finished_at);
        const what = j.kind === "sync" ? `Sync ${j.connector_id}` : j.kind === "remove" ? `Remove ${j.doc_key ?? j.file_name ?? ""}` : j.file_name ?? "Document";
        const r = j.result || {};
        return (
          <li key={j.id} className={j.state}>
            <span className="lib-act-icon">{j.state === "done" ? <CheckCircle2 size={16} /> : j.state === "failed" ? <XCircle size={16} /> : <Loader2 size={16} className="spin" />}</span>
            <div>
              <b>{what}</b>
              <span className="rv-meta">
                {j.state === "done" ? (j.kind === "sync" ? `${r.listed ?? 0} found · ${r.queued ?? 0} queued · ${r.already_indexed ?? 0} already indexed · ${r.removed ?? 0} removed`
                  : j.kind === "remove" ? `Removed${r.versions?.length ? ` · ${r.versions.join("; ")}` : ""}`
                  : `${r.doc_key} · ${r.chunks} passages · ${r.verified ? "checked" : "not checked"}${r.versions?.length ? ` · ${r.versions.join("; ")}` : ""}`)
                  : j.state === "failed" ? j.error : j.state === "queued" ? "Waiting for the worker" : STEP_LABEL[j.step || ""] ?? j.step}
              </span>
            </div>
            <span className="rv-meta lib-act-when">{when(j.created_at)}{took !== null ? ` · ${took.toFixed(0)} s` : ""}<br />{j.requested_by}</span>
          </li>
        );
      })}
    </ul>
  );
}
