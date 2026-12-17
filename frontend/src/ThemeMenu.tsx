import { useEffect, useRef, useState } from "react";
import { Check, Palette } from "lucide-react";
import { applyTheme, loadTheme, THEMES } from "./lib/theme";
import type { ThemeId } from "./lib/theme";

export function ThemeMenu() {
  const [theme, setTheme] = useState<ThemeId>(loadTheme);
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => applyTheme(theme), [theme]);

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

  return (
    <div className="theme-menu" ref={ref}>
      <button className="theme-btn" onClick={() => setOpen((o) => !o)} aria-haspopup="menu" aria-expanded={open}
        aria-label="Change theme" title="Change theme">
        <Palette size={18} />
      </button>
      {open && (
        <div className="theme-pop" role="menu">
          <div className="theme-pop-head">Theme</div>
          {THEMES.map((t) => (
            <button key={t.id} role="menuitemradio" aria-checked={theme === t.id}
              className={`theme-opt ${theme === t.id ? "on" : ""}`}
              onClick={() => { setTheme(t.id); setOpen(false); }}>
              <span className="theme-swatch" aria-hidden>
                {t.swatch.map((c) => <span key={c} style={{ background: c }} />)}
              </span>
              <span className="theme-opt-text">
                <span className="theme-opt-name">{t.label}</span>
                <span className="theme-opt-note">{t.note}</span>
              </span>
              {theme === t.id && <Check size={16} className="theme-check" />}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
