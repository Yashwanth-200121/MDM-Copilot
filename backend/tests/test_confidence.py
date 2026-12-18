"""Confidence badge (decision #35): agent/confidence.py and its wiring in engine.run_turn. No database or model.
    .venv\\Scripts\\python -m pytest tests/test_confidence.py -v
"""
from __future__ import annotations

import asyncio

import pytest

from app.agent import confidence, engine
from app.agent.confidence import assess

OK = {"ok": True, "unknown_citations": [], "uncited": False, "unsupported_numbers": []}
LABELS = {"high": "High confidence", "medium": "Medium confidence", "none": "Not in the SOPs"}


def level(meta: dict, blocks: list | None = None) -> str | None:
    card = assess(meta, blocks or [])
    return card and card["level"]


# ------------------------------------------------------------------ no badge

@pytest.mark.parametrize("route", ["refused", "smalltalk", "help", None])
def test_no_badge_for_refusals_greetings_and_help(route):
    assert assess({"route": route} if route else {}, []) is None


def test_no_badge_when_the_copilot_asks_which_one():
    assert assess({"route": "status"}, [{"type": "choice"}]) is None


@pytest.mark.parametrize("route", ["remind", "escalate"])
def test_no_badge_on_action_previews(route):
    assert assess({"route": route}, [{"type": "action_preview"}]) is None


# ------------------------------------------------------------------ batches and lists

def test_batch_status_from_the_record_is_high():
    card = assess({"route": "status", "understood_by": "shortcut"}, [{"type": "status_timeline"}, {"type": "missing_items"}])
    assert card["level"] == "high" and any("Missing items" in r for r in card["reasons"])


def test_batch_question_read_by_the_model_is_high_and_says_so():
    card = assess({"route": "status", "understood_by": "model"}, [])
    assert card["level"] == "high" and "interpreted" in card["reasons"][0]


def test_batch_answer_written_by_the_model_is_high_and_says_so():
    card = assess({"route": "status", "batch_answer_by": "model"}, [])
    assert card["level"] == "high" and "Written by the AI" in card["reasons"][0]


def test_batch_fallback_without_the_model_says_so():
    card = assess({"route": "status", "batch_fallback": "status"}, [{"type": "status_timeline"}])
    assert card["level"] == "high" and "AI writer" in card["reasons"][0]


def test_batch_model_failure_wins_over_model_answer():
    card = assess({"route": "status", "batch_answer_by": "model", "llm_error": "Timeout"}, [])
    assert "failed" in card["reasons"][0]


@pytest.mark.parametrize("route", ["status_list", "sla_list", "check"])
def test_lists_and_checks_from_the_records_are_high(route):
    assert level({"route": route}) == "high"


def test_vendor_search_reminds_to_check_the_code():
    card = assess({"route": "search"}, [])
    assert card["level"] == "high" and "vendor code" in card["reasons"][0]


# ------------------------------------------------------------------ SOP answers

def test_exact_table_rule_is_high():
    card = assess({"route": "sop", "kg_cards": ["approval_chain"], "post_check": OK}, [{"type": "approval_chain"}])
    assert card["level"] == "high" and "approval route" in card["reasons"][0]


def test_exact_rule_quoted_without_the_model_says_so():
    card = assess({"route": "sop", "kg_cards": ["doc_checklist"], "fallback": True}, [])
    assert card["level"] == "high" and "AI writer is off" in card["reasons"][0]


def test_failed_post_check_is_medium_even_with_a_table_rule():
    pc = {"ok": False, "unsupported_numbers": ["30"], "unknown_citations": ["S9"], "uncited": False}
    card = assess({"route": "sop", "kg_cards": ["approval_chain"], "post_check": pc}, [])
    assert card["level"] == "medium" and card["check"] == pc
    assert any("30" in r for r in card["reasons"]) and any("S9" in r for r in card["reasons"])


def test_uncited_answer_is_medium():
    assert level({"route": "sop", "post_check": {"ok": False, "uncited": True}}) == "medium"


def test_strong_text_match_is_high():
    card = assess({"route": "sop", "reranked": True, "top_rerank": 0.8, "post_check": OK, "n_docs": 2}, [])
    assert card["level"] == "high" and "Strong match" in card["reasons"][0]


