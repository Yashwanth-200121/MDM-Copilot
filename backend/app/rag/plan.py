"""Search planning: the chat model turns a question into a few searches written in SOP wording, using a table of
contents built from the SOP sources. This is what finds the detail a complete answer needs when the user's words differ
from the SOP's ("foreign supplier" -> "import vendor", "on leave" -> "acting Finance Controller") or when it sits in a
second table, a footnote or another document. It also decides whether an earlier SOP version may matter (a submission
date, "what applied before").

Without a chat model (no CHAT_API_KEY) or on any error, plan() returns None and search runs on the question alone."""
from __future__ import annotations

import json
import logging
from datetime import date
from dataclasses import dataclass, field
from functools import lru_cache

import yaml

from app.config import REPO_ROOT

log = logging.getLogger(__name__)
MAX_QUERIES = 3


@dataclass
class Plan:
    queries: list[str] = field(default_factory=list)
    older_versions: bool = False
    as_of: str | None = None          # ISO date a batch in the question was submitted / closed, if it gives one


@lru_cache(maxsize=1)
def _revisions() -> list[tuple[str, str, str, str]]:
    """(date, doc_id, version, change) for every revision of every effective SOP, from its revision history."""
    out = []
    for f in sorted((REPO_ROOT / "data" / "sop_truth").glob("*.yaml")):
        d = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        if d.get("status") != "effective":
            continue
        for r in d.get("revision_history") or []:
            if isinstance(r, dict) and r.get("date") and r.get("change"):
                out.append((str(r["date"]), d["doc_id"], str(r.get("version", "")), str(r["change"]).strip()))
    return sorted(out)


def changes_after(as_of: str, doc_id: str | None = None) -> list[str]:
    """SOP changes that took effect after a batch's date: for that batch, the rule before each change still applies."""
    return [f"{doc} v{ver} (in force from {day}): {change}" for day, doc, ver, change in _revisions()
            if day > as_of and (doc_id is None or doc == doc_id)]


@lru_cache(maxsize=1)
def catalog() -> str:
    """One line per effective SOP: id, title, section titles and table captions (from data/sop_truth, then the graph
    for SOPs added through the SOP library)."""
    lines, seen = [], set()
    for f in sorted((REPO_ROOT / "data" / "sop_truth").glob("*.yaml")):
        d = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        if d.get("status") != "effective":
            continue
        parts, captions = [], []

        def walk(x):
            if isinstance(x, dict):
                if isinstance(x.get("caption"), str):
                    captions.append(x["caption"].strip())
                for v in x.values():
                    walk(v)
            elif isinstance(x, list):
                for v in x:
                    walk(v)

        for s in d.get("sections") or []:
            if isinstance(s, dict) and s.get("title"):
                parts.append(f"§{s.get('num', '')} {s['title']}".strip())
            walk(s)
        walk(d.get("annexures") or [])
        lines.append(f"{d['doc_id']} {d['title']}: " + "; ".join(parts)
                     + (f". Tables: {'; '.join(captions)}" if captions else ""))
        seen.add(d["doc_id"])
    return "\n".join(lines + library_catalog(seen))


def library_catalog(known: set[str]) -> list[str]:
    """The same line for effective SOPs added through the SOP library (no answer key in data/sop_truth), read from
    the graph. Rebuilt when the index changes (app/sources/live.py clears this module's caches)."""
    try:
        from app.stores.neo4j_store import run
        rows = run("""MATCH (d:Document {status:'effective'}) WHERE NOT d.doc_id IN $known
                      OPTIONAL MATCH (d)-[:HAS_SECTION]->(s:Section)
                      WITH d, s ORDER BY s.ord
                      WITH d, [x IN collect(s) | '§' + x.number + ' ' + x.title] AS secs
                      OPTIONAL MATCH (t:Table {doc_key:d.doc_key})
                      WITH d, secs, t ORDER BY t.number
                      RETURN d.doc_id AS doc_id, d.title AS title, secs, collect(t.caption) AS caps
                      ORDER BY d.doc_id""", known=sorted(known))
    except Exception as e:
        log.warning("library catalog unavailable: %s", e)
        return []
    return [f"{r['doc_id']} {r['title'] or ''}: " + "; ".join(r["secs"][:40])
            + (f". Tables: {'; '.join(c for c in r['caps'] if c)}" if any(r["caps"]) else "") for r in rows]


RULES = """- Each query is a short keyword search (4-12 words) in the SOPs' own wording, aimed at a passage the answer needs.
- Use the first query for the main point. Use the others for what a complete answer also needs and a plain search
  could miss: an exception or fallback (who stands in when someone is absent, what replaces a document that does not
  apply), the request type or reason code to raise, a periodic review, a related table in another SOP.
- Translate the user's words into SOP terms (for example a foreign supplier is an import vendor).
- older_versions: true only if the answer may depend on an earlier SOP version: the question gives a date a batch was
  submitted or closed, or asks what applied before / what changed. Otherwise false.
- as_of: the date the question gives for when its batch was submitted or closed, as YYYY-MM-DD (year 2026 if none is
  given); null when it gives no such date."""

PROMPT = """You plan searches over a company's vendor master data SOPs. The SOPs, with their sections and tables:
{catalog}

For the user's question, reply with JSON only:
{{"queries": [up to 3 strings], "older_versions": true|false, "as_of": "YYYY-MM-DD" or null}}
""" + RULES.replace("{", "{{").replace("}", "}}")


async def plan(question: str, earlier: str = "") -> Plan | None:
    """earlier: the conversation's last turns, so a follow-up ("and if there is no written agreement?") is planned
    for what it refers to."""
    from app.llm import azure
    if not azure.available() or not (question or "").strip():
        return None
    try:
        raw = await azure.complete([{"role": "system", "content": PROMPT.format(catalog=catalog())},
                                    {"role": "user", "content": (f"EARLIER TURNS:\n{earlier}\n\nQUESTION: " if earlier else "")
                                                               + question[:600]}],
                                   kind="fast", max_tokens=160, json_mode=True)
        d = json.loads(raw)
    except Exception as e:      # planning is an extra; the plain search still runs
        log.warning("search planning skipped: %s", e)
        return None
    return from_json(d, question)


def from_json(d: dict, question: str) -> Plan:
    """The plan fields of a model reply (also used by the chat's intent step, which plans in the same call)."""
    queries = [q.strip() for q in d.get("queries") or [] if isinstance(q, str) and q.strip()][:MAX_QUERIES]
    as_of = d.get("as_of") if isinstance(d.get("as_of"), str) and _date_in_text(d["as_of"], question) else None
    return Plan(queries, bool(d.get("older_versions")) or bool(as_of), as_of)


def _date_in_text(iso: str, text: str) -> bool:
    """Only trust a date the question actually gives (the model must not invent one for "change it today"):
    the ISO date itself, or the day together with the month's name."""
    try:
        day = date.fromisoformat(iso)
    except ValueError:
        return False
    t = (text or "").lower()
    if iso in t:
        return True
    words = t.replace(",", " ").replace(".", " ").replace("/", " ").replace("-", " ").split()
    month = day.strftime("%B").lower()
    has_month = any(w == month or w == month[:3] for w in words)
    has_day = any(w.removesuffix(x) == str(day.day) for w in words for x in ("st", "nd", "rd", "th", ""))
    return has_month and has_day
