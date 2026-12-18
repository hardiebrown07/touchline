-- Archiving hides a prospect from the board without losing their record or
-- history. Permanent deletion stays available, but is no longer the default.
alter table prospects add column archived_at timestamptz;
create index prospects_archived_idx on prospects (archived_at);
