-- SOP library: where SOP documents come from, and the jobs that put them into the search index (app/sources).
--   source_connector  one row per source system: the in-app upload, a shared folder, SharePoint, Confluence, blob storage
--   source_document   the registry: one row per document per source, with what it became in the index (doc_key)
--   ingest_job        a queue of work for the ingest worker; claimed with FOR UPDATE SKIP LOCKED so several workers
--                     can run side by side without taking the same job
CREATE TABLE IF NOT EXISTS source_connector (
  id text PRIMARY KEY,
  kind text NOT NULL,
  name text NOT NULL,
  config jsonb NOT NULL DEFAULT '{}',
  enabled boolean NOT NULL DEFAULT true,
  last_sync_at timestamptz,
  last_sync_result jsonb,
  last_error text,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS source_document (
  id bigserial PRIMARY KEY,
  connector_id text NOT NULL REFERENCES source_connector(id),
  external_id text NOT NULL,                 -- file path, upload id, SharePoint item id, Confluence page id, blob name
  file_name text NOT NULL,
  content_sha256 text NOT NULL,
  size_bytes integer,
  content bytea,                             -- uploads only: the file itself, so it can be re-indexed later
  overrides jsonb NOT NULL DEFAULT '{}',     -- doc_id / version / title / effective_date / status / audience given by a person
  doc_key text,                              -- what it became in the index (doc_id@version)
  doc_id text, version text, title text, status text, audience text,
  verified boolean,                          -- tables matched data/sop_truth; false = no answer key, searchable only
  state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','processing','live','failed','removed')),
  warnings jsonb NOT NULL DEFAULT '[]',
  error text,
  added_by text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (connector_id, external_id)
);
CREATE INDEX IF NOT EXISTS source_document_doc_key ON source_document (doc_key);

CREATE TABLE IF NOT EXISTS ingest_job (
  id bigserial PRIMARY KEY,
  kind text NOT NULL CHECK (kind IN ('ingest','remove','sync')),
  source_document_id bigint REFERENCES source_document(id) ON DELETE CASCADE,
  connector_id text REFERENCES source_connector(id),
  state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','running','done','failed')),
  step text,
  result jsonb,
  error text,
  attempts integer NOT NULL DEFAULT 0,
  requested_by text,
  created_at timestamptz NOT NULL DEFAULT now(),
  started_at timestamptz,
  finished_at timestamptz,
  heartbeat_at timestamptz
);
CREATE INDEX IF NOT EXISTS ingest_job_queue ON ingest_job (state, id);
