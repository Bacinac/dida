-- What a Home item on the Harmony Elite does. The hub and the remote know an item
-- only by its key (the remote map's "house" list); a press arrives as the remote
-- entity's button event "house:<key>", and the automation service sends `command`
-- (on_off) to `entity_id`. Written when Send gives the hub the slot's mapping, so
-- this table and the hub's list always name the same items.
CREATE TABLE IF NOT EXISTS harmony_house (
    slot      SMALLINT NOT NULL CHECK (slot BETWEEN 1 AND 6),
    item      TEXT NOT NULL CHECK (item ~ '^[A-Za-z0-9_-]{1,8}$'),
    entity_id TEXT NOT NULL,
    command   TEXT NOT NULL CHECK (command IN ('turn_on', 'toggle')),
    PRIMARY KEY (slot, item)
);
