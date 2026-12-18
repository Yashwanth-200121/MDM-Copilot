"""One chat turn (ARCHITECTURE.md §2): guard_in -> route -> status | sop | action | smalltalk -> guard_out.
Yields neutral events that app/api/agui.py turns into AG-UI protocol events:
  ("tool", name, args, result)   a UI block the frontend renders (cards appear before any text)
  ("text", delta)                assistant text, released sentence by sentence after the output guard
  ("meta", dict)                 route/timings for the audit log
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import AsyncIterator

from app.actions import service as actions
from app.agent import confidence, followups
from app.agent.intent import STEP_LABEL
from app.agent.intent import understand as read_intent
from app.agent.router import TEAM_QUEUE_RE, WITH_ME_RE, Route, understand
from app.guardrails.injection import leaks_canary, refusal, screen_input
from app.guardrails.pii import guard_text
from app.llm import azure
from app.rag import answer as sop
from app.rag.retrieve import off_topic
from app.scope import Scope
from app.tracking import batch_intent as bi
from app.tracking import catalog
from app.tracking import batch_qa as bq
from app.tracking import checklist
from app.tracking import queries as tq
from app.tracking.batch_intent import clarify_block
from app.tracking.timeline import build_list, build_timeline, gaps_lead, sla_sentence, status_lead, summary

log = logging.getLogger(__name__)

REASON_ASK = "Reply with the business impact to escalate {cr}"
REASON_ASK_RE = re.compile(r"business impact to escalate (BATCH-\d{4}-\d{6})")
REASON_INLINE_RE = re.compile(r"\b(?:because|reason[:\s]|as|since|due to)\s+(.{8,})$", re.I)

HELP = ("I can help with three things:\n"
        "- **SOP questions** — e.g. *Who approves a bank details change for an MSME vendor above ₹50 lakh?* or "
        "*Which documents does a new Gujarat service vendor need?* I answer from the SOPs and cite the section or table.\n"
        "- **Your batches** — e.g. *Where is batch 3872?*, *What's pending with me?*, *Which batches breached SLA?*, *Remind the approver*, "
        "*Escalate it*. Reminders and escalations are always shown to you for confirmation first.\n"
        "- **What's missing** — e.g. *Is anything missing in my draft?* I check your batch against the SOP document "
        "and field lists and tell you exactly what to add.")


class SentenceGuard:
    """Releases streamed text at sentence/line boundaries after PII masking (§2.5)."""

    def __init__(self, role: str):
        self.role, self.buf, self.full = role, "", ""

    def feed(self, delta: str) -> str:
        self.buf += delta
        self.full += delta
        cut = max(self.buf.rfind(". "), self.buf.rfind("\n"), self.buf.rfind("? "), self.buf.rfind("! "))
        if cut < 0 or len(self.buf) < 24:
            return ""
        out, self.buf = self.buf[:cut + 1], self.buf[cut + 1:]
        return guard_text(out, self.role)

    def flush(self) -> str:
        out, self.buf = self.buf, ""
        return guard_text(out, self.role)


async def run_turn(scope: Scope, text: str, history: list[dict]) -> AsyncIterator[tuple]:
    """One chat turn; ends with ("followups", items) built from the route and the cards shown."""
    intent, blocks, meta = "smalltalk", [], {}
    async for ev in _run_turn(scope, text, history):
        if ev[0] == "meta":
            meta.update(ev[1])
            if "route" in ev[1]:
                intent = ev[1]["route"]
        elif ev[0] == "tool" and isinstance(ev[3], dict) and isinstance(ev[3].get("ui"), dict):
            blocks.append(ev[3]["ui"])
        yield ev
    try:                                         # one confidence badge under every answer (decision #35)
        if card := confidence.assess(meta, blocks):
            yield ("meta", {"confidence": card["level"]})
            yield ("tool", "answer_confidence", {}, {"ok": True, "ui": card})
    except Exception as e:                       # the badge must never break an answer
        log.warning("confidence failed: %s", e)
    try:
        yield ("followups", followups.build(intent, text, scope.role, blocks))
    except Exception as e:                       # suggestions must never break an answer
        log.warning("follow-ups failed: %s", e)


async def _run_turn(scope: Scope, text: str, history: list[dict]) -> AsyncIterator[tuple]:
    t0 = time.perf_counter()
    hit = screen_input(text)
    if hit:
        yield ("meta", {"route": "refused", "pattern": hit})
        yield ("text", refusal(hit))
        return
    # escalation reason follow-up
    prev_assistant = next((m.get("content") or "" for m in reversed(history) if m["role"] == "assistant"), "")
    if (m := REASON_ASK_RE.search(prev_assistant)) and not tq.normalize_cr_id(text):
        async for ev in _action(scope, "escalate", m.group(1), text.strip()):
            yield ev
        return
    # Two quick model reads at the same time: the router's form (router.py: rules when sure, else the model) decides
    # where the turn goes; intent.py adds what routing does not cover: requests to approve or to see full numbers,
    # Hinglish / typo questions restated in English for the SOP search (with its search plan), the step of a list.
    it, r = await asyncio.gather(read_intent(text, history), understand(text, history))
    if it and r.intent != "status" and (it.asks_to_decide or it.asks_full_numbers):
        # (about one batch the user can see, the batch flow answers instead: masked values, and how to approve)
        kind = "approve|reject" if it.asks_to_decide else "unmasked"
        yield ("meta", {"route": "refused", "by": "model", "refusal": kind})
        yield ("text", refusal(kind))
        return
    if r.intent == "smalltalk" and r.reason not in ("rules", "learned") and ("?" in text or len(text.split()) > 6):
        r = Route("sop", reason=r.reason)     # "thanks, that helps" is small talk; a question the model calls small
        #                                       talk ("what is the canteen menu?") gets the SOPs' "not covered" answer
    if r.reason == "learned":
        pass                                           # the MDM team approved this route for this question
    elif it and it.topic == "sop" and r.intent in ("sla_list", "status_list", "search", "remind", "escalate") and not r.cr_ids:
        # a rule question taken for a batch list or action: "SLA hrs for validatr", "my HOD is on leave, should I escalate?"
        r = Route("sop", reason="model")
    elif it and it.topic == "other" and r.intent == "sop" and off_topic(it.english):
        r = Route("off_topic", reason="model")         # both the model and the SOP vocabulary say it is unrelated
    yield ("meta", {"route": r.intent, "router": r.reason, "cr_ids": r.cr_ids})
    if r.intent == "smalltalk":
        yield ("text", "Hello! " + HELP if re.match(r"\s*(hi|hello|hey|good)", text, re.I) else "You're welcome.")
    elif r.intent == "help":
        yield ("text", HELP)
    elif r.intent == "off_topic":
        yield ("text", "The SOPs don't cover this question. I can answer questions about the vendor master SOPs "
                       "(documents, approvals, SLAs, send-backs) and about your batches.")
    elif r.intent == "status":
        for cr_id in r.cr_ids[:3]:
            async for ev in _batch(scope, cr_id, text):
                yield ev
    elif r.intent == "status_list":
        mode = r.mode or ("drafts" if re.search(r"\bdrafts?\b", text, re.I)
                          else "queue" if TEAM_QUEUE_RE.search(text)
                          else "pending_with_me" if WITH_ME_RE.search(text)
                          # a requester asking what is open/pending means their batches still in the workflow
                          else "open" if scope.role == "requester" and re.search(r"\b(open|pending|in progress|active|ongoing)\b", text, re.I)
                          # the MDM team sees every batch: "all open batches" is the whole open book, not only their queue
                          else "open" if scope.role == "mdm_team" and re.search(r"\bopen (batches|requests|crs)\b", text, re.I)
                          else "auto")
        step = STEP_LABEL.get(it.step) if it and it.step else None
        if step and scope.role == "mdm_team" and mode in ("auto", "queue"):
            mode = "open"                                  # "pending at the Procurement Head step": the whole open book
        title, rows = await asyncio.to_thread(tq.list_crs, scope, mode, 500 if step or mode == "open" else 50)
        block = build_list(title, rows, scope)
        if step:                                           # only the batches waiting at that approval step
            block["rows"] = [x for x in block["rows"] if x["status"] == "in_approval" and step.lower() in (x["step"] or "").lower()]
            block["total_rows"] = len(block["rows"])
            block["title"] = f"Waiting at {step} ({len(block['rows'])})"
        if block["rows"] or mode != "pending_with_me":          # no empty table for "nothing pending with you"
            yield ("tool", "list_my_crs", {"mode": mode}, {"ok": True, "ui": block})
        n_open = sum(1 for x in block["rows"] if x["status"] == "in_approval")
        oldest = max((x for x in block["rows"] if x["pending_working_days"] is not None),
                     key=lambda x: x["pending_working_days"], default=None)
        noun = ("draft", "drafts") if mode == "drafts" else ("batch", "batches")
        msg = f"{len(block['rows'])} {noun[0] if len(block['rows']) == 1 else noun[1]}"
        if mode == "pending_with_me" and not block["rows"]:
            msg = "Nothing is pending with you right now."
            if scope.role == "mdm_team":
                msg += " Ask *show the MDM queue* to see everything waiting at the Validator and Uploader steps."
        elif mode == "pending_with_me":
            msg += " waiting for your action."
        elif mode == "drafts":
            msg += " (not submitted yet). Ask *what's missing in <batch ID>?* to check one before you submit."
        else:
            msg += f", {n_open} in progress." if scope.role != "approver" else " waiting for your action."
        if oldest:
            msg += f" Oldest: {oldest['cr_id']} ({oldest['vendor']}), {oldest['pending_working_days']} working days at {oldest['step']}."
        yield ("text", msg)
    elif r.intent == "sla_list":
        async for ev in _sla_list(scope, text, r.sla):
            yield ev
    elif r.intent == "search":
        async for ev in _search(scope, r):
            yield ev
    elif r.intent == "check":
        async for ev in _check(scope, r.cr_ids, drafts_only=r.mode == "drafts" or bool(re.search(r"\bdrafts?\b", text, re.I))):
            yield ev
    elif r.intent in ("remind", "escalate"):
        if not r.cr_ids:
            async for ev in _pick_cr(scope, r.intent):
                yield ev
        else:
            reason = None
            if r.intent == "escalate" and (m := REASON_INLINE_RE.search(text)):
                reason = m.group(1).strip()
            async for ev in _action(scope, r.intent, r.cr_ids[0], reason):
                yield ev
    else:
        async for ev in _sop(scope, text, history, it=it):
            yield ev
    yield ("meta", {"engine_ms": round((time.perf_counter() - t0) * 1000)})


async def _sla_list(scope: Scope, text: str, sla: str | None = None):
    """Open batches whose SLA is breached or about to breach (SOP-MDM-011 Table 6-2), in the caller's scope:
    a requester's own batches, an approver's worklist, the whole open book for the MDM team."""
    mode = {"requester": "mine", "approver": "pending_with_me", "mdm_team": "open"}[scope.role]
    _, rows = await asyncio.to_thread(tq.list_crs, scope, mode, 500)
    only_at_risk = sla == "at_risk" if sla else bool(re.search(r"\b(at risk|about to|close to|nearly|going to)\b", text, re.I))
    want = ("at_risk",) if only_at_risk else ("breached", "at_risk")
    all_rows = build_list("", rows, scope)["rows"]
    open_n = sum(1 for x in all_rows if x["status"] in ("in_approval", "sent_back"))
    hit = [x for x in all_rows if x["sla"] and x["sla"]["status"] in want]
    hit.sort(key=lambda x: (x["sla"]["status"] != "breached", not x["sla"]["urgent"], -(x["pending_working_days"] or 0)))
    whose = {"requester": "Your batches", "approver": "Pending with you", "mdm_team": "Open batches"}[scope.role]
    what = "about to breach SLA" if want == ("at_risk",) else "SLA breached or about to breach"
    block = {"type": "cr_list", "title": f"{whose} — {what} ({len(hit)})", "rows": hit[:50], "total_rows": len(hit)}
    yield ("tool", "list_sla", {"mode": mode, "filter": list(want)}, {"ok": True, "ui": block})
    n_b = sum(1 for x in hit if x["sla"]["status"] == "breached")
    n_r = len(hit) - n_b
    if not hit:
        yield ("text", f"None of the {open_n} open batches {'is about to breach' if want == ('at_risk',) else 'has breached or is about to breach'} its SLA.")
        return
    msg = f"Of {open_n} open batch{'es' if open_n != 1 else ''}, {n_b} breached the SLA"
    msg += f" and {n_r} {'is' if n_r == 1 else 'are'} about to breach." if n_r else "."
    if want == ("at_risk",):
        msg = f"{n_r} of {open_n} open batches {'is' if n_r == 1 else 'are'} about to breach the SLA."
    top = hit[0]
    msg += f" Most urgent: {top['cr_id']} ({top['vendor']}) at {top['step'] or 'the requester'}, {top['sla']['text']}."
    msg += " Targets per step are in SOP-MDM-011 Table 6-2."
    yield ("text", msg)


async def _status(scope: Scope, cr_id: str):
    data = await asyncio.to_thread(tq.get_cr, scope, cr_id)
    if not data:
        yield ("tool", "get_cr_status", {"cr_id": cr_id}, {"ok": False, "error": "not_found"})
        yield ("text", f"I couldn't find {cr_id}, or it isn't visible to you.\n")
        return
    block, chk = await asyncio.gather(asyncio.to_thread(build_timeline, scope, data), asyncio.to_thread(checklist.check, data))
    # answer first in one plain sentence, then the card as the evidence (no paragraph repeating the card)
    yield ("text", status_lead(block, scope) + "\n")
    yield ("tool", "get_cr_status", {"cr_id": cr_id}, {"ok": True, "ui": block})
    if chk and not chk["complete"]:                # proactively flag gaps (the MDM team's ask)
        yield ("text", gaps_lead(chk, block["requester"] == scope.name, also=True) + "\n")
        yield ("tool", "check_missing_items", {"cr_id": cr_id}, {"ok": True, "ui": chk})


async def _batch(scope: Scope, cr_id: str, text: str):
    """A question about one batch, answered for what it asks (batch_qa.aspect): a field value, the full record,
    its documents, a review before approving, its status, or anything else from the batch record via the model."""
    q = await bi.understand(text)
    kind = q.aspect
    yield ("meta", {"batch_aspect": kind, "understood_by": q.source, "targets": q.targets})
    if kind == "unclear":
        yield ("tool", "ask_user_choice", {"question": "Which details?"},
               {"ok": True, "ui": clarify_block(cr_id, q.options)})
        yield ("text", f"I'm not sure which details of {cr_id} you mean. Pick one, or ask for the full record.\n")
        return
    if kind == "status":
        async for ev in _status(scope, cr_id):
            yield ev
        return
    data = await asyncio.to_thread(tq.get_cr, scope, cr_id)
    if not data:
        yield ("tool", "get_cr_status", {"cr_id": cr_id}, {"ok": False, "error": "not_found"})
        yield ("text", f"I couldn't find {cr_id}, or it isn't visible to you.\n")
        return
    tl = await asyncio.to_thread(build_timeline, scope, data)
    cr = data["cr"]
    if kind == "field":
        asked = q.targets
        change = bq.is_change(data)
        rows = bq.pick(data, asked)
        # what the batch doesn't hold comes from the vendor master (a change batch only carries what it changes)
        master = bq.master_rows(data, [n for n in asked if not bq.covered(rows, n)]) if change else []
        if not rows and not master:
            yield ("text", bq.no_fields_answer(cr_id, cr["change_type_label"], asked, data.get("fields") or []) + "\n")
            return
        shown = rows + master
        heading = q.label or (shown[0]["attribute_group"] if len({r["attribute_group"] for r in shown}) == 1 and len(shown) > 1
                              else ", ".join(r["field"] for r in shown[:3]))
        kind_ = ("mixed" if rows and master else "change" if rows and change else "master" if master else "create")
        if kind_ == "master":
            heading += " · vendor master"
        yield ("tool", "get_batch_fields", {"cr_id": cr_id, "fields": asked},
               {"ok": True, "ui": bq.fields_block(tl, shown, scope.role, heading, kind_)})
        parts = []
        if rows:
            parts.append(bq.field_answer(cr_id, rows, scope.role, change))
        if master:
            label = bq.asked_label([n for n in asked if not bq.covered(rows, n)])
            parts.append(bq.master_answer(cr_id, cr["change_type_label"], label, master, scope.role, cr["vendor_name"])
                         if not rows else "Unchanged in the vendor master: " +
                         "; ".join(f"{r['field']} **{bq._v(r, scope.role)}**" for r in master) + ".")
        yield ("text", " ".join(parts) + "\n")
    elif kind == "details":
        rows = data.get("fields") or []
        if not rows:                                  # change batches carry no field values: show what there is
            async for ev in _status(scope, cr_id):
                yield ev
            return
        chk = await asyncio.to_thread(checklist.check, data)
        change = bq.is_change(data)
        yield ("tool", "get_batch_fields", {"cr_id": cr_id, "fields": "all"},
               {"ok": True, "ui": bq.fields_block(tl, rows, scope.role, "What this batch changes" if change else "All fields",
                                                  "change" if change else "create")})
        filled = sum(1 for r in rows if (r["value"] or "").strip())
        where = (f"now with {tl['status_label'].split(': ', 1)[-1]} at {cr['current_step_label']}" if cr["status"] == "in_approval"
                 else f"status: {tl['status_label'][0].lower()}{tl['status_label'][1:]}")
        msg = f"{cr_id}: {cr['change_type_label'].lower()} for {cr['vendor_name']}, raised by {tl['requester']}, {where}. "
        msg += (f"It changes {len(rows)} field{'s' if len(rows) != 1 else ''}: {', '.join(r['field'] for r in rows)}."
                if change else f"{filled} of {len(rows)} fields are filled in.")
        if change and cr.get("justification"):
            msg += f" Reason given: {guard_text(cr['justification'], scope.role)}"
        if g := bq.gaps(chk):
            msg += f" As per the SOP: {g}. Ask *what's missing in {cr_id}?* for the checklist."
        yield ("text", msg + "\n")
    elif kind == "documents":
        chk = await asyncio.to_thread(checklist.check, data)
        attached = [d["doc_name"] or d["doc_type"] for d in data["documents"] if d["status"] == "attached"]
        if chk:
            yield ("tool", "check_missing_items", {"cr_id": cr_id}, {"ok": True, "ui": chk})
        msg = f"{cr_id} has {len(attached)} document{'s' if len(attached) != 1 else ''} attached"
        msg += (": " + ", ".join(attached) + ".") if attached and not chk else "."
        if g := bq.gaps(chk):
            msg += f" As per the SOP it still needs: {g}."
        elif chk:
            msg += " Every mandatory document the SOP asks for is there."
        yield ("text", msg + "\n")
    elif kind == "action":
        async for ev in _review(scope, data, tl, text):
            yield ev
    elif kind == "edit":
        yield ("tool", "get_cr_status", {"cr_id": cr_id}, {"ok": True, "ui": tl})
        yield ("text", edit_answer(scope, data, tl, q.targets, text) + "\n")
    else:
        async for ev in _ask_batch(scope, data, tl, text):
            yield ev


def edit_answer(scope: Scope, data: dict, tl: dict, targets: list[str], text: str) -> str:
    """"Change the bank account in 3872": the chat can't edit a batch, and neither can anyone while it is in approval.
    Say how it can be changed from where it is now (SOP-MDM-003 §5, SOP-MDM-011 §4, §5 and §7), naming who acts."""
    cr, cr_id = data["cr"], data["cr"]["cr_id"]
    cat = catalog.get()
    what = "the " + bq.asked_label(targets) if targets else "its details"
    groups = {t.split(":", 1)[1] if t.startswith("group:") else cat.fields[t].group for t in targets if
              t.startswith("group:") or t in cat.fields}
    bank = "Bank" in groups or bool(re.search(r"\bbank|ifsc|account (number|no)\b", text, re.I))
    vtype = bool(re.search(r"\bvendor type\b", text, re.I))
    me_req, me_hold = cr["requester_id"] == scope.user_id, cr.get("current_holder_id") == scope.user_id
    requester = "you" if me_req else tl["requester"]
    restart = (" Because the bank details change, approval restarts from step 1 once it is resubmitted (SOP-MDM-011 §5),"
               " and the change needs a cancelled cheque of the new account or a bank confirmation letter (SOP-MDM-004)." if bank else
               " Because the vendor type changes, approval restarts from step 1 once it is resubmitted (SOP-MDM-011 §5)."
               if vtype else " On resubmission it resumes at the step that sent it back (SOP-MDM-011 §5).")
    new_batch = ("raise a new bank details change batch (SOP-MDM-004)" if bank
                 else "raise a new change request batch (SOP-MDM-003)")
    st = cr["status"]
    msg = f"I can't change a batch from the chat — changes are made in the MDM tool. "
    if st == "draft":
        return msg + (f"{cr_id} is still a draft, so {requester} can change {what} in the MDM tool (View Drafts) "
                      f"before submitting it.")
    if st == "sent_back":
        return msg + (f"{cr_id} has been sent back to {requester} for rework, so {requester} can change {what} in the MDM "
                      f"tool and resubmit it within 15 calendar days of the send-back; after that it is withdrawn "
                      f"automatically (SOP-MDM-011 §5).{restart}")
    if st in ("closed", "rejected", "withdrawn"):
        how = {"closed": "is closed — the record is already updated in SAP", "rejected": "was rejected",
               "withdrawn": "was withdrawn"}[st]
        return msg + f"{cr_id} {how}, and a closed batch can't be reopened. To change {what} now, {new_batch}."
    # submitted / in approval: no one can edit it in place; it has to come back to the requester first
    step = cr.get("current_step_label") or "the current step"
    holder = tl["status_label"].split(": ", 1)[-1] if st == "in_approval" else None
    pending = next((s for s in data.get("steps") or [] if s.get("state") == "pending"), None)
    past_validator = bool(pending and pending.get("step_role") in ("validator", "uploader"))
    msg += f"{cr_id} is in approval, and a batch in approval can't be edited. "
    if me_hold:
        msg += (f"It's with you at {step}: to have {what} changed, send it back to {tl['requester']} in the MDM tool with a "
                f"reason code — R04 if the data doesn't match the documents"
                + (", R07 if the bank name or penny-drop check failed" if bank else "") + " (SOP-MDM-011 §4). ")
    else:
        msg += (f"To change {what}, the approver holding it{f' — {holder} at {step} —' if holder else ''} sends it back "
                f"to {requester} with a reason code, and {requester} {'correct' if me_req else 'corrects'} it in the MDM tool and "
                f"{'resubmit' if me_req else 'resubmits'} it within "
                f"15 calendar days (SOP-MDM-011 §4–5). ")
        if me_req and not past_validator:
            msg += "You can also withdraw it and raise a new batch instead (SOP-MDM-011 §7). "
        elif me_req:
            msg += "It is past the MDM Validator step, so only the MDM team can withdraw it now (SOP-MDM-011 §7). "
    return (msg + restart.strip()).strip()


async def _review(scope: Scope, data: dict, tl: dict, text: str):
    """"Approve 3872": the chat can't approve. If the batch is with the caller, show what to look at before approving
    in the MDM tool (gaps per the SOP, key fields, SLA); otherwise say who holds it."""
    cr, cr_id = data["cr"], data["cr"]["cr_id"]
    verb = next((v for v in ("reject", "send back", "validate", "upload", "approve") if v in text.lower()), "approve")
    if cr["status"] != "in_approval":
        yield ("tool", "get_cr_status", {"cr_id": cr_id}, {"ok": True, "ui": tl})
        yield ("text", f"{cr_id} is {tl['status_label'][0].lower()}{tl['status_label'][1:]}, so there is nothing to {verb}.\n")
        return
    if cr["current_holder_id"] != scope.user_id:
        holder = tl["status_label"].split(": ", 1)[-1]
        yield ("tool", "get_cr_status", {"cr_id": cr_id}, {"ok": True, "ui": tl})
        yield ("text", f"{cr_id} is with {holder} at {cr['current_step_label']}, not with you, so only they can act on it "
                       f"— in the MDM tool. I can remind them or escalate it if it's overdue.\n")
        return
    chk = await asyncio.to_thread(checklist.check, data)
    if chk and not chk["complete"]:
        yield ("tool", "check_missing_items", {"cr_id": cr_id}, {"ok": True, "ui": chk})
    change = bq.is_change(data)
    rows = (data.get("fields") or []) if change else bq.pick(data, bq.REVIEW_FIELDS)
    if rows:
        yield ("tool", "get_batch_fields", {"cr_id": cr_id, "fields": "review"},
               {"ok": True, "ui": bq.fields_block(tl, rows, scope.role, "Review before you act", "change" if change else "create")})
    msg = (f"I can't {verb} batches from the chat — you do that in the MDM tool. {cr_id} is with you at "
           f"{cr['current_step_label']}.")
    g = bq.gaps(chk)
    msg += f" Before you {verb}: per the SOP it has {g}." if g else (" Every mandatory document and field the SOP asks for is there."
                                                                     if chk else "")
    if verb == "approve" and g:
        msg += " You can send it back with a reason code instead."
    yield ("text", msg + sla_sentence(tl) + "\n")


async def _ask_batch(scope: Scope, data: dict, tl: dict, text: str):
    """Free-form question about one batch, answered by the model from that batch's record only."""
    chk = await asyncio.to_thread(checklist.check, data)
    if not azure.available():
        yield ("meta", {"batch_fallback": "status"})     # the exact question needs the model: general status shown
        async for ev in _status(scope, data["cr"]["cr_id"]):
            yield ev
        return
    guard = SentenceGuard(scope.role)
    yield ("meta", {"batch_answer_by": "model"})
    try:
        async for delta in azure.stream(bq.messages(text, bq.record_for_model(tl, data, text, chk)), kind="fast",
                                        max_tokens=220):
            if out := guard.feed(delta):
                if leaks_canary(guard.full):
                    yield ("text", "\n\n[answer withheld]")
                    return
                yield ("text", out)
    except Exception as e:                       # model outage: the status card answers most batch questions
        log.warning("batch answer failed: %s", azure.describe_error(e))
        yield ("meta", {"llm_error": type(e).__name__})
        if not guard.full:
            async for ev in _status(scope, data["cr"]["cr_id"]):
                yield ev
        return
    if (tail := guard.flush()) and not leaks_canary(guard.full):
        yield ("text", tail)


