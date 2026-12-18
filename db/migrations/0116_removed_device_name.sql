-- The name a removed device carried when it was removed: its entities and its
-- devices row are gone, so nothing else is left to show it by.
ALTER TABLE removed_devices ADD COLUMN IF NOT EXISTS name TEXT;
