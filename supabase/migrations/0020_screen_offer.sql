-- 0020: owner-initiated screen offers.
--
-- 'request' = a viewer asked to watch (owner consents)
-- 'offer'   = the owner pushed their screen to a colleague
--             (the colleague consents, then watches)
alter table public.screen_sessions
  add column if not exists kind text not null default 'request';