async def _check(scope: Scope, cr_ids: list[str], drafts_only: bool = False):
    if not cr_ids:
        _, rows = await asyncio.to_thread(tq.list_crs, scope, "mine")
        rows = [x for x in rows if x["status"] in (("draft",) if drafts_only else ("draft", "in_approval", "sent_back"))][:8]
        if not rows:
            yield ("text", "You have no open batches or drafts to check. Give me a batch ID (e.g. batch 3872).")
            return
        if len(rows) > 1:
            opts = [{"id": x["cr_id"], "label": f"{x['cr_id']} — {x['vendor_name']} ({x['status'].replace('_', ' ')})",
                     "message": f"What's missing in {x['cr_id']}?"} for x in rows]
            yield ("tool", "ask_user_choice", {"question": "Check which batch?"},
                   {"ok": True, "ui": {"type": "choice", "question": "Check which batch?", "options": opts}})
            return
        cr_ids = [rows[0]["cr_id"]]
    for cr_id in cr_ids[:3]:
        data = await asyncio.to_thread(tq.get_cr, scope, cr_id)
        if not data:
            yield ("tool", "check_missing_items", {"cr_id": cr_id}, {"ok": False, "error": "not_found"})
            yield ("text", f"I couldn't find {cr_id}, or it isn't visible to you.\n")
            continue
        chk = await asyncio.to_thread(checklist.check, data)
        if chk is None:
            st = data["cr"]["status"].replace("_", " ")
            yield ("text", f"{cr_id} is {st}, so there is nothing left to attach. "
                           "(Or the SOP rules are not loaded — ask the MDM team to run the SOP ingestion.)\n")
            continue
        if chk["complete"]:
            yield ("tool", "check_missing_items", {"cr_id": cr_id}, {"ok": True, "ui": chk})
            yield ("text", checklist.summary(chk) + "\n")
        else:
            yield ("text", gaps_lead(chk, data["cr"].get("requester_id") == scope.user_id) + "\n")
            yield ("tool", "check_missing_items", {"cr_id": cr_id}, {"ok": True, "ui": chk})


