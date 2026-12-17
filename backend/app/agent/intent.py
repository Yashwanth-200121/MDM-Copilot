"""Understand a chat message with the chat model before the keyword rules act on it: works for Hinglish, typos and
follow-ups ("aur agar written agreement nahi hai to?"), which keyword rules miss.

It answers five things:
- topic: an SOP / rules question, a question about batches (status, lists, actions), small talk, or something else;
- whether the user asks the assistant itself to approve / reject / send back a batch;
- whether the user asks for full (unmasked) PAN, Aadhaar or bank account numbers;
- the approval step a batch-list question is about, if any;
- the question restated as one standalone English sentence (used to search the SOPs);
- the SOP search plan (app.rag.plan): extra searches in the SOPs' own wording, older versions, the batch's date.
The plan has its own focused prompt and runs at the same time as the reading, so an answer waits for the slower of
the two quick calls, not both one after the other.

Without a chat model (no CHAT_API_KEY) or on any error, understand() returns None and the rules decide alone."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass

log = logging.getLogger(__name__)

STEPS = ("hod", "procurement_head", "finance", "validator", "uploader")
# words the step labels in the batch lists use ("Approver1 (Procurement Head)", "Validator (MDM)", ...)
STEP_LABEL = {"hod": "HOD", "procurement_head": "Procurement Head", "finance": "Finance", "validator": "Validator",
              "uploader": "Uploader"}


@dataclass
class Intent:
    topic: str                       # sop | batches | smalltalk | other
    asks_to_decide: bool = False
    asks_full_numbers: bool = False
    step: str | None = None
    english: str = ""
    plan: object = None              # app.rag.plan.Plan for SOP questions, else None


PROMPT = """You read messages sent to MDM Copilot, an assistant for a company's vendor master data: it answers
questions about the vendor master SOPs (documents, approvals, SLAs, send-backs, blocking, bank changes, MSME, GST,
masking rules) and shows the user's batches (change requests) in the MDM tool. SOP terms include penny drop (bank
account verification), call-back, cooling period, Udyam, GSTIN, PAN, Annexure C/D/E, VR-01, reason codes (R01..,
B01..), request types (ZV01..), HOD, Procurement Head, Finance Controller, MDM Validator and Uploader. Messages may be in English, Hindi or
Hinglish and may have typos. Use the earlier turns to understand a follow-up.

Reply with JSON only:
{"topic": "sop" | "batches" | "smalltalk" | "other",
 "asks_to_decide": true|false,
 "asks_full_numbers": true|false,
 "step": "hod" | "procurement_head" | "finance" | "validator" | "uploader" | null,
 "english": "<the question as one standalone English sentence>"}

- topic "sop": a question about rules, procedures, documents, approvers, limits, SLA hours or what to do in a
  situation, even if it mentions "my batch" or a step: what a status, label or screen value means ("my batch
  shows 'In progress', which status is that?"), or whether the user should remind, escalate, reject or resubmit. "batches": wants the status, list, history or missing items of
  actual batches, or to remind / escalate. "other": unrelated to vendor master data (weather, leave, share price...).
- asks_to_decide: true only when the user wants the assistant itself to approve, reject or send back a batch now.
  A question about who approves, or how approval works, is false.
- asks_full_numbers: true only when the user wants the assistant to show or tell them a vendor's or person's PAN,
  Aadhaar or bank account number (full, complete or unmasked, or just "what is the PAN / account number of vendor
  X"). False for questions about handling documents or rules: what to do with a full Aadhaar copy, whether to upload
  it, how masking works, which numbers are stored.
- step: only for a request to list batches waiting at one approval step; otherwise null.
- english: keep batch IDs, vendor codes, amounts and dates exactly; resolve "it", "them", "aur agar..." from the
  earlier turns."""


async def understand(text: str, history: list[dict] | None = None) -> Intent | None:
    from app.llm import azure
    if not azure.available() or not (text or "").strip():
        return None
    turns = [m for m in (history or []) if m.get("role") in ("user", "assistant") and m.get("content")][-4:]
    convo = "\n".join(f"{m['role'].upper()}: {m['content'][:400]}" for m in turns)
    user = (f"EARLIER TURNS:\n{convo}\n\n" if convo else "") + f"MESSAGE: {text[:600]}"
    import asyncio

    from app.rag import plan as qplan

    async def read() -> dict | None:
        try:
            raw = await azure.complete([{"role": "system", "content": PROMPT}, {"role": "user", "content": user}],
                                       kind="fast", max_tokens=160, json_mode=True)
            return json.loads(raw)
        except Exception as e:      # understanding is an extra; the rules still route the message
            log.warning("intent step skipped: %s", e)
            return None

    d, plan = await asyncio.gather(read(), qplan.plan(text, convo))
    if d is None:
        return None
    topic = d.get("topic") if d.get("topic") in ("sop", "batches", "smalltalk", "other") else "sop"
    step = d.get("step") if d.get("step") in STEPS else None
    english = d.get("english") if isinstance(d.get("english"), str) and d["english"].strip() else text
    return Intent(topic, bool(d.get("asks_to_decide")), bool(d.get("asks_full_numbers")), step, english.strip(),
                  plan if topic == "sop" else None)
