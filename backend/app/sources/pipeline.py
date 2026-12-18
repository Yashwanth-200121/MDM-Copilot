"""What a worker does with one job. Steps (shown on the SOP library page while they run):

  ingest  fetch -> read (parse) -> check against the answer key -> chunk -> embed -> index -> rules & keywords -> done
  remove  take the document version out of the index; if another source still has it, queue that one again
  sync    ask a connector what it has, queue new / changed documents, queue removal of documents it no longer has

Reading: our SOP template parsers first (numbered sections, "Table 4-1" captions, multi-page tables); a document in
another layout falls back to the layout-agnostic parser (headings, paragraphs, tables). Checking: a document that has
an answer key in data/sop_truth must match it exactly or it is rejected; a document without one is indexed as
"unverified": searchable and citable, but its tables never feed the approval / document rule facts.
"""
from __future__ import annotations

import logging
import re
import tempfile
from pathlib import Path

from app.rag.ingest.chunker import build_rows
from app.rag.ingest.model import ParsedDoc
from app.rag.ingest.parse_generic import SUPPORTED, parse_generic
from app.rag.ingest.verify import truth_for, verify
from app.sources import connectors as conns
from app.sources import index
from app.sources import jobs as q

log = logging.getLogger(__name__)
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,40}$")
VERSION_RE = re.compile(r"^\d+(\.\d+){0,3}$")


class JobError(Exception):
    """A problem the person who added the document can fix; shown on the page as is."""


def run(job: dict) -> dict:
    kind = job["kind"]
    if kind == "ingest":
        return ingest(job)
    if kind == "remove":
        return remove(job)
    if kind == "sync":
        return sync(job["connector_id"], job.get("requested_by"))
    raise JobError(f"unknown job kind {kind}")


# --------------------------------------------------------------------------------------------------------- ingest
def ingest(job: dict) -> dict:
    jid, sid = job["id"], job["source_document_id"]
    doc = q.get_document(sid, with_content=True)
    if not doc:
        raise JobError("The document was deleted before it could be indexed.")
    q.update_document(sid, state="processing", error=None)
    try:
        return _ingest(jid, doc)
    except Exception as e:
        q.update_document(sid, state="failed", error=str(e)[:1000])
        raise


def _ingest(jid: int, doc: dict) -> dict:
    warnings: list[str] = []
    q.step(jid, "fetching")
    data = bytes(doc["content"]) if doc.get("content") else _fetch(doc)
    suffix = Path(doc["file_name"]).suffix.lower()
    if suffix not in SUPPORTED:
        raise JobError(f"{suffix or 'This file type'} is not supported. Use {', '.join(SUPPORTED)}.")

    q.step(jid, "reading")
    with tempfile.TemporaryDirectory(prefix="mdm-ingest-") as tmp:
        path = Path(tmp) / f"doc{suffix}"
        path.write_bytes(data)
        parsed, parser = _parse(path)
    overrides = doc.get("overrides") or {}
    meta = _meta(parsed, overrides, doc["file_name"])
    parsed.meta = meta

    q.step(jid, "checking")
    verified = False
    if truth_for(meta) is not None:
        rep = verify(parsed)
        if not rep.ok:
            raise JobError(f"{meta['doc_id']} v{meta['version']} has an answer key, but what was read from the file "
                           f"does not match it ({len(rep.errors)} differences, e.g. {'; '.join(rep.errors[:2])}). "
                           "Not indexed, so no wrong rule reaches the Copilot.")
        verified = True
    else:
        warnings.append("No answer key for this document: it is searchable and citable, but its tables are not "
                        "used for the approval and document rules.")

    q.step(jid, "chunking")
    rows = build_rows(parsed, file_name=doc["file_name"], file_sha256=doc["content_sha256"])
    rows.document.update(verified=verified, audience=meta.get("audience") or "all", source=doc["connector_id"],
                         parser=parser)
    if not rows.chunks or len(rows.chunks) < 2:
        raise JobError("No text could be read from this file (a scanned image? OCR is not supported yet).")
    others = [o for o in q.live_rows_for(rows.document["doc_key"], doc["id"]) if o["connector_id"] != doc["connector_id"]]
    if others:
        warnings.append(f"Replaces the copy of {rows.document['doc_key']} from {', '.join(o['connector_id'] for o in others)}.")

    q.step(jid, "embedding")
    dense, why = index.embed_rows(rows)
    if why:
        warnings.append(why)

    q.step(jid, "indexing")
    pub = index.publish(rows, dense)
    q.step(jid, "rules")
    fin = index.finish(f"{doc['connector_id']}: {rows.document['doc_key']}", rebuild=True)
    if isinstance(fin.get("rules"), dict) and fin["rules"].get("kept_previous"):
        warnings.append("The approval / document rules could not be rebuilt with this version; the previous rules stay "
                        f"in use ({fin['rules']['reason'][:160]}).")
    d = rows.document
    q.update_document(doc["id"], state="live", doc_key=d["doc_key"], doc_id=d["doc_id"], version=str(d["version"]),
                      title=d.get("title"), status=_status_now(d["doc_key"], d["status"]), audience=d["audience"],
                      verified=verified, warnings=warnings, error=None)
    q.retire_same_source(d["doc_key"], doc["id"], doc["connector_id"])      # an earlier file for this version
    return {"doc_key": d["doc_key"], "parser": parser, "verified": verified, "sections": len(rows.sections),
            "tables": len(rows.tables), **pub, "embedded": len(dense), "warnings": warnings,
            "versions": fin["versions"], "index_version": fin["index_version"]}


