-- Two small extensions:
--   pending_sends.dst_path  — queued sends can target a shared folder on
--                             a colleague's device (not just Downloads on
--                             one of the user's own machines)
--   share_links.one_time    — the link dies after its first download

alter table public.pending_sends
  add column if not exists dst_path text;

alter table public.share_links
  add column if not exists one_time boolean not null default false;
