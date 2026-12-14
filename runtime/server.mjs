// MDM Copilot runtime (ARCHITECTURE.md §1, §10). CopilotKit v2 runtime between the React frontend and the FastAPI
// AG-UI backend (verified against @copilotkit/runtime 1.70.3), with dev auth:
//   - the browser sends only x-user-email (dev role switcher); every browser-sent scope header is stripped
//   - the role comes from data/mock/entitlements.dev.json, never from the browser
//   - the backend receives x-user-email, x-user-role, x-scope-iat, x-scope-sig = HMAC-SHA256(email|role|iat), x-internal-token
//   - /api/backend/* is proxied with the same signed headers (action confirm/cancel, source drawer, health)

import crypto from "node:crypto";
import { readFileSync } from "node:fs";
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
export const STRIPPED = ["x-user-role", "x-scope-iat", "x-scope-sig", "x-internal-token"];
export const SIGNED = ["x-user-email", "x-user-role", "x-scope-iat", "x-scope-sig", "x-internal-token"];

export function signScope(email, role, iat, key) {
  return crypto.createHmac("sha256", key).update(`${email.toLowerCase()}|${role}|${iat}`).digest("hex");
}

export function loadEntitlements(file) {
  const raw = JSON.parse(readFileSync(file, "utf-8"));
  return Object.fromEntries(Object.entries(raw).map(([k, v]) => [k.toLowerCase(), v]));
}

export function createApp(env = process.env) {
  const BACKEND_URL = env.BACKEND_URL || "http://127.0.0.1:8200";
  const INTERNAL_TOKEN = env.INTERNAL_TOKEN || "dev";
  const SIGNING_KEY = env.SCOPE_SIGNING_KEY || env.INTERNAL_TOKEN || "dev";
  const ORIGINS = (env.ALLOWED_ORIGINS || "http://localhost:5175,http://127.0.0.1:5175").split(",").map((s) => s.trim());
  const ENT_FILE = env.ENTITLEMENTS_FILE || fileURLToPath(new URL("../data/mock/entitlements.dev.json", import.meta.url));
  const entitlements = loadEntitlements(ENT_FILE);

  function scopeMiddleware(req, res, next) {
    for (const h of STRIPPED) delete req.headers[h];
    const email = String(req.headers["x-user-email"] || "").toLowerCase().trim();
    const ent = entitlements[email];
    if (!ent) return res.status(401).json({ error: "Unknown user. Pick a user in the role switcher." });
    const iat = Math.floor(Date.now() / 1000);
    Object.assign(req.headers, {
      "x-user-email": email,
      "x-user-role": ent.role,
      "x-scope-iat": String(iat),
      "x-scope-sig": signScope(email, ent.role, iat, SIGNING_KEY),
      "x-internal-token": INTERNAL_TOKEN,
    });
    req.user = { email, ...ent };
    next();
  }

  const app = express();
  app.disable("x-powered-by");
  app.use(cors({
    origin: (o, cb) => (!o || ORIGINS.includes(o) ? cb(null, true) : cb(new Error(`Origin not allowed: ${o}`))),
    credentials: true,
    allowedHeaders: ["content-type", "accept", "x-user-email", "last-event-id"],
  }));
  app.use((req, res, next) => {
    const t = Date.now();
    res.on("finish", () => console.log(`${req.method} ${req.originalUrl.split("?")[0]} ${res.statusCode} ${Date.now() - t}ms`));
    next();
  });

  app.get("/healthz", (_req, res) => res.json({ status: "ok", backend: BACKEND_URL }));

  // Dev-only identity list for the role switcher (names and roles only).
  app.get("/api/users", (_req, res) => {
    res.json(Object.entries(entitlements).map(([email, v]) => ({ email, name: v.name, role: v.role })));
  });
  app.get("/api/me", scopeMiddleware, (req, res) => res.json({ email: req.user.email, name: req.user.name, role: req.user.role }));

  const runtime = new CopilotRuntime({
    // a factory: a fresh agent per request so forwarded scope headers never leak between users
    agents: () => ({ [AGENT_ID]: new HttpAgent({ url: `${BACKEND_URL}/agent`, headers: { "x-internal-token": INTERNAL_TOKEN } }) }),
    forwardHeaders: { allow: SIGNED },
    runner: new SavedChatRunner({ backendUrl: BACKEND_URL }),
  });
  app.use(BASE_PATH, scopeMiddleware);
  app.use(createCopilotExpressHandler({ runtime, basePath: BASE_PATH, cors: false }));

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

  app.use((_req, res) => res.status(404).json({ error: "Not found" }));
  return app;
}

if (process.argv[1] && fileURLToPath(import.meta.url).toLowerCase() === process.argv[1].toLowerCase()) {
  const PORT = Number(process.env.PORT) || 4200;
  createApp().listen(PORT, () => console.log(`MDM Copilot runtime on :${PORT} (backend ${process.env.BACKEND_URL || "http://127.0.0.1:8200"})`));
}
