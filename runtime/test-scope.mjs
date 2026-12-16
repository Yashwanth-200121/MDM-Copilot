// Unit checks for the scope and session rules (no server needed): node test-scope.mjs
import assert from "node:assert/strict";
import crypto from "node:crypto";
import { issueSession, signScope, STRIPPED, verifySession } from "./server.mjs";

const sig = signScope("Ananya.Shah@aranya.example", "requester", 1700000000, "dev");
const expect = crypto.createHmac("sha256", "dev").update("ananya.shah@aranya.example|requester|1700000000").digest("hex");
assert.equal(sig, expect, "signature is HMAC-SHA256 over lower-cased email|role|iat");
for (const h of ["x-user-email", "x-user-role", "x-scope-sig", "x-scope-iat", "x-internal-token"]) assert.ok(STRIPPED.includes(h), `${h} stripped`);

const user = { email: "Ananya.Shah@aranya.example", role: "requester", name: "Ananya Shah", user_id: "U031" };
const now = 1700000000;
const tok = issueSession(user, "k", 3600, now);
const s = verifySession(tok, "k", now + 10);
assert.equal(s.email, "ananya.shah@aranya.example", "session e-mail is lower-cased");
assert.equal(s.role, "requester");
assert.equal(verifySession(tok, "other-key", now), null, "wrong key rejected");
assert.equal(verifySession(tok, "k", now + 3601), null, "expired session rejected");
const [payload, mac] = tok.split(".");
const forged = Buffer.from(JSON.stringify({ ...JSON.parse(Buffer.from(payload, "base64url")), role: "mdm_team" })).toString("base64url");
assert.equal(verifySession(`${forged}.${mac}`, "k", now), null, "edited role rejected");
for (const bad of ["", "abc", "a.b.c", `${payload}.`, `.${mac}`]) assert.equal(verifySession(bad, "k", now), null, `"${bad}" rejected`);
console.log("runtime scope and session tests passed");
