"""Unit tests never call the chat model or write to the shared query cache. A test that wants the model's form
monkeypatches `batch_intent._ask_model` itself; the live check is `python -m evals.run_batch_intent`."""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_model_no_shared_cache(monkeypatch):
    from app.tracking import batch_intent as bi

    async def no_model(question):
        return None

    async def no_router_model(text, history):
        return None

    from app.agent import router
    monkeypatch.setattr(bi, "_ask_model", no_model)
    monkeypatch.setattr(router, "_ask_model", no_router_model)
    monkeypatch.setattr(bi, "_cache_get", lambda key: None)
    monkeypatch.setattr(bi, "_cache_put", lambda key, value: None)
    bi._mem.clear()
