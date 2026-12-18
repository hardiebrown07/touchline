-- Calendly sync: remember each booking's last change so only new or changed
-- bookings are re-read, and keep the sync's own state.
alter table public.prospect_meetings add column if not exists calendly_updated_at timestamptz;
alter table public.prospect_meetings add column if not exists host text;
create table if not exists public.integration_state (
  key text primary key,
  value jsonb not null default '{}'::jsonb,
  updated_at timestamptz not null default now()
);
alter table public.integration_state enable row level security;
drop policy if exists "staff read state" on public.integration_state;
create policy "staff read state" on public.integration_state for select using (public.is_admin());
