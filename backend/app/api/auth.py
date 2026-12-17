"""Account endpoints for the Node runtime only (internal token). The runtime turns a successful login/sign-up into its
own session token; the browser never reaches these directly (ARCHITECTURE.md §10)."""
from __future__ import annotations

import asyncio
import hmac

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app import audit, auth
from app.config import get_settings

MAX = 254


def internal_only(request: Request) -> None:
    tok = get_settings().internal_token.get_secret_value() or "dev"
    if not hmac.compare_digest(request.headers.get("x-internal-token", ""), tok):
        raise HTTPException(401, "missing or bad internal token")


router = APIRouter(prefix="/auth", dependencies=[Depends(internal_only)])


class LoginIn(BaseModel):
    email: str = Field(max_length=MAX)
    password: str = Field(max_length=200)


class SignupIn(BaseModel):
    name: str = Field(max_length=120)
    email: str = Field(max_length=MAX)
    password: str = Field(max_length=200)
    role: str = Field(max_length=20)
    title: str | None = Field(default=None, max_length=120)
    department: str | None = Field(default=None, max_length=60)


def _error(e: auth.AuthError) -> JSONResponse:
    return JSONResponse({"error": e.message}, status_code=e.status)


@router.post("/login")
async def login(body: LoginIn):
    try:
        acc = await asyncio.to_thread(auth.login, body.email, body.password)
    except auth.AuthError as e:
        audit.write("login_failed", user=body.email.strip().lower(), status=e.status)
        return _error(e)
    audit.write("login", user=acc.email, role=acc.role)
    return acc.public()


@router.post("/signup")
async def signup(body: SignupIn):
    try:
        acc = await asyncio.to_thread(auth.signup, body.name, body.email, body.password, body.role, body.title,
                                      body.department)
    except auth.AuthError as e:
        return _error(e)
    audit.write("signup", user=acc.email, role=acc.role, user_id=acc.user_id)
    return acc.public()


@router.get("/meta")
async def meta():
    """What the sign-in / sign-up screens need: the demo personas (one click signs in with the shared demo password,
    which is a published demo value, not a secret), roles and departments."""
    return {"demo_accounts": await asyncio.to_thread(auth.demo_accounts),
            "demo_password": get_settings().demo_password.get_secret_value(), "roles": auth.signup_roles(),
            "departments": list(auth.DEPARTMENTS), "min_password": auth.MIN_PASSWORD}
