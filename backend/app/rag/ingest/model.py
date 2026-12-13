"""Format-neutral model produced by the PDF and DOCX parsers and consumed by the chunker, KG extractor and verifier.

Cell and paragraph text keep footnote markers as ``^(a)`` (the same convention as the ground-truth YAML) so table
cells can be compared exactly and footnotes can be attached to the rows that reference them.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

HEADING_RE = re.compile(r"^(?P<num>\d+(?:\.\d+)*|Annexure [A-Z])\s+(?P<title>\S.*)$")
CAPTION_RE = re.compile(r"^Table (?P<num>[A-Z]?-?\d+-\d+|[A-Z]-\d+):\s*(?P<cap>.+)$")
MARK_RE = re.compile(r"\^\(([^)]+)\)")


@dataclass
class Block:
    kind: str                      # p | bullets | numbered | note | table
    text: str = ""
    items: list[str] = field(default_factory=list)
    table: str | None = None       # table number for kind == table
    label: str | None = None       # note label ("Note")
    page: int | None = None


@dataclass
class Table:
    number: str                    # '4-1'
    caption: str
    header_rows: list[list[str | None]]
    rows: list[list[str]]
    footnotes: dict[str, str] = field(default_factory=dict)
    page_start: int | None = None
    page_end: int | None = None
    section: str | None = None     # section number containing the table

    @property
    def n_cols(self) -> int:
        return len(self.header_rows[0]) if self.header_rows else (len(self.rows[0]) if self.rows else 0)

    @property
    def header(self) -> list[str]:
        return flatten_header(self.header_rows)


@dataclass
class Section:
    number: str
    title: str
    level: int
    blocks: list[Block] = field(default_factory=list)
    page_start: int | None = None
    page_end: int | None = None

    @property
    def parent(self) -> str | None:
        if self.number.startswith("Annexure") or "." not in self.number:
            return None
        return self.number.rsplit(".", 1)[0]


@dataclass
class ParsedDoc:
    meta: dict
    front_matter: list[Block]
    front_tables: list[Table]
    sections: list[Section]
    tables: dict[str, Table]
    page_count: int | None = None


def flatten_header(header_rows: list[list[str | None]]) -> list[str]:
    """Leaf column labels. Row 0: None = covered by a colspan from the left. Rows > 0: None = covered from above."""
    if not header_rows:
        return []
    n = len(header_rows[0])
    grid = [list(r) + [None] * (n - len(r)) for r in header_rows]
    for c in range(n):
        if grid[0][c] is None:
            grid[0][c] = grid[0][c - 1] if c else ""
    labels = []
    for c in range(n):
        parts = []
        for r in range(len(grid)):
            v = grid[r][c]
            if v is None or (parts and parts[-1] == v):
                continue
            parts.append(v)
        labels.append(" › ".join(p for p in parts if p))
    return labels


def norm(text: str | None) -> str:
    """Normalise for comparison: collapse whitespace, unify dashes/quotes spacing."""
    if text is None:
        return ""
    t = text.replace(" ", " ")
    t = re.sub(r"\s+", " ", t).strip()
    return t
