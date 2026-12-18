-- Row level security. The client is never trusted: what an athlete or a
-- university can see is decided here, in the database.

create or replace function auth_role() returns app_role
language sql stable security definer set search_path = public as $$
  select role from profiles where id = auth.uid()
$$;

create or replace function is_admin() returns boolean
language sql stable as $$ select auth_role() = 'admin' $$;

create or replace function my_athlete_id() returns uuid
language sql stable security definer set search_path = public as $$
  select id from athletes where user_id = auth.uid()
$$;

create or replace function staffs(uni text) returns boolean
language sql stable security definer set search_path = public as $$
  select exists (select 1 from uni_staff where user_id = auth.uid() and university_id = uni)
$$;

alter table profiles            enable row level security;
alter table universities        enable row level security;
alter table sports_programmes   enable row level security;
alter table courses             enable row level security;
alter table athletes            enable row level security;
alter table rosters             enable row level security;
alter table media               enable row level security;
alter table documents           enable row level security;
alter table uni_accounts        enable row level security;
alter table uni_staff           enable row level security;
alter table likes               enable row level security;
alter table threads             enable row level security;
alter table messages            enable row level security;
alter table verification_queue  enable row level security;

-- Own profile row only.
create policy "own profile" on profiles for select using (id = auth.uid() or is_admin());

-- University data is public reference data. Only admins write it.
create policy "unis readable"  on universities      for select using (true);
create policy "unis admin"     on universities      for all    using (is_admin()) with check (is_admin());
create policy "progs readable" on sports_programmes for select using (true);
create policy "progs admin"    on sports_programmes for all    using (is_admin()) with check (is_admin());
create policy "courses readable" on courses         for select using (true);
create policy "courses admin"  on courses           for all    using (is_admin()) with check (is_admin());

-- An athlete sees their own record at any status. Everyone else sees only
-- verified ones, which is the admin gate doing its job.
create policy "athletes read" on athletes for select
  using (status = 'verified' or user_id = auth.uid() or is_admin());
create policy "athlete edits own" on athletes for update
  using (user_id = auth.uid() or is_admin()) with check (user_id = auth.uid() or is_admin());
create policy "admin writes athletes" on athletes for all
  using (is_admin()) with check (is_admin());

create policy "rosters follow athlete" on rosters for select
  using (is_admin() or athlete_id = my_athlete_id()
         or exists (select 1 from athletes a where a.id = athlete_id and a.status = 'verified'));
create policy "rosters own" on rosters for all
  using (is_admin() or athlete_id = my_athlete_id())
  with check (is_admin() or athlete_id = my_athlete_id());

create policy "media follow athlete" on media for select
  using (is_admin() or athlete_id = my_athlete_id()
         or exists (select 1 from athletes a where a.id = athlete_id and a.status = 'verified'));
create policy "media own" on media for all
  using (is_admin() or athlete_id = my_athlete_id())
  with check (is_admin() or athlete_id = my_athlete_id());

-- Documents are the sensitive ones: the athlete and admins, nobody else.
-- University staff never read the vault directly.
create policy "documents private" on documents for all
  using (is_admin() or athlete_id = my_athlete_id())
  with check (is_admin() or athlete_id = my_athlete_id());

create policy "uni accounts" on uni_accounts for select using (is_admin() or staffs(university_id));
create policy "uni accounts admin" on uni_accounts for all using (is_admin()) with check (is_admin());
create policy "staff visible to own uni" on uni_staff for select
  using (is_admin() or staffs(university_id));
create policy "staff admin" on uni_staff for all using (is_admin()) with check (is_admin());

-- The transparency loop: an athlete sees who they liked, a university sees
-- who liked them, and neither sees anyone else's.
create policy "likes visible" on likes for select
  using (is_admin() or athlete_id = my_athlete_id() or staffs(university_id));
create policy "athlete likes" on likes for all
  using (athlete_id = my_athlete_id()) with check (athlete_id = my_athlete_id());

create policy "threads visible" on threads for select
  using (is_admin() or athlete_id = my_athlete_id() or staffs(university_id));
create policy "staff open threads" on threads for insert
  with check (staffs(university_id) and opened_by = 'uni_staff');
-- Athletes may only start a conversation on the Elite tier. This is the paywall,
-- enforced in the database rather than by hiding a button.
create policy "elite athletes open threads" on threads for insert
  with check (athlete_id = my_athlete_id() and opened_by = 'athlete'
              and exists (select 1 from athletes a where a.id = athlete_id and a.tier = 'elite'));

create policy "messages in own threads" on messages for select
  using (exists (select 1 from threads t where t.id = thread_id
                 and (is_admin() or t.athlete_id = my_athlete_id() or staffs(t.university_id))));
create policy "reply in own threads" on messages for insert
  with check (exists (select 1 from threads t where t.id = thread_id
                      and (t.athlete_id = my_athlete_id() or staffs(t.university_id))));

create policy "queue admin" on verification_queue for all using (is_admin()) with check (is_admin());
create policy "queue own" on verification_queue for select using (athlete_id = my_athlete_id());
