-- A zone's name is what a person, a rule and a select tell zones apart by, and
-- nothing kept it distinct or non-empty: two zones could carry one name (the one
-- found first then won, silently) and a name of spaces passed as a name. Rows
-- that already collide are told apart by their id before the index goes on.
UPDATE zones SET name = 'Zone ' || id WHERE btrim(name) = '';
UPDATE zones z SET name = btrim(z.name) || ' ' || z.id
WHERE EXISTS (
    SELECT 1 FROM zones o
    WHERE lower(btrim(o.name)) = lower(btrim(z.name)) AND o.id < z.id
);
ALTER TABLE zones DROP CONSTRAINT IF EXISTS zones_name_not_blank;
ALTER TABLE zones ADD CONSTRAINT zones_name_not_blank CHECK (btrim(name) <> '');
CREATE UNIQUE INDEX IF NOT EXISTS idx_zones_name ON zones (lower(btrim(name)));
