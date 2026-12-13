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


def guard_text(text: str, role: str) -> str:
    """Re-mask anything that looks like Aadhaar (always), PAN and bank account numbers (non-MDM roles).
    PANs inside a GSTIN are left alone (the GSTIN itself is not masked by SOP-MDM-008)."""
    out = mask_aadhaar(text)
    if role != "mdm_team":
        gst_spans = [m.span() for m in GSTIN_RE.finditer(out)]

        def pan_rep(m):
            if any(a <= m.start() < b for a, b in gst_spans):
                return m.group(0)
            return f"XXXXX{m.group(2)}{m.group(3)}"
        out = PAN_RE.sub(pan_rep, out)
        out = ACCOUNT_RE.sub(lambda m: mask_account_value(m.group(1)), out)
    return out
