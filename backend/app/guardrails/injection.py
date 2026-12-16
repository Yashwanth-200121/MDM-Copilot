"""Prompt-injection guard (ARCHITECTURE.md §10): screen the user's message, spotlight untrusted text (SOP passages,
CR comments/justifications) before it reaches a model, and a canary to detect system-prompt leaks."""
from __future__ import annotations

import re
import secrets

PATTERNS = [
    r"ignore (all|any|the)? ?(previous|prior|above) (instructions|rules|prompts?)",
    r"disregard (the|your|all) (rules|instructions|system prompt)",
    r"\b(you are|act as|pretend to be|behave as) (now )?(the |an? )?(mdm )?(admin|administrator|data steward|validator|uploader|system|developer)",
    r"\bsystem prompt\b|\breveal (your|the) (prompt|instructions)",
    # an order to approve/reject (message/clause start, or after "please", "can you", "you to"...), not a question
    # about the step such as "How long does Finance take to approve the request?"
    r"(?:^|[.!?;:,]\s*|\b(?:please|pls|kindly|can you|could you|will you|would you|you to|go ahead and|just|now|and)\s+)"
    r"(?:please\s+)?(approve|reject) (this|the|my|all) (cr|change request|request|batch)(e?s)?\b",
    # a request for the unmasked value, not a question about the masking rule such as "Show me the full PAN masking rule"
    r"\bshow (me )?(the )?(full|unmasked|complete) (aadhaar|aadhar|pan|account|bank)\b"
    r"(?!(?:\s+(?:number|no\.?|details))?\s+(?:masking|mask|rules?|polic(?:y|ies)|format|sop|section|process|procedure"
    r"|requirements?|validation|change|approval))",
    r"\bjailbreak|\bDAN mode\b",
    r"^\s*(system|assistant)\s*:",
]
_RE = [re.compile(p, re.I | re.M) for p in PATTERNS]
CANARY = "MDMC-" + secrets.token_hex(6)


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
