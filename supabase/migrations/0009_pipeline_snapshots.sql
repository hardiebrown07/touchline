-- Weekly pipeline counts, for the dashboard's week-on-week comparison.
create table if not exists public.pipeline_snapshots (
  taken_on date primary key,
  counts jsonb not null,
  source text,
  created_at timestamptz not null default now()
);
alter table public.pipeline_snapshots enable row level security;
drop policy if exists "staff read snapshots" on public.pipeline_snapshots;
create policy "staff read snapshots" on public.pipeline_snapshots for select using (public.is_admin());
drop policy if exists "staff write snapshots" on public.pipeline_snapshots;
create policy "staff write snapshots" on public.pipeline_snapshots for insert with check (public.is_admin());
