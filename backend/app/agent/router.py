"""Rules-first router (ARCHITECTURE.md §2.1). Deterministic for the common shapes; luna is asked only when the rules
cannot decide between SOP and request tracking. Follow-ups ("remind them", "and escalate it", "what's missing?")
reuse the last batch ID found earlier in the conversation."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from app.tracking.queries import VENDOR_CODE_RE, normalize_cr_id

LIST_RE = re.compile(r"\b(pending (with|on) me|waiting (for|on) me|my (requests|batches|crs|change requests|queue|approvals|drafts)|"
                     r"(what|which)( crs?| requests?| batch(es)?)?( (is|are)|['’]s) pending|to approve(?!\s+(the|a|an|this|that|it|bank|vendor)\b)|my pending|show (me )?my|"
                     r"(list|show) (all )?(open|pending) (crs|requests|batches))\b", re.I)
# Personal worklist: "pending with me", "how many requests should I approve?", "what do I have to validate?".
# Lists only what the caller holds (all roles); "my queue" is personal too. The MDM team's shared queue has its own
# wording (TEAM_QUEUE_RE): "show the MDM queue", "team queue", "all queue".
# Not "should I approve a vendor without GST?" / "...requests above 50 lakh?" (SOP questions about a kind of request).
_ACT = r"(approve|validate|upload|review|act on|action|sign off)"
_NOT_A_KIND = (r"(?!\s+(a|an|the|this|that|it|bank|vendor|msme|gst\w*|pan|new|any|requests? (above|over|below|under|with|without|"
               r"for|if|where|that|when)|batch(es)? (above|over|below|under|with|without|for|if|where|that|when))\b)")
WITH_ME_RE = re.compile(r"\b((pending|waiting|sitting|lying|stuck|parked) (with|on|for) me|my (own )?(queue|worklist|work list|tasks|plate|desk)|(requests?|batch(es)?|crs?) (are |is )?with me|"
                        r"assigned to me|on my (plate|desk)|my (pending )?approvals|(waiting|pending) (for )?my (approval|action|review)|"
                        rf"(should|must|do|need to|have to|got to) i {_ACT}{_NOT_A_KIND}|"
                        rf"i (should|must|need to|have to|got to) {_ACT}{_NOT_A_KIND})", re.I)
TEAM_QUEUE_RE = re.compile(r"\b((mdm|team|teams|team's|all|whole|full|shared|entire|common|validator|uploader)( team)? queue|"
                           r"queue of (the )?(mdm|team)|(everything|all batches) (waiting|pending) (at|in|for|with) (the )?(mdm|validator|uploader))\b", re.I)
# "what's missing in my batch?", "is my draft complete?", "did I attach everything?"
CHECK_RE = re.compile(r"\b(missing|incomplete|is (it|this|my \w+) complete|complete\?|anything (else )?(left|pending|missing)|"
                      r"what else (do i|should i|to)|ready to submit|did i (attach|upload|miss|forget)|forgot|"
                      r"check (my |this |the )?(batch|draft|request|documents|docs|attachments|fields)|"
                      r"all (the )?(documents|docs|fields|attachments))\b", re.I)
REMIND_RE = re.compile(r"\b(remind|reminder|nudge|chase|follow[- ]?up with)\b", re.I)
ESCALATE_RE = re.compile(r"\bescalat\w*\b", re.I)
STATUS_WORDS = re.compile(r"\b(status|where is|where's|track|progress|stuck|update on|what happened|why (was|is)|"
                          r"sent back|rejected|who has|pending with|lying with|delayed|closed by|when will .{0,30}clos\w*)\b", re.I)
SOP_WORDS = re.compile(r"\b(sop|policy|procedure|document|documents|docs|required|requirement|need|approv\w*|matrix|gst\w*|"
                       r"pan|udyam|msme|bank proof|cheque|allowed|can i|how (do|to|should)|rule|section|table|§|"
                       r"delegat\w*|threshold|lakh|kyc|aadha?ar|mask\w*|penny|block\w*|unblock\w*|reason code|"
                       r"escalation (rule|matrix|policy)|what is|explain)\b", re.I)
# "which batches breached SLA?", "what's about to breach with me?", "overdue batches" -> SLA worklist
SLA_RE = re.compile(r"\bsla\b|\b(breach(ed|es|ing)?|overdue|at risk|about to breach|past due)\b.{0,40}\b(batch\w*|requests?|crs?|me|my|mine|queue|pending)\b|"
                    r"\b(batch\w*|requests?|crs?|me|my|queue|pending)\b.{0,40}\b(breach(ed|es|ing)?|overdue|at risk|about to breach|past due)\b", re.I)
# ... but "what is the SLA for the Finance step?" is an SOP question (SOP-MDM-011 Table 6-2)
SLA_RULE_RE = re.compile(r"\b(what (is|are) (the |an? )?((overall|total|end[- ]to[- ]end|normal|urgent|standard|step|approval) )*sla|sla (for|of) (the |a |an |each |every )?(hod|finance|procurement|validator|uploader|step|urgent)|"
                         r"sla (target|policy|rule|matrix|table|time|limit)s?|(end[- ]to[- ]end|overall) sla|how (long|many hours)|explain|define|meaning|counted|calculat\w*)\b", re.I)
SMALLTALK_RE = re.compile(r"^\s*(hi|hello|hey|thanks|thank you|good (morning|afternoon|evening)|ok|okay|cool|great)[\s!.]*$", re.I)
HELP_RE = re.compile(r"^\s*(help|what can you do|who are you)\??\s*$", re.I)
# Questions about the rule, even when they mention "my batch", "sent back", "breach" or "escalate":
# "How long do I have to resubmit a batch that was sent back?", "Should I escalate?", "At what point does a batch show
# 'About to breach'?", "Does the SLA clock keep running while my batch is sent back?", "Which batch status is that?"
SOP_PHRASING = re.compile(r"\b(rules? for|how (does|do|can)|policy on|is it allowed|when (can|should)|what does the sop|"
                          r"how long (do|does|will|can|should|may) (i|we|you|they|a|an|the|my)\b(?! (batch|request|cr)\w* (been|taken))|"
                          r"how many (calendar |working )?(days|hours)|at what point|(am|are) (i|we) allowed|allowed to|"
                          r"(does|do|will) the (sla|step|end[- ]to[- ]end)( clock)?|sla clock|clocks? (keep|stop|pause|run)|"
                          r"should (i|we) (reject|escalate|send|return|block)\b(?! (batch|it now|this one)\b)|"
                          r"which (batch |request )?status|what (does|do) .{0,40}\b(mean|show)|who (receives|gets|is informed))\b", re.I)


@dataclass
class Route:
    intent: str                       # status | status_list | sla_list | search | check | remind | escalate | sop | smalltalk | help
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
    if ESCALATE_RE.search(t) and not asks_rule and (ids or re.search(r"\b(it|this|them|that|my|the cr|request|batch)\b", t, re.I)):
        return Route("escalate", ids or [x for x in [last_cr_id(history)] if x])
    if CHECK_RE.search(t) and not asks_rule and not re.search(r"\b(what (happens|if)|if (a|an|the|my|any))\b", t, re.I):
        mine = re.search(r"\bmy (drafts?|batch(es)?|requests?)\b", t, re.I)    # "my draft": check the user's own, not the last id
        return Route("check", ids or ([] if mine else [x for x in [last_cr_id(history)] if x]))
    if ids:
        return Route("status", ids)
    if SLA_RE.search(t) and not asks_rule and not SLA_RULE_RE.search(t):
        return Route("sla_list")
    if VENDOR_CODE_RE.search(t):
        return Route("search", vendor_query=VENDOR_CODE_RE.search(t).group(0).upper())
    # "How long does Finance take to approve the request?" is a timing (SOP) question, not "what do I have to approve"
    if TEAM_QUEUE_RE.search(t) and not asks_rule:
        return Route("status_list")
    if WITH_ME_RE.search(t) and not asks_rule and not re.search(r"\b(delegat\w*|on leave|out of office|how long)\b", t, re.I):
        return Route("status_list")
    if LIST_RE.search(t) and not re.search(r"\b(delegat\w*|on leave|out of office|how (long|many (hours|days)))\b", t, re.I):
        return Route("status_list")
    if STATUS_WORDS.search(t) and not asks_rule and not SOP_WORDS.search(t):
        return Route("search", vendor_query=_vendor_phrase(t))
    if STATUS_WORDS.search(t) and not asks_rule and re.search(r"\b(my|our) (request|batch|cr|vendor)\b", t, re.I):
        return Route("search", vendor_query=_vendor_phrase(t))
    if re.search(r"\b(it|this one|that one)\b", t, re.I) and STATUS_WORDS.search(t) and last_cr_id(history):
        return Route("status", [last_cr_id(history)])
    return Route("sop")


def _vendor_phrase(t: str) -> str:
    q = re.sub(STATUS_WORDS, " ", t)
    q = re.sub(r"\b(of|for|the|my|our|request|batch|cr|change|vendor|is|what|where|creation|with|a|an|please|show|me|lying)\b", " ", q,
               flags=re.I)
    return re.sub(r"[^\w&.\- ]", " ", q).strip()


CLASSIFY_PROMPT = """Classify the user's message for a vendor master data (MDM tool) assistant. Reply with JSON only:
{"intent": "sop" | "status" | "status_list" | "sla_list" | "check" | "remind" | "escalate" | "smalltalk", "vendor": string|null}
sop = question about SOPs/policy/approval rules/required documents in general. status = about a specific batch
(request). status_list = list of the user's batches or what is pending with them. sla_list = which of the user's
batches have breached or are about to breach their SLA (a question about the SLA rule itself is sop). check = whether the user's own
batch or draft is missing documents or fields."""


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
    if intent not in ("sop", "status", "status_list", "sla_list", "check", "remind", "escalate", "smalltalk"):
        return None
    if intent == "status":
        return Route("search", vendor_query=d.get("vendor") or _vendor_phrase(text), reason="luna")
    return Route(intent, reason="luna")
