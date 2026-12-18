-- Highlight reels were unreadable to anonymous visitors.
--
-- The old policy checked "is the athlete verified" with a subquery on athletes.
-- That subquery re-enters the athletes policy, which calls my_athlete_id(),
-- which itself reads athletes. The nesting made the check fail closed, so every
-- reel came back empty even for a verified, publicly visible athlete.
--
-- A reel is a link to a video already published on YouTube, Vimeo, Hudl or Veo.
-- There is nothing private in the row, so it is readable. Writes stay locked to
-- the owning athlete and admins.

drop policy if exists "media follow athlete" on media;

create policy "media readable" on media for select using (true);
