// Review answers (MDM team only): every thumbs up / down on a Copilot answer lands here as a pending example.
// Nothing changes how the Copilot answers until a reviewer approves one and says what it teaches:
//   Route     — questions worded like this one take this route (a thumbs down usually means the route was wrong)
//   Passages  — questions close in meaning to this one get these SOP passages first, while that SOP version is current
// Approved examples can be retired; rejected or retired ones reopened. "Export to test set" downloads the reviewed SOP
// examples in the golden test set's shape (backend/app/api/learning.py, backend/app/learning/store.py).
import { useCallback, useEffect, useState } from "react";
import { Archive, Check, Download, RefreshCw, RotateCcw, ThumbsDown, ThumbsUp, X } from "lucide-react";
import { authHeaders, backend, loadSession, RUNTIME_BASE } from "./lib/api";
import { Passage } from "./Passage";

type PassageRef = { chunk_id: string; source_id: string; doc_id: string | null; version: string | null; label: string;
  cited: boolean; current?: boolean };
type Example = {
  id: number; vote: "up" | "down"; comment: string | null; submitted_by: string; submitted_role: string; question: string;
  answer: string; route: string; router: string | null; had_batch: boolean; passages: PassageRef[]; state: State;
  use_route: boolean; correct_route: string | null; use_passages: boolean; chosen_chunks: string[]; reviewer: string | null;
  review_note: string | null; reviewed_at: string | null; created_at: string; updated_at: string;
};
type State = "pending" | "approved" | "rejected" | "retired";
type Counts = Record<State, number> & { pending_down: number };

const STATES: { key: State; label: string }[] = [
  { key: "pending", label: "To review" }, { key: "approved", label: "Approved" },
  { key: "rejected", label: "Rejected" }, { key: "retired", label: "Retired" },
];
const ROUTE_LABEL: Record<string, string> = {
  sop: "SOP question", status: "One batch's status", status_list: "List of batches", sla_list: "SLA breaches",
  check: "Missing items check", remind: "Send a reminder", escalate: "Escalate", search: "Find a batch by vendor",
  smalltalk: "Small talk", help: "What the Copilot can do", off_topic: "Not about the SOPs", refused: "Refused",
};
const ROLE_LABEL: Record<string, string> = { requester: "Requester", approver: "Approver", mdm_team: "MDM team" };
const when = (iso: string | null) => (iso ? new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "");

export function ReviewPage({ onCount }: { onCount?: (n: number) => void }) {
  const [state, setState] = useState<State>("pending");
  const [items, setItems] = useState<Example[] | null>(null);
  const [counts, setCounts] = useState<Counts | null>(null);
  const [routes, setRoutes] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    const r = await backend<{ items?: Example[]; counts?: Counts; routes?: string[]; detail?: string }>(`/api/learning/examples?state=${state}`);
    if (r.status !== 200) { setError(r.body.detail || "Couldn't load the answers to review."); setItems([]); return; }
    setError(null);
    setItems(r.body.items || []);
    setCounts(r.body.counts || null);
    setRoutes(r.body.routes || []);
    onCount?.(r.body.counts?.pending ?? 0);
  }, [state, onCount]);
  useEffect(() => { setItems(null); load(); }, [load]);

  const exportSet = async () => {
    const s = loadSession();
    const r = await fetch(`${RUNTIME_BASE}/api/backend/api/learning/export`, { headers: s ? authHeaders(s.token) : {} });
    if (!r.ok) { setError("Couldn't export the reviewed answers."); return; }
    const url = URL.createObjectURL(new Blob([await r.text()], { type: "text/yaml" }));
    const a = document.createElement("a");
    a.href = url; a.download = "learned_examples.yaml"; a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="rv">
      <div className="rv-head">
        <div>
          <h1>Review answers</h1>
          <p>Answers people rated with a thumbs up or down. Approving one teaches the Copilot for questions like it;
            until then nothing changes.</p>
        </div>
        <div className="rv-head-actions">
          <button type="button" className="rv-btn" onClick={load} title="Refresh"><RefreshCw size={15} /></button>
          <button type="button" className="rv-btn" onClick={exportSet} title="Download reviewed SOP answers in the test set's format">
            <Download size={15} /> Export to test set
          </button>
        </div>
      </div>
      <nav className="rv-tabs" role="tablist">
        {STATES.map((s) => (
          <button key={s.key} role="tab" aria-selected={state === s.key} className={state === s.key ? "on" : ""} onClick={() => setState(s.key)}>
            {s.label}{counts ? <span className="rv-count">{counts[s.key]}</span> : null}
          </button>
        ))}
      </nav>
      {error && <div className="rv-error" role="alert">{error}</div>}
      {items === null ? <div className="rv-empty">Loading…</div>
        : items.length === 0 ? (
          <div className="rv-empty">
            <b>{state === "pending" ? "Nothing to review" : "Nothing here yet"}</b>
            <span>{state === "pending" ? "Thumbs up or down on any Copilot answer shows up here." : "Reviewed answers appear here."}</span>
          </div>
        ) : (
          <ul className="rv-list">
            {items.map((ex) => <ExampleCard key={ex.id} ex={ex} routes={routes} onDone={load} />)}
          </ul>
        )}
    </div>
  );
}