async def _search(scope: Scope, r: Route):
    q = (r.vendor_query or "").strip()
    rows = await asyncio.to_thread(tq.search_crs, scope, q) if len(q) >= 3 else []
    if len(rows) == 1:
        async for ev in _status(scope, rows[0]["cr_id"]):
            yield ev
        return
    if rows:
        opts = [{"id": x["cr_id"], "label": f"{x['cr_id']} — {x['vendor_name']} ({x['change_type_label']}, {x['status']})",
                 "message": f"Status of {x['cr_id']}"} for x in rows]
        yield ("tool", "search_crs", {"vendor": q}, {"ok": True, "ui": {"type": "choice", "question": "Which batch did you mean?",
                                                                       "options": opts}})
        yield ("text", f"I found {len(rows)} batches matching “{q}”. Pick one.")
        return
    title, rows = await asyncio.to_thread(tq.list_crs, scope, "mine" if scope.role == "requester" else "auto")
    yield ("tool", "list_my_crs", {"mode": "auto"}, {"ok": True, "ui": build_list(title, rows, scope)})
    yield ("text", (f"I couldn't match “{q}” to a request you can see. " if q else "") +
           "Here are your batches — give me a batch ID (e.g. batch 3872 or BATCH-2026-003872) for the full timeline.")


