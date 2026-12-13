-- The emergency install (deploy/emergency/) as two alerts.
--
-- emergency_holding is raised by the api of the emergency install itself, which
-- runs only while it holds the house, so it is the takeover's one notice and it
-- goes out by the house's own delivery path. Critical: someone should know the
-- house is on its spare.
--
-- emergency_copy_stale is the house's: the emergency install takes a copy every
-- five minutes, and one that has stopped coming would take the house over with an
-- old one. An hour is twelve missed copies. Silent on a house without an
-- emergency install, which has never been copied.
INSERT INTO alert_rules (key, severity, threshold, hold_s, enabled) VALUES
  ('emergency_holding', 'critical', NULL, 0, true),
  ('emergency_copy_stale', 'warning', 1, 0, true)
ON CONFLICT (key) DO NOTHING;

INSERT INTO translations (key, lang, value) VALUES
  ('The emergency install is running the house', 'hr', 'Kuću vodi hitna DIDA'),
  ('The house runs on its own installation', 'hr', 'Kuću opet vodi glavna DIDA'),
  ('The emergency install last copied the house {hours} h ago', 'hr',
   'Hitna DIDA zadnji je put kopirala kuću prije {hours} h')
ON CONFLICT (key, lang) DO NOTHING;
