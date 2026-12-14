-- 0017: per-user settings columns on profiles — theme + files view + sort
-- preference + the invisible-mode flag that was landing in a whitelist
-- dead-end before. All follow the account, not the browser.

alter table public.profiles
  add column if not exists hide_presence boolean not null default false,
  add column if not exists theme text not null default 'dark'
    check (theme in ('dark', 'light')),
  add column if not exists files_view text not null default 'list'
    check (files_view in ('list', 'grid')),
  add column if not exists files_sort text not null default 'name-asc'
    check (files_sort in ('name-asc', 'name-desc', 'date-new',
                          'date-old', 'size-big', 'size-small'));
