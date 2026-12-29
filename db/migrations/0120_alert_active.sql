-- The alerts that are active right now. The evaluator kept them only in memory, so
-- every restart of the api forgot them: a condition that outlived the restart was
-- recorded as fired and pushed to the recipients a second time, and one that ended
-- while the api was down never got its `resolved` row. The evaluator writes a row
-- when an alert fires, deletes it when it resolves and reads the table when it
-- starts. alert_history (ClickHouse) stays the record of what happened.
CREATE TABLE IF NOT EXISTS alert_active (
    key      TEXT NOT NULL REFERENCES alert_rules (key) ON DELETE CASCADE,
    scope    TEXT NOT NULL DEFAULT '',
    severity TEXT NOT NULL,
    since    TIMESTAMPTZ NOT NULL DEFAULT now(),
    message  TEXT NOT NULL,
    params   JSONB NOT NULL DEFAULT '{}'::jsonb,
    value    DOUBLE PRECISION NOT NULL DEFAULT 0,
    PRIMARY KEY (key, scope)
);
