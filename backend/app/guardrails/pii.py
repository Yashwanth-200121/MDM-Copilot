"""PII masking (ARCHITECTURE.md §10, SOP-MDM-008 Table 5-1). Used on CR data shown to users and on streamed output."""
from __future__ import annotations

import re

_D = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5], [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
      [3, 4, 0, 1, 2, 8, 9, 5, 6, 7], [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
      [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3], [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
      [9, 8, 7, 6, 5, 4, 3, 2, 1, 0]]
_P = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4], [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
      [8, 9, 1, 6, 0, 4, 3, 5, 2, 7], [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
      [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8]]

AADHAAR_RE = re.compile(r"(?<!\d)([2-9]\d{3})[ -]?(\d{4})[ -]?(\d{4})(?!\d)")
PAN_RE = re.compile(r"\b([A-Z]{5})(\d{4})([A-Z])\b")
GSTIN_RE = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b")
ACCOUNT_RE = re.compile(r"(?<![\dA-Z])(\d{9,18})(?![\d])")


def verhoeff_ok(num: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed(num)):
        c = _D[c][_P[i % 8][int(ch)]]
    return c == 0


def mask_aadhaar(text: str) -> str:
    def rep(m):
        digits = "".join(m.groups())
        return f"XXXX XXXX {m.group(3)}" if verhoeff_ok(digits) else m.group(0)
    return AADHAAR_RE.sub(rep, text)


def mask_pan_value(pan: str | None) -> str | None:
    if not pan:
        return pan
    m = PAN_RE.fullmatch(pan)
    return f"XXXXX{m.group(2)}{m.group(3)}" if m else "XXXXXXXXXX"


def mask_account_value(acct: str | None) -> str | None:
    if not acct:
        return acct
    return "X" * max(0, len(acct) - 4) + acct[-4:]


def mask_gstin_value(gstin: str | None) -> str | None:
    """Characters 3-12 of a GSTIN are the business's PAN, so they are masked like the PAN itself:
    36EIJCV5931V1ZN -> 36XXXXX5931V1ZN (state code, PAN's last 5 and the GSTIN suffix stay readable)."""
    if not gstin or not GSTIN_RE.fullmatch(gstin):
        return gstin
    return f"{gstin[:2]}XXXXX{gstin[7:]}"


def guard_text(text: str, role: str) -> str:
    """Re-mask anything that looks like Aadhaar (always), PAN, the PAN inside a GSTIN and bank account numbers
    (non-MDM roles). The GSTIN embeds the PAN, so showing it whole would undo the PAN masking."""
    out = mask_aadhaar(text)
    if role != "mdm_team":
        out = GSTIN_RE.sub(lambda m: mask_gstin_value(m.group(0)), out)
        out = PAN_RE.sub(lambda m: f"XXXXX{m.group(2)}{m.group(3)}", out)
        out = ACCOUNT_RE.sub(lambda m: mask_account_value(m.group(1)), out)
    return out
