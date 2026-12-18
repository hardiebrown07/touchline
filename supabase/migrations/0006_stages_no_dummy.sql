-- Replace the placeholder pipeline stages with the team's real ones. Signed, Watchlist, Pro / Alternative, No Longer
-- Communicating and Closed are outcomes on the prospect, not board columns.
--
-- Dummy prospects are gone for good: the rows, and the column that marked them.

delete from prospects where dummy;
alter table prospects drop column dummy;

update prospects set stage = case stage
  when 'enquiry' then 'intro' when 'qualifying' then 'newintake' when 'intake' then 'second'
  when 'founders' then 'second' when 'family' then 'parent' when 'decision' then 'contract' else stage end
where stage in ('enquiry','qualifying','intake','founders','family','decision');

insert into pipeline_stages (id, name, position) values
  ('intro',     'Intro / Early Follow-Up',          0),
  ('newintake', 'New Intake / Second Call to Book', 1),
  ('second',    'Second / Next-Stage Call',         2),
  ('parent',    'Parent Call / Advanced Follow-Up', 3),
  ('board',     'Board Review',                     4),
  ('contract',  'Contract / Decision',              5)
on conflict (id) do update set name = excluded.name, position = excluded.position;

delete from pipeline_stages where id in ('enquiry','qualifying','intake','founders','family','decision');
