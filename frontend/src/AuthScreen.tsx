import { useEffect, useMemo, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import type React from "react";
import {
  AlertCircle, ArrowRight, BadgeCheck, BookOpenText, Briefcase, Building2, Database, Eye, EyeOff, FileText, Loader2,
  Lock, Mail, Route, ShieldCheck, User as UserIcon, Zap,
} from "lucide-react";
import { fetchAuthMeta, login, ROLE_LABEL, signup } from "./lib/api";
import type { AuthMeta, Role, Session } from "./lib/api";
import { Avatar } from "./UserMenu";

const ROLE_INFO: Record<Role, { icon: ReactNode; text: string }> = {
  requester: { icon: <FileText size={18} />, text: "Raise vendor change batches and track them" },
  approver: { icon: <BadgeCheck size={18} />, text: "Review and approve batches routed to you" },
  mdm_team: { icon: <Database size={18} />, text: "Validate, maintain and see every batch" },
};

const FALLBACK_DEPARTMENTS = ["Administration", "Finance", "Logistics", "Maintenance", "MDM", "Operations", "Procurement",
  "Projects", "Purchase", "R&D"];

function strength(pw: string): { score: number; label: string } {
  let s = 0;
  if (pw.length >= 8) s++;
  if (pw.length >= 12) s++;
  if (/[a-z]/.test(pw) && /[A-Z]/.test(pw)) s++;
  if (/\d/.test(pw) && /[^A-Za-z0-9]/.test(pw)) s++;
  return { score: pw ? Math.max(1, s) : 0, label: ["", "Weak", "Fair", "Good", "Strong"][pw ? Math.max(1, s) : 0] };
}

export function AuthScreen({ onSignedIn, notice }: { onSignedIn: (s: Session) => void; notice?: string | null }) {
  const [mode, setMode] = useState<"signin" | "signup">("signin");
  const [meta, setMeta] = useState<AuthMeta | null>(null);
  const [metaErr, setMetaErr] = useState(false);

  useEffect(() => {
    // retry quietly while the runtime/backend are still starting
    let stop = false;
    let timer: ReturnType<typeof setTimeout>;
    const load = () => fetchAuthMeta()
      .then((m) => { if (!stop) { setMeta(m); setMetaErr(false); } })
      .catch(() => { if (!stop) { setMetaErr(true); timer = setTimeout(load, 3000); } });
    load();
    return () => { stop = true; clearTimeout(timer); };
  }, []);

  return (
    <div className="auth">
      <aside className="auth-hero">
        <div className="auth-hero-inner">
          <img src="/brand/welspun-white.svg" alt="Welspun" className="auth-welspun" />
          <div className="brand">
            <div>
              <div className="brand-name">MDM Copilot</div>
              <div className="auth-hero-sub">Code Titans Technologies · demo</div>
            </div>
          </div>
          <h1>Your vendor master worklist, with a Copilot that knows the SOPs.</h1>
          <ul className="auth-points">
            <li><span><BookOpenText size={18} /></span>SOP answers grounded in the current version, with the passage cited</li>
            <li><span><Route size={18} /></span>Where every batch is, who holds it and how long against its SLA</li>
            <li><span><ShieldCheck size={18} /></span>Scoped to your role: you only see what you are allowed to see</li>
          </ul>
        </div>
        <div className="auth-hero-foot">Demo environment · sample data only</div>
      </aside>

      <main className="auth-main">
        <div className="auth-card">
          <div className="auth-tabs" role="tablist">
            <button role="tab" aria-selected={mode === "signin"} className={mode === "signin" ? "on" : ""} onClick={() => setMode("signin")}>
              Sign in
            </button>
            <button role="tab" aria-selected={mode === "signup"} className={mode === "signup" ? "on" : ""} onClick={() => setMode("signup")}>
              Create account
            </button>
          </div>
          {notice && mode === "signin" && <div className="auth-alert amber"><AlertCircle size={16} />{notice}</div>}
          {metaErr && <div className="auth-alert red"><AlertCircle size={16} />MDM Copilot is not reachable right now. Check that the runtime and backend are running.</div>}
          {mode === "signin"
            ? <SignIn meta={meta} onSignedIn={onSignedIn} onSwitch={() => setMode("signup")} />
            : <SignUp meta={meta} onSignedIn={onSignedIn} onSwitch={() => setMode("signin")} />}
        </div>
      </main>
    </div>
  );
}

function Field({ label, icon, children, hint }: { label: string; icon: ReactNode; children: ReactNode; hint?: ReactNode }) {
  return (
    <label className="field">
      <span className="field-label">{label}</span>
      <span className="field-box">
        <span className="field-icon">{icon}</span>
        {children}
      </span>
      {hint}
    </label>
  );
}

function PasswordInput({ value, onChange, autoComplete, placeholder }: {
  value: string; onChange: (v: string) => void; autoComplete: string; placeholder?: string;
}) {
  const [show, setShow] = useState(false);
  const [caps, setCaps] = useState(false);
  const capsCheck = (e: React.KeyboardEvent<HTMLInputElement>) => setCaps(e.getModifierState?.("CapsLock") ?? false);
  return (
    <>
      <input type={show ? "text" : "password"} value={value} onChange={(e) => onChange(e.target.value)}
        autoComplete={autoComplete} placeholder={placeholder} required onKeyUp={capsCheck} onKeyDown={capsCheck}
        onBlur={() => setCaps(false)} />
      {caps && <span className="caps-hint" role="status">Caps Lock is on</span>}
      <button type="button" className="field-eye" onClick={() => setShow((s) => !s)} aria-label={show ? "Hide password" : "Show password"}>
        {show ? <EyeOff size={16} /> : <Eye size={16} />}
      </button>
    </>
  );
}

function SignIn({ meta, onSignedIn, onSwitch }: { meta: AuthMeta | null; onSignedIn: (s: Session) => void; onSwitch: () => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  async function go(e: string, p: string, who: string) {
    setBusy(who);
    setErr(null);
    try {
      onSignedIn(await login(e, p));
    } catch (x) {
      setErr((x as Error).message);
      setBusy(null);
    }
  }
  const submit = (ev: FormEvent) => {
    ev.preventDefault();
    go(email, password, "form");
  };

  return (
    <>
      <h2>Welcome back</h2>
      <p className="auth-lead">Sign in to ask about SOPs and track your batches.</p>
      <form onSubmit={submit} className="auth-form">
        <Field label="E-mail" icon={<Mail size={16} />}>
          <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="username"
            placeholder="you@company.com" required autoFocus />
        </Field>
        <Field label="Password" icon={<Lock size={16} />}>
          <PasswordInput value={password} onChange={setPassword} autoComplete="current-password" placeholder="Your password" />
        </Field>
        {err && <div className="auth-alert red"><AlertCircle size={16} />{err}</div>}
        <button className="btn primary auth-submit" disabled={!!busy}>
          {busy === "form" ? <Loader2 size={16} className="spin" /> : <>Sign in <ArrowRight size={16} /></>}
        </button>
      </form>
      <p className="auth-switch">New here? <button type="button" onClick={onSwitch}>Create an account</button></p>

      {meta && meta.demo_accounts.length > 0 && (
        <section className="demo">
          <div className="demo-head"><span><Zap size={12} /> or try a demo account · one click, no password</span></div>
          <div className="demo-grid">
            {meta.demo_accounts.map((a) => (
              <button key={a.email} type="button" className="demo-card" disabled={!!busy}
                onClick={() => go(a.email, meta.demo_password, a.email)} title={`Sign in as ${a.name}`}>
                {busy === a.email ? <span className="avatar sm"><Loader2 size={14} className="spin" /></span> : <Avatar name={a.name} role={a.role} size="sm" />}
                <span className="demo-text">
                  <span className="demo-name">{a.name}</span>
                  <span className="demo-title">{a.title}</span>
                </span>
                <span className={`role-tag ${a.role}`}>{ROLE_LABEL[a.role]}</span>
              </button>
            ))}
          </div>
          <p className="demo-note">All seeded demo users share the password <code>{meta.demo_password}</code>.</p>
        </section>
      )}
    </>
  );
}

function SignUp({ meta, onSignedIn, onSwitch }: { meta: AuthMeta | null; onSignedIn: (s: Session) => void; onSwitch: () => void }) {
  const [form, setForm] = useState({ name: "", email: "", password: "", role: "requester" as Role, title: "", department: "" });
  const roles: Role[] = meta?.roles?.length ? meta.roles : ["requester"];
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const set = <K extends keyof typeof form>(k: K, v: (typeof form)[K]) => setForm((f) => ({ ...f, [k]: v }));
  const min = meta?.min_password ?? 8;
  const pw = useMemo(() => strength(form.password), [form.password]);
  const departments = meta?.departments ?? FALLBACK_DEPARTMENTS;

  async function submit(ev: FormEvent) {
    ev.preventDefault();
    if (form.password.length < min) return setErr(`Use a password of at least ${min} characters.`);
    setBusy(true);
    setErr(null);
    try {
      onSignedIn(await signup(form));
    } catch (x) {
      setErr((x as Error).message);
      setBusy(false);
    }
  }

  return (
    <>
      <h2>Create your account</h2>
      <p className="auth-lead">{roles.length > 1 ? "Pick the role you want to try MDM Copilot as." : "Raise and track vendor master requests, and ask the SOPs."}</p>
      <form onSubmit={submit} className="auth-form">
        <Field label="Full name" icon={<UserIcon size={16} />}>
          <input value={form.name} onChange={(e) => set("name", e.target.value)} autoComplete="name" placeholder="e.g. Priya Raman" required maxLength={80} autoFocus />
        </Field>
        <Field label="E-mail" icon={<Mail size={16} />}>
          <input type="email" value={form.email} onChange={(e) => set("email", e.target.value)} autoComplete="email" placeholder="you@company.com" required />
        </Field>

        {roles.length > 1 ? (
        <div className="field">
          <span className="field-label">Role</span>
          <div className="role-pick" role="radiogroup">
            {roles.map((r) => (
              <button key={r} type="button" role="radio" aria-checked={form.role === r}
                className={`role-opt ${r}${form.role === r ? " on" : ""}`} onClick={() => set("role", r)}>
                <span className="role-opt-icon">{ROLE_INFO[r].icon}</span>
                <span className="role-opt-name">{ROLE_LABEL[r]}</span>
                <span className="role-opt-text">{ROLE_INFO[r].text}</span>
              </button>
            ))}
          </div>
        </div>
        ) : (
          <p className="auth-fine auth-role-note"><ShieldCheck size={15} /><span>You join as a <b>{ROLE_LABEL[roles[0]]}</b> and see only your own
            batches. Approver or MDM team access is given by the MDM team.</span></p>
        )}

        <div className="field-row">
          <Field label="Department" icon={<Building2 size={16} />}>
            <select value={form.department} onChange={(e) => set("department", e.target.value)}>
              <option value="">Select…</option>
              {departments.map((d) => <option key={d} value={d}>{d}</option>)}
            </select>
          </Field>
          <Field label="Job title" icon={<Briefcase size={16} />}>
            <input value={form.title} onChange={(e) => set("title", e.target.value)} autoComplete="organization-title" placeholder="e.g. Buyer" maxLength={80} />
          </Field>
        </div>

        <Field label="Password" icon={<Lock size={16} />} hint={
          <span className="pw-meter" data-score={pw.score}>
            <span /><span /><span /><span />
            <em>{form.password ? pw.label : `At least ${min} characters`}</em>
          </span>
        }>
          <PasswordInput value={form.password} onChange={(v) => set("password", v)} autoComplete="new-password" placeholder="Choose a password" />
        </Field>

        {err && <div className="auth-alert red"><AlertCircle size={16} />{err}</div>}
        <button className="btn primary auth-submit" disabled={busy}>
          {busy ? <Loader2 size={16} className="spin" /> : <>Create account <ArrowRight size={16} /></>}
        </button>
        {form.role === "approver" && (
          <p className="auth-fine">New approvers start with no batches routed to them; SOP questions work right away.</p>
        )}
      </form>
      <p className="auth-switch">Already have an account? <button type="button" onClick={onSwitch}>Sign in</button></p>
    </>
  );
}
