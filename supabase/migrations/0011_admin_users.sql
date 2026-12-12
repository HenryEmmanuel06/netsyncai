-- Admin accounts: email-keyed so a seed row works even before the
-- account signs up — the JWT's email claim is the lookup key.

create table if not exists public.admin_users (
  email      text primary key,
  role       text not null default 'admin' check (role in ('admin')),
  created_at timestamptz not null default now()
);

-- first admin
insert into public.admin_users (email, role)
values ('ebongemmanuel197@gmail.com', 'admin')
on conflict (email) do nothing;
