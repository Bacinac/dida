-- Croatian for the Samsung appliances adapter's settings. The schema declares
-- English; this is display only.
INSERT INTO translations (key, lang, value) VALUES
  ('Appliances — IP', 'hr', 'Uređaji — IP'),
  ('One address per line.', 'hr', 'Jedna adresa po retku.')
ON CONFLICT (key, lang) DO NOTHING;
