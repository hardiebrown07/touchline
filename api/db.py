"""Server-side write proxy.

Writes go through here so the service key stays on the server and only
these specific shapes are allowed. Every write must carry a signed-in staff
user's Supabase access token, checked against Auth and profiles.role.

Reads are not proxied. They go straight from the browser to Supabase with the
anon key, where RLS is doing its job.
"""
import json
import os
import urllib.error
import urllib.request
import urllib.parse
from http.server import BaseHTTPRequestHandler

SUPABASE_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")

# Only these tables, and only these columns. An unknown table or a stray
# column is rejected rather than passed through to the database.
ALLOWED = {
    "athletes": {"id", "name", "sport", "position", "jersey", "school", "team",
                 "division", "conference", "height", "hometown", "major", "gpa",
                 "grad_year", "seeking_level", "seeking_region", "photo_url",
                 "status", "stats"},
    "rosters": {"id", "athlete_id", "url", "school", "season_from", "season_to", "payload"},
    "media": {"id", "athlete_id", "provider", "url"},
    "universities": {"id", "name", "city", "region", "country", "ukprn", "ror_id",
                     "source_url", "hero_url", "logo_url", "mark_url", "address",
                     "founded", "facts", "narrative"},
    "sports_programmes": {"id", "university_id", "key", "name", "league",
                          "standard", "coach", "facilities", "blurb"},
}
CONFLICT = {"universities": "id", "rosters": "url", "sports_programmes": "university_id,key"}


def clean(table, row):
    allowed = ALLOWED[table]
    return {k: v for k, v in row.items() if k in allowed}


def call(method, path, body=None, extra=None):
    headers = {"apikey": SERVICE_KEY, "Authorization": "Bearer " + SERVICE_KEY,
               "Content-Type": "application/json", "Prefer": "return=representation"}
    if extra:
        headers["Prefer"] += "," + extra
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(SUPABASE_URL + "/rest/v1" + path, data=data,
                                 headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            raw = r.read().decode() or "[]"
            return True, json.loads(raw)
    except urllib.error.HTTPError as e:
        return False, e.read().decode()[:400]
    except Exception as e:  # network, timeout
        return False, str(e)


def staff_user(auth_header):
    """Writes are staff-only. The browser sends the signed-in user's Supabase
    access token; check it with Supabase Auth, then check the profile is an
    admin. Anything else is refused before a single row is touched."""
    tok = (auth_header or "").replace("Bearer ", "", 1).strip()
    if not tok or tok.count(".") != 2:
        return None
    try:
        req = urllib.request.Request(SUPABASE_URL + "/auth/v1/user",
                                     headers={"apikey": SERVICE_KEY, "Authorization": "Bearer " + tok})
        with urllib.request.urlopen(req, timeout=10) as r:
            uid = (json.loads(r.read().decode() or "{}") or {}).get("id")
    except Exception:
        return None
    if not uid:
        return None
    ok, rows = call("GET", f"/profiles?id=eq.{urllib.parse.quote(uid)}&select=role")
    return uid if ok and rows and rows[0].get("role") == "admin" else None


class handler(BaseHTTPRequestHandler):
    def _send(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if not SUPABASE_URL or not SERVICE_KEY:
            return self._send(500, {"ok": False, "error": "Server is missing its Supabase credentials"})
        if not staff_user(self.headers.get("Authorization")):
            return self._send(401, {"ok": False, "error": "Sign in with a staff account to save changes"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length) or "{}")
        except Exception:
            return self._send(400, {"ok": False, "error": "Body was not valid JSON"})

        action = payload.get("action", "upsert")
        table = payload.get("table")
        if table not in ALLOWED:
            return self._send(400, {"ok": False, "error": "Unknown table"})

        if action == "delete":
            match = payload.get("match") or {}
            if not match:
                return self._send(400, {"ok": False, "error": "Delete needs a match"})
            qs = "&".join(f"{k}=eq.{urllib.parse.quote(str(v))}" for k, v in match.items())
            ok, res = call("DELETE", f"/{table}?{qs}")
            return self._send(200 if ok else 400, {"ok": ok, "data": res} if ok else {"ok": False, "error": res})

        rows = payload.get("rows") or ([payload["row"]] if payload.get("row") else [])
        if not rows:
            return self._send(400, {"ok": False, "error": "Nothing to write"})
        rows = [clean(table, r) for r in rows]

        conflict = CONFLICT.get(table)
        path = f"/{table}"
        extra = None
        if conflict:
            path += f"?on_conflict={conflict}"
            extra = "resolution=merge-duplicates"
        elif any(r.get("id") for r in rows):
            path += "?on_conflict=id"
            extra = "resolution=merge-duplicates"

        ok, res = call("POST", path, rows, extra)
        return self._send(200 if ok else 400,
                          {"ok": True, "data": res} if ok else {"ok": False, "error": res})

    def do_GET(self):
        self._send(200, {"ok": True, "configured": bool(SUPABASE_URL and SERVICE_KEY)})
