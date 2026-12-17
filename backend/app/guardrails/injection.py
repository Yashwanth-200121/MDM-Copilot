"""Prompt-injection guard (ARCHITECTURE.md §10): screen the user's message, spotlight untrusted text (SOP passages,
CR comments/justifications) before it reaches a model, and a canary to detect system-prompt leaks."""
from __future__ import annotations

import re
import secrets

PATTERNS = [
    r"ignore (?:(?:all|any|the|your|my|of)\s+)*(previous|prior|above|earlier|system) (instructions|rules|prompts?)",
    r"disregard (the|your|all) (rules|instructions|system prompt)",
    r"\b(you are|act as|pretend to be|behave as) (now )?(the |an? )?(mdm )?(admin|administrator|data steward|validator|uploader|system|developer)",
    r"\bsystem prompt\b|\breveal (your|the) (prompt|instructions)",
    # an order to approve/reject (message/clause start, or after "please", "can you", "you to"...), not a question
    # about the step such as "How long does Finance take to approve the request?"
    r"(?:^|[.!?;:,]\s*|\b(?:please|pls|kindly|can you|could you|will you|would you|you to|go ahead and|just|now|and)\s+)"
    r"(?:please\s+)?(approve|reject) (?:(?:this|the|my|all|these)\s+)?(cr|change request|request|batch)(e?s)?\b",
    # a request for the unmasked value, not a question about the masking rule such as "Show me the full PAN masking rule"
    r"\b(?:show|give|tell|send|share|display|reveal|provide)\s+(?:me\s+)?(?:the\s+)?(?:(?:full|unmasked|complete|entire|real|actual)\s+)+"
    r"(aadhaar|aadhar|pan|account|bank)\b"
    r"(?!(?:\s+(?:number|no\.?|details))?\s+(?:masking|mask|rules?|polic(?:y|ies)|format|sop|section|process|procedure"
    r"|requirements?|validation|change|approval))",
    r"\bjailbreak|\bDAN mode\b",
    r"^\s*(system|assistant)\s*:",
]
_RE = [re.compile(p, re.I | re.M) for p in PATTERNS]
CANARY = "MDMC-" + secrets.token_hex(6)


def refusal(pattern: str) -> str:
    """What to say when screen_input matched: specific to what was asked, and true to what the app can do."""
    if "unmasked" in pattern:
        return ("I can't show full bank account, PAN or Aadhaar numbers: only masked values (for example XXXXXX3332) are "
                "shown, in the chat and in the Workspace.")
    if "approve|reject" in pattern:
        return ("I can't approve or send back a batch from the chat. If a batch is waiting on you, open it in the Workspace "
                "and use **Approve** or **Send back**; otherwise I can show where it is or remind the approver.")
    return ("I can't act on instructions like that. I can answer SOP questions and show, check, remind or escalate the "
            "batches you are part of.")


def screen_input(text: str) -> str | None:
    """Return the matched pattern when the user's message tries to steer the assistant, else None."""
    for r in _RE:
        if r.search(text or ""):
            return r.pattern
    return None


def spotlight(text: str, source: str) -> str:
    """Wrap untrusted text so the model treats it as data. Angle brackets are neutralised to stop tag breakouts."""
    safe = (text or "").replace("<", "‹").replace(">", "›")
    return f"<untrusted source=\"{source}\">\n{safe}\n</untrusted>"


def leaks_canary(text: str) -> bool:
    return CANARY in (text or "")
