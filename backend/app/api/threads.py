"""Saved chats for the sidebar: list, open, rename, delete. Always filtered to the caller's own threads."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Body, Depends, HTTPException

from app.chat import store
from app.scope import Scope, resolve_scope

router = APIRouter(prefix="/api/threads")


@router.get("")
async def list_threads(scope: Scope = Depends(resolve_scope)):
    return {"items": await asyncio.to_thread(store.list_threads, scope.email)}


@router.get("/{thread_id}")
async def get_thread(thread_id: str, scope: Scope = Depends(resolve_scope)):
    t = await asyncio.to_thread(store.get_thread, scope.email, thread_id)
    if t is None:
        raise HTTPException(404, "thread not found")
    return t


@router.patch("/{thread_id}")
async def rename(thread_id: str, title: str = Body(..., embed=True, min_length=1, max_length=200),
                 scope: Scope = Depends(resolve_scope)):
    if not await asyncio.to_thread(store.rename, scope.email, thread_id, title):
        raise HTTPException(404, "thread not found")
    return {"thread_id": thread_id, "title": store.title_from(title)}


@router.delete("/{thread_id}")
async def delete(thread_id: str, scope: Scope = Depends(resolve_scope)):
    if not await asyncio.to_thread(store.delete, scope.email, thread_id):
        raise HTTPException(404, "thread not found")
    return {"status": "deleted"}


@router.post("/{thread_id}/feedback")
async def feedback(thread_id: str, message_id: str = Body(..., min_length=1, max_length=100),
                   value: str = Body(..., pattern="^(up|down)$"), comment: str | None = Body(None, max_length=500),
                   scope: Scope = Depends(resolve_scope)):
    if not await asyncio.to_thread(store.feedback, scope.email, thread_id, message_id, value, comment):
        raise HTTPException(404, "thread not found")
    return {"status": "saved"}
