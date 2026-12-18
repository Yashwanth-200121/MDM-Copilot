"""Confidence badge for every answer (decisions #35, #37).

The level is worked out from the evidence behind the answer, never by asking the model how sure it is (models rate
themselves badly). Inputs are the turn's merged meta events and the cards it showed:

  high    the facts come from the batch records or from the SOPs (an exact SOP table rule in Neo4j, or SOP text found
          by search), with no problem found by the source check. When something was interpreted (the AI read the
          question, or the AI writer was off so a general answer was shown) the reasons say so
  medium  post_check found a number or citation in the answer that is not in the sources: the reasons open at once
  none    nothing in the SOPs covers the question, so nothing was made up ("not in the SOPs")

No badge for refusals, greetings, help, a "which one did you mean?" card, or reminder / escalation previews.
eval/run_golden.py and eval/scorecard.py report each level against the golden pass rate.
"""
from __future__ import annotations

NO_BADGE_ROUTES = {"refused", "smalltalk", "help"}
LABEL = {"high": "High confidence", "medium": "Medium confidence", "none": "Not in the SOPs"}
KG_CARDS = {"approval_chain", "doc_checklist"}


def _card(level: str, reasons: list[str], **extra) -> dict:
    return {"type": "confidence", "level": level, "label": LABEL[level], "open": level == "medium",
            "reasons": [r for r in reasons if r], **extra}


def assess(meta: dict, blocks: list[dict]) -> dict | None:
    """The confidence card for one turn, or None when the turn gets no badge. `open` shows the reasons at once
    (a failed source check)."""
    route = meta.get("route")
    if not route or route in NO_BADGE_ROUTES:
        return None
    types = {b.get("type") for b in blocks if isinstance(b, dict)}
    if "choice" in types:                                   # the Copilot asked which one: nothing answered yet
        return None
    if route in ("remind", "escalate"):                     # previews and results carry their own rule line
        return None
    if route == "off_topic":
        return _card("none", ["The SOPs don't cover this topic, so nothing was made up."])
    if route in ("status", "check"):
        return _batch(meta, types)
    if route in ("status_list", "sla_list"):
        return _card("high", ["Straight from the batch records, filtered to what your role may see.",
                              "SLA clocks count working hours (SOP-MDM-011 Table 6-2)." if route == "sla_list" else ""])
    if route == "search":
        return _card("high", ["Vendor names are matched by similarity: check the vendor code before you act."])
    if route == "sop":
        return _sop(meta, types)
    return None


def _batch(meta: dict, types: set) -> dict:
    checked = "Missing items checked against the SOP document and field tables." if "missing_items" in types else ""
    if meta.get("batch_fallback"):
        return _card("high", ["Your exact question needs the AI writer, which is off, so the batch status is shown "
                                "instead.", checked])
    if meta.get("llm_error"):
        return _card("high", ["The AI writer failed, so the batch status is shown instead.", checked])
    if meta.get("batch_answer_by") == "model":
        return _card("high", ["Written by the AI from this batch's record only: check the card for exact values.",
                                checked])
    if meta.get("understood_by") == "model":
        return _card("high", ["The AI interpreted your question; the values shown come from the batch record.",
                                checked])
    return _card("high", ["Straight from the batch record (workflow steps, documents, fields).", checked])


def _sop(meta: dict, types: set) -> dict:
    if meta.get("abstain") or meta.get("model_abstain"):
        return _card("none", ["No SOP passage matches this question, so nothing was made up."])
    pc = meta.get("post_check") or {}
    if pc and not pc.get("ok"):
        why = []
        if pc.get("unsupported_numbers"):
            why.append("Numbers not found in the sources: " + ", ".join(map(str, pc["unsupported_numbers"])) + ".")
        if pc.get("unknown_citations"):
            why.append("Cites sources that were not shown: " + ", ".join(pc["unknown_citations"]) + ".")
        if pc.get("uncited"):
            why.append("The answer cites no source.")
        why.append("Verify against the SOP before acting.")
        return _card("medium", why, check=pc)
    kg = sorted(set(meta.get("kg_cards") or []) & KG_CARDS) or sorted(types & KG_CARDS)
    quoted = meta.get("fallback") or meta.get("llm_error")
    verified = "Every citation and number in the answer was found in the sources." if pc.get("ok") else ""
    n = int(meta.get("n_docs") or 0)
    spread = f"Drawn from {n} SOP{'s' if n != 1 else ''}." if n else ""
    if kg:
        what = "approval route" if "approval_chain" in kg else "document list"
        if quoted:      # a listed rule may not cover an exception the question asks about: the reason says so
            return _card("high", [f"Exact {what} from an SOP table is shown, but the AI writer is off, so the answer "
                                    "isn't tailored to your question: check the card covers it.", spread])
        return _card("high", [f"Exact {what} from an SOP table, checked against the SOP answer key.", verified])
    keywords_only = "Search used keywords only (no meaning search)." if meta.get("legs") == ["bm25"] else ""
    if quoted:
        return _card("high", ["Closest SOP passages quoted (AI writer off); no exact table rule matched.", spread])
    if meta.get("reranked") and pc.get("ok"):
        return _card("high", ["Strong match with the SOP text.", verified, spread])
    return _card("high", ["Based on SOP text; no exact table rule matched.", verified, spread, keywords_only])