async def _pick_cr(scope: Scope, kind: str):
    _, rows = await asyncio.to_thread(tq.list_crs, scope, "mine" if scope.role != "mdm_team" else "open")
    rows = [x for x in rows if x["status"] == "in_approval"][:8]
    if not rows:
        yield ("text", "You have no batches in progress, so there is nothing to " + ("remind." if kind == "remind" else "escalate."))
        return
    verb = "Remind the approver of" if kind == "remind" else "Escalate"
    opts = [{"id": x["cr_id"], "label": f"{x['cr_id']} — {x['vendor_name']} (with {x['holder']})",
             "message": f"{'Remind the approver of' if kind == 'remind' else 'Escalate'} {x['cr_id']}"} for x in rows]
    yield ("tool", "ask_user_choice", {"question": f"{verb} which batch?"},
           {"ok": True, "ui": {"type": "choice", "question": f"{verb} which batch?", "options": opts}})


async def _action(scope: Scope, kind: str, cr_id: str, reason: str | None):
    tool = "propose_reminder" if kind == "remind" else "propose_escalation"
    res = await asyncio.to_thread(actions.propose, scope, cr_id, kind, reason)
    yield ("tool", tool, {"cr_id": cr_id}, res)
    if res.get("ok"):
        yield ("text", "Check the preview and press **Confirm** to send it. Nothing is sent until you confirm.")
    elif res.get("need_reason"):
        yield ("text", f"Escalations need a short business-impact reason (max 300 characters). "
                       f"{REASON_ASK.format(cr=cr_id)}.")
    else:
        yield ("text", res.get("error", "That action isn't possible right now."))