function ExampleCard({ ex, routes, onDone }: { ex: Example; routes: string[]; onDone: () => void }) {
  const cited = ex.passages.filter((p) => p.cited).map((p) => p.chunk_id);
  const [route, setRoute] = useState(ex.correct_route || (routes.includes(ex.route) ? ex.route : "sop"));
  const [useRoute, setUseRoute] = useState(ex.state === "pending" ? ex.vote === "up" : ex.use_route);
  const [usePassages, setUsePassages] = useState(ex.state === "pending" ? ex.vote === "up" && ex.route === "sop" && cited.length > 0 : ex.use_passages);
  const [chunks, setChunks] = useState<string[]>(ex.state === "pending" ? cited : ex.chosen_chunks);
  const [note, setNote] = useState("");
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const pending = ex.state === "pending";
  const sopRoute = (useRoute ? route : ex.route) === "sop";

  const act = async (path: string, body: object) => {
    setBusy(true); setError(null);
    const r = await backend<{ detail?: string }>(`/api/learning/examples/${ex.id}/${path}`, { method: "POST", body: JSON.stringify(body) });
    setBusy(false);
    if (r.status !== 200) { setError(r.body.detail || "That didn't work. Please try again."); return; }
    onDone();
  };
  const approve = () => act("approve", { use_route: useRoute, route, use_passages: usePassages && sopRoute, chunks, note: note || null });
  const toggleChunk = (id: string) => setChunks((c) => (c.includes(id) ? c.filter((x) => x !== id) : [...c, id]));

  return (
    <li className={`rv-card vote-${ex.vote}`}>
      <div className="rv-card-top">
        <span className={`rv-vote ${ex.vote}`} title={ex.vote === "up" ? "Rated helpful" : "Rated not helpful"}>
          {ex.vote === "up" ? <ThumbsUp size={14} /> : <ThumbsDown size={14} />}
        </span>
        <div className="rv-q">
          <b>{ex.question}</b>
          <span className="rv-meta">
            {ROLE_LABEL[ex.submitted_role] || ex.submitted_role} · {ex.submitted_by} · {when(ex.updated_at)}
            {ex.had_batch && " · follow-up to a batch"}
          </span>
        </div>
      </div>
      <div className="rv-route">
        Answered as <span className="rv-pill">{ROUTE_LABEL[ex.route] || ex.route || "unknown"}</span>
        {ex.router && <span className="rv-dim">routed by {ex.router === "rules" ? "rules" : ex.router === "learned" ? "an approved example" : "the model"}</span>}
      </div>
      {ex.comment && <div className="rv-comment">“{ex.comment}”</div>}
      <button type="button" className="rv-link" onClick={() => setOpen((v) => !v)}>{open ? "Hide the answer" : "Show the answer"}</button>
      {open && <div className="rv-answer"><Passage content={ex.answer || "(no text)"} /></div>}

      {pending ? (
        <div className="rv-teach">
          <div className="rv-teach-row">
            <label className="rv-check">
              <input type="checkbox" checked={useRoute} onChange={(e) => setUseRoute(e.target.checked)} />
              <span><b>Teach the route.</b> Questions worded like this one go to</span>
            </label>
            <select value={route} onChange={(e) => { setRoute(e.target.value); setUseRoute(true); }} aria-label="Correct route">
              {routes.map((r) => <option key={r} value={r}>{ROUTE_LABEL[r] || r}</option>)}
            </select>
          </div>
          {ex.passages.length > 0 && (
            <div className="rv-teach-row col">
              <label className="rv-check">
                <input type="checkbox" checked={usePassages && sopRoute} disabled={!sopRoute} onChange={(e) => setUsePassages(e.target.checked)} />
                <span><b>Teach the passages.</b> Similar questions get these SOP passages first, while that SOP version is current:</span>
              </label>
              <ul className="rv-passages">
                {ex.passages.map((p) => (
                  <li key={p.chunk_id}>
                    <label>
                      <input type="checkbox" checked={chunks.includes(p.chunk_id)} disabled={!usePassages || !sopRoute} onChange={() => toggleChunk(p.chunk_id)} />
                      <b>{p.source_id}</b> {p.label || p.chunk_id}
                      {p.cited && <span className="rv-tag">cited</span>}
                      {p.current === false && <span className="rv-tag warn">SOP changed</span>}
                    </label>
                  </li>
                ))}
              </ul>
            </div>
          )}
          <input className="rv-note" value={note} onChange={(e) => setNote(e.target.value)} maxLength={500}
            placeholder={ex.vote === "down" ? "What was wrong? (optional, kept with the example)" : "Note (optional)"} />
          {error && <div className="rv-error" role="alert">{error}</div>}
          <div className="rv-actions">
            <button type="button" className="rv-approve" disabled={busy || (!useRoute && !(usePassages && sopRoute))} onClick={approve}>
              <Check size={15} /> Approve
            </button>
            <button type="button" className="rv-reject" disabled={busy} onClick={() => act("reject", { note: note || null })}>
              <X size={15} /> Reject
            </button>
          </div>
        </div>
      ) : (
        <div className="rv-teach done">
          {ex.state === "approved" && (
            <div className="rv-taught">
              Teaches: {[ex.use_route && `route → ${ROUTE_LABEL[ex.correct_route || ""] || ex.correct_route}`,
                ex.use_passages && `${ex.chosen_chunks.length} passage${ex.chosen_chunks.length === 1 ? "" : "s"}`].filter(Boolean).join(" · ")}
              {ex.use_passages && ex.passages.some((p) => ex.chosen_chunks.includes(p.chunk_id) && p.current === false) &&
                <span className="rv-tag warn">SOP changed: passages no longer used</span>}
            </div>
          )}
          <div className="rv-meta">{ex.state === "approved" ? "Approved" : ex.state === "rejected" ? "Rejected" : "Retired"} by {ex.reviewer} · {when(ex.reviewed_at)}
            {ex.review_note && <> · “{ex.review_note}”</>}</div>
          {error && <div className="rv-error" role="alert">{error}</div>}
          <div className="rv-actions">
            {ex.state === "approved"
              ? <button type="button" className="rv-reject" disabled={busy} onClick={() => act("retire", {})}><Archive size={15} /> Retire</button>
              : <button type="button" className="rv-btn" disabled={busy} onClick={() => act("reopen", {})}><RotateCcw size={15} /> Reopen</button>}
          </div>
        </div>
      )}
    </li>
  );
}
