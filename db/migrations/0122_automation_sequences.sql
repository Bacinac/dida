-- The timed sequences that are running right now. A typed rule with a delay between
-- its actions (a gate's pulse, wait, pulse, then the reset of the helper that
-- triggered it) lived only in the automation service's memory, so a restart during
-- the wait dropped the remaining actions: the helper stayed on, and a rule that
-- triggers on its turning on never ran again. The service writes the row before a
-- sequence waits, moves it on before each action, deletes it at the end and reads the
-- table when it starts. `actions` is the sequence as it started, so a rule edited
-- meanwhile still finishes what it began; `next_action` is the first one not yet
-- sent and `due_at` when it is due.
CREATE TABLE IF NOT EXISTS automation_sequences (
    automation_id BIGINT PRIMARY KEY REFERENCES automations (id) ON DELETE CASCADE,
    actions       JSONB NOT NULL,
    next_action   INTEGER NOT NULL,
    due_at        TIMESTAMPTZ NOT NULL,
    by_hand       BOOLEAN NOT NULL DEFAULT false
);
