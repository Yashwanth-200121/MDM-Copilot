"""AG-UI endpoint (POST /agent): RunAgentInput in, server-sent AG-UI events out. Tool results carry UI blocks that the
CopilotKit frontend renders with useRenderTool; text streams as TEXT_MESSAGE_CONTENT deltas."""
from __future__ import annotations

import json
import logging
import time
import uuid

from ag_ui.core import (RunAgentInput, RunErrorEvent, RunFinishedEvent, RunStartedEvent, TextMessageContentEvent,
                        TextMessageEndEvent, TextMessageStartEvent, ToolCallArgsEvent, ToolCallEndEvent,
                        ToolCallResultEvent, ToolCallStartEvent)
from ag_ui.encoder import EventEncoder
from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from app import audit
from app.agent.engine import run_turn
from app.scope import Scope, resolve_scope

log = logging.getLogger(__name__)
router = APIRouter()


def _history(inp: RunAgentInput) -> list[dict]:
    out = []
    for m in inp.messages:
        content = m.content if isinstance(getattr(m, "content", None), str) else ""
        if m.role == "tool":
            content = ""                                            # UI payloads are not conversation text
        out.append({"role": m.role, "content": content or ""})
    return out


@router.post("/agent")
async def agent(inp: RunAgentInput, request: Request, scope: Scope = Depends(resolve_scope)):
    enc = EventEncoder(accept=request.headers.get("accept"))
    history = _history(inp)
    user_text = next((h["content"] for h in reversed(history) if h["role"] == "user"), "")

    async def gen():
        t0 = time.perf_counter()
        yield enc.encode(RunStartedEvent(thread_id=inp.thread_id, run_id=inp.run_id))
        text_id, first_token_ms, meta, tools = None, None, {}, []
        try:
            async for ev in run_turn(scope, user_text, history[:-1]):
                kind = ev[0]
                if kind == "meta":
                    meta.update(ev[1])
                elif kind == "tool":
                    _, name, args, result = ev
                    if text_id:                                     # close running text so the card follows it
                        yield enc.encode(TextMessageEndEvent(message_id=text_id))
                        text_id = None
                    tc, parent = "call_" + uuid.uuid4().hex[:16], "msg_" + uuid.uuid4().hex[:16]
                    yield enc.encode(ToolCallStartEvent(tool_call_id=tc, tool_call_name=name, parent_message_id=parent))
                    yield enc.encode(ToolCallArgsEvent(tool_call_id=tc, delta=json.dumps(args, ensure_ascii=False)))
                    yield enc.encode(ToolCallEndEvent(tool_call_id=tc))
                    yield enc.encode(ToolCallResultEvent(message_id="tool_" + uuid.uuid4().hex[:16], tool_call_id=tc,
                                                         content=json.dumps(result, ensure_ascii=False, default=str),
                                                         role="tool"))
                    tools.append(name)
                elif kind == "text" and ev[1]:
                    if not text_id:
                        text_id = "msg_" + uuid.uuid4().hex[:16]
                        yield enc.encode(TextMessageStartEvent(message_id=text_id, role="assistant"))
                    if first_token_ms is None:
                        first_token_ms = round((time.perf_counter() - t0) * 1000)
                    yield enc.encode(TextMessageContentEvent(message_id=text_id, delta=ev[1]))
            if text_id:
                yield enc.encode(TextMessageEndEvent(message_id=text_id))
            yield enc.encode(RunFinishedEvent(thread_id=inp.thread_id, run_id=inp.run_id))
        except Exception as e:
            log.exception("turn failed")
            if text_id:
                yield enc.encode(TextMessageEndEvent(message_id=text_id))
            yield enc.encode(RunErrorEvent(message="Something went wrong while answering. Please try again.",
                                           code=type(e).__name__))
            meta["error"] = repr(e)[:300]
        audit.write("turn", user=scope.email, role=scope.role, thread=inp.thread_id, run=inp.run_id,
                    question=user_text[:300], tools=tools, first_token_ms=first_token_ms,
                    total_ms=round((time.perf_counter() - t0) * 1000), **meta)

    return StreamingResponse(gen(), media_type=enc.get_content_type(),
                             headers={"cache-control": "no-cache", "x-accel-buffering": "no"})
