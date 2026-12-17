// "/" = the runtime serves this app from the same address (Azure deployment); unset = local dev on :4200.
export const RUNTIME_BASE: string = (import.meta.env.VITE_RUNTIME_BASE || "http://localhost:4200").replace(/\/+$/, "");
export const RUNTIME_URL = `${RUNTIME_BASE}/api/copilotkit`;
export const AGENT_ID = "mdm_copilot";

export type Role = "requester" | "approver" | "mdm_team";
export type User = {
  user_id: string;
  email: string;
  name: string;
  role: Role;
  title: string | null;
  department: string | null;
};
export type Session = { token: string; user: User; exp: number };
export type DemoAccount = { email: string; name: string; role: Role; title: string | null };
export type AuthMeta = { demo_accounts: DemoAccount[]; demo_password: string; roles: Role[]; departments: string[]; min_password: number };

export const ROLE_LABEL: Record<Role, string> = { requester: "Requester", approver: "Approver", mdm_team: "MDM team" };

// ---------------------------------------------------------------- session (kept in localStorage between visits)
const KEY = "mdm.session";
let current: Session | null = null;
let onExpired: (() => void) | null = null;

function tokenExp(token: string): number {
  try {
    const p = JSON.parse(atob(token.split(".")[0].replace(/-/g, "+").replace(/_/g, "/")));
    return Number(p.exp) || 0;
  } catch {
    return 0;
  }
}

export function loadSession(): Session | null {
  try {
    const s = JSON.parse(localStorage.getItem(KEY) || "null") as Session | null;
    current = s && s.token && s.user && s.exp * 1000 > Date.now() ? s : null;
  } catch {
    current = null;
  }
  if (!current) localStorage.removeItem(KEY);
  return current;
}

export function saveSession(token: string, user: User): Session {
  current = { token, user, exp: tokenExp(token) };
  localStorage.setItem(KEY, JSON.stringify(current));
  return current;
}

export function clearSession(): void {
  current = null;
  localStorage.removeItem(KEY);
  localStorage.removeItem("mdm.user");          // the old dev role switcher's key
}

/** Called once by App: what to do when the runtime says the session is no longer valid. */
export function onSessionExpired(fn: () => void): void {
  onExpired = fn;
}

export function authHeaders(token: string): Record<string, string> {
  return { authorization: `Bearer ${token}` };
}

// ---------------------------------------------------------------- sign-in calls
async function post<T>(path: string, body: unknown): Promise<T> {
  let r: Response;
  try {
    r = await fetch(`${RUNTIME_BASE}${path}`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
  } catch {
    throw new Error("MDM Copilot is not reachable right now. Check that the runtime is running.");
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error((data as { error?: string }).error || `Something went wrong (${r.status}).`);
  return data as T;
}

export async function login(email: string, password: string): Promise<Session> {
  const r = await post<{ token: string; user: User }>("/api/auth/login", { email, password });
  return saveSession(r.token, r.user);
}

export async function signup(form: { name: string; email: string; password: string; role: Role; title: string; department: string }): Promise<Session> {
  const r = await post<{ token: string; user: User }>("/api/auth/signup", form);
  return saveSession(r.token, r.user);
}

export async function fetchAuthMeta(): Promise<AuthMeta> {
  const r = await fetch(`${RUNTIME_BASE}/api/auth/meta`);
  if (!r.ok) throw new Error(`meta ${r.status}`);
  return r.json();
}

/** REST call to the backend through the runtime, which checks the session and signs the caller's scope. */
export async function backend<T>(path: string, init: RequestInit = {}): Promise<{ status: number; body: T }> {
  const r = await fetch(`${RUNTIME_BASE}/api/backend${path}`, {
    ...init,
    headers: { "content-type": "application/json", ...(current ? authHeaders(current.token) : {}), ...(init.headers || {}) },
  });
  if (r.status === 401 && onExpired) onExpired();
  const body = (await r.json().catch(() => ({}))) as T;
  return { status: r.status, body };
}

export function safeParse<T>(s: unknown): T | null {
  if (typeof s !== "string") return (s as T) ?? null;
  try {
    return JSON.parse(s) as T;
  } catch {
    return null;
  }
}