def _status_now(doc_key: str, fallback: str) -> str:
    from app.stores.neo4j_store import run
    r = run("MATCH (d:Document {doc_key:$k}) RETURN d.status AS s", k=doc_key)
    return r[0]["s"] if r else fallback


def _fetch(doc: dict) -> bytes:
    c = conns.get(doc["connector_id"])
    return c.fetch(conns.Item(doc["external_id"], doc["file_name"], doc["content_sha256"]))


def _parse(path: Path) -> tuple[ParsedDoc, str]:
    """Our template parser when the file follows the SOP template, else the layout-agnostic one."""
    if path.suffix.lower() in (".pdf", ".docx"):
        try:
            from app.rag.ingest.run import file_sha, parse_cached     # cached by content hash: PDF tables are slow
            p = parse_cached(path, file_sha(path))
            if p.meta.get("doc_id") and p.meta.get("version") and len(p.sections) >= 2:
                return p, "sop-template"
        except Exception as e:
            log.info("template parser did not fit %s: %s", path.name, e)
    try:
        return parse_generic(path), "generic"
    except ValueError as e:
        raise JobError(str(e)) from e


def _meta(parsed: ParsedDoc, overrides: dict, file_name: str) -> dict:
    """Document metadata: what the person / connector gave wins, then the file itself, then the file name."""
    m = dict(parsed.meta)
    for k in ("doc_id", "version", "title", "effective_date", "status", "audience"):
        if overrides.get(k):
            m[k] = str(overrides[k]).strip()
    stem = Path(file_name).stem
    if not m.get("doc_id") or not m.get("version"):
        mm = re.match(r"^(?P<id>.+?)[ _-]+v(?:er(?:sion)?)?[ _-]?(?P<v>\d+(?:\.\d+)*)$", stem, re.I)
        m.setdefault("doc_id", None)
        m["doc_id"] = m.get("doc_id") or (mm.group("id") if mm else stem)
        m["version"] = m.get("version") or (mm.group("v") if mm else "1.0")
    m["doc_id"] = re.sub(r"[^A-Za-z0-9._-]+", "-", str(m["doc_id"])).strip("-").upper()[:40]
    if not ID_RE.match(m["doc_id"]):
        raise JobError(f"Document ID {m['doc_id']!r} is not usable: use letters, digits and - (e.g. SOP-MDM-013).")
    if not VERSION_RE.match(str(m["version"])):
        raise JobError(f"Version {m['version']!r} is not usable: use numbers like 1.0 or 2.3.")
    m["title"] = m.get("title") or stem
    m["status"] = m.get("status") if m.get("status") in ("effective", "superseded") else "effective"
    m["audience"] = m.get("audience") if m.get("audience") in ("all", "mdm_team") else "all"
    return m


# --------------------------------------------------------------------------------------------------------- remove
def remove(job: dict) -> dict:
    doc = q.get_document(job["source_document_id"])
    if not doc:
        raise JobError("Document not found.")
    key = doc.get("doc_key")
    q.step(job["id"], "removing")
    requeued = []
    if key:
        index.unpublish(key)
        for other in q.live_rows_for(key, doc["id"]):          # another source still has this version: bring it back
            q.update_document(other["id"], state="queued")
            requeued.append(q.enqueue("ingest", source_document_id=other["id"], user=job.get("requested_by")))
        q.step(job["id"], "rules")
        fin = index.finish(f"removed {key}", rebuild=True)
    else:
        fin = {}
    q.update_document(doc["id"], state="removed")
    return {"doc_key": key, "requeued_jobs": requeued, "versions": fin.get("versions"),
            "index_version": fin.get("index_version")}


# ----------------------------------------------------------------------------------------------------------- sync
def sync(connector_id: str, user: str | None) -> dict:
    c = conns.get(connector_id)
    if not c.can_sync:
        raise JobError(f"{c.name} has nothing to sync.")
    if problem := c.problem():
        q.synced(connector_id, None, problem)
        raise JobError(problem)
    try:
        items = c.list_items()
    except Exception as e:
        q.synced(connector_id, None, str(e)[:500])
        raise JobError(f"Could not list {c.name}: {e}") from e
    from app.stores.neo4j_store import documents
    indexed = {d["file_sha256"]: d for d in documents() if d.get("file_sha256")}
    seen, queued, unchanged, adopted = set(), [], 0, 0
    for it in items:
        seen.add(it.external_id)
        sid, changed = q.register(connector_id, it, user)
        if not changed:
            unchanged += 1
        elif (d := indexed.get(it.fingerprint)) is not None:
            # already in the index with exactly this content (e.g. loaded by the ingest CLI): record it, no re-indexing
            q.update_document(sid, state="live", doc_key=d["doc_key"], doc_id=d["doc_id"], version=str(d["version"]),
                              title=d["title"], status=d["status"], audience=d.get("audience") or "all",
                              verified=d["verified"], warnings=[], error=None)
            adopted += 1
        else:
            queued.append(q.enqueue("ingest", source_document_id=sid, user=user))
    gone = [d for d in q.documents() if d["connector_id"] == connector_id and d["external_id"] not in seen]
    removed = [q.enqueue("remove", source_document_id=d["id"], user=user) for d in gone]
    res = {"listed": len(items), "queued": len(queued), "unchanged": unchanged, "already_indexed": adopted,
           "removed": len(removed)}
    q.synced(connector_id, res, None)
    return res
