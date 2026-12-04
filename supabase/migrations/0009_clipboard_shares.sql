-- Clipboard sharing: let a user grant another account access to their
-- whole clipboard — 'viewer' can read + copy, 'editor' can also add,
-- edit, pin and delete items.

create table if not exists public.clipboard_shares (
  id              uuid primary key default gen_random_uuid(),
  owner_id        uuid not null references public.profiles(id) on delete cascade,
  subject_user_id uuid not null references public.profiles(id) on delete cascade,
  access          text not null default 'viewer'
                  check (access in ('viewer', 'editor')),
  created_at      timestamptz not null default now(),
  unique (owner_id, subject_user_id)
);

create index if not exists clipboard_shares_owner_idx
  on public.clipboard_shares (owner_id);
create index if not exists clipboard_shares_subject_idx
  on public.clipboard_shares (subject_user_id);
