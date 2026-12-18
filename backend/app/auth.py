"""Sign-in accounts (ARCHITECTURE.md §10). The backend owns passwords and profiles; the Node runtime calls
`/auth/*` with the internal token, then issues its own session token and signs scope headers from it.

- Seeded users (data/mock/users.json) all share the demo password (DEMO_PASSWORD, default in config.py).
- Anyone can sign up as a requester (SIGNUP_ROLES); approver and MDM team access is granted, never self-chosen.
  The new user is added to mdg_user so scope resolves, and sees only batches they are part of.
- Passwords are stored as scrypt hashes (stdlib, no extra dependency)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import threading
import time
from dataclasses import asdict, dataclass

from app.config import get_settings
from app.db.pg import connect

ROLES = ("requester", "approver", "mdm_team")
DEPARTMENTS = ("Administration", "Finance", "Logistics", "Maintenance", "MDM", "Operations", "Procurement", "Projects",
               "Purchase", "R&D")
# One-click demo accounts on the sign-in page: the personas the README walks through.
DEMO_PERSONAS = ("ananya.shah@aranya.example", "rahul.iyer@aranya.example", "kavita.deshmukh@aranya.example",
                 "nisha.patel@aranya.example", "rohan.bose@aranya.example", "saurabh.kulkarni@aranya.example")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD = 8

_N, _R, _P = 2 ** 14, 8, 1


class AuthError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


@dataclass(frozen=True)
class Account:
    user_id: str
    email: str
    name: str
    role: str
    title: str | None
    department: str | None

    def public(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------- passwords
def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    return f"scrypt${_N}${_R}${_P}${b64(salt)}${b64(dk)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, dk = stored.split("$")
        if algo != "scrypt":
            return False
        want = base64.b64decode(dk)
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=len(want))
        return hmac.compare_digest(got, want)
    except (ValueError, TypeError):
        return False


_DUMMY_HASH = hash_password(secrets.token_hex(8))   # verify against this for unknown e-mails: same timing


# ---------------------------------------------------------------- failed-login throttle (per e-mail, in memory)
_FAIL_WINDOW_S, _FAIL_MAX = 600, 8
_fails: dict[str, list[float]] = {}
_fails_lock = threading.Lock()


def _throttled(email: str) -> bool:
    now = time.time()
    with _fails_lock:
        recent = [t for t in _fails.get(email, []) if now - t < _FAIL_WINDOW_S]
        _fails[email] = recent
        return len(recent) >= _FAIL_MAX


def _record_fail(email: str) -> None:
    with _fails_lock:
        _fails.setdefault(email, []).append(time.time())


def _clear_fails(email: str) -> None:
    with _fails_lock:
        _fails.pop(email, None)


# ---------------------------------------------------------------- accounts
def signup_roles() -> list[str]:
    allowed = [r.strip() for r in get_settings().signup_roles.split(",")]
    return [r for r in ROLES if r in allowed] or ["requester"]


def ensure_accounts() -> dict:
    """Idempotent, run at startup and after a re-seed:
    1. put self-registered users back into mdg_user (seed_mock truncates it),
    2. give every seeded user without an account one with the demo password,
    3. re-hash seeded accounts if DEMO_PASSWORD changed, and copy their profile from mdg_user."""
    demo = get_settings().demo_password.get_secret_value()
    with connect() as conn:
        restored = conn.execute(
            "INSERT INTO mdg_user (user_id, name, email, role, title, department) "
            "SELECT a.user_id, a.name, a.email, a.role, a.title, a.department FROM app_account a "
            "WHERE a.self_registered AND NOT EXISTS (SELECT 1 FROM mdg_user u WHERE lower(u.email) = a.email) "
            "ON CONFLICT DO NOTHING").rowcount
        sample = conn.execute("SELECT password_hash FROM app_account WHERE NOT self_registered LIMIT 1").fetchone()
        if sample and not verify_password(demo, sample[0]):
            conn.execute("UPDATE app_account SET password_hash = %s WHERE NOT self_registered", (hash_password(demo),))
        added = conn.execute(
            "INSERT INTO app_account (email, user_id, password_hash, self_registered, name, role, title, department) "
            "SELECT lower(u.email), u.user_id, %s, false, u.name, u.role, u.title, u.department FROM mdg_user u "
            "WHERE NOT EXISTS (SELECT 1 FROM app_account a WHERE a.email = lower(u.email)) "
            "ON CONFLICT DO NOTHING", (hash_password(demo),)).rowcount
        conn.execute(
            "UPDATE app_account a SET name = u.name, role = u.role, title = u.title, department = u.department, "
            "user_id = u.user_id FROM mdg_user u WHERE a.email = lower(u.email) AND NOT a.self_registered "
            "AND (a.name, a.role, a.user_id) IS DISTINCT FROM (u.name, u.role, u.user_id)")
    return {"restored": restored, "added": added}


def _profile(conn, email: str) -> Account | None:
    row = conn.execute("SELECT user_id, email, name, role, title, department FROM mdg_user WHERE lower(email) = %s",
                       (email,)).fetchone()
    return Account(row[0], row[1].lower(), *row[2:]) if row else None


def login(email: str, password: str) -> Account:
    email = (email or "").strip().lower()
    if not email or not password:
        raise AuthError(400, "Enter your e-mail and password.")
    if _throttled(email):
        raise AuthError(429, "Too many failed attempts. Wait a few minutes and try again.")
    with connect() as conn:
        row = conn.execute("SELECT password_hash FROM app_account WHERE email = %s", (email,)).fetchone()
        ok = verify_password(password, row[0] if row else _DUMMY_HASH) and row is not None
        acc = _profile(conn, email) if ok else None
        if not acc:
            _record_fail(email)
            raise AuthError(401, "That e-mail and password don't match an account.")
        conn.execute("UPDATE app_account SET last_login_at = now() WHERE email = %s", (email,))
    _clear_fails(email)
    return acc


def signup(name: str, email: str, password: str, role: str, title: str | None, department: str | None) -> Account:
    name, email = (name or "").strip(), (email or "").strip().lower()
    title = (title or "").strip() or None
    department = (department or "").strip() or None
    if not 2 <= len(name) <= 80:
        raise AuthError(400, "Enter your full name.")
    if len(email) > 254 or not EMAIL_RE.match(email):
        raise AuthError(400, "Enter a valid e-mail address.")
    if len(password or "") < MIN_PASSWORD or len(password) > 200:
        raise AuthError(400, f"Use a password of at least {MIN_PASSWORD} characters.")
    if role not in ROLES:
        raise AuthError(400, "Pick a role.")
    if role not in signup_roles():
        raise AuthError(403, "New accounts start as Requester. Approver and MDM team access is granted by the MDM team.")
    if department is not None and department not in DEPARTMENTS:
        raise AuthError(400, "Pick a department from the list.")
    if title is not None and len(title) > 80:
        raise AuthError(400, "Keep the job title under 80 characters.")
    pw_hash = hash_password(password)
    with connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(424201)")      # one sign-up at a time picks the next user id
        if conn.execute("SELECT 1 FROM mdg_user WHERE lower(email) = %s UNION ALL "
                        "SELECT 1 FROM app_account WHERE email = %s", (email, email)).fetchone():
            raise AuthError(409, "An account with this e-mail already exists. Sign in instead.")
        top = conn.execute(
            "SELECT coalesce(max(substring(id FROM 2)::int), 0) FROM ("
            "SELECT user_id AS id FROM mdg_user UNION ALL SELECT user_id FROM app_account) ids "
            "WHERE id ~ '^U[0-9]+$'").fetchone()[0]
        user_id = f"U{top + 1:03d}"
        conn.execute("INSERT INTO mdg_user (user_id, name, email, role, title, department) VALUES (%s,%s,%s,%s,%s,%s)",
                     (user_id, name, email, role, title, department))
        conn.execute("INSERT INTO app_account (email, user_id, password_hash, self_registered, name, role, title, "
                     "department, last_login_at) VALUES (%s,%s,%s,true,%s,%s,%s,%s,now())",
                     (email, user_id, pw_hash, name, role, title, department))
    return Account(user_id, email, name, role, title, department)


def demo_accounts() -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT email, name, role, title FROM mdg_user WHERE lower(email) = ANY(%s)",
                            (list(DEMO_PERSONAS),)).fetchall()
    by_email = {r[0].lower(): {"email": r[0].lower(), "name": r[1], "role": r[2], "title": r[3]} for r in rows}
    return [by_email[e] for e in DEMO_PERSONAS if e in by_email]
