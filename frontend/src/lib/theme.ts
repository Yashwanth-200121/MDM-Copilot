// Visual themes. A theme is only a set of CSS variable overrides in themes.css, keyed by <html data-theme="…">.
// The app's own colours are --mdm-*; CopilotKit's chat reads shadcn-style variables (--background, --primary …),
// which themes.css maps onto the --mdm-* ones, so one switch restyles both.

export type ThemeId = "default" | "halloween" | "christmas" | "festival" | "midnight";

export type Theme = { id: ThemeId; label: string; note: string; dark: boolean; swatch: [string, string, string] };

export const THEMES: Theme[] = [
  { id: "default", label: "Welspun", note: "Welspun indigo on white", dark: false, swatch: ["#f5f7fb", "#2c2b7c", "#002071"] },
  { id: "halloween", label: "Halloween", note: "Pumpkin orange on night purple", dark: true, swatch: ["#17121f", "#ff7a1a", "#8b5cf6"] },
  { id: "christmas", label: "Christmas", note: "Holly red and pine green", dark: false, swatch: ["#f7f4ef", "#c0262d", "#17683a"] },
  { id: "festival", label: "Festival", note: "Diwali saffron, marigold and gold", dark: false, swatch: ["#fff8ee", "#d9480f", "#e0a100"] },
  { id: "midnight", label: "Midnight", note: "Dark mode, easy on the eyes", dark: true, swatch: ["#0f1420", "#5b8cff", "#e6ebf5"] },
];

const KEY = "mdm.theme";

export function loadTheme(): ThemeId {
  try {
    const saved = localStorage.getItem(KEY);
    if (saved && THEMES.some((t) => t.id === saved)) return saved as ThemeId;
  } catch { /* storage blocked: fall back to default */ }
  return "default";
}

export function applyTheme(id: ThemeId): void {
  const theme = THEMES.find((t) => t.id === id) ?? THEMES[0];
  const root = document.documentElement;
  root.dataset.theme = theme.id;
  // CopilotKit ships its own dark palette under .dark; dark themes turn it on and themes.css recolours it
  root.classList.toggle("dark", theme.dark);
  root.style.colorScheme = theme.dark ? "dark" : "light";
  try { localStorage.setItem(KEY, theme.id); } catch { /* not persisted, still applied */ }
}
