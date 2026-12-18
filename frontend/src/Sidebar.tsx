// Saved chats: new chat, search, open, rename, delete. Grouped by last activity. Text is rendered as React text only.
import { useMemo, useState } from "react";
import { Check, MessageSquareText, PanelLeftClose, PanelLeftOpen, Pencil, Search, SquarePen, Trash2, X } from "lucide-react";
import { Avatar, UserMenu } from "./UserMenu";
import type { User } from "./lib/api";

export type ThreadItem = { thread_id: string; title: string; updated_at: string; turns: number; cost_inr: number };

type Props = {
  threads: ThreadItem[];
  activeId: string;
  collapsed: boolean;
  busy: boolean;
  onToggle: () => void;
  onNew: () => void;
  onOpen: (id: string) => void;
  onRename: (id: string, title: string) => void;
  onDelete: (id: string) => void;
  user: User;
  onSignOut: () => void;
};

const DAY = 86_400_000;

export function Sidebar({ threads, activeId, collapsed, busy, onToggle, onNew, onOpen, onRename, onDelete, user, onSignOut }: Props) {
  const [q, setQ] = useState("");
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null);

  const groups = useMemo(() => {
    const now = Date.now();
    const list = threads.filter((t) => t.title.toLowerCase().includes(q.trim().toLowerCase()));
    const age = (t: ThreadItem) => now - Date.parse(t.updated_at);
    return [
      { label: "Today", items: list.filter((t) => age(t) < DAY) },
      { label: "Yesterday", items: list.filter((t) => age(t) >= DAY && age(t) < 2 * DAY) },
      { label: "Past week", items: list.filter((t) => age(t) >= 2 * DAY && age(t) < 7 * DAY) },
      { label: "Older", items: list.filter((t) => age(t) >= 7 * DAY) },
    ].filter((g) => g.items.length);
  }, [threads, q]);

  if (collapsed) {
    return (
      <aside className="sidebar collapsed">
        <span className="logo" title="MDM Copilot">M</span>
        <button className="icon" title="Show chats" onClick={onToggle}><PanelLeftOpen size={18} /></button>
        <button className="icon" title="New chat" onClick={onNew} disabled={busy}><SquarePen size={18} /></button>
        <span className="sb-spacer" />
        <span title={user.name}><Avatar name={user.name} role={user.role} size="sm" /></span>
      </aside>
    );
  }

  const commit = () => {
    if (editing && draft.trim()) onRename(editing, draft.trim());
    setEditing(null);
  };

  return (
    <aside className="sidebar">
      <div className="sb-brand">
        <span className="logo">M</span>
        <div className="sb-brand-text">
          <div className="brand-name">MDM Copilot</div>
          <div className="brand-sub">Aranya Industries · demo</div>
        </div>
        <button className="icon" title="Hide chats" onClick={onToggle}><PanelLeftClose size={18} /></button>
      </div>
      <button className="sb-new" onClick={onNew} disabled={busy}><SquarePen size={16} /> New chat</button>
      <label className="sb-search">
        <Search size={14} />
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search chats" />
      </label>
      <div className="sb-list">
        {threads.length === 0 && <div className="sb-empty"><MessageSquareText size={18} />Your chats appear here after the first question.</div>}
        {groups.map((g) => (
          <div key={g.label}>
            <div className="sb-group">{g.label}</div>
            {g.items.map((t) => (
              <div key={t.thread_id} className={`sb-item ${t.thread_id === activeId ? "active" : ""}`}
                onClick={() => editing !== t.thread_id && onOpen(t.thread_id)} title={t.title}>
                {editing === t.thread_id ? (
                  <input className="sb-edit" autoFocus value={draft} onChange={(e) => setDraft(e.target.value)}
                    onClick={(e) => e.stopPropagation()} onBlur={commit}
                    onKeyDown={(e) => { if (e.key === "Enter") commit(); if (e.key === "Escape") setEditing(null); }} />
                ) : (
                  <>
                    <div className="sb-text">
                      <div className="sb-title">{t.title}</div>
                      <div className="sb-meta">{t.turns} question{t.turns === 1 ? "" : "s"} · ₹{t.cost_inr.toFixed(2)}</div>
                    </div>
                    {confirmDelete === t.thread_id ? (
                      <span className="sb-actions show" onClick={(e) => e.stopPropagation()}>
                        <button className="icon danger" title="Delete this chat" onClick={() => { onDelete(t.thread_id); setConfirmDelete(null); }}><Check size={14} /></button>
                        <button className="icon" title="Keep" onClick={() => setConfirmDelete(null)}><X size={14} /></button>
                      </span>
                    ) : (
                      <span className="sb-actions" onClick={(e) => e.stopPropagation()}>
                        <button className="icon" title="Rename" onClick={() => { setEditing(t.thread_id); setDraft(t.title); }}><Pencil size={13} /></button>
                        <button className="icon" title="Delete" onClick={() => setConfirmDelete(t.thread_id)}><Trash2 size={13} /></button>
                      </span>
                    )}
                  </>
                )}
              </div>
            ))}
          </div>
        ))}
      </div>
      <div className="sb-foot"><UserMenu user={user} onSignOut={onSignOut} up /></div>
    </aside>
  );
}
