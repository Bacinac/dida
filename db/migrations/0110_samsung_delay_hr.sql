-- Croatian for the choices of a Samsung appliance's delay. The adapter emits
-- English; this is display only.
INSERT INTO translations (key, lang, value) VALUES
  ('off', 'hr', 'isključeno'),
  ('start at', 'hr', 'početak u'),
  ('end at', 'hr', 'završetak u')
ON CONFLICT (key, lang) DO NOTHING;
