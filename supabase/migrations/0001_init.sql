-- Initial schema
-- Three roles from the MVP 2.0 spec: athlete, university staff, internal admin.
-- Everything an athlete or university can see is governed by RLS, not by the client.

create extension if not exists "pgcrypto";

-- ── enums ──────────────────────────────────────────────────────────────────
create type app_role        as enum ('athlete','uni_staff','admin');
create type profile_status  as enum ('draft','pending_review','verified','rejected');
create type athlete_tier    as enum ('free','pro','elite');
create type uni_tier        as enum ('base','growth','enterprise');
create type media_provider  as enum ('youtube','vimeo','hudl','veo','link');
create type doc_kind        as enum ('transcript','passport','reference','other');

-- ── accounts ───────────────────────────────────────────────────────────────
-- One row per auth user. Role is set here, never trusted from the client.
create table profiles (
  id          uuid primary key references auth.users on delete cascade,
  role        app_role not null default 'athlete',
  full_name   text,
  email       text,
  created_at  timestamptz not null default now()
);

-- ── universities ───────────────────────────────────────────────────────────
create table universities (
  id            text primary key,                 -- slug, e.g. 'edinburgh'
  name          text not null,
  city          text,
  region        text,
  country       text,
  ukprn         text unique,                      -- links to HESA
  ror_id        text,                             -- links to Leiden
  source_url    text,                             -- the single profile page it came from
  hero_url      text,
  logo_url      text,
  mark_url      text,
  address       text,
  founded       text,
  facts         jsonb not null default '{}'::jsonb,   -- published figures, each with its source
  narrative     jsonb not null default '{}'::jsonb,   -- overview / research / facilities prose
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now()
);

-- Staff-maintained, deliberately separate from the scraped facts above.
create table sports_programmes (
  id            uuid primary key default gen_random_uuid(),
  university_id text not null references universities on delete cascade,
  key           text not null,
  name          text not null,
  league        text,
  standard      text,
  coach         text,
  facilities    text,
  blurb         text,
  unique (university_id, key)
);

-- Imported from HESA Discover Uni. Undergraduate only; the dataset has no PG.
create table courses (
  id            bigserial primary key,
  university_id text not null references universities on delete cascade,
  title         text not null,
  award         text,
  level         text not null default 'ug',
  mode          text,
  url           text,
  source        text not null default 'HESA Discover Uni',
  unique (university_id, title, award, mode)
);

-- ── athletes ───────────────────────────────────────────────────────────────
create table athletes (
  id            uuid primary key default gen_random_uuid(),
  user_id       uuid unique references auth.users on delete set null,
  status        profile_status not null default 'draft',
  tier          athlete_tier not null default 'free',
  name          text not null,
  sport         text,
  position      text,
  jersey        text,
  school        text,
  team          text,
  division      text,
  conference    text,
  height        text,
  hometown      text,
  major         text,                             -- null when the roster does not publish it
  gpa           numeric(3,2) check (gpa is null or (gpa >= 0 and gpa <= 4)),
  grad_year     int,
  seeking_level text,
  seeking_region text,
  photo_url     text,
  edu_email     text,                             -- .edu claim, the ownership check
  edu_verified_at timestamptz,
  stats         jsonb not null default '{}'::jsonb,   -- headline strip + career + totals
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now()
);

-- One row per roster URL. Several per athlete when they have transferred:
-- this is what makes the same person one profile instead of two.
create table rosters (
  id            uuid primary key default gen_random_uuid(),
  athlete_id    uuid not null references athletes on delete cascade,
  url           text not null unique,             -- the anti-duplicate constraint
  school        text,
  season_from   int,
  season_to     int,
  payload       jsonb not null default '{}'::jsonb,
  imported_at   timestamptz not null default now()
);

create table media (
  id          uuid primary key default gen_random_uuid(),
  athlete_id  uuid not null references athletes on delete cascade,
  provider    media_provider not null,
  url         text not null,
  added_at    timestamptz not null default now()
);

-- Gated vault. Files live in Storage; only the pointer is here.
create table documents (
  id          uuid primary key default gen_random_uuid(),
  athlete_id  uuid not null references athletes on delete cascade,
  kind        doc_kind not null,
  storage_path text not null,
  uploaded_at timestamptz not null default now()
);

-- ── university side ────────────────────────────────────────────────────────
create table uni_accounts (
  university_id text primary key references universities on delete cascade,
  tier          uni_tier not null default 'base',
  seats         int not null default 1,
  monthly_message_cap int not null default 15,
  renews_at     date
);

create table uni_staff (
  id            uuid primary key default gen_random_uuid(),
  user_id       uuid not null references auth.users on delete cascade,
  university_id text not null references universities on delete cascade,
  job_title     text,
  unique (user_id, university_id)
);

-- ── interest and messaging ─────────────────────────────────────────────────
create table likes (
  athlete_id    uuid not null references athletes on delete cascade,
  university_id text not null references universities on delete cascade,
  created_at    timestamptz not null default now(),
  primary key (athlete_id, university_id)
);

create table threads (
  id            uuid primary key default gen_random_uuid(),
  athlete_id    uuid not null references athletes on delete cascade,
  university_id text not null references universities on delete cascade,
  opened_by     app_role not null,
  created_at    timestamptz not null default now(),
  unique (athlete_id, university_id)
);

create table messages (
  id          uuid primary key default gen_random_uuid(),
  thread_id   uuid not null references threads on delete cascade,
  sender      app_role not null,
  sender_id   uuid references auth.users on delete set null,
  body        text not null,
  sent_at     timestamptz not null default now()
);

-- Nothing reaches the public directory without a human approving it.
create table verification_queue (
  athlete_id  uuid primary key references athletes on delete cascade,
  submitted_at timestamptz not null default now(),
  reviewed_by uuid references auth.users on delete set null,
  reviewed_at timestamptz,
  decision    profile_status,
  note        text
);

create index on athletes (status);
create index on athletes (sport, division);
create index on courses (university_id);
create index on messages (thread_id, sent_at);
create index on rosters (athlete_id);
