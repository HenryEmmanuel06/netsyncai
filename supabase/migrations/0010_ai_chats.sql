-- AI assistant conversations — replaces browser localStorage so chats
-- follow the account across devices. `id` is client-generated (uuid);
-- messages/html/chips are opaque blobs shaped by the frontend.

create table if not exists public.ai_chats (
  id         text not null,
  user_id    uuid not null references public.profiles(id) on delete cascade,
  title      text not null default '',
  at         bigint,
  messages   jsonb not null default '[]'::jsonb,
  html       text not null default '',
  chips      jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key (user_id, id)
);

create index if not exists ai_chats_user_idx
  on public.ai_chats (user_id, updated_at desc);
