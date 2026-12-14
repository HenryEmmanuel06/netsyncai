-- Public share links: the owner mints a link for a file; anyone holding
-- it (no account needed) can download through the relay while the link
-- is live — optional password, always an expiry.

create table if not exists public.share_links (
  id            uuid primary key default gen_random_uuid(),
  owner_id      uuid not null,
  device_id     uuid not null,
  path          text not null,
  password_hash text,                        -- sha256 hex; null = no password
  expires_at    timestamptz not null,
  downloads     int not null default 0,
  created_at    timestamptz not null default now()
);

create index if not exists share_links_owner on public.share_links (owner_id);
