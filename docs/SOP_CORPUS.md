# SOP corpus and mock data

Everything here is **fictional** (company "Aranya Industries Ltd.", e-mail domain `aranya.example`). Indian regulatory
facts used in the SOPs (GSTIN structure and state codes, MSME limits, 45/15-day MSME payment rule, section 43B(h)) are
written as company policy for the demo and should not be relied on as legal guidance.

## How it is built

```
data/sop_truth/*.yaml   ground truth: every document as structured YAML (sections, paragraphs, tables, footnotes)
        │  tools/gen/gen_sops.py  (render_pdf.py = reportlab, render_docx.py = python-docx)
        ▼
data/sop_sources/*.pdf|docx   what the ingestion pipeline sees
data/mock/*.json              tools/gen/gen_mock_crs.py — batch workflows replayed from SOP-MDM-005 Table 4-1; attached documents and field values read from SOP-MDM-002/003/010, a few left out on purpose (SUMMARY.md lists them)
```

Regenerate: `.venv-tools/Scripts/python tools/gen/derive_superseded.py` (run from `tools/gen`), then
`python tools/gen/gen_sops.py`, `python tools/gen/gen_mock_crs.py`, `python tools/gen/check_mock.py`.
Tools venv: `uv venv --python 3.12 .venv-tools && uv pip install --system-certs --python .venv-tools -r tools/gen/requirements.txt`.

Inline markup in the truth YAML: `**bold**`, and `^(a)` = superscript footnote marker "a" (rendered as a superscript
letter, so parsers see e.g. `Md` or `M d` in a cell).

## Documents

| File | Format | Pages | What makes it hard |
|---|---|---|---|
| SOP-MDM-001 v2.1 Vendor Master Data Governance Policy | DOCX | – | RACI table with two-level header (horizontal merges "Approvers", "Governance") |
| SOP-MDM-002 v4.3 New Vendor Onboarding | PDF | 7 | **Table 5-1** document matrix, 21 rows × 9 cols, spans pp. 3–5 with repeated 2-row header; 12 footnotes; footnote **d reverses** the "M" for GST certificate |
| SOP-MDM-003 v2.4 Change Request Procedure | DOCX | – | change-type table with vertically merged "Data area"; **Table 4-2 documents to attach by change type** (22 rows, merged change type; used by the missing-items check); **Table 5-1 batch statuses** (used by status answers) |
| SOP-MDM-004 v3.0 Bank Details Change & Verification | PDF | 4 | evidence table with conditional footnotes; penny-drop thresholds; cooling period changed 3 → 2 days (note) |
| SOP-MDM-005 v3.1 Approval Matrix & Delegation of Authority | PDF | 7 | **Table 4-1** approval matrix: 24 rows, vertically merged change type, 2-row header with 5-column span (1. Approver (HOD), 2. Approver1 (Procurement Head), 3. Approver2 (Finance), 4. Validator (MDM), 5. Uploader (MDM)), rows allowed to split across a page, 5 footnotes (d = name change with new PAN is *not* a name change; e = non-delegable unblock) |
| SOP-MDM-005 v2.0 (SUPERSEDED) | PDF | 7 | watermarked; ₹25 lakh / ₹1 lakh thresholds and RM step for contact changes — must not be used for current answers |
| SOP-MDM-006 v2.3 GST & State-wise Requirements | PDF | 6 | **Table 4-1** 36 states/UTs × 7 cols over 3 pages, 2-row header, footnotes a–c; GSTIN structure table |
| SOP-MDM-007 v2.0 MSME / Udyam Vendor Handling | DOCX | – | classification limits, 45/15-day rule, scenario table |
| SOP-MDM-008 v1.2 KYC & Aadhaar Masking | DOCX | – | merged "Purpose" column; display rules by role (header span) — the source of the copilot's masking rules |
| SOP-MDM-009 v1.5 Blocking & Reactivation | DOCX | – | block reason codes B01–B08 |
| SOP-MDM-010 v2.0 Data Quality & Field Validation | PDF | 5 | **Table 4-1** field dictionary, 38 rows, merged "Section" column (= attribute group in the MDM tool) that continues across pages; mandatory-by-account-group columns feed the missing-items check; regexes, 5-column header span |
| SOP-MDM-011 v1.4 Rejection, Send-back & Escalation | DOCX | – | reason codes R01–R12 (out of order, merged Action column); **Table 6-1** reminder/escalation rules (drives the actions); **Table 6-2** SLA per step and end to end (drives the SLA clocks) |
| WI-MDM-012 v1.5 Requester Quick Guide & FAQ | PDF | 4 | paraphrases the SOPs with cross-references — tests that answers cite the SOP, not only the FAQ |

Every document has a cover page, document-control (approval) block, revision history, related documents, numbered
sections, running header/footer with "Page x of y" and many cross-references (`SOP-MDM-005 Table 4-1 footnote d`).

## Facts the KG must reproduce (spot checks for parsing)

- Finance step only for **bank details changes**; FE below ₹50 lakh, FC at ≥ ₹50 lakh and for any import vendor; FC not delegable.
- New vendor ≥ ₹50 lakh (goods/services): Procurement Head step not delegable.
- Contact details change: **MDM Data Steward only** (v3.x); v2.0 also had the Reporting Manager.
- One-time vendor: only < ₹2 lakh / 12 months, max 3 invoices; bank change not permitted.
- Address change – same state: RM + MDM only. Extension: RM + MDM only.
- Unblock of B04/B05 blocks: no step delegable.
- Procurement cell per state: SOP-MDM-006 Table 4-1 (e.g. WB → East, TS → South, DH → West).
- Reminder: ≤ 1 per step per 24 h. Escalation L1: ≥ 5 working days at the same step AND ≥ 1 reminder → approver's manager, cc MDM Data Steward lead. L2: +5 working days, MDM only → Head – MDM.
- SLA (SOP-MDM-011 Table 6-2), working hours: HOD 8, Procurement Head 16, Finance 16, Validator 8, Uploader 8; end to end 63 (7 working days); Urgent = half. Send-back pauses the clocks; the step restarts on resubmission.

## Mock data (`data/mock`)

See `data/mock/SUMMARY.md` for counts and demo personas. 45 users, ~226 vendors, 260 CRs, ~1 000 workflow rows,
reminders and escalations; `entitlements.dev.json` maps each e-mail to its role (used by the eval client `backend/tests/agui_client.py`; the app itself signs in against Postgres).
`check_mock.py` verifies every CR against the SOPs (route = SOP-MDM-005 Table 4-1, procurement cell = SOP-MDM-006,
delegation windows and non-delegable steps, nobody approves twice or their own CR, reminder/escalation rules,
GSTIN checksum + state code + embedded PAN, MSME terms ≤ 45 days, no timestamps after `as_of`).

Personal data: PAN, GSTIN and bank account numbers are random but well-formed; Aadhaar exists only as `aadhaar_last4`;
`pan_masked` / `bank_account_masked` are precomputed for non-MDM display (SOP-MDM-008 Table 5-1).
