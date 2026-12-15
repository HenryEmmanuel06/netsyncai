-- 0018: transfer rows are visible to BOTH endpoints — the receiver sees
-- incoming transfers in their Transfers page too. dst_owner_id records
-- the receiving device's account; src_name survives cross-account
-- lookups the receiver can't do themselves.

alter table public.transfer_history
  add column if not exists dst_owner_id uuid,
  add column if not exists src_name text;
