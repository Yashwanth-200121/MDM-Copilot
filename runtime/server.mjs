// MDM Copilot runtime (ARCHITECTURE.md §1, §10). CopilotKit v2 runtime between the React frontend and the FastAPI
// AG-UI backend (verified against @copilotkit/runtime 1.70.3), with sign-in:
//   - POST /api/auth/login and /api/auth/signup check the password with the backend (/auth/*, internal token) and
//     return a session token: base64url(JSON {email, role, name, uid, exp}) + "." + HMAC-SHA256 over it
//   - the browser sends that token as `Authorization: Bearer ...` (CopilotKit `headers`); every browser-sent scope
//     header is stripped, so the role always comes from the token the runtime itself signed
//   - the backend receives x-user-email, x-user-role, x-scope-iat, x-scope-sig = HMAC-SHA256(email|role|iat), x-internal-token
//   - /api/backend/* is proxied with the same signed headers (action confirm/cancel, source drawer, threads, health)

import crypto from "node:crypto";
import { Readable } from "node:stream";
import { fileURLToPath } from "node:url";

import cors from "cors";
import express from "express";
import { HttpAgent } from "@ag-ui/client";
import { CopilotRuntime } from "@copilotkit/runtime/v2";
import { createCopilotExpressHandler } from "@copilotkit/runtime/v2/express";

import { SavedChatRunner } from "./history-runner.mjs";

export const AGENT_ID = "mdm_copilot";
const BASE_PATH = "/api/copilotkit";
export const STRIPPED = ["x-user-email", "x-user-role", "x-scope-iat", "x-scope-sig", "x-internal-token"];
export const SIGNED = ["x-user-email", "x-user-role", "x-scope-iat", "x-scope-sig", "x-internal-token"];

export function signScope(email, role, iat, key) {
  return crypto.createHmac("sha256", key).update(`${email.toLowerCase()}|${role}|${iat}`).digest("hex");
}

const b64url = (buf) => Buffer.from(buf).toString("base64url");

/** Session token = payload.signature, both base64url. Payload: {email, role, name, uid, exp (unix s)}. */
export function issueSession(user, key, ttlS, now = Math.floor(Date.now() / 1000)) {
  const payload = b64url(JSON.stringify({ email: user.email.toLowerCase(), role: user.role, name: user.name,
    uid: user.user_id, exp: now + ttlS }));
  return `${payload}.${b64url(crypto.createHmac("sha256", key).update(payload).digest())}`;
}

/** Returns the session payload, or null when the token is missing, tampered with or expired. */
export function verifySession(token, key, now = Math.floor(Date.now() / 1000)) {
  const [payload, sig, extra] = String(token || "").split(".");
  if (!payload || !sig || extra !== undefined) return null;
  const want = crypto.createHmac("sha256", key).update(payload).digest();
  const got = Buffer.from(sig, "base64url");
  if (got.length !== want.length || !crypto.timingSafeEqual(got, want)) return null;
  try {
    const s = JSON.parse(Buffer.from(payload, "base64url").toString("utf-8"));
    return s && typeof s.email === "string" && typeof s.role === "string" && Number(s.exp) > now ? s : null;
  } catch {
    return null;
  }
}

