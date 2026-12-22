-- installation_behind: another installation of this house (its emergency install,
-- a peer location) runs an older release than the house. Released together they
-- differ only while a release runs, and a peer's over its slow uplink plus the
-- emergency install's after it take well under two hours. Critical, because the
-- emergency install would take the house over with code the house has left.
INSERT INTO alert_rules (key, severity, threshold, hold_s, enabled) VALUES
  ('installation_behind', 'critical', 2, 0, true)
ON CONFLICT (key) DO NOTHING;

INSERT INTO translations (key, lang, value) VALUES
  ('{name} still runs {theirs} while this house has run {ours} for {hours} h', 'hr',
   '{name} još vrti {theirs}, a ova kuća već {hours} h vrti {ours}'),
  ('{name} runs this house''s release {ours}', 'hr',
   '{name} vrti isto izdanje kao ova kuća, {ours}')
ON CONFLICT (key, lang) DO NOTHING;
