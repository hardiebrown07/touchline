"""Calendly -> pipeline sync (Vercel Python serverless function).

GET /api/calendly            run a sync (staff session token, or the Vercel cron secret)

Calendly's token has no webhook scope, so the site checks Calendly instead of
being told: whenever staff open the pipeline (throttled in the browser) and
once a day by cron.

For every booking:
  * match the invitee to a prospect by email, then phone, then full name
  * fill only the prospect fields that are still empty (never overwrite what
    staff have confirmed): phone, school, current year, parent details
  * record the call in prospect_meetings and log it on the timeline
  * a booking from someone not in the pipeline creates a new, unassigned
    prospect (calls have several hosts, so the team picks the owner), but
    only for bookings made after the sync was switched on, so a year of old
    evaluation calls doesn't flood the board

Only new or changed bookings are re-read, using each event's updated_at.
"""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler

try:
    from zoneinfo import ZoneInfo
    LONDON = ZoneInfo("Europe/London")
except Exception:  # pragma: no cover
    LONDON = timezone.utc

SUPABASE_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
CAL_TOKEN = os.environ.get("CALENDLY_TOKEN", "")
CRON_SECRET = os.environ.get("CRON_SECRET", "")
CAL = "https://api.calendly.com"

# Calendly host display name -> pipeline owner. Set per deployment.
HOSTS = {k.strip().lower(): v.strip() for k, v in (p.split(":") for p in os.environ.get("CALENDLY_HOSTS", "").split(",") if ":" in p)}
INTAKE = re.compile(r"discovery|evaluation|introduction|intake|follow-up|combine", re.I)
YEARS = ["Pre-College", "Freshman", "Sophomore", "Junior", "Senior", "Grad Student", "Graduated"]


# ------------------------------------------------------------------ http ---
def sb(method, path, body=None, prefer="return=representation"):
    req = urllib.request.Request(
        SUPABASE_URL + "/rest/v1" + path,
        data=json.dumps(body).encode() if body is not None else None, method=method,
        headers={"apikey": SERVICE_KEY, "Authorization": "Bearer " + SERVICE_KEY,
                 "Content-Type": "application/json", "Prefer": prefer})
    with urllib.request.urlopen(req, timeout=20) as r:
        raw = r.read().decode() or "[]"
        return json.loads(raw)


def cal(url, **q):
    if not url.startswith("http"):
        url = CAL + url
    if q:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(q)
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + CAL_TOKEN,
                                               "User-Agent": "Touchline/1.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())


def staff_ok(auth_header):
    tok = (auth_header or "").replace("Bearer ", "", 1).strip()
    if CRON_SECRET and tok == CRON_SECRET:
        return True
    if tok.count(".") != 2:
        return False
    try:
        req = urllib.request.Request(SUPABASE_URL + "/auth/v1/user",
                                     headers={"apikey": SERVICE_KEY, "Authorization": "Bearer " + tok})
        with urllib.request.urlopen(req, timeout=10) as r:
            uid = json.loads(r.read().decode() or "{}").get("id")
        rows = sb("GET", f"/profiles?id=eq.{uid}&select=role")
        return bool(rows) and rows[0].get("role") == "admin"
    except Exception:
        return False


# --------------------------------------------------------------- helpers ---
def norm_name(s):
    return re.sub(r"[^a-z]", "", (s or "").lower())


def digits(s):
    d = re.sub(r"\D", "", s or "")
    return d[-10:] if len(d) >= 10 else d


def when(iso):
    t = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(LONDON)
    return t.strftime("%a %-d %b %Y, %H:%M")


def kind_of(name):
    n = re.sub(r"^.*\|\s*", "", name or "").strip()
    return n or "Call"


def answers(inv):
    out = {}
    for qa in inv.get("questions_and_answers") or []:
        q, a = (qa.get("question") or "").lower(), (qa.get("answer") or "").strip()
        if not a:
            continue
        if q.startswith("phone"):
            out["phone"] = a
        elif "college" in q or "university" in q:
            out["school"] = a
        elif "current year" in q:
            out["current_year"] = next((y for y in YEARS if y.lower() == a.lower()), None)
        elif "parent" in q and "email" in q:
            out["parent_email"] = a
        elif "parent" in q and "phone" in q:
            out["parent_phone"] = a
        elif "parent" in q:
            out["parent_name"] = a
        elif "summary" in q or "background" in q or "anything" in q:
            out["_note"] = a
    return {k: v for k, v in out.items() if v}


