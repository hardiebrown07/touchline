-- Staff choose which universities athletes can see. Hidden ones stay in the
-- staff console with all their data; only the athlete-facing directory skips them.
alter table universities add column visible boolean not null default true;
