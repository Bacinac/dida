-- What DIDA wants the Harmony hub to hold and the hub does not hold yet.
-- One row per hub document in the hub's own format: an activity edited (ref = its
-- id) or created (ref = `new-…` until the hub gives it an id), an activity to
-- delete, a learned IR command (ref = `<device id>:<name>`), a slot's button
-- mapping or screen settings (ref = slot), a custom icon (ref = the hub
-- filename). `base` is the hub document the edit was made on, so a hub that
-- changed underneath is a conflict instead of a silent overwrite. A row leaves
-- once the hub has accepted it; the hub stays the record of what is there.
CREATE TABLE IF NOT EXISTS harmony_drafts (
    kind       TEXT NOT NULL CHECK (kind IN ('activity', 'activity_delete', 'command', 'mapping', 'screen', 'icon')),
    ref        TEXT NOT NULL,
    body       JSONB NOT NULL,
    base       JSONB,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_by BIGINT REFERENCES users(id) ON DELETE SET NULL,
    PRIMARY KEY (kind, ref)
);
