-- Sales pipeline: stages, prospects and each prospect's activity timeline.
--
-- The stage is a column on the board and nothing else. Status, next action,
-- owner, due date and who the team is waiting on are fields on the prospect,
-- so a prospect who needs four calls and one who needs one share a pipeline.
--
-- Everything here is staff-only. Prospects carry names, emails, phone numbers
-- and parents' details, so no anonymous or athlete or university read is
-- allowed. Only admins, by their own signed-in session, see or change a row.

create table pipeline_stages (
  id          text primary key,
  name        text not null,
  position    int  not null default 0,
  created_at  timestamptz not null default now()
);

insert into pipeline_stages (id, name, position) values
  ('enquiry',    'Enquiry',             0),
  ('qualifying', 'Qualifying',          1),
  ('intake',     'Intake call',         2),
  ('founders',   'Founder intro',       3),
  ('family',     'Family conversation', 4),
  ('decision',   'Decision',            5);

create table prospects (
  id            uuid primary key default gen_random_uuid(),
  athlete_id    uuid references athletes(id) on delete set null,
  name          text not null,
  email         text,
  phone         text,
  school        text,
  current_year  text,
  parent_name   text,
  parent_email  text,
  parent_phone  text,
  source        text,
  intake        text,
  pathway       text check (pathway in ('','Premier','Elite')),
  stage         text references pipeline_stages(id) on update cascade on delete set null,
  owner         text,
  status        text,
  next_action   text,
  due           date,
  waiting       text not null default 'us' check (waiting in ('us','athlete','parent')),
  outcome       text not null default 'active' check (outcome in ('active','longterm','closed','client')),
  notes         text,
  dummy         boolean not null default false,
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now()
);
create index prospects_stage_idx   on prospects (stage);
create index prospects_outcome_idx on prospects (outcome);
create index prospects_email_idx   on prospects (lower(email));
create index prospects_athlete_idx on prospects (athlete_id);

create table prospect_activities (
  id           uuid primary key default gen_random_uuid(),
  prospect_id  uuid not null references prospects(id) on delete cascade,
  body         text not null,
  icon         text not null default 'flag',
  created_at   timestamptz not null default now()
);
create index prospect_activities_prospect_idx on prospect_activities (prospect_id, created_at desc);

-- Calls booked against a prospect: intake, founder intro, family call. Kept
-- apart from stages, so a third call does not need a third stage. Calendly
-- bookings land here keyed on the invitee, so a reschedule updates the same row.
create table prospect_meetings (
  id                    uuid primary key default gen_random_uuid(),
  prospect_id           uuid not null references prospects(id) on delete cascade,
  kind                  text not null default 'Call',
  starts_at             timestamptz,
  ends_at               timestamptz,
  join_url              text,
  status                text not null default 'scheduled' check (status in ('scheduled','held','cancelled','no_show')),
  summary               text,
  calendly_invitee_uri  text unique,
  calendly_event_uri    text,
  created_at            timestamptz not null default now()
);
create index prospect_meetings_prospect_idx on prospect_meetings (prospect_id, starts_at);

alter table pipeline_stages     enable row level security;
alter table prospects           enable row level security;
alter table prospect_activities enable row level security;
alter table prospect_meetings   enable row level security;

create policy "staff only" on pipeline_stages     for all using (is_admin()) with check (is_admin());
create policy "staff only" on prospects           for all using (is_admin()) with check (is_admin());
create policy "staff only" on prospect_activities for all using (is_admin()) with check (is_admin());
create policy "staff only" on prospect_meetings   for all using (is_admin()) with check (is_admin());
