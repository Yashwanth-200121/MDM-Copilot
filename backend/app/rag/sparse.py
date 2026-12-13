"""BM25 sparse vectors for Qdrant keyword search (ARCHITECTURE.md §6.2).

Documents get BM25 term-frequency weights (k1, b, average length over the corpus); Qdrant applies IDF itself
(`modifier=IDF` on the sparse vector), so query vectors are just 1.0 per distinct term. Tokens are lower-cased,
stop words dropped and Snowball-stemmed; identifiers such as "4-1", "§5.3", "GSTIN" survive as tokens ("₹50 lakh" -> "50", "lakh").
Built locally (no model download) so ingestion and search behave the same on every machine.
"""
from __future__ import annotations

import re
import zlib
from collections import Counter

import snowballstemmer

K1 = 1.2
B = 0.75
_stem = snowballstemmer.stemmer("english").stemWord
TOKEN_RE = re.compile(r"[a-z0-9§]+(?:[-./][a-z0-9]+)*")
STOP = set("""a an and are as at be been but by can could did do does for from had has have how i if in into is it its
may might must no not of on or our shall should so such than that the their then there these they this those to under
up was we were what when where which who whom why will with would you your""".split())


def tokenize(text: str) -> list[str]:
    out = []
    for t in TOKEN_RE.findall((text or "").lower()):
        if t in STOP:
            continue
        out.append(t if any(ch.isdigit() for ch in t) or len(t) <= 3 else _stem(t))
        # also index the parts of compound tokens ("4-1" -> "4", "1" is noise; keep alpha parts only)
        if "-" in t or "/" in t:
            for p in re.split(r"[-/]", t):
                if p.isalpha() and p not in STOP and len(p) > 2:
                    out.append(_stem(p))
    return out


def term_index(term: str) -> int:
    return zlib.crc32(term.encode("utf-8"))


def doc_vector(text: str, avgdl: float) -> tuple[list[int], list[float]]:
    toks = tokenize(text)
    dl = len(toks) or 1
    tf = Counter(toks)
    idx, val = [], []
    for term, n in tf.items():
        idx.append(term_index(term))
        val.append(n * (K1 + 1) / (n + K1 * (1 - B + B * dl / avgdl)))
    return _dedupe(idx, val)


def query_vector(text: str, extra: str = "", extra_weight: float = 0.4) -> tuple[list[int], list[float]]:
    """1.0 per distinct term of the user's text; expansion terms (synonyms) count less so they cannot outvote it."""
    w: dict[str, float] = {t: 1.0 for t in tokenize(text)}
    for t in tokenize(extra):
        w.setdefault(t, extra_weight)
    return _dedupe([term_index(t) for t in w], list(w.values()))


def _dedupe(idx, val):
    d: dict[int, float] = {}
    for i, v in zip(idx, val):  # crc32 collisions are rare; keep the larger weight
        d[i] = max(v, d.get(i, 0.0))
    return list(d), list(d.values())


def avg_len(texts: list[str]) -> float:
    return sum(len(tokenize(t)) for t in texts) / max(1, len(texts))
