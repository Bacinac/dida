-- Croatian for the one notice a house sends when it starts running from its
-- standby copy (dida_api.standby). The code declares English.
INSERT INTO translations (key, lang, value) VALUES
  ('The house is running from the standby machine', 'hr', 'Kuća radi s pričuvnog stroja'),
  ('The house is running from the standby machine. Unavailable: {names}', 'hr',
   'Kuća radi s pričuvnog stroja. Nedostupno: {names}')
ON CONFLICT (key, lang) DO NOTHING;
