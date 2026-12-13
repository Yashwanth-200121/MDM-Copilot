"""Caller identity from runtime-signed headers (ARCHITECTURE.md §10). The Node runtime resolves the user from its
entitlements and signs `email|role|iat` with HMAC-SHA256; the backend never trusts a browser-supplied role."""
from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass

from fastapi import HTTPException, Request

from app.config import get_settings


@dataclass(frozen=True)
class Scope:
    user_id: str
    email: str
    name: str
    role: str                 # requester | approver | mdm_team


def sign(email: str, role: str, iat: int, key: str) -> str:
    return hmac.new(key.encode(), f"{email.lower()}|{role}|{iat}".encode(), hashlib.sha256).hexdigest()


def signing_key() -> str:
    s = get_settings()
    return s.scope_signing_key.get_secret_value() or s.internal_token.get_secret_value() or "dev"


def resolve_scope(request: Request) -> Scope:
    s = get_settings()
    h = request.headers
    tok = s.internal_token.get_secret_value() or "dev"
    if not hmac.compare_digest(h.get("x-internal-token", ""), tok):
        raise HTTPException(401, "missing or bad internal token")
    email, role, iat, sig = (h.get("x-user-email", "").lower(), h.get("x-user-role", ""), h.get("x-scope-iat", ""),
                             h.get("x-scope-sig", ""))
    if not (email and role and iat.isdigit() and sig):
        raise HTTPException(401, "unsigned scope")
    if abs(time.time() - int(iat)) > s.scope_max_age_s:
        raise HTTPException(401, "scope expired")
    if not hmac.compare_digest(sign(email, role, int(iat), signing_key()), sig):
        raise HTTPException(401, "bad scope signature")
    from app.db.pg import connect
    with connect() as conn:
        row = conn.execute("SELECT user_id, name, role FROM mdg_user WHERE lower(email)=%s", (email,)).fetchone()
    if not row:
        raise HTTPException(403, "unknown user")
    if row[2] != role:
        raise HTTPException(403, "role mismatch")
    return Scope(row[0], email, row[1], role)
