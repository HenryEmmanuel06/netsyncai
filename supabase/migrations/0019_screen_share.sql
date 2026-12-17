-- 0019: colleague screen sharing by consent.
--
-- A viewer asks to watch a colleague's screen; the owner sees the
-- request in their dashboard and can allow (60min window), deny, or
-- revoke mid-view. Every transition lands here so the audit trail —
-- who watched what, when, and how it ended — is queryable.

create table if not exists public.screen_sessions (
  id uuid primary key default gen_random_uuid(),
  viewer_id uuid not null,
  viewer_email text,
  owner_id uuid not null,
  device_id uuid not null,
  device_name text,
  status text not null default 'pending',
    -- pending → active | denied | expired
    -- active  → ended (viewer closed) | revoked (owner cut it) | expired
  created_at timestamptz not null default now(),
  responded_at timestamptz,
  expires_at timestamptz,
  ended_at timestamptz
);

create index if not exists screen_sessions_viewer
  on public.screen_sessions(viewer_id, status);
create index if not exists screen_sessions_owner
  on public.screen_sessions(owner_id, status);
create index if not exists screen_sessions_device
  on public.screen_sessions(device_id, status);
