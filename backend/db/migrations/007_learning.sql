-- Learning from votes: a thumbs up / down on an answer queues it here for the MDM team. Nothing changes how the
-- Copilot answers until a reviewer approves an example (app/learning/store.py):
--   use_route    : questions like this one take `correct_route` (router few-shot + exact-match override)
--   use_passages : questions like this one get `chosen_chunks` first in the SOP search, while those chunks' SOP
--                  version is still the effective one
-- Each turn keeps its route, cited passages and message ids so a vote can be traced back to what answered it.
ALTER TABLE chat_turn ADD COLUMN IF NOT EXISTS meta jsonb NOT NULL DEFAULT '{}';
ALTER TABLE chat_turn ADD COLUMN IF NOT EXISTS message_ids text[] NOT NULL DEFAULT '{}';
CREATE INDEX IF NOT EXISTS chat_turn_message_ids ON chat_turn USING gin (message_ids);

CREATE TABLE IF NOT EXISTS learned_example (
  id bigserial PRIMARY KEY,
  thread_id text NOT NULL, message_id text NOT NULL, run_id text,
  vote text NOT NULL CHECK (vote IN ('up','down')), comment text,
  submitted_by text NOT NULL, submitted_role text NOT NULL,
  question text NOT NULL, answer text NOT NULL DEFAULT '',
  route text NOT NULL DEFAULT '', router text,
  had_batch boolean NOT NULL DEFAULT false,      -- a batch was discussed before the question (follow-up context)
  shape text NOT NULL DEFAULT '',                -- the question normalised, batch numbers removed (exact match key)
  passages jsonb NOT NULL DEFAULT '[]',          -- [{chunk_id, doc_id, version, label, cited}]
  embedding jsonb,                               -- question vector, set on approval
  state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','approved','rejected','retired')),
  use_route boolean NOT NULL DEFAULT false, correct_route text,
  use_passages boolean NOT NULL DEFAULT false, chosen_chunks text[] NOT NULL DEFAULT '{}',
  reviewer text, review_note text, reviewed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (thread_id, message_id)
);
CREATE INDEX IF NOT EXISTS learned_example_state ON learned_example (state, updated_at DESC);
