"""Embeddings (Azure OpenAI, or OpenAI directly) with a Postgres cache keyed by content hash (ARCHITECTURE.md §6.1 step 5).
Vectors are stored in Qdrant. Spend is capped per process by EMBED_BUDGET_USD: a batch that could cross the cap is
not sent and BudgetExceeded is raised."""
from __future__ import annotations

import hashlib
import time
from functools import lru_cache

from openai import Timeout
import numpy as np

from app.config import get_settings
from app.llm import usage

BATCH = 64
# USD per 1M input tokens (list prices; unknown models are priced as the most expensive one).
PRICE_PER_M = {"text-embedding-3-large": 0.13, "text-embedding-3-small": 0.02, "text-embedding-ada-002": 0.10}


class BudgetExceeded(RuntimeError):
    pass


SPEND = {"tokens": 0, "usd": 0.0}


def _price(model: str) -> float:
    return PRICE_PER_M.get(model, max(PRICE_PER_M.values()))


# An embedding normally takes ~0.3 s. If it is slow, search falls back to keywords instead of waiting
# (the SDK default is a 600 s timeout with 2 retries).
_TIMEOUT = Timeout(5.0, connect=3.0)


@lru_cache(maxsize=1)
def _client():
    """One client per process: reusing its connection saves ~1 s of TLS setup per question."""
    s = get_settings()
    if s.embed_provider == "azure":
        from openai import AzureOpenAI
        return AzureOpenAI(azure_endpoint=s.azure_openai_endpoint, api_key=s.azure_openai_api_key.get_secret_value(),
                           api_version=s.azure_openai_api_version, max_retries=1, timeout=_TIMEOUT)
    from openai import OpenAI
    return OpenAI(api_key=s.openai_api_key.get_secret_value(), max_retries=1, timeout=_TIMEOUT)


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def embed_texts(texts: list[str], conn=None) -> list[np.ndarray]:
    """Embed texts, reading/writing embedding_cache when a connection is given."""
    s = get_settings()
    model, dims = s.embed_model, s.embed_dimensions
    hashes = [text_hash(t) for t in texts]
    found: dict[str, np.ndarray] = {}
    if conn is not None and hashes:
        rows = conn.execute("SELECT content_hash, embedding FROM embedding_cache WHERE model=%s AND dims=%s "
                            "AND content_hash = ANY(%s)", (model, dims, list(set(hashes)))).fetchall()
        found = {h: np.asarray(e, dtype=np.float32) for h, e in rows}
    todo = [(h, t) for h, t in dict(zip(hashes, texts)).items() if h not in found]
    if todo:
        client = _client()
        for i in range(0, len(todo), BATCH):
            part = todo[i:i + BATCH]
            # conservative pre-check: ~3 characters per token
            worst = SPEND["usd"] + sum(len(t) for _, t in part) / 3 * _price(model) / 1e6
            if worst > s.embed_budget_usd:
                raise BudgetExceeded(f"next batch could take spend to ${worst:.4f}, over the ${s.embed_budget_usd:.2f} cap "
                                     f"(spent so far ${SPEND['usd']:.4f}, {SPEND['tokens']} tokens)")
            for attempt in range(5):
                try:
                    resp = client.embeddings.create(model=model, input=[t for _, t in part], dimensions=dims)
                    break
                except Exception as e:  # rate limit / transient
                    if attempt == 4:
                        raise
                    time.sleep(2 ** attempt)
                    last = e  # noqa: F841
            used = getattr(getattr(resp, "usage", None), "total_tokens", None) or int(sum(len(t) for _, t in part) / 3)
            SPEND["tokens"] += used
            SPEND["usd"] += used * _price(model) / 1e6
            usage.record_embedding(used, used * _price(model) / 1e6)
            for (h, _), d in zip(part, resp.data):
                v = np.asarray(d.embedding, dtype=np.float32)
                found[h] = v
                if conn is not None:
                    conn.execute("INSERT INTO embedding_cache (content_hash, model, dims, embedding) VALUES (%s,%s,%s,%s) "
                                 "ON CONFLICT DO NOTHING", (h, model, dims, v.tolist()))
    return [found[h] for h in hashes]


def warm() -> None:
    """Open the provider connection at startup (embeds one word: a negligible cost)."""
    s = get_settings()
    if s.embeddings_configured:
        _client().embeddings.create(model=s.embed_model, input=["warm"], dimensions=s.embed_dimensions)