def test_keyword_only_answer_says_so():
    card = assess({"route": "sop", "reranked": False, "post_check": OK, "legs": ["bm25"], "n_docs": 1}, [])
    assert card["level"] == "high" and any("keywords only" in r for r in card["reasons"])


def test_quoted_text_without_the_model_says_so():
    card = assess({"route": "sop", "fallback": True, "n_docs": 3}, [])
    assert card["level"] == "high" and "AI writer off" in card["reasons"][0]


@pytest.mark.parametrize("meta", [{"route": "sop", "abstain": True}, {"route": "sop", "model_abstain": True},
                                  {"route": "off_topic"}])
def test_not_covered_says_not_in_the_sops(meta):
    card = assess(meta, [])
    assert card["level"] == "none" and card["label"] == "Not in the SOPs"


# ------------------------------------------------------------------ the three levels

def test_only_three_levels_exist():
    metas = [{"route": r} for r in ("status", "status_list", "sla_list", "search", "check", "off_topic", "sop")]
    metas += [{"route": "status", "understood_by": "model"}, {"route": "sop", "fallback": True},
              {"route": "sop", "post_check": {"ok": False, "uncited": True}}, {"route": "sop", "abstain": True},
              {"route": "sop", "kg_cards": ["approval_chain"], "post_check": {"ok": False, "unknown_citations": ["S9"]}}]
    for m in metas:
        card = assess(m, [])
        assert card["level"] in LABELS and card["label"] == LABELS[card["level"]]


def test_medium_opens_its_reasons():
    card = assess({"route": "sop", "post_check": {"ok": False, "unsupported_numbers": ["30"]}}, [])
    assert card["open"] is True and any("Verify" in r for r in card["reasons"])
    assert assess({"route": "status_list"}, [])["open"] is False


def test_card_shape_is_what_the_frontend_reads():
    card = assess({"route": "status_list"}, [])
    assert set(card) >= {"type", "level", "label", "reasons", "open"} and card["type"] == "confidence"
    assert all(isinstance(r, str) and r for r in card["reasons"])          # empty reasons are dropped


# ------------------------------------------------------------------ wiring: one badge per answer, before follow-ups

def _run(monkeypatch, events):
    async def fake_turn(scope, text, history):
        for ev in events:
            yield ev
    monkeypatch.setattr(engine, "_run_turn", fake_turn)
    monkeypatch.setattr(engine.followups, "build", lambda *a, **k: [{"text": "next"}])

    async def collect():
        return [ev async for ev in engine.run_turn(type("S", (), {"role": "requester"})(), "q", [])]
    return asyncio.run(collect())


def test_run_turn_adds_one_badge_after_the_answer_and_before_followups(monkeypatch):
    evs = _run(monkeypatch, [("meta", {"route": "sop"}), ("meta", {"kg_cards": ["approval_chain"]}),
                             ("tool", "get_approval_chain", {}, {"ok": True, "ui": {"type": "approval_chain"}}),
                             ("text", "HOD then Finance [S1]."), ("meta", {"post_check": OK})])
    kinds = [e[0] if e[0] != "tool" else e[1] for e in evs]
    assert kinds.count("answer_confidence") == 1
    assert kinds.index("answer_confidence") > kinds.index("text") and kinds[-1] == "followups"
    card = next(e[3]["ui"] for e in evs if e[0] == "tool" and e[1] == "answer_confidence")
    assert card["level"] == "high"
    assert ("meta", {"confidence": "high"}) in evs                    # saved with the turn and in the audit log


def test_run_turn_adds_no_badge_to_small_talk(monkeypatch):
    evs = _run(monkeypatch, [("meta", {"route": "smalltalk"}), ("text", "Hello!")])
    assert not any(e[0] == "tool" and e[1] == "answer_confidence" for e in evs)


def test_badge_failure_never_breaks_the_answer(monkeypatch):
    monkeypatch.setattr(confidence, "assess", lambda *a: 1 / 0)
    evs = _run(monkeypatch, [("meta", {"route": "sop"}), ("text", "An answer.")])
    assert ("text", "An answer.") in evs and evs[-1][0] == "followups"
