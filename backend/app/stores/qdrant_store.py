"""Qdrant: storage + hybrid search for SOP chunks (ARCHITECTURE.md §4.1, §6.2).

Collection `sop_chunks`, one point per chunk (id = uuid5(chunk_id)):
  vectors  "dense" 1024-d cosine (Azure text-embedding-3-large; filled when Azure is configured)
           "bm25"  sparse, IDF applied by Qdrant
  payload  chunk fields + document/section/table labels used for filters, citations and the source drawer
Hybrid query = prefetch(dense) + prefetch(bm25) fused with RRF inside Qdrant; dense is skipped when no query vector.
"""
from __future__ import annotations

import uuid
from functools import lru_cache

from qdrant_client import QdrantClient, models

from app.config import get_settings

COLLECTION = "sop_chunks"
NS = uuid.UUID("6f1c3c1e-3d0e-4d5a-9a52-6d2c8f1b7a10")
KEYWORD_FIELDS = ["doc_id", "doc_key", "status", "kind", "audience", "section_id", "table_id", "embedded"]


def point_id(chunk_id: str) -> str:
    return str(uuid.uuid5(NS, chunk_id))


@lru_cache
def client() -> QdrantClient:
    s = get_settings()
    return QdrantClient(url=s.qdrant_url, api_key=s.qdrant_api_key.get_secret_value() or None, timeout=30,
                        check_compatibility=False)


def ensure_collection(dims: int) -> None:
    c = client()
    if not c.collection_exists(COLLECTION):
        c.create_collection(
            COLLECTION,
            vectors_config={"dense": models.VectorParams(size=dims, distance=models.Distance.COSINE,
                                                         hnsw_config=models.HnswConfigDiff(m=16, ef_construct=128))},
            sparse_vectors_config={"bm25": models.SparseVectorParams(modifier=models.Modifier.IDF)},
        )
    for f in KEYWORD_FIELDS:
        schema = models.PayloadSchemaType.BOOL if f == "embedded" else models.PayloadSchemaType.KEYWORD
        c.create_payload_index(COLLECTION, f, schema, wait=True)


def delete_doc(doc_key: str) -> None:
    client().delete(COLLECTION, points_selector=models.FilterSelector(filter=_match("doc_key", doc_key)), wait=True)


def upsert(points: list[dict]) -> None:
    """points: {chunk_id, payload, sparse: (idx, val), dense: list[float] | None}"""
    batch = []
    for p in points:
        vec = {"bm25": models.SparseVector(indices=p["sparse"][0], values=p["sparse"][1])}
        if p.get("dense") is not None:
            vec["dense"] = list(map(float, p["dense"]))
        batch.append(models.PointStruct(id=point_id(p["chunk_id"]), vector=vec,
                                        payload={**p["payload"], "embedded": p.get("dense") is not None}))
    for i in range(0, len(batch), 128):
        client().upsert(COLLECTION, points=batch[i:i + 128], wait=True)


def replace_doc(doc_key: str, points: list[dict]) -> int:
    """Swap one document version's chunks without a moment where it has none: write the new points first (same chunk
    id = same point), then delete the old points this version no longer has. Returns how many old points went."""
    upsert(points)
    keep = {point_id(p["chunk_id"]) for p in points}
    old = [p.id for p in _scroll(_match("doc_key", doc_key), payload=False)]
    gone = [i for i in old if str(i) not in keep]
    for i in range(0, len(gone), 512):
        client().delete(COLLECTION, points_selector=models.PointIdsList(points=gone[i:i + 512]), wait=True)
    return len(gone)


def _scroll(flt: models.Filter | None = None, payload=True):
    offset = None
    while True:
        pts, offset = client().scroll(COLLECTION, scroll_filter=flt, limit=512, offset=offset, with_payload=payload,
                                      with_vectors=False)
        yield from pts
        if offset is None:
            return


def all_texts() -> list[tuple[str, str]]:
    """(chunk_id, text that was indexed) for every point: context prefix + content, as at ingest."""
    if not client().collection_exists(COLLECTION):
        return []
    return [(p.payload["chunk_id"], f"{p.payload.get('context_prefix', '')}\n\n{p.payload.get('content', '')}")
            for p in _scroll(payload=["chunk_id", "context_prefix", "content"])]


def texts_by_doc() -> dict[str, str]:
    """All passage text per doc_id (vocabulary of SOPs that have no answer-key YAML)."""
    out: dict[str, list[str]] = {}
    if not client().collection_exists(COLLECTION):
        return {}
    for p in _scroll(payload=["doc_id", "content"]):
        out.setdefault(p.payload.get("doc_id") or "", []).append(p.payload.get("content") or "")
    return {k: "\n".join(v) for k, v in out.items() if k}


