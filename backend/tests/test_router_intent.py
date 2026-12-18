"""Routing a chat turn: rules decide only when their signals agree, otherwise the model fills a form (router.py).
No model here: its part is tested by feeding the form in; live by `python -m evals.run_router`."""
from __future__ import annotations

import pytest

from app.agent import router
from app.agent.router import Route, shortcut

PREV = [{"role": "user", "content": "Where is batch 3872?"},
        {"role": "assistant", "content": "BATCH-2026-003872 is in progress with R. Iyer."}]


@pytest.mark.parametrize("text,intent", [
    ("Where is BATCH-2026-003872?", "status"), ("sla of batch 3872", "status"),
    ("what's pending with me", "status_list"), ("Show the MDM queue", "status_list"), ("my approvals", "status_list"),
    ("Remind the approver of BATCH-2026-003872", "remind"), ("What's missing in batch 3888?", "check"),
    ("which batches breached SLA?", "sla_list"), ("what is about to breach with me", "sla_list"),
    ("Who approves a bank details change above 50 lakh?", "sop"), ("What is the escalation rule for pending batches?", "sop"),
    ("how is the SLA counted?", "sop"), ("Should I approve a vendor without GST?", "sop"),
    ("How long does Finance take to approve the request?", "sop"), ("What is a GSTIN?", "sop"),
    ("hi", "smalltalk"), ("help", "help"),
])
def test_clear_messages_are_routed_by_rules(text, intent):
    r = shortcut(text, [])
    assert r and r.intent == intent and r.reason == "rules"


@pytest.mark.parametrize("text", [
    "anything i need to look at today?",                       # no SOP subject, no tracking words: read it
    "which of my requests are close to missing the deadline",  # "missing" (check) and "my requests" (list)
    "can I remind the approver twice a day?",                  # reminder words, but a rule question
    "Can I delegate my approvals while on leave?",             # "my", but a rule question
    "what is the canteen menu",                                # nothing recognised: not silently "sop"
])
def test_conflicting_or_unrecognised_messages_go_to_the_model(text):
    assert shortcut(text, []) is None


def test_follow_up_about_the_batch_just_discussed_stays_with_rules():
    r = shortcut("nudge him", PREV)
    assert r.intent == "remind" and r.cr_ids == ["BATCH-2026-003872"]


# ---------------------------------------------------------------- the model's form, checked
def test_form_previous_batch_comes_from_history_not_the_model():
    r = router._from_form({"intent": "status", "about_previous_batch": True}, "what about the bank details?", PREV)
    assert (r.intent, r.cr_ids) == ("status", ["BATCH-2026-003872"])


def test_form_id_in_the_message_wins():
    r = router._from_form({"intent": "check", "about_previous_batch": True}, "is batch 3888 complete", PREV)
    assert r.cr_ids == ["BATCH-2026-003888"]


def test_form_status_without_any_batch_searches_by_vendor():
    r = router._from_form({"intent": "status", "vendor": "Shree Ganesh Traders"}, "how is shree ganesh doing", [])
    assert (r.intent, r.vendor_query) == ("search", "Shree Ganesh Traders")


def test_form_values_outside_the_form_are_ignored():
    assert router._from_form({"intent": "approve_all"}, "x", []).intent == "sop"
    assert router._from_form({"intent": "status_list", "list": "everyone's"}, "x", []).mode is None
    assert router._from_form({"intent": "status_list", "list": "pending_with_me"}, "x", []).mode == "pending_with_me"
    assert router._from_form({"intent": "sla_list", "sla": "at_risk"}, "x", []).sla == "at_risk"


# ---------------------------------------------------------------- order: shortcut, cache, model, rules
@pytest.mark.asyncio
async def test_without_the_model_the_rules_route():
    r = await router.understand("anything i need to look at today?", [])
    assert r.reason == "rules" and r.intent == "sop"


@pytest.mark.asyncio
async def test_model_form_is_cached_and_never_sees_batch_ids(monkeypatch):
    from app.tracking import batch_intent as bi
    calls, store = [], {}

    async def model(text, history):
        calls.append(text)
        return {"intent": "check", "about_previous_batch": False}

    monkeypatch.setattr(router, "_ask_model", model)
    monkeypatch.setattr(bi, "_cache_get", store.get)
    monkeypatch.setattr(bi, "_cache_put", store.__setitem__)
    a = await router.understand("which of my requests are close to missing the deadline", [])
    b = await router.understand("Which of my requests are close to missing the deadline?", [])
    assert len(calls) == 1 and (a.reason, b.reason) == ("model", "cache") and b.intent == "check"
    assert all(k.startswith("route:") for k in store)


@pytest.mark.asyncio
async def test_the_previous_batch_is_part_of_the_cache_key():
    assert router._form_key("what about the bank details?", PREV) != router._form_key("what about the bank details?", [])


# ---------------------------------------------------------------- engine: small talk from the model
@pytest.mark.asyncio
async def test_model_small_talk_is_answered_as_small_talk(monkeypatch):
    from app.agent import engine
    from app.scope import Scope

    async def smalltalk(text, history):
        return Route("smalltalk", reason="model")

    monkeypatch.setattr(engine, "understand", smalltalk)
    evs = [e async for e in engine._run_turn(Scope("U104", "n@x", "N", "requester"), "thanks, that helps", [])]
    assert "You're welcome." in "".join(e[1] for e in evs if e[0] == "text")


# ---------------------------------------------------------------- another vendor named after a batch was discussed
PREV_V = [{"role": "user", "content": "Who will approve batch 3872 next?"},
          {"role": "assistant", "content": "BATCH-2026-003872 (Shree Ganesh Hydraulics Pvt Ltd) is with Rahul Iyer."}]


def test_form_naming_another_vendor_searches_instead_of_the_earlier_batch():
    r = router._from_form({"intent": "status", "about_previous_batch": True, "vendor": "Welspun"}, "how is welspun", PREV_V)
    assert (r.intent, r.cr_ids, r.vendor_query) == ("search", [], "Welspun")


def test_form_naming_the_earlier_batchs_vendor_stays_on_that_batch():
    r = router._from_form({"intent": "status", "about_previous_batch": True, "vendor": "Shree Ganesh Hydraulics"},
                          "how is shree ganesh hydraulics doing", PREV_V)
    assert (r.intent, r.cr_ids) == ("status", ["BATCH-2026-003872"])


def test_form_generic_vendor_word_is_not_a_vendor_name():
    r = router._from_form({"intent": "status", "about_previous_batch": True, "vendor": "the vendor"},
                          "what is the vendor's status", PREV_V)
    assert (r.intent, r.cr_ids) == ("status", ["BATCH-2026-003872"])
