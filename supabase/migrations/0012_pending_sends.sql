-- Offline send queue: a send requested while the receiver is offline
-- waits here; the cloud delivers it the moment both endpoints are online.

create table if not exists public.pending_sends (
  id             uuid primary key default gen_random_uuid(),
  owner_id       uuid not null,
  src_device_id  uuid not null,
  dst_device_id  uuid not null,
  src_path       text not null,
  name           text not null,
  transfer_id    text,                     -- set while a delivery is in flight
  status         text not null default 'queued'
                 check (status in ('queued', 'delivering', 'done', 'failed')),
  error          text,
  created_at     timestamptz not null default now(),
  delivered_at   timestamptz
);

create index if not exists pending_sends_devices
  on public.pending_sends (src_device_id, dst_device_id)
  where status = 'queued';
