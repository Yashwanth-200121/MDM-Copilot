import { useCallback, useEffect, useMemo, useState } from "react";
import { CopilotKit } from "@copilotkit/react-core/v2";
import { AGENT_ID, authHeaders, clearSession, loadSession, onSessionExpired, RUNTIME_URL } from "./lib/api";
import type { Session } from "./lib/api";
import { AuthScreen } from "./AuthScreen";
import { Chat } from "./Chat";
import { UserMenu } from "./UserMenu";
import { ThemeMenu } from "./ThemeMenu";

export default function App() {
  const [session, setSession] = useState<Session | null>(loadSession);
  const [notice, setNotice] = useState<string | null>(null);

  const signOut = useCallback((why?: string) => {
    clearSession();
    setSession(null);
    setNotice(why ?? null);
  }, []);

  // the runtime answered 401 (token expired, or the runtime restarted with another key): back to sign-in
  useEffect(() => onSessionExpired(() => signOut("Your session has ended. Sign in again.")), [signOut]);
  useEffect(() => {
    if (!session) return;
    const t = setTimeout(() => signOut("Your session has ended. Sign in again."), Math.max(0, session.exp * 1000 - Date.now()));
    return () => clearTimeout(t);
  }, [session, signOut]);

  const headers = useMemo(() => (session ? authHeaders(session.token) : {}), [session]);

  if (!session) {
    return <AuthScreen notice={notice} onSignedIn={(s) => { setNotice(null); setSession(s); }} />;
  }
  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="logo">M</span>
          <div>
            <div className="brand-name">MDM Copilot</div>
            <div className="brand-sub">Vendor master SOPs &amp; batch tracking · Aranya Industries (demo)</div>
          </div>
        </div>
        <div className="topbar-right">
          <UserMenu user={session.user} onSignOut={() => signOut()} />
          <ThemeMenu />
        </div>
      </header>
      <CopilotKit key={session.user.email} runtimeUrl={RUNTIME_URL} agent={AGENT_ID} headers={headers} enableInspector={false}>
        <Chat user={session.user} />
      </CopilotKit>
    </div>
  );
}
