"""Per-turn token and cost accounting. A turn opens a `Turn` in a context variable; every chat and embedding call made
while answering (also from worker threads started with asyncio.to_thread, which copy the context) adds to it.
Prices are USD per 1M tokens from settings (CHAT_PRICE_*, EMBED_PRICE_PER_1M) and shown in INR (USD_INR)."""
from __future__ import annotations

import threading
from contextvars import ContextVar
from dataclasses import dataclass, field

from app.config import get_settings


@dataclass
class Turn:
    chat_model: str = ""
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    embed_tokens: int = 0
    model_calls: int = 0
    cost_usd: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def public(self) -> dict:
        d = {k: getattr(self, k) for k in ("chat_model", "prompt_tokens", "cached_tokens", "completion_tokens",
                                            "embed_tokens", "model_calls")}
        d["cost_usd"] = round(self.cost_usd, 8)
        d["cost_inr"] = round(self.cost_usd * get_settings().usd_inr, 4)
        d["total_tokens"] = self.prompt_tokens + self.completion_tokens + self.embed_tokens
        return d


_turn: ContextVar[Turn | None] = ContextVar("mdm_turn", default=None)


def begin() -> Turn:
    t = Turn()
    _turn.set(t)
    return t


def chat_cost_usd(prompt: int, cached: int, completion: int) -> float:
    s = get_settings()
    return (max(prompt - cached, 0) * s.chat_price_input_per_1m + cached * s.chat_price_cached_per_1m
            + completion * s.chat_price_output_per_1m) / 1e6


def record_chat(model: str, usage) -> None:
    """`usage` is the OpenAI `CompletionUsage` (or None when the provider sent none)."""
    t = _turn.get()
    if t is None or usage is None:
        return
    prompt = int(getattr(usage, "prompt_tokens", 0) or 0)
    completion = int(getattr(usage, "completion_tokens", 0) or 0)
    cached = int(getattr(getattr(usage, "prompt_tokens_details", None), "cached_tokens", 0) or 0)
    with t._lock:
        t.chat_model = model
        t.prompt_tokens += prompt
        t.cached_tokens += cached
        t.completion_tokens += completion
        t.model_calls += 1
        t.cost_usd += chat_cost_usd(prompt, cached, completion)


def record_embedding(tokens: int, usd: float) -> None:
    t = _turn.get()
    if t is None or not tokens:
        return
    with t._lock:
        t.embed_tokens += int(tokens)
        t.cost_usd += usd
