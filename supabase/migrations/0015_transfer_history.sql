-- Transfer history: every file move the cloud orchestrates leaves a row —
-- browser up/down, PC-to-PC relay/LAN, queued sends. In-flight progress is
-- merged live at read time; the table stores start + terminal state.

create table if not exists public.transfer_history (
  id            text primary key,              -- transfer_id (uuid)
  owner_id      uuid not null,
  name          text not null,
  src_device_id uuid,
  dst_device_id uuid,
  dst_name      text,
  mode          text not null default 'relay',  -- lan | relay | browser-up | browser-down
  status        text not null default 'active', -- starting | active | done | failed
  size          bigint not null default 0,
  received      bigint not null default 0,
  error         text,
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now()
);

create index if not exists transfer_history_owner
  on public.transfer_history (owner_id, created_at desc);
