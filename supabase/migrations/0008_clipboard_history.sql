-- Clipboard history: the single-slot row becomes a list of items the
-- user can pin, edit, copy and delete — so drop the one-row-per-user
-- constraint and add a pinned flag (pinned rows sort first).

alter table public.shared_clipboard
  drop constraint if exists shared_clipboard_user_id_key;

alter table public.shared_clipboard
  add column if not exists pinned boolean not null default false;

create index if not exists shared_clipboard_user_idx
  on public.shared_clipboard (user_id);
