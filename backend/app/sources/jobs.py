"""The SOP library's registry (source_document) and work queue (ingest_job), both in Postgres.

A job is claimed with FOR UPDATE SKIP LOCKED, so any number of workers can share the queue without taking the same
job twice. A worker that dies mid-job stops sending heartbeats; its job is put back in the queue (up to 3 attempts).
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.db.pg import connect
from app.sources import connectors as conns

MAX_ATTEMPTS = 3
STALE_S = 600


def _iso(v):
    return v.isoformat() if isinstance(v, datetime) else v


def _rows(cur) -> list[dict]:
    return [{k: _iso(v) for k, v in r.items()} for r in cur.fetchall()]


def ensure_connectors() -> list[dict]:
    """Register every configured connector (built-in + SOURCE_CONNECTORS). Config is stored without secrets."""
    out = []
    with connect() as conn:
        for c in conns.configured():
            safe = {k: v for k, v in c.config.items() if not k.endswith("_secret") and k != "password"}
            conn.execute("""INSERT INTO source_connector (id, kind, name, config) VALUES (%s, %s, %s, %s)
                            ON CONFLICT (id) DO UPDATE SET kind=EXCLUDED.kind, name=EXCLUDED.name, config=EXCLUDED.config""",
                         (c.id, c.kind, c.name, Jsonb(safe)))
            out.append(c.id)
    return out


# ------------------------------------------------------------------------------------------------------- registry
def add_upload(file_name: str, data: bytes, overrides: dict, user: str) -> dict:
    sha = hashlib.sha256(data).hexdigest()
    with connect() as conn:       # every upload is its own row: the same file may be added as another version
        conn.row_factory = dict_row
        row = conn.execute("""INSERT INTO source_document (connector_id, external_id, file_name, content_sha256, size_bytes,
                                                           content, overrides, state, added_by)
                              VALUES ('upload', %s, %s, %s, %s, %s, %s, 'queued', %s)
                              RETURNING id""",
                           (f"{sha[:16]}-{uuid.uuid4().hex[:12]}", file_name, sha, len(data), data, Jsonb(overrides),
                            user)).fetchone()
    job = enqueue("ingest", source_document_id=row["id"], user=user)
    return {"document_id": row["id"], "job_id": job}


def adopt_index_only(doc_key: str, user: str) -> int:
    """A document version in the index that no source registered (loaded by the ingest CLI): give it a registry row
    under 'upload' so it can be removed or tracked like the others."""
    from app.stores.neo4j_store import documents as index_docs
    d = next((x for x in index_docs() if x["doc_key"] == doc_key), None)
    if d is None:
        raise KeyError(doc_key)
    with connect() as conn:
        return conn.execute("""INSERT INTO source_document (connector_id, external_id, file_name, content_sha256, doc_key,
                                 doc_id, version, title, status, audience, verified, state, added_by)
                               VALUES ('upload', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'live', %s)
                               ON CONFLICT (connector_id, external_id) DO UPDATE SET state='live', updated_at=now()
                               RETURNING id""",
                            (f"index:{doc_key}", d["file_name"] or doc_key, d.get("file_sha256") or "", doc_key,
                             d["doc_id"], str(d["version"]), d["title"], d["status"], d.get("audience") or "all",
                             d["verified"], user)).fetchone()[0]


def register(connector_id: str, item: conns.Item, user: str | None) -> tuple[int, bool]:
    """Upsert a connector item; True when it is new or its fingerprint changed (needs indexing)."""
    with connect() as conn:
        conn.row_factory = dict_row
        old = conn.execute("SELECT id, content_sha256, state FROM source_document WHERE connector_id=%s AND external_id=%s",
                           (connector_id, item.external_id)).fetchone()
        if old and old["content_sha256"] == item.fingerprint and old["state"] != "removed":
            return old["id"], False         # unchanged (a failed one is retried from the page, not on every sync)
        row = conn.execute("""INSERT INTO source_document (connector_id, external_id, file_name, content_sha256, size_bytes,
                                                           overrides, state, added_by)
                              VALUES (%s, %s, %s, %s, %s, %s, 'queued', %s)
                              ON CONFLICT (connector_id, external_id) DO UPDATE SET file_name=EXCLUDED.file_name,
                                content_sha256=EXCLUDED.content_sha256, size_bytes=EXCLUDED.size_bytes,
                                overrides=source_document.overrides || EXCLUDED.overrides, state='queued', error=NULL,
                                updated_at=now()
                              RETURNING id""",
                           (connector_id, item.external_id, item.file_name, item.fingerprint, item.size,
                            Jsonb({k: v for k, v in item.meta.items() if k in OVERRIDE_KEYS and v}), user)).fetchone()
    return row["id"], True


OVERRIDE_KEYS = ("doc_id", "version", "title", "effective_date", "status", "audience")


def get_document(doc_id: int, with_content: bool = False) -> dict | None:
    cols = "*" if with_content else "id, connector_id, external_id, file_name, content_sha256, size_bytes, overrides, " \
                                    "doc_key, doc_id, version, title, status, audience, verified, state, warnings, error, " \
                                    "added_by, created_at, updated_at"
    with connect() as conn:
        conn.row_factory = dict_row
        r = conn.execute(f"SELECT {cols} FROM source_document WHERE id=%s", (doc_id,)).fetchone()
    return dict(r) if r else None


def update_document(row_id: int, /, **fields) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k}=%s" for k in fields)
    vals = [Jsonb(v) if isinstance(v, (dict, list)) else v for v in fields.values()]
    with connect() as conn:
        conn.execute(f"UPDATE source_document SET {cols}, updated_at=now() WHERE id=%s", (*vals, row_id))


def documents() -> list[dict]:
    with connect() as conn:
        conn.row_factory = dict_row
        cur = conn.execute("""SELECT d.id, d.connector_id, c.name AS connector_name, c.kind AS connector_kind, d.external_id,
                                     d.file_name, d.size_bytes, d.doc_key, d.doc_id, d.version, d.title, d.status,
                                     d.audience, d.verified, d.state, d.warnings, d.error, d.added_by, d.created_at,
                                     d.updated_at, d.overrides
                              FROM source_document d JOIN source_connector c ON c.id = d.connector_id
                              WHERE d.state <> 'removed' ORDER BY d.updated_at DESC""")
        return _rows(cur)


def retire_same_source(doc_key: str, keep_id: int, connector_id: str) -> int:
    """An earlier file from the same source for the same document version was replaced by this one."""
    with connect() as conn:
        return conn.execute("""UPDATE source_document SET state='removed', updated_at=now(),
                                      warnings = warnings || '["Replaced by a newer file for the same version."]'::jsonb
                               WHERE doc_key=%s AND connector_id=%s AND id<>%s AND state IN ('live','failed')""",
                            (doc_key, connector_id, keep_id)).rowcount


def live_rows_for(doc_key: str, exclude_id: int) -> list[dict]:
    with connect() as conn:
        conn.row_factory = dict_row
        return list(conn.execute("SELECT id, connector_id FROM source_document WHERE doc_key=%s AND id<>%s AND state='live'",
                                 (doc_key, exclude_id)).fetchall())


# ---------------------------------------------------------------------------------------------------------- queue
def enqueue(kind: str, source_document_id: int | None = None, connector_id: str | None = None,
            user: str | None = None) -> int:
    with connect() as conn:
        dup = conn.execute("""SELECT id FROM ingest_job WHERE state='queued' AND kind=%s
                              AND source_document_id IS NOT DISTINCT FROM %s AND connector_id IS NOT DISTINCT FROM %s""",
                           (kind, source_document_id, connector_id)).fetchone()
        if dup:
            return dup[0]
        return conn.execute("""INSERT INTO ingest_job (kind, source_document_id, connector_id, requested_by)
                               VALUES (%s, %s, %s, %s) RETURNING id""",
                            (kind, source_document_id, connector_id, user)).fetchone()[0]


def claim() -> dict | None:
    with connect() as conn:
        conn.row_factory = dict_row
        r = conn.execute("""UPDATE ingest_job SET state='running', step='starting', attempts=attempts+1,
                                   started_at=now(), heartbeat_at=now()
                            WHERE id = (SELECT id FROM ingest_job WHERE state='queued' ORDER BY id
                                        FOR UPDATE SKIP LOCKED LIMIT 1)
                            RETURNING *""").fetchone()
    return dict(r) if r else None


def get_job(job_id: int) -> dict | None:
    with connect() as conn:
        conn.row_factory = dict_row
        r = conn.execute("SELECT * FROM ingest_job WHERE id=%s", (job_id,)).fetchone()
    return dict(r) if r else None


def step(job_id: int, name: str) -> None:
    with connect() as conn:
        conn.execute("UPDATE ingest_job SET step=%s, heartbeat_at=now() WHERE id=%s", (name, job_id))


def heartbeat(job_id: int) -> None:
    with connect() as conn:
        conn.execute("UPDATE ingest_job SET heartbeat_at=now() WHERE id=%s AND state='running'", (job_id,))


def done(job_id: int, result: dict) -> None:
    with connect() as conn:
        conn.execute("UPDATE ingest_job SET state='done', step='done', result=%s, finished_at=now() WHERE id=%s",
                     (Jsonb(json.loads(json.dumps(result, default=str))), job_id))


def failed(job_id: int, error: str) -> None:
    with connect() as conn:
        conn.execute("UPDATE ingest_job SET state='failed', error=%s, finished_at=now() WHERE id=%s",
                     (error[:2000], job_id))


def requeue_stale() -> int:
    """Jobs whose worker stopped sending heartbeats: back in the queue, or failed after MAX_ATTEMPTS."""
    with connect() as conn:
        n = conn.execute(f"""UPDATE ingest_job SET state = CASE WHEN attempts >= {MAX_ATTEMPTS} THEN 'failed' ELSE 'queued' END,
                                    error = CASE WHEN attempts >= {MAX_ATTEMPTS} THEN 'The worker stopped while working on this job.' END
                             WHERE state='running' AND heartbeat_at < now() - interval '{STALE_S} seconds'""").rowcount
    return n


def jobs(limit: int = 30) -> list[dict]:
    with connect() as conn:
        conn.row_factory = dict_row
        cur = conn.execute("""SELECT j.id, j.kind, j.state, j.step, j.result, j.error, j.attempts, j.requested_by,
                                     j.created_at, j.started_at, j.finished_at, j.connector_id,
                                     j.source_document_id, d.file_name, d.doc_key
                              FROM ingest_job j LEFT JOIN source_document d ON d.id = j.source_document_id
                              ORDER BY j.id DESC LIMIT %s""", (limit,))
        return _rows(cur)


def connector_rows() -> dict[str, dict]:
    with connect() as conn:
        conn.row_factory = dict_row
        cur = conn.execute("""SELECT c.id, c.last_sync_at, c.last_sync_result, c.last_error,
                                     count(d.id) FILTER (WHERE d.state='live') AS live,
                                     count(d.id) FILTER (WHERE d.state='failed') AS failed
                              FROM source_connector c LEFT JOIN source_document d ON d.connector_id = c.id
                              GROUP BY c.id""")
        return {r["id"]: r for r in _rows(cur)}


def synced(connector_id: str, result: dict | None, error: str | None) -> None:
    with connect() as conn:
        conn.execute("UPDATE source_connector SET last_sync_at=now(), last_sync_result=%s, last_error=%s WHERE id=%s",
                     (Jsonb(result) if result is not None else None, error, connector_id))


def due_syncs() -> list[str]:
    """Connectors with sync_minutes whose last sync is older than that, and no sync already waiting."""
    due = []
    rows = connector_rows()
    now = datetime.now(timezone.utc)
    for c in conns.configured():
        minutes = c.config.get("sync_minutes")
        if not minutes or not c.can_sync or c.problem():
            continue
        last = rows.get(c.id, {}).get("last_sync_at")
        if not last or (now - datetime.fromisoformat(last)).total_seconds() > float(minutes) * 60:
            due.append(c.id)
    return due