def nickname_match(full, school, prospects):
    """'Benjamin Kane' booking, 'Ben Kane' in the pipeline: same surname, first
    names share their first three letters, exactly one such prospect, and the
    booking's college doesn't contradict the prospect's school."""
    parts = (full or "").split()
    if len(parts) < 2:
        return None
    first, last = norm_name(parts[0]), norm_name(parts[-1])
    cands = []
    for p in prospects:
        pp = (p.get("name") or "").split()
        if len(pp) < 2 or norm_name(pp[-1]) != last:
            continue
        f2 = norm_name(pp[0])
        if len(first) >= 3 and len(f2) >= 3 and first[:3] == f2[:3]:
            cands.append(p)
    if len(cands) != 1:
        return None
    p = cands[0]
    if school and p.get("school"):
        a, b = set(re.findall(r"[a-z]{4,}", school.lower())), set(re.findall(r"[a-z]{4,}", p["school"].lower()))
        if a and b and not (a & b):
            return None
    return p


def host_of(ev):
    for m in ev.get("event_memberships") or []:
        o = HOSTS.get((m.get("user_name") or "").lower())
        if o:
            return o
    return None


def meeting_status(ev, inv, now):
    if ev.get("status") == "canceled" or inv.get("status") == "canceled":
        return "cancelled"
    if (inv.get("no_show") or {}).get("uri"):
        return "no_show"
    end = datetime.fromisoformat(ev["end_time"].replace("Z", "+00:00"))
    return "held" if end < now else "scheduled"


