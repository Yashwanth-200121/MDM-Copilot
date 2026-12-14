-- Batches as in the real MDM tool (2026-12-14 call with the MDM team). Idempotent: safe to re-run.
-- A "change request" row is a batch: cr_id holds the batch ID (BATCH-YYYY-NNNNNN). The workflow is
-- CREATOR -> APPROVER (HOD) -> APPROVER1 (Procurement Head) -> APPROVER2 (Finance) -> VALIDATOR -> UPLOADER.
ALTER TABLE mdg_change_request ADD COLUMN IF NOT EXISTS master_entity text NOT NULL DEFAULT 'VENDOR';
ALTER TABLE mdg_change_request ADD COLUMN IF NOT EXISTS company text;

-- Documents carry the SOP document name (SOP-MDM-002 Table 5-1 / SOP-MDM-003 Table 4-2) and who attached them.
ALTER TABLE mdg_cr_document ADD COLUMN IF NOT EXISTS doc_name text;
ALTER TABLE mdg_cr_document ADD COLUMN IF NOT EXISTS uploaded_by text NOT NULL DEFAULT 'requester';

-- Attribute values of a creation batch, one row per field of SOP-MDM-010 Table 4-1 (attribute group = section).
-- value NULL = left blank. PAN and bank account are stored masked.
CREATE TABLE IF NOT EXISTS mdg_cr_field (
  cr_id text NOT NULL REFERENCES mdg_change_request ON DELETE CASCADE,
  attribute_group text NOT NULL,
  field text NOT NULL,
  value text,
  PRIMARY KEY (cr_id, field)
);
