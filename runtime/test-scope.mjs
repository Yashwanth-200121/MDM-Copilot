// Unit checks for the scope rules (no server needed): node test-scope.mjs
import assert from "node:assert/strict";
import crypto from "node:crypto";
import { signScope, STRIPPED } from "./server.mjs";

const sig = signScope("Ananya.Shah@aranya.example", "requester", 1700000000, "dev");
const expect = crypto.createHmac("sha256", "dev").update("ananya.shah@aranya.example|requester|1700000000").digest("hex");
assert.equal(sig, expect, "signature is HMAC-SHA256 over lower-cased email|role|iat");
for (const h of ["x-user-role", "x-scope-sig", "x-scope-iat", "x-internal-token"]) assert.ok(STRIPPED.includes(h), `${h} stripped`);
console.log("runtime scope tests passed");
