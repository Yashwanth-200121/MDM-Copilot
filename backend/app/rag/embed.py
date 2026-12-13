"""Azure OpenAI embeddings (vectors are stored in Qdrant) with a Postgres cache keyed by content hash (ARCHITECTURE.md §6.1 step 5)."""
from __future__ import annotations

import hashlib
import time

import numpy as np

from app.config import get_settings

BATCH = 64


def _client():
    from openai import AzureOpenAI
    s = get_settings()
    return AzureOpenAI(azure_endpoint=s.azure_openai_endpoint, api_key=s.azure_openai_api_key.get_secret_value(),
                       api_version=s.azure_openai_api_version)


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def embed_texts(texts: list[str], conn=None) -> list[np.ndarray]:
    """Embed texts, reading/writing embedding_cache when a connection is given."""
    s = get_settings()
    model, dims = s.azure_deployment_embed, s.embed_dimensions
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
            for attempt in range(5):
                try:
                    resp = client.embeddings.create(model=model, input=[t for _, t in part], dimensions=dims)
                    break
                except Exception as e:  # rate limit / transient
                    if attempt == 4:
                        raise
                    time.sleep(2 ** attempt)
                    last = e  # noqa: F841
            for (h, _), d in zip(part, resp.data):
                v = np.asarray(d.embedding, dtype=np.float32)
                found[h] = v
                if conn is not None:
                    conn.execute("INSERT INTO embedding_cache (content_hash, model, dims, embedding) VALUES (%s,%s,%s,%s) "
                                 "ON CONFLICT DO NOTHING", (h, model, dims, v.tolist()))
    return [found[h] for h in hashes]
