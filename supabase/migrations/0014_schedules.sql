-- Scheduled AI automations: the plan is validated once at creation time
-- and replayed by the coordinator on every interval.

create table if not exists public.schedules (
  id               uuid primary key default gen_random_uuid(),
  owner_id         uuid not null,
  prompt           text not null,
  plan             jsonb not null,                -- validated plan steps
  interval_minutes int not null check (interval_minutes >= 15),
  enabled          boolean not null default true,
  next_run_at      timestamptz not null,
  last_run_at      timestamptz,
  last_result      text,
  created_at       timestamptz not null default now()
);

create index if not exists schedules_due
  on public.schedules (next_run_at) where enabled;
