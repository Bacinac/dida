-- Croatian for the peer locations help, which now also describes a health-only "watch" entry.
DELETE FROM translations
 WHERE key = 'One entry per remote DIDA. Create a non-admin user there for this link; disabling it at the far end stops the mirror.';
INSERT INTO translations (key, lang, value) VALUES
  ('One entry per remote DIDA. Create a non-admin user there for this link; disabling it at the far end stops the mirror. An entry with "watch": true needs no user: it only checks once a minute that the remote API answers, and raises the adapter alert when it does not.', 'hr',
   'Jedan unos po udaljenoj DIDA-i. Ondje za ovu vezu izradi korisnika bez administratorskih prava; kad ga ondje onemogućiš, zrcaljenje staje. Unos s "watch": true ne treba korisnika: samo jednom u minuti provjerava odgovara li udaljeni API i diže uzbunu adaptera kad ne odgovara.')
ON CONFLICT (key, lang) DO UPDATE SET value = EXCLUDED.value;
