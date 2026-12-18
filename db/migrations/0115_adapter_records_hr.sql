-- Croatian for the parts of a record in Settings → Adapters: Frigate and BABA
-- locations and ESPHome nodes are edited part by part, no longer as a JSON field.
INSERT INTO translations (key, lang, value) VALUES
  ('Locations', 'hr', 'Lokacije'),
  ('Nodes', 'hr', 'Čvorovi'),
  ('Address', 'hr', 'Adresa'),
  ('User', 'hr', 'Korisnik'),
  ('Encryption key', 'hr', 'Ključ šifriranja'),
  ('Frigate address', 'hr', 'Adresa Frigatea'),
  ('go2rtc address', 'hr', 'Adresa go2rtc'),
  ('go2rtc user', 'hr', 'Korisnik go2rtc'),
  ('go2rtc password', 'hr', 'Lozinka go2rtc'),
  ('NATS address', 'hr', 'Adresa NATS-a'),
  ('NATS user', 'hr', 'Korisnik NATS-a'),
  ('NATS password', 'hr', 'Lozinka NATS-a'),
  ('API address', 'hr', 'Adresa API-ja'),
  ('Peer key', 'hr', 'Ključ za povezivanje')
ON CONFLICT (key, lang) DO NOTHING;

DELETE FROM translations WHERE key IN (
  'Sites (JSON)',
  'Nodes (JSON array)',
  'ESPHome nodes: name, host, noise_psk (or password). Add/remove is live.',
  'One entry per BABA install. Edit these through the location cards above rather than by hand.'
) OR key LIKE 'One Frigate per site: name, url (port 8971 if it asks for a login)%';
