"""The vendor master field catalog (field_catalog.yaml) and phrase matching against it.

A *target* is what a question can ask for: one field ("Bank key (IFSC)"), a whole section ("group:Bank") or a topic
("GST" = GSTIN + GST category). `match()` finds the catalog phrases in a question, longest first and without overlap, and
returns what is left over, so the caller can tell a plain lookup ("GSTIN of 3872") from a question that needs reading
("did the GSTIN change since last year?")."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

PATH = Path(__file__).with_name("field_catalog.yaml")
GROUP_SUFFIXES = ("details", "detail", "data", "info", "information", "fields", "section")

# batch references: BATCH-2026-003872, CR-2026-003872, 2026-003872, "batch 3872", "batch id 3872", bare 3872
BATCH_REF_RE = re.compile(r"\b(?:BATCH|CR)-\d{4}-\d{6}\b|\b\d{4}-\d{6}\b|\bbatch(?:\s+(?:id|no|number))?\.?\s*#?\s*\d{3,6}\b|"
                          r"#?\b\d{3,6}\b", re.I)


def normalize(text: str) -> str:
    """Lower case, punctuation to spaces: "e-mail" -> "e mail", "a/c" -> "a c", "vendor's" -> "vendor s"."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower()).split())


def strip_batch_refs(text: str, placeholder: str = " ") -> str:
    return BATCH_REF_RE.sub(placeholder, text)


@dataclass(frozen=True)
class Field:
    name: str
    group: str
    description: str


@dataclass(frozen=True)
class Phrase:
    tokens: tuple[str, ...]
    targets: tuple[str, ...]        # field names and/or "group:<name>"
    label: str                      # what to call it in a heading: field / section / topic name
    strong: bool


@dataclass(frozen=True)
class Match:
    phrase: Phrase
    start: int                      # token positions in the normalized question
    end: int


@dataclass
class Catalog:
    fields: dict[str, Field]
    groups: dict[str, str]                      # name -> description, in display order
    topics: dict[str, tuple[str, ...]]
    phrases: list[Phrase] = field(default_factory=list)
    version: str = ""

    @property
    def group_order(self) -> list[str]:
        return list(self.groups)

    def resolve(self, name: str) -> list[str]:
        """A name the model (or a caller) gave -> catalog targets. Accepts exact field / group / topic names in any
        case, "group:<name>", or any alias. Unknown names resolve to nothing (the model cannot invent fields)."""
        n = (name or "").strip()
        if n.lower().startswith("group:"):
            n = n.split(":", 1)[1].strip()
        low = n.lower()
        for f in self.fields:
            if f.lower() == low:
                return [f]
        for g in self.groups:
            if g.lower() == low:
                return [f"group:{g}"]
        for t, fs in self.topics.items():
            if t.lower() == low:
                return list(fs)
        toks = tuple(normalize(n).split())
        for p in self.phrases:
            if p.tokens == toks:
                return list(p.targets)
        return []

    def match(self, text: str) -> tuple[list[Match], list[str]]:
        """Catalog phrases in `text` (batch references removed), longest first, non-overlapping, in question order;
        and the words not covered by any phrase."""
        toks = normalize(strip_batch_refs(text)).split()
        used = [False] * len(toks)
        found: list[Match] = []
        for p in self.phrases:                     # sorted longest first
            k = len(p.tokens)
            i = 0
            while i + k <= len(toks):
                if not any(used[i:i + k]) and tuple(toks[i:i + k]) == p.tokens:
                    found.append(Match(p, i, i + k))
                    for j in range(i, i + k):
                        used[j] = True
                    i += k
                else:
                    i += 1
        found.sort(key=lambda m: m.start)
        return found, [t for t, u in zip(toks, used) if not u]


def _phrases(raw: dict, fields: dict[str, Field]) -> list[Phrase]:
    out: dict[tuple[str, ...], Phrase] = {}

    def add(words: str, targets: tuple[str, ...], label: str, strong: bool) -> None:
        toks = tuple(normalize(words).split())
        if not toks:
            return
        if toks in out and out[toks].targets != targets:
            raise ValueError(f"field_catalog.yaml: '{words}' is used for both {out[toks].targets} and {targets}")
        out[toks] = Phrase(toks, targets, label, strong)

    for g in raw["groups"]:
        gt = (f"group:{g['name']}",)
        for suffix in GROUP_SUFFIXES:
            add(f"{g['name']} {suffix}", gt, g["name"], True)
        for a in g.get("aliases") or []:
            add(a, gt, g["name"], True)
        for a in g.get("weak_aliases") or []:
            add(a, gt, g["name"], False)
        for f in g["fields"]:
            ft = (f["name"],)
            add(f["name"], ft, f["name"], True)
            for a in f.get("aliases") or []:
                add(a, ft, f["name"], True)
            for a in f.get("weak_aliases") or []:
                add(a, ft, f["name"], False)
    for t in raw.get("topics") or []:
        unknown = [f for f in t["fields"] if f not in fields]
        if unknown:
            raise ValueError(f"field_catalog.yaml: topic {t['name']} names unknown fields {unknown}")
        tt = tuple(t["fields"])
        for a in t.get("aliases") or []:
            add(a, tt, t["name"], True)
        for a in t.get("weak_aliases") or []:
            add(a, tt, t["name"], False)
    return sorted(out.values(), key=lambda p: -len(p.tokens))


@lru_cache
def get() -> Catalog:
    text = PATH.read_text(encoding="utf-8")
    raw = yaml.safe_load(text)
    fields: dict[str, Field] = {}
    groups: dict[str, str] = {}
    for g in raw["groups"]:
        groups[g["name"]] = g.get("description", "")
        for f in g["fields"]:
            if f["name"] in fields:
                raise ValueError(f"field_catalog.yaml: field {f['name']} listed twice")
            fields[f["name"]] = Field(f["name"], g["name"], f.get("description", ""))
    topics = {t["name"]: tuple(t["fields"]) for t in raw.get("topics") or []}
    return Catalog(fields, groups, topics, _phrases(raw, fields), hashlib.sha256(text.encode()).hexdigest()[:12])


def prompt_listing() -> str:
    """The catalog as the model sees it: sections with their fields and what each one holds."""
    c = get()
    lines = []
    for g, desc in c.groups.items():
        lines.append(f"Section {g}: {desc}")
        lines += [f"  - {f.name}: {f.description}" for f in c.fields.values() if f.group == g]
    return "\n".join(lines)