export function createApp(env = process.env) {
  const BACKEND_URL = env.BACKEND_URL || "http://127.0.0.1:8200";
  const INTERNAL_TOKEN = env.INTERNAL_TOKEN || "dev";
  const SIGNING_KEY = env.SCOPE_SIGNING_KEY || env.INTERNAL_TOKEN || "dev";
  // its own key when set, so a leaked scope signature can never be replayed as a session
  const SESSION_KEY = env.SESSION_SIGNING_KEY || `session|${SIGNING_KEY}`;
  const SESSION_TTL_S = Math.round((Number(env.SESSION_TTL_HOURS) || 12) * 3600);
  const ORIGINS = (env.ALLOWED_ORIGINS || "http://localhost:5175,http://127.0.0.1:5175").split(",").map((s) => s.trim());

  function scopeMiddleware(req, res, next) {
    for (const h of STRIPPED) delete req.headers[h];
    const auth = String(req.headers.authorization || "");
    delete req.headers.authorization;
    const session = verifySession(auth.startsWith("Bearer ") ? auth.slice(7) : "", SESSION_KEY);
    if (!session) return res.status(401).json({ error: "Your session has ended. Sign in again." });
    const iat = Math.floor(Date.now() / 1000);
    Object.assign(req.headers, {
      "x-user-email": session.email,
      "x-user-role": session.role,
      "x-scope-iat": String(iat),
      "x-scope-sig": signScope(session.email, session.role, iat, SIGNING_KEY),
      "x-internal-token": INTERNAL_TOKEN,
    });
    req.user = session;
    next();
  }

  /** POST/GET to the backend's internal /auth/* endpoints; passes the backend's status and JSON through. */
  async function backendAuth(path, body) {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 15_000);
    try {
      const r = await fetch(`${BACKEND_URL}/auth/${path}`, {
        method: body ? "POST" : "GET", signal: ctl.signal,
        headers: { "x-internal-token": INTERNAL_TOKEN, ...(body ? { "content-type": "application/json" } : {}) },
        body: body ? JSON.stringify(body) : undefined,
      });
      return { status: r.status, body: await r.json().catch(() => ({})) };
    } finally {
      clearTimeout(timer);
    }
  }

  const sessionReply = (u) => ({
    token: issueSession(u, SESSION_KEY, SESSION_TTL_S),
    user: { user_id: u.user_id, email: u.email, name: u.name, role: u.role, title: u.title ?? null, department: u.department ?? null },
  });

  // STATIC_DIR: the built frontend, served from this same address (Azure deployment). Unset in local dev.
  const STATIC_DIR = env.STATIC_DIR || "";

  const app = express();
  app.disable("x-powered-by");
  app.use(cors((req, cb) => {
    const o = req.headers.origin;
    // a request from the page this runtime serves itself is same-origin, never cross-site
    const self = STATIC_DIR && o && (o === `https://${req.headers.host}` || o === `http://${req.headers.host}`);
    cb(!o || self || ORIGINS.includes(o) ? null : new Error(`Origin not allowed: ${o}`), {
      origin: true, credentials: true, allowedHeaders: ["content-type", "accept", "authorization", "last-event-id", "x-file-name"],
    });
  }));
  app.use((req, res, next) => {
    const t = Date.now();
    res.on("finish", () => console.log(`${req.method} ${req.originalUrl.split("?")[0]} ${res.statusCode} ${Date.now() - t}ms`));
    next();
  });

  app.get("/healthz", (_req, res) => res.json({ status: "ok", backend: BACKEND_URL }));

  // ---------------------------------------------------------------- sign-in (no session needed)
  const authJson = express.json({ limit: "8kb" });
  const authRoute = (path, pick) => async (req, res) => {
    try {
      const r = await backendAuth(path, pick(req.body || {}));
      if (r.status !== 200) return res.status(r.status).json({ error: r.body.error || r.body.detail || "Could not sign in." });
      res.json(sessionReply(r.body));
    } catch (err) {
      console.error(`[auth] ${path}: ${err.message}`);
      res.status(502).json({ error: "The MDM Copilot backend is not reachable." });
    }
  };
  const str = (v) => (typeof v === "string" ? v : "");
  app.post("/api/auth/login", authJson, authRoute("login", (b) => ({ email: str(b.email), password: str(b.password) })));
  app.post("/api/auth/signup", authJson, authRoute("signup", (b) => ({
    name: str(b.name), email: str(b.email), password: str(b.password), role: str(b.role),
    title: str(b.title) || null, department: str(b.department) || null,
  })));
  app.get("/api/auth/meta", async (_req, res) => {
    try {
      const r = await backendAuth("meta");
      res.status(r.status).json(r.body);
    } catch {
      res.status(502).json({ error: "The MDM Copilot backend is not reachable." });
    }
  });
  app.get("/api/me", scopeMiddleware, (req, res) =>
    res.json({ email: req.user.email, name: req.user.name, role: req.user.role, user_id: req.user.uid, exp: req.user.exp }));

  const runtime = new CopilotRuntime({
    // a factory: a fresh agent per request so forwarded scope headers never leak between users
    agents: () => ({ [AGENT_ID]: new HttpAgent({ url: `${BACKEND_URL}/agent`, headers: { "x-internal-token": INTERNAL_TOKEN } }) }),
    forwardHeaders: { allow: SIGNED },
    runner: new SavedChatRunner({ backendUrl: BACKEND_URL }),
  });
  app.use(BASE_PATH, scopeMiddleware);
  app.use(createCopilotExpressHandler({ runtime, basePath: BASE_PATH, cors: false }));

  // SOP library upload: the file's bytes pass through as they are (the JSON proxy below is capped at 64 kB).
  // The backend checks the role (MDM team), size, type and content; this only forwards with the signed scope.
  const UPLOAD_MB = Number(env.INGEST_MAX_MB) || 25;
  app.post("/api/backend/api/library/upload", scopeMiddleware,
    express.raw({ type: () => true, limit: `${UPLOAD_MB + 1}mb` }), async (req, res) => {
      const headers = { "content-type": "application/octet-stream", "x-file-name": String(req.headers["x-file-name"] || "") };
      for (const h of SIGNED) if (req.headers[h]) headers[h] = req.headers[h];
      const qs = req.originalUrl.includes("?") ? req.originalUrl.slice(req.originalUrl.indexOf("?")) : "";
      try {
        const up = await fetch(`${BACKEND_URL}/api/library/upload${qs}`, {
          method: "POST", headers, body: Buffer.isBuffer(req.body) ? req.body : Buffer.alloc(0),
          signal: AbortSignal.timeout(120_000),
        });
        res.status(up.status).set("content-type", up.headers.get("content-type") || "application/json").send(await up.text());
      } catch (err) {
        console.error(`[upload] ${err.message}`);
        res.status(502).json({ error: "Backend unreachable" });
      }
    });

  app.use("/api/backend", scopeMiddleware, express.json({ limit: "64kb" }), async (req, res) => {
    if (!req.path.startsWith("/api/")) return res.status(404).json({ error: "Not found" });
    const headers = {};
    for (const h of ["accept", ...SIGNED]) if (req.headers[h]) headers[h] = req.headers[h];
    const hasBody = req.method !== "GET" && req.body && Object.keys(req.body).length;
    if (hasBody) headers["content-type"] = "application/json";
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 30_000);
    try {
      const up = await fetch(`${BACKEND_URL}${req.url}`, {
        method: req.method, headers, body: hasBody ? JSON.stringify(req.body) : undefined, signal: ctl.signal,
      });
      const ct = up.headers.get("content-type") || "application/json";
      if (ct.includes("text/event-stream") && up.body) {
        clearTimeout(timer);
        res.status(up.status).set({ "content-type": ct, "cache-control": "no-cache", "x-accel-buffering": "no" });
        Readable.fromWeb(up.body).pipe(res);
        return;
      }
      const text = await up.text();
      res.status(up.status).set("content-type", ct).send(text);
    } catch (err) {
      if (!res.headersSent) res.status(502).json({ error: "Backend unreachable" });
      console.error(`[proxy] ${req.method} ${req.originalUrl}: ${err.message}`);
    } finally {
      clearTimeout(timer);
    }
  });

  if (STATIC_DIR) {
    app.use(express.static(STATIC_DIR, { index: "index.html", maxAge: "1h" }));
    app.get(/^\/(?!api\/).*/, (_req, res) => res.sendFile("index.html", { root: STATIC_DIR }));
  }

  app.use((_req, res) => res.status(404).json({ error: "Not found" }));
  return app;
}

if (process.argv[1] && fileURLToPath(import.meta.url).toLowerCase() === process.argv[1].toLowerCase()) {
  const PORT = Number(process.env.PORT) || 4200;
  createApp().listen(PORT, () => console.log(`MDM Copilot runtime on :${PORT} (backend ${process.env.BACKEND_URL || "http://127.0.0.1:8200"})`));
}
