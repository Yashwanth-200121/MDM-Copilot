"""Understanding questions about one batch (batch_intent + field catalog). No model, no services: the model's part is
tested by feeding its form in, and live by `python -m evals.run_batch_intent`."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.tracking import batch_intent as bi
from app.tracking import catalog

CAT = catalog.get()
MOCK_FIELDS = Path(__file__).resolve().parents[2] / "data" / "mock" / "cr_fields.json"
TEMPLATES = ["what is the {a} of batch 3872?", "{a} for BATCH-2026-003872", "show me the {a} of 3872",
             "can you tell me the {a} of batch id 3872", "3872 {a}?"]


# ---------------------------------------------------------------- the catalog stays in step with the data
def test_catalog_matches_the_fields_batches_carry():
    in_data = {r["field"] for r in json.loads(MOCK_FIELDS.read_text(encoding="utf-8"))}
    assert in_data == set(CAT.fields), "add new fields to app/tracking/field_catalog.yaml"


def test_catalog_groups_cover_every_field_in_display_order():
    assert CAT.group_order[0] == "General" and {f.group for f in CAT.fields.values()} == set(CAT.groups)


def test_card_group_order_comes_from_the_catalog():
    from app.tracking.batch_qa import GROUP_ORDER
    assert GROUP_ORDER == CAT.group_order


# ---------------------------------------------------------------- shortcut: every strong name, in every plain shape
def _strong(target_kind):
    for p in CAT.phrases:
        if p.strong and (len(p.targets) == 1) == (target_kind == "single"):
            yield " ".join(p.tokens), list(p.targets)


@pytest.mark.parametrize("phrase,targets", list(_strong("single")))
def test_every_strong_field_or_section_name_is_answered_without_the_model(phrase, targets):
    for t in TEMPLATES:
        u = bi.shortcut(t.format(a=phrase))
        assert u and u.aspect == "field" and u.targets == targets, (t.format(a=phrase), u)


@pytest.mark.parametrize("phrase,targets", list(_strong("topic")))
def test_topics_resolve_to_their_fields(phrase, targets):
    u = bi.shortcut(f"what are the {phrase} of batch 3872?")
    assert u and u.targets == targets


def test_gst_details_shows_gst_fields_not_the_whole_record():
    u = bi.shortcut("or batch 4092 what are the GST details?")
    assert u.aspect == "field" and u.targets == ["Tax Number 3 (GSTIN)", "GST category"] and u.label == "GST"


def test_every_group_name_with_details_is_its_section():
    for g in CAT.groups:
        u = bi.shortcut(f"{g} details of batch 3872")
        assert u and u.targets == [f"group:{g}"], g


@pytest.mark.parametrize("q", [
    "what is the state of batch 3872",            # weak: "state" is usually the status
    "account of 3872",                            # weak: bank or reconciliation account
    "extract the field of the Batch 4237?",       # names no field
    "who raised 3872?", "why was 3876 sent back?", "did the GSTIN change in 3872?",
    "details except bank for 3872", "GST details and who approved 3872",
])
def test_questions_that_need_reading_go_to_the_model(q):
    assert bi.shortcut(q) is None


@pytest.mark.parametrize("q,aspect", [
    ("batch 3872", "status"), ("3872?", "status"), ("status of 3872", "status"), ("sla of batch 3872", "status"),
    ("documents of 3872", "documents"), ("what documents are attached to 3872?", "documents"),
    ("all details of 3872", "details"), ("full record of BATCH-2026-003872", "details"),
    ("Aprrove Batch 2026-003872", "action"), ("can you approve 3872 after checking pan", "action"),
])
def test_plain_shapes_need_no_model(q, aspect):
    u = bi.shortcut(q)
    assert u and u.aspect == aspect and u.source == "shortcut"


# ---------------------------------------------------------------- the model's form is checked against the catalog
def test_model_form_keeps_only_catalog_names():
    u = bi._from_model({"aspect": "field", "fields": ["tax number 3 (gstin)", "Vendor shoe size"], "sections": ["bank"]})
    assert u.targets == ["Tax Number 3 (GSTIN)", "group:Bank"]


def test_model_naming_no_real_field_becomes_a_question_back():
    u = bi._from_model({"aspect": "field", "fields": ["Vendor shoe size"], "options": ["Bank key (IFSC)", "nonsense"]})
    assert u.aspect == "unclear" and u.targets == [] and u.options == ["Bank key (IFSC)"]


def test_model_form_with_unknown_aspect_is_unclear():
    assert bi._from_model({"aspect": "approve everything"}).aspect == "unclear"


def test_model_form_accepts_aliases():
    assert bi._from_model({"aspect": "field", "fields": ["IFSC"]}).targets == ["Bank key (IFSC)"]


# ---------------------------------------------------------------- order: shortcut, cache, model, rules
@pytest.mark.asyncio
async def test_model_answer_is_cached_by_question_shape(monkeypatch):
    calls, store = [], {}

    async def model(q):
        calls.append(q)
        return bi.Understanding("field", ["Payment terms"], "Payment terms", source="model")

    monkeypatch.setattr(bi, "_ask_model", model)
    monkeypatch.setattr(bi, "_cache_get", store.get)
    monkeypatch.setattr(bi, "_cache_put", store.__setitem__)
    a = await bi.understand("what is the payment due period for 3872")
    b = await bi.understand("What is the payment due period for BATCH-2026-004092?")
    assert calls == ["what is the payment due period for <batch>"], "the batch ID is never part of the model's input"
    assert (a.source, b.source) == ("model", "cache") and b.targets == ["Payment terms"]


@pytest.mark.asyncio
async def test_without_the_model_the_rules_answer():
    u = await bi.understand("what is the state of batch 3872")
    assert u.source == "rules" and u.aspect == "field" and u.targets == ["Region (state)"]


@pytest.mark.asyncio
async def test_shortcut_never_calls_the_model(monkeypatch):
    async def boom(q):
        raise AssertionError("model called")
    monkeypatch.setattr(bi, "_ask_model", boom)
    assert (await bi.understand("IFSC of 3872")).targets == ["Bank key (IFSC)"]


# ---------------------------------------------------------------- unclear -> ask, with buttons the shortcut answers
def test_clarify_buttons_are_understood_without_the_model():
    b = bi.clarify_block("BATCH-2026-004092", ["Tax Number 3 (GSTIN)", "group:Company code"])
    got = [bi.shortcut(o["message"]) for o in b["options"]]
    assert [(u.aspect, u.targets) for u in got] == [("field", ["Tax Number 3 (GSTIN)"]), ("field", ["group:Company code"]),
                                                     ("details", []), ("status", [])]


@pytest.mark.asyncio
async def test_unclear_question_asks_instead_of_showing_everything(monkeypatch):
    from app.agent import engine

    async def unclear(text):
        return bi.Understanding("unclear", options=["group:Tax", "group:Bank"], source="model")

    monkeypatch.setattr(engine.bi, "understand", unclear)
    evs = [e async for e in engine._batch(engine.Scope("U104", "n@x", "N", "requester"), "BATCH-2026-004092", "the thing?")]
    tools = [e for e in evs if e[0] == "tool"]
    assert len(tools) == 1 and tools[0][3]["ui"]["type"] == "choice"
    assert "get_batch_fields" not in [e[1] for e in evs if e[0] == "tool"]


# ---------------------------------------------------------------- a rejected per-call setting never sticks
@pytest.mark.asyncio
async def test_unsupported_per_call_effort_falls_back_for_that_call_only(monkeypatch):
    import httpx
    from openai import BadRequestError

    from app.llm import azure
    sent = []

    class Completions:
        async def create(self, **kw):
            sent.append(kw.get("reasoning_effort"))
            if kw.get("reasoning_effort") == "minimal":
                raise BadRequestError("Unsupported value: 'reasoning_effort' does not support 'minimal'",
                                      response=httpx.Response(400, request=httpx.Request("POST", "http://x")), body=None)
            return "ok"

    class Client:
        chat = type("C", (), {"completions": Completions()})()

    monkeypatch.setattr(azure, "_client", lambda: Client())
    monkeypatch.setattr(azure, "_no_reasoning", set())
    assert await azure._create("dep", 10, "minimal", messages=[]) == "ok"
    assert sent[0] == "minimal" and sent[1] != "minimal" and "dep" not in azure._no_reasoning


def test_model_listing_a_whole_section_field_by_field_becomes_the_section():
    tax = [f for f, x in CAT.fields.items() if x.group == "Tax"]
    assert bi._from_model({"aspect": "field", "fields": tax + ["Bank key (IFSC)"]}).targets == ["group:Tax", "Bank key (IFSC)"]


# ---------------------------------------------------------------- "change the bank account in 3872": how, not the values
@pytest.mark.parametrize("q,targets", [
    ("Change the bank account in batch 3872", ["Bank account number"]),
    ("can we change the bank details of batch 3872?", ["group:Bank"]),
    ("how do I correct the GSTIN of 3872", ["Tax Number 3 (GSTIN)"]),
    ("please update the IFSC in batch 3872", ["Bank key (IFSC)"]),
    ("i want to modify batch 3872", []),
])
def test_wanting_to_change_a_batch_is_an_edit_question(q, targets):
    u = bi.shortcut(q)
    assert u and u.aspect == "edit" and u.targets == targets
    assert bi.rules(q).aspect == "edit"


@pytest.mark.parametrize("q", ["update on batch 3872", "any updates on 3872?", "what does batch 3872 change",
                               "did the GSTIN change in 3872?", "bank account of 3872"])
def test_asking_about_changes_or_updates_is_not_an_edit(q):
    u = bi.shortcut(q) or bi.rules(q)
    assert u.aspect != "edit"


def test_model_edit_form_keeps_what_they_want_changed():
    u = bi._from_model({"aspect": "edit", "sections": ["Bank"], "options": ["City"]})
    assert u.aspect == "edit" and u.targets == ["group:Bank"] and u.options == []


def _edit_case(status, me, holder="U024", step_role="approver"):
    from app.agent import engine
    data = {"cr": {"cr_id": "BATCH-2026-003872", "status": status, "requester_id": "U100", "current_holder_id": holder,
                   "current_step_label": "Approver1 (Procurement Head)"},
            "steps": [{"state": "pending", "step_role": step_role}]}
    tl = {"requester": "Ananya Shah", "status_label": "In progress — with Approver1 (Procurement Head): Rahul Iyer"}
    return engine.edit_answer(engine.Scope(me, "x@x", "X", "requester"), data, tl, ["group:Bank"], "change bank details")


def test_edit_in_approval_explains_send_back_by_the_holder():
    a = _edit_case("in_approval", "U100")
    assert "can't be edited" in a and "Rahul Iyer" in a and "sends it back to you" in a and "you correct it" in a
    assert "withdraw it" in a and "restarts from step 1" in a and "cancelled cheque" in a


def test_edit_asked_by_the_holder_tells_them_to_send_it_back():
    a = _edit_case("in_approval", "U024")
    assert "It's with you" in a and "send it back to Ananya Shah" in a and "R07" in a


def test_edit_past_the_validator_only_mdm_can_withdraw():
    assert "only the MDM team can withdraw" in _edit_case("in_approval", "U100", holder="U200", step_role="validator")


@pytest.mark.parametrize("status,phrase", [("draft", "View Drafts"), ("sent_back", "resubmit it within 15 calendar days"),
                                           ("closed", "raise a new bank details change batch"),
                                           ("rejected", "can't be reopened")])
def test_edit_answer_follows_the_batch_state(status, phrase):
    assert phrase in _edit_case(status, "U100")


@pytest.mark.parametrize("q", ["Who will approve batch 3872 next?", "when will finance approve 3872",
                               "which step will reject 3872 if the GSTIN is wrong"])
def test_asking_about_approval_is_not_a_request_to_approve(q):
    assert bi.shortcut(q) is None and bi.rules(q).aspect != "action"
