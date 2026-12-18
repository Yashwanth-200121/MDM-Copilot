"""Saved chats for the sidebar: list, open, rename, delete. Always filtered to the caller's own threads."""
from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Body, Depends, HTTPException

from app import audit
from app.chat import store
from app.learning import store as learning
from app.scope import Scope, resolve_scope

log = logging.getLogger(__name__)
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
    # queue the answer for the MDM team's review (app/learning); it changes nothing until they approve it
    example = None
    try:
        example = await asyncio.to_thread(learning.capture, scope.email, scope.role, thread_id, message_id, value, comment)
    except Exception as e:                                   # the vote itself is saved either way
        log.warning("vote not queued for review: %s", e)
    audit.write("feedback", user=scope.email, thread=thread_id, message=message_id, value=value, example=example)
    return {"status": "saved", "queued_for_review": example is not None}