NOT_COVERED_RE = re.compile(r"^\W*the sops? (do not|don't|doesn't|does not) cover th(is|at)( question)?\W*$", re.I)


async def _sop(scope: Scope, text: str, history: list[dict], it=None):
    """it: the intent step's reading of the message. The SOPs are searched with its plain-English restatement
    (Hinglish, typos, follow-ups resolved) and its search plan; the answer still replies to the user's own words."""
    t0 = time.perf_counter()
    include_old = bool(re.search(r"\b(previous|old|earlier|superseded|v2\.0|what changed|changes? (from|since))\b", text, re.I))
    res = await (sop.run_sop(it.english, scope.role, include_superseded=include_old, plan=it.plan) if it
                 else sop.run_sop(text, scope.role, include_superseded=include_old))
    ps = res.retrieval.passages
    meta = {"retrieval_ms": res.retrieval.timings_ms, "abstain": res.abstain,
            "chunks": [p.chunk_id for p in ps],
            # evidence for the confidence badge (agent/confidence.py)
            "kg_cards": [b["type"] for b in res.blocks if b["type"] in ("approval_chain", "doc_checklist")],
            "reranked": res.retrieval.reranked, "legs": res.retrieval.legs,
            "top_rerank": max((p.rerank for p in ps if p.rerank is not None), default=None),
            "n_docs": len({p.doc_id for p in ps})}
    if res.abstain:          # nothing relevant: no source chips, no "closest" cards, just the plain answer
        yield ("meta", meta)
        yield ("text", "The SOPs don't cover this question. I can answer questions about the vendor master SOPs "
                       "(documents, approvals, SLAs, send-backs) and about your batches.")
        return

    # Sources and KG cards are held back until the answer's first sentence is known: when the model says the SOPs
    # don't cover the question, showing passages above that sentence would look like evidence for it.
    def cards():
        yield ("tool", "sop_search", {"query": text}, {"ok": True, "ui": sop.sources_block(res.retrieval),
                                                      "elapsed_ms": round((time.perf_counter() - t0) * 1000),
                                                      "legs": res.retrieval.legs, "reranked": res.retrieval.reranked})
        for b in res.blocks:
            name = {"approval_chain": "get_approval_chain", "doc_checklist": "get_required_documents",
                    "no_answer": "no_answer"}[b["type"]]
            yield ("tool", name, {}, {"ok": True, "ui": b})
        yield ("meta", meta)

    if not azure.available():
        for ev in cards():
            yield ev
        yield ("meta", {"fallback": True})
        yield ("text", guard_text(sop.fallback_answer(res), scope.role))
        return
    guard = SentenceGuard(scope.role)
    shown = not_covered = False
    try:
        async for delta in azure.stream(sop.build_messages(text, res, history), kind="strong"):
            out = guard.feed(delta)
            if out:
                if leaks_canary(guard.full):
                    yield ("text", "\n\n[answer withheld]")
                    return
                if not shown and not NOT_COVERED_RE.match(guard.full.strip()):
                    shown = True              # a real answer is coming: cards go above it
                    for ev in cards():
                        yield ev
                yield ("text", out)
    except Exception as e:  # model outage -> grounded fallback instead of an error
        log.warning("chat model call failed: %s", azure.describe_error(e))
        if not shown:
            for ev in cards():
                yield ev
        yield ("meta", {"llm_error": type(e).__name__})
        yield ("text", guard_text(sop.fallback_answer(res, azure.describe_error(e)), scope.role))
        return
    tail = guard.flush()
    if not shown:
        not_covered = bool(NOT_COVERED_RE.match(guard.full.strip()))
        if not_covered:
            yield ("meta", {**meta, "abstain": True, "model_abstain": True})
        else:
            for ev in cards():
                yield ev
    if tail and not leaks_canary(guard.full):
        yield ("text", tail)
    if not_covered:
        return
    chk = sop.post_check(guard.full, res)
    yield ("meta", {"post_check": chk})      # a failed check turns the confidence badge Medium, with the reasons
