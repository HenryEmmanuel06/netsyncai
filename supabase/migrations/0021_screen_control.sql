-- Remote-control consent inside a screen session.
-- 'none' = never asked, 'pending' = viewer asked, owner hasn't answered,
-- 'granted' = input events may be injected, 'denied' = owner refused.
alter table screen_sessions
  add column if not exists control text not null default 'none';

alter table screen_sessions
  drop constraint if exists screen_sessions_control_check;
alter table screen_sessions
  add constraint screen_sessions_control_check
  check (control in ('none', 'pending', 'granted', 'denied'));
