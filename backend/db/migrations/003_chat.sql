-- Saved chats (sidebar) and per-turn usage / cost. A thread belongs to one user (owner = e-mail).
ALTER TABLE thread ADD COLUMN IF NOT EXISTS messages jsonb NOT NULL DEFAULT '[]';   -- AG-UI messages, ids kept
ALTER TABLE thread ADD COLUMN IF NOT EXISTS state jsonb NOT NULL DEFAULT '{}';      -- follow-ups of the last answer
ALTER TABLE thread ADD COLUMN IF NOT EXISTS deleted_at timestamptz;
CREATE INDEX IF NOT EXISTS thread_owner_updated ON thread (owner, updated_at DESC) WHERE deleted_at IS NULL;

CREATE TABLE IF NOT EXISTS chat_turn (
  thread_id text NOT NULL, run_id text NOT NULL, owner text NOT NULL, question text, intent text,
  chat_model text, prompt_tokens int NOT NULL DEFAULT 0, cached_tokens int NOT NULL DEFAULT 0,
  completion_tokens int NOT NULL DEFAULT 0, embed_tokens int NOT NULL DEFAULT 0, model_calls int NOT NULL DEFAULT 0,
  cost_usd numeric(12, 8) NOT NULL DEFAULT 0, first_token_ms int, total_ms int,
  created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (thread_id, run_id)
);
