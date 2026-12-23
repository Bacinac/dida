-- Copies of the Harmony hub's setup. The hub is the only record of its activities,
-- devices, remote maps, pairings and uploaded icons; the harmony adapter reads its
-- `/export/bundle` once a day and after each change and the api keeps it here, so
-- every DIDA backup carries it. One row per distinct setup: `taken_at` is when it
-- was first read, `confirmed_at` when it was last read unchanged. `copy` is the
-- zlib-compressed JSON {bundle, icons}, base64, encrypted over DIDA_SECRET_KEY: it
-- holds the hub's Wi-Fi key, accounts and Bluetooth link keys.
CREATE TABLE IF NOT EXISTS harmony_hub_backups (
    id           BIGSERIAL PRIMARY KEY,
    digest       TEXT NOT NULL UNIQUE CHECK (digest ~ '^[0-9a-f]{64}$'),
    taken_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    confirmed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    copy         TEXT NOT NULL
);

-- hub_backup_stale: the newest copy is older than a missed daily copy and a bit.
-- Raised only while the harmony adapter is on and has a hub configured.
INSERT INTO alert_rules (key, severity, threshold, hold_s, enabled) VALUES
  ('hub_backup_stale', 'warning', 26, 0, true)
ON CONFLICT (key) DO NOTHING;

INSERT INTO translations (key, lang, value) VALUES
  ('There is no copy of the Harmony hub''s setup', 'hr', 'Nema kopije postava Harmony huba'),
  ('The newest copy of the Harmony hub''s setup is {hours} h old', 'hr',
   'Najnovija kopija postava Harmony huba stara je {hours} h'),
  ('Hub access token', 'hr', 'Pristupni token huba'),
  ('The hub''s personal access token for DIDA.', 'hr', 'Osobni pristupni token huba za DIDA-u.')
ON CONFLICT (key, lang) DO NOTHING;
