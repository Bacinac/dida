-- 0104_alerts_core_heating_baba.sql
-- Four faults that reached nobody.
--
-- service_down: engine, automation or journal stopped. Docker marks such a
-- container `unhealthy` and leaves it running — `restart: unless-stopped` only
-- revives one that exited — so a wedged automation meant heating, lights and
-- announcements without control and no word to anyone. Each answers
-- `dida.alive.<service>` with the age of its health marker; 90 s rides out the
-- restart a deploy makes.
--
-- heating_fault: a heated room in `valve_error`, `stale` or `no_sensor`, a boiler
-- that reports no state, or settings the controller cannot decode. On 22. 11. a
-- room sat in valve_error for days with 120 ERROR lines in the log and nothing in
-- alert_history. 15 minutes: a head that misses one write and takes the resend is
-- not a fault.
--
-- baba_health: a BABA install's watchdog gave up or stopped, its backup failed or
-- is overdue, or the install stopped sending its health snapshot. BABA judges
-- each with its own window, so a minute here only absorbs a reconnect.
--
-- lens_obstructed: BABA's tracker sees something hanging on a lens (a leaf, a
-- spider on its thread — the patio camera read it as a person for two days).
-- Someone has to go and clean it, so it pushes.
INSERT INTO alert_rules (key, severity, threshold, hold_s, enabled) VALUES
    ('service_down',    'critical', NULL,  90, true),
    ('heating_fault',   'critical', NULL, 900, true),
    ('baba_health',     'critical', NULL,  60, true),
    ('lens_obstructed', 'critical', NULL,  60, true)
ON CONFLICT (key) DO NOTHING;

-- The BABA mirror's new descriptors and the states BABA reports for its safety
-- nets. `off` and `none` stay untranslated: they are shared with every other text
-- sensor, and a word chosen for a watchdog would relabel them all.
INSERT INTO translations (key, lang, value) VALUES
    ('Lens obstructed',  'hr', 'Leća zaklonjena'),
    ('Service watchdog', 'hr', 'Nadzor servisa'),
    ('Backup',           'hr', 'Sigurnosna kopija'),
    ('restarting',       'hr', 'ponovno pokreće'),
    ('gave_up',          'hr', 'odustao'),
    ('stale',            'hr', 'zastarjelo'),
    ('failed',           'hr', 'neuspjelo'),
    ('overdue',          'hr', 'kasni')
ON CONFLICT (key, lang) DO NOTHING;
