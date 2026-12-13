import { useEffect, useMemo, useState } from "react";
import { CopilotKit } from "@copilotkit/react-core/v2";
import { AGENT_ID, fetchUsers, RUNTIME_URL } from "./lib/api";
import type { DevUser } from "./lib/api";
import { Chat } from "./Chat";

const ROLE_LABEL: Record<DevUser["role"], string> = { requester: "Requester", approver: "Approver", mdm_team: "MDM team" };
const PERSONAS = ["ananya.shah@aranya.example", "rahul.iyer@aranya.example", "kavita.deshmukh@aranya.example",
  "nisha.patel@aranya.example", "rohan.bose@aranya.example", "saurabh.kulkarni@aranya.example"];

export default function App() {
  const [users, setUsers] = useState<DevUser[]>([]);
  const [email, setEmail] = useState<string>(() => localStorage.getItem("mdm.user") || PERSONAS[0]);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    fetchUsers().then(setUsers).catch(() => setErr("The MDM Copilot runtime is not reachable on :4200."));
  }, []);
  useEffect(() => localStorage.setItem("mdm.user", email), [email]);

  const user = users.find((u) => u.email === email);
  const headers = useMemo(() => ({ "x-user-email": email }), [email]);
  const sorted = useMemo(() => {
    const p = users.filter((u) => PERSONAS.includes(u.email));
    const rest = users.filter((u) => !PERSONAS.includes(u.email)).sort((a, b) => a.name.localeCompare(b.name));
    return [...p, ...rest];
  }, [users]);

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="logo">M</span>
          <div>
            <div className="brand-name">MDM Copilot</div>
            <div className="brand-sub">Vendor master SOPs &amp; change-request tracking · Aranya Industries (demo)</div>
          </div>
        </div>
        <label className="switcher" title="Dev role switcher: the runtime resolves the role from the entitlements file">
          <span>Signed in as</span>
          <select value={email} onChange={(e) => setEmail(e.target.value)}>
            {sorted.map((u) => (
              <option key={u.email} value={u.email}>
                {u.name} — {ROLE_LABEL[u.role]}
              </option>
            ))}
          </select>
        </label>
      </header>
      {err && <div className="banner">{err}</div>}
      {user && (
        <CopilotKit key={email} runtimeUrl={RUNTIME_URL} agent={AGENT_ID} headers={headers} enableInspector={false}>
          <Chat user={user} />
        </CopilotKit>
      )}
    </div>
  );
}
