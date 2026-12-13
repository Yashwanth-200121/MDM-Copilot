-- MDM Copilot schema v1 (ARCHITECTURE.md §4). Idempotent: safe to re-run.
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- SOP chunks live in Qdrant (search) and the SOP graph + knowledge graph in Neo4j (ARCHITECTURE.md §1, §4).
-- Postgres keeps transactional data only, plus a cache of paid-for embeddings so re-ingestion is free.
CREATE TABLE IF NOT EXISTS embedding_cache (
  content_hash text NOT NULL,
  model        text NOT NULL,
  dims         int  NOT NULL,
  embedding    real[] NOT NULL,
  created_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (content_hash, model, dims)
);

-- ---------------------------------------------------------------- mock MDG data
CREATE TABLE IF NOT EXISTS mdg_user (
  user_id text PRIMARY KEY, name text NOT NULL, email text UNIQUE NOT NULL, role text NOT NULL,
  title text, department text, plant text, state_code text, manager_id text,
  approver_roles text[] NOT NULL DEFAULT '{}', finance_level text, procurement_cell text,
  on_leave_from date, on_leave_to date
);
CREATE TABLE IF NOT EXISTS mdg_delegation (
  delegation_id text PRIMARY KEY, delegator_id text NOT NULL REFERENCES mdg_user, delegate_id text NOT NULL REFERENCES mdg_user,
  valid_from date NOT NULL, valid_to date NOT NULL, reason text, profile text
);
CREATE TABLE IF NOT EXISTS mdg_vendor (
  vendor_ref text PRIMARY KEY, vendor_code text UNIQUE, name text NOT NULL, vendor_type text NOT NULL, vendor_type_label text,
  account_group text, state_code text, city text, postal_code text, country text, currency text,
  pan text, pan_masked text, gstin text, gst_category text, msme boolean, msme_category text, udyam_no text,
  aadhaar_last4 text, bank_key text, bank_name text, bank_account text, bank_account_masked text,
  annual_spend_inr bigint, spend_band text, payment_terms_days int, status text NOT NULL,
  block_reason text, blocked_on date, created_on date
);
CREATE INDEX IF NOT EXISTS mdg_vendor_name_trgm ON mdg_vendor USING gin (name gin_trgm_ops);
CREATE TABLE IF NOT EXISTS mdg_change_request (
  cr_id text PRIMARY KEY, cr_type text NOT NULL, change_type text NOT NULL, change_type_label text NOT NULL,
  vendor_code text, vendor_name text NOT NULL, vendor_type text NOT NULL, vendor_type_label text, state_code text,
  annual_spend_inr bigint, spend_band text, requester_id text NOT NULL REFERENCES mdg_user,
  created_at timestamptz NOT NULL, submitted_at timestamptz, priority text, status text NOT NULL,
  current_step int, current_step_label text, current_approver_id text REFERENCES mdg_user,
  current_holder_id text REFERENCES mdg_user, current_holder_is_delegate boolean NOT NULL DEFAULT false,
  pending_since timestamptz, last_action_at timestamptz, closed_at timestamptz, cooling_period_until timestamptz,
  rule_ref text, approval_route text[], non_delegable_steps int[], block_reason text, justification text,
  sendback_count int NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS mdg_cr_requester ON mdg_change_request (requester_id, status);
CREATE INDEX IF NOT EXISTS mdg_cr_holder ON mdg_change_request (current_holder_id, status);
CREATE INDEX IF NOT EXISTS mdg_cr_vendor_name_trgm ON mdg_change_request USING gin (vendor_name gin_trgm_ops);
CREATE TABLE IF NOT EXISTS mdg_cr_step (
  cr_id text NOT NULL REFERENCES mdg_change_request ON DELETE CASCADE, seq int NOT NULL, step_no int NOT NULL,
  step_role text NOT NULL, step_label text, finance_level text, approver_id text REFERENCES mdg_user,
  acted_by_id text REFERENCES mdg_user, delegation_id text, state text NOT NULL,
  entered_at timestamptz, acted_at timestamptz, comment text, reason_code text,
  PRIMARY KEY (cr_id, seq)
);
CREATE INDEX IF NOT EXISTS mdg_cr_step_actor ON mdg_cr_step (approver_id);
CREATE INDEX IF NOT EXISTS mdg_cr_step_actedby ON mdg_cr_step (acted_by_id);
CREATE TABLE IF NOT EXISTS mdg_cr_document (
  id bigserial PRIMARY KEY, cr_id text NOT NULL REFERENCES mdg_change_request ON DELETE CASCADE,
  doc_type text NOT NULL, file_name text, status text NOT NULL
);
CREATE TABLE IF NOT EXISTS mdg_reminder (
  reminder_id text PRIMARY KEY, cr_id text NOT NULL REFERENCES mdg_change_request ON DELETE CASCADE, step_no int,
  sent_by text REFERENCES mdg_user, sent_to text REFERENCES mdg_user, sent_at timestamptz NOT NULL, channel text,
  action_id text
);
CREATE TABLE IF NOT EXISTS mdg_escalation (
  escalation_id text PRIMARY KEY, cr_id text NOT NULL REFERENCES mdg_change_request ON DELETE CASCADE, step_no int,
  level int NOT NULL DEFAULT 1, raised_by text REFERENCES mdg_user, escalated_to text REFERENCES mdg_user,
  cc text[] NOT NULL DEFAULT '{}', reason text, raised_at timestamptz NOT NULL, action_id text
);
CREATE TABLE IF NOT EXISTS notification_outbox (
  id bigserial PRIMARY KEY, kind text NOT NULL, to_user text REFERENCES mdg_user, cc text[] NOT NULL DEFAULT '{}',
  subject text NOT NULL, body text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), action_id text
);

-- ---------------------------------------------------------------- app
CREATE TABLE IF NOT EXISTS action (
  action_id text PRIMARY KEY, kind text NOT NULL CHECK (kind IN ('remind','escalate')), cr_id text NOT NULL,
  payload jsonb NOT NULL, created_by text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL, state text NOT NULL DEFAULT 'pending'
    CHECK (state IN ('pending','confirmed','cancelled','expired','failed')),
  result jsonb
);
CREATE TABLE IF NOT EXISTS thread (
  thread_id text PRIMARY KEY, owner text NOT NULL, title text, created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS feedback (
  thread_id text NOT NULL, message_id text NOT NULL, value text NOT NULL, comment text,
  created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (thread_id, message_id)
);
CREATE TABLE IF NOT EXISTS query_cache (
  key text PRIMARY KEY, kind text NOT NULL, value jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS app_meta (key text PRIMARY KEY, value jsonb NOT NULL);
