-- 0022: staged "web sends" — file sharing between phones/browsers where
-- no desktop agent can run. The sender's bytes live on the cloud under
-- staged/<id> until the recipient downloads (or the row expires).
-- A browser can also register itself as a platform='web' device so it
-- appears as a named send target ("henry's iPhone").

alter table public.devices
  add column if not exists web_client_id text;

create unique index if not exists devices_web_client_uniq
  on public.devices (owner_id, web_client_id)
  where web_client_id is not null;

create table if not exists public.web_sends (
  id            uuid primary key default gen_random_uuid(),
  from_user     uuid not null references public.profiles(id),
  to_user       uuid not null references public.profiles(id),
  to_device_id  uuid,
  name          text not null,
  size          bigint not null default 0,
  sha256        text,
  status        text not null default 'waiting',  -- waiting|delivered|expired
  created_at    timestamptz not null default now(),
  delivered_at  timestamptz,
  expires_at    timestamptz
);

alter table public.web_sends
  drop constraint if exists web_sends_status_check;
alter table public.web_sends
  add constraint web_sends_status_check
  check (status in ('waiting', 'delivered', 'expired'));

create index if not exists web_sends_to_user_idx   on public.web_sends (to_user);
create index if not exists web_sends_from_user_idx on public.web_sends (from_user);
