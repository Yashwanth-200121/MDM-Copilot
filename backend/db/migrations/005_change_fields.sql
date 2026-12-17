-- Change batches carry the fields they change: value = the new value asked for, old_value = the vendor master's value today.
-- Creation batches leave old_value NULL.
ALTER TABLE mdg_cr_field ADD COLUMN IF NOT EXISTS old_value text;
