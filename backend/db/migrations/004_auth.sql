-- Sign-in accounts. One row per e-mail that can sign in; the profile used for scope stays in mdg_user.
-- No foreign key to mdg_user on purpose: seed_mock truncates mdg_user, and self-registered accounts must survive a
-- re-seed (app.auth.ensure_accounts puts them back into mdg_user). Passwords are scrypt hashes, never plain text.
CREATE TABLE IF NOT EXISTS app_account (
  email           text PRIMARY KEY CHECK (email = lower(email)),
  user_id         text UNIQUE NOT NULL,
  password_hash   text NOT NULL,
  self_registered boolean NOT NULL DEFAULT false,
  name            text NOT NULL,
  role            text NOT NULL CHECK (role IN ('requester', 'approver', 'mdm_team')),
  title           text,
  department      text,
  created_at      timestamptz NOT NULL DEFAULT now(),
  last_login_at   timestamptz
);
