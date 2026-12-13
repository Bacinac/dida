-- The standby copy is gone: its notice's Croatian and its list of adapters that
-- stood aside have no reader any more.
DELETE FROM translations WHERE key IN (
  'The house is running from the standby machine',
  'The house is running from the standby machine. Unavailable: {names}');
DELETE FROM app_settings WHERE key = 'standby_offline';
