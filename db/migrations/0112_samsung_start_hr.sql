-- Croatian for the choices of when a Samsung appliance's programme starts. The
-- adapter emits English; this is display only.
INSERT INTO translations (key, lang, value) VALUES
  ('start now', 'hr', 'pokreni odmah'),
  ('finish at', 'hr', 'završetak u')
ON CONFLICT (key, lang) DO NOTHING;