def set_sparse(vectors: dict[str, tuple[list[int], list[float]]]) -> None:
    items = list(vectors.items())
    for i in range(0, len(items), 256):
        client().update_vectors(COLLECTION, points=[
            models.PointVectors(id=point_id(cid), vector={"bm25": models.SparseVector(indices=v[0], values=v[1])})
            for cid, v in items[i:i + 256]], wait=True)


def set_doc_payload(doc_key: str, payload: dict) -> None:
    client().set_payload(COLLECTION, payload=payload, points=_match("doc_key", doc_key), wait=True)


def unembedded(limit: int = 10_000) -> list[dict]:
    pts, _ = client().scroll(COLLECTION, scroll_filter=_match("embedded", False), limit=limit, with_payload=True)
    return [p.payload for p in pts]


def set_dense(vectors: dict[str, list[float]]) -> None:
    c = client()
    items = list(vectors.items())
    for i in range(0, len(items), 128):
        part = items[i:i + 128]
        c.update_vectors(COLLECTION, points=[models.PointVectors(id=point_id(cid), vector={"dense": list(map(float, v))})
                                             for cid, v in part], wait=True)
        c.set_payload(COLLECTION, payload={"embedded": True}, points=[point_id(cid) for cid, _ in part], wait=True)


def counts() -> dict:
    c = client()
    if not c.collection_exists(COLLECTION):
        return {"chunks": 0, "embedded": 0}
    return {"chunks": c.count(COLLECTION, exact=True).count,
            "embedded": c.count(COLLECTION, count_filter=_match("embedded", True), exact=True).count}


def _match(field, value) -> models.Filter:
    return models.Filter(must=[models.FieldCondition(key=field, match=models.MatchValue(value=value))])


def build_filter(*, statuses=("effective",), audiences=None, doc_ids=None, kinds=None) -> models.Filter:
    must = []
    if statuses:
        must.append(models.FieldCondition(key="status", match=models.MatchAny(any=list(statuses))))
    if audiences:
        must.append(models.FieldCondition(key="audience", match=models.MatchAny(any=list(audiences))))
    if doc_ids:
        must.append(models.FieldCondition(key="doc_id", match=models.MatchAny(any=list(doc_ids))))
    if kinds:
        must.append(models.FieldCondition(key="kind", match=models.MatchAny(any=list(kinds))))
    return models.Filter(must=must)


def hybrid_search(sparse: tuple[list[int], list[float]], dense: list[float] | None, flt: models.Filter,
                  limit: int = 30, prefetch: int = 40) -> list[dict]:
    """Returns payloads with `_score` (RRF when both legs run, else the single leg's score) and `_legs`."""
    c = client()
    sv = models.SparseVector(indices=sparse[0], values=sparse[1])
    if dense is None:
        if not sparse[0]:
            return []
        res = c.query_points(COLLECTION, query=sv, using="bm25", query_filter=flt, limit=limit, with_payload=True)
        return [{**p.payload, "_score": p.score, "_legs": ["bm25"]} for p in res.points]
    pre = [models.Prefetch(query=list(map(float, dense)), using="dense", filter=flt, limit=prefetch,
                           params=models.SearchParams(hnsw_ef=64))]
    if sparse[0]:
        pre.append(models.Prefetch(query=sv, using="bm25", filter=flt, limit=prefetch))
    res = c.query_points(COLLECTION, prefetch=pre, query=models.FusionQuery(fusion=models.Fusion.RRF),
                         limit=limit, with_payload=True)
    return [{**p.payload, "_score": p.score, "_legs": ["dense", "bm25"] if sparse[0] else ["dense"]} for p in res.points]


def get_chunks(chunk_ids: list[str]) -> list[dict]:
    if not chunk_ids:
        return []
    pts = client().retrieve(COLLECTION, ids=[point_id(c) for c in chunk_ids], with_payload=True)
    by = {p.payload["chunk_id"]: p.payload for p in pts}
    return [by[c] for c in chunk_ids if c in by]


def doc_keys() -> set[str]:
    """Every document version (doc_key) that has chunks in the collection."""
    keys, offset = set(), None
    while True:
        pts, offset = client().scroll(COLLECTION, limit=1000, offset=offset, with_payload=["doc_key"], with_vectors=False)
        keys.update(p.payload.get("doc_key") for p in pts)
        if offset is None:
            return keys - {None}


def chunks_where(**eq) -> list[dict]:
    flt = models.Filter(must=[models.FieldCondition(key=k, match=models.MatchValue(value=v)) for k, v in eq.items()])
    pts, _ = client().scroll(COLLECTION, scroll_filter=flt, limit=500, with_payload=True)
    return [p.payload for p in pts]