# ------------------------------------------------------------------ sync ---
def sync():
    now = datetime.now(timezone.utc)
    me = cal("/users/me")["resource"]
    org = me["current_organization"]

    st_rows = sb("GET", "/integration_state?key=eq.calendly&select=value")
    state = st_rows[0]["value"] if st_rows else {}
    if not state.get("create_from"):
        state["create_from"] = now.isoformat()

    # every booking in the last ~13 months and the next 6 (two pages today)
    events, url = [], None
    params = dict(organization=org, count=100, sort="start_time:desc",
                  min_start_time=(now - timedelta(days=400)).isoformat(),
                  max_start_time=(now + timedelta(days=180)).isoformat())
    page = cal("/scheduled_events", **params)
    while True:
        events += page.get("collection", [])
        url = (page.get("pagination") or {}).get("next_page")
        if not url:
            break
        page = cal(url)

    known = {m["calendly_event_uri"]: m for m in
             sb("GET", "/prospect_meetings?select=id,calendly_event_uri,calendly_invitee_uri,calendly_updated_at,status,prospect_id&calendly_event_uri=not.is.null")}

    seen = state.get("seen") or {}   # bookings already read that matched no one

    def changed(ev):
        k = known.get(ev["uri"])
        if not k and seen.get(ev["uri"]) == ev["updated_at"]:
            return False
        if not k or not k.get("calendly_updated_at"):
            return True
        if meeting_status(ev, {}, now) == "held" and k.get("status") == "scheduled":
            return True  # the call has happened since we last looked
        return datetime.fromisoformat(ev["updated_at"].replace("Z", "+00:00")) > \
            datetime.fromisoformat(k["calendly_updated_at"].replace("Z", "+00:00"))

    todo = [e for e in events if changed(e)]
    with ThreadPoolExecutor(8) as ex:
        invs = list(ex.map(lambda e: cal(e["uri"] + "/invitees", count=50).get("collection", []), todo))

    prospects = sb("GET", "/prospects?select=id,name,email,phone,school,current_year,parent_name,parent_email,parent_phone,owner,notes,source")
    by_email = {p["email"].lower(): p for p in prospects if p.get("email")}
    by_phone = {digits(p["phone"]): p for p in prospects if digits(p.get("phone"))}
    by_name = {}
    for p in prospects:
        by_name.setdefault(norm_name(p["name"]), []).append(p)

    stats = {"events": len(events), "checked": len(todo), "matched": 0, "created": 0,
             "meetings": 0, "fields_filled": 0, "skipped_unknown": 0}
    acts, meetings = [], []
    create_from = datetime.fromisoformat(state["create_from"])

    for ev, inv_list in zip(todo, invs):
        for inv in inv_list:
            a = answers(inv)
            email = (inv.get("email") or "").lower()
            p = by_email.get(email) or (by_phone.get(digits(a.get("phone"))) if digits(a.get("phone")) else None)
            if not p:
                hits = by_name.get(norm_name(inv.get("name")), [])
                p = hits[0] if len(hits) == 1 else None
            if not p:
                p = nickname_match(inv.get("name"), a.get("school"), prospects)
            status = meeting_status(ev, inv, now)
            if not p:
                made = datetime.fromisoformat(inv["created_at"].replace("Z", "+00:00"))
                if made < create_from or not INTAKE.search(ev.get("name") or "") or status == "cancelled":
                    stats["skipped_unknown"] += 1
                    seen[ev["uri"]] = ev["updated_at"]
                    continue
                row = {"name": inv.get("name") or email, "email": email or None, "source": "Calendly",
                       "stage": "intro", "outcome": "active", "waiting": "us", "owner": None,  # calls are shared: the team picks an owner
                       "status": "Booked " + kind_of(ev.get("name")),
                       "next_action": "Call " + when(ev["start_time"]),
                       **{k: v for k, v in a.items() if not k.startswith("_")}}
                if a.get("_note"):
                    row["notes"] = a["_note"]
                p = sb("POST", "/prospects", row)[0]
                prospects.append(p)
                by_email[email] = p
                by_name.setdefault(norm_name(p["name"]), []).append(p)
                acts.append({"prospect_id": p["id"], "icon": "user",
                             "body": f"Added from a Calendly booking ({kind_of(ev.get('name'))})"})
                stats["created"] += 1
            else:
                stats["matched"] += 1
                fill = {k: v for k, v in a.items() if not k.startswith("_") and not p.get(k)}
                if email and not p.get("email"):
                    fill["email"] = email
                if a.get("_note") and not p.get("notes"):
                    fill["notes"] = a["_note"]
                if fill:
                    sb("PATCH", f"/prospects?id=eq.{p['id']}", fill, prefer="return=minimal")
                    p.update(fill)
                    stats["fields_filled"] += len(fill)
                    acts.append({"prospect_id": p["id"], "icon": "check",
                                 "body": "Filled from Calendly: " + ", ".join(k.replace("_", " ") for k in fill)})

            prev = known.get(ev["uri"])
            label = kind_of(ev.get("name"))
            if not prev:
                acts.append({"prospect_id": p["id"], "icon": "mail" if status != "cancelled" else "flag",
                             "body": (f"Calendly: <b>{label}</b> booked for {when(ev['start_time'])}"
                                      if status != "cancelled" else f"Calendly: <b>{label}</b> on {when(ev['start_time'])} was cancelled")})
            elif prev.get("status") != status and status in ("cancelled", "no_show", "held"):
                acts.append({"prospect_id": p["id"], "icon": "flag",
                             "body": f"Calendly: <b>{label}</b> on {when(ev['start_time'])} "
                                     + {"cancelled": "was cancelled", "no_show": "marked as a no-show", "held": "took place"}[status]})
            meetings.append({"prospect_id": p["id"], "kind": label, "starts_at": ev["start_time"],
                             "ends_at": ev["end_time"], "status": status, "host": host_of(ev),
                             "join_url": (ev.get("location") or {}).get("join_url"),
                             "calendly_invitee_uri": inv["uri"], "calendly_event_uri": ev["uri"],
                             "calendly_updated_at": ev["updated_at"]})

    if meetings:
        sb("POST", "/prospect_meetings?on_conflict=calendly_invitee_uri", meetings,
           prefer="resolution=merge-duplicates,return=minimal")
        stats["meetings"] = len(meetings)
    if acts:
        sb("POST", "/prospect_activities", acts, prefer="return=minimal")
        touched = list({a["prospect_id"] for a in acts})
        sb("PATCH", "/prospects?id=in.(" + ",".join(touched) + ")",
           {"updated_at": now.isoformat()}, prefer="return=minimal")

    live_uris = {e["uri"] for e in events}
    state["seen"] = {u: t for u, t in seen.items() if u in live_uris}
    state["last_sync"] = now.isoformat()
    state["last_result"] = stats
    sb("POST", "/integration_state?on_conflict=key", {"key": "calendly", "value": state, "updated_at": now.isoformat()},
       prefer="resolution=merge-duplicates,return=minimal")
    return stats


class handler(BaseHTTPRequestHandler):
    def _send(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not (SUPABASE_URL and SERVICE_KEY and CAL_TOKEN):
            return self._send(500, {"ok": False, "error": "Calendly sync isn't configured on the server"})
        if not staff_ok(self.headers.get("Authorization")):
            return self._send(401, {"ok": False, "error": "Staff only"})
        try:
            return self._send(200, {"ok": True, **sync()})
        except urllib.error.HTTPError as e:
            return self._send(502, {"ok": False, "error": f"Calendly or database refused the request ({e.code})",
                                    "detail": e.read().decode()[:300]})
        except Exception as e:
            return self._send(502, {"ok": False, "error": f"Sync failed ({type(e).__name__}: {e})"})
