"""Review of voted answers (MDM team only): list, approve with what the example teaches, reject, retire, reopen,
and an export of reviewed examples in the golden test set's shape (app/learning/store.py has the whole loop)."""
from __future__ import annotations

import asyncio

import yaml
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from app import audit
from app.learning import store as learning
from app.scope import Scope, resolve_scope

router = APIRouter(prefix="/api/learning")
STATES = ("pending", "approved", "rejected", "retired")


def mdm_team(scope: Scope = Depends(resolve_scope)) -> Scope:
    if scope.role != "mdm_team":
        raise HTTPException(403, "Only the MDM team reviews answers.")
    return scope


@router.get("/examples")
async def examples(state: str = "pending", scope: Scope = Depends(mdm_team)):
    if state not in STATES:
        raise HTTPException(400, f"state must be one of {', '.join(STATES)}")
    items, counts = await asyncio.gather(asyncio.to_thread(learning.list_examples, state),
                                         asyncio.to_thread(learning.counts))
    return {"items": items, "counts": counts, "routes": learning.ROUTES}


@router.get("/counts")
async def counts(scope: Scope = Depends(mdm_team)):
    return await asyncio.to_thread(learning.counts)


class Approval(BaseModel):
    use_route: bool = False
    route: str | None = None
    use_passages: bool = False
    chunks: list[str] | None = None
    note: str | None = Field(None, max_length=500)


class Note(BaseModel):
    note: str | None = Field(None, max_length=500)


def _run(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except learning.ReviewError as e:
        raise HTTPException(409, str(e)) from e


@router.post("/examples/{example_id}/approve")
async def approve(example_id: int, body: Approval, scope: Scope = Depends(mdm_team)):
    res = await asyncio.to_thread(_run, learning.approve, example_id, scope.email, use_route=body.use_route,
                                  route=body.route, use_passages=body.use_passages, chunks=body.chunks, note=body.note)
    audit.write("example_approved", user=scope.email, example=example_id, use_route=body.use_route, route=body.route,
                use_passages=body.use_passages, chunks=body.chunks)
    return res


@router.post("/examples/{example_id}/{action}")
async def change(example_id: int, action: str, body: Note, scope: Scope = Depends(mdm_team)):
    state = {"reject": "rejected", "retire": "retired", "reopen": "pending"}.get(action)
    if state is None:
        raise HTTPException(404, "Not found")
    res = await asyncio.to_thread(_run, learning.set_state, example_id, scope.email, state, body.note)
    audit.write(f"example_{action}", user=scope.email, example=example_id, note=body.note)
    return res


@router.get("/export", response_class=PlainTextResponse)
async def export(scope: Scope = Depends(mdm_team)):
    """Reviewed examples as golden-set items (backend/eval/golden_sop.yaml shape) to paste in after a check:
    approved thumbs-up answers as expected answers, thumbs-down ones as known failures with the reviewer's note.
    must_include is left for the reviewer to fill in, as the regexes need a person's judgement."""
    rows = []
    for state in ("approved", "rejected"):
        rows += await asyncio.to_thread(learning.list_examples, state, 1000)
    items = []
    for r in sorted(rows, key=lambda r: r["id"]):
        if r["route"] != "sop" and r.get("correct_route") != "sop":
            continue
        chosen = set(r["chosen_chunks"] or []) or {p["chunk_id"] for p in r["passages"] or [] if p.get("cited")}
        items.append({
            "id": f"L{r['id']:03d}", "role": r["submitted_role"], "category": "learned",
            "difficulty": "medium", "question": r["question"],
            "expected_answer": r["answer"] if r["vote"] == "up" and r["state"] == "approved" else
            f"TODO (voted down{': ' + r['review_note'] if r.get('review_note') else ''})",
            "must_include": [], "must_not_include": [],
            "sources": [{"doc_id": p["doc_id"], "chunk": p["chunk_id"]} for p in r["passages"] or []
                        if p["chunk_id"] in chosen and p.get("doc_id")],
        })
    text = yaml.safe_dump({"items": items}, sort_keys=False, allow_unicode=True, width=120)
    return PlainTextResponse("# Reviewed answers from the MDM Copilot, for eval/golden_sop.yaml.\n"
                             "# Fill must_include, check sources (section numbers), then paste the items in.\n" + text,
                             headers={"content-disposition": 'attachment; filename="learned_examples.yaml"'})
