"""bge-reranker-v2-m3 cross-encoder (ARCHITECTURE.md §6.2 step 4). Loaded once and warmed at startup; GPU fp16 when
available, CPU otherwise. If torch/the model is unavailable or the call exceeds RERANK_TIMEOUT_MS, the caller keeps
the fused order (logged) — reranking improves ranking but is never a single point of failure."""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FTimeout

from app.config import get_settings

log = logging.getLogger(__name__)
_lock = threading.Lock()
_model = None
_status = "not_loaded"
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rerank")


def status() -> str:
    return _status


def load() -> bool:
    global _model, _status
    with _lock:
        if _model is not None:
            return True
        if _status.startswith("unavailable"):
            return False
        s = get_settings()
        try:
            import os
            if not s.reranker_allow_download and not os.path.isdir(s.reranker_model):
                os.environ.setdefault("HF_HUB_OFFLINE", "1")      # use the local HF cache only; no network in the app
            import torch
            from transformers import AutoModelForSequenceClassification, AutoTokenizer
            dev = s.reranker_device
            if dev == "auto":
                dev = "cuda" if torch.cuda.is_available() else "cpu"
            tok = AutoTokenizer.from_pretrained(s.reranker_model)
            mdl = AutoModelForSequenceClassification.from_pretrained(
                s.reranker_model, torch_dtype=torch.float16 if dev == "cuda" else torch.float32).to(dev).eval()
            _model = (tok, mdl, dev, torch)
            _status = f"ready ({dev})"
            _score([("warm up", "warm up")])
            return True
        except Exception as e:  # missing torch / model download blocked / no disk
            _status = f"unavailable: {type(e).__name__}: {e}"[:300]
            log.warning("reranker %s", _status)
            return False


def _score(pairs: list[tuple[str, str]]) -> list[float]:
    tok, mdl, dev, torch = _model
    with torch.inference_mode():
        enc = tok([p[0] for p in pairs], [p[1] for p in pairs], padding=True, truncation=True, max_length=512,
                  return_tensors="pt").to(dev)
        logits = mdl(**enc).logits.view(-1).float()
        return torch.sigmoid(logits).cpu().tolist()


def rerank(query: str, passages: list[str]) -> tuple[list[float] | None, float]:
    """Relevance in [0, 1] per passage, or None when unavailable / timed out. Returns (scores, elapsed_ms)."""
    t0 = time.perf_counter()
    if not passages or _model is None:      # loaded only by the startup warm-up, never inside a request
        return None, 0.0
    fut = _pool.submit(_score, [(query, p) for p in passages])
    try:
        out = fut.result(timeout=get_settings().rerank_timeout_ms / 1000)
    except FTimeout:
        log.warning("rerank timed out after %d ms; keeping fused order", get_settings().rerank_timeout_ms)
        out = None
    return out, (time.perf_counter() - t0) * 1000
