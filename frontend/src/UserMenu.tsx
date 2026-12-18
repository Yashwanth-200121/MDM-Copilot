import { useEffect, useRef, useState } from "react";
import { ChevronDown, IdCard, LogOut, Mail } from "lucide-react";
import { ROLE_LABEL } from "./lib/api";
import type { Role, User } from "./lib/api";

export function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  return ((parts[0]?.[0] || "") + (parts.length > 1 ? parts[parts.length - 1][0] : "")).toUpperCase() || "?";
}

export function Avatar({ name, role, size = "md" }: { name: string; role: Role; size?: "sm" | "md" | "lg" }) {
  return <span className={`avatar ${size} ${role}`} aria-hidden>{initials(name)}</span>;
}

export function UserMenu({ user, onSignOut, up = false }: { user: User; onSignOut: () => void; up?: boolean }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const click = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false); };
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", click);
    document.addEventListener("keydown", key);
    return () => {
      document.removeEventListener("mousedown", click);
      document.removeEventListener("keydown", key);
    };
  }, [open]);

  const sub = [user.title, user.department].filter(Boolean).join(" · ");
  return (
    <div className="user-menu" ref={ref}>
      <button className="user-btn" onClick={() => setOpen((o) => !o)} aria-haspopup="menu" aria-expanded={open}>
        <Avatar name={user.name} role={user.role} />
        <span className="user-btn-text">
          <span className="user-btn-name">{user.name}</span>
          <span className="user-btn-role">{ROLE_LABEL[user.role]}</span>
        </span>
        <ChevronDown size={16} className={open !== up ? "flip" : ""} />
      </button>
      {open && (
        <div className={`user-pop${up ? " up" : ""}`} role="menu">
          <div className="user-pop-head">
            <Avatar name={user.name} role={user.role} size="lg" />
            <div className="user-pop-id">
              <div className="user-pop-name">{user.name}</div>
              {sub && <div className="user-pop-sub">{sub}</div>}
              <span className={`role-tag ${user.role}`}>{ROLE_LABEL[user.role]}</span>
            </div>
          </div>
          <div className="user-pop-rows">
            <div><Mail size={14} />{user.email}</div>
            <div><IdCard size={14} />User ID {user.user_id}</div>
          </div>
          <button className="user-pop-out" role="menuitem" onClick={onSignOut}>
            <LogOut size={16} /> Sign out
          </button>
        </div>
      )}
    </div>
  );
}
