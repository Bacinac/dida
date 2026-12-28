-- Croatian for the zone a BABA location stands in (Settings → Adapters → BABA).
INSERT INTO translations (key, lang, value) VALUES
  ('Zone', 'hr', 'Zona')
ON CONFLICT (key, lang) DO NOTHING;
