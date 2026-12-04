-- Shared clipboard: one live slot per user — paste on one device,
-- copy from any other device where the same account is signed in.

create table if not exists public.shared_clipboard (
  id         uuid primary key default gen_random_uuid(),
  user_id    uuid not null references public.profiles(id) on delete cascade,
  content    text not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (user_id)
);

-- updated_at kept fresh by an explicit update; also stamp it via trigger
-- for any path that forgets.
create or replace function public.touch_shared_clipboard()
returns trigger language plpgsql as $$
begin
  new.updated_at := now();
  return new;
end $$;

drop trigger if exists shared_clipboard_touch on public.shared_clipboard;
create trigger shared_clipboard_touch
  before update on public.shared_clipboard
  for each row execute function public.touch_shared_clipboard();
