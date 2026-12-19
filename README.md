# Touchline

A recruitment CRM that helps a small agency move US college footballers into UK university programmes.

![Touchline](docs/screenshot.png)

## What it does

Touchline is the staff console for a sports-recruitment agency. Staff track every lead through a sales pipeline, from first call to signed contract, and see where the business stands on a dashboard. Each player has a profile built from their college roster page, and a directory of Scottish universities holds the figures and course lists staff need when matching a player to a programme.

This repository is a sanitised demo of a system I built for a real agency, which uses the production version day to day. The client's name, branding and data have been removed. Every athlete and lead in the demo is fictional, and the player headshots are generated images of people who do not exist. The university figures and course lists are real public data from HESA.

The demo opens straight into the staff console with no sign-in. Production requires a staff account. Changes are saved in your own browser and can be cleared with "Reset demo".

## How it works

**Front end.** The whole interface is one `index.html`: plain JavaScript, a hash router and a single `render()` that rebuilds the current view from a state object. It started as a clickable prototype for the client and grew from there. Keeping it in one file meant it could be shown to the client from day one with no build step. That trade-off has not aged well at this size, as described under Status.

**Data and auth.** Production runs on Supabase (Postgres and Auth). Row level security keeps leads, notes and meetings visible only to accounts whose profile has the admin role, checked by an `is_admin()` function so a user cannot promote themselves. The schema and its history are in `supabase/migrations`.

**Writes.** Pipeline changes go straight to Supabase with the staff member's session. Athlete and university records go through `api/db.py`, a small server-side proxy that holds the service key. It checks the caller's Supabase token and admin role, then only accepts an allow-listed set of tables and columns. An early version accepted any caller, and fixing that is why the check exists. The pipeline sync is diff-based: the client remembers the last row it saw from the server and only pushes what changed, so two people editing different cards do not overwrite each other.

**Roster importer** (`api/import.py`). Staff paste a player's college roster link and the importer builds the profile: bio, headshot, division and season-by-season stats. This was the hardest part to get reliable, because colleges use at least three different website platforms:

- Sidearm sites have a stats endpoint. PrestoSports and WMT pages are parsed from their HTML stats tables, and WMT's career stats come from a separate stats site.
- Old-style and shortened links are followed through their redirects before parsing.
- Some PrestoSports mirror domains refuse server requests. The importer then looks up the school's own athletics domain in the NCAA member directory and retries there.
- A headshot is only accepted if its file name carries the player's surname. One school's page matched a teammate's photo on first name alone.
- Some image CDNs refuse to be embedded on another site. The importer resolves those to a loadable copy, and the UI falls back to initials if a photo still fails.
- Division comes from the NCAA directory, matched on the athletics domain. Non-NCAA schools are read from their own page (a link to U SPORTS or NJCAA, for example). Anything the page does not publish, such as GPA, is left blank rather than guessed.

When an athlete has transferred, staff add one link per school. The seasons are merged, and the same season reported by two sites in different formats is only counted once.

**Calendly sync** (`api/calendly.py`). Bookings on the agency's Calendly account become pipeline activity. The client's API token had no webhook permission, so the sync polls instead: when staff open the console, at most every ten minutes, and once a day by cron. Each run only re-reads bookings whose `updated_at` has changed. Invitees are matched to leads by email, phone, then name, including a cautious nickname rule (Ben and Benjamin) that refuses a match if the colleges disagree. Booking answers only fill fields that are still empty. New leads are only created for bookings made after the sync was switched on, so a year of old calls did not flood the board.

**University directory.** `scripts/` turns HESA open data into the directory: student numbers, international share, and course-level outcomes from Discover Uni, weighted by course population. Course lists run to over 3,000 rows, past PostgREST's 1,000-row response cap, so reads are paged explicitly.

**Demo mode** (`demo/backend.js`). The demo has no database. A small stand-in implements the part of the supabase-js client the app uses (select, filters, ordering, paging, insert, upsert, update and delete, with a fixed staff session in place of auth), plus the two write endpoints. It serves `demo/seed.json` and generates fictional athletes, leads and calls dated relative to today. `index.html` runs unchanged against it.

## Stack

- HTML, CSS and vanilla JavaScript, no framework or build step
- Python serverless functions on Vercel (roster importer, write proxy, Calendly sync)
- Supabase: Postgres, row level security, Auth
- Calendly API
- HESA and Discover Uni open data, NCAA member directory
- Demo hosted on GitHub Pages, with the importer function on Vercel. Production runs entirely on Vercel

## Running it locally

The demo needs only a static server:

```bash
python3 -m http.server 8000
```

Then open http://localhost:8000. The roster importer is a Python function, so to try it locally run the project through the Vercel CLI instead:

```bash
npm install -g vercel
vercel dev
```

To run against a real database instead of the demo backend:

1. Create a Supabase project and apply the files in `supabase/migrations` in order.
2. In `index.html`, set `SB_URL` and `SB_ANON`, and replace the `demo/backend.js` script tag with `https://cdn.jsdelivr.net/npm/@supabase/supabase-js@2/dist/umd/supabase.js`.
3. Set the server variables listed in `.env.example` in Vercel.
4. Give a staff account the `admin` role in the `profiles` table.

## Status

Demo build, live at https://hardiebrown07.github.io/touchline/. The production version is private and in use by the client.

Known limitations:

- The front end is a single file of about 320 KB. Splitting it into modules, with a build step, is the next piece of work.
- There are no automated tests. The importer was checked by hand against around 60 real roster pages across the three platforms.
- The athlete and university portals are only partly built. Their code is in `index.html`, but they are not routed, so the staff console is the only part you can open.
- Calendly is polled rather than pushed. Webhooks need a token with the webhook permission.
