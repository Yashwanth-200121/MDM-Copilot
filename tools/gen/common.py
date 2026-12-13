"""Shared helpers for the SOP generators.

Every SOP is described by one YAML file in data/sop_truth/<doc_id>[_v<ver>].yaml (the ground truth).
The renderers (render_docx.py, render_pdf.py) turn that model into a realistic controlled document.

Inline markup inside any text:
  **bold**        -> bold run
  ^(a)            -> superscript footnote marker "a"
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
TRUTH_DIR = ROOT / "data" / "sop_truth"
OUT_DIR = ROOT / "data" / "sop_sources"
COMPANY = "Aranya Industries Ltd."
COMPANY_SHORT = "Aranya"

_TOKEN = re.compile(r"(\*\*.+?\*\*|\^\([^)]+\))")


def load_doc(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        doc = yaml.safe_load(fh)
    doc["_path"] = path
    return doc


def all_docs() -> list[dict]:
    return [load_doc(p) for p in sorted(TRUTH_DIR.glob("*.yaml")) if not p.name.startswith("_")]


def runs(text: str) -> list[tuple[str, str]]:
    """Split text into (kind, value) runs: kind in {"text", "bold", "sup"}."""
    out: list[tuple[str, str]] = []
    for part in _TOKEN.split(str(text)):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**"):
            out.append(("bold", part[2:-2]))
        elif part.startswith("^("):
            out.append(("sup", part[2:-1]))
        else:
            out.append(("text", part))
    return out


def plain(text: str) -> str:
    """Text without markup (markers kept as plain letters)."""
    return "".join(v for _, v in runs(text))


def iter_tables(doc: dict):
    def walk(sections):
        for s in sections or []:
            for b in s.get("blocks", []) or []:
                if "table" in b:
                    yield s, b["table"]
            yield from walk(s.get("sections"))
    yield from walk(doc.get("sections"))


def header_grid(header_rows: list[list]) -> list[list[dict | None]]:
    """Expand header rows with colspan/rowspan into a full grid.

    Returns grid[r][c] = {"text", "colspan", "rowspan"} at the origin cell, None for covered cells.
    """
    n_rows = len(header_rows)
    grid: list[list] = [[] for _ in range(n_rows)]
    occupied: dict[tuple[int, int], bool] = {}
    for r, row in enumerate(header_rows):
        c = 0
        for cell in row:
            while occupied.get((r, c)):
                c += 1
            if isinstance(cell, str):
                cell = {"text": cell}
            cs, rs = int(cell.get("colspan", 1)), int(cell.get("rowspan", 1))
            for dr in range(rs):
                for dc in range(cs):
                    occupied[(r + dr, c + dc)] = True
            grid[r].append((c, {"text": cell["text"], "colspan": cs, "rowspan": rs}))
            c += cs
    n_cols = max(c + cell["colspan"] for row in grid for c, cell in row)
    full = [[None] * n_cols for _ in range(n_rows)]
    for r, row in enumerate(grid):
        for c, cell in row:
            full[r][c] = cell
    return full


def leaf_columns(header_rows: list[list]) -> int:
    return len(header_grid(header_rows)[0])


def vertical_merges(rows: list[list], merge_cols: list[int]) -> list[tuple[int, int, int]]:
    """(col, start_row, end_row) groups of consecutive identical values in merge_cols (rows indexed from 0).

    A column only merges inside the group of the column to its left (if that one is also merged)."""
    spans = []
    for ci, col in enumerate(merge_cols):
        start = 0
        for i in range(1, len(rows) + 1):
            same = i < len(rows) and rows[i][col] == rows[start][col]
            if same and ci > 0:
                left = merge_cols[ci - 1]
                same = rows[i][left] == rows[start][left]
            if not same:
                if i - 1 > start:
                    spans.append((col, start, i - 1))
                start = i
    return spans


def doc_filename(doc: dict) -> str:
    ext = "pdf" if doc["format"] == "pdf" else "docx"
    return f"{doc['doc_id']}_v{doc['version']}.{ext}"
