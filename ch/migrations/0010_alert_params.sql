-- 0010 — the values of an alert's message.
--
-- `message` now holds the English template (`Device “{name}” is unreachable`) and
-- `params` its values as JSON, so the history is said in the reader's language
-- through the `translations` table. Rows from before keep their text and '{}'.
ALTER TABLE alert_history ADD COLUMN IF NOT EXISTS params String DEFAULT '{}' AFTER message;
