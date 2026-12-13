export const RUNTIME_BASE: string = import.meta.env.VITE_RUNTIME_BASE || "http://localhost:4200";
export const RUNTIME_URL = `${RUNTIME_BASE}/api/copilotkit`;
export const AGENT_ID = "mdm_copilot";

export type DevUser = { email: string; name: string; role: "requester" | "approver" | "mdm_team" };

export async function fetchUsers(): Promise<DevUser[]> {
  const r = await fetch(`${RUNTIME_BASE}/api/users`);
  if (!r.ok) throw new Error(`users ${r.status}`);
  return r.json();
}

/** REST call to the backend through the runtime, which signs the caller's scope. */
export async function backend<T>(email: string, path: string, init: RequestInit = {}): Promise<{ status: number; body: T }> {
  const r = await fetch(`${RUNTIME_BASE}/api/backend${path}`, {
    ...init,
    headers: { "content-type": "application/json", "x-user-email": email, ...(init.headers || {}) },
  });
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
