-- Approve / send back (app/actions/decide.py) use the same preview -> confirm `action` row as remind / escalate.
ALTER TABLE action DROP CONSTRAINT IF EXISTS action_kind_check;
ALTER TABLE action ADD CONSTRAINT action_kind_check CHECK (kind IN ('remind','escalate','approve','send_back'));
