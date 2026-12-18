"""Sign-in accounts: password hashing (no services) and sign-up / login against Postgres."""
from __future__ import annotations

import uuid

import pytest

from app import auth
from app.config import get_settings


def _pg() -> bool:
    try:
        from app.db.pg import connect, migrate
        migrate()
        with connect() as c:
            c.execute("SELECT 1 FROM mdg_user LIMIT 1")
        return True
    except Exception:
        return False


needs_pg = pytest.mark.skipif(not _pg(), reason="Postgres not running")


def test_password_hash_round_trip():
    h = auth.hash_password("correct horse")
    assert h.startswith("scrypt$") and "correct horse" not in h
    assert auth.verify_password("correct horse", h)
    assert not auth.verify_password("Correct horse", h)
    assert not auth.verify_password("x", "not-a-hash")
    assert auth.hash_password("same") != auth.hash_password("same"), "salted"


@needs_pg
def test_seeded_user_signs_in_with_demo_password():
    auth.ensure_accounts()
    acc = auth.login("Ananya.Shah@aranya.example", get_settings().demo_password.get_secret_value())
    assert (acc.email, acc.role) == ("ananya.shah@aranya.example", "requester")
    with pytest.raises(auth.AuthError) as e:
        auth.login("ananya.shah@aranya.example", "wrong-password")
    assert e.value.status == 401


@needs_pg
def test_signup_then_login_and_duplicate_refused():
    from app.db.pg import connect
    email = f"test.{uuid.uuid4().hex[:8]}@example.com"
    try:
        acc = auth.signup("Test User", email.upper(), "s3cret-pass", "requester", "Buyer", "Purchase")
        assert acc.email == email and acc.role == "requester" and acc.user_id.startswith("U")
        assert auth.login(email, "s3cret-pass").user_id == acc.user_id
        with pytest.raises(auth.AuthError) as e:
            auth.signup("Someone Else", email, "another-pass", "requester", None, None)
        assert e.value.status == 409
        with pytest.raises(auth.AuthError):
            auth.signup("X", "bad-email", "s3cret-pass", "requester", None, None)
        with pytest.raises(auth.AuthError):
            auth.signup("Role Hacker", "r." + email, "s3cret-pass", "admin", None, None)
        # approver / MDM team see or receive other people's batches: they are granted, never self-chosen
        for role in ("approver", "mdm_team"):
            with pytest.raises(auth.AuthError) as e:
                auth.signup("Self Promoter", f"{role}." + email, "s3cret-pass", role, "Procurement Head", None)
            assert e.value.status == 403
    finally:
        with connect() as c:
            gone = [email, "approver." + email, "mdm_team." + email]
            c.execute("DELETE FROM app_account WHERE email = ANY(%s)", (gone,))
            c.execute("DELETE FROM mdg_user WHERE lower(email) = ANY(%s)", (gone,))
