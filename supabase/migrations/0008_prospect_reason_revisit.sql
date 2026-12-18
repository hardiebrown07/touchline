-- Why a prospect left the live pipeline, and when to look at them again.
alter table public.prospects add column if not exists reason text;
alter table public.prospects add column if not exists revisit_on date;
