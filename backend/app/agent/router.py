"""Rules-first router (ARCHITECTURE.md §2.1). Deterministic for the common shapes; luna is asked only when the rules
cannot decide between SOP and request tracking. Follow-ups ("remind them", "and escalate it") reuse the last CR id
found earlier in the conversation."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from app.tracking.queries import VENDOR_CODE_RE, normalize_cr_id

LIST_RE = re.compile(r"\b(pending (with|on) me|waiting (for|on) me|my (requests|crs|change requests|queue|approvals)|"
                     r"(what|which)( crs?| requests?)? (is|are) pending|to approve|my pending|show (me )?my|"
                     r"(list|show) (all )?(open|pending) (crs|requests))\b", re.I)
REMIND_RE = re.compile(r"\b(remind|reminder|nudge|chase|follow[- ]?up with)\b", re.I)
ESCALATE_RE = re.compile(r"\bescalat\w*\b", re.I)
STATUS_WORDS = re.compile(r"\b(status|where is|where's|track|progress|stuck|update on|what happened|why (was|is)|"
                          r"sent back|rejected|who has|pending with)\b", re.I)
SOP_WORDS = re.compile(r"\b(sop|policy|procedure|document|documents|docs|required|requirement|need|approv\w*|matrix|gst\w*|"
                       r"pan|udyam|msme|bank proof|cheque|allowed|can i|how (do|to|should)|rule|section|table|§|"
                       r"delegat\w*|threshold|lakh|kyc|aadha?ar|mask\w*|penny|block\w*|unblock\w*|reason code|"
                       r"escalation (rule|matrix|policy)|what is|explain)\b", re.I)
SMALLTALK_RE = re.compile(r"^\s*(hi|hello|hey|thanks|thank you|good (morning|afternoon|evening)|ok|okay|cool|great)[\s!.]*$", re.I)
HELP_RE = re.compile(r"^\s*(help|what can you do|who are you)\??\s*$", re.I)
SOP_PHRASING = re.compile(r"\b(rules? for|how (does|do|can)|policy on|is it allowed|when (can|should)|what does the sop)\b", re.I)


@dataclass
class Route:
    intent: str                       # status | status_list | search | remind | escalate | sop | smalltalk | help
    cr_ids: list[str] = field(default_factory=list)
    vendor_query: str | None = None
    reason: str = "rules"


def last_cr_id(history: list[dict]) -> str | None:
    for m in reversed(history):
        ids = normalize_cr_id(m.get("content") or "")
        if ids:
            return ids[-1]
    return None


def route(text: str, history: list[dict]) -> Route:
    t = text.strip()
    ids = normalize_cr_id(t)
    if SMALLTALK_RE.match(t):
        return Route("smalltalk")
    if HELP_RE.match(t):
        return Route("help")
    asks_rule = bool(SOP_PHRASING.search(t))
    if REMIND_RE.search(t) and not asks_rule:
        return Route("remind", ids or [x for x in [last_cr_id(history)] if x])
    if ESCALATE_RE.search(t) and not asks_rule and (ids or re.search(r"\b(it|this|them|that|my|the cr|request)\b", t, re.I)):
        return Route("escalate", ids or [x for x in [last_cr_id(history)] if x])
    if ids:
        return Route("status", ids)
    if VENDOR_CODE_RE.search(t):
        return Route("search", vendor_query=VENDOR_CODE_RE.search(t).group(0).upper())
    if LIST_RE.search(t):
        return Route("status_list")
    if STATUS_WORDS.search(t) and not asks_rule and not SOP_WORDS.search(t):
        return Route("search", vendor_query=_vendor_phrase(t))
    if STATUS_WORDS.search(t) and re.search(r"\b(my|our) (request|cr|vendor)\b", t, re.I):
        return Route("search", vendor_query=_vendor_phrase(t))
    if re.search(r"\b(it|this one|that one)\b", t, re.I) and STATUS_WORDS.search(t) and last_cr_id(history):
        return Route("status", [last_cr_id(history)])
    return Route("sop")


def _vendor_phrase(t: str) -> str:
    q = re.sub(STATUS_WORDS, " ", t)
    q = re.sub(r"\b(of|for|the|my|our|request|cr|change|vendor|is|what|where|creation|with|a|an|please|show|me)\b", " ", q,
               flags=re.I)
    return re.sub(r"[^\w&.\- ]", " ", q).strip()


CLASSIFY_PROMPT = """Classify the user's message for an SAP MDG vendor-master assistant. Reply with JSON only:
{"intent": "sop" | "status" | "status_list" | "remind" | "escalate" | "smalltalk", "vendor": string|null}
sop = question about SOPs/policy/approval rules/required documents. status = about a specific change request.
status_list = list of the user's requests or what is pending with them."""


async def classify(text: str) -> Route | None:
    from app.llm import azure
    if not azure.available():
        return None
    try:
        raw = await azure.complete([{"role": "system", "content": CLASSIFY_PROMPT}, {"role": "user", "content": text[:500]}],
                                   kind="fast", max_tokens=60, json_mode=True)
        d = json.loads(raw)
    except Exception:
        return None
    intent = d.get("intent")
    if intent not in ("sop", "status", "status_list", "remind", "escalate", "smalltalk"):
        return None
    if intent == "status":
        return Route("search", vendor_query=d.get("vendor") or _vendor_phrase(text), reason="luna")
    return Route(intent, reason="luna")
